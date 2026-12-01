"""Run: python3 tests/test_mcp_not_installed.py
A new module's look-ups come before its manifest, so the card's database does not have the modules it will depend on:
the MCP answer was NOT INSTALLED and the agent asked again with all_modules=true for each one. Now one call answers
from the source, with a note that the modules are not installed in the project database.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import mcp_server  # noqa: E402

seen = []


def fake_call(argv):
    seen.append(argv)
    if "-d" in argv:
        return "maintenance: name Char, serial_no Char", False
    return ("NOT INSTALLED: 'maintenance.equipment' exists in module(s) hr_maintenance, maintenance, but they are not "
            "installed in cmp (pass -d all to see them)"), True


msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
       "params": {"name": "odoo_fields", "arguments": {"model": "maintenance.equipment"}}}
with mock.patch.object(mcp_server, "_on_here", return_value=True), mock.patch.object(mcp_server, "call", fake_call):
    r = mcp_server.handle(msg)["result"]
text = r["content"][0]["text"]
assert not r["isError"] and "serial_no" in text and "not installed in the project database" in text, r
assert "hr_maintenance, maintenance" in text and len(seen) == 2 and "-d" in seen[1], (text, seen)

# asked with all_modules already, or a real NOT FOUND: unchanged
seen.clear()
msg["params"]["arguments"]["all_modules"] = "true"
with mock.patch.object(mcp_server, "_on_here", return_value=True), mock.patch.object(mcp_server, "call", fake_call):
    r = mcp_server.handle(msg)["result"]
assert len(seen) == 1 and "not installed in the project database" not in r["content"][0]["text"], (seen, r)


def nothing(argv):
    seen.append(argv)
    return ("NOT FOUND: model 'x.y' does not exist" if "-d" in argv else "NOT INSTALLED: 'x.y' exists in module(s) m, "
            "but they are not installed"), True


seen.clear()
msg["params"]["arguments"] = {"model": "x.y"}
with mock.patch.object(mcp_server, "_on_here", return_value=True), mock.patch.object(mcp_server, "call", nothing):
    r = mcp_server.handle(msg)["result"]
assert r["content"][0]["text"].startswith("NOT INSTALLED") and r["isError"], r
# a multi-target show where one part is not installed, and render's "no form view" of a model not installed yet


def fake_show(target, extra):
    seen.append(extra)
    if extra:
        return "=== maintenance.equipment.employee_id ===\nemployee_id = fields.Many2one(...)", False
    return ("=== maintenance.equipment.employee_id ===\nNOT INSTALLED: 'maintenance.equipment.employee_id' exists in "
            "module(s) hr_maintenance, but they are not installed"), True


seen.clear()
msg2 = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "odoo_show", "arguments": {"target": "maintenance.equipment.employee_id,maintenance.equipment.name"}}}
with mock.patch.object(mcp_server, "_on_here", return_value=True), mock.patch.object(mcp_server, "show_many", fake_show):
    r = mcp_server.handle(msg2)["result"]
t = r["content"][0]["text"]
assert "fields.Many2one" in t and "hr_maintenance" in t and "not installed in the project database" in t, t


def fake_render(argv):
    seen.append(argv)
    if "-d" in argv:
        return "form of maintenance.equipment: name (maintenance) ...", False
    return "no form view for maintenance.equipment (odoo-agent where maintenance.equipment --views lists them)", True


seen.clear()
msg3 = {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "odoo_render", "arguments": {"model": "maintenance.equipment", "view_type": "form"}}}
with mock.patch.object(mcp_server, "_on_here", return_value=True), mock.patch.object(mcp_server, "call", fake_render):
    r = mcp_server.handle(msg3)["result"]
t = r["content"][0]["text"]
assert "form of maintenance.equipment" in t and not r["isError"], (t, seen)
print("ok")

# one call that raises (a JSON boolean where a file list is meant put a bool in the argv) answers an error and the
# server keeps serving: it exited, and agy could not start it again ('server name odoo failed to load')
import io as _io  # noqa: E402
import json as _json  # noqa: E402
from odoo_agent import mcp_server as _m  # noqa: E402
assert _m._flag_value(True) == "" and _m._flag_value(["a.py", "b.xml"]) == "a.py,b.xml" and _m._flag_value("x.py") == "x.py"
_calls = []


def _handle(msg):
    _calls.append(msg["id"])
    if msg["id"] == 1:
        raise TypeError("expected str, bytes or os.PathLike object, not bool")
    if msg["id"] == 3:
        raise SystemExit(1)                          # a command run in-process that exits
    return {"jsonrpc": "2.0", "id": msg["id"], "result": {"ok": True}}


_saved = (_m.handle, _m.warm_start, sys.stdin, sys.stdout)
_m.handle, _m.warm_start = _handle, lambda: None
sys.stdin, sys.stdout = _io.StringIO('{"jsonrpc":"2.0","id":1,"method":"tools/call"}\n{"jsonrpc":"2.0","id":3,"method":"x"}\n'
                                     '{"jsonrpc":"2.0","id":2,"method":"x"}\n'), _io.StringIO()
try:
    _m.serve()
    _out = [_json.loads(ln) for ln in sys.stdout.getvalue().splitlines()]
finally:
    _m.handle, _m.warm_start, sys.stdin, sys.stdout = _saved
assert _calls == [1, 3, 2] and _out[0]["result"]["isError"] and "TypeError" in _out[0]["result"]["content"][0]["text"] \
    and "SystemExit" in _out[1]["result"]["content"][0]["text"] and _out[2]["result"] == {"ok": True}, _out
print("ok: one failing call does not end the MCP server")
