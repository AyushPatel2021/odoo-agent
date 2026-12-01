"""Run: python3 tests/test_portal_cards.py
Checks portal My Account cards that never show, counters nobody computes, overrides of a portal method the parent lacks,
and searches through a model portal users cannot read (fake Odoo 20 checkout).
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


def model(name, body, extra=""):
    return f"from odoo import fields, models\nclass M(models.Model):\n    _name = '{name}'\n{extra}{body}"


with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "odoo/addons/base/models/res_partner.py", model("res.partner", "    name = fields.Char()\n"))
    write(src, "addons/portal/__manifest__.py", "{'name': 'portal', 'depends': ['base']}")
    write(src, "addons/portal/models/portal_entry.py", model("portal.entry", "    name = fields.Char()\n"
          "    placeholder_count = fields.Char()\n    is_config_card = fields.Boolean()\n"
          "    def _filter_visible_portal_cards(self):\n        return self.filtered('is_config_card')\n"))
    write(src, "addons/portal/controllers/portal.py", "from odoo.http import Controller\nclass CustomerPortal(Controller):\n"
          "    def _prepare_portal_layout_values(self):\n        return {}\n"
          "    def _prepare_portal_counter_values(self, counter):\n        return False, False, False\n")
    write(src, "addons/stock/__manifest__.py", "{'name': 'stock', 'depends': ['base']}")
    write(src, "addons/stock/models/product.py", model("product.template", "    tracking = fields.Selection([('serial', 'S')])\n")
          + "\nclass P(models.Model):\n    _name = 'product.product'\n    _inherits = {'product.template': 'product_tmpl_id'}\n"
          "    product_tmpl_id = fields.Many2one('product.template')\n")
    write(src, "addons/stock/models/stock_lot.py", model("stock.lot", "    name = fields.Char()\n"
          "    product_id = fields.Many2one('product.product')\n"))
    write(src, "addons/stock/security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
          "a,a,stock.lot,base.group_portal,r,\nb,b,product.product,base.group_portal,r,\n")
    proj = os.path.join(src, "project_20", "repo")
    write(proj, "m/__manifest__.py", "{'name': 'm', 'depends': ['portal', 'stock'], 'data': ['data/cards.xml']}\n")
    write(proj, "m/__init__.py", "from . import controllers\n")
    write(proj, "m/controllers/__init__.py", "from . import portal\n")
    write(proj, "m/controllers/portal.py", (
        "from odoo.http import request, route\nfrom odoo.addons.portal.controllers.portal import CustomerPortal\n"
        "class P(CustomerPortal):\n"
        "    def _prepare_home_portal_values(self, counters):\n        values = super()._prepare_home_portal_values(counters)\n"
        "        return values\n"
        "    def _prepare_portal_counter_values(self, counter):\n        if counter == 'claim_count':\n"
        "            return 'stock.lot', [], 'read'\n        return super()._prepare_portal_counter_values(counter)\n"
        "    @route('/my/serials', auth='user', website=True)\n    def serials(self):\n"
        "        bad = request.env['stock.lot'].search([('name', '!=', False), ('product_id.tracking', '=', 'serial')])\n"
        "        ok = request.env['stock.lot'].search([('name', '!=', False)])\n        return request.render('m.x', {})\n"))
    write(proj, "m/data/cards.xml", (
        '<odoo>\n<record id="card_hidden" model="portal.entry"><field name="name">A</field></record>\n'
        '<record id="card_count" model="portal.entry"><field name="name">B</field><field name="placeholder_count">claim_count</field></record>\n'
        '<record id="card_dead" model="portal.entry"><field name="name">C</field><field name="placeholder_count">nobody_count</field></record>\n'
        '<record id="card_cfg" model="portal.entry"><field name="name">D</field><field name="is_config_card" eval="True"/></record>\n'
        '</odoo>\n'))
    # the parent named through its module (from ...controllers import portal; portal.CustomerPortal)
    write(proj, "m/controllers/alias.py", "from odoo.addons.portal.controllers import portal\n\n"
          "class AliasPortal(portal.CustomerPortal):\n    def _prepare_home_portal_values(self, counters):\n"
          "        return super()._prepare_home_portal_values(counters)\n")
    for c in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *c], cwd=proj, check=True)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))
    out = subprocess.run([sys.executable, TOOL], cwd=proj, env=env, capture_output=True, text=True).stdout
    assert "cards.xml:2: ERROR [portal-card] this My Account card has no placeholder_count" in out, out
    assert "cards.xml:3:" not in out, out                                  # counter computed by the module
    assert "cards.xml:4: ERROR [portal-card] placeholder_count 'nobody_count' is never computed" in out, out
    assert "cards.xml:5:" not in out, out                                  # config card: always visible
    assert "portal.py:4: ERROR [portal-override] _prepare_home_portal_values" in out, out
    assert "portal.py:7: ERROR [portal-override]" not in out, out           # the parent has this one
    assert "alias.py:4: ERROR [portal-override] _prepare_home_portal_values" in out, out
    assert "portal.py:13: ERROR [portal-search] this customer search filters on 'product_id.tracking', which reads product.template" in out, out
    assert "portal.py:14: ERROR [portal-search]" not in out, out
print("ok")
