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
prebuilt binary; it clones upstream OpenRGB fresh at the pinned commit and
applies this project's four local patches on top.

```bash
# 1. System prerequisites (build toolchain + runtime)
sudo apt update
sudo apt install -y build-essential qt6-base-dev qt6-base-dev-tools qt6-svg-dev \
    qt6-tools-dev libusb-1.0-0-dev libhidapi-dev pkg-config qmake6 libmbedtls-dev \
    python3-tk git xdotool

# 2. Clone this project
git clone <your-repo-url> CorsairSettings
cd CorsairSettings

# 3. Clone upstream OpenRGB at the exact pinned commit (see setup/openrgb-source/PROVENANCE.md)
git clone https://gitlab.com/CalcProgrammer1/OpenRGB.git setup/openrgb-source
cd setup/openrgb-source
git checkout 49e16871414b2fbe2d169f90c74b01d59ef4165f

# 4. Apply this project's four local patches, in order
git apply ../openrgb_k70_om_patch.diff
git apply ../openrgb_headless_pluginlist_crash_fix.diff
git apply ../openrgb_scimitar_elite_patch.diff
git apply ../openrgb_corsair_v2_direct_mode_selfheal.diff

# 5. Build
qmake6 OpenRGB.pro
make -j"$(nproc)"

# 6. Put the built binary where the installer script expects to find it
cp openrgb ../openrgb-corsairmanager
cd ../..

# 7. Install the service, udev rule, and isolated system account
setup/setup_corsairmanager.sh

# 8. Replug the keyboard and/or mouse so the new udev rules actually apply
#    (skip whichever wasn't plugged in yet)

# 9. Python side
python3 -m venv .venv
.venv/bin/pip install openrgb-python

# 10. Install the numberpad macro daemon (udev rule + systemd --user service)
#     -- optional, only needed if you want the macro buttons remapped
setup/setup_mousemacros.sh

# 11. Run it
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

### Auto-restart on device appearance

OpenRGB sends the keyboard/mouse their one-time "switch to software control"
handoff **only at device-detection time**, i.e. when `openrgb-corsairmanager`
starts — and this build has no working USB hotplug. In practice the K70 OM
firmware does not reliably latch that handoff when the service starts at cold
boot (the mouse tolerates the same timing; the keyboard does not — its control
endpoint is slower, it uses the more fragile multi-packet write path, and it
actively reverts to its onboard effect). A replug is worse still: the server
keeps a dead handle to the old `/dev/hidrawN`.

So `62-corsair-corsairmanager.rules` also carries two `ACTION=="add"` rules —
one per device, matched on interface 1 — that run
`systemctl --no-block restart openrgb-corsairmanager.service` whenever that
interface appears. This forces a fresh detection (and handoff) on every boot
**and** every replug, with no manual `systemctl restart` and no unplugging. The
mouse doesn't need it but is handled identically, for uniformity. The rules
call `systemctl` by absolute path, don't block udev, and use `restart` (not
`try-restart`) so the cold-boot "service not up yet" case is covered too.

### The patched OpenRGB build

Built from a full copy of upstream OpenRGB at a pinned commit (cloned into
`setup/openrgb-source/` per the Installation steps above; see
`setup/openrgb-source/PROVENANCE.md` once cloned) with four local patches on
top: `setup/openrgb_k70_om_patch.diff` (K70 OM device support),
`setup/openrgb_headless_pluginlist_crash_fix.diff` (unrelated crash fix, see
below), `setup/openrgb_scimitar_elite_patch.diff` (Scimitar RGB Elite mouse
support, see below), and `setup/openrgb_corsair_v2_direct_mode_selfheal.diff`
(software-control handoff recovery, see below).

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
`setup_corsairmanager.sh` installs). Neither that binary nor the
`setup/openrgb-source/` tree it's built from is committed to this repo
(both are gitignored) — the patch files above are the source of truth, and
the Installation steps rebuild the binary fresh from them.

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
  `xdotool key`, or a shell command via `bash -c` — reading
  `~/.config/corsairsettings/mouse_macros.json` fresh on every press.
- **`setup/63-corsair-mousemacros.rules`** grants read access to that same
  interface via `TAG+="uaccess"` (the same systemd-logind seat-ACL
  mechanism already granting the desktop user access to other local
  devices), matched the same way — by vendor/product/interface, not device
  number — scoped to your desktop user, **not** `corsairmanager`. This is a
  new, distinct capability (reading raw button state and executing commands
  from it) that must not be added to the isolated RGB-only account — see
  "Security isolation" above.
- **`setup/corsairmousemacros.service`**, installed as a `systemd --user`
  unit by `setup/setup_mousemacros.sh`, runs the daemon as your desktop
  user because it needs your session (`DISPLAY`) to inject keystrokes and
  run commands as you — a system account like `corsairmanager` couldn't do
  this even if it were the right place for it.

Configured via the **Macros** sub-tab (under Mouse) in `corsair_settings.py`: a dropdown
per button (None / Keystroke / Command). Keystroke mode has a **Record**
button — every key pressed while the recorder is open is captured, with
keys held down together forming one "chord" step and releasing back to
nothing starting the next step, so a single combo (e.g. Ctrl+C) and a
multi-step sequence (e.g. typing "hi") are recorded the same way. Command
mode is a plain text field. Saved to `~/.config/corsairsettings/mouse_macros.json`
on every change, same as RGB colors — this is a single current
configuration, not a named multi-profile system like the RGB Profiles menu.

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
full service restart (see "Auto-restart on device appearance" above).

`setup/openrgb_corsair_v2_direct_mode_selfheal.diff` re-issues the handoff
directly from `DeviceUpdateMode()` whenever a client (re)selects Direct
mode, so a keyboard that's drifted recovers on the next connect or profile
apply without needing a restart. Generic to the whole Corsair V2 hardware
family (not K70-specific in code) and guarded to Direct mode only —
hardware "Static" mode remains the upstream no-op described below.

### Headless server plugin-list crash fix

Unrelated to K70 OM support: any `--server`-only (headless, no Qt GUI)
OpenRGB build crashes on almost every SDK client connection.
`NetworkServer::SendReply_PluginList()` unconditionally dereferences
`plugin_manager`, which is only ever set by the Qt GUI startup path and
stays `nullptr` in a headless server; `openrgb-python` (used by
`corsair_settings.py`) requests the plugin list as part of its connection
handshake, so this server segfaulted on essentially every connection. Fixed
in `setup/openrgb_headless_pluginlist_crash_fix.diff` by guarding the
plugin count lookup, matching the existing null-check on the neighboring
`PLUGIN_SPECIFIC` handler. See `system_changes.txt` (2026-08-27 entry) for
the full root-cause writeup.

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
| `~/.config/corsairsettings/mouse_macros.json` | The numberpad's button -> action mapping, auto-saved on every change and read by `mouse_macros_daemon.py`. |

Keyboard and mouse state is kept in separate files/dicts rather than a
shared namespace, since both devices happen to use some of the same LED
names (e.g. `"Logo"` exists on both) and a flat shared dict would collide.

## Repository layout

```
corsair_settings.py                    Tkinter control panel (this is the app you run)
mouse_macros_daemon.py                 Reads raw numberpad button state, fires configured macros
setup/
  setup_corsairmanager.sh              Idempotent installer for the RGB service/user/udev rule
  openrgb-corsairmanager               Built binary (gitignored; produced by Installation step 6)
  openrgb-corsairmanager.service       systemd unit (hardened, isolated account)
  62-corsair-corsairmanager.rules      udev rules (interface-1-only access + auto-restart service on device plug-in)
  openrgb_k70_om_patch.diff            K70 OM device-support patch against upstream OpenRGB
  openrgb_headless_pluginlist_crash_fix.diff  Headless SDK-server crash fix (unrelated to K70 OM)
  openrgb_scimitar_elite_patch.diff    Scimitar RGB Elite mouse device-support patch
  openrgb_corsair_v2_direct_mode_selfheal.diff  Software-control handoff recovery patch (see above)
  openrgb-source/                      Upstream OpenRGB source (gitignored; cloned by Installation step 3)
    PROVENANCE.md                      Exact upstream commit + patch history (present once cloned)
  setup_mousemacros.sh                 Idempotent installer for the macro daemon service/udev rule
  corsairmousemacros.service           systemd --user unit template (desktop-user-scoped, not corsairmanager)
  63-corsair-mousemacros.rules         udev rule (uaccess grant, by vendor/product/interface match, to
                                        whichever hidraw node is currently the mouse's numberpad interface)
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
