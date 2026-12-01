"""Run: python3 tests/test_same_label.py
Two fields of a model with the same label: Odoo warns at install and users see two identical names. Reported once per
pair, against the model, its mixins and _inherits parents; an override without a string keeps its label; labels
compare exactly (case counts, as in Odoo); a Selection's string is its second argument.
"""
import json
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent.verify_module import check_same_label, field_label  # noqa: E402

assert field_label("department_id", "department_id = fields.Many2one('hr.department')") == "Department"
assert field_label("state", "state = fields.Selection([('a', 'A')], 'Status')") == "Status"
assert field_label("x", "x = fields.Char(related='a.b')") is None


class Ix:
    """The index rows: (model, parents) of classes and (name, code, file, model) of fields."""
    def __init__(self, classes, fields):
        self.classes, self.fields = classes, fields

    def q(self, sql, args=()):
        if "c.parents" in sql:
            return [(json.dumps(p),) for m, p in self.classes if m == args[0]]
        return [f for f in self.fields if f[3] in args]


ix = Ix([("hr.employee", ["mail.thread", "hr.version"])],
        [("department_id", "department_id = fields.Many2one('hr.department')", "/core/hr_version.py", "hr.version"),
         ("vat", "vat = fields.Char(string='Tax ID')", "/core/partner.py", "hr.employee"),
         ("message_ids", "message_ids = fields.One2many('mail.message', 'res_id', string='Messages')", "/core/mt.py", "mail.thread")])
src = ("from odoo import fields, models\n\n\nclass E(models.Model):\n    _inherit = 'hr.employee'\n\n"
       "    it_department_id = fields.Many2one('hr.department', string='Department')\n"     # 7: like the delegated one
       "    vat = fields.Char(tracking=5)\n"                                               # 8: an override keeps 'Tax ID'
       "    repair_ids = fields.One2many('x.r', 'e_id', string='Repairs')\n"                # 9
       "    repair_count = fields.Integer(string='Repairs')\n"                              # 10: the pair, said once
       "    note = fields.Char(string='messages')\n")                                       # 11: case counts
p = "/proj/m/models/e.py"
got = {(ln, msg.split(" has ")[0]) for ln, _lv, rule, msg in check_same_label(ix, p, src.split("\n"), set(range(1, 12)))}
assert got == {(7, "it_department_id"), (10, "repair_count")}, got
assert check_same_label(ix, p, src.split("\n"), {8, 11}) == []                     # only the lines this change wrote
print("ok")

# a class of a module outside the depends (enterprise partner_commission's commission.rule) is no sibling: no label
# clash with its fields, but the _name itself is taken and said
import tempfile  # noqa: E402


class Ix2:
    depends = {"sales_commission": ["sale"], "sale": []}

    def q(self, sql, args=()):
        if "c.parents" in sql:
            return []
        if "distinct c.module" in sql:
            return [("partner_commission",), ("sales_commission",)] if args[0] == "commission.rule" else []
        return [("category_id", "category_id = fields.Many2one('product.category', string='Product Category')",
                 "/ent/partner_commission/models/plan.py", "commission.rule", "partner_commission")]


with tempfile.TemporaryDirectory() as d:
    mod = os.path.join(d, "sales_commission")
    os.makedirs(os.path.join(mod, "models"))
    open(os.path.join(mod, "__manifest__.py"), "w").write("{'name': 's', 'depends': ['sale']}\n")
    src2 = ("from odoo import fields, models\n\n\nclass R(models.Model):\n    _name = 'commission.rule'\n"
            "    _description = 'r'\n    categ_id = fields.Many2one('product.category', string='Product Category')\n")
    got = check_same_label(Ix2(), os.path.join(mod, "models", "r.py"), src2.split("\n"), set(range(1, 8)), mod)
    assert [(ln, rule) for ln, _lv, rule, _m in got] == [(4, "model-name-taken")], got
    assert "partner_commission" in got[0][3] and "sales_commission.rule" in got[0][3], got
print("ok")
