"""Keeps LiveScan up to date from its own public GitHub page, or from a LiveScan zip in Downloads.

Every update is tested on this PC before it replaces anything. Scans are never touched, and nothing about them is sent:
the only thing that goes out is a plain request for the newest version.
"""
import ast
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from . import __version__

ROOT = Path(__file__).resolve().parent.parent
KEEP = {"data", ".venv", "models", "videos"}      # belongs to the user or this PC, so an update can't replace it
LIMIT = 300_000_000
RESTART = Path("data") / "restart-please"
SOURCE = "Hadz2/livescan"                         # owner/name on GitHub. Empty means no online updates
RAW, ZIP = "https://raw.githubusercontent.com", "https://codeload.github.com"
OFF, SKIP, PREVIOUS = (Path("data") / n for n in ("no-auto-updates", "update-skipped.json", "previous-version"))


def number(text):
    return tuple(int(n) for n in re.findall(r"\d+", text)[:3])


def version_in(path):
    """The version inside a LiveScan zip, or None if it isn't one."""
    try:
        with zipfile.ZipFile(path) as z:
            if sum(i.file_size for i in z.infolist()) > LIMIT:
                return None
            m = re.search(r'__version__ = ("[\d.]+")', z.read("LiveScan/livescan/__init__.py").decode())
            return ast.literal_eval(m[1]) if m else None
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return None


def find(folders):
    best = None
    for folder in dict.fromkeys(folders):
        try:
            zips = list(folder.glob("LiveScan*.zip"))
        except OSError:
            continue
        for p in zips:
            v = version_in(p)
            if v and number(v) > number(best[0] if best else __version__):
                best = (v, p)
    return best


def installed(root=ROOT):
    m = re.search(r'__version__ = "([\d.]+)"', (root / "livescan" / "__init__.py").read_text(encoding="utf-8"))
    return m[1] if m else ""


def _get(url, limit, wait):
    r = urllib.request.Request(url, headers={"User-Agent": "LiveScan-updater"})
    with urllib.request.urlopen(r, timeout=wait) as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError("the download is too big to be LiveScan")
    return data


def skip(version, root=ROOT, hours=3.0):
    """Leave this version alone for a while, so a bad one can't be tried over and over."""
    (root / "data").mkdir(exist_ok=True)
    (root / SKIP).write_text(json.dumps({"version": version, "until": time.time() + hours * 3600}))


def newer(root=ROOT):
    """The version waiting online if it should be installed now, else None. Raises OSError when offline."""
    if not SOURCE or (root / OFF).exists():
        return None
    text = _get(f"{RAW}/{SOURCE}/main/livescan/__init__.py", 20_000, 8).decode("utf-8", "replace")
    m = re.search(r'__version__ = "(\d+\.\d+\.\d+)"', text)
    if not m or number(m[1]) <= number(installed(root)):
        return None
    try:
        s = json.loads((root / SKIP).read_text())
        if s["version"] == m[1] and time.time() < s["until"]:
            return None
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return m[1]


def fetch(root=ROOT):
    """Install the version waiting online, if any. Returns its number. On any problem the current version stays."""
    v = newer(root)
    if not v:
        return None
    print(f"Getting LiveScan {v}...", flush=True)
    try:
        with tempfile.TemporaryDirectory(prefix="livescan-update-", ignore_cleanup_errors=True) as work:
            new, old, file = Path(work) / "new", Path(work) / "old", Path(work) / "update.zip"
            new.mkdir(), old.mkdir()
            file.write_bytes(_get(f"{ZIP}/{SOURCE}/zip/refs/heads/main", LIMIT, 60))
            with zipfile.ZipFile(file) as z:
                if sum(i.file_size for i in z.infolist()) > LIMIT:
                    raise ValueError("the download is too big to be LiveScan")
                top = PurePosixPath(z.namelist()[0]).parts[0]
            unpack(file, new, top)
            if number(installed(new)) <= number(installed(root)):
                raise ValueError("the new version is not ready yet")
            v = installed(new)
            swap(new, old, root)
            shutil.rmtree(root / PREVIOUS, ignore_errors=True)
            shutil.copytree(old, root / PREVIOUS)
    except Exception:
        skip(v, root)
        raise
    return v


def rollback(bad, root=ROOT):
    """Put back the version from before the last update, and never try the bad one again."""
    skip(bad, root, hours=24 * 3650)
    if not (root / PREVIOUS / "livescan" / "__init__.py").exists():
        return False
    changed = (root / PREVIOUS / "requirements.txt").read_bytes() != (root / "requirements.txt").read_bytes()
    copy(root / PREVIOUS, root)
    if changed:
        libraries(root)
    return True


