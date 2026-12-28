import datetime

import pytest

from finplus_index_breadth.analytics.index_btst_engine import compute_atm_option, next_expiry

D = datetime.date


@pytest.mark.parametrize("index,today,expiry", [
    ("NIFTY", D(2026, 12, 28), D(2026, 12, 29)),
    ("NIFTY", D(2026, 12, 29), D(2027, 1, 5)),      # expiry day itself: next week
    ("NIFTY", D(2027, 1, 22), D(2027, 1, 25)),      # Tuesday 26 January is a holiday
    ("NIFTY", D(2027, 1, 25), D(2027, 2, 2)),
    ("SENSEX", D(2026, 12, 28), D(2026, 12, 31)),
    ("SENSEX", D(2026, 12, 31), D(2027, 1, 7)),
    ("SENSEX", D(2027, 4, 12), D(2027, 4, 13)),     # Thursday 15 and Wednesday 14 April are both holidays
])
def test_next_expiry(index, today, expiry):
    assert next_expiry(index, today) == expiry


def test_contract_names():
    assert compute_atm_option(25351.7, "NIFTY", D(2026, 12, 28))["contract_symbol"] == "NIFTY 29-DEC-2026 25350 CE"
    assert compute_atm_option(82496.0, "SENSEX", D(2026, 12, 28))["contract_symbol"] == "SENSEX 31-DEC-2026 82500 CE"
