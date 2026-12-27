"""Seller against seller, and your own LIVEs against theirs."""
import statistics as st

from . import buyers, summary
from .readers import money

FEW = 10        # wins needed before a seller's middle price is worth trusting


def _mid(v):
    return round(st.median(v)) if v else None


def build(store, costs=None):
    rows = store.q("SELECT s.id,s.seller_id,l.name,COALESCE(l.mine,0) mine FROM sessions s LEFT JOIN sellers l "
                   "ON l.id=s.seller_id WHERE s.mode!='import' ORDER BY s.id")
    who = {r["id"]: r for r in rows}
    sellers, lots = {}, []
    for r in rows:
        d = summary.load(store, [r["id"]])
        s = sellers.setdefault(r["seller_id"], {
            "name": r["name"] or "Seller not set", "mine": bool(r["mine"]), "scans": 0, "watched": 0.0, "prices": [],
            "viewers": [], "sids": [], "lots": [], "free": 0, "ship_known": 0, "asks": {}})
        s["scans"] += 1
        s["watched"] += d["watched"]
        s["viewers"] += d["viewers"]
        for a in d["lots"]:
            if a["outcome"] == "win":
                s["prices"].append(a["final_price"])
                s["free"] += a["shipping"] == "free"
                s["ship_known"] += a["shipping"] is not None
        s["sids"].append(r["id"])
        s["lots"] += d["lots"]
        for q in d["asks"]:
            for k in filter(None, (q["keywords"] or "").split("|")):
                s["asks"][k] = s["asks"].get(k, 0) + 1
        lots += d["lots"]
    table = []
    for s in sellers.values():
        p, top = s.pop("prices"), max(s["asks"], key=s["asks"].get, default="")
        v = s.pop("viewers")
        s.update({k: b for k, b in buyers.build(store, s["sids"], s["lots"]).items() if k in ("people", "again", "known")})
        table.append({"name": s["name"], "mine": s["mine"], "scans": s["scans"], "watched": round(s["watched"], 1),
                      "wins": len(p), "median": _mid(p), "low": min(p, default=None), "high": max(p, default=None),
                      "per_hour": round(len(p) / s["watched"] * 60) if s["watched"] >= 5 else None,
                      "viewers": round(sum(v) / len(v)) if v else None, "free": s["free"], "ship_known": s["ship_known"],
                      "people": s["people"], "again": s["again"],
                      "each": round(s["known"] / s["people"], 2) if s["people"] else None,
                      "asked": f"{top} ({s['asks'][top]})" if top else "", "few": len(p) < FEW})
    table.sort(key=lambda r: (r["median"] is None, -(r["median"] or 0)))

    shown = [a for a in lots if a["photo"] or a["label"]]
    paid = {c["name"]: c["cents"] for c in store.q("SELECT name,cents FROM paid")}
    shared, mine = [], []
    for g in summary.group(shown):
        members = [shown[i] for i in g["idx"]]
        by = {}
        for a in members:
            if a["outcome"] == "win":
                by.setdefault(who[a["sid"]]["seller_id"], []).append(a["final_price"])
        lead = next((a["photo"] for a in members if a["photo"]), None)
        item = {"name": g["name"], "title": g["name"] or "Unnamed item, lots " + ", ".join(
            [a["lot"] or "?" for a in members][:3]), "photo": lead, "guessed": len(g["guessed"])}
        if len(by) > 1:
            cells = sorted(({"seller": sellers[k]["name"], "mine": sellers[k]["mine"], "wins": len(v), "median": _mid(v)}
                            for k, v in by.items()), key=lambda c: -c["median"])
            shared.append({**item, "sellers": cells, "wins": sum(c["wins"] for c in cells)})
        own = [p for k, v in by.items() if sellers[k]["mine"] for p in v]
        if any(who[a["sid"]]["mine"] for a in members):
            theirs = [p for k, v in by.items() if not sellers[k]["mine"] for p in v]
            cost = paid.get(g["name"].lower()) if g["name"] else None
            made = None
            if costs and cost is not None:
                made = sum(round(p * (1 - costs["fee"] / 100) - (costs["other"] + costs["ship"]) * 100 - cost) for p in own)
            mine.append({**item, "wins": len(own), "median": _mid(own), "theirs": _mid(theirs), "their_wins": len(theirs),
                         "paid": cost, "made": made, "total": sum(own)})
    shared.sort(key=lambda p: -p["wins"])
    mine.sort(key=lambda p: (-(p["made"] if p["made"] is not None else -10 ** 9), -p["total"]))

    say, named = [], [r for r in table if r["name"] != "Seller not set" and r["wins"]]
    if len(named) > 1:
        a, b = named[0], named[1]
        if a["median"] == b["median"]:
            say.append(f"{a['name']} and {b['name']} are tied for the best middle price at {money(a['median'])}.")
        else:
            say.append(f"{a['name']} gets the best middle price, {money(a['median'])} against {money(b['median'])} for {b['name']}.")
        fast = [r for r in named if r["per_hour"] is not None]
        if len(fast) > 1:
            f = max(fast, key=lambda r: r["per_hour"])
            if sum(r["per_hour"] == f["per_hour"] for r in fast) == 1:
                say.append(f"{f['name']} sells fastest, about {f['per_hour']} an hour while watched.")
        thin = [r["name"] for r in named if r["few"]]
        if thin:
            say.append(f"Too few sales to trust yet: {', '.join(thin)}. Aim for {FEW} or more each.")
        say.append("Sellers may be selling different things, so the product table below is the fairer comparison.")
    counted = [p for p in mine if p["made"] is not None]
    own_wins = sum(p["wins"] for p in mine)
    return {"sellers": table, "short": say, "shared": shared[:40], "mine": mine[:60], "own": any(r["mine"] for r in rows),
            "own_wins": sum(r["wins"] for r in table if r["mine"]),
            "made": sum(p["made"] for p in counted) if counted else None,
            "made_wins": sum(p["wins"] for p in counted), "listed_wins": own_wins, "costs_set": costs is not None}
