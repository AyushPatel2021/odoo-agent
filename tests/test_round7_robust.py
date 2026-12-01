"""Run: python3 tests/test_round7_robust.py  (round 7, robustness / review rules: shapes Odoo's own code uses on
purpose stay quiet, the real mistake still fires)."""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_access, verify_review as rv, verify_robustness as vr  # noqa: E402


def write(root, files):
    for rel, text in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(text)


def module(files):
    d = tempfile.mkdtemp()
    m = os.path.join(d, "m")
    write(m, {"__manifest__.py": "{'name': 'M', 'depends': ['base']}\n", **files})
    return m


class Ix:
    src, depends = "/nonexistent", {}

    def q(self, *_a):
        return []


def lines_of(m, rel):
    p = os.path.join(m, rel)
    text = open(p).read()
    return p, text, text.split("\n"), set(range(1, text.count("\n") + 2))


# ── secret-clear ──
KEY = "class P(models.Model):\n    _name = 'x.p'\n    api_secret = fields.Char()\n"
# a key the module's controller hands every visitor (social_push_notifications firebase_web_api_key) is public
m = module({"models/p.py": KEY, "controllers/main.py":
            "class C(http.Controller):\n    def cfg(self):\n        return {'api_secret': website.api_secret}\n"})
p, t, L, A = lines_of(m, "models/p.py")
assert vr.check_secret(p, L, A, t, None, m) == []
m = module({"models/p.py": KEY, "controllers/main.py": "class C(http.Controller):\n    def ok(self, k):\n"
            "        return consteq(provider.api_secret, k)\n"})
p, t, L, A = lines_of(m, "models/p.py")
assert [f[2] for f in vr.check_secret(p, L, A, t, None, m)] == ["secret-clear"]
print("ok: secret-clear: a key the controller sends to the browser")

# shown read-only with a copy button to a module role only (l10n_ch swissdec credential_password): quiet; the same
# masked (grabfood partner client secret) or read by every internal user (l10n_eg_iot proxy token): fires
VIEW = '<odoo><field name="api_secret" widget="CopyClipboardChar" readonly="1"/></odoo>\n'
for view, readers, fires in ((VIEW, [("m.group_payroll_user", "r")], False),
                             (VIEW.replace('readonly="1"', 'password="True"'), [("m.group_payroll_user", "r")], True),
                             (VIEW, [("base.group_user", "r")], True)):
    m = module({"models/p.py": KEY, "views/v.xml": view})
    p, t, L, A = lines_of(m, "models/p.py")
    with mock.patch.object(verify_access, "_access", lambda ix, mod, r=readers: {"x.p": r}):
        got = [f[2] for f in vr.check_secret(p, L, A, t, Ix(), m)]
    assert got == (["secret-clear"] if fires else []), (view, readers, got)
print("ok: secret-clear: copy button for a module role")

# a share link reads the FIELD (offer.access_token): quiet; a local variable named token in the URL: fires
TOK = "class O(models.Model):\n    _name = 'x.o'\n    access_token = fields.Char()\n\n    def url(self):\n"
for body, fires in (("        return '/offer?token=%s' % self.access_token\n", False),
                    ("        token = self._mint()\n        return '/offer?token=' + token\n", True)):
    m = module({"models/o.py": TOK + body})
    p, t, L, A = lines_of(m, "models/o.py")
    assert [f[2] for f in vr.check_secret(p, L, A, t, None, m)] == (["secret-clear"] if fires else []), body
print("ok: secret-clear: the share URL must read the field")

# a hidden column (column_invisible) shows nothing on screen
XV = ('<odoo><record id="v" model="ir.ui.view"><field name="model">x.p</field><field name="arch" type="xml"><list>\n'
      '<field name="api_secret" column_invisible="1"/>\n<field name="api_secret"/>\n</list></field></record></odoo>\n')
