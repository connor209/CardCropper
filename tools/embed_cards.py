"""
Every catalogue card's numbers from the picture model the app carries
(models/card-embed.onnx), for Live lookup's picture search.

    python tools/embed_cards.py --index card-index-pokemon.npz --images card-index-images \
        --out card-embed-pokemon.npz

The cards and their names come from the index just built; the pictures from
the folder the index build downloaded them to. Run by the weekly card index
workflow, so new sets are searchable by picture without retraining.
"""
import argparse
import os
import sys
import time

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from cardcropper import card_index                                    # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", default=card_index.INDEX_FILE)
    ap.add_argument("--images", default="card-index-images")
    ap.add_argument("--out", default=card_index.NUMBERS_FILE)
    ap.add_argument("--model", default=None)
    a = ap.parse_args(argv)
    t0 = time.time()
    model = card_index.Embedder(a.model)
    idx = card_index.Index.load(a.index)
    ids, names, rows = [], [], []
    seen = set()
    for cid, name in zip(idx.ids, idx.names):
        cid = card_index.base_id(cid)
        path = os.path.join(a.images, cid + ".png")
        if cid in seen or not os.path.exists(path):
            continue
        seen.add(cid)
        with Image.open(path) as im:
            rows.append(model(im))
        ids.append(cid); names.append(name)
        if len(ids) % 2000 == 0:
            print(f"  {len(ids)} cards  {time.time() - t0:.0f}s", flush=True)
    out = card_index.Numbers(ids, names, np.stack(rows),
                             meta={"model": model.id, "built": time.strftime("%Y-%m-%d"),
                                   "source": idx.meta.get("source", "")})
    out.save(a.out)
    print(f"{len(ids)} cards' numbers ({os.path.getsize(a.out) / 1e6:.1f} MB) in "
          f"{time.time() - t0:.0f}s, model {model.id}", flush=True)


if __name__ == "__main__":
    main()
