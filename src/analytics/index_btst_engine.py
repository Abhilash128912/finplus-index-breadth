"""
FinPlus+ Index BTST Decision Engine (Strict Broad Market Confluence)
===================================================================
Module: finplus_index_breadth.analytics.index_btst_engine
Author: FinPlus+ Enterprise Infrastructure
Standard: ISO-8601, Zero Fabricated Data, Strict Confluence, Zero Contradictions

Institutional Gate Philosophy:
- BTST Calls are ONLY qualified when BOTH Nifty Heavyweights AND Broad Market Agree.
- If Nifty is Green but Broad Market has more Declines than Advances -> BREADTH DIVERGENCE.
- Broad Market Divergence acts as an ABSOLUTE VETO: BTST is immediately disqualified.
- Directs user to HOLD 100% CASH OVERNIGHT.
"""

from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional

from finplus_core.utils.logger import get_finplus_logger

logger = get_finplus_logger("IndexBTSTEngine")

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def compute_atm_option(
    spot: float,
    index_name: str,
    expiry: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Nearest-strike Call for Nifty (step 50) and Sensex (step 100). `expiry` is the date the broker reported;
    when it is not known it stays None (never worked out from a weekday rule, which can name a contract that
    does not exist). No price targets are given: none were ever measured.
    """

    if "NIFTY" in index_name.upper():
        step = 50.0
        atm_strike = int(round(spot / step) * step)
        symbol = f"NIFTY {expiry + ' ' if expiry else ''}{atm_strike} CE"

        return {
            "index": "NIFTY 50",
            "spot_price": round(spot, 2),
            "atm_strike": atm_strike,
            "option_type": "CE (Call Option)",
            "expiry_date": expiry,
            "contract_symbol": symbol,
            "execution_window": "3:20 PM - 3:28 PM IST",
            "target_index_points": None,
            "stop_loss_invalidation": "Spot close below Day VWAP",
            "risk_reward": None,
        }
    else:  # SENSEX
        step = 100.0
        atm_strike = int(round(spot / step) * step)
        symbol = f"SENSEX {expiry + ' ' if expiry else ''}{atm_strike} CE"

        return {
            "index": "SENSEX 30",
            "spot_price": round(spot, 2),
            "atm_strike": atm_strike,
            "option_type": "CE (Call Option)",
            "expiry_date": expiry,
            "contract_symbol": symbol,
            "execution_window": "3:20 PM - 3:28 PM IST",
            "target_index_points": None,
            "stop_loss_invalidation": "Spot close below Day VWAP",
            "risk_reward": None,
        }


def open_after_today(expiry: Optional[str], today: datetime.date) -> Optional[str]:
    """The broker's expiry text (like 29-Dec-2026) if that date is after today, else None."""
    try:
        d = datetime.datetime.strptime(str(expiry), "%d-%b-%Y").date()
    except ValueError:
        return None
    return d.strftime("%d-%b-%Y").upper() if d > today else None


class IndexBTSTEngine:
    """Quantitative decision engine enforcing strict Confluence across Macro & Benchmark breadth."""

    WABI_THRESHOLD = 0.40
    BREADTH_PCT_THRESHOLD = 65.0
    MIN_HEAVYWEIGHTS_ABOVE = 4
    TOTAL_HEAVYWEIGHTS = 5
    MIN_VOLUME_THRUST = 60.0

    @classmethod
    def evaluate_btst(
        cls,
        nifty_breadth: Dict[str, Any],
        sensex_breadth: Dict[str, Any],
        broad_market: Optional[Dict[str, Any]] = None,
        force_evaluation: bool = False,
    ) -> Dict[str, Any]:
        """
        Evaluates current breadth against institutional BTST criteria.
        Enforces a strict Broad Market Veto: If All-NSE Declines > Advances, BTST is disqualified.
        """
        now = datetime.datetime.now(tz=IST)
        hour = now.hour
        minute = now.minute

        is_weekday = now.weekday() < 5
        is_in_window = (is_weekday and hour == 15 and 10 <= minute <= 30) or force_evaluation

        # None = not received. A missing figure fails its gate as NO DATA; it is never shown as 0.
        nifty_wabi = nifty_breadth.get("wabi_score")
        nifty_breadth_pct = nifty_breadth.get("stocks_above_vwap_pct")
        nifty_thrust = nifty_breadth.get("volume_thrust_pct")
        nifty_hw = nifty_breadth.get("heavyweights") or {}
        nifty_hw_above = sum(1 for v in nifty_hw.values() if v == "ABOVE_VWAP")

        sensex_wabi = sensex_breadth.get("wabi_score")

        nifty_spot_raw = broad_market.get("nifty_spot") if broad_market else None
        if nifty_spot_raw is None and nifty_breadth:
            nifty_spot_raw = nifty_breadth.get("spot_price")
        nifty_spot = float(nifty_spot_raw) if (nifty_spot_raw is not None and float(nifty_spot_raw) > 0) else None

        sensex_spot_raw = broad_market.get("sensex_spot") if broad_market else None
        if sensex_spot_raw is None and sensex_breadth:
            sensex_spot_raw = sensex_breadth.get("spot_price")
        sensex_spot = float(sensex_spot_raw) if (sensex_spot_raw is not None and float(sensex_spot_raw) > 0) else None

        passed_gates: List[str] = []
        failed_gates: List[str] = []
        missing: List[str] = []

        def no_data(name: str) -> None:
            missing.append(name)
            failed_gates.append(f"{name}: NO DATA, so this check cannot pass")

        # Gate 1: WABI (Weight-Adjusted Breadth Index)
        if nifty_wabi is None:
            no_data("Nifty WABI")
        elif nifty_wabi >= cls.WABI_THRESHOLD:
            passed_gates.append(f"Nifty WABI ({nifty_wabi:+.2f}) meets the threshold (+{cls.WABI_THRESHOLD:.2f})")
        else:
            failed_gates.append(f"Nifty WABI ({nifty_wabi:+.2f}) is below +{cls.WABI_THRESHOLD:.2f}")

        # Gate 2: Raw Breadth %
        if nifty_breadth_pct is None:
            no_data("Nifty stocks above Day VWAP")
        elif nifty_breadth_pct >= cls.BREADTH_PCT_THRESHOLD:
            passed_gates.append(f"{nifty_breadth_pct:.1f}% Nifty constituents above Day VWAP (>= {cls.BREADTH_PCT_THRESHOLD}%)")
        else:
            failed_gates.append(f"Only {nifty_breadth_pct:.1f}% Nifty stocks above Day VWAP (< {cls.BREADTH_PCT_THRESHOLD}%)")

        # Gate 3: Heavyweight Alignment
        if not nifty_hw:
            no_data("Large stocks above Day VWAP")
        elif nifty_hw_above >= cls.MIN_HEAVYWEIGHTS_ABOVE:
            passed_gates.append(f"{nifty_hw_above}/{cls.TOTAL_HEAVYWEIGHTS} tracked large stocks above Day VWAP")
        else:
            failed_gates.append(f"Only {nifty_hw_above}/{cls.TOTAL_HEAVYWEIGHTS} tracked large stocks above Day VWAP")

        # Gate 4: Volume Thrust
        if nifty_thrust is None:
            no_data("Up-Volume Thrust")
        elif nifty_thrust >= cls.MIN_VOLUME_THRUST:
            passed_gates.append(f"Up-Volume Thrust {nifty_thrust:.1f}% meets the threshold (>= {cls.MIN_VOLUME_THRUST}%)")
        else:
            failed_gates.append(f"Volume Thrust {nifty_thrust:.1f}% is weak (< {cls.MIN_VOLUME_THRUST}%)")

        # Gate 5: Broad Market Confluence (MANDATORY VETO GATE)
        is_divergence = False
        bm = (broad_market or {}).get("broad_market") or {}
        bm_adv, bm_dec, bm_adr = bm.get("advances"), bm.get("declines"), bm.get("advance_decline_ratio")
        if True:  # the veto gate always runs; with no counts at all BTST does not qualify

            # Counts can be None (before 09:15, or when NSE and the INDmoney backup both fail).
            # No data means the veto cannot be confirmed, so BTST does not qualify (no crash).
            if bm_adv is None or bm_dec is None or bm_adr is None:
                missing.append("All-NSE advances/declines")
                failed_gates.append(
                    "All-NSE advances/declines not available right now, so the broad market veto "
                    "cannot be confirmed. CALLS ARE DISQUALIFIED."
                )
            # Strict Veto Rule: Declines must not dominate the exchange
            elif bm_adr >= 1.0 and bm_adv >= bm_dec:
                passed_gates.append(f"All-NSE Confluence: {bm_adv} Advances >= {bm_dec} Declines (ADR: {bm_adr}:1)")
            else:
                is_divergence = True
                bm_total = (bm_adv or 0) + (bm_dec or 0) + (bm.get("unchanged", 0) or 0)
                dec_share = f" ({round(100.0 * bm_dec / bm_total, 1)}% of NSE stocks fell)" if bm_total else ""
                failed_gates.append(
                    f"BROAD MARKET VETO (DIVERGENCE): {bm_dec} Declines outnumber {bm_adv} Advances (ADR: {bm_adr}:1){dec_share}. "
                    f"The wider market is not joining the move. CALLS ARE DISQUALIFIED."
                )

        # Final Determination: All Gates Must Pass
        is_qualified = (len(failed_gates) == 0)

        # Unified Market Synthesis State
        if missing:
            synthesis_regime = "NO_DATA"
            synthesis_headline = "NO DATA"
            synthesis_directive = "NO DATA: the BTST check could not be completed"
            synthesis_desc = f"The BTST check could not be completed. Missing: {', '.join(missing)}. No overnight trade without it."
        elif is_divergence and nifty_wabi > 0.3:
            synthesis_regime = "NARROW_RALLY_BREADTH_DIVERGENCE"
            synthesis_headline = "⚠️ DIVERGENT MARKET: NARROW BLUECHIP RALLY (BROAD MARKET FALLING)"
            synthesis_directive = "🛑 HOLD 100% CASH OVERNIGHT — DO NOT BUY CALLS"
            synthesis_desc = (
                f"Most of the Nifty 50 by weight is above Day VWAP, but across NSE {bm_dec} stocks fell and {bm_adv} rose "
                f"(ADR: {bm_adr}:1). The wider market is not joining the move, so BTST does not qualify."
            )
        elif is_qualified:
            synthesis_regime = "BROAD_BASED_BULL_EXPANSION"
            synthesis_headline = "ALL BTST CHECKS PASSED"
            synthesis_directive = "🎯 BTST QUALIFIED — EXECUTE ATM CALL CONTRACT"
            synthesis_desc = "All BTST checks passed for the Nifty 50 and the wider NSE market."
        else:
            synthesis_regime = "BEAR_DISTRIBUTION_OR_CHOP"
            synthesis_headline = "BTST CHECKS NOT PASSED"
            synthesis_directive = "🛑 HOLD 100% CASH OVERNIGHT"
            synthesis_desc = f"{len(failed_gates)} of {len(failed_gates) + len(passed_gates)} BTST checks failed (listed below), so no call is carried overnight."

        # Compute contracts: only active if BTST is strictly qualified and spot exists
        # Expiry only when the broker named one that is still open tomorrow
        nifty_expiry = open_after_today(((broad_market or {}).get("derivatives") or {}).get("pcr_expiry"), now.date())
        nifty_contract = compute_atm_option(nifty_spot, "NIFTY", nifty_expiry) if (is_qualified and nifty_spot) else None
        sensex_contract = compute_atm_option(sensex_spot, "SENSEX") if (is_qualified and sensex_spot) else None

        if is_qualified:
            if sensex_contract is not None and sensex_wabi is not None and sensex_wabi > nifty_wabi:
                preferred_index = "SENSEX 30"
                primary_contract = sensex_contract
            elif nifty_contract is not None:
                preferred_index = "NIFTY 50"
                primary_contract = nifty_contract
            else:
                preferred_index = "NONE (HOLD 100% CASH)"
                primary_contract = None
        else:
            preferred_index = "NONE (HOLD 100% CASH)"
            primary_contract = None

        return {
            "status": "BTST_QUALIFIED" if is_qualified else "NO_TRADE",
            "is_qualified": is_qualified,
            "data_status": "NO_DATA" if missing else "OK",
            "missing": missing,
            "timestamp": now.isoformat(),
            "is_in_evaluation_window": is_in_window,
            "synthesis": {
                "regime": synthesis_regime,
                "headline": synthesis_headline,
                "directive": synthesis_directive,
                "description": synthesis_desc,
                "is_divergence": is_divergence,
            },
            "instrument": preferred_index,
            "action": "BUY_CALL_OPTION_OR_FUTURES_LONG" if is_qualified else "HOLD_100_PERCENT_CASH",
            "option_trade_status": "QUALIFIED_CALL_BUYING" if is_qualified else "STRICTLY_BARRED",
            "execution_window": "3:20 PM - 3:28 PM IST" if is_qualified else "N/A (NO EXECUTION)",
            "primary_option_contract": primary_contract,
            "nifty_atm_contract": nifty_contract,
            "sensex_atm_contract": sensex_contract,
            "wabi": nifty_wabi,
            "breadth_pct": nifty_breadth_pct,
            "passed_gates": passed_gates,
            "reasons": failed_gates,
            "verdict_summary": synthesis_desc,
        }
