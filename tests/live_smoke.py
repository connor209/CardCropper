"""
Live lookup (cardcropper/live.py, live_overlay.py, live_tab.py), offline.

Claude, the catalogue, the card pictures and the screen are all stood in
for, so this needs no network and no API key. Where there is a display the
overlay itself is built, fed a fake screen and closed.

    python3 -m tests.live_smoke
"""

import os
import shutil
import sys
import tempfile
import urllib.parse
from types import SimpleNamespace

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cardcropper import catalog, live  # noqa: E402
from tests.catalog_smoke import FakeGet, synthetic  # noqa: E402


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def detector_checks():
    d = live.StillDetector()
    a, b = synthetic(1), synthetic(2)
    t = 0.0
    check(d.feed(a, t) == "moving", "first frame is movement")
    check(d.feed(a, t + 0.3) == "waiting", "not still for long enough")
    check(d.feed(a, t + 0.9) == "new", "held still: read it")
    check(d.feed(a, t + 1.3) == "same", "the same card is not read twice")
    check(d.feed(a, t + 5.0) == "same", "however long it is held")
    check(d.feed(b, t + 5.3) == "moving", "a new card arriving is movement")
    check(d.feed(b, t + 5.6) == "waiting", "…then waits")
    check(d.feed(b, t + 6.0) == "new", "a different card is read")
    flat = Image.new("RGB", (240, 330), (12, 12, 12))
    d.feed(flat, t + 7.0)
    check(d.feed(flat, t + 8.0) == "blank", "an empty frame is never read")
    d.feed(b, t + 9.0)
    d.feed(b, t + 10.0)
    d.reset()
    check(d.feed(b, t + 10.5) == "new", "reset reads the same picture again")


def reading_checks():
    r = live.parse_reading('Sure: {"card_visible": true, "game": "pokemon", "name": "Pikachu",'
                           ' "number": "58/102", "set": "Base", "printing": "Reverse Holo",'
                           ' "graded": {"company": "PSA", "grade": "9", "cert": "12345678"},'
                           ' "box": [0.1, 0.1, 0.9, 0.95], "confidence": "high"}')
    check(r["name"] == "Pikachu" and r["printing"] == "reverse holo", r)
    check(r["graded"] == {"company": "PSA", "grade": "9", "cert": "12345678"}, r)
    check(r["box"] == (0.1, 0.1, 0.9, 0.95), r)
    check(live.parse_reading('{"card_visible": true, "name": ""}')["card_visible"] is False,
          "no name, no card")
    check(live.parse_reading('{"name": "X", "box": [0, 0, 0.01, 0.01]}')["box"] is None,
          "a sliver of a box is ignored")
    try:
        live.parse_reading("I cannot see a card.")
        raise AssertionError("prose without JSON must raise")
    except ValueError:
        pass
    check(live.queries({"name": "Pikachu", "number": "58/102", "set": ""}) ==
          ["Pikachu 58/102", "Pikachu"], "queries without a set")
    check(live.claimed_printing({"name": "Pikachu", "printing": "reverse holo"}) ==
          {"reverse"}, "reverse holo as parse_title reads it")
    check(live.claimed_printing({"name": "Pikachu", "printing": "unknown"}) == set(), "unknown")
    card = SimpleNamespace(game="pokemon", number="058")
    check(live.numbers_agree("58/102", card) and live.numbers_agree("058/102", card), "58")
    check(not live.numbers_agree("5/102", card) and not live.numbers_agree("", card), "5")
    check(live.numbers_agree("swsh-050", SimpleNamespace(game="pokemon", number="SWSH050")),
          "promo codes")
    check(live.numbers_agree("lob-en005", SimpleNamespace(game="yugioh", number="LOB-EN005")),
          "set codes")
    check(live.catalogue_game({"game": "mtg"}) == "", "no catalogue for Magic")
    check(live.catalogue_game({"game": "pokemon", "language": "ja"}) == "pokemon-jp", "jp")
    check(live.catalogue_game({"game": "other"}, "yugioh") == "yugioh", "the game set wins")


