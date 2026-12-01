"""Run: python3 tests/test_user_reported.py
Checks user-reported mistakes in AI-written modules: each fires on the bad form and stays quiet on the fixed one (fake
Odoo 20 and 19 checkouts).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import index, verify_flow, verify_runtime, verify_traps  # noqa: E402
from odoo_agent.verify_icons import check_icons  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def rules(ix, path, text, rule, check=None):
    write("/", path, text)
    verify_flow._MDEFS.clear()
    L = text.splitlines()
    moddir = os.path.dirname(os.path.dirname(path))
    found = (check or verify_runtime.check_runtime)(ix, path, L, set(range(1, len(L) + 1)), moddir, {})
    return sorted(g[0] for g in found if g[2] == rule)


with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/base/models/p.py", "from odoo import models, fields\nclass P(models.Model):\n    _name = 'res.partner'\n"
          "    name = fields.Char()\n    company_id = fields.Many2one('res.company')\n")
    write(src, "addons/web/__manifest__.py", "{'name': 'web', 'depends': ['base']}")
    write(src, "addons/web/icons.py", "ICONS = {\n    'check': {'tags': []},\n    'delete': {'tags': []},\n}\n")
    write(src, "addons/x_mod/__manifest__.py", "{'name': 'x_mod', 'depends': ['web']}")
    write(src, "addons/x_mod/models/req.py", "from odoo import fields, models\nclass R(models.Model):\n"
          "    _name = 'x.request'\n    name = fields.Char()\n    company_id = fields.Many2one('res.company')\n"
          "    partner_id = fields.Many2one('res.partner')\n    state = fields.Selection([('a', 'A')])\n"
          "    line_ids = fields.One2many('x.request.line', 'request_id')\n"
          "class L(models.Model):\n    _name = 'x.request.line'\n    request_id = fields.Many2one('x.request')\n"
          "    product_id = fields.Many2one('product.product')\n")
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)
    mod = os.path.join(src, "addons/x_mod")
    py = os.path.join(mod, "models/m.py")
    xml = os.path.join(mod, "views/v.xml")

    # 1. default-prefix: default_<x> on a document (state) or beside <x> itself; quiet on the fixed name, on a
    # configuration record (core: journal default_account_id) and on res.config.settings (verify_quality's rule)
    head = "from odoo import api, fields, models\nclass M(models.Model):\n    _inherit = 'x.request'\n"           # 1-3
    assert rules(ix, py, head + "    default_warehouse_id = fields.Many2one('stock.warehouse')\n", "default-prefix") == [4]
    assert rules(ix, py, head + "    warehouse_id = fields.Many2one('stock.warehouse')\n", "default-prefix") == []
    cfg = "from odoo import fields, models\nclass T(models.Model):\n    _name = 'x.request.type'\n"
    assert rules(ix, py, cfg + "    default_days = fields.Integer()\n", "default-prefix") == []
    assert rules(ix, py, cfg + "    days = fields.Integer()\n    default_days = fields.Integer()\n", "default-prefix") == [5]
    st = "from odoo import fields, models\nclass S(models.TransientModel):\n    _inherit = 'res.config.settings'\n"
    assert rules(ix, py, st + "    default_warehouse_id = fields.Many2one('stock.warehouse')\n", "default-prefix") == []

    # 2. icon: Font Awesome shows nothing on 20 (no fa in web's assets); quiet on 19 (fa still ships)
    def icons(root, text):
        L = text.splitlines()
        return [g[0] for g in check_icons(type("Ix", (), {"src": root}), xml, L, set(range(1, len(L) + 1)))
                if g[1] == "ERROR"]
    bad = '<odoo>\n<i class="fa fa-check"/>\n<button name="a" type="object" icon="fa-trash"/>\n</odoo>\n'
    good = '<odoo>\n<i class="oi" data-icon="check"/>\n<button name="a" type="object" icon="delete"/>\n</odoo>\n'
    assert icons(src, bad) == [2, 3], icons(src, bad)
    assert icons(src, good) == []
    with tempfile.TemporaryDirectory() as src19:
        write(src19, "odoo/release.py", "version_info = (19, 0, 0, 'final', 0, '')\n")
        assert icons(src19, bad) == []

    # 3. parent-outside-lines: parent. on a field of the form itself (ERROR), quiet inside the line_ids sub-list
    form = ('<odoo>\n<record id="v" model="ir.ui.view">\n<field name="model">x.request</field>\n'          # 1-3
            '<field name="arch" type="xml"><form>\n'                                                        # 4
            '<field name="partner_id" domain="[(\'company_id\', \'=\', parent.company_id)]"/>\n'           # 5
            '<field name="line_ids"><list>\n'                                                               # 6
            '<field name="product_id" domain="[(\'company_id\', \'=\', parent.company_id)]"/>\n'           # 7
            '</list></field>\n</form></field>\n</record>\n</odoo>\n')
    assert rules(ix, xml, form, "parent-outside-lines") == [5]
    assert rules(ix, xml, form.replace("parent.company_id)]\"/>\n<field name=\"line_ids\"",
                                       "company_id)]\"/>\n<field name=\"line_ids\""), "parent-outside-lines") == []
    inh = ('<odoo>\n<record id="v2" model="ir.ui.view">\n<field name="model">x.request</field>\n'          # 1-3
           '<field name="inherit_id" ref="x_mod.v"/>\n<field name="arch" type="xml"><data>\n'               # 4-5
           '<field name="name" position="after"><field name="partner_id" domain="[(\'x\', \'=\', parent.x)]"/></field>\n'
           '<xpath expr="//field[@name=\'line_ids\']/list" position="inside"><field name="product_id" '
           'domain="[(\'x\', \'=\', parent.x)]"/></xpath>\n</data></field>\n</record>\n</odoo>\n')
    assert rules(ix, xml, inh, "parent-outside-lines") == [6]

    # 4. report-frame / report-border: a printed template with no html_container / layout, a table with border="1"
    rep = os.path.join(mod, "report/r.xml")
    act = ('<odoo>\n<record id="a" model="ir.actions.report">\n<field name="name">Request</field>\n'        # 1-3
           '<field name="model">x.request</field>\n<field name="report_name">x_mod.report_req</field>\n'    # 4-5
           '</record>\n')                                                                                  # 6
    bare = act + ('<template id="report_req">\n<t t-foreach="docs" t-as="o"><div class="page">\n'           # 7-8
                  '<table border="1" style="border: 1px solid black"><tr><td t-out="o.name"/></tr></table>\n'  # 9
                  '</div></t>\n</template>\n</odoo>\n')
    framed = act + ('<template id="report_req">\n<t t-call="web.html_container"><t t-foreach="docs" t-as="o">\n'
                    '<t t-call="x_mod.report_req_doc"/></t></t>\n</template>\n'                             # 9-10
                    '<template id="report_req_doc"><t t-call="web.external_layout"><div class="page">\n'      # 11
                    '<table class="table table-sm o_main_table"><tr><td t-out="o.name"/></tr></table>\n'      # 12
                    '</div></t>\n</template>\n</odoo>\n')
    assert rules(ix, rep, bare, "report-frame", verify_traps.check_traps) == [7]
    assert rules(ix, rep, bare, "report-border", verify_traps.check_traps) == [9]
    assert rules(ix, rep, framed, "report-frame", verify_traps.check_traps) == []
    assert rules(ix, rep, framed, "report-border", verify_traps.check_traps) == []
    boxed = framed.replace('class="table table-sm o_main_table"', 'style="border: 1px solid #000"')
    assert rules(ix, rep, boxed, "report-border", verify_traps.check_traps) == [12]
    # a card / label on web.basic_layout has no company layout to clash with: its own frame is the design
    card = boxed.replace("web.external_layout", "web.basic_layout")
    assert rules(ix, rep, card, "report-border", verify_traps.check_traps) == []
    os.remove(rep)

    # 5. one-way-sync: date_end from date_start + days, editable, nothing writes back (compute, then onchange form);
    # quiet with an inverse, with calendar.event's mutual computes, with an onchange the other way
    base = ("from datetime import timedelta\nfrom odoo import api, fields, models\nclass B(models.Model):\n"   # 1-3
            "    _name = 'x.booking'\n    date_start = fields.Date()\n    days = fields.Integer()\n")         # 4-6
    comp = base + ("    date_end = fields.Date(compute='_compute_end', store=True, readonly=False{inv})\n"     # 7
                   "    @api.depends('date_start', 'days')\n    def _compute_end(self):\n        for r in self:\n"
                   "            r.date_end = r.date_start + timedelta(days=r.days)\n")
    assert rules(ix, py, comp.format(inv=""), "one-way-sync") == [7]
    assert rules(ix, py, comp.format(inv=", inverse='_inverse_end'"), "one-way-sync") == []
    mutual = comp.format(inv="").replace("    days = fields.Integer()\n",
                                         "    days = fields.Integer(compute='_compute_days', store=True, readonly=False)\n") \
        + ("    @api.depends('date_start', 'date_end')\n    def _compute_days(self):\n        for r in self:\n"
           "            r.days = (r.date_end - r.date_start).days\n")
    assert rules(ix, py, mutual, "one-way-sync") == []
    onch = base + ("    date_end = fields.Date()\n    @api.onchange('date_start', 'days')\n    def _onchange_days(self):\n"
                   "        self.date_end = self.date_start + timedelta(days=self.days)\n")                 # 7-10
    assert rules(ix, py, onch, "one-way-sync") == [10]
    back = onch + ("    @api.onchange('date_end')\n    def _onchange_end(self):\n"
                   "        self.days = (self.date_end - self.date_start).days\n")
    assert rules(ix, py, back, "one-way-sync") == []
print("ok")
