"""
Trend engine v2: daily trend + range filter, Nifty index call, smoother scoring and data guards.
"""

import datetime

from src.analytics import daily_trend
from src.analytics.market_regime_engine import MarketRegimeEngine, MarketRegimeStateManager
from src.analytics.trend_extras import index_call_score, BreadthMomentum

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def _candles(closes, spread=0.4):
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        hi = max(prev, c) * (1 + spread / 100)
        lo = min(prev, c) * (1 - spread / 100)
        out.append({"ts": i, "o": prev, "h": hi, "l": lo, "c": c})
        prev = c
    return out


# ---------------- daily trend + range filter ----------------

def test_steady_rally_is_trending_up_and_scores_points():
    closes = [20000 * (1.004 ** i) for i in range(60)]
    res = daily_trend.assess(_candles(closes, spread=0.2))
    assert res["is_range"] is False
    assert res["choppiness"] < 61.8
    assert res["bias"] > 0.8
    assert res["points"] == 10
    assert res["label"] == "UP"


def test_sideways_market_is_flagged_as_range_with_no_points():
    closes = [25800 + (150 if i % 2 else -150) for i in range(60)]
    res = daily_trend.assess(_candles(closes, spread=0.3))
    assert res["choppiness"] >= 61.8
    assert res["is_range"] is True
    assert res["points"] == 0


def test_steady_fall_scores_negative():
    closes = [26000 - 100 * i for i in range(60)]
    res = daily_trend.assess(_candles(closes, spread=0.2))
    assert res["points"] == -10
    assert res["label"] == "DOWN"


def test_too_few_days_scores_nothing():
    res = daily_trend.assess(_candles([25000 + i for i in range(10)]))
    assert res["points"] == 0 and res["label"] == "UNAVAILABLE"


def test_adx_ramp_matches_alphapulse():
    assert daily_trend.adx_strength(0) == 0.35
    assert daily_trend.adx_strength(10) == 0.35 + 0.5 * 0.65
    assert daily_trend.adx_strength(40) == 1.0


# ---------------- range mode in the regime ----------------

def test_range_mode_needs_a_stronger_score_to_call_a_trend():
    z = MarketRegimeStateManager.compute_hysteresis_zone
    assert z(35, "CHOPPY", False, range_mode=False) == "UPTREND"
    assert z(35, "CHOPPY", False, range_mode=True) == "CHOPPY"
    assert z(55, "CHOPPY", False, range_mode=True) == "UPTREND"
    assert z(-55, "CHOPPY", False, range_mode=True) == "DOWNTREND"
    assert z(70, "CHOPPY", False, range_mode=True) == "UPTREND"
    assert z(80, "CHOPPY", False, range_mode=True) == "STRONG_UPTREND"
    # a trend already called is held by the normal exits
    assert z(20, "UPTREND", False, range_mode=True) == "UPTREND"
    # and the normal thresholds are back outside range mode
    assert z(65, "CHOPPY", False, range_mode=False) == "STRONG_UPTREND"


def test_new_regime_must_hold_two_minutes(tmp_path):
    mgr = MarketRegimeStateManager(state_file=tmp_path / "s.json", confirmation_count=3,
                                   cooldown_seconds=900, min_confirm_seconds=120)
    t = datetime.datetime(2026, 12, 14, 11, 0, tzinfo=IST)
    for i in range(3):  # three quick cycles are no longer enough
        step = mgr.process_evaluation(40, now_dt=t + datetime.timedelta(seconds=5 * i))
    assert step["current_regime"] == "CHOPPY"
    step = mgr.process_evaluation(40, now_dt=t + datetime.timedelta(seconds=125))
    assert step["current_regime"] == "UPTREND"


