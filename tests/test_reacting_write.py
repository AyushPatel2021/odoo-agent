"""Run: python3 tests/test_reacting_write.py
Checks the reacting-write and dropped-hook-call diff rules on their bad and fixed forms (fake Odoo 20 checkout).
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import index, verify_runtime  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n    def write(self, vals):\n        pass\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/shop/__manifest__.py", "{'name': 'shop', 'depends': ['base']}")
    shop = write(src, "addons/shop/models/o.py",
                 "from odoo import models, fields\nclass O(models.Model):\n    _name = 'shop.order'\n"
                 "    carrier_id = fields.Many2one('shop.carrier')\n    pickup = fields.Char()\n"
                 "    def _set_method(self, c):\n        self.carrier_id = c\n"
                 "    def _need_prop(self):\n        return True\n"
                 "    def refresh(self):\n        if self._need_prop():\n            return 1\n")
    write(src, "addons/shop_stock/__manifest__.py", "{'name': 'shop_stock', 'depends': ['shop']}")
    write(src, "addons/shop_stock/models/o.py",
          "from odoo import models\nclass O(models.Model):\n    _inherit = 'shop.order'\n"
          "    def write(self, vals):\n        if 'carrier_id' in vals:\n            for order in self:\n"
          "                order.pickup = False\n        return super().write(vals)\n"
          "    def _need_prop(self):\n        return False\n")
    subprocess.run(["git", "init", "-q", src])
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)

    def run(fn, text, added, old=None):
        lines = text.split("\n")
        tree = ast.parse(text)
        return [g[2] for g in (fn(ix, shop, lines, added, tree) if old is None else fn(ix, shop, lines, added, tree, old))]

    base = open(shop).read()
    # reacting-write: a new call of a setter whose field another module's write() reacts to by resetting data
    bad = base.replace("            return 1\n", "            self._set_method(self.carrier_id)\n            return 1\n")
    n = bad.split("\n").index("            self._set_method(self.carrier_id)") + 1
    assert run(verify_runtime.check_reacting_writes, bad, {n}) == ["reacting-write"]
    ok = bad.replace("self._set_method(", "self.with_context(keep_x=True)._set_method(")
    assert run(verify_runtime.check_reacting_writes, ok, {n}) == ["reacting-write"]     # the override does not read the flag
    assert run(verify_runtime.check_reacting_writes, base, set()) == []
    # the same patch adds the flag check to the reacting write(): read as patched, the warning goes
    _stock = os.path.join(src, "addons/shop_stock/models/o.py")
    _patched = open(_stock).read().replace("if 'carrier_id' in vals:", "if 'carrier_id' in vals and not self.env.context.get('keep_x'):").split("\n")
    _lines = ok.split("\n")
    assert [g[2] for g in verify_runtime.check_reacting_writes(ix, shop, _lines, {n}, ast.parse(ok), {_stock: _patched})] == []
    # dropped-hook-call: the diff removes a call another module overrides
    dropped = base.replace("        if self._need_prop():\n            return 1\n", "        return 1\n")
    assert run(verify_runtime.check_dropped_hook_call, dropped, {len(dropped.split(chr(10))) - 1}, base) == ["dropped-hook-call"]
    assert run(verify_runtime.check_dropped_hook_call, base, {12}, base) == []
print("ok: reacting-write, dropped-hook-call")
