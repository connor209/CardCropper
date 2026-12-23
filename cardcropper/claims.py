"""
Who is working on which CardUploader job — so two people on two computers
under one Comp Finder account never do the same job twice without knowing.

Comp Finder keeps the claims (`/api/work-claims`, its migration 051): the one
place both computers can see, since there is no shared folder. A claim is
one job at one stage, "grading" (Grade by eye) or "pricing" (Price batches),
held by one computer:

* opening a job claims it, and the work done touches the claim with how far
  it has got (at most once a minute, off the window's thread);
* finishing the stage — every card graded, or the change file written —
  marks it done; closing the window before then leaves it "left" with its
  progress, for the other person to pick up;
* the job lists say who has each job, and opening one somebody ELSE holds
  WARNS and asks — never refuses, because a claim left open by mistake must
  not lock the other person out. A claim untouched for two hours is stale
  and does not warn.

The computer's name tells the two people apart under one login; the name
shown is the grader name this computer was given (Grade by eye asks once).

Nothing here may stop work: Comp Finder unreachable, not signed in, or the
migration not applied, and every call quietly does nothing.
"""

import datetime as _dt
import socket
import threading
import time
import urllib.parse

STAGES = ("grading", "pricing")
#: A working claim untouched this long is stale — Comp Finder's STALE_MS.
STALE_SECONDS = 2 * 60 * 60
#: The most often one job's claim is touched from one window.
TOUCH_EVERY = 60


def computer():
    return (socket.gethostname() or "this computer").strip()[:120]


def who():
    from . import folders
    return (folders.load_settings().get("grader") or "").strip() or computer()


def job_key(job_name):
    """A job's key in Comp Finder: its CardUploader name, which both computers see alike."""
    return " ".join(str(job_name or "").split())[:200]


def _when(iso):
    try:
        return _dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def is_stale(row, now=None):
    now = time.time() if now is None else now
    return (row or {}).get("state") == "working" and now - _when(row.get("updated_at")) > STALE_SECONDS


def describe(row, me=None, now=None):
    """
    How a claim reads on this computer: {mine, stale, warn, text}. `warn` is
    only for somebody else's live claim. Comp Finder's describeClaim(), here
    because the job lists draw it for many jobs at once.
    """
    if not row:
        return None
    me = computer() if me is None else me
    mine = row.get("computer") == me
    name = "you" if mine else (row.get("who") or row.get("computer") or "someone")
    grading = row.get("stage") == "grading"
    verb, ing = ("graded", "grading") if grading else ("priced", "pricing")
    progress = (f" ({row.get('done_count') or 0} of {row['total_count']})"
                if row.get("total_count") else "")
    if row.get("state") == "done":
        return {"mine": mine, "stale": False, "warn": False, "text": f"{verb} by {name} ✓"}
    if row.get("state") == "released":
        return {"mine": mine, "stale": False, "warn": False,
                "text": f"{ing} left by {name}{progress}"}
    stale = is_stale(row, now)
    return {"mine": mine, "stale": stale, "warn": not mine and not stale,
            "text": f"{'stale: ' if stale else ''}{ing} by {name}{progress}"}


def label(by_stage, me=None, now=None):
    """One job's claims as a short line for a job list: 'graded by Connor ✓ · pricing by …'."""
    out = []
    for stage in STAGES:
        d = describe((by_stage or {}).get(stage), me, now)
        if d:
            out.append(d["text"])
    return " · ".join(out)


def fetch(job_names, get=None):
    """
    {job key: {stage: claim}} for these jobs, or {} when Comp Finder cannot
    say (offline, signed out, migration 051 not applied).
    """
    keys = sorted({job_key(n) for n in job_names if job_key(n)})
    if not keys:
        return {}
    try:
        return _ask(keys, get)
    except Exception:                                       # noqa: BLE001 — claims never stop work
        return {}


def _ask(keys, get=None):
    """fetch(), raising when Comp Finder cannot say. Asked a few dozen at a time, for the URL's length."""
    from . import house_api
    get = get or house_api.http_get
    out = {}
    for i in range(0, len(keys), 40):
        res = get("/api/work-claims?jobs=" + urllib.parse.quote(",".join(keys[i:i + 40]), safe=","))
        if not isinstance(res, dict) or "claims" not in res:
            raise ValueError("Comp Finder does not keep claims yet")
        for row in res["claims"] or []:
            out.setdefault(row.get("job_key"), {})[row.get("stage")] = row
    return out


