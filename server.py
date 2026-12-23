#!/usr/bin/env python3
"""CJ Work Board backend (stdlib only). Read-only toward JIRA and GitHub."""
import argparse
import fcntl
import hmac
import json
import mimetypes
import os
import re
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import urlparse, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(BASE, "static")
DATA = CACHE = STATE_FILE = STATE_LOCK = BACKUPS = SESS_FILE = NOTI_FILE = None  # set by set_data_dir()
BACKUP_KEEP = 14


def set_data_dir(path):
    global DATA, CACHE, STATE_FILE, STATE_LOCK, BACKUPS, SESS_FILE, NOTI_FILE
    DATA = os.path.abspath(path)
    SESS_FILE = os.path.join(DATA, "sessions.json")
    NOTI_FILE = os.path.join(DATA, "notifications.json")
    CACHE = os.path.join(DATA, "cache")
    STATE_FILE = os.path.join(DATA, "state.json")
    STATE_LOCK = os.path.join(DATA, ".state.lock")
    BACKUPS = os.path.join(DATA, "backups")


set_data_dir(os.environ.get("CJBOARD_DATA_DIR") or os.path.join(BASE, "data"))

JQL = ('project in (CBRD, "CUBRID Manuals", "CUBRID APIs") AND status in '
       '(Open, Confirmed, Analysis, Develop, Handover, "To Do") AND assignee = chijun '
       'ORDER BY updatedDate DESC')
# Completed work: assigned to me and Done-category (Closed/Done) or resolved (Resolved/Test/Tested;
# APIS 'Resolved' is not in the Done category), excluding issues that are still on the board
DONE_JQL = ('assignee = chijun AND (statusCategory = Done OR resolution is not EMPTY) '
            'AND status not in (Open, Confirmed, Analysis, Develop, Handover, "To Do") '
            'ORDER BY resolutiondate DESC')
DONE_FIELDS = "summary,status,resolution,resolutiondate,priority,issuetype,customfield_210441,fixVersions"
COLUMNS = ["OPEN", "CONFIRMED", "ANALYSIS", "DEVELOP", "HANDOVER"]
STATUS_COLUMN = {"1": "OPEN", "100201": "OPEN", "100101": "CONFIRMED",
                 "100301": "ANALYSIS", "100302": "DEVELOP", "100303": "HANDOVER"}
JIRA_BASE = "https://jira.cubrid.org/browse/"
PR_DASH = "http://192.168.4.2:8770/?month=%s&state=open&member=InChiJun&scope=all"
PROGRESS = {"", "analysis_impl", "pr_review", "ci_test"}
KEY_RE = re.compile(r"^[A-Z][A-Z0-9]+-\d+$")
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
CBRD_RE = re.compile(r"CBRD-\d+")
TIMEOUT = 60
MAX_BODY = 64 * 1024

PR_FIELDS = """number title url createdAt updatedAt isDraft reviewDecision state mergedAt
repository{nameWithOwner} author{login}
reviewRequests(first:20){nodes{requestedReviewer{... on User{login} ... on Team{name}}}}
commits(last:1){nodes{commit{statusCheckRollup{state}}}}"""
GQL = "query($q:String!){search(query:$q,type:ISSUE,first:100){nodes{... on PullRequest{" + PR_FIELDS + "}}}}"
# my open PRs also carry comments (/run commands) and gha-ci statuses, to derive the "CI 테스트중" stage
MINE_EXTRA = """comments(last:40){nodes{author{login} createdAt body}}
head:commits(last:1){nodes{commit{statusCheckRollup{contexts(first:80){nodes{... on StatusContext{context state createdAt}}}}}}}"""
GQL_MINE = ("query($q:String!){search(query:$q,type:ISSUE,first:100){nodes{... on PullRequest{"
            + PR_FIELDS + " " + MINE_EXTRA + "}}}}")
GH_ME = "InChiJun"
CI_QUEUE_SECS = 3 * 3600  # a /run comment with no gha-ci status after it yet counts as "testing" this long
# merged PRs of board issues: one aliased search per JIRA key, batched into few GraphQL calls
MERGED_Q = 'is:pr is:merged org:CUBRID "%s" in:title'
MERGED_BATCH = 25
PR_QUERIES = {"to_review": "is:pr is:open review-requested:InChiJun org:CUBRID",
              "my_prs": "is:pr is:open author:InChiJun org:CUBRID"}

lock = threading.RLock()
last_error = {"board": None, "prs": None, "done": None}  # last refresh failure per source; cleared on success
ALLOWED_HOSTS = {"localhost", "127.0.0.1"}
CACHE_FILES = {"board": "jira.json", "prs": "prs.json", "done": "done.json"}
STARTED_AT = None
AUTO_REFRESH = 0


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):  # py3.6 compatible
    daemon_threads = True


