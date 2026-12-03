"""Run: python3 tests/test_round8_fb.py  (round 8, recorded false alarms: each shape Odoo's own code uses on purpose
stays quiet, the real mistake still fires)."""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify, verify_access, verify_behaviour, verify_contract, verify_lint, verify_module  # noqa: E402
from odoo_agent import verify_robustness as vr, verify_runtime, verify_traps5  # noqa: E402


def write(root, files):
    for rel, text in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(text)


def module(files, name="m"):
    m = os.path.join(tempfile.mkdtemp(), name)
    write(m, {"__manifest__.py": "{'name': 'M', 'depends': ['base']}\n", **files})
    return m


ALL = lambda lines: set(range(1, len(lines) + 1))  # noqa: E731

# ── group-direct: a group field on another model (res.group.functional: flat members, no implied groups) ──
G = ["class A(models.Model):", "    _name = 'x.access'",
     "    group_id = fields.Many2one('res.group.functional')",
     "    staff_group_id = fields.Many2one('res.groups')",
     "    def a(self):", "        return self.group_id.user_ids",           # 6 quiet (documents documents_access.py)
     "    def b(self):", "        return self.staff_group_id.user_ids"]     # 8 fires
m = module({"models/a.py": "\n".join(G)})
got = [g[0] for g in vr.check_group_direct(os.path.join(m, "models/a.py"), G, ALL(G), m)]
assert got == [8], got
print("ok: group-direct: a res.group.functional field")

# ── security: an AbstractModel has no table, no company rule applies ──
for kind, fires in (("AbstractModel", False), ("Model", True)):
    m = module({"models/r.py": f"from odoo import fields, models\n\n\nclass C(models.{kind}):\n    _name = 's.res'\n"
                               "    company_id = fields.Many2one('res.company')\n"})
    rows = ["id,name,model_id,group_id/id,operation,domain", "a,a,s.res,base.group_user,crud,"]
    got = [f for f in verify_access.check_security_rows(None, os.path.join(m, "security/ir.access.csv"), rows, {1, 2}, m, {})
           if "company rule" in f[3]]
    assert bool(got) == fires, (kind, got)
print("ok: security: no company rule asked for an AbstractModel")

# ── conditional-super: Odoo's normal load order is (depth, name), so the deeper module's override runs first ──
ix = SimpleNamespace(depends={"base": [], "hr": ["base"], "hr_payroll": ["hr", "hr_contract_salary"],
                              "hr_contract_salary": ["hr"]})
assert verify_runtime._load_key(ix, "hr_payroll") > verify_runtime._load_key(ix, "hr_contract_salary")
print("ok: conditional-super: load order")

# ── dead-setting: a salary rule's python code in data XML reads the flag ──
RULE = ("from odoo import fields, models\n\n\nclass R(models.Model):\n    _inherit = 'hr.salary.rule'\n\n"
        "    x_13th_included = fields.Boolean()\n    x_unread_flag = fields.Boolean()\n")
m = module({"models/r.py": RULE, "data/rules.xml": '<odoo><record id="r" model="hr.salary.rule">'
            '<field name="amount_python_compute">result = rule.x_13th_included and 1</field></record></odoo>'})
got = [f[3].split("'")[1] for f in verify_behaviour.check_dead_settings(RULE.split("\n"), ALL(RULE.split("\n")), m, {})]
assert got == ["x_unread_flag"], got
print("ok: dead-setting: read in a data record's python")

# ── not-imported: a stable leftover marked for removal in master ──
for marker, fires in (("    # TODO remove in master\n", False), ("", True)):
    m = module({"__init__.py": "from . import report\n", "report/__init__.py": "from . import other\n"})
    text = (f"from odoo import models\n\n\nclass V(models.AbstractModel):\n    _inherit = 'x.report'\n\n{marker}"
            "    def _compute_x(self):\n        return 1\n")
    write(m, {"report/stock_valuation_report.py": text})
    L = text.split("\n")
    got = [f for f in verify.check_registration(SimpleNamespace(src=""), os.path.join(m, "report/stock_valuation_report.py"),
                                                L, ALL(L), m, {}) if f[2] == "not-imported"]
    assert bool(got) == fires, (marker, got)
