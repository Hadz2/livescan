"""Repeat buyers, who was bidding, and how many items one person must win before free shipping pays off.

Names come from the winning banner and the "is winning" line. A competitor's buyers are only matched inside one LIVE
and only ever shown as codes. Your own buyers are matched across your LIVEs and shown by name on this PC.
"""
import hashlib
import json
import re
import statistics as st
from datetime import datetime
from difflib import SequenceMatcher

SAME_LOOK = str.maketrans("01i", "oll")       # letters OCR mixes up


SAME_LIVE = 30 * 60     # a new scan of the same seller this soon after the last one is the same LIVE


def lives(rows):
    """Scan id to LIVE id. When the phone drops and you start again, both scans are one LIVE."""
    out, last = {}, {}
    for r in sorted(rows, key=lambda r: r["started_utc"]):
        start = datetime.fromisoformat(r["started_utc"])
        prev = last.get(r["seller_id"]) if r["seller_id"] else None
        out[r["id"]] = prev[0] if prev and (start - prev[1]).total_seconds() <= SAME_LIVE else r["id"]
        if r["seller_id"]:
            last[r["seller_id"]] = (out[r["id"]], datetime.fromisoformat(r["ended_utc"] or r["started_utc"]))
    return out


def fold(name):
    return re.sub(r"[\W_]+", "", name or "").lower().translate(SAME_LOOK)


def winner(a):
    """The name on the winning banner, or "" if it wasn't clearly readable."""
    for r in a["raw_banner"]:
        m = re.match(r"(.*?)\s*won!?$", r["text"], re.I)
        if m and r["conf"] >= 0.8 and len(fold(m[1])) >= 2:
            return m[1].strip(" !|()[]")
    return ""


def leader(raw):
    for part in (raw or "").split(" / "):
        m = re.match(r"(.*?)\s*is\s*win+ing$", part, re.I)
        if m and len(fold(m[1])) >= 2:
            return m[1].strip(" !|()[]")
    return ""


def boxes_profit(total, n, c):
    """Cents left from one box holding n items: bids less fee, items, packing and postage."""
    return round(total * (1 - c["fee"] / 100) - 100 * (n * c["cost"] + c["pack"] + c["ship"] + c["extra"] * (n - 1)))


