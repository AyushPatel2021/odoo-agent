"""Run: python3 tests/test_round9_mu.py
maybe-unbound, round 9: caller contracts and data invariants that the code itself proves (values an if chain
enumerates, required fields read through the index, a helper's only call sites, tests that cannot be false). Each
shape: the core form stays quiet, the bug the rule is for still fires.
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import index, verify_runtime as vr  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def mu(body, ix=None):
    L = body.splitlines()
    return [g[0] for g in vr.check_maybe_unbound(L, set(range(1, len(L) + 1)), ast.parse(body), ix)]


# ── sibling ifs enumerate every value an outer test allows (pyloan.py _get_day_count) ──
EN = ("def f(method, y):\n    if method in {'A', 'B'}:\n        if method == 'A':\n            d = 1\n"
      "        if method == 'B':\n            d = 2\n        print(d)\n")
assert mu(EN) == []
assert mu(EN.replace("{'A', 'B'}", "{'A', 'B', 'C'}")) == [7]               # 'C' sets nothing
assert mu(EN.replace("        if method == 'B':\n", "        method = y\n        if method == 'B':\n")) == [8]
# the read must come after the ifs, in their block
assert mu(EN.replace("        print(d)\n", "    print(d)\n")) == [7]
print("ok: maybe-unbound: enumerated values")

# ── tests that cannot be false ──
# a local holding an iterator object / a json text (mail_message.py filter(...), l10n_in_edi json.dumps)
IT = "def f(rs, a):\n    todo = filter(None, rs)\n    if a and todo:\n        m = 1\n    if a:\n        print(m)\n"
assert mu(IT) == []
assert mu(IT.replace("filter(None, rs)", "list(filter(None, rs))")) == [6]
JS = "import json\ndef f(d):\n    dump = json.dumps(d)\n    if dump:\n        att = 1\n    print(att)\n"
assert mu(JS) == []
assert mu(JS.replace("json.dumps(d)", "d.get('x')")) == [6]
print("ok: maybe-unbound: always-true locals")

# ── a helper def only called inside a loop over the guarding collection (sale_project _timesheet_service_generation) ──
HP = ("def f(self, lines):\n    if lines:\n        seen = {}\n    def can(sol):\n        return sol in seen\n"
      "    for sol in lines.sorted('sequence'):\n        if can(sol):\n            pass\n")
assert mu(HP) == []
assert mu(HP.replace("    for sol in lines.sorted('sequence'):\n        if can(sol):\n",
                     "    for sol in self:\n        if can(sol):\n")) == [5]
assert mu(HP + "    return can\n") == [5]                       # passed on: called who knows where
print("ok: maybe-unbound: helper call sites")

# ── a filtered() witness (website_helpdesk_slides helpdesk.py) ──
FW = ("def f(self):\n    without = self.filtered(lambda t: not t.channel_ids)\n    if without:\n        ch = 1\n"
      "    for team in self:\n        if team.channel_ids:\n            pass\n        else:\n            print(ch)\n")
assert mu(FW) == []
assert mu(FW.replace("lambda t: not t.channel_ids", "lambda t: t.channel_ids")) == [9]
print("ok: maybe-unbound: filtered witness")

# ── the same field path of one of the records (stock_picking.py _compute_shipping_weight) ──
SP = ("def f(self):\n    pk = self.line_ids.package_id.sudo()\n    if pk:\n        w = {}\n    for p in self:\n"
      "        for x in p.line_ids.package_id:\n            print(w)\n")
assert mu(SP) == []
assert mu(SP.replace("for x in p.line_ids.package_id", "for x in p.line_ids.result_id")) == [7]
assert mu(SP.replace("    for p in self:\n", "    for p in self.other_ids:\n")) == [7]
print("ok: maybe-unbound: subset of records")

# ── field definitions through the index: required selection / many2one, a field name tested with `in self` ──
with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/mu_mod/__manifest__.py", "{'name': 'mu_mod', 'depends': ['base']}")
    write(src, "addons/mu_mod/models/rs.py", "from odoo import fields, models\nclass RS(models.Model):\n"
          "    _name = 'mu.ruleset'\n    mode = fields.Selection([('max', 'Max'), ('sum', 'Sum')], required=True)\n"
          "    loose = fields.Selection([('max', 'Max'), ('sum', 'Sum')])\n")
    write(src, "addons/mu_add/__manifest__.py", "{'name': 'mu_add', 'depends': ['mu_mod']}")
    write(src, "addons/mu_add/models/rs.py", "from odoo import fields, models\nclass RS(models.Model):\n"
          "    _inherit = 'mu.ruleset'\n    grown = fields.Selection([('max', 'Max'), ('sum', 'Sum')], required=True)\n")
    write(src, "addons/mu_add/models/rs2.py", "from odoo import fields, models\nclass RS2(models.Model):\n"
          "    _inherit = 'mu.ruleset'\n    grown = fields.Selection(selection_add=[('avg', 'Average')])\n")
    write(src, "addons/mu_mod/models/rule.py", "from odoo import fields, models\nclass R(models.Model):\n"
          "    _name = 'mu.rule'\n    ruleset_id = fields.Many2one('mu.ruleset', required=True)\n"
          "    other_id = fields.Many2one('mu.ruleset')\n    line_ids = fields.One2many('mu.rule', 'ruleset_id')\n")
    subprocess.run(["git", "init", "-q", src])
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)
    head = "from odoo import api, fields, models\nclass R(models.Model):\n    _inherit = 'mu.rule'\n"
    # hr_attendance_overtime_rule.py _extra_overtime_vals: both values of a required selection handled
    SEL = head + ("    def f(self):\n        paid = self.filtered('paid')\n        if not paid:\n            return\n"
                  "        if self.ruleset_id.mode == 'max':\n            r = 1\n        if self.ruleset_id.mode == 'sum':\n"
                  "            r = 2\n        return r\n")
    assert mu(SEL, ix) == []
    assert mu(SEL) == [12]                                            # no index: nothing proves the values
    assert mu(SEL.replace(".mode ", ".loose "), ix) == [12]           # not required: may be empty
    assert mu(SEL.replace(".mode ", ".grown "), ix) == [12]           # another module adds 'avg'
    assert mu(SEL.replace("self.ruleset_id.", "self.other_id."), ix) == [12]   # the many2one may be empty
    assert mu(SEL.replace("        if not paid:\n            return\n", ""), ix) == [10]   # self may be empty
    assert mu(SEL.replace("    def f(self):\n", "    @api.depends('ruleset_id')\n    def f(self):\n"), ix) == [13]
    # hr_leave_allocation.py _track_template_parameters: a required many2one after ensure_one()
    REQ = head + ("    def f(self):\n        self.ensure_one()\n        if self.ruleset_id:\n            p = 1\n"
                  "        return p\n")
    assert mu(REQ, ix) == []
    assert mu(REQ.replace("self.ruleset_id:", "self.other_id:"), ix) == [8]
    assert mu(REQ.replace("        self.ensure_one()\n", ""), ix) == [7]
    # mrp_production.py write: `'workorder_ids' in self` tests a field name of the model
    FN = head + ("    def f(self):\n        if 'line_ids' in self:\n            todo = 1\n        return todo\n")
    assert mu(FN, ix) == []
    assert mu(FN.replace("'line_ids'", "'nope_ids'"), ix) == [7]
print("ok: maybe-unbound: field definitions (required selection / many2one, field name in self)")