def now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def log(msg):
    print("%s %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


def atomic_write(path, obj):
    """tmp file in the same dir + fsync + rename + fsync(dir): the file is either old or new, never partial."""
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix="." + os.path.basename(path) + ".", suffix=".tmp")
    try:
        os.fchmod(fd, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    dfd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def run(args):
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                       timeout=TIMEOUT, stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise RuntimeError("%s failed (rc=%d): %s" % (args[0], p.returncode, (p.stderr or p.stdout).strip()[:300]))
    return p.stdout


# ---------- JIRA ----------
def fetch_jira():
    out = run(["cubrid-jira", "jql", JQL, "--output", "json",
               "--fields", "summary,status,priority,issuetype,updated,customfield_210441", "--max", "200"])
    data = json.loads(out)
    issues = []
    for it in data.get("issues", []):
        f = it.get("fields") or {}
        st = f.get("status") or {}
        sid = str(st.get("id", ""))
        issues.append({
            "key": it["key"], "summary": f.get("summary", ""),
            "status": st.get("name", ""), "status_id": sid,
            "column": STATUS_COLUMN.get(sid, "OPEN"),
            "priority": (f.get("priority") or {}).get("name", ""),
            "planned_versions": [v.get("name", "") for v in (f.get("customfield_210441") or []) if v.get("name")],
            "type": (f.get("issuetype") or {}).get("name", ""),
            "updated": f.get("updated", ""), "url": JIRA_BASE + it["key"],
        })
    return {"fetched_at": now(), "issues": issues}


def fetch_done():
    issues, start = [], 0
    while True:
        data = json.loads(run(["cubrid-jira", "jql", DONE_JQL, "--output", "json", "--fields", DONE_FIELDS,
                               "--max", "100", "--start-at", str(start)]))
        page = data.get("issues", [])
        for it in page:
            f = it.get("fields") or {}
            issues.append({
                "key": it["key"], "summary": f.get("summary", ""),
                "status": (f.get("status") or {}).get("name", ""),
                "resolution": (f.get("resolution") or {}).get("name", ""),
                "resolved": f.get("resolutiondate") or "",
                "priority": (f.get("priority") or {}).get("name", ""),
                "type": (f.get("issuetype") or {}).get("name", ""),
                "planned_versions": [v.get("name", "") for v in (f.get("customfield_210441") or []) if v.get("name")],
                "fix_versions": [v.get("name", "") for v in (f.get("fixVersions") or []) if v.get("name")],
                "url": JIRA_BASE + it["key"],
            })
        start += len(page)
        if not page or start >= int(data.get("total", 0)) or start >= 2000:
            break
    return {"fetched_at": now(), "issues": issues}


def refresh_done():
    path = os.path.join(CACHE, "done.json")
    try:
        c = fetch_done()
        with lock:
            atomic_write(path, c)
        last_error["done"] = None
        return {"ok": True, "error": None, "count": len(c["issues"])}
    except Exception as e:  # noqa: BLE001
        last_error["done"] = str(e)
        return {"ok": False, "error": str(e), "count": len(read_json(path, {}).get("issues", []))}


def get_done():
    path = os.path.join(CACHE, "done.json")
    cache = read_json(path, None)
    if cache is None:
        refresh("done", "no-cache")
        cache = read_json(path, {"fetched_at": None, "issues": []})
    state, state_err = read_state_for_view()
    issues = []
    for i in cache.get("issues", []):
        m = state.get(i["key"], {})
        issues.append(dict(i, server=m.get("server", ""), progress=m.get("progress", ""),
                           memo=m.get("memo", ""), meta_updated_at=m.get("updated_at"),
                           auto_log=m.get("auto_log") or []))
    err = last_error["done"]
    return {"fetched_at": cache.get("fetched_at"), "source_ok": err is None, "error": err,
            "state_error": state_err, "issues": issues}


def refresh_board():
    try:
        c = fetch_jira()
        with lock:
            atomic_write(os.path.join(CACHE, "jira.json"), c)
        last_error["board"] = None
        return {"ok": True, "error": None, "count": len(c["issues"])}
    except Exception as e:  # noqa: BLE001
        last_error["board"] = str(e)
        return {"ok": False, "error": str(e), "count": len(read_json(os.path.join(CACHE, "jira.json"), {}).get("issues", []))}


def get_board():
    path = os.path.join(CACHE, "jira.json")
    cache = read_json(path, None)
    if cache is None:
        refresh("board", "no-cache")
        cache = read_json(path, {"fetched_at": None, "issues": []})
    err = last_error["board"]
    ok = err is None
    state, state_err = read_state_for_view()
    prs = read_json(os.path.join(CACHE, "prs.json"), {})
    sessions = active_sessions()
    issues = []
    for i in cache.get("issues", []):
        m = state.get(i["key"], {})
        prog, prog_src = effective_progress(m, i["key"], prs)
        issues.append(dict(i, server=m.get("server", ""), progress=prog, progress_src=prog_src,
                           server_src=src_of(m, "server"),
                           memo=m.get("memo", ""), meta_updated_at=m.get("updated_at"),
                           auto_log=m.get("auto_log") or [],
                           sessions=[x for x in sessions if x.get("key") == i["key"]]))
    return {"fetched_at": cache.get("fetched_at"), "source_ok": ok, "error": err, "state_error": state_err,
            "columns": COLUMNS, "issues": issues}


# ---------- PRs ----------
def fetch_pr_list(q, gql=GQL):
    out = run(["gh", "api", "graphql", "-f", "query=" + gql, "-F", "q=" + q])
    return parse_prs(json.loads(out)["data"]["search"]["nodes"])


def parse_prs(nodes):
    prs = []
    for n in nodes:
        if not n or "number" not in n:
            continue
        reqs = []
        for r in (n.get("reviewRequests") or {}).get("nodes", []):
            rr = r.get("requestedReviewer") or {}
            v = rr.get("login") or rr.get("name")
            if v:
                reqs.append(v)
        commits = (n.get("commits") or {}).get("nodes") or []
        roll = ((commits[0].get("commit") or {}).get("statusCheckRollup") if commits else None) or {}
        m = CBRD_RE.search(n.get("title", ""))
        prs.append({
            "number": n["number"], "title": n.get("title", ""), "url": n.get("url", ""),
            "repo": (n.get("repository") or {}).get("nameWithOwner", ""),
            "author": (n.get("author") or {}).get("login", ""),
            "created_at": n.get("createdAt"), "updated_at": n.get("updatedAt"),
            "draft": bool(n.get("isDraft")), "review_decision": n.get("reviewDecision"),
            "review_requests": reqs, "ci": roll.get("state"),
            "jira_key": m.group(0) if m else None,
            "state": n.get("state"), "merged_at": n.get("mergedAt"),
        })
        if "comments" in n:  # GQL_MINE
            runs = [c.get("createdAt") or "" for c in (n.get("comments") or {}).get("nodes") or []
                    if c and ((c.get("author") or {}).get("login") or "").lower() == GH_ME.lower() and (c.get("body") or "").strip().startswith("/run")]
            hc = (n.get("head") or {}).get("nodes") or []
            ctx = ((((hc[0].get("commit") or {}).get("statusCheckRollup") or {}).get("contexts") or {}).get("nodes")
                   if hc else None) or []
            gha = [x for x in ctx if x and (x.get("context") or "").startswith("gha-ci")]
            prs[-1].update(run_at=max(runs) if runs else None,
                           gha_pending=any(x.get("state") in ("PENDING", "EXPECTED") for x in gha),
                           gha_latest_at=max((x.get("createdAt") or "" for x in gha), default=None))
    return prs


def fetch_merged_for_keys(keys):
    """Merged PRs whose title names one of `keys`, so a board card keeps its PR link after merge."""
    out = []
    keys = sorted(set(keys))
    for i in range(0, len(keys), MERGED_BATCH):
        chunk = keys[i:i + MERGED_BATCH]
        parts = ["k%d:search(query:%s,type:ISSUE,first:20){nodes{... on PullRequest{%s}}}"
                 % (j, json.dumps(MERGED_Q % k), PR_FIELDS) for j, k in enumerate(chunk)]
        data = json.loads(run(["gh", "api", "graphql", "-f", "query={" + " ".join(parts) + "}"]))["data"]
        for j, k in enumerate(chunk):
            kre = re.compile(r"\b%s\b" % re.escape(k))
            for pr in parse_prs((data.get("k%d" % j) or {}).get("nodes") or []):
                if kre.search(pr["title"]):  # search is fuzzy; require the exact key (CBRD-123 != CBRD-1234)
                    out.append(dict(pr, jira_key=k))
    return out


def refresh_prs():
    path = os.path.join(CACHE, "prs.json")
    try:
        c = {"fetched_at": now()}
        for name, q in PR_QUERIES.items():
            c[name] = fetch_pr_list(q, GQL_MINE if name == "my_prs" else GQL)
        keys = [i["key"] for f in ("jira.json", "done.json")
                for i in read_json(os.path.join(CACHE, f), {}).get("issues", [])]
        c["merged"] = fetch_merged_for_keys(keys)
        with lock:
            atomic_write(path, c)
        last_error["prs"] = None
        return {"ok": True, "error": None, "count": len(c["to_review"]) + len(c["my_prs"])}
    except Exception as e:  # noqa: BLE001
        last_error["prs"] = str(e)
        old = read_json(path, {})
        return {"ok": False, "error": str(e), "count": len(old.get("to_review", [])) + len(old.get("my_prs", []))}


def get_prs(month):
    path = os.path.join(CACHE, "prs.json")
    cache = read_json(path, None)
    if cache is None:
        refresh("prs", "no-cache")
        cache = read_json(path, {})
    err = last_error["prs"]
    ok = err is None
    return {"fetched_at": cache.get("fetched_at"), "source": "gh", "source_ok": ok, "error": err,
            "pr_dashboard_url": PR_DASH % month,
            "to_review": cache.get("to_review", []), "my_prs": cache.get("my_prs", []),
            "merged": cache.get("merged", [])}


# ---------- refresh coordination ----------
REFRESHERS = {"board": refresh_board, "prs": refresh_prs, "done": refresh_done}
_inflight = {}  # source -> {"done": Event, "result": dict}
_inflight_lock = threading.Lock()


def refresh(name, why):
    """Refresh one source. If a refresh of that source is already running (UI button, CLI, auto thread),
    wait for it and return its result instead of starting a duplicate fetch."""
    with _inflight_lock:
        job = _inflight.get(name)
        leader = job is None
        if leader:
            job = _inflight[name] = {"done": threading.Event(), "result": None}
    if not leader:
        job["done"].wait()
        log("refresh %s (%s): joined in-flight refresh" % (name, why))
        return job["result"]
    t0 = time.time()
    try:
        job["result"] = REFRESHERS[name]()
    except Exception as e:  # noqa: BLE001  (refreshers already catch; belt and braces)
        job["result"] = {"ok": False, "error": str(e), "count": None}
    finally:
        with _inflight_lock:
            _inflight.pop(name, None)
        job["done"].set()
    r = job["result"]
    if leader and r["ok"]:
        bump()
    log("refresh %s (%s): %s count=%s in %.1fs%s" % (
        name, why, "ok" if r["ok"] else "FAILED", r["count"], time.time() - t0,
        "" if r["ok"] else " error=" + (r["error"] or "")[:200]))
    return r


def cache_age(name):
    try:
        return time.time() - os.path.getmtime(os.path.join(CACHE, CACHE_FILES[name]))
    except OSError:
        return None


def auto_refresh_loop(interval):
    for n in ("board", "prs", "done"):
        age = cache_age(n)  # checked right before each refresh: a manual refresh may have just run
        if age is None or age >= interval:
            refresh(n, "auto-start")
    while True:
        time.sleep(interval)
        for n in ("board", "prs", "done"):
            refresh(n, "auto")


def read_version():
    try:
        with open(os.path.join(BASE, "VERSION"), encoding="utf-8") as f:
            v = f.read().strip()
        if v:
            return v
    except OSError:
        pass
    try:
        p = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=BASE, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, universal_newlines=True, timeout=5, stdin=subprocess.DEVNULL)
        if p.returncode == 0 and p.stdout.strip():
            return p.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


