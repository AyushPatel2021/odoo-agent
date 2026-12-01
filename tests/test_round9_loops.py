"""Run: python3 tests/test_round9_loops.py
self-in-loop with the module's own files: a method only reached from one-record buttons / single callers in other
files, and a non-stored compute shown only in form views, stay quiet; list header buttons, server actions, JS calls,
list views, stored computes and code reads keep firing.
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import verify_loops  # noqa: E402
from odoo_agent.verify_loops import check_loops  # noqa: E402

TMP = tempfile.mkdtemp()


def module(files):
    """a fresh module folder holding files {relative path: text}; returns (moddir, path of models/m.py)."""
    verify_loops._FACTS.clear()
    d = tempfile.mkdtemp(dir=TMP)
    files = dict({"__manifest__.py": "{'name': 'm'}\n"}, **files)
    for rel, text in files.items():
        p = os.path.join(d, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
    return d, os.path.join(d, "models", "m.py")


def fires(files, with_module=True):
    d, path = module(files)
    src = files["models/m.py"]
    lines = src.split("\n")
    kw = {"moddir": d, "path": path} if with_module else {}
    return [f[0] for f in check_loops(lines, set(range(1, len(lines) + 1)), ast.parse(src), **kw)
            if f[2] == "self-in-loop"]


# ── public method reached only from a form button (repair.py action_create_sale_order) ──
BUTTON = """class R(models.Model):
    _name = 'r'

    def action_make(self):
        for rec in self:
            rec.x = self.partner_id
"""
FORM = """<odoo><record id="r_form" model="ir.ui.view"><field name="model">r</field><field name="arch" type="xml">
<form><header><button name="action_make" type="object" string="Make"/></header><sheet/></form>
</field></record></odoo>
"""
LIST_HEADER = FORM.replace("<form><header>", "<list><header>").replace("</header><sheet/></form>", "</header></list>")
ACTION = FORM + """<odoo><record id="sa" model="ir.actions.server"><field name="code">records.action_make()</field>
</record></odoo>"""
assert fires({"models/m.py": BUTTON, "views/v.xml": FORM}) == [], "form button only: one record"
assert fires({"models/m.py": BUTTON, "views/v.xml": FORM.replace("<form><header>", "<form><header><list/>")}) == []
assert fires({"models/m.py": BUTTON, "views/v.xml": LIST_HEADER}) == [6], "a list header button runs on the selection"
assert fires({"models/m.py": BUTTON, "views/v.xml": FORM, "views/a.xml": ACTION.split("</odoo>", 1)[1]}) == [6], \
    "a server action hands every selected record"
assert fires({"models/m.py": BUTTON, "views/v.xml": FORM, "static/src/x.js": "orm.call('r', 'action_make', [ids])"}) \
    == [6], "a JS orm.call can pass several ids"
assert fires({"models/m.py": BUTTON}) == [6], "no button, no caller: an RPC entry point, unknown"
assert fires({"models/m.py": BUTTON, "views/v.xml": FORM}, with_module=False) == [6], "without the module: unknown"
over = BUTTON.replace("rec.x = self.partner_id", "rec.x = self.partner_id\n        return super().action_make()")
assert fires({"models/m.py": over, "views/v.xml": FORM}) == [6], "an override: callers live in other modules"
called = {"models/m.py": BUTTON, "views/v.xml": FORM,
          "models/o.py": "class O(models.Model):\n    _inherit = 'o'\n\n    def go(self):\n        self.r_ids.action_make()\n"}
assert fires(called) == [6], "another file calls it on a whole recordset"
print("ok: buttons")

# ── callers in the module's other files (sale_purchase_inter_company_rules: called per order in a loop) ──
PRIV = BUTTON.replace("action_make", "_make")
LOOP = """class O(models.Model):
    _inherit = 'o'

    def go(self):
        todo = self.browse(self._ids_to_do())
        for order in todo:
            order.with_company(1)._make()
"""
assert fires({"models/m.py": PRIV, "models/o.py": LOOP}) == [], "the only caller passes one record (loop variable)"
assert fires({"models/m.py": PRIV, "models/o.py": LOOP.replace("todo = self.browse(", "todo = self._groups(")}) \
    == [6], "a name bound to a method result may hold a list of recordsets"
assert fires({"models/m.py": PRIV, "models/o.py": LOOP.replace("order.with_company(1)._make()", "todo._make()")}) \
    == [6], "called on the whole recordset"
assert fires({"models/m.py": PRIV, "models/o.py": LOOP.replace("order.with_company(1)._make()", "todo[:1]._make()")}) \
    == []
cron = '<odoo><record id="c" model="ir.cron"><field name="code">model.search([])._make()</field></record></odoo>'
assert fires({"models/m.py": PRIV, "models/o.py": LOOP, "data/cron.xml": cron}) == [6], "a cron runs on a search"
print("ok: callers in other files")

# ── non-stored compute shown only in a form (base ir_actions.py _compute_webhook_sample_payload) ──
COMP = """class S(models.Model):
    _name = 's'
    payload = fields.Text(compute='_compute_payload', help='x')

    def _compute_payload(self):
        for rec in self:
            rec.payload = self.model_id.name
"""
SFORM = """<odoo><record id="s_form" model="ir.ui.view"><field name="model">s</field><field name="arch" type="xml">
<form><sheet><group><t groups="base.group_user"><field name="payload"/></t></group></sheet></form>
</field></record></odoo>
"""
SLIST = SFORM.replace("<form><sheet><group>", "<list>").replace("</group></sheet></form>", "</list>")
INHERIT = """<odoo><record id="move_form" model="ir.ui.view"><field name="model">s</field>
<field name="inherit_id" ref="account.view_move_form"/><field name="arch" type="xml">
<xpath expr="//sheet" position="before"><div class="alert alert-info" role="alert" invisible="not payload">
<field name="payload"/></div></xpath></field></record></odoo>
"""
assert fires({"models/m.py": COMP, "views/v.xml": SFORM}) == [], "form only: the client reads one record"
assert fires({"models/m.py": COMP, "views/v.xml": INHERIT}) == [], "inherited form (view_move_form)"
assert fires({"models/m.py": COMP, "views/v.xml": SFORM + SLIST.replace("s_form", "s_list")}) == [7], \
    "a list view reads the field for every row"
assert fires({"models/m.py": COMP, "views/v.xml": INHERIT.replace("view_move_form", "view_move_tree")}) == [7]
assert fires({"models/m.py": COMP.replace("help='x'", "help='x', store=True"), "views/v.xml": SFORM}) == [7], \
    "stored: computed for every record a write or create touches"
read = "class T(models.Model):\n    _inherit = 's'\n\n    def f(self):\n        return [r.payload for r in self]\n"
assert fires({"models/m.py": COMP, "views/v.xml": SFORM, "models/t.py": read}) == [7], "code reads it over many"
report = '<odoo><template id="r"><t t-foreach="docs" t-as="o"><span t-esc="o.payload"/></t></template></odoo>'
assert fires({"models/m.py": COMP, "views/v.xml": SFORM, "report/r.xml": report}) == [7], "a report prints many"
byhand = "class T(models.Model):\n    _inherit = 's'\n\n    def f(self):\n        self.search([])._compute_payload()\n"
assert fires({"models/m.py": COMP, "views/v.xml": SFORM, "models/t.py": byhand}) == [7], "the compute called by hand"
print("ok: form-only computes")

shutil.rmtree(TMP, ignore_errors=True)
