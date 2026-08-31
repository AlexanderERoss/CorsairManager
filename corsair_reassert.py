"""Corsair software-control handoff reassert helper.

Corsair V2 keyboards/mice need an explicit handoff to switch into
host-driven "Direct" mode (SetRenderMode(SW)+LightingControl), and a
saved color layout is only ever applied by an actual SDK client
connecting and calling set_colors -- a bare openrgb-corsairmanager
restart re-establishes the handoff but never re-applies colors by
itself. reassert_handoff() below does both: force-reselect Direct mode
(server-side this re-triggers the self-healing SetRenderMode/
LightingControl re-assert added in the patched OpenRGB fork, commit
cce49c8f -- see README "The patched OpenRGB build"), then reapply the
saved LED colors from ~/.config/corsairsettings/.

Used by setup/corsair-boot-restart-cycle.sh (as root, via the venv
python3, after its 3 boot-time restarts of openrgb-corsairmanager --
see that script and openrgb-corsairmanager-boot-cycle.timer/.service).
Plain SDK client over 127.0.0.1:6742, no root needed by this module
itself -- it's the caller (root, via systemd) that needs elevated
access to restart the service; this file only ever talks to the
already-listening SDK port.

History: this used to be corsair_handoff_watchdog.py, which additionally
ran as a background thread inside corsairmousemacros.service doing
continuous suspend/resume-gap detection and its own startup push. That
was removed 2026-08-31 at the user's request, in favor of relying solely
on the boot-time restart cycle -- see system_changes.txt and MEMORY.md
for the history of what was tried (continuous 5s reassert forever
wedged the server; a plain suspend/resume detector worked but was cut
for simplicity along with everything else once the boot-cycle mechanism
proved reliable on its own). Trade-off worth knowing: RGB reverting
after a suspend/resume is no longer auto-recovered -- that needs a
manual fix again (relaunch corsair_settings.py, or run
reassert_handoff() from this module directly) unless that capability is
deliberately re-added later.
"""
import json
import os
import sys
from pathlib import Path

from openrgb import OpenRGBClient
from openrgb.utils import DeviceType, RGBColor

OPENRGB_HOST = "127.0.0.1"
OPENRGB_PORT = 6742
CLIENT_NAME = "CorsairReassert"
# Hardcoded to this project's one desktop user rather than Path.home(),
# same convention as the root-context shell scripts in setup/. The
# boot-cycle service runs this as root (no User= in
# openrgb-corsairmanager-boot-cycle.service), where Path.home() is /root
# -- the real config is invisible there, load_colors() returns {}, and
# every LED silently falls back to #ffffff. That is exactly what turned
# the whole keyboard white on the 2026-08-31 boot test while the log
# still cheerfully reported "115 LEDs reapplied". It never showed up in
# manual testing because plain `sudo` on Ubuntu preserves HOME, so
# Path.home() stayed /home/aer there; only systemd exposed it.
# CORSAIR_CONFIG_DIR overrides, for anyone running this as another user.
CONFIG_DIR = Path(
    os.environ.get("CORSAIR_CONFIG_DIR", "/home/aer/.config/corsairsettings")
)


def load_colors(fname):
    try:
        with open(CONFIG_DIR / fname) as f:
            data = json.load(f)
            return data.get("leds", {})
    except (OSError, json.JSONDecodeError):
        # OSError (not just FileNotFoundError) so an unreadable file --
        # e.g. running as a user without access to the config -- falls back
        # to the warning path below rather than crashing the whole push.
        return {}


def hex_to_rgbcolor(hexval):
    hexval = hexval.lstrip("#")
    return RGBColor(int(hexval[0:2], 16), int(hexval[2:4], 16), int(hexval[4:6], 16))


def reassert_handoff():
    """Force Direct mode + reapply saved colors on every present device.
    Same recovery steps confirmed working by hand 2026-08-31.

    Returns True only if the server was reachable and every device found
    was successfully reasserted (False on a connection failure, or if any
    individual device errored).
    """
    print("Reasserting software-control handoff...", file=sys.stderr, flush=True)
    try:
        client = OpenRGBClient(
            address=OPENRGB_HOST, port=OPENRGB_PORT, name=CLIENT_NAME, protocol_version=3
        )
    except Exception as e:
        print(f"  openrgb-corsairmanager unreachable ({e})", file=sys.stderr, flush=True)
        return False

    targets = [
        (next((d for d in client.devices if d.type == DeviceType.KEYBOARD), None),
         "keyboard_colors.json"),
        (next((d for d in client.devices if d.type == DeviceType.MOUSE), None),
         "mouse_colors.json"),
    ]
    all_ok = True
    found_any = False
    for device, fname in targets:
        if device is None:
            continue
        found_any = True
        try:
            device.set_mode("Direct")
            saved = load_colors(fname)
            if not saved:
                # Every LED would silently take the #ffffff fallback and the
                # device would come up pure white while this still reported
                # a healthy "N LEDs reapplied" -- exactly how the root/HOME
                # bug above hid itself. Say so loudly instead.
                print(f"  WARNING: no saved colors found in {CONFIG_DIR / fname} "
                      f"-- {device.name} will be set to white",
                      file=sys.stderr, flush=True)
                all_ok = False
            colors = [hex_to_rgbcolor(saved.get(led.name, "#ffffff")) for led in device.leds]
            device.set_colors(colors)
            print(f"  {device.name}: handoff re-asserted, {len(colors)} LEDs reapplied",
                  file=sys.stderr, flush=True)
        except Exception as e:
            print(f"  {device.name}: failed to reassert ({e})", file=sys.stderr, flush=True)
            all_ok = False

    try:
        client.disconnect()
    except Exception:
        pass

    if not found_any:
        print("  no keyboard or mouse found", file=sys.stderr, flush=True)
    return all_ok and found_any


if __name__ == "__main__":
    # Runnable directly so the shell scripts can just invoke this file
    # rather than each embedding their own `python3 -c "import ..."` block.
    # Exit status reflects whether the push actually landed.
    sys.exit(0 if reassert_handoff() else 1)
