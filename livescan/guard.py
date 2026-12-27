"""Looks after long scans: keeps Windows awake while one runs, watches free space, and keeps spare copies of the database.

Nothing here ever deletes a scan or a picture. Only old spare copies made by this file are removed.
"""
import logging
import re
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

log = logging.getLogger("livescan")
AWAKE, NORMAL = 0x80000000 | 0x1 | 0x2, 0x80000000        # continuous + system + display, and back to normal
GB = 1024 ** 3
STOP_PICTURES = 0.5 * GB          # below this, new pictures stop so prices, chat and results still fit
PER_HOUR = 0.15 * GB              # rough size of one busy hour, pictures included
DEFAULTS = {"warn_gb": 5.0, "copies": 7}
NAME = re.compile(r"livescan-\d{8}-\d{6}\.db")


class KeepAwake:
    """`with KeepAwake():` around a scan. Windows forgets the request by itself if the app dies.

    It must be entered and left on the same thread, and it can't stop a closed lid or a pressed power button.
    """
    def __init__(self, call=None):
        if call is None and sys.platform == "win32":
            import ctypes
            call = ctypes.windll.kernel32.SetThreadExecutionState
            call.argtypes, call.restype = [ctypes.c_uint], ctypes.c_uint
        self.call, self.on = call, False

    def __enter__(self):
        if self.call:
            self.on = bool(self.call(AWAKE))              # 0 means Windows refused
            if not self.on:
                log.warning("Windows did not accept the stay-awake request")
        return self

    def __exit__(self, *_):
        if self.call:
            self.call(NORMAL)
        self.on = False


def settings(store):
    out = dict(DEFAULTS)
    for k in out:
        r = store.q("SELECT value FROM settings WHERE key=?", ("guard_" + k,))
        if r:
            out[k] = type(out[k])(float(r[0]["value"]))
    return out


def set_settings(store, warn_gb, copies):
    warn_gb, copies = float(warn_gb), int(copies)
    if not (1 <= warn_gb <= 500 and 2 <= copies <= 60):
        raise ValueError("Use 1 to 500 GB for the warning and 2 to 60 spare copies.")
    for k, v in (("warn_gb", warn_gb), ("copies", copies)):
        store.x("INSERT OR REPLACE INTO settings VALUES(?,?)", ("guard_" + k, str(v)))


def space(folder, warn_gb=DEFAULTS["warn_gb"], free=None):
    """{"level": ok|low|full, "free_gb", "hours", "message"}"""
    free = shutil.disk_usage(folder).free if free is None else free
    level = "full" if free < STOP_PICTURES else "low" if free < warn_gb * GB else "ok"
    hours = int(max(0, free - STOP_PICTURES) / PER_HOUR)
    msg = ""
    if level == "low":
        msg = f"This PC is low on space: {free / GB:.1f} GB left, about {hours} hour{'s' * (hours != 1)} of scanning. Free some up soon."
    elif level == "full":
        msg = "This PC is almost full, so LiveScan stopped saving new pictures. Prices and results are still saved. Free up space now."
    return {"level": level, "free_gb": round(free / GB, 1), "hours": hours, "message": msg}


def size(folder):
    total = 0
    for f in Path(folder).rglob("*"):
        try:
            total += f.stat().st_size if f.is_file() else 0
        except OSError:
            pass
    return total


def copies(data):
    return sorted(f for f in (Path(data) / "backups").glob("livescan-*.db") if NAME.fullmatch(f.name))


def backup(data, keep=DEFAULTS["copies"]):
    """Copy the database while it is in use, check the copy, then drop the oldest copies. Pictures are not copied."""
    data = Path(data)
    src, folder = data / "livescan.db", data / "backups"
    if not src.exists():
        return None
    if shutil.disk_usage(data).free < src.stat().st_size * 2 + STOP_PICTURES:
        log.warning("no spare copy made: not enough free space")
        return None
    folder.mkdir(exist_ok=True)
    to = folder / f"livescan-{datetime.now():%Y%m%d-%H%M%S}.db"
    part = to.with_suffix(".part")
    try:
        part.unlink(missing_ok=True)
        a, b = sqlite3.connect(src), sqlite3.connect(part)
        try:
            a.backup(b)
            b.execute("PRAGMA journal_mode=DELETE")          # one whole file, nothing left beside it
            good = b.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        finally:
            a.close(), b.close()
        if not good:
            raise sqlite3.DatabaseError("the copy did not pass its check")      # older good copies stay
        part.replace(to)
    except Exception:
        log.exception("spare copy failed")
        part.unlink(missing_ok=True)
        return None
    have = copies(data)
    days = {f.name[9:17]: f for f in have}                   # newest copy of each day
    safe = set(have[-keep:]) | set(list(days.values())[-keep:])
    for old in have:
        if old not in safe:
            old.unlink(missing_ok=True)
    return to


def backup_if_due(data, keep=DEFAULTS["copies"], hours=20):
    have = copies(data)
    if have and datetime.now().timestamp() - have[-1].stat().st_mtime < hours * 3600:
        return None
    return backup(data, keep)
