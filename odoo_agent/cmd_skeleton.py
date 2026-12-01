"""`odoo-agent skeleton <module> [--model x.y[,a.b,...]] [--depends a,b] [--dir PATH] [--settings]`: a starting module in THIS checkout's syntax.

The full core document set, shaped like sale.order / crm.lead (a model starting from the right shape writes
core-style code by default): a model with a workflow state and a responsible (a customer only with --portal; example
fields such as an amount or a date were deleted by every build, the design adds its own); list (badge status, avatar
user, optional columns), form (header buttons + statusbar, title, two-column groups, notebook, chatter), kanban card,
search (my / status filters, group by), pivot and graph by state; an action with a URL path and
an empty-state help; an app menu with its icon; user / manager groups with access rows and a multi-company rule;
--wizard: a cancel wizard with a footer, --report: a PDF report (only on request: builds deleted both when the request
had neither, and the import left behind broke the module); tests of the flow; --demo: demo data in every state (only on
request: 19+ loads demo data only into a database made with --with-demo, and builds deleted it); the Apps page and an own
placeholder icon (cmd_skeleton_store.py); author / website / license / file header only from the project card.
Every version-dependent piece is read from the checkout (version_facts / core files), never from memory: the list
view tag, the kanban template, the access file name and its columns, the chatter markup, how groups are grouped
(privilege or category), the groups' users field, the action path, the manifest version series.
Writes <dir>/<module>/ (refuses to overwrite) and prints what it wrote and which facts it used.
"""
import os
import re
import sys

from . import project, version_facts
from .cmd_skeleton_parts import report_xml, wizard_xml


def _fact(src, prefix):
    return next((f for f in version_facts.facts(src) if f.startswith(prefix)), "")


def _read_src(src, *parts):
    try:
        return open(os.path.join(src, *parts), encoding="utf-8", errors="ignore").read()
    except OSError:
        return ""


def _base(src, *parts):
    return _read_src(src, "odoo", "addons", "base", *parts)


def access_csv(src, rows):
    """(file name, text) in this checkout's access format, header copied from a core access file. rows: (id, name,
    model, group xml id or '', ops in 'crud', domain or '')."""
    name, head, _rows = version_facts.access_example(src) or (
        "ir.model.access.csv", "id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink", ())
    cols, out = head.split(","), []
    perm = {"perm_read": "r", "perm_write": "u", "perm_create": "c", "perm_unlink": "d"}
    for rid, rname, model, group, ops, domain in rows:
        if domain and "domain" not in cols:
            continue                                   # this format keeps record rules in ir.rule records
        v = {"id": rid, "name": rname, "model_id:id": "model_" + model.replace(".", "_"), "model_id": model,
             "group_id:id": group, "group_id/id": group, "operation": ops, "domain": domain,
             **{c: "1" if p in ops else "0" for c, p in perm.items()}}
        out.append(",".join(f'"{v.get(c, "")}"' if "," in v.get(c, "") else v.get(c, "") for c in cols))
    return name, head + "\n" + "".join(r + "\n" for r in out)


COMPANY = "[('company_id', 'in', company_ids + [False])]"


def company_rule_xml(model, ref):
    """Formats without rule rows (ir.model.access.csv): the multi-company rule as an ir.rule record."""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<odoo>
    <record id="{ref}_company_rule" model="ir.rule">
        <field name="name">{model} multi-company</field>
        <field name="model_id" ref="model_{ref}"/>
        <field name="domain_force">{COMPANY}</field>
    </record>
</odoo>
"""


def groups_xml(src, module, title):
    """User / manager groups the way core groups them here: a privilege (19+) or a category (17 / 18)."""
    privilege = "_name = 'res.groups.privilege'" in _base(src, "models", "res_groups_privilege.py") + _base(src, "models", "res_groups.py")
    users = "user_ids" if re.search(r"^    user_ids = fields\.Many2many\('res\.users'", _base(src, "models", "res_groups.py"), re.M) else "users"
    link = f'<field name="privilege_id" ref="res_groups_privilege_{module}"/>' if privilege else \
        f'<field name="category_id" ref="module_category_{module}"/>'
    def seq(n):                                        # res.groups.sequence came with privileges (19)
        return f'<field name="sequence">{n}</field>\n        ' if privilege else ""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<odoo>
    <record id="module_category_{module}" model="ir.module.category">
        <field name="name">{title}</field>
        <field name="sequence">50</field>
    </record>
""" + (f"""
    <record id="res_groups_privilege_{module}" model="res.groups.privilege">
        <field name="name">{title}</field>
        <field name="category_id" ref="module_category_{module}"/>
    </record>
""" if privilege else "") + f"""
    <record id="group_{module}_user" model="res.groups">
        <field name="name">User</field>
        {seq(10)}{link}
        <field name="implied_ids" eval="[Command.link(ref('base.group_user'))]"/>
        <field name="comment">Creates and works on the records.</field>
    </record>

    <record id="group_{module}_manager" model="res.groups">
        <field name="name">Administrator</field>
        {seq(20)}{link}
        <field name="implied_ids" eval="[Command.link(ref('group_{module}_user'))]"/>
        <field name="{users}" eval="[Command.link(ref('base.user_root')), Command.link(ref('base.user_admin'))]"/>
        <field name="comment">Also deletes records and sees the reports.</field>
    </record>
</odoo>
"""


