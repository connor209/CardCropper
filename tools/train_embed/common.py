"""Shared bits: the catalogue pictures and the stream-like views made from them."""
import io, os, sys, random
import numpy as np, cv2
from PIL import Image, ImageDraw, ImageFilter, ImageEnhance
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from cardcropper import live_detect as ld

# Catalogue pictures (one <card id>.png each) and where the training files go.
IMG = os.environ.get("CARD_IMAGES", "card-images")
OUT = os.environ.get("CARD_TRAIN", "train-data")
W, H = 160, 224          # model input (card aspect)


def ids():
    return sorted(f[:-4] for f in os.listdir(IMG) if f.endswith(".png"))


def load(i):
    return Image.open(os.path.join(IMG, i + ".png")).convert("RGB")


def background(rnd, pool, size):
    kind = rnd.choice(["solid", "noise", "art", "gradient", "hand"])
    if kind == "solid":
        return Image.new("RGB", size, tuple(rnd.randrange(20, 200) for _ in range(3)))
    if kind == "noise":
        a = np.random.default_rng(rnd.randrange(9999)).integers(0, 255, (size[1] // 8, size[0] // 8, 3), dtype=np.uint8)
        return Image.fromarray(a).resize(size, Image.BILINEAR).filter(ImageFilter.GaussianBlur(3))
    if kind in ("art", "hand"):
        return rnd.choice(pool).resize(size).filter(ImageFilter.GaussianBlur(4))
    g = np.linspace(rnd.randrange(0, 120), rnd.randrange(120, 255), size[0], dtype=np.float32)
    return Image.fromarray(np.dstack([np.tile(g, (size[1], 1))] * 3).astype(np.uint8))


def stream_view(card, rnd, pool, mode="flat", size=(640, 360)):
    """A stream-like frame of the card, cut back out the way the overlay would."""
    bg = background(rnd, pool, size)
    Wf, Hf = size
    ch = rnd.uniform(0.45, 0.9) * Hf
    cw = ch * 0.716
    cx, cy = rnd.uniform(cw * 0.7, Wf - cw * 0.7), rnd.uniform(ch / 2 + 3, Hf - ch / 2 - 3)
    ang = np.deg2rad(rnd.uniform(-20, 20))
    base = np.array([[-cw / 2, -ch / 2], [cw / 2, -ch / 2], [cw / 2, ch / 2], [-cw / 2, ch / 2]])
    rot = np.array([[np.cos(ang), -np.sin(ang)], [np.sin(ang), np.cos(ang)]])
    pts = base @ rot.T + [cx, cy]
    pts += np.array([rnd.uniform(-0.06, 0.06) * cw for _ in range(8)]).reshape(4, 2)
    src = np.float32([[0, 0], [card.width, 0], [card.width, card.height], [0, card.height]])
    m = cv2.getPerspectiveTransform(src, pts.astype(np.float32))
    c = card
    if rnd.random() < 0.5:                                   # sleeve / toploader tint
        c = Image.blend(c, Image.new("RGB", c.size, (180, 190, 230)), rnd.uniform(0.05, 0.2))
    warped = cv2.warpPerspective(np.asarray(c), m, size)
    mask = cv2.warpPerspective(np.full((card.height, card.width), 255, np.uint8), m, size)
    out = np.asarray(bg).copy()
    out[mask > 0] = warped[mask > 0]
    im = Image.fromarray(out)
    d = ImageDraw.Draw(im)
    if rnd.random() < 0.6:                                   # a finger on a corner or edge
        k = rnd.randrange(4); x, y = pts[k] * 0.8 + pts[(k + 1) % 4] * 0.2 * rnd.random() + pts[k] * 0.2 * (1 - rnd.random())
        r = ch * rnd.uniform(0.06, 0.11)
        d.ellipse((x - r, y - r * 1.6, x + r, y + r * 1.6), fill=(rnd.randrange(170, 230), rnd.randrange(130, 180), rnd.randrange(100, 150)))
    if rnd.random() < 0.6:                                   # glare
        gl = Image.new("L", im.size, 0); gd = ImageDraw.Draw(gl)
        x, y = rnd.uniform(cx - cw / 3, cx + cw / 3), rnd.uniform(cy - ch / 3, cy + ch / 3)
        gd.ellipse((x - cw * 0.25, y - ch * 0.1, x + cw * 0.25, y + ch * 0.1), fill=rnd.randrange(120, 220))
        gl = gl.filter(ImageFilter.GaussianBlur(ch * 0.08))
        im = Image.composite(Image.new("RGB", im.size, (255, 255, 250)), im, gl)
    a = np.asarray(im, np.float32) * np.array([rnd.uniform(0.85, 1.15) for _ in range(3)])   # colour cast
    im = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
    im = im.filter(ImageFilter.GaussianBlur(rnd.uniform(0.3, 1.5)))
    im = ImageEnhance.Brightness(im).enhance(rnd.uniform(0.75, 1.15))
    buf = io.BytesIO(); im.save(buf, "JPEG", quality=rnd.randrange(25, 70))
    im = Image.open(buf).convert("RGB")
    if mode == "flat":                                       # outline found (a little off)
        jit = pts + np.array([rnd.gauss(0, 0.012 * ch) for _ in range(8)]).reshape(4, 2)
        return ld.rectify(im, ld.Quad(ld.order_corners(jit.astype(np.float32))))
    x0, y0 = pts.min(0); x1, y1 = pts.max(0)                # loose: just a box round it
    p = ch * rnd.uniform(0.0, 0.12)
    return im.crop((int(max(0, x0 - p)), int(max(0, y0 - p)), int(min(Wf, x1 + p)), int(min(Hf, y1 + p))))


def small(im):
    return np.asarray(im.convert("RGB").resize((W, H), Image.BILINEAR), np.uint8)
