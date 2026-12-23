"""
A CardUploader job, priced as one batch — the working list behind the Price
batches page.

This is Comp Finder's Add copies, brought here now that CardUploader holds the
inventory: every card a row, priced by Comp Finder's house route (the sale
filter, the depth-3 search ladder, your rules for a card, the decision), with
every sale it found kept on the row — counted or left out, and why — so a thin
price can be interrogated and corrected before anything goes to CardUploader.

What this file decides is only what a person does with the answers:

* **Your price is never overwritten.** An answer replaces the sold-comps
  figure; a price that WAS only that figure follows the new one, a price you
  typed or set from your picks stays (`apply_results`).
* **"Check first"** is any decision but apply — a rise on under four sales, a
  big move, a wide spread, nothing found, a failed lookup — until somebody
  marks it **Checked**, types a price or uses their picks. New sales clear
  Checked and drop the picks: the review was of the old evidence.
* **Your picks** are the sales you tick as the card; the figure they make is
  Comp Finder's (`house_api.reprice`), never worked out here.
* **Only rows ticked AND on screen** are acted on by a bulk edit
  (`ticked_on_screen`).
* **The change file** carries a price only for a row that is Ready or Checked
  and differs from what CardUploader has; a row still "check first", or with
  no price, is named and left out (`price_changes`).

Kept beside the job as `pricebatch-<job>.json`, written whole and atomically
after every change, so a batch survives the window closing.
"""

import datetime as _dt
import json
import os
import re
import unicodedata

from . import carduploader_api, variants

VERSION = 1
KIND = "cardcropper-price-batch"
LANGUAGES = ("English", "Japanese", "Korean", "Chinese", "German", "French", "Italian",
             "Spanish", "Portuguese")

#: Most sales kept on a row: counted ones always, left-out ones up to this.
EVIDENCE_CAP = 120

#: Short words for why a sale was left out (Comp Finder's reason codes).
REASON_SHORT = {
    "yourRule": "your rule", "stampedCopy": "stamped copy", "nameMismatch": "different name",
    "wrongNumber": "different number", "setMismatch": "different set", "graded": "graded",
    "rawCopy": "raw copy", "otherGrade": "other grade", "notACard": "not a card",
    "bundle": "lot", "multiCardLot": "lot", "pickYourOwn": "pick-your-card",
    "promoVariant": "other promo", "foreignPrint": "other language",
    "notThisLanguage": "language not stated", "plainPrinting": "plain copy",
    "variantMismatch": "other printing", "wrongVariant": "other printing",
    "missingVariant": "doesn't say printing", "nonUkLocation": "overseas seller",
    "catalogMismatch": "eBay says other card", "categoryMismatch": "eBay says other card",
    "priceOutlier": "price far above", "priceOutlierLow": "price far below",
    "highPostage": "high postage", "duplicate": "duplicate",
}
#: Reasons that say the sale was a DIFFERENT card, listed after the near misses.
OTHER_CARD = {"setMismatch", "wrongNumber", "nameMismatch", "notACard", "multiCardLot",
              "notThisLanguage"}

DECISION_TEXT = {"apply": "Apply", "terapeak": "Check Terapeak", "keep": "Keep current",
                 "hold": "Lookup failed"}
STATUS_TEXT = {"unpriced": "Not priced", "ready": "Ready", "thin": "Check first",
               "checked": "Checked ✓", "needsprice": "Needs a price",
               "toolow": "Under £0.99", "failed": "Lookup failed", "same": "No change",
               "joins": "Joins a listing", "copy": "Another copy", "hold": "On HOLD"}
#: Statuses whose price may go in the change file.
SENDABLE = {"ready", "checked"}

FILTERS = (("all", "All"), ("unpriced", "Not priced"), ("thin", "Check first"),
           ("checked", "Checked"), ("ready", "Ready"), ("needsprice", "Needs a price"),
           ("failed", "Lookup failed"), ("changes", "Price changes"), ("same", "No change"),
           ("joins", "Joins a listing"), ("copy", "Another copy"), ("hold", "On HOLD"),
           ("inhand", "NM £15+: check in hand"))
SORTS = (("attention", "Needs attention first"), ("sku", "SKU"), ("name", "Name"),
         ("price-desc", "Your price, highest"), ("comps-desc", "Sold comps, highest"),
         ("change-desc", "Biggest change"))
#: Bulk edits, in the order the menu offers them.
BULK = (("comps", "Price from sold comps"), ("compsPct", "Sold comps ± %…"),
        ("price", "One price for all…"), ("ladder", "Round up to .49 / .99"),
        ("current", "Keep CardUploader's price"), ("clear", "Clear price"),
        ("check", "Mark checked"), ("uncheck", "Unmark checked"),
        ("inhand", "Checked in hand (NM £15+)"), ("notinhand", "Not checked in hand"))


def _now():
    return _dt.datetime.now().isoformat(timespec="seconds")


def _norm(s):
    s = unicodedata.normalize("NFKD", str(s or ""))
    return "".join(ch for ch in s if not unicodedata.combining(ch)).lower()


def pence(pounds):
    """Pence from pounds (a number or a string like "2.49" / "£2.49"), or None."""
    if pounds is None or pounds == "":
        return None
    try:
        v = float(str(pounds).replace("£", "").replace(",", "").strip())
    except ValueError:
        return None
    return int(round(v * 100)) if v > 0 else None


