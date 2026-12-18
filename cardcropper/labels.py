"""
Stream labels: one small sticky label per card, for the cards going on a
live stream — name, set, number, language and year, and the condition in a
black badge — printed on a label printer at 51 x 25 mm.

The labels come straight from a CardUploader job and the grades made on it
(Grade by eye, Price batches, the Grade tab: `grades-<job>.csv` beside the
job), so the CSV export and a separate session to lay labels out are no
longer needed. The condition on a label is the LISTING condition, read the
way the change file reads it — vintage NM lists as LP, and an audit cap
applies — so the label on the card says what the listing says.

A label is laid out exactly as the labels made by hand were (51 x 25 mm,
Helvetica, the badge bottom right). Text that is too long is made smaller
down to a floor, then shortened with an ellipsis, so one long set name never
pushes into the next line or off the label.

The PDF is written here, with nothing installed: one page per label, the
two Helvetica faces every PDF reader carries, and a table of their widths
so text is measured exactly as the printer will draw it. Text is encoded as
Windows-1252 (what those fonts read); a character outside it — a Japanese
name, say — is replaced by its nearest plain letter, or "?" where there is
none, and `unprintable()` says which labels that touched.

Corrections typed on the Stream labels page (a missing set code, the
language of a Chinese card in an English job) are kept per job in
`labels-<job>.json` beside it, so making the labels again keeps them.
"""

import json
import os
import re
import unicodedata

from . import grading, variants

PT_PER_MM = 72 / 25.4

#: The label everything is laid out for, in mm.
DEFAULT_SIZE = (51.0, 25.0)

#: The layout, in points on a 51 x 25 mm label: measured off the labels
#: made by hand. (x, baseline y, largest size, smallest size).
_BASE_W, _BASE_H = 51 * PT_PER_MM, 25 * PT_PER_MM
MARGIN = 2.267717
NAME = (53.85827, 13.0, 9.0)
SET = (41.95276, 8.75, 6.0)
NUMBER = (31.74803, 8.0, 6.0)
LANGUAGE = (10.20472, 10.0, 7.0)
#: The condition badge: left, bottom, right, top, corner radius, text size.
BADGE = (99.77953, 5.102362, 136.6299, 22.11024, 1.56693, 13.0)
#: Where the badge text's baseline sits below the badge's middle, per point of size.
BADGE_DROP = 0.3053
#: Gap kept between the language line and the badge.
BADGE_GAP = 3.0

#: Adjustments to the layout, for a printer that cannot print right to the
#: edge or does not feed the label square: space kept clear on each side
#: (mm — the label's content is squeezed into what is left), the text's size
#: (% of the hand-made label's) and a nudge of everything (mm, + is right / up).
NO_ADJUST = {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0, "text": 100.0,
             "shift_x": 0.0, "shift_y": 0.0}
#: What the app starts from: a little clear on the left and right, where label
#: printers most often clip. Change it on the Stream labels page (Layout…).
DEFAULT_ADJUST = dict(NO_ADJUST, left=1.5, right=1.0)
_ADJUST_LIMITS = {"left": (0, 10), "right": (0, 10), "top": (0, 8), "bottom": (0, 8),
                  "text": (50, 150), "shift_x": (-5, 5), "shift_y": (-5, 5)}


def clean_adjust(adjust):
    """`adjust` with every key present, each a number within its limits."""
    out = dict(NO_ADJUST)
    for k, (lo, hi) in _ADJUST_LIMITS.items():
        try:
            v = float((adjust or {}).get(k, out[k]))
        except (TypeError, ValueError):
            continue
        out[k] = max(lo, min(hi, v))
    return out


def saved_adjust():
    """The layout adjustments kept in the app's settings, else DEFAULT_ADJUST."""
    from . import folders
    saved = folders.load_settings().get("labels_adjust")
    return clean_adjust(saved if isinstance(saved, dict) else DEFAULT_ADJUST)


def save_adjust(adjust):
    from . import folders
    folders.save_settings(labels_adjust=clean_adjust(adjust))


FIELDS = ("sku", "name", "set", "number", "finish", "language", "year", "condition", "flaws",
          "qty")
EDITABLE = ("name", "set", "number", "finish", "language", "year", "condition", "flaws", "qty")

#: Most copies of one label in a run — a typo of 10000 for 100 is refused,
#: not printed.
MAX_QTY = 2000

