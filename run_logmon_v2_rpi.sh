#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
PROJECT_ROOT="${LOGMON_PROJECTS_DIR:-$HOME/LogMonProjects}"
PYTHON="${SCRIPT_DIR}/.venv/bin/python"

if [ ! -x "$PYTHON" ]; then
    echo "LogMon environment is not installed. Run:" >&2
    echo "  python3 -m venv '$SCRIPT_DIR/.venv'" >&2
    echo "  '$SCRIPT_DIR/.venv/bin/python' -m pip install -r '$SCRIPT_DIR/requirements-rpi5.txt'" >&2
    exit 1
fi

exec "$PYTHON" -m logmon gui --out "$PROJECT_ROOT" "$@"
