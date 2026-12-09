"""
Live lookup: which card is being held up on a stream, and roughly what it is
worth — fast enough to matter while the seller is still talking.

The overlay (live_overlay.py) grabs the part of the screen a person has
framed, a few times a second. This module decides when a frame is worth
reading and what the card in it is:

1. **When.** `StillDetector` waits for the picture to stop moving (a seller
   holds a card still to show it) and only fires again once a DIFFERENT
   still picture appears — so one card is one lookup, however long it is
   held, and hands waving about cost nothing.
2. **What.** `identify` sends the frame to Claude once and asks it to read
   the card: name, number, set, HP, attack names, illustrator, how it looks
   (full art, special illustration…) and a graded slab's label.
3. **Which printing.** The name alone finds every printing of it (213
   Pikachus). A legible number settles it. Otherwise HP, attacks and the
   rest narrow the field, the frame is compared with the catalogue pictures
   (`catalog.rank_matches`' fingerprint, over every printing when the text
   does not narrow it), and the closest 16 go on a numbered sheet beside the
   frame for Claude to pick by eye (`pick_from_sheet`). On simulated stream
   frames the right printing was on the sheet 60 times out of 60.
4. **Prices.** Reference figures already on hand — Cardmarket's daily guide
   and TCGplayer's market price from the catalogue — so the answer arrives
   in a few seconds. They are a sense check, not a UK eBay price.

What it cannot do, and says so on every answer: see condition, see foil on
a flat picture with certainty, or tell a fake from a real card. A graded
slab is priced as the raw card; the cert is read so a person can check it.

No Tk here: the window is live_overlay.py, the page live_tab.py.
"""

import base64
import concurrent.futures
import csv
import datetime as _dt
import io
import json
import os
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass, field, replace

import numpy as np
from PIL import Image

from . import catalog

#: The model that reads the card. Reading a name and number off a frame and
#: picking from a few close pictures is a light task: the mid-sized model at
#: low effort does it in seconds, at half the price of the largest.
MODEL = "claude-sonnet-5-5"
EFFORT = "low"
#: Frames are downscaled to this before sending: enough to read a set number
#: off a stream, and small enough to upload quickly.
MAX_SIDE = 1024
KEY_ENV = "ANTHROPIC_API_KEY"
KEY_FILE = "anthropic-api-key.txt"
HISTORY_FILE = "live-lookups.csv"

GAMES = {"auto": "", "pokemon": "Pokémon", "yugioh": "Yu-Gi-Oh"}

CAVEAT = ("Reference prices for an ungraded card in good condition. Condition, "
          "fakes and foil cannot be judged through a stream.")


# ---------------------------------------------------------------- credentials


def settings_dir():
    from . import conditioning
    return conditioning.settings_dir()


def key_path():
    return os.path.join(settings_dir(), KEY_FILE)


def api_key():
    """The Anthropic API key: $ANTHROPIC_API_KEY, else the file in the settings folder."""
    env = os.environ.get(KEY_ENV, "").strip()
    if env:
        return env
    try:
        with open(key_path(), encoding="utf-8-sig") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def save_api_key(key):
    """Keep a pasted key in the settings folder (empty removes it)."""
    path = key_path()
    key = (key or "").strip()
    if not key:
        try:
            os.remove(path)
        except OSError:
            pass
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(key)


def ready():
    """'' when a lookup can run, else one line saying what is missing."""
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return "The anthropic package is not installed (pip install anthropic)."
    if not api_key() and not os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        # The SDK can also find an `ant auth login` profile; let it try.
        prof = os.path.join(os.path.expanduser("~"), ".config", "anthropic")
        if not os.path.isdir(prof):
            return "No Anthropic API key — set one with “API key…”."
    return ""


def client():
    import anthropic
    key = api_key()
    return anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()


# ---------------------------------------------------------------- when to read


def thumb(img, size=48):
    """A small grey copy of a frame: what motion and change are measured on."""
    return np.asarray(img.convert("L").resize((size, size), Image.BILINEAR),
                      dtype=np.float32)


#: A view read before, come back: the camera on the back wall between cards.
#: Those match one another at 0.996 and up; a card held up in front of the
#: same wall brought them down to 0.7 or less (one real stream).
SCENE_SAME = 0.97
#: How many views read lately are remembered.
SCENE_KEEP = 16


