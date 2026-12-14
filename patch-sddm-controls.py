#!/usr/bin/env python3
"""Move the lock-screen top-right controls to the Apple-Sequoia SDDM theme.

The Plasma Sequoia lock screen gets a compact top-right row with a user
switcher, reboot and shutdown.  That switcher proved unreliable for users
without an existing session, so this tool:
  * removes the top-right user/reboot/shutdown row and user popup from the
    Plasma lock screen;
  * adds a top-right user button + user popup to the Apple-Sequoia SDDM
    theme.

The themes keep their existing reboot/shutdown icons and their bottom-avatar
user list, so there are two ways to select a user.  Both operations are
idempotent.  Run --apply as root for the system themes; the lock-screen file
keeps its original owner when run as root.

Each top-right icon sits in a wrapper Item.  The upstream themes leave those
wrappers unsized (0x0), which Qt 6 culls from the scene graph, so the icons
never appear; the patcher gives every wrapper an explicit 22x22 size.

Apple-Sequoia also gets its desktop-session picker moved from the top-right
to the top-left, matching the layout used by the current avatar bundle.
The refreshed upstream Main.qml referenced a `user` ComboBox that this theme
does not define and a delegate-scoped `menuitems` id from the session popup;
both are removed because they made the session picker unclickable.

Usage:
    python3 patch-sddm-controls.py --list
    sudo python3 patch-sddm-controls.py --apply
"""

import argparse
import os
import pwd
import re
import shutil
import sys
import tempfile
import time


def user_home():
    """Return the invoking user's home, even when running through sudo."""
    if os.geteuid() == 0:
        sudo_user = os.environ.get("SUDO_USER")
        if sudo_user:
            try:
                return pwd.getpwnam(sudo_user).pw_dir
            except KeyError:
                pass
    return os.path.expanduser("~")


DEFAULT_LOCKSCREEN = os.path.join(
    user_home(),
    ".local/share/plasma/shells/org.kde.plasma.desktop/contents/lockscreen/LockScreen.qml",
)
DEFAULT_THEMES_ROOT = "/usr/share/sddm/themes"
DEFAULT_THEMES = ("Apple-Sequoia-v1.Plasma6",)
ASSET_NAMES = ("user.svg", "user-hover.svg", "user-pressed.svg")

TOP_MARKER = "    // -------------------------------------------------------- top-right UI\n"
LOGIN_MARKER = "    // -------------------------------------------------------- login panel\n"
MODEL_START = "    SessionManagement {\n"
MODEL_END = "    KeyboardIndicator.KeyState {\n"
SHUTDOWN_MARKER = (
    "    Row {\n"
    "        anchors.top: parent.top\n"
    "        anchors.right: parent.right\n"
    "        anchors.rightMargin: 40\n"
    "        anchors.topMargin: 15\n"
    "\n"
    "        Item {\n"
    "\n"
    "            Image {\n"
    "                id: shutdown\n"
)

