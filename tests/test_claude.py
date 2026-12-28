"""Naming with Claude, using the real library against a pretend server on this PC. Nothing is sent out."""
import base64
import json
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer

import cv2
import numpy as np
import pytest
from livescan import claude, names, summary
from livescan.store import Store
from test_summary import fill, vec

KEY = "sk-ant-test-key-1234"


@pytest.fixture
def fake(monkeypatch):
    """Answers like Claude does. s.say(model, known) -> (name, sure), or a status number for an error."""
    s = types.SimpleNamespace(seen=[], say=lambda model, text: ("Prada Paradoxe EDP", True), stop="end_turn", tokens=(700, 60), error="problem")

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, body):
            b = json.dumps(body).encode()
            self.send_response(code)
            for k, v in (("Content-Type", "application/json"), ("Content-Length", str(len(b))), ("x-should-retry", "false")):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            ok = KEY in (self.headers.get("x-api-key"), (self.headers.get("Authorization") or "")[7:])
            self.reply(200 if ok else 401, {"id": "m", "type": "model", "display_name": "m", "created_at": "2026-01-01T00:00:00Z"} if ok else
                       {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}})

        def do_POST(self):
            b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            s.seen.append(b)
            got = s.say(b["model"], b["messages"][0]["content"][1]["text"])
            if isinstance(got, int):
                return self.reply(got, {"type": "error", "error": {"type": "e", "message": s.error}})
            self.reply(200, {"id": "x", "type": "message", "role": "assistant", "model": b["model"], "stop_reason": s.stop, "stop_sequence": None,
                             "content": [{"type": "thinking", "thinking": "", "signature": "x"},
                                         {"type": "text", "text": json.dumps({"name": got[0], "sure": got[1]})}],
                             "usage": {"input_tokens": s.tokens[0], "output_tokens": s.tokens[1]}})
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(claude, "URL", f"http://127.0.0.1:{srv.server_port}")
    yield s
    srv.shutdown()


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path)
    yield s
    s.close()


def scan(store, axes, names_=None):
    """A finished scan whose lots have a picture. Lots with the same axis look alike."""
    sid = fill(store, [(5 + i, ax, (names_ or {}).get(i, "")) for i, ax in enumerate(axes)])
    (store.img / str(sid)).mkdir(parents=True, exist_ok=True)
    for i in range(len(axes)):
        cv2.imwrite(str(store.img / str(sid) / f"{i + 1}.jpg"), np.full((600, 400, 3), 90, np.uint8))
        store.x("UPDATE photos SET source=?,best=? WHERE session_id=? AND seq=?", (f"{sid}/{i + 1}.jpg",) * 2 + (sid, i + 1))
        store.x("INSERT INTO looks VALUES(?,?,4,1,'[]')", (sid, i + 1))
    return sid


def worker(store, key=KEY):
    if key:
        (store.dir / "claude-key.txt").write_text(key)
    return claude.Claude(store, types.SimpleNamespace(ready=True, todo=lambda s: []), lambda: False)


def test_one_picture_per_product_and_never_twice(store, fake):
    sid = scan(store, [0, 0, 0, 1, 2], {4: "Mine"})
    fake.say = lambda model, text: (("Prada Paradoxe EDP", True), ("Gucci Flora", True))[len(fake.seen) - 1]
    w = worker(store)
    assert w.once() and len(fake.seen) == 2                            # three lookalikes, one other, and one already named
    assert "Mine" in fake.seen[0]["messages"][0]["content"][1]["text"]
    got = names.suggest(store, sid)
    assert [(got[i]["printed"], got[i]["sure"]) for i in (1, 2, 3, 4)] == [("Prada Paradoxe EDP", True)] + [("Prada Paradoxe EDP", False)] * 2 + [("Gucci Flora", True)]
    s = summary.build(store, [sid])
    assert {(p["name"], p["seen"]) for p in s["products"]} == {("Prada Paradoxe EDP", 3), ("Gucci Flora", 1), ("Mine", 1)}
    assert w.once() and len(fake.seen) == 2
    scan(store, [0, 0])                                                # the same product in a later live is free
    assert w.once() and len(fake.seen) == 2
    assert names.suggest(store, 2)[1]["printed"] == "Prada Paradoxe EDP" and not names.suggest(store, 2)[1]["sure"]


