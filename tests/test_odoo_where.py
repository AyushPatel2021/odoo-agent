"""Run: python3 tests/test_odoo_where.py
Checks the chain order and the no-guess exit on a fake addons tree.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(__file__), "..", "bin", "odoo-where")
FILES = {
    "a/__manifest__.py": "{'name': 'a', 'depends': ['base']}",
    "a/models/x.py": (
        "from odoo import models, fields\n"
        "class X(models.Model):\n"
        "    _name = 'x.thing'\n"
        "    _inherit = ['mail.thread']\n"
        "    partner_id = fields.Many2one('res.partner')\n"
        "    def action_go(self):\n"
        "        pass\n"
    ),
    "b/__manifest__.py": "{'name': 'b', 'depends': ['a']}",
    "b/models/x.py": (
        "from odoo import models\n"
        "class X(models.Model):\n"
        "    _name = 'x.thing'\n"
        "    _inherit = ['x.thing', 'some.mixin']\n"
        "    def action_go(self):\n"
        "        return super().action_go()\n"
    ),
}


def run(root, *args):
    return subprocess.run([sys.executable, TOOL, "-p", root, *args], capture_output=True, text=True)


with tempfile.TemporaryDirectory() as root:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(root, ".cache")  # keep test indexes out of the real cache
    for rel, body in FILES.items():
        os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
        open(os.path.join(root, rel), "w").write(body)

    out = run(root, "x.thing").stdout
    assert "define  a " in out and "extend  b " in out, out  # _name == _inherit is an EXTENSION

    out = run(root, "x.thing", "action_go").stdout
    assert out.index(" a ") < out.index(" b "), out  # base first, dependent module after

    assert "Many2one" in run(root, "x.thing", "partner_id").stdout

    r = run(root, "x.thing", "action_og")
    assert r.returncode == 1 and "Do not use it as if Odoo had it" in r.stdout and "action_go" in r.stdout, r.stdout

    # a method of another model: where it is, and its signature (a second look-up each time otherwise)
    os.makedirs(os.path.join(root, "d", "models"))
    open(os.path.join(root, "d", "__manifest__.py"), "w").write("{'name': 'd', 'depends': ['a']}")
    open(os.path.join(root, "d", "models", "y.py"), "w").write(
        "from odoo import models\nclass Y(models.Model):\n    _name = 'y.other'\n"
        "    def schedule_it(self, kind='',\n                    when=None):\n        pass\n")
    r = run(root, "x.thing", "schedule_it")
    assert r.returncode == 1 and "y.other.schedule_it" in r.stdout and "def schedule_it(self, kind='', when=None):" in r.stdout, r.stdout
    # xml ids: one under the wrong module gets the right one; a comma list gets an answer per id
    os.makedirs(os.path.join(root, "d", "data"))
    open(os.path.join(root, "d", "data", "g.xml"), "w").write(
        '<odoo>\n<record id="group_d_user" model="res.groups"><field name="name">U</field></record>\n</odoo>\n')
    r = run(root, "a.group_d_user")
    assert r.returncode == 1 and "d.group_d_user" in r.stdout, r.stdout
    r = run(root, "d.group_d_user,zz.nope")
    assert "d.group_d_user is an xml id" in r.stdout and "zz.nope: NOT FOUND" in r.stdout, r.stdout
    # a record id asked as a member (`where res.groups group_sale`): the records, not the closest method names
    open(os.path.join(root, "d", "models", "g.py"), "w").write(
        "from odoo import models\nclass G(models.Model):\n    _name = 'res.groups'\n    def _add_groupby_values(self):\n        pass\n")
    r = run(root, "res.groups", "group_d")
    assert r.returncode == 1 and "reads as a record id" in r.stdout and "d.group_d_user (" in r.stdout, r.stdout
    assert "_add_groupby_values" not in r.stdout, r.stdout
    # a missing model asked with several members: said once
    r = run(root, "zz.model", "a,b,c")
    assert r.returncode == 1 and r.stdout.count("NOT FOUND") == 1, r.stdout

    r = run(root, "x.thingy")
    assert r.returncode == 1 and "x.thing" in r.stdout, r.stdout

    # --grep: model names first; no model name holds the text -> the lines of code that do, never an empty answer
    assert run(root, "--grep", "x.th").stdout.split() == ["x.thing"]
    out = run(root, "--grep", "some.mixin").stdout
    assert "b/models/x.py:4:" in out and "lines of code" in out, out
    r = run(root, "--grep", "zz_nowhere")
    assert r.returncode == 1 and "NOT FOUND" in r.stdout, r.stdout

    # front-end names: a SCSS variable, a CSS class, a static file's bundles (they answered "model ... does not exist")
    extra = {
        "c/__manifest__.py": "{'name': 'c', 'depends': ['a'], 'assets': {'web.assets_backend': ['c/static/src/**/*'],"
                             " 'web.assets_tests': [('remove', 'c/static/src/old.js')]}}",
        "c/static/src/x.scss": "$c-accent: #f00 !default;\n.c_card { color: $c-accent; }\n",
        "c/static/src/x.xml": '<templates><t t-name="c.Card"><div class="c_card o_x"/></t></templates>\n',
        "c/static/src/old.js": "export const x = 1;\n",
        "c/static/lonely.js": "export const y = 2;\n",
    }
    for rel, body in extra.items():
        os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
        open(os.path.join(root, rel), "w").write(body)
    out = run(root, "$c-accent").stdout
    assert "1 definition(s), 1 use(s)" in out and "c/static/src/x.scss:1:" in out, out
    out = run(root, ".c_card").stdout
    assert "styled in:" in out and "x.scss:2:" in out and "put on elements in:" in out and "x.xml:1:" in out, out
    out = run(root, "c/static/src/old.js").stdout
    assert "loaded by:" in out and "web.assets_backend" in out and "taken out of:" in out, out
    r = run(root, "c/static/lonely.js")
    assert r.returncode == 1 and "in NO asset bundle" in r.stdout, r.stdout

    # example on a front-end concept answers with the call core makes for it, not Python method names
    open(os.path.join(root, "c/static/src/menu.js"), "w").write(
        'import { registry } from "@web/core/registry";\nregistry.category("systray").add("c.Menu", { Component: Menu });\n')
    agent = os.path.join(os.path.dirname(TOOL), "odoo-agent")
    out = subprocess.run([sys.executable, agent, "-p", root, "example", "systray", "item", "counter"],
                         capture_output=True, text=True).stdout
    assert "a systray item" in out and "c/static/src/menu.js:2:" in out, out

print("ok")