VERSION = None


def get_health():
    sources = {}
    for n, fn in CACHE_FILES.items():
        c = read_json(os.path.join(CACHE, fn), None)
        sources[n] = {"fetched_at": c.get("fetched_at") if isinstance(c, dict) else None,
                      "error": last_error[n], "refreshing": n in _inflight}
    return {"ok": True, "version": VERSION, "started_at": STARTED_AT, "auto_refresh": AUTO_REFRESH,
            "data_dir": DATA, "state_error": read_state_for_view()[1], "sources": sources}


# ---------- meta ----------
class StateError(Exception):
    pass


class MemoConflict(Exception):
    """The memo changed since the caller read it; .memo is what is stored now."""
    def __init__(self, memo):
        Exception.__init__(self, "memo changed elsewhere")
        self.memo = memo


def read_state_strict():
    """Like read_json, but never lets a save overwrite an unreadable/corrupt state file."""
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            st = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise StateError("state.json unreadable, refusing to overwrite: %s" % e)
    if not isinstance(st, dict):
        raise StateError("state.json is not a JSON object, refusing to overwrite")
    return st


def read_state_for_view():
    """(state, error): a corrupt state.json is reported (error message) instead of silently shown as empty."""
    try:
        with lock:
            return read_state_strict(), None
    except StateError as e:
        return {}, str(e)


