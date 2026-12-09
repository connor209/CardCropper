"""
Live lookup (cardcropper/live.py, live_overlay.py, live_tab.py), offline.

Claude, the catalogue, the card pictures and the screen are all stood in
for, so this needs no network and no API key. Where there is a display the
overlay itself is built, fed a fake screen and closed.

    python3 -m tests.live_smoke
"""

import json
import os
import time
import shutil
import sys
import tempfile
import urllib.parse
from types import SimpleNamespace

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cardcropper import catalog, live  # noqa: E402
from tests.catalog_smoke import FakeGet, synthetic  # noqa: E402


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def scene_checks():
    from PIL import ImageEnhance
    wall, card = synthetic(3), synthetic(4)
    held = wall.copy()
    held.paste(card.resize((wall.width // 2, wall.height // 2)), (wall.width // 4, wall.height // 4))
    seen = [live.scene_sig(wall)]
    check(live.same_scene(live.scene_sig(ImageEnhance.Brightness(wall).enhance(1.15)), seen),
          "the same view, a little brighter, is the same view")
    check(not live.same_scene(live.scene_sig(held), seen), "a card held up in front is not")
    check(not live.same_scene(live.scene_sig(card), seen), "nor is another picture")
    check(not live.same_scene(live.scene_sig(wall), []), "nothing seen yet")


def json_checks():
    two = ('{"card_visible": true, "name": "Salvatore", "number": "212/162"}\n\n'
           '{"pick": 2, "pick_confidence": "high"}')
    d = live.json_answer(two)
    check(d["name"] == "Salvatore" and d["pick"] == 2, ("both objects merged", d))
    r = live.parse_reading('{"name": "Pikachu", "number": "25"} Note: {the frame} is blurry')
    check(r["name"] == "Pikachu" and r["number"] == "25", ("a remark with braces after it", r))
    r = live.parse_reading('Here you go:\n```json\n{"name": "Mew", "box": [0.1, 0.1, 0.5, 0.9]}\n```')
    check(r["name"] == "Mew" and r["box"], r)
    try:
        live.json_answer("no json here")
        check(False, "no JSON should raise")
    except ValueError:
        pass


def detector_checks():
    from PIL import ImageFilter
    sharp = synthetic(7)
    soft = sharp.filter(ImageFilter.GaussianBlur(2.5))
    check(live.sharpness(sharp) > 2 * live.sharpness(soft),
          ("the sharper frame scores higher", live.sharpness(sharp), live.sharpness(soft)))
    frame, quad = framed(sharp)
    check(live.sharpness(frame, quad) > live.sharpness(frame.filter(ImageFilter.GaussianBlur(2)), quad),
          "inside the outline too")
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
    check(live.catalogue_game({"game": "pokemon", "language": "ko"}) == "pokemon-jp", "ko")
    check(live.catalogue_game({"game": "pokemon", "language": "de"}) == "pokemon", "de")
    check([live.language_code(x) for x in ("de", "German", "JP", "zh-TW", "klingon", None)]
          == ["de", "de", "ja", "zh", "other", "en"], "language codes")
    r = live.parse_reading('{"name": "Glurak-ex", "name_en": "Charizard ex", "language": '
                           '"de", "attacks": ["Brandsturm"], "attacks_en": ["Burning Dark"], '
                           '"number": "6/165", "set_code": "MEW"}')
    eng = live.english_reading(r)
    check(eng["name"] == "Charizard ex" and eng["attacks"] == ["Burning Dark"]
          and eng["number"] == "6/165", eng)
    check(live.english_reading(dict(r, language="ja"))["number"] == "", "Asian numbering dropped")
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


def modifier_checks():
    t = live.toggle_modifier
    check(t([], "Reverse Holo") == ["Reverse Holo"], "on")
    check(t(["Reverse Holo"], "Reverse Holo") == [], "off again")
    check(t(["Reverse Holo", "Stamped"], "Holo") == ["Stamped", "Holo"],
          ("holo and reverse holo do not go together", t(["Reverse Holo", "Stamped"], "Holo")))
    pika = synthetic(1)
    res = live.lookup(pika_reading(), pika, get=FakeGet(), load_image=lambda url: pika,
                      price_for=fake_price)
    plain_title, plain_head = res.title, res.headline
    asked = []

    def price(card, get=None, printing=()):
        asked.append(set(printing))
        return {"prices": [("Trend", 30.0 if "reverse" in printing else 14.44)],
                "variant": [], "sure": True, "approx": False, "created": "2026-12-02"}

    res.uk = {"n": 3, "price": 9.0}
    live.apply_modifiers(res, ["Reverse Holo", "Stamped"], get=FakeGet(), price_for=price)
    check("Reverse Holo" in res.title and "Stamped" in res.title, res.title)
    check(asked[-1] == {"reverse", "stamped"}, ("priced as that printing", asked))
    check(res.headline != plain_head and "30" in res.headline, res.headline)
    check("Stamped" in urllib.parse.unquote_plus(res.ebay_url), res.ebay_url)
    check(res.uk == {}, "the old title's UK price is dropped")
    check(any("Stamped: the reference prices are for the plain card" in str(f)
              for f in res.findings), [str(f) for f in res.findings])
    check(not any(str(f).startswith("Comes as") for f in res.findings),
          "a chosen printing answers 'which printing is it?'")
    n = len(res.findings)
    live.apply_modifiers(res, [], get=FakeGet(), price_for=price)
    check(any(str(f).startswith("Comes as") for f in res.findings), "and the question is back")
    check(res.title == plain_title and res.modifiers == [], ("back as it was", res.title))
    check(len(res.findings) == n, ("its note goes, the question returns", len(res.findings), n))
    check("modifiers" in live.snapshot_data(res), "kept for review")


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
RAICHU = dict(printing(6, "90", ["Thunder"]), id="raichu-1", name="Raichu",
              images={"small": "raichu.png"})
ART["raichu.png"] = synthetic(300)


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
        if q.get("q", [""])[0].startswith("(id:"):         # the picture search's cards
            want = q["q"][0]
            return {"data": [p for p in PRINTINGS + [RAICHU] if f'id:"{p["id"]}"' in want]}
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


def foreign_checks():
    pika = synthetic(1)
    # A German print: searched by its English name, priced as the English card, said so.
    de = pika_reading(name="Pikachu", language="de", name_en="Pikachu")
    res = live.lookup(dict(de, name="Pika-Deutsch"), pika, get=FakeGet(),
                      load_image=lambda url: pika, price_for=fake_price, index=None)
    check(res.card is not None and res.card.id == "base1-58", (res.status, res.findings))
    check(res.title.endswith("German") and "German" in res.ebay_url, res.title)
    check(res.label.endswith("· German"), res.label)
    check(any("German print" in f for f in res.findings), res.findings)
    # Japanese, with the Japanese catalogue not answering: the English card, to be checked.
    ja = pika_reading(name="ピカチュウ", name_en="Pikachu", language="ja", number="025/165",
                      set_code="SV2a")
    res = live.lookup(ja, pika, get=FakeGet(), load_image=lambda url: pika,
                      price_for=fake_price, index=None)
    check(res.card is not None and res.status == "check", (res.card, res.status, res.findings))
    check(any("Japanese print: matched to the English card" in f for f in res.findings),
          res.findings)
    check(res.title.endswith("Japanese"), res.title)


def index_checks(work):
    from cardcropper import card_index as ci
    import numpy as np
    # The vectorised score is catalog.similarity, card for card.
    pics = [synthetic(i) for i in range(400, 406)] + list(ART.values())
    fps = [catalog.fingerprint(im) for im in pics]
    packed = [ci.pack(f) for f in fps]
    bits = np.stack([b for b, _ in packed])
    hists = np.stack([h for _, h in packed])
    many = ci.scores(fps[0], bits, hists)
    one = [catalog.similarity(fps[0], f) for f in fps]
    check(np.allclose(many, one, atol=2e-3), (many, one))

    ids = [f"other-{i}" for i in range(6)] + [p["id"] for p in PRINTINGS] + ["raichu-1"]
    names = ["Other"] * 6 + ["Pikachu"] * 5 + ["Raichu"]
    idx = ci.Index(ids, names, bits, hists, meta={"built": "today"})
    hit = idx.search(catalog.fingerprint(ART["img3.png"]), k=3)
    check(hit[0][0] == "set3-25" and hit[0][2] > 0.95, hit)
    check(idx.search(fps[2], k=2, name="other")[0][0] == "other-2", "by name only")
    path = os.path.join(work, "index", "i.npz")
    idx.save(path)
    back = ci.Index.load(path)
    check(back.ids == idx.ids and back.meta["built"] == "today" and len(back) == 12, back.meta)
    check(np.allclose(back.fingerprint("set2-25"), fps[7], atol=2e-3), "fingerprint kept")

    # A file from another version of the index is refused, not misread.
    np.savez(os.path.join(work, "index", "old.npz"), ids=np.array(["x"]), meta_version="0")
    try:
        ci.Index.load(os.path.join(work, "index", "old.npz"))
        check(False, "an old index is refused")
    except ValueError:
        pass

    # Downloading: a good file is kept, a broken one is not.
    class Resp:
        def __init__(self, data):
            self.data = data

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return self.data
    with open(path, "rb") as fh:
        good = fh.read()
    dest = os.path.join(work, "index", "dl.npz")
    ci.download("https://example.invalid/i.npz", dest, opener=lambda req, timeout: Resp(good))
    check(len(ci.Index.load(dest)) == 12, "downloaded")
    try:
        ci.download("https://example.invalid/i.npz", dest + "2", opener=lambda req, timeout: Resp(b"not an index"))
        check(False, "a broken download raises")
    except Exception:                                       # noqa: BLE001
        check(not os.path.exists(dest + "2"), "and is not kept")

    # shortlist with the index: only the pictures shown are downloaded.
    cards, extras, _ = live.candidates(pika_reading(number="", set=""), "pokemon",
                                       get=PrintingsGet())
    fetched = []

    def load(url):
        fetched.append(url)
        return ART[url]
    short = live.shortlist(pika_reading(number="", set=""), cards, extras, ART["img4.png"],
                           load, k=2, index=idx)
    check(short[0][0].id == "set4-25" and len(short) == 2, [c.id for c, *_ in short])
    check(len(fetched) == 2, f"two pictures fetched, not five: {fetched}")

    # A card the index lacks is fetched, compared and learned.
    small = ci.Index([i for i in ids if i != "set5-25"], [n for i, n in zip(ids, names)
                     if i != "set5-25"], bits[[n for n, i in enumerate(ids) if i != "set5-25"]],
                     hists[[n for n, i in enumerate(ids) if i != "set5-25"]])
    ci.reset()
    ci._loaded = small
    fetched.clear()
    short = live.shortlist(pika_reading(number="", set=""), cards, extras, ART["img5.png"],
                           load, k=1, index=small)
    check(short[0][0].id == "set5-25" and "set5-25" in small, [c.id for c, *_ in short])
    ci.flush()
    check(os.path.exists(ci.extras_path()), "learned fingerprints kept on disk")
    os.remove(ci.extras_path())             # the rest of the tests start without them
    ci.reset()

    # HP and attacks single out one printing and its picture agrees: just that one.
    read = dict(pika_reading(number="", set=""), hp="80", attacks=["Electro Ball"])
    fetched.clear()
    short = live.shortlist(read, cards, extras, ART["img4.png"], load, index=idx)
    check([c.id for c, *_ in short] == ["set4-25"] and len(fetched) == 1, short)

    # The name finds nothing (misread): the picture finds the card.
    misread = pika_reading(name="Pikachoo", number="", set="")
    res = live.lookup(misread, ART["img2.png"], get=PrintingsGet(), load_image=ART.__getitem__,
                      price_for=fake_price, index=idx)
    check(res.card is not None and res.card.id == "set2-25" and res.method == "picture search",
          (res.card, res.method, res.findings))
    check(any("Found by its picture" in f for f in res.findings) and res.status == "check",
          res.findings)
    # Nothing read at all, still found.
    res = live.lookup(pika_reading(name="", number="", set=""), ART["img2.png"],
                      get=PrintingsGet(), load_image=ART.__getitem__, price_for=fake_price,
                      index=idx)
    check(res.card is not None and res.card.id == "set2-25", (res.card, res.findings))

    # The name is read but the picture is plainly another card's: say so.
    res = live.lookup(pika_reading(number="", set=""), ART["raichu.png"], get=PrintingsGet(),
                      load_image=ART.__getitem__, price_for=fake_price, index=idx)
    check(res.status == "check" and any("looks most like Raichu" in f for f in res.findings),
          res.findings)
    # Without an index, nothing changes.
    res = live.lookup(misread, ART["img2.png"], get=PrintingsGet(), load_image=ART.__getitem__,
                      price_for=fake_price, index=None)
    check(res.status == "not found", res.status)


class SeqClient:
    """Answers each request with the next canned text."""

    def __init__(self, *texts):
        self.texts, self.sent = list(texts), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.sent.append(kw)
        return SimpleNamespace(stop_reason="end_turn", model=kw["model"],
                               content=[SimpleNamespace(type="text", text=self.texts.pop(0))])


def quick_index():
    """A picture index of the five Pikachu printings, Raichu and six others."""
    from cardcropper import card_index as ci
    import numpy as np
    pics = [synthetic(i) for i in range(400, 406)] + [ART[f"img{i}.png"] for i in range(1, 6)] \
        + [ART["raichu.png"]]
    packed = [ci.pack(catalog.fingerprint(im)) for im in pics]
    ids = [f"other-{i}" for i in range(6)] + [p["id"] for p in PRINTINGS] + ["raichu-1"]
    return ci.Index(ids, ["Other"] * 6 + ["Pikachu"] * 5 + ["Raichu"],
                    np.stack([b for b, _ in packed]), np.stack([h for _, h in packed]))


def framed(art, seed=0):
    """A catalogue picture shown on a mat, as a stream frame, with its outline."""
    from cardcropper import live_detect as ld
    frame, pts = card_on_mat(art, size=(640, 480), centre=(320, 240), height=330,
                             angle=6 + seed)
    return frame, ld.Quad(points=ld.order_corners(np.asarray(pts, np.float32)), score=1,
                          aspect=0.716)


def quick_checks():
    """By picture first: one request reads the card and picks it from the picture's matches."""
    from cardcropper import live_detect
    if not live_detect.available():
        print("live smoke: no OpenCV, picture-first path not checked")
        return
    idx = quick_index()
    load = ART.__getitem__
    frame, quad = framed(ART["img3.png"])
    q = live.picture_candidates(frame, quad, index=idx, get=PrintingsGet(), load_image=load)
    check(q is not None and q["cards"][0].id == "set3-25", q and [c.id for c in q["cards"]])
    check(q["short"][0][1] is ART["img3.png"], "candidates come with their pictures")
    pick = [c.id for c in q["cards"]].index("set3-25") + 1
    read = ('{"card_visible": true, "game": "pokemon", "language": "en", "name": "Pikachu", '
            '"number": "", "confidence": "high", "pick": %d, "pick_confidence": "high"}')
    c = SeqClient(read % pick)
    early = []
    res = live.run(frame, client_=c, quad=quad, index=idx, get=PrintingsGet(),
                   load_image=load, price_for=fake_price, early=early.append)
    check(res.card is not None and res.card.id == "set3-25", (res.status, res.error, res.card))
    check(len(c.sent) == 1, f"one request, not two: {len(c.sent)}")
    sent = c.sent[0]["messages"][0]["content"]
    check([b["type"] for b in sent] == ["image", "image", "text"] and "pick" in sent[2]["text"],
          "the frame, the sheet, and both questions")
    check(early and early[0]["cards"][0].id == "set3-25", "the best match shown at once")
    check(res.status == "ok" and res.method == ("picked by eye" if len(q["short"]) > 1
                                                else "reading"), (res.method, res.status))
    check({"picture search", "read + pick", "price"} <= set(res.timings), res.timings)
    check("timings" in live.snapshot_data(res), "timings kept for review")

    # Not among the picture's matches: read already done, so only the pick is asked again.
    c = SeqClient(read % 0, '{"pick": 1, "confidence": "high", "why": "same"}')
    res = live.run(frame, client_=c, quad=quad, index=idx, get=PrintingsGet(),
                   load_image=load, price_for=fake_price)
    check(len(c.sent) == 2 and res.card is not None, (len(c.sent), res.error))
    # The read name disagrees with the picture's pick: the name wins, searched as before.
    c = SeqClient((read % pick).replace("Pikachu", "Raichu"),
                  '{"pick": 1, "confidence": "high", "why": "same"}')
    res = live.run(frame, client_=c, quad=quad, index=idx, get=PrintingsGet(),
                   load_image=load, price_for=fake_price)
    check(res.method != "picked by eye" and res.status != "ok",
          ("Raichu read: searched by name, the Pikachu not simply taken", res.method, res.status))

    # Trusted: a clear match is taken without any request.
    c = SeqClient()
    q = live.picture_candidates(frame, quad, index=idx, get=PrintingsGet(), load_image=load)
    res = live.run(frame, client_=c, quad=quad, index=idx, get=PrintingsGet(),
                   load_image=load, price_for=fake_price, trust_picture=True)
    if q["decisive"]:
        check(not c.sent and res.method == "picture only" and res.card.id == "set3-25",
              (len(c.sent), res.method, res.error))
        check(res.status == "ok" and "not checked" in str(res.findings[0]), res.findings[:1])
    else:
        check(len(c.sent) >= 1, "not clear enough: read as usual")
    # No outline to cut the card out by: read as before.
    check(live.picture_candidates(frame, None, detect=False, index=idx) is None, "detect off")


def model_checks(work):
    """The picture model: every card's numbers, searched with the frame's — outline or not."""
    from cardcropper import card_index as ci
    import numpy as np
    ids = [f"other-{i}" for i in range(6)] + [p["id"] for p in PRINTINGS] + ["raichu-1"]
    names = ["Other"] * 6 + ["Pikachu"] * 5 + ["Raichu"]
    load = ART.__getitem__
    # The logic, with a stand-in model: a vector per card, the frame "is" set3-25.
    vecs = np.eye(len(ids), dtype=np.float32)
    target = ids.index("set3-25")
    fake = lambda img: vecs[target]                         # noqa: E731
    nums = ci.Numbers(ids, names, vecs, {"model": "test"})
    frame, quad = framed(ART["img3.png"])
    q = live.picture_candidates(frame, None, detect=False, numbers=nums, model=fake,
                                get=PrintingsGet(), load_image=load)
    check(q is not None and q["cards"][0].id == "set3-25" and q["found_by"] == "loose crop"
          and q["by"] == "model" and q["fp"] is None and q["decisive"],
          ("no outline needed with the model", q and (q["found_by"], q["by"], q["decisive"])))
    near = np.zeros(len(ids), np.float32); near[target] = 0.8; near[target + 1] = 0.75
    q = live.picture_candidates(frame, quad, numbers=nums, model=lambda img: near,
                                get=PrintingsGet(), load_image=load)
    check(q is not None and q["found_by"] == "outline" and q["fp"] is not None
          and not q["decisive"], ("two close: not trusted", q and q["decisive"]))
    twin = np.zeros(len(ids), np.float32); twin[target] = 0.95; twin[target + 1] = 0.94
    q = live.picture_candidates(frame, quad, numbers=nums, model=lambda img: twin,
                                get=PrintingsGet(), load_image=load)
    check(q["twins"] == 1 and not q["decisive"], ("a same-picture reprint: not trusted", q["twins"]))
    check(live.picture_candidates(frame, quad, numbers=nums, get=PrintingsGet(), load_image=load,
                                  model=lambda img: np.full(len(ids), 0.1, np.float32)) is None,
          "nothing like any card: nothing offered")
    c = SeqClient()
    res = live.run(frame, client_=c, detect=False, numbers=nums, model=fake, get=PrintingsGet(),
                   load_image=load, price_for=fake_price, trust_picture=True)
    check(not c.sent and res.card is not None and res.card.id == "set3-25"
          and res.method == "picture only", (len(c.sent), res.method, res.error))

    # Thresholds as calibrated on a real stream: 0.5 and 0.1 clear of the next is trusted.
    real = np.zeros(len(ids), np.float32); real[target] = 0.5; real[target + 1] = 0.4
    q = live.picture_candidates(frame, None, detect=False, numbers=nums, model=lambda img: real,
                                get=PrintingsGet(), load_image=load)
    check(q is not None and q["decisive"], ("a real-stream clear match is trusted", q and q["decisive"]))
    # Only the close candidates are sent to be picked from: four for a clear match.
    check(live.sheet_picks(q) == [0, 1, 2, 3][:len(q["short"])] or
          len(live.sheet_picks(q)) == min(4, len(q["short"])), live.sheet_picks(q))
    fake_short = [(None, None, 0, s) for s in (0.4, 0.62, 0.55, 0.3, 0.2, 0.58, 0.1)]
    picks = live.sheet_picks({"by": "model", "short": fake_short})
    check(picks == [1, 5, 2, 0], ("closest first, within 0.12 or four", picks))
    fake_short = [(None, None, 0, s) for s in (0.6, 0.59, 0.58, 0.57, 0.56, 0.2)]
    check(live.sheet_picks({"by": "model", "short": fake_short}) == [0, 1, 2, 3, 4],
          "an unclear match sends every close one")
    check(len(live.sheet_picks({"by": "fingerprint", "short": fake_short})) == 6,
          "fingerprints: every candidate")
    # Claude's pick looking nothing like the picture: likely missing from the catalogue.
    other = next(c for c in q["cards"] if c.id not in ("set3-25", ids[target + 1]))
    pick = live.Result("12:00:00", "ok", card=other)
    live.unlike_pick(pick, q)
    check(pick.status == "check" and "catalogue" in pick.findings[0],
          ("unlike pick marked to check", pick.status))
    same = live.Result("12:00:00", "ok", card=q["cards"][0])
    live.unlike_pick(same, q)
    check(same.status == "ok" and not same.findings, ("like pick left alone", same.status))
    live.unlike_pick(live.Result("12:00:00", "ok", card=other), {"likeness": None})

    # Claude cannot be asked (credit used up): the picture's match is still shown, to check.
    class Broke:
        class beta:
            class messages:
                @staticmethod
                def create(**kw):
                    raise RuntimeError("Error code: 400 - Your credit balance is too low to "
                                       "access the Anthropic API.")
    res = live.run(frame, client_=Broke(), detect=False, numbers=nums, model=fake,
                   get=PrintingsGet(), load_image=load, price_for=fake_price)
    check(res.card is not None and res.card.id == "set3-25" and res.status == "check"
          and res.method == "picture only (not read)"
          and "credit balance has run out" in str(res.findings[0]),
          (res.status, res.method, res.error, res.findings[:1]))
    # Back on the stream: a card read earlier is answered from that read, no request.
    earlier = live.run(frame, client_=SeqClient(), detect=False, numbers=nums, model=fake,
                       get=PrintingsGet(), load_image=load, price_for=fake_price,
                       trust_picture=True)
    earlier.modifiers = ["Reverse Holo"]
    res = live.run(frame, client_=Broke(), detect=False, numbers=nums, model=fake,
                   get=PrintingsGet(), load_image=load, price_for=fake_price,
                   recent=lambda cid: earlier if cid == "set3-25" else None)
    check(res.method == "seen earlier" and res.card.id == "set3-25" and not res.error
          and res.modifiers == ["Reverse Holo"] and res.modifiers is not earlier.modifiers
          and live.SEEN_NOTE in str(res.findings[0]) and res is not earlier,
          (res.method, res.error, res.findings[:1]))
    again = live.run(frame, client_=Broke(), detect=False, numbers=nums, model=fake,
                     get=PrintingsGet(), load_image=load, price_for=fake_price,
                     recent=lambda cid: res)
    check(sum(live.SEEN_NOTE in str(f) for f in again.findings) == 1, "one 'shown earlier' note")
    res = live.run(frame, client_=Broke(), numbers=nums, model=lambda img: twin, quad=quad,
                   get=PrintingsGet(), load_image=load, price_for=fake_price,
                   recent=lambda cid: earlier)
    check(res.method != "seen earlier", "a same-picture reprint is read, not reused")
    slab = live.replace(earlier, reading=dict(earlier.reading, graded={"company": "PSA",
                                                                       "grade": "10"}))
    res = live.run(frame, client_=Broke(), detect=False, numbers=nums, model=fake,
                   get=PrintingsGet(), load_image=load, price_for=fake_price,
                   recent=lambda cid: slab)
    check(res.method != "seen earlier", "a slab last time: this copy is read")

    # Pictures only: Claude is never asked, whatever the credit.
    res = live.run(frame, client_=Broke(), detect=False, numbers=nums, model=fake,
                   get=PrintingsGet(), load_image=load, price_for=fake_price, pictures_only=True)
    check(res.card is not None and res.card.id == "set3-25" and res.status == "ok"
          and res.method == "pictures only" and "nothing read" in str(res.findings[0]),
          (res.status, res.method, res.error, res.findings[:1]))
    res = live.run(frame, client_=Broke(), numbers=nums, model=lambda img: twin, quad=quad,
                   get=PrintingsGet(), load_image=load, price_for=fake_price, pictures_only=True)
    check(res.status == "check" and "Same picture" in str(res.findings[1]),
          ("a reprint twin: to check", res.status, res.findings[:2]))
    res = live.run(frame, client_=Broke(), numbers=nums, quad=quad, get=PrintingsGet(),
                   model=lambda img: np.full(len(ids), 0.1, np.float32), load_image=load,
                   price_for=fake_price, pictures_only=True)
    check(res.status == "not found" and res.card is None and not res.error, (res.status, res.error))
    res = live.run(frame, game="mtg", client_=Broke(), pictures_only=True)
    check(res.status == "unsupported", res.status)
    plain = live.run(frame, client_=Broke(), detect=False, numbers=None, model=None,
                     index=None, get=PrintingsGet(), load_image=load, price_for=fake_price)
    check(plain.status == "error" and "Plans & Billing" in plain.error, plain.error)

    # The real model, when this OpenCV can run it.
    m = ci.embedder()
    if m is None:
        print("live smoke: picture model not loadable here, real-model checks skipped")
        return
    e = m(ART["img3.png"])
    check(e.shape == (256,) and abs(float(np.linalg.norm(e)) - 1) < 1e-3, e.shape)
    pics = [synthetic(i) for i in range(400, 406)] + [ART[f"img{i}.png"] for i in range(1, 6)] \
        + [ART["raichu.png"]]
    real = ci.Numbers(ids, names, np.stack([m(p) for p in pics]), {"model": m.id})
    check(real.search(m(frame.crop(quad.points.min(0).astype(int).tolist()
                                   + quad.points.max(0).astype(int).tolist())), k=3)[0][0]
          == "set3-25", "the real model finds the card in a loose box")
    # Numbers made by another model are never used; ours are.
    os.makedirs(ci.folder(), exist_ok=True)
    ci.Numbers(ids, names, real.emb, {"model": "someone-else"}).save(ci.numbers_path())
    ci.reset()
    check(ci.card_numbers(fetch=False) is None, "numbers from another model refused")
    real.save(ci.numbers_path())
    ci.reset()
    got = ci.card_numbers(fetch=False)
    check(got is not None and len(got) == len(ids), "our own numbers loaded")
    check("Picture model" in ci.describe_model(), ci.describe_model())

    # Marked right in Review: kept as the model sees it, loose crop or not.
    loose = frame.crop((150, 40, 490, 440))
    check(ci.remember("set2-25", "Pikachu", loose, "r1", fingerprint=False), "kept for the model")
    check("set2-25~seen-r1" in got and got.search(m(loose), k=3)[0][0] == "set2-25"
          and len({h[0] for h in got.search(m(loose), k=5)}) == 5,
          ("a sighting counts for its card, once", got.search(m(loose), k=5)))
    for n in range(ci.MAX_SIGHTINGS + 2):
        ci.remember("set2-25", "Pikachu", loose, f"r{n + 2}", fingerprint=False)
    check(len(got.sightings("set2-25")) == ci.MAX_SIGHTINGS, got.sightings("set2-25"))
    check(not ci.remember("nope-1", "Nope", loose, "x", fingerprint=False), "only known cards")
    check(os.path.exists(ci.numbers_extras_path()), "kept on this machine")
    ci.reset()
    again = ci.card_numbers(fetch=False)
    check(again is not None and len(again.sightings("set2-25")) == ci.MAX_SIGHTINGS,
          "sightings come back with the numbers")
    check(ci.forget("set2-25", f"r{ci.MAX_SIGHTINGS + 3}")
          and f"set2-25~seen-r{ci.MAX_SIGHTINGS + 3}" not in again, "forgotten")
    os.remove(ci.numbers_path())
    os.remove(ci.numbers_extras_path())
    ci.reset()


def sighting_checks(work):
    """Reads marked right teach the index how the card looks on the stream."""
    from cardcropper import card_index as ci
    idx = quick_index()
    ci.reset()
    ci._loaded = idx
    try:
        frame, quad = framed(ART["img2.png"], seed=3)
        from cardcropper import live_detect
        seen = live_detect.rectify(frame, quad) if live_detect.available() else ART["img2.png"]
        fp = catalog.fingerprint(seen)
        before = idx.similarity(fp, ["set2-25"])["set2-25"]
        check(ci.remember("set2-25", "Pikachu", seen, "d1-t1"), "remembered")
        check(idx.similarity(fp, ["set2-25"])["set2-25"] >= before, "best of its pictures")
        hits = idx.search(fp, k=3)
        check(hits[0][0] == "set2-25" and len({h[0] for h in hits}) == len(hits),
              ("a sighting counts for its card, once", hits))
        check(ci.remember("set2-25", "Pikachu", seen, "d1-t1") and
              len(idx.sightings("set2-25")) == 1, "the same read is kept once")
        for n in range(ci.MAX_SIGHTINGS + 3):
            ci.remember("set2-25", "Pikachu", seen, f"d2-{n}")
        check(len(idx.sightings("set2-25")) == ci.MAX_SIGHTINGS, idx.sightings("set2-25"))
        check(not ci.remember("nope-1", "Nope", seen, "x"), "only cards the index has")
        check(ci.forget("set2-25", "d2-10") and "set2-25~seen-d2-10" not in idx, "forgotten")
        check(os.path.exists(ci.extras_path()), "kept on this machine")

        # Through Review: marking a snapshot right learns it, unmarking forgets.
        folder = os.path.join(work, "snaps-learn", "2026-12-08", "101010-000")
        os.makedirs(folder)
        seen.save(os.path.join(folder, "card.jpg"))
        with open(os.path.join(folder, "result.json"), "w", encoding="utf-8") as fh:
            json.dump({"card_id": "set4-25", "name": "Pikachu", "found_by": "outline",
                       "verdict": ""}, fh)
        live.set_verdict(folder, "right")
        check("set4-25~seen-2026-12-08-101010-000" in idx, idx.sightings("set4-25"))
        live.set_verdict(folder, "wrong")
        check(not idx.sightings("set4-25"), "marked wrong: forgotten")
    finally:
        try:
            os.remove(ci.extras_path())
        except OSError:
            pass
        ci.reset()


def card_data_checks(work):
    """Printings found from the details on this machine while pokemontcg.io is failing."""
    import gzip
    import time as _t
    from cardcropper import card_index as ci
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(
        __file__))), "tools"))
    import build_card_index as builder
    # The builder's file, as the app reads it.
    raw = [dict(p, _set=p["set"]["id"]) for p in PRINTINGS + [RAICHU]]
    for r in raw:
        r.pop("set")
    sets = [p["set"] for p in PRINTINGS + [RAICHU]]
    path = os.path.join(work, "card-data.json.gz")
    check(builder.save_data(raw, sets, path) == 6, "six cards saved")
    data = ci.CardData.load(path)
    check(len(data.named("pikachu")) == 5 and data.named("Rai")[0]["id"] == "raichu-1",
          "by name, and by the start of one")
    rec = data.ids(["set3-25"])[0]
    check(rec["set"]["name"] and rec["hp"] == "60" and rec["attacks"][0]["name"], rec)
    with gzip.open(path + "x", "wt") as fh:
        fh.write("{}")
    try:
        ci.CardData.load(path + "x")
        check(False, "a broken file is refused")
    except ValueError:
        pass

    def down(url, headers):
        raise OSError("502 Bad Gateway")
    ci.reset()
    ci._data = data
    catalog.set_cache_dir(os.path.join(work, "cache-down"))
    try:
        t0 = _t.monotonic()
        cards, extras = live.pokemon_printings("Pikachu", get=down)
        check(len(cards) == 5 and cards[0].id == "set3-25" and extras["set2-25"]["hp"] == "70",
              [c.id for c in cards])
        check(_t.monotonic() - t0 < 1.0, "the API's failure is not waited for")
        got, _ = live.pokemon_by_ids(["set4-25", "raichu-1"], get=down)
        check([c.id for c in got] == ["set4-25", "raichu-1"], [c.id for c in got])
        found, _, err = live.candidates(pika_reading(number="", set=""), "pokemon", get=down)
        check(len(found) == 5 and not err, (len(found), err))

        # The API up: its fuller answer (prices) is used where it comes in time.
        priced = [dict(p, tcgplayer={"prices": {"holofoil": {"market": 99.0}}})
                  for p in PRINTINGS]
        cards, _ = live.pokemon_printings(
            "Pikachu", get=lambda url, h: {"data": priced})
        check(all(c.printings == ["Holo"] for c in cards), [c.printings for c in cards])
        # A name the details lack (a newer card): the API, as before.
        check(live.pokemon_printings("Mew", get=lambda u, h: {"data": [RAICHU]})[0][0].id
              == "raichu-1", "asked the API for what is not on hand")
    finally:
        ci.reset()
        catalog.set_cache_dir(os.path.join(work, "cache-printings"))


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
    # A full art the catalogue lacks: the reader says none of them, the pictures agree —
    # "not in the catalogue", not the nearest common at a common's price.
    c = SeqClient('{"card_visible": true, "game": "pokemon", "name": "Pikachu", "hp": "60",'
                  ' "printing": "full art", "set": "30th Celebration", "confidence": "high"}',
                  '{"pick": 0, "confidence": "high", "why": "none match"}')
    res = live.run(synthetic(999), client_=c, get=PrintingsGet(), load_image=load,
                   price_for=fake_price, index=None)
    check(res.status == "not found" and res.card is None and not res.headline,
          (res.status, res.card, res.headline))
    check(res.title == "Pikachu 30th Celebration Full Art", res.title)
    check("Not in the catalogue" in str(res.findings[0]) and "nearest" in str(res.findings[0]),
          res.findings[:1])
    idx, conf, _ = live.pick_from_sheet(ART["img1.png"], [ART["img1.png"]] * 3, "Pikachu",
                                        SeqClient('{"pick": 9, "confidence": "high"}'))
    check(idx is None, "a pick off the sheet is no pick")