def pika_reading(**kw):
    r = {"card_visible": True, "game": "pokemon", "language": "en", "name": "Pikachu",
         "number": "58/102", "set": "Base Set", "printing": "unknown", "graded": None,
         "box": None, "confidence": "high", "note": ""}
    r.update(kw)
    return r


def fake_price(card, get=None, printing=()):
    return {"prices": [("Trend", 14.44), ("30-day average", 12.24)], "variant": [],
            "sure": True, "approx": False, "created": "2026-12-02"}


def lookup_checks():
    pika = synthetic(1)
    get = FakeGet()
    res = live.lookup(pika_reading(), pika, get=get, load_image=lambda url: pika,
                      price_for=fake_price)
    check(res.status == "ok" and res.card.id == "base1-58", (res.status, res.findings))
    check(res.headline.startswith("€14.44"), res.headline)
    check(any("TCGplayer" in line and "$10.56" in line for line in res.lines), res.lines)
    check(res.label == "Pikachu 58/102 · Base", res.label)
    check(any("Normal, Reverse Holo" in f for f in res.findings),
          f"two printings must be flagged: {res.findings}")
    check("ebay.co.uk" in res.ebay_url and res.title == "Pikachu 58/102 Base Set", res.title)
    check(res.score is not None and res.score >= catalog.SAME_CARD, res.score)

    # The number read is not the catalogue's, and the picture is another card.
    res = live.lookup(pika_reading(number="12/102"), synthetic(7), get=get,
                      load_image=lambda url: pika, price_for=fake_price)
    check(res.status == "check" and str(res.findings[0]).startswith("Check the match"),
          (res.status, res.findings))

    res = live.lookup(pika_reading(graded={"company": "PSA", "grade": "10", "cert": "777"}),
                      pika, get=get, load_image=lambda url: pika, price_for=fake_price)
    check(any("PSA 10, cert 777" in f and "raw card" in f for f in res.findings), res.findings)

    res = live.lookup(pika_reading(name="Nonexistentmon", number=""), pika, get=get,
                      load_image=lambda url: pika, price_for=fake_price)
    check(res.status == "not found" and res.card is None and res.ebay_url, res)

    res = live.lookup(pika_reading(game="mtg", name="Black Lotus"), pika, get=get,
                      price_for=fake_price)
    check(res.status == "unsupported" and "Black+Lotus" in res.ebay_url, res.ebay_url)

    check(live.lookup(pika_reading(card_visible=False), pika).status == "no card", "no card")

    # Read as reverse holo, but the catalogue lists only a normal print.
    res = live.lookup(pika_reading(name="Squirtle", number="63/102", printing="reverse holo"),
                      None, get=get, price_for=fake_price)
    check(any("lists only Normal" in f for f in res.findings), res.findings)
    check(not any("Comes as" in f for f in res.findings), "one printing: no 'comes as'")

    # A frame larger than the card: the model's box cuts the card out.
    frame = Image.new("RGB", (800, 600), (30, 30, 30))
    frame.paste(pika, (300, 100))
    cut = live.crop_box(frame, (300 / 800, 100 / 600, 540 / 800, 430 / 600))
    check(abs(cut.size[0] - 240) < 30 and abs(cut.size[1] - 330) < 40, cut.size)
    return res


def printing(i, hp, attacks, rarity="Rare Holo", artist="Ken Sugimori", date="2020/01/01"):
    return {"id": f"set{i}-25", "name": "Pikachu", "number": str(i * 10), "rarity": rarity,
            "hp": hp, "artist": artist, "attacks": [{"name": a} for a in attacks],
            "set": {"id": f"set{i}", "name": f"Set {i}", "printedTotal": 200,
                    "releaseDate": date},
            "images": {"small": f"img{i}.png", "large": f"img{i}_hires.png"},
            "tcgplayer": {"prices": {"holofoil": {"market": 1.0 + i}}}}


