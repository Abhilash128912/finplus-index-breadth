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


IDX_CSV = (
    "EXCH,SEGMENT,SECURITY_ID,TRADING_SYMBOL,SYMBOL_NAME\n"
    "NSE,I,40000002,NIFTY IT,Nifty IT\n"
    "NSE,I,40000050,NIFTY HEALTHCARE,Nifty Healthcare\n"
    "NSE,I,40000099,NIFTY 50,Nifty 50\n"
    "BSE,I,1,BANKEX,BSE Bankex\n"
)


def test_parse_index_list_matches_names():
    got = NSEBroadMarketFeed._parse_indmoney_indices(IDX_CSV)
    assert got["NIFTY IT"] == "NIDX_40000002"
    assert got["NIFTY HEALTHCARE INDEX"] == "NIDX_40000050"
    assert "NIFTY 50" not in got


def test_backup_indices_rows_and_vix_sanity(monkeypatch):
    f = NSEBroadMarketFeed()
    f.auth_client = _Auth()

    def get(url, params=None, headers=None, timeout=None):
        if url.endswith("/market/instruments"):
            return _R(200, IDX_CSV)
        return _R(200, payload={"data": {
            "NIDX_40000107": {"live_price": 14.5, "prev_close": 14.0},
            "NIDX_40000003": {"live_price": 50500, "prev_close": 50000},
            "NIDX_40000002": {"live_price": 0, "prev_close": 40000},
        }})
    monkeypatch.setattr(mod.requests, "get", get)
    rows = {r["index"]: r for r in f._fetch_indmoney_indices()}
    assert rows["INDIA VIX"]["last"] == 14.5 and rows["INDIA VIX"]["percentChange"] == 3.57
    assert rows["NIFTY BANK"]["percentChange"] == 1.0
    assert "NIFTY IT" not in rows  # no price -> left out


def test_unbelievable_vix_is_dropped(monkeypatch):
    f = NSEBroadMarketFeed()
    f.auth_client = _Auth()
    monkeypatch.setattr(mod.requests, "get", lambda url, params=None, headers=None, timeout=None:
                        _R(404) if url.endswith("/market/instruments")
                        else _R(200, payload={"data": {"NIDX_40000107": {"live_price": 25000, "prev_close": 24900}}}))
    assert f._fetch_indmoney_indices() is None


def test_parse_documented_three_column_index_file():
    text = "EXCH,SEGMENT,SECURITY_ID\nNSE,NIFTY 50,40000001\nNSE,NIFTY IT,40000004\nNSE,NIFTY PSU BANK,40000020\nBSE,BSE Focused IT,40000129\n"
    got = NSEBroadMarketFeed._parse_indmoney_indices(text)
    assert got == {"NIFTY IT": "NIDX_40000004", "NIFTY PSU BANK": "NIDX_40000020"}


FNO_CSV = (
    "EXCH,SEGMENT,SECURITY_ID,INSTRUMENT_NAME,TRADING_SYMBOL,EXPIRY_DATE,STRIKE_PRICE,OPTION_TYPE\n"
    "NSE,D,11,OPTIDX,NIFTY-Dec2026-25000-CE,12/29/2099 14:30,25000,CE\n"
    "NSE,D,12,OPTIDX,NIFTY-Dec2026-25000-PE,12/29/2099 14:30,25000,PE\n"
    "NSE,D,13,OPTIDX,NIFTY-Jan2100-25000-CE,01/05/2100 14:30,25000,CE\n"
    "NSE,D,14,OPTIDX,NIFTYNXT50-Dec2026-70000-CE,12/29/2099 14:30,70000,CE\n"
    "NSE,D,15,FUTIDX,NIFTY-Dec2026-FUT,12/29/2099 14:30,0,XX\n"
    "BSE,D,16,OPTIDX,SENSEX-Dec2026-80000-PE,12/29/2099 14:30,80000,PE\n"
)


def test_parse_nifty_options_only():
    rows = NSEBroadMarketFeed._parse_nifty_options(FNO_CSV.splitlines())
    assert sorted(r["code"] for r in rows) == ["NFO_11", "NFO_12", "NFO_13"]


def test_backup_pcr_uses_nearest_expiry(monkeypatch):
    f = NSEBroadMarketFeed()
    f.auth_client = _Auth()
    monkeypatch.setattr(NSEBroadMarketFeed, "INDMONEY_MIN_CHAIN_CONTRACTS", 2)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    asked = []

    def get(url, params=None, headers=None, timeout=None):
        if url.endswith("/market/instruments"):
            return _R(200, FNO_CSV)
        asked.append(url)
        return _R(200, payload={"data": {"NFO_11": {"open_interest": 1000}, "NFO_12": {"open_interest": 1250},
                                         "NFO_13": {"open_interest": 99999}}})
    monkeypatch.setattr(mod.requests, "get", get)
    got = f._fetch_indmoney_chain_pcr()
    assert got["pcr"] == 1.25 and got["expiry"] == "29-Dec-2099"
    assert got["ce_oi_change"] is None and "NFO_13" not in asked[0]


def test_backup_pcr_needs_enough_contracts(monkeypatch):
    f = NSEBroadMarketFeed()
    f.auth_client = _Auth()
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod.requests, "get", lambda url, params=None, headers=None, timeout=None:
                        _R(200, FNO_CSV) if url.endswith("/market/instruments")
                        else _R(200, payload={"data": {"NFO_11": {"open_interest": 10}, "NFO_12": {"open_interest": 20}}}))
    assert f._fetch_indmoney_chain_pcr() is None  # 2 contracts < 40
