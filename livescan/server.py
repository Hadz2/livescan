"""Dashboard on this computer only (127.0.0.1)."""
import json
import logging
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import cv2

from . import __version__, compare, guard, layout, names, photos, sources, summary, update
from .pipeline import jpg
from .runner import Session
from .store import CHICAGO, Store, local
from .claude import Claude
from .ears import Ears
from .reports import Reports, pack

log = logging.getLogger("livescan")
STATIC = Path(__file__).parent / "static"


def nice(utc):
    d = datetime.fromisoformat(utc).astimezone(CHICAGO)
    return f"{d:%b} {d.day}, {d.hour % 12 or 12}:{d:%M %p}"


class Updates(threading.Thread):
    """Looks for a newer version now and then, and restarts LiveScan to install it when nothing is going on."""

    def __init__(self, app, first=600, every=600):
        super().__init__(daemon=True)
        self.app, self.first, self.every = app, first, every
        self.now, self.note = threading.Event(), ""

    def free(self):
        a = self.app
        return not (a.photos.busy() or a.photos.left or a.ears.getting or a.ears.busy() or a.claude.asking) and time.monotonic() - a.touched > 90

    def once(self, asked=False):
        when = datetime.now(CHICAGO)
        try:
            v = update.newer(self.app.root)
        except OSError:
            self.note = "Couldn't check. Are you online?"
            return
        if not v:
            self.note = f"You have the newest version. Checked at {when.hour % 12 or 12}:{when:%M %p}."
        elif asked and not self.app.photos.busy() or self.free():
            self.note = f"Installing {v}…"
            (self.app.root / update.RESTART).write_text("update")
        else:
            self.note = f"Version {v} is ready. It installs when LiveScan isn't busy."

    def run(self):
        wait = self.first
        while True:
            asked = self.now.wait(wait)
            self.now.clear()
            wait = self.every
            if update.SOURCE:
                try:
                    self.once(asked)
                except Exception:
                    log.exception("update check failed")

    def view(self):
        return {"on": not (self.app.root / update.OFF).exists(), "note": self.note, "ready": bool(update.SOURCE)}


