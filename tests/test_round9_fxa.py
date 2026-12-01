"""Run: python3 tests/test_round9_fxa.py  (round 9: button-menu, access-group, sudo-param, selection, check-company,
depends: the shapes Odoo's own code uses on purpose stay quiet, the real mistake still fires)."""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import ast
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_generic, verify_module, verify_quality, verify_rights  # noqa: E402
from odoo_agent.index import Index  # noqa: E402


def write(root, files):
    for rel, text in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(text)


def grp(xid, implied=()):
    imp = "".join(f"Command.link(ref('{i}')), " for i in implied)
    return (f'<record id="{xid}" model="res.groups"><field name="name">{xid}</field>'
            + (f'<field name="implied_ids" eval="[{imp}]"/>' if implied else "") + "</record>\n")


def model(name, body="    x = fields.Char()\n", kind="Model"):
    return f"from odoo import fields, models\n\n\nclass C(models.{kind}):\n    _name = '{name}'\n{body}"


HEAD = "id,name,model_id,group_id/id,operation,domain\n"
src = tempfile.mkdtemp()
write(src, {
    "odoo-bin": "", "odoo/release.py": "version_info = (20, 0, 0, 'final', 0, '')\n",
    "odoo/addons/base/__manifest__.py": "{'name': 'base', 'depends': []}",
    "odoo/addons/base/models/res_partner.py": model("res.partner"),
    "odoo/addons/base/security/base_groups.xml": "<odoo>" + grp("group_user") + grp("group_portal") + "</odoo>\n",
    "addons/app/__manifest__.py": "{'name': 'app', 'depends': ['base']}",
    "addons/app/models/app_doc.py": model("app.doc"),
    "addons/app/security/app_security.xml": "<odoo>" + grp("group_app_user", ["base.group_user"])
                                            + grp("group_app_manager", ["app.group_app_user"]) + "</odoo>\n",
    "addons/app/security/ir.access.csv": HEAD + "d,d,app.doc,app.group_app_user,ru,\n"
                                                "dm,dm,app.doc,app.group_app_manager,crud,\n",
    "addons/app/views/app_views.xml": (
        '<odoo><record id="act_doc" model="ir.actions.act_window"><field name="name">D</field>'
        '<field name="res_model">app.doc</field></record>\n'
        '<menuitem id="menu_root" name="App" groups="app.group_app_user">\n'
        '    <menuitem id="menu_doc" name="Docs" action="act_doc"/>\n</menuitem></odoo>\n'),
    "addons/other/__manifest__.py": "{'name': 'other', 'depends': ['base']}",
    "addons/other/security/other_security.xml": "<odoo>" + grp("group_other_user", ["base.group_user"])
                                                + grp("group_other_portal", ["base.group_portal"]) + "</odoo>\n",
    "addons/m/__manifest__.py": "{'name': 'm', 'depends': ['app', 'other']}",
    "addons/m/models/m_thing.py": model("m.thing") + "\n\nclass W(models.TransientModel):\n    _name = 'm.wiz'\n"
                                  "    x = fields.Char()\n",
    "addons/m/security/ir.access.csv": HEAD + "w,w,m.wiz,app.group_app_user,crud,\n"
                                              "t,t,m.thing,app.group_app_user,r,\nu,u,m.thing,app.group_app_manager,crud,\n",
})
ix = Index(src, [os.path.join(src, "odoo", "addons"), os.path.join(src, "addons")], quiet=True)
M = os.path.join(src, "addons", "m")


def run(check, rel, text, *extra):
    write(M, {rel: text})
    lines = text.split("\n")
    return check(ix, os.path.join(M, rel), lines, set(range(1, len(lines) + 1)), M, *extra)


def form(on, buttons):
    return (f'<odoo><record id="v" model="ir.ui.view"><field name="model">{on}</field><field name="arch" type="xml">\n'
            f'<form><header>{buttons}</header></form></field></record></odoo>\n')


# ── button-menu: groups add up; only a portal group can never also hold the internal menu group ──
B = '<button name="a" type="object" groups="{g}"/>'
# quality_control stock_lot_views.xml / databases res_users_views.xml: another app's internal group narrows the audience
assert run(verify_rights.check_button_menu, "views/v.xml", form("app.doc", B.format(g="other.group_other_user")), {}) == []
assert run(verify_rights.check_button_menu, "views/v.xml", form("app.doc", B.format(g="other.group_other_portal")), {}), \
    "a portal group on a backend form of internal menus still fires"
print("ok: button-menu")

# ── access-group ──
methods = ("from odoo import models\n\n\nclass D(models.Model):\n    _inherit = 'app.doc'\n\n"
           "    def action_guarded(self):\n        if self.env.user.has_group('app.group_app_manager'):\n"
           "            self.env['m.thing'].create({})\n\n"
           "    def action_open(self):\n        self.env['m.thing'].create({})\n\n\n"
           "class W(models.TransientModel):\n    _inherit = 'm.wiz'\n\n"
           "    def action_save(self):\n        self.env['app.doc'].create({})\n")
