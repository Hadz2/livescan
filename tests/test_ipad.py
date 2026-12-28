"""An upright iPad: other places for everything, smaller text, and chat lying over the item."""
from pathlib import Path

import cv2
import numpy as np
import pytest
from helpers import on_canvas, play, values

from livescan import claude, layout
from livescan.pipeline import Pipeline

SHOTS = Path(__file__).parent.parent / "evidence" / "ipad"


@pytest.fixture(scope="module")
def shots():
    got = [cv2.imread(str(f)) for f in sorted(SHOTS.glob("*.png"))]
    if not got:
        pytest.skip("the real iPad pictures are not on this PC")
    return got


@pytest.mark.parametrize("height", [1080, 940, 780])
def test_reads_a_whole_auction(ocr, store, shots, height):
    box = (260, (1080 - height) // 2, round(height * layout.IPAD_ASPECT), height)
    p, sid = play(ocr, store, [on_canvas(s, box, (1920, 1080), second_window=True) for s in shots])
    assert layout.is_ipad(p.box) and all(abs(a - b) <= 6 for a, b in zip(p.box, box))
    lots = store.auctions(sid)
    assert [(a["lot"], a["outcome"], a["final_price"], a["shipping"], a["flags"]) for a in lots] == [("176", "win", 1100, "free", [])]
    assert values(store, sid, "viewers") == [249, 245, 236]
    assert list((store.img / str(sid)).glob("*-shot*-ipad.jpg"))


def test_nothing_changes_places_when_a_phone_follows(ocr, store, shots, frames):
    sid = store.start("replay", "test")
    p = Pipeline(ocr, store, sid, live=False, label="test")
    p.set_box((0, 0, 751, 1080), manual=True, regions={"product": [.2, .2, .8, .8]})
    p.set_box((0, 0, 751, 1080), manual=False)
    assert p.regions["product"] == (.2, .2, .8, .8)
    p.set_box((0, 0, 497, 1080), manual=False)
    assert p.regions == layout.REGIONS and p.custom == {}


def test_a_phone_keeps_its_own_layout():
    phone = (10, 10, 497, 1080)
    assert layout.merged_regions({}, phone) == layout.REGIONS and layout.text_width(phone) == 497
    assert layout.normalise(np.zeros((1200, 600, 3), np.uint8), phone).shape == (1536, 707, 3)
    img = np.random.default_rng(1).integers(0, 255, (900, 497, 3), np.uint8)
    assert (layout.hide_text(img.copy(), layout.REGIONS, phone) == img).all()


def test_chat_is_smeared_before_a_picture_is_sent(tmp_path):
    a, b, c, d = layout.IPAD["product"]
    full = np.full((1080, 751, 3), 60, np.uint8)
    cv2.putText(full, "some buyer name", (55, 855), cv2.FONT_HERSHEY_SIMPLEX, .6, (255, 255, 255), 2)
    cv2.putText(full, "ITEM", (520, 940), cv2.FONT_HERSHEY_SIMPLEX, .9, (255, 255, 255), 2)
    pic = full[round(b * 1080):round(d * 1080), round(a * 751):round(c * 751)]
    cv2.imwrite(str(tmp_path / "00001-shot0-ipad.jpg"), pic)
    sent = cv2.imdecode(np.frombuffer(claude.picture(tmp_path / "00001-shot0-ipad.jpg"), np.uint8), 0)
    left, right = sent[:, :int(.6 * sent.shape[1])], sent[:, int(.6 * sent.shape[1]):]
    assert left.max() < 150 and right.max() > 230          # the item beside the chat stays sharp


def test_a_guess_from_claude_is_not_called_print():
    from livescan import names
    lot = {"printed": "Pink bear squishy", "heard": "", "sure": False}
    assert names.agree([{**lot, "ai": True}])[0]["how"] == "ai" and names.agree([{**lot, "ai": False}])[0]["how"] == "printed"
