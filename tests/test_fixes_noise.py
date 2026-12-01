"""Run: python3 tests/test_fixes_noise.py
Checks the dead-setting, webhook, cron-tz and link rules: one true positive next to the core shape that must stay quiet.
"""
import atexit
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify, verify_module as vm  # noqa: E402
from odoo_agent.verify_flow import check_cron_user_tz, check_twilio_signature  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def run(fn, path, *args):
    lines = open(path).read().split("\n")
    return fn(lines, set(range(1, len(lines) + 1)), *args)


def msgs(found):
    return "\n".join(f"{ln} [{kind}] {msg}" for ln, _lvl, kind, msg in found)


tmp = tempfile.mkdtemp()
atexit.register(shutil.rmtree, tmp, True)
mod = os.path.join(tmp, "mymod")
mixin = write(tmp, "mail/models/mail_tracking_duration_mixin.py", "def f(stage):\n    return stage.rotting_threshold_days\n")
# fake index: the mixin's class lives in that file, sales_team is in the depends closure
verify.index_for = lambda path: object()
verify.closure = lambda ix, m: {m, "base"}
vm.own_classes = lambda ix, model: [(1, "mail", "define", "[]", mixin)] if model == "mail.tracking.duration.mixin" else []
import odoo_agent.verify_behaviour as _vb  # noqa: E402  (the check lives there since the split; patch where it looks)
_vb.own_classes = vm.own_classes

# 1. dead-setting
write(mod, "__manifest__.py", "{'name': 'mymod', 'depends': ['sales_team']}\n")
settings = write(mod, "models/settings.py", (
    "from odoo import fields, models\nclass S(models.TransientModel):\n    _inherit = 'res.config.settings'\n"
    "    module_crm_iap_mine = fields.Boolean(help='m')\n    group_multi = fields.Boolean(help='g')\n"
    "    is_multi = fields.Boolean(config_parameter='sales_team.membership_multi', help='o')\n"
    "    in_js = fields.Boolean(config_parameter='mymod.in_js', help='j')\n"
    "    retries = fields.Integer(config_parameter='mymod.retries', help='r')\n"))
stage = write(mod, "models/stage.py", (
    "from odoo import fields, models\nclass Stage(models.Model):\n    _name = 'my.stage'\n    _description = 's'\n"
    "    rotting_threshold_days = fields.Integer(help='r')\n    requirements = fields.Text(help='q')\n"
    "    props = fields.Properties(definition='x', help='p')\n"
    "class Lead(models.Model):\n    _name = 'my.lead'\n    _inherit = ['mail.thread', 'mail.tracking.duration.mixin']\n"))
profile = write(mod, "models/profile.py", (
    "from odoo import fields, models\nclass P(models.Model):\n    _name = 'my.voice.profile'\n    _description = 'p'\n"
    "    greeting = fields.Text(help='g')\n    badge_color = fields.Char(help='c')\n"))
write(mod, "views/views.xml", "<odoo><record id='f' model='ir.ui.view'><field name='arch' type='xml'><form>"
      "<field name='greeting'/><field name='badge_color'/><field name='retries'/></form></field></record>\n"
      "<template id='t'><span t-attf-style=\"color: #{p.badge_color}\"/></template></odoo>\n")
write(mod, "static/src/settings.js", "export const x = (r) => r.in_js;\n")
out = msgs(run(vm.check_dead_settings, settings, mod, {}) + run(vm.check_dead_settings, stage, mod, {})
           + run(vm.check_dead_settings, profile, mod, {}))
for needle in ("setting 'retries'", "field 'greeting'"):          # a setting nothing reads: only shown in a form
    assert needle in out, f"missing {needle!r}\n{out}"
for wrong in ("module_crm_iap_mine", "group_multi", "is_multi", "in_js", "rotting_threshold_days", "requirements",
              "props", "badge_color"):
    assert wrong not in out, f"false positive {wrong!r}\n{out}"

# 2. webhook: one finding per route, only for routes that write
ctl = write(mod, "controllers/main.py", (
    "from odoo import http\nfrom odoo.http import request\nclass C(http.Controller):\n"
    "    @http.route('/.well-known/apple', type='http', auth='public', csrf=False)\n    def apple_file(self):\n"
    "        return request.make_response(open('f').read())\n"
    "    @http.route('/shop/cart/update_json', type='json', auth='public', website=True, csrf=False)\n"
    "    def cart(self, qty):\n        return request.website.sale_get_order()._cart_update(qty).write({})\n"
    "    @http.route('/hook/done', type='http', auth='public', csrf=False)\n    def done(self, **kw):\n"
    "        request.env['my.lead'].sudo().browse(1).write({'x': 1})\n"
    "    @http.route('/hook/status', type='http', auth='public', csrf=False)\n    def status(self, **kw):\n"
    "        request.env['my.lead'].sudo().create({'s': kw.get('CallStatus')})\n"
    "    @http.route('/hook/twiml', type='http', auth='public', csrf=False)\n    def twiml(self, **kw):\n"
    "        return '<Response><Say>Hi</Say></Response>'\n"))
