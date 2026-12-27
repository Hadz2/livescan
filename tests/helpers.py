import cv2
import numpy as np

from livescan.pipeline import Pipeline


def on_canvas(frame, box, canvas, second_window=False):
    """Paste a phone screenshot at box=(x,y,w,h) on a black desktop."""
    x, y, w, h = box
    out = np.zeros((canvas[1], canvas[0], 3), np.uint8)
    out[y:y + h, x:x + w] = cv2.resize(frame, (w, h), interpolation=cv2.INTER_AREA)
    if second_window:
        left = x + w + 120
        out[60:1000, left:canvas[0] - 40] = 250
        out[200:360, left + 60:left + 700] = 255      # a white 4:1 box, like an auction card
        cv2.rectangle(out, (left + 60, 200), (left + 700, 360), (90, 90, 90), 2)
        cv2.putText(out, "Winning bid $999", (left + 100, 290), cv2.FONT_HERSHEY_SIMPLEX, 1, (40, 40, 40), 2)
    return out


def play(ocr, store, frames, hold=14, step=0.4, live=False, **kw):
    """Hold every frame for several ticks. The clock is artificial."""
    sid = store.start("replay", "test")
    p = Pipeline(ocr, store, sid, live=live, label="test", **kw)
    n = 0
    for f in frames:
        for _ in range(hold):
            p.look(f, n * step)
            p.drain()
            n += 1
    p.finish()
    return p, sid


def values(store, sid, field):
    out = []
    for r in store.q("SELECT value FROM readings WHERE session_id=? AND field=? AND status='ok' ORDER BY id", (sid, field)):
        if not out or out[-1] != int(r["value"]):
            out.append(int(r["value"]))
    return out
