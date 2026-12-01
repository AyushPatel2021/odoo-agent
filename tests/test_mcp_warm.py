"""Run: python3 tests/test_mcp_warm.py
The MCP server warms the index when it starts; a tool call that comes while the warm-up still runs waits at most
WARM_WAIT seconds, then answers that the index is being built (the first look-up after an Odoo update rescanned the
whole source inside the call and Antigravity cut it at 3 minutes). Once the warm-up is done, calls run as before.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile
import time
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import mcp_server  # noqa: E402


def ask():
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "odoo_where", "arguments": {"target": "res.partner"}}}
    return mcp_server.handle(msg)["result"]


with mock.patch.object(mcp_server, "_on_here", return_value=True), \
        mock.patch.object(mcp_server, "call", return_value=("res.partner  base/models/res_partner.py:1", False)), \
        mock.patch.object(mcp_server, "WARM_WAIT", 1):
    mcp_server._WARM.update(p=subprocess.Popen([sys.executable, "-c", "import time; time.sleep(4)"]), t=time.time())
    t0 = time.time()
    r = ask()
    assert r["isError"] and "still indexing" in r["content"][0]["text"], r
    assert time.time() - t0 < 3, time.time() - t0
    # try runs as its own process and answers within REPLY_MAX: it is not held behind the warm-up (120 s + 150 s
    # would pass Antigravity's 3-minute cut)
    with mock.patch.object(mcp_server, "sandboxed", return_value=("try m on your project DB x (5 s): no problems", False)), \
            mock.patch("odoo_agent.permissions.refused_action", return_value=""):
        t0 = time.time()
        msg = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "odoo_try", "arguments": {"module_dir": "m"}}}
        r = mcp_server.handle(msg)["result"]
        assert "no problems" in r["content"][0]["text"] and time.time() - t0 < 0.5, r
    mcp_server._WARM["p"].wait()
    r = ask()
    assert not r["isError"] and "res_partner.py" in r["content"][0]["text"], r
    assert "p" not in mcp_server._WARM

# no project card here: nothing is started
with tempfile.TemporaryDirectory() as d:
    mcp_server.warm_start(d)
    assert "p" not in mcp_server._WARM
print("ok")