def scene_sig(img, size=32):
    """
    A frame boiled down to compare whole views: a small grey copy, without
    its top strip (where streams scroll a banner), evened out so that a
    change of brightness alone does not count.
    """
    a = thumb(img, size)[size // 8:]
    a = a - a.mean()
    return (a / (np.linalg.norm(a) + 1e-6)).ravel()


def same_scene(sig, scenes, near=SCENE_SAME):
    """Is this view one of `scenes` (signatures of views read lately)?"""
    return any(float(sig @ s) >= near for s in scenes)


def sharpness(img, quad=None, size=360):
    """
    How sharp a frame is (or the card in it, inside `quad`): the spread of
    its edges — higher is sharper. A stream's frames differ a lot (motion
    blur, the encoder's keyframes), so of the frames a card was held still
    for, the sharpest is the one worth reading.
    """
    if quad is not None:
        pts = np.asarray(quad.points)
        x0, y0 = np.maximum(pts.min(0), 0)
        x1, y1 = pts.max(0)
        if x1 - x0 > 20 and y1 - y0 > 20:
            img = img.crop((int(x0), int(y0), int(x1), int(y1)))
    g = img.convert("L")
    if max(g.size) > size:
        k = size / max(g.size)
        g = g.resize((max(1, int(g.width * k)), max(1, int(g.height * k))), Image.BILINEAR)
    a = np.asarray(g, np.float32)
    lap = (a[1:-1, 2:] + a[1:-1, :-2] + a[2:, 1:-1] + a[:-2, 1:-1] - 4 * a[1:-1, 1:-1])
    return float(lap.var()) if lap.size else 0.0


class StillDetector:
    """
    Feed it frames; it says when a new card has been held still.

    `feed(img, now)` returns one of:

    * "moving"  — the picture changed since the last frame;
    * "blank"   — still, but nothing there (a flat colour, a black screen);
    * "waiting" — still, not yet for long enough;
    * "same"    — still, and the same picture that was last read;
    * "new"     — still for HOLD seconds and unlike the last picture read:
                  read this one. Fires once per picture.
    """

    #: Mean grey-level change (0-255) between frames that counts as movement.
    MOTION = 7.0
    #: How long a picture must hold still before it is read.
    HOLD = 0.6
    #: How unlike the last picture read a still one must be to be read again.
    NEW_SCENE = 14.0
    #: Below this spread of grey levels a frame has nothing on it.
    BLANK = 6.0

    def __init__(self):
        self.prev = None
        self.still_since = None
        self.last_read = None

    def reset(self):
        """Forget the last picture read, so the current one is read again."""
        self.last_read = None

    def feed(self, img, now=None):
        now = time.monotonic() if now is None else now
        t = thumb(img)
        prev, self.prev = self.prev, t
        if prev is None or float(np.mean(np.abs(t - prev))) > self.MOTION:
            self.still_since = now
            return "moving"
        if self.still_since is None:
            self.still_since = now
        if float(t.std()) < self.BLANK:
            return "blank"
        if now - self.still_since < self.HOLD:
            return "waiting"
        if self.last_read is not None and \
                float(np.mean(np.abs(t - self.last_read))) < self.NEW_SCENE:
            return "same"
        self.last_read = t
        return "new"


# ---------------------------------------------------------------- reading it

PROMPT = """This is a frame from a live-stream card sale. Read the ONE trading card
being shown most prominently (in a hand, on a mat, in a sleeve, toploader or
graded slab).{game_hint}

Reply with JSON only, no prose:
{{"card_visible": true|false,
  "game": "pokemon|yugioh|mtg|onepiece|lorcana|sports|other",
  "language": "en|ja|ko|zh|de|fr|it|es|pt|nl|pl|other — the language the card is printed in",
  "name": "<card name as printed, e.g. Charizard ex, Glurak-ex, リザードンex>",
  "name_en": "<the card's English name: translate a foreign one, e.g. Glurak-ex → Charizard ex, ピカチュウ → Pikachu; same as name for an English card>",
  "set_code": "<the set code printed beside the number on Japanese, Korean or Chinese cards (e.g. SV2a, s8b, SM12a), or on the bottom left of modern cards (e.g. SVI, PAL); empty if none>",
  "number": "<collector number exactly as printed, e.g. 199/165, SWSH050, LOB-EN005; empty if you cannot read it>",
  "set": "<set name if printed or certain from the set symbol, else empty>",
  "printing": "<normal|holo|reverse holo|1st edition|shadowless|cosmos|full art|secret|unknown>",
  "hp": "<HP as printed, digits only; empty if not a Pokémon or unreadable>",
  "attacks": ["<attack / ability names you can read, as printed>"],
  "attacks_en": ["<the same attacks' English names if you know them, else empty>"],
  "illustrator": "<Illus. name if legible, else empty>",
  "style": "<what the card looks like: e.g. vintage yellow border, standard holo, full art, alternate art, special illustration rare, gold, rainbow, trainer gallery>",
  "graded": null | {{"company": "PSA|BGS|CGC|ACE|other", "grade": "<as on label>", "cert": "<cert number if legible, else empty>"}},
  "box": [<left>, <top>, <right>, <bottom>],
  "confidence": "high|medium|low",
  "note": "<one short line: anything a buyer should double-check, else empty>"}}

Rules: never guess a number you cannot read; leave it empty. The name, HP, attacks,
illustrator and style are used to tell printings of the same card apart, so read
what you can. "box" is the card's
outline (the slab's card window for a graded card) as fractions 0-1 of the image.
If no card is clearly shown, set card_visible false."""


def _jpeg_b64(img, max_side=MAX_SIDE):
    im = img.convert("RGB")
    if max(im.size) > max_side:
        im = im.copy()
        im.thumbnail((max_side, max_side), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return base64.standard_b64encode(buf.getvalue()).decode("ascii")


def json_answer(text):
    """
    The JSON object(s) in the model's answer, merged into one dict, or
    raises ValueError. An answer can carry more than one object (the reading,
    then the pick on its own) or a remark after it with braces in it.
    """
    text = text or ""
    dec = json.JSONDecoder()
    out, found, i = {}, False, text.find("{")
    while i != -1:
        try:
            d, end = dec.raw_decode(text, i)
        except ValueError:
            i = text.find("{", i + 1)
            continue
        if isinstance(d, dict):
            out.update(d)
            found = True
        i = text.find("{", end)
    if not found:
        raise ValueError(f"no JSON in the answer: {text[:200]}")
    return out


def parse_reading(text):
    """The model's JSON answer → a tidy dict, or raises ValueError."""
    d = json_answer(text)
    out = {
        "card_visible": bool(d.get("card_visible", True)),
        "game": str(d.get("game") or "other").lower().strip(),
        "language": language_code(d.get("language")),
        "name": str(d.get("name") or "").strip(),
        "number": str(d.get("number") or "").strip(),
        "set": str(d.get("set") or "").strip(),
        "printing": str(d.get("printing") or "unknown").lower().strip(),
        "graded": None,
        "box": None,
        "confidence": str(d.get("confidence") or "low").lower().strip(),
        "note": str(d.get("note") or "").strip(),
        "hp": re.sub(r"\D", "", str(d.get("hp") or "")),
        "attacks": [str(a).strip() for a in (d.get("attacks") or [])
                    if isinstance(a, (str, int)) and str(a).strip()][:6],
        "attacks_en": [str(a).strip() for a in (d.get("attacks_en") or [])
                       if isinstance(a, (str, int)) and str(a).strip()][:6],
        "name_en": str(d.get("name_en") or "").strip(),
        "set_code": str(d.get("set_code") or "").strip(),
        "illustrator": str(d.get("illustrator") or "").strip(),
        "style": str(d.get("style") or "").lower().strip(),
    }
    g = d.get("graded")
    if isinstance(g, dict) and (g.get("company") or g.get("grade")):
        out["graded"] = {k: str(g.get(k) or "").strip() for k in ("company", "grade", "cert")}
    box = d.get("box")
    if isinstance(box, (list, tuple)) and len(box) == 4:
        try:
            l, t, r, b = (min(1.0, max(0.0, float(v))) for v in box)
            if r - l > 0.05 and b - t > 0.05:
                out["box"] = (l, t, r, b)
        except (TypeError, ValueError):
            pass
    if not out["name"]:
        out["card_visible"] = False
    return out


def identify(img, game="auto", client_=None):
    """Read the card in a frame with Claude. Returns parse_reading's dict, or raises."""
    hint = GAMES.get(game, "")
    content = [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                     "data": _jpeg_b64(img)}},
        {"type": "text", "text": PROMPT.format(
            game_hint=f" The stream is selling {hint} cards." if hint else "")},
    ]
    c = client_ or client()
    response = c.beta.messages.create(
        model=MODEL,
        max_tokens=2000,
        output_config={"effort": EFFORT},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": content}],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("the model declined to read this frame")
    text = "".join(b.text for b in response.content if b.type == "text")
    return parse_reading(text)


# ---------------------------------------------------------------- which card

#: The reading's printing → the words catalog.parse_title understands.
PRINT_QUERY = {"reverse holo": "Reverse Holo", "1st edition": "1st Edition",
               "shadowless": "Shadowless", "cosmos": "Cosmos Holo"}


#: Languages, by the code the reader gives: the word sellers put in a title.
LANGUAGES = {"en": "English", "ja": "Japanese", "ko": "Korean", "zh": "Chinese",
             "de": "German", "fr": "French", "it": "Italian", "es": "Spanish",
             "pt": "Portuguese", "nl": "Dutch", "pl": "Polish", "ru": "Russian",
             "th": "Thai", "id": "Indonesian"}
#: Printed from the Japanese sets — their own numbering, not the English one.
ASIAN = {"ja", "ko", "zh", "th", "id"}
_LANG_WORDS = {v.lower(): k for k, v in LANGUAGES.items()} | {
    "jp": "ja", "jpn": "ja", "kr": "ko", "cn": "zh", "chinese (traditional)": "zh",
    "zh-tw": "zh", "zh-cn": "zh", "zh-hant": "zh", "zh-hans": "zh", "ger": "de",
    "deutsch": "de", "français": "fr", "francais": "fr", "italiano": "it",
    "español": "es", "espanol": "es", "português": "pt"}


def language_code(text):
    """'en', 'ja', 'de'… from what the reader said; 'other' when it is none of those."""
    t = str(text or "en").lower().strip()
    if t in LANGUAGES:
        return t
    return _LANG_WORDS.get(t, "other")


def foreign(reading):
    """The card's language word when it is not English ('German'), else ''."""
    lang = reading.get("language", "en")
    return "" if lang == "en" else LANGUAGES.get(lang, "Foreign")


def english_reading(reading):
    """
    The reading as the English catalogue needs it: the English name and
    attack names (the reader translates them) in place of the printed ones.
    Asian prints keep their own numbering, which the English sets do not
    share, so their number is left out.
    """
    r = dict(reading)
    if r.get("name_en"):
        r["name"] = r["name_en"]
    if r.get("attacks_en"):
        r["attacks"] = r["attacks_en"]
    if r.get("language") in ASIAN:
        r["number"] = ""
        r["set"] = ""
    return r


def catalogue_game(reading, game="auto"):
    """The catalogue to ask, or '' when no catalogue covers the card."""
    g = reading.get("game", "")
    if game in ("pokemon", "yugioh"):
        g = game
    if g == "pokemon":
        return "pokemon-jp" if reading.get("language") in ASIAN else "pokemon"
    if g == "yugioh":
        return "yugioh"
    return ""


def queries(reading):
    """Searches to try, most specific first: name+number+set, name+number, name."""
    name, number, set_ = reading["name"], reading["number"], reading["set"]
    out = []
    for q in (f"{name} {number} {set_}", f"{name} {number}", f"{name} {set_}", name):
        q = re.sub(r"\s+", " ", q).strip()
        if q and q not in out:
            out.append(q)
    return out


def claimed_printing(reading):
    """The printing as catalog.parse_title would read it from a title: a set of words."""
    words = PRINT_QUERY.get(reading.get("printing", ""), "")
    if not words:
        return set()
    return catalog.parse_title(f"{reading['name']} {words}").get("printing") or set()


def crop_box(img, box):
    """The card cut out of the frame by the model's box, padded a little."""
    if not box:
        return img
    w, h = img.size
    l, t, r, b = box
    pw, ph = (r - l) * 0.04, (b - t) * 0.04
    rect = (int(max(0, l - pw) * w), int(max(0, t - ph) * h),
            int(min(1, r + pw) * w), int(min(1, b + ph) * h))
    if rect[2] - rect[0] < 40 or rect[3] - rect[1] < 40:
        return img
    return img.crop(rect)


def card_picture(frame, reading, quad=None, detect=True):
    """
    The card cut out of the frame for comparing with catalogue pictures, and
    how it was found: flattened from the overlay's outline ("outline"), from
    an outline found where the model says the card is ("near the reading"),
    or the model's box cut loosely ("loose crop"). Flattened is far better:
    98% against 35% right first time on simulated stream frames.

    With `detect` off (the page's "Find card edges" unticked) no outline is
    looked for: the model's box is cut loosely.
    """
    if frame is None:
        return None, ""
    from . import live_detect
    if detect and live_detect.available():
        try:
            if quad is not None:
                return live_detect.rectify(frame, quad), "outline"
            near = live_detect.card_near(frame, reading.get("box"))
            if near is not None:
                return live_detect.rectify(frame, near), "near the reading"
        except Exception:                                   # noqa: BLE001
            pass
    return catalog.card_only(crop_box(frame, reading.get("box"))), "loose crop"


@dataclass
class Result:
    when: str
    status: str                     # ok, check, not found, no card, unsupported, error
    reading: dict = field(default_factory=dict)
    card: object = None             # catalog.CatalogCard
    score: float | None = None      # picture likeness of the best candidate
    method: str = ""                # how the printing was chosen
    found_by: str = ""              # how the card was cut out of the frame
    snapshot: str = ""              # the folder its pictures were saved to
    sheet: list = field(default_factory=list)       # [(card, image)] shown to the model
    uk: dict = field(default_factory=dict)          # eBay UK sold comps, once fetched
    sold: dict = field(default_factory=dict)        # what the lot went for (SaleTracker)
    modifiers: list = field(default_factory=list)   # words added by hand: Reverse Holo, Stamped…
    mod_findings: list = field(default_factory=list)  # the notes those words added
    set_aside: list = field(default_factory=list)   # notes a chosen printing answers
    timings: dict = field(default_factory=dict)     # seconds each step took
    cm: dict = None                 # Cardmarket's prices (cardmarket.price_for), for the tiles
    candidates: int = 0
    headline: str = ""              # the one line of prices that matters
    lines: list = field(default_factory=list)       # further price lines
    findings: list = field(default_factory=list)    # catalog.Finding-like (text, level)
    ebay_url: str = ""
    title: str = ""                 # an eBay-style title for the card
    frame: object = None            # PIL: the card as captured
    image: object = None            # PIL: the catalogue's picture
    seconds: float = 0.0
    error: str = ""

    @property
    def label(self):
        r = self.reading or {}
        if self.card is not None:
            num = self.card.number
            if self.card.game == "pokemon" and self.card.set_total and num.isdigit():
                num = f"{num}/{self.card.set_total}"
            lang = foreign(r)
            return f"{self.card.name} {num} · {self.card.set_name}".strip() \
                + (f" · {lang}" if lang else "")
        return " ".join(p for p in (r.get("name"), r.get("number"), r.get("set")) if p) \
            or "—"


#: Read off the card, and worth searching eBay with when the catalogue lacks it.
TITLE_PRINTINGS = {"full art": "Full Art", "secret": "Secret Rare", "reverse holo": "Reverse Holo",
                   "1st edition": "1st Edition", "shadowless": "Shadowless"}


def read_title(reading, lang_word=""):
    """An eBay search title from what was read, for a card the catalogue does not have."""
    name = reading.get("name_en") or reading.get("name", "")
    style = reading.get("style", "")
    words = TITLE_PRINTINGS.get(reading.get("printing", ""), "")
    for w in ("special illustration rare", "illustration rare", "alternate art", "gold"):
        if w in style and w.title() not in words:
            words = (words + " " + w.title()).strip()
            break
    parts = [name, reading.get("number", ""), reading.get("set", "") or reading.get("set_code", ""),
             words, lang_word]
    return re.sub(r"\s+", " ", " ".join(p for p in parts if p)).strip()


def numbers_agree(read, card):
    """Is the number read off the card this catalogue card's number? (58/102 ~ 58, 058)"""
    if not read or not card.number:
        return False
    if card.game == "yugioh":
        return read.strip().upper() == card.number.strip().upper()
    a = read.split("/")[0].strip().upper().lstrip("0")
    b = card.number.strip().upper().lstrip("0")
    return re.sub(r"\W", "", a) == re.sub(r"\W", "", b)


def _finding(text, level="note"):
    return catalog.Finding(text, level)


#: Picture URLs that failed to load, and when: not asked again for a while,
#: or every lookup of a name would wait on the same dead links.
_FAILED = {}
FAILED_FOR = 15 * 60


def _load_images(cards, load_image):
    now = time.monotonic()

    def one(card):
        url = card.image_small or card.image_large
        if not url or now - _FAILED.get(url, -FAILED_FOR) < FAILED_FOR:
            return card, None
        try:
            return card, load_image(url)
        except Exception:                                   # noqa: BLE001
            _FAILED[url] = time.monotonic()
            return card, None
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(one, cards))


def tcg_line(card, printing=""):
    """TCGplayer market price(s) from the catalogue, the claimed printing first."""
    m = (card.prices or {}).get("TCGplayer market (USD)")
    if not isinstance(m, dict) or not m:
        return ""
    items = sorted(m.items(), key=lambda kv: (printing.lower() not in kv[0].lower(), kv[0]))
    return "TCGplayer: " + " · ".join(f"{k} ${v:.2f}" for k, v in items[:4])


def cardmarket_headline(found):
    """'€12.40 trend' from cardmarket.price_for, the first figure it has."""
    if not found:
        return ""
    if found.get("range"):
        lo, hi = found["range"]
        return f"€{lo:.2f}–€{hi:.2f} (Cardmarket, rarity unknown)"
    for label, v in found.get("prices") or []:
        if v:
            what = f" {found['print']}" if found.get("print") and found["print"] != "Normal" \
                else ""
            return f"€{v:.2f} Cardmarket{what} {label.lower()}"
    return ""


def _tcg_pick(card, printing):
    """(label, USD) of the TCGplayer price for the printing asked for, else the first; and how many."""
    m = (card.prices or {}).get("TCGplayer market (USD)") if card is not None else None
    if not isinstance(m, dict) or not m:
        return None, None, 0
    want = (printing or "").lower()
    items = sorted(m.items(), key=lambda kv: (not want or want not in kv[0].lower(), kv[0]))
    return items[0][0], items[0][1], len(items)


