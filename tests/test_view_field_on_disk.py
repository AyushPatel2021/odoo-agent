"""Run: python3 tests/test_view_field_on_disk.py
A view reading a field the module's own model file defines is not a view-field ERROR when the index is older than
that file (an index built before the .py edit and kept by the process; the check given only the .xml). A field
that really is not there still is.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["ODOO_AGENT_SHARED_CACHE"] = os.environ["ODOO_AGENT_CACHE"]   # a throwaway checkout: its own index

from odoo_agent import verify  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


MODEL = ("from odoo import fields, models\n\n\nclass Loan(models.Model):\n    _name = 'tool.loan'\n"
         "    _description = 'Loan'\n\n    name = fields.Char(help='Name.')\n")
VIEW = ('<odoo>\n<record id="view_loan_list" model="ir.ui.view">\n<field name="model">tool.loan</field>\n'
        '<field name="arch" type="xml">\n<list{deco}>\n<field name="name"/>\n</list>\n</field>\n</record>\n</odoo>\n')

with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    os.environ["ODOO_AGENT_CARDS"] = os.path.join(src, "cards")
    proj = os.path.join(src, "project_20", "repo")
    write(proj, "m/__manifest__.py", "{'name': 'm', 'depends': ['base']}\n")
    write(proj, "m/__init__.py", "from . import models\n")
    write(proj, "m/models/__init__.py", "from . import loan\n")
    write(proj, "m/models/loan.py", MODEL)
    write(proj, "m/views/v.xml", VIEW.format(deco=""))
    for c in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *c], cwd=proj, check=True)
    xml = os.path.join(proj, "m", "views", "v.xml")

    def check(deco):
        write(proj, "m/views/v.xml", VIEW.format(deco=deco))
        lines = open(xml).read().split("\n")
        return [f for f in verify.cross(xml, lines, set(range(1, len(lines) + 1))) if f[2] == "view-field"]

    assert check("") == []                      # builds the index the process keeps (verify._IX)
    write(proj, "m/models/loan.py", MODEL + "    return_condition = fields.Selection([('good', 'Good')], help='State.')\n")
    found = check(' decoration-danger="return_condition == \'good\'"')
    assert found == [], found                   # the stale index does not know it, the file on disk does
    found = check(' decoration-danger="return_state == \'good\'"')
    assert len(found) == 1 and "reads 'return_state', which does not exist on tool.loan" in found[0][3], found
print("ok")
