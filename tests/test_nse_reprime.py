"""NSE 401/403 (expired Akamai cookies) -> fresh cookies and one retry, at most once a minute."""
from src.feeds.nse_broad_market_feed import NSEBroadMarketFeed


class _Resp:
    def __init__(self, code, payload=None):
        self.status_code, self._p = code, payload

    def json(self):
        return self._p


class _Session:
    def __init__(self, codes):
        self.codes, self.calls = list(codes), []

        class _Jar:
            def clear(self_inner):
                self.calls.append("clear")
        self.cookies = _Jar()

    def get(self, url, headers=None, timeout=None):
        self.calls.append(url)
        if url == NSEBroadMarketFeed.BASE_URL:
            return _Resp(200)
        code = self.codes.pop(0)
        return _Resp(code, {"data": []} if code == 200 else None)


def _feed(codes):
    f = NSEBroadMarketFeed()
    f.session = _Session(codes)
    return f


def test_403_reprimes_and_retries_once():
    f = _feed([403, 200])
    r = f._nse_fetch_into_cache(f"{f.BASE_URL}/api/allIndices")
    assert r.status_code == 200
    assert "clear" in f.session.calls and f.BASE_URL in f.session.calls


def test_reprime_is_rate_limited():
    f = _feed([403, 403, 403])
    assert f._nse_fetch_into_cache(f"{f.BASE_URL}/api/allIndices").status_code == 599
    # Second blocked call within a minute: no new re-prime, no retry
    assert f._nse_fetch_into_cache(f"{f.BASE_URL}/api/marketStatus").status_code == 599
    assert f.session.calls.count(f.BASE_URL) == 1 and not f.session.codes


def test_ok_call_does_not_reprime():
    f = _feed([200])
    assert f._nse_fetch_into_cache(f"{f.BASE_URL}/api/allIndices").status_code == 200
    assert "clear" not in f.session.calls
