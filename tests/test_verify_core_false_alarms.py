"""Run: python3 tests/test_verify_core_false_alarms.py
Rules that fired falsely on Odoo's own 18 / 19 / 20 modules (core sweep): each stays quiet on the core shape and still
fires on the user's real mistake (fake Odoo 19 checkout, its addons tracked by git like a real one).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ["ODOO_AGENT_SHARED_CACHE"] = os.environ["ODOO_AGENT_CACHE"]   # a throwaway checkout: its own index
from odoo_agent import verify  # noqa: E402

CHECK = os.path.join(HERE, "..", "bin", "odoo-check")


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def cross(path, rule):
    lines = open(path).read().split("\n")
    return [f for f in verify.cross(path, lines, set(range(1, len(lines) + 1))) if f[2] == rule]


def odoo_check(path):
    r = subprocess.run([sys.executable, CHECK, path], cwd=os.path.dirname(path), capture_output=True, text=True)
    return r.stdout + r.stderr


BASE = """from odoo import fields, models


class Partner(models.Model):
    _name = 'res.partner'
    name = fields.Char()


class Action(models.Model):
    _name = 'ir.actions.server'
    name = fields.Char()
    state = fields.Selection([('code', 'Code')])
    model_id = fields.Many2one('ir.model')


class Cron(models.Model):
    _name = 'ir.cron'
    ir_actions_server_id = fields.Many2one('ir.actions.server', delegate=True, required=True)
    user_id = fields.Many2one('res.partner')
"""
SHOP = """from odoo import fields, models


class Line(models.Model):
    _name = 'shop.line'
    _check = models.Constraint('CHECK(display_type IS NULL OR (product_id IS NULL))', 'm')
    display_type = fields.Char()
    product_id = fields.Many2one('res.partner')
"""
CRON_VIEW = """<odoo>
<record id="cron_form" model="ir.ui.view">
    <field name="model">ir.cron</field>
    <field name="arch" type="xml">
        <form>
            <button name="x" invisible="state != 'code'"/>
            <field name="model_id"/>
            <field name="nope"/>
            <field name="user_id" position="attributes">
                <field name="column_invisible">1</field>
                <attribute name="invisible">1</attribute>
            </field>
        </form>
    </field>
</record>
</odoo>
"""
NULL_PY = """from odoo import models


class L(models.Model):
    _inherit = 'shop.line'

    def plain(self):
        for line in self:
            a = line.product_id.name
            b = line.product_id == self.env.user.partner_id
            c = line.product_id or False

    def guarded(self):
        for line in self:
            if not line.product_id:
                continue
            line.product_id.action_x()

    def section(self):
        for line in self:
            if line.display_type:
                continue
            line.product_id.action_x()

    def safe(self):
        for line in self:
            line.product_id.with_context(a=1)

    def bad(self):
        for line in self:
            line.product_id.action_x()
