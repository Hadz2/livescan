"""Sellers, chat words, trending words and own LIVEs. Synthetic scans."""
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from test_summary import fill

from livescan import compare, summary, words
from livescan.store import Store

COSTS = {"fee": 6, "other": 1, "ship": 0, "target": 0}


def row(text):
    return {"text": text, "words": " ".join(words.split(text))}


def test_run_together_chat_is_split():
    assert words.split("doyouhavepinkbobasquishy") == ("do", "you", "have", "pink", "boba", "squishy")
    assert words.split("iwantthenedoh")[-1] == "nedoh" and words.split("labubu pls") == ("labubu", "pls")
    assert words.split("@someaccount hi") == ("hi",)


def test_short_words_need_a_real_word():
    f = lambda t: words.hits(words.split(t), ["rice", "ice", "boba", "pink boba", "coconut oil"])
    assert f("what price is that") == [] and f("nice one") == []
    assert f("rice cake pls") == ["rice"] and f("pink boba pls") == ["pink boba"]
    assert f("anithercoconutoilpleaseee") == ["coconut oil"]


def test_trending_finds_new_words_only():
    now = [row(t) for t in ("any butter cube", "buttercubepls", "do you have butter cube", "wax pls", "wax", "wax wax",
                            "hi", "hi", "hi", "one durian")]
    out = words.trending(now, ["wax"], before=[row("hello there")] * 40)
    assert [(t["term"], t["count"], t["new"]) for t in out] == [("butter cube", 3, True)]
    assert words.trending(now, ["wax"])[0]["new"] is False                     # nothing earlier to compare with
    assert words.trending(now, ["wax", "butter cube"]) == []


def test_tracking_a_word_updates_saved_scans_but_not_the_text(store):
    sid = fill(store, [(5, None, "x")], [("any butter cube", [], "chat"), ("wax pls", ["wax"], "request")])
    store.set_keywords(["Butter  Cube", "butter cube", " "])
    assert store.keywords() == ["butter cube"]
    assert [(r["text"], r["keywords"]) for r in store.q("SELECT * FROM requests")] == [
        ("any butter cube", "butter cube"), ("wax pls", "")]
    assert summary.build(store, [sid])["terms"][0]["term"] == "butter cube"


def test_sellers_can_be_edited_and_stay_edited(tmp_path, monkeypatch):
    monkeypatch.setattr("livescan.store.SELLERS", [("Shop A", "@a"), ("Shop B", "@b"), ("Shop C", "@c")])
    s = Store(tmp_path)
    first = s.q("SELECT * FROM sellers ORDER BY id")[0]
    s.save_seller(first["id"], "New name", "NewHandle", False)
    me = s.save_seller(None, "Me", "", True)
    other = s.save_seller(None, "Me two", "", True)                            # two sellers without an @name
    with pytest.raises(ValueError):
        s.save_seller(None, "Copy", "@newhandle", False)
    s.hide_seller(first["id"])
    assert s.save_seller(None, "Back", "@newhandle", False) == first["id"]
    s.close()
    s = Store(tmp_path)
    assert len(s.q("SELECT 1 FROM sellers")) == 5 and me != other
    s.close()


def scans(store):
    a, b, me = store.save_seller(None, "Ann", "ann", 0), store.save_seller(None, "Bo", "bo", 0), store.save_seller(None, "Me", "me", 1)
    for who, sales in ((a, [(12, 0, "Oil bottle")] * 3), (b, [(8, 0, "Oil bottle"), (4, 1, "Cube")]),
                       (me, [(10, 0, "Oil bottle"), (6, 0, "Oil bottle"), (3, 2, "")])):
        store.set_seller(fill(store, sales), who)


def test_comparison_and_own_profit(store):
    scans(store)
    store.set_paid("oil BOTTLE", 250)
    r = compare.build(store, COSTS)
    assert [(s["name"], s["wins"], s["median"]) for s in r["sellers"]] == [("Ann", 3, 1200), ("Bo", 2, 600), ("Me", 3, 600)]
    assert "Ann gets the best middle price, $12 against $6" in r["short"][0] and "Too few" in " ".join(r["short"])
    (p,) = r["shared"]
    assert p["name"] == "Oil bottle" and [(s["seller"], s["median"]) for s in p["sellers"]] == [("Ann", 1200), ("Bo", 800), ("Me", 800)]
    mine = r["mine"][0]
    assert (mine["wins"], mine["median"], mine["theirs"], mine["their_wins"]) == (2, 800, 1200, 4)
    assert mine["made"] == (940 - 350) + (564 - 350)                           # bid less 6%, $1 other, $2.50 paid
    assert r["made"] == 804 and r["made_wins"] == 2 and r["own_wins"] == 3     # the unnamed sale is left out, not guessed
    assert compare.build(store, None)["made"] is None


def test_nothing_to_compare(store):
    r = compare.build(store, None)
    assert r["sellers"] == [] and r["short"] == [] and not r["own"]


def test_upgrade_from_0_2(tmp_path):
    db = sqlite3.connect(tmp_path / "livescan.db")
    db.executescript("CREATE TABLE sellers(id INTEGER PRIMARY KEY, name TEXT, handle TEXT UNIQUE, notes TEXT DEFAULT '');"
                     "INSERT INTO sellers(name,handle) VALUES('Kept','@kept');"
                     "CREATE TABLE requests(id INTEGER PRIMARY KEY, session_id INTEGER, offset REAL, last_offset REAL, "
                     "text TEXT, conf REAL, keywords TEXT, kind TEXT DEFAULT 'request');"
                     "INSERT INTO requests VALUES(1,2,3,3,'coconutoilpls',.9,'coconut oil','request');")
    db.close()
    s = Store(tmp_path)
    assert s.q("SELECT name,mine,hidden FROM sellers") == [{"name": "Kept", "mine": 0, "hidden": 0}]
    assert s.q("SELECT text,words FROM requests") == [{"text": "coconutoilpls", "words": "coconut oil pls"}]
    s.close()


def test_second_copy_finds_the_first(monkeypatch):
    from livescan import __main__ as m

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ocr": true, "ocr_error": ""}')

        def log_message(self, *a):
            pass

    try:
        srv = HTTPServer(("127.0.0.1", 8765), H)
    except OSError:
        pytest.skip("port 8765 is in use")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert m.already_open() == "http://127.0.0.1:8765/"
    finally:
        srv.shutdown()
        srv.server_close()
    assert m.already_open() is None
