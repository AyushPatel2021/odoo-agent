"""Run: python3 tests/test_round10_exl_a.py
Round 10 last false alarms (set A): a null-case on a private helper whose callers all test the value first, and an
api / unknown-model in a private test helper nothing calls, stay quiet; the real shapes next to them still fire.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import verify  # noqa: E402

oc = SourceFileLoader("odoo_check_r10exla", os.path.join(HERE, "..", "bin", "odoo-check")).load_module()


def write(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


class Ix:
    def __init__(self, roots):
        self.roots = roots


# ── null-case: callers filter the records on the value (sale_purchase sale_order_line.py
# _purchase_service_match_supplier, reached through _purchase_service_create from a loop or a filtered() that tests
# line.product_id.service_tracking) ──
C = "CHECK(display_type IS NULL OR (product_id IS NULL AND price_unit = 0))"
LINE = """class L(models.Model):
    _inherit = 'sale.order.line'

    def write(self, vals):
        lines = self.sudo().filtered(lambda r: r.product_id.with_company(r._company()).kind == 'x')
        res = super().write(vals)
        lines._increase()
        return res

    def _increase(self):
        for line in self:
            line._create()

    def _match(self):
        return self.product_id._select()

    def _create(self):
        for line in self:
            line = line.with_company(line._company())
            line._match()

    def _gen(self):
        for line in self:
            if line.product_id.kind == 'x':
                line._create()
"""
with tempfile.TemporaryDirectory() as src:
    write(src, "addons/sp/models/line.py", LINE)
    ix = Ix([os.path.join(src, "addons")])
    assert verify._callers_guard(ix, "_match", "product_id", C)
    assert not verify._callers_guard(ix, "_select_other", "product_id", C), "no call at all proves nothing"
    write(src, "addons/sp2/models/line2.py", "class M(models.Model):\n    _inherit = 'sale.order.line'\n\n"
          "    def _other(self):\n        for line in self.order_line:\n            line._create()\n")
    assert not verify._callers_guard(ix, "_match", "product_id", C), "a caller looping over every line still fires"
    write(src, "addons/sp2/models/line2.py", "class M(models.Model):\n    _inherit = 'sale.order.line'\n\n"
          "    def action_go(self):\n        self._match()\n")
    assert not verify._callers_guard(ix, "_match", "product_id", C), "a public caller with no test still fires"
print("ok: null-case private helper whose callers test the value")

# ── api / unknown-model: a private test helper nothing calls (enterprise l10n_mx_xml_polizas test_xml_polizas.py
# _get_xml_polizas_data); a private hook a base class calls, or a called helper, still fires ──
TEST = """class T(TransactionCase):
    def _dead(self):
        self.env['gone.model']

    def _used(self):
        self.env['gone.model']

    def _hook(self):
        self.env['gone.model']

    def test_a(self):
        self._used()
"""
MSG = "model 'gone.model' does not exist here"
with tempfile.TemporaryDirectory() as src:
    p = write(src, "mod/tests/test_t.py", TEST)
    write(src, "mod/__manifest__.py", "{'name': 'mod'}")
    write(src, "base_t/tests/common.py", "class Base(TransactionCase):\n    def _hook(self):\n        pass\n\n"
          "    def test_b(self):\n        self._hook()\n")
    found = [(p, ln, "ERROR", "unknown-model", MSG) for ln in (3, 6, 9)]
    kept = [f[1] for f in oc._quiet_api(p, TEST.split("\n"), found, src)]
    assert kept == [6, 9], kept
print("ok: unknown-model in a private test helper nothing calls")
