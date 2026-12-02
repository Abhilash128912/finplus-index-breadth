import datetime

from src.analytics import trend_extras
from src.analytics.regime_log import RegimeLog

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def test_breadth_momentum_scores_improvement():
    m = trend_extras.BreadthMomentum()
    t0 = datetime.datetime(2026, 12, 2, 10, 0, tzinfo=IST).timestamp()  # a Wednesday, in session
    m.add(1000, 1800, 2900, now=t0)
    m.add(1300, 1500, 2900, now=t0 + 31 * 60)
    r = m.evaluate(now=t0 + 31 * 60)
    assert r["change_pct"] == round(100 * 600 / 2900, 1) and r["points"] == 10


def test_sector_and_oi_points():
    assert trend_extras.sector_points([{"change_pct": 1}] * 6 + [{"change_pct": -1}])["points"] == 5
    assert trend_extras.sector_points([{"change_pct": -1}] * 6 + [{"change_pct": 1}])["points"] == -5
    assert trend_extras.oi_change_points({"ce_oi_change": 100, "pe_oi_change": 500})["points"] == 5
    assert trend_extras.oi_change_points({"ce_oi_change": 500, "pe_oi_change": 100})["points"] == -5


def test_nifty_structure_opening_range_and_average():
    ns = trend_extras.NiftyStructure(auth_client=None)
    day = datetime.datetime(2026, 12, 2, 9, 15, tzinfo=IST)
    candles = []
    for i in range(30):
        t = day + datetime.timedelta(minutes=5 * i)
        p = 26000 + i * 5
        candles.append({"ts": t.timestamp() * 1000, "o": p, "h": p + 3, "l": p - 3, "c": p})
    ns._candles, ns._ts = candles, 1e18
    r = ns.evaluate(26200, now=day + datetime.timedelta(hours=2, minutes=30))
    assert r["points"] == 15 and "above opening range" in r["notes"]


def test_regime_log_scorecard(tmp_path):
    log = RegimeLog(path=str(tmp_path / "r.db"))
    t = datetime.datetime(2026, 12, 2, 10, 0, tzinfo=IST)
    def res(spot, regime="UPTREND"):
        return {"data_status": "OK", "regime": regime, "trend": {"score": 40}, "metrics": {"nifty_spot": spot, "broad_market_advances": 900, "broad_market_declines": 1900}}
    for i, spot in enumerate([26000, 26010, 26020, 26030, 26040, 26050, 26060, 26070]):
        log._last = 0
        log.record(res(spot), now=t + datetime.timedelta(minutes=5 * i))
    card = log.scorecard(days=3650)
    up = card["by_regime"][0]
    assert up["regime"] == "UPTREND" and up["right_pct"] == 100.0 and up["calls"] >= 1
    log._last = 0   # a 500-stock fallback reading is not saved
    assert log.record({"data_status": "OK", "regime": "UPTREND", "trend": {"score": 40},
                       "metrics": {"nifty_spot": 1, "broad_market_advances": 120, "broad_market_declines": 380}},
                      now=t + datetime.timedelta(hours=2)) is False
