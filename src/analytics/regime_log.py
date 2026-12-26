"""
FinPlus+ Breadth - regime score log and scorecard.

Every 5 minutes during market hours the trend score, regime and Nifty spot are saved. The scorecard
compares each saved score with where Nifty was ~30 minutes later, so thresholds can be tuned from
real outcomes instead of guesses. Stored in SQLite at data/regime_log.db (REGIME_LOG_PATH to change).
"""

from __future__ import annotations

import datetime
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
UP = ("UPTREND", "STRONG_UPTREND")
DOWN = ("DOWNTREND", "STRONG_DOWNTREND")
FLAT_MOVE_PCT = 0.15  # a "choppy" call is right when Nifty moves less than this in 30 minutes


class RegimeLog:
    EVERY_SECONDS = 300

    def __init__(self, path: Optional[str] = None) -> None:
        default = Path(__file__).resolve().parent.parent.parent / "data" / "regime_log.db"
        self.path = Path(path or os.getenv("REGIME_LOG_PATH", default))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._last = 0.0
        self.breadth_history = None   # set by the scheduler; display-only 10-day row
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS regime_log (ts REAL PRIMARY KEY, day TEXT, score INTEGER, "
                      "regime TEXT, nifty REAL)")

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.path), timeout=5)

    def record(self, result: Dict[str, Any], now: Optional[datetime.datetime] = None) -> bool:
        now = now or datetime.datetime.now(IST)
        ts = now.timestamp()
        if ts - self._last < self.EVERY_SECONDS:
            return False
        if (result or {}).get("data_status") in ("MARKET_CLOSED", "STALE") or result.get("regime") == "UNKNOWN":
            return False
        spot = (result.get("metrics") or {}).get("nifty_spot")
        if not spot:
            return False
        m = result.get("metrics") or {}
        if (m.get("broad_market_advances") or 0) + (m.get("broad_market_declines") or 0) < 1500:
            return False   # 500-stock fallback reading (e.g. just after a restart): not the real exchange breadth
        with self._lock, self._conn() as c:
            c.execute("INSERT OR REPLACE INTO regime_log VALUES (?, ?, ?, ?, ?)",
                      (ts, now.date().isoformat(), int((result.get("trend") or {}).get("score") or 0),
                       result.get("regime"), float(spot)))
        self._last = ts
        if self.breadth_history is not None:
            self.breadth_history.add(now, m.get("broad_market_advances"), m.get("broad_market_declines"))
        self._push_to_archive({"ts": now.isoformat(timespec="seconds"),
                               "score": int((result.get("trend") or {}).get("score") or 0),
                               "regime": result.get("regime"), "nifty": float(spot),
                               "adv": (result.get("metrics") or {}).get("broad_market_advances"),
                               "dec": (result.get("metrics") or {}).get("broad_market_declines")})
        return True

    def restore_from_journal(self, days: int = 30) -> int:
        """Refills the log from the Journal's permanent copy (Render's disk is wiped on every restart)."""
        import requests
        url = os.getenv("JOURNAL_URL", "https://finplus-trading-journal.onrender.com").rstrip("/") + "/api/archive/regime"
        rows = requests.get(url, params={"days": days}, timeout=60).json()
        if self.breadth_history is not None:
            self.breadth_history.add_rows(rows)   # same download, no extra traffic
        added = 0
        with self._lock, self._conn() as c:
            for x in rows:
                try:
                    if (x.get("adv") or 0) + (x.get("dec") or 0) < 1500 or not x.get("nifty") or not x.get("regime"):
                        continue
                    t = datetime.datetime.fromisoformat(x["ts"])
                    ts = t.timestamp()
                    if c.execute("SELECT 1 FROM regime_log WHERE ts BETWEEN ? AND ?", (ts - 60, ts + 60)).fetchone():
                        continue
                    c.execute("INSERT OR IGNORE INTO regime_log VALUES (?, ?, ?, ?, ?)",
                              (ts, t.astimezone(IST).date().isoformat(), int(x.get("score") or 0), x["regime"], float(x["nifty"])))
                    added += 1
                except (KeyError, TypeError, ValueError, AttributeError):
                    continue
        return added

    def restore_in_background(self) -> None:
        """Three tries (the Journal may still be waking up); never blocks or breaks the live cycle."""
        if not os.getenv("RENDER"):
            return

        def run() -> None:
            import time
            for wait in (0, 60, 180):
                time.sleep(wait)
                try:
                    if self.restore_from_journal():
                        return
                except Exception:
                    pass

        threading.Thread(target=run, daemon=True).start()

    def count_today(self) -> int:
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM regime_log WHERE day = ?",
                             (datetime.datetime.now(IST).date().isoformat(),)).fetchone()[0]

    @staticmethod
    def _push_to_archive(item: Dict[str, Any]) -> None:
        """Keeps a permanent copy in the Journal's database (Render's disk is wiped on every restart)."""
        key = os.getenv("ADMIN_TOKEN", "").strip()
        if not key or not (os.getenv("RENDER") or os.getenv("REGIME_ARCHIVE_PUSH") == "1"):
            return

        def send() -> None:
            import requests
            url = os.getenv("JOURNAL_URL", "https://finplus-trading-journal.onrender.com").rstrip("/") + "/api/archive/regime"
            for wait in (0, 10, 30):
                if wait:
                    import time
                    time.sleep(wait)
                try:
                    r = requests.post(url, json={"items": [item]}, headers={"Authorization": f"Bearer {key}"}, timeout=30)
                    if r.status_code == 200:
                        return
                except Exception:
                    pass

        threading.Thread(target=send, daemon=True).start()

    def scorecard(self, days: int = 30) -> Dict[str, Any]:
        since = (datetime.datetime.now(IST) - datetime.timedelta(days=days)).timestamp()
        with self._conn() as c:
            rows = c.execute("SELECT ts, day, score, regime, nifty FROM regime_log WHERE ts >= ? ORDER BY ts",
                             (since,)).fetchall()
        stats: Dict[str, Dict[str, Any]] = {}
        j = 0
        for i, (ts, day, score, regime, spot) in enumerate(rows):
            later = None
            for k in range(max(j, i + 1), len(rows)):
                dt = rows[k][0] - ts
                if rows[k][1] != day or dt > 35 * 60:
                    break
                if dt >= 27 * 60:
                    later = rows[k]
                    break
            if not later:
                continue
            move = 100.0 * (later[4] - spot) / spot
            right = (move > 0) if regime in UP else ((move < 0) if regime in DOWN else abs(move) < FLAT_MOVE_PCT)
            s = stats.setdefault(regime, {"regime": regime, "calls": 0, "right": 0, "sum_move": 0.0})
            s["calls"] += 1
            s["right"] += 1 if right else 0
            s["sum_move"] += move
        out: List[Dict[str, Any]] = []
        for s in stats.values():
            out.append({"regime": s["regime"], "calls": s["calls"],
                        "right_pct": round(100.0 * s["right"] / s["calls"], 1),
                        "avg_nifty_move_30m_pct": round(s["sum_move"] / s["calls"], 3)})
        out.sort(key=lambda x: x["regime"])
        return {"days": days, "samples": len(rows), "by_regime": out,
                "note": "right_pct: uptrend = Nifty higher 30 min later, downtrend = lower, choppy = moved < 0.15%"}
