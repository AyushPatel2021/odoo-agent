"""Run: python3 tests/test_ported_false_alarms_b.py
False alarms a research classifier proved on Odoo 18 / 19 / 20 core, moved into the rules: secret-clear (a computed
field without store, a token_endpoint URL), api (a call written in a docstring / string; a model_id that is a model
name), load-order (ref= on a view-arch tag; ids made by a python _update_xmlids method a data file calls). Each pattern
stays quiet, the real bug still fires.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_data, verify_module  # noqa: E402
from odoo_agent.verify_robustness import check_secret  # noqa: E402


def module(files):
    m = os.path.join(tempfile.mkdtemp(), "m")
    for rel, text in files.items():
        os.makedirs(os.path.dirname(os.path.join(m, rel)), exist_ok=True)
        open(os.path.join(m, rel), "w").write(text)
    return m


def secret(path, text):
    lines = text.split("\n")
    return [f[2] for f in check_secret(path, lines, set(range(1, len(lines) + 1)), text)]


# ── secret-clear ──
assert secret("m/models/x.py", 'class X:\n    api_token = fields.Char(compute="_c")\n') == []
assert secret("m/models/x.py", 'class X:\n    api_token = fields.Char(compute="_c", store=True)\n') == ["secret-clear"]
assert secret("m/models/x.py", 'class X:\n    api_token = fields.Char()\n') == ["secret-clear"]
assert secret("m/views/x.xml", '<field name="token_endpoint"/>') == []
assert secret("m/views/x.xml", '<field name="api_token"/>') == ["secret-clear"]
print("ok: secret-clear")


# ── load-order ──
def load_order(files, target):
    m = module(files)
    lines = files[target].split("\n")
    return [f[2] for f in verify_data.check_load_order(os.path.join(m, target), lines, set(range(1, len(lines) + 1)), m, {})]


MAN = "{'name': 'm', 'data': ['data/a.xml', 'views/v.xml']}"
ARCH = ('<odoo>\n<record id="v" model="ir.ui.view">\n<field name="arch" type="xml">\n<form>\n'
        '<button name="x" type="object" ref="nothing_here"/>\n</form>\n</field>\n</record>\n</odoo>\n')
DATA = '<odoo>\n<record id="v" model="x">\n<field name="y" ref="nothing_here"/>\n</record>\n</odoo>\n'
assert load_order({"__manifest__.py": MAN, "data/a.xml": "<odoo/>", "views/v.xml": ARCH}, "views/v.xml") == []
assert load_order({"__manifest__.py": MAN, "data/a.xml": "<odoo/>", "views/v.xml": DATA}, "views/v.xml") == ["load-order"]
PY = {"models/x.py": "class X:\n    def _make_ids(self):\n        self.env['ir.model.data']._update_xmlids("
                     "[{'xml_id': 'm.made_in_py', 'record': self}])\n",
      "data/a.xml": '<odoo>\n<function model="x" name="_make_ids"/>\n</odoo>\n',
      "views/v.xml": '<odoo>\n<record id="v" model="x">\n<field name="y" ref="made_in_py"/>\n</record>\n</odoo>\n'}
assert load_order({"__manifest__.py": MAN, **PY}, "views/v.xml") == []
LATE = "{'name': 'm', 'data': ['views/v.xml', 'data/a.xml']}"         # the <function> loads after the ref
assert load_order({"__manifest__.py": LATE, **PY}, "views/v.xml") == ["load-order"]
print("ok: load-order")

# ── api (Odoo 20 source) ──
SRC = os.environ.get("ODOO20_SRC", os.path.expanduser("~/workspace/odoo20"))
if not os.path.isdir(SRC):
    print("skipped the Odoo 20 cases: no checkout")
    sys.exit(0)
from odoo_agent.index import Index  # noqa: E402
ix = Index(SRC, [SRC + "/addons", SRC + "/odoo/addons"], quiet=True)
mod = module({"__manifest__.py": "{'name': 'm', 'depends': ['base']}"})
H = 'from odoo import models\n\n\nclass P(models.Model):\n    _inherit = "res.partner"\n\n    def _x(self):\n'


def api(body):
    lines = (H + body).split("\n")
    return [f[2] for f in verify_module.check_api(ix, lines, set(range(1, len(lines) + 1)), mod, {})]


assert api('        """Call self.frobnicate_zz() here."""\n        return 1\n') == []
assert api('        """Note:\n        self.frobnicate_zz() is called\n        """\n        return 1\n') == []
assert api('        msg = "self.frobnicate_zz() failed"\n        return msg\n') == []
assert api('        return self.frobnicate_zz()\n') == ["api"]

CSV = ["id,name,model_id,group_id/id,operation,domain", "a,a,x.model_line,base.group_user,r,"]
real = verify_data.own_classes
with mock.patch.object(verify_data, "own_classes", lambda i, m: m == "x.model_line" or real(i, m)):
    assert verify_data.check_csv_header(ix, os.path.join(mod, "security/ir.access.csv"), CSV, {1, 2}) == []
got = verify_data.check_csv_header(ix, os.path.join(mod, "security/ir.access.csv"), CSV[:1] + ["a,a,m.model_x_line,base.group_user,r,"], {1, 2})
assert [f[2] for f in got] == ["api"] and "is an xml id" in got[0][3], got
print("ok: api")
