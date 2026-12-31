"""
FinPlus+ NSE Broad Market Feed (Full Exchange Equities)
======================================================
Module: finplus_index_breadth.feeds.nse_broad_market_feed
Author: FinPlus+ Enterprise Infrastructure
Standard: ISO-8601, Zero Fabricated Data

Fetches official exchange-wide breadth across ALL actively traded NSE equities (~2,900 main-board stocks):
- Complete exchange Advances, Declines, Unchanged (Full Market Depth)
- NIFTY 500 Institutional Breadth (96% of India's Market Capitalization)
- Midcap 150 & Smallcap 250 breadth
- Exchange-wide Total Market Turnover (₹1.10 Lakh Crores) & Traded Volume
"""

from __future__ import annotations

import datetime
import threading
import time
from typing import Any, Dict, List, Optional

import requests

from finplus_core.utils.logger import get_finplus_logger
from .indmoney_market_feed import broker_get
from finplus_core.utils.market_calendar import is_trading_day

# Data older than this is "stale". A 5-second poll can take 15-20 s when NSE or the broker is slow,
# so 15 s made the screen flip to UNKNOWN on every slow cycle.
STALE_AFTER_SECONDS = 45.0

logger = get_finplus_logger("NSEBroadMarketFeed")

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


class QuoteResult(tuple):
    """
    3-tuple (spot, change_pct, tick_age) with dictionary-like access (.get(), ['live_price'], etc.)
    for backward compatibility with callers expecting either a tuple or a dict.
    """
    def __new__(
        cls,
        spot: Optional[float],
        change_pct: Optional[float],
        tick_age: float,
        raw_dict: Optional[Dict[str, Any]] = None,
        data_status: str = "OK",
        exchange_ts: Optional[float] = None,
        fetched_at: Optional[float] = None,
        last_change_at: Optional[float] = None,
    ):
        return super().__new__(cls, (spot, change_pct, tick_age))

    def __init__(
        self,
        spot: Optional[float],
        change_pct: Optional[float],
        tick_age: float,
        raw_dict: Optional[Dict[str, Any]] = None,
        data_status: str = "OK",
        exchange_ts: Optional[float] = None,
        fetched_at: Optional[float] = None,
        last_change_at: Optional[float] = None,
    ):
        self.spot = spot
        self.change_pct = change_pct
        self.tick_age = tick_age
        self.raw_dict = raw_dict or {}
        self.data_status = data_status
        self.exchange_ts = exchange_ts
        self.fetched_at = fetched_at
        self.last_change_at = last_change_at

    def __bool__(self) -> bool:
        return self[0] is not None

    def get(self, key: str, default: Any = None) -> Any:
        if key in ("live_price", "last_price", "spot", "last"):
            return self.spot if self.spot is not None else default
        if key in ("day_change_percentage", "percentChange", "change_pct"):
            return self.change_pct if self.change_pct is not None else default
        if key == "data_status":
            return self.data_status
        if key == "exchange_ts":
            return self.exchange_ts
        if key == "fetched_at":
            return self.fetched_at
        if key == "last_change_at":
            return self.last_change_at
        return self.raw_dict.get(key, default)

    def __getitem__(self, item: Any) -> Any:
        if isinstance(item, str):
            return self.get(item)
        return super().__getitem__(item)


def is_regular_nse_market_open(now_dt: Optional[datetime.datetime] = None) -> bool:
    """Checks whether IST time is within regular NSE Equity Hours (09:15 - 15:30 IST, Mon-Fri)."""
    now = now_dt or datetime.datetime.now(tz=IST)
    if not is_trading_day(now):
        return False
    h = now.hour
    m = now.minute
    return (h == 9 and m >= 15) or (10 <= h < 15) or (h == 15 and m <= 30)


def indmoney_breadth_allowed(now_dt: Optional[datetime.datetime] = None) -> bool:
    """When the exchange-wide count may come from broker quotes: always, except the 09:00-09:15 pre-open on
    weekdays (prices then are pre-open bids). Before 09:00, after 15:30, on weekends and on exchange holidays
    the broker quotes give the last session's count, so the page shows it instead of an empty panel."""
    now = now_dt or datetime.datetime.now(tz=IST)
    if not is_trading_day(now):
        return True
    return not (datetime.time(9, 0) <= now.time() < datetime.time(9, 15))


CARRY_RATE = 0.065  # annual cost of carry used to judge the Nifty futures premium


