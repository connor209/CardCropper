"""
Make the training files from the catalogue pictures:

  gallery.npy      every card's clean picture at model size
  train_x.npy      VIEWS stream-like views of each training card (written as made)
  train_y.npy      which card each view is
  q_*.npy          fixed test views: cut out along the outline ("flat") or a loose box
  split.json       which cards were trained on and which were held back

    python prep.py --views 8                 # all cards
    python prep.py --views 16 --cards 2000   # a quick pilot, with 300 cards held back
"""
import argparse, json, os, random, time
import numpy as np
from multiprocessing import Pool
from common import IMG, OUT, ids, load, small, stream_view

_pool = None


def init():
    global _pool
    all_ids = ids()
    _pool = [load(i) for i in random.Random(0).sample(all_ids, 40)]


def gallery_row(i):
    return small(load(i))


def views(job):
    i, seed, n, mode = job
    rnd = random.Random(seed)
    card = load(i)
    return np.stack([small(stream_view(card, rnd, _pool, mode or rnd.choice(["flat", "flat", "loose"])))
                     for _ in range(n)])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--views", type=int, default=8)
    ap.add_argument("--cards", type=int, default=0, help="train on this many (0 = all)")
    ap.add_argument("--test", type=int, default=300)
    a = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    all_ids = ids()
    t = time.time()
    with Pool(os.cpu_count(), initializer=init) as p:
        if not os.path.exists(f"{OUT}/gallery.npy"):
            g = np.lib.format.open_memmap(f"{OUT}/gallery.npy", "w+", np.uint8, (len(all_ids), 224, 160, 3))
            for n, row in enumerate(p.imap(gallery_row, all_ids, chunksize=64)):
                g[n] = row
            g.flush(); del g
        print(f"gallery: {len(all_ids)} cards, {time.time() - t:.0f}s", flush=True)
        r = random.Random(42)
        shuffled = all_ids[:]; r.shuffle(shuffled)
        if a.cards:
            train, unseen = shuffled[:a.cards], shuffled[a.cards:a.cards + a.test]
        else:
            train, unseen = sorted(all_ids), []
        seen = r.sample(train, a.test)
        json.dump({"ids": all_ids, "train": train, "unseen": unseen, "seen": seen},
                  open(f"{OUT}/split.json", "w"))
        X = np.lib.format.open_memmap(f"{OUT}/train_x.npy", "w+", np.uint8, (len(train) * a.views, 224, 160, 3))
        jobs = [(i, 1000 + k, a.views, None) for k, i in enumerate(train)]
        for k, vs in enumerate(p.imap(views, jobs, chunksize=8)):
            X[k * a.views:(k + 1) * a.views] = vs
            if k % 2000 == 0:
                print(f"views: {k}/{len(train)} cards, {time.time() - t:.0f}s", flush=True)
        X.flush(); del X
        np.save(f"{OUT}/train_y.npy", np.repeat(np.arange(len(train)), a.views))
        for mode in ("flat", "loose"):
            for name, group in (("seen", seen), ("unseen", unseen)):
                if group:
                    Q = np.concatenate(p.map(views, [(i, 900000 + k, 1, mode) for k, i in enumerate(group)]))
                    np.save(f"{OUT}/q_{name}_{mode}.npy", Q)
    print(f"done, {time.time() - t:.0f}s", flush=True)


if __name__ == "__main__":
    main()
