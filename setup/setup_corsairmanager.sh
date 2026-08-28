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
sudo install -o root -g root -m 644 "$DIR/62-corsair-corsairmanager.rules" /etc/udev/rules.d/62-corsair-corsairmanager.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=usb --subsystem-match=hidraw
# also fire the ACTION=="add" restart rules against the already-connected
# Corsair devices (plain `trigger` uses action "change", which they don't match)
sudo udevadm trigger --action=add --subsystem-match=hidraw --property-match=ID_VENDOR_ID=1b1c
sudo install -o root -g root -m 644 "$DIR/openrgb-corsairmanager.service" /etc/systemd/system/openrgb-corsairmanager.service
sudo systemctl daemon-reload
sudo systemctl enable openrgb-corsairmanager.service
sudo systemctl restart openrgb-corsairmanager.service
sleep 2
sudo systemctl status openrgb-corsairmanager.service --no-pager