def unpack(path, to, top="LiveScan"):
    with zipfile.ZipFile(path) as z:
        if z.testzip():
            raise ValueError("the download is damaged")
        for i in z.infolist():
            p = PurePosixPath(i.filename.replace("\\", "/"))
            if i.is_dir():
                continue
            if p.is_absolute() or ".." in p.parts or ":" in i.filename or p.parts[0] != top or len(p.parts) < 2:
                raise ValueError("the zip has files in unexpected places")
            if p.parts[1].lower().rstrip(". ") in KEEP:
                continue
            out = to.joinpath(*p.parts[1:])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(z.read(i))


def libraries(folder):
    return subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check",
                           "--only-binary=:all:", "-r", str(folder / "requirements.txt")]).returncode == 0


def works(folder):
    """Run the new version on the saved screenshots before it replaces anything."""
    r = subprocess.run([sys.executable, "-m", "livescan", "replay"], cwd=folder, capture_output=True, timeout=300)
    if r.returncode or b"lot 558: won" not in r.stdout:
        return False
    return subprocess.run([sys.executable, "-c", "import livescan.server, livescan.reports, livescan.ears"], cwd=folder,
                          capture_output=True, timeout=120).returncode == 0


def copy(src, dst):
    for f in src.rglob("*"):
        if f.is_file() and "__pycache__" not in f.parts:
            out = dst / f.relative_to(src)
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, out)
    # Python reuses compiled files when a source file has the same size and second, so old ones must go.
    for f in list(dst.rglob("__pycache__")) if (dst / "livescan").exists() else []:
        if not KEEP & {p.lower() for p in f.relative_to(dst).parts}:
            shutil.rmtree(f, ignore_errors=True)


def install(path, root=ROOT):
    with tempfile.TemporaryDirectory(prefix="livescan-update-", ignore_cleanup_errors=True) as work:
        new, old = Path(work) / "new", Path(work) / "old"
        new.mkdir()
        old.mkdir()
        unpack(path, new)
        swap(new, old, root)


def deploy(folder, root=ROOT):
    """Install an edited copy of the app from a folder, then ask the running LiveScan to restart when it's free."""
    folder = Path(folder).resolve()
    if folder == root or not (folder / "livescan" / "__init__.py").exists():
        raise ValueError("give the folder that holds the edited copy, not the app itself")
    with tempfile.TemporaryDirectory(prefix="livescan-deploy-", ignore_cleanup_errors=True) as work:
        new, old = Path(work) / "new", Path(work) / "old"
        old.mkdir()
        shutil.copytree(folder, new, ignore=lambda d, names: [n for n in names if n == "__pycache__" or (
            Path(d) == folder and (n.lower() in KEEP or n.endswith(".zip")))])
        swap(new, old, root)
    (root / "data").mkdir(exist_ok=True)
    (root / RESTART).write_text("deploy")


def workcopy(root=ROOT):
    """A fresh copy of the app to edit safely. The running app is not affected."""
    to = root / "data" / "work" / datetime.now().strftime("%Y%m%d-%H%M%S")
    shutil.copytree(root, to, ignore=lambda d, names: [n for n in names if n == "__pycache__" or (
        Path(d) == root and (n.lower() in KEEP or n.endswith(".zip")))])
    return to


def swap(new, old, root):
    """Test the new version, back up, then copy it in. The old version goes back if copying fails."""
    if not (new / "evidence" / "frames").exists() and (root / "evidence" / "frames").exists():
        shutil.copytree(root / "evidence", new / "evidence")      # the test pictures are private, so they never go online
    changed = (new / "requirements.txt").read_bytes() != (root / "requirements.txt").read_bytes()
    ok = not changed or libraries(new)
    print("Testing the new version...")
    if not ok or not works(new):
        if changed:
            libraries(root)
        raise ValueError("the new version did not pass its test" if ok else "a needed part could not be downloaded")
    db = root / "data" / "livescan.db"
    if db.exists():                                   # a spare copy of every scan, from just before the update
        a, b = sqlite3.connect(db), sqlite3.connect(root / "data" / "before-update.db")
        a.backup(b)
        a.close(), b.close()
    for f in new.rglob("*"):
        now = root / f.relative_to(new)
        if f.is_file() and now.is_file():
            (old / f.relative_to(new)).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(now, old / f.relative_to(new))
    try:
        copy(new, root)
    except OSError:
        copy(old, root)
        raise


def offer():
    """Ask once per start. Any problem leaves the current version in place."""
    found = find([Path.home() / "Downloads", ROOT.parent, ROOT.parent.parent])
    if not found:
        return
    v, path = found
    print(f"\nA newer LiveScan is in {path.parent.name}: {path.name} (version {v}, you have {__version__}).")
    print("Only install it if you downloaded it from your Claude chat.")
    if input("Press Enter to install it, or type N and press Enter to skip: ").strip().lower().startswith("n"):
        return
    try:
        install(path)
        print(f"Updated to {v}. Your scans are still here.\n")
    except Exception as e:
        print(f"The update was not installed: {e}. Opening the version you already have.\n")