STATES = "[('draft', 'Draft'), ('confirmed', 'Confirmed'), ('done', 'Done'), ('cancel', 'Cancelled')]"
BADGE = ('widget="badge" decoration-info="state == \'draft\'" decoration-warning="state == \'confirmed\'" '
         'decoration-success="state == \'done\'" decoration-muted="state == \'cancel\'"')


def model_py(model, cls, title, mail, tr, portal="", wizard=False):
    trk = ", tracking=True" if mail else ""
    return (f"from odoo import {'_, ' if tr == '_' else ''}fields, models\n\n\n"
            f"class {cls}(models.Model):\n    _name = {model!r}\n    _description = {title!r}\n"
            + ("    _inherit = [" + ("'portal.mixin', " if portal else "") + "'mail.thread', 'mail.activity.mixin']\n" if mail else "")
            + "    _order = 'id desc'\n    _check_company_auto = True\n\n"
            f"    name = fields.Char(required=True{trk}, help='Name shown in lists and searches.')\n"
            "    active = fields.Boolean(default=True, help='Uncheck to archive the record without deleting it.')\n"
            "    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company,\n"
            "                                 help='Company the record belongs to; users of other companies do not see it.')\n"
            f"    state = fields.Selection({STATES}, default='draft', required=True, copy=False{trk},\n"
            "                             help='Draft, then Confirmed, then Done; Cancelled from the Cancel button.')\n"
            "    user_id = fields.Many2one('res.users', string='Responsible', default=lambda self: self.env.user,\n"
            f"                              domain=\"[('share', '=', False)]\"{trk}, help='User in charge of the record.')\n"
            # the customer only for customer pages (they show a customer their own records); example fields
            # (amount, date, priority) were deleted by every build: the design adds its own
            + (f"    partner_id = fields.Many2one('res.partner', string='Customer', check_company=True{trk},\n"
               "                                 help='Customer the record is for; they see it in their portal.')\n" if portal else "")
            + "    note = fields.Html(help='Internal notes.')\n\n"
            "    def action_confirm(self):\n        self.write({'state': 'confirmed'})\n\n"
            "    def action_done(self):\n        self.write({'state': 'done'})\n\n"
            "    def action_draft(self):\n        self.write({'state': 'draft'})\n\n"
            + ("    def action_open_cancel_wizard(self):\n"
               "        return {\n            'type': 'ir.actions.act_window',\n"
               f"            'name': {tr}('Cancel'),\n            'res_model': '{model}.cancel',\n"
               "            'view_mode': 'form',\n            'target': 'new',\n"
               "            'context': {'active_model': self._name, 'active_ids': self.ids},\n        }\n" if wizard else
               "    def action_cancel(self):\n        self.write({'state': 'cancel'})\n") + portal)


def wizard_py(model, cls, title, mail, tr):
    return (f"from odoo import {'_, ' if tr == '_' and mail else ''}fields, models\n\n\n"
            f"class {cls}Cancel(models.TransientModel):\n    _name = '{model}.cancel'\n"
            f"    _description = 'Cancel {title}'\n\n"
            "    reason = fields.Text(required=True, help='Why the records are cancelled; posted on each of them.')\n\n"
            "    def action_cancel(self):\n"
            f"        records = self.env['{model}'].browse(self.env.context.get('active_ids', []))\n"
            "        records.write({'state': 'cancel'})\n"
            + ("        for record in records:\n"
               f"            record.message_post(body={tr}('Cancelled: %(reason)s', reason=self.reason))\n" if mail else "")
            + "        return {'type': 'ir.actions.act_window_close'}\n")


