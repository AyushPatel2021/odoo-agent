"""Run: python3 tests/test_round7_access.py  (round 7: button-menu, access-group, admin-groups, list-no-form, security,
record-rule, groups-field, core-flow-access: shapes Odoo's own code uses on purpose stay quiet, the real mistake
still fires)."""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_access, verify_grants, verify_rights, verify_traps2  # noqa: E402
from odoo_agent.index import Index  # noqa: E402


def write(root, files):
    for rel, text in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(text)


def model(name, body="    x = fields.Char()\n", kind="Model", inherit=False):
    key = "_inherit" if inherit else "_name"
    return f"from odoo import fields, models\n\n\nclass C(models.{kind}):\n    {key} = '{name}'\n{body}"


def groups(*recs):
    return "<odoo>\n" + "".join(recs) + "</odoo>\n"


def grp(xid, implied=()):
    imp = "".join(f"Command.link(ref('{i}')), " for i in implied)
    return (f'<record id="{xid}" model="res.groups"><field name="name">{xid}</field>'
            + (f'<field name="implied_ids" eval="[{imp}]"/>' if implied else "") + "</record>\n")


HEAD = "id,name,model_id,group_id/id,operation,domain\n"
VIEW = ('<record id="{id}" model="ir.ui.view"><field name="model">{model}</field><field name="arch" type="xml">\n'
        '<form><header>{buttons}</header></form></field></record>\n')

# ── a fake Odoo 20 checkout: base, an app with nested menus, another app, and the module under test (m) ──
src = tempfile.mkdtemp()
write(src, {
    "odoo-bin": "", "odoo/release.py": "version_info = (20, 0, 0, 'final', 0, '')\n",
    "odoo/addons/base/__manifest__.py": "{'name': 'base', 'depends': []}",
    "odoo/addons/base/models/res_partner.py": model("res.partner"),
    "odoo/addons/base/models/res_config.py": model("res.config.settings", kind="TransientModel"),
    "odoo/addons/base/security/base_groups.xml": groups(
        grp("group_user"), grp("group_erp_manager"), grp("group_system", ["base.group_erp_manager"]),
        grp("group_partner_manager", ["base.group_user"])),
    "odoo/addons/base/security/ir.access.csv": HEAD + "p,p,res.partner,base.group_user,r,\n"
                                                      "pm,pm,res.partner,base.group_partner_manager,cud,\n",
    # app: app.doc opened by a menu nested under a root for app users; the action record lists model= before id=
    "addons/app/__manifest__.py": "{'name': 'app', 'depends': ['base']}",
    "addons/app/models/app_doc.py": model("app.doc") + "\n\nclass T(models.Model):\n    _name = 'app.task'\n"
                                    "    x = fields.Char()\n"
                                    # a feature group the code links into a user group (helpdesk_team.py use_rating)
                                    "\n    def _switch(self):\n        g = self.env.ref('app.group_switch')\n"
                                    "        self.env.ref('app.group_app_user').write({'implied_ids': [(4, g.id)]})\n",
    "addons/app/security/app_security.xml": groups(
        grp("group_app_user", ["base.group_user"]), grp("group_app_viewer", ["base.group_user"]),
        grp("group_app_manager", ["group_app_user", "group_app_viewer"]), grp("group_switch"),
        # 18 account_accountant: (3, ref(...)) REMOVES a group, it implies nothing
        '<record id="group_app_basic" model="res.groups"><field name="name">b</field>'
        '<field name="implied_ids" eval="[(3, ref(\'app.group_app_user\'))]"/></record>\n'),
    "addons/app/security/ir.access.csv": HEAD + "d,d,app.doc,app.group_app_user,crud,\n"
                                                "dv,dv,app.doc,app.group_app_viewer,r,\n"
                                                "t,t,app.task,app.group_app_user,crud,\n",
    "addons/app/views/app_views.xml": (
        '<odoo><record model="ir.actions.act_window" id="act_doc"><field name="name">D</field>'
        '<field name="res_model">app.doc</field></record>\n'
        '<record id="sa_task" model="ir.actions.server"><field name="name">T</field>'
        '<field name="model_id" ref="model_app_task"/></record>\n'
        '<menuitem id="menu_root" name="App" groups="app.group_app_user">\n'
        '    <menuitem id="menu_doc" name="Docs" action="act_doc"/>\n'
        '    <menuitem id="menu_task" name="Tasks" action="sa_task"/>\n</menuitem></odoo>\n'),
    "addons/other/__manifest__.py": "{'name': 'other', 'depends': ['base']}",
    "addons/other/security/other_security.xml": groups(grp("group_other_user", ["base.group_user"])),
    # m: its own clerk role opens m.thing; it extends app.doc
    "addons/m/__manifest__.py": "{'name': 'm', 'depends': ['app', 'other']}",
    "addons/m/models/m_thing.py": model("m.thing") + "\n\nclass L(models.Model):\n    _name = 'm.log'\n"
                                  "    x = fields.Char()\n",
    "addons/m/security/m_security.xml": groups(grp("group_m_clerk", ["base.group_user"])),
    "addons/m/security/ir.access.csv": HEAD + "t,t,m.thing,m.group_m_clerk,crud,\n"
                                              "l,l,m.log,app.group_app_manager,crud,\n"
                                              "lr,lr,m.log,app.group_app_user,r,\n",
    "addons/m/views/m_menus.xml": (
        '<odoo><record id="act_thing" model="ir.actions.act_window"><field name="name">T</field>'
        '<field name="res_model">m.thing</field></record>\n'
        '<record id="act_m_doc" model="ir.actions.act_window"><field name="name">D</field>'
        '<field name="res_model">app.doc</field></record>\n'
        '<menuitem id="menu_thing" action="act_thing" groups="m.group_m_clerk"/>\n'
        # the module's own menu to app.doc, for managers only (all the rule used to look at)
        '<menuitem id="menu_m_doc" action="act_m_doc" groups="app.group_app_manager"/></odoo>\n'),
})
roots = [os.path.join(src, "odoo", "addons"), os.path.join(src, "addons")]
ix = Index(src, roots, quiet=True)
M = os.path.join(src, "addons", "m")