def price_tiles(res):
    """
    The prices beside the overlay, one small box per source:
    [{"source", "value", "sub", "tone"}] — tone "main" (the reference to go
    by), "ok", "warn", "muted" or "". Built from what the Result holds, so a
    UK price or a sale that arrives later just redraws them.
    """
    tiles = []
    card, cm = res.card, res.cm
    r = res.reading or {}
    printing = (" ".join(m for m in res.modifiers if m.casefold() in PRINTING_WORDS)
                or PRINT_QUERY.get(r.get("printing", ""), ""))
    if cm and cm.get("range"):
        lo, hi = cm["range"]
        tiles.append({"source": "Cardmarket", "value": f"€{lo:.2f}–{hi:.2f}",
                      "sub": "rarity not known", "tone": "warn"})
    elif cm and any(v for _, v in cm.get("prices") or []):
        figures = [(label, v) for label, v in cm.get("prices") or [] if v]
        label, v = figures[0]
        sub = label.lower()
        if cm.get("print") and cm["print"] != "Normal":
            sub = f"{cm['print']} · {sub}"
        if len(figures) > 1:
            sub += f" · {figures[1][0].lower().replace('-day average', 'd avg')} €{figures[1][1]:.2f}"
        tiles.append({"source": "Cardmarket", "value": f"€{v:.2f}", "sub": sub,
                      "tone": "main" if cm.get("sure", True) and not cm.get("approx")
                      else "warn"})
    elif card is not None and catalog.ref_price(card):
        tiles.append({"source": "Reference", "value": str(catalog.ref_price(card)),
                      "sub": "catalogue", "tone": "main"})
    label, usd, n = _tcg_pick(card, printing)
    if usd:
        tiles.append({"source": "TCGplayer", "value": f"${usd:.2f}",
                      "sub": label + (f" · +{n - 1} more" if n > 1 else ""), "tone": ""})
    uk = res.uk or {}
    if uk.get("pending"):
        tiles.append({"source": "eBay UK sold", "value": "…", "sub": "looking", "tone": "muted"})
    elif uk.get("error"):
        short = "sign in on Market" if "sign in" in uk["error"] else "unavailable"
        tiles.append({"source": "eBay UK sold", "value": "—", "sub": short, "tone": "muted"})
    elif "n" in uk and not uk["n"]:
        tiles.append({"source": "eBay UK sold", "value": "none", "sub": "no matching sales",
                      "tone": "muted"})
    elif uk.get("price") is not None:
        sub = f"{uk['n']} sale{'s' if uk['n'] != 1 else ''}"
        if uk["n"] > 1 and uk.get("low") is not None and uk.get("high") is not None:
            sub += f" · £{uk['low']:.2f}–{uk['high']:.2f}"
        tiles.append({"source": "eBay UK sold", "value": f"£{uk['price']:.2f}", "sub": sub,
                      "tone": "ok"})
    sold = res.sold or {}
    if sold:
        if sold.get("outcome") == "unsold":
            tiles.append({"source": "This stream", "value": "unsold",
                          "sub": sold.get("lot", ""), "tone": "muted"})
        else:
            cur = sold.get("currency") or "£"
            bits = [sold.get("lot", "")]
            if sold.get("postage"):
                bits.append(f"+ {money(sold['postage'], cur)} post")
            if sold.get("outcome") == "ended":
                bits.append("end missed")
            tiles.append({"source": "Sold for", "value": money(sold.get("price"), cur),
                          "sub": " ".join(b for b in bits if b),
                          "tone": "warn" if sold.get("outcome") == "ended" else "ok"})
    return tiles


# ---------------------------------------------------------------- every printing

#: pokemontcg.io fields for telling printings apart, beyond what Card lookup asks.
POKEMON_ALL_FIELDS = catalog.POKEMON_FIELDS + ",hp,attacks,abilities,artist"
#: Printings narrowed by what was read before their pictures are fetched…
PRE_SIZE = 40
#: …and the most shown to the model on one numbered sheet.
SHEET_SIZE = 16
#: The most printings whose pictures are compared when nothing narrows them.
MAX_PRINTINGS = 400


#: How long pokemontcg.io is waited for when the card's details are already on
#: hand: only its prices and any card newer than the details are missed.
API_WAIT = 1.5


def _card_data():
    try:
        from . import card_index
        return card_index.card_data(fetch=False)
    except Exception:                                       # noqa: BLE001
        return None


def _to_cards(rows):
    """pokemontcg.io-shaped cards → ([CatalogCard], {id: {hp, attacks, artist}})."""
    cards, extras = [], {}
    for d in rows:
        c = catalog.normalise_pokemon(d)
        cards.append(c)
        extras[c.id] = {
            "hp": str(d.get("hp") or ""),
            "attacks": [a.get("name", "") for a in (d.get("attacks") or [])]
            + [a.get("name", "") for a in (d.get("abilities") or [])],
            "artist": d.get("artist") or ""}
    return cards, extras


def _merged(local, api):
    """The local details, with the API's fuller answer (it has prices) where it came."""
    by_id = {d["id"]: d for d in local}
    for d in api or ():
        by_id[d.get("id")] = d
    return list(by_id.values())


def _beside(fn, wait):
    """fn() if it answers within `wait` seconds, else None (it carries on, and is cached)."""
    box = {}

    def go():
        try:
            box["v"] = fn()
        except Exception:                                   # noqa: BLE001
            pass
    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(wait)
    return box.get("v")


def _api_headers():
    key = os.environ.get("POKEMONTCG_API_KEY", "").strip()
    return {"X-Api-Key": key} if key else {}


def _api_printings(name, get=None):
    clean = catalog._q(name).lower()
    for q in (f'name:"{clean}"', f'name:"{clean}*"'):
        url = catalog.POKEMON_API + "?" + urllib.parse.urlencode(
            {"q": q, "pageSize": 250, "orderBy": "-set.releaseDate",
             "select": POKEMON_ALL_FIELDS})
        rows = (catalog.fetch_json(url, _api_headers(), get=get) or {}).get("data") or []
        if rows:
            return rows
    return []


def pokemon_printings(name, get=None):
    """
    Every English printing of a Pokémon card name, newest first:
    ([CatalogCard], {id: {hp, attacks, artist}}). The exact name first
    ("Pikachu", not "Pikachu VMAX"); the prefix if that finds nothing.

    From the card details kept on this machine (card_index.card_data) when
    there are some — milliseconds, whether or not pokemontcg.io is up —
    with pokemontcg.io asked alongside for up to API_WAIT seconds for its
    prices and any newer card. Without them, pokemontcg.io alone; raises
    when it cannot be reached.
    """
    data = _card_data()
    local = data.named(name) if data is not None else []
    if local:
        rows = _merged(local, _beside(lambda: _api_printings(name, get), API_WAIT))
    else:
        rows = _api_printings(name, get)
    cards, extras = _to_cards(rows)
    cards.sort(key=lambda c: c.release_date, reverse=True)
    return cards, extras


def asian_candidates(reading, get=None):
    """
    A Japanese, Korean or Chinese card in the Japanese catalogue (TCGdex),
    found from its English name, set code and number: ([CatalogCard], {}, error).
    """
    name = reading.get("name_en") or reading.get("name", "")
    if not name:
        return [], {}, ""
    code, number = reading.get("set_code", ""), reading.get("number", "")
    tries = []
    for q in (f"{name} {code} {number} Japanese", f"{name} {number} Japanese",
              f"{name} {code} Japanese"):
        q = re.sub(r"\s+", " ", q).strip()
        if q not in tries:
            tries.append(q)
    error = ""
    for q in tries:
        try:
            found = catalog.search(q, game="pokemon-jp", limit=30, get=get)
            if found:
                return list(found), {}, ""
        except Exception as exc:                            # noqa: BLE001
            error = str(exc)
    return [], {}, error


def candidates(reading, cat_game, get=None):
    """
    The printings the card could be: ([CatalogCard], extras, error). English
    Pokémon: every printing of the name. Otherwise (or when pokemontcg.io is
    down) the catalogue search Card lookup uses, more widely.
    """
    error = ""
    if cat_game == "pokemon":
        for attempt in range(2):
            try:
                cards, extras = pokemon_printings(reading["name"], get=get)
                if cards:
                    return cards, extras, ""
                break
            except Exception as exc:                        # noqa: BLE001
                error = str(exc)
                if attempt == 0 and get is None:
                    time.sleep(0.4)
    for q in queries(reading):
        for attempt in range(2):
            # The catalogue answers 502 now and then; one quick retry saves
            # falling back to a looser search that finds the wrong print.
            try:
                found = catalog.search(q, game=cat_game, limit=30, get=get)
                if found:
                    return list(found), {}, ""
                break
            except Exception as exc:                        # noqa: BLE001
                error = str(exc)
                if attempt == 0 and get is None:
                    time.sleep(0.4)
    return [], {}, error


def _words(text):
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 1}


def meta_score(reading, card, extra):
    """
    How well what was read fits one printing, before looking at pictures.
    HP and attack names differ between most printings of a name and survive
    a blurry stream far better than the collector number does.
    """
    score = 0.0
    hp = reading.get("hp")
    if hp and extra.get("hp"):
        score += 3 if hp == extra["hp"] else -3
    read = [_words(a) for a in reading.get("attacks") or []]
    have = [_words(a) for a in extra.get("attacks") or []]
    if read and have:
        hits = sum(1 for r in read if any(r and r <= h or h and h <= r for h in have))
        score += 3 * hits if hits else -3
    art = _words(reading.get("illustrator"))
    if art and extra.get("artist"):
        score += 2 if art & _words(extra["artist"]) else -1
    style = _words(reading.get("style")) - {"rare", "card", "standard", "holo"}
    if style and card.rarity:
        score += 1.5 * len(style & _words(card.rarity))
    if reading.get("set") and _words(reading["set"]) & _words(card.set_name):
        score += 2
    return score


def shortlist(reading, cards, extras, card_img, load_image, pre=PRE_SIZE, k=SHEET_SIZE,
              index=None, fp=None):
    """
    The printings worth showing the model, best first: [(card, image, score,
    picture likeness)].

    When what was read (HP, attacks…) singles out a few printings, only their
    pictures are fetched. When it does not — or none of those pictures looks
    like the frame, so the reading was likely wrong — every printing's picture
    is compared with the frame. On a stream that puts the right printing in
    the first few out of 200 Pikachus; the model then picks by eye. Pictures
    are kept on disk, so only the first look at a name is slow.
    """
    meta = {c.id: meta_score(reading, c, extras.get(c.id, {})) for c in cards}
    ranked = sorted(cards, key=lambda c: -meta[c.id])
    top = meta[ranked[0].id] if ranked else 0
    if fp is None and card_img is not None:
        fp = catalog.fingerprint(card_img)
    if fp is not None and index is not None and len(index):
        if top >= 3:
            lead = [c for c in ranked if meta[c.id] >= top - 3][:pre]
            out = _shortlist_indexed(lead, meta, fp, index, load_image, k)
            if out and max(r[3] for r in out) >= catalog.UNCERTAIN:
                return out
        return _shortlist_indexed(cards, meta, fp, index, load_image, k)

    def score(group):
        out = []
        for card, im in _load_images(group, load_image):
            sim = catalog.similarity(fp, catalog.fingerprint(im)) if fp is not None and \
                im is not None else 0.0
            out.append((card, im, meta[card.id] + 4 * sim, sim))
        out.sort(key=lambda r: -r[2])
        return out

    if top >= 3 or fp is None:
        lead = [c for c in ranked if meta[c.id] >= top - 3][:pre] if top >= 3 else ranked[:pre]
        out = score(lead)
        if fp is None or (out and max(r[3] for r in out) >= catalog.UNCERTAIN):
            return out[:k]
    return score(ranked[:MAX_PRINTINGS])[:k]


def _shortlist_indexed(cards, meta, fp, index, load_image, k):
    """
    shortlist with the picture index: every printing is compared from its
    stored fingerprint, so only the k shown to the model are downloaded (and
    any the index does not have yet, which it then learns).
    """
    from . import card_index
    sims = index.similarity(fp, [c.id for c in cards])
    missing = [c for c in cards if c.id not in sims][:MAX_PRINTINGS]
    got = {}
    for card, im in _load_images(missing, load_image):
        got[card.id] = im
        sims[card.id] = catalog.similarity(fp, catalog.fingerprint(im)) if im is not None \
            else 0.0
        if im is not None:
            card_index.learn(card, im)
    best = sorted(cards, key=lambda c: -(meta[c.id] + 4 * sims.get(c.id, 0.0)))[:k]
    need = [c for c in best if c.id not in got]
    got.update({c.id: im for c, im in _load_images(need, load_image)})
    return [(c, got.get(c.id), meta[c.id] + 4 * sims.get(c.id, 0.0), sims.get(c.id, 0.0))
            for c in best]


def _api_by_ids(ids, get=None):
    q = "(" + " OR ".join(f'id:"{i}"' for i in ids) + ")"
    url = catalog.POKEMON_API + "?" + urllib.parse.urlencode(
        {"q": q, "pageSize": len(ids), "select": POKEMON_ALL_FIELDS})
    return (catalog.fetch_json(url, _api_headers(), get=get) or {}).get("data") or []


