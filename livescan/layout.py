"""Find the phone inside a frame and map named regions on it.

Every crop is normalised to a 707x1536 canvas (iPhone 19.5:9), so all later
code works in one coordinate system whatever the size on the desktop. An upright
iPad has its own places for everything, and a canvas that makes its text as big.
"""
import cv2
import numpy as np

W, H = 707, 1536
ASPECT = W / H
# Fractions of the phone screen: left, top, right, bottom.
REGIONS = {
    "phone": (0, 0, 1, 1),
    "product": (0.0, 0.14, 1.0, 0.80),      # the whole scene; photos.py finds where this seller holds items
    "comments": (0.02, 0.63, 0.97, 0.80),
    "viewers": (0.818, 0.070, 0.902, 0.098),
    "buyers": (0.02, 0.634, 0.79, 0.669),
    "card": (0.0283, 0.8053, 0.9717, 0.9141),
    # Guides inside the card. Readers find the exact text rows themselves.
    "timer": (0.045, 0.812, 0.158, 0.836),
    "price": (0.158, 0.812, 0.89, 0.836),
    "shipping": (0.045, 0.853, 0.40, 0.873),
    "winner": (0.215, 0.838, 0.89, 0.890),
}
IPAD_W, IPAD_H = 1326, 1908
IPAD_ASPECT = 1640 / 2360
IPAD = {
    "phone": (0, 0, 1, 1),
    "product": (0.10, 0.14, 0.90, 0.925),   # the video, between the black sides, down to the typing bar
    "comments": (0.028, 0.725, 0.62, 0.8355),
    "viewers": (0.879, 0.031, 0.931, 0.054),
    "buyers": (0.028, 0.725, 0.50, 0.76),
    "card": (0.0295, 0.8375, 0.595, 0.925),
    "timer": (0.040, 0.843, 0.099, 0.861),
    "price": (0.100, 0.843, 0.56, 0.861),
    "shipping": (0.040, 0.877, 0.32, 0.890),
    "winner": (0.133, 0.862, 0.56, 0.902),
}
IPAD_TEXT = (0.0, 0.715, 0.62, 0.93)        # where TikTok draws chat and the auction card over the video
OLD_PRODUCT = [0.0, 0.20, 1.0, 0.63]       # the default up to 0.9.1, saved with older calibrations
EDITABLE = ("product", "comments", "viewers", "card")


def is_ipad(box):
    return box is not None and box[2] / box[3] > 0.58


def canvas(box):
    return (IPAD_W, IPAD_H) if is_ipad(box) else (W, H)


def regions_for(box):
    return IPAD if is_ipad(box) else REGIONS


def text_width(box):
    """How wide an iPhone with the same size of text would be on this screen."""
    return 0 if box is None else round(box[2] * W / IPAD_W) if is_ipad(box) else box[2]


def hide_text(img, regions, box, part="product"):
    """Smear the chat and the auction card in an iPad picture, because there they lie over the item. Changes img."""
    if not is_ipad(box):
        return img
    h, w = img.shape[:2]
    a, b, c, d = regions[part]
    x0, x1 = (min(w, max(0, round((v - a) / (c - a) * w))) for v in (IPAD_TEXT[0], IPAD_TEXT[2]))
    y0, y1 = (min(h, max(0, round((v - b) / (d - b) * h))) for v in (IPAD_TEXT[1], IPAD_TEXT[3]))
    if x1 - x0 > 2 and y1 - y0 > 2:
        img[y0:y1, x0:x1] = cv2.GaussianBlur(img[y0:y1, x0:x1], (0, 0), max(2.5, .009 * w / (c - a)))
    return img


def without_text(img, path):
    """A saved picture without the chat, if it came from an iPad."""
    return hide_text(img.copy(), IPAD, (0, 0, IPAD_W, IPAD_H)) if "-ipad" in str(path) else img


def merged_regions(custom=None, box=None):
    out = dict(regions_for(box))
    for k, v in (custom or {}).items():
        if k == "product" and np.allclose(v, OLD_PRODUCT, atol=.002):
            continue
        if k in EDITABLE and len(v) == 4 and 0 <= v[0] < v[2] <= 1 and 0 <= v[1] < v[3] <= 1:
            out[k] = tuple(float(x) for x in v)
    return out


