"""Auction state machine. Only a readable winning banner creates a win.

A sale, its price, its buyer and its product are doubted separately, so an old photo never hides a clear sale.
"""
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from .readers import MIN_CONF, Card, money

OPENING, BIDDING, CLOSE_PENDING = "opening", "bidding", "close_pending"
WON, NO_SALE, INTERRUPTED, UNRESOLVED, GIVEAWAY = "won", "no_sale", "interrupted", "unresolved", "giveaway"
LIVE = (OPENING, BIDDING, CLOSE_PENDING)
GONE = "auction card disappeared without a readable result"
SURE = 0.88                  # one reading this good is enough
CARD_GONE_AFTER = 8.0        # seconds without a card before an auction is unresolved
BANNER_REPEAT = 10.0         # same price and buyer again within this, with no bidding between, is the same sale
BANNER_HOLD = 3.0            # readings this close with nothing else on screen between are one banner
REOPEN, LATE_BANNER = 45.0, 20.0     # how long a hidden card may come back for the same lot, or show its banner
ECHO = 4.0                   # the old bid card can flash back this soon after the banner

# What each flag puts in doubt. Flags not listed are notes that doubt nothing.
DOUBTS = [("winning banner seen without its bidding", "sale"), ("bidding was interrupted", "sale"),
          ("could be a repeat of the sale before", "repeat"),
          ("low-confidence winning banner", "price"), ("banner later read as", "price"), ("winning price", "price"),
          ("suspicious jump", "price"), ("banner readings disagree", "price"), ("only one reading of the price", "price"),
          ("winner name was read", "buyer"), ("product photo is", "product"), ("bid card was hidden before", "product")]


def doubts(flags):
    """{"price": [flags], ...} for everything uncertain about an auction. Works on scans saved by any version."""
    out = {}
    for f in flags:
        for start, what in DOUBTS:
            if f.startswith(start):
                out.setdefault(what, []).append(f)
                break
    return out


def verdict(state, flags):
    """confirmed | probable | unresolved | unsold | giveaway, or the state itself while the auction is running."""
    if state in LIVE:
        return state
    if state == WON:
        d = doubts(flags)
        return "unresolved" if "repeat" in d else "probable" if "sale" in d or "price" in d else "confirmed"
    return {NO_SALE: "unsold", GIVEAWAY: "giveaway"}.get(state, "unresolved")


def same_name(a, b):
    """same | near (a letter or so misread or cut off) | blank (one wasn't readable) | differ"""
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return "blank"
    if a == b:
        return "same"
    if min(len(a), len(b)) >= 3 and (a.startswith(b) or b.startswith(a) or SequenceMatcher(None, a, b, autojunk=False).ratio() >= .8):
        return "near"
    return "differ"


@dataclass
class Auction:
    seq: int
    first_t: float
    lot: str | None = None
    title: str = ""
    state: str = OPENING
    start_price: int | None = None
    last_bid: int | None = None
    next_bid: int | None = None
    win_price: int | None = None
    win_conf: float | None = None
    winner: str = ""
    shipping: str | None = None
    timer_first: int | None = None
    timer_max: int | None = None
    timer_last: int | None = None
    timer_resets: list = field(default_factory=list)
    last_t: float = 0.0
    end_t: float | None = None
    bid_seen: bool = False
    gone: bool = False           # closed only because the card disappeared
    notes: list = field(default_factory=list)      # flags that stay
    judged: list = field(default_factory=list)     # flags worked out again with each banner reading
    reads: list = field(default_factory=list)      # every banner reading: t, price, conf, person, raw
    raw: list = field(default_factory=list)
    banner_raw: list = field(default_factory=list)
    product_t: float | None = None
    banner_t: float | None = None

    def flag(self, text):
        if text not in self.notes:
            self.notes.append(text)

    @property
    def flags(self):
        return self.notes + self.judged

    @property
    def needs_review(self):
        return verdict(self.state, self.flags) in ("probable", "unresolved") or self.state == INTERRUPTED

    @property
    def confirmed(self):
        return verdict(self.state, self.flags) == "confirmed"


