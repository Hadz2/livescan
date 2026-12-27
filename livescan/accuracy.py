"""Compares LiveScan with a hand-made answer sheet for a recording. Every row on the sheet counts, however hard it was to see.

    python -m livescan accuracy template answers.csv
    python -m livescan accuracy recording.mp4 answers.csv          reads the video again from scratch
    python -m livescan accuracy scan 12 answers.csv                checks a live scan that was recorded separately
Add --keep-apart for a recording that must never be used to tune the app.

The answers are only read after the video has been processed, so they can't influence it.
"""
import csv
import hashlib
import json
import math
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .auction import same_name
from .readers import money

COLUMNS = ["time", "result", "price", "buyer", "product", "lot", "note"]
EXAMPLE = ("# Write one row for EVERY auction and giveaway, even ones that are hard to see. Delete the example rows.\n"
           "# time = when the result showed, like 1:05 or 0:42:10. result = sold, unsold, giveaway or unknown.\n"
           "# Leave buyer, product or lot empty if you can't tell. If you only checked part of the video, fill in this line:\n"
           "# checked from 0:00 to end\n" + ",".join(COLUMNS) + "\n0:41,sold,6.00,,,,example\n1:05,unsold,,,,,example\n")
RESULTS = ("sold", "unsold", "giveaway", "unknown")
NEAR = 12.0            # seconds between the sheet and LiveScan for the same auction
TARGETS = {"precision": (.99, True), "recall": (.95, True), "exact_price": (.98, True), "value_error": (.02, False), "duplicates": (.01, False)}
NAMES = {"precision": "Confirmed wins that really sold", "recall": "Real sales it confirmed", "exact_price": "Exact price when it found the sale",
         "value_error": "Error in total winning bids", "duplicates": "Same sale counted twice", "missed": "Auctions it missed completely",
         "seen": "Real sales it noticed at all", "buyers": "Buyer name read", "buyers_right": "Buyer name right",
         "products": "Product picture or name saved", "products_right": "Product name right", "unresolved": "Records left without a clear result"}


def seconds(text):
    parts = text.strip().split(":")
    if not 1 <= len(parts) <= 3 or not all(re.fullmatch(r"\d+(\.\d+)?", p) for p in parts):
        raise ValueError(f"'{text}' is not a time. Write it like 1:05.")
    return sum(float(p) * 60 ** n for n, p in enumerate(reversed(parts)))


def read_sheet(path):
    """(rows, start, end). Anything unreadable stops the test: a skipped row would flatter the result."""
    lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    start, end = 0.0, None
    for ln in lines:
        m = re.match(r"#\s*checked from (\S+) to (\S+)", ln.strip().rstrip(","), re.I)
        if m:
            start, end = seconds(m[1]), None if m[2].lower() == "end" else seconds(m[2])
    body = [(n, ln) for n, ln in enumerate(lines, 1) if ln.strip(" ,") and not ln.lstrip(' "').startswith("#")]
    if not body:
        raise ValueError("The answer sheet is empty.")
    head = [h.strip().lower() for h in next(csv.reader([body[0][1]]))]
    if not {"time", "result"} <= set(head):
        raise ValueError("The first row of the answer sheet must be: " + ",".join(COLUMNS))
    out = []
    for n, ln in body[1:]:
        r = {k: v.strip() for k, v in zip(head, next(csv.reader([ln])))}
        try:
            if r["result"].lower() not in RESULTS:
                raise ValueError("result must be one of " + ", ".join(RESULTS))
            price = r.get("price", "").replace("$", "").replace(",", "")
            row = {"t": seconds(r["time"]), "result": r["result"].lower(), "price": round(float(price) * 100) if price else None,
                   "buyer": r.get("buyer", ""), "product": r.get("product", ""), "lot": r.get("lot", "").lstrip("#"), "line": n}
            if row["result"] == "sold" and row["price"] is None:
                raise ValueError("a sold row needs a price. Use 'unknown' if you can't tell")
        except (ValueError, KeyError) as e:
            raise ValueError(f"Answer sheet, line {n}: {e}") from None
        out.append(row)
    return sorted(out, key=lambda r: r["t"]), start, end


