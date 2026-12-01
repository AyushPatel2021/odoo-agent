"""Run: python3 tests/test_fixpoints.py
Checks `fixpoints` (chain, conditional super, hooks, overriders, callers, context flags) on a fake checkout.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "bin", "odoo-agent")
sys.path.insert(0, os.path.join(HERE, ".."))

SHOP = (
    "from odoo import models, fields\n"
    "class Order(models.Model):\n    _name = 'shop.order'\n"
    "    a = fields.Char(help='a')\n    b = fields.Char(help='b')\n"
    "    def _get_rate(self):\n        return 1\n"
    "    def _lines_to_sum(self):\n        return self\n"
    "    def _prepare_x(self):\n"
    "        for line in self._lines_to_sum():\n            line.a = self._get_rate()\n"
    "        self.write({'a': 1, 'b': 2})\n        return {}\n"
    "    def _reset(self):\n        self.write({'a': False, 'b': False})\n"
    "    def action_go(self):\n        return self._prepare_x()\n"
    "    def action_ctx(self):\n        return self.with_context(skip_rate=True)._get_rate()\n")
FILES = {"odoo-bin": "", "odoo/release.py": "version_info = (20, 0, 0, 'final', 0, '')\n",
         "odoo/models.py": "class BaseModel:\n    _name = None\n",
         "addons/base/__manifest__.py": "{'name': 'base', 'depends': []}",
         "addons/shop/__manifest__.py": "{'name': 'shop', 'depends': ['base']}",
         "addons/shop/models/m.py": SHOP,
         # another model with the same field names: its own writes are no core path of shop.order; its write ON
         # shop.order records (through a Many2one) is
         "addons/shop/models/ticket.py": (
             "from odoo import models, fields\n"
             "class Ticket(models.Model):\n    _name = 'shop.ticket'\n"
             "    a = fields.Char(help='a')\n    b = fields.Char(help='b')\n"
             "    order_id = fields.Many2one('shop.order', help='o')\n"
             "    def _close(self):\n        self.write({'a': 1, 'b': 2})\n"
             "    def _push(self):\n        self.order_id.write({'a': 3, 'b': 4})\n"),
         "addons/shop_mrp/__manifest__.py": "{'name': 'shop_mrp', 'depends': ['shop']}",
         "addons/shop_mrp/models/m.py": (
             "from odoo import models\n"
             "class Order(models.Model):\n    _inherit = 'shop.order'\n"
             "    def _get_rate(self):\n        return super()._get_rate() * 2\n"
             "    def _prepare_x(self):\n        if self.a:\n            return super()._prepare_x()\n        return {}\n")}

with tempfile.TemporaryDirectory() as src:
    for rel, body in FILES.items():
        os.makedirs(os.path.dirname(os.path.join(src, rel)), exist_ok=True)
        open(os.path.join(src, rel), "w").write(body)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))

    def fixpoints(*args):
        r = subprocess.run([sys.executable, TOOL, "fixpoints", *args], cwd=src, env=env, capture_output=True, text=True)
        return r.stdout + r.stderr

    out = fixpoints("shop.order._prepare_x")
    assert "shop_mrp" in out and "addons/shop_mrp/models/m.py:6   ! super() only when self.a" in out, out
    assert "_get_rate" in out and "overridden in shop_mrp addons/shop_mrp/models/m.py:4" in out, out                 # hook + its overrider
    assert "shop.order.action_go" in out, out                                          # another caller
    assert "for line in self._lines_to_sum()" in out, out                              # list from a method
    assert "shop.order._reset" in out and "sets a, b" in out, out                      # core path
    assert "shop.ticket._close" not in out and "shop.ticket._push" in out, out          # resolved by model
    assert "skip_rate" in out, out                                                     # context flag core passes
    assert "checklist" in out and "—" not in out and "–" not in out, out
    assert len(out.splitlines()) <= 60, out
    assert fixpoints("addons/shop/models/m.py:11").startswith("# fixpoints shop.order._prepare_x"), out  # file:line

print("ok")
