#!/usr/bin/env bash
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$DIR")"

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

# GNOME application launcher (desktop-user scoped, no sudo needed -- this
# runs corsair_settings.py, not the root-owned corsairmanager service, so
# it belongs in the user's own applications, not a system one).
# __PROJECT_DIR__ is substituted the same way setup_mousemacros.sh does it
# for corsairmousemacros.service, since Exec= needs an absolute path (a
# .desktop file has no working directory of its own to resolve a relative
# one against).
#
# Icon: setup/corsair-settings.svg is the editable source -- edit that file
# (or replace it wholesale, same filename) to reskin it. It's installed as
# a PNG (setup/corsair-settings.png, generated FROM the SVG's design, kept
# in sync by hand) rather than the SVG itself, though: confirmed 2026-09-01
# this system's gdk-pixbuf has a broken SVG loader (present, registered in
# its own loaders.cache, dlopen succeeds -- and GdkPixbuf.Pixbuf still
# can't decode any SVG, including this one). Installing the SVG left the
# launcher with no visible icon at all. PNG sidesteps that renderer
# entirely. If you edit corsair-settings.svg, regenerate the PNG to match
# (any SVG-to-PNG path outside gdk-pixbuf works, e.g. a browser screenshot,
# or fix the system loader first -- `sudo apt install --reinstall
# librsvg2-common libgdk-pixbuf-2.0-0` is the standard remedy, untested
# here since it needs sudo) before re-running this script.
mkdir -p "$HOME/.local/share/applications" "$HOME/.local/share/icons/hicolor/128x128/apps"
install -m 644 "$DIR/corsair-settings.png" "$HOME/.local/share/icons/hicolor/128x128/apps/corsair-settings.png"
sed "s|__PROJECT_DIR__|$PROJECT_DIR|g" "$DIR/corsair-settings.desktop" > "$HOME/.local/share/applications/corsair-settings.desktop"
chmod +x "$PROJECT_DIR/CorsairSettings.sh"
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
gtk-update-icon-cache "$HOME/.local/share/icons/hicolor" 2>/dev/null || true
echo "Installed 'Corsair Settings' to the GNOME application launcher."
