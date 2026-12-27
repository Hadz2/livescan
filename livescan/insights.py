"""Deeper patterns across every real scan, for Claude to analyse. Counted from saved readings only.

Each part carries its sample size and an "enough" flag. Nothing here is proof of cause: sellers, products and hours
change together. Dollar figures are winning bids, not money received.
"""
import statistics as st
from collections import Counter, defaultdict
from datetime import datetime, timedelta

import numpy as np

from . import buyers, summary
from . import names as names_
from .readers import money
from .store import CHICAGO

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
PARTS = [("morning, 6 AM to noon", 6, 12), ("afternoon, noon to 5 PM", 12, 17), ("evening, 5 to 9 PM", 17, 21),
         ("late night, 9 PM to 2 AM", 21, 26)]
STEP = 10          # seconds per slice when adding up watched time
CAVEATS = [
    "Winning bids are not paid revenue.", "Different sellers and products sit behind each hour, so a better hour may just be "
    "a better seller. Compare the same seller where possible.", "Only what was on screen while watching is counted.",
    "Chat is linked to a product by timing, not by what the message says.",
    "Buyer gender, age and location are not known and must not be guessed from names or pictures."]


def mid(v):
    return round(st.median(v)) if v else None


def hour_name(h):
    return f"{h % 12 or 12} {'AM' if h % 24 < 12 else 'PM'}"


def rank_link(x, y, least=10):
    """Spearman rank correlation, or None when there is too little to compare."""
    if len(x) < least or len(set(x)) < 3 or len(set(y)) < 3:
        return None

    def ranks(v):
        _, inv, n = np.unique(np.asarray(v, float), return_inverse=True, return_counts=True)
        top = np.cumsum(n)
        return (top - (n - 1) / 2)[inv]
    return round(float(np.corrcoef(ranks(x), ranks(y))[0, 1]), 2)


def _scan(store, sid):
    s = store.q("SELECT s.*,l.name seller,COALESCE(l.mine,0) mine FROM sessions s LEFT JOIN sellers l ON l.id=s.seller_id "
                "WHERE s.id=?", (sid,))[0]
    d = summary.load(store, [sid])
    s["t0"] = datetime.fromisoformat(s["started_utc"])
    s["lots"] = sorted(d["lots"], key=lambda a: a["seq"])
    s["gaps"] = [(g["start"], g["end"] if g["end"] is not None else s["last_offset"]) for g in store.q(
        "SELECT start,end FROM gaps WHERE session_id=?", (sid,))]
    s["viewers"] = [(r["offset"], int(r["value"])) for r in store.q(
        "SELECT offset,value FROM readings WHERE session_id=? AND field='viewers' AND status='ok' ORDER BY offset", (sid,))]
    s["asks"] = d["asks"]
    s["watched"] = d["watched"]
    bought = [int(r["value"]) for r in store.q("SELECT value FROM readings WHERE session_id=? AND field='buyers_cumulative' "
                                               "AND status='ok' ORDER BY offset", (sid,))]
    s["bought"] = [bought[0], bought[-1]] if bought else None
    return s


def _end(a):
    return a["end_offset"] if a["end_offset"] is not None else a["last_offset"]


