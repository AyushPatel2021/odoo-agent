"""Run: python3 tests/test_round7_verify.py
Round 7, verify.py rules (depends, null-case, view-field, not-imported, not-in-manifest, access): the shapes Odoo's own
18 / 19 / 20 code uses on purpose stay quiet, the real mistake next to each still fires (fake Odoo 19 checkout).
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


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def cross(path, rule):
    lines = open(path).read().split("\n")
    return [f for f in verify.cross(path, lines, set(range(1, len(lines) + 1))) if f[2] == rule]


def line_of(path, text, nth=1):
    hits = [i + 1 for i, x in enumerate(open(path).read().split("\n")) if text in x]
    return hits[nth - 1]


BASE = """from odoo import fields, models


class Partner(models.Model):
    _name = 'res.partner'
    name = fields.Char()
    tmpl_id = fields.Many2one('product.tmpl')
    extra_ids = fields.Many2many('res.partner')

    def takes_empty(self, qty):
        if not (self and qty):
            return qty
        self.ensure_one()
        return qty

    def env_only(self, a, b):
        digits = self.env['res.partner'].name
        return a == b

    def needs_one(self):
        self.ensure_one()
        return self.name

    def avail(self):
        res = self.tmpl_id.avail()
        return res | self.extra_ids


class Tmpl(models.Model):
    _name = 'product.tmpl'
    name = fields.Char()

    def avail(self):
        if not self:
            return self.env['res.partner']
        self.ensure_one()
        return self.env['res.partner']


class Rule(models.Model):
    _name = 'ir.rule'
    name = fields.Char()


global_ = fields.Boolean(compute='_compute_global')
setattr(Rule, 'global', global_)


class Module(models.Model):
    _name = 'ir.module.module'
    name = fields.Char()
"""
SHOP = """from odoo import fields, models


class Line(models.Model):
    _name = 'shop.line'
    _check = models.Constraint('CHECK(display_type IS NULL OR (product_id IS NULL AND uom_id IS NULL))', 'm')
    display_type = fields.Char()
    product_id = fields.Many2one('res.partner')
    uom_id = fields.Many2one('res.partner')


class Order(models.Model):
    _name = 'shop.order'
    name = fields.Char()
    line_ids = fields.Many2many('shop.line')
"""
Y_MOD = """from odoo import fields, models


class P(models.Model):
    _inherit = 'res.partner'
    y_id = fields.Many2one('res.partner')
    z_flag = fields.Boolean()


class L(models.Model):
    _inherit = 'shop.line'
    y_note = fields.Char()


class O(models.Model):
    _inherit = 'shop.order'
    y_order_note = fields.Char()
"""
Z_OTHER = """from odoo import fields, models


class L(models.Model):
    _inherit = 'shop.line'
    z_flag = fields.Boolean()
"""
DEP_PY = """from odoo import models


class P(models.Model):
    _inherit = 'res.partner'

    def soft_get(self):
        if self._fields.get('y_id'):
            return self.y_id.name

    def soft_env_fields(self):
        has_y = 'y_id' in self.env['res.partner']._fields
        return has_y and self.y_id.name

    def soft_env(self):
        no_y = 'y_id' not in self.env['res.partner']
        return no_y or self.y_id.name

    def soft_fields_get(self):
        if self.env['res.partner'].fields_get(['y_id']):
            return self.y_id.name

    def installed(self):
        if 'y_mod' in self.env['ir.module.module']._installed():
            return self.y_id.name

    def helper_guard(self):
        return self._needs_y() and self.y_id.name

    def _needs_y(self):
        return self.env['ir.module.module']._get('y_mod').state == 'installed'

    def other_model_flag(self):
        if hasattr(self, 'z_flag'):
            return self.y_id.name

    def hooked(self):
        line = self._hook_line()
        if line:
            return self.y_id.name

    def _hook_line(self):
        return False

    def plain(self):
        return self.y_id.name
"""
REFS_PY = """from odoo import models


class P(models.Model):
    _inherit = 'res.partner'

    def export(self):
        return E.value(eval="obj().env.ref('y_mod.thing')")

    def guarded(self):
        if self.env['res.partner'].fields_get(['y_id']):
            return self.env.ref('auto_y.thing')

    def bad(self):
        return self.env.ref('y_mod.thing')
"""
NULL_PY = """from odoo import models


