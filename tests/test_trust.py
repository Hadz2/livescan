"""Which records count, what stays in doubt, and that nothing is merged just because it looks the same."""
import json

import pytest

from livescan import accuracy, guard, summary
from livescan.auction import Machine, doubts, same_name, verdict
from livescan.readers import KEYWORDS, Card, chat_meaning
from livescan import words
from livescan.store import Store
from test_logic import bid, feed, win, wins


# ---- one banner stays one sale
@pytest.mark.parametrize("names", [("Roxie", "Roxie8", "Roxie"), ("Roxie", "", "Roxle"), ("", "Roxie", "Roxie")])
def test_name_read_differently_is_one_sale(names):
    _, a = feed([(0, bid(5))] + [(1 + n * .6, win(6, who)) for n, who in enumerate(names)])
    assert wins(a) == [("1", 600)] and len(a) == 1 and same_name(a[0].winner, "Roxie") != "differ"


@pytest.mark.parametrize("prices", [(6, 8, 6), (8, 6, 6), (6, 6, 8), (6, 6, 8, 6)])
def test_one_misread_price_is_outvoted(prices):
    _, a = feed([(0, bid(5))] + [(1 + n * .6, win(p)) for n, p in enumerate(prices)])
    assert wins(a) == [("1", 600)] and len(a) == 1
    assert any("one banner reading was different" in f for f in a[0].flags) and len(a[0].reads) == len(prices)


def test_banner_that_keeps_disagreeing_is_not_confirmed():
    _, a = feed([(0, bid(5)), (1, win(6)), (1.6, win(8))])
    assert len(a) == 1 and wins(a) == [] and "price" in doubts(a[0].flags)


def test_unbacked_single_price_waits_for_a_second_look():
    _, a = feed([(0, bid(1, start=True)), (2, win(12))])
    assert wins(a) == [] and list(doubts(a[0].flags)) == ["price"]
    _, a = feed([(0, bid(1, start=True)), (2, win(12)), (2.6, win(12))])
    assert wins(a) == [("1", 1200)]


# ---- separate sales stay separate
def test_same_buyer_same_price_back_to_back_are_two_sales():
    _, a = feed([(0, bid(5, "7")), (1, win(6)), (1.6, win(6)), (2.4, bid(5, "8")), (3, win(6)), (3.6, win(6))])
    assert wins(a) == [("7", 600), ("8", 600)]
    # The same again with no lot numbers at all: the new bidding card is what separates them.
    _, a = feed([(0, bid(5, None)), (1, win(6)), (1.6, win(6)), (2.4, bid(1, None, start=True)), (3, bid(5, None)), (4, win(6)), (4.6, win(6))])
    assert wins(a) == [(None, 600), (None, 600)]


def test_second_banner_without_bidding_between_is_kept_for_review_not_merged():
    _, a = feed([(0, bid(5)), (1, win(6, "ann")), (1.6, win(6, "ann")), (3, Card()), (4, win(6, "bob")), (4.6, win(6, "bob"))])
    assert len(a) == 2 and wins(a) == [("1", 600)]
    assert verdict(a[1].state, a[1].flags) == "unresolved" and "repeat" in doubts(a[1].flags)


def test_same_banner_after_bidding_reopened_is_a_new_sale():
    _, a = feed([(0, bid(5)), (1, win(6)), (2, bid(1, "1", start=True)), (3, bid(5, "1")), (4, win(6)), (5, win(6))])
    assert len(wins(a)) == 2


def test_no_bid_lots_without_numbers_are_not_joined():
    ev = [(0, bid(1, None, timer=9, start=True)), (4, bid(1, None, timer=1, start=True)), (9, bid(1, None, timer=9, start=True)),
          (9.5, bid(1, None, timer=9, start=True)), (12, bid(3, None, timer=6)), (18, win(4)), (18.6, win(4))]
    _, a = feed(ev)
    assert [x.state for x in a] == ["unresolved", "won"] and wins(a) == [(None, 400)]


def test_countdown_misread_once_does_not_split():
    _, a = feed([(0, bid(1, None, timer=2, start=True)), (1, bid(1, None, timer=9, start=True)), (2, bid(1, None, timer=1, start=True)),
                 (3, bid(2, None, timer=5)), (8, win(3)), (8.6, win(3))])
    assert len(a) == 1 and wins(a) == [(None, 300)]


# ---- phantom records
def test_old_card_flashing_back_makes_no_record():
    _, a = feed([(0, bid(5, timer=0)), (1, win(6)), (1.6, win(6)), (2, bid(5, timer=0)), (6, bid(1, "2", start=True)), (7, win(2)), (7.6, win(2))])
    assert wins(a) == [("1", 600), ("2", 200)] and len(a) == 2