m = module({"models/p.py": KEY, "views/v.xml": XV})
p, t, L, A = lines_of(m, "views/v.xml")
assert [f[0] for f in vr.check_secret(p, L, A, t, None, m)] == [3]
print("ok: secret-clear: column_invisible")

# ── group-direct ──
G = ["class X(models.Model):", "    _name = 'x.g'", "    def a(self):",
     "        return self.env['ir.actions.server'].search([", "            ('group_ids', 'in', groups.ids)])",  # 5 quiet
     "    def b(self):", "        return [('group_ids', '=', False)]",                                       # 7 quiet
     "    def c(self):", "        return self.env['res.users'].search([('group_ids', 'in', g.ids)])",       # 9 fires
     "    def d(self, team_group):", "        if team_group.user_ids:",                                    # 11 quiet
     "            team_group.write({'user_ids': [Command.clear()]})",
     "    def e(self, rec):", "        return rec.group_id.user_ids",                                        # 14 fires
     "    def f(self, call_group):", "        return call_group.user_ids"]                                  # 16 quiet
m = module({"models/g.py": "\n".join(G), "models/cg.py": "class CG(models.Model):\n    _name = 'x.call.group'\n"})
got = [g[0] for g in vr.check_group_direct(os.path.join(m, "models/g.py"), G, set(range(1, len(G) + 1)), m)]
assert got == [9, 14], got
print("ok: group-direct: other models' group_ids / user_ids, direct membership managed")

# ── markup-translated ──
MT = '''class W(models.TransientModel):
    _name = 'x.w'
    info = fields.Html(compute='_c')
    body = fields.Html(default=lambda self: self._default_body())

    def _c(self):
        extra = _("More <br/>")
        self.info = _("Done.<br/> %s", extra) + "<br/>".join(["a"])

    def _default_body(self):
        return _('See your <a href="/x">dashboard</a>')

    def go(self):
        self.activity_schedule('mail.todo', note=_('<p>Fill it</p>'))
        msg = _('Sent <b>ok</b>')
        self.message_post(body=msg)
        self.message_post(body=_('<b>Status</b> %s', 1))
        return {'message': _('Signed <br/> by %s', 1)}

    def act(self, action):
        action['help'] += _('<p>None yet</p>')
'''
tree = ast.parse(MT)
m = module({"wizard/w.py": MT})
got = sorted(g[0] for g in vr.check_markup_translated(set(range(1, 40)), tree, m, None))
assert got == [15, 17, 18], got
print("ok: markup-translated: Html field / note= / default / help quiet, posted bodies fire")

# ── line-search ──
LS = '''class S(models.Model):
    _name = 'x.s'

    def action_apply(self):
        for line in self.line_ids:
            line._rule()

    def _cron_close(self):
        for line in self.env['x.line'].search([]):
            line._rule()

    def action_fix(self):
        lines = self.env['x.line'].search([])
        for line in lines:
            line._rule()

    def action_write(self):
        for line in self.line_ids:
            line.write({'a': line.b})

    def _rule(self):
        return self.env['x.r'].search([('k', '=', self.k)])

    def write(self, vals):
        self.env['x.r'].search([])
        return super().write(vals)
'''
m = module({"models/s.py": LS})
p, t, L, A = lines_of(m, "models/s.py")
got = [g[0] for g in vr.check_line_search(p, L, A, m, ast.parse(t), t)]
assert got == [10, 15], got
print("ok: line-search: one document's lines in an action quiet; jobs and search() loops fire")

