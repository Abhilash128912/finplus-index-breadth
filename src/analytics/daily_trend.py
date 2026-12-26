"""
Crestora Breadth - daily trend and range filter for Nifty (borrowed from AlphaPulse).

AlphaPulse judges the bigger picture from DAILY candles before trusting intraday moves:
EMA 9/21 cross, close vs EMA 9/21, MACD vs signal and +DI vs -DI, scaled by a smooth ADX
strength ramp (weak trend -> small weight, never a hard on/off switch).

Testing on 2-15 Dec 2026 showed that the daily trend on its own lags (it still read November's
rally while December went sideways), so this module adds a range filter: the 10-day
Choppiness Index. When it is at or above 61.8 Nifty is moving sideways, the daily trend gets
no points, and the regime engine asks for much stronger evidence before calling a trend.

All numbers come from real INDstocks daily candles of completed days. If they cannot be loaded,
this module scores nothing and the engine works exactly as before (no made-up values).
"""

from __future__ import annotations

import datetime
import math
import threading
import time
from typing import Any, Dict, List, Optional

import requests

from finplus_core.utils.logger import get_finplus_logger

try:
    from config.regime_config import CHOPPINESS_RANGE_LEVEL, DAILY_TREND_MAX_POINTS
except ImportError:  # pragma: no cover - package import path
    from finplus_index_breadth.config.regime_config import CHOPPINESS_RANGE_LEVEL, DAILY_TREND_MAX_POINTS

logger = get_finplus_logger("DailyTrend")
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


def adx_strength(adx: Optional[float]) -> float:
    """AlphaPulse's smooth ADX ramp: 0.35 at ADX 0, full weight from ADX 20."""
    if adx is None:
        return 0.35
    return max(0.35, min(1.0, 0.35 + (adx / 20.0) * 0.65))


def wilder_adx(candles: List[Dict[str, float]], period: int = 14) -> Dict[str, Optional[float]]:
    """Wilder ADX with +DI / -DI. Needs about 2*period+1 candles."""
    if len(candles) < 2 * period + 1:
        return {"adx": None, "plus_di": None, "minus_di": None}
    trs, pdm, mdm = [], [], []
    for prev, cur in zip(candles, candles[1:]):
        up = cur["h"] - prev["h"]
        dn = prev["l"] - cur["l"]
        pdm.append(up if (up > dn and up > 0) else 0.0)
        mdm.append(dn if (dn > up and dn > 0) else 0.0)
        trs.append(max(cur["h"] - cur["l"], abs(cur["h"] - prev["c"]), abs(cur["l"] - prev["c"])))
    atr, sp, sm = sum(trs[:period]), sum(pdm[:period]), sum(mdm[:period])
    dxs = []
    pdi = mdi = 0.0
    for i in range(period, len(trs) + 1):
        if i > period:
            atr = atr - atr / period + trs[i - 1]
            sp = sp - sp / period + pdm[i - 1]
            sm = sm - sm / period + mdm[i - 1]
        pdi = 100.0 * sp / atr if atr else 0.0
        mdi = 100.0 * sm / atr if atr else 0.0
        dxs.append(100.0 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) else 0.0)
    if len(dxs) < period:
        return {"adx": None, "plus_di": pdi, "minus_di": mdi}
    adx = sum(dxs[:period]) / period
    for dx in dxs[period:]:
        adx = (adx * (period - 1) + dx) / period
    return {"adx": adx, "plus_di": pdi, "minus_di": mdi}


def choppiness_index(candles: List[Dict[str, float]], period: int = 10) -> Optional[float]:
    """Choppiness Index over the last `period` daily candles (100 = fully sideways, low = trending)."""
    if len(candles) < period + 1:
        return None
    window = candles[-period:]
    prev_close = candles[-period - 1]["c"]
    tr_sum = 0.0
    for c in window:
        tr_sum += max(c["h"] - c["l"], abs(c["h"] - prev_close), abs(c["l"] - prev_close))
        prev_close = c["c"]
    hi = max(c["h"] for c in window)
    lo = min(c["l"] for c in window)
    if hi <= lo or tr_sum <= 0:
        return None
    return 100.0 * math.log10(tr_sum / (hi - lo)) / math.log10(period)