PRINTINGS = [printing(1, "60", ["Gnaw", "Thunder Jolt"], date="1999/01/09"),
             printing(2, "70", ["Quick Attack", "Thunderbolt"], date="2010/05/05"),
             printing(3, "60", ["Thunder Shock"], rarity="Illustration Rare",
                      artist="Mitsuhiro Arita", date="2023/11/03"),
             printing(4, "80", ["Electro Ball"], date="2021/02/02"),
             printing(5, "60", ["Gnaw", "Thunder Jolt"], date="2016/11/02")]
ART = {f"img{i}.png": synthetic(100 + i) for i in range(1, 6)}


class PrintingsGet:
    """pokemontcg.io holding five printings of Pikachu, asked for by exact name."""

    def __init__(self):
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append(url)
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if q.get("q") == ['name:"pikachu"']:
            check("hp" in q["select"][0] and "attacks" in q["select"][0], "hp asked for")
            check(q["pageSize"] == ["250"], "every printing asked for")
            return {"data": PRINTINGS}
        return {"data": []}


def printings_checks():
    load = ART.__getitem__
    blind = pika_reading(number="", set="")
    # Nothing but the name: every printing is a candidate, the newest first.
    cards, extras, err = live.candidates(blind, "pokemon", get=PrintingsGet())
    check(len(cards) == 5 and cards[0].id == "set3-25" and not err, [c.id for c in cards])
    check(extras["set2-25"]["hp"] == "70", extras)

    # HP and attacks pick out the right printings before any picture is seen.
    read = dict(blind, hp="70", attacks=["Thunderbolt"])
    short = live.shortlist(read, cards, extras, None, load)
    check(short[0][0].id == "set2-25", [c.id for c, *_ in short])
    read = dict(blind, hp="60", attacks=["Thunder Shock"], style="illustration rare",
                illustrator="Mitsuhiro Arita")
    check(live.shortlist(read, cards, extras, None, load)[0][0].id == "set3-25", "by art")

    # Two printings read the same (1 and 5): the frame's picture decides.
    frame = ART["img5.png"]
    read = dict(blind, hp="60", attacks=["Gnaw", "Thunder Jolt"])
    short = live.shortlist(read, cards, extras, frame, load)
    check(short[0][0].id == "set5-25", [(c.id, round(sc, 2)) for c, _, sc, _ in short])

    # The model picks by eye from the numbered sheet.
    seen = []

    def picker(img, images):
        seen.append(len(images))
        idx = next(i for i, im in enumerate(images) if im is ART["img4.png"])
        return idx, "high", "same artwork"
    res = live.lookup(blind, ART["img4.png"], get=PrintingsGet(), load_image=load,
                      price_for=fake_price, picker=picker)
    check(seen == [5], f"all five shown: {seen}")
    check(res.card.id == "set4-25" and res.status == "ok" and res.method == "picked by eye",
          (res.card.id, res.status, res.method, res.findings))
    check(str(res.findings[0]).startswith("Picked by eye from 5 of 5 printings"), res.findings)
    check(res.image is ART["img4.png"], "the catalogue picture shown is the one picked")

    res = live.lookup(blind, ART["img4.png"], get=PrintingsGet(), load_image=load,
                      price_for=fake_price, picker=lambda img, ims: (None, "low", ""))
    check(res.status == "check" and any("None of the 5" in f for f in res.findings),
          res.findings)

    res = live.lookup(blind, ART["img4.png"], get=PrintingsGet(), load_image=load,
                      price_for=fake_price, picker=lambda img, ims: (0, "medium", "maybe"))
    check(res.status == "check" and any("picture match is medium" in f for f in res.findings),
          res.findings)

    # A legible number settles it without asking.
    asked = []
    res = live.lookup(dict(blind, number="20/200"), ART["img2.png"], get=PrintingsGet(),
                      load_image=load, price_for=fake_price,
                      picker=lambda img, ims: asked.append(1) or (0, "high", ""))
    check(res.card.id == "set2-25" and res.status == "ok" and not asked,
          (res.card.id, res.status, asked))

    sheet = live.contact_sheet([ART[f"img{i}.png"] for i in range(1, 6)] + [None])
    check(sheet.size == (4 * 188 + 8, 2 * 258 + 8), sheet.size)


