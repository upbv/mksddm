#!/usr/bin/env python3
"""Move the lock-screen top-right controls to the SDDM login theme.

The Plasma Sequoia lock screen gets a compact top-right row with a user
switcher, reboot and shutdown.  That switcher proved unreliable for users
without an existing session, so this tool:
  * removes the top-right user/reboot/shutdown row and user popup from the
    Plasma lock screen;
  * adds a top-right user button + user popup to the Apple-Sequoia SDDM theme,
    keeping its existing reboot/shutdown icons and its bottom avatar user list.

Both operations are idempotent.  Run --apply as root for the system theme; the
lock-screen file keeps its original owner when run as root.

Usage:
    python3 patch-sddm-controls.py --list
    sudo python3 patch-sddm-controls.py --apply
"""

import argparse
import os
import shutil
import sys
import tempfile
import time

DEFAULT_LOCKSCREEN = os.path.expanduser(
    "~/.local/share/plasma/shells/org.kde.plasma.desktop/contents/lockscreen/LockScreen.qml"
)
DEFAULT_THEME = "/usr/share/sddm/themes/Apple-Sequoia-v1.Plasma6"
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

USER_BLOCK = r'''    // Top-right user switcher.  The bottom avatar still opens the theme's
    // built-in user list; this is a second, compact entry point.
    Row {
        anchors.top: parent.top
        anchors.right: parent.right
        anchors.rightMargin: 100
        anchors.topMargin: 15

        Item {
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
                        if (listuser.visible) {
                            listuser.visible = false
                            ava.visible = true
                        }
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
                height: Math.min(Math.max(jUser.count, 1) * 52 + 16, 396)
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
                    model: jUser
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
                                text: model.name === users.finalLoginUserName ? qsTr("Current user") : qsTr("Switch to")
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
                                users.lastNameUser = model.name
                                userPopup.close()
                                listuser.visible = false
                                ava.visible = true
                                password.forceActiveFocus()
                            }
                        }
                    }
                }
            }
        }
    }

'''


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


def assets_missing(theme_dir):
    images = os.path.join(theme_dir, "images")
    return [name for name in ASSET_NAMES if not os.path.isfile(os.path.join(images, name))]


def patch_theme(theme_dir, assets_dir):
    main = os.path.join(theme_dir, "Main.qml")
    text = read(main)
    original = text
    changed = False
    backups = []

    if "id: userSwitch" not in text:
        if SHUTDOWN_MARKER not in text:
            raise RuntimeError("shutdown icon marker not found in Main.qml")
        text = text.replace(SHUTDOWN_MARKER, USER_BLOCK + SHUTDOWN_MARKER, 1)
        changed = True

    if "        anchors.rightMargin: 110\n" in text:
        text = text.replace(
            "        anchors.rightMargin: 110\n",
            "        anchors.rightMargin: 150\n",
            1,
        )
        changed = True

    if changed:
        backups.append(backup(main))
        write_preserving(main, text)

    images = os.path.join(theme_dir, "images")
    if not os.path.isdir(images):
        raise RuntimeError(f"missing theme images directory: {images}")
    copied = []
    for name in ASSET_NAMES:
        source = os.path.join(assets_dir, name)
        dest = os.path.join(images, name)
        if not os.path.isfile(source):
            raise RuntimeError(f"missing lock-screen asset: {source}")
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
    parser.add_argument("--theme-dir", default=DEFAULT_THEME)
    parser.add_argument("--assets-dir", default=None)
    args = parser.parse_args()
    if not args.apply:
        args.list = True

    assets_dir = args.assets_dir or os.path.join(
        os.path.dirname(args.lockscreen), "assets", "images"
    )

    lock_exists = os.path.isfile(args.lockscreen)
    theme_exists = os.path.isfile(os.path.join(args.theme_dir, "Main.qml"))
    print(f"lockscreen\t{args.lockscreen}\t{'remove-controls' if lock_exists and lockscreen_needs_removal(args.lockscreen) else 'already-clean' if lock_exists else 'missing'}")
    print(f"theme\t{args.theme_dir}\t{'already-patched' if theme_exists and theme_is_patched(args.theme_dir) else 'add-user-controls' if theme_exists else 'missing'}")
    missing = assets_missing(args.theme_dir) if theme_exists else ASSET_NAMES
    print(f"assets\t{assets_dir}\t{','.join(missing) if missing else 'present'}")

    if args.apply:
        if lock_exists:
            dest = remove_lockscreen(args.lockscreen)
            if dest:
                print(f"removed lock-screen controls; backup: {dest}")
            else:
                print("lock-screen controls already removed")
        else:
            print(f"warning: lock screen QML not found: {args.lockscreen}", file=sys.stderr)

        if not theme_exists:
            print(f"error: theme not found: {args.theme_dir}", file=sys.stderr)
            return 1
        backups, copied, changed = patch_theme(args.theme_dir, assets_dir)
        if changed:
            print("patched SDDM theme; backup(s): " + ", ".join(backups))
        else:
            print("SDDM theme already patched")
        for path in copied:
            print(f"installed asset: {path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
