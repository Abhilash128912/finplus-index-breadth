"""BTST must not crash when NSE's all-stocks breadth is missing (feed sends None)."""
from finplus_index_breadth.analytics.index_btst_engine import IndexBTSTEngine

NIFTY = {"wabi_score": 0.9, "stocks_above_vwap_pct": 90.0, "volume_thrust_pct": 90.0,
         "heavyweights": {f"HW{i}": "ABOVE_VWAP" for i in range(10)}, "spot_price": 24000.0}
SENSEX = {"wabi_score": 0.9, "spot_price": 80000.0}


def test_missing_broad_market_values_do_not_crash_and_block_btst():
    bm = {"broad_market": {"advances": None, "declines": None, "advance_decline_ratio": None}}
    res = IndexBTSTEngine.evaluate_btst(NIFTY, SENSEX, broad_market=bm, force_evaluation=True)
    assert res["status"] == "NO_TRADE"
    assert any("unavailable" in g for g in res.get("reasons", []))


def test_broad_market_none_block_does_not_crash():
    res = IndexBTSTEngine.evaluate_btst(NIFTY, SENSEX, broad_market={"broad_market": None}, force_evaluation=True)
    assert "status" in res
