"""
Live sales: a slot per buyer during an eBay Live show, and a label per sale
telling you which slot the card goes in.

eBay creates the order the moment the hammer falls, and Comp Finder already
reads unshipped orders for its pull sheet (`GET /api/ebay/orders/pending`,
with the eBay connection it already holds). The Live sales page asks that
every few seconds while a show is running. Each order line it has not seen
before is a sale:

* **A new buyer** gets the next free slot — A1, A2 … A10, B1 … — and keeps it
  for the rest of the show.
* **A buyer seen before** gets the slot they already have, and the label says
  REPEAT and which of their purchases this is.

A buyer is the same rule as Comp Finder's Pack piles (`lib/piles.js`,
`pileKeyOf`): one eBay username at one delivery ADDRESS. Two addresses are two
parcels, so two slots; an order with no username is its own slot rather than
being guessed into anybody's. Slots handed out live therefore line up with the
piles Pack deals the same orders into.

**Typed sales.** If the feed is down a sale can be typed in by username. When
the eBay order for that buyer turns up afterwards it is matched to the typed
sale rather than printed a second time.

**Nothing is lost to a crash.** The show is saved to its own file after
every change, before anything prints, so reopening the app mid-show carries
on with the same slots. A label that did not print is marked and can be
printed again.

**Gone from eBay.** A sale whose order drops off the unshipped list (and is
not one whose postage label was printed — Comp Finder still lists those for a
few days) has most likely been cancelled. It is flagged so the card can be
pulled from its slot; nothing is freed automatically.

No Tk here: the page is live_sales_tab.py, the printing label_printer.py.
"""

import csv
import datetime as _dt
import json
import os
import re
import string

#: Where Comp Finder lists unshipped orders (the Pack page's source).
PENDING_PATH = "/api/ebay/orders/pending"

#: Slots per show: three rows of ten, A1–C10. A show past that carries on
#: into D1… and says so — a buyer is never refused a slot.
DEFAULT_ROWS = 3
DEFAULT_PER_ROW = 10

#: Seconds between asking Comp Finder for new orders, after the last answer.
DEFAULT_INTERVAL = 5

#: How long before pressing Start a sale may be and still count.
SINCE_CHOICES = (("Now", 0), ("15 min ago", 15), ("30 min ago", 30), ("1 hour ago", 60),
                 ("2 hours ago", 120))

#: A rehearsal replays the unshipped orders of this many days as if they
#: were selling now, one every REHEARSAL_GAP seconds.
REHEARSAL_DAYS = 3
REHEARSAL_GAP = 3

#: The label everything is laid out for, in mm — the Stream labels size.
LABEL_SIZE = (51.0, 25.0)

FILE_VERSION = 1


# ---------------------------------------------------------------- slots

def slot_name(index, per_row=DEFAULT_PER_ROW):
    """The `index`-th slot (from 0): A1 … A10, B1 … — past Z, AA1."""
    row, col = divmod(index, per_row)
    letters = ""
    row += 1
    while row:
        row, rem = divmod(row - 1, 26)
        letters = string.ascii_uppercase[rem] + letters
    return f"{letters}{col + 1}"


def slot_index(name, per_row=DEFAULT_PER_ROW):
    """The inverse of slot_name; None for something that is not a slot."""
    m = re.fullmatch(r"([A-Za-z]+)(\d+)", (name or "").strip())
    if not m:
        return None
    row = 0
    for ch in m.group(1).upper():
        row = row * 26 + (ord(ch) - 64)
    col = int(m.group(2))
    if not 1 <= col <= per_row:
        return None
    return (row - 1) * per_row + col - 1


def ordinal(n):
    if 10 <= n % 100 <= 20:
        suf = "th"
    else:
        suf = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


# ---------------------------------------------------------------- buyers

def norm_buyer(name):
    return (name or "").strip().lstrip("@").strip().lower()


def buyer_key(line):
    """Comp Finder's pileKeyOf: buyer at an address; no buyer → its own order."""
    buyer = norm_buyer(line.get("buyer"))
    if not buyer:
        return f"order:{line.get('orderId') or line.get('lineItemId') or ''}"
    return f"buyer:{buyer}|{line.get('shipKey') or ''}"


def parse_time(text):
    """An ISO time from eBay or this file, as an aware datetime (None if not one)."""
    if not text:
        return None
    try:
        t = _dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=_dt.timezone.utc)
    return t


def now_utc():
    return _dt.datetime.now(_dt.timezone.utc)


