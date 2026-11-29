#!/usr/bin/env python3
"""Add a wrong-password shake effect to the Apple SDDM themes.

When the greeter reports a failed login, the login area shakes horizontally
and the password field regains focus.  This is a UI-only patch: PAM,
sddm.login() calls and the rest of the login logic are left untouched.

The patch converges the file to a known-good state instead of trusting an
existing marker: the onLoginFailed tail and the shake animation are replaced
as a whole.  This also repairs files patched by an older/broken version and
makes repeated runs safe.  Run with --apply as root.

Usage:
    python3 patch-sddm-shake.py --list
    python3 patch-sddm-shake.py --check
    sudo python3 patch-sddm-shake.py --apply
"""

import argparse
import os
import re
import shutil
import sys
import tempfile
import textwrap
import time

DEFAULT_THEMES_ROOT = "/usr/share/sddm/themes"
DEFAULT_THEMES = (
    "Apple-Sequoia-v1.Plasma6",
    "Apple-Sonoma-v1",
    "Apple-Sonoma-v2",
)

MARK_BEGIN = "// mksddm-shake-begin"
MARK_END = "// mksddm-shake-end"

# errorMsgContainer is not defined anywhere in the Apple themes: touching it
# raises a ReferenceError and aborts onLoginFailed before the animation runs.
# This is why the generated block must replace those lines, not follow them.
HANDLER_STALE = re.compile(
    r"^\s*(?:"
    r"password\.focus = false"
    r"|errorMsgContainer\.visible = true"
    r"|loginShake\.restart\(\)"
    r"|password\.forceActiveFocus\(\)"
    r")\s*$"
)

SHAKE_BODY = """\
transform: Translate {
    id: loginTranslate
}

SequentialAnimation {
    id: loginShake
    NumberAnimation { target: loginTranslate; property: "x"; from: 0; to: -12; duration: 45; easing.type: Easing.InOutQuad }
    NumberAnimation { target: loginTranslate; property: "x"; from: -12; to: 12; duration: 90; easing.type: Easing.InOutQuad }
    NumberAnimation { target: loginTranslate; property: "x"; from: 12; to: -8; duration: 70; easing.type: Easing.InOutQuad }
    NumberAnimation { target: loginTranslate; property: "x"; from: -8; to: 0; duration: 55; easing.type: Easing.InOutQuad }
}
"""

SHAKE_BLOCK = MARK_BEGIN + "\n" + SHAKE_BODY + MARK_END + "\n"

DIALOG_ANCHOR = 'color: "transparent"\n'
DIALOG_ID = "id: baseOfUserDialog\n"
GRID_ANCHOR = "Grid {\n"
GRID_DIALOG_ID = "id: dialog\n"
TEXTFIELD_ID = "id: password\n"


def read(path):
    with open(path, encoding="utf-8", newline="") as handle:
        return handle.read()


