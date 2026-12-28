"""Plain-English summary of one LIVE or of every scan. Everything here is counted from saved readings."""
import base64
import html
import json
import re
import statistics as st

import cv2
import numpy as np

from . import accuracy, buyers, catalog, names, words
from .readers import money

ALIKE = 0.85          # same squishy scored 0.87-0.91 in real frames, different ones 0.69-0.78
ALIKE_CENTRED = 0.50  # with enough lots, ignore what every photo of this seller has in common
WANTS = ("request", "restock")                          # the only messages that count as someone wanting a product
KIND_NAMES = {"restock": "Asking for a restock or more", "price": "About price", "quality": "Problems or quality",
              "shipping": "About shipping", "unwanted": "What people said they don't want", "alternative": "Asking for something different",
              "question": "Other questions"}
SET_ASIDE = ("rejected", "duplicate", "giveaway")        # never part of sales, products or buyers


def _similar(lots):
    """Lot-by-lot likeness, using up to three photos of each. -1 where there is no photo."""
    n = len(lots)
    raw, cen = np.full((n, n), -1.0), np.full((n, n), 1.0)
    have = [i for i in range(n) if lots[i]["vec"] is not None]
    if not have:
        return raw, cen
    v = np.stack([lots[i]["vec"][[0, 1 % len(lots[i]["vec"]), 2 % len(lots[i]["vec"])]] for i in have])     # (lots, 3, 512)

    def compare(x):
        k = len(x)
        flat = x.reshape(-1, 512)
        m = (flat @ flat.T).reshape(k, 3, k, 3)
        return (m.max(3).mean(1) + m.max(1).mean(2)) / 2

    at = np.ix_(have, have)
    raw[at] = compare(v)
    if len(have) >= 6:
        c = v - v.mean((0, 1))
        cen[at] = compare(c / (np.linalg.norm(c, axis=2, keepdims=True) + 1e-9))
    return raw, cen


MOST_PHOTOS = 1500    # newest lots matched by photo. Older ones still match by name


def group(lots):
    """Same typed name = same product. Unnamed lots join only if they look like every photo in the group."""
    if len(lots) > MOST_PHOTOS:
        lots = [{**a, "vec": None} for a in lots[:-MOST_PHOTOS]] + lots[-MOST_PHOTOS:]
    raw, cen = _similar(lots)
    # A name typed by the user comes first, then one clearly printed on the box.
    label = [a["label"].strip() or (a.get("printed", "") if a.get("sure") else "") for a in lots]
    groups = {}
    for i, n in enumerate(label):
        if n:
            groups.setdefault(n.lower(), []).append(i)
    out = [{"name": next((lots[i]["label"].strip() for i in m if lots[i]["label"].strip()), label[m[0]]), "idx": list(m), "guessed": [],
            "auto": not any(lots[i]["label"].strip() for i in m)} for m in groups.values()]
    loose = [i for i, n in enumerate(label) if not n]

    def ok(i, m):
        mine, theirs = set(_words(lots[i].get("printed", ""))), set(_words(label[m[0]]))
        if mine and theirs and not mine & theirs:                 # the box says something else, however alike they look
            return False
        return raw[i, m].min() >= ALIKE and cen[i, m].min() >= ALIKE_CENTRED
    for i in loose:
        fits = [(raw[i, [j for j in g["idx"] if j not in g["guessed"]] or g["idx"]].mean(), g)
                for g in out if ok(i, g["idx"])]
        if fits:
            g = max(fits, key=lambda f: f[0])[1]
            g["idx"].append(i)
            g["guessed"].append(i)
        else:
            out.append({"name": "", "idx": [i], "guessed": [], "auto": False})
    return out


def ceiling(price, c):
    """Most you could pay per item, landed: bid less fee, other costs, your postage and target."""
    return round(price * (1 - c["fee"] / 100) - (c["other"] + c["ship"] + c["target"]) * 100)


def _words(s):
    return "".join(ch if ch.isalnum() else " " for ch in s.lower()).split()


