"""Run: python3 tests/test_verify.py
Checks the cross-file checks and --patch on a fake Odoo 18 checkout.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent")


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (18, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/base/models/p.py", "from odoo import models, fields\nclass P(models.Model):\n    _name = 'res.partner'\n"
                                         "    name = fields.Char(help='n')\n")
    write(src, "addons/sale/__manifest__.py", "{'name': 'sale', 'depends': ['base']}")
    write(src, "addons/sale/models/o.py", "from odoo import models, fields\nclass O(models.Model):\n    _name = 'shop.order'\n"
                                         "    name = fields.Char(help='n')\n    line_ids = fields.One2many('shop.line', 'order_id', help='l')\n"
                                         "class L(models.Model):\n    _name = 'shop.line'\n    order_id = fields.Many2one('shop.order', help='o')\n"
                                         "    qty = fields.Float(help='q')\n")
    write(src, "addons/sale/views/v.xml", '<odoo><record id="order_form" model="ir.ui.view"><field name="model">shop.order</field>'
                                         '<field name="arch" type="xml"><form><field name="name"/></form></field></record></odoo>\n')
    write(src, "addons/extra/__manifest__.py", "{'name': 'extra', 'depends': ['sale']}")
    write(src, "addons/extra/models/x.py", "from odoo import models, fields\nclass O(models.Model):\n    _inherit = 'shop.order'\n"
                                          "    extra_note = fields.Char(help='e')\n")
    proj = os.path.join(src, "project_18", "repo")
    m = os.path.join(proj, "my_mod")
    write(proj, "my_mod/__manifest__.py", "{'name': 'm', 'depends': ['sale'], 'data': ['views/order.xml']}\n")
    write(proj, "my_mod/__init__.py", "from . import models\n")
    write(proj, "my_mod/models/__init__.py", "from . import order\n")
    write(proj, "my_mod/models/order.py", "from odoo import models, fields\nclass O(models.Model):\n    _inherit = 'shop.order'\n"
                                         "    my_flag = fields.Boolean(help='f')\n")
    write(proj, "my_mod/views/order.xml", "<odoo>\n</odoo>\n")
    for c in (["init", "-q"], ["add", "."], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"]):
        subprocess.run(["git", *c], cwd=proj, check=True)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))

    def verify(*args):
        r = subprocess.run([sys.executable, TOOL, "verify", *args], cwd=proj, env=env, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    # bad: a view with a field that does not exist, one from a module not in depends, a sub-view field on the comodel
    write(proj, "my_mod/views/order.xml", """<odoo>
<record id="order_form_inherit" model="ir.ui.view">
    <field name="inherit_id" ref="sale.order_form"/>
    <field name="arch" type="xml">
        <field name="name" position="after">
            <field name="my_flag"/>
            <field name="nope_field"/>
            <field name="extra_note"/>
            <field name="line_ids"><list><field name="qty"/><field name="bad_line_field"/></list></field>
        </field>
    </field>
</record>
<record id="x" model="ir.ui.view"><field name="inherit_id" ref="extra.something"/><field name="arch" type="xml"><data/></field></record>
</odoo>
""")
    write(proj, "my_mod/models/helper.py", "from odoo import models, fields\nclass H(models.Model):\n    _name = 'my.helper'\n"
                                          "    name = fields.Char(help='n')\n")
    write(proj, "my_mod/views/extra.xml", "<odoo>\n<record id=\"extra_param\" model=\"ir.config_parameter\"><field name=\"key\">x.y</field><field name=\"value\">1</field></record>\n</odoo>\n")
    write(proj, "my_mod/models/order.py", "from odoo import api, models, fields\nclass O(models.Model):\n    _inherit = 'shop.order'\n"
                                         "    my_flag = fields.Boolean(help='f')\n"
                                         "    name = fields.Char(copy=False)\n"                     # override: keeps its help
                                         "    first_qty = fields.Float(related='line_ids.qty')\n"
                                         "    bad_rel = fields.Float(related='line_ids.nope')\n"
                                         "    note2 = fields.Char(related='extra_note')\n"
                                         "    total = fields.Float(compute='_c', help='t')\n"
                                         "    @api.depends('line_ids.qty', 'line_ids.ghost')\n    def _c(self):\n        pass\n")
    code, out = verify()
    for needle in ("[view-field] field 'nope_field' does not exist on shop.order",
                   "[view-field] field 'bad_line_field' does not exist on shop.line",          # followed the comodel
                   "[depends] shop.order.extra_note comes from extra",
                   "[depends] refers to extra.*",
                   "helper.py:1: ERROR [not-imported] this file is not imported in models/__init__.py",
                   "[access] new model 'my.helper' has no row",
                   "extra.xml:1: WARN [not-in-manifest] views/extra.xml",
                   "[related] related path 'line_ids.nope': shop.line has no field 'nope'",
                   "[depends] related path 'extra_note': shop.order.extra_note comes from extra",
                   "[depends] depends path 'line_ids.ghost': shop.line has no field 'ghost'"):
        assert needle in out, f"missing {needle!r}\n{out}"
    for wrong in ("'my_flag' does not exist", "'qty' does not exist", "new field 'name' has no help", "'line_ids.qty'"):
        assert wrong not in out, f"false positive {wrong!r}\n{out}"
    assert code == 1

    # --patch: a markdown answer is judged without touching the repo; fields the patch itself adds count
    subprocess.run(["git", "checkout", "-q", "."], cwd=proj, check=True)
    subprocess.run(["git", "clean", "-qfd"], cwd=proj, check=True)
    answer = os.path.join(src, "answer.md")
    open(answer, "w").write("""Here is the fix.

