"""Run: python3 tests/test_odoo_agent.py
Checks show / outline / where on a fake checkout with framework, core and project code.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile
import time

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent")

FILES = {
    "odoo-bin": "",
    "odoo/release.py": "version_info = (19, 0, 0, 'final', 0, '')\n",
    "odoo/models.py": (
        "class MetaModel(type):\n"
        "    def __init__(self):\n"
        "        add_default('create_date', Datetime(string='Created on'))\n"
        "class BaseModel(metaclass=MetaModel):\n"
        "    _name = None\n"
        "    def write(self, vals):\n"
        "        return True\n"
    ),
    "odoo/tools/misc.py": "def float_is_zero(value, precision_digits=2):\n    return abs(value) < 10 ** -precision_digits\n",
    "addons/base/__manifest__.py": "{'name': 'base', 'depends': []}",
    "addons/base/models/partner.py": (
        "from odoo import models, fields\n"
        "class Partner(models.Model):\n"
        "    _name = 'res.partner'\n"
        "    name = fields.Char(help='Name')\n"
        "\n"
        "    def write(self, vals):\n"
        "        res = super().write(vals)\n"
        "        return res\n"
    ),
    "addons/base/views/partner.xml": (
        "<odoo>\n"
        "  <record id=\"view_partner_form\" model=\"ir.ui.view\">\n"
        "    <field name=\"model\">res.partner</field>\n"
        "    <field name=\"arch\" type=\"xml\"><form><field name=\"name\"/></form></field>\n"
        "  </record>\n"
        "</odoo>\n"
    ),
    "addons/base/static/src/partner_card.js": (
        "import { Component } from \"@odoo/owl\";\n"
        "export class PartnerCard extends Component {\n"
        "    static template = \"base.PartnerCard\";\n"
        "    static props = { partner: Object, onClick: { type: Function, optional: true } };\n"
        "    setup() {\n"
        "        this.x = 1;\n"
        "    }\n"
        "}\n"
        "registry.category(\"fields\").add(\"partner_card\", { component: PartnerCard });\n"
    ),
    "addons/base/static/src/partner_card.xml": "<templates><t t-name=\"base.PartnerCard\"><div/></t></templates>\n",
    "project_19/repo/my_mod/static/src/card_patch.js": (
        "import { patch } from \"@web/core/utils/patch\";\n"
        "import { PartnerCard } from \"@base/partner_card\";\n"
        "patch(PartnerCard.prototype, {\n"
        "    setup() {\n"
        "        super.setup();\n"
        "    },\n"
        "});\n"
    ),
    "project_19/repo/my_mod/__manifest__.py": "{'name': 'my_mod', 'depends': ['base']}",
    "project_19/repo/my_mod/models/partner.py": (
        "from odoo import models, fields\n"
        "class Partner(models.Model):\n"
        "    _inherit = 'res.partner'\n"
        "    vip = fields.Boolean(help='VIP')\n"
        "\n"
        "    def write(self, vals):\n"
        "        # my override\n"
        "        return super().write(vals)\n"
    ),
    "project_19/repo/my_mod/views/partner.xml": (
        "<odoo>\n"
        "  <record id=\"view_partner_form_vip\" model=\"ir.ui.view\">\n"
        "    <field name=\"model\">res.partner</field>\n"
        "    <field name=\"inherit_id\" ref=\"base.view_partner_form\"/>\n"
        "    <field name=\"arch\" type=\"xml\"><field name=\"name\" position=\"after\"><field name=\"vip\"/></field></field>\n"
        "  </record>\n"
        "</odoo>\n"
    ),
}


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


with tempfile.TemporaryDirectory() as src:
    for rel, body in FILES.items():
        write(src, rel, body)
    proj = os.path.join(src, "project_19", "repo")
    subprocess.run(["git", "init", "-q", proj], check=True)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))

    def run(*args, cwd=proj):
        r = subprocess.run([sys.executable, TOOL, *args], cwd=cwd, env=env, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    # chain: framework root first, core, then the project override; bodies of base + super target + project
    code, out = run("show", "res.partner.write")
    assert code == 0, out
    lines = [l for l in out.splitlines() if l.strip()[:3] in ("1. ", "2. ", "3. ")]
    assert "odoo" in lines[0] and "via BaseModel" in lines[0], out
    assert "base " in lines[1] and "my_mod" in lines[2] and "<- project" in lines[2], out
    assert "# my override" in out and "res = super().write(vals)" in out and "return True" in out, out
    assert run("show", "res.partner", "write")[1] == out          # two-word form is the same

    code, out = run("where", "res.partner", "--fields")
    assert "create_date" in out and "via BaseModel" in out and "vip" in out, out

    # xml id: the record + who inherits it
    code, out = run("show", "base.view_partner_form")
    assert '<record id="view_partner_form"' in out and "my_mod.view_partner_form_vip" in out, out

    # file:line -> the whole unit around that line
    code, out = run("show", os.path.join(proj, "my_mod/models/partner.py") + ":7")
    assert "def write(self, vals):" in out and "return super().write(vals)" in out and "vip =" not in out, out

    # JS: component (template + props), its method, registry entry; OWL template; framework helper
    code, out = run("show", "PartnerCard")
    assert "template=base.PartnerCard" in out and "props=partner,onClick" in out, out
    assert "PartnerCard is patched by 1" in out and "my_mod/static/src/card_patch.js:3" in out, out    # who patches it
    assert "this.x = 1" in run("show", "PartnerCard.setup")[1]
    assert "registry" in run("show", "fields:partner_card")[1]
    assert '<t t-name="base.PartnerCard">' in run("show", "base.PartnerCard")[1]
    assert "abs(value)" in run("show", "float_is_zero")[1]

    # outlines
    code, out = run("outline", os.path.join(proj, "my_mod/models/partner.py"))
    assert "6-8" in out and "def write(self, vals)" in out and "Boolean" in out, out
    code, out = run("outline", "my_mod")
    assert "extends 1 model(s): res.partner" in out and "models/partner.py" in out, out

    # no guessing: typos are refused with the real names
    code, out = run("show", "res.partner.wirte")
    assert code == 1 and "Do not use it as if Odoo had it" in out and "write" in out, out
    code, out = run("show", "PartnerCrad")
    assert code == 1 and "PartnerCard" in out, out

    # freshness: a project edit is visible on the very next call, no --rebuild
    time.sleep(0.01)
    write(src, "project_19/repo/my_mod/models/partner.py", FILES["project_19/repo/my_mod/models/partner.py"]
          .replace("# my override", "# my override v2"))
    assert "# my override v2" in run("show", "res.partner.write")[1]
    # core is only re-signed on a timer, but nothing stale is ever PRINTED: a core edit that shifts
    # lines must still give the exact, complete method on the next call
    write(src, "addons/base/models/partner.py", FILES["addons/base/models/partner.py"]
          .replace("    def write(self, vals):", "    # a new comment line above\n    def write(self, vals):"))
    out = run("show", "res.partner.write", "--all")[1]
    assert "addons/base/models/partner.py:7-9" in out and "     7      def write(self, vals):" in out \
        and "     8          res = super" in out and "rescanning" in out, out
print("ok")