# temp files of atomic_write(): ".<name>.<8 mkstemp chars>.tmp"
TMP_RE = re.compile(r"^\.(state|jira|prs|done|sessions|notifications|state-\d{8})\.json\.[a-z0-9_]{8}\.tmp$")
TMP_MIN_AGE = 60  # seconds; never touch a temp file another process may be writing right now


def clean_stale_tmp():
    """Remove temp files left by atomic_write() after a crash (data/, cache/, backups/)."""
    os.makedirs(DATA, exist_ok=True)
    removed = 0
    with lock, open(STATE_LOCK, "a") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            for d in (DATA, CACHE, BACKUPS):
                try:
                    names = os.listdir(d)
                except OSError:
                    continue
                for f in names:
                    p = os.path.join(d, f)
                    try:
                        if TMP_RE.match(f) and os.path.isfile(p) and time.time() - os.path.getmtime(p) >= TMP_MIN_AGE:
                            os.unlink(p)
                            removed += 1
                    except OSError:
                        pass
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
    if removed:
        log("removed %d stale temp file(s) from %s" % (removed, DATA))


def daily_backup(state):
    """On the first save of a day, keep a copy of the pre-save state; prune to the newest BACKUP_KEEP."""
    if not state:
        return
    path = os.path.join(BACKUPS, "state-%s.json" % datetime.now().strftime("%Y%m%d"))
    if os.path.exists(path):
        return
    atomic_write(path, state)
    old = sorted(f for f in os.listdir(BACKUPS) if re.match(r"^state-\d{8}\.json$", f))
    for f in old[:-BACKUP_KEEP]:
        os.unlink(os.path.join(BACKUPS, f))


def save_meta(key, body):
    if not isinstance(body, dict):
        raise ValueError("body must be a JSON object")
    if not body:
        raise ValueError("no fields")
    unknown = set(body) - {"server", "progress", "memo", "append_memo", "base_memo"}
    if unknown:
        raise ValueError("unknown field(s): " + ", ".join(sorted(unknown)))
    if "memo" in body and "append_memo" in body:
        raise ValueError("use memo or append_memo, not both")
    if "base_memo" in body and "memo" not in body:
        raise ValueError("base_memo needs memo")
    for f in ("server", "progress", "memo", "append_memo", "base_memo"):
        if f in body and not isinstance(body[f], str):
            raise ValueError(f + " must be a string")
    if "server" in body and len(body["server"]) > 32:
        raise ValueError("server too long (max 32)")
    if "progress" in body and body["progress"] not in PROGRESS:
        raise ValueError("invalid progress")
    if "memo" in body and len(body["memo"]) > 4000:
        raise ValueError("memo too long (max 4000)")
    os.makedirs(DATA, exist_ok=True)
    # thread lock for this process + flock for other processes sharing the data dir
    with lock, open(STATE_LOCK, "a") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            state = read_state_strict()
            m = dict(state.get(key, {"server": "", "progress": "", "memo": ""}))
            # compared by content, not updated_at: automation bumps updated_at without touching the memo
            if "base_memo" in body and m.get("memo", "") not in (body["base_memo"], body["memo"]):
                raise MemoConflict(m.get("memo", ""))
            daily_backup(state)
            m.update({k: body[k] for k in body if k not in ("append_memo", "base_memo")})
            if "server" in body:  # picked by hand: automation leaves it alone until cleared
                m["server_src"] = "manual" if body["server"] else ""
            if "progress" in body:
                m["progress_src"] = "manual" if body["progress"] else ""
                m["progress_at"] = now()
            if "append_memo" in body:
                cur = m.get("memo", "")
                m["memo"] = (cur.rstrip("\n") + "\n" + body["append_memo"]) if cur.strip() else body["append_memo"]
                if len(m["memo"]) > 4000:
                    raise ValueError("memo too long after append (max 4000)")
            m["updated_at"] = now()
            state[key] = m
            atomic_write(STATE_FILE, state)
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
    bump()
    return m


def release_pins(keys):
    """Hand server/progress values picked by hand back to automation. The values stay until newer evidence comes."""
    if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and KEY_RE.match(k) for k in keys):
        raise ValueError("keys must be a non-empty list of issue keys")
    released = []

    def fn(state):
        for key in sorted(set(keys)):
            m = state.get(key)
            if not isinstance(m, dict):
                continue
            pinned = [f for f in ("server", "progress") if src_of(m, f) == "manual"]
            if pinned:
                state[key] = dict(m, updated_at=now(), **{f + "_src": "auto" for f in pinned})
                released.append(key)
        return bool(released)

    if mutate_state(fn):
        bump()
    return {"ok": True, "released": released}


