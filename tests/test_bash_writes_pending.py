"""Run: python3 tests/test_bash_writes_pending.py
Checks that half-written modules get quiet pending notes, and the access, group, design, UI lint and import checks
(fake Odoo 20 checkout).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
CHECK = os.path.join(HERE, "..", "bin", "odoo-check")


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


def model(src, mod, name, body, cls="Model"):
    write(src, f"addons/{mod}/models/{name.replace('.', '_')}.py",
          f"from odoo import fields, models\nclass M(models.{cls}):\n    _name = '{name}'\n" + body)


with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n    def create(self, v):\n        pass\n"
                                 "    def write(self, v):\n        pass\n    def sudo(self):\n        pass\n    def search(self, d):\n        pass\n")
    write(src, "odoo/tests/common.py", '_logger.error(\n    "Importing test framework"\n    ", avoid importing from business modules")\n')
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    for name, extra in (("ir.ui.view", "    model = fields.Char()\n    arch = fields.Text()\n"),
                        ("res.groups", "    user_ids = fields.Many2many('res.users')\n"),
                        ("res.company", "    name = fields.Char()\n")):
        write(src, f"odoo/addons/base/models/{name.replace('.', '_')}.py",
              f"from odoo import fields, models\nclass M(models.Model):\n    _name = '{name}'\n" + extra)
    write(src, "odoo/addons/base/security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
          "g_user,g,res.groups,base.group_user,r,\n")
    for mod, deps in (("sales_team", ["base"]), ("crm", ["sales_team"]), ("account", ["base"]), ("mail", ["base"]),
                      ("portal", ["mail"]), ("resource", ["base"])):
        write(src, f"addons/{mod}/__manifest__.py", f"{{'name': '{mod}', 'depends': {deps!r}}}")
    write(src, "addons/sales_team/security/sales_team_security.xml", (
        '<odoo><record id="group_sale_salesman" model="res.groups"><field name="name">S</field>\n'
        '<field name="implied_ids" eval="[(4, ref(\'base.group_user\'))]"/></record>\n'
        '<record id="group_sale_manager" model="res.groups"><field name="name">M</field>\n'
        '<field name="implied_ids" eval="[(4, ref(\'group_sale_salesman\'))]"/></record></odoo>\n'))
    model(src, "crm", "crm.lead", "    user_id = fields.Many2one('res.users')\n    company_id = fields.Many2one('res.company')\n")
    write(src, "addons/crm/security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
          "crm_rule_all_lead,All Leads,crm.lead,sales_team.group_sale_manager,crud,\n"
          "crm_rule_personal_lead,Personal Leads,crm.lead,sales_team.group_sale_salesman,cru,\"[('user_id','=',user.id)]\"\n")
    model(src, "account", "account.move", "    name = fields.Char()\n")
    model(src, "portal", "portal.entry", "    url = fields.Char()\n    placeholder_count = fields.Char()\n")
    write(src, "addons/account/security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
          "am,am,account.move,base.group_system,crud,\n")
    write(src, "addons/mail/models/mail_thread.py", "class MailThread:\n    def _notify(self):\n        skip_author_id = 1\n")
    write(src, "addons/portal/static/src/interactions/portal_home_counters.js",
          "export class C {\n    getCountersAlwaysDisplayed() {\n        return [];\n    }\n}\n")
    write(src, "addons/resource/models/resource_calendar.py", "class C:\n    def plan_days(self, days, day_dt):\n        pass\n")
    write(src, "addons/resource/models/res_company.py", "class C:\n    resource_calendar_id = None\n")

    proj = os.path.join(src, "project_20")
    m = os.path.join(proj, "voice")
    write(m, "__manifest__.py", "{'name': 'voice', 'depends': ['crm', 'account', 'portal', 'resource'], 'data': "
                                "['security/ir.access.csv', 'views/lead.xml', 'views/call.xml', 'data/entry.xml']}\n")
    write(m, "__init__.py", "from . import models, controllers\nfrom . import tests\n")
    write(m, "models/__init__.py", "from . import call, lead, score\n")
    write(m, "models/score.py", "from odoo import fields, models\nclass S(models.Model):\n    _inherit = 'voice.call'\n"
                                "    score = fields.Integer(related='lead_id.voice_score', help='s')\n")
    write(m, "models/call.py", (
        "from datetime import timedelta\nfrom odoo import fields, models\n"
        "class Call(models.Model):\n    _name = 'voice.call'\n    _description = 'c'\n"
        "    lead_id = fields.Many2one('crm.lead', help='l')\n    company_id = fields.Many2one('res.company', help='c')\n"
        "    move_id = fields.Many2one('account.move', help='m')\n"
        "    question_ids = fields.One2many('voice.question', 'call_id', help='q')\n"
        "    state = fields.Selection([('new', 'New'), ('done', 'Done')], help='s')\n"
        "    months = fields.Selection([('12', '12 months'), ('24', '24 months')], help='m')\n"
        "    def _cron_run(self):\n        if fields.Datetime.now().weekday() < 5:\n"
        "            self._parse_answer()\n        return timedelta(days=5)\n"
        "    def _notify(self):\n        users = self.env.ref('voice.group_x').user_ids\n        return users\n"
        "    def create(self, vals_list):\n        recs = super().create(vals_list)\n"
        "        recs.message_post_with_source('voice.tmpl')\n        return recs\n"))
    write(m, "models/lead.py", (
        "from odoo import fields, models\nclass Lead(models.Model):\n    _inherit = 'crm.lead'\n"
        "    voice_score = fields.Integer(help='s')\n"
        "    def action_start_call(self):\n        self.env['voice.call'].create({'lead_id': self.id})\n"
        "    def action_bill(self):\n        self.env['account.move'].sudo().create({})\n"))
    write(m, "controllers/__init__.py", "from . import portal\n")
    write(m, "controllers/portal.py", (
        "from odoo import http\nfrom odoo.http import request\nclass P(http.Controller):\n"
        "    @http.route(['/my/calls', '/my/calls/new'], type='http', auth='user')\n    def new(self, **kw):\n"
        "        request.env['voice.call'].sudo().create({})\n"
        # warranty_claim regression: a variable first set to an empty env recordset, then to a sudo() helper's result
        "    def _my_leads(self):\n        return request.env['crm.lead'].sudo().search([])\n"
        "    @http.route('/my/leads', type='http', auth='user')\n    def leads(self, lead_id=None):\n"
        "        lead = request.env['crm.lead']\n        if lead_id:\n"
        "            lead = self._my_leads().filtered(lambda r: r.id == int(lead_id))[:1]\n"
        "        owner = lead.user_id\n        plain = request.env['crm.lead'].search([])\n"
        "        return plain.company_id\n"))
    write(m, "security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
          "c_man,c,voice.call,sales_team.group_sale_manager,crud,\nc_sales,c,voice.call,sales_team.group_sale_salesman,r,\n")
    write(m, "views/lead.xml", (
        '<odoo><record id="lead_form" model="ir.ui.view"><field name="model">crm.lead</field>'
        '<field name="arch" type="xml">\n<form><header>\n'
        '<button name="action_start_call" type="object" string="Call"/>\n'
        '<button name="action_bill" type="object" string="Bill"/>\n</header></form>\n</field></record></odoo>\n'))
    write(m, "views/call.xml", (
        '<odoo><record id="call_form" model="ir.ui.view"><field name="model">voice.call</field>'
        '<field name="arch" type="xml">\n<form>\n<button name="action_view_calls" type="object" class="oe_stat_button" string="X"/>\n'
        '<field name="lead_id"/></form>\n</field></record></odoo>\n'))
    write(m, "data/entry.xml", '<odoo><record id="e" model="portal.entry"><field name="url">/my/calls</field>\n'
                               '<field name="placeholder_count">call_count</field></record></odoo>\n')
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))
    for c in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *c], cwd=proj, check=True)
    r = subprocess.run([sys.executable, CHECK], cwd=proj, env=env, capture_output=True, text=True)
    out = r.stdout
    if os.environ.get("ODOO_AGENT_DEBUG"):
        print(out, r.stderr[-3000:])
    for needle in (
            "call.py:9: ERROR [unknown-model] comodel 'voice.question' does not exist yet: your module does not define it yet",
            "call.py:14: ERROR [api] voice.call has no method '_parse_answer': your module does not define it yet",
            "lead.xml:3: WARN [access-group] button action_start_call does create voice.call without sudo, but "
            "sales_team.group_sale_salesman can see it and has no such right",
            "call.py:6: WARN [record-rule] voice.call links to crm.lead (lead_id), whose records sales_team.group_sale_salesman",
            "('lead_id.user_id','=',user.id)",
            "call.py:11: WARN [digit-selection] Selection of numbers (12, 24)",
            "call.py:13: WARN [schedule] fixed schedule value (.weekday() < 5)",
            "resource.calendar plan_days",
            "call.py:15: WARN [schedule] fixed days in a scheduling method (_cron_run: timedelta(days=5)",
            "call.py:17: WARN [group-recipients] users of a whole group (env.ref('voice.group_x').user_ids) on voice.call",
            "__init__.py:2: WARN [tests-import] the module root imports its tests",
            "portal.py:6: WARN [portal-author] voice.call is created here as the customer",
            "entry.xml:2: WARN [portal-counter] placeholder_count 'call_count'",
            "call.xml:2: WARN [smart-button] voice.call links to account.move",
            "call.xml:2: WARN [statusbar] voice.call has a state",
            "call.xml:3: WARN [stat-button] smart button action_view_calls shows no count",
            "call.py:4: WARN [chatter] voice.call records events"):
        assert needle in out, f"missing {needle!r}\n{out}"
    assert "closest" not in out and "renamed or removed" not in out, out
    assert "button action_bill" not in out, out                             # created with sudo(): no access-group
    assert "[sudo-action-no-group] action_bill" in out, out                 # but nobody checks who presses it
    assert "portal.py:16: ERROR [portal-access] plain.company_id" in out, out
    assert "lead.user_id" not in out, out                                   # the latest value came from sudo()

    # the access-file message carries this version's header and a core row
    write(m, "models/extra.py", "from odoo import fields, models\nclass E(models.Model):\n    _name = 'voice.extra'\n    _description = 'e'\n    note = fields.Char()\n")
    write(m, "models/__init__.py", "from . import call, lead, extra\n")
    r = subprocess.run([sys.executable, CHECK, "voice/models/extra.py"], cwd=proj, env=env, capture_output=True, text=True)
    assert "header `id,name,model_id,group_id/id,operation,domain`" in r.stdout and "crm_rule_all_lead" in r.stdout, r.stdout

    # a module folder inside the checkout's OWN git repo (no repo of its own): its own fields are still known
    subprocess.run(["rm", "-rf", os.path.join(proj, ".git")], check=True)
    for c in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *c], cwd=src, check=True, capture_output=True)
    r = subprocess.run([sys.executable, CHECK, "voice/models/score.py", "voice/models/lead.py"], cwd=proj, env=env,
                       capture_output=True, text=True)
    assert "[related]" not in r.stdout and "unknown-model" not in r.stdout and "[depends]" not in r.stdout, r.stdout

# the import test, on the real Odoo checkout when this machine has one and a python that can import it
real = os.environ.get("ODOO20_SRC", os.path.expanduser("~/workspace/odoo20"))


def runs_odoo(src):
    from odoo_agent.verify_import import _candidates
    probe = "import sys; sys.path.insert(0, sys.argv[1]); import odoo.http"
    return any(subprocess.run([py, "-c", probe, src], capture_output=True, cwd=tempfile.gettempdir()).returncode == 0
               for py in _candidates(src))


if not os.path.isdir(os.path.join(real, "odoo", "http")) or not runs_odoo(real):
    print("skipped: import test (no Odoo 20 checkout with a python that imports it; set ODOO_PYTHON)")
else:
    from odoo_agent.verify_import import import_result
    with tempfile.TemporaryDirectory() as tmp:
        for name, line in (("imp_bad", "from odoo.http import make_json_response\n"), ("imp_good", "from odoo.http import request\n")):
            write(tmp, f"{name}/__init__.py", "from . import ctl\n")
            write(tmp, f"{name}/ctl.py", line)
            write(tmp, f"{name}/__manifest__.py", "{'name': 'x'}\n")
        bad = import_result(real, os.path.join(tmp, "imp_bad"))
        assert bad and bad["type"] == "ImportError" and "make_json_response" in bad["msg"], bad
        assert bad["frames"][-1][0].endswith("ctl.py") and bad["frames"][-1][1] == 1, bad
        assert import_result(real, os.path.join(tmp, "imp_good")) is None
        other = os.environ.get("ODOO19_SRC", os.path.expanduser("~/workspace/odoo19"))                 # the cache is per checkout too (it once served 17 for 20)
        if os.path.isdir(os.path.join(other, "odoo", "http")):
            res = import_result(other, os.path.join(tmp, "imp_bad"))
            assert res and "odoo19" in res["msg"], res
print("ok")
