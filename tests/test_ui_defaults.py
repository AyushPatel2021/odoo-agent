"""Run: python3 tests/test_ui_defaults.py
The ui engine where the UI runs lost time: `ui reload` through the MCP tool with module_dir (it answered "usage"), a
call without --db right after `ui start --db X` ("which database?"), and an engine started before the last edit
(it served the old module with no word about it).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_ui, mcp_server  # noqa: E402

# the MCP tool passes module_dir to reload, and reload takes a folder as well as a module name
spec = next(t for t in mcp_server.TOOLS if t[0] == "odoo_ui")
assert spec[4]({"do": "reload", "module_dir": "/w/ui_bench"}) == ["ui", "reload", "/w/ui_bench"], spec[4]({"do": "reload", "module_dir": "/w/ui_bench"})

with tempfile.TemporaryDirectory() as d:
    mod = os.path.join(d, "ui_bench")
    os.makedirs(os.path.join(mod, "static", "src"))
    open(os.path.join(mod, "__manifest__.py"), "w").write("{'name': 'ui_bench'}")
    js = os.path.join(mod, "static", "src", "tray.js")
    open(js, "w").write("// tray\n")
    started = time.time() - 60
    os.utime(js, (started - 30, started - 30))
    os.utime(os.path.join(mod, "__manifest__.py"), (started - 30, started - 30))
    cmd_ui.running = lambda db, own=None: {"db": db, "started": started} if db == "dbx" else None
    cmd_ui._module_dir = lambda *a: mod
    assert cmd_ui.engine_older_note("dbx") == ""                     # nothing edited since the engine started
    os.utime(js, None)                                               # edited now
    note = cmd_ui.engine_older_note("dbx")
    assert "static/src/tray.js" in note and "ui reload ui_bench" in note, note
    assert cmd_ui.engine_older_note("other") == ""                   # no engine on that database

    # no --db and no database on the card: the one engine started from this folder
    os.makedirs(cmd_ui.STATE_DIR, exist_ok=True)
    state = os.path.join(cmd_ui.STATE_DIR, "dbx.json")
    import json  # noqa: E402
    json.dump({"db": "dbx", "cwd": os.getcwd(), "started": started}, open(state, "w"))
    try:
        assert cmd_ui._engines_here() == ["dbx"], cmd_ui._engines_here()
    finally:
        os.remove(state)
print("ok")

# no project card: the run's database from the environment; with none, the question says what to pass
import tempfile as _tf  # noqa: E402
from odoo_agent import cmd_ui as _cu  # noqa: E402
with _tf.TemporaryDirectory() as _d:
    open(os.path.join(_d, "odoo-bin"), "w").write("")
    os.makedirs(os.path.join(_d, "odoo", "addons", "base"))
    _here = os.getcwd()
    os.chdir(_d)
    _old = os.environ.pop("ODOO_AGENT_TEST_DB", None)
    try:
        try:
            _cu.setup(None, None)
            _msg = ""
        except SystemExit as e:
            _msg = str(e.code)
        assert "which database" in _msg and "pass --db" in _msg, _msg
        os.environ["ODOO_AGENT_TEST_DB"] = "try_run_main"
        try:
            _cu.setup(None, None)
            _msg = ""
        except SystemExit as e:
            _msg = str(e.code)
        except Exception as e:                       # later steps may fail on a fake checkout: past the question
            _msg = repr(e)
        assert "which database" not in _msg, _msg
    finally:
        os.chdir(_here)
        os.environ.pop("ODOO_AGENT_TEST_DB", None)
        if _old is not None:
            os.environ["ODOO_AGENT_TEST_DB"] = _old
print("ok: ui takes the run's database")
