# Status

**0.2.0.** Milestone 1 runs on the Windows laptop. First real LIVE (Monitor 1, about 2 minutes): 3 confirmed wins and 1
"needs review", and all 4 prices match their saved banners. Whether any win was missed is not known: no tally was kept.

- **0.13.0**: reads an upright iPad (`IPAD` in `layout.py`), told apart by the shape of the box. Places come from 3 real screenshots of one 1640x2360
  iPad, read right down to a 780 px tall window. Other iPad sizes, sideways iPads, and a real iPad scan through AirServer are not tested.
- **0.12.0**: optional naming by Claude (`claude.py`), off until the user pastes their own key on Settings. After a scan it sends one cropped picture
  per product that has no sure name, cheapest model first and a better one only when unsure, under a monthly limit. Print read off the box and typed
  names always win. Tested with the real library against a pretend server. Real answers, their accuracy and the real bill are not tested yet.
- **0.11.4**: "Add names from Claude" on the Summary tab loads a names file for the one scan it was made from and never replaces a typed name. More perfume lines in the catalog. Up to four hard boxes between two that read the same now get that name as a guess (check). Tested on Linux; not yet used on the Windows laptop.
**0.11.3** reads the names in every scan before comparing any photos, and says when the chosen scan's names are done.

**0.11.2** shows the scan list right away: `names.glance` never waits, matching is about 6 times faster with the same results, and the
dropdown is only rebuilt when it changed. Late answers for another scan are ignored.

**0.11.1** fixes box names not showing up after an old scan was read again (`names.suggest` cached by row count only), and counts
names left separately from photos left. The page now also refreshes itself when no scan was run since opening.

**0.11.0** is for perfume and beauty sellers, after the first long real scan (110 minutes, 225 sales, no names, 72 minutes not counted).
- `catalog.py` is a list of brands and products. Boxes are matched to it even with misread letters. On 71 pictures from that scan
  (one picture per lot, which were also used to write the rules, so expect less on a new seller) 60 lots gave 46 with a name.
  Unsure names show "(check)". Clear ones group lots by themselves, and a typed name always wins.
- Chat uses the same list plus the user's own words. "followed the LIVE creator" is no longer chat. Saved chat is sorted again once.
- `photos.read_text` reads all boxes first, and lookalike matching comes after. Old scans are studied again once.
- A slow PC now replaces waiting bids with the newest one (`merged_frames`). Banners always stay queued.
- Scan check and the summary list why minutes weren't counted. The cause of the 72 minutes is not known yet.
- `reports.pack` makes Save for Claude one HTML file: summary, every lot, small pictures, and the data in `<script id="data">`.
  Buyers are codes. Not yet used by the user on Windows.

**0.10.1** lets Save for Claude work before the photos are studied (`reports.ready`).

**0.10.0** is Phase A: accuracy and long-scan safety. Phases B to E are not approved yet, so don't start them.
- `auction.py`: a sale, its price, buyer and product are doubted separately (`doubts`, `verdict`). Price and name are voted on over
  several banner readings (`Auction.reads`). Records are never joined on price or name alone. The same banner must be unbroken, or
  match on both within 10 s with no bidding between. Unsure ones stay separate, marked "could be a repeat".
- Outcomes: win, probable (never in totals), unresolved, no_sale, giveaway, duplicate, rejected. Old scans are re-judged when read,
  and the saved rows are not changed. Totals of old scans can therefore go up (clear sales held back only by an old photo).
- `readers.chat_meaning`: only `request` and `restock` count as demand. `requests.avoid` holds what people don't want.
- `guard.py`: stay-awake during live scans, free-space warning, checked database copies in `data/backups`. Scans and pictures are
  never deleted. To restore: close LiveScan, copy a backup over `data/livescan.db`, and remove `livescan.db-wal` and `-shm`.
- `accuracy.py`: `python -m livescan accuracy template answers.csv`, fill it in, then `accuracy video.mp4 answers.csv`. Use
  `--keep-apart` for recordings never used for tuning. Results go to `data/accuracy.json` and the Scan check panel.
- Each lot also keeps `-before.jpg` and `-after.jpg` as evidence only. They can show another item, so nothing is named from them.
- Accuracy on real LIVEs is NOT measured yet: no recording has been supplied. Simulated LIVEs only show the new rules beat the old.
  Not tested on Windows: stay-awake. Not seen for real: TikTok's giveaway and no-sale cards (wording is a guess).

**0.9.2** finds where each seller holds items. Photos now cover the whole scene down to the bid card (it stopped at 63% of
the screen, which cut off items shown at table height). `photos.usual_spots` learns the usual spot per live, `Matcher.look`
zooms in there, and `chat_rows` keeps chat out of the printed names. Scans made before this can't get the missing part back.
Checked on five real screenshots and made-up scenes, not yet on a second real seller.

**0.9.0** updates itself from its public GitHub page (`update.py`: `newer`, `fetch`, `rollback`). To release: raise
`__version__`, run the tests, push to `main`. Laptops check on opening and every 10 minutes, test the download, then restart
when idle. Never push screenshots, scans, seller names or the build brief. Rehearsed on Linux against a pretend GitHub,
including a broken release that rolled back. Not yet tested on Windows.

**0.8.0** names products and takes clearer pictures. `listen.py` is a separate low-priority process that turns the PC's
sound into text during a live scan (words only, no audio saved, table `speech`). `names.py` suggests names from that and
from text read off the item (table `looks`), shown as "(check)" until the user accepts one. Photos: sharpest frame of each
second in native pixels, cropped to what differs from the scan's fixed background. Old scans are studied again once.
`summary.json` has `lots_said`: what the host said per lot, plus `heard` and `printed`. Listening was tested on Linux with a
synthetic voice and a virtual speaker, not on Windows or with a real host.