def pokemon_by_ids(ids, get=None, wait=API_WAIT):
    """
    The catalogue cards for some pokemontcg.io ids, in that order: from the
    details on this machine when it has them all (the API asked alongside
    for up to `wait` seconds, for prices — its answer is cached when it
    comes later), else in one request.
    """
    if not ids:
        return [], {}
    data = _card_data()
    local = data.ids(ids) if data is not None else []
    if local and len(local) == len(ids):
        rows = _merged(local, _beside(lambda: _api_by_ids(ids, get), wait))
    else:
        try:
            rows = _merged(local, _api_by_ids(ids, get))
        except Exception:                                   # noqa: BLE001
            if not local:
                raise
            rows = local            # what is on hand, rather than nothing
    cards, extras = _to_cards(rows)
    by_id = {c.id: c for c in cards}
    return [by_id[i] for i in ids if i in by_id], extras


def picture_index(cat_game):
    """The picture index for a catalogue, or None (only English Pokémon has one)."""
    if cat_game != "pokemon":
        return None
    try:
        from . import card_index
        return card_index.current()
    except Exception:                                       # noqa: BLE001
        return None


def contact_sheet(images, cols=4, tile=(180, 250)):
    """The candidates' pictures on one numbered sheet (1, 2, 3…), for the model to pick from."""
    from PIL import ImageDraw, ImageFont
    rows = max(1, -(-len(images) // cols))
    gap, label = 8, 34
    tw, th = tile
    sheet = Image.new("RGB", (cols * (tw + gap) + gap, rows * (th + gap) + gap), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.load_default(size=26)
    except TypeError:                                       # Pillow < 10.1
        font = ImageFont.load_default()
    for i, im in enumerate(images):
        x = gap + (i % cols) * (tw + gap)
        y = gap + (i // cols) * (th + gap)
        if im is not None:
            pic = im.convert("RGB").copy()
            pic.thumbnail(tile, Image.LANCZOS)
            sheet.paste(pic, (x + (tw - pic.width) // 2, y + (th - pic.height) // 2))
        else:
            draw.rectangle((x, y, x + tw, y + th), outline=(200, 200, 200))
        draw.rectangle((x, y, x + label + 8, y + label), fill=(0, 0, 0))
        draw.text((x + 6, y + 3), str(i + 1), fill=(255, 255, 0), font=font)
    return sheet


PICK_PROMPT = """Image 1 is a trading card photographed from a live stream (it may be
blurry, angled, sleeved, in a slab, or show glare). Image 2 is a sheet of
numbered catalogue pictures: the different printings of "{name}".

Which number is the SAME printing as the card in image 1? Compare the artwork
first (pose, background, composition), then the card frame and border (vintage
yellow, modern silver, full art), the text layout and the set symbol. Ignore
colour casts and glare from the stream.

Reply with JSON only: {{"pick": <number, or 0 if none of them is this card>,
"confidence": "high|medium|low", "why": "<a few words>"}}"""


def pick_from_sheet(card_img, images, name, client_):
    """
    The model picks the printing by eye. Returns (index into images or None,
    confidence, why). Raises on an API failure.
    """
    content = [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                     "data": _jpeg_b64(card_img, 768)}},
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                     "data": _jpeg_b64(contact_sheet(images), 1400)}},
        {"type": "text", "text": PICK_PROMPT.format(name=name)},
    ]
    response = client_.beta.messages.create(
        model=MODEL,
        max_tokens=2000,
        output_config={"effort": EFFORT},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": content}],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("the model declined to compare the pictures")
    text = "".join(b.text for b in response.content if b.type == "text")
    try:
        d = json_answer(text)
    except ValueError:
        return None, "low", ""
    try:
        pick = int(d.get("pick") or 0)
    except (TypeError, ValueError):
        pick = 0
    conf = str(d.get("confidence") or "low").lower()
    why = str(d.get("why") or "").strip()
    return (pick - 1 if 1 <= pick <= len(images) else None), conf, why


def lookup(reading, frame=None, game="auto", get=None, load_image=None, price_for=None,
           picker=None, quad=None, detect=True, index="auto", pre=None):
    """
    A reading (from `identify`) → a Result: the catalogue card it is, its
    reference prices and what a buyer should check. Never raises for a card
    it cannot find — that is a Result too.

    `pre` is picture_candidates' answer when the cards were found by picture
    before the card was read: they stand in for the search by name.
    """
    started = time.monotonic()
    now = _dt.datetime.now().strftime("%H:%M:%S")
    if not reading.get("card_visible"):
        return Result(now, "no card", reading, frame=frame)
    if pre is not None:
        card_img, res_found_by = pre["card_img"], pre["found_by"]
    else:
        card_img, res_found_by = card_picture(frame, reading, quad, detect)
    res = Result(now, "not found", reading, frame=card_img, found_by=res_found_by)
    lap = [time.monotonic()]

    def timed(step):
        t = time.monotonic()
        res.timings[step] = res.timings.get(step, 0.0) + t - lap[0]
        lap[0] = t
    lang_word = foreign(reading)
    title_guess = " ".join(p for p in (reading.get("name_en") or reading["name"],
                                       reading["number"], reading["set"], lang_word) if p)
    res.ebay_url = catalog.ebay_sold_url(title_guess)
    res.title = title_guess
    graded = reading.get("graded")
    if graded:
        res.findings.append(_finding(
            f"Graded slab: {graded.get('company', '')} {graded.get('grade', '')}".strip()
            + (f", cert {graded['cert']}" if graded.get("cert") else "")
            + ". Prices below are for the raw card — check the cert on the grader's site.",
            "warn"))
    if reading.get("note"):
        res.findings.append(_finding(reading["note"], "note"))

    cat_game = catalogue_game(reading, game)
    if not cat_game:
        res.status = "unsupported"
        res.findings.append(_finding(
            f"No catalogue for {reading.get('game') or 'this game'} yet — eBay sold "
            "listings only.", "note"))
        res.seconds = time.monotonic() - started
        return res

    if pre is not None:
        fp = pre["fp"]
    else:
        fp = catalog.fingerprint(card_img) if card_img is not None else None
    found, extras = [], {}
    if pre is not None:
        found, extras = list(pre["cards"]), dict(pre["extras"])
    if cat_game == "pokemon-jp" and pre is None:
        # Japanese, Korean, Chinese: their own sets and numbering. The Japanese
        # catalogue first; failing that, the English card with the same artwork.
        found, extras, res.error = asian_candidates(reading, get=get)
        if not found:
            cat_game = "pokemon"
            res.findings.append(_finding(
                f"{lang_word} print: matched to the English card with the same artwork, "
                f"so the prices are the English card's — check {lang_word} sales.", "warn"))
    # From here the catalogue is searched in English: the reader's English name
    # and attack names stand in for the printed ones.
    reading = english_reading(reading)
    if index == "auto":
        index = picture_index(cat_game)
    if not found and reading.get("name"):
        found, extras, res.error = candidates(reading, cat_game, get=get)
    by_picture = False
    if not found and fp is not None and index is not None and len(index):
        # The name found nothing (misread, or not legible): search every card by picture.
        hits = [h for h in index.search(fp, k=SHEET_SIZE) if h[2] >= catalog.UNCERTAIN]
        if hits:
            try:
                found, extras = pokemon_by_ids([h[0] for h in hits], get=get)
            except Exception as exc:                        # noqa: BLE001
                res.error = str(exc)
            by_picture = bool(found)
    total = len(found)
    timed("catalogue")
    # The number read off the card outranks everything else: when it was
    # legible, only the printings carrying it are left to choose between.
    same_number = [c for c in found if numbers_agree(reading.get("number", ""), c)]
    if same_number:
        found = same_number
    res.candidates = total
    if by_picture:
        res.findings.append(_finding(
            f"Found by its picture: nothing in the catalogue is called "
            f"\"{reading.get('name') or res.reading.get('name') or '?'}\" — check the name.",
            "warn"))
    if not found:
        res.findings.append(_finding("Nothing in the catalogue matches what was read.", "warn"))
        res.seconds = time.monotonic() - started
        return res

    claimed = claimed_printing(reading)
    printing_label = PRINT_QUERY.get(reading.get("printing", ""), "")
    if price_for is None:
        from . import cardmarket
        price_for = cardmarket.price_for
        describe = cardmarket.describe
    else:
        describe = lambda f: ""                             # noqa: E731

    def price(card):
        try:
            return price_for(card, get=get, printing=claimed)
        except Exception:                                   # noqa: BLE001
            return None

    if load_image is None:
        from .variant_tab import fetch_image as load_image
    short = pre["short"] if pre is not None else \
        shortlist(reading, found, extras, card_img, load_image, index=index, fp=fp)
    timed("pictures")
    # The likeliest card's price is fetched while the model compares the
    # pictures (TCGdex can take seconds); asked again only if another wins.
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    early = pool.submit(price, short[0][0])
    pool.shutdown(wait=False)

    res.sheet = [(c, im) for c, im, _, _ in short]
    best, res.image, _, sim = short[0]
    picked, conf, why = None, "", ""
    said_none = False
    if picker is not None and card_img is not None and len(short) > 1:
        try:
            picked, conf, why = picker(card_img, [im for _, im, _, _ in short])
            said_none = picked is None
        except Exception as exc:                            # noqa: BLE001
            res.findings.append(_finding(f"Could not compare the pictures: {exc}", "note"))
        if picked is not None:
            best, res.image, _, sim = short[picked]
    timed("pick")
    res.card = best
    res.score = sim if card_img is not None and res.image is not None else None
    res.method = ("picked by eye" if picked is not None else
                  "number" if same_number and len(found) == 1 else
                  "picture search" if by_picture else
                  "reading" if len(short) == 1 else "best guess")

    # Sure when the number agrees, or the model was sure which picture it is,
    # or (with no model to ask) the only candidate's picture clearly matches.
    number_agrees = numbers_agree(reading["number"], best)
    eye_sure = picked is not None and conf == "high"
    lone_match = len(short) == 1 and res.score is not None and res.score >= catalog.SAME_CARD
    res.status = "ok" if (number_agrees or eye_sure or lone_match) and not by_picture and \
        reading.get("confidence") != "low" else "check"
    # The whole catalogue, by picture: does some other card look far more like it?
    if fp is not None and index is not None and len(index) and not by_picture:
        top = index.search(fp, k=1)
        if top and top[0][2] >= catalog.SAME_CARD and \
                top[0][1].casefold() != best.name.casefold() and \
                (res.score or 0) < catalog.UNCERTAIN:
            res.status = "check"
            res.findings.insert(0, _finding(
                f"The picture looks most like {top[0][1]} ({top[0][0]}), not "
                f"{best.name} — check the name.", "warn"))
    if picked is not None:
        what = (f"{total} cards found by picture" if by_picture or pre is not None
                else f"{total} printings named {best.name}")
        res.findings.insert(0, _finding(
            f"Picked by eye from {len(short)} of {what}"
            + (f" ({why})" if why else "") + ".", "ok" if eye_sure else "note"))
    elif picker is not None and len(short) > 1 and said_none and \
            (res.score is None or res.score < catalog.UNCERTAIN):
        # Looked at every candidate and none is it, and the pictures agree:
        # most likely a printing the catalogue does not have (a new set's
        # secret rare, a promo). Naming the nearest would put a common's
        # price on a full art — say so instead, and search by what was read.
        nearest = best
        res.card, res.image, res.score = None, None, None
        res.status = "not found"
        res.method = "not in the catalogue"
        res.title = read_title(reading, lang_word)
        res.ebay_url = catalog.ebay_sold_url(res.title)
        res.findings.insert(0, _finding(
            f"Not in the catalogue, as far as can be seen: none of the {len(short)} closest "
            f"of {total} {'cards' if by_picture or pre is not None else 'printings'} is this "
            f"card (nearest: {nearest.name} {nearest.number} · {nearest.set_name}). Likely a "
            "newer or special printing — the eBay searches look for what was read.", "warn"))
        res.seconds = time.monotonic() - started
        return res
    elif picker is not None and len(short) > 1:
        res.findings.insert(0, _finding(
            f"None of the {len(short)} closest of {total} printings looked like it — "
            "the nearest is shown. Check the set.", "warn"))
    if res.status == "check":
        why_not = []
        if not reading["number"]:
            why_not.append("the number could not be read")
        elif not number_agrees:
            why_not.append(f"the number read ({reading['number']}) is not the catalogue's")
        if picked is not None and conf != "high":
            why_not.append(f"the picture match is {conf or 'unsure'}")
        if reading.get("confidence") == "low":
            why_not.append("the reading was unsure")
        res.findings.insert(0, _finding("Check the match: " + "; ".join(why_not or ["unsure"])
                                        + ".", "warn"))

    # Prices: what is already on hand, nothing slow.
    cm = early.result() if best is short[0][0] else price(best)
    res.cm = cm
    timed("price")
    head = cardmarket_headline(cm)
    tcg = tcg_line(best, printing_label or reading.get("printing", ""))
    ref = catalog.ref_price(best)
    res.headline = head or (tcg.replace("TCGplayer: ", "") + " TCGplayer" if tcg else "") \
        or (f"{ref} reference" if ref else "No reference price")
    if cm and describe(cm):
        res.lines.append(describe(cm))
    if tcg:
        res.lines.append(tcg)

    # The printing: the usual way a buyer pays the wrong price.
    if len(best.printings) > 1:
        shown = reading.get("printing", "unknown")
        res.findings.append(_finding(
            f"Comes as {', '.join(best.printings)}. "
            + (f"Read as {shown} — confirm on the card." if shown != "unknown"
               else "Which one this is cannot be seen from here — ask."), "warn"))
    if claimed:
        # Only the case the printing note above does not cover: the printing
        # read off the card is not one the catalogue says was made.
        have = {p.lower() for p in best.printings}
        if have and not any(PRINT_QUERY.get(reading["printing"], "").lower() in p
                            for p in have):
            res.findings.append(_finding(
                f"Read as {reading['printing']}, but the catalogue lists only "
                f"{', '.join(best.printings)} — ask, or check the set.", "warn"))
    res.title = catalog.title_for(best, printing_label)
    if lang_word and lang_word.lower() not in res.title.lower():
        res.title += f" {lang_word}"
    res.ebay_url = catalog.ebay_sold_url(res.title)
    if lang_word and getattr(best, "language", "en") == "en":
        if reading.get("language") in ASIAN:
            res.status = "check"            # an English card's prices for an Asian print
        else:
            res.findings.append(_finding(
                f"{lang_word} print: the catalogue card and its prices are the English "
                f"one's. A {lang_word} copy usually sells for less — the eBay links search "
                f"{lang_word} copies.", "note"))
    res.seconds = time.monotonic() - started
    return res


# ---------------------------------------------------------------- modifiers, by hand

#: The buttons under a read card, unless the settings list others ("live_modifiers").
MODIFIERS = ("Reverse Holo", "Holo", "1st Edition", "Shadowless", "Stamped", "Promo",
             "Error")
#: Of these, a card is one at most.
EXCLUSIVE = ({"reverse holo", "holo", "non holo"},)
#: Modifiers that are the card's printing: they replace the printing read off the card.
PRINTING_WORDS = {"reverse holo", "holo", "non holo", "1st edition", "shadowless",
                  "cosmos holo", "unlimited"}


def toggle_modifier(mods, word):
    """The modifiers after pressing `word`: on if off, off if on, its rivals off."""
    low = word.casefold()
    if any(m.casefold() == low for m in mods):
        return [m for m in mods if m.casefold() != low]
    rivals = set().union(*(g for g in EXCLUSIVE if low in g))
    return [m for m in mods if m.casefold() not in rivals] + [word]


def apply_modifiers(res, mods, get=None, price_for=None):
    """
    Search for the card again with words added by hand — "Reverse Holo",
    "Stamped"… — for what cannot be seen through a stream. The eBay title and
    link change; a printing (reverse holo, 1st edition…) also changes the
    reference price, as Cardmarket prices it apart. The UK sold price, kept
    for the old title, is cleared to be asked again. Slow (a price lookup):
    off the window's thread.
    """
    mods = list(dict.fromkeys(m.strip() for m in mods if m and m.strip()))
    res.modifiers = mods
    reading = res.reading or {}
    lang_word = foreign(reading)
    printing = [m for m in mods if m.casefold() in PRINTING_WORDS]
    other = [m for m in mods if m.casefold() not in PRINTING_WORDS]
    read_as = PRINT_QUERY.get(reading.get("printing", ""), "")
    words = " ".join((printing or ([read_as] if read_as else [])) + other)
    res.findings = [f for f in res.findings if f not in res.mod_findings] + res.set_aside
    res.mod_findings, res.set_aside = [], []
    if printing:
        # "Comes as Normal, Reverse Holo — ask": asked, and answered.
        res.set_aside = [f for f in res.findings if str(f).startswith(("Comes as ", "Read as "))]
        res.findings = [f for f in res.findings if f not in res.set_aside]
    card = res.card
    if card is None:
        base = " ".join(p for p in (reading.get("name_en") or reading.get("name", ""),
                                    reading.get("number", ""), reading.get("set", "")) if p)
        res.title = " ".join(p for p in (base, " ".join(mods), lang_word) if p)
    else:
        res.title = catalog.title_for(card, words)
        if lang_word and lang_word.lower() not in res.title.lower():
            res.title += f" {lang_word}"
        claimed = catalog.parse_title(f"{card.name} {words}").get("printing") or set()
        if price_for is None:
            from . import cardmarket
            price_for, describe = cardmarket.price_for, cardmarket.describe
        else:
            describe = lambda f: ""                             # noqa: E731
        try:
            cm = price_for(card, get=get, printing=claimed)
        except Exception:                                   # noqa: BLE001
            cm = None
        res.cm = cm
        head = cardmarket_headline(cm)
        tcg = tcg_line(card, " ".join(printing) or read_as or reading.get("printing", ""))
        ref = catalog.ref_price(card)
        res.headline = head or (tcg.replace("TCGplayer: ", "") + " TCGplayer" if tcg else "") \
            or (f"{ref} reference" if ref else "No reference price")
        res.lines = [x for x in ((describe(cm) if cm else ""), tcg) if x]
        if printing and card.printings and not any(
                p.casefold() in {x.casefold() for x in card.printings} or
                any(p.casefold() in x.casefold() for x in card.printings) for p in printing):
            res.mod_findings.append(_finding(
                f"The catalogue lists this card only as {', '.join(card.printings)} — "
                f"{' / '.join(printing)} may not exist for it.", "warn"))
    if other:
        res.mod_findings.append(_finding(
            f"{', '.join(other)}: the reference prices are for the plain card; the eBay "
            "searches look for this.", "note"))
    res.findings = res.mod_findings + res.findings
    res.ebay_url = catalog.ebay_sold_url(res.title)
    res.uk = {}
    return res


# ---------------------------------------------------------------- by picture first

#: Cards put on the sheet the model reads alongside the frame.
QUICK_SIZE = 12
#: A picture match this close, and this far ahead of the next card, may be
#: trusted without reading the card at all — when the page allows it.
TRUST_SIM = 0.90
TRUST_GAP = 0.08

QUICK_PROMPT = """

Image 2 is a sheet of numbered catalogue pictures: the cards that look most like
it, found by comparing pictures (the right one may not be there). Add two keys
to the same JSON object:
"pick": <the number on the sheet that is the SAME card and printing as the one
shown, or 0 if none of them is>,
"pick_confidence": "high|medium|low"
To pick, compare the artwork first (pose, background, composition), then the
frame and border, the text layout and the set symbol; ignore glare and colour
casts from the stream."""


#: With the picture model (card_index.Embedder): nothing this unlike any card
#: is looked at. Calibrated on a real stream (135 reads marked in Review):
#: the right card scored 0.63 typically and 0.48 at the low end; a card the
#: catalogue lacks scored 0.30-0.43 against its nearest.
MODEL_FLOOR = 0.30
#: Trusted without reading when this close and this far ahead of the next
#: card. On that stream the right card led the next by 0.27 typically; when
#: the model was wrong (or the card was not in the catalogue) it led by 0.03
#: or less. These took 119 of 121 right matches and none of the 14 wrong.
MODEL_TRUST_SIM = 0.45
MODEL_TRUST_GAP = 0.08
#: Claude's pick looking less like the picture than this: likely a printing
#: the catalogue lacks, picked as the nearest there is — shown to check.
PICK_UNLIKE = 0.30
#: Another printing this close, of the same name: the same picture reprinted.
TWIN_GAP = 0.03


def picture_candidates(frame, quad=None, detect=True, index="auto", get=None,
                       load_image=None, k=QUICK_SIZE, numbers="auto", model="auto"):
    """
    The card in the frame matched against every Pokémon card by picture,
    before anything is read: {card_img, found_by, fp, hits, cards, extras,
    short, decisive, by, seconds}, or None when nothing is close.

    With the picture model and every card's numbers on hand, the card is cut
    out along its outline when one is found, and otherwise the whole frame
    is used — the model copes with a card boxed loosely, in a toploader or a
    hand. Without them, the fingerprint index is used, which needs the
    outline. Milliseconds either way; the candidates' details and pictures
    come from the catalogue (kept on disk after the first time).
    """
    started = time.monotonic()
    if frame is None:
        return None
    from . import card_index, live_detect
    if model == "auto":
        model = card_index.embedder()
    if numbers == "auto":
        numbers = card_index.card_numbers(fetch=False) if model is not None else None
    use_model = model is not None and numbers is not None and len(numbers)
    if index == "auto" and not use_model:
        index = picture_index("pokemon")
    if not use_model and (index is None or not len(index)):
        return None
    card_img, found_by = None, ""
    if detect and live_detect.available():
        try:
            if quad is None:
                quad = live_detect.best_card(frame)
            if quad is not None:
                card_img, found_by = live_detect.rectify(frame, quad), "outline"
        except Exception:                                   # noqa: BLE001
            card_img = None
    if card_img is None:
        if not use_model:
            return None                 # fingerprints need the outline
        card_img, found_by = catalog.card_only(frame), "loose crop"
    if use_model:
        emb = model(card_img)
        hits = numbers.search(emb, k=k)
        if found_by == "outline":
            # An outline can be the wrong shape (a toploader's edge, a box on
            # the table): the whole frame is asked too, and the closer wins.
            whole = catalog.card_only(frame)
            emb_whole = model(whole)
            loose = numbers.search(emb_whole, k=k)
            if loose and (not hits or loose[0][2] > hits[0][2]):
                hits, card_img, found_by, emb = loose, whole, "loose crop", emb_whole
        if not hits or hits[0][2] < MODEL_FLOOR:
            return None
        trust_sim, trust_gap = MODEL_TRUST_SIM, MODEL_TRUST_GAP
        likeness = lambda ids, e=emb, n=numbers: n.similarity(e, ids)    # noqa: E731
        # The fingerprint is only worth anything for a card cut out along its outline.
        fp = catalog.fingerprint(card_img) if found_by == "outline" else None
    else:
        fp = catalog.fingerprint(card_img)
        hits = [h for h in index.search(fp, k=k) if h[2] >= catalog.UNCERTAIN - 0.1]
        if not hits or hits[0][2] < catalog.UNCERTAIN:
            return None         # nothing really like it: another game, or not a card
        trust_sim, trust_gap = TRUST_SIM, TRUST_GAP
        likeness = None
    try:
        # The details on this machine at once; pokemontcg.io's prices are
        # picked up after the read (with_prices), not waited for here.
        cards, extras = pokemon_by_ids([h[0] for h in hits], get=get, wait=0)
    except Exception:                                       # noqa: BLE001
        return None
    if not cards:
        return None
    if load_image is None:
        from .variant_tab import fetch_image as load_image
    sims = {h[0]: h[2] for h in hits}
    images = {c.id: im for c, im in _load_images(cards, load_image)}
    short = [(c, images.get(c.id), 4 * sims.get(c.id, 0.0), sims.get(c.id, 0.0))
             for c in cards]
    top = hits[0][2]
    second = hits[1][2] if len(hits) > 1 else 0.0
    # Reprints with the same picture: only the set code and number (read by
    # the model) tell them apart — at stream quality a picture cannot (68%
    # of such pairs differ by a few pixels of print; tried, and right only
    # seven times in ten).
    twins = [h for h in hits[1:] if top - h[2] <= TWIN_GAP and h[1] == hits[0][1]] \
        if use_model else []
    return {"card_img": card_img, "found_by": found_by, "fp": fp, "hits": hits,
            "twins": len(twins), "likeness": likeness,
            "cards": cards, "extras": extras, "short": short,
            "decisive": top >= trust_sim and top - second >= trust_gap,
            "by": "model" if use_model else "fingerprint",
            "seconds": time.monotonic() - started}


def with_prices(quick, get=None, wait=0.3):
    """
    The picture's candidates again with pokemontcg.io's fuller details (its
    TCGplayer prices), which by now have usually come — asked alongside when
    they were found. Those still missing stay as they were.
    """
    try:
        cards, extras = pokemon_by_ids([c.id for c in quick["cards"]], get=get, wait=wait)
    except Exception:                                       # noqa: BLE001
        return quick
    by_id = {c.id: c for c in cards}
    return dict(quick, cards=[by_id.get(c.id, c) for c in quick["cards"]],
                extras=dict(quick["extras"], **extras),
                short=[(by_id.get(c.id, c),) + tuple(rest) for c, *rest in quick["short"]])


#: The candidates sent to be picked from: those within this of the closest
#: picture, at least SHEET_MIN and at most every one found. On a real stream
#: the right card was always among the closest four, and nearly always first
#: by a wide margin — so a clear match sends four pictures, not twelve.
SHEET_NEAR = 0.12
SHEET_MIN = 4


def sheet_picks(quick):
    """The indexes into quick["short"] worth showing to be picked from, closest first."""
    short = quick["short"]
    if quick.get("by") != "model" or not short:
        return list(range(len(short)))
    order = sorted(range(len(short)), key=lambda i: -short[i][3])
    top = short[order[0]][3]
    near = [i for i in order if top - short[i][3] <= SHEET_NEAR]
    return order[:max(SHEET_MIN, len(near))]


def identify_and_pick(img, sheet_images, game="auto", client_=None):
    """
    One request for both: read the card in the frame, and say which of the
    candidates found by picture it is. Returns (reading, index into
    sheet_images or None, confidence).
    """
    hint = GAMES.get(game, "")
    content = [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                     "data": _jpeg_b64(img)}},
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                     "data": _jpeg_b64(contact_sheet(sheet_images), 1400)}},
        {"type": "text", "text": PROMPT.format(
            game_hint=f" The stream is selling {hint} cards." if hint else "") + QUICK_PROMPT},
    ]
    c = client_ or client()
    response = c.beta.messages.create(
        model=MODEL,
        max_tokens=2500,
        output_config={"effort": EFFORT},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": content}],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("the model declined to read this frame")
    text = "".join(b.text for b in response.content if b.type == "text")
    reading = parse_reading(text)
    pick, conf = None, "low"
    try:
        d = json_answer(text)
        n = int(d.get("pick") or 0)
        pick = n - 1 if 1 <= n <= len(sheet_images) else None
        conf = str(d.get("pick_confidence") or "low").lower().strip()
    except (TypeError, ValueError, AttributeError):
        pass
    return reading, pick, conf


def names_agree(reading, card):
    """Whether what was read names this card (any word of the name in common)."""
    read = _words(reading.get("name_en") or reading.get("name"))
    return bool(read & _words(card.name))


def picture_reading(card):
    """A reading made up from a card found by picture alone (nothing was read)."""
    num = card.number
    if card.set_total and num.isdigit():
        num = f"{num}/{card.set_total}"
    return {"card_visible": True, "game": card.game or "pokemon", "language": "en",
            "name": card.name, "name_en": card.name, "number": num, "set": card.set_name,
            "set_code": "", "printing": "unknown", "graded": None, "box": None,
            "confidence": "medium", "note": "", "hp": "", "attacks": [], "attacks_en": [],
            "illustrator": "", "style": ""}


def run(frame, game="auto", client_=None, early=None, trust_picture=False, pictures_only=False,
        recent=None, **kw):
    """
    identify + lookup for one frame, never raising: an error is a Result.

    By picture first: the card cut out along its outline is compared with
    every card in the picture index (milliseconds), and `early(quick)` is told
    the best match at once. Then ONE request reads the card and picks from
    those candidates. Only when the card is not among them (or the read name
    disagrees) does it fall back to the search by name and a second request
    to pick the printing. With `trust_picture`, a match that is both very
    close and well clear of the next card is taken without reading at all.
    With `pictures_only`, Claude is never asked: the picture's best match is
    the answer, sure when it is clear of the rest, to check when it is not.

    `recent(card_id)` gives this session's last answer for a card, if it was
    read lately: a clear picture match to one is answered from it at once,
    with no request (seen_again).
    """
    started = time.monotonic()
    timings = {}
    res = None
    try:
        quick = None
        numbers, model = kw.pop("numbers", "auto"), kw.pop("model", "auto")
        if game in ("auto", "pokemon"):
            quick = picture_candidates(frame, kw.get("quad"), kw.get("detect", True),
                                       index=kw.get("index", "auto"), get=kw.get("get"),
                                       load_image=kw.get("load_image"), numbers=numbers,
                                       model=model)
        if quick is not None:
            timings["picture search"] = quick["seconds"]
            if early is not None:
                try:
                    early(quick)
                except Exception:                           # noqa: BLE001
                    pass
        again = None
        if recent is not None and not pictures_only and quick is not None and \
                quick["decisive"] and not quick.get("twins"):
            again = recent(quick["cards"][0].id)
            if again is not None and (again.reading or {}).get("graded"):
                again = None            # a slab then: this may be a raw copy, read it
        if again is not None:
            res = seen_again(again, quick)
        elif pictures_only:
            res = _pictures_only(quick, frame, game, kw)
        elif quick is not None and trust_picture and quick["decisive"]:
            res = _picture_only(quick, frame, game, kw)
            res.findings.insert(0, _finding(
                f"Matched by picture alone ({quick['hits'][0][2]:.2f}), without reading the "
                "card: its language, printing and any grade were not checked.", "note"))
        else:
            reading = pick = conf = c = None
            t = time.monotonic()
            try:
                c = client_ or client()
                if quick is not None:
                    sent = sheet_picks(quick)
                    reading, pick, conf = identify_and_pick(
                        frame, [quick["short"][i][1] for i in sent], game=game, client_=c)
                    pick = sent[pick] if pick is not None and 0 <= pick < len(sent) else None
                    timings["read + pick"] = time.monotonic() - t
                else:
                    reading = identify(frame, game=game, client_=c)
                    timings["read"] = time.monotonic() - t
            except Exception as exc:                        # noqa: BLE001
                if quick is None:
                    raise
                # Claude could not be asked (no credit, no network): the
                # picture's match is still worth showing, marked unread.
                res = _unread(quick, frame, game, kw, exc)
            if res is None and quick is not None:
                quick = with_prices(quick, kw.get("get"))
                card = quick["short"][pick][0] if pick is not None else None
                if card is not None and reading.get("card_visible") and \
                        reading.get("language") not in ASIAN and names_agree(reading, card):
                    res = lookup(reading, frame, game=game, pre=quick,
                                 picker=lambda img, images: (pick, conf, "one look"),
                                 **{k: v for k, v in kw.items() if k != "picker"})
            if res is None:
                kw.setdefault("picker", lambda img, images: pick_from_sheet(
                    img, images, reading.get("name_en") or reading.get("name", ""), c))
                res = lookup(reading, frame, game=game, **kw)
            unlike_pick(res, quick)
    except Exception as exc:                                # noqa: BLE001
        res = Result(_dt.datetime.now().strftime("%H:%M:%S"), "error", frame=frame,
                     error=api_problem(exc))
    res.timings = dict(timings, **(res.timings or {}))
    res.seconds = time.monotonic() - started
    return res


def unlike_pick(res, quick):
    """
    Claude's pick checked against the picture model: a card that looks
    nothing like what was on screen is most likely a printing missing from
    the catalogue (a new promo or full art), picked as the nearest there is.
    It is shown to check rather than as sure.
    """
    like = (quick or {}).get("likeness")
    if like is None or res is None or res.card is None or res.status != "ok":
        return
    try:
        s = like([res.card.id]).get(res.card.id)
    except Exception:                                       # noqa: BLE001
        return
    if s is None or s >= PICK_UNLIKE:
        return
    res.status = "check"
    res.findings.insert(0, _finding(
        f"The picture does not look like this printing (likeness {s:.2f}) — it may be "
        "one the catalogue doesn't have yet. Check the set and number.", "warn"))


#: How long a card read this session is answered from that read when it comes back.
REUSE_FOR = 3600
SEEN_NOTE = "Shown earlier at"


def seen_again(prev, quick):
    """
    A card read earlier this session, back on the stream: its earlier answer
    (the read, printing, grade, modifiers and prices) again, at once and with
    no request — as a new row, with this frame's picture.
    """
    res = replace(
        prev, when=_dt.datetime.now().strftime("%H:%M:%S"), frame=quick["card_img"],
        found_by=quick["found_by"], score=quick["hits"][0][2], method="seen earlier",
        snapshot="", sold={}, timings={}, seconds=0.0,
        modifiers=list(prev.modifiers), mod_findings=list(prev.mod_findings),
        set_aside=list(prev.set_aside),
        uk=dict(prev.uk) if prev.uk and not prev.uk.get("pending") else {},
        findings=[f for f in prev.findings if not str(f).startswith(SEEN_NOTE)])
    res.findings.insert(0, _finding(
        f"{SEEN_NOTE} {prev.when}: the same picture, so that read is used again — no request. "
        "If this copy is graded, or another printing, press ⟳ to read it afresh.", "note"))
    return res


def _picture_only(quick, frame, game, kw):
    """The picture's best match taken as the card, without reading it."""
    quick = with_prices(quick, kw.get("get"), wait=0.5)
    best = quick["cards"][0]
    pre = dict(quick, cards=[best], short=quick["short"][:1])
    res = lookup(picture_reading(best), frame, game=game, pre=pre, picker=None,
                 **{k: v for k, v in kw.items() if k != "picker"})
    res.method = "picture only"
    return res


def _pictures_only(quick, frame, game, kw):
    """The answer when Claude is never asked: the picture's match, and how sure it is."""
    now = _dt.datetime.now().strftime("%H:%M:%S")
    if game not in ("auto", "pokemon"):
        res = Result(now, "unsupported", frame=frame)
        res.findings.append(_finding(
            "Pictures only finds Pokémon cards (English) — untick it to have other games read.",
            "note"))
        return res
    if quick is None:
        res = Result(now, "not found", frame=frame)
        res.findings.append(_finding(
            "Pictures only: no catalogue card looks like this — not a card, held at an angle the "
            "picture cannot follow, or not an English Pokémon card. Nothing is read in this mode.",
            "note"))
        return res
    res = _picture_only(quick, frame, game, kw)
    res.method = "pictures only"
    res.status = "ok" if quick["decisive"] else "check"
    twins = quick.get("twins", 0)
    sim = quick["hits"][0][2]
    if twins:
        res.findings.insert(0, _finding(
            f"Same picture as {twins} other printing{'s' if twins > 1 else ''} (see Candidates): "
            "only the set number tells them apart — check it on the stream.", "warn"))
    elif not quick["decisive"]:
        res.findings.insert(0, _finding(
            f"The closest picture ({sim:.2f}), but others come near — check it on the stream.",
            "warn"))
    res.findings.insert(0, _finding(
        f"Pictures only: matched by picture ({sim:.2f}), nothing read — language, printing "
        "and any grade not checked.", "note"))
    return res


def _unread(quick, frame, game, kw, exc):
    """Claude could not be asked: the closest picture, marked to check, and why."""
    res = _picture_only(quick, frame, game, kw)
    res.status = "check"
    res.method = "picture only (not read)"
    twins = quick.get("twins", 0)
    res.findings.insert(0, _finding(
        f"Not read — {api_problem(exc)} This is the closest picture "
        f"({quick['hits'][0][2]:.2f}), not checked"
        + (f"; {twins} other printing{'s' if twins > 1 else ''} share{'' if twins > 1 else 's'} "
           "its picture" if twins else "") + ".", "warn"))
    return res


def api_problem(exc):
    """A short, plain account of why Claude could not be asked."""
    text = str(exc) or exc.__class__.__name__
    low = text.lower()
    if "credit balance" in low:
        return ("Your Anthropic credit balance has run out: top it up under Plans & Billing "
                "at console.anthropic.com.")
    if "authentication" in low or "invalid x-api-key" in low or "api key" in low and "401" in low:
        return "The Anthropic API key was refused: check it with API key… on the Live lookup page."
    if "overloaded" in low or "529" in low:
        return "Claude is overloaded at the moment: it will be tried again on the next card."
    if "rate limit" in low or "429" in low:
        return "Too many requests a minute for this API key: slow down, or raise the limit."
    if isinstance(exc, (ConnectionError, TimeoutError)) or "connection" in low:
        return "Claude could not be reached (no connection)."
    return text


# ---------------------------------------------------------------- history

HISTORY_COLUMNS = ("date", "time", "status", "name", "number", "set", "printing", "graded",
                   "price", "tcgplayer", "match", "ebay", "uk_sold", "snapshot")


def history_row(res, date=None):
    r = res.reading or {}
    g = r.get("graded") or {}
    card = res.card
    return {
        "date": date or _dt.date.today().isoformat(),
        "time": res.when,
        "status": res.status,
        "name": card.name if card else r.get("name", ""),
        "number": card.number if card else r.get("number", ""),
        "set": card.set_name if card else r.get("set", ""),
        "printing": r.get("printing", ""),
        "graded": " ".join(p for p in (g.get("company"), g.get("grade")) if p),
        "price": res.headline,
        "tcgplayer": tcg_line(card).replace("TCGplayer: ", "") if card else "",
        "match": f"{res.score:.2f}" if res.score is not None else "",
        "ebay": res.ebay_url,
        "uk_sold": uk_line(res.uk),
        "snapshot": res.snapshot,
    }


def record(res, path=None):
    """Append a lookup to live-lookups.csv in the settings folder. Failing is not an error."""
    if res.status in ("no card", "error"):
        return
    path = path or os.path.join(settings_dir(), HISTORY_FILE)
    try:
        new = not os.path.exists(path)
        if not new:
            # A file from an older version, with fewer columns: start afresh
            # beside it rather than write rows its header does not describe.
            with open(path, encoding="utf-8") as fh:
                head = fh.readline().strip().split(",")
            if head != list(HISTORY_COLUMNS):
                os.replace(path, path[:-4] + f"-before-{_dt.date.today().isoformat()}.csv")
                new = True
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=HISTORY_COLUMNS)
            if new:
                w.writeheader()
            w.writerow(history_row(res))
    except OSError:
        pass


