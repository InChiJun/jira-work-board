# CJ Work Board — spec (v0 outline)

Personal dashboard for 인치준 (JIRA user `chijun`, GitHub `InChiJun`).
Local web app: Python 3 **stdlib only** server + static vanilla HTML/CSS/JS (no build step, no npm, no CDN).

## Layout
```
jira-board/
  server.py          # http.server based; serves static/ and /api/*
  run.sh             # ./run.sh [--host H] [--port P]  (default 127.0.0.1:8790)
  static/index.html, static/app.js, static/style.css
  data/state.json    # user-entered per-issue fields (created on first save; gitignored-style local data)
  data/cache/        # last fetched jira.json / prs.json (so the page loads even if a source is down)
```

## Data sources
1. **JIRA** (board rapidView=134 "dev2", quick filter 646 `assignee = chijun`) via the installed CLI
   `cubrid-jira` (https://github.com/vimkim/cubrid-jira). It handles credentials itself. Command:
   ```
   cubrid-jira jql '<JQL>' --output json --fields summary,status,priority,issuetype,updated --max 200
   ```
   JQL = `project in (CBRD, "CUBRID Manuals", "CUBRID APIs") AND status in (Open, Confirmed, Analysis, Develop, Handover, "To Do") AND assignee = chijun ORDER BY updatedDate DESC`
   Output: one-line JSON of /rest/api/2/search (`issues[].key`, `issues[].fields.summary`, `.fields.status.{id,name}`, `.fields.priority.name`, `.fields.issuetype.name`, `.fields.updated`).
   Column mapping by **status id** (from board config): OPEN = {1, 100201}; CONFIRMED = {100101}; ANALYSIS = {100301}; DEVELOP = {100302}; HANDOVER = {100303}. Unknown id → OPEN column (and keep the raw status name).
   Issue URL: `https://jira.cubrid.org/browse/<KEY>`.
   The board writes to JIRA only through `sync_jira()` (see Autopilot): two status transitions. Never comment/update.

2. **PRs**. Intended source: team PR calendar `http://192.168.4.2:8770/?month=YYYY-MM&state=open&member=InChiJun&scope=all`.
   That host is currently NOT reachable from this server (connection refused on all ports), and its response format is unknown.
   So: implement source `"gh"` (works now) as the default, via `gh api graphql` (gh is authenticated):
   - "to_review": `is:pr is:open review-requested:InChiJun org:CUBRID`
   - "my_prs": `is:pr is:open author:InChiJun org:CUBRID`
   - "merged": per board and completed-work issue key, `is:pr is:merged org:CUBRID "<KEY>" in:title` (exact key re-checked in the title), so a card keeps its PR link after merge
   Per PR fields: number, title, url, repository nameWithOwner, author login, createdAt, updatedAt, isDraft,
   reviewDecision, reviewRequests (logins/team names), latest commit statusCheckRollup.state (SUCCESS/FAILURE/PENDING/ERROR/null),
   and the CBRD key parsed from the title (`CBRD-\d+`, may be null). One graphql search call per list (first: 100).
   Also keep `config.pr_dashboard_url` in the API so the UI can show an "원본 대시보드 열기" link to the 8770 page for the selected month.
   Do not fake a parser for the 8770 page.

## User-entered fields (per JIRA key, stored in data/state.json)
- `server`: "" | "ssh1" | "ssh2" | "ssh3" | "ssh4"   (free text allowed too, max 32 chars)
- `progress`: "" | "analysis_impl" (분석/구현) | "pr_review" (PR 리뷰) | "ci_test" (CI 테스트중)
- `memo`: string (multi-line, max 4000 chars)
- `updated_at`: ISO timestamp set by server on save
State survives refresh; issues that vanish from JIRA keep their state in the file (don't delete).
Write atomically (tmp file + os.replace).

## HTTP API (JSON, UTF-8)
- `GET /api/board` →
  ```json
  {"fetched_at": "...", "source_ok": true, "error": null,
   "columns": ["OPEN","CONFIRMED","ANALYSIS","DEVELOP","HANDOVER"],
   "issues": [{"key":"CBRD-1","summary":"..","status":"Develop","status_id":"100302","column":"DEVELOP",
               "priority":"Major","type":"Bug","updated":"...","url":"https://jira.cubrid.org/browse/CBRD-1",
               "server":"ssh2","progress":"pr_review","memo":"...","meta_updated_at":"..."}]}
  ```
  Served from cache; fetches if no cache yet. If the fetch fails, return last cache with `source_ok:false, error:"..."`.
- `PUT /api/issues/<KEY>/meta` body `{"server"?,"progress"?,"memo"?,"base_memo"?}` (partial; with `base_memo` = the memo the edit started from, a memo changed meanwhile → 409 `{error, memo}` and nothing is saved) → returns the saved meta. Validate KEY `^[A-Z][A-Z0-9]+-\d+$`, progress enum, lengths; 400 on bad input.
- `GET /api/prs?month=YYYY-MM` →
  ```json
  {"fetched_at":"...","source":"gh","source_ok":true,"error":null,
   "pr_dashboard_url":"http://192.168.4.2:8770/?month=2026-12&state=open&member=InChiJun&scope=all",
   "to_review":[PR...], "my_prs":[PR...], "merged":[PR...]}
  ```
  PR = `{"number","title","url","repo","author","created_at","updated_at","draft","review_decision","review_requests":[...],"ci":"SUCCESS|FAILURE|PENDING|ERROR|null","jira_key"}`.
  Lists are open PRs (not month-filtered server-side); `month` only builds pr_dashboard_url. UI places them on the calendar.
- `POST /api/refresh` body `{"what":"all"|"board"|"prs"}` → re-fetches the source(s), updates cache, returns `{"board":{ok,error,count},"prs":{ok,error,count}}`.
- Static: `/` → static/index.html; `/static/*`. No directory listing, reject path traversal.

Server: ThreadingHTTPServer, default bind 127.0.0.1:8790 (`--host/--port`). Subprocess calls with timeout (60s) and arg lists (no shell=True). Don't log secrets.

## UI
Single page, Korean labels, two tabs (or a top section + bottom section — tabs preferred): **칸반 보드** and **PR 캘린더**.

Kanban: 5 columns OPEN/CONFIRMED/ANALYSIS/DEVELOP/HANDOVER with counts. Card shows:
- key (link to JIRA, new tab) + summary (clamp 2-3 lines, full on hover/title), priority/type small badges
- 서버: select ssh1–ssh4 / 미지정
- 진행상태: 3-step segmented control 분석/구현 → PR 리뷰 → CI 테스트중 (click again to clear), visually a mini stepper
- 메모: textarea; autosave on blur/debounced (~800ms) with a tiny "저장됨" indicator; collapsed preview when long
- PRs linked to the issue (match jira_key from /api/prs) as small chips with CI color — nice-to-have
Filters in header: text search, server filter, progress filter. Column card counts.

PR calendar: month grid (Mon–Sun), prev/next/today navigation, month in URL hash. Each open PR is placed on its `created_at` date (local time KST). Two kinds distinguished by color + legend: "리뷰해야 할 PR" (to_review) and "내가 리뷰 요청한 PR" (my_prs). Chip: repo short name #number, title tooltip, CI dot, draft style. Click → opens PR. Above/beside the grid: two compact lists (each sorted by updated desc) for PRs, so nothing is lost when a PR was created in another month. Link "원본 대시보드 열기" → pr_dashboard_url.

Header: title, last fetched time per source, **업데이트 버튼** (calls POST /api/refresh what=all, spinner, then reloads both views; shows source errors as a non-blocking banner). Keep the update button wired through one JS function `refreshAll()` so future update targets can be added.

Style: clean, dense, readable; light theme with good contrast; responsive enough for a 1440px+ desktop; columns scroll horizontally on narrow screens. No external fonts/CDNs.

## Session automation (2026-12)
Claude Code hooks on chijun1–4 run `cjboard hook` (async; stdin = hook JSON) → `POST /api/hook`
(`X-CJBoard-Token` = `CJBOARD_TOKEN` when the server has one). Events: SessionStart, UserPromptSubmit, Stop,
Notification (decision types only), SessionEnd, PreToolUse(AskUserQuestion) → `Ask`, PostToolUse(Bash) → `Bash` with
action `pr_create` (`gh pr create`), `run_all` (`gh` + `/run ...`) or `note` (`wt note "..."`).
- Session title (`session_title`, else the transcript's `custom-title`, cached per session) → issue key (board/done key
  first). The session's host chijunN → card server sshN.
- state.json per key adds `server_src`/`progress_src` (`manual`|`auto`), `progress_sig`, `reports` (what sessions reported),
  `stage_last`, `auto_log` (`{at, host, text, kind?}`). Automation never writes the memo.
- Server = where the user last prompted a session of the issue; a manual pick lasts until the next prompt.
- Stage (`stages.py`, shown above the memo; `stage`, `stage_label`, `stage_detail` in `GET /api/board`):
  analysis → implement → pr_open → tc_review → tc_push → run_ok → review_ready → pr_review → review_done → merge_ready →
  merged. Computed from my open engine PR, its TC PRs (head `tc/pr-<N>`, opened by a bot; no changed file = nothing pushed),
  reviews, gha-ci statuses on the current head, and session reports. Rules by example: `test_stages.py`.
- The 3-step progress follows the stage; a manual pick holds until the computed stage changes.
- `POST /api/issues/<KEY>/stage {name, agents?, note?, host?}` (= `cjboard stage`): analysis|implement|tc_review (doing),
  tc_ok|tc_none|run_ok|run_bad|force_draft (verified; the last three need run all finished on the current commits).
  Source / testcase edits in a session report implement / tc_review by themselves.
- My open PRs and their TC PRs are re-read every 10 min (`mine`), the rest with `--auto-refresh`.
- `data/sessions.json` (7 days), `data/notifications.json` (last 300). `GET /api/events` → `{version, rev, unread, items, sessions}` (a changed
  `version` makes an open page reload itself once nothing is being typed or read);
  the page polls it every 10 s and reloads when `rev` changes. `POST /api/notifications/read {ids|all}`.
  `POST /api/issues/<KEY>/auto {note?, server?, host?}` (= `cjboard note`).
- Notifications: decisions (AskUserQuestion, permission or input prompts, a final answer that ends with a question; the
  same question once per session and day; marked read when answered) and alerts (`run_bad`, review_ready, merge_ready).
  `/api/events` also carries `state_error` (page banner).
- A session stopped on a question stays `waiting` until the user answers: its card blinks red and the bar at the top lists
  it (`POST /api/sessions/dismiss {session_id}` clears a dead one).
- Every finished turn of an issue-linked session is logged under the card's memo: `auto_log` entry with `kind: "turn"`
  (first non-heading line of the answer + minutes). Turns and milestones are capped at 30 each.

## Autopilot (2026-12-24)
CBRD issues that enter the ANALYSIS column are worked on by a Claude background session, up to "PR 리뷰 준비 완료", and woken
later for reviews and CI. `autopilot.py` (board side) decides; `agent.py` (`cjboard agent <op>`, JSON over ssh) acts on the
server that holds the session; `autopilot.md` is the rule text given to the session.
- `data/autopilot.json` `{enabled, limit, jira, moved, jobs: {KEY: {state, host, sid, id, tree, outbox, sent, idle_since, view, ...}}}`.
  state: queued → starting → running → done, or paused / error. Off by default.
- While on, JIRA is re-read every 10 min.
- Assignment: not when the user already has a session on the issue (24 h); server with the fewest autopilot issues, then
  sessions. chijun1–4 share one machine, so the limits are global: `limit` issues before review (default 4)
  and 40 GB free disk. An issue waiting for the plan approval keeps its slot.
- Plan: `cjboard plan KEY FILE` → `POST /api/issues/KEY/plan` (token) → `data/plans/KEY.json` `{text, at, host}`; the card shows a
  button when there is one (`plan_at`) and the text is fetched (`GET`, public like the memo) and shown only after a click.
- Approval (2026-12-24): after the analysis the session reports the problem and the plan (`cjboard plan`) and ends with a question; it implements
  only after the user's answer. Nudges during the analysis repeat this. `agent push` is refused while the user has written
  nothing in the session (record `approval`); whether the answer was a yes is left to the session.
- Start: worktree `~/worktrees/KEY`, branch KEY from `upstream/develop`; an existing folder or branch is never touched
  (state error + alert). Worktrees of the trusted engine clone need no trust prompt.
- Delivering a message = `claude stop`, wait until the process is gone, `claude --bg --resume SID -- TEXT` (resuming a live
  session would start a copy). Busy session: the message waits for the end of the turn unless `interrupt`. An attached
  terminal is dropped by a delivery, so board instructions wait while one is attached.
- Board instructions (`directive()`, prefixed `[보드]`) are sent once per signature (head, CI time, review time), never while a
  question is open. No progress for 15 min before review: two nudges, then an alert to the user.
- Outward actions of the session: `cjboard agent push|pr|pr-body|tc-push|run-all KEY` (fork branch without force, draft PR without
  reviewers, description of the own open PR, `tc/pr-N`, `/run all`). No merge, approval, reviewer, other comment or JIRA change.
- `tc-push` pushes only after the bot has opened the TC PR (`tc_pr_missing()`, 2027-01-01): TC Branch Sync creates `tc/pr-N`, clones for 1-2
  minutes, pushes an empty commit, then opens the PR, so a push in between made it fail (`stale info`) without a TC PR. It waits 80 s, then
  asks to be run again; after a failed bot run it names the `gh run rerun`. `run-all` refuses in both cases.
- Orders of the user in the chat (2026-12-31): JIRA, git and GitHub changes the user asks for are done by the session itself, so git/gh are not
  denied any more; unasked, the limits above hold by the rules. `op_send` brings the saved options of older sessions up to date
  (`respawnFlags` in `~/.claude/jobs/ID/state.json`) before it resumes them.
- After the PR (2026-12-31): the session is also woken by inline comments of a review bot (greptile) and by plain PR comments of people
  (`said_at`), on the engine PR and its TC PRs. `cjboard agent reviews KEY` lists what I have not answered; `agent reply KEY --to ID` answers one
  item (3 answers per thread, then the user is asked; `agent seen` takes an item off the list without an answer; only the person answered may be mentioned, no `/command` line); `agent ci-comment KEY` states once
  per run why the failures are not caused by the PR. What the user must decide ends the turn with a question = red card. `run_bad` of a
  running autopilot issue is logged without an alert, because the session fixes it.
- JIRA status (`cjboard auto jira on|off`, off by default; independent of the assignment switch): the board moves any issue of
  the board, autopilot or not, Confirmed/Analysis → Develop when the stage is `implement` or an engine PR is open, and
  Develop → Handover when the engine PR (within 7 days) and its changed TC PRs are merged. JIRA is re-read right before.
  Each move is done once per issue / merged PR (`moved` in `data/autopilot.json`), so a status set back by hand stays.
  Never backward and never Resolved. A failure is retried every 10 min; the user is told once.
- Repeats are safe: message ids are remembered on the agent host, a start is pinned to the server that already has it, and
  an issue with a branch or worktree of the user on any server is refused. PR closed without a merge: paused + alert.
- Merged, TC PRs too: session stopped, untracked `build*` folders and `KEY-install` of its worktree removed; sources and conversation stay.
- Chat: answers and board messages are drawn as Markdown (`static/md.js`), the user's words as typed; a question that ends an
  answer is highlighted. The writing rules are in `autopilot.md`; `op_send` adds a `<board-note>` pointing to them to every
  message of the user (not to slash commands), and the chat hides it.
- API (login cookie or `X-CJBoard-Token`; never open): `POST /api/autopilot {enabled?, limit?}`,
  `POST /api/autopilot/<KEY>/start|pause|resume|say {text, interrupt?}`, `GET /api/autopilot/<KEY>/chat?offset=`.
  `GET /api/autopilot` and the status on the cards are public. `POST /api/autopilot/login {password}`;
  `POST /api/autopilot/password` needs the token (`cjboard passwd`). `data/auth.json` (0600) holds a PBKDF2 hash and login
  token hashes (30 days). The page is plain http: use a password that is used nowhere else.
