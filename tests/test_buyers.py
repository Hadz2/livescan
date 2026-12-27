"""Repeat buyers and free-shipping break-even. Synthetic lots."""
from livescan import buyers, compare, summary
from livescan.auction import Machine
from livescan.readers import Card

BOX = {"fee": 6, "cost": 1, "pack": 0, "ship": 5, "extra": 0}


def scan(store, sales, mine=False):
    """sales: (price, winner, [leaders])"""
    sid = store.start("live", "x", store.save_seller(None, "Me" if mine else "Ann", "", mine))
    m = Machine(lambda a, what, card=None: store.auction(sid, a))
    for n, (price, name, leaders) in enumerate(sales):
        t = n * 20
        m.observe(t, Card("active", 100, 100, True, 5, str(n), conf=.99, lot_conf=.99))
        for k, who in enumerate(leaders):
            store.reading(sid, t + 0.5 + k / 2, "card_active", 100, f"5s / $1 / {who} is winning / #{n}", .99)
        for late in (3, 3.6):                            # a real banner is read more than once
            m.observe(t + late, Card("win", price * 100, person=name, conf=.99, raw=[
                {"field": "banner0", "text": f"{name}won!", "conf": .97}, {"field": "banner1", "text": f"Winning bid ${price}", "conf": .99}]))
    store.end(sid, len(sales) * 20, "complete")
    return sid


def look(store, *sids, box=None):
    return summary.build(store, list(sids), box=box)["buyers"]


def test_counts_repeat_buyers_and_boxes(store):
    sid = scan(store, [(6, "Lily", ["Bo", "Lily", "Bo", "Lily"]), (6, "Li1y", ["Bo"]), (6, "Ann B", []), (6, "ann  b", []),
                       (6, "Cat", ["Cat"]), (6, "", [])])
    b = look(store, sid, box=BOX)
    assert (b["people"], b["again"], b["known"], b["unread"]) == (3, 2, 5, 1)
    assert b["sizes"][:2] == [["1 item", 1], ["2 items", 2]]
    assert b["ship"]["table"] == [[1, -36], [2, 428], [3, 892], [5, 1820]]       # the example given to the user
    assert b["ship"]["needed"] == 2 and (b["ship"]["paid_off"], b["ship"]["boxes"]) == (2, 3)
    assert b["ship"]["total"] == 428 + 428 - 36
    assert (b["bidders"], b["never_won"]) == (3, 1) and b["lost"][0]["lots"] == 2
    store.review(sid, 1, "label", label="Cube")
    assert [(p["title"], p["bidders"], p["changes"]) for p in look(store, sid)["fought"]] == [("Cube", 2, 3)]
    assert all(p["name"] == "" and p["code"].startswith("W-") for p in b["top"])  # competitor names never leave the store


def test_competitor_buyers_are_not_linked_between_lives_but_mine_are(store):
    a, b = scan(store, [(5, "Lily", [])]), scan(store, [(5, "Lily", [])])
    store.x("UPDATE sessions SET seller_id=NULL WHERE id IN (?,?)", (a, b))
    r = look(store, a, b)
    assert r["people"] == 2 and "two different" in " ".join(r["notes"])
    c, d = scan(store, [(5, "Lily", [])], True), scan(store, [(5, "Lily", []), (5, "Lily", [])], True)
    store.x("UPDATE sessions SET ended_utc=started_utc,started_utc='2020-01-01T00:00:00+00:00' WHERE id=?", (c,))
    store.x("UPDATE sessions SET ended_utc=started_utc WHERE id=?", (c,))
    r = look(store, c, d, box=BOX)
    assert r["people"] == 1 and r["top"][0]["name"] == "Lily" and r["top"][0]["lives"] == 2
    assert r["ship"]["boxes"] == 2                                              # two LIVEs are two boxes


def test_lookalike_names_are_flagged_not_merged(store):
    b = look(store, scan(store, [(5, "squishfan22", []), (5, "squishfan23", [])]))
    assert b["people"] == 2 and b["again"] == 0 and b["alike"] == 1 and "misread" in " ".join(buyers.notes(b))


def test_nothing_to_count(store):
    b = look(store, scan(store, []), box=BOX)
    assert b["people"] == 0 and b["ship"] is None and "can't be counted" in b["short"][0]


def test_never_pays_off(store):
    b = look(store, scan(store, [(1, "Lily", [])]), box={**BOX, "cost": 2})
    assert b["ship"]["needed"] is None and "no box size" in " ".join(b["short"])


def test_saved_page_has_codes_not_names_even_for_mine(store):
    sid = scan(store, [(5, "Lily Rose", []), (5, "Lily Rose", [])], True)
    page = summary.page(store, summary.build(store, [sid])).decode()
    assert "Lily" not in page and "W-" in page


def test_comparison_has_buyers(store):
    scan(store, [(5, "Lily", []), (5, "Lily", []), (5, "Bo", [])])
    (s,) = compare.build(store)["sellers"]
    assert (s["people"], s["again"], s["each"]) == (2, 1, 1.5)


def test_names_as_they_are_really_read():
    assert buyers.leader("5s / $4 / ) Roxie is winning / #559 / Bid$5") == "Roxie"
    assert buyers.leader("6s / $1 / Starting bid / #558") == ""
    assert buyers.winner({"raw_banner": [{"text": "Charlando con Mariawon!", "conf": .99}]}) == "Charlando con Maria"


def test_restarted_scan_of_the_same_live_is_one_live(store):
    a, b, c = (scan(store, [(5, "Lily", [])]) for _ in range(3))
    ann = store.save_seller(None, "Ann", "ann", False)
    for sid, start, end in ((a, "10:00", "10:05"), (b, "10:20", "10:30"), (c, "15:00", "15:10")):
        store.x("UPDATE sessions SET seller_id=?,started_utc=?,ended_utc=? WHERE id=?",
                (ann, f"2026-12-27T{start}:00+00:00", f"2026-12-27T{end}:00+00:00", sid))
    r = look(store, a, b, c, box=BOX)
    assert (r["people"], r["again"], r["ship"]["boxes"]) == (2, 1, 2)


def test_reports_are_saved_once_with_codes_only(store, tmp_path):
    import json
    from types import SimpleNamespace
    from livescan.reports import Reports
    sid = scan(store, [(5, "Lily Rose", ["Bo Peep"]), (5, "Lily Rose", ["Bo Peep"])], True)
    r = Reports(SimpleNamespace(store=store, data=tmp_path, photos=SimpleNamespace(ready=False, busy=lambda: False)))
    r.once()
    folder = tmp_path / "reports" / f"scan-{sid}"
    text = "".join((folder / f).read_text(encoding="utf-8") for f in ("summary.json", "summary.html", "lots.csv"))
    assert "Lily" not in text and "Bo Peep" not in text and "W-" in text
    made = (folder / "summary.json").stat().st_mtime_ns
    r.once()
    assert (folder / "summary.json").stat().st_mtime_ns == made
    store.review(sid, 1, "label", label="Cube")
    r.once()
    assert "Cube" in json.loads((folder / "summary.json").read_text(encoding="utf-8"))["products"][0]["title"]
