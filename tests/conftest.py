import sys
from pathlib import Path

import cv2
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))


@pytest.fixture(scope="session")
def ocr():
    from livescan.readers import Ocr
    return Ocr()


@pytest.fixture(scope="session")
def frames():
    """Real screenshots in filename order. Names are used for ordering only."""
    found = sorted((ROOT / "evidence" / "frames").glob("*.jpeg"))
    if not found:
        pytest.skip("the real screenshots are private and not in this copy")
    return [cv2.imread(str(p)) for p in found]


@pytest.fixture
def store(tmp_path):
    from livescan.store import Store
    s = Store(tmp_path, demo=True)
    yield s
    s.close()
