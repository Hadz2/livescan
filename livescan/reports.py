"""Saves a report for every finished scan in data/reports, so nothing has to be exported by hand.

Buyers appear as codes only. The files stay on this PC.
"""
import io
import json
import logging
import threading
import time
import zipfile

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


def ready(store, sid, folder):
    """Make the report now if the photos are still being studied. Its stamp makes the full one replace it later."""
    if (folder / "summary.json").exists():
        return
    s = store.q("SELECT ended_utc FROM sessions WHERE id=? AND mode!='import'", (sid,))
    if not s:
        raise ValueError("That scan doesn't exist.")
    if not s[0]["ended_utc"]:
        raise ValueError("This scan is still running. Press Stop first.")
    write(store, sid, folder, "early, photos not finished")


def pack(store, sid, folder):
    """One zip to drop into a Claude chat: the report plus pages of lot pictures. Buyers are codes."""
    import cv2
    import numpy as np
    lots = summary.load(store, [sid])["lots"]
    buf, cell = io.BytesIO(), 230
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in [*sorted(folder.glob("*.*")), folder.parent / "all-scans.json"]:
            if f.is_file():
                z.write(f, f.name)
        shown = [(a, i) for a in lots if a["photo"] and (i := cv2.imread(str(store.img / a["photo"]))) is not None]
        for page in range(0, len(shown), 42):
            part = shown[page:page + 42]
            sheet = np.full((-(-len(part) // 6) * (cell + 26), 6 * cell, 3), 255, np.uint8)
            for n, (a, img) in enumerate(part):
                y, x = n // 6 * (cell + 26), n % 6 * cell
                f = (cell - 6) / max(img.shape[:2])
                img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)[:cell - 6, :cell - 6]
                sheet[y + 24:y + 24 + img.shape[0], x:x + img.shape[1]] = img
                price = f" ${a['final_price'] / 100:g}" if a["final_price"] is not None else ""
                cv2.putText(sheet, f"seq {a['seq']} lot {a['lot'] or '?'}{price}", (x + 2, y + 17), cv2.FONT_HERSHEY_SIMPLEX, .48,
                            (0, 0, 0), 1, cv2.LINE_AA)
            z.writestr(f"pictures-{page // 42 + 1}.jpg", cv2.imencode(".jpg", sheet, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes())
    return buf.getvalue()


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
