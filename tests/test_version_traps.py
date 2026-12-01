"""Run: python3 tests/test_version_traps.py
Checks verify_version_traps.py on the real checkouts ~/workspace/odoo17..20 (each skipped when absent): old forms fire
only on the versions where they are wrong.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent.verify_version_traps import check_version_traps  # noqa: E402

PY = "from odoo import api, fields, models\n\n\nclass P(models.Model):\n    _inherit = 'res.partner'\n\n"
OWL = 'import { Component, %s } from "@odoo/owl";\n'
SVC = 'import { useService } from "@web/core/utils/hooks";\nconst x = useService("%s");\n'
FORM = '<form><sheet><field name="name"/></sheet>%s</form>\n'
CTRL = "from odoo import http\n\n\nclass C(http.Controller):\n    @http.route('/x', type='http', auth='%s')\n    def x(self):\n        return ''\n"
TEST = "from odoo.tests import HttpCase, tagged\n\n\n@tagged('post_install', '-at_install')\nclass T(HttpCase):\n    def test_x(self):\n        %s\n"
SET = ('<odoo>\n<record id="s" model="ir.ui.view">\n<field name="model">res.config.settings</field>\n<field name="arch" type="xml">\n'
       '<xpath expr="//form" position="inside">\n%s\n</xpath>\n</field>\n</record>\n</odoo>\n')
CRON = ("from odoo.tests import %s\n%s\n\nclass T(TransactionCase):\n    def test_job(self):\n"
        "        cron = self.env.ref('m.ir_cron_x')\n        %s\n")
MT = '<odoo>\n<record id="t" model="mail.template">\n<field name="subject">%s</field>\n</record>\n</odoo>\n'
SETPY = "from odoo import fields, models\n\n\nclass S(models.TransientModel):\n    _inherit = 'res.config.settings'\n\n    module_%s = fields.Boolean(help='x')\n"
TOUR = 'import { registry } from "@web/core/registry";\nregistry.category("web_tour.tours").add("t", {\n    url: "/odoo",\n    %s\n});\n'
# (rule, file name, wrong form, fixed form, versions where the wrong form is wrong)
CASES = [
    ("owl-export", "static/src/a.js", OWL % "useState", OWL % "proxy", {20}),
    ("owl-export", "static/src/a.js", OWL % "useRef", OWL % "signal", {20}),
    ("owl-export", "static/src/a.js", OWL % "proxy", OWL % "useState", {17, 18, 19}),
    ("service-missing", "static/src/a.js", SVC % "rpc", 'import { rpc } from "@web/core/network/rpc";\n', {18, 19, 20}),
    ("service-missing", "static/src/a.js", SVC % "user", 'import { user } from "@web/core/user";\n', {18, 19, 20}),
    ("service-missing", "static/src/a.js", SVC % "company", SVC % "orm", {19, 20}),
    ("patch-args", "static/src/a.js", 'patch(FormController.prototype, "my_mod", {\n',
     "patch(FormController.prototype, {\n", {17, 18, 19, 20}),
    ("field-registry", "static/src/a.js", 'class MyWidget extends Component {}\nregistry.category("fields").add("my_w", MyWidget);\n',
     'class MyWidget extends Component {}\nregistry.category("fields").add("my_w", { component: MyWidget });\n', {17, 18, 19, 20}),
    ("field-registry", "static/src/a.js", 'import { CharField } from "@web/views/fields/char/char_field";\nregistry.category("fields").add("my_w", CharField);\n',
     'import { charField } from "@web/views/fields/char/char_field";\nregistry.category("fields").add("my_w", charField);\n', {17, 18, 19, 20}),
    ("legacy-require", "static/src/a.js", "odoo.define('my.x', function (require) {\nvar core = require('web.core');\n});\n",
     'import { _t } from "@web/core/l10n/translation";\n', {17, 18, 19, 20}),
    ("oe-chatter", "views/v.xml", FORM % '<div class="oe_chatter"><field name="message_ids"/></div>', FORM % "<chatter/>",
     {18, 19, 20}),
    ("invisible-domain", "views/v.xml", "<field name=\"ref\" invisible=\"[('name', '=', False)]\"/>\n",
     '<field name="ref" invisible="not name"/>\n', {17, 18, 19, 20}),
    ("button-icon", "views/v.xml", '<button name="a" type="object" icon="edit"/>\n',
     '<button name="a" type="object" icon="fa-pencil"/>\n', {17, 18, 19}),
    ("manifest-qweb", "__manifest__.py", "{\n    'qweb': ['static/src/x.xml'],\n}\n",
     "{\n    'assets': {'web.assets_backend': ['m/static/src/x.xml']},\n}\n", {17, 18, 19, 20}),
    ("manifest-qweb", "__manifest__.py", "{\n    'assets': {'web.assets_qweb': ['m/static/src/x.xml']},\n}\n",
     "{\n    'assets': {'web.assets_backend': ['m/static/src/x.xml']},\n}\n", {17, 18, 19, 20}),
    ("dead-override", "models/m.py", PY + "    @api.model\n    def _name_search(self, name, domain=None, operator='ilike', limit=None, order=None):\n        return []\n",
     PY + "    @api.model\n    def _search_display_name(self, operator, value):\n        return []\n", {18, 19, 20}),
    ("dead-override", "models/m.py", PY + "    def fields_view_get(self, view_id=None, view_type='form', toolbar=False, submenu=False):\n        return {}\n",
     PY + "    def _get_view(self, view_id=None, view_type='form', **options):\n        return super()._get_view(view_id, view_type, **options)\n",
     {17, 18, 19, 20}),
    ("dead-override", "models/m.py", PY + "    def toggle_active(self):\n        return super().toggle_active()\n",
     PY + "    def action_archive(self):\n        return super().action_archive()\n", {20}),
    ("read-group-args", "models/m.py", PY + "    def x(self):\n        return self._read_group([], ['credit_limit:sum'], ['country_id'])\n",
     PY + "    def x(self):\n        return self._read_group([], ['country_id'], ['credit_limit:sum'])\n", {17, 18, 19, 20}),
    ("read-group-ui", "models/m.py", PY + "    def read_group(self, domain, fields, groupby, **kw):\n        return super().read_group(domain, fields, groupby, **kw)\n",
     PY + "    def _read_group(self, domain, groupby=(), aggregates=(), **kw):\n        return super()._read_group(domain, groupby, aggregates, **kw)\n",
     {19, 20}),
    # pass 2: data tags, route auth, Python test helpers, settings boxes, tour steps array, QUnit on 18-19
    ("xml-tag", "views/v.xml", '<odoo>\n<report id="r" model="res.partner" string="X" name="m.r" file="m.r" report_type="qweb-pdf"/>\n</odoo>\n',
     '<odoo>\n<record id="r" model="ir.actions.report">\n<field name="name">X</field>\n</record>\n</odoo>\n', {17, 18, 19, 20}),
    ("xml-tag", "views/v.xml", '<odoo>\n<data>\n<act_window id="a" name="X" res_model="res.partner"/>\n</data>\n</odoo>\n',
     '<odoo>\n<data>\n<menuitem id="m" name="X"/>\n</data>\n</odoo>\n', {17, 18, 19, 20}),
    ("route-auth", "controllers/c.py", CTRL % "bearer", CTRL % "user", {17}),
    ("route-auth", "controllers/c.py", CTRL % "force_guest", CTRL % "public", {17, 18, 19}),
    ("route-auth", "controllers/c.py", CTRL % "users", CTRL % "user", {17, 18, 19, 20}),
    ("test-helper", "tests/test_t.py", TEST % "self.run_tour('/odoo', 'x', login='admin')",
     TEST % "self.start_tour('/odoo', 'x', login='admin')", {17, 18, 19, 20}),
    ("test-helper", "tests/test_t.py", TEST % "self.phantom_js('/odoo', 'x')", TEST % "self.browser_js('/odoo', 'x', 'true')",
     {17, 18, 19, 20}),
    ("settings-box", "views/s.xml", SET % '<div class="o_setting_box"><div class="o_setting_right_pane"><field name="x"/></div></div>',
     SET % '<block title="X"><setting id="x" string="X"><field name="x"/></setting></block>', {17, 18, 19, 20}),
    ("tour-steps", "static/tests/tours/t.js", TOUR % 'steps: [{ trigger: ".o_app", run: "click" }],',
     TOUR % 'steps: () => [{ trigger: ".o_app", run: "click" }],', {17, 18, 19, 20}),
    ("tour-steps", "static/src/js/tours/t.js", TOUR % 'steps: [{ trigger: ".o_app", run: "click" }],',
     TOUR % 'steps: () => [{ trigger: ".o_app", run: "click" }],', {17, 18, 19, 20}),
    ("mail-template-mako", "data/mail.xml", MT % "Order ${object.name}", MT % "Order {{ object.name }}", {17, 18, 19, 20}),
    ("settings-module", "models/s.py", SETPY % "sale_coupon", SETPY % "sale_loyalty", {17, 18, 19, 20}),
    ("js-test", "static/tests/a.js", 'QUnit.module("x", {}, function () {});\n',
     'import { test } from "@odoo/hoot";\ntest("x", () => {});\n', {18, 19}),
    ("cron-trigger-test", "tests/test_t.py", CRON % ("TransactionCase", "", "cron.method_direct_trigger()"),
     CRON % ("TransactionCase", "", "with self.enter_registry_test_mode():\n            cron.method_direct_trigger()"), {19, 20}),
    ("cron-trigger-test", "tests/test_t.py", CRON % ("TransactionCase", "", "cron.method_direct_trigger()"),
     CRON % ("TransactionCase", "", "with self.registry_test_mode():\n            cron.method_direct_trigger()"), {19, 20}),
]


def rules(src, rel, text):
    lines = text.split("\n")
    path = os.path.join("/tmp/vt_mod", rel)
    return {f[2] for f in check_version_traps(types.SimpleNamespace(src=src), path, lines, set(range(1, len(lines) + 1)),
                                              "/tmp/vt_mod", {})}


ran = 0
for v in (17, 18, 19, 20):
    src = os.path.expanduser(f"~/workspace/odoo{v}")
    if not os.path.isdir(os.path.join(src, "odoo")):
        continue
    ran += 1
    for rule, rel, bad, good, wrong in CASES:
        got = rules(src, rel, bad)
        assert (rule in got) == (v in wrong), (v, rule, bad[:60], got)
        if v in wrong:                               # the fix is this version's form (proxy is wrong on 17)
            assert rule not in rules(src, rel, good), (v, rule, "fixed form", good[:60])
# the message carries this version's replacement and a cite in the checkout
src20 = os.path.expanduser("~/workspace/odoo20")
if os.path.isdir(src20):
    f = check_version_traps(types.SimpleNamespace(src=src20), "/tmp/vt_mod/static/src/a.js", (OWL % "useState").split("\n"), {1}, "/tmp/vt_mod", {})
    assert "proxy" in f[0][3], f
    # and where core 20 itself calls the replacement (not the owl2 compatibility layer)
    assert "(core does it at addons/web/static/src/" in f[0][3] and "owl2" not in f[0][3], f
    f = check_version_traps(types.SimpleNamespace(src=src20), "/tmp/vt_mod/static/src/a.js", (OWL % "useRef").split("\n"), {1}, "/tmp/vt_mod", {})
    assert "signal.ref()" in f[0][3] and "(core does it at addons/web/static/src/" in f[0][3], f
    f = check_version_traps(types.SimpleNamespace(src=src20), "/tmp/vt_mod/views/v.xml", [FORM % '<div class="oe_chatter"/>'], {1}, "/tmp/vt_mod", {})
    assert "addons/mail/static/src/chatter/web/form_compiler.js:" in f[0][3], f
# core's own forms stay quiet: a groupby with a granularity, an import in a comment, an object with a capital name
for v in (17, 20):
    src = os.path.expanduser(f"~/workspace/odoo{v}")
    if os.path.isdir(os.path.join(src, "odoo")):
        assert not rules(src, "models/m.py", PY + "    def x(self):\n        return self._read_group([], ['date:month'], ['__count'])\n")
        assert not rules(src, "static/src/a.js", '/*\n * import { useState, proxy } from "@odoo/owl";\n */\n')
        assert not rules(src, "static/src/a.js", 'const MyW = { component: X };\nregistry.category("fields").add("w", MyW);\n')
# group_operator= (verify_framework through param_change): WARN deprecated on 18-19, ERROR gone on 20, right on 17
from odoo_agent.verify_version_traps import param_change  # noqa: E402
for v, want in ((17, None), (18, "WARN"), (19, "WARN"), (20, "ERROR")):
    src = os.path.expanduser(f"~/workspace/odoo{v}")
    if os.path.isdir(os.path.join(src, "odoo")) and (v != 20 or os.path.isdir(os.path.expanduser("~/workspace/odoo19/odoo"))):
        got = param_change(src, "group_operator")
        assert (got and got[0]) == want, (v, got)
        assert want is None or "aggregator" in got[1], got
        assert param_change(src, "aggregator") is None and param_change(src, "string") is None
# the module's own _auth_method_x makes auth='x' valid
src17 = os.path.expanduser("~/workspace/odoo17")
if os.path.isdir(os.path.join(src17, "odoo")):
    own = CTRL % "mytoken" + "\n\nclass H(models.AbstractModel):\n    _inherit = 'ir.http'\n\n    @classmethod\n    def _auth_method_mytoken(cls):\n        pass\n"
    assert "route-auth" not in rules(src17, "controllers/c.py", own)
    # a settings view that already uses <setting> may keep a core-style o_setting_box (core does: account 17)
    assert "settings-box" not in rules(src17, "views/s.xml", SET % '<setting id="a"/><div class="o_setting_box">x</div>')
# a name of a sub-list comodel only excuses a missing view field when the x2many comes from a module
# the view's module depends on (19: website adds visitor_ids -> website.visitor.mobile; a module on base never shows it)
from odoo_agent import verify  # noqa: E402
fake = types.SimpleNamespace(q=lambda sql, args=(): [("visitor_ids", "website"), ("child_ids", "base")],
                             depends={"x_g": ["base"], "base": [], "website": ["base"]})
types_ = types.SimpleNamespace(comodel=lambda m, f: {"visitor_ids": "website.visitor", "child_ids": "res.partner"}[f])
_mh = verify.member_hits
verify.member_hits = lambda ix, model, name: ([{"module": "website"}] if (model, name) == ("website.visitor", "mobile") else [], [])
try:
    assert verify._on_a_line_model(fake, types_, "res.partner", "mobile")                    # old call: still excused
    assert not verify._on_a_line_model(fake, types_, "res.partner", "mobile", {"x_g", "base"})
    assert verify._on_a_line_model(fake, types_, "res.partner", "mobile", {"x_g", "base", "website"})
    assert verify._on_a_line_model(fake, types_, "res.partner", "mobile", {"new_mod"})       # unknown module: as before
finally:
    verify.member_hits = _mh
# owl-this (20): bare props / state / env in a component template; locals, t-else, strings and sub-templates are quiet
OWLT = '<templates>\n<t t-name="m.X">\n%s\n</t>\n<t t-name="m.Sub">\n<span t-out="props.y"/>\n</t>\n</templates>\n'
JSD = {"/tmp/vt_mod/static/src/x.js": ['export class X extends Component {', '    static template = "m.X";', '}']}
for v in (17, 18, 19, 20):
    src = os.path.expanduser(f"~/workspace/odoo{v}")
    if not os.path.isdir(os.path.join(src, "odoo")):
        continue
    def owl_rules(body, rel="static/src/x.xml", vfs=JSD):
        lines = body.split("\n")
        return [f[2] for f in check_version_traps(types.SimpleNamespace(src=src), os.path.join("/tmp/vt_mod", rel), lines,
                                                  set(range(1, len(lines) + 1)), "/tmp/vt_mod", vfs)]
    assert ("owl-this" in owl_rules(OWLT % '<div t-if="props.open"/>')) == (v == 20), v
    assert ("owl-this" in owl_rules(OWLT % '<Child value="state.v"/>')) == (v == 20), v
    assert ("owl-this" in owl_rules('class I extends Component {\n    static template = xml`<b t-out="env.x"/>`;\n}\n', "static/src/i.js", {})) == (v == 20)
    for quiet in ('<div t-if="this.props.open"/>', '<t t-set="state" t-value="1"/><b t-out="state.x"/>',
                  '<b t-else="props.x"/>', '<tr t-attf-class="{{ \'a == state.x\' ? 1 : 0 }}"/>'):
        assert "owl-this" not in owl_rules(OWLT % quiet), (v, quiet)
    assert "owl-this" not in owl_rules(OWLT % '<div t-if="props.open"/>', vfs={})            # not a component template
# cron-trigger-test: an HttpCase keeps the registry in test mode (quiet); the 20 message names registry_test_mode
if os.path.isdir(src20):
    assert "cron-trigger-test" not in rules(src20, "tests/test_t.py", (CRON % ("HttpCase", "", "cron.method_direct_trigger()"))
                                           .replace("T(TransactionCase)", "T(HttpCase)"))
    f = [x for x in check_version_traps(types.SimpleNamespace(src=src20), "/tmp/vt_mod/tests/test_t.py",
                                        (CRON % ("TransactionCase", "", "cron.method_direct_trigger()")).split("\n"),
                                        set(range(1, 9)), "/tmp/vt_mod", {}) if x[2] == "cron-trigger-test"]
    assert "with self.registry_test_mode()" in f[0][3] and "ir_cron.py:" in f[0][3], f
# no checkout, no finding (a fake or missing src never guesses)
assert check_version_traps(types.SimpleNamespace(src=None), "/tmp/vt_mod/static/src/a.js", [OWL % "useState"], {1}) == []
print("ok" if ran else "skip: no checkout")

# tcall-text: text in a plain t-call attribute is Python on 20 (a SyntaxError at render); .translate / .f and
# Python values are fine; 18 reads the attribute otherwise (19 and 20 compile it, read from each checkout)
from odoo_agent.verify_version_traps import check_tcall_attrs  # noqa: E402
_S20, _S19 = os.path.expanduser("~/workspace/odoo20"), os.path.expanduser("~/workspace/odoo18")
if os.path.isdir(_S20) and os.path.isdir(_S19):
    T = ['<template id="p">', '<t t-call="portal.portal_searchbar" title="Warranty Claims"/>',
         '<t t-call="portal.portal_searchbar" title.translate="Warranty Claims"/>',
         '<t t-call="portal.portal_layout"', '   breadcrumbs_searchbar="True" page_name="\'claims\'"/>', '</template>']
    got = [(f[0], f[2]) for f in check_tcall_attrs(_S20, T, set(range(1, 7)))]
    assert got == [(2, "tcall-text")], got
    assert check_tcall_attrs(_S19, T, set(range(1, 7))) == []
    print("ok: tcall-text")