```diff
--- a/my_mod/models/order.py
+++ b/my_mod/models/order.py
@@ -2,3 +2,4 @@
 class O(models.Model):
     _inherit = 'shop.order'
     my_flag = fields.Boolean(help='f')
+    my_date = fields.Date(help='d')
--- a/my_mod/views/order.xml
+++ b/my_mod/views/order.xml
@@ -1,2 +1,9 @@
 <odoo>
+<record id="order_form_inherit" model="ir.ui.view">
+    <field name="inherit_id" ref="sale.order_form"/>
+    <field name="arch" type="xml">
+        <field name="name" position="after"><field name="my_date"/><field name="ghost"/></field>
+    </field>
+</record>
 </odoo>
```
""")
    before = open(os.path.join(m, "views", "order.xml")).read()
    code, out = verify("--patch", answer)
    assert "[view-field] field 'ghost' does not exist on shop.order" in out and "'my_date' does not exist" not in out, out
    assert open(os.path.join(m, "views", "order.xml")).read() == before, "the repo was modified"
    assert code == 1
    # the same through the native tool (MCP): output captured, not leaked onto the JSON channel
    import json
    diff = open(answer).read().split("```diff\n")[1].split("```")[0]
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "odoo_verify", "arguments": {"diff": diff}}}]
    r = subprocess.run([sys.executable, TOOL, "mcp"], cwd=proj, env=env, capture_output=True, text=True,
                       input="".join(json.dumps(x) + "\n" for x in msgs))
    reply = json.loads(r.stdout.strip().splitlines()[-1])
    assert len(r.stdout.strip().splitlines()) == 1, r.stdout                     # nothing but the reply
    assert "'ghost' does not exist" in reply["result"]["content"][0]["text"] and not reply["result"]["isError"], reply   # findings are the answer
    # render: the base kanban + the project view that adds a tag list;  senders: the project cron (superuser) + send_mail
    write(src, "addons/sale/views/k.xml", '<odoo><record id="order_kanban" model="ir.ui.view"><field name="model">shop.order'
                                         '</field><field name="arch" type="xml"><kanban><field name="name"/></kanban></field>'
                                         '</record></odoo>\n')
    write(proj, "my_mod/views/order.xml", '<odoo><record id="kanban_x" model="ir.ui.view"><field name="model">shop.order</field>'
                                         '<field name="inherit_id" ref="sale.order_kanban"/><field name="arch" type="xml">'
                                         '<field name="name" position="after"><field name="line_ids" widget="many2many_tags"/>'
                                         '</field></field></record>\n<record id="cron_x" model="ir.cron"><field name="name">x'
                                         '</field><field name="model_id" ref="model_shop_order"/><field name="code">'
                                         'model._cron_x()</field></record></odoo>\n')
    write(proj, "my_mod/models/order.py", "from odoo import models, fields\nclass O(models.Model):\n    _inherit = 'shop.order'\n"
                                         "    my_flag = fields.Boolean(help='f')\n    def _cron_x(self):\n"
                                         "        self.env.ref('x.t').send_mail(self.id)\n")
    run = lambda *a: (lambda r: r.stdout + r.stderr)(subprocess.run([sys.executable, TOOL, *a], cwd=proj, env=env, capture_output=True, text=True))
    out = run("render", "shop.order", "kanban", "--rebuild")              # a core file changed: core is rechecked lazily
    assert "sale.order_kanban" in out and "my_mod.kanban_x" in out and "<- PROJECT" in out, out
    assert "line_ids (widget many2many_tags) = a list of shop.line records" in out, out
    out = run("senders", "shop.order")
    assert "my_mod.cron_x" in out and "runs as base.user_root" in out and "NO author_id" in out, out

# Odoo 20's security/ir.access.csv names the model by its dotted name: that is a row, not a missing one
sys.path.insert(0, os.path.join(os.path.dirname(TOOL), ".."))
from odoo_agent.verify import _new_model_access  # noqa: E402
with tempfile.TemporaryDirectory() as m:
    code = ["from odoo import models", "class C(models.Model):", "    _name = 'x.call'", "    x = fields.Char()"]
    write(m, "security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\na,a,x.call,base.group_user,r,\n")
    assert _new_model_access(code, {3}, m, {}) == [], _new_model_access(code, {3}, m, {})
    write(m, "security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\na,a,x.callx,base.group_user,r,\n")
    assert _new_model_access(code, {3}, m, {}), "a row for another model must not count"
print("ok")

# a diff with wrong @@ counts is checked (counts corrected) but said: git apply rejects it as written
import tempfile as _tfp  # noqa: E402
from odoo_agent.check_patch import patched as _patched  # noqa: E402
with _tfp.TemporaryDirectory() as _d:
    open(os.path.join(_d, "a.py"), "w").write("x = 1\ny = 2\nz = 3\n")
    _good = "--- a.py\n+++ a.py\n@@ -1,3 +1,3 @@\n x = 1\n-y = 2\n+y = 5\n z = 3\n"
    _bad = _good.replace("@@ -1,3 +1,3 @@", "@@ -1,7 +1,9 @@")
    for _diff, _want in ((_good, False), (_bad, True)):
        _pf = os.path.join(_d, "p.diff")
        open(_pf, "w").write(_diff)
        _probs = _patched(_pf, _d)[2]
        assert any("line counts" in p for p in _probs) == _want, (_diff, _probs)
print("ok: wrong hunk counts are said")
