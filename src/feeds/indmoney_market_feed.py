"""
FinPlus+ INDmoney Live Market Feed
=================================
Module: finplus_index_breadth.feeds.indmoney_market_feed
Author: FinPlus+ Enterprise Infrastructure
Standard: ISO-8601, Zero Fabricated Data

Fetches real-time market quotes in batches from INDstocks API for Nifty 50 and Sensex 30 constituents.
"""

from __future__ import annotations

import datetime
from http.cookiejar import DefaultCookiePolicy
import json
from pathlib import Path
import threading
import time
from typing import Any, Dict, List, Optional

import requests

from finplus_core.auth import INDMoneyAuthClient
from finplus_core.utils.logger import get_finplus_logger

logger = get_finplus_logger("INDMoneyMarketFeed")

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

# One kept-open connection for all broker calls. Opening a new one per call sent ~600 extra bytes each time,
# which adds up on Render's 5 GB/month outbound limit. Broker cookies are not stored (never were).
_PLAIN_GET = requests.get
_broker_session = requests.Session()
_broker_session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))


def broker_get(url: str, **kwargs: Any) -> requests.Response:
    """requests.get over the kept-open broker connection. One retry if that connection had gone dead."""
    if requests.get is not _PLAIN_GET:  # replaced (offline tests): use the replacement
        return requests.get(url, **kwargs)
    try:
        return _broker_session.get(url, **kwargs)
    except requests.Timeout:
        raise
    except requests.ConnectionError:
        return _broker_session.get(url, **kwargs)


