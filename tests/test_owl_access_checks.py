"""Run: python3 tests/test_owl_access_checks.py
Checks owl-props, access-group, regen-sequence, action-path, search-unstored, app-icon / app-page, statusbar /
smart-button, and the starter module (fake Odoo 20 and 19 checkouts, then real ones).
"""
import ast
import hashlib
import glob
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "bin", "odoo-check")
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import cmd_skeleton, version_facts  # noqa: E402

ICON = b"\x89PNG\r\n\x1a\n core icon bytes"


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "wb" if isinstance(body, bytes) else "w").write(body)


def checkout(src, v):
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", f"version_info = ({v}, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "odoo/addons/base/models/res_partner.py", "from odoo import fields, models\nclass P(models.Model):\n"
          "    _name = 'res.partner'\n    name = fields.Char()\n")
    write(src, "odoo/addons/base/models/ir_actions.py", "from odoo import fields, models\nclass A(models.Model):\n"
          "    _name = 'ir.actions.actions'\n    path = fields.Char()\n")
    stored = ", store=True" if v < 20 else ", search='_search_complete_name'"
    write(src, "addons/product/__manifest__.py", "{'name': 'product', 'depends': ['base']}")
    write(src, "addons/product/models/product_category.py", "from odoo import fields, models\nclass C(models.Model):\n"
          "    _name = 'product.category'\n    name = fields.Char()\n"
          f"    complete_name = fields.Char(compute='_compute_complete_name'{stored})\n")
    write(src, "addons/core_app/__manifest__.py", "{'name': 'core_app', 'depends': ['base'], 'application': True}")
    write(src, "addons/core_app/static/description/icon.png", ICON)
    write(src, "addons/core_app/views/v.xml", '<odoo><record id="act" model="ir.actions.act_window">\n'
          '<field name="name">Claims</field><field name="path">claims</field></record></odoo>\n')
    if v >= 20:
        write(src, "addons/web/static/src/owl2/owl3_compatibility_layer.js",
              "if (this.constructor.props || this.constructor.defaultProps) {\n    throw new Error('x');\n}\n")


MOD = {
    "m/__manifest__.py": "{'name': 'm', 'depends': ['base', 'product', 'core_app'], 'application': True, "
                         "'data': ['security/ir.access.csv', 'views/v.xml']}\n",
    "m/__init__.py": "from . import models\n",
    "m/models/__init__.py": "from . import stmt\nfrom . import close\nfrom . import line\n",
    "m/models/stmt.py": (
        "from odoo import api, fields, models\nclass S(models.Model):\n    _name = 'm.stmt'\n    _description = 's'\n"
        "    name = fields.Char(help='n')\n    state = fields.Selection([('draft', 'D'), ('done', 'Done')], help='s')\n"
        "    @api.model_create_multi\n    def create(self, vals_list):\n        for vals in vals_list:\n"
        "            vals['name'] = self.env['ir.sequence'].next_by_code('m.stmt')\n"
        "        return super().create(vals_list)\n"
        "    def _close(self):\n        drafts = self.search([]).filtered(lambda s: s.state == 'draft')\n"
        "        drafts.unlink()\n        return self.create([{}])\n"
        "    def _categ(self):\n        return self.env['product.category'].search([('complete_name', '=', 'All / Saleable')])\n"),
    "m/models/close.py": (
        "from odoo import fields, models\nclass C(models.TransientModel):\n    _name = 'm.close'\n    _description = 'c'\n"
        "    def action_close(self):\n        Stmt = self.env['m.stmt'].with_company(self.env.company)\n"
        "        return Stmt._close()\n"
        "    def action_safe(self):\n        Stmt = self.env['m.stmt'].sudo()\n        return Stmt._close()\n"),
    "m/models/line.py": (
        "from odoo import fields, models\nclass L(models.Model):\n    _name = 'm.line'\n    _description = 'l'\n"
        "    stmt_id = fields.Many2one('m.stmt', help='s')\n    move_id = fields.Many2one('account.move', help='m')\n"
        "    state = fields.Selection(related='stmt_id.state', help='s')\n"),
    "m/security/ir.access.csv": "id,name,model_id,group_id/id,operation,domain\n"
                                "a,a,m.stmt,base.group_user,cru,\nb,b,m.close,base.group_user,crud,\nc,c,m.line,base.group_user,crud,\n",
    "m/views/v.xml": (
        '<odoo><record id="f" model="ir.ui.view"><field name="model">m.close</field><field name="arch" type="xml">\n'
        '<form><footer><button name="action_close" type="object" string="Close"/>\n'
        '<button name="action_safe" type="object" string="Safe"/></footer></form>\n</field></record>\n'
        '<record id="lf" model="ir.ui.view"><field name="model">m.line</field><field name="arch" type="xml">\n'
        '<form><sheet><field name="state"/></sheet></form>\n</field></record>\n'
        '<record id="a1" model="ir.actions.act_window"><field name="name">A</field>\n<field name="path">claims</field></record>\n'
        '<record id="a2" model="ir.actions.act_window"><field name="name">B</field>\n<field name="path">statements-m</field></record>\n'
        '<record id="a3" model="ir.actions.act_window"><field name="name">C</field>\n<field name="path">x/Rules</field></record>\n'
        '</odoo>\n'),
    "m/static/src/dash.js": "import { Component } from '@odoo/owl';\nexport class Dash extends Component {\n"
                            "    static props = {};\n    static template = 'm.Dash';\n}\n",
    "m/static/description/icon.png": ICON,
    "m/static/description/banner.png": b"png",
    "m/static/description/index.html": "<section><style>p{}</style><img src=\"shot1.png\"/></section>\n",
}