def test_hidden_card_comes_back_or_shows_its_banner():
    _, a = feed([(0, bid(4)), (1, Card()), (10, Card()), (12, bid(6)), (13, win(7)), (13.6, win(7))])
    assert len(a) == 1 and wins(a) == [("1", 700)]
    _, a = feed([(0, bid(5)), (1, Card()), (10, Card()), (11, win(6)), (11.6, win(6))])
    assert len(a) == 1 and wins(a) == [("1", 600)] and "product" in doubts(a[0].flags)
    _, a = feed([(0, bid(5)), (1, Card()), (10, Card()), (40, win(6)), (40.6, win(6))])      # far too late to belong to it
    assert len(a) == 2 and wins(a) == []


# ---- each doubt stands alone
def test_old_photo_and_unclear_name_do_not_hide_a_clear_sale():
    m, seen = Machine(lambda a, w, c=None: seen.__setitem__(a.seq, a)), {}
    m.observe(0, bid(5))
    m.cur.product_t = 0
    for t, who in ((5, "ann"), (5.6, "zzkw"), (6.2, "ann")):
        m.observe(t, win(6, who))
    a = seen[1]
    assert a.confirmed and set(doubts(a.flags)) == {"product", "buyer"} and a.winner == "ann"


def test_bidding_jump_is_accepted_when_it_keeps_going():
    _, a = feed([(0, bid(5)), (1, bid(30)), (2, bid(31)), (3, win(32)), (3.6, win(32))])
    assert wins(a) == [("1", 3200)]


def test_giveaway_is_never_a_sale_or_a_lot_result():
    _, a = feed([(0, bid(5)), (1, win(6)), (2, Card("giveaway", conf=.9)), (9, Card("giveaway", conf=.9)), (12, bid(1, "2", start=True))])
    assert [x.state for x in a] == ["won", "giveaway", "opening"]


# ---- saved records
def test_outcomes_totals_and_old_duplicates(tmp_path):
    s = Store(tmp_path)
    sid = s.start("live", "x")
    m = Machine(lambda a, what, card=None: s.auction(sid, a))
    raw = lambda who, p: [{"field": "banner0", "text": f"{who} won!", "conf": .97}, {"field": "banner1", "text": f"Winning bid ${p}", "conf": .99}]
    sale = lambda t, who, p: m.observe(t, Card("win", p * 100, person=who, conf=.99, raw=raw(who, p)))
    m.observe(0, bid(5)), sale(1, "Roxie", 6), sale(1.6, "Roxie", 6)
    m.observe(20, bid(1, "2", start=True)), sale(22, "Bo", 9)                       # read once, nothing behind the price
    m.observe(40, bid(1, "3", start=True)), m.observe(43, Card("no_sale", conf=.95))
    m.observe(60, bid(2, "4")), m.finish(70)
    # A record as version 0.9 left it: the first banner again, split because one letter differed.
    s.x("INSERT INTO auctions(session_id,seq,state,first_offset,last_offset,end_offset,banner_offset,win_price,needs_review,flags,timer_resets,raw_active,raw_banner) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (sid, 50, "won", 100, 100, 100, 100, 700, 0, "[]", "[]", json.dumps(raw("Ann", 6)), json.dumps(raw("Ann", 7))))
    s.x("INSERT INTO auctions(session_id,seq,state,first_offset,last_offset,end_offset,banner_offset,win_price,needs_review,flags,timer_resets,raw_active,raw_banner) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (sid, 51, "won", 102, 102, 102, 102, 700, 1, '["winning banner seen without its bidding, so lot and product are unknown"]',
                                              "[]", "[]", json.dumps(raw("Ann8", 7))))
    s.end(sid, 120, "complete")
    got = {a["seq"]: a for a in s.auctions(sid)}
    assert [got[n]["outcome"] for n in (1, 2, 3, 4, 50, 51)] == ["win", "probable", "no_sale", "unresolved", "win", "duplicate"]
    assert got[51]["copy_of"] == 50 and got[2]["final_price"] is None and list(got[2]["doubts"]) == ["price"]
    out = summary.build(s, [sid])
    q = out["quality"]
    assert out["total"] == 1300 and (q["confirmed"], q["probable"], q["unresolved"], q["unsold"], q["duplicate"]) == (2, 1, 1, 1, 1)
    assert dict(q["why"]) == {"The price was read only once": 1, "The scan ended during the auction": 1}
    assert "Not measured yet" in dict(summary.check_rows(q))["Tested accuracy"]
    s.review(sid, 4, "giveaway"), s.review(sid, 2, "win", 900)
    after = {a["seq"]: a["outcome"] for a in s.auctions(sid)}
    assert after[4] == "giveaway" and after[2] == "win"
    s.close()