def card_on_mat(card, size=(960, 640), centre=(480, 320), height=420, angle=12, finger=False,
                mat=(46, 92, 70), slab=False):
    """A card pasted tilted onto a plain mat; returns (frame, the card's true corners)."""
    import numpy as np
    from cardcropper import live_detect as ld
    cv2 = ld.cv2
    W, H = size
    if slab:                            # a clear slab: grey case, label on top, card inside
        case = Image.new("RGB", (330, 550), (200, 205, 210))
        case.paste(Image.new("RGB", (300, 70), (230, 40, 40)), (15, 15))
        case.paste(card.resize((280, 391)), (25, 120))
        card = case
    ch = height
    cw = ch * card.width / card.height
    a = np.deg2rad(angle)
    rot = np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]])
    base = np.array([[-cw / 2, -ch / 2], [cw / 2, -ch / 2], [cw / 2, ch / 2], [-cw / 2, ch / 2]])
    pts = (base @ rot.T + centre).astype(np.float32)
    src = np.float32([[0, 0], [card.width, 0], [card.width, card.height], [0, card.height]])
    m = cv2.getPerspectiveTransform(src, pts)
    warped = cv2.warpPerspective(np.asarray(card.convert("RGB")), m, (W, H))
    inside = cv2.warpPerspective(np.full((card.height, card.width), 255, np.uint8), m, (W, H))
    out = np.full((H, W, 3), mat, np.uint8)
    out[inside > 0] = warped[inside > 0]
    im = Image.fromarray(out)
    if finger:
        from PIL import ImageDraw
        x, y = pts[2]
        ImageDraw.Draw(im).ellipse((x - 35, y - 55, x + 35, y + 55), fill=(214, 170, 140))
    return im, pts


