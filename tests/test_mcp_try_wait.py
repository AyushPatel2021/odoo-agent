"""Run: python3 tests/test_mcp_try_wait.py
A try / test over MCP still running after REPLY_MAX answers that it keeps going (Antigravity cuts a call at 3 minutes:
a 262 s try came back as a timeout, its report never seen); the next call for the same module waits for that run and
returns its report, without starting a second run.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import mcp_server, project  # noqa: E402

with tempfile.TemporaryDirectory() as repo:
    os.makedirs(os.path.join(repo, "bin"))
    tool = os.path.join(repo, "bin", "odoo-agent")
    count = os.path.join(repo, "runs")
    open(tool, "w").write(f"#!/bin/sh\necho run >> {count}\nsleep 3\necho 'try m on your project DB (3 s):'\n"
                          "echo '  1. button x.action_go: AccessError'\nexit 1\n")
    os.chmod(tool, 0o755)
    with mock.patch.object(project, "REPO", repo), mock.patch.object(mcp_server, "REPLY_MAX", 1):
        text, err = mcp_server.sandboxed("try", {"module_dir": repo})
        assert "still running" in text and "Call odoo_try again" in text and not err, text
        text, err = mcp_server.sandboxed("try", {"module_dir": repo, "budget": "600"})    # other args: same run
        assert "still running" in text, text
        with mock.patch.object(mcp_server, "REPLY_MAX", 10):
            text, err = mcp_server.sandboxed("try", {"module_dir": repo})
        assert "1. button x.action_go: AccessError" in text and not err, (text, err)
    assert open(count).read().count("run") == 1, open(count).read()
    assert not mcp_server._RUNS
print("ok")