class SeqClient:
    """Answers each request with the next canned text."""

    def __init__(self, *texts):
        self.texts, self.sent = list(texts), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.sent.append(kw)
        return SimpleNamespace(stop_reason="end_turn", model=kw["model"],
                               content=[SimpleNamespace(type="text", text=self.texts.pop(0))])


def pick_run_checks():
    load = ART.__getitem__
    c = SeqClient('{"card_visible": true, "game": "pokemon", "name": "Pikachu", "hp": "HP 80",'
                  ' "attacks": ["Electro Ball"], "confidence": "high"}',
                  '{"pick": 1, "confidence": "high", "why": "same pose"}')
    res = live.run(ART["img4.png"], client_=c, get=PrintingsGet(), load_image=load,
                   price_for=fake_price)
    check(res.status == "ok" and res.card.id == "set4-25", (res.status, res.error, res.card))
    check(res.reading["hp"] == "80" and res.method == "reading", res.reading)
    check(len(c.sent) == 1, "HP and attacks single it out and the picture agrees: no sheet")

    # HP 60 fits three printings: the sheet is shown and the model picks.
    c = SeqClient('{"card_visible": true, "game": "pokemon", "name": "Pikachu", "hp": "60",'
                  ' "confidence": "high"}',
                  '{"pick": 1, "confidence": "high", "why": "same pose"}')
    res = live.run(ART["img5.png"], client_=c, get=PrintingsGet(), load_image=load,
                   price_for=fake_price)
    check(res.status == "ok" and res.card.id == "set5-25" and res.method == "picked by eye",
          (res.status, res.card.id, res.method))
    second = c.sent[1]["messages"][0]["content"]
    check([b["type"] for b in second] == ["image", "image", "text"], "frame, sheet, question")
    check('"Pikachu"' in second[2]["text"], "the name is in the question")
    check(len(c.sent) == 2, "two requests per card")
    idx, conf, _ = live.pick_from_sheet(ART["img1.png"], [ART["img1.png"]] * 3, "Pikachu",
                                        SeqClient('{"pick": 9, "confidence": "high"}'))
    check(idx is None, "a pick off the sheet is no pick")


class FakeClient:
    """Stands in for anthropic.Anthropic: records the request, answers with JSON."""

    def __init__(self, text, stop="end_turn"):
        self.sent = None
        self.text, self.stop = text, stop
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.sent = kw
        return SimpleNamespace(stop_reason=self.stop, model=kw["model"],
                               content=[SimpleNamespace(type="text", text=self.text)])


def run_checks(work):
    pika = synthetic(1)
    big = pika.resize((2400, 3300))
    fc = FakeClient('{"card_visible": true, "game": "pokemon", "name": "Pikachu", '
                    '"number": "58/102", "set": "Base", "printing": "normal", '
                    '"confidence": "high"}')
    res = live.run(big, game="pokemon", client_=fc, get=FakeGet(),
                   load_image=lambda url: pika, price_for=fake_price)
    check(res.status == "ok" and res.card.id == "base1-58", (res.status, res.error))
    sent = fc.sent
    check(sent["model"] == live.MODEL and sent["fallbacks"] == "default", sent.keys())
    img = sent["messages"][0]["content"][0]
    check(img["type"] == "image" and img["source"]["media_type"] == "image/jpeg", img)
    import base64
    import io
    with Image.open(io.BytesIO(base64.b64decode(img["source"]["data"]))) as im:
        check(max(im.size) <= live.MAX_SIDE, f"frame not downscaled: {im.size}")
    check("Pokémon" in sent["messages"][0]["content"][1]["text"], "game hint sent")

    res = live.run(pika, client_=FakeClient("{}", stop="refusal"))
    check(res.status == "error" and "declined" in res.error, res.error)

    path = os.path.join(work, "history.csv")
    live.record(live.run(pika, client_=fc, get=FakeGet(), load_image=lambda url: pika,
                         price_for=fake_price), path)
    live.record(res, path)                       # errors are not kept
    with open(path, encoding="utf-8") as fh:
        rows = fh.read().splitlines()
    check(len(rows) == 2 and rows[0].startswith("date,time,status") and "Pikachu" in rows[1],
          rows)


