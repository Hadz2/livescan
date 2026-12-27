"""The live, threaded path in real time with a stand-in for the screen."""
import time

import numpy as np
from helpers import on_canvas

from livescan.runner import Session
from livescan.sources import SourceError


class FakeScreen:
    live, label = True, "fake"

    def __init__(self, shots, each=3.0):
        self.shots, self.each, self.t0, self.rng = shots, each, None, np.random.default_rng(1)

    def grab(self):
        self.t0 = self.t0 or time.monotonic()
        i = int((time.monotonic() - self.t0) / self.each)
        if i >= len(self.shots):
            raise SourceError("The mirror window was closed or minimised.")
        f = self.shots[i].copy()
        f[300:500, 300:600] = self.rng.integers(0, 255, 3, dtype=np.uint8)
        return f

    def covered(self, box, trusted):
        return False


def test_live_session_then_window_closes(ocr, store, frames):
    shots = [on_canvas(f, (260, 40, 448, 973), (1280, 1080)) for f in frames]
    s = Session(ocr, store, FakeScreen(shots), "replay")
    time.sleep(14)
    mid = s.state()
    assert mid["health"] == "ready" and mid["stats"]["fps"] >= 3 and mid["stats"]["missed"] == 0
    assert mid["stats"]["lag"] < 2
    time.sleep(3.5)
    assert s.state()["health"] == "failed" and s.state()["running"]        # keeps retrying, Stop still works
    s.stop()
    assert s.done.is_set()
    lots = store.auctions(s.sid)[::-1]
    assert [(a["lot"], a["win_price"]) for a in lots] == [("558", 600), ("559", None)]
