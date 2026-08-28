#!/usr/bin/env bash
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$DIR")"

sudo install -o root -g root -m 644 "$DIR/63-corsair-mousemacros.rules" /etc/udev/rules.d/63-corsair-mousemacros.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=usb --subsystem-match=hidraw

mkdir -p "$HOME/.config/systemd/user"
sed "s|__PROJECT_DIR__|$PROJECT_DIR|g" "$DIR/corsairmousemacros.service" > "$HOME/.config/systemd/user/corsairmousemacros.service"

systemctl --user daemon-reload
systemctl --user enable --now corsairmousemacros.service
sleep 1
systemctl --user status corsairmousemacros.service --no-pager
