"""The page is told today's holiday, so it does not call a closed day a regular session."""
import datetime

from finplus_core.utils import market_calendar as C
from src.api import server


def test_page_is_told_the_holiday(monkeypatch):
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d")
    monkeypatch.setattr(C, "NSE_HOLIDAYS", {today: "Test Day"})
    assert server._today_holiday() == "Test Day"
    monkeypatch.setattr(C, "NSE_HOLIDAYS", {})
    assert server._today_holiday() == ""
