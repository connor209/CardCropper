"""
Export the trained model for the app: card-embed.onnx (uint8 NHWC 224×160 in,
256 numbers out) and every catalogue card's numbers (card-embed-pokemon.npz).

    python export.py net.pt
"""
import argparse, json, os
import numpy as np, torch
from common import OUT
from model import Embedder


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("weights")
    ap.add_argument("--arch", default="mobilenetv3_large_100")
    a = ap.parse_args()
    torch.set_num_threads(os.cpu_count())
    net = Embedder(a.arch, pretrained=False); net.load_state_dict(torch.load(a.weights)); net.eval()
    torch.onnx.export(net, torch.zeros(1, 224, 160, 3, dtype=torch.uint8), f"{OUT}/card-embed.onnx",
                      input_names=["img"], output_names=["emb"], dynamic_axes={"img": {0: "n"}},
                      opset_version=17, dynamo=False)
    gal = np.load(f"{OUT}/gallery.npy", mmap_mode="r")
    with torch.no_grad():
        G = np.concatenate([net(torch.from_numpy(np.ascontiguousarray(gal[k:k + 128]))).numpy()
                            for k in range(0, len(gal), 128)])
    ids = json.load(open(f"{OUT}/split.json"))["ids"]
    np.savez_compressed(f"{OUT}/card-embed-pokemon.npz", ids=np.array(ids), emb=G.astype(np.float16))
    print(f"card-embed.onnx {os.path.getsize(f'{OUT}/card-embed.onnx') / 1e6:.1f} MB, "
          f"{len(ids)} cards' numbers {os.path.getsize(f'{OUT}/card-embed-pokemon.npz') / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