def load(store, sids, wait=True):
    """Everything saved for these scans: lots with photos, viewer counts and chat. wait=False: use the names worked out so far."""
    named = True
    lots, minutes, gaps, viewers, asks = [], 0.0, 0.0, [], []
    for sid in sids:
        s = store.q("SELECT * FROM sessions WHERE id=?", (sid,))[0]
        minutes += s["last_offset"] / 60
        gaps += store.q("SELECT COALESCE(SUM(COALESCE(end,?)-start),0) g FROM gaps WHERE session_id=?",
                        (s["last_offset"], sid))[0]["g"] / 60
        ph = {p["seq"]: p for p in store.q("SELECT p.*,l.score FROM photos p LEFT JOIN looks l ON l.session_id=p.session_id "
                                           "AND l.seq=p.seq WHERE p.session_id=?", (sid,))}
        hints, done = (names.suggest(store, sid), True) if wait else names.glance(store, sid)
        named = named and done
        for a in reversed(store.auctions(sid)):
            p = ph.get(a["seq"])
            a["sid"], a["vec"] = sid, np.frombuffer(p["vec"], np.float32).reshape(-1, 512) if p and p["vec"] else None
            a["photo"], a["full"] = (p and p["best"]) or a["product_img"], (p and p["source"]) or a["product_img"]
            a["score"] = (p and p["score"]) or 0.0
            a.update(hints.get(a["seq"], {"heard": "", "printed": "", "sure": False, "said": [], "ai": False}))
            lots.append(a)
        viewers += [int(r["value"]) for r in store.q(
            "SELECT value FROM readings WHERE session_id=? AND field='viewers' AND status='ok'", (sid,))]
        asks += store.q("SELECT session_id,offset,text,keywords,kind,words,avoid FROM requests WHERE session_id=? ORDER BY id", (sid,))
    return {"named": named, "lots": [a for a in lots if a["outcome"] not in SET_ASIDE], "aside": [a for a in lots if a["outcome"] in SET_ASIDE], "watched": max(0.0, minutes - gaps), "gaps": gaps,
            "viewers": viewers, "asks": asks}


REASONS = [("next lot appeared", "The next lot started before a banner was seen"), ("auction card disappeared", "The card disappeared without a result"),
           ("session stopped", "The scan ended during the auction"), ("app stopped", "LiveScan closed during the auction"),
           ("capture interrupted", "The picture was lost during the auction"), ("countdown started over", "No bids seen, then the countdown started over"),
           ("winning banner seen without", "The banner was seen but not its bidding"), ("could be a repeat", "It may be the sale before it, seen again"),
           ("low-confidence", "The banner was hard to read"), ("only one reading", "The price was read only once"),
           ("banner readings disagree", "The banner was read with different prices"), ("banner later read", "The banner was read with different prices"),
           ("suspicious jump", "The price jumped far above the last bid"), ("winning price", "The price was below the last bid")]


