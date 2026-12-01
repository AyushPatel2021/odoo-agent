"""Run: python3 tests/test_round3_verify.py
Round 3 of the core sweep (Odoo 18 / 19 / 20): shapes the rules proved safe in Odoo's own code stay quiet, and the
mistake each rule is for still fires (depends, secret-clear, demo-in-code, api, view-inherit). Fake Odoo 19 checkout.
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ["ODOO_AGENT_SHARED_CACHE"] = os.environ["ODOO_AGENT_CACHE"]   # a throwaway checkout: its own index
from odoo_agent import index, verify, verify_data, verify_flow  # noqa: E402
from odoo_agent.verify_quality import _stored_compute_depends  # noqa: E402
from odoo_agent.verify_robustness import check_secret  # noqa: E402
from odoo_agent.verify_traps5 import _demo_aware_lines  # noqa: E402
from odoo_agent.verify_framework import framework_facts  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


ALL = set(range(1, 400))

# ── depends (stored compute): a related / computed field whose own triggers are listed, a currency read only for its
# rounding, a creation stamp ──
SC = '''from odoo import api, fields, models


class M(models.Model):
    _name = 'x.m'
    line_ids = fields.One2many('x.l', 'm_id')
    count = fields.Integer(compute='_compute_count')
    partner_id = fields.Many2one('res.partner')
    partner_name = fields.Char(related='partner_id.name')
    currency_id = fields.Many2one('res.currency')
    amount = fields.Float()
    total = fields.Float(compute='_compute_total', store=True)

    @api.depends('line_ids')
    def _compute_count(self):
        for rec in self:
            rec.count = len(rec.line_ids)

    @api.depends('line_ids', 'partner_id.name', 'amount')
    def _compute_total(self):
        for rec in self:
            rec.total = rec.currency_id.round(rec.amount) + rec.count + len(rec.partner_name) + rec.create_date.day
'''
sc = lambda t: [f[3] for f in _stored_compute_depends(t, ast.parse(t), ALL, {}) if f[2] == "depends"]  # noqa: E731
assert sc(SC) == [], sc(SC)
assert sc(SC.replace("'line_ids', 'partner_id.name'", "'partner_id.name'")), "count's trigger (line_ids) not listed: fires"
assert sc(SC.replace("rec.currency_id.round(rec.amount)", "rec.amount * rec.currency_id.rate")), "currency as a value"
print("ok: depends stored compute")

# ── secret-clear: a token the record mints itself, a field about a token; an outside key still fires ──
sec = lambda body: [f[0] for f in check_secret("m.py", body.split("\n"), ALL, body)]  # noqa: E731
assert sec("class A:\n    access_token = fields.Char(default=lambda s: str(uuid.uuid4()))\n") == []
assert sec("class A:\n    access_token = fields.Char(default=_default_access_token)\n") == []
assert sec("class A:\n    access_token = fields.Char('IAP Access Token')\n") == [2]
xml = lambda name: [f[0] for f in check_secret("v.xml", [f'<field name="{name}"/>'], {1}, "")]  # noqa: E731
assert xml("access_token_validity") == [] and xml("hmrc_token_expiration_time") == []
assert xml("api_token") == [1]
print("ok: secret-clear")

# ── demo-in-code: a reference tested before use, or inside demo-only code; `ref(.., False) or x` uses what it gets ──
DEMO = '''def post_init(env):
    if env.ref('base.module_x').demo:
        load(env.ref('x.demo_a'))
    stage = env.ref('x.demo_b', raise_if_not_found=False)
    if stage:
        use(stage)
    if env.ref('x.demo_c', raise_if_not_found=False) and ready():
        go()
    product = env.ref('x.demo_d', raise_if_not_found=False) or fallback()
    agent = env.ref('x.demo_e', raise_if_not_found=False)
    render(agent and agent.id)


def _load_demo_data(env):
    env.ref('x.demo_f')
'''
aware = _demo_aware_lines(DEMO.split("\n"))
assert {3, 4, 7, 15} <= aware, aware
assert 9 not in aware and 10 not in aware, aware
print("ok: demo-in-code")

with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    os.environ["ODOO_AGENT_SHARED_CACHE"] = os.environ["ODOO_AGENT_CACHE"]
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (19, 0, 0, 'final', 0, '')\n")
    # ── api: odoo.api names assigned outside TYPE_CHECKING (`Self = None`) exist at runtime ──
    write(src, "odoo/api.py", "import typing\nif typing.TYPE_CHECKING:\n    from typing import Self  # noqa\n"
                              "else:\n    Self = None\n\n\ndef depends(*a):\n    pass\n\n\ndef model(f):\n    return f\n"
                              "\n\ndef onchange(*a):\n    pass\n\n\ndef constrains(*a):\n    pass\n\n\nclass Environment:\n"
                              "    pass\n")
    api_names = framework_facts(src)[0]
    assert "Self" in api_names and "depends" in api_names and "multi" not in api_names, api_names
    print("ok: api names")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "odoo/addons/base/models/m.py", "from odoo import fields, models\n\n\nclass P(models.Model):\n"
          "    _name = 'res.partner'\n    _sort_keys = ('name',)\n    name = fields.Char()\n")
    # an optional module Y, a bridge that depends on it, and an auto_install chain on my depends
    write(src, "addons/y_mod/__manifest__.py", "{'name': 'y_mod', 'depends': ['base']}")
    write(src, "addons/y_mod/models/m.py", "from odoo import fields, models\n\n\nclass P(models.Model):\n"
          "    _inherit = 'res.partner'\n    y_id = fields.Many2one('res.partner')\n"
          "    y_total = fields.Float(compute='_compute_y_total')\n\n    @property\n    def _sort_keys(self):\n"
          "        return ('name', 'y_id')\n\n    @property\n    def _y_only(self):\n        return 1\n\n"
          "    def _compute_y_total(self):\n        for p in self:\n            p.y_total = 0\n")
    write(src, "addons/y_bridge/__manifest__.py", "{'name': 'y_bridge', 'depends': ['y_mod']}")
    write(src, "addons/y_bridge/models/m.py", "from odoo import fields, models\n\n\nclass P(models.Model):\n"
          "    _inherit = 'res.partner'\n    y_bridge_on = fields.Boolean()\n")
    write(src, "addons/dep1/__manifest__.py", "{'name': 'dep1', 'depends': ['base']}")
    write(src, "addons/auto1/__manifest__.py", "{'name': 'auto1', 'depends': ['dep1'], 'auto_install': True}")
    write(src, "addons/auto2/__manifest__.py", "{'name': 'auto2', 'depends': ['auto1'], 'auto_install': True}")
    write(src, "addons/auto2/models/m.py", "from odoo import fields, models\n\n\nclass P(models.Model):\n"
          "    _inherit = 'res.partner'\n    auto2_id = fields.Many2one('res.partner')\n")
    write(src, "addons/other/__manifest__.py", "{'name': 'other', 'depends': ['base']}")
    write(src, "addons/auto3/__manifest__.py", "{'name': 'auto3', 'depends': ['dep1', 'other'], 'auto_install': True}")
    write(src, "addons/auto3/models/m.py", "from odoo import fields, models\n\n\nclass P(models.Model):\n"
          "    _inherit = 'res.partner'\n    auto3_id = fields.Many2one('res.partner')\n")
    write(src, "addons/my_mod/__manifest__.py", "{'name': 'my_mod', 'depends': ['dep1']}")
    MY = ("from odoo import models\n\n\nclass P(models.Model):\n    _inherit = 'res.partner'\n\n"
          "    def _compute_y_total(self):\n        for p in self:\n            p.y_total = p.y_id.name\n\n"
          "    def _my_helper(self):\n        return self.y_id.name\n\n    def go(self):\n        return self._my_helper()\n")
    write(src, "addons/my_mod/models/m.py", MY)
    # ── view-inherit: an anchor of the parent's own parent, a primary view ──
    write(src, "addons/v_base/__manifest__.py", "{'name': 'v_base', 'depends': ['base'], 'data': ['views/v.xml']}")
    write(src, "addons/v_base/views/v.xml", '<odoo>\n<record id="root" model="ir.ui.view">\n<field name="arch" '
          'type="xml"><form><field name="tip"/></form></field>\n</record>\n<record id="ext" model="ir.ui.view">\n'
          '<field name="inherit_id" ref="root"/>\n<field name="priority">5</field>\n<field name="arch" type="xml">'
          '<field name="tip" position="after"><field name="a"/></field></field>\n</record>\n</odoo>\n')
    write(src, "addons/v_late/__manifest__.py", "{'name': 'v_late', 'depends': ['v_base'], 'data': ['views/v.xml']}")
    write(src, "addons/v_late/views/v.xml", '<odoo>\n<record id="late" model="ir.ui.view">\n<field name="inherit_id" '
          'ref="v_base.ext"/>\n<field name="priority">16</field>\n<field name="arch" type="xml">'
          '<field name="a" position="after"><field name="b"/></field></field>\n</record>\n</odoo>\n')
    # a field of a custom Field class (ai's Vector) the index does not know as a field
    write(src, "addons/c_mod/__manifest__.py", "{'name': 'c_mod', 'depends': ['base']}")
    write(src, "addons/c_mod/models/m.py", "from odoo import models\n\n\nclass E(models.Model):\n    _name = 'c.emb'\n"
          "    vec = Vector(size=3)\n")
    ix = index.Index(src, [os.path.join(src, "addons"), os.path.join(src, "odoo", "addons")], quiet=True)

    def dep(body):
        L = body.split("\n")
        return [g[0] for g in verify.check_foreign(ix, L, set(range(1, len(L) + 1)), "my_mod", {}) if g[2] == "depends"]

    H = "from odoo import models\n\n\nclass P(models.Model):\n    _inherit = 'res.partner'\n\n    def f(self):\n"
    # 'x' in record (also `not in`): the record answers from its _fields
    assert dep(H + "        if 'y_id' in self:\n            return self.y_id.name\n") == []
    assert dep(H + "        if 'y_id' not in self:\n            return\n        return self.y_id.name\n") == []
    assert dep(H + "        return self.y_id.name\n") == [8]
    # module guards: a settings toggle module_x, ir.module.module looked up by name
    assert dep(H + "        if self.module_y_mod:\n            return self.y_id.name\n") == []
    assert dep(H + "        m = self.env['ir.module.module']._get('y_mod')\n        if m.state == 'installed':\n"
               "            return self.y_id.name\n") == []
    # a guard on a field of a module that depends on Y (y_bridge) holds only with Y installed
    assert dep(H + "        if 'y_bridge_on' in self._fields:\n            return self.y_id.name\n") == []
    # auto_install chain: auto1 comes with dep1, auto2 with auto1; auto3 also waits for 'other'
    assert dep(H + "        return self.auto2_id.name\n") == []
    assert dep(H + "        return self.auto3_id.name\n") == [8]
    # a plain class attribute of base (only Y's @property override is indexed); Y's own property still fires
    assert dep(H + "        return self._sort_keys\n") == []
    assert dep(H + "        return self._y_only\n") == [8]
    # a method only Y runs (the compute of Y's field); a helper my own module calls still fires
    got = dep(MY)
    assert got == [12], got
    print("ok: depends foreign")

    CS = "from odoo import models\n\n\nclass E(models.Model):\n    _inherit = 'c.emb'\n\n    def f(self):\n" \
        "        return self.search([('{}', '=', False)])\n"
    cs = lambda f: [g[0] for g in verify_flow.check_search_domains(  # noqa: E731
        ix, CS.format(f).split("\n"), ALL, os.path.join(src, "addons", "c_mod"), {}) if g[2] == "api"]
    assert cs("vec") == [] and cs("vex") == [8], (cs("vec"), cs("vex"))
    print("ok: api custom field class")

    # view-inherit: the anchor sits in the parent's own parent; a later sibling adds it for a primary view
    late = lambda body: verify_data._late_adder(ix, "v_base.ext", body, "field", [("name", "b")])  # noqa: E731
    assert verify_data._late_adder(ix, "v_base.ext", '<field name="priority">10</field>', "field", [("name", "tip")]) is None
    assert late('<field name="priority">10</field>'), "b comes from a later sibling: fires"
    assert late('<field name="mode">primary</field><field name="priority">10</field>') is None
    print("ok: view-inherit")
print("all ok")
