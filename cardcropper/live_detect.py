"""
Finding the card in a stream frame and flattening it — the parts of Live
lookup that need OpenCV.

**Finding it.** A card is a rectangle of known shape (63 × 88 mm, 0.716;
a graded slab is taller, about 0.6) whose edge usually stands out from the
playmat. Each frame is shrunk, its edges found (Canny, with thresholds taken
from the frame's own brightness), gaps closed, and every outline that is —
or nearly is — a four-sided shape of card or slab proportions kept and
scored by size, squareness and shape. A slab holds a card: where a
card-shaped outline sits inside a slab-shaped one, the card is what is read.

**Following it.** `CardTracker` smooths the outline over frames, so the
overlay can draw it steadily, and says when the CARD has held still and is a
different card from the last one read — a host moving beside a still card
no longer restarts the wait.

**Why flatten.** Picking the right printing out of 207 Pikachus by picture
alone, on simulated stream frames (tilted, perspective, a finger, glare, a
sleeve's tint, heavy JPEG): 35% right first time from a loose crop, 98% from
the flattened card. Matching by keypoints (ORB) on top added nothing there,
so it is not used.

Nothing here talks to Tk or the network.
"""

from dataclasses import dataclass

import numpy as np
from PIL import Image

try:
    import cv2
except ImportError:                                         # the app still runs without it
    cv2 = None

CARD_ASPECT = 63 / 88          # 0.716
SLAB_ASPECT = 0.60             # PSA / BGS / CGC slabs, outer edge
ASPECT_MIN, ASPECT_MAX = 0.52, 0.80
#: Frames are shrunk to this longest side before looking for edges.
WORK_SIDE = 640
#: The flattened card's size, portrait.
CARD_SIZE = (360, 503)


def available():
    return cv2 is not None


@dataclass
class Quad:
    """A card's outline in frame pixels: corners tl, tr, br, bl (float, 4×2)."""
    points: np.ndarray
    score: float = 0.0
    aspect: float = 0.0
    slab: bool = False
    inner: "Quad | None" = None          # the card inside a slab, when found

    @property
    def area(self):
        return float(cv2.contourArea(self.points.astype(np.float32))) if cv2 else 0.0

    def centre(self):
        return self.points.mean(axis=0)

    def bbox(self):
        x0, y0 = self.points.min(axis=0)
        x1, y1 = self.points.max(axis=0)
        return float(x0), float(y0), float(x1), float(y1)


def order_corners(pts):
    """Four points → tl, tr, br, bl, whatever order they came in."""
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)],
                     pts[np.argmax(d)]], dtype=np.float32)


def _sides(q):
    return [float(np.linalg.norm(q[i] - q[(i + 1) % 4])) for i in range(4)]


def _shape(q):
    """(aspect short/long, how parallel the opposite sides are 0..1)."""
    a, b, c, d = _sides(q)
    w, h = (a + c) / 2, (b + d) / 2
    if min(w, h) < 1:
        return 0.0, 0.0
    para = min(a, c) / max(a, c) * min(b, d) / max(b, d)
    return min(w, h) / max(w, h), para


def _quads_from_mask(mask, min_area):
    """Four-sided outlines of the shapes in a binary mask (edges or a foreground)."""
    contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in contours:
        if cv2.contourArea(c) < min_area * 0.5:
            continue
        # The hull: a finger or a glare spot bites into the outline, and the
        # hull bridges the bite.
        hull = cv2.convexHull(c)
        hull_area = cv2.contourArea(hull)
        if hull_area < min_area:
            continue
        peri = cv2.arcLength(hull, True)
        approx = cv2.approxPolyDP(hull, 0.03 * peri, True)
        if len(approx) == 4:
            q, fill = order_corners(approx), 1.0
        else:
            # Five or six sides (a corner cut by a finger, a bump where one
            # sticks out): the tightest rectangle round it, if it fills it.
            rect = cv2.minAreaRect(hull)
            fill = hull_area / max(1.0, rect[1][0] * rect[1][1])
            if fill < 0.86:
                continue
            q = order_corners(cv2.boxPoints(rect))
        out.append((q, fill))
    return out