class L(models.Model):
    _inherit = 'shop.line'

    def one(self):
        self.ensure_one()
        return self.product_id.needs_one()

    def alias(self):
        self.ensure_one()
        line = self.with_company(self.env.company)
        return line.product_id.needs_one()

    def callee_empty(self):
        for line in self:
            line.uom_id.takes_empty(1)
            line.uom_id.env_only(1, 2)
            line.uom_id.avail()

    def asserted(self):
        for line in self:
            line.product_id.ensure_one()
            line.product_id.check_access('read')

    def bool_guard(self):
        for line in self:
            x = bool(line.product_id) and line.product_id.needs_one()

    def _with_product(self):
        return self.filtered(lambda l: l.product_id)

    def via_helper(self):
        lines = self.browse(self._with_product().ids)
        for line in lines:
            line.uom_id.needs_one()

    def _without_product(self):
        return self.filtered(lambda l: not l.product_id)

    def via_bad_helper(self):
        lines = self.browse(self._without_product().ids)
        for line in lines:
            line.uom_id.needs_one()

    def bad(self):
        for line in self:
            line.product_id.needs_one()
"""
RULE_VIEW = """<odoo>
<record id="v_rule" model="ir.ui.view">
    <field name="model">ir.rule</field>
    <field name="arch" type="xml">
        <form><field name="global"/><field name="nope"/></form>
    </field>
</record>
</odoo>
"""
VIEWS = """<odoo>
<record id="v_attr" model="ir.ui.view">
    <field name="model">res.partner</field>
    <field name="inherit_id" ref="base.partner_form"/>
    <field name="arch" type="xml">
        <xpath expr="//button[@name='go']" position="attributes">
            <field name="name" invisible="1"/>
            <attribute name="invisible">name</attribute>
        </xpath>
        <xpath expr="//list" position="attributes">
            <field name="default_order">name</field>
        </xpath>
        <div class="bubble" position="attributes">
            <t t-if="record.name.raw_value">
                <attribute name="t-attf-class">bg-info</attribute>
            </t>
        </div>
    </field>
</record>
<record id="v_order" model="ir.ui.view">
    <field name="model">shop.order</field>
    <field name="inherit_id" ref="shop.order_form"/>
    <field name="arch" type="xml">
        <field name="display_type" position="after">
            <field name="product_id"/>
        </field>
        <xpath expr="//list/field[@name='display_type']" position="after">
            <field name="y_order_note"/>
        </xpath>
        <field name="name" position="after">
            <field name="y_order_note"/>
        </field>
    </field>
