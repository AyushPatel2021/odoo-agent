"""Run: python3 tests/test_blur_commit.py
blur-commit: a field widget used in a form or list whose input writes the record only on blur (Enter just calls
blur()): a save that does not blur it first loses the typed value, and blur() does nothing without window focus.
Quiet when Enter or change commits too, with useInputField, on a subclass of a core field, or only in kanban cards.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_traps2  # noqa: E402

JS = '''import { Component, proxy } from "@odoo/owl";
import { registry } from "@web/core/registry";
export class P extends Component {
    static template = "m.P";
    setup() { this.state = proxy({ editing: false }); }
    onKeydown(ev) {
        if (ev.key === "Enter") {
            %s
        }
    }
    async onBlur(ev) {
        this.state.editing = false;
        await this.props.record.update({ [this.props.name]: parseInt(ev.target.value) });
    }
}
registry.category("fields").add("m_progress", { component: P, supportedTypes: ["integer"] });
'''
XML = ('<templates><t t-name="m.P"><div><input t-if="this.state.editing" type="text" t-on-keydown="this.onKeydown" '
       't-on-click="(ev) => ev.stopPropagation()" t-on-blur="this.onBlur"%s/><span t-else="">%%</span></div></t>'
       '</templates>')
VIEW = '<odoo><record id="v" model="ir.ui.view"><field name="arch" type="xml"><%s><field name="progress" widget="m_progress"/></%s></field></record></odoo>'


def found(js_enter="ev.target.blur();", xml_extra="", view="form", js=None):
    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "m")
        for rel, body in (("static/src/p.xml", XML % xml_extra), ("views/v.xml", VIEW % (view, view))):
            os.makedirs(os.path.dirname(os.path.join(mod, rel)), exist_ok=True)
            open(os.path.join(mod, rel), "w").write(body)
        lines = (js or JS % js_enter).split("\n")
        return [f[2] for f in verify_traps2.check_traps2(None, os.path.join(mod, "static/src/p.js"), lines,
                                                         set(range(1, len(lines) + 1)), mod, {})]


assert found() == ["blur-commit"]                                    # Enter only blurs: the commit waits for a blur
assert found(view="list") == ["blur-commit"]
assert found(js_enter="this.onBlur(ev);") == []                      # Enter commits itself
assert found(xml_extra=' t-on-change="this.onBlur"') == []           # change commits too
assert found(view="kanban") == []                                    # a card: no record save around it (core does this)
assert found(js=(JS % "ev.target.blur();").replace("extends Component", "extends ProgressBarField")) == []
assert found(js=(JS % "ev.target.blur();").replace("setup() {", "setup() { useInputField({});")) == []
old = XML.replace('t-on-keydown="this.onKeydown"', 't-on-keydown="onKeydown"').replace('t-on-blur="this.onBlur"', 't-on-blur="onBlur"')
XML, keep = old, XML                                                 # 17 to 19: handlers without this.
assert found() == ["blur-commit"]
XML = keep
print("ok")