def _edge_quads(chan, min_area):
    med = float(np.median(chan))
    lo, hi = int(max(10, 0.66 * med)), int(min(255, max(40, 1.33 * med)))
    edges = cv2.Canny(chan, lo, hi)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8))
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    return _quads_from_mask(edges, min_area)


def _background_quads(small, min_area):
    """
    The card as what is NOT the background: the frame's rim gives the mat's
    colour, and whatever differs from it, filled and smoothed, is the card.
    Strong exactly where edges are weak — a plain mat, a dark card on a dark
    one is still a different colour.
    """
    lab = cv2.cvtColor(small, cv2.COLOR_RGB2LAB).astype(np.float32)
    h, w = lab.shape[:2]
    b = max(4, min(h, w) // 25)
    rim = np.concatenate([lab[:b].reshape(-1, 3), lab[-b:].reshape(-1, 3),
                          lab[:, :b].reshape(-1, 3), lab[:, -b:].reshape(-1, 3)])
    spread = float(np.median(np.abs(rim - np.median(rim, axis=0))))
    if spread > 12:                      # a busy mat: no one background colour
        return []
    dist = np.linalg.norm(lab - np.median(rim, axis=0), axis=2)
    mask = (dist > max(18.0, 4 * spread)).astype(np.uint8) * 255
    k = max(3, min(h, w) // 60) | 1
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((k, k), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((k * 3, k * 3), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros_like(mask)
    cv2.drawContours(filled, contours, -1, 255, -1)
    return _quads_from_mask(filled, min_area)


def _smooth_quads(gray, min_area):
    """
    The card as the smooth part of a busy frame: card faces are mostly flat
    colour and print, a busy mat or a crowd behind is texture everywhere.
    """
    lap = np.abs(cv2.Laplacian(gray, cv2.CV_32F, ksize=3))
    lap = cv2.blur(lap, (9, 9))
    busy = float(np.median(lap))
    if busy < 6:                         # not a busy frame: the other methods do better
        return []
    mask = (lap < busy * 0.55).astype(np.uint8) * 255
    k = max(3, min(gray.shape) // 50) | 1
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((k * 2 + 1, k * 2 + 1), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((k, k), np.uint8))
    return _quads_from_mask(mask, min_area)


def _edge_strength(grad, q):
    """How crisp an outline's edge is, against the frame's typical edge (about 1 = typical)."""
    mask = np.zeros(grad.shape, np.uint8)
    cv2.polylines(mask, [q.astype(np.int32)], True, 1, thickness=3)
    on = grad[mask > 0]
    if on.size == 0:
        return 0.0
    # The upper half of the outline's pixels: a finger or glare may hide part of it.
    on = np.sort(on)[on.size // 2:]
    return float(on.mean() / (np.mean(grad) + 1e-3))


def _edge_touches(q, w, h):
    """How many of the frame's four edges an outline runs along."""
    x0, y0 = q.min(axis=0)
    x1, y1 = q.max(axis=0)
    m = 0.015 * max(w, h)
    return sum((x0 < m, y0 < m, x1 > w - m, y1 > h - m))


def find_cards(img, max_side=WORK_SIDE):
    """
    The card-shaped outlines in a frame, best first: [Quad] in the frame's
    own pixels. Empty when none is found (or OpenCV is missing).
    """
    if cv2 is None:
        return []
    rgb = np.asarray(img.convert("RGB"))
    h, w = rgb.shape[:2]
    scale = min(1.0, max_side / max(h, w))
    small = cv2.resize(rgb, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA) \
        if scale < 1 else rgb
    sh, sw = small.shape[:2]
    total = float(sh * sw)
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    found = []
    # Two edge maps: the grey picture, and the most saturated channel — a
    # blue card on a grey mat can be the same brightness as the mat.
    hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
    sat = cv2.GaussianBlur(hsv[..., 1], (5, 5), 0)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    grad = cv2.magnitude(gx, gy)
    shapes = _background_quads(small, 0.02 * total)
    for chan in (gray, sat):
        shapes += _edge_quads(chan, 0.02 * total)
    shapes += _smooth_quads(gray, 0.02 * total)
    for q, fill in shapes:
        aspect, para = _shape(q)
        if not (ASPECT_MIN <= aspect <= ASPECT_MAX) or para < 0.75:
            continue
        area = cv2.contourArea(q) / total
        if area > 0.97:                     # the frame's own border
            continue
        closeness = 1.0 - min(abs(aspect - CARD_ASPECT), abs(aspect - SLAB_ASPECT)) * 3
        score = (area ** 0.5) * fill * para * max(0.1, closeness)
        # Along two or more of the frame's edges: the edge of the video, a
        # mat's border — the card being shown is held inside the frame.
        if _edge_touches(q, sw, sh) >= 2:
            score *= 0.25
        # The card being shown is in focus; a mat's printed rectangles and the
        # stream's own boxes usually are not.
        score *= float(np.clip(_edge_strength(grad, q) / 2.0, 0.2, 1.5))
        found.append(Quad(q / scale, score, aspect,
                          slab=abs(aspect - SLAB_ASPECT) < abs(aspect - CARD_ASPECT)))
    found = _dedupe(found)
    _nest(found)
    found.sort(key=lambda q: -q.score)
    return found


def _iou(a, b):
    ax0, ay0, ax1, ay1 = a.bbox()
    bx0, by0, bx1, by1 = b.bbox()
    ix = max(0.0, min(ax1, bx1) - max(ax0, bx0))
    iy = max(0.0, min(ay1, by1) - max(ay0, by0))
    inter = ix * iy
    union = (ax1 - ax0) * (ay1 - ay0) + (bx1 - bx0) * (by1 - by0) - inter
    return inter / union if union > 0 else 0.0


def _dedupe(quads):
    """The same outline found twice (both edge maps, inner and outer edge): keep the best."""
    quads = sorted(quads, key=lambda q: -q.score)
    kept = []
    for q in quads:
        if all(_iou(q, k) < 0.85 for k in kept):
            kept.append(q)
    return kept


def _inside(inner, outer):
    x0, y0, x1, y1 = outer.bbox()
    pad = 0.04 * max(x1 - x0, y1 - y0)
    return all(x0 - pad <= x <= x1 + pad and y0 - pad <= y <= y1 + pad
               for x, y in inner.points)


def _nest(quads):
    """
    One outline inside another: the card-shaped one inside a slab-shaped one
    is that slab's card (of several, the one closest to a card's proportions —
    the clear window under the label is card-ish too, but bigger); any other
    inner rectangle (the artwork box, the text box) is a detail of the card
    around it, not a card.
    """
    for outer in quads:
        inners = [(q, q.area / max(1.0, outer.area)) for q in quads
                  if q is not outer and _inside(q, outer)]
        if outer.slab:
            cards = [(q, r) for q, r in inners if not q.slab and 0.3 < r < 0.78]
            if cards:
                card = min(cards, key=lambda qr: abs(qr[0].aspect - CARD_ASPECT))[0]
                outer.inner = card
                for q, _ in inners:
                    q.score *= 0.5           # read through the slab, not alone
            continue
        for q, r in inners:
            if 0.2 < r < 0.92 and outer.score > q.score * 0.5:
                q.score *= 0.3


def best_card(img):
    """The one card to read: the best outline (a slab's card where found), or None."""
    quads = find_cards(img)
    return quads[0] if quads else None


def card_near(img, box, pad=0.15):
    """
    The card where the model said it is: `box` (fractions of the frame) padded
    and searched alone, where the card fills most of the picture and stands
    out even from a busy mat. Returns a Quad in the whole frame's pixels.
    """
    if cv2 is None or not box:
        return None
    w, h = img.size
    l, t, r, b = box
    pw, ph = (r - l) * pad, (b - t) * pad
    x0, y0 = int(max(0, l - pw) * w), int(max(0, t - ph) * h)
    x1, y1 = int(min(1, r + pw) * w), int(min(1, b + ph) * h)
    if x1 - x0 < 40 or y1 - y0 < 40:
        return None
    for q in find_cards(img.crop((x0, y0, x1, y1))):
        area = q.area / float((x1 - x0) * (y1 - y0))
        if area > 0.3:                       # the card, not a detail of it
            q.points = q.points + np.array([x0, y0], dtype=np.float32)
            if q.inner is not None:
                q.inner.points = q.inner.points + np.array([x0, y0], dtype=np.float32)
            return q
    return None


def rectify(img, quad, size=CARD_SIZE):
    """The card inside `quad` flattened to a straight-on portrait picture (PIL)."""
    target = quad.inner if quad.inner is not None else quad
    q = order_corners(target.points)
    w_top, w_bot = np.linalg.norm(q[1] - q[0]), np.linalg.norm(q[2] - q[3])
    h_l, h_r = np.linalg.norm(q[3] - q[0]), np.linalg.norm(q[2] - q[1])
    if (w_top + w_bot) > (h_l + h_r):        # lying on its side: turn it upright
        q = np.array([q[3], q[0], q[1], q[2]], dtype=np.float32)
    W, H = size
    dst = np.array([[0, 0], [W - 1, 0], [W - 1, H - 1], [0, H - 1]], dtype=np.float32)
    m = cv2.getPerspectiveTransform(q.astype(np.float32), dst)
    out = cv2.warpPerspective(np.asarray(img.convert("RGB")), m, (W, H),
                              flags=cv2.INTER_LINEAR)
    return Image.fromarray(out)


# ---------------------------------------------------------------- following it


class CardTracker:
    """
    Feed it frames; it follows the card and says when a new one is held still.

    `feed(img, now)` → (state, quad): state is one of "none" (no card found),
    "moving", "waiting", "same", "new" — as live.StillDetector, but measured
    on the card's outline and its flattened picture, not the whole frame.
    `quad` is the smoothed outline (frame pixels) or None.
    """

    MOVE = 0.025        # corner movement, as a fraction of the card's height
    HOLD = 0.5
    NEW_CARD = 16.0     # mean grey difference of the flattened card, 0-255
    LOST_AFTER = 4      # frames without a card before the outline is dropped

    def __init__(self):
        self.quad = None
        self.still_since = None
        self.last_read = None
        self.missed = 0

    def reset(self):
        self.last_read = None

    def feed(self, img, now):
        q = best_card(img)
        if q is None:
            self.missed += 1
            if self.missed >= self.LOST_AFTER:
                self.quad, self.still_since = None, None
            return "none", self.quad
        self.missed = 0
        prev, moved = self.quad, True
        if prev is not None:
            h = max(1.0, float(np.linalg.norm(q.points[3] - q.points[0])))
            shift = float(np.abs(q.points - prev.points).max()) / h
            moved = shift > self.MOVE
            if shift < 0.15:                 # the same card moving a little: smooth it
                q.points = 0.6 * q.points + 0.4 * prev.points
        self.quad = q
        if moved or self.still_since is None:
            self.still_since = now
            return "moving", q
        if now - self.still_since < self.HOLD:
            return "waiting", q
        t = _thumb(rectify(img, q))
        if self.last_read is not None and float(np.mean(np.abs(t - self.last_read))) \
                < self.NEW_CARD:
            return "same", q
        self.last_read = t
        return "new", q


def _thumb(img):
    return np.asarray(img.convert("L").resize((36, 50), Image.BILINEAR), dtype=np.float32)
