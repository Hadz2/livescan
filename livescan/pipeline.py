"""One pipeline for replay, video and live capture.

look()  - cheap, runs for every frame on the capture thread, only decides what is worth reading.
work()  - OCR, runs one job at a time in order.
Replay and tests call them back to back; live capture runs work() on its own thread.
"""
import json
import re
import threading
import time
from collections import deque
from difflib import SequenceMatcher

import cv2
import numpy as np

from . import layout
from .auction import Machine
from .health import Health
from .store import now
from .readers import KEYWORDS, Card, Reading, card_look, read_card, read_chat, read_viewers

MAX_CARD_JOBS = 12
BANNER_LOOKS, BANNER_EVERY = 4, 0.6       # read each banner a few times quickly, so one bad reading can be outvoted
CARD_RECHECK, VIEWER_EVERY, CHAT_EVERY, DETECT_EVERY = 2.0, 5.0, 1.5, 1.0
ENDED = re.compile(r"live\s*(has\s*)?ended|livevideoended|reconnecting|networkunstable|connectionlost", re.I)


SHOTS = 8                        # sharpest product photos kept per lot, at most one a second


def same_message(a, b, close):
    """The same chat line read twice, allowing for misread or cut-off letters."""
    m = SequenceMatcher(None, a, b, autojunk=False)
    if m.ratio() > 0.85:
        return True
    short = min(len(a), len(b))
    block = m.find_longest_match(0, len(a), 0, len(b)).size
    return close and short >= 12 and block >= 0.75 * short and short >= 0.6 * max(len(a), len(b))


def jpg(img, width=None, quality=85):
    if width and img.shape[1] > width:
        img = cv2.resize(img, (width, round(img.shape[0] * width / img.shape[1])), interpolation=cv2.INTER_AREA)
    return cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()


def sharpness(img):
    """How crisp the picture is where items are held. Moving or blurred items score low."""
    h, w = img.shape[:2]
    mid = cv2.cvtColor(img[int(h * .3):, int(w * .15):int(w * .85)], cv2.COLOR_BGR2GRAY)
    if min(mid.shape) < 20:
        return 0.0
    mid = cv2.resize(mid, (200, max(1, round(200 * mid.shape[0] / mid.shape[1]))), interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(mid, cv2.CV_32F).var())


