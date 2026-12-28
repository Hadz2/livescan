"""Perfume and beauty names LiveScan knows, to name boxes and to understand chat.

A match means those words are printed on the box. It says nothing about whether the item is genuine.
To add one: a brand line is "Brand = other spellings", then its products, each "Name = other spellings".
A product starting with ~ is an everyday word, so it only counts when the brand is seen too. A spelling starting with + is
only for boxes: how the printing tends to be misread, or other words printed on that box. It also needs the brand.
"""
import re
from collections import Counter
from difflib import SequenceMatcher
from functools import lru_cache

LIST = """
Prada = 
  Paradoxe; Paradoxe Virtual Flower; ~Candy; Luna Rossa; Luna Rossa Ocean; Luna Rossa Carbon; ~Infusion d'Iris
Jean Paul Gaultier = jpgaultier, gaultier, jpg
  La Belle; La Belle Rosea; La Belle Paradise Garden; Le Male; Le Male Elixir; Le Male Le Parfum; Le Beau; Le Beau Le Parfum; Scandal; Divine = gaultier divine; ~Classique
YSL = yves saint laurent, yvessaintlaurent, saint laurent
  Libre; Libre Intense; Libre Berry Crush = berry crush; Libre Le Parfum; Libre Flowers & Flames; Libre L'Absolu Platine; Black Opium; Black Opium Over Red; Mon Paris; ~Y; MYSLF; La Nuit de L'Homme; Iced = ysl iced, y iced
Burberry = 
  ~Her; ~Her Elixir = burberry her elixir; ~Her Wisteria = her wisteria, wild wisteria; ~Her Intense; ~Her Blossom; ~Her Petals = her petals; ~Goddess = burberry goddess; ~Goddess Intense; ~Hero; ~Brit; ~Brit For Her = brit for her; ~Weekend; ~Touch; My Burberry; ~London
Gucci = 
  ~Flora = gucci flora; Flora Gorgeous Gardenia = gorgeous gardenia; Flora Gorgeous Magnolia = gorgeous magnolia; Flora Gorgeous Jasmine = gorgeous jasmine; Flora Gorgeous Orchid = gorgeous orchid, flora orchid; ~Bloom = gucci bloom; ~Guilty = gucci guilty; ~Rush = gucci rush; ~Bamboo = gucci bamboo
Viktor & Rolf = viktorrolf, viktor and rolf, viktor rolf, viktoretrolf
  Flowerbomb = flower bomb; Flowerbomb Pretty Peony = pretty peony; Flowerbomb Nectar = flower bomb nectar; Flowerbomb Ruby Orchid = ruby orchid; Flowerbomb Tiger Lily = tiger lily; Bonbon; Spicebomb = spice bomb; Good Fortune
Dolce & Gabbana = dolcegabbana, dolce gabbana, dolce gabana, dolce and gabbana, d&g
  Light Blue = dolce light blue, +granny smith apple, +cedarwood, +light bleue; Light Blue Intense; The One = dolce the one; Devotion = dolce devotion; ~Lily = dolce lily, +lil; ~Garden = dolce garden; ~Shine = dolce shine; ~Peony; ~Rose; L'Imperatrice = limperatrice
Marc Jacobs = 
  ~Daisy = marc jacobs daisy; Daisy Love; Daisy Love Eau So Sweet = daisy love marc jacobs eau so sweet; Daisy Eau So Fresh = eau so fresh; Daisy Ever So Fresh; Daisy Dream; Daisy Wild; ~Perfect = marc jacobs perfect; ~Dot = marc jacobs dot; Daisy Eau So Intense = eau so intense
Valentino = 
  Donna Born in Roma = donna born in roma, valentino donna; Uomo Born in Roma = uomo born in roma, valentino uomo; Born in Roma = born in rome; Donna Born in Roma Intense; Born in Roma Extradose; Born in Roma Green Stravaganza = green stravaganza; Born in Roma Coral Fantasy = coral fantasy; Purple Melancholia; ~Voce Viva; Donna Born in Roma Coral Fantasy = donna coral fantasy, coral fantasy
Givenchy = 
  Very Irresistible; Irresistible = givenchy irresistible; L'Interdit = linterdit; Gentleman = givenchy gentleman; ~Pi; ~Hot Couture; Ange ou Demon
Versace = 
  Dylan Turquoise; Dylan Blue; Dylan Purple; Bright Crystal; Bright Crystal Absolu; Crystal Noir; Yellow Diamond; Eros; Eros Flame; Eros Pour Femme; Eros Energy; ~Pour Homme; ~Man Eau Fraiche = eau fraiche
Rabanne = paco rabanne, pacorabanne
  Lady Million; Lady Million Gold = million gold; 1 Million = one million; 1 Million Elixir; ~Fame = rabanne fame; ~Invictus = invictus; ~Phantom = rabanne phantom; Olympea; ~Pure XS; Olympea Flora
Jimmy Choo = 
  ~Illicit = jimmy choo illicit; ~Illicit Flower; I Want Choo; I Want Choo Forever; ~Fever = jimmy choo fever; ~Blossom; ~Man; ~Urban Hero; ~Rose Passion; ~Man Ice = jimmy choo man ice
Ariana Grande = ariana
  Cloud 2.0 Intense = cloud 2.0, +loud 2.0, +ud 2.0, +od 2.0, cloud intense, ariana grande cloud 2.0 intense; ~Cloud = ariana cloud, ariana grande cloud; ~Cloud Pink = cloud pink; Thank U Next = thank you next; ~R.E.M. = ariana rem; ~Sweet Like Candy = sweet like candy; ~Ari; ~Mod Vanilla = mod vanilla; ~Mod Blush = mod blush; ~God Is a Woman = god is a woman; ~Lovenotes
Jo Malone = jomalone
  Peony & Blush Suede = peony blush suede, blush suede; English Pear & Freesia = english pear; Lime Basil & Mandarin = lime basil; Wood Sage & Sea Salt = wood sage; Myrrh & Tonka = myrrh tonka; Velvet Rose & Oud; ~Orange Blossom; Red Roses; Nectarine Blossom & Honey = nectarine blossom
MCM = 
  ~Crush = mcm crush, +rush; ~Onyx; ~Diamond; ~Ultra
Giorgio Armani = armani, emporio armani
  Acqua di Gio = aqua di gio; Acqua di Gio Profondo; Acqua di Gioia; Acqua di Gio & Acqua di Gioia Minis = acqua di gio acqua di gioia; ~Si = armani si, si passione; My Way = armani my way; Stronger With You; Armani Code
Juicy Couture = 
  Viva La Juicy; Viva La Juicy Gold Couture; Viva La Juicy Rose; Viva La Juicy Noir; Viva La Juicy Le Bubbly; I Am Juicy Couture
Carolina Herrera = ch, carolinaherrera
  Good Girl = ch good girl, carolina herrera good girl; Good Girl Blush; Very Good Girl; Good Girl Jasmine Absolute = jasmine absolute; Bad Boy; ~212; 212 VIP; La Bomba; ~Carolina
Mugler = thierry mugler, angel mugler
  Alien = mugler alien; Alien Goddess; Alien Hypersense; ~Angel = angel mugler, mugler angel; ~Angel Nova = angel nova; ~Angel Muse
Coach = 
  ~Floral; ~Floral Blush; ~Dreams = coach dreams; ~Dreams Sunset; Wild Rose = coach wild rose; Love = coach love; ~Gold = coach gold; ~For Men; ~Open Road; ~Platinum; ~Green
Lancome = 
  La Vie Est Belle; La Vie Est Belle L'Elixir; ~Idole = idole; Tresor; Tresor La Nuit = la nuit tresor; ~Miracle; ~O de Lancome
Miu Miu = miumiu
  Miutine; Twist; L'Eau Bleue
Kylie Jenner = kylie
  ~Cosmic = kylie cosmic, cosmic kylie jenner; ~Cosmic Intense; ~Cosmic 2.0
Dior = christian dior
  Sauvage; Sauvage Elixir; Miss Dior; Miss Dior Blooming Bouquet = blooming bouquet; J'adore = jadore; ~Homme; Hypnotic Poison; Fahrenheit
Chanel = 
  Coco Mademoiselle; Bleu de Chanel; ~Chance = chanel chance; Chance Eau Tendre = eau tendre; ~No 5 = chanel no 5; ~Gabrielle; ~Allure
Tom Ford = 
  Black Orchid; Lost Cherry; Oud Wood; Tobacco Vanille; Ombre Leather; Bitter Peach; Soleil Blanc; Noir Extreme; ~F Fabulous
Michael Kors = 
  ~Gorgeous; ~Wonderlust; ~Sexy Amber; ~Super Gorgeous
Calvin Klein = 
  Euphoria; Eternity = calvin klein eternity; Obsession = calvin klein obsession; CK One; CK Everyone; ~Women; ~Defy
Ralph Lauren = polo ralph lauren
  Polo Blue; Polo Red; Polo Black; ~Romance = ralph lauren romance; Ralph's Club; ~Polo 67
Hugo Boss = 
  Boss Bottled; Boss The Scent; Boss Alive; Boss Bottled Elixir
Estee Lauder = 
  Beautiful Magnolia; Bronze Goddess; ~Beautiful; ~Pleasures; Youth Dew
Clinique = 
  Clinique Happy; Aromatics Elixir
Chloe = 
  ~Nomade; ~Atelier des Fleurs; ~Signature; ~Love Story
Narciso Rodriguez = 
  ~For Her; ~Pure Musc; ~Musc Noir; ~All of Me
Bvlgari = bulgari
  Omnia Crystalline; Omnia Amethyste; Omnia Coral; ~Man in Black; ~Aqva; ~Man Terrae Essence = terrae essence
Hermes = 
  Terre d'Hermes; Twilly d'Hermes; Un Jardin; ~H24
Montblanc = mont blanc
  Explorer = montblanc explorer; ~Legend = montblanc legend; ~Signature
Azzaro = 
  Wanted = azzaro wanted; The Most Wanted; ~Chrome = azzaro chrome
Kayali = 
  Vanilla 28; Yum Pistachio Gelato = pistachio gelato; Yum Boujee Marshmallow = boujee marshmallow; Eden Juicy Apple = juicy apple; ~Vanilla Candy Rock Sugar = candy rock sugar
Sol de Janeiro = 
  Cheirosa 62; Cheirosa 71; Cheirosa 68; Cheirosa 59; Cheirosa; Brazilian Bum Bum Cream = bum bum cream
Lattafa = 
  Khamrah; Khamrah Qahwa; ~Yara = yara lattafa, lattafa yara; ~Asad = lattafa asad; Bade'e Al Oud = badee al oud; ~Eclaire = eclaire, lattafa eclaire; ~Fakhar; ~Angham
Parfums de Marly = de marly, parfumsdemarly
  Delina; Delina Exclusif; ~Layton; ~Valaya = valaya; ~Oriana; ~Althair; ~Palatine; ~Perseus
Maison Margiela = replica margiela
  By the Fireplace; Beach Walk; Lazy Sunday Morning; Jazz Club; Bubble Bath
Maison Francis Kurkdjian = francis kurkdjian, mfk
  Baccarat Rouge 540 = baccarat rouge, br540
Creed = 
  Aventus; ~Aventus for Her; Silver Mountain Water; Green Irish Tweed
Noyz = 
  ~Rinse Cycle = rinse cycle; ~Sh**ty Day; ~Unmute
Mind Games = mindgames
  ~Queening; ~Blockade; ~French Defense
Mykonos = 
  Sorrento; ~Conquer = mykonos conquer; ~Pink Drops = mykonos pink drops, pink drops
Moschino = 
  Toy 2 = moschino toy 2; Toy Boy = moschino toy boy; Fresh Couture = moschino fresh couture; ~Gummy = moschino gummy, gummy moschino
Issey Miyake = isseymiyake
  Pleats Please; L'Eau d'Issey = leau dissey; ~Fusion
Banana Republic = bananarepublic
  ~Rosewood = banana republic rosewood
Clean Reserve = 
  Golden Citrus = notes of mandarin oil; ~Warm Cotton = clean warm cotton, clean reserve warm cotton; ~Skin
Golf le Fleur = golflefleur, le fleur
  French Waltz
Armaf = 
  Odyssey Marshmallow = marshmallow gourmand edition; Odyssey Homme; Odyssey Mandarin Sky = mandarin sky; Club de Nuit
Billie Eilish = 
  Eilish; ~Your Turn; Eilish No 2
Sabrina Carpenter = 
  Sweet Tooth; ~Caramel Dream; ~Cherry Baby
Phlur = 
  Vanilla Skin; Missing Person; Father Figure; Strawberry Letter
Vince Camuto = 
  ~Amore; ~Bella; ~Fiori; ~Ciao
Kate Spade = 
  ~Sparkle; ~Cherie; ~Bloom; ~Pop
Tory Burch = 
  ~Sublime; ~Knock on Wood
Nautica = 
  Nautica Voyage
Victoria's Secret = victorias secret
  Bombshell = victorias secret bombshell; ~Tease; ~Bare; ~Heavenly
Ed Hardy = 
  ~Villain; Hearts & Daggers = hearts daggers
Elizabeth Arden = 
  Red Door; ~White Tea; ~Green Tea; Fifth Avenue = 5th avenue
Charlotte Tilbury = 
  Pillow Talk; Flawless Filter; Airbrush Flawless; ~Love Frequency
Rare Beauty = 
  Soft Pinch = rare beauty blush
Fenty Beauty = fenty
  Gloss Bomb; ~Eau de Parfum
Laneige = 
  Lip Sleeping Mask = lip mask
Summer Fridays = 
  Lip Butter Balm
Rhode = 
  ~Peptide Lip Tint = peptide lip; ~Pocket Blush
Dyson = 
  Airwrap; Supersonic
"""
# Too short or too common to mean the brand when chat says it alone.
SHY = {"ch", "jpg", "coach", "creed", "chance", "rhode", "ariana", "mykonos", "jpgaultier", "love", "wanted", "twist", "gentleman", "tresor",
       "sorrento", "delina", "eilish", "scandal", "libre", "alien", "devotion", "iced", "divine"}
