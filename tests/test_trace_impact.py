"""Run: python3 tests/test_trace_impact.py
Checks trace (menu -> action -> views -> buttons -> chain -> calls) and impact (removed-but-used, changed chain,
install-time mistakes, tests to run).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent")

BASE = {
    "odoo-bin": "",
    "odoo/release.py": "version_info = (18, 0, 0, 'final', 0, '')\n",
    "odoo/models.py": "class BaseModel:\n    _name = None\n    def write(self, vals):\n        return True\n",
    "addons/base/__manifest__.py": "{'name': 'base', 'depends': []}",
    "addons/base/models/m.py": (
        "from odoo import models, fields\n"
        "class Order(models.Model):\n"
        "    _name = 'shop.order'\n"
        "    line_ids = fields.One2many('shop.line', 'order_id', help='l')\n"
        "    old_note = fields.Char(help='n')\n"
        "    def action_done(self):\n"
        "        for order in self:\n"
        "            order.line_ids._settle()\n"
        "        self.filtered(lambda o: o._is_ready()).write({'state': 'done'})\n"
        "        return True\n"
        "    def _is_ready(self):\n"
        "        return True\n"
        "    parent_id = fields.Many2one('shop.order', help='p')\n"
        "    def action_clone(self):\n"
        "        src = self.parent_id or self\n"                 # `or` alias
        "        new = src.copy(default={\n"                     # call continuing on the next lines
        "            'old_note': False,\n"
        "        })\n"
        "        new._is_ready()\n"
        "        return self.env['shop.line'].browse(1)._settle()\n"   # env root + same-model call
        "class Line(models.Model):\n"
        "    _name = 'shop.line'\n"
        "    order_id = fields.Many2one('shop.order', help='o')\n"
        "    def _settle(self):\n"
        "        return self.order_id._is_ready()\n"
    ),
    "addons/base/views/v.xml": (
        "<odoo>\n"
        "  <record id=\"action_orders\" model=\"ir.actions.act_window\">\n"
        "    <field name=\"name\">Orders</field>\n    <field name=\"res_model\">shop.order</field>\n"
        "    <field name=\"view_mode\">list,form</field>\n  </record>\n"
        "  <menuitem id=\"menu_root\" name=\"Shop\">\n"
        "    <menuitem id=\"menu_orders\" action=\"action_orders\"/>\n"
        "  </menuitem>\n"
        "  <record id=\"view_order_form\" model=\"ir.ui.view\">\n"
        "    <field name=\"model\">shop.order</field>\n"
        "    <field name=\"arch\" type=\"xml\">\n"
        "      <form><header>\n"
        "        <button name=\"action_done\"\n"
        "                type=\"object\"\n"
        "                string=\"Mark done\"/>\n"
        "      </header><field name=\"old_note\"/></form>\n"
        "    </field>\n"
        "  </record>\n"
        "  <record id=\"cron_done\" model=\"ir.cron\">\n"
        "    <field name=\"name\">Close orders</field>\n"
        "    <field name=\"model_id\" ref=\"model_shop_order\"/>\n"
        "    <field name=\"code\">model.search([]).action_done()</field>\n"
        "  </record>\n"
        "</odoo>\n"
    ),
}
PROJ = {
    "__manifest__.py": "{'name': 'shop_ext', 'depends': ['base'], 'data': ['views/ext.xml']}",
    "__init__.py": "from . import models\n",
    "models/__init__.py": "from . import order\n",
    "models/order.py": (
        "from odoo import models, fields\n"
        "class Order(models.Model):\n"
        "    _inherit = 'shop.order'\n"
        "    extra = fields.Char(help='e')\n"
        "    def action_done(self):\n"
        "        return super().action_done()\n"
    ),
    "views/ext.xml": ("<odoo>\n  <record id=\"view_order_form_ext\" model=\"ir.ui.view\">\n"
                      "    <field name=\"model\">shop.order</field>\n"
                      "    <field name=\"inherit_id\" ref=\"base.view_order_form\"/>\n"
                      "    <field name=\"arch\" type=\"xml\"><field name=\"old_note\" position=\"after\">"
                      "<field name=\"extra\"/></field></field>\n  </record>\n</odoo>\n"),
    "tests/test_order.py": "from odoo.tests import TransactionCase\nclass TestOrder(TransactionCase):\n"
                           "    def test_done(self):\n        self.env['shop.order'].action_done()\n",
}

with tempfile.TemporaryDirectory() as src:
    for rel, body in BASE.items():
        p = os.path.join(src, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(body)
    repo = os.path.join(src, "project_18", "shop")
    for rel, body in PROJ.items():
        p = os.path.join(repo, "shop_ext", rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(body)
    g = ["git", "-C", repo, "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q", repo], check=True)
    subprocess.run(g + ["add", "."], check=True)
    subprocess.run(g + ["commit", "-qm", "base"], check=True)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))

    def run(*args):
        r = subprocess.run([sys.executable, TOOL, *args], cwd=repo, env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout

    # ── trace from the (nested) menu ──
    out = run("trace", "base.menu_orders")
    for needle in ("menu Shop / Orders", "-> action base.action_orders", "model shop.order", "base.view_order_form",
                   "\"Mark done\" -> shop.order.action_done  [2 def(s), project: shop_ext]"):
        assert needle in out, f"missing {needle!r}\n{out}"

    # ── trace a method: entry points, run order, resolved calls (loop alias, lambda, field hop) ──
    out = run("trace", "shop.order.action_done", "--depth", "2")
    for needle in ("button         \"Mark done\" in base.view_order_form", "cron           base.cron_done \"Close orders\"",
                   "1. shop_ext", "<- project", "2. base", "calls: super()",
                   "shop.line._settle", "_is_ready", "shop.line._settle: 1 definition(s)"):
        assert needle in out, f"missing {needle!r}\n{out}"
    assert out.index("1. shop_ext") < out.index("2. base"), out          # outermost runs first
    out = run("trace", "shop.order.action_clone")
    assert "calls: _is_ready, shop.line._settle" in out, out             # through `or`, a multi-line copy() and env[]

    # ── impact: remove a used field, change a method, add an unregistered model / file ──
    m = os.path.join(src, "addons", "base", "models", "m.py")
    o = os.path.join(repo, "shop_ext", "models", "order.py")
    open(o, "w").write(PROJ["models/order.py"].replace("    extra = fields.Char(help='e')\n", "")
                       .replace("return super().action_done()", "res = super().action_done()\n        return res"))
    open(os.path.join(repo, "shop_ext", "models", "voucher.py"), "w").write(
        "from odoo import models, fields\nclass Voucher(models.Model):\n    _name = 'shop.voucher'\n    code = fields.Char(help='c')\n")
    open(os.path.join(repo, "shop_ext", "views", "voucher.xml"), "w").write("<odoo>\n</odoo>\n")
    out = run("impact")
    for needle in ("REMOVED  field     shop.order.extra", "STILL USED in 1 place(s): this will break",
                   "views/ext.xml:", "changed  method    shop.order.action_done",
                   "chain: 2 definitions", "reached from:",
                   "ADDED    model     shop.voucher",
                   "voucher.py is not imported in", "views/voucher.xml is not listed in __manifest__.py",
                   "new model shop.voucher has no access rows", "--test-tags=/shop_ext:TestOrder"):
        assert needle in out, f"missing {needle!r}\n{out}"
    assert m  # core untouched
    # a removed field that a view still uses must be called out (base view uses old_note; remove it in a project override)
    open(o, "a").write("    old_note = fields.Char(help='overridden')\n")
    subprocess.run(g + ["add", "."], check=True)
    subprocess.run(g + ["commit", "-qm", "add override"], check=True)
    text = open(o).read()                      # read BEFORE opening for write (that truncates)
    open(o, "w").write(text.replace("    old_note = fields.Char(help='overridden')\n", ""))
    out = run("impact")
    assert "REMOVED  field     shop.order.old_note" in out and "still defined elsewhere: base" in out, out
print("ok")