**0.7.0** adds `data/reports/all-scans.json` (`insights.py`: best times, bid drivers, buyer habits, seller playbooks, chat by
product), a Best times table, and hands-free updates (`workcopy` and `deploy`, see CLAUDE.md). Update and restart were
rehearsed on Linux only. The insight maths was checked on synthetic scans, not real ones.

**0.6.0** adds the tabbed layout, dark mode, a sold-photo strip, a beep when the phone drops, automatic reports, and
treats a scan restarted within 30 minutes on the same seller as one LIVE when counting buyers.

## If the user asks you to check a scan

Read `data/reports/scan-<id>/` (highest id is newest). It is written a few seconds after a scan ends, while LiveScan is
open. `summary.json` has everything, `lots.csv` every lot, `summary.html` is for the user. Photos are in
`data/evidence/<id>/`. Do not edit `data/livescan.db`. Then tell the user in plain words: what sold best, prices, repeat
buyers, requests, and pauses. Look for gaps in lot numbers (possible missed sales) and compare a few prices with the
`-banner.jpg` pictures. Sample sizes matter: say so when there are few wins. Use plain words.

**0.5.0** adds buyers: repeat wins, bidders per product, free-shipping break-even (`buyers.py`). All derived from readings
that were already saved, so old scans work. Name matching was only checked on 5 real names plus synthetic lots.

**0.4.0** updates itself from a zip in Downloads (`update.py`), tested on Linux only.

**0.3.0** adds seller comparison (also per product), own LIVEs with estimated profit, editable sellers and chat words,
trending chat words, a desktop icon, and a check that stops a second copy opening. It also fixes the summary staying on
"Studying photos" after Stop. The 0.2 to 0.3 update was rehearsed on a copy with saved scans. Not yet on the laptop.

Added in 0.2: up to 6 photos per lot with the clearest chosen, lookalike grouping (local CLIP model), LIVE summary with
buy / watch / skip lists, chat questions by type, cost ceiling, all-scan totals, and better duplicate-message handling.

## Tested (Linux container, 4 cores, Python 3.11)

| Check | Result |
|---|---|
| Five real frames at native size, black sidebars, 332x721 on 1024x768, 448x973 on 1920x1080 with bright second window | Pass: one $6 win (558), 559 unresolved |
| Viewers 125, 120, 118, 119 and one coconut oil request at all four layouts | Pass |
| Buyers 5,122 | Pass at three layouts. Reported unknown at 332 px |
| Wrong crop, blank, frozen, covered, resized: warned within 12 s, counted nothing meanwhile | Pass |
| Same price on two lots, repeated banner, timer reset, listing switch, lot reset, $35 to $355, weak banner, crash recovery, missing shipping, overlapping chat | Pass (synthetic) |
| Video file input | Pass on a clip made from the frames |
| Threaded capture of a virtual 1920x1080 desktop | 4 pictures/sec, 0 skipped, about 150 ms per card |
| Dashboard replay, labels, CSV | Pass in Chromium |
| Windows packages exist for every pinned dependency, 3.11 and 3.12 | Pass |

OCR: RapidOCR was 30/30 on exact card prices and viewers. Tesseract misread several of the same crops ($1 as $11,
125 as 425). This was not measured on the laptop. `check-pc.bat` does that.

## Not tested

- Picking the AirServer window directly, DPI scaling and the covered-window check
- Accuracy over many lots. Lookalike grouping on a real LIVE: the 0.85 cutoff comes from only 5 real frames
  (same item 0.87-0.91, different 0.69-0.78) and the same box from two angles scored 0.78, so it will miss some
- A real no-sale banner, showcase card or "LIVE ended" screen: none were supplied, so their wording is a guess
- The desktop icon script (`desktop-icon.ps1`) and the second-copy check on Windows
- Trending words on a real busy chat. The host's own broadcast screen: only the viewer screen is supported
- Phones that are not 19.5:9 (iPhone SE). Runs longer than a minute

## Design notes for the next session

- `layout.py` finds the phone from the white 4:1 card. `readers.py` reads. `auction.py` decides events.
  `health.py` decides trust. `pipeline.py` joins them. `runner.py`, `server.py` and `static/` are the app.
- Words are split by pixel gaps because OCR drops spaces ("#558 7-" became "5587").
- The buyers bag icon was read as a leading 1 (15122), so that number is re-read from a fixed left edge.
- Readings taken before the feed is trusted are held, then recorded once it is ready.
- `words.py` splits run-together chat. Every chat message is saved without account names (kind `chat` if it asks for
  nothing). Changing the word list re-tags saved messages and never edits their text.
- Edits are stored in `edits`. Raw readings are never changed.
- `failed.csv` is imported as a `capture_failure` session with no sales.

## Checklist

- [x] M1 replay, video and screen inputs, phone finder, editable overlays, health, state machine, storage, dashboard, tests
- [x] M1 on the laptop: setup.bat and a short real LIVE
- [ ] M1 10-minute scan checked against a hand tally
- [x] M1 editing sellers in the dashboard
- [ ] M1 editing categories
- [ ] M2 competitor research (started: grouping, naming, requests, question types, trending words, seller comparison)
- [ ] M3 dashboard reports and economics (started: summary, saved page, cost ceiling)
- [ ] M4 long runs and sourcing

## Next action

10-minute scan with a hand tally of every winner. Compare, then tune the lookalike cutoff on those photos.
