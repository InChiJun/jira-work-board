"""Decisions of the autopilot. Run: python3 test_autopilot.py"""
import json
import os
import shutil
import tempfile
import agent
import autopilot as ap

bad = []


def eq(name, got, want):
    if got != want:
        bad.append(name)
        print("FAIL %s: want %r got %r" % (name, want, got))


def sig(st, pr=None, sent=(), idle=0):
    d = ap.directive(dict({"stage": "", "ci": "", "todo": ""}, **st), pr, {"sent": list(sent)}, idle)
    return d and d[0]


def issue(key, col="ANALYSIS"):
    return {"key": key, "column": col}


PR = {"head": "abcdef0123456789", "gha_latest_at": "T1", "reviews": [], "tcs": []}


def rev(state, at, comments=0):
    return {"by": "a", "state": state, "at": at, "comments": comments}


eq("takes analysis only", ap.wanted([issue("CBRD-1"), issue("CBRD-2", "DEVELOP"), issue("APIS-3")], {}, set()), ["CBRD-1"])
eq("known or worked on by hand", ap.wanted([issue("CBRD-1"), issue("CBRD-2")], {"CBRD-1": {}}, {"CBRD-2"}), [])
jobs = {"A": {"host": "chijun1"}, "B": {"host": "chijun2"}}
eq("host with least issues, then sessions", ap.choose_host(jobs, ["A", "B"], [{"host": "chijun3"}], ["chijun1", "chijun2", "chijun3", "chijun4"]), "chijun4")
eq("only reachable hosts", ap.choose_host(jobs, ["A"], [], ["chijun1"]), "chijun1")
eq("no host", ap.choose_host(jobs, [], [], []), None)
eq("review frees the slot", ap.takes_slot({"state": "running"}, "pr_review"), False)
eq("new job holds a slot", ap.takes_slot({"state": "starting"}, ""), True)

eq("CI running: leave it alone", sig({"stage": "tc_push", "ci": "running"}, PR, idle=9999), None)
eq("CI failed", sig({"stage": "tc_push", "ci": "fail", "todo": "judge_ci"}, PR), "ci:abcdef012345:T1")
eq("CI failed, told already", sig({"stage": "tc_push", "ci": "fail", "todo": "judge_ci"}, PR, ["ci:abcdef012345:T1"]), None)
eq("review ready: wait for the user", sig({"stage": "review_ready", "ci": "ok"}, PR, idle=9999), None)
eq("waiting for reviewers", sig({"stage": "pr_review", "ci": "ok"}, PR, idle=9999), None)
eq("plain approval", sig({"stage": "pr_review", "ci": "ok"}, dict(PR, reviews=[rev("APPROVED", "T2")])), None)
eq("review comments", sig({"stage": "pr_review", "ci": "ok"}, dict(PR, reviews=[rev("APPROVED", "T2"), rev("COMMENTED", "T3", 2)])), "review:T3")
eq("force draft", sig({"stage": "review_done", "ci": "fail", "todo": "force_draft"}, PR), "force:abcdef012345")
eq("run all after review", sig({"stage": "review_done", "ci": "none", "todo": "run_all"}, PR), "run:done:abcdef012345:")
eq("short pause is no stall", sig({"stage": "implement"}, idle=60), None)
eq("stall", sig({"stage": "implement"}, idle=1000), "stall:implement:0")
eq("second nudge", sig({"stage": "implement"}, sent=["stall:implement:0"], idle=1000), "stall:implement:1")
eq("then the user", sig({"stage": "implement"}, sent=["stall:implement:0", "stall:implement:1"], idle=1000), "stuck:implement")


