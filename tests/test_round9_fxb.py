"""Run: python3 tests/test_round9_fxb.py
Round 9 core sweep shapes of api, null-case, depends and loop-no-savepoint that are correct Odoo code stay quiet; the
real bug shape next to each still fires.
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import index, verify, verify_traps5  # noqa: E402

oc = SourceFileLoader("odoo_check_r9fxb", os.path.join(HERE, "..", "bin", "odoo-check")).load_module()
TMP = tempfile.mkdtemp()


def write(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


def quiet_api(path, text, findings, src=None):
    """lines of the api findings odoo-check keeps; findings = [(line, message)]"""
    found = [(path, ln, "ERROR", "api", msg) for ln, msg in findings]
    return [f[1] for f in oc._quiet_api(path, text.split("\n"), found, src)]


def field(name, create=False):
    return f"m has no field {name!r} in this Odoo version (renamed or removed?): " + \
        ("the create / write raises 'Invalid field'" if create else "reading it raises AttributeError")


# ── api: a skipped test never runs (bare @unittest.skip: enterprise 20 account_asset test_account_asset.py; a first
# statement self.skipTest(...): l10n_au_hr_payroll_account test_single_touch_payroll.py) ──
T = os.path.join(TMP, "m", "tests", "test_x.py")
SKIP = """class T(TransactionCase):
    @unittest.skip     # until merged
    def test_a(self):
        self.r.gone
    def test_b(self):
        \"\"\"doc\"\"\"
        self.skipTest("later")
        def inner():
            self.env['m'].create({'gone': 1})
        inner()
    def test_c(self):
        self.r.gone
        self.skipTest("too late")
"""
assert quiet_api(T, SKIP, [(4, field("gone")), (9, field("gone", True)), (12, field("gone"))]) == [12]
print("ok: api skipped tests")

# ── api: a read guarded by hasattr(obj, 'f') / 'f' in obj reads obj's optional fields (enterprise 18 l10n_de_pos_cert
# pos_order_line.py: hasattr(config, 'settle_due_product_id') then config.deposit_product_id; enterprise 20
# l10n_za_hr_payroll_account test_salary_rules.py: if 'overtime_deductible' in work_entry_type) ──
P = os.path.join(TMP, "m", "models", "x.py")
GUARD = """class X(models.Model):
    def go(self, config, wet):
        if hasattr(self.order_id.config_id, 'settle_due_product_id'):
            a = [self.order_id.config_id.settle_due_product_id.id, self.order_id.config_id.deposit_product_id.id]
            b = self.other_id.deposit_product_id
        if 'overtime_deductible' in wet:
            wet.overtime_deductible = False
        if 'f' in wet._fields and wet.f:
            pass
        config.deposit_product_id
"""
got = quiet_api(P, GUARD, [(4, field("settle_due_product_id")), (4, field("deposit_product_id")),
                           (5, field("deposit_product_id")), (7, field("overtime_deductible")), (8, field("f")),
                           (10, field("deposit_product_id"))])
assert got == [5, 10], got
print("ok: api guarded reads")

# ── api: a bad create key in a test expecting AccessError: the ACL check runs first (enterprise 18-20
# documents_spreadsheet test_spreadsheet_collaborative.py test_create_user) ──
ACC = """class T(TransactionCase):
    def test_a(self):
        with self.assertRaises(AccessError):
            self.env['m'].with_user(u).create({'gone': 1})
        with self.assertRaises(UserError):
            self.env['m'].create({'gone': 1})
        with self.assertRaises(AccessError):
            self.r.gone
"""
assert quiet_api(T, ACC, [(4, field("gone", True)), (6, field("gone", True)), (8, field("gone"))]) == [6, 8]
print("ok: api create inside assertRaises(AccessError)")

# ── api: a test helper nothing calls (enterprise 20 l10n_au_hr_payroll_account test_single_touch_payroll.py
# create_leave, beside a nested create_leave of the same name) ──
SRC = os.path.join(TMP, "src")
HELP = """class T(TransactionCase):
    def make_leave(self):
        self.env['m'].create({'gone': 1})

    def used_helper(self):
        self.env['m'].create({'gone': 1})

    def test_a(self):
        def make_leave():
            pass
        make_leave()
        self.used_helper()
"""
HT = write(SRC, "mod/tests/test_h.py", HELP)
assert quiet_api(HT, HELP, [(3, field("gone", True)), (6, field("gone", True))], SRC) == [6]
write(SRC, "third/tests/test_t.py", "class Other(TransactionCase):\n    def make_leave(self):\n        pass\n"
      "    def test_t(self):\n        self.make_leave()\n")
assert quiet_api(HT, HELP, [(3, field("gone", True))], SRC) == [], "another class's own make_leave is no call of ours"
write(SRC, "other/tests/test_o.py", "from ...mod.tests.test_h import T\nclass O(T):\n    def test_o(self):\n"
      "        self.make_leave()\n")
assert quiet_api(HT, HELP, [(3, field("gone", True))], SRC) == [3], "a subclass in another module calls it"
print("ok: api unused test helper")

# ── api reads: a self.env.ref(...) over three lines keeps the line numbers of the findings after it (enterprise 20
# l10n_za_hr_payroll_account test_salary_rules.py reported its guarded read 2 lines early) ──
from odoo_agent.verify_flow import _same_lines  # noqa: E402
SPAN = "self.env.ref(\n    'a.b'\n)"
assert len(_same_lines("__ref0", SPAN)) == len(SPAN) and _same_lines("__ref0", SPAN).count("\n") == 2
print("ok: api read lines after a multi-line env.ref")

# ── null-case: a method that only reads fields of an empty recordset, returns it, or hands it on (sale_management 18
# get_product_multiline_description_sale; bus 20 _bus_channels: `return self` / self.sudo().user_ids._bus_channels()) ──
with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/base/models/m.py", """from odoo import fields, models