def views_xml(src, module, model, ref, title, tag, mail, wizard=False, portal=False):
    card = "card" in _fact(src, "kanban:")
    chatter = ("\n                <chatter/>" if "<chatter/>" in _fact(src, "chatter in forms:") else
               '\n                <div class="oe_chatter">\n                    <field name="message_follower_ids"/>\n'
               '                    <field name="activity_ids"/>\n                    <field name="message_ids"/>\n'
               "                </div>") if mail else ""
    activity_list = '\n                <field name="activity_ids" widget="list_activity" optional="show"/>' if mail else ""
    activity_kanban = '<field name="activity_ids" widget="kanban_activity" class="ms-1"/>' if mail else ""
    # the customer only on a module with customer pages (the example fields were deleted by every build)
    partner_card = '\n                        <field class="text-muted" name="partner_id"/>' if portal else ""
    partner_box = '\n                            <div><field name="partner_id"/></div>' if portal else ""
    partner_list = '\n                <field name="partner_id" optional="show"/>' if portal else ""
    partner_form = '\n                            <field name="partner_id"/>' if portal else ""
    partner_search = '\n                <field name="partner_id"/>' if portal else ""
    partner_group = ("\n                    <filter name=\"group_partner\" string=\"Customer\" context=\"{'group_by': 'partner_id'}\"/>"
                     if portal else "")
    if card:
        kanban = f"""<templates>
                    <t t-name="card">
                        <field class="fw-bold fs-5" name="name"/>{partner_card}
                        <footer class="pt-1">
                            <div class="d-flex">
                                {activity_kanban}
                            </div>
                            <div class="d-flex ms-auto align-items-center">
                                <field name="state" {BADGE}/>
                                <field name="user_id" widget="many2one_avatar_user" class="ms-1"/>
                            </div>
                        </footer>
                    </t>
                </templates>"""
    else:
        kanban = f"""<field name="state"/>
                <templates>
                    <t t-name="kanban-box">
                        <div class="oe_kanban_global_click">
                            <div class="o_kanban_record_top">
                                <strong class="o_kanban_record_title"><field name="name"/></strong>
                            </div>{partner_box}
                            <div class="o_kanban_record_bottom">
                                <div class="oe_kanban_bottom_left">{activity_kanban}</div>
                                <div class="oe_kanban_bottom_right">
                                    <field name="state" {BADGE}/>
                                    <field name="user_id" widget="many2one_avatar_user"/>
                                </div>
                            </div>
                        </div>
                    </t>
                </templates>"""
    # 17 validates a domain's company_id against the user's groups: the field must be there without groups too
    co_list = '\n                <field name="company_id" column_invisible="True"/>' if int((re.search(r"\d+", project.odoo_version(src)) or re.search(r"\d+", "99")).group()) < 18 else ""
    co_form = '\n                            <field name="company_id" invisible="1"/>' if co_list else ""
    path = f'\n        <field name="path">{module.replace("_", "-")}</field>' \
        if re.search(r"^    path = fields\.Char", _base(src, "models", "ir_actions.py"), re.M) else ""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<odoo>
    <record id="{ref}_view_{tag}" model="ir.ui.view">
        <field name="name">{model}.{tag}</field>
        <field name="model">{model}</field>
        <field name="arch" type="xml">
            <{tag} multi_edit="1" sample="1">
                <field name="name"/>{partner_list}
                <field name="user_id" widget="many2one_avatar_user" optional="show"/>
                <field name="company_id" groups="base.group_multi_company" optional="hide"/>{co_list}{activity_list}
                <field name="state" {BADGE}/>
            </{tag}>
        </field>
    </record>

    <record id="{ref}_view_form" model="ir.ui.view">
        <field name="name">{model}.form</field>
        <field name="model">{model}</field>
        <field name="arch" type="xml">
            <form>
                <header>
                    <button name="action_confirm" type="object" string="Confirm" class="btn-primary" invisible="state != 'draft'"/>
                    <button name="action_done" type="object" string="Mark as Done" class="btn-primary" invisible="state != 'confirmed'"/>
                    <button name="action_draft" type="object" string="Reset to Draft" invisible="state != 'cancel'"/>
                    <button name="{'action_open_cancel_wizard' if wizard else 'action_cancel'}" type="object" string="Cancel" invisible="state in ('done', 'cancel')"/>
                    <field name="state" widget="statusbar" statusbar_visible="draft,confirmed,done"/>
                </header>
                <sheet>
                    <widget name="web_ribbon" title="Archived" bg_color="text-bg-danger" invisible="active"/>
                    <div class="oe_title">
                        <label for="name"/>
                        <h1><field name="name" placeholder="e.g. {title}"/></h1>
                    </div>
                    <group>
                        <group>{partner_form}
                            <field name="user_id" widget="many2one_avatar_user"/>
                        </group>
                        <group>
                            <field name="company_id" groups="base.group_multi_company"/>{co_form}
                            <field name="active" invisible="1"/>
                        </group>
                    </group>
                    <notebook>
                        <page string="Notes" name="notes">
                            <field name="note" placeholder="Internal notes"/>
                        </page>
                    </notebook>
                </sheet>{chatter}
            </form>
        </field>
    </record>

    <record id="{ref}_view_kanban" model="ir.ui.view">
        <field name="name">{model}.kanban</field>
        <field name="model">{model}</field>
        <field name="arch" type="xml">
            <kanban class="o_kanban_mobile" sample="1">
                {kanban}
            </kanban>
        </field>
    </record>

    <record id="{ref}_view_search" model="ir.ui.view">
        <field name="name">{model}.search</field>
        <field name="model">{model}</field>
        <field name="arch" type="xml">
            <search>
                <field name="name"/>{partner_search}
                <field name="user_id"/>
                <filter name="my" string="My Records" domain="[('user_id', '=', uid)]"/>
                <separator/>
                <filter name="draft" string="Draft" domain="[('state', '=', 'draft')]"/>
                <filter name="confirmed" string="Confirmed" domain="[('state', '=', 'confirmed')]"/>
                <filter name="done" string="Done" domain="[('state', '=', 'done')]"/>
                <separator/>
                <filter name="filter_create_date" string="Created on" date="create_date"/>
                <separator/>
                <filter name="inactive" string="Archived" domain="[('active', '=', False)]"/>
                <group>
                    <filter name="group_state" string="Status" context="{{'group_by': 'state'}}"/>
                    <filter name="group_user" string="Responsible" context="{{'group_by': 'user_id'}}"/>{partner_group}
                    <filter name="group_create_date" string="Created on" context="{{'group_by': 'create_date'}}"/>
                </group>
            </search>
        </field>
    </record>

    <record id="{ref}_view_pivot" model="ir.ui.view">
        <field name="name">{model}.pivot</field>
        <field name="model">{model}</field>
        <field name="arch" type="xml">
            <pivot sample="1">
                <field name="user_id" type="row"/>
                <field name="state" type="col"/>
            </pivot>
        </field>
    </record>

    <record id="{ref}_view_graph" model="ir.ui.view">
        <field name="name">{model}.graph</field>
        <field name="model">{model}</field>
        <field name="arch" type="xml">
            <graph sample="1">
                <field name="state"/>
            </graph>
        </field>
    </record>

    <record id="{ref}_action" model="ir.actions.act_window">
        <field name="name">{title}</field>
        <field name="res_model">{model}</field>{path}
        <field name="view_mode">{tag},kanban,form,pivot,graph</field>
        <field name="context">{{'search_default_my': 1}}</field>
        <field name="help" type="html">
            <p class="o_view_nocontent_smiling_face">Create your first record</p>
        </field>
    </record>