def test_only_the_cut_picture_and_names_are_sent(store, fake):
    sid = scan(store, [0])
    img = np.full((600, 400, 3), 90, np.uint8)
    img[:30], img[450:] = (0, 0, 255), (0, 0, 255)                     # gift banner and chat
    cv2.imwrite(str(store.img / str(sid) / "1.jpg"), img)
    store.x("UPDATE auctions SET winner_tag='W-secret',title='secret title'")
    assert worker(store).once()
    body = fake.seen[0]
    sent = cv2.imdecode(np.frombuffer(base64.b64decode(body["messages"][0]["content"][0]["source"]["data"]), np.uint8), 1)
    assert sent.shape[0] < 420 and sent[..., 2].max() < 130
    assert "secret" not in json.dumps(body) and set(body) == {"model", "max_tokens", "messages", "output_config"}


def test_cheap_first_then_the_better_one_only_when_unsure(store, fake):
    scan(store, [0])
    fake.say = lambda model, text: ("Some perfume", False) if model == claude.FIRST[0] else ("Miu Miu Twist", True)
    w = worker(store)
    assert w.once() and [b["model"] for b in fake.seen] == [claude.FIRST[0], claude.SECOND[0]]
    assert names.suggest(store, 1)[1]["printed"] == "Miu Miu Twist"
    want = (700 * claude.FIRST[1] + 60 * claude.FIRST[2] + 700 * claude.SECOND[1] + 60 * claude.SECOND[2]) / 1e6
    assert abs(w.spent() - want) < 1e-9


def test_an_answer_that_fights_the_box_is_not_sure(store, fake):
    w = worker(store)
    assert claude.clash("Gucci Flora", "Burberry EDT") and not claude.clash("D&G Light Blue", "Dolce & Gabbana") and not claude.clash("x", "")
    assert w.name(w.client(KEY), b"x", [], "Burberry") == ("Prada Paradoxe EDP", False) and len(fake.seen) == 2


def test_limit_is_never_passed(store, fake):
    scan(store, [0, 1, 2, 3])
    w = worker(store)
    w.change({"limit": "0"})
    with pytest.raises(claude.Stop, match="limit"):
        w.once()
    assert not fake.seen
    w.change({"limit": "0.05"})
    fake.say, fake.tokens = lambda model, text: ("", False), (3000, 1000)
    with pytest.raises(claude.Stop, match="limit"):
        w.once()
    assert 0 < w.spent() <= .05 and w.left > 0
    store.x("UPDATE asks SET utc='2020-01-01T00:00:00.000+00:00'")       # a new month starts at zero
    assert w.spent() == 0
    for bad in ("-1", "nan", "999"):
        with pytest.raises(ValueError):
            w.change({"limit": bad})


def test_problems_are_explained_and_nothing_is_marked_done(store, fake):
    scan(store, [0])
    w = worker(store)
    for code, error, want in ((401, "x", "didn't accept"), (400, "Your credit balance is too low", "out of credit"), (429, "x", "slow down"), (500, "x", "problem")):
        fake.say, fake.error = lambda m, t: code, error
        with pytest.raises(claude.Stop, match=want):
            w.once()
    assert not store.q("SELECT * FROM ai") and w.spent() == 0
    fake.say, fake.stop = lambda m, t: ("Cut off", True), "max_tokens"
    assert w.once() and store.q("SELECT name FROM ai") == [{"name": ""}]


def test_key_is_checked_kept_private_and_removed(store, fake):
    w = worker(store, None)
    assert not w.view()["on"]
    for bad, want in (("hello", "look like"), ("sk-ant-wrong", "didn't accept")):
        with pytest.raises(ValueError, match=want):
            w.change({"key": bad})
        assert not w.view()["on"]
    w.change({"key": " " + KEY + "\n"})
    v = w.view()
    assert v["on"] and v["end"] == "1234" and KEY not in json.dumps(v)
    assert not any(KEY in str(r) for r in store.q("SELECT * FROM settings"))
    w.change({"remove": True})
    assert not w.view()["on"] and not w.file.exists()


def test_worker_waits_for_a_scan_and_does_nothing_without_a_key(store, fake):
    import time
    scan(store, [0])
    w, busy = worker(store, None), [True]
    w.busy = lambda: busy[0]
    w.start()
    w.wake.set()
    time.sleep(.3)
    w.file.write_text(KEY)
    w.wake.set()
    time.sleep(.3)
    assert not fake.seen
    busy[0] = False
    w.wake.set()
    for _ in range(100):
        if w.done and not w.asking:
            break
        time.sleep(.05)
    assert w.done == 1 and w.left == 0 and len(fake.seen) == 1
    busy[0] = True