def times(scans):
    """Watched time, sales and viewers by Chicago clock hour. Recordings are left out: their clock time isn't known."""
    slot = defaultdict(lambda: {"sec": 0, "prices": [], "views": [], "scans": set(), "days": set(), "sellers": set()})

    def put(s, t, fn):
        d = (s["t0"] + timedelta(seconds=t)).astimezone(CHICAGO)
        for k in (("hour", d.hour), ("day", d.weekday()), ("both", (d.weekday(), d.hour))):
            fn(slot[k], d)

    for s in scans:
        if s["mode"] != "live":
            continue
        for t in np.arange(STEP / 2, s["last_offset"], STEP):
            if not any(a <= t < b for a, b in s["gaps"]):
                def add(b, d):
                    b["sec"] += STEP
                    b["scans"].add(s["id"])
                    b["days"].add(d.date())
                    b["sellers"].add(s["seller"] or "Seller not set")
                put(s, float(t), add)
        for a in s["lots"]:
            if a["outcome"] == "win":
                put(s, _end(a), lambda b, d, p=a["final_price"]: b["prices"].append(p))
        for t, v in s["viewers"]:
            put(s, t, lambda b, d, v=v: b["views"].append(v))

    def row(b):
        m = b["sec"] / 60
        v = sum(b["views"]) / len(b["views"]) if b["views"] else None
        per = sum(b["prices"]) / m if m else 0
        return {"minutes": round(m, 1), "scans": len(b["scans"]), "days": len(b["days"]), "sellers": sorted(b["sellers"]),
                "wins": len(b["prices"]), "median": mid(b["prices"]), "viewers": round(v) if v else None,
                "bids_per_minute": round(per), "bids_per_minute_per_100_viewers": round(per / v * 100) if v else None,
                "enough": len(b["days"]) >= 2 and m >= 20 and len(b["prices"]) >= 10}

    hours = [{"hour": hour_name(k), "n": k, **row(b)} for (kind, k), b in sorted(
        ((k, b) for k, b in slot.items() if k[0] == "hour"), key=lambda x: x[0][1]) if b["sec"]]
    days = [{"day": DAYS[k], **row(b)} for (kind, k), b in sorted(
        ((k, b) for k, b in slot.items() if k[0] == "day"), key=lambda x: x[0][1]) if b["sec"]]
    both = [{"day": DAYS[k[0]], "hour": hour_name(k[1]), **row(b)} for (kind, k), b in slot.items()
            if kind == "both" and b["sec"]]
    seen = defaultdict(set)
    for s in scans:
        if s["mode"] == "live":
            d = s["t0"].astimezone(CHICAGO)
            for name, a, b in PARTS:
                if a <= d.hour < b or a <= d.hour + 24 < b:
                    seen[name].add(d.date())
    return {"by_hour": hours, "by_day": days, "by_day_and_hour": both,
            "scan_next": [f"{n} (scanned on {len(seen[n])} day{'s' * (len(seen[n]) != 1)})" for n, _, _ in
                          sorted(PARTS, key=lambda p: len(seen[p[0]])) if len(seen[n]) < 3]}


def drivers(scans, title):
    """What goes along with higher bids. Prices are compared with the usual price of the same product in the same scan."""
    rel, views, chat, place = [], [], [], [[], [], []]
    starts, wars, runs = defaultdict(list), defaultdict(list), defaultdict(list)
    for s in scans:
        won = [a for a in s["lots"] if a["outcome"] == "win"]
        usual = defaultdict(list)
        for a in won:
            usual[title(a)].append(a["final_price"])
        whole = mid([a["final_price"] for a in won])
        last, n = None, 0
        for a in s["lots"]:
            name = title(a)
            n = n + 1 if name and name == last else 1
            last = name
            if a["outcome"] != "win":
                continue
            base = st.median(usual[name]) if name and len(usual[name]) >= 3 else whole
            r = a["final_price"] / base
            near = [v for t, v in s["viewers"] if a["first_offset"] - 15 <= t <= _end(a) + 5]
            length = max(5, _end(a) - a["first_offset"])
            said = sum(a["first_offset"] <= q["offset"] <= _end(a) for q in s["asks"])
            place[min(2, int(3 * _end(a) / max(1, s["last_offset"])))].append(r)
            if near:
                views.append((sum(near) / len(near) / max(1, st.mean(v for _, v in s["viewers"])), r))
            chat.append((said / length, r))
            rel.append(r)
            if a["start_price"] is not None:
                starts[a["start_price"]].append(a["final_price"])
            if name:
                wars[name].append(len(a["timer_resets"]))
                if n <= 6:
                    runs[n].append(r)
    pct = lambda v: round(100 * (st.mean(v) - 1)) if v else None
    return {
        "wins_compared": len(rel),
        "through_the_live": [{"part": p, "wins": len(v), "percent_vs_usual_price": pct(v)}
                             for p, v in zip(("first third", "middle third", "last third"), place)],
        "through_the_live_enough": min(map(len, place)) >= 10,
        "more_viewers_higher_bids": rank_link(*zip(*views)) if views else None, "viewer_lots": len(views),
        "more_chat_higher_bids": rank_link(*zip(*chat)) if chat else None,
        "how_to_read_links": "-1 to 1. Under 0.2 either way is no real link. 30 or more lots before trusting it.",
        "starting_bids": [{"start": money(k), "wins": len(v), "median_final": mid(v)} for k, v in sorted(starts.items())],
        "last_second_wars": sorted(({"product": k, "wins": len(v), "timer_resets_each": round(st.mean(v), 1)}
                                    for k, v in wars.items() if any(v)), key=lambda r: -r["timer_resets_each"])[:15],
        "same_item_in_a_row": [{"time_in_a_row": k, "wins": len(v), "percent_vs_usual_price": pct(v)}
                               for k, v in sorted(runs.items())]}


