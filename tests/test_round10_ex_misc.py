"""Run: python3 tests/test_round10_ex_misc.py  (round 10: shapes Odoo's own code uses on purpose stay quiet, the real
mistake keeps firing: child-no-company, secret-clear, group-direct, menu-root-groups, compute-creates, stored-today,
child-no-rule, access-portal, access-or, route-missing, qweb-call, js-state-write, portal-write)."""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_robustness as vr  # noqa: E402

ALL = set(range(1, 80))
MANIFEST = "{'name': 'M', 'depends': ['base']}\n"


def write(root, files):
    for rel, text in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(text)


class FakeIx:
    def __init__(self, src, paths=(), rows=None):
        self.src, self.paths, self.rows = src, list(paths), rows or {}

    def q(self, sql, args=()):
        for key, val in self.rows.items():
            if key in sql:
                return val(args) if callable(val) else val
        return []


# child-no-company: lines only seen inside their parent's form (hr_payroll headcount lines, sale_commission targets)
PARENT = ("from odoo import fields, models\n\n\nclass P(models.Model):\n    _name = 'm.slip'\n"
          "    company_id = fields.Many2one('res.company')\n    line_ids = fields.One2many('m.slip_line', 'slip_id')\n"
          "\n    def action_open_lines(self):\n        return {'type': 'ir.actions.act_window', 'res_model': 'm.slip_line',\n"
          "                'domain': [('slip_id', '=', self.id)]}\n"
          "\n\nclass L(models.Model):\n    _name = 'm.slip_line'\n    slip_id = fields.Many2one('m.slip', required=True)\n"
          "    amount = fields.Monetary()\n")
ACT = ('<odoo><record id="a" model="ir.actions.act_window"><field name="res_model">m.slip_line</field></record></odoo>\n')


def cnc(text, extra=None):
    with tempfile.TemporaryDirectory() as d:
        write(d, {"m/__manifest__.py": MANIFEST, "m/models/p.py": text, **(extra or {})})
        p = os.path.join(d, "m/models/p.py")
        return [f[2] for f in vr.check_child_company(p, text.split("\n"), ALL, os.path.join(d, "m"), text)]


assert cnc(PARENT) == [], "shown in the parent's form, opened only filtered on the parent"
assert cnc(PARENT, {"m/views/a.xml": ACT}) == ["child-no-company"], "a list action of its own still warns"
assert cnc(PARENT.replace("'domain': [('slip_id', '=', self.id)]", "'domain': []")) == ["child-no-company"]
assert cnc(PARENT.replace("    line_ids = fields.One2many('m.slip_line', 'slip_id')\n", "")) == ["child-no-company"], \
    "no One2many shows them in the parent: still warns"
print("ok: child-no-company: lines only inside their parent")


# secret-clear: groups='base.group_user' written on purpose AND a normal user's step reads it (l10n_at_pos)
SHOP = ("from odoo import fields, models\n\n\nclass Shop(models.Model):\n    _name = 'm.shop'\n\n"
        "    api_key = fields.Char(groups='base.group_user')\n")
SIGN = ("from odoo import models\n\n\nclass O(models.Model):\n    _name = 'm.order'\n\n"
        "    def _sign(self):\n        return Client(self.shop_id.api_key).sign(self)\n")


def secret(files):
    with tempfile.TemporaryDirectory() as d:
        write(d, {"m/__manifest__.py": MANIFEST, **{f"m/{k}": v for k, v in files.items()}})
        p = os.path.join(d, "m/models/s.py")
        text = open(p).read()
        return [f[2] for f in vr.check_secret(p, text.split("\n"), ALL, text, None, os.path.join(d, "m"))]


assert secret({"models/s.py": SHOP, "models/o.py": SIGN}) == [], "every cashier's order signs with it"
assert secret({"models/s.py": SHOP, "models/o.py": SIGN.replace("self.shop_id.api_key", "self.shop_id.sudo().api_key")}) \
    == ["secret-clear"], "read with sudo only: the broad group protects nothing, still warns"
assert secret({"models/s.py": SHOP.replace("groups='base.group_user'", ""), "models/o.py": SIGN}) == ["secret-clear"], \
    "no groups= at all: still warns"
print("ok: secret-clear: an internal audience chosen on purpose")


