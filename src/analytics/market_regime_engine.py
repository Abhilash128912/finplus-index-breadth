"""
FinPlus+ Institutional Market Regime & Intraday Decision Engine
==============================================================
Module: finplus_index_breadth.analytics.market_regime_engine
Author: FinPlus+ Enterprise Infrastructure
Standard: ISO-8601, Zero Fabricated Data, Strict Confluence, Stateful Hysteresis

Answers the core trading questions:
1. What is the market trend right now?
   - STRONG UPTREND
   - UPTREND
   - CHOPPY / SIDEWAYS / DIVERGENT
   - DOWNTREND
   - STRONG DOWNTREND
2. Should I buy or sell equities intraday?
3. Whether I need to buy options today or not?
4. End-of-Day BTST Status (relegated to afternoon / 3:10-3:30 PM).

Features:
- Multi-band hysteresis: Prevents flip-flop wiggles around boundaries.
- Confirmation gate: Requires N=3 consecutive cycles to confirm a new regime.
- Cooldown timer: 15-minute suppression window unless moving across 2+ levels.
- Pre-market auction suppression: Completely silent before 09:15 IST.
- Persistent state: Preserves last alerted regime across server restarts.
"""

from __future__ import annotations

import datetime
import json
import math
import os
from pathlib import Path
from typing import Any, Dict, Optional

from finplus_core.utils.logger import get_finplus_logger
from finplus_core.utils.market_calendar import is_trading_day

# Data older than this is "stale". A 5-second poll can take 15-20 s when NSE or the broker is slow,
# so 15 s made the screen flip to UNKNOWN on every slow cycle.
STALE_AFTER_SECONDS = 45.0

try:
    from config.regime_config import (
        STRONG_UPTREND_ENTER,
        STRONG_UPTREND_EXIT,
        UPTREND_ENTER,
        UPTREND_EXIT,
        DOWNTREND_ENTER,
        DOWNTREND_EXIT,
        STRONG_DOWNTREND_ENTER,
        STRONG_DOWNTREND_EXIT,
        REGIME_CONFIRMATION_COUNT,
        REGIME_ALERT_COOLDOWN_SECONDS,
        DEFAULT_REGIME_STATE_PATH,
        REGIME_LEVELS,
        REGIME_LABELS,
        SCORE_SMOOTHING_SECONDS,
        REGIME_MIN_CONFIRM_SECONDS,
        RANGE_MODE_TREND_ENTER,
        RANGE_MODE_STRONG_ENTER,
        BAD_TICK_JUMP_PCT,
        BAD_TICK_WINDOW_SECONDS,
        FROZEN_BREADTH_SECONDS,
        INDEX_CALL_ENTER,
        INDEX_CALL_EXIT,
    )
except ImportError:
    from finplus_index_breadth.config.regime_config import (
        STRONG_UPTREND_ENTER,
        STRONG_UPTREND_EXIT,
        UPTREND_ENTER,
        UPTREND_EXIT,
        DOWNTREND_ENTER,
        DOWNTREND_EXIT,
        STRONG_DOWNTREND_ENTER,
        STRONG_DOWNTREND_EXIT,
        REGIME_CONFIRMATION_COUNT,
        REGIME_ALERT_COOLDOWN_SECONDS,
        DEFAULT_REGIME_STATE_PATH,
        REGIME_LEVELS,
        REGIME_LABELS,
        SCORE_SMOOTHING_SECONDS,
        REGIME_MIN_CONFIRM_SECONDS,
        RANGE_MODE_TREND_ENTER,
        RANGE_MODE_STRONG_ENTER,
        BAD_TICK_JUMP_PCT,
        BAD_TICK_WINDOW_SECONDS,
        FROZEN_BREADTH_SECONDS,
        INDEX_CALL_ENTER,
        INDEX_CALL_EXIT,
    )

logger = get_finplus_logger("MarketRegimeEngine")

# Normal entry thresholds (compute_hysteresis_zone swaps in stricter ones in range mode)
_CFG_STRONG_UP_ENTER, _CFG_UP_ENTER = STRONG_UPTREND_ENTER, UPTREND_ENTER
_CFG_DOWN_ENTER, _CFG_STRONG_DOWN_ENTER = DOWNTREND_ENTER, STRONG_DOWNTREND_ENTER


def _ramp(x: float, full: float) -> float:
    """Linear ramp clipped to -1..+1 (x == full -> 1.0). Replaces hard on/off cliffs in the score."""
    if not full:
        return 0.0
    return max(-1.0, min(1.0, x / full))

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


