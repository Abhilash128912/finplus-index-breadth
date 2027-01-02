"""The all-NSE breadth subtitle names the real source (INDmoney when NSE's site is unavailable). Labels only."""
from pathlib import Path

HTML = (Path(__file__).resolve().parent.parent / "frontend" / "index.html").read_text(encoding="utf-8")


def test_subtitle_has_id_and_follows_universe_name():
    assert 'id="broad-subtitle"' in HTML
    start = HTML.index("const subEl = document.getElementById('broad-subtitle')")
    body = HTML[start:start + 900]
    assert "uni.includes('INDmoney')" in body
    assert "from INDmoney quotes while NSE's site is unavailable" in body
    assert "NSE live analysis, ETFs excluded" in body  # NSE wording kept when NSE answers