def shoppers(events):
    """events: one per sale with a readable buyer. Buyers are codes."""
    by = defaultdict(list)
    for e in sorted(events, key=lambda e: e["at"]):
        by[(e["live"], e["buyer"])].append(e)
    spend = sorted((sum(e["price"] for e in v) for v in by.values()), reverse=True)
    total = sum(spend)
    waits, lots_between, first, pairs = [], [], Counter(), Counter()
    for v in by.values():
        waits += [(b["at"] - a["at"]).total_seconds() for a, b in zip(v, v[1:]) if a["scan"] == b["scan"]]
        lots_between += [b["seq"] - a["seq"] for a, b in zip(v, v[1:]) if a["scan"] == b["scan"]]
        names = sorted({e["product"] for e in v if e["product"]})
        pairs.update((a, b) for i, a in enumerate(names) for b in names[i + 1:])
        if len(v) > 1 and v[0]["product"]:
            first[v[0]["product"]] += 1
    top = max(1, round(len(spend) * .1)) if spend else 0
    return {"buyers": len(by), "median_spend": mid(spend), "highest_spend": spend[0] if spend else None,
            "top_tenth_of_buyers": {"buyers": top, "percent_of_bids": round(100 * sum(spend[:top]) / total)} if total else None,
            "minutes_before_buying_again": round(st.median(waits) / 60, 1) if waits else None, "rebuys": len(waits),
            "lots_before_buying_again": mid(lots_between),
            "bought_together": [{"products": list(k), "buyers": n} for k, n in pairs.most_common(15) if n > 1],
            "first_item_of_repeat_buyers": [{"product": k, "buyers": n} for k, n in first.most_common(10)],
            "enough": len(by) >= 20}


def playbook(scans, title):
    out = []
    for s in scans:
        lots = s["lots"]
        names = [title(a) for a in lots]
        run = []
        for n in names:
            if run and run[-1][0] == (n or "?"):
                run[-1][1] += 1
            else:
                run.append([n or "?", 1])
        gap = [b["first_offset"] - _end(a) for a, b in zip(lots, lots[1:]) if 0 <= b["first_offset"] - _end(a) < 300]
        length = [_end(a) - a["first_offset"] for a in lots if _end(a) > a["first_offset"]]
        starts = Counter(a["start_price"] for a in lots if a["start_price"] is not None)
        timer = Counter(a["timer_max"] for a in lots if a["timer_max"])
        earlier = {title(a) for o in scans if o["seller_id"] == s["seller_id"] and s["seller_id"] and o["t0"] < s["t0"]
                   for a in o["lots"]} - {""}
        numbers = [int(a["lot"]) for a in lots if a["lot"] and a["lot"].isdigit()]
        skipped = [n for a, b in zip(numbers, numbers[1:]) if 1 < b - a <= 10 for n in range(a + 1, b)]
        out.append({
            "scan": s["id"], "seller": s["seller"] or "Seller not set", "mine": bool(s["mine"]),
            "started_chicago": s["t0"].astimezone(CHICAGO).strftime("%A %Y-%m-%d %I:%M %p"), "minutes_watched": round(s["watched"], 1),
            "lots": len(lots), "product_order": [f"{n} x{c}" if c > 1 else n for n, c in run][:80],
            "most_repeated": Counter(n for n in names if n).most_common(8),
            "usual_start": money(starts.most_common(1)[0][0]) if starts else None,
            "longest_timer_usually_seen": timer.most_common(1)[0][0] if timer else None,
            "seconds_per_lot": mid(length), "seconds_between_lots": mid(gap),
            "new_since_last_scan": sorted({n for n in names if n} - earlier) if earlier else None,
            "not_seen_this_time": sorted(earlier - set(names)) if earlier else None,
            "people_bought_counter": s["bought"], "possible_missed_lot_numbers": skipped[:60]})
    return out