def iso(t):
    return t.astimezone(_dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# ---------------------------------------------------------------- the show

class Show:
    """
    One show's slots and sales, saved to `path` after every change.

    `slots`: key -> {slot, buyer, deliveryName, city, first}
    `sales`: list of dicts, in the order they came in — n, slot, key, buyer,
             title, quantity, at, source ('ebay'/'typed'), nth, printed,
             lineItemId/orderId (eBay), matched (a typed sale an eBay line
             was matched to), ignored, gone.
    """

    def __init__(self, path, started=None, since=None, rows=DEFAULT_ROWS,
                 per_row=DEFAULT_PER_ROW, rehearsal=False):
        self.path = path
        self.rehearsal = bool(rehearsal)
        # Whole seconds: the file keeps whole seconds, and a sale in the same
        # second as Start must not fall before it.
        self.started = (started or now_utc()).replace(microsecond=0)
        self.since = (since or self.started).replace(microsecond=0)
        self.ended = None
        self.rows = int(rows)
        self.per_row = int(per_row)
        self.slots = {}
        self.sales = []

    # ------------------------------------------------------------ files

    @classmethod
    def new(cls, folder, since_minutes=0, rows=DEFAULT_ROWS, per_row=DEFAULT_PER_ROW,
            started=None, rehearsal=False):
        """A new show. A rehearsal is filed as rehearsal-…, so it is never
        offered to resume as a show, and counts sales from REHEARSAL_DAYS back."""
        started = started or now_utc()
        os.makedirs(folder, exist_ok=True)
        stamp = started.astimezone().strftime("%Y-%m-%d-%H%M")
        kind = "rehearsal" if rehearsal else "show"
        path = os.path.join(folder, f"{kind}-{stamp}.json")
        n = 2
        while os.path.exists(path):
            path = os.path.join(folder, f"{kind}-{stamp}-{n}.json")
            n += 1
        if rehearsal:
            since_minutes = REHEARSAL_DAYS * 24 * 60
        show = cls(path, started=started,
                   since=started - _dt.timedelta(minutes=since_minutes),
                   rows=rows, per_row=per_row, rehearsal=rehearsal)
        show.save()
        return show

    @classmethod
    def load(cls, path):
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        show = cls(path, started=parse_time(data.get("started")),
                   since=parse_time(data.get("since")),
                   rows=data.get("rows") or DEFAULT_ROWS,
                   per_row=data.get("per_row") or DEFAULT_PER_ROW,
                   rehearsal=data.get("rehearsal", False))
        show.ended = parse_time(data.get("ended"))
        show.slots = dict(data.get("slots") or {})
        show.sales = list(data.get("sales") or [])
        return show

    def to_json(self):
        return {"version": FILE_VERSION, "started": iso(self.started), "since": iso(self.since),
                "ended": iso(self.ended) if self.ended else None,
                "rows": self.rows, "per_row": self.per_row, "rehearsal": self.rehearsal,
                "slots": self.slots, "sales": self.sales}

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.to_json(), fh, indent=1, ensure_ascii=False)
        os.replace(tmp, self.path)

    @property
    def capacity(self):
        return self.rows * self.per_row

    # ------------------------------------------------------------ slots

    def used_slots(self):
        return {v["slot"] for v in self.slots.values()}

    def next_slot(self):
        """The first slot nobody holds — a freed slot is handed out again."""
        used = self.used_slots()
        i = 0
        while slot_name(i, self.per_row) in used:
            i += 1
        return slot_name(i, self.per_row)

    def overflowed(self):
        return any((slot_index(s, self.per_row) or 0) >= self.capacity
                   for s in self.used_slots())

    def slot_of(self, key):
        return (self.slots.get(key) or {}).get("slot")

    def find(self, text):
        """Slots whose buyer, delivery name or slot matches `text`."""
        q = norm_buyer(text)
        if not q:
            return []
        out = []
        for key, v in self.slots.items():
            hay = " ".join(str(v.get(k) or "") for k in ("slot", "buyer", "deliveryName")).lower()
            if q in hay:
                out.append(dict(v, key=key, sales=self.count(key)))
        return sorted(out, key=lambda v: slot_index(v["slot"], self.per_row) or 0)

    def count(self, key):
        """Sales held in a slot. A typed sale its eBay order was matched to
        is counted once, as the order."""
        return sum(1 for s in self.sales if s["key"] == key and not s.get("ignored")
                   and not s.get("matched"))

    def _slot_for(self, key, line):
        """The key's slot, giving it the next one if it has none. -> (slot, new?)"""
        have = self.slots.get(key)
        if have:
            for k, src in (("deliveryName", "deliveryName"), ("city", "deliveryCity")):
                if not have.get(k) and line.get(src):
                    have[k] = line[src]
            return have["slot"], False
        slot = self.next_slot()
        self.slots[key] = {"slot": slot, "buyer": (line.get("buyer") or "").strip(),
                           "deliveryName": line.get("deliveryName") or "",
                           "city": line.get("deliveryCity") or "",
                           "first": iso(now_utc())}
        return slot, True

    # ------------------------------------------------------------ sales

    def _sale(self, key, slot, line, source):
        nth = self.count(key) + 1
        sale = {"n": len(self.sales) + 1, "slot": slot, "key": key,
                "buyer": (line.get("buyer") or "").strip(),
                "title": (line.get("variation") and f"{line.get('title', '')} — {line['variation']}")
                or line.get("title") or "",
                "sku": line.get("sku") or "", "quantity": int(line.get("quantity") or 1),
                "at": iso(now_utc()), "orderDate": line.get("orderDate") or "",
                "source": source, "nth": nth, "printed": False}
        if self.rehearsal:
            sale["rehearsal"] = True
        if source == "ebay":
            sale["lineItemId"] = str(line.get("lineItemId") or "")
            sale["orderId"] = str(line.get("orderId") or "")
        self.sales.append(sale)
        return sale

    def seen_line_ids(self):
        return {s["lineItemId"] for s in self.sales if s.get("lineItemId")}

    def take_lines(self, lines, labelled_ok=True):
        """
        Fold one answer from Comp Finder into the show. Returns
        (new sales to print, sales just found gone from eBay). Lines from
        before `since`, label-printed lines and lines already seen are
        skipped.
        """
        seen = self.seen_line_ids()
        current = set()
        fresh = []
        for line in lines or ():
            lid = str(line.get("lineItemId") or "")
            if not lid:
                continue
            current.add(lid)
            if lid in seen or line.get("labelPrinted"):
                continue
            when = parse_time(line.get("orderDate"))
            if when is None or when < self.since:
                continue
            seen.add(lid)
            fresh.append(line)
        fresh.sort(key=lambda l: (l.get("orderDate") or "", str(l.get("lineItemId"))))

        new = []
        for line in fresh:
            typed = self._typed_waiting(line)
            if typed is not None:
                # The eBay order for a sale typed in while the feed was down:
                # the label is already on the card.
                typed["matched"] = str(line.get("lineItemId"))
                key = buyer_key(line)
                old = typed["key"]
                if old != key and key not in self.slots:
                    # The typed slot learns the buyer's address from the order.
                    self.slots[key] = self.slots.pop(old)
                    for s in self.sales:
                        if s["key"] == old:
                            s["key"] = key
                    self._slot_for(key, line)
                rec = self._sale(key, typed["slot"], line, "ebay")
                rec["printed"] = True
                rec["nth"] = typed["nth"]
                rec["matchedTyped"] = typed["n"]
                continue
            key = buyer_key(line)
            slot, _ = self._slot_for(key, line)
            new.append(self._sale(key, slot, line, "ebay"))

        gone = []
        if labelled_ok:
            for s in self.sales:
                if (s.get("source") == "ebay" and s.get("lineItemId") not in current
                        and not s.get("gone") and not s.get("ignored")):
                    s["gone"] = True
                    gone.append(s)
        if fresh or gone:
            self.save()
        return new, gone

    def _typed_waiting(self, line):
        """The earliest typed sale for this line's buyer not yet matched to an order."""
        buyer = norm_buyer(line.get("buyer"))
        if not buyer:
            return None
        for s in self.sales:
            if (s.get("source") == "typed" and not s.get("matched") and not s.get("ignored")
                    and norm_buyer(s.get("buyer")) == buyer):
                return s
        return None

    def type_sale(self, buyer, title=""):
        """A sale typed by hand (the feed is down, or a sale eBay did not list)."""
        buyer = (buyer or "").strip().lstrip("@").strip()
        if not buyer:
            raise ValueError("type the buyer's eBay username")
        b = norm_buyer(buyer)
        # Same buyer already holding a slot (at whatever address): use it.
        key = next((k for k, v in self.slots.items() if norm_buyer(v.get("buyer")) == b), None)
        line = {"buyer": buyer, "title": title}
        if key is None:
            key = f"buyer:{b}|"
        slot, _ = self._slot_for(key, line)
        sale = self._sale(key, slot, line, "typed")
        self.save()
        return sale

    def ignore(self, n, ignored=True):
        """
        Mark sale `n` as not a stream sale (or not, again). A slot left with no
        sales is freed for the next new buyer.
        """
        sale = self.sale(n)
        sale["ignored"] = bool(ignored)
        if ignored and self.count(sale["key"]) == 0:
            self.slots.pop(sale["key"], None)
        elif not ignored and sale["key"] not in self.slots:
            slot = sale["slot"] if sale["slot"] not in self.used_slots() else self.next_slot()
            sale["slot"] = slot
            self.slots[sale["key"]] = {"slot": slot, "buyer": sale.get("buyer", ""),
                                       "deliveryName": "", "city": "", "first": sale["at"]}
        self.save()
        return sale

    def sale(self, n):
        for s in self.sales:
            if s["n"] == n:
                return s
        raise KeyError(n)

    def mark_printed(self, n, printed=True):
        self.sale(n)["printed"] = bool(printed)
        self.save()

    def end(self):
        self.ended = now_utc()
        self.save()

    # ------------------------------------------------------------ after the show

    def slot_rows(self):
        """One row per slot in slot order: what goes in each parcel."""
        rows = []
        for key, v in self.slots.items():
            items = [s for s in self.sales if s["key"] == key and not s.get("ignored")
                     and not s.get("matched")]
            rows.append({"slot": v["slot"], "buyer": v.get("buyer", ""),
                         "deliveryName": v.get("deliveryName", ""), "city": v.get("city", ""),
                         "items": len(items), "cards": sum(s["quantity"] for s in items),
                         "titles": [s["title"] for s in items], "key": key})
        rows.sort(key=lambda r: slot_index(r["slot"], self.per_row) or 0)
        return rows

    def write_packing_list(self, path):
        with open(path, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["Slot", "Buyer", "Delivery name", "City", "Sales", "Cards", "Items"])
            for r in self.slot_rows():
                w.writerow([r["slot"], r["buyer"], r["deliveryName"], r["city"], r["items"],
                            r["cards"], " | ".join(r["titles"])])
        return path