def build(store, sids, lots, costs=None, groups=None, events=None):
    """events, if given, collects one row per sale with a readable buyer. lots: from summary.load. groups: [{"title", "photo", "lots": [[sid, seq]]}] to name what people bid on."""
    info = {r["id"]: r for r in store.q("SELECT s.id,s.salt,s.seller_id,s.started_utc,s.ended_utc,COALESCE(l.mine,0) mine FROM sessions s "
                                        "LEFT JOIN sellers l ON l.id=s.seller_id WHERE s.mode!='import'")}
    live = lives([info[s] for s in sids])
    title = {tuple(k): g["title"] for g in groups or [] for k in g["lots"]}
    people, boxes, unread, wins = {}, {}, 0, 0
    fights, bidders = {}, {}

    def who(sid, name):
        return ("me" if info[sid]["mine"] else live[sid], fold(name))

    def code(sid, name):
        return "W-" + hashlib.sha256((info[sid]["salt"] + name).encode()).hexdigest()[:6]

    led = {}
    for sid in sids:
        led[sid] = [(r["offset"], leader(r["raw"])) for r in store.q(
            "SELECT offset,raw FROM readings WHERE session_id=? AND field='card_active' AND status='ok' ORDER BY offset", (sid,))]
    at = dict.fromkeys(sids, 0)
    for a in lots:
        sid, key = a["sid"], (a["sid"], a["seq"])
        name, mine = winner(a), bool(info[a["sid"]]["mine"])
        end = a["end_offset"] if a["end_offset"] is not None else a["last_offset"]
        rows, i = led[sid], at[sid]
        while i < len(rows) and rows[i][0] < a["first_offset"] - 0.01:
            i += 1
        seen, changes, last = set(), 0, None
        while i < len(rows) and rows[i][0] <= end + 0.01:
            if rows[i][1]:
                k = who(sid, rows[i][1])
                changes += last is not None and k != last
                last = k
                seen.add(k)
                b = bidders.setdefault(k, {"code": code(sid, rows[i][1]), "name": rows[i][1] if mine else "", "lots": set()})
                b["lots"].add(key)
            i += 1
        at[sid] = i
        if a["outcome"] == "win":
            wins += 1
            if not name:
                unread += 1
            else:
                k = who(sid, name)
                changes += last is not None and k != last
                seen.add(k)
                p = people.setdefault(k, {"code": a["winner_tag"] or code(sid, name), "name": name if mine else "",
                                          "wins": 0, "total": 0, "lives": set(), "items": []})
                p["wins"] += 1
                if events is not None:
                    events.append({"scan": sid, "seq": a["seq"], "live": live[sid] if not mine else "mine", "buyer": p["code"],
                                   "price": a["final_price"], "offset": end})
                p["total"] += a["final_price"]
                p["lives"].add(live[sid])
                p["items"].append(title.get(key) or (f"Lot {a['lot']}" if a["lot"] else "Lot unknown"))
                box = boxes.setdefault((live[sid], k), [0, 0])
                box[0] += 1
                box[1] += a["final_price"]
        if seen:
            fights[key] = (len(seen), changes)

    n = len(people)
    known = sum(p["wins"] for p in people.values())
    sizes = [p["wins"] for p in people.values()]
    again = [w for w in sizes if w > 1]
    keys = sorted(people, key=str)[:600]
    alike = sum(1 for i, x in enumerate(keys) for y in keys[i + 1:]
                if x[0] == y[0] and min(len(x[1]), len(y[1])) >= 5 and SequenceMatcher(None, x[1], y[1]).ratio() >= 0.88)

    per = {}
    for g in groups or []:
        f = [fights[tuple(k)] for k in g["lots"] if tuple(k) in fights]
        if f:
            per[g["title"]] = {"title": g["title"], "photo": g["photo"], "lots": len(f),
                               "bidders": round(sum(x[0] for x in f) / len(f), 1), "changes": round(sum(x[1] for x in f) / len(f), 1)}
    lost = [b for k, b in bidders.items() if k not in people and len(b["lots"]) > 1]

    ship = None
    if costs and known:
        price = st.median(a["final_price"] for a in lots if a["outcome"] == "win")
        each = [boxes_profit(t, c, costs) for c, t in boxes.values()]
        ship = {**costs, "price": round(price), "boxes": len(boxes), "paid_off": sum(x >= 0 for x in each),
                "total": sum(each), "needed": next((k for k in range(1, 51) if boxes_profit(price * k, k, costs) >= 0), None),
                "table": [[k, boxes_profit(price * k, k, costs)] for k in (1, 2, 3, 5)]}
    top = sorted(people.values(), key=lambda p: (-p["wins"], -p["total"]))[:25]
    return {
        "people": n, "wins": wins, "known": known, "unread": unread, "again": len(again),
        "again_wins": sum(again), "average": round(known / n, 2) if n else None,
        "sizes": [["1 item", sizes.count(1)], ["2 items", sizes.count(2)], ["3 or 4", sum(3 <= w <= 4 for w in sizes)],
                  ["5 or more", sum(w >= 5 for w in sizes)]],
        "top": [{**p, "lives": len(p["lives"]), "items": p["items"][:12]} for p in top],
        "alike": alike, "apart": len({k[0] for k in people}) > 1, "few": n < 20, "ship": ship,
        "fought": sorted(per.values(), key=lambda p: (-p["bidders"], -p["changes"]))[:12],
        "bidders": len(bidders), "never_won": sum(k not in people for k in bidders),
        "lost": [{"code": b["code"], "name": b["name"], "lots": len(b["lots"])}
                 for b in sorted(lost, key=lambda b: -len(b["lots"]))[:10]]}


def say(b):
    """The short version, in plain words."""
    if not b["people"]:
        return ["No readable winner names yet, so buyers can't be counted."]
    s = lambda k, w: f"{k} {w}{'s' * (k != 1)}"
    people = lambda k: "1 person" if k == 1 else f"{k} people"
    out = [f"{people(b['people'])} won {s(b['known'], 'item')}, {b['average']:g} each on average."]
    if b["again"]:
        out.append(f"{people(b['again'])} won more than once ({round(100 * b['again'] / b['people'])}% of buyers). "
                   f"They took {b['again_wins']} of the {b['known']} items.")
    else:
        out.append("Nobody won more than once while you were watching.")
    if b["ship"]:
        need = b["ship"]["needed"]
        out.append("With your numbers, no box size up to 50 items pays off at this price." if need is None else
                   "With your numbers, even a single item covers its postage at the usual price." if need == 1 else
                   f"With your numbers, someone has to win {need} items at the usual price before free shipping pays off.")
        out.append(f"{b['ship']['paid_off']} of {b['ship']['boxes']} buyers' boxes would have made money.")
    return out


def notes(b):
    out = []
    if b["few"] and b["people"]:
        out.append("Fewer than 20 buyers, so treat this as an early sign.")
    out.append("Only counts wins while you were watching, so real repeat buying is probably higher.")
    if b["apart"]:
        out.append("Someone who bought in two different competitor LIVEs counts as two people.")
    if b["unread"]:
        out.append(f"{b['unread']} win{'s' * (b['unread'] != 1)} had no readable name and {'are' if b['unread'] != 1 else 'is'} left out.")
    if b["alike"]:
        out.append(f"{b['alike']} pair{'s' * (b['alike'] != 1)} of names look almost the same. They're counted as different "
                   "people but could be one person misread.")
    return out