OKAY = {"delina", "scandal", "libre", "alien", "devotion", "eilish"}        # fine in chat, but need care on a box
KIND = [("Body lotion", r"bodylotion|lotionpour|bodycream|bodymilk"), ("Body mist", r"bodymist|bodyspray|hairandbody"), ("Gift set", r"giftset|coffret"),
        ("EDT", r"eaud?[ec]?toilet|eaudetoil"), ("EDP", r"eaud?[ec]?parfu|eaudepar"), ("Shower gel", r"showergel")]


def key(t):
    t = t.lower().replace("&", "").replace("ô", "o").replace("è", "e").replace("é", "e")
    return re.sub(r"[^a-z0-9]", "", t)


def _parse():
    out, brand = [], None
    for ln in LIST.strip("\n").split("\n"):
        if not ln.startswith(" "):
            name, _, other = ln.partition("=")
            brand = name.strip()
            out.append({"brand": brand, "line": "", "keys": [key(k) for k in (brand, *other.split(",")) if key(k)], "shy": False})
            marks = out[-1]["keys"]
        else:
            for item in ln.split(";"):
                name, _, other = item.strip().partition("=")
                shy, name = name.startswith("~"), name.strip(" ~")
                own = [k for k in other.split(",") if key(k)]
                out.append({"brand": brand, "line": name, "keys": [key(name)] + [key(k) for k in own if "+" not in k],
                            "box": [key(k) for k in own if "+" in k], "shy": shy, "marks": marks,
                            "words": [key(w) for w in re.split(r"[ '&]+", name) if len(key(w)) >= 3]})
    return out


