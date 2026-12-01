"""Run: python3 tests/test_map_uses.py
Checks `uses` certainty (certain / likely / ambiguous) and the `map` sections.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent")

FILES = {
    "odoo-bin": "",
    "odoo/release.py": "version_info = (18, 0, 0, 'final', 0, '')\n",
    "odoo/models.py": "class BaseModel:\n    _name = None\n    def write(self, vals):\n        return True\n",
    "addons/base/__manifest__.py": "{'name': 'base', 'depends': []}",
    "addons/base/models/models.py": (
        "from odoo import models, fields\n"
        "class Partner(models.Model):\n"
        "    _name = 'res.partner'\n"
        "    name = fields.Char(help='n')\n"
        "class Company(models.Model):\n"
        "    _name = 'res.company'\n"
        "    name = fields.Char(help='n')\n"
        "    def touch(self, company):\n"
        "        return company.name\n"                 # plain `.name`: res.partner or res.company? ambiguous
    ),
    "addons/base/views/partner.xml": (
        "<odoo>\n"
        "  <record id=\"view_partner_form\" model=\"ir.ui.view\">\n"
        "    <field name=\"model\">res.partner</field>\n"
        "    <field name=\"arch\" type=\"xml\"><form><field name=\"name\"/></form></field>\n"
        "  </record>\n"
        "</odoo>\n"
    ),
    "addons/base/static/src/card.js": "export class PartnerCard extends Component {\n    static template = \"base.Card\";\n}\n",
    "project_18/repo/vip/__manifest__.py": "{'name': 'vip', 'depends': ['base']}",
    "project_18/repo/vip/models/partner.py": (
        "from odoo import api, models, fields\n"
        "class Partner(models.Model):\n"
        "    _inherit = 'res.partner'\n"
        "    vip_level = fields.Integer(help='VIP level')\n"
        "    label = fields.Char(compute='_compute_label', help='l')\n"
        "\n"
        "    @api.depends('vip_level')\n"
        "    def _compute_label(self):\n"
        "        for rec in self:\n"
        "            rec.label = str(rec.vip_level)\n"
        "\n"
        "    report_ids = fields.One2many('vip.report', 'partner_id', help='r')\n"
        "    def total(self):\n"
        "        for rep in self.report_ids:\n"
        "            yield rep.score\n"
        "    def action_promote(self):\n"
        "        # promote bumps vip_level by one\n"      # a comment: not a use
        "        self.vip_level += 1\n"
        "class Report(models.Model):\n"
        "    _name = 'vip.report'\n"
        "    partner_id = fields.Many2one('res.partner', help='p')\n"
        "    score = fields.Integer(help='s')\n"
        "    def run(self):\n"
        "        return self.partner_id.vip_level\n"
        "    def who(self):\n"
        "        return self.partner_id.name\n"            # lands on res.partner, never res.company
    ),
    "project_18/repo/vip/views/partner.xml": (
        "<odoo>\n"
        "  <record id=\"view_partner_vip\" model=\"ir.ui.view\">\n"
        "    <field name=\"model\">res.partner</field>\n"
        "    <field name=\"inherit_id\" ref=\"base.view_partner_form\"/>\n"
        "    <field name=\"arch\" type=\"xml\">\n"
        "      <field name=\"name\" position=\"after\">\n"
        "        <field name=\"vip_level\"/>\n"
        "        <button name=\"action_promote\" type=\"object\" string=\"Promote\"/>\n"
        "      </field>\n"
        "    </field>\n"
        "  </record>\n"
        "  <record id=\"action_vip\" model=\"ir.actions.act_window\">\n"
        "    <field name=\"name\">VIP partners</field>\n"
        "    <field name=\"res_model\">res.partner</field>\n"
        "    <field name=\"view_mode\">list,form</field>\n"
        "  </record>\n"
        "  <menuitem id=\"menu_vip\" name=\"VIP\" action=\"action_vip\"/>\n"
        "  <record id=\"cron_vip\" model=\"ir.cron\">\n"
        "    <field name=\"name\">Promote VIPs</field>\n"
        "    <field name=\"model_id\" ref=\"base.model_res_partner\"/>\n"
        "    <field name=\"code\">model.action_promote()</field>\n"
        "    <field name=\"interval_number\">1</field>\n"
        "    <field name=\"interval_type\">days</field>\n"
        "  </record>\n"
        "</odoo>\n"
    ),
    "project_18/repo/vip/controllers/main.py": (
        "from odoo import http\n"
        "class Vip(http.Controller):\n"
        "    @http.route('/vip/list', type='json', auth='user')\n"
        "    def vip_list(self):\n"
        "        return []\n"
    ),
    "project_18/repo/vip/static/src/vip_card.js": "import { PartnerCard } from \"@base/card\";\nexport class VipCard extends PartnerCard {}\n",
}

with tempfile.TemporaryDirectory() as src:
    for rel, body in FILES.items():
        p = os.path.join(src, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(body)
    proj = os.path.join(src, "project_18", "repo")
    subprocess.run(["git", "init", "-q", proj], check=True)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))

    def run(*args):
        r = subprocess.run([sys.executable, TOOL, *args], cwd=proj, env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout

    out = run("uses", "res.partner.vip_level")
    certain = out.split("certain (")[1].split("\n\n")[0]
    assert "@api.depends('vip_level')" in certain and "self.vip_level += 1" in certain, out
    assert '<field name="vip_level"/>' in certain and "view" in certain, out
    # self.partner_id.vip_level in vip.report: partner_id is a Many2one('res.partner') -> provably ours
    assert "self.partner_id.vip_level" in certain and "likely" not in out, out
    assert "promote bumps" not in out, out                                                        # comments never count

    out = run("uses", "vip.report.score")       # loop variable over a One2many -> its comodel
    assert "yield rep.score" in out.split("certain (")[1], out

    out = run("uses", "res.partner.name")
    assert "return self.partner_id.name" in out.split("certain (")[1], out
    out = run("uses", "res.company.name", "--all")
    assert "self.partner_id.name" not in out, out          # provably the partner's name, not the company's

    out = run("uses", "res.partner.action_promote")
    assert "button" in out and 'type="object"' in out, out

    out = run("uses", "res.partner.name")
    assert "ambiguous: 1 hit" in out and "return company.name" not in out, out                    # common name, not provable
    assert '<field name="name"/>' in out.split("ambiguous")[0], out                                # but the partner view is

    out = run("uses", "base.view_partner_form")
    assert "vip.view_partner_vip" in out and 'id="view_partner_form"' not in out, out              # own definition excluded

    out = run("uses", "PartnerCard")
    assert "import { PartnerCard }" in out and "extends PartnerCard" in out, out

    out = run("map", "vip")
    for needle in ("models it extends (1", "res.partner", "models it defines (1", "vip.report", "menus (1)", "VIP -> action_vip",
                   "actions (1)", "model=res.partner modes=list,form", "crons (1)", "model.action_promote()  every 1 days",
                   "buttons (1)", "action_promote (object) \"Promote\"", "routes (1)", "/vip/list", "json, user",
                   "inherits base.view_partner_form", "component  (1): VipCard"):
        assert needle in out, f"missing {needle!r}\n{out}"
    assert "overrides" not in out.split("## models it defines")[0], out
print("ok")