def normalise(frame, box):
    """Crop box (x, y, w, h) and resize to the canonical phone. Off-frame areas are black."""
    cw, ch = canvas(box)
    x, y, w, h = (int(round(v)) for v in box)
    fh, fw = frame.shape[:2]
    x0, y0, x1, y1 = max(0, x), max(0, y), min(fw, x + w), min(fh, y + h)
    if x1 - x0 < 20 or y1 - y0 < 20:
        return np.zeros((ch, cw, 3), np.uint8)
    crop = frame[y0:y1, x0:x1]
    if (x0, y0, x1, y1) != (x, y, x + w, y + h):
        crop = cv2.copyMakeBorder(crop, y0 - y, y + h - y1, x0 - x, x + w - x1, cv2.BORDER_CONSTANT)
    if crop.shape[:2] == (ch, cw):
        return crop.copy()
    return cv2.resize(crop, (cw, ch), interpolation=cv2.INTER_AREA if w > cw else cv2.INTER_CUBIC)


def region(canon, regions, name):
    a, b, c, d = regions[name]
    H, W = canon.shape[:2]
    return canon[int(round(b * H)):int(round(d * H)), int(round(a * W)):int(round(c * W))]


def is_blank(img):
    small = cv2.resize(img, (64, 64), interpolation=cv2.INTER_AREA)
    return float(small.std()) < 5 or float(small.max()) < 25


def _iou(a, b):
    ix = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    inter = ix * iy
    return inter / (a[2] * a[3] + b[2] * b[3] - inter)


def candidates(frame):
    """Possible phone boxes, most specific evidence first. Nothing here is trusted
    until the viewer badge or auction card inside the box has actually been read."""
    fh, fw = frame.shape[:2]
    found = []

    def add(x, y, w, h):
        if w < 150 or x < -0.03 * w or y < -0.03 * h or x + w > fw + 0.03 * w or y + h > fh + 0.03 * h:
            return
        box = tuple(int(round(v)) for v in (x, y, w, h))
        if all(_iou(box, o) < 0.97 for o in found):
            found.append(box)

    # 1. The white auction card has a distinctive 4:1 shape and fixed position.
    white = (frame.min(axis=2) > 225).astype(np.uint8)
    white = cv2.morphologyEx(white, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    a, b, c, _ = REGIONS["card"]
    cards = []
    for cnt in cv2.findContours(white, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(cnt)
        if w > 130 and 3.3 < w / h < 4.8 and cv2.contourArea(cnt) > 0.6 * w * h:
            cards.append((x, y, w, h))
    ia, ib, ic, _ = IPAD["card"]
    for x, y, w, h in sorted(cards, key=lambda r: -r[2] * r[3])[:8]:
        pw, iw = w / (c - a), w / (ic - ia)
        both = [(x - a * pw, y - b * pw / ASPECT, pw, pw / ASPECT), (x - ia * iw, y - ib * iw / IPAD_ASPECT, iw, iw / IPAD_ASPECT)]
        for box in both[::-1] if w / h > 4.24 else both:          # the iPad's card is a little flatter
            add(*box)
    # 2. A frame that already is the phone.
    if abs(fw / fh - ASPECT) < 0.015:
        add(0, 0, fw, fh)
    if abs(fw / fh - IPAD_ASPECT) < 0.015:
        add(0, 0, fw, fh)
    # 3. A lit portrait area between dark bars.
    lit = frame.max(axis=2) > 24
    cols = np.convolve(lit.mean(axis=0) > 0.35, np.ones(5), "same") > 2
    edges = np.flatnonzero(np.diff(np.concatenate(([0], cols.astype(int), [0]))))
    for x0, x1 in zip(edges[::2], edges[1::2]):
        w = x1 - x0
        if w < 150:
            continue
        rows = np.flatnonzero(lit[:, x0:x1].mean(axis=1) > 0.35)
        if len(rows) and 0.40 < w / (rows[-1] - rows[0] + 1) < 0.56:
            h = w / ASPECT
            add(x0, min(max(rows[0], 0), max(0, fh - h)) if h <= fh * 1.03 else 0, w, h)
    return found[:10]