ITEMS = _parse()
BRANDS = {i["brand"]: i for i in ITEMS if not i["line"]}


def title(i):
    return i["brand"] if not i["line"] else i["line"] if key(i["brand"]) in key(i["line"]) else f"{i['brand']} {i['line']}"


def _chat():
    """{spelling: name} for chat. Everyday words alone are left out unless the brand is said with them."""
    out = {}
    for i in ITEMS:
        name = title(i)
        for n, k in enumerate(i["keys"]):
            if len(k) >= 4 and (k not in SHY or k in OKAY) and not (i["shy"] and n == 0):
                out.setdefault(k, name)
        if i["line"]:
            for m in i["marks"]:
                out.setdefault(m + i["keys"][0], name)
    for k in ("mens", "menscologne", "cologne", "formen", "mensperfume"):
        out[k] = "Men's scents"
    return out


CHAT = _chat()
NAMES = sorted(set(CHAT.values()))


# Letters that look alike in print are treated as the same, so DOICE.CABBANA still reads as Dolce & Gabbana.
FOLD = str.maketrans({"g": "c", "0": "o", "q": "o", "l": "i", "1": "i", "j": "i"})
PLAIN = re.compile(r"(la)?[ec]?aude?pa?r[ef]?[eu][mn]e?|eau?d?e?to[il]+e?t+e|vaporisateur|naturalspray|naturaispray|madeinitaly")


