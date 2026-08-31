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
the desktop session (DISPLAY, for command macros that open GUI apps) and
uinput access (for keystroke macros, see fire_keys() below) to act as
you, which the isolated corsairmanager system account can't do anyway --
and per this project's security model, corsairmanager stays scoped to
RGB output only, never raw button/keystroke input.

Keystroke macros go through ydotool (/dev/uinput), not xdotool (X11
XTest) -- on this project's GNOME/Wayland setup, XTest fake input from a
non-interactive process like this one gets routed through Mutter's
RemoteDesktop portal, which popped up a "Remote Desktop / Allow Remote
Interaction / Share" consent dialog on literally every single macro
press (a fresh, never-reused portal session each time, confirmed via
`journalctl --user -u xdg-desktop-portal-gnome` logging "Failed to
associate portal window with parent window" at the exact same second as
each press). ydotool writes directly to the kernel uinput device instead
-- the same path a real hardware keyboard uses -- so there's no X11, no
portal, and no dialog. Requires the ydotool package (ships its own udev
rule + `ydotoold` systemd --user service) and desktop-user membership in
the `input` group; see README "Numberpad macro daemon".

RGB handoff recovery lives entirely outside this daemon now (see
setup/corsair-boot-restart-cycle.sh, run by
openrgb-corsairmanager-boot-cycle.timer at boot) -- this file used to
also run a suspend/resume RGB self-heal watchdog thread, removed
2026-08-31 at the user's request (its automatic detection was never
actually confirmed to fire on a real suspend/resume, only unit-tested
with simulated timestamps -- see MEMORY.md and system_changes.txt).
Trade-off: RGB reverting after a suspend/resume now needs a manual fix
again (relaunch corsair_settings.py) rather than self-healing.
"""
import json
import os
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

# X11 keysym name (as captured by corsair_settings.py's MacroRecorderDialog,
# via Tkinter's event.keysym) -> Linux KEY_* numeric code (as required by
# `ydotool key`, which -- unlike xdotool -- takes raw uinput keycodes, not
# symbolic names). Values pulled directly from this machine's
# /usr/include/linux/input-event-codes.h, not guessed from memory. Only
# covers keys realistically usable in a numberpad macro; extend as needed
# if a recorded chord logs an "unknown key" warning (see fire_keys()).
KEYSYM_TO_KEYCODE = {
    # Letters
    **{c: code for c, code in zip(
        "qwertyuiopasdfghjklzxcvbnm",
        [16, 17, 18, 19, 20, 21, 22, 23, 24, 25,
         30, 31, 32, 33, 34, 35, 36, 37, 38,
         44, 45, 46, 47, 48, 49, 50],
    )},
    # Top-row digits
    "1": 2, "2": 3, "3": 4, "4": 5, "5": 6,
    "6": 7, "7": 8, "8": 9, "9": 10, "0": 11,
    # Punctuation (X11 keysym name -> code)
    "minus": 12, "equal": 13, "grave": 41, "backslash": 43,
    "bracketleft": 26, "bracketright": 27, "semicolon": 39,
    "apostrophe": 40, "comma": 51, "period": 52, "slash": 53,
    # Whitespace / editing
    "space": 57, "Return": 28, "BackSpace": 14, "Tab": 15,
    "Escape": 1, "Delete": 111, "Insert": 110,
    # Navigation
    "Home": 102, "End": 107, "Prior": 104, "Next": 109,
    "Left": 105, "Right": 106, "Up": 103, "Down": 108,
    # Modifiers
    "Control_L": 29, "Control_R": 97, "Shift_L": 42, "Shift_R": 54,
    "Alt_L": 56, "Alt_R": 100, "Super_L": 125, "Super_R": 126,
    "Caps_Lock": 58, "Num_Lock": 69, "Menu": 139,
    # Function keys
    **{f"F{n}": code for n, code in zip(
        range(1, 13), [59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 87, 88],
    )},
    # Numpad
    "KP_0": 82, "KP_1": 79, "KP_2": 80, "KP_3": 81, "KP_4": 75,
    "KP_5": 76, "KP_6": 77, "KP_7": 71, "KP_8": 72, "KP_9": 73,
    "KP_Enter": 96, "KP_Add": 78, "KP_Subtract": 74,
    "KP_Multiply": 55, "KP_Divide": 98, "KP_Decimal": 83,
}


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


# Physical-key swap caused by GNOME's "ctrl:swapcaps" XKB option (see
# ctrl_swapcaps_active()) -- when it's active, sending the code that's
# normally Left Control actually functions as Caps Lock on this machine,
# and vice versa, so compensate by sending the *other* physical key's code
# to get the intended logical function.
_SWAPCAPS_KEYSYM_SWAP = {"Control_L": "Caps_Lock", "Caps_Lock": "Control_L"}


def ctrl_swapcaps_active():
    """True if GNOME's "swap Ctrl and Caps Lock" XKB option is currently
    active (`gsettings get org.gnome.desktop.input-sources xkb-options`
    containing "ctrl:swapcaps"). Confirmed 2026-08-31: this is set on this
    machine, and explained a real bug -- it's an XKB keymap-level remap,
    so it applies to ydotool's synthetic uinput events exactly the same as
    real hardware. A macro recorded/intended as "Control_L + w" was
    sending KEY_LEFTCTRL, which actually functioned as Caps Lock, toggling
    it on and typing a literal "W" instead of performing Ctrl+W.

    Checked fresh via gsettings on every fire_keys() call rather than
    cached at import time, so a macro adapts immediately if the user
    changes this setting later without needing the daemon restarted.
    """
    try:
        result = subprocess.run(
            ["gsettings", "get", "org.gnome.desktop.input-sources", "xkb-options"],
            capture_output=True, text=True, timeout=2, check=False,
        )
        return "ctrl:swapcaps" in result.stdout
    except Exception:
        return False


def keycode_for(key):
    """Look up a recorded X11 keysym in KEYSYM_TO_KEYCODE, tolerating case.

    Recording a letter while a modifier (e.g. Control) is held can capture
    the *shifted* keysym (e.g. "W") for what's physically the same key as
    the unshifted one ("w") -- confirmed 2026-08-29: a Control_L+w macro,
    re-recorded, came back as ['Control_L', 'W'] and silently dropped ever
    since, because only lowercase letters were ever in the table. A letter
    keycode is the same physical key regardless of case, so fall back to
    the lowercase form for single-letter keysyms before giving up. This
    doesn't attempt to handle shifted *symbol* keysyms (e.g. "exclam" for
    Shift+1) -- those aren't case variants of an existing entry, they'd
    need their own KEYSYM_TO_KEYCODE entries if a macro ever needs one.
    """
    code = KEYSYM_TO_KEYCODE.get(key)
    if code is not None:
        return code
    if len(key) == 1 and key.isalpha():
        return KEYSYM_TO_KEYCODE.get(key.lower())
    return None


def fire_keys(sequence):
    swapcaps = ctrl_swapcaps_active()
    for chord in sequence:
        codes = []
        for key in chord:
            if swapcaps:
                key = _SWAPCAPS_KEYSYM_SWAP.get(key, key)
            code = keycode_for(key)
            if code is None:
                print(f"Skipping unknown key {key!r} in chord {chord} "
                      f"(add it to KEYSYM_TO_KEYCODE)", file=sys.stderr, flush=True)
                codes = None
                break
            codes.append(code)
        if not codes:
            continue
        # Press every key in the chord down in order, then release in
        # reverse order (modifiers held while the "real" key goes down
        # and up, released last) -- same shape as a real chorded keypress.
        events = [f"{code}:1" for code in codes] + [f"{code}:0" for code in reversed(codes)]
        # -d/--key-delay: without it, ydotool fires every event back to
        # back with no gap, which is fast enough that the compositor can
        # miss the modifier actually being held -- confirmed 2026-08-29: a
        # correctly-mapped Control_L+w chord typed a literal "w" instead of
        # closing a tab, i.e. Control's down event wasn't registered as
        # still held by the time w's down event landed. 12ms is a common
        # value for this exact class of ydotool issue; cheap enough not to
        # matter for a macro button, large enough to fix it.
        subprocess.run(["ydotool", "key", "-d", "12"] + events, check=False)


def find_xauthority():
    """GNOME/Wayland's XWayland auth cookie file -- needed for command
    macros that launch GUI apps. Confirmed 2026-08-31: this session has no
    ~/.Xauthority at all; the real file is
    /run/user/<uid>/.mutter-Xwaylandauth.<random per-session suffix>,
    created only once gnome-session finishes setting up XWayland. That
    isn't strictly ordered before corsairmousemacros.service starts
    (After=graphical-session.target only guarantees the target is
    reached, not that gnome-session's own XAUTHORITY import into
    systemd --user has already happened) -- and since a process's
    environment is a one-time snapshot at spawn, not something that
    lives-update, a daemon that started before the import happened would
    stay stuck without it until restarted. So: look this up fresh at
    every command-macro fire instead of trusting inherited environment.
    """
    matches = sorted(Path(f"/run/user/{os.getuid()}").glob(".mutter-Xwaylandauth.*"))
    return str(matches[0]) if matches else None


def find_wayland_display():
    """Name of the Wayland display socket in XDG_RUNTIME_DIR, or None.

    Looked up fresh at every command-macro fire for the same reason as
    find_xauthority(): this daemon can start (After=graphical-session.target)
    before gnome-session has imported WAYLAND_DISPLAY into the systemd --user
    environment, and a process's environ is a one-time spawn snapshot -- so
    the value inherited at startup is often missing. Confirmed 2026-08-31:
    without it, forcing DISPLAY=:0 (below) makes the Wayland-native Firefox
    snap try XWayland and die with "cannot open display: :0" instead of
    falling back to Wayland -- while DISPLAY-agnostic apps (LibreOffice) and
    the ydotool key path were unaffected, which is why only the Firefox
    command macro broke.
    """
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    matches = sorted(
        p for p in Path(runtime_dir).glob("wayland-*") if p.suffix != ".lock"
    )
    return matches[0].name if matches else None


def fire_command(command):
    env = dict(os.environ, DISPLAY=":0")
    xauth = find_xauthority()
    if xauth:
        env["XAUTHORITY"] = xauth
    wayland_display = find_wayland_display()
    if wayland_display:
        env["WAYLAND_DISPLAY"] = wayland_display
    subprocess.Popen(["bash", "-c", command], env=env)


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