def shows_folder():
    from .conditioning import settings_dir
    return os.path.join(settings_dir(), "live-sales")


def open_show(folder=None):
    """The newest show in `folder` that has not been ended, or None."""
    folder = folder or shows_folder()
    try:
        names = sorted((n for n in os.listdir(folder)
                        if n.startswith("show-") and n.endswith(".json")),
                       key=lambda n: os.path.getmtime(os.path.join(folder, n)), reverse=True)
    except OSError:
        return None
    for name in names:
        try:
            show = Show.load(os.path.join(folder, name))
        except (OSError, ValueError):
            continue
        if show.ended is None:
            return show
    return None


def read_answer(res):
    """
    Comp Finder's answer to the pending-orders call -> (lines, labelled_ok).
    Raises RuntimeError with Comp Finder's own words when it refused.
    """
    if not isinstance(res, dict):
        raise RuntimeError("Comp Finder sent back something that is not an answer")
    if not res.get("ok"):
        raise RuntimeError(res.get("error") or "Comp Finder could not read your eBay orders")
    return list(res.get("lines") or []), not res.get("labelledError")


# ---------------------------------------------------------------- the label

_FONT_FILES = {
    True: ("arialbd.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"),
    False: ("arial.ttf", "Arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"),
}
_font_cache = {}


