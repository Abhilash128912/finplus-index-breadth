"""A BTST 'qualified' result outside 3:10-3:30 PM is shown as a preview, not as the call (labels only)."""
from pathlib import Path

HTML = (Path(__file__).resolve().parent.parent / "frontend" / "index.html").read_text(encoding="utf-8")


def test_qualified_outside_window_is_labelled_preview():
    start = HTML.index("function renderBTST(")
    body = HTML[start:HTML.index("// Render Gates", start)]
    assert "btst.is_in_evaluation_window === false" in body
    assert "PREVIEW ONLY - NOT THE CALL" in body
    assert "3:10 and 3:30 PM IST" in body
    # inside the window the original wording is kept
    assert "'🟢 BTST CALL QUALIFIED'" in body
    assert "🎯 ACTIVE BTST CONTRACT" in body