print("ok: not-imported: '# TODO remove in master'")

# ── mail-recipients: partner_to names the record's partner with a fallback of that partner ──
with tempfile.TemporaryDirectory() as src:
    from odoo_agent.verify_ui import check_qweb_and_mail
    write(src, {"odoo/release.py": "version_info = (20, 0, 0, 'final', 0, '')\n",
                "addons/mail/models/mail_template.py": "    use_default_to = fields.Boolean(\n        'D',\n        default=True)\n"})
    ix = SimpleNamespace(src=src, q=lambda *a: [])

    def mail(to):
        xml = ['<odoo><record id="t" model="mail.template"><field name="model_id" ref="model_sale_order"/>',
               f'<field name="partner_to">{to}</field></record></odoo>']
        return [f[2] for f in check_qweb_and_mail(ix, os.path.join(src, "m/data/t.xml"), xml, {1, 2})]
    # sale_gelato 20 mail_template_data.xml
    assert mail("{{ object.partner_id.email and object.partner_id.id or object.partner_id.parent_id.id }}") == []
    assert mail("{{ object.partner_id.parent_id.id }}") == ["mail-recipients"]       # the company, not the contact
    assert mail("{{ object.partner_id.id or object.user_id.partner_id.id }}") == ["mail-recipients"]
    assert mail("") == []                                                             # no partner_to: no crash
print("ok: mail-recipients: the partner with its own fallback")

# ── response-field: a key the code writes on the answer is no read ──
with tempfile.TemporaryDirectory() as d:
    mod = os.path.join(d, "x_mod")
    write(mod, {"__manifest__.py": "{'name': 'x'}", "controllers/main.py":
                "from odoo import http\n\n\nclass A(http.Controller):\n"
                "    @http.route('/x/data', type='jsonrpc', auth='user')\n    def data(self):\n        return {'data': 1}\n"})

    def contract(js):
        path = os.path.join(mod, "static/src/main.js")
        write(mod, {"static/src/main.js": js})
        verify_contract._HANDLERS.clear()
        return [g[2] for g in verify_contract.check_contract(path, js.split("\n"), ALL(js.split("\n")), mod, {}, [])]
    # stock_barcode main.js
    assert contract("async function a() {\n    const res = await rpc('/x/data', {});\n    res.actionId = 3;\n"
                    "    use(res.actionId, res.data);\n}\n") == []
    assert contract("async function a() {\n    const res = await rpc('/x/data', {});\n    const a = res.actionId;\n}\n") \
        == ["response-field"]
print("ok: response-field: a write on the answer")

# ── chatter: a technical log with no form view of its own ──
LOG = ("from odoo import fields, models\n\n\nclass L(models.Model):\n    _name = 'x.call.log'\n"
       "    state = fields.Selection([('a', 'A')])\n")
for arch, fires in (("<list/>", False), ("<form><sheet/></form>", True)):
    m = module({"models/log.py": LOG, "views/v.xml": '<odoo><record id="v" model="ir.ui.view">'
                f'<field name="model">x.call.log</field><field name="arch" type="xml">{arch}</field></record></odoo>'})
    L = LOG.split("\n")
    got = [f for f in verify_lint.check_py_lint(SimpleNamespace(src="/nonexistent", q=lambda *a: []),
                                                os.path.join(m, "models/log.py"), L, ALL(L), m, {}) if f[2] == "chatter"]
    assert bool(got) == fires, (arch, got)
print("ok: chatter: a log shown only as a list")

# ── selection: every part of A + [..] resolved, a constant built by code is unknown ──
with tempfile.TemporaryDirectory() as d:
    f = os.path.join(d, "m.py")
    open(f, "w").write("OPEN = [('ready', 'Ready')]\nSENT = [('sent', 'Sent')]\n"
                       "TYPES = [(k, k) for k in sorted(X)]\nINDEX = [\n    ('btree', 'B'),\n]\n")
    hit = lambda code: {"module": "m", "kind": "Selection", "file": f, "code": code}  # noqa: E731
    with mock.patch.object(verify_module, "member_hits", lambda ix, m, fld: ([hit(
            "state = fields.Selection(selection=OPEN + SENT + [('done', 'Done')])"), hit("state = fields.Selection(tracking=True)")],)):
        assert verify_module._selection(None, "x", "state") == {"ready", "sent", "done"}
    with mock.patch.object(verify_module, "member_hits", lambda ix, m, fld: ([hit("ttype = fields.Selection(selection=TYPES)")],)):
        assert verify_module._selection(None, "x", "ttype") is None             # base ir_model.py FIELD_TYPES
