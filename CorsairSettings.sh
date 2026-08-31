#!/usr/bin/env bash
# Launcher for corsair_settings.py, meant to be pointed at by a desktop
# application launcher (.desktop Exec=) or symlinked onto $PATH.
#
# Resolves its own real location via readlink -f before doing anything, so
# it works when invoked through a symlink from anywhere (e.g.
# /usr/local/bin/CorsairSettings or ~/.local/bin/CorsairSettings) and
# regardless of the working directory the launcher happens to start it in.
# Without that, $BASH_SOURCE would be the symlink's own path and neither
# the venv nor the app would be found.
#
# Uses the project's venv python explicitly rather than whatever `python3`
# is first on PATH, since corsair_settings.py needs openrgb-python, which
# is installed only in that venv.
set -e

DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
VENV_PYTHON="$DIR/.venv/bin/python3"
APP="$DIR/corsair_settings.py"

if [[ ! -x "$VENV_PYTHON" ]]; then
    echo "CorsairSettings: venv python not found at $VENV_PYTHON" >&2
    echo "Run: python3 -m venv .venv && .venv/bin/pip install openrgb-python" >&2
    exit 1
fi
if [[ ! -f "$APP" ]]; then
    echo "CorsairSettings: corsair_settings.py not found at $APP" >&2
    exit 1
fi

exec "$VENV_PYTHON" "$APP" "$@"
