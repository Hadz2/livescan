# LiveScan

Reads the TikTok Shop auction screen you mirror with AirServer and records lots, bids and winning banners.
Your scans stay on your PC. The internet is only used to download parts and to check this page for a newer version, unless you turn on automatic names with Claude (see the end).

## Set up once

1. Unzip the folder somewhere simple, such as Documents.
2. Double-click `setup.bat`. If it asks for Python, follow the one line it shows.
3. The end of setup should show lot 558 won at $6 and lot 559 unresolved.

## Updating

Download the new LiveScan zip to Downloads, close LiveScan and open it from the desktop icon. It finds the zip, asks,
tests the new version, then installs it. If the test fails, the old version stays. Scans are never replaced, and a
spare copy is saved as `data/before-update.db`. From 0.3 or older, unzip over the old folder and run `setup.bat` once.

## The summary

After you press Stop, **Summary** shows what sold best, what didn't do as well, what people asked for and what may be
worth buying. **Save for Claude** makes one file with everything in it. Choose **All my scans together** to combine LIVEs.

- Lots that look alike are grouped by photo. Check them, and type a name once to name the whole box.
- Names also link products to chat requests, so "Coconut oil bottle" matches "coconut oil pls".
- "Worth looking at buying" needs 3 or more sales at or above the middle price. Under 5 is marked an early sign.
- Fill in your costs to see the most you could pay per item. No fee or postage is assumed for you.

## Comparing sellers

Pick the seller before you press Start. For a saved scan, use **Whose LIVE was this?** under Results. **Compare
sellers** then shows prices, sales per hour, viewers and top requests side by side. The same-product table is the
fairest comparison, so use the same product name for every seller. Under 10 wins is marked "few".

## Product names

While a LIVE is being scanned, LiveScan listens to what this PC is playing and turns the talking into text on this PC. It
keeps the words, never the sound. It also reads names printed on the item. Suggestions say (check) until you press Use or
type your own. Turn listening off on the Scan tab. Don't play music or other videos during a scan. The speech reader
(77 MB, Apache-2.0, k2-fsa) downloads once.

## Reports for Claude

**Save for Claude** on the Summary tab makes one file to drop into a Claude chat.

A few seconds after each scan, a report is saved in `data/reports/scan-<number>`. Open this folder in the Claude desktop
app and ask it to check your latest scan. Buyers appear there as codes.

## Buyers and free shipping

**Buyers** shows how many people won once, twice or more, what repeat buyers won, and which products people fight
over. Fill in your fee, item cost, packing and postage to see how many items one person must win before free shipping
pays off. Works on scans made before 0.5 too.

- Buyers are matched by the name on the winning banner. Two people can share a name, and a misread can split one person.
- A competitor's buyers show as codes and are only matched within one LIVE. Yours show by name, across your LIVEs.
- The box numbers are "if these had been your sales". They are not the competitor's profit.

## Your own LIVEs

Under **Sellers and chat words**, add your account and tick **This is me**. Pick yourself as the seller when you scan.
LiveScan reads the screen a *viewer* sees, so mirror a second phone that is watching your LIVE, not the phone you are
broadcasting from. Enter what you paid for each product to see estimated profit: winning bids less your fee, other
costs, postage and product cost. It assumes every winner pays and leaves out ads, refunds and tax.

## Chat words

**Words showing up a lot in chat** lists words in 3 or more messages that you aren't tracking. Press **Track** to
count one as a request, including in saved scans. Add or remove words under **Sellers and chat words**. Chat from
scans made before 0.3 only has the lines that already looked like requests.

## The 60-second test

1. iPhone, or an iPad held upright: turn on Do Not Disturb, set Auto-Lock to Never, open a LIVE with an auction running, start mirroring.
2. Put AirServer on the left half of the screen, as tall as possible.
3. Double-click `run.bat`. Move the dashboard to the right half so it doesn't cover the phone.
4. Source: choose the AirServer window. If it isn't listed, choose "Drag a rectangle on monitor 1".
5. Press **Start**. Wait for the green **Ready** bar, usually within 10 seconds of an auction card showing.
6. Let it run 60 seconds while you write down each winning price you see. Press **Stop** and compare.

If the bar is not green, nothing is being counted. The bar says what to fix. If the green phone outline is wrong,
drag a new one around the phone in the preview.

## What the results mean

- **Confirmed win**: a readable "Winning bid $" banner. It is not proof the buyer paid.
- **Probable sale**: a sale was seen but the price or lot is unsure. It is not in any total until you confirm it.
- **No clear result**: no readable banner. The reason is shown. Use the buttons to settle it.
- **Scan check** (Summary): how much was caught and how sure each part is. That is coverage, not tested accuracy.
- **Unknown** or a dash: not readable. It never means zero.

The phone must stay visible. LiveScan reads that part of the screen, so a window on top of it hides it.

## Files

| File | Purpose |
|---|---|
| `check-pc.bat` | Lists monitors and windows, and times text reading on your PC |
| `test.bat` | Runs the automated tests |
| `data/livescan.db` | Your sessions. `data/replay.db` holds demo replays only |
| `data/evidence/` | Product and banner pictures |
| `STATUS.md` | What is done, tested and next |

## Updates

LiveScan checks its GitHub page when it opens and every 10 minutes. It downloads a newer version, tests it on this PC, saves
a copy of the scans and restarts, never during a scan. If the new version doesn't open, the old one comes back. Turn it off
under Settings. Anyone who can change the GitHub page can change the app, so keep two-step sign-in on for that account.

## Long scans

LiveScan keeps the PC awake only while a scan runs. It can't stop a closed lid, so leave the laptop open and plugged in. It warns
you when space runs low and keeps spare copies of your results (Settings, Storage). It never deletes scans or pictures.

## Automatic names with Claude (optional)

Off by default. If you paste your own Claude key on the Settings tab, LiveScan sends one picture of each product it can't name to Claude after a scan,
without the strips where TikTok shows gifts and chat, plus up to 40 product names it already uses. It sends no buyers, sellers or prices. The key is
kept in `data/claude-key.txt` on this PC. It stops at the monthly limit you set. Turn off removes the key.