def quad_iou(a, b, size):
    import numpy as np
    from cardcropper import live_detect as ld
    ma = np.zeros(size[::-1], np.uint8)
    mb = ma.copy()
    ld.cv2.fillPoly(ma, [a.astype(np.int32)], 1)
    ld.cv2.fillPoly(mb, [b.astype(np.int32)], 1)
    return (ma & mb).sum() / max(1, (ma | mb).sum())


def framed_card(seed):
    """A card-like picture: a yellow border round artwork, as catalogue renders are."""
    art = synthetic(seed, size=(210, 150))
    card = Image.new("RGB", (245, 342), (236, 205, 60))
    card.paste(art, (18, 40))
    card.paste(Image.new("RGB", (209, 110), (245, 240, 225)), (18, 205))
    return card


def detector_card_checks():
    from cardcropper import live_detect as ld
    if not ld.available():
        print("live smoke: OpenCV missing, detector not checked")
        return
    card = framed_card(3)
    for kw in ({}, {"angle": -18, "finger": True}, {"angle": 4, "height": 300,
                                                       "centre": (300, 330)}):
        frame, truth = card_on_mat(card, **kw)
        q = ld.best_card(frame)
        check(q is not None, f"no card found {kw}")
        iou = quad_iou(q.points, truth, frame.size)
        check(iou > 0.85, f"outline off: IoU {iou:.2f} {kw}")
        flat = ld.rectify(frame, q)
        check(flat.size == ld.CARD_SIZE, flat.size)
        fp = catalog.fingerprint(flat)
        check(catalog.similarity(fp, catalog.fingerprint(card)) >
              catalog.similarity(fp, catalog.fingerprint(framed_card(4))),
              "the flattened card looks more like itself than another card")

    # A slab: the card inside it is what gets flattened.
    frame, _ = card_on_mat(card, slab=True, height=520, angle=6)
    q = ld.best_card(frame)
    check(q is not None and q.inner is not None, "slab with its card")
    flat = ld.rectify(frame, q)
    check(catalog.similarity(catalog.fingerprint(flat), catalog.fingerprint(card)) > 0.6,
          "the slab's card, not the slab, is flattened")

    check(ld.best_card(Image.new("RGB", (640, 480), (40, 90, 60))) is None, "empty mat")

    # Found again near where the model said the card is.
    frame, truth = card_on_mat(card)
    x0, y0 = truth.min(axis=0)
    x1, y1 = truth.max(axis=0)
    w, h = frame.size
    near = ld.card_near(frame, (x0 / w, y0 / h, x1 / w, y1 / h))
    check(near is not None and quad_iou(near.points, truth, frame.size) > 0.85, "near box")

    # The tracker: moving, waiting, then read once; a new card read again.
    t = ld.CardTracker()
    f1, _ = card_on_mat(card)
    f1b, _ = card_on_mat(card, centre=(560, 330))
    f2, _ = card_on_mat(framed_card(9))
    states = [t.feed(f, now)[0] for f, now in ((f1, 0.0), (f1, 0.3), (f1, 0.9), (f1, 1.5),
                                               (f1b, 1.8), (f1b, 2.1), (f1b, 2.7),
                                               (f2, 3.0), (f2, 3.3), (f2, 3.9))]
    check(states == ["moving", "waiting", "new", "same", "moving", "waiting", "same",
                     "moving", "waiting", "new"], states)
    empty = Image.new("RGB", (960, 640), (46, 92, 70))
    for i in range(ld.CardTracker.LOST_AFTER):
        state, q = t.feed(empty, 5.0 + i)
    check(state == "none" and q is None, "outline dropped once the card is gone")

    # The lookup flattens the card from the overlay's outline.
    frame, truth = card_on_mat(card)
    img, how = live.card_picture(frame, {"box": None}, ld.best_card(frame))
    check(how == "outline" and img.size == ld.CARD_SIZE, how)
    img, how = live.card_picture(frame, {"box": (0.25, 0.1, 0.75, 0.9)})
    check(how == "near the reading", how)
    img, how = live.card_picture(Image.new("RGB", (400, 300), (40, 90, 60)),
                                 {"box": (0.25, 0.1, 0.75, 0.9)})
    check(how == "loose crop", how)
    img, how = live.card_picture(frame, {"box": (0.25, 0.1, 0.75, 0.9)}, detect=False)
    check(how == "loose crop", "edges off: cut roughly")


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


