#!/usr/bin/env bash
# Boot entry point for the board (used by cj-board.service). Loads JIRA credentials the same way
# the interactive shell does, then runs the server in the foreground so systemd can supervise it.
set -euo pipefail
export HOME=/home/chijun
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
if [ -f "$HOME/.config/cj-secrets.env" ]; then set -a; . "$HOME/.config/cj-secrets.env"; set +a; fi
exec python3 /home/chijun/workspace/skill/jira-board/server.py \
  --host 0.0.0.0 --port 8790 --allow-host 192.168.4.164 --allow-host localhost