seen = ["review:T3"]
eq("older review is not new", sig({"stage": "merged", "ci": ""}, dict(PR, reviews=[rev("COMMENTED", "T2")]), seen), None)
UP = {"chijun1": {"issues": {"K": ""}}, "chijun2": {"issues": {"K": ""}}}
SES = [{"host": "chijun1"}]
eq("place: least loaded", ap.place("K", {}, {}, [], SES, UP), ("chijun2", ""))
eq("place: back to the server that has it", ap.place("K", {"host": "chijun1"}, {}, [], SES, dict(UP, chijun1={"issues": {"K": "ours"}})), ("chijun1", ""))
eq("place: its server is away", ap.place("K", {"host": "chijun3"}, {}, [], SES, UP), ("", ""))
eq("place: the user's own work", ap.place("K", {}, {}, [], SES, dict(UP, chijun1={"issues": {"K": "taken"}}))[0], "")


def lines(typ, content, **kw):
    return [(m["role"], m["text"]) for m in agent.parse_line(dict({"type": typ, "timestamp": "t", "message": {"content": content}}, **kw))]


eq("user text", lines("user", "B로 해"), [("user", "B로 해")])
eq("board text", lines("user", [{"type": "text", "text": "[보드] 이어서"}]), [("board", "이어서")])
eq("notifications hidden", lines("user", "<task-notification>x</task-notification>"), [])
eq("tool results hidden", lines("user", [{"type": "tool_result", "content": "x"}]), [])
eq("subagent hidden", lines("assistant", [{"type": "text", "text": "x"}], isSidechain=True), [])
eq("tool line", lines("assistant", [{"type": "tool_use", "name": "Bash", "input": {"command": "ls", "description": "List"}}]), [("tool", "Bash List")])
eq("resume filler hidden", lines("assistant", [{"type": "text", "text": "No response requested."}]), [])
eq("compaction summary hidden", lines("user", "This session is being continued", isCompactSummary=True), [])


def sent(*texts):
    """What op_send hands to `claude` for these messages"""
    got, keep = [], (agent.sh, agent.find, agent.record, agent.Lock)
    agent.sh = lambda args, **kw: got.append(args[-1]) or "backgrounded x"
    agent.find, agent.record, agent.Lock = lambda sid: None, lambda *x: {}, lambda k: open(os.devnull)
    try:
        agent.op_send({"sid": "0" * 8 + "-0000-0000-0000-" + "0" * 12, "messages": [{"id": str(i), "text": t} for i, t in enumerate(texts)]})
    finally:
        agent.sh, agent.find, agent.record, agent.Lock = keep
    return got[0]


eq("style note goes with the user's words", sent("B로 해"), "B로 해" + agent.STYLE_NOTE)
eq("style note hidden in the chat", lines("user", sent("B로 해")), [("user", "B로 해")])
eq("no style note on board messages and slash commands", (sent("[보드] 이어서"), sent("/compact")), ("[보드] 이어서", "/compact"))


def freshened(flags):
    home, agent.HOME = agent.HOME, tempfile.mkdtemp()
    try:
        d = os.path.join(agent.HOME, ".claude/jobs/ab")
        os.makedirs(d)
        with open(d + "/state.json", "w") as f:
            json.dump({"respawnFlags": flags, "x": 1}, f)
        agent.fresh_options({"id": "ab"})
        agent.fresh_options({"id": "none"})
        with open(d + "/state.json") as f:
            return json.load(f)
    finally:
        shutil.rmtree(agent.HOME)
        agent.HOME = home


eq("old options replaced", freshened(["-n", "t", "--permission-mode", "auto", "--allowedTools", "a", "--disallowedTools", "Bash(git push:*)"]),
   {"respawnFlags": ["-n", "t"] + agent.MODE, "x": 1})
eq("not a session of ours", freshened(["-n", "t", "--permission-mode", "plan"])["respawnFlags"], ["-n", "t", "--permission-mode", "plan"])
eq("git and gh are open", [x for x in agent.DENY if "git" in x or "gh " in x], [])
eq("analysis nudge asks for the approval", "승인 전에는" in ap.directive({"stage": "analysis", "ci": "", "todo": ""}, None, {}, 1000)[1], True)
eq("fork url", [bool(agent.FORK_RE.search(u)) for u in ("git@github.com:InChiJun/cubrid.git", "https://github.com/CUBRID/cubrid.git")], [True, False])

