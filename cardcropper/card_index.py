"""
Picture search across the whole card catalogue — CardCropper's own "reverse
image search". Every catalogue picture is turned once into a fingerprint
(catalog.fingerprint: perceptual hashes of the card and its art, and the
art's colours), and those are kept in one small file. A card cut out of a
stream is fingerprinted the same way and compared with all of them in a
few milliseconds.

The index is built by tools/build_card_index.py — on GitHub, by the "Build
card index" workflow — and published as a release file, so the app
downloads about 4 MB instead of 20,000 pictures. Cards newer than the index
(a set out since it was built) are fingerprinted when their pictures are
fetched anyway, and kept beside it (extras.npz).

Two uses (live.py):
* the printings of a name are ranked from the index, with no need to
  download every one of their pictures first;
* when the name was misread — or not read at all — the closest pictures in
  the whole catalogue are the candidates.
"""

import atexit
import gzip
import hashlib
import json
import os
import sys
import threading
import time
import urllib.request

import numpy as np
from PIL import Image

from . import catalog

INDEX_VERSION = 1
INDEX_FILE = "card-index-pokemon.npz"
EXTRAS_FILE = "card-index-extras.npz"
RELEASE_TAG = "card-index"
INDEX_URL = ("https://github.com/connor209/CardCropper/releases/download/"
             f"{RELEASE_TAG}/{INDEX_FILE}")
#: Every card's details (name, number, set, HP, attacks, pictures), published
#: beside the index: printings are found by name here, in milliseconds,
#: instead of asking pokemontcg.io — which fails a good part of the time.
DATA_FILE = "card-data-pokemon.json.gz"
DATA_URL = INDEX_URL.rsplit("/", 1)[0] + "/" + DATA_FILE
#: A fingerprint's parts (catalog.fingerprint): pHash of the card, of the art, art colours.
HASH_BITS = 63
HIST = 64
CHECK_EVERY = 7 * 86400     # look for a newer index this often
#: Whether current() may download the published index (off in tests).
AUTO_FETCH = True


def folder():
    from . import live
    return os.path.join(live.settings_dir(), "card-index")


# ---------------------------------------------------------------- packing


def pack(fp):
    """A fingerprint (190 floats) → (16 bytes of hash bits, 64 float16 colours)."""
    fp = np.asarray(fp, dtype=np.float32)
    bits = np.packbits(fp[:2 * HASH_BITS].astype(bool))
    return bits, fp[2 * HASH_BITS:].astype(np.float16)


def scores(fp, bits, hists):
    """
    catalog.similarity of one fingerprint against many packed ones at once —
    the same formula, vectorised.
    """
    fp = np.asarray(fp, dtype=np.float32)
    q = fp[:2 * HASH_BITS].astype(bool)
    allbits = np.unpackbits(bits, axis=1)[:, :2 * HASH_BITS].astype(bool)
    diff = allbits != q
    slack, span = catalog.HASH_SLACK, 30.0 - catalog.HASH_SLACK

    def part(d):
        return np.clip(1.0 - (d.sum(axis=1) - slack) / span, 0.0, 1.0)
    whole = part(diff[:, :HASH_BITS])
    art = part(diff[:, HASH_BITS:])
    hist = np.minimum(hists.astype(np.float32), fp[2 * HASH_BITS:]).sum(axis=1)
    return 0.30 * whole + 0.50 * art + 0.20 * hist


# ---------------------------------------------------------------- the index

#: How many stream sightings are kept per card, newest kept.
MAX_SIGHTINGS = 8


def base_id(card_id):
    """The card a fingerprint belongs to: "base1-58~seen-…" → "base1-58"."""
    return card_id.split("~", 1)[0]



