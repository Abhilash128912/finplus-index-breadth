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



def test_parse_index_short_names_for_fin_services_oil_gas_defence():
    text = ("EXCH,SEGMENT,SECURITY_ID\nNSE,NIFTY FIN SERVICE,40000010\nNSE,NIFTY OIL AND GAS,40000030\n"
            "NSE,NIFTY IND DEFENCE,40000040\nNSE,NIFTY FINSRV25 50,40000050\n")
    got = NSEBroadMarketFeed._parse_indmoney_indices(text)
    assert got == {"NIFTY FINANCIAL SERVICES": "NIDX_40000010", "NIFTY OIL & GAS": "NIDX_40000030",
                   "NIFTY INDIA DEFENCE": "NIDX_40000040"}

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


def test_index_segment_counts_need_nearly_all_stocks(monkeypatch):
    data = {"NSE_1": {"live_price": 105, "prev_close": 100}, "NSE_2": {"live_price": 95, "prev_close": 100}}
    f = _feed(monkeypatch, lambda url: _R(200, payload={"data": data}))
    monkeypatch.setattr(NSEBroadMarketFeed, "_segments_cache",
                        {"nifty_500": frozenset(["NSE_1", "NSE_2"]), "nifty_midcap": frozenset(["NSE_1", "NSE_7"])})
    assert f._fetch_indmoney_breadth()["segments"] == {"nifty_500": [1, 1, 0]}   # midcap: NSE_7 has no price


def test_segment_list_file_is_complete():
    NSEBroadMarketFeed._segments_cache = None
    lists = NSEBroadMarketFeed._segment_lists()
    assert {k: len(v) for k, v in lists.items()} == {"nifty_500": 500, "nifty_midcap": 150, "nifty_smallcap": 250, "nifty_50": 50}
    assert lists["nifty_midcap"] <= lists["nifty_500"] and lists["nifty_smallcap"] <= lists["nifty_500"]


FNO_LOTS = "EXCH,INSTRUMENT_NAME,SECURITY_ID,TRADING_SYMBOL,EXPIRY_DATE,OPTION_TYPE,LOT_UNITS\n" + "\n".join((
    "NSE,OPTIDX,11,NIFTY-Dec2099-1-CE,12/29/2099 14:30,CE,65", "NSE,OPTIDX,12,NIFTY-Dec2099-1-PE,12/29/2099 14:30,PE,65",
    "NSE,FUTIDX,21,NIFTY-Jan2100-FUT,01/25/2100 14:00,XX,65", "NSE,FUTIDX,20,NIFTY-Dec2099-FUT,12/29/2099 14:00,XX,65",
    "NSE,FUTIDX,22,BANKNIFTY-Dec2099-FUT,12/29/2099 14:00,XX,30"))


def test_oi_change_and_nearest_future_in_contracts(monkeypatch):
    f = NSEBroadMarketFeed()
    f.auth_client = _Auth()
    monkeypatch.setattr(NSEBroadMarketFeed, "INDMONEY_MIN_CHAIN_CONTRACTS", 2)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    q = {"NFO_11": {"open_interest": 13000, "open_interest_change": 100.0},
         "NFO_12": {"open_interest": 6500, "open_interest_change": -50.0},
         "NFO_20": {"live_price": 25277.0, "open_interest": 6500}, "NFO_21": {"live_price": 25406.0},
         "NIDX_40000001": {"live_price": 25280.4}}
    monkeypatch.setattr(mod.requests, "get", lambda url, params=None, headers=None, timeout=None:
                        _R(200, FNO_LOTS) if url.endswith("/market/instruments") else _R(200, payload={"data": q}))
    assert f._fetch_indmoney_future() is None      # contract list not loaded yet
    got = f._fetch_indmoney_chain_pcr()
    assert (got["ce_oi_change"], got["pe_oi_change"]) == (100, -100)
    assert got["oi_contracts"] == 300   # 13000/65 calls + 6500/65 puts
    fut = f._fetch_indmoney_future()
    assert (fut["price"], fut["spot"], fut["oi"]) == (25277.0, 25280.4, 100)


def test_page_has_no_sample_numbers():
    from pathlib import Path
    html = (Path(__file__).resolve().parent.parent / "frontend" / "index.html").read_text(encoding="utf-8")
    for sample in ("1,10,780", "3.53 Billion", "1.20 Cr Contracts", "1.86 Lakh Contracts", "-22.35"):
        assert sample not in html


def test_too_many_requests_is_retried_not_lost(monkeypatch):
    data = {"NSE_1": {"live_price": 105, "prev_close": 100}, "NSE_2": {"live_price": 95, "prev_close": 100}}
    answers = [_R(429), _R(200, payload={"data": data})]
    f = _feed(monkeypatch, lambda url: answers.pop(0) if len(answers) > 1 else answers[0])
    got = f._fetch_indmoney_breadth()
    assert (got["advances"], got["declines"]) == (1, 1)
    monkeypatch.setattr(mod.requests, "get", lambda *a, **k: _R(429))
    assert f._broker_quotes("http://x", {}).status_code == 429   # gives up after two more tries


def test_backup_breadth_allowed_outside_preopen():
    from src.feeds.nse_broad_market_feed import indmoney_breadth_allowed, IST
    import datetime as dt
    at = lambda d, h, m: dt.datetime(2026, 12, d, h, m, tzinfo=IST)
    assert indmoney_breadth_allowed(at(25, 8, 42))     # holiday / weekday morning before the pre-open
    assert indmoney_breadth_allowed(at(24, 11, 0))     # market hours
    assert indmoney_breadth_allowed(at(24, 18, 0))     # evening
    assert indmoney_breadth_allowed(at(26, 9, 5))      # Saturday
    assert not indmoney_breadth_allowed(at(24, 9, 5))  # weekday pre-open 09:00-09:15


def test_index_name_hints_list_lookalike_sector_names():
    text = ("EXCH,SEGMENT,SECURITY_ID\nNSE,NIFTY IT,40000004\nNSE,NIFTY FINSRV25 50,40000050\n"
            "NSE,NIFTY OIL & GAS IDX,40000030\nBSE,BSE OIL,1\n")
    assert NSEBroadMarketFeed._index_name_hints(text) == ["NIFTY FINSRV25 50", "NIFTY OIL & GAS IDX"]


def test_parse_indmoney_short_name_nifty_financial():
    text = "EXCH,SEGMENT,SECURITY_ID\nNSE,Nifty Financial,40000010\n"
    assert NSEBroadMarketFeed._parse_indmoney_indices(text) == {"NIFTY FINANCIAL SERVICES": "NIDX_40000010"}
