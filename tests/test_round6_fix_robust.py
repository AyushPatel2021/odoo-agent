"""Run: python3 tests/test_round6_fix_robust.py  (round 6, robustness / review rules: shapes Odoo's own code uses on
purpose stay quiet, the real mistake still fires)."""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_robustness as vr  # noqa: E402


def write(root, files):
    for rel, text in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(text)


class FakeIx:
    """The few index answers the rules ask: models, the definitions of one field, module depends."""
    def __init__(self, src, models=(), defs=()):
        self.src, self.depends, self.models, self.defs = src, {}, list(models), list(defs)

    def q(self, sql, args=()):
        if "from members" in sql:
            return [d[1:] for d in self.defs if d[0] == args]
        if "distinct model from classes" in sql:
            return [(m,) for m in self.models]
        return []


MANIFEST = "{'name': 'M', 'depends': ['base']}\n"
ALL = set(range(1, 60))


def secret(files, rel, models=(), defs=()):
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "addons"))
        write(d, {"addons/m/__manifest__.py": MANIFEST, **{f"addons/m/{k}": v for k, v in files.items()}})
        p = os.path.join(d, "addons/m", rel)
        text = open(p).read()
        return [f for f in vr.check_secret(p, text.split("\n"), ALL, text, FakeIx(d, models, defs), os.path.join(d, "addons/m"))
                if f[2] == "secret-clear"]


SHOP = ("from odoo import fields, models\n\n\nclass Shop(models.Model):\n    _name = 'm.shop'\n\n"
        "    api_key = fields.Char()\n")
USER_ACL = "id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink\na,a,model_m_shop,base.group_user,1,1,1,0\n"
assert secret({"models/s.py": SHOP, "security/ir.model.access.csv": USER_ACL}, "models/s.py", ["m.shop"]), \
    "a key every user reads still warns"
# sale_shopee shopee.shop / certificate.certificate: only managers / admins have any row on the model
MGR_ACL = USER_ACL.replace("base.group_user", "sales_team.group_sale_manager")
assert secret({"models/s.py": SHOP, "security/ir.model.access.csv": MGR_ACL}, "models/s.py", ["m.shop"]) == []
# l10n_at_pos 19: groups='base.group_user' protects nothing; a real group does
assert secret({"models/s.py": SHOP.replace("Char()", "Char(groups='base.group_user')")}, "models/s.py"), "broad groups"
assert secret({"models/s.py": SHOP.replace("Char()", "Char(groups='base.group_system')")}, "models/s.py") == []
# a wizard keeps one user's dialog; a store=False input keeps nothing
assert secret({"models/s.py": SHOP.replace("models.Model", "models.TransientModel")}, "models/s.py") == []
assert secret({"models/s.py": SHOP.replace("Char()", "Char(store=False)")}, "models/s.py") == []
# the secret word must end the name: a payment token REQUEST payload, a statement token NUMBER
assert secret({"models/s.py": SHOP.replace("api_key", "payment_token_request")}, "models/s.py") == []
# a device push address (mail_mobile ocn_token) is no credential
assert secret({"models/s.py": SHOP.replace("api_key", "ocn_token")}, "models/s.py") == []
# pos_enterprise: the record mints its display key itself
assert secret({"models/s.py": SHOP.replace("Char()", "Char(default=lambda self: self._ensure_access_token())")},
              "models/s.py") == []
# whatsapp_oauth: an _inherit override (required=False) keeps the base definition's groups=
OVR = "from odoo import fields, models\n\n\nclass A(models.Model):\n    _inherit = 'm.acc'\n\n    token = fields.Char(required=False)\n"
base = (("m.acc", "token"), "token = fields.Char(groups='m.group_admin')", "/x.py", 3, "define")
assert secret({"models/a.py": OVR}, "models/a.py", ["m.acc"], [base]) == []
assert secret({"models/a.py": OVR}, "models/a.py", ["m.acc"], [(base[0], "token = fields.Char()", "/x.py", 3, "define")]), \
    "an override of a field nobody protects still warns"

# views: the field definition decides (groups= of the view's model, computed share key, settings, copy button)
VIEW = ('<odoo><record id="v" model="ir.ui.view"><field name="model">m.shop</field><field name="arch" type="xml">\n'
        '<form><field name="api_key"/></form>\n</field></record></odoo>\n')
assert secret({"models/s.py": SHOP, "views/v.xml": VIEW, "security/ir.model.access.csv": USER_ACL}, "views/v.xml",
              ["m.shop"], [(("m.shop", "api_key"), "api_key = fields.Char()", "/x.py", 3, "define")]), "view still warns"
assert secret({"views/v.xml": VIEW}, "views/v.xml", ["m.shop"],
              [(("m.shop", "api_key"), "api_key = fields.Char(compute='_c')", "/x.py", 3, "define")]) == [], "computed"
