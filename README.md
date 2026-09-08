# Corsair Settings

Linux RGB control for the **Corsair K70 RGB PRO Optical-Mechanical** keyboard
(USB `1B1C:1BC6`) and the **Corsair Scimitar RGB Elite** mouse (USB
`1B1C:1BE3`) — two devices with no official Linux support and no existing
open-source OpenRGB implementation. This project adds that support and
provides a small desktop app to drive both. It also remaps the Scimitar's
12-button numberpad grid to keystrokes/commands — those buttons don't
generate standard input events at all, so this needed its own
reverse-engineered daemon (see "Numberpad macro daemon" below).

## Installation

From-source install — this repo ships no vendored OpenRGB source tree and no
prebuilt binary. The patches live as ordinary commits on top of upstream, on
a personal fork (`AlexanderERoss/OpenRGB`), rather than as `.diff` files in
this repo — clone that fork instead of upstream and the patches are already
applied.

```bash
# 1. System prerequisites (build toolchain + runtime)
sudo apt update
sudo apt install -y build-essential qt6-base-dev qt6-base-dev-tools qt6-svg-dev \
    qt6-tools-dev libusb-1.0-0-dev libhidapi-dev pkg-config qmake6 libmbedtls-dev \
    python3-tk git ydotool

# 2. Clone this project
git clone <your-repo-url> CorsairSettings
cd CorsairSettings

# 3. Clone the patched OpenRGB fork (patches are already applied as commits
#    -- see "The patched OpenRGB build" below for exactly which ones)
git clone git@github.com:AlexanderERoss/OpenRGB.git setup/openrgb-source

# 4. Build
cd setup/openrgb-source
qmake6 OpenRGB.pro
make -j"$(nproc)"

# 5. Put the built binary where the installer script expects to find it
cp openrgb ../openrgb-corsairmanager
cd ../..

# 6. Python side -- needs to exist before step 7, which uses it
python3 -m venv .venv
.venv/bin/pip install openrgb-python

# 7. Install everything: the RGB service/udev/isolated account/boot-cycle
#    timer, the numberpad macro daemon/udev/ydotool, and the GNOME
#    application launcher. One idempotent script, safe to re-run any time
#    (e.g. after moving the project directory, or to pick up a change to
#    any installed file).
setup/setup.sh

# 8. Replug the keyboard and/or mouse so the new udev rules actually apply
#    (skip whichever wasn't plugged in yet)

# 9. Run it (or use the GNOME launcher setup/setup.sh just installed)
.venv/bin/python3 corsair_settings.py
```

## Why this exists

Corsair's K70 RGB PRO Optical-Mechanical shares its lighting protocol with
the standard K70 RGB PRO / K70 RGB PRO V2 (same "Corsair V2 Peripheral"
family inside OpenRGB), but its USB product ID isn't registered anywhere —
not in the stock Ubuntu `openrgb` package, not in current upstream OpenRGB
git, and not in `ckb-next`. This project:

1. Patches OpenRGB to recognize the device and reuse the existing K70 Pro
   protocol/keymap for it.
2. Fixes a real hardware quirk found by reverse-engineering against the
   physical keyboard (see below).
3. Similarly patches OpenRGB to recognize the Corsair Scimitar RGB Elite
   mouse, whose lighting zones were reverse-engineered from scratch against
   the physical device (see below).
4. Runs the patched OpenRGB build as a hardened background service under an
   isolated system account, for a specific security reason (also below).
5. Ships a small Tkinter app, `corsair_settings.py`, as the actual day-to-day
   control panel for both devices.

## Architecture

```
corsair_settings.py  →  TCP 127.0.0.1:6742  →  openrgb-corsairmanager.service
   (your user account)      (SDK protocol)         (runs as `corsairmanager`)
                                                            │
                                                     /dev/hidraw (interface 1 only,
                                                      per device)
                                                       │              │
                                             Corsair K70 RGB    Corsair Scimitar
                                               PRO OM (kbd)      RGB Elite (mouse)
```