"""

with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (19, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "odoo/addons/base/models/m.py", BASE)
    write(src, "odoo/addons/base/views/ir_cron_views.xml", CRON_VIEW)
    write(src, "addons/shop/__manifest__.py", "{'name': 'shop', 'depends': ['base'], 'data': ['views/v.xml'], "
                                             "'demo': ['demo/shop_demo.xml']}")
    write(src, "addons/shop/__init__.py", "from . import models\n")
    write(src, "addons/shop/models/__init__.py", "from . import line\n")
    write(src, "addons/shop/models/line.py", SHOP)
    write(src, "addons/shop/demo/shop_demo.xml", '<odoo><record id="demo_line" model="shop.line"/></odoo>\n')
    write(src, "addons/shop/views/v.xml", "<odoo/>\n")
    # core shapes of the not-imported / not-in-manifest rules
    write(src, "addons/shop/_vendor/lib_a/helpers.py", "def f():\n    pass\n")
    write(src, "addons/shop/iot_handlers/drivers/printer_driver_L.py", "class Driver:\n    pass\n")
    write(src, "addons/shop/models/ir_binary.py", "# Part of Odoo.\n")
    write(src, "addons/shop/controllers/__init__.py", "from . import main\n")
    write(src, "addons/shop/controllers/main.py", "from odoo import http\n\n\nclass C(http.Controller):\n    pass\n")
    write(src, "addons/shop_extra/__manifest__.py", "{'name': 'shop_extra', 'depends': ['shop']}")
    write(src, "addons/shop_extra/__init__.py", "from . import models\n")
    write(src, "addons/shop_extra/models/__init__.py", "from . import x\n")
    write(src, "addons/shop_extra/models/x.py", "from odoo.addons.shop.controllers.main import C\n")
    write(src, "addons/shop/models/scenario.py", "def load(env):\n    convert_file(env, 'shop', 'data/scenarios/s.xml')\n"
                                                "    file_open(f'shop/test_files/{name}')\n")
    write(src, "addons/shop/data/scenarios/s.xml", "<odoo/>\n")
    write(src, "addons/shop/test_files/statement.csv", "a,b\n")
    write(src, "addons/shop/data/template/account.tax-xx.csv", "id\n")
    write(src, "addons/shop/populate/bench.xml", "<odoo/>\n")
    write(src, "addons/shop/tests/test_demo.py", "class T:\n    def test(self):\n        self.env.ref('shop.demo_line')\n")
    for c in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "core"]):
        subprocess.run(["git", *c], cwd=src, check=True)
    os.environ["ODOO_AGENT_CARDS"] = os.path.join(src, "cards")

    proj = os.path.join(src, "custom_project", "repo")
    write(proj, "my_mod/__manifest__.py", "{'name': 'my_mod', 'depends': ['shop'], 'data': []}\n")
    write(proj, "my_mod/__init__.py", "from . import models\n")
    write(proj, "my_mod/models/__init__.py", "from . import l\n")
    write(proj, "my_mod/models/l.py", NULL_PY)
    write(proj, "my_mod/controllers/__init__.py", "from . import main\n")
    write(proj, "my_mod/controllers/main.py", "from odoo import http\n\n\nclass C(http.Controller):\n    pass\n")
    write(proj, "my_mod/lonely.py", "def f():\n    pass\n")
    write(proj, "my_mod/views/stray.xml", "<odoo><record id=\"x\" model=\"ir.ui.view\"/></odoo>\n")
    write(proj, "my_mod/views/empty.xml", "<odoo/>\n")
    write(proj, "my_mod/tests/test_demo.py", "class T:\n    def test(self):\n        self.env.ref('shop.demo_line')\n")
    subprocess.run(["git", "init", "-q"], cwd=proj, check=True)
    shop = os.path.join(src, "addons", "shop")

    # 2 not-imported: vendored code, IoT box drivers, an empty file, a package another module imports by full path
    for rel in ("_vendor/lib_a/helpers.py", "iot_handlers/drivers/printer_driver_L.py", "models/ir_binary.py",
                "controllers/main.py"):
        assert cross(os.path.join(shop, rel), "not-imported") == [], rel
    assert cross(os.path.join(proj, "my_mod/lonely.py"), "not-imported")              # a really unloaded file
    assert cross(os.path.join(proj, "my_mod/controllers/main.py"), "not-imported")    # a package nobody imports
    # a file whose import a commit removed is a leftover (core sweep A0009 account onboarding_onboarding.py): a WARN
    # "dead:", not an ERROR; a file never imported stays an ERROR
    write(src, "addons/shop/models/old.py", "from odoo import models\n\n\nclass O(models.Model):\n    _inherit = 'res.partner'\n")
    write(src, "addons/shop/models/__init__.py", "from . import line\nfrom . import old\n")
    git = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run(git + ["commit", "-qam", "add old"], cwd=src, check=True)
    write(src, "addons/shop/models/__init__.py", "from . import line\n")
    subprocess.run(git + ["commit", "-qam", "drop the old feature"], cwd=src, check=True)
    write(src, "addons/shop/models/never.py", "from odoo import models\n\n\nclass N(models.Model):\n    _inherit = 'res.partner'\n")
    got = cross(os.path.join(shop, "models/old.py"), "not-imported")
    assert [f[1] for f in got] == ["WARN"] and "dead:" in got[0][3] and "drop the old feature" in got[0][3], got
    assert [f[1] for f in cross(os.path.join(shop, "models/never.py"), "not-imported")] == ["ERROR"]
    os.remove(os.path.join(shop, "models/never.py"))
    print("ok: not-imported")

    # 3 not-in-manifest: convert_file / file_open by path, chart templates, populate, demo files
    for rel in ("data/scenarios/s.xml", "test_files/statement.csv", "data/template/account.tax-xx.csv",
                "populate/bench.xml", "demo/shop_demo.xml"):
        assert cross(os.path.join(shop, rel), "not-in-manifest") == [], rel
    assert cross(os.path.join(proj, "my_mod/views/stray.xml"), "not-in-manifest")
    assert cross(os.path.join(proj, "my_mod/views/empty.xml"), "not-in-manifest") == [], "a file with no record misses nothing"
    print("ok: not-in-manifest")

    # 4 view-field: fields delegated through Many2one(delegate=True); a <field> inside position="attributes"
    got = cross(os.path.join(src, "odoo/addons/base/views/ir_cron_views.xml"), "view-field")
    errors = [f for f in got if f[1] == "ERROR"]
    assert len(errors) == 1 and "'nope'" in errors[0][3], got                     # the real missing field still fires
    warns = [f for f in got if f[1] == "WARN"]
    assert len(warns) == 1 and warns[0][0] == 10 and "is ignored" in warns[0][3], got
    print("ok: view-field")

    # 5 null-case: plain reads / == / or of an empty many2one, guarded reads, empty-safe calls: quiet; a call is not
    got = cross(os.path.join(proj, "my_mod/models/l.py"), "null-case")
    lines = NULL_PY.split("\n")
    want = max(i for i, x in enumerate(lines) if x == "            line.product_id.action_x()") + 1
    assert [f[0] for f in got] == [want] and "calls action_x()" in got[0][3], got
    print("ok: null-case")

    # 6 demo-ref: Odoo's own tests run with demo data; the user's do not
    assert cross(os.path.join(shop, "tests/test_demo.py"), "demo-ref") == []
    assert cross(os.path.join(proj, "my_mod/tests/test_demo.py"), "demo-ref")
    print("ok: demo-ref")

    # 1 unknown-model / 7 name_get / 9 required-compute (bin/odoo-check per-line rules)
    p = write(proj, "my_mod/tests/test_x.py", """from odoo import models