USER_BLOCK_TEMPLATE = r'''    // Top-right user switcher.  The bottom avatar still opens the theme's
    // built-in user list; this is a second, compact entry point.
    Row {
        anchors.top: parent.top
        anchors.right: parent.right
        anchors.rightMargin: 100
        anchors.topMargin: 15

        Item {
            width: 22
            height: 22
            Image {
                id: userSwitch
                height: 22
                width: 22
                source: "images/user.svg"
                fillMode: Image.PreserveAspectFit

                MouseArea {
                    anchors.fill: parent
                    hoverEnabled: true
                    onEntered: userSwitch.source = "images/user-hover.svg"
                    onExited: userSwitch.source = "images/user.svg"
                    onClicked: {
                        userSwitch.source = "images/user-pressed.svg"
                        userPopup.open()
                    }
                }
            }

            Popup {
                id: userPopup
                parent: userSwitch
                x: -width + parent.width
                y: parent.height + 8
                width: 260
                height: Math.min(Math.max(@@COUNT@@, 1) * 52 + 16, 396)
                padding: 8
                modal: false
                focus: true
                closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside

                background: Rectangle {
                    color: Qt.rgba(0.15, 0.16, 0.19, 0.95)
                    radius: 12
                    border.width: 1
                    border.color: Qt.rgba(1, 1, 1, 0.15)
                }

                contentItem: ListView {
                    id: userPopupList
                    anchors.fill: parent
                    clip: true
                    model: @@MODEL@@
                    spacing: 2
                    boundsBehavior: Flickable.StopAtBounds

                    delegate: Item {
                        width: ListView.view.width
                        height: 50

                        Rectangle {
                            anchors.fill: parent
                            radius: 8
                            color: userMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : "transparent"
                        }

                        Rectangle {
                            id: userIconMask
                            anchors.left: parent.left
                            anchors.leftMargin: 6
                            anchors.verticalCenter: parent.verticalCenter
                            width: 38
                            height: 38
                            radius: 19
                            color: "white"
                            visible: false
                        }

                        AnimatedImage {
                            id: userIcon
                            anchors.fill: userIconMask
                            source: model.icon
                            playing: visible
                            sourceSize: Qt.size(38, 38)
                            fillMode: Image.PreserveAspectCrop
                            smooth: true
                            visible: status === Image.Ready
                            layer.enabled: visible
                            layer.effect: OpacityMask {
                                maskSource: userIconMask
                            }
                        }

                        Rectangle {
                            anchors.fill: userIconMask
                            radius: 19
                            color: "#4f9e63"
                            visible: userIcon.status !== Image.Ready

                            Text {
                                anchors.centerIn: parent
                                text: model.name ? model.name.charAt(0).toUpperCase() : "?"
                                color: "white"
                                font.pixelSize: 16
                                font.bold: true
                            }
                        }

                        Column {
                            anchors.left: userIconMask.right
                            anchors.leftMargin: 10
                            anchors.right: parent.right
                            anchors.rightMargin: 8
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 2

                            Text {
                                width: parent.width
                                text: model.name
                                color: "white"
                                font.pixelSize: 14
                                font.weight: Font.DemiBold
                                elide: Text.ElideRight
                            }

                            Text {
                                width: parent.width
                                text: (@@CURRENT@@) ? qsTr("Current user") : qsTr("Switch to")
                                color: Qt.rgba(1, 1, 1, 0.6)
                                font.pixelSize: 11
                                elide: Text.ElideRight
                            }
                        }

                        MouseArea {
                            id: userMouse
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: {
@@CLICK@@
                            }
                        }
                    }
                }
            }
        }
    }

'''


def repair_icon_wrappers(text):
    """Size the wrapper Item around each top-right icon.

    The upstream themes wrap the 22x22 icon in a plain Item without setting
    the Item's own width/height.  Qt 6 culls those zero-sized items from the
    scene graph, so the icons (including the user button added by this
    patcher) never render.  Give every wrapper an explicit size; wrappers
    that are already sized are left untouched.
    """
    for image_id in ("shutdown", "reboot", "userSwitch"):
        pattern = re.compile(
            r"(?P<pre>^[ \t]*Item[ \t]*\{\n(?:[ \t]*\n)*)"
            r"(?P<img>^[ \t]*Image[ \t]*\{\n[ \t]*id:[ \t]*%s\b)"
            % re.escape(image_id),
            re.MULTILINE,
        )

        def add_size(match):
            img = match.group("img")
            indent = re.match(r"[ \t]*", img).group(0)
            return (
                match.group("pre")
                + indent + "width: 22\n"
                + indent + "height: 22\n"
                + img
            )

        text = pattern.sub(add_size, text, count=1)
    return text