# ---------- automation: Claude session hooks, auto fields, notifications ----------
TOKEN = ""  # CJBOARD_TOKEN; required by /api/hook and /api/issues/<KEY>/auto when set
STAGE_ORDER = {"": 0, "analysis_impl": 1, "pr_review": 2, "ci_test": 3}
AUTO_LOG_KEEP = 30  # per kind, so frequent turn entries never push out milestones
NOTI_KEEP = 300
SESSION_KEEP_SECS = 7 * 86400
SESSION_ACTIVE_SECS = 24 * 3600
HOST_SERVER_RE = re.compile(r"^chijun(\d+)$")
ANY_KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,9})-(\d+)\b")
HOOK_EVENTS = {"SessionStart", "UserPromptSubmit", "Stop", "Notification", "SessionEnd", "Ask", "Bash", "Resume"}
HOOK_ACTIONS = {"pr_create", "run_all", "note"}
DECISION_NTYPES = {"permission_prompt", "elicitation_dialog", "elicitation_url_dialog", "agent_needs_input"}
_rev = [0]  # bumped on every change the page should re-read (meta, auto fields, sessions, notifications, refresh)
_sched = set()


def bump():
    with lock:
        _rev[0] += 1


def iso_ts(s):
    """ISO-8601 (with Z or offset) -> epoch seconds; None if unparsable."""
    if not s:
        return None
    try:
        s = s.replace("Z", "+00:00")
        if len(s) > 6 and s[-3] == ":" and s[-6] in "+-":  # py3.6 %z wants +0000
            s = s[:-3] + s[-2:]
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except ValueError:
        return None


def ci_running(pr):
    if pr.get("gha_pending"):
        return True
    run_ts = iso_ts(pr.get("run_at"))
    if run_ts is None:
        return False
    last = iso_ts(pr.get("gha_latest_at"))
    return (last is None or last < run_ts) and time.time() - run_ts < CI_QUEUE_SECS


def github_stage(prs, key):
    """Stage implied by my open PRs for `key`: ci_test while a /run is being tested, else pr_review."""
    stage = None
    for pr in prs.get("my_prs") or []:
        if pr.get("jira_key") != key:
            continue
        if ci_running(pr):
            return "ci_test"
        stage = "pr_review"
    return stage


def effective_progress(m, key, prs):
    """(progress, source). A value set by hand wins; otherwise the newest evidence of GitHub vs session reports."""
    stored = m.get("progress", "")
    src = src_of(m, "progress")
    if src == "manual":
        return stored, "manual"
    gh = github_stage(prs, key)
    if gh:
        gh_ts, own_ts = iso_ts(prs.get("fetched_at")), iso_ts(m.get("progress_at"))
        if not stored or own_ts is None or (gh_ts is not None and gh_ts >= own_ts):
            return gh, "github"
    return stored, ("auto" if stored else "")


def src_of(m, field):
    """Source of a server/progress value. Values from before automation existed (no *_src) were set by hand."""
    if not m.get(field):
        return ""
    return m.get(field + "_src") or "manual"


def server_for_host(host):
    m = HOST_SERVER_RE.match(host or "")
    return "ssh" + m.group(1) if m else (host or "")[:32]


def known_keys():
    keys = set()
    for f in ("jira.json", "done.json"):
        keys.update(i.get("key") for i in read_json(os.path.join(CACHE, f), {}).get("issues", []))
    keys.discard(None)
    return keys


def key_in(text, known, strict=False):
    """Issue key mentioned in a session title (or, strict, in a path): a key of my board/done first."""
    cands = [m.group(0) for m in ANY_KEY_RE.finditer(text or "")]
    for c in cands:
        if c in known:
            return c
    if strict:
        return None
    prefixes = {k.split("-")[0] for k in known} | {"CBRD", "APIS"}
    for c in cands:
        if c.split("-")[0] in prefixes:
            return c
    return None


def mutate_json(path, fn):
    """Read-modify-write a small side file (sessions/notifications) under the shared data lock."""
    os.makedirs(DATA, exist_ok=True)
    with lock, open(STATE_LOCK, "a") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            d = read_json(path, None)
            if not isinstance(d, dict):
                d = {}
            r = fn(d)
            atomic_write(path, d)
            return r
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def mutate_state(fn):
    os.makedirs(DATA, exist_ok=True)
    with lock, open(STATE_LOCK, "a") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            state = read_state_strict()
            changed = fn(state)
            if changed:
                daily_backup(read_state_strict())
                atomic_write(STATE_FILE, state)
            return changed
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def trim_log(lg):
    turns = [x for x in lg if x.get("kind") == "turn"][-AUTO_LOG_KEEP:]
    marks = [x for x in lg if x.get("kind") != "turn"][-AUTO_LOG_KEEP:]
    keep = {id(x) for x in turns + marks}
    return [x for x in lg if id(x) in keep]


def turn_summary(text, secs):
    """First sentence-like line of a turn's final answer, without markdown, for the card's log."""
    line, heading, fenced = "", "", False
    for raw in text.splitlines():
        if raw.strip().startswith("```"):
            fenced = not fenced
            continue
        s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", raw)
        s = re.sub(r"\*\*|__|`", "", s)
        s = re.sub(r"^\s*(?:#+|>|[-*]|\d+\.)\s+", "", s).strip()
        if not s or fenced or s.startswith("|") or not re.search(r"\w", s):
            continue
        if raw.lstrip().startswith("#"):  # "## 결과" says nothing by itself; only a fallback
            heading = heading or s
            continue
        line = s
        break
    line = line or heading
    if len(line) > 200:
        line = line[:199] + "…"
    took = " (%d분)" % round(secs / 60.0) if secs and secs >= 60 else ""
    return (line or "턴 종료") + took