# ── job-calls-uncommitted ──
JC = '''class J(models.Model):
    _name = 'x.j'

    def _cron_send(self):
        for rec in self.search([]):
            rec._push()

    def _cron_read(self):
        for rec in self.search([]):
            rec._pull()

    def _cron_caught(self):
        for rec in self.search([]):
            try:
                rec._push()
            except Exception:
                continue

    def _cron_safe(self):
        for rec in self.search([]):
            rec._push_safe()

    def _cron_commit(self):
        for rec in self.search([]):
            rec._push_commit()

    def _cron_batch(self):
        res = self.search([])
        for rec in res[:50]:
            rec._push()
        self.env['ir.cron']._commit_progress(50, remaining=len(res) - 50)

    def _push(self):
        requests.post(URL, json={}, timeout=5)

    def _pull(self):
        return requests.get(URL, timeout=5).json()

    def _push_safe(self):
        try:
            requests.post(URL, json={}, timeout=5)
        except requests.RequestException as e:
            self.failure = str(e)

    def _push_commit(self):
        self._push()
        self.env.cr.commit()
'''
m = module({"models/j.py": JC})
p, t, L, A = lines_of(m, "models/j.py")
got = [g[0] for g in vr.check_job_calls(p, L, A, m, ast.parse(t), t) if g[2] == "job-calls-uncommitted"]
assert got == [5], got
print("ok: job-calls-uncommitted: reads, caught, committing and batched jobs quiet")

# ── cron-unbatched ──
CU = '''class C(models.Model):
    _name = 'x.c'

    def _cron_codes(self):
        data = self._fetch()
        for code in self.search([('code', 'in', list(data))]):
            code.write({'name': data[code.code]})

    def _cron_status(self):
        for rtn in self.search([('gst_status', '=', 'waiting')]):
            rtn.write({'gst_status': 'done'})

    def _cron_remind(self):
        for claim in self.search([('state', '=', 'open')]):
            claim.message_post(body='late')
'''
CRON = ('<odoo>' + ''.join(f'<record id="c{i}" model="ir.cron"><field name="code">model.{n}()</field></record>'
                           for i, n in enumerate(("_cron_codes", "_cron_status", "_cron_remind"))) + '</odoo>\n')
m = module({"models/c.py": CU, "data/cron.xml": CRON})
p, t, L, A = lines_of(m, "models/c.py")
got = [g[0] for g in rv._cron_unbatched(None, p, t, A, m, {})]
assert got == [14], got
print("ok: cron-unbatched: a delta 'in' list and an exchange status are bounded, open claims fire")

# ── domain-copied: a Python method's domain beside a JS picker's is two layers, not a copy ──
m = module({"models/t.py": "def _product_domain(self):\n    return [('sale_ok', '=', True), ('type', '!=', 'combo')]\n",
            "static/src/f.js": 'get productDomain() {\n    return [["sale_ok", "=", true], ["type", "!=", "combo"]];\n}\n'})
for rel in ("models/t.py", "static/src/f.js"):
    p, t, L, A = lines_of(m, rel)
    assert rv._domain_copied(p, t, A, m, {}) == [], rel
print("ok: domain-copied: server method vs client widget")

# ── cascade-restrict: a wizard's required Many2one cascades by default (fields_relational.py:273) ──
A_ = "class A(models.Model):\n    _name = 'x.a'\n    line_id = fields.Many2one('account.move.line', required=True, ondelete='cascade')\n"
for base, fires in (("models.TransientModel", False), ("models.Model", True)):
    B = f"class B({base}):\n    _name = 'x.b'\n    a_id = fields.Many2one('x.a', required=True)\n"
    m = module({"models/a.py": A_, "models/b.py": B})
    got = [g[2] for g in vr.check_cascade_restrict(os.path.join(m, "models/b.py"), {3}, m, ast.parse(B))]
    assert got == (["cascade-restrict"] if fires else []), (base, got)
print("ok: cascade-restrict: wizard links cascade")

# line-search: a plain method looping over a parameter (sale_stock_renting _write_rental_lines(self, lines)) is
# one document's lines handed in by the action: quiet
LP = LS.replace("    def action_apply(self):\n        for line in self.line_ids:", "    def _write_lines(self, lines):\n        for line in lines:")
m = module({"models/s.py": LP})
p, t, L, A = lines_of(m, "models/s.py")
assert [g[0] for g in vr.check_line_search(p, L, A, m, ast.parse(t), t)] == [10, 15]
print("ok: line-search: a plain method over a parameter")

