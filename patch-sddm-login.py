#!/usr/bin/env python3
"""Add immediate password feedback to the Apple-Sequoia SDDM theme.

SDDM only reports a failed login after PAM has finished, and pam_unix
deliberately waits about two seconds before denying a wrong password, so the
stock login screen looks frozen while the password is checked.  This tool
patches the theme's Main.qml so that:

  * the password field dims as soon as Enter is pressed;
  * a failed login shakes the login panel and refocuses the password field;
  * Enter submits the login only once.

With --disable-pam-delay it also adds nodelay to the pam_unix auth line in
/etc/pam.d/system-auth, removing the global two-second failure delay.
faillock still counts failed attempts and still locks the account.

Both operations are idempotent.  Run with --apply/--disable-pam-delay as root.

Usage:
    python3 patch-sddm-login.py --list
    sudo python3 patch-sddm-login.py --apply --disable-pam-delay
"""

import argparse
import os
import re
import shutil
import sys
import tempfile
import time

DEFAULT_THEMES_ROOT = "/usr/share/sddm/themes"
DEFAULT_THEMES = ("Apple-Sequoia-v1.Plasma6",)
DEFAULT_PAM_FILE = "/etc/pam.d/system-auth"

PENDING_PROP = "    property bool authPending: false\n"

SUCCEEDED_OLD = "        onLoginSucceeded: {\n\n        }"
SUCCEEDED_NEW = "        onLoginSucceeded: {\n            authPending = false\n        }"

FAILED_TAIL_OLD = (
    "            password.focus = false\n"
    "            errorMsgContainer.visible = true\n"
)
FAILED_TAIL_NEW = (
    "            loginShake.restart()\n"
    "            password.forceActiveFocus()\n"
)

TIMER_BLOCK = """\
    // Safety net: if the daemon never answers, don't leave the field locked
    // in the dimmed "authenticating" state.
    Timer {
        interval: 10000
        running: authPending
        onTriggered: {
            authPending = false
            password.forceActiveFocus()
        }
    }
"""

SHAKE_BLOCK = """\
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

PENDING_OPACITY = """\
                // Immediate feedback while PAM verifies. pam_unix deliberately
                // waits ~2 s before reporting a wrong password.
                opacity: authPending ? 0.45 : 1
                Behavior on opacity { NumberAnimation { duration: 120 } }

"""

ACCEPTED_OLD = """\
                onAccepted: sddm.login(users.finalLoginUserName, password.text,
                                       session.currentIndex)
"""

ACCEPTED_NEW = """\
                onAccepted: {
                    if (authPending)
                        return
                    authPending = true
                    sddm.login(users.finalLoginUserName, password.text,
                               session.currentIndex)
                }
