"""Run: python3 tests/test_round7_api.py
Core sweep shapes of self-in-loop, api, required-compute, demo-in-code and load-order that are correct Odoo code stay
quiet; the real bug shape of each still fires.
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import verify_data, verify_flow, verify_removed, verify_traps5  # noqa: E402
from odoo_agent.verify_loops import check_loops  # noqa: E402

oc = SourceFileLoader("odoo_check_r7", os.path.join(HERE, "..", "bin", "odoo-check")).load_module()
TMP = tempfile.mkdtemp()


def write(rel, text):
    p = os.path.join(TMP, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


def loops(src):
    lines = src.split("\n")
    return [f[0] for f in check_loops(lines, set(range(1, len(lines) + 1)), ast.parse(src)) if f[2] == "self-in-loop"]


# ── self-in-loop: every caller in the file hands one record (mrp_unbuild action_unbuild ensure_one) ──
CALLED = """class U(models.Model):
    def action_unbuild(self):
        self.ensure_one()
        return self._generate_moves()

    def _generate_moves(self):
        for unbuild in self:
            unbuild.x = self.product_id
"""
assert loops(CALLED) == [], loops(CALLED)
PER_REC = CALLED.replace("        self.ensure_one()\n        return self._generate_moves()",
                         "        for rec in self:\n            rec._generate_moves()")
assert loops(PER_REC) == [], "called on the loop variable of `for rec in self`"
assert loops(CALLED.replace("        self.ensure_one()\n", "")) == [7], "a caller without ensure_one: many records"
assert loops(CALLED.replace("    def action_unbuild(self):\n        self.ensure_one()\n        return self._generate_moves()\n", "")) \
    == [5], "no caller in the file (a button, another module): fires"
# a loop over a list of recordsets, the variable filtered again (sale_subscription _handle_automatic_invoices)
LISTED = PER_REC.replace("for rec in self:\n            rec._generate_moves()",
                         "for rec in groups:\n            rec = rec.filtered(bool)\n            rec._generate_moves()")
assert loops(LISTED) == [9], loops(LISTED)
# the framework calls these on many records: a constraint / a compute named in a field
CONS = CALLED.replace("    def _generate_moves(self):", "    @api.constrains('a')\n    def _generate_moves(self):")
assert loops(CONS) == [9], loops(CONS)
COMP = CALLED.replace("class U(models.Model):\n", "class U(models.Model):\n    x = fields.Char(compute='_generate_moves')\n")
assert loops(COMP) == [9], loops(COMP)
PUB = CALLED.replace("_generate_moves", "generate_moves")
assert loops(PUB) == [8], "a public method is an RPC / button entry point"
print("ok: self-in-loop callers")

# the loop returns in its first pass (pos_session action_pos_session_closing_control); a bound method handed on
RET = "def close(self):\n    for s in self:\n        stop = self.stop_at\n        if s.x:\n            return 1\n        return 2\n"
assert loops(RET) == [], loops(RET)
assert loops(RET.replace("        return 2\n", "        s.y = 2\n")) == [3], "a loop that goes on: fires"
BOUND = "class C(models.Model):\n    def log_xml(self, x):\n        pass\n\n    def go(self):\n        for c in self:\n" \
        "            ShipRocket(c, self.log_xml)\n"
assert loops(BOUND) == [], "self.log_xml is a method of the class (delivery_shiprocket)"
print("ok: self-in-loop first-pass return, bound method")

# ── api (verify_removed): a test helper's object and a namedtuple are no records ──
MOD = os.path.dirname(write("rm/__manifest__.py", "{}"))
write("rm/wizard/w.py", "from collections import namedtuple\nKey = namedtuple('Key', ['date', 'journal_name'])\n")


class RemovedIx:
    src = TMP

    def __init__(self):
        self._removed_names = {"connected", "journal_name", "gone_field"}     # removed_names() reads the instance


def removed(src, xml=False):
    lines = src.split("\n")
    fn = verify_removed.check_removed_names_xml if xml else verify_removed.check_removed_names
    return [f[0] for f in fn(RemovedIx(), lines, set(range(1, len(lines) + 1)), MOD, {}, path=os.path.join(MOD, "x"))]


WS = """class TestWs(HttpCase):
    def test_a(self):
        ws = self.websocket_connect()
        self.assertTrue(ws.connected)
        for w in self._websockets:
            w.connected
        rec = self.env['res.partner'].search([])
        rec.gone_field
