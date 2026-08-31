#!/usr/bin/env bash
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$DIR")"

sudo install -o root -g root -m 644 "$DIR/63-corsair-mousemacros.rules" /etc/udev/rules.d/63-corsair-mousemacros.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=usb --subsystem-match=hidraw

# ydotool (installed via README step 1) ships its own udev rule for
# /dev/uinput (group "input") and its own ydotool.service unit -- both
# just need the desktop user in that group and the service enabled, not
# anything this project provides itself. Keystroke macros go through
# ydotool rather than xdotool specifically to avoid GNOME/Mutter routing
# X11 XTest fake-input through the RemoteDesktop portal, which prompted a
# "Remote Desktop / Allow Remote Interaction / Share" dialog on every
# single macro press (a fresh, unreusable portal session each time) --
# see system_changes.txt.
NEEDS_RELOGIN=0
if ! groups "$USER" | grep -qw input; then
    sudo usermod -aG input "$USER"
    NEEDS_RELOGIN=1
fi
systemctl --user enable --now ydotool.service

mkdir -p "$HOME/.config/systemd/user"
sed "s|__PROJECT_DIR__|$PROJECT_DIR|g" "$DIR/corsairmousemacros.service" > "$HOME/.config/systemd/user/corsairmousemacros.service"

systemctl --user daemon-reload
systemctl --user enable --now corsairmousemacros.service
sleep 1
systemctl --user status corsairmousemacros.service --no-pager

if [ "$NEEDS_RELOGIN" = "1" ]; then
    echo
    echo "Added $USER to the 'input' group (needed for ydotool/uinput access)."
    echo "Group membership only takes effect in a NEW session -- log out and"
    echo "back in (or reboot) before keystroke macros will actually fire."
fi
