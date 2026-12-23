"""
The variant review queue (feature 2.6) and the change file every push to
CardUploader goes through (section 3).

After CardUploader matches a batch, every card whose catalog entry ALSO comes
in a Reverse Holofoil / Cosmos / stamped / 1st Edition printing goes in a
queue. A person looks at the scan beside the catalog image and keys one of:
correct, switch variant, or HOLD.

Nothing switches a variant from the scans on its own: in the 21 Nov 2026
audit, 24 of 69 scan-based reverse-holo calls were wrong.

HOLD (no edit pushed):
* a WotC-era front with a modern back (the scanner paired the wrong images);
* a title clearly not matching the card — e.g. a World Championship deck card
  matched to the set print.

The data comes from CardUploader's `GET /jobs/{jobId}/data` (saved by the
extension, or fetched with the user's token); see carduploader_api.
"""

import csv
import datetime as _dt
import json
import os
import re

SPECIAL = (
    ("reverse", re.compile(r"reverse", re.I)),
    ("cosmos", re.compile(r"cosmos", re.I)),
    ("stamped", re.compile(r"stamp|staff|prerelease|pre-release|winner|peelable", re.I)),
    ("1st-edition", re.compile(r"1st\s*ed|first\s+edition", re.I)),
)

#: Title words that say a card is not the set print it was matched to.
NOT_THE_SET_PRINT = re.compile(r"world\s+champ|\bwcd\b|\bwc\s?\d{2}\b|gold\s+border|"
                               r"\bproxy\b|\bjumbo\b|\boversized\b", re.I)

KEYS = ("correct", "switch", "HOLD")
QUEUE_FIELDS = ["sku", "inventoryId", "title", "cardName", "setName", "cardnumber",
                "variant", "variants", "special", "status", "year", "front",
                "catalog_image", "hint", "decision", "target_variant", "note"]


def job_cards(job):
    """The card list out of a `/jobs/{id}/data` response (or just the list)."""
    if isinstance(job, list):
        return job
    res = job.get("results") or {}
    return res.get("cards") or job.get("cards") or []


def job_tcg(job):
    return ((job.get("settings") or {}).get("tcg") or "").strip() if isinstance(job, dict) else ""