def key_checks(work):
    old_env = os.environ.pop(live.KEY_ENV, None)
    orig = live.settings_dir
    live.settings_dir = lambda: work
    try:
        check(live.api_key() == "", "no key yet")
        live.save_api_key("  sk-test-123  ")
        check(live.api_key() == "sk-test-123", "saved key read back")
        os.environ[live.KEY_ENV] = "sk-env"
        check(live.api_key() == "sk-env", "the environment wins")
        del os.environ[live.KEY_ENV]
        live.save_api_key("")
        check(live.api_key() == "" and not os.path.exists(live.key_path()), "key removed")
    finally:
        live.settings_dir = orig
        if old_env is not None:
            os.environ[live.KEY_ENV] = old_env


def window_checks(work):
    """Build the page and the overlay against a fake screen, where there is a display."""
    try:
        import tkinter as tk
        root = tk.Tk()
    except Exception as exc:                                # noqa: BLE001
        print(f"live smoke: no display, window not built ({exc.__class__.__name__})")
        return
    from cardcropper import folders, ui
    from cardcropper.live_overlay import LiveOverlay
    from cardcropper.live_tab import LiveTab
    orig = folders._settings_path
    folders._settings_path = lambda: os.path.join(work, "settings.json")
    orig_dir = live.settings_dir
    live.settings_dir = lambda: work
    try:
        ui.apply_theme(root)
        frames = [synthetic(1)] * 6 + [synthetic(2)] * 6
        grabbed = []

        def grabber(box):
            grabbed.append(box)
            return frames[min(len(grabbed) - 1, len(frames) - 1)]

        calls = []

        def runner(img, game="auto"):
            calls.append(game)
            pika = synthetic(1)
            return live.lookup(pika_reading(), img, get=FakeGet(),
                               load_image=lambda url: pika, price_for=fake_price)

        page = LiveTab(tk.Frame(root), actions={"lookup": lambda t: None,
                                               "market": lambda t: None})
        page.game_var.set("Pokémon")
        got = []
        ov = LiveOverlay(root, game=page.game, on_result=lambda r: (got.append(r), page.add(r)),
                         on_close=page._closed, geometry="320x440+40+40",
                         runner=runner, grabber=grabber)
        import cardcropper.live_overlay as lo
        lo.MIN_GAP = 0.0
        ov.detector.HOLD = 0.0
        deadline = 400
        while len(got) < 2 and deadline:
            root.update()
            root.after(20)
            deadline -= 1
        check(len(got) == 2, f"two different cards held still → two lookups, got {len(got)}")
        check(calls == ["pokemon", "pokemon"], calls)
        check(len(page.tv.get_children()) == 2, "both listed on the page")
        l, t, r, b = ov.region()
        check(r - l > 200 and b - t > 300, f"capture region {ov.region()}")
        check(ov.panel.win.winfo_ismapped() and "Pikachu" in ov.panel.name.cget("text"),
              ov.panel.name.cget("text"))
        page._selected()
        check(str(page.ebay_btn.cget("state")) == "normal", "eBay button on")
        ov.toggle_pause()
        n = len(grabbed)
        for _ in range(30):
            root.update()
            root.after(20)
        check(len(grabbed) == n, "paused: the screen is not captured")
        ov.close()
        check(ov.closed, "closed")
        check("live_geometry" in folders.load_settings(), "frame position remembered")
    finally:
        folders._settings_path = orig
        live.settings_dir = orig_dir
        root.destroy()


def main():
    work = tempfile.mkdtemp(prefix="cc-live-")
    catalog.set_cache_dir(os.path.join(work, "cache"))
    try:
        detector_checks()
        reading_checks()
        lookup_checks()
        run_checks(work)
        catalog.set_cache_dir(os.path.join(work, "cache-printings"))
        printings_checks()
        pick_run_checks()
        key_checks(work)
        window_checks(work)
    finally:
        catalog.set_cache_dir(None)
        shutil.rmtree(work, ignore_errors=True)
    print("live smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