class Machine:
    """Feed observe(t, card) in time order. on_change(auction, what, card) fires on every update;
    `what` is "active", "banner" or "state"; card is the reading that caused it, so its own crop is saved."""

    def __init__(self, on_change=lambda a, what, card=None: None, first_seq=1):
        self.on_change = on_change
        self.seq = first_seq
        self.cur = None
        self.last_card_t = None
        self.pending_lot = self.pending_price = self.pending_restart = None
        self.banner_t = None         # last time the current sale's banner was seen
        self.broken = False          # something else was on screen since then
        self.gift_t = None

    # ---- helpers
    def _new(self, t, card):
        a = Auction(self.seq, t, card.lot, card.title, last_t=t)
        self.seq += 1
        self.cur, self.pending_lot, self.pending_price, self.pending_restart = a, None, None, None
        return a

    def _close(self, t, state, flag=None):
        a = self.cur
        if a and a.state in LIVE + (INTERRUPTED,):
            a.state, a.end_t = state, t
            if flag:
                a.flag(flag)
            self.on_change(a, "state")

    @staticmethod
    def _jump(old, new):
        return old is not None and new > max(old * 3, old + 2000)

    # ---- input
    def observe(self, t, card: Card):
        if card.kind not in ("win", "unreadable"):
            self.broken = True
        if card.kind == "active":
            self.last_card_t = t
            self._active(t, card)
        elif card.kind == "win":
            self.last_card_t = t
            self._win(t, card)
        elif card.kind == "no_sale":
            self.last_card_t = t
            if self.cur and self.cur.state in LIVE and card.conf >= SURE:
                self.cur.banner_raw = card.raw
                self._close(t, NO_SALE)
        else:
            if card.kind == "giveaway":
                self._giveaway(t, card)
            if self.cur and self.cur.state in LIVE and t - self.last_card_t > CARD_GONE_AFTER:
                self.cur.gone = True
                self._close(t, UNRESOLVED, GONE)

    def _giveaway(self, t, card):
        """One record per giveaway card, never a sale. A running auction is left alone."""
        new = self.gift_t is None or t - self.gift_t > 30
        self.gift_t = t
        if new and not (self.cur and self.cur.state in LIVE):
            a = Auction(self.seq, t, title="Giveaway", state=GIVEAWAY, last_t=t, end_t=t, banner_raw=card.raw)
            self.seq += 1
            self.on_change(a, "state")

    def interrupt(self, t, why):
        if self.cur and self.cur.state in LIVE:
            self.cur.state = INTERRUPTED
            self.cur.flag(f"capture interrupted: {why}")
            self.on_change(self.cur, "state")

    def finish(self, t, why="session stopped before a result"):
        self._close(t, UNRESOLVED, why)

    def _active(self, t, card):
        if card.conf < MIN_CONF:
            if self.cur and self.cur.state in LIVE:
                for p in card.problems:
                    self.cur.flag(p)
                self.cur.last_t = t
            return
        a = self.cur
        if a and self._echo(t, a, card):
            return a.flag("the old bid card came back for a moment after the banner")
        if a and self._came_back(t, a, card):
            a.state, a.end_t, a.gone = BIDDING, None, False
            a.notes.remove(GONE)
            a.flag(f"bid card disappeared for {t - a.last_t:.0f} s and came back")
        if a is None or a.state not in LIVE + (INTERRUPTED,):
            a = self._new(t, card)
        elif self._is_new_lot(t, a, card):
            self._close(t, UNRESOLVED, "next lot appeared before a winning banner was seen")
            a = self._new(t, card)
        elif self.pending_restart is not None:
            restarted, self.pending_restart = self.pending_restart, None
            if restarted == "seen twice":
                self._close(t, UNRESOLVED, "countdown started over with no bid seen, so it probably didn't sell")
                a = self._new(t, card)
            else:
                self.pending_restart = restarted
                return                           # countdown jumped back up once: wait for a second look
        elif card.lot and a.lot and card.lot != a.lot:
            return                               # changed lot number seen once: wait for a second look
        if a.state == INTERRUPTED:
            a.flag("resumed after interruption, so bids may be missing")
        a.lot, a.title = a.lot or card.lot, a.title or card.title
        if not self._bid_ok(t, a, card):
            return
        if card.starting and a.start_price is None:
            a.start_price = card.price
        self._timer(t, a, card)
        a.last_bid, a.next_bid, a.last_t = card.price, card.next_bid, t
        a.shipping = card.shipping or a.shipping
        a.raw, a.product_t = card.raw, t
        a.state = OPENING if card.starting else BIDDING
        a.bid_seen = a.bid_seen or not card.starting
        if card.timer is not None and card.timer <= 1:
            a.state = CLOSE_PENDING
        self.on_change(a, "active", card)

    def _echo(self, t, a, card):
        """The finished lot's own bid card flashing back, not a new auction: same lot and price, countdown not restarted."""
        return (a.state == WON and self.banner_t is not None and t - self.banner_t <= ECHO and card.lot == a.lot
                and not card.starting and card.price in (a.last_bid, a.win_price)
                and (card.timer is None or a.timer_last is None or card.timer <= a.timer_last))

    def _came_back(self, t, a, card):
        """The card was hidden and the same lot is still running. Without a lot number this can't be known."""
        return (a.state == UNRESOLVED and a.gone and card.lot and card.lot == a.lot and not card.starting
                and t - a.last_t <= REOPEN and a.last_bid is not None and card.price >= a.last_bid
                and not self._jump(a.last_bid, card.price))

    def _is_new_lot(self, t, a, card):
        if card.lot and a.lot and card.lot != a.lot:
            if card.lot_conf >= SURE or self.pending_lot == card.lot:
                return True
            self.pending_lot = card.lot
            return False
        self.pending_lot = None
        # Same or missing lot number, but the card says "Starting bid" again after bids were seen.
        if card.starting and a.bid_seen:
            return True
        # No bids at all, the countdown ran out and then started over: two auctions that look the same.
        up = card.starting and card.timer is not None and a.timer_last is not None and a.timer_last <= 2 \
            and card.timer >= a.timer_last + 3
        self.pending_restart = ("seen twice" if self.pending_restart else "seen once") if up else None
        return False

    def _bid_ok(self, t, a, card):
        old = a.last_bid
        odd = old is not None and (card.price < old or self._jump(old, card.price))
        if not odd:
            self.pending_price = None
            return True
        a.flag(f"suspicious bid change {money(old)} to {money(card.price)}")
        seen = self.pending_price
        # A real jump keeps going: the button agrees, and a later frame shows the same bid or a little more.
        if seen and t - seen[1] >= 0.4 and card.price >= seen[0] > old and card.next_bid is not None \
                and not self._jump(seen[0], card.price):
            self.pending_price = None
            return True
        if not seen or seen[0] != card.price:
            self.pending_price = (card.price, t)
        self.on_change(a, "state")
        return False

    def _timer(self, t, a, card):
        if card.timer is None:
            return
        if a.timer_first is None:
            a.timer_first = card.timer
        if a.timer_last is not None and card.timer >= a.timer_last + 2:
            a.timer_resets.append({"t": round(t, 2), "from": a.timer_last, "to": card.timer,
                                   "bid_before": a.last_bid, "bid_after": card.price})
        a.timer_last = card.timer
        a.timer_max = max(a.timer_max or 0, card.timer)

    def _win(self, t, card):
        a = self.cur
        repeat = False
        if a and a.state == WON and self.banner_t is not None:
            gap, price = t - self.banner_t, card.price in {r["price"] for r in a.reads}
            who = same_name(a.winner, card.person)
            # Still the same banner: nothing else was on screen, and the price or the buyer still matches.
            held = gap <= BANNER_HOLD and not self.broken and (price or who != "differ")
            # Or it flickered: then both have to match.
            if held or gap <= BANNER_REPEAT and price and who != "differ":
                self._read(t, a, card)
                return self.on_change(a, "banner" if a.banner_raw == card.raw else "state", card)
            repeat = gap <= BANNER_REPEAT and (price or who in ("same", "near"))
        late = (a and a.state == UNRESOLVED and a.gone and t - a.last_t <= LATE_BANNER and a.last_bid is not None
                and card.price >= a.last_bid and not self._jump(a.last_bid, card.price))
        if late:
            a.notes.remove(GONE)
            a.flag("bid card was hidden before the banner, so check this is the right product")
        elif a is None or a.state not in LIVE + (INTERRUPTED,):
            a = self._new(t, Card())
            a.flag("winning banner seen without its bidding, so lot and product are unknown")
            if repeat:
                a.flag("could be a repeat of the sale before it")
        elif a.state == INTERRUPTED:
            a.flag("bidding was interrupted, so confirm this banner belongs to this lot")
        if a.product_t is not None and t - a.product_t > 4:
            a.flag("product photo is more than 4 s older than the banner")
        a.state, a.gone, a.end_t, a.last_t = WON, False, t, t
        self._read(t, a, card)
        self.on_change(a, "banner", card)

    def _read(self, t, a, card):
        """Add one banner reading and decide the price and buyer from all of them."""
        self.banner_t, self.broken = t, False
        if len(a.reads) < 12:
            a.reads.append({"t": round(t, 2), "price": card.price, "conf": round(card.conf, 3), "person": card.person, "raw": card.raw})
        step = max(100, (a.next_bid or 0) - (a.last_bid or 0))
        fits = lambda p: a.last_bid is not None and a.last_bid <= p <= a.last_bid + 3 * step
        votes = {}
        for r in a.reads:
            votes.setdefault(r["price"], []).append(r)
        price = max(votes, key=lambda p: (sum(r["conf"] for r in votes[p]), fits(p)))
        mine, others = votes[price], len(a.reads) - len(votes[price])
        strong = sum(r["conf"] >= SURE for r in mine)
        a.judged = []
        if others:
            said = ", ".join(f"{money(p)} x{len(v)}" for p, v in sorted(votes.items(), key=lambda v: -len(v[1])))
            clear = len(mine) >= (2 if fits(price) else 3) and len(mine) >= 2 * others
            a.judged.append(("one banner reading was different: " if clear else "banner readings disagree: ") + said)
        if not strong and not (len(mine) > 1 and fits(price) and max(r["conf"] for r in mine) >= MIN_CONF):
            a.judged.append("low-confidence winning banner")
        elif strong == 1 and len(mine) == 1 and not fits(price):
            a.judged.append("only one reading of the price, and the bids seen don't back it up")
        if a.last_bid is not None and price < a.last_bid:
            a.judged.append(f"winning price {money(price)} is below last bid {money(a.last_bid)}")
        if self._jump(a.last_bid, price):
            a.judged.append(f"suspicious jump {money(a.last_bid)} to {money(price)}")
        named = [r for r in a.reads if _norm(r["person"])]
        if named:
            count = {}
            for r in named:
                count[r["person"]] = count.get(r["person"], 0) + r["conf"]
            a.winner = max(count, key=count.get)
            if any(same_name(a.winner, n) == "differ" for n in count):
                a.judged.append("winner name was read in different ways")
        best = max(mine, key=lambda r: (r["person"] == a.winner, r["conf"]))
        a.win_price, a.win_conf, a.banner_raw = price, max(r["conf"] for r in mine), best["raw"]
        a.banner_t = a.reads[0]["t"]


def _norm(name):
    return re.sub(r"\W+", "", name or "").lower()