# group-direct: a group nobody implies is held directly (base.group_system, account.group_account_manager)
GD = ("def f(self):\n    return self.env['res.users'].search([('group_ids', 'in', self.env.ref('base.group_system').ids)])\n")
with tempfile.TemporaryDirectory() as d:
    write(d, {"base/__manifest__.py": MANIFEST,
              "base/security/base_groups.xml": '<odoo><record id="group_erp_manager" model="res.groups"/>'
              '<record id="group_system" model="res.groups"><field name="implied_ids" eval="[(4, ref(\'group_erp_manager\'))]"/>'
              '</record></odoo>\n'})
    ix = FakeIx(d, [(os.path.join(d, "base"), d, "base", 0)])
    lines = GD.split("\n")
    assert vr.check_group_direct("x.py", lines, ALL, None, ix) == [], "nobody implies group_system"
    assert [f[2] for f in vr.check_group_direct("x.py", [l.replace("group_system", "group_erp_manager") for l in lines],
                                                ALL, None, ix)] == ["group-direct"], "an implied group still warns"
    assert [f[2] for f in vr.check_group_direct("x.py", lines, ALL)] == ["group-direct"], "no index: still warns"
print("ok: group-direct: a group no other group implies")


# menu-root-groups: the module itself opens the parent menu to its readers (sale_timesheet_enterprise)
with tempfile.TemporaryDirectory() as d:
    write(d, {"addons/app/__manifest__.py": MANIFEST,
              "addons/app/views/menus.xml": '<odoo><menuitem id="menu_root"/><menuitem id="menu_config" parent="menu_root" '
              'groups="group_app_manager"/></odoo>\n',
              "addons/m/__manifest__.py": "{'name': 'M', 'depends': ['app']}\n",
              "addons/m/security/ir.model.access.csv": "id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,"
              "perm_unlink\na,a,model_m_x,other.group_clerk,1,1,1,0\n",
              "addons/m/views/a.xml": '<odoo>\n<menuitem id="m_x" parent="app.menu_config" action="a"/>\n</odoo>\n'})
    p = os.path.join(d, "addons/m/views/a.xml")
    lines = open(p).read().split("\n")
    run = lambda: vr.check_menu_root_groups(FakeIx(d), p, lines, ALL, os.path.join(d, "addons/m"))  # noqa: E731
    assert run(), "the clerk opens no menu: still warns"
    write(d, {"addons/m/views/z.xml": '<odoo><record id="app.menu_config" model="ir.ui.menu"><field name="group_ids" '
              'eval="[Command.set([ref(\'app.group_app_manager\'), ref(\'other.group_clerk\')])]"/></record></odoo>\n'})
    assert run() == [], "the module gives the clerk the parent menu"
print("ok: menu-root-groups: a parent menu the module opens itself")


# compute-creates: a compute that only runs on an explicit context key, or creates only the missing rows
def cc(body):
    code = "class A(models.Model):\n    _name = 'm.a'\n\n    def _compute_x(self):\n" + "".join(f"        {b}\n" for b in body)
    return [f[2] for f in vr.check_constrains_compute(ALL, ast.parse(code))]


GATED = ["if not self.env.context.get('slip_recompute'):", "    return", "self.env['m.line'].create(self._lines())"]
assert cc(GATED) == [], "hr_payroll 18 _compute_line_ids"
assert cc(GATED[2:]) == ["compute-creates"], "created on every read: still warns"
MISSING = ["vals = []", "have = {s.account_id: s for s in self.status_ids}", "for acc in self:",
           "    if acc in have:", "        acc.x = have[acc].status", "    else:", "        vals.append({'account_id': acc.id})",
           "self.env['m.status'].create(vals)"]
assert cc(MISSING) == [], "account_reports _compute_audit_status"
assert cc([b.replace("if acc in have", "if acc.active") for b in MISSING]) == ["compute-creates"], "not a lookup: warns"
print("ok: compute-creates: context-gated compute, missing rows only")


# stored-today: today.replace(day=, month=, year=) keeps nothing of today (l10n_in_reports_gstr)
def st(body):
    code = ("class A(models.Model):\n    _name = 'm.a'\n    x = fields.Date(compute='_c', store=True)\n\n    def _c(self):\n"
            + "".join(f"        {b}\n" for b in body))
    return [f[2] for f in vr.check_stored_today(ALL, ast.parse(code), code)]


