"""Nothing typed-in may be shown as if it were market data: not while loading, not when a figure is missing."""
import re
from pathlib import Path

from finplus_index_breadth.src.analytics.index_btst_engine import IndexBTSTEngine, compute_atm_option, open_after_today
from finplus_index_breadth.src.analytics.vwap_breadth_engine import VWAPBreadthEngine

ROOT = Path(__file__).resolve().parent.parent
SHOWN = [ROOT / "frontend/index.html", ROOT / "frontend/floater.html", ROOT / "desktop_floater/finplus_floater.py",
         ROOT / "src/analytics/index_btst_engine.py", ROOT / "src/analytics/market_regime_engine.py",
         ROOT / "src/notifications/ntfy_dispatcher.py", ROOT / "src/feeds/nse_broad_market_feed.py"]
CLAIMS = ["1,343", "2,266", "1,300+", "68%", "70%+", "85%+", "Historical testing", "HIGH PROBABILITY", "38% Index",
          "0.50 : 1", "17.66", "INDSTOCKS AUTHENTICATED", "Zero Fabricated Data •", "institutional accumulation",
          "+80 to +140", "Capitalization"]


def test_old_sample_numbers_and_claims_are_gone():
    for f in SHOWN:
        text = f.read_text(encoding="utf-8")
        assert [c for c in CLAIMS if c in text] == [], f.name


def test_page_starts_without_any_figure_or_signal():
    html = (ROOT / "frontend/index.html").read_text(encoding="utf-8").split("<!-- SCRIPT -->")[0]
    for el in ("trend-headline", "equity-action", "option-action", "broad-advances", "broad-declines", "broad-adr",
               "seg-500-adv", "vix-value", "pcr-value", "futures-basis-value", "nifty-wabi-val", "btst-headline"):
        assert re.search(rf'id="{el}"[^>]*>\s*NO DATA\s*<', html), el
    assert "regime-pill-active transition-all" not in html   # no trend is lit before data arrives


def test_btst_without_data_is_no_data_and_never_qualifies():
    good = {"wabi_score": 0.6, "stocks_above_vwap_pct": 80.0, "volume_thrust_pct": 70.0,
            "heavyweights": {s: "ABOVE_VWAP" for s in "ABCDE"}}
    counts = {"broad_market": {"advances": 2000, "declines": 800, "advance_decline_ratio": 2.5}, "nifty_spot": 25000.0}
    assert IndexBTSTEngine.evaluate_btst(good, good, counts)["is_qualified"]
    for n, bm in ((good, None), (good, {}), (good, {"broad_market": {}}), ({}, counts), ({**good, "volume_thrust_pct": None}, counts)):
        out = IndexBTSTEngine.evaluate_btst(n, {}, bm)
        assert not out["is_qualified"] and out["data_status"] == "NO_DATA" and out["missing"]
    assert "0.0%" not in str(IndexBTSTEngine.evaluate_btst({}, {}, counts))


def test_option_contract_has_no_invented_expiry_or_targets():
    c = compute_atm_option(25012.0, "NIFTY")
    assert c["contract_symbol"] == "NIFTY 25000 CE"
    assert c["expiry_date"] is c["target_index_points"] is c["risk_reward"] is None
    import datetime
    d = datetime.date(2026, 12, 29)
    assert open_after_today("05-Jan-2027", d) == "05-JAN-2027"
    assert open_after_today("29-Dec-2026", d) is None and open_after_today(None, d) is None


def test_missing_volume_is_not_a_neutral_50_percent():
    q = {"symbol": "X", "weight": 1.0, "live_price": 10.0, "day_vwap": 9.0, "change_pct": 1.0, "volume": 0, "vwap_is_estimate": True}
    out = VWAPBreadthEngine.analyze_index_breadth([q], "NIFTY 50")
    assert out["volume_thrust_pct"] is None and out["vwap_estimated_count"] == 1
