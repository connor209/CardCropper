# Training the card picture model

The live overlay recognises a card by turning its picture into 256 numbers and
finding the catalogue card whose numbers are closest. These scripts teach a
small pretrained picture model (MobileNetV3) to do that for trading cards, from
the catalogue pictures alone: each card is shown to it many times as it might
look on a stream — tilted, blurred, glared, sleeved, a finger on a corner,
compressed, cut out along its outline or just boxed loosely — and it learns to
give every view of a card the same numbers.

## What you need

- The catalogue pictures, one `<card id>.png` per card (the card index build
  downloads them; `tools/build_card_index.py`). Point `CARD_IMAGES` at them.
- A folder for the training files (about 20 GB for all cards). Point `CARD_TRAIN` at it.
- `pip install -r tools/train_embed/requirements.txt` (CPU PyTorch is fine:
  `--index-url https://download.pytorch.org/whl/cpu`).

## Steps

```bash
cd tools/train_embed
export CARD_IMAGES=/path/to/card-images CARD_TRAIN=/path/to/train-data
python prep.py --views 8                       # all cards; ~40 min on 4 cores
python train.py --epochs 3                     # ~15 ms a picture on a 4-core CPU
python evaluate.py $CARD_TRAIN/net-mobilenetv3_large_100.pt --index card-index-pokemon.npz
python export.py $CARD_TRAIN/net-mobilenetv3_large_100.pt
```

A quick pilot — 2,000 cards trained, 300 held back to check it copes with
cards it never saw: `python prep.py --views 16 --cards 2000`, then the same.

## Pilot result (2,000 cards, 4 passes, 37 min on 4 CPU cores)

Stream-like test views, each searched against all 20,724 catalogue cards:

| | current fingerprint | model |
|---|---|---|
| cut out along the outline, trained cards | 95.0% | 98.0% |
| cut out along the outline, never-seen cards | 95.3% | 96.7% |
| loose box, trained cards | 5.0% | 96.7% |
| loose box, never-seen cards | 5.0% | 95.7% |

37 of the 39 misses were the same card from another set (reprints with the
same picture), which only the set code and number can tell apart. The model
takes 3–4 ms a card on a CPU with onnxruntime, and 18 MB on disk.
