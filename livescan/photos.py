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

log = logging.getLogger("livescan")
MODEL = Path(__file__).resolve().parent.parent / "models" / "photo-match.onnx"
URL = ("https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/"
       "6b7c523703ae26e39be4b03774966f8571c7f523/onnx/vision_model_quantized.onnx")
SHA256 = "583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299"
MEAN = np.array([.48145466, .4578275, .40821073], np.float32)
VERSION = 2           # raise this to have saved photos studied again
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

    def look(self, image):
        """Find the part of the picture most like a hand holding an item, when the background isn't known."""
        h, w = image.shape[:2]
        s = int(min(h, w) * 0.68)
        spots = [(x, y) for y in (0, (h - s) // 2, h - s) for x in (0, (w - s) // 2, w - s)]
        e = self.embed([image[y:y + s, x:x + s] for x, y in spots])
        score = (e @ self.hold.T).max(1) - (e @ self.other.T).max(1)
        i = int(score.argmax())
        x, y = spots[i]
        big = int(min(h, w) * 0.88)                          # shown wider, so a held item isn't cut in half
        x, y = min(max(x + s // 2 - big // 2, 0), w - big), min(max(y + s // 2 - big // 2, 0), h - big)
        return float(score[i]), e[i], image[y:y + big, x:x + big]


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


def analyse(matcher, store, sid, seq, back=None, ocr=None):
    """Choose the best shot of a lot, zoom in on the item, read any words on it and store its fingerprint."""
    from .pipeline import sharpness
    folder = store.img / str(sid)
    seen = []
    for f in shots_of(folder, seq):
        img = cv2.imread(str(f)) if f.exists() else None
        if img is None or min(img.shape[:2]) < 60:
            continue
        box = item_box(img, back)
        if box:
            crop = img[box[1]:box[3], box[0]:box[2]]
            score, vec = matcher.rate(crop)[0], None
        else:
            score, vec, crop = matcher.look(img)
        seen.append([score, vec, crop, f.name, img, sharpness(img)])
    if not seen:
        store.x("INSERT OR IGNORE INTO photos(session_id,seq) VALUES(?,?)", (sid, seq))
        store.x("INSERT OR REPLACE INTO looks VALUES(?,?,?,NULL,NULL)", (sid, seq, VERSION))
        return
    top = max(r[5] for r in seen) or 1
    for r in seen:
        r[0] += .025 * r[5] / top             # the sharpest of the pictures that show the item well
    seen.sort(key=lambda r: -r[0])
    text = None
    if ocr:
        text = []
        for r in seen[:3]:
            h, w = r[4].shape[:2]
            f = max(1.0, 900 / w)
            big = cv2.resize(r[4], None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC) if f > 1 else r[4]
            sign = on_sign(r[4], back)
            text.append([[t, round(c, 2), round((x0 + x1) / 2 / f / w, 3), round((y0 + y1) / 2 / f / h, 3)]
                         for t, c, x0, y0, x1, y1 in ocr.find(big) if not sign(x0 / f, y0 / f, x1 / f, y1 / f)])
    crop = f"{seq:05d}-best.jpg"
    cv2.imwrite(str(folder / crop), tidy(seen[0][2]), [cv2.IMWRITE_JPEG_QUALITY, 90])
    # Lookalikes are matched on the wider view, which the likeness limits were measured on.
    vec = np.stack([r[1] if r[1] is not None else matcher.look(r[4])[1] for r in seen[:3]]).astype(np.float32)
    store.x("INSERT OR REPLACE INTO photos VALUES(?,?,?,?,?)",
            (sid, seq, vec.tobytes(), f"{sid}/{crop}", f"{sid}/{seen[0][3]}"))
    store.x("INSERT OR REPLACE INTO looks VALUES(?,?,?,?,?)",
            (sid, seq, VERSION, seen[0][0], json.dumps(text) if text is not None else None))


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

    def run(self):
        matcher = None
        while True:
            self.wake.wait(3)
            self.wake.clear()
            if not self.ready or self.busy() or self.ocr() is None:
                continue
            try:
                jobs = [(s, r) for s in self.stores for r in self.todo(s)]
                self.left, backs = len(jobs), {}
                for store, r in jobs:
                    if self.busy():
                        break
                    matcher = matcher or Matcher()
                    if (store, r["s"]) not in backs:
                        backs = {(store, r["s"]): scan_background(store, r["s"])}
                    analyse(matcher, store, r["s"], r["q"], backs[store, r["s"]], self.ocr())
                    self.left -= 1
            except Exception:
                log.exception("photo matching failed")
                self.ready = False
                self.left = 0
