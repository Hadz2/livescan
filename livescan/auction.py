"""Auction state machine. Only a readable winning banner creates a win."""
import re
from dataclasses import dataclass, field

from .readers import MIN_CONF, Card, money

OPENING, BIDDING, CLOSE_PENDING = "opening", "bidding", "close_pending"
WON, NO_SALE, INTERRUPTED, UNRESOLVED = "won", "no_sale", "interrupted", "unresolved"
LIVE = (OPENING, BIDDING, CLOSE_PENDING)
SURE = 0.88                  # one reading this good is enough
CARD_GONE_AFTER = 8.0        # seconds without a card before an auction is unresolved
BANNER_REPEAT = 10.0         # same banner seen again within this is the same sale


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
    needs_review: bool = False
    flags: list = field(default_factory=list)
    raw: list = field(default_factory=list)
    banner_raw: list = field(default_factory=list)
    product_t: float | None = None
    banner_t: float | None = None

    def flag(self, text):
        if text not in self.flags:
            self.flags.append(text)

    @property
    def confirmed(self):
        return self.state == WON and not self.needs_review


class Machine:
    """Feed observe(t, card) in time order. on_change(auction, what, card) fires on every update;
    `what` is "active", "banner" or "state"; card is the reading that caused it, so its own crop is saved."""

    def __init__(self, on_change=lambda a, what, card=None: None, first_seq=1):
        self.on_change = on_change
        self.seq = first_seq
        self.cur = None
        self.last_card_t = None
        self.pending_lot = None
        self.pending_price = None
        self.pending_win = None
        self.banner = None           # (price, person, last seen)

    # ---- helpers
    def _new(self, t, card):
        a = Auction(self.seq, t, card.lot, card.title, last_t=t)
        self.seq += 1
        self.cur, self.pending_lot, self.pending_price, self.pending_win = a, None, None, None
        return a

    def _close(self, t, state, flag=None):
        a = self.cur
        if a and a.state in LIVE + (INTERRUPTED,):
            a.state, a.end_t = state, t
            if flag:
                a.flag(flag)
            if state != NO_SALE:
                a.needs_review = True
            self.on_change(a, "state")

    @staticmethod
    def _jump(old, new):
        return old is not None and new > max(old * 3, old + 2000)

    # ---- input
    def observe(self, t, card: Card):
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
        elif self.cur and self.cur.state in LIVE and t - self.last_card_t > CARD_GONE_AFTER:
            self._close(t, UNRESOLVED, "auction card disappeared without a readable result")

    def interrupt(self, t, why):
        if self.cur and self.cur.state in LIVE:
            self.cur.state = INTERRUPTED
            self.cur.flag(f"capture interrupted: {why}")
            self.cur.needs_review = True
            self.on_change(self.cur, "state")

    def finish(self, t, why="session stopped before a result"):
        if self.pending_win:
            self._accept_win(*self.pending_win, sure=False)
        self._close(t, UNRESOLVED, why)

    def _active(self, t, card):
        if card.conf < MIN_CONF:
            if self.cur and self.cur.state in LIVE:
                for p in card.problems:
                    self.cur.flag(p)
                self.cur.last_t = t
            return
        if self.pending_win:                     # one weak banner reading, then a new card
            self._accept_win(*self.pending_win, sure=False)
        a = self.cur
        if a is None or a.state not in LIVE + (INTERRUPTED,):
            a = self._new(t, card)
        elif self._is_new_lot(t, a, card):
            self._close(t, UNRESOLVED, "next lot appeared before a winning banner was seen")
            a = self._new(t, card)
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
        if card.timer is not None and card.timer <= 1:
            a.state = CLOSE_PENDING
        self.on_change(a, "active", card)

    def _is_new_lot(self, t, a, card):
        if card.lot and a.lot and card.lot != a.lot:
            if card.lot_conf >= SURE or self.pending_lot == card.lot:
                return True
            self.pending_lot = card.lot
            return False
        self.pending_lot = None
        # Same or missing lot number, but bidding is back at the start.
        return bool(card.starting and a.start_price is not None and a.last_bid is not None
                    and a.state != OPENING and card.price < a.last_bid)

    def _bid_ok(self, t, a, card):
        old = a.last_bid
        odd = old is not None and (card.price < old or self._jump(old, card.price))
        if not odd:
            self.pending_price = None
            return True
        a.flag(f"suspicious bid change {money(old)} to {money(card.price)}")
        seen = self.pending_price
        if card.price > old and card.next_bid is not None and seen and seen[0] == card.price and t - seen[1] >= 0.4:
            self.pending_price = None
            a.needs_review = True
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
        if a and a.state == WON and self.banner:
            price, person, seen = self.banner
            same_person = _norm(person) == _norm(card.person) or not card.person or not person
            if t - seen <= BANNER_REPEAT and price == card.price and same_person:
                self.banner = (price, person or card.person, t)
                return                           # the same banner, still on screen
            if t - seen <= 1.5 and same_person and _norm(person):
                a.flag(f"banner later read as {money(card.price)}")
                a.needs_review = True
                self.banner = (price, person, t)
                self.on_change(a, "state")
                return
        if card.conf >= SURE:
            self._accept_win(t, card, sure=True)
        elif self.pending_win and self.pending_win[1].price == card.price:
            self._accept_win(t, card, sure=card.conf >= MIN_CONF)
        else:
            self.pending_win = (t, card)

    def _accept_win(self, t, card, sure):
        self.pending_win = None
        a = self.cur
        if a is None or a.state not in LIVE + (INTERRUPTED,):
            a = self._new(t, Card())
            a.flag("winning banner seen without its bidding, so lot and product are unknown")
            a.needs_review = True
        elif a.state == INTERRUPTED:
            a.flag("bidding was interrupted, so confirm this banner belongs to this lot")
            a.needs_review = True
        if not sure:
            a.flag("low-confidence winning banner")
            a.needs_review = True
        if a.last_bid is not None and card.price < a.last_bid:
            a.flag(f"winning price {money(card.price)} is below last bid {money(a.last_bid)}")
            a.needs_review = True
        if self._jump(a.last_bid, card.price):
            a.flag(f"suspicious jump {money(a.last_bid)} to {money(card.price)}")
            a.needs_review = True
        if a.product_t is not None and t - a.product_t > 4:
            a.flag("product photo is more than 4 s older than the banner")
            a.needs_review = True
        a.state, a.win_price, a.win_conf, a.winner = WON, card.price, card.conf, card.person
        a.end_t = a.last_t = a.banner_t = t
        a.banner_raw = card.raw
        self.banner = (card.price, card.person, t)
        self.on_change(a, "banner", card)


def _norm(name):
    return re.sub(r"\W+", "", name or "").lower()