def hold_codes(codes, get=None, post=None, wait=1.5):
    """
    Hold new batch codes ({code: cards}) for this computer, so the other one
    does not give out the same. Returns the codes that turn out to be another
    computer's; raises when Comp Finder cannot say.

    A code is held by claiming its grading, not begun. Both computers asking
    at once would each see it free, so what was written is read back a moment
    later: the later claim stands, and the other computer moves on.
    """
    from . import house_api
    get = get or (lambda path: house_api.http_get(path, timeout=20))
    me = computer()

    def others():
        got = _ask(sorted(codes), get)
        return got, {c for c in codes for row in (got.get(c) or {}).values()
                     if row.get("computer") != me}
    had, taken = others()
    if taken:
        return taken
    new = [c for c in codes if not had.get(c)]
    for c in new:
        (post or house_api.http_post)("/api/work-claims", {
            "job_key": c, "job_name": c, "stage": "grading", "state": "released", "who": who(),
            "computer": me, "done": 0, "total": codes[c]})
    if new:
        time.sleep(wait)
        now, taken = others()
        if any(not now.get(c) for c in new):
            raise ValueError("Comp Finder did not keep them")
    return taken


def someone_elses(by_stage, me=None):
    """Whether another computer has worked on this job and this one has not."""
    rows = list((by_stage or {}).values())
    me = computer() if me is None else me
    return bool(rows) and all(r.get("computer") != me for r in rows)


def warning(by_stage, stage, job_name="", me=None, now=None):
    """The question to ask when somebody else holds this job at this stage, else ''."""
    row = (by_stage or {}).get(stage)
    d = describe(row, me, now)
    if not d or not d["warn"]:
        return ""
    since = _dt.datetime.fromtimestamp(_when(row.get("updated_at"))).strftime("%H:%M")
    progress = (f", {row.get('done_count') or 0} of {row['total_count']} done"
                if row.get("total_count") else "")
    person = row.get("who") or row.get("computer") or "Someone"
    return (f"{person} is already {stage} {job_name or 'this job'} on {row.get('computer')}"
            f"{progress} (last active {since}).\n\nOpen it anyway? You would both be working "
            f"on the same cards.")


def graded_elsewhere(by_stage, job_name, graded_here, me=None):
    """
    A warning when another computer has graded more of this job than the
    `graded_here` grades this one holds, else ''. Claims travel between the
    computers; the grades themselves do not.
    """
    row = (by_stage or {}).get("grading")
    if not row or row.get("computer") == (computer() if me is None else me):
        return ""
    try:
        done = int(row.get("done_count") or 0)
    except (TypeError, ValueError):
        done = 0
    if row.get("state") == "done":
        done = max(done, 1)
    if done <= graded_here:
        return ""
    person = row.get("who") or row.get("computer") or "Someone"
    return (f"{person} graded {job_name or 'this job'} on {row.get('computer') or 'another computer'}"
            f" ({done} card(s)), but this computer has {graded_here or 'none'} of the grades.")


class Claim:
    """
    This window's claim on one job at one stage. Every call goes to Comp
    Finder on a thread of its own and never raises; touches are at most one a
    minute, but a change of state (done, released) always goes.
    """

    def __init__(self, job_name, stage, post=None):
        self.key = job_key(job_name)
        self.name = str(job_name or "")
        self.stage = stage
        self.post = post
        self.state = None
        self.sent_at = 0.0
        self.last = None

    def _send(self, state, done, total, wait=False):
        body = {"job_key": self.key, "job_name": self.name, "stage": self.stage, "state": state,
                "who": who(), "computer": computer(), "done": done, "total": total}

        def run():
            try:
                from . import house_api
                (self.post or house_api.http_post)("/api/work-claims", body)
            except Exception:                               # noqa: BLE001 — claims never stop work
                pass
        if self.post is not None:
            run()                                           # tests: synchronous
        else:
            t = threading.Thread(target=run, daemon=True)
            t.start()
            if wait:
                t.join(4)                                   # the app is closing: a moment, no more

    def update(self, state="working", done=None, total=None, force=False, wait=False):
        if not self.key or self.stage not in STAGES:
            return False
        now = time.time()
        changed = state != self.state
        if not (force or changed or now - self.sent_at >= TOUCH_EVERY):
            self.last = (state, done, total)
            return False
        self.state, self.sent_at, self.last = state, now, None
        self._send(state, done, total, wait=wait)
        return True

    def flush(self):
        """Send a touch the minute's limit held back."""
        if self.last:
            state, done, total = self.last
            self.update(state, done, total, force=True)

    def finish(self, done=None, total=None):
        self.update("done", done, total, force=True)

    def release(self, done=None, total=None, wait=False):
        """Leaving the job before it is done: still shows how far it got, warns nobody."""
        if self.state == "working":
            self.update("released", done, total, force=True, wait=wait)
