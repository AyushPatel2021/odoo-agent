"""Run: python3 tests/test_fixes_depends.py
Checks the [depends] / [not-imported] / [view-field] / [null-case] false alarms on core shapes stay quiet and the real
cases still fire (fake Odoo 18 checkout).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "bin", "odoo-agent")
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import index, scan_py  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


# 4: `_name = _description = 'x'` is a model (scanner), positive and negative
classes = scan_py.scan("m.py", "from odoo import models\nclass M(models.AbstractModel):\n    _name = _description = 'hr.mixin'\n", "hr")[0]
assert [c["model"] for c in classes] == ["hr.mixin"], classes
assert scan_py.scan("m.py", "class M:\n    a = b = 1\n", "hr")[0] == []

with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (18, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n    def write(self, vals):\n        pass\n"
                                 "    def get_base_url(self):\n        pass\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/base/models/p.py", "from odoo import models, fields\nclass P(models.Model):\n    _name = 'res.partner'\n"
                                         "    name = fields.Char(help='n')\n")
    write(src, "addons/sale/__manifest__.py", "{'name': 'sale', 'depends': ['base']}")
    write(src, "addons/sale/models/o.py", "from odoo import models, fields\nclass O(models.Model):\n    _name = 'shop.order'\n"
                                         "    name = fields.Char(help='n')\n    line_ids = fields.One2many('shop.line', 'order_id', help='l')\n"
                                         "class L(models.Model):\n    _name = 'shop.line'\n"
                                         "    _sql_constraints = [('c', 'CHECK(display_type IS NULL OR (product_id IS NULL))', 'm'),\n"
                                         "                        ('n', 'CHECK(NOT (project_id IS NULL AND parent_id IS NOT NULL))', 'm')]\n"
                                         "    order_id = fields.Many2one('shop.order', help='o')\n    qty = fields.Float(help='q')\n"
                                         "    display_type = fields.Char(help='d')\n    product_id = fields.Many2one('res.partner', help='p')\n"
                                         "    project_id = fields.Many2one('res.partner', help='p')\n    parent_id = fields.Many2one('res.partner', help='p')\n")
    write(src, "addons/sale/views/v.xml", '<odoo><record id="order_form" model="ir.ui.view"><field name="model">shop.order</field>'
                                         '<field name="arch" type="xml"><form><field name="name"/></form></field></record></odoo>\n')
    # a module my_mod does NOT depend on: overrides write / get_base_url, adds a field and a method
    write(src, "addons/other/__manifest__.py", "{'name': 'other', 'depends': ['sale']}")
    write(src, "addons/other/models/x.py", "from odoo import models, fields\nclass O(models.Model):\n    _inherit = 'shop.order'\n"
                                          "    other_note = fields.Char(help='e')\n    def write(self, vals):\n        pass\n"
                                          "    def get_base_url(self):\n        pass\n    def other_method(self):\n        pass\n")
    write(src, "addons/test_other/__manifest__.py", "{'name': 'test_other', 'depends': ['sale']}")
    write(src, "addons/test_other/models/x.py", "from odoo import models, fields\nclass O(models.Model):\n    _inherit = 'shop.order'\n"
                                               "    date = fields.Date(help='d')\n")
    proj = os.path.join(src, "project_18", "repo")
    write(proj, "my_mod/__manifest__.py", "{'name': 'm', 'depends': ['sale'], 'data': ['views/order.xml']}\n")
    write(proj, "my_mod/__init__.py", "from . import models\n")
    write(proj, "my_mod/models/__init__.py", "from . import order\n")
    write(proj, "my_mod/models/order.py", "from odoo import models\n")
    write(proj, "my_mod/views/order.xml", "<odoo>\n</odoo>\n")
    for c in (["init", "-q"], ["add", "."], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"]):
        subprocess.run(["git", *c], cwd=proj, check=True)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))

    write(proj, "my_mod/models/order.py", """from odoo import api, fields, models
from odoo.addons.my_mod import const, utils as u


class O(models.Model):
    _inherit = 'shop.order'

    def go(self, start_dt):
        self.write({})
        url = self.get_base_url()
        day = start_dt.date()
        start_dt.other_method()
        d = self.date
        if 'other_note' in self._fields:
            n = self.other_note
        menu = self.env.ref('other.menu', False)
        menu = self.env.ref('other.menu2', raise_if_not_found=False)
        for line in self.line_ids:
            line.qty

    def go2(self):
        bad = self.other_note
        self.other_method()
        hard = self.env.ref('other.menu3')