class Index:
    """ids, names and packed fingerprints of every catalogue card, searchable by picture."""

    def __init__(self, ids=(), names=(), bits=None, hists=None, meta=None):
        self.ids = list(ids)
        self.names = list(names)
        self.bits = bits if bits is not None else np.zeros((0, 16), np.uint8)
        self.hists = hists if hists is not None else np.zeros((0, HIST), np.float16)
        self.meta = dict(meta or {})
        self._lock = threading.Lock()
        self._reindex()

    def _reindex(self):
        self._pos = {i: n for n, i in enumerate(self.ids)}
        # A card can have more than one fingerprint: its catalogue picture, and
        # how it looked on a stream when a read of it was marked right
        # ("base1-58~seen-…"). All of them stand for the same card.
        self._alias = {}
        for n, i in enumerate(self.ids):
            self._alias.setdefault(base_id(i), []).append(n)

    def __len__(self):
        return len(self.ids)

    def __contains__(self, card_id):
        return card_id in self._pos

    @classmethod
    def load(cls, path):
        with np.load(path, allow_pickle=False) as z:
            meta = {k[5:]: str(z[k]) for k in z.files if k.startswith("meta_")}
            if int(meta.get("version", 0)) != INDEX_VERSION:
                raise ValueError(f"index version {meta.get('version')} (want {INDEX_VERSION})")
            return cls([str(i) for i in z["ids"]], [str(n) for n in z["names"]],
                       z["bits"], z["hists"], meta)

    def save(self, path):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        meta = dict(self.meta, version=str(INDEX_VERSION))
        tmp = path + ".part.npz"
        np.savez_compressed(tmp, ids=np.array(self.ids, dtype=str),
                            names=np.array(self.names, dtype=str), bits=self.bits,
                            hists=self.hists, **{f"meta_{k}": str(v) for k, v in meta.items()})
        os.replace(tmp, path)

    def add(self, card_id, name, fp):
        """Add (or replace) one card's fingerprint."""
        b, h = pack(fp)
        with self._lock:
            n = self._pos.get(card_id)
            if n is not None:
                self.bits[n], self.hists[n] = b, h
                return
            self._pos[card_id] = len(self.ids)
            self._alias.setdefault(base_id(card_id), []).append(len(self.ids))
            self.ids.append(card_id)
            self.names.append(name)
            self.bits = np.vstack([self.bits, b[None]])
            self.hists = np.vstack([self.hists, h[None]])

    def remove(self, card_id):
        """Drop one fingerprint (a stream sighting no longer marked right)."""
        with self._lock:
            n = self._pos.get(card_id)
            if n is None:
                return False
            del self.ids[n], self.names[n]
            self.bits = np.delete(self.bits, n, axis=0)
            self.hists = np.delete(self.hists, n, axis=0)
            self._reindex()
            return True

    def sightings(self, card_id):
        """The stream sightings kept for a card: their ids."""
        return [self.ids[n] for n in self._alias.get(card_id, ()) if self.ids[n] != card_id]

    def merge(self, other):
        for n, i in enumerate(other.ids):
            if i not in self._pos:
                self._pos[i] = len(self.ids)
                self.ids.append(i)
                self.names.append(other.names[n])
        keep = [n for n, i in enumerate(other.ids) if self._pos[i] >= len(self.bits)]
        if keep:
            self.bits = np.vstack([self.bits, other.bits[keep]])
            self.hists = np.vstack([self.hists, other.hists[keep]])
        self._reindex()
        return self

    def fingerprint(self, card_id):
        """The stored fingerprint of a card (unpacked), or None."""
        n = self._pos.get(card_id)
        if n is None:
            return None
        bits = np.unpackbits(self.bits[n])[:2 * HASH_BITS].astype(np.float32)
        return np.concatenate([bits, self.hists[n].astype(np.float32)])

    def similarity(self, fp, card_ids):
        """{card id: similarity} for those of `card_ids` in the index (its best fingerprint)."""
        rows = [(i, n) for i in card_ids for n in self._alias.get(i, ())]
        if not rows or fp is None:
            return {}
        idx = np.array([n for _, n in rows])
        s = scores(fp, self.bits[idx], self.hists[idx])
        out = {}
        for (i, _), v in zip(rows, s):
            out[i] = max(out.get(i, 0.0), float(v))
        return out

    def search(self, fp, k=20, name=None):
        """The k closest cards to a fingerprint: [(card id, name, similarity)], best first."""
        if fp is None or not len(self):
            return []
        s = scores(fp, self.bits, self.hists)
        if name:
            want = name.casefold()
            s = np.where([n.casefold() == want for n in self.names], s, -1.0)
        out, seen = [], set()
        for n in np.argsort(-s):
            if s[n] < 0 or len(out) >= k:
                break
            cid = base_id(self.ids[n])      # a sighting counts for its card, once
            if cid not in seen:
                seen.add(cid)
                out.append((cid, self.names[n], float(s[n])))
        return out