"""

KEYS_MARKER = "        Keys.onPressed: {"


def read(path):
    with open(path, encoding="utf-8", newline="") as handle:
        return handle.read()


def write_preserving(path, text):
    """Write atomically, preserving mode and (when root) ownership."""
    directory = os.path.dirname(path)
    st = os.stat(path)
    fd, tmp = tempfile.mkstemp(prefix=".mksddm-login-", dir=directory)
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
    dest = f"{path}.bak-mksddm-login-{stamp}"
    n = 1
    while os.path.exists(dest):
        dest = f"{path}.bak-mksddm-login-{stamp}-{n}"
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
    raise RuntimeError("unbalanced braces while patching Main.qml")


def connections_block_end(text):
    start = text.find("    Connections {")
    if start == -1:
        raise RuntimeError("Connections block not found")
    open_index = text.index("{", start)
    return matching_brace(text, open_index)


def patch_theme_text(text):
    """Return the patched QML text; raises RuntimeError on unknown layouts."""
    changed = False

    if "property bool authPending" not in text:
        anchor = "    property bool startAnimationNames: false\n"
        if anchor not in text:
            raise RuntimeError("auth property anchor not found")
        text = text.replace(anchor, anchor + PENDING_PROP, 1)
        changed = True

    if SUCCEEDED_OLD in text:
        text = text.replace(SUCCEEDED_OLD, SUCCEEDED_NEW, 1)
        changed = True
    elif "onLoginSucceeded" not in text:
        raise RuntimeError("onLoginSucceeded handler not found")

    if "onLoginFailed: {\n            authPending = false" not in text:
        marker = "        onLoginFailed: {\n"
        if marker not in text:
            raise RuntimeError("onLoginFailed handler not found")
        text = text.replace(
            marker, marker + "            authPending = false\n", 1
        )
        changed = True

    if FAILED_TAIL_OLD in text:
        text = text.replace(FAILED_TAIL_OLD, FAILED_TAIL_NEW, 1)
        changed = True

    if "running: authPending" not in text:
        close_index = connections_block_end(text)
        rest = text[close_index + 1 :]
        if rest.startswith("\n"):
            rest = rest[1:]
        text = text[: close_index + 1] + "\n\n" + TIMER_BLOCK + rest
        changed = True

    if "id: loginShake" not in text:
        dialog = text.find("        id: baseOfUserDialog\n")
        if dialog == -1:
            raise RuntimeError("baseOfUserDialog not found")
        color = text.find('        color: "transparent"\n', dialog)
        if color == -1:
            raise RuntimeError("baseOfUserDialog colour line not found")
        insert_at = color + len('        color: "transparent"\n')
        rest = text[insert_at:]
        if rest.startswith("\n"):
            rest = rest[1:]
        text = text[:insert_at] + "\n" + SHAKE_BLOCK + "\n" + rest
        changed = True

    if ACCEPTED_OLD in text:
        text = text.replace(ACCEPTED_OLD, ACCEPTED_NEW, 1)
        changed = True
    elif "if (authPending)" not in text:
        raise RuntimeError("password onAccepted handler not found")

    if "authPending ? 0.45" not in text:
        password = text.find("                id: password\n")
        if password == -1:
            raise RuntimeError("password field not found")
        accepted = text.find("                onAccepted:", password)
        if accepted == -1:
            raise RuntimeError("password onAccepted line not found")
        before = text[:accepted].rstrip("\n")
        text = before + "\n\n" + PENDING_OPACITY + text[accepted:]
        changed = True

    keys = text.find(KEYS_MARKER)
    if keys != -1:
        open_index = text.index("{", keys)
        close_index = matching_brace(text, open_index)
        block = text[keys:close_index]
        if "sddm.login" in block:
            end = close_index + 1
            for _ in range(2):
                if text[end : end + 1] == "\n":
                    end += 1
            text = text[:keys] + text[end:]
            changed = True

    return text, changed


def theme_is_patched(text):
    return (
        "property bool authPending" in text
        and "loginShake" in text
        and "authPending ? 0.45" in text
        and "if (authPending)" in text
        and "running: authPending" in text
    )


def patch_theme(theme_dir):
    main = os.path.join(theme_dir, "Main.qml")
    if not os.path.isfile(main):
        return "missing", None
    text = read(main)
    if theme_is_patched(text):
        return "patched", None
    patched, changed = patch_theme_text(text)
    if not changed:
        raise RuntimeError(f"nothing changed in {main}")
    dest = backup(main)
    write_preserving(main, patched)
    return "changed", dest


def pam_auth_line(line):
    code = line.split("#", 1)[0]
    return re.match(r"^\s*auth\s+.*\bpam_unix\.so\b", code)


def disable_pam_delay(path):
    """Add nodelay to every pam_unix auth line; return backup path or None."""
    try:
        text = read(path)
    except FileNotFoundError:
        raise RuntimeError(f"PAM file not found: {path}")

    lines = text.splitlines(keepends=True)
    found = False
    changed = False
    for index, line in enumerate(lines):
        if not pam_auth_line(line):
            continue
        found = True
        code = line.split("#", 1)[0]
        if "nodelay" in code.split():
            continue
        if line.endswith("\n"):
            lines[index] = line[:-1] + " nodelay\n"
        else:
            lines[index] = line + " nodelay"
        changed = True

    if not found:
        raise RuntimeError(f"no pam_unix auth line in {path}")
    if not changed:
        return None
    dest = backup(path)
    write_preserving(path, "".join(lines))
    return dest


def main():
    parser = argparse.ArgumentParser(
        description="Add immediate login feedback to the Apple-Sequoia SDDM theme."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="show theme status")
    mode.add_argument("--apply", action="store_true", help="patch the theme")
    parser.add_argument(
        "--disable-pam-delay",
        action="store_true",
        help="add nodelay to the pam_unix auth line",
    )
    parser.add_argument("--themes-root", default=DEFAULT_THEMES_ROOT)
    parser.add_argument(
        "--themes",
        default=",".join(DEFAULT_THEMES),
        help="comma-separated theme directory names",
    )
    parser.add_argument("--pam-file", default=DEFAULT_PAM_FILE)
    args = parser.parse_args()

    themes = [item for item in args.themes.split(",") if item]

    if args.list:
        for name in themes:
            main = os.path.join(args.themes_root, name, "Main.qml")
            if not os.path.isfile(main):
                status = "missing"
            elif theme_is_patched(read(main)):
                status = "patched"
            else:
                status = "unpatched"
            print(f"{name}\t{status}")
        if args.disable_pam_delay:
            try:
                text = read(args.pam_file)
            except OSError:
                print(f"{args.pam_file}\tmissing")
            else:
                enabled = any(
                    pam_auth_line(line) and "nodelay" in line.split("#", 1)[0].split()
                    for line in text.splitlines()
                )
                print(f"{args.pam_file}\t{'nodelay' if enabled else 'delay'}")
        return 0

    if not args.apply and not args.disable_pam_delay:
        parser.print_help()
        return 0

    if os.geteuid() != 0:
        sys.exit("请以 root 运行（sudo python3 patch-sddm-login.py ...）")

    if args.apply:
        for name in themes:
            theme_dir = os.path.join(args.themes_root, name)
            try:
                status, dest = patch_theme(theme_dir)
            except RuntimeError as exc:
                print(f"{name}: 失败：{exc}", file=sys.stderr)
                return 1
            if status == "missing":
                print(f"{name}: 未安装，跳过", file=sys.stderr)
            elif status == "patched":
                print(f"{name}: 已有即时反馈补丁")
            else:
                print(f"{name}: 已应用（备份：{dest}）")

    if args.disable_pam_delay:
        try:
            dest = disable_pam_delay(args.pam_file)
        except RuntimeError as exc:
            print(f"PAM: 失败：{exc}", file=sys.stderr)
            return 1
        if dest:
            print(f"PAM: 已加入 nodelay（备份：{dest}）")
        else:
            print("PAM: nodelay 已存在")

    return 0


if __name__ == "__main__":
    sys.exit(main())
