# CJ Work Board

Local dashboard: JIRA kanban (assignee `chijun`) + open GitHub PR calendar.
Python 3 stdlib only; static UI in `static/`.

## Run
    ./run.sh [--host 127.0.0.1] [--port 8790] [--data-dir DIR] [--auto-refresh SECONDS]
Open http://127.0.0.1:8790/. Requires `cubrid-jira` and an authenticated `gh` on PATH.
`--data-dir` (env `CJBOARD_DATA_DIR`, default `./data`); `--auto-refresh` (env `CJBOARD_AUTO_REFRESH`, default 0 = off)
re-fetches board, PRs and done every N seconds (stale caches are refreshed at start). Concurrent refreshes of the
same source (button, CLI, auto) share one fetch.

## Toolbox install (supervisor daemon + CLI + agent skill)
```
make install        # build releases/<sha> from committed HEAD, link ~/.local/bin/cjboard and ~/.claude/skills/jira-board,
                    # write ~/.config/toolbox/supervisor.d/jira-board.conf, migrate ./data on first install
make up | down | restart | ps | logs [N=200 FOLLOW=0] | status | info | uninstall [PURGE=1]
```
Or from the toolbox root: `make -C ~/workspace/skill up P=jira-board`. The daemon runs `deploy/supervised.sh`
(0.0.0.0:`CJBOARD_PORT`=8790, auto-refresh 3600 s); override at install time, e.g. `make install CJBOARD_PORT=8799`
(also `CJBOARD_HOST`, `CJBOARD_AUTO_REFRESH`, `CJBOARD_ALLOW_HOSTS`; default allow-hosts = this host's IPv4s + short
hostname + localhost). The values are saved to `~/.config/toolbox/jira-board.env` and reused by later installs/updates.
`install`/`up`/`restart` refuse if the port is held by another process (e.g. the legacy cj-board).
- data: `~/.local/share/toolbox/jira-board/data/` (`state.json`, `cache/`, `backups/state-YYYYMMDD.json`, newest 14 kept).
  First `make install` copies `./data` there if the target has no `state.json` (never overwrites; `make migrate-data`
  does only this step). **Cutover:** stop `cj-board` (systemd) before the first install, or the copy goes stale.
- log: `~/.local/state/toolbox/logs/jira-board.log` (refresh results, writes, errors; successful GETs are not logged).
- all paths honor `TOOLBOX_SHARE TOOLBOX_STATE TOOLBOX_CONFIG BIN_DIR SKILLS_DIR`.

## CLI (`bin/cjboard`, for agents and humans)
```
cjboard status                       # health, version, per-source freshness/errors
cjboard refresh [all|board|prs|done]
cjboard board [--column C] [--version V] | issue KEY | done [--year Y] | prs [--urls]   (+ --json)
cjboard set KEY [--server S] [--progress analysis_impl|pr_review|ci_test|none] [--memo T | --memo-file P | --append-memo T]
```
Read commands refresh the source first unless it is younger than `--max-age` (120 s) or `--no-refresh` is given.
Server URL: `--url` / `CJBOARD_URL` (default `http://127.0.0.1:8790`). Agent skill: `skills/jira-board/SKILL.md`
(`npx skills add InChiJun/jira-work-board`).

## Read-only
JIRA is only queried (`cubrid-jira jql`), except for the two status moves of `cjboard auto jira on` (SPEC.md, Autopilot), GitHub only via `gh api graphql` search queries.
No transition/comment/update/review calls exist. The only thing written is local:
`data/state.json` (per-issue server/progress/memo, never pruned; atomic tmp+fsync+rename writes under an
`flock` on `data/.state.lock`, so several processes may share a data dir; daily backup in `data/backups/`) and
`data/cache/{jira,prs,done}.json` (last fetch, so the page loads if a source is down).

## PR source caveat
The team PR dashboard at `http://192.168.4.2:8770` is unreachable from this host, so PRs come
from GitHub (`source: "gh"`). `/api/prs` only builds `pr_dashboard_url` for it; nothing parses that page.

## API
`GET /api/board`, `GET /api/done`, `PUT /api/issues/<KEY>/meta`, `GET /api/prs?month=YYYY-MM`, `POST /api/refresh`
(see SPEC.md), `GET /api/health` (version, started_at, auto_refresh, data_dir, per-source fetched_at/error).
The meta PUT also accepts `{"append_memo": "text"}` (appended as a new line, atomically on the server).

## Autostart on boot (legacy systemd unit, until toolbox cutover)
`deploy/cj-board.service` runs `deploy/start.sh` (loads `~/.config/cj-secrets.env`, binds 0.0.0.0:8790,
allows Host `192.168.4.164`). Install once with root:
```
tmux kill-session -t cjboard 2>/dev/null
sudo install -m 644 deploy/cj-board.service /etc/systemd/system/cj-board.service
sudo systemctl daemon-reload && sudo systemctl enable --now cj-board
```
Manage: `systemctl status cj-board`, `sudo systemctl restart cj-board` (after editing server.py), `journalctl -u cj-board -f`.
Static files (static/*) are served live — a browser reload is enough, no restart.
