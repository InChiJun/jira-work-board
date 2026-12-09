#!/usr/bin/env python3
"""CJ Work Board backend (stdlib only). Read-only toward JIRA and GitHub."""
import argparse
import json
import mimetypes
import os
import re
import subprocess
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import urlparse, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(BASE, "static")
DATA = os.path.join(BASE, "data")
CACHE = os.path.join(DATA, "cache")
STATE_FILE = os.path.join(DATA, "state.json")

JQL = ('project in (CBRD, "CUBRID Manuals", "CUBRID APIs") AND status in '
       '(Open, Confirmed, Analysis, Develop, Handover, "To Do") AND assignee = chijun '
       'ORDER BY updatedDate DESC')
# Completed work: everything assigned to me whose status category is Done (Closed/Done, any resolution)
DONE_JQL = "assignee = chijun AND statusCategory = Done ORDER BY resolutiondate DESC"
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

GQL = """query($q:String!){search(query:$q,type:ISSUE,first:100){nodes{... on PullRequest{
number title url createdAt updatedAt isDraft reviewDecision
repository{nameWithOwner} author{login}
reviewRequests(first:20){nodes{requestedReviewer{... on User{login} ... on Team{name}}}}
commits(last:1){nodes{commit{statusCheckRollup{state}}}}}}}}"""
PR_QUERIES = {"to_review": "is:pr is:open review-requested:InChiJun org:CUBRID",
              "my_prs": "is:pr is:open author:InChiJun org:CUBRID"}

lock = threading.RLock()
last_error = {"board": None, "prs": None, "done": None}  # last refresh failure per source; cleared on success
ALLOWED_HOSTS = {"localhost", "127.0.0.1"}


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):  # py3.6 compatible
    daemon_threads = True


def now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def atomic_write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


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
        refresh_done()
        cache = read_json(path, {"fetched_at": None, "issues": []})
    with lock:
        state = read_json(STATE_FILE, {})
    if not isinstance(state, dict):
        state = {}
    issues = []
    for i in cache.get("issues", []):
        m = state.get(i["key"], {})
        issues.append(dict(i, server=m.get("server", ""), progress=m.get("progress", ""),
                           memo=m.get("memo", ""), meta_updated_at=m.get("updated_at")))
    err = last_error["done"]
    return {"fetched_at": cache.get("fetched_at"), "source_ok": err is None, "error": err, "issues": issues}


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
        refresh_board()
        cache = read_json(path, {"fetched_at": None, "issues": []})
    err = last_error["board"]
    ok = err is None
    with lock:
        state = read_json(STATE_FILE, {})
    if not isinstance(state, dict):
        state = {}
    issues = []
    for i in cache.get("issues", []):
        m = state.get(i["key"], {})
        issues.append(dict(i, server=m.get("server", ""), progress=m.get("progress", ""),
                           memo=m.get("memo", ""), meta_updated_at=m.get("updated_at")))
    return {"fetched_at": cache.get("fetched_at"), "source_ok": ok, "error": err,
            "columns": COLUMNS, "issues": issues}


# ---------- PRs ----------
def fetch_pr_list(q):
    out = run(["gh", "api", "graphql", "-f", "query=" + GQL, "-F", "q=" + q])
    nodes = json.loads(out)["data"]["search"]["nodes"]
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
        })
    return prs


def refresh_prs():
    path = os.path.join(CACHE, "prs.json")
    try:
        c = {"fetched_at": now()}
        for name, q in PR_QUERIES.items():
            c[name] = fetch_pr_list(q)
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
        refresh_prs()
        cache = read_json(path, {})
    err = last_error["prs"]
    ok = err is None
    return {"fetched_at": cache.get("fetched_at"), "source": "gh", "source_ok": ok, "error": err,
            "pr_dashboard_url": PR_DASH % month,
            "to_review": cache.get("to_review", []), "my_prs": cache.get("my_prs", [])}


# ---------- meta ----------
class StateError(Exception):
    pass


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

def save_meta(key, body):
    if not isinstance(body, dict):
        raise ValueError("body must be a JSON object")
    unknown = set(body) - {"server", "progress", "memo"}
    if unknown:
        raise ValueError("unknown field(s): " + ", ".join(sorted(unknown)))
    for f in ("server", "progress", "memo"):
        if f in body and not isinstance(body[f], str):
            raise ValueError(f + " must be a string")
    if "server" in body and len(body["server"]) > 32:
        raise ValueError("server too long (max 32)")
    if "progress" in body and body["progress"] not in PROGRESS:
        raise ValueError("invalid progress")
    if "memo" in body and len(body["memo"]) > 4000:
        raise ValueError("memo too long (max 4000)")
    with lock:
        state = read_state_strict()
        m = state.get(key, {"server": "", "progress": "", "memo": ""})
        m.update({k: body[k] for k in body})
        m["updated_at"] = now()
        state[key] = m
        atomic_write(STATE_FILE, state)
    return m


# ---------- HTTP ----------
class H(BaseHTTPRequestHandler):
    server_version = "CJBoard/1"

    def log_message(self, fmt, *a):
        pass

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
        if p == "/api/board":
            return self.send_json(200, get_board())
        if p == "/api/done":
            return self.send_json(200, get_done())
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
        except StateError as e:
            return self.send_json(500, {"error": str(e)})
        except (ValueError, UnicodeDecodeError) as e:
            return self.send_json(400, {"error": str(e)})

    def do_POST(self):
        if not self.host_ok():
            return
        if urlparse(self.path).path != "/api/refresh":
            return self.send_json(404, {"error": "not found"})
        try:
            what = (self.body() or {}).get("what", "all")
        except (ValueError, UnicodeDecodeError, AttributeError) as e:
            return self.send_json(400, {"error": str(e)})
        if what not in ("all", "board", "prs", "done"):
            return self.send_json(400, {"error": "what must be all|board|prs|done"})
        res = {}
        threads = []
        if what in ("all", "board"):
            threads.append(threading.Thread(target=lambda: res.__setitem__("board", refresh_board())))
        if what in ("all", "prs"):
            threads.append(threading.Thread(target=lambda: res.__setitem__("prs", refresh_prs())))
        if what in ("all", "done"):
            threads.append(threading.Thread(target=lambda: res.__setitem__("done", refresh_done())))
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
    a = ap.parse_args()
    ALLOWED_HOSTS.update(h.lower() for h in a.allow_host)
    if a.host not in ("0.0.0.0", "::"):
        ALLOWED_HOSTS.add(a.host.lower())
    if a.host not in ("127.0.0.1", "localhost", "::1"):
        print("WARNING: bound to %s without authentication - anyone who can reach it can read/edit the board" % a.host, flush=True)
    os.makedirs(CACHE, exist_ok=True)
    srv = ThreadingHTTPServer((a.host, a.port), H)
    print("CJ Work Board on http://%s:%d" % (a.host, a.port), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