# ---------------------------------------------------------------- snapshots, for review

SNAP_DIR = "live-snapshots"
#: What a person can say about a lookup when reviewing it.
VERDICTS = ("right", "wrong", "")


def snapshots_root():
    return os.path.join(settings_dir(), SNAP_DIR)


def _jpeg(img, path, max_side=1600):
    if img is None:
        return
    im = img.convert("RGB")
    if max(im.size) > max_side:
        im = im.copy()
        im.thumbnail((max_side, max_side), Image.LANCZOS)
    im.save(path, "JPEG", quality=85)


def save_snapshot(res, frame, root=None):
    """
    Keep what a lookup saw and chose, so it can be checked by eye later:
    frame.jpg (the whole capture), card.jpg (the card as compared),
    match.jpg (the catalogue picture chosen), sheet.jpg (the numbered
    candidates the model picked from) and result.json. Returns the folder,
    also set on res.snapshot. Failing to save is not an error ('' back).
    """
    if res.status == "no card":
        return ""
    now = _dt.datetime.now()
    folder = os.path.join(root or snapshots_root(), now.date().isoformat(),
                          now.strftime("%H%M%S-") + f"{now.microsecond // 1000:03d}")
    try:
        os.makedirs(folder, exist_ok=True)
        _jpeg(frame, os.path.join(folder, "frame.jpg"))
        _jpeg(res.frame, os.path.join(folder, "card.jpg"))
        _jpeg(res.image, os.path.join(folder, "match.jpg"))
        if len(res.sheet) > 1:
            _jpeg(contact_sheet([im for _, im in res.sheet]), os.path.join(folder, "sheet.jpg"),
                  2400)
        res.snapshot = folder
        write_result(res)
    except OSError:
        return ""
    return folder