def when(a):
    return next(a[k] for k in ("banner_offset", "end_offset", "last_offset", "first_offset") if a.get(k) is not None)


def match(truth, found):
    """Pair each real auction with at most one record, in time order. Time and lot decide; a wrong price still pairs, so it is seen."""
    n, m = len(truth), len(found)

    def score(a, b):
        gap = abs(a["t"] - when(b))
        if gap > NEAR:
            return None
        s = 100 - gap
        if a["lot"] and b["lot"]:
            s += 8 if a["lot"] == b["lot"] else -8
        sold = b["outcome"] in ("win", "probable") or b["state"] == "won"
        return s + 5 * (sold == (a["result"] == "sold")) + 3 * (sold and a["price"] == b["final_or_read"])

    best = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            s = score(truth[i], found[j])
            best[i][j] = max(best[i + 1][j], best[i][j + 1], best[i + 1][j + 1] + s if s is not None else -1)
    i = j = 0
    pairs = {}
    while i < n and j < m:
        s = score(truth[i], found[j])
        if s is not None and abs(best[i][j] - best[i + 1][j + 1] - s) < 1e-6:
            pairs[i] = j
            i, j = i + 1, j + 1
        elif best[i][j] == best[i + 1][j]:
            i += 1
        else:
            j += 1
    return pairs


def likely(hits, n):
    """95% range for a share measured on n cases (Wilson)."""
    if not n:
        return None
    p, z = hits / n, 1.96
    mid, half = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (mid - half) / (1 + z * z / n)), min(1.0, (mid + half) / (1 + z * z / n))