class L(models.Model):
    _inherit = 'shop.line'

    first = fields.Many2one(related='product_id')

    def go0(self):
        # core shapes (purchase_order.py, account_move_line.py, sale_order.py 20): a write, SQL text, a filtered()
        # predicate and a read through a One2many read no single empty value
        self.product_id = False
        self.env.cr.execute("UPDATE shop_line SET qty = 0 WHERE self.product_id IS NULL")
        self.filtered(lambda l: l.product_id.active)
        return self.order_id.line_ids.product_id

    def one(self):
        self.ensure_one()
        return self.product_id.action_x()

    def go(self, start_dt):
        x = self.product_id.action_x()
        self.display_type
        self.project_id


class W(models.TransientModel):
    _name = 'my.wiz'
    _description = 'w'

    order_id = fields.Many2one('shop.order', help='o')
    v = fields.Char(compute='_v', help='v')

    @api.depends('order_id.not_there')
    def _v(self):
        pass
""")
    write(proj, "my_mod/const.py", "A = 1\n")
    write(proj, "my_mod/utils.py", "def f():\n    pass\n")
    write(proj, "my_mod/lonely.py", "def f():\n    pass\n")
    write(proj, "my_mod/views/stray.xml", "<odoo>\n<record id=\"extra_param\" model=\"ir.config_parameter\"><field name=\"key\">x.y</field><field name=\"value\">1</field></record>\n</odoo>\n")
    write(proj, "my_mod/views/order.xml", """<odoo>
<record id="order_form_inherit" model="ir.ui.view">
    <field name="inherit_id" ref="sale.order_form"/>
    <field name="arch" type="xml">
        <xpath expr="//form//div[@name='lines']" position="before">
            <field name="qty"/>
        </xpath>
        <field name="name" position="after">
            <field name="nope_field"/>
        </field>
    </field>
</record>
</odoo>
""")
    r = subprocess.run([sys.executable, TOOL, "verify"], cwd=proj, env=env, capture_output=True, text=True)
    out = r.stdout + r.stderr
    for needle in ("reads shop.order.other_note, defined only in other",                     # 1 real read still fires
                   "calls shop.order.other_method, defined only in other",                   # 1b a real module method
                   "refers to other.*",                                                      # 1d the hard env.ref
                   "lonely.py:1: ERROR [not-imported]",                                      # 2 a really unloaded file
                   "[view-field] field 'nope_field' does not exist on shop.order",           # 5 the main model still checked
                   "[null-case] calls action_x() on shop.line.product_id",                                 # 6 forced inside the OR branch
                   "stray.xml:1: WARN [not-in-manifest]"):                                   # unloaded file: WARN, not ERROR
        assert needle in out, f"missing {needle!r}\n{out}"
    for wrong in ("shop.order.write", "get_base_url", "shop.order.date", "start_dt", "other.menu'", "utils.py", "const.py",
                  "'qty' does not exist", "ERROR [not-in-manifest]", "order.xml:1: WARN [not-in-manifest]", "reads shop.line.display_type", "reads shop.line.project_id", "related path 'product_id'", "not_there"):
        assert wrong not in out, f"false positive {wrong!r}\n{out}"
    assert out.count("refers to other.*") == 1, out
    assert out.count("reads shop.order.other_note") == 1 and out.count("other_method") == 1, out   # guard / untyped var
    assert out.count("[null-case]") == 1, out
    pos = open(os.path.join(proj, "my_mod/models/order.py")).read().split("\n").index("        x = self.product_id.action_x()") + 1
    assert f"order.py:{pos}: WARN [null-case]" in out, out          # the real read, not one of go0's
    # the transient @depends stop must not hide a missing first hop
    write(proj, "my_mod/models/order.py", open(os.path.join(proj, "my_mod/models/order.py")).read()
          .replace("'order_id.not_there'", "'ghost_id.x'"))
    out = subprocess.run([sys.executable, TOOL, "verify"], cwd=proj, env=env, capture_output=True, text=True).stdout
    assert "my.wiz has no field 'ghost_id'" in out, out

    # 4: a deleted addons root is pruned from the index (its rows no longer answer unjoined queries)
    gone = os.path.join(src, "scratch")
    write(gone, "tmp_mod/__manifest__.py", "{'name': 'tmp_mod', 'depends': []}")
    write(gone, "tmp_mod/models/x.py", "from odoo import models\nclass X(models.Model):\n    _name = 'tmp.x'\n")
    os.environ["ODOO_AGENT_CACHE"] = env["ODOO_AGENT_CACHE"]
    ix = index.Index(src, [os.path.join(src, "addons"), gone], quiet=True)
    assert ix.q("select 1 from classes where model='tmp.x'")
    subprocess.run(["rm", "-rf", gone], check=True)
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)
    assert not ix.q("select 1 from classes where model='tmp.x'") and not ix.q("select 1 from roots where root=?", (gone,))
    assert ix.q("select 1 from classes where model='shop.order'")                               # live roots untouched
print("ok")
