"""Summary, photo picking and chat clean-up. Synthetic lots unless noted."""
import sqlite3

import cv2
import numpy as np
import pytest

from livescan import photos, summary
from livescan.auction import Machine
from livescan.pipeline import same_message
from livescan.readers import Card, chat_kind, read_chat
from livescan.store import Store


def vec(axis, n=1):
    v = np.zeros((n, 512), np.float32)
    v[:, axis] = 1
    return v


def fill(store, sales, asks=(), secs=2400):
    """sales: (price, photo axis or None, name)"""
    sid = store.start("live", "x")
    m = Machine(lambda a, what, card=None: store.auction(sid, a))
    for n, (price, axis, name) in enumerate(sales):
        m.observe(n * 20, Card("active", 100, 100, True, 5, str(n), conf=.99, lot_conf=.99, shipping="free"))
        for late in (2, 2.6):                            # a real banner stays up long enough to be read more than once
            m.observe(n * 20 + late, Card("win", price * 100, person=f"p{n}", conf=.99))
        if axis is not None:
            store.x("INSERT INTO photos VALUES(?,?,?,?,?)", (sid, n + 1, vec(axis).tobytes(), "x.jpg", "x.jpg"))
        if name:
            store.review(sid, n + 1, "label", label=name)
    for text, words, kind in asks:
        store.request(sid, 1, text, .99, words, kind)
    for i in (100, 140):
        store.reading(sid, secs, "viewers", i)
    store.end(sid, secs, "complete")
    return sid


def test_ranking_buying_and_requests(store):
    sales = [(12, 0, "Coconut oil bottle"), (11, 0, ""), (13, 0, ""), (3, 1, "Mini cube"), (2, 1, ""), (3, 1, ""), (6, 2, "")]
    sid = fill(store, sales, [("coconut oil pls", ["coconut oil"], "request"), ("coconut oil!!", ["coconut oil"], "request"),
                              ("any durian", ["durian"], "request"), ("when restock", [], "restock")])
    s = summary.build(store, [sid], {"fee": 6, "other": 1, "ship": 0, "target": 2})
    assert [(p["title"], p["wins"], p["median"]) for p in s["products"]] == [
        ("Coconut oil bottle", 3, 1200), ("Unnamed item 2", 1, 600), ("Mini cube", 3, 300)]
    assert [b["title"] for b in s["buy"]] == ["Coconut oil bottle"] and "2 messages" in s["buy"][0]["why"]
    assert [b["title"] for b in s["skip"]] == ["Mini cube"]
    assert [(t["term"], t["count"], t["sold_as"]) for t in s["terms"]] == [
        ("coconut oil", 2, ["Coconut oil bottle"]), ("durian", 1, [])]
    assert [t["term"] for t in s["missing"]] == ["durian"] and s["kinds"][0]["lines"] == ["when restock"]
    assert s["wins"] == 7 and s["median"] == 600 and s["viewers"]["peak"] == 140 and s["small"]
    assert s["costs"]["median"] == 264                  # the brief: $6 bid, 6% fee, $1 other, $2 target
    assert b"<img" not in summary.page(store, s) and b"Coconut oil bottle" in summary.page(store, s)


def test_no_false_buy_advice(store):
    s = summary.build(store, [fill(store, [(5, 0, ""), (5, 0, ""), (5, 0, ""), (5, 1, "")])])
    assert s["buy"] == [] and s["skip"] == [] and "same price" in s["short"][1]     # flat prices show no favourite
    s = summary.build(store, [fill(store, [])])
    assert s["buy"] == [] and "nothing to rank" in s["short"][0]


def test_hundreds_of_lots_stay_fast(store):
    import time
    rng = np.random.default_rng(0)
    base = rng.normal(size=(40, 512))
    v = (base[rng.integers(0, 40, 600)] + rng.normal(size=(600, 512)) * .2).astype(np.float32)
    v /= np.linalg.norm(v, axis=1, keepdims=True)
    t = time.perf_counter()
    groups = summary.group([{"label": "", "vec": x[None]} for x in v])
    assert len(groups) == 40 and time.perf_counter() - t < 4


def test_costs_can_be_negative():
    assert summary.ceiling(300, {"fee": 6, "other": 1, "ship": 4, "target": 2}) == -418