print("ok: selection: composed and computed selections")

# ── on the real checkouts: bad-selection leftovers on core, '' below 20, depends reached only with the module ──
S20, S19 = (os.path.expanduser(f"~/workspace/odoo{v}") for v in (20, 19))
if not (os.path.isdir(S20) and os.path.isdir(S19)):
    print("skipped the checkout cases: no ~/workspace/odoo19 / odoo20")
    sys.exit(0)
from odoo_agent.index import Index  # noqa: E402
ix20 = Index(S20, [S20 + "/odoo/addons", S20 + "/addons"], quiet=True)
SEL = '''from odoo import models


class P(models.Model):
    _inherit = 'purchase.order'

    def x(self):
        a = self.env['purchase.order'].search([('state', 'in', ['purchase', 'done'])])
        b = self.env['purchase.order'].search([('state', 'in', ['done'])])
        if self.state == 'purchase':
            pass
        elif self.state == 'done':
            pass
        if self.state == 'done':
            pass
'''
core = sorted((g[0], g[1]) for g in verify_traps5.check_bad_selection(ix20, ast.parse(SEL), ALL(SEL.split("\n")), core=True))
assert core == [(9, "ERROR"), (14, "ERROR")], core
user = sorted((g[0], g[1]) for g in verify_traps5.check_bad_selection(ix20, ast.parse(SEL), ALL(SEL.split("\n"))))
assert user == [(8, "WARN"), (9, "ERROR"), (12, "ERROR"), (14, "ERROR")], user
# ... but a misspelt value next to valid ones is a real miss on core too (crm_sale_project 'timesheets', A0351)
TYPO = SEL.replace("['purchase', 'done']", "['purchase', 'cancell']").replace("self.state == 'done':\n            pass\n        if",
                                                                               "self.state == 'drafts':\n            pass\n        if")
core = sorted((g[0], g[1]) for g in verify_traps5.check_bad_selection(ix20, ast.parse(TYPO), ALL(TYPO.split("\n")), core=True))
assert core == [(8, "WARN"), (9, "ERROR"), (12, "ERROR"), (14, "ERROR")], core
print("ok: bad-selection: leftovers next to valid values on core")

ix19 = Index(S19, [S19 + "/odoo/addons", S19 + "/addons"], quiet=True)
FL = '''from odoo import models


class V(models.Model):
    _inherit = 'fleet.vehicle'

    def x(self):
        for vehicle in self:
            vehicle.contract_state = ''
            vehicle.contract_state = 'bogus'
'''
got = [g[0] for g in verify_module.check_selection(ix19, FL.split("\n"), ALL(FL.split("\n")))]
assert got == [10], got
got = [g[0] for g in verify_module.check_selection(ix20, FL.split("\n"), ALL(FL.split("\n")))]
assert got == [9, 10], got
print("ok: selection: '' is NULL below 20")

E19 = os.path.join(S19, "enterprise_19")
if os.path.isdir(os.path.join(E19, "l10n_be_hr_payroll")):
    from odoo_agent import verify_paths
    ixe = Index(S19, [S19 + "/odoo/addons", S19 + "/addons", E19], quiet=True)
    p = os.path.join(E19, "l10n_be_hr_payroll/models/hr_version.py")
    L = open(p).read().split("\n")
    dep = lambda: [g[0] for g in verify_paths.check_paths(ixe, L, ALL(L), "l10n_be_hr_payroll", {})  # noqa: E731
                   if g[2] == "depends" and "holidays" in g[3]]
    assert dep() == [], dep()
    with mock.patch.object(verify, "_only_reached_with", lambda *a: False):
        assert dep(), "a compute reached without the field's module still fires"
    print("ok: depends: a compute reached only with the field's module")
