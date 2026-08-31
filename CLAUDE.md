# Claude Markdown File for Corsair Settings
*This repo contains  a package to control my Corsair hardware, 
namely RGB for the keyboard and mouse, as well as macro shortcuts 
for the mouse numberpad*

## Ground Rules
- Only I run anything to do with Git - I want to check changes first - always check we're in a branch preceded with "claude" before adjusting locals though
- Only I run bash commands that change anything outside of this project directory or the tmp file you use for sandboxing
- Give me choice over major design decisions
- This repo is to be made to compile everything from source, include all patches of outside repos in this file
- Record all system changes that I have run with explanation in the file system_changes.txt with an explanation of why it was done
- When instructed (think like "Save sesison notes to memory.md", save all relevant information wanted to a file called MEMORY.md that is pertinent to what is needed if there is a new session.

## Interaction guide
- Whenever requesting I run terminal commands, copy them to clipboard

## Outstanding items
- [x] Reboot keyboard RGB not working — fixed and confirmed multiple times
  2026-08-31, final architecture: `openrgb-corsairmanager-boot-cycle.timer`
  fires 5s after boot and runs `setup/corsair-boot-restart-cycle.sh`,
  which restarts `openrgb-corsairmanager` 3 times (spaced by Settings >
  Service Refresh Rate on Initialization in corsair_settings.py, since one
  restart alone wasn't reliably enough) then does one color re-push via
  `corsair_reassert.py`. Several earlier approaches were tried and
  discarded along the way (a udev-triggered delayed restart that turned
  out to silently never fire at cold boot; a continuous 5s reassert loop
  that wedged the server) — see MEMORY.md's "Keyboard RGB reliability"
  section and system_changes.txt's 2026-08-31 entries for the full history
  before repeating any of them.
- [x] Macros not working on startup, need to run daemon python file —
  confirmed working automatically, `corsairmousemacros.service` running
  with no manual launch needed.
- [x] (found 2026-08-31, not originally listed) Suspend/resume silently
  drops the RGB handoff too — keyboard/mouse revert to onboard rainbow,
  mouse numberpad reverts to typing numbers. An automatic watchdog was
  built for this (background thread in corsairmousemacros.service,
  monotonic/wall-clock gap detection) but its automated detection was
  never actually confirmed to catch a real suspend/resume end to end
  (only unit-tested with simulated timestamps) — the user suspected it
  never really worked, and removed it 2026-08-31 along with the rest of
  that mechanism in favor of keeping only the boot-time fix. **Deliberate
  accepted trade-off, not a bug**: this now needs a manual fix again
  (relaunch corsair_settings.py) after a suspend/resume. Don't rebuild
  this without being asked.
