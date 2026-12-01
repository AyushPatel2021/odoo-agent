"""Run: python3 tests/test_emoji_icons.py
emoji-icon (verify_icons.check_emoji_icons) on a synthetic module: an emoji drawn as an icon in a view, a QWeb / OWL
template, a JS template string, an icon: / textContent value fires (WARN); a comment, a sentence, a record's value, an
e-mail template, a big empty-state picture and a plain typographic sign stay quiet. The advice names the version's
icon set (20: data-icon names of addons/web/icons.py; 17 to 19: Font Awesome / oi classes).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_icons, verify_version_api  # noqa: E402

XML = """<odoo>
    <record id="view_lead_form" model="ir.ui.view">
        <field name="arch" type="xml">
            <form>
                <field name="name"/>
                <button name="action_open" type="object" string="📊 Reports"/>
                <div class="text-muted">⚠️ Notes:</div>
                <a href="/crm">🏠</a>
                <span class="nav-icon">⚙️</span>
                <p>🎉 Thanks a lot, your order is confirmed and ships today</p>
                <!-- <button>🗑 Delete</button> -->
                <span class="fs-1">😶</span>
                <span>✓ done</span>
            </form>
        </field>
    </record>
    <record id="msg_1" model="mail.message">
        <field name="body">👍</field>
    </record>
    <record id="tpl_1" model="mail.template">
        <field name="body_html" type="html"><div>💬 New message</div></field>
    </record>
    <template id="digest_mail_tip"><td class="kpi_tip_icon">💡</td></template>
    <template id="crm_page"><button class="btn">🔔</button></template>
</odoo>
"""
JS = """// 🚀 a comment with an emoji
const MENU = [{label: "Dashboard", icon: "📊"}, {label: "Leads", icon: "fa-users"}];
function render(el) {
    el.innerHTML = `<nav><button class="nav-btn">📈 Pipeline</button></nav>`;
    status.textContent = "✅ Saved";
    notify("Done, see you tomorrow 🎉");
    el.innerHTML += `<p>🎉 Welcome back to the CRM, pick a view to start</p>`;
}
"""


def rules(found):
    return sorted(f[0] for f in found if f[2] == "emoji-icon")


with tempfile.TemporaryDirectory() as d:
    mod = os.path.join(d, "custom", "x_crm")
    for rel, body in (("__manifest__.py", "{'name': 'x', 'depends': ['web']}"), ("views/v.xml", XML),
                      ("static/src/app.js", JS)):
        os.makedirs(os.path.dirname(os.path.join(mod, rel)), exist_ok=True)
        open(os.path.join(mod, rel), "w", encoding="utf-8").write(body)
    xml, js = XML.split("\n"), JS.split("\n")
    every = lambda lines: set(range(1, len(lines) + 1))  # noqa: E731

    found = verify_icons.check_emoji_icons(None, os.path.join(mod, "views/v.xml"), xml, every(xml))
    # fires: a button string, an emoji + label, a link and an icon span holding only an emoji, a website template's button
    assert rules(found) == [6, 7, 8, 9, 24], found
    assert all(f[1] == "WARN" for f in found) and "'Reports'" in found[0][3] and "fa fa-" in found[0][3], found
    # only the lines the change added
    assert rules(verify_icons.check_emoji_icons(None, os.path.join(mod, "views/v.xml"), xml, {7})) == [7]

    found = verify_icons.check_emoji_icons(None, os.path.join(mod, "static/src/app.js"), js, every(js))
    assert rules(found) == [2, 4, 5], found                      # icon: value, a nav button, a textContent label
    # wired into the JS checks of verify (odoo-check)
    got = verify_version_api.check_version_api(None, os.path.join(mod, "static/src/app.js"), js, every(js), mod, {})
    assert rules(got) == [2, 4, 5], got
    # a test file and a third-party library are not the module's UI
    assert verify_icons.check_emoji_icons(None, os.path.join(mod, "static/lib/x.js"), js, every(js)) == []

    # Odoo 20 (addons/web/icons.py): the advice is a data-icon name, never Font Awesome
    src = os.path.join(d, "odoo20")
    os.makedirs(os.path.join(src, "addons", "web"))
    open(os.path.join(src, "addons", "web", "icons.py"), "w").write("ICONS = {\n    'settings': {'tags': []},\n}\n")
    found = verify_icons.check_emoji_icons(src, os.path.join(mod, "views/v.xml"), xml, every(xml))
    assert rules(found) == [6, 7, 8, 9, 24] and 'data-icon="name"' in found[0][3] and "fa fa-" not in found[0][3], found
print("ok")
