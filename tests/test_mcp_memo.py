"""Run: python3 tests/test_mcp_memo.py
A look-up asked again with nothing changed is answered from the session's memory, its first line saying so (proof runs
asked maintenance.equipment's fields 3 times). A change in a project module, or in a file the answer cites, runs it
again; errors, other arguments and non-look-up tools (verify, try, query) are never remembered.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
import time
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import mcp_server, project  # noqa: E402

calls = []


def fake_call(argv):
    calls.append(argv)
    return f"maintenance: name Char, serial_no Char  m1/models/a.py:3  (answer {len(calls)})", False


def ask(name, **args):
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
    return mcp_server.handle(msg)["result"]


here = os.getcwd()
with tempfile.TemporaryDirectory() as d:
    os.makedirs(os.path.join(d, "m1", "models"))
    os.makedirs(os.path.join(d, "m2"))
    open(os.path.join(d, "m1", "__manifest__.py"), "w").write("{'name': 'm1'}")
    open(os.path.join(d, "m1", "models", "a.py"), "w").write("x = 1\n")
    open(os.path.join(d, "m2", "__manifest__.py"), "w").write("{'name': 'm2'}")
    os.chdir(d)
    try:
        with mock.patch.object(mcp_server, "_on_here", return_value=True), \
                mock.patch.object(mcp_server, "call", fake_call), \
                mock.patch.object(project, "find_card", return_value=None), \
                mock.patch.object(project, "resolve_roots", return_value=(None, [d])):
            first = ask("odoo_fields", model="maintenance.equipment")["content"][0]["text"]
            again = ask("odoo_fields", model="maintenance.equipment")["content"][0]["text"]
            assert len(calls) == 1 and again.startswith("[odoo-agent] same as your call at ") and first in again, again
            assert "(nothing changed since)" in again.splitlines()[0]
            ask("odoo_fields", model="maintenance.equipment", all_modules="true")    # other arguments: a new call
            assert len(calls) == 2
            # a project module changed (the agent wrote a field): asked again for real
            time.sleep(0.01)
            open(os.path.join(d, "m2", "x.py"), "w").write("y = 2\n")
            again = ask("odoo_fields", model="maintenance.equipment")["content"][0]["text"]
            assert len(calls) == 3 and not again.startswith("[odoo-agent] same"), again
            # a file the answer cites changed (outside the project roots too): asked again
            with mock.patch.object(project, "resolve_roots", return_value=(None, [])):
                ask("odoo_where", model="maintenance.equipment")
                ask("odoo_where", model="maintenance.equipment")
                assert len(calls) == 4
                open(os.path.join(d, "m1", "models", "a.py"), "a").write("z = 3\n")
                ask("odoo_where", model="maintenance.equipment")
                assert len(calls) == 5
            # not a look-up: always runs
            ask("odoo_query", model="res.company", fields="name")
            ask("odoo_query", model="res.company", fields="name")
            assert len(calls) == 7

            def failing(argv):
                calls.append(argv)
                return "NOT FOUND: model 'x.y' does not exist", True
            with mock.patch.object(mcp_server, "call", failing):
                ask("odoo_fields", model="x.y")
                r = ask("odoo_fields", model="x.y")
            assert len(calls) == 9 and r["isError"], r          # an error is never remembered
    finally:
        os.chdir(here)
print("ok")

# odoo_show 'models/x.py:277,387': the second number keeps the file
from odoo_agent import mcp_server as _ms  # noqa: E402
_seen = []
_orig = _ms.call
_ms.call = lambda argv: (_seen.append(argv[1]), ("ok", False))[1]
try:
    _ms.show_many("models/x.py:277,387, res.partner")
finally:
    _ms.call = _orig
assert _seen == ["models/x.py:277", "models/x.py:387", "res.partner"], _seen
print("ok: show keeps the file for a second line number")

# a path inside the agent's own module, as a finding prints it ('models/claim.py'): found from the project folder
from odoo_agent.cmd_show import file_path as _fp  # noqa: E402
with tempfile.TemporaryDirectory() as _d:
    os.makedirs(os.path.join(_d, "warranty", "models"))
    open(os.path.join(_d, "warranty", "models", "claim.py"), "w").write("x = 1\n")
    _here = os.getcwd()
    os.chdir(_d)
    try:
        assert _fp(None, "models/claim.py") == os.path.join(os.path.realpath(_d), "warranty", "models", "claim.py") \
            or _fp(None, "models/claim.py").endswith("warranty/models/claim.py")
    finally:
        os.chdir(_here)
print("ok: show finds a module-relative path")

# outline of a path that is not there: the closest real path of that module (another folder, a close name)
from odoo_agent.cmd_outline import _nearest  # noqa: E402
with tempfile.TemporaryDirectory() as _d:
    _m = os.path.join(_d, "ent", "sale")
    for _f in ("wizard/res_config_settings.py", "security/ir.access.csv"):
        os.makedirs(os.path.dirname(os.path.join(_m, _f)), exist_ok=True)
        open(os.path.join(_m, _f), "w").write("")
    _ix = type("Ix", (), {"q": lambda self, sql, a=(): [(_m,)] if a == ("sale",) else [],
                          "rel": lambda self, p: os.path.relpath(p, _d)})()
    assert _nearest(_ix, "sale/models/res_config_settings.py") == ["ent/sale/wizard/res_config_settings.py"]
    assert _nearest(_ix, "addons/sale/security/ir.model.access.csv")[0] == "ent/sale/security/ir.access.csv"
print("ok: outline names the closest real path")

# an auto-created model_* xml id is answered with its model, not NOT FOUND
_s20 = os.path.expanduser("~/workspace/odoo20")
if os.path.isdir(_s20):
    import subprocess as _sp  # noqa: E402
    _r = _sp.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent"),
                  "show", "account.model_account_move_line"], cwd=_s20, capture_output=True, text=True,
                 env=dict(os.environ, ODOO_AGENT_SCOPE="everywhere"), timeout=300)
    assert "the ir.model record Odoo creates for the model account.move.line" in _r.stdout, _r.stdout + _r.stderr
    print("ok: model_* xml ids")

# an argument under another name or shape is read as the one meant (an Antigravity build sent outline= three times after
# 'missing argument(s): path', and fields as a JSON list)
from odoo_agent.mcp_server import TOOLS as _T, fix_args as _fix  # noqa: E402
_o = next(t for t in _T if t[0] == "odoo_outline")
_q = next(t for t in _T if t[0] == "odoo_query")
assert _fix(_o, {"outline": "addons/x.xml"}) == {"path": "addons/x.xml"}
assert _fix(_q, {"model": "m", "fields": '["name", "state"]'})["fields"] == "name,state"
assert _fix(_q, {"model": "m", "fields": ["name", "state"]})["fields"] == "name,state"
assert _fix(_o, {"path": "a", "x": "1"}) == {"path": "a", "x": "1"}     # nothing missing: left alone
print("ok: argument names and shapes")

# `odoo_ui do=check` with only a module folder opens the module's own first screen (a build got the usage line)
import tempfile as _tfm  # noqa: E402
from odoo_agent.mcp_server import module_screen as _ms  # noqa: E402
_u = next(t for t in _T if t[0] == "odoo_ui")
with _tfm.TemporaryDirectory() as _dd:
    _mod = os.path.join(_dd, "visit_report")
    os.makedirs(os.path.join(_mod, "views"))
    open(os.path.join(_mod, "views", "v.xml"), "w").write(
        '<odoo><record id="visit_report_action" model="ir.actions.act_window"><field name="name">V</field></record></odoo>')
    assert _ms(_mod) == "visit_report.visit_report_action"
    assert _fix(_u, {"do": "check", "module_dir": _mod})["target"] == "visit_report.visit_report_action"
    assert _fix(_u, {"do": "check", "target": "x.y", "module_dir": _mod})["target"] == "x.y"
print("ok: ui check opens the module's own screen")
