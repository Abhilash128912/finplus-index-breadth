from src.feeds.nse_broad_market_feed import NSEBroadMarketFeed


class R:
    def __init__(self, j, code=200):
        self._j, self.status_code = j, code

    def json(self):
        return self._j


def rows(*items):
    return [{"symbol": s, "series": ser} for s, ser in items]


def test_counts_main_board_equities_only_and_caches(monkeypatch):
    f = NSEBroadMarketFeed()
    data = {
        "/api/live-analysis-advance": {"advance": {"data": rows(("TCS", "EQ"), ("ABC", "BE"), ("NIFTYBEES", "EQ"), ("SMEX", "SM"), ("GS1", "GS"))}},
        "/api/live-analysis-decline": {"decline": {"data": rows(("INFY", "EQ"), ("XYZ", "BZ"), ("GOLDETF", "EQ"))}},
        "/api/live-analysis-unchanged": {"Unchange": {"data": rows(("ITC", "EQ"))}},
    }
    calls = []
    monkeypatch.setattr(f.session, "get", lambda url, **k: calls.append(url) or R(data[url.replace(f.BASE_URL, "")]))
    b = f._fetch_exchange_breadth()
    assert (b["advances"], b["declines"], b["unchanged"]) == (2, 2, 1)
    f._fetch_exchange_breadth()
    assert len(calls) == 3  # second call served from the 60 s cache
