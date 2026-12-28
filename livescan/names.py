"""Suggests product names from what the host says and from words printed on the item.

A suggestion is never treated as the real name until the user accepts it. Raw words are kept as they were read.
"""
import json
import logging
import re
import threading
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from functools import lru_cache

from . import catalog, words

THINGS = set("""squishy squishies ball balls cube cubes bun buns dumpling dumplings cat cats dog bear bears bunny rabbit duck
ducky ducks pig frog cow capybara panda unicorn dino dinosaur shark whale axolotl penguin chick cake cupcake donut doughnut
bread toast loaf croissant butter cheese egg eggs peach strawberry mango banana avocado watermelon lemon apple grape
grapes orange cherry pineapple mochi taba boba slushie slushies slushy slime putty needoh jelly gummy ice cream popsicle
cookie cookies macaron pudding tofu rice noodle ramen burger fries pizza hotdog corn mushroom cactus flower rose heart star
cloud moon rainbow galaxy crystal glitter water maltose sugar syrup honey milk coffee latte matcha chocolate marshmallow bag
bags box mystery scoop keychain keychains charm charms plush plushie toy toys stick sticks bar bars soap candle perfume
lotion lipstick gloss palette brush blush serum oil hand paw foot brick block blocks tube sphere pillow orb""".split())
TALK = words.STOP - {"water", "squishy", "squishies"} | set("""alright gonna gotta lemme gimme sold going gone once twice bid
bidder bidding auction highest win winner congrats congratulations welcome follow following share tap screen button babe
honey-bun sweetie girl girls boys baby everybody everything nothing two three four five six seven eight nine ten eleven
twelve fifteen twenty thirty forty fifty hundred bucks cent cents free shipping coupon order orders code sale deal deals
coming starting start left right top bottom ready set wow gosh god oh okay yep yup nope um uh like literally actually
basically definitely super really pretty cute beautiful gorgeous amazing perfect favorite nice cool crazy satisfying
smells smell feels feel looks look squeeze squeezing listen sound hear watch open opened package packaging packaged
again another also just only about because thing things stuff kind type sort every single time today tonight tomorrow
minute minutes second seconds first last next one ones guys guy you we they he she it i i'm i'll i've it's that's
this's here's there's what's who's let's don't can't won't didn't doesn't isn't we've we're we'll you're you've
they're gonna're been being be am are is was were do did done go get got give gave take took see saw say said tell
told know knew think thought want wanted need try work put keep come came went back over under into onto off by from
with without at to for of in on and or but if so then than as the a an my your our their his her its me us them him
well hello hi hey bye thanks thank much many more most some any all both each no not yes yeah very too now still
please sorry sure maybe ever never always even though while when where why how which who whom whose""".split())
CUE = re.compile(r"\b(this (one )?is|this is|next (up|one|is|item)( is| we have)?|we have|we've got|we got|got (the|a|this)|"
                 r"i have|here is|here's|it's (a|the)|up is|this|for the|on the)\s*(is |the |a |an |this |our )*$")
SIGN = re.compile(r"free.?ship|shipping|coupon|top.?left|order|follow|welcome|tap |live|winner|sold out", re.I)
_cache = {}


def teach(store):
    """Words the speech reader should expect: the user's own names and keywords, then common squishy words."""
    own = [r["value"] for r in store.q("SELECT DISTINCT value FROM edits WHERE field='label' AND value!='' ORDER BY id DESC LIMIT 60")]
    base = ["squishy", "squishies", "taba", "taba squishy", "mochi", "slushie", "slushie cube", "needoh", "dumpling", "boba",
            "capybara", "cube", "jumbo", "slow rising", "maltose", "water ball", "butter", "bun", "sold"]
    return [w for w in own + store.keywords() + base if len(w) < 40][:200]


def spoken(lots, speech):
    """Text said around each lot: from just before it appears until it ends."""
    out, before = {}, 0.0
    for a in sorted(lots, key=lambda a: a["first_offset"]):
        end = a["end_offset"] if a["end_offset"] is not None else a["last_offset"]
        lo = max(before, a["first_offset"] - 20)
        out[a["seq"]] = [s["text"] for s in speech if lo <= (s["start"] + s["end"]) / 2 <= max(end, lo)]
        before = end
    return out


