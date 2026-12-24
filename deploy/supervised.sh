#!/usr/bin/env bash
# Entry point for the toolbox supervisor program (supervisor.d/jira-board.conf -> current/deploy/supervised.sh).
# Runs server.py from the release this script lives in. Settings come from the program's environment=:
#   CJBOARD_DATA_DIR (default ~/.local/share/toolbox/jira-board/data), CJBOARD_HOST (0.0.0.0),
#   CJBOARD_PORT (8790), CJBOARD_AUTO_REFRESH (3600 s),
#   CJBOARD_ALLOW_HOSTS (space/comma separated Host names accepted; default: this host's IPv4 addresses,
#   its short hostname and localhost).
# deploy/start.sh + cj-board.service are the legacy (pre-toolbox) systemd path and are left as they are.
set -euo pipefail
: "${HOME:=$(getent passwd "$(id -un)" | cut -d: -f6)}"
export HOME
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin${PATH:+:$PATH}"
if [ -f "$HOME/.config/cj-secrets.env" ]; then set -a; . "$HOME/.config/cj-secrets.env"; set +a; fi
# cubrid-jira reads these names (needed for the status moves, `cjboard auto jira on`)
export CUBRID_JIRA_USER="${CUBRID_JIRA_USER:-${JIRA_USER:-}}" CUBRID_JIRA_PASSWORD="${CUBRID_JIRA_PASSWORD:-${JIRA_PASSWORD:-}}"
REL="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
DATA_DIR="${CJBOARD_DATA_DIR:-${TOOLBOX_SHARE:-$HOME/.local/share/toolbox}/jira-board/data}"
mkdir -p "$DATA_DIR"
hosts="${CJBOARD_ALLOW_HOSTS:-}"
hosts="${hosts//,/ }"
if [ -z "${hosts// /}" ]; then  # default: every IPv4 address of this host + short hostname + localhost
  ips="$(hostname -I 2>/dev/null || ip -o -4 addr show 2>/dev/null | awk '{print $4}' | cut -d/ -f1 || true)"
  for ip in $ips; do case "$ip" in *:*) ;; *) hosts="$hosts $ip" ;; esac; done
  short="$(hostname -s 2>/dev/null || uname -n | cut -d. -f1)"
  hosts="$hosts $short localhost"
fi
allow=()
for h in $hosts; do allow+=(--allow-host "$h"); done
exec python3 -u "$REL/server.py" \
  --host "${CJBOARD_HOST:-0.0.0.0}" --port "${CJBOARD_PORT:-8790}" \
  "${allow[@]}" \
  --data-dir "$DATA_DIR" --auto-refresh "${CJBOARD_AUTO_REFRESH:-3600}"
