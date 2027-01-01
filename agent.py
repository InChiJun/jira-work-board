"""Claude background sessions of the autopilot, on the server where they run (`cjboard agent ...`).

start/send/list/read/finish are called by the board over ssh with JSON on stdin and answer JSON.
push/pr/tc-push/run-all are called by the session itself: the only outward actions it may do unasked, each checked here.
"""
import fcntl
import glob
import json
import os
import re
import shutil
import subprocess
import time

HOME = os.path.expanduser("~")
ENGINE = os.path.join(HOME, "workspace/cubrid")
TREES = os.path.join(HOME, "worktrees")
STATE = os.path.join(HOME, ".local/state/cjboard-agent")
RULES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "autopilot.md")
KEY_RE = re.compile(r"^CBRD-\d+$")
SID_RE = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
REPO = "CUBRID/cubrid"
FORK_RE = re.compile(r"[:/]InChiJun/cubrid(\.git)?$")
TC_RE = re.compile(r"[:/]CUBRID/(cubrid-testcases|cubrid-testcases-private-ex)(\.git)?$")
BOARD_MARK = "[보드] "
# Goes with what the user types, so that sessions that read older rules (or were compacted) follow it too. The chat hides it.
STYLE_NOTE = "\n\n<board-note>좁은 웹 대화창에서 읽는다. `cjboard agent rules`의 '대화 답변 쓰는 법'대로 결론부터 짧고 쉬운 말로 답한다. 사용자가 시킨 JIRA·git·GitHub 작업은 직접 실행한다(같은 문서, 2026-12-31에 바뀜).</board-note>"
# git, gh and JIRA are not denied: the user gives such orders in the chat. What a session may do unasked is in autopilot.md.
DENY = ["AskUserQuestion"] \
    + ["Bash(cjboard %s:*)" % x for x in ("auto", "passwd", "agent start", "agent send", "agent stop", "agent finish")]
ALLOW = ["Bash(cjboard %s:*)" % x for x in ("stage", "note", "plan", "issue", "prs", "refresh", "agent rules", "agent push", "agent pr", "agent pr-body",
                                            "agent tc-push", "agent run-all", "agent reviews", "agent reply", "agent seen", "agent ci-comment")]
# Saved by claude and used again on every resume (see fresh_options). Giving them on a resume would open a copy under a new id.
MODE = ["--permission-mode", "auto", "--allowedTools"] + ALLOW + ["--disallowedTools"] + DENY
ME = "InChiJun"
MAX_REPLIES = 3  # per thread: two agents must not talk to each other forever (people post agent-written reviews too)


class AgentError(Exception):
    pass


def env():
    e = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC"))}
    e["PATH"] = os.path.join(HOME, ".local/bin") + ":/usr/local/bin:/usr/bin:/bin:" + e.get("PATH", "")
    return e


def sh(args, cwd=None, timeout=60, check=True):
    p = subprocess.run(args, cwd=cwd, env=env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, universal_newlines=True, timeout=timeout)
    if check and p.returncode != 0:
        raise AgentError("%s: %s" % (" ".join(args[:4]), p.stdout.strip()[-400:]))
    return p.stdout


def need_key(key):
    if not KEY_RE.match(key or ""):
        raise AgentError("invalid issue key: %s" % key)
    return key


# ---------- sessions ----------
def agents():
    out = sh(["claude", "agents", "--json", "--all"], cwd=HOME)
    return [x for x in json.loads(out[out.index("["):]) if x.get("sessionId")]


def find(sid):
    return next((x for x in agents() if x["sessionId"] == sid), None)


def attached(short):
    return subprocess.run(["pgrep", "-u", str(os.getuid()), "-f", r"claude attach %s" % short],
                          stdout=subprocess.DEVNULL).returncode == 0


def owner_of(key):
    """Who works on an issue on this server: ours (autopilot), taken (a folder or branch of the user), or ""."""
    if record(key).get("tree"):
        return "ours"
    kre = re.compile(r"(?<![A-Z])%s(?!\d)" % re.escape(key))
    names = sh(["git", "-C", ENGINE, "branch", "--format=%(refname:short)"]).split() + \
        (os.listdir(TREES) if os.path.isdir(TREES) else [])
    return "taken" if any(kre.search(n) for n in names) else ""


