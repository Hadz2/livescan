"""Real OCR on the real screenshots, at every layout named in the brief."""
import pytest
from helpers import on_canvas, play, values

LAYOUTS = {
    "native": None,
    "black_sidebars": ((420, 0, 707, 1536), (1600, 1536), False),
    "small_332": ((232, 32, 332, 721), (1024, 768), False),
    "desktop_448_second_window": ((260, 40, 448, 973), (1920, 1080), True),
}


@pytest.mark.parametrize("name", LAYOUTS)
def test_five_frames(name, ocr, store, frames):
    spec = LAYOUTS[name]
    shots = frames if spec is None else [on_canvas(f, *spec) for f in frames]
    p, sid = play(ocr, store, shots)
    if spec:
        assert all(abs(a - b) <= 4 for a, b in zip(p.box, spec[0])), p.box
    lots = store.auctions(sid)[::-1]
    assert [(a["lot"], a["state"], a["win_price"]) for a in lots] == [("558", "won", 600), ("559", "unresolved", None)]
    a, b = lots
    assert (a["start_price"], a["last_bid"], a["next_bid"], a["shipping"], a["outcome"]) == (100, 500, 600, "free", "win")
    assert (b["last_bid"], b["next_bid"], b["shipping"], b["final_price"]) == (600, 700, "free", None)
    assert a["product_offset"] < a["banner_offset"] and a["product_img"] and a["banner_img"]
    assert values(store, sid, "viewers") == [125, 120, 118, 119]
    assert values(store, sid, "card_active") == [100, 500, 400, 600]
    bought = store.q("SELECT value,status FROM readings WHERE session_id=? AND field='buyers_cumulative'", (sid,))
    assert bought and all(r["value"] in ("5122", None) for r in bought)
    if name != "small_332":                 # digits too small there: unknown is the right answer
        assert values(store, sid, "buyers_cumulative") == [5122]
    chat = store.q("SELECT * FROM requests WHERE session_id=? ORDER BY id", (sid,))
    asks = [r for r in chat if r["kind"] in ("request", "restock", "alternative")]
    # Everyday chat is saved for trending words. Usernames, rank badges and TikTok's own ads are not.
    assert {r["words"] for r in chat if r not in asks} <= {"what was the green"}, chat
    assert {r["kind"] for r in chat if r not in asks} <= {"question"}
    assert [r["keywords"] for r in asks] == ["coconut oil"]      # same line on two frames is one request
    assert p.health.state == "ready"
