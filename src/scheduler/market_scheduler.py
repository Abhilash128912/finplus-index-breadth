"""
FinPlus+ Market Background Scheduler & Broadcaster
=================================================
Module: finplus_index_breadth.scheduler.market_scheduler
Author: FinPlus+ Enterprise Infrastructure
Standard: ISO-8601, Asynchronous, Zero Fabricated Data

Integrates All NSE Stocks Broad Market Feed, Nifty 50, Sensex 30, and Exact ATM BTST Options.
"""

from __future__ import annotations

import asyncio
import datetime
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from finplus_core.utils.logger import get_finplus_logger
from finplus_index_breadth.analytics.index_btst_engine import IndexBTSTEngine
from finplus_index_breadth.analytics.market_regime_engine import MarketRegimeEngine
from finplus_index_breadth.analytics import trend_extras
from finplus_index_breadth.analytics.breadth_history import BreadthHistory
from finplus_index_breadth.analytics.daily_trend import DailyTrend
from finplus_index_breadth.analytics.regime_log import RegimeLog
from finplus_index_breadth.analytics.vwap_breadth_engine import VWAPBreadthEngine
from finplus_index_breadth.feeds.indmoney_market_feed import INDMoneyMarketFeed
from finplus_index_breadth.feeds.nse_broad_market_feed import NSEBroadMarketFeed
from finplus_index_breadth.notifications.ntfy_dispatcher import NTFYDispatcher

# Data older than this is "stale". A 5-second poll can take 15-20 s when NSE or the broker is slow,
# so 15 s made the screen flip to UNKNOWN on every slow cycle.
STALE_AFTER_SECONDS = 45.0

logger = get_finplus_logger("MarketScheduler")

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


# The app refreshes only on weekdays 08:45-15:45 IST. At night and on weekends nothing moves and no other app needs
# a fresh reading, so it makes no calls at all and keeps showing the last figures (saves Render's 5 GB/month).
ACTIVE_FROM, ACTIVE_TO = datetime.time(8, 45), datetime.time(15, 45)
WARM_UP_SECONDS = 180.0  # refresh right after a start at any hour, so the page has the last figures to show
IDLE_CHECK_SECONDS = 60.0


def refresh_due(now: datetime.datetime, uptime: float) -> bool:
    return uptime < WARM_UP_SECONDS or (now.weekday() < 5 and ACTIVE_FROM <= now.time() <= ACTIVE_TO)


def idle_seconds(now: datetime.datetime) -> float:
    """Wait before looking at the clock again; ends exactly at 08:45 when that is less than a minute away."""
    start = datetime.datetime.combine(now.date(), ACTIVE_FROM, tzinfo=now.tzinfo)
    left = (start - now).total_seconds()
    return min(IDLE_CHECK_SECONDS, left) if left > 0 else IDLE_CHECK_SECONDS


