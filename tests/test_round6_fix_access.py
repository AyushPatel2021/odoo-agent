"""Run: python3 tests/test_round6_fix_access.py  (round 6, access / security / access-group: shapes Odoo's own code
uses on purpose stay quiet, the real mistake still fires)."""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify, verify_access, verify_rights  # noqa: E402


def write(root, files):
    for rel, text in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(text)


MODEL = "from odoo import fields, models\n\n\nclass L(models.Model):\n    _name = 'm.log'\n    x = fields.Char()\n"
MANIFEST = "{'name': 'M', 'depends': ['base'], 'data': ['ir.model.access.csv']}\n"

# access: a test module has no real users; an access file at the module root counts
with tempfile.TemporaryDirectory() as d:
    write(d, {"test_m/__manifest__.py": MANIFEST, "m/__manifest__.py": MANIFEST,
              "r/__manifest__.py": MANIFEST, "r/ir.model.access.csv": "id,name,model_id:id\na,a,model_m_root\n"})
    verify._acl_everywhere.cache_clear()
    acc = lambda mod, src: verify._new_model_access(src.split("\n"), set(range(1, 9)), os.path.join(d, mod), {})  # noqa: E731
    assert acc("test_m", MODEL) == [], "test module (test_read_group)"
    assert acc("r", MODEL.replace("m.log", "m.root")) == [], "rows at the module root (test_convert)"
    assert acc("m", MODEL), "a real module with no rows still warns"
print("ok: access: test modules, access file at the module root")

# security (20 ir.access.csv)
HEAD = "id,name,model_id,group_id/id,operation,domain"
WRITES = MODEL.replace("    x = fields.Char()\n", "    x = fields.Char()\n\n    def done(self):\n        self.write({'x': 1})\n")


def sec(files, rows, text="never update", mod="m"):
    with tempfile.TemporaryDirectory() as d:
        write(d, {f"{mod}/__manifest__.py": MANIFEST, **{f"{mod}/{k}": v for k, v in files.items()}})
        m = os.path.join(d, mod)
        return [f for f in verify_access.check_security_rows(None, os.path.join(m, "security/ir.access.csv"),
                                                              [HEAD] + rows, set(range(1, 20)), m, {}) if text in f[3]]


CR = ["a,a,m.log,m.group_user,cr,"]
assert sec({"models/l.py": WRITES}, CR), "cr + a write with the user's rights still warns"
# sign 20: 'c' on every template + 'rud' on the authorized ones: the group's rights add up over the rows
assert sec({"models/l.py": WRITES}, CR + ["b,b,m.log,m.group_user,u,[('user_id', '=', user.id)]"]) == []
# web_studio 20 studio.approval.entry: no group may update it, the module never writes it, the form is edit="0"
FORM = ('<odoo><record id="v" model="ir.ui.view"><field name="model">m.log</field><field name="arch" type="xml">'
        '<form edit="0"><field name="x"/></form></field></record></odoo>\n')
assert sec({"models/l.py": MODEL, "views/v.xml": FORM}, CR) == [], "append-only log"
assert sec({"models/l.py": MODEL, "views/v.xml": FORM.replace(' edit="0"', "")}, CR), "an editable form still warns"
assert sec({"models/l.py": WRITES, "views/v.xml": FORM}, CR), "a write in the module still warns"
assert sec({"models/l.py": MODEL}, CR, mod="test_m") == [], "test module"

# documents 20: a groupless row with a domain restricts the portal too
OWNED = MODEL.replace("x = fields.Char()", "partner_id = fields.Many2one('res.partner')")
PORTAL = ["p,p,m.log,base.group_portal,cru,"]
assert sec({"models/l.py": OWNED}, PORTAL, "customer"), "portal row without domain still warns"
assert sec({"models/l.py": OWNED}, PORTAL + ["g,g,m.log,,ru,[('create_uid', '=', user.id)]"], "customer") == []

# room.booking 20: company_id related to the parent: the company rule lives on the parent
CO = MODEL.replace("x = fields.Char()", "company_id = fields.Many2one('res.company')")
assert sec({"models/l.py": CO}, ["a,a,m.log,m.group_user,crud,"], "company rule"), "a stored company still warns"
assert sec({"models/l.py": CO.replace("'res.company')", "related='room_id.company_id')")},
           ["a,a,m.log,m.group_user,crud,"], "company rule") == []