def talk(scans, title):
    got = defaultdict(lambda: {"seconds": 0, "messages": 0, "kinds": Counter(), "examples": [], "prices": []})
    for s in scans:
        for a in s["lots"]:
            n = title(a)
            if not n:
                continue
            g = got[n]
            g["seconds"] += max(1, _end(a) - a["first_offset"])
            if a["outcome"] == "win":
                g["prices"].append(a["final_price"])
            for q in s["asks"]:
                if a["first_offset"] <= q["offset"] <= _end(a):
                    g["messages"] += 1
                    g["kinds"][q["kind"]] += 1
                    if q["kind"] not in ("chat", "notice", "spam") and len(g["examples"]) < 6:
                        g["examples"].append(q["text"])
    return sorted(({"product": k, "messages": g["messages"], "messages_per_minute": round(g["messages"] / g["seconds"] * 60, 1),
                    "kinds": dict(g["kinds"]), "examples": g["examples"], "median": mid(g["prices"]), "wins": len(g["prices"])}
                   for k, g in got.items() if g["messages"]), key=lambda r: -r["messages_per_minute"])[:40]


def say(out):
    t, d, b = out["times"], out["drivers"], out["buyers"]
    lines = []
    good = [h for h in t["by_hour"] if h["enough"]]
    if len(good) >= 2:
        best = max(good, key=lambda h: h["bids_per_minute"])
        lines.append(f"Most money bid per minute so far: around {best['hour']}, {money(best['bids_per_minute'])} a minute.")
    else:
        lines.append("Not enough different days and hours yet to say when to go live.")
    if t["scan_next"]:
        lines.append("Scan next: " + "; ".join(t["scan_next"]) + ".")
    p = d["through_the_live"]
    if d["through_the_live_enough"] and p[0]["percent_vs_usual_price"] is not None:
        change = p[2]["percent_vs_usual_price"] - p[0]["percent_vs_usual_price"]
        lines.append("Prices stay about level through a LIVE." if abs(change) < 10 else
                     f"Prices {'rise' if change > 0 else 'fall'} about {abs(change)} points from the first third to the last.")
    link = d["more_viewers_higher_bids"]
    if link is not None and d["viewer_lots"] >= 30:
        lines.append("More viewers goes with higher bids." if link >= .2 else "More viewers goes with lower bids." if link <= -.2
                     else "More viewers doesn't go with higher bids.")
    if b["enough"] and b["top_tenth_of_buyers"]:
        lines.append(f"The top {b['top_tenth_of_buyers']['buyers']} buyers made {b['top_tenth_of_buyers']['percent_of_bids']}% of winning bids.")
    return lines


def build(store):
    rows = store.q("SELECT id FROM sessions WHERE mode!='import' AND ended_utc IS NOT NULL ORDER BY started_utc")
    scans = [_scan(store, r["id"]) for r in rows]
    shown = [a for s in scans for a in s["lots"] if a["photo"] or a["label"]]
    names, groups = {}, []
    for n, g in enumerate(summary.group(shown) if shown else [], 1):
        maybe = [] if g["name"] else names_.agree([shown[i] for i in g["idx"]])
        t = g["name"] or (maybe[0]["name"] + " (check)" if maybe else f"Unnamed item {n}")
        lots = [[shown[i]["sid"], shown[i]["seq"]] for i in g["idx"]]
        groups.append({"title": t, "photo": None, "lots": lots})
        names.update({tuple(k): t for k in lots})
    title = lambda a: names.get((a["sid"], a["seq"]), "")
    events, t0 = [], {s["id"]: s["t0"] for s in scans}
    buyers.build(store, [s["id"] for s in scans], [a for s in scans for a in s["lots"]], groups=groups, events=events)
    for e in events:
        e["at"] = t0[e["scan"]] + timedelta(seconds=e.pop("offset"))
        e["product"] = names.get((e["scan"], e["seq"]), "")
    out = {"scans": len(scans), "times": times(scans), "drivers": drivers(scans, title), "buyers": shoppers(events),
           "sellers": playbook(scans, title), "chat_by_product": talk(scans, title), "caveats": CAVEATS}
    out["short"] = say(out)
    out["sales"] = [{**e, "at": e["at"].astimezone(CHICAGO).strftime("%Y-%m-%d %H:%M:%S")} for e in sorted(events, key=lambda e: e["at"])]
    return out
