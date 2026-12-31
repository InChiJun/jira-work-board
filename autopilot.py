"""Autopilot: gives JIRA Analysis issues to Claude sessions on chijun1-4 and wakes them when the stage needs work.

Decisions (what to start where, when to wake) are pure functions; `init` receives the server module for I/O.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import threading
import time

import stages

B = None  # the server module, set by init()
FILE = AUTH = None
HOSTS = {"chijun%d" % n: "192.168.4.16%d" % n for n in (1, 2, 3, 4)}
AGENT_CMD = os.environ.get("CJBOARD_AGENT_CMD")  # tests: run this instead of ssh
KEY_RE = re.compile(r"^CBRD-\d+$")
TICK = 20
MOVE_SECS = 7 * 86400  # an older merge says nothing about the present state of an issue
BOARD_SECS = 600  # JIRA is read this often while the autopilot is on
MIN_FREE_GB = 40
STALL_SECS = 15 * 60
MAX_NUDGES = 2
MAX_TEXT = 8000
LOGIN_SECS = 30 * 86400
BEFORE_REVIEW = ("", "analysis", "implement", "pr_open", "tc_review", "tc_push", "run_ok")
MARK = "[보드] "
REREAD = "먼저 `cjboard agent rules`로 규칙을 다시 읽어라(바뀌었을 수 있다). "
wake = threading.Event()
_board_try = [0]
_move_retry = {}  # (KEY, column) -> not before this time


class RemoteError(Exception):
    pass


def init(board):
    global B, FILE, AUTH
    B = board
    FILE = os.path.join(B.DATA, "autopilot.json")
    AUTH = os.path.join(B.DATA, "auth.json")


# ---------- pure decisions ----------
def takes_slot(job, stage):
    return job["state"] in ("starting", "running") and stage in BEFORE_REVIEW


def wanted(issues, jobs, busy_keys):
    """Analysis issues to take over: not known yet, and not already being worked on by the user (session or open PR)."""
    return [i["key"] for i in issues if i.get("column") == "ANALYSIS" and KEY_RE.match(i["key"])
            and i["key"] not in jobs and i["key"] not in busy_keys]


def choose_host(jobs, slot_keys, sessions, up):
    """The reachable server with the fewest autopilot issues, then the fewest open sessions."""
    def load(h):
        return (sum(1 for k in slot_keys if jobs[k].get("host") == h), sum(1 for s in sessions if s.get("host") == h), h)
    return min(up, key=load) if up else None


def reviews_to_handle(pr):
    """Time of the newest review or comment of somebody else (people, greptile) on the engine PR or its TC PRs."""
    at = [r["at"] or "" for p in [pr] + stages.live_tcs(pr) for r in p.get("reviews") or []
          if r["state"] == "CHANGES_REQUESTED" or r["comments"] or r.get("body") or r["state"] == "COMMENTED"]
    at += [p.get("said_at") or "" for p in [pr] + stages.live_tcs(pr)]
    return max(at, default="")


def directive(st, pr, job, idle_secs):
    """(signature, text) of the next instruction for an idle session, or None. A signature is sent once."""
    done = set(job.get("sent") or [])
    stage, todo = st["stage"], st.get("todo", "")
    out = []
    if pr:
        head = (pr.get("head") or "")[:12]
        tc = "/".join(sorted(t.get("commit_at") or "" for t in stages.live_tcs(pr)))
        rv = reviews_to_handle(pr)
        if rv > max([s[7:] for s in done if s.startswith("review:")] or [""]):
            out.append(("review:" + rv, REREAD + "PR에 새 리뷰나 코멘트가 달렸다. `cjboard agent reviews KEY`로 엔진 PR과 TC PR을 모두 확인하고 규칙의 '리뷰 대응'대로 처리해라."))
        if todo == "judge_ci":
            out.append(("ci:%s:%s" % (head, pr.get("gha_latest_at")), REREAD + "run all이 끝났고 실패가 있다. 규칙의 'CI 확인'대로 판정하고 다음 단계로 진행해라."))
        if st["ci"] == "ok" and stage == "run_ok":
            out.append(("tc:%s:%s" % (head, tc), "run all이 통과했다. TC 검증 결과(tc_ok 또는 tc_none)가 아직 보고되지 않았으니 확인하고 보고해라."))
        if todo == "run_all" and stage == "review_done":
            out.append(("run:done:%s:%s" % (head, tc), "리뷰는 끝났지만 마지막 커밋으로 run all을 돌리지 않았다. run-all을 실행해라."))
        if todo == "run_all" and stage == "pr_review" and idle_secs >= STALL_SECS:
            out.append(("run:%s:%s" % (head, tc), "마지막 커밋으로 run all을 돌리지 않았다. 리뷰 대응이 끝났으면 run-all을 실행해라."))
        if todo == "fix_ci" and stage not in BEFORE_REVIEW and idle_secs >= STALL_SECS:
            out.append(("fix:" + head, REREAD + "이 PR 때문에 난 CI 실패가 아직 남아 있다. 규칙의 'CI 확인'대로 고쳐서 push하고 run-all을 실행해라."))
        if todo == "force_draft":
            out.append(("force:" + head, "리뷰가 모두 끝났고 남은 CI 실패는 PR과 무관하다. 강제 merge 요청 초안을 써라."))
    for sig, text in out:
        if sig not in done:
            return sig, text
    if stage not in BEFORE_REVIEW and idle_secs >= STALL_SECS:  # woken for this before, and it is still not done
        for sig, _ in out:
            if not sig.startswith("review:"):
                return "stuck:" + sig, ""  # tell the user instead
    if stage in BEFORE_REVIEW and st["ci"] != "running" and idle_secs >= STALL_SECS:
        n = sum(1 for s in done if s.startswith("stall:%s:" % stage))
        if n < MAX_NUDGES and not pr and stage in ("", "analysis"):
            return "stall:%s:%d" % (stage, n), ("분석이 멈춰 있다. 이어서 진행하고, 끝났으면 문제점과 구현 계획을 보고한 뒤 승인을 묻는 "
                                               "질문 한 줄로 끝내라. 이 메시지는 승인이 아니다. 승인 전에는 구현하지 마라.")
        if n < MAX_NUDGES:
            return "stall:%s:%d" % (stage, n), ("작업이 멈춰 있다. 규칙의 단계에 따라 이어서 진행해라. 사용자의 결정이 필요하면 "
                                               "질문 한 줄로 끝내고, 사용자가 기다리라고 했다면 그대로 멈춰라.")
        return "stuck:" + stage, ""  # tell the user instead
    return None


def jira_move(issue, st, e, merged_tcs, moved, now):
    """(transition, target column, mark) when the work is ahead of the JIRA status, or None. Each mark is used once, so a
    status the user sets back by hand stays. Never backward, and never to Resolved."""
    if issue["column"] in ("CONFIRMED", "ANALYSIS"):
        if (st["stage"] == "implement" or e["my_prs"]) and "develop" not in moved:
            return "Start Develop", "DEVELOP", "develop"
    elif issue["column"] == "DEVELOP" and st["stage"] == "merged" and not st["detail"]:  # detail: a TC PR is still open
        pr = max(e["merged"], key=lambda p: stages.ts(p.get("merged_at")))
        mark = "handover:%d" % pr["number"]
        if mark not in moved and str(pr["number"]) in merged_tcs and now - stages.ts(pr.get("merged_at")) < MOVE_SECS:
            return "Accept the fix", "HANDOVER", mark
    return None


def place(key, job, jobs, slots, sessions, hosts):
    """(host, problem) for a queued issue; hosts = {host: `agent list` answer}. ("", "") = wait for a server."""
    who = {h: (r.get("issues") or {}).get(key) for h, r in hosts.items()}
    ours = [h for h in sorted(who) if who[h] == "ours"]
    if ours:  # an earlier start got this far: never a second session elsewhere
        return ours[0], ""
    if job.get("host") and job["host"] not in hosts:
        return "", ""
    taken = [h for h in sorted(who) if who[h] == "taken"]
    if taken:
        return "", "%s에 이 이슈의 브랜치나 작업 폴더가 이미 있습니다. 직접 하던 작업으로 보고 시작하지 않았습니다" % ", ".join(taken)
    return choose_host(jobs, slots, sessions, sorted(hosts)) or "", ""


# ---------- storage ----------
def load():
    d = B.read_json(FILE, {})
    d.setdefault("enabled", False)
    d.setdefault("limit", 4)
    d.setdefault("jobs", {})
    return d


def change(fn):
    def go(d):
        for k, v in (("enabled", False), ("limit", 4), ("jobs", {})):
            d.setdefault(k, v)
        return fn(d)
    r = B.mutate_json(FILE, go)
    B.bump()
    return r


def job_set(key, was=None, **kw):
    """Update a job; with `was`, only while it is still in that state (the user may have paused it). False = not done."""
    def fn(d):
        j = d["jobs"].get(key)
        if j is None or (was and j["state"] != was):
            return False
        j.update(kw)
        return True
    return change(fn)


def alert(key, head, text):
    B.add_notification({"session_id": "", "host": "", "server": "", "title": "", "key": key, "kind": "alert",
                        "head": head, "text": text[:300]})


# ---------- remote ----------
def remote(host, op, body, timeout=60):
    cmd = [AGENT_CMD, "agent", op] if AGENT_CMD else \
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", HOSTS[host], "~/.local/bin/cjboard agent " + op]
    try:
        p = subprocess.run(cmd, input=json.dumps(body), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=timeout)
        r = json.loads(p.stdout.strip().splitlines()[-1])
    except subprocess.TimeoutExpired:
        raise RemoteError("%s: %s 응답 시간 초과" % (host, op))
    except (OSError, ValueError, IndexError):
        raise RemoteError("%s: %s 실패: %s" % (host, op, (p.stderr or p.stdout).strip()[-200:] if "p" in locals() else ""))
    if r.get("error"):
        raise RemoteError(r["error"])
    return r


def poll_hosts(jobs, queued):
    """{host: list result} for the hosts that have sessions (every host when something is to be placed)."""
    want = {h: [j["sid"] for j in jobs.values() if j.get("host") == h and j.get("sid")] for h in HOSTS}
    out, ths = {}, []

    def one(h):
        try:
            out[h] = remote(h, "list", {"sids": want[h], "keys": queued}, 30)
        except RemoteError as e:
            B.log("autopilot: %s" % e)
    for h in HOSTS:
        if queued or want[h]:
            ths.append(threading.Thread(target=one, args=(h,)))
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    return out


# ---------- loop ----------
def others(key):
    """The issues in progress next to this one, so that the session can look for overlapping changes."""
    out = ["%s%s" % (k, " (PR #%d)" % j["pr"] if j.get("pr") else "") for k, j in sorted(load()["jobs"].items())
           if k != key and j["state"] in ("starting", "running", "paused")]
    return "같이 진행 중인 자동 이슈: %s. 같은 코드를 고치는지 확인해라.\n" % ", ".join(out) if out else ""


def first_prompt(key, summary):
    return (MARK + "%s 이슈를 맡아 자동으로 진행해라. (%s)\n아래 규칙의 KEY는 모두 %s 이다. 컨텍스트가 압축되어 규칙이 보이지 않으면 "
            "`cjboard agent rules`로 다시 읽어라.\n%s\n" % (key, summary, key, others(key))) + rules()


def rules():
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "autopilot.md"), encoding="utf-8") as f:
        return f.read()


def start_job(key, host, summary):
    try:
        r = remote(host, "start", {"key": key, "text": first_prompt(key, summary)}, 900)
        job_set(key, state="running", sid=r["sid"], id=r["id"], tree=r["tree"], idle_since=None, error="")
        B.auto_update(key, server=B.server_for_host(host), note="자동 진행 시작 (%s)" % host, host=host, activity="analysis",
                      only_first=True)
        B.check_stages()
    except Exception as e:  # noqa: BLE001
        B.log("autopilot: start %s on %s: %s" % (key, host, e))
        job_set(key, state="error", error=str(e)[:300])
        alert(key, "자동 시작 실패", str(e))
    finally:
        wake.set()


def send(job, messages, interrupt=False):
    return remote(job["host"], "send", {"sid": job["sid"], "messages": messages, "interrupt": interrupt, "tree": job["tree"]}, 150)["sent"]


def deliver_outbox(key, job):
    """Messages the user wrote on the web page, oldest first, as one turn. True when something was delivered."""
    box = job.get("outbox") or []
    if not box:
        return False
    if not send(job, [{"id": "u%d" % m["id"], "text": m["text"]} for m in box], any(m.get("interrupt") for m in box)):
        return False
    ids = {m["id"] for m in box}

    def fn(d):
        j = d["jobs"][key]
        j["outbox"] = [m for m in j.get("outbox") or [] if m["id"] not in ids]
        j["idle_since"] = None
        j["asked"] = False
        j["round"] = j.get("round", 0) + 1  # nudges may be given again
        j["sent"] = [s for s in j.get("sent") or [] if not s.startswith(("stall:", "stuck:"))]
    change(fn)
    return True


def drive(key, job, live, st, pr):
    """One look at a running job: deliver messages, or wake the session when the stage needs it."""
    status = live.get("status") if live and live.get("alive") else ""
    view = "working" if status == "busy" else "dialog" if status == "waiting" else "idle"
    if view != job.get("view") or bool(live and live.get("attached")) != bool(job.get("attached")):
        job_set(key, view=view, attached=bool(live and live.get("attached")))
    if deliver_outbox(key, job):
        return
    if view != "idle":
        if job.get("idle_since") or (view == "working" and job.get("asked")):
            job_set(key, idle_since=None, asked=False if view == "working" else job.get("asked", False))
        return
    if not job.get("idle_since"):
        job_set(key, idle_since=time.time())
        return  # let the session's own Stop hook arrive first
    if job["state"] != "running" or job.get("asked") or (live and live.get("attached")):
        return
    if st["stage"] == "merged" and not st["detail"]:  # detail: a TC PR is still open
        remote(job["host"], "finish", {"key": key, "sid": job["sid"]}, 200)
        job_set(key, was="running", state="done")
        B.auto_update(key, note="자동 진행 종료: 병합됨, 빌드 폴더 정리", host=job["host"])
        return
    d = directive(st, pr, job, time.time() - job["idle_since"])
    if not d or d[0] in (job.get("sent") or []):
        return
    if d[1]:
        if load()["jobs"][key]["state"] != "running":  # paused while the servers were being asked
            return
        mid = d[0] if not d[0].startswith("stall:") else "%s#%d" % (d[0], job.get("round", 0))
        if not send(job, [{"id": mid, "text": MARK + d[1].replace("KEY", key)}]):
            return
    else:
        alert(key, "자동 진행 멈춤", "세션을 깨워도 진행하지 않습니다. 대화를 확인해 주세요")
    job_set(key, sent=((job.get("sent") or []) + [d[0]])[-60:], idle_since=None if d[1] else job["idle_since"])


def facts(key, job, st, idx, prs):
    """(stage, PR to look at) of a job, or None after pausing it because its PR was closed without a merge."""
    e = idx.get(key) or {"my_prs": [], "merged": []}
    pr = stages.pick(e["my_prs"])
    if pr:
        if job.get("pr") != pr["number"] or job.get("gone_since"):
            job_set(key, pr=pr["number"], gone_since=None)
        return st, pr
    if not job.get("pr"):
        return st, None
    m = next((p for p in e["merged"] if p["number"] == job["pr"]), None)
    if m:  # whatever was reported after the merge
        tcs = (prs.get("merged_tcs") or {}).get(str(m["number"]), [])
        return stages.compute({}, [], [m], tcs), dict(m, tcs=tcs)
    if not job.get("gone_since"):
        job_set(key, gone_since=time.time())
    elif time.time() - job["gone_since"] > 1500 and job["state"] == "running" and job_set(key, was="running", state="paused", gone_since=None, pr=None):
        alert(key, "자동 진행 일시정지", "PR #%d이 병합되지 않고 닫혔습니다. 이어서 하려면 대화창에서 다시 진행을 누르세요" % job["pr"])
    return None


def tick():
    cfg = load()
    jobs = cfg["jobs"]
    issues = B.read_json(os.path.join(B.CACHE, "jira.json"), {}).get("issues", [])
    by_key = {i["key"]: i for i in issues}
    sessions = B.active_sessions()
    ours = {j.get("sid") for j in jobs.values()}
    if cfg["enabled"]:
        open_prs = {p.get("jira_key") for p in B.read_json(os.path.join(B.CACHE, "prs.json"), {}).get("my_prs") or []}
        new = wanted(issues, jobs, open_prs | {s.get("key") for s in sessions if s["session_id"] not in ours})
        if new:
            change(lambda d: [d["jobs"].setdefault(k, {"state": "queued", "at": B.now()}) for k in new])
            jobs = load()["jobs"]
    live_jobs = {k: j for k, j in jobs.items() if j.get("sid") and (j["state"] in ("running", "paused") or j.get("outbox"))}
    queued = [k for k, j in sorted(jobs.items(), key=lambda x: x[1].get("at") or "") if j["state"] == "queued"]
    if not live_jobs and not queued:
        return
    prs = B.read_json(os.path.join(B.CACHE, "prs.json"), {})
    state, idx = B.read_state_for_view()[0], B.stage_index(prs)
    st = {k: B.stage_of(k, state.get(k, {}), prs, idx) for k in jobs}
    hosts = poll_hosts(live_jobs, queued)
    by_sid = {s["session_id"]: s for s in sessions}
    for k, j in live_jobs.items():
        h = hosts.get(j["host"])
        if h is None:
            continue
        live = next((a for a in h["agents"] if a["sid"] == j["sid"]), None)
        s = by_sid.get(j["sid"])  # none = ended: a question asked before that stays open
        if s and bool(s.get("q")) != bool(j.get("asked")):
            j["asked"] = bool(s.get("q"))
            job_set(k, asked=j["asked"])
        try:
            f = facts(k, j, st[k], idx, prs)
            if f:
                st[k] = f[0]
            elif not j.get("outbox"):
                continue
            drive(k, j, live, st[k], f and f[1])
            if j.get("error"):
                job_set(k, error="")
        except RemoteError as e:
            B.log("autopilot: %s: %s" % (k, e))
            if j.get("error") != str(e)[:300]:
                job_set(k, error=str(e)[:300])
    if not cfg["enabled"]:
        return
    slots = [k for k, j in jobs.items() if takes_slot(j, st[k]["stage"])]
    room = cfg["limit"] - len(slots)
    free = max((h["free_gb"] for h in hosts.values()), default=0)
    for k in queued:
        why = "자리 없음 (%d건 진행중)" % len(slots) if room <= 0 else \
            "디스크 부족 (%dGB 남음)" % free if hosts and free < MIN_FREE_GB else "" if hosts else "서버 응답 없음"
        if why:
            if jobs[k].get("why") != why:
                job_set(k, why=why)
            continue
        host, problem = place(k, jobs[k], jobs, slots, sessions, hosts)
        if problem:
            if job_set(k, was="queued", state="error", error=problem):
                alert(k, "자동 시작 안 함", problem)
            continue
        if not host or not job_set(k, was="queued", state="starting", host=host, why="", view=""):
            continue
        jobs[k].update(state="starting", host=host)
        slots.append(k)
        room -= 1
        threading.Thread(target=start_job, args=(k, host, (by_key.get(k) or {}).get("summary", "")), daemon=True).start()


def moves():
    """{KEY: (issue, move)} for the issues of the board whose JIRA status is behind the work."""
    prs = B.read_json(os.path.join(B.CACHE, "prs.json"), {})
    state, idx, moved = B.read_state_for_view()[0], B.stage_index(prs), load().get("moved") or {}
    out = {}
    for i in B.read_json(os.path.join(B.CACHE, "jira.json"), {}).get("issues", []):
        k = i["key"]
        mv = jira_move(i, B.stage_of(k, state.get(k, {}), prs, idx), idx.get(k) or {"my_prs": [], "merged": []},
                       prs.get("merged_tcs") or {}, moved.get(k) or [], time.time())
        if mv and _move_retry.get((k, mv[1]), 0) <= time.time():
            out[k] = (i, mv)
    return out


def sync_jira():
    """Move issues to Develop when the implementation starts and to Handover when the engine and TC PRs are merged."""
    if not load().get("jira") or not moves():
        return
    if not B.refresh("board", "jira-move")["ok"]:  # the user may have moved it since the last read
        return
    for key, (issue, (name, column, mark)) in moves().items():
        try:
            B.run(["cubrid-jira", "transition", key, "--to", name, "--yes", "--output", "json"])
        except Exception as e:  # noqa: BLE001
            first = (key, column) not in _move_retry
            _move_retry[(key, column)] = time.time() + BOARD_SECS
            B.log("autopilot: jira %s -> %s: %s" % (key, column, e))
            B.refresh("board", "jira-move")
            now_at = {i["key"]: i["column"] for i in B.read_json(os.path.join(B.CACHE, "jira.json"), {}).get("issues", [])}
            if first and now_at.get(key) == issue["column"]:
                alert(key, "JIRA 상태 변경 실패", "%s(으)로 바꾸지 못했습니다: %s" % (column.capitalize(), str(e)[:200]))
            continue
        change(lambda d: d.setdefault("moved", {}).setdefault(key, []).append(mark))
        B.auto_update(key, note="JIRA 상태 변경: %s → %s" % (issue["status"], column.capitalize()), host="")
        B.refresh("board", "jira-move")


def loop():
    def reset(d):  # a start that was cut off by a restart is repeated; `agent start` returns the session if it exists
        for j in d["jobs"].values():
            if j["state"] == "starting":
                j["state"] = "queued"
    change(reset)
    while True:
        wake.wait(3 if any(j.get("outbox") for j in load()["jobs"].values()) else TICK)
        wake.clear()
        try:
            if load()["enabled"] and min(B.cache_age("board") or 1e9, time.time() - _board_try[0]) >= BOARD_SECS:
                _board_try[0] = time.time()
                B.refresh("board", "autopilot")
            tick()
            sync_jira()
        except Exception as e:  # noqa: BLE001
            B.log("autopilot FAILED: %r" % e)


# ---------- web ----------
def view(key, jobs):
    j = jobs.get(key)
    if not j:
        return None
    return dict({k: j.get(k) or "" for k in ("state", "host", "id", "view", "why", "error")},
                attached=bool(j.get("attached")), asked=bool(j.get("asked")), pending=len(j.get("outbox") or []))


def summary():
    d = load()
    return {"enabled": d["enabled"], "limit": d["limit"], "jira": bool(d.get("jira")), "has_password": bool(B.read_json(AUTH, {}).get("hash"))}


def configure(b):
    if "enabled" in b and not isinstance(b["enabled"], bool):
        raise ValueError("enabled must be true or false")
    if "jira" in b and not isinstance(b["jira"], bool):
        raise ValueError("jira must be true or false")
    n = b.get("limit")
    if n is not None and (not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= 8):
        raise ValueError("limit must be 1-8")
    change(lambda d: d.update({k: b[k] for k in ("enabled", "limit", "jira") if k in b}))
    wake.set()
    return summary()


def action(key, name, b):
    if name == "say":
        text = b.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
            raise ValueError("text must be 1-%d characters" % MAX_TEXT)
    if name == "start" and (not KEY_RE.match(key) or key not in B.known_keys()):
        raise ValueError("not a CBRD issue of the board")

    def fn(d):
        j = d["jobs"].get(key)
        if name == "start":
            if j and j["state"] not in ("error", "done"):
                raise ValueError("already running")
            if j and j.get("sid"):  # e.g. picked up again after it was finished
                j.update(state="running", error="", idle_since=None)
            else:
                d["jobs"][key] = {"state": "queued", "at": B.now(), "host": (j or {}).get("host", "")}
            return
        if not j:
            raise ValueError("no autopilot session for " + key)
        if name == "say":
            if not j.get("sid"):
                raise ValueError("the session has not started yet")
            j["seq"] = j.get("seq", 0) + 1
            j.setdefault("outbox", []).append({"id": j["seq"], "text": text.strip(), "at": B.now(), "interrupt": bool(b.get("interrupt"))})
        elif name == "pause":
            if j["state"] not in ("queued", "running"):
                raise ValueError("cannot pause: " + j["state"])
            j["state"] = "paused"
        elif name == "resume":
            if j["state"] != "paused":
                raise ValueError("not paused")
            j.update(state="running" if j.get("sid") else "queued", idle_since=None)
    change(fn)
    if name == "pause":
        j = load()["jobs"][key]
        if j.get("sid"):
            remote(j["host"], "stop", {"sid": j["sid"]}, 60)
    wake.set()
    return {"ok": True, "job": view(key, load()["jobs"])}


def chat(key, offset):
    j = load()["jobs"].get(key)
    if not j:
        raise ValueError("no autopilot session for " + key)
    r = remote(j["host"], "read", {"sid": j["sid"], "offset": offset}, 30) if j.get("sid") else {"offset": 0, "messages": []}
    ip = HOSTS.get(j.get("host"), "")
    return dict(r, job=view(key, {key: j}), outbox=[{"text": m["text"], "at": m["at"]} for m in j.get("outbox") or []],
                attach="ssh -t %s '~/.local/bin/claude attach %s'" % (ip, j["id"]) if j.get("id") else "")


# ---------- login ----------
def _hash(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), 200000).hex()


def _auth_change(fn):
    r = B.mutate_json(AUTH, fn, 0o600)
    return r


def set_password(b):
    pw = b.get("password")
    if not isinstance(pw, str) or not 8 <= len(pw) <= 200:
        raise ValueError("password must be 8-200 characters")
    salt = secrets.token_hex(16)
    h = _hash(pw, salt)

    def fn(d):
        d.clear()  # signs out every browser
        d.update(salt=salt, hash=h, logins={})
    _auth_change(fn)
    return {"ok": True}


_fails = []
_fail_lock = threading.Lock()


def login(b):
    """New login token, or None for a wrong password."""
    pw, d, t = b.get("password"), B.read_json(AUTH, {}), time.time()
    if not d.get("hash"):
        raise ValueError("비밀번호가 아직 없습니다. 서버에서 cjboard passwd 를 실행하세요")
    with _fail_lock:  # counted before the slow hash, so parallel tries cannot pass together
        _fails[:] = [x for x in _fails if t - x < 600]
        if len(_fails) >= 10:
            raise ValueError("로그인 실패가 많아 10분 동안 막았습니다")
        _fails.append(t)
    if not isinstance(pw, str) or not hmac.compare_digest(_hash(pw[:200], d["salt"]), d["hash"]):
        return None
    with _fail_lock:
        _fails.remove(t)
    tok = secrets.token_hex(32)

    def fn(d):
        d["logins"] = dict({k: v for k, v in (d.get("logins") or {}).items() if v > t},
                           **{hashlib.sha256(tok.encode()).hexdigest(): t + LOGIN_SECS})
    _auth_change(fn)
    return tok


def logged_in(cookie):
    m = re.search(r"(?:^|;\s*)cjboard=([0-9a-f]{64})(?:;|$)", cookie or "")
    if not m:
        return False
    return (B.read_json(AUTH, {}).get("logins") or {}).get(hashlib.sha256(m.group(1).encode()).hexdigest(), 0) > time.time()
