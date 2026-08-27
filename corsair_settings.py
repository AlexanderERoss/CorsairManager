#!/usr/bin/env python3
"""Corsair K70 RGB PRO Optical-Mechanical control panel.

Talks to a local OpenRGB SDK server (expected to be running as the
unprivileged `corsairmanager` service account, see setup/) over
127.0.0.1:6742. Never touches /dev/hidraw directly.
"""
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

APP_BG = "#000000"
SEPARATOR_BG = "#222222"
FG_TEXT = "#e6e6e6"
KEY_SIZE = 80           # 40px base size, twice as big
KEY_RADIUS = 16
KEY_BODY_COLOR = "#000000"

MOUSE_UNSUPPORTED_TEXT = (
    "Corsair Scimitar RGB Elite (PID 1B1C:1BE3) is not yet supported.\n\n"
    "No open-source OpenRGB protocol implementation exists for this exact "
    "device revision. Getting it working would require capturing and "
    "reverse-engineering its USB protocol (e.g. from iCUE on Windows).\n\n"
    "This is separate, deferred future work."
)


def hex_to_rgbcolor(hex_str):
    return RGBColor.fromHEX(hex_str)


def rgbcolor_to_hex(color):
    return f"#{color.red:02x}{color.green:02x}{color.blue:02x}"


class OpenRGBConnection:
    def __init__(self, host=OPENRGB_HOST, port=OPENRGB_PORT):
        self.host = host
        self.port = port
        self.client = None
        self.device = None
        self.last_error = None

    def is_connected(self):
        return self.client is not None and self.device is not None

    def connect(self):
        self.client = None
        self.device = None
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
            # by our PID patch. Everything this app needs (device/LED/zone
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
        if not keyboards:
            self.last_error = "No keyboard detected — is it plugged in?"
            client.disconnect()
            return False

        self.client = client
        self.device = keyboards[0]
        self.last_error = None
        return True

    def disconnect(self):
        if self.client is not None:
            try:
                self.client.disconnect()
            except Exception:
                pass
        self.client = None
        self.device = None

    def safe_call(self, fn, *args, **kwargs):
        if not self.is_connected():
            return None
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            self.last_error = f"Lost connection: {e}"
            self.device = None
            self.client = None
            return None


class ColorStore:
    def __init__(self, path=CONFIG_FILE):
        self.path = path

    def load(self):
        try:
            with open(self.path, "r") as f:
                data = json.load(f)
                if "leds" not in data:
                    data["leds"] = {}
                if "current_color" not in data:
                    data["current_color"] = "#ffffff"
                return data
        except (FileNotFoundError, json.JSONDecodeError):
            return {"leds": {}, "current_color": "#ffffff"}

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


class ProfileStore:
    def __init__(self, path=PROFILES_FILE):
        self.path = path

    def load(self):
        try:
            with open(self.path, "r") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def save(self, profiles):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=self.path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(profiles, f, indent=2)
            os.replace(tmp_path, self.path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise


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
                                          fill=fg_color, font=font, justify="center")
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
        self.itemconfigure(self._text_id, fill=fg_color)


