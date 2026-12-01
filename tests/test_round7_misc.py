"""Run: python3 tests/test_round7_misc.py
Round 7 of the core sweep (Odoo 18 / 19 / 20): false-alarm shapes of not-sent, timezone, webhook, fixed-record,
owl-handler, qweb-call, action-done, unlink-raise, settings-markup, portal-card-zero, report-frame, chatter-model,
confirm-no-cancel and list-widget-readonly that a proof removes. Each shape: the core case stays quiet, the bug the
rule is for still fires.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import index, verify_behaviour as vb, verify_calls, verify_flow, verify_module  # noqa: E402
from odoo_agent import verify_odoo_facts as vof, verify_orm_ui, verify_traps, verify_ui  # noqa: E402
from odoo_agent import verify_integrations  # noqa: E402
from odoo_agent.verify_version_traps_js import _confirm_no_cancel, _list_widget_readonly  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def every(body):
    return set(range(1, len(body.splitlines()) + 1))


def rules(found, rule):
    return sorted(g[0] for g in found if g[2] == rule)


_new = verify_module.is_new_module
verify_module.is_new_module = lambda m: True

# ── not-sent: check_unused_prompt ──
# context = {'lang': ...} before _() calls (hr_payroll hr_payslip._compute_name) is the translation idiom
lang = "def _compute_name(self):\n    context = {'lang': self.lang}\n    name = _('Salary Slip')\n    del context\n"
assert rules(verify_calls.check_unused_prompt(lang.splitlines(), every(lang)), "not-sent") == []
sent = "def start_call(self):\n    prompt_text = self.industry_id.get_compiled_prompt(self)\n    return True\n"
assert rules(verify_calls.check_unused_prompt(sent.splitlines(), every(sent)), "not-sent") == [2]
print("ok: not-sent lang context")

# ── not-sent: check_prompt_reach ──
# a prompt-named field of a model whose own methods never call the service (account_reports return_submission_wizard
# 'instructions'); the same field on the model that calls the service still fires
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "voice")
    write(m, "__manifest__.py", "{'name': 'voice'}")
    caller = ("from odoo import fields, models\nclass Log(models.Model):\n    _name = 'voice.log'\n"
              "    persona = fields.Text()\n"                                                          # 4
              "    def dial(self):\n        import requests\n        requests.post('https://x', data={'to': 1})\n")
    write(m, "models/log.py", caller)
    wiz = ("from odoo import fields, models\nclass W(models.TransientModel):\n    _name = 'voice.wizard'\n"
           "    instructions = fields.Html()\n")
    p = write(m, "models/wiz.py", wiz)
    assert rules(vb.check_prompt_reach(wiz.splitlines(), every(wiz), m, {}), "not-sent") == []
    assert rules(vb.check_prompt_reach(caller.splitlines(), every(caller), m, {}), "not-sent") == [4]
print("ok: not-sent field on a model that sends nothing")

# ── timezone ──
def tz(body, ix=None, moddir=None):
    L = body.splitlines()
    return rules(vb.check_time_and_links(L, every(body), lambda ln: "x.y", ix, True, moddir), "timezone")


head = "import dateutil.parser\nfrom odoo import fields, http\nfrom odoo.http import request\n"
# parser.parse(api_time).strftime(...) inside Datetime.from_string: the offset is dropped on purpose (social_twitter)
api = head + ("def _fetch(self):\n    result = self._get()\n    for t in result.get('data'):\n"
              "        self.create({'published_date': fields.Datetime.from_string("
              "dateutil.parser.parse(t['created_at']).strftime('%Y-%m-%d %H:%M:%S'))})\n")
assert tz(api) == []
assert tz(api.replace(".strftime('%Y-%m-%d %H:%M:%S')", "")) == [7]
# a parse only shown with format_date (l10n_employment_hero: payPeriodEnding)
shown = head + ("def _pay(self, payload):\n    end = datetime.strptime(payload['end'], '%Y-%m-%dT%H:%M:%S')\n"
                "    self.create({'ref': format_date(self.env, end)})\n")
assert tz(shown) == []
assert tz(shown.replace("format_date(self.env, end)", "end")) == [5]
# a route the module's own web client calls with serializeDateTime (appointment calendar_view update_custom)
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "appt")
    route = head + ("class C(http.Controller):\n    @http.route('/appt/update', type='jsonrpc', auth='user')\n"
                    "    def update(self, slots):\n        request.env['x.slot'].create({'start': "
                    "fields.Datetime.from_string(slots[0]['start'])})\n")
    assert tz(route, moddir=m) == [7]
    write(m, "static/src/c.js", 'await rpc("/appt/update", { slots: [{ start: serializeDateTime(s.start) }] });\n')
    assert tz(route, moddir=m) == []
print("ok: timezone")

# ── webhook ──
def hook(body):
    return rules(vb.check_webhooks(body.splitlines(), every(body), True), "webhook")


deco = "    @http.route('/x/hook', type='http', auth='public', csrf=False)\n"
open_route = ("from odoo import http\nfrom odoo.http import request\nclass C(http.Controller):\n" + deco
              + "    def hook(self, **kw):\n        request.env['x.log'].sudo().create({'a': 1})\n")
assert hook(open_route) == [5]
# another decorator checks the caller (pos_platform_order_grabfood @auth.require_oauth)
assert hook(open_route.replace(deco, "    @auth.require_oauth\n" + deco)) == []
# a visitor's form checking CSRF itself (appointment appointment_form_submit)
assert hook(open_route.replace("        request.env", "        request.validate_csrf(kw.get('csrf_token'))\n        request.env")) == []
# refuses unknown callers: Unauthorized, or a lookup and `if not box: return` (iot get_handlers / receive_iot_log)
assert hook(open_route.replace("        request.env", "        if not kw:\n            raise Unauthorized()\n        request.env")) == []
assert hook(open_route.replace("        request.env['x.log']", "        box = self._search_box(kw.get('mac'))\n"
                               "        if not box:\n            return ''\n        request.env['x.log']")) == []
# the lookup without a stop still fires (iot load_keyboard_layouts creates whatever it gets)
assert hook(open_route.replace("        request.env['x.log']", "        box = self._search_box(kw.get('mac'))\n"
                               "        request.env['x.log']")) == [5]
# an optional secret stays a finding even when the route has a 403 somewhere
skip = open_route.replace("        request.env", "        secret = self._secret()\n        if secret and kw.get('t') != secret:\n"
                          "            raise Forbidden()\n        request.env")
assert hook(skip), skip
print("ok: webhook")

# ── fixed-record ──
def fixed(body):
    L = body.splitlines()
    return rules(vof.check_fixed_record("/x/x_mod/models/m.py", L, every(body), "/x/x_mod"), "fixed-record")


assert fixed("def mark_paid(self):\n    a = self.activity_ids.filtered(lambda a: a.activity_type_id == "
             "self.env.ref('account_reports.mail_activity_type_tax_report_to_pay'))\n") == []
assert fixed("def fail(self):\n    self.activity_schedule(activity_type_id=self.env.ref('mail.mail_activity_data_warning').id)\n") == []
assert fixed("def _data(self):\n    return {'xml_id': 'x.a', 'values': {\n"
             "        'activity_type_id': self.env.ref('mail.mail_activity_data_call').id}}\n") == []
assert fixed("def go(self):\n    self.activity_schedule(activity_type_id=self.env.ref('mail.mail_activity_data_call').id)\n") == [2]
assert fixed("def go(self):\n    if self.stage_id == self.env.ref('crm.stage_lead2'):\n        pass\n") == [2]
print("ok: fixed-record")

# ── action-done / unlink-raise / settings-markup ──
done = ("from odoo import models\nclass S(models.Model):\n    _name = 'x.s'\n"
        "    def sign(self):\n        self.sign_activity_ids._action_done()\n        self.picking_id._action_done()\n")
assert rules(vof.check_code_quality("/x/x_mod/models/s.py", done.splitlines(), every(done), "/x/x_mod"), "action-done") == [6]
view = ("from odoo import models\nclass R(models.Model):\n    _name = 'x.report'\n    _auto = False\n"
        "    def unlink(self):\n        raise UserError('no')\n")
assert rules(vof.check_code_quality("/x/x_mod/report/r.py", view.splitlines(), every(view), "/x/x_mod"), "unlink-raise") == []
table = view.replace("    _auto = False\n", "")
assert rules(vof.check_code_quality("/x/x_mod/report/r.py", table.splitlines(), every(table), "/x/x_mod"), "unlink-raise") == [4]
sm = '<templates><div class="app_settings_block"/></templates>'
assert vof.check_settings_markup(None, "/x/web/static/src/settings/settings_app.xml", [sm], {1}) == []
assert rules(vof.check_settings_markup(None, "/x/x_mod/views/settings.xml", [sm], {1}), "settings-markup") == [1]
print("ok: action-done, unlink-raise, settings-markup")

# ── portal-card-zero: the counted model three lines below the key (sale_subscription 20) ──
ctrl = ("    def _prepare_portal_counter_values(self, counter):\n        if counter == 'subscription_count':\n"
        "            domain = self._get_subscription_domain(partner)\n            return 'sale.order', domain, 'read'\n"
        "        if counter == 'claim_count':\n            return 'x.claim', [], 'read'\n")
assert vof.portal_counted(ctrl, "subscription_count") == "sale.order"
assert vof.portal_counted(ctrl, "claim_count") == "x.claim"
print("ok: portal-card-zero counter model")

# ── qweb-call: the callee makes the value itself ──
own = '<t t-name="h"><t t-set="_slug" t-value="slug(forum)"/><a t-attf-href="/f/#{_slug}"/></t>'
assert verify_ui._callee_sets(own, "_slug", "slug(forum) if forum else 'all'", {})
recompute = '<t t-set="_cp" t-value="_cp or json.loads(_record.cover_properties)"/>'
assert verify_ui._callee_sets(recompute, "_cp", "json.loads(next_post.cover_properties)", {"t-call": "w.c", "_record": "next_post"})
assert not verify_ui._callee_sets(recompute, "_cp", "{'resize_class': 'x'}", {"t-call": "w.c", "_record": "next_post"})
cond = '<t t-if="not additional_title and main_object"><t t-set="additional_title" t-value="main_object.name"/></t>'
assert not verify_ui._callee_sets(cond, "additional_title", "", {})
print("ok: qweb-call")

# ── chatter-model: mail.thread through the module's own parent model ──
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "x_mod")
    write(m, "models/a.py", "class B:\n    _name = 'x.base'\n    _inherit = ['mail.thread']\n"
          "class A:\n    _name = 'x.decl'\n    _inherit = ['x.base']\n"
          "class P:\n    _name = 'x.plain'\n    _description = 'p'\n")
    form = ('<odoo><record id="f" model="ir.ui.view"><field name="model">%s</field><field name="arch" type="xml">'
            '<form><sheet/><chatter/></form></field></record></odoo>')
    assert verify_ui.check_chatter_model(None, os.path.join(m, "views/v.xml"), [form % "x.decl"], {1}, m, {}) == []
    assert rules(verify_ui.check_chatter_model(None, os.path.join(m, "views/v.xml"), [form % "x.plain"], {1}, m, {}),
                 "chatter-model") == [1]
print("ok: chatter-model")

# ── report-frame: an empty shell template (stock_delivery shipping_reports.xml) ──
with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/x_mod/__manifest__.py", "{'name': 'x_mod', 'depends': ['base']}")
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)
    mod = os.path.join(src, "addons/x_mod")
    act = ('<odoo>\n<record id="a" model="ir.actions.report">\n<field name="name">Labels</field>\n'
           '<field name="model">x.request</field>\n<field name="report_name">x_mod.report_req</field>\n</record>\n')
    rep = write(mod, "report/r.xml", act + '<template id="report_req"/>\n</odoo>\n')
    L = open(rep).read().splitlines()
    verify_flow._MDEFS.clear()
    assert rules(verify_traps.check_traps(ix, rep, L, every("\n".join(L)), mod, {}), "report-frame") == []
    rep = write(mod, "report/r.xml", act + '<template id="report_req">\n<div class="page">x</div>\n</template>\n</odoo>\n')
    L = open(rep).read().splitlines()
    assert rules(verify_traps.check_traps(ix, rep, L, every("\n".join(L)), mod, {}), "report-frame") == [7]
print("ok: report-frame")

# ── owl-handler (Owl 2): an arrow handler naming an unknown argument is still a function ──
with tempfile.TemporaryDirectory() as d:
    MOD = os.path.join(d, "x_mod")
    write(MOD, "__manifest__.py", "{'name': 'x_mod'}")
    write(MOD, "static/src/p.js", 'import { Component } from "@odoo/owl";\nexport class Panel extends Component {\n'
          '    static template = "x_mod.Panel";\n    setOwner(id, pin) {}\n}\n')
    tmpl = '<templates>\n<t t-name="x_mod.Panel">\n<div>\n<li t-on-click="{h}"/>\n</div>\n</t>\n</templates>\n'
    tp = os.path.join(MOD, "static/src/p.xml")

    def owl(h, v):
        body = tmpl.format(h=h)
        write("/", tp, body)
        verify_integrations._funcs_on_disk.cache_clear()
        verify_integrations._module_text.cache_clear()
        verify_orm_ui._components_on_disk.cache_clear()
        return rules(verify_orm_ui.check_owl_handlers(v, tp, body.splitlines(), every(body), MOD, {}), "owl-handler")

    assert owl("() => props.setOwner(employee.id, pin)", 18) == []
    assert owl("reload", 18) == [4]
    assert set(owl("() => setOwner(employee.id, pin)", 20)) == {4}     # Owl 3: the bare name itself is undefined
print("ok: owl-handler")

# ── confirm-no-cancel: spread props may carry cancel (project analytic_account_form_controller) ──
for _v in (18, 20):
    _s = os.path.expanduser(f"~/workspace/odoo{_v}")
    if not os.path.isdir(_s):
        continue
    spread = 'this.dialog.add(ConfirmationDialog, {\n  ...this.archiveDialogProps,\n  cancelLabel: "Discard",\n});'
    assert _confirm_no_cancel(_s, spread, set(range(1, 5))) == []
    assert len(_confirm_no_cancel(_s, spread.replace("  ...this.archiveDialogProps,\n", ""), set(range(1, 5)))) == 1
print("ok: confirm-no-cancel spread")

# ── list-widget-readonly: a display getter that formats the readonly cell (hr_payroll amount_with_rule_unit) ──
_src20 = os.path.expanduser("~/workspace/odoo20")
if os.path.isdir(os.path.join(_src20, "odoo")):
    fmt = ('import { registry } from "@web/core/registry";\nimport { FloatField, floatField } from "@web/views/fields/float/float_field";\n'
           'export class W extends FloatField {\n    get formattedValue() {\n        if (!this.props.readonly) {\n'
           '            return super.formattedValue;\n        }\n        return "x";\n    }\n}\n'
           'registry.category("fields").add("w_amount", { ...floatField, component: W });\n')
    gate = fmt.replace("get formattedValue() {", "get canEdit() {")
    for js, want in ((fmt, 0), (gate, 1)):
        with tempfile.TemporaryDirectory() as m:
            write(m, "views/v.xml", '<odoo><record id="v" model="ir.ui.view"><field name="arch" type="xml"><list>'
                  '<field name="a" widget="w_amount"/></list></field></record></odoo>')
            p = write(m, "static/src/w.js", js)
            got = _list_widget_readonly(_src20, p, js, set(range(1, js.count("\n") + 2)), m, {})
            assert len(got) == want, (js, got)
print("ok: list-widget-readonly display getter")

verify_module.is_new_module = _new
print("ok")
