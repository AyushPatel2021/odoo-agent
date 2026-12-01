"""Run: python3 tests/test_writers.py
Checks every place that sets a field; write-once and overwriting create are flagged.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent")

with tempfile.TemporaryDirectory() as src:
    files = {"odoo-bin": "", "odoo/release.py": "version_info = (20, 0, 0, 'final', 0, '')\n",
             "odoo/models.py": "class BaseModel:\n    _name = None\n",
             "addons/base/__manifest__.py": "{'name': 'base', 'depends': []}",
             "addons/shop/__manifest__.py": "{'name': 'shop', 'depends': ['base']}",
             "addons/shop/models/m.py": (
                 "from odoo import api, models, fields\n"
                 "class Order(models.Model):\n    _name = 'shop.order'\n"
                 "    deadline = fields.Date(compute='_compute_deadline', store=True, help='d')\n"
                 "    note = fields.Char(help='n')\n"
                 "    line_ids = fields.One2many('shop.line', 'order_id', help='l')\n"
                 "    @api.depends('line_ids.deadline')\n    def _compute_deadline(self):\n"
                 "        for order in self:\n            if not order.deadline:\n"
                 "                order.deadline = min(order.line_ids.mapped('deadline'), default=False)\n"
                 "    def _line_vals(self):\n"
                 "        return {'order_id': self.id, 'deadline': self.deadline, 'qty': 1}\n"
                 "    def action_push(self):\n"
                 "        lines = (self.line_ids | self.line_ids)\n        for line in lines:\n"
                 "            line.deadline = self.deadline\n"
                 "    @api.model_create_multi\n    def create(self, vals_list):\n"
                 "        for vals in vals_list:\n            vals.setdefault('note', 'x')\n"
                 "            if 'note' not in vals:\n                vals['note'] = 'y'\n"
                 "        return super().create(vals_list)\n"
                 "class Line(models.Model):\n    _name = 'shop.line'\n"
                 "    order_id = fields.Many2one('shop.order', help='o')\n"
                 "    deadline = fields.Date(copy=False, help='d')\n    qty = fields.Float(help='q')\n"
                 "    def _compute_other(self):\n"
                 "        for line in self:\n            if not line.deadline or line.qty:\n"
                 "                line.deadline = False\n"),
             "addons/shop_mrp/__manifest__.py": "{'name': 'shop_mrp', 'depends': ['shop']}",
             "addons/shop_mrp/models/m.py": (
                 "from odoo import api, models, fields\n"
                 "class Line(models.Model):\n    _inherit = 'shop.line'\n"
                 "    @api.model_create_multi\n    def create(self, vals_list):\n"
                 "        for values in vals_list:\n            order = self.env['shop.order'].browse(values.get('order_id'))\n"
                 "            if order:\n                values['deadline'] = order.deadline\n"
                 "        return super().create(vals_list)\n"),
             # does not depend on shop: it cannot write shop.line, so its look-alike line is skipped
             "addons/other/__manifest__.py": "{'name': 'other', 'depends': ['base']}",
             "addons/other/models/m.py": (
                 "from odoo import models, fields\n"
                 "class Thing(models.Model):\n    _name = 'other.thing'\n    deadline = fields.Date(help='d')\n"
                 "    def go(self):\n        self.env['shop.line'].create({'deadline': 1})\n")}
    for rel, body in files.items():
        p = os.path.join(src, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(body)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))

    def writers(*args):
        r = subprocess.run([sys.executable, TOOL, "writers", *args], cwd=src, env=env, capture_output=True, text=True)
        return r.stdout + r.stderr

    out = writers("shop.order", "deadline")
    assert "WRITE-ONCE  compute   shop.order._compute_deadline  addons/shop/models/m.py:11" in out, out
    assert "when: not order.deadline" in out, out

    out = writers("shop.line.deadline")                 # model.field form
    assert "OVERWRITES  create()  shop.line.create  addons/shop_mrp/models/m.py:9" in out, out
    assert "copy:  copy=False: record.copy() does not carry deadline" in out and "shop_mrp/models/m.py:9 sets it" in out, out
    assert "shop.order.action_push  addons/shop/models/m.py:17" in out, out        # receiver through a union + loop
    assert "vals      shop.order._line_vals  addons/shop/models/m.py:13" in out, out  # values prepared for create
    assert "_compute_other" in out and "WRITE-ONCE  method" not in out, out        # `not x or ...` is no guard
    assert "other.thing" not in out, out                                            # cannot see shop.line

    out = writers("shop.order", "note")                 # guarded fills: nothing flagged
    assert "setdefault" in out and "fills it only when the caller passed none" in out, out
    assert "only when the caller's vals say so" in out and "OVERWRITES" not in out, out
print("ok")
