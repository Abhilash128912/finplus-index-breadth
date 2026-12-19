"""The 3-second /api/breadth poll must carry the BTST result, or the page shows placeholder text."""


def test_breadth_endpoint_includes_btst(monkeypatch):
    from fastapi.testclient import TestClient
    from finplus_index_breadth.api import server

    fake = {"status": "NO_TRADE", "is_qualified": False, "reasons": ["gate A failed"], "passed_gates": ["gate B"]}
    monkeypatch.setattr(server.scheduler, "latest_btst_result", fake, raising=False)
    monkeypatch.setattr(server.scheduler, "ensure_scheduler_running", lambda: None, raising=False)

    data = TestClient(server.app).get("/api/breadth").json()
    assert data["btst"] == fake