# staff-delete guard scan is linear: a 3,000-line model with a long unlink and no raise (a nested regex over \s
# hung odoo-check for > 900 s on account_online_synchronization)
import time  # noqa: E402
BIG = ("class L(models.Model):\n    _name = 'x.l'\n    _inherit = ['mail.thread']\n    state = fields.Selection([])\n"
       "    def unlink(self):\n" + "        x = 1\n" * 1500 + "\n" * 300 + "        return super().unlink()\n"
       + "    def other(self):\n" + "        y = 2\n" * 1200)
start = time.time()
assert not vr._unlink_raises(BIG)
assert vr._unlink_raises(BIG.replace("        return super().unlink()\n", "        raise UserError('no')\n"))
m = module({"models/l.py": BIG, "security/ir.model.access.csv":
            "id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink\n"
            "a,a,model_x_l,m.group_x_user,1,1,1,1\nb,b,model_x_l,m.group_x_manager,1,1,1,1\n"})
p, t, L, A = lines_of(m, "security/ir.model.access.csv")
assert [g[2] for g in vr.check_access_rows(p, L, A, m)] == ["staff-delete"]
assert time.time() - start < 1, time.time() - start
print("ok: staff-delete: unlink guard scan is linear")

# ── r7-misc shapes in these files ──
# plan-no-leaves: plan_hours(0, dt) only snaps to working time (helpdesk_sla_status.py); plan_hours(4, dt) fires
PN = "def f(self, cal, dt):\n    a = cal.plan_hours(0, dt)\n    b = cal.plan_hours(4, dt)\n"
assert [g[0] for g in rv._plan_no_leaves("/m/models/x.py", PN, {1, 2, 3})] == [3]
# calendar-naive: `x and x.replace(...)` checks the result first; timezone_datetime() is aware
CN = ("def f(self, cal, d, leave):\n    end = cal.plan_days(2, d)\n    end = end and end.replace(hour=1)\n"
      "    cal._attendance_intervals_batch(timezone_datetime(leave.date_from), timezone_datetime(leave.date_to))\n"
      "    cal._attendance_intervals_batch(leave.date_from, leave.date_to)\n"
      "    late = cal.plan_days(2, d)\n    return late.date()\n")
assert [g[0] for g in vr.check_calendar_naive("/m/models/x.py", CN.split("\n"), set(range(1, 9)), ast.parse(CN), CN)] == [5, 6]
# sequence-company: a demo file seeds the demo company only
SQ = ('<odoo><record id="s" model="ir.sequence"><field name="code">x</field>\n'
      '<field name="company_id" ref="base.demo_company_au"/></record></odoo>\n')
assert vr.check_sequence_company("/m/data/x_demo.xml", SQ.split("\n"), {1, 2}) == []
assert [g[0] for g in vr.check_sequence_company("/m/data/x_data.xml", SQ.split("\n"), {1, 2})] == [2]
# measure-unstored: a model that answers its computed measures itself (_read_group_select, account_budget budget.line)
MU = "class B(models.Model):\n    _name = 'x.b'\n    amt = fields.Float(compute='_c')\n"
MV = ('<odoo><record id="v" model="ir.ui.view"><field name="model">x.b</field><field name="arch" type="xml">\n'
      '<pivot><field name="amt" type="measure"/></pivot></field></record></odoo>\n')
for extra, fires in (("", True), ("\n    def _read_group_select(self, spec, query):\n        return 1\n", False)):
    m = module({"models/b.py": MU + extra, "views/v.xml": MV})
    p, t, L, A = lines_of(m, "views/v.xml")
    assert [g[2] for g in vr.check_measure_unstored(p, L, A, m)] == (["measure-unstored"] if fires else []), extra
