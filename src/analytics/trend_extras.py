"""
FinPlus+ Breadth - extra trend pillars added to the Composite Trend Index (all from real data).

    A. Nifty price structure (max +/-15)
       - opening range (09:15-09:30 high/low) broken up / down          +/-5 (after 09:30)
       - price vs 20-EMA on 5-minute candles, EMA sloping the same way   +/-5
       - price vs today's session average price (index has no volume)    +/-5
    B. Breadth momentum (max +/-10): change in net advances (adv - dec) over the last ~30 minutes,
       as % of all stocks. Catches a gap-down day turning up (breadth still red, but improving).
    C. Sector rotation (max +/-5): how many of the 7 tracked sectors are green.
    D. Option-chain OI change (max +/-5): today's added put OI vs call OI on the current Nifty expiry
       (put writing = support, call writing = resistance).
"""

from __future__ import annotations

import collections
import datetime
import time
from typing import Any, Deque, Dict, List, Optional, Tuple

import requests

from finplus_core.utils.logger import get_finplus_logger
from finplus_core.utils.market_calendar import is_trading_day

logger = get_finplus_logger("TrendExtras")
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
NIFTY_SCRIP = "NIDX_40000001"


def _ema(values: List[float], period: int) -> List[float]:
    if not values:
        return []
    k = 2.0 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


class NiftyStructure:
    """5-minute Nifty candles from INDstocks, refreshed every 60 s."""

    REFRESH_SECONDS = 60.0
    BASE_URL = "https://api.indstocks.com"

    def __init__(self, auth_client) -> None:
        self.auth_client = auth_client
        self._candles: List[Dict[str, float]] = []
        self._ts = 0.0

    def _refresh(self) -> None:
        now = time.time()
        if now - self._ts < self.REFRESH_SECONDS and self._candles:
            return
        try:
            headers = self.auth_client.get_auth_headers()
            start = datetime.datetime.now(IST) - datetime.timedelta(days=4)
            resp = requests.get(f"{self.BASE_URL}/market/historical/5minute", headers=headers, timeout=8,
                                params={"scrip-codes": NIFTY_SCRIP, "start_time": int(start.timestamp() * 1000),
                                        "end_time": int(now * 1000)})
            if resp.status_code == 200:
                rows = ((resp.json() or {}).get("data") or {}).get(NIFTY_SCRIP, {}).get("candles") or []
                if rows:
                    self._candles = [{"ts": float(c["ts"]), "o": float(c["o"]), "h": float(c["h"]),
                                      "l": float(c["l"]), "c": float(c["c"])} for c in rows]
                    self._ts = now
            else:
                logger.warning("Nifty 5m candles: broker returned HTTP %s", resp.status_code)
        except Exception as exc:
            logger.warning("Nifty 5m candles failed: %s", exc)
        self._last_try = now

    @staticmethod
    def _ist(ts: float) -> datetime.datetime:
        t = ts / 1000.0 if ts > 1e11 else ts
        return datetime.datetime.fromtimestamp(t, IST)

    def evaluate(self, spot: Optional[float], now: Optional[datetime.datetime] = None) -> Dict[str, Any]:
        # Candle download in the background; this cycle uses what is already loaded
        if not getattr(self, "_busy", False) and time.time() - getattr(self, "_last_try", 0.0) >= 30.0 \
                and (time.time() - self._ts >= self.REFRESH_SECONDS or not self._candles):
            self._busy = True

            def run() -> None:
                try:
                    self._refresh()
                finally:
                    self._busy = False

            import threading
            threading.Thread(target=run, daemon=True).start()
        now = now or datetime.datetime.now(IST)
        out: Dict[str, Any] = {"points": 0, "notes": []}
        if not spot or not self._candles:
            out["notes"].append("Nifty candles loading" if not getattr(self, "_last_try", 0.0) else "Nifty candles unavailable")
            return out
        today = now.date()
        todays = [c for c in self._candles if self._ist(c["ts"]).date() == today]
        closes = [c["c"] for c in self._candles]
        pts = 0
        # Opening range: first three 5-minute candles of the day
        if len(todays) >= 3 and (now.hour, now.minute) >= (9, 30):
            or_high = max(c["h"] for c in todays[:3])
            or_low = min(c["l"] for c in todays[:3])
            out.update(or_high=round(or_high, 2), or_low=round(or_low, 2))
            if spot > or_high:
                pts += 5
                out["notes"].append("above opening range")
            elif spot < or_low:
                pts -= 5
                out["notes"].append("below opening range")
            else:
                out["notes"].append("inside opening range")
        # 20-EMA on 5-minute closes, with slope
        if len(closes) >= 25:
            ema = _ema(closes, 20)
            e_now, e_prev = ema[-1], ema[-4]
            out["ema20_5m"] = round(e_now, 2)
            if spot > e_now and e_now > e_prev:
                pts += 5
                out["notes"].append("above rising 20-EMA")
            elif spot < e_now and e_now < e_prev:
                pts -= 5
                out["notes"].append("below falling 20-EMA")
        # Session average price (time-weighted typical price; the index itself has no volume)
        if todays:
            avg = sum((c["h"] + c["l"] + c["c"]) / 3.0 for c in todays) / len(todays)
            out["session_avg"] = round(avg, 2)
            if spot > avg * 1.0005:
                pts += 5
                out["notes"].append("above session average")
            elif spot < avg * 0.9995:
                pts -= 5
                out["notes"].append("below session average")
        # Inputs for the separate Nifty index call (see index_call_score)
        if todays:
            out["dev_from_avg_pct"] = round(100.0 * (spot / out["session_avg"] - 1.0), 3)
            ref = todays[-7]["c"] if len(todays) >= 7 else todays[0]["o"]
            out["momentum_30m_pct"] = round(100.0 * (spot / ref - 1.0), 3)
        out["points"] = pts
        return out