"""
assert removed(WS) == [8], removed(WS)                      # bus tests: ws is a websocket-client object
TPL = '<t t-foreach="moves" t-as="k"><x t-att-a="k.journal_name"/><y t-att-b="k.gone_field"/></t>'
assert removed(TPL, xml=True) == [1] and len(verify_removed.check_removed_names_xml(
    RemovedIx(), [TPL], {1}, MOD, {}, path="v.xml")) == 1     # journal_name is the module's namedtuple field
print("ok: api test helpers, namedtuple fields")

# ── required-compute: only a dict literal without the field counts (account_fleet create(val_list)) ──
assert oc._dicts_without("", "{'a': 1}", "name") is True
assert oc._dicts_without("", "[{'name': 1}, {'name': 2}]", "name") is False
assert oc._dicts_without("", "val_list", "name") is None                  # values built elsewhere: not readable
assert oc._dicts_without("v = {'a': 1}\n", "v", "name") is True           # a variable holding a literal without it
assert oc._dicts_without("v = {'a': 1}\nv['name'] = 2\n", "v", "name") is None
assert oc._dicts_without("", "{**kw}", "name") is None and oc._dicts_without("", "{**kw, 'name': 1}", "name") is False
write("rc/__manifest__.py", "{}")
P = write("rc/models/a.py", "class A(models.Model):\n    _name = 'rc.a'\n\n\ndef f(env, vals):\n    env['rc.a'].create(vals)\n")
assert oc._creates_without(P, "rc.a", "name") is False
write("rc/models/b.py", "def g(env):\n    env['rc.a'].create({'x': 1})\n")
assert oc._creates_without(P, "rc.a", "name") is True
REQ = "from odoo import fields, models\n\n\nclass A(models.Model):\n    _name = 'rc.a'\n\n    c = fields.Char(required=True, store=True{c})\n"


class Ctx:
    version, src, tickets, rules = 19, None, False, set()

    def model_exists(self, n):
        return True

    def field_exists(self, c, n):
        return False


def req(c):
    lines = REQ.format(c=c).split("\n")
    out = []
    oc.check_py(write("rc/models/c.py", "\n".join(lines)), lines, set(range(1, len(lines) + 1)), Ctx(), out)
    return [f[0] for f in out if f[2] == "required-compute"]


assert req(", compute=False") == []                       # l10n_ch_caf insurance_code: the compute switched off
assert req(", compute='_c'") == [7]
print("ok: required-compute dict literals, compute=False")

# ── api in a test decorated @skip never runs (documents test_documents_document.py) ──
SK = ["from unittest import skip", "class T:", "    @skip('todo')", "    def test_a(self):", "        x.gone()",
      "    def test_b(self):", "        x.gone()"]
assert oc._skipped_spans(SK) == [(3, 5)] or oc._skipped_spans(SK) == [(4, 5)], oc._skipped_spans(SK)
print("ok: skipped tests")

# ── load-order: _update_xmlids in the file, groups inside a QWeb template ──
LO = os.path.dirname(write("lo/__manifest__.py", "{'data': ['data/d.xml', 'security/s.xml']}"))
write("lo/security/s.xml", '<odoo><record id="grp" model="res.groups"><field name="name">G</field></record></odoo>\n')


def load_order(text):
    lines = text.split("\n")
    p = write("lo/data/d.xml", text)
    return [f[0] for f in verify_data.check_load_order(p, lines, set(range(1, len(lines) + 1)), LO, {}) if f[2] == "load-order"]


XID = """<odoo>
<function model="ir.model.data" name="_update_xmlids">
    <value eval="[{'xml_id': f'lo.{x}'} for x in ['room']]"/>