def closing_question(tail):
    """Last line of a turn's final answer when it asks the user something, else ''."""
    lines = [x.strip().strip("*_`> ") for x in tail.splitlines() if x.strip()]
    # the "?" may be followed by quotes, markdown or a short parenthetical such as "(A/B)"
    return lines[-1] if lines and re.search("[?\uff1f][\"'\u201d\u2019*_`)\\s]*(\\([^()]{0,40}\\))?$", lines[-1]) else ""


def auto_update(key, server=None, progress=None, note=None, host="", progress_if_empty=False, kind=None):
    """Fields filled in automatically (session hooks, `cjboard note`). Never touches the memo, and never
    overrides a server/progress the user picked by hand."""
    if progress is not None and progress not in STAGE_ORDER:
        raise ValueError("invalid progress")
    for name, v in (("server", server), ("note", note), ("host", host)):
        if v is not None and not isinstance(v, str):
            raise ValueError(name + " must be a string")
    if server and len(server) > 32:
        raise ValueError("server too long (max 32)")
    note = " ".join((note or "").split())[:300]

    def fn(state):
        m = dict(state.get(key, {"server": "", "progress": "", "memo": ""}))
        changed = False
        if server and src_of(m, "server") != "manual" and (m.get("server") != server or m.get("server_src") != "auto"):
            m["server"], m["server_src"] = server, "auto"
            changed = True
        if progress and src_of(m, "progress") != "manual" and not (progress_if_empty and m.get("progress")):
            m["progress"], m["progress_src"], m["progress_at"] = progress, "auto", now()
            changed = True
        if note:
            lg = list(m.get("auto_log") or [])
            lg.append(dict({"at": now(), "host": host[:40], "text": note}, **({"kind": kind} if kind else {})))
            m["auto_log"] = trim_log(lg)
            changed = True
        if changed:
            m["updated_at"] = now()
            state[key] = m
        return changed

    changed = mutate_state(fn)
    if changed:
        bump()
    return changed


def add_notification(item, dedupe_secs=0):
    def fn(d):
        if not isinstance(d.get("items"), list):
            d["items"] = []
        items = d["items"]
        if dedupe_secs:
            for x in reversed(items[-30:]):
                if (x.get("session_id") == item.get("session_id") and x.get("kind") == item.get("kind")
                        and not x.get("read") and time.time() - (x.get("ts") or 0) < dedupe_secs):
                    return None
        d["seq"] = int(d.get("seq") or 0) + 1
        it = dict(item, id=d["seq"], at=now(), ts=time.time(), read=False)
        items.append(it)
        del items[:-NOTI_KEEP]
        return it
    it = mutate_json(NOTI_FILE, fn)
    if it:
        bump()
    return it


def mark_read(ids=None, all_=False):
    want = set(ids or [])

    def fn(d):
        n = 0
        for x in d.get("items") if isinstance(d.get("items"), list) else []:
            if isinstance(x, dict) and not x.get("read") and (all_ or x.get("id") in want):
                x["read"] = True
                n += 1
        return n
    n = mutate_json(NOTI_FILE, fn)
    if n:
        bump()
    return n


def active_sessions():
    d = read_json(SESS_FILE, {})
    ss = d.get("sessions") if isinstance(d, dict) else None
    cut = time.time() - SESSION_ACTIVE_SECS
    out = [dict(s, session_id=sid) for sid, s in (ss if isinstance(ss, dict) else {}).items()
           if isinstance(s, dict) and s.get("state") != "ended" and (s.get("last_ts") or 0) >= cut]
    return sorted(out, key=lambda s: -(s.get("last_ts") or 0))


def get_events():
    d = read_json(NOTI_FILE, {})
    items = d.get("items") if isinstance(d, dict) else None
    # decisions only: finished turns go to the card's log ("done" items are left over from older versions)
    items = [x for x in items if isinstance(x, dict) and x.get("kind") == "decision"] if isinstance(items, list) else []
    return {"state_error": read_state_for_view()[1], "rev": _rev[0], "unread": sum(1 for x in items if not x.get("read")),
            "items": list(reversed(items[-50:])), "sessions": active_sessions()}


def schedule_refresh(name, delay):
    """Re-fetch a source soon (e.g. after a session created a PR or ran /run all); one pending at a time."""
    with _inflight_lock:
        if name in _sched:
            return
        _sched.add(name)

    def go():
        with _inflight_lock:
            _sched.discard(name)
        refresh(name, "hook")
    t = threading.Timer(delay, go)
    t.daemon = True
    t.start()


def s_(b, k, n):
    v = b.get(k)
    return v[:n] if isinstance(v, str) else ""


