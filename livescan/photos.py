"""Picks the clearest product photo of each lot and measures which lots look alike.

Uses the image half of OpenAI CLIP (MIT licence) on this PC. Pictures are never uploaded.
Without the model file everything else still works; lots are just not grouped by photo.
"""
import hashlib
import json
import logging
import os
import threading
import urllib.request
from pathlib import Path

import cv2
import numpy as np

from . import catalog, layout

log = logging.getLogger("livescan")
MODEL = Path(__file__).resolve().parent.parent / "models" / "photo-match.onnx"
URL = ("https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/"
       "6b7c523703ae26e39be4b03774966f8571c7f523/onnx/vision_model_quantized.onnx")
SHA256 = "583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299"
MEAN = np.array([.48145466, .4578275, .40821073], np.float32)
VERSION = 4           # raise this to have saved photos studied again
STD = np.array([.26862954, .26130258, .27577711], np.float32)


def download():
    """Fetch the photo model once (89 MB) and check it is exactly the expected file."""
    if MODEL.exists() and hashlib.sha256(MODEL.read_bytes()).hexdigest() == SHA256:
        return True
    MODEL.parent.mkdir(exist_ok=True)
    part = MODEL.with_suffix(".part")
    digest = hashlib.sha256()
    with urllib.request.urlopen(URL, timeout=60) as r, part.open("wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
            digest.update(chunk)
    if digest.hexdigest() != SHA256:
        part.unlink()
        raise ValueError("the downloaded file was damaged")
    os.replace(part, MODEL)
    return True


class Matcher:
    def __init__(self, threads=2):
        import onnxruntime as rt
        opt = rt.SessionOptions()
        opt.intra_op_num_threads = threads
        self.net = rt.InferenceSession(str(MODEL), opt, providers=["CPUExecutionProvider"])
        words = np.load(Path(__file__).with_name("photo_words.npz"))
        self.hold, self.other = words["hold"], words["other"]

    def embed(self, images):
        x = np.stack([((cv2.cvtColor(cv2.resize(i, (224, 224), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)
                        / 255. - MEAN) / STD).transpose(2, 0, 1) for i in images]).astype(np.float32)
        e = self.net.run(["image_embeds"], {"pixel_values": x})[0]
        return e / np.linalg.norm(e, axis=1, keepdims=True)

    def rate(self, image):
        """How much a picture looks like a held item (not shelf, face or sign), and its fingerprint."""
        e = self.embed([image])[0]
        return float((e @ self.hold.T).max() - (e @ self.other.T).max()), e

    def search(self, image):
        """Rate many spots, near and wide: [(x, y, size) as parts of the width], scores, fingerprints."""
        h, w = image.shape[:2]
        spots = grid(h / w)
        e = self.embed([image[int(y * w):int((y + s) * w), int(x * w):int((x + s) * w)] for x, y, s in spots])
        return spots, (e @ self.hold.T).max(1) - (e @ self.other.T).max(1), e

    def look(self, image, usual=None):
        """Find the part of the picture most like a hand holding an item: (score, fingerprint, crop).

        `usual` is how well each spot scored over the whole live, so one odd picture can't pull it to a shelf or a face.
        """
        spots, score, e = self.search(image)
        total = score + usual if usual is not None and len(usual) == len(score) else score
        i = int(total.argmax())
        # The fingerprint blends the best middle-sized spots, so a small shift doesn't change it. On the real frames this
        # scores the same item .87 or more and different ones .84 or less.
        mid = np.array([n for n, s in enumerate(spots) if s[2] == grid_spot(image)])
        mark = (e[mid] * np.exp((total[mid] - total[mid].max()) / .01)[:, None]).sum(0)
        mark = (mark / np.linalg.norm(mark)).astype(np.float32)
        # Blend the spots that did nearly as well, so an item bigger than one spot still fits.
        w8 = np.exp((total - total.max()) / (.02 if usual is None else .04))
        near = np.array([abs(x + s / 2 - spots[i][0] - spots[i][2] / 2) < .4 and
                         abs(y + s / 2 - spots[i][1] - spots[i][2] / 2) < .4 for x, y, s in spots])
        cx, cy, s = np.average([(x + s / 2, y + s / 2, s) for x, y, s in spots], axis=0, weights=w8 * near)
        x, y = cx - s / 2, cy - s / 2
        h, w = image.shape[:2]
        big = min(1.0, h / w, s * 1.25)                                  # a little room, so the item isn't cut
        x, y = min(max(x + s / 2 - big / 2, 0), 1 - big), min(max(y + s / 2 - big / 2, 0), h / w - big)
        crop = image[int(y * w):int((y + big) * w), int(x * w):int((x + big) * w)]
        return float(score[i]), mark, crop


SPOT = .68


def grid_spot(image):
    return SPOT * min(1.0, image.shape[0] / image.shape[1])


def grid(tall):
    """Square spots to try in a picture `tall` times as high as it is wide."""
    out = []
    for s in (.48, SPOT, .88):
        s *= min(1.0, tall)
        nx, ny = 1 + int(np.ceil((1 - s) / (s * .5))), 1 + int(np.ceil((tall - s) / (s * .5)))
        out += [(float(x), float(y), s) for y in np.linspace(0, tall - s, ny) for x in np.linspace(0, 1 - s, nx)]
    return out


SMALL = 96            # width used to tell the item from the background


def small(img):
    return cv2.GaussianBlur(cv2.resize(img, (SMALL, round(SMALL * img.shape[0] / img.shape[1])),
                                       interpolation=cv2.INTER_AREA), (3, 3), 0).astype(np.float32)


def background(pictures):
    """What stays the same from lot to lot: signs, shelves, baskets. None if the camera moved or there are few lots."""
    pics = [small(p) for p in pictures]
    if len(pics) < 5:
        return None
    shape = max({p.shape for p in pics}, key=lambda s: sum(p.shape == s for p in pics))
    pics = np.stack([p for p in pics if p.shape == shape])
    if len(pics) < 5:
        return None
    mid = np.median(pics, axis=0)
    noise = np.median(np.abs(pics - mid).max(3), axis=0)
    return (mid, noise) if (noise < 14).mean() > .3 else None


def item_box(img, back):
    """(x0, y0, x1, y1) around whatever is in front of the background, or None if that isn't clear."""
    s = small(img)
    if back is None or s.shape != back[0].shape:
        return None
    mid, noise = back
    # Changed from the background here, or a spot where something different is held up each time.
    front = ((np.abs(s - mid).max(2) > np.maximum(26, 3 * noise)) | (noise > 22)).astype(np.uint8)
    front = cv2.morphologyEx(front, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    front = cv2.morphologyEx(front, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, tags, stats, _ = cv2.connectedComponentsWithStats(front)
    if n < 2:
        return None
    k = 1 + int(stats[1:, cv2.CC_STAT_AREA].argmax())
    h, w = front.shape
    if not .05 < stats[k, cv2.CC_STAT_AREA] / (h * w) < .85:       # nothing there, or the camera moved
        return None
    ys, xs = np.nonzero(tags == k)
    x0, x1 = np.percentile(xs, (4, 96))
    y0, y1 = np.percentile(ys, (2, 100))
    bw = min(w, max(1.08 * (x1 - x0), .4 * w))                        # a little room around it
    bh = min(h, max(1.08 * (y1 - y0), bw / 1.5))                      # never a thin strip
    bw = max(bw, bh / 1.5)
    cx = min(max((x0 + x1) / 2, bw / 2), w - bw / 2)
    cy = min(max((y0 + y1) / 2, bh / 2), h - bh / 2)
    f = img.shape[1] / w
    x0, y0, x1, y1 = (int(round(v * f)) for v in (cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2))
    return max(0, x0), max(0, y0), min(img.shape[1], x1), min(img.shape[0], y1)


def on_sign(img, back):
    """A test for boxes in this picture: True where most of it is just the usual background, such as a wall sign."""
    s = small(img)
    if back is None or s.shape != back[0].shape:
        return lambda *box: False
    same, f = (np.abs(s - back[0]).max(2) < 30) & (back[1] < 14), SMALL / img.shape[1]

    def test(x0, y0, x1, y1):
        a, b, c, d = int(x0 * f), int(y0 * f), int(x1 * f) + 1, int(y1 * f) + 1
        return bool(same[b:d, a:c].size) and float(same[b:d, a:c].mean()) > .45
    return test


def chat_rows(boxes, w, h):
    """The text boxes that belong to the chat, which TikTok draws over the bottom of the photo area.

    Every chat line starts at the same place on the left, after the round picture.
    """
    if h / w < 1.15:                                  # photos up to 0.9.1 stopped above the chat
        return set()
    low = [i for i, b in enumerate(boxes) if (b[3] + b[5]) / 2 > .7 * h]
    starts = [boxes[i] for i in low if .02 * w < boxes[i][2] < .17 * w]
    return {i for i in low if any(abs((boxes[i][3] + boxes[i][5]) - (b[3] + b[5])) < b[5] - b[3] for b in starts)}


def tidy(crop):
    """Enlarge a small crop smoothly and crisp the edges a little. Nothing is invented."""
    if crop.shape[1] < 560:
        f = 560 / crop.shape[1]
        crop = cv2.resize(crop, None, fx=f, fy=f, interpolation=cv2.INTER_LANCZOS4)
    return cv2.addWeighted(crop, 1.2, cv2.GaussianBlur(crop, (0, 0), 1.6), -.2, 0)


def shots_of(folder, seq):
    files = sorted(folder.glob(f"{seq:05d}-shot*.jpg")) or [folder / f"{seq:05d}-product.jpg"]
    if len(files) < 3 and (last := folder / f"{seq:05d}-product.jpg") not in files:
        files.append(last)
    return files


def scan_background(store, sid):
    rows = store.q("SELECT seq FROM auctions WHERE session_id=? ORDER BY seq", (sid,))
    step, pics = max(1, len(rows) // 40), []
    for r in rows[::step]:
        img = next((i for f in shots_of(store.img / str(sid), r["seq"]) if f.exists()
                    and (i := cv2.imread(str(f))) is not None), None)
        if img is not None and min(img.shape[:2]) >= 60:
            pics.append(img)
    return background(pics)


def usual_spots(matcher, store, sid):
    """Where this seller holds items: how well each spot scores on average over up to 10 lots of the live."""
    rows = store.q("SELECT seq FROM auctions WHERE session_id=? ORDER BY seq", (sid,))
    got = {}
    for r in rows[::max(1, -(-len(rows) // 10))]:
        img = next((i for f in shots_of(store.img / str(sid), r["seq"]) if f.exists()
                    and (i := cv2.imread(str(f))) is not None and min(i.shape[:2]) >= 60), None)
        if img is not None:
            score = matcher.search(img)[1]
            got.setdefault(len(score), []).append(score)
    best = max(got.values(), key=len, default=[])
    return np.mean(best, axis=0) if len(best) >= 3 else None


def read_text(store, sid, seq, back, ocr):
    """Read the words on the two sharpest pictures of a lot, and a third if the name still isn't clear. Fast, and done first."""
    from .pipeline import sharpness
    seen = [layout.without_text(i, f) for f in shots_of(store.img / str(sid), seq) if f.exists() and (i := cv2.imread(str(f))) is not None and min(i.shape[:2]) >= 60]
    text = []
    for img in sorted(seen, key=lambda i: -sharpness(i))[:3]:
        if len(text) == 2 and (n := catalog.name(text)) and n["sure"]:
            break
        h, w = img.shape[:2]
        f = max(1.0, 900 / w)
        big = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC) if f > 1 else img
        sign, found = on_sign(img, back), ocr.find(big)
        chat = chat_rows(found, w * f, h * f)
        text.append([[t, round(c, 2), round((x0 + x1) / 2 / f / w, 3), round((y0 + y1) / 2 / f / h, 3), round((y1 - y0) / f / w, 3)]
                     for i, (t, c, x0, y0, x1, y1) in enumerate(found)
                     if i not in chat and not sign(x0 / f, y0 / f, x1 / f, y1 / f)])
    old = store.q("SELECT score FROM looks WHERE session_id=? AND seq=?", (sid, seq))
    store.x("INSERT OR REPLACE INTO looks VALUES(?,?,?,?,?)", (sid, seq, -VERSION, old[0]["score"] if old else None, json.dumps(text)))


def analyse(matcher, store, sid, seq, back=None, ocr=None, usual=None):
    """Choose the best shot of a lot, zoom in on the item, read any words on it and store its fingerprint."""
    from .pipeline import sharpness
    folder = store.img / str(sid)
    seen = []
    for f in shots_of(folder, seq):
        img = cv2.imread(str(f)) if f.exists() else None
        if img is None or min(img.shape[:2]) < 60:
            continue
        seen.append([0., None, None, f.name, img, sharpness(img)])
    if not seen:
        store.x("INSERT OR IGNORE INTO photos(session_id,seq) VALUES(?,?)", (sid, seq))
        store.x("INSERT OR REPLACE INTO looks VALUES(?,?,?,NULL,NULL)", (sid, seq, VERSION))
        return
    seen = sorted(seen, key=lambda r: -r[5])[:4]                      # searching a picture takes a second or so
    top = max(r[5] for r in seen) or 1
    for r in seen:
        img = r[4]
        r[0], r[1], r[2] = matcher.look(img, usual)
        box = item_box(img, back)
        if box:
            crop = img[box[1]:box[3], box[0]:box[2]]
            score = matcher.rate(crop)[0]
            # What moved is usually the item, and fits it best. If it was mostly the seller, keep the spot found above.
            if score > r[0] - .03 and crop.shape[0] * crop.shape[1] < .6 * img.shape[0] * img.shape[1]:
                r[0], r[2] = score, crop
        r[0] += .025 * r[5] / top             # the sharpest of the pictures that show the item well
    seen.sort(key=lambda r: -r[0])
    if ocr and not store.q("SELECT 1 FROM looks WHERE session_id=? AND seq=? AND ver=?", (sid, seq, -VERSION)):
        read_text(store, sid, seq, back, ocr)
    text = store.q("SELECT text FROM looks WHERE session_id=? AND seq=?", (sid, seq)) if ocr else []
    crop = f"{seq:05d}-best.jpg"
    cv2.imwrite(str(folder / crop), tidy(seen[0][2]), [cv2.IMWRITE_JPEG_QUALITY, 90])
    # Lookalikes are matched on the wider view, which the likeness limits were measured on.
    vec = np.stack([r[1] for r in seen[:3]]).astype(np.float32)
    store.x("INSERT OR REPLACE INTO photos VALUES(?,?,?,?,?)",
            (sid, seq, vec.tobytes(), f"{sid}/{crop}", f"{sid}/{seen[0][3]}"))
    store.x("INSERT OR REPLACE INTO looks VALUES(?,?,?,?,?)",
            (sid, seq, VERSION, seen[0][0], text[0]["text"] if text else None))


class Worker(threading.Thread):
    """Studies photos in the background, but never while a live scan needs the processor."""

    def __init__(self, stores, busy, ocr=lambda: None):
        super().__init__(daemon=True)
        self.ocr = ocr
        self.stores, self.busy = stores, busy
        self.left, self.ready, self.wake = 0, MODEL.exists(), threading.Event()

    def todo(self, store):
        return store.q("SELECT a.session_id s, a.seq q FROM auctions a LEFT JOIN looks p ON p.session_id=a.session_id "
                       "AND p.seq=a.seq JOIN sessions n ON n.id=a.session_id WHERE COALESCE(p.ver,0)<? "
                       "AND n.ended_utc IS NOT NULL ORDER BY a.session_id DESC, a.seq", (VERSION,))

    def unread(self, store, sids):
        """Lots whose boxes haven't been read yet. The rest of the studying only groups lookalikes."""
        return store.q("SELECT COUNT(*) n FROM auctions a LEFT JOIN looks p ON p.session_id=a.session_id AND p.seq=a.seq "
                       "JOIN sessions n ON n.id=a.session_id WHERE COALESCE(p.ver,0) NOT IN (?,?) AND n.ended_utc IS NOT NULL "
                       f"AND n.id IN ({','.join('?' * len(sids))})", (VERSION, -VERSION, *sids))[0]["n"]

    def one(self, store, sid, seq, go, last=False):
        """One bad picture must not stop the rest."""
        try:
            go()
        except Exception:
            log.exception("could not study lot %s of scan %s", seq, sid)
            if last:
                store.x("INSERT OR IGNORE INTO photos(session_id,seq) VALUES(?,?)", (sid, seq))
                store.x("INSERT OR REPLACE INTO looks VALUES(?,?,?,NULL,NULL)", (sid, seq, VERSION))

    def run(self):
        matcher = None
        while True:
            self.wake.wait(3)
            self.wake.clear()
            if not self.ready or self.busy() or self.ocr() is None:
                continue
            try:
                jobs = [(s, r) for s in self.stores for r in self.todo(s)]
                self.left = len(jobs)
                scans = {}
                for store, r in jobs:
                    scans.setdefault((store, r["s"]), []).append(r["q"])
                backs = {}
                for (store, sid), lots in scans.items():          # names in every scan first, so they all make sense within minutes
                    if self.busy():
                        break
                    back = backs[store, sid] = scan_background(store, sid)
                    have = {r["seq"] for r in store.q("SELECT seq FROM looks WHERE session_id=? AND ver=?", (sid, -VERSION))}
                    for q in lots:
                        if self.busy():
                            break
                        if q not in have:
                            self.one(store, sid, q, lambda: read_text(store, sid, q, back, self.ocr()))
                for (store, sid), lots in scans.items():
                    if self.busy():
                        break
                    matcher = matcher or Matcher()
                    usual = usual_spots(matcher, store, sid)
                    for q in lots:
                        if self.busy():
                            break
                        self.one(store, sid, q, lambda: analyse(matcher, store, sid, q, backs[store, sid], self.ocr(), usual), last=True)
                        self.left -= 1
            except Exception:
                log.exception("photo matching failed")
                self.ready = False
                self.left = 0
