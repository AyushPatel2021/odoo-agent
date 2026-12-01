"""Run: python3 tests/test_odoo_sheet.py
Checks sheet rendering and the safety refusals.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
from importlib.machinery import SourceFileLoader

sheet = SourceFileLoader("sheet", os.path.join(os.path.dirname(__file__), "..", "bin", "odoo-sheet")).load_module()

arch = """<form><sheet><div class="o_row"><field name="a"/></div>
<div invisible="state == 'done'"><field name="b"/></div>
<group><field name="lines"><list><field name="x"/></list></field></group></sheet></form>"""
lines = "\n".join(sheet.render_arch(arch))
assert "o_row" not in lines and '<field name="a">' in lines, lines  # plain wrapper div flattened away
assert "<div invisible=\"state == 'done'\">" in lines, lines       # a div carrying a condition is kept
assert "embedded subview" in lines and 'name="x"' not in lines, lines  # one2many subview not inlined

data = {"model": "x.y", "fields": [
    {"name": "partner_id", "type": "many2one", "comodel": "res.partner", "store": True, "required": True,
     "readonly": False, "modules": "a"},
    {"name": "tag", "type": "char", "store": False, "required": False, "readonly": True, "modules": "b",
     "compute": "_compute_related", "related": "partner_id.ref"},
    {"name": "state", "type": "selection", "store": True, "required": False, "readonly": False, "modules": "a",
     "selection": ["draft", "done"]}],
    "arch": arch, "chain": [{"xmlid": "a.x_form", "inherit": False, "priority": 16, "added": []},
                            {"xmlid": "b.x_form_inherit", "inherit": True, "priority": 16, "added": ["tag"]}],
    "access": [{"group": "base.group_user", "perm": "r"}], "rules": [],
    "actions": [{"xmlid": "a.act", "name": "Things", "view_mode": "list,form", "domain": "[]", "context": "{}",
                 "menus": ["App/Things"]}]}
out = sheet.render(data, "form")
assert "many2one -> res.partner, stored, required   [a]" in out, out
assert "related=partner_id.ref" in out and "compute=_compute_related" not in out, out
assert "values=draft|done" in out, out
assert "inherit b.x_form_inherit  adds: tag" in out, out
assert "menu: App/Things" in out and "domain=[]" not in out, out

for head, msg in [({"db": "?"}, "db: ?"), ({"db": "x", "live": "no"}, "live: no")]:
    try:
        sheet.probe("/nowhere", (head, "card.md", ""), "x.y", "form")
    except SystemExit as e:
        assert msg in str(e), e
    else:
        raise AssertionError(f"probe ran despite {head}")
print("ok")
