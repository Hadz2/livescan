"""Updates from GitHub, against a pretend GitHub on this computer."""
import functools
import http.server
import io
import threading
import zipfile

import pytest
from test_update import root  # noqa: F401  (a pretend installed app)

from livescan import update


@pytest.fixture
def web(tmp_path, monkeypatch, root):  # noqa: F811
    site = tmp_path / "site"
    (root / "livescan" / "__init__.py").write_text('__version__ = "1.0.0"\n')
    monkeypatch.setattr(update, "SOURCE", "me/app")
    monkeypatch.setattr(update, "works", lambda f: True)

    def publish(version, extra=(), inside=None):
        raw = site / "me/app/main/livescan/__init__.py"
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_text(f'__version__ = "{version}"\n')
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("app-main/livescan/__init__.py", f'__version__ = "{inside or version}"\n')
            z.writestr("app-main/requirements.txt", "same")
            for n, t in extra:
                z.writestr(n, t)
        f = site / "me/app/zip/refs/heads/main"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(buf.getvalue())

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(site)))
    threading.Thread(target=s.serve_forever, daemon=True).start()
    for k in ("RAW", "ZIP"):
        monkeypatch.setattr(update, k, f"http://127.0.0.1:{s.server_port}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    yield publish
    s.shutdown()


def test_installs_newer_and_keeps_scans(web, root):  # noqa: F811
    web("1.1.0", [("app-main/data/mine.txt", "wiped"), ("app-main/new.txt", "n")])
    assert update.fetch(root) == "1.1.0" == update.installed(root)
    assert (root / "new.txt").exists() and (root / "data" / "mine.txt").read_text() == "my scans"
    assert update.fetch(root) is None


def test_same_or_older_is_left_alone(web, root):  # noqa: F811
    for v in ("1.0.0", "0.9.9"):
        web(v)
        assert update.newer(root) is None


def test_a_failing_version_is_not_tried_again_but_a_fix_is(web, root, monkeypatch):  # noqa: F811
    web("1.1.0")
    monkeypatch.setattr(update, "works", lambda f: False)
    with pytest.raises(ValueError):
        update.fetch(root)
    assert update.installed(root) == "1.0.0" and update.newer(root) is None
    web("1.1.1")
    assert update.newer(root) == "1.1.1"


def test_goes_back_when_the_new_one_will_not_open(web, root):  # noqa: F811
    web("1.1.0")
    update.fetch(root)
    stale = root / "livescan" / "__pycache__" / "x.pyc"
    stale.parent.mkdir()
    stale.write_bytes(b"")
    keep = root / ".venv" / "__pycache__" / "y.pyc"
    keep.parent.mkdir(parents=True)
    keep.write_bytes(b"")
    assert update.rollback("1.1.0", root) and update.installed(root) == "1.0.0" and update.newer(root) is None
    assert not stale.exists() and keep.exists()


def test_off_switch(web, root):  # noqa: F811
    web("1.1.0")
    (root / update.OFF).write_text("x")
    assert update.newer(root) is None


def test_half_published_and_unsafe_downloads_are_refused(web, root):  # noqa: F811
    web("1.1.0", inside="1.0.0")
    with pytest.raises(ValueError):
        update.fetch(root)
    web("1.2.0", [("app-main/../../evil.txt", "x")])
    with pytest.raises(ValueError):
        update.fetch(root)
    assert update.installed(root) == "1.0.0"


def test_offline_changes_nothing(root, monkeypatch):  # noqa: F811
    monkeypatch.setattr(update, "SOURCE", "me/app")
    monkeypatch.setattr(update, "RAW", "http://127.0.0.1:9")
    with pytest.raises(OSError):
        update.newer(root)