def quality(store, sids, data):
    """How much of the LIVE was captured, and how sure each part is. This is coverage, not accuracy."""
    lots, aside = data["lots"], data["aside"]
    wins = [a for a in lots if a["outcome"] == "win"]
    held = [a for a in lots if a["outcome"] not in ("win", "no_sale", "opening", "bidding", "close_pending")]
    marks = ",".join("?" * len(sids))
    lost = {}
    for r in store.q(f"SELECT g.reason,COALESCE(g.end,s.last_offset)-g.start n,g.start,g.end,s.last_offset z FROM gaps g JOIN sessions s "
                     f"ON s.id=g.session_id WHERE g.session_id IN ({marks})", tuple(sids)):
        x = lost.setdefault(r["reason"], [0.0, 0, None])
        x[0], x[1] = x[0] + r["n"], x[1] + 1
        if len(sids) == 1 and (r["end"] is None or r["end"] >= r["z"] - 2) and r["n"] > 120:
            x[2] = r["start"]
    extra = {r["field"]: r["n"] for r in store.q(
        f"SELECT field,SUM(CAST(value AS REAL)) n FROM readings WHERE field IN ('missed_frames','merged_frames') AND session_id IN ({marks}) GROUP BY field", tuple(sids))}
    width = store.q(f"SELECT MIN(CAST(value AS INTEGER)) w FROM readings WHERE field='phone_width' AND session_id IN ({marks})", tuple(sids))[0]["w"]
    why = {}
    for a in held:
        f = next((text for start, text in REASONS for x in a["flags"] if x.startswith(start)), "No clear result")
        why[f] = why.get(f, 0) + 1
    skipped = 0                    # numbers jumped over while the picture was fine or not. Sellers can skip some too
    for sid in sids:
        nums = [int(a["lot"]) for a in lots if a["sid"] == sid and a["lot"] and a["lot"].isdigit()]
        for x, y in zip(nums, nums[1:]):
            if 1 < y - x <= 20:
                skipped += y - x - 1
    total = data["watched"] + data["gaps"]
    looked = [a for a in wins if a["reads"]]
    of = lambda n, d: [n, d]
    return {
        "merged_frames": int(extra.get("merged_frames", 0)), "watched": round(data["watched"], 1), "length": round(total, 1), "missed_frames": int(extra["missed_frames"]) if "missed_frames" in extra else None,
        "phone_width": width, "records": len(lots) + len(aside), "confirmed": len(wins), "probable": sum(a["outcome"] == "probable" for a in lots),
        "unresolved": sum(a["outcome"] != "probable" for a in held), "unsold": sum(a["outcome"] == "no_sale" for a in lots),
        "giveaway": sum(a["outcome"] == "giveaway" for a in aside), "duplicate": sum(a["outcome"] == "duplicate" for a in aside),
        "invalid": sum(a["outcome"] == "rejected" for a in aside), "skipped_numbers": skipped,
        "by_hand": sum(bool(a["reviewed"]) for a in wins),
        "price_twice": of(sum(sum(r["price"] == a["win_price"] for r in a["reads"]) > 1 for a in looked), len(looked)),
        "buyer": of(sum(bool(a["winner_tag"]) for a in wins), len(wins)), "buyer_doubt": sum("buyer" in a["doubts"] for a in wins),
        "photo": of(sum(bool(a["photo"]) for a in wins), len(wins)), "product_doubt": sum("product" in a["doubts"] for a in wins),
        "named": of(sum(bool(a["label"]) for a in wins), len(wins)), "lot_number": of(sum(bool(a["lot"]) for a in wins), len(wins)),
        "lost": sorted(([k, *v] for k, v in lost.items() if v[0] >= 5), key=lambda v: -v[1]),
        "why": sorted(why.items(), key=lambda w: -w[1]), "tested": accuracy.latest(store.root)}


