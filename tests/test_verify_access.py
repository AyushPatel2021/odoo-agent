"""Run: python3 tests/test_verify_access.py
Checks portal pages reading records the portal user cannot read, and buttons a read-only group can see that write (fake
Odoo 20 checkout).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent")


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


def module(root, sudo, ops):
    write(root, "claims/__manifest__.py", "{'name': 'claims', 'depends': ['base'], 'data': ['security/ir.access.csv', "
                                          "'views/portal.xml', 'views/form.xml']}\n")
    write(root, "claims/__init__.py", "from . import models, controllers\n")
    write(root, "claims/models/__init__.py", "from . import claim\n")
    write(root, "claims/models/claim.py", (
        "from odoo import fields, models\nclass Claim(models.Model):\n    _name = 'ai.claim'\n    _description = 'c'\n"
        "    name = fields.Char(help='n')\n    lot_id = fields.Many2one('stock.lot', help='l')\n"
        "    company_id = fields.Many2one('res.company', help='c')\n    partner_id = fields.Many2one('res.partner', help='p')\n"
        "    state = fields.Char(help='s')\n"
        "    def action_review(self):\n        self.write({'state': 'review'})\n"))
    write(root, "claims/controllers/__init__.py", "from . import portal\n")
    write(root, "claims/controllers/portal.py", (
        "from odoo import http\nfrom odoo.http import request, route\nclass Portal(http.Controller):\n"
        "    @route('/my/claims', type='http', auth='user', website=True)\n    def claims(self):\n"
        "        claim_model = request.env['ai.claim']\n        claims = claim_model.search([])\n"
        "        values = {}\n        values.update({'claims': claims})\n"
        "        return request.render('claims.portal_my_claims', values)\n"))
    good = ops == "ru"
    portal = "r,\"[('partner_id', '=', user.partner_id.id)]\"" if good else "ru,"
    company = "\na_company,c,ai.claim,,crud,\"[('company_id', 'in', company_ids)]\"" if good else ""
    write(root, "claims/security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
          f"a_portal,p,ai.claim,base.group_portal,{portal}\n"
          f"a_user,u,ai.claim,base.group_user,{ops},{company}\n")
    if good:                                          # tests present and imported
        write(root, "claims/tests/__init__.py", "from . import test_claim\n")
        write(root, "claims/tests/test_claim.py", "from odoo.tests import TransactionCase\nclass T(TransactionCase):\n"
                                                  "    def test_x(self):\n        pass\n")
    write(root, "claims/views/portal.xml", (
        '<odoo><template id="portal_my_claims"><t t-call="portal.portal_layout">\n'
        '<tr t-foreach="claims" t-as="claim">\n'
        f'<td><span t-out="claim{sudo}.lot_id.name"/></td></tr>\n</t></template></odoo>\n'))
    write(root, "claims/views/form.xml", (
        '<odoo><record id="f" model="ir.ui.view"><field name="model">ai.claim</field><field name="arch" type="xml">\n'
        '<form><header><button name="action_review" type="object" string="Review"/></header></form>\n'
        '</field></record></odoo>\n'))


with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    for name, model, extra in (("ir_ui_view", "ir.ui.view", "    model = fields.Char()\n    arch = fields.Text()\n"),
                               ("stock_lot", "stock.lot", "    name = fields.Char()\n")):
        write(src, f"odoo/addons/base/models/{name}.py",
              f"from odoo import fields, models\nclass M(models.Model):\n    _name = '{model}'\n" + extra)
    # core access: stock.lot only for internal users, plus a no-group row (a RESTRICTION in 20, never a grant)
    write(src, "odoo/addons/base/security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
          "s_user,s,stock.lot,base.group_user,crud,\ns_rule,s,stock.lot,,crud,\"[('company_id', 'in', company_ids)]\"\n")
    bad, good = (os.path.join(src, "project_20", n) for n in ("bad", "good"))
    module(bad, "", "cr")
    module(good, ".sudo()", "ru")
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))
    outs = {}
    for repo in (bad, good):
        for c in (["init", "-q"], ["add", "-A"]):
            subprocess.run(["git", *c], cwd=repo, check=True)
        r = subprocess.run([sys.executable, TOOL, "verify"], cwd=os.path.join(repo, "claims"), env=env,
                           capture_output=True, text=True)
        outs[repo] = r.stdout
        if os.environ.get("ODOO_AGENT_DEBUG") and "Traceback" in r.stderr:
            print(r.stderr[-3000:])
    out = outs[bad]
    for needle in ("portal.xml:3: ERROR [portal-access] claim.lot_id.name: a portal user cannot read stock.lot",
                   "form.xml:2: WARN [button-access] button action_review writes ai.claim, but base.group_user may only read",
                   "base.group_portal gets ai.claim with no domain",
                   "base.group_portal may update ai.claim",
                   "ai.claim has company_id but no company rule",
                   "[tests] this new module has no tests",
                   "base.group_user may create ai.claim but never update it"):
        assert needle in out, f"missing {needle!r}\n{out}"
    out = outs[good]
    for wrong in ("[portal-access]", "[button-access]", "[security]", "[tests]"):
        assert wrong not in out, f"false positive {wrong!r}\n{out}"
print("ok")