#: Widths per 1000 units of Windows-1252 codes 32-255, from the fonts' AFM files.
_WIDTHS = {
    'Helvetica': (
        278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278,
        556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556,
        1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778,
        667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556,
        333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556,
        556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584, 761,
        556, 761, 222, 556, 333, 1000, 556, 556, 333, 1000, 667, 333, 1000, 761, 611, 761,
        761, 222, 222, 333, 333, 350, 556, 1000, 333, 1000, 500, 333, 944, 761, 500, 667,
        278, 333, 556, 556, 556, 556, 260, 556, 333, 737, 370, 556, 584, 333, 737, 333,
        400, 584, 333, 333, 333, 556, 537, 278, 333, 333, 365, 556, 834, 834, 834, 611,
        667, 667, 667, 667, 667, 667, 1000, 722, 667, 667, 667, 667, 278, 278, 278, 278,
        722, 722, 778, 778, 778, 778, 778, 584, 778, 722, 722, 722, 722, 667, 667, 611,
        556, 556, 556, 556, 556, 556, 889, 500, 556, 556, 556, 556, 278, 278, 278, 278,
        556, 556, 556, 556, 556, 556, 556, 584, 611, 556, 556, 556, 556, 500, 556, 500,
    ),
    'Helvetica-Bold': (
        278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278,
        556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 333, 333, 584, 584, 584, 611,
        975, 722, 722, 722, 722, 667, 611, 778, 722, 278, 556, 722, 611, 833, 722, 778,
        667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 333, 278, 333, 584, 556,
        333, 556, 611, 556, 611, 556, 333, 611, 611, 278, 278, 556, 278, 889, 611, 611,
        611, 611, 389, 556, 333, 611, 556, 778, 556, 556, 500, 389, 280, 389, 584, 761,
        556, 761, 278, 556, 500, 1000, 556, 556, 333, 1000, 667, 333, 1000, 761, 611, 761,
        761, 278, 278, 500, 500, 350, 556, 1000, 333, 1000, 556, 333, 944, 761, 500, 667,
        278, 333, 556, 556, 556, 556, 280, 556, 333, 737, 370, 556, 584, 333, 737, 333,
        400, 584, 333, 333, 333, 611, 556, 278, 333, 333, 365, 556, 834, 834, 834, 611,
        722, 722, 722, 722, 722, 722, 1000, 722, 667, 667, 667, 667, 278, 278, 278, 278,
        722, 722, 778, 778, 778, 778, 778, 584, 778, 722, 722, 722, 722, 667, 667, 611,
        556, 556, 556, 556, 556, 556, 889, 556, 556, 556, 556, 556, 278, 278, 278, 278,
        611, 611, 611, 611, 611, 611, 611, 584, 611, 611, 611, 611, 611, 556, 611, 556,
    ),}

_SET_CODE_KEYS = ("setCode", "set_code", "setAbbreviation", "setAbbr", "expansionCode",
                  "setId", "set_id", "ptcgoCode")
_LANGUAGE_KEYS = ("language", "lang", "cardLanguage")
_RARITY_KEYS = ("rarity", "cardRarity")


# ------------------------------------------------------------------ text


def _encodable(text):
    """Text the Helvetica faces can draw: Windows-1252, nearest letter or '?'."""
    out = []
    for ch in str(text or ""):
        try:
            ch.encode("cp1252")
            out.append(ch)
            continue
        except UnicodeEncodeError:
            pass
        plain = unicodedata.normalize("NFKD", ch).encode("ascii", "ignore").decode()
        out.append(plain or "?")
    return "".join(out)


def unprintable(text):
    """True when `text` has a character the label cannot print as itself."""
    try:
        str(text or "").encode("cp1252")
        return False
    except UnicodeEncodeError:
        return True


def width(text, font, size):
    """Width in points of `text` set in `font` ('Helvetica' or 'Helvetica-Bold') at `size`."""
    table = _WIDTHS[font]
    total = 0
    for b in _encodable(text).encode("cp1252"):
        total += table[b - 32] if b >= 32 else 0
    return total * size / 1000


def fit(text, font, largest, smallest, room):
    """
    (size, text) that fits `room` points: the largest size it fits at, in
    quarter-point steps down to `smallest`, then shortened with an ellipsis.
    """
    text = _encodable(text).strip()
    size = largest
    while size > smallest and width(text, font, size) > room:
        size = max(smallest, size - 0.25)
    if width(text, font, size) <= room:
        return size, text
    cut = text
    while cut and width(cut.rstrip() + "\u2026", font, size) > room:
        cut = cut[:-1]
    return size, (cut.rstrip() + "\u2026") if cut else ""