# ---------------------------------------------------------------- on disk, in the app

_loaded = None
_loaded_lock = threading.Lock()
_dirty = 0


def index_path():
    return os.path.join(folder(), INDEX_FILE)


def extras_path():
    return os.path.join(folder(), EXTRAS_FILE)


def download(url=INDEX_URL, path=None, opener=None, timeout=120, check=None):
    """Fetch a published file (the index by default) to the app's folder. Returns its path."""
    path = path or index_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": catalog.USER_AGENT})
    with (opener or urllib.request.urlopen)(req, timeout=timeout) as resp:
        data = resp.read()
    tmp = path + ".part"
    with open(tmp, "wb") as fh:
        fh.write(data)
    try:
        (check or Index.load)(tmp)      # a broken or wrong-version file is not kept
    except Exception:
        os.remove(tmp)
        raise
    os.replace(tmp, path)
    return path


def data_path():
    return os.path.join(folder(), DATA_FILE)


class CardData:
    """Every card's details, by id and by name: pokemontcg.io's answers, kept locally."""

    def __init__(self, rows, built=""):
        self.by_id = {r["id"]: r for r in rows}
        self.by_name = {}
        for r in rows:
            self.by_name.setdefault(r.get("name", "").casefold(), []).append(r)
        self.built = built

    def __len__(self):
        return len(self.by_id)

    @classmethod
    def load(cls, path):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            d = json.load(fh)
        if d.get("version") != 1 or not isinstance(d.get("cards"), list):
            raise ValueError("not a card data file")
        return cls(d["cards"], d.get("built", ""))

    def named(self, name):
        """Every card of exactly this name; failing that, those whose name starts with it."""
        want = (name or "").casefold().strip()
        if not want:
            return []
        rows = self.by_name.get(want)
        if rows:
            return list(rows)
        return [r for n, rs in self.by_name.items() if n.startswith(want) for r in rs]

    def ids(self, ids):
        return [self.by_id[i] for i in ids if i in self.by_id]


_data = None
_data_lock = threading.Lock()


def card_data(fetch=None):
    """The card details the app searches by name, or None when there are none yet."""
    global _data
    fetch = AUTO_FETCH if fetch is None else fetch
    with _data_lock:
        if _data is not None:
            return _data or None
        path = data_path()
        stale = not os.path.exists(path) or time.time() - os.path.getmtime(path) > CHECK_EVERY
        if fetch and stale:
            try:
                download(DATA_URL, path, check=CardData.load)
            except Exception:                               # noqa: BLE001
                if os.path.exists(path):
                    os.utime(path)
        if not os.path.exists(path) and not fetch:
            return None                     # not downloaded yet: look again next time
        try:
            _data = CardData.load(path)
        except (OSError, ValueError, EOFError):
            _data = False                   # broken, or none to be had: ask the API
        return _data or None


# ---------------------------------------------------------------- the picture model

#: The card picture model (tools/train_embed): a card picture in, 256 numbers
#: out, the same numbers for every view of a card — tilted, glared, sleeved,
#: or boxed loosely. It ships with the app; every catalogue card's numbers
#: are published beside the index by the weekly build (tools/embed_cards.py),
#: made with this same model (checked by its id).
MODEL_FILE = "card-embed.onnx"
NUMBERS_FILE = "card-embed-pokemon.npz"
NUMBERS_URL = INDEX_URL.rsplit("/", 1)[0] + "/" + NUMBERS_FILE
MODEL_SIZE = (160, 224)                 # width, height the model takes


def model_path():
    """The model file: beside the code, or unpacked from the .exe."""
    base = getattr(sys, "_MEIPASS", None) or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    return os.path.join(base, "models", MODEL_FILE)


def model_id(path=None):
    """A short id for the model file, so numbers made by another model are never mixed in."""
    path = path or model_path()
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