</odoo>
"""


def files(src, module, model, depends, portal=False, card=None, portal_path=None, wizard=False, report=False, demo=False,
          extra=(), settings=False):
    ref = model.replace(".", "_")
    cls = "".join(p.capitalize() for p in re.split(r"[._]", model))
    title = " ".join(p.capitalize() for p in module.split("_"))
    # a designed popup (x.claim.reject.wizard) is a TransientModel in wizard/ with no menu: written as a plain model in
    # models/, odoo-check flagged the skeleton's own output (wizard-dir, wizard-view-dir)
    popups = [m for m in extra if m.endswith(".wizard") or ".wizard." in m]
    extra = [m for m in extra if m not in popups]
    tag = re.search(r"<(\w+)>", _fact(src, "list views:")).group(1)
    series = project.odoo_version(src)
    if portal:                                   # customer pages need the chatter and the portal
        depends = depends + [d for d in ("mail", "portal") if d not in depends]
    mail = "mail" in depends
    # self.env._ since 18; 17 only has `from odoo import _`
    env_tr = any(re.search(r"^    def _\(self", _read_src(src, *p), re.M) for p in (("odoo", "api.py"), ("odoo", "orm", "environments.py")))
    tr = "self.env._" if env_tr else "_"
    user, manager = f"group_{module}_user", f"group_{module}_manager"
    pfiles, pdata, prows, ppath = {}, [], [], ""
    if portal:
        from .cmd_skeleton_parts import model_lines, portal_files, portal_rule_xml
        pfiles, pdata, prows, ppath = portal_files(src, module, model, ref, cls, title, tr, portal_path)
    rule_rows = "domain" in (version_facts.access_example(src) or ("", "", ()))[1].split(",")
    acc_name, acc_text = access_csv(src, [
        (f"access_{ref}_user", f"{model} user", model, user, "cru", ""),
        (f"access_{ref}_manager", f"{model} manager", model, manager, "crud", ""),
        *([(f"access_{ref}_cancel_user", f"{model}.cancel user", f"{model}.cancel", user, "crud", "")] if wizard else []),
        (f"{ref}_company_rule", f"{model} multi-company", model, "", "crud", COMPANY)]
        # the portal row carries its own-records domain where rows hold domains (20), else an ir.rule does
        + [r if rule_rows else r[:5] + ("",) for r in prows]
        + [(f"access_{m.replace('.', '_')}_{g}", f"{m} {g}", m, grp, ops, "")
           for m in extra + popups for g, grp, ops in (('user', user, 'cru'), ('manager', manager, 'crud'))])
    rule_file = [] if rule_rows else [f"security/{ref}_security.xml"]
    data = [f"security/{module}_groups.xml", f"security/{acc_name}"] + rule_file + [
        f"views/{ref}_views.xml"] + ([f"wizard/{ref}_cancel_views.xml"] if wizard else []) + (
        [f"report/{ref}_report.xml"] if report else []) + ["views/menus.xml"] + pdata
    data[data.index("views/menus.xml"):data.index("views/menus.xml")] = [
        f"views/{m.replace('.', '_')}_views.xml" for m in extra] + [f"wizard/{m.replace('.', '_')}_views.xml" for m in popups] \
        + (["views/res_config_settings_views.xml"] if settings else [])
    from .cmd_skeleton_store import card_keys, demo_xml, icon_png, index_html
    keys, header = card_keys(card)            # opt-in: the project card's author / website / license / header
    users_field = (_fact(src, "user groups field:").rsplit(".", 1)[-1] or "groups_id").strip()
    out = {
        "__init__.py": "from . import models\n" + ("from . import wizard\n" if wizard or popups else "")
                       + ("from . import controllers\n" if portal else ""),
        "__manifest__.py": "{\n" + "".join(f"    {k!r}: {v!r},\n" for k, v in (
            ("name", title), ("version", f"{series}.1.0.0" if re.match(r"^\d+\.\d+$", series) else "1.0"),
            # no category / installable: a key set to its default value fails Odoo's ManifestLinter (17 to 20)
            ("summary", title), *[(k, keys[k]) for k in ("author", "website") if k in keys], ("depends", depends),
            ("data", data), *([("demo", [f"demo/{module}_demo.xml"])] if demo else []),
            ("application", True), ("license", keys.get("license", "LGPL-3")))) + "}\n",
        "static/description/index.html": index_html(module, title),
        "models/__init__.py": f"from . import {ref}\n",
        f"models/{ref}.py": model_py(model, cls, title, mail, tr, model_lines(ppath) if portal else "", wizard),
        f"security/{module}_groups.xml": groups_xml(src, module, title),
        f"security/{acc_name}": acc_text,
        **({rule_file[0]: company_rule_xml(model, ref).replace(
            "</odoo>", (portal_rule_xml(model, ref) if portal else "") + "</odoo>")} if rule_file else {}),
        f"views/{ref}_views.xml": views_xml(src, module, model, ref, title, tag, mail, wizard, portal),
        "views/menus.xml": f"""<?xml version="1.0" encoding="utf-8"?>
