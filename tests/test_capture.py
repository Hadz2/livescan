"""Bad crops, interruptions, blanks, resizing, and the 12 second warning promise."""
import cv2
import numpy as np
from helpers import on_canvas, play, values

from livescan import layout
from livescan.pipeline import Pipeline

BOX, CANVAS = (260, 40, 448, 973), (1280, 1080)


def new(ocr, store, **kw):
    sid = store.start("replay", "test")
    return Pipeline(ocr, store, sid, live=True, label="test", **kw), sid


def run(p, frame, t0, secs, noise=True, step=0.5):
    """Small noise stands in for a moving video. Returns the first failure time."""
    rng, failed = np.random.default_rng(0), None
    for i in range(int(secs / step)):
        f = frame
        if noise:
            f = frame.copy()
            f[300:500, 300:600] = rng.integers(0, 255, 3, dtype=np.uint8)
        p.look(f, t0 + i * step)
        p.drain()
        if failed is None and p.health.state == "failed":
            failed = i * step
    return failed


def test_wrong_manual_crop_warns_and_records_nothing(ocr, store, frames):
    shots = [on_canvas(f, BOX, CANVAS) for f in frames]
    bad = (BOX[0] + 190, BOX[1], BOX[2], BOX[3])       # like failed-alignment.jpeg: misses the left side
    p, sid = play(ocr, store, shots, box=bad)
    assert p.health.state == "failed"
    assert store.auctions(sid) == [] and values(store, sid, "viewers") == []
    p2, _ = new(ocr, store, box=bad)
    assert run(p2, shots[0], 0, 12) < 12


def test_blank_freeze_and_recovery(ocr, store, frames):
    good = on_canvas(frames[1], BOX, CANVAS)
    p, sid = new(ocr, store)
    assert run(p, good, 0, 8) is None and p.health.state == "ready"
    assert run(p, np.zeros_like(good), 8, 6, noise=False) <= 4
    assert p.health.reason == "blank"
    assert store.auctions(sid)[0]["state"] == "interrupted"
    before = store.q("SELECT COUNT(*) n FROM readings")[0]["n"]
    run(p, np.zeros_like(good), 14, 3, noise=False)
    assert store.q("SELECT COUNT(*) n FROM readings")[0]["n"] == before      # paused, not zeros
    run(p, good, 17, 6)
    assert p.health.state == "ready"                    # only after fresh credible readings
    gap = store.q("SELECT * FROM gaps WHERE session_id=? AND reason='blank'", (sid,))[0]
    assert gap["end"] - gap["start"] > 5
    assert run(p, good, 23, 13, noise=False) < 12 and p.health.reason == "frozen"


def test_covered_phone_warns(ocr, store, frames):
    good = on_canvas(frames[1], BOX, CANVAS)
    p, _ = new(ocr, store)
    run(p, good, 0, 6)
    covered = good.copy()
    covered[:, 200:760] = (200, 180, 170)
    covered[400:420, 300:500] = 0
    assert run(p, covered, 6, 14) < 12


def test_resize_finds_phone_again(ocr, store, frames):
    p, sid = new(ocr, store)
    run(p, on_canvas(frames[1], BOX, CANVAS), 0, 6)
    new_box = (100, 20, 400, 869)
    run(p, on_canvas(frames[1], new_box, (1000, 900)), 6, 8)
    assert p.health.state == "ready" and all(abs(a - b) <= 4 for a, b in zip(p.box, new_box))
    assert store.q("SELECT 1 FROM gaps WHERE session_id=? AND reason='resized'", (sid,))


def test_calibration_is_reused(ocr, store, frames):
    shot = on_canvas(frames[1], BOX, CANVAS)
    p, _ = new(ocr, store)
    run(p, shot, 0, 5)
    again, _ = new(ocr, store)
    again.look(shot, 0)
    assert again.box == p.box and again.health.state == "validating"       # reused but not trusted yet


def test_queue_keeps_banners(ocr, store, frames):
    p, _ = new(ocr, store, box=(0, 0, 707, 1536))
    canon = [layout.normalise(f, (0, 0, 707, 1536)) for f in frames]
    card = lambda c: layout.region(c, layout.REGIONS, "card")
    with p.lock:
        p._queue_card(canon[2], card(canon[2]), 0)
        for i in range(60):
            p._queue_card(canon[1], card(canon[1]), 1 + i)
    assert len(p.cards) == 4 and p.stats["missed"] == 0 and p.stats["merged"] == 57
    assert p.cards[-1]["t"] == 60                                         # the newest bid is the one that gets read
    assert sum(j["banner"] for j in p.cards) == 1


def test_missing_shipping_and_overlapping_chat(ocr, store, frames):
    no_ship = frames[1].copy()
    no_ship[1313:1337, 30:165] = 255                    # remove "Free shipping"
    cv2.putText(no_ship, "Bid $999 won! Winning bid $75", (40, 1225), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2)
    p, sid = play(ocr, store, [no_ship], hold=12)
    a = store.auctions(sid)[0]
    assert a["shipping"] is None and a["last_bid"] == 500 and a["win_price"] is None


def test_video_file(ocr, tmp_path, store, frames):
    from livescan.runner import Session
    from livescan.sources import Video
    path = tmp_path / "clip.avi"
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (720, 1564))
    for f in frames:
        for _ in range(30):
            out.write(cv2.resize(f, (720, 1564)))
    out.release()
    s = Session(ocr, store, Video(path), "video")
    assert s.done.wait(60) and s.error == ""
    assert [(a["lot"], a["win_price"]) for a in store.auctions(s.sid)[::-1]] == [("558", 600), ("559", None)]


def test_old_saved_photo_area_is_replaced_but_a_chosen_one_is_kept():
    from livescan import layout
    assert layout.merged_regions({"product": [0.0, 0.2, 1.0, 0.63]})["product"] == layout.REGIONS["product"]
    assert layout.merged_regions({"product": [0.1, 0.3, 0.9, 0.7]})["product"] == (0.1, 0.3, 0.9, 0.7)
