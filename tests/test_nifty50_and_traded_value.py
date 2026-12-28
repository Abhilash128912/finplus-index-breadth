"""Nifty 50 counts and traded value from INDmoney quotes when NSE refuses the server."""
import pytest

from src.feeds.nse_broad_market_feed import NSEBroadMarketFeed
from tests.test_indmoney_backup_breadth import _R, _feed

GOOD = {"NSE_1": {"live_price": 105, "prev_close": 100, "volume": 2_000_000, "day_high": 108, "day_low": 99},
        "NSE_2": {"live_price": 95, "prev_close": 100, "volume": 1_000_000, "day_high": 101, "day_low": 95},
        "NSE_7": {"live_price": 50, "prev_close": 50}}   # no trade today: the broker leaves volume out


def _got(monkeypatch, data):
    return _feed(monkeypatch, lambda url: _R(200, payload={"data": data}))._fetch_indmoney_breadth()


def test_traded_value_is_shares_times_average_price(monkeypatch):
    got = _got(monkeypatch, GOOD)
    # 20 lakh x 104 + 10 lakh x 97 = 30.5 crore
    assert got["traded_shares"] == 3_000_000 and got["traded_stocks"] == 2
    assert got["traded_value_cr"] == pytest.approx(30.5, abs=0.5)


@pytest.mark.parametrize("bad", [{"day_high": None}, {"volume": "n/a"}])
def test_partial_value_is_not_shown(monkeypatch, bad):
    got = _got(monkeypatch, {**GOOD, "NSE_2": {**GOOD["NSE_2"], **bad}})
    assert got["traded_value_cr"] is None and got["traded_shares"] is None
    assert (got["advances"], got["declines"], got["unchanged"]) == (1, 1, 1)   # the counts still stand


def _page_data(monkeypatch, exch):
    f = NSEBroadMarketFeed()

    def refuse(*a, **k):
        raise RuntimeError("HTTP 403")
    monkeypatch.setattr(f, "_nse_get", refuse)
    monkeypatch.setattr(f, "_nse_session_get", refuse)
    monkeypatch.setattr(f, "_prime_session", lambda *a, **k: None)
    monkeypatch.setattr("src.feeds.nse_broad_market_feed.indmoney_breadth_allowed", lambda *a: True)
    monkeypatch.setattr(f, "_in_background", lambda name, fn, age: exch if name == "indmoney_breadth" else None)
    return f.fetch_broad_market_breadth()


def test_nifty_50_and_value_reach_the_page_when_nse_refuses(monkeypatch):
    exch = {"advances": 600, "declines": 1797, "unchanged": 75, "segments": {"nifty_50": [8, 42, 0], "nifty_500": [75, 421, 0]},
            "traded_shares": 5, "traded_value_cr": 90000, "traded_stocks": 2400}
    d = _page_data(monkeypatch, exch)
    n50 = d["segments"]["nifty_50"]
    assert (n50["advances"], n50["declines"], n50["unchanged"]) == (8, 42, 0)
    assert d["broad_market"]["indmoney_traded_value_crores"] == 90000
    assert d["broad_market"]["total_market_turnover_crores"] is None   # never passed off as NSE's figure


def test_no_nifty_50_count_is_never_replaced_by_another_index(monkeypatch):
    d = _page_data(monkeypatch, {"advances": 600, "declines": 1797, "unchanged": 75, "segments": {"nifty_500": [75, 421, 4]}})
    assert d["segments"]["nifty_50"]["advances"] is None
    assert d["broad_market"]["indmoney_traded_value_crores"] is None