</function>
<record id="o" model="sale.order.line"><field name="product_id" ref="room"/></record>
<record id="p" model="sale.order.line"><field name="product_id" ref="nowhere"/></record>
</odoo>"""
assert load_order(XID) == [6], load_order(XID)
QW = """<odoo>
<template id="t"><div groups="lo.grp">x</div></template>
<record id="v" model="ir.ui.view"><field name="arch" type="xml"><form><field name="a" groups="lo.grp"/></form></field></record>
</odoo>"""
assert load_order(QW) == [3], load_order(QW)     # a form view's groups are checked at load; QWeb at render
print("ok: load-order _update_xmlids, qweb groups")

# ── load-order (default): a date's attribute is no field read; a wizard has no rows at install ──
CD = os.path.dirname(write("cd/__manifest__.py", "{}"))
write("cd/models/res_company.py", "class C(models.Model):\n    _inherit = 'res.company'\n    year = fields.Integer()\n"
      "    pw = fields.Char()\n")
verify_flow.own_classes = lambda ix, m: True
verify_flow.member_hits = lambda ix, m, f: ([], None)
verify_flow._model_init_order = lambda moddir, vfs: []


def cross(src):
    lines = src.split("\n")
    return [f[0] for f in verify_flow.check_cross_defaults(None, lines, set(range(1, len(lines) + 1)), CD, {})]


BASE = "from odoo import fields, models\n\n\nclass W(models.{b}):\n    _inherit = 'x.w'\n\n    a = fields.Char(default={d})\n"
assert cross(BASE.format(b="Model", d="lambda self: fields.Date.today().year")) == []
assert cross(BASE.format(b="Model", d="lambda self: self.env.company.pw")) == [7]
assert cross(BASE.format(b="TransientModel", d="lambda self: self.env.company.pw")) == []
print("ok: load-order defaults")

# ── demo-in-code: a hook that only acts when the demo record is there ──
verify_traps5._demo_only = lambda ix, xid: xid.startswith("m.demo")


def demo(src):
    lines = src.split("\n")
    return [f[0] for f in verify_traps5.check_demo_in_code(object(), lines, set(range(1, len(lines) + 1)))]


EARLY = "def hook(env):\n    c = env.ref('m.demo_c', raise_if_not_found=False)\n    if not c or env['x'].search_count([]):\n" \
        "        return\n    c.write({})\n"
assert demo(EARLY) == []
ANDED = "def route(self):\n    a = env.ref('m.demo_a', raise_if_not_found=False)\n    return {'a': a and a.id}\n"
assert demo(ANDED) == [2], "the page only works with demo data (ai_website_helpdesk ai.ai_agent_1)"
LOOPED = "def hook(env):\n    for company in env['res.company'].search([]):\n        company.x()\n" \
         "    company = env.ref('m.demo_co', raise_if_not_found=False)\n    if company:\n        company.y()\n"
assert demo(LOOPED) == []
USED = "def f(env):\n    p = env.ref('m.demo_p', raise_if_not_found=False)\n    lines.write({'product_id': p.id})\n"
assert demo(USED) == [2], "used on real records without a test: the bug"
HARD = "def hook(env):\n    p = env.ref('m.data_p', raise_if_not_found=False)\n    if p:\n" \
       "        p.write({'t': env.ref('m.demo_t').id})\n"
assert demo(HARD) == [4], "a hard ref to demo data raises without demo"
print("ok: demo-in-code guards")

# ── api typing (types.py Types.roots): a name bound again to another model / a plain value has no one model ──
from odoo_agent.types import Types  # noqa: E402


class FakeTypes(Types):
    FIELDS = {("t.task", "order_line"): "sale.order.line", ("t.wiz", "tracking_line_ids"): "t.line"}

    def comodel(self, model, field):
        return self.FIELDS.get((model, field))


def typed(body, model="t.wiz"):
    return FakeTypes(None).roots(body, model)


COMPOSER = "def f(self):\n    composer = self.env['sms.composer'].create({})\n" \
           "    composer = self.env['whatsapp.composer'].create({})\n    composer._send()\n"
assert "composer" not in typed(COMPOSER), "pos_enterprise_sms_whatsapp: rebound to another model"
assert typed(COMPOSER.replace("whatsapp.composer", "sms.composer"))["composer"] == "sms.composer"
PARTNER = "def f(self):\n    partner = self.env['res.partner'].search([])\n    names = {}\n" \
          "    hits = [partner for partner in names if 'a' in partner.split()]\n"
assert "partner" not in typed(PARTNER), "account_invoice_extract: the comprehension walks dict keys"
TAGS = "def f(self, options):\n    tags = options.get('tag')\n    tags = self.env['blog.tag'].browse([])\n"
assert "tags" not in typed(TAGS), "website_blog: a plain value first"
LAMBDA = "def f(self):\n    for line in self.tracking_line_ids:\n        line.x()\n" \
         "    self.env['t.task'].order_line.filtered(lambda line: line.get_parent_section_line())\n"
assert "line" not in typed(LAMBDA), "industry_fsm_stock: the lambda's line is a sale.order.line"
assert typed("def f(self):\n    for line in self.tracking_line_ids:\n        line.bad()\n")["line"] == "t.line"
print("ok: api typing rebinds")

# ── r7-misc rows in these files ──
from odoo_agent import verify_framework  # noqa: E402
from odoo_agent.verify_flow import check_markup  # noqa: E402


def xss(src):
    lines = src.split("\n")
    return [f[0] for f in check_markup(lines, set(range(1, len(lines) + 1))) if f[2] == "xss"]


# xss: an f-string splicing only fixed text (l10n_be_reports VAT XML, whatsapp _("joined the channel"))
assert xss("x = Markup(f'<a>{\"<b/>\" if q else \"\"}</a>%(v)s') % vals\n") == []
assert xss("x = Markup(f'<div>{_(\"joined the channel\")}</div>')\n") == []
assert xss("x = Markup(f'<b>{partner.name}</b>')\n") == [1], "a record value in the f-string: not escaped"
assert xss("x = Markup('<b>%(n)s</b>' % {'n': post.name})\n") == [1], "% inside Markup(): not escaped (hr_job_post)"
print("ok: xss fixed text")

# read_group: 20's read_group(domain, groupby, aggregates) is the public API; the old fields= / lazy= form is not
RG = "class A(models.Model):\n    _name = 'a'\n\n    def f(self):\n        return self.env['b'].read_group([], ['u'], ['__count'])\n" \
     "\n    def g(self):\n        return self.env['b'].read_group([], fields=['u'], groupby=['u'], lazy=False)\n"


def rg(version):
    lines = RG.split("\n")
    C = type("C", (Ctx,), {"version": version})
    out = []
    oc.check_py(write("rg/models/a.py", RG), lines, set(range(1, len(lines) + 1)), C(), out)
    return [f[0] for f in out if f[2] == "read_group"]


write("rg/__manifest__.py", "{}")
assert rg(20) == [8], rg(20)
assert rg(19) == [5, 8], rg(19)
print("ok: read_group 20 signature")

# qweb: an Owl template the module ships to the browser, the module's own markup in a non-view record
QM = os.path.dirname(write("qm/__manifest__.py", "{}"))
write("qm/models/ir_ui_view.py", "class V(models.Model):\n    _inherit = 'ir.ui.view'\n\n"
      "    def _get_xml_ids_to_load(self):\n        return super()._get_xml_ids_to_load() + ['qm.receipt']\n")
QX = ['<odoo>', '<template id="receipt"><t t-esc="line"/></template>', '<template id="page"><t t-esc="x"/></template>',
      '<record id="a" model="l10n_mx_edi.addenda"><field name="arch" type="xml"><t t-xml-node="addenda"/></field></record>',
      '<record id="m" model="mail.template"><field name="body_html"><t t-raw="x"/></field></record>', '</odoo>']
client, records = verify_data._not_server_qweb(os.path.join(QM, "data/r.xml"), QX)
assert 2 in client and 3 not in client and 4 in records and 5 in records, (client, records)
print("ok: qweb client / non-view records")

# deprecated: the class's own method of that name is not the deprecated Model API (pos_urban_piper controller)
verify_framework.framework_facts = lambda src: (frozenset(), frozenset(), {}, frozenset(),
                                                {"_check_access": "use check_access"})
CTRL = ["class C(http.Controller):", "    def _check_access(self, a):", "        pass", "    def go(self):",
        "        self._check_access(1)"]
FakeSrc = type("I", (), {"src": TMP})
assert verify_framework.check_framework_names(FakeSrc(), CTRL, {5}) == []
assert [f[0] for f in verify_framework.check_framework_names(FakeSrc(), CTRL[3:], {2})] == [2]
print("ok: deprecated own method")


class FakeMod:
    def __init__(self, py, xml="", js=""):
        self.real, self.py, self.xml, self.js = {"m.py": py}, {"m.py": py}, xml, js

    def buttons(self):
        return set(re_findall(r'name="(\w+)"', self.xml))


from re import findall as re_findall  # noqa: E402


def t5(fn, src, mod, *a):
    return [f[0] for f in fn(ast.parse(src), set(range(1, len(src.split("\n")) + 1)), mod, *a)]


# commit-in-request: a commit the caller asks for with a flag parameter (sale_tiktok _sync_inventory(auto_commit))
CIR = "class S(models.Model):\n    _name = 's'\n\n    def action_sync(self, auto_commit=True):\n" \
      "        if auto_commit:\n            self.env['ir.cron']._commit_progress(1)\n"
assert t5(verify_traps5.check_commit_in_request, CIR, FakeMod(CIR, '<button name="action_sync" type="object"/>')) == []
CIR3 = CIR.replace("if auto_commit:", "if auto_commit and self.ids:")
assert t5(verify_traps5.check_commit_in_request, CIR3, FakeMod(CIR3, '<button name="action_sync" type="object"/>')) == []
CIR2 = CIR.replace("        if auto_commit:\n            self", "        self")
assert t5(verify_traps5.check_commit_in_request, CIR2, FakeMod(CIR2, '<button name="action_sync" type="object"/>')) == [5]
print("ok: commit-in-request flag")

# noop-action: an empty method behind a developer-only button is a hook (hr_payroll action_export_payslip)
NOOP = "class P(models.Model):\n    _name = 'p'\n\n    def action_export(self):\n        pass\n"
dev = '<button name="action_export" type="object" invisible="not is_superuser"/>'
assert t5(verify_traps5.check_noop_action, NOOP, FakeMod(NOOP, dev)) == []
assert t5(verify_traps5.check_noop_action, NOOP, FakeMod(NOOP, '<button name="action_export" type="object"/>')) == [4]
print("ok: noop-action developer button")

# stale-compute: @api.depends built in code (hr_payroll 20 _compute_issues) cannot be judged
SC = "class P(models.Model):\n    _name = 'p'\n    n = fields.Integer(compute='_c', store=True)\n\n" \
     "    @api.depends({deps})\n    def _c(self):\n        self.n = self.env['x'].search_count([])\n"
assert [f[0] for f in verify_traps5.check_stale_compute(ast.parse(SC.format(deps="lambda self: self._deps()")), {3})] == []
assert [f[0] for f in verify_traps5.check_stale_compute(ast.parse(SC.format(deps="'name'")), {3})] == [3]
print("ok: stale-compute dynamic depends")

# view-inherit: a fixture module inside another module's tests, broken on purpose (base test_install_fail)
assert verify_data.check_inherit_locators(None, os.path.join(TMP, "b/tests/fail/views/v.xml"), ["<odoo/>"], {1},
                                          os.path.join(TMP, "b/tests/fail")) == []
print("ok: view-inherit test fixture")

# empty-asset: an empty file only a glob reaches, with no history saying this change emptied it, stays quiet
EA = os.path.dirname(write("ea/__manifest__.py", "{'assets': {'web.assets_backend': ['ea/static/src/**/*', "
                                                 "'ea/static/src/named.js']}}"))
write("ea/static/src/glob.js", "")
write("ea/static/src/named.js", "")
assert oc._listed_asset(os.path.join(EA, "static/src/glob.js")) and not oc._listed_asset(os.path.join(EA, "static/src/glob.js"), literal=True)
assert oc._listed_asset(os.path.join(EA, "static/src/named.js"), literal=True)
print("ok: empty-asset glob only")