</record>
</odoo>
"""

with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (19, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "odoo/addons/base/models/m.py", BASE)
    write(src, "odoo/addons/base/report/odt_header.xml", '<?xml version="1.0"?>\n<office:document-styles>'
                                                         '<x/></office:document-styles>\n')
    write(src, "odoo/addons/base/views/rule.xml", RULE_VIEW)
    write(src, "addons/shop/__manifest__.py", "{'name': 'shop', 'depends': ['base']}")
    write(src, "addons/shop/__init__.py", "from . import models\n")
    write(src, "addons/shop/models/__init__.py", "from . import line\n")
    write(src, "addons/shop/models/line.py", SHOP)
    write(src, "addons/shop/tools/helper.py", "def object_of(x):\n    return x\n")
    write(src, "addons/shop/tools/lonely.py", "def g(x):\n    return x\n")
    write(src, "addons/shop_mid/__manifest__.py", "{'name': 'shop_mid', 'depends': ['shop']}")
    write(src, "addons/shop_far/__manifest__.py", "{'name': 'shop_far', 'depends': ['shop_mid']}")
    write(src, "addons/shop_far/__init__.py", "from . import main\n")
    write(src, "addons/shop_far/main.py", "from ...shop.tools.helper import object_of\n")
    write(src, "addons/y_mod/__manifest__.py", "{'name': 'y_mod', 'depends': ['shop']}")
    write(src, "addons/y_mod/models/m.py", Y_MOD)
    write(src, "addons/z_other/__manifest__.py", "{'name': 'z_other', 'depends': ['shop']}")
    write(src, "addons/z_other/models/m.py", Z_OTHER)
    write(src, "addons/auto_y/__manifest__.py", "{'name': 'auto_y', 'depends': ['shop', 'y_mod'], 'auto_install': True}")
    write(src, "addons/auto_y/data/d.xml", '<odoo><record id="thing" model="res.partner"/></odoo>\n')
    write(src, "addons/y_mod/data/d.xml", '<odoo><record id="thing" model="res.partner"/></odoo>\n')
    write(src, "addons/test_own/__manifest__.py", "{'name': 'test_own', 'depends': ['base']}")
    write(src, "addons/test_own/models.py", "from odoo import fields, models\n\n\nclass P(models.Model):\n"
          "    _inherit = 'res.partner'\n    y_id = fields.Many2one('res.partner')\n\n    def f(self):\n"
          "        for p in self:\n            p.name = p.y_id.name\n")
    for c in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "core"]):
        subprocess.run(["git", *c], cwd=src, check=True)
    os.environ["ODOO_AGENT_CARDS"] = os.path.join(src, "cards")

    proj = os.path.join(src, "custom_project", "repo")
    write(proj, "my_mod/__manifest__.py", "{'name': 'my_mod', 'depends': ['shop'], 'data': ['views/v.xml']}\n")
    write(proj, "my_mod/__init__.py", "from . import models\n")
    write(proj, "my_mod/models/__init__.py", "from . import dep, refs, null\n")
    dep = write(proj, "my_mod/models/dep.py", DEP_PY)
    refs = write(proj, "my_mod/models/refs.py", REFS_PY)
    null = write(proj, "my_mod/models/null.py", NULL_PY)
    views = write(proj, "my_mod/views/v.xml", VIEWS)
    write(proj, "my_mod/views/stray.xml", '<odoo><record id="x" model="res.partner"/></odoo>\n')
    subprocess.run(["git", "init", "-q"], cwd=proj, check=True)

    # depends: soft guards (_fields.get, 'x' in env['m']._fields / env['m'], fields_get), an installed-module check
    # (directly or in a helper of the class), a guard field of the model read, a branch behind a hook that returns
    # False here: quiet. The plain read still fires.
    got = [f[0] for f in cross(dep, "depends")]
    assert got == [line_of(dep, "def plain") + 1], got
    # a test module reads the field its own class adds (test_access_rights), though y_mod adds one too: quiet
    assert cross(os.path.join(src, "addons/test_own/models.py"), "depends") == []
    print("ok: depends guards")

    # check_refs: a ref inside a string the code writes out, a ref to an auto_install module the guard brings: quiet
    got = [f[0] for f in cross(refs, "depends")]
    assert got == [line_of(refs, "def bad") + 1], got
    print("ok: depends refs")

    # null-case: self of a one-record method (and its with_company alias), callees that take an empty record, ensure_one,
    # bool(x) and x.call(), records from a helper that filters: quiet. A negated filter and a plain loop still fire.
    got = sorted(f[0] for f in cross(null, "null-case"))
    want = sorted([line_of(null, "line.uom_id.needs_one()", 2), line_of(null, "            line.product_id.needs_one()")])
    assert got == want, (got, want)
    print("ok: null-case")

    # view-field: a bring-into-view <field invisible> inside position="attributes" quiet (17+); a <field> meant as an
    # attribute and a <t t-if> wrapper still fire; setattr('global') field exists; a Many2many sub-list locator
    # resolves on the line model; inside an xpath into a sub-list the depends note is not about this model
    got = cross(views, "view-field")
    warn = sorted(f[0] for f in got if f[1] == "WARN")
    assert warn == [line_of(views, "default_order"), line_of(views, "<t t-if")], got
    assert "never evaluated" in [f for f in got if f[0] == line_of(views, "<t t-if")][0][3]
    assert not [f for f in got if f[1] == "ERROR"], got
    err = cross(os.path.join(src, "odoo/addons/base/views/rule.xml"), "view-field")
    assert len(err) == 1 and "'nope'" in err[0][3], err
    dep_views = [f[0] for f in cross(views, "depends")]
    assert dep_views == [line_of(views, '<field name="y_order_note"/>', 2)], dep_views
    print("ok: view-field")

    # not-imported: a tools file another module (two depends away) imports with `from ...shop.tools.helper`: quiet
    assert cross(os.path.join(src, "addons/shop/tools/helper.py"), "not-imported") == []
    assert cross(os.path.join(src, "addons/shop/tools/lonely.py"), "not-imported")
    print("ok: not-imported")

    # not-in-manifest: an XML that is no Odoo data file (an ODT style sheet): quiet; a record file still warns
    assert cross(os.path.join(src, "odoo/addons/base/report/odt_header.xml"), "not-in-manifest") == []
    assert cross(os.path.join(proj, "my_mod/views/stray.xml"), "not-in-manifest")
    print("ok: not-in-manifest")

# access: on 20 a model nothing in the module's XML names is internal (superuser-only on purpose); a model a view
# opens still warns, and 19 (which still asks for rows at load) warns either way
MODEL = "from odoo import fields, models\n\n\nclass L(models.Model):\n    _name = 'm.log'\n    x = fields.Char()\n"
for ver, xml, want in ((20, "", False), (20, '<odoo><record model="ir.ui.view"><field name="model">m.log</field>'
                                             '</record></odoo>', True), (19, "", True)):
    with tempfile.TemporaryDirectory() as d:
        write(d, "odoo/release.py", f"version_info = ({ver}, 0, 0, 'final', 0, '')\n")
        write(d, "odoo-bin", "")
        write(d, "addons/m/__manifest__.py", "{'name': 'M', 'depends': ['base']}\n")
        if xml:
            write(d, "addons/m/views/v.xml", xml)
        verify._acl_everywhere.cache_clear()
        got = verify._new_model_access(MODEL.split("\n"), set(range(1, 9)), os.path.join(d, "addons", "m"), {}, d)
        assert bool(got) == want, (ver, xml, got)
print("ok: access")
