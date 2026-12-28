import datetime

import pytest

from finplus_index_breadth.feeds.nse_broad_market_feed import indmoney_breadth_allowed, is_regular_nse_market_open
from finplus_core.utils.market_calendar import is_trading_day
from finplus_index_breadth.scheduler.market_scheduler import refresh_due

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


@pytest.mark.parametrize("day,trades", [((2027, 1, 26), False), ((2026, 12, 25), False), ((2027, 1, 1), True),
                                        ((2027, 1, 27), True), ((2027, 3, 22), False), ((2027, 3, 23), True), ((2027, 1, 30), False)])
def test_holidays_are_closed_and_normal_days_open(day, trades):
    now = datetime.datetime(*day, 11, 0, tzinfo=IST)
    assert is_trading_day(now) is trades
    assert is_regular_nse_market_open(now) is trades
    assert refresh_due(now, 10_000) is trades


def test_last_session_is_still_shown_on_a_holiday_morning():
    assert indmoney_breadth_allowed(datetime.datetime(2027, 1, 26, 9, 5, tzinfo=IST))
    assert not indmoney_breadth_allowed(datetime.datetime(2027, 1, 27, 9, 5, tzinfo=IST))