def run(src):
    proj = os.path.join(src, "project", "repo")
    for rel, body in MOD.items():
        write(proj, rel, body)
    for c in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *c], cwd=proj, check=True)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(os.path.dirname(src), ".cache"),
               ODOO_AGENT_CARDS=os.path.join(os.path.dirname(src), "cards"))
    return subprocess.run([sys.executable, TOOL], cwd=proj, env=env, capture_output=True, text=True).stdout


with tempfile.TemporaryDirectory() as tmp:
    for v in (19, 20):
        checkout(os.path.join(tmp, f"odoo{v}"), v)
    out20, out19 = run(os.path.join(tmp, "odoo20")), run(os.path.join(tmp, "odoo19"))
    for out, v in ((out20, 20), (out19, 19)):
        assert ("dash.js:3: ERROR [owl-props] static props" in out) == (v == 20), out       # 19: Owl 2 takes them
        # a variable-held model, a recordset from self.search().filtered(), unlink: the group has cru only
        assert "v.xml:2: WARN [access-group] button action_close does delete m.stmt" in out, out
        assert "v.xml:3: WARN [access-group]" not in out, out                                 # the sudo() variable
        assert "stmt.py:12: WARN [regen-sequence] _close deletes m.stmt records" in out, out
        assert "v.xml:9: ERROR [action-path] path 'claims' is already used by core_app" in out, out   # in depends
        assert "v.xml:11:" not in out, out                                                    # a path nobody else has
        # a path Odoo's _check_path refuses: the install fails (a slash failed several builds)
        assert "v.xml:13: ERROR [action-path] path 'x/Rules': an action path takes only lowercase" in out \
            and "Write 'x-rules'" in out, out
        assert ("stmt.py:17: WARN [search-unstored] product.category.complete_name was a stored column in 19" in out) == (v == 20), out
        assert "[statusbar]" not in out and "[smart-button]" not in out, out                  # state related to stmt
        assert "WARN [app-icon] " in out and "'s static/description/icon.png is the same picture as the icon of core_app" in out, out
        assert "<style>" in out and "shot1.png" in out and "'images': ['static/description/banner.png']" in out, out
    facts20 = version_facts.facts(os.path.join(tmp, "odoo20"))
    assert any(f.startswith("OWL components: props = useProps") for f in facts20), facts20
    assert not any(f.startswith("OWL components") for f in version_facts.facts(os.path.join(tmp, "odoo19")))

# the starter module on the real checkouts: demo data (on request), Apps page, own icon, card keys only from the card
core_icons = {hashlib.md5(open(p, "rb").read()).hexdigest() for v in (17, 18, 19, 20)
              for p in glob.glob(os.path.expanduser(f"~/workspace/odoo{v}/*addons/*/static/description/icon.png"))
              + glob.glob(os.path.expanduser(f"~/workspace/odoo{v}/odoo/addons/*/static/description/icon.png"))}
