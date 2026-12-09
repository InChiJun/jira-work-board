# CJ Work Board

Local dashboard: JIRA kanban (assignee `chijun`) + open GitHub PR calendar.
Python 3 stdlib only; static UI in `static/`.

## Run
    ./run.sh [--host 127.0.0.1] [--port 8790]
Open http://127.0.0.1:8790/. Requires `cubrid-jira` and an authenticated `gh` on PATH.

## Read-only
JIRA is only queried (`cubrid-jira jql`), GitHub only via `gh api graphql` search queries.
No transition/comment/update/review calls exist. The only thing written is local:
`data/state.json` (per-issue server/progress/memo, atomic writes, never pruned) and
`data/cache/{jira,prs}.json` (last fetch, so the page loads if a source is down).

## PR source caveat
The team PR dashboard at `http://192.168.4.2:8770` is unreachable from this host, so PRs come
from GitHub (`source: "gh"`). `/api/prs` only builds `pr_dashboard_url` for it; nothing parses that page.

## API
`GET /api/board`, `PUT /api/issues/<KEY>/meta`, `GET /api/prs?month=YYYY-MM`, `POST /api/refresh`
(see SPEC.md).

## Autostart on boot (systemd)
`deploy/cj-board.service` runs `deploy/start.sh` (loads `~/.config/cj-secrets.env`, binds 0.0.0.0:8790,
allows Host `192.168.4.164`). Install once with root:
```
tmux kill-session -t cjboard 2>/dev/null
sudo install -m 644 deploy/cj-board.service /etc/systemd/system/cj-board.service
sudo systemctl daemon-reload && sudo systemctl enable --now cj-board
```
Manage: `systemctl status cj-board`, `sudo systemctl restart cj-board` (after editing server.py), `journalctl -u cj-board -f`.
Static files (static/*) are served live — a browser reload is enough, no restart.