# ------------------------------------------------------------------ from the job


def _natural(sku):
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", str(sku or ""))]


def _first(c, keys):
    for k in keys:
        v = c.get(k)
        if isinstance(v, (str, int, float)) and str(v).strip():
            return str(v).strip()
    return ""


def set_code_of(c):
    code = _first(c, _SET_CODE_KEYS)
    s = c.get("set")
    if not code and isinstance(s, dict):
        code = _first(s, ("code", "id", "abbreviation", "ptcgoCode"))
    return code


def set_line(set_name, code):
    """'25th Anniversary Collection (s8aF)' — the code only where it adds something."""
    set_name, code = (set_name or "").strip(), (code or "").strip()
    if not code or code.lower() in set_name.lower():
        return set_name or code
    return f"{set_name} ({code})" if set_name else code


def finish_of(c, variant=None):
    """The rarity, else the printing; a plain 'Normal' print says nothing worth a line."""
    r = _first(c, _RARITY_KEYS)
    if r:
        return r
    v = (variant or c.get("variant") or "").strip()
    return "" if v.lower() in ("normal", "regular", "standard") else v


def year_of(c):
    y = _first(c, ("year",))
    if not y:
        m = re.match(r"(\d{4})", _first(c, ("releaseDate", "release_date", "released")))
        y = m.group(1) if m else ""
    return y


def label_from_card(c, language, condition, variant=None):
    """One label's fields from a job card."""
    from .house_batch import name_from_title
    s = c.get("setName") or (c.get("set") if isinstance(c.get("set"), str) else "") or ""
    return {
        "sku": str(c.get("sku") or ""),
        "name": str(c.get("cardName") or c.get("name") or "").strip()
                or name_from_title(c.get("title")) or str(c.get("title") or ""),
        "set": set_line(s, set_code_of(c)),
        "number": str(c.get("cardnumber") or c.get("cardNumber") or c.get("number") or ""),
        "finish": finish_of(c, variant),
        "language": _first(c, _LANGUAGE_KEYS) or language,
        "year": year_of(c),
        "condition": (condition or "").upper(),
        "flaws": "",
        "qty": "1",
    }


def quantity(label):
    """How many copies of `label` to print: a whole number 0-MAX_QTY, 1 if unreadable."""
    try:
        n = int(str(label.get("qty", "1")).strip() or "1")
    except ValueError:
        return 1
    return max(0, min(MAX_QTY, n))


def parse_qty(text):
    """A typed quantity as an int, or None if it is not a whole number 0-MAX_QTY."""
    t = str(text or "").strip()
    if not t.isdigit():
        return None
    n = int(t)
    return n if n <= MAX_QTY else None


def expand(labels_):
    """Every label repeated by its quantity, in order: the pages to print."""
    return [lab for lab in labels_ for _ in range(quantity(lab))]


def overrides_path(job_path, job):
    name = job.get("jobName") or os.path.splitext(os.path.basename(job_path))[0]
    return os.path.join(os.path.dirname(os.path.abspath(job_path)), f"labels-{name}.json")