# Physical layout of a typical full-size ANSI keyboard, expressed as rows of
# (led_name, width_in_key_units) -- (None, width) is blank space, no key.
# led_name must match RGBController LED names exactly; entries are consumed
# in device order, so a name appearing more than once (e.g. the spacebar's
# three separately-addressable segments) picks up one LED per occurrence.
LAYOUT_TEMPLATE = [
    [("Profile", 1), ("Light", 1), ("Lock", 1), (None, 1.5), ("Logo", 1), (None, 4.5),
     ("Key: Media Mute", 1)],
    [("Key: Escape", 1), (None, 0.5),
     ("Key: F1", 1), ("Key: F2", 1), ("Key: F3", 1), ("Key: F4", 1), (None, 0.25),
     ("Key: F5", 1), ("Key: F6", 1), ("Key: F7", 1), ("Key: F8", 1), (None, 0.25),
     ("Key: F9", 1), ("Key: F10", 1), ("Key: F11", 1), ("Key: F12", 1), (None, 0.5),
     ("Key: Print Screen", 1), ("Key: Scroll Lock", 1), ("Key: Pause/Break", 1), (None, 0.5),
     ("Key: Media Stop", 1), ("Key: Media Previous", 1), ("Key: Media Play/Pause", 1),
     ("Key: Media Next", 1)],
    [("Key: `", 1), ("Key: 1", 1), ("Key: 2", 1), ("Key: 3", 1), ("Key: 4", 1), ("Key: 5", 1),
     ("Key: 6", 1), ("Key: 7", 1), ("Key: 8", 1), ("Key: 9", 1), ("Key: 0", 1), ("Key: -", 1),
     ("Key: =", 1), ("Key: Backspace", 2), (None, 0.5),
     ("Key: Insert", 1), ("Key: Home", 1), ("Key: Page Up", 1), (None, 0.5),
     ("Key: Num Lock", 1), ("Key: Number Pad /", 1), ("Key: Number Pad *", 1),
     ("Key: Number Pad -", 1)],
    [("Key: Tab", 1.5), ("Key: Q", 1), ("Key: W", 1), ("Key: E", 1), ("Key: R", 1),
     ("Key: T", 1), ("Key: Y", 1), ("Key: U", 1), ("Key: I", 1), ("Key: O", 1),
     ("Key: P", 1), ("Key: [", 1), ("Key: ]", 1), ("Key: \\ (ANSI)", 1.5), (None, 0.5),
     ("Key: Delete", 1), ("Key: End", 1), ("Key: Page Down", 1), (None, 0.5),
     ("Key: Number Pad 7", 1), ("Key: Number Pad 8", 1), ("Key: Number Pad 9", 1),
     ("Key: Number Pad +", 1)],
    [("Key: Caps Lock", 1.75), ("Key: A", 1), ("Key: S", 1), ("Key: D", 1), ("Key: F", 1),
     ("Key: G", 1), ("Key: H", 1), ("Key: J", 1), ("Key: K", 1), ("Key: L", 1),
     ("Key: ;", 1), ("Key: '", 1), ("Key: Enter", 2.25), (None, 4),
     ("Key: Number Pad 4", 1), ("Key: Number Pad 5", 1), ("Key: Number Pad 6", 1)],
    [("Key: Left Shift", 2.25), ("Key: Z", 1), ("Key: X", 1), ("Key: C", 1), ("Key: V", 1),
     ("Key: B", 1), ("Key: N", 1), ("Key: M", 1), ("Key: ,", 1), ("Key: .", 1),
     ("Key: /", 1), ("Key: Right Shift", 2.75), (None, 1), ("Key: Up Arrow", 1), (None, 1),
     ("Key: Number Pad 1", 1), ("Key: Number Pad 2", 1), ("Key: Number Pad 3", 1),
     ("Key: Number Pad Enter", 1)],
    [("Key: Left Control", 1.25), ("Key: Left Windows", 1.25), ("Key: Left Alt", 1.25),
     ("Key: Space", 25 / 12), ("Key: Space", 25 / 12), ("Key: Space", 25 / 12),
     ("Key: Right Alt", 1.25), ("Key: Right Fn", 1), ("Key: Menu", 1),
     ("Key: Right Control", 1.25), (None, 0.5),
     ("Key: Left Arrow", 1), ("Key: Down Arrow", 1), ("Key: Right Arrow", 1), (None, 0.5),
     ("Key: Number Pad 0", 2), ("Key: Number Pad .", 1)],
]

GAP = 3