# ---------- the whole loop, with the servers faked ----------
import time  # noqa: E402
import server as board  # noqa: E402

tmp = tempfile.mkdtemp()
board.set_data_dir(tmp)
board.log = lambda m: None
ap.init(board)
K, SID = "CBRD-1", "s-1"
world = {"status": "idle", "log": [], "issues": {}, "fail": None}


def fake(host, op, body, timeout=60):
    if op == "list":
        return {"free_gb": 90, "issues": {k: world["issues"].get((host, k), "") for k in body["keys"]},
                "agents": [{"sid": s, "alive": True, "status": world["status"], "attached": False} for s in body["sids"]]}
    world["log"].append((op, host, [m["id"] for m in body.get("messages", [])]))
    if world["fail"]:
        raise ap.RemoteError(world["fail"])
    return {"sid": SID, "id": "s", "tree": "/t", "sent": True, "ok": True}


ap.remote = fake
ap.threading.Thread = lambda target, args=(), daemon=None: type("T", (), {"start": lambda s: target(*args), "join": lambda s: None})()


def put(name, d):
    os.makedirs(board.CACHE, exist_ok=True)
    with open(os.path.join(board.CACHE, name), "w") as f:
        json.dump(d, f)


def prs(mine=(), merged=(), tcs=()):
    put("prs.json", {"my_prs": list(mine), "merged": list(merged), "merged_tcs": {"7": list(tcs)}})


def job():
    return ap.load()["jobs"].get(K)


def ticks(n=1):
    world["log"] = []
    for _ in range(n):
        ap.tick()
    return [(x[0], x[2]) if x[2] else x[0] for x in world["log"]]


ENG = {"number": 7, "repo": board.ENGINE_REPO, "jira_key": K, "author": board.GH_ME, "url": "u7", "title": "t", "head": "h1",
       "draft": True, "reviews": [], "review_requests": [], "tcs": [], "state": "OPEN", "gha": {}, "run_at": None,
       "gha_latest_at": None, "code_at": "2026-12-24T00:00:00Z"}
put("jira.json", {"issues": [dict(issue(K), summary="x"), dict(issue("CBRD-2"), summary="y")]})
prs()
eq("off: nothing", (ticks(), job()), ([], None))
ap.configure({"enabled": True})
prs([dict(ENG, jira_key="CBRD-2")])
ap.configure({"limit": 1})
eq("starts one", ticks(), ["start"])
eq("not the issue with an open PR", sorted(ap.load()["jobs"]), [K])
eq("running", job()["state"], "running")
put("jira.json", {"issues": [dict(issue(K), summary="x")]})
prs([ENG])
ticks(2)
ap.action(K, "say", {"text": "hi"})
world["fail"] = "timeout"
eq("lost answer keeps the message", (ticks(), len(job()["outbox"])), ([("send", ["u1"])], 1))
world["fail"] = None
eq("repeated with the same id", (ticks(), job()["outbox"]), ([("send", ["u1"])], []))
ticks()
ap.job_set(K, asked=True, idle_since=time.time() - 9999)
eq("open question: not nudged", ticks(2), [])
world["status"] = "busy"
ticks()
eq("answered in the terminal", job()["asked"], False)
world["status"] = "idle"
ticks()
ap.job_set(K, idle_since=time.time() - 9999)
eq("stall nudge", ticks(), [("send", ["stall:pr_open:0#1"])])
prs([], [dict(ENG, state="MERGED", merged_at="2026-12-24T03:00:00Z")], [{"changed": 1, "state": "OPEN", "reviews": []}])
eq("TC PR open: not finished", (ticks(2), job()["state"]), ([], "running"))
prs([], [dict(ENG, state="MERGED", merged_at="2026-12-24T03:00:00Z")], [{"changed": 1, "state": "OPEN", "reviews": [rev("COMMENTED", "2026-12-24T04:00:00Z", 1)]}])
eq("TC review after the engine merge", ticks(), [("send", ["review:2026-12-24T04:00:00Z"])])
prs([], [dict(ENG, state="MERGED", merged_at="2026-12-24T03:00:00Z")], [{"changed": 1, "state": "MERGED", "reviews": []}])
eq("all merged: finished", (ticks(2), job()["state"]), (["finish"], "done"))
ap.action(K, "say", {"text": "one more"})
eq("message after the end", ticks(), [("send", ["u2"])])
ap.job_set(K, state="running", pr=7)
prs()
ticks()
ap.job_set(K, gone_since=time.time() - 9999)
eq("PR closed: paused", (ticks(), job()["state"]), ([], "paused"))
eq("stale start does not override a pause", ap.job_set(K, was="queued", state="starting"), False)
ap.change(lambda d: d["jobs"].clear())
put("jira.json", {"issues": [dict(issue(K), summary="x"), dict(issue("CBRD-2"), summary="y")]})
prs()
ap.configure({"limit": 4})
world["issues"] = {("chijun3", K): "ours", ("chijun2", "CBRD-2"): "taken"}
eq("restart: back to its server; the user's work is left alone",
   (ticks(), job()["host"], ap.load()["jobs"]["CBRD-2"]["state"]), (["start"], "chijun3", "error"))