def test_smoothing_damps_a_single_spike(tmp_path):
    mgr = MarketRegimeStateManager(state_file=tmp_path / "s.json")
    t = datetime.datetime(2026, 12, 14, 11, 0, tzinfo=IST)
    for i in range(20):
        mgr.smooth("cti", 0, t + datetime.timedelta(seconds=5 * i))
    spiked = mgr.smooth("cti", 80, t + datetime.timedelta(seconds=105))
    assert spiked < 5  # one 5-second spike moves the smoothed score only a little
    # a sustained move gets through within ~10 minutes
    v = spiked
    for i in range(1, 121):
        v = mgr.smooth("cti", 80, t + datetime.timedelta(seconds=105 + 5 * i))
    assert v > 65


# ---------------- Nifty index call ----------------

def test_index_call_score_up_down_and_none():
    up = {"dev_from_avg_pct": 0.2, "momentum_30m_pct": 0.25, "notes": ["above opening range", "above rising 20-EMA"]}
    assert index_call_score(up) == 100
    down = {"dev_from_avg_pct": -0.1, "momentum_30m_pct": -0.1, "notes": ["inside opening range"]}
    assert index_call_score(down) == round(-40 * 0.1 / 0.15 - 30 * 0.5)
    assert index_call_score({}) is None


def test_index_call_hold_band(tmp_path):
    mgr = MarketRegimeStateManager(state_file=tmp_path / "s.json")
    t = datetime.datetime(2026, 12, 14, 11, 0, tzinfo=IST)
    assert mgr.update_index_call(45, t) == "UP"
    assert mgr.update_index_call(25, t) == "UP"        # held inside the band
    assert mgr.update_index_call(10, t) == "SIDEWAYS"  # back to sideways under 20
    assert mgr.update_index_call(45, t, range_mode=True) == "SIDEWAYS"  # range mode needs 60
    assert mgr.update_index_call(-65, t, range_mode=True) == "DOWN"


def _inputs(adv=1600, dec=400, spot=25250.0, wabi=0.68, price=None):
    bm = {
        "is_market_open": True, "nifty_spot": spot, "sensex_spot": 82100.0, "tick_age": 1.0, "data_status": "OK",
        "vix": {"value": 13.0, "change_pct": -1.0},
        "broad_market": {"advances": adv, "declines": dec, "advance_decline_ratio": round(adv / max(dec, 1), 2),
                         "total_stocks": adv + dec},
        "segments": {"nifty_500": {"advances": 250, "declines": 250}},
        "trend_extras": {"price": price or {}, "total_points": 0},
    }
    nb = {"status": "LIVE", "advances": 40, "declines": 10, "wabi_score": wabi, "stocks_above_vwap_pct": 80.0,
          "heavyweights": {"A": "ABOVE_VWAP", "B": "ABOVE_VWAP", "C": "ABOVE_VWAP", "D": "ABOVE_VWAP", "E": "ABOVE_VWAP"}}
    sb = {"status": "LIVE", "advances": 25, "declines": 5, "wabi_score": 0.6}
    return nb, sb, bm


def test_divergent_day_still_gives_a_nifty_call(tmp_path):
    """Like 11 Dec: Nifty rising, most stocks falling -> regime CHOPPY/DIVERGENT, but the index call is UP."""
    MarketRegimeEngine.reset_state_manager(tmp_path / "s.json")
    price = {"dev_from_avg_pct": 0.3, "momentum_30m_pct": 0.3, "notes": ["above opening range", "above rising 20-EMA"]}
    t = datetime.datetime(2026, 12, 11, 13, 0, tzinfo=IST)
    res = None
    for i in range(5):
        nb, sb, bm = _inputs(adv=1000 + i, dec=1800 - i, spot=25900 + i, price=price)
        res = MarketRegimeEngine.evaluate_regime(nb, sb, bm, now_dt=t + datetime.timedelta(seconds=60 * i))
    assert res["trend"]["is_divergence"] is True
    assert res["regime"] == "CHOPPY_DIVERGENT"
    assert res["index_call"]["call"] == "UP"
    assert "NIFTY CALLS" in res["options_directive"]["action"]


# ---------------- data guards ----------------