def handle_hook(b):
    """One Claude Code hook event from any server, normalized by `cjboard hook`."""
    if not isinstance(b, dict):
        raise ValueError("body must be a JSON object")
    ev, sid, host = s_(b, "event", 32), s_(b, "session_id", 64), s_(b, "host", 40)
    if ev not in HOOK_EVENTS:
        raise ValueError("unknown event")
    if not sid:
        raise ValueError("session_id required")
    title, cwd, text = s_(b, "title", 200), s_(b, "cwd", 300), s_(b, "text", 1500)
    # clients from before `tail` cut text at 1500 characters, so a full-length text has no reliable end
    question = closing_question(s_(b, "tail", 400) or (text if len(text) < 1500 else "")) if ev == "Stop" else ""
    ntype, action, note = s_(b, "ntype", 40), s_(b, "action", 20), s_(b, "note", 300)
    if action and action not in HOOK_ACTIONS:
        raise ValueError("unknown action")
    known = known_keys()
    decision = bool(question) or ev == "Ask" or (ev == "Notification" and ntype in DECISION_NTYPES)
    ts, t = time.time(), now()

    def fn(d):
        if not isinstance(d.get("sessions"), dict):
            d["sessions"] = {}
        ss = d["sessions"]
        s = dict(ss.get(sid) if isinstance(ss.get(sid), dict) else {"started_at": t})
        s["title"] = title or s.get("title", "")
        s["cwd"] = cwd or s.get("cwd", "")
        s["key"] = key_in(s["title"], known) or key_in(s["cwd"], known, strict=True)
        s.update(host=host, server=server_for_host(host), last_event=ev, last_at=t, last_ts=ts)
        prev_turn = s.get("turn_ts")
        if ev == "UserPromptSubmit":
            s["state"], s["turn_ts"] = "working", ts
        elif decision:
            s["state"] = "waiting"
        elif ev in ("Stop", "SessionStart"):
            s["state"] = "idle"
        elif ev == "SessionEnd":
            s["state"] = "ended"
        elif s.get("state") == "waiting":  # the user answered / approved and the turn goes on
            s["state"] = "working"
        ss[sid] = s
        for k in [k for k, v in ss.items() if not isinstance(v, dict) or (v.get("last_ts") or 0) < ts - SESSION_KEEP_SECS]:
            del ss[k]
        return dict(s, prev_turn=prev_turn)

    s = mutate_json(SESS_FILE, fn)
    bump()
    key = s.get("key")
    base = {"session_id": sid, "host": host, "server": s["server"], "title": s["title"], "key": key}
    if decision:
        add_notification(dict(base, kind="decision", text=question or text or ntype),
                         dedupe_secs=0 if question else 60)  # AskUserQuestion also raises a permission prompt
    if ev == "Stop" and key and (cache_age("prs") or 1e9) > 300:
        schedule_refresh("prs", 5)
    if key and key in known and ev != "SessionEnd":
        srv = s["server"]
        if action == "pr_create":
            auto_update(key, server=srv, progress="pr_review", note=note or "PR 올림", host=host)
            schedule_refresh("prs", 45)
        elif action == "run_all":
            auto_update(key, server=srv, progress="ci_test", note=note or "CI 실행 (/run all)", host=host)
            schedule_refresh("prs", 120)
        elif action == "note":
            auto_update(key, server=srv, note=note, host=host)
        elif ev == "Stop":
            dur = int(ts - s["prev_turn"]) if s.get("prev_turn") else None
            auto_update(key, server=srv, note=turn_summary(text, dur), host=host, kind="turn")
        elif ev == "UserPromptSubmit" and not github_stage(read_json(os.path.join(CACHE, "prs.json"), {}), key):
            auto_update(key, server=srv, progress="analysis_impl", host=host, progress_if_empty=True)
        else:
            auto_update(key, server=srv, host=host)
    return {"ok": True, "key": key, "state": s.get("state")}


def token_ok(h):
    if not TOKEN:
        return True
    return hmac.compare_digest((h.headers.get("X-CJBoard-Token") or "").encode(), TOKEN.encode())


