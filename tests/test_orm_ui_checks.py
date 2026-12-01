"""Run: python3 tests/test_orm_ui_checks.py
Checks the ORM and UI rules of verify_orm_ui.py: each fires on the bad form and stays quiet on the fixed one (fake Odoo
20 checkout).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import index, verify_flow, verify_integrations, verify_orm_ui  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def found(ix, path, text, rule, v=None):
    """lines where `rule` fires when `path` holds `text` (written to disk: the module's other files are read there)."""
    write("/", path, text)
    verify_flow._MDEFS.clear()
    verify_integrations._funcs_on_disk.cache_clear()
    verify_integrations._module_text.cache_clear()
    verify_orm_ui._components_on_disk.cache_clear()
    L = text.splitlines()
    added = set(range(1, len(L) + 1))
    if v is not None:                                   # the OWL check on another Odoo version
        return sorted(g[0] for g in verify_orm_ui.check_owl_handlers(v, path, L, added, MOD, {}) if g[2] == rule)
    return sorted(g[0] for g in verify_orm_ui.check_orm_ui(ix, path, L, added, MOD, {}) if g[2] == rule)


with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/base/models/p.py", "from odoo import models, fields\nclass P(models.Model):\n    _name = 'res.partner'\n"
          "    name = fields.Char()\n")
    write(src, "addons/stock/__manifest__.py", "{'name': 'stock', 'depends': ['base']}")
    write(src, "addons/stock/static/description/icon.png", "png")
    MOD = os.path.join(src, "addons/x_mod")
    write(src, "addons/x_mod/__manifest__.py", "{'name': 'x_mod', 'depends': ['stock']}")
    model = ("from odoo import api, fields, models\nclass R(models.Model):\n    _name = 'x.review'\n"
             "    _order = '{order}'\n"                                                                      # 4
             "    reserved_date = fields.Datetime()\n    active = fields.Boolean(default=True)\n"
             "    age_days = fields.Integer(compute='_compute_age')\n"
             "    age_search = fields.Integer(compute='_compute_age', search='_search_age')\n"
             "    partner_name = fields.Char(related='partner_id.name')\n"
             "    partner_id = fields.Many2one('res.partner')\n"
             "    def go(self):\n        return self.search([], order='{order}', limit=5)\n")             # 12
    py = write(src, "addons/x_mod/models/review.py", model.format(order="reserved_date desc"))
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)

    # 4. order-unstored: an age_days (computed, not stored) in _order and order=; quiet on a stored field,
    # a related one (18+ joins it) and ... a search= method does NOT make it sortable
    assert found(ix, py, model.format(order="age_days desc, id"), "order-unstored") == [4, 12]
    assert found(ix, py, model.format(order="age_search"), "order-unstored") == [4, 12]
    for good in ("reserved_date desc, id desc", "partner_name", "partner_id"):
        assert found(ix, py, model.format(order=good), "order-unstored") == [], good
    hook = model.format(order="age_days") + ("    def _order_field_to_sql(self, table, field_expr, direction, nulls):\n"
                                             "        if field_expr == 'age_days':\n            field_expr = 'reserved_date'\n"
                                             "        return super()._order_field_to_sql(table, field_expr, direction, nulls)\n")
    assert found(ix, py, hook, "order-unstored") == []         # the model sorts on it itself (knowledge.article way)
    write("/", py, model.format(order="id"))
    view = ('<odoo>\n<record id="v" model="ir.ui.view">\n<field name="model">x.review</field>\n<field name="arch" type="xml">\n'
            '<list default_order="{order}">\n<field name="reserved_date"/>\n</list>\n</field>\n</record>\n</odoo>\n')  # 5
    xp = os.path.join(MOD, "views/review_views.xml")
    assert found(ix, xp, view.format(order="age_days desc"), "order-unstored") == [5]
    assert found(ix, xp, view.format(order="reserved_date desc"), "order-unstored") == []
    sub = view.replace('<list default_order="{order}">', '<form><field name="partner_id"><list default_order="{order}"/>'
                       '</field>').replace("</list>", "</form>")            # an x2many sub-list sorts the comodel
    assert found(ix, xp, sub.format(order="age_days"), "order-unstored") == []
    assert verify_orm_ui._order_msg(17, "x.review", "age_days", "x")[0] == "WARN"   # 17 drops it with a log line
    # ... and in a record rule's domain (the other domains are verify_flow / verify_data)
    rule = ('<odoo>\n<record id="r" model="ir.rule">\n<field name="model_id" ref="model_x_review"/>\n'
            '<field name="domain_force">[(\'{f}\', \'>\', 3)]</field>\n</record>\n</odoo>\n')               # 4
    rp = os.path.join(MOD, "security/rules.xml")
    assert found(ix, rp, rule.format(f="age_days"), "search") == [4]
    assert found(ix, rp, rule.format(f="age_search"), "search") == []        # search= makes it searchable
    assert found(ix, rp, rule.format(f="reserved_date"), "search") == []

    # 5. private-call: a type="object" button and orm.call() of a _method (orm/models.py get_public_method)
    btn = ('<odoo>\n<record id="f" model="ir.ui.view">\n<field name="model">x.review</field>\n<field name="arch" type="xml">\n'
           '<form>\n<header><button name="{m}" type="object" string="Go"/></header>\n</form>\n</field>\n</record>\n</odoo>\n')
    assert found(ix, xp, btn.format(m="_action_release"), "private-call") == [6]
    assert found(ix, xp, btn.format(m="action_release"), "private-call") == []
    js = 'export async function f(orm) {{\n    await this.orm.call(\n        "x.review",\n        "{m}",\n        [],\n    );\n}}\n'
    jp = os.path.join(MOD, "static/src/js/dash.js")
    assert found(ix, jp, js.format(m="_get_dashboard_data"), "private-call") == [4]
    assert found(ix, jp, js.format(m="get_dashboard_data"), "private-call") == []
    os.remove(jp)

    # 6. owl-handler: a t-on-click="loadMetrics" (Owl 3 / Odoo 20: undefined), this.<missing>; quiet on
    # this.<method>, a t-foreach name, an arrow param, a t-set
    write("/", jp, 'import { Component } from "@odoo/owl";\nexport class Dash extends Component {\n'
          '    static template = "x_mod.Dash";\n    setup() {\n        this.state = {};\n    }\n'
          '    loadMetrics() {}\n    openReview(id) {}\n}\n')
    tmpl = ('<templates>\n<t t-name="x_mod.Dash">\n<div>\n<button t-on-click="{h}">Go</button>\n'
            '<t t-foreach="this.state.rows" t-as="rec" t-key="rec.id"><a t-on-click="() => this.openReview(rec.id)"/></t>\n'
            '</div>\n</t>\n</templates>\n')
    tp = os.path.join(MOD, "static/src/xml/dash.xml")
    assert found(ix, tp, tmpl.format(h="loadMetrics"), "owl-handler") == [4]
    assert found(ix, tp, tmpl.format(h="() => this.reload()"), "owl-handler") == [4]       # no such method
    assert found(ix, tp, tmpl.format(h="this.missing"), "owl-handler") == [4]
    for good in ("() => this.loadMetrics()", "this.loadMetrics", "(ev) => this.openReview(ev.target.id)"):
        assert found(ix, tp, tmpl.format(h=good), "owl-handler") == [], good
    assert found(ix, tp, tmpl.format(h="loadMetrics"), "owl-handler", v=19) == []          # Owl 2: ctx is the component
    assert found(ix, tp, tmpl.format(h="reload"), "owl-handler", v=19) == [4]
    other = tmpl.replace("x_mod.Dash", "x_mod.Other")                                  # no component renders it
    assert found(ix, tp, other.format(h="loadMetrics"), "owl-handler") == []

    # 7. active-shown: the module's own model; quiet when invisible, and on another model's view
    act = btn.replace('<header><button name="{m}" type="object" string="Go"/></header>', '<sheet><field name="active"{a}/></sheet>')
    assert found(ix, xp, act.format(a=""), "active-shown") == [6]
    assert found(ix, xp, act.format(a=' invisible="1"'), "active-shown") == []
    # core shapes (account_tax_views.xml, account_journal_views.xml 20): an on / off toggle, a column hidden by default
    assert found(ix, xp, act.format(a=' widget="boolean_toggle"'), "active-shown") == []
    assert found(ix, xp, act.format(a=' optional="hide"'), "active-shown") == []
    assert found(ix, xp, act.format(a="").replace("x.review", "res.partner"), "active-shown") == []

    # 8. app-icon-file: a web_icon / settings logo naming a missing file; quiet when it exists (own or core module)
    menu = '<odoo>\n<menuitem id="m" name="X" web_icon="{i}"/>\n</odoo>\n'
    mp = os.path.join(MOD, "views/menus.xml")
    assert found(ix, mp, menu.format(i="x_mod,static/description/icon.png"), "app-icon-file") == [2]
    assert found(ix, mp, menu.format(i="stock,static/description/icon.png"), "app-icon-file") == []
    assert found(ix, mp, menu.format(i="fa-truck,#fff,#000"), "app-icon-file") == []      # a built icon
    # one missing icon.png named by the settings app and a menu's web_icon: said once, on the menu
    app, ap = '<odoo>\n<form>\n<app string="X" name="x_mod"/>\n</form>\n</odoo>\n', os.path.join(MOD, "views/settings.xml")
    assert found(ix, ap, app, "app-icon-file") == [3]
    write("/", mp, menu.format(i="x_mod,static/description/icon.png"))
    assert found(ix, ap, app, "app-icon-file") == []
    os.remove(ap)
    write(src, "addons/x_mod/static/description/icon.png", "png")
    assert found(ix, mp, menu.format(i="x_mod,static/description/icon.png"), "app-icon-file") == []
    sett = '<odoo>\n<form>\n<app string="X" name="x_mod" logo="{l}"/>\n</form>\n</odoo>\n'
    sp = os.path.join(MOD, "views/settings.xml")
    assert found(ix, sp, sett.format(l="/x_mod/static/description/logo.png"), "app-icon-file") == [3]
    assert found(ix, sp, sett.format(l="/x_mod/static/description/icon.png"), "app-icon-file") == []
    os.remove(sp)
    # app-icon-none: application True, a root menu and no web_icon (WARN); quiet with no
    # root menu of its own (sale_management, website_sale extend another app's menu)
    man = os.path.join(MOD, "__manifest__.py")
    write("/", mp, '<odoo>\n<menuitem id="m" name="X"/>\n<menuitem id="s" name="S" parent="m"/>\n</odoo>\n')
    assert found(ix, man, "{'name': 'x_mod', 'depends': ['stock'], 'application': True}\n", "app-icon-none") == [1]
    os.remove(mp)
    assert found(ix, man, "{'name': 'x_mod', 'depends': ['stock'], 'application': True}\n", "app-icon-none") == []
    write("/", mp, menu.format(i="x_mod,static/description/icon.png"))
    assert found(ix, man, "{'name': 'x_mod', 'depends': ['stock'], 'application': True}\n", "app-icon-none") == []
    assert found(ix, man, "{'name': 'x_mod', 'depends': ['stock']}\n", "app-icon-none") == []

    # 9. cron-batch: a job that takes search(limit=batch) and never reports progress; quiet with _commit_progress,
    # and with limit=1 (one record looked up)
    write(src, "addons/x_mod/data/cron.xml", '<odoo><record id="c" model="ir.cron"><field name="model_id" '
          'ref="model_x_review"/><field name="code">model._cron_evaluate()</field></record></odoo>')
    job = ("from odoo import models\nclass R(models.Model):\n    _inherit = 'x.review'\n"
           "    def _cron_evaluate(self, batch_size=100):\n        recs = self.search([], limit={lim})\n"
           "        for r in recs:\n            r.write({{}})\n{tail}")
    jobp = os.path.join(MOD, "models/review_cron.py")
    assert found(ix, jobp, job.format(lim="batch_size", tail=""), "cron-batch") == [4]
    done = "        self.env['ir.cron']._commit_progress(len(recs), remaining=0)\n"
    assert found(ix, jobp, job.format(lim="batch_size", tail=done), "cron-batch") == []
    assert found(ix, jobp, job.format(lim="1", tail=""), "cron-batch") == []
    assert found(ix, jobp, job.format(lim="None", tail=""), "cron-batch") == []
    again = "        self.env.ref('x_mod.c')._trigger()\n"                         # core's way: run me again
    assert found(ix, jobp, job.format(lim="batch_size", tail=again), "cron-batch") == []

