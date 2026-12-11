"""HTTP baseline security tests: loopback default, no wildcard CORS, 405 OPTIONS, JSON POST limits, and security headers."""
import http.client
import inspect
import os
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "micropython", "tts_box"), os.path.join(ROOT, "server")]

import tts_cms_server


def _req(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
    finally:
        conn.close()


def test_http_security_baseline():
    assert inspect.signature(tts_cms_server.create_server).parameters["host"].default == "127.0.0.1"
    httpd, bridge, store = tts_cms_server.create_server(
        host="127.0.0.1", port=0, db_path=":memory:", enable_mqtt=False
    )
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        status, headers, _ = _req(port, "GET", "/api/health")
        assert status == 200
        assert "access-control-allow-origin" not in headers
        assert headers.get("x-content-type-options") == "nosniff"
        assert headers.get("x-frame-options") == "DENY"
        assert headers.get("referrer-policy") == "no-referrer"

        status, headers, _ = _req(port, "OPTIONS", "/api/command", headers={"Origin": "https://evil.example"})
        assert status == 405
        assert "access-control-allow-origin" not in headers

        status, _, _ = _req(port, "POST", "/api/command", body=b"{}", headers={"Content-Type": "text/plain"})
        assert status == 415

        status, _, _ = _req(port, "POST", "/api/command", body=b"[]", headers={"Content-Type": "application/json"})
        assert status == 400

        status, _, _ = _req(port, "POST", "/api/command", body=b"x" * 70000, headers={"Content-Type": "application/json"})
        assert status == 413
    finally:
        httpd.shutdown()
        httpd.server_close()
        bridge.stop()
        store.close()
        thread.join()


def test_frontend_schedules_and_holidays_xss_regression():
    import re
    import shutil
    import subprocess
    import pytest

    if shutil.which("node") is None:
        pytest.skip("Node.js is required")
    html = open(os.path.join(ROOT, "web", "tts_box.html"), encoding="utf-8").read()
    script = re.search(r"<script>([\s\S]*?)</script>", html).group(1)
    esc_fn = re.search(r"function esc\(val\) \{[\s\S]*?\n\}", script).group(0)
    sched_fn = re.search(r"function renderSchedules\(\) \{[\s\S]*?\n\}", script).group(0)
    hol_fn = re.search(r"function renderHolidays\(\) \{[\s\S]*?\n\}", script).group(0)
    js = "\n".join([esc_fn, sched_fn, hol_fn]) + r"""
const assert = require('assert');
const sent = [], deleted = [];
let userEditingSchedules = false;
function sendCmd(obj) { sent.push(obj); }
function delHoliday(k) { deleted.push(k); }
function mkEl(dataset = {}) {
  const listeners = {};
  return {
    innerHTML: '', dataset, listeners,
    addEventListener(name, cb) { listeners[name] = cb; },
    querySelector(sel) { return this._children[sel]; },
    querySelectorAll() { return this._items || []; },
  };
}
const schedBox = mkEl();
const holBox = mkEl();
const slotChildren = {
  '.slot-enabled': mkEl(), '.slot-hour': mkEl(), '.slot-minute': mkEl(),
  '.slot-weather': mkEl(), '.slot-indoor': mkEl(), '.slot-text': mkEl(),
  '.slot-trigger': mkEl(),
};
const slotItem = mkEl({ slotIdx: '0' });
slotItem._children = slotChildren;
schedBox._items = [slotItem];

const holBtn = mkEl();
const holRow = mkEl({ holIdx: '0' });
holRow._children = { '.hol-del': holBtn };
holBox._items = [holRow];

const document = { getElementById: id => id === 'schedulesList' ? schedBox : holBox };
const xssId = "s1'});globalThis.pwned=1;//<img src=x onerror=1>";
const schedulesDraft = [{ id: xssId, label: xssId, enabled: true, hour: 8, minute: 30, text: xssId }];
const holidaysDraft = { [xssId]: xssId };

renderSchedules();
assert.ok(!schedBox.innerHTML.includes(xssId));
assert.ok(!/\son(?:click|change)=/.test(schedBox.innerHTML));
slotChildren['.slot-trigger'].listeners.click();
assert.deepEqual(sent, [{ cmd: 'trigger_slot', slot_id: xssId }]);

renderHolidays();
assert.ok(!holBox.innerHTML.includes(xssId));
assert.ok(!/\son(?:click|change)=/.test(holBox.innerHTML));
holBtn.listeners.click();
assert.deepEqual(deleted, [xssId]);
"""
    subprocess.run(["node", "-e", js], check=True)