# ---------- JIRA status ----------
M7 = dict(ENG, state="MERGED", merged_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))


def mv(col, stage, mine=(), merged=(), detail="", tcs=None, moved=(), later=0):
    m = ap.jira_move({"column": col}, {"stage": stage, "detail": detail}, {"my_prs": list(mine), "merged": list(merged)},
                     {"7": []} if tcs is None else tcs, moved, time.time() + later)
    return m and m[1]


eq("analysis stays", mv("ANALYSIS", "analysis"), None)
eq("implementation starts", mv("ANALYSIS", "implement"), "DEVELOP")
eq("open PR", mv("CONFIRMED", "tc_push", [ENG]), "DEVELOP")
eq("moved back by hand", mv("ANALYSIS", "implement", moved=["develop"]), None)
eq("already there", mv("DEVELOP", "pr_review", [ENG]), None)
eq("all merged", mv("DEVELOP", "merged", merged=[M7]), "HANDOVER")
eq("TC PR open", mv("DEVELOP", "merged", merged=[M7], detail="TC PR 병합 대기"), None)
eq("TC PRs not read yet", mv("DEVELOP", "merged", merged=[M7], tcs={}), None)
eq("reopened after the merge", mv("ANALYSIS", "merged", merged=[M7]), None)
eq("handed over once", mv("DEVELOP", "merged", merged=[M7], moved=["handover:7"]), None)
eq("old merge", mv("DEVELOP", "merged", merged=[M7], later=8 * 86400), None)
eq("handover and later", [mv(c, "merged", merged=[M7]) for c in ("HANDOVER", "OPEN")], [None, None])

calls, live = [], {"col": "ANALYSIS", "fail": False}


def fake_run(args):
    calls.append(args[4])
    if live["fail"]:
        raise RuntimeError("no such transition")
    live["col"] = "DEVELOP"


def fake_refresh(what, why):
    put("jira.json", {"issues": [dict(issue(K, live["col"]), summary="x", status=live["col"])]})
    return {"ok": True}


board.run, board.refresh = fake_run, fake_refresh
fake_refresh("", "")
prs([ENG])
ap.sync_jira()
eq("switched off: nothing sent", calls, [])
ap.configure({"jira": True})
live["fail"] = True
ap.sync_jira()
ap.sync_jira()
eq("a failure waits before the retry", calls, ["Start Develop"])
ap._move_retry.clear()
live["fail"], calls[:] = False, []
ap.sync_jira()
ap.sync_jira()
eq("sent once", (calls, ap.load()["moved"]), (["Start Develop"], {K: ["develop"]}))
put("jira.json", {"issues": [dict(issue(K), summary="x", status="Analysis")]})
ap.change(lambda d: d["moved"].clear())
calls[:] = []
ap.sync_jira()
eq("the user was faster", calls, [])
eq("told about the other issues", (K in ap.first_prompt("CBRD-9", "z"), K in ap.others(K)), (True, False))


