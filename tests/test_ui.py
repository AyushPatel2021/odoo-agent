"""Run: python3 tests/test_ui.py  (the ui engine's client: the tour a recording becomes on each version, the files
save-test writes and keeps idempotent, the addons path the engine gets, the report text; no Odoo started.
With ODOO_AGENT_SLOW=1 and $ODOO_UI_DB (a database of the checkout in $ODOO_UI_SRC) it also runs the real engine.)"""
import contextlib
import io
import json
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_ui  # noqa: E402

STEPS = [{"open": "/odoo/action-demo.note_action"}, {"click": 'button.o_list_button_add:contains("New")'},
         {"fill": "name", "value": "First", "kind": "text"}, {"fill": "partner_id", "value": "Azure", "kind": "many2one"},
         {"fill": "active", "value": "1", "kind": "checkbox"}, {"click": ".o_form_button_save"}]

# 1 the tour of a recording, per version: 18+ "edit", 17 "text" and test: true; a save waits until saved
js20, url = cmd_ui.tour_js("note_flow", STEPS, 20)
assert url == "/odoo/action-demo.note_action" and '"run": "edit First"' in js20 and "test: true" not in js20, js20
assert '.o-autocomplete--dropdown-item:contains(Azure)' in js20, js20          # a many2one picks its suggestion
assert '"trigger": ".o_form_button_save:not(:visible)"' in js20, js20           # a tour may not end on a dirty form
js17, _u = cmd_ui.tour_js("note_flow", STEPS, 17)
assert '"run": "text First"' in js17 and "test: true," in js17 and '".o_form_saved"' in js17, js17
# a `ui type` step: the text into the element that had the focus, then each key (18+); 17 says the key is missing
TYPED = STEPS + [{"type": "adm", "keys": "Enter", "into": "input.o_searchview_input.o_input"}]
js20t, _u = cmd_ui.tour_js("note_flow", TYPED, 20)
assert '{"trigger": "input.o_searchview_input.o_input", "run": "edit adm"}' in js20t and '"run": "press Enter"' in js20t, js20t
js17t, _u = cmd_ui.tour_js("note_flow", TYPED, 17)
assert '"run": "text adm"' in js17t and "// Odoo 17 tours cannot press Enter" in js17t and '"press Enter"' not in js17t, js17t

# 2 save-test writes the tour, the HttpCase and the manifest entry, once
mod = os.path.join(tempfile.mkdtemp(), "demo")
os.makedirs(os.path.join(mod, "tests"))
open(os.path.join(mod, "__manifest__.py"), "w").write("{\n    'name': 'Demo',\n    'depends': ['web'],\n}\n")
open(os.path.join(mod, "tests", "__init__.py"), "w").write("from . import test_demo\n")
files = cmd_ui.save_test(mod, "note_flow", STEPS, 20)
assert any(f.endswith("static/tests/tours/note_flow.js") for f in files), files
test = open(os.path.join(mod, "tests", "test_note_flow.py")).read()
assert "self.start_tour('/odoo/action-demo.note_action', 'note_flow', login='admin')" in test, test
assert "from . import test_note_flow" in open(os.path.join(mod, "tests", "__init__.py")).read()
man = open(os.path.join(mod, "__manifest__.py")).read()
compile(man, "manifest", "eval")
assert "'web.assets_tests'" in man and "'demo/static/tests/tours/**/*'" in man, man
cmd_ui.save_test(mod, "note_flow", STEPS, 20)                                 # again: nothing doubled
assert open(os.path.join(mod, "__manifest__.py")).read().count("tours/**/*") == 1
assert open(os.path.join(mod, "tests", "__init__.py")).read().count("test_note_flow") == 1
try:
    cmd_ui.save_test(mod, "nothing", STEPS[:1], 20)
    raise AssertionError("a recording with only an open was saved")
except SystemExit:
    pass

# 3 the engine always gets odoo/addons, and only folders that exist
src = tempfile.mkdtemp()
for d in ("odoo/addons", "addons", "custom"):
    os.makedirs(os.path.join(src, d))
open(os.path.join(src, "odoo-bin"), "w").write("")
_s, db, _py, addons = cmd_ui.setup(({"path": os.path.join(src, "custom"), "db": "shop", "addons": "addons,custom,gone",
                                     "python": sys.executable}, None, ""))