def _ramp(x: float, full: float) -> float:
    """Linear ramp clipped to -1..+1 (x == full -> 1.0). Replaces hard on/off cliffs."""
    if not full:
        return 0.0
    return max(-1.0, min(1.0, x / full))


def index_call_score(price: Dict[str, Any]) -> Optional[int]:
    """Nifty's own direction score (-100..+100), from Nifty's price alone.

    Kept apart from the all-stock regime so a weak broad market cannot hide a real Nifty move
    (on 11 Dec Nifty rose 1.4% while the regime stayed CHOPPY / DIVERGENT all day).
        40 x  price vs today's session average   (full at 0.15%)
        30 x  last-30-minute move                (full at 0.20%)
        15 x  opening range broken up / down
        15 x  above a rising / below a falling 5-minute 20-EMA
    """
    if not price or price.get("dev_from_avg_pct") is None:
        return None
    notes = price.get("notes") or []
    score = 40.0 * _ramp(float(price["dev_from_avg_pct"]), 0.15)
    score += 30.0 * _ramp(float(price.get("momentum_30m_pct") or 0.0), 0.20)
    if "above opening range" in notes:
        score += 15.0
    elif "below opening range" in notes:
        score -= 15.0
    if "above rising 20-EMA" in notes:
        score += 15.0
    elif "below falling 20-EMA" in notes:
        score -= 15.0
    return int(round(max(-100.0, min(100.0, score))))


class BreadthMomentum:
    """Remembers net advances through the day; scores their change over the last ~30 minutes."""

    WINDOW_MINUTES = 30

    def __init__(self) -> None:
        self._hist: Deque[Tuple[float, int, int]] = collections.deque(maxlen=500)

    def add(self, adv: Optional[int], dec: Optional[int], total: Optional[int], now: Optional[float] = None) -> None:
        if adv is None or dec is None or not total:
            return
        now = now or time.time()
        t = datetime.datetime.fromtimestamp(now, IST)
        # Only trading-session samples (from 09:20, after the opening auction settles), never pre-open
        if not is_trading_day(t) or (t.hour, t.minute) < (9, 20) or (t.hour, t.minute) > (15, 30):
            return
        if self._hist and now - self._hist[-1][0] < 55:
            return  # one sample a minute is enough
        if self._hist and datetime.datetime.fromtimestamp(self._hist[-1][0], IST).date() != datetime.datetime.fromtimestamp(now, IST).date():
            self._hist.clear()
        self._hist.append((now, int(adv) - int(dec), int(total)))

    def evaluate(self, now: Optional[float] = None) -> Dict[str, Any]:
        now = now or time.time()
        out: Dict[str, Any] = {"points": 0, "change_pct": None}
        if len(self._hist) < 2:
            return out
        cutoff = now - self.WINDOW_MINUTES * 60
        past = [h for h in self._hist if h[0] <= cutoff]
        if not past:
            return out  # less than 30 minutes of history yet
        then, cur = past[-1], self._hist[-1]
        change_pct = 100.0 * (cur[1] - then[1]) / max(cur[2], 1)
        out["change_pct"] = round(change_pct, 1)
        out["net_now"], out["net_30m_ago"] = cur[1], then[1]
        # Smooth ramp (full +/-10 at a 6% swing) instead of steps at 3% and 6%
        out["points"] = int(round(10.0 * _ramp(change_pct, 6.0)))
        return out


def sector_points(sectors: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not sectors:
        return {"points": 0, "green": None, "of": 0}
    green = sum(1 for s in sectors if float(s.get("change_pct") or 0) > 0)
    n = len(sectors)
    pts = 5 if green >= n - 2 and n >= 5 else (-5 if green <= 2 and n >= 5 else 0)
    return {"points": pts, "green": green, "of": n}


def oi_change_points(deriv: Dict[str, Any]) -> Dict[str, Any]:
    ce, pe = deriv.get("ce_oi_change"), deriv.get("pe_oi_change")
    if ce is None or pe is None:
        return {"points": 0}
    pts = 0
    if pe > 0 and pe > 1.2 * max(ce, 0):
        pts = 5   # puts being written: support below
    elif ce > 0 and ce > 1.2 * max(pe, 0):
        pts = -5  # calls being written: resistance above
    return {"points": pts, "ce_oi_change": ce, "pe_oi_change": pe}
