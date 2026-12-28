"""Extra pictures and quick banner readings, through the real reading code."""
from helpers import play


def test_banner_read_several_times_and_extra_pictures_kept(ocr, store, frames):
    p, sid = play(ocr, store, frames)
    a = next(a for a in store.auctions(sid) if a["lot"] == "558")
    assert len(a["reads"]) >= 3 and {r["price"] for r in a["reads"]} == {600}
    names = sorted(f.name for f in (store.img / str(sid)).glob(f"{a['seq']:05d}-*.jpg"))
    assert any(n.endswith("-after.jpg") for n in names)
    two = sorted(f.name for f in (store.img / str(sid)).glob(f"{a['seq'] + 1:05d}-*.jpg"))
    assert any(n.endswith("-before.jpg") for n in two), (names, two)
    from livescan.photos import shots_of
    assert not [f for f in shots_of(store.img / str(sid), a["seq"]) if "before" in f.name or "after" in f.name]
    assert store.q("SELECT 1 FROM readings WHERE session_id=? AND field='phone_width'", (sid,))


def test_report_can_be_saved_before_photos_are_studied(tmp_path):
    import io, json, zipfile
    import cv2, numpy as np, pytest
    from livescan import reports
    from livescan.store import Store
    from test_summary import fill
    s, folder = Store(tmp_path), tmp_path / "reports" / "scan-1"
    running = s.start("live", "x")
    with pytest.raises(ValueError, match="still running"):
        reports.ready(s, running, folder)
    fill(s, [(5, None, ""), (6, None, "")])
    sid = running + 1
    f = s.save_image(sid, 1, "product", cv2.imencode(".jpg", np.full((90, 90, 3), 200, np.uint8))[1].tobytes())
    s.x("UPDATE auctions SET product_img=? WHERE session_id=? AND seq=1", (f, sid))
    reports.ready(s, sid, folder)
    z = zipfile.ZipFile(io.BytesIO(reports.pack(s, sid, folder)))
    assert {"summary.json", "lots.csv", "pictures-1.jpg"} <= set(z.namelist())
    got = json.loads(z.read("summary.json"))
    assert got["wins"] == 2 and got["stamp"].startswith("early")         # so the full report replaces it later
    s.close()
