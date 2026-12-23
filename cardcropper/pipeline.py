"""
Where every batch has got to, read off the files each step already writes.

A batch passes through several pages — batched, graded, fetched from
CardUploader, priced, change file written, pushed, listed — and each leaves a file behind:

    manifest-<code>.json      Batch & price → Make batches
    grades-<code>.csv         Grade tab
    <job data>.json           saved by the extension (jobName = <code>)
    variant-queue-<code>.csv  Variants tab
    priced-<code>.json        Batch & price → Price & report
    pricebatch-<code>.json    Price batches (Comp Finder's house pricing)
    run-report-<code>.txt     the same
    changes-<code>.json       Write change file
    push-receipt-<code>.json  the extension's word on what it applied

and a batch conditioned from a CardUploader export leaves triage.csv,
conditioning-review.csv and <export>-conditioned.csv in its output folder.

Nothing new is recorded: the status is worked out from those files every
time, so it can never disagree with them — delete a file and the batch is
simply back a step. `scan(root)` finds every batch under a folder.
"""

import csv
import datetime as _dt
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field

#: How deep under the chosen folder to look. Batch folders sit a level or
#: two down; walking a whole drive would be slow and pointless.
MAX_DEPTH = 4
SKIP_DIRS = {"raw", "cards", "__pycache__", ".git", "node_modules", "grade-library"}

STAGES = ("batched", "graded", "fetched", "variants", "priced", "changes", "pushed", "listed")
STAGE_NAMES = {"batched": "Batched", "graded": "Graded", "variants": "Variants",
               "fetched": "Fetched", "priced": "Priced", "changes": "Change file",
               "pushed": "Pushed", "listed": "Listed"}


@dataclass
class Batch:
    kind: str                     # "batch" (manifest), "job", "export" (conditioning), "remote"
    name: str
    folder: str
    cards: int = 0
    files: dict = field(default_factory=dict)
    stages: dict = field(default_factory=dict)    # stage -> (done: bool|None, text)
    next_step: str = ""
    next_page: str = ""
    job_id: str = ""
    created: float = 0            # when it was made, as near as the files say
    value: float = 0              # pounds
    trouble: str = ""             # what a person should know about its push
    stopped: bool = False         # its push stopped part way
    worked: bool = False          # graded, priced or written here


def _read_csv(path):
    try:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


#: Parsed files, by (path, size, mtime): a scan runs every time Home or the
#: Batches page is shown, and parsing the same JSON again each time held the
#: interpreter long enough to stall the window.
_PARSED = {}


def _key(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (path, st.st_size, st.st_mtime)


def _settled(k):
    """
    Whether what a file says may be remembered by its size and time. One just
    written may be written again within the same tick of the clock, at the
    same size (£4.99 to £5.99), and would then look unchanged.
    """
    return time.time() - k[2] > 2


def _read_json(path):
    k = _key(path)
    if k is None:
        return None
    if k in _PARSED:
        return _PARSED[k]
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = None
    if len(_PARSED) > 400:
        _PARSED.clear()
    if _settled(k):
        _PARSED[k] = data
    return data


def _walk(root):
    root = os.path.abspath(root)
    base = root.rstrip(os.sep).count(os.sep)
    for dirpath, dirs, files in os.walk(root):
        depth = dirpath.count(os.sep) - base
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")
                   and depth < MAX_DEPTH]
        yield dirpath, files


_NAMES = {}
_JOB_NAME = re.compile(rb'"jobName"\s*:\s*"((?:[^"\\]|\\.)*)"')


def _job_name(path):
    """
    A saved CardUploader job's name, or '' when the JSON is not one. Read by
    a text search rather than a full parse — job files run to megabytes and
    every JSON under the batches folder is looked at — and remembered.
    """
    k = _key(path)
    if k is None:
        return ""
    if k in _NAMES:
        return _NAMES[k]
    name = ""
    try:
        if k[1] <= 50_000_000:
            with open(path, "rb") as fh:
                data = fh.read()
            if b'"jobId"' in data or b'"results"' in data:
                m = _JOB_NAME.search(data)
                if m:
                    name = json.loads(b'"' + m.group(1) + b'"')
    except (OSError, ValueError):
        name = ""
    if _settled(k):
        _NAMES[k] = name
    return name


