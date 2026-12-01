"""Run: python3 tests/test_round10_ex_rt.py
Round 10 of the core sweep: false alarms of verify_runtime.py rules (maybe-unbound, read-after-super,
js-import-missing). Each shape: the core form stays quiet, the bug the rule is for still fires.
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import index, verify_flow, verify_runtime as vr  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def mu(body):
    L = body.splitlines()
    return [g[0] for g in vr.check_maybe_unbound(L, set(range(1, len(L) + 1)), ast.parse(body), None)]


# ── maybe-unbound: `x.id or v.id` reads v only where x is empty (mrp_production.py _compute_location_src_id) ──
FB = ("def f(self):\n    for p in self:\n        if not p.t.src or not p.t.dest:\n            fb = 1\n"
      "        p.x = p.t.src.id or fb.id\n")
assert mu(FB) == []
assert mu(FB.replace("p.t.src.id or", "p.t.src.name or")) == [5]       # a name says nothing about src
assert mu(FB.replace("p.t.src.id or", "p.t.other.id or")) == [5]       # another record than the guard's
print("ok: maybe-unbound: x.id false means x empty")

with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n    def write(self, vals):\n        pass\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/base/models/p.py", "from odoo import api, models, fields\nclass P(models.Model):\n"
          "    _name = 'res.partner'\n    name = fields.Char()\n    child_ids = fields.One2many('res.partner', 'name')\n"
          "    def _drop(self):\n        self.child_ids = False\n        return self\n"
          "    def write(self, vals):\n        self.child_ids = False\n        return True\n")
    write(src, "addons/ax_mod/__manifest__.py", "{'name': 'ax_mod', 'depends': ['base']}")
    subprocess.run(["git", "init", "-q", src])
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)
    py = os.path.join(src, "addons/ax_mod/models/m.py")

    def run(text, rule):
        write("/", py, text)
        verify_flow._MDEFS.clear()
        L = text.splitlines()
        return sorted(g[0] for g in vr.check_runtime(ix, py, L, set(range(1, len(L) + 1)), os.path.dirname(
            os.path.dirname(py)), {}) if g[2] == rule)

    head = "from odoo import models\nclass M(models.Model):\n    _inherit = 'res.partner'\n"
    # ── read-after-super: a read tested together with the keys of vals (repair stock_move.py write) ──
    wr = head + "    def write(self, vals):\n        res = super().write(vals)\n        for r in self:\n" \
        "            if {}:\n                r._log()\n        return res\n"
    assert run(wr.format("not r.child_ids and 'child_ids' not in vals"), "read-after-super") == []
    assert run(wr.format("r.child_ids and any(f in vals for f in ('name',))"), "read-after-super") == []
    assert run(wr.format("not r.child_ids"), "read-after-super") == [7]
    assert run(wr.format("not r.child_ids and 'child_ids' not in self"), "read-after-super") == [7]   # not vals
    # ── ... on the records super() returned (purchase_stock stock.py _create_return) ──
    dr = head + "    def _drop(self):\n        rec = super()._drop()\n        rec._log({}.child_ids)\n        return rec\n"
    assert run(dr.format("rec"), "read-after-super") == []
    assert run(dr.format("self"), "read-after-super") == [6]
    print("ok: read-after-super")

# ── js-import-missing: a test file only listed in a bundle nothing serves (pos_settle_due 18) ──
with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (18, 0, 0, 'final', 0, '')\n")
    write(src, "addons/web/__manifest__.py", "{'name': 'web', 'assets': {'web.assets_unit_tests': ['web/static/tests/**/*'], 'web.assets_backend': []}}")
    write(src, "addons/web/static/src/core/utils/strings.js", "export function capitalize(s) { return s; }\n")
    write(src, "addons/ay_mod/__manifest__.py", "{'name': 'ay_mod', 'depends': ['web'], 'assets': "
          "{'web.assets_gone_tests': ['ay_mod/static/tests/**/*']}}")
    js = write(src, "addons/ay_mod/static/tests/t.js", 'import { nope } from "@web/core/utils/strings";\nnope();\n')
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)
    moddir = os.path.join(src, "addons/ay_mod")

    def js_run():
        L = open(js).read().splitlines()
        return [g[:3] for g in vr.check_js_imports(ix, js, L, set(range(1, len(L) + 1)), moddir, {})]
    assert js_run() == []
    # the bundle is served (another manifest names it): the import fires
    write(src, "addons/web/views/x.xml", '<t t-call-assets="web.assets_gone_tests"/>\n')
    assert js_run() == [(1, "ERROR", "js-import-missing")]
    # ... and in the bundle of the module itself: fires too
    os.remove(os.path.join(src, "addons/web/views/x.xml"))
    write(src, "addons/ay_mod/__manifest__.py", "{'name': 'ay_mod', 'depends': ['web'], 'assets': "
          "{'ay_mod.assets_tests': ['ay_mod/static/tests/**/*']}}")
    assert js_run() == [(1, "ERROR", "js-import-missing")]
    # ── an undefined import only stored on the component, read nowhere (mail thread.js this.escape): a dead import ──
    write(src, "addons/ay_mod/__manifest__.py", "{'name': 'ay_mod', 'depends': ['web']}")
    st = write(src, "addons/ay_mod/static/src/c.js", 'import { escape } from "@web/core/utils/strings";\n'
               "class C {\n    setup() {\n        this.escape = escape;\n    }\n}\n")

    def st_run():
        L = open(st).read().splitlines()
        return [g[:2] for g in vr.check_js_imports(ix, st, L, set(range(1, len(L) + 1)), moddir, {})]
    assert st_run() == [(1, "WARN")]
    write(src, "addons/ay_mod/static/src/c.xml", '<t t-name="ay_mod.C"><t t-out="escape(x)"/></t>\n')
    vr._xml_words.cache_clear()
    assert st_run() == [(1, "ERROR")]                         # the template calls it: throws
    os.remove(os.path.join(src, "addons/ay_mod/static/src/c.xml"))
    vr._xml_words.cache_clear()
    write("/", st, open(st).read() + "new C().escape('x');\n")
    assert st_run() == [(1, "ERROR")]                         # read in the file
    print("ok: js-import-missing")
