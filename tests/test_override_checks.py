"""Run: python3 tests/test_override_checks.py
Checks helper-vals (stock.move 'name' / 'product_uom' gone in Odoo 20) and override-signature (a portal counter override
without its argument), quiet where a core module calls the method bare.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent.index import Index  # noqa: E402
from odoo_agent.verify_integrations import check_helper_vals, check_override_signature  # noqa: E402

SRC = os.environ.get("ODOO20_SRC", os.path.expanduser("~/workspace/odoo20"))
if not os.path.isdir(SRC):
    print("skipped: no Odoo 20 checkout")
    sys.exit(0)
ix = Index(SRC, [SRC + "/addons", SRC + "/odoo/addons"], quiet=True)
MODEL = '''from odoo import Command, models


class Claim(models.Model):
    _inherit = 'res.partner'

    def _move_vals(self):
        return {'name': 'x', 'product_uom': 1, 'product_id': 1, 'product_uom_qty': 1.0}

    def action_replace(self):
        self.env['stock.picking'].create({'move_ids': [Command.create(self._move_vals())]})
'''
CTRL = '''from odoo.addons.portal.controllers.portal import CustomerPortal


class Portal(CustomerPortal):
    def _prepare_portal_counter_values(self):
        return super()._prepare_portal_counter_values()
'''
d = tempfile.mkdtemp()
try:
    mod = os.path.join(d, "x_mod")
    os.makedirs(os.path.join(mod, "controllers"))
    open(os.path.join(mod, "__manifest__.py"), "w").write("{'name': 'x', 'depends': ['stock', 'portal']}")
    for rel, text, chk in (("m.py", MODEL, check_helper_vals), ("controllers/portal.py", CTRL, check_override_signature)):
        p = os.path.join(mod, rel)
        open(p, "w").write(text)
        lines = text.split("\n")
        got = chk(ix, p, lines, set(range(1, len(lines) + 1)), mod)
        assert got and all(f[1] == "ERROR" for f in got), (rel, got)
        if chk is check_helper_vals:
            msg = " ".join(f[3] for f in got)
            assert "'name'" in msg and "'product_uom'" in msg and "'product_uom_qty'" not in msg, msg
    # the fixed versions are quiet
    for rel, text, chk in (("m.py", MODEL.replace("'name': 'x', 'product_uom': 1", "'uom_id': 1"), check_helper_vals),
                           ("controllers/portal.py", CTRL.replace("(self)", "(self, counter)").replace(
                               "_values()", "_values(counter)"), check_override_signature)):
        p = os.path.join(mod, rel)
        open(p, "w").write(text)
        lines = text.split("\n")
        assert not chk(ix, p, lines, set(range(1, len(lines) + 1)), mod), rel
finally:
    shutil.rmtree(d)

# odoo_where with several members of one model in ONE call: each answer as if asked alone, a NOT FOUND in the middle
# does not stop the others (speed: a build makes many single-member calls, about a fifth of them repeats)
import contextlib  # noqa: E402
import io  # noqa: E402
from odoo_agent import cmd_where  # noqa: E402


def where(*args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            cmd_where.run(ix, list(args))
        except SystemExit as e:
            print(e.code) if e.code and not isinstance(e.code, int) else None
    return buf.getvalue()


both = where("stock.move", "uom_id, name, product_uom_qty")
assert where("stock.move", "uom_id").strip() in both and where("stock.move", "product_uom_qty").strip() in both, both
assert "NOT FOUND" in both and "'name'" in both, both
print("ok")

# settings-default: an Integer setting without default= that the code reads with a fallback of
# 12 is 0 after the first Settings save; quiet with default=, and when the module ships the value as data
import tempfile as _tf  # noqa: E402
from odoo_agent import verify_integrations  # noqa: E402
SET = '''from odoo import fields, models


class S(models.TransientModel):
    _inherit = 'res.config.settings'

    max_turns = fields.Integer(config_parameter='x_mod.max_turns')
'''
USE = "def turns(env):\n    return env['ir.config_parameter'].sudo().get_int('x_mod.max_turns', 12)\n"
with _tf.TemporaryDirectory() as d2:
    m2 = os.path.join(d2, "x_mod")
    os.makedirs(os.path.join(m2, "models"))
    open(os.path.join(m2, "__manifest__.py"), "w").write("{'name': 'x', 'depends': ['base']}")
    open(os.path.join(m2, "models", "use.py"), "w").write(USE)
    for text, data, want in ((SET, "", 1), (SET.replace("max_turns')", "max_turns', default=12)"), "", 0),
                             (SET, "<odoo><record model='ir.config_parameter' id='k'><field name='key'>x_mod.max_turns"
                                   "</field><field name='value'>12</field></record></odoo>", 0)):
        p2 = os.path.join(m2, "models", "res_config_settings.py")
        open(p2, "w").write(text)
        open(os.path.join(m2, "data.xml"), "w").write(data)
        verify_integrations._module_text.cache_clear()
        L2 = text.split("\n")
        got = verify_integrations.check_settings_default(p2, L2, set(range(1, len(L2) + 1)), m2)
        assert len(got) == want and all(g[1] == "ERROR" for g in got), (want, got)
print("ok")


# checks: the company of a serial of a shared product is False, a sudo money compute on res.users, an
# optional upload in a plain portal form (verify_odoo_facts); quiet on the fixed forms
from odoo_agent import verify_odoo_facts  # noqa: E402
with _tf.TemporaryDirectory() as d3:
    m3 = os.path.join(d3, "x_mod")
    os.makedirs(os.path.join(m3, "controllers"))
    os.makedirs(os.path.join(m3, "views"))
    open(os.path.join(m3, "__manifest__.py"), "w").write("{'name': 'x', 'depends': ['stock']}")
    open(os.path.join(m3, "views", "portal.xml"), "w").write("<odoo><template id='t'><form method='post' "
                                                            "enctype='multipart/form-data'><input type='file' name='photos'/>"
                                                            "<textarea name='problem'/></form></template></odoo>")
    CTRL3 = ("def submit(self, lot, **kw):\n    photos = request.httprequest.files.getlist('photos')\n"
             "    return request.env['x.claim'].sudo().create({'company_id': lot.company_id.id, 'lot_id': lot.id})\n")
    p3 = os.path.join(m3, "controllers", "main.py")
    open(p3, "w").write(CTRL3)
    L3 = CTRL3.split("\n")
    got = [g[2] for g in verify_odoo_facts.check_odoo_facts(ix, p3, L3, set(range(1, len(L3) + 1)), m3)]
    assert sorted(got) == ["empty-upload", "lot-company"], got
    FIX3 = CTRL3.replace("getlist('photos')", "getlist('photos')\n    photos = [f for f in photos if f.filename]").replace(
        "lot.company_id.id", "(lot.company_id or request.env.company).id")
    open(p3, "w").write(FIX3)
    L3 = FIX3.split("\n")
    assert not verify_odoo_facts.check_odoo_facts(ix, p3, L3, set(range(1, len(L3) + 1)), m3)
    # the other common filters count too (a build searched 5 minutes for the source of this warning on such code)
    for filt in ("    for f in photos:\n        if not f or not f.filename:\n            continue",
                 "    photos = [f for f in photos if f and f.filename]", "    for f in photos:\n        if f and f.filename:\n            pass"):
        F = CTRL3.replace("getlist('photos')\n", "getlist('photos')\n" + filt + "\n")
        Lf = F.split("\n")
        got = [g[2] for g in verify_odoo_facts.check_odoo_facts(ix, p3, Lf, set(range(1, len(Lf) + 1)), m3)]
        assert "empty-upload" not in got, (filt, got)
    USERS = ("from odoo import fields, models\n\n\nclass U(models.Model):\n    _inherit = 'res.users'\n\n"
             "    x_total = fields.Monetary(string='Total', compute='_compute_x_total')\n\n"
             "    def _compute_x_total(self):\n        for u in self:\n"
             "            u.x_total = sum(self.env['x.line'].sudo().search([('user_id', '=', u.id)]).mapped('amount'))\n")
    p4 = os.path.join(m3, "res_users.py")
    for text, want in ((USERS, ["users-sudo"]), (USERS.replace("for u in self:", "for u in self.filtered(lambda r: r == self.env.user):"), [])):
        open(p4, "w").write(text)
        L4 = text.split("\n")
        assert [g[2] for g in verify_odoo_facts.check_odoo_facts(ix, p4, L4, set(range(1, len(L4) + 1)), m3)] == want, want
print("ok")

# a groupless rule on a core model that drops company-less records (verify_odoo_facts global-company); quiet when
# it keeps False, has a group, or is on the module's own model; same in the ir.rule XML form
with _tf.TemporaryDirectory() as d5:
    m5 = os.path.join(d5, "x_mod")
    os.makedirs(os.path.join(m5, "models"))
    os.makedirs(os.path.join(m5, "security"))
    open(os.path.join(m5, "models", "claim.py"), "w").write("class C(models.Model):\n    _name = 'x.claim'\n")
    p5 = os.path.join(m5, "security", "ir.access.csv")
    CSV = ("id,name,model_id,group_id/id,operation,domain\n"
           "a,a,stock.lot,,r,\"[('company_id', 'in', company_ids)]\"\n"                 # 2: a company-only row
           "b,b,stock.lot,,r,\"[('company_id', 'in', company_ids + [False])]\"\n"       # keeps False
           "c,c,stock.lot,x_mod.group_user,r,\"[('company_id', 'in', company_ids)]\"\n" # has a group
           "d,d,x.claim,,r,\"[('company_id', 'in', company_ids)]\"\n")                  # own model
    L5 = CSV.splitlines()
    got = [(g[0], g[2]) for g in verify_odoo_facts.check_odoo_facts(None, p5, L5, set(range(1, 6)), m5)]
    assert got == [(2, "global-company")], got
    p6 = os.path.join(m5, "security", "rules.xml")
    XML = ('<odoo>\n<record id="r1" model="ir.rule">\n<field name="name">x</field>\n'
           '<field name="model_id" ref="stock.model_stock_lot"/>\n'
           '<field name="domain_force">[(\'company_id\', \'in\', company_ids)]</field>\n</record>\n'
           '<record id="r2" model="ir.rule">\n<field name="model_id" ref="model_x_claim"/>\n'
           '<field name="domain_force">[(\'company_id\', \'in\', company_ids)]</field>\n</record>\n</odoo>')
    L6 = XML.splitlines()
    got = [(g[0], g[2]) for g in verify_odoo_facts.check_odoo_facts(None, p6, L6, set(range(1, len(L6) + 1)), m5)]
    assert got == [(2, "global-company")], got
    # the access file written a moment before the model file: a model no other module defines is the module's own
    class FakeIx:
        src = ""
        def q(self, sql, args=()):
            return [(1,)] if args and args[0] == "stock_lot" else []
    early = CSV.replace("x.claim", "x.warranty")
    got = [(g[0], g[3][:5]) for g in verify_odoo_facts.check_global_company(p5, early.splitlines(), set(range(1, 6)), m5, FakeIx())]
    assert [ln for ln, _m in got] == [2], got
print("ok")

# {{ }} in mail body / QWeb text is printed as-is (verify_odoo_facts qweb-mustache); quiet in subject-like fields,
# t-attf values, t-out, and the deliberate "{{Location name}}" style preview text
XML7 = ('<odoo>\n<record id="m" model="mail.template">\n<field name="subject">Claim {{ object.name }}</field>\n'
        '<field name="body_html" type="html">\n<div>\n<p>Claim <strong>{{ object.name }}</strong></p>\n'   # 6
        '<p><b>Reason:</b> {{ object.reason }}</p>\n'                                                      # 7
        '<a t-attf-href="/my/claims/{{ object.id }}">open</a> <t t-out="object.name"/>\n'
        '<span>{{Location name}}</span>\n</div>\n</field>\n'
        '<field name="lang">{{ object.partner_id.lang }}</field>\n</record>\n</odoo>')
L7 = XML7.splitlines()
got = [(g[0], g[2]) for g in verify_odoo_facts.check_odoo_facts(None, "/x/x_mod/data/mail.xml", L7, set(range(1, len(L7) + 1)), None)]
assert got == [(6, "qweb-mustache"), (7, "qweb-mustache")], got
print("ok")

# a cron reads a window (limit=) and skips records in Python: they starve newer ones (verify_odoo_facts
# cron-skip-window); quiet when the loop marks the record it skips (core ai_documents)
PY8 = ("def _cron_call(self):\n    leads = self.env['crm.lead'].search([], limit=20, order='id')\n"     # 2
       "    for lead in leads:\n        if not lead.phone:\n            continue\n        lead._call()\n"
       "def _cron_sort(self):\n    docs = self.search([('to_sort', '=', True)], limit=20)\n"
       "    for doc in docs:\n        doc.to_sort = False\n        if not doc.ok:\n            continue\n")
L8 = PY8.splitlines()
got = [(g[0], g[2]) for g in verify_odoo_facts.check_odoo_facts(None, "/x/x_mod/models/m.py", L8, set(range(1, len(L8) + 1)), None)]
assert got == [(2, "cron-skip-window")], got
print("ok")

# a core stage / activity type taken by xml id in a new module's logic is not configurable (verify_odoo_facts
# fixed-record); quiet for the generic to-do, a default=, and the module's own records
from odoo_agent import verify_module as _vm  # noqa: E402
_new, _vm.is_new_module = _vm.is_new_module, (lambda m: True)
PY9 = ("def _qualify(self):\n    self.stage_id = self.env.ref('crm.stage_lead2')\n"                       # 2
       "    self.activity_schedule('mail.mail_activity_data_todo')\n"
       "    t = self.env.ref('mail.mail_activity_data_call')\n"                                               # 4
       "stage_id = fields.Many2one('crm.stage', default=lambda self: self.env.ref('crm.stage_lead2', False))\n"
       "    s = self.env.ref('x_mod.stage_new')\n")
L9 = PY9.splitlines()
got = [(g[0], g[2]) for g in verify_odoo_facts.check_odoo_facts(None, "/x/x_mod/models/m.py", L9, set(range(1, len(L9) + 1)), "/x/x_mod")]
_vm.is_new_module = _new
assert got == [(2, "fixed-record"), (4, "fixed-record")], got
print("ok")

# form: the job calls a method that reads the window and hands it to a selecting helper; quiet when the
# domain already excludes the done records and the helper only creates (a _queue_leads shape)
PY10 = ("def _dial(self):\n    leads = self.env['crm.lead'].search([], limit=200, order='create_date')\n"   # 2
        "    for lead in self._due_leads(leads):\n        lead._call()\n"
        "def _cron_dial(self):\n    self._dial()\n"
        "def _cron_enqueue(self):\n    leads = self.env['crm.lead'].search([('ai_call_ids', '=', False)], limit=200)\n"
        "    self._queue_leads(leads)\n")
L10 = PY10.splitlines()
got = [(g[0], g[2]) for g in verify_odoo_facts.check_odoo_facts(None, "/x/x_mod/models/m.py", L10, set(range(1, len(L10) + 1)), None)]
assert got == [(2, "cron-skip-window")], got
print("ok")

# odoo_show takes several comma-separated targets in one call, each part capped on its own
from odoo_agent import mcp_server as _ms  # noqa: E402
_seen = []
_real_call, _ms.call = _ms.call, (lambda argv: (_seen.append(argv), ("line of source\n" * 400, argv[1] == "bad"))[1])
text, err = _ms.show_many("a.b, c.d ,bad")
_ms.call = _real_call
assert _seen == [["show", "a.b"], ["show", "c.d"], ["show", "bad"]], _seen
assert err and text.count("=== ") == 3 and len(text) < 3 * 3300, (err, len(text))
print("ok")

# a lead-linked model the Sales Own Documents group reads with no owner rule (verify_odoo_facts own-docs); quiet
# with an owner domain row, for a wizard, and for a config model whose lead link is a helper (test_lead_id)
with _tf.TemporaryDirectory() as d11:
    m11 = os.path.join(d11, "x_mod")
    os.makedirs(os.path.join(m11, "models"))
    os.makedirs(os.path.join(m11, "security"))
    open(os.path.join(m11, "models", "m.py"), "w").write(
        "class Call(models.Model):\n    _name = 'x.call'\n    lead_id = fields.Many2one('crm.lead')\n\n"
        "class Camp(models.Model):\n    _name = 'x.camp'\n    test_lead_id = fields.Many2one('crm.lead')\n\n"
        "class Wiz(models.TransientModel):\n    _name = 'x.wiz'\n    lead_id = fields.Many2one('crm.lead')\n")
    CSV11 = ("id,name,model_id,group_id/id,operation,domain\n"
             "a,a,x.call,sales_team.group_sale_salesman,r,\n"                   # 2
             "b,b,x.camp,sales_team.group_sale_salesman,r,\n"
             "c,c,x.wiz,sales_team.group_sale_salesman,crud,\n")
    p11 = os.path.join(m11, "security", "ir.access.csv")
    open(p11, "w").write(CSV11)
    _vm.is_new_module = lambda m: True
    L11 = CSV11.splitlines()
    got = [(g[0], g[2]) for g in verify_odoo_facts.check_odoo_facts(None, p11, L11, set(range(1, 5)), m11)]
    assert got == [(2, "own-docs")], got
    open(p11, "w").write(CSV11 + "d,d,x.call,sales_team.group_sale_salesman,r,\"[('lead_id.user_id', '=', user.id)]\"\n")
    L11 = open(p11).read().splitlines()
    assert not verify_odoo_facts.check_own_docs(p11, L11, set(range(1, 6)), m11)
    _vm.is_new_module = _new
# the model_id ref with its attributes reversed (core sale/security/ir_rules.xml writes it so)
XML12 = ('<odoo>\n<record id="r" model="ir.rule">\n<field ref="stock.model_stock_lot" name="model_id"/>\n'
         '<field name="domain_force">[(\'company_id\', \'in\', company_ids)]</field>\n</record>\n</odoo>')
L12 = XML12.splitlines()
got = [(g[0], g[2]) for g in verify_odoo_facts.check_odoo_facts(None, "/x/x_mod/security/r.xml", L12, set(range(1, 7)), "/x/x_mod")]
assert got == [(2, "global-company")], got
print("ok")

# env(...).sudo() raises AttributeError (an Environment has no sudo); quiet on records' sudo()
PY13 = ("def _get(self, t):\n    return request.env(user=2).sudo()['x.call'].browse(1)\n"                # 2
        "def _ok(self):\n    return request.env(user=2, su=True)['x.call'], self.env['x.call'].sudo()\n")
L13 = PY13.splitlines()
got = [(g[0], g[2]) for g in verify_odoo_facts.check_odoo_facts(None, "/x/x_mod/controllers/main.py", L13, set(range(1, 5)), None)]
assert got == [(2, "env-sudo")], got
# a menu under a core menu that core ships inactive (sale.sale_menu_root until sale_management)
if os.path.isdir(os.path.expanduser("~/workspace/odoo20/addons/sale_management")):
    class _Ix:
        src = os.path.expanduser("~/workspace/odoo20")
        depends = {"x_mod": ["sale", "account"], "sale": [], "account": []}
    XML14 = ('<odoo>\n<menuitem id="m_root" name="Commissions" parent="sale.sale_menu_root"/>\n'       # 2
             '<menuitem id="m_ok" name="Commissions" parent="account.menu_finance"/>\n</odoo>')
    L14 = XML14.splitlines()
    _vm.is_new_module = lambda m: True
    got = [(g[0], g[2]) for g in verify_odoo_facts.check_hidden_menu(_Ix, "/x/x_mod/views/menus.xml", L14, {1, 2, 3, 4}, "/x/x_mod")]
    assert got == [(2, "hidden-menu")], got
    _Ix.depends["x_mod"] = ["sale_management"]
    _Ix.depends["sale_management"] = ["sale"]
    assert not verify_odoo_facts.check_hidden_menu(_Ix, "/x/x_mod/views/menus.xml", L14, {1, 2, 3, 4}, "/x/x_mod")
    _vm.is_new_module = _new
print("ok")

# dialing phone numbers without Odoo's phone blacklist (verify_odoo_facts phone-blacklist), once on the manifest
with _tf.TemporaryDirectory() as d15:
    m15 = os.path.join(d15, "x_mod")
    os.makedirs(os.path.join(m15, "models"))
    open(os.path.join(m15, "__manifest__.py"), "w").write("{'name': 'x', 'depends': ['crm']}")
    open(os.path.join(m15, "models", "m.py"), "w").write(
        "def _place(self):\n    requests.post(BASE + '/Calls.json', data={'To': self.lead_id.phone})\n")
    _vm.is_new_module = lambda m: True
    man = os.path.join(m15, "__manifest__.py")
    assert [g[2] for g in verify_odoo_facts.check_phone_blacklist(man, {1}, m15)] == ["phone-blacklist"]
    open(os.path.join(m15, "models", "m.py"), "a").write("    # skip lead.phone_sanitized_blacklisted\n")
    assert not verify_odoo_facts.check_phone_blacklist(man, {1}, m15)
    _vm.is_new_module = _new
print("ok")

# a meeting for a lead without opportunity_id is not counted on the lead (verify_odoo_facts meeting-lead)
PY16 = ("def _book(self, lead):\n    vals = {'name': 'Meet', 'res_model': 'crm.lead', 'res_id': lead.id}\n"
        "    return self.env['calendar.event'].sudo().create(vals)\n"                                     # 3
        "def _book_ok(self, lead):\n    return self.env['calendar.event'].create({'name': 'M', 'opportunity_id': lead.id})\n")
L16 = PY16.splitlines()
got = [(g[0], g[2]) for g in verify_odoo_facts.check_odoo_facts(None, "/x/x_mod/models/m.py", L16, set(range(1, 6)), None)]
assert got == [(3, "meeting-lead")], got
print("ok")

# the pre-17 Settings markup (verify_odoo_facts settings-markup)
XML17 = ('<odoo><record id="v" model="ir.ui.view"><field name="arch" type="xml">\n'
         '<div class="app_settings_block" data-string="Warranty" string="Warranty"/>\n</field></record></odoo>')
L17 = XML17.splitlines()
got = [(g[0], g[2]) for g in verify_odoo_facts.check_odoo_facts(None, "/x/x_mod/views/res_config.xml", L17, {1, 2, 3}, None)]
assert got == [(2, "settings-markup")], got
print("ok")

# Odoo 20: a My Account card counting what the customer creates there is hidden at 0 (verify_odoo_facts
# portal-card-zero); quiet when it counts what the customer owns (machines)
with _tf.TemporaryDirectory() as d18:
    m18 = os.path.join(d18, "x_mod")
    for sub in ("controllers", "data", "models"):
        os.makedirs(os.path.join(m18, sub))
    open(os.path.join(m18, "models", "m.py"), "w").write("class C(models.Model):\n    _name = 'x.claim'\n")
    CTRL18 = ("class P(CustomerPortal):\n    def _prepare_portal_counter_values(self, counter):\n"
              "        if counter == 'claim_count':\n            return 'x.claim', [], 'read'\n"
              "        if counter == 'machine_count':\n            return 'stock.lot', [], 'read'\n"
              "    @http.route('/my/claims/new', methods=['POST'])\n    def new(self, **kw):\n"
              "        request.env['x.claim'].sudo().create({})\n")
    open(os.path.join(m18, "controllers", "portal.py"), "w").write(CTRL18)
    card = ('<odoo>\n<record id="c" model="portal.entry">\n<field name="url">/my/claims</field>\n'
            '<field name="placeholder_count">%s</field>\n</record>\n</odoo>')
    _vm.is_new_module = lambda m: True
    p18 = os.path.join(m18, "data", "portal.xml")
    L18 = (card % "claim_count").splitlines()
    assert [g[2] for g in verify_odoo_facts.check_odoo_facts(None, p18, L18, set(range(1, 7)), m18)] == ["portal-card-zero"]
    L18 = (card % "machine_count").splitlines()
    assert not verify_odoo_facts.check_portal_card_zero(p18, L18, set(range(1, 7)), m18)
    # is_config_card does not keep a card with a counter visible: still said, with core's JS patch as the fix
    L18 = (card % "claim_count").replace("</record>", '<field name="is_config_card" eval="True"/></record>').splitlines()
    got = verify_odoo_facts.check_portal_card_zero(p18, L18, set(range(1, 7)), m18)
    assert got and "getCountersAlwaysDisplayed" in got[0][3] and "concat(['claim_count'])" in got[0][3], got
    # the frontend patch keeps it visible at 0: quiet
    os.makedirs(os.path.join(m18, "static", "src"))
    open(os.path.join(m18, "static", "src", "portal.js"), "w").write(
        "patch(PortalHomeCounters.prototype, { getCountersAlwaysDisplayed() { return super"
        ".getCountersAlwaysDisplayed(...arguments).concat(['claim_count']); } });\n")
    assert not verify_odoo_facts.check_portal_card_zero(p18, L18, set(range(1, 7)), m18)
    _vm.is_new_module = _new
print("ok")

# code quality (verify_odoo_facts): _action_done called directly, send_mail with no chatter log, unlink that raises;
# quiet for an override's super()._action_done() and a send_mail followed by message_post
with _tf.TemporaryDirectory() as d19:
    m19 = os.path.join(d19, "x_mod")
    os.makedirs(os.path.join(m19, "models"))
    PY19 = ("class C(models.Model):\n    _inherit = ['mail.thread']\n"
            "    def a(self):\n        self.picking_id._action_done()\n"                               # 4
            "    def _action_done(self):\n        return super()._action_done()\n"
            "    def b(self):\n        self.env.ref('x.t').send_mail(self.id)\n"                         # 8
            "    def c(self):\n        self.env.ref('x.t').send_mail(self.id)\n        self.message_post(body='x')\n"
            "    def unlink(self):\n        raise UserError('no')\n"                                    # 12: the def
            # core shapes (stock_picking.py, stock_quant.py 20): the done step itself, moves the function creates
            "    def button_validate(self):\n        self.move_ids._action_done()\n"
            "    def d(self):\n        moves = self.env['stock.move'].create({})\n        moves._action_done()\n")
    p19 = os.path.join(m19, "models", "m.py")
    open(p19, "w").write(PY19)
    _vm.is_new_module = lambda m: True
    L19 = PY19.splitlines()
    got = sorted((g[0], g[2]) for g in verify_odoo_facts.check_code_quality(p19, L19, set(range(1, len(L19) + 1)), m19))
    _vm.is_new_module = _new
    assert got == [(4, "action-done"), (8, "send-mail-thread"), (12, "unlink-raise")], got
print("ok")

# the portal group with create / write on a module model (verify_odoo_facts portal-write), both CSV formats
CSV20 = ("id,name,model_id,group_id/id,operation,domain\n"
         "a,a,x.claim,base.group_portal,cr,\"[('partner_id', 'child_of', user.commercial_partner_id.id)]\"\n"   # 2
         "b,b,x.claim,base.group_portal,r,\n")
CSV17 = ("id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink\n"
         "a,a,model_x_claim,base.group_portal,1,1,0,0\n"                                                         # 2
         "b,b,model_x_claim,base.group_user,1,1,1,1\n")
_vm.is_new_module = lambda m: True
# the module's own claim links a serial number (stock.lot) the portal may not read: the warranty-claim exploit shape
_pw = _tf.mkdtemp()
_pm = os.path.join(_pw, "x_mod")
os.makedirs(os.path.join(_pm, "models"))
open(os.path.join(_pm, "models", "claim.py"), "w").write(
    "class C(models.Model):\n    _name = 'x.claim'\n    partner_id = fields.Many2one('res.partner')\n"
    "    lot_id = fields.Many2one('stock.lot')\n")
for csv_text in (CSV20, CSV17):
    L = csv_text.splitlines()
    got = [(g[0], g[2]) for g in verify_odoo_facts.check_portal_write(_pm + "/security/a.csv", L, {1, 2, 3}, _pm)]
    assert got == [(2, "portal-write")], got
# the Odoo way: the model's own per-record access logic (knowledge user_has_write_access, mail res_access_write) needs
# no finding; own records only is a WARN (links can still point at others' records); nothing is an ERROR; 20 spells
# write "u"; a row whose domain spans lines does not shift the next row's line number
CSV20b = ("id,name,model_id,group_id/id,operation,domain\n"
          "a,a,x.claim,base.group_portal,cu,\"[('article_id.user_has_write_access', '=', True)]\"\n"      # 2: silent
          "b,b,x.claim,base.group_portal,cu,\"[\n    ('partner_id', '=', user.partner_id.id),\n]\"\n"     # 3-5: WARN
          "c,c,x.note,base.group_portal,u,\n")                                                                # 6: ERROR
L = CSV20b.splitlines()
got = [(g[0], g[1]) for g in verify_odoo_facts.check_portal_write(_pm + "/security/a.csv", L, set(range(1, 7)), _pm)]
assert got == [(3, "WARN"), (6, "ERROR")], got
__import__("shutil").rmtree(_pw)
_vm.is_new_module = _new
print("ok")

# a button that needs a field the form shows only after that same button ran (verify_odoo_facts hidden-required)
with _tf.TemporaryDirectory() as d20:
    m20 = os.path.join(d20, "x_mod")
    os.makedirs(os.path.join(m20, "models"))
    open(os.path.join(m20, "models", "m.py"), "w").write(
        "class C(models.Model):\n    _name = 'x.claim'\n    solution = fields.Selection([('r', 'R')])\n"
        "    lot_id = fields.Many2one('stock.lot')\n"
        "    def action_replace(self):\n        if not self.lot_id:\n            raise UserError('x')\n"
        "        self.solution = 'replace'\n")
    V = ('<form>\n<button name="action_replace" type="object" string="Replace"/>\n'
         '<field name="solution" readonly="1"/>\n<field name="lot_id" invisible="solution != \'replace\'"/>\n</form>')
    L20 = V.splitlines()
    got = [(g[0], g[2]) for g in verify_odoo_facts.check_hidden_required("/x/x_mod/views/v.xml", L20, {1, 2, 3, 4, 5}, m20)]
    assert got == [(4, "hidden-required")], got
    L20 = V.replace(' readonly="1"', "").splitlines()      # the user picks the solution first: no deadlock
    assert not verify_odoo_facts.check_hidden_required("/x/x_mod/views/v.xml", L20, {1, 2, 3, 4, 5}, m20)
print("ok")

# Odoo 20: a groupless ir.access row with no domain grants nothing (verify_odoo_facts access-noop)
CSV21 = ("id,name,model_id,group_id/id,operation,domain\n"
         "a,a,x.line,,r,\n"                                                              # 2
         "b,b,x.line,,r,\"[('company_id', 'in', company_ids)]\"\n"
         "c,c,x.line,base.group_user,r,\n")
_vm.is_new_module = lambda m: True
L21 = CSV21.splitlines()
got = [(g[0], g[2]) for g in verify_odoo_facts.check_access_noop("/x/x_mod/security/ir.access.csv", L21, {1, 2, 3, 4}, "/x/x_mod")]
_vm.is_new_module = _new
assert got == [(2, "access-noop")], got
print("ok")

# the date is asked in an AI tool schema and no prompt gives today's date (prompt-no-date);
# quiet once the system prompt carries the date
from odoo_agent import verify_traps2 as _t2  # noqa: E402
PY22 = ("TOOLS = [{'name': 'book', 'parameters': {'start': {'type': 'string',\n"
        "    'description': 'Local start time as YYYY-MM-DDTHH:MM.'}}}]\n"                                # 2
        "class C(models.Model):\n    def _messages(self):\n"
        "        return [{'role': 'system', 'content': self.agent.prompt}]\n")
got = [(g[0], g[2]) for g in _t2._prompt_no_date(PY22, {1, 2, 3, 4, 5}, None, None)]
assert got == [(2, "prompt-no-date")], got
PY22b = PY22.replace("self.agent.prompt}", "self.agent.prompt + fields.Datetime.now().strftime('%A %Y-%m-%d')}")
assert not _t2._prompt_no_date(PY22b, {1, 2, 3, 4, 5}, None, None)
print("ok")

# a customer page creating the module's record without sudo (verify_odoo_facts portal-create-nosudo);
# quiet with sudo and for a core model
with _tf.TemporaryDirectory() as d23:
    m23 = os.path.join(d23, "x_mod")
    os.makedirs(os.path.join(m23, "models"))
    os.makedirs(os.path.join(m23, "controllers"))
    open(os.path.join(m23, "models", "m.py"), "w").write("class C(models.Model):\n    _name = 'x.claim'\n")
    PY23 = ("class P(CustomerPortal):\n    @http.route('/my/claims/new', type='http', auth='user', methods=['POST'])\n"
            "    def new(self, **kw):\n        request.env['x.claim'].create({'name': 'x'})\n"                   # 4
            "        request.env['x.claim'].sudo().create({'name': 'y'})\n"
            "        request.env['mail.message'].create({})\n")
    p23 = os.path.join(m23, "controllers", "portal.py")
    _vm.is_new_module = lambda m: True
    L23 = PY23.splitlines()
    got = [(g[0], g[2]) for g in verify_odoo_facts.check_portal_create_nosudo(p23, L23, set(range(1, 7)), m23)]
    _vm.is_new_module = _new
    assert got == [(4, "portal-create-nosudo")], got
print("ok")
