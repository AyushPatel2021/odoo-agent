"""Run: python3 tests/test_error.py
Checks error -> frames -> the empty field on a fake checkout; nothing persists.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent")

with tempfile.TemporaryDirectory() as src:
    files = {"odoo-bin": "", "odoo/release.py": "version_info = (20, 0, 0, 'final', 0, '')\n",
             "odoo/models.py": "class BaseModel:\n    _name = None\n",
             "addons/base/__manifest__.py": "{'name': 'base', 'depends': []}",
             "addons/base/models/cur.py": "from odoo import models\nclass Cur(models.Model):\n    _name = 'res.currency'\n"
                                         "    def compare_amounts(self, a, b):\n        self.ensure_one()\n        return 0\n",
             "addons/shop/__manifest__.py": "{'name': 'shop', 'depends': ['base']}",
             "addons/shop/models/stmt.py": (
                 "from odoo import api, models, fields\nclass Stmt(models.Model):\n    _name = 'shop.stmt'\n"
                 "    journal_id = fields.Many2one('shop.journal', compute='_compute_journal_id', store=True, help='j')\n"
                 "    line_ids = fields.One2many('shop.line', 'stmt_id', help='l')\n"
                 "    @api.depends('line_ids.journal_id')\n    def _compute_journal_id(self):\n        pass\n"
                 "    def _fallback(self):\n        return self.currency_id or self.journal_id.currency_id\n"
                 "    def action_close(self):\n        stmt = self.env['shop.stmt'].create({'journal_id': 1, 'name': 'x'})\n"
                 "        return stmt._compute_is_complete()\n"
                 "    currency_id = fields.Many2one('res.currency', compute='_compute_currency_id', help='c')\n"
                 "    other_currency_id = fields.Many2one('res.currency', help='o')\n"
                 "    done = fields.Boolean(compute='_compute_is_complete', help='d')\n"
                 "    @api.depends('journal_id.currency_id')\n    def _compute_currency_id(self):\n        pass\n"
                 "    @api.depends('journal_id')\n    def _compute_is_complete(self):\n        for s in self:\n"
                 "            s.done = s.currency_id.compare_amounts(1, 1) == 0\n")}
    for rel, body in files.items():
        p = os.path.join(src, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(body)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))
    body = files["addons/shop/models/stmt.py"].split("\n")
    ln = next(i for i, t in enumerate(body, 1) if "s.done = " in t)
    tb = ('Traceback (most recent call last):\n'
          f'  File "/srv/odoo/addons/shop/models/stmt.py", line {ln}, in _compute_is_complete\n'   # another machine's path
          '  File "/srv/odoo/addons/base/models/cur.py", line 5, in compare_amounts\n'
          'ValueError: Expected singleton: res.currency()')
    out = subprocess.run([sys.executable, TOOL, "error", tb], cwd=src, env=env, capture_output=True, text=True).stdout
    for needle in (f"addons/shop/models/stmt.py:{ln}  shop.stmt._compute_is_complete",
                   "got an EMPTY recordset",
                   "shop.stmt.currency_id (computed)",
                   "depends on 'journal_id.currency_id'"):
        assert needle in out, f"missing {needle!r}\n{out}"
    assert "other_currency_id" not in out, out                    # not used on this path
    # from an entry method: the creation site, the value the ORM drops there, and the local guard idiom
    out = subprocess.run([sys.executable, TOOL, "error", "Expected singleton: res.currency()", "shop.stmt.action_close"],
                         cwd=src, env=env, capture_output=True, text=True).stdout
    for needle in ("MOST LIKELY", "currency_id <- journal_id <- line_ids",
                   "journal_id passed here is DROPPED: computed and not editable",
                   "self.currency_id or self.journal_id.currency_id",
                   "reads s.currency_id (computed) but its @api.depends"):
        assert needle in out, f"missing {needle!r}\n{out}"
    # 2+ ids = which line demands one record, not the empty-source advice
    out = subprocess.run([sys.executable, TOOL, "error", "Expected singleton: res.currency(1, 2)", "shop.stmt.action_close"],
                         cwd=src, env=env, capture_output=True, text=True).stdout
    assert "TWO OR MORE" in out and "res.currency.compare_amounts: self.ensure_one()" in out, out
    assert "is its source set at this moment" not in out, out
# a browser error pasted to odoo_error: named as such (its frames are bundles), never "paste the full traceback"
import contextlib as _cl  # noqa: E402
import io as _io  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_error as _ce  # noqa: E402


class _NoIx:
    src, roots = "", []

    def q(self, *a):
        return []


_buf = _io.StringIO()
with _cl.redirect_stdout(_buf):
    assert _ce.js_error(_NoIx(), "OwlError: lifecycle\nCaused by: ReferenceError: FOO_W is not defined\n at x (web.assets_web.min.js:768:101)")
assert "'FOO_W is not defined'" in _buf.getvalue() and "bundled assets" in _buf.getvalue(), _buf.getvalue()
assert not _ce.js_error(_NoIx(), "ValueError: wrong value")
print("ok")
