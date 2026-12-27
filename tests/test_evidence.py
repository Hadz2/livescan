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