assert db == "shop" and addons.split(",") == [os.path.join(src, p) for p in ("odoo/addons", "addons", "custom")], addons

# 4 the report: issues, the screenshot, the console only on a failure
out = io.StringIO()
with contextlib.redirect_stdout(out):
    rc = cmd_ui.report({"ok": True, "url": "u", "title": "T", "ms": 120, "issues": [], "notes": [],
                        "screenshot": "/tmp/s.png", "console": ["[HOOT] noise"]})
assert rc == 0 and "PASS  u" in out.getvalue() and "nothing flagged" in out.getvalue() and "noise" not in out.getvalue()
out = io.StringIO()
with contextlib.redirect_stdout(out):
    rc = cmd_ui.report({"ok": False, "url": "u", "issues": ["RPC error: boom"], "console": ["the cause"]})
assert rc == 1 and "FAIL" in out.getvalue() and "- RPC error: boom" in out.getvalue() and "the cause" in out.getvalue()

# 4c ui hoot reads the JS files as they are now (debug=assets): on the engine kept warm on one copy (test --js) a JS
# edit must show without a restart (the cached bundle ran the old test)
import ast as _ast  # noqa: E402
import re as _re  # noqa: E402
import time as _time  # noqa: E402
_fn = next(n for n in _ast.walk(_ast.parse(open(os.path.join(os.path.dirname(cmd_ui.__file__), "ui_engine.py")).read()))
           if isinstance(n, _ast.FunctionDef) and n.name == "cmd_hoot")
_ns = {"MAJOR": 20, "re": _re, "time": _time}
exec(compile(_ast.Module([_fn], []), "ui_engine.py", "exec"), _ns)
_seen, _eng = [], mock.Mock(console=[], base_url=lambda: "http://h")
_eng.env = {"ir.module.module": mock.Mock(search=lambda _d: mock.Mock(state="installed"))}
_eng.console = type("Log", (list,), {"clear": lambda self: None})()
_eng.b.navigate_to = lambda url: _seen.append(url) or _eng.console.append(("log", "[HOOT] Test suite succeeded"))
assert _ns["cmd_hoot"](_eng, "m", timeout=5)["result"] == "PASS" and "debug=assets" in _seen[0], _seen

# ui eval of a function body (`return x`, top-level await) runs it as one instead of a SyntaxError and a retry
_fn = next(n for n in _ast.walk(_ast.parse(open(os.path.join(os.path.dirname(cmd_ui.__file__), "ui_engine.py")).read()))
           if isinstance(n, _ast.FunctionDef) and n.name == "cmd_eval")
exec(compile(_ast.Module([_fn], []), "ui_engine.py", "exec"), _ns)
_ran = []
def _js(code):
    _ran.append(code)
    if not code.startswith("(async"):
        raise RuntimeError("JS: SyntaxError: Illegal return statement" if "return" in code
                           else "JS: SyntaxError: await is only valid in async functions")
    return 7
_eng2 = mock.Mock(js=_js)
assert _ns["cmd_eval"](_eng2, "const a = 3; return a + 4")["value"] == 7 and _ran[-1] == "(async () => { const a = 3; return a + 4 })()"
assert _ns["cmd_eval"](_eng2, "await fetch('/x')")["value"] == 7 and _ran[-1] == "(async () => (await fetch('/x')))()", _ran

# 4b db=copy (an answer try / test take) is refused with what to do, not started as a database named "copy"
try:
    cmd_ui.run(None, None, None, None, ["hoot", "m", "--db", "copy"])
    raise AssertionError("ui started on db=copy")
except SystemExit as e:
    assert "db=copy is not supported" in str(e) and "test <module dir> --js" in str(e), e
# ui hoot: the failed test with its error (not the first console lines), never a bare PASS when 0 tests ran
fail = {"ok": False, "result": "FAIL", "seconds": 3, "console": [
    '[HOOT] Test "@m/m/t" failed:\n\nFailed assertions:\n\n1. [errors] 1 unverified error(s)\n\nError during test:\n\nboom here\n']}
none = {"ok": False, "result": "NO TESTS", "seconds": 2, "console": [], "issues": ["0 Hoot tests of @m ran: ..."]}
for res, want in ((fail, "- hoot FAIL @m/m/t: 1. [errors] 1 unverified error(s) | boom here"), (none, "- 0 Hoot tests of @m ran")):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), mock.patch.object(cmd_ui, "call", return_value=res), \
            mock.patch("odoo_agent.disk_cache.BASE", tempfile.mkdtemp()):
        rc = cmd_ui.run(None, None, None, None, ["hoot", "m"])
    assert rc == 1 and want in out.getvalue() and "PASS" not in out.getvalue(), out.getvalue()

