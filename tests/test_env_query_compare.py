"""Run: python3 tests/test_env_query_compare.py
Checks env parsing, query validation and compare across two fake checkouts.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "bin", "odoo-agent")
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import cmd_env, live  # noqa: E402

# ── env: odoo-bin option forms seen in use ──
p = live.parse_args("--addons=addons/,enterprise_18/ -d shop_dev -p 8070 --dev=reload,qweb".split())
assert p["db"] == "shop_dev" and p["port"] == "8070" and p["addons"].startswith("addons/"), p
p = live.parse_args("-c /x.conf --database=foo --http-port=8987 --stop-after-init -u mod --test-tags=/m:C".split())
assert p["conf"] == "/x.conf" and p["db"] == "foo" and p["update"] == "mod" and p["once"] and p["test"], p
assert live.parse_args("shell -d x --no-http".split()) == {"shell": True, "db": "x"}
up = {"pid": 7, "etime": "00:10", "mode": "UPGRADE", "port": "", "db": "prod", "update": "sale", "dev": ""}
assert "schema changing, wait" in cmd_env.fmt_server(up, "prod")
srv = dict(up, mode="server", port="8069", update="")
assert "do not run -u/-i while it is up" in cmd_env.fmt_server(srv, "prod") and "THIS" not in cmd_env.fmt_server(srv, "other")


def tree(base, ver, body):
    files = {
        "odoo-bin": "", "odoo/release.py": f"version_info = ({ver}, 0, 0, 'final', 0, '')\n",
        "odoo/models.py": "class BaseModel:\n    _name = None\n",
        "addons/base/__manifest__.py": "{'name': 'base', 'depends': []}",
        "addons/base/models/partner.py": body,
        "addons/base/views/v.xml": ("<odoo>\n  <record id=\"view_partner_form\" model=\"ir.ui.view\">\n"
                                    f"    <field name=\"model\">res.partner</field>\n    <field name=\"name\">v{ver}</field>\n"
                                    "  </record>\n</odoo>\n"),
    }
    for rel, text in files.items():
        path = os.path.join(base, f"odoo{ver}", rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "w").write(text)
    return os.path.join(base, f"odoo{ver}")


V18 = ("from odoo import models, fields\nclass Partner(models.Model):\n    _name = 'res.partner'\n"
       "    name = fields.Char(help='n')\n    category_id = fields.Many2one('res.partner.category', help='c')\n"
       "    ref = fields.Char(help='r')\n    company_type = fields.Selection([('a', 'A')], compute='_ct', help='t')\n"
       "    parent_id = fields.Many2one('res.partner', help='p')\n"
       "    def _ct(self):\n        pass\n    def action_go(self):\n        self._context.get('x')\n        return 1\n")
V20 = ("from odoo import models, fields\nclass Partner(models.Model):\n    _name = 'res.partner'\n"
       "    name = fields.Char(help='n')\n    privilege_id = fields.Many2one('res.groups.privilege', help='p')\n"
       "    ref = fields.Integer(help='r')\n    def action_go(self):\n        self.env.context.get('x')\n        return 1\n")

with tempfile.TemporaryDirectory() as ws:
    o18, o20 = tree(ws, 18, V18), tree(ws, 20, V20)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(ws, ".cache"), ODOO_AGENT_CARDS=os.path.join(ws, "cards"))

    # a module only in 18 (compared as a whole at the end)
    for rel, text in {"__manifest__.py": "{'name': 'p', 'depends': ['base']}",
                      "models/p.py": ("from odoo import models, fields\nclass P(models.Model):\n    _inherit = 'res.partner'\n"
                                      "    name = fields.Char(help='mine')\n    def _ct(self):\n        return super()._ct()\n"
                                      "    def action_go(self):\n        return super().action_go()\n"),
                      "views/v.xml": ("<odoo>\n  <record id=\"v\" model=\"ir.ui.view\">\n    <field name=\"inherit_id\" "
                                      "ref=\"base.view_partner_form\"/>\n  </record>\n</odoo>\n")}.items():
        os.makedirs(os.path.dirname(os.path.join(o18, "addons", "partner_ext", rel)), exist_ok=True)
        open(os.path.join(o18, "addons", "partner_ext", rel), "w").write(text)

    def run(*args, cwd=o18):
        r = subprocess.run([sys.executable, TOOL, *args], cwd=cwd, env=env, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    # ── query: every guessed name refused in milliseconds, before Odoo is started ──
    code, out = run("query", "res.partner",
                    "[('company_type','=','a'), ('parnet_id.name','ilike','x'), ('name','contains','x')]",
                    "name,emial", "--order", "company_type desc")
    assert code == 1 and "NOT RUN" in out, out
    for needle in ("'emial' does not exist on res.partner",
                   "company_type is computed, not stored and has no search method",
                   "'parnet_id' does not exist on res.partner (closest: parent_id)",
                   "operator 'contains'", "company_type is not stored: it cannot be grouped or ordered by"):
        assert needle in out, f"missing {needle!r}\n{out}"
    code, out = run("query", "res.partner", "[('parent_id.ref','=','x')]", "name")
    assert code == 1 and "has no project card" in out, out          # valid -> reaches the live gate, not Odoo
    code, out = run("query", "res.partnr")
    assert code == 1 and "res.partner" in out and "Do not use it as if Odoo had it" in out, out

    # ── compare: model shape, member body, xml record, across two checkouts ──
    code, out = run("compare", "18", "20", "res.partner")
    assert code == 0, out
    for needle in ("fields removed (3)", "category_id", "company_type", "parent_id", "fields added (1)", "privilege_id",
                   "ref: Char -> Integer", "methods removed (1)", "_ct"):
        assert needle in out, f"missing {needle!r}\n{out}"
    code, out = run("compare", "18", "20", "res.partner.action_go")
    assert "-        self._context.get('x')" in out and "+        self.env.context.get('x')" in out, out
    code, out = run("compare", "18", o20, "base.view_partner_form")          # a path works as well as a number
    assert "-    <field name=\"name\">v18</field>" in out and "+    <field name=\"name\">v20</field>" in out, out
    code, out = run("compare", "18", "20", "res.partner.nope_xyz")
    assert code == 1 and "Do not invent it" in out, out
    # a whole module: what it builds on, changed / gone / the same in 20
    code, out = run("compare", "18", "20", "partner_ext")
    assert code == 0 and "partner_ext: what it builds on, 18.0 -> 20.0" in out, out
    assert "GONE     res.partner._ct" in out and "CHANGED  res.partner.action_go  base addons/base/models/partner.py:" in out, out
    assert "same     1: res.partner.name" in out and "CHANGED  base.view_partner_form" in out, out
print("ok")

# env prints the exact shell / server commands of THIS project (agents guessed: python3 -c "import odoo", another
# checkout's odoo-bin, an invented -c path), the subcommand first as odoo-bin needs it
import contextlib as _cl  # noqa: E402
import io as _io  # noqa: E402
from unittest import mock as _mock  # noqa: E402
_buf = _io.StringIO()
with _mock.patch.object(live, "servers", return_value=[]), _mock.patch.object(live, "psql", return_value=None), \
        _mock.patch.object(live, "check_python", return_value=(True, "")), _cl.redirect_stdout(_buf):
    cmd_env.run(({"db": "proj", "python": "/v/py", "addons": "addons,~/p/app", "port": "8070"}, "/c/proj.md"), "/src")
_out = _buf.getvalue()
assert f"shell:  /v/py /src/odoo-bin shell -d proj --addons-path=/src/addons,{os.path.expanduser('~/p/app')} --no-http" in _out, _out
assert "server: /v/py /src/odoo-bin -d proj" in _out and "--http-port=8070" in _out, _out
print("ok: env prints this project's commands")