def scan(root):
    """Every batch under `root`, as Batch records, most advanced last."""
    found = {}            # code -> {role: path}
    exports = []
    for dirpath, files in _walk(root):
        names = set(files)
        for n in files:
            p = os.path.join(dirpath, n)
            for prefix, role, ext in (("manifest-", "manifest", ".json"),
                                      ("grades-", "grades", ".csv"),
                                      ("checks-", "checks", ".csv"),
                                      ("variant-queue-", "variants", ".csv"),
                                      ("pricebatch-", "pricebatch", ".json"),
                                      ("priced-", "priced", ".json"),
                                      ("run-report-", "report", ".txt"),
                                      ("push-receipt-", "receipt", ".json"),
                                      ("changes-", "changes", ".json")):
                if n.startswith(prefix) and n.endswith(ext):
                    code = n[len(prefix):-len(ext)]
                    if role == "grades" and code.endswith(("-grades", "-score")):
                        continue
                    if role == "changes" and code.endswith("-variants"):
                        continue
                    found.setdefault(code, {})[role] = p
                    break
            else:
                if n.endswith(".json") and not n.startswith(("manifest-", "priced-",
                                                             "pricebatch-", "changes-", "push-")):
                    try:
                        name = _job_name(p)
                    except OSError:
                        name = ""
                    if name:
                        had = found.setdefault(name, {}).get("job")
                        if not had or _mtime(p) >= _mtime(had):     # saved twice: the later one
                            found[name]["job"] = p
        if "triage.csv" in names and "conditioning-review.csv" in names:
            exports.append(dirpath)
    batches = [_batch(code, roles) for code, roles in found.items()
               if "manifest" in roles or "job" in roles]
    batches += [_export(d) for d in exports]
    order = {s: i for i, s in enumerate(STAGES)}
    batches.sort(key=lambda b: (order.get(_stage_of(b), len(STAGES)), b.name))
    return batches


def _stage_of(b):
    for s in STAGES:
        done = b.stages.get(s, (None, ""))[0]
        if done is False:
            return s
    return "done"


# ------------------------------------------------------------ what the files say

_SUMMARY = {}
_CONDITIONS = {"NEAR MINT": "NM", "NEAR MINT OR BETTER": "NM", "LIGHTLY PLAYED": "LP",
               "MODERATELY PLAYED": "MP", "HEAVILY PLAYED": "HP", "DAMAGED": "DMG"}


def _summarised(path, what, work):
    """`work(data)` for a JSON file, remembered until the file changes; None if unreadable."""
    k = _key(path)
    if k is None:
        return None
    settled, k = _settled(k), (what, *k)
    if k not in _SUMMARY:
        try:
            with open(path, encoding="utf-8") as fh:
                got = work(json.load(fh))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            got = None
        if len(_SUMMARY) > 4000:
            _SUMMARY.clear()
        if not settled:
            return got
        _SUMMARY[k] = got
    return _SUMMARY[k]


def _price(v):
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        return None


def _condition(v):
    t = str(v or "").strip().upper()
    return _CONDITIONS.get(t, t)


def job_summary(path):
    """
    A saved job as the board needs it: {id, created, cards: {sku: {price,
    condition, variant, listed}}}. The file itself runs to megabytes, so only
    this is kept.
    """
    def work(job):
        from . import variants
        cards = {c.get("sku"): {"price": _price(c.get("price")),
                                "condition": _condition(c.get("condition")),
                                "variant": str(c.get("variant") or "").strip().lower(),
                                "listed": str(c.get("status") or "").lower() == "listed"}
                 for c in variants.job_cards(job) if c.get("sku")}
        return {"id": str(job.get("jobId") or ""), "cards": cards,
                "created": str(job.get("createdAt") or "")[:19]}
    return _summarised(path, "job", work)


