"""Render free plan allows 5 GB/month outbound: responses must be compressed and the dashboard
must not refresh at full speed in hidden tabs or outside market hours."""
from pathlib import Path

from fastapi.testclient import TestClient

from src.api.server import app

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"


def test_large_responses_are_gzipped():
    client = TestClient(app)  # no context manager: background scheduler not started
    r = client.get("/static/index.html", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers.get("content-encoding") == "gzip"


def test_dashboard_polls_are_throttled():
    for name in ("index.html", "floater.html"):
        html = (FRONTEND / name).read_text(encoding="utf-8")
        assert "function pollDue(" in html, name
        assert "document.hidden" in html, name
        assert "setInterval(pollLiveBreadth, 3000)" not in html, name
        assert "setInterval(pollIndexLive, 2000)" not in html, name
        assert "setInterval(update, 3000)" not in html, name
