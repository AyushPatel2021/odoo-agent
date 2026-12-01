"""Run: python3 tests/test_field_false_alarms2.py
False alarms and misses reported from an OCA migration round and a Power BI connector build: each rule stays quiet on
the correct code it fired on, and still fires on the wrong form.
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import (cmd_impact, cmd_pick, project, verify, verify_access, verify_behaviour, verify_module,  # noqa: E402
                        verify_odoo_facts, verify_quality, verify_review, verify_robustness, verify_traps5)

ALL = set(range(1, 200))


def module(files, man="{'name': 'm', 'depends': ['base']}"):
    d = tempfile.mkdtemp()
    m = os.path.join(d, "m")
    for rel, text in {"__manifest__.py": man, **files}.items():
        os.makedirs(os.path.dirname(os.path.join(m, rel)), exist_ok=True)
        open(os.path.join(m, rel), "w").write(text)
    return m


# undefined-name: the parameters and locals of a NESTED def (Python 3.13's symtable calls them global too)
NEST = '''def get(self):
    domain = []

    def top(groupby):
        rows = self._read_group(domain, [groupby], ['__count'])
        result = []
        for record, count in rows:
            result.append({"n": record.display_name, "c": count, "x": missing_one})
        return result
    return top("partner_id")
'''
got = verify_traps5.check_undefined("m.py", NEST.split("\n"), ALL)
assert [(f[0], f[3].split("'")[1]) for f in got] == [(8, "missing_one")], got
print("ok: undefined-name in a nested def")

# dead-setting: config_parameter=PARAM + 'x' read with get_int(PARAM + 'x') or the full key
SET = ("from odoo import fields, models\n\nPARAM = 'pbi.'\n\n\nclass S(models.TransientModel):\n"
       "    _inherit = 'res.config.settings'\n\n"
       "    pbi_page_size = fields.Integer(config_parameter=PARAM + 'page_size', help='x')\n"
       "    pbi_log_days = fields.Integer(config_parameter=PARAM + 'log_days', help='x')\n"
       "    pbi_unused = fields.Integer(config_parameter=PARAM + 'unused', help='x')\n")
m = module({"models/s.py": SET, "models/use.py": "PARAM = 'pbi.'\n\ndef f(icp):\n    return icp.get_int(PARAM + 'page_size'), "
                                                  "icp.get_int('pbi.log_days')\n"})
got = verify_behaviour.check_dead_settings(SET.split("\n"), ALL, m, {})
assert [f[0] for f in got] == [11] and "pbi.unused" in got[0][3], got
print("ok: dead-setting with a constant prefix")

# secret-clear: the token's display name is no secret; the token is
sec = lambda code: verify_robustness.check_secret("m/models/a.py", code.split("\n"), ALL, code)  # noqa: E731
assert sec("class A:\n    token_name = fields.Char(help='x')\n") == []
assert sec("class A:\n    api_token = fields.Char(help='x')\n")
xml = lambda line: verify_robustness.check_secret("m/views/a.xml", [line], {1}, line)  # noqa: E731
assert xml('<field name="token_name"/>') == [] and xml('<field name="api_token"/>')
print("ok: secret-clear on a name field")

# security: 'cr' on a model with no table (_auto = False) is never updated; on a real model it is
TBL = "from odoo import models\n\n\nclass R(models.Model):\n    _name = 'x.reveal'\n    _auto = False\n"
CSV = ["id,name,model_id,group_id/id,operation", "a,a,x.reveal,base.group_user,cr", "b,b,x.real,base.group_user,cr"]
m = module({"models/r.py": TBL, "security/ir.access.csv": "\n".join(CSV)})
got = [f for f in verify_access.check_security_rows(None, os.path.join(m, "security/ir.access.csv"), CSV, ALL, m, {})
       if "never update" in f[3]]
assert [f[0] for f in got] == [3], got
print("ok: create-only rows on a model with no table")

# send-mail-thread: only when the record the template renders on has a chatter
JOB = ("from odoo import models\n\n\nclass J(models.Model):\n    _name = 'x.job'\n\n    def _alert(self, job):\n"
       "        template = self.env.ref('m.tmpl_job')\n        template.send_mail(job.id)\n")
TH = "from odoo import models\n\n\nclass L(models.Model):\n    _name = 'x.lead'\n    _inherit = ['mail.thread']\n"
TMPL = ('<odoo><record id="tmpl_job" model="mail.template"><field name="model_id" ref="model_x_job"/>'
        '</record></odoo>')
m = module({"models/j.py": JOB, "models/l.py": TH, "data/t.xml": TMPL})
smt = lambda: [f for f in verify_odoo_facts.check_code_quality(os.path.join(m, "models/j.py"), JOB.split("\n"), ALL, m)  # noqa: E731
               if f[2] == "send-mail-thread"]
assert smt() == [], smt()
open(os.path.join(m, "data/t.xml"), "w").write(TMPL.replace("model_x_job", "model_x_lead"))
assert smt(), "a template on a mail.thread model still warns"
print("ok: send-mail-thread needs a chatter")

# count-lags-job: the state the job writes on ANOTHER model
CRON = '<odoo><record id="c" model="ir.cron"><field name="code">model._cron_push()</field></record></odoo>'
JOBS = ("from odoo import models\n\n\nclass P(models.Model):\n    _name = 'x.push'\n\n    def _cron_push(self):\n"
        "        self.search([('state', '=', 'new')]).write({'state': 'active'})\n")
DASH = ("from odoo import models\n\n\nclass D(models.Model):\n    _name = 'x.dash'\n\n    def data(self):\n"
        "        Token = self.env['x.token']\n        return Token.search_count([('state', '=', 'active')]), "
        "self.env['x.push'].search_count([('state', '=', 'active')])\n")
m = module({"data/c.xml": CRON, "models/p.py": JOBS, "models/d.py": DASH})
got = verify_review._count_lags_job(os.path.join(m, "models/d.py"), DASH, ALL, m, {})
assert len(got) == 1 and "_cron_push" in got[0][3], got
print("ok: count-lags-job per model")

# null-case: the loop filters on the field the constraint ties the read one to
CON = ("check_res_id_is_set_if_model: CHECK( (COALESCE(res_model, '') <> '' AND (res_id IS NOT NULL AND res_id != 0)) "
       "OR (COALESCE(res_model, '') = '' AND (res_id IS NULL OR res_id = 0)))")
BODY = "    for activity in self.filtered(lambda a: a.res_model in SYNCED):\n        x = activity.res_id\n"
assert verify._origin_excludes(BODY, "activity", "res_id", CON)
assert not verify._origin_excludes(BODY.replace("a.res_model in SYNCED", "a.user_id"), "activity", "res_id", CON)
print("ok: null-case through the constraint's other field")

# html-concat: two Html values (a local holding one) are joined as Markup
HT = ("from odoo import fields, models\n\n\nclass T(models.Model):\n    _name = 'x.tpl'\n    description = fields.Html()\n\n\n"
      "class K(models.Model):\n    _inherit = 'project.task'\n    tpl_id = fields.Many2one('x.tpl')\n\n"
      "    def _on(self):\n        description = self.description if self.description else ''\n"
      "        self.description = description + self.tpl_id.description\n"
      "        self.description = self.description + 'plain'\n")
m = module({"models/t.py": HT})
got = [f for f in verify_quality.check_data_integrity(None, os.path.join(m, "models/t.py"), HT.split("\n"), ALL, m, {})
       if f[2] == "html-concat"]
assert [f[0] for f in got] == [16], got
print("ok: html-concat of two Html values")

# OCA: a module of an OCA repository keeps its own author; a card's author is not asked for
OCA = "{'name': 'm', 'author': 'Acme, Odoo Community Association (OCA)', 'depends': ['base']}"
m = module({}, OCA)
assert project.is_oca(m) and project.is_oca(os.path.join(m, "static", "description"))
man = os.path.join(m, "__manifest__.py")
with mock.patch.object(project, "find_card", return_value=({"author": "Example Co"}, None)):
    assert verify_module.check_identity(man, [OCA], {1}) == []
    plain = module({}, OCA.replace(", Odoo Community Association (OCA)", ""))
    assert verify_module.check_identity(os.path.join(plain, "__manifest__.py"), [OCA.replace(", Odoo Community Association (OCA)", "")], {1})
print("ok: OCA modules keep their author")

# impact: the manifest is never imported, a helper imported by its siblings is used
m = module({"__init__.py": "from . import tests\n", "tests/__init__.py": "from . import test_a\n",
            "tests/common.py": "X = 1\n", "tests/test_a.py": "from .common import X\n", "models/orphan.py": "Y = 1\n",
            "models/__init__.py": ""})
changed = {os.path.join(m, p): ([], [], "", "A") for p in ("__manifest__.py", "tests/common.py", "models/orphan.py")}
got = cmd_impact.install_checks(type("I", (), {"rel": staticmethod(lambda p: p)})(), changed)
assert len(got) == 1 and "orphan.py" in got[0], got
print("ok: impact import check")

# pick: a static HTML page (old picker header too) is said to be no Odoo page
OLD = "[odoo-agent pick] Odoo: frontend page\nurl: file:///x/index.html  (route /x/index.html)\nxpath: //div\n"
out = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); from odoo_agent import cmd_pick; "
                      "cmd_pick.run(None, [], sys.argv[2])", os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      OLD], capture_output=True, text=True).stdout
assert "not an Odoo page" in out, out
print("ok: pick on a static page")

# verify --patch: a staged diff the working tree already holds (a new CSV doubled, its header read as a row)
with tempfile.TemporaryDirectory() as t:
    g = lambda *a: subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", *a], cwd=t, capture_output=True)  # noqa: E731
    g("init", "-q")
    os.makedirs(os.path.join(t, "m", "security"))
    open(os.path.join(t, "m", "__manifest__.py"), "w").write("{'name': 'm'}\n")
    g("add", ".")
    g("commit", "-qm", "init")
    open(os.path.join(t, "m", "security", "ir.access.csv"), "w").write(
        "id,name,model_id,group_id/id,operation,domain\na,a,x.y,base.group_portal,r,\"[\n  ('u', '=', 1),\n]\"\n")
    g("add", ".")
    open(os.path.join(t, "p.diff"), "w").write(g("diff", "--cached").stdout.decode())
    from odoo_agent.check_patch import patched
    vfs, added, probs = patched(os.path.join(t, "p.diff"), os.path.join(t, "m"))
    (path, lines), = vfs.items()
    assert lines.count("id,name,model_id,group_id/id,operation,domain") == 1 and not probs, (lines, probs)
    assert "/dev/null" not in path and ".." not in path, path
print("ok: verify --patch on a staged diff")

# Odoo 20 source: chained get_param, a removed filter anchor, a partly-removed selection value, a lambda parameter
SRC = os.environ.get("ODOO20_SRC", os.path.expanduser("~/workspace/odoo20"))
if not os.path.isdir(SRC):
    print("skipped the Odoo 20 cases: no checkout")
    sys.exit(0)
from odoo_agent.index import Index  # noqa: E402
ix = Index(SRC, [SRC + "/addons", SRC + "/odoo/addons"], quiet=True)
GP = ('from odoo import models\n\n\nclass M(models.Model):\n    _inherit = "account.move"\n\n    def _x(self):\n'
      '        if bool(\n            self.env["ir.config_parameter"]\n            .sudo()\n            .get_param("x.y")\n'
      '        ):\n            return 1\n')
got = verify_module.check_api(ix, GP.split("\n"), ALL, module({}), {})
assert [(f[0], "get_param" in f[3]) for f in got] == [(11, True)], got
print("ok: api on a chain split over lines")

SELP = ('from odoo import models\n\n\nclass P(models.Model):\n    _inherit = "purchase.order"\n\n    def _x(self):\n'
        '        for order in self:\n            pays = self.env["account.payment"].search([]).filtered(\n'
        '                lambda x: x.state in ["in_process", "paid"])\n')
got = [f for f in verify_traps5.check_bad_selection(ix, ast.parse(SELP), ALL) if f[2] == "bad-selection"]
assert [(f[0], f[1]) for f in got] == [(10, "WARN")] and "'in_process'" in got[0][3] and "'paid'" not in got[0][3].split(":")[0], got
print("ok: bad-selection on a lambda, one value gone")

from odoo_agent.verify_data import check_inherit_locators  # noqa: E402
VIEW = ['<odoo>', '<record id="v_search" model="ir.ui.view">', '<field name="model">account.payment</field>',
        '<field name="inherit_id" ref="account.view_account_payment_search"/>', '<field name="arch" type="xml">',
        '<filter name="reconciled" position="after">', '<filter string="Not Reconciled" name="reconciled"/>',
        '</filter>', '</field>', '</record>', '</odoo>']
m = module({"views/v.xml": "\n".join(VIEW)}, "{'name': 'm', 'depends': ['account']}")
got = check_inherit_locators(ix, os.path.join(m, "views/v.xml"), VIEW, ALL, m)
assert [(f[0], f[1]) for f in got] == [(6, "ERROR")], got
print("ok: an anchor does not find itself")