def run(check, rel, text, *extra):
    lines = text.split("\n")
    return [f for f in check(ix, os.path.join(M, rel), lines, set(range(1, len(lines) + 1)), M, *extra)]


# ── button-menu ──
def menu(buttons, on="app.doc"):
    return run(verify_rights.check_button_menu, "views/v.xml", "<odoo>" + VIEW.format(id="v", model=on, buttons=buttons)
               + "</odoo>", {})


B = '<button name="{n}" type="object" groups="{g}"/>'
# groups add up: a clerk who is also an app user reaches app.doc (the portal case: tests/test_round9_fxa.py)
assert menu(B.format(n="a", g="m.group_m_clerk")) == []
# planning_views.xml action_self_unassign: groups="!X" hides it from X only
assert menu(B.format(n="a", g="!app.group_app_manager")) == []
# the menu lives in the dependency app (hr_contract_salary on hr.contract), nested under a root with groups
assert menu(B.format(n="a", g="app.group_app_user")) == []
# account_loans: the viewer group opens no menu alone, the manager implies it AND the app user
assert menu(B.format(n="a", g="app.group_app_viewer")) == []
# esg: another app's group that opens no menu of m at all is a role needed on top (ESG managers who do surveys)
assert menu(B.format(n="a", g="other.group_other_user")) == []
# helpdesk group_use_rating: a feature group the app's code links into a user group
assert menu(B.format(n="a", g="app.group_switch")) == []
# 19+ menus that open the model through a server action (stock method_action_picking_tree_incoming)
assert menu(B.format(n="a", g="app.group_app_user"), on="app.task") == []
assert menu(B.format(n="a", g="m.group_m_clerk"), on="app.task") == []
print("ok: button-menu")

