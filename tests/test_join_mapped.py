"""Run: python3 tests/test_join_mapped.py
none-value: ', '.join(recs.mapped('hint')) on an optional text of the module crashes on an empty one. Quiet the Odoo
ways that leave no empty value: filtered on that field first (inline, or into the name a few lines up), a search with
('hint', '!=', False), a computed text (its compute sets it), and a name core models use too (the receiver may be one).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent.verify_calls import check_join_mapped  # noqa: E402

with tempfile.TemporaryDirectory() as d:
    mod = os.path.join(d, "x_mod")
    os.makedirs(os.path.join(mod, "models"))
    open(os.path.join(mod, "__manifest__.py"), "w").write("{'name': 'x'}")
    open(os.path.join(mod, "models", "q.py"), "w").write(
        "from odoo import fields, models\nclass Q(models.Model):\n    _name = 'x.q'\n    hint = fields.Char()\n"
        "    label = fields.Char(compute='_c')\n    name = fields.Char()\n")

    class Ix:
        def q(self, sql, args=()):
            return [(1,)] if args and args[0] == "name" else []     # 'name' is a field of core models too

    def hits(*body):
        L = list(body)
        return [g[0] for g in check_join_mapped(L, set(range(1, len(L) + 1)), mod, {}, Ix())]
    assert hits("t = ', '.join(qs.mapped('hint'))") == [1]                                # the bug: still found
    assert hits("t = ', '.join(qs.filtered('hint').mapped('hint'))") == []
    assert hits("t = ', '.join(qs.filtered(lambda q: q.hint).mapped('hint'))") == []
    assert hits("done = qs.filtered(lambda q: q.hint)", "t = ', '.join(done.mapped('hint'))") == []
    assert hits("got = self.env['x.q'].search(", "    [('hint', '!=', False)])", "t = ', '.join(got.mapped('hint'))") == []
    assert hits("got = self.env['x.q'].search([])", "t = ', '.join(got.mapped('hint'))") == [2]
    assert hits("t = ', '.join(qs.mapped('label'))") == []                                # computed
    assert hits("t = ', '.join(qs.mapped('name'))") == []                                 # core models have it too
print("ok")
