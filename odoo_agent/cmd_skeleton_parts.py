"""Parts of `odoo-agent skeleton` (cmd_skeleton.py): the cancel wizard view and the PDF report, and
`--portal`: customer pages for the skeleton's document, modelled on helpdesk /
sale: a counted My Account card, a list with search bar, sorting, table and pager, a record page with the access
check, sidebar and message thread, breadcrumbs, the portal user's read access limited to their own records, and
HttpCase tests as the owning customer and as another one. Version differences read from the checkout: the card is
a portal.entry record (20) or a portal_my_home template (17 to 19), the counter hook, the access check name."""
import os
import re


def _read(src, *parts):
    try:
        return open(os.path.join(src, *parts), encoding="utf-8", errors="ignore").read()
    except OSError:
        return ""


OWN = "[('partner_id', 'child_of', [user.commercial_partner_id.id])]"


def portal_files(src, module, model, ref, cls, title, tr, path=None):
    """(files, data entries, access rows): what --portal adds to the skeleton. `path`: the user's own portal URL
    ('/my/loans'), else /my/<module-with-dashes>."""
    path = re.sub(r"^/?(my/)?", "", (path or "").strip().rstrip("/")) or module.replace("_", "-")
    entry = os.path.isfile(os.path.join(src, "addons", "portal", "models", "portal_entry.py"))
    has_access = "def has_access(" in _read(src, "odoo", "orm", "models.py") + _read(src, "odoo", "models.py")
    can_read = f"Model.has_access('read')" if has_access else "Model.check_access_rights('read', raise_exception=False)"
    rtr = "request.env._" if tr != "_" else "_"
    if entry:
        counter = (f"    def _prepare_portal_counter_values(self, counter):\n"
                   f"        if counter == '{ref}_count':\n"
                   f"            return '{model}', [], 'read'\n"
                   f"        return super()._prepare_portal_counter_values(counter)\n")
    else:
        counter = (f"    def _prepare_home_portal_values(self, counters):\n"
                   f"        values = super()._prepare_home_portal_values(counters)\n"
                   f"        if '{ref}_count' in counters:\n"
                   f"            Model = request.env['{model}']\n"
                   f"            values['{ref}_count'] = Model.search_count([]) if {can_read} else 0\n"
                   f"        return values\n")
    controller = f'''from odoo import {"_, " if rtr == "_" else ""}http
from odoo.exceptions import AccessError, MissingError
from odoo.http import request

from odoo.addons.portal.controllers.portal import CustomerPortal, pager as portal_pager


class {cls}Portal(CustomerPortal):

{counter}
    @http.route(['/my/{path}', '/my/{path}/page/<int:page>'], type='http', auth='user', website=True)
    def portal_my_{ref}_list(self, page=1, sortby='date', search=None, search_in='name', **kw):
        Model = request.env['{model}']
        searchbar_sortings = {{
            'date': {{'label': {rtr}('Newest'), 'order': 'create_date desc, id desc'}},
            'name': {{'label': {rtr}('Name'), 'order': 'name'}},
        }}
        searchbar_inputs = {{'name': {{'input': 'name', 'label': {rtr}('Search in Name'), 'sequence': 1}}}}
        sortby = sortby if sortby in searchbar_sortings else 'date'
        # the customer's own records (like sale), and nothing for users without read access (no 403 for employees)
        domain = [('partner_id', 'child_of', [request.env.user.partner_id.commercial_partner_id.id])]
        domain += [('name', 'ilike', search)] if search and search_in == 'name' else []
        can_read = {can_read}
        pager = portal_pager(url='/my/{path}', url_args={{'sortby': sortby, 'search': search, 'search_in': search_in}},
                             total=Model.search_count(domain) if can_read else 0, page=page, step=self._items_per_page)
        records = Model.search(domain, order=searchbar_sortings[sortby]['order'], limit=self._items_per_page,
                               offset=pager['offset']) if can_read else Model
        request.session['my_{ref}_history'] = records.ids[:100]
        values = self._prepare_portal_layout_values()
        values.update({{
            'records': records, 'page_name': '{ref}', 'pager': pager, 'default_url': '/my/{path}',
            'searchbar_sortings': searchbar_sortings, 'sortby': sortby,
            'searchbar_inputs': searchbar_inputs, 'search_in': search_in, 'search': search,
        }})
        return request.render('{module}.portal_my_{ref}_list', values)

    @http.route(['/my/{path}/<int:record_id>'], type='http', auth='public', website=True)
    def portal_my_{ref}(self, record_id, access_token=None, **kw):
        try:
            record_sudo = self._document_check_access('{model}', record_id, access_token)
        except (AccessError, MissingError):
            return request.redirect('/my')
        values = self._get_page_view_values(record_sudo, access_token, {{'page_name': '{ref}', 'record': record_sudo}},
                                            'my_{ref}_history', False, **kw)
        return request.render('{module}.portal_my_{ref}', values)
'''
    # every core card has a picture (20: portal_entry_data.xml); a core one until the module ships its own
    image = '\n        <field name="image" type="bytes" file="web/static/img/folder.svg"/>' \
        if os.path.isfile(os.path.join(src, "addons", "web", "static", "img", "folder.svg")) else ""
    card = (f'''    <record id="portal_{ref}_entry" model="portal.entry">
        <field name="name">{title}</field>
        <field name="description">Follow your {title.lower()}</field>
        <field name="url">/my/{path}</field>{image}
        <field name="placeholder_count">{ref}_count</field>
        <field name="sequence">50</field>
    </record>
''' if entry else f'''    <template id="portal_my_home_{ref}" name="{title}" customize_show="True" inherit_id="portal.portal_my_home" priority="50">
        <xpath expr="//div[hasclass('o_portal_docs')]" position="inside">
            <t t-call="portal.portal_docs_entry">
                <t t-set="title">{title}</t>
                <t t-set="text">Follow your {title.lower()}</t>
                <t t-set="url" t-value="'/my/{path}'"/>
                <t t-set="placeholder_count" t-value="'{ref}_count'"/>
            </t>
        </xpath>
    </template>
''')
    # 20 ignores a t-set inside a t-call body (checked on a real 20 database): values go as attributes there;
    # 17 to 19 still read the body's t-sets (19 as deprecated)
    side_title = '<h2 class="mb-0"><span t-field="record.name"/></h2>'
    side_entries = ('''<div class="d-flex flex-column gap-2 mt-3">
                            <div><small class="text-muted">Status</small><div><span t-field="record.state"/></div></div>
                            <div t-if="record.user_id"><small class="text-muted">Responsible</small><div><span t-field="record.user_id"/></div></div>
                        </div>''')
    if entry:
        list_head = (f'''<t t-call="portal.portal_layout" breadcrumbs_searchbar="True">
            <t t-call="portal.portal_searchbar" breadcrumbs_searchbar="True" title.translate="{title}"/>''')
        sidebar = (f'''<t t-set="sidebar_title">{side_title}</t>
                <t t-set="sidebar_entries">
                        {side_entries}
                </t>
                <t t-call="portal.portal_record_sidebar" classes.f="col-lg-4 col-xxl-3 d-print-none"
                   title="sidebar_title" entries="sidebar_entries"/>''')
    else:
        list_head = (f'''<t t-call="portal.portal_layout">
            <t t-set="breadcrumbs_searchbar" t-value="True"/>
            <t t-call="portal.portal_searchbar">
                <t t-set="title">{title}</t>
            </t>''')
        sidebar = (f'''<t t-call="portal.portal_record_sidebar">
                    <t t-set="classes" t-value="'col-lg-4 col-xxl-3 d-print-none'"/>
                    <t t-set="title">
                        {side_title}
                    </t>
                    <t t-set="entries">
                        {side_entries}
                    </t>
                </t>''')
    templates = f'''<?xml version="1.0" encoding="utf-8"?>
<odoo>
{card}
    <template id="portal_breadcrumbs_{ref}" name="{title} breadcrumbs" inherit_id="portal.portal_breadcrumbs" priority="50">
        <xpath expr="//ol[hasclass('o_portal_submenu')]" position="inside">
            <li t-if="page_name == '{ref}'" t-attf-class="breadcrumb-item #{{'active' if not record else ''}}">
                <a t-if="record" href="/my/{path}">{title}</a>
                <t t-else="">{title}</t>
            </li>
            <li t-if="page_name == '{ref}' and record" class="breadcrumb-item active text-truncate">
                <span t-field="record.name"/>
            </li>
        </xpath>
    </template>

    <template id="portal_my_{ref}_list" name="My {title}">
        {list_head}
            <div t-if="not records" class="alert alert-info" role="alert">There is nothing here yet.</div>
            <t t-if="records" t-call="portal.portal_table">
                <thead>
                    <tr class="active">
                        <th>Name</th>
                        <th class="text-end">Created on</th>
                        <th class="text-center">Status</th>
                    </tr>
                </thead>
                <tr t-foreach="records" t-as="rec">
                    <td><a t-att-href="rec.get_portal_url()"><span t-field="rec.name"/></a></td>
                    <td class="text-end"><span t-field="rec.create_date" t-options="{{'widget': 'date'}}"/></td>
                    <td class="text-center"><span class="badge rounded-pill text-bg-info" t-field="rec.state"/></td>
                </tr>
            </t>
        </t>
    </template>

    <template id="portal_my_{ref}" name="{title}">
        <t t-call="portal.portal_layout">
            <div class="row mt16">
                {sidebar}
                <div class="o_portal_content col-12 col-lg-8 col-xxl-9">
                    <div class="card">
                        <div class="card-header"><h4 class="mb-0"><span t-field="record.name"/></h4></div>
                        <div class="card-body">
                            <div class="row mb-2"><strong class="col-lg-3">Status</strong><span class="col-lg-9" t-field="record.state"/></div>
                            <div t-if="not is_html_empty(record.note)" t-field="record.note"/>
                        </div>
                    </div>
                    <div class="mt-4">
                        <h4>Communication history</h4>
                        <t t-call="portal.message_thread"/>
                    </div>
                </div>
            </div>
        </t>
    </template>
</odoo>
'''
    test = f'''from odoo.tests import HttpCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class Test{cls}Portal(HttpCase):

    def test_customer_pages(self):
        owner = new_test_user(self.env, login='portal_owner', groups='base.group_portal')
        other = new_test_user(self.env, login='portal_other', groups='base.group_portal')
        mine = self.env['{model}'].create({{'name': 'Mine', 'partner_id': owner.partner_id.id}})
        theirs = self.env['{model}'].create({{'name': 'Theirs', 'partner_id': other.partner_id.id}})
        self.authenticate('portal_owner', 'portal_owner')
        page = self.url_open('/my/{path}')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Mine', page.text)
        self.assertNotIn('Theirs', page.text)
        page = self.url_open(f'/my/{path}/{{mine.id}}')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Mine', page.text)
        self.assertIn('Responsible', page.text)                  # the sidebar got its entries
        page = self.url_open(f'/my/{path}/{{theirs.id}}')
        self.assertTrue(page.url.endswith('/my'), page.url)

    def test_employee_without_role(self):
        # an employee with no {title} group opens the customer list: an empty page, not a 403
        new_test_user(self.env, login='plain_employee', groups='base.group_user')
        self.authenticate('plain_employee', 'plain_employee')
        self.assertEqual(self.url_open('/my/{path}').status_code, 200)
'''
    files = {
        "controllers/__init__.py": "from . import portal\n",
        "controllers/portal.py": controller,
        f"views/{ref}_portal_templates.xml": templates,
        f"tests/test_{ref}_portal.py": test,
    }
    data = [f"views/{ref}_portal_templates.xml"]
    rows = [(f"access_{ref}_portal", f"{model} portal", model, "base.group_portal", "r", OWN)]
    return files, data, rows, path


