"""Saves a report for every finished scan in data/reports, so nothing has to be exported by hand.

Buyers appear as codes only. The files stay on this PC.
"""
import json
import logging
import threading
import time

from . import __version__, insights, summary

log = logging.getLogger("livescan")


def write(store, sid, folder, stamp):
    s = store.q("SELECT s.*,l.name seller FROM sessions s LEFT JOIN sellers l ON l.id=s.seller_id WHERE s.id=?", (sid,))[0]
    out = summary.build(store, [sid], title=f"LIVE summary: {s['seller'] or 'seller not set'}, scan {sid}")
    for p in out["buyers"]["top"] + out["buyers"]["lost"]:
        p.pop("name", None)
    out["scan"] = {k: s[k] for k in ("id", "seller", "started_utc", "ended_utc", "last_offset", "status", "note")}
    out["pauses"] = store.q("SELECT start,end,reason FROM gaps WHERE session_id=? ORDER BY id", (sid,))
    out["lots_said"] = [{k: a[k] for k in ("seq", "lot", "label", "printed", "heard", "said", "photo")} | {"bid": a["final_price"]}
                        for a in summary.load(store, [sid])["lots"]]
    out["stamp"] = stamp
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "summary.html").write_bytes(summary.page(store, out))
    (folder / "lots.csv").write_text(store.export(sid, names=False), encoding="utf-8", newline="")
    (folder / "summary.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")   # last: marks it done


def pack(store, sid, everything=None):
    """(file name, one page to drop into a Claude chat): the summary, every lot with its picture, and the numbers. Buyers are codes.

    Made on the spot, so it never has to wait for the photos.
    """
    s = store.q("SELECT s.*,l.name seller FROM sessions s LEFT JOIN sellers l ON l.id=s.seller_id WHERE s.id=? AND mode!='import'", (sid,))
    if not s:
        raise ValueError("That scan doesn't exist.")
    if not s[0]["ended_utc"]:
        raise ValueError("This scan is still running. Press Stop first.")
    who = s[0]["seller"] or "seller not set"
    out = summary.build(store, [sid], title=f"LIVE summary: {who}, scan {sid}")
    for p in out["buyers"]["top"] + out["buyers"]["lost"]:
        p.pop("name", None)
    left = store.q("SELECT COUNT(*) n FROM auctions a LEFT JOIN looks l ON l.session_id=a.session_id AND l.seq=a.seq "
                   "WHERE a.session_id=? AND l.text IS NULL", (sid,))[0]["n"]
    if left:
        out["notes"].insert(0, f"LiveScan hadn't read the boxes of {left} lots yet when this was saved.")
    data = summary.load(store, [sid])
    lots = sorted(data["lots"] + data["aside"], key=lambda a: a["seq"])
    keep = ("seq", "lot", "outcome", "state", "first_offset", "end_offset", "start_price", "last_bid", "win_price", "final_price", "label",
            "printed", "sure", "heard", "winner_tag", "shipping", "flags", "said")
    extra = {"version": __version__, "scan": {k: s[0][k] for k in ("id", "seller", "started_utc", "ended_utc", "last_offset", "status", "note")},
             "pauses": store.q("SELECT start,end,reason FROM gaps WHERE session_id=? ORDER BY id", (sid,)), "quality": out["quality"],
             "lots": [{k: a[k] for k in keep} for a in lots],
             "chat": [[round(q["offset"]), q["text"], q["kind"], q["keywords"]] for q in data["asks"] if q["kind"] not in ("notice", "spam")],
             "viewers": store.q("SELECT CAST(offset/60 AS INTEGER) minute,ROUND(AVG(CAST(value AS REAL))) viewers FROM readings WHERE session_id=? "
                                "AND field='viewers' AND status='ok' GROUP BY 1", (sid,)), "all_scans": everything}
    name = "".join(c if c.isalnum() else "-" for c in who.lower()).strip("-")[:40] or "scan"
    return f"livescan-{name}-{sid}.html", summary.page(store, out, lots, extra)


class Reports(threading.Thread):
    def __init__(self, app, every=5):
        super().__init__(daemon=True)
        self.app, self.every, self.done, self.all = app, every, {}, None
        self.stale = True

    def once(self):
        store, photos = self.app.store, self.app.photos
        waiting = {r["s"] for r in photos.todo(store)} if photos.ready else set()
        words = json.dumps(store.keywords())
        for s in store.q("SELECT id,seller_id,(SELECT COALESCE(MAX(id),0) FROM edits e WHERE e.session_id=s.id) edits,"
                         "(SELECT COALESCE(MAX(id),0) FROM speech p WHERE p.session_id=s.id) said "
                         "FROM sessions s WHERE mode!='import' AND ended_utc IS NOT NULL ORDER BY id DESC"):
            if photos.busy():
                return
            sid, stamp = s["id"], f"{__version__}|{s['seller_id']}|{s['edits']}|{s['said']}|{words}"
            if sid in waiting or self.done.get(sid) == stamp:
                continue
            folder = self.app.data / "reports" / f"scan-{sid}"
            try:
                old = json.loads((folder / "summary.json").read_text(encoding="utf-8"))["stamp"]
            except (OSError, ValueError, KeyError):
                old = None
            if old != stamp:
                write(store, sid, folder, stamp)
                self.stale = True
            self.done[sid] = stamp
        if self.stale:
            self.all = insights.build(store)
            path = self.app.data / "reports" / "all-scans.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(self.all, indent=1, ensure_ascii=False), encoding="utf-8")
            self.stale = False

    def run(self):
        while True:
            time.sleep(self.every)
            try:
                if not self.app.photos.busy():
                    self.once()
            except Exception:
                log.exception("could not save a report")
                time.sleep(60)
