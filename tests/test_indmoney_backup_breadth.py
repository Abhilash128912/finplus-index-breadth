"""When NSE refuses the server, exchange-wide breadth comes from INDmoney quotes (same count, other source)."""
from src.feeds import nse_broad_market_feed as mod
from src.feeds.nse_broad_market_feed import NSEBroadMarketFeed

CSV = (
    "EXCH,SEGMENT,SECURITY_ID,TRADING_SYMBOL,SERIES,SYMBOL_NAME\n"
    "NSE,E,1,AAA,EQ,AAA LTD\n"
    "NSE,E,2,BBB,EQ,BBB LTD\n"
    "NSE,E,3,NIFTYBEES,EQ,NIPPON NIFTY BEES\n"
    "NSE,E,4,GOLDETF,EQ,SOME GOLD ETF\n"
    "NSE,E,5,CCC,BE,CCC LTD\n"
    "BSE,E,6,DDD,EQ,DDD LTD\n"
    "NSE,E,7,EEE,EQ,EEE LTD\n"
)


class _R:
    def __init__(self, code, text="", payload=None):
        self.status_code, self.text, self._p = code, text, payload

    def json(self):
        return self._p


class _Auth:
    def get_auth_headers(self):
        return {"Authorization": "t"}


def test_parse_keeps_nse_eq_and_drops_etfs():
    assert NSEBroadMarketFeed._parse_indmoney_equities(CSV) == ["NSE_1", "NSE_2", "NSE_7"]


def _feed(monkeypatch, quotes, min_stocks=1):
    f = NSEBroadMarketFeed()
    f.auth_client = _Auth()
    monkeypatch.setattr(NSEBroadMarketFeed, "INDMONEY_MIN_STOCKS", min_stocks)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    def get(url, params=None, headers=None, timeout=None):
        if url.endswith("/market/instruments"):
            return _R(200, CSV)
        return quotes(url)
    monkeypatch.setattr(mod.requests, "get", get)
    return f


def test_counts_advances_declines_unchanged(monkeypatch):
    data = {"NSE_1": {"live_price": 105, "prev_close": 100},
            "NSE_2": {"live_price": 95, "prev_close": 100},
            "NSE_7": {"live_price": 50, "prev_close": 50}}
    f = _feed(monkeypatch, lambda url: _R(200, payload={"data": data}))
    got = f._fetch_indmoney_breadth()
    assert (got["advances"], got["declines"], got["unchanged"]) == (1, 1, 1)


def test_too_few_priced_stocks_is_not_used(monkeypatch):
    data = {"NSE_1": {"live_price": 105, "prev_close": 100}, "NSE_2": {"live_price": 0, "prev_close": 100}}
    f = _feed(monkeypatch, lambda url: _R(200, payload={"data": data}), min_stocks=2)
    assert f._fetch_indmoney_breadth() is None


def test_broker_error_returns_none(monkeypatch):
    f = _feed(monkeypatch, lambda url: _R(429))
    assert f._fetch_indmoney_breadth() is None