def _font(size, bold=False):
    from PIL import ImageFont
    size = max(6, int(round(size)))
    k = (size, bold)
    if k in _font_cache:
        return _font_cache[k]
    font = None
    dirs = [""]
    windir = os.environ.get("WINDIR")
    if windir:
        dirs.append(os.path.join(windir, "Fonts"))
    dirs += ["/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/truetype/liberation",
             "/Library/Fonts", "/System/Library/Fonts/Supplemental"]
    for name in _FONT_FILES[bold]:
        for d in dirs:
            try:
                font = ImageFont.truetype(os.path.join(d, name) if d else name, size)
                break
            except OSError:
                continue
        if font:
            break
    if font is None:
        try:
            font = ImageFont.load_default(size)
        except TypeError:
            font = ImageFont.load_default()
    _font_cache[k] = font
    return font


def _fit(draw, text, room, largest, smallest, bold=False):
    """(text, font): `text` at the largest size that fits `room` px, else cut with …"""
    size = largest
    while size >= smallest:
        f = _font(size, bold)
        if draw.textlength(text, font=f) <= room:
            return text, f
        size -= 1
    f = _font(smallest, bold)
    while text and draw.textlength(text + "…", font=f) > room:
        text = text[:-1]
    return (text.rstrip() + "…") if text else "", f


