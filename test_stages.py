#!/usr/bin/env python3
"""Stage rules (stages.py) on small hand-made PRs."""
import stages

T = "2026-12-24T%02d:00:00Z"
OK = {"gha-ci: test_shell": "SUCCESS", "gha-ci: test_sql": "SUCCESS", "gha-ci: build (debug)": "SUCCESS"}
BAD = dict(OK, **{"gha-ci: test_shell": "FAILURE"})


def rev(by, state="APPROVED", at=5, comments=0):
    return {"by": by, "state": state, "at": T % at, "comments": comments}


def tc(**k):
    return dict({"number": 6060, "changed": 2, "state": "OPEN", "review_requests": [], "reviews": [], "code_at": T % 2}, **k)


def pr(**k):
    return dict({"number": 9411, "draft": False, "review_requests": [], "reviews": [], "code_at": T % 1, "head": "h1",
                 "run_at": T % 3, "gha_latest_at": T % 4, "gha": OK, "tcs": []}, **k)


def act(name, at=0, **k):
    return {"activity": dict({"name": name, "at": T % at}, **k)}


TC_OK = {"tc": {"result": "ok", "at": T % 3}}
RUN_OK = {"ci": {"result": "ok", "head": "h1", "at": T % 5}}
CASES = [
    ("nothing known", {}, [], [], [], ""),
    ("analysis", act("analysis", agents=2), [], [], [], "analysis"),
    ("draft, nothing pushed", {}, [pr(draft=True, gha={}, run_at=None)], [], [], "pr_open"),
    ("TC review", act("tc_review", 2), [pr(draft=True, gha={}, run_at=None)], [], [], "tc_review"),
    ("TC pushed", act("tc_review", 1), [pr(draft=True, gha={}, run_at=None, tcs=[tc()])], [], [], "tc_push"),
    ("bot's empty TC PR is not a push", {}, [pr(draft=True, gha={}, run_at=None, tcs=[tc(changed=0)])], [], [], "pr_open"),
    ("CI green, TC not verified", {}, [pr(draft=True, tcs=[tc()])], [], [], "run_ok"),
    ("CI red, not judged", TC_OK, [pr(draft=True, gha=BAD, tcs=[tc()])], [], [], "tc_push"),
    ("CI red, judged unrelated", dict(TC_OK, **RUN_OK), [pr(draft=True, gha=BAD, tcs=[tc()])], [], [], "review_ready"),
    ("judgement of an older head", dict(TC_OK, **RUN_OK), [pr(draft=True, gha=BAD, head="h2", tcs=[tc()])], [], [], "tc_push"),
    ("TC changed after the run", TC_OK, [pr(draft=True, tcs=[tc(code_at=T % 6)])], [], [], "tc_push"),
    ("only shell was run", TC_OK, [pr(draft=True, gha={"gha-ci: test_shell": "SUCCESS"}, tcs=[tc()])], [], [], "tc_push"),
    ("no TC needed", {"tc": {"result": "none", "at": T % 1}}, [pr(draft=True)], [], [], "review_ready"),
    ("open without reviewers is still preparation", TC_OK, [pr(tcs=[tc()])], [], [], "review_ready"),
    ("in review", {}, [pr(review_requests=["a", "b"])], [], [], "pr_review"),
    ("reviewer only commented", {}, [pr(reviews=[rev("a"), rev("b", "COMMENTED")])], [], [], "pr_review"),
    ("engine approved, TC not", {}, [pr(reviews=[rev("a")], tcs=[tc(review_requests=["a"])])], [], [], "review_done"),
    ("all approved, CI green", {}, [pr(reviews=[rev("a")], tcs=[tc(reviews=[rev("a")])])], [], [], "merge_ready"),
    ("all approved, CI running", {}, [pr(reviews=[rev("a")], gha=dict(OK, **{"gha-ci: test_sql": "PENDING"}))], [], [], "review_done"),
    ("red but unrelated, no draft", RUN_OK, [pr(reviews=[rev("a")], gha=BAD)], [], [], "review_done"),
    ("red but unrelated, draft written", dict(RUN_OK, force={"head": "h1"}), [pr(reviews=[rev("a")], gha=BAD)], [], [], "merge_ready"),
    ("commit after an approval with comments", {}, [pr(reviews=[rev("a", comments=1)], code_at=T % 6)], [], [], "pr_review"),
    ("commit after a plain approval", {}, [pr(reviews=[rev("a")], code_at=T % 6)], [], [], "merge_ready"),
    ("re-approved", {}, [pr(reviews=[rev("a", comments=1), rev("a", at=7)], code_at=T % 6)], [], [], "merge_ready"),
    ("re-requested reviewer", {}, [pr(reviews=[rev("a")], review_requests=["a"])], [], [], "pr_review"),
    ("closed TC PR is ignored", {}, [pr(reviews=[rev("a")], tcs=[tc(state="CLOSED", review_requests=["a"])])], [], [], "merge_ready"),
    ("TC PR merged early", {}, [pr(reviews=[rev("a")], tcs=[tc(state="MERGED")])], [], [], "merge_ready"),
    ("merged", act("implement", 1), [], [{"merged_at": T % 8}], [tc(state="MERGED")], "merged"),
    ("engine merged, TC still open", {}, [], [{"merged_at": T % 8}], [tc()], "merged"),
    ("new work after a merge", act("analysis", 9), [], [{"merged_at": T % 8}], [], "analysis"),
]
bad = 0
for name, reports, mine, merged, mtc, want in CASES:
    got = stages.compute(reports, mine, merged, mtc)
    if got["stage"] != want:
        bad += 1
        print("FAIL %s: want %r got %r" % (name, want, got))
running = stages.compute({}, [pr(gha={}, run_at=T % 9, ci_queued=True, review_requests=["a"])], [], [])
if stages.progress(running) != "ci_test":
    bad += 1
    print("FAIL queued run is CI 테스트중: %r" % running)
print("test_stages: %d cases, %d failed" % (len(CASES) + 1, bad))
raise SystemExit(1 if bad else 0)