class P(models.Model):
    _name = 'res.partner'
    name = fields.Char()
    description = fields.Char()
    user_ids = fields.One2many('res.users', 'partner_id')
    tag_ids = fields.Many2many('res.partner')

    def describe(self):
        name = self.display_name
        if self.description:
            name += self.description
        return name

    def channels(self):
        return self.sudo().with_context(active_test=True).user_ids.channels()

    def first_tag(self):
        return self.tag_ids.filtered(lambda t: t.name)[:1]

    def needs_one(self):
        self.ensure_one()
        return self.name

    def via_field(self):
        return self.tag_ids.needs_one()

    def indexed(self):
        return self[0].name

    def cycle(self):
        return self.tag_ids.cycle()

    def cycle_bad(self):
        self.ensure_one()
        return self.tag_ids.cycle_bad()


class U(models.Model):
    _name = 'res.users'
    partner_id = fields.Many2one('res.partner')

    def channels(self):
        return self
""")
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)
    for meth in ("describe", "channels", "first_tag", "cycle"):
        assert verify._callee_takes_empty(ix, "res.partner", meth), meth
    for meth in ("needs_one", "via_field", "indexed", "cycle_bad"):
        assert not verify._callee_takes_empty(ix, "res.partner", meth), meth
print("ok: null-case empty-safe callees")

# ── null-case: a guard on a field related through the same many2one (enterprise 20 documents_document.py
# _get_is_multipage: `if self.mimetype not in (...)` before self.raw.open(), both related to attachment_id) ──
C = "check(type != 'request' OR attachment_id IS NOT NULL)"
FN = ["    def go(self):", "        if self.mimetype not in ('application/pdf',):", "            return None",
      "        self.raw.open()"]
assert verify._guarded_above(FN, "raw", C, {"mimetype"})
assert not verify._guarded_above(FN, "raw", C), "no sibling given: the mimetype test says nothing"
print("ok: null-case guard on a related sibling")

# ── loop-no-savepoint: the item's failure is posted on it and the cron caller commits / rolls back per batch
# (enterprise 18-20 delivery_starshipit get_starshipit_price_update) ──
LOOP = """class C(models.Model):
    def update(self, pickings):
        for p in pickings:
            try:
                p.write({'price': 1})
            except Exception as e:
                HANDLER
"""
CRON = """class S(models.Model):
    def _cron(self):
        for carrier, pickings in groups:
            try:
                carrier.update(pickings)
                self.env.cr.commit()
            except Exception:
                self.env.cr.rollback()
"""


class Mod:
    def __init__(self, py):
        self.py = py


def loop(handler, cron=CRON):
    tree = ast.parse(LOOP.replace("HANDLER", handler))
    return [f[0] for f in verify_traps5.check_loop_savepoint(tree, {4}, Mod({"/m/models/s.py": cron}))]


POST = "p.message_post(body=str(e))"
assert loop(POST) == []
assert loop("_logger.exception('x')") == [4], "logged only: the partial item stays unseen"
assert loop(POST, CRON.replace("            except Exception:\n                self.env.cr.rollback()\n",
                               "            except Exception:\n                pass\n")) == [4], "no per-batch rollback"
assert loop(POST, "") == [4], "no caller found"
print("ok: loop-no-savepoint reported item + per-batch rollback")

# ── depends: a field the module itself attaches after the class (base ir_rule.py setattr(IrRule, 'global', ...))
# defines nothing elsewhere: no "comes from , which base does not depend on" ──
with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (19, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "odoo/addons/base/models/m.py", "from odoo import fields, models\n\n\nclass IrRule(models.Model):\n"
          "    _name = 'ir.rule'\n    name = fields.Char()\n\n\nglobal_ = fields.Boolean()\nsetattr(IrRule, 'global', global_)\n")
    write(src, "addons/other/__manifest__.py", "{'name': 'other', 'depends': ['base']}")
    write(src, "addons/other/models/m.py", "from odoo import fields, models\n\n\nclass R(models.Model):\n"
          "    _inherit = 'ir.rule'\n    extra = fields.Char()\n")
    ix = index.Index(src, [os.path.join(src, "odoo", "addons"), os.path.join(src, "addons")], quiet=True)
    assert verify._field_finding(ix, "ir.rule", "global", 3, {"base"}, {}, "base") == []
    got = verify._field_finding(ix, "ir.rule", "extra", 3, {"base"}, {}, "base")
    assert got and got[0][2] == "depends" and "comes from other" in got[0][3], got
print("ok: depends field attached after the class")
