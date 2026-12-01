"""Run: python3 tests/test_version_mistakes.py
The mistakes that fired in most 19 / 20 sessions are version facts, said only on the
versions where they are true (each read from the source its check reads): a search= method gets 'in', odoo.http is
not loaded by `import odoo`, res.groups has user_ids / privilege_id, OWL 3 templates need this.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import version_facts  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


with tempfile.TemporaryDirectory() as tmp:
    new, old = os.path.join(tmp, "new"), os.path.join(tmp, "old")
    write(new, "odoo/orm/fields.py", "# '=' and '!=' are transformed to ``'in'`` and ``'not in'``\n")
    write(new, "odoo/addons/base/models/res_groups.py", "class G:\n    user_ids = fields.Many2many()\n"
          "    privilege_id = fields.Many2one('res.groups.privilege')\n")
    write(new, "odoo/release.py", "version_info = (19, 0, 0, 'final', 0, '')\n")
    write(old, "odoo/__init__.py", "from . import http\n")
    write(old, "odoo/addons/base/models/res_users.py", "class G:\n    users = fields.Many2many()\n")
    write(old, "odoo/release.py", "version_info = (18, 0, 0, 'final', 0, '')\n")
    fn = "\n".join(version_facts.facts(new))
    fo = "\n".join(version_facts.facts(old))
    for line in ("search= methods get 'in'", "from odoo import http", "res.groups: user_ids"):
        assert line in fn and line not in fo, (line, fn, fo)
# `odoo-agent facts` / odoo_facts: this version's section of versions.md only, never cut
from odoo_agent import cli, mcp_server  # noqa: E402
import contextlib, io  # noqa: E401,E402
src = os.path.expanduser("~/workspace/odoo19")
if os.path.isdir(os.path.join(src, "odoo")):
    here = os.getcwd()
    os.chdir(src)
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.facts_command()
        out = buf.getvalue()
    finally:
        os.chdir(here)
    assert out.startswith("Odoo 19") and "res.groups.category_id" in out and "List views are STILL `<tree>` in 17" not in out, out
assert mcp_server.cap("x\n" * 4000, "odoo_facts") == "x\n" * 4000

# the 20 changes Gemini builds wrote the old way (Binary bytes, t-esc, partner / stock.move fields): said only where the
# source has them
with tempfile.TemporaryDirectory() as tmp:
    new, old = os.path.join(tmp, "n20"), os.path.join(tmp, "o18")
    write(new, "odoo/tools/binary.py", "class BinaryValue:\n    pass\n\n\nclass BinaryBytes(BinaryValue):\n    pass\n")
    write(new, "odoo/addons/base/models/ir_qweb.py", "def _compile_directive_out(self):\n    pass\n")
    write(new, "odoo/addons/base/models/res_partner.py", "class P:\n    phone = fields.Char()\n")
    write(new, "addons/stock/models/stock_move.py", "class M:\n    uom_id = fields.Many2one('uom.uom')\n")
    write(new, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(new, "odoo-bin", "")
    write(old, "odoo/addons/base/models/ir_qweb.py", "def _compile_directive_esc(self):\n    pass\n")
    write(old, "odoo/addons/base/models/res_partner.py", "class P:\n    mobile = fields.Char()\n    company_type = fields.Selection()\n")
    write(old, "addons/stock/models/stock_move.py", "class M:\n    name = fields.Char()\n    product_uom = fields.Many2one('uom.uom')\n")
    write(old, "odoo/release.py", "version_info = (18, 0, 0, 'final', 0, '')\n")
    fn, fo = "\n".join(version_facts.facts(new)), "\n".join(version_facts.facts(old))
    for line in ("BinaryBytes(data)", "QWeb: t-out", "res.partner: no mobile / company_type", "stock.move: no name"):
        assert line in fn and line not in fo, (line, fn, fo)
print("ok")

# cron-unbatched on 19+: say how core's tests run a job that calls _commit_progress (patch it), else the agent wraps
# the call in `if not test_enable` in the module (a build did); none on 18 (no _commit_progress there)
from types import SimpleNamespace as _NS  # noqa: E402
from odoo_agent.verify_review import _progress_test_hint  # noqa: E402
if os.path.isdir(os.path.expanduser("~/workspace/odoo20/odoo")):
    _h = _progress_test_hint(_NS(src=os.path.expanduser("~/workspace/odoo20")), 20)
    assert "patch it as core does (addons/" in _h and "_commit_progress" in _h and "no test switch" in _h, _h
assert _progress_test_hint(_NS(src=os.path.expanduser("~/workspace/odoo18")), 18) == ""
print("ok")