# a state change from the browser: the model's method, not orm.write; a note written from JS is fine
js = ["await this.orm.write('x.ticket', ids, {", "    stage: 'done',", "});", "await this.orm.write('x.ticket', ids, {note: 'a'});"]
assert [f[0] for f in verify_orm_ui.check_js_state_write(js, {1, 2, 3, 4})] == [1]
# the 'broadcast' channel reaches portal users and visitors: a group's channel on 18+, an ir.websocket channel on 17
bus = ["        self.env['bus.bus']._sendone('broadcast', 'x/new', {})", "        group._bus_send('x/new', {})"]
assert [f[0] for f in verify_orm_ui.check_bus_broadcast(20, bus, {1, 2})] == [1]
assert "ir.websocket" in verify_orm_ui.check_bus_broadcast(17, bus, {1})[0][3]
# useService("bus_service") blanks the whole web client on 17 only (async: true there)
use = ['        useService("bus_service").subscribe("x/count", () => {});', "        this.env.services.bus_service.subscribe('x', f);"]
assert [f[0] for f in verify_orm_ui.check_bus_use_service(17, use, {1, 2})] == [1]
assert verify_orm_ui.check_bus_use_service(18, use, {1, 2}) == []

# view records the install refuses: groups on an inherited view record; a date filter period the version does not know
rec = ['<record id="v" model="ir.ui.view">', '<field name="inherit_id" ref="hr.view_employee_filter"/>',
       '<field name="group_ids" eval="[(4, ref(\'base.group_user\'))]"/>', '<field name="arch" type="xml">',
       '<form><field name="groups_id"/></form>', '</field>', '</record>']