@lru_cache(maxsize=None)
def _letters(k):
    return tuple(Counter(k).items())


@lru_cache(maxsize=50000)
def _in(k, text, floor=.86):
    """How well a spelling shows up inside one piece of text, 0 to 1. Long ones may have letters misread."""
    digits = re.search(r"\d", k)
    if digits:                                                    # "HAUL MILLION" must not read as "1 Million"
        return float(k.replace("o", "0") in text.replace("o", "0"))
    k, text = k.translate(FOLD), text.translate(FOLD)
    if k in text:
        return 1.0
    if len(k) < 6 or len(text) < len(k) - 1 or floor >= 1:
        return 0.0
    # Letters the two share anywhere cap how alike they can be, so most pairs are ruled out without comparing them.
    if 2 * sum(min(n, text.count(c)) for c, n in _letters(k)) < floor * (2 * len(k) - 1):
        return 0.0
    best, have, sm = 0.0, set(k), SequenceMatcher(None, "", k, autojunk=False)
    for size in (len(k) - 1, len(k), len(k) + 1):
        for at in range(max(1, len(text) - size + 1)):
            part = text[at:at + size]
            need = max(floor, best) * (len(k) + len(part))
            if len(have & set(part)) >= .6 * len(have) and 2 * sum(min(n, part.count(c)) for c, n in _letters(k)) >= need - 1e-9:
                sm.set_seq1(part)
                best = max(best, sm.ratio())
    return best if best >= floor else 0.0


