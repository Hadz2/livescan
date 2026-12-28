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


def test_one_file_for_claude_works_before_photos_are_studied(tmp_path):
    import json, re
    import cv2, numpy as np, pytest
    from livescan import reports
    from livescan.store import Store
    from test_summary import fill
    s = Store(tmp_path)
    running = s.start("live", "x")
    with pytest.raises(ValueError, match="still running"):
        reports.pack(s, running)
    fill(s, [(5, None, ""), (6, None, "")])
    sid = running + 1
    f = s.save_image(sid, 1, "product", cv2.imencode(".jpg", np.full((900, 900, 3), 200, np.uint8))[1].tobytes())
    s.x("UPDATE auctions SET product_img=? WHERE session_id=? AND seq=1", (f, sid))
    s.gap(sid, 1000.0, "frozen")
    s.x("INSERT INTO requests(session_id,offset,last_offset,text,kind,keywords,words,avoid) VALUES(?,1,1,'</script><b>hi','request','','hi','')", (sid,))
    name, page = reports.pack(s, sid)
    page = page.decode()
    data = json.loads(re.search(r'id="data">(.*?)</script>', page, re.S)[1])
    assert name.startswith("livescan-") and name.endswith(".html") and [a["final_price"] for a in data["lots"]] == [500, 600]
    assert "hadn't read the boxes of 2 lots" in page.replace("&#x27;", "'") and "image/jpeg;base64" in page and "</script><b>" not in page
    assert "the picture was frozen" in page and "until you pressed Stop" in page
    s.close()