def snapshot_data(res):
    """The JSON kept beside a snapshot's pictures."""
    r = dict(res.reading or {})
    if r.get("box"):
        r["box"] = list(r["box"])
    card = res.card
    return dict(history_row(res), **{
        "card_id": card.id if card else "",
        "rarity": card.rarity if card else "",
        "label": res.label,
        "headline": res.headline,
        "lines": list(res.lines),
        "findings": [{"text": str(f), "level": getattr(f, "level", "note")}
                     for f in res.findings],
        "modifiers": list(res.modifiers),
        "method": res.method, "found_by": res.found_by, "seconds": round(res.seconds, 2),
        "timings": {k: round(v, 2) for k, v in (res.timings or {}).items()},
        "error": res.error, "reading": r,
        "sheet": [{"id": c.id, "name": c.name, "number": c.number, "set": c.set_name}
                  for c, _ in res.sheet],
        "uk": res.uk or {},
        "sold": {k: v for k, v in (res.sold or {}).items()
                 if k not in ("first_seen", "ended")},
        "verdict": "",
    })


def write_result(res):
    """(Re)write a snapshot's result.json — after the UK price arrives, say."""
    if not res.snapshot:
        return
    path = os.path.join(res.snapshot, "result.json")
    data = snapshot_data(res)
    try:
        with open(path, encoding="utf-8") as fh:
            data["verdict"] = json.load(fh).get("verdict", "")   # a verdict already given stays
    except (OSError, ValueError):
        pass
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
    os.replace(tmp, path)