# ── access-group ──
write(src, {"addons/m/models/m_extra.py": (
    "from odoo import models\n\n\nclass W(models.TransientModel):\n    _name = 'm.wiz'\n\n"
    "    def action_go(self):\n        self.env['app.doc'].create({})\n\n\n"
    "class R(models.TransientModel):\n    _name = 'm.wiz2'\n\n"
    "    def action_go(self):\n        self.env['app.doc'].create({})\n\n\n"
    "class S(models.TransientModel):\n    _inherit = 'res.config.settings'\n\n"
    "    def action_setup(self):\n        self.env['app.doc'].create({})\n\n\n"
    "class T(models.Model):\n    _inherit = 'm.thing'\n\n"
    "    def action_create_app_doc(self):\n        self.env['app.doc'].create({})\n\n"
    "    def action_go(self):\n        self.env['app.doc'].create({})\n\n"
    "    def action_contact(self):\n        self.env['res.partner'].create({})\n\n"
    "    def action_open_wiz(self):\n        return {'type': 'ir.actions.act_window', 'res_model': 'm.wiz'}\n\n\n"
    "class D(models.Model):\n    _inherit = 'app.doc'\n\n"
    "    def action_log(self):\n        self.env['m.log'].create({})\n"),
    "addons/m/security/ir.access.csv": HEAD + "t,t,m.thing,m.group_m_clerk,crud,\n"
                                              "l,l,m.log,app.group_app_manager,crud,\nlr,lr,m.log,app.group_app_user,r,\n"
                                              "w,w,m.wiz,base.group_user,crud,\nw2,w2,m.wiz2,m.group_m_clerk,crud,\n"})
verify_access._ACCESS.clear()


def ag(model_, buttons):
    return run(verify_rights.check_button_groups, "views/v.xml",
               "<odoo>" + VIEW.format(id="v", model=model_, buttons=buttons) + "</odoo>", {})


O = '<button name="{n}" type="object"{g}/>'
# hr_sign's contract sign wizard: a base.group_user wizard row only lets anyone hold the transient record; the
# module's own code opens it (action_open_wiz), so who reaches it is decided there
assert ag("m.wiz", O.format(n="action_go", g="")) == []
WIZ = open(os.path.join(M, "models/m_extra.py")).read()
write(src, {"addons/m/models/m_extra.py": WIZ.replace("'res_model': 'm.wiz'", "'res_model': 'm.other'")})
assert ag("m.wiz", O.format(n="action_go", g="")), "a base.group_user wizard nothing opens keeps its audience"
write(src, {"addons/m/models/m_extra.py": WIZ})
assert ag("m.wiz2", O.format(n="action_go", g="")), "a wizard of a named role that may not create still fires"
# l10n_co_edi certify button on res.config.settings: the Settings admin
assert ag("res.config.settings", O.format(n="action_setup", g=' groups="base.group_system"')) == []
# l10n_ke_edi_oscu_stock action_create_purchase_order: named after what it makes, refused by design
assert ag("m.thing", O.format(n="action_create_app_doc", g="")) == []
assert ag("m.thing", O.format(n="action_go", g="")), "the clerk creating app.doc still fires"
# social_crm: res.partner create comes from base.group_partner_manager of the default user template
assert ag("m.thing", O.format(n="action_contact", g="")) == []
# account_asset: the viewer opens no app.doc menu alone; the manager who implies it may create m.log
assert ag("app.doc", O.format(n="action_log", g=' groups="app.group_app_viewer"')) == []
# a clerk sees it only next to the app's user group, which may only read m.log: still fires
assert ag("app.doc", O.format(n="action_log", g=' groups="m.group_m_clerk"')), "clerk + app user cannot create m.log"
print("ok: access-group")

# ── _security: (3, ref(x)) removes a group ──
imp, _r = verify_rights._security([("app", os.path.join(src, "addons/app/security/app_security.xml"))])
assert "app.group_app_user" not in imp.get("app.group_app_basic", set()), imp
assert "app.group_app_user" in imp["app.group_app_manager"]
print("ok: implied_ids unlink")

# ── admin-groups ──
STUB = type("Ix", (), {"q": lambda self, sql, *a: [("f = fields.Boolean(implied_group='a.group_feat')",)]})


def admin(files, rel="security/g.xml"):
    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "a")
        write(mod, {"__manifest__.py": "{'name': 'a'}", "models/x.py": model("a.x"), **files})
        lines = open(os.path.join(mod, rel)).read().split("\n")
        return verify_grants.check_admin_groups(STUB(), os.path.join(mod, rel), lines, set(range(1, 99)), mod)