def phrases(text):
    """Runs of describing words that end in a thing, such as "strawberry mochi squishy", with how they were introduced."""
    parts = re.findall(r"[a-z']+", text.lower().replace("-", " "))
    i = 0
    while i < len(parts):
        if parts[i] in TALK or len(parts[i]) < 2:
            i += 1
            continue
        j = i
        while j < len(parts) and parts[j] not in TALK and len(parts[j]) > 1:
            j += 1
        run = parts[i:j]
        while run and run[-1] not in THINGS:                 # "peach bun strawberries maybe" ends at the last known thing
            run = run[:-1]
        if run and any(w in THINGS for w in run):
            yield tuple(run[-4:]), bool(CUE.search(" ".join(parts[max(0, i - 5):i]) + " "))
        i = j


def heard(lots, speech):
    """{seq: name} for lots where the host clearly names something."""
    said = spoken(lots, speech)
    found, used = {}, Counter()
    for seq, texts in said.items():
        score = defaultdict(float)
        got = [p for t in texts for p in phrases(t)]
        for ph, cue in got:
            score[ph] += 1 + 1.5 * cue + .4 * (len(ph) - 1)
        for a in list(score):                                 # "peach bun" also supports "big peach bun"
            for b in list(score):
                if a != b and len(a) < len(b) and any(b[i:i + len(a)] == a for i in range(len(b))):
                    score[b] += score[a] * .6
        plain = {("squishy",), ("squishies",)}
        found[seq] = sorted(((s, len(p), p) for p, s in score.items() if p not in plain), reverse=True)
        used.update({p for _, _, p in found[seq]})
    out = {}
    many = max(4, .6 * len(said))
    for seq, rank in found.items():
        # Something said about most lots is the shop's patter ("mystery bag at the end"), not this item.
        rank = [r for r in rank if len(said) < 6 or used[r[2]] <= many]
        if rank and rank[0][0] >= 1.8 and (len(rank) == 1 or rank[0][0] > rank[1][0] or
                                           set(rank[1][2]) <= set(rank[0][2])):
            out[seq] = " ".join(rank[0][2]).capitalize()
    return out, said


def _known(w):
    """Mend a product word with a letter missing ("squshy"), but leave ordinary words and brand names alone."""
    if w in THINGS or len(w) < 5 or words.common(w):
        return w
    near = sorted(((_alike(w, t), t) for t in THINGS), reverse=True)[:2]
    return near[0][1] if near[0][0] >= .87 and near[0][0] > near[1][0] else w      # a tie means it could be either


def _alike(a, b):
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def printed(looks):
    """looks: {seq: [[[text, conf, x, y], ...] per photo]}. Text that stays put from lot to lot is a sign, not the item."""
    clean = {}
    for seq, shots in looks.items():
        clean[seq] = [[(re.sub(r"[^A-Za-z0-9 ]", "", t).strip(), c, x, y) for t, c, x, y, *_ in shot if not catalog.PLAIN.search(catalog.key(t))] for shot in shots]
    fixed = defaultdict(set)
    flat = [(seq, t.lower(), x, y) for seq, shots in clean.items() for shot in shots for t, c, x, y in shot]

    def is_sign(t, x, y):
        if len(clean) < 3:
            return False
        key = (t, round(x, 2), round(y, 2))
        if key not in fixed:
            fixed[key] = {s for s, u, a, b in flat if abs(a - x) < .035 and abs(b - y) < .035 and _alike(t, u) > .6}
        return len(fixed[key]) >= max(3, .5 * len(clean))
    out = {}
    for seq, shots in clean.items():
        groups = []
        for n, shot in enumerate(shots):
            for t, c, x, y in shot:
                low = t.lower()
                # Short scraps are usually half of a covered sign ("thor" from "then order").
                if c < .85 or sum(ch.isalpha() for ch in t) < 5 and low not in THINGS or SIGN.search(t) or is_sign(low, x, y):
                    continue
                for g in groups:
                    if _alike(g["t"].lower(), low) >= .75:
                        g["shots"].add(n)
                        if c + .05 * len(t) > g["best"]:
                            g.update(t=t, best=c + .05 * len(t))
                        g["y"], g["x"] = min(g["y"], y), min(g["x"], x)
                        break
                else:
                    groups.append({"t": t, "best": c + .05 * len(t), "shots": {n}, "x": x, "y": y})
        # Once is enough only when there was just one photo. Otherwise two photos have to agree.
        keep = [g for g in groups if len(g["shots"]) >= min(2, len(shots))]
        if keep:
            keep = sorted(sorted(keep, key=lambda g: -len(g["t"]))[:3], key=lambda g: (round(g["y"], 1), g["x"]))
            w = [_known(p) for g in keep for p in words.split(g["t"])]
            out[seq] = " ".join(dict.fromkeys(w))[:60].capitalize()
    return out