class Embedder:
    """The model, run by OpenCV: a card picture → 256 numbers of length 1."""

    def __init__(self, path=None):
        import cv2
        self.path = path or model_path()
        self.id = model_id(self.path)
        self.net = cv2.dnn.readNetFromONNX(self.path)
        self._lock = threading.Lock()   # one picture at a time through the net

    def __call__(self, img):
        a = np.asarray(img.convert("RGB").resize(MODEL_SIZE, Image.BILINEAR), np.uint8)[None]
        with self._lock:
            self.net.setInput(a)
            e = np.array(self.net.forward()[0], np.float32)
        return e / (np.linalg.norm(e) + 1e-9)


class Numbers:
    """Every catalogue card's numbers from the model, searchable by one picture's numbers."""

    def __init__(self, ids, names, emb, meta=None):
        self.ids = [str(i) for i in ids]
        self.names = [str(n) for n in names]
        self.emb = np.asarray(emb, np.float32)
        self.meta = dict(meta or {})
        self._reindex()

    def __len__(self):
        return len(self.ids)

    def __contains__(self, card_id):
        return card_id in self._pos

    def _reindex(self):
        self._pos = {i: n for n, i in enumerate(self.ids)}
        # Like the fingerprint index: a card's catalogue picture, plus how it
        # looked on a stream when a read of it was marked right ("…~seen-…").
        self._alias = {}
        for n, i in enumerate(self.ids):
            self._alias.setdefault(base_id(i), []).append(n)

    def add(self, card_id, name, e):
        e = np.asarray(e, np.float32).reshape(1, -1)
        if card_id in self._pos:
            self.emb[self._pos[card_id]] = e[0]
            return
        self.ids.append(card_id)
        self.names.append(name)
        self.emb = np.vstack([self.emb, e]) if len(self.emb) else e
        self._reindex()

    def remove(self, card_id):
        n = self._pos.get(card_id)
        if n is None:
            return False
        del self.ids[n], self.names[n]
        self.emb = np.delete(self.emb, n, axis=0)
        self._reindex()
        return True

    def sightings(self, card_id):
        return [i for i in self.ids if i.startswith(card_id + "~seen-")]

    def merge(self, other):
        for i, name, e in zip(other.ids, other.names, other.emb):
            self.add(i, name, e)

    @classmethod
    def load(cls, path):
        with np.load(path, allow_pickle=False) as z:
            meta = {k[5:]: str(z[k]) for k in z.files if k.startswith("meta_")}
            return cls(z["ids"], z["names"], z["emb"], meta)

    def save(self, path):
        tmp = path + ".part.npz"
        np.savez_compressed(tmp, ids=np.array(self.ids), names=np.array(self.names),
                            emb=self.emb.astype(np.float16),
                            **{"meta_" + k: np.array(v) for k, v in self.meta.items()})
        os.replace(tmp, path)

    def search(self, e, k=20):
        """The k closest cards: [(card id, name, similarity)], best first."""
        if e is None or not len(self):
            return []
        s = self.emb @ np.asarray(e, np.float32)
        want = min(len(s), k * 2 + MAX_SIGHTINGS)
        top = np.argpartition(-s, want - 1)[:want] if want < len(s) else np.arange(len(s))
        out, seen = [], set()
        for n in top[np.argsort(-s[top])]:
            cid = base_id(self.ids[n])      # a sighting counts for its card, once
            if cid not in seen:
                seen.add(cid)
                out.append((cid, self.names[n], float(s[n])))
                if len(out) >= k:
                    break
        return out

    def similarity(self, e, card_ids):
        """{card id: similarity} for those of `card_ids` it has (its closest picture)."""
        e = np.asarray(e, np.float32)
        return {i: float(max(self.emb[n] @ e for n in self._alias[i]))
                for i in card_ids if i in self._alias}


def numbers_path():
    return os.path.join(folder(), NUMBERS_FILE)


#: How cards marked right in Review looked on the stream, as the model sees them.
NUMBERS_EXTRAS_FILE = "card-embed-extras.npz"


def numbers_extras_path():
    return os.path.join(folder(), NUMBERS_EXTRAS_FILE)


_model = None
_numbers = None
_numbers_extras = None
_model_lock = threading.Lock()