REPL = ["for r in self:", "    s = fields.Date.context_today(self).replace(day=1, month=int(r.m), year=int(r.y))",
        "    r.x = date_utils.get_month(s)[0]"]
assert st(REPL) == [], "every date part replaced"
assert st([b.replace(", year=int(r.y)", "") for b in REPL]) == ["stored-today"], "the year still comes from today"
print("ok: stored-today: a date rebuilt from its parts")


# child-no-rule: a second rule of the same group without the user widens the own-records one (appointment)
from odoo_agent import verify_review  # noqa: E402
SRC19 = os.environ.get("ODOO19_SRC", os.path.expanduser("~/workspace/odoo19"))
APP = os.path.join(SRC19, "enterprise_19/appointment_account_payment/security/ir.model.access.csv")
if os.path.isfile(APP):
    from odoo_agent.verify import index_for, module_of
    ix19 = index_for(APP)
    t = open(APP).read()
    assert not verify_review._child_no_rule(ix19, APP, t, set(range(1, 40)), module_of(APP), {}), "OR'ed published rule"
    from odoo_agent import verify_rights
    keep = verify_rights.security

    def no_wide(ix, moddir):
        imp, rs = keep(ix, moddir)
        return imp, {m: [(g, d) for g, d in v if "is_published" not in d] for m, v in rs.items()}
    verify_rights.security = no_wide
    try:
        assert verify_review._child_no_rule(ix19, APP, t, set(range(1, 40)), module_of(APP), {}), \
            "without the widening rule the own-records limit stands: still warns"
    finally:
        verify_rights.security = keep
    print("ok: child-no-rule: rules of one group are OR'ed")
else:
    print("skipped: child-no-rule (no Odoo 19 checkout)")


# access-portal: a wizard, or reference data with no stored partner link; access-or: one group's rows split by operation
from odoo_agent import verify_grants  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    write(d, {"c/models/w.py": "class W(models.TransientModel):\n    _name = 'c.wiz'\n"})
    fields_of = {"c.term": [("name = fields.Char()",), ("company_id = fields.Many2one('res.company')",)],
                 "c.order": [("partner_id = fields.Many2one('res.partner')",)],
                 "c.line": [("order_id = fields.Many2one('c.order')",)],
                 "c.vendor": [("vendor_id = fields.Many2one('res.partner', store=False, search='_s')",)]}
    ix = FakeIx(d, rows={
        "from classes c where c.model": lambda a: [(1, os.path.join(d, "c/models/w.py"), 1)] if a[0] == "c.wiz"
        else [(2, os.path.join(d, "c/models/w.py"), 99)] if a[0] in fields_of else [],
        "from members m": lambda a: fields_of.get(a[0], [])})
    for model, quiet in (("c.wiz", True), ("c.term", True), ("c.vendor", True), ("c.order", False), ("c.line", False),
                         ("res.partner", False), ("c.unknown", False)):
        assert verify_grants._nobodys_records(ix, model) is quiet, model
print("ok: access-portal: wizards and reference data")

with tempfile.TemporaryDirectory() as d:
    write(d, {"m/__manifest__.py": MANIFEST})
    from odoo_agent import verify_grants as vg
    keep_sec = vg.security
    vg.security = lambda ix, moddir: ({"m.group_own": {"m.group_lead"}}, {})
    try:
        def ao(rows):
            csv_ = "id,name,model_id,group_id/id,operation,domain\n" + rows
            return [(f[0], f[1]) for f in vg.check_access_rows(None, os.path.join(d, "m/security/ir.access.csv"),
                                                                csv_.split("\n"), ALL, os.path.join(d, "m")) if f[2] == "access-or"]
        SPLIT = "a,a,m.x,m.group_own,r,\nb,b,m.x,m.group_own,cud,\"[('user_id', '=', user.id)]\"\n"
        assert ao(SPLIT.replace(",cud,", ",rcud,")) == [], "read all, write own: one group's rows split on purpose"
        assert ao("a,a,m.x,m.group_lead,r,\nb,b,m.x,m.group_own,rcud,\"[('user_id', '=', user.id)]\"\n") == [(3, "WARN")], \
            "another group's open read row: still warns"
        # a domain over two lines: the finding sits on the row's own first line
        assert ao("a,a,m.x,m.group_own,crud,\nb,b,m.x,m.group_own,crud,\"[\n  ('company_id', 'in', company_ids)\n]\"\n"
                  "c,c,m.x,m.group_own,r,\"[('id', '=', 1)]\"\n") == [(3, "ERROR"), (6, "ERROR")]
    finally:
        vg.security = keep_sec
