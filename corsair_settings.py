#!/usr/bin/env python3
"""Corsair K70 RGB PRO Optical-Mechanical + Scimitar RGB Elite control panel.

Talks to a local OpenRGB SDK server (expected to be running as the
unprivileged `corsairmanager` service account, see setup/) over
127.0.0.1:6742. Never touches /dev/hidraw directly.
"""
import colorsys
import json
import os
import tempfile
import tkinter as tk
import tkinter.font as tkfont
from collections import defaultdict, deque
from pathlib import Path
from tkinter import colorchooser, messagebox, simpledialog, ttk

from openrgb import OpenRGBClient
from openrgb.utils import DeviceType, RGBColor

OPENRGB_HOST = "127.0.0.1"
OPENRGB_PORT = 6742
CLIENT_NAME = "CorsairSettings"

CONFIG_DIR = Path.home() / ".config" / "corsairsettings"
CONFIG_FILE = CONFIG_DIR / "keyboard_colors.json"
PROFILES_FILE = CONFIG_DIR / "profiles.json"
MOUSE_CONFIG_FILE = CONFIG_DIR / "mouse_colors.json"
MOUSE_PROFILES_FILE = CONFIG_DIR / "mouse_profiles.json"
MOUSE_MACROS_FILE = CONFIG_DIR / "mouse_macros.json"
MOUSE_MACRO_PROFILES_FILE = CONFIG_DIR / "mouse_macro_profiles.json"
SETTINGS_FILE = CONFIG_DIR / "settings.json"

# Read by setup/corsair-boot-restart-cycle.sh (root, via
# openrgb-corsairmanager-boot-cycle.timer at boot, no GUI involved) --
# see that script for why this exists: a single restart isn't reliably
# enough to get the K70 actually lit, so the script restarts
# openrgb-corsairmanager 3 times, spaced by this many seconds apart,
# before doing one final color re-push.
DEFAULT_SERVICE_REFRESH_RATE_SECONDS = 8

# The Scimitar's 12-button numberpad grid doesn't surface as standard input
# events at all (see setup/corsairmousemacros.service) -- it only exists as
# a raw HID bitmask on the mouse's vendor interface, buttons numbered 1-12
# in physical reading order. This is purely the GUI's button count; the
# actual bit-to-button decoding lives in mouse_macros_daemon.py.
MACRO_BUTTON_COUNT = 12

APP_BG = "#000000"
SEPARATOR_BG = "#222222"
FG_TEXT = "#e6e6e6"
KEY_SIZE = 80           # 40px base size, twice as big
KEY_RADIUS = 16
KEY_BODY_COLOR = "#000000"

MOUSE_ZONE_HEIGHT = 60
MOUSE_ZONE_GAP = 6
MOUSE_ZONE_MIN_WIDTH = 80
MOUSE_ZONE_TEXT_PADDING = 32

# Zone display names, after stripping OpenRGB's auto-appended single-LED
# index (see _mouse_zone_label): the actual LED name from the device/patch
# stays "Buttons" (that's the key used for persistence and profiles), but
# it's shown here as "Numberpad", which is what it actually is physically.
MOUSE_ZONE_LABEL_OVERRIDES = {"Buttons": "Numberpad"}

# Keyboard key display names, applied after stripping the "Key: " prefix
# (see keyboard_key_label) -- shorter/clearer text for keys whose real LED
# name is too long or unclear at this button size; the LED name itself
# (used for persistence and profiles) is untouched.
KEYBOARD_KEY_LABEL_OVERRIDES = {
    "Profile": "PROF",
    "Print Screen": "PRTSCR",
    "Scroll Lock": "SCRLK",
    "Pause/Break": "Pause",
    "Page Up": "PG UP",
    "Page Down": "PG DN",
    "Delete": "DEL",
    "Media Previous": "Prev",
    "Left Arrow": "⬅️",
    "Right Arrow": "➡️",
    "Up Arrow": "⬆️",
    "Down Arrow": "⬇️",
}

# Key/zone labels are rendered in the LED's own color against a black button
# body (see RoundedKeyButton) -- when a light is off or very dark, that text
# becomes unreadable. Floor its lightness so labels stay legible, keeping
# the original hue (and shifting toward gray for colors with no hue, e.g.
# black/off, which is the readable result you'd want there too).
MIN_TEXT_LUMINANCE = 80 / 255


def hex_to_rgbcolor(hex_str):
    return RGBColor.fromHEX(hex_str)


def rgbcolor_to_hex(color):
    return f"#{color.red:02x}{color.green:02x}{color.blue:02x}"