class INDMoneyMarketFeed:
    """Manages real-time batch quote retrieval for Nifty 50 and Sensex 30."""

    BASE_URL = "https://api.indstocks.com"
    QUOTES_ENDPOINT = "/market/quotes/full"
    BATCH_CHUNK_SIZE = 15
    CACHE_TTL_SECONDS = 30.0
    MAX_QUOTE_AGE_SECONDS = 180.0      # a last good quote may bridge a short broker refusal, never longer
    RATE_LIMIT_COOLDOWN_SECONDS = 30.0  # after HTTP 429 (too many requests)
    RATE_LIMIT_RETRIES = 2              # quick re-asks after a 429 before the cooldown starts

    def __init__(
        self,
        auth_client: Optional[INDMoneyAuthClient] = None,
        config_dir: Optional[Path] = None,
    ) -> None:
        self.auth_client = auth_client or INDMoneyAuthClient()
        if config_dir:
            self.config_dir = Path(config_dir)
        else:
            # Dynamically locate the config directory relative to repository root
            self.config_dir = Path(__file__).resolve().parent.parent.parent / "config"
        self.nifty_map = self._load_json(self.config_dir / "nifty50_scrip_map.json")
        self.sensex_map = self._load_json(self.config_dir / "sensex30_scrip_map.json")
        self._quote_cache: Dict[str, Dict[str, Any]] = {}
        self._quote_ts: Dict[str, float] = {}  # when each stock's quote was fetched
        self._broker_cooldown_until: float = 0.0

    def _load_json(self, path: Path) -> Dict[str, Any]:
        """Safely loads a JSON configuration mapping."""
        if not path.exists():
            logger.warning("Scrip mapping file %s not found.", path)
            return {}
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _fetch_quote_chunk(self, scrip_codes: List[str]) -> Dict[str, Any]:
        """Fetches a single chunk of scrip codes from INDstocks with cooldown on rate limit."""
        if not scrip_codes:
            return {}

        now = time.time()
        if now < self._broker_cooldown_until:
            return {}

        try:
            headers = self.auth_client.get_auth_headers()
        except Exception as e:
            logger.warning("Failed to obtain INDstocks auth headers (%s). Cooling down for 120s.", e)
            self._broker_cooldown_until = now + 120.0
            return {}

        joined = ",".join(scrip_codes)
        url = f"{self.BASE_URL}{self.QUOTES_ENDPOINT}?scrip-codes={joined}"
        
        try:
            resp = broker_get(url, headers=headers, timeout=3.0)
            if resp.status_code in (401, 403):
                logger.warning("INDstocks quote returned HTTP %s. Refreshing token and retrying once...", resp.status_code)
                try:
                    self.auth_client.access_token = None
                    if hasattr(self.auth_client, "force_refresh_token"):
                        self.auth_client.force_refresh_token()
                    else:
                        self.auth_client.get_valid_token(auto_refresh=True)
                    headers = self.auth_client.get_auth_headers()
                    resp = broker_get(url, headers=headers, timeout=3.0)
                except Exception as ref_err:
                    logger.warning("Token refresh on HTTP %s failed (%s). Setting 120s cooldown.", resp.status_code, ref_err)
                    self._broker_cooldown_until = now + 120.0
                    return {}

            # The broker allows 5 quote requests a second for the whole app, and the all-NSE count spends most
            # of that just before this. A "too many" (429) here usually clears in a second: wait and ask again
            # (twice at most) before pausing. Pausing at once dropped the last 20 Nifty stocks every cycle.
            for _ in range(self.RATE_LIMIT_RETRIES):
                if resp.status_code != 429:
                    break
                time.sleep(1.2)
                resp = broker_get(url, headers=headers, timeout=3.0)

            if resp.status_code == 200:
                payload = resp.json()
                return payload.get("data", {})
            elif resp.status_code == 429:
                logger.warning("INDstocks quote returned HTTP 429. Pausing %.0fs.", self.RATE_LIMIT_COOLDOWN_SECONDS)
                self._broker_cooldown_until = now + self.RATE_LIMIT_COOLDOWN_SECONDS
                return {}
            elif resp.status_code in (401, 403):
                logger.warning(
                    "INDstocks quote returned HTTP %s. Setting 120s cooldown.",
                    resp.status_code
                )
                self._broker_cooldown_until = now + 120.0
                return {}
            else:
                logger.warning("Batch quotes chunk returned HTTP %s: %s", resp.status_code, resp.text[:120])
                return {}
        except Exception as exc:
            logger.error("Failed to fetch quote chunk: %s", exc)
            return {}
        return {}

    VWAP_REFRESH_SECONDS = 300.0
    _vwap_cache: Dict[str, float] = {}
    _vwap_ts: float = 0.0
    _vwap_day: str = ""

    @staticmethod
    def _candles_possible(now: Optional[datetime.datetime] = None) -> bool:
        """Today's candles exist only on weekdays from 09:16 IST; asking earlier just burns the broker's limit."""
        now = now or datetime.datetime.now(tz=IST)
        return now.weekday() < 5 and now.time() >= datetime.time(9, 16)

    def refresh_vwaps(self, scrips: List[str]) -> None:
        """Real day VWAP per stock from today's 5-minute broker candles: sum(typical x volume) / sum(volume).
        The quote API has no VWAP field. Refreshed every 5 minutes, 5 stocks per call."""
        now = time.time()
        if now - INDMoneyMarketFeed._vwap_ts < self.VWAP_REFRESH_SECONDS and INDMoneyMarketFeed._vwap_cache:
            return
        try:
            headers = self.auth_client.get_auth_headers()
        except Exception:
            return
        ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
        day_start = datetime.datetime.now(ist).replace(hour=9, minute=15, second=0, microsecond=0)
        params_base = {"start_time": int(day_start.timestamp() * 1000), "end_time": int(now * 1000)}
        fresh: Dict[str, float] = {}
        for i in range(0, len(scrips), 5):
            chunk = scrips[i:i + 5]
            try:
                resp = broker_get(f"{self.BASE_URL}/market/historical/5minute", headers=headers,
                                  params=dict(params_base, **{"scrip-codes": ",".join(chunk)}), timeout=8)
            except requests.RequestException:
                continue
            if resp.status_code == 429:
                logger.warning("VWAP refresh stopped early: broker says too many requests")
                break
            if resp.status_code != 200:
                continue
            data = (resp.json() or {}).get("data") or {}
            for code in chunk:
                pv = vol = 0.0
                for c in (data.get(code) or {}).get("candles") or []:
                    v = float(c.get("v") or 0)
                    pv += (float(c["h"]) + float(c["l"]) + float(c["c"])) / 3.0 * v
                    vol += v
                if vol > 0:
                    fresh[code] = round(pv / vol, 2)
            time.sleep(0.3)
        if fresh:
            # A partly failed refresh keeps the other stocks' earlier VWAP from the same day
            day = day_start.date().isoformat()
            old = INDMoneyMarketFeed._vwap_cache if INDMoneyMarketFeed._vwap_day == day else {}
            INDMoneyMarketFeed._vwap_cache = {**old, **fresh}
            INDMoneyMarketFeed._vwap_day = day
            INDMoneyMarketFeed._vwap_ts = now
            logger.info("Real VWAP refreshed for %d stocks", len(fresh))

    def fetch_index_quotes(self, index_name: str = "NIFTY") -> List[Dict[str, Any]]:
        """
        Fetches live quotes for all constituents in the specified index ('NIFTY' or 'SENSEX').
        Reuses cached quotes across indices within CACHE_TTL_SECONDS to avoid rate limits.
        Returns list of constituent dictionaries with live price, day VWAP, and weight.
        """
        target_map = self.nifty_map if index_name.upper() == "NIFTY" else self.sensex_map
        if not target_map:
            logger.error("No constituent mapping available for index: %s", index_name)
            return []

        scrip_to_sym = {v["scrip_code"]: (k, v["weight"]) for k, v in target_map.items()}
        all_scrips = list(scrip_to_sym.keys())

        now = time.time()
        # Each stock's quote has its own age. (One shared timestamp was renewed by every attempt, even a
        # failed one, so a single missing stock froze all the other prices.)
        needed_scrips = [c for c in all_scrips if now - self._quote_ts.get(c, 0.0) > self.CACHE_TTL_SECONDS]

        for i in range(0, len(needed_scrips), self.BATCH_CHUNK_SIZE):
            chunk_data = self._fetch_quote_chunk(needed_scrips[i : i + self.BATCH_CHUNK_SIZE])
            got_at = time.time()
            for code, quote in (chunk_data or {}).items():
                if quote:
                    self._quote_cache[code] = quote
                    self._quote_ts[code] = got_at
            # Polite pacing between chunks to prevent burst rate limiting
            if i + self.BATCH_CHUNK_SIZE < len(needed_scrips):
                time.sleep(0.25)  # at most 4 requests a second (the broker allows 5 for the whole app)

        # Too old to trust: leave the stock out instead of showing a frozen price
        for code in all_scrips:
            if code in self._quote_cache and time.time() - self._quote_ts.get(code, 0.0) > self.MAX_QUOTE_AGE_SECONDS:
                self._quote_cache.pop(code, None)

        try:
            # VWAP needs ~10 broker calls every 5 minutes: do it in the background, never inside the 5-second cycle
            _scr = sorted(set(v["scrip_code"] for m in (self.nifty_map, self.sensex_map) for v in m.values()))
            _now = time.time()
            if self._candles_possible() and not getattr(INDMoneyMarketFeed, "_vwap_running", False) \
                    and _now - getattr(INDMoneyMarketFeed, "_vwap_try_ts", 0.0) >= 60.0 and (
                    _now - INDMoneyMarketFeed._vwap_ts >= self.VWAP_REFRESH_SECONDS or not INDMoneyMarketFeed._vwap_cache):
                INDMoneyMarketFeed._vwap_running = True
                INDMoneyMarketFeed._vwap_try_ts = _now
                def _bg(sc=_scr):
                    try:
                        self.refresh_vwaps(sc)
                    finally:
                        INDMoneyMarketFeed._vwap_running = False
                threading.Thread(target=_bg, daemon=True).start()
        except Exception as e:
            logger.warning("VWAP refresh failed: %s", type(e).__name__)

        results: List[Dict[str, Any]] = []
        for scrip_code, (symbol, weight) in scrip_to_sym.items():
            q = self._quote_cache.get(scrip_code, {})
            if not q:
                continue

            live_price = float(q.get("live_price", 0.0))
            day_high = float(q.get("day_high", live_price))
            day_low = float(q.get("day_low", live_price))
            day_open = float(q.get("day_open", live_price))
            prev_close = float(q.get("prev_close", live_price))
            volume = int(q.get("volume", 0))
            change_pct = float(q.get("day_change_percentage", 0.0))

            # Real day VWAP from today's 5-minute candles; only if unavailable, the day's typical price
            day_vwap = INDMoneyMarketFeed._vwap_cache.get(scrip_code) or round((day_high + day_low + live_price) / 3.0, 2)
            is_above_vwap = live_price >= day_vwap

            results.append({
                "symbol": symbol,
                "scrip_code": scrip_code,
                "weight": weight,
                "live_price": live_price,
                "day_vwap": day_vwap,
                "vwap_is_estimate": not INDMoneyMarketFeed._vwap_cache.get(scrip_code),
                "day_high": day_high,
                "day_low": day_low,
                "day_open": day_open,
                "prev_close": prev_close,
                "volume": volume,
                "change_pct": change_pct,
                "is_above_vwap": is_above_vwap,
                "spread_from_vwap_pct": round(((live_price - day_vwap) / day_vwap) * 100, 2) if day_vwap > 0 else 0.0,
            })

        logger.info(
            "Fetched %d / %d valid constituent quotes for %s (Cache: %s)",
            len(results),
            len(target_map),
            index_name,
            "HIT (0 network calls)" if not needed_scrips else f"FETCHED {len(needed_scrips)} scrips",
        )
        return results

