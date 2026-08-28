#!/usr/bin/env python3
"""Corsair Scimitar RGB Elite numberpad macro daemon.

The mouse's 12-button numberpad grid doesn't surface as standard input
events at all -- it's a proprietary Corsair channel on the mouse's vendor
HID interface (interface 2), reverse-engineered by capturing raw reports
while pressing each button in turn (see system_changes.txt for the
investigation). Nothing based on /dev/input/eventN (evtest,
input-remapper, etc.) can see these presses, so this daemon reads that
raw hidraw interface directly and decodes the bitmask itself.

Which /dev/hidrawN node that is is NOT stable -- the kernel assigns
hidraw numbers in USB detection order, which depends on physical port /
topology, not device identity, so it can (and does, confirmed
2026-08-28) shift after any replug, port swap, or reboot, landing on a
completely different interface of the same device or even a different
device entirely. So this looks the right device up dynamically at every
startup via sysfs (vendor/product ID + USB interface number) instead of
trusting a fixed path.

Deliberately a separate, desktop-user-scoped systemd --user service (see
setup/corsairmousemacros.service), not part of corsairmanager: it needs
the desktop session (DISPLAY) to inject keystrokes and run commands as
you, which the isolated corsairmanager system account can't do anyway --
and per this project's security model, corsairmanager stays scoped to
RGB output only, never raw button/keystroke input.
"""
import json
import subprocess
import sys
import time
from pathlib import Path

MOUSE_VENDOR_ID = "1b1c"  # Corsair
MOUSE_PRODUCT_ID = "1be3"  # Scimitar RGB Elite
NUMBERPAD_INTERFACE = "02"  # bInterfaceNumber; see setup/63-corsair-mousemacros.rules
REPORT_SIZE = 64
MACROS_FILE = Path.home() / ".config" / "corsairsettings" / "mouse_macros.json"
REOPEN_DELAY_SECONDS = 5


def find_hidraw_device():
    """Locate the mouse's numberpad hidraw node by vendor/product ID and
    USB interface number, not by a fixed /dev/hidrawN path (see module
    docstring -- that path isn't stable across replugs/reboots).
    Returns a Path, or None if the device isn't currently present.
    """
    for hidraw_dir in sorted(Path("/sys/class/hidraw").glob("hidraw*")):
        try:
            hid_device_dir = (hidraw_dir / "device").resolve()
            iface_dir = hid_device_dir.parent
            usb_device_dir = iface_dir.parent

            iface_num = (iface_dir / "bInterfaceNumber").read_text().strip()
            vendor_id = (usb_device_dir / "idVendor").read_text().strip()
            product_id = (usb_device_dir / "idProduct").read_text().strip()
        except (FileNotFoundError, NotADirectoryError, OSError):
            continue

        if (vendor_id, product_id, iface_num) == (MOUSE_VENDOR_ID, MOUSE_PRODUCT_ID, NUMBERPAD_INTERFACE):
            return Path("/dev") / hidraw_dir.name

    return None

# (byte_index, bit_mask) for each of the 12 numberpad buttons. Report layout
# confirmed by capture: byte0=0x00, byte1=0x02 (fixed header), then a
# sequential bitmask starting at bit 5 of byte2 -- buttons 1-3 are byte2
# bits 5-7, buttons 4-11 are byte3 bits 0-7, button 12 is byte4 bit 0.
BUTTON_BITS = {
    1: (2, 0x20), 2: (2, 0x40), 3: (2, 0x80),
    4: (3, 0x01), 5: (3, 0x02), 6: (3, 0x04), 7: (3, 0x08),
    8: (3, 0x10), 9: (3, 0x20), 10: (3, 0x40), 11: (3, 0x80),
    12: (4, 0x01),
}


def load_macros():
    try:
        with open(MACROS_FILE, "r") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def decode_pressed(report):
    pressed = set()
    for button, (byte_idx, mask) in BUTTON_BITS.items():
        if byte_idx < len(report) and report[byte_idx] & mask:
            pressed.add(button)
    return pressed


def fire_keys(sequence):
    for chord in sequence:
        subprocess.run(["xdotool", "key", "--clearmodifiers", "+".join(chord)], check=False)


def fire_command(command):
    subprocess.Popen(["bash", "-c", command])


def fire(button, macros):
    entry = macros.get(str(button))
    if entry is None:
        print(f"Button {button} pressed (no macro configured)", file=sys.stderr, flush=True)
        return
    print(f"Button {button} pressed -> {entry}", file=sys.stderr, flush=True)
    if entry.get("type") == "keys":
        fire_keys(entry.get("sequence", []))
    elif entry.get("type") == "command":
        fire_command(entry.get("command", ""))


def run():
    hidraw_device = find_hidraw_device()
    if hidraw_device is None:
        raise FileNotFoundError(
            f"no hidraw device found for {MOUSE_VENDOR_ID}:{MOUSE_PRODUCT_ID} "
            f"interface {NUMBERPAD_INTERFACE} (mouse unplugged or not yet enumerated?)"
        )

    previous_pressed = set()
    with open(hidraw_device, "rb") as dev:
        print(f"Listening on {hidraw_device}", file=sys.stderr, flush=True)
        while True:
            report = dev.read(REPORT_SIZE)
            if not report:
                return
            pressed = decode_pressed(report)
            newly_pressed = pressed - previous_pressed
            if newly_pressed:
                macros = load_macros()
                for button in sorted(newly_pressed):
                    fire(button, macros)
            previous_pressed = pressed


def main():
    while True:
        try:
            run()
        except (FileNotFoundError, OSError) as e:
            print(
                f"numberpad hidraw device unavailable ({e}); retrying in {REOPEN_DELAY_SECONDS}s",
                file=sys.stderr, flush=True,
            )
        time.sleep(REOPEN_DELAY_SECONDS)


if __name__ == "__main__":
    main()
