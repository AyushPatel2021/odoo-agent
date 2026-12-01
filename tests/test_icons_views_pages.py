"""Run: python3 tests/test_icons_views_pages.py
Checks app icons, backend views and customer pages like core (fake Odoo 20 checkout).
"""
import json
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "bin", "odoo-check")
sys.path.insert(0, os.path.join(HERE, ".."))


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


MODEL = '''from odoo import fields, models
class Claim(models.Model):
    _name = 'x.claim'
    _description = 'c'
    _inherit = ['mail.thread']
    name = fields.Char(help='n')
    state = fields.Selection([('a', 'A')], copy=False, tracking=True, help='s')
    user_id = fields.Many2one('res.users', help='u')
    amount = fields.Monetary(help='a')
'''
BAD_XML = '''<odoo>
<record id="v_list" model="ir.ui.view"><field name="model">x.claim</field><field name="arch" type="xml">
<list><field name="name"/><field name="state"/><field name="user_id"/><field name="amount"/></list></field></record>
<record id="v_form" model="ir.ui.view"><field name="model">x.claim</field><field name="arch" type="xml">
<form><header><button name="a" type="object" icon="fa-pencil"/></header><sheet><field name="name"/></sheet></form></field></record>
<record id="act" model="ir.actions.act_window"><field name="name">C</field><field name="res_model">x.claim</field></record>
<menuitem id="root" name="Claims"/>
<template id="my_claims"><t t-call="portal.portal_layout"><i class="oi" data-icon="no_such_icon"/></t></template>
</odoo>
'''
GOOD_XML = '''<odoo>
<record id="v_list" model="ir.ui.view"><field name="model">x.claim</field><field name="arch" type="xml">
<list><field name="name"/><field name="state" widget="badge"/><field name="user_id" widget="many2one_avatar_user"/>
<field name="amount" sum="Total"/></list></field></record>
<record id="v_form" model="ir.ui.view"><field name="model">x.claim</field><field name="arch" type="xml">
<form><header><button name="a" type="object" icon="edit"/></header><sheet><h1><field name="name"/></h1>
<group><group/><group/></group></sheet></form></field></record>
<record id="v_kanban" model="ir.ui.view"><field name="model">x.claim</field><field name="arch" type="xml"><kanban/></field></record>
<record id="v_search" model="ir.ui.view"><field name="model">x.claim</field><field name="arch" type="xml"><search/></field></record>
<record id="v_pivot" model="ir.ui.view"><field name="model">x.claim</field><field name="arch" type="xml"><pivot/></field></record>
<record id="act" model="ir.actions.act_window"><field name="name">C</field><field name="res_model">x.claim</field>
<field name="path">claims</field><field name="help" type="html"><p>x</p></field></record>
<menuitem id="root" name="Claims" web_icon="m,static/description/icon.png"/>
<template id="crumbs" inherit_id="portal.portal_breadcrumbs"/>
<template id="my_claims"><t t-call="portal.portal_layout"><t t-call="portal.portal_searchbar"/><t t-call="portal.portal_table"/>
<t t-call="portal.portal_record_sidebar"/><t t-call="portal.message_thread"/></t></template>
</odoo>
'''
CTRL = '''from odoo import http
class P(http.Controller):
    @http.route(['/my/claims', '/my/claims/page/<int:page>'], auth='user', website=True)
    def claims(self, page=1):
        return 1
    @http.route('/my/claims/<int:claim_id>', auth='user', website=True)
    def claim(self, claim_id):
        return 1
'''

with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "odoo/addons/base/models/res_users.py", "from odoo import fields, models\nclass U(models.Model):\n"
          "    _name = 'res.users'\n    name = fields.Char()\n")
    write(src, "addons/web/icons.py", "ICONS = frozendict({\n    'edit': {'has_fill': False},\n})\n")
    write(src, "addons/web/tooling/icons/odoo_ui_icons_config.json", json.dumps({"glyphs": [{"css": "odoo"}]}))
    write(src, "addons/sale_commission/__manifest__.py", "{'name': 'sale_commission'}")
    outs = {}
    for kind, xml in (("bad", BAD_XML), ("good", GOOD_XML)):
        proj = os.path.join(src, "project_20", kind)
        write(proj, "m/__manifest__.py", "{'name': 'm', 'depends': ['base'], 'data': ['views/v.xml']}\n")
        write(proj, "m/__init__.py", "from . import models, controllers\n")
        write(proj, "m/models/__init__.py", "from . import claim\n")
        write(proj, "m/models/claim.py", MODEL)
        write(proj, "m/controllers/__init__.py", "from . import portal\n")
        write(proj, "m/controllers/portal.py", CTRL + ("" if kind == "bad" else
              "    def _x(self):\n        return portal_pager(1), self._document_check_access('x.claim', 1)\n"))
        write(proj, "m/views/v.xml", xml)
        for c in (["init", "-q"], ["add", "-A"]):
            subprocess.run(["git", *c], cwd=proj, check=True)
        env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))
        outs[kind] = subprocess.run([sys.executable, TOOL], cwd=proj, env=env, capture_output=True, text=True).stdout
    b, g = outs["bad"], outs["good"]
    assert "ERROR [icon] fa-pencil" in b and "fa-pencil -> edit" in b, b
    assert "ERROR [icon] icon 'no_such_icon'" in b, b      # no glyph in either subset font: ERROR
    for part in ("a kanban view", "a search view", "pivot or graph", 'name="path"', "empty-state help",
                 'widget="badge"', "many2one_avatar_user", 'sum="Total"', "a title", "two-column groups"):
        assert part in b, (part, b)
    assert "app menu with no icon" in b, b
    for part in ("portal_searchbar", "portal_table", "a pager", "_document_check_access", "portal_record_sidebar",
                 "message_thread", "portal_breadcrumbs"):
        assert part in b, (part, b)
    assert "[icon]" not in g and "[core-views]" not in g and "[core-portal]" not in g, g

print("ok")