def snapshot_checks(work):
    root = os.path.join(work, "snaps")
    pika = synthetic(1)
    frame = Image.new("RGB", (900, 600), (30, 60, 40))
    frame.paste(pika.resize((300, 420)), (300, 90))
    res = live.lookup(pika_reading(), frame, get=FakeGet(), load_image=lambda url: pika,
                      price_for=fake_price)
    folder = live.save_snapshot(res, frame, root)
    check(folder and res.snapshot == folder, folder)
    for name in ("frame.jpg", "card.jpg", "match.jpg", "result.json"):
        check(os.path.exists(os.path.join(folder, name)), f"{name} kept")
    check(live.save_snapshot(live.Result("x", "no card"), frame, root) == "", "no card: none")
    days = live.snapshot_days(root)
    check(len(days) == 1, days)
    rows = live.load_snapshots(days[0], root)
    check(len(rows) == 1 and rows[0]["name"] == "Pikachu" and rows[0]["verdict"] == "",
          rows)
    check(rows[0]["dir"] == folder and rows[0]["card_id"] == "base1-58", rows[0]["dir"])
    check(live.review_summary(rows) == "1 read · none checked yet", live.review_summary(rows))
    live.set_verdict(folder, "wrong")
    res.uk = {"n": 3, "price": 12.5, "low": 10.0, "high": 15.0}
    live.write_result(res)                       # the UK price arriving keeps the verdict
    rows = live.load_snapshots(days[0], root)
    check(rows[0]["verdict"] == "wrong" and rows[0]["uk"]["price"] == 12.5, rows[0])
    check(live.review_summary(rows) == "1 of 1 checked · 0 right (0%)", "summary")
    try:
        live.set_verdict(folder, "maybe")
        check(False, "a verdict that is not one is refused")
    except ValueError:
        pass
    # The day exported in one zip, to send on.
    import zipfile
    out = os.path.join(root, "export.zip")
    n, size = live.export_day(days[0], out, root)
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
        csv_text = zf.read(f"{days[0]}/reads.csv").decode()
    check(n == 1 and size > 0 and any(x.endswith("/card.jpg") for x in names)
          and "wrong" in csv_text and "Pikachu" in csv_text, (n, names, csv_text[:200]))
    os.remove(out)
    return root