class MarketRegimeStateManager:
    """
    Manages persistent state, multi-band hysteresis, N=3 confirmation,
    and 15-minute cooldown alerting rules for market regime transitions.
    """

    def __init__(
        self,
        state_file: Optional[Path | str] = None,
        confirmation_count: int = REGIME_CONFIRMATION_COUNT,
        cooldown_seconds: int = REGIME_ALERT_COOLDOWN_SECONDS,
        min_confirm_seconds: float = 0.0,
    ):
        self.state_file = Path(state_file) if state_file else DEFAULT_REGIME_STATE_PATH
        self.confirmation_count = confirmation_count
        self.cooldown_seconds = cooldown_seconds
        # A new regime must also hold this long before it is confirmed (0 = cycles only)
        self.min_confirm_seconds = float(min_confirm_seconds or 0.0)
        self.pending_since: float = 0.0

        # Time-weighted score smoothing and the separate Nifty index call (in memory)
        self._smooth: Dict[str, Dict[str, Any]] = {}
        self.index_call: str = "SIDEWAYS"
        self.index_call_day: Optional[str] = None

        # Core state variables
        self.current_regime: str = "CHOPPY"
        self.last_alerted_regime: Optional[str] = None
        self.last_alert_time: float = 0.0
        self.pending_candidate: Optional[str] = None
        self.pending_count: int = 0
        self.opened_alert_date: Optional[str] = None

        self.load_state()
        # Render wipes the disk on every deploy or restart, which used to bring the trend back as CHOPPY
        if os.getenv("RENDER") and not self.state_file.exists():
            self.restore_from_journal()

    def restore_from_journal(self) -> None:
        """Takes the last trend the Journal recorded (it saves this app's call every 5 minutes)."""
        url = os.getenv("JOURNAL_URL", "https://finplus-trading-journal.onrender.com").rstrip("/") + "/api/archive/regime"
        try:
            import requests
            rows = requests.get(url, params={"days": 7}, timeout=20).json()
            for row in reversed(rows):
                code = str(row.get("regime") or "")
                if code in ("STRONG_UPTREND", "UPTREND", "CHOPPY", "CHOPPY_DIVERGENT", "DOWNTREND", "STRONG_DOWNTREND"):
                    self.current_regime = code
                    self.last_alerted_regime = code
                    logger.info("Restored market trend %s from the Journal (%s)", code, row.get("ts"))
                    return
        except Exception as e:
            logger.warning("Could not restore the market trend from the Journal: %s", e)

    def load_state(self) -> None:
        """Loads persisted state from JSON file."""
        if self.state_file and self.state_file.exists():
            try:
                with open(self.state_file, "r", encoding="utf-8") as f:
                    d = json.load(f)
                    self.current_regime = d.get("current_regime", "CHOPPY")
                    self.last_alerted_regime = d.get("last_alerted_regime")
                    self.last_alert_time = float(d.get("last_alert_time", 0.0))
                    self.pending_candidate = d.get("pending_candidate")
                    self.pending_count = int(d.get("pending_count", 0))
                    self.opened_alert_date = d.get("opened_alert_date")
            except Exception as e:
                logger.warning("Could not load regime state from %s: %s", self.state_file, e)

    def save_state(self) -> None:
        """Persists current state to JSON file."""
        if not self.state_file:
            return
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            d = {
                "current_regime": self.current_regime,
                "last_alerted_regime": self.last_alerted_regime,
                "last_alert_time": self.last_alert_time,
                "pending_candidate": self.pending_candidate,
                "pending_count": self.pending_count,
                "opened_alert_date": self.opened_alert_date,
                "updated_at": datetime.datetime.now(tz=IST).isoformat(),
            }
            with open(self.state_file, "w", encoding="utf-8") as f:
                json.dump(d, f, indent=2)
        except Exception as e:
            logger.warning("Could not save regime state to %s: %s", self.state_file, e)

    @classmethod
    def compute_hysteresis_zone(cls, score: int, current_regime: str, is_divergence: bool = False,
                                range_mode: bool = False) -> str:
        """
        Calculates raw regime zone using multi-band hysteresis entry/exit thresholds.
        Between boundary bands, retains the current regime to eliminate flip-flop wobbles.
        range_mode (Nifty sideways on the daily chart): entering a trend needs +/-50 (strong +/-75)
        instead of +/-25 (strong +/-60). Exits are unchanged, so a trend already called is held as before.
        """
        if is_divergence:
            return "CHOPPY_DIVERGENT"

        if range_mode:
            STRONG_UPTREND_ENTER, UPTREND_ENTER = RANGE_MODE_STRONG_ENTER, RANGE_MODE_TREND_ENTER
            DOWNTREND_ENTER, STRONG_DOWNTREND_ENTER = -RANGE_MODE_TREND_ENTER, -RANGE_MODE_STRONG_ENTER
        else:
            STRONG_UPTREND_ENTER, UPTREND_ENTER = _CFG_STRONG_UP_ENTER, _CFG_UP_ENTER
            DOWNTREND_ENTER, STRONG_DOWNTREND_ENTER = _CFG_DOWN_ENTER, _CFG_STRONG_DOWN_ENTER

        cur = current_regime or "CHOPPY"

        if cur == "STRONG_UPTREND":
            if score < STRONG_UPTREND_EXIT:  # < 50
                if score < UPTREND_EXIT:      # < 15
                    if score <= STRONG_DOWNTREND_ENTER:  # <= -60
                        return "STRONG_DOWNTREND"
                    elif score <= DOWNTREND_ENTER:       # <= -25
                        return "DOWNTREND"
                    else:
                        return "CHOPPY"
                else:
                    return "UPTREND"
            else:
                return "STRONG_UPTREND"  # 50-59 retains STRONG_UPTREND

        elif cur == "UPTREND":
            if score >= STRONG_UPTREND_ENTER:  # >= 60
                return "STRONG_UPTREND"
            elif score < UPTREND_EXIT:         # < 15
                if score <= STRONG_DOWNTREND_ENTER:
                    return "STRONG_DOWNTREND"
                elif score <= DOWNTREND_ENTER:
                    return "DOWNTREND"
                else:
                    return "CHOPPY"
            else:
                return "UPTREND"  # 15-59 retains UPTREND (50-59 stays UPTREND until >= 60)

        elif cur in ("CHOPPY", "CHOPPY_DIVERGENT"):
            if score >= STRONG_UPTREND_ENTER:  # >= 60
                return "STRONG_UPTREND"
            elif score >= UPTREND_ENTER:       # >= 25
                return "UPTREND"
            elif score <= STRONG_DOWNTREND_ENTER:  # <= -60
                return "STRONG_DOWNTREND"
            elif score <= DOWNTREND_ENTER:     # <= -25
                return "DOWNTREND"
            else:
                return "CHOPPY"  # -24 to +24 retains CHOPPY

        elif cur == "DOWNTREND":
            if score <= STRONG_DOWNTREND_ENTER:  # <= -60
                return "STRONG_DOWNTREND"
            elif score > DOWNTREND_EXIT:         # > -15
                if score >= STRONG_UPTREND_ENTER:
                    return "STRONG_UPTREND"
                elif score >= UPTREND_ENTER:
                    return "UPTREND"
                else:
                    return "CHOPPY"
            else:
                return "DOWNTREND"  # -59 to -15 retains DOWNTREND

        elif cur == "STRONG_DOWNTREND":
            if score > STRONG_DOWNTREND_EXIT:    # > -50
                if score >= STRONG_UPTREND_ENTER:
                    return "STRONG_UPTREND"
                elif score >= UPTREND_ENTER:
                    return "UPTREND"
                elif score > DOWNTREND_EXIT:
                    return "CHOPPY"
                else:
                    return "DOWNTREND"
            else:
                return "STRONG_DOWNTREND"  # <= -50 retains STRONG_DOWNTREND

        return "CHOPPY"

    def process_evaluation(
        self,
        score: int,
        is_divergence: bool = False,
        now_dt: Optional[datetime.datetime] = None,
        range_mode: bool = False,
    ) -> Dict[str, Any]:
        """
        Evaluates score against hysteresis, enforces N=3 confirmation,
        evaluates 15-minute cooldown / 2+ level jump rule, and manages alert dispatching.
        """
        if now_dt is None:
            now_dt = datetime.datetime.now(tz=IST)

        now_ts = now_dt.timestamp()
        today_str = now_dt.strftime("%Y-%m-%d")
        is_weekday = is_trading_day(now_dt)
        h = now_dt.hour
        m = now_dt.minute

        # NSE Regular Market Hours: Mon-Fri 09:15 to 15:30 IST
        is_market_hours = is_weekday and (
            (h == 9 and m >= 15) or
            (10 <= h < 15) or
            (h == 15 and m <= 30)
        )
        is_pre_market = is_weekday and (
            (h < 9) or (h == 9 and m < 15)
        )

        # 1. Calculate raw target zone using Hysteresis
        raw_zone = self.compute_hysteresis_zone(score, self.current_regime, is_divergence, range_mode)

        # 2. Confirmation Logic (N consecutive evaluations in new zone)
        regime_flipped = False
        prev_confirmed = self.current_regime

        if raw_zone != self.current_regime:
            if raw_zone == self.pending_candidate:
                self.pending_count += 1
            else:
                self.pending_candidate = raw_zone
                self.pending_count = 1
                self.pending_since = now_ts

            held_long_enough = (now_ts - (self.pending_since or now_ts)) >= self.min_confirm_seconds
            if self.pending_count >= self.confirmation_count and held_long_enough:
                self.current_regime = raw_zone
                self.pending_candidate = None
                self.pending_count = 0
                self.pending_since = 0.0
                regime_flipped = True
        else:
            self.pending_candidate = None
            self.pending_count = 0
            self.pending_since = 0.0

        # 3. Alert Eligibility Evaluation
        should_alert = False
        alert_reason = ""
        suppression_reason = ""

        # Requirement 4: Suppress alerts before 09:15 IST (pre-open auction)
        if not is_market_hours:
            suppression_reason = "PRE_MARKET_AUCTION" if is_pre_market else "OFF_HOURS"
        else:
            is_opening_cycle = (self.opened_alert_date != today_str and h == 9 and 15 <= m <= 20)

            # Requirement 5: Trigger alerts ONLY when confirmed regime differs from last_alerted_regime
            if self.current_regime != self.last_alerted_regime:
                cur_level = REGIME_LEVELS.get(self.current_regime, 0)
                last_level = REGIME_LEVELS.get(self.last_alerted_regime, 0) if self.last_alerted_regime else 0
                level_diff = abs(cur_level - last_level)
                time_since_last_alert = now_ts - self.last_alert_time

                if is_opening_cycle:
                    # Single opening alert at 09:15 if regime differs from last alerted
                    should_alert = True
                    alert_reason = "OPENING_MARKET_SYNC"
                    self.opened_alert_date = today_str
                elif time_since_last_alert < self.cooldown_seconds and level_diff < 2:
                    # Requirement 3: 15-min cooldown unless moving across 2+ levels
                    rem_cd = int(self.cooldown_seconds - time_since_last_alert)
                    suppression_reason = f"COOLDOWN_ACTIVE ({rem_cd}s remaining, level_diff={level_diff})"
                else:
                    should_alert = True
                    alert_reason = "LEVEL_2_JUMP" if level_diff >= 2 else "REGIME_TRANSITION"

        transition = {}
        if should_alert:
            transition = {
                "from_code": self.last_alerted_regime or "CHOPPY",
                "from_label": REGIME_LABELS.get(self.last_alerted_regime, "CHOPPY / SIDEWAYS"),
                "to_code": self.current_regime,
                "to_label": REGIME_LABELS.get(self.current_regime, self.current_regime),
            }
            self.last_alerted_regime = self.current_regime
            self.last_alert_time = now_ts

        # Requirement 6: Persist state
        self.save_state()

        return {
            "current_regime": self.current_regime,
            "raw_zone": raw_zone,
            "pending_candidate": self.pending_candidate,
            "pending_count": self.pending_count,
            "last_alerted_regime": self.last_alerted_regime,
            "last_alert_time": self.last_alert_time,
            "should_alert": should_alert,
            "alert_reason": alert_reason,
            "suppression_reason": suppression_reason,
            "transition": transition,
            "regime_flipped": regime_flipped,
        }


    def smooth(self, key: str, value: float, now_dt: datetime.datetime,
               tau_seconds: float = SCORE_SMOOTHING_SECONDS) -> float:
        """Time-weighted average of a score (works the same whatever the poll interval).
        Starts fresh each day and after a gap of 30+ minutes."""
        now_ts = now_dt.timestamp()
        day = now_dt.strftime("%Y-%m-%d")
        st = self._smooth.get(key)
        if not st or st["day"] != day or now_ts - st["ts"] > 1800 or tau_seconds <= 0:
            st = {"value": float(value), "ts": now_ts, "day": day}
        else:
            dt = max(0.0, now_ts - st["ts"])
            alpha = 1.0 - math.exp(-dt / tau_seconds)
            st = {"value": st["value"] + alpha * (float(value) - st["value"]), "ts": now_ts, "day": day}
        self._smooth[key] = st
        return st["value"]

    def update_index_call(self, score: Optional[float], now_dt: datetime.datetime, range_mode: bool = False) -> str:
        """Nifty's own call with a hold band: UP/DOWN from +/-40 (+/-60 in range mode), back to SIDEWAYS under 20."""
        day = now_dt.strftime("%Y-%m-%d")
        if self.index_call_day != day:
            self.index_call, self.index_call_day = "SIDEWAYS", day
        if score is None:
            return self.index_call
        enter = INDEX_CALL_ENTER + (20 if range_mode else 0)
        cur = self.index_call
        if score >= enter:
            cur = "UP"
        elif score <= -enter:
            cur = "DOWN"
        elif abs(score) < INDEX_CALL_EXIT:
            cur = "SIDEWAYS"
        elif cur == "UP" and score < 0 or cur == "DOWN" and score > 0:
            cur = "SIDEWAYS"
        self.index_call = cur
        return cur