print("ok: access-or: same-group split rows, file lines")


# route-missing: a pseudo URL the native mobile app answers (web_mobile share target)
from odoo_agent import verify_contract  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    write(d, {"m/__manifest__.py": MANIFEST})
    js = ["const r = await fetch(`/share_target.localhost/?uri=${u}`);", "const s = await fetch('/m/nothere');"]
    p = os.path.join(d, "m/static/src/a.js")
    got = [f[0] for f in verify_contract.check_contract(p, js, {1, 2}, os.path.join(d, "m"), {})]
    assert got == [2], got
print("ok: route-missing: *.localhost pseudo URLs")


# qweb-call: the callee falls back to a default holding the very text the caller gives (website dynamic snippets)
from odoo_agent import verify_ui  # noqa: E402
CALLEE = ('<t t-set="title_default">Our latest content</t>\n<h2 t-out="title or title_default"/>')
assert verify_ui._callee_sets(CALLEE, "title", "", {}, "Our latest content")
assert not verify_ui._callee_sets(CALLEE, "title", "", {}, "Something else"), "another text is lost: still fires"
assert not verify_ui._callee_sets(CALLEE + '<p t-out="title"/>', "title", "", {}, "Our latest content"), \
    "a bare read of the value: still fires"
print("ok: qweb-call: a default with the same text")


# js-state-write: the model's write() reacts to the key itself (event.registration state 'done')
from odoo_agent import verify_orm_ui  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    write(d, {"e/models/r.py": "class R(models.Model):\n    _name = 'e.reg'\n\n    def write(self, vals):\n"
              "        if vals.get('state') == 'done':\n            self._log()\n        return super().write(vals)\n"})
    ix = FakeIx(d, rows={"from members m": lambda a: [(os.path.join(d, "e/models/r.py"), 4, 7)] if a[0] == "e.reg" else []})
    js = ['await this.orm.write("e.reg", ids, { state: "done" });', 'await this.orm.write("e.other", ids, { state: "x" });']
    assert [f[0] for f in verify_orm_ui.check_js_state_write(js, {1, 2}, ix)] == [2]
    assert [f[0] for f in verify_orm_ui.check_js_state_write(js, {1, 2})] == [1, 2], "no index: both still fire"
print("ok: js-state-write: write() handles the key")


# portal-write: every link the portal could point elsewhere is checked (sdd.mandate IBAN constraint, favorites domain)
from odoo_agent import verify_odoo_facts as vf  # noqa: E402
MANDATE = ("from odoo import api, fields, models\n\n\nclass M(models.Model):\n    _name = 'm.mandate'\n\n"
           "    partner_id = fields.Many2one('res.partner')\n    bank_id = fields.Many2one('res.partner.bank')\n\n"
           "    @api.constrains('partner_id', 'bank_id')\n    def _check_bank(self):\n        pass\n")
with tempfile.TemporaryDirectory() as d:
    write(d, {"m/__manifest__.py": MANIFEST, "m/models/m.py": MANDATE})
    md = os.path.join(d, "m")
    assert vf._links_checked(md, "m.mandate", "")
    write(d, {"m/models/m.py": MANDATE.replace("'partner_id', 'bank_id'", "'partner_id'")})
    assert not vf._links_checked(md, "m.mandate", ""), "the IBAN is not checked: still warns"
    assert vf._links_checked(md, "m.mandate", "[('bank_id.partner_id', '=', user.partner_id.id)]"), "the domain covers it"
print("ok: portal-write: links checked by a constraint or the domain")


# core-flow-access (verify_traps2): a helper that reads its own model only with sudo(), autovacuum-only callers, a
# browse() kept in a name and never read, a read behind has_access('read'), a step the core refuses to other groups
from odoo_agent import verify_traps2 as vt  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    write(d, {"m/models/s.py": "class S(models.Model):\n    _inherit = 'pos.session'\n\n"
              "    def _alert_old(self):\n        for s in self.sudo().search([]):\n            s.activity_schedule()\n\n"
              "    def _alert_plain(self):\n        for s in self.search([]):\n            s.activity_schedule()\n"})
    pr = vt._private_reads(os.path.join(d, "m"))
    assert pr["_alert_old"] is False and pr["_alert_plain"] is True, pr
