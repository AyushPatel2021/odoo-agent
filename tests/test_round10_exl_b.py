"""Run: python3 tests/test_round10_exl_b.py  (round 10: shapes Odoo's own code uses on purpose stay quiet, the real
mistake keeps firing: core-flow-access (a call inside a private method only ever run as superuser), portal-access
(x.m2o.sudo().field in a customer page; a base.group_everyone row covers portal and public users on 20))."""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_access as va  # noqa: E402
from odoo_agent import verify_traps2 as t2  # noqa: E402

ALL = set(range(1, 80))


def write(root, files):
    for rel, text in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(text)


class FakeIx:
    def __init__(self, src):
        self.src, self.paths, self.depends = src, [], {}

    def q(self, sql, args=()):
        return []


def clear():
    t2.caller_sources.cache_clear() if hasattr(t2.caller_sources, "cache_clear") else None
    t2._screen_calls_at.cache_clear()


# core-flow-access: the call sits in a private method whose own callers all run it as superuser, on records of its self
# (sale_planning _get_slot_calendar_and_resource <- _get_resource_work_info <- self.sudo().with_context(...)._get_...)
SLOT = ("class Slot(models.Model):\n    _inherit = 'm.slot'\n\n"
        "    def _plan(self, vals):\n"
        "        a, b = self.sudo().with_context(\n            x=self.env.context.get('x')\n        )._work_info(vals)\n"
        "        return a\n\n"
        "    def _work_info(self, vals):\n        return self._calendar(vals)\n\n"
        "    def _calendar(self, vals):\n        resource = self.resource_id\n"
        "        if vals.get('resource_id'):\n            resource = self.env['m.resource'].browse(vals['resource_id'])\n"
        "        return resource._validity(1, 2)\n")
with tempfile.TemporaryDirectory() as src:
    write(src, {"addons/m/models/slot.py": SLOT})
    ix = FakeIx(src)
    clear()
    assert t2._callers_all_sudo(ix, "_validity"), "sudo chain two levels up: quiet"
    # still fires: the top caller runs it with the user's rights
    write(src, {"addons/m/models/slot.py": SLOT.replace("self.sudo().with_context(", "self.with_context(")})
    clear()
    assert not t2._callers_all_sudo(ix, "_validity")
    # still fires: the records come from a parameter, not from the superuser self
    write(src, {"addons/m/models/slot.py": SLOT.replace("resource = self.resource_id", "resource = vals['res']")})
    clear()
    assert not t2._callers_all_sudo(ix, "_validity")
    # still fires: a screen may call the private method directly (a JS rpc names it)
    write(src, {"addons/m/models/slot.py": SLOT, "addons/m/static/src/x.js": "orm.call('m.slot', '_calendar', [])\n"})
    clear()
    assert not t2._callers_all_sudo(ix, "_validity")


# portal-access: a customer page reads x.m2o.sudo().name (the link with the user's rights, the field as superuser)
MOD = {
    "__manifest__.py": "{'name': 'm', 'depends': ['base']}\n",
    "models/order.py": ("from odoo import fields, models\n\n\nclass O(models.Model):\n    _name = 'm.order'\n"
                        "    plan_id = fields.Many2one('m.plan', help='p')\n\n\nclass P(models.Model):\n"
                        "    _name = 'm.plan'\n    name = fields.Char(help='n')\n\n\nclass C(models.Model):\n"
                        "    _name = 'm.chan'\n    channel_type = fields.Char(help='t')\n"),
    "controllers/portal.py": ("from odoo import http\nfrom odoo.http import request, route\n\n\n"
                              "class Portal(http.Controller):\n"
                              "    @route('/my/orders', type='http', auth='user', website=True)\n    def orders(self):\n"
                              "        orders = request.env['m.order'].search([])\n"
                              "        return request.render('m.portal_my_orders', {'orders': orders})\n\n"
                              "    @route('/m/forward', type='jsonrpc', auth='public')\n    def forward(self, cid):\n"
                              "        channel = request.env['m.chan'].search([('id', '=', cid)])\n"
                              "        return channel.channel_type\n"),
}
TPL = ('<odoo><template id="portal_my_orders"><t t-call="portal.portal_layout">\n'
       '<t t-foreach="orders" t-as="order">\n<span t-out="{expr}"/>\n</t></t></template></odoo>')


def portal_run(expr, chan_group):
    with tempfile.TemporaryDirectory() as root:
        mod = os.path.join(root, "m")
        csv = ("id,name,model_id,group_id/id,operation,domain\n"
               "o_portal,o,m.order,base.group_portal,r,\"[('partner_id', '=', user.partner_id.id)]\"\n"
               "p_user,p,m.plan,base.group_user,r,\n"
               f"c_rule,c,m.chan,{chan_group},r,\"[('is_member', '=', True)]\"\n")
        write(mod, dict(MOD, **{"security/ir.access.csv": csv, "views/portal.xml": TPL.format(expr=expr)}))
        ix, va._ACCESS = FakeIx(os.path.join(root, "src")), {}
        os.makedirs(ix.src)
        lines = TPL.format(expr=expr).split("\n")
        tpl = [(f[0], f[2]) for f in va.check_portal_templates(ix, os.path.join(mod, "views/portal.xml"), lines, ALL, mod)]
        ctl = open(os.path.join(mod, "controllers/portal.py")).read().split("\n")
        reads = [(f[0], f[2]) for f in va.check_portal_reads(ix, os.path.join(mod, "controllers/portal.py"), ctl, ALL,
                                                             mod, {})]
        return tpl, reads


tpl, reads = portal_run("order.plan_id.sudo().name", "base.group_everyone")
assert tpl == [] and reads == [], (tpl, reads)
tpl, reads = portal_run("order.plan_id.name", "base.group_user")
assert tpl == [(3, "portal-access")], tpl
assert reads == [(14, "portal-access")], reads
print("ok")