def move_session_to_left(text):
    """Anchor the desktop-session selector to the top-left.

    Apple-Sequoia ships the session picker at the top-right; the latest
    avatar bundle places it at the top-left (leftMargin 40, indicator 9).
    This mirrors that layout and is idempotent: a picker that already sits
    on the left is left untouched.
    """
    lines = text.splitlines(keepends=True)
    session = None
    for idx, line in enumerate(lines):
        if re.match(r"^[ \t]*id:[ \t]*session\b", line):
            session = idx
            break
    if session is None:
        return text

    changed = False

    # The Row that wraps the session ComboBox: anchors.rightMargin: 150.
    margin = None
    for idx in range(session, max(session - 40, -1), -1):
        if re.match(r"^[ \t]*anchors\.rightMargin:[ \t]*150[ \t]*$", lines[idx]):
            margin = idx
            break
    if margin is not None:
        for idx in range(margin - 1, max(margin - 6, -1), -1):
            match = re.match(
                r"^([ \t]*)anchors\.right:[ \t]*parent\.right[ \t]*$", lines[idx]
            )
            if match:
                indent = match.group(1)
                lines[idx] = f"{indent}anchors.left: parent.left\n"
                lines[margin] = f"{indent}anchors.leftMargin: 40\n"
                changed = True
                break

    # The ComboBox indicator: anchors.rightMargin: 9.
    for idx in range(session, min(session + 120, len(lines))):
        if not re.match(r"^[ \t]*indicator:[ \t]*Rectangle[ \t]*\{", lines[idx]):
            continue
        margin = None
        for sub in range(idx, min(idx + 12, len(lines))):
            if re.match(r"^[ \t]*anchors\.rightMargin:[ \t]*9[ \t]*$", lines[sub]):
                margin = sub
                break
        if margin is not None:
            for sub in range(margin - 1, max(margin - 6, -1), -1):
                match = re.match(
                    r"^([ \t]*)anchors\.right:[ \t]*parent\.right[ \t]*$",
                    lines[sub],
                )
                if match:
                    indent = match.group(1)
                    lines[sub] = f"{indent}anchors.left: parent.left\n"
                    lines[margin] = f"{indent}anchors.leftMargin: 9\n"
                    changed = True
                    break
        break

    return "".join(lines) if changed else text


def repair_sequoia_session_picker(text):
    """Drop references the Sequoia release does not define.

    The refreshed upstream Main.qml carries leftovers from a variant that
    had a `user` ComboBox: two root properties and the first statement of
    the session delegate's click handler reference `user`, which does not
    exist in this theme.  Clicking a session therefore raises a
    ReferenceError before `session.currentIndex` is updated and the picker
    looks dead.  The popup also sizes itself with `menuitems.count`;
    `menuitems` is scoped to the delegate, so that binding fails too (the
    popup already has an implicit height).  Removing these makes the
    session picker usable again.
    """
    patterns = (
        re.compile(r"^[ \t]*property[ \t]+int[ \t]+lastIndexUser:[ \t]*user\.currentIndex[ \t]*$"),
        re.compile(r"^[ \t]*property[ \t]+string[ \t]+lastNameUser:[ \t]*user\.currentText[ \t]*$"),
        re.compile(
            r'^[ \t]*ava\.source = "/var/lib/AccountsService/icons/" \+ user\.currentText[ \t]*$'
        ),
        re.compile(r"^[ \t]*height:[ \t]*parent\.height[ \t]*\*[ \t]*menuitems\.count[ \t]*$"),
    )
    kept = []
    for line in text.splitlines(keepends=True):
        stripped = line.rstrip("\r\n")
        if any(pattern.match(stripped) for pattern in patterns):
            continue
        kept.append(line)
    return "".join(kept)