def readable_text_color(hex_str):
    r, g, b = (int(hex_str[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    if l >= MIN_TEXT_LUMINANCE:
        return hex_str
    r, g, b = colorsys.hls_to_rgb(h, MIN_TEXT_LUMINANCE, s)
    return f"#{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}"


def keyboard_key_label(name):
    if name in KEYBOARD_KEY_LABEL_OVERRIDES:
        return KEYBOARD_KEY_LABEL_OVERRIDES[name]
    # "Number Pad 7" -> "N7", "Number Pad /" -> "N/", "Number Pad Enter" ->
    # "NEnter", etc. -- every numpad key, not just the digits.
    rest = name.removeprefix("Number Pad ")
    if rest != name:
        return f"N{rest}"
    # "Media Mute" -> "Mute", "Media Play/Pause" -> "Play/Pause", etc. --
    # every media key, to save space.
    return name.replace("Media ", "")


def mouse_zone_label(led_name):
    # OpenRGB auto-suffixes single-LED zone names with an index (e.g. "Logo"
    # -> "Logo 0"); strip it for display since every mouse zone here has
    # exactly one LED under its name, so the index carries no information.
    prefix, _, suffix = led_name.rpartition(" ")
    name = prefix if prefix and suffix.isdigit() else led_name
    return MOUSE_ZONE_LABEL_OVERRIDES.get(name, name)


class OpenRGBConnection:
    """Holds the SDK client plus whichever supported devices (keyboard,
    mouse) are currently present on the server. Devices are looked up by
    kind ("keyboard"/"mouse") so callers can drive either through the same
    connect/safe_call/disconnect lifecycle without caring which is active.
    """

    def __init__(self, host=OPENRGB_HOST, port=OPENRGB_PORT):
        self.host = host
        self.port = port
        self.client = None
        self.devices = {}  # kind -> RGBController device object
        self.last_error = None

    def is_connected(self):
        return self.client is not None

    def device(self, kind):
        return self.devices.get(kind)

    def connect(self):
        self.client = None
        self.devices = {}
        # Note: deliberately no raw-socket "preflight" probe here. Opening a
        # bare TCP connection to the OpenRGB server and closing it without
        # completing its handshake reliably segfaults the server (observed
        # directly: "recv_select failed receiving magic" -> SIGSEGV). The
        # openrgb-python client itself connects with a 1s timeout and sends
        # its handshake immediately, so a single real connection attempt is
        # both correct and fails fast on its own.
        try:
            # protocol_version=3 avoids the SDK's plugin-list request (added
            # in v4), which reliably segfaults this OpenRGB server build's
            # NetworkServer::SendReply_PluginList (confirmed via gdb
            # backtrace) -- a genuine upstream bug, not something introduced
            # by our PID patches. Everything this app needs (device/LED/zone
            # data, profiles) is available on protocol version 3.
            client = OpenRGBClient(
                address=self.host, port=self.port, name=CLIENT_NAME,
                protocol_version=3,
            )
        except OSError as e:
            self.last_error = f"Server unreachable ({e.strerror or e})"
            return False
        except Exception as e:
            self.last_error = f"Connect failed: {e}"
            return False

        keyboards = [d for d in client.devices if d.type == DeviceType.KEYBOARD]
        mice = [d for d in client.devices if d.type == DeviceType.MOUSE]
        if not keyboards and not mice:
            self.last_error = "No supported device detected — is anything plugged in?"
            client.disconnect()
            return False

        self.client = client
        if keyboards:
            self.devices["keyboard"] = keyboards[0]
        if mice:
            self.devices["mouse"] = mice[0]
        self.last_error = None
        return True

    def disconnect(self):
        if self.client is not None:
            try:
                self.client.disconnect()
            except Exception:
                pass
        self.client = None
        self.devices = {}

    def safe_call(self, fn, *args, **kwargs):
        if not self.is_connected():
            return None
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            self.last_error = f"Lost connection: {e}"
            self.devices = {}
            self.client = None
            return None


class JsonStore:
    """Atomic-write JSON file store -- the shared load/save shape behind
    every config file this app owns.

    Subclasses set DEFAULT_PATH, and override empty() (and normalize(), if
    the file needs more than "must be a dict") for their own schema.
    DEFAULT_PATH is read via self at call time rather than bound as a
    default argument at def time, so overriding it on the class actually
    redirects a bare `SubClass()` -- see MEMORY.md for the real bug the
    old `def __init__(self, path=MODULE_CONSTANT)` shape caused.
    """

    DEFAULT_PATH = None

    def __init__(self, path=None):
        self.path = path or self.DEFAULT_PATH

    def empty(self):
        return {}

    def normalize(self, data):
        return data if isinstance(data, dict) else self.empty()

    def load(self):
        try:
            with open(self.path, "r") as f:
                return self.normalize(json.load(f))
        except (FileNotFoundError, json.JSONDecodeError):
            return self.empty()

    def save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=self.path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp_path, self.path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise


class ColorStore(JsonStore):
    """One device's live LED layout plus its last-picked paint color."""

    DEFAULT_PATH = CONFIG_FILE

    def empty(self):
        return {"leds": {}, "current_color": "#ffffff"}

    def normalize(self, data):
        if not isinstance(data, dict):
            return self.empty()
        return {**self.empty(), **data}


class ProfileStore(JsonStore):
    """Named, user-saved layouts (RGB per device, or macro mappings)."""

    DEFAULT_PATH = PROFILES_FILE


class SettingsStore(JsonStore):
    """Small flat key/value settings file -- currently just
    service_refresh_rate_seconds, read independently (as root, no GUI
    involved) by setup/corsair-boot-restart-cycle.sh at boot.
    """

    DEFAULT_PATH = SETTINGS_FILE


class MacroStore(JsonStore):
    """Persists the numberpad's button -> action mapping. Read independently
    by mouse_macros_daemon.py at runtime -- this class only owns the GUI's
    side of reading/writing the file. Keys are button numbers as strings
    ("1".."12"); an unconfigured button is simply absent, not stored as a
    "none" entry.
    """

    DEFAULT_PATH = MOUSE_MACROS_FILE


def format_chord(keys):
    return "+".join(keys)


def format_sequence(sequence):
    return ", ".join(format_chord(chord) for chord in sequence)


class RoundedKeyButton(tk.Canvas):
    def __init__(self, master, text, width, height, bg_color, fg_color, command):
        super().__init__(master, width=width, height=height, bg=master.cget("bg"),
                          highlightthickness=0, bd=0, cursor="hand2")
        self._command = command
        radius = min(KEY_RADIUS, width / 2 - 2, height / 2 - 2)
        points = self._round_rect_points(2, 2, width - 2, height - 2, radius)
        self._rect_id = self.create_polygon(points, smooth=True, fill=bg_color, outline=bg_color)
        lines, font = self._fit_text(text, width)
        self._text_id = self.create_text(width / 2, height / 2, text="\n".join(lines),
                                          fill=readable_text_color(fg_color), font=font,
                                          justify="center")
        self.bind("<Button-1>", lambda _e: self._command())

    @staticmethod
    def _measure(text, size):
        return tkfont.Font(family="TkDefaultFont", size=size, weight="bold").measure(text)

    @staticmethod
    def _wrap_two_lines(text):
        words = text.split(" ")
        if len(words) == 1:
            if "/" in text:
                idx = text.index("/") + 1
                return [text[:idx], text[idx:]]
            return [text]
        best_lines, best_score = None, None
        for i in range(1, len(words)):
            line1, line2 = " ".join(words[:i]), " ".join(words[i:])
            score = max(len(line1), len(line2))
            if best_score is None or score < best_score:
                best_lines, best_score = (line1, line2), score
        return list(best_lines)

    @classmethod
    def _fit_text(cls, text, max_width, max_size=11):
        # Prefer a single line at a reasonably readable size...
        for size in range(max_size, 7, -1):
            if cls._measure(text, size) <= max_width - 10:
                return [text], ("TkDefaultFont", size, "bold")

        # ...otherwise wrap onto (at most) two lines rather than shrinking further.
        lines = cls._wrap_two_lines(text)
        if len(lines) > 1:
            for size in range(max_size, 6, -1):
                if all(cls._measure(line, size) <= max_width - 10 for line in lines):
                    return lines, ("TkDefaultFont", size, "bold")

        # Nothing left to split on (or it still doesn't fit) -- shrink as a last resort.
        size = 7
        while size > 6 and cls._measure(text, size) > max_width - 10:
            size -= 1
        return [text], ("TkDefaultFont", size, "bold")

    @staticmethod
    def _round_rect_points(x1, y1, x2, y2, r):
        return [
            x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
            x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
            x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
        ]

    def set_colors(self, bg_color, fg_color):
        self.itemconfigure(self._rect_id, fill=bg_color, outline=bg_color)
        self.itemconfigure(self._text_id, fill=readable_text_color(fg_color))


# Physical layout of a typical full-size ANSI keyboard, expressed as rows of
# (led_name, width_in_key_units) -- (None, width) is blank space, no key.
# led_name must match RGBController LED names exactly; entries are consumed
# in device order, so a name appearing more than once (e.g. the spacebar's
# three separately-addressable segments) picks up one LED per occurrence.
#
# Split into three parallel templates -- main keyboard block, the nav/
# function cluster (PrtScr/ScrLk/Pause, Insert/Home/PageUp, Delete/End/
# PageDown, arrows), and numpad/media -- each rendered in its own Tkinter
# column frame (see KeyboardGridFrame) rather than one shared coordinate
# space. Every row index across all three lines up with the same physical
# row (empty list where that column has nothing on that row), so within
# each column every row starts at that column's own local x=0 -- e.g.
# PrtScr/Insert/Delete, or N0/N1/N4/Stop, line up on the left for free,
# with no cross-row pixel offsets to compute by hand.
MAIN_LAYOUT_TEMPLATE = [
    [("Profile", 2), ("Light", 2), ("Lock", 2), (None, 1.5), ("Logo", 2)],
    # The 1.425-unit gap after Escape (vs. the F-key cluster's own internal
    # 0.25-unit gaps) isn't arbitrary -- it's sized so F12's right edge
    # lands exactly on Backspace's/the backslash key's right edge below.
    [("Key: Escape", 1), (None, 1.425),
     ("Key: F1", 1), ("Key: F2", 1), ("Key: F3", 1), ("Key: F4", 1), (None, 0.25),
     ("Key: F5", 1), ("Key: F6", 1), ("Key: F7", 1), ("Key: F8", 1), (None, 0.25),
     ("Key: F9", 1), ("Key: F10", 1), ("Key: F11", 1), ("Key: F12", 1)],
    [("Key: `", 1), ("Key: 1", 1), ("Key: 2", 1), ("Key: 3", 1), ("Key: 4", 1), ("Key: 5", 1),
     ("Key: 6", 1), ("Key: 7", 1), ("Key: 8", 1), ("Key: 9", 1), ("Key: 0", 1), ("Key: -", 1),
     ("Key: =", 1), ("Key: Backspace", 2)],
    [("Key: Tab", 1.5), ("Key: Q", 1), ("Key: W", 1), ("Key: E", 1), ("Key: R", 1),
     ("Key: T", 1), ("Key: Y", 1), ("Key: U", 1), ("Key: I", 1), ("Key: O", 1),
     ("Key: P", 1), ("Key: [", 1), ("Key: ]", 1), ("Key: \\ (ANSI)", 1.5)],
    [("Key: Caps Lock", 1.75), ("Key: A", 1), ("Key: S", 1), ("Key: D", 1), ("Key: F", 1),
     ("Key: G", 1), ("Key: H", 1), ("Key: J", 1), ("Key: K", 1), ("Key: L", 1),
     ("Key: ;", 1), ("Key: '", 1), ("Key: Enter", 2.25)],
    [("Key: Left Shift", 2.25), ("Key: Z", 1), ("Key: X", 1), ("Key: C", 1), ("Key: V", 1),
     ("Key: B", 1), ("Key: N", 1), ("Key: M", 1), ("Key: ,", 1), ("Key: .", 1),
     ("Key: /", 1), ("Key: Right Shift", 2.75)],
    [("Key: Left Control", 1.25), ("Key: Left Windows", 1.25), ("Key: Left Alt", 1.25),
     ("Key: Space", 25 / 12), ("Key: Space", 25 / 12), ("Key: Space", 25 / 12),
     ("Key: Right Alt", 1.25), ("Key: Right Fn", 1), ("Key: Menu", 1),
     ("Key: Right Control", 1.25)],
]

NAV_LAYOUT_TEMPLATE = [
    [],
    [("Key: Print Screen", 1), ("Key: Scroll Lock", 1), ("Key: Pause/Break", 1)],
    [("Key: Insert", 1), ("Key: Home", 1), ("Key: Page Up", 1)],
    [("Key: Delete", 1), ("Key: End", 1), ("Key: Page Down", 1)],
    [],
    [(None, 1), ("Key: Up Arrow", 1), (None, 1)],
    [("Key: Left Arrow", 1), ("Key: Down Arrow", 1), ("Key: Right Arrow", 1)],
]

NUMPAD_LAYOUT_TEMPLATE = [
    [("Key: Media Mute", 1)],
    [("Key: Media Stop", 1), ("Key: Media Previous", 1), ("Key: Media Play/Pause", 1),
     ("Key: Media Next", 1)],
    [("Key: Num Lock", 1), ("Key: Number Pad /", 1), ("Key: Number Pad *", 1),
     ("Key: Number Pad -", 1)],
    [("Key: Number Pad 7", 1), ("Key: Number Pad 8", 1), ("Key: Number Pad 9", 1),
     ("Key: Number Pad +", 1)],
    [("Key: Number Pad 4", 1), ("Key: Number Pad 5", 1), ("Key: Number Pad 6", 1)],
    [("Key: Number Pad 1", 1), ("Key: Number Pad 2", 1), ("Key: Number Pad 3", 1),
     ("Key: Number Pad Enter", 1)],
    [("Key: Number Pad 0", 2), ("Key: Number Pad .", 1)],
]

GAP = 3


class DeviceLedFrame(tk.Frame):
    """Shared behavior for the per-device LED views. Everything App drives
    these through -- build_placeholder, build_from_device, set_key_color,
    set_all_colors, set_enabled -- is identical for both devices; only the
    layout differs, so subclasses own just _clear() and build_from_device()
    (plus whatever layout helpers they need) and inherit the rest.
    """

    PLACEHOLDER_WRAPLENGTH = None

    def __init__(self, master, on_click):
        super().__init__(master, bg=SEPARATOR_BG)
        self.on_click = on_click
        self.buttons_by_index = {}
        self.enabled = True
        self._placeholder_label = None

    def _clear(self):
        raise NotImplementedError

    def build_from_device(self, device):
        raise NotImplementedError

    def build_placeholder(self, message):
        self._clear()
        extra = {"wraplength": self.PLACEHOLDER_WRAPLENGTH} if self.PLACEHOLDER_WRAPLENGTH else {}
        label = tk.Label(self, text=message, justify="center", anchor="center",
                          bg=SEPARATOR_BG, fg=FG_TEXT, **extra)
        label.pack(padx=40, pady=40)
        self._placeholder_label = label

    def _add_button(self, parent, led_idx, text, width, height, color_hex, x, y):
        """Create, place and register one LED button. Registration is a
        list per index because the keyboard can render one LED as several
        buttons (a template placing the same name more than once)."""
        btn = RoundedKeyButton(
            parent, text=text, width=width, height=height,
            bg_color=KEY_BODY_COLOR, fg_color=color_hex,
            command=lambda idx=led_idx: self._handle_click(idx),
        )
        btn.place(x=x, y=y)
        self.buttons_by_index.setdefault(led_idx, []).append(btn)
        return btn

    def _handle_click(self, led_idx):
        if self.enabled:
            self.on_click(led_idx)

    def set_key_color(self, led_idx, hex_color):
        for btn in self.buttons_by_index.get(led_idx, []):
            btn.set_colors(KEY_BODY_COLOR, hex_color)

    def set_all_colors(self, hex_color):
        for buttons in self.buttons_by_index.values():
            for btn in buttons:
                btn.set_colors(KEY_BODY_COLOR, hex_color)

    def set_enabled(self, enabled):
        self.enabled = enabled


class KeyboardGridFrame(DeviceLedFrame):
    """Renders the keyboard as three independent Tkinter column frames --
    main keyboard block, nav/function cluster, numpad/media (see the three
    LAYOUT_TEMPLATEs above) -- rather than one grid of absolutely-
    positioned buttons sharing a single coordinate space. Every row within
    one column frame starts at that column's own local x=0, so rows that
    are meant to line up (PrtScr/Insert/Delete; N0/N1/N4/Stop) do, for
    free, without hand-computed pixel offsets spanning the whole keyboard.
    """

    COLUMN_GAP = 16

    def __init__(self, master, on_click):
        super().__init__(master, on_click)
        self.main_col = tk.Frame(self, bg=SEPARATOR_BG)
        self.nav_col = tk.Frame(self, bg=SEPARATOR_BG)
        self.numpad_col = tk.Frame(self, bg=SEPARATOR_BG)
        self._columns = (self.main_col, self.nav_col, self.numpad_col)

    def _clear(self):
        for col in self._columns:
            for child in col.winfo_children():
                child.destroy()
            col.pack_forget()
            col.configure(width=0, height=0)
        if self._placeholder_label is not None:
            self._placeholder_label.destroy()
            self._placeholder_label = None
        self.buttons_by_index = {}

    def build_from_device(self, device):
        self._clear()
        if not device.leds:
            self.build_placeholder("No LEDs reported by device.")
            return

        for col, padx in zip(self._columns, (0, (self.COLUMN_GAP, 0), (self.COLUMN_GAP, 0))):
            col.pack(side="left", anchor="n", padx=padx)

        by_name = defaultdict(deque)
        for i, led in enumerate(device.leds):
            by_name[led.name].append(i)

        for col, template in (
            (self.main_col, MAIN_LAYOUT_TEMPLATE),
            (self.nav_col, NAV_LAYOUT_TEMPLATE),
            (self.numpad_col, NUMPAD_LAYOUT_TEMPLATE),
        ):
            self._build_column(col, template, by_name, device)

        # LEDs no template placed (layout drift safety net) get an extra
        # row, below the main column.
        leftover = sorted(idx for indices in by_name.values() for idx in indices)
        if leftover:
            main_max_x = self.main_col.winfo_reqwidth()
            y = len(MAIN_LAYOUT_TEMPLATE) * (KEY_SIZE + GAP) + 10
            tk.Label(self.main_col, text="Other LEDs:", bg=SEPARATOR_BG, fg=FG_TEXT).place(x=0, y=y)
            y += 24
            x = 0
            for led_idx in leftover:
                self._make_key_button(self.main_col, x, y, KEY_SIZE, KEY_SIZE, led_idx, device)
                x += KEY_SIZE + GAP
            self.main_col.configure(
                width=max(main_max_x, x), height=y + KEY_SIZE + 10,
            )

    def _build_column(self, col, template, by_name, device):
        max_x = 0
        for row_idx, row in enumerate(template):
            x = 0
            y = row_idx * (KEY_SIZE + GAP)
            for name, units in row:
                width_px = round(units * KEY_SIZE)
                if name is not None and by_name.get(name):
                    self._make_key_button(col, x, y, width_px, KEY_SIZE, by_name[name].popleft(), device)
                x += width_px + GAP
            max_x = max(max_x, x)
        col.configure(width=max_x, height=len(template) * (KEY_SIZE + GAP))

    def _make_key_button(self, parent, x, y, width, height, led_idx, device):
        led = device.leds[led_idx]
        self._add_button(
            parent, led_idx, keyboard_key_label(led.name.removeprefix("Key: ")),
            width, height, rgbcolor_to_hex(led.colors[0]), x, y,
        )


class MouseZoneFrame(DeviceLedFrame):
    """Same public API as KeyboardGridFrame (see DeviceLedFrame) so App can
    drive either through identical code, but laid out as a simple vertical
    stack of zone buttons -- a mouse has a handful of named zones (Logo,
    Scroll Wheel, Buttons, ...), not a dense key matrix, so it needs no
    LAYOUT_TEMPLATE-style position table.
    """

    PLACEHOLDER_WRAPLENGTH = 400

    def _clear(self):
        for child in self.winfo_children():
            child.destroy()
        self.buttons_by_index = {}
        self._placeholder_label = None
        self.configure(width=0, height=0)

    def build_from_device(self, device):
        self._clear()
        if not device.leds:
            self.build_placeholder("No LEDs reported by device.")
            return

        y = 0
        max_x = 0
        for idx, led in enumerate(device.leds):
            label = mouse_zone_label(led.name)
            width = max(
                RoundedKeyButton._measure(label, 11) + MOUSE_ZONE_TEXT_PADDING,
                MOUSE_ZONE_MIN_WIDTH,
            )
            self._add_button(
                self, idx, label, width, MOUSE_ZONE_HEIGHT,
                rgbcolor_to_hex(led.colors[0]), 0, y,
            )
            max_x = max(max_x, width)
            y += MOUSE_ZONE_HEIGHT + MOUSE_ZONE_GAP

        self.configure(width=max_x, height=y)


MACRO_TYPE_NONE = "None"
MACRO_TYPE_KEYS = "Keystroke"
MACRO_TYPE_COMMAND = "Command"
MACRO_TYPES = [MACRO_TYPE_NONE, MACRO_TYPE_KEYS, MACRO_TYPE_COMMAND]

# Shared so the Keystroke row's "Record" button and the Command row's
# "Edit" button always render the same width regardless of label length.
MACRO_ACTION_BUTTON_WIDTH = 8


class ModalDialog(tk.Toplevel):
    """Shared shape for this app's modal dialogs: dark-themed, fixed size,
    modal grab, and a standard button row. `.result` is left None on
    Cancel/window-close and set by the subclass's _ok().

    Subclasses set TITLE (and optionally CONFIRM_LABEL / EXTRA_BUTTONS),
    build their own widgets in build_body(), and implement _ok().
    Constructor kwargs are forwarded straight to build_body(), since a
    Toplevel has to exist before its contents can be built.
    """

    TITLE = ""
    CONFIRM_LABEL = "OK"
    EXTRA_BUTTONS = ()  # (label, method name) pairs, shown left of Cancel

    def __init__(self, master, **body_kwargs):
        super().__init__(master)
        self.title(self.TITLE)
        self.configure(bg=APP_BG)
        self.resizable(False, False)
        self.result = None

        self.build_body(**body_kwargs)

        btns = ttk.Frame(self)
        btns.pack(pady=(8, 16))
        for label, handler in self.EXTRA_BUTTONS:
            ttk.Button(btns, text=label, command=getattr(self, handler)).pack(side="left", padx=4)
        ttk.Button(btns, text="Cancel", command=self._cancel).pack(side="left", padx=4)
        ttk.Button(btns, text=self.CONFIRM_LABEL, command=self._ok).pack(side="left", padx=4)

        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.transient(master)
        self.grab_set()

    def build_body(self):
        raise NotImplementedError

    def _entry(self, textvariable, select_all=False, **kwargs):
        """Entry that focuses itself and confirms on Return -- the shape
        every text-input dialog here uses."""
        entry = ttk.Entry(self, textvariable=textvariable, **kwargs)
        entry.pack(padx=20, pady=4)
        entry.icursor("end")
        if select_all:
            entry.select_range(0, "end")
        entry.focus_set()
        entry.bind("<Return>", lambda _e: self._ok())
        return entry

    def _cancel(self):
        self.result = None
        self.destroy()

    def _ok(self):
        raise NotImplementedError


class MacroRecorderDialog(ModalDialog):
    """Modal recorder: every key pressed while this dialog is open is
    captured. Keys held down together form one "chord" step; releasing
    back to nothing ends that step and starts listening for the next one
    -- so a single combo (Ctrl+C) and a multi-step sequence (type "hi")
    are recorded through the same mechanism. Sets .result to the finished
    sequence on Done, leaves it None on Cancel/close.
    """

    TITLE = "Record Macro"
    CONFIRM_LABEL = "Done"
    EXTRA_BUTTONS = (("Clear", "_clear"),)

    def __init__(self, master, initial_sequence=None):
        super().__init__(master, initial_sequence=initial_sequence)
        self.bind("<KeyPress>", self._on_key_press)
        self.bind("<KeyRelease>", self._on_key_release)
        self.focus_set()

    def build_body(self, initial_sequence=None):
        self.sequence = [list(chord) for chord in (initial_sequence or [])]
        self._held = set()
        self._chord_accum = set()

        ttk.Label(
            self,
            text="Press keys now. Keys held together become one step;\n"
                 "release them to start the next step in the sequence.",
            justify="center",
        ).pack(padx=20, pady=(16, 8))

        self.preview_var = tk.StringVar(value=self._preview_text())
        ttk.Label(self, textvariable=self.preview_var, wraplength=360, justify="center").pack(
            padx=20, pady=4
        )

    def _preview_text(self):
        return format_sequence(self.sequence) or "(nothing recorded yet)"

    def _on_key_press(self, event):
        self._held.add(event.keysym)
        self._chord_accum.add(event.keysym)

    def _on_key_release(self, event):
        self._held.discard(event.keysym)
        if not self._held and self._chord_accum:
            self.sequence.append(sorted(self._chord_accum))
            self._chord_accum = set()
            self.preview_var.set(self._preview_text())

    def _clear(self):
        self.sequence = []
        self._chord_accum = set()
        self.preview_var.set(self._preview_text())

    def _ok(self):
        self.result = self.sequence
        self.destroy()


class CommandEditDialog(ModalDialog):
    """Modal single-line editor for a macro button's shell command --
    mirrors MacroRecorderDialog's shape (same styling, same
    Cancel/confirm pattern) so editing a command feels like the same kind
    of action as recording keys, just for the other macro type. Sets
    .result to the entered text on OK, leaves it None on Cancel/close.
    """

    TITLE = "Edit Command"

    def __init__(self, master, initial_command=""):
        super().__init__(master, initial_command=initial_command)

    def build_body(self, initial_command=""):
        ttk.Label(self, text="Shell command to run:").pack(padx=20, pady=(16, 8))
        self.command_var = tk.StringVar(value=initial_command)
        self._entry(self.command_var, width=48)

    def _ok(self):
        self.result = self.command_var.get().strip()
        self.destroy()


class ServiceRefreshRateDialog(ModalDialog):
    """Modal editor for service_refresh_rate_seconds -- same shape as
    CommandEditDialog. Sets .result to the entered int on OK, None on
    Cancel/close/invalid input.
    """

    TITLE = "Service Refresh Rate on Initialization"

    def __init__(self, master, initial_seconds):
        super().__init__(master, initial_seconds=initial_seconds)

    def build_body(self, initial_seconds=0):
        ttk.Label(
            self, text="Seconds between each of 3 restart+re-push cycles\n"
                        "openrgb-corsairmanager automatically runs at boot\n"
                        "(gives the K70's firmware multiple chances to\n"
                        "settle and actually apply the handoff):",
            justify="left",
        ).pack(padx=20, pady=(16, 8))

        self.seconds_var = tk.StringVar(value=str(initial_seconds))
        self._entry(self.seconds_var, select_all=True, width=8, justify="center")

        ttk.Label(
            self, text="Takes effect on the next boot -- no restart needed now,\n"
                        "as long as setup/setup_corsairmanager.sh has been run\n"
                        "at least once since this setting was added.",
            justify="left", foreground="#888888",
        ).pack(padx=20, pady=(4, 0))

    def _ok(self):
        try:
            value = int(self.seconds_var.get().strip())
        except ValueError:
            messagebox.showerror(self.TITLE, "Enter a whole number of seconds.")
            return
        if value < 0:
            messagebox.showerror(self.TITLE, "Value can't be negative.")
            return
        self.result = value
        self.destroy()


class MacroConfigFrame(tk.Frame):
    """One row per numberpad button: a dropdown choosing what it does
    (nothing / a recorded keystroke sequence / a shell command), plus that
    action's editor. Calls on_change(config_dict) after every edit so the
    caller can persist immediately, matching how RGB colors auto-save.
    """

    def __init__(self, master, on_change):
        super().__init__(master, bg=SEPARATOR_BG)
        self.on_change = on_change
        self._rows = {}
        # Building rows below programmatically sets each row's widgets to
        # their default (empty) state, which would otherwise fire
        # _notify_change -> on_change and save an empty config to disk
        # before the caller has a chance to load_config() the real saved
        # data. Suppress notifications until construction (or a later
        # load_config call) is actually done.
        self._suppress_notify = True
        self._build_rows()
        self._suppress_notify = False

    def _build_rows(self):
        for num in range(1, MACRO_BUTTON_COUNT + 1):
            row = ttk.Frame(self)
            row.grid(row=num - 1, column=0, sticky="w", padx=10, pady=4)

            ttk.Label(row, text=f"Button {num}", width=10).pack(side="left")

            type_var = tk.StringVar(value=MACRO_TYPE_NONE)
            command_var = tk.StringVar(value="")
            editor_area = ttk.Frame(row)

            combo = ttk.Combobox(
                row, textvariable=type_var, values=MACRO_TYPES, state="readonly", width=11,
            )
            combo.pack(side="left", padx=(0, 10))
            editor_area.pack(side="left")

            self._rows[num] = {
                "type_var": type_var,
                "command_var": command_var,
                "editor_area": editor_area,
                "sequence": [],
                "preview_var": None,
            }

            # Registered once, unconditionally -- fires whenever the command
            # text changes regardless of whether this row is currently
            # showing the command editor.
            command_var.trace_add("write", lambda *_a, n=num: self._notify_change())
            combo.bind("<<ComboboxSelected>>", lambda _e, n=num: self._rebuild_editor(n))
            self._rebuild_editor(num)

    def _rebuild_editor(self, button_num):
        state = self._rows[button_num]
        for child in state["editor_area"].winfo_children():
            child.destroy()

        kind = state["type_var"].get()
        if kind == MACRO_TYPE_KEYS:
            preview_var = tk.StringVar(value=format_sequence(state["sequence"]) or "(none recorded)")
            state["preview_var"] = preview_var
            ttk.Label(state["editor_area"], textvariable=preview_var, width=32).pack(
                side="left", padx=(0, 6)
            )
            ttk.Button(
                state["editor_area"], text="Record", width=MACRO_ACTION_BUTTON_WIDTH,
                command=lambda n=button_num: self._record(n),
            ).pack(side="left")
        elif kind == MACRO_TYPE_COMMAND:
            # Same shape as the Keystroke row above (preview label + one
            # action button opening a dialog) rather than a directly-
            # editable field -- Edit is the only way to change this.
            preview_var = tk.StringVar(value=state["command_var"].get() or "(no command set)")
            state["preview_var"] = preview_var
            ttk.Label(state["editor_area"], textvariable=preview_var, width=32).pack(
                side="left", padx=(0, 6)
            )
            ttk.Button(
                state["editor_area"], text="Edit", width=MACRO_ACTION_BUTTON_WIDTH,
                command=lambda n=button_num: self._edit_command(n),
            ).pack(side="left")
        self._notify_change()

    def _record(self, button_num):
        state = self._rows[button_num]
        dialog = MacroRecorderDialog(self, initial_sequence=state["sequence"])
        self.wait_window(dialog)
        if dialog.result is not None:
            state["sequence"] = dialog.result
            state["preview_var"].set(format_sequence(state["sequence"]) or "(none recorded)")
            self._notify_change()

    def _edit_command(self, button_num):
        state = self._rows[button_num]
        dialog = CommandEditDialog(self, initial_command=state["command_var"].get())
        self.wait_window(dialog)
        if dialog.result is not None:
            state["command_var"].set(dialog.result)
            state["preview_var"].set(dialog.result or "(no command set)")
            self._notify_change()

    def _notify_change(self):
        if self.on_change and not self._suppress_notify:
            self.on_change(self.export_config())

    def export_config(self):
        config = {}
        for num, state in self._rows.items():
            kind = state["type_var"].get()
            if kind == MACRO_TYPE_KEYS and state["sequence"]:
                config[str(num)] = {"type": "keys", "sequence": state["sequence"]}
            elif kind == MACRO_TYPE_COMMAND and state["command_var"].get().strip():
                config[str(num)] = {"type": "command", "command": state["command_var"].get().strip()}
        return config

    def load_config(self, config):
        self._suppress_notify = True
        for num, state in self._rows.items():
            entry = config.get(str(num))
            state["sequence"] = []
            state["command_var"].set("")
            if entry is None:
                state["type_var"].set(MACRO_TYPE_NONE)
            elif entry.get("type") == "keys":
                state["type_var"].set(MACRO_TYPE_KEYS)
                state["sequence"] = entry.get("sequence", [])
            elif entry.get("type") == "command":
                state["type_var"].set(MACRO_TYPE_COMMAND)
                state["command_var"].set(entry.get("command", ""))
            else:
                state["type_var"].set(MACRO_TYPE_NONE)
            self._rebuild_editor(num)
        self._suppress_notify = False


class DeviceTab:
    """Bundles everything App needs to drive one device (keyboard or
    mouse) through the shared color-action code path: its RGB tab's
    widgets (grid/zone frame, color swatch, mode indicator -- built by
    App._build_rgb_controls(), the same method for both devices), its
    persistence stores, and its live per-device state (LED colors, current
    mode, loaded profiles). App holds one of these per kind and routes
    every color action to it explicitly by kind. The currently-selected
    paint color itself is App-level, not per-tab -- see App.current_color_hex
    -- so picking a color on one device's tab is reflected immediately on
    the other's too, rather than each device remembering its own.
    """

    def __init__(self, kind, label, color_store, profile_store):
        self.kind = kind
        self.label = label
        self.color_store = color_store
        self.profile_store = profile_store
        self.led_colors = {}
        self.current_mode = None
        self.profiles = {}
        # Set once the tab's widgets are built (App._build_rgb_controls()
        # for swatch/swatch_rect/mode_var, then the grid/zone frame itself
        # for frame) -- None only during the brief window between this
        # object's construction and _build_body() finishing.
        self.frame = None
        self.swatch = None
        self.swatch_rect = None
        self.mode_var = None

    def load_persisted(self):
        store_data = self.color_store.load()
        self.led_colors = dict(store_data.get("leds", {}))
        self.profiles = self.profile_store.load()

    def persist_colors(self, current_color_hex):
        self.color_store.save({
            "leds": self.led_colors,
            "current_color": current_color_hex,
        })


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Corsair Settings")
        self.configure(bg=APP_BG)
        self._apply_dark_theme()

        self.connection = OpenRGBConnection()
        self.current_color_hex = "#ffffff"
        self.eyedropper_active = False

        self._build_menu()
        self._build_toolbar()
        self._build_body()

        # Loaded once here (from whichever store, keyboard's by
        # convention) rather than per-tab -- see DeviceTab's docstring --
        # then pushed onto every RGB tab's swatch, which was just built
        # showing the "#ffffff" default above.
        self.current_color_hex = self.tabs["keyboard"].color_store.load().get(
            "current_color", "#ffffff"
        )
        for tab in self.tabs.values():
            if tab.swatch is not None:
                tab.swatch.itemconfigure(tab.swatch_rect, fill=self.current_color_hex)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._autosize()

        self.after(100, self.try_connect)

    # ---- UI construction -------------------------------------------------

    def _apply_dark_theme(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=APP_BG, foreground=FG_TEXT)
        style.configure("TFrame", background=APP_BG)
        style.configure("TLabel", background=APP_BG, foreground=FG_TEXT)
        style.configure("TButton", background="#1a1a1a", foreground=FG_TEXT)
        style.map("TButton", background=[("active", "#2a2a2a")])
        style.configure("TNotebook", background=APP_BG, borderwidth=0)
        style.configure("TNotebook.Tab", background="#1a1a1a", foreground=FG_TEXT,
                         padding=(10, 4))
        style.map("TNotebook.Tab", background=[("selected", "#333333")],
                  foreground=[("selected", FG_TEXT)])

        # ttk's own styling only reaches the combobox's closed field --
        # the open dropdown list is a plain Tk Listbox underneath, which
        # ttk styles don't touch at all, so it needs the classic
        # option database instead to actually go dark too.
        style.configure("TCombobox", fieldbackground="#1a1a1a", background="#1a1a1a",
                         foreground=FG_TEXT, arrowcolor=FG_TEXT,
                         selectbackground="#1a1a1a", selectforeground=FG_TEXT)
        style.map("TCombobox",
                  fieldbackground=[("readonly", "#1a1a1a")],
                  background=[("readonly", "#1a1a1a"), ("active", "#2a2a2a")],
                  foreground=[("readonly", FG_TEXT)])
        self.option_add("*TCombobox*Listbox.background", "#1a1a1a")
        self.option_add("*TCombobox*Listbox.foreground", FG_TEXT)
        self.option_add("*TCombobox*Listbox.selectBackground", "#333333")
        self.option_add("*TCombobox*Listbox.selectForeground", FG_TEXT)

        style.configure("TEntry", fieldbackground="#1a1a1a", foreground=FG_TEXT,
                         insertcolor=FG_TEXT)
        style.map("TEntry", fieldbackground=[("readonly", "#1a1a1a"), ("disabled", "#1a1a1a")],
                  foreground=[("readonly", FG_TEXT), ("disabled", FG_TEXT)])

    def _autosize(self):
        self.update_idletasks()
        self.geometry("")

    def _make_menu(self, parent):
        return tk.Menu(
            parent, tearoff=0, bg=APP_BG, fg=FG_TEXT,
            activebackground="#333333", activeforeground=FG_TEXT,
            disabledforeground="#666666",
        )

    def _build_menu(self):
        menubar = self._make_menu(self)

        self.profiles_menu = self._make_menu(menubar)
        self.profiles_menu.add_command(
            label="Save Current as Profile...", command=self.save_profile
        )
        self.profiles_menu.add_separator()
        menubar.add_cascade(label="Profiles", menu=self.profiles_menu)

        settings_menu = self._make_menu(menubar)
        settings_menu.add_command(
            label="Service Refresh Rate on Initialization...",
            command=self.edit_service_refresh_rate,
        )
        menubar.add_cascade(label="Settings", menu=settings_menu)

        self.config(menu=menubar)

    def edit_service_refresh_rate(self):
        current = self.settings_store.load().get(
            "service_refresh_rate_seconds", DEFAULT_SERVICE_REFRESH_RATE_SECONDS
        )
        dialog = ServiceRefreshRateDialog(self, current)
        self.wait_window(dialog)
        if dialog.result is None:
            return
        settings = self.settings_store.load()
        settings["service_refresh_rate_seconds"] = dialog.result
        self.settings_store.save(settings)
        self.status_var.set(f"● Service refresh rate set to {dialog.result}s")

    def _rebuild_profiles_menu(self):
        self.profiles_menu.delete(2, "end")

        if self.active_kind == "macros":
            profiles = self.macro_profiles
        else:
            tab = self._active_tab()
            profiles = tab.profiles if tab is not None else {}
        if not profiles:
            self.profiles_menu.add_command(label="(no saved profiles)", state="disabled")
            return

        for name in sorted(profiles.keys()):
            entry_menu = self._make_menu(self.profiles_menu)
            entry_menu.add_command(label="Load", command=lambda n=name: self.load_profile(n))
            entry_menu.add_command(label="Delete", command=lambda n=name: self.delete_profile(n))
            self.profiles_menu.add_cascade(label=name, menu=entry_menu)

    def _build_toolbar(self):
        # Connection-level only -- status and Reconnect apply equally to
        # both devices. The RGB action controls (color swatch, Pick Color,
        # Fill All, Turn Off, Mode) live inside each device's own RGB tab
        # instead; see _build_rgb_controls().
        bar = ttk.Frame(self)
        bar.pack(side="top", fill="x", padx=8, pady=6)

        self.status_var = tk.StringVar(value="Connecting...")
        ttk.Label(bar, textvariable=self.status_var).pack(side="left")

        ttk.Button(bar, text="Reconnect", command=self.try_connect).pack(
            side="left", padx=(10, 20)
        )

    def _build_rgb_controls(self, parent, kind):
        """Builds one device's RGB action bar -- color swatch, Pick Color,
        Fill All, Turn Off, and its Mode indicator -- and wires it to
        that device's DeviceTab. Used identically for the Keyboard and
        Mouse RGB tabs: one implementation of these controls, called
        twice with a different `kind`, rather than duplicated per device.
        """
        tab = self.tabs[kind]
        bar = ttk.Frame(parent)
        bar.pack(side="top", fill="x", pady=(0, 8))

        swatch = tk.Canvas(bar, width=24, height=24, highlightthickness=1,
                            highlightbackground="#888888", bg=APP_BG)
        swatch_rect = swatch.create_rectangle(
            0, 0, 24, 24, fill=self.current_color_hex, outline=""
        )
        swatch.pack(side="left")
        tab.swatch = swatch
        tab.swatch_rect = swatch_rect

        ttk.Button(bar, text="Pick Color", command=lambda: self.pick_color(kind)).pack(
            side="left", padx=(6, 4)
        )
        # One-shot: click it, then click any key/zone (on either tab) to
        # pick up that key's current color instead of painting it -- a
        # second click on this button cancels it without picking anything.
        ttk.Button(bar, text="Eyedropper", command=self._toggle_eyedropper).pack(
            side="left", padx=(0, 20)
        )
        ttk.Button(bar, text="Fill All", command=lambda: self.fill_all(kind)).pack(
            side="left", padx=4
        )
        ttk.Button(bar, text="Turn Off", command=lambda: self.clear_all(kind)).pack(
            side="left", padx=4
        )

        tab.mode_var = tk.StringVar(value="Mode: —")
        ttk.Label(bar, textvariable=tab.mode_var).pack(side="right")

    def _build_body(self):
        self.tabs = {
            "keyboard": DeviceTab(
                "keyboard", "Keyboard", ColorStore(CONFIG_FILE), ProfileStore(PROFILES_FILE),
            ),
            "mouse": DeviceTab(
                "mouse", "Mouse", ColorStore(MOUSE_CONFIG_FILE), ProfileStore(MOUSE_PROFILES_FILE),
            ),
        }
        for tab in self.tabs.values():
            tab.load_persisted()

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(side="top", fill="both", expand=True, padx=8, pady=(0, 8))

        # Both devices get the same shape: an outer tab, holding a nested
        # notebook whose RGB sub-tab is built by the one shared
        # _build_rgb_controls() call. Keyboard's nested notebook only has
        # that one sub-tab today, but it's structured the same as Mouse's
        # (which also has Macros) rather than as a special case, so the
        # RGB controls are genuinely the same code path for both devices,
        # not just similar-looking duplicates.
        self.keyboard_tab_frame = ttk.Frame(self.notebook)
        self.notebook.add(self.keyboard_tab_frame, text="Keyboard")

        self.keyboard_notebook = ttk.Notebook(self.keyboard_tab_frame)
        self.keyboard_notebook.pack(fill="both", expand=True)

        self.keyboard_rgb_frame = ttk.Frame(self.keyboard_notebook)
        self._build_rgb_controls(self.keyboard_rgb_frame, "keyboard")
        keyboard_grid = KeyboardGridFrame(
            self.keyboard_rgb_frame, on_click=lambda idx: self.paint_key("keyboard", idx)
        )
        keyboard_grid.pack(padx=10, pady=10, anchor="nw")
        self.keyboard_notebook.add(self.keyboard_rgb_frame, text="RGB")
        self.tabs["keyboard"].frame = keyboard_grid

        # The Mouse tab is split into RGB and Macros sub-tabs. These
        # aren't just a UI grouping -- they're driven by two genuinely
        # separate subsystems: RGB goes through this app's own OpenRGB SDK
        # connection (via _build_rgb_controls(), same as Keyboard above),
        # while Macros are read by mouse_macros_daemon.py's independent
        # process, over its own dynamically-discovered hidraw interface
        # (see that file's find_hidraw_device()).
        self.mouse_tab_frame = ttk.Frame(self.notebook)
        self.notebook.add(self.mouse_tab_frame, text="Mouse")

        self.mouse_notebook = ttk.Notebook(self.mouse_tab_frame)
        self.mouse_notebook.pack(fill="both", expand=True)

        self.mouse_rgb_frame = ttk.Frame(self.mouse_notebook)
        self._build_rgb_controls(self.mouse_rgb_frame, "mouse")
        mouse_zones = MouseZoneFrame(
            self.mouse_rgb_frame, on_click=lambda idx: self.paint_key("mouse", idx)
        )
        mouse_zones.pack(padx=10, pady=10, anchor="nw")
        self.mouse_notebook.add(self.mouse_rgb_frame, text="RGB")
        self.tabs["mouse"].frame = mouse_zones

        self.settings_store = SettingsStore()

        self.mouse_macros_frame = ttk.Frame(self.mouse_notebook)
        self.macro_store = MacroStore()
        self.macro_profile_store = ProfileStore(MOUSE_MACRO_PROFILES_FILE)
        self.macro_profiles = self.macro_profile_store.load()
        self.macro_frame = MacroConfigFrame(self.mouse_macros_frame, on_change=self._on_macros_changed)
        self.macro_frame.pack(padx=10, pady=10, anchor="nw")
        self.macro_frame.load_config(self.macro_store.load())
        self.mouse_notebook.add(self.mouse_macros_frame, text="Macros")

        self.active_kind = "keyboard"
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)
        self.keyboard_notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)
        self.mouse_notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    # ---- active-tab routing --------------------------------------------

    def _on_tab_changed(self, _event=None):
        # Identity comparison against the frames built above, rather than
        # indexing into a hardcoded kind-order list, so this stays correct
        # regardless of tab order and works for both nested notebooks.
        # Keyboard's nested notebook only ever has one sub-tab today, so
        # its selection doesn't affect active_kind, but is still routed
        # through here for consistency (and correctness if it ever grows
        # a second one).
        if self.nametowidget(self.notebook.select()) is self.mouse_tab_frame:
            selected_mouse_subtab = self.nametowidget(self.mouse_notebook.select())
            self.active_kind = "mouse" if selected_mouse_subtab is self.mouse_rgb_frame else "macros"
        else:
            self.active_kind = "keyboard"
        self._rebuild_profiles_menu()
        self._refresh_status_for_active_tab()

    def _active_tab(self):
        # None on the Macros tab, which isn't a device tab and has no
        # associated DeviceTab (color state, mode, profiles).
        return self.tabs.get(self.active_kind)

    def _active_device(self):
        if self.active_kind not in self.tabs:
            return None
        return self.connection.device(self.active_kind)

    def _refresh_status_for_active_tab(self):
        # The Macros tab isn't a DeviceTab (no color state, mode, or RGB
        # profiles of its own -- see _active_tab()), but it's still tied
        # to one physical device: mouse_macros_daemon.py reads the same
        # mouse's numberpad interface, and every macro it fires only ever
        # affects that mouse. Reflect the mouse's own connection status
        # here rather than a generic "not device-specific" message.
        tab = self.tabs["mouse"] if self.active_kind == "macros" else self._active_tab()
        if tab is None:
            self.status_var.set("● Macro configuration (not device-specific)")
            return
        device = self.connection.device(tab.kind)
        suffix = " (macros)" if self.active_kind == "macros" else ""
        if device is not None:
            self.status_var.set(f"● Connected to {device.name}{suffix}")
        elif self.connection.is_connected():
            self.status_var.set(f"● Connected — no {tab.label.lower()} detected")
        else:
            self.status_var.set(f"● Disconnected: {self.connection.last_error}")

    # ---- connection --------------------------------------------------

    def try_connect(self):
        self.status_var.set("Connecting...")
        self.update_idletasks()
        ok = self.connection.connect()
        for tab in self.tabs.values():
            self._set_tab_mode(tab, None)

        for kind, tab in self.tabs.items():
            device = self.connection.device(kind)
            if device is not None:
                tab.frame.build_from_device(device)
                tab.frame.set_enabled(True)
                self._apply_saved_layout(tab, device)
            else:
                reason = self.connection.last_error if not ok else f"No {tab.label.lower()} detected."
                tab.frame.build_placeholder(
                    f"Not connected.\n\n{reason}\n\n"
                    "Click Reconnect once the OpenRGB service is running and "
                    f"the {tab.label.lower()} is plugged in."
                )
                tab.frame.set_enabled(False)

        self._refresh_status_for_active_tab()
        self._rebuild_profiles_menu()
        self._autosize()

    def on_connection_lost(self, reason):
        self.status_var.set(f"● Disconnected: {reason}")
        for tab in self.tabs.values():
            tab.frame.set_enabled(False)
            self._set_tab_mode(tab, None)

    def _set_tab_mode(self, tab, mode):
        # Each RGB tab shows its own Mode indicator, always live (not just
        # when that tab happens to be selected), so update it directly
        # here rather than via a separate "refresh the active tab's label"
        # step.
        tab.current_mode = mode
        if tab.mode_var is not None:
            tab.mode_var.set(f"Mode: {mode}" if mode else "Mode: —")

    def ensure_direct_mode(self, tab, device):
        if tab.current_mode == "Direct":
            return
        self.connection.safe_call(device.set_mode, "Direct")
        if not self.connection.is_connected():
            self.on_connection_lost(self.connection.last_error)
            return
        self._set_tab_mode(tab, "Direct")

    # ---- color actions --------------------------------------------------

    def _set_current_color(self, hex_color):
        self.current_color_hex = hex_color
        # Shared across every RGB tab -- update all of them, not just the
        # one that changed it, so switching tabs shows the same color
        # rather than each device remembering its own.
        for tab in self.tabs.values():
            if tab.swatch is not None:
                tab.swatch.itemconfigure(tab.swatch_rect, fill=hex_color)

    def pick_color(self, kind):
        _, hex_color = colorchooser.askcolor(color=self.current_color_hex)
        if hex_color is None:
            return
        self._set_current_color(hex_color)

    def _toggle_eyedropper(self):
        self.eyedropper_active = not self.eyedropper_active
        if self.eyedropper_active:
            self.status_var.set("● Eyedropper active — click a key/zone to pick up its color")
        else:
            self._refresh_status_for_active_tab()

    def paint_key(self, kind, led_idx):
        tab = self.tabs[kind]
        device = self.connection.device(kind)
        if device is None:
            self.status_var.set("● Not connected — click Reconnect first")
            return
        if self.eyedropper_active:
            led = device.leds[led_idx]
            self._set_current_color(tab.led_colors.get(led.name) or rgbcolor_to_hex(led.colors[0]))
            self.eyedropper_active = False
            self._refresh_status_for_active_tab()
            return
        self.ensure_direct_mode(tab, device)
        if not self.connection.is_connected():
            return
        led = device.leds[led_idx]
        self.connection.safe_call(led.set_color, hex_to_rgbcolor(self.current_color_hex))
        if not self.connection.is_connected():
            self.on_connection_lost(self.connection.last_error)
            return
        tab.frame.set_key_color(led_idx, self.current_color_hex)
        tab.led_colors[led.name] = self.current_color_hex
        tab.persist_colors(self.current_color_hex)

    def fill_all(self, kind):
        tab = self.tabs[kind]
        device = self.connection.device(kind)
        if device is None:
            self.status_var.set("● Not connected — click Reconnect first")
            return
        self.ensure_direct_mode(tab, device)
        if not self.connection.is_connected():
            return
        colors = [hex_to_rgbcolor(self.current_color_hex)] * len(device.leds)
        self.connection.safe_call(device.set_colors, colors)
        if not self.connection.is_connected():
            self.on_connection_lost(self.connection.last_error)
            return
        tab.frame.set_all_colors(self.current_color_hex)
        tab.led_colors = {led.name: self.current_color_hex for led in device.leds}
        tab.persist_colors(self.current_color_hex)

    def clear_all(self, kind):
        tab = self.tabs[kind]
        device = self.connection.device(kind)
        if device is None:
            self.status_var.set("● Not connected — click Reconnect first")
            return
        self.ensure_direct_mode(tab, device)
        if not self.connection.is_connected():
            return
        colors = [hex_to_rgbcolor("#000000")] * len(device.leds)
        self.connection.safe_call(device.set_colors, colors)
        if not self.connection.is_connected():
            self.on_connection_lost(self.connection.last_error)
            return
        tab.frame.set_all_colors("#000000")
        tab.led_colors = {led.name: "#000000" for led in device.leds}
        tab.persist_colors(self.current_color_hex)

    # ---- profiles --------------------------------------------------

    def _ask_profile_name(self, title, existing, kind_label):
        """Prompt for a profile name, handling cancel / empty / overwrite
        confirmation. Returns the name, or None if the user backed out at
        any of those points. Shared by RGB and macro profile saving."""
        name = simpledialog.askstring(title, "Profile name:", parent=self)
        if name is None:
            return None
        name = name.strip()
        if not name:
            return None
        if name in existing and not messagebox.askyesno(
            "Overwrite Profile",
            f'A {kind_label} named "{name}" already exists. Overwrite it?',
            parent=self,
        ):
            return None
        return name

    def _confirm_profile_delete(self, name, kind_label):
        return messagebox.askyesno(
            "Delete Profile", f'Delete {kind_label} "{name}"? This cannot be undone.',
            parent=self,
        )

    def save_profile(self):
        if self.active_kind == "macros":
            self._save_macro_profile()
            return
        tab = self._active_tab()
        if tab is None:
            self.status_var.set("● Select the Keyboard or Mouse tab to save a profile")
            return
        name = self._ask_profile_name("Save Profile", tab.profiles, "profile")
        if name is None:
            return
        tab.profiles[name] = {"leds": dict(tab.led_colors)}
        tab.profile_store.save(tab.profiles)
        self._rebuild_profiles_menu()
        self.status_var.set(f'● Saved profile "{name}"' if self._active_device() is not None
                             else f'● Disconnected — saved profile "{name}"')

    def delete_profile(self, name):
        if self.active_kind == "macros":
            self._delete_macro_profile(name)
            return
        tab = self._active_tab()
        if name not in tab.profiles or not self._confirm_profile_delete(name, "profile"):
            return
        del tab.profiles[name]
        tab.profile_store.save(tab.profiles)
        self._rebuild_profiles_menu()
        self.status_var.set(f'● Deleted profile "{name}"')

    def load_profile(self, name):
        if self.active_kind == "macros":
            self._load_macro_profile(name)
            return
        tab = self._active_tab()
        profile = tab.profiles.get(name)
        if profile is None:
            return
        device = self._active_device()
        if device is None:
            self.status_var.set("● Not connected — click Reconnect first")
            return
        self.ensure_direct_mode(tab, device)
        if not self.connection.is_connected():
            return
        saved_leds = profile.get("leds", {})
        colors = []
        for led in device.leds:
            saved = saved_leds.get(led.name)
            colors.append(hex_to_rgbcolor(saved) if saved is not None else led.colors[0])
        self.connection.safe_call(device.set_colors, colors)
        if not self.connection.is_connected():
            self.on_connection_lost(self.connection.last_error)
            return
        for idx, color in enumerate(colors):
            tab.frame.set_key_color(idx, rgbcolor_to_hex(color))
        tab.led_colors = {led.name: rgbcolor_to_hex(c) for led, c in zip(device.leds, colors)}
        tab.persist_colors(self.current_color_hex)
        self.status_var.set(f'● Connected — loaded profile "{name}"')

    # ---- macro profiles --------------------------------------------------
    # Same Save/Load/Delete pattern as the RGB color profiles above, just
    # persisting the numberpad's button->action mapping (MacroConfigFrame's
    # export_config()/load_config()) instead of LED colors -- separate
    # methods rather than folding into the RGB ones above since there's no
    # device/led_colors/current_color_hex involved on this tab at all.

    def _save_macro_profile(self):
        name = self._ask_profile_name(
            "Save Macro Profile", self.macro_profiles, "macro profile"
        )
        if name is None:
            return
        self.macro_profiles[name] = self.macro_frame.export_config()
        self.macro_profile_store.save(self.macro_profiles)
        self._rebuild_profiles_menu()
        self.status_var.set(f'● Saved macro profile "{name}"')

    def _delete_macro_profile(self, name):
        if name not in self.macro_profiles or not self._confirm_profile_delete(
            name, "macro profile"
        ):
            return
        del self.macro_profiles[name]
        self.macro_profile_store.save(self.macro_profiles)
        self._rebuild_profiles_menu()
        self.status_var.set(f'● Deleted macro profile "{name}"')

    def _load_macro_profile(self, name):
        profile = self.macro_profiles.get(name)
        if profile is None:
            return
        self.macro_frame.load_config(profile)
        # load_config() suppresses on_change while it applies the profile
        # (see MacroConfigFrame -- so opening/loading never wipes the real
        # saved config, the bug fixed earlier), so it doesn't persist this
        # on its own -- do that explicitly, same as every other macro edit.
        self.macro_store.save(profile)
        self.status_var.set(f'● Loaded macro profile "{name}"')

    # ---- macros --------------------------------------------------

    def _on_macros_changed(self, config):
        self.macro_store.save(config)

    # ---- persistence --------------------------------------------------

    def _apply_saved_layout(self, tab, device):
        colors = []
        for led in device.leds:
            saved = tab.led_colors.get(led.name)
            if saved is not None:
                colors.append(hex_to_rgbcolor(saved))
            else:
                colors.append(led.colors[0])
        self.ensure_direct_mode(tab, device)
        if not self.connection.is_connected():
            return
        self.connection.safe_call(device.set_colors, colors)
        if not self.connection.is_connected():
            self.on_connection_lost(self.connection.last_error)
            return
        for idx, color in enumerate(colors):
            tab.frame.set_key_color(idx, rgbcolor_to_hex(color))
        # Rebuild led_colors from what we just applied, keyed by name.
        tab.led_colors = {led.name: rgbcolor_to_hex(c) for led, c in zip(device.leds, colors)}

    # ---- shutdown --------------------------------------------------

    def _on_close(self):
        self.connection.disconnect()
        self.destroy()


if __name__ == "__main__":
    app = App()
    app.mainloop()