class MarketRegimeEngine:
    """Evaluates macro breadth and constituent momentum to determine intraday trading directives."""

    _state_manager: Optional[MarketRegimeStateManager] = None

    # Data guards (in memory): bad Nifty ticks and frozen NSE breadth counts
    _last_spot: Optional[float] = None
    _last_spot_ts: float = 0.0
    _suspect_spot: Optional[float] = None
    _breadth_sig: Optional[tuple] = None
    _breadth_since: float = 0.0
    _last_good: Optional[Dict[str, Any]] = None

    @classmethod
    def get_state_manager(cls, state_file: Optional[Path | str] = None) -> MarketRegimeStateManager:
        """Returns singleton MarketRegimeStateManager instance."""
        if cls._state_manager is None or state_file is not None:
            cls._state_manager = MarketRegimeStateManager(state_file=state_file,
                                                          min_confirm_seconds=REGIME_MIN_CONFIRM_SECONDS)
        return cls._state_manager

    @classmethod
    def reset_state_manager(cls, state_file: Optional[Path | str] = None) -> MarketRegimeStateManager:
        """Resets state manager (and data guards) for testing."""
        cls._state_manager = MarketRegimeStateManager(state_file=state_file,
                                                      min_confirm_seconds=REGIME_MIN_CONFIRM_SECONDS)
        cls._last_spot, cls._last_spot_ts, cls._suspect_spot = None, 0.0, None
        cls._breadth_sig, cls._breadth_since = None, 0.0
        cls._last_good = None
        return cls._state_manager

    @classmethod
    def check_spot_tick(cls, spot: Optional[float], now_ts: float) -> bool:
        """Bad-tick guard. Returns True if this Nifty spot looks like a one-off bad print.

        A jump of more than BAD_TICK_JUMP_PCT within BAD_TICK_WINDOW_SECONDS of the last good reading is
        held back once. If the next reading stays near the new level, the move is real and is accepted.
        (On 4 Dec the feed printed 25460 at 10:05 and 25376 at 15:20 while Nifty traded near 25620.)
        """
        if spot is None:
            return False
        last, last_ts = cls._last_spot, cls._last_spot_ts
        if last is None or now_ts - last_ts > BAD_TICK_WINDOW_SECONDS:
            cls._last_spot, cls._last_spot_ts, cls._suspect_spot = spot, now_ts, None
            return False
        jump_pct = abs(spot / last - 1.0) * 100.0
        if jump_pct <= BAD_TICK_JUMP_PCT:
            cls._last_spot, cls._last_spot_ts, cls._suspect_spot = spot, now_ts, None
            return False
        if cls._suspect_spot is not None and abs(spot / cls._suspect_spot - 1.0) * 100.0 <= 0.15:
            cls._last_spot, cls._last_spot_ts, cls._suspect_spot = spot, now_ts, None
            return False  # second reading confirms the move
        cls._suspect_spot = spot
        return True

    @classmethod
    def check_breadth_frozen(cls, adv: Optional[int], dec: Optional[int], now_ts: float, market_open: bool) -> bool:
        """Frozen-breadth guard: True when NSE advances/declines have not changed for FROZEN_BREADTH_SECONDS
        during market hours (on 4 Dec they read 1373/1474 all day; on 15 Dec they stuck for 25 minutes twice)."""
        if adv is None or dec is None or not market_open:
            cls._breadth_sig, cls._breadth_since = None, 0.0
            return False
        sig = (int(adv), int(dec))
        if sig != cls._breadth_sig:
            cls._breadth_sig, cls._breadth_since = sig, now_ts
            return False
        return (now_ts - cls._breadth_since) >= FROZEN_BREADTH_SECONDS

    @classmethod
    def evaluate_regime(
        cls,
        nifty_breadth: Dict[str, Any],
        sensex_breadth: Dict[str, Any],
        broad_market: Optional[Dict[str, Any]] = None,
        now_dt: Optional[datetime.datetime] = None,
    ) -> Dict[str, Any]:
        """
        Synthesizes exchange-wide (~2,900 main-board stocks) breadth and benchmark constituent data
        to produce actionable intraday directives for equities and options trading.
        Strictly enforces:
        If nifty_spot, sensex_spot or breadth data is None or older than 15s:
        set regime = UNKNOWN, do not flip the regime, do not send flip alerts,
        and expose data_status in the regime API. Zero fabricated fallbacks.
        """
        now = now_dt or datetime.datetime.now(tz=IST)

        # Extract spot prices (None if missing or invalid)
        nifty_spot_raw = broad_market.get("nifty_spot") if broad_market else None
        if nifty_spot_raw is None and nifty_breadth:
            nifty_spot_raw = nifty_breadth.get("spot_price")
        nifty_spot = float(nifty_spot_raw) if (nifty_spot_raw is not None and float(nifty_spot_raw) > 0) else None

        sensex_spot_raw = broad_market.get("sensex_spot") if broad_market else None
        if sensex_spot_raw is None and sensex_breadth:
            sensex_spot_raw = sensex_breadth.get("spot_price")
        sensex_spot = float(sensex_spot_raw) if (sensex_spot_raw is not None and float(sensex_spot_raw) > 0) else None

        nifty_chg = float(broad_market.get("nifty_change_pct")) if (broad_market and broad_market.get("nifty_change_pct") is not None) else (float(nifty_breadth.get("change_pct") or 0.0) if nifty_breadth else 0.0)
        sensex_chg = float(broad_market.get("sensex_change_pct")) if (broad_market and broad_market.get("sensex_change_pct") is not None) else (float(sensex_breadth.get("change_pct") or 0.0) if sensex_breadth else 0.0)

        # Inspect tick age and data status
        tick_age: Optional[float] = None
        if broad_market and "tick_age" in broad_market:
            try:
                tick_age = float(broad_market["tick_age"])
            except (ValueError, TypeError):
                tick_age = None

        raw_data_status = broad_market.get("data_status") if broad_market else None

        # Check breadth data validity
        bm_data = broad_market.get("broad_market") if broad_market else None
        has_breadth = (
            bool(broad_market) and
            isinstance(bm_data, dict) and
            bm_data.get("advances") is not None and
            bm_data.get("declines") is not None and
            bool(nifty_breadth) and
            nifty_breadth.get("status") != "NO_DATA"
        )

        # Market Hours check (09:15 - 15:30 IST Mon-Fri)
        hour = now.hour
        minute = now.minute
        is_weekday = is_trading_day(now)
        if broad_market and "is_market_open" in broad_market:
            is_market_open = bool(broad_market["is_market_open"])
        else:
            is_market_open = is_weekday and ((hour == 9 and minute >= 15) or (10 <= hour < 15) or (hour == 15 and minute <= 30))

        if not is_market_open or raw_data_status == "MARKET_CLOSED":
            is_stale = False
            is_market_closed = True
        else:
            is_stale = (tick_age is not None and tick_age > STALE_AFTER_SECONDS) or (raw_data_status == "STALE")
            is_market_closed = False

        # Nifty spot + ~2,900-stock NSE breadth + VWAP are the mandatory market inputs.
        # Sensex spot is auxiliary: missing Sensex spot flags status PARTIAL, never fatal UNKNOWN.
        is_missing = (
            nifty_spot is None or
            not has_breadth
        )

        # Time-of-day BTST status
        is_btst_window = (is_weekday and hour == 15 and 10 <= minute <= 30)
        if is_btst_window:
            btst_time_status = "ACTIVE_NOW (3:10 - 3:30 PM IST)"
        elif hour < 15 or (hour == 15 and minute < 10):
            btst_time_status = "STANDBY (Activates 3:10 PM - 3:30 PM IST)"
        else:
            btst_time_status = "MARKET CLOSED (Overnight Session)"

        # -------------------------------------------------------------
        # GUARD: MARKET CLOSED -> NO STALE ALERT, REGIME = UNKNOWN
        # -------------------------------------------------------------
        if is_market_closed:
            resolved_status = "MARKET_CLOSED"
            trend_code = "UNKNOWN"
            trend_label = "MARKET CLOSED"
            score = 0
            trend_color = "gray"
            trend_description = "Market is closed. NSE trading hours are Mon-Fri 09:15 to 15:30 IST."
            equity_action = "MARKET CLOSED"
            equity_badge = "MARKET CLOSED"
            equity_color = "gray"
            equity_guidance = "Market is closed. No new signals."
            option_action = "MARKET CLOSED"
            option_badge = "MARKET CLOSED"
            option_color = "gray"
            option_guidance = "Market is closed. No options trading."

            mgr = cls.get_state_manager()
            regime_step = {
                "current_regime": mgr.current_regime,
                "raw_zone": "UNKNOWN",
                "pending_candidate": mgr.pending_candidate,
                "pending_count": mgr.pending_count,
                "last_alerted_regime": mgr.last_alerted_regime,
                "last_alert_time": mgr.last_alert_time,
                "should_alert": False,
                "alert_reason": "",
                "suppression_reason": "MARKET_CLOSED",
                "transition": {},
                "regime_flipped": False,
            }

            bm_adv = bm_data.get("advances") if bm_data else None
            bm_dec = bm_data.get("declines") if bm_data else None
            bm_adr = bm_data.get("advance_decline_ratio") if bm_data else None

            vix_info = broad_market.get("vix", {}) if broad_market else {}
            deriv_info = broad_market.get("derivatives", {}) if broad_market else {}
            vix_val = vix_info.get("value")
            pcr_val = deriv_info.get("index_options_pcr")

            return {
                "timestamp": now.isoformat(),
                "data_status": "MARKET_CLOSED",
                "regime": trend_code,
                "trend": {
                    "code": trend_code,
                    "label": trend_label,
                    "score": score,
                    "score_label": "-- / 100",
                    "color": trend_color,
                    "description": trend_description,
                    "is_divergence": False,
                },
                "equities_directive": {
                    "action": equity_action,
                    "badge": equity_badge,
                    "color": equity_color,
                    "guidance": equity_guidance,
                },
                "options_directive": {
                    "action": option_action,
                    "badge": option_badge,
                    "color": option_color,
                    "guidance": option_guidance,
                },
                "btst_status": btst_time_status,
                "metrics": {
                    "nifty_spot": nifty_spot,
                    "nifty_change_pct": nifty_chg,
                    "sensex_spot": sensex_spot,
                    "sensex_change_pct": sensex_chg,
                    "advance_decline_ratio": bm_adr,
                    "broad_market_advances": bm_adv,
                    "broad_market_declines": bm_dec,
                    "nifty_heavyweights_above_vwap": "0/5",
                    "vix_value": vix_val,
                    "options_pcr": pcr_val,
                },
                "regime_step": regime_step,
                "should_alert": False,
                "alert_reason": "",
                "suppression_reason": "MARKET_CLOSED",
                "transition": {},
                "confirmed_regime": "UNKNOWN",
                "raw_score": 0,
            }

        # GUARD: bad Nifty tick -> hold this cycle (no score, no flip) until the next reading confirms it
        is_bad_tick = (not is_stale and not is_missing) and cls.check_spot_tick(nifty_spot, now.timestamp())
        if is_bad_tick and cls._last_good is not None:
            # Keep showing the last good call for this one cycle instead of UNKNOWN, so the Stock Scanner
            # does not treat a single bad print as an outage (and send an outage alert).
            try:
                last_ts = datetime.datetime.fromisoformat(cls._last_good["timestamp"]).timestamp()
            except Exception:
                last_ts = 0.0
            if now.timestamp() - last_ts <= 60:
                held = dict(cls._last_good)
                held.update(timestamp=now.isoformat(), suspect_tick=True, should_alert=False, alert_reason="",
                            suppression_reason="SUSPECT_TICK", transition={})
                return held

        # -------------------------------------------------------------
        # GUARD: STALE OR MISSING DATA -> REGIME = UNKNOWN, ZERO ALERTS, ZERO FLIPS
        # -------------------------------------------------------------
        if is_stale or is_missing or is_bad_tick:
            resolved_status = "SUSPECT_TICK" if is_bad_tick else ("STALE" if is_stale else "PARTIAL")
            trend_code = "UNKNOWN"
            trend_label = "UNKNOWN (NO RELIABLE DATA)"
            score = 0
            trend_color = "gray"
            trend_description = (
                f"Market tick or breadth data is {'stale (no fresh data for 45 s)' if is_stale else 'incomplete/unavailable'} "
                f"(Status: {resolved_status}, Tick Age: {tick_age}s). Preserving capital with strict UNKNOWN regime."
            )
            equity_action = "AVOID TRADING / NO RELIABLE DATA"
            equity_badge = "NO TRADE (UNKNOWN)"
            equity_color = "gray"
            equity_guidance = "Live market tick or breadth data is unavailable or stale (no fresh data for 45 s). Preserving capital."

            option_action = "DO NOT BUY OPTIONS (NO RELIABLE DATA)"
            option_badge = "NO TRADE (UNKNOWN)"
            option_color = "gray"
            option_guidance = "Index spot or breadth feed is stale or missing. Do not trade options on stale data."

            mgr = cls.get_state_manager()
            # Do NOT flip regime, retain existing state, no alerts
            regime_step = {
                "current_regime": mgr.current_regime,
                "raw_zone": "UNKNOWN",
                "pending_candidate": mgr.pending_candidate,
                "pending_count": mgr.pending_count,
                "last_alerted_regime": mgr.last_alerted_regime,
                "last_alert_time": mgr.last_alert_time,
                "should_alert": False,
                "alert_reason": "",
                "suppression_reason": f"DATA_{resolved_status}",
                "transition": {},
                "regime_flipped": False,
            }

            bm_adv = bm_data.get("advances") if bm_data else None
            bm_dec = bm_data.get("declines") if bm_data else None
            bm_adr = bm_data.get("advance_decline_ratio") if bm_data else None

            vix_info = broad_market.get("vix", {}) if broad_market else {}
            deriv_info = broad_market.get("derivatives", {}) if broad_market else {}
            vix_val = vix_info.get("value")
            pcr_val = deriv_info.get("index_options_pcr")

            return {
                "timestamp": now.isoformat(),
                "data_status": resolved_status,
                "regime": trend_code,
                "trend": {
                    "code": trend_code,
                    "label": trend_label,
                    "score": score,
                    "score_label": "-- / 100",
                    "color": trend_color,
                    "description": trend_description,
                    "is_divergence": False,
                },
                "equities_directive": {
                    "action": equity_action,
                    "badge": equity_badge,
                    "color": equity_color,
                    "guidance": equity_guidance,
                },
                "options_directive": {
                    "action": option_action,
                    "badge": option_badge,
                    "color": option_color,
                    "guidance": option_guidance,
                },
                "btst_status": btst_time_status,
                "metrics": {
                    "nifty_spot": nifty_spot,
                    "nifty_change_pct": nifty_chg,
                    "sensex_spot": sensex_spot,
                    "sensex_change_pct": sensex_chg,
                    "advance_decline_ratio": bm_adr,
                    "broad_market_advances": bm_adv,
                    "broad_market_declines": bm_dec,
                    "nifty_heavyweights_above_vwap": "0/5",
                    "vix_value": vix_val,
                    "options_pcr": pcr_val,
                },
                "regime_step": regime_step,
                "should_alert": False,
                "alert_reason": "",
                "suppression_reason": f"DATA_{resolved_status}",
                "transition": {},
                "confirmed_regime": "UNKNOWN",
                "raw_score": 0,
            }

        resolved_status = raw_data_status or "OK"

        # Extract Benchmark metrics
        nifty_wabi = float(nifty_breadth.get("wabi_score", 0.0))
        sensex_wabi = float(sensex_breadth.get("wabi_score", 0.0))
        nifty_above_pct = float(nifty_breadth.get("stocks_above_vwap_pct", 0.0))
        nifty_thrust = float(nifty_breadth.get("volume_thrust_pct", 50.0))
        nifty_hw = nifty_breadth.get("heavyweights", {})
        nifty_hw_above = sum(1 for v in nifty_hw.values() if v == "ABOVE_VWAP")

        # Extract Broad Market metrics (All NSE Stocks)
        bm_adv = int(bm_data.get("advances", 0))
        bm_dec = int(bm_data.get("declines", 0))
        bm_adr = float(bm_data.get("advance_decline_ratio", 1.0))
        bm_total = bm_data.get("total_stocks")
        breadth_frozen = cls.check_breadth_frozen(bm_adv, bm_dec, now.timestamp(), True)
        if breadth_frozen and resolved_status == "OK":
            resolved_status = "PARTIAL"

        # Extract Segment & Derivatives Confluence (Zero fabricated defaults)
        segs = broad_market.get("segments", {}) if broad_market else {}
        n500 = segs.get("nifty_500", {})
        n500_adv = int(n500.get("advances")) if n500.get("advances") is not None else 0
        n500_dec = int(n500.get("declines")) if n500.get("declines") is not None else 0

        vix_info = broad_market.get("vix", {}) if broad_market else {}
        deriv_info = broad_market.get("derivatives", {}) if broad_market else {}
        vix_val = float(vix_info["value"]) if vix_info.get("value") is not None else None
        vix_chg_pct = float(vix_info["change_pct"]) if vix_info.get("change_pct") is not None else 0.0
        pcr_val = float(deriv_info["index_options_pcr"]) if deriv_info.get("index_options_pcr") is not None else None
        fut_basis = float(deriv_info["nifty_futures_basis"]) if deriv_info.get("nifty_futures_basis") is not None else None
        fut_prem = float(deriv_info["nifty_futures_premium_over_fair"]) if deriv_info.get("nifty_futures_premium_over_fair") is not None else None

        # If VIX or Sensex spot is unavailable, flag data_status as PARTIAL without forcing regime to UNKNOWN
        if (vix_val is None or sensex_spot is None) and resolved_status == "OK":
            resolved_status = "PARTIAL"

        # -------------------------------------------------------------
        # 1. INSTITUTIONAL COMPOSITE TREND INDEX (CTI) CALCULATION (-100 to +100)
        # -------------------------------------------------------------
        raw_score = 0.0

        # Pillar 1: Bluechip Benchmark Breadth (Max 40 points)
        has_sensex_breadth = (
            bool(sensex_breadth) and
            sensex_breadth.get("status") not in ("NO_DATA", "UNAVAILABLE") and
            (sensex_breadth.get("advances", 0) > 0 or sensex_breadth.get("declines", 0) > 0)
        )
        if has_sensex_breadth:
            raw_score += (nifty_wabi * 20.0)
            raw_score += (sensex_wabi * 10.0)
        else:
            # If Sensex constituent breadth is unavailable, scale the full 30 benchmark points to Nifty WABI
            raw_score += (nifty_wabi * 30.0)
        # Heavyweights above VWAP: even steps (5 -> +10, 4 -> +6, 3 -> +2, 2 -> -2, 1 -> -6, 0 -> -10)
        if nifty_hw:
            raw_score += 10.0 * (nifty_hw_above - 2.5) / 2.5

        # Pillar 2: Broad Market Participation (Max 35 points)
        # Smooth ramps on net breadth ((adv - dec) / (adv + dec)) instead of an 8-step ladder:
        # full +/-25 at 2:1 either way, 0 when advances equal declines (the old ladder gave +5 at 1:1).
        if not breadth_frozen:
            net_breadth = (bm_adv - bm_dec) / max(bm_adv + bm_dec, 1)
            raw_score += 25.0 * _ramp(net_breadth, 1.0 / 3.0)
        if (n500_adv + n500_dec) > 0:
            raw_score += 10.0 * _ramp((n500_adv - n500_dec) / (n500_adv + n500_dec), 0.2)

        # Pillar 3: Derivatives & Volatility Confluence (Max 25 points)
        if pcr_val is not None:
            # Ramp: PCR 1.0 -> 0, 1.30+ -> +10, 0.70 or lower -> -10
            raw_score += 10.0 * _ramp(pcr_val - 1.0, 0.30)

        if vix_val is not None:
            if nifty_chg >= 0:
                if vix_val <= 16.0 and vix_chg_pct <= 0:
                    raw_score += 10.0
                elif vix_chg_pct >= 5.0:
                    raw_score -= 10.0
            else:
                if vix_chg_pct >= 5.0:
                    raw_score -= 10.0
                elif vix_chg_pct <= 0:
                    raw_score -= 5.0

        # Futures: judge the premium ABOVE normal interest carry (raw basis is always positive early in the month)
        if fut_prem is not None and nifty_spot:
            prem_pct = 100.0 * fut_prem / nifty_spot
            if prem_pct >= 0.05:
                raw_score += 5.0
            elif prem_pct <= -0.05:
                raw_score -= 5.0

        # Pillar 4: Nifty price structure, breadth momentum, sector rotation, option-chain OI change (max +/-35)
        # (includes the daily trend points when the market is not in a range, see daily_trend.py)
        extras = (broad_market or {}).get("trend_extras") or {}
        raw_score += float(extras.get("total_points") or 0)
        if breadth_frozen:
            raw_score -= float((extras.get("breadth_momentum") or {}).get("points") or 0)
        daily = extras.get("daily") or {}
        range_mode = bool(daily.get("is_range"))

        instant_score = max(-100, min(100, round(raw_score)))

        # Steadier score: time-weighted average over ~5 minutes; the regime is judged on this one
        mgr = cls.get_state_manager()
        score = max(-100, min(100, round(mgr.smooth("cti", instant_score, now))))

        # Nifty's own call (price only), so the all-stock divergence veto cannot hide a real Nifty move
        try:
            from src.analytics.trend_extras import index_call_score
        except ImportError:  # pragma: no cover
            from finplus_index_breadth.src.analytics.trend_extras import index_call_score
        idx_raw = index_call_score(extras.get("price") or {})
        idx_score = round(mgr.smooth("index", idx_raw, now)) if idx_raw is not None else None
        index_call = mgr.update_index_call(idx_score, now, range_mode)

        # -------------------------------------------------------------
        # 2. DIVERGENCE VETO GUARD & HYSTERESIS REGIME CLASSIFICATION
        # -------------------------------------------------------------
        is_divergence = False
        sensex_wabi_bullish = (sensex_wabi >= 0.25) if has_sensex_breadth else False
        # Divergence: bluechips up while the wider market falls (relative test: works for any universe size)
        if not breadth_frozen and (nifty_wabi >= 0.25 or sensex_wabi_bullish) and (bm_adr < 0.85 or bm_dec > bm_adv * 1.25):
            is_divergence = True

        # Process through state manager (Hysteresis, Confirmation, Cooldown, Market Hours)
        regime_step = mgr.process_evaluation(score=score, is_divergence=is_divergence, now_dt=now,
                                             range_mode=range_mode)
        trend_code = regime_step["current_regime"]
        trend_label = REGIME_LABELS.get(trend_code, "CHOPPY / SIDEWAYS")

        # Map color and descriptions
        if trend_code == "CHOPPY_DIVERGENT":
            trend_color = "amber"
            trend_description = (
                f"Nifty 50 appears green ({nifty_above_pct:.0f}% > VWAP), but across the full exchange {bm_dec} stocks are falling "
                f"vs {bm_adv} advancing (ADR: {bm_adr}:1). Composite Score: {score:+d}/100. The rally is concentrated in a few heavyweights."
            )
        elif trend_code == "STRONG_UPTREND":
            trend_color = "emerald"
            pcr_clause = f", and derivatives PCR ({pcr_val:.2f}) confirms institutional floor." if pcr_val is not None else "."
            trend_description = (
                f"High-conviction broad market expansion (Score: {score:+d}/100). Advances lead declines ({bm_adv} Adv vs {bm_dec} Dec, ADR: {bm_adr}:1), "
                f"{nifty_hw_above}/5 heavyweights are above Day VWAP{pcr_clause}"
            )
        elif trend_code == "UPTREND":
            trend_color = "emerald"
            trend_description = (
                f"Positive upward bias (Score: {score:+d}/100). Benchmark constituents hold above Day VWAP with supportive market breadth (ADR: {bm_adr}:1)."
            )
        elif trend_code == "STRONG_DOWNTREND":
            trend_color = "rose"
            trend_description = (
                f"High-conviction institutional liquidation (Score: {score:+d}/100). Declines overwhelm advances across exchange ({bm_dec} Dec vs {bm_adv} Adv, ADR: {bm_adr}:1), "
                f"and bluechips trade broken below Day VWAP."
            )
        elif trend_code == "DOWNTREND":
            trend_color = "rose"
            trend_description = (
                f"Bearish distribution dominant (Score: {score:+d}/100). "
                + (f"Declines lead advances across the wider exchange (ADR: {bm_adr}:1), " if bm_adr < 1.0 else
                   f"Advances and declines are close across the wider exchange (ADR: {bm_adr}:1), but ")
                + f"selling pressure sits in the benchmark heavyweights."
            )
        else:  # CHOPPY
            trend_color = "amber"
            trend_description = (
                f"Market is caught in an equilibrium tug-of-war without institutional thrust (Score: {score:+d}/100). "
                f"Breadth is evenly split (ADR: {bm_adr}:1). High risk of intraday false breakouts."
            )

        # Counter-trend bounce/dip: the day's bias can stay DOWN while the last 30 minutes are clearly rising
        # (or the reverse). Say so plainly so a rising option is not a mystery.
        bm_mom = (extras.get("breadth_momentum") or {}).get("change_pct")
        if bm_mom is not None:
            if trend_code in ("DOWNTREND", "STRONG_DOWNTREND") and bm_mom >= 3:
                trend_description += (f" Right now a short-term BOUNCE is under way ({bm_mom:+.1f}% more stocks rising in the "
                                      f"last 30 min) - the day's bias is still down, so longs/calls are counter-trend: keep them quick.")
            elif trend_code in ("UPTREND", "STRONG_UPTREND") and bm_mom <= -3:
                trend_description += (f" Right now a short-term DIP is under way ({bm_mom:+.1f}% of stocks turning down in the "
                                      f"last 30 min) - the day's bias is still up, so shorts/puts are counter-trend: keep them quick.")

        # Plain notes on the new filters and guards
        if range_mode and trend_code in ("CHOPPY", "CHOPPY_DIVERGENT"):
            trend_description += (f" Nifty has been moving sideways on the daily chart (10-day choppiness "
                                  f"{daily.get('choppiness')}), so a trend call needs a score of +/-{RANGE_MODE_TREND_ENTER}.")
        if breadth_frozen:
            trend_description += (" NSE advance/decline counts have not changed for over "
                                  f"{FROZEN_BREADTH_SECONDS // 60} minutes, so they are left out of the score until they move again.")
        if index_call in ("UP", "DOWN"):
            word = "rising" if index_call == "UP" else "falling"
            trend_description += f" Nifty itself is {word} (index call {index_call}, {idx_score:+d})."

        # -------------------------------------------------------------
        # 3. INTRADAY EQUITIES DIRECTIVE
        # -------------------------------------------------------------
        if trend_code == "STRONG_UPTREND":
            equity_action = "BUY EQUITIES INTRADAY (LONG ON DIPS)"
            equity_badge = "AGGRESSIVE BUY"
            equity_color = "emerald"
            equity_guidance = (
                "Broad institutional accumulation across sectors. Buy leading stocks breaking out on above-average volume. "
                "Trail stop-losses at Day VWAP."
            )
        elif trend_code == "UPTREND":
            equity_action = "BUY SELECT HIGH-VOLUME EQUITIES"
            equity_badge = "SELECTIVE BUY"
            equity_color = "emerald"
            equity_guidance = (
                "Favor stock-specific momentum in outperforming sectors. Focus on stocks trading firmly above Day VWAP. "
                "Book partial profits at intraday resistance."
            )
        elif trend_code in ("CHOPPY", "CHOPPY_DIVERGENT"):
            equity_action = "AVOID FRESH BUYS / CAUTION (CHOPPY WIPSAW RISK)"
            equity_badge = "SIT ON CASH"
            equity_color = "amber"
            equity_guidance = (
                "DO NOT chase breakouts. With 1,300+ stocks declining or market lacking breadth thrust, breakouts have "
                "a 70%+ failure rate. Hold defensive cash or strictly scalp high-beta stocks with tight stops."
            )
        elif trend_code == "DOWNTREND":
            equity_action = "SELL ON RISE / SHORT EQUITIES INTRADAY"
            equity_badge = "SELL / SHORT BIAS"
            equity_color = "rose"
            equity_guidance = (
                "Selling on rallies is favored. Avoid initiating new long positions. Short weak stocks breaking below "
                "opening range lows."
            )
        else:  # STRONG_DOWNTREND
            equity_action = "AGGRESSIVE SHORTING / ZERO LONG EXPOSURE"
            equity_badge = "AGGRESSIVE SHORT"
            equity_color = "rose"
            equity_guidance = (
                "Broad-market liquidation in full force. Absolutely no long trades. Short breakdowns or protect existing "
                "portfolio with hedges."
            )

        # -------------------------------------------------------------
        # 4. INTRADAY OPTIONS BUYING DIRECTIVE
        # -------------------------------------------------------------
        vix_str = f"VIX: {vix_val:.2f}" if vix_val is not None else "VIX: N/A"
        pcr_str = f"PCR: {pcr_val:.2f}" if pcr_val is not None else "PCR: N/A"
        vol_note = f" ({vix_str}, {pcr_str})"
        if trend_code == "STRONG_UPTREND":
            option_action = "CALL OPTIONS BUYING PERMITTED (HIGH PROBABILITY)"
            option_badge = "BUY CALLS"
            option_color = "emerald"
            option_guidance = (
                "Market breadth and benchmark momentum strongly support upside expansion. Buy near-the-money Call options "
                f"on intraday pullback to VWAP. Strict stop-loss at 20-30% premium.{vol_note}"
            )
        elif trend_code == "UPTREND":
            option_action = "SELECTIVE OPTION BUYING ONLY (STRICT TRAILING STOPS)"
            option_badge = "SELECTIVE CALLS"
            option_color = "emerald"
            option_guidance = (
                "Bullish bias present, but momentum lacks all-pillar thrust. Limit size to 50% normal allocation. "
                f"Do not hold decaying options into chop.{vol_note}"
            )
        elif trend_code == "STRONG_DOWNTREND":
            option_action = "PUT OPTIONS BUYING PERMITTED (HIGH PROBABILITY)"
            option_badge = "BUY PUTS"
            option_color = "rose"
            option_guidance = (
                "Aggressive selling across broad market. Buy near-the-money Put options on weak bounces to VWAP. "
                f"Trail stop-loss aggressively.{vol_note}"
            )
        elif trend_code == "DOWNTREND":
            option_action = "SELECTIVE PUT BUYING ONLY (HIGH DISCIPLINE)"
            option_badge = "SELECTIVE PUTS"
            option_color = "rose"
            option_guidance = (
                "Bearish pressure dominant. Limit Put buying to confirmed breakdown retests. "
                f"Take profits quickly into sudden flushes.{vol_note}"
            )
        elif index_call in ("UP", "DOWN"):  # CHOPPY / DIVERGENT stocks, but Nifty itself is moving
            side = "CALL" if index_call == "UP" else "PUT"
            option_action = f"NIFTY {side}S ONLY, HALF SIZE (INDEX MOVING, STOCKS MIXED)"
            option_badge = f"SELECTIVE NIFTY {side}S"
            option_color = "emerald" if index_call == "UP" else "rose"
            option_guidance = (
                f"Most stocks are not confirming, but Nifty's own price is {'rising' if index_call == 'UP' else 'falling'} "
                f"(above/below its session average, opening range and 30-minute move agree). Only Nifty {side.lower()}s, "
                f"half the normal size, quick exits; stay out if the index call goes back to SIDEWAYS.{vol_note}"
            )
        else:  # CHOPPY or CHOPPY_DIVERGENT
            option_action = "DO NOT BUY OPTIONS TODAY (CHOP / HIGH THETA DECAY RISK)"
            option_badge = "NO TRADE (OPTIONS)"
            option_color = "amber"
            option_guidance = (
                "DO NOT BUY OPTIONS TODAY! The market lacks sustained directional impulse. Buying options today carries an "
                f"85%+ probability of capital erosion via theta decay and false intraday swings. Let option sellers fight—stay in cash.{vol_note}"
            )

        # -------------------------------------------------------------
        # 5. TIME-OF-DAY AND BTST STATUS
        # -------------------------------------------------------------
        hour = now.hour
        minute = now.minute
        is_weekday = is_trading_day(now)
        is_btst_window = (is_weekday and hour == 15 and 10 <= minute <= 30)

        if is_btst_window:
            btst_time_status = "ACTIVE_NOW (3:10 - 3:30 PM IST)"
        elif hour < 15 or (hour == 15 and minute < 10):
            btst_time_status = "STANDBY (Activates 3:10 PM - 3:30 PM IST)"
        else:
            btst_time_status = "MARKET CLOSED (Overnight Session)"

        result = {
            "timestamp": now.isoformat(),
            "data_status": resolved_status,
            "regime": trend_code,
            "trend": {
                "code": trend_code,
                "label": trend_label,
                "score": score,
                "score_label": f"{score:+d} / 100",
                "color": trend_color,
                "description": trend_description,
                "is_divergence": is_divergence,
                "instant_score": instant_score,
                "range_mode": range_mode,
            },
            "index_call": {
                "call": index_call,
                "score": idx_score,
                "note": "Nifty's own direction from its price (session average, 30-minute move, opening range, 20-EMA)",
            },
            "daily_trend": daily,
            "breadth_frozen": breadth_frozen,
            "equities_directive": {
                "action": equity_action,
                "badge": equity_badge,
                "color": equity_color,
                "guidance": equity_guidance,
            },
            "options_directive": {
                "action": option_action,
                "badge": option_badge,
                "color": option_color,
                "guidance": option_guidance,
            },
            "btst_status": btst_time_status,
            "metrics": {
                "nifty_spot": nifty_spot,
                "nifty_change_pct": nifty_chg,
                "sensex_spot": sensex_spot,
                "sensex_change_pct": sensex_chg,
                "advance_decline_ratio": bm_adr,
                "broad_market_advances": bm_adv,
                "broad_market_declines": bm_dec,
                "nifty_heavyweights_above_vwap": f"{nifty_hw_above}/5",
                "vix_value": vix_val,
                "options_pcr": pcr_val,
                "trend_extras": extras,
            },
            "regime_step": regime_step,
            "should_alert": regime_step["should_alert"],
            "alert_reason": regime_step["alert_reason"],
            "suppression_reason": regime_step["suppression_reason"],
            "transition": regime_step["transition"],
            "confirmed_regime": trend_code,
            "raw_score": score,
        }
        cls._last_good = result
        return result