def build(store, sids, costs=None, title="", box=None, wait=True):
    data, notes = load(store, sids, wait), []
    lots, watched, gaps, viewers, asks = (data[k] for k in ("lots", "watched", "gaps", "viewers", "asks"))
    wins = [a for a in lots if a["outcome"] == "win"]
    prices = [a["final_price"] for a in wins]
    mid = st.median(prices) if prices else None

    products = []
    shown = [a for a in lots if a["photo"] or a["label"]]
    for g in group(shown):
        members = [shown[i] for i in g["idx"]]
        won = [a["final_price"] for a in members if a["outcome"] == "win"]
        clear = sorted((a for a in members if a["photo"]), key=lambda a: -a["score"])      # clearest picture first
        lead = clear[0] if clear else members[0]
        products.append({
            "name": g["name"], "auto": g["auto"], "maybe": [] if g["name"] else names.agree(members), "photo": lead["photo"], "lots": [[a["sid"], a["seq"]] for a in members],
            "photos": [a["photo"] for a in clear][:8], "full": [a["full"] for a in clear][:8], "guessed": len(g["guessed"]),
            "seen": len(members), "wins": len(won), "median": st.median(won) if won else None,
            "low": min(won) if won else None, "high": max(won) if won else None, "total": sum(won),
            "lot_numbers": [a["lot"] or "?" for a in members][:12]})
    products.sort(key=lambda p: (-(p["median"] or 0), -p["wins"], -(p["high"] or 0)))
    for n, p in enumerate(products, 1):
        p["title"] = p["name"] or (p["maybe"][0]["name"] + " (check)" if p["maybe"] else f"Unnamed item {n}")

    who = buyers.build(store, sids, lots, box, products)
    who["short"], who["notes"] = buyers.say(who), buyers.notes(who)

    # ---- what people asked for, by distinct message
    terms = {}
    for q in asks:
        if q["kind"] not in WANTS:
            continue
        for k in filter(None, (q["keywords"] or "").split("|")):
            t = terms.setdefault(k, {"term": k, "count": 0, "examples": [], "different": set()})
            t["count"] += 1
            t["different"].add(re.sub(r"\W", "", q["text"]).lower())
            if len(t["examples"]) < 3:
                t["examples"].append(q["text"])
    for t in terms.values():
        t["different"] = len(t["different"])
        hit = [p for p in products if p["name"] and set(_words(t["term"])) <= set(_words(p["name"]))]
        t["sold_as"] = [p["name"] for p in hit]
        for p in hit:
            p["asked"] = p.get("asked", 0) + t["count"]
    terms = sorted(terms.values(), key=lambda t: -t["count"])
    avoid = {}
    for q in asks:
        for k in filter(None, (q["avoid"] or "").split("|")):
            avoid[k] = avoid.get(k, 0) + 1
    marks = ",".join("?" * len(sids))
    before = store.q(f"SELECT r.text,r.words FROM requests r JOIN sessions s ON s.id=r.session_id WHERE s.mode!='import' "
                     f"AND r.words IS NOT NULL AND r.kind NOT IN ('notice','spam','unwanted') AND r.session_id NOT IN ({marks}) ORDER BY r.id DESC LIMIT 20000", tuple(sids))
    trend = words.trending([q for q in asks if q["words"] and q["kind"] not in ("notice", "spam", "unwanted")], [*store.keywords(), *catalog.NAMES], before)
    other = [q["text"] for q in asks if q["kind"] == "request" and not q["keywords"]][-15:]
    kinds = {k: [q["text"] for q in asks if q["kind"] == k][-8:] for k in KIND_NAMES}

    # ---- buy / watch / skip
    buy, watch, skip = [], [], []
    for p in products:
        asked = p.get("asked", 0)
        why = f"{p['wins']} sold, middle price {money(round(p['median']))}" if p["wins"] else "no confirmed win"
        if asked:
            why += f", asked for in {asked} message{'s' * (asked != 1)}"
        row = {"title": p["title"], "photo": p["photo"], "why": why, "strong": p["wins"] >= 5}
        if p["wins"] >= 3 and p["median"] >= mid and (p["median"] > min(prices) or asked):
            buy.append(row)
        elif p["wins"] and len(prices) >= 4 and p["median"] < mid:
            skip.append(row)
        elif asked or (p["wins"] and p["median"] > (mid or 0)):
            watch.append(row)
    missing = [t for t in terms if not t["sold_as"]]
    no_sale = [a for a in lots if a["outcome"] == "no_sale"]
    at_start = [a for a in wins if a["start_price"] is not None and a["final_price"] <= a["start_price"]]
    unclear = [a for a in lots if a["outcome"] not in ("win", "no_sale")]

    # ---- short version
    say = []
    span = f"{watched:.0f} minutes" if watched >= 2 else f"{watched * 60:.0f} seconds"
    if prices:
        say.append(f"{len(wins)} confirmed win{'s' * (len(wins) != 1)} in {span} watched, usually around {money(round(mid))} "
                   f"(lowest {money(min(prices))}, highest {money(max(prices))}).")
        top = products[0] if products else {"wins": 0}
        if top["wins"] and max(prices) > min(prices):
            say.append(f"Best price: {top['title']}, " + (f"{top['wins']} sold, middle price {money(round(top['median']))}."
                                                          if top["wins"] > 1 else f"one sale at {money(top['high'])}."))
        elif len(prices) > 1 and max(prices) == min(prices):
            say.append("Everything sold for the same price, so no product stands out yet.")
        often = max(products, key=lambda p: p["wins"], default=None)
        if often and often["wins"] > 1:
            say.append(f"Sold most often: {often['title']}, {often['wins']} times.")
    else:
        say.append("No confirmed wins yet, so there is nothing to rank.")
    if terms:
        say.append("Most asked for: " + ", ".join(f"{t['term']} ({t['count']})" for t in terms[:3]) + ".")
    if viewers:
        say.append(f"Viewers averaged {round(sum(viewers) / len(viewers))} and peaked at {max(viewers)}.")
    small = len(wins) < 30 or watched < 30
    if small:
        notes.append(f"This is a small sample ({len(wins)} win{'s' * (len(wins) != 1)}, {span}). Use it for ideas, not to place "
                     "a big order. Aim for at least 30 minutes and 30 wins, over a few different LIVEs.")
    if any(p["guessed"] or (not p["name"] and p["seen"] > 1) for p in products):
        notes.append("Some lots were grouped because the photos look alike. Check the pictures and fix any mistakes by "
                     "typing the right name on the lot.")
    if any(p["maybe"] for p in products):
        notes.append("Names marked (check) were read off the item or heard from the host, and can be wrong.")
    if any(p["auto"] for p in products):
        notes.append("Most names were read off the boxes by LiveScan. A name only means it was printed on the box, not that the item is "
                     "genuine. Type over any that are wrong.")
    if any(a.get("ai") for a in data["lots"]):
        notes.append("Some names came from Claude looking at the picture, and can be wrong. Type over any that are.")
    if any(not p["name"] for p in products):
        notes.append("Name your products to match them with what people ask for in chat.")
    if unclear:
        notes.append(f"{len(unclear)} lot{'s' * (len(unclear) != 1)} had no result clear enough to count. See Scan check for why.")
    notes.append("A win is the top bid, not proof of payment. Chat counts are messages with your keywords, not buyers.")

    lengths = [a["end_offset"] - a["first_offset"] for a in wins if a["end_offset"] and a["end_offset"] > a["first_offset"]]
    costs_out = None
    if costs and prices:
        cut = float(np.percentile(prices, 25))
        costs_out = {**costs, "median": ceiling(mid, costs), "p25": ceiling(cut, costs), "p25_price": round(cut),
                     "products": [{"title": p["title"], "wins": p["wins"], "price": round(p["median"]),
                                   "max": ceiling(p["median"], costs)} for p in products if p["wins"]][:20]}
    return {"named": data["named"], 
        "title": title, "short": say, "notes": notes, "small": small, "wins": len(wins), "watched": round(watched, 1),
        "missed": round(gaps, 1), "median": mid, "mean": sum(prices) / len(prices) if prices else None,
        "low": min(prices) if prices else None, "high": max(prices) if prices else None, "total": sum(prices),
        "per_hour": round(len(wins) / watched * 60) if watched >= 5 else None,
        "viewers": {"mean": round(sum(viewers) / len(viewers)), "peak": max(viewers), "samples": len(viewers)} if viewers else None,
        "spread": [[money(p), prices.count(p)] for p in sorted(set(prices))],
        "free_shipping": [sum(a["shipping"] == "free" for a in wins), sum(a["shipping"] is not None for a in wins)],
        "lot_seconds": round(st.median(lengths)) if lengths else None,
        "extended": sum(bool(a["timer_resets"]) for a in wins),
        "products": products[:400], "terms": terms, "trending": trend, "other_asks": other,
        "kinds": [{"name": KIND_NAMES[k], "lines": v} for k, v in kinds.items() if v],
        "buy": buy[:10], "watch": watch[:10], "skip": skip[::-1][:10], "missing": missing[:10],
        "no_sale": len(no_sale), "at_start": len(at_start), "unclear": len(unclear), "costs": costs_out, "buyers": who,
        "avoid": sorted(avoid.items(), key=lambda a: -a[1]), "quality": quality(store, sids, data)}


