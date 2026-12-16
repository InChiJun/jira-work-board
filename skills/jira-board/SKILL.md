---
name: jira-board
description: Read and annotate 인치준(chijun)'s CJ Work Board through the `cjboard` CLI - his JIRA work status/kanban (OPEN/CONFIRMED/ANALYSIS/DEVELOP/HANDOVER), per-issue memos, which server (ssh1-ssh4) an issue is being worked on, its progress stage (분석/구현, PR 리뷰, CI 테스트중), the PR review queue (PRs waiting for his review, his own open PRs), and completed/resolved work. Use for "내 지라 현황", "칸반", "이 이슈 메모", "어느 서버에서 작업 중", "진행상태 바꿔줘", "리뷰할 PR", "완료한 이슈", "올해 해결한 일".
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
- **Write only with `cjboard set`.** It changes the board's *local* meta (server / progress / memo). JIRA itself is never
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
```
Global: `--url` / `CJBOARD_URL` (default `http://127.0.0.1:8790`).

## Where things live (toolbox install)
- data: `~/.local/share/toolbox/jira-board/data/` (`state.json` = memos/meta, daily `backups/`, `cache/`)
- log: `~/.local/state/toolbox/logs/jira-board.log` (`make -C ~/workspace/skill logs P=jira-board`)
- code: `~/.local/share/toolbox/jira-board/current` (release of the committed repo HEAD); web UI on port 8790.
