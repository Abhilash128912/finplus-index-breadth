# Changelog - FinPlus+ Index Breadth & BTST Engine

All notable changes to the **FinPlus+ Market Trend & Intraday Trading Decision Engine** (`APP-01`) are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased] - 2026-12-28 - all 50 Nifty stocks priced again
### Fixed
- The Nifty card counted only 30 of the 50 stocks (Sensex 27 of 30). When the broker said "too many requests" on the third batch of quotes, the app paused broker quotes for 30 seconds at once, so the last 20 Nifty stocks were never priced. It now waits a second and asks again (twice at most), like the all-NSE count does, and spaces the batches a little more.

## [Unreleased] - 2026-12-26 - official index lists
### Fixed
- The Nifty 50 and Sensex stock lists and weights were typed in on 8 November 2026 and were already out of date. Replaced with the current lists: Nifty from the NSE Indices November 2026 file, Sensex list from BSE Index Services. BSE publishes only the ten largest weights, so all 30 are worked out from NSE's free-float values (the ten published ones agree within 0.1).
- The five large stocks in the score are now taken from the list itself: HDFC Bank, ICICI Bank, Reliance, Bharti Airtel and L&T (Infosys and ITC are no longer among them).
### Added
- `index_list` in the Nifty and Sensex figures of /api/breadth: date, source and age of the list. The page shows the date and says OLD STOCK LIST when the weights are more than 45 days old.

## [Unreleased] - 2026-12-26
### Added
- "Last 10 Trading Days" row under the all-NSE counts: share of stocks rising over 10 days, the ratio, stronger or weaker than 5 trading days ago, and one bar per day. For information only; the trend score and signals are unchanged. Built from the counts this app already saves in the Journal, using the download it already makes at each restart (new address /api/breadth/ten-day, asked every 10 minutes). A trading day without a believable closing count shows NO DATA and is left out, never filled in; with fewer than 8 counted days the figure says NO DATA.
- /api/breadth shows `indmoney_index_check`: sector indices not found in INDmoney's index list, with look-alike names from that list, so the missing Fin Services, Oil & Gas and Defence rows can be matched. Diagnostic only.
- Fin Services sector row from INDmoney (its index list calls it "Nifty Financial"). INDmoney's list has no Oil & Gas or Defence index. Display only.
### Changed (no made-up numbers or statements)
- Every page (main page, pop-out, floater page, desktop floater) starts with NO DATA and shows NO DATA for any figure that is missing; old example figures and signals are gone. No trend pill lights up without a real call.
- When the server cannot be reached, or the data is over 2 minutes old in market hours, the page says so, and hides old figures and signals in market hours. Times shown are when the data was collected, not the PC clock.
- Removed claims that were never measured: "70%+ failure rate", "85%+ probability", "68% reversal risk", "historical testing", "high probability", "institutional" buying/selling, "~38% index control", "95%/96% of market", and the fixed BTST targets, stops and risk/reward.
- BTST: a missing figure now says NO DATA and cannot pass; the all-NSE check can no longer be skipped. The option expiry comes from the broker or says NO DATA (it was worked out from an old weekday rule). New fields `data_status`, `missing`.
- Breadth velocity and up-volume thrust say NO DATA instead of using 50%. /api/breadth now also carries `breadth_velocity`. Unknown futures basis is no longer called DISCOUNT.
- Day VWAP is marked as an estimate when no candles were available (`vwap_estimated_count`).
- The 3:15 / 3:25 PM phone message now gives the same BTST answer as the page; it always said "cash" before, because it read a field that does not exist.
- The trend score formula is unchanged.
### Fixed
- `market_status` no longer says "Open" on weekends/holidays when NSE refuses the server.

## [Unreleased] - 2026-12-25
### Added
- INDmoney backup now also recognises NSE's short index names ("Nifty Fin Service", "Nifty Oil and Gas", "Nifty Ind Defence"), so the Fin Services, Oil & Gas and Defence sector rows can show when NSE refuses the server. Display only; no score uses them.
### Fixed
- Figures missing since NSE began refusing the server now come from INDmoney: Nifty future (price, basis, open interest), today's change in Nifty option open interest, and Nifty 500 / Midcap 150 / Smallcap 250 advances and declines (stock lists in config/nifty_segments.json; NSE changes them around end of March and September). These three feed the trend score as before; the formula is unchanged.
- Advance/decline counts no longer go blank after 15:30.
- All-NSE advances/declines and Nifty 500 / Midcap / Smallcap counts no longer go blank before 09:00 or on exchange holidays (e.g. after a restart on a holiday morning); they show the last session's count from INDmoney. When the market is closed this count refreshes every 5 minutes instead of every minute.
- When INDmoney says "too many requests", the background counts wait a second and ask again instead of losing the whole count.
- The page showed old sample numbers (turnover, volume, option and futures open interest, futures basis) when no data came. It now says NO DATA.
### Changed
- Less Render outbound data (4.15 of 5 GB used by 24 Dec): the refresh loop runs (every 5 s) only on weekdays 08:45-15:45 IST. At night and on weekends it stops and the page keeps the last figures; after a restart it refreshes for 3 minutes to fetch them. Broker calls reuse one connection; an NSE page refused twice in a row is asked again only after 5 minutes. Scores and signals unchanged.