def embedder():
    """The model, loaded once; None when it is missing or this OpenCV cannot run it."""
    global _model
    with _model_lock:
        if _model is None:
            try:
                _model = Embedder() if os.path.exists(model_path()) else False
            except Exception:                               # noqa: BLE001
                _model = False
        return _model or None


_fetch_lock = threading.Lock()


def card_numbers(fetch=None):
    """
    Every card's numbers for the model the app carries, or None (not
    downloaded yet, or made by a different model — then the picture search
    falls back to fingerprints).

    Only a call with `fetch` (the page, off its window's thread) downloads;
    one without never waits for that download, so the window never freezes.
    """
    global _numbers
    fetch = AUTO_FETCH if fetch is None else fetch
    model = embedder()
    if model is None:
        return None
    if _numbers is not None:
        return _numbers or None
    path = numbers_path()

    def ours(p):
        n = Numbers.load(p)
        if n.meta.get("model") != model.id:
            raise ValueError("card numbers made by another model")
        return n
    if fetch:
        if not _fetch_lock.acquire(blocking=False):
            return None                 # already being fetched
        try:
            stale = not os.path.exists(path) or \
                time.time() - os.path.getmtime(path) > CHECK_EVERY
            if not stale:
                try:
                    ours(path)
                except Exception:                           # noqa: BLE001
                    stale = True        # e.g. the app was updated with a new model
            if stale:
                try:
                    download(NUMBERS_URL, path, check=ours)
                except Exception:                           # noqa: BLE001
                    if os.path.exists(path):
                        os.utime(path)
        finally:
            _fetch_lock.release()
    elif _fetch_lock.locked() or not os.path.exists(path):
        return None                     # not here yet: look again next time
    try:
        loaded = ours(path)
        loaded.merge(_model_extras(model))
    except Exception:                                       # noqa: BLE001
        loaded = False
    with _model_lock:
        if _numbers is None:
            _numbers = loaded
        return _numbers or None


def _model_extras(model):
    """This machine's sightings for the model (none when they were made by another model)."""
    global _numbers_extras
    if _numbers_extras is None or _numbers_extras.meta.get("model") != model.id:
        try:
            _numbers_extras = Numbers.load(numbers_extras_path())
            if _numbers_extras.meta.get("model") != model.id:
                raise ValueError("made by another model")
        except Exception:                                   # noqa: BLE001
            _numbers_extras = Numbers([], [], np.zeros((0, 256), np.float32), {"model": model.id})
    return _numbers_extras


def current(fetch=None):
    """
    The index the app searches: the published one plus this machine's
    extras, loaded once. Downloads the published one the first time (and
    looks for a newer one weekly) when `fetch`. None when there is none yet.
    """
    global _loaded
    fetch = AUTO_FETCH if fetch is None else fetch
    with _loaded_lock:
        if _loaded is not None:
            return _loaded
        path = index_path()
        stale = not os.path.exists(path) or time.time() - os.path.getmtime(path) > CHECK_EVERY
        if fetch and stale:
            try:
                download()
            except Exception:                               # noqa: BLE001
                if os.path.exists(path):
                    os.utime(path)          # keep the old one; try again next week
        idx = None
        if os.path.exists(path):
            try:
                idx = Index.load(path)
            except (OSError, ValueError):
                idx = None
        try:
            extra = Index.load(extras_path())
        except (OSError, ValueError):
            extra = None
        if idx is None and extra is None:
            idx = Index(meta={"source": "this machine"})
        elif idx is None:
            idx = extra
        elif extra is not None:
            idx.merge(extra)
        _loaded = idx
        return idx


def reset():
    """Forget the loaded index and card details (tests; after a download)."""
    global _loaded, _dirty, _extras_index, _data, _numbers, _numbers_extras
    with _loaded_lock:
        _loaded = None
        _extras_index = None
        _dirty = 0
    _data = None
    _numbers = None
    _numbers_extras = None


