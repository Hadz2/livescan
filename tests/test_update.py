"""Self-update from a downloaded zip."""
import zipfile

import pytest

from livescan import update


def make(path, version="9.0.0", extra=()):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("LiveScan/livescan/__init__.py", f'__version__ = "{version}"\n')
        z.writestr("LiveScan/requirements.txt", "same")
        for name, text in extra:
            z.writestr(name, text)
    return path


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "app"
    (r / "livescan").mkdir(parents=True)
    (r / "data").mkdir()
    (r / "livescan" / "__init__.py").write_text("old")
    (r / "requirements.txt").write_text("same")
    (r / "data" / "mine.txt").write_text("my scans")
    return r


def test_finds_only_the_newest_real_update(tmp_path):
    make(tmp_path / "LiveScan-v1.zip", "0.0.1")
    assert update.find([tmp_path]) is None                      # never goes backwards
    make(tmp_path / "LiveScan-a.zip", "9.9.0")
    best = make(tmp_path / "LiveScan-a (1).zip", "9.10.0")
    (tmp_path / "LiveScan-broken.zip").write_bytes(b"half a download")
    make(tmp_path / "Other.zip", "99.0.0")
    assert update.find([tmp_path, tmp_path / "missing"]) == ("9.10.0", best)


def test_installs_and_keeps_scans(tmp_path, root, monkeypatch):
    monkeypatch.setattr(update, "works", lambda f: True)
    update.install(make(tmp_path / "LiveScan.zip", extra=[("LiveScan/data/mine.txt", "wiped"), ("LiveScan/new.txt", "n")]), root)
    assert "9.0.0" in (root / "livescan" / "__init__.py").read_text() and (root / "new.txt").exists()
    assert (root / "data" / "mine.txt").read_text() == "my scans"


def test_failed_check_changes_nothing(tmp_path, root, monkeypatch):
    monkeypatch.setattr(update, "works", lambda f: False)
    with pytest.raises(ValueError):
        update.install(make(tmp_path / "LiveScan.zip"), root)
    assert (root / "livescan" / "__init__.py").read_text() == "old"


def test_failed_copy_puts_the_old_version_back(tmp_path, root, monkeypatch):
    monkeypatch.setattr(update, "works", lambda f: True)
    real, calls = update.copy, []

    def flaky(src, dst):
        calls.append(src.name)
        real(src, dst)
        if len(calls) == 1:
            raise OSError("file in use")

    monkeypatch.setattr(update, "copy", flaky)
    with pytest.raises(OSError):
        update.install(make(tmp_path / "LiveScan.zip"), root)
    assert calls == ["new", "old"] and (root / "livescan" / "__init__.py").read_text() == "old"


@pytest.mark.parametrize("name", ["LiveScan/../../evil.txt", "/evil.txt", "LiveScan/C:/evil.txt", "evil.txt"])
def test_refuses_files_outside_the_app(tmp_path, root, name):
    with pytest.raises(ValueError):
        update.install(make(tmp_path / "LiveScan.zip", extra=[(name, "x")]), root)


def test_deploy_from_an_edited_folder(tmp_path, root, monkeypatch):
    edited = update.workcopy(root)
    assert not (edited / "data").exists()
    (edited / "livescan" / "__init__.py").write_text("new")
    monkeypatch.setattr(update, "works", lambda f: False)
    with pytest.raises(ValueError):
        update.deploy(edited, root)
    assert (root / "livescan" / "__init__.py").read_text() == "old" and not (root / update.RESTART).exists()
    monkeypatch.setattr(update, "works", lambda f: True)
    update.deploy(edited, root)
    assert (root / "livescan" / "__init__.py").read_text() == "new" and (root / update.RESTART).exists()
    assert (root / "data" / "mine.txt").read_text() == "my scans"
    with pytest.raises(ValueError):
        update.deploy(root, root)
