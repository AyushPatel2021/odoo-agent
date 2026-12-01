"""Run: python3 tests/test_old_syntax.py
Checks that Odoo's own upgrade scripts find an old <tree> and _sql_constraints on each checkout that ships them, without
importing the server.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_upgrade as vu  # noqa: E402

PY = os.path.expanduser("~/python3_venv/bin/python")
FILES = {
    "__manifest__.py": "{'name': 'x old', 'depends': ['base'], 'data': ['views/v.xml']}",
    "__init__.py": "from . import models\n",
    "models/__init__.py": "from . import m, doc\n",
    # the tree-to-list script also rewrites prose ("tree view" -> "list view"): a docstring or a comment
    # is not old syntax (it gave an ERROR on 18+; core 20 stock/tests/test_proc_rule.py:720, mail activity_model_selector.js:14)
    "models/doc.py": ('from odoo import models\n\n\nclass XDoc(models.Model):\n    _inherit = "res.partner"\n\n'
                      '    def f(self):\n        """Shown in the tree view of partners."""\n'
                      '        # the tree view lists them\n        return 1  # a tree view note\n'),
    "models/m.py": ("from odoo import fields, models\n\n\nclass XOld(models.Model):\n    _name = 'x.old'\n"
                    "    _description = 'x'\n    name = fields.Char()\n"
                    "    _sql_constraints = [('name_uniq', 'unique(name)', 'Name must be unique')]\n"),
    "views/v.xml": ('<odoo>\n    <record id="v_tree" model="ir.ui.view">\n        <field name="name">x</field>\n'
                    '        <field name="model">x.old</field>\n'
                    '        <!-- the tree view of x -->\n'
                    '        <field name="arch" type="xml"><tree><field name="name"/></tree></field>\n'
                    '    </record>\n</odoo>\n'),
}
WANT = {18: {("v.xml", "17.5-01-tree-to-list.py")},
        19: {("v.xml", "17.5-01-tree-to-list.py"), ("m.py", "18.1-00-sql-constraint.py")},
        20: {("v.xml", "17.5-01-tree-to-list.py"), ("m.py", "18.1-00-sql-constraint.py")}}
if not os.path.exists(PY):
    print("skip: no Odoo python")
    sys.exit(0)
with tempfile.TemporaryDirectory() as d:
    mod = os.path.join(d, "x_old")
    for rel, text in FILES.items():
        os.makedirs(os.path.dirname(os.path.join(mod, rel)), exist_ok=True)
        open(os.path.join(mod, rel), "w").write(text)
    for v, want in WANT.items():
        src = os.path.expanduser(f"~/workspace/odoo{v}")
        if not os.path.isdir(os.path.join(src, "odoo", "upgrade_code")):
            continue
        t = time.time()
        found = vu.upgrade_findings(src, mod, PY)
        got = {(os.path.basename(p), script) for p, _ln, script, _new in found}
        assert got == want, (v, got)
        assert [ln for p, ln, s, _n in found if p.endswith("v.xml")] == [6], found     # the <tree> line, not the comment
        assert time.time() - t < 3, (v, time.time() - t)    # 3.5 s each before the standalone runner
        # the suggested new form is whole: one line with both tags came out as '<tree>...</list>'
        from types import SimpleNamespace
        msg = next(m for _l, _s, r, m, *_p in vu.check_old_syntax(SimpleNamespace(src=src), mod) if "tree-to-list" in m)
        assert '<list><field name="name"/></list>' in msg and "<tree>" not in msg.split("new form")[1], msg
        # with the new form given, nothing sends the agent to run the script ("run on a copy: <script>" did)
        assert "no need to run the script" in msg and "run on a copy" not in msg, msg
print("ok")

# a block the script only re-formats (quotes, attribute order, '/>' spacing) is no old syntax: the "new form" shown
# was the line already in the file
from odoo_agent.verify_upgrade import _norm  # noqa: E402
assert _norm(["<button name='a' icon=\"article\" class='oe_stat_button'/>"]) == \
    _norm(['<button class="oe_stat_button"  name="a" icon="article" />'])
assert _norm(['<i class="fa fa-user"/>']) != _norm(['<i class="oi" data-icon="person"/>'])
print("ok: re-format only")