<odoo>
    <menuitem id="{module}_menu_root" name="{title}" sequence="100" groups="{user}"
              web_icon="{module},static/description/icon.png"/>
    <menuitem id="{ref}_menu" name="{title}" parent="{module}_menu_root" action="{ref}_action" sequence="10"/>
""" + "".join(f'    <menuitem id="{m.replace(".", "_")}_menu" name="{_title(m)}" parent="{module}_menu_root" '
                 f'action="{m.replace(".", "_")}_action" sequence="{20 + 10 * i}"/>\n' for i, m in enumerate(extra))
        + "</odoo>\n",
        "static/description/icon.png": icon_png(module),         # own placeholder, never a copy of a core icon
        "tests/__init__.py": f"from . import test_{ref}\n" + (f"from . import test_{ref}_portal\n" if portal else ""),
        f"tests/test_{ref}.py": (
            "from odoo.tests.common import TransactionCase, tagged\n\n\n"
            "@tagged('post_install', '-at_install')\n"
            f"class Test{cls}(TransactionCase):\n\n"
            "    def test_flow(self):\n"
            f"        record = self.env[{model!r}].create({{'name': 'Test'}})\n"
            "        self.assertEqual((record.state, record.company_id, record.user_id), ('draft', self.env.company, self.env.user))\n"
            "        record.action_confirm()\n        record.action_done()\n"
            "        self.assertEqual(record.state, 'done')\n\n"
            + ("    def test_cancel_wizard(self):\n"
               f"        record = self.env[{model!r}].create({{'name': 'Test'}})\n"
               "        action = record.action_open_cancel_wizard()\n"
               "        self.env[action['res_model']].with_context(action['context']).create({'reason': 'Duplicate'}).action_cancel()\n"
               "        self.assertEqual(record.state, 'cancel')\n" if wizard else
               "    def test_cancel(self):\n"
               f"        record = self.env[{model!r}].create({{'name': 'Test'}})\n"
               "        record.action_cancel()\n"
               "        self.assertEqual(record.state, 'cancel')\n")),
    }
    if wizard:
        out.update({"wizard/__init__.py": f"from . import {ref}_cancel\n",
                    f"wizard/{ref}_cancel.py": wizard_py(model, cls, title, mail, tr),
                    f"wizard/{ref}_cancel_views.xml": wizard_xml(model, ref)})
    if report:
        out[f"report/{ref}_report.xml"] = report_xml(src, module, model, ref, title)
    if demo:
        out[f"demo/{module}_demo.xml"] = demo_xml(module, model, ref, title, users_field)
    out.update(pfiles)
    for m in extra:
        out["models/__init__.py"] += f"from . import {m.replace('.', '_')}\n"
        out[f"models/{m.replace('.', '_')}.py"] = extra_model_py(m)
        out[f"views/{m.replace('.', '_')}_views.xml"] = extra_views_xml(src, m, tag)
    for m in popups:
        out["wizard/__init__.py"] = out.get("wizard/__init__.py", "") + f"from . import {m.replace('.', '_')}\n"
        out[f"wizard/{m.replace('.', '_')}.py"] = popup_py(m)
        out[f"wizard/{m.replace('.', '_')}_views.xml"] = popup_views_xml(m)
    if settings:
        out["models/__init__.py"] += "from . import res_config_settings\n"
        out["models/res_config_settings.py"] = settings_py(module)
        out["views/res_config_settings_views.xml"] = settings_xml(module, title)
    if header:
        out = {k: "\n".join(header) + "\n" + v if k.endswith(".py") else v for k, v in out.items()}
    used = [_fact(src, "list views:"), _fact(src, "kanban:"), f"access: security/{acc_name}, header copied from core"]
    if mail:
        used.append(_fact(src, "chatter in forms:"))
    return out, used


def run(src, args):
    if os.environ.get("ODOO_AGENT_NO_SKELETON"):
        # a measuring switch: the skeleton A/B arm writes every file itself
        print("odoo-agent skeleton: not available in this run: write the module's files yourself", file=sys.stderr)
        return 2
    portal, wizard, report, demo = "--portal" in args, "--wizard" in args, "--report" in args, "--demo" in args
    settings, extension = "--settings" in args, "--extension" in args
    args = [a for a in args if a not in ("--portal", "--wizard", "--report", "--demo", "--settings", "--extension")]
    opts = {"--model": None, "--depends": "base", "--dir": os.getcwd(), "--portal-path": None}
    words = []
    it = iter(args)
    for a in it:
        key, eq, val = a.partition("=")
        if key in opts:
            opts[key] = val if eq else next(it, "")
        else:
            words.append(a)
    if len(words) != 1 or not re.match(r"^[a-z][a-z0-9_]*$", words[0]) or not src:
        print("usage: odoo-agent skeleton <module_name> [--model x.y | --extension] [--depends base,mail] [--dir PATH] [--portal] "
              "[--portal-path /my/<the user's URL>] [--wizard] [--report] [--demo] [--settings]  (run inside an Odoo checkout; module name: lower case, digits, _)", file=sys.stderr)
        return 2
    module = words[0]
    portal = portal or bool(opts["--portal-path"])          # the URL the user asked for ('/my/loans') implies --portal
    # --model a.b,c.d: the first is the main document, the others get a model, list / form, action, menu and access rows
    model, *extra = [m.strip() for m in (opts["--model"] or module.replace("_", ".")).split(",") if m.strip()]
    depends = [d.strip() for d in opts["--depends"].split(",") if d.strip()]
    d = opts["--dir"]
    if not os.path.isabs(d) and not os.path.isdir(d):
        # a folder named from the checkout, or by its own name: agy's MCP server runs IN the project folder and the
        # model named that folder again (dir=assets_b wrote assets_b/assets_b/<module>)
        here = os.path.realpath(os.getcwd())
        d = next((c for c in [os.path.join(src, d)] + ([here] if here.endswith(os.sep + d.strip("/")) else [])
                  if os.path.isdir(c)), d)
    target = os.path.join(os.path.abspath(d), module)
    if os.path.exists(target):
        print(f"odoo-agent: {target} exists; not overwriting", file=sys.stderr)
        return 1
    if extension:
        # a module that only extends core models (a priority flag on partners and quotations): without this, an
        # invented model sales_priority.customer with groups, views and menus was deleted file by file
        out, used = extension_files(src, module, depends), []
    else:
        out, used = files(src, module, model, depends, portal, project.find_card(os.path.dirname(target)),
                          opts["--portal-path"], wizard, report, demo, extra, settings)
    from .project import tests_off
    if tests_off(os.path.dirname(target)):            # the card's `tests: no` means no tests/ folder at all
        out = {k: v for k, v in out.items() if not k.startswith("tests/")}
    for rel, text in out.items():
        os.makedirs(os.path.dirname(os.path.join(target, rel)), exist_ok=True)
        open(os.path.join(target, rel), "wb" if isinstance(text, bytes) else "w").write(text)
    kind = "an extension: no model of its own" if extension else f"model {', '.join([model] + extra)}"
    print(f"wrote {target} for Odoo {project.odoo_version(src)} ({kind}, depends {', '.join(depends)}):")
    for rel in out:
        print(f"   {rel}" + _inside(out[rel], rel))
    print("syntax read from this checkout:\n" + "\n".join(f"   {u}" for u in used if u))
    print("What each file holds is listed above: read only the part you change (odoo-agent outline <file> for its "
          "lines), not every file whole.")
    # builds deleted these files and rewrote them from memory in older syntax: each rewrite cost a fix round
    if not extension:
        # the template's example fields (amount, priority, date, partner) are no design: removing one is fine, a rewrite
        # of the whole file from memory is not (it came back in older syntax)
        print("These files are already in this version's format: EXTEND them (rename, add fields, views and rules in "
              "place); do not delete and rewrite them; add the fields your design names. A file the request has no "
              "use for: remove it with its manifest line."
              + ("" if opts["--model"] else " No --model was given, so the model is named after the module; for a "
                 "module that only extends core models, --extension writes no model of its own."))
    else:
        print("Add one file per core model you extend (models/res_partner.py: _inherit = 'res.partner'), import it in "
              "models/__init__.py, and list each view file in the manifest's data.")
    return 0


def _inside(text, rel):
    """What a written file holds, on its line: builds cat-ed every skeleton file (19 to 30 KB) and compacted before
    their first model code."""
    if not isinstance(text, str):
        return ""
    if rel.endswith(".py") and "/" in rel:
        models = re.findall(r"^\s+_(?:name|inherit)\s*=\s*['\"]([\w.]+)['\"]", text, re.M)
        fields_ = re.findall(r"^    (\w+)\s*=\s*fields\.", text, re.M)
        defs = re.findall(r"^    def (\w+)\(", text, re.M)
        bits = [", ".join(dict.fromkeys(models))] if models else []
        bits += [f"fields {', '.join(fields_)}"] if fields_ else []
        bits += [f"methods {', '.join(defs)}"] if defs else []
        return f"  ({'; '.join(bits)})" if bits else ""
    if rel.endswith(".xml"):
        ids = re.findall(r'<(?:record|template|menuitem)\b[^>]*\bid="([\w.]+)"', text)
        return f"  (ids {', '.join(ids[:8])}{' ...' if len(ids) > 8 else ''})" if ids else ""
    return ""


def extension_files(src, module, depends):
    """Manifest and packages only, for a module that adds to core models (no model, group, menu or view of its own)."""
    series = project.odoo_version(src)
    title = " ".join(p.capitalize() for p in module.split("_"))
    return {
        "__init__.py": "from . import models\n",
        "__manifest__.py": "{\n" + "".join(f"    {k!r}: {v!r},\n" for k, v in (
            ("name", title), ("version", f"{series}.1.0.0" if re.match(r"^\d+\.\d+$", series) else "1.0"),
            ("summary", title), ("depends", depends), ("data", []), ("license", "LGPL-3"))) + "}\n",
        "models/__init__.py": "",
        "tests/__init__.py": "",
    }


# ── the other designed models and the Settings page: builds deleted the one-model skeleton and rewrote the rest from
# memory in older syntax (ir.rule, perm_* columns, o_setting_box); every model of the design is written here instead ──

def _title(model):
    return " ".join(p.capitalize() for p in re.split(r"[._]", model))


def extra_model_py(model):
    cls = "".join(p.capitalize() for p in re.split(r"[._]", model))
    return ("from odoo import fields, models\n\n\n"
            f"class {cls}(models.Model):\n    _name = {model!r}\n    _description = {_title(model)!r}\n\n"
            "    name = fields.Char(required=True, help='Name shown in lists and searches.')\n")


def popup_py(model):
    cls = "".join(p.capitalize() for p in re.split(r"[._]", model))
    return ("from odoo import fields, models\n\n\n"
            f"class {cls}(models.TransientModel):\n    _name = {model!r}\n    _description = {_title(model)!r}\n\n"
            "    note = fields.Text(help='What the user writes in the popup.')\n\n"
            "    def action_confirm(self):\n        return {'type': 'ir.actions.act_window_close'}\n")


def popup_views_xml(model):
    ref, title = model.replace(".", "_"), _title(model)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<odoo>
    <record id="{ref}_view_form" model="ir.ui.view">
        <field name="name">{model}.form</field>
        <field name="model">{model}</field>
        <field name="arch" type="xml">
            <form>
                <group>
                    <field name="note"/>
                </group>
                <footer>
                    <button name="action_confirm" type="object" string="Confirm" class="btn-primary"/>
                    <button string="Cancel" special="cancel" class="btn-secondary"/>
                </footer>
            </form>
        </field>
    </record>

    <record id="{ref}_action" model="ir.actions.act_window">
        <field name="name">{title}</field>
        <field name="res_model">{model}</field>
        <field name="view_mode">form</field>
        <field name="target">new</field>
    </record>
</odoo>
"""


