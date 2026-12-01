"""Run: python3 tests/test_verify_speed.py
odoo-check speed: whole-module work done once (module walks kept, a stock tree's update sites kept per checkout,
removed names once per index), module walks skipped when the file cannot have the finding, and the incremental run
(verify_cache) gives exactly the output of an uncached run after each edit, revert, new and deleted file.
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "bin", "odoo-check")
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import fastast, verify_calls, verify_removed, verify_robustness, verify_runtime  # noqa: E402

# a whole module's walk is kept: same nodes, same order, walked once
tree = ast.parse("class A:\n    def f(self):\n        return [x for x in range(3)]\n")
assert ast.walk is fastast.walk and list(ast.walk(tree)) == list(fastast._walk(tree))
with mock.patch.object(fastast, "_walk", side_effect=AssertionError("walked again")):
    assert len(list(ast.walk(tree))) > 5
fn = tree.body[0].body[0]
assert list(ast.walk(fn)) == list(fastast._walk(fn))                  # any other node: as before


# no scheduled job with a new loop in this file / no new line reading the user's zone: the module is not read at all
def no_walk(*a, **k):
    raise AssertionError("the module was read")


text = "from odoo import models\nclass A(models.Model):\n    _name = 'a.a'\n    def go(self):\n        for r in self:\n            r.x = 1\n"
lines = text.split("\n")
with mock.patch.object(verify_robustness, "_py_files", no_walk):
    assert verify_robustness.check_job_calls("/m/a.py", lines, set(range(1, 8)), "/m", ast.parse(text), text) == []
with mock.patch.object(os, "walk", no_walk):
    assert verify_calls.check_cron_user_tz(lines, set(range(1, 8)), "/m", [text]) == []
cron = text.replace("def go(self)", "def _cron_go(self)").replace("r.x = 1", "tz = self.env.user.tz")
with tempfile.TemporaryDirectory() as d:
    open(os.path.join(d, "a.py"), "w").write(cron)
    found = verify_calls.check_cron_user_tz(cron.split("\n"), set(range(1, 8)), d, [cron])
    assert [f[2] for f in found] == ["cron-tz"], found


# removed names: once per index
class Ix:
    src, n = "/nowhere", 0

    def q(self, sql, args=()):
        Ix.n += 1
        return [("partner_id",)]


ix = Ix()
with mock.patch.object(verify_removed, "older_checkouts", return_value=["/old"]), \
        mock.patch.object(verify_removed, "field_names", side_effect=lambda p: {"old_gone_name", "partner_id"} if p == "/old" else set()):
    assert verify_removed.removed_names(ix) == {"old_gone_name"} and Ix.n == 2
    assert verify_removed.removed_names(ix) == {"old_gone_name"} and Ix.n == 2

# a stock tree's update sites: one grep per checkout and model, the same answer as before
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "m", "models", "x.py")
    os.makedirs(os.path.dirname(p))
    open(p, "w").write("def sync(self, vals):\n    rec = self.env['x.y'].search([])\n    return rec\n\n"
                       "def other(self):\n    return self.env['x.y']\n")
    assert verify_runtime._update_candidates.uncached(d, "x.y", d) == [(p, 1, 3, "sync")]

# incremental verify == uncached verify, edit after edit (a cross-file finding flips with the other file)
WIZ = ("from odoo import api, fields, models\n\n\nclass R(models.TransientModel):\n    _name = 'x.return'\n"
       "    line_ids = fields.One2many('x.return.line', 'wizard_id')\n\n    @api.model\n"
       "    def default_get(self, fields_list):\n        res = super().default_get(fields_list)\n"
       "        res['line_ids'] = [(0, 0, {'asset_id': a}) for a in self.env.context.get('active_ids', [])]\n"
       "        return res\n")
LINE = ("from odoo import fields, models\n\n\nclass L(models.TransientModel):\n    _name = 'x.return.line'\n"
        "    wizard_id = fields.Many2one('x.return')\n    asset_id = fields.Many2one('res.partner', required=True)\n")
VIEW = ('<odoo>\n<record id="v" model="ir.ui.view">\n<field name="name">x</field>\n<field name="model">x.return</field>\n'
        '<field name="arch" type="xml">\n<form>\n<field name="line_ids">\n<list editable="bottom">\n'
        '<field name="asset_id" readonly="1"/>\n</list>\n</field>\n</form>\n</field>\n</record>\n</odoo>\n')


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


with tempfile.TemporaryDirectory() as root:
    root = os.path.realpath(root)
    ENV = dict(os.environ, HOME=root, ODOO_AGENT_CACHE=os.path.join(root, ".cache"),
               ODOO_AGENT_CARDS=os.path.join(root, "cards"))
    ENV.pop("ODOO_AGENT_NO_VERIFY_CACHE", None)
    os.makedirs(os.path.join(root, "cards"))
    write(root, "odoo-bin", "")
    write(root, "odoo/release.py", "version_info = (19, 0, 0, 'final', 0, '')\n")
    write(root, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(root, "odoo/addons/base/models/p.py", "from odoo import fields, models\nclass P(models.Model):\n    _name = 'res.partner'\n"
          "    name = fields.Char()\nclass V(models.Model):\n    _name = 'ir.ui.view'\n    name = fields.Char()\n"
          "    model = fields.Char()\n    arch = fields.Text()\n")
    proj = os.path.join(root, "custom")
    write(proj, "x_mod/__manifest__.py", "{'name': 'x_mod', 'depends': ['base'], 'data': ['wizard/w_views.xml']}")
    write(proj, "x_mod/__init__.py", "from . import wizard\n")
    write(proj, "x_mod/wizard/__init__.py", "from . import w\nfrom . import line\n")
    write(proj, "x_mod/wizard/w.py", WIZ)
    line = write(proj, "x_mod/wizard/line.py", LINE)
    view = write(proj, "x_mod/wizard/w_views.xml", VIEW)

    def both():
        cached = subprocess.run([sys.executable, TOOL], cwd=proj, capture_output=True, text=True, env=ENV)
        plain = subprocess.run([sys.executable, TOOL], cwd=proj, capture_output=True, text=True,
                               env=dict(ENV, ODOO_AGENT_NO_VERIFY_CACHE="1"))
        assert cached.stdout == plain.stdout, (cached.stdout, plain.stdout)
        return cached.stdout

    first = both()
    assert "ERROR [readonly-unsaved]" in first, first
    open(line, "w").write(LINE.replace(", required=True", ""))              # the other file: ERROR -> WARN
    out = both()
    assert "WARN [readonly-unsaved]" in out and "ERROR [readonly-unsaved]" not in out, out
    open(view, "w").write(VIEW.replace('readonly="1"', 'readonly="1" force_save="1"'))
    assert "readonly-unsaved" not in both()
    extra = write(proj, "x_mod/wizard/extra.py", "x = 1\n")                   # a file came and went
    both()
    os.remove(extra)
    open(line, "w").write(LINE)
    open(view, "w").write(VIEW)
    assert both() == first
print("ok")

# verify called again with nothing changed: the last answer at once, said to be one; any edit in the checked files'
# modules or in a project module they depend on, or another key (checks, card, base), checks again
import contextlib  # noqa: E402
import io  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
from odoo_agent import disk_cache, verify_cache  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    m, dep = os.path.join(d, "shop_x"), os.path.join(d, "shop_base")
    for p, text in ((os.path.join(m, "__manifest__.py"), "{'depends': ['shop_base']}"),
                    (os.path.join(m, "models.py"), "x = 1\n"), (os.path.join(dep, "__manifest__.py"), "{}"),
                    (os.path.join(dep, "models.py"), "y = 1\n")):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(text)
    paths = [os.path.join(m, "models.py")]

    def verify(key="k1"):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run = verify_cache.Run(key, paths)
            if run.seen:
                print(run.seen)
                return out.getvalue(), run.rc
            print("shop_x/models.py:1: ERROR [x] bad")
            return out.getvalue(), run.done(1)
    with mock.patch.object(disk_cache, "BASE", os.path.join(d, "cache")):
        first = verify()
        assert first == ("shop_x/models.py:1: ERROR [x] bad\n", 1), first
        text, rc = verify()
        assert text.startswith("verify: nothing changed since the run at ") and "ERROR [x] bad" in text and rc == 1, text
        assert verify("k2") == first, "another key (checks, card, diff base) checks again"
        assert verify("k2")[0].startswith("verify: nothing changed")
        time.sleep(0.01)
        open(os.path.join(dep, "models.py"), "w").write("y = 2\n")            # the module it depends on
        assert verify("k2") == first
        open(os.path.join(m, "models.py"), "w").write("x = 2\n")              # the file itself
        assert verify("k2") == first
        with mock.patch.dict(os.environ, ODOO_AGENT_NO_VERIFY_CACHE="1"):
            assert verify("k2") == first
print("ok: verify answers a repeat at once")
