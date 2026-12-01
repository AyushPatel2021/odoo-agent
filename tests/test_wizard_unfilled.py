"""Run: python3 tests/test_wizard_unfilled.py
wizard-unfilled: a wizard field that is required, hidden in the wizard's form and filled by nothing (no default, no
default_get, no default_<field> in an opener's context, no create() vals) can never be saved from the screen (a
build's reject wizard: claim_ids required + invisible, so no claim could be rejected). Every way of filling it clears it.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent.verify_views import check_wizard_unfilled  # noqa: E402

WIZ = ("from odoo import fields, models\n\n\nclass Reject(models.TransientModel):\n    _name = 'x.claim.reject'\n"
       "    _description = 'R'\n\n    claim_ids = fields.Many2many('x.claim', required=True{default})\n"
       "    reason = fields.Text(required=True)\n{extra}")
OPENER = ("from odoo import models\n\n\nclass Claim(models.Model):\n    _name = 'x.claim'\n    _description = 'C'\n\n"
          "    def action_open_reject(self):\n        return {{'type': 'ir.actions.act_window', 'res_model': 'x.claim.reject',"
          " 'target': 'new', 'context': {{{ctx}}}}}\n")
VIEW = '''<odoo>
    <record id="reject_form" model="ir.ui.view">
        <field name="name">x.claim.reject.form</field>
        <field name="model">x.claim.reject</field>
        <field name="arch" type="xml">
            <form>
                <field name="claim_ids"{attrs}/>
                <field name="reason"/>
            </form>
        </field>
    </record>
</odoo>
'''


def run(default="", extra="", ctx="'active_ids': self.ids", attrs=' invisible="1"'):
    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "x_claim")
        for sub in ("models", "wizard"):
            os.makedirs(os.path.join(mod, sub))
        open(os.path.join(mod, "__manifest__.py"), "w").write("{'name': 'x'}")
        open(os.path.join(mod, "wizard", "reject.py"), "w").write(WIZ.format(default=default, extra=extra))
        open(os.path.join(mod, "models", "claim.py"), "w").write(OPENER.format(ctx=ctx))
        text = VIEW.format(attrs=attrs)
        path = os.path.join(mod, "wizard", "reject_views.xml")
        open(path, "w").write(text)
        lines = text.split("\n")
        return check_wizard_unfilled(path, lines, set(range(1, len(lines) + 1)), mod, {})


bad = run()
assert len(bad) == 1 and bad[0][1:3] == ("WARN", "wizard-unfilled") and bad[0][0] == 7 \
    and "x.claim.reject.claim_ids is required but hidden" in bad[0][3], bad
assert run(default=", default=lambda self: self.env.context.get('active_ids')") == []         # a default
assert run(ctx="'default_claim_ids': self.ids") == []                                           # the opener fills it
assert run(extra="\n    def default_get(self, fields):\n        return super().default_get(fields)\n") == []  # default_get
assert run(attrs="") == []                                                                      # shown: the user fills it
assert run(attrs=' invisible="state == \'done\'"') == []                                        # hidden only sometimes
print("ok")
