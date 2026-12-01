"""
Who is working on which CardUploader job (claims.py) — the rules, with Comp
Finder faked. Two people, two computers, one account: what matters is that
somebody ELSE's live claim warns, and nothing else does, and that a claim
can never stop work.
"""

import datetime as dt
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cardcropper import claims  # noqa: E402


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def iso(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat()


def main():
    now = time.time()
    row = {"job_key": "LI - Pokemon English", "stage": "grading", "state": "working",
           "who": "Connor", "computer": "CONNOR-PC", "done_count": 23, "total_count": 50,
           "updated_at": iso(now - 60)}
    d = claims.describe(row, me="BRO-PC", now=now)
    check(d == {"mine": False, "stale": False, "warn": True, "text": "grading by Connor (23 of 50)"}, d)
    check(not claims.describe(row, me="CONNOR-PC", now=now)["warn"], "your own claim warned")
    check(claims.describe(row, me="CONNOR-PC", now=now)["text"] == "grading by you (23 of 50)", "you")
    stale = dict(row, updated_at=iso(now - claims.STALE_SECONDS - 5))
    check(claims.describe(stale, me="BRO-PC", now=now) ==
          {"mine": False, "stale": True, "warn": False, "text": "stale: grading by Connor (23 of 50)"},
          "a stale claim warns")
    done = dict(row, state="done", stage="pricing")
    check(claims.describe(done, me="BRO-PC", now=now)["text"] == "priced by Connor ✓", "done")
    left = dict(row, state="released")
    check(claims.describe(left, me="BRO-PC", now=now) ==
          {"mine": False, "stale": False, "warn": False, "text": "grading left by Connor (23 of 50)"},
          "released")
    check(claims.label({"grading": dict(row, state="done"), "pricing": dict(row, stage="pricing")},
                       me="BRO-PC", now=now) == "graded by Connor ✓ · pricing by Connor (23 of 50)",
          "label")
    msg = claims.warning({"grading": row}, "grading", "LI - Pokemon English", me="BRO-PC", now=now)
    check(msg.startswith("Connor is already grading LI - Pokemon English on CONNOR-PC, 23 of 50 done")
          and "Open it anyway?" in msg, msg)
    check(claims.warning({"grading": row}, "pricing", "LI", me="BRO-PC", now=now) == "",
          "grading warned about pricing")
    check(claims.warning({"grading": row}, "grading", "LI", me="CONNOR-PC", now=now) == "",
          "warned about my own claim")
    check(claims.job_key("  LI -  Pokemon English ") == "LI - Pokemon English", "job key")

    # Reading: grouped by job and stage; anything that goes wrong is no claims.
    asked = []

    def get(path):
        asked.append(path)
        return {"ok": True, "claims": [row, dict(row, stage="pricing", computer="BRO-PC")]}
    by_job = claims.fetch(["LI - Pokemon English", "LI - Pokemon English", ""], get=get)
    check(set(by_job["LI - Pokemon English"]) == {"grading", "pricing"}, by_job)
    check(asked == ["/api/work-claims?jobs=LI%20-%20Pokemon%20English"], asked)

    def boom(path):
        raise OSError("offline")
    check(claims.fetch(["LI"], get=boom) == {}, "offline should be no claims")
    check(claims.fetch(["LI"], get=lambda p: {"ok": False, "missing": True}) == {}, "before 051")
    check(claims.fetch([], get=boom) == {}, "no jobs, no call")

    # Writing: a state change always goes; touches at most once a minute.
    sent = []
    c = claims.Claim("LI - Pokemon English", "grading", post=lambda p, b: sent.append(b))
    check(c.update("working", 1, 50), "the first claim")
    check(not c.update("working", 2, 50), "a touch within the minute went")
    c.sent_at -= claims.TOUCH_EVERY
    check(c.update("working", 3, 50), "a touch after the minute")
    c.update("working", 4, 50)
    c.flush()
    check(sent[-1]["done"] == 4, "flush sends the held touch")
    c.release(4, 50)
    check(sent[-1]["state"] == "released" and sent[-1]["computer"] == claims.computer(), sent[-1])
    n = len(sent)
    c.release(4, 50)
    check(len(sent) == n, "released twice")
    c.finish(50, 50)
    check(sent[-1]["state"] == "done" and sent[-1]["done"] == 50, "finish")
    check(set(sent[0]) == {"job_key", "job_name", "stage", "state", "who", "computer", "done",
                           "total"}, sent[0])

    def broken(p, b):
        raise OSError("offline")
    claims.Claim("LI", "pricing", post=broken).update("working", 1, 2)   # must not raise
    check(not claims.Claim("", "grading", post=broken).update(), "a job with no name claimed")
    print("claims smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
