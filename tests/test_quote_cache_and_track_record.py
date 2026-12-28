import datetime

import requests

from src.analytics.regime_log import RegimeLog
from src.feeds import indmoney_market_feed as F


def _feed(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(F.time, "time", lambda: clock[0])
    monkeypatch.setattr(F.time, "sleep", lambda s: None)
    monkeypatch.setattr(F.INDMoneyMarketFeed, "_candles_possible", staticmethod(lambda now=None: False))
    feed = F.INDMoneyMarketFeed(auth_client=object())
    return feed, clock


def _q(price):
    return {"live_price": price, "prev_close": 100.0, "volume": 10, "day_change_percentage": 1.0}


def test_one_missing_stock_does_not_freeze_the_others(monkeypatch):
    feed, clock = _feed(monkeypatch)
    bad = list(feed.nifty_map.values())[-1]["scrip_code"]
    price = [101.0]
    monkeypatch.setattr(feed, "_fetch_quote_chunk", lambda codes: {c: _q(price[0]) for c in codes if c != bad})
    assert len(feed.fetch_index_quotes("NIFTY")) == 49
    price[0] = 105.0
    for _ in range(8):   # 40 s of 5-second cycles
        clock[0] += 5
        rows = feed.fetch_index_quotes("NIFTY")
    assert {r["live_price"] for r in rows} == {105.0}


def test_broker_refusal_keeps_last_quotes_only_for_three_minutes(monkeypatch):
    feed, clock = _feed(monkeypatch)
    monkeypatch.setattr(feed, "_fetch_quote_chunk", lambda codes: {c: _q(101.0) for c in codes})
    feed.fetch_index_quotes("NIFTY")
    monkeypatch.setattr(feed, "_fetch_quote_chunk", lambda codes: {})
    clock[0] += 60
    assert len(feed.fetch_index_quotes("NIFTY")) == 50
    clock[0] += 130
    assert feed.fetch_index_quotes("NIFTY") == []


def test_no_candle_calls_before_open_or_on_weekends():
    possible = F.INDMoneyMarketFeed._candles_possible
    at = lambda d, h, m: datetime.datetime(2026, 12, d, h, m, tzinfo=F.IST)
    assert not possible(at(21, 8, 45)) and not possible(at(20, 11, 0))
    assert possible(at(21, 9, 16)) and possible(at(21, 14, 0))


def test_scorecard_is_refilled_from_the_journal(monkeypatch, tmp_path):
    base = datetime.datetime.now(F.IST).replace(hour=10, minute=0, second=0, microsecond=0) - datetime.timedelta(days=2)
    rows = [{"ts": (base + datetime.timedelta(minutes=5 * i)).isoformat(), "score": 40, "regime": "UPTREND",
             "nifty": 26000 + 10 * i, "adv": 1800, "dec": 900} for i in range(10)]
    rows.append({"ts": base.isoformat(), "score": 1, "regime": "UPTREND", "nifty": 1, "adv": 100, "dec": 300})
    rows.append({"ts": None})

    class R:
        def json(self):
            return rows

    monkeypatch.setattr(requests, "get", lambda *a, **k: R())
    log = RegimeLog(path=str(tmp_path / "r.db"))
    assert log.restore_from_journal() == 10
    assert log.restore_from_journal() == 0   # no duplicates
    up = log.scorecard()["by_regime"][0]
    assert up["regime"] == "UPTREND" and up["right_pct"] == 100.0


def test_a_brief_too_many_requests_does_not_drop_the_rest_of_the_nifty(monkeypatch):
    """A 429 on the 3rd chunk used to start a 30 s pause at once, so the last 20 Nifty stocks were never priced."""
    feed, clock = _feed(monkeypatch)

    class Auth:
        def get_auth_headers(self):
            return {}

    feed.auth_client = Auth()
    calls = []

    class R:
        def __init__(self, code, codes):
            self.status_code, self._codes = code, codes

        def json(self):
            return {"data": {c: _q(101.0) for c in self._codes}}

    def fake_get(url, **k):
        codes = url.split("scrip-codes=")[1].split(",")
        calls.append(codes[0])
        # third request of the cycle is refused once ("too many requests"), then allowed
        return R(429 if len(calls) == 3 else 200, codes)

    monkeypatch.setattr(F, "broker_get", fake_get)
    rows = feed.fetch_index_quotes("NIFTY")
    assert len(rows) == 50
    assert len(feed.fetch_index_quotes("SENSEX")) == 30
