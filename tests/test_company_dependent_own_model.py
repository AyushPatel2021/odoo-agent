"""Run: python3 tests/test_company_dependent_own_model.py
Checks that a write to company_id on the module's own model is not flagged as a company_dependent write because another
model has such a field.
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_runtime  # noqa: E402


class Ix:
    """Only product.template has a company_dependent `company_id` (a stand-in for the real index)."""
    def q(self, sql, params):
        return [(1,)] if params[0] == "company_id" and ("c.model = ?" not in sql or params[1] == "product.template") else []


def findings(src):
    lines = src.splitlines()
    return [f for f in verify_runtime.check_company_dependent_loop(Ix(), lines, set(range(1, len(lines) + 1)), ast.parse(src))
            if f[2] == "company-dependent"]


OWN = "class V(models.Model):\n    _name = 'service.visit'\n    def f(self):\n        for visit in self:\n            visit.company_id = 1\n"
REAL = "class P(models.Model):\n    _inherit = 'product.template'\n    def f(self):\n        for p in self:\n            p.company_id = 1\n"
OTHER = "class V(models.Model):\n    _name = 'service.visit'\n    def f(self, products):\n        for p in products:\n            p.company_id = 1\n"
assert findings(OWN) == [], findings(OWN)
assert len(findings(REAL)) == 1, findings(REAL)
assert len(findings(OTHER)) == 1, findings(OTHER)        # not over self: the model is unknown, as before
print("ok")
