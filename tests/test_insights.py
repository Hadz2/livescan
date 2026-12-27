"""Patterns across scans, on synthetic scans with known answers."""
import json

from test_buyers import scan

from livescan import insights


def when(store, sid, utc, secs, label=None):
    store.x("UPDATE sessions SET started_utc=?,ended_utc=?,last_offset=? WHERE id=?", (utc, utc, secs, sid))
    if label:
        for a in store.auctions(sid):
            store.review(sid, a["seq"], "label", label=label(a["seq"]))


def test_times_use_chicago_and_skip_paused_time(store):
    a = scan(store, [(6, "Al", [])] * 12)
    when(store, a, "2026-12-28T01:00:00+00:00", 1200)                 # Sunday 7 PM in Chicago
    store.x("DELETE FROM gaps")
    store.x("INSERT INTO gaps(session_id,start,end,reason) VALUES(?,600,1200,'lost')", (a,))
    t = insights.build(store)["times"]
    (h,), (d,) = t["by_hour"], t["by_day"]
    assert (h["hour"], d["day"], h["minutes"], h["wins"]) == ("7 PM", "Sunday", 10, 12)
    assert h["bids_per_minute"] == 720 and not h["enough"]
    assert not any("evening" in x and "3 day" in x for x in t["scan_next"]) and len(t["scan_next"]) == 4


def test_no_best_time_from_one_scan(store):
    when(store, scan(store, [(6, "Al", [])] * 12), "2026-12-28T01:00:00+00:00", 1800)
    assert "Not enough" in insights.build(store)["short"][0]


def test_best_hour_needs_two_days_each(store):
    for day in (20, 21):
        for hour, price in ((1, 5), (18, 12)):
            sid = scan(store, [(price, "Al", [])] * 10)
            when(store, sid, f"2026-12-{day}T{hour:02}:00:00+00:00", 1200)
            store.x("DELETE FROM gaps")
    assert "around 12 PM" in insights.build(store)["short"][0]


def test_buyer_habits(store):
    sid = scan(store, [(5, "Al", []), (7, "Bo", []), (9, "Al", []), (5, "Cy", []), (3, "Bo", [])])
    when(store, sid, "2026-12-28T01:00:00+00:00", 100, lambda n: {1: "Duck", 2: "Duck", 3: "Cube", 4: "Duck", 5: "Cube"}[n])
    out = insights.build(store)
    b = out["buyers"]
    assert (b["buyers"], b["median_spend"], b["highest_spend"], b["rebuys"]) == (3, 1000, 1400, 2)
    assert b["bought_together"] == [{"products": ["Cube", "Duck"], "buyers": 2}]
    assert b["first_item_of_repeat_buyers"] == [{"product": "Duck", "buyers": 2}] and not b["enough"]
    text = json.dumps(out)
    assert '"Al"' not in text and '"Bo"' not in text and "W-" in text


def test_price_fall_missed_lots_and_repeats(store):
    sid = scan(store, [(12, "a1", [])] * 10 + [(9, "b1", [])] * 10 + [(6, "c1", [])] * 10)
    when(store, sid, "2026-12-28T01:00:00+00:00", 600, lambda n: "Duck")
    store.x("UPDATE auctions SET lot='33' WHERE seq=30")
    out = insights.build(store)
    p = [x["percent_vs_usual_price"] for x in out["drivers"]["through_the_live"]]
    assert p[0] > p[1] > p[2] and any("fall" in x for x in out["short"])
    (s,) = out["sellers"]
    assert s["possible_missed_lot_numbers"] == [29, 30, 31, 32] and s["product_order"] == ["Duck x30"]


def test_link_strength():
    assert insights.rank_link(range(12), range(12)) == 1
    assert insights.rank_link(range(12), [-x for x in range(12)]) == -1
    assert insights.rank_link(range(5), range(5)) is None and insights.rank_link([1] * 12, range(12)) is None


def test_empty(store):
    out = insights.build(store)
    assert out["scans"] == 0 and json.dumps(out)
