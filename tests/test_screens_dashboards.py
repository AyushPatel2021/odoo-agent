"""Run: python3 tests/test_screens_dashboards.py
screens opens the module's dashboards (client actions) too and clicks each card that shows a count: the list it opens
must hold that many records (an empty list's sample records count as none). The browser part is proven on a real
module; this checks which actions are found and that the page scripts are well-formed.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import ast  # noqa: E402
from odoo_agent import cmd_screens  # noqa: E402

# ui_engine runs inside Odoo's Python (it imports odoo): take its page scripts from the source
_src = open(os.path.join(os.path.dirname(cmd_screens.__file__), "ui_engine.py")).read()
_ns = {}
for _n in ast.parse(_src).body:
    if isinstance(_n, ast.Assign) and getattr(_n.targets[0], "id", "") in ("CARDS_ELEMS", "CARDS", "LISTED"):
        exec(compile(ast.Module([_n], []), "ui_engine", "exec"), _ns)
ui_engine = type("E", (), _ns)

with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "x_dash")
    os.makedirs(os.path.join(m, "views"))
    open(os.path.join(m, "views", "v.xml"), "w").write(
        '<odoo><record id="action_dash" model="ir.actions.client"><field name="name">Dash</field>'
        '<field name="tag">x_dash.dashboard</field></record>'
        '<record id="action_list" model="ir.actions.act_window"><field name="name">Things</field>'
        '<field name="res_model">x.thing</field></record></odoo>')
    assert cmd_screens.client_actions(m) == [("Dash", "x_dash.action_dash")]
    assert cmd_screens.actions(m) == [("Things", "x_dash.action_list")]
for js in (ui_engine.CARDS_ELEMS, ui_engine.CARDS, ui_engine.LISTED):
    assert js.count("(") == js.count(")") and js.count("{") == js.count("}"), js[:60]
assert "o_view_sample_data" in ui_engine.LISTED                     # an empty list's sample rows are not records
print("ok")