def daily_bias(candles: List[Dict[str, float]]) -> Dict[str, Any]:
    """AlphaPulse-style daily vote in -1..+1 (positive = up), already scaled by the ADX ramp."""
    if len(candles) < 35:
        return {"bias": None, "votes": {}, "adx": None}
    closes = [c["c"] for c in candles]
    e9, e21 = _ema(closes, 9), _ema(closes, 21)
    macd = [a - b for a, b in zip(_ema(closes, 12), _ema(closes, 26))]
    sig = _ema(macd, 9)
    di = wilder_adx(candles)
    votes = {
        "close_above_ema21": 1 if closes[-1] > e21[-1] else -1,
        "ema9_above_ema21": 1 if e9[-1] > e21[-1] else -1,
        "macd_above_signal": 1 if macd[-1] > sig[-1] else -1,
        "close_above_ema9": 1 if closes[-1] > e9[-1] else -1,
    }
    if di["plus_di"] is not None and di["minus_di"] is not None:
        votes["plus_di_above_minus_di"] = 1 if di["plus_di"] > di["minus_di"] else -1
    raw = sum(votes.values()) / len(votes)
    return {"bias": round(raw * adx_strength(di["adx"]), 3), "votes": votes,
            "adx": round(di["adx"], 1) if di["adx"] is not None else None}


def assess(candles: List[Dict[str, float]]) -> Dict[str, Any]:
    """Daily trend + range verdict from completed daily candles (oldest first)."""
    out: Dict[str, Any] = {"points": 0, "is_range": False, "choppiness": None, "bias": None, "adx": None,
                           "label": "UNAVAILABLE", "days": len(candles)}
    if len(candles) < 15:
        return out
    chop = choppiness_index(candles, 10)
    b = daily_bias(candles)
    out.update(choppiness=round(chop, 1) if chop is not None else None, bias=b["bias"], adx=b["adx"],
               votes=b["votes"])
    out["is_range"] = chop is not None and chop >= CHOPPINESS_RANGE_LEVEL
    if out["is_range"]:
        out["label"] = "SIDEWAYS (range on daily chart)"
        out["points"] = 0
    elif b["bias"] is not None:
        out["points"] = int(round(DAILY_TREND_MAX_POINTS * b["bias"]))
        out["label"] = "UP" if b["bias"] > 0.2 else ("DOWN" if b["bias"] < -0.2 else "MIXED")
    return out


class DailyTrend:
    """Loads Nifty daily candles from INDstocks in the background, once an hour."""

    REFRESH_SECONDS = 3600.0
    RETRY_SECONDS = 300.0
    BASE_URL = "https://api.indstocks.com"

    def __init__(self, auth_client) -> None:
        self.auth_client = auth_client
        self._candles: List[Dict[str, float]] = []
        self._ts = 0.0
        self._last_try = 0.0
        self._busy = False

    def _refresh(self) -> None:
        self._last_try = time.time()
        try:
            headers = self.auth_client.get_auth_headers()
            now = datetime.datetime.now(IST)
            start = now - datetime.timedelta(days=200)
            resp = requests.get(f"{self.BASE_URL}/market/historical/1day", headers=headers, timeout=10,
                                params={"scrip-codes": NIFTY_SCRIP, "start_time": int(start.timestamp() * 1000),
                                        "end_time": int(now.timestamp() * 1000)})
            if resp.status_code != 200:
                logger.warning("Nifty daily candles: broker returned HTTP %s", resp.status_code)
                return
            rows = ((resp.json() or {}).get("data") or {}).get(NIFTY_SCRIP, {}).get("candles") or []
            today = now.date()
            candles = []
            for c in rows:
                ts = float(c["ts"])
                day = datetime.datetime.fromtimestamp(ts / 1000.0 if ts > 1e11 else ts, IST).date()
                if day >= today:
                    continue  # only completed days; today's bar is still forming
                candles.append({"ts": ts, "o": float(c["o"]), "h": float(c["h"]), "l": float(c["l"]),
                                "c": float(c["c"])})
            if candles:
                self._candles = sorted(candles, key=lambda x: x["ts"])
                self._ts = time.time()
        except Exception as exc:
            logger.warning("Nifty daily candles failed: %s", exc)

    def trading_days(self) -> List[str]:
        """Dates of the completed Nifty daily candles already loaded (the real trading days)."""
        return [datetime.datetime.fromtimestamp(c["ts"] / 1000.0 if c["ts"] > 1e11 else c["ts"], IST).date().isoformat()
                for c in self._candles]

    def evaluate(self) -> Dict[str, Any]:
        now = time.time()
        stale = now - self._ts >= self.REFRESH_SECONDS or not self._candles
        if stale and not self._busy and now - self._last_try >= (self.RETRY_SECONDS if self._last_try else 0):
            self._busy = True

            def run() -> None:
                try:
                    self._refresh()
                finally:
                    self._busy = False

            threading.Thread(target=run, daemon=True).start()
        if not self._candles:
            return {"points": 0, "is_range": False, "label": "LOADING" if not self._last_try else "UNAVAILABLE"}
        return assess(self._candles)
