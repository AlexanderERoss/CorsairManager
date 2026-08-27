# Corsair Settings

Linux RGB control for the **Corsair K70 RGB PRO Optical-Mechanical** keyboard
(USB `1B1C:1BC6`) — a device with no official Linux support and no existing
open-source OpenRGB implementation. This project adds that support and
provides a small desktop app to drive it.

## Installation

From-source install — this repo ships no vendored OpenRGB source tree and no
prebuilt binary; it clones upstream OpenRGB fresh at the pinned commit and
applies this project's two local patches on top.

```bash
# 1. System prerequisites (build toolchain + runtime)
sudo apt update
sudo apt install -y build-essential qt6-base-dev qt6-base-dev-tools qt6-svg-dev \
    qt6-tools-dev libusb-1.0-0-dev libhidapi-dev pkg-config qmake6 libmbedtls-dev \
    python3-tk git

# 2. Clone this project
git clone <your-repo-url> CorsairSettings
cd CorsairSettings

# 3. Clone upstream OpenRGB at the exact pinned commit (see setup/openrgb-source/PROVENANCE.md)
git clone https://gitlab.com/CalcProgrammer1/OpenRGB.git setup/openrgb-source
cd setup/openrgb-source
git checkout 49e16871414b2fbe2d169f90c74b01d59ef4165f

# 4. Apply this project's two local patches, in order
git apply ../openrgb_k70_om_patch.diff
git apply ../openrgb_headless_pluginlist_crash_fix.diff

# 5. Build
qmake6 OpenRGB.pro
make -j"$(nproc)"

# 6. Put the built binary where the installer script expects to find it
cp openrgb ../openrgb-corsairmanager
cd ../..

# 7. Install the service, udev rule, and isolated system account
setup/setup_corsairmanager.sh

# 8. Replug the keyboard so the new udev rule actually applies to it
#    (skip if it wasn't plugged in yet)

# 9. Python side
python3 -m venv .venv
.venv/bin/pip install openrgb-python

# 10. Run it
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
3. Runs the patched OpenRGB build as a hardened background service under an
   isolated system account, for a specific security reason (also below).
4. Ships a small Tkinter app, `corsair_settings.py`, as the actual day-to-day
   control panel.

## Architecture

```
corsair_settings.py  →  TCP 127.0.0.1:6742  →  openrgb-corsairmanager.service
   (your user account)      (SDK protocol)         (runs as `corsairmanager`)
                                                            │
                                                     /dev/hidraw (interface 1 only)
                                                            │
                                                   Corsair K70 RGB PRO OM
```

### Security isolation: why a dedicated service account

The keyboard exposes multiple USB HID interfaces: interface 0 reports actual
keystrokes (a keylogger's dream if any untrusted process can read it),
interface 1 is the RGB lighting control channel this project needs, and
interface 2 is unused here. Rather than let the desktop user's own processes
open the keyboard's HID devices directly, the OpenRGB server runs as a
separate, unprivileged system account (`corsairmanager`) that:

- Has no login shell and no home directory.
- Is granted udev access to **only** interface 1 (`62-corsair-corsairmanager.rules`),
  never interface 0.
- Runs under systemd hardening (`NoNewPrivileges`, `ProtectSystem=strict`,
  `ProtectHome`, restricted `ReadWritePaths`).
- Listens only on `127.0.0.1:6742`, never on the network.

Your regular user account (and `corsair_settings.py`, which runs as you)
never touches `/dev/hidraw*` — it only ever speaks the OpenRGB SDK protocol
over that loopback TCP socket.

### The patched OpenRGB build

Built from a full copy of upstream OpenRGB at a pinned commit (cloned into
`setup/openrgb-source/` per the Installation steps above; see
`setup/openrgb-source/PROVENANCE.md` once cloned) with two local patches on
top: `setup/openrgb_k70_om_patch.diff` (K70 OM device support) and
`setup/openrgb_headless_pluginlist_crash_fix.diff` (unrelated crash fix, see
below).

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
(both are gitignored) — the two patch files above are the source of truth,
and the Installation steps rebuild the binary fresh from them.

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
mode for this entire Corsair V2 keyboard family is a no-op —
`RGBController_CorsairV2HW::DeviceUpdateMode()` never actually pushes colors
to the device. Only "Direct" mode (per-LED colors, which is what
`corsair_settings.py` and OpenRGB's built-in animated effects both use)
works. This predates the OM patch and affects every keyboard on this
protocol, not just this one.

## `corsair_settings.py`

A dark-themed Tkinter control panel, styled to roughly match the keyboard's
real physical key layout and proportions (correct widths for Space, Enter,
Shift, Backspace, Tab, Caps Lock, etc.), that:

- Connects to the SDK server and renders one button per LED.
- Lets you pick a color and paint individual keys, fill the whole board, or
  turn it off.
- Saves/loads/deletes named **profiles** (full-keyboard color layouts) via
  the **Profiles** menu.
- Persists whatever's currently lit and any saved profiles to
  `~/.config/corsairsettings/` so they survive a restart.
- Never talks to hardware directly — only to the SDK server over TCP.

### Config files

| File | Purpose |
|---|---|
| `~/.config/corsairsettings/keyboard_colors.json` | The live/current per-key layout, auto-saved on every change. |
| `~/.config/corsairsettings/profiles.json` | Named, user-saved layouts, managed via the Profiles menu. |

## Repository layout

```
corsair_settings.py                    Tkinter control panel (this is the app you run)
setup/
  setup_corsairmanager.sh              Idempotent installer for the service/user/udev rule
  openrgb-corsairmanager               Built binary (gitignored; produced by Installation step 6)
  openrgb-corsairmanager.service       systemd unit (hardened, isolated account)
  62-corsair-corsairmanager.rules      udev rule (interface-1-only access)
  openrgb_k70_om_patch.diff            K70 OM device-support patch against upstream OpenRGB
  openrgb_headless_pluginlist_crash_fix.diff  Headless SDK-server crash fix (unrelated to K70 OM)
  openrgb-source/                      Upstream OpenRGB source (gitignored; cloned by Installation step 3)
    PROVENANCE.md                      Exact upstream commit + patch history (present once cloned)
system_changes.txt                     Log of every change made to the host system
```

## Not (yet) supported

The Corsair Scimitar RGB Elite mouse (`1B1C:1BE3`) has no open-source OpenRGB
protocol implementation for this exact revision — `corsair_settings.py`
shows this explicitly rather than pretending to control it. Reverse-engineering
its USB protocol (e.g. from iCUE on Windows) is deferred future work.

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