# ---------- HTTP ----------
class H(BaseHTTPRequestHandler):
    server_version = "CJBoard/1"

    def log_message(self, fmt, *a):
        log("%s %s" % (self.address_string(), fmt % a))

    def log_request(self, code="-", size="-"):
        # quiet: skip successful GET/HEAD (static files, polling); keep writes and errors
        try:
            ok = int(code) < 400
        except (TypeError, ValueError):
            ok = False
        if ok and self.command in ("GET", "HEAD"):
            return
        self.log_message('"%s" %s', self.requestline, code)

    def send_json(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n < 0 or n > MAX_BODY:
            raise ValueError("body too large")
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if n and ctype != "application/json":
            raise ValueError("Content-Type must be application/json")
        raw = self.rfile.read(n) if n else b""
        return json.loads(raw.decode("utf-8")) if raw else {}

    def serve_static(self, rel):
        full = os.path.realpath(os.path.join(STATIC, rel))
        root = os.path.realpath(STATIC)
        if not full.startswith(root + os.sep) or not os.path.isfile(full):
            return self.send_json(404, {"error": "not found"})
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            b = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(b)

    def host_ok(self):
        h = (self.headers.get("Host") or "").strip().lower()
        h = h[1:].split("]")[0] if h.startswith("[") else h.rsplit(":", 1)[0] if h.count(":") == 1 else h
        if h in ALLOWED_HOSTS:
            return True
        self.send_json(403, {"error": "host not allowed"})
        return False

    def do_GET(self):
        if not self.host_ok():
            return
        u = urlparse(self.path)
        p = u.path
        if p == "/api/health":
            return self.send_json(200, get_health())
        if p == "/api/board":
            return self.send_json(200, get_board())
        if p == "/api/done":
            return self.send_json(200, get_done())
        if p == "/api/events":
            return self.send_json(200, get_events())
        if p == "/api/prs":
            month = (parse_qs(u.query).get("month") or [datetime.now().strftime("%Y-%m")])[0]
            if not MONTH_RE.match(month):
                return self.send_json(400, {"error": "month must be YYYY-MM"})
            return self.send_json(200, get_prs(month))
        if p.startswith("/api/"):
            return self.send_json(404, {"error": "not found"})
        if p == "/":
            return self.serve_static("index.html")
        if p.startswith("/static/"):
            from urllib.parse import unquote
            rel = unquote(p[len("/static/"):])
            if any(part.startswith(".") for part in rel.replace("\\", "/").split("/")):
                return self.send_json(404, {"error": "not found"})  # no dotfiles / dot-dirs (.omc, .git, ...)
            if "\x00" in rel:
                return self.send_json(400, {"error": "bad path"})
            return self.serve_static(rel)
        return self.send_json(404, {"error": "not found"})

    def do_PUT(self):
        if not self.host_ok():
            return
        m = re.match(r"^/api/issues/([^/]+)/meta$", urlparse(self.path).path)
        if not m:
            return self.send_json(404, {"error": "not found"})
        key = m.group(1)
        if not KEY_RE.match(key):
            return self.send_json(400, {"error": "invalid issue key"})
        try:
            return self.send_json(200, save_meta(key, self.body()))
        except MemoConflict as e:
            return self.send_json(409, {"error": str(e), "memo": e.memo})
        except StateError as e:
            return self.send_json(500, {"error": str(e)})
        except (ValueError, UnicodeDecodeError) as e:
            return self.send_json(400, {"error": str(e)})
        except OSError as e:  # disk full, read-only fs, ...
            log("save %s FAILED: %s" % (key, e))
            return self.send_json(500, {"error": "save failed: %s" % e})

    def write_call(self, fn):
        try:
            return self.send_json(200, fn(self.body()))
        except StateError as e:
            return self.send_json(500, {"error": str(e)})
        except (ValueError, UnicodeDecodeError, AttributeError, TypeError) as e:
            return self.send_json(400, {"error": str(e)})
        except OSError as e:
            log("%s FAILED: %s" % (self.path, e))
            return self.send_json(500, {"error": "save failed: %s" % e})
        except Exception as e:  # noqa: BLE001
            log("%s FAILED: %r" % (self.path, e))
            return self.send_json(500, {"error": "internal error"})

    def do_POST(self):
        if not self.host_ok():
            return
        p = urlparse(self.path).path
        if p == "/api/hook":
            if not token_ok(self):
                return self.send_json(401, {"error": "bad token"})
            return self.write_call(handle_hook)
        m = re.match(r"^/api/issues/([^/]+)/auto$", p)
        if m:
            if not token_ok(self):
                return self.send_json(401, {"error": "bad token"})
            key = m.group(1)
            if not KEY_RE.match(key):
                return self.send_json(400, {"error": "invalid issue key"})

            def auto(b):
                if not isinstance(b, dict) or set(b) - {"progress", "note", "host", "server"}:
                    raise ValueError("fields: progress, note, host, server")
                host = b.get("host") or ""
                return {"ok": True, "changed": auto_update(
                    key, server=b.get("server") or (server_for_host(host) if host else None),
                    progress=b.get("progress") or None, note=b.get("note"), host=host)}
            return self.write_call(auto)
        if p == "/api/pins/release":
            return self.write_call(lambda b: release_pins(b.get("keys")))
        if p == "/api/notifications/read":
            def rd(b):
                ids = b.get("ids") or []
                if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
                    raise ValueError("ids must be a list of ints")
                return {"ok": True, "marked": mark_read(ids, bool(b.get("all")))}
            return self.write_call(rd)
        if p != "/api/refresh":
            return self.send_json(404, {"error": "not found"})
        try:
            what = (self.body() or {}).get("what", "all")
        except (ValueError, UnicodeDecodeError, AttributeError) as e:
            return self.send_json(400, {"error": str(e)})
        if what not in ("all", "board", "prs", "done"):
            return self.send_json(400, {"error": "what must be all|board|prs|done"})
        res = {}
        threads = []
        for name in ("board", "prs", "done"):
            if what in ("all", name):
                threads.append(threading.Thread(
                    target=lambda n=name: res.__setitem__(n, refresh(n, "manual"))))
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        res.setdefault("board", {"ok": True, "error": None, "count": None})
        res.setdefault("prs", {"ok": True, "error": None, "count": None})
        res.setdefault("done", {"ok": True, "error": None, "count": None})
        return self.send_json(200, res)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--allow-host", action="append", default=[],
                    help="extra Host header names accepted (e.g. this server's IP/hostname when using --host 0.0.0.0)")
    ap.add_argument("--data-dir", default=DATA,
                    help="state.json/cache/backups location (env CJBOARD_DATA_DIR; default <repo>/data)")
    ap.add_argument("--auto-refresh", type=int, metavar="SECONDS",
                    default=int(os.environ.get("CJBOARD_AUTO_REFRESH") or 0),
                    help="refresh board/prs/done every SECONDS in the background (env CJBOARD_AUTO_REFRESH; 0=off)")
    a = ap.parse_args()
    global STARTED_AT, AUTO_REFRESH, VERSION, TOKEN
    set_data_dir(a.data_dir)
    AUTO_REFRESH = max(0, a.auto_refresh)
    TOKEN = os.environ.get("CJBOARD_TOKEN") or ""
    if not TOKEN:
        print("WARNING: CJBOARD_TOKEN not set - /api/hook and /api/issues/<KEY>/auto accept any caller", flush=True)
    STARTED_AT = now()
    VERSION = read_version()
    ALLOWED_HOSTS.update(h.lower() for h in a.allow_host)
    if a.host not in ("0.0.0.0", "::"):
        ALLOWED_HOSTS.add(a.host.lower())
    if a.host not in ("127.0.0.1", "localhost", "::1"):
        print("WARNING: bound to %s without authentication - anyone who can reach it can read/edit the board" % a.host, flush=True)
    os.makedirs(CACHE, exist_ok=True)
    clean_stale_tmp()
    srv = ThreadingHTTPServer((a.host, a.port), H)
    print("CJ Work Board on http://%s:%d" % (a.host, a.port), flush=True)
    log("version=%s data_dir=%s auto_refresh=%s" % (VERSION, DATA, ("%ds" % AUTO_REFRESH) if AUTO_REFRESH else "off"))
    if AUTO_REFRESH:
        threading.Thread(target=auto_refresh_loop, args=(AUTO_REFRESH,), name="auto-refresh", daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
