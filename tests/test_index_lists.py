"""The Nifty and Sensex lists must be complete, dated and flagged when old."""
import datetime
import json
from pathlib import Path

from src.analytics.index_lists import list_info, top_five
from src.analytics.vwap_breadth_engine import VWAPBreadthEngine

CONFIG = Path(__file__).resolve().parent.parent / "config"
NIFTY = json.loads((CONFIG / "nifty50_scrip_map.json").read_text())
SENSEX = json.loads((CONFIG / "sensex30_scrip_map.json").read_text())


def test_lists_are_complete():
    for stocks, n in ((NIFTY, 50), (SENSEX, 30)):
        assert len(stocks) == n
        assert abs(sum(v["weight"] for v in stocks.values()) - 100) < 0.1
        assert len({v["scrip_code"] for v in stocks.values()}) == n
        assert all(v["scrip_code"] == "NSE_" + v["security_id"] and v["weight"] > 0 for v in stocks.values())
    assert set(SENSEX) <= set(NIFTY)
    assert not {"WIPRO", "DIVISLAB", "BPCL", "BRITANNIA", "HEROMOTOCO", "INDUSINDBK", "TATAMOTORS"} & set(NIFTY)
    assert not {"TRENT", "TMPV", "NESTLEIND", "JSWSTEEL"} & set(SENSEX)


def test_sensex_weights_match_the_ten_bse_publishes():
    published = {"HDFCBANK": 13.22, "ICICIBANK": 11.86, "RELIANCE": 9.11, "BHARTIARTL": 6.55, "LT": 4.85,
                 "SBIN": 4.79, "INFY": 4.15, "AXISBANK": 3.96, "KOTAKBANK": 3.74, "M&M": 3.11}
    assert all(abs(SENSEX[s]["weight"] - w) < 0.15 for s, w in published.items())


def test_saved_weight_files_agree_with_the_lists_used():
    for name, stocks in (("nifty50_weights.json", NIFTY), ("sensex30_weights.json", SENSEX)):
        assert json.loads((CONFIG / name).read_text())["weights"] == {k: v["weight"] for k, v in stocks.items()}


def test_top_five_come_from_the_weights():
    for name in ("NIFTY", "SENSEX"):
        assert top_five(name) == ["HDFCBANK", "ICICIBANK", "RELIANCE", "BHARTIARTL", "LT"]


def test_old_or_undated_list_is_flagged():
    assert not list_info("NIFTY", datetime.date(2027, 1, 14))["is_old"]
    assert list_info("NIFTY", datetime.date(2027, 1, 15))["is_old"]
    assert list_info("SENSEX", datetime.date(2027, 3, 1))["is_old"]


def test_breadth_answer_carries_the_list_date():
    quotes = [{"symbol": s, "weight": v["weight"], "live_price": 10, "day_vwap": 9, "change_pct": 1, "volume": 5}
              for s, v in NIFTY.items()]
    out = VWAPBreadthEngine.analyze_index_breadth(quotes, "NIFTY")
    assert out["index_list"]["weights_as_of"] == json.loads((CONFIG / "index_lists.json").read_text())["NIFTY"]["weights_as_of"]
    assert out["heavyweights_above_vwap_ratio"] == "5/5" and out["wabi_score"] == 1.0


def test_every_name_the_app_uses_finds_its_own_list():
    for name in ("NIFTY", "NIFTY 50", "SENSEX", "SENSEX 30"):
        own = "NSE Indices" if "NIFTY" in name else "BSE list, NSE free-float values"
        assert list_info(name)["source"] == own
