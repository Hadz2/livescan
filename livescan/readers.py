"""Turn crops into readings. A reading is never guessed: status says why it is empty."""
import re
from dataclasses import dataclass, field

import cv2
import numpy as np

from . import catalog, words

MIN_CONF = 0.80
KEYWORDS = ["coconut oil", "pink boba", "boba", "crunchy", "powdered taba", "taba", "jumbo", "frying oil",
            "fried oil", "wax cracking", "wax", "slushie", "durian", "dumpling", "capybara", "cheese", "rice"]


@dataclass
class Reading:
    value: object = None
    raw: str = ""
    conf: float = 0.0
    status: str = "missing"      # ok | low_conf | missing


@dataclass
class Card:
    kind: str = "none"           # active | win | no_sale | other | unreadable | none
    price: int | None = None     # cents: current bid, starting bid, or winning bid
    next_bid: int | None = None  # the red button. Never a sale.
    starting: bool = False
    timer: int | None = None
    lot: str | None = None
    title: str = ""
    shipping: str | None = None  # "free" | cents as text | None = not seen
    person: str = ""
    conf: float = 0.0
    lot_conf: float = 0.0
    raw: list = field(default_factory=list)
    problems: list = field(default_factory=list)
    images: tuple = (None, None)  # (product jpg, card jpg) from the same frame


class Ocr:
    """RapidOCR (PP-OCRv4 models inside the wheel, so nothing is downloaded or uploaded)."""

    def __init__(self, threads=2):
        from rapidocr_onnxruntime import RapidOCR
        self.engine = RapidOCR(intra_op_num_threads=threads, det_limit_side_len=672, det_limit_type="max")

    def lines(self, crops):
        """Recognise crops that each hold one line of text."""
        if not crops:
            return []
        res, _ = self.engine.text_rec([np.ascontiguousarray(c) for c in crops])
        return [(t.strip(), float(c)) for t, c in res]

    def find(self, img):
        """Detect and recognise text anywhere: [(text, conf, x0, y0, x1, y1)]."""
        res, _ = self.engine(img, use_cls=False)
        out = []
        for box, text, conf in res or []:
            p = np.array(box)
            out.append((text.strip(), float(conf), *p.min(0).tolist(), *p.max(0).tolist()))
        return sorted(out, key=lambda r: (round(r[3] / 12), r[2]))


def cents(text):
    m = re.fullmatch(r"\$\s*(\d{1,3}(?:,\d{3})+|\d{1,5})(?:\.(\d\d))?", text.strip())
    return int(m[1].replace(",", "")) * 100 + int(m[2] or 0) if m else None


def money(c):
    return "" if c is None else f"${c // 100}" + (f".{c % 100:02d}" if c % 100 else "")


def _runs(on, gap):
    idx = np.flatnonzero(on)
    if not len(idx):
        return []
    cuts = np.flatnonzero(np.diff(idx) > gap)
    starts = np.concatenate(([idx[0]], idx[cuts + 1]))
    ends = np.concatenate((idx[cuts], [idx[-1]])) + 1
    return list(zip(starts.tolist(), ends.tolist()))


def _pink(card):
    b, g, r = (card[..., i].astype(np.int16) for i in range(3))
    return (r > 200) & (g < 110) & (b < 150)


def card_look(card):
    """Cheap pixel-only classification used to prioritise work before any OCR."""
    white = float((card.min(axis=2) > 225).mean())
    if white < 0.55:
        return "none"
    return "active_like" if float(_pink(card).mean()) > 0.05 else "banner_like"


NO_SALE = re.compile(r"nosale|nobids|unsold|nowinner|notsold", re.I)
GIVEAWAY = re.compile(r"giveaway|entertowin", re.I)       # TikTok's exact wording still has to be checked on a real one
OTHER_CARD = re.compile(r"buynow|addtocart|add to cart|\bsold\b|shopnow", re.I)