PAUSES = {"blank": "the picture was black", "frozen": "the picture was frozen", "unreadable": "no auction or viewer count could be read",
          "lost": "the AirServer window or screen was gone, or the PC was locked", "covered": "something covered the phone",
          "ended": "TikTok said the LIVE ended or was reconnecting", "resized": "the window changed size", "checking the feed": "checking the picture at the start",
          "recalibrated": "the phone area was moved"}


def check_rows(q):
    """The scan check as (what, value) lines, shared by the page and the saved summary."""
    part = lambda p: f"{p[0]} of {p[1]}" if p[1] else "nothing to count yet"
    rows = [("Time watched", f"{q['watched']:g} of {q['length']:g} minutes"),
            ("Confirmed wins", str(q["confirmed"]) + (f" ({q['by_hand']} set by you)" if q["by_hand"] else "")),
            ("Probable sales, not in any total", str(q["probable"])), ("No clear result", str(q["unresolved"])),
            ("Didn't sell", str(q["unsold"]))]
    rows += [(n, str(q[k])) for n, k in (("Giveaways", "giveaway"), ("Same sale read twice, left out", "duplicate"), ("Rejected by you", "invalid")) if q[k]]
    for reason, secs, times, end in q["lost"]:
        text = f"{secs / 60:.1f} minutes" + (f", {times} times" if times > 1 else "")
        rows.append(("Not counted: " + PAUSES.get(reason, reason), text + (f". From minute {end / 60:.0f} until you pressed Stop" if end is not None else "")))
    if q["price_twice"][1]:
        rows.append(("Price read at least twice", part(q["price_twice"])))
    rows += [("Buyer name read", part(q["buyer"]) + (f", {q['buyer_doubt']} unsure" if q["buyer_doubt"] else "")),
             ("Has a picture", part(q["photo"]) + (f", {q['product_doubt']} unsure" if q["product_doubt"] else "")),
             ("Product named", part(q["named"])), ("Lot number read", part(q["lot_number"]))]
    if q["skipped_numbers"]:
        rows.append(("Lot numbers skipped", f"{q['skipped_numbers']}. The seller may have skipped them, or LiveScan missed them"))
    if q["merged_frames"]:
        rows.append(("In-between bids not read because the PC was busy (the newest one was read instead)", str(q["merged_frames"])))
    if q["missed_frames"]:
        rows.append(("Pictures skipped because the PC was busy", str(q["missed_frames"])))
    if q["phone_width"] and q["phone_width"] < 400:
        rows.append(("Phone size on screen", f"{q['phone_width']} dots wide. Make the AirServer window bigger for clearer product pictures"))
    t = q["tested"]
    if t:
        m = t["measures"]
        pc = lambda k: "unknown" if m[k]["value"] is None else f"{m[k]['value'] * 100:.0f}%"
        rows.append(("Tested accuracy", f"{pc('precision')} of its wins were real, it found {pc('recall')} of sales, and {pc('exact_price')} of prices were exact. "
                     f"Checked by hand on {t['sales']} sales"))
    else:
        rows.append(("Tested accuracy", "Not measured yet. That needs a recording and a list of what really sold"))
    return rows