def _brand(texts):
    """A perfume or beauty name the host says at least twice around a lot."""
    n = Counter(catalog.CHAT[h] for t in texts for h in words.hits(words.split(t), catalog.CHAT))
    n.pop("Men's scents", None)
    return next((k for k, v in n.most_common(1) if v > 1), "")


@lru_cache(maxsize=5000)
def _box(text):
    """The name on one lot's box. Kept, so reading one more box doesn't mean matching every other box again."""
    return catalog.name(json.loads(text))


_one, _busy = threading.Lock(), set()


def glance(store, sid):
    """(names so far, whether that's all of them) without waiting. Anything missing is worked out in the background."""
    key, stamp = _stamp(store, sid)
    old = _cache.get(key)
    if old and old[0] == stamp:
        return old[1], True
    if key not in _busy:
        _busy.add(key)

        def work():
            try:
                suggest(store, sid)
            except Exception:
                logging.getLogger("livescan").exception("could not name the lots")
            finally:
                _busy.discard(key)
        threading.Thread(target=work, daemon=True).start()
    return old[1] if old else {}, False


def suggest(store, sid):
    with _one:                                                   # two pages asking at once share the work
        return _suggest(store, sid)


def _stamp(store, sid):
    s = store.q("SELECT (SELECT COALESCE(MAX(id),0) FROM speech WHERE session_id=?) a,(SELECT COUNT(*)||':'||COALESCE(SUM(ver),0) FROM looks "
                "WHERE session_id=?) b,(SELECT COUNT(*) FROM ai WHERE session_id=?) d,(SELECT COALESCE(SUM(last_offset),0) FROM auctions WHERE session_id=?) c", (sid,) * 4)[0]
    return (str(store.dir), store.demo, sid), (s["a"], s["b"], s["c"], s["d"])


def _suggest(store, sid):
    """{seq: {"heard", "printed", "said"}} for one scan. Worked out again only when something new was saved."""
    key, stamp = _stamp(store, sid)
    if _cache.get(key, (None,))[0] == stamp:
        return _cache[key][1]
    lots = store.q("SELECT seq,first_offset,last_offset,end_offset FROM auctions WHERE session_id=?", (sid,))
    names, said = heard(lots, store.q("SELECT start,end,text FROM speech WHERE session_id=? ORDER BY start", (sid,)))
    raw = {r["seq"]: r["text"] for r in store.q("SELECT seq,text FROM looks WHERE session_id=? AND text IS NOT NULL", (sid,))}
    marks = printed({q: json.loads(t) for q, t in raw.items()})
    box = catalog.settle({q: dict(n) if (n := _box(t)) else None for q, t in raw.items()})        # settle() edits its input
    asked = {r["seq"]: r for r in store.q("SELECT seq,name,sure FROM ai WHERE session_id=? AND name!=''", (sid,))}
    out = {}
    for a in lots:
        q, b = a["seq"], box.get(a["seq"])
        out[q] = {"heard": names.get(q) or _brand(said.get(q, [])), "printed": catalog.full(b) if b else marks.get(q, ""),
                  "sure": bool(b and b["sure"]), "said": said.get(q, []), "ai": False}
        if q in asked and not out[q]["sure"]:                    # clear print on the box beats Claude's answer
            out[q].update(printed=asked[q]["name"], sure=bool(asked[q]["sure"]), ai=True)
    _cache[key] = (stamp, out)
    return out


def agree(members):
    """The best suggestions for a group of lots: [{"name", "how", "lots"}], most trusted first."""
    out = []
    for how in ("printed", "heard"):
        got = [a[how] for a in members if a.get(how)]
        if not got:
            continue
        n = Counter(g.lower() for g in got)
        top = max(n, key=lambda k: (sum(v for o, v in n.items() if _alike(k, o) > .7), n[k], len(k)))
        votes = sum(v for o, v in n.items() if _alike(top, o) > .7)
        if votes * 2 >= len(got):                             # no name if the lots disagree
            top = max((g for g in got if g.lower() == top), key=lambda g: sum(c.isupper() for c in g))
            ai = how == "printed" and any(a.get("ai") and a[how] == top for a in members)
            out.append({"name": top[0].upper() + top[1:], "how": "ai" if ai else how, "lots": votes})
    return out
