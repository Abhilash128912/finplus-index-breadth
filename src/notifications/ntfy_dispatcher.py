"""
FinPlus+ Multi-Topic NTFY Push Notification Dispatcher
======================================================
Module: finplus_index_breadth.notifications.ntfy_dispatcher
Author: FinPlus+ Enterprise Infrastructure
Standard: ISO-8601, Asynchronous Multi-Topic Broadcast, Clean Financial Bulletin (No Emojis)

Broadcasts high-priority alerts to ntfy.sh topics with normal font sizing.
"""

from __future__ import annotations

import base64
import datetime
import os
import time
from typing import Any, Dict, List, Optional

import requests

from finplus_core.utils.logger import get_finplus_logger
from finplus_core.utils.market_calendar import is_trading_day

logger = get_finplus_logger("NTFYDispatcher")

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
# Index Breadth broadcasts market info to Finplus-Market only
DEFAULT_TOPICS = ["Finplus-Market"]  # trend, regime flips, BTST; trade alerts come from the Journal


def _safe_header_title(title: str) -> str:
    """Encodes non-ASCII characters in HTTP headers using RFC 2047 MIME encoding."""
    try:
        title.encode("ascii")
        return title
    except UnicodeEncodeError:
        encoded = base64.b64encode(title.encode("utf-8")).decode("ascii")
        return f"=?utf-8?b?{encoded}?="


def _num(v) -> str:
    """Shows a real value with 2 decimals, or N/A - never a made-up default."""
    try:
        return f"{float(v):.2f}" if v is not None else "N/A"
    except (TypeError, ValueError):
        return "N/A"


def relay_via_journal(title: str, message: str, ntfy_priority: int = 3) -> bool:
    """Phone messages go through the Journal's /api/notify (Pushover). ntfy.sh blocks Render's
    shared IP (HTTP 429), so ntfy is only the fallback. Market info is sent quietly."""
    import os as _os
    import requests as _rq
    key = _os.getenv("ADMIN_TOKEN", "").strip()
    if not key:
        return False
    # Only the cloud copy messages the phone; the laptop copy stays quiet (no duplicate messages)
    if not (_os.getenv("RENDER") or _os.getenv("RENDER_SERVICE_ID") or _os.getenv("PHONE_MESSAGES_FROM_LAPTOP") == "1"):
        return False
    url = _os.getenv("JOURNAL_URL", "https://finplus-trading-journal.onrender.com").rstrip("/") + "/api/notify"
    prio = 0 if int(ntfy_priority or 3) >= 4 else -1
    try:
        r = _rq.post(url, json={"title": title[:250], "message": message[:1024], "priority": prio},
                     headers={"Authorization": f"Bearer {key}"}, timeout=60)
        return r.status_code == 200 and bool(r.json().get("delivered"))
    except Exception:
        return False


