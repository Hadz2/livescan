"""Names from the host's talk and from words on the item. Synthetic talk, real screenshots for the box."""
import cv2
import numpy as np
import pytest

from livescan import names, photos, summary
from livescan.auction import Machine
from livescan.readers import Card


def lots(n, each=20):
    return [{"seq": i + 1, "first_offset": i * each + 5, "last_offset": i * each + 18, "end_offset": i * each + 18} for i in range(n)]


def talk(*lines, each=20):
    return [{"start": i * each + 4 + k * 4, "end": i * each + 7 + k * 4, "text": t}
            for i, group in enumerate(lines) for k, t in enumerate(group)]


def test_names_the_host_says():
    got, _ = names.heard(lots(5), talk(
        ["alright guys next up we have the strawberry mochi squishy starting at one dollar", "look how soft it is"],
        ["this one is the jumbo cloud cat super slow rising", "it smells like vanilla"],
        ["next one is the peach bun the big peach bun five dollars", "let's go"],
        ["thank you so much for the follow babe free shipping on everything tonight", "going going sold"],
        ["who wants the taba dumpling squishy it's just the taba dumpling", "only one left"]))
    assert got[1] == "Strawberry mochi squishy" and got[2] == "Jumbo cloud cat" and got[3] == "Big peach bun"
    assert got[5] == "Taba dumpling squishy" and 4 not in got


def test_shop_patter_is_not_a_name():
    got, _ = names.heard(lots(10), talk(*[["remember this is the mystery bag at the end"]] * 10))
    assert not got


def test_talk_between_lots_goes_to_the_next_one():
    said = names.spoken(lots(2), [{"start": 19, "end": 23, "text": "x"}, {"start": 10, "end": 12, "text": "y"}])
    assert said == {1: ["y"], 2: ["x"]}


def test_signs_are_not_items():
    sign = ["Squishy sale", .99, .5, .2]
    looks = {n: [[sign, [f"Item{'abcdefg'[n] * 4}", .97, .3 + n * .08, .6]]] * 2 for n in range(5)}
    got = names.printed(looks)
    assert len(got) == 5 and not any("sale" in v.lower() for v in got.values())
    assert names.printed({1: [[["Slushie", .95, .4, .5]], [["Other text", .95, .4, .9]]]}) == {}      # two photos must agree


def test_group_needs_most_lots_to_agree():
    a = lambda h: {"heard": h, "printed": ""}
    assert names.agree([a("Peach bun"), a("Big peach bun"), a("")])[0]["name"] in ("Peach bun", "Big peach bun")
    assert names.agree([a("Peach bun"), a("Clear ball"), a("Toast")]) == []


def test_item_box_finds_what_changes():
    rng = np.random.default_rng(2)
    base = cv2.resize(rng.integers(0, 255, (30, 32, 3), np.uint8), (480, 440), interpolation=cv2.INTER_NEAREST)
    pics, spots = [], []
    for n in range(8):
        x, y = 120 + 12 * n, 200 - 6 * n
        img = base.copy()
        cv2.circle(img, (x + 80, y + 80), 80, rng.integers(0, 255, 3).tolist(), -1)
        pics.append(img)
        spots.append((x + 80, y + 80))
    back = photos.background(pics)
    for img, (x, y) in zip(pics, spots):
        b = photos.item_box(img, back)
        assert b and b[0] < x < b[2] and b[1] < y < b[3] and b[2] - b[0] < 400
    assert photos.background(pics[:3]) is None and photos.item_box(pics[0], None) is None




@pytest.mark.skipif(not photos.MODEL.exists(), reason="photo matcher not downloaded")
def test_reads_the_name_off_a_real_box(store, frames, ocr):
    sid = store.start("live", "x")
    m = Machine(lambda a, what, card=None: store.auction(sid, a))
    for n, shots in enumerate(([frames[0], frames[1]], [frames[2]], [frames[3], frames[4]]), 1):
        m.observe(n * 20, Card("active", 100, 200, False, 5, str(n), conf=.99, lot_conf=.99))
        m.observe(n * 20 + 5, Card("win", 500, person="a", conf=.99))
        for k, f in enumerate(shots):
            old = cv2.resize(f[307:968], (480, 449), interpolation=cv2.INTER_AREA)       # the size older scans saved
            store.save_image(sid, n, f"shot{k}", cv2.imencode(".jpg", old)[1].tobytes())
    store.end(sid, 90, "complete")
    matcher = photos.Matcher()
    for n in (1, 2, 3):
        photos.analyse(matcher, store, sid, n, None, ocr)
    got = names.suggest(store, sid)
    assert "slushie" in got[3]["printed"].lower() and "squishy" in got[3]["printed"].lower()
    assert not got[1]["printed"] and not got[2]["printed"]
    p = {tuple(map(tuple, x["lots"])): x for x in summary.build(store, [sid])["products"]}
    box = p[((sid, 3),)]
    assert box["title"].endswith("(check)") and box["name"] == ""


def test_half_covered_signs_are_ignored(frames, ocr):
    region = [cv2.resize(f[307:968], (480, 449), interpolation=cv2.INTER_AREA) for f in frames]
    back = photos.background(region)
    left = []
    for img in region:
        sign, big = photos.on_sign(img, back), cv2.resize(img, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        left.append(" ".join(t for t, c, *b in ocr.find(big) if c > .85 and not sign(*(v / 2 for v in b))).lower())
    assert not any(w in " ".join(left) for w in ("coupon", "shipping")), left
    assert "slushie" in left[3] and "squishy" in left[4]
    assert names.printed({1: [[["thor", .94, .37, .51]]]}) == {}


def test_mends_a_missing_letter_only_in_product_words():
    assert names._known("squshy") == "squishy" and names._known("lushie") == "lushie" and names._known("squishy") == "squishy"
    assert names._known("plush") == "plush" and names._known("needo") in ("needo", "needoh") and names._known("lotus") == "lotus"
