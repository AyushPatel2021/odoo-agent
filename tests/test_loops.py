"""Run: python3 tests/test_loops.py  (or-precedence and self-in-loop: two slips found in Odoo 20's own code)."""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent.verify_loops import check_loops  # noqa: E402


def run(src):
    lines = src.split("\n")
    return [(f[0], f[2]) for f in check_loops(lines, set(range(1, len(lines) + 1)), ast.parse(src))]


# or-precedence: portal_share.py on 20 (always truthy), and the right forms stay quiet
bug = "def f(self):\n    signup = self.env['ir.config_parameter'].get_str('k') or 'b2c' == 'b2c'\n"
assert run(bug) == [(2, "or-precedence")], run(bug)
assert run("def f(x):\n    return (x or 'b2c') == 'b2c'\n") == []
assert run("def f(x, y):\n    return x or y == 'b2c'\n") == []           # a real comparison of a variable
print("ok: or-precedence")

# self-in-loop: hr_recruitment_survey_invite.py on 20 (Expected singleton with 2 wizards)
bug = """def _compute_mode(self):
    for invite in self:
        if not invite.single_survey_id:
            invite.mode = 'token'
        else:
            invite.mode = self.single_survey_id.access_mode
"""
assert run(bug) == [(6, "self-in-loop")], run(bug)
ok = """def _compute_mode(self):
    for invite in self:
        invite.mode = invite.single_survey_id.access_mode or self.env.company.name
        self._helper(invite)
        ids = self.ids
"""
assert run(ok) == [], run(ok)
one = "def action(self):\n    self.ensure_one()\n    for rec in self:\n        rec.x = self.name\n"
assert run(one) == [], "ensure_one before the loop: self is one record"
print("ok: self-in-loop")

cls_attr = "def f(self):\n    for r in self:\n        r.e = r[self._primary_email]\n"
assert run(cls_attr) == [], "a _class attribute is not a field read"
settings = "class S(models.TransientModel):\n    _inherit = 'res.config.settings'\n\n    def f(self):\n        for r in self:\n            r.x = self.company_id.name\n"
assert run(settings) == [], "res.config.settings is always one record"
print("ok: class attributes and settings")

const = "def f(self):\n    for r in self:\n        r.x = r.name[:self.MAX_LEN]\n"
assert run(const) == [], "an UPPER_CASE class constant is not a field read"
print("ok: class constants")

wizard = "class W(models.TransientModel):\n    _name = 'w'\n\n    def _compute_x(self):\n        for r in self:\n            r.x = self.name\n"
assert run(wizard) == [], "a TransientModel is one wizard per dialog"
onch = "@api.onchange('a')\ndef _onchange_a(self):\n    for r in self:\n        r.b = self.a\n"
assert run(onch) == [], "an onchange sees one record"
ln = "def f(self):\n    for r in self:\n        r.n = len(self.order_id)\n"
assert run(ln) == [], "len(self.x) reads the recordset on purpose"
print("ok: wizard, onchange, len")

# relational union in a truth test / `in` / mapped never raises (mass_mailing utm_campaign.py, core sweep A0145):
# quiet; a scalar read on the same relation (.name) and an undeclared field keep firing (account_payment.py A0007)
union = """class C(models.Model):
    winner_id = fields.Many2one('m')
    tag_ids = fields.Many2many('t')
    name = fields.Char()

    def _compute_done(self):
        for c in self:
            c.done = bool(self.winner_id)
            c.x = 1 if not self.winner_id else 2
            if self.winner_id and c.tag_ids:
                c.y = c.tag_ids[:1] in self.tag_ids
            c.z = self.tag_ids.mapped('name')
"""
assert run(union) == [], run(union)
scalar = union.replace("bool(self.winner_id)", "self.winner_id.name").replace("c.z = self.tag_ids", "c.z = self.other_ids")
assert run(scalar) == [(8, "self-in-loop"), (12, "self-in-loop")], run(scalar)
assert run(union.replace("winner_id = fields.Many2one('m')", "")) == [(8, "self-in-loop"), (9, "self-in-loop"),
                                                                     (10, "self-in-loop")], "undeclared: unknown kind"
print("ok: relational union tests")