def portal_rule_xml(model, ref):
    """Formats without rule rows (17 to 19): the portal user's own records as an ir.rule."""
    return f"""
    <record id="{ref}_portal_rule" model="ir.rule">
        <field name="name">{model}: portal users see their own</field>
        <field name="model_id" ref="model_{ref}"/>
        <field name="domain_force">{OWN}</field>
        <field name="groups" eval="[Command.link(ref('base.group_portal'))]"/>
    </record>
"""


def model_lines(path):
    """What the model gets: the portal mixin (access_url, access_token) and its URL."""
    return ("\n    def _compute_access_url(self):\n        super()._compute_access_url()\n"
            "        for record in self:\n"
            f"            record.access_url = f'/my/{path}/{{record.id}}'\n")


def wizard_xml(model, ref):
    return f"""<?xml version="1.0" encoding="utf-8"?>
<odoo>
    <record id="{ref}_cancel_view_form" model="ir.ui.view">
        <field name="name">{model}.cancel.form</field>
        <field name="model">{model}.cancel</field>
        <field name="arch" type="xml">
            <form>
                <group>
                    <field name="reason" placeholder="Why are these records cancelled?"/>
                </group>
                <footer>
                    <button name="action_cancel" type="object" string="Cancel Records" class="btn-primary" data-hotkey="q"/>
                    <button string="Discard" special="cancel" data-hotkey="x"/>
                </footer>
            </form>
        </field>
    </record>
</odoo>
"""


