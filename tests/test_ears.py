"""Listening. The process is replaced by a stand-in, so no sound card or speech reader is needed."""
import json
import sys
import threading
import time
from types import SimpleNamespace

from livescan import ears, listen, names

FAKE = """
import json,sys,time
words=json.loads(sys.stdin.readline())
t=time.time()
for m in ({"state":"listening"},{"loud":0.2},{"start":t-1,"end":t,"text":"this is the peach bun"},{"start":t-900,"end":t-890,"text":"before the scan"}):
    print(json.dumps(m),flush=True)
for line in sys.stdin:
    if line.strip()=="stop":
        print(json.dumps({"start":t,"end":t+1,"text":"last words"}),flush=True); break
"""


def wait(fn, secs=8):
    end = time.time() + secs
    while time.time() < end and not fn():
        time.sleep(.05)
    return fn()


def start(store, monkeypatch, script=FAKE):
    real = ears.subprocess.Popen
    monkeypatch.setattr(listen, "ready", lambda: True)
    monkeypatch.setattr(ears.subprocess, "Popen", lambda cmd, **k: real([sys.executable, "-c", script], **k))
    e = ears.Ears(store)
    s = SimpleNamespace(sid=store.start("live", "x"), wall=time.time() - 30, done=threading.Event())
    e.begin(s)
    return e, s


def test_words_are_saved_with_the_scan(store, monkeypatch):
    e, s = start(store, monkeypatch)
    rows = lambda: store.q("SELECT start,text FROM speech WHERE session_id=? ORDER BY id", (s.sid,))
    assert wait(lambda: rows()) and 27 < rows()[0]["start"] < 35
    assert wait(lambda: e.view()["state"] == "listening") and e.view()["last"] == "this is the peach bun"
    e.halt()
    assert wait(lambda: not e.busy())
    assert wait(lambda: [r["text"] for r in rows()] == ["this is the peach bun", "last words"])      # finishes, skips old talk


def test_a_crash_never_stops_the_scan(store, monkeypatch):
    e, s = start(store, monkeypatch, "import sys; sys.stdin.readline(); sys.exit(3)")
    assert wait(lambda: e.view()["state"] == "failed") and "scan itself is fine" in e.view()["note"]


def test_switch_is_remembered(store, monkeypatch):
    monkeypatch.setattr(listen, "ready", lambda: True)
    e = ears.Ears(store)
    assert e.on
    e.switch(False)
    assert not ears.Ears(store).on
    s = SimpleNamespace(sid=1, wall=0, done=threading.Event())
    e.begin(s)
    assert not e.busy()


def test_own_names_are_taught(store):
    sid = store.start("live", "x")
    store.x("INSERT INTO auctions(session_id,seq) VALUES(?,1)", (sid,))
    store.review(sid, 1, "label", label="Butterbear toast")
    assert names.teach(store)[0] == "Butterbear toast" and json.dumps(names.teach(store))