def user_block(theme):
    """Return the user-picker block for the Apple-Sequoia theme."""
    if theme == "Apple-Sequoia-v1.Plasma6":
        model = "jUser"
        count = "jUser.count"
        current = "model.name === users.finalLoginUserName"
        click = "\n".join(
            (
                "users.lastNameUser = model.name",
                "userPopup.close()",
                "listuser.visible = false",
                "ava.visible = true",
                "password.forceActiveFocus()",
            )
        )
    else:
        return None

    click = "\n".join(" " * 32 + line if line else "" for line in click.splitlines())
    return (
        USER_BLOCK_TEMPLATE.replace("@@COUNT@@", count)
        .replace("@@MODEL@@", model)
        .replace("@@CURRENT@@", current)
        .replace("@@CLICK@@", click)
    )


def read(path):
    with open(path, encoding="utf-8", newline="") as handle:
        return handle.read()


def write_preserving(path, text):
    """Write atomically, preserving mode and (when root) ownership."""
    directory = os.path.dirname(path)
    st = os.stat(path)
    fd, tmp = tempfile.mkstemp(prefix=".mksddm-controls-", dir=directory)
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
    dest = f"{path}.bak-mksddm-{stamp}"
    n = 1
    while os.path.exists(dest):
        dest = f"{path}.bak-mksddm-{stamp}-{n}"
        n += 1
    shutil.copy2(path, dest)
    st = os.stat(path)
    try:
        os.chown(dest, st.st_uid, st.st_gid)
    except PermissionError:
        pass
    return dest


def lockscreen_needs_removal(path):
    text = read(path)
    return TOP_MARKER in text or MODEL_START in text or "switchUserModel" in text


def remove_lockscreen(path):
    text = read(path)
    original = text
    start = text.find(TOP_MARKER)
    end = text.find(LOGIN_MARKER)
    if start != -1 and end != -1 and end > start:
        text = text[:start] + text[end:]

    start = text.find(MODEL_START)
    end = text.find(MODEL_END)
    if start != -1 and end != -1 and end > start:
        text = text[:start] + text[end:]

    for line in (
        "import org.kde.plasma.private.sessions\n",
        "import org.kde.plasma.workspace.dbus as DBus\n",
    ):
        text = text.replace(line, "")

    if text == original:
        return None
    dest = backup(path)
    write_preserving(path, text)
    return dest


def theme_is_patched(theme_dir):
    text = read(os.path.join(theme_dir, "Main.qml"))
    return "id: userSwitch" in text


def needs_wrapper_fix(theme_dir):
    text = read(os.path.join(theme_dir, "Main.qml"))
    return repair_icon_wrappers(text) != text


def theme_needs_session_move(theme_dir, theme_name):
    if theme_name != "Apple-Sequoia-v1.Plasma6":
        return False
    text = read(os.path.join(theme_dir, "Main.qml"))
    return move_session_to_left(text) != text


def theme_needs_session_repair(theme_dir, theme_name):
    if theme_name != "Apple-Sequoia-v1.Plasma6":
        return False
    text = read(os.path.join(theme_dir, "Main.qml"))
    return repair_sequoia_session_picker(text) != text


def missing_assets(theme_dir):
    images = os.path.join(theme_dir, "images")
    return [name for name in ASSET_NAMES if not os.path.isfile(os.path.join(images, name))]


