"""Run: python3 tests/test_access_rows.py
Checks access rows cancelled by an OR'ed open row, portal rows without a domain, group-restricted fields read by
buttons, and an admin in none of the module's groups (fake Odoo 20 checkout).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-check")


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "odoo/addons/base/models/res_partner.py", "from odoo import fields, models\nclass P(models.Model):\n"
          "    _name = 'res.partner'\n    name = fields.Char()\n")
    proj = os.path.join(src, "project_20", "repo")
    write(proj, "m/__manifest__.py", "{'name': 'm', 'depends': ['base'], 'data': ['security/groups.xml', "
          "'security/ir.access.csv', 'views/v.xml']}\n")
    write(proj, "m/__init__.py", "from . import models\n")
    write(proj, "m/models/__init__.py", "from . import c\n")
    write(proj, "m/models/c.py", (
        "from odoo import fields, models\nclass C(models.Model):\n    _name = 'm.call'\n    _description = 'c'\n"
        "    name = fields.Char(help='n')\n    token = fields.Char(groups='base.group_system', help='t')\n"
        "    def action_start(self):\n        return self.token\n"
        "    def action_safe(self):\n        return self.sudo().token\n"
        "    def action_deep(self):\n        return self._url()\n"
        "    def action_deep_safe(self):\n        rec = self.sudo()\n        return rec._url()\n"
        "    def _url(self):\n        return 'x?t=%s' % self.token\n"
        # core 20 shapes: a loop over a sudo-bound name (planning_planning.py 72), and another model's own field of the
        # same name without groups= (sign.request.access_token; sign.request.item's is base.group_system)
        "    def action_loop(self):\n        emps_sudo = self.sudo()\n        return [e.token for e in emps_sudo]\n"
        "    def action_loop2(self):\n        for rec in self.sudo():\n            rec.token\n"
        "class R(models.Model):\n    _name = 'm.req'\n    _description = 'r'\n    token = fields.Char(help='t')\n"
        "    def action_req(self):\n        return self.token\n"
        "    def action_req_other(self):\n        return self.env['m.call'].browse(1).token\n"
        "class S(models.TransientModel):\n    _inherit = 'res.config.settings'\n"
        "    group_feat = fields.Boolean(implied_group='m.group_feat', help='f')\n"))
    write(proj, "m/security/groups.xml", (
        '<odoo>\n<record id="group_sales" model="res.groups"><field name="name">S</field>\n'
        '<field name="implied_ids" eval="[Command.link(ref(\'base.group_user\'))]"/></record>\n</odoo>\n'))
    write(proj, "m/security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
          "a,a,m.call,base.group_user,r,\n"
          "b,b,m.call,m.group_sales,r,\"[('create_uid', '=', user.id)]\"\n"
          "c,c,m.call,base.group_system,r,\"[(1, '=', 1)]\"\n"
          "d,d,res.partner,base.group_portal,r,\n"
          "e,e,m.req,base.group_user,r,\n")
    write(proj, "m/views/v.xml", (
        '<odoo><record id="f" model="ir.ui.view"><field name="model">m.call</field><field name="arch" type="xml">\n'
        '<form><header><button name="action_start" type="object" string="Go"/>\n'
        '<button name="action_safe" type="object" string="Safe"/>\n'
        '<button name="action_loop" type="object" string="L"/><button name="action_loop2" type="object" string="L2"/><button name="action_req" type="object" string="R"/>'
        '<button name="action_req_other" type="object" string="RO"/>'
        '<button name="action_deep" type="object" string="Deep"/><button name="action_deep_safe" type="object" string="DS"/>'
        '\n<button name="action_admin" type="object" string="Adm" groups="base.group_system"/>'
        # core shapes (crm_lead_views.xml, stock product_views.xml 20): 'internal only', and a settings feature group
        '<button name="action_int" type="object" string="I" groups="base.group_user"/>'
        '<button name="action_feat" type="object" string="F" groups="m.group_feat"/>'
        '</header></form>\n</field></record>\n'
        # a button calls the method of its view's model (m.req's buttons in m.req's form)
        '<record id="f2" model="ir.ui.view"><field name="model">m.req</field><field name="arch" type="xml"><form><header>'
        '<button name="action_req" type="object" string="R"/><button name="action_req_other" type="object" string="RO"/>'
        '</header></form></field></record>\n'
        '<record id="act" model="ir.actions.act_window"><field name="name">C</field><field name="res_model">m.call</field></record>\n'
        '<menuitem id="menu_c" name="Calls" action="act" groups="group_sales"/>\n</odoo>\n'))
    for c in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *c], cwd=proj, check=True)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))
    out = subprocess.run([sys.executable, TOOL], cwd=proj, env=env, capture_output=True, text=True).stdout
    assert "ir.access.csv:3: ERROR [access-or] this row limits m.group_sales" in out, out      # base.group_user row is open
    assert "ir.access.csv:4: ERROR [access-or]" not in out, out                                 # [(1, '=', 1)]: no limit
    assert "ir.access.csv:5: WARN [access-portal]" in out, out
    assert "c.py:8: ERROR [groups-field] action_start reads token" in out, out
    assert "c.py:10: ERROR [groups-field]" not in out, out                                                           # read with sudo()
    assert "c.py:17: ERROR [groups-field] action_deep reaches _url()" in out, out      # at the helper's own read
    assert "c.py:13: ERROR [groups-field]" not in out, out                             # the helper runs on a sudo record
    assert "action_loop reads token" not in out and "action_req reads token" not in out, out
    assert "action_loop2 reads token" not in out, out                                 # for rec in self.sudo()
    assert "action_req_other reads token" in out, out                                  # m.call's token from m.req: real
    assert "groups.xml:2: WARN [admin-groups]" in out, out
    assert "[button-menu] action_admin" not in out, out    # an admin who is also a salesperson reaches it
    assert "[button-menu] action_start" not in out, out                               # no groups on the button
    assert "[button-menu] action_int" not in out and "[button-menu] action_feat" not in out, out

# access-group / button-menu (stock_picking_views.xml, stock_move_line_views.xml 20): groups="base.group_user" or a
# settings feature group only filter; a role group is an audience
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_rights  # noqa: E402
stub = type("Ix", (), {"q": lambda self, sql, *a: [("group_lot = fields.Boolean(implied_group='stock.group_lot')",)]})()
assert verify_rights._filter_only(stub, {"base.group_user"}) and verify_rights._filter_only(stub, {"stock.group_lot"})
assert not verify_rights._filter_only(stub, {"stock.group_lot", "m.group_sales"}) and not verify_rights._filter_only(stub, set())
print("ok")