ROWS = {"security/ir.access.csv": HEAD + "x,x,a.x,a.group_mgr,crud,\n"}
G = {"security/g.xml": groups(grp("group_mgr", ["base.group_user"]))}
assert admin({**G, **ROWS}), "a new role group the admin is not in still fires"
# approvals: base.user_admin linked from the user side
assert admin({**G, **ROWS, "data/d.xml": '<odoo><record id="base.user_admin" model="res.users">'
              '<field name="group_ids" eval="[(4, ref(\'a.group_mgr\'))]"/></record></odoo>\n'}) == []
# hr_referral: another module's group implies it
assert admin({**G, **ROWS, "security/h.xml": '<odoo><record id="hr.group_x" model="res.groups">'
              '<field name="implied_ids" eval="[(4, ref(\'a.group_mgr\'))]"/></record></odoo>\n'}) == []
# helpdesk_timesheet: the file only extends another module's group
assert admin({"security/g.xml": groups(grp("helpdesk.group_user", ["a.group_mgr"])), **ROWS}) == []
# account_accountant group_fiscal_year: a settings feature switch
assert admin({"security/g.xml": groups(grp("group_feat")),
              "security/ir.access.csv": HEAD + "x,x,a.x,a.group_feat,crud,\n"}) == []
# partner_commission: its groups only add rows on other modules' models
assert admin({**G, "security/ir.access.csv": HEAD + "x,x,a.x,sales.group_manager,crud,\n"
              "p,p,purchase.order,a.group_mgr,r,\"[('x', '=', 1)]\"\n"}) == []
print("ok: admin-groups")

# ── list-no-form ──
with tempfile.TemporaryDirectory() as d:
    mod = os.path.join(d, "lm")

    def lnf(list_attrs, mode="list", files=None, model_="lm.ref"):
        write(mod, {"__manifest__.py": "{'name': 'x'}", "models/r.py": model("lm.ref"), **(files or {})})
        lines = ['<odoo>', f'<record id="l" model="ir.ui.view"><field name="model">{model_}</field><field name="arch" '
                 f'type="xml"><list {list_attrs}><field name="x"/></list></field></record>',
                 '<record id="act" model="ir.actions.act_window"><field name="name">R</field>',
                 f'<field name="res_model">{model_}</field><field name="view_mode">{mode}</field></record>',
                 '<menuitem id="m" action="act"/>', '</odoo>']
        verify_traps2._module_scan.cache_clear()
        verify_traps2._rights.cache_clear()
        return [f for f in verify_traps2.check_traps2(None, os.path.join(mod, "views/v.xml"), lines,
                                                      set(range(1, 9)), mod, {}) if f[2] == "list-no-form"]

    assert lnf('create="0"'), "a list that opens nothing still fires"
    # hr_payroll's Payroll Analysis: an analysis action that opens on pivot
    assert lnf('create="0"', mode="pivot,list") == []
    # l10n_latam_base identification types: rows but no group may create them (reference data)
    assert lnf("", files={"security/ir.model.access.csv": "id,name,model_id:id,group_id:id,perm_read,perm_write,"
                          "perm_create,perm_unlink\na,a,model_lm_ref,base.group_user,1,1,0,0\n"}) == []
    assert lnf("", files={"security/ir.model.access.csv": "id,name,model_id:id,group_id:id,perm_read,perm_write,"
                          "perm_create,perm_unlink\na,a,model_lm_ref,base.group_user,1,1,1,0\n"}), "creatable: fires"
    os.remove(os.path.join(mod, "security/ir.model.access.csv"))
    # purchase_accountant Bills To Receive: create off on a custom js_class list
    assert lnf('create="0" js_class="accrual_list"') == []
    # appointment_share_link_list_controller.js: the controller opens the row itself
    ctrl = ("export class ShareCtrl extends ListController {\n    async openRecord(record) {}\n}\n"
            "registry.category('views').add('share_list', {...listView, Controller: ShareCtrl});\n")
    assert lnf('js_class="share_list"', files={"static/src/c.js": ctrl}) == []
    assert lnf('js_class="other_list"'), "a js_class that does not open rows still fires"
print("ok: list-no-form")