def read(shot):
    """[(name, score)] for one picture. shot: [text, conf, x, y, height] rows. Big, central print beats boxes on a shelf behind."""
    rows = []
    for r in shot:
        t, h = PLAIN.sub("", key(r[0])), r[4] if len(r) > 4 else .03
        if len(t) >= 2 and r[1] >= .5:
            rows.append((t, h * (1.25 - abs(r[2] - .5)) * r[1] * (.6 if r[3] < .2 else 1), r[3]))
    rows.sort(key=lambda r: r[2])
    if not rows:
        return []
    # A name can be split over two or three lines, such as DAISY LOVE / MARC JACOBS / EAU SO SWEET.
    pieces = [(t, w) for t, w, _ in rows]
    for n in (2, 3):
        pieces += [("".join(r[0] for r in rows[i:i + n]), min(r[1] for r in rows[i:i + n])) for i in range(len(rows) - n + 1)
                   if rows[i + n - 1][2] - rows[i][2] < .28]

    def find(k, floor):
        if len(k) <= 4:                                          # "mcm", "her" and "lil" must stand alone
            return max((w for t, w in pieces if t.translate(FOLD) == k.translate(FOLD)), default=0.0)
        return max((_in(k, t, floor) * w for t, w in pieces), default=0.0)

    def part_of(w):
        return max((g * m for t, m in pieces if (g := _in(w, t, .8))), default=0.0)

    def best(keys, floor=.86):
        return max((find(k, floor) * (1 + min(len(k), 24) / 12) for k in keys), default=0.0)
    brands = {b: max(best([k for k in i["keys"] if len(k) < 10]), best([k for k in i["keys"] if len(k) >= 10], .8)) for b, i in BRANDS.items()}
    out = []
    for i in ITEMS:
        brand = brands[i["brand"]]
        if not i["line"]:
            if brand:
                out.append((title(i), brand * .5))
            continue
        first = i["keys"][0]
        if not brand and (i["shy"] or first in SHY or len(first) < 6):
            continue
        # A spelling with the brand in it, or a number, has to match exactly: a ribbon of BURBERRY BURBERRY isn't "My Burberry".
        exact = any(m in first for m in i["marks"] if len(m) > 3) or bool(re.search(r"\d", first))
        free = [k for k in i["keys"] if not exact and not any(m in k for m in i["marks"] if len(m) > 3)]
        line = max(best(free, .77 if brand and len(first) >= 9 else .86), best([k for k in i["keys"] if k not in free], 1.0))
        if brand and not exact:
            line = max(line, best(i["box"], .77))
            if len(i["words"]) > 1:                               # DONNA at the top and BORN IN ROMA at the bottom
                each = [part_of(w) for w in i["words"]]
                if all(each):
                    line = max(line, min(each) * (1 + min(len(first), 24) / 12))
        if line:
            out.append((title(i), line + brand * .6 if brand else line * .8))
    got = dict(out)
    for a in got:                                                 # small print that makes the name fuller wins over the big print
        got[a] = max([got[a]] + [s * 1.1 + got[a] * .6 for b, s in out if _words(b) < _words(a)])
    return sorted(got.items(), key=lambda r: -r[1])[:4]


