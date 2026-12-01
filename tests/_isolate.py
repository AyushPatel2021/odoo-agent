"""Imported first by every test file: the suite never reads or writes this machine's live state, because real agent
sessions use the same files at the same time (a test once overwrote the agy-latest session file real Antigravity runs
read). Each test process gets its own temp folder (TMPDIR: session files, locks of its own), cache
(ODOO_AGENT_CACHE: result caches, reports, ui state, history); the scope of ~/.config/odoo-agent is pinned (tests
that write a config fake HOME) and the session id of the agent running the suite is dropped. Only the index of a checkout stays shared
(ODOO_AGENT_SHARED_CACHE): it is keyed on the checkout's content, and building one costs ~40 s per test file.
tests/test_isolation.py fails when a test changes the real state anyway.
"""
import atexit
import os
import shutil
import tempfile

REAL_CACHE = os.environ.get("ODOO_AGENT_SHARED_CACHE") or os.environ.get("ODOO_AGENT_CACHE") or os.path.expanduser("~/.cache/odoo-agent")
ROOT = tempfile.mkdtemp(prefix="oa-test-")
atexit.register(shutil.rmtree, ROOT, True)
for _d in ("tmp", "cache"):
    os.makedirs(os.path.join(ROOT, _d))
os.environ.update(TMPDIR=os.path.join(ROOT, "tmp"), ODOO_AGENT_CACHE=os.path.join(ROOT, "cache"),
                  ODOO_AGENT_SHARED_CACHE=REAL_CACHE)
os.environ.setdefault("ODOO_AGENT_SCOPE", "everywhere")  # never this machine's own scope setting
for _k in ("CLAUDE_CODE_SESSION_ID", "ODOO_AGENT_FROM_SNAP", "ODOO_AGENT_SESSION_START"):
    os.environ.pop(_k, None)
tempfile.tempdir = os.environ["TMPDIR"]