def test_different_names_are_never_merged(store):
    s = summary.build(store, [fill(store, [(5, 0, "Red duck"), (6, 0, "Blue duck")])])
    assert sorted(p["title"] for p in s["products"]) == ["Blue duck", "Red duck"]


def test_page_escapes_chat(store):
    sid = fill(store, [(5, 0, "<script>x</script>")], [("<img src=x> wax pls", ["wax"], "request")])
    page = summary.page(store, summary.build(store, [sid]))
    assert b"<script>" not in page and b"<img src=x>" not in page


def test_crunchy_message_from_the_first_live_counts_once():
    key = lambda s: "".join(c for c in s.lower() if c.isalnum())
    assert same_message(key("Jhave tnose crunchy one"), key("nose crunchy ones"), True)
    assert not same_message(key("Coconut oil butter"), key("coconut oil bottle pls"), True)
    assert not same_message(key("coconut oil"), key("coconut oil bottle pls"), True)


def test_chat_kinds():
    assert [chat_kind(t, []) for t in ("anitherpleaseee", "whenrestock", "howmuch", "mineleaked", "doyouhaveduck", "hi")] == \
        ["request", "restock", "price", "quality", "request", ""]


def test_usernames_and_price_are_not_requests(ocr, frames):
    img = np.full((261, 672, 3), 60, np.uint8)
    for y, text, shade in ((60, "Cheesewaxlover", 205), (120, "what price is that", 255), (180, "more wax please", 255)):
        cv2.putText(img, text, (60, y), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (shade,) * 3, 2, cv2.LINE_AA)
    lines = read_chat(ocr, img)[1]
    assert [ln["keywords"] for ln in lines] == [[], ["wax"]]


def test_old_database_is_upgraded(tmp_path):
    db = sqlite3.connect(tmp_path / "livescan.db")
    db.execute("CREATE TABLE requests(id INTEGER PRIMARY KEY, session_id INTEGER, offset REAL, last_offset REAL, text TEXT, conf REAL, keywords TEXT)")
    db.execute("INSERT INTO requests VALUES(1,2,3,3,'coconut oil pls',.9,'coconut oil')")
    db.commit(), db.close()
    s = Store(tmp_path)
    assert s.q("SELECT kind,text FROM requests") == [{"kind": "request", "text": "coconut oil pls"}]
    s.close()


@pytest.mark.skipif(not photos.MODEL.exists(), reason="photo matcher not downloaded")
def test_real_photos_pick_product_over_shelf_and_group(store, frames):
    crop = lambda f: cv2.resize(f[215:1229], (480, 688), interpolation=cv2.INTER_AREA)
    shelf = np.zeros((688, 480, 3), np.uint8)                   # rows of small boxes, like lot 168's photo
    rng = np.random.default_rng(3)
    for y in range(0, 688, 56):
        for x in range(0, 480, 40):
            cv2.rectangle(shelf, (x + 2, y + 6), (x + 36, y + 48), rng.integers(60, 255, 3).tolist(), -1)
    sid = store.start("live", "x")
    m = Machine(lambda a, what, card=None: store.auction(sid, a))
    enc = lambda i: cv2.imencode(".jpg", i)[1].tobytes()
    for n, shots in enumerate(([frames[0], frames[1]], [frames[2]], [frames[3]]), 1):
        m.observe(n * 20, Card("active", 100, 200, False, 5, str(n), conf=.99, lot_conf=.99))
        for late in (5, 5.6):
            m.observe(n * 20 + late, Card("win", 500, person="a", conf=.99))
        for k, f in enumerate(shots):
            store.save_image(sid, n, f"shot{k}", enc(crop(f)))
        store.save_image(sid, n, "product", enc(shelf))          # last frame before the banner shows only the shelf
    matcher = photos.Matcher()
    usual = photos.usual_spots(matcher, store, sid)
    for n in (1, 2, 3):
        photos.analyse(matcher, store, sid, n, usual=usual)
    assert all("shot" in r["source"] for r in store.q("SELECT source FROM photos"))
    store.end(sid, 90, "complete")
    ph = store.q("SELECT seq,vec FROM photos ORDER BY seq")
    v = [np.frombuffer(r["vec"], np.float32).reshape(-1, 512)[0] for r in ph]
    assert v[0] @ v[1] > summary.ALIKE > v[0] @ v[2]             # clear squishy twice, then the boxed cube
