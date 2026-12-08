"""
Build the card picture index (cardcropper/card_index.py) from every English
Pokémon card in the PokemonTCG data on GitHub: download each card's catalogue
picture, fingerprint it, save one small file.

    python tools/build_card_index.py --out card-index-pokemon.npz --images img-cache

About 20,000 pictures (~3 GB) on a first run; with --images kept between runs
only new cards are downloaded. The "Build card index" workflow runs this and
publishes the result as a release file the app downloads.
"""

import argparse
import concurrent.futures as cf
import gzip
import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from cardcropper import card_index, catalog  # noqa: E402

DATA = "https://raw.githubusercontent.com/PokemonTCG/pokemon-tcg-data/master"


def get(url, tries=4):
    for n in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": catalog.USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read()
        except Exception:                                   # noqa: BLE001
            if n == tries - 1:
                raise
            time.sleep(2 ** n)


def all_cards(workers=16):
    sets = json.loads(get(f"{DATA}/sets/en.json"))
    with cf.ThreadPoolExecutor(workers) as ex:
        lists = list(ex.map(lambda s: json.loads(get(f"{DATA}/cards/en/{s['id']}.json")), sets))
    for s, cs in zip(sets, lists):          # each card knows its set
        for c in cs:
            c["_set"] = s["id"]
    return [c for cs in lists for c in cs], sets


#: What is kept of each card for Live lookup to find printings without
#: pokemontcg.io: the fields catalog.normalise_pokemon and live's printing
#: comparison read, in the API's own shape (the set inside the card).
SET_FIELDS = ("id", "name", "series", "printedTotal", "total", "releaseDate")


def card_record(card, set_):
    return {
        "id": card["id"], "name": card.get("name", ""), "number": card.get("number", ""),
        "rarity": card.get("rarity", ""), "hp": card.get("hp", ""),
        "supertype": card.get("supertype", ""), "artist": card.get("artist", ""),
        "nationalPokedexNumbers": card.get("nationalPokedexNumbers") or [],
        "attacks": [{"name": a.get("name", "")} for a in card.get("attacks") or []],
        "abilities": [{"name": a.get("name", "")} for a in card.get("abilities") or []],
        "images": {k: v for k, v in (card.get("images") or {}).items()
                   if k in ("small", "large")},
        "set": {k: set_.get(k) for k in SET_FIELDS if set_.get(k) is not None},
    }


def save_data(cards, sets, path):
    """Every card's details, gzipped JSON — about 1 MB."""
    by_id = {s["id"]: s for s in sets}
    rows = [card_record(c, by_id.get(c.get("_set") or c["id"].rsplit("-", 1)[0], {}))
            for c in cards]
    tmp = path + ".part"
    with gzip.open(tmp, "wt", encoding="utf-8") as fh:
        json.dump({"version": 1, "built": time.strftime("%Y-%m-%d"), "cards": rows}, fh,
                  separators=(",", ":"), ensure_ascii=False)
    os.replace(tmp, path)
    return len(rows)


def picture(card, folder):
    url = (card.get("images") or {}).get("small")
    if not url:
        return None
    path = os.path.join(folder, card["id"] + ".png")
    if not os.path.exists(path):
        data = get(url)
        tmp = path + ".part"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    with Image.open(path) as im:
        return im.convert("RGB")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=card_index.INDEX_FILE)
    ap.add_argument("--data", default=card_index.DATA_FILE,
                    help="where to write every card's details (gzipped JSON)")
    ap.add_argument("--images", default="card-index-images")
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--limit", type=int, default=0, help="first N cards only (testing)")
    a = ap.parse_args(argv)
    os.makedirs(a.images, exist_ok=True)
    t0 = time.time()
    cards, sets = all_cards()
    if a.limit:
        cards = cards[:a.limit]
    print(f"{len(cards)} cards in {len(sets)} sets", flush=True)
    print(f"{save_data(cards, sets, a.data)} cards' details saved to {a.data}", flush=True)

    def one(card):
        try:
            im = picture(card, a.images)
        except Exception as exc:                            # noqa: BLE001
            return card, None, str(exc)
        return card, (catalog.fingerprint(im) if im is not None else None), ""

    rows = []
    failed = []
    with cf.ThreadPoolExecutor(a.workers) as ex:
        for n, (card, fp, err) in enumerate(ex.map(one, cards), 1):
            if fp is None:
                failed.append((card["id"], err or "no picture"))
            else:
                rows.append((card["id"], card["name"], card_index.pack(fp)))
            if n % 1000 == 0:
                print(f"  {n}/{len(cards)}  {time.time() - t0:.0f}s", flush=True)
    idx = card_index.Index(
        [r[0] for r in rows], [r[1] for r in rows],
        np.stack([r[2][0] for r in rows]), np.stack([r[2][1] for r in rows]),
        meta={"built": time.strftime("%Y-%m-%d"), "source": "PokemonTCG/pokemon-tcg-data",
              "newest_set": max(sets, key=lambda s: s.get("releaseDate", ""))["id"],
              "cards": str(len(rows))})
    idx.save(a.out)
    print(f"{len(idx)} cards indexed, {len(failed)} without a picture, "
          f"{os.path.getsize(a.out) / 1e6:.1f} MB, {time.time() - t0:.0f}s")
    for cid, err in failed[:20]:
        print("  no picture:", cid, err[:80])
    # A broken run must not be published: most cards have to be there.
    return 0 if len(idx) >= 0.97 * len(cards) else 1


if __name__ == "__main__":
    sys.exit(main())