write(M, {"models/m_doc.py": methods})
# industry_fsm_report project_task.py action_fsm_worksheet: the create runs only for a group with the right
got = run(verify_rights.check_button_groups, "views/v.xml", form("app.doc", '<button name="action_guarded" type="object" '
          'groups="app.group_app_user"/><button name="action_open" type="object" groups="app.group_app_user"/>'), {})
assert [f[3].split()[1] for f in got if f[2] == "access-group"] == ["action_open"], got
# esg_hr_fleet commuting wizard: no menu opens it, every menu of the module sits under a root that may create
wiz = form("m.wiz", '<button name="action_save" type="object"/>')
menus = ('<odoo><record id="act_rep" model="ir.actions.act_window"><field name="name">R</field>'
         '<field name="res_model">m.thing</field></record>\n'
         '<menuitem id="menu_rep" action="act_rep" groups="{g}"/></odoo>\n')
write(M, {"views/menus.xml": menus.format(g="app.group_app_manager")})
assert [f for f in run(verify_rights.check_button_groups, "views/w.xml", wiz, {}) if f[2] == "access-group"] == []
write(M, {"views/menus.xml": menus.format(g="app.group_app_user")})
assert [f for f in run(verify_rights.check_button_groups, "views/w.xml", wiz, {}) if f[2] == "access-group"], \
    "a wizard whose module menus do not grant the write still fires"
os.remove(os.path.join(M, "views", "menus.xml"))
print("ok: access-group")

# ── sudo-param: public by design ──
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "x_desk")
    write(m, {"__manifest__.py": "{'name': 'x', 'depends': []}", "models/desk.py": model("x.desk")})
    ctl = os.path.join(m, "controllers", "main.py")

    def sp(route, body, ix=None):
        L = ["from odoo import http", "from odoo.http import request", "class C(http.Controller):",
             f"    @http.route('{route}', type='http', auth='public')", "    def desk(self, desk_id, **kw):",
             "        desk = request.env['x.desk'].sudo().browse(desk_id)"] + body + [
             "    def _thanks(self, desk):",
             "        return request.render('x.t', {'who': desk.user_id.name or desk.job_id.user_id.name, "
             "'mail': desk.user_id.work_email})"]
        write(m, {"controllers/main.py": "\n".join(L) + "\n"})
        return [g[0] for g in verify_generic.check_generic(ix, ctl, L, set(range(1, len(L) + 1)), m, {})
                if g[2] == "sudo-param"]
    R = "/x/desk/<int:desk_id>"
    # frontdesk main.py frontdesk_background_image: only the kiosk picture
    assert sp(R, ["        if not desk.image:", "            return ''",
                  "        return request.env['ir.binary']._get_image_stream_from(desk, 'image').get_response()"]) == []
    assert sp(R, ["        return request.env['ir.binary']._get_image_stream_from(desk, 'image', desk.name)"]) == [6]
    # hr_contract_salary salary_package_thank_you: only the HR contact's name / email / phone
    assert sp(R, ["        response = self._thanks(desk)", "        return response"]) == []
    assert sp(R, ["        return request.render('x.t', {'desk': desk})"]) == [6], "the whole record still fires"
    # im_livechat 19+: the model publishes its own URL with the bare id (web_page), or embeds it in a <script src>
    write(m, {"models/desk.py": model("x.desk", "    def _url(self):\n        for r in self:\n"
                                              "            r.page = '%s/x/desk/%i' % (r.get_base_url(), r.id)\n")})
    assert sp(R, ["        return request.render('x.t', {'desk': desk})"]) == []
    write(m, {"models/desk.py": model("x.desk"),
              "views/t.xml": '<odoo><template id="t"><script t-attf-src="{{url}}/x/desk/{{desk_id}}"/></template></odoo>'})
    assert sp(R, ["        return request.render('x.t', {'desk': desk})"]) == []
    # the URL is in a mail with #{...} (a portal link handed out per record): not a published public key
    write(m, {"views/t.xml": '<odoo><template id="t"><a t-attf-href="/x/desk/#{desk.id}"/></template></odoo>'})
    assert sp(R, ["        return request.render('x.t', {'desk': desk})"]) == [6]
print("ok: sudo-param")

# ── selection: a Char in this module that a dependant turns into a Selection (l10n_ch_hr_payroll 18) ──
real = verify_module.member_hits
sel = {"kind": "Selection", "code": "f = fields.Selection([('O', 'O')])", "file": "/x.py"}
try:
    verify_module.member_hits = lambda ix, m, f: ([{"kind": "Char", "code": "f = fields.Char()"}, sel], None)
    assert verify_module._selection(None, "hr.salary.rule", "f") is None
    verify_module.member_hits = lambda ix, m, f: ([sel], None)
    assert verify_module._selection(None, "hr.salary.rule", "f") == {"O"}, "a plain Selection keeps its values"