# ---- chat
@pytest.mark.parametrize("text,kind,want,avoid", [
    ("No more crunchy", "unwanted", [], ["crunchy"]), ("No morecrunchy", "unwanted", [], ["crunchy"]), ("I hate durian", "unwanted", [], ["durian"]),
    ("Any not crunchy?", "alternative", [], ["crunchy"]), ("anything besides taba?", "alternative", [], ["taba"]),
    ("not the jumbo one again", "unwanted", [], ["jumbo"]), ("Follow me pls", "spam", [], []), ("pls", "chat", [], []),
    ("shared the LIVE", "notice", [], []), ("is this crunchy or soft", "question", [], []), ("what was the green?", "question", [], []),
    ("crunchy is my fav", "likes", [], []), ("I dont want crunchy but boba pls", "request", ["boba"], ["crunchy"]),
    ("dont you have boba", "request", ["boba"], []), ("cant wait for the jumbo", "request", ["jumbo"], []), ("Do you have any boba ones ??", "request", ["boba"], []),
    ("wax egg??", "request", ["wax"], []), ("Cloud pls", "request", [], []), ("CloudsIneed", "request", [], []),
    ("can you restock taba", "restock", ["taba"], []), ("how much is shipping", "shipping", [], [])])
def test_chat_meaning(text, kind, want, avoid):
    assert chat_meaning(text, words.split(text), KEYWORDS) == (kind, want, avoid)


def test_only_real_requests_count_and_old_chat_is_sorted_again(tmp_path):
    s = Store(tmp_path)
    sid = s.start("live", "x")
    for t in ("No more crunchy", "crunchy pls", "Crunchy pls!", "I hate crunchy", "is this crunchy or soft"):
        s.request(sid, 1, t, .99, ["crunchy"], "request")                          # how 0.9 stored them
    s.x("DELETE FROM settings WHERE key='chat_rules'")
    s.end(sid, 60, "complete"), s.close()
    s = Store(tmp_path)
    out = summary.build(s, [sid])
    assert [(t["term"], t["count"], t["different"]) for t in out["terms"]] == [("crunchy", 2, 1)] and out["avoid"] == [("crunchy", 2)]
    assert [r["text"] for r in s.q("SELECT text FROM requests ORDER BY id")][0] == "No more crunchy"
    s.close()


# ---- long scans
def test_awake_only_while_inside_even_after_an_error():
    calls = []
    with pytest.raises(RuntimeError):
        with guard.KeepAwake(lambda v: calls.append(v) or 1) as k:
            assert k.on
            raise RuntimeError
    assert calls == [guard.AWAKE, guard.NORMAL] and not k.on
    with guard.KeepAwake(lambda v: 0) as k:
        assert not k.on                                     # Windows refused, and it says so


def test_live_scan_keeps_awake_stops_pictures_when_full_and_backs_up(tmp_path, monkeypatch):
    import numpy as np
    from livescan import runner
    calls, seen = [], []
    monkeypatch.setattr(guard, "KeepAwake", lambda real=guard.KeepAwake: real(lambda v: calls.append(v) or 1))
    monkeypatch.setattr(guard, "space", lambda *a, **k: {"level": "full", "message": "x"})

    class Src:
        live, label = True, "x"

        def grab(self):
            seen.append(1)
            return np.zeros((600, 300, 3), np.uint8)

        def covered(self, *a):
            return False
    s = Store(tmp_path)
    r = runner.Session(None, s, Src(), "live", keywords=[])
    while not seen:
        pass
    assert r.state()["awake"] and calls == [guard.AWAKE] and not r.pipe.save_pictures
    r.stop()
    r.threads[0].join(10)
    assert calls == [guard.AWAKE, guard.NORMAL] and len(guard.copies(tmp_path)) == 1
    s.close()


def test_space_levels():
    assert [guard.space("/", 5, free=f * guard.GB)["level"] for f in (50, 4, .3)] == ["ok", "low", "full"]
    assert "hour" in guard.space("/", 5, free=4 * guard.GB)["message"]


def test_spare_copies_are_whole_and_only_they_rotate(tmp_path, monkeypatch):
    s = Store(tmp_path)
    sid = s.start("live", "x")
    s.reading(sid, 1, "viewers", 9)
    s.save_image(sid, 1, "shot0", b"x")
    (tmp_path / "backups").mkdir()
    for n in range(4):
        (tmp_path / "backups" / f"livescan-20200101-00000{n}.db").write_bytes(b"old")
    (tmp_path / "backups" / "livescan-20200102-000000.db").write_bytes(b"old")
    mine = tmp_path / "backups" / "livescan-keep.db"
    mine.write_bytes(b"mine")
    to = guard.backup(tmp_path, keep=2)                      # taken while the database is open and being written
    assert to and [f.name for f in guard.copies(tmp_path)] == ["livescan-20200102-000000.db", to.name] and mine.exists()
    assert list(s.img.rglob("*.jpg")) and guard.backup_if_due(tmp_path) is None
    (tmp_path / "again").mkdir()
    to.replace(tmp_path / "again" / "livescan.db")
    b = Store(tmp_path / "again")
    assert b.recovered == [sid] and b.q("SELECT value FROM readings")[0]["value"] == "9"
    b.close(), s.close()


