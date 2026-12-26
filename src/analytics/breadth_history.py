"""
Crestora Breadth - share of NSE stocks rising over the last 10 trading days. DISPLAY ONLY.

Uses the all-NSE advance/decline counts this app already saves every 5 minutes (kept in the Journal).
A day's closing count is its last saved reading, taken at 15:15 or later. A trading day without a
believable closing count stays a gap (NO DATA): it is never filled in or estimated.
Nothing here feeds the trend score, the regime or any signal.
"""

from __future__ import annotations

import datetime
import threading
from typing import Any, Dict, Iterable, List, Optional

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
WINDOW_DAYS = 10
COMPARE_DAYS = 5          # "stronger / weaker than 5 trading days ago"
MIN_DAYS = 8              # with fewer counted days the 10-day figure is NO DATA
MIN_STOCKS = 1500         # a smaller count is not the whole exchange
CLOSING_FROM = datetime.time(15, 15)
FROZEN_READINGS = 6       # the same count 6 readings (30 min) in a row = a stuck feed, e.g. 4 Dec 2026
SAME_WITHIN = 1.0         # percentage points


class BreadthHistory:
    def __init__(self) -> None:
        self._days: Dict[str, Dict[str, tuple]] = {}   # day -> {"HH:MM:SS": (advances, declines)}
        self._lock = threading.Lock()

    def add(self, when: datetime.datetime, adv: Any, dec: Any) -> None:
        try:
            adv, dec = int(adv), int(dec)
        except (TypeError, ValueError):
            return
        t = when.astimezone(IST)
        if adv < 0 or dec < 0 or adv + dec < MIN_STOCKS:
            return
        with self._lock:
            self._days.setdefault(t.date().isoformat(), {})[t.strftime("%H:%M:%S")] = (adv, dec)
            for old in sorted(self._days)[:-40]:
                del self._days[old]

    def add_rows(self, rows: Iterable[Dict[str, Any]]) -> None:
        for x in rows or []:
            try:
                self.add(datetime.datetime.fromisoformat(x["ts"]), x.get("adv"), x.get("dec"))
            except (KeyError, TypeError, ValueError, AttributeError):
                continue

    @staticmethod
    def _closing(readings: Dict[str, tuple]) -> Dict[str, Any]:
        times = sorted(readings)
        if not times or times[-1] < CLOSING_FROM.strftime("%H:%M:%S"):
            return {"reason": "no count saved at the close"}
        last = [readings[t] for t in times[-FROZEN_READINGS:]]
        if len(last) == FROZEN_READINGS and len(set(last)) == 1:
            return {"reason": "saved count was stuck"}
        adv, dec = last[-1]
        return {"advances": adv, "declines": dec, "at": times[-1][:5],
                "rising_pct": round(100.0 * adv / (adv + dec), 1)}

    @staticmethod
    def _window(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
        good = [r for r in rows if r.get("advances") is not None]
        out: Dict[str, Any] = {"days_counted": len(good), "rising_pct": None, "ratio": None}
        if len(rows) == WINDOW_DAYS and len(good) >= MIN_DAYS:
            adv, dec = sum(r["advances"] for r in good), sum(r["declines"] for r in good)
            out.update(rising_pct=round(100.0 * adv / (adv + dec), 1), ratio=round(adv / max(dec, 1), 2))
        return out

    def summary(self, nifty_days: Optional[Iterable[str]] = None,
                now: Optional[datetime.datetime] = None) -> Dict[str, Any]:
        """nifty_days: dates of Nifty's completed daily candles = the real trading days (shows gaps, skips holidays)."""
        now = (now or datetime.datetime.now(IST)).astimezone(IST)
        today = now.date().isoformat()
        with self._lock:
            saved = {d: dict(r) for d, r in self._days.items()}
        candle_days = sorted(set(nifty_days or []))
        newest = candle_days[-1] if candle_days else ""
        # Up to the newest candle the candles decide; after it, the days this app itself saved
        days = {d for d in candle_days} | {d for d in saved if d > newest}
        done = sorted(d for d in days if d < today or (d == today and now.time() > datetime.time(15, 30)))
        rows = [dict(day=d, **self._closing(saved.get(d, {}))) for d in done[-(WINDOW_DAYS + COMPARE_DAYS):]]
        cur, before = self._window(rows[-WINDOW_DAYS:]), self._window(rows[-WINDOW_DAYS - COMPARE_DAYS:-COMPARE_DAYS])
        change = None
        if cur["rising_pct"] is not None and before["rising_pct"] is not None:
            diff = cur["rising_pct"] - before["rising_pct"]
            change = "SAME" if abs(diff) < SAME_WITHIN else ("STRONGER" if diff > 0 else "WEAKER")
        return {
            "window_days": WINDOW_DAYS, **cur, "before_rising_pct": before["rising_pct"], "change": change,
            "days": rows[-WINDOW_DAYS:], "as_of_day": rows[-1]["day"] if rows else None,
            "as_of_time": rows[-1].get("at") if rows else None,
            "source": "This app's own all-NSE counts, last reading of each day", "used_in_score": False,
        }
