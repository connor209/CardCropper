"""
Score the model and the current fingerprint on the same stream-like test views,
each searched against every card in the catalogue.

    python evaluate.py net.pt --index card-index-pokemon.npz
    python evaluate.py untrained            # the pretrained model before any training
"""
import argparse, json, os, sys, time
import numpy as np, torch
from PIL import Image
from common import OUT
from cardcropper import catalog, card_index
from model import Embedder


def report(label, sims_rows, truth):
    """First / top-5 / top-12, and how many could be shown without asking Claude at ≤1 in 200 wrong."""
    ranks, calls = [], []
    for s, t in zip(sims_rows, truth):
        o = np.argsort(-s)
        ranks.append(int(np.where(o == t)[0][0]))
        calls.append((o[0] == t, s[o[0]] - s[o[1]]))
    r = np.array(ranks)
    best = wrong = 0
    for n, (ok, _) in enumerate(sorted(calls, key=lambda c: -c[1]), 1):
        wrong += not ok
        if wrong / n <= 0.005:
            best = n
    return (f"{label:20s} first {100 * np.mean(r == 0):5.1f}%  top-5 {100 * np.mean(r < 5):5.1f}%  "
            f"top-12 {100 * np.mean(r < 12):5.1f}%  safe to show at once {100 * best / len(r):5.1f}%")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("weights", help="a trained net-*.pt, or 'untrained'")
    ap.add_argument("--arch", default="mobilenetv3_large_100")
    ap.add_argument("--index", help="card-index-pokemon.npz, to score the current fingerprint too")
    a = ap.parse_args()
    torch.set_num_threads(os.cpu_count())
    split = json.load(open(f"{OUT}/split.json"))
    pos = {i: n for n, i in enumerate(split["ids"])}
    gal = np.load(f"{OUT}/gallery.npy", mmap_mode="r")
    if a.weights == "untrained":
        net = Embedder(a.arch); net.head = torch.nn.Identity()
    else:
        net = Embedder(a.arch, pretrained=False); net.load_state_dict(torch.load(a.weights))
    net.eval()

    @torch.no_grad()
    def embed(x):
        return np.concatenate([net(torch.from_numpy(np.ascontiguousarray(x[k:k + 128]))).numpy()
                               for k in range(0, len(x), 128)])

    t = time.time()
    G = embed(gal)
    print(f"catalogue: {len(G)} cards in {time.time() - t:.0f}s")
    idx = None
    if a.index:
        idx = card_index.Index.load(a.index)
        ipos = {i: n for n, i in enumerate(idx.ids)}
        kid = [i for i in split["ids"] if i in ipos]
        keep = np.array([ipos[i] for i in kid]); kpos = {i: n for n, i in enumerate(kid)}
    for mode in ("flat", "loose"):
        for group in ("seen", "unseen"):
            path = f"{OUT}/q_{group}_{mode}.npy"
            if not os.path.exists(path):
                continue
            Q, qids = np.load(path), split[group]
            print(f"\n{'cut out along the outline' if mode == 'flat' else 'loose box'}, "
                  f"{'trained' if group == 'seen' else 'never seen'} cards ({len(Q)})")
            print(report("model", embed(Q) @ G.T, [pos[i] for i in qids]))
            if idx is not None:
                rows, tr = [], []
                for q, i in zip(Q, qids):
                    if i in kpos:
                        rows.append(card_index.scores(catalog.fingerprint(Image.fromarray(q)),
                                                      idx.bits[keep], idx.hists[keep]))
                        tr.append(kpos[i])
                print(report("current fingerprint", rows, tr))


if __name__ == "__main__":
    main()