def sold(title, price, date="2026-11-20", why=None):
    return {"title": title, "price": price, "postage": 0, "date": date,
            "excluded_reason": why}


def uk_checks():
    pika = synthetic(1)
    res = live.lookup(pika_reading(), pika, get=FakeGet(), load_image=lambda url: pika,
                      price_for=fake_price)
    seen = []

    def post(url, body):
        seen.append(body)
        t = body["cards"][0]["title"]
        return {"ok": True, "results": [{"id": "live", "status": "ok", "sold": [
            sold(t, 9.99), sold(t, 12.0), sold(t, 15.0),
            sold(t + " PSA 9", 80.0, why="graded")]}]}

    uk = live.uk_price(res, post=post)
    check(seen[0]["cards"][0]["title"] == "Pikachu 58/102 Base Set", seen)
    check(uk["n"] == 3 and uk["low"] == 9.99 and uk["high"] == 15.0 and uk["price"], uk)
    check(live.uk_line(uk).startswith("eBay UK sold: £") and "3 sales" in live.uk_line(uk),
          live.uk_line(uk))
    check(res.uk is uk, "kept on the result")

    def refused(url, body):
        return {"ok": False, "error": "rate limited"}
    check(live.uk_price(res, post=refused) == {"error": "rate limited"}, res.uk)
    check(live.uk_line(res.uk) == "eBay UK sold: rate limited", live.uk_line(res.uk))

    def empty(url, body):
        return {"ok": True, "results": [{"id": "live", "sold": []}]}
    check(live.uk_line(live.uk_price(res, post=empty)) ==
          "eBay UK sold: no matching sales found", res.uk)
    check(live.uk_line({}) == "" and live.uk_line({"pending": True}).endswith("looking…"), "")

    slab = live.lookup(pika_reading(graded={"company": "PSA", "grade": "10"}), pika,
                       get=FakeGet(), load_image=lambda url: pika, price_for=fake_price)
    check(live.uk_title(slab).endswith("PSA 10"), live.uk_title(slab))
    check(live.uk_price(live.Result("x", "error"), post=post) == {}, "nothing for an error")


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


