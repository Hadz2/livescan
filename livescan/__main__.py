"""python -m livescan [run | replay | bench | check | model | start | update | workcopy | deploy]"""
import logging
import os
import platform
import sys
import threading
import time
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGAIN = 75           # exit code that asks start() to open LiveScan again


def already_open():
    """The dashboard address of a LiveScan that is already running, if any."""
    import json
    import socket
    import urllib.request
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for port in range(8765, 8775):
        with socket.socket() as s:
            if sys.platform == "win32":
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return None                          # first free port: this copy will use it
            except OSError:
                pass
        try:
            url = f"http://127.0.0.1:{port}/"
            with direct.open(url + "api/state", timeout=3) as r:
                if "ocr_error" in json.loads(r.read(100_000)):
                    return url
        except (OSError, ValueError):
            continue
    return None


def run():
    # A second copy would treat the first one's running scan as a crash, so just show the first one.
    url = already_open()
    if url:
        print(f"LiveScan is already running at {url}")
        if "--no-browser" not in sys.argv:
            webbrowser.open(url)
        return
    from .server import App, make_server
    app = App(ROOT)
    server = None
    for port in range(8765, 8775):
        try:
            app.port = port
            server = make_server(app)
            break
        except OSError:
            continue
    if server is None:
        sys.exit("LiveScan could not open its dashboard. Close other copies of LiveScan and try again.")
    url = f"http://127.0.0.1:{app.port}/"
    print(f"LiveScan is running at {url}\nKeep this window open. Press Ctrl+C here to quit.")
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    from .update import RESTART
    flag, again = ROOT / RESTART, threading.Event()
    flag.unlink(missing_ok=True)

    def watch():
        while True:
            time.sleep(2)
            if flag.exists() and (app.session is None or app.session.done.is_set()):
                with app.lock:                       # no scan can start from here on
                    if app.session is not None and not app.session.done.is_set():
                        continue
                    again.set()
                    app.closing = True               # stops photo and report work in this copy
                    server.shutdown()
                    return
    threading.Thread(target=watch, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    if again.is_set():
        flag.unlink(missing_ok=True)
        server.server_close()
        if os.environ.get("LIVESCAN_KEPT_OPEN") != "2":   # opened by an older launcher, which can't update us
            keep_open(["--no-browser"])
            return
        sys.exit(AGAIN)
    if app.session and not app.session.done.is_set():
        print("Saving the session...")
        app.session.stop()


def start():
    """What the desktop icon runs: install a downloaded update if there is one, then open LiveScan."""
    if not already_open():
        try:
            from .update import offer
            offer()
        except (EOFError, OSError) as e:
            print(f"Could not check for an update: {e}")
    keep_open(sys.argv[2:])


def keep_open(extra):
    """Run LiveScan, and run it again whenever it stops for an update. A new process each time picks up new code."""
    import subprocess
    from . import update                             # loaded now, so it still works if an update breaks the app
    try:
        while True:
            before = update.installed()
            if not already_open():
                subprocess.run([sys.executable, "-m", "livescan", "update"], cwd=ROOT)
            now, began = update.installed(), time.monotonic()
            code = subprocess.run([sys.executable, "-m", "livescan", "run", *extra], cwd=ROOT,
                                  env={**os.environ, "LIVESCAN_KEPT_OPEN": "2"}).returncode
            if code not in (0, AGAIN) and now != before and time.monotonic() - began < 60:
                print(f"Version {now} didn't open. Going back to {before}...", flush=True)
                if update.rollback(now):
                    continue
            if code != AGAIN:
                sys.exit(code)
            print("Restarting LiveScan...", flush=True)
            extra = ["--no-browser"]                 # the open dashboard page reloads itself
    except KeyboardInterrupt:
        pass


def fetch():
    """Get a newer version from GitHub, if there is one. Being offline is fine."""
    from . import update
    try:
        v = update.fetch()
        if v:
            print(f"Updated to {v}. Your scans are still here.", flush=True)
    except OSError:
        print("Couldn't check for updates. Opening the version you have.", flush=True)
    except Exception as e:
        logging.getLogger("livescan").exception("update failed")
        print(f"The update was not installed: {e}. Opening the version you have.", flush=True)


def deploy():
    from .update import deploy as go
    try:
        go(sys.argv[2])
    except IndexError:
        sys.exit("Usage: python -m livescan deploy <edited folder>")
    except Exception as e:
        sys.exit(f"Not deployed: {e}. The app was left as it was.")
    print("Deployed. If LiveScan is open it restarts by itself once no scan is running.")


def workcopy():
    from .update import workcopy as go
    print(go())


def replay():
    import shutil
    import tempfile
    from .readers import Ocr, money
    from .runner import Session
    from .sources import Replay
    from .store import Store
    folder = tempfile.mkdtemp(prefix="livescan-replay-")
    store = Store(folder, demo=True)
    s = Session(Ocr(), store, Replay(), "replay")
    s.done.wait()
    print("DEMO REPLAY of the bundled screenshots (timing is artificial)")
    for a in reversed(store.auctions(s.sid)):
        print(f"  lot {a['lot']}: {a['state']:<10} win {money(a['win_price']) or '-':<4} last bid {money(a['last_bid'])}"
              f"  shipping {a['shipping']}  flags: {'; '.join(a['flags']) or 'none'}")
    view = store.q("SELECT DISTINCT value FROM readings WHERE field='viewers' AND status='ok'")
    print("  viewers read:", ", ".join(r["value"] for r in view))
    print("  people bought (cumulative):", ", ".join(r["value"] for r in store.q(
        "SELECT DISTINCT value FROM readings WHERE field='buyers_cumulative' AND status='ok'")) or "none")
    print("  requests:", ", ".join(f"{r['text']} [{r['keywords']}]" for r in store.q("SELECT * FROM requests WHERE kind!='chat'")) or "none")
    if s.error:
        sys.exit(s.error)
    store.close()
    shutil.rmtree(folder, ignore_errors=True)


def bench():
    """Time OCR on this PC using the real frames, against their known text."""
    import cv2
    from . import layout
    from .readers import Ocr, read_card, read_chat, read_viewers
    from .sources import FRAMES
    truth = {"1355": (100, 125), "1356": (500, 120), "1357": (600, 120), "1358": (400, 118), "1359": (600, 119)}
    imgs = [(p.stem, cv2.imread(str(p))) for p in sorted(FRAMES.glob("*.jpeg"))]
    print(f"{platform.processor() or platform.machine()} | {platform.platform()} | Python {platform.python_version()}")
    for threads in (1, 2, 4):
        ocr = Ocr(threads)
        read_card(ocr, layout.region(layout.normalise(imgs[0][1], (0, 0, 707, 1536)), layout.REGIONS, "card"))
        ms, right = {"card": [], "viewers": [], "chat": []}, 0
        for _ in range(3):
            for name, im in imgs:
                canon = layout.normalise(im, (0, 0, im.shape[1], im.shape[0]))
                for part, fn in (("card", lambda c: read_card(ocr, c)), ("viewers", lambda c: read_viewers(ocr, c, 707)),
                                 ("comments", lambda c: read_chat(ocr, c))):
                    t = time.perf_counter()
                    r = fn(layout.region(canon, layout.REGIONS, part))
                    ms["chat" if part == "comments" else part].append((time.perf_counter() - t) * 1000)
                    right += part == "card" and r.price == truth[name][0]
                    right += part == "viewers" and r.value == truth[name][1]
        line = "  ".join(f"{k} {sorted(v)[len(v) // 2]:.0f} ms" for k, v in ms.items())
        print(f"RapidOCR, {threads} thread(s): {line}  exact {right}/30")
    print("Goal: card under 250 ms.")


def model():
    from .photos import download
    try:
        download()
        print("Photo matching is ready.")
    except Exception as e:
        print(f"Photo matching could not be downloaded ({e}).\nEverything else works. Run setup.bat again to retry.")


def accuracy():
    from .accuracy import main as go
    from .store import Store
    try:
        print(go(sys.argv[2:], ROOT / "data", lambda: Store(ROOT / "data")))
    except ValueError as e:
        sys.exit(str(e))


def check():
    from . import sources
    print(f"Windows build {platform.version()}" if sources.WINDOWS else f"{platform.platform()} (screen capture needs Windows)")
    try:
        for m in sources.list_monitors():
            f = sources.Screen(monitor=m["id"]).grab()
            print(f"Monitor {m['id']}: {f.shape[1]}x{f.shape[0]}, brightness {f.mean():.0f} ({'OK' if f.max() > 25 else 'BLANK'})")
    except Exception as e:
        print("Screen capture problem:", e)
    for w in sources.list_windows():
        print(f"Window: {w['title'][:60]}  {w['size'][0]}x{w['size'][1]}")


def main():
    logs = ROOT / "data" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[
        RotatingFileHandler(logs / "livescan.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")])
    from .sources import dpi_aware
    dpi_aware()
    cmd = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else "run"
    {"run": run, "replay": replay, "bench": bench, "check": check, "start": start, "update": fetch, "deploy": deploy, "workcopy": workcopy, "model": model, "accuracy": accuracy}.get(cmd, lambda: sys.exit(__doc__))()


if __name__ == "__main__":
    main()
