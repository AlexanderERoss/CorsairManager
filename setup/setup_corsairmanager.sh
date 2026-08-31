#!/usr/bin/env bash
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if ! id -u corsairmanager >/dev/null 2>&1; then
    sudo useradd --system --no-create-home --shell /usr/sbin/nologin corsairmanager
else
    echo "corsairmanager user already exists, skipping useradd"
fi
sudo install -d -o corsairmanager -g corsairmanager -m 750 /var/lib/corsairmanager
sudo install -o root -g root -m 755 "$DIR/openrgb-corsairmanager" /usr/local/bin/openrgb-corsairmanager
sudo install -o root -g root -m 755 "$DIR/corsair-boot-restart-cycle.sh" /usr/local/bin/corsair-boot-restart-cycle.sh
sudo install -o root -g root -m 644 "$DIR/62-corsair-corsairmanager.rules" /etc/udev/rules.d/62-corsair-corsairmanager.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=usb --subsystem-match=hidraw
sudo install -o root -g root -m 644 "$DIR/openrgb-corsairmanager.service" /etc/systemd/system/openrgb-corsairmanager.service
sudo install -o root -g root -m 644 "$DIR/openrgb-corsairmanager-boot-cycle.service" /etc/systemd/system/openrgb-corsairmanager-boot-cycle.service
sudo install -o root -g root -m 644 "$DIR/openrgb-corsairmanager-boot-cycle.timer" /etc/systemd/system/openrgb-corsairmanager-boot-cycle.timer
sudo systemctl daemon-reload
sudo systemctl enable openrgb-corsairmanager.service
sudo systemctl enable --now openrgb-corsairmanager-boot-cycle.timer
sudo systemctl restart openrgb-corsairmanager.service
sleep 2
sudo systemctl status openrgb-corsairmanager.service --no-pager

# A restart on its own only re-establishes the software-control handoff --
# it never re-applies saved colors (only an SDK client calling set_colors
# does that). The boot-cycle timer handles this at boot, but nothing
# follows up a manual run of this script, so without this the script would
# leave the keyboard/mouse dark every time it's run. Runs as the desktop
# user (not root) so it reads ~/.config/corsairsettings naturally.
"$DIR/../.venv/bin/python3" "$DIR/../corsair_reassert.py"
