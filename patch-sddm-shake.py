#!/usr/bin/env python3
"""Add login feedback (centered text, verification dim, failure shake).

The password text is horizontally centered, the field dims while PAM verifies
the password, and a failed login shakes the login area and refocuses the field.
This is a UI-only patch: PAM, sddm.login() calls and the login submission path
are untouched.

The dim intentionally does not block submission.  It clears on
onLoginSucceeded, onLoginFailed, and as soon as the user types again, so a
slow or missing greeter signal can never swallow a correct password.

The patch converges the file to a known-good state instead of trusting an
existing marker: the onLoginFailed tail, the onAccepted handler, the dim
properties and the shake animation are replaced as a whole.  This also
repairs files patched by an older/broken version and makes repeated runs
safe.  Run with --apply as root.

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

AUTH_PROP_RE = re.compile(r"^\s*property bool authPending: false\s*$")
AUTH_FIELD_RE = re.compile(
    r"^\s*(?:"
    r"horizontalAlignment: TextInput\.AlignHCenter"
    r"|opacity: authPending \? 0\.45 : 1"
    r"|Behavior on opacity \{ NumberAnimation \{ duration: 120 \} \}"
    r"|onTextChanged: authPending = false"
    r")\s*$"
)
# Sequoia centres the placeholder with a fixed left padding; with
# horizontalAlignment this shifts longer passwords to the right.
LEFT_PADDING_RE = re.compile(
    r"^\s*leftPadding: \(width - demo\.implicitWidth\)/2\s*$"
)
AUTH_COMMENT_RE = re.compile(
    r"^\s*// (?:"
    r"Immediate feedback while PAM verifies\. pam_unix deliberately"
    r"|waits ~2 s before reporting a wrong password\."
    r"|Safety net: if the daemon never answers, don't leave the field locked"
    r"|in the dimmed \"authenticating\" state\."
    r")\s*$"
)

# errorMsgContainer is not defined anywhere in the Apple themes: touching it
# raises a ReferenceError and aborts onLoginFailed before the animation runs.
# authPending from the old gated patch is also removed so it can be rebuilt.
HANDLER_STALE = re.compile(
    r"^\s*(?:"
    r"password\.focus = false"
    r"|errorMsgContainer\.visible = true"
    r"|authPending = false"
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


def matching_paren(text, open_index):
    depth = 0
    for index in range(open_index, len(text)):
        char = text[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
    raise RuntimeError("unbalanced parentheses")


def line_indent(text, index):
    start = text.rfind("\n", 0, index) + 1
    return text[start:index]


def insert_block(text, start, block):
    """Insert a block after ``start``, keeping one blank line on each side."""
    rest = text[start:]
    if rest.startswith("\n"):
        rest = rest[1:]
    return text[:start] + "\n" + block + "\n" + rest


def insert_grid_block(text, start, block):
    rest = text[start:]
    return text[:start] + block + "\n" + rest


def canonical_succeeded(text):
    """Ensure onLoginSucceeded clears authPending."""
    marker = "onLoginSucceeded: {"
    marker_at = text.find(marker)
    if marker_at == -1:
        raise RuntimeError("onLoginSucceeded handler not found")
    open_brace = text.index("{", marker_at)
    close_brace = matching_brace(text, open_brace)
    body = text[open_brace + 1 : close_brace]
    if "authPending = false" in body:
        return text

    indent = line_indent(text, marker_at)
    inner = indent + "    "
    if body.strip() == "":
        new_body = f"\n{inner}authPending = false\n{indent}"
    else:
        new_body = f"\n{inner}authPending = false\n" + body.lstrip("\n")
    return text[: open_brace + 1] + new_body + text[close_brace:]


def canonical_failed(text):
    """Rebuild onLoginFailed: reset dim, shake, refocus."""
    marker = "onLoginFailed: {"
    marker_at = text.find(marker)
    if marker_at == -1:
        raise RuntimeError("onLoginFailed handler not found")
    open_brace = text.index("{", marker_at)
    close_brace = matching_brace(text, open_brace)
    body = text[open_brace + 1 : close_brace]

    kept = [
        line
        for line in body.splitlines()
        if line.strip() and not HANDLER_STALE.match(line)
    ]
    text_line = next(
        (line for line in kept if line.strip() == 'password.text = ""'), None
    )
    if text_line is None:
        raise RuntimeError("password.text assignment not found in onLoginFailed")

    inner = text_line[: len(text_line) - len(text_line.lstrip())]
    content = []
    for line in kept:
        content.append(line)
        if line.strip() == 'password.text = ""':
            content.append(inner + "loginShake.restart()")
            content.append(inner + "password.forceActiveFocus()")
    content.insert(0, inner + "authPending = false")
    new_body = "\n" + "\n".join(content) + "\n" + line_indent(text, marker_at)
    if new_body == body:
        return text
    return text[: open_brace + 1] + new_body + text[close_brace:]


def canonical_accepted(text):
    """Set authPending in onAccepted without blocking resubmission."""
    password = text.find(TEXTFIELD_ID)
    if password == -1:
        raise RuntimeError("password field not found")
    marker_at = text.find("onAccepted:", password)
    if marker_at == -1:
        raise RuntimeError("password onAccepted handler not found")

    call_at = text.find("sddm.login(", marker_at)
    if call_at == -1:
        raise RuntimeError("sddm.login() not found in onAccepted")
    paren = call_at + len("sddm.login(") - 1
    call_close = matching_paren(text, paren)
    call = text[call_at : call_close + 1]

    after = marker_at + len("onAccepted:")
    cursor = after
    while cursor < len(text) and text[cursor] in " \t\r\n":
        cursor += 1
    if cursor < len(text) and text[cursor] == "{":
        end = matching_brace(text, cursor) + 1
    else:
        end = call_close + 1

    indent = line_indent(text, marker_at)
    inner = indent + "    "
    replacement = (
        "onAccepted: {\n"
        + inner
        + "authPending = true\n"
        + inner
        + call
        + "\n"
        + indent
        + "}"
    )
    if text[marker_at:end] == replacement:
        return text
    return text[:marker_at] + replacement + text[end:]


def remove_auth_timer(text):
    """Remove the old 10-second safety Timer from the previous patch."""
    while True:
        pos = text.find("running: authPending")
        if pos == -1:
            return text
        start = text.rfind("Timer {", 0, pos)
        if start == -1:
            raise RuntimeError("auth Timer found without Timer declaration")
        open_brace = text.index("{", start)
        close_brace = matching_brace(text, open_brace)
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", close_brace)
        line_end = len(text) if line_end == -1 else line_end + 1
        while text[line_end : line_end + 1] == "\n":
            line_end += 1
        text = text[:line_start] + text[line_end:]


def remove_auth_lines(text):
    lines = []
    for line in text.splitlines(keepends=True):
        if AUTH_PROP_RE.match(line):
            continue
        if AUTH_FIELD_RE.match(line):
            continue
        if LEFT_PADDING_RE.match(line):
            continue
        if AUTH_COMMENT_RE.match(line):
            continue
        lines.append(line)
    return "".join(lines)


def insert_auth_prop(text):
    anchor = "\n    TextConstants {\n"
    if anchor not in text:
        raise RuntimeError("root TextConstants block not found")
    return text.replace(
        anchor,
        "\n    property bool authPending: false\n    TextConstants {\n",
        1,
    )


def insert_auth_field(text):
    pos = text.find(TEXTFIELD_ID)
    if pos == -1:
        raise RuntimeError("password field not found")
    insert_at = pos + len(TEXTFIELD_ID)
    indent = line_indent(text, pos)
    block = (
        f"{indent}horizontalAlignment: TextInput.AlignHCenter\n"
        f"{indent}opacity: authPending ? 0.45 : 1\n"
        f"{indent}Behavior on opacity {{ NumberAnimation {{ duration: 120 }} }}\n"
        f"{indent}onTextChanged: authPending = false\n"
    )
    return text[:insert_at] + block + text[insert_at:]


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
    """Converge the text to the canonical feedback patch; return changed."""
    original = text
    text = canonical_succeeded(text)
    text = canonical_failed(text)
    text = canonical_accepted(text)
    text = remove_auth_timer(text)
    text = remove_auth_lines(text)
    text = strip_existing_shake(text)
    text = insert_auth_prop(text)
    text = insert_auth_field(text)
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
        description="Add verification dim and failed-login shake to Apple SDDM themes."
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
