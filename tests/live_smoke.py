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
        key_checks(work)
        window_checks(work)
    finally:
        catalog.set_cache_dir(None)
        shutil.rmtree(work, ignore_errors=True)
    print("live smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
