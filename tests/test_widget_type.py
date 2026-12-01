"""Run: python3 tests/test_widget_type.py
widget-type: a widget made for other types on a boolean prints formatBoolean's markup as raw text (a badge on a
boolean showed '<div class="o-checkbox ...">' under the record name, field report D5)."""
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


def run(files):
    with tempfile.TemporaryDirectory() as src:
        write(src, "odoo-bin", "")
        write(src, "odoo/release.py", "version_info = (19, 0, 0, 'final', 0, '')\n")
        write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
        write(src, "addons/web/__manifest__.py", "{'name': 'web', 'depends': ['base']}")
        write(src, "addons/web/static/src/fields.js",
              'export const badgeField = {\n    component: BadgeField,\n    supportedTypes: ["selection", "many2one", "char"],\n};\n'
              'registry.category("fields").add("badge", badgeField);\n'
              'export const toggleField = {\n    component: Toggle,\n    supportedTypes: ["boolean"],\n};\n'
              'registry.category("fields").add("boolean_toggle", toggleField);\n'
              'registry.category("fields").add("my_toggle", {\n    ...toggleField,\n    component: Other,\n});\n')
        proj = os.path.join(src, "project_19", "repo")
        write(proj, "m/__manifest__.py", "{'name': 'm', 'depends': ['web'], 'data': ['views/v.xml']}\n")
        write(proj, "m/__init__.py", "from . import models\n")
        write(proj, "m/models/__init__.py", "from . import a\n")
        write(proj, "m/models/a.py", "from odoo import fields, models\n\n\nclass A(models.Model):\n    _name = 'x.a'\n"
              "    _description = 'A'\n\n    is_open = fields.Boolean(help='Open')\n"
              "    state = fields.Selection([('a', 'A')], help='State')\n")
        for rel, body in files.items():
            write(proj, f"m/{rel}", body)
        for c in (["init", "-q"], ["add", "-A"]):
            subprocess.run(["git", *c], cwd=proj, check=True)
        env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))
        return subprocess.run([sys.executable, TOOL], cwd=proj, env=env, capture_output=True, text=True).stdout


VIEW = """<odoo>
<record id="v_form" model="ir.ui.view">
<field name="model">x.a</field>
<field name="arch" type="xml">
<form>
<field name="is_open" widget="badge"/>
<field name="state" widget="badge"/>
<field name="is_open" widget="boolean_toggle"/>
<field name="is_open" widget="my_toggle"/>
<field name="is_open" widget="unknown_one"/>
</form>
</field>
</record>
</odoo>
"""
out = run({"views/v.xml": VIEW})
got = [ln for ln in out.splitlines() if "[widget-type]" in ln]
assert len(got) == 1 and "v.xml:6: ERROR [widget-type]" in got[0] and "is_open is a boolean" in got[0] \
    and "char, many2one, selection" in got[0], out
print("ok")