def report_xml(src, module, model, ref, title):
    # report_file is gone in 20 ('Invalid field'): only where this checkout still defines it
    rfile = f'\n        <field name="report_file">{module}.report_{ref}</field>' \
        if re.search(r"^    report_file = fields", _read(src, "odoo", "addons", "base", "models", "ir_actions_report.py"), re.M) else ""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<odoo>
    <record id="action_report_{ref}" model="ir.actions.report">
        <field name="name">{title}</field>
        <field name="model">{model}</field>
        <field name="report_type">qweb-pdf</field>
        <field name="report_name">{module}.report_{ref}</field>{rfile}
        <field name="print_report_name">'{title} - %s' % object.name</field>
        <field name="binding_model_id" ref="model_{ref}"/>
        <field name="binding_type">report</field>
    </record>

    <template id="report_{ref}">
        <t t-call="web.html_container">
            <t t-foreach="docs" t-as="o">
                <t t-call="web.external_layout">
                    <div class="page">
                        <h2 t-field="o.name"/>
                        <div class="row mt-4 mb-4">
                            <div class="col-6"><strong>Responsible:</strong> <span t-field="o.user_id"/></div>
                            <div class="col-6"><strong>Status:</strong> <span t-field="o.state"/></div>
                        </div>
                        <div t-field="o.note"/>
                    </div>
                </t>
            </t>
        </t>
    </template>
</odoo>
"""