class MarketScheduler:
    """Orchestrates periodic market polling, breadth computation, and NTFY alerting."""

    def __init__(
        self,
        feed: Optional[INDMoneyMarketFeed] = None,
        broad_feed: Optional[NSEBroadMarketFeed] = None,
        dispatcher: Optional[NTFYDispatcher] = None,
        poll_interval_seconds: int = 5,
    ) -> None:
        self.feed = feed or INDMoneyMarketFeed()
        self.broad_feed = broad_feed or NSEBroadMarketFeed()
        self.dispatcher = dispatcher or NTFYDispatcher()
        self.poll_interval = poll_interval_seconds

        self.latest_broad_market: Dict[str, Any] = {}
        self.latest_nifty_breadth: Dict[str, Any] = {}
        self.latest_sensex_breadth: Dict[str, Any] = {}
        self.latest_regime_result: Dict[str, Any] = {}
        self.latest_btst_result: Dict[str, Any] = {}

        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._refresh_lock = threading.Lock()
        self._last_pulse_slot: Optional[str] = None
        self._started_at = time.time()
        self._last_flip_sent = 0.0
        self._last_btst_slot: Optional[str] = None
        self._last_regime_label: Optional[str] = None
        self._history_snapshots: List[Dict[str, Any]] = []
        self.latest_velocity: Dict[str, Any] = {}
        self._listeners: List[Callable[[Dict[str, Any]], None]] = []
        self.nifty_structure = trend_extras.NiftyStructure(self.feed.auth_client)
        self.breadth_momentum = trend_extras.BreadthMomentum()
        self.daily_trend = DailyTrend(self.feed.auth_client)
        self.regime_log = RegimeLog()
        self.breadth_history = BreadthHistory()   # display-only 10-day row, never part of the score
        self.regime_log.breadth_history = self.breadth_history

    def register_listener(self, callback: Callable[[Dict[str, Any]], None]) -> None:
        """Registers a callback for WebSocket streaming."""
        self._listeners.append(callback)

    def refresh_breadth(self) -> Dict[str, Any]:
        """Performs a synchronous breadth refresh cycle across ALL NSE stocks and constituents."""
        with self._refresh_lock:
            return self._refresh_breadth_locked()

    def _refresh_breadth_locked(self) -> Dict[str, Any]:
        try:
            # 1. Fetch exchange-wide broad market breadth (ALL NSE Stocks)
            self.latest_broad_market = self.broad_feed.fetch_broad_market_breadth()

            # 2. Fetch all 50 Nifty constituents & 30 Sensex constituents
            nifty_quotes = self.feed.fetch_index_quotes("NIFTY")
            sensex_quotes = self.feed.fetch_index_quotes("SENSEX")

            self.latest_nifty_breadth = VWAPBreadthEngine.analyze_index_breadth(
                nifty_quotes, "NIFTY 50"
            )
            self.latest_sensex_breadth = VWAPBreadthEngine.analyze_index_breadth(
                sensex_quotes, "SENSEX 30"
            )

            # No made-up constituent breadth: if broker quotes fail, the index breadth stays NO_DATA and the
            # regime engine reports UNKNOWN instead of trading on numbers scaled from other data.
            for attr, spot_key, chg_key, name in (("latest_nifty_breadth", "nifty_spot", "nifty_change_pct", "NIFTY 50"),
                                                  ("latest_sensex_breadth", "sensex_spot", "sensex_change_pct", "SENSEX 30")):
                b = getattr(self, attr) or {}
                if b.get("status") == "NO_DATA" or (b.get("advances", 0) == 0 and b.get("declines", 0) == 0):
                    bm = self.latest_broad_market or {}
                    setattr(self, attr, {"index": name, "status": "NO_DATA", "spot_price": bm.get(spot_key),
                                         "change_pct": bm.get(chg_key),
                                         "timestamp": datetime.datetime.now(tz=IST).isoformat()})

            # 2b. Extra trend pillars: Nifty price structure, breadth momentum, sectors, option-chain OI change
            try:
                bm = self.latest_broad_market or {}
                broad = bm.get("broad_market") or {}
                self.breadth_momentum.add(broad.get("advances"), broad.get("declines"), broad.get("total_stocks_evaluated"))
                extras = {
                    "price": self.nifty_structure.evaluate(bm.get("nifty_spot")),
                    "breadth_momentum": self.breadth_momentum.evaluate(),
                    "sectors": trend_extras.sector_points((bm.get("sector_rotation") or {}).get("sectors") or []),
                    "oi_change": trend_extras.oi_change_points(bm.get("derivatives") or {}),
                    # Daily trend + sideways filter (AlphaPulse idea); 0 points when Nifty is in a range
                    "daily": self.daily_trend.evaluate(),
                }
                extras["total_points"] = sum(int(v.get("points") or 0) for v in extras.values() if isinstance(v, dict))
                if self.latest_broad_market is not None:
                    self.latest_broad_market["trend_extras"] = extras
            except Exception as ex_err:  # an extra pillar must never stop the core breadth/regime cycle
                logger.warning("Trend extras skipped this cycle: %s", ex_err, exc_info=True)
                if self.latest_broad_market is not None:
                    self.latest_broad_market["trend_extras"] = {"total_points": 0, "error": f"{type(ex_err).__name__}: {ex_err}"}

            # 3. Evaluate Market Trend Regime & Intraday Trading Directives (Core Engine)
            self.latest_regime_result = MarketRegimeEngine.evaluate_regime(
                self.latest_nifty_breadth,
                self.latest_sensex_breadth,
                broad_market=self.latest_broad_market,
            )

            # 3b. Log the score every 5 minutes to measure it against Nifty's next 30-minute move
            try:
                self.regime_log.record(self.latest_regime_result)
            except Exception as log_err:
                logger.debug("Regime log skipped: %s", log_err)

            # 4. Evaluate End-of-Day BTST state (Evaluates for 3:10 - 3:30 PM)
            self.latest_btst_result = IndexBTSTEngine.evaluate_btst(
                self.latest_nifty_breadth,
                self.latest_sensex_breadth,
                broad_market=self.latest_broad_market,
            )

            # 5. Compute Intraday Breadth Momentum Velocity (15m/30m delta)
            now_ts = datetime.datetime.now(tz=IST).timestamp()
            raw_above = self.latest_nifty_breadth.get("stocks_above_vwap_pct") if self.latest_nifty_breadth else None
            current_above = float(raw_above) if raw_above is not None else None  # missing stays missing, never 50%
            if current_above is not None:
                self._history_snapshots.append({"time": now_ts, "above_pct": current_above})
            # Keep history within last 45 minutes
            self._history_snapshots = [s for s in self._history_snapshots if now_ts - s["time"] <= 2700]

            past_samples = [s for s in self._history_snapshots if 600 <= (now_ts - s["time"]) <= 1800]
            if past_samples and current_above is not None:
                ref_sample = past_samples[0]
                delta_pct = round(current_above - ref_sample["above_pct"], 1)
                mins_ago = max(1, int((now_ts - ref_sample["time"]) / 60))
            else:
                delta_pct = None
                mins_ago = 0

            if delta_pct is None:
                vel_status = "NO_DATA"
                vel_label = "NO DATA" if current_above is None else "NO DATA (needs 10 min of readings)"
                vel_color = "slate"
            elif delta_pct >= 8.0:
                vel_status = "ACCELERATING"
                vel_label = f"Accelerating ↗ (+{delta_pct}% in {mins_ago}m)"
                vel_color = "emerald"
            elif delta_pct <= -8.0:
                vel_status = "DETERIORATING"
                vel_label = f"Deteriorating ↘ ({delta_pct}% in {mins_ago}m)"
                vel_color = "rose"
            else:
                vel_status = "STEADY"
                vel_label = f"Steady → ({delta_pct:+}% in {mins_ago}m)"
                vel_color = "slate"

            breadth_velocity = {
                "status": vel_status,
                "label": vel_label,
                "color": vel_color,
                "delta_pct": delta_pct,
                "window_minutes": mins_ago,
            }

            self.latest_velocity = breadth_velocity

            snapshot = {
                "timestamp": datetime.datetime.now(tz=IST).isoformat(),
                "broad_market": self.latest_broad_market,
                "nifty": self.latest_nifty_breadth,
                "sensex": self.latest_sensex_breadth,
                "market_regime": self.latest_regime_result,
                "btst": self.latest_btst_result,
                "breadth_velocity": breadth_velocity,
            }

            # Broadcast to listeners (WebSocket)
            for cb in self._listeners:
                try:
                    cb(snapshot)
                except Exception:
                    pass

            return snapshot

        except Exception as exc:
            logger.error("Error during breadth refresh cycle: %s", exc, exc_info=True)
            self.last_refresh_error = f"{type(exc).__name__}: {exc}"
            return {"status": "ERROR", "message": str(exc)}

    async def run_loop(self) -> None:
        """Main asynchronous polling and dispatching loop."""
        self._running = True
        logger.info("MarketScheduler background loop started.")

        while self._running:
            try:
                # Offload blocking HTTP requests (NSE scrape + INDstocks batch quotes) to worker thread
                snapshot = await asyncio.to_thread(self.refresh_breadth)

                now = datetime.datetime.now(tz=IST)
                hour = now.hour
                minute = now.minute
                is_weekday = (now.weekday() < 5)
                # Official NSE Equity Trading Hours: Mon-Fri 09:15 to 15:30 IST
                is_nse_market_open = is_weekday and (
                    (hour == 9 and minute >= 15) or
                    (10 <= hour < 15) or
                    (hour == 15 and minute <= 30)
                )

                # 0. Check for Real-time Market Regime Transition Alert (Governed by MarketRegimeEngine & Live Market Hours)
                # Phone gets trade calls, not market chatter: regime flips and 30-min pulses go to the phone
                # only when PHONE_MARKET_UPDATES=1, never in the first 3 min after a restart, never from the
                # 500-stock fallback data, and at most one flip per 30 min.
                _universe = str((snapshot or {}).get("universe_name") or self.latest_broad_market.get("universe_name") or "")
                _flip_ok = (
                    os.getenv("PHONE_MARKET_UPDATES", "0") == "1"
                    and time.time() - self._started_at >= 180
                    and "NIFTY 500 only" not in _universe
                    and time.time() - self._last_flip_sent >= 1800
                )
                if is_nse_market_open and self.latest_regime_result.get("should_alert") and not _flip_ok:
                    logger.info("Regime change %s -> %s shown on screen only (not sent to phone).",
                                self._last_regime_label, self.latest_regime_result.get("trend", {}).get("label"))
                    self._last_regime_label = self.latest_regime_result.get("trend", {}).get("label")
                elif is_nse_market_open and self.latest_regime_result.get("should_alert"):
                    trans = self.latest_regime_result.get("transition", {})
                    prev_label = trans.get("from_label", self._last_regime_label or "CHOPPY / SIDEWAYS")
                    new_label = self.latest_regime_result.get("trend", {}).get("label")
                    reason = self.latest_regime_result.get("alert_reason", "REGIME_TRANSITION")
                    logger.info(
                        "Confirmed Regime Transition Alert (%s): %s -> %s. Firing NTFY alert!",
                        reason,
                        prev_label,
                        new_label,
                    )
                    self.dispatcher.send_regime_flip_alert(
                        prev_label,
                        self.latest_regime_result,
                        snapshot,
                    )
                    self._last_regime_label = new_label
                    self._last_flip_sent = time.time()
                else:
                    supp = self.latest_regime_result.get("suppression_reason")
                    if supp:
                        logger.debug("Regime alert suppressed: %s", supp)

                # Format current 30-min slot (e.g., '09:30', '10:00')
                slot_key = f"{hour:02d}:{(minute // 30) * 30:02d}"

                # 1. Check for 30-minute Periodic Pulse (09:30 to 15:00 IST on trading days)
                if is_weekday and (9 <= hour < 15 or (hour == 15 and minute == 0)) and (minute in (0, 30)):
                    if self._last_pulse_slot != slot_key and os.getenv("PHONE_MARKET_UPDATES", "0") == "1":
                        logger.info("Triggering 30-min Market Breadth Pulse for slot %s", slot_key)
                        self.dispatcher.send_periodic_breadth_pulse(snapshot)
                        self._last_pulse_slot = slot_key

                # 2. Check for BTST Recommendation Alert (3:15 PM and 3:25 PM IST on trading days)
                if is_weekday and hour == 15 and minute in (15, 25):
                    btst_slot = f"15:{minute}"
                    if self._last_btst_slot != btst_slot:
                        logger.info("Triggering 3:10-3:30 BTST Alert for slot %s", btst_slot)
                        self.dispatcher.send_btst_recommendation(self.latest_btst_result)
                        self._last_btst_slot = btst_slot

            except Exception as exc:
                logger.error("Error in scheduler loop: %s", exc)

            await asyncio.sleep(self.poll_interval)
            while self._running and not refresh_due(datetime.datetime.now(tz=IST), time.time() - self._started_at):
                await asyncio.sleep(idle_seconds(datetime.datetime.now(tz=IST)))

    def ensure_scheduler_running(self) -> None:
        """Restarts background scheduler loop if dead, unstarted, or completed."""
        if self._task is None or self._task.done():
            logger.info("Restarting MarketScheduler background loop after sleep/wake...")
            self._running = True
            try:
                loop = asyncio.get_running_loop()
                self._task = loop.create_task(self.run_loop())
            except RuntimeError:
                pass

    def get_regime_debug_info(self) -> Dict[str, Any]:
        """Returns per-field debugging telemetry, tick ages, data status, and last source error messages (zero secrets)."""
        bm = self.latest_broad_market or {}
        now_dt = datetime.datetime.now(tz=IST)
        now_ts = now_dt.timestamp()
        fetch_time = float(bm.get("fetch_time") or now_ts)
        breadth_age = round(now_ts - fetch_time, 1) if fetch_time else 0.0

        nifty_spot = bm.get("nifty_spot")
        sensex_spot = bm.get("sensex_spot")
        tick_age = bm.get("tick_age", breadth_age)
        data_status = bm.get("data_status", "PARTIAL")

        broad_data = bm.get("broad_market") or {}
        vix_info = bm.get("vix") or {}
        vix_val = vix_info.get("value")

        last_errors = getattr(self.broad_feed, "last_errors", {
            "nse_breadth": None,
            "indstocks_quotes": None,
            "vix": None,
        })
        last_success_ts = getattr(self.broad_feed, "last_success_ts", {})
        consecutive_failures = getattr(self.broad_feed, "consecutive_failures", {})
        exchange_ts = getattr(self.broad_feed, "exchange_ts", {})
        fetched_at = getattr(self.broad_feed, "fetched_at", {})

        last_n_t = getattr(self.broad_feed, "_last_nifty_time", 0.0)
        last_s_t = getattr(self.broad_feed, "_last_sensex_time", 0.0)
        nifty_age = round(now_ts - last_n_t, 1) if last_n_t > 0 else tick_age
        sensex_age = round(now_ts - last_s_t, 1) if last_s_t > 0 else tick_age
        last_change_at = getattr(self.broad_feed, "last_change_at", {})

        ac = getattr(self.broad_feed, "auth_client", None)
        token_gen_ts = getattr(ac, "token_generated_at", None) if ac else None
        token_age_s = round(now_ts - token_gen_ts, 1) if token_gen_ts else None

        bg_alive = bool(self._running and self._task is not None and not self._task.done())

        from src.feeds.nse_broad_market_feed import is_regular_nse_market_open
        is_market_open = is_regular_nse_market_open(now_dt)

        sx_last_chg = last_change_at.get("indstocks_sensex") or fetched_at.get("indstocks_sensex") or now_ts
        nf_last_chg = last_change_at.get("indstocks_nifty") or fetched_at.get("indstocks_nifty") or now_ts

        if not is_market_open:
            sx_status = "MARKET_CLOSED"
            nf_status = "MARKET_CLOSED"
        else:
            if sensex_spot is None:
                sx_status = "UNAVAILABLE"
            elif (now_ts - sx_last_chg) > 30.0:
                sx_status = "SUSPECT_FROZEN"
            else:
                sx_status = "LIVE"

            if nifty_spot is None:
                nf_status = "UNAVAILABLE"
            elif (now_ts - nf_last_chg) > 30.0:
                nf_status = "SUSPECT_FROZEN"
            else:
                nf_status = "LIVE"

        sources = {
            "indstocks_sensex": {
                "value": sensex_spot,
                "live_price": sensex_spot,
                "source": "INDSTOCKS",
                "tick_age": sensex_age if sensex_spot else None,
                "data_status": sx_status,
                "last_success_ts": last_success_ts.get("indstocks_sensex"),
                "last_error": last_errors.get("indstocks_sensex"),
                "consecutive_failures": consecutive_failures.get("indstocks_sensex", 0),
                "token_age_seconds": token_age_s,
                "exchange_ts": exchange_ts.get("indstocks_sensex"),
                "fetched_at": fetched_at.get("indstocks_sensex"),
                "last_change_at": sx_last_chg,
            },
            "indstocks_nifty": {
                "value": nifty_spot,
                "live_price": nifty_spot,
                "source": "INDSTOCKS/NSE",
                "tick_age": nifty_age if nifty_spot else None,
                "data_status": nf_status,
                "last_success_ts": last_success_ts.get("indstocks_nifty"),
                "last_error": last_errors.get("indstocks_nifty"),
                "consecutive_failures": consecutive_failures.get("indstocks_nifty", 0),
                "token_age_seconds": token_age_s,
                "exchange_ts": exchange_ts.get("indstocks_nifty"),
                "fetched_at": fetched_at.get("indstocks_nifty"),
                "last_change_at": nf_last_chg,
            },
            "nse_breadth": {
                "value": broad_data if broad_data else None,
                "source": "NSE",
                "tick_age": breadth_age,
                "data_status": "MARKET_CLOSED" if not is_market_open else ("OK" if (broad_data.get("advances") is not None and breadth_age <= STALE_AFTER_SECONDS) else "STALE"),
                "last_success_ts": last_success_ts.get("nse_breadth"),
                "last_error": last_errors.get("nse_breadth"),
                "consecutive_failures": consecutive_failures.get("nse_breadth", 0),
                "token_age_seconds": None,
                "exchange_ts": exchange_ts.get("nse_breadth"),
                "fetched_at": fetched_at.get("nse_breadth"),
            },
            "vix": {
                "value": vix_val,
                "source": "NSE",
                "tick_age": vix_info.get("tick_age"),
                "data_status": "MARKET_CLOSED" if not is_market_open else ("OK" if vix_val is not None else "PARTIAL"),
                "last_success_ts": last_success_ts.get("vix"),
                "last_error": last_errors.get("vix"),
                "consecutive_failures": consecutive_failures.get("vix", 0),
                "token_age_seconds": token_age_s,
                "exchange_ts": exchange_ts.get("vix"),
                "fetched_at": fetched_at.get("vix"),
            },
        }

        return {
            "timestamp": now_dt.isoformat(),
            "data_status": data_status,
            "regime": self.latest_regime_result.get("regime", "UNKNOWN"),
            "background_thread_alive": bg_alive,
            "token_age_seconds": token_age_s,
            "sources": sources,
            "fields": {
                "nifty_spot": sources["indstocks_nifty"],
                "sensex_spot": sources["indstocks_sensex"],
                "breadth": sources["nse_breadth"],
                "india_vix": sources["vix"],
            },
            "last_errors": {
                "nse_breadth": last_errors.get("nse_breadth"),
                "indstocks_quotes": last_errors.get("indstocks_quotes") or last_errors.get("indstocks_sensex"),
                "vix": last_errors.get("vix"),
            },
        }

    def stop(self) -> None:
        """Stops the scheduler loop."""
        self._running = False
        logger.info("MarketScheduler loop stopped.")
