"""The page's live connection: one socket at a time, and no 'RECONNECTING' flash on a quick tab switch or a short drop.
Runs the page's own code in Node with a stand-in WebSocket."""
import shutil
import subprocess
from pathlib import Path

import pytest

HTML = (Path(__file__).resolve().parent.parent / "frontend" / "index.html").read_text(encoding="utf-8")

HARNESS = r"""
const { mock } = require('node:test');
const assert = require('node:assert');
mock.timers.enable({ apis: ['setTimeout', 'setInterval', 'Date'] });
const els = {}, sockets = [], shown = [];
const document = { hidden: false, handlers: {}, addEventListener(n, f) { this.handlers[n] = f; },
  getElementById(id) { return els[id] ||= { set textContent(v) { if (id === 'ws-status') shown.push(v); } }; } };
const window = { location: { protocol: 'https:', host: 'x' } };
class WebSocket {
  constructor() { this.readyState = 0; sockets.push(this);
    setTimeout(() => { if (this.readyState === 0) { this.readyState = 1; this.onopen(); } }, 200); }
  close() { if (this.readyState < 2) { this.readyState = 2; setTimeout(() => this.drop(), 100); } }
  drop() { this.readyState = 3; this.onclose(); }
}
const pipOpen = () => false, pollDue = () => false, updateUI = () => {};
let __lastPoll = {};
//PAGE
const pass = ms => { for (let t = 0; t < ms; t += 5) mock.timers.tick(5); };   // small steps, so timers set by timers fire on time
const live = () => sockets.filter(s => s.readyState <= 1).length;
const tab = h => { document.hidden = h; document.handlers.visibilitychange(); };
const lost = () => shown.filter(t => t.includes('RECONNECTING')).length;
globalThis.fetch = async () => ({ ok: false });
initWebSocket(); pass(1000); assert.equal(live(), 1);
for (let i = 0; i < 5; i++) { tab(true); pass(5); tab(false); pass(8000); }
assert.equal(live(), 1, 'quick tab switches leave one socket'); assert.equal(lost(), 0);
tab(true); pass(20000); assert.equal(live(), 0, 'hidden tab: closed'); tab(false); pass(8000);
assert.equal(live(), 1); assert.equal(lost(), 0);
sockets.at(-1).drop(); pass(8000); assert.equal(live(), 1, 'short drop: reconnected'); assert.equal(lost(), 0);
const open = setInterval(() => sockets.forEach(s => { if (s.readyState <= 1) s.drop(); }), 50);
pass(15000); assert.ok(lost() >= 1, 'a long outage is shown');
clearInterval(open); pass(5000); assert.equal(live(), 1); assert.ok(shown.at(-1).includes('ONLINE'));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_one_socket_and_no_false_reconnecting(tmp_path):
    a = HTML.index("    let liveWs = null")
    b = HTML.index("    // Date and source of the stock list and weights")
    js = tmp_path / "t.js"
    js.write_text(HARNESS.replace("//PAGE", HTML[a:b]), encoding="utf-8")
    r = subprocess.run(["node", str(js)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-1500:]


def test_unchanged_blocks_are_not_redrawn():
    for name in ("hwPills", "gatesList", "divBox", "secStrip"):
        assert f"setHtml({name}," in HTML
        assert f"{name}.innerHTML" not in HTML