print("ok: plan-no-leaves / calendar-naive / sequence-company / measure-unstored core shapes")

# ── dial-blacklist: a voice call counts everywhere, an SMS only on prospects (mass_mailing_sms is where Odoo applies
# the blacklist); a same-named button of another wizard is not on this one's path ──
SMSM = ("class R(models.AbstractModel):\n    _name = 'x.report'\n    def _send_sms(self, options):\n"
        "        partner._message_sms(body='pay')\n")
for model, fires in (("res.partner", False), ("crm.lead", True)):
    BTN = (f"class P(models.Model):\n    _inherit = '{model}'\n    def action_remind(self):\n"
           "        self.env['x.report']._send_sms({})\n")
    m = module({"models/r.py": SMSM, "models/p.py": BTN})
    p, t, L, A = lines_of(m, "models/p.py")
    assert [g[2] for g in vr.check_dial_blacklist(p, A, m, ast.parse(t), t)] == (["dial-blacklist"] if fires else []), model
OTHER = ("class W(models.TransientModel):\n    _name = 'x.w'\n    def action_send(self):\n        self._action_send_sms()\n"
         "    def _action_send_sms(self):\n        self.env['x.report']._send_sms({})\n")
MAILW = ("class M(models.TransientModel):\n    _name = 'x.mail'\n    _inherit = 'crm.lead'\n    def action_send(self):\n"
         "        self.env['mail.thread'].message_notify(body='hi')\n")
m = module({"models/r.py": SMSM, "wizard/w.py": OTHER, "wizard/m.py": MAILW})
p, t, L, A = lines_of(m, "wizard/m.py")
assert vr.check_dial_blacklist(p, A, m, ast.parse(t), t) == []
print("ok: dial-blacklist: transactional SMS and other wizards' buttons")

# ── falsy-id-in: the loop walks a search whose domain already requires the many2one ──
FI = '''def f(self, sols):
    slots = self.env['x.slot'].search([('sale_line_id', 'in', sols.ids)])
    seen = set()
    for slot in slots:
        if slot.sale_line_id.id in seen:
            continue
        seen.add(slot.sale_line_id.id)
'''
assert vr.check_falsy_id_in(set(range(1, 9)), ast.parse(FI)) == []
FI2 = FI.replace("[('sale_line_id', 'in', sols.ids)]", "[('state', '=', 'draft')]")
assert [g[0] for g in vr.check_falsy_id_in(set(range(1, 9)), ast.parse(FI2))] == [5]
print("ok: falsy-id-in: search domain requires the field")

# ── payment-read-nosudo: payment.transaction post-processing and raw SQL are not a salesperson's read ──
ACL = ("id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink\n"
       "a,a,model_x_c,sales_team.group_sale_salesman,1,0,0,0\n")
for code, fires in (("class T(models.Model):\n    _inherit = 'payment.transaction'\n    def _post(self):\n"
                     "        return self.payment_id.move_id\n", False),
                    ("class C(models.Model):\n    _name = 'x.c'\n    def _join(self):\n"
                     "        return SQL(\"JOIN account_full_reconcile afr ON afr.id = pay_line.full_reconcile_id\")\n", False),
                    ("class C(models.Model):\n    _name = 'x.c'\n    def _ratio(self):\n"
                     "        return self.invoice_id.payment_id.amount or ''\n", True)):
    m = module({"models/c.py": code, "security/ir.model.access.csv": ACL})
    p, t, L, A = lines_of(m, "models/c.py")
    assert [g[2] for g in vr.check_payment_read_nosudo(A, m, ast.parse(t), t)] == (["payment-read-nosudo"] if fires else []), code
print("ok: payment-read-nosudo: payment flow and raw SQL")

