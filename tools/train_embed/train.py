"""
Fine-tune the card model: every training card is its own class, learnt from
its stream-like views plus its clean catalogue picture.

    python train.py --epochs 3 [--start net.pt]
"""
import argparse, json, os, time
import numpy as np, torch
from common import OUT
from model import Embedder, CosFace


def jitter(xb):
    """Light extra changes each time a picture is used: brightness, contrast, a small shift."""
    x = torch.from_numpy(xb).float()
    n = x.shape[0]
    x = x * torch.empty(n, 1, 1, 1).uniform_(0.8, 1.2) + torch.empty(n, 1, 1, 1).uniform_(-20, 20)
    dx, dy = np.random.randint(-6, 7), np.random.randint(-8, 9)
    return torch.roll(x, shifts=(dy, dx), dims=(1, 2)).clamp(0, 255)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--arch", default="mobilenetv3_large_100")
    ap.add_argument("--start", help="carry on from these weights (the head and body)")
    ap.add_argument("--batch", type=int, default=64)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    torch.set_num_threads(os.cpu_count())
    torch.manual_seed(0); np.random.seed(0)
    split = json.load(open(f"{OUT}/split.json"))
    pos = {i: n for n, i in enumerate(split["ids"])}
    gal = np.load(f"{OUT}/gallery.npy", mmap_mode="r")
    X = np.load(f"{OUT}/train_x.npy", mmap_mode="r")
    Y = np.load(f"{OUT}/train_y.npy")
    rows = np.array([pos[i] for i in split["train"]])
    n_views, n_cls = len(X), len(rows)
    # every sample: (from the views, row) or (from the gallery — the clean picture twice per pass)
    samples = np.concatenate([np.stack([np.zeros(n_views, int), np.arange(n_views), Y], 1),
                              np.stack([np.ones(2 * n_cls, int), np.tile(rows, 2), np.tile(np.arange(n_cls), 2)], 1)])
    net, loss_fn = Embedder(a.arch, pretrained=not a.start), CosFace(n_cls)
    if a.start:
        net.load_state_dict(torch.load(a.start))
    opt = torch.optim.AdamW([{"params": net.body.parameters(), "lr": 4e-4},
                             {"params": list(net.head.parameters()) + list(loss_fn.parameters()), "lr": 3e-3}],
                            weight_decay=1e-4)
    per = len(samples) // a.batch
    steps = a.epochs * per
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=[4e-4, 3e-3], total_steps=steps, pct_start=0.08)
    out = a.out or f"{OUT}/net-{a.arch}.pt"
    step, t0 = 0, time.time()
    for ep in range(a.epochs):
        net.train()
        order = np.random.permutation(len(samples))
        tot = 0.0
        for k in range(per):
            b = samples[np.sort(order[k * a.batch:(k + 1) * a.batch])]
            xb = np.empty((len(b), 224, 160, 3), np.uint8)
            v, g = b[:, 0] == 0, b[:, 0] == 1
            if v.any(): xb[v] = X[b[v, 1]]
            if g.any(): xb[g] = gal[b[g, 1]]
            loss = loss_fn(net(jitter(xb)), torch.from_numpy(b[:, 2]).long())
            opt.zero_grad(); loss.backward(); opt.step(); sched.step()
            tot += loss.item(); step += 1
            if step % 200 == 0:
                el = time.time() - t0
                print(f"pass {ep + 1}/{a.epochs} step {step}/{steps} loss {tot / (k + 1):.3f}  "
                      f"{el / 60:.0f} min, ~{el / step * (steps - step) / 60:.0f} min left", flush=True)
        torch.save(net.state_dict(), out)
        print(f"saved after pass {ep + 1}", flush=True)
    print(f"done, {(time.time() - t0) / 60:.0f} min", flush=True)


if __name__ == "__main__":
    main()