class KeyboardGridFrame(tk.Frame):
    def __init__(self, master, on_key_click):
        super().__init__(master, bg=SEPARATOR_BG)
        self.on_key_click = on_key_click
        self.buttons_by_index = {}
        self.enabled = True
        self._placeholder_label = None

    def _clear(self):
        for child in self.winfo_children():
            child.destroy()
        self.buttons_by_index = {}
        self._placeholder_label = None
        self.configure(width=0, height=0)

    def build_placeholder(self, message):
        self._clear()
        label = tk.Label(self, text=message, justify="center", anchor="center",
                          bg=SEPARATOR_BG, fg=FG_TEXT)
        label.grid(row=0, column=0, padx=40, pady=40)
        self._placeholder_label = label

    def build_from_device(self, device):
        self._clear()
        if not device.leds:
            self.build_placeholder("No LEDs reported by device.")
            return

        by_name = defaultdict(deque)
        for i, led in enumerate(device.leds):
            by_name[led.name].append(i)

        max_x = 0
        row_idx = 0
        for row in LAYOUT_TEMPLATE:
            x = 0
            y = row_idx * (KEY_SIZE + GAP)
            for name, units in row:
                width_px = round(units * KEY_SIZE)
                if name is not None and by_name.get(name):
                    self._make_key_button(x, y, width_px, KEY_SIZE, by_name[name].popleft(), device)
                x += width_px + GAP
            max_x = max(max_x, x)
            row_idx += 1

        # LEDs the template didn't place (layout drift safety net) get an extra row.
        leftover = sorted(idx for indices in by_name.values() for idx in indices)
        total_h = row_idx * (KEY_SIZE + GAP)
        if leftover:
            y = total_h + 10
            tk.Label(self, text="Other LEDs:", bg=SEPARATOR_BG, fg=FG_TEXT).place(x=0, y=y)
            y += 24
            x = 0
            for led_idx in leftover:
                self._make_key_button(x, y, KEY_SIZE, KEY_SIZE, led_idx, device)
                x += KEY_SIZE + GAP
            max_x = max(max_x, x)
            total_h = y + KEY_SIZE + 10

        self.configure(width=max_x, height=total_h)

    def _make_key_button(self, x, y, width, height, led_idx, device):
        led = device.leds[led_idx]
        name = led.name.removeprefix("Key: ")
        color_hex = rgbcolor_to_hex(led.colors[0])
        btn = RoundedKeyButton(
            self, text=name, width=width, height=height, bg_color=KEY_BODY_COLOR,
            fg_color=color_hex,
            command=lambda idx=led_idx: self._handle_click(idx),
        )
        btn.place(x=x, y=y)
        self.buttons_by_index.setdefault(led_idx, []).append(btn)

    def _handle_click(self, led_idx):
        if not self.enabled:
            return
        self.on_key_click(led_idx)

    def set_key_color(self, led_idx, hex_color):
        for btn in self.buttons_by_index.get(led_idx, []):
            btn.set_colors(KEY_BODY_COLOR, hex_color)

    def set_all_colors(self, hex_color):
        for buttons in self.buttons_by_index.values():
            for btn in buttons:
                btn.set_colors(KEY_BODY_COLOR, hex_color)

    def set_enabled(self, enabled):
        self.enabled = enabled