class App:
    def __init__(self, root, port=8765):
        self.root, self.port = Path(root), port
        self.data = self.root / "data"
        self.data.mkdir(exist_ok=True)
        self.store = Store(self.data)
        self.demo = Store(self.data, demo=True)
        self.store.import_failed_scan(self.root / "evidence" / "failed.csv")
        self.token = secrets.token_urlsafe(16)
        self.lock = threading.Lock()
        self.closing, self.used = False, 0
        self.photos = photos.Worker([self.store, self.demo],
                                    lambda: self.closing or (
                                        self.session is not None and not self.session.done.is_set()), lambda: self.ocr)
        self.ears = Ears(self.store)
        self.claude = Claude(self.store, self.photos, lambda: self.closing or self.session is not None and not self.session.done.is_set())
        threading.Thread(target=self._look_after, daemon=True).start()
        self.session = None
        self.snapshot = None             # (monitor, frame) used for drawing a rectangle
        self.ocr, self.ocr_error = None, ""
        threading.Thread(target=self._load_ocr, daemon=True).start()
        self.photos.start()
        self.reports = Reports(self)
        self.reports.start()
        self.boot = secrets.token_hex(4)
        self.touched = time.monotonic()            # last time the user changed something
        self.updates = Updates(self)
        self.updates.start()
        self.claude.start()

    def _load_ocr(self):
        try:
            from .readers import Ocr
            self.ocr = Ocr()
        except Exception as e:
            log.exception("OCR failed to load")
            self.ocr_error = f"Text reading could not start: {e}. Run setup.bat again."

    def _look_after(self):
        try:
            guard.backup_if_due(self.data, guard.settings(self.store)["copies"])
            self.used = guard.size(self.data)
        except Exception:
            log.exception("spare copy check failed")

    def storage(self):
        s, have = guard.settings(self.store), guard.copies(self.data)
        return {**guard.space(self.data, s["warn_gb"]), "warn_gb": s["warn_gb"], "copies": s["copies"], "have": len(have),
                "used_gb": round(self.used / guard.GB, 2),
                "last": nice(datetime.fromtimestamp(have[-1].stat().st_mtime, timezone.utc).isoformat()) if have else ""}

    def pick_store(self, demo):
        return self.demo if demo else self.store

    def start(self, b):
        with self.lock:
            if self.ocr is None:
                raise ValueError(self.ocr_error or "Text reading is still loading. Try again in a few seconds.")
            if self.session and not self.session.done.is_set():
                raise ValueError("A session is already running. Stop it first.")
            kind, store, text = b.get("kind"), self.store, ""
            if kind == "replay":
                src, store = sources.Replay(), self.demo
                b = {**b, "seller": None}
            elif kind == "video":
                path = Path(str(b.get("path", "")).strip().strip('"'))
                if not path.is_file():
                    raise ValueError("That video file was not found. Check the path.")
                src, text = sources.Video(path), path.name
            elif kind == "window":
                src, text = sources.Screen(hwnd=int(b["id"])), str(b.get("title", "window"))[:120]
            elif kind == "monitor":
                src = sources.Screen(monitor=int(b["id"]))
            elif kind == "rect":
                r = [int(v) for v in b["rect"]]
                if r[2] < 150 or r[3] < 250:
                    raise ValueError("That rectangle is too small. Drag around the whole phone.")
                src = sources.Screen(monitor=int(b["id"]), rect=r)
            else:
                raise ValueError("Choose a source first.")
            self.snapshot = None
            seller = b.get("seller")
            self.session = Session(self.ocr, store, src, kind if kind in ("replay", "video") else "live",
                                   int(seller) if seller else None, description=text,
                                   keywords=self.store.keywords(), ears=self.ears)

    def snap(self, b):
        mon = int(b["id"])
        time.sleep(min(5, max(0, float(b.get("delay", 0)))))
        self.snapshot = (mon, sources.Screen(monitor=mon).grab())
        h, w = self.snapshot[1].shape[:2]
        return {"size": [w, h]}

    def calibrate(self, b):
        s = self._running()
        p = s.pipe
        if b.get("auto"):
            return p.auto()
        box, custom = p.box, dict(p.custom)
        if b.get("box"):
            box = [int(v) for v in b["box"]]
            if box[2] < 100 or box[3] < 200:
                raise ValueError("Drag around the whole phone screen.")
        for k, v in (b.get("regions") or {}).items():
            if k in layout.EDITABLE:
                custom[k] = [float(x) for x in v]
        if box is None:
            raise ValueError("Set the phone box first.")
        p.set_box(box, manual=True, regions=custom)

    def _running(self):
        if not self.session or self.session.done.is_set():
            raise ValueError("Start a session first.")
        return self.session

    def image(self, name):
        if name == "snapshot":
            return None if self.snapshot is None else jpg(self.snapshot[1], 1280, 80)
        if not self.session:
            return None
        p = self.session.pipe
        with p.lock:
            frame, canon, regions = p.frame, p.canon, p.regions
        if name == "preview":
            return None if frame is None else jpg(frame, 1000, 75)
        if canon is None or name not in regions:
            return None
        crop = layout.region(canon, regions, name)
        if name in ("viewers", "timer", "shipping", "price"):
            crop = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
        return jpg(crop, 700)

    def summary(self, q):
        store = self.pick_store(q.get("demo") == "1")
        if q.get("scope") == "all":
            sids = [r["id"] for r in store.q("SELECT id FROM sessions WHERE mode!='import' ORDER BY id")]
            title = f"LiveScan summary of all {len(sids)} scans"
        elif q.get("scope") in ("mine", "others"):
            own = q["scope"] == "mine"
            sids = [r["id"] for r in store.q("SELECT s.id FROM sessions s LEFT JOIN sellers l ON l.id=s.seller_id WHERE "
                                             "s.mode!='import' AND COALESCE(l.mine,0)=? ORDER BY s.id", (int(own),))]
            title = f"LiveScan summary of {'my own' if own else 'competitor'} LIVEs, {len(sids)} scans"
        else:
            sids = [int(q["sid"])]
            r = store.q("SELECT s.*,l.name seller FROM sessions s LEFT JOIN sellers l ON l.id=s.seller_id WHERE s.id=?", sids)
            if not r:
                raise ValueError("That scan doesn't exist.")
            title = f"LIVE summary: {r[0]['seller'] or 'seller not set'}, {local(r[0]['started_utc'])}"
        if self.pick_store(True) is store:
            title = "DEMO " + title
        out = summary.build(store, sids, self.costs(q), title, self.box(q), wait=False)
        out["check"] = summary.check_rows(out["quality"])
        out["photos_ready"] = self.photos.ready
        out["photos_left"] = len(self.photos.todo(store)) if self.photos.ready and not self.photos.busy() else 0
        out["names_left"] = self.photos.unread(store, sids) if out["photos_left"] else 0
        return store, out

    def compare(self, q):
        # Profit only needs the fee, other costs and postage. The target is for deciding what to buy.
        return compare.build(self.pick_store(q.get("demo") == "1"), self.costs({"target": "0", **{
            k: v for k, v in q.items() if k != "target"}}))

    @staticmethod
    def box(q):
        """Costs for shipping one buyer's items together. All five or nothing: no rate is assumed."""
        names = {"fee": "fee", "cost": "bcost", "pack": "bpack", "ship": "bship", "extra": "bextra"}
        if any(q.get(v) in (None, "") for v in names.values()):
            return None
        c = {k: float(q[v]) for k, v in names.items()}
        if not all(0 <= v < 10000 for v in c.values()):
            raise ValueError("Costs must be zero or more.")
        return c

    def costs(self, q):
        costs = None
        if all(q.get(k) not in (None, "") for k in ("fee", "other", "ship", "target")):
            costs = {k: float(q[k]) for k in ("fee", "other", "ship", "target")}
            if not all(0 <= v < 10000 for v in costs.values()):
                raise ValueError("Costs must be zero or more.")
        return costs

    def set_keywords(self, items):
        clean = self.store.set_keywords(items)
        self.demo.set_keywords(clean)
        if self.session:
            self.session.pipe.keywords = clean
        return clean

    def name_lots(self, b):
        store, label = self.pick_store(b.get("demo")), str(b.get("label", "")).strip()
        for sid, seq in b["lots"][:500]:
            store.review(int(sid), int(seq), "label", label=label)

    def load_names(self, b):
        """Names from a file made in a Claude chat. It only fits the scan it was made from, and never replaces a name typed here."""
        rows = b.get("names")
        if b.get("kind") != "livescan-names" or not isinstance(rows, list) or not rows or len(rows) > 5000:
            raise ValueError("That isn't a names file from Claude.")
        scan = self.store.q("SELECT id FROM sessions WHERE started_utc=? AND mode!='import'", (str(b.get("started_utc")),))
        if len(scan) != 1:
            raise ValueError("The scan these names belong to isn't on this PC.")
        sid, new, kept = scan[0]["id"], [], 0
        have = {a["seq"]: a["label"].strip() for a in self.store.auctions(sid)}
        for seq, name in rows:
            if type(seq) is not int or not isinstance(name, str) or not name.strip():
                raise ValueError("That names file is damaged.")
            if have.get(seq) == "":
                new.append((seq, name.strip()))
            else:
                kept += 1
        for seq, name in new:
            self.store.review(sid, seq, "label", label=name)
        return {"sid": sid, "added": len(new), "kept": kept}

    def report(self, demo, sid):
        st = self.pick_store(demo)
        sessions = st.q("SELECT s.id,s.mode,s.source,s.started_utc,s.ended_utc,s.last_offset,s.status,s.note,s.seller_id,l.name seller "
                        "FROM sessions s LEFT JOIN sellers l ON l.id=s.seller_id ORDER BY s.id DESC LIMIT 200")
        for s in sessions:
            s["started"] = local(s["started_utc"])
            s["when"] = nice(s["started_utc"])
        if sid is None and sessions:
            sid = next((s["id"] for s in sessions if s["mode"] != "import"), sessions[0]["id"])
        rows = st.auctions(sid) if sid else []
        wins = [a["final_price"] for a in rows if a["outcome"] == "win"]
        secs = st.q("SELECT COALESCE(SUM(COALESCE(end,?)-start),0) g FROM gaps WHERE session_id=?",
                    (next((s["last_offset"] for s in sessions if s["id"] == sid), 0), sid or 0))[0]["g"]
        hints, named = names.glance(st, sid) if sid else ({}, True)
        return {"named": named, "sessions": sessions, "sid": sid, "auctions": rows[:300],
                "wins": len(wins), "bid_total": sum(wins), "mean": sum(wins) / len(wins) if wins else None,
                "review": sum(a["outcome"] in ("probable", "unresolved") for a in rows), "gap_seconds": round(secs, 1),
                "gaps": st.q("SELECT start,end,reason FROM gaps WHERE session_id=? ORDER BY id", (sid or 0,)),
                "requests": st.q("SELECT offset,last_offset,text,keywords FROM requests WHERE session_id=? AND kind IN ('request','restock','alternative') "
                                 "ORDER BY id DESC LIMIT 100", (sid or 0,)),
                "hints": {str(k): (v["printed"] or v["heard"]) + ("" if v["sure"] else "?") for k, v in hints.items() if v["printed"] or v["heard"]},
                "best": {str(r["seq"]): r["source"] for r in st.q(
                    "SELECT seq,best source FROM photos WHERE session_id=? AND best IS NOT NULL", (sid or 0,))}}


