"""Run: python3 tests/test_new_module.py
Checks new-module mistakes of writing another version's API from memory (fake Odoo 20 checkout).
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


with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n    def create(self, vals):\n        pass\n"
                                 "    def write(self, vals):\n        pass\n    def sudo(self):\n        pass\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "odoo/addons/base/models/icp.py", "from odoo import models\nclass P(models.Model):\n    _name = 'ir.config_parameter'\n"
                                                 "    def get_str(self, key, default=''):\n        pass\n"
                                                 "    def set_str(self, key, value):\n        pass\n")
    write(src, "odoo/addons/base/models/res_config.py", (
        "from odoo import models\nclass S(models.TransientModel):\n    _name = 'res.config.settings'\n"
        "    def execute(self):\n        for name, field in self._fields.items():\n"
        "            if hasattr(field, 'config_parameter') and field.config_parameter:\n"
        "                if field.type not in ('boolean', 'integer', 'char', 'selection'):\n"
        "                    raise Exception('bad')\n"))
    write(src, "odoo/addons/base/rng/search_view.rng", (
        '<rng:grammar xmlns:rng="http://relaxng.org/ns/structure/1.0"><rng:start><rng:ref name="search"/></rng:start>'
        '<rng:define name="search"><rng:element name="search"><rng:optional><rng:attribute name="string"/></rng:optional>'
        '<rng:zeroOrMore><rng:choice><rng:ref name="group"/><rng:element name="field"><rng:attribute name="name"/>'
        '</rng:element></rng:choice></rng:zeroOrMore></rng:element></rng:define>'
        '<rng:define name="group"><rng:element name="group"><rng:zeroOrMore><rng:element name="filter">'
        '<rng:optional><rng:attribute name="name"/></rng:optional></rng:element></rng:zeroOrMore></rng:element></rng:define>'
        '</rng:grammar>'))
    proj = os.path.join(src, "project_20", "repo")
    write(proj, "voice/__manifest__.py", "{'name': 'voice', 'depends': ['base'], 'data': []}\n")
    write(proj, "voice/__init__.py", "from . import models, controllers\n")
    write(proj, "voice/security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n# voice log rules\n"
                                                "acc_log,Log,voice.log,base.group_user,crud,\n"
                                                "acc_bad,Bad,voice.log,base.group_user,crdd,\n")
    write(proj, "voice/views/search.xml", '<odoo><record id="s" model="ir.ui.view"><field name="model">voice.log</field>'
                                          '<field name="arch" type="xml"><search><field name="state"/><group expand="0">'
                                          '<filter name="g"/></group></search></field></record></odoo>\n')
    write(proj, "voice/models/__init__.py", "from . import log, settings\n")
    write(proj, "voice/models/log.py", (
        "from odoo import fields, models\nclass Log(models.Model):\n    _name = 'voice.log'\n"
        "    state = fields.Selection([('draft', 'Draft'), ('done', 'Done')], help='s')\n"
        "    kind = fields.Selection([('out_call', 'Out'), ('out_sms', 'Sms'), ('in_call', 'In')], help='k')\n"
        "    system_prompt = fields.Text(help='p')\n"
        "    def dial(self):\n        import requests\n        requests.post('https://x', json={'to': self.kind})\n"
        "    def _payload(self):\n        return {'to': self.kind, 'system_prompt': self.system_prompt}\n"
        "    def dial2(self):\n        import requests\n        p = self._payload()\n"
        "        requests.post('https://x', data={'to': p['to']})\n"
        "    def start(self):\n        icp = self.env['ir.config_parameter'].sudo()\n"
        "        url = icp.get_param('voice.url')\n"
        "        self.env['voice.log'].create({'state': 'queued'})\n        self.state = 'done'\n"
        "    def finish(self):\n        if self.kind == 'out_call':\n            pass\n"
        # field -> helper returning text -> local -> builder key: the caller reads only 'to' (knowledge) or sends it (playbook)
        "    knowledge = fields.Text(help='kb')\n    playbook = fields.Text(help='pb')\n    persona = fields.Text(help='pe')\n"
        "    def _knowledge_text(self):\n        return 'FAQ: ' + (self.knowledge or '')\n"
        "    def _stream_params(self):\n        text = self._knowledge_text()\n        return {'to': self.kind, 'kb': text}\n"
        "    def dial3(self):\n        import requests\n        s = self._stream_params()\n"
        "        requests.post('https://x', data={'to': s['to']})\n"
        "    def _playbook_text(self):\n        return 'Play: ' + (self.playbook or '')\n"
        "    def _call_params(self):\n        text = self._playbook_text()\n        return {'to': self.kind, 'pb': text}\n"
        "    def dial4(self):\n        import requests\n        s = self._call_params()\n"
        "        requests.post('https://x', data={'to': s['to'], 'pb': s['pb']})\n"))
    # a test that fills the setting in and sends the whole payload: neither is the module using / sending them
    write(proj, "voice/tests/test_log.py", (
        "import requests\nfrom odoo.tests import TransactionCase\nclass T(TransactionCase):\n    def test_it(self):\n"
        "        self.env['res.config.settings'].create({'voice_name': 'x'})\n"
        "        p = self.env['voice.log']._payload()\n        requests.post('https://x', json=p)\n"
        "        requests.post('https://x', json={'p': self.env['voice.log'].persona})\n"))
    write(proj, "voice/models/settings.py", (
        "from odoo import fields, models\nclass S(models.TransientModel):\n    _inherit = 'res.config.settings'\n"
        "    voice_intro = fields.Text(config_parameter='voice.intro', help='i')\n"
        "    voice_name = fields.Char(config_parameter='voice.name', help='n')\n"))
    write(proj, "voice/controllers/__init__.py", "from . import main\n")
    write(proj, "voice/controllers/book.py", (
        "from odoo import http, fields\nfrom odoo.http import request\nclass B(http.Controller):\n"
        "    @http.route('/voice/book', type='json', auth='user')\n    def book(self, **kwargs):\n"
        "        start = fields.Datetime.from_string(kwargs.get('start'))\n"
        "        request.env['calendar.event'].create({'name': 'x', 'start': start, 'res_model': 'crm.lead', 'res_id': 1})\n"))
    write(proj, "voice/controllers/main.py", (
        "from odoo import http\nfrom odoo.http import request\nclass C(http.Controller):\n"
        "    @http.route('/voice/done', type='http', auth='public', csrf=False)\n    def done(self, **kw):\n"
        "        request.env['voice.log'].sudo().browse(1).finish()\n"
        "    @http.route('/voice/page', type='http', auth='public')\n    def page(self, **kw):\n"
        "        return request.env['voice.log'].sudo().browse(1).finish()\n"))
    for c in (["init", "-q"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "base"],
              ["add", "-A"]):
        subprocess.run(["git", *c], cwd=proj, check=True)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))
    out = subprocess.run([sys.executable, TOOL, "verify"], cwd=os.path.join(proj, "voice"), env=env,
                         capture_output=True, text=True).stdout
    for needle in ("ERROR [api] ir.config_parameter has no method 'get_param'", "closest here: get_str",
                   "ERROR [selection] voice.log.state has no value 'queued'",
                   "ERROR [config] a Text field cannot have config_parameter",
                   "WARN [public-user] route done runs as the Public user"):
        assert needle in out, f"missing {needle!r}\n{out}"
    assert "[selection-family]" not in out, out          # kind is the module's own selection: its values are its design
    # without lxml (inside a snap): the stdlib reading of the same schema still finds it
    out2 = subprocess.run([sys.executable, TOOL, "verify"], cwd=os.path.join(proj, "voice"), capture_output=True, text=True,
                          env=dict(env, ODOO_AGENT_NO_LXML="1")).stdout
    assert "Invalid attribute expand for element group" in out2, out2
    assert "[dead-setting] setting 'voice_name'" in out, out                          # a new module: unused setting
    assert "[webhook] route done is public with csrf=False and verifies nothing" in out, out
    assert "ir.access.csv:2: ERROR [csv] Odoo's CSV import has no comments" in out, out
    assert "WARN [timezone] book:" in out, out
    assert "ERROR [access-row] operation 'crdd' is not valid" in out, out
    assert "[not-sent] 'system_prompt' is put in _payload()'s result as 'system_prompt', but every caller" in out, out
    assert "[not-sent] 'knowledge' is put in _stream_params()'s result as 'kb'" in out, out   # via helper + local
    assert "[not-sent] 'persona' reads like text for the outside service" in out, out          # only a test sends it
    assert "'playbook' is put in" not in out and "'playbook' reads like" not in out, out      # sent: silent
    for wrong in ("'done' (it offers", "a Char field cannot", "route page", "[version]"):   # valid code / non-webhook / new manifest
        assert wrong not in out, f"false positive {wrong!r}\n{out}"
    # a fresh repo with staged files and NO commit (git init + git add): the checks must still see everything
    subprocess.run(["git", "update-ref", "-d", "HEAD"], cwd=proj, check=True)
    out3 = subprocess.run([sys.executable, TOOL, "verify"], cwd=os.path.join(proj, "voice"), env=env,
                          capture_output=True, text=True).stdout
    assert "ERROR [api] ir.config_parameter has no method 'get_param'" in out3, out3
print("ok")

# public-user: a real user set by request.env(user=...) / env(user=..., su=True) or in a module-level helper is no
# finding (4 of 14 fires were waived for it); with sudo() only it still fires and says the concrete fix
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_module  # noqa: E402
PUB = '''from odoo import SUPERUSER_ID, http
from odoo.http import request


def _get_call(call_id, token):
    return request.env['voice.call'].sudo().with_user(SUPERUSER_ID).browse(call_id)


class C(http.Controller):
    def _cfg(self):
        return request.env['ir.config_parameter'].sudo().get_str('web.base.url')

    @http.route('/v/<int:call_id>', type='http', auth='public', csrf=False)
    def done(self, call_id, **kw):
        call = _get_call(call_id, kw.get('token'))
        call.message_post(body=self._cfg())
'''
L = PUB.splitlines()
assert verify_module.check_public_route(L, set(range(1, len(L) + 1))) == []
env_user = PUB.replace("call = _get_call(call_id, kw.get('token'))",
                       "call = request.env(user=SUPERUSER_ID)['voice.call'].sudo().browse(call_id)")
L = env_user.splitlines()
assert verify_module.check_public_route(L, set(range(1, len(L) + 1))) == []
bare = PUB.replace(".sudo().with_user(SUPERUSER_ID).browse", ".sudo().browse")
L = bare.splitlines()
got = verify_module.check_public_route(L, set(range(1, len(L) + 1)))
assert [f[2] for f in got] == ["public-user"] and "with_user(SUPERUSER_ID)" in got[0][3] \
    and "not about the token" in got[0][3], got
print("ok: public-user")
