"""Runs one session at a time and reports its state."""
import logging
import threading
import time

from . import guard
from .pipeline import Pipeline
from .readers import money
from .sources import SourceError

log = logging.getLogger("livescan")
TARGET_FPS = 4.0
SPACE_EVERY, BACKUP_EVERY = 60.0, 3600.0


class Session:
    def __init__(self, ocr, store, source, mode, seller_id=None, box=None, description="", keywords=None, ears=None):
        self.source, self.store, self.mode = source, store, mode
        self.sid = store.start(mode, description or source.label, seller_id)
        self.pipe = Pipeline(ocr, store, self.sid, live=source.live, label=source.label, box=box,
                             keywords=store.keywords() if keywords is None else keywords)
        self.stop_flag, self.done = threading.Event(), threading.Event()
        self.error, self.progress = "", 0.0
        self.awake, self.space = False, None
        self.last_frame = time.monotonic()
        self.t0, self.wall = time.monotonic(), time.time()
        self.ears = ears
        target = self._live if source.live else self._offline
        self.threads = [threading.Thread(target=self._guard, args=(target,), daemon=True)]
        self.threads[0].start()

    def _guard(self, fn):
        status, note = "complete", ""
        try:
            fn()
            if self.stop_flag.is_set():
                note = "Stopped by user"
        except SourceError as e:
            status, note = "source_failed", str(e)
        except Exception as e:
            log.exception("session failed")
            status, note = "error", f"Unexpected problem: {e}"
        self.error = note if status != "complete" else ""
        try:
            self.pipe.finish()
            if status == "complete" and self.pipe.health.last_good is None:
                status, note = "capture_failure", "The auction screen was never readable."
            elif status == "complete" and not self.store.q(
                    "SELECT 1 FROM gaps WHERE session_id=? AND start=0 AND end IS NOT NULL", (self.sid,)):
                status, note = "capture_failure", "The feed never passed its checks, so nothing was counted."
            self.store.end(self.sid, self.pipe.t, status, note)
        except Exception:
            log.exception("could not close the session")
        if self.ears:
            self.ears.halt()
        self.done.set()
        if self.source.live and not self.store.demo:
            guard.backup(self.store.root, guard.settings(self.store)["copies"])

    def _offline(self):
        for t, frame in self.source.frames():
            if self.stop_flag.is_set():
                return
            self.pipe.look(frame, t)
            self.pipe.drain()
            self.last_frame = time.monotonic()
            self.progress = min(1.0, t / self.source.total) if self.source.total else 0.0
        self.progress = 1.0

    def _look_after(self, start):
        """Free space every minute and a spare database copy every hour, off the scanning thread."""
        while not self.stop_flag.wait(max(0.0, start + SPACE_EVERY - time.monotonic())):
            start = time.monotonic()
            try:
                self.check_space()
                if start - self.backed_up >= BACKUP_EVERY:
                    self.backed_up = start
                    guard.backup(self.store.root, guard.settings(self.store)["copies"])
            except Exception:
                log.exception("a routine check failed")

    def check_space(self):
        self.space = guard.space(self.store.root, guard.settings(self.store)["warn_gb"])
        self.pipe.save_pictures = self.space["level"] != "full"

    def _live(self):
        self.backed_up = time.monotonic()
        self.check_space()
        threading.Thread(target=self._look_after, args=(time.monotonic(),), daemon=True).start()
        with guard.KeepAwake() as k:              # only while scanning, and undone however the scan ends
            self.awake = k.on
            try:
                self._watch()
            finally:
                self.awake = False

    def _watch(self):
        reader = threading.Thread(target=self._read_loop, daemon=True)
        reader.start()
        if self.ears:
            self.ears.begin(self)
        bad_since, checked = None, 0.0
        while not self.stop_flag.is_set():
            start = time.monotonic()
            try:
                frame = self.source.grab()
                bad_since = None
            except SourceError as e:
                self.error = str(e)
                bad_since = bad_since or start
                with self.pipe.lock:
                    self.pipe.t = start - self.t0
                self.pipe.source_problem("lost")
                self.stop_flag.wait(1.0)          # keep retrying: windows can be restored, PCs unlocked
                continue
            t = start - self.t0
            self.pipe.look(frame, t)
            self.last_frame = start
            if start - checked > 1.0:
                checked = start
                if self.source.covered(self.pipe.box, self.pipe.health.state == "ready"):
                    self.pipe.source_problem("covered")
            if self.pipe.health.state == "ready":
                self.error = ""
            self.stop_flag.wait(max(0.0, 1 / TARGET_FPS - (time.monotonic() - start)))
        reader.join(timeout=10)

    def _read_loop(self):
        while not self.stop_flag.is_set():
            try:
                self.pipe.work(wait=0.25)
            except Exception:
                log.exception("a reading failed")
                time.sleep(0.2)
        end = time.monotonic() + 5                 # finish banners already captured
        while self.pipe.cards and time.monotonic() < end:
            self.pipe.work()

    def stop(self):
        self.stop_flag.set()
        self.done.wait(15)

    def state(self):
        p = self.pipe
        with p.lock:
            h, card = p.health, p.latest["card"]
            view = lambda r: None if r is None else {"value": r.value, "raw": r.raw, "conf": round(r.conf, 2),
                                                     "status": r.status}
            stalled = self.source.live and not self.done.is_set() and time.monotonic() - self.last_frame > 5
            return {
                "id": self.sid, "mode": self.mode, "running": not self.done.is_set(), "error": self.error,
                "awake": self.awake, "space": self.space,
                "progress": self.progress, "live": self.source.live, "t": round(p.t, 1),
                "health": "failed" if stalled else h.state,
                "message": "No new pictures are arriving. Check AirServer and the iPhone." if stalled else h.message,
                "feed": h.feed(p.t), "box": p.box, "size": p.size, "regions": p.regions, "manual": p.manual,
                "viewers": view(p.latest["viewers"]), "buyers": view(p.latest["buyers"]),
                "card": {"kind": card.kind, "price": money(card.price), "next": money(card.next_bid), "lot": card.lot,
                         "timer": card.timer, "shipping": card.shipping, "conf": round(card.conf, 2),
                         "starting": card.starting, "raw": card.raw, "problems": card.problems},
                "stats": {**p.stats, "fps": round(p.fps(), 1), "queue": len(p.cards)},
            }