print("ok: security: rows add up, append-only logs, global portal rows, related company")

# res.groups implied_by_ids (19+): the reverse of implied_ids
with tempfile.TemporaryDirectory() as d:
    write(d, {"base/security/g.xml": '<odoo><record model="res.groups" id="group_everyone"><field name="implied_by_ids" '
                                    "eval=\"[Command.link(ref('base.group_user'))]\"/></record></odoo>\n"})
    implied, _r = verify_rights._security([("base", os.path.join(d, "base/security/g.xml"))])
    assert implied == {"base.group_user": {"base.group_everyone"}}, implied
print("ok: implied_by_ids")


# access-group: internal users hold base.group_user's rights; read-only viewers of a record they cannot write
class Ix:
    def __init__(self, src):
        self.src, self.depends = src, {}

    def q(self, sql, args=()):
        return [("m.doc",), ("m.other",), ("ir.attachment",)] if "from classes" in sql else []


PY = ("from odoo import fields, models\n\n\nclass D(models.Model):\n    _name = 'm.doc'\n    x = fields.Char()\n\n"
      "    def attach(self):\n        self.env['ir.attachment'].create({})\n\n"
      "    def make(self):\n        self.env['m.other'].create({})\n\n"
      "    def confirm(self):\n        self.write({'x': 1})\n        self.env['m.other'].create({})\n")
VIEW = ('<odoo>\n<record id="v" model="ir.ui.view">\n<field name="model">m.doc</field>\n<field name="arch" type="xml">\n'
        '<form>\n<button name="attach" type="object"/>\n<button name="make" type="object"/>\n'
        '<button name="confirm" type="object"/>\n</form>\n</field>\n</record>\n</odoo>')
with tempfile.TemporaryDirectory() as d:
    write(d, {"odoo/addons/base/security/ir.access.csv": HEAD + "\na,a,ir.attachment,base.group_user,crud,\n",
              "odoo/addons/base/__manifest__.py": "{'name': 'base'}\n",
              "repo/m/__manifest__.py": "{'name': 'M', 'depends': ['base']}\n", "repo/m/models/d.py": PY,
              "repo/m/security/ir.access.csv": HEAD + "\nc,c,m.doc,m.group_clerk,cru,\nv,v,m.doc,m.group_viewer,r,\n"
                                               "k,k,m.doc,m.group_maker,cr,\n"
                                               "o,o,m.other,m.group_boss,crud,\n"})
    m, lines = os.path.join(d, "repo/m"), VIEW.split("\n")
    got = {(f[0], f[3].split(" can see")[0].split("but ")[-1]) for f in
           verify_rights.check_button_groups(Ix(d), os.path.join(m, "views/v.xml"), lines, set(range(1, 20)), m, {})}
    # attach (line 6): every internal user may create attachments; the viewer ('r' only) is never blocked; make (7):
    # clerk and maker blocked; confirm (8) writes m.doc, which the maker may not: its own write fails first
    assert got == {(7, "m.group_clerk, m.group_maker"), (8, "m.group_clerk")}, got
print("ok: access-group: base.group_user rights, read-only viewers")

# access: a base only its copies use (l10n_es_reports 20: mod111 wizard = _name + _inherit of the modelos wizard)
COPY = ("class B(models.TransientModel):\n    _name = 'm.base'\n    x = fields.Char()\n\n\n"
        "class C(models.TransientModel):\n    _name = 'm.copy'\n    _inherit = 'm.base'\n    y = fields.Char()\n")
with tempfile.TemporaryDirectory() as d:
    write(d, {"m/__manifest__.py": MANIFEST, "m/security/ir.access.csv": HEAD + "\na,a,m.copy,base.group_user,cru,\n"})
    verify._acl_everywhere.cache_clear()
    m = os.path.join(d, "m")
    assert verify._new_model_access(COPY.split("\n"), set(range(1, 12)), m, {}) == []
    write(d, {"m/views/v.xml": '<odoo><record id="a" model="ir.actions.act_window"><field name="res_model">m.base</field>'
                               '</record></odoo>\n'})
    assert verify._new_model_access(COPY.split("\n"), set(range(1, 12)), m, {}), "an action opens the base: rows needed"
print("ok: access: a base only its copies use")