### Security isolation: why a dedicated service account

Both devices expose multiple USB HID interfaces beyond the one this project
needs. The keyboard's interface 0 reports actual keystrokes (a keylogger's
dream if any untrusted process can read it); the mouse similarly exposes a
keystroke-injection-capable interface (interface 3, used for its onboard
macro buttons) that this project never touches. Interface 1 is the RGB
lighting control channel this project needs on both devices. Rather than let
the desktop user's own processes open either device's HID nodes directly,
the OpenRGB server runs as a separate, unprivileged system account
(`corsairmanager`) that:

- Has no login shell and no home directory.
- Is granted udev access to **only** interface 1 of each device
  (`62-corsair-corsairmanager.rules`), never the keystroke-capable
  interfaces.
- Runs under systemd hardening (`NoNewPrivileges`, `ProtectSystem=strict`,
  `ProtectHome`, restricted `ReadWritePaths`).
- Listens only on `127.0.0.1:6742`, never on the network.

Your regular user account (and `corsair_settings.py`, which runs as you)
never touches `/dev/hidraw*` — it only ever speaks the OpenRGB SDK protocol
over that loopback TCP socket.

### Boot-time restart cycle

OpenRGB sends the keyboard/mouse their one-time "switch to software control"
handoff **only at device-detection time**, i.e. when `openrgb-corsairmanager`
starts — and this build has no working USB hotplug. In practice the K70 OM
firmware does not reliably latch that handoff on the first attempt at cold
boot (the mouse tolerates it fine; the keyboard does not — its control
endpoint is slower and uses a more fragile multi-packet write path). A bare
service restart doesn't push colors either — only an actual SDK client
connecting and calling `set_colors` does that.