def panel(state, price="", timer="", lot="#007", title="Card on Screen", winner="",
          button=""):
    return json.dumps({"visible": state != "none", "lot": lot, "title": title,
                       "price": price, "postage": "£2.90" if price else "",
                       "timer": timer, "state": state, "winner": winner, "button": button})


def sale_checks(work):
    check(live.parse_money("£7.00") == (7.0, "£"), live.parse_money("£7.00"))
    check(live.parse_money("1.234,50 €") == (1234.5, "€"), live.parse_money("1.234,50 €"))
    check(live.parse_money("$1,050") == (1050.0, "$"), live.parse_money("$1,050"))
    check(live.parse_money("") == (None, ""), "no price")
    check(live.parse_timer("00:03") == 3 and live.parse_timer("1:05") == 65
          and live.parse_timer("12s") == 12 and live.parse_timer("") is None, "timers")
    r = live.parse_sale("Here: " + panel("bidding", "£7.00", "00:03"))
    check(r["price"] == 7.0 and r["postage"] == 2.9 and r["time_left"] == 3
          and r["state"] == "bidding" and r["lot"] == "#007", r)
    check(live.parse_sale(panel("none"))["state"] == "none", "no panel")
    check(live.parse_sale('{"state": "going going gone"}')["state"] == "none", "odd state")
    # eBay Live, as it really looks at the end of a lot (the button decides):
    # "Auction ended", £2.00 and no winner went unsold; "Sold out" by tal0723 sold.
    ended = live.parse_sale(panel("sold", "£2.00", "00:00", lot="#010", button="Auction ended"))
    check(ended["state"] == "unsold", ("Auction ended, nobody won: unsold", ended))
    won = live.parse_sale(panel("unsold", "£45.00", "00:00", lot="#026", winner="tal0723",
                                button="Sold out"))
    check(won["state"] == "sold" and won["winner"] == "tal0723", won)
    # While bidding: "crharri96 is winning", £15.00, the button offering £16.00.
    live_lot = live.parse_sale(panel("bidding", "£15.00", "00:03", lot="#078",
                                     winner="crharri96", button="Bid £16.00"))
    check(live_lot["state"] == "bidding" and live_lot["price"] == 15.0
          and live_lot["winner"] == "crharri96", live_lot)
    t = live.SaleTracker()
    t.feed(live_lot, now=0)
    missed, _ = t.feed(live.parse_sale(panel("bidding", "£1.00", "00:40", lot="#079",
                                             button="Bid £2.00")), now=10)
    check(len(missed) == 1 and missed[0]["outcome"] == "sold" and missed[0]["price"] == 15.0
          and missed[0]["winner"] == "crharri96",
          ("end missed but someone was winning: sold at the last price", missed))

    # Seen sold: the price is the one on the sold screen, once.
    t = live.SaleTracker()
    p = live.parse_sale
    sales, wait = t.feed(p(panel("bidding", "£3.00", "00:45")), now=0)
    check(not sales and 20 >= wait > 10, ("long timer, read again later", wait))
    sales, wait = t.feed(p(panel("bidding", "£6.00", "00:04")), now=40)
    check(not sales and wait == t.FAST, ("near the end, read often", wait))
    sales, _ = t.feed(p(panel("sold", "£7.00", "00:00", winner="bob")), now=45)
    check(len(sales) == 1 and sales[0]["price"] == 7.0 and sales[0]["how"] == "seen sold"
          and sales[0]["winner"] == "bob" and sales[0]["postage"] == 2.9, sales)
    sales, _ = t.feed(p(panel("sold", "£7.00", "00:00")), now=46)
    check(not sales, "a lot is recorded once")
    sales, _ = t.feed(p(panel("bidding", "£1.00", "00:30", lot="#008", winner="amy")), now=50)
    check(not sales and t.lot["lot"] == "#008", "next lot followed")
    sales, _ = t.feed(p(panel("bidding", "£1.00", "00:25", lot="", title="")), now=55)
    check(not sales and t.lot["lot"] == "#008", "a lot number missed once is the same lot")
    # The sold screen was missed: the next lot shows up, the last price is kept.
    sales, _ = t.feed(p(panel("bidding", "£2.00", "00:20", lot="#009")), now=80)
    check(len(sales) == 1 and sales[0]["lot"] == "#008" and sales[0]["price"] == 1.0
          and sales[0]["how"] == "last price seen" and sales[0]["outcome"] == "sold", sales)
    check(live.sale_line(sales[0]).endswith("— last price seen"), live.sale_line(sales[0]))
    sales, _ = t.feed(p(panel("unsold", "", "", lot="#009")), now=90)
    check(len(sales) == 1 and sales[0]["outcome"] == "unsold" and sales[0]["price"] is None,
          sales)
    # Same generic title, no lot numbers: bidding after a sale is a new lot.
    t = live.SaleTracker()
    t.feed(p(panel("bidding", "£5.00", "00:05", lot="")), now=0)
    s1, _ = t.feed(p(panel("sold", "£5.00", "", lot="")), now=6)
    t.feed(p(panel("bidding", "£1.00", "00:05", lot="")), now=10)
    s2, _ = t.feed(p(panel("waiting", lot="", title="")), now=20)
    check(len(s1) == 1 and len(s2) == 1 and s2[0]["price"] == 1.0, (s1, s2))
    check(live.sale_line(s1[0]) == "Sold for £5.00 + £2.90 postage", live.sale_line(s1[0]))
    check(s2[0]["outcome"] == "ended" and live.sale_line(s2[0]).startswith("Ended at £1.00"),
          ("end missed, nobody seen leading: not called sold", live.sale_line(s2[0])))

    fc = FakeClient(panel("bidding", "£7.00", "00:03"))
    r = live.read_sale(synthetic(1).resize((1400, 500)), client_=fc)
    check(r["price"] == 7.0 and fc.sent["model"] == live.MODEL, r)
    import base64
    import io
    img = fc.sent["messages"][0]["content"][0]["source"]["data"]
    with Image.open(io.BytesIO(base64.b64decode(img))) as im:
        check(max(im.size) <= live.SALE_MAX_SIDE, im.size)

    path = os.path.join(work, "sales.csv")
    live.record_sale(s1[0], None, path)
    with open(path, encoding="utf-8") as fh:
        rows = fh.read().splitlines()
    check(len(rows) == 2 and rows[0].startswith("date,time,lot") and ",5.00,2.90," in rows[1],
          rows)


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

        read_frames = []

        def runner(img, game="auto", quad=None, detect=True, **kw):
            calls.append(game)
            read_frames.append(img)
            pika = synthetic(1)
            return live.lookup(pika_reading(), img, get=FakeGet(),
                               load_image=lambda url: pika, price_for=fake_price)

        page = LiveTab(tk.Frame(root), actions={"lookup": lambda t: None,
                                               "market": lambda t: None})
        page.game_var.set("Pokémon")
        got = []
        uk_asked = []

        def uk_price(res):
            uk_asked.append(live.uk_title(res))
            res.uk = {"n": 2, "price": 11.0, "low": 10.0, "high": 12.0}
            return res.uk

        updated = []
        ov = LiveOverlay(root, game=page.game, on_result=lambda r: (got.append(r), page.add(r)),
                         on_close=page._closed, geometry="320x440+40+40",
                         runner=runner, grabber=grabber, uk=lambda: True, uk_price=uk_price,
                         on_update=lambda r: (updated.append(r), page.uk_arrived(r)))
        import cardcropper.live_overlay as lo
        lo.MIN_GAP = 0.0
        ov.detector.HOLD = 0.0
        deadline = 400
        while len(got) < 2 and deadline:
            root.update()
            root.after(20)
            deadline -= 1
        check(len(got) == 2, f"two different cards held still → two lookups, got {len(got)}")
        check(ov.recent(got[-1].card.id) is got[-1], "a read is kept to answer from next time")
        check(len(read_frames) == 2, "both cards read")
        while not all(r.uk.get("price") for r in got) and deadline:
            root.update()
            root.after(20)
            deadline -= 1
        check(len(uk_asked) == 1, f"the same card's UK price is asked for once: {uk_asked}")
        check(updated and all(r.uk.get("price") == 11.0 for r in got), "UK price on both")
        check(all(r.snapshot and os.path.exists(os.path.join(r.snapshot, "result.json"))
                  for r in got), "every read kept for review")
        # A modifier pressed on the panel: searched and priced again, UK asked anew.
        shown = ov.panel.result
        check("Stamped" in ov.panel.chip_labels, list(ov.panel.chip_labels))
        ov.modify = lambda r, m: live.apply_modifiers(r, m, get=FakeGet(),
                                                      price_for=fake_price)
        ov.panel._press("Stamped")
        check(shown.modifiers == ["Stamped"], shown.modifiers)
        row = [i for i, r in page.results.items() if r is shown][0]
        for _ in range(300):
            if page.tv.set(row, "printing") == "Stamped" and shown.uk.get("price") \
                    and page.tv.set(row, "uk"):
                break
            root.update()
            root.after(20)
        check("Stamped" in shown.title, shown.title)
        check(uk_asked[-1].endswith("Stamped") or "Stamped" in uk_asked[-1], uk_asked)
        check(ov.panel.chip_labels["Stamped"].cget("text").startswith("✓"), "pressed shows")
        check(page.tv.set(row, "printing") == "Stamped", page.tv.set(row, "printing"))
        ov.panel._press("Stamped")                  # and off again
        for _ in range(300):
            if page.tv.set(row, "printing") != "Stamped" and shown.uk.get("price"):
                break
            root.update()
            root.after(20)
        check("Stamped" not in shown.title and not shown.modifiers, shown.title)
        from cardcropper import live_detect
        if live_detect.available():
            frame, quad = framed(ART["img3.png"])
            q = live.picture_candidates(frame, quad, index=quick_index(), get=PrintingsGet(),
                                        load_image=ART.__getitem__)
            ov.panel.show_early(q)
            root.update()
            check("Pikachu" in ov.panel.name.cget("text") and
                  "confirm" in ov.panel.price.cget("text"), "the picture's match shown early")
            ov.panel.show(got[-1])
        first = page.tv.get_children()[0]
        page.preview.show(first, 400, 300)
        root.update()
        check(page.preview.win is not None and len(page.preview._photos) == 2,
              "hovering a row pops out the captured card and the pick")
        page.preview.hide()
        check(page.preview.win is None, "and it goes again")
        check(page.tv.set(first, "uk") == "£11.00 (2)", page.tv.set(first, "uk"))
        tiles = {src: lbl.cget("text") for src, lbl in ov.panel.tile_widgets}
        check(tiles.get("eBay UK sold") == "£11.00" and tiles.get("Cardmarket") == "€14.44",
              ("a box per price source", tiles))
        with open(os.path.join(work, live.HISTORY_FILE), encoding="utf-8") as fh:
            hist = fh.read().splitlines()
        check(len(hist) == 3 and "£11.00" in hist[1], (len(hist), hist[-1][:60]))
        from cardcropper.live_review import ReviewWindow
        rv = ReviewWindow(root)
        root.update()
        check(len(rv.tv.get_children()) == 2, "both reads to review")
        check(rv.current() is not None and rv.card_pic.cget("image"), "pictures shown")
        rv.mark("right")
        check(rv.tv.selection()[0] == rv.tv.get_children()[1], "moved on to the next")
        rv.mark("wrong")
        check(rv.summary.cget("text") == "2 of 2 checked · 1 right (50%)",
              rv.summary.cget("text"))
        rv.filter_var.set("wrong")
        rv.refill()
        check(len(rv.tv.get_children()) == 1, "only the wrong one")
        rv.win.destroy()
        check(calls == ["pokemon", "pokemon"], calls)
        check(len(page.tv.get_children()) == 2, "both listed on the page")
        l, t, r, b = ov.region()
        check(r - l > 200 and b - t > 300, f"capture region {ov.region()}")
        check(ov.panel.win.winfo_ismapped() and "Pikachu" in ov.panel.name.cget("text"),
              ov.panel.name.cget("text"))
        page._selected()
        check(str(page.ebay_btn.cget("state")) == "normal", "eBay button on")
        if ov.tracker is not None:
            frame, _ = card_on_mat(framed_card(3), size=(300, 400), centre=(150, 200),
                                   height=300, angle=8)
            ov._watch(frame)
            check(ov.quad is not None and ov.canvas.find_withtag("quad"), "outline drawn")
            ov._watch(Image.new("RGB", (300, 400), (46, 92, 70)))
            ov.track = lambda: False                 # "Find card edges" unticked
            ov._watch(frame)
            check(ov.quad is None and not ov.canvas.find_withtag("quad"), "no outline when off")
            ov.track = lambda: True
        # The sale box: a lot is bid on, then sold; the price goes against the card.
        answers = [panel("bidding", "£6.00", "00:03"), panel("sold", "£7.00", "00:00")]
        ov.sale_reader = lambda img: live.parse_sale(answers.pop(0) if answers else
                                                     panel("waiting", lot="", title=""))
        ov.on_sale, ov.on_sale_box = page.sold, page._sale_box
        ov.toggle_sale()
        box = ov.sale_box
        check(box is not None and not box.closed, "sale box opened")
        check(folders.load_settings().get("live_sale_open") is True, "remembered open")
        for _ in range(200):
            if got[-1].sold:
                break
            box.next_at = 0
            root.update()
            root.after(20)
        newest = got[-1]
        check(newest.sold.get("price") == 7.0, ("sold price on the newest card", newest.sold))
        check(page.tv.set(page.tv.get_children()[0], "sold") == "£7.00",
              page.tv.set(page.tv.get_children()[0], "sold"))
        with open(os.path.join(newest.snapshot, "result.json"), encoding="utf-8") as fh:
            check(json.load(fh)["sold"]["price"] == 7.0, "sold price kept for review")
        with open(os.path.join(work, live.SALES_FILE), encoding="utf-8") as fh:
            sales = fh.read().splitlines()
        check(len(sales) == 2 and "Pikachu" in sales[1] and ",7.00," in sales[1], sales)
        check(box.reads >= 2 and box.sales == 1, (box.reads, box.sales))
        ov.toggle_sale()
        check(box.closed and folders.load_settings().get("live_sale_open") is False,
              "sale box shut, remembered shut")
        ov.toggle_sale()
        ov.toggle_pause()
        n = len(grabbed)
        for _ in range(30):
            root.update()
            root.after(20)
        check(len(grabbed) == n, "paused: the screen is not captured")
        ov.close()
        check(ov.closed, "closed")
        check("live_geometry" in folders.load_settings(), "frame position remembered")
        check(ov.sale_box.closed and folders.load_settings().get("live_sale_open") is True,
              "the sale box shuts with the overlay, and opens with it next time")

        # Of the frames a card is held still for, the sharpest is read — and a
        # card that settles while the last one is being read is still read.
        from PIL import ImageFilter
        crisp = synthetic(2)
        soft = crisp.filter(ImageFilter.GaussianBlur(0.6))
        seq = [synthetic(1)] * 5 + [soft, crisp, soft] + [soft] * 20
        seen, read = [], []

        def slow_runner(img, **kw):
            read.append(img)
            time.sleep(0.6 if len(read) == 1 else 0)    # the second card settles meanwhile
            return live.lookup(pika_reading(), img, get=FakeGet(),
                               load_image=lambda url: synthetic(1), price_for=fake_price)
        ov2 = LiveOverlay(root, game=lambda: "auto", on_result=lambda r: None,
                          on_close=lambda *a: None, geometry="320x440+40+40", runner=slow_runner,
                          grabber=lambda box: (seen.append(1),
                                               seq[min(len(seen) - 1, len(seq) - 1)])[1],
                          uk=lambda: False, track=lambda: False, snapshots=lambda: False)
        ov2.detector.HOLD = 0.6
        for _ in range(400):
            root.update()
            root.after(20)
            if len(read) >= 2 and not ov2._busy():
                break
        check(len(read) == 2, f"both cards read, one settling during the other's read: {len(read)}")
        check(len(read) == 2 and read[1] is crisp, "of the frames held still, the sharpest is read")
        ov2.close()
    finally:
        folders._settings_path = orig
        live.settings_dir = orig_dir
        root.destroy()


def main():
    work = tempfile.mkdtemp(prefix="cc-live-")
    catalog.set_cache_dir(os.path.join(work, "cache"))
    from cardcropper import card_index
    card_index.AUTO_FETCH = False           # never the real index from GitHub in a test
    orig_settings = live.settings_dir
    live.settings_dir = lambda: work
    card_index.reset()
    try:
        detector_checks()
        scene_checks()
        json_checks()
        reading_checks()
        lookup_checks()
        modifier_checks()
        foreign_checks()
        run_checks(work)
        sale_checks(work)
        snapshot_checks(work)
        uk_checks()
        catalog.set_cache_dir(os.path.join(work, "cache-printings"))
        printings_checks()
        index_checks(work)
        pick_run_checks()
        quick_checks()
        model_checks(work)
        sighting_checks(work)
        card_data_checks(work)
        detector_card_checks()
        key_checks(work)
        window_checks(work)
    finally:
        catalog.set_cache_dir(None)
        live.settings_dir = orig_settings
        card_index.reset()
        card_index.AUTO_FETCH = True
        shutil.rmtree(work, ignore_errors=True)
    print("live smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