def price_summary(path):
    """A price batch's {stage, value (pence), in_hand: [sku], print} from pricebatch-<job>.json."""
    def work(pb):
        from . import house_batch
        t = house_batch.totals(pb["rows"])
        return {"stage": house_batch.stage(pb), "value": t["value"],
                "in_hand": house_batch.in_hand_due(pb["rows"]),
                "priced": t["priced"], "cards": t["cards"],
                "print": _digest([[r["sku"], r.get("price"), bool(r.get("checked_at"))]
                                  for r in pb["rows"]])}
    return _summarised(path, "pricebatch", work)


def _digest(x):
    return hashlib.sha1(json.dumps(x, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def fingerprint(folder, name):
    """
    What a change file is made from: the grades, printings and prices beside
    the job. Kept in the change file, so an edit made after it was written
    shows, while saving the same work again does not.
    """
    from . import grading, variants
    final = grading.final_grades(grading.read_grades(os.path.join(folder, f"grades-{name}.csv")))
    vq = os.path.join(folder, f"variant-queue-{name}.csv")
    decided = {r["sku"]: r["decision"] for r in variants.read_queue(vq)
               if (r.get("decision") or "").strip()} if os.path.exists(vq) else {}
    pb = price_summary(os.path.join(folder, f"pricebatch-{name}.json"))
    return {"grades": _digest({k: g for k, (g, _, _) in final.items()}),
            "variants": _digest(decided), "prices": pb["print"] if pb else ""}


def _in_carduploader(change, cards):
    """Whether CardUploader's data already has what this change asks for."""
    c = cards.get(change.get("sku"))
    if c is None:
        return False
    field, value = change.get("field"), change.get("value")
    if field == "price":
        return c["price"] == _price(value)
    if field == "condition":
        return c["condition"] == _condition(value)
    return c["variant"] == str(value or "").strip().lower()


def ago(when, now=None):
    """'just now', '3 h ago', '2 days ago'."""
    s = max(0, (time.time() if now is None else now) - when)
    if s < 120:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    d = int(s // 86400)
    return f"{d} day{'' if d == 1 else 's'} ago"


def _batch(code, roles):
    from . import batches, grading, variants
    b = Batch("batch" if "manifest" in roles else "job", code,
              os.path.dirname(roles.get("manifest") or roles["job"]), files=dict(roles))
    skus = set()
    if "manifest" in roles:
        try:
            m = batches.read_manifest(roles["manifest"])
            b.cards, skus = len(m.cards), {c.sku for c in m.cards}
        except Exception:                                   # noqa: BLE001
            pass
    job = job_summary(roles["job"]) if "job" in roles else None
    cards = job["cards"] if job else {}
    if cards:
        b.cards, skus = len(cards), set(cards)
    b.job_id = job["id"] if job else ""
    b.created = _when(job["created"] if job else "") or _mtime(roles.get("manifest")
                                                               or roles.get("job"))

    if "manifest" in roles:
        checks = _read_csv(roles.get("checks", ""))
        holds = sum(1 for r in checks if (r.get("status") or "").upper().startswith("HOLD"))
        b.stages["batched"] = (True, f"{b.cards} cards" + (f", {holds} HOLD from the crop checks"
                                                           if holds else ""))
    else:
        b.stages["batched"] = (None, "")
    b.stages["fetched"] = (True, f"fetched {ago(_mtime(roles['job']))}") if "job" in roles \
        else (False, "no job data saved yet")

    final = grading.final_grades(grading.read_grades(roles.get("grades", "")))
    graded = sum(1 for s in skus if s in final) if skus else len(final)
    split = sum(1 for s, (_, _, d) in final.items() if d)
    held = {s for s, (g, _, _) in final.items() if g == grading.HOLD}
    b.stages["graded"] = (graded >= b.cards > 0, f"{graded}/{b.cards}"
                          + (f", {split} disagreed" if split else ""))

    pb = price_summary(roles["pricebatch"]) if "pricebatch" in roles else None
    if "variants" in roles:
        q = variants.read_queue(roles["variants"])
        decided = sum(1 for r in q if (r.get("decision") or "").strip())
        held |= {r["sku"] for r in q if (r.get("decision") or "").strip().upper() == "HOLD"}
        b.stages["variants"] = (decided >= len(q), f"{decided}/{len(q)} decided")
    elif "manifest" in roles and "job" in roles and not pb:
        b.stages["variants"] = (False, "not opened on Variants yet")
    else:
        b.stages["variants"] = (None, "")

    priced = _read_json(roles.get("priced", "")) if "priced" in roles else None
    if pb:
        b.stages["priced"] = (pb["stage"] in ("Ready to push", "Up to date", "All on HOLD", "Empty"),
                              pb["stage"])
        b.value = pb["value"] / 100
    elif priced:
        with_price = sum(1 for p in priced if p.get("suggested") is not None)
        ready = ""
        if "report" in roles:
            try:
                with open(roles["report"], encoding="utf-8") as fh:
                    text = fh.read()
                ready = " · READY" if "READY" in text and "NOT READY" not in text else \
                    " · not ready"
            except OSError:
                pass
        b.stages["priced"] = (True, f"{with_price}/{len(priced)} priced{ready}")
    else:
        b.stages["priced"] = (False, "not priced")
    if not pb and cards:
        b.value = sum(c["price"] or 0 for c in cards.values())

    _pushed(b, roles, cards)
    if cards:
        n = sum(1 for c in cards.values() if c["listed"])
        b.stages["listed"] = (n >= len(cards) - len(held & set(cards)), f"{n}/{len(cards)}")
    else:
        b.stages["listed"] = (False, "")
    b.worked = bool(final or pb or priced or "changes" in roles)
    _next(b)
    return b


def _pushed(b, roles, cards):
    """
    The change file, and whether it has reached CardUploader: said only when
    the job's own data has every change, or the extension's receipt for this
    very file says each card read back as sent.
    """
    ch = _read_json(roles.get("changes", "")) if "changes" in roles else None
    if ch is None:
        b.stages["changes"], b.stages["pushed"] = (False, "not written"), (False, "")
        return
    data = ch if isinstance(ch, dict) else {"changes": ch}
    changes = data.get("changes") or []
    n = len(changes)
    was = data.get("from")
    stale = bool(was) and was != fingerprint(os.path.dirname(roles["changes"]), b.name)
    b.stages["changes"] = (not stale, "edited since it was written" if stale
                           else f"{n} change(s) written" if n else "nothing to change")
    if not n:
        b.stages["pushed"] = (True, "nothing to push")
        return
    r = _read_json(roles.get("receipt", "")) if "receipt" in roles else None
    if not isinstance(r, dict) or not data.get("created") or r.get("changesCreated") != data["created"]:
        r = None                                    # none, or for an earlier change file
    at = _when(r.get("at")) if r else 0
    left = sum(1 for c in changes if not _in_carduploader(c, cards))
    if left and r and r.get("ok") and r.get("refused"):
        # Sent, but for cards CardUploader had changed since: a new file sorts them out.
        # (A file picked again after a stop refuses the ones already done: none are left.)
        b.stages["pushed"] = (False, f"{left} change(s) not sent")
        b.stages["changes"] = (False, "some of it was refused: write it again")
        b.trouble = (f"{left} change(s) were not sent, because CardUploader no longer had what the "
                     "file expected. Check those cards, then write the file again")
    elif not left or (r and r.get("ok")):
        b.stages["pushed"] = (True, "pushed" + (f" {ago(at)}" if at else ""))
        if r and r.get("synced") is False:
            b.trouble = "eBay had not confirmed every card when it was pushed: check them there"
    elif r:
        b.stages["pushed"] = (False, f"stopped at {r.get('sent') or 0} of {r.get('of') or n}")
        b.trouble = str(r.get("why") or "the push stopped part way")
        b.stopped = not stale
    else:
        b.stages["pushed"] = (False, "edited since: write again" if stale else f"{n} to push")


def remote(history, here):
    """The jobs in CardUploader's saved history that are not in `here` (names), as batches."""
    from . import claims, cu_jobs
    seen = {claims.job_key(n).lower() for n in here}
    out = []
    for j in cu_jobs.jobs_in(history):
        k = claims.job_key(j["name"]).lower()
        if not k or k in seen:
            continue
        seen.add(k)
        b = Batch("remote", j["name"], "", cards=j["cards"] if isinstance(j["cards"], int) else 0,
                  next_step="Done" if j["listed"] else "Fetch its job data",
                  next_page="" if j["listed"] else "jobs")
        if j["listed"]:
            b.stages["listed"] = (True, "marked")
        b.job_id, b.created = j["id"], _when(j["created"])
        out.append(b)
    return out


def mark_listed(found, history):
    """Batches marked listed on CardUploader, whatever its cards say: ones sold by CSV never do."""
    from . import claims, cu_jobs
    marked = {j["id"] for j in cu_jobs.jobs_in(history) if j["listed"]}
    names = {claims.job_key(j["name"]).lower() for j in cu_jobs.jobs_in(history) if j["listed"]}
    for b in found:
        if b.kind != "export" and not b.stages["listed"][0] and (
                b.job_id in marked if b.job_id else claims.job_key(b.name).lower() in names):
            b.stages["listed"] = (True, "marked")
            _next(b)


def _mtime(path):
    try:
        return os.path.getmtime(path) if path else 0
    except OSError:
        return 0


def _when(text):
    try:
        return _dt.datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0


def _export(folder):
    from . import conditioning
    b = Batch("export", os.path.basename(folder), folder,
              files={"triage": os.path.join(folder, "triage.csv"),
                     "review": os.path.join(folder, "conditioning-review.csv")})
    rows = _read_csv(b.files["triage"])
    b.cards = len(rows)
    review = conditioning.read_review(b.files["review"]) if os.path.exists(
        b.files["review"]) else []
    graded = sum(1 for r in review if (r.get("grade") or "").strip())
    b.stages["batched"] = (True, f"{b.cards} cards prepared")
    b.stages["graded"] = (graded >= b.cards > 0, f"{graded}/{b.cards} in the review sheet")
    written = [n for n in os.listdir(folder) if n.endswith("-conditioned.csv")]
    b.stages["priced"] = (None, "")
    b.stages["variants"] = (None, "")
    b.created = _mtime(b.files["triage"])
    b.worked = True
    b.stages["changes"] = (bool(written), "conditioned CSV written" if written
                           else "grades not written to a CSV yet")
    if written:
        b.files["conditioned"] = os.path.join(folder, written[0])
    _next(b)
    return b


#: stage -> (what to do, the page or action it is done with)
NEXT = {"batched": ("Make batches & check", "batch"),
        "graded": ("Grade the cards", "grade"),
        "fetched": ("Fetch its job data", "jobs"),
        "variants": ("Check the special printings", "variants"),
        "priced": ("Price the batch", "pricebatch"),
        "changes": ("Write the change file", "changes"),
        "pushed": ("Push it with the extension", "push"),
        "listed": ("List it on CardUploader", "list")}
NEXT_EXPORT = {"graded": ("Grade the cards", "condition"),
               "changes": ("Write grades to a copy of the CSV", "condition")}
#: The board's order: what is nearest to being for sale first.
ORDER = ("push", "changes", "list", "pricebatch", "variants", "jobs", "grade", "condition", "")


def _next(b):
    names = NEXT_EXPORT if b.kind == "export" else NEXT
    done = {s: b.stages.get(s, (None, ""))[0] for s in STAGES}
    if done["listed"] and "pricebatch" not in b.files and "changes" not in b.files:
        b.next_step, b.next_page = "Done", ""       # all for sale, and nothing begun on it here
        return
    if b.stopped:
        b.next_step, b.next_page = "Push it again: it stopped", "push"
        return
    if done["changes"] and done["pushed"] is False:
        b.next_step, b.next_page = names["pushed"]
        return
    for s in STAGES:
        if s == "graded" and done["listed"]:
            continue                                # for sale already: only its prices matter
        if done[s] is False:
            b.next_step, b.next_page = names.get(s, ("", ""))
            if s == "priced" and "to check" in b.stages[s][1]:
                b.next_step = "Check the prices"
            return
    b.next_step, b.next_page = "Done", ""


def attention(b):
    """Sort key: what is nearest to being for sale first, then the oldest."""
    page = b.next_page if b.next_page in ORDER else ""
    return (not b.stopped, ORDER.index(page), b.created or 0, b.name)