# ── security: a company_id with no comodel only overrides an inherited (related) field ──
with tempfile.TemporaryDirectory() as d:
    def company(body):
        mod = tempfile.mkdtemp(dir=d)               # a fresh folder: field definitions are cached per module
        write(mod, {"__manifest__.py": "{'name': 's'}", "models/r.py": model("s.res", body)})
        return [f for f in verify_access.check_security_rows(None, os.path.join(mod, "security/ir.access.csv"),
                                                              [HEAD.strip(), "a,a,s.res,base.group_user,crud,"],
                                                              {1, 2}, mod, {}) if "company rule" in f[3]]

    assert company("    company_id = fields.Many2one('res.company')\n"), "a stored company_id with no rule fires"
    # appointment.resource: company_id = fields.Many2one(default=False) over resource.mixin's related field
    assert company("    company_id = fields.Many2one(default=False)\n") == []
print("ok: security")

# ── record-rule: a child every internal user may read is open by design ──
RULE = ('<odoo><record id="r" model="ir.rule"><field name="model_id" ref="model_app_doc"/>'
        '<field name="groups" eval="[(4, ref(\'app.group_app_user\'))]"/>'
        '<field name="domain_force">[(\'create_uid\', \'=\', user.id)]</field></record>\n'
        '<record id="act_c" model="ir.actions.act_window"><field name="res_model">m.child</field></record></odoo>\n')
CHILD = model("m.child", "    doc_id = fields.Many2one('app.doc')\n")


def child(row):
    write(src, {"addons/m/security/rules.xml": RULE, "addons/m/models/m_child.py": CHILD,
                "addons/m/security/ir.access.csv": HEAD + row})
    verify_access._ACCESS.clear()
    return run(verify_rights.check_child_rules, "models/m_child.py", CHILD, {})


assert child("c,c,m.child,app.group_app_user,crud,\n"), "a child only the rule's group reads still fires"
# appointment.answer.input / calendar.booking: base.group_user 'r'
assert child("c,c,m.child,base.group_user,r,\nc2,c2,m.child,app.group_app_user,crud,\n") == []
print("ok: record-rule")

# ── core-flow-access: the Access Rights administrator is no ordinary user of a step ──
with tempfile.TemporaryDirectory() as d:
    def steps(writer):
        write(d, {"b/security/ir.access.csv": HEAD + f"w,w,b.step,{writer},crud,\nr,r,b.own,base.group_system,r,\n"})
        verify_traps2._acl_and_groups.cache_clear()
        stub = type("Ix", (), {"paths": ((os.path.join(d, "b"), d, "b", None),)})()
        return verify_traps2._step_users_read(stub, "b.step", "b.own", {"base.group_system"}, "b")

    # mail ir_model_fields.py unlink: ir.model.fields is written by base.group_erp_manager only
    assert steps("base.group_erp_manager")
    assert not steps("base.group_user"), "a step every user runs still needs their read"
print("ok: core-flow-access")

# ── groups-field: a reader that opens no menu of the model reaches the form only next to the menu's groups ──
ACC = model("m.acc", "    secret = fields.Char(groups='base.group_system')\n\n"
                     "    def action_x(self):\n        return self.secret\n")


def secret(menu_groups):
    write(src, {"addons/m/models/m_acc.py": ACC,
                "addons/m/security/ir.access.csv": HEAD + "a,a,m.acc,base.group_user,r,\n",
                "addons/m/views/acc.xml": '<odoo>' + VIEW.format(id="va", model="m.acc", buttons=O.format(
                    n="action_x", g="")) + '<record id="act_acc" model="ir.actions.act_window"><field name="name">A'
                '</field><field name="res_model">m.acc</field></record>\n'
                f'<menuitem id="menu_acc" action="act_acc" groups="{menu_groups}"/></odoo>\n'})
    verify_access._ACCESS.clear()
    verify_rights._menu_cached.cache_clear()
    return [f for f in run(verify_grants.check_groups_field, "models/m_acc.py", ACC, {}) if f[2] == "groups-field"]


assert secret("m.group_m_clerk"), "clerks who open the form read the admin-only field: still fires"
# whatsapp_oauth: every user reads whatsapp.account, its only menu is for the field's own group
assert secret("base.group_system") == []
print("ok: groups-field")
