"""Run: python3 tests/test_friend_checks.py
Rules fixed after a real Odoo 19 module build (an IT asset module): each stays quiet on the shape that
misled the agent and still fires on the shape it is for.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_module  # noqa: E402


class FakeIx:
    """member_hits reads its per-index cache first: fill it and no database is needed."""
    def __init__(self, hits):
        self._member_hits = {k: (v, [k[0]]) for k, v in hits.items()}


def family(ix, text, module):
    L = text.splitlines()
    return [f for f in verify_module.check_selection_family(ix, L, set(range(1, len(L) + 1)), module) if f[2] == "selection-family"]


# selection-family: the module's own wizard selection (two deliberately different branches) stays quiet
own = ("class W(models.TransientModel):\n    _name = 'it.asset.complete.repair.wizard'\n"
       "    restore_choice = fields.Selection([('reassign_previous', 'Previous'), ('reassign_other', 'Other')])\n"
       "    def go(self):\n        if self.restore_choice == 'reassign_previous':\n            pass\n")
code = "restore_choice = fields.Selection([('reassign_previous', 'Previous'), ('reassign_other', 'Other')])"
ix = FakeIx({("it.asset.complete.repair.wizard", "restore_choice"): [{"module": "it_asset_management", "code": code}]})
assert family(ix, own, "it_asset_management") == [], family(ix, own, "it_asset_management")
# ... also when the field is defined in another file of the module (only the index knows it)
other_file = own.replace(f"    {code}\n", "")
assert family(ix, other_file, "it_asset_management") == []
# a core selection compared in an override still fires
core = ("class M(models.Model):\n    _inherit = 'account.move'\n    def go(self):\n"
        "        if self.move_type == 'out_invoice':\n            pass\n")
ix = FakeIx({("account.move", "move_type"): [{"module": "account", "code": "move_type = fields.Selection(selection=["
                                                "('entry', 'E'), ('out_invoice', 'I'), ('out_refund', 'R')])"}]})
assert [f[0] for f in family(ix, core, "x_mod")] == [4], family(ix, core, "x_mod")
# a function that branches on two values of the family (an invoice here, a credit note there) leaves none out
both = core.replace("            pass\n", "            pass\n        elif self.move_type == 'out_refund':\n            pass\n")
assert family(ix, both, "x_mod") == [], family(ix, both, "x_mod")

import tempfile  # noqa: E402

# D1 readonly-unsaved: a readonly line field the parent's default_get fills is not saved (required: ERROR)
from odoo_agent import verify_force_save  # noqa: E402
WIZ = ("from odoo import api, fields, models\n\nclass R(models.TransientModel):\n    _name = 'x.return'\n"
       "    line_ids = fields.One2many('x.return.line', 'wizard_id')\n    holder_id = fields.Many2one('res.users', readonly=True)\n"
       "    @api.model\n    def default_get(self, fields_list):\n        res = super().default_get(fields_list)\n"
       "        res['holder_id'] = self.env.user.id\n"
       "        res['line_ids'] = [(0, 0, {'asset_id': a, 'note': 'x', 'code': 'c'}) for a in self.env.context['active_ids']]\n"
       "        return res\n\n"
       "class L(models.TransientModel):\n    _name = 'x.return.line'\n    wizard_id = fields.Many2one('x.return')\n"
       "    asset_id = fields.Many2one('maintenance.equipment', required=True)\n    note = fields.Char(readonly=True)\n"
       "    code = fields.Char(related='asset_id.name', readonly=True)\n")
VIEW = ('<odoo>\n<record id="v" model="ir.ui.view">\n<field name="model">x.return</field>\n<field name="arch" type="xml">\n'
        '<form>\n<field name="holder_id" readonly="1"/>\n<field name="line_ids">\n<list editable="bottom">\n'
        '<field name="asset_id" readonly="1"/>\n<field name="note"/>\n<field name="code"/>\n</list>\n</field>\n</form>\n'
        '</field>\n</record>\n</odoo>\n')
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "x_mod")
    os.makedirs(os.path.join(m, "wizard"))
    open(os.path.join(m, "wizard", "w.py"), "w").write(WIZ)
    xml = os.path.join(m, "wizard", "w_views.xml")

    def readonly_unsaved(view):
        L = view.splitlines()
        return [(f[0], f[1]) for f in verify_force_save.check_force_save(xml, L, set(range(1, len(L) + 1)), m, {})]
    # asset_id (required, readonly in the view) and note (readonly on the field): lost; holder_id at the top is
    # filled again by create() (default_get), code is related: both quiet
    assert readonly_unsaved(VIEW) == [(9, "ERROR"), (10, "WARN")], readonly_unsaved(VIEW)
    fixed = VIEW.replace('name="asset_id" readonly="1"', 'name="asset_id" readonly="1" force_save="1"') \
        .replace('name="note"', 'name="note" force_save="1"')
    assert readonly_unsaved(fixed) == [], readonly_unsaved(fixed)
    assert readonly_unsaved(VIEW.replace('readonly="1"/>\n<field name="note"/>', '/>\n<field name="note" readonly="0"/>')) == []

# A5 incremental verify: unchanged files are not checked again; a file naming a model of a changed file is
from odoo_agent import verify_cache  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    os.chdir(d)
    a, b, c = (os.path.join(d, n) for n in ("line.py", "views.xml", "other.py"))
    open(a, "w").write("class L(models.TransientModel):\n    _name = 'x.line'\n    asset_id = fields.Many2one(required=True)\n")
    open(b, "w").write('<odoo><record model="ir.ui.view"><field name="model">x.line</field></record></odoo>\n')
    open(c, "w").write("class O(models.Model):\n    _name = 'x.other'\n")
    calls = []

    def fake(p):                      # the view's finding depends on the line model's file (required -> ERROR)
        calls.append(os.path.basename(p))
        return [(p, 1, "ERROR" if "required=True" in open(a).read() else "WARN", "readonly-unsaved", "m")] if p == b else []
    paths = [a, b, c]
    assert [f[2] for f in verify_cache.checked(paths, fake, "k")] == ["ERROR"] and len(calls) == 3
    calls.clear()
    assert [f[2] for f in verify_cache.checked(paths, fake, "k")] == ["ERROR"] and calls == [], calls
    open(a, "w").write(open(a).read().replace("required=True", "readonly=True"))
    assert [f[2] for f in verify_cache.checked(paths, fake, "k")] == ["WARN"] and sorted(calls) == ["line.py", "views.xml"], calls
    calls.clear()
    verify_cache.checked(paths, fake, "k2")             # anything outside the files changed: everything again
    assert len(calls) == 3, calls
    os.chdir("/")
# a new app icon: the manifest's app-icon finding is checked again (the old "same picture as fleet" stayed in verify
# while a fresh odoo-check said clean)
with tempfile.TemporaryDirectory() as d:
    os.chdir(d)
    os.makedirs(os.path.join(d, "m", "static", "description"))
    man, icon = os.path.join(d, "m", "__manifest__.py"), os.path.join(d, "m", "static", "description", "icon.png")
    open(man, "w").write("{'name': 'm'}\n")
    open(icon, "wb").write(b"\x89PNG copied core icon")

    def fake_icon(p):
        return [(p, 1, "WARN", "app-icon", "same picture")] if b"copied" in open(icon, "rb").read() else []
    assert [f[3] for f in verify_cache.checked([man], fake_icon, "k")] == ["app-icon"]
    open(icon, "wb").write(b"\x89PNG a picture of its own")
    assert verify_cache.checked([man], fake_icon, "k") == [], "a changed icon must be checked again"
    os.chdir("/")

# the whole-module helpers are answered once per module state, and an edit (same size, same moment) is seen at once
from odoo_agent import verify_robustness  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    open(os.path.join(d, "a.py"), "w").write("def one():\n    pass\n")
    assert "one" in verify_robustness._func_sources(d)
    open(os.path.join(d, "a.py"), "w").write("def two():\n    pass\n")
    assert "two" in verify_robustness._func_sources(d) and "one" not in verify_robustness._func_sources(d)

print("ok")