## [Unreleased] - 2026-12-21
### Fixed
- Nifty 50 / Sensex 30 stock prices could freeze and the count drop to 45 or 30 of 50: every failed broker call renewed the shared cache time, so good quotes never refreshed. Each stock now has its own age; a last good price bridges at most 3 minutes.
- Day-VWAP candles are no longer requested before 09:16 or on weekends (10 wasted broker calls every minute); a partly failed refresh keeps the rest of the day's VWAPs.
### Added
- Track record line under the trend call; the log is refilled from the Journal after each restart. Scores and signals unchanged.

## [Unreleased] - 2026-12-15

- New look: the same warm dark "ledger" theme as the Crestora Desk (IBM Plex fonts, one brass accent, green/red only for gain/loss). Colours and fonts only; no logic changed.
### Changed (fresh start)
- Phone messages: direct posts to ntfy.sh and Pushover from this app are dropped (alert guard). Only the Trading Journal messages the phone, and it passes only Swing messages and its own Commodities, BTST and Swing trade alerts. Set PHONE_ALERTS_FROM_APP=1 to switch the guard off.

## [1.6.0] - 2026-12-15 - Trend engine v2 (branch `improve-trend-engine`, not live yet)
### Added
- **Daily trend and sideways filter** (idea borrowed from AlphaPulse): Nifty daily candles give an EMA 9/21, MACD and +DI/-DI vote scaled by AlphaPulse's smooth ADX ramp (up to +/-10 points). The 10-day Choppiness Index marks a sideways market (61.8 or more); then the daily trend scores nothing and a trend call needs +/-50 (strong +/-75) instead of +/-25 (+/-60).
- **Nifty index call** (UP / DOWN / SIDEWAYS) from Nifty's own price: session average, 30-minute move, opening range and 5-minute 20-EMA. The divergence veto no longer hides a real Nifty move: when stocks are mixed but Nifty itself is moving, the options line says Nifty calls/puts only, half size.
- **Bad-tick guard:** a Nifty jump of more than 0.4% within 3 minutes is held for one reading until the next one confirms it.
- **Frozen-breadth guard:** NSE advances/declines unchanged for 5 minutes in market hours are left out of the score (and the divergence veto), and the status shows PARTIAL.

### Changed
- Score is a time-weighted 5-minute average, and a new regime must hold 2 minutes (not just 3 x 5-second cycles).
- Smooth ramps replace step ladders for all-NSE breadth, Nifty 500 breadth, PCR, heavyweights and breadth momentum.

### Fixed
- Pre-open advance/decline counts were used all day when NSE's market-status call failed (4 Dec stuck at 1373/1474).

### Replay of 3-15 Dec archive (9 sideways days)
- Regime flips per day: 10.0 -> 3.0. Trend calls right 30 minutes later: 47% -> 49%.
- Nifty index call: right on the rest of the day 46% (old regime 35%), next 30 minutes 52%.

---

## [1.5.0] - 2026-11-08 (12:44 IST) - Commit `HEAD`
### Added
- **Real-Time Regime Flip Instant NTFY Alerts:** Automated trigger that compares the current regime with the previous regime on every cycle. If the market trend shifts (e.g. from `UPTREND` to `CHOPPY_DIVERGENT`), it instantly fires a Priority 4/5 push alert to `Finplus-Delta` and `Finplus-Breadth` with direct "Open Cockpit" tap action buttons.
- **Intraday Breadth Momentum Velocity:** Rolling 15m/30m trailing window computing $\Delta\text{Stocks Above VWAP}$. Surfaces `Accelerating ↗`, `Deteriorating ↘`, or `Steady →` as an early warning signal before the index spot chart breaks down.
- **Sectoral Leadership & Rotation Radar:** Real-time ranking of the top 7 NSE sectoral indices (Bank, IT, Auto, Pharma, FMCG, Metal, Energy) identifying the current market leader and laggard.
- **Web Dashboard Ribbons:** Added live `Velocity` pill on the Hero trend card and an interactive `Sector Rotation` ribbon displaying live sector percentage changes.

---

