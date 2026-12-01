"""Run: python3 tests/test_try_created_not_shown.py
try creates a record from each filtered menu with that menu's defaults and checks it shows in that menu's list: an
equipment created from an "Assets" list filtered on is_it_asset vanished on save (a user found it by hand, in two of
four builds of one module). Runs try for real on a copy of scratch19 (about a minute; skipped without it).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.expanduser("~/workspace/odoo19")
PY = os.path.expanduser("~/python3_venv/bin/python")
have_db = subprocess.run(["psql", "-lqt"], capture_output=True, text=True).stdout
if not os.path.isdir(os.path.join(SRC, "odoo")) or not os.path.exists(PY) or " scratch19 " not in have_db.replace("|", " "):
    print("skipped: no Odoo 19 checkout / python / scratch19")
    sys.exit(0)


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


ACT = '''    <record id="act_{0}" model="ir.actions.act_window">
        <field name="name">{1}</field><field name="res_model">x.shown.thing</field>
        <field name="view_mode">list,form</field><field name="domain">[('flag', '=', True)]</field>{2}
    </record>
    <menuitem id="menu_{0}" name="{1}" parent="menu_root" action="act_{0}"/>
'''
with tempfile.TemporaryDirectory() as d:
    proj = os.path.join(d, "proj")
    mod = os.path.join(proj, "x_shown")
    write(mod, "__manifest__.py", "{'name': 'X Shown', 'version': '19.0.1.0.0', 'depends': ['base'], 'license': 'LGPL-3', "
          "'data': ['security/ir.model.access.csv', 'views/views.xml']}\n")
    write(mod, "__init__.py", "from . import models\n")
    write(mod, "models/__init__.py", "from . import thing, gated\n")
    # a record try cannot make because the module refuses its required link on purpose: a note, not a problem
    write(mod, "models/gated.py", "from odoo import api, fields, models\nfrom odoo.exceptions import UserError\n\n\n"
          "class Gated(models.Model):\n    _name = 'x.shown.gated'\n    _description = 'Gated'\n\n"
          "    name = fields.Char(required=True, help='n')\n\n    @api.model_create_multi\n    def create(self, vals_list):\n"
          "        raise UserError('Gated records come from the approval flow only.')\n\n\n"
          "class Child(models.Model):\n    _name = 'x.shown.child'\n    _description = 'Child'\n\n"
          "    name = fields.Char(required=True, help='n')\n"
          "    gated_id = fields.Many2one('x.shown.gated', required=True, ondelete='cascade', help='g')\n")
    write(mod, "models/thing.py", "from odoo import fields, models\n\n\nclass Thing(models.Model):\n    _name = 'x.shown.thing'\n"
          "    _description = 'Thing'\n\n    name = fields.Char(required=True, help='n')\n    flag = fields.Boolean(help='f')\n")
    write(mod, "security/ir.model.access.csv", "id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink\n"
          "access_thing,thing,model_x_shown_thing,base.group_user,1,1,1,1\n"
          "access_gated,gated,model_x_shown_gated,base.group_user,1,1,1,1\n"
          "access_child,child,model_x_shown_child,base.group_user,1,1,1,1\n")
    write(mod, "views/views.xml", "<odoo>\n    <menuitem id=\"menu_root\" name=\"Things\"/>\n"
          + ACT.format("hidden", "Hidden Things", "")
          + ACT.format("shown", "Shown Things", "<field name=\"context\">{'default_flag': True}</field>")
          + ACT.replace("x.shown.thing", "x.shown.child").replace("<field name=\"domain\">[('flag', '=', True)]</field>", "")
          .format("child", "Children", "") + "</odoo>\n")
    cards = os.path.join(d, "cards")
    write(cards, "x-19.md", f"path: {proj}\nsource: {SRC}\nodoo: 19.0\naddons: odoo/addons,addons,{proj}\ndb: scratch19\n"
          f"python: {PY}\ntests: no\ntest_db: copy\n")
    env = dict(os.environ, ODOO_AGENT_CARDS=cards)
    r = subprocess.run([sys.executable, os.path.join(HERE, "..", "bin", "odoo-agent"), "try", "x_shown", "--budget", "600"],
                       cwd=proj, capture_output=True, text=True, env=env, timeout=900)
    out = r.stdout + r.stderr
    assert "created from the menu 'Hidden Things' does not show in it" in out, out[-3000:]
    assert "'Shown Things' does not show" not in out, out[-3000:]
    # a record the module refuses on purpose (its own message) is a note, not a problem to "make the create work"
    assert "note: no x.shown.gated record could be made: the module refused try's with its own message" in out, out[-3000:]
    assert not any(ln.lstrip()[:2].rstrip(".").isdigit() and "x.shown.gated" in ln for ln in out.splitlines()), out[-3000:]
print("ok")