assert secret({"views/v.xml": VIEW.replace("m.shop", "res.config.settings")}, "views/v.xml") == [], "settings view"
assert secret({"views/v.xml": VIEW.replace('name="api_key"/', 'name="api_key" widget="CopyClipboardChar"/')},
              "views/v.xml") == [], "a value shown to be copied"
# l10n_be_codabox: a same-named group_system field of ANOTHER model does not protect this one
OTHER = ("from odoo import fields, models\n\n\nclass W(models.TransientModel):\n    _name = 'm.other'\n\n"
         "    api_key = fields.Char(groups='base.group_system')\n")
assert secret({"models/o.py": OTHER, "views/v.xml": VIEW, "security/ir.model.access.csv": USER_ACL}, "views/v.xml",
              ["m.shop"], [(("m.shop", "api_key"), "api_key = fields.Char()", "/x.py", 3, "define")]), "other model"
print("ok: secret-clear: ACL managers only, real groups, wizards, name tail, overrides, view uses the field definition")


# menu-root-groups: only a role that works in the module (create / write, or an own-records read row) needs a menu,
# and only when NO menu of the module opens for it
CORE_MENUS = ('<odoo><menuitem id="menu_root" name="App" groups="group_app_user"/>\n'
              '<menuitem id="menu_config" parent="menu_root" groups="group_app_manager"/></odoo>\n')
MGR_SEC = ('<odoo><record id="group_app_manager" model="res.groups"><field name="implied_ids" '
           'eval="[(4, ref(\'app.group_app_user\'))]"/></record></odoo>\n')


def menus(acl, views, py=""):
    with tempfile.TemporaryDirectory() as d:
        write(d, {"addons/app/__manifest__.py": MANIFEST, "addons/app/views/menus.xml": CORE_MENUS,
                  "addons/app/security/app_security.xml": MGR_SEC,
                  "addons/m/__manifest__.py": "{'name': 'M', 'depends': ['app']}\n",
                  "addons/m/security/ir.model.access.csv": "id,name,model_id:id,group_id:id,perm_read,perm_write,"
                  "perm_create,perm_unlink\n" + acl, "addons/m/models/w.py": py,
                  **{f"addons/m/views/{k}": v for k, v in views.items()}})
        p = os.path.join(d, "addons/m/views/a.xml")
        lines = open(p).read().split("\n")
        return vr.check_menu_root_groups(FakeIx(d), p, lines, ALL, os.path.join(d, "addons/m"))


UNDER_CONFIG = {"a.xml": '<odoo>\n<menuitem id="m_x" parent="app.menu_config" action="a"/>\n</odoo>\n'}
assert menus("a,a,model_m_x,other.group_clerk,1,1,1,0\n", UNDER_CONFIG), "another app's working role, no menu: warns"
# a read-only row is another app's reference data (l10n_be_hr_payroll: fleet managers read the Dimona records)
assert menus("a,a,model_m_x,other.group_clerk,1,0,0,0\n", UNDER_CONFIG) == []
# base's admin / technical groups are no business role
assert menus("a,a,model_m_x,base.group_system,1,1,1,1\n", UNDER_CONFIG) == []
# the same app's group written bare in the core menu (hr_recruitment groups="group_hr_recruitment_user")
assert menus("a,a,model_m_x,app.group_app_user,1,1,1,0\n", UNDER_CONFIG) == []
# a wizard row is for a button's dialog (sale_tiktok picking ship wizard for stock users)
WIZ = "from odoo import models\n\n\nclass X(models.TransientModel):\n    _name = 'm.x'\n"
assert menus("a,a,model_m_x,other.group_clerk,1,1,1,0\n", UNDER_CONFIG, WIZ) == []
# another menu of the module, under a root the role opens, reaches its records (hr_contract_salary)
OPEN = {**UNDER_CONFIG, "b.xml": '<odoo><menuitem id="m_y" parent="other_root.menu_open" action="b"/>'
        '<menuitem id="other_root.menu_open" name="Open"/></odoo>\n'}
assert menus("a,a,model_m_x,other.group_clerk,1,1,1,0\n", OPEN) == []
print("ok: menu-root-groups: working roles only, bare core groups, wizards, any module menu that opens")


# stored-today: today must move the value (a comparison, date arithmetic, a duration from now)
import ast  # noqa: E402


def st(body, field="x = fields.Date(compute='_c', store=True)", base="models.Model"):
    code = (f"class A({base}):\n    _name = 'm.a'\n    {field}\n\n    def _c(self):\n"
            + "".join(f"        {line}\n" for line in body))
    return [f[2] for f in vr.check_stored_today(ALL, ast.parse(code), code)]