finally:
    verify_module.member_hits = real
print("ok: selection")

# ── check-company: every reader filters with _check_company_domain / only a report reads the link ──
with tempfile.TemporaryDirectory() as d:
    mod = os.path.join(d, "x_agg")
    write(mod, {"models/agg.py": "x = 1\n",
                "models/other.py": "def f(store):\n    for aggregator in store.aggregator_lines:\n"
                                   "        pricelist = aggregator.sudo().pricelist_id\n"
                                   "        if pricelist.filtered_domain(pricelist._check_company_domain(store.company_id)):\n"
                                   "            pass\n    return store.preset_id.pricelist_id\n"})
    assert verify_quality._company_safe_reads(mod, "pricelist_id", "x.store.aggregator")
    write(mod, {"models/use.py": "def g(aggregator):\n    return aggregator.pricelist_id.name\n"})
    assert not verify_quality._company_safe_reads(mod, "pricelist_id", "x.store.aggregator"), "an unfiltered read fires"
    write(mod, {"models/use.py": "", "report/rep.py": "def h(self):\n    return self.plan_id.team_id.ids\n"})
    assert verify_quality._company_safe_reads(mod, "team_id", "x.commission.plan")
    assert not verify_quality._company_safe_reads(mod, "partner_id", "x.commission.plan"), "no read at all: unknown"
print("ok: check-company")


# ── depends ──
def dep(body, extra="", moddir=None):
    text = ("from odoo import api, fields, models\n\n\nclass S(models.Model):\n    _name = 'x.s'\n"
            "    a = fields.Char()\n    b = fields.Char()\n    c = fields.Many2many('x.r')\n"
            "    out = fields.Char(compute='_compute_out', store=True)\n" + extra +
            "\n    @api.depends('a')\n    def _compute_out(self):\n" + body)
    return [f for f in verify_quality._stored_compute_depends(text, ast.parse(text), set(range(1, 60)), {}, None, moddir)
            if f[2] == "depends"]


plain = "        for rec in self:\n            rec.out = rec.a + rec.b\n"
assert dep(plain), "an unlisted input still fires"
# sale_subscription _compute_is_subscription: a comment says the field is left out of the depends on purpose
assert dep("        for rec in self:\n            # does not depend on b to avoid a recompute cascade\n"
           "            rec.out = rec.a + rec.b\n") == []
# sign _compute_sign_template_id: a field read only to reset other records
assert dep("        for rec in self:\n            roles = rec.c.filtered(lambda r: r.x)\n"
           "            roles.sudo().write({'x': False})\n            rec.out = rec.a\n") == []
assert dep("        for rec in self:\n            roles = rec.c.filtered(lambda r: r.x)\n"
           "            roles.sudo().write({'x': False})\n            rec.out = roles and rec.a\n"), "used in the value"
# planning_field_service_sale_timesheet: a listed field whose compute override depends on the input
assert dep("        for rec in self:\n            rec.out = rec.b\n",
           "\n    @api.depends('b')\n    def _compute_a(self):\n        pass\n") == []
with tempfile.TemporaryDirectory() as d:
    mod = os.path.join(d, "x_snap")
    # l10n_ch_hr_payroll hr_employee.py: the module recomputes the snapshot itself
    write(mod, {"models/emp.py": "def f(self, recs):\n    self.env.add_to_compute(self.env['x.s']._fields['out'], recs)\n"})
    assert dep(plain, moddir=mod) == []
    write(mod, {"models/emp.py": "x = 1\n"})
    assert dep(plain, moddir=mod)
    # sale_renting is_rental_order: readonly=False, but no view lets the user edit it (invisible only)
    flag = ("    e = fields.Boolean(compute='_compute_e', store=True, readonly=False)\n\n"
            "    @api.depends('a')\n    def _compute_e(self):\n        pass\n")
    body = "        for rec in self:\n            rec.out = rec.e\n"
    write(mod, {"views/v.xml": '<odoo><record id="v" model="ir.ui.view"><field name="model">x.s</field>'
                               '<field name="arch" type="xml"><form><field name="e" invisible="1"/></form></field>'
                               '</record></odoo>'})
    assert dep(body, flag, mod) == []
    write(mod, {"views/v.xml": '<odoo><record id="v" model="ir.ui.view"><field name="model">x.s</field>'
                               '<field name="arch" type="xml"><form><field name="e"/></form></field></record></odoo>'})
    assert dep(body, flag, mod), "a flag the user can edit still fires"
print("ok: depends")