def helper(env, user_agent_env, credential_env):
    '''Example: env['ir..config.settings'] in a docstring is text.'''
    env['x_bananas'].create({})
    user_agent_env['base_location']
    credential_env['interactive']
    env['interactive']
    env['typo.model']


class T(models.Model):
    _inherit = 'res.partner'

    def test_props(self):
        def name_get(records):
            return []
        return name_get
""")
    out = odoo_check(p)
    for wrong in ("x_bananas", "base_location", "'interactive'", "ir..config", "[name_get]"):
        assert wrong not in out, (wrong, out)
    assert "model 'typo.model' does not exist" in out, out
    # a model the file checks in the registry first (`if 'google.drive.config' in self.env:`) is optional, not a typo
    p2 = write(proj, "my_mod/models/opt.py", "from odoo import models\n\n\nclass P(models.Model):\n    _inherit = 'res.partner'\n\n"
               "    def f(self):\n        if 'gdrive.config' in self.env:\n            return self.env['gdrive.config'].x()\n"
               "        return self.env['typo2.model']\n")
    out2 = odoo_check(p2)
    assert "gdrive.config" not in out2 and "model 'typo2.model' does not exist" in out2, out2
    p = write(proj, "my_mod/models/old.py", """from odoo import models


class P(models.Model):
    _inherit = 'res.partner'

    def name_get(self):
        return []

    def f(self):
        return self.env['x_bananas'], self.env['sale_order']
""")
    out = odoo_check(p)
    assert "[name_get]" in out and "model 'x_bananas' does not exist" in out and "'sale_order' does not exist" in out, out
    # a model the module builds in a loop (`_name = f'export.{name}'`) exists under every name with that prefix
    write(proj, "my_mod/models/gen.py", "from odoo import models\n\nfor n in ['a']:\n    class M(models.Model):\n"
                                       "        _name = f'export.{n}'\n")
    p = write(proj, "my_mod/models/use.py", "def f(self):\n    return self.env['export.a'], self.env['exports.a']\n")
    out = odoo_check(p)
    assert "'export.a'" not in out and "'exports.a'" in out, out
    REQ = """from odoo import api, fields, models


class R(models.Model):
    _name = 'my.req'
    _description = 'r'

    a = fields.Char(compute='_c', store=True, required=True, help='a')
    b = fields.Char(compute='_c', store=True, required=True, help='b')

    def _c(self):
        pass

    @api.model
    def default_get(self, fields):
        res = super().default_get(fields)
        res['b'] = 'x'
        return res
"""
    p = write(proj, "my_mod/models/req.py", REQ)
    out = odoo_check(p)
    assert "'a' is required, stored and computed" in out and "'b' is required" not in out, out
    print("ok: unknown-model, name_get, required-compute")
print("ok")