LATE = ["for r in self:", "    r.x = r.due < fields.Date.today()"]
assert st(LATE) == ["stored-today"], "a comparison with today still warns"
# helpdesk sla_deadline_hours: a duration from now
assert st(["now = fields.Datetime.now()", "for r in self:", "    r.x = r.cal.get_work_duration_data(now, r.deadline)"])
assert st(["for r in self:", "    r.x = r.d > date_utils.end_of(fields.Date.today(), 'month')"]), "hr_payslip warning"
# a stamp: the date a file was generated (l10n_be_hr_payroll dmfa), or an empty value filled once
assert st(["now = fields.Date.today()", "for r in self:", "    r.x = 'DMFA.%s' % now.strftime('%Y%m%d')"]) == []
assert st(["for r in self:", "    r.x = r.start or fields.Date.today().replace(day=1)"]) == []
assert st(["for r in self:", "    if r.x:", "        continue", "    r.x = fields.Date.today() + r.delay"]) == []
# the as-of date of a lookup (l10n_ch_hr_payroll rule parameters)
assert st(["for r in self:", "    r.x = self.env['hr.rule.parameter']._get_parameter_from_code('z', fields.Date.today())"]) == []
# a wizard, or an editable default the user changes (hr_payslip_run date_start)
assert st(LATE, base="models.TransientModel") == []
assert st(LATE, field="x = fields.Date(compute='_c', store=True, readonly=False)") == []
print("ok: stored-today: comparisons / arithmetic / durations warn; stamps, fills, as-of lookups, wizards, editable defaults quiet")


# compute-creates: a row created on every read still warns; lines, wizards and search-or-create setups do not
def cc(body, base="models.Model"):
    code = f"class A({base}):\n    _name = 'm.a'\n\n    def _compute_x(self):\n" + "".join(f"        {b}\n" for b in body)
    return [f[2] for f in vr.check_constrains_compute(ALL, ast.parse(code)) if f[2] == "compute-creates"]


LOG = ["for r in self:", "    self.env['m.log'].sudo().create({'r': r.id})"]
assert cc(LOG) == ["compute-creates"], "pos_blackbox_be: a log row per compute still warns"
assert cc(LOG, base="models.TransientModel") == []
assert cc(["for r in self:", "    r.line_ids = [Command.create({'a': 1})]"]) == []
assert cc(["for r in self:", "    j = J.search([('code', '=', c)], limit=1) or J.create({'code': c})", "    r.j = j"]) == []
assert cc(["for r in self:", "    s = S.search([('code', '=', c)])", "    if not s:", "        s = S.create({'code': c})"]) == []
assert cc(["for r in self:", "    s = S.search([('code', '=', c)])", "    if s:", "        S.create({'code': c})"]), \
    "a create when the search DID find one is no lazy setup"
print("ok: compute-creates: Command.create lines, wizards, search-or-create quiet; a row per read warns")


# staff-delete: quiet when the delete is already narrowed (Python guard, own-records rule, settings admin)
DOC = ("from odoo import api, fields, models\n\n\nclass D(models.Model):\n    _name = 'm.doc'\n    _inherit = ['mail.thread']\n"
       "    state = fields.Selection([('draft', 'Draft'), ('done', 'Done')])\n")
SD_HEAD = "id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink\n"


def sd(model_py, rows, extra=None):
    with tempfile.TemporaryDirectory() as d:
        m = os.path.join(d, "m")
        csv = SD_HEAD + "".join(rows)
        write(d, {"m/__manifest__.py": MANIFEST, "m/models/d.py": model_py, "m/security/ir.model.access.csv": csv, **(extra or {})})
        lines = csv.split("\n")
        return [f[2] for f in vr.check_access_rows(os.path.join(m, "security/ir.model.access.csv"), lines, ALL, m)
                if f[2] == "staff-delete"]


ROWS = ["u,u,model_m_doc,m.group_doc_user,1,1,1,1\n", "g,g,model_m_doc,m.group_doc_manager,1,1,1,1\n"]
assert sd(DOC, ROWS) == ["staff-delete"], "the user group deleting the main document still warns"
GUARD = DOC + ("\n    @api.ondelete(at_uninstall=False)\n    def _unlink_if_draft(self):\n"
               "        if self.filtered(lambda d: d.state != 'draft'):\n            raise UserError('no')\n")
assert sd(GUARD, ROWS) == [], "hr_payroll: only draft payslips can go"
RULE = ('<odoo><record id="r" model="ir.rule"><field name="model_id" ref="model_m_doc"/>'
        '<field name="domain_force">[("create_uid", "=", user.id)]</field></record></odoo>\n')
assert sd(DOC, ROWS, {"m/security/rules.xml": RULE}) == [], "sign: own templates only"
assert sd(DOC, [ROWS[0].replace("m.group_doc_user", "base.group_system"), ROWS[1]]) == [], "the settings admin"
print("ok: staff-delete: Python unlink guards, own-records rules, the settings admin")


