"""Run: python3 tests/test_imports_portal_reads.py
Checks names imported from odoo.* that this version lacks, env['model'].method calls the model lacks, data files
referring to later records, portal reads without sudo and browse() as an ownership filter.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "bin", "odoo-agent")


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


def module(root, good):
    data = ["security/groups.xml", "security/ir.access.csv", "report/report.xml", "views/views.xml"]
    if not good:
        data = ["security/ir.access.csv", "security/groups.xml", "views/views.xml", "report/report.xml"]
    write(root, "wc/__manifest__.py", f"{{'name': 'wc', 'depends': ['base'], 'data': {data!r}}}\n")
    write(root, "wc/__init__.py", "from . import models, controllers\n")
    write(root, "wc/models/__init__.py", "from . import claim\n")
    write(root, "wc/models/claim.py", (
        "from odoo import fields, models\nclass Claim(models.Model):\n    _name = 'wc.claim'\n    _description = 'c'\n"
        "    name = fields.Char(help='n')\n    lot_id = fields.Many2one('stock.lot', help='l')\n"
        "    def _key(self):\n        icp = self.env['ir.config_parameter'].sudo()\n"
        f"        return icp.{'get_str' if good else 'get_param'}('wc.key')\n"
        "    def _mine(self):\n        return self.env['ir.config_parameter'].my_helper()\n"
        "    hint = fields.Char(help='h')\n"
        "    def _pick(self):\n"
        f"        move_vals = {{'product_id': 1{'' if good else ', \'name\': \'x\''}}}\n"
        "        return self.env['stock.picking'].create({'move_ids': [(0, 0, move_vals)]})\n"
        f"    def _hints(self):\n        return ', '.join({'v for v in self.mapped(\'hint\') if v' if good else 'self.mapped(\'hint\')'})\n"
        # Environment.tz (20) must not pass for a record field; resource.calendar lost tz in 20
        f"    def _tz(self):\n        return self.env.company.{'tz' if good else 'resource_calendar_id.tz'}\n"
        # an assignment that runs on over lines types by its LAST step: pickings, not moves (knowledge_article.py 17)
        "    def _pickings(self):\n        picks = self.env['stock.picking'].search([]).move_ids.filtered(\n"
        "            lambda m: m.product_id\n        ).picking_id\n        return picks.move_ids\n"
        "class Lot(models.Model):\n    _inherit = 'stock.lot'\n"
        "    def my_helper(self):\n        return 1\n"
        "    def _owned(self, partner):\n        lots = self.env['stock.lot']\n        for x in partner:\n"
        "            lots |= x\n        return lots\n"))
    write(root, "wc/controllers/__init__.py", "from . import portal\n")
    imp = "from odoo.http import request, route" if good else "from odoo.http import request, route, make_json_response"
    pick = "owned.filtered(lambda r: r.id == int(lot_id))" if good else "owned.browse(int(lot_id)).exists()"
    read = "lot.sudo().name" if good else "lot.name"
    write(root, "wc/controllers/portal.py", (
        f"from odoo import http\n{imp}\nclass Portal(http.Controller):\n"
        "    @route('/my/claims/submit', type='http', auth='user', website=True)\n    def submit(self, lot_id=None):\n"
        "        owned = request.env['stock.lot']._owned(request.env.user.partner_id)\n"
        f"        lot = {pick}\n        name = {read}\n"
        "        return request.redirect('/my/claims')\n"))
    write(root, "wc/security/groups.xml", '<odoo><record id="group_wc" model="res.groups"><field name="name">W</field>'
                                          '</record></odoo>\n')
    write(root, "wc/security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
                                             "a_user,u,wc.claim,wc.group_wc,crud,\n")
    write(root, "wc/report/report.xml", '<odoo><record id="action_report_wc" model="ir.actions.report">'
                                        '<field name="name">R</field></record>\n'
                                        '<record id="seq_wc" model="ir.sequence"><field name="prefix">WC/%(year)s/</field></record>\n'
                                        '<record id="acc_wc" model="account.account"><field name="prefix">6060</field>'
                                        '<field name="code_digits" eval="6"/></record></odoo>\n')
    write(root, "wc/views/views.xml", (
        '<odoo><record id="f" model="ir.ui.view"><field name="model">wc.claim</field><field name="arch" type="xml">\n'
        '<form><header><button name="%(action_report_wc)d" type="action" string="Print"/></header></form>\n'
        '</field></record></odoo>\n'))


with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")   # odoo/ has no __init__: namespace
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n    def browse(self, ids=()):\n        pass\n    def mapped(self, f):\n        pass\n    def filtered(self, f):\n        pass\n    def create(self, vals):\n        pass\n"
                                 "    def search(self, domain):\n        pass\n    def sudo(self):\n        pass\n")
    write(src, "odoo/http/__init__.py", "from .requestlib import *\nfrom .router import route\n")
    write(src, "odoo/http/requestlib.py", "__all__ = ['request', 'Response']\nrequest = None\nclass Response:\n"
                                          "    pass\nclass Request:\n    def make_json_response(self, data):\n        pass\n")
    write(src, "odoo/http/router.py", "def route(*a, **k):\n    pass\n")
    write(src, "odoo/orm/environments.py", "class Environment:\n    def tz(self):\n        pass\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    for name, model, extra in (("ir_ui_view", "ir.ui.view", "    model = fields.Char()\n    arch = fields.Text()\n"),
                               ("ir_config_parameter", "ir.config_parameter",
                                "    def get_str(self, key):\n        pass\n    def get_int(self, key):\n        pass\n"),
                               ("stock_lot", "stock.lot", "    name = fields.Char()\n"),
                               ("res_groups", "res.groups", "    name = fields.Char()\n"),
                               ("ir_sequence", "ir.sequence", "    prefix = fields.Char()\n"),
                               ("account_account", "account.account", "    code = fields.Char()\n"
                                "    def create(self, vals_list):\n        for vals in vals_list:\n"
                                "            prefix = vals.pop('prefix')\n            digits = vals.pop('code_digits')\n"),
                               ("stock_move", "stock.move", "    product_id = fields.Integer()\n    picking_id = fields.Many2one('stock.picking')\n"),
                               ("stock_picking", "stock.picking", "    move_ids = fields.One2many('stock.move', 'picking_id')\n"),
                               ("ir_actions_report", "ir.actions.report", "    name = fields.Char()\n"),
                               ("resource_calendar", "resource.calendar", "    name = fields.Char()\n"),
                               ("res_company", "res.company", "    tz = fields.Char()\n"
                                "    resource_calendar_id = fields.Many2one('resource.calendar')\n")):
        write(src, f"odoo/addons/base/models/{name}.py",
              f"from odoo import fields, models\nclass M(models.Model):\n    _name = '{model}'\n" + extra)
    write(src, "odoo/addons/base/security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
          "s_user,s,stock.lot,base.group_user,crud,\n")
    bad, good = (os.path.join(src, "project_20", n) for n in ("bad", "good"))
    module(bad, False)
    module(good, True)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))
    outs = {}
    for repo in (bad, good):
        for c in (["init", "-q"], ["add", "-A"]):
            subprocess.run(["git", *c], cwd=repo, check=True)
        r = subprocess.run([sys.executable, os.path.join(HERE, "..", "bin", "odoo-check")], cwd=repo, env=env,
                           capture_output=True, text=True)
        outs[repo] = r.stdout
        if os.environ.get("ODOO_AGENT_DEBUG"):
            print(r.stdout, r.stderr[-3000:])
    b, g = outs[bad], outs[good]
    assert "portal.py:2: ERROR [import] odoo.http has no 'make_json_response'" in b, b
    assert "[import]" not in g, g                               # request / route exist; `from odoo import` is unknowable
    assert b.count("claim.py:9: ERROR [api] ir.config_parameter has no method 'get_param'") == 1 and "get_str" in b, b
    assert "my_helper" not in b, b                              # a method the module adds itself
    assert "views.xml:2: ERROR [load-order] 'action_report_wc' is defined in report/report.xml" in b, b
    assert "ir.access.csv:2: ERROR [load-order] 'wc.group_wc'" in b, b
    assert "portal.py:7: ERROR [ownership] owned.browse(...) does not filter" in b, b
    assert "portal.py:8: ERROR [portal-access] lot.name" in b, b
    assert "claim.py:17: ERROR [none-value] mapped('hint')" in b, b
    assert "claim.py:14: ERROR [api] stock.move has no field 'name'" in b, b       # dict held in a variable, (0, 0, vals)
    assert "claim.py:19: ERROR [api] resource.calendar has no field 'tz'" in b, b  # not Environment.tz
    assert "stock.move has no field 'move_ids'" not in b, b
    assert "'year'" not in b and "prefix" not in b and "code_digits" not in b, b   # date code; create-time keys
    for rule in ("[api]", "[load-order]", "[ownership]", "[portal-access]", "[none-value]"):
        assert rule not in g, (rule, g)
print("ok")