def op_list(b):
    du = shutil.disk_usage(HOME)
    return {"free_gb": du.free // 2 ** 30, "issues": {k: owner_of(need_key(k)) for k in b.get("keys") or []}, "agents": [
        {"sid": x["sessionId"], "id": x.get("id"), "alive": bool(x.get("pid")), "status": x.get("status") or "",
         "waiting_for": x.get("waitingFor") or "", "attached": bool(x.get("pid")) and attached(x.get("id") or "-")}
        for x in agents() if x.get("kind") == "background" and x["sessionId"] in set(b.get("sids") or [])]}


def stop(x):
    """Stop a background session and wait until it is really gone: resuming earlier starts a second copy."""
    sh(["claude", "stop", x["id"]], cwd=HOME, check=False)
    for _ in range(60):
        cur = find(x["sessionId"])
        if not (cur and cur.get("pid")) and not (x.get("pid") and os.path.exists("/proc/%d" % x["pid"])):
            time.sleep(1)
            return
        time.sleep(0.5)
    raise AgentError("the session did not stop")


class Lock(object):
    def __init__(self, name):
        os.makedirs(STATE, exist_ok=True)
        self.f = open(os.path.join(STATE, name + ".lock"), "a")

    def __enter__(self):
        fcntl.flock(self.f, fcntl.LOCK_EX)

    def __exit__(self, *a):
        self.f.close()


def record(key, obj=None):
    path = os.path.join(STATE, key + ".json")
    if obj is None:
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f)
    os.replace(path + ".tmp", path)
    return obj


def op_start(b):
    key = need_key(b.get("key"))
    tree = os.path.join(TREES, key)
    with Lock(key):
        rec = record(key)
        if rec.get("sid"):
            return rec  # the board asked again after losing the answer
        if not rec.get("tree"):
            if os.path.exists(tree):
                raise AgentError("%s 가 이미 있습니다. 직접 만든 작업 폴더라 건드리지 않았습니다" % tree)
            if sh(["git", "-C", ENGINE, "branch", "--list", key]).strip():
                raise AgentError("%s 브랜치가 이미 있습니다. 직접 하던 작업으로 보고 시작하지 않았습니다" % key)
            os.makedirs(TREES, exist_ok=True)
            sh(["git", "-C", ENGINE, "fetch", "-q", "upstream", "develop"], timeout=300)
            record(key, {"tree": tree})
        if not os.path.exists(os.path.join(tree, ".git")):
            sh(["git", "-C", ENGINE, "worktree", "add", "-q", "--no-track", "-b", key, tree, "upstream/develop"], timeout=300)
        x = next((x for x in agents() if x.get("cwd") == tree and x.get("kind") == "background"), None)
        if x:  # started before, but the answer was lost
            return record(key, {"tree": tree, "sid": x["sessionId"], "id": x["id"], "approval": True})
        out = sh(["claude", "--bg", "-n", key + " 자동", *MODE, "--", b["text"]], cwd=tree, timeout=120)
        m = re.search(r"backgrounded \S+ ([0-9a-f]+)", out)
        x = next((x for x in agents() if m and x.get("id") == m.group(1)), None)
        if not x:
            raise AgentError("세션이 열리지 않았습니다: " + out.strip()[-300:])
        return record(key, {"tree": tree, "sid": x["sessionId"], "id": x["id"], "approval": True})