An earlier version of this fix used a udev `ACTION=="add"` rule to trigger a
single delayed restart. Confirmed 2026-08-31 that this doesn't actually work:
it fires during udev's very early boot coldplug replay, before the system
D-Bus (which the restart mechanism needed) is reliably up, so it silently
never fired on a real cold boot. Replaced with
**`openrgb-corsairmanager-boot-cycle.timer`**, a plain systemd timer (needs no
D-Bus round-trip, since it's one systemd unit triggering another within the
same systemd instance) that fires 5 seconds after boot and runs
`setup/corsair-boot-restart-cycle.sh`: restarts `openrgb-corsairmanager` **3
times**, spaced by the user-configurable **Service Refresh Rate on
Initialization** (Settings menu in `corsair_settings.py`, default 8s — a
single restart wasn't reliably enough), then does exactly **one** color
re-push after the last restart (not one per restart — the keyboard was
observed coming up correctly either side of restarts that had no push
attached, so openrgb-corsairmanager and/or the K70 itself appears to already
retain the last-known color across a restart on its own).

This is the only automatic RGB-recovery mechanism in the project — it runs
once, at boot, and nothing restarts anything mid-session. A suspend/resume
RGB drop, or the server otherwise getting into a bad state mid-session, is
not auto-recovered; relaunch `corsair_settings.py` to fix it by hand. (An
automatic suspend/resume watchdog was built and then removed 2026-08-31 —
see `system_changes.txt` for the history of what was tried.)

### The patched OpenRGB build

Built from [`AlexanderERoss/OpenRGB`](https://github.com/AlexanderERoss/OpenRGB),
a personal fork of upstream OpenRGB, cloned into `setup/openrgb-source/` per
the Installation steps above. Base is upstream commit `49e16871` ("Adjust
button position in MSI"), with four commits of this project's own on top —
patches live as ordinary git history on that fork rather than as `.diff`
files in this repo:

1. `6a914273` — K70 OM device support
2. `2cf88140` — headless SDK-server crash fix (unrelated to K70 OM, see below)
3. `8ecd0f64` — Scimitar RGB Elite mouse support (see below)
4. `cce49c8f` — software-control handoff recovery (see below)

1. **Device registration** — adds PID `0x1BC6` to the Corsair V2 device table
   with the same HID detector, zone layout, and keymap as the K70 RGB PRO,
   since the OM variant shares the same PCB/LED indexing.
2. **Packet-size fix** — the OM's firmware doesn't answer a capability-probe
   query the driver sends during setup within its timeout, so the driver's
   packet-size negotiation silently fell back to a 65-byte minimum instead
   of the real 1024-byte size the USB endpoint actually supports. At 65
   bytes, a full-keyboard color update has to be split across several
   follow-up packets, and this firmware only ever applies the first one —
   in practice, only ~15 of 115 keys would light up. The fix forces the
   correct packet size specifically for this PID, so a full update always
   fits in one packet. Verified against the physical keyboard: all 115 LEDs
   light correctly, per-key colors map to the right physical keys, and
   live animated effects (Direct mode) run smoothly.

The build output lands at `setup/openrgb-corsairmanager` (what
`setup/setup.sh` installs). Neither that binary nor the
`setup/openrgb-source/` tree it's built from is committed to this repo
(both are gitignored) — the fork's commit history above is the source of
truth, and the Installation steps rebuild the binary fresh from a clone
of it.

### Scimitar RGB Elite mouse support

The Scimitar RGB Elite (`1B1C:1BE3`) turned out to speak the same "Corsair
V2 Peripheral" protocol as the K70 — confirmed by pulling its raw USB HID
report descriptors, which showed interfaces 1 and 2 both using vendor usage
page `0xFF42`, the same page the keyboard's interface 1 uses. Interface 1
(bidirectional, 128-byte reports) is used as the lighting control channel,
matching its role on every other device in this protocol family. Interface 2
(input-only, 64-byte reports) isn't part of the RGB protocol at all — it
turned out to be the numberpad grid's raw button-state channel; see
"Numberpad macro daemon" below.

The mouse has **5 independently addressable lighting zones**, found by
setting each to a distinct color and visually confirming which physical LED
responded (the same iterative, hands-on process used for the keyboard's
packet-size fix — the zone layout isn't documented anywhere and can't be
derived from the USB descriptors alone):

| Zone | Physical location |
|---|---|
| `Logo` | The Corsair logo |
| `Scroll Wheel` | Scroll wheel |
| `Front Light` | A front-facing light (purpose, e.g. DPI-stage indicator, not confirmed) |
| `Buttons` | The whole 12-button side numberpad grid, lit as one group |
| `Side Light` | A separate accent light near the buttons |

Registered via `DetectCorsairV2HardwareControllers` (matching the Katar
Pro's precedent — a plain wired mouse, same class the keyboard already uses
successfully), not `DetectCorsairV2SoftwareControllers` (reserved in this
codebase for wireless-dongle mice). Unlike the K70 OM, no packet-size quirk
was needed — Direct mode worked correctly against this device without any
additional fix.

### Numberpad macro daemon

The Scimitar's 12-button numberpad grid doesn't generate any standard input
event — confirmed by watching `evtest` on both `/dev/input/event3` (the
mouse's keyboard-emulation interface) and `/dev/input/event2` (its standard
mouse-button interface) while pressing every button: both came back
completely empty. The buttons only exist as raw HID reports on the mouse's
vendor interface (interface 2 — the same one mentioned above), reverse-
engineered by watching raw bytes there while pressing each button in turn:

- Report layout: `byte0=0x00`, `byte1=0x02` (fixed header), then a
  sequential bitmask — buttons 1-3 are byte2 bits 5-7 (`0x20`/`0x40`/`0x80`),
  buttons 4-11 are byte3 bits 0-7, button 12 is byte4 bit 0.

Because these presses never reach the kernel's generic input subsystem, no
evdev-based remapping tool (`input-remapper`, `xbindkeys`, etc.) can see
them — that was the originally planned approach, ruled out once this was
discovered. Instead:

- **`mouse_macros_daemon.py`** looks up the mouse's numberpad hidraw node
  dynamically at every start (by vendor/product ID + USB interface number
  via sysfs, not a fixed `/dev/hidrawN` path — that numbering isn't stable
  across replugs/reboots, confirmed in practice), reads it directly,
  decodes the bitmask, edge-detects button-down transitions, and fires
  whatever's configured for that button — a keystroke sequence via
  `ydotool key`, or a shell command via `bash -c` — reading
  `~/.config/corsairsettings/mouse_macros.json` fresh on every press.
  Keystroke injection goes through `ydotool` (writes directly to
  `/dev/uinput`, the same path a real hardware keyboard uses) rather than
  `xdotool` (X11 XTest): on GNOME/Wayland, XTest fake input from a
  non-interactive process like this one gets routed through Mutter's
  RemoteDesktop portal, popping up a "Remote Desktop / Allow Remote
  Interaction / Share" consent dialog on every single press — a fresh,
  never-reused portal session each time, so it never stayed granted. See
  `system_changes.txt` for the full diagnosis.
- **`setup/63-corsair-mousemacros.rules`** grants read access to that same
  interface via `TAG+="uaccess"` (the same systemd-logind seat-ACL
  mechanism already granting the desktop user access to other local
  devices), matched the same way — by vendor/product/interface, not device
  number — scoped to your desktop user, **not** `corsairmanager`. This is a
  new, distinct capability (reading raw button state and executing commands
  from it) that must not be added to the isolated RGB-only account — see
  "Security isolation" above. `ydotool` needs its own grant too — desktop-
  user membership in the `input` group (for `/dev/uinput`) and its
  `ydotoold` background service, both set up by `setup/setup.sh`
  (ships as part of the `ydotool` package itself, not this project).
- **`setup/corsairmousemacros.service`**, installed as a `systemd --user`
  unit by `setup/setup.sh`, runs the daemon as your desktop
  user because it needs your session (`DISPLAY`, for command macros that
  open GUI apps) and uinput access to act as you — a system account like
  `corsairmanager` couldn't do this even if it were the right place for it.

Configured via the **Macros** sub-tab (under Mouse) in `corsair_settings.py`: a dropdown
per button (None / Keystroke / Command). Keystroke mode has a **Record**
button — every key pressed while the recorder is open is captured, with
keys held down together forming one "chord" step and releasing back to
nothing starting the next step, so a single combo (e.g. Ctrl+C) and a
multi-step sequence (e.g. typing "hi") are recorded the same way. Command
mode has an **Edit** button opening a small dialog, rather than a directly-
editable field. Saved to `~/.config/corsairsettings/mouse_macros.json` on
every change, same as RGB colors, plus named profiles via the same
**Profiles** menu the RGB tabs use — Save/Load/Delete a whole button
mapping, persisted separately to `~/.config/corsairsettings/mouse_macro_profiles.json`.

### Software-control handoff recovery

Corsair V2 keyboards need one explicit handoff to switch out of their
onboard lighting effects into host-driven "Direct" mode
(`SetRenderMode(SW)` + `LightingControl`). Upstream sends this exactly
once, in the controller constructor at detection time, and
`RGBController_CorsairV2HW::DeviceUpdateMode()` — called whenever a
client selects a mode — is otherwise empty. The K70 OM's firmware doesn't
always reliably latch that one-shot handoff at cold boot, and this build
has no working USB hotplug to trigger a fresh detection if it drifts back
toward its onboard effect while idle — previously the only recovery was a
full service restart (see "Boot-time restart cycle" above).

Fork commit `cce49c8f` re-issues the handoff directly from
`DeviceUpdateMode()` whenever a client (re)selects Direct mode, so a
keyboard that's drifted recovers on the next connect or profile apply
without needing a restart. Generic to the whole Corsair V2 hardware family
(not K70-specific in code) and guarded to Direct mode only — hardware
"Static" mode remains the upstream no-op described below.

### Headless server plugin-list crash fix

Unrelated to K70 OM support: any `--server`-only (headless, no Qt GUI)
OpenRGB build crashes on almost every SDK client connection.
`NetworkServer::SendReply_PluginList()` unconditionally dereferences
`plugin_manager`, which is only ever set by the Qt GUI startup path and
stays `nullptr` in a headless server; `openrgb-python` (used by
`corsair_settings.py`) requests the plugin list as part of its connection
handshake, so this server segfaulted on essentially every connection. Fixed
in fork commit `2cf88140` by guarding the plugin count lookup, matching the
existing null-check on the neighboring `PLUGIN_SPECIFIC` handler. See
`system_changes.txt` (2026-08-27 entry) for the full root-cause writeup.

**Known upstream limitation (not fixed here):** OpenRGB's hardware "Static"
mode for this entire Corsair V2 keyboard family is a no-op — selecting it
never pushes colors to the device. Only "Direct" mode (per-LED colors,
which is what `corsair_settings.py` and OpenRGB's built-in animated
effects both use, and what the handoff-recovery patch above targets)
works. This predates the OM patch and affects every keyboard on this
protocol, not just this one.

## `corsair_settings.py`

A dark-themed Tkinter control panel with a top-level tab per device —
**Keyboard** and **Mouse** — each itself split into sub-tabs, rather than one
flat panel per device:

- **Keyboard → RGB**: the only sub-tab today, styled to roughly match the
  keyboard's real physical key layout and proportions (correct widths for
  Space, Enter, Shift, Backspace, Tab, Caps Lock, etc.).
- **Mouse → RGB**: lists its zones.
- **Mouse → Macros**: see "Numberpad macro daemon" above.

Both RGB sub-tabs — Keyboard's and Mouse's — are built by the exact same
code (`App._build_rgb_controls()`), just pointed at a different device: one
color swatch, Pick Color, Fill All, and Turn Off per device, plus that
device's own live Mode indicator. This isn't only a UI-layout choice: it
mirrors how the app's two device connections and the mouse's separate
Macros sub-tab already work independently of each other under the hood —
RGB goes through this app's own connection to the OpenRGB SDK server, while
Macros are read entirely independently by `mouse_macros_daemon.py`'s own
process over its own hidraw interface. The app:

- Connects to the SDK server and renders one button per LED/zone, for
  whichever of the keyboard and mouse are currently detected.
- Lets you pick a color and paint individual keys/zones, fill the whole
  device, or turn it off — independently per device, each with its own
  currently-selected paint color (not shared between keyboard and mouse).
- Saves/loads/deletes named **profiles** (per-device color layouts) via
  the **Profiles** menu, which tracks whichever tab is currently active.
- Lets you assign a keystroke sequence or shell command to each of the
  mouse's 12 numberpad buttons, with a click-to-record flow for keystrokes.
- Persists whatever's currently lit, any saved profiles, and the macro
  configuration to `~/.config/corsairsettings/` so they survive a restart.
- Never talks to hardware directly — only to the SDK server over TCP (the
  macro daemon that reads raw button state is a separate process — see
  above).

### Config files

| File | Purpose |
|---|---|
| `~/.config/corsairsettings/keyboard_colors.json` | The live/current per-key layout, auto-saved on every change. |
| `~/.config/corsairsettings/profiles.json` | Named, user-saved keyboard layouts, managed via the Profiles menu. |
| `~/.config/corsairsettings/mouse_colors.json` | The live/current per-zone mouse layout, auto-saved on every change. |
| `~/.config/corsairsettings/mouse_profiles.json` | Named, user-saved mouse layouts, managed via the Profiles menu. |
| `~/.config/corsairsettings/mouse_macros.json` | The numberpad's live/current button -> action mapping, auto-saved on every change and read by `mouse_macros_daemon.py`. |
| `~/.config/corsairsettings/mouse_macro_profiles.json` | Named, user-saved button -> action mappings, managed via the Profiles menu. |

Keyboard and mouse state is kept in separate files/dicts rather than a
shared namespace, since both devices happen to use some of the same LED
names (e.g. `"Logo"` exists on both) and a flat shared dict would collide.

## Repository layout

```
corsair_settings.py                    Tkinter control panel (this is the app you run)
mouse_macros_daemon.py                 Reads raw numberpad button state, fires configured macros
corsair_reassert.py                    Shared reassert_handoff() helper -- imported by
                                        setup/corsair-boot-restart-cycle.sh, not run as a service itself
setup/
  setup.sh                             Single idempotent installer: RGB service/user/udev/boot-cycle timer,
                                        macro daemon/udev/ydotool, and the GNOME application launcher
  openrgb-corsairmanager               Built binary (gitignored; produced by Installation step 5)
  openrgb-corsairmanager.service       systemd unit (hardened, isolated account)
  openrgb-corsairmanager-boot-cycle.service/.timer
                                        Restarts openrgb-corsairmanager 3x + one color re-push, 5s after boot
                                        (see "Boot-time restart cycle" above) -- runs corsair-boot-restart-cycle.sh
  corsair-boot-restart-cycle.sh        The actual 3x-restart-then-push script (root context)
  62-corsair-corsairmanager.rules      udev rules (interface-1-only access grant)
  openrgb-source/                      Patched OpenRGB fork source (gitignored; cloned by Installation step 3
                                        from github.com/AlexanderERoss/OpenRGB -- see "The patched OpenRGB
                                        build" above for which commits are this project's patches)
  corsairmousemacros.service           systemd --user unit template (desktop-user-scoped, not corsairmanager)
  63-corsair-mousemacros.rules         udev rule (uaccess grant, by vendor/product/interface match, to
                                        whichever hidraw node is currently the mouse's numberpad interface)
  corsair-settings.desktop             GNOME launcher entry template
  corsair-settings.svg / .png          Launcher icon -- .svg is the editable source, .png is what's actually
                                        installed (see setup.sh's comment on this system's broken SVG loader)
system_changes.txt                     Log of every change made to the host system
```

## Known Security Risks

### Pre-existing off-by-one in upstream packet-size negotiation

In `CorsairPeripheralV2Controller`'s constructor
(`Controllers/CorsairPeripheralV2Controller/CorsairPeripheralV2Controller.cpp`),
`pkt_sze` is derived from a capability-probe read:

```cpp
uint16_t result = hid_read_timeout(dev, buffer, CORSAIR_V2_PACKET_SIZE, CORSAIR_V2_TIMEOUT);
result++;
pkt_sze = std::max(result, (uint16_t)CORSAIR_V2_WRITE_SIZE);
```

If a device responds with exactly 1024 bytes to this probe, `result++` pushes
`pkt_sze` to 1025 — one byte larger than the `buffer[CORSAIR_V2_PACKET_SIZE]`
(1024-byte) stack arrays used later in `SetLEDs()` and `ClearPacketBuffer()`,
allowing a 1-byte stack overflow.

Pre-existing upstream code, not introduced by the K70 OM patch — the OM
patch sidesteps it by forcing `pkt_sze = CORSAIR_V2_PACKET_SIZE`
unconditionally for PID `0x1BC6`. It would only affect a device claiming a
*different* PID in the same "Corsair V2 Peripheral" family (e.g. `0x1BC4`),
still compiled into this build.

**Risk is low**: udev grants access by VID/PID match, not cryptographic
identity, so a spoofed device is required — the same trust model as every
udev rule on Linux. The overflow is 1 byte, the binary ships with a stack
canary, full RELRO, and PIE (crash, not RCE, in the realistic case), and even
a worst-case crash lands in the sandboxed `corsairmanager` account (no sudo,
no capabilities, no I2C access, writes restricted to
`/var/lib/corsairmanager`, loopback-only network — see "Security isolation"
above). Not fixed here; flagged for anyone extending this protocol family.