def _words(name):
    return set(name.lower().split())


def variant(shot):
    flat = " ".join(key(r[0]) for r in shot)
    kind = next((n for n, rx in KIND if re.search(rx, flat.replace(" ", ""))), "")
    size = ""
    for r in shot:
        m = re.search(r"(?<!\d)(\d{1,3})\s*m[l1I]\b", r[0], re.I)
        if m and int(m[1]) in (5, 7, 10, 15, 20, 25, 30, 35, 40, 45, 50, 60, 65, 70, 75, 80, 90, 100, 120, 125, 150, 200, 236, 250):
            size = f"{m[1]} ml"
    return kind, size


def full(n):
    return " ".join(x for x in (n["name"], n["kind"], n["size"]) if x)


def settle(found):
    """found: {seq: name() result or None}, in selling order. Sellers run the same item several times in a row, so lots in
    one run share the size and type that most of them showed, and an unreadable lot inside a run is a guess, not a sure name."""
    seqs = sorted(found)
    for at, a in enumerate(seqs):
        l = found[a]
        if not l or l["name"] in BRANDS:
            continue
        for to in range(at + 1, min(at + 6, len(seqs))):         # up to four hard ones between two boxes that read the same
            m = found[seqs[to]]
            if m and m["name"] == l["name"]:
                for q in seqs[at + 1:to]:
                    found[q] = {**l, "sure": False}
                break
            if m and not _words(m["name"]) < _words(l["name"]):
                break
    runs, last = [], None
    for s in seqs:
        n = found[s]
        if not n:
            continue
        if last and last[0]["name"] == n["name"] and s - last[1] <= 3:
            runs[-1].append(n)
        else:
            runs.append([n])
        last = (n, s)
    top = lambda ns, k: max((v := [n[k] for n in ns if n[k]]), key=v.count, default="")
    for run in runs:
        for k in ("kind", "size"):
            best = top(run, k)
            for n in run:
                n[k] = best
    every = [n for n in found.values() if n]
    for k in ("kind", "size"):
        for n in every:
            if not n[k]:
                known = {m[k] for m in every if m["name"] == n["name"] and m[k] and (k == "kind" or m["kind"] == n["kind"])}
                n[k] = known.pop() if len(known) == 1 else ""
    return found


def name(shots):
    """{"name", "kind", "size", "sure"} for a lot from all its pictures, or None."""
    votes, kinds, sizes = {}, {}, {}
    for shot in shots:
        for n, s in read(shot):
            v = votes.setdefault(n, [0.0, 0])
            v[0], v[1] = v[0] + s, v[1] + 1
        k, z = variant(shot)
        if k:
            kinds[k] = kinds.get(k, 0) + 1
        if z:
            sizes[z] = sizes.get(z, 0) + 1
    if not votes:
        return None
    top = max(votes, key=lambda n: votes[n][0])
    fuller = [n for n in votes if _words(top) < _words(n) and votes[n][0] >= .3 * votes[top][0]]
    top = max(fuller, key=lambda n: votes[n][0], default=top)
    brand_only = top in BRANDS
    has = _words
    same = lambda n: any(n.startswith(b) and top.startswith(b) for b in BRANDS)          # sisters such as Gardenia and Magnolia
    rest = max((v[0] * (1.03 if same(n) else 1.25) for n, v in votes.items() if n != top and not has(n) <= has(top) and not has(top) <= has(n)), default=0)
    return {"name": top, "kind": max(kinds, key=kinds.get, default=""), "size": max(sizes, key=sizes.get, default=""),
            "sure": not brand_only and votes[top][0] > rest}