def snapshot_days(root=None):
    """The days with snapshots, newest first ('2026-12-02', …)."""
    try:
        return sorted((d for d in os.listdir(root or snapshots_root())
                       if re.match(r"\d{4}-\d{2}-\d{2}$", d)), reverse=True)
    except OSError:
        return []


#: What a day's export holds of each read: enough to see what went wrong.
EXPORT_FILES = ("result.json", "frame.jpg", "card.jpg", "match.jpg", "sheet.jpg")


def export_day(day, out_path, root=None, errors=True):
    """
    One day's reads in a zip to hand on (to Claude, say): every read's
    pictures and result.json, plus reads.csv listing them all — the read,
    the pick, its status, the Review mark and how long each step took.
    `errors` False leaves out reads that failed outright (no credit, no
    network), which have nothing to look at. Returns (reads, bytes).
    """
    import csv
    import io
    import zipfile
    rows = load_snapshots(day, root)
    if not errors:
        rows = [d for d in rows if d.get("status") != "error"]
    lines = io.StringIO()
    cols = ("folder", "time", "status", "method", "found_by", "read_as", "picked", "card_id",
            "score", "verdict", "seconds", "timings", "error")
    w = csv.DictWriter(lines, fieldnames=cols)
    w.writeheader()
    tmp = out_path + ".part"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        for d in rows:
            name = os.path.basename(d["dir"])
            r = d.get("reading") or {}
            w.writerow({
                "folder": name, "time": d.get("time", ""), "status": d.get("status", ""),
                "method": d.get("method", ""), "found_by": d.get("found_by", ""),
                "read_as": " ".join(str(r.get(k) or "") for k in ("name", "number", "set")).strip(),
                "picked": " ".join(str(d.get(k) or "") for k in ("name", "number", "set")).strip(),
                "card_id": d.get("card_id", ""), "score": d.get("score", ""),
                "verdict": d.get("verdict", ""), "seconds": d.get("seconds", ""),
                "timings": json.dumps(d.get("timings") or {}),
                "error": (d.get("error") or "")[:200]})
            for f in EXPORT_FILES:
                path = os.path.join(d["dir"], f)
                if os.path.exists(path):
                    zf.write(path, f"{day}/{name}/{f}")
        zf.writestr(f"{day}/reads.csv", lines.getvalue())
    os.replace(tmp, out_path)
    return len(rows), os.path.getsize(out_path)