assert [f[:3] for f in verify_orm_ui.check_view_install(19, rec, set(range(1, 8)))] == [(3, "ERROR", "view-groups")]
assert verify_orm_ui.check_view_install(19, rec[:2] + rec[3:], set(range(1, 7))) == []     # groups only inside the arch
flt = ['<filter name="d" date="create_date" default_period="this_month"/>']
assert [f[2] for f in verify_orm_ui.check_view_install(19, flt, {1})] == ["filter-period"]
assert verify_orm_ui.check_view_install(20, flt, {1}) == []                               # 20 knows this_month
assert verify_orm_ui.check_view_install(19, ['<filter name="d" date="create_date" default_period="month-1"/>'], {1}) == []

# a compute method that turns (date - today).days into 'Yesterday' / 'In N days': core's date widget does it
rel = ["    def _compute_deadline_label(self):", "        for t in self:", "            days = (t.deadline - today).days",
       "            t.label = _('Yesterday') if days == -1 else _('In %s days', days)", "", "    def other(self):", "        pass"]
r = verify_orm_ui.check_relative_date(20, rel, set(range(1, 8)))
assert [f[:3] for f in r] == [(1, "WARN", "relative-date")] and 'widget="relative_date"' in r[0][3], r
assert 'widget="remaining_days"' in verify_orm_ui.check_relative_date(18, rel, {3})[0][3]
assert verify_orm_ui.check_relative_date(20, ["    def _compute_x(self):", "        self.x = _('Yesterday')"], {1, 2}) == []
# the selected ids come as a Promise: without await the server gets no ids (a Mark as Done that marked nothing)
ids = ["        const resIds = this.getSelectedResIds();", "        const ids = await this.model.root.getResIds(true);",
       "        return this.model.root.getResIds(true);", "        const r = getResIds(resId);"]
