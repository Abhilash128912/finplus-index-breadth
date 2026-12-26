import datetime

from finplus_index_breadth.analytics.breadth_history import BreadthHistory, IST
from finplus_index_breadth.analytics.regime_log import RegimeLog

DAYS = ["2026-12-%02d" % d for d in (1, 2, 3, 4, 7, 8, 9, 10, 11, 14, 15, 16, 17, 18, 21)]
NIGHT = datetime.datetime(2026, 12, 21, 20, 0, tzinfo=IST)


def _row(day, t="15:28", adv=1000, dec=1500):
    return {"ts": f"{day}T{t}:00+05:30", "adv": adv, "dec": dec}


def _filled(skip=()):
    h = BreadthHistory()
    h.add_rows([_row(d) for d in DAYS if d not in skip])
    return h


def test_ten_days_added_together_and_compared():
    h = _filled()
    h.add_rows([_row("2026-12-21", "15:29", 2500, 500)])
    s = h.summary(DAYS, NIGHT)
    assert s["days_counted"] == 10 and s["rising_pct"] == round(100 * 11500 / 25500, 1)
    assert s["ratio"] == round(11500 / 14000, 2) and s["before_rising_pct"] == 40.0 and s["change"] == "STRONGER"
    assert s["as_of_day"] == "2026-12-21" and s["as_of_time"] == "15:29" and s["used_in_score"] is False


def test_missing_day_is_a_gap_not_an_older_day():
    s = _filled(skip=("2026-12-16",)).summary(DAYS, NIGHT)
    assert len(s["days"]) == 10 and s["days"][0]["day"] == "2026-12-08" and s["days_counted"] == 9
    gap = next(d for d in s["days"] if d["day"] == "2026-12-16")
    assert "advances" not in gap and gap["reason"]


def test_too_many_gaps_is_no_data():
    s = _filled(skip=DAYS[-3:]).summary(DAYS, NIGHT)
    assert s["rising_pct"] is None and s["ratio"] is None and s["change"] is None


def test_stuck_early_and_small_counts_are_not_closing_counts():
    h = _filled(skip=("2026-12-15", "2026-12-16", "2026-12-17"))
    h.add_rows([_row("2026-12-15", f"15:{m:02d}", 1373, 1474) for m in range(0, 30, 5)])
    h.add_rows([_row("2026-12-16", "14:55"), _row("2026-12-17", adv=200, dec=300)])
    assert [d["day"] for d in h.summary(DAYS, NIGHT)["days"] if "advances" not in d] == DAYS[-5:-2]


def test_today_counts_only_after_the_close_and_holidays_are_skipped():
    h = _filled()
    h.add_rows([_row("2026-12-05")])   # a Saturday: not a Nifty day
    noon = datetime.datetime(2026, 12, 21, 15, 20, tzinfo=IST)
    assert h.summary(DAYS[:-1], noon)["as_of_day"] == "2026-12-18"
    assert h.summary(DAYS[:-1], NIGHT)["as_of_day"] == "2026-12-21"
    assert all(d["day"] != "2026-12-05" for d in h.summary(DAYS, NIGHT)["days"])


def test_empty_is_no_data():
    s = BreadthHistory().summary([], NIGHT)
    assert s["rising_pct"] is None and s["days"] == [] and s["as_of_day"] is None


def test_log_feeds_history_from_live_and_from_the_journal(tmp_path, monkeypatch):
    import requests
    log = RegimeLog(str(tmp_path / "r.db"))
    log.breadth_history = h = BreadthHistory()
    log.record({"regime": "CHOPPY", "trend": {"score": 1}, "metrics": {"nifty_spot": 25000, "broad_market_advances": 1200,
               "broad_market_declines": 1300}}, now=datetime.datetime(2026, 12, 21, 15, 29, tzinfo=IST))

    class R:
        def json(self):
            return [dict(_row("2026-12-18"), nifty=25000, regime="CHOPPY", score=0)]

    monkeypatch.setattr(requests, "get", lambda *a, **k: R())
    log.restore_from_journal()
    assert [d["day"] for d in h.summary([], NIGHT)["days"]] == ["2026-12-18", "2026-12-21"]
