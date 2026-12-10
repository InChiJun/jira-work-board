#!/usr/bin/env bash
# Entry point for the toolbox supervisor program (supervisor.d/jira-board.conf -> current/deploy/supervised.sh).
# Runs server.py from the release this script lives in. Settings come from the program's environment=:
#   CJBOARD_DATA_DIR (default ~/.local/share/toolbox/jira-board/data), CJBOARD_HOST (0.0.0.0),
#   CJBOARD_PORT (8790), CJBOARD_AUTO_REFRESH (3600 s).
# deploy/start.sh + cj-board.service are the legacy (pre-toolbox) systemd path and are left as they are.
set -euo pipefail
: "${HOME:=$(getent passwd "$(id -un)" | cut -d: -f6)}"
export HOME
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin${PATH:+:$PATH}"
if [ -f "$HOME/.config/cj-secrets.env" ]; then set -a; . "$HOME/.config/cj-secrets.env"; set +a; fi
REL="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
DATA_DIR="${CJBOARD_DATA_DIR:-${TOOLBOX_SHARE:-$HOME/.local/share/toolbox}/jira-board/data}"
mkdir -p "$DATA_DIR"
exec python3 -u "$REL/server.py" \
  --host "${CJBOARD_HOST:-0.0.0.0}" --port "${CJBOARD_PORT:-8790}" \
  --allow-host 192.168.4.164 --allow-host localhost \
  --data-dir "$DATA_DIR" --auto-refresh "${CJBOARD_AUTO_REFRESH:-3600}"