def compare(truth, records, start=0.0, end=None):
    """Every measure on its own, with the count behind it. `records` come from Store.auctions."""
    inside = lambda t, pad=0: t >= start - pad and (end is None or t <= end + pad)
    outside = [r["line"] for r in truth if not inside(r["t"])]
    if outside:
        raise ValueError(f"Answer sheet lines {outside} are outside the part you said you checked.")
    found = sorted((dict(a, final_or_read=a["final_price"] if a["final_price"] is not None else a["win_price"]) for a in records
                    if a["outcome"] not in ("rejected", "duplicate")), key=when)
    pairs = match(truth, found)
    # A record just outside the checked part only counts when it belongs to a row inside it.
    used = set(pairs.values())
    found_in = [j for j, b in enumerate(found) if j in used or inside(when(b))]
    back = {j: i for i, j in pairs.items()}
    sold = [i for i, r in enumerate(truth) if r["result"] == "sold"]
    # Rows marked unknown can't prove a win right or wrong. They are counted and shown, never quietly dropped.
    unknown = {i for i, r in enumerate(truth) if r["result"] == "unknown"}
    wins = [j for j in found_in if found[j]["outcome"] == "win"]
    unproven = [j for j in wins if back.get(j) in unknown]
    judged = [j for j in wins if j not in unproven]
    good = [j for j in judged if j in back and truth[back[j]]["result"] == "sold"]
    exact = [j for j in good if found[j]["final_price"] == truth[back[j]]["price"]]
    twice = [j for j in judged if j not in back and any(
        abs(when(found[j]) - truth[i]["t"]) <= NEAR and i in pairs and found[pairs[i]]["outcome"] == "win"
        and (found[pairs[i]]["final_price"] == found[j]["final_price"] or same_name(found[pairs[i]]["winner_tag"], found[j]["winner_tag"]) == "same"
             and found[j]["winner_tag"]) for i in sold)]
    ids = {j: j in back and found[j]["winner_tag"] for j in good}
    buyer_known = [j for j in good if truth[back[j]]["buyer"] and found[j]["winner_tag"] and found[j].get("winner_name")]
    named = [j for j in good if truth[back[j]]["product"] and found[j]["label"]]
    share = lambda hits, n: {"value": hits / n if n else None, "hits": hits, "n": n, "range": likely(hits, n)}
    real, got = sum(truth[i]["price"] for i in sold), sum(found[j]["final_price"] for j in judged)
    out = {
        "precision": share(len(good), len(judged)),
        "recall": share(sum(j in good for i, j in pairs.items() if i in set(sold)), len(sold)),
        "seen": share(sum(i in pairs and found[pairs[i]]["state"] == "won" for i in sold), len(sold)),
        "exact_price": share(len(exact), len(good)),
        "value_error": {"value": abs(got - real) / real if real else None, "real": real, "found": got, "n": len(sold), "range": None},
        "duplicates": share(len(twice), len(judged)),
        "missed": share(sum(i not in pairs for i in range(len(truth))), len(truth)),
        "buyers": share(sum(bool(v) for v in ids.values()), len(good)),
        "buyers_right": share(sum(same_name(found[j]["winner_name"], truth[back[j]]["buyer"]) == "same" for j in buyer_known), len(buyer_known)),
        "products": share(sum(bool(found[j]["product_img"] or found[j]["label"]) for j in good), len(good)),
        "products_right": share(sum(found[j]["label"].strip().lower() == truth[back[j]]["product"].strip().lower() for j in named), len(named)),
        "unresolved": share(sum(found[j]["outcome"] not in ("win", "no_sale", "giveaway") for j in found_in), len(found_in)),
    }
    for k, m in out.items():
        m["name"] = NAMES[k]
        if k in TARGETS:
            goal, high = TARGETS[k]
            m["target"] = goal
            if m["value"] is None:
                m["result"] = "nothing to measure"
            else:
                m["result"] = "met" if (m["value"] >= goal if high else m["value"] < goal) else "not met"
                # With few cases, even a perfect run can't show the target is really reached.
                r = m["range"]
                m["proven"] = m["result"] == "met" and bool(r) and (r[0] >= goal if high else r[1] <= goal)
    clock = lambda t: f"{int(t // 60)}:{int(t % 60):02d}"
    wrong = []
    for i, r in enumerate(truth):
        b = found[pairs[i]] if i in pairs else None
        why = None
        if b is None:
            why = "missed completely"
        elif r["result"] == "sold" and b["outcome"] != "win":
            why = f"left as {b['outcome'].replace('_', ' ')}" + (f" ({'; '.join(b['flags'])})" if b["flags"] else "")
        elif r["result"] == "sold" and b["final_price"] != r["price"]:
            why = f"read {money(b['final_price'])} instead of {money(r['price'])}"
        elif r["result"] in ("unsold", "giveaway") and b["outcome"] == "win":
            why = f"counted as a {money(b['final_price'])} win but it was {r['result']}"
        if why:
            wrong.append({"time": clock(r["t"]), "line": r["line"], "problem": why})
    for j in judged:
        if j not in back:
            wrong.append({"time": clock(when(found[j])), "line": None, "problem":
                          f"{'counted twice' if j in twice else 'not on the sheet'}: {money(found[j]['final_price'])} win, record {found[j]['seq']}"})
    return {"measures": out, "auctions": len(truth), "sales": len(sold), "unknown_rows": len(unknown), "wins_on_unknown_rows": len(unproven),
            "checked": [start, end], "problems": wrong}


def names_of(store, sid, rows):
    """Real buyer names for checking the spelling. Used in memory only, never saved with the result."""
    for a in rows:
        hit = re.search(r"(.+?)\s*won!?$", " ".join(r["text"] for r in a["raw_banner"] if "won" in r["text"].lower()), re.I)
        a["winner_name"] = hit[1] if hit else ""
    return rows


