#!/usr/bin/env python3
"""Batch-enable animated GIF user avatars in installed SDDM themes.

SDDM does not animate avatars globally: a theme only plays a GIF when its
user-avatar item is an AnimatedImage.  This tool finds the standard user-avatar
Image items (AccountsService icons, SDDM avatarPath/model.icon, etc.) and turns
them into AnimatedImage with `playing: visible`.

Only high-confidence avatar images are changed.  Theme-specific renderers
(Canvas-based avatars, custom MultiEffect wrappers, built-in theme sprites,
~/.face.icon-only themes) are reported as SKIP instead of being guessed at.

Usage:
    python3 patch-sddm-avatars.py --list   [--root DIR]
    python3 patch-sddm-avatars.py --apply  [--root DIR]

Output is tab-separated: PATCH/SKIP, path, line, id, source, reason.
--apply writes files atomically; run it as root for /usr/share/sddm/themes.
"""

import argparse
import os
import re
import sys
import tempfile

AVATAR_ID = re.compile(
    r"^(ava|avatar|face|faceicon|faceimage|usericon|avatarimage|userimage|avaimage)$",
    re.I,
)
USER_COMPONENT_NAMES = {
    "UserDelegate.qml",
    "User.qml",
    "UserList.qml",
    "UserSelector.qml",
    "UserImage.qml",
}
USER_CONTEXT = re.compile(
    r"userDelegate|userModel|userList|user\.currentText|model\.name|"
    r"lastUser|userIndex|finalLoginUserName",
    re.I,
)
# Image-only properties that AnimatedImage does not support, or that indicate a
# special renderer which should not be blindly changed.
UNSUPPORTED_IMAGE_PROPS = (
    "horizontalAlignment",
    "verticalAlignment",
    "autoTransform",
)


def comment_mask(text):
    """Return a list of booleans: True for characters inside comments/strings."""
    mask = [False] * len(text)
    i = 0
    quote = None
    line_comment = False
    block_comment = False
    escaped = False
    while i < len(text):
        c = text[i]
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if line_comment:
            mask[i] = True
            if c == "\n":
                line_comment = False
        elif block_comment:
            mask[i] = True
            if c == "*" and nxt == "/":
                mask[i + 1] = True
                block_comment = False
                i += 1
        elif quote:
            mask[i] = True
            if escaped:
                escaped = False
            elif c == "\\":
                escaped = True
            elif c == quote:
                quote = None
        elif c == "/" and nxt == "/":
            mask[i] = mask[i + 1] = True
            line_comment = True
            i += 1
        elif c == "/" and nxt == "*":
            mask[i] = mask[i + 1] = True
            block_comment = True
            i += 1
        elif c in ('"', "'"):
            mask[i] = True
            quote = c
        i += 1
    return mask


def find_blocks(text, type_name, mask):
    """Yield (start, end, block) for `type_name { ... }` outside comments."""
    pattern = re.compile(r"\b" + re.escape(type_name) + r"\s*\{")
    for match in pattern.finditer(text):
        start = match.start()
        if mask[start]:
            continue
        open_brace = text.find("{", match.start())
        depth = 1
        i = open_brace
        quote = None
        line_comment = False
        block_comment = False
        escaped = False
        while i + 1 < len(text):
            i += 1
            c = text[i]
            nxt = text[i + 1] if i + 1 < len(text) else ""
            if line_comment:
                if c == "\n":
                    line_comment = False
                continue
            if block_comment:
                if c == "*" and nxt == "/":
                    block_comment = False
                    i += 1
                continue
            if quote:
                if escaped:
                    escaped = False
                elif c == "\\":
                    escaped = True
                elif c == quote:
                    quote = None
                continue
            if c == "/" and nxt == "/":
                line_comment = True
                i += 1
                continue
            if c == "/" and nxt == "*":
                block_comment = True
                i += 1
                continue
            if c in ('"', "'"):
                quote = c
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    yield start, i + 1, text[start : i + 1]
                    break


def property_value(block, name):
    match = re.search(r"\b" + re.escape(name) + r"\s*:\s*([^\n;]+)", block)
    return match.group(1).strip() if match else ""