def write_preserving(path, text):
    """Write atomically, preserving mode and (when root) ownership."""
    directory = os.path.dirname(path)
    st = os.stat(path)
    fd, tmp = tempfile.mkstemp(prefix=".mksddm-shake-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.chmod(tmp, st.st_mode & 0o7777)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except PermissionError:
            pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def backup(path):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = f"{path}.bak-mksddm-shake-{stamp}"
    n = 1
    while os.path.exists(dest):
        dest = f"{path}.bak-mksddm-shake-{stamp}-{n}"
        n += 1
    shutil.copy2(path, dest)
    st = os.stat(path)
    try:
        os.chown(dest, st.st_uid, st.st_gid)
    except PermissionError:
        pass
    return dest


def matching_brace(text, open_index):
    depth = 0
    for index in range(open_index, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
    raise RuntimeError("unbalanced braces")


def line_indent(text, index):
    start = text.rfind("\n", 0, index) + 1
    return text[start:index]


def canonical_handler(text):
    """Rewrite the onLoginFailed body to the known-good tail."""
    marker = "onLoginFailed: {"
    marker_at = text.find(marker)
    if marker_at == -1:
        raise RuntimeError("onLoginFailed handler not found")
    open_brace = text.index("{", marker_at)
    close_brace = matching_brace(text, open_brace)
    body = text[open_brace + 1 : close_brace]

    lines = body.splitlines(keepends=True)
    kept = [line for line in lines if not HANDLER_STALE.match(line)]
    text_at = None
    for index, line in enumerate(kept):
        if line.strip() == 'password.text = ""':
            text_at = index
            break
    if text_at is None:
        raise RuntimeError("password.text assignment not found in onLoginFailed")

    indent = kept[text_at][: len(kept[text_at]) - len(kept[text_at].lstrip())]
    new_lines = kept[: text_at + 1]
    new_lines.append(f"{indent}loginShake.restart()\n")
    new_lines.append(f"{indent}password.forceActiveFocus()\n")
    new_lines.extend(kept[text_at + 1 :])
    new_body = "".join(new_lines)
    if new_body == body:
        return text
    return text[: open_brace + 1] + new_body + text[close_brace:]


def remove_marked_block(text):
    while True:
        start = text.find(MARK_BEGIN)
        if start == -1:
            return text
        end = text.find(MARK_END, start)
        if end == -1:
            raise RuntimeError("unterminated mksddm-shake markers")
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", end)
        line_end = len(text) if line_end == -1 else line_end + 1
        # Swallow the blank separator line that follows the block.
        if text[line_end : line_end + 1] == "\n":
            line_end += 1
        text = text[:line_start] + text[line_end:]


def remove_element(text, ident, declaration):
    """Remove an element such as ``SequentialAnimation { id: ... }``."""
    needle = f"id: {ident}"
    while True:
        pos = text.find(needle)
        if pos == -1:
            return text
        start = text.rfind(declaration, 0, pos)
        if start == -1:
            raise RuntimeError(f"cannot find declaration for {ident}")
        open_brace = text.index("{", start)
        close_brace = matching_brace(text, open_brace)
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", close_brace)
        line_end = len(text) if line_end == -1 else line_end + 1
        if text[line_end : line_end + 1] == "\n":
            line_end += 1
        text = text[:line_start] + text[line_end:]


def strip_existing_shake(text):
    text = remove_marked_block(text)
    text = remove_element(text, "loginTranslate", "transform: Translate {")
    text = remove_element(text, "loginShake", "SequentialAnimation {")
    return text


def insert_block(text, start, block):
    """Insert a block after ``start``, keeping one blank line on each side."""
    rest = text[start:]
    if rest.startswith("\n"):
        rest = rest[1:]
    return text[:start] + "\n" + block + "\n" + rest


def insert_grid_block(text, start, block):
    rest = text[start:]
    return text[:start] + block + "\n" + rest


def insert_shake(text):
    dialog = text.find(DIALOG_ID)
    if dialog != -1:
        color = text.find(DIALOG_ANCHOR, dialog)
        if color == -1:
            raise RuntimeError("baseOfUserDialog has no transparent colour line")
        indent = line_indent(text, color)
        start = color + len(DIALOG_ANCHOR)
        return insert_block(text, start, textwrap.indent(SHAKE_BLOCK, indent))

    # Apple-Sonoma-v1 keeps the login widgets in a Grid below an invisible
    # Rectangle.  Shake that Grid, which is the visible login stack.
    dialog = text.find(GRID_DIALOG_ID)
    if dialog != -1:
        field = text.find(TEXTFIELD_ID, dialog)
        grid = text.find(GRID_ANCHOR, dialog)
        if field != -1 and grid != -1 and grid < field:
            indent = line_indent(text, grid) + "    "
            start = grid + len(GRID_ANCHOR)
            return insert_grid_block(
                text, start, textwrap.indent(SHAKE_BLOCK, indent)
            )

    raise RuntimeError("login container not recognised")


def patch_theme_text(text):
    """Converge the text to the canonical shake patch; return (text, changed)."""
    original = text
    text = canonical_handler(text)
    text = strip_existing_shake(text)
    text = insert_shake(text)
    return text, text != original


def theme_status(text):
    try:
        _, changed = patch_theme_text(text)
    except RuntimeError as exc:
        return f"unrecognised ({exc})"
    return "needs-update" if changed else "patched"


def patch_theme(theme_dir):
    main = os.path.join(theme_dir, "Main.qml")
    if not os.path.isfile(main):
        return "missing", None
    text = read(main)
    patched, changed = patch_theme_text(text)
    if not changed:
        return "patched", None
    dest = backup(main)
    write_preserving(main, patched)
    return "changed", dest


def main():
    parser = argparse.ArgumentParser(
        description="Add a wrong-password shake effect to Apple SDDM themes."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="show theme status")
    mode.add_argument(
        "--check",
        action="store_true",
        help="exit 0 only when every theme already matches the canonical patch",
    )
    mode.add_argument("--apply", action="store_true", help="patch the theme")
    parser.add_argument("--themes-root", default=DEFAULT_THEMES_ROOT)
    parser.add_argument(
        "--themes",
        default=",".join(DEFAULT_THEMES),
        help="comma-separated theme directory names",
    )
    args = parser.parse_args()

    themes = [item for item in args.themes.split(",") if item]

    if args.list or args.check:
        failed = 0
        for name in themes:
            main = os.path.join(args.themes_root, name, "Main.qml")
            if not os.path.isfile(main):
                status = "missing"
            else:
                status = theme_status(read(main))
            if status != "patched":
                failed = 1
            if args.list:
                print(f"{name}\t{status}")
        return failed

    if not args.apply:
        parser.print_help()
        return 0

    if os.geteuid() != 0:
        sys.exit("请以 root 运行（sudo python3 patch-sddm-shake.py --apply）")

    failed = 0
    for name in themes:
        theme_dir = os.path.join(args.themes_root, name)
        try:
            status, dest = patch_theme(theme_dir)
        except RuntimeError as exc:
            print(f"{name}: 失败：{exc}", file=sys.stderr)
            failed = 1
            continue
        if status == "missing":
            print(f"{name}: 未安装，跳过", file=sys.stderr)
        elif status == "patched":
            print(f"{name}: 已是目标状态")
        else:
            print(f"{name}: 已写入（备份：{dest}）")

    return failed


if __name__ == "__main__":
    sys.exit(main())
