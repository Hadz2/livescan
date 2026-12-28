"""SQLite storage. Raw readings are never edited; corrections live in their own table."""
import csv
import hashlib
import io
import json
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import words
from .auction import BANNER_HOLD, BANNER_REPEAT, doubts, same_name, verdict
from .readers import KEYWORDS, chat_meaning

CHICAGO = ZoneInfo("America/Chicago")
SCHEMA = """
CREATE TABLE IF NOT EXISTS sellers(id INTEGER PRIMARY KEY, name TEXT, handle TEXT UNIQUE, notes TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS categories(id INTEGER PRIMARY KEY, name TEXT UNIQUE, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY, mode TEXT NOT NULL, seller_id INTEGER, source TEXT,
  started_utc TEXT NOT NULL, ended_utc TEXT, last_offset REAL DEFAULT 0, status TEXT NOT NULL, note TEXT DEFAULT '',
  salt TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS readings(id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL, offset REAL NOT NULL,
  utc TEXT NOT NULL, field TEXT NOT NULL, value TEXT, raw TEXT, conf REAL, status TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS readings_by_session ON readings(session_id, field, offset);
CREATE TABLE IF NOT EXISTS auctions(session_id INTEGER, seq INTEGER, lot TEXT, title TEXT, state TEXT,
  start_price INTEGER, last_bid INTEGER, next_bid INTEGER, win_price INTEGER, win_conf REAL, winner_tag TEXT,
  shipping TEXT, first_offset REAL, last_offset REAL, end_offset REAL, end_utc TEXT, timer_first INTEGER,
  timer_max INTEGER, timer_last INTEGER, timer_resets TEXT, needs_review INTEGER, flags TEXT, raw_active TEXT,
  raw_banner TEXT, product_img TEXT, product_offset REAL, banner_img TEXT, banner_offset REAL,
  PRIMARY KEY(session_id, seq));
CREATE TABLE IF NOT EXISTS edits(id INTEGER PRIMARY KEY, session_id INTEGER, seq INTEGER, utc TEXT, field TEXT, value TEXT);
CREATE TABLE IF NOT EXISTS requests(id INTEGER PRIMARY KEY, session_id INTEGER, offset REAL, last_offset REAL,
  text TEXT, conf REAL, keywords TEXT);
CREATE TABLE IF NOT EXISTS photos(session_id INTEGER, seq INTEGER, vec BLOB, best TEXT, source TEXT,
  PRIMARY KEY(session_id, seq));
CREATE TABLE IF NOT EXISTS looks(session_id INTEGER, seq INTEGER, ver INTEGER, score REAL, text TEXT,
  PRIMARY KEY(session_id, seq));
CREATE TABLE IF NOT EXISTS speech(id INTEGER PRIMARY KEY, session_id INTEGER, start REAL, end REAL, text TEXT);
CREATE INDEX IF NOT EXISTS speech_by_session ON speech(session_id, start);
CREATE TABLE IF NOT EXISTS ai(session_id INTEGER, seq INTEGER, name TEXT, sure INTEGER, how TEXT, utc TEXT, PRIMARY KEY(session_id, seq));
CREATE TABLE IF NOT EXISTS asks(id INTEGER PRIMARY KEY, utc TEXT, model TEXT, usd REAL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS paid(name TEXT PRIMARY KEY, cents INTEGER, utc TEXT);
CREATE TABLE IF NOT EXISTS gaps(id INTEGER PRIMARY KEY, session_id INTEGER, start REAL, end REAL, reason TEXT);
CREATE TABLE IF NOT EXISTS calibrations(key TEXT PRIMARY KEY, box TEXT, regions TEXT, manual INTEGER, utc TEXT);
"""
SELLERS = []          # filled in by the user on the Settings tab
CHAT_RULES = "3"      # raise this to have saved chat sorted again. The messages themselves never change
OUTCOME = {"confirmed": "win", "unsold": "no_sale"}
CATEGORIES = ["Squishies", "Fragrance", "Makeup", "Clothing", "Electronics", "Other"]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def local(utc):
    return datetime.fromisoformat(utc).astimezone(CHICAGO).strftime("%Y-%m-%d %H:%M:%S") if utc else ""


