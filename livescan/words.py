"""Splits chat into words and spots the ones showing up a lot. Runs on this PC."""
import re
import threading
from functools import lru_cache

NICHE = ("squishy squishies slushie slushies slushy taba boba needoh nedoh labubu capybara mochi durian dumpling "
         "butterbear kawaii dubai matcha jumbo mystery scoop crunchy coconut icebath giveaway restock").split()
STOP = set("""a about after again all also am an and another any anything are as ask at away back be been before bid bids
bidding boo bro bruh but buy bye by can cant come coming could cute day did didnt do does doesnt doing done dont down
each else even ever every everyone first for free from gave get gets getting girl give go going gonna good got great
guys had has have havent haven having he hello her here hers hey hi him his how i id if ill im in is isnt it its ive
just keep know last later let lets like little live lol long look looking lost lot love loved love make many may maybe
me mine more most much my name need needs never new next nice no not now of off oh ok okay old omg on one ones only or
other our out over people please pleas pleasee pls plz put really right said same saw say see she should show
showing so some someone something soon sorry sold still such sure take tell than thank thanks that thats the their them
then there these they thing things think this those though time to today too try two u under until up ur us very wait
wanna want wants was wasnt watch way we welcome well went were what whats when where which while who why will win winner
wins with won wont work would wow yay yeah yes yet you your youre yours price prices shipping ship cost dollar dollars
squishy squishies item items lots lot seller order ordered haha hahaha lmao aww fr rn tho ty tysm anymore anyone
sent send start starting number ago week night tonight tomorrow minute minutes sec live lives phone chat host""".split())
_lock = threading.Lock()
_ready = False


def _load():
    global _ready
    with _lock:
        if not _ready:
            import wordsegment
            wordsegment.load()
            for w in NICHE:
                wordsegment.UNIGRAMS[w] = max(wordsegment.UNIGRAMS.get(w, 0), 2e7)
            _ready = True


def common(word):
    """Is this an everyday English word?"""
    import wordsegment
    _load()
    return wordsegment.UNIGRAMS.get(word, 0) > 1e6


@lru_cache(maxsize=4000)
def split(text):
    """Words in one chat line. OCR often drops the spaces, so run-together text is split again."""
    import wordsegment
    _load()
    out = []
    for chunk in re.sub(r"@\S+", " ", text).split():          # never keep a tagged account name
        chunk = re.sub(r"[^a-z0-9]", "", chunk.lower())[:120]
        if not chunk:
            continue
        parts = wordsegment.segment(chunk)
        # A short new word such as "nedoh" is not in any dictionary. Keep it whole instead of "ned oh".
        odd = 4 <= len(chunk) <= 8 and len(parts) > 1 and any(len(p) <= 2 for p in parts)
        out += [chunk] if odd and not all(p in STOP for p in parts) else parts
    return tuple(out)


def hits(words, keywords):
    """Which keywords a message contains. Longest first, so "pink boba" is not also "boba"."""
    flat, starts, ends, n = "".join(words), set(), set(), 0
    for w in words:
        starts.add(n)
        n += len(w)
        ends.add(n)
    out = []
    for k in sorted(keywords, key=len, reverse=True):
        key = re.sub(r"[^a-z0-9]", "", k.lower())
        if not key or any(key in h.replace(" ", "") for h in out):
            continue
        at = [m.start() for m in re.finditer(f"(?={re.escape(key)})", flat)]
        # Short words must start a real word, so "rice" is not found in "price" or "ice" in "nice".
        if any(len(key) > 4 or i in starts for i in at):
            out.append(k)
    return out


def trending(rows, keywords, before=(), least=3, most=12):
    """rows and before: messages as {"text", "words"}. Counts messages, not repeats inside one message."""
    known = [set(k.lower().split()) for k in keywords]

    def phrases(row):
        w = row["words"].split()
        good = [len(x) > 2 and x not in STOP and not x.isdigit() for x in w]
        one = {x for x, g in zip(w, good) if g}
        two = {f"{w[i]} {w[i + 1]}" for i in range(len(w) - 1) if good[i] and good[i + 1] and w[i] != w[i + 1]}
        return one | two

    count, example = {}, {}
    for r in rows:
        for p in phrases(r):
            count[p] = count.get(p, 0) + 1
            example.setdefault(p, r["text"])
    earlier = set().union(*(phrases(r) for r in before)) if len(before) >= 30 else None
    pairs = {p: c for p, c in count.items() if " " in p and c >= least}
    out = []
    for p, c in count.items():
        if c < least or any(set(p.split()) <= k or k <= set(p.split()) for k in known):
            continue
        if " " not in p and any(p in q.split() and n >= 0.7 * c for q, n in pairs.items()):
            continue                                            # already shown as part of a longer phrase
        out.append({"term": p, "count": c, "example": example[p], "new": earlier is not None and p not in earlier})
    return sorted(out, key=lambda t: (-t["count"], t["term"]))[:most]
