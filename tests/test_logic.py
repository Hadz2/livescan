"""Synthetic event tests. No OCR and no real sessions involved."""
import csv
import io

from livescan.auction import Machine
from livescan.readers import Card, cents
from livescan.store import Store


def bid(price, lot="1", nxt=None, timer=None, start=False, conf=.99, **kw):
    return Card("active", price * 100, (nxt or price + (0 if start else 1)) * 100, start, timer, lot, conf=conf, lot_conf=.99, **kw)


def win(price, who="ann", conf=.99):
    return Card("win", price * 100, person=who, conf=conf)


def feed(events):
    seen = {}
    m = Machine(lambda a, what, card=None: seen.__setitem__(a.seq, a))
    for t, c in events:
        m.observe(t, c)
    return m, list(seen.values())


def wins(lots):
    return [(a.lot, a.win_price) for a in lots if a.confirmed]


def test_two_identical_wins_on_different_lots():
    _, a = feed([(0, bid(1, "7", start=True)), (1, bid(5, "7")), (2, win(6)), (3, win(6)), (4, bid(1, "8", start=True)),
                 (5, bid(5, "8")), (6, win(6)), (7, win(6))])
    assert wins(a) == [("7", 600), ("8", 600)]


def test_repeated_banner_counts_once_even_after_flicker():
    _, a = feed([(0, bid(5)), (1, win(6)), (2, Card()), (4, win(6)), (9, win(6)), (15, win(6))])
    assert wins(a) == [("1", 600)] and len(a) == 1


def test_timer_extension():
    _, a = feed([(0, bid(4, timer=5)), (4, bid(4, timer=1)), (5, bid(4, timer=0)), (5.5, bid(5, timer=5)), (10, bid(5, timer=0)), (11, win(5))])
    assert wins(a) == [("1", 500)]
    assert [(r["from"], r["to"], r["bid_before"], r["bid_after"]) for r in a[0].timer_resets] == [(0, 5, 400, 500)]
    assert (a[0].timer_first, a[0].timer_max) == (5, 5)


def test_last_bid_and_button_are_never_a_sale():
    m, a = feed([(0, bid(6, timer=1)), (1, Card()), (10, Card())])
    assert a[0].state == "unresolved" and a[0].win_price is None and a[0].needs_review


def test_seller_switches_listing():
    _, a = feed([(0, bid(4, "1")), (1, bid(9, "2")), (2, win(10))])
    assert [(x.lot, x.state) for x in a] == [("1", "unresolved"), ("2", "won")]


def test_one_misread_lot_number_does_not_split_an_auction():
    odd = bid(5, "553")
    odd.lot_conf = .82
    _, a = feed([(0, bid(4, "558")), (1, odd), (2, bid(5, "558")), (3, win(6))])
    assert wins(a) == [("558", 600)] and len(a) == 1


def test_lot_numbers_can_reset():
    _, a = feed([(0, bid(4, "1")), (1, win(5)), (5, bid(1, "1", start=True)), (6, bid(4, "1")), (7, win(5))])
    assert wins(a) == [("1", 500), ("1", 500)]


def test_suspicious_jumps():
    _, a = feed([(0, bid(35)), (1, bid(355, nxt=356)), (2, bid(36)), (3, win(37))])
    assert a[0].last_bid == 3600 and "suspicious bid change $35 to $355" in a[0].flags
    _, a = feed([(0, bid(35)), (1, win(355))])
    assert wins(a) == [] and a[0].needs_review


def test_weak_banner_needs_review():
    _, a = feed([(0, bid(5)), (1, win(6, conf=.7)), (3, bid(1, "2", start=True))])
    assert wins(a) == [] and a[0].needs_review and a[0].win_price == 600


def test_banner_without_bidding_needs_review():
    _, a = feed([(0, win(6))])
    assert wins(a) == [] and a[0].lot is None


def test_no_sale_and_interruption():
    _, a = feed([(0, bid(1, start=True)), (3, Card("no_sale", conf=.95))])
    assert a[0].state == "no_sale"
    m, a = feed([(0, bid(4))])
    m.interrupt(1, "blank")
    m.observe(20, win(9))
    assert a[0].state == "won" and not a[0].confirmed


def test_missing_shipping_stays_unknown():
    _, a = feed([(0, bid(4)), (1, win(5))])
    assert a[0].shipping is None


def test_price_text_is_strict():
    assert cents("$1,250") == 125000 and cents("$6.50") == 650
    assert cents("$99cats") is None and cents("6") is None and cents("$1O") is None


def test_restart_recovery_and_review(tmp_path):
    s = Store(tmp_path)
    sid = s.start("live", "x")
    m = Machine(lambda a, what, card=None: s.auction(sid, a))
    m.observe(0, bid(4, "=HYPERLINK(1)", title="@evil"))
    s.reading(sid, 5, "viewers", None, "??", .4, "low_conf")
    s.db.close()                                       # crash: no end() call
    s = Store(tmp_path)
    assert s.recovered == [sid]
    a = s.auctions(sid)[0]
    assert a["state"] == "interrupted" and a["last_bid"] == 400
    assert s.q("SELECT value,status FROM readings")[0] == {"value": None, "status": "low_conf"}   # not a zero
    s.review(sid, a["seq"], "win", 500, "blue cube")
    a = s.auctions(sid)[0]
    assert (a["outcome"], a["final_price"], a["label"]) == ("win", 500, "blue cube")
    assert a["win_price"] is None                      # raw reading untouched by the edit
    row = list(csv.DictReader(io.StringIO(s.export(sid).lstrip("\ufeff"))))[0]
    assert row["lot"].startswith("'=") and row["title"].startswith("'@")
    s.close()


def test_demo_data_is_kept_apart(tmp_path):
    real, demo = Store(tmp_path), Store(tmp_path, demo=True)
    demo.start("replay", "x")
    assert real.q("SELECT * FROM sessions") == []
    real.close(), demo.close()


def test_first_scan_is_kept_as_capture_failure(tmp_path):
    from livescan.sources import FRAMES
    s = Store(tmp_path)
    s.import_failed_scan(FRAMES.parent / "failed.csv")
    s.import_failed_scan(FRAMES.parent / "failed.csv")
    rows = s.q("SELECT * FROM sessions")
    assert len(rows) == 1 and rows[0]["status"] == "capture_failure" and rows[0]["last_offset"] == 294.91
    assert s.auctions(rows[0]["id"]) == []
    s.close()