def load_job(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def variants_of(card):
    """Every printing the card's catalog entry comes in, from skus[]."""
    seen = []
    for s in card.get("skus") or []:
        v = (s.get("variant") or "").strip()
        if v and v not in seen:
            seen.append(v)
    cur = (card.get("variant") or "").strip()
    if cur and cur not in seen:
        seen.insert(0, cur)
    return seen


def special_of(names):
    return sorted({k for n in names for k, rx in SPECIAL if rx.search(n)})


def build_queue(job, wotc_front_hint=None):
    """
    Rows for every card whose entry has a special printing among its variants.
    Pre-fills `hint` (never `decision`): a title that does not look like the
    set print, or `wotc_front_hint(card)` returning a reason.
    """
    rows = []
    for c in job_cards(job):
        names = variants_of(c)
        special = special_of(names)
        if not special or len(names) < 2:
            continue
        hint = ""
        title = c.get("title") or ""
        set_name = c.get("setName") or ""
        m = NOT_THE_SET_PRINT.search(title)
        if m and not NOT_THE_SET_PRINT.search(set_name):
            hint = f"title says '{m.group(0)}' but matched to {set_name} — HOLD?"
        if wotc_front_hint:
            hint = hint or (wotc_front_hint(c) or "")
        rows.append(queue_row(c, hint=hint))
    return rows


def queue_row(c, hint=""):
    """One card's row in a variant queue, undecided."""
    names = variants_of(c)
    imgs = c.get("imageUrls") or {}
    return {
        "sku": c.get("sku", ""), "inventoryId": c.get("inventoryId", ""),
        "title": c.get("title") or "", "cardName": c.get("cardName", ""),
        "setName": c.get("setName") or "", "cardnumber": c.get("cardnumber", ""),
        "variant": c.get("variant", ""), "variants": " | ".join(names),
        "special": " ".join(special_of(names)), "status": c.get("status", ""),
        "year": c.get("year", ""), "front": imgs.get("front", ""),
        "catalog_image": c.get("databaseImageUrl", ""),
        "hint": hint, "decision": "", "target_variant": "", "note": ""}


def queue_path(job_path, job):
    name = job.get("jobName") or job.get("jobId") or "job"
    return os.path.join(os.path.dirname(os.path.abspath(job_path)), f"variant-queue-{name}.csv")


def chosen_variants(job_path, job):
    """
    {sku: variant} for every card a person has decided the printing of — a
    switch to another printing, or the one it has confirmed. Read by the
    pricing pages, so a card is priced as the printing it will be listed as.
    """
    path = queue_path(job_path, job)
    if not os.path.exists(path):
        return {}
    out = {}
    for r in read_queue(path):
        d = (r.get("decision") or "").strip()
        if d == "switch" and (r.get("target_variant") or "").strip():
            out[r["sku"]] = r["target_variant"].strip()
        elif d == "correct":
            out[r["sku"]] = r.get("variant", "")
    return out


def choose_variant(job_path, job, card, target, note="chosen in Grade by eye"):
    """
    Record the printing a card should be listed as in the job's variant queue —
    the same file the Variants page writes, so the change file switches it.
    The card's own printing records "correct"; any other "switch". Returns the
    row as it was before (None if the card had none), for undo.
    """
    path = queue_path(job_path, job)
    rows = read_queue(path) if os.path.exists(path) else []
    sku = card.get("sku", "")
    i = next((n for n, r in enumerate(rows) if r.get("sku") == sku), None)
    before = dict(rows[i]) if i is not None else None
    row = dict(rows[i]) if i is not None else queue_row(card)
    current = (card.get("variant") or "").strip()
    if not target or target == current:
        row.update(decision="correct", target_variant="", note=note)
    else:
        row.update(decision="switch", target_variant=target, note=note)
    if i is None:
        rows.append(row)
    else:
        rows[i] = row
    write_queue(rows, path)
    return before


def write_queue(rows, path):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=QUEUE_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return path


def read_queue(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def queue_changes(rows):
    """
    Changes from a decided queue: `switch` rows become variant changes; the
    rest are recorded as not pushed. Returns (changes, holds, undecided).
    """
    changes, holds, undecided = [], [], []
    for r in rows:
        d = (r.get("decision") or "").strip()
        if not d:
            undecided.append(r["sku"])
        elif d.upper() == "HOLD":
            holds.append((r["sku"], r.get("note") or r.get("hint") or "held"))
        elif d == "switch":
            target = (r.get("target_variant") or "").strip()
            if not target or target == r.get("variant"):
                undecided.append(r["sku"])
                continue
            changes.append(change(r["sku"], "variant", target, old=r.get("variant", ""),
                                  inventory_id=r.get("inventoryId", ""),
                                  listed=r.get("status") == "listed",
                                  why="variant review: scan vs catalog image"))
    return changes, holds, undecided


# ---------------------------------------------------------------- the change file
#
# One JSON file per push: what CardCropper wants changed in ONE CardUploader
# job, by SKU. The extension maps SKU -> inventoryId from the job's data,
# rebuilds title and TCGplayer SKU exactly as the batch page would, shows the
# diff, and only applies on a click. Fields: price, condition, variant.

CHANGE_FIELDS = ("price", "condition", "variant")


def change(sku, field, value, old="", inventory_id="", listed=False, why=""):
    if field not in CHANGE_FIELDS:
        raise ValueError(f"unknown field {field!r}")
    if field == "price":
        value = f"{float(value):.2f}" if value not in ("", None) else ""
    return {"sku": sku, "field": field, "value": value, "old": old,
            "inventoryId": inventory_id, "listed": bool(listed), "why": why}


#: Yu-Gi-Oh prices never go below this, so a sync cannot push £0.99 back.
YGO_MIN_PRICE = 1.99


def validate_changes(changes, game):
    """Refuse anything the push rules forbid. Returns a list of problems."""
    problems, seen = [], set()
    for c in changes:
        key = (c["sku"], c["field"])
        if key in seen:
            problems.append(f"{c['sku']}: {c['field']} changed twice in one file")
        seen.add(key)
        if c["field"] == "price" and c["value"] != "":
            try:
                v = float(c["value"])
            except ValueError:
                problems.append(f"{c['sku']}: price {c['value']!r} is not a number")
                continue
            if game == "yugioh" and v < YGO_MIN_PRICE:
                problems.append(f"{c['sku']}: Yu-Gi-Oh price £{v:.2f} is below "
                                f"£{YGO_MIN_PRICE:.2f}")
            if v <= 0:
                problems.append(f"{c['sku']}: price £{v:.2f}")
        if c["field"] == "condition" and c["value"] not in ("NM", "LP", "MP", "HP", "DMG"):
            problems.append(f"{c['sku']}: condition {c['value']!r}")
    return problems


def write_change_file(path, job_id, job_name, game, changes, tcg="", left_out=None, in_hand=None):
    """
    `left_out` [(sku, why)] is every card held back, HOLD ones as "HOLD", and
    `in_hand` the SKUs still to look at: the extension reads both before it
    puts a batch on eBay. Without `left_out` it knows nothing of the batch.
    """
    problems = validate_changes(changes, game)
    if problems:
        raise ValueError("change file refused:\n  " + "\n  ".join(problems))
    data = {"version": 1, "kind": "cardcropper-changes", "jobId": job_id,
            "jobName": job_name, "game": game, "tcg": tcg,
            "created": _dt.datetime.now().isoformat(timespec="seconds"),
            "changes": changes}
    if left_out is not None:
        data["leftOut"] = [{"sku": s, "why": why, "hold": why == "HOLD"} for s, why in left_out]
        data["inHand"] = list(in_hand or [])
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    return path