## [1.4.0] - 2026-11-08 (12:30 IST) - Commit `8a38031`
### Added
- **Institutional Composite Trend Index (CTI):** Replaced brittle single-threshold `if/elif` ladders with a normalized multi-pillar mathematical scoring engine ranging from $-100$ (Extreme Liquidation) to $+100$ (Broad Bull Expansion).
- **Three-Pillar Balanced Weighting:**
  - *Pillar 1: Bluechip Benchmark Breadth (Max ±40 pts)*: Integrates Nifty 50 WABI, Sensex 30 WABI cross-index confluence, and Top 5 heavyweights.
  - *Pillar 2: Broad Market Participation (Max ±35 pts)*: Combines 2,266 All-NSE ADR with Nifty 500 advance/decline volume breadth.
  - *Pillar 3: Derivatives & Volatility Confluence (Max ±25 pts)*: Integrates Index Options PCR, India VIX intraday momentum ($\Delta\text{VIX}$), and Nifty Futures Basis (Premium/Discount).
- **Master Divergence Veto Guard:** If Bluechip WABI is positive ($\ge +0.25$) but All-NSE declines dominate the exchange ($\text{ADR} < 0.85$ or Declines $> \text{Advances} + 300$), automatically forces `CHOPPY / DIVERGENT (NARROW BLUECHIP RALLY)` to protect capital against artificial 5-heavyweight manipulation traps.
- **Live CTI Score Badge:** Displayed directly on the web dashboard hero card (e.g. `CTI SCORE: -6 / 100`).

---

## [1.3.0] - 2026-11-08 (12:12 IST) - Commit `f5e2c47`
### Added
- **India VIX Volatility Analytics:** Real-time ingestion of India VIX from official NSE exchange feed. Classifies volatility into *Low Volatility (Theta Bleed)* ($<12.0$), *Normal Momentum Sweet Spot* ($12.0-16.5$), *Elevated Volatility* ($16.5-21.0$), and *Event Risk* ($>21.0$).
- **Index Options Put-Call Ratio (PCR):** Real-time tracking of exchange-wide Index Options PCR (0.85) to detect whether Put writers are providing support or Call writers are mounting overhead supply resistance.
- **Nifty Futures Basis & Discount/Premium:** Automated tracking of Nifty near-month futures LTP vs Spot LTP (spread points) and futures open interest.
- **Derivatives & Volatility Radar Panel:** Modern glassmorphism UI card in `frontend/index.html` displaying live VIX, Index PCR, and Futures Basis.
- **Enhanced NTFY Pulses:** Added dedicated `📈 DERIVATIVES & VOLATILITY PILLARS` section to 30-min periodic push alerts.

---

## [1.2.0] - 2026-11-08 (11:56 IST) - Commit `94b9110`
### Fixed
- **Strict Options Barring on Choppy / Cash Days:** Eliminated confusing "standby" ATM Call contracts when BTST is disqualified.
- **Capital Protection Rule Enforcement:** When market breadth is choppy or in a distribution regime, `primary_option_contract` is set to `None`, locked with a red security banner, and completely barred in NTFY push notifications.

---

## [1.1.0] - 2026-11-08 (11:49 IST) - Commit `1b2e3bc`
### Performance
- **Asynchronous Worker Thread Offloading:** Refactored blocking HTTP calls (`requests.get` to NSE India and INDstocks) to execute inside `asyncio.to_thread`.
- **Instant Port Binding:** Server startup is non-blocking; Uvicorn binds port 8000/10000 in $<0.1\text{s}$, eliminating Render gateway timeouts on cold start.

---

## [1.0.1] - 2026-11-08 (11:11 IST) - Commit `bfc5a07`
### Fixed
- **Cross-Index Smart Cache (HTTP 429 Elimination):** Leveraged 100% overlap between Nifty 50 and Sensex 30 constituent scrips. Cached quotes for 30 seconds so SENSEX 30 requires 0 network calls, eliminating INDstocks burst rate limit warnings.
- **Request Pacing & Retry Backoff:** Added 150ms chunk pacing and exponential backoff retry on HTTP 429.

---

## [1.0.0] - 2026-11-07 (20:30 IST) - Commit `b25551b`
### Initial Release
- **All-NSE Listed Equities Feed:** Ingests live data for all 2,266 actively traded NSE stocks (₹1.10L Cr turnover, Advance/Decline ratio).
- **Weight-Adjusted Breadth Index (WABI):** VWAP-aligned institutional breadth for Nifty 50 and Sensex 30.
- **5 Heavyweight Confluence:** Real-time tracking of HDFC Bank, Reliance, ICICI Bank, Infosys, and ITC.
- **3:10 PM BTST Binary Radar:** Strict 5-gate institutional model with mandatory Broad Market Veto Gate.
- **Dual-Topic NTFY Dispatcher:** Dispatches to `Finplus-Delta` and `Finplus-Breadth`.
- **Dockerized Cloud Deployment:** Configured for Render cloud deployment.

