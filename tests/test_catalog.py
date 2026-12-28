"""Names read off perfume boxes. The rows are what the text reader really returned for boxes in a real LIVE."""
import pytest

from livescan import catalog, summary
from livescan.readers import KEYWORDS, chat_meaning
from livescan import words

row = lambda t, y=.5, h=.05, x=.5, c=.95: [t, c, x, y, h]


@pytest.mark.parametrize("rows,name", [
    ([row("Holiday", .04, .11), row("SORRENTO", .12), row("GRANNY SMITE ABeLE"), row("CEDARWOOD"), row("DOICE.CABBANA", .6)], "Dolce & Gabbana Light Blue"),
    ([row("Y BURBERRY BUR", .3), row("URBERRY BURBE", .35), row("BURBERRY", .5, .06), row("HER", .55), row("EAU DE TOILETTE", .6)], "Burberry Her EDT"),
    ([row("GUCCI", .4, .07), row("FLORA", .45, .06), row("GOKGIOUS GAROINIA", .5, .02), row("EAU DEPARFUM", .8), row("e30ml", .85)], "Gucci Flora Gorgeous Gardenia EDP 30 ml"),
    ([row("VALENTINO", .4), row("DONNA", .45), row("BORN IN ROMA", .85)], "Valentino Donna Born in Roma"),
    ([row("VALENTINO", .4), row("UOMO", .45), row("BORN IN ROMA", .85)], "Valentino Uomo Born in Roma"),
    ([row("DAISY LOVE", .5), row("MARC JACOBS", .55), row("EAU SO SWEET", .6)], "Marc Jacobs Daisy Love Eau So Sweet"),
    ([row("VERSACE", .5, .08), row("DYLAN TURQUOISE", .57, .04), row("pour femme", .62)], "Versace Dylan Turquoise"),
    ([row("Haul", .09, .08), row("MILLION", .3, .06), row("rabanne", .76, .11)], "Rabanne"),                     # which one isn't readable
])
def test_real_boxes(rows, name):
    n = catalog.name([rows])
    assert catalog.full(n) == name and n["sure"] == (name != "Rabanne")


def test_squishies_and_junk_are_not_perfume():
    for rows in ([row("Slushie"), row("Squishy")], [row("Holiday"), row("Haul")], [row("Free shipping"), row("Get coupon")], []):
        assert catalog.name([rows]) is None


def test_a_run_of_lots_shares_what_most_of_them_showed():
    n = lambda name, kind="", size="": {"name": name, "kind": kind, "size": size, "sure": True}
    got = catalog.settle({1: n("Burberry Her", "EDT", "50 ml"), 2: n("Burberry Her", "EDT"), 3: None, 4: n("Burberry Her", "", "50 ml"),
                          5: n("Prada Paradoxe"), 6: None, 30: n("Burberry Her", "EDP"), 31: n("Burberry Her")})
    assert [catalog.full(got[k]) for k in (1, 2, 3, 4)] == ["Burberry Her EDT 50 ml"] * 4 and not got[3]["sure"]
    assert got[6] is None and catalog.full(got[31]) == "Burberry Her EDP"           # not mixed up with the cheaper one


@pytest.mark.parametrize("text,kind,want", [
    ("Miumiuplz", "request", ["Miu Miu"]), ("Mywayedppls", "request", ["Giorgio Armani My Way"]), ("Gucci florayellowbottleplz", "request", ["Gucci Flora"]),
    ("CH jasmine absolute full size?", "request", ["Carolina Herrera Good Girl Jasmine Absolute"]), ("cosmic kylie jenner", "request", ["Kylie Jenner Cosmic"]),
    ("Doyouhaveparfumsdemarly", "request", ["Parfums de Marly"]), ("Mens", "request", ["Men's scents"]), ("Erosplease", "request", ["Versace Eros"]),
    ("JavonJulianfollowedtheLIVEcreator", "notice", []), ("no more burberry", "unwanted", []), 
    ("hi everyone", "chat", []), ("jumbo pls", "request", ["jumbo"])])
def test_perfume_in_chat(text, kind, want):
    got = chat_meaning(text, words.split(text), KEYWORDS)
    assert got[:2] == (kind, want), got


def test_box_names_group_lots_but_a_typed_name_wins():
    a = lambda label="", printed="", sure=False: {"label": label, "printed": printed, "sure": sure, "vec": None}
    g = summary.group([a(printed="Burberry Her EDT", sure=True), a(printed="Burberry Her EDT", sure=True), a(label="my own name", printed="Burberry Her EDT", sure=True),
                       a(printed="Prada", sure=False), a()])
    assert [(x["name"], len(x["idx"]), x["auto"]) for x in g] == [("Burberry Her EDT", 2, True), ("my own name", 1, False), ("", 1, False), ("", 1, False)]


def test_a_box_read_again_shows_its_new_name(tmp_path):
    import json
    from livescan import names, photos
    from livescan.store import Store
    from test_summary import fill
    s = Store(tmp_path)
    fill(s, [(57, None, ""), (50, None, "")])
    s.x("INSERT INTO looks VALUES(1,1,3,NULL,'[]')")
    s.x("INSERT INTO looks VALUES(1,2,3,NULL,'[]')")
    w = photos.Worker([s], lambda: True)
    assert not names.suggest(s, 1)[1]["printed"] and w.unread(s, [1]) == 2
    text = json.dumps([[row("DAISY LOVE", .5), row("MARC JACOBS", .55), row("EAU SO SWEET", .6)]])
    s.x("INSERT OR REPLACE INTO looks VALUES(1,1,?,NULL,?)", (-photos.VERSION, text))
    for _ in range(2):
        assert names.suggest(s, 1)[1]["printed"] == "Marc Jacobs Daisy Love Eau So Sweet"
    assert w.unread(s, [1]) == 1 and w.unread(s, [9]) == 0 and len(w.todo(s)) == 2
    s.close()


