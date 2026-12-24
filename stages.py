"""Work stage of an issue, derived from GitHub facts and what the Claude sessions reported. Pure functions."""
from datetime import datetime

LABELS = {
    "analysis": "이슈 분석중", "implement": "이슈 구현중", "pr_open": "PR 등록함", "tc_review": "TC 검토중",
    "tc_push": "TC push 완료", "run_ok": "run all 완료", "review_ready": "PR 리뷰 준비 완료",
    "pr_review": "PR 리뷰중", "review_done": "PR 리뷰 완료", "merge_ready": "병합 준비 완료", "merged": "병합 완료",
}
ACTIVITIES = ("analysis", "implement", "tc_review")  # reported by sessions
REPORTS = ACTIVITIES + ("tc_ok", "tc_none", "run_ok", "run_bad", "force_draft")
ALERTS = {"review_ready": "리뷰 시작 가능", "merge_ready": "병합 준비 완료"}
RUN_ALL_SUITES = ("gha-ci: test_shell", "gha-ci: test_sql")  # both present on the head = a full /run all


def ts(s):
    """ISO-8601 -> epoch seconds, 0 when missing or unparsable."""
    if not s:
        return 0
    s = s.replace("Z", "+00:00")
    if len(s) > 6 and s[-3] == ":" and s[-6] in "+-":  # py3.6 %z wants +0000
        s = s[:-3] + s[-2:]
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except ValueError:
        return 0


def review_state(pr):
    """(approved, total, stale): stale = commented, then approved, then code (not a merge) was pushed after that."""
    names = set(pr.get("review_requests") or [])
    revs = {}
    for r in pr.get("reviews") or []:
        revs.setdefault(r["by"], []).append(r)
    names.update(revs)
    approved, stale = 0, []
    for n in names:
        opin = [r for r in revs.get(n, []) if r["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")]
        last = max(opin, key=lambda r: ts(r["at"])) if opin else None
        if n in (pr.get("review_requests") or []) or not last or last["state"] != "APPROVED":
            continue
        asked = any(r["comments"] or r["state"] != "APPROVED" for r in revs[n])
        if asked and ts(pr.get("code_at")) > ts(last["at"]):
            stale.append(n)
            continue
        approved += 1
    return approved, len(names), sorted(stale)


def reviews_done(pr):
    if pr.get("state") == "MERGED":
        return True
    ok, total, _ = review_state(pr)
    return total > 0 and ok == total


def live_tcs(pr):
    """TC PRs that carry a change; the bot opens one per TC repo whether or not it is used."""
    return [t for t in pr.get("tcs") or [] if t.get("changed") and t.get("state") != "CLOSED"]


def ci_state(pr, tcs):
    """none | running | fail | ok, for the current engine head with the current TC commits."""
    ctx = pr.get("gha") or {}
    run_at = ts(pr.get("run_at"))
    if any(v in ("PENDING", "EXPECTED") for v in ctx.values()):
        return "running"
    done_at = ts(pr.get("gha_latest_at"))
    if run_at and run_at > done_at:
        return "running" if pr.get("ci_queued") else "none"
    build_failed = any("build" in k and v in ("FAILURE", "ERROR") for k, v in ctx.items())
    if not build_failed and not all(s in ctx for s in RUN_ALL_SUITES):
        return "none"
    if any(ts(t.get("code_at")) > (run_at or done_at) for t in tcs):
        return "none"  # TC changed after the run
    return "fail" if any(v in ("FAILURE", "ERROR") for v in ctx.values()) else "ok"


def pick(prs):
    return max(prs, key=lambda p: (not p.get("draft"), p.get("number") or 0)) if prs else None


