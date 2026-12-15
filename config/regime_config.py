"""
FinPlus+ Market Regime Configuration Constants
================================================
Centralized thresholds, hysteresis bands, confirmation rules, and alert cooldown parameters.
"""

from pathlib import Path

# Hysteresis Bands: (enter_threshold, exit_threshold)
# STRONG_UPTREND: enter >= 60, exit < 50 (band 50-59 retains current)
STRONG_UPTREND_ENTER = 60
STRONG_UPTREND_EXIT = 50

# UPTREND: enter >= 25, exit < 15 (band 15-24 retains current)
UPTREND_ENTER = 25
UPTREND_EXIT = 15

# DOWNTREND: enter <= -25, exit > -15 (band -24 to -15 retains current)
DOWNTREND_ENTER = -25
DOWNTREND_EXIT = -15

# STRONG_DOWNTREND: enter <= -60, exit > -50 (band -59 to -50 retains current)
STRONG_DOWNTREND_ENTER = -60
STRONG_DOWNTREND_EXIT = -50

# Confirmation Count: consecutive evaluations required to confirm a new regime
REGIME_CONFIRMATION_COUNT = 3

# Alert Cooldown: suppress further alerts for 15 minutes unless jumping 2+ levels
REGIME_ALERT_COOLDOWN_SECONDS = 900  # 15 minutes

# Market Hours (IST)
MARKET_OPEN_HOUR = 9
MARKET_OPEN_MINUTE = 15
MARKET_CLOSE_HOUR = 15
MARKET_CLOSE_MINUTE = 30

# State persistence path
DEFAULT_REGIME_STATE_PATH = Path(__file__).resolve().parent / "regime_state.json"

# Numeric level hierarchy for multi-level jump calculation
REGIME_LEVELS = {
    "UNKNOWN": 0,
    "STRONG_DOWNTREND": -2,
    "DOWNTREND": -1,
    "CHOPPY": 0,
    "CHOPPY_DIVERGENT": 0,
    "UPTREND": 1,
    "STRONG_UPTREND": 2,
}

REGIME_LABELS = {
    "UNKNOWN": "UNKNOWN (NO RELIABLE DATA)",
    "STRONG_UPTREND": "STRONG UPTREND (ALL-PILLAR CONFLUENCE)",
    "UPTREND": "UPTREND (MODERATE BULL BIAS)",
    "CHOPPY": "CHOPPY / RANGEBOUND (SIDEWAYS)",
    "CHOPPY_DIVERGENT": "CHOPPY / DIVERGENT (NARROW BLUECHIP RALLY)",
    "DOWNTREND": "DOWNTREND (BEAR DISTRIBUTION)",
    "STRONG_DOWNTREND": "STRONG DOWNTREND (ALL-MARKET LIQUIDATION)",
}

# ---------------------------------------------------------------------------
# Trend engine v2 (Dec 2026): steadier calls, a range filter and data guards
# ---------------------------------------------------------------------------
# Score smoothing: the regime is judged on a time-weighted average of the raw score
# (time constant in seconds), so one noisy 5-second cycle cannot flip it.
SCORE_SMOOTHING_SECONDS = 300

# A new regime must hold for this long (as well as N cycles) before it is confirmed.
# With a 5-second poll, N=3 alone was only 15 seconds and caused 10+ flips a day.
REGIME_MIN_CONFIRM_SECONDS = 120

# Range filter: when Nifty's 10-day Choppiness Index is at or above this level the market is
# moving sideways, and a trend call needs much stronger evidence (borrowed from AlphaPulse's
# idea of a daily-trend filter; 61.8 is the usual sideways line for this index).
CHOPPINESS_RANGE_LEVEL = 61.8
RANGE_MODE_TREND_ENTER = 50     # instead of +/-25
RANGE_MODE_STRONG_ENTER = 75    # instead of +/-60

# Daily trend points (AlphaPulse-style EMA/MACD/DI votes with its smooth ADX ramp).
# Only used when the market is NOT in a range; small weight, it lags.
DAILY_TREND_MAX_POINTS = 10

# Bad-tick guard: a Nifty spot jump bigger than this within BAD_TICK_WINDOW_SECONDS is held
# until the next reading confirms it.
BAD_TICK_JUMP_PCT = 0.4
BAD_TICK_WINDOW_SECONDS = 180

# Frozen-breadth guard: during market hours NSE advances/declines change every minute.
# If they stay exactly the same this long, the feed is stuck and breadth is left out of the score.
FROZEN_BREADTH_SECONDS = 300

# Nifty index call (separate from the all-stock regime, so a weak broad market cannot block it).
INDEX_CALL_ENTER = 40
INDEX_CALL_EXIT = 20