def _copy(first, a):
    """Is this record only the banner of the sale before it, read a second time?"""
    if a["state"] != "won" or a["raw_active"] or a["banner_offset"] is None or first["banner_offset"] is None:
        return False
    who = lambda r: next((x["text"][:-4] for x in r["raw_banner"] if re.search(r"won!?$", x["text"], re.I)), "")
    gap, name, price = a["banner_offset"] - first["banner_offset"], same_name(who(first), who(a)), a["win_price"] == first["win_price"]
    return gap <= BANNER_REPEAT and price and name != "differ" or gap <= BANNER_HOLD and (price or name in ("same", "near"))


def safe_cell(v):
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


class Store:
    """mode 'live'/'video' use one database. Replays use a separate file so demo data can't mix in."""

    def __init__(self, folder, demo=False):
        self.dir = Path(folder)
        self.img = self.dir / ("evidence-replay" if demo else "evidence")
        self.img.mkdir(parents=True, exist_ok=True)
        self.demo, self.root = demo, Path(folder)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.dir / ("replay.db" if demo else "livescan.db"), check_same_thread=False,
                                  isolation_level=None)      # autocommit: every row is durable at once
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        if "kind" not in {r["name"] for r in self.q("PRAGMA table_info(requests)")}:     # scans from 0.1
            self.db.execute("ALTER TABLE requests ADD COLUMN kind TEXT DEFAULT 'request'")
        if "words" not in {r["name"] for r in self.q("PRAGMA table_info(requests)")}:    # scans from 0.2
            self.db.execute("ALTER TABLE requests ADD COLUMN words TEXT")
        if "avoid" not in {r["name"] for r in self.q("PRAGMA table_info(requests)")}:    # scans up to 0.9
            self.db.execute("ALTER TABLE requests ADD COLUMN avoid TEXT DEFAULT ''")
        if "reads" not in {r["name"] for r in self.q("PRAGMA table_info(auctions)")}:
            self.db.execute("ALTER TABLE auctions ADD COLUMN reads TEXT")                # every banner reading
        if "mine" not in {r["name"] for r in self.q("PRAGMA table_info(sellers)")}:
            self.db.execute("ALTER TABLE sellers ADD COLUMN mine INTEGER DEFAULT 0")
            self.db.execute("ALTER TABLE sellers ADD COLUMN hidden INTEGER DEFAULT 0")
        if not self.q("SELECT 1 FROM sellers LIMIT 1"):          # only once, so renamed sellers don't come back
            for s in SELLERS:
                self.db.execute("INSERT INTO sellers(name,handle) VALUES(?,?)", s)
        for r in self.q("SELECT id,text FROM requests WHERE words IS NULL"):
            self.x("UPDATE requests SET words=? WHERE id=?", (" ".join(words.split(r["text"])), r["id"]))
        if not self.q("SELECT 1 FROM settings WHERE key='chat_rules' AND value=?", (CHAT_RULES,)):
            self.retag(self.keywords())
            self.x("INSERT OR REPLACE INTO settings VALUES('chat_rules',?)", (CHAT_RULES,))
        if not self.q("SELECT 1 FROM categories LIMIT 1"):
            for c in CATEGORIES:
                self.db.execute("INSERT INTO categories(name) VALUES(?)", (c,))
        self.recovered = self._recover()

    def close(self):
        with self.lock:
            self.db.close()

    def q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def x(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args).lastrowid

    def _recover(self):
        """Close anything left open by a crash, keeping what was saved."""
        dead = self.q("SELECT id,last_offset FROM sessions WHERE ended_utc IS NULL")
        for s in dead:
            for a in self.q("SELECT seq,flags FROM auctions WHERE session_id=? AND state IN "
                            "('opening','bidding','close_pending')", (s["id"],)):
                flags = json.loads(a["flags"]) + ["app stopped before a result was seen"]
                self.x("UPDATE auctions SET state='interrupted',needs_review=1,flags=? WHERE session_id=? AND seq=?",
                       (json.dumps(flags), s["id"], a["seq"]))
            self.x("UPDATE gaps SET end=? WHERE session_id=? AND end IS NULL", (s["last_offset"], s["id"]))
            self.x("UPDATE sessions SET ended_utc=?,status='interrupted',note='App closed unexpectedly' WHERE id=?",
                   (now(), s["id"]))
        return [s["id"] for s in dead]

    def import_failed_scan(self, path):
        """Keep the first real scan on record as a capture failure, with no sales taken from it."""
        path = Path(path)
        if self.demo or not path.exists() or self.q("SELECT 1 FROM sessions WHERE source=?", (path.name,)):
            return
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        t = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
        seen = sum(1 for r in rows if r["active"])
        self.x("INSERT INTO sessions(mode,source,started_utc,ended_utc,last_offset,status,note,salt) "
               "VALUES('import',?,?,?,?,'capture_failure',?,'')",
               (path.name, t, t, float(rows[-1]["sec"]),
                f"{len(rows)} samples, {seen} partial bid reads, no trustworthy sales. Crop was misaligned. "
                "The date is the file date, not the scan time."))

    # ---- sessions
    def start(self, mode, source, seller_id=None):
        return self.x("INSERT INTO sessions(mode,source,seller_id,started_utc,status,salt) VALUES(?,?,?,?,'running',?)",
                      (mode, source, seller_id, now(), secrets.token_hex(8)))

    def end(self, sid, offset, status, note=""):
        self.x("UPDATE gaps SET end=? WHERE session_id=? AND end IS NULL", (offset, sid))
        self.x("UPDATE sessions SET ended_utc=?,last_offset=?,status=?,note=? WHERE id=?",
               (now(), offset, status, note, sid))

    def reading(self, sid, offset, field, value, raw="", conf=None, status="ok", utc=None):
        self.x("INSERT INTO readings(session_id,offset,utc,field,value,raw,conf,status) VALUES(?,?,?,?,?,?,?,?)",
               (sid, round(offset, 3), utc or now(), field, None if value is None else str(value), raw, conf, status))
        self.x("UPDATE sessions SET last_offset=MAX(last_offset,?) WHERE id=?", (offset, sid))

    def gap(self, sid, t, reason):
        if self.q("SELECT 1 FROM gaps WHERE session_id=? AND end IS NULL", (sid,)):
            return
        self.x("INSERT INTO gaps(session_id,start,reason) VALUES(?,?,?)", (sid, t, reason))

    def gap_end(self, sid, t):
        self.x("UPDATE gaps SET end=? WHERE session_id=? AND end IS NULL", (t, sid))

    def save_image(self, sid, seq, kind, jpg):
        folder = self.img / str(sid)
        folder.mkdir(exist_ok=True)
        name = f"{seq:05d}-{kind}.jpg"
        (folder / name).write_bytes(jpg)
        return f"{sid}/{name}"

    def auction(self, sid, a, product=None, banner=None):
        salt = self.q("SELECT salt FROM sessions WHERE id=?", (sid,))[0]["salt"]
        tag = ("W-" + hashlib.sha256((salt + a.winner).encode()).hexdigest()[:6]) if a.winner else None
        p = self.save_image(sid, a.seq, "product", product) if product else None
        b = self.save_image(sid, a.seq, "banner", banner) if banner else None
        row = dict(session_id=sid, seq=a.seq, lot=a.lot, title=a.title, state=a.state, start_price=a.start_price,
                   last_bid=a.last_bid, next_bid=a.next_bid, win_price=a.win_price, win_conf=a.win_conf,
                   winner_tag=tag, shipping=a.shipping, first_offset=a.first_t, last_offset=a.last_t,
                   end_offset=a.end_t, end_utc=now() if a.end_t is not None else None, timer_first=a.timer_first,
                   timer_max=a.timer_max, timer_last=a.timer_last, timer_resets=json.dumps(a.timer_resets),
                   needs_review=int(a.needs_review), flags=json.dumps(a.flags), raw_active=json.dumps(a.raw),
                   raw_banner=json.dumps(a.banner_raw), product_offset=a.product_t, banner_offset=a.banner_t,
                   product_img=p, banner_img=b, reads=json.dumps([{k: r[k] for k in ("t", "price", "conf", "person")} for r in a.reads]))
        # Pictures stay when nothing newer came with this update. The end time stays put unless bidding starts again.
        own = {"product_img": "COALESCE(excluded.product_img,auctions.product_img)",
               "banner_img": "COALESCE(excluded.banner_img,auctions.banner_img)",
               "end_utc": "CASE WHEN excluded.end_utc IS NULL THEN NULL ELSE COALESCE(auctions.end_utc,excluded.end_utc) END"}
        sets = ",".join(f"{k}={own.get(k, 'excluded.' + k)}" for k in row if k not in ("session_id", "seq"))
        self.x(f"INSERT INTO auctions({','.join(row)}) VALUES({','.join('?' * len(row))}) "
               f"ON CONFLICT(session_id,seq) DO UPDATE SET {sets}", tuple(row.values()))

    def request(self, sid, t, text, conf, keywords, kind="request", split=None, avoid=()):
        return self.x("INSERT INTO requests(session_id,offset,last_offset,text,conf,keywords,kind,words,avoid) "
                      "VALUES(?,?,?,?,?,?,?,?,?)",
                      (sid, t, t, text, conf, "|".join(keywords), kind,
                       " ".join(words.split(text)) if split is None else split, "|".join(avoid)))

    def tag(self, rid, text, keywords):
        """Work out again what a saved message asks for. The message itself is not changed."""
        parts = words.split(text)
        kind, want, avoid = chat_meaning(text, parts, keywords)
        self.x("UPDATE requests SET keywords=?,kind=?,words=?,avoid=? WHERE id=?",
               ("|".join(want), kind, " ".join(parts), "|".join(avoid), rid))

    def retag(self, keywords):
        with self.lock:                                          # one transaction, so old scans update quickly
            self.db.execute("BEGIN")
            try:
                for r in self.q("SELECT id,text FROM requests"):
                    self.tag(r["id"], r["text"], keywords)
            finally:
                self.db.execute("COMMIT")

    # ---- things the user can change
    def keywords(self):
        r = self.q("SELECT value FROM settings WHERE key='keywords'")
        return json.loads(r[0]["value"]) if r else list(KEYWORDS)

    def set_keywords(self, items):
        clean = []
        for k in items:
            k = " ".join(re.sub(r"[^\w\s]", " ", str(k).lower()).split())[:40]
            if len(k) >= 2 and k not in clean:
                clean.append(k)
        if len(clean) > 200:
            raise ValueError("That's too many words. Keep it under 200.")
        self.x("INSERT OR REPLACE INTO settings VALUES('keywords',?)", (json.dumps(clean),))
        self.retag(clean)
        return clean

    def save_seller(self, sid, name, handle, mine):
        name, handle = str(name).strip()[:80], str(handle).strip().lstrip("@").strip().lower()[:80]
        if not name:
            raise ValueError("Give the seller a name.")
        handle = "@" + handle if handle else None
        dup = self.q("SELECT id,hidden FROM sellers WHERE handle=? AND id!=?", (handle, sid or 0))
        if dup and not dup[0]["hidden"]:
            raise ValueError("You already have a seller with that @name.")
        if dup and not sid:
            sid = dup[0]["id"]                                   # adding back a removed seller keeps their scans
        elif dup:
            raise ValueError("A removed seller has that @name. Add them again instead.")
        if sid:
            self.x("UPDATE sellers SET name=?,handle=?,mine=?,hidden=0 WHERE id=?", (name, handle, int(bool(mine)), sid))
            return sid
        return self.x("INSERT INTO sellers(name,handle,mine) VALUES(?,?,?)", (name, handle, int(bool(mine))))

    def hide_seller(self, sid):
        self.x("UPDATE sellers SET hidden=1 WHERE id=?", (sid,))

    def set_seller(self, session, seller):
        if seller and not self.q("SELECT 1 FROM sellers WHERE id=?", (seller,)):
            raise ValueError("That seller no longer exists.")
        self.x("UPDATE sessions SET seller_id=? WHERE id=?", (seller, session))

    def set_paid(self, name, cents):
        name = str(name).strip().lower()
        if not name:
            raise ValueError("Name the product first.")
        if cents is None:
            self.x("DELETE FROM paid WHERE name=?", (name,))
        elif isinstance(cents, int) and 0 <= cents < 10_000_000:
            self.x("INSERT OR REPLACE INTO paid VALUES(?,?,?)", (name, cents, now()))
        else:
            raise ValueError("Enter what you paid as a dollar amount.")

    # ---- review and reports
    def review(self, sid, seq, action, price=None, label=None):
        if not self.q("SELECT 1 FROM auctions WHERE session_id=? AND seq=?", (sid, seq)):
            raise ValueError("That lot no longer exists.")
        edits = []
        if action == "win":
            if not isinstance(price, int) or not 0 < price < 10_000_000:
                raise ValueError("Enter the winning price first.")
            edits = [("outcome", "win"), ("price", price)]
        elif action in ("no_sale", "reject", "giveaway", "duplicate"):
            edits = [("outcome", action)]
        elif action != "label":
            raise ValueError("Unknown review action.")
        if label is not None:
            edits.append(("label", label[:200]))
        for f, v in edits:
            self.x("INSERT INTO edits(session_id,seq,utc,field,value) VALUES(?,?,?,?,?)", (sid, seq, now(), f, str(v)))

    def auctions(self, sid):
        edits = {}
        for e in self.q("SELECT seq,field,value FROM edits WHERE session_id=? ORDER BY id", (sid,)):
            edits.setdefault(e["seq"], {})[e["field"]] = e["value"]
        out, copies = [], {}
        rows = self.q("SELECT * FROM auctions WHERE session_id=? ORDER BY seq DESC", (sid,))
        for a in rows:
            for k in ("flags", "timer_resets", "raw_active", "raw_banner", "reads"):
                a[k] = json.loads(a[k]) if a[k] else [] if k != "reads" else None
        old = None
        for a in reversed(rows):
            if old and a["reads"] is None and _copy(old, a):     # split by 0.9 or earlier. Kept, but not a second sale
                copies[a["seq"]] = old["seq"]
                old = {**old, "banner_offset": a["banner_offset"]}
            else:
                old = a if a["state"] == "won" else None
        for a in rows:
            e = edits.get(a["seq"], {})
            a["label"] = e.get("label", "")
            a["reviewed"] = "outcome" in e
            if "outcome" in e:
                a["outcome"] = {"reject": "rejected"}.get(e["outcome"], e["outcome"])
                a["final_price"] = int(e["price"]) if e["outcome"] == "win" else None
            else:
                v = "duplicate" if a["seq"] in copies else verdict(a["state"], a["flags"])
                a["outcome"] = OUTCOME.get(v, v)
                a["final_price"] = a["win_price"] if a["outcome"] == "win" else None
            a["doubts"] = {} if a["reviewed"] else doubts(a["flags"])
            a["copy_of"] = copies.get(a["seq"])
            out.append(a)
        return out

    def export(self, sid, names=True):
        s = self.q("SELECT s.*,l.name seller FROM sessions s LEFT JOIN sellers l ON l.id=s.seller_id WHERE s.id=?", (sid,))
        if not s:
            raise ValueError("That session doesn't exist.")
        s = s[0]
        dollars = lambda c: "" if c is None else f"{c / 100:.2f}"
        buf = io.StringIO(newline="")
        w = csv.writer(buf, quoting=csv.QUOTE_ALL)
        w.writerow(["session", "data_type", "seller", "sequence", "lot", "title", "product_label", "outcome",
                    "confirmed_winning_bid_usd", "banner_price_read_usd", "last_active_bid_usd", "starting_bid_usd",
                    "shipping_shown", "banner_confidence", "first_seen_sec", "ended_sec", "ended_chicago", "ended_utc",
                    "first_timer_seen", "max_timer_seen", "timer_resets", "winner_tag", "human_reviewed", "in_doubt", "flags",
                    "product_image", "banner_image", "banner_ocr"])
        for a in reversed(self.auctions(sid)):
            w.writerow([safe_cell(v) for v in (
                sid, "DEMO REPLAY" if self.demo else s["mode"], s["seller"], a["seq"], a["lot"], a["title"], a["label"],
                a["outcome"], dollars(a["final_price"]), dollars(a["win_price"]), dollars(a["last_bid"]),
                dollars(a["start_price"]), a["shipping"] or "unknown", a["win_conf"], a["first_offset"], a["end_offset"],
                local(a["end_utc"]), a["end_utc"], a["timer_first"], a["timer_max"], len(a["timer_resets"]),
                a["winner_tag"], "yes" if a["reviewed"] else "no", ", ".join(a["doubts"]), "; ".join(a["flags"]), a["product_img"],
                a["banner_img"], " / ".join(r["text"] for r in a["raw_banner"]) if names else "")])
        return "\ufeff" + buf.getvalue()