def fresh_options(x):
    """Give a stopped session that was started with older permission options the present ones."""
    path = os.path.join(HOME, ".claude/jobs", x["id"], "state.json")
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        old = st["respawnFlags"]
        new = old[:old.index("--permission-mode")] + MODE
        if "--disallowedTools" not in old or new == old:
            return
        st["respawnFlags"] = new
        with open(path + ".cjboard", "w", encoding="utf-8") as f:
            json.dump(st, f)
        shutil.copymode(path, path + ".cjboard")
        os.replace(path + ".cjboard", path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass  # not stored like this any more: the session goes on with its old options


def op_send(b):
    """Deliver messages [{id, text}] as one turn. {"sent": false} when the session is busy and `interrupt` is not set.
    Delivered ids are remembered here, so a repeat after a lost answer is not delivered again."""
    sid = b.get("sid") or ""
    if not SID_RE.match(sid) or not b.get("messages"):
        raise AgentError("sid and messages required")
    with Lock(sid):
        got = record(sid).get("got") or []
        new = [m for m in b["messages"] if m["id"] not in got]
        if not new:
            return {"sent": True}
        text = "\n\n".join(m["text"] for m in new)
        if not text.startswith("/") and any(not m["text"].startswith(BOARD_MARK) for m in new):
            text += STYLE_NOTE
        for _ in range(3):
            x = find(sid)
            if x and x.get("pid"):
                if x.get("status") == "busy" and not b.get("interrupt"):
                    return {"sent": False}
                stop(x)
            if x:
                fresh_options(x)
            out = sh(["claude", "--bg", "--resume", sid, "--", text], cwd=b.get("tree") or HOME, timeout=120)
            m = re.search(r"started a copy as ([0-9a-f]+)", out)
            if not m:
                if "backgrounded" not in out and "woke session" not in out:
                    raise AgentError("메시지를 전달하지 못했습니다: " + out.strip()[-300:])
                record(sid, {"got": (got + [m["id"] for m in new])[-300:]})
                return {"sent": True}
            sh(["claude", "stop", m.group(1)], cwd=HOME, check=False)
            sh(["claude", "rm", m.group(1)], cwd=HOME, check=False)
            time.sleep(2)
        raise AgentError("세션이 완전히 멈추지 않아 메시지를 전달하지 못했습니다")


def op_stop(b):
    x = find(b.get("sid") or "")
    if x and x.get("pid"):
        with Lock(x["sessionId"]):
            stop(x)
    return {"ok": True}


def op_finish(b):
    """After the merge: stop the session and free its build output. Sources and the conversation stay."""
    op_stop(b)
    tree, freed = record(need_key(b.get("key"))).get("tree"), 0
    if tree and os.path.dirname(tree) == TREES:
        for d in glob.glob(os.path.join(tree, "build*")) + [tree + "-install"]:
            tracked = d.startswith(tree + "/") and sh(["git", "-C", tree, "ls-files", "--", d], check=False).strip()
            if os.path.isdir(d) and not os.path.islink(d) and not tracked:
                shutil.rmtree(d, ignore_errors=True)
                freed += 1
    return {"ok": True, "removed": freed}


# ---------- transcript ----------
def parse_line(d):
    """Transcript entry -> chat messages [{role: user|board|agent|tool, text, at}]"""
    if d.get("isMeta") or d.get("isSidechain") or d.get("isCompactSummary") or d.get("type") not in ("user", "assistant"):
        return []
    c, at, out = (d.get("message") or {}).get("content"), d.get("timestamp"), []
    for x in [{"type": "text", "text": c}] if isinstance(c, str) else c if isinstance(c, list) else []:
        if x.get("type") == "text":
            t = re.sub(r"<(system-reminder|board-note)>.*?</\1>", "", x.get("text") or "", flags=re.S).strip()
            if not t or t == "No response requested." or (d["type"] == "user" and t.startswith("<")):
                continue
            role = "agent" if d["type"] == "assistant" else "board" if t.startswith(BOARD_MARK) else "user"
            out.append({"role": role, "text": t[len(BOARD_MARK):] if role == "board" else t, "at": at})
        elif x.get("type") == "tool_use":
            i = x.get("input") or {}
            what = i.get("description") or i.get("file_path") or i.get("pattern") or i.get("command") or i.get("skill") or ""
            out.append({"role": "tool", "text": ("%s %s" % (x.get("name"), what)).strip()[:160], "at": at})
    return out


def transcript(sid):
    paths = glob.glob(os.path.join(HOME, ".claude/projects/*/%s.jsonl" % sid))
    return max(paths, key=os.path.getmtime) if paths else None


def user_spoke(path):
    """Whether the user has written anything in the session. Without it the plan cannot have been approved."""
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                if any(m["role"] == "user" for m in parse_line(json.loads(line))):
                    return True
            except (ValueError, AttributeError):
                pass
    return False


def op_read(b):
    sid, off = b.get("sid") or "", max(0, int(b.get("offset") or 0))
    if not SID_RE.match(sid):
        raise AgentError("bad session id")
    path = transcript(sid)
    if not path:
        return {"offset": 0, "messages": []}
    msgs = []
    with open(path, "rb") as f:
        if os.path.getsize(path) < off:
            off = 0
        f.seek(off)
        data = f.read()
    end = data.rfind(b"\n") + 1
    for line in data[:end].splitlines():
        try:
            msgs += parse_line(json.loads(line.decode("utf-8")))
        except (ValueError, AttributeError):
            pass
    return {"offset": off + end, "messages": msgs[-300:]}


# ---------- actions of the session ----------
def git(cwd, *a, **kw):
    return sh(["git", "-C", cwd] + list(a), **kw).strip()


def my_pr(key, state="open"):
    prs = json.loads(sh(["gh", "pr", "list", "-R", REPO, "--author", "@me", "--head", key, "--state", state,
                         "--json", "number,url,isDraft"]))
    return prs[0] if prs else None


def own_tree(key):
    rec = record(need_key(key))
    if not rec.get("sid"):
        raise AgentError("%s is not an autopilot issue on this server" % key)
    return rec["tree"]


def act_push(a):
    tree = own_tree(a.key)
    rec = record(a.key)
    if rec.get("approval"):  # not set for issues started before this rule
        path = transcript(rec["sid"])
        if not path or not user_spoke(path):
            raise AgentError("the user has not approved the plan yet: report it and ask (cjboard agent rules)")
    if git(tree, "rev-parse", "--abbrev-ref", "HEAD") != a.key:
        raise AgentError("the worktree must be on branch " + a.key)
    if not FORK_RE.search(git(tree, "remote", "get-url", "--push", "origin")):
        raise AgentError("origin is not the InChiJun/cubrid fork")
    if not git(tree, "rev-list", "-1", "upstream/develop..HEAD"):
        raise AgentError("no commit to push")
    sh(["git", "-C", tree, "push", "origin", "refs/heads/%s:refs/heads/%s" % (a.key, a.key)], timeout=300)
    return "%s push: %s" % (a.key, git(tree, "log", "-1", "--format=%h %s"))


def act_pr(a):
    own_tree(a.key)
    pr = my_pr(a.key)
    if pr:
        raise AgentError("PR already open: " + pr["url"])
    if not (a.title or "").startswith("[%s] " % a.key):
        raise AgentError("title must start with [%s]" % a.key)
    if not a.body_file or not os.path.getsize(a.body_file):
        raise AgentError("--body-file required")
    out = sh(["gh", "pr", "create", "-R", REPO, "--base", "develop", "--head", "InChiJun:" + a.key, "--draft",
              "--title", a.title, "--body-file", a.body_file], timeout=120)
    return "PR 올림 (draft) " + out.strip().splitlines()[-1]


def act_pr_body(a):
    """Replace the description of the own open engine PR. Title, reviewers and draft state stay."""
    own_tree(a.key)
    pr = my_pr(a.key)
    if not pr:
        raise AgentError("no open engine PR for " + a.key)
    body = read_body(a)
    if a.key not in body:
        raise AgentError("the description must name " + a.key)
    sh(["gh", "pr", "edit", str(pr["number"]), "-R", REPO, "--body-file", a.body_file], timeout=120)
    return "PR 설명 수정 " + pr["url"]


TC_REPOS = ("CUBRID/cubrid-testcases", "CUBRID/cubrid-testcases-private-ex")
TC_WAIT = 80  # seconds; with the push itself this stays below the 2 minutes a session's command may take


def tc_pr_missing(key, number, repos, wait=0):
    """None when the bot has opened the TC PRs of the engine PR, else what to do about it.
    The bot (TC Branch Sync) creates the branch, clones for 1-2 minutes, pushes an empty commit and only then opens the TC PR.
    A push in between makes its push fail (stale info) and no TC PR is opened, so the branch alone does not mean ready."""
    end = time.time() + wait
    while True:
        # the run first: when it is completed, the list that follows is final
        runs = json.loads(sh(["gh", "api", "-X", "GET", "repos/%s/actions/workflows/tc-branch-sync.yml/runs" % REPO,
                              "-f", "branch=" + key, "-f", "event=pull_request_target", "-f", "per_page=1"]))["workflow_runs"]
        left = [r for r in repos if not json.loads(sh(["gh", "pr", "list", "-R", r, "--head", "tc/pr-%d" % number,
                                                       "--state", "open", "--json", "number"]))]
        if not left:
            return None
        names = ", ".join(r.split("/")[1] for r in left)
        if runs and runs[0]["status"] == "completed":
            if runs[0]["conclusion"] == "success":
                return "no open TC PR tc/pr-%d in %s" % (number, names)
            return ("the bot failed to open the TC PR in %s. Run `gh run rerun %d --failed -R %s`, then this command again"
                    % (names, runs[0]["id"], REPO))
        if time.time() >= end:
            return "the bot is still opening the TC PR in %s (1-3 minutes). Nothing was done: run this command again in a minute" % names
        time.sleep(10)


def act_tc_push(a):
    own_tree(a.key)
    pr = my_pr(a.key) or my_pr(a.key, "merged")  # the TC PR may still be in review after the engine merge
    if not pr:
        raise AgentError("no engine PR for " + a.key)
    top = git(os.getcwd(), "rev-parse", "--show-toplevel")
    m = TC_RE.search(git(top, "remote", "get-url", "--push", "origin"))
    if not m:
        raise AgentError("run this inside a worktree of cubrid-testcases or cubrid-testcases-private-ex")
    branch = "tc/pr-%d" % pr["number"]
    missing = tc_pr_missing(a.key, pr["number"], ["CUBRID/" + m.group(1)], TC_WAIT)
    if missing:
        raise AgentError(missing)
    git(top, "fetch", "-q", "origin", branch, timeout=300)
    if git(top, "merge-base", "HEAD", "FETCH_HEAD") != git(top, "rev-parse", "FETCH_HEAD"):
        raise AgentError("HEAD must be built on top of origin/%s: git fetch origin %s && git rebase FETCH_HEAD" % (branch, branch))
    sh(["git", "-C", top, "push", "origin", "HEAD:refs/heads/" + branch], timeout=300)
    return "TC push: %s %s" % (m.group(1), git(top, "log", "-1", "--format=%h %s"))


def act_run_all(a):
    own_tree(a.key)
    pr = my_pr(a.key)
    if not pr:
        raise AgentError("no open engine PR for " + a.key)
    last = os.path.join(STATE, a.key + ".run")
    if os.path.exists(last) and time.time() - os.path.getmtime(last) < 900:
        raise AgentError("/run all was posted less than 15 minutes ago")
    missing = tc_pr_missing(a.key, pr["number"], TC_REPOS)
    if missing and not missing.startswith("no open"):  # a TC PR closed by hand does not stop a run
        raise AgentError(missing)
    sh(["gh", "pr", "comment", str(pr["number"]), "-R", REPO, "--body", "/run all"])
    open(last, "w").close()
    return "CI 실행 (/run all) " + pr["url"]


TALK_Q = """query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){pullRequest(number:$n){state headRefOid
comments(last:100){nodes{databaseId author{login __typename} createdAt url body}}
reviews(last:60){nodes{databaseId author{login __typename} state submittedAt url body}}
reviewThreads(last:100){nodes{isResolved isOutdated path line comments(first:60){nodes{databaseId author{login __typename} createdAt url body}}}}
commits(last:1){nodes{commit{statusCheckRollup{contexts(first:100){nodes{... on StatusContext{context state createdAt}}}}}}}}}}"""


def talk(repo, number):
    owner, name = repo.split("/")
    d = json.loads(sh(["gh", "api", "graphql", "-f", "query=" + TALK_Q, "-F", "o=" + owner, "-F", "r=" + name, "-F", "n=%d" % number]))
    return d["data"]["repository"]["pullRequest"]


def my_talks(key):
    """[(repo, number, talk)] of the engine PR (open, or merged last) and its TC PRs that carry a change"""
    prs = json.loads(sh(["gh", "pr", "list", "-R", REPO, "--author", "@me", "--head", key, "--state", "all", "--json", "number,state"]))
    prs = [p for p in prs if p["state"] == "OPEN"] or [p for p in prs if p["state"] == "MERGED"][:1]
    if not prs:
        raise AgentError("no engine PR for " + key)
    n, found = prs[0]["number"], [(REPO, prs[0]["number"])]
    for repo in TC_REPOS:
        for t in json.loads(sh(["gh", "pr", "list", "-R", repo, "--head", "tc/pr-%d" % n, "--state", "all", "--json", "number,state,changedFiles"])):
            if t["changedFiles"] and t["state"] != "CLOSED":
                found.append((repo, t["number"]))
    return [(repo, num, talk(repo, num)) for repo, num in found]


def who(x):
    return (x.get("author") or {}).get("login") or "ghost"


def is_bot(x):
    return (x.get("author") or {}).get("__typename") == "Bot"


def open_items(repo, number, t, rec):
    """What others said on a PR and I have not answered: [{id, mark, kind, by, at, where, url, texts, mine}].
    rec: `answered` = marks answered or seen, `posted` = ids of the comments posted by act_reply."""
    answered, posted = rec.get("answered") or [], rec.get("posted") or []
    name, out = repo.split("/")[1], []

    def add(kind, first, x, where, texts, mine=0):
        i = "%s:%s:%d" % (name, kind, first)
        out.append({"id": i, "mark": "%s@%d" % (i, x["databaseId"]), "kind": kind, "repo": repo, "number": number, "by": who(x),
                    "at": x.get("createdAt") or x.get("submittedAt") or "", "where": where, "url": x.get("url") or "",
                    "texts": texts, "mine": mine})
    for th in t["reviewThreads"]["nodes"]:
        cs = th["comments"]["nodes"]
        if cs and not th["isResolved"] and who(cs[-1]) != ME:
            add("thread", cs[0]["databaseId"], cs[-1], "%s:%s%s" % (th["path"], th["line"] or "?", " (지난 코드)" if th["isOutdated"] else ""),
                ["%s: %s" % (who(c), c["body"]) for c in cs], sum(1 for c in cs if who(c) == ME))

    def later(x):  # what the user wrote by hand on the PR after that
        return [c["body"] for c in t["comments"]["nodes"] if who(c) == ME and c["databaseId"] not in posted
                and c["createdAt"] > (x.get("createdAt") or x.get("submittedAt") or "") and not c["body"].strip().startswith("/")]
    for kind, nodes in (("review", t["reviews"]["nodes"]), ("comment", t["comments"]["nodes"])):
        for x in nodes:
            body = (x.get("body") or "").strip()
            if body and who(x) != ME and not is_bot(x) and not body.startswith("/"):
                after = later(x)
                if any(re.search(r"@%s(?![\w-])" % re.escape(who(x)), b, re.I) for b in after):
                    continue  # answered by hand
                add(kind, x["databaseId"], x, x.get("state") or "PR 코멘트",
                    [body] + ["(사용자가 그 뒤에 직접 쓴 코멘트. 이미 답한 것인지 확인) " + b for b in after])
    return [i for i in out if i["mark"] not in answered]


def act_reviews(a):
    own_tree(a.key)
    rec = record(a.key)
    items = [i for repo, n, t in my_talks(a.key) for i in open_items(repo, n, t, rec)]
    if not items:
        return "답하지 않은 리뷰나 코멘트가 없습니다"
    return "\n\n".join("### %s\n%s #%d · %s · %s · %s\n%s\n\n%s" % (
        i["id"], i["repo"], i["number"], i["by"], i["where"], i["at"], i["url"], "\n---\n".join(i["texts"])) for i in items)


def read_body(a, allowed=()):
    """Text to post. No ChatOps command, and nobody is called but the person being answered."""
    try:
        with open(a.body_file or "", encoding="utf-8") as f:
            body = f.read().strip()
    except OSError:
        body = ""
    if not body or len(body) > 20000:
        raise AgentError("--body-file with 1-20000 characters required")
    if re.search(r"^\s*/\w", body, re.M):
        raise AgentError("a line must not start with a /command")
    plain = re.sub(r"```.*?```|`[^`\n]*`", "", body, flags=re.S)
    extra = {m.lower() for m in re.findall(r"(?<![\w@/.])@([A-Za-z0-9][\w-]*)", plain)} - {x.lower() for x in allowed}
    if extra:
        raise AgentError("do not mention: " + ", ".join(sorted(extra)) + " (put code such as @x in backticks)")
    return body


def find_item(a):
    rec = record(a.key)
    item = next((i for repo, n, t in my_talks(a.key) for i in open_items(repo, n, t, rec) if i["id"] == a.to), None)
    if not item:
        raise AgentError("not an open item (see `cjboard agent reviews %s`): %s" % (a.key, a.to))
    return item


def answered(key, item, posted=()):
    rec = record(key)
    record(key, dict(rec, answered=((rec.get("answered") or []) + [item["mark"]])[-300:],
                     posted=((rec.get("posted") or []) + list(posted))[-300:]))


def act_seen(a):
    """Take an item that needs no answer (thanks, LGTM) off the list; a new comment in the thread brings it back."""
    own_tree(a.key)
    with Lock(a.key + ".reply"):
        answered(a.key, find_item(a))
    return "답글 필요 없음으로 표시: " + a.to


def act_reply(a):
    """Answer one item of `agent reviews`: in its thread, or as a PR comment for a review body or a plain comment."""
    own_tree(a.key)
    with Lock(a.key + ".reply"):
        item = find_item(a)
        if item["mine"] >= MAX_REPLIES:
            raise AgentError("already answered %d times in this thread: ask the user" % item["mine"])
        body = read_body(a, [item["by"]])
        if item["kind"] == "thread":
            path = "repos/%s/pulls/%d/comments/%s/replies" % (item["repo"], item["number"], item["id"].rsplit(":", 1)[1])
        else:
            path = "repos/%s/issues/%d/comments" % (item["repo"], item["number"])
            if "@" + item["by"].lower() not in body.lower():
                body = "@%s %s" % (item["by"], body)
        r = json.loads(sh(["gh", "api", "-X", "POST", path, "-f", "body=" + body]))
        answered(a.key, item, [r["id"]])
    return "리뷰 답글 (%s) %s" % (item["by"], r["html_url"])


def act_ci_comment(a):
    """Say on the engine PR why the failures of the last run are not caused by it. Once per run."""
    own_tree(a.key)
    pr = my_pr(a.key)
    if not pr:
        raise AgentError("no open engine PR for " + a.key)
    body = read_body(a)
    with Lock(a.key + ".reply"):
        t = talk(REPO, pr["number"])
        commit = t["commits"]["nodes"][0]["commit"]
        gha = [x for x in ((commit.get("statusCheckRollup") or {}).get("contexts") or {}).get("nodes") or []
               if (x.get("context") or "").startswith("gha-ci")]
        states = {x["state"] for x in gha}
        if states & {"PENDING", "EXPECTED"} or not states & {"FAILURE", "ERROR"}:
            raise AgentError("the last run is unfinished or has no failure")
        at = max(x["createdAt"] for x in gha)
        if any((c.get("body") or "").strip().startswith("/run") and c["createdAt"] > at for c in t["comments"]["nodes"]):
            raise AgentError("a newer /run has not reported yet")
        run = "%s:%s" % (t["headRefOid"][:12], at)
        if record(a.key).get("ci_said") == run:
            raise AgentError("already said for this run")
        url = json.loads(sh(["gh", "api", "-X", "POST", "repos/%s/issues/%d/comments" % (REPO, pr["number"]), "-f", "body=" + body]))
        rec = record(a.key)
        record(a.key, dict(rec, ci_said=run, posted=((rec.get("posted") or []) + [url["id"]])[-300:]))
    return "CI 판정 코멘트 " + url["html_url"]


OPS = {"list": op_list, "start": op_start, "send": op_send, "stop": op_stop, "finish": op_finish, "read": op_read}
ACTS = {"push": act_push, "pr": act_pr, "pr-body": act_pr_body, "tc-push": act_tc_push, "run-all": act_run_all,
        "reviews": act_reviews, "reply": act_reply, "seen": act_seen, "ci-comment": act_ci_comment}