def pounds(p):
    return None if p is None else round(p / 100, 2)


def money(p):
    return "" if p is None else f"£{p / 100:.2f}"


def parse_price(text):
    """Pence from a typed price ("4.49", "£4.49"), or None."""
    s = re.sub(r"[£,\s]", "", str(text or ""))
    if not re.fullmatch(r"\d+(\.\d{1,2})?", s):
        return None
    p = int(round(float(s) * 100))
    return p if p > 0 else None


def ladder_up(p):
    """Up onto the next .49 or .99, never below £0.99 — the house ladder."""
    if p is None or p <= 0:
        return None
    p = max(99, int(-(-p // 1)))
    whole, rem = divmod(p, 100)
    if rem <= 49:
        return max(99, whole * 100 + 49)
    return whole * 100 + 99


# ------------------------------------------------------------------ from the job

def game_of(job):
    return carduploader_api.game_of_tcg(variants.job_tcg(job))


def language_of(job):
    tcg = _norm(variants.job_tcg(job))
    for lang in LANGUAGES[1:]:
        if lang.lower() in tcg:
            return lang
    return "English"


_NUMBER = re.compile(r"\s+#?[A-Za-z]{0,4}\d{1,4}[a-z]?\s*/\s*[A-Za-z]{0,4}\d{1,4}\b.*$"
                     r"|\s+\b[A-Z]{2,5}-?[A-Z]{0,2}\d{2,4}\b.*$")


def name_from_title(title):
    """The card's name off a title, when the job has no cardName: up to its number."""
    t = str(title or "").strip()
    cut = _NUMBER.sub("", t)
    return cut if cut and cut != t else ""


def listing_conditions(job, final, game, capped=False, holds=False):
    """
    {sku: the LISTING condition} from final grades — the same reading the
    change file uses. `holds` puts cards on HOLD in too, as HOLD.
    """
    from . import audits, grading
    out = {}
    for c in variants.job_cards(job):
        g = final.get(c.get("sku", ""))
        if not g or g == grading.HOLD:
            if g and holds:
                out[c["sku"]] = grading.HOLD
            continue
        vintage = grading.is_vintage(game, c.get("year"), c.get("setName", ""))
        out[c["sku"]] = audits.apply_cap(grading.listing_grade(g, game, vintage), capped)
    return out


def row_from_card(c, game, language, condition=None, variant=None):
    from . import grading
    # On HOLD: not a grade, so the condition stays CardUploader's — and
    # nothing about the card goes in the change file.
    held = condition == grading.HOLD
    if held:
        condition = None
    imgs = c.get("imageUrls") or {}
    title = str(c.get("title") or "")
    name = str(c.get("cardName") or c.get("name") or "").strip() or name_from_title(title)
    return {
        "sku": str(c.get("sku") or ""),
        "title": title,
        "name": name,
        "name_guessed": not (c.get("cardName") or c.get("name")),
        "number": str(c.get("cardnumber") or c.get("cardNumber") or c.get("number") or ""),
        "set": str(c.get("setName") or c.get("set") or ""),
        # The printing a person chose (Grade by eye or Variants) wins over
        # CardUploader's: the card is priced as what it will be listed as.
        "variant": (variant or " ".join(filter(None, [str(c.get("variant") or ""),
                                                      str(c.get("finish") or "")]))).strip(),
        "variant_chosen": bool(variant) and variant != (c.get("variant") or ""),
        "year": str(c.get("year") or ""),
        "game": game,
        "language": language,
        "condition": (condition or c.get("condition") or "NM"),
        "graded": bool(condition),
        "held": held,
        # What CardUploader has now, so a grade or printing that differs reads
        # as a change on screen and in the change file's count.
        "cu_condition": str(c.get("condition") or "").upper(),
        "cu_variant": str(c.get("variant") or ""),
        "current": pence(c.get("price")),
        "listed": (c.get("status") or "").lower() == "listed",
        "inventory_id": c.get("inventoryId") or "",
        "image": imgs.get("front") or "",
        "image_db": c.get("databaseImageUrl") or "",
        # CardUploader's listing key: one card, printing and condition. Copies
        # sharing it go up as ONE listing; `reuse` says the key is already
        # live from an earlier job — the card joins that listing at its price.
        "catalog_sku": str(c.get("catalogSku") or ""),
        "joins": bool(c.get("reuse")),
        "join_price": _join_price(c),
        "copy_of": "",
        "comps": None,
        "price": None,
        "price_source": None,
        "picks": None,
        "picks_price": None,
        "checked_at": None,
        "in_hand_at": None,
        "vote": None,
        "note": "",
    }


def _join_price(c):
    """The price of the listing a card joins: CardUploader's reuse values, else its 'previous' fill."""
    reuse = c.get("reuse") or {}
    p = pence(((reuse.get("values") or {}) if isinstance(reuse, dict) else {}).get("price"))
    fill = c.get("priceFill") or {}
    if p is None and isinstance(fill, dict) and fill.get("source") == "previous":
        p = pence(fill.get("price"))
    return p


def link_copies(rows):
    """
    Rows sharing a catalogue SKU are one listing. If any of them joins a live
    listing they all do (it is one key). Otherwise the first by SKU is the one
    priced and the rest are its copies (`copy_of`), which take its price.

    CardUploader's key is for the condition and printing IT has. A card your
    grade or printing changes will not be under that key once pushed: it
    leaves the listing, and is one with only the copies changed the same way.
    A card on HOLD is nobody's copy, and nobody is its.
    """
    groups = {}
    by_sku = {r["sku"]: dict(r, copy_of="") for r in rows}
    for r in by_sku.values():
        if not r.get("catalog_sku") or r.get("held"):
            continue
        moved = (condition_change(r), printing_change(r).lower())
        if any(moved):
            r.update(joins=False, join_price=None)
        groups.setdefault((r["catalog_sku"], *moved), []).append(r["sku"])
    for skus in groups.values():
        members = [by_sku[s] for s in sorted(skus, key=_sku_key)]
        if any(m.get("joins") for m in members):
            price = next((m["join_price"] for m in members if m.get("join_price") is not None), None)
            for m in members:
                m.update(joins=True, join_price=m.get("join_price") if m.get("join_price") is not None
                         else price)
            continue
        for m in members[1:]:
            m["copy_of"] = members[0]["sku"]
    return [by_sku[r["sku"]] for r in rows]


def condition_change(r):
    """The listing grade, when it differs from CardUploader's condition; else ''."""
    if r.get("graded") and r.get("cu_condition") and str(r["condition"]).upper() != r["cu_condition"]:
        return str(r["condition"]).upper()
    return ""


def printing_change(r):
    """The chosen printing, when it differs from CardUploader's; else ''."""
    return r["variant"] if r.get("variant_chosen") else ""


def needs_price(r):
    """Whether a row is priced at all: not on HOLD, joining a live listing, or a copy of another row."""
    return not r.get("held") and not r.get("joins") and not r.get("copy_of")


def new_batch(job, job_path="", grades=None, settings=None, printings=None):
    """
    A fresh batch from a job; `grades` is {sku: listing condition} and
    `printings` {sku: the printing a person chose} (variants.chosen_variants).
    """
    game, language = game_of(job), language_of(job)
    grades, printings = grades or {}, printings or {}
    rows = link_copies([row_from_card(c, game, language, grades.get(c.get("sku")),
                                      printings.get(c.get("sku")))
                        for c in variants.job_cards(job) if c.get("sku")])
    s = {"any_language": False, "overseas": False, "depth": 3}
    s.update(settings or {})
    return {"version": VERSION, "kind": KIND, "jobId": job.get("jobId") or "",
            "jobName": job.get("jobName") or "", "tcg": variants.job_tcg(job), "game": game,
            "language": language, "job_path": job_path, "created": _now(), "updated": _now(),
            "settings": s, "rows": rows, "log": []}


def merge_job(batch, job, grades=None, printings=None):
    """
    The job fetched again: CardUploader's own fields refresh (title, price,
    listed, the grade), every row's work stays, a new card is added and a card
    the job no longer has is dropped and named. Returns (batch, added, gone).
    """
    grades, printings = grades or {}, printings or {}
    by_sku = {r["sku"]: r for r in batch["rows"]}
    fresh = [row_from_card(c, batch["game"], batch["language"], grades.get(c.get("sku")),
                           printings.get(c.get("sku")))
             for c in variants.job_cards(job) if c.get("sku")]
    rows, added = [], []
    for f in fresh:
        old = by_sku.get(f["sku"])
        if old is None:
            rows.append(f)
            added.append(f["sku"])
            continue
        keep = dict(old)
        for k in ("title", "name", "name_guessed", "number", "set", "year",
                  "current", "listed", "inventory_id", "image", "image_db", "variant_chosen",
                  "catalog_sku", "joins", "join_price", "cu_condition", "cu_variant", "held"):
            keep[k] = f.get(k)
        if f["variant"] != old.get("variant"):
            # Another printing is another card: its comps were for the old one.
            keep.update(variant=f["variant"], in_hand_at=None)
            keep = _drop_comps(keep)
        if f["graded"] and f["condition"] != old.get("condition"):
            # A new grade is a different product: its comps were for the old one.
            keep.update(condition=f["condition"], graded=True, in_hand_at=None)
            keep = _drop_comps(keep)
        elif not f["graded"] and old.get("graded"):
            # The grade was taken back: CardUploader's condition again.
            keep.update(condition=f["condition"], graded=False)
            if f["condition"] != old.get("condition"):
                keep = _drop_comps(keep)
        if old.get("follows") and (keep["condition"], keep["variant"]) != (
                old.get("condition"), old.get("variant")):
            # Its price was set for the copy it followed: a different card now.
            keep.update(price=None, price_source=None, follows="")
        rows.append(keep)
    gone = sorted(set(by_sku) - {f["sku"] for f in fresh})
    batch = dict(batch, rows=link_copies(rows), updated=_now())
    return batch, added, gone


def _drop_comps(r):
    from_comps = r.get("price_source") == "comps"
    return dict(r, comps=None, picks=None, picks_price=None, checked_at=None,
                price=None if from_comps else r.get("price"),
                price_source=None if from_comps else r.get("price_source"))


# ------------------------------------------------------------------ asking Comp Finder

# How CardUploader titles change when a card's printing or condition does —
# the extension's swapVariant / swapCondition (extension/lib/push.js), so the
# card is SEARCHED by the title it will have once the change file is applied.
VARIANT_SPELLINGS = {
    "reverse holofoil": ["Reverse Holofoil", "Reverse Holo"],
    "holofoil": ["Holofoil", "Holo"],
    "1st edition": ["1st Edition", "1st Ed"],
    "unlimited": ["Unlimited"],
    "normal": ["Normal"],
    "cosmos holofoil": ["Cosmos Holofoil", "Cosmos Holo", "Cosmos"],
    "1st edition holofoil": ["1st Edition Holofoil", "1st Edition Holo"],
    "unlimited holofoil": ["Unlimited Holofoil", "Unlimited Holo"],
}
SILENT_VARIANTS = {"normal", "unlimited"}
CODE_AT_END = re.compile(r"(\s)(NM|LP|MP|HP|DMG)\s*$")


def _spellings(variant):
    key = str(variant or "").strip().lower()
    return sorted(VARIANT_SPELLINGS.get(key) or [str(variant or "").strip()], key=len, reverse=True)


def swap_variant(title, old, new):
    """The title with the old printing's words swapped for the new one's, or None if it can't be."""
    new_words = _spellings(new)[0]
    for sp in _spellings(old):
        rx = re.compile(r"(^|\s)" + re.escape(sp) + r"(?=\s|$)", re.I)
        if sp and rx.search(title):
            return rx.sub(lambda m: m.group(1) + new_words, title, count=1)
    if str(old or "").strip().lower() in SILENT_VARIANTS and CODE_AT_END.search(title):
        return CODE_AT_END.sub(lambda m: f" {new_words}{m.group(1)}{m.group(2)}", title, count=1)
    return None


def swap_condition(title, code):
    if not CODE_AT_END.search(title):
        return None
    return CODE_AT_END.sub(lambda m: m.group(1) + code, title, count=1)


def listing_title(r):
    """
    The title the card will have in CardUploader once its printing and grade
    are applied — what it is priced by. Where the extension could not make
    the swap either (it refuses that card), the printing's own words are at
    least taken out, so a reverse holo's title never prices a plain copy.
    """
    title = str(r.get("title") or "")
    new_v = printing_change(r)
    if new_v:
        swapped = swap_variant(title, r.get("cu_variant"), new_v)
        if swapped is None:
            for sp in _spellings(r.get("cu_variant")):
                title = re.sub(r"(^|\s)" + re.escape(sp) + r"(?=\s|$)", r"\1", title, flags=re.I)
            title = " ".join(title.split())
        else:
            title = swapped
    code = condition_change(r)
    if code:
        title = swap_condition(title, code) or title
    return title


def card_for_row(r, settings):
    """The fields-form card Comp Finder prices: the card, its condition, which sales count."""
    return {"sku": r["sku"], "name": r["name"], "number": r["number"], "set": r["set"],
            "variant": r["variant"], "condition": r["condition"], "language": r["language"],
            "game": r["game"], "year": r["year"], "title": listing_title(r),
            "current_price": pounds(r["current"]),
            "any_language": bool(settings.get("any_language")),
            "overseas": bool(settings.get("overseas"))}


# ------------------------------------------------------------------ the same card in several batches

#: What a card takes from the copy it follows. Its own batch's file holds it
#: all, so that batch can still be opened, written and pushed on its own.
FOLLOWED = ("comps", "price", "price_source", "picks", "picks_price", "checked_at")


def _question(r, settings):
    """What Comp Finder is asked about a row: two rows asking the same thing get one answer."""
    card = card_for_row(r, settings)
    return tuple(str(v).strip().lower() for k, v in card.items() if k not in ("sku", "current_price"))


def link_across(batches, was=None):
    """
    {sku: the sku it follows} for cards Comp Finder would be asked about twice,
    among batches open together. A copy already priced leads, so nothing is
    asked again; a leader in `was` (the last answer) stays one. Two you have
    priced differently are left apart, as is a card already listed.
    """
    groups, leads = {}, set((was or {}).values())
    for b in batches:
        for r in b["rows"]:
            if needs_price(r) and not r.get("listed") and r.get("name") and r.get("number"):
                groups.setdefault(_question(r, b["settings"]), []).append(r)

    def decided(r):
        return r.get("price") is not None and (r.get("price_source") in ("typed", "picks")
                                               or bool(r.get("checked_at")))
    out = {}
    for rows in groups.values():
        lead = min(rows, key=lambda r: (not decided(r), r["sku"] not in leads, r.get("comps") is None))
        for r in rows:
            if r is not lead and not (decided(r) and r["price"] != lead["price"]):
                out[r["sku"]] = lead["sku"]
    return out


def follow(batch, twins, by_sku):
    """`batch` with each row in `twins` holding what the row it follows has (`by_sku`, any batch's)."""
    rows = []
    for r in batch["rows"]:
        lead = by_sku.get(twins.get(r["sku"]))
        if lead is not None:
            has = dict({k: lead.get(k) for k in FOLLOWED}, follows=lead["sku"])
            if any(r.get(k) != v for k, v in has.items()):
                r = dict(r, **has)
        rows.append(r)
    if all(a is b for a, b in zip(rows, batch["rows"])):
        return batch
    return dict(batch, rows=rows, updated=_now())


def as_copies(rows, twins):
    """Rows as one list shows them: a card in `twins`, and its own copies, are copies of the one it follows."""
    out = []
    for r in rows:
        if r["sku"] in twins:
            r = dict(r, copy_of=twins[r["sku"]], **dict.fromkeys(FOLLOWED))
        elif r.get("copy_of") in twins:
            r = dict(r, copy_of=twins[r["copy_of"]])
        out.append(r)
    return out


def sale_id(s):
    return str(s.get("item_id") or s.get("url") or f"{s.get('title')}|{s.get('total')}|{s.get('date') or ''}")


def short_reason(code):
    if code in REASON_SHORT:
        return REASON_SHORT[code]
    return re.sub(r"([a-z])([A-Z])", r"\1 \2", str(code or "left out")).lower()


def evidence_from(result):
    """Every sale an answer found: counted first, then left out (near misses first), capped."""
    counted = [{"id": sale_id(s), "item_id": s.get("item_id") or "", "title": s.get("title") or "", "price": s.get("price"),
                "postage": s.get("postage"), "total": s.get("total"), "date": s.get("date"),
                "url": s.get("url"), "counted": True, "reason_code": None,
                "reason": ("overseas, counted" if s.get("put_back_reason") == "nonUkLocation"
                           else "high postage, counted") if s.get("put_back") else ""}
               for s in (result or {}).get("sales") or []]
    out = [{"id": sale_id(s), "item_id": s.get("item_id") or "", "title": s.get("title") or "", "price": s.get("price"),
            "postage": s.get("postage"), "total": s.get("total"), "date": s.get("date"),
            "url": s.get("url"), "counted": False, "reason_code": s.get("reason"),
            "reason": short_reason(s.get("reason")) + (f" ({s['detail']})" if s.get("detail") else "")}
           for s in (result or {}).get("excluded") or []]
    seen, allv = set(), []
    for e in counted + out:
        if e["id"] in seen:
            continue
        seen.add(e["id"])
        allv.append(e)
    keep = [e for e in allv if e["counted"]]
    rest = sorted((e for e in allv if not e["counted"]),
                  key=lambda e: 1 if e["reason_code"] in OTHER_CARD else 0)
    return keep + rest[:max(0, EVIDENCE_CAP - len(keep))]


def comps_from_result(x, r):
    """What a row keeps from one card's answer."""
    x = x or {}
    flags = x.get("flags") or {}
    search = [{"rung": s.get("rung"), "query": s.get("query"), "fetched": s.get("fetched"),
               "added": s.get("added"), "error": s.get("error")} for s in x.get("search") or []]
    pp = x.get("suggested_pence")
    if pp is None and x.get("suggested_price") is not None:
        pp = pence(x.get("suggested_price"))
    return {
        "pence": pp,
        "engine_pence": pence(x.get("engine_price")),
        "n": x.get("n_comps"),
        "confidence": x.get("confidence"),
        "decision": x.get("decision") or ("hold" if x.get("error") else None),
        "reason": x.get("decision_reason") or x.get("error") or "",
        "flags": sorted(k for k, v in flags.items() if v) if isinstance(flags, dict) else list(flags),
        "evidence": evidence_from(x),
        "search": search,
        "fetched": sum((s.get("added") or 0) for s in search) if search else None,
        "query": x.get("query") or "",
        "rule_key": x.get("rule_key") or "",
        "rule": x.get("rule"),
        "last_sold": x.get("last_sold"),
        "condition": r["condition"],
        "error": x.get("error") or "",
        "priced_at": _now(),
    }


def still_asked(r, settings, card):
    """
    Whether `card` (what Comp Finder was asked) is still what row `r` is. A
    card graded or re-printed while its answer was on the way is not: the
    answer is another condition's price.
    """
    now = card_for_row(r, settings)
    return all(now[k] == card.get(k) for k in now if k != "current_price")


def apply_results(batch, by_sku, asked=None):
    """
    Put answers on rows. A price you typed or set from picks stays; one that
    was only the old sold-comps figure follows the new one. New sales drop the
    old picks and any Checked mark. With `asked` ({sku: the card sent}), an
    answer to a question the row has since moved on from is left off it.
    """
    rows = []
    for r in batch["rows"]:
        x = by_sku.get(r["sku"])
        if x is not None and asked is not None and r["sku"] in asked \
                and not still_asked(r, batch["settings"], asked[r["sku"]]):
            x = None
        if x is None:
            rows.append(r)
            continue
        c = comps_from_result(x, r)
        follows = r.get("price") is None or r.get("price_source") == "comps"
        r = dict(r, comps=c, picks=None, picks_price=None, checked_at=None)
        if follows:
            r.update(price=c["pence"], price_source="comps" if c["pence"] is not None else None)
        rows.append(r)
    return dict(batch, rows=rows, updated=_now())


def row_for_server(r):
    """A row as /api/price-rules and /api/price-feedback take it (cardcropper-api.js)."""
    c = r.get("comps") or {}
    return {"sku": r["sku"], "title": r["title"], "number": r["number"], "set": r["set"],
            "rule_key": c.get("rule_key") or "", "price": pounds(r.get("price")),
            "comps": {"price": pounds(c.get("pence")), "confidence": c.get("confidence"),
                      "decision": c.get("decision"),
                      "evidence": [{"title": e["title"], "price": e["price"], "postage": e["postage"],
                                    "total": e["total"], "counted": e["counted"],
                                    "reason_code": e.get("reason_code")}
                                   for e in c.get("evidence") or []]}}


# ------------------------------------------------------------------ picks

def chosen(r):
    """The sales a price is run over: your picks, else what the filter counted."""
    ev = (r.get("comps") or {}).get("evidence") or []
    if r.get("picks") is None:
        return [e for e in ev if e["counted"]]
    on = set(r["picks"])
    return [e for e in ev if e["id"] in on]


def picks_differ(r):
    if r.get("picks") is None:
        return False
    ev = (r.get("comps") or {}).get("evidence") or []
    return set(r["picks"]) != {e["id"] for e in ev if e["counted"]}


def reprice_item(r):
    """What `house_api.reprice` needs for one row's picks."""
    return {"id": r["sku"], "condition": r["condition"], "game": r["game"],
            "sales": [{"price": e["price"], "postage": e["postage"]} for e in chosen(r)]}


def set_picks(batch, sku, picks, answer=None):
    """Your picks for a row, with Comp Finder's reprice `answer` once it is back."""
    def f(r):
        if picks is None or not picks_differ(dict(r, picks=list(picks))):
            return dict(r, picks=None, picks_price=None)
        pp = None
        if answer is not None:
            pp = {"pence": answer.get("suggested_pence"), "n": answer.get("n"),
                  "method": answer.get("method")}
        return dict(r, picks=list(picks), picks_price=pp)
    return _map(batch, {sku}, f)


def comps_shown(r):
    """(pence, n, picked, counted_pence): the sold-comps figure a row shows."""
    c = r.get("comps")
    if not c:
        return None, None, False, None
    if picks_differ(r) and r.get("picks_price"):
        pp = r["picks_price"]
        return pp.get("pence"), pp.get("n"), True, c.get("pence")
    return c.get("pence"), c.get("n"), False, c.get("pence")


def use_picks_price(batch, sku):
    """"Use this price": the figure your picks make becomes the row's price."""
    def f(r):
        p, _, picked, _ = comps_shown(r)
        if p is None:
            return r
        return dict(r, price=p, price_source="picks" if picked else "comps")
    return _map(batch, {sku}, f)


# ------------------------------------------------------------------ status

def is_thin(r):
    c = r.get("comps")
    if not c:
        return False
    if c.get("error"):
        return True
    if c.get("decision"):
        return c["decision"] != "apply"
    return c.get("confidence") in ("low", "Low", "none", "None") or bool(c.get("flags"))


def status(r):
    if r.get("held"):
        return "hold"
    if r.get("joins"):
        return "joins"
    if r.get("copy_of"):
        return "copy"
    c = r.get("comps")
    if c is None and r.get("price") is None:
        return "unpriced"
    if c and c.get("error") and r.get("price") is None:
        return "failed"
    if r.get("price") is None:
        return "needsprice"
    if r["price"] < 99:
        return "toolow"
    # A "check first" figure nobody has looked at. Typing a price or using
    # your picks IS looking at it.
    if r.get("price_source") == "comps" and is_thin(r) and not r.get("checked_at"):
        return "thin"
    if r.get("current") is not None and r["price"] == r["current"]:
        return "same"
    return "checked" if is_thin(r) else "ready"


def change_pence(r):
    if r.get("price") is None or r.get("current") is None:
        return None
    return r["price"] - r["current"]


# ------------------------------------------------------------------ edits

def _map(batch, skus, f):
    skus = set(skus)
    rows = [f(r) if r["sku"] in skus else r for r in batch["rows"]]
    return dict(batch, rows=rows, updated=_now())


def lead_of(batch, sku):
    """The row a price is set on: a copy's first copy; None for a card joining a listing."""
    by_sku = {r["sku"]: r for r in batch["rows"]}
    r = by_sku.get(sku)
    if r is None or r.get("joins"):
        return None
    return by_sku.get(r.get("copy_of")) or r


def set_price(batch, sku, p):
    """
    A price you typed (pence), or None to clear it. On a copy it is set on
    the first copy, which they all follow; a card joining a live listing
    takes none — the listing keeps its price.
    """
    lead = lead_of(batch, sku)
    if lead is None:
        return batch
    return _map(batch, {lead["sku"]},
                lambda r: dict(r, price=p, price_source="typed" if p is not None else None, follows=""))


def mark_checked(batch, skus, on=True):
    def f(r):
        if on:
            return dict(r, checked_at=r.get("checked_at") or _now()) if is_thin(r) else r
        return dict(r, checked_at=None)
    return _map(batch, skus, f)


def bulk(batch, skus, op, value=None):
    """
    A bulk edit on the given rows (already narrowed to ticked AND on screen).
    ops: comps, compsPct (value = ±pct), price (value = pence), ladder,
    current, clear, check, uncheck, inhand, notinhand.
    """
    if op in ("inhand", "notinhand"):       # about the card itself, so copies and joins too
        return _map(batch, skus, lambda r: dict(r, in_hand_at=_now() if op == "inhand" else None))
    priced = {r["sku"] for r in batch["rows"] if needs_price(r)}
    skus = [s for s in skus if s in priced]
    if op == "check":
        return mark_checked(batch, skus, True)
    if op == "uncheck":
        return mark_checked(batch, skus, False)

    def f(r):
        shown = comps_shown(r)[0]
        if op == "comps":
            return dict(r, price=shown, price_source="picks" if comps_shown(r)[2] else "comps") \
                if shown is not None else r
        if op == "compsPct":
            if shown is None or value is None:
                return r
            return dict(r, price=ladder_up(shown * (1 + value / 100)), price_source="typed")
        if op == "price":
            return dict(r, price=value, price_source="typed") if value and value >= 99 else r
        if op == "ladder":
            return dict(r, price=ladder_up(r["price"]), price_source="typed") \
                if r.get("price") is not None else r
        if op == "current":
            return dict(r, price=r["current"], price_source="typed") if r.get("current") else r
        if op == "clear":
            return dict(r, price=None, price_source=None)
        return r
    return _map(batch, skus, f)


def set_settings(batch, any_language=None, overseas=None):
    """Which sales count changed: every row's comps were for the old choice, so they go."""
    s = dict(batch["settings"])
    changed = False
    for k, v in (("any_language", any_language), ("overseas", overseas)):
        if v is not None and bool(v) != bool(s.get(k)):
            s[k] = bool(v)
            changed = True
    if not changed:
        return batch
    return dict(batch, settings=s, rows=[_drop_comps(r) for r in batch["rows"]], updated=_now())


# ------------------------------------------------------------------ the view

def shown_price(rows, r):
    """(pence, where it comes from) a row will list at: its own, its first copy's, or the listing it joins."""
    if r.get("joins"):
        return r.get("join_price"), "joins"
    if r.get("copy_of"):
        lead = next((x for x in rows if x["sku"] == r["copy_of"]), None)
        return (lead or {}).get("price"), "copy"
    return r.get("price"), "own"


def sends(rows, r):
    """Whether the change file carries a price for this row."""
    if r.get("joins") or r.get("held"):
        return False
    lead = next((x for x in rows if x["sku"] == r["copy_of"]), None) if r.get("copy_of") else r
    if lead is None or status(lead) not in SENDABLE:
        return False
    return lead.get("price") is not None and lead["price"] != r.get("current")


def in_hand_due(rows):
    """
    SKUs of NM cards going up at £15 or more and not marked checked in hand —
    by the condition each lists at and the price it lists at. Every copy
    counts: each is its own card to look at.
    """
    from . import grading
    return [r["sku"] for r in rows
            if not r.get("held") and not r.get("listed") and not r.get("in_hand_at")
            and grading.needs_in_hand(str(r.get("condition") or "").upper(),
                                      pounds(shown_price(rows, r)[0]))]


def filter_rows(rows, flt="all", q=""):
    words = _norm(q).split()
    due = set(in_hand_due(rows)) if flt == "inhand" else ()
    out = []
    for r in rows:
        st = status(r)
        if flt == "changes":
            if not sends(rows, r):
                continue
        elif flt == "inhand":
            if r["sku"] not in due:
                continue
        elif flt == "thin":
            if st != "thin":
                continue
        elif flt != "all" and st != flt:
            continue
        if words:
            hay = _norm(" ".join(str(r.get(k) or "") for k in
                                 ("sku", "title", "name", "number", "set", "variant", "condition")))
            if not all(w in hay for w in words):
                continue
        out.append(r)
    return out


def _sku_key(sku):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(sku))]


def sort_rows(rows, sort="attention"):
    rank = {"failed": 0, "unpriced": 1, "needsprice": 1, "toolow": 1, "thin": 2,
            "checked": 3, "ready": 3, "same": 4, "copy": 5, "joins": 6, "hold": 7}
    keyf = {
        "attention": lambda r: (rank.get(status(r), 5), _sku_key(r["sku"])),
        "sku": lambda r: _sku_key(r["sku"]),
        "name": lambda r: (_norm(r["title"]), _sku_key(r["sku"])),
        "price-desc": lambda r: (-(r.get("price") if r.get("price") is not None else -1), _sku_key(r["sku"])),
        "comps-desc": lambda r: (-(comps_shown(r)[0] if comps_shown(r)[0] is not None else -1),
                                 _sku_key(r["sku"])),
        "change-desc": lambda r: (-abs(change_pence(r) or 0), _sku_key(r["sku"])),
    }.get(sort) or (lambda r: _sku_key(r["sku"]))
    return sorted(rows, key=keyf)


def ticked_on_screen(ticked, shown):
    """The rows ticked AND on screen — the only rows a bulk edit may touch."""
    on = set(ticked or ())
    return [r["sku"] for r in shown if r["sku"] in on]


def totals(rows):
    """`cards` is the rows to price — not a card joining a listing, not a second copy."""
    t = {"cards": 0, "rows": len(rows), "priced": 0, "value": 0, "by_status": {}, "changes": 0,
         "to_check": 0, "joins": 0, "copies": 0, "held": 0}
    for r in rows:
        st = status(r)
        t["by_status"][st] = t["by_status"].get(st, 0) + 1
        if st == "hold":
            t["held"] += 1
            continue
        p, _ = shown_price(rows, r)
        if p is not None:
            t["value"] += p
        if sends(rows, r):
            t["changes"] += 1
        if st == "joins":
            t["joins"] += 1
            continue
        if st == "copy":
            t["copies"] += 1
            continue
        t["cards"] += 1
        if r.get("price") is not None:
            t["priced"] += 1
        if st == "thin":
            t["to_check"] += 1
    return t


def summary_line(rows):
    t = totals(rows)
    parts = [f"{t['rows']} cards", f"{t['priced']} of {t['cards']} to price priced",
             f"value {money(t['value'])}"]
    conds = sum(1 for r in rows if condition_change(r))
    prints = sum(1 for r in rows if printing_change(r) and not r.get("held"))
    if conds or prints:
        parts.append(" and ".join(filter(None, [f"{conds} condition change(s)" if conds else "",
                                                f"{prints} printing change(s)" if prints else ""])))
    if t["joins"]:
        parts.append(f"{t['joins']} join a listing")
    if t["copies"]:
        parts.append(f"{t['copies']} copies follow their first")
    if t["held"]:
        parts.append(f"{t['held']} on HOLD")
    if t["to_check"]:
        parts.append(f"{t['to_check']} to check")
    due = len(in_hand_due(rows))
    if due:
        parts.append(f"{due} NM £15+ to check in hand")
    if t["changes"]:
        parts.append(f"{t['changes']} price change(s) ready")
    return " · ".join(parts)


def stage(batch):
    """Where a batch has got to, for the list of batches."""
    t = totals(batch["rows"])
    if not t["cards"]:
        return "All on HOLD" if t["held"] and t["held"] == t["rows"] else "Empty"
    n_priced = sum(1 for r in batch["rows"] if needs_price(r)
                   and (r.get("comps") or r.get("price") is not None))
    if not n_priced:
        return "Not priced"
    if n_priced < t["cards"]:
        return f"{n_priced} of {t['cards']} priced"
    if t["to_check"]:
        return f"{t['to_check']} to check"
    return "Ready to push" if t["changes"] else "Up to date"


# ------------------------------------------------------------------ the change file

def price_changes(batch):
    """
    Change-file entries: every Ready or Checked row whose price differs from
    CardUploader's. Returns (changes, held) where held is [(sku, why)].
    """
    changes, held = [], []
    rows = batch["rows"]
    by_sku = {r["sku"]: r for r in rows}
    for r in rows:
        st = status(r)
        if st == "joins":
            continue                    # the listing keeps its own price
        if st == "copy":
            lead = by_sku.get(r["copy_of"]) or {}
            lst = status(lead)
            if lst not in SENDABLE and lst != "same":
                held.append((r["sku"], f"copy of {r['copy_of']}: {STATUS_TEXT.get(lst, lst)}"))
                continue
            if lead.get("price") is None or lead["price"] == r.get("current"):
                continue
            changes.append(variants.change(r["sku"], "price", pounds(lead["price"]),
                                           old=pounds(r["current"]) if r.get("current") is not None
                                           else "", inventory_id=r.get("inventory_id", ""),
                                           listed=r.get("listed"),
                                           why=f"same listing as {r['copy_of']}"))
            continue
        if st == "same":
            continue
        if st not in SENDABLE:
            held.append((r["sku"], STATUS_TEXT.get(st, st)))
            continue
        if not change_pence(r) and r.get("current") is not None:
            continue
        if batch.get("game") == "yugioh" and r["price"] < int(variants.YGO_MIN_PRICE * 100):
            held.append((r["sku"], "below the Yu-Gi-Oh minimum"))
            continue
        c = r.get("comps") or {}
        why = {"typed": "your price", "picks": "your picks"}.get(r.get("price_source"),
                                                                f"house price, {c.get('n') or 0} sale(s)")
        if st == "checked" and r.get("price_source") == "comps":
            why += ", checked"
        changes.append(variants.change(r["sku"], "price", pounds(r["price"]),
                                       old=pounds(r["current"]) if r.get("current") is not None else "",
                                       inventory_id=r.get("inventory_id", ""),
                                       listed=r.get("listed"), why=why))
    return changes, held


# ------------------------------------------------------------------ the file

def path_for(job_path, job_name=""):
    folder = os.path.dirname(os.path.abspath(job_path))
    name = job_name or os.path.splitext(os.path.basename(job_path))[0].replace("job-", "")
    return os.path.join(folder, f"pricebatch-{name}.json")


def save(batch, path):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(batch, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    os.replace(tmp, path)
    return path


#: One file holding several jobs' change files, for one pick in the extension.
TOGETHER_KIND = "cardcropper-changes-set"
TOGETHER_FILE = "push-together.json"


def write_together(paths, folder):
    """
    `push-together.json`: the change files at `paths`, whole and in order, so
    several jobs go to the extension as one file. Written over each time.
    """
    files = []
    for p in paths:
        with open(p, encoding="utf-8") as fh:
            files.append(json.load(fh))
    os.makedirs(folder, exist_ok=True)
    return save({"kind": TOGETHER_KIND, "version": VERSION, "written": _now(), "files": files},
                os.path.join(folder, TOGETHER_FILE))


def load(path):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if data.get("kind") != KIND:
        raise ValueError(f"{os.path.basename(path)} is not a price batch")
    return data


def log(batch, text):
    entry = {"at": _now(), "text": text}
    return dict(batch, log=(batch.get("log") or [])[-199:] + [entry])