def load_snapshots(day, root=None):
    """Every snapshot of a day, oldest first: [dict from result.json, with 'dir']."""
    base = os.path.join(root or snapshots_root(), day)
    out = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        path = os.path.join(base, name, "result.json")
        try:
            with open(path, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        d["dir"] = os.path.join(base, name)
        out.append(d)
    return out


def set_verdict(folder, verdict):
    """Record a person's check of one lookup: 'right', 'wrong' or '' (not checked)."""
    if verdict not in VERDICTS:
        raise ValueError(verdict)
    path = os.path.join(folder, "result.json")
    with open(path, encoding="utf-8") as fh:
        d = json.load(fh)
    was = d.get("verdict", "")
    d["verdict"] = verdict
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(d, fh, indent=1)
    os.replace(tmp, path)
    if verdict != was:
        learn_from(folder, d)
    return d


#: How a card was cut out of the frame for its picture to be worth learning from.
LEARN_FROM = ("outline", "near the reading")


def learn_from(folder, d):
    """
    Marked right: the card as cut out of the stream is kept as another
    picture of the card it was (card_index.remember): as the picture model
    sees it, whatever the crop, and as a fingerprint when it was cut out
    along its outline (a loose crop is too rough a fingerprint). Unmarked or
    marked wrong: forgotten again.
    """
    card_id = d.get("card_id")
    if not card_id:
        return False
    from . import card_index
    tag = os.path.basename(os.path.dirname(folder)) + "-" + os.path.basename(folder)
    try:
        if d.get("verdict") == "right":
            with Image.open(os.path.join(folder, "card.jpg")) as im:
                return card_index.remember(card_id, d.get("name", ""), im.convert("RGB"), tag,
                                           fingerprint=d.get("found_by") in LEARN_FROM)
        return card_index.forget(card_id, tag)
    except Exception:                                       # noqa: BLE001
        return False


def review_summary(rows):
    """'12 of 20 checked · 10 right (83%)' for snapshot dicts, or '' when none is checked."""
    checked = [r for r in rows if r.get("verdict") in ("right", "wrong")]
    if not checked:
        return f"{len(rows)} read · none checked yet" if rows else ""
    right = sum(r["verdict"] == "right" for r in checked)
    return (f"{len(checked)} of {len(rows)} checked · {right} right "
            f"({100 * right // len(checked)}%)")


# ---------------------------------------------------------------- eBay UK sold (Comp Finder)

UK_TIMEOUT = 90


def uk_title(res):
    """The title searched on Comp Finder: the card's title, plus the grade on a slab."""
    g = (res.reading or {}).get("graded") or {}
    grade = " ".join(p for p in (g.get("company"), g.get("grade")) if p)
    return " ".join(p for p in (res.title, grade) if p)


def uk_line(uk):
    """'eBay UK sold: £12.50 (8 sales, £9.99–£15.00)', the error, or ''."""
    uk = uk or {}
    if uk.get("error"):
        return f"eBay UK sold: {uk['error']}"
    if uk.get("pending"):
        return "eBay UK sold: looking…"
    if "n" not in uk:
        return ""
    if not uk["n"]:
        return "eBay UK sold: no matching sales found"
    rng = f", £{uk['low']:.2f}–£{uk['high']:.2f}" if uk["n"] > 1 else ""
    return (f"eBay UK sold: £{uk['price']:.2f} ({uk['n']} sale{'s' if uk['n'] != 1 else ''}"
            f"{rng})")


def uk_price(res, post=None, cookie=None):
    """
    Recent eBay UK sales for the card, through Comp Finder and the Market
    page's house rules (`pricing.price_card`). Sets res.uk and returns it:
    {price, suggested, n, low, high, last, method, query} or {error}. Slow
    (seconds to a minute), so it runs after the reference prices are shown.
    """
    from . import pricing
    title = uk_title(res)
    if not title or res.status in ("error", "no card", "unsupported"):
        res.uk = {}
        return res.uk
    game = (res.card.game if res.card is not None else "") or "pokemon"
    try:
        ev = pricing.batch_comps([{"id": "live", "title": title}], cookie=cookie,
                                 timeout=UK_TIMEOUT, post=post).get("live") or {}
        put_back = ()
        if foreign(res.reading or {}):
            # A German card's sales are what Comp Finder calls foreign-language ones.
            from .market import language_reasons
            put_back = language_reasons(ev.get("sold"))
        p = pricing.price_card("live", title, ev.get("sold"), game, "NM",
                               status=ev.get("status", "ok"), put_back=put_back)
    except pricing.CompFinderError as exc:
        msg = str(exc)
        res.uk = {"error": "sign in to Comp Finder on the Market page" if "login" in msg
                  else msg[:120]}
        return res.uk
    except Exception as exc:                                # noqa: BLE001
        res.uk = {"error": (str(exc) or exc.__class__.__name__)[:120]}
        return res.uk
    res.uk = {"n": p.n_sales, "price": p.basis, "suggested": p.suggested,
              "low": p.totals[0] if p.totals else None,
              "high": p.totals[-1] if p.totals else None,
              "last": p.last_sold[:10], "method": p.method, "query": title,
              "left_out": len(p.excluded)}
    return res.uk


# ---------------------------------------------------------------- what it sold for

SALES_FILE = "live-sales.csv"
SALE_MAX_SIDE = 800

SALE_PROMPT = """This is a screenshot of the auction panel of a live-stream card sale
(eBay Live, Whatnot or similar): the lot being sold, its current price or bid, a
countdown timer, and perhaps who won it.

Reply with JSON only, no prose:
{"visible": true|false,
 "lot": "<lot number as shown, e.g. #007; empty if none>",
 "title": "<the lot's title as shown, e.g. Card on Screen>",
 "price": "<the current or final price shown under the title, with its currency, e.g. £15.00 — not the next bid on the Bid button; empty if none>",
 "postage": "<postage as shown, e.g. £2.90; empty if none>",
 "timer": "<the countdown as shown, e.g. 00:03; empty if none>",
 "state": "bidding|sold|unsold|waiting|none",
 "winner": "<the buyer's name: the leading bidder while bidding (eBay Live: \"crharri96 is winning\" → crharri96), or the winner by a trophy once it has ended; else empty>",
 "button": "<the text on the panel's main button, e.g. Bid £7.00, Sold out, Auction ended>"}

state: "bidding" while the lot is open (a timer running, a Bid button — even at 00:00
while the button still says Bid);
"sold" once it shows as sold or won — on eBay Live the button says "Sold out" and
the winner's name is shown beside a trophy; "unsold" if it ended with nobody
winning — on eBay Live the button says "Auction ended" and there is no winner,
even though a (starting) price is still shown; "waiting" between lots or before
bidding opens; "none" if no auction panel is visible (then visible is false).
A timer at 00:00 alone does not say which: go by the button and the winner."""

SALE_STATES = ("bidding", "sold", "unsold", "waiting", "none")


def parse_money(text):
    """'£7.00' → (7.0, '£'); '1.234,50 €' → (1234.5, '€'); '' → (None, '')."""
    text = str(text or "").strip()
    cur = next((c for c in ("£", "€", "$", "¥") if c in text), "")
    if not cur:
        m = re.search(r"\b(GBP|EUR|USD|CAD|AUD)\b", text, re.I)
        cur = {"GBP": "£", "EUR": "€", "USD": "$", "CAD": "$", "AUD": "$"}.get(
            m.group(1).upper(), "") if m else ""
    m = re.search(r"\d[\d.,\s]*", text)
    if not m:
        return None, cur
    num = re.sub(r"\s", "", m.group(0)).rstrip(".,")
    if re.search(r",\d{1,2}$", num) and "." not in num[-3:]:
        num = num.replace(".", "").replace(",", ".")       # 1.234,50 — a decimal comma
    else:
        num = num.replace(",", "")
    try:
        return float(num), cur
    except ValueError:
        return None, cur


def parse_timer(text):
    """'00:03' → 3, '1:05' → 65, '0:01:10' → 70, '12s' → 12; None if there is none."""
    text = str(text or "").strip()
    parts = re.findall(r"\d+", text)
    if not parts:
        return None
    if ":" in text:
        secs = 0
        for p in parts[-3:]:
            secs = secs * 60 + int(p)
        return secs
    return int(parts[0]) * (60 if re.search(r"\d\s*m", text) else 1)


def parse_sale(text):
    """The model's JSON answer about the auction panel → a tidy dict, or raises ValueError."""
    d = json_answer(text)
    price, cur = parse_money(d.get("price"))
    postage, pcur = parse_money(d.get("postage"))
    state = str(d.get("state") or "none").lower().strip()
    out = {
        "visible": bool(d.get("visible", True)),
        "lot": str(d.get("lot") or "").strip(),
        "title": str(d.get("title") or "").strip(),
        "price": price,
        "postage": postage,
        "currency": cur or pcur,
        "time_left": parse_timer(d.get("timer")),
        "state": state if state in SALE_STATES else "none",
        "winner": str(d.get("winner") or "").strip(),
        "button": str(d.get("button") or "").strip(),
    }
    # eBay Live's panel says it in so many words: trust the button over the
    # model's summary of it. "Sold out" (a winner by a trophy) is sold;
    # "Auction ended" with nobody winning is unsold, its price only the start.
    button = out["button"].casefold()
    if "sold" in button:
        out["state"] = "sold"
    elif "ended" in button:
        out["state"] = "sold" if out["winner"] else "unsold"
    if not out["visible"]:
        out["state"] = "none"
    return out


def read_sale(img, client_=None):
    """Read the auction panel with Claude. Returns parse_sale's dict, or raises."""
    content = [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                     "data": _jpeg_b64(img, SALE_MAX_SIDE)}},
        {"type": "text", "text": SALE_PROMPT},
    ]
    c = client_ or client()
    response = c.beta.messages.create(
        model=MODEL,
        max_tokens=1000,
        output_config={"effort": EFFORT},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": content}],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("the model declined to read this panel")
    text = "".join(b.text for b in response.content if b.type == "text")
    return parse_sale(text)


def money(value, cur="£"):
    return f"{cur or '£'}{value:,.2f}" if value is not None else ""


class SaleTracker:
    """
    Follows the auction panel from one reading to the next and says when a
    lot has finished and for how much. Readings are parse_sale's dicts.

    A lot is finished when the panel says sold (or unsold), or — if that
    moment was missed — when a new lot starts or the panel goes back to
    waiting; then the last price seen is taken as the price it went for.

    `feed` returns ([finished lots], seconds until the panel is worth reading
    again). Reads are spaced by the timer: seldom while plenty of time is
    left, every second or so near the end, when the final bids come in.
    """

    IDLE = 8.0          # between lots, or no panel in view
    NEAR_END = 6        # seconds left from which it is read every FAST seconds
    FAST = 1.0
    AHEAD = 4.0         # wake this long before the timer is due to run out
    MAX_WAIT = 20.0     # a timer can be extended by a late bid: never sleep longer

    def __init__(self):
        self.lot = None     # the lot being followed: dict
        self.last = None    # the last reading

    @staticmethod
    def _other(a, b):
        """Whether two readings are of different lots: by lot number, else by title."""
        la, lb = ((x.get("lot") or "").lstrip("#0 ") for x in (a, b))
        if la and lb:
            return la != lb
        ta, tb = ((x.get("title") or "").casefold().strip() for x in (a, b))
        return bool(ta and tb and ta != tb)

    def _new_lot(self, r, now):
        self.lot = {"lot": r.get("lot", ""), "title": r.get("title", ""), "price": None,
                    "postage": None, "currency": "", "winner": "", "first_seen": now,
                    "last_seen": now, "done": False}

    def _update(self, r, now):
        lot = self.lot
        for k in ("price", "postage"):
            if r.get(k) is not None:
                lot[k] = r[k]
        lot["currency"] = r.get("currency") or lot["currency"]
        lot["winner"] = r.get("winner") or lot["winner"]
        lot["lot"] = lot["lot"] or r.get("lot", "")
        lot["title"] = lot["title"] or r.get("title", "")
        lot["last_seen"] = now

    def _finish(self, outcome, how):
        lot = self.lot
        lot["done"] = True
        return {"lot": lot["lot"], "title": lot["title"],
                "price": lot["price"] if outcome != "unsold" else None,
                "postage": lot["postage"], "currency": lot["currency"] or "£",
                "outcome": outcome, "how": how, "winner": lot["winner"],
                "first_seen": lot["first_seen"], "ended": lot["last_seen"],
                "when": _dt.datetime.now().strftime("%H:%M:%S")}

    def _missed(self):
        """
        The lot followed ended unseen: what it was last seen at, if it had a
        price. Sold if someone was seen leading it; otherwise it may only have
        been the starting price, so it is "ended", not "sold".
        """
        lot = self.lot
        if lot and not lot["done"] and lot["price"] is not None:
            return self._finish("sold" if lot["winner"] else "ended", "last price seen")
        return None

    def feed(self, r, now=None):
        """One reading → ([finished lots], seconds until the next read)."""
        now = time.time() if now is None else now
        state = r.get("state", "none")
        sales = []

        def missed():
            s = self._missed()
            if s:
                sales.append(s)

        self.last = r
        if state in ("none", "waiting"):
            missed()
            if self.lot and self.lot["done"]:
                self.lot = None
            return sales, self.IDLE
        other = self.lot is not None and self._other(r, self.lot)
        if self.lot is None or other or (self.lot["done"] and state == "bidding"):
            missed()
            self._new_lot(r, now)
        self._update(r, now)
        if state == "bidding":
            left = r.get("time_left")
            if left is None:
                return sales, 3.0
            if left <= self.NEAR_END:
                return sales, self.FAST             # at zero: the "sold" screen comes next
            return sales, min(self.MAX_WAIT, max(self.FAST, left - self.AHEAD))
        if not self.lot["done"]:                    # sold / unsold, seen
            sales.append(self._finish(state, "seen " + state))
        return sales, self.IDLE / 2


SALE_COLUMNS = ("date", "time", "lot", "title", "outcome", "sold", "postage", "currency",
                "how", "winner", "card", "number", "set", "reference", "uk_sold",
                "snapshot")


def sale_line(sale):
    """'Sold for £7.00 + £2.90 postage (#007)', 'Unsold (#007)', 'Ended at …', or ''."""
    if not sale:
        return ""
    lot = f" ({sale['lot']})" if sale.get("lot") else ""
    if sale.get("outcome") == "unsold":
        return f"Unsold{lot}"
    cur = sale.get("currency") or "£"
    post = f" + {money(sale['postage'], cur)} postage" if sale.get("postage") else ""
    if sale.get("outcome") == "ended":
        return (f"Ended at {money(sale.get('price'), cur)}{post}{lot} — the end was missed, "
                "so not known whether it sold")
    seen = " — last price seen" if sale.get("how") == "last price seen" else ""
    return f"Sold for {money(sale.get('price'), cur)}{post}{lot}{seen}"


def record_sale(sale, res=None, path=None):
    """Append a finished lot to live-sales.csv, with the card read for it if any."""
    path = path or os.path.join(settings_dir(), SALES_FILE)
    card = res.card if res is not None else None
    r = (res.reading or {}) if res is not None else {}
    row = {"date": _dt.date.today().isoformat(), "time": sale.get("when", ""),
           "lot": sale.get("lot", ""), "title": sale.get("title", ""),
           "outcome": sale.get("outcome", ""),
           "sold": f"{sale['price']:.2f}" if sale.get("price") is not None else "",
           "postage": f"{sale['postage']:.2f}" if sale.get("postage") is not None else "",
           "currency": sale.get("currency", ""), "how": sale.get("how", ""),
           "winner": sale.get("winner", ""),
           "card": res.label if res is not None else "",
           "number": card.number if card else r.get("number", ""),
           "set": card.set_name if card else r.get("set", ""),
           "reference": res.headline if res is not None else "",
           "uk_sold": uk_line(res.uk) if res is not None else "",
           "snapshot": res.snapshot if res is not None else ""}
    try:
        new = not os.path.exists(path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=SALE_COLUMNS)
            if new:
                w.writeheader()
            w.writerow(row)
    except OSError:
        pass
    return row