BODY = "def f(self, pid):\n    plan = self.env['m.plan'].browse(pid)\n    return self.env['m.p'].sudo()._get(plan=plan)\n"
import re as _re  # noqa: E402
m_ = _re.search(r"env\['m\.plan'\]", BODY)
assert not vt._reads_at(BODY, m_), "browse() handed on: no read"
assert vt._reads_at(BODY.replace("plan=plan", "plan=plan.name"), m_), "a field of it is read: still a read"
GATE = ("def f(self):\n    if self.ids and self.env['m.note'].has_access('read'):\n        x = self.env['m.note'].search([])\n"
        "    y = self.env['m.note'].search([])\n")
fn_ = ast.parse(GATE).body[0]
gl = vt._gated_lines(fn_, "m.note", {"m.group_x"})
assert 3 in gl and 4 not in gl, gl
with tempfile.TemporaryDirectory() as d:
    write(d, {"a/models/doc.py": "class D(models.Model):\n    _name = 'm.doc'\n\n    @api.autovacuum\n    def _gc_bin(self):\n"
              "        self.search(self._bin_domain()).unlink()\n",
              "b/models/doc.py": "class D(models.Model):\n    _inherit = 'm.doc'\n\n    def _bin_domain(self):\n"
              "        return super()._bin_domain()\n"})
    assert vt._callers_all_autovacuum(FakeIx(d), "_bin_domain"), "only an autovacuum calls it"
with tempfile.TemporaryDirectory() as d:                 # a new folder: caller_sources is cached per checkout
    write(d, {"a/models/doc.py": "class D(models.Model):\n    _name = 'm.doc'\n\n    @api.autovacuum\n    def _gc_bin(self):\n"
              "        self.search(self._bin_domain()).unlink()\n",
              "c/models/x.py": "class X(models.Model):\n    _inherit = 'm.doc'\n\n    def action_clean(self):\n"
              "        return self._bin_domain()\n"})
    assert not vt._callers_all_autovacuum(FakeIx(d), "_bin_domain"), "a button calls it too: still fires"
EFAK = os.path.join(os.environ.get("ODOO18_SRC", os.path.expanduser("~/workspace/odoo18")),
                    "addons/l10n_id_efaktur/models/account_move.py")
if os.path.isfile(EFAK):
    from odoo_agent.verify import index_for, module_of
    t = open(EFAK).read()
    cfa = lambda: [f for f in vt._compute_access(t, t.split("\n"), set(range(1, 400)), module_of(EFAK), {}, index_for(EFAK))  # noqa: E731
                   if f[2] == "core-flow-access" and "_post" in f[3]]
    assert not cfa(), "account _post refuses non-invoicing users, who read the ranges"
    keep_guard = vt._step_guard
    vt._step_guard = lambda ix, model, name: ("purchase.group_purchase_user", "")
    try:
        assert cfa(), "a guard group that may not read the ranges: still fires"
    finally:
        vt._step_guard = keep_guard
print("ok: core-flow-access: sudo-only helpers, autovacuum callers, unread browse, has_access, core step guard")


# view-heir-model: a mode=primary child reaches no other heir of its parent; an xpath into a field's subview adds to
# the line model (sale_subscription plan_id in fixed_pricelist_rule_ids' list)
from odoo_agent import verify_view_heirs as vvh  # noqa: E402
REC = ('<odoo><record id="v" model="ir.ui.view"><field name="model">m.t</field><field name="inherit_id" ref="m.base"/>'
       '{mode}<field name="arch" type="xml"><data>\n<xpath expr="{expr}" position="after">\n<field name="plan_id"/>\n'
       '</xpath>\n<field name="x" position="after"><field name="y"/></field>\n<field name="z"/>\n</data></field></record></odoo>')
r_ = vvh._records(REC.format(mode="", expr="//field[@name='a']").split("\n"))
assert r_[0][2] == "m.base" and [e[4] for e in r_[0][3]] == [False, False, True, False], r_
r_ = vvh._records(REC.format(mode="", expr="//field[@name='rule_ids']/list/field[@name='p']").split("\n"))
assert [e[4] for e in r_[0][3]][0] is True, "inside the line list: nested"
r_ = vvh._records(REC.format(mode='<field name="mode">primary</field>', expr="//field[@name='a']").split("\n"))
assert r_[0][2] is None, "a primary view is a view of its own"
print("ok: view-heir-model: primary children and subview xpaths")