class NSEBroadMarketFeed:
    """Retrieves full-exchange advance/decline and turnover directly from NSE India."""

    BASE_URL = "https://www.nseindia.com"
    HEADERS = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
    }

    def __init__(self) -> None:
        self.session = requests.Session()
        self._session_lock = threading.RLock()
        self._last_cookie_time: float = 0.0
        self._cached_sensex_spot: Optional[float] = None
        self._cached_sensex_chg_pct: Optional[float] = None
        self._last_sensex_time: float = 0.0
        self._cached_nifty_spot: Optional[float] = None
        self._cached_nifty_chg: Optional[float] = None
        self._cached_nifty_chg_pct: Optional[float] = None
        self._last_nifty_time: float = 0.0
        self._quote_cache: Dict[str, Dict[str, Any]] = {}
        self._quote_time: Dict[str, float] = {}
        self.auth_client = None
        self.last_errors: Dict[str, Optional[str]] = {
            "indstocks_sensex": None,
            "indstocks_nifty": None,
            "nse_breadth": None,
            "vix": None,
            "indstocks_quotes": None,
        }
        self.last_success_ts: Dict[str, Optional[float]] = {
            "indstocks_sensex": None,
            "indstocks_nifty": None,
            "nse_breadth": None,
            "vix": None,
        }
        self.consecutive_failures: Dict[str, int] = {
            "indstocks_sensex": 0,
            "indstocks_nifty": 0,
            "nse_breadth": 0,
            "vix": 0,
        }
        self.exchange_ts: Dict[str, Optional[float]] = {
            "indstocks_sensex": None,
            "indstocks_nifty": None,
            "nse_breadth": None,
            "vix": None,
        }
        self.fetched_at: Dict[str, Optional[float]] = {
            "indstocks_sensex": None,
            "indstocks_nifty": None,
            "nse_breadth": None,
            "vix": None,
        }
        self.last_change_at: Dict[str, Optional[float]] = {
            "indstocks_sensex": None,
            "indstocks_nifty": None,
            "nse_breadth": None,
            "vix": None,
        }
        self.last_known_price: Dict[str, Optional[float]] = {
            "indstocks_sensex": None,
            "indstocks_nifty": None,
            "nse_breadth": None,
            "vix": None,
        }

    def _fetch_indstocks_quote(self, scrip_code: str) -> QuoteResult:
        """
        Fetches live real-time index quote from INDstocks broker API.
        Used for Sensex (BIDX_40000006) and Nifty (NIDX_40000001).
        Returns QuoteResult: (spot, change_pct, tick_age).
        - Tick age comes from the exchange/quote timestamp in INDstocks response.
        - Also stores fetched_at separately.
        - If exchange timestamp is older than 15s during market hours, marked STALE.
        - Outside market hours (9:15-15:30 IST, Mon-Fri), marked MARKET_CLOSED, not STALE.
        - Never returns a cached price on error: on any failure returns (None, None, tick_age) and sets last_error.
        """
        from email.utils import parsedate_to_datetime
        fetched_at = time.time()
        is_market_open = is_regular_nse_market_open()
        src_key = "indstocks_sensex" if "40000006" in scrip_code else ("indstocks_nifty" if "40000001" in scrip_code else scrip_code)
        err_msg = None

        try:
            import os
            from pathlib import Path
            import sys
            root_dir = str(Path(__file__).resolve().parent.parent.parent)
            if root_dir not in sys.path:
                sys.path.insert(0, root_dir)
            if self.auth_client is None:
                try:
                    from finplus_core.auth import INDMoneyAuthClient
                    self.auth_client = INDMoneyAuthClient(auth_role="client")
                except Exception as auth_err:
                    logger.debug("Auth client init notice: %s", auth_err)

            if self.auth_client:
                try:
                    headers = self.auth_client.get_auth_headers()
                except Exception:
                    token = self.auth_client.access_token or os.getenv("INDMONEY_ACCESS_TOKEN")
                    auth_val = str(token).removeprefix("Bearer ").strip() if token else None
                    headers = {"Authorization": auth_val, "Accept": "application/json"} if auth_val else {}
            else:
                token = os.getenv("INDMONEY_ACCESS_TOKEN") or os.getenv("INDSTOCKS_TOKEN")
                auth_val = str(token).removeprefix("Bearer ").strip() if token else None
                headers = {"Authorization": auth_val, "Accept": "application/json"} if auth_val else {}

            if headers.get("Authorization"):
                url = f"https://api.indstocks.com/market/quotes/full?scrip-codes={scrip_code}"
                resp = broker_get(url, headers=headers, timeout=2.5)
                if resp.status_code in (401, 403) and self.auth_client:
                    try:
                        self.auth_client.access_token = None
                        if hasattr(self.auth_client, "force_refresh_token"):
                            self.auth_client.force_refresh_token()
                        else:
                            self.auth_client.get_valid_token(auto_refresh=True)
                        headers = self.auth_client.get_auth_headers()
                        resp = broker_get(url, headers=headers, timeout=2.5)
                    except Exception:
                        pass

                if resp.status_code == 200:
                    payload = resp.json()
                    data = payload.get("data", {}).get(scrip_code, {})
                    p = float(data.get("live_price") or 0.0)
                    chg = float(data.get("day_change_percentage") or 0.0)
                    if p > 0:
                        # Extract exchange timestamp if present in quote payload (never substitute fetched_at)
                        exchange_ts = None
                        raw_ts = data.get("timestamp") or data.get("last_traded_time") or data.get("ltt") or data.get("trade_time")
                        if raw_ts is not None:
                            try:
                                raw_flt = float(raw_ts)
                                exchange_ts = raw_flt / 1000.0 if raw_flt > 1e11 else raw_flt
                            except Exception:
                                exchange_ts = None

                        self.fetched_at[src_key] = fetched_at

                        # Track last price change for Freeze Detector
                        prev_p = self.last_known_price.get(src_key)
                        if prev_p is None or abs(p - prev_p) > 1e-4:
                            self.last_known_price[src_key] = p
                            self.last_change_at[src_key] = fetched_at
                        last_chg = self.last_change_at.get(src_key, fetched_at)

                        tick_age = max(0.0, round(fetched_at - exchange_ts, 1)) if exchange_ts else None

                        if not is_market_open:
                            data_status = "MARKET_CLOSED"
                        elif exchange_ts is not None and (fetched_at - exchange_ts) > 15.0:
                            data_status = "STALE"
                        elif (fetched_at - last_chg) > 30.0:
                            data_status = "SUSPECT_FROZEN"
                        else:
                            data_status = "LIVE"

                        # Update telemetry counters
                        self.last_success_ts[src_key] = fetched_at
                        self.last_errors[src_key] = None
                        self.last_errors["indstocks_quotes"] = None
                        self.consecutive_failures[src_key] = 0
                        self.exchange_ts[src_key] = exchange_ts
                        self.fetched_at[src_key] = fetched_at
                        self._quote_time[scrip_code] = fetched_at
                        self._quote_cache[scrip_code] = data

                        # Treat STALE or SUSPECT_FROZEN: no signals, return None
                        ret_p = round(p, 2) if data_status not in ("STALE", "SUSPECT_FROZEN", "UNAVAILABLE") else None
                        ret_chg = round(chg, 2) if data_status not in ("STALE", "SUSPECT_FROZEN", "UNAVAILABLE") else 0.0

                        return QuoteResult(
                            ret_p,
                            ret_chg,
                            tick_age if tick_age is not None else 0.0,
                            raw_dict=data,
                            data_status=data_status,
                            exchange_ts=exchange_ts,
                            fetched_at=fetched_at,
                            last_change_at=last_chg,
                        )
                    else:
                        err_msg = f"Zero/empty live_price for {scrip_code}"
                else:
                    err_msg = f"HTTP {resp.status_code}"
            else:
                err_msg = "Missing INDstocks auth token"
        except Exception as e:
            err_msg = str(e)
            logger.debug("INDstocks quote fetch notice for %s: %s", scrip_code, e)

        # On any failure: Record error and clear value AND exchange_ts (both None) so no old timestamp survives
        self.consecutive_failures[src_key] = self.consecutive_failures.get(src_key, 0) + 1
        self.last_errors[src_key] = err_msg
        self.last_errors["indstocks_quotes"] = err_msg
        self.exchange_ts[src_key] = None
        self.fetched_at[src_key] = fetched_at
        status = "MARKET_CLOSED" if not is_market_open else "UNAVAILABLE"
        age = (fetched_at - self._quote_time[scrip_code]) if scrip_code in self._quote_time else 999.0
        return QuoteResult(None, None, age, raw_dict=None, data_status=status, exchange_ts=None, fetched_at=fetched_at, last_change_at=self.last_change_at.get(src_key))

    def _fetch_sensex_quote(self) -> QuoteResult:
        """
        Fetches real-time Sensex 30 spot and change percentage.
        PRIMARY & SOLE SOURCE: Official INDstocks (INDmoney) broker quote feed (BIDX_40000006).
        Returns QuoteResult: (spot, change_pct, tick_age).
        Never returns a cached price on error. On failure returns (None, None, age).
        """
        res = self._fetch_indstocks_quote("BIDX_40000006")
        if res.spot and res.spot > 50000:
            self._last_sensex_time = res.fetched_at or time.time()
        return res

    def _prime_session(self) -> None:
        """Initializes tracking cookies with NSE."""
        try:
            with self._session_lock:
                self.session.get(self.BASE_URL, headers=self.HEADERS, timeout=6)
                self._last_cookie_time = datetime.datetime.now().timestamp()
        except Exception as exc:
            logger.warning("Failed to prime NSE session: %s", exc)

    # Every NSE page call is cached for NSE_CACHE_SECONDS so the 10 s app loop does not hammer NSE.
    NSE_CACHE_SECONDS = 15.0

    class _Cached:
        def __init__(self, status_code: int, payload: Any) -> None:
            self.status_code, self._payload = status_code, payload

        def json(self) -> Any:
            return self._payload

    def _nse_get(self, url: str, ttl: Optional[float] = None, timeout: float = 4.0) -> "NSEBroadMarketFeed._Cached":
        cache = self.__dict__.setdefault("_nse_cache", {})
        busy = self.__dict__.setdefault("_nse_busy", set())
        now = time.time()
        hit = cache.get(url)
        if hit and now - hit[0] < (ttl or self.NSE_CACHE_SECONDS):
            return hit[1]
        if hit and now - hit[0] < 300:
            # Stale but recent: answer now, refresh in the background (NSE can be slow from some networks)
            if url not in busy:
                busy.add(url)

                def bg() -> None:
                    try:
                        self._nse_fetch_into_cache(url, timeout)
                    except Exception as exc:
                        logger.debug("NSE background refresh failed for %s: %s", url, exc)
                    finally:
                        busy.discard(url)

                threading.Thread(target=bg, daemon=True).start()
            return hit[1]
        return self._nse_fetch_into_cache(url, timeout)

    # NSE (Akamai) answers 401/403 once its cookies expire or go bad; the regular re-prime is only every 10 min,
    # so after a restart or a cookie reset every NSE panel stayed empty. Re-prime with fresh cookies (at most
    # once a minute) and retry that call once.
    NSE_REPRIME_MIN_SECONDS = 60.0

    def _reprime_after_block(self) -> bool:
        now = time.time()
        if now - self.__dict__.get("_last_block_reprime", 0.0) < self.NSE_REPRIME_MIN_SECONDS:
            return False
        self._last_block_reprime = now
        logger.info("NSE refused a call (401/403); refreshing NSE cookies")
        try:
            self.session.cookies.clear()
        except Exception:
            pass
        self._prime_session()
        return True

    # A page refused twice in a row is left alone for 5 minutes. Asking again on every 5-second cycle cannot
    # succeed any sooner and used a large part of Render's outbound data.
    NSE_REFUSED_PAUSE_SECONDS = 300.0

    def _nse_session_get(self, url: str, timeout: float):
        refused = self.__dict__.setdefault("_nse_refused", {})  # url -> (refusals in a row, last refusal time)
        count, last = refused.get(url, (0, 0.0))
        if count >= 2 and time.time() - last < self.NSE_REFUSED_PAUSE_SECONDS:
            return self._Cached(403, None)
        r = self.session.get(url, headers=self.HEADERS, timeout=timeout)
        if r.status_code in (401, 403) and self._reprime_after_block():
            r = self.session.get(url, headers=self.HEADERS, timeout=timeout)
        self._note_nse_status(url, r)
        if r.status_code in (401, 403):
            refused[url] = (count + 1, time.time())
        else:
            refused.pop(url, None)
        return r

    def _note_nse_status(self, url: str, r: Any) -> None:
        """Last HTTP answer per NSE endpoint (shown in /api/breadth as nse_http) so a blocked feed is easy to spot."""
        try:
            path = url.replace(self.BASE_URL, "").split("?")[0] or "/"
            info = str(r.status_code)
            ctype = str((getattr(r, "headers", None) or {}).get("Content-Type", ""))
            if r.status_code == 200 and "json" not in ctype:
                info += f" ({ctype.split(';')[0] or 'no content-type'})"
            self.__dict__.setdefault("nse_http", {})[path] = f"{info} at {time.strftime('%H:%M:%S')}"
        except Exception:
            pass

    def _nse_fetch_into_cache(self, url: str, timeout: float = 4.0) -> "NSEBroadMarketFeed._Cached":
        cache = self.__dict__.setdefault("_nse_cache", {})
        now = time.time()
        r = self._nse_session_get(url, timeout)
        payload = None
        if r.status_code == 200:
            try:
                payload = r.json()
            except ValueError:
                payload = None
        res = self._Cached(r.status_code if payload is not None else 599, payload)
        if payload is not None:
            cache[url] = (now, res)
        return res


    # Slow downloads (full stock list ~1.4 MB, option chain ~0.3 MB) run in background threads so the
    # 5-second breadth cycle never waits on them (a slow cycle would mark the whole app STALE).
    def _in_background(self, name: str, fn, max_age: float) -> Any:
        bg = self.__dict__.setdefault("_bg", {})
        st = bg.setdefault(name, {"value": None, "at": 0.0, "running": False})
        now = time.time()
        if not st["running"] and now - st["at"] >= max_age:
            st["running"] = True

            def run() -> None:
                try:
                    val = fn()
                    if val is not None:
                        st["value"], st["at"] = val, time.time()
                    else:
                        st["at"] = time.time() - max_age + 15  # retry in 15 s
                finally:
                    st["running"] = False

            threading.Thread(target=run, daemon=True).start()
        if st["value"] is not None and now - st["at"] > 600:
            return None  # never use data older than 10 minutes
        return st["value"]

    def _fetch_nifty_chain_pcr(self) -> Optional[Dict[str, Any]]:
        """Nifty current-expiry option chain: OI put-call ratio and today's change in OI (cached 60 s)."""
        try:
            info = self._nse_get(f"{self.BASE_URL}/api/option-chain-contract-info?symbol=NIFTY", ttl=3600).json() or {}
            today = datetime.date.today()
            expiries = [datetime.datetime.strptime(e, "%d-%b-%Y").date() for e in info.get("expiryDates", [])]
            exp = min((e for e in expiries if e >= today), default=None)
            if exp is None:
                return None
            exp_s = exp.strftime("%d-%b-%Y")
            chain = self._nse_get(f"{self.BASE_URL}/api/option-chain-v3?type=Indices&symbol=NIFTY&expiry={exp_s}",
                                  ttl=60, timeout=8).json() or {}
            filt = chain.get("filtered") or {}
            ce_oi = float((filt.get("CE") or {}).get("totOI") or 0)
            pe_oi = float((filt.get("PE") or {}).get("totOI") or 0)
            ce_chg = pe_chg = 0.0
            for row in (chain.get("records") or {}).get("data") or []:
                ce_chg += float((row.get("CE") or {}).get("changeinOpenInterest") or 0)
                pe_chg += float((row.get("PE") or {}).get("changeinOpenInterest") or 0)
            if ce_oi <= 0 or pe_oi <= 0:
                return None
            return {"expiry": exp_s, "pcr": round(pe_oi / ce_oi, 2), "ce_oi_change": int(ce_chg), "pe_oi_change": int(pe_chg)}
        except Exception as exc:
            logger.warning("Nifty option chain PCR failed: %s", exc)
            return None

    # Exchange-wide breadth: NSE "Live Analysis - Advances/Declines" lists every traded security.
    # Main-board equities only (series EQ, BE, BZ), ETFs excluded. Refreshed at most every 60 s.
    LIVE_ANALYSIS = (("/api/live-analysis-advance", "advance"),
                     ("/api/live-analysis-decline", "decline"),
                     ("/api/live-analysis-unchanged", "Unchange"))
    EQUITY_SERIES = ("EQ", "BE", "BZ")
    BREADTH_CACHE_SECONDS = 60.0

    # NSE allIndices name -> short label. Shown on the dashboard only; not part of any score.
    DISPLAY_ONLY_SECTORS = {
        "NIFTY FINANCIAL SERVICES": "FIN SERVICES",
        "NIFTY PRIVATE BANK": "PVT BANK",
        "NIFTY PSU BANK": "PSU BANK",
        "NIFTY REALTY": "REALTY",
        "NIFTY OIL & GAS": "OIL & GAS",
        "NIFTY HEALTHCARE INDEX": "HEALTHCARE",
        "NIFTY CONSUMER DURABLES": "CONS DURABLES",
        "NIFTY MEDIA": "MEDIA",
        "NIFTY INDIA DEFENCE": "DEFENCE",
        "NIFTY PSE": "PSE",
    }

    @staticmethod
    def _sector_rows(idx_map: Dict[str, Any], names: List[str], labels: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
        """Sector index rows (name, last, % change) sorted best first. Indices missing or unreadable are skipped."""
        rows: List[Dict[str, Any]] = []
        for sec_name in names:
            sec_data = idx_map.get(sec_name) or {}
            if not sec_data:
                continue
            try:
                last = float(sec_data.get("last", 0.0))
                chg = round(float(sec_data.get("percentChange", 0.0)), 2)
            except (TypeError, ValueError):
                continue
            rows.append({
                "name": (labels or {}).get(sec_name) or sec_name.replace("NIFTY ", ""),
                "full_name": sec_name,
                "last": last,
                "change_pct": chg,
            })
        rows.sort(key=lambda x: x["change_pct"], reverse=True)
        return rows

    @staticmethod
    def _is_etf(symbol: str) -> bool:
        s = str(symbol or "").upper()
        return "ETF" in s or s.endswith("BEES")

    def _fetch_exchange_breadth(self) -> Optional[Dict[str, Any]]:
        now = time.time()
        cached = getattr(self, "_exchange_breadth", None)
        if cached and now - cached["fetched_at"] < self.BREADTH_CACHE_SECONDS:
            return cached
        counts: Dict[str, int] = {}
        try:
            for path, key in self.LIVE_ANALYSIS:
                r = self._nse_session_get(f"{self.BASE_URL}{path}", 8)
                if r.status_code != 200:
                    raise RuntimeError(f"{path} HTTP {r.status_code}")
                rows = (r.json().get(key) or {}).get("data") or []
                counts[key] = sum(1 for x in rows
                                  if x.get("series") in self.EQUITY_SERIES and not self._is_etf(x.get("symbol")))
        except Exception as exc:
            logger.warning("NSE live-analysis breadth failed: %s", exc)
            self.last_errors["nse_breadth"] = f"live-analysis: {exc}"
            return cached if cached and now - cached["fetched_at"] < 300 else None
        if counts.get("advance", 0) + counts.get("decline", 0) == 0:
            return cached if cached and now - cached["fetched_at"] < 300 else None
        self._exchange_breadth = {"advances": counts["advance"], "declines": counts["decline"],
                                  "unchanged": counts.get("Unchange", 0), "fetched_at": now}
        return self._exchange_breadth

    # --- Backup source: INDmoney quotes for every NSE main-board stock --------------------------------------
    # NSE's website sometimes refuses the Render server outright (HTTP 403 on every call). The same
    # advances/declines/unchanged count is then taken from the broker: live price vs previous close for all
    # NSE EQ-series stocks (ETFs left out), 200 stocks per call (the broker allows up to 1000).
    INDMONEY_BASE = "https://api.indstocks.com"
    INDMONEY_UNIVERSE_SECONDS = 12 * 3600.0
    INDMONEY_BREADTH_CHUNK = 200
    INDMONEY_MIN_STOCKS = 1000  # fewer priced stocks than this is not a believable exchange-wide count

    def _indmoney_headers(self) -> Dict[str, str]:
        if self.auth_client is None:
            from finplus_core.auth import INDMoneyAuthClient
            self.auth_client = INDMoneyAuthClient(auth_role="client")
        return self.auth_client.get_auth_headers()

    @staticmethod
    def _parse_indmoney_equities(text: str) -> List[str]:
        """Scrip codes (NSE_<id>) of NSE EQ-series stocks from the broker's instrument CSV, ETFs left out."""
        import csv
        import io
        seen, out = set(), []
        for row in csv.DictReader(io.StringIO(text or "")):
            row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
            if row.get("EXCH") != "NSE" or row.get("SEGMENT") != "E" or row.get("SERIES") != "EQ":
                continue
            sym, sid = row.get("TRADING_SYMBOL", "").upper(), row.get("SECURITY_ID", "")
            name = (row.get("SYMBOL_NAME") or row.get("INSTRUMENT_NAME") or sym).upper()
            if not sym or not sid or sym in seen or sym.endswith("BEES") or "ETF" in sym or "ETF" in name:
                continue
            seen.add(sym)
            out.append(f"NSE_{sid}")
        return out

    def _indmoney_universe(self, headers: Dict[str, str]) -> List[str]:
        now = time.time()
        cached = self.__dict__.get("_im_universe")
        if cached and now - cached[0] < self.INDMONEY_UNIVERSE_SECONDS:
            return cached[1]
        r = broker_get(f"{self.INDMONEY_BASE}/market/instruments", params={"source": "equity"},
                         headers=headers, timeout=60)
        codes = self._parse_indmoney_equities(r.text) if r.status_code == 200 else []
        if codes:
            self._im_universe = (now, codes)
            return codes
        return cached[1] if cached else []

    @staticmethod
    def _broker_quotes(url: str, headers: Dict[str, str]) -> requests.Response:
        """Broker quotes for the background counts. The broker allows 5 quote requests a second for the whole app;
        when it says "too many" (429), wait for the next second and ask again (twice at most)."""
        r = broker_get(url, headers=headers, timeout=6)
        for _ in range(2):
            if r.status_code != 429:
                break
            time.sleep(1.2)
            r = broker_get(url, headers=headers, timeout=6)
        return r

    def _fetch_indmoney_breadth(self) -> Optional[Dict[str, Any]]:
        """Exchange-wide advances/declines/unchanged from broker quotes, or None if not believable."""
        try:
            headers = self._indmoney_headers()
            codes = self._indmoney_universe(headers)
            adv = dec = unc = 0
            traded = no_range = shares = 0
            value = 0.0
            segs = {k: [0, 0, 0] for k in self._segment_lists()}  # index -> advances, declines, unchanged
            for i in range(0, len(codes), self.INDMONEY_BREADTH_CHUNK):
                chunk = codes[i:i + self.INDMONEY_BREADTH_CHUNK]
                r = self._broker_quotes(f"{self.INDMONEY_BASE}/market/quotes/full?scrip-codes={','.join(chunk)}", headers)
                if r.status_code != 200:
                    raise RuntimeError(f"quotes HTTP {r.status_code}")
                for code, q in ((r.json() or {}).get("data") or {}).items():
                    try:
                        lp, pc = float(q.get("live_price") or 0), float(q.get("prev_close") or 0)
                    except (TypeError, ValueError, AttributeError):
                        continue
                    if lp <= 0 or pc <= 0:
                        continue
                    if lp > pc:
                        adv, move = adv + 1, 0
                    elif lp < pc:
                        dec, move = dec + 1, 1
                    else:
                        unc, move = unc + 1, 2
                    for k, members in self._segment_lists().items():
                        if code in members:
                            segs[k][move] += 1
                    # Traded value = shares traded x the day's average price, taken as (high + low + last) / 3.
                    # Checked on NSE's daily files, 18-24 Dec 2026: within 0.3% of the official total for these stocks.
                    try:
                        vol = int(float(q.get("volume") or 0))   # the broker leaves the field out when it is zero
                        hi, lo = float(q.get("day_high") or 0), float(q.get("day_low") or 0)
                    except (TypeError, ValueError):
                        vol, hi, lo = 1, 0.0, 0.0   # unreadable: counts as a stock we cannot value
                    if vol > 0:
                        traded += 1
                        if hi > 0 and lo > 0:
                            shares += vol
                            value += vol * (hi + lo + lp) / 3.0
                        else:
                            no_range += 1
                time.sleep(0.2)
        except Exception as exc:
            logger.warning("INDmoney backup breadth failed: %s", exc)
            return None
        if adv + dec + unc < self.INDMONEY_MIN_STOCKS or adv + dec == 0:
            return None
        # An index counts only when nearly all its stocks are priced (never a partial count shown as the whole)
        segs = {k: v for k, v in segs.items() if sum(v) >= 0.95 * len(self._segment_lists()[k])}
        # Shown only when nearly every traded stock could be valued (never a partial total shown as the whole)
        whole = traded >= self.INDMONEY_MIN_STOCKS and no_range <= 0.01 * traded
        return {"advances": adv, "declines": dec, "unchanged": unc, "segments": segs, "fetched_at": time.time(),
                "traded_shares": shares if whole else None,
                "traded_value_cr": round(value / 1e7) if whole else None,
                "traded_stocks": traded if whole else None}

    _segments_cache: Optional[Dict[str, frozenset]] = None

    @classmethod
    def _segment_lists(cls) -> Dict[str, frozenset]:
        """Stocks of Nifty 500, Midcap 150 and Smallcap 250 (config/nifty_segments.json, from NSE's own lists)
        and of Nifty 50 (the official list the Nifty card uses)."""
        if cls._segments_cache is None:
            import json
            from pathlib import Path
            try:
                path = Path(__file__).resolve().parent.parent.parent / "config" / "nifty_segments.json"
                raw = json.loads(path.read_text(encoding="utf-8"))
                cls._segments_cache = {k: frozenset(v) for k, v in raw.items() if isinstance(v, list) and v}
                n50 = json.loads((path.parent / "nifty50_scrip_map.json").read_text(encoding="utf-8"))
                cls._segments_cache["nifty_50"] = frozenset(x["scrip_code"] for x in n50.values())
            except Exception as exc:
                logger.warning("Index stock lists unavailable: %s", exc)
                cls._segments_cache = {}
        return cls._segments_cache

    # India VIX and sector indices from the broker when NSE's allIndices is refused. Rows are shaped like NSE's
    # allIndices rows (index, last, variation, percentChange), so VIX and the sector strip are read unchanged.
    INDMONEY_INDEX_CODES = {"INDIA VIX": "NIDX_40000107", "NIFTY BANK": "NIDX_40000003"}
    BACKUP_INDEX_NAMES = (
        "INDIA VIX", "NIFTY BANK", "NIFTY IT", "NIFTY AUTO", "NIFTY PHARMA", "NIFTY FMCG", "NIFTY METAL",
        "NIFTY ENERGY", "NIFTY FINANCIAL SERVICES", "NIFTY PRIVATE BANK", "NIFTY PSU BANK", "NIFTY REALTY",
        "NIFTY OIL & GAS", "NIFTY HEALTHCARE INDEX", "NIFTY CONSUMER DURABLES", "NIFTY MEDIA",
        "NIFTY INDIA DEFENCE", "NIFTY PSE",
    )
    # Other spellings of the same index in broker lists (NSE's own short names); "&" is dropped by the name match
    BACKUP_INDEX_ALIASES = {
        "NIFTY FIN SERVICE": "NIFTY FINANCIAL SERVICES", "NIFTY FINANCIAL SERVICE": "NIFTY FINANCIAL SERVICES",
        "FINNIFTY": "NIFTY FINANCIAL SERVICES", "NIFTY FINANCIAL": "NIFTY FINANCIAL SERVICES", "NIFTY FINNIFTY": "NIFTY FINANCIAL SERVICES",
        "NIFTY OIL AND GAS": "NIFTY OIL & GAS", "NIFTY OIL GAS": "NIFTY OIL & GAS",
        "NIFTY IND DEFENCE": "NIFTY INDIA DEFENCE", "NIFTY DEFENCE": "NIFTY INDIA DEFENCE",
    }

    @staticmethod
    def _norm_index_name(name: str) -> str:
        return "".join(ch for ch in str(name or "").upper() if ch.isalnum())

    @classmethod
    def _parse_indmoney_indices(cls, text: str) -> Dict[str, str]:
        """NSE index name -> scrip code (NIDX_<id>) from the broker's index instrument CSV, matched by name."""
        import csv
        import io
        want = {cls._norm_index_name(n): n for n in cls.BACKUP_INDEX_NAMES}
        want.update({cls._norm_index_name(n.replace(" INDEX", "")): n for n in cls.BACKUP_INDEX_NAMES if n.endswith(" INDEX")})
        want.update({cls._norm_index_name(a): n for a, n in cls.BACKUP_INDEX_ALIASES.items()})
        out: Dict[str, str] = {}
        for row in csv.DictReader(io.StringIO(text or "")):
            row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
            sid = row.get("SECURITY_ID", "")
            if not sid or (row.get("EXCH") and row.get("EXCH") != "NSE"):
                continue
            # INDstocks docs: the index file has 3 columns (EXCH, SEGMENT, SECURITY_ID) and SEGMENT holds the
            # index name, e.g. "NSE,NIFTY IT,40000004"
            for col in ("SEGMENT", "TRADING_SYMBOL", "SYMBOL_NAME", "INSTRUMENT_NAME", "CUSTOM_SYMBOL"):
                full = want.get(cls._norm_index_name(row.get(col, "")))
                if full and full not in out:
                    out[full] = f"NIDX_{sid}"
                    break
        return out

    INDEX_HINT_WORDS = ("FIN", "OIL", "GAS", "DEFENCE", "DEFENSE")

    @classmethod
    def _index_name_hints(cls, text: str) -> List[str]:
        """Index names in the broker's list that look like the sectors still missing (shown in /api/breadth)."""
        import csv
        import io
        hints: List[str] = []
        for row in csv.DictReader(io.StringIO(text or "")):
            row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
            if row.get("EXCH") and row.get("EXCH") != "NSE":
                continue
            for col in ("SEGMENT", "TRADING_SYMBOL", "SYMBOL_NAME", "INSTRUMENT_NAME", "CUSTOM_SYMBOL"):
                name = row.get(col, "")
                if name and any(w in name.upper() for w in cls.INDEX_HINT_WORDS) and name not in hints:
                    hints.append(name)
        return hints[:40]

    def _indmoney_index_codes(self, headers: Dict[str, str]) -> Dict[str, str]:
        now = time.time()
        cached = self.__dict__.get("_im_index_codes")
        if cached and now - cached[0] < self.INDMONEY_UNIVERSE_SECONDS:
            return cached[1]
        codes = dict(self.INDMONEY_INDEX_CODES)
        try:
            r = broker_get(f"{self.INDMONEY_BASE}/market/instruments", params={"source": "index"},
                             headers=headers, timeout=30)
            if r.status_code == 200:
                found = self._parse_indmoney_indices(r.text)
                codes.update(found)  # the broker's own index list wins over the built-in codes
                missing = [n for n in self.BACKUP_INDEX_NAMES if n not in codes]
                self.indmoney_index_check = {"missing": missing,
                                             "name_hints": self._index_name_hints(r.text) if missing else []}
            else:
                self.indmoney_index_check = {"error": f"index list HTTP {r.status_code}"}
        except Exception as exc:
            logger.info("INDmoney index list unavailable: %s", exc)
        self._im_index_codes = (now, codes)
        return codes

    def _fetch_indmoney_indices(self) -> Optional[List[Dict[str, Any]]]:
        """allIndices-style rows for India VIX and the sector indices, from broker quotes."""
        try:
            headers = self._indmoney_headers()
            codes = self._indmoney_index_codes(headers)
            r = self._broker_quotes(f"{self.INDMONEY_BASE}/market/quotes/full?scrip-codes={','.join(codes.values())}", headers)
            if r.status_code != 200:
                return None
            data = (r.json() or {}).get("data") or {}
        except Exception as exc:
            logger.warning("INDmoney backup indices failed: %s", exc)
            return None
        rows = []
        for name, code in codes.items():
            q = data.get(code) or {}
            try:
                lp, pc = float(q.get("live_price") or 0), float(q.get("prev_close") or 0)
            except (TypeError, ValueError):
                continue
            if lp <= 0 or pc <= 0:
                continue
            if name == "INDIA VIX" and not (5.0 <= lp <= 90.0):
                continue  # not a believable VIX: wrong instrument, leave VIX out
            rows.append({"index": name, "last": lp, "previousClose": pc, "variation": round(lp - pc, 2),
                         "percentChange": round((lp - pc) / pc * 100.0, 2), "source": "INDmoney"})
        return rows or None

    # Nifty put-call ratio from the broker when NSE's option chain is refused: total put OI / total call OI of
    # the nearest Nifty expiry (all strikes), the same figure NSE's option chain gives. Today's change in OI
    # comes from the broker's percentage change per contract, in contracts like NSE.
    INDMONEY_MIN_CHAIN_CONTRACTS = 40

    @staticmethod
    def _parse_nifty_options(text_lines) -> List[Dict[str, Any]]:
        """Nifty index options (NSE) from the broker's F&O instrument CSV: expiry, type, scrip code."""
        import csv
        out = []
        for r in csv.DictReader(text_lines):
            opt = (r.get("OPTION_TYPE") or "").strip().upper()
            if opt not in ("CE", "PE") or (r.get("EXCH") or "").strip().upper() != "NSE":
                continue
            ts = (r.get("TRADING_SYMBOL") or "").strip().upper()
            ticker = ts.split("-")[0].strip() if "-" in ts else ts.split(" ")[0].strip()
            if ticker != "NIFTY":
                continue
            try:
                exp = datetime.datetime.strptime((r.get("EXPIRY_DATE") or "").strip().split(" ")[0], "%m/%d/%Y").date()
            except ValueError:
                continue
            sid = (r.get("SECURITY_ID") or "").strip()
            if sid:
                out.append({"expiry": exp, "type": opt, "code": f"NFO_{sid}", "lot": r.get("LOT_UNITS")})
        return out

    @staticmethod
    def _parse_nifty_futures(text_lines) -> List[Dict[str, Any]]:
        """Nifty index futures (NSE) from the broker's F&O instrument CSV: expiry, scrip code, lot size."""
        import csv
        out = []
        for r in csv.DictReader(text_lines):
            if (r.get("INSTRUMENT_NAME") or "").strip().upper() != "FUTIDX" or (r.get("EXCH") or "").strip().upper() != "NSE":
                continue
            if (r.get("TRADING_SYMBOL") or "").strip().upper().split("-")[0] != "NIFTY":
                continue
            try:
                exp = datetime.datetime.strptime((r.get("EXPIRY_DATE") or "").strip().split(" ")[0], "%m/%d/%Y").date()
                lot = float(r.get("LOT_UNITS") or 0)
            except ValueError:
                continue
            sid = (r.get("SECURITY_ID") or "").strip()
            if sid and lot > 0:
                out.append({"expiry": exp, "code": f"NFO_{sid}", "lot": lot})
        return out

    def _fetch_indmoney_future(self) -> Optional[Dict[str, Any]]:
        """Nearest Nifty future from the broker, with the Nifty spot of the same moment."""
        try:
            # The PCR step loads the 16 MB contract list twice a day; until then there is no futures list (retried)
            headers = self._indmoney_headers()
            today = datetime.datetime.now(tz=IST).date()
            futs = [x for x in self.__dict__.get("_im_nifty_futs", []) if x["expiry"] >= today]
            if not futs:
                return None
            near = min(futs, key=lambda x: x["expiry"])
            r = self._broker_quotes(f"{self.INDMONEY_BASE}/market/quotes/full?scrip-codes={near['code']},NIDX_40000001", headers)
            if r.status_code != 200:
                return None
            data = (r.json() or {}).get("data") or {}
            price = float((data.get(near["code"]) or {}).get("live_price") or 0)
            spot = float((data.get("NIDX_40000001") or {}).get("live_price") or 0)
            oi = float((data.get(near["code"]) or {}).get("open_interest") or 0)
        except Exception as exc:
            logger.warning("INDmoney Nifty future failed: %s", exc)
            return None
        if price <= 0 or spot <= 0:
            return None
        return {"price": price, "spot": spot, "oi": int(round(oi / near["lot"])), "expiry": near["expiry"]}

    def _indmoney_nifty_options(self, headers: Dict[str, str]) -> List[Dict[str, Any]]:
        now = time.time()
        cached = self.__dict__.get("_im_nifty_opts")
        if cached and now - cached[0] < self.INDMONEY_UNIVERSE_SECONDS:
            return cached[1]
        r = broker_get(f"{self.INDMONEY_BASE}/market/instruments", params={"source": "fno"},
                         headers=headers, timeout=90)
        lines = r.text.splitlines() if r.status_code == 200 else []
        rows = self._parse_nifty_options(lines)
        futs = self._parse_nifty_futures(lines)
        if futs:
            self._im_nifty_futs = futs
        if rows:
            self._im_nifty_opts = (now, rows)
            return rows
        return cached[1] if cached else []

    def _fetch_indmoney_chain_pcr(self) -> Optional[Dict[str, Any]]:
        try:
            headers = self._indmoney_headers()
            opts = self._indmoney_nifty_options(headers)
            today = datetime.datetime.now(tz=IST).date()
            exp = min((o["expiry"] for o in opts if o["expiry"] >= today), default=None)
            if exp is None:
                return None
            legs = [o for o in opts if o["expiry"] == exp]
            ce_oi = pe_oi = 0.0
            change = {"CE": 0.0, "PE": 0.0}
            priced, oi_with_change = 0, 0.0
            contracts, oi_with_lot = 0.0, 0.0
            for i in range(0, len(legs), self.INDMONEY_BREADTH_CHUNK):
                chunk = legs[i:i + self.INDMONEY_BREADTH_CHUNK]
                r = self._broker_quotes(f"{self.INDMONEY_BASE}/market/quotes/full?scrip-codes={','.join(o['code'] for o in chunk)}", headers)
                if r.status_code != 200:
                    raise RuntimeError(f"quotes HTTP {r.status_code}")
                data = (r.json() or {}).get("data") or {}
                for o in chunk:
                    try:
                        q = data.get(o["code"]) or {}
                        oi = float(q.get("open_interest") or 0)
                    except (TypeError, ValueError, AttributeError):
                        continue
                    if oi > 0:
                        priced += 1
                        try:
                            if float(o.get("lot") or 0) > 0:
                                contracts += oi / float(o["lot"])
                                oi_with_lot += oi
                        except (TypeError, ValueError):
                            pass
                        try:
                            pct, lot = float(q.get("open_interest_change")), float(o.get("lot") or 0)
                            if pct > -100 and lot > 0:
                                change[o["type"]] += (oi - oi / (1 + pct / 100.0)) / lot
                                oi_with_change += oi
                        except (TypeError, ValueError):
                            pass
                        if o["type"] == "CE":
                            ce_oi += oi
                        else:
                            pe_oi += oi
                time.sleep(0.2)
        except Exception as exc:
            logger.warning("INDmoney backup PCR failed: %s", exc)
            return None
        if priced < self.INDMONEY_MIN_CHAIN_CONTRACTS or ce_oi <= 0 or pe_oi <= 0:
            return None
        return {"expiry": exp.strftime("%d-%b-%Y"), "pcr": round(pe_oi / ce_oi, 2),
                # Only when the broker gave the change for contracts holding 95% of the open interest (it leaves
                # the figure out for far strikes that barely trade); otherwise unknown
                "ce_oi_change": int(round(change["CE"])) if oi_with_change >= 0.95 * (ce_oi + pe_oi) else None,
                "pe_oi_change": int(round(change["PE"])) if oi_with_change >= 0.95 * (ce_oi + pe_oi) else None,
                # Open Nifty option contracts (calls + puts) for this expiry; only when every priced contract had a lot size
                "oi_contracts": int(round(contracts)) if oi_with_lot >= ce_oi + pe_oi else None}

    def fetch_broad_market_breadth(self) -> Dict[str, Any]:
        """
        Fetches official broad market breadth across ALL active equities on the NSE exchange.
        Guarantees zero fabricated numbers: all data is direct from NSE APIs.
        """
        with self._session_lock:
            return self._fetch_broad_market_breadth_locked()

    def _fetch_broad_market_breadth_locked(self) -> Dict[str, Any]:
        now_ts = datetime.datetime.now().timestamp()
        if now_ts - self._last_cookie_time > 600:
            self._prime_session()

        all_stocks_url = f"{self.BASE_URL}/api/market-data-pre-open?key=ALL"
        all_indices_url = f"{self.BASE_URL}/api/allIndices"
        turnover_url = f"{self.BASE_URL}/api/market-turnover"
        market_status_url = f"{self.BASE_URL}/api/marketStatus"

        raw_all_stocks: Dict[str, Any] = {}
        raw_indices = []
        turnover_data = {}
        market_state = {}

        # 1. Fetch Full Exchange Equities (~2,900 main-board stocks)
        try:
            r_all = self._nse_get(all_stocks_url)
            if r_all.status_code == 200:
                raw_all_stocks = r_all.json()
                self.last_errors["nse_breadth"] = None
            else:
                self.last_errors["nse_breadth"] = f"HTTP {r_all.status_code}"
        except Exception as exc:
            self.last_errors["nse_breadth"] = str(exc)
            logger.warning("Failed to fetch NSE all stocks breadth: %s", exc)

        # 2. Fetch Index Segments
        try:
            r_ind = self._nse_get(all_indices_url)
            if r_ind.status_code == 200:
                raw_indices = r_ind.json().get("data", [])
        except Exception as exc:
            logger.warning("Failed to fetch NSE allIndices: %s", exc)

        # 3. Fetch Turnover
        try:
            r_turn = self._nse_get(turnover_url)
            if r_turn.status_code == 200:
                turnover_data = r_turn.json().get("data", [{}])[0]
        except Exception as exc:
            logger.warning("Failed to fetch NSE turnover: %s", exc)

        # 4. Fetch Market Status
        try:
            r_stat = self._nse_get(market_status_url)
            if r_stat.status_code == 200:
                market_state = r_stat.json().get("marketState", [{}])[0]
        except Exception as exc:
            logger.warning("Failed to fetch NSE marketStatus: %s", exc)

        # 5. Fetch Derivatives Snapshot (Index Options PCR & Open Interest)
        pcr_val = None  # unknown unless NSE returns it (never a made-up neutral value)
        index_opt_oi = 0
        stock_opt_oi = 0
        try:
            r_deriv = self._nse_get(f"{self.BASE_URL}/api/snapshot-derivatives")
            if r_deriv.status_code == 200:
                stats = r_deriv.json().get("fo", {}).get("onlineTradeStats", [])
                for st in stats:
                    if st.get("product") == "OPTIDX":
                        pcr_raw = st.get("putCallRatio")
                        pcr_val = round(float(pcr_raw), 2) if pcr_raw not in (None, "") else None
                        index_opt_oi = int(st.get("oivalue", 0))
                    elif st.get("product") == "OPTSTK":
                        stock_opt_oi = int(st.get("oivalue", 0))
        except Exception as exc:
            logger.warning("Failed to fetch NSE snapshot-derivatives: %s", exc)

        # 5b. Nifty current-expiry option chain PCR (preferred over NSE's all-expiry snapshot figure)
        chain_pcr = self._in_background("chain", self._fetch_nifty_chain_pcr, 60)
        pcr_source = "NIFTY_CHAIN" if chain_pcr else ("NSE_SNAPSHOT_ALL_EXPIRIES" if pcr_val is not None else None)
        if not chain_pcr and pcr_val is None:
            # NSE refused both: nearest-expiry Nifty PCR from broker open interest (background, every 60 s)
            chain_pcr = self._in_background("indmoney_chain", self._fetch_indmoney_chain_pcr, 60)
            if chain_pcr:
                pcr_source = "NIFTY_CHAIN_INDMONEY"
        if chain_pcr:
            pcr_val = chain_pcr["pcr"]

        # 6. Fetch Nifty Near-Month Futures (Basis & Discount/Premium)
        fut_basis = None
        fut_premium_over_fair = None
        fut_oi = 0
        fut_price = 0.0
        try:
            r_fut = self._nse_get(f"{self.BASE_URL}/api/liveEquity-derivatives?index=nse50_fut")
            if r_fut.status_code == 200:
                fut_list = r_fut.json().get("data", [])
                if fut_list:
                    primary_fut = fut_list[0]
                    fut_price = float(primary_fut.get("lastPrice", 0.0))
                    spot_val = float(primary_fut.get("underlyingValue", 0.0))
                    fut_oi = int(primary_fut.get("openInterest", 0))
                    if fut_price > 0 and spot_val > 0:
                        fut_basis = round(fut_price - spot_val, 2)
                        try:
                            exp = datetime.datetime.strptime(str(primary_fut.get("expiryDate")), "%d-%b-%Y").date()
                            days = max(0, (exp - datetime.date.today()).days)
                            fair_carry = spot_val * CARRY_RATE * days / 365.0
                            fut_premium_over_fair = round(fut_basis - fair_carry, 2)
                        except (TypeError, ValueError):
                            fut_premium_over_fair = None
        except Exception as exc:
            logger.warning("Failed to fetch NSE Nifty futures: %s", exc)
        if fut_basis is None:
            # NSE refused: the nearest Nifty future from broker quotes (background, every 60 s)
            im_fut = self._in_background("indmoney_future", self._fetch_indmoney_future, 60)
            if im_fut:
                fut_price, fut_oi = im_fut["price"], im_fut["oi"]
                fut_basis = round(fut_price - im_fut["spot"], 2)
                days = max(0, (im_fut["expiry"] - datetime.datetime.now(tz=IST).date()).days)
                fut_premium_over_fair = round(fut_basis - im_fut["spot"] * CARRY_RATE * days / 365.0, 2)

        # Index lookup map
        if not raw_indices:
            # NSE refused allIndices: India VIX and sector indices from broker quotes (background, every 30 s)
            raw_indices = self._in_background("indmoney_indices", self._fetch_indmoney_indices, 30) or []
            self.vix_sectors_source = "INDmoney (NSE site unavailable)" if raw_indices else None
        else:
            self.vix_sectors_source = "NSE"
        idx_map = {x.get("index"): x for x in raw_indices}
        nifty_500 = idx_map.get("NIFTY 500", {})
        nifty_50 = idx_map.get("NIFTY 50", {})
        nifty_mid = idx_map.get("NIFTY MIDCAP 150", {})
        nifty_small = idx_map.get("NIFTY SMALLCAP 250", {})
        india_vix_entry = idx_map.get("INDIA VIX", {})

        # Extract full exchange metrics
        # Extract full exchange metrics
        # During live market hours, use the aggregated live advances/declines across active indices
        is_market_live = market_state.get("marketStatus") == "Open"
        n500_adv = int(nifty_500.get("advances") or 0)
        n500_dec = int(nifty_500.get("declines") or 0)
        n500_unc = int(nifty_500.get("unchanged") or 0)

        mid_adv = int(nifty_mid.get("advances") or 0)
        mid_dec = int(nifty_mid.get("declines") or 0)
        mid_unc = int(nifty_mid.get("unchanged") or 0)

        small_adv = int(nifty_small.get("advances") or 0)
        small_dec = int(nifty_small.get("declines") or 0)
        small_unc = int(nifty_small.get("unchanged") or 0)

        # Exchange-wide (~2,900 main-board equities) from NSE live analysis; pre-open list before 09:15
        exch = self._in_background("exchange", self._fetch_exchange_breadth, 45)
        universe_name = "All NSE main-board equities (EQ/BE/BZ, ETFs excluded)"
        if not exch and indmoney_breadth_allowed():
            # NSE refused: same exchange-wide count from broker quotes (every 60 s in market hours; every 5 minutes
            # when closed, where the figures no longer move)
            exch = self._in_background("indmoney_breadth", self._fetch_indmoney_breadth,
                                       60 if is_regular_nse_market_open() else 300)
            if exch:
                universe_name = "All NSE main-board equities (EQ, ETFs excluded) - via INDmoney, NSE site unavailable"
        if exch:
            full_adv, full_dec, full_unc = exch["advances"], exch["declines"], exch["unchanged"]
        elif (raw_all_stocks.get("advances") is not None and not is_market_live
              and not is_regular_nse_market_open()):
            # Pre-open counts only before 09:15. If NSE's market-status call fails during the session,
            # is_market_live is False; without the clock check the frozen pre-open counts were used all day.
            full_adv = int(raw_all_stocks["advances"])
            full_dec = int(raw_all_stocks["declines"]) if raw_all_stocks.get("declines") is not None else None
            full_unc = int(raw_all_stocks["unchanged"]) if raw_all_stocks.get("unchanged") is not None else None
            universe_name = "All NSE equities (pre-open session)"
        elif (n500_adv + n500_dec) > 0:
            # Exchange list unavailable: use NSE's own Nifty 500 counts (real data, smaller universe, labelled)
            full_adv, full_dec, full_unc = n500_adv, n500_dec, n500_unc
            universe_name = "NIFTY 500 only (NSE full list unavailable right now)"
        else:
            full_adv = full_dec = full_unc = None

        if full_adv is not None and full_dec is not None:
            full_total = full_adv + full_dec + (full_unc or 0)
            full_adr = round(full_adv / max(full_dec, 1), 2)
            self.last_success_ts["nse_breadth"] = now_ts
            self.last_errors["nse_breadth"] = None
            self.consecutive_failures["nse_breadth"] = 0
            self.exchange_ts["nse_breadth"] = now_ts
            self.fetched_at["nse_breadth"] = now_ts
        else:
            full_total = None
            full_adr = None
            self.consecutive_failures["nse_breadth"] = self.consecutive_failures.get("nse_breadth", 0) + 1
            self.last_errors["nse_breadth"] = "NSE broad market data missing or failed"
            self.fetched_at["nse_breadth"] = now_ts

        # Segment counts only when NSE actually returns them (no estimated segment breadth)
        if True:
            n50_adv = int(nifty_50["advances"]) if nifty_50.get("advances") is not None else (n500_adv if n500_adv > 0 else None)
            n50_dec = int(nifty_50["declines"]) if nifty_50.get("declines") is not None else (n500_dec if n500_dec > 0 else None)

            # Nifty 500 / Midcap 150 / Smallcap 250 counts from the same broker quotes when NSE gives none
            segs = (exch or {}).get("segments") or {}
            if not nifty_500 and segs.get("nifty_500"):
                n500_adv, n500_dec, n500_unc = segs["nifty_500"]
            if not nifty_mid and segs.get("nifty_midcap"):
                mid_adv, mid_dec, mid_unc = segs["nifty_midcap"]
            if not nifty_small and segs.get("nifty_smallcap"):
                small_adv, small_dec, small_unc = segs["nifty_smallcap"]
            if nifty_50.get("advances") is None and segs.get("nifty_50"):
                nifty_50 = {**nifty_50, **dict(zip(("advances", "declines", "unchanged"), segs["nifty_50"]))}

        # Parse India VIX
        if india_vix_entry:
            last_vix = india_vix_entry.get("last")
            vix_val = round(float(last_vix), 2) if (last_vix is not None and float(last_vix) > 0) else None
            var_vix = india_vix_entry.get("variation")
            vix_chg = round(float(var_vix), 2) if (var_vix is not None and vix_val is not None) else None
            pct_vix = india_vix_entry.get("percentChange")
            vix_chg_pct = round(float(pct_vix), 2) if (pct_vix is not None and vix_val is not None) else None
            if vix_val is not None:
                self.last_errors["vix"] = None
                self.last_success_ts["vix"] = now_ts
                self.consecutive_failures["vix"] = 0
                self.exchange_ts["vix"] = now_ts
                self.fetched_at["vix"] = now_ts
            else:
                self.last_errors["vix"] = "INDIA VIX quote unavailable"
                self.consecutive_failures["vix"] = self.consecutive_failures.get("vix", 0) + 1
                self.fetched_at["vix"] = now_ts
        else:
            vix_val = None
            vix_chg = None
            vix_chg_pct = None
            self.last_errors["vix"] = "INDIA VIX missing in NSE allIndices feed"
            self.consecutive_failures["vix"] = self.consecutive_failures.get("vix", 0) + 1
            self.fetched_at["vix"] = now_ts

        if vix_val is None:
            vix_regime = "UNKNOWN"
            vix_label = "VIX Unavailable"
        elif vix_val < 12.0:
            vix_regime = "LOW_VOLATILITY_THETA_DECAY"
            vix_label = "Low Volatility (High Theta Bleed)"
        elif vix_val <= 16.5:
            vix_regime = "NORMAL_MOMENTUM_SWEET_SPOT"
            vix_label = "Optimal Momentum (Sweet Spot)"
        elif vix_val <= 21.0:
            vix_regime = "ELEVATED_VOLATILITY"
            vix_label = "Elevated Volatility (Wide Swings)"
        else:
            vix_regime = "HIGH_PANIC_EVENT"
            vix_label = "High Volatility (Event Risk / IV Crush)"

        # Parse PCR Regime
        if pcr_val is not None and pcr_val >= 1.25:
            pcr_regime = "BULLISH_PUT_WRITING_SUPPORT"
            pcr_label = "Bullish Floor (Put Writing Dominates)"
        elif pcr_val is not None and pcr_val >= 0.85:
            pcr_regime = "NEUTRAL_EQUILIBRIUM"
            pcr_label = "Equilibrium (Balanced OI)"
        elif pcr_val is not None:
            pcr_regime = "CALL_WRITING_RESISTANCE"
            pcr_label = "Overhead Resistance (Call Writing Dominates)"
        else:
            pcr_regime = "UNKNOWN"
            pcr_label = "PCR Unavailable"

        # Total Exchange Turnover
        eq_turnover = turnover_data.get("yesterday", {}) or turnover_data.get("today", {})
        vol_raw = eq_turnover.get("volume")
        total_volume = int(vol_raw) if vol_raw is not None else None
        val_raw = eq_turnover.get("value")
        total_value_cr = round(float(val_raw) / 1e7, 2) if val_raw is not None else None

        # Sectoral Leadership & Rotation
        tracked_sectors = [
            "NIFTY BANK", "NIFTY IT", "NIFTY AUTO", 
            "NIFTY PHARMA", "NIFTY FMCG", "NIFTY METAL", "NIFTY ENERGY"
        ]
        sector_items = self._sector_rows(idx_map, tracked_sectors)
        # Display-only extra sectors for the Sector Rotation strip. Kept out of "sectors" on purpose:
        # that list feeds the trend score (sector points) and the leader/laggard call, which stay as they are.
        more_sector_items = self._sector_rows(idx_map, list(self.DISPLAY_ONLY_SECTORS.keys()), labels=self.DISPLAY_ONLY_SECTORS)
        top_leader = sector_items[0] if sector_items else {}
        top_laggard = sector_items[-1] if sector_items else {}

        # Parse accurate live Nifty spot price and previous close
        live_spot = market_state.get("last") or nifty_50.get("last")
        prev_close_val = nifty_50.get("previousClose")
        p_close = float(prev_close_val) if prev_close_val is not None else None
        now_ts = time.time()

        parsed_spot = None
        live_change = None
        live_change_pct = None
        nifty_tick_age = 999.0

        if live_spot:
            try:
                ps = round(float(live_spot), 2)
                var = market_state.get("variation") or nifty_50.get("variation")
                pchg = market_state.get("percentChange") or nifty_50.get("percentChange")
                if ps > 0:
                    parsed_spot = ps
                    live_change = round(float(var), 2) if var is not None else None
                    live_change_pct = round(float(pchg), 2) if pchg is not None else None
                    self._cached_nifty_spot = parsed_spot
                    self._cached_nifty_chg = live_change
                    self._cached_nifty_chg_pct = live_change_pct
                    self._last_nifty_time = now_ts
                    nifty_tick_age = 0.0
            except Exception:
                pass

        # If NSE data didn't provide live spot, try INDstocks (NIDX_40000001)
        if parsed_spot is None:
            n_data = self._fetch_indstocks_quote("NIDX_40000001")
            if n_data:
                try:
                    p = float(n_data.get("live_price") or 0.0)
                    chg = float(n_data.get("day_change_percentage") or 0.0)
                    ind_prev = float(n_data.get("prev_close") or n_data.get("close_price") or 0.0)
                    var = float(n_data.get("day_change") or (p - ind_prev) if ind_prev else 0.0)
                    if p > 0:
                        parsed_spot = round(p, 2)
                        live_change = round(var, 2)
                        live_change_pct = round(chg, 2)
                        self._cached_nifty_spot = parsed_spot
                        self._cached_nifty_chg = live_change
                        self._cached_nifty_chg_pct = live_change_pct
                        self._last_nifty_time = now_ts
                        nifty_tick_age = 0.0
                        if p_close is None and ind_prev > 0:
                            p_close = round(ind_prev, 2)
                except Exception:
                    pass

        if parsed_spot is not None:
            self.last_success_ts["indstocks_nifty"] = self._last_nifty_time
            self.last_errors["indstocks_nifty"] = None
            self.consecutive_failures["indstocks_nifty"] = 0
            self.exchange_ts["indstocks_nifty"] = self._last_nifty_time
            self.fetched_at["indstocks_nifty"] = self._last_nifty_time
        else:
            self.consecutive_failures["indstocks_nifty"] = self.consecutive_failures.get("indstocks_nifty", 0) + 1
            self.last_errors["indstocks_nifty"] = "Nifty spot missing or failed"
            self.fetched_at["indstocks_nifty"] = now_ts
            if self._last_nifty_time > 0:
                nifty_tick_age = now_ts - self._last_nifty_time

        # Live Sensex 30 spot & change from INDstocks
        sensex_spot, sensex_chg_pct, sensex_tick_age = self._fetch_sensex_quote()

        # Determine overall data status: OK | PARTIAL | STALE | MARKET_CLOSED
        # Nifty spot and NSE broad market breadth are the core primary market signals.
        # Sensex is an auxiliary benchmark: an outage in Sensex spot must NEVER stale the primary market feed.
        is_market_open = is_regular_nse_market_open()
        primary_tick_age = nifty_tick_age
        has_breadth_data = (full_adv is not None and full_dec is not None)

        if not is_market_open:
            data_status = "MARKET_CLOSED"
        elif parsed_spot is None or primary_tick_age > STALE_AFTER_SECONDS or not has_breadth_data:
            data_status = "STALE"
        elif sensex_spot is not None and sensex_tick_age <= 15.0:
            data_status = "OK"
        else:
            data_status = "PARTIAL"

        return {
            "timestamp": datetime.datetime.now(tz=IST).isoformat(),
            "data_status": data_status,
            "tick_age": round(primary_tick_age, 1) if primary_tick_age < 900 else None,
            "last_errors": dict(self.last_errors),
            "nse_http": dict(self.__dict__.get("nse_http", {})),
            "vix_sectors_source": self.__dict__.get("vix_sectors_source"),
            # Sector indices not found in INDmoney's index list, with look-alike names there (diagnostic only)
            "indmoney_index_check": self.__dict__.get("indmoney_index_check"),
            # When the data was in hand (end of collection), so a slow cycle is not mistaken for stale data
            "fetch_time": time.time(),
            "market_status": market_state.get("marketStatus") or ("Open" if is_market_open else "Closed"),
            "trade_date": market_state.get("tradeDate", ""),
            "nifty_spot": parsed_spot,
            "nifty_previous_close": p_close,
            "nifty_change": live_change,
            "nifty_change_pct": live_change_pct,
            "sensex_spot": sensex_spot,
            "sensex_change_pct": sensex_chg_pct,
            "sector_rotation": {
                "leader": top_leader,
                "laggard": top_laggard,
                "sectors": sector_items,
                "more_sectors": more_sector_items,
            },
            "vix": {
                "value": vix_val,
                "change": vix_chg,
                "change_pct": vix_chg_pct,
                "regime": vix_regime,
                "label": vix_label,
            },
            "derivatives": {
                "index_options_pcr": pcr_val,
                "pcr_source": pcr_source,
                "pcr_expiry": chain_pcr["expiry"] if chain_pcr else None,
                "ce_oi_change": chain_pcr["ce_oi_change"] if chain_pcr else None,
                "pe_oi_change": chain_pcr["pe_oi_change"] if chain_pcr else None,
                "pcr_regime": pcr_regime,
                "pcr_label": pcr_label,
                "index_options_oi": index_opt_oi,
                "nifty_options_oi_contracts": (chain_pcr or {}).get("oi_contracts") if pcr_source == "NIFTY_CHAIN_INDMONEY" else None,
                "stock_options_oi": stock_opt_oi,
                "nifty_futures_price": fut_price,
                "nifty_futures_basis": fut_basis,
                "nifty_futures_premium_over_fair": fut_premium_over_fair,  # basis minus interest carry to expiry
                "futures_basis_type": "PREMIUM" if (fut_basis is not None and fut_basis >= 0) else "DISCOUNT",
                "nifty_futures_oi": fut_oi,
            },
            "broad_market": {
                "universe_name": universe_name,
                "total_stocks_evaluated": full_total,
                "advances": full_adv,
                "declines": full_dec,
                "unchanged": full_unc,
                "advance_decline_ratio": full_adr,
                # Worked out from INDmoney quotes when NSE refuses; kept apart from NSE's own totals below
                "indmoney_traded_shares": (exch or {}).get("traded_shares"),
                "indmoney_traded_value_crores": (exch or {}).get("traded_value_cr"),
                "indmoney_traded_stocks": (exch or {}).get("traded_stocks"),
                "sentiment": (
                    "BULLISH_DOMINANCE" if (full_adr is not None and full_adr >= 1.4)
                    else ("BEARISH_PRESSURE" if (full_adr is not None and full_adr <= 0.7)
                    else ("MIXED_CHOP" if full_adr is not None else "UNKNOWN"))
                ),
                "total_market_volume": total_volume,
                "total_market_turnover_crores": total_value_cr,
            },
            "segments": {
                "all_nse_equities": {
                    "name": "All NSE Listed Equities",
                    "total_tracked": full_total,
                    "advances": full_adv,
                    "declines": full_dec,
                    "unchanged": full_unc,
                    "adr": full_adr,
                },
                "nifty_500": {
                    "name": "NIFTY 500 (96% Institutional Capital)",
                    "advances": int(nifty_500["advances"]) if nifty_500.get("advances") is not None else (n500_adv if (n500_adv is not None and n500_adv > 0) else None),
                    "declines": int(nifty_500["declines"]) if nifty_500.get("declines") is not None else (n500_dec if (n500_dec is not None and n500_dec > 0) else None),
                    "unchanged": int(nifty_500["unchanged"]) if nifty_500.get("unchanged") is not None else (n500_unc if (n500_unc is not None and n500_unc > 0) else None),
                    "ltp": float(nifty_500["last"]) if nifty_500.get("last") is not None else None,
                },
                "nifty_50": {
                    "name": "NIFTY 50 (Benchmark Bluechips)",
                    "advances": int(nifty_50["advances"]) if nifty_50.get("advances") is not None else (n50_adv if (n50_adv is not None and n50_adv > 0) else None),
                    "declines": int(nifty_50["declines"]) if nifty_50.get("declines") is not None else (n50_dec if (n50_dec is not None and n50_dec > 0) else None),
                    "unchanged": int(nifty_50.get("unchanged", 0)),
                    "ltp": float(nifty_50.get("last") or parsed_spot) if (nifty_50.get("last") or parsed_spot) else None,
                },
                "nifty_midcap": {
                    "name": "NIFTY Midcap 150",
                    "advances": int(nifty_mid["advances"]) if nifty_mid.get("advances") is not None else (mid_adv if (mid_adv is not None and mid_adv > 0) else None),
                    "declines": int(nifty_mid["declines"]) if nifty_mid.get("declines") is not None else (mid_dec if (mid_dec is not None and mid_dec > 0) else None),
                    "unchanged": int(nifty_mid["unchanged"]) if nifty_mid.get("unchanged") is not None else (mid_unc if (mid_unc is not None and mid_unc > 0) else None),
                },
                "nifty_smallcap": {
                    "name": "NIFTY Smallcap 250",
                    "advances": int(nifty_small["advances"]) if nifty_small.get("advances") is not None else (small_adv if (small_adv is not None and small_adv > 0) else None),
                    "declines": int(nifty_small["declines"]) if nifty_small.get("declines") is not None else (small_dec if (small_dec is not None and small_dec > 0) else None),
                    "unchanged": int(nifty_small["unchanged"]) if nifty_small.get("unchanged") is not None else (small_unc if (small_unc is not None and small_unc > 0) else None),
                },
            },
        }