class MouseTabFrame(ttk.Frame):
    def __init__(self, master):
        super().__init__(master)
        label = ttk.Label(
            self, text=MOUSE_UNSUPPORTED_TEXT, justify="left", wraplength=480
        )
        label.pack(padx=30, pady=30, anchor="center")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Corsair Settings")
        self.configure(bg=APP_BG)
        self._apply_dark_theme()

        self.connection = OpenRGBConnection()
        self.color_store = ColorStore()
        store_data = self.color_store.load()
        self.led_colors = dict(store_data.get("leds", {}))
        self.current_color_hex = store_data.get("current_color", "#ffffff")
        self._current_mode = None

        self.profile_store = ProfileStore()
        self.profiles = self.profile_store.load()

        self._build_menu()
        self._build_toolbar()
        self._build_body()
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
        self._rebuild_profiles_menu()
        menubar.add_cascade(label="Profiles", menu=self.profiles_menu)

        self.config(menu=menubar)

    def _rebuild_profiles_menu(self):
        self.profiles_menu.delete(2, "end")

        if not self.profiles:
            self.profiles_menu.add_command(label="(no saved profiles)", state="disabled")
            return

        for name in sorted(self.profiles.keys()):
            entry_menu = self._make_menu(self.profiles_menu)
            entry_menu.add_command(label="Load", command=lambda n=name: self.load_profile(n))
            entry_menu.add_command(label="Delete", command=lambda n=name: self.delete_profile(n))
            self.profiles_menu.add_cascade(label=name, menu=entry_menu)

    def _build_toolbar(self):
        bar = ttk.Frame(self)
        bar.pack(side="top", fill="x", padx=8, pady=6)

        self.status_var = tk.StringVar(value="Connecting...")
        ttk.Label(bar, textvariable=self.status_var).pack(side="left")

        ttk.Button(bar, text="Reconnect", command=self.try_connect).pack(
            side="left", padx=(10, 20)
        )

        self.swatch = tk.Canvas(bar, width=24, height=24, highlightthickness=1,
                                 highlightbackground="#888888", bg=APP_BG)
        self.swatch_rect = self.swatch.create_rectangle(
            0, 0, 24, 24, fill=self.current_color_hex, outline=""
        )
        self.swatch.pack(side="left")

        ttk.Button(bar, text="Pick Color", command=self.pick_color).pack(
            side="left", padx=(6, 20)
        )

        ttk.Button(bar, text="Fill All", command=self.fill_all).pack(side="left", padx=4)
        ttk.Button(bar, text="Turn Off", command=self.clear_all).pack(side="left", padx=4)

        ttk.Button(
            bar, text="Set as Static (persist)", command=self.set_static
        ).pack(side="left", padx=(20, 4))

        self.mode_var = tk.StringVar(value="Mode: —")
        ttk.Label(bar, textvariable=self.mode_var).pack(side="right")

    def _build_body(self):
        notebook = ttk.Notebook(self)
        notebook.pack(side="top", fill="both", expand=True, padx=8, pady=(0, 8))

        keyboard_tab = ttk.Frame(notebook)
        self.grid_frame = KeyboardGridFrame(keyboard_tab, on_key_click=self.paint_key)
        self.grid_frame.pack(padx=10, pady=10, anchor="nw")
        notebook.add(keyboard_tab, text="Keyboard")

        mouse_tab = MouseTabFrame(notebook)
        notebook.add(mouse_tab, text="Mouse (Unsupported)")

    # ---- connection --------------------------------------------------

    def try_connect(self):
        self.status_var.set("Connecting...")
        self.update_idletasks()
        ok = self.connection.connect()
        self._current_mode = None
        if ok:
            self.status_var.set(f"● Connected to {self.connection.device.name}")
            self.grid_frame.build_from_device(self.connection.device)
            self.grid_frame.set_enabled(True)
            self.apply_saved_layout()
            self._refresh_mode_label()
        else:
            self.status_var.set(f"● Disconnected: {self.connection.last_error}")
            self.grid_frame.build_placeholder(
                f"Not connected.\n\n{self.connection.last_error}\n\n"
                "Click Reconnect once the OpenRGB service is running and "
                "the keyboard is plugged in."
            )
        self._autosize()

    def on_connection_lost(self, reason):
        self.status_var.set(f"● Disconnected: {reason}")
        self.grid_frame.set_enabled(False)

    def _refresh_mode_label(self):
        if self.connection.is_connected():
            self.mode_var.set(f"Mode: {self._current_mode or 'unknown'}")
        else:
            self.mode_var.set("Mode: —")

    def ensure_direct_mode(self):
        if not self.connection.is_connected():
            return
        if self._current_mode == "Direct":
            return
        result_ok = self.connection.safe_call(
            self.connection.device.set_mode, "Direct"
        )
        if not self.connection.is_connected():
            self.on_connection_lost(self.connection.last_error)
            return
        self._current_mode = "Direct"
        self._refresh_mode_label()

    def set_static(self):
        if not self.connection.is_connected():
            return
        self.connection.safe_call(
            self.connection.device.set_mode, "Static", save=True
        )
        if not self.connection.is_connected():
            self.on_connection_lost(self.connection.last_error)
            return
        self._current_mode = "Static"
        self._refresh_mode_label()
        self.status_var.set(
            "● Connected — Static mode set. Click any key to resume per-key editing."
        )

    # ---- color actions --------------------------------------------------

    def pick_color(self):
        _, hex_color = colorchooser.askcolor(color=self.current_color_hex)
        if hex_color is None:
            return
        self.current_color_hex = hex_color
        self.swatch.itemconfigure(self.swatch_rect, fill=hex_color)

    def paint_key(self, led_idx):
        if not self.connection.is_connected():
            self.status_var.set("● Not connected — click Reconnect first")
            return
        self.ensure_direct_mode()
        if not self.connection.is_connected():
            return
        led = self.connection.device.leds[led_idx]
        self.connection.safe_call(led.set_color, hex_to_rgbcolor(self.current_color_hex))
        if not self.connection.is_connected():
            self.on_connection_lost(self.connection.last_error)
            return
        self.grid_frame.set_key_color(led_idx, self.current_color_hex)
        self.led_colors[led.name] = self.current_color_hex
        self.persist()

    def fill_all(self):
        if not self.connection.is_connected():
            self.status_var.set("● Not connected — click Reconnect first")
            return
        self.ensure_direct_mode()
        if not self.connection.is_connected():
            return
        device = self.connection.device
        colors = [hex_to_rgbcolor(self.current_color_hex)] * len(device.leds)
        self.connection.safe_call(device.set_colors, colors)
        if not self.connection.is_connected():
            self.on_connection_lost(self.connection.last_error)
            return
        self.grid_frame.set_all_colors(self.current_color_hex)
        self.led_colors = {led.name: self.current_color_hex for led in device.leds}
        self.persist()

    def clear_all(self):
        if not self.connection.is_connected():
            self.status_var.set("● Not connected — click Reconnect first")
            return
        self.ensure_direct_mode()
        if not self.connection.is_connected():
            return
        device = self.connection.device
        colors = [hex_to_rgbcolor("#000000")] * len(device.leds)
        self.connection.safe_call(device.set_colors, colors)
        if not self.connection.is_connected():
            self.on_connection_lost(self.connection.last_error)
            return
        self.grid_frame.set_all_colors("#000000")
        self.led_colors = {led.name: "#000000" for led in device.leds}
        self.persist()

    # ---- profiles --------------------------------------------------

    def save_profile(self):
        name = simpledialog.askstring(
            "Save Profile", "Profile name:", parent=self
        )
        if name is None:
            return
        name = name.strip()
        if not name:
            return
        if name in self.profiles and not messagebox.askyesno(
            "Overwrite Profile", f'A profile named "{name}" already exists. Overwrite it?',
            parent=self,
        ):
            return
        self.profiles[name] = {"leds": dict(self.led_colors)}
        self.profile_store.save(self.profiles)
        self._rebuild_profiles_menu()
        self.status_var.set(f'● Saved profile "{name}"' if self.connection.is_connected()
                             else f'● Disconnected — saved profile "{name}"')

    def delete_profile(self, name):
        if name not in self.profiles:
            return
        if not messagebox.askyesno(
            "Delete Profile", f'Delete profile "{name}"? This cannot be undone.',
            parent=self,
        ):
            return
        del self.profiles[name]
        self.profile_store.save(self.profiles)
        self._rebuild_profiles_menu()
        self.status_var.set(f'● Deleted profile "{name}"')

    def load_profile(self, name):
        profile = self.profiles.get(name)
        if profile is None:
            return
        if not self.connection.is_connected():
            self.status_var.set("● Not connected — click Reconnect first")
            return
        self.ensure_direct_mode()
        if not self.connection.is_connected():
            return
        device = self.connection.device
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
            self.grid_frame.set_key_color(idx, rgbcolor_to_hex(color))
        self.led_colors = {led.name: rgbcolor_to_hex(c) for led, c in zip(device.leds, colors)}
        self.persist()
        self.status_var.set(f'● Connected — loaded profile "{name}"')

    # ---- persistence --------------------------------------------------

    def persist(self):
        self.color_store.save({
            "leds": self.led_colors,
            "current_color": self.current_color_hex,
        })

    def apply_saved_layout(self):
        device = self.connection.device
        colors = []
        for led in device.leds:
            saved = self.led_colors.get(led.name)
            if saved is not None:
                colors.append(hex_to_rgbcolor(saved))
            else:
                colors.append(led.colors[0])
        self.ensure_direct_mode()
        if not self.connection.is_connected():
            return
        self.connection.safe_call(device.set_colors, colors)
        if not self.connection.is_connected():
            self.on_connection_lost(self.connection.last_error)
            return
        for idx, color in enumerate(colors):
            self.grid_frame.set_key_color(idx, rgbcolor_to_hex(color))
        # Rebuild led_colors from what we just applied, keyed by name.
        self.led_colors = {led.name: rgbcolor_to_hex(c) for led, c in zip(device.leds, colors)}

    # ---- shutdown --------------------------------------------------

    def _on_close(self):
        self.connection.disconnect()
        self.destroy()


if __name__ == "__main__":
    app = App()
    app.mainloop()