assert [f[0] for f in verify_orm_ui.check_resids_await(ids, {1, 2, 3, 4})] == [1]
# a manifest line naming a file the module does not have stops the install; a commented-out line is no entry
with tempfile.TemporaryDirectory() as md:
    os.makedirs(os.path.join(md, "views"))
    open(os.path.join(md, "views", "a.xml"), "w").write("<odoo/>")
    man = ["{'name': 'x', 'data': [", "    'views/a.xml',", "    'security/ir.access.csv',", "    # 'data/gone.xml',", "]}"]
    assert [f[0] for f in verify_orm_ui.check_manifest_files(man, set(range(1, 6)), md, {})] == [3]
# a top-bar item's button the browser draws a grey box around (20-U-C2 of UI round 12): no styling class, not a
# Dropdown toggler, no rule of the module's own stylesheet; quiet on core's own forms of the same thing
with tempfile.TemporaryDirectory() as md:
    js = ('import { Component } from "@odoo/owl";\nimport { registry } from "@web/core/registry";\n'
          'export class Tray extends Component {\n    static template = "m.Tray";\n    onClick() {}\n}\n'
          'registry.category("systray").add("m.tray", { Component: Tray });\n')
    write(md, "static/src/tray.js", js)

    def tray(body, scss=None):
        if scss is not None:
            write(md, "static/src/tray.scss", scss)
        verify_orm_ui._components_on_disk.cache_clear()
        L = ['<templates>', '    <t t-name="m.Tray">', *body, '    </t>', '</templates>']
        return [f[0] for f in verify_orm_ui.check_systray_button(L, set(range(1, len(L) + 1)), md, {})]
    assert tray(['        <button class="o_m_tray" t-on-click="this.onClick">x</button>']) == [3]
    assert tray(['        <button t-on-click="this.onClick">x</button>']) == [3]
    assert tray(['        <button class="o_m_tray o_nav_entry" t-on-click="this.onClick">x</button>']) == []
    assert tray(['        <button class="btn btn-link" t-on-click="this.onClick">x</button>']) == []
    assert tray(['        <Dropdown>', '            <button>x</button>', '            <t t-set-slot="content">y</t>', '        </Dropdown>']) == []
    assert tray(['        <button class="o_m_tray">x</button>'], scss=".o_m_tray { background: none; border: 0; }") == []
    os.remove(os.path.join(md, "static/src/tray.js"))         # not a top-bar item: no finding
    verify_orm_ui._components_on_disk.cache_clear()
    assert tray(['        <button class="o_m_tray">x</button>'], scss="") == []