def page(store, s, lots=(), extra=None):
    """One self-contained file with pictures inside, safe to send or print."""
    e = html.escape

    def pic(p):
        f = store.img / p if p else None
        img = cv2.imread(str(f)) if f and f.exists() else None
        if img is None:
            return ""
        k = (300 if len(lots) <= 300 else 200) / max(img.shape[:2])                              # small enough to send, big enough to read a box
        img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else img
        return f'<img alt="" src="data:image/jpeg;base64,{base64.b64encode(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])[1]).decode()}">'

    def rows(items):
        return "".join(f"<li>{pic(r['photo'])}<div><b>{e(r['title'])}</b><br>{e(r['why'])}"
                       f"{'' if r['strong'] else '<br><small>Early sign, few sales</small>'}</div></li>" for r in items)

    m = lambda c: money(round(c)) if c is not None and c >= 0 else f"-{money(-round(c))}" if c is not None else "-"
    out = [f"<h1>{e(s['title'])}</h1><h2>The short version</h2><ul>" + "".join(f"<li>{e(x)}</li>" for x in s["short"]) + "</ul>"]
    out.append('<p class="note">' + "<br>".join(e(x) for x in s["notes"]) + "</p>")
    for head, items, empty in (("Worth looking at buying", s["buy"], "Nothing has enough repeat sales at a good price yet."),
                               ("Keep an eye on", s["watch"], "Nothing yet."), ("Didn't do as well", s["skip"], "Nothing stands out yet.")):
        out.append(f"<h2>{head}</h2>" + (f'<ul class="items">{rows(items)}</ul>' if items else f"<p>{empty}</p>"))
    out.append("<h2>What customers asked for</h2>" + ("<table><tr><th>Asked for<th>Messages<th>Sold in this scan?<th>Example</tr>" + "".join(
        f"<tr><td>{e(t['term'])}<td>{t['count']}<td>{e(', '.join(t['sold_as']) or 'No named lot matches')}<td>{e(t['examples'][0])}</tr>"
        for t in s["terms"]) + "</table>" if s["terms"] else "<p>No keyword requests seen.</p>"))
    if s["trending"]:
        out.append("<h3>Words showing up a lot in chat</h3><ul>" + "".join(
            f"<li><b>{e(t['term'])}</b>, {t['count']} messages{' (new)' if t['new'] else ''}. Example: {e(t['example'])}</li>"
            for t in s["trending"]) + "</ul>")
    if s["other_asks"]:
        out.append("<h3>Other requests</h3><ul>" + "".join(f"<li>{e(x)}</li>" for x in s["other_asks"]) + "</ul>")
    for k in s["kinds"]:
        out.append(f"<h3>{e(k['name'])}</h3><ul>" + "".join(f"<li>{e(x)}</li>" for x in k["lines"]) + "</ul>")
    if s["avoid"]:
        out.append("<p>People said they don't want: " + e(", ".join(f"{k} ({n})" for k, n in s["avoid"])) + ".</p>")
    out.append("<h2>Scan check</h2><table>" + "".join(f"<tr><td>{e(a)}<td>{e(b)}</tr>" for a, b in check_rows(s["quality"])) + "</table>")
    b = s["buyers"]
    out.append("<h2>Buyers</h2><ul>" + "".join(f"<li>{e(x)}</li>" for x in b["short"]) + '</ul><p class="note">'
               + "<br>".join(e(x) for x in b["notes"]) + "</p>")
    if b["ship"]:
        out.append("<table><tr><th>Items one person wins<th>Left after costs</tr>" + "".join(
            f"<tr><td>{k}<td>{m(v)}</tr>" for k, v in b["ship"]["table"]) + "</table>")
    if b["again"]:
        # Codes only, because this file gets shared.
        out.append("<h3>Repeat buyers</h3><table><tr><th>Buyer<th>Items<th>Winning bids<th>What they won</tr>" + "".join(
            f"<tr><td>{e(p['code'])}<td>{p['wins']}<td>{m(p['total'])}<td>{e(', '.join(p['items']))}</tr>"
            for p in b["top"] if p["wins"] > 1) + "</table>")
    out.append("<h2>Every product, best price first</h2><table><tr><th><th>Product<th>Sold<th>Middle price<th>Low to high<th>Lots</tr>" + "".join(
        f"<tr><td>{pic(p['photo'])}<td>{e(p['title'])}<td>{p['wins']} of {p['seen']}<td>{m(p['median'])}"
        f"<td>{m(p['low'])} to {m(p['high'])}<td>{e(', '.join(p['lot_numbers']))}</tr>" for p in s["products"]) + "</table>")
    if s["costs"]:
        c = s["costs"]
        out.append(f"<h2>Most you could pay per item</h2><p>With your numbers: {c['fee']:g}% fee, ${c['other']:g} other costs, "
                   f"${c['ship']:g} postage you pay, ${c['target']:g} target. At the middle price {m(s['median'])}: <b>{m(c['median'])}</b>. "
                   f"At the lower price {m(c['p25_price'])}: <b>{m(c['p25'])}</b>.</p>")
    if lots:
        out.append("<h2>Every lot</h2><table><tr><th><th>Lot<th>Result<th>Price<th>Name on the box<th>Buyer<th>Notes</tr>" + "".join(
            f"<tr><td>{pic(a['photo'])}<td>{e(a['lot'] or '?')}<td>{e(a['outcome'].replace('_', ' '))}<td>{m(a['final_price'] if a['final_price'] is not None else a['win_price'])}"
            f"<td>{e(a['label'] or a['printed'])}{'' if a['label'] or a['sure'] or not a['printed'] else ' (check)'}<td>{e(a['winner_tag'] or '')}"
            f"<td>{e('; '.join([*a['flags'], *(['heard: ' + a['heard']] if a['heard'] else [])]))}</tr>" for a in lots) + "</table>")
    if extra is not None:                                         # the same numbers for a program to read
        out.append('<script type="application/json" id="data">' + json.dumps(extra, ensure_ascii=False).replace("<", "\\u003c") + "</script>")
    return ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{e(s['title'])}</title><style>body{{font:16px/1.5 Segoe UI,system-ui,sans-serif;max-width:860px;margin:auto;"
            "padding:20px;color:#16202c}}h1{{font-size:24px}}h2{{font-size:19px;margin-top:30px}}h3{{font-size:16px}}img{{width:84px;"
            "border-radius:6px;display:block}}table{{border-collapse:collapse;width:100%}}td,th{{text-align:left;padding:7px;"
            "border-bottom:1px solid #d9dfe6;vertical-align:top}}.items{{list-style:none;padding:0}}.items li{{display:flex;gap:12px;"
            "margin:12px 0}}.note{{background:#fff0c9;color:#6b4a00;padding:12px;border-radius:8px}}</style>".replace("{{", "{").replace("}}", "}")
            + "".join(out)).encode("utf-8")