text = open(ctl).read()
out = msgs(run(vm.check_webhooks, ctl, True))
assert "route done is public with csrf=False and verifies nothing" in out, out
for wrong in ("apple_file", "route cart", "route status", "route twiml"):
    assert wrong not in out, f"false positive {wrong!r}\n{out}"
out = msgs(run(check_twilio_signature, ctl, text))
assert "route status is called by Twilio" in out and "route twiml" not in out, out   # TwiML only reads
# the module checks the signature in a helper: a route calling it is fine, one verifying nothing still warns
signed = text + ("    def _check_signature(self):\n        return request.httprequest.headers['X-Twilio-Signature']\n"
                 "    @http.route('/hook/rec', type='http', auth='public', csrf=False)\n    def rec(self, **kw):\n"
                 "        self._check_signature()\n        request.env['my.lead'].sudo().create({'r': kw['RecordingUrl']})\n")
lines = signed.split("\n")
out = msgs(check_twilio_signature(lines, set(range(1, len(lines) + 1)), signed))
assert "route status is called by Twilio" in out and "route rec" not in out, out

# 3. cron-tz: ORM names are no call-graph edge; a record's tz first, the user's as fallback, is fine
write(mod, "data/cron.xml", "<odoo><record id='c' model='ir.cron'><field name='code'>model._cron_dial()</field></record></odoo>\n")
cron = write(mod, "models/cron.py", (
    "from odoo import models\nclass L(models.Model):\n    _inherit = 'my.lead'\n"
    "    def _cron_dial(self):\n        self.write({'a': 1})\n        self._window()\n        self._hours()\n"
    "    def write(self, vals):\n        tz = self.env.user.tz\n        return super().write(vals)\n"
    "    def _window(self):\n        return self.user_id.tz or self.env.user.tz or 'UTC'\n"
    "    def _hours(self):\n        return self.env.user.tz or 'UTC'\n"))
texts = [open(os.path.join(r, f)).read() for r, _d, fs in os.walk(mod) for f in fs if f.endswith(".py")]
out = msgs(run(check_cron_user_tz, cron, mod, texts))
assert "_hours() runs from the scheduled job _cron_dial()" in out, out
assert "write()" not in out and "_window()" not in out, out

# 4. link: a test's meetings, and a meeting linked through default_res_model / default_res_id context
meet = ("        self.env['calendar.event'].with_context(default_res_model='crm.lead', default_res_id=self.id)"
        ".create({'name': 'x'})\n        self.env['calendar.event'].create({'name': 'y'})\n")
src = write(mod, "models/meet.py", "from odoo import models\nclass L(models.Model):\n    _inherit = 'crm.lead'\n"
            "    def book(self):\n" + meet)
found = run(vm.check_time_and_links, src, vm._model_at(open(src).read().split("\n")))
assert [ln for ln, _l, kind, _m in found if kind == "link"] == [6], msgs(found)          # only the unlinked one
test = write(mod, "tests/test_meet.py", "from odoo.tests import TransactionCase\nclass T(TransactionCase):\n"
             "    _inherit = 'crm.lead'\n    def test_book(self):\n" + meet)
assert not run(vm.check_time_and_links, test, lambda ln: "crm.lead"), "a test file is not the feature"
print("ok")

# one missing method found by two rules on one line is said once; another name on the same line stays
two = [(22, "ERROR", "api", "ir.config_parameter has no method 'set_param' in this Odoo version (removed or invented)"),
       (22, "ERROR", "api", "ir.config_parameter has no method 'set_param' in this Odoo version (renamed or removed?)"),
       (22, "ERROR", "api", "ir.config_parameter has no method 'get_param' in this Odoo version (renamed or removed?)"),
       (31, "ERROR", "api", "ir.config_parameter has no method 'set_param' in this Odoo version (renamed or removed?)")]
got = verify._once_per_name(two)
assert [(f[0], f[3].split("'")[1]) for f in got] == [(22, "set_param"), (22, "get_param"), (31, "set_param")], got
print("ok: one finding per missing name")

# demo-ref (19+): a test that env.ref()s a record only demo files define; real data and a soft ref stay quiet
class _DemoIx:
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "none")

    def q(self, _sql, args):
        return {"base.user_demo": [("/o/odoo/addons/base/data/res_users_demo.xml",), ("/o/addons/account/demo/account_demo.xml",)],
                "base.user_admin": [("/o/odoo/addons/base/data/res_users_data.xml",)]}.get(args[0], [])


_lines = ["u = self.env.ref('base.user_demo')", "a = self.env.ref('base.user_admin')", "s = self.env.ref('base.user_demo', False)"]
_orig = verify.project.major
for _ver, _want in ((20, [(1, "demo-ref")]), (18, [])):
    verify.project.major = lambda _src, v=_ver: v
    try:
        _got = [(f[0], f[2]) for f in verify.check_demo_refs(_DemoIx(), "/m/a/tests/test_a.py", _lines, {1, 2, 3})]
        assert _got == _want, (_ver, _got)
        assert verify.check_demo_refs(_DemoIx(), "/m/a/models/a.py", _lines, {1, 2, 3}) == []
    finally:
        verify.project.major = _orig
print("ok: demo-ref")
