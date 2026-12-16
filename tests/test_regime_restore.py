import requests

from finplus_index_breadth.analytics.market_regime_engine import *  # noqa: F401,F403
from finplus_index_breadth.analytics import market_regime_engine as M


def _manager_class():
    return next(c for c in vars(M).values() if isinstance(c, type) and hasattr(c, "restore_from_journal"))


class _Resp:
    def __init__(self, rows):
        self.rows = rows

    def json(self):
        return self.rows


def test_restart_takes_the_last_recorded_trend(monkeypatch, tmp_path):
    monkeypatch.setenv("RENDER", "1")
    rows = [{"regime": "UPTREND"}, {"regime": "STRONG_DOWNTREND"}, {"regime": "UNKNOWN"}]
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp(rows))
    m = _manager_class()(state_file=tmp_path / "none.json")
    assert m.current_regime == "STRONG_DOWNTREND" and m.last_alerted_regime == "STRONG_DOWNTREND"


def test_journal_down_keeps_the_default(monkeypatch, tmp_path):
    monkeypatch.setenv("RENDER", "1")

    def boom(*a, **k):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(requests, "get", boom)
    assert _manager_class()(state_file=tmp_path / "none.json").current_regime == "CHOPPY"
