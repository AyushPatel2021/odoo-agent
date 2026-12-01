"""Run: python3 tests/test_ui_missing_text.py
ui check on a model whose module the engine did not load: say it is a model and print the engine's addons path, not
'module ui: not in its addons path' (read as the xml id 'ui.bench...' of a module 'ui').
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_ui  # noqa: E402

src = open(os.path.join(os.path.dirname(cmd_ui.__file__), "ui_engine.py")).read()
fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "missing_text")
ns = {"os": os}
exec(compile(ast.Module([fn], []), "ui_engine.py", "exec"), ns)
t = ns["missing_text"]
got = t("ui.bench.ticket", "uib_x", None, "/o/odoo/addons,/o/addons")
assert "as a model" in got and "/o/odoo/addons,/o/addons" in got and "module ui" not in got, got
got = t("ui_bench.action_tickets", "uib_x", "uninstalled", "/o/addons")              # an xml id: its module's state
assert "(module ui_bench: uninstalled)" in got, got
assert "(module sale: not in its addons path)" in t("sale.action_orders", "d", None, "/o/addons")
import tempfile  # noqa: E402
with tempfile.TemporaryDirectory() as d:                     # on the path, never installed: not "not in its addons path"
    os.makedirs(os.path.join(d, "my_mod")); open(os.path.join(d, "my_mod", "__manifest__.py"), "w").write("{}")
    assert "(module my_mod: not installed in this database)" in t("my_mod.act", "d", None, "/o/addons," + d)
    # Odoo 19+ keeps config["addons_path"] as a list: .split crashed every `ui check` of a missing target
    assert "(module my_mod: not installed in this database)" in t("my_mod.act", "d", None, ["/o/addons", d])
    assert "odoo_ui do=screens" in t("my_mod.act", "d", "uninstalled", "/o/addons," + d)   # the way to see it
assert "do=screens" not in t("sale.action_orders", "d", None, "/o/addons")

# the engine runs at import (the `if ATTACH:` block) and never returns: a function defined after it does not exist when
# the engine calls it (`ui open` of a missing target answered "name 'missing_text' is not defined")
body = ast.parse(src).body
run_at = next(i for i, n in enumerate(body) if isinstance(n, ast.If) and getattr(n.test, "id", "") == "ATTACH")
late = [n.name for n in body[run_at:] if isinstance(n, (ast.FunctionDef, ast.ClassDef))]
assert not late, f"defined after the engine's run block (never defined at run time): {late}"
print("ok")

# an RPC error naming a model no loaded module defines comes from records already in the database (scratch20 holds
# mail.activity rows of warranty.claim): kept apart from the page's own problems, with the dialog it raised
import re  # noqa: E402
fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "split_db_data")
exec(compile(ast.Module([fn], []), "ui_engine.py", "exec"), ns := {"re": re})
split = ns["split_db_data"]
PAGE = ["ERROR DIALOG: Oops!", "RPC error: warranty.claim (/mail/store)", "JS error: promise: Odoo Server Error"]
issues, data = split(PAGE, {"warranty.claim"})
assert issues == [] and len(data) == 1 and "warranty.claim, a model no loaded module defines" in data[0] \
    and "error dialog on the page is this same failure" in data[0], (issues, data)
issues, data = split(PAGE + ["RPC error: Invalid field 'x' on model 'my.mod' (/web/dataset/call_kw)"], {"warranty.claim"})
assert "ERROR DIALOG: Oops!" in issues and len(issues) == 3 and len(data) == 1, (issues, data)   # a real error stays
assert split(PAGE, {"warranty"}) == (PAGE, [])                       # a model name only as a whole word
assert split(["text shows \"warranty.claim\""], {"warranty.claim"}) == (["text shows \"warranty.claim\""], [])
import contextlib, io  # noqa: E401, E402
with contextlib.redirect_stdout(io.StringIO()) as _o:
    cmd_ui.report({"ok": True, "url": "u", "issues": [], "db_data": ["RPC error: w.c (/mail/store): ..."]})
assert "already in the database: RPC error: w.c" in _o.getvalue(), _o.getvalue()
print("ok: db data apart")
