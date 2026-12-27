"""Starts and stops the listening process and saves what it hears next to the scan it belongs to."""
import json
import logging
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import listen, names

log = logging.getLogger("livescan")
ROOT = Path(__file__).resolve().parent.parent
QUIET, WAIT = 0.003, 30          # quieter than this for this many seconds means the LIVE can't be heard


class Ears:
    def __init__(self, store):
        self.store, self.lock = store, threading.Lock()
        self.on = not store.q("SELECT 1 FROM settings WHERE key='listen' AND value='off'")
        self.state, self.last, self.note = "", "", ""
        self.proc = self.session = None
        self.heard_at = 0.0
        self.getting = False
        if self.on:
            self.prepare()

    def prepare(self):
        """Get the speech reader the first time, without holding anything else up."""
        if self.getting or listen.ready():
            return
        self.getting = True

        def go():
            try:
                listen.download()
                self.note = ""
            except Exception as e:
                log.exception("speech download failed")
                self.note = f"The sound reader could not be downloaded ({type(e).__name__}). LiveScan tries again next time it opens."
            self.getting = False
            with self.lock:
                s = self.session
            if s and listen.ready() and self.on and not s.done.is_set():
                self.begin(s)
        threading.Thread(target=go, daemon=True).start()

    def switch(self, on):
        self.on = bool(on)
        self.store.x("INSERT OR REPLACE INTO settings VALUES('listen',?)", ("on" if on else "off",))
        if on:
            self.prepare()
            if self.session and not self.session.done.is_set():
                self.begin(self.session)
        else:
            self.halt()

    def begin(self, session):
        """session: a running live scan."""
        with self.lock:
            self.session = session
            if not self.on or not listen.ready() or (self.proc and self.proc.poll() is None):
                return
            self.state, self.last, self.note, self.heard_at = "starting", "", "", time.time()
            flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if sys.platform == "win32" else 0
            try:
                p = self.proc = subprocess.Popen(
                    [sys.executable, "-m", "livescan.listen"], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, text=True, encoding="utf-8", creationflags=flags,
                    start_new_session=sys.platform != "win32")
                p.stdin.write(json.dumps(names.teach(self.store)) + "\n")
                p.stdin.flush()
            except OSError as e:
                self.state, self.note = "failed", f"Listening could not start: {e}"
                return
        threading.Thread(target=self._follow, args=(p, session), daemon=True).start()

    def _follow(self, p, session):
        for line in p.stdout:
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if "text" in m:
                a, b = m["start"] - session.wall, m["end"] - session.wall
                if b > 0:
                    self.store.x("INSERT INTO speech(session_id,start,end,text) VALUES(?,?,?,?)",
                                 (session.sid, round(max(0, a), 2), round(b, 2), m["text"]))
                    self.last = m["text"]
            elif "loud" in m:
                if m["loud"] > QUIET:
                    self.heard_at = time.time()
                self.state = "listening" if time.time() - self.heard_at < WAIT else "silent"
            elif "problem" in m:
                self.state, self.note = "failed", "This PC's sound could not be read. Trying again."
                log.warning("listening: %s", m["problem"])
        p.wait()
        if self.proc is p:
            if self.state != "off" and p.returncode:
                log.warning("listening stopped with code %s", p.returncode)
                self.state, self.note = "failed", "Listening stopped. The scan itself is fine."
            else:
                self.state = ""

    def halt(self):
        """Finish the last sentence, then stop. Returns at once."""
        with self.lock:
            p, self.state = self.proc, "off"
        if p and p.poll() is None:
            try:
                p.stdin.write("stop\n")
                p.stdin.close()
            except OSError:
                pass

            def make_sure():
                try:
                    p.wait(25)
                except subprocess.TimeoutExpired:
                    p.kill()
            threading.Thread(target=make_sure, daemon=True).start()

    def busy(self):
        return bool(self.proc and self.proc.poll() is None)

    def view(self):
        note = self.note
        if self.on and self.getting:
            note = "Getting the sound reader, 77 MB, first time only…"
        elif self.state == "silent":
            note = "LiveScan can't hear the LIVE. Turn the sound on for the phone and AirServer."
        return {"on": self.on, "state": self.state, "last": self.last, "note": note}