print("ok")

# portal-author: quiet once the call carries the fix the message gives (.with_context(mail_notify_author=True)); two
# builds applied it and were told again
from odoo_agent import verify_lint  # noqa: E402
src20 = os.path.expanduser("~/workspace/odoo20")
if os.path.isdir(src20):
    with tempfile.TemporaryDirectory() as md:
        write(md, "__manifest__.py", "{'name': 'claims'}")
        write(md, "models/claim.py", "from odoo import models\nclass Claim(models.Model):\n    _name = 'x.claim'\n"
              "    def create(self, vals):\n        recs = super().create(vals)\n"
              "        recs.message_post_with_source('x.tmpl')\n        return recs\n")
        route = ("from odoo import http\nfrom odoo.http import request\nclass P(http.Controller):\n"
                 "    @http.route('/my/claims/new', auth='user')\n    def new(self, **kw):\n"
                 "        return request.env['x.claim'].sudo()%s.create({'name': 'a'})\n")

        def author(chain):
            L = (route % chain).splitlines()
            ix = type("Ix", (), {"src": src20})()
            return [f[0] for f in verify_lint.check_portal_author(ix, os.path.join(md, "controllers/portal.py"), L,
                                                                  set(range(1, len(L) + 1)), md, {})]
        assert author("") == [6], author("")
        assert author(".with_context(mail_notify_author=True)") == [], author(".with_context(mail_notify_author=True)")
    print("ok: portal-author fix")