def said(*texts):
    p = os.path.join(tmp, "t.jsonl")
    with open(p, "w") as f:
        for t in texts:
            f.write(json.dumps({"type": "user", "message": {"content": t}}) + "\n")
    return agent.user_spoke(p)


eq("only the board has written", said("[보드] 맡아라", "<task-notification>x</task-notification>", "[보드] 이어서"), False)
eq("the user has written", said("[보드] 맡아라", "응"), True)
agent.own_tree, agent.transcript = lambda k: "/t", lambda sid: os.path.join(tmp, "t.jsonl")
agent.record = lambda k: {"sid": SID, "approval": True}
said("[보드] 맡아라")
try:
    agent.act_push(type("A", (), {"key": K}))
    eq("push before the approval", "allowed", "refused")
except agent.AgentError as e:
    eq("push before the approval", "approved" in str(e), True)

# ---------- reviews and comments ----------
def by(login, typ="User", **k):
    return dict({"author": {"login": login, "__typename": typ}, "createdAt": "2026-12-31T01:00:00Z", "submittedAt": "2026-12-31T01:00:00Z",
                 "state": "COMMENTED", "url": "u", "body": "", "comments": {"totalCount": 0}}, **k)


def said_at(comments=(), reviews=()):
    return board.review_facts({"comments": {"nodes": list(comments)}, "reviews": {"nodes": list(reviews)}})["said_at"]


eq("greptile inline", said_at(reviews=[by("greptile-apps", "Bot", comments={"totalCount": 1})]), "2026-12-31T01:00:00Z")
eq("greptile is no reviewer", board.review_facts({"reviews": {"nodes": [by("greptile-apps", "Bot", comments={"totalCount": 1})]}})["reviews"], [])
eq("person's comment", said_at([by("kim", body="여기는?")]), "2026-12-31T01:00:00Z")
eq("not: bot summary, my words, commands", said_at([by("greptile-apps", "Bot", body="safe"), by(board.GH_ME, body="x"), by("kim", body="/run all")]), None)
P = dict(ENG, said_at="2026-12-31T01:00:00Z", gha_latest_at="t", tcs=[])
RV = {"stage": "pr_review", "ci": "ok", "todo": ""}
eq("bot review wakes", sig(RV, P), "review:2026-12-31T01:00:00Z")
eq("once", sig(RV, P, ["review:2026-12-31T01:00:00Z"]), None)
eq("comment on the TC PR wakes", sig(RV, dict(ENG, tcs=[{"changed": 1, "state": "OPEN", "said_at": "2026-12-31T02:00:00Z"}])), "review:2026-12-31T02:00:00Z")
eq("run all after review fixes", [sig(dict(RV, ci="none", todo="run_all"), ENG, idle=i) for i in (60, 1000)], [None, "run:h1:"])
eq("CI fix left undone", [sig(dict(RV, ci="fail", todo="fix_ci"), ENG, idle=i) for i in (60, 1000)], [None, "fix:h1"])
eq("still undone: the user is told, once", [sig(dict(RV, ci="fail", todo="fix_ci"), ENG, s, 1000) for s in (["fix:h1"], ["fix:h1", "stuck:fix:h1"])], ["stuck:fix:h1"] * 2)
eq("run again after the reviews", sig({"stage": "review_done", "ci": "none", "todo": "run_all"}, ENG, ["run:h1:"]), "run:done:h1:")
eq("approval with words wakes", sig(RV, dict(ENG, reviews=[dict(rev("APPROVED", "2026-12-31T03:00:00Z", 0), body=True)])), "review:2026-12-31T03:00:00Z")


