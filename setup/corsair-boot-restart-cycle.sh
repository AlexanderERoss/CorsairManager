#!/bin/bash
# Runs once, early at boot, as root (systemd service, no user session --
# there's no $HOME to inherit). Cycles openrgb-corsairmanager
# restart+re-push a fixed 3 times, spaced by the user's configured
# Service Refresh Rate on Initialization
# (~/.config/corsairsettings/settings.json's service_refresh_rate_seconds,
# Settings > Service Refresh Rate on Initialization... in
# corsair_settings.py) apart.
#
# Why 3 restarts instead of one: confirmed 2026-08-31 that a single
# restart (even well-timed, even from a clean boot with no prior
# hammering) isn't reliably enough to get the K70 actually lit. Giving it
# several attempts in the actual startup window gives boot itself a much
# better chance of coming up correctly. This is now the *only* automatic
# RGB recovery mechanism in the project -- the general-purpose ongoing
# safety-net timer and the suspend/resume watchdog were both removed
# 2026-08-31 at the user's request; see MEMORY.md/system_changes.txt.
#
# Only ONE color re-push, after the last restart -- not one per restart.
# Observed 2026-08-31: the keyboard came up showing the correct color on
# both sides of restarts that had no push attached, faster than the
# push's own cadence could explain, suggesting openrgb-corsairmanager
# and/or the K70 itself already retains/reapplies the last-known color
# across a restart on its own. Re-pushing after every single restart was
# just unnecessary repeated work (and the extra flicker that came with
# it) once that's true -- one push at the end is enough to guarantee the
# final state is correct even if that retention theory turns out to be
# wrong for some future boot.
#
# Hardcoded to this project's one desktop user, same as everywhere else in
# this single-machine setup -- not meant to generalize to multiple users.
# __PROJECT_DIR__ is substituted by setup_corsairmanager.sh at install time
# (same convention as corsairmousemacros.service / corsair-settings.desktop)
# rather than hardcoded here directly -- this file previously hardcoded the
# project path outright, which silently broke the boot-time color re-push
# (though not the restarts themselves, since those don't touch this path)
# the first time the project directory was ever moved, since nothing else
# updates a plain hardcoded string. Confirmed 2026-09-08.
SETTINGS_FILE="/home/aer/.config/corsairsettings/settings.json"
VENV_PYTHON="__PROJECT_DIR__/.venv/bin/python3"
PROJECT_DIR="__PROJECT_DIR__"
DEFAULT_RATE=8

RATE=$(/usr/bin/python3 -c "
import json
try:
    with open('$SETTINGS_FILE') as f:
        data = json.load(f)
    rate = int(data.get('service_refresh_rate_seconds', $DEFAULT_RATE))
    print(rate if rate >= 0 else $DEFAULT_RATE)
except Exception:
    print($DEFAULT_RATE)
" 2>/dev/null)

# Fall back if python3 itself failed or produced something unusable --
# never let a bad/missing settings file silently skip the cycle.
[[ "$RATE" =~ ^[0-9]+$ ]] || RATE=$DEFAULT_RATE

for i in 1 2 3; do
    sleep "$RATE"
    /usr/bin/systemctl restart openrgb-corsairmanager.service
done

sleep 3
"$VENV_PYTHON" "$PROJECT_DIR/corsair_reassert.py"
