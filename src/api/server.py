"""
FinPlus+ Index Breadth & BTST Engine Web Gateway
================================================
Module: finplus_index_breadth.api.server
Author: FinPlus+ Enterprise Infrastructure
Standard: ISO-8601, FastAPI, WebSocket Live Streaming

Serves REST endpoints, WebSocket broadcasts, and static frontend dashboard with Document PiP Floater.
"""

from __future__ import annotations

import asyncio
import datetime
import hmac
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

# Ensure root and src directories are in sys.path
_CURRENT_FILE = Path(__file__).resolve()
_APP_ROOT = _CURRENT_FILE.parent.parent.parent
_SRC_DIR = _CURRENT_FILE.parent.parent

for _p in [str(_APP_ROOT), str(_SRC_DIR)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    import finplus_index_breadth
except ImportError:
    import src as _src
    sys.modules["finplus_index_breadth"] = _src

from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles

from finplus_core.utils.logger import get_finplus_logger
from finplus_index_breadth.analytics.index_btst_engine import IndexBTSTEngine
import finplus_index_breadth.notifications.alert_guard  # noqa: F401  (only the Journal messages the phone)
from finplus_index_breadth.notifications.ntfy_dispatcher import NTFYDispatcher
from finplus_index_breadth.scheduler.market_scheduler import MarketScheduler, STALE_AFTER_SECONDS

logger = get_finplus_logger("APIServer")

# Shared scheduler, connection manager, and main event loop reference
scheduler = MarketScheduler()
active_connections: List[WebSocket] = []
_main_loop: Optional[asyncio.AbstractEventLoop] = None


async def _broadcast_snapshot(data_str: str) -> None:
    """Sends a serialized snapshot to all active WebSockets and prunes dead ones."""
    dead: List[WebSocket] = []
    for ws in list(active_connections):
        try:
            await ws.send_text(data_str)
        except Exception:
            dead.append(ws)
    for ws in dead:
        if ws in active_connections:
            active_connections.remove(ws)


def on_new_snapshot(snapshot: Dict[str, Any]) -> None:
    """Dispatches new breadth snapshot to all connected WebSockets from any thread."""
    if _main_loop is None or _main_loop.is_closed():
        return
    data_str = json.dumps(snapshot)
    try:
        asyncio.run_coroutine_threadsafe(_broadcast_snapshot(data_str), _main_loop)
    except Exception:
        pass


scheduler.register_listener(on_new_snapshot)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Launches the background market poller on startup and stops it on shutdown."""
    global _main_loop
    _main_loop = asyncio.get_running_loop()
    logger.info("Booting FinPlus+ Index Breadth Web Gateway...")
    scheduler._task = asyncio.create_task(scheduler.run_loop())
    scheduler.regime_log.restore_in_background()
    try:
        yield
    finally:
        logger.info("Shutting down FinPlus+ Index Breadth Web Gateway...")
        scheduler.stop()
        if scheduler._task and not scheduler._task.done():
            scheduler._task.cancel()
        _main_loop = None


app = FastAPI(
    title="Crestora Market Trend",
    version="1.0.0",
    docs_url="/docs",
    redoc_url=None,
    lifespan=lifespan,
)

# Compress API/HTML responses (JSON shrinks ~5-10x): saves Render outbound bandwidth (free plan: 5 GB/month)
app.add_middleware(GZipMiddleware, minimum_size=500)

# CORS configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def add_cache_control_headers(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response

FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.api_route("/", methods=["GET", "HEAD"])
async def serve_index() -> FileResponse:
    """Serves the institutional dashboard frontend."""
    return FileResponse(FRONTEND_DIR / "index.html")


@app.api_route("/cockpit", methods=["GET", "HEAD"])
async def serve_cockpit() -> FileResponse:
    """Serves the Master Multi-Pane Cockpit HUD."""
    return FileResponse(FRONTEND_DIR / "cockpit.html")


@app.api_route("/api/status", methods=["GET", "HEAD"])
@app.api_route("/api/health", methods=["GET", "HEAD"])
@app.api_route("/health", methods=["GET", "HEAD"])
async def get_health_status() -> Dict[str, Any]:
    """Health check endpoint and Render keep-alive ping."""
    scheduler.ensure_scheduler_running()
    return {
        "status": "HEALTHY",
        "service": "Crestora Market Trend",
        "timestamp": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30))).isoformat(),
        "environment": os.getenv("FINPLUS_ENVIRONMENT", "production"),
        "started_at": _STARTED_AT,
        "version": os.getenv("RENDER_GIT_COMMIT", "")[:7] or None,
        "trend_log_entries_today": scheduler.regime_log.count_today() if hasattr(scheduler.regime_log, "count_today") else None,
    }


_STARTED_AT = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d %H:%M:%S")


@app.api_route("/api/regime", methods=["GET", "HEAD"])
async def get_market_regime() -> Dict[str, Any]:
    """Returns the intraday market trend regime and equity/option trading directives."""
    scheduler.ensure_scheduler_running()
    return scheduler.latest_regime_result or {
        "status": "INITIALIZING",
        "regime": "UNKNOWN",
        "data_status": "PARTIAL",
        "message": "Market regime initializing in background thread"
    }


@app.api_route("/api/regime/debug", methods=["GET", "HEAD"])
async def get_regime_debug() -> Dict[str, Any]:
    """Returns field-level debugging telemetry, tick ages, sources, and source errors (zero secrets)."""
    scheduler.ensure_scheduler_running()
    return scheduler.get_regime_debug_info()


@app.get("/api/breadth")
async def get_breadth_data() -> Dict[str, Any]:
    """Returns the most recent exchange-wide, Nifty 50, Sensex 30, and market regime snapshot."""
    import time
    from src.feeds.nse_broad_market_feed import is_regular_nse_market_open
    scheduler.ensure_scheduler_running()

    now_ts = time.time()
    is_market_open = is_regular_nse_market_open()

    bm = dict(scheduler.latest_broad_market) if scheduler.latest_broad_market else {}
    regime = dict(scheduler.latest_regime_result) if scheduler.latest_regime_result else {}
    nifty = dict(scheduler.latest_nifty_breadth) if scheduler.latest_nifty_breadth else {}
    sensex = dict(scheduler.latest_sensex_breadth) if scheduler.latest_sensex_breadth else {}

    btst = getattr(scheduler, "latest_btst_result", None) or {}
    velocity = getattr(scheduler, "latest_velocity", None) or {}

    # Dynamically verify data age based on wall-clock time
    fetch_time = bm.get("fetch_time")
    if fetch_time:
        real_age = max(0.0, round(now_ts - float(fetch_time), 1))
        bm["tick_age"] = real_age
        if not is_market_open:
            bm["data_status"] = "MARKET_CLOSED"
        elif real_age > STALE_AFTER_SECONDS:
            bm["data_status"] = "STALE"
            # When stale, spot must be marked None and regime UNKNOWN
            bm["nifty_spot"] = None
            bm["sensex_spot"] = None
            regime["regime"] = "UNKNOWN"
            regime["data_status"] = "STALE"
            if "trend" in regime:
                regime["trend"] = {**regime["trend"], "color": "gray", "score_label": "-- / 100",
                                   "description": "No fresh market data, so there is no trend call."}
                regime["trend"]["code"] = "UNKNOWN"
                regime["trend"]["label"] = f"UNKNOWN (NO FRESH DATA FOR {int(real_age)}s)"
            # Old advice must not stay on screen next to an UNKNOWN trend
            for key, action in (("equities_directive", "AVOID TRADING / NO RELIABLE DATA"),
                                ("options_directive", "DO NOT BUY OPTIONS (NO RELIABLE DATA)")):
                if key in regime:
                    regime[key] = {"action": action, "badge": "NO TRADE (UNKNOWN)", "color": "gray",
                                   "guidance": "No fresh market data, so no guidance is given."}
            btst = {}
            velocity = {}
            nifty["status"] = "STALE"
            sensex["status"] = "STALE"

    return {
        "timestamp": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30))).isoformat(),
        "broad_market": bm,
        "nifty": nifty,
        "sensex": sensex,
        "market_regime": regime,
        # The page polls this every 3 s; without the BTST result it fell back to placeholder
        # veto text and an empty gate list, wiping what the live socket had shown.
        "btst": btst,
        "breadth_velocity": velocity,
        "last_refresh_error": getattr(scheduler, "last_refresh_error", None),
    }


_INDEX_LIVE: Dict[str, Any] = {"at": 0.0, "data": None}


@app.get("/api/index-live")
def get_index_live() -> Dict[str, Any]:
    """Live Nifty 50 and Sensex from the INDstocks broker feed, cached 2 s (pages poll this every 2-3 s)."""
    import time as _t
    from src.feeds.nse_broad_market_feed import is_regular_nse_market_open
    now = _t.time()
    if _INDEX_LIVE["data"] and now - _INDEX_LIVE["at"] < 2.0:
        return _INDEX_LIVE["data"]
    out: Dict[str, Any] = {"market_open": is_regular_nse_market_open(),
                           "time": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30))).strftime("%H:%M:%S")}
    feed = getattr(scheduler, "broad_feed", None)
    for key, code in (("nifty", "NIDX_40000001"), ("sensex", "BIDX_40000006")):
        item: Dict[str, Any] = {"price": None, "change": None, "change_pct": None, "status": "UNAVAILABLE"}
        try:
            q = feed._fetch_indstocks_quote(code) if feed else None
            raw = (getattr(q, "raw_dict", None) or (q.get("raw_dict") if hasattr(q, "get") else None) or {}) if q else {}
            price = float(raw.get("live_price") or 0) or None
            if price:
                prev = float(raw.get("prev_close") or raw.get("close_price") or 0) or None
                chg = raw.get("day_change")
                chg = float(chg) if chg is not None else (price - prev if prev else None)
                pct = raw.get("day_change_percentage")
                item = {"price": round(price, 2), "change": round(chg, 2) if chg is not None else None,
                        "change_pct": round(float(pct), 2) if pct is not None else None,
                        "status": getattr(q, "data_status", None) or "LIVE"}
        except Exception as exc:
            item["error"] = f"{type(exc).__name__}"
        out[key] = item
    _INDEX_LIVE.update({"at": now, "data": out})
    return out


_LAST_TEST_ALERT = {"at": 0.0}


@app.post("/api/trigger-test-alert")
def trigger_test_alert() -> Dict[str, Any]:
    """Sends one test message to the phone (Pushover via the Journal). At most once a minute."""
    import time as _t
    from finplus_index_breadth.notifications.ntfy_dispatcher import relay_via_journal
    if _t.time() - _LAST_TEST_ALERT["at"] < 60:
        return {"delivered": False, "reason": "Wait a minute before sending another test."}
    _LAST_TEST_ALERT["at"] = _t.time()
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30))).strftime("%H:%M IST")
    ok = relay_via_journal("Crestora test", f"Market Trend test message at {now}. Phone alerts are working.", 4)
    return {"delivered": ok, "reason": None if ok else "Not sent (laptop copy stays quiet, or the Journal is unreachable)."}


@app.get("/api/regime/scorecard")
async def regime_scorecard(days: int = 30):
    """How often each trend call was right, measured against Nifty 30 minutes later."""
    return scheduler.regime_log.scorecard(days=max(1, min(days, 365)))


@app.get("/api/breadth/ten-day")
async def breadth_ten_day():
    """Share of NSE stocks rising over the last 10 trading days. For display only; not used by the score."""
    return scheduler.breadth_history.summary(scheduler.daily_trend.trading_days())


@app.get("/api/btst")
async def get_btst_status() -> Dict[str, Any]:
    """Returns the current BTST decision (evaluated strictly for Nifty/Sensex with exact ATM options)."""
    if not scheduler.latest_btst_result:
        await asyncio.to_thread(scheduler.refresh_breadth)
    return scheduler.latest_btst_result


@app.websocket("/ws/live")
async def websocket_endpoint(websocket: WebSocket) -> None:
    """Streams live market breadth snapshots to UI and desktop floaters."""
    await websocket.accept()
    active_connections.append(websocket)
    logger.info("New WebSocket client connected (%d active)", len(active_connections))

    # Send initial snapshot immediately (complete with broad market and regime directives)
    initial_data = {
        "timestamp": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30))).isoformat(),
        "broad_market": scheduler.latest_broad_market,
        "nifty": scheduler.latest_nifty_breadth,
        "sensex": scheduler.latest_sensex_breadth,
        "market_regime": scheduler.latest_regime_result,
        "btst": scheduler.latest_btst_result,
        "breadth_velocity": scheduler.latest_velocity,
    }
    await websocket.send_text(json.dumps(initial_data))

    try:
        while True:
            # Keep socket alive
            await websocket.receive_text()
    except WebSocketDisconnect:
        if websocket in active_connections:
            active_connections.remove(websocket)
        logger.info("WebSocket client disconnected (%d remaining)", len(active_connections))