def make_server(app):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, ctype="application/json", extra=()):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def local_host(self):
            return self.headers.get("Host", "").rsplit(":", 1)[0] in ("127.0.0.1", "localhost")

        def do_GET(self):
            if not self.local_host():
                return self.send(403, {"error": "local use only"})
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            demo = q.get("demo") == "1"
            try:
                if u.path == "/":
                    page = (STATIC / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", app.token)
                    return self.send(200, page.encode(), "text/html; charset=utf-8")
                if u.path == "/icon.png":
                    return self.send(200, (STATIC / "icon.png").read_bytes(), "image/png")
                if u.path == "/api/state":
                    return self.send(200, {"ocr": app.ocr is not None, "ocr_error": app.ocr_error, "version": __version__, "boot": app.boot, "ears": app.ears.view(), "updates": app.updates.view(), "claude": app.claude.view(),
                                           "session": app.session.state() if app.session else None})
                if u.path == "/api/storage":
                    return self.send(200, app.storage())
                if u.path == "/api/sources":
                    try:
                        mons = sources.list_monitors()
                    except Exception:
                        mons = []
                    return self.send(200, {"windows": sources.list_windows(), "monitors": mons,
                                           "sellers": app.store.q("SELECT id,name,handle,mine,hidden FROM sellers ORDER BY name"),
                                           "keywords": app.store.keywords(),
                                           "recovered": app.store.recovered})
                if u.path == "/api/report":
                    return self.send(200, app.report(demo, int(q["sid"]) if q.get("sid") else None))
                if u.path == "/api/summary":
                    return self.send(200, app.summary(q)[1])
                if u.path == "/api/times":
                    r = app.reports.all
                    return self.send(200, {"hours": r["times"]["by_hour"], "short": r["short"]} if r else {"hours": [], "short": []})
                if u.path == "/api/compare":
                    return self.send(200, app.compare(q))
                if u.path == "/api/bundle":
                    name, page = pack(app.store, int(q["sid"]), app.reports.all)
                    return self.send(200, page, "text/html; charset=utf-8", [("Content-Disposition", f'attachment; filename="{name}"')])
                if u.path == "/api/summary.html":
                    store, s = app.summary(q)
                    return self.send(200, summary.page(store, s), "text/html; charset=utf-8",
                                     [("Content-Disposition", 'attachment; filename="livescan-summary.html"')])
                if u.path.startswith("/api/image/"):
                    data = app.image(u.path.rsplit("/", 1)[1])
                    return self.send(200, data, "image/jpeg") if data else self.send(404, {"error": "no picture yet"})
                if u.path.startswith("/evidence/"):
                    base = app.pick_store(demo).img.resolve()
                    f = (base / u.path[len("/evidence/"):]).resolve()
                    if base in f.parents and f.is_file():
                        return self.send(200, f.read_bytes(), "image/jpeg")
                    return self.send(404, {"error": "not found"})
                if u.path == "/api/export":
                    sid = int(q["sid"])
                    name = f"livescan-{'demo-' if demo else ''}session-{sid}.csv"
                    return self.send(200, app.pick_store(demo).export(sid).encode("utf-8"), "text/csv; charset=utf-8",
                                     [("Content-Disposition", f'attachment; filename="{name}"')])
                return self.send(404, {"error": "not found"})
            except (ValueError, KeyError) as e:
                self.send(400, {"error": str(e)})
            except (BrokenPipeError, ConnectionError):
                pass
            except Exception as e:
                log.exception("request failed")
                self.send(500, {"error": f"Something went wrong: {e}"})

        def do_POST(self):
            if not self.local_host() or self.headers.get("X-LiveScan") != app.token:
                return self.send(403, {"error": "Reload this page and try again."})
            try:
                app.touched = time.monotonic()
                n = int(self.headers.get("Content-Length", 0))
                if n > 100_000:
                    return self.send(413, {"error": "too large"})
                b = json.loads(self.rfile.read(n) or b"{}")
                out = {"ok": True}
                if self.path == "/api/start":
                    app.start(b)
                elif self.path == "/api/stop":
                    if app.session:
                        app.session.stop()
                elif self.path == "/api/snapshot":
                    out = app.snap(b)
                elif self.path == "/api/calibrate":
                    app.calibrate(b)
                elif self.path == "/api/keywords":
                    out = {"keywords": app.set_keywords(b["words"])}
                elif self.path == "/api/seller":
                    if b.get("remove"):
                        app.store.hide_seller(int(b["id"]))
                    else:
                        out = {"id": app.store.save_seller(int(b["id"]) if b.get("id") else None, b.get("name", ""),
                                                           b.get("handle", ""), b.get("mine"))}
                elif self.path == "/api/session":
                    app.pick_store(b.get("demo")).set_seller(int(b["sid"]), int(b["seller"]) if b.get("seller") else None)
                elif self.path == "/api/updates":
                    if b.get("check"):
                        app.updates.note = "Checking…"
                        app.updates.now.set()
                    elif b.get("on"):
                        (app.root / update.OFF).unlink(missing_ok=True)
                    else:
                        (app.root / update.OFF).write_text("Delete this file to turn automatic updates back on.")
                elif self.path == "/api/storage":
                    if b.get("backup"):
                        if not guard.backup(app.data, guard.settings(app.store)["copies"]):
                            raise ValueError("The spare copy could not be made. Check that this PC has free space.")
                    else:
                        guard.set_settings(app.store, b["warn_gb"], b["copies"])
                    out = app.storage()
                elif self.path == "/api/listen":
                    app.ears.switch(b.get("on"))
                elif self.path == "/api/paid":
                    app.pick_store(b.get("demo")).set_paid(b.get("name", ""), b.get("cents"))
                elif self.path == "/api/name":
                    app.name_lots(b)
                elif self.path == "/api/claude":
                    app.claude.change(b)
                    out = app.claude.view()
                elif self.path == "/api/names":
                    out = app.load_names(b)
                elif self.path == "/api/review":
                    app.pick_store(b.get("demo")).review(int(b["sid"]), int(b["seq"]), b["action"], b.get("price"),
                                                         b.get("label"))
                else:
                    return self.send(404, {"error": "not found"})
                self.send(200, out)
            except sources.SourceError as e:
                self.send(400, {"error": str(e)})
            except (ValueError, KeyError, TypeError) as e:
                self.send(400, {"error": str(e)})
            except Exception as e:
                log.exception("request failed")
                self.send(500, {"error": f"Something went wrong: {e}"})

    class Server(ThreadingHTTPServer):
        # On Windows "reuse" lets two programs share a port, which mixes up their dashboards.
        allow_reuse_address = not sources.WINDOWS

    return Server(("127.0.0.1", app.port), Handler)