# 5 opt-in: the real engine on a database (open, fill, save, rolled back)
if os.environ.get("ODOO_AGENT_SLOW") and os.environ.get("ODOO_UI_DB") and os.environ.get("ODOO_UI_SRC"):
    tool = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent"), "ui"]
    db = os.environ["ODOO_UI_DB"]
    run = lambda *a: subprocess.run(tool + list(a) + ["--db", db, "--json"], cwd=os.environ["ODOO_UI_SRC"],  # noqa: E731
                                    capture_output=True, text=True, timeout=300)
    try:
        for args in (("open", "res.partner"), ("click", "New"), ("fill", "name", "ui test partner"), ("save",)):
            res = json.loads(run(*args).stdout)
            assert res["ok"], (args, res)
    finally:
        run("stop")
# the card database is older than the module's code (no server of the user's to sync): the screen is the OLD one,
# said in a NOTE instead of a bare PASS; quiet when the database is up to date
import time as _time  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "shop_s")
    os.makedirs(m)
    open(os.path.join(m, "__manifest__.py"), "w").write("{}")
    card = ({"path": d, "db": "db_s"}, "")
    with mock.patch("odoo_agent.server_sync.user_server", return_value=None), \
            mock.patch.object(cmd_ui, "_module_dir", return_value=None):
        with mock.patch("odoo_agent.live.psql", return_value=f"shop_s|{_time.time() - 3600}"):
            note = cmd_ui.stale_note(card, "db_s")
            assert note.startswith("NOTE: shop_s changed after its last install / upgrade on db_s") and "screens" in note, note
        with mock.patch("odoo_agent.live.psql", return_value=f"shop_s|{_time.time() + 60}"):
            assert cmd_ui.stale_note(card, "db_s") == ""
        with mock.patch("odoo_agent.live.psql", return_value=""):                       # not installed there
            assert cmd_ui.stale_note(card, "db_s") == ""
    with mock.patch("odoo_agent.server_sync.user_server", return_value={"pid": 1}):   # sync updates the user's server
        assert cmd_ui.stale_note(card, "db_s") == ""
# Antigravity (strict snap): files it is told to open go to its snap folder; its shell's commands from the checkout
# find the session's project; portal pages work without a module folder when the project has one module
with tempfile.TemporaryDirectory() as d:
    from odoo_agent import disk_cache, project
    os.makedirs(os.path.join(d, "snap", "antigravity-cli", "common"))
    with mock.patch.dict(os.environ, {"HOME": d, "ODOO_AGENT_FROM_SNAP": "antigravity-cli"}):
        assert disk_cache.readable("reports") == os.path.join(d, "snap", "antigravity-cli", "common", "odoo-agent", "reports")
    with mock.patch.dict(os.environ, {"HOME": d, "ODOO_AGENT_FROM_SNAP": ""}), mock.patch.object(disk_cache, "BASE", d):
        assert disk_cache.readable("reports") == os.path.join(d, "reports")
    proj = os.path.join(d, "proj")
    os.makedirs(os.path.join(proj, "shop_p"))
    open(os.path.join(proj, "shop_p", "__manifest__.py"), "w").write("{}")
    with mock.patch.object(project, "_session_file", lambda sid: os.path.join(d, f"s-{sid}.json")):
        json.dump({"cwd": proj}, open(project._session_file("agy-latest"), "w"))
        with mock.patch.dict(os.environ, {"ODOO_AGENT_FROM_SNAP": "antigravity-cli", "CLAUDE_CODE_SESSION_ID": ""}):
            assert project.session_cwd() == proj
        with mock.patch.dict(os.environ, {"ODOO_AGENT_FROM_SNAP": "", "CLAUDE_CODE_SESSION_ID": ""}):
            assert project.session_cwd() is None                                       # never for Claude Code / Codex
    with mock.patch.object(cmd_ui, "_module_dir", return_value=None):
        assert "shop_p" in cmd_ui._portal_setup(({"path": proj}, ""))
        assert cmd_ui._portal_setup(None) == ""
print("ok")