def test_the_scan_list_never_waits_for_names(tmp_path, monkeypatch):
    import threading, time
    from livescan import names
    from livescan.store import Store
    from test_summary import fill
    s, hold = Store(tmp_path), threading.Event()
    fill(s, [(57, None, "")])
    s.x("INSERT INTO looks VALUES(1,1,4,NULL,'[[[\"VERSACE\",0.99,0.5,0.5,0.08],[\"DYLAN TURQUOISE\",0.99,0.5,0.55,0.04]]]')")
    real, calls = names.catalog.name, []
    monkeypatch.setattr(names.catalog, "name", lambda shots: (calls.append(1), hold.wait(10), real(shots))[2])
    names._box.cache_clear()
    t = time.monotonic()
    assert names.glance(s, 1) == ({}, False) and names.glance(s, 1) == ({}, False) and time.monotonic() - t < 1
    hold.set()
    for _ in range(100):
        got, done = names.glance(s, 1)
        if done:
            break
        time.sleep(.05)
    assert done and got[1]["printed"] == "Versace Dylan Turquoise" and len(calls) == 1
    s.close()


def test_names_in_every_scan_come_before_photos(tmp_path, monkeypatch):
    import time
    from livescan import photos
    from livescan.store import Store
    from test_summary import fill
    s, order = Store(tmp_path), []
    fill(s, [(5, None, "")] * 2)
    fill(s, [(6, None, "")] * 2)
    monkeypatch.setattr(photos, "Matcher", lambda: None)
    monkeypatch.setattr(photos, "usual_spots", lambda *a: None)
    monkeypatch.setattr(photos, "scan_background", lambda *a: None)
    monkeypatch.setattr(photos, "read_text", lambda st, sid, q, *a: order.append(("name", sid, q)))
    monkeypatch.setattr(photos, "analyse", lambda m, st, sid, q, *a: (order.append(("photo", sid, q)),
                                                                        st.x("INSERT INTO looks VALUES(?,?,?,NULL,'[]')", (sid, q, photos.VERSION))))
    w = photos.Worker([s], lambda: False, lambda: object())
    w.ready = True
    w.start()
    w.wake.set()
    for _ in range(100):
        if len(order) >= 8:
            break
        time.sleep(.05)
    assert order == [(k, sid, q) for k in ("name", "photo") for sid in (2, 1) for q in (1, 2)]
    w.busy = lambda: True


def test_new_lines_are_read_off_the_box():
    for words, want in [(("ODYSSEY", "MARSHMALLOW"), "Armaf Odyssey Marshmallow"), (("MYKONOS", "CONQUER"), "Mykonos Conquer"),
                        (("CLEAN", "RESERVE", "golden citrus"), "Clean Reserve Golden Citrus"), (("PLEATS PLEASE", "ISSEY MIYAKE"), "Issey Miyake Pleats Please"),
                        (("ROSEWOOD", "BANANA REPUBLIC"), "Banana Republic Rosewood"), (("JIMMY CHOO", "MAN", "ICE"), "Jimmy Choo Man Ice"),
                        (("DAISY", "MARC JACOBS", "EAU SO INTENSE"), "Marc Jacobs Daisy Eau So Intense"), (("OLYMPEA", "FLORA"), "Rabanne Olympea Flora")]:
        got = catalog.name([[[t, .99, .5, .3 + .06 * i, .06] for i, t in enumerate(words)]])
        assert got and got["name"] == want, (words, got)


def test_hard_boxes_between_two_that_match_are_a_guess():
    n = lambda name: {"name": name, "kind": "", "size": "", "sure": True}
    got = catalog.settle({1: n("Rabanne Lady Million"), 2: n("Rabanne"), 3: None, 4: n("Rabanne"), 5: n("Rabanne Lady Million"), 6: n("Rabanne"), 7: n("Prada Paradoxe")})
    assert [got[i]["name"] for i in range(1, 8)] == ["Rabanne Lady Million"] * 5 + ["Rabanne", "Prada Paradoxe"]
    assert [got[i]["sure"] for i in range(1, 6)] == [True, False, False, False, True]


def test_names_file_fits_only_its_own_scan_and_keeps_typed_names(tmp_path):
    import types
    import pytest
    from livescan.server import App
    from livescan.store import Store
    from test_summary import fill
    s = Store(tmp_path)
    sid = fill(s, [(5, None, "Mine"), (6, None, ""), (7, None, "")])
    app = types.SimpleNamespace(store=s)
    good = {"kind": "livescan-names", "started_utc": s.q("SELECT started_utc t FROM sessions")[0]["t"], "names": [[1, "Other"], [2, "Prada Paradoxe"], [9, "Gone"]]}
    assert App.load_names(app, good) == {"sid": sid, "added": 1, "kept": 2}
    assert {a["seq"]: a["label"] for a in s.auctions(sid)} == {1: "Mine", 2: "Prada Paradoxe", 3: ""}
    for bad in ({**good, "started_utc": "x"}, {**good, "kind": ""}, {**good, "names": [[3, "Fine"], ["3", "Bad"]]}):
        with pytest.raises(ValueError):
            App.load_names(app, bad)
    assert s.auctions(sid)[0]["label"] == ""
    s.close()