# ── group-user-write-own-model: record rules decide the writes (the group's own rule, or a global write rule) ──
GU_PY = "class D(models.Model):\n    _name = 'x.doc'\n    name = fields.Char()\n"
GU_XML = '<odoo><record id="group_doc_manager" model="res.groups"><field name="name">M</field></record>\n{}</odoo>\n'
GU_CSV = ("id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink\n"
          "a,a,model_x_doc,base.group_user,1,1,1,1\nb,b,model_x_doc,m.group_doc_manager,1,1,1,1\n")
RULE_G = ('<record id="r" model="ir.rule"><field name="model_id" ref="model_x_doc"/>'
          '<field name="groups" eval="[(4, ref(\'m.group_doc_manager\'))]"/><field name="domain_force">[(1, \'=\', 1)]</field></record>\n')
RULE_ALL = ('<record id="r2" model="ir.rule"><field name="model_id" ref="model_x_doc"/>'
            '<field name="domain_force">[(\'permission\', \'=\', \'edit\')]</field><field name="perm_read" eval="False"/></record>\n')
for rule, fires in (("", True), (RULE_G, False), (RULE_ALL, False)):
    m = module({"models/d.py": GU_PY, "security/s.xml": GU_XML.format(rule), "security/ir.model.access.csv": GU_CSV})
    p, t, L, A = lines_of(m, "security/ir.model.access.csv")
    assert [g[0] for g in rv._group_user_write(p, t, A, m, {})] == ([2] if fires else []), rule
print("ok: group-user-write-own-model: record rules decide")

# ── webhook-superuser: event vals built by a _prepare_* helper handed the staff user ──
WH = '''class Ctl(http.Controller):
    @http.route('/book', auth='public')
    def book(self, **kw):
        values = request.env['x.type'].sudo()._prepare_event_values(staff_user=kw.get('u'))
        request.env['calendar.event'].sudo().create({**values, 'name': 'x'})
'''
m = module({"controllers/c.py": WH})
p, t, L, A = lines_of(m, "controllers/c.py")
assert rv._webhook_superuser(p, t, A, m, {}) == []
WH2 = WH.replace("._prepare_event_values(staff_user=kw.get('u'))", ".read_vals(kw)")
m = module({"controllers/c.py": WH2})
p, t, L, A = lines_of(m, "controllers/c.py")
assert [g[0] for g in rv._webhook_superuser(p, t, A, m, {})] == [5]
print("ok: webhook-superuser: a user-aware prepare helper")

# ── main-company-only: an empty x2many preset is a valid value; a missing number is not ──
MC_PY = ("class C(models.Model):\n    _inherit = 'res.company'\n    tag_ids = fields.Many2many('x.tag')\n"
         "    plafond = fields.Float()\n")
MC_XML = ('<odoo><record id="base.main_company" model="res.company">\n<field name="tag_ids" eval="[(6, 0, [])]"/>\n'
          '<field name="plafond">3218</field>\n</record></odoo>\n')
m = module({"models/c.py": MC_PY, "data/company.xml": MC_XML})
p, t, L, A = lines_of(m, "data/company.xml")
assert [g[0] for g in rv._main_company_only(p, t, A, m, {})] == [3]
print("ok: main-company-only: x2many presets")

# ── group-implies-app: a module that adds fields to journal items (esg) needs the invoicing role ──
GX = ('<odoo><record id="g_mgr" model="res.groups"><field name="name">Administrator</field>\n'
      '<field name="implied_ids" eval="[Command.link(ref(\'account.group_account_invoice\'))]"/></record></odoo>\n')
for py, fires in (("class L(models.Model):\n    _inherit = 'account.move.line'\n    esg_id = fields.Many2one('x.f')\n", False),
                  ("class L(models.Model):\n    _name = 'x.l'\n    name = fields.Char()\n", True)):
    m = module({"models/l.py": py, "security/g.xml": GX})
    p, t, L, A = lines_of(m, "security/g.xml")
    assert [g[2] for g in vr.check_group_implies_app(p, L, A, m)] == (["group-implies-app"] if fires else []), py
print("ok: group-implies-app: journal-item modules")