def compute(reports, open_prs, merged_prs, merged_tcs):
    """{"stage","label","detail","ci"}; stage "" when nothing is known.  With an open PR also "todo": what a session
    has to do about CI (judge_ci | fix_ci | run_all | force_draft | "")."""
    r = reports or {}
    act = r.get("activity") or {}
    pr = pick(open_prs)
    if not pr:
        last = max((ts(p.get("merged_at")) for p in merged_prs), default=0)
        if last and ts(act.get("at")) <= last:
            left = [t for t in merged_tcs if t.get("changed") and t.get("state") == "OPEN"]
            return out("merged", "TC PR 병합 대기", "엔진 PR 병합 완료") if left else out("merged", "")
        return activity(act) if act.get("name") else out("", "")

    tcs = live_tcs(pr)
    ci = ci_state(pr, tcs)
    rc = r.get("ci") or {}
    judged = rc.get("result") if ci == "fail" and rc.get("head") == pr.get("head") \
        and ts(rc.get("at")) >= ts(pr.get("gha_latest_at")) else None
    verified = ci == "ok" or judged == "ok"
    tc_at = max((ts(t.get("code_at")) for t in tcs), default=0)
    rt = r.get("tc") or {}
    tc_ok = bool(rt) and ts(rt.get("at")) >= tc_at and (rt.get("result") == "ok" or not tcs)
    ci_text = {"running": "CI 실행중", "none": "run all 필요", "ok": "CI 통과",
               "fail": {"ok": "CI 실패는 PR과 무관", "bad": "PR 때문에 CI 실패"}.get(judged, "CI 실패 확인 필요")}[ci]
    todo = {"none": "run_all", "fail": {"ok": "", "bad": "fix_ci"}.get(judged, "judge_ci")}.get(ci, "")
    fixing = act.get("name") == "implement" and ts(act.get("at")) > ts(pr.get("code_at"))

    def res(stage, detail, label=None):
        if fixing:
            detail = "수정중 · " + detail
        return dict(out(stage, detail, label), ci=ci, todo=todo)

    done, total, stale = review_state(pr)
    if pr.get("draft") or not total:
        if verified and tc_ok:
            return res("review_ready", ci_text)
        if verified:
            return res("run_ok", "TC 검증 확인 필요")
        if act.get("name") == "tc_review" and ts(act.get("at")) > tc_at:
            return dict(activity(act), ci=ci, todo=todo)
        if tcs:
            return res("tc_push", ci_text)
        return res("pr_open", "TC 필요 없음 · " + ci_text if tc_ok else "TC 검토 필요")

    count = "승인 %d/%d" % (done, total)
    for t in tcs:
        if t.get("state") == "MERGED":
            continue
        d, n, s = review_state(t)
        count += " · TC %d/%d" % (d, n)
        stale = stale + s
    if stale:
        count += " · 재승인 필요: " + ", ".join(sorted(set(stale)))
    eng, tc = reviews_done(pr), all(reviews_done(t) for t in tcs)
    if eng and tc:
        left = []
        if not verified:
            left.append(ci_text)
        elif ci == "fail" and (r.get("force") or {}).get("head") != pr.get("head"):
            left.append("강제 merge 초안 필요")
            todo = "force_draft"
        if not left:
            return res("merge_ready", ci_text)
        return res("review_done", " · ".join(left), "엔진·TC PR 리뷰 완료" if tcs else "엔진 PR 리뷰 완료")
    if eng or (tcs and tc):
        return res("review_done", count + " · " + ci_text, "엔진 PR 리뷰 완료" if eng else "TC PR 리뷰 완료")
    return res("pr_review", count + " · " + ci_text)


def out(stage, detail, label=None):
    return {"stage": stage, "label": label or LABELS.get(stage, ""), "detail": detail, "ci": ""}


def activity(act):
    n = act.get("agents")
    return out(act["name"], "에이전트 %d개 사용" % n if n else "")


def progress(st):
    """The coarse 3-step value for a computed stage."""
    s = st["stage"]
    if not s:
        return ""
    if st.get("ci") == "running":
        return "ci_test"
    return "analysis_impl" if s in ("analysis", "implement", "pr_open", "tc_review", "tc_push") else "pr_review"