# portal-card: a dependency's CustomerPortal computes the counter (account_payment card, account's overdue_invoice_count)
from odoo_agent import verify_portal as vpo  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    write(d, {"acc/controllers/portal.py": "values['overdue_invoice_count'] = 3\n", "pay/__manifest__.py": MANIFEST})
    ix = FakeIx(d, rows={"from modules": [("acc", os.path.join(d, "acc"), "[]"),
                                          ("pay", os.path.join(d, "pay"), '["acc"]')]})
    assert vpo._dep_counts(ix, os.path.join(d, "pay"), "overdue_invoice_count")
    assert not vpo._dep_counts(ix, os.path.join(d, "pay"), "unpaid_count"), "nobody computes it: still fires"
print("ok: portal-card: a counter of a dependency")


# readonly-unsaved: a display-only line value no action reads back (mail.resend.message lines' message)
from odoo_agent import verify_force_save as vfs  # noqa: E402
RS = ("from odoo import api, fields, models\n\nclass R(models.TransientModel):\n    _name = 'x.resend'\n"
      "    line_ids = fields.One2many('x.resend.line', 'wizard_id')\n"
      "    @api.model\n    def default_get(self, fields_list):\n        res = super().default_get(fields_list)\n"
      "        res['line_ids'] = [(0, 0, {'note': 'x'}) for a in self.env.context['active_ids']]\n        return res\n\n"
      "    def action_resend(self):\n        return self.line_ids.mapped('partner_id')\n\n"
      "class L(models.TransientModel):\n    _name = 'x.resend.line'\n    wizard_id = fields.Many2one('x.resend')\n"
      "    partner_id = fields.Many2one('res.partner')\n    note = fields.Char(readonly=True)\n")
RV = ('<odoo>\n<record id="v" model="ir.ui.view">\n<field name="model">x.resend</field>\n<field name="arch" type="xml">\n'
      '<form>\n<field name="line_ids">\n<list>\n<field name="note"/>\n</list>\n</field>\n</form>\n</field>\n</record>\n</odoo>\n')
with tempfile.TemporaryDirectory() as d:
    write(d, {"x/wizard/w.py": RS})
    x_ = os.path.join(d, "x/wizard/v.xml")
    ru = lambda: [f[2] for f in vfs.check_force_save(x_, RV.split("\n"), ALL, os.path.join(d, "x"), {})]  # noqa: E731
    assert ru() == [], "only shown"
    write(d, {"x/wizard/w.py": RS.replace("mapped('partner_id')", "mapped('note')")})
    assert ru() == ["readonly-unsaved"], "the action reads it back: still warns"
print("ok: readonly-unsaved: display-only line values")

# ... unless a sibling line model of the same parent has a company rule (hr_payroll 18: hr.payslip.line ruled,
# hr.payslip.input / worked_days not; enterprise b9b588dda ruled them in 19)
SIB = PARENT + ("\n\nclass S(models.Model):\n    _name = 'm.slip_other'\n    slip_id = fields.Many2one('m.slip', required=True)\n"
                "    total = fields.Float()\n")
RULE = ('<odoo><record id="r" model="ir.rule"><field name="model_id" ref="model_m_slip_other"/>'
        "<field name=\"domain_force\">[('slip_id.company_id', 'in', company_ids)]</field></record></odoo>\n")
assert cnc(SIB) == ["child-no-company"], "the second line model is not form-only: it warns, the first stays quiet"
assert cnc(SIB, {"m/security/r.xml": RULE}) == ["child-no-company"], "a ruled sibling: the form-only line warns again"
assert cnc(PARENT, {"m/security/r.xml": RULE.replace("m_slip_other", "m_other")}) == [], "a rule on an unrelated model"
assert cnc(PARENT.replace("    company_id = fields.Many2one('res.company')\n", "    company_id = fields.Many2one('res.company')\n    parent_id = fields.Many2one('m.slip')\n"),
           {"m/security/r.xml": RULE.replace("m_slip_other", "m_slip")}) == [], "the parent's own rule (and self link) is no sibling"
print("ok: child-no-company: a company-ruled sibling reopens form-only lines")