# child-no-rule: hr's employee multi-company rule names user.id only to WIDEN access; the payroll officer rule limits
from odoo_agent import verify_review  # noqa: E402
HR_COMP = "['|', '|', ('company_id', 'in', company_ids + [False]), ('parent_id.user_id', '=', user.id), ('user_id', '=', user.id)]"
OFFICER = "['|', ('employee_id.user_id', '=', user.id), ('employee_id.department_id.manager_id.user_id', '=', user.id)]"
assert not verify_review._own_records(HR_COMP) and verify_review._own_records(OFFICER)
print("ok: child-no-rule: a multi-company rule is no own-records rule")


# child-no-company: a company rule of the child's own (through its parent) keeps the lines apart
PARENT = ("from odoo import fields, models\n\n\nclass P(models.Model):\n    _name = 'm.slip'\n    company_id = fields.Many2one('res.company')\n"
          "\n\nclass L(models.Model):\n    _name = 'm.slip_line'\n    slip_id = fields.Many2one('m.slip', required=True)\n"
          "    amount = fields.Monetary()\n")
CRULE = ('<odoo><record id="r" model="ir.rule"><field name="model_id" ref="model_m_slip_line"/>'
         '<field name="domain_force">[("slip_id.company_id", "in", company_ids)]</field></record></odoo>\n')


def cnc(extra):
    with tempfile.TemporaryDirectory() as d:
        write(d, {"m/__manifest__.py": MANIFEST, "m/models/p.py": PARENT, **extra})
        p = os.path.join(d, "m/models/p.py")
        return [f[2] for f in vr.check_child_company(p, PARENT.split("\n"), ALL, os.path.join(d, "m"), PARENT)]


assert cnc({}) == ["child-no-company"], "money lines of a company document, no company rule: still warns"
assert cnc({"m/security/rules.xml": CRULE}) == [], "hr_payroll 19 payslip inputs"
print("ok: child-no-company: a company rule through the parent")


# job-raise: a flag the job hands the callee, which the callee reads, turns the raise into a log
def jr(loop_call, callee_body):
    with tempfile.TemporaryDirectory() as d:
        code = ("from odoo import models\n\n\nclass C(models.Model):\n    _name = 'm.c'\n\n    def _cron_sync(self):\n"
                f"        for rec in self.search([]):\n            {loop_call}\n\n    def _send(self, catch_errors=False):\n"
                + "".join(f"        {b}\n" for b in callee_body))
        write(d, {"m/__manifest__.py": MANIFEST, "m/models/c.py": code})
        return [f[2] for f in vr.check_job_raise(os.path.join(d, "m/models/c.py"), ALL, os.path.join(d, "m"), ast.parse(code), code)]


RAISING = ["if not self.token:", "    raise UserError('no token')"]
assert jr("rec._send()", RAISING) == ["job-raise"], "sale_amazon: a raising callee still warns"
CTX = ["if not self.token:", "    if self.env.context.get('cron_skip_errs'):", "        return", "    raise UserError('no')"]
assert jr("rec.with_context(cron_skip_errs=True)._send()", CTX) == [], "l10n_ec_edi_stock"
assert jr("rec._send()", CTX), "the flag not passed: still warns"
CATCH = ["if not self.token:", "    if catch_errors:", "        return", "    raise UserError('no')"]
assert jr("rec._send(catch_errors=True)", CATCH) == [], "l10n_au_hr_payroll_api update_status"
assert jr("rec._send()", CATCH), "l10n_au_hr_payroll_api audit log: no catch_errors, still warns"
print("ok: job-raise: a context flag / catch_errors the callee reads")
# helpdesk auto-close: the module's raising write() is another model's, guarded on a key the job does not write
WRITES = ("from odoo import models\n\n\nclass P(models.Model):\n    _inherit = 'res.partner'\n\n    def write(self, vals):\n"
          "        if vals.get('company_id'):\n            raise UserError('no')\n        return super().write(vals)\n\n\n"
          "class T(models.Model):\n    _name = 'm.t'\n\n    def write(self, vals):\n        if 'stage_id' in vals:\n"
          "            self.x = 1\n        return super().write(vals)\n\n    def _cron_close(self):\n"
          "        for t in self.search([]):\n            t.write({K: 1})\n")


def jw(key):
    with tempfile.TemporaryDirectory() as d:
        code = WRITES.replace("K", repr(key))
        write(d, {"m/__manifest__.py": MANIFEST, "m/models/c.py": code})
        return [f[2] for f in vr.check_job_raise(os.path.join(d, "m/models/c.py"), ALL, os.path.join(d, "m"), ast.parse(code), code)]


assert jw("stage_id") == [] and jw("company_id") == ["job-raise"]
print("ok: job-raise: write() raises judged per override")