for v in (17, 18, 19, 20):
    src = os.path.expanduser(f"~/workspace/odoo{v}")
    if not os.path.isdir(src):
        continue
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["ODOO_AGENT_CARDS"] = os.path.join(tmp, "cards")
        # demo data only on request (--demo): 19+ loads it only into a database made with --with-demo
        assert cmd_skeleton.run(src, ["skel_plain", "--dir", tmp]) == 0
        plain = ast.literal_eval(open(os.path.join(tmp, "skel_plain", "__manifest__.py")).read())
        assert "demo" not in plain and not os.path.exists(os.path.join(tmp, "skel_plain", "demo")), plain
        assert cmd_skeleton.run(src, ["skel_c", "--dir", tmp, "--demo"]) == 0
        mod = os.path.join(tmp, "skel_c")
        man = ast.literal_eval(open(os.path.join(mod, "__manifest__.py")).read())
        assert "author" not in man and "website" not in man and man["demo"] == ["demo/skel_c_demo.xml"], man
        demo = open(os.path.join(mod, "demo", "skel_c_demo.xml")).read()
        ET.fromstring(demo.split("?>", 1)[1])
        assert all(f"<field name=\"state\">{s}</field>" in demo for s in ("draft", "confirmed", "done", "cancel"))
        assert 'id="base.user_demo"' in demo and "amount" not in demo                 # no example fields
        base_demo = open(os.path.join(src, "odoo", "addons", "base", "data", "res_partner_demo.xml")).read()
        for p in set(re.findall(r'ref="base\.(res_partner_\d+)"', demo)):     # 17 has no res_partner_5: demo dropped
            assert f'id="{p}"' in base_demo, (v, p)
        assert f'name="{"group_ids" if v >= 19 else "groups_id"}"' in demo, demo
        page = open(os.path.join(mod, "static", "description", "index.html")).read()
        # the title only: no ready-made workflow (draft to done, PDF, roles) that the module may not have
        assert "oe_slogan" in page and "draft to done" not in page and "<style" not in page and "<script" not in page
        icon = open(os.path.join(mod, "static", "description", "icon.png"), "rb").read()
        assert icon.startswith(b"\x89PNG") and hashlib.md5(icon).hexdigest() not in core_icons
        os.makedirs(os.path.join(tmp, "cards"))
        open(os.path.join(tmp, "cards", "c.md"), "w").write(
            f"path: {tmp}\nauthor: Acme Ltd\nwebsite: https://acme.example\nlicense: OPL-1\n"
            "header: # -*- coding: utf-8 -*- | # Part of Acme.\n\n# card\n")
        assert cmd_skeleton.run(src, ["skel_d", "--dir", tmp]) == 0
        man = ast.literal_eval(open(os.path.join(tmp, "skel_d", "__manifest__.py")).read())
        assert (man["author"], man["website"], man["license"]) == ("Acme Ltd", "https://acme.example", "OPL-1"), man
        assert open(os.path.join(tmp, "skel_d", "models", "skel_d.py")).read().startswith("# -*- coding: utf-8 -*-\n# Part of Acme.\n")
        assert open(os.path.join(tmp, "skel_d", "static", "description", "icon.png"), "rb").read() != icon  # per module
# every designed model and a Settings page in this version's markup (builds rewrote the rest from memory in older syntax)
for v in (17, 20):
    src = os.path.expanduser(f"~/workspace/odoo{v}")
    if not os.path.isdir(src):
        continue
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["ODOO_AGENT_CARDS"] = os.path.join(tmp, "cards")
        assert cmd_skeleton.run(src, ["skel_m", "--dir", tmp, "--model", "skel.claim,skel.claim.line", "--settings"]) == 0
        mod = os.path.join(tmp, "skel_m")
        man = ast.literal_eval(open(os.path.join(mod, "__manifest__.py")).read())
        assert man["data"][-3:] == ["views/skel_claim_line_views.xml", "views/res_config_settings_views.xml", "views/menus.xml"], man
        assert "from . import skel_claim_line\nfrom . import res_config_settings\n" in open(os.path.join(mod, "models", "__init__.py")).read()
        acc = open(glob.glob(os.path.join(mod, "security", "*.csv"))[0]).read()
        assert "access_skel_claim_line_user" in acc and "access_skel_claim_line_manager" in acc, acc
        assert 'action="skel_claim_line_action"' in open(os.path.join(mod, "views", "menus.xml")).read()
        sx = open(os.path.join(mod, "views", "res_config_settings_views.xml")).read()
        ET.fromstring(sx.split("?>", 1)[1])
        assert '<app data-string="Skel M"' in sx and "<setting " in sx and "o_setting_box" not in sx, sx
        ET.fromstring(open(os.path.join(mod, "views", "skel_claim_line_views.xml")).read().split("?>", 1)[1])
        # a designed popup: a TransientModel in wizard/ with a target=new action and no menu
        assert cmd_skeleton.run(src, ["skel_w", "--dir", tmp, "--model", "skel.claim,skel.claim.reject.wizard"]) == 0
        mw = os.path.join(tmp, "skel_w")
        assert "models.TransientModel" in open(os.path.join(mw, "wizard", "skel_claim_reject_wizard.py")).read()
        assert not os.path.exists(os.path.join(mw, "models", "skel_claim_reject_wizard.py"))
        wv = open(os.path.join(mw, "wizard", "skel_claim_reject_wizard_views.xml")).read()
        ET.fromstring(wv.split("?>", 1)[1])
        assert '<field name="target">new</field>' in wv and "reject_wizard" not in open(os.path.join(mw, "views", "menus.xml")).read()
        assert "from . import wizard" in open(os.path.join(mw, "__init__.py")).read()
        assert "wizard/skel_claim_reject_wizard_views.xml" in ast.literal_eval(open(os.path.join(mw, "__manifest__.py")).read())["data"]
        # a module that only extends core models: no model, group, menu or view of its own
        assert cmd_skeleton.run(src, ["skel_x", "--dir", tmp, "--extension", "--depends", "sale"]) == 0
        mx = os.path.join(tmp, "skel_x")
        assert sorted(os.listdir(mx)) == ["__init__.py", "__manifest__.py", "models", "tests"], os.listdir(mx)
        assert ast.literal_eval(open(os.path.join(mx, "__manifest__.py")).read())["depends"] == ["sale"]