# ---- the accuracy tool
def rec(seq, t, price=None, outcome="win", tag="W-1", **kw):
    return {"seq": seq, "banner_offset": t, "end_offset": t, "last_offset": t, "first_offset": t - 5, "state": "won" if price else "unresolved",
            "outcome": outcome, "final_price": price if outcome == "win" else None, "win_price": price, "winner_tag": tag, "winner_name": "ann",
            "lot": None, "label": "", "product_img": "x", "flags": [], "raw_banner": [], "reviewed": False, **kw}


def sheet(tmp_path, *rows, head=""):
    p = tmp_path / "answers.csv"
    p.write_text(head + "time,result,price,buyer,product,lot,note\n" + "\n".join(rows) + "\n")
    return p


def test_accuracy_counts_everything_wrong(tmp_path):
    truth, a, b = accuracy.read_sheet(sheet(tmp_path, "0:10,sold,6,ann,,,", "0:30,sold,8,,,,", "0:50,sold,$10.00,,,,hard to see", "1:10,unsold,,,,,",
                                            "1:30,sold,5,,,,", "1:50,unknown,,,,,"))
    found = [rec(1, 10, 600), rec(2, 12, 600), rec(3, 30, 900), rec(4, 50, 1000, "probable"), rec(5, 70, 300), rec(6, 110, 400), rec(7, 200, 400)]
    r = accuracy.compare(truth, found, a, b)
    m = {k: (v.get("hits"), v.get("n")) for k, v in r["measures"].items()}
    assert m["precision"] == (2, 5) and m["recall"] == (2, 4) and m["seen"] == (3, 4) and m["exact_price"] == (1, 2)
    assert m["duplicates"] == (1, 5) and m["missed"] == (1, 6) and m["unresolved"] == (1, 7) and r["wins_on_unknown_rows"] == 1
    v = r["measures"]["value_error"]
    assert (v["found"], v["real"]) == (600 + 600 + 900 + 300 + 400, 2900) and len(r["problems"]) == 6


def test_accuracy_target_is_not_proven_by_a_handful():
    truth = [{"t": n * 30.0, "result": "sold", "price": 600, "buyer": "", "product": "", "lot": "", "line": n} for n in range(20)]
    r = accuracy.compare(truth, [rec(n, n * 30, 600) for n in range(20)])
    p = r["measures"]["precision"]
    assert p["value"] == 1 and p["result"] == "met" and not p["proven"] and "too few cases" in accuracy.say(r)
    r = accuracy.compare(truth, [])
    assert r["measures"]["recall"]["value"] == 0 and r["measures"]["precision"]["value"] is None


def test_accuracy_sheet_refuses_to_skip_rows(tmp_path):
    for bad in ("0:10,sold,,,,,", "0:10,maybe,5,,,,", "soon,sold,5,,,,"):
        with pytest.raises(ValueError, match="line 2"):
            accuracy.read_sheet(sheet(tmp_path, bad))
    truth, a, b = accuracy.read_sheet(sheet(tmp_path, "0:10,sold,5,,,,", head="# checked from 0:20 to 1:00\n"))
    with pytest.raises(ValueError, match="outside"):
        accuracy.compare(truth, [], a, b)


def test_accuracy_reads_a_real_video(tmp_path, frames, ocr):
    import cv2
    film = tmp_path / "live.mp4"
    h, w = frames[0].shape[:2]
    out = cv2.VideoWriter(str(film), cv2.VideoWriter_fourcc(*"mp4v"), 4, (w // 2 * 2, h // 2 * 2))
    for f in frames:
        for _ in range(24):
            out.write(cv2.resize(f, (w // 2 * 2, h // 2 * 2)))
    out.release()
    r = accuracy.check(film, sheet(tmp_path, "0:12,sold,6,,,558,", "0:29,unknown,,,,559,"), apart=True, data=tmp_path, ocr=ocr)
    m = r["measures"]
    assert (m["precision"]["hits"], m["precision"]["n"], m["exact_price"]["hits"], m["missed"]["hits"]) == (1, 1, 1, 0), accuracy.say(r)
    assert accuracy.latest(tmp_path)["kept_apart"] and "ann" not in (tmp_path / "accuracy.json").read_text()