def _wrap2(draw, text, room, size, bold=False):
    """`text` over at most two lines of `room` px; the second cut with … if need be."""
    f = _font(size, bold)
    words = (text or "").split()
    first = ""
    while words and draw.textlength((first + " " + words[0]).strip(), font=f) <= room:
        first = (first + " " + words.pop(0)).strip()
    if not first and words:
        cut, f = _fit(draw, " ".join(words), room, size, size, bold)
        return [cut], f
    rest = " ".join(words)
    if not rest:
        return [first], f
    second, _ = _fit(draw, rest, room, size, size, bold)
    return [first, second], f


def tag_parts(sale):
    """The bottom line's pieces, most important first: NEW BUYER / REPEAT · 3rd,
    ×2, the sale's number, its time."""
    nth = int(sale.get("nth") or 1)
    parts = [f"REPEAT · {ordinal(nth)}" if nth > 1 else "NEW BUYER"]
    if sale.get("rehearsal"):
        # Kept before the number and time, so it is the last thing cut.
        parts.append("TEST")
    if int(sale.get("quantity") or 1) > 1:
        parts.append(f"×{sale['quantity']}")
    if sale.get("n"):
        parts.append(f"#{sale['n']}")
    when = parse_time(sale.get("at"))
    if when:
        parts.append(when.astimezone().strftime("%H:%M"))
    return parts


def label_lines(sale):
    """What a sale's label says: (slot, buyer, title, tag line)."""
    return (sale.get("slot") or "?", sale.get("buyer") or "(no username)",
            sale.get("title") or "", " · ".join(tag_parts(sale)))


def render_label(sale, dpi=203, size=LABEL_SIZE, adjust=None):
    """
    The label as a black-and-white image at `dpi`: the slot big in a black
    badge on the left, then the buyer, the card (two lines) and NEW BUYER /
    REPEAT · 3rd. `adjust` is the Stream labels layout (space kept clear on
    each side, a nudge), so a printer set up for those prints these square.
    """
    from PIL import Image, ImageDraw
    from . import labels as stream_labels
    adj = stream_labels.clean_adjust(adjust if adjust is not None
                                     else stream_labels.saved_adjust())
    px = dpi / 25.4
    W, H = int(round(size[0] * px)), int(round(size[1] * px))
    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)
    left = (adj["left"] + adj["shift_x"]) * px
    right = W - (adj["right"] - adj["shift_x"]) * px
    top = (adj["top"] - adj["shift_y"]) * px
    bottom = H - (adj["bottom"] + adj["shift_y"]) * px
    pad = 1.0 * px
    left, top, right, bottom = left + pad * 0.3, top + pad * 0.6, right - pad * 0.3, bottom - pad * 0.6
    h = bottom - top
    slot, buyer, title, tag = label_lines(sale)

    # The badge: the slot, as big as it will go — read from across the desk.
    bw = min(h * 1.15, (right - left) * 0.42)
    d.rounded_rectangle([left, top, left + bw, bottom], radius=1.2 * px, fill=0)
    stext, sf = _fit(d, slot, bw - 1.6 * px, int(h * 0.62), int(h * 0.28), bold=True)
    box = d.textbbox((0, 0), stext, font=sf)
    d.text((left + (bw - (box[2] - box[0])) / 2 - box[0],
            top + (h - (box[3] - box[1])) / 2 - box[1]), stext, font=sf, fill=255)

    x = left + bw + 1.4 * px
    room = right - x
    y = top
    btext, bf = _fit(d, buyer, room, int(3.4 * px), int(2.2 * px), bold=True)
    d.text((x, y), btext, font=bf, fill=0)
    y += bf.getbbox("Ag")[3] + 0.6 * px
    tlines, tf = _wrap2(d, title, room, int(2.5 * px))
    for ln in tlines:
        d.text((x, y), ln, font=tf, fill=0)
        y += tf.getbbox("Ag")[3] + 0.2 * px
    # The tag loses its time, then its number, before it is cut.
    parts = tag_parts(sale)
    while len(parts) > 1 and d.textlength(" · ".join(parts), font=_font(int(2.2 * px), True)) > room:
        parts.pop()
    gtext, gf = _fit(d, " · ".join(parts), room, int(2.6 * px), int(1.8 * px), bold=True)
    gy = bottom - gf.getbbox("Ag")[3]
    if int(sale.get("nth") or 1) > 1:
        # A repeat buyer's tag is reversed out, so it is seen before it is read.
        gb = d.textbbox((x, gy), gtext, font=gf)
        d.rectangle([gb[0] - 0.5 * px, gb[1] - 0.3 * px, gb[2] + 0.5 * px, gb[3] + 0.3 * px],
                    fill=0)
        d.text((x, gy), gtext, font=gf, fill=255)
    else:
        d.text((x, gy), gtext, font=gf, fill=0)
    return img.point(lambda v: 0 if v < 140 else 255, "1")