def patch_theme(theme_dir, theme_name, assets_dir):
    main = os.path.join(theme_dir, "Main.qml")
    text = read(main)
    block = user_block(theme_name)
    if block is None:
        return None, [], False
    changed = False
    backups = []

    if "id: userSwitch" not in text:
        if SHUTDOWN_MARKER not in text:
            raise RuntimeError(f"shutdown icon marker not found in {main}")
        text = text.replace(SHUTDOWN_MARKER, block + SHUTDOWN_MARKER, 1)
        changed = True

    if "        anchors.rightMargin: 110\n" in text:
        text = text.replace(
            "        anchors.rightMargin: 110\n",
            "        anchors.rightMargin: 150\n",
            1,
        )
        changed = True

    repaired = repair_icon_wrappers(text)
    if repaired != text:
        text = repaired
        changed = True

    if theme_name == "Apple-Sequoia-v1.Plasma6":
        repaired_picker = repair_sequoia_session_picker(text)
        if repaired_picker != text:
            text = repaired_picker
            changed = True
        moved = move_session_to_left(text)
        if moved != text:
            text = moved
            changed = True

    images = os.path.join(theme_dir, "images")
    if not os.path.isdir(images):
        raise RuntimeError(f"missing theme images directory: {images}")
    # Validate every source asset before touching Main.qml, so a wrong
    # --assets-dir cannot leave a theme half-patched.
    for name in ASSET_NAMES:
        source = os.path.join(assets_dir, name)
        if not os.path.isfile(source):
            raise RuntimeError(f"missing lock-screen asset: {source}")

    if changed:
        backups.append(backup(main))
        write_preserving(main, text)

    copied = []
    for name in ASSET_NAMES:
        source = os.path.join(assets_dir, name)
        dest = os.path.join(images, name)
        if os.path.isfile(dest):
            continue
        shutil.copy2(source, dest)
        os.chmod(dest, 0o644)
        copied.append(dest)

    return backups, copied, changed


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--lockscreen", default=DEFAULT_LOCKSCREEN)
    parser.add_argument(
        "--theme-only",
        action="store_true",
        help="only patch the SDDM themes, leave the lock screen untouched",
    )
    parser.add_argument("--themes-root", default=DEFAULT_THEMES_ROOT)
    parser.add_argument(
        "--themes",
        default=",".join(DEFAULT_THEMES),
        help="comma-separated theme directory names (default: Apple-Sequoia)",
    )
    parser.add_argument("--assets-dir", default=None)
    args = parser.parse_args()
    if not args.apply:
        args.list = True

    assets_dir = args.assets_dir or os.path.join(
        os.path.dirname(args.lockscreen), "assets", "images"
    )
    themes = [name.strip() for name in args.themes.split(",") if name.strip()]

    lock_exists = False
    if not args.theme_only:
        lock_exists = os.path.isfile(args.lockscreen)
        if not lock_exists:
            print(f"lockscreen\t{args.lockscreen}\tmissing")
        elif lockscreen_needs_removal(args.lockscreen):
            print(f"lockscreen\t{args.lockscreen}\tremove-controls")
        else:
            print(f"lockscreen\t{args.lockscreen}\talready-clean")

    for theme in themes:
        theme_dir = os.path.join(args.themes_root, theme)
        if not os.path.isfile(os.path.join(theme_dir, "Main.qml")):
            print(f"theme\t{theme}\tmissing")
            continue
        actions = []
        if not theme_is_patched(theme_dir):
            actions.append("add-user-controls")
        if needs_wrapper_fix(theme_dir):
            actions.append("repair-icon-wrappers")
        if theme_needs_session_repair(theme_dir, theme):
            actions.append("repair-session-picker")
        if theme_needs_session_move(theme_dir, theme):
            actions.append("move-session-left")
        status = "+".join(actions) if actions else "already-patched"
        print(f"theme\t{theme}\t{status}")
        missing = missing_assets(theme_dir)
        print(f"assets\t{theme}\t{','.join(missing) if missing else 'present'}")

    if args.apply:
        if not args.theme_only:
            if lock_exists:
                dest = remove_lockscreen(args.lockscreen)
                print(f"lock-screen controls: {'removed; backup: ' + dest if dest else 'already removed'}")
            else:
                print(f"warning: lock screen QML not found: {args.lockscreen}", file=sys.stderr)

        for theme in themes:
            theme_dir = os.path.join(args.themes_root, theme)
            if not os.path.isfile(os.path.join(theme_dir, "Main.qml")):
                print(f"warning: theme not found: {theme}", file=sys.stderr)
                continue
            backups, copied, changed = patch_theme(theme_dir, theme, assets_dir)
            if changed:
                print(f"{theme}: patched; backup(s): " + ", ".join(backups))
            else:
                print(f"{theme}: already patched")
            for path in copied:
                print(f"{theme}: installed asset: {path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
