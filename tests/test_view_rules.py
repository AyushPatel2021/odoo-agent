"""Run: python3 tests/test_view_rules.py
Checks the version-dependent odoo-check view / JS rules: kanban card vs kanban-box, <chatter/>, xpath into //tree,
@odoo-module on 17, static/ OWL templates.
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


def run(version, files):
    with tempfile.TemporaryDirectory() as src:
        write(src, "odoo-bin", "")
        write(src, "odoo/release.py", f"version_info = ({version}, 0, 0, 'final', 0, '')\n")
        write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
        proj = os.path.join(src, f"project_{version}", "repo")
        write(proj, "m/__manifest__.py", "{'name': 'm', 'depends': ['base']}\n")
        for rel, body in files.items():
            write(proj, f"m/{rel}", body)
        for c in (["init", "-q"], ["add", "-A"]):
            subprocess.run(["git", *c], cwd=proj, check=True)
        env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))
        return subprocess.run([sys.executable, TOOL], cwd=proj, env=env, capture_output=True, text=True).stdout


VIEWS = ('<odoo>\n<t t-name="kanban-box"/>\n<t t-name="card"/>\n<chatter/>\n'
         '<xpath expr="//tree/field[@name=\'x\']" position="after"/>\n<list/>\n</odoo>\n')
out17 = run(17, {"views/v.xml": VIEWS, "static/src/a.js": "import { x } from 'y';\n",
                 "static/src/b.js": "/** @odoo-module **/\nimport { x } from 'y';\n",
                 "static/src/t.xml": '<templates><C attrs="{}"/></templates>\n'})
assert 'v.xml:3: ERROR [kanban-box] 17 kanban views need <t t-name="kanban-box">' in out17, out17
assert "v.xml:4: ERROR [chatter]" in out17 and "v.xml:6: ERROR [list]" in out17, out17
# (b.js and t.xml are in no asset bundle of this bare module: only that not-in-assets WARN may name them)
assert "a.js:1: ERROR [odoo-module]" in out17 and "b.js:1: ERROR" not in out17, out17
assert not [ln for ln in out17.splitlines() if "t.xml" in ln and "[not-in-assets]" not in ln], out17  # OWL template: no view check
out19 = run(19, {"views/v.xml": VIEWS})
assert "v.xml:2: ERROR [kanban-box]" in out19 and "v.xml:5: ERROR [tree] xpath into //tree" in out19, out19
assert "[chatter]" not in out19 and "[odoo-module]" not in out19, out19

# a kanban card reading record.<field>.raw_value of a field the view does not load throws on the first card; quiet
# for a declared field, one used in invisible=, one a widget's options name, one read with ?., and write_date
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent.verify_ui import check_kanban_record_fields  # noqa: E402
KAN = ('<kanban>\n<templates><t t-name="card">\n<field name="name"/>\n'
       '<field t-if="record.stage.raw_value != \'done\'" name="deadline"/>\n</t></templates>\n</kanban>\n')
got = check_kanban_record_fields(None, "v.xml", KAN.split("\n"), None)
assert [(g[0], g[2]) for g in got] == [(4, "kanban-record-field")] and "record.stage" in got[0][3], got
OK = ('<kanban>\n<field name="stage"/>\n<templates><t t-name="card">\n'
      '<field t-if="record.stage.raw_value != \'done\' and record.lang_ids.raw_value.length > 0" name="lang_ids"/>\n'
      '<i invisible="not warning" t-att-title="record.warning.raw_value"/>\n'
      '<field name="date_start" widget="daterange" options="{\'end_date_field\': \'date\'}"/>\n'
      '<div t-if="record.date.raw_value or record.disc?.raw_value"><t t-out="record.disc.value"/></div>\n'
      '<img t-att-src="record.write_date.raw_value"/>\n</t></templates>\n</kanban>\n')
assert check_kanban_record_fields(None, "v.xml", OK.split("\n"), None) == []
# a hand-built partner avatar <img> in a card: many2one_avatar on 18+ (core 17 still builds them, so quiet there)
AV = ('<odoo>\n<img t-if="record.partner_id.raw_value"\n'
      ' t-attf-src="/web/image/res.partner/{{ record.partner_id.raw_value }}/avatar_128"/>\n'
      '<img t-att-src="kanban_image(\'res.users\', \'avatar_128\', record.user_id.raw_value)"/>\n'
      '<img t-att-src="\'/web/image/hr.employee.public/\' + record.employee_id.raw_value + \'/avatar_128\'"/>\n</odoo>\n')
out = run(19, {"views/v.xml": AV})
assert "v.xml:3: WARN [avatar-img]" in out and "v.xml:4: WARN [avatar-img]" in out and "v.xml:5:" not in out, out
assert "[avatar-img]" not in run(17, {"views/v.xml": AV})
# empty-assets: an 'assets' block left with no file after the last style file was deleted; a block with a file is fine
out = run(20, {"__manifest__.py": "{'name': 'm', 'depends': ['base'],\n 'assets': {'web.assets_backend': []}}\n"})
assert "[empty-assets]" in out, out
out = run(20, {"__manifest__.py": "{'name': 'm', 'depends': ['base'],\n 'assets': {'web.assets_backend': ['m/static/a.scss']}}\n",
               "static/a.scss": ".x { color: red; }\n"})
assert "[empty-assets]" not in out, out
# help-needed: a number, choice or settings field with no help=; a plain name or a field with help is fine
PY = ("from odoo import fields, models\nclass T(models.Model):\n    _name = 'm.t'\n"
      "    name = fields.Char()\n    ring_timeout = fields.Integer()\n    mode = fields.Selection([('a', 'A')])\n"
      "    days = fields.Integer(help='Days before the reminder.')\n"
      "class S(models.TransientModel):\n    _inherit = 'res.config.settings'\n    api_key = fields.Char()\n"
      # a date named *date* and a money field say what they are; a deadline without "date" in its name still asks
      "class U(models.Model):\n    _name = 'm.u'\n    repair_sent_date = fields.Date()\n    cost = fields.Monetary()\n"
      "    sla_deadline = fields.Datetime()\n")
out = run(20, {"models/t.py": PY, "__init__.py": "from . import models\n", "models/__init__.py": "from . import t\n"})
hits = sorted(int(ln.split(":")[1]) for ln in out.splitlines() if "[help-needed]" in ln)
assert hits == [5, 6, 10, 15], out
# status-hex: Bootstrap's status colour written by hand in a widget style; a brand colour is fine
out = run(20, {"static/src/w.scss": ".o_w_low { background: #dc3545; }\n.o_w_brand { color: #714b67; }\n"})
assert "w.scss:1: WARN [status-hex]" in out and "w.scss:2" not in out, out
# empty-asset names the classes the emptied style file styled that a view still sets (a dead form class)
import importlib.machinery as _ilm  # noqa: E402
_oc = _ilm.SourceFileLoader("odoo_check_bin", TOOL).load_module()
with tempfile.TemporaryDirectory() as _d:
    write(_d, "m/__manifest__.py", "{'name': 'm'}\n")
    write(_d, "m/views/v.xml", '<form class="o_m_ticket_form"><sheet/></form>\n')
    _p = os.path.join(_d, "m/static/src/m.scss")
    write(_d, "m/static/src/m.scss", "// the default width is kept\n")
    _msg = _oc._dead_classes(_p, ".o_m_ticket_form .o_chatter { width: 50vw; }\n.o_m_unused { color: red; }\n")
    assert "o_m_ticket_form from views/v.xml" in _msg and "o_m_unused" not in _msg, _msg
    assert _oc._dead_classes(_p, "") == ""
# request-id-comment: a request id copied into a code comment; an ordinary comment is fine
out = run(20, {"models/x.py": "# keeps the paid share (R2)\nA = 1\n# R12: monthly close\nB = 2\n# a plain note\n"})
assert "x.py:1: WARN [request-id-comment]" in out and "x.py:5" not in out, out
print("ok")
# required-compute: required + stored + computed with no precompute and no default is NULL at the INSERT
RC = ("from odoo import api, fields, models\nclass T(models.Model):\n    _name = 'm.t'\n"
      "    a_id = fields.Many2one('res.partner', compute='_c', store=True, required=True, help='x')\n"
      "    b_id = fields.Many2one('res.partner', compute='_c', store=True, required=True, precompute=True, help='x')\n"
      "    c = fields.Char(compute='_c', store=True, required=True, default='x', help='x')\n"
      "    d = fields.Char(compute='_c', required=True, help='x')\n"
      "    @api.depends('name')\n    def _c(self):\n        pass\n")
out = run(20, {"models/t.py": RC})
assert [int(ln.split(":")[1]) for ln in out.splitlines() if "[required-compute]" in ln] == [4], out
print("ok: required-compute")