def read_overrides(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_overrides(path, overrides):
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(overrides, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


#: The badge for a card sold on stream as "LP or MP": the buyer is told it is
#: somewhere in that band rather than which of the two, so one call covers both.
LP_MP = "LP/MP"

#: Conditions offered when editing a label (any other text is still accepted).
CONDITIONS = ("NM", "LP", "MP", LP_MP, "HP", "DMG")


def merge_lp_mp(items):
    """
    Every LP and MP label in `items` ([(label, status)]) relabelled LP/MP, in
    place — the Stream labels page's "Print LP and MP as LP/MP". Only the label
    changes: the grade behind it, and what the listing says, stay LP or MP.
    Returns `items`.
    """
    for lab, _ in items:
        if (lab.get("condition") or "").strip().upper() in ("LP", "MP"):
            lab["condition"] = LP_MP
    return items


#: Flaws offered for a label: why a card is the condition it is, printed in
#: brackets under the badge, "HP (creased)", so whoever is on the stream can
#: say so without having graded it. Any other flaw can still be typed.
FLAWS = ("creased", "bent", "indent", "scratched", "holo scratch", "whitening",
         "edge wear", "corner wear", "surface wear", "print line", "ink mark",
         "water damage", "stain", "off-centre")


def flaw_list(text):
    """'Creased; holo scratch' -> ['creased', 'holo scratch']: lower case, no repeats."""
    out = []
    for part in re.split(r"[,;/|]", str(text or "")):
        part = " ".join(part.split()).lower()
        if part and part not in out:
            out.append(part)
    return out


def flaw_text(text_or_list):
    """The flaws as kept and shown: 'creased, holo scratch'."""
    items = text_or_list if isinstance(text_or_list, (list, tuple)) else flaw_list(text_or_list)
    return ", ".join(flaw_list(", ".join(items)))


def set_flaw(overrides, labs, flaw, on):
    """
    Add `flaw` to (on) or take it off (not on) every label in `labs`, each
    keeping its other flaws, and record it in `overrides` — the right-click
    Flaws menu. Returns `overrides`.
    """
    flaw = (flaw_list(flaw) or [""])[0]
    if not flaw:
        return overrides
    for lab in labs:
        have = flaw_list(lab.get("flaws"))
        if on and flaw not in have:
            have.append(flaw)
        elif not on and flaw in have:
            have.remove(flaw)
        lab["flaws"] = flaw_text(have)
        overrides.setdefault(lab["sku"], {})["flaws"] = lab["flaws"]
    return overrides


def apply_edits(overrides, labs, changes):
    """
    Set each field in `changes` ({field: value}) on every label in `labs`, and
    record it in `overrides` ({sku: {field: value}}) — the multi-edit. Fields
    not in `changes` are left alone on every label. A condition is upper-cased;
    a quantity must already be checked with parse_qty. Returns `overrides`.
    """
    for lab in labs:
        mine = overrides.setdefault(lab["sku"], {})
        for f, val in changes.items():
            if f not in EDITABLE:
                continue
            val = str(val).strip()
            if f == "condition":
                val = val.upper()
            elif f == "flaws":
                val = flaw_text(val)
            mine[f] = val
            lab[f] = val
        if not mine:
            overrides.pop(lab["sku"], None)
    return overrides


def common(labs, field):
    """The value every label in `labs` shares for `field`, or None where they differ."""
    vals = {str(lab.get(field, "")) for lab in labs}
    return vals.pop() if len(vals) == 1 else None


def job_labels(job_path, job=None, grades_path=None, audits_path=None, overrides=None):
    """
    [(label, status)] for every card of a job, in SKU order. `status` is
    'graded', 'by hand' (not graded, but a condition was typed for it on the
    Stream labels page — a run of copies known to be NM, say), 'not graded'
    (CardUploader's own condition is on the label) or 'HOLD' (no label: the
    card is not going up).
    """
    from . import audits, house_batch
    job = job if job is not None else variants.load_job(job_path)
    game = house_batch.game_of(job)
    language = house_batch.language_of(job)
    # grades-<job>.csv beside the job, as Grade by eye names it (eye_grade.grades_file,
    # which needs a display to import).
    grades_path = grades_path or os.path.join(
        os.path.dirname(os.path.abspath(job_path)),
        f"grades-{job.get('jobName') or os.path.splitext(os.path.basename(job_path))[0]}.csv")
    final = {s: g for s, (g, _, _) in
             grading.final_grades(grading.read_grades(grades_path)).items()}
    capped = False
    if audits_path is None:
        from .conditioning import settings_dir
        audits_path = os.path.join(settings_dir(), "audits.csv")
    try:
        _, capped, _ = audits.nm_status(audits.read_audits(audits_path), game)
    except Exception:                                       # noqa: BLE001
        capped = False
    listed = house_batch.listing_conditions(job, final, game, capped)
    chosen = {}
    vq = os.path.join(os.path.dirname(os.path.abspath(job_path)),
                      f"variant-queue-{job.get('jobName') or ''}.csv")
    if os.path.exists(vq):
        for r in variants.read_queue(vq):
            if (r.get("decision") or "").strip().lower() == "switch" and r.get("target_variant"):
                chosen[r["sku"]] = r["target_variant"]
    if overrides is None:
        overrides = read_overrides(overrides_path(job_path, job))
    out = []
    for c in variants.job_cards(job):
        sku = str(c.get("sku") or "")
        g = final.get(sku)
        if g == grading.HOLD:
            status, cond = "HOLD", ""
        elif sku in listed:
            status, cond = "graded", listed[sku]
        else:
            status, cond = "not graded", str(c.get("condition") or "").upper()
        lab = label_from_card(c, language, cond, chosen.get(sku))
        mine = overrides.get(sku) or {}
        for k, v in mine.items():
            if k in EDITABLE:
                lab[k] = str(v)
        if status == "not graded" and str(mine.get("condition") or "").strip():
            status = "by hand"
        out.append((lab, status))
    out.sort(key=lambda t: _natural(t[0]["sku"]))
    return out


# ------------------------------------------------------------------ layout


def lines(label):
    """The four lines of text a label shows, top to bottom (the badge apart)."""
    num = " \u00b7 ".join(p for p in (label.get("number", ""), label.get("finish", "")) if p)
    lang = " \u00b7 ".join(p for p in (label.get("language", ""), label.get("year", "")) if p)
    return label.get("name", ""), label.get("set", ""), num, lang


def layout(label, size=DEFAULT_SIZE, adjust=None):
    """
    What to draw, in points from the bottom left of a label `size` (mm):
    {'page': (w, h), 'box': (x0, y0, x1, y1), 'text': [(x, y, font, size, text, white)],
    'badge': (x0, y0, x1, y1, r)}. Everything is the hand-made label's layout,
    scaled into `box` — the label less the space `adjust` keeps clear — then
    nudged by its shift. No `adjust` is the hand-made label exactly.
    """
    a = clean_adjust(adjust)
    page_w, page_h = size[0] * PT_PER_MM, size[1] * PT_PER_MM
    left, right = a["left"] * PT_PER_MM, a["right"] * PT_PER_MM
    top, bottom = a["top"] * PT_PER_MM, a["bottom"] * PT_PER_MM
    # Never squeezed to nothing: at least a third of the label is kept.
    w = max(page_w / 3, page_w - left - right)
    h = max(page_h / 3, page_h - top - bottom)
    ox = left + a["shift_x"] * PT_PER_MM
    oy = bottom + a["shift_y"] * PT_PER_MM
    lay = _layout_box(label, w, h, a["text"] / 100)
    lay["text"] = [(x + ox, y + oy, *rest) for x, y, *rest in lay["text"]]
    if lay["badge"]:
        x0, y0, x1, y1, r = lay["badge"]
        lay["badge"] = (x0 + ox, y0 + oy, x1 + ox, y1 + oy, r)
    lay["page"] = (page_w, page_h)
    lay["box"] = (ox, oy, ox + w, oy + h)
    return lay


#: The flaws line, "(creased, bent)", above the badge: (baseline y, largest
#: size, smallest size) in points on the 51 x 25 mm label.
FLAWS_LINE = (24.4, 6.5, 4.5)


def _layout_box(label, w, h, text_scale=1.0):
    """The layout in a box `w` x `h` points, from its bottom left."""
    sx, sy = w / _BASE_W, h / _BASE_H
    s = min(sx, sy)
    ts = s * text_scale             # text sizes: the box's scale, times the text %
    m = MARGIN * sx
    room = w - 2 * m
    name, set_, num, lang = lines(label)
    text = []
    for (y, big, small), font, t in ((NAME, "Helvetica-Bold", name), (SET, "Helvetica", set_),
                                     (NUMBER, "Helvetica", num)):
        if t:
            fs, t = fit(t, font, big * ts, small * ts, room)
            text.append((m, y * sy, font, fs, t, False))
    bx0, by0, bx1, by1, r, bsize = BADGE
    badge = None
    cond = (label.get("condition") or "").strip()
    if cond:
        badge = (w - (_BASE_W - bx0) * sx, by0 * sy, w - (_BASE_W - bx1) * sx, by1 * sy, r * s)
        fs, ct = fit(cond, "Helvetica-Bold", bsize * ts, 6 * s, (badge[2] - badge[0]) - 3 * s)
        cx, cy = (badge[0] + badge[2]) / 2, (badge[1] + badge[3]) / 2
        text.append((cx - width(ct, "Helvetica-Bold", fs) / 2, cy - BADGE_DROP * fs,
                     "Helvetica-Bold", fs, ct, True))
        flaws = flaw_list(label.get("flaws"))
        if flaws:
            # Just above the badge, lined up with its right edge: clear of the
            # number line above it and the language line beside the badge.
            y, big, small = FLAWS_LINE
            ffs, ft = fit("(" + ", ".join(flaws) + ")", "Helvetica", big * ts, small * ts,
                          badge[2] - m)
            text.append((badge[2] - width(ft, "Helvetica", ffs), y * sy, "Helvetica", ffs, ft,
                         False))
    if lang:
        y, big, small = LANGUAGE
        right = (badge[0] - BADGE_GAP * s) if badge else w - m
        fs, t = fit(lang, "Helvetica-Bold", big * ts, small * ts, right - m)
        text.append((m, y * sy, "Helvetica-Bold", fs, t, False))
    return {"page": (w, h), "text": text, "badge": badge}


# ------------------------------------------------------------------ PDF


def _pdf_str(text):
    raw = _encodable(text).encode("cp1252")
    return "(" + raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")\
        .decode("latin-1") + ")"


def _n(v):
    return f"{v:.4f}".rstrip("0").rstrip(".")


def _page_stream(lay):
    ops = ["0 g"]
    fonts = {"Helvetica": "/F1", "Helvetica-Bold": "/F2"}
    b = lay["badge"]
    if b:
        x0, y0, x1, y1, r = b
        k = r * 0.5523
        ops.append(" ".join([
            f"{_n(x0 + r)} {_n(y0)} m", f"{_n(x1 - r)} {_n(y0)} l",
            f"{_n(x1 - r + k)} {_n(y0)} {_n(x1)} {_n(y0 + r - k)} {_n(x1)} {_n(y0 + r)} c",
            f"{_n(x1)} {_n(y1 - r)} l",
            f"{_n(x1)} {_n(y1 - r + k)} {_n(x1 - r + k)} {_n(y1)} {_n(x1 - r)} {_n(y1)} c",
            f"{_n(x0 + r)} {_n(y1)} l",
            f"{_n(x0 + r - k)} {_n(y1)} {_n(x0)} {_n(y1 - r + k)} {_n(x0)} {_n(y1 - r)} c",
            f"{_n(x0)} {_n(y0 + r)} l",
            f"{_n(x0)} {_n(y0 + r - k)} {_n(x0 + r - k)} {_n(y0)} {_n(x0 + r)} {_n(y0)} c",
            "h f"]))
    for x, y, font, fs, t, white in lay["text"]:
        ops.append(f"{'1' if white else '0'} g BT {fonts[font]} {_n(fs)} Tf "
                   f"1 0 0 1 {_n(x)} {_n(y)} Tm {_pdf_str(t)} Tj ET")
    return "\n".join(ops).encode("latin-1")


def pdf_bytes(labels, size=DEFAULT_SIZE, adjust=None):
    """A PDF with a page per copy of each label (its qty), each page the label's size."""
    labels = expand(labels)
    if not labels:
        raise ValueError("no labels to print")
    objs = {}
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[3] = (b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
               b"/Encoding /WinAnsiEncoding >>")
    objs[4] = (b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold "
               b"/Encoding /WinAnsiEncoding >>")
    kids = []
    n = 5
    for lab in labels:
        lay = layout(lab, size, adjust)
        w, h = lay["page"]
        stream = _page_stream(lay)
        objs[n + 1] = b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"
        objs[n] = (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_n(w)} {_n(h)}] "
                   f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
                   f"/Contents {n + 1} 0 R >>").encode()
        kids.append(n)
        n += 2
    objs[2] = (f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] "
               f"/Count {len(kids)} >>").encode()
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = {}
    for i in sorted(objs):
        offsets[i] = len(out)
        out += b"%d 0 obj\n" % i + objs[i] + b"\nendobj\n"
    xref = len(out)
    top = max(objs)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (top + 1)
    for i in range(1, top + 1):
        out += b"%010d 00000 n \n" % offsets[i]
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (top + 1, xref)
    return bytes(out)


def write_pdf(path, labels, size=DEFAULT_SIZE, adjust=None):
    data = pdf_bytes(labels, size, adjust)
    tmp = path + ".part"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
    return path


def pdf_path(job_path, job, size=DEFAULT_SIZE):
    name = job.get("jobName") or os.path.splitext(os.path.basename(job_path))[0]
    tag = f"{_n(size[0])}x{_n(size[1])}mm"
    return os.path.join(os.path.dirname(os.path.abspath(job_path)), f"labels-{name}-{tag}.pdf")
