"""The 3-second /api/breadth poll must carry the BTST result, or the page shows placeholder text."""


def test_breadth_endpoint_includes_btst(monkeypatch):
    from fastapi.testclient import TestClient
    from finplus_index_breadth.api import server

    fake = {"status": "NO_TRADE", "is_qualified": False, "reasons": ["gate A failed"], "passed_gates": ["gate B"]}
    monkeypatch.setattr(server.scheduler, "latest_btst_result", fake, raising=False)
    monkeypatch.setattr(server.scheduler, "ensure_scheduler_running", lambda: None, raising=False)

    data = TestClient(server.app).get("/api/breadth").json()
    assert data["btst"] == fake


def test_broad_market_veto_text_uses_real_share():
    from finplus_index_breadth.analytics.index_btst_engine import IndexBTSTEngine

    bm = {"broad_market": {"advances": 1420, "declines": 1449, "unchanged": 42, "advance_decline_ratio": 0.98}}
    out = IndexBTSTEngine.evaluate_btst({}, {}, broad_market=bm)
    veto = [r for r in out.get("reasons", []) if r.startswith("BROAD MARKET VETO")]
    assert veto, out.get("reasons")
    assert "49.8% of NSE stocks fell" in veto[0]
    assert "60%" not in veto[0] and "heavily" not in veto[0]


def test_wabi_gate_text_shows_sign_once():
    """A negative WABI must read '-0.41', not the confusing '+-0.41'."""
    from finplus_index_breadth.analytics.index_btst_engine import IndexBTSTEngine

    out = IndexBTSTEngine.evaluate_btst({"wabi_score": -0.411}, {})
    gate = [r for r in out.get("reasons", []) if r.startswith("Nifty WABI")]
    assert gate, out.get("reasons")
    assert "(-0.41)" in gate[0] and "+-" not in gate[0]


def test_btst_does_not_crash_when_all_nse_counts_missing():
    """Before 09:15 / when NSE is blocked the all-NSE counts are None. BTST must not crash
    (it used to raise "'>=' not supported between NoneType and float"), and must not qualify."""
    from finplus_index_breadth.analytics.index_btst_engine import IndexBTSTEngine

    bm = {"broad_market": {"advances": None, "declines": None, "unchanged": None, "advance_decline_ratio": None}}
    out = IndexBTSTEngine.evaluate_btst({"wabi_score": 0.6, "stocks_above_vwap_pct": 80.0,
                                         "volume_thrust_pct": 70.0,
                                         "heavyweights": {k: "ABOVE_VWAP" for k in "ABCDE"}}, {}, broad_market=bm)
    assert out["is_qualified"] is False
    assert any("All-NSE" in r and "not available" in r for r in out["reasons"]), out["reasons"]
