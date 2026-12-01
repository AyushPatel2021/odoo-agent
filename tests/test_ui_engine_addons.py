"""Run: python3 tests/test_ui_engine_addons.py
The ui engine with no project card: the module the agent works on is on the addons path (a run folder got a 404 on
its own model's get_views), an engine started with other addons is started again instead of reused, and `ui stop`
with no card or --db stops the engines started from this folder (one held its database open after the run).
"""
import json
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_ui  # noqa: E402

src = tempfile.mkdtemp()
for d in ("odoo/addons", "addons", ".runs/r1/ui_bench/models"):
    os.makedirs(os.path.join(src, d))
open(os.path.join(src, "odoo-bin"), "w").write("")
open(os.path.join(src, ".runs/r1/ui_bench/__manifest__.py"), "w").write("{'name': 'x'}")
run = os.path.join(src, ".runs", "r1")
here = os.getcwd()
try:
    for cwd in (run, os.path.join(run, "ui_bench", "models")):        # the run folder, or inside the module
        os.chdir(cwd)
        _s, db, _py, addons = cmd_ui.setup(None, "uib_x")
        assert addons.split(",")[-1] == run and db == "uib_x", addons
    os.chdir(src)                                                       # the checkout itself: only its roots
    assert cmd_ui.setup(None, "uib_x")[3].split(",") == [os.path.join(src, "odoo/addons"), os.path.join(src, "addons")]
    os.chdir(run)
    cmd_ui.ADDONS = os.path.join(src, "addons")                         # --addons given: exactly that
    assert run not in cmd_ui.setup(None, "uib_x")[3].split(",")
    cmd_ui.ADDONS = ""

    # an engine of the same database with other addons is stopped and started again; with the same addons reused
    want = cmd_ui.setup(None, "uib_x")[3]
    stopped = []

    class Stop(Exception):
        pass
    cmd_ui._user_server = lambda *a: None
    cmd_ui._stop_slot = lambda d, own: (stopped.append(d), (_ for _ in ()).throw(Stop()))[1]
    cmd_ui.running = lambda d, own=None: {"db": d, "attached": False, "addons": "odoo/addons,addons"}
    try:
        cmd_ui.start(None, "uib_x", quiet=True)
        raise AssertionError("an engine with other addons was reused")
    except Stop:
        assert stopped == ["uib_x"]
    cmd_ui.running = lambda d, own=None: {"db": d, "attached": False, "addons": want}
    assert cmd_ui.start(None, "uib_x", quiet=True)["addons"] == want

    # `ui stop` with no card and no --db: the engines started from this folder, not another run's
    os.makedirs(cmd_ui.STATE_DIR, exist_ok=True)
    for name, cwd in (("uib_x", run), ("uib_other", "/elsewhere")):
        json.dump({"db": name, "cwd": cwd, "pid": 1}, open(os.path.join(cmd_ui.STATE_DIR, name + ".json"), "w"))
    stopped.clear()
    cmd_ui.stop = lambda d, report=None: stopped.append(d) or True
    cmd_ui.running = lambda d, own=None: json.load(open(os.path.join(cmd_ui.STATE_DIR, d + ".json")))
    assert cmd_ui.run(None, src, None, [], ["stop"]) == 0 and stopped == ["uib_x"], stopped
finally:
    os.chdir(here)
print("ok")

# --size: a named size or WIDTHxHEIGHT; the help's own 'WxH' placeholder gets a plain answer, not an int() error
for bad in ("WxH", "big"):
    try:
        cmd_ui.run(None, src, None, [], ["check", "x.y", "--size", bad, "--db", "uib_x"])
        raise AssertionError(bad)
    except SystemExit as e:
        assert "--size" in str(e) and "1280x800" in str(e), e
print("ok: size")

# an eval that reads the bus on the engine's own server: say the bus never delivers there
assert "no websocket" in cmd_ui.bus_note("eval", ["odoo.__WOWL_DEBUG__.root.env.services.bus_service.isActive"], None)
assert cmd_ui.bus_note("eval", ["document.title"], None) == ""
assert cmd_ui.bus_note("eval", ["env.services.bus_service"], {"attached": True}) == ""   # the user's server has it
assert cmd_ui.bus_note("check", ["bus"], None) == ""
print("ok: bus note")

# a module that uses the bus hears the note once per engine, on any ui call (4 of 4 bus tasks lost 1 to 2 minutes)
import json as _json  # noqa: E402
import tempfile as _tf  # noqa: E402
with _tf.TemporaryDirectory() as _d:
    _mod = os.path.join(_d, "live_mod")
    os.makedirs(os.path.join(_mod, "models"))
    open(os.path.join(_mod, "__manifest__.py"), "w").write("{'name': 'live_mod'}")
    open(os.path.join(_mod, "models", "m.py"), "w").write("self.env['bus.bus']._sendone(p, 'x', {})\n")
    _orig, _paths = cmd_ui._module_dir, cmd_ui._paths
    cmd_ui._module_dir = lambda *a: _mod
    cmd_ui._paths = lambda db, own=None: {"state": os.path.join(_d, f"{db}.json")}
    try:
        _st = {"db": "dbb", "started": 1}
        assert "no websocket" in cmd_ui.bus_note("open", ["/odoo"], _st, "dbb")
        assert _json.load(open(os.path.join(_d, "dbb.json")))["bus_said"] is True
        assert cmd_ui.bus_note("open", ["/odoo"], _json.load(open(os.path.join(_d, "dbb.json"))), "dbb") == ""
        open(os.path.join(_mod, "models", "m.py"), "w").write("x = 1\n")
        assert cmd_ui.bus_note("open", ["/odoo"], {"db": "dbc"}, "dbc") == ""          # no bus in the module
    finally:
        cmd_ui._module_dir, cmd_ui._paths = _orig, _paths
print("ok: bus note once per engine")