def learn(card, img, save_every=20):
    """
    A catalogue picture fetched for a card the index lacks: fingerprint it and
    keep it, so it need not be fetched again to be compared.
    """
    global _dirty
    idx = current(fetch=False)
    if idx is None or img is None or card.id in idx:
        return
    idx.add(card.id, card.name, catalog.fingerprint(img))
    extras = _extras()
    extras.add(card.id, card.name, idx.fingerprint(card.id))
    _dirty += 1
    if _dirty >= save_every:
        flush()


_extras_index = None


def remember(card_id, name, img, tag, fingerprint=True):
    """
    A read marked right in Review: keep how the card looked on the stream as
    another picture of it, so the next time it is shown — same seller, same
    lighting, same sleeve — the picture search finds it more surely. Kept
    with this machine's extras; at most MAX_SIGHTINGS per card.

    Kept as the picture model sees it (any crop: the model copes with a
    loose one), and as a fingerprint too when `fingerprint` (a card cut out
    along its outline — a loose crop is too rough a fingerprint).
    """
    global _dirty
    if img is None:
        return False
    sid = f"{card_id}~seen-{tag}"
    kept = False
    model = embedder()
    idx = current(fetch=False)
    if model is not None:
        nums = card_numbers(fetch=False)
        # Only cards the catalogue has (English Pokémon).
        if card_id in (nums if nums is not None else idx if idx is not None else ()):
            e = model(img)
            with _model_lock:
                for target in [t for t in (nums, _model_extras(model)) if t is not None]:
                    old = [i for i in target.sightings(card_id) if i != sid]
                    for i in old[:max(0, len(old) - MAX_SIGHTINGS + 1)]:
                        target.remove(i)
                    target.add(sid, name, e)
            kept = True
    if fingerprint and idx is not None and card_id in idx:
        fp = catalog.fingerprint(img)
        extras = _extras()
        for target in (idx, extras):
            old = [i for i in target.sightings(card_id) if i != sid]
            for i in old[:max(0, len(old) - MAX_SIGHTINGS + 1)]:
                target.remove(i)
            target.add(sid, name, fp)
        kept = True
    if kept:
        _dirty += 1
        flush()
    return kept


def forget(card_id, tag):
    """A sighting no longer marked right: drop it again."""
    global _dirty
    sid = f"{card_id}~seen-{tag}"
    gone = False
    for target in (current(fetch=False), _extras()):
        if target is not None and target.remove(sid):
            gone = True
    model = embedder()
    if model is not None:
        with _model_lock:
            for target in (_numbers or None, _model_extras(model)):
                if target is not None and target.remove(sid):
                    gone = True
    if gone:
        _dirty += 1
        flush()
    return gone


def _extras():
    global _extras_index
    if _extras_index is None:
        try:
            _extras_index = Index.load(extras_path())
        except (OSError, ValueError):
            _extras_index = Index(meta={"source": "this machine"})
    return _extras_index


def flush():
    """Write this machine's extra fingerprints out (on close, and every so often)."""
    global _dirty
    if _dirty:
        try:
            if _extras_index is not None:
                _extras_index.save(extras_path())
            if _numbers_extras is not None:
                os.makedirs(folder(), exist_ok=True)
                _numbers_extras.save(numbers_extras_path())
            _dirty = 0
        except OSError:
            pass


atexit.register(flush)


def describe(idx=None):
    """One line for the page: how many cards the picture search covers."""
    idx = idx if idx is not None else _loaded
    if idx is None:
        return ""
    if not len(idx):
        return "Picture index: not downloaded yet — cards are matched by name, then picture."
    if _data:
        return (f"Picture index: {len(idx):,} cards" +
                (f" (built {idx.meta.get('built')})" if idx.meta.get("built") else "") +
                f"; card details for {len(_data):,} kept on this machine.")
    built = idx.meta.get("built", "")
    return (f"Picture index: {len(idx):,} cards" + (f" (built {built})" if built else "")
            + ".")


def describe_model():
    """One line for the page: whether the picture model is in use (never waits)."""
    if not _model:                      # not loaded yet, or cannot be: say nothing
        return ""
    n = _numbers or None
    if n is None:
        return "Picture model: waiting for the card numbers — matching by fingerprint meanwhile."
    return (f"Picture model: {len(n):,} cards" +
            (f" (built {n.meta['built']})" if n.meta.get("built") else "") +
            " — finds the card even without its outline.")
