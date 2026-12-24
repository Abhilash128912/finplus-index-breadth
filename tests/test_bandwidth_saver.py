"""Render free plan allows 5 GB/month outbound: responses must be compressed and the dashboard
must not refresh at full speed in hidden tabs or outside market hours."""
import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from src.api.server import app

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"


def test_large_responses_are_gzipped():
    client = TestClient(app)  # no context manager: background scheduler not started
    r = client.get("/static/index.html", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers.get("content-encoding") == "gzip"


def test_dashboard_polls_are_throttled():
    for name in ("index.html", "floater.html"):
        html = (FRONTEND / name).read_text(encoding="utf-8")
        assert "function pollDue(" in html, name
        assert "document.hidden" in html, name
        assert "setInterval(pollLiveBreadth, 3000)" not in html, name
        assert "setInterval(pollIndexLive, 2000)" not in html, name
        assert "setInterval(update, 3000)" not in html, name


def _at(day, h, m, s=0):
    from src.scheduler import market_scheduler as S
    return datetime.datetime(2026, 12, day, h, m, s, tzinfo=S.IST)


def test_refresh_only_on_weekdays_0845_to_1545():
    from src.scheduler import market_scheduler as S
    assert all(S.refresh_due(_at(24, h, m), 9999) for h, m in ((8, 45), (11, 0), (15, 45)))
    assert not any(S.refresh_due(_at(24, h, m), 9999) for h, m in ((15, 46), (23, 0), (3, 0), (8, 44)))
    assert not S.refresh_due(_at(26, 11, 0), 9999) and not S.refresh_due(_at(27, 11, 0), 9999)   # weekend
    assert S.refresh_due(_at(26, 11, 0), 10)            # after a restart the page is filled once
    assert S.idle_seconds(_at(24, 8, 44, 40)) == 20 and S.idle_seconds(_at(24, 23, 0)) == 60


def test_loop_stops_at_night_keeps_last_figures_and_resumes(monkeypatch):
    import asyncio
    from src.scheduler import market_scheduler as S
    clock = [_at(24, 15, 44, 50)]
    refreshed = []

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]

    m = S.MarketScheduler(feed=type("F", (), {"auth_client": None})(), broad_feed=object(), dispatcher=object())
    m._started_at = 0.0

    def refresh():
        refreshed.append(clock[0])
        m.latest_broad_market = {"nifty_spot": 25000.0}
        return {}

    async def sleep(seconds):
        clock[0] += datetime.timedelta(seconds=seconds)
        if clock[0] > _at(25, 8, 45, 12):
            m.stop()

    monkeypatch.setattr(S.datetime, "datetime", Clock)
    monkeypatch.setattr(S.asyncio, "sleep", sleep)
    monkeypatch.setattr(m, "refresh_breadth", refresh)
    asyncio.run(m.run_loop())
    night = [t for t in refreshed if _at(24, 15, 45, 1) < t < _at(25, 8, 45)]
    assert refreshed[0] == _at(24, 15, 44, 50) and night == []
    assert _at(25, 8, 45) in refreshed                  # starts again exactly at 08:45
    assert m.latest_broad_market["nifty_spot"] == 25000.0


def test_nse_page_refused_twice_is_left_alone_for_five_minutes(monkeypatch):
    from src.feeds import nse_broad_market_feed as N
    clock, calls, code = [10000.0], [], [403]
    monkeypatch.setattr(N.time, "time", lambda: clock[0])
    f = N.NSEBroadMarketFeed()

    class R:
        headers = {}

        def __init__(self):
            self.status_code = code[0]

        def json(self):
            return {"data": []}

    monkeypatch.setattr(f, "_reprime_after_block", lambda: False)
    monkeypatch.setattr(f.session, "get", lambda url, **k: calls.append(url) or R())
    url = f.BASE_URL + "/api/allIndices"
    for _ in range(20):      # 100 s of 5-second cycles
        assert f._nse_get(url).status_code != 200
        clock[0] += 5
    assert len(calls) == 2
    code[0] = 200
    clock[0] += 300          # asks again after the pause and recovers at once
    assert f._nse_get(url).status_code == 200


def test_broker_calls_share_one_connection_and_retry_a_dead_one(monkeypatch):
    import pytest
    import requests
    from src.feeds import indmoney_market_feed as F
    calls, errors = [], [requests.ConnectionError("closed")]

    def get(url, **k):
        calls.append(url)
        if errors:
            raise errors.pop()
        return "ok"

    monkeypatch.setattr(F._broker_session, "get", get)
    assert F.broker_get("https://x") == "ok" and len(calls) == 2
    errors.append(requests.ReadTimeout("slow"))
    with pytest.raises(requests.Timeout):
        F.broker_get("https://x")
    assert len(calls) == 3   # a slow answer is not asked for twice