def test_bad_tick_is_held_once_then_real_move_accepted(tmp_path):
    MarketRegimeEngine.reset_state_manager(tmp_path / "s.json")
    t = datetime.datetime(2026, 12, 4, 10, 0, tzinfo=IST)
    nb, sb, bm = _inputs(spot=25620.0)
    assert MarketRegimeEngine.evaluate_regime(nb, sb, bm, now_dt=t)["data_status"] != "SUSPECT_TICK"
    nb, sb, bm = _inputs(spot=25460.2)  # -0.63% in 5 seconds
    res = MarketRegimeEngine.evaluate_regime(nb, sb, bm, now_dt=t + datetime.timedelta(seconds=5))
    # the last good call is shown again (not UNKNOWN), so the Stock Scanner sees no outage
    assert res.get("suspect_tick") is True and res["should_alert"] is False
    assert res["regime"] != "UNKNOWN" and res["metrics"]["nifty_spot"] == 25620.0
    nb, sb, bm = _inputs(spot=25618.0)  # back to normal: the print was bad
    assert not MarketRegimeEngine.evaluate_regime(nb, sb, bm, now_dt=t + datetime.timedelta(seconds=10)).get("suspect_tick")
    # a genuine fast move is held once, then accepted when the next reading confirms it
    nb, sb, bm = _inputs(spot=25480.0)
    assert MarketRegimeEngine.evaluate_regime(nb, sb, bm, now_dt=t + datetime.timedelta(seconds=15)).get("suspect_tick")
    nb, sb, bm = _inputs(spot=25470.0)
    res = MarketRegimeEngine.evaluate_regime(nb, sb, bm, now_dt=t + datetime.timedelta(seconds=20))
    assert not res.get("suspect_tick") and res["metrics"]["nifty_spot"] == 25470.0


def test_bad_tick_with_no_earlier_call_reports_no_reliable_data(tmp_path):
    MarketRegimeEngine.reset_state_manager(tmp_path / "s.json")
    MarketRegimeEngine._last_spot, MarketRegimeEngine._last_spot_ts = 25620.0, datetime.datetime(2026, 12, 4, 10, 0, tzinfo=IST).timestamp()
    nb, sb, bm = _inputs(spot=25460.2)
    res = MarketRegimeEngine.evaluate_regime(nb, sb, bm, now_dt=datetime.datetime(2026, 12, 4, 10, 0, 5, tzinfo=IST))
    assert res["data_status"] == "SUSPECT_TICK" and res["regime"] == "UNKNOWN"


def test_frozen_breadth_is_left_out(tmp_path):
    MarketRegimeEngine.reset_state_manager(tmp_path / "s.json")
    t = datetime.datetime(2026, 12, 4, 10, 0, tzinfo=IST)
    res = None
    for i in range(0, 400, 30):  # same counts for over 5 minutes
        nb, sb, bm = _inputs(adv=1373, dec=1474, spot=25600 + i * 0.01)
        res = MarketRegimeEngine.evaluate_regime(nb, sb, bm, now_dt=t + datetime.timedelta(seconds=i))
    assert res["breadth_frozen"] is True
    assert res["data_status"] == "PARTIAL"
    assert res["trend"]["is_divergence"] is False
    nb, sb, bm = _inputs(adv=1380, dec=1470, spot=25604)
    res = MarketRegimeEngine.evaluate_regime(nb, sb, bm, now_dt=t + datetime.timedelta(seconds=420))
    assert res["breadth_frozen"] is False


def test_breadth_momentum_is_a_smooth_ramp():
    bm = BreadthMomentum()
    base = datetime.datetime(2026, 12, 14, 10, 0, tzinfo=IST).timestamp()
    bm.add(1400, 1400, 2800, now=base)
    bm.add(1442, 1358, 2800, now=base + 31 * 60)  # net +84 = +3% of stocks
    assert bm.evaluate(now=base + 31 * 60)["points"] == 5
