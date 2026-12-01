"""Run: python3 tests/test_version_traps_js.py
Checks verify_version_traps_js.py on the real checkouts ~/workspace/odoo17..20 (each skipped when absent): wrong forms
fire only on the versions where they are wrong.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import shutil
import sys
import tempfile
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent.verify_version_traps_js import check_version_traps_js  # noqa: E402

MAN = "{\n    'name': 'm',\n    'assets': {\n        '%s': ['m/static/tests/**/*'],\n    },\n}\n"
TOUR = ('import { registry } from "@web/core/registry";\nregistry.category("web_tour.tours").add("t", {\n    url: "/odoo",\n%s'
        '    steps: () => [{\n        trigger: ".o_app",\n%s    }],\n});\n')
OWLX = '<templates>\n<t t-name="m.T">\n%s\n</t>\n</templates>\n'
INLINE = 'import { Component, xml } from "@odoo/owl";\nexport class X extends Component {\n    static template = xml`<div %s/>`;\n}\n'
HTTP = "from odoo.tests import HttpCase\n\n\nclass T(HttpCase):\n    def test_x(self):\n        %s\n"
TXN = ("from odoo.tests import TransactionCase\n\n\nclass T(TransactionCase):\n    def test_x(self):\n        %s"
       "self.env['ir.actions.report'].with_context(force_report_rendering=True)._render_qweb_pdf('m.r', [1])\n")
ALL = {17, 18, 19, 20}
# (rule, file name, wrong form, fixed form, versions where the wrong form is wrong)
CASES = [
    ("asset-bundle", "__manifest__.py", MAN % "web.qunit_suite_tests", MAN % "web.assets_tests", {20}),
    ("asset-bundle", "__manifest__.py", MAN % "web.assets_unit_tests", MAN % "web.assets_tests", {17}),
    ("asset-bundle", "__manifest__.py", MAN % "web.qunit_mobile_suite_tests", MAN % "web.assets_tests", {19, 20}),
    ("asset-bundle", "__manifest__.py", MAN % "web.assets_common", MAN % "web.assets_backend", ALL),
    ("asset-bundle", "__manifest__.py", MAN % "point_of_sale.assets", MAN % "point_of_sale._assets_pos", ALL),
    ("asset-bundle", "__manifest__.py", MAN % "web.assets_backend_lazy", MAN % "web.assets_backend", {17}),
    ("asset-bundle", "__manifest__.py", MAN % "web_tour.common", MAN % "web.assets_tests", {17, 18}),
    ("js-alias-import", "static/tests/a.test.js", 'import { describe, test } from "@odoo/hoot";\n',
     'import { registry } from "@web/core/registry";\n', {17}),
    ("js-alias-import", "static/tests/a.test.js", 'import { click } from "@odoo/hoot-dom";\n',
     'import { registry } from "@web/core/registry";\n', {17}),
    ("js-alias-import", "static/tests/a.test.js", 'import { destroy, test } from "@odoo/hoot";\n',
     'import { registry } from "@web/core/registry";\n', {17, 20}),
    ("qunit-gone", "static/tests/a_tests.js", 'QUnit.module("x", {}, function () {});\n',
     'const QUnitLike = 1;\n', {20}),
    ("tour-step-key", "static/tests/tours/t.js", TOUR % ("", '        extra_trigger: ".o_web_client",\n        run: "click",\n'),
     TOUR % ("", '        run: "click",\n'), {18, 19, 20}),
    ("tour-step-key", "static/tests/tours/t.js", TOUR % ("", "        isCheck: true,\n"), TOUR % ("", ""), {18, 19, 20}),
    ("tour-step-key", "static/tests/tours/t.js", TOUR % ("", '        position: "bottom",\n'),
     TOUR % ("", '        tooltipPosition: "bottom",\n'), {18, 19, 20}),
    ("tour-key", "static/tests/tours/t.js", TOUR % ("    test: true,\n", ""), TOUR % ("", ""), {18, 19, 20}),
    ("tour-run", "static/tests/tours/t.js", TOUR % ("", '        run: "text Hello",\n'), TOUR % ("", '        run: "click",\n'),
     {18, 19, 20}),
    ("tour-run", "static/tests/tours/t.js", TOUR % ("", '        run: "edit Hello",\n'), TOUR % ("", '        run: "click",\n'), {17}),
    ("tour-run", "static/tests/tours/t.js", TOUR % ("", '        run: "click && edit Hello",\n'),
     TOUR % ("", '        run: "click",\n'), {17}),
    ("owl-template", "static/src/t.xml", OWLX % '<div t-raw="props.html"/>', OWLX % '<div t-out="props.html"/>', ALL),
    # the owl of 17 to 19 has t-slot only; 20's owl (3.0 alpha.50) has t-call-slot only: each version its own
    ("owl-template", "static/src/t.xml", OWLX % '<div><t t-call-slot="default"/></div>', OWLX % '<div><t t-slot="default"/></div>',
     {17, 18, 19}, {17, 18, 19}),
    ("owl-template", "static/src/t.xml", OWLX % '<div><t t-slot="default"/></div>', OWLX % '<div><t t-call-slot="default"/></div>',
     {20}, {20}),
    ("owl-template", "static/src/t.xml", OWLX % '<span t-esc="props.name"/>', OWLX % '<span t-out="props.name"/>', {20}),
    ("owl-template", "static/src/x.js", INLINE % 't-raw="props.html"', INLINE % 't-out="props.html"', ALL),
    ("test-helper-args", "tests/test_t.py", HTTP % "self.url_open('/web/login', head=True)",
     HTTP % "self.url_open('/web/login', timeout=5)", {19, 20}),
    ("pdf-render-hang", "tests/test_t.py", TXN % "", TXN % "with self.allow_pdf_render():\n            ", {19, 20}),
]
# t-raw: an ERROR where owl.js has no t-raw (20: Unknown QWeb directive), a WARN where it is only deprecated (17-19)
SEVERITY = [("static/src/t.xml", OWLX % '<div t-raw="props.html"/>', {17: "WARN", 18: "WARN", 19: "WARN", 20: "ERROR"})]
# right on every version: core forms the rules must not flag
QUIET = [
    ("tests/test_t.py", HTTP % "self.env['ir.actions.report'].with_context(force_report_rendering=True)._render_qweb_pdf('m.r', [1])"),
    ("static/src/t.xml", OWLX % '<div><t t-out="a" t-options="{\'widget\': \'date\'}"/><t t-foreach="r" t-as="x" t-key="x" t-index="i"/></div>'),
    ("static/src/t.xml", '<templates>\n<t t-name="m.X" t-inherit="web.FormView" t-inherit-mode="extension"><xpath expr="." position="inside"/></t>\n</templates>\n'),
    ("static/src/t.xml", OWLX % '<!-- <div t-raw="old"/> -->\n<div t-att-class="a" t-on-click="b" t-ref="c" t-model="d" t-attf-title="x"/>'),
    ("__manifest__.py", MAN % "m.assets_own"),
    ("__manifest__.py", MAN % "web.assets_backend"),
    ("static/tests/tours/t.js", TOUR % ("", '        run: "click",\n')),
    # pdf-render-hang: no wkhtmltopdf runs (engine patched, as base's test_report_reload_from_attachment), or the call
    # raises first (planning's report without data)
    ("tests/test_t.py", TXN % "self.patch(type(self.env['ir.actions.report']), '_run_pdf_engine_without_processing', "
     "lambda *a, **k: b'0')\n        "),
    ("tests/test_t.py", TXN % "with self.assertRaises(UserError):\n            "),
]

# hoot-mail-models: a module that depends on mail (here through project) mounts a view without defineMailModels()
HOOT = ('import { test } from "@odoo/hoot";\n%simport { defineModels, models, mountView } from "@web/../tests/web_test_helpers";\n'
        'class Loan extends models.Model {\n    _name = "x.loan";\n}\ndefineModels([Loan]);\n%s'
        'test("list", async () => {\n    await mountView({ type: "list", resModel: "x.loan" });\n});\n')
HOOT_FIX = HOOT % ('import { defineMailModels } from "@mail/../tests/mail_test_helpers";\n', "defineMailModels();\n")
HOOT_OWN = HOOT % ('import { defineToolModels } from "./tool_models";\n', "defineToolModels();\n")   # may call it itself
# a helper file that mounts for the test importing it (no test of its own): that test defines the models
HOOT_HELPER = (HOOT % ("", "")).replace('import { test } from "@odoo/hoot";\n', "").replace(
    'test("list", async () => {', "export async function mountLoans() {").replace("});\n", "}\n")
MODS = tempfile.mkdtemp(prefix="vtjs_")
for name, deps in (("m_mail", ["project"]), ("m_web", ["web"]), ("m_own", ["m_mail"])):
    os.makedirs(os.path.join(MODS, name))
    open(os.path.join(MODS, name, "__manifest__.py"), "w").write(repr({"name": name, "depends": deps}))


def rules(src, rel, text, moddir="/tmp/vtjs_mod/m"):
    lines = text.split("\n")
    return {f[2] for f in check_version_traps_js(types.SimpleNamespace(src=src), os.path.join(moddir, rel), lines,
                                                 set(range(1, len(lines) + 1)), moddir, {})}


ran = 0
for v in (17, 18, 19, 20):
    src = os.path.expanduser(f"~/workspace/odoo{v}")
    if not os.path.isdir(os.path.join(src, "odoo")):
        print(f"skip {v}: no checkout")
        continue
    for rule, rel, wrong, fixed, bad, *only in CASES:
        if only and v not in only[0]:
            continue                                  # a case for some versions only
        got = rules(src, rel, wrong)
        assert (rule in got) == (v in bad), (v, rule, wrong, got)
        assert rule not in rules(src, rel, fixed), (v, rule, "fixed form flagged", fixed)
        ran += 1
    for rel, text, want in SEVERITY:
        lines = text.split("\n")
        got = {f[1] for f in check_version_traps_js(types.SimpleNamespace(src=src), "/tmp/vtjs_mod/m/" + rel, lines,
                                                    set(range(1, len(lines) + 1)), "/tmp/vtjs_mod/m", {})}
        assert got == {want[v]}, (v, text, got)
    for rel, text in QUIET:
        assert not rules(src, rel, text), (v, "core form flagged", text, rules(src, rel, text))
    t = "static/tests/loan.test.js"
    wrong = HOOT % ("", "")
    for mod, text, fires in (("m_mail", wrong, v != 17), ("m_own", wrong, v != 17), ("m_mail", HOOT_FIX, False),
                             ("m_mail", HOOT_OWN, False), ("m_web", wrong, False),
                             ("m_mail", HOOT_HELPER, False)):
        got = rules(src, t, text, os.path.join(MODS, mod))
        assert ("hoot-mail-models" in got) == fires, (v, mod, got, text)
        ran += 1
    # list-widget-readonly: a widget used in a non-editable list that edits only when !props.readonly
    wmod = os.path.join(MODS, "m_list")
    JS = ('import { registry } from "@web/core/registry";\nexport class Bar extends Component {\n'
          '    get canEdit() {\n        return !this.props.readonly;\n    }\n'
          '    async onInput(v) {\n        await this.props.record.update({ [this.props.name]: v }%s);\n    }\n}\n'
          'registry.category("fields").add("x_bar", {\n    component: Bar,\n    extractProps: () => ({%s}),\n});\n')
    JS_FLAG = (JS % ("", "")).replace("get canEdit() {\n        return !this.props.readonly;",
                                      "get canOpen() {\n        return !this.props.readonly && this.props.canOpen;")
    SUB = ('import { registry } from "@web/core/registry";\nimport { CharField, charField } from "@web/views/fields/char/char_field";\n'
           'export class W extends CharField {\n    updateRecord(v) {\n        this.props.record.update({ x: true });\n    }\n}\n'
           'registry.category("fields").add("x_bar", { ...charField, component: W });\n')
    for lst, js, fires in (('<list><field name="p" widget="x_bar"/></list>', JS % ("", ""), True),
                           ('<list editable="bottom"><field name="p" widget="x_bar"/></list>', JS % ("", ""), False),
                           ('<form><field name="p" widget="x_bar"/></form>', JS % ("", ""), False),
                           ('<list><field name="p" widget="x_bar"/></list>',
                            JS % (", { save: true }", " readonly: dynamicInfo.readonly "), False),
                           # own readonly but no save: lost on 17-19, record.update saves by itself on 20
                           ('<list><field name="p" widget="x_bar"/></list>', JS % ("", " readonly: dynamicInfo.readonly "),
                            v != 20),
                           # core shapes: a multi_edit list edits the selected rows; !props.readonly only in a flag
                           # that is no edit (forced_placeholder's canOpen); a core field subclassed with no isEditable
                           # (project's many2one: record.update of a form value)
                           ('<list multi_edit="1"><field name="p" widget="x_bar"/></list>', JS % ("", ""), False),
                           ('<list><field name="p" widget="x_bar"/></list>', JS_FLAG, False),
                           ('<list><field name="p" widget="x_bar"/></list>', SUB, False)):
        os.makedirs(os.path.join(wmod, "views"), exist_ok=True)
        open(os.path.join(wmod, "views", "v.xml"), "w").write(f"<odoo><record id='v' model='ir.ui.view'><field name='arch' type='xml'>{lst}</field></record></odoo>")
        got = rules(src, "static/src/bar.js", js, wmod)
        assert ("list-widget-readonly" in got) == fires, (v, lst, js, got)
        ran += 1
shutil.rmtree(MODS)
print(f"ok: {ran} cases")

# list-widget-readonly: a subclass of a core field reused in a list (today's failing U-A shape) does not edit in the
# cell; a subclass with its own editor for the readonly row, or an own component with its own readonly, does
import tempfile as _tf  # noqa: E402
from odoo_agent.verify_version_traps_js import _list_widget_readonly  # noqa: E402
_src20 = os.path.expanduser("~/workspace/odoo20")
if os.path.isdir(os.path.join(_src20, "odoo")):
    _view = ('<odoo><record id="v" model="ir.ui.view"><field name="arch" type="xml"><list>'
             '<field name="progress" widget="w_bar"/></list></field></record></odoo>')
    _sub = ('import { registry } from "@web/core/registry";\nimport { progressBarField, ProgressBarField } from '
            '"@web/views/fields/progress_bar/progress_bar_field";\nexport class W extends ProgressBarField {\n'
            '    get isEditable() { return !this.props.readonly || this.env.config.viewType === "list"; }\n}\n'
            'registry.category("fields").add("w_bar", { ...progressBarField, component: W });\n')
    _own_ro = _sub.replace("    get isEditable()", "    onProgressClick(ev) { if (this.props.readonly && this.props.record.resId) "
                           "{ ev.stopPropagation(); this.props.record.update({ progress: 5 }); } }\n    get isEditable()")
    _own = ('import { registry } from "@web/core/registry";\nimport { Component } from "@odoo/owl";\nexport class W extends Component {}\n'
            'registry.category("fields").add("w_bar", { component: W, extractProps: (fieldInfo, dynamicInfo) => ({ readonly: dynamicInfo.readonly }) });\n')
    # _sub: isEditable with a rule of its own edits the row (proven in a browser on 17 and 20: the value saved in place);
    # its one fault is Enter (core's input in core's template does not stop the key): the Enter warning, not "never edits"
    for _js, _want in ((_sub, 1), (_own_ro, 1), (_own, 0)):   # _own_ro keeps the || rule: core's input in the row too
        with _tf.TemporaryDirectory() as _m:
            os.makedirs(os.path.join(_m, "views")); os.makedirs(os.path.join(_m, "static", "src"))
            open(os.path.join(_m, "views", "v.xml"), "w").write(_view)
            _p = os.path.join(_m, "static", "src", "w.js"); open(_p, "w").write(_js)
            _got = _list_widget_readonly(_src20, _p, _js, set(range(1, _js.count("\n") + 2)), _m, {})
            assert len(_got) == _want, (_js[:80], _got)
            if _got:
                assert "nothing handles its keydown" in _got[0][3] and "onCellKeydownReadOnlyMode" in _got[0][3], _got[0][3]
    # a plain isEditable override (no rule of its own) never edits the row: the readonly warning, whose working shape
    # also says to stop the input's keydown
    _plain = _sub.replace(' || this.env.config.viewType === "list"', "")
    with _tf.TemporaryDirectory() as _m:
        os.makedirs(os.path.join(_m, "views")); os.makedirs(os.path.join(_m, "static", "src"))
        open(os.path.join(_m, "views", "v.xml"), "w").write(_view)
        _p = os.path.join(_m, "static", "src", "w.js"); open(_p, "w").write(_plain)
        _got = _list_widget_readonly(_src20, _p, _plain, set(range(1, _plain.count("\n") + 2)), _m, {})
        assert len(_got) == 1 and "dynamicInfo.readonly" in _got[0][3] and "keydown" in _got[0][3], _got
    # a widget that edits in the row through an <input> (template in another folder) but lets keydown bubble: Enter
    # opens the record; the fixed one stops the input's keydown
    _ijs = _own.replace("extends Component {}", 'extends Component { static template = "x.W"; }')
    _tpl = ('<templates><t t-name="x.W"><div><input class="o_input"%s/><span>%%</span></div></t></templates>')
    # only a handler that STOPS the key counts: .stop, an inline stopPropagation, stopImmediatePropagation; one that
    # only blurs on Enter still lets the key open the record (a U-A module did that)
    _ijs = _ijs.replace("extends Component {", "extends Component {\n    onBlurOnly(ev) {\n        if (ev.key === 'Enter') {\n"
                        "            ev.target.blur();\n        }\n    }\n    onStop(ev) {\n        ev.stopImmediatePropagation();\n    }\n")
    for _attrs, _want in (("", 1), (' t-on-keydown="onBlurOnly"', 1), (' t-on-keydown="this.onStop"', 0),
                          (' t-on-keydown.stop="onBlurOnly"', 0), (' t-on-keydown="(ev) => ev.stopPropagation()"', 0)):
        with _tf.TemporaryDirectory() as _m:
            os.makedirs(os.path.join(_m, "views")); os.makedirs(os.path.join(_m, "static", "src", "js"))
            os.makedirs(os.path.join(_m, "static", "src", "xml"))
            open(os.path.join(_m, "views", "v.xml"), "w").write(_view)
            open(os.path.join(_m, "static", "src", "xml", "w.xml"), "w").write(_tpl % _attrs)
            _p = os.path.join(_m, "static", "src", "js", "w.js"); open(_p, "w").write(_ijs)
            _got = _list_widget_readonly(_src20, _p, _ijs, set(range(1, _ijs.count("\n") + 2)), _m, {})
            assert len(_got) == _want, (_attrs, _got)
            if _got:
                assert "Enter" in _got[0][3] and "onCellKeydownReadOnlyMode" in _got[0][3], _got[0][3]
    # the readonly row edited another way (round 9 / 10 U-A answers, Enter opened the ticket): an option that lifts
    # readonly, a list-only save, isEditable keyed on the list view type; core's tour link (viewType only picks a
    # link) is no edit
    _base = ('import { registry } from "@web/core/registry";\nimport { progressBarField, ProgressBarField } from '
             '"@web/views/fields/progress_bar/progress_bar_field";\nexport class W extends ProgressBarField {\n%s\n}\n'
             'registry.category("fields").add("w_bar", { ...progressBarField, component: W });\n')
    for _body, _want in (("    onClick(ev) { if (this.props.readonly && !this.props.autosave) { return; } }", 1),
                         ("    setup() { super.setup(); useInputField({ shouldSave: () => this.env.config?.viewType === 'list' }); }", 1),
                         ('    get isEditable() { return this.env.config?.viewType === "list" || super.isEditable; }', 1),
                         ("    get isEditable() { return this.props.autosave || super.isEditable; }", 1),
                         ('    get link() { return this.env.config.viewType === "list"; }', 0),
                         # its own editor for the row core's isEditable calls readonly (20-U-A round 12: Enter opened
                         # the ticket); a not-editable branch that only returns edits nothing
                         ("    onWidgetClick(ev) { if (!this.isEditable) { ev.stopPropagation(); this.state.editing = true; } }", 1),
                         ("    onWidgetClick(ev) { if (!this.isEditable) { return; } }", 0)):
        _js = _base % _body
        with _tf.TemporaryDirectory() as _m:
            os.makedirs(os.path.join(_m, "views")); os.makedirs(os.path.join(_m, "static", "src"))
            open(os.path.join(_m, "views", "v.xml"), "w").write(_view)
            _p = os.path.join(_m, "static", "src", "w.js"); open(_p, "w").write(_js)
            _got = _list_widget_readonly(_src20, _p, _js, set(range(1, _js.count("\n") + 2)), _m, {})
            assert bool(_got) == bool(_want), (_body, _got)
    print("ok: list-widget shapes")

# the 17 shape of U-A (a ProgressBarField subclass whose isEditable has its own `|| list` rule and whose template's
# input lets keydown bubble): Enter opens the ticket on 17 too (CDP real keys: openRecord ran, the form opened after the
# save; a check right after the save missed the form), so the Enter warning holds on 17 as on 20
for _v in (17, 20):
    _src = os.path.expanduser(f"~/workspace/odoo{_v}")
    if not os.path.isdir(os.path.join(_src, "odoo")):
        continue
    _js = ('/** @odoo-module **/\nimport { registry } from "@web/core/registry";\nimport { useInputField } from '
           '"@web/views/fields/input_field_hook";\nimport { ProgressBarField, progressBarField } from '
           '"@web/views/fields/progress_bar/progress_bar_field";\nexport class P extends ProgressBarField {\n'
           '    static template = "x.P";\n    get isListView() {\n        return this.env.config?.viewType === "list";\n    }\n'
           '    get isEditable() {\n        return this.props.isEditable && (!this.props.readonly || this.isListView);\n    }\n}\n'
           'registry.category("fields").add("x_progress", {\n    ...progressBarField,\n    component: P,\n});\n')
    _tpl = ('<templates><t t-name="x.P"><div class="o_progressbar" t-on-click.stop=""><input t-if="isEditable" '
            't-ref="currentValue" class="o_input" t-on-blur="onInputBlur"/><span>%</span></div></t></templates>')
    with _tf.TemporaryDirectory() as _m:
        for _d in ("views", "static/src/js", "static/src/xml"):
            os.makedirs(os.path.join(_m, _d))
        open(os.path.join(_m, "views", "v.xml"), "w").write(_view.replace("w_bar", "x_progress").replace("<list>", "<tree>")
                                                            .replace("</list>", "</tree>") if _v == 17 else _view.replace("w_bar", "x_progress"))
        open(os.path.join(_m, "static", "src", "xml", "p.xml"), "w").write(_tpl)
        _p = os.path.join(_m, "static", "src", "js", "p.js"); open(_p, "w").write(_js)
        _got = _list_widget_readonly(_src, _p, _js, set(range(1, _js.count("\n") + 2)), _m, {})
        assert len(_got) == 1 and "Enter" in _got[0][3] and "nothing handles its keydown" in _got[0][3], (_v, _got)
print("ok: 17 and 20 U-A Enter shape")

# button-template-loop: a buttonTemplate naming a primary copy of the whole web.ListView renders the view inside
# itself (the list never shows); a copy of web.ListView.Buttons is the right shape and stays quiet
from odoo_agent.verify_version_traps_js import _button_template_loop  # noqa: E402
with tempfile.TemporaryDirectory() as _m:
    os.makedirs(os.path.join(_m, "static", "src"))
    _js = 'export const v = { ...listView, buttonTemplate: "x.ListView" };\n'
    for _base, _want in (("web.ListView", 1), ("web.ListView.Buttons", 0)):
        open(os.path.join(_m, "static", "src", "t.xml"), "w").write(
            f'<templates><t t-name="x.ListView" t-inherit="{_base}" t-inherit-mode="primary"/></templates>\n')
        _got = _button_template_loop(_js, {1}, _m, {})
        assert len(_got) == _want and (not _want or _got[0][2] == "button-template-loop"), (_base, _got)
print("ok: button-template-loop")

# double-input-hook: a ProgressBarField subclass binding a second SAVING useInputField to the input its parent hooks
# (the list value was never saved; with its own t-ref it passed in a browser); core's shape (a second hook that only
# swaps parse / format), a ref made anew and a ref of its own stay quiet
from odoo_agent.verify_version_traps_js import _double_input_hook  # noqa: E402
_src18 = os.path.expanduser("~/workspace/odoo18")
if os.path.isdir(os.path.join(_src18, "odoo")):
    _dj = ('import { ProgressBarField } from "@web/views/fields/progress_bar/progress_bar_field";\n'
           'import { useInputField } from "@web/views/fields/input_field_hook";\n'
           'export class P extends ProgressBarField {\n    setup() {\n        super.setup();\n'
           '        this.currentValueRef = useInputField({\n            refName: "currentValue",\n'
           '            parse: (v) => this.parseCurrentValue(v),\n            shouldSave: () => true,\n        });\n    }\n}\n')
    for _js, _want in ((_dj, 1), (_dj.replace("            shouldSave: () => true,\n", ""), 0),
                       (_dj.replace('"currentValue"', '"ownValue"'), 0),
                       (_dj.replace("refName: \"currentValue\"", "ref: this.currentValueRef")
                        .replace("super.setup();\n", "super.setup();\n        this.currentValueRef = useRef(\"x\");\n"), 0)):
        _got = _double_input_hook(_src18, _js, set(range(1, _js.count("\n") + 2)))
        assert len(_got) == _want and (not _want or _got[0][2] == "double-input-hook"), (_js, _got)
    print("ok: double-input-hook")

# manifest-lint: every manifest key Odoo's own lint test fails on, in one pass (it stops at the first: a build needed 3
# test runs for 3 keys); values read from the checkout; core manifests (which pass that test) give none
import ast  # noqa: E402
from odoo_agent.verify_version_traps_js import _manifest_lint  # noqa: E402
_src20 = os.path.expanduser("~/workspace/odoo20")
if os.path.isdir(os.path.join(_src20, "odoo")):
    _man = ("{\n 'name': 'Asset Checkout',\n 'version': '1.0',\n 'website': 'https://www.odoo.com',\n 'installable': True,\n"
            " 'summary': 'One line',\n 'license': 'LGPL-3',\n}\n")
    _got = _manifest_lint(_src20, ast.parse(_man), set(range(1, 9)))
    assert [(l, r) for l, _s, r, _m in _got] == [(3, "manifest-lint"), (4, "manifest-lint"), (5, "manifest-lint")], _got
    assert not _manifest_lint(_src20, ast.parse(_man), {6, 7})                     # only the lines this change wrote
    _sale = open(os.path.join(_src20, "addons", "sale", "__manifest__.py")).read()
    assert not _manifest_lint(_src20, ast.parse(_sale), set(range(1, _sale.count("\n") + 2)))
    print("ok: manifest-lint")

# confirm-no-cancel: cancelLabel without cancel leaves the dialog with no Cancel button (17-20 template)
from odoo_agent.verify_version_traps_js import _confirm_no_cancel  # noqa: E402
for _v in (17, 20):
    _s = os.path.expanduser(f"~/workspace/odoo{_v}")
    if not os.path.isdir(_s):
        continue
    for _js, _want in (('this.dialog.add(ConfirmationDialog, {\n  body: "Sure?",\n  confirm: () => this.go(),\n  cancelLabel: "No",\n});', 1),
                       ('this.dialog.add(ConfirmationDialog, {\n  body: "Sure?",\n  confirm: () => this.go(),\n  cancelLabel: "No",\n  cancel: () => {},\n});', 0),
                       ('this.dialog.add(ConfirmationDialog, { body, confirm, cancel, cancelLabel: "No" });', 0),
                       ('this.dialog.add(ConfirmationDialog, { body: "x", confirm: () => {} });', 0)):
        _got = _confirm_no_cancel(_s, _js, set(range(1, 10)))
        assert len(_got) == _want and (not _want or _got[0][2] == "confirm-no-cancel"), (_v, _js, _got)
print("ok: confirm-no-cancel")

# list-widget-readonly: the early return `if (this.props.readonly) return;` is the same gate as `if (!props.readonly)`
# (a 19 U-A widget; the rule did not see it). With extractProps giving readonly from dynamicInfo, the gate is fine.
if os.path.isdir(os.path.join(_src20, "odoo")):
    _early = ('import { registry } from "@web/core/registry";\nimport { Component } from "@odoo/owl";\nexport class W extends Component {\n'
              '    onClick(ev) {\n        if (this.props.readonly) return;\n        ev.stopPropagation();\n'
              '        this.props.record.update({ progress: 5 }, { save: true });\n    }\n}\n'
              'registry.category("fields").add("w_bar", { component: W });\n')
    for _js, _want in ((_early, 1), (_early.replace("{ component: W }", "{ component: W, extractProps: (f, dynamicInfo) => "
                                                     "({ readonly: dynamicInfo.readonly }) }"), 0)):
        with _tf.TemporaryDirectory() as _m:
            os.makedirs(os.path.join(_m, "views")); os.makedirs(os.path.join(_m, "static", "src"))
            open(os.path.join(_m, "views", "v.xml"), "w").write(_view)
            _p = os.path.join(_m, "static", "src", "w.js"); open(_p, "w").write(_js)
            _got = _list_widget_readonly(_src20, _p, _js, set(range(1, _js.count("\n") + 2)), _m, {})
            assert len(_got) == _want and (not _want or "never runs" in _got[0][3]), (_want, _got)
    print("ok: list-widget-readonly early return")