print("ok: skeleton with every model and settings")
# statusbar (stock_picking_views.xml, stock_move_views.xml 20): a statusbar subclass widget is a statusbar, and a
# state kept invisible="1" on purpose is the author's choice; a form with neither still warns
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_flow, verify_lint  # noqa: E402
with tempfile.TemporaryDirectory() as tmp:
    md = os.path.join(tmp, "x_doc")
    write(md, "__manifest__.py", "{'name': 'x_doc', 'depends': ['base']}\n")
    write(md, "models/d.py", "from odoo import fields, models\nclass D(models.Model):\n    _name = 'x.doc'\n"
          "    state = fields.Selection([('a', 'A')], help='s')\n")
    form = lambda body: ['<odoo><record id="v" model="ir.ui.view"><field name="model">x.doc</field><field name="arch" type="xml">',
                         f'<form>{body}</form>', '</field></record></odoo>']
    stub = type("Ix", (), {"q": lambda self, *a, **k: []})()
    sb = lambda body: [g[0] for g in verify_lint.check_xml_lint(stub, os.path.join(md, "views/v.xml"), form(body), {1, 2, 3}, md, {})
                       if g[2] == "statusbar"]
    assert sb('<header><field name="state" widget="stock_picking_locked_statusbar"/></header>') == []
    assert sb('<field name="state" invisible="1"/>') == []
    assert sb('<sheet><field name="state"/></sheet>') == [2]
    # smart-button (stock_move_views.xml 20): a line of the document (stock.picking.move_ids) needs no button to it
    write(md, "models/l.py", "from odoo import fields, models\nclass L(models.Model):\n    _name = 'x.line'\n"
          "    picking_id = fields.Many2one('stock.picking', help='p')\n")
    lf = ['<odoo><record id="l" model="ir.ui.view"><field name="model">x.line</field><field name="arch" type="xml">',
          '<form><field name="picking_id"/></form>', '</field></record></odoo>']
    o2m = type("Ix", (), {"q": lambda self, sql, *a: [("move_ids = fields.One2many('x.line', 'picking_id')",)]
                          if "One2many" in sql else []})()
    smart = lambda ix: [g[0] for g in verify_lint.check_xml_lint(ix, os.path.join(md, "views/l.xml"), lf, {1, 2, 3}, md, {})
                        if g[2] == "smart-button"]
    verify_flow._MDEFS.clear()
    assert smart(o2m) == [] and smart(stub) == [2], (smart(o2m), smart(stub))
print("test_owl_access_checks: ok")