def say(r):
    lines = [f"{r['auctions']} auctions on the sheet, {r['sales']} sold."]
    for k, m in r["measures"].items():
        if m["value"] is None:
            lines.append(f"  {m['name']}: nothing to measure")
            continue
        count = f"{money(m['found'])} found, {money(m['real'])} real" if k == "value_error" else f"{m['hits']} of {m['n']}"
        text = f"  {m['name']}: {m['value'] * 100:.1f}% ({count})"
        if "target" in m:
            text += f". Target {'at least' if TARGETS[k][1] else 'under'} {m['target'] * 100:g}%: {m['result']}"
            if m["result"] == "met" and m["range"] and not m["proven"]:
                text += ", but there are too few cases to be sure"
        lines.append(text)
    if r["unknown_rows"]:
        lines.append(f"  {r['unknown_rows']} rows are marked unknown. {r['wins_on_unknown_rows']} confirmed wins landed on them and couldn't be checked.")
    lines += ["", "Everything it got wrong:"] + [f"  {w['time']} {w['problem']}" + (f" (sheet line {w['line']})" if w["line"] else "") for w in r["problems"]] \
        if r["problems"] else ["", "No mistakes found."]
    return "\n".join(lines)


def run_video(path, ocr=None):
    """Read a recording with the same code as a live scan, in a throwaway database."""
    from .readers import Ocr
    from .runner import Session
    from .sources import Video
    from .store import Store
    folder = tempfile.mkdtemp(prefix="livescan-accuracy-")
    store = Store(folder, demo=True)
    try:
        s = Session(ocr or Ocr(), store, Video(path), "video")
        s.done.wait()
        if s.error:
            raise ValueError(s.error)
        return names_of(store, s.sid, store.auctions(s.sid)), s.pipe.t
    finally:
        store.close()
        shutil.rmtree(folder, ignore_errors=True)


def check(path, sheet, apart=False, data=None, ocr=None):
    truth, start, end = read_sheet(sheet)
    rows, length = run_video(path, ocr)
    late = [r["line"] for r in truth if r["t"] > length + NEAR]
    if late:
        raise ValueError(f"Answer sheet lines {late} are later than the end of the video.")
    out = compare(truth, rows, start, end)
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return save(out, data, "recording " + h.hexdigest()[:12], apart)


def check_scan(store, sid, sheet, apart=False, data=None):
    truth, start, end = read_sheet(sheet)
    raw = names_of(store, sid, store.auctions(sid))
    if any(a["reviewed"] for a in raw):
        raise ValueError("This scan has results you fixed by hand, so it can't show how LiveScan does on its own. Test the recording instead.")
    return save(compare(truth, raw, start, end), data, f"scan {sid}", apart)


def save(out, data, source, apart):
    out |= {"version": __version__, "source": source, "kept_apart": apart, "when_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if data:
        path = Path(data) / "accuracy.json"
        old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        path.write_text(json.dumps(old + [out], indent=1), encoding="utf-8")
    return out


def latest(data):
    """Newest result for this version, for the page. None means accuracy hasn't been tested."""
    try:
        rows = json.loads((Path(data) / "accuracy.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    rows = [r for r in rows if r["version"] == __version__]
    return next((r for r in reversed(rows) if r["kept_apart"]), rows[-1] if rows else None)


def main(args, data, store=None):
    apart, args = "--keep-apart" in args, [a for a in args if a != "--keep-apart"]
    if len(args) == 2 and args[0] == "template":
        if Path(args[1]).exists():
            raise ValueError("That file already exists. Pick another name.")
        Path(args[1]).write_text(EXAMPLE, encoding="utf-8")
        return "Saved " + args[1]
    if len(args) == 3 and args[0] == "scan":
        return say(check_scan(store(), int(args[1]), args[2], apart, data))
    if len(args) == 2:
        for f in args:
            if not Path(f).is_file():
                raise ValueError(f"{f} was not found.")
        return say(check(args[0], args[1], apart, data))
    raise ValueError(__doc__)
