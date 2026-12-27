"""Decides whether readings can be trusted right now. Anything not `ready` pauses metrics."""
BLANK_AFTER, FROZEN_AFTER, UNREAD_AFTER = 2.0, 8.0, 8.0     # all inside the 12 s promise
NEED_READS, NEED_SPAN = 3, 0.8

MESSAGES = {
    "blank": "The picture is blank. Unlock the iPhone, open TikTok, and check AirServer is still mirroring.",
    "frozen": "The picture stopped moving. Check the iPhone is awake and the mirror is still connected.",
    "unreadable": "The auction card and viewer badge can't be read. Uncover the phone, or press Find phone again.",
    "resized": "The window changed size. Finding the phone again.",
    "lost": "The capture source stopped. Check AirServer is open, then start again.",
    "covered": "Another window is covering the phone. Move it out of the way.",
    "ended": "TikTok says this LIVE ended or is reconnecting. Check the iPhone.",
}


class Health:
    def __init__(self, check_frozen=True):
        self.check_frozen = check_frozen
        self.state, self.reason = "waiting", ""
        self.message = "Looking for the phone. Keep the whole mirrored screen visible."
        self.reads, self.last_good = [], None
        self.blank_since = self.moved_at = self.started = None
        self.card = (None, "")            # last time and kind of any card
        self.viewer_t = None

    def restart(self, t):
        """New phone position: earn trust again from zero."""
        self.reads, self.last_good, self.started = [], None, t
        self.moved_at = t
        if self.state != "failed":
            self.state = "validating"
            self.message = "Phone found. Checking that the text is readable."

    def credible(self, t, what, kind=""):
        """Returns True at the moment the feed becomes ready."""
        self.last_good = t
        if what == "card":
            self.card = (t, kind)
        else:
            self.viewer_t = t
        if self.state == "ready":
            return False
        self.reads = [r for r in self.reads if t - r[0] < 20] + [(t, what)]
        kinds = {w for _, w in self.reads}
        if len(self.reads) >= NEED_READS and kinds == {"card", "viewers"} \
                and t - self.reads[0][0] >= NEED_SPAN:
            self.state, self.reason, self.message = "ready", "", "Capture is working."
            return True
        if self.state == "validating" and kinds == {"viewers"} and len(self.reads) >= NEED_READS:
            self.message = "Phone found and viewers readable. Waiting for an auction card to finish the check."
        return False

    def fail(self, t, reason):
        """Returns True when this is a new failure."""
        new = self.state != "failed" or self.reason != reason
        first = self.state != "failed"
        self.state, self.reason, self.message = "failed", reason, MESSAGES[reason]
        self.reads = []
        return new and first

    def tick(self, t, blank, moved, have_box=True):
        """Returns a failure reason or None."""
        if self.started is None:
            self.started = self.moved_at = t
        if moved:
            self.moved_at = t
        self.blank_since = (self.blank_since if self.blank_since is not None else t) if blank else None
        if blank and t - self.blank_since >= BLANK_AFTER:
            return "blank"
        if self.check_frozen and have_box and not blank and t - self.moved_at >= FROZEN_AFTER:
            return "frozen"
        base = self.last_good if self.last_good is not None else self.started
        if not blank and t - base >= UNREAD_AFTER:
            return "unreadable"
        return None

    def feed(self, t):
        if self.state == "failed":
            return "LIVE ended or reconnecting" if self.reason == "ended" else "capture problem"
        ct, kind = self.card
        if ct is not None and t - ct < 6:
            return {"other": "product card or showcase open", "win": "winner banner"}.get(kind, "auction running")
        if self.viewer_t is not None and t - self.viewer_t < 12:
            return "LIVE is on, no auction card showing"
        return "checking"