def thread(*cs, **k):
    return dict({"isResolved": False, "isOutdated": False, "path": "a.c", "line": 3,
                 "comments": {"nodes": [dict(c, databaseId=i + 1) for i, c in enumerate(cs)]}}, **k)


me, bot, kim = by("InChiJun", body="고쳤습니다"), by("greptile-apps", "Bot", body="P1"), by("kim", body="왜죠?")
T1 = {"headRefOid": "h" * 40, "reviewThreads": {"nodes": [thread(bot), thread(bot, me), thread(kim, me, kim), thread(kim, isResolved=True)]},
      "reviews": {"nodes": [by("kim", body="", databaseId=5), by("kim", body="전체 의견", databaseId=6)]},
      "comments": {"nodes": [by("greptile-apps", "Bot", body="summary", databaseId=7), dict(me, databaseId=8), by("kim", body="/run all", databaseId=9)]},
      "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"nodes": [{"context": "gha-ci: test_shell", "state": "FAILURE", "createdAt": "t"}, {}]}}}}]}}
eq("open items", [(i["kind"], i["by"], i["mine"]) for i in agent.open_items("CUBRID/cubrid", 7, T1, {})],
   [("thread", "greptile-apps", 0), ("thread", "kim", 1), ("review", "kim", 0)])
eq("answered by hand", len(agent.open_items("CUBRID/cubrid", 7, dict(T1, comments={"nodes": [by("InChiJun", body="@Kim 네", createdAt="2027", databaseId=1)]}), {})), 2)
eq("another person's name", len(agent.open_items("CUBRID/cubrid", 7, dict(T1, comments={"nodes": [by("InChiJun", body="@kimlee 네", createdAt="2027", databaseId=1)]}), {})), 3)
eq("my answer to one item does not hide the other", len(agent.open_items("CUBRID/cubrid", 7, dict(T1, comments={"nodes": [by("InChiJun", body="@kim 네", createdAt="2027", databaseId=1)]}), {"posted": [1]})), 3)
eq("answered review body", len(agent.open_items("CUBRID/cubrid", 7, T1, {"answered": ["cubrid:review:6@6"]})), 2)

store, posts = {"sid": SID, "tree": "/t"}, []
agent.record = lambda k, obj=None: store if obj is None else (store.clear(), store.update(obj)) and store
agent.Lock = lambda k: open(os.devnull)
agent.my_talks, agent.talk = lambda k: [("CUBRID/cubrid", 7, T1)], lambda r, n: T1
agent.my_pr = lambda k: {"number": 7, "url": "u"}
agent.sh = lambda args, **kw: posts.append((args[4], args[6])) or '{"html_url": "U", "id": 99}'


def act(fn, text, to=None):
    p = os.path.join(tmp, "b.md")
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    try:
        return fn(type("A", (), {"key": K, "to": to, "body_file": p}))
    except agent.AgentError as e:
        return "refused: " + str(e)[:14]


eq("reply in the thread", (act(agent.act_reply, "고쳤습니다", "cubrid:thread:1"), posts.pop()), ("리뷰 답글 (greptile-apps) U", ("repos/CUBRID/cubrid/pulls/7/comments/1/replies", "body=고쳤습니다")))
eq("answer to a review body", (act(agent.act_reply, "네", "cubrid:review:6"), posts.pop()), ("리뷰 답글 (kim) U", ("repos/CUBRID/cubrid/issues/7/comments", "body=@kim 네")))
eq("not twice, record kept", (act(agent.act_reply, "네", "cubrid:review:6")[:8], store["sid"], store["answered"][-1], store["posted"]), ("refused:", SID, "cubrid:review:6@6", [99, 99]))
store["answered"] = []
eq("other people and commands", [act(agent.act_reply, t, "cubrid:thread:1")[:8] for t in ("@lee 봐주세요", "네\n/run all", "")], ["refused:"] * 3)
eq("code is no mention", act(agent.act_reply, "`@x`와 a@b.c", "cubrid:thread:1")[:5], "리뷰 답글")
eq("seen", (act(agent.act_seen, "", "cubrid:review:6")[:5], act(agent.act_seen, "", "cubrid:review:6")[:8]), ("답글 필요", "refused:"))
store["answered"] = []
posts[:] = []
eq("CI comment once per run", (act(agent.act_ci_comment, "무관")[:8], act(agent.act_ci_comment, "무관")[:8], len(posts), store["sid"]), ("CI 판정 코멘", "refused:", 1, SID))
posts[:] = []
eq("PR description", (act(agent.act_pr_body, "%s 설명" % K)[:8], len(posts), posts[0][0]), ("PR 설명 수정", 1, "-R"))
eq("PR description: key, empty, mention, command", ([act(agent.act_pr_body, t)[:8] for t in ("설명", "", "%s @lee" % K, "%s\n/run all" % K)], len(posts)), (["refused:"] * 4, 1))
agent.my_pr = lambda k: None
eq("PR description without an open PR", act(agent.act_pr_body, "%s 설명" % K)[:8], "refused:")
T1["reviewThreads"]["nodes"] = [thread(bot, me, bot, me, bot, me, bot)]
eq("no endless talk with a bot", act(agent.act_reply, "네", "cubrid:thread:1")[:8], "refused:")


# a TC push waits for the TC PR of the bot, not only for its branch
def tc_wait(steps, wait=80, op=None):
    """steps: (status, conclusion, TC PR open) per look; -> (answer, seconds waited, git pushes)"""
    clock, seen, pushed = [0], list(steps), []

    def fake_sh(args, **kw):
        step = seen[0]
        if args[1] == "api":
            return json.dumps({"workflow_runs": [{"id": 5, "status": step[0], "conclusion": step[1]}] if step[0] else []})
        if args[1:3] == ["pr", "list"]:
            if len(seen) > 1:
                seen.pop(0)
            return json.dumps([{"number": 1}] if step[2] else [])
        pushed.append(args)
        return ""
    old = agent.sh, agent.git, agent.time, agent.my_pr
    agent.sh = fake_sh
    agent.git = lambda top, *a, **kw: "git@github.com:CUBRID/cubrid-testcases-private-ex.git" if a[0] == "remote" else "x"
    agent.time = type("T", (), {"time": staticmethod(lambda: clock[0]), "sleep": staticmethod(lambda n: clock.__setitem__(0, clock[0] + n))})
    agent.my_pr = lambda k, state="open": {"number": 7, "url": "U"}
    try:
        try:
            r = op(type("A", (), {"key": K})) if op else agent.tc_pr_missing(K, 7, agent.TC_REPOS[:1], wait)
        except agent.AgentError as e:
            r = "refused: %s" % e
        return r, clock[0], len(pushed)
    finally:
        agent.sh, agent.git, agent.time, agent.my_pr = old


BUSY, READY, FAILED = ("in_progress", None, False), ("in_progress", None, True), ("completed", "failure", False)
eq("TC PR open", tc_wait([READY]), (None, 0, 0))
eq("TC push waits for the PR", (lambda r: (r[0][:8], r[1:]))(tc_wait([(None, None, False), BUSY, BUSY, READY], op=agent.act_tc_push)), ("TC push:", (30, 1)))
eq("TC push gives up without a push", (lambda r: ("still opening" in r[0], r[1:]))(tc_wait([BUSY], op=agent.act_tc_push)), (True, (80, 0)))
eq("bot failed: names the rerun", (lambda r: ("gh run rerun 5 --failed" in r[0], r[1:]))(tc_wait([BUSY, FAILED], op=agent.act_tc_push)), (True, (10, 0)))
eq("run all before the TC PR", (lambda r: (r[0][:8], r[1:]))(tc_wait([BUSY], op=agent.act_run_all)), ("refused:", (0, 0)))
shutil.rmtree(tmp)
print("test_autopilot: %s" % ("%d failed" % len(bad) if bad else "ok"))
raise SystemExit(1 if bad else 0)