def classify(path, text, start, end, block):
    """Return (kind, reason) where kind is PATCH, SKIP or None."""
    source = property_value(block, "source")
    if not source:
        return None, ""
    ident = property_value(block, "id")
    visible = property_value(block, "visible")
    base = os.path.basename(path)
    source_l = source.lower()

    # First decide whether this Image is remotely avatar-related.  This keeps
    # hidden decorative images (keyboard icons, masks, ...) out of the report.
    avatar_hint = (
        "accountsservice/icons" in source_l
        or "lasturlavatar" in source_l
        or "avatarpath" in source_l
        or "model.icon" in source_l
        or "cbmavatar" in source_l
        or ".face.icon" in source_l
        or (ident and AVATAR_ID.match(ident))
    )
    if not avatar_hint:
        return None, ""

    if "cbmavatar" in source_l:
        return "SKIP", "theme sprite, not the AccountsService avatar"
    if ".face.icon" in source_l:
        return "SKIP", "uses ~/.face.icon instead of AccountsService"
    if visible.lower() == "false":
        return "SKIP", "avatar image is hidden or custom-rendered"
    if any(prop in block for prop in UNSUPPORTED_IMAGE_PROPS):
        return "SKIP", "uses Image-only properties"
    if property_value(block, "playing") or property_value(block, "paused"):
        return "SKIP", "already has playing/paused"

    if "accountsservice/icons" in source_l:
        return "PATCH", "AccountsService avatar"
    if "lasturlavatar" in source_l:
        return "PATCH", "SDDM lastUrlAvatar"
    if "avatarpath" in source_l:
        return "PATCH", "theme avatarPath"
    if "model.icon" in source_l:
        if base in USER_COMPONENT_NAMES:
            return "PATCH", "user component model.icon"
        context = text[max(0, start - 1600) : min(len(text), end + 1600)]
        if USER_CONTEXT.search(context):
            return "PATCH", "user-list model.icon"
        return "SKIP", "model.icon outside a user list"
    if ident and AVATAR_ID.match(ident):
        return "SKIP", "avatar-looking id but source not recognized"
    return None, ""


def patch_block(block, indent):
    """Turn the Image block into AnimatedImage and add playing: visible."""
    patched = re.sub(r"^Image\b", "AnimatedImage", block, count=1)
    newline = patched.find("\n")
    if newline == -1:
        return None
    return patched[: newline + 1] + indent + "    playing: visible\n" + patched[newline + 1 :]


def write_atomic(path, text):
    directory = os.path.dirname(path)
    mode = os.stat(path).st_mode & 0o7777
    fd, tmp = tempfile.mkstemp(prefix=".mksddm-avatar-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def scan(root):
    plan = []
    for theme in sorted(os.listdir(root)):
        theme_dir = os.path.join(root, theme)
        if not os.path.isdir(theme_dir):
            continue
        if not os.path.isfile(os.path.join(theme_dir, "metadata.desktop")):
            continue
        for dirpath, dirnames, filenames in os.walk(theme_dir):
            dirnames.sort()
            for filename in sorted(filenames):
                if not filename.endswith(".qml"):
                    continue
                path = os.path.join(dirpath, filename)
                if os.path.islink(path):
                    continue
                try:
                    text = open(path, encoding="utf-8").read()
                except (OSError, UnicodeDecodeError):
                    continue
                mask = comment_mask(text)
                for start, end, block in find_blocks(text, "Image", mask):
                    kind, reason = classify(path, text, start, end, block)
                    if not kind:
                        continue
                    line_start = text.rfind("\n", 0, start) + 1
                    prefix = text[line_start:start]
                    indent = prefix if prefix.strip() == "" else ""
                    line = text.count("\n", 0, start) + 1
                    ident = property_value(block, "id") or "-"
                    source = property_value(block, "source")
                    plan.append(
                        {
                            "kind": kind,
                            "path": path,
                            "line": line,
                            "id": ident,
                            "source": source,
                            "reason": reason,
                            "start": start,
                            "end": end,
                            "block": block,
                            "text": text,
                            "indent": indent,
                        }
                    )
    return plan


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="only print the plan")
    mode.add_argument("--apply", action="store_true", help="apply PATCH items")
    parser.add_argument("--root", default="/usr/share/sddm/themes")
    args = parser.parse_args()
    if not args.apply:
        args.list = True

    if not os.path.isdir(args.root):
        sys.exit(f"not a directory: {args.root}")

    plan = scan(args.root)
    patches = [item for item in plan if item["kind"] == "PATCH"]
    skips = [item for item in plan if item["kind"] == "SKIP"]

    for item in plan:
        print(
            "\t".join(
                [
                    item["kind"],
                    item["path"],
                    str(item["line"]),
                    item["id"],
                    item["source"],
                    item["reason"],
                ]
            )
        )

    files = {}
    for item in patches:
        files.setdefault(item["path"], []).append(item)

    errors = False
    if args.apply:
        for path, items in sorted(files.items()):
            text = items[0]["text"]
            for item in sorted(items, key=lambda x: x["start"], reverse=True):
                replacement = patch_block(item["block"], item["indent"])
                if replacement is None:
                    print(
                        f"ERROR\t{path}\t{item['line']}\tcould not patch block",
                        file=sys.stderr,
                    )
                    errors = True
                    continue
                text = text[: item["start"]] + replacement + text[item["end"] :]
            try:
                write_atomic(path, text)
            except OSError as exc:
                print(f"ERROR\t{path}\t{exc}", file=sys.stderr)
                return 1

    print(
        f"SUMMARY\t{len(patches)} patch blocks in {len(files)} files, "
        f"{len(skips)} skipped",
        file=sys.stderr,
    )
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