# 20's ir.access.csv written in the 17-19 format: the check's message carries the converted rows to paste, and
# `odoo-agent access` writes them (17-19 keep ir.model.access.csv)
import contextlib  # noqa: E402
import io  # noqa: E402
from unittest import mock  # noqa: E402
from odoo_agent import cmd_access, verify_data  # noqa: E402
with tempfile.TemporaryDirectory() as tmp:
    src20, src19 = os.path.join(tmp, "src20"), os.path.join(tmp, "src19")
    write(src20, "odoo/addons/base/models/ir_access.py", "")
    write(src20, "addons/crm/security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
          "access_crm_lead,crm.lead,crm.lead,base.group_user,crud,\n")
    write(src19, "odoo/addons/base/models/ir_model.py", "")
    write(src19, "addons/crm/security/ir.model.access.csv", "id,name,model_id:id,group_id:id,perm_read,perm_write,"
          "perm_create,perm_unlink\naccess_crm_lead,crm.lead,model_crm_lead,base.group_user,1,1,1,1\n")
    mod = os.path.join(tmp, "shop_x")
    write(mod, "__manifest__.py", "{'depends': ['base'], 'data': ['security/ir.access.csv']}")
    write(mod, "models/order.py", "from odoo import models\n\n\nclass Order(models.Model):\n    _name = 'shop.order'\n\n\n"
          "class Wiz(models.TransientModel):\n    _name = 'shop.order.line.wizard'\n\n\n"
          "class Partner(models.Model):\n    _inherit = 'res.partner'\n")
    write(mod, "data/groups.xml", '<odoo><record id="group_shop_user" model="res.groups"/>'
          '<record model="res.groups" id="group_shop_manager"/></odoo>')
    write(mod, "security/ir.access.csv", "id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink\n"
          "access_order_user,order user,model_shop_order,group_shop_user,1,1,1,0\n"
          "access_wiz,wiz,shop_x.model_shop_order_line_wizard,,1,1,1,1\n")
    path = os.path.join(mod, "security", "ir.access.csv")
    cols = {"name", "model_id", "group_id", "operation", "domain"}
    with mock.patch.object(verify_data, "own_classes", return_value=[1]), \
            mock.patch.object(verify_data, "member_hits", lambda ix, m, c: ([1] if c in cols else [],)):
        found = verify_data.check_csv_header(type("Ix", (), {"src": src20})(), path, open(path).read().split("\n"), {1, 2, 3})
    assert len(found) == 1 and "no field 'perm_read'" in found[0][3], found
    # perm_* -> the operation ('crud' order), the model xml id -> its name, no group -> base.group_everyone (as Odoo's
    # own upgrade script 19.4-00-ir-access.py)
    assert "`id,name,model_id,group_id/id,operation,domain` `access_order_user,order user,shop.order,group_shop_user,cru,` " \
           "`access_wiz,wiz,shop.order.line.wizard,base.group_everyone,crud,`" in found[0][3], found
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert cmd_access.run(src20, [mod, "--write"]) == 0
        assert open(path).read() == ("id,name,model_id,group_id/id,operation,domain\naccess_order_user,order user,"
                                     "shop.order,group_shop_user,cru,\naccess_wiz,wiz,shop.order.line.wizard,"
                                     "base.group_everyone,crud,\n"), open(path).read()
        cmd_access.run(src20, [mod, "--write"])
    assert "not written" in out.getvalue() and verify_data.access_rows_hint(src20, path, open(path).read().split("\n")) == ""
    # no access file yet: rows made from the models and groups; 19 gets ir.model.access.csv in its own columns
    os.remove(path)
    name, text, _how = cmd_access.access_text(src20, mod)
    assert name == "ir.access.csv" and text.split("\n")[1:4] == [
        "access_shop_order_group_shop_user,shop.order group_shop_user,shop.order,shop_x.group_shop_user,cru,",
        "access_shop_order_group_shop_manager,shop.order group_shop_manager,shop.order,shop_x.group_shop_manager,crud,",
        "access_shop_order_line_wizard_group_user,shop.order.line.wizard group_user,shop.order.line.wizard,"
        "base.group_user,crud,"], text
    name, text, _how = cmd_access.access_text(src19, mod)
    assert name == "ir.model.access.csv" and text.split("\n")[:2] == [
        "id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink",
        "access_shop_order_group_shop_user,shop.order group_shop_user,model_shop_order,shop_x.group_shop_user,1,1,1,0"], text
print("test_owl_access_checks: access rows ok")

# app-icon: a copied core icon with bytes appended after its IEND chunk is still the same picture (a build appended text
# to fleet's icon to get past the check); another image body is a new one
from odoo_agent.verify_cr import _md5  # noqa: E402
with tempfile.TemporaryDirectory() as _t:
    _png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x04IDATabcd\x00\x00\x00\x00" + b"\x00\x00\x00\x00IEND\xaeB`\x82"
    _a, _b, _c = (os.path.join(_t, n) for n in ("a.png", "b.png", "c.png"))
    open(_a, "wb").write(_png)
    open(_b, "wb").write(_png + b"unique_asset_checkout")
    open(_c, "wb").write(_png.replace(b"abcd", b"wxyz"))
    assert _md5(_a) == _md5(_b) and _md5(_a) != _md5(_c), (_md5(_a), _md5(_b), _md5(_c))
print("ok: app-icon appended bytes")