def read_card(ocr, card):
    look = card_look(card)
    if look == "none":
        return Card()
    gray = cv2.cvtColor(card, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    out = _read_active(ocr, card, gray, h, w) if look == "active_like" else _read_banner(ocr, card, gray, h, w)
    if out.kind == "unreadable":
        text = " ".join(r["text"] for r in out.raw)
        if GIVEAWAY.search(text.replace(" ", "")):
            out.kind, out.conf = "giveaway", max(r["conf"] for r in out.raw)
        elif OTHER_CARD.search(text):
            out.kind = "other"
    return out


def _pad(img, x0, y0, x1, y1, p=4):
    return img[max(0, y0 - p):y1 + p, max(0, x0 - p):x1 + p]


def _read_active(ocr, card, gray, h, w):
    out = Card(kind="unreadable")
    pink = _pink(card)
    ys = np.flatnonzero(pink.sum(1) > w * 0.2)
    xs = np.flatnonzero(pink.sum(0) > 8)
    top = int(ys[0])
    text_h = top - 3
    b, g, r = (card[..., i].astype(np.int16) for i in range(3))
    purple = (b > 180) & (g < 110) & (r > 70) & (r < 190)
    purple[text_h:] = False
    badge = None
    if purple.sum() > 300:
        px = np.flatnonzero(purple.sum(0) > 4)
        py = np.flatnonzero(purple.sum(1) > 4)
        if len(px) and len(py):
            badge = (int(px[0]), int(py[0]), int(px[-1]) + 1, int(py[-1]) + 1)
    ink = gray < 185
    ink[text_h:] = False
    ink[:5] = ink[:, :5] = False
    ink[:, int(w * 0.89):] = False
    if badge:
        ink[:, :badge[2] + 3][:badge[3] + 4] = False
    rows = [r for r in _runs(ink.sum(1) > 1, 2) if r[1] - r[0] >= 9]
    # Words are 6+ px apart and letters are under 5, so split by position. The
    # recogniser drops spaces, which would turn "#558 7-squishy" into lot 5587.
    crops, tags = [], []
    if badge:
        x0, y0, x1, y1 = badge
        crops.append(card[y0:y1, x0 + int((x1 - x0) * 0.42):x1])
        tags.append("timer")
    for n, (y0, y1) in enumerate(rows[:4]):
        words = _runs(ink[y0:y1].any(0), 5)
        if not words:
            continue
        crops.append(_pad(card, words[0][0], y0, words[0][1], y1))
        tags.append(f"first{n}")
        if len(words) > 1:
            crops.append(_pad(card, words[1][0], y0, words[-1][1], y1))
            tags.append(f"rest{n}")
    # Trim the button to its white text: a wide, mostly empty crop reads badly.
    bx0, by0, bx1, by1 = int(xs[0]) + 12, top + 6, int(xs[-1]) - 11, int(ys[-1]) - 5
    text = card[by0:by1, bx0:bx1].min(axis=2) > 170
    tx, ty = np.flatnonzero(text.any(0)), np.flatnonzero(text.any(1))
    crops.append(_pad(card, bx0 + int(tx[0]), by0 + int(ty[0]), bx0 + int(tx[-1]) + 1, by0 + int(ty[-1]) + 1)
                 if len(tx) else card[by0:by1, bx0:bx1])
    tags.append("button")
    got = dict(zip(tags, ocr.lines(crops)))
    out.raw = [{"field": k, "text": t, "conf": round(c, 3)} for k, (t, c) in got.items()]

    if "timer" in got:
        t, c = got["timer"]
        m = re.search(r"(?:(\d{1,2}):(\d\d)|(\d{1,3})\s*s)$", t, re.I)
        if m and c >= 0.6:
            out.timer = int(m[3]) if m[3] else int(m[1]) * 60 + int(m[2])
    m = re.fullmatch(r"bid\s*(\$.+)", got["button"][0], re.I)
    if m and got["button"][1] >= MIN_CONF:
        out.next_bid = cents(m[1])
    for n in range(len(rows[:4])):
        first, fc = got.get(f"first{n}", ("", 0))
        rest, rc = got.get(f"rest{n}", ("", 0))
        flat = (first + rest).replace(" ", "")
        if out.price is None and cents(first) is not None:
            start = re.search(r"starting\s*bid", rest, re.I)
            win = re.search(r"(.*?)\s*is\s*win+ing$", rest, re.I)
            if start or win:
                out.price, out.conf, out.starting = cents(first), fc, bool(start)
                out.person = win[1].strip() if win else ""
        elif re.fullmatch(r"#\w{1,8}", first):
            out.lot, out.lot_conf, out.title = first[1:], fc, rest
        m = re.search(r"(free|\$\d+(?:\.\d\d)?)shipping", flat, re.I)
        if m:
            out.shipping = "free" if m[1].lower() == "free" else money(cents(m[1]))
    if out.price is None:
        out.problems.append("price not readable")
        return out
    out.kind = "active"
    # The button must sit at or just above the current bid. Disagreement means a bad digit.
    if out.next_bid is not None:
        step = out.next_bid - out.price
        if step < 0 or step > max(2000, out.price) or (step == 0 and not out.starting):
            out.problems.append(f"bid {money(out.price)} disagrees with button {money(out.next_bid)}")
            out.conf = min(out.conf, 0.5)
    return out


def _read_banner(ocr, card, gray, h, w):
    out = Card(kind="unreadable")
    ink = gray < 185
    ink[:5] = ink[-5:] = False
    ink[:, :int(w * (0.183 if w > 4.24 * h else 0.20))] = ink[:, int(w * 0.89):] = False
    rows = [r for r in _runs(ink.sum(1) > 1, 3) if r[1] - r[0] >= 9][:4]
    crops = []
    for y0, y1 in rows:
        words = _runs(ink[y0:y1].any(0), 5)
        crops.append(_pad(card, words[0][0], y0, words[-1][1], y1))
    got = ocr.lines(crops)
    out.raw = [{"field": f"banner{n}", "text": t, "conf": round(c, 3)} for n, (t, c) in enumerate(got)]
    for n, (t, c) in enumerate(got):
        flat = t.replace(" ", "")
        # Whole-line match below the title, so a username cannot fake a result.
        m = re.fullmatch(r"win+ingbid(\$[\d,.]+)", flat, re.I)
        if m and n > 0 and cents(m[1]) is not None:
            who = re.match(r"(.*?)\s*won!?$", got[n - 1][0], re.I)
            out.kind, out.price, out.conf = "win", cents(m[1]), c
            out.person = who[1].strip() if who else ""
            if not who:
                out.problems.append("winner line not readable")
                out.conf = min(out.conf, 0.7)
            return out
        if NO_SALE.fullmatch(flat.strip(".!")):
            out.kind, out.conf = "no_sale", c
            return out
    out.problems.append("white card without a readable result")
    return out


def read_viewers(ocr, crop, native_width):
    """Read two different crops of the badge. A clear disagreement means unknown, not a guess."""
    h, w = crop.shape[:2]
    inner = crop[h // 8:h - h // 8, w // 8:w - w // 16]        # without the edge of the avatar beside it
    big = [cv2.resize(c, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC) for c, f in ((crop, 2), (inner, 3))]
    got = []
    for text, conf in ocr.lines(big):
        m = re.fullmatch(r"(\d{1,3}(?:,\d{3})+|\d{1,6}|\d{1,3}\.\d)\s*([KkMm]?)", text)
        mult = {"": 1, "k": 1000, "m": 1_000_000}[m[2].lower()] if m else 0
        got.append((round(float(m[1].replace(",", "")) * mult) if m else None, text, conf))
    raw = " | ".join(g[1] for g in got)
    (a, _, ca), (b, _, cb) = got
    best = max(ca if a is not None else 0, cb if b is not None else 0)
    if a is None and b is None:
        return Reading(raw=raw, conf=max(ca, cb))
    need = 0.93 if native_width < 400 else 0.85   # tiny digits need stronger evidence
    if a != b or best < need:
        return Reading(raw=raw, conf=min(ca, cb), status="low_conf")
    return Reading(a, raw, best, "ok")


KINDS = [("restock", r"restock|backinstock|(have|got|any)more(?!thing)|moreof"),
         ("quality", r"broke|leak|sticky|ripped|smells|popped|damaged|refund|neverarrived|scam"),
         ("shipping", r"shipping|shipto|shipped|delivery|tracking|combine"),
         ("price", r"tooexpensive|toomuch|cheaper|lowerthe|startat|howmuch|price"),
         ("request", r"pl[sz]+$|plea+s+e*|doyouhave|doyousell|canyoushow|canwesee|canisee|another|iwant|ineed|lookingfor")]


# Words that turn a wish around, and the everyday questions that only look negative.
NOT = set("no not dont doesnt isnt arent aint never without hate hates hated dislike stop skip nomore ew eww ugly gross boring tired sick enough non besides except".split())
FINE = re.compile(r"\b(dont (you|u|yall|we) (have|sell|got|do)|do (you|u) not have|cant (wait|find)|cannot wait|not sure|never (had|tried|got|seen|owned)|"
                  r"dont (miss|forget|have)|why (no|not)|if not|no way|not yet)\b")
ELSE = re.compile(r"\b(any|anything|something|some|have|got|other|ones?|show|see|want|need)\b.*\b(not|non|without|besides|except|other than|instead of|less)\b|"
                  r"\b(besides|other than|instead of|except|alternative|alternatives)\b")
HAVE = re.compile(r"\b(any|have|got|get|sell|more|left|want|wants|need|needs|show|see|bring|find|looking|pl[sz]+|plea+s+e*|another|again|do|start|run)\b")
ASKS = re.compile(r"^(is|are|was|were|what|whats|which|how|does|who|whos|where|when|why|did)\b")
LIKES = re.compile(r"\b(love|loved|fav|favorite|favourite|obsessed|cute|best|amazing|so good)\b")
SPAM = re.compile(r"follow(me|back|for|4)|f4f|checkmy|mypage|mylive|joinmy|subto|whatsapp|telegram|cashapp|dmme|http|www\.|\.com|notice me|noticeme|"
                  r"sayhi|shoutout|giftme|linkinbio", re.I)
NOTICE = re.compile(r"followed(the)?(live)?(host|creator)|^\w{2,30}joined$|sent(rose|heart|finger|tiktok)|sharedthe(live|video)|sent(a)?gift|^sent\w+x\d+$|likedthelive|isnowamoderator|welcometotiktok|"
                    r"addedtocart|(just)?purchased$|becamea|isshopping|viewingproducts", re.I)


def chat_meaning(text, parts, keywords):
    """(kind, wanted keywords, unwanted keywords) for one message. Simple rules, no guessing at sarcasm."""
    flat, said = re.sub(r"\s+", "", text).lower(), " ".join(parts)
    if NOTICE.search(flat):
        return "notice", [], []
    if SPAM.search(flat):
        return "spam", [], []
    # The user's own words, plus perfume and beauty names, which are read however they are spelled.
    names = {k: catalog.CHAT.get(k, k) for k in words.hits(parts, dict.fromkeys([*catalog.CHAT, *keywords]))}
    hits, asked = list(names), "?" in text
    clean = FINE.sub(lambda m: " ".join("_" for _ in m[0].split()), said).split()
    bad = []
    for k in hits:
        key = re.sub(r"[^a-z0-9]", "", k.lower())
        n = next((i for i in range(len(parts)) if "".join(parts[i:]).startswith(key)), None)
        if n is None:                                     # part of a longer word
            n = next((i for i, w in enumerate(parts) if key in "".join(parts[i:i + 3])), 0)
        near = clean[max(0, n - 4):n]
        if near[-2:] in (["other", "than"], ["instead", "of"]):
            near = ["not"]
        for i, w in enumerate(near):                      # "not crunchy but soft": a turn ends the "not"
            if w in ("but", "just", "only"):
                near = near[i + 1:]
                break
        after = clean[n + 1:n + 6]
        if any(w in NOT for w in near) or {"tired", "gross", "ugly", "boring", "nasty", "ew"} & set(after):
            bad.append(k)
    want = list(dict.fromkeys(names[k] for k in hits if k not in bad))
    bad = list(dict.fromkeys(names[k] for k in bad))
    if re.search(r"\bor (not|no|non)\b", said):                # "crunchy or not crunchy?"
        return "question", [], []
    if ELSE.search(said) and (bad or not hits) and re.search(r"\b(not|non|without|besides|except|than|instead|alternatives?|less)\b", said):
        return "alternative", want, bad
    if bad and not want:
        if asked and "more" in clean and "no" in clean:   # "no more crunchy?" asks if it sold out
            return "restock", [], []
        return "unwanted", [], bad
    kind = chat_kind(flat, [])
    if kind in ("quality", "price", "shipping"):
        return kind, [], bad
    if ASKS.search(said) and not HAVE.search(said):
        return "question", [], bad
    if kind == "restock":
        return kind, want, bad
    if want and LIKES.search(said) and not HAVE.search(said):
        return "likes", [], bad
    if want:
        return "request", want, bad
    # Without a listed word, it is a request only if it names something: "cloud pls" yes, "pls" no.
    things = [w for w in parts if len(w) > 2 and w not in words.STOP and not re.fullmatch(r"pl[sz]+|plea+s+e*", w)]
    if kind == "request" and (things or re.search(r"another|onemore", flat)):
        return "request", [], bad
    return "chat", [], bad


def chat_kind(flat, hits):
    for name, pattern in KINDS:
        if re.search(pattern, flat):
            return name
    return "request" if hits else ""


def read_chat(ocr, crop, keywords=KEYWORDS, native_width=707):
    """Returns (cumulative buyers Reading, [chat line dicts])."""
    bought, lines = Reading(), []
    for text, conf, x0, y0, x1, y1 in ocr.find(crop):
        flat = re.sub(r"\s+", "", text)
        if re.search(r"peoplebought", flat, re.I):
            # The bag icon can be read as a leading "1" with high confidence (5122 became 15122).
            # Its position is fixed, so read again from just right of it.
            left = int(max(x0, crop.shape[1] * 0.065))
            text, conf = ocr.lines([crop[max(0, int(y0) - 3):int(y1) + 3, left:int(x1) + 4]])[0]
            m = re.match(r"([\d,]+)peoplebought", re.sub(r"\s+", "", text), re.I)
            digits = m[1].replace(",", "") if m else ""
            bought = Reading(int(digits), text, conf, "ok") if digits and conf >= 0.9 and native_width >= 400 \
                else Reading(raw=text, conf=conf, status="low_conf")
            continue
        if conf < MIN_CONF or len(flat) < 3 or re.search(r"joined$|tiktok\.com|^\W*[O0]?No\.?\d+$|%onCoins", flat, re.I):
            continue
        # Usernames are drawn dimmer than messages (225 or less against 249 or more in real frames), so
        # "Freshcheesefan" is not someone asking for cheese.
        box = crop[max(0, int(y0)):int(y1) + 1, max(0, int(x0)):int(x1) + 1]
        if not box.size or float(np.percentile(box.min(axis=2), 97)) < 236:
            continue
        parts = words.split(text)
        kind, want, avoid = chat_meaning(text, parts, keywords)
        lines.append({"text": text, "conf": round(conf, 3), "y": y0, "keywords": want, "avoid": avoid, "kind": kind,
                      "words": " ".join(parts)})
    return bought, lines