def extra_views_xml(src, model, tag):
    ref, title = model.replace(".", "_"), _title(model)
    path = f'\n        <field name="path">{ref.replace("_", "-")}</field>' \
        if re.search(r"^    path = fields\.Char", _base(src, "models", "ir_actions.py"), re.M) else ""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<odoo>
    <record id="{ref}_view_{tag}" model="ir.ui.view">
        <field name="name">{model}.{tag}</field>
        <field name="model">{model}</field>
        <field name="arch" type="xml">
            <{tag}>
                <field name="name"/>
            </{tag}>
        </field>
    </record>

    <record id="{ref}_view_form" model="ir.ui.view">
        <field name="name">{model}.form</field>
        <field name="model">{model}</field>
        <field name="arch" type="xml">
            <form>
                <sheet>
                    <group>
                        <group>
                            <field name="name"/>
                        </group>
                        <group/>
                    </group>
                </sheet>
            </form>
        </field>
    </record>

    <record id="{ref}_action" model="ir.actions.act_window">
        <field name="name">{title}</field>
        <field name="res_model">{model}</field>{path}
        <field name="view_mode">{tag},form</field>
    </record>
</odoo>
"""


def settings_py(module):
    return ("from odoo import fields, models\n\n\n"
            "class ResConfigSettings(models.TransientModel):\n    _inherit = 'res.config.settings'\n\n"
            "    # an example: replace it with the settings the request asks for (config_parameter = stored for the database)\n"
            f"    {module}_note = fields.Char(config_parameter='{module}.note', help='Example setting: replace it.')\n")


def settings_xml(module, title):
    # <app> / <block> / <setting> on 17 to 20 (core calendar's settings view is the same file on each)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<odoo>
    <record id="res_config_settings_view_form" model="ir.ui.view">
        <field name="name">res.config.settings.view.form.inherit.{module}</field>
        <field name="model">res.config.settings</field>
        <field name="inherit_id" ref="base.res_config_settings_view_form"/>
        <field name="arch" type="xml">
            <xpath expr="//form" position="inside">
                <app data-string="{title}" string="{title}" name="{module}" groups="base.group_system">
                    <block title="{title}" name="{module}_settings">
                        <setting id="{module}_note_setting" string="Note" help="Example setting: replace it">
                            <field name="{module}_note"/>
                        </setting>
                    </block>
                </app>
            </xpath>
        </field>
    </record>
</odoo>
"""
