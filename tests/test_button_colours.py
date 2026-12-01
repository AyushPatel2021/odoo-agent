"""Run: python3 tests/test_button_colours.py
Backend view buttons coloured red / green / yellow (btn-danger, btn-success, btn-warning) or by style= are not Odoo's
style: an agent made Disconnect red, Resolve green and Pause yellow. QWeb templates (website / portal) are not checked."""
import os
import sys
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify, verify_lint  # noqa: E402

XML = """<odoo>
    <record id="v" model="ir.ui.view">
        <field name="model">x.account</field>
        <field name="arch" type="xml">
            <form>
                <header>
                    <button name="action_connect" string="Connect" type="object" class="btn-primary"/>
                    <button name="action_disconnect" string="Disconnect" type="object" class="btn-danger"/>
                    <button name="action_resolve" string="Resolve" type="object" class="btn-success"/>
                    <button name="action_pause" string="Pause" type="object" style="background: #f59e0b; color: #fff"/>
                    <button name="action_other" string="Other" type="object" class="btn-secondary"/>
                </header>
            </form>
        </field>
    </record>
    <record id="q" model="ir.ui.view">
        <field name="type">qweb</field>
        <field name="arch" type="xml"><t t-name="x.page"><button class="btn btn-success">Save</button></t></field>
    </record>
</odoo>
"""
lines = XML.splitlines(True)
tree = verify._tree(lines)
recs = [n for n in verify._walk(tree) if n["tag"] == "record"]
added = set(range(1, len(lines) + 1))
got = [f for r in recs for k in r["kids"] if k["tag"] == "field" and k["attrs"].get("name") == "arch"
       and r["attrs"]["id"] == "v" for f in verify_lint._button_colours(k, added)]
named = sorted(m.split("'")[1] for _l, _lv, _r, m in got)
assert named == ["Disconnect", "Pause", "Resolve"], got
assert all(r == "button-colour" and lv == "WARN" for _l, lv, r, _m in got)
assert "confirm=" in got[0][3] and "btn-secondary" in got[0][3]
assert not verify_lint._button_colours(recs[0]["kids"][1], set()), "only lines the change wrote"
print("ok: red / green / yellow buttons in backend views are flagged")