class NTFYDispatcher:
    """Dispatches push notifications to ntfy.sh with multi-topic redundancy."""

    def __init__(
        self,
        topic: Optional[str] = None,
        topics: Optional[List[str]] = None,
    ) -> None:
        custom_topic = os.getenv("MARKET_NTFY_TOPIC")  # old NTFY_TOPIC (e.g. Finplus-Delta) ignored on purpose
        if topics:
            self.topics = list(topics)
        elif topic:
            self.topics = [topic]
        elif custom_topic:
            self.topics = [custom_topic]
        else:
            self.topics = list(DEFAULT_TOPICS)

        self.topic = self.topics[0]
        self.base_url = f"https://ntfy.sh/{self.topic}"
        logger.info("NTFY Dispatcher initialized for broadcast topics: %s", self.topics)

    def send_notification(
        self,
        title: str,
        message: str,
        priority: int = 3,
        tags: Optional[List[str]] = None,
        click_url: Optional[str] = None,
        actions: Optional[str] = None,
    ) -> bool:
        """Sends push notification to registered topics with standard normal font size."""
        # Strict Test Isolation: Return immediately without any network call when FINPLUS_ENV=test
        if os.getenv("FINPLUS_ENV") == "test" or os.getenv("FINPLUS_ENVIRONMENT") == "test":
            return False

        # Environment Gate: Block all NTFY sends unless running on Render Cloud
        is_render = bool(os.getenv("RENDER") or os.getenv("RENDER_SERVICE_ID"))
        if not is_render:
            now = time.time()
            if now - getattr(self, "_last_suppress_log_ts", 0.0) >= 3600.0:
                self._last_suppress_log_ts = now
                logger.info("NTFY suppressed (not on Render)")
            return False

        headers = {
            "Title": _safe_header_title(title),
            "Priority": str(priority),
            "Markdown": "no",
            "X-Markdown": "no",
        }
        if click_url:
            headers["Click"] = click_url
        if actions:
            headers["Actions"] = actions

        # Preferred route: Journal -> Pushover (ntfy.sh blocks Render's shared IP)
        if relay_via_journal(title, message, priority):
            logger.info("Notification delivered via Journal/Pushover: %s", title)
            return True

        any_success = False
        for top in self.topics:
            url = f"https://ntfy.sh/{top}"
            try:
                resp = requests.post(
                    url,
                    data=message.encode("utf-8"),
                    headers=headers,
                    timeout=8,
                )
                if resp.status_code == 200:
                    logger.info("Notification successfully dispatched to %s: %s", top, title)
                    any_success = True
                else:
                    logger.warning("Notification to %s rejected: HTTP %s", top, resp.status_code)
            except Exception as exc:
                logger.error("Failed to dispatch push to %s: %s", top, exc)

        return any_success

    def send_regime_flip_alert(
        self,
        prev_label: str,
        regime_info: Dict[str, Any],
        breadth_snapshot: Dict[str, Any],
    ) -> bool:
        """Dispatches immediate notification when the Market Regime transitions during live market hours."""
        now_dt = datetime.datetime.now(tz=IST)
        now_str = now_dt.strftime("%H:%M IST")

        # Market-Hours Gate: Suppress regime flip alerts outside NSE live trading (Mon-Fri 09:15 - 15:30 IST)
        if not is_trading_day(now_dt):  # weekend or NSE holiday
            logger.info("Regime flip alert suppressed: market closed today (%s)", now_dt.strftime("%A"))
            return False
        h = now_dt.hour
        m = now_dt.minute
        if not ((h == 9 and m >= 15) or (10 <= h < 15) or (h == 15 and m <= 30)):
            logger.info("Regime flip alert suppressed: outside NSE trading hours (%02d:%02d IST)", h, m)
            return False

        trend = regime_info.get("trend", {})
        new_label = trend.get("label", "CHOPPY")
        score_label = trend.get("score_label", "0 / 100")

        eq_dir = regime_info.get("equities_directive", {})
        opt_dir = regime_info.get("options_directive", {})

        bm_root = breadth_snapshot.get("broad_market", {})
        bm_data = bm_root.get("broad_market", {})
        adr = bm_data.get("advance_decline_ratio", 1.0)
        adv = bm_data.get("advances", 0)
        dec = bm_data.get("declines", 0)

        vix_info = bm_root.get("vix", {})
        deriv_info = bm_root.get("derivatives", {})

        title = f"Market Trend | Trend change | {now_str}"

        msg_lines = [
            f"REGIME TRANSITION: {prev_label} -> {new_label} (CTI: {score_label})",
            f"Equities: {eq_dir.get('action', 'CAUTION')}",
            f"Options: {opt_dir.get('action', 'NO TRADE')}",
            f"Drivers: ADR {adr}:1 ({adv} Adv / {dec} Dec) | VIX {_num(vix_info.get('value'))} | PCR {_num(deriv_info.get('index_options_pcr'))}",
            f"Cockpit: https://finplus-index-breadth.onrender.com"
        ]

        return self.send_notification(
            title=title,
            message="\n".join(msg_lines),
            priority=4,
            click_url="https://finplus-index-breadth.onrender.com",
            actions="view, Open Cockpit, https://finplus-index-breadth.onrender.com",
        )

    def send_periodic_breadth_pulse(self, breadth_snapshot: Dict[str, Any]) -> bool:
        """Dispatches clean periodic breadth update."""
        now_str = datetime.datetime.now(tz=IST).strftime("%H:%M IST")
        regime_info = breadth_snapshot.get("market_regime", {})
        trend = regime_info.get("trend", {})
        eq_dir = regime_info.get("equities_directive", {})
        opt_dir = regime_info.get("options_directive", {})

        trend_label = trend.get("label", "CHOPPY / SIDEWAYS")
        equity_action = eq_dir.get("action", "AVOID FRESH BUYS (CHOPPY)")
        option_action = opt_dir.get("action", "DO NOT BUY OPTIONS TODAY")

        nifty = breadth_snapshot.get("nifty", {})
        sensex = breadth_snapshot.get("sensex", {})
        broad = breadth_snapshot.get("broad_market", {}).get("broad_market", {})

        nifty_above = nifty.get("stocks_above_vwap_pct", 0.0)
        nifty_wabi = nifty.get("wabi_score", 0.0)
        nifty_chg = nifty.get("change_pct", 0.0)
        nifty_spot = nifty.get("spot_price")
        if nifty_spot is not None:
            try:
                nifty_spot = float(nifty_spot)
            except (ValueError, TypeError):
                nifty_spot = None

        total_adv = broad.get("advances", nifty.get("advances", 0))
        total_dec = broad.get("declines", nifty.get("declines", 0))
        adr = broad.get("advance_decline_ratio", nifty.get("advance_decline_ratio", 1.0))

        bm_root = breadth_snapshot.get("broad_market", {})
        vix_info = bm_root.get("vix", {})
        deriv_info = bm_root.get("derivatives", {})
        vix_val = vix_info.get("value")
        pcr_val = deriv_info.get("index_options_pcr")
        vix_str = f"VIX {float(vix_val):.2f}" if vix_val is not None else "VIX N/A"
        pcr_str = f"PCR {float(pcr_val):.2f}" if pcr_val is not None else "PCR N/A"

        title = f"Market Trend | {now_str}"

        spot_str = f"NIFTY {nifty_spot:,.0f}" if nifty_spot is not None else "NIFTY N/A"
        chg_str = f" ({nifty_chg:+.2f}%)" if nifty_chg is not None else ""

        msg_lines = [
            f"Spot: {spot_str}{chg_str} | Trend: {trend_label}",
            f"Equities: {equity_action}",
            f"Options: {option_action}",
            f"ADR: {adr}:1 ({total_adv} Adv / {total_dec} Dec) | Nifty > VWAP: {nifty_above:.1f}% | WABI: {nifty_wabi:+.2f}",
            f"Pillars: {vix_str} | {pcr_str}",
            f"Cockpit: https://finplus-index-breadth.onrender.com"
        ]

        return self.send_notification(
            title=title,
            message="\n".join(msg_lines),
            priority=3,
            click_url="https://finplus-index-breadth.onrender.com",
            actions="view, Open Cockpit, https://finplus-index-breadth.onrender.com",
        )

    def send_btst_recommendation(self, btst_result: Dict[str, Any]) -> bool:
        """Dispatches clean 3:15 PM IST BTST notification."""
        now_str = datetime.datetime.now(tz=IST).strftime("%H:%M IST")
        decision = btst_result.get("decision", "CASH_PROTECT_STANDBY")
        title = f"Crestora BTST | {now_str} | {decision}"

        if decision == "QUALIFIED_CALL_BUY":
            nifty_opt = btst_result.get("nifty_option_recommendation", {})
            sensex_opt = btst_result.get("sensex_option_recommendation", {})
            msg_lines = [
                f"BTST: QUALIFIED CALL BUY OVERNIGHT",
                f"Nifty ATM: {nifty_opt.get('contract_symbol')} (Strike {nifty_opt.get('atm_strike')})",
                f"Sensex ATM: {sensex_opt.get('contract_symbol')} (Strike {sensex_opt.get('atm_strike')})",
                f"Rules: Max Rs 5,000 risk, exit 09:15-09:30 AM tomorrow.",
                f"Cockpit: https://finplus-index-breadth.onrender.com"
            ]
            priority = 5
        else:
            msg_lines = [
                f"BTST: 100% CASH STANDBY (NO OVERNIGHT TRADES)",
                f"Action: Maintain full cash balance overnight. Avoid holding naked options.",
                f"Cockpit: https://finplus-index-breadth.onrender.com"
            ]
            priority = 3

        return self.send_notification(
            title=title,
            message="\n".join(msg_lines),
            priority=priority,
            click_url="https://finplus-index-breadth.onrender.com",
            actions="view, Open Cockpit, https://finplus-index-breadth.onrender.com",
        )