class Pipeline:
    def __init__(self, ocr, store, session_id, live=True, label="screen", keywords=KEYWORDS, box=None, regions=None):
        self.ocr, self.store, self.sid, self.label = ocr, store, session_id, label
        self.keywords = keywords
        self.lock = threading.RLock()
        self.wake = threading.Condition(self.lock)
        self.health = Health(check_frozen=live)
        self.machine = Machine(self._auction_changed)
        self.manual = box is not None
        self.box, self.regions = box, layout.merged_regions(regions, box)
        self.custom = dict(regions or {})
        self.size = None
        self.frame = self.canon = None
        self.t = 0.0
        self.cards, self.slots = deque(), {}
        self.due = {"viewers": -99.0, "chat": -99.0, "detect": -99.0, "card": -99.0}
        self.prev_card = self.prev_small = self.prev_chat = None
        self.probed = -99.0
        self.held = deque(maxlen=200)      # readings taken before the feed is trusted
        self._tried_saved = False
        self.viewer_last = self.viewer_check = None
        self.shots = {}                    # lot sequence -> {second: (sharpness, slot)}
        self.views = deque(maxlen=45)      # sharpest [second, sharpness, picture] of each recent second
        self.recent_chat = deque(maxlen=60)
        self.latest = {"viewers": None, "buyers": None, "card": Card()}
        self.stats = {"captured": 0, "card_reads": 0, "missed": 0, "merged": 0, "worst": 0.0, "lag": 0.0, "ocr_ms": 0.0}
        self.times = deque(maxlen=60)
        store.gap(session_id, 0.0, "checking the feed")
        self.banner_looks = 0
        self.save_pictures = True          # turned off when the disk is almost full
        self.version = 0                   # bumps when the crop changes, so stale jobs are dropped

    # ---------------------------------------------------------------- capture side
    def look(self, frame, t):
        with self.lock:
            self.t, self.frame = t, frame
            self.stats["captured"] += 1
            self.times.append(time.monotonic())
            size = (frame.shape[1], frame.shape[0])
            if self.size is not None and size != self.size:
                self._fail(t, "resized")
                self.box, self.manual, self.canon = None, False, None
                self.prev_card = self.prev_small = None
                self.views.clear()
                self.version += 1
            self.size = size
            if self.box is None and not self.manual:
                self._load_calibration()
            if self.box is None:
                reason = self.health.tick(t, layout.is_blank(frame), True, have_box=False)
                if reason:
                    self._fail(t, reason)
                self._slot("detect", frame, t, DETECT_EVERY)
                return
            if self.health.started is None:
                self.health.restart(t)
            canon = self.canon = layout.normalise(frame, self.box)
            small = cv2.cvtColor(cv2.resize(canon, (88, 192), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
            moved = self.prev_small is None or float(cv2.absdiff(small, self.prev_small).mean()) > 0.15
            if moved:
                self.prev_small = small
            reason = self.health.tick(t, layout.is_blank(canon), moved)
            if reason:
                self._fail(t, reason)
            if self.health.state == "failed" and self.health.reason in ("unreadable", "ended") and not self.manual:
                self._slot("detect", frame, t, 2.0)
            if layout.is_blank(canon):
                return
            self._view(frame, t)
            card = layout.region(canon, self.regions, "card")
            changed = self.prev_card is None or self.prev_card.shape != card.shape or \
                int((cv2.absdiff(card, self.prev_card).max(axis=2) > 45).sum()) >= 14
            every = BANNER_EVERY if 0 < self.banner_looks < BANNER_LOOKS else CARD_RECHECK
            if changed or t - self.due["card"] >= every - 0.05:
                self.prev_card, self.due["card"] = card.copy(), t
                self._queue_card(canon, card, t)
            ready = self.health.state == "ready"
            self._slot("viewers", layout.region(canon, self.regions, "viewers"), t, VIEWER_EVERY if ready else 1.0)
            chat = layout.region(canon, self.regions, "comments")
            same = self.prev_chat is not None and self.prev_chat[0].shape == chat.shape and \
                t - self.prev_chat[1] < 10 and float(cv2.absdiff(chat, self.prev_chat[0]).mean()) < 0.3
            if not same and self._slot("chat", chat, t, CHAT_EVERY):
                self.prev_chat = (chat.copy(), t)

    def _view(self, frame, t):
        """Remember the sharpest look at the item each second, in the screen's own pixels."""
        x, y, w, h = self.box
        a, b, c, d = self.regions["product"]
        fh, fw = frame.shape[:2]
        x0, x1 = max(0, round(x + a * w)), min(fw, round(x + c * w))
        y0, y1 = max(0, round(y + b * h)), min(fh, round(y + d * h))
        if x1 - x0 < 60 or y1 - y0 < 60:
            return
        img = frame[y0:y1, x0:x1]
        ipad, sharp, sec = layout.is_ipad(self.box), sharpness(img), int(t)
        # Saved pictures keep the chat, and what reads or sends them later knows where it is, unless the user moved the area.
        moved = ipad and self.regions["product"] != layout.IPAD["product"]
        keep = (lambda: layout.hide_text(img.copy(), self.regions, self.box)) if moved else img.copy
        if self.views and self.views[-1][0] == sec:
            if sharp > self.views[-1][1]:
                self.views[-1][1:] = [sharp, keep(), ipad]
        else:
            self.views.append([sec, sharp, keep(), ipad])

    def _slot(self, name, img, t, every):
        """Low-priority work keeps only the newest frame."""
        if t - self.due[name] >= every:
            self.due[name] = t
            self.slots[name] = (img.copy(), t, self.version)
            self.wake.notify()
            return True
        return False

    def _queue_card(self, canon, card, t):
        banner = card_look(card) == "banner_like"
        self.banner_looks = self.banner_looks + 1 if banner else 0
        product = None if banner else layout.hide_text(layout.region(canon, self.regions, "product").copy(), self.regions, self.box)
        if not banner and len(self.cards) > 3 and not self.cards[-1]["banner"]:
            self.cards.pop()              # a slow PC reads the newest bid instead of falling behind on every one. Banners always stay
            self.stats["merged"] += 1
        if len(self.cards) >= MAX_CARD_JOBS:
            # Never drop a possible winner banner while an ordinary bid frame can go instead.
            victim = next((j for j in self.cards if not j["banner"]), None)
            if victim is None and not banner:
                self.stats["missed"] += 1
                return
            self.cards.remove(victim) if victim else self.cards.popleft()
            self.stats["missed"] += 1
        self.cards.append({"t": t, "card": card.copy(), "product": product, "banner": banner, "v": self.version})
        self.wake.notify()

    # ---------------------------------------------------------------- reading side
    def next_job(self):
        if self.cards:
            return "card", self.cards.popleft()
        for name in ("detect", "viewers", "chat"):
            if name in self.slots:
                return name, self.slots.pop(name)
        return None

    def work(self, wait=0.0):
        """Do one job. Returns False when there was nothing to do."""
        with self.wake:
            job = self.next_job()
            if job is None and wait:
                self.wake.wait(wait)
                job = self.next_job()
        if job is None:
            return False
        name, data = job
        t0 = time.perf_counter()
        getattr(self, "_do_" + name)(data)
        ms = (time.perf_counter() - t0) * 1000
        if name == "card":
            with self.lock:
                self.stats["card_reads"] += 1
                self.stats["ocr_ms"] = 0.8 * (self.stats["ocr_ms"] or ms) + 0.2 * ms
                self.stats["lag"] = max(0.0, self.t - data["t"])
                self.stats["worst"] = max(self.stats["worst"], self.stats["lag"])
        return True

    def drain(self):
        while self.work():
            pass

    def _do_card(self, job):
        card = read_card(self.ocr, job["card"])
        with self.lock:
            if job["v"] != self.version:
                return
            t = job["t"]
            self.latest["card"] = card
            images = (jpg(job["product"], 480) if job["product"] is not None else None, jpg(job["card"], quality=92))
            card.images = images
            self._emit(lambda: self._observe(t, card))
            if card.kind in ("active", "win", "no_sale", "giveaway", "other") and (card.conf >= 0.8 or card.kind == "other"):
                self._credible(t, "card", card.kind)

    def _do_viewers(self, slot):
        img, t, v = slot
        r = read_viewers(self.ocr, img, layout.text_width(self.box))
        with self.lock:
            if v != self.version:
                return
            if r.status == "ok":
                old = self.viewer_last
                wild = old is not None and old >= 10 and not old / 2 <= r.value <= old * 2
                if wild and (self.viewer_check is None or abs(self.viewer_check - r.value) > r.value * 0.2):
                    self.viewer_check = r.value          # wait for a second reading to agree
                    r = Reading(raw=r.raw, conf=r.conf, status="low_conf")
                else:
                    self.viewer_last, self.viewer_check = r.value, None
            self.latest["viewers"] = r
            self._emit(lambda: self._save(t, "viewers", r))
            if r.status == "ok":
                self._credible(t, "viewers")

    def _do_chat(self, slot):
        img, t, v = slot
        bought, lines = read_chat(self.ocr, img, self.keywords, layout.text_width(self.box))
        with self.lock:
            if v != self.version:
                return
            if bought.status != "missing":
                self.latest["buyers"] = bought
                self._emit(lambda: self._save(t, "buyers_cumulative", bought))
            self._emit(lambda: self._chat(t, lines))
        if self.health.state == "failed" and self.canon is not None and t - self.probed >= 4:
            self.probed = t
            text = "".join(r[0] for r in self.ocr.find(self.canon)).replace(" ", "")
            if ENDED.search(text):
                with self.lock:
                    self.health.fail(t, "ended")

    def _do_detect(self, slot):
        frame, t, v = slot
        best, score = None, 0
        for box in layout.candidates(frame):
            canon = layout.normalise(frame, box)
            got, places = 0, layout.regions_for(box)
            if read_viewers(self.ocr, layout.region(canon, places, "viewers"), layout.text_width(box)).status == "ok":
                got += 1
            if read_card(self.ocr, layout.region(canon, places, "card")).kind in ("active", "win", "no_sale"):
                got += 1
            if got > score:
                best, score = box, got
            if got == 2:
                break
        with self.lock:
            if v == self.version and best and not self.manual and best != self.box:
                self.set_box(best, manual=False)

    # ---------------------------------------------------------------- trust
    def _credible(self, t, what, kind=""):
        if self.health.credible(t, what, kind):
            self.store.gap_end(self.sid, t)
            self._save_calibration()
            held, self.held = list(self.held), deque(maxlen=200)
            for fn in held:
                fn()

    def _emit(self, fn):
        """Record now if trusted, otherwise hold until the feed proves itself (or drop on failure)."""
        fn() if self.health.state == "ready" else self.held.append(fn)

    def _fail(self, t, reason):
        if reason == "unreadable" and self.health.state == "failed" and self.health.reason == "ended":
            return
        self.held.clear()
        if self.health.fail(t, reason):
            self.store.gap(self.sid, t, reason)
            self.machine.interrupt(t, reason)

    def source_problem(self, reason):
        with self.lock:
            self._fail(self.t, reason)

    # ---------------------------------------------------------------- recording
    def _save(self, t, field, r):
        self.store.reading(self.sid, t, field, r.value, r.raw, round(r.conf, 3), r.status)

    def _observe(self, t, card):
        raw = " / ".join(r["text"] for r in card.raw)
        if card.kind == "none":
            self.store.reading(self.sid, t, "card", None, "", None, "missing")
        else:
            ok = card.kind != "unreadable" and card.conf >= 0.8
            self.store.reading(self.sid, t, "card_" + card.kind, card.price if ok else None, raw,
                               round(card.conf, 3), "ok" if ok else "low_conf")
        self.machine.observe(t, card)

    def _auction_changed(self, a, what, card=None):
        # The product photo comes only from bid frames, so it always predates the banner.
        product, banner = card.images if card else (None, None)
        if not self.save_pictures:
            product = banner = None
        if product and what == "active":
            if a.seq not in self.shots:
                self._keep_extra(a, "before", a.first_t - 6, a.first_t - .5)
            self._keep_shots(a)
        if banner and what == "banner":
            self._keep_extra(a, "after", a.end_t - 1, a.end_t + 1)
        self.store.auction(self.sid, a, product=product if what == "active" else None,
                           banner=banner if what == "banner" else None)

    def _keep_extra(self, a, name, start, end):
        """One look from just before bidding opened and one from the banner. Hosts often hold the item up best then, but it
        can be a different item, so these are kept as evidence only and never used to name or match a product."""
        near = [v for v in self.views if start <= v[0] + .5 <= end]
        if near:
            self.store.save_image(self.sid, a.seq, name, jpg(max(near, key=lambda v: v[1])[2], quality=90))

    def _keep_shots(self, a):
        """Save this lot's sharpest pictures, replacing a blurrier one once there are enough."""
        have = self.shots.get(a.seq, {})
        self.shots = {a.seq: have}
        for sec, sharp, img, ipad in list(self.views):
            if not a.first_t - .5 <= sec + .5 <= a.last_t + 1 or sharp <= have.get(sec, (0, 0))[0]:
                continue
            if sec in have:
                slot = have[sec][1]
            elif len(have) < SHOTS:
                slot = len(have)
            else:
                worst = min(have, key=lambda s: have[s][0])
                if sharp < have[worst][0] * 1.1:
                    continue
                slot = have.pop(worst)[1]
            have[sec] = (sharp, slot)
            self.store.save_image(self.sid, a.seq, f"shot{slot}" + ("-ipad" if ipad else ""), jpg(img, quality=93))

    def _chat(self, t, lines):
        for ln in lines:
            key = re.sub(r"\W+", "", ln["text"]).lower()
            old = next((c for c in reversed(self.recent_chat)
                        if t - c["seen"] < 60 and same_message(c["key"], key, t - c["seen"] < 10)), None)
            if old:
                old["seen"] = t
                if old["id"] and len(key) > len(old["key"]) and ln["conf"] >= 0.9:
                    old["key"] = key                   # keep the more complete reading
                    self.store.x("UPDATE requests SET text=? WHERE id=?", (ln["text"], old["id"]))
                    self.store.tag(old["id"], ln["text"], self.keywords)
                if old["id"]:
                    self.store.x("UPDATE requests SET last_offset=? WHERE id=?", (t, old["id"]))
                continue
            rid = None
            if ln["words"]:
                rid = self.store.request(self.sid, t, ln["text"], ln["conf"], ln["keywords"], ln["kind"], ln["words"], ln["avoid"])
            self.recent_chat.append({"key": key, "seen": t, "id": rid})

    # ---------------------------------------------------------------- calibration
    def _key(self):
        return f"{self.label}|{self.size[0]}x{self.size[1]}"

    def _load_calibration(self):
        row = self.store.q("SELECT * FROM calibrations WHERE key=?", (self._key(),))
        if row and not self._tried_saved:
            self._tried_saved = True
            self.custom = json.loads(row[0]["regions"])
            self.box = tuple(json.loads(row[0]["box"]))
            self.set_box(self.box, manual=False)

    def _save_calibration(self):
        self.store.x("INSERT OR REPLACE INTO calibrations VALUES(?,?,?,?,?)",
                     (self._key(), json.dumps(self.box), json.dumps(self.custom), int(self.manual), now()))

    def set_box(self, box, manual, regions=None):
        with self.lock:
            if self.health.state == "ready":        # the user moved the crop mid-session
                self.store.gap(self.sid, self.t, "recalibrated")
                self.machine.interrupt(self.t, "recalibrated")
                self.health.state = "validating"
            other = self.box is not None and layout.is_ipad(self.box) != layout.is_ipad(box)
            self.box, self.manual = tuple(int(v) for v in box), manual
            if other and regions is None:              # places set for a phone mean nothing on an iPad
                self.custom = {}
            if regions is not None:
                self.custom = regions
            self.regions = layout.merged_regions(self.custom, self.box)
            self.version += 1
            self.cards.clear()
            self.held.clear()
            self.slots.clear()
            self.views.clear()
            self.prev_card = self.prev_small = self.prev_chat = None
            self.due.update(viewers=-99.0, chat=-99.0, card=-99.0)
            self.health.restart(self.t)

    def auto(self):
        with self.lock:
            self.manual, self.box, self.custom, self.canon = False, None, {}, None
            self._tried_saved = True
            self.regions = layout.merged_regions()
            self.version += 1
            self.due["detect"] = -99.0
            if self.health.state == "ready":
                self.store.gap(self.sid, self.t, "recalibrated")
                self.machine.interrupt(self.t, "recalibrated")
            self.health.state, self.health.message = "waiting", "Finding the phone again."
            self.health.started = None

    def finish(self):
        with self.lock:
            self.held.clear()
            self.machine.finish(self.t)
            self.store.reading(self.sid, self.t, "missed_frames", self.stats["missed"], f"{self.stats['card_reads']} card reads, at most {self.stats['worst']:.1f}s behind")
            self.store.reading(self.sid, self.t, "merged_frames", self.stats["merged"], "older bid pictures replaced by a newer one")
            if self.box:
                self.store.reading(self.sid, self.t, "phone_width", layout.text_width(self.box))

    def fps(self):
        with self.lock:
            ts = [x for x in self.times if time.monotonic() - x < 10]
        return (len(ts) - 1) / (ts[-1] - ts[0]) if len(ts) > 2 and ts[-1] > ts[0] else 0.0
