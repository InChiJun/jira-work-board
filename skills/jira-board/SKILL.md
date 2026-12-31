---
name: jira-board
description: Read and annotate 인치준(chijun)'s CJ Work Board through the `cjboard` CLI - his JIRA work status/kanban (OPEN/CONFIRMED/ANALYSIS/DEVELOP/HANDOVER), per-issue memos, which server (ssh1-ssh4) an issue is being worked on, its progress stage (분석/구현, PR 리뷰, CI 테스트중), the PR review queue (PRs waiting for his review, his own open PRs), and completed/resolved work. Use for "내 지라 현황", "칸반", "이 이슈 메모", "어느 서버에서 작업 중", "진행상태 바꿔줘", "리뷰할 PR", "완료한 이슈", "올해 해결한 일". Also use it while working on a CBRD/APIS issue in a session titled with that key, to record milestones (`cjboard note`).
---

# jira-board (CJ Work Board)

Local board server (toolbox daemon `jira-board`) + CLI `cjboard`. JIRA via `cubrid-jira` (read-only), PRs via `gh`.

## Preflight
```
command -v cjboard && cjboard status      # health, version, per-source freshness/errors
```
Unreachable → `make -C ~/workspace/skill up P=jira-board` (or ask the user). Non-zero `status` exit = a source has an error.

## Rules
- **Always read through `cjboard`.** Read commands press "업데이트" first (refresh from JIRA/GitHub) unless the data is
  younger than `--max-age` (120 s); one stderr line says which. Use `--no-refresh` only for repeated reads in one task.
- **Record milestones with `cjboard note`** (see "Working on an issue" below); it fills the card's 자동 기록 and never
  touches the user's memo.
- **Write the user's own fields only with `cjboard set`, when asked.** It changes the board's *local* meta (server / progress / memo). JIRA itself is never
  modified by this tool - for JIRA comments/transitions use the `cubrid-jira` / `cubrid-jira-work` skills, with the user's approval.
- Never edit the data files (`state.json`, `cache/`) directly. Prefer `--append-memo` over replacing a memo; only replace
  or clear a memo when the user asked for it.
- `--json` gives the raw API JSON for parsing.

## Commands
```
cjboard status                                # health + source freshness
cjboard refresh [all|board|prs|done]          # force a re-fetch now
cjboard board [--column DEVELOP] [--version 11.4]   # open issues by column (+ server/progress/memo preview)
cjboard issue CBRD-26000                      # one issue, full memo (board, else completed)
cjboard done [--year 2026]                    # completed/resolved issues
cjboard prs [--urls]                          # review-requested PRs / my open PRs / merged PRs of board and completed issues
cjboard set CBRD-26000 --server ssh2 --progress pr_review   # progress: analysis_impl|pr_review|ci_test|none
cjboard set CBRD-26000 --append-memo "PR #6123 올림, CI 대기"
cjboard set CBRD-26000 --memo-file notes.md   # replace memo ('-' = stdin); --memo "" clears; --server none clears
cjboard note CBRD-26000 "분석 완료: 원인은 X"  # 자동 기록 한 줄 (memo untouched)
cjboard stage CBRD-26000 analysis --agents 2   # report the work stage (see below)
cjboard plan CBRD-26000 plan.md                # problem + implementation plan (Markdown) behind a button on the card; no file = print it
cjboard auto [on|off|limit N|jira on|off]                 # autopilot: Analysis issues are given to sessions on chijun1-4; status without argument
cjboard auto start|pause|resume CBRD-26000     # one issue (only when the user asks)
```
Global: `--url` / `CJBOARD_URL` (default `http://127.0.0.1:8790`; other servers: set in `~/.config/cj-secrets.env`, with
`CJBOARD_TOKEN`).

## Working on an issue (sessions on chijun1–4)
Hooks (`cjboard hook`) link a session to the card named in its title, set the card's server, log finished turns, and notify
the user when a decision is needed. GitHub drives the PR stages (registered, TC pushed, in review, approved, merged). Never
set server/progress yourself. Report only what the board cannot see:

| When | Run |
|---|---|
| Analysis starts | `cjboard stage KEY analysis --agents 2` |
| Implementation starts (again) | `cjboard stage KEY implement --agents 2` |
| Checking whether TCs must be added or changed | `cjboard stage KEY tc_review --agents 2` |
| Changed TCs built and passed against the PR build | `cjboard stage KEY tc_ok "<which TC, result>"` |
| No TC change needed | `cjboard stage KEY tc_none "<why>"` |
| `/run all` finished, every failure shown unrelated to the PR | `cjboard stage KEY run_ok "<failures and why>"` |
| `/run all` finished, a failure is caused by the PR | `cjboard stage KEY run_bad "<TC and cause>"` (alerts the user) |
| Force-merge request draft written | `cjboard stage KEY force_draft` |

- Analysis, implementation and TC review each use at least two agents: one does the work, the other checks it independently.
  `--agents` is the number really used; leave it out when it was not two.
- Report `tc_ok`, `run_ok` and `force_draft` only after checking (skills `cubrid-ci-triage`, `cubrid-force-merge-request`).
  The board drops them when newer commits arrive, so check and report again. `run_ok` is refused while CI is unfinished.
- Create PRs as draft without reviewers. This table gives no permission by itself: pushing, creating a PR, `/run`, comments,
  reviewers and leaving draft still need the user's go-ahead as before. Exception: a session started by the autopilot
  (its first message starts with `[보드]`) follows `cjboard agent rules`: it asks for approval of the plan after the analysis, then does these on its own, and also answers reviews and explains unrelated CI failures on its own PRs.
- Other milestones: `cjboard note KEY "<one short Korean line>"`. No per-step chatter, no secrets. If `cjboard` is missing or
  the board is down, skip silently.

## Where things live (toolbox install)
- data: `~/.local/share/toolbox/jira-board/data/` (`state.json` = memos/meta, daily `backups/`, `cache/`)
- log: `~/.local/state/toolbox/logs/jira-board.log` (`make -C ~/workspace/skill logs P=jira-board`)
- code: `~/.local/share/toolbox/jira-board/current` (release of the committed repo HEAD); web UI on port 8790.
