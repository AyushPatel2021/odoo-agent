"""Run: python3 tests/test_stub_views.py
stub-view: a form or list of the module's own model that still shows only `name` while the model has 3+ other fields
is a stub never filled (a build's voice.script, 28 fields, could not be set on screen: blind features 5 of 10).
A filled view, a small model, an inherited view and an unchanged view are left alone.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent.verify_views import check_stub_views  # noqa: E402

PY = ("from odoo import fields, models\n\n\nclass Script(models.Model):\n    _name = 'voice.script'\n    _description = 'S'\n\n"
      "    name = fields.Char()\n    active = fields.Boolean()\n    delay = fields.Integer()\n    industry_id = fields.Many2one('res.partner.industry')\n"
      "    prompt = fields.Text()\n    question_ids = fields.One2many('voice.question', 'script_id')\n\n\n"
      "class Tag(models.Model):\n    _name = 'voice.tag'\n    _description = 'T'\n\n    name = fields.Char()\n    color = fields.Integer()\n")
VIEW = '''<odoo>
    <record id="{id}" model="ir.ui.view">
        <field name="name">{model}.{kind}</field>
        <field name="model">{model}</field>
{extra}        <field name="arch" type="xml">
            <{kind}>
                <field name="name"/>
{more}            </{kind}>
        </field>
    </record>
</odoo>
'''


def run(model, kind, more="", extra="", added=None, other=None):
    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "voice_x")
        os.makedirs(os.path.join(mod, "models"))
        os.makedirs(os.path.join(mod, "views"))
        open(os.path.join(mod, "__manifest__.py"), "w").write("{'name': 'x'}")
        open(os.path.join(mod, "models", "script.py"), "w").write(PY)
        text = VIEW.format(id="v1", model=model, kind=kind, more=more, extra=extra)
        path = os.path.join(mod, "views", "v.xml")
        open(path, "w").write(text)
        if other:                                                  # another view of the model in the module
            open(os.path.join(mod, "views", "w.xml"), "w").write(VIEW.format(id="v2", model=model, kind=other, extra="",
                                                                            more='                <field name="delay"/>\n'))
        lines = text.split("\n")
        return check_stub_views(path, lines, set(range(1, len(lines) + 1)) if added is None else added, mod, {})


form = run("voice.script", "form")
assert len(form) == 1 and form[0][1:3] == ("WARN", "stub-view") and "form view of voice.script shows only name" in form[0][3] \
    and "4 more fields (delay, industry_id, prompt, question_ids)" in form[0][3], form
assert form[0][0] == 5, form                                                       # the arch line
lst = run("voice.script", "list")
assert len(lst) == 1 and "list view of voice.script" in lst[0][3], lst
assert run("voice.script", "form", more='                <field name="delay"/>\n') == []           # filled
assert run("voice.tag", "form") == []                                                               # a small model
assert run("res.partner", "form") == []                                                             # not the module's own
assert run("voice.script", "form", extra='        <field name="inherit_id" ref="x.v0"/>\n') == []  # an inherited view
assert run("voice.script", "form", added={1}) == []                                                 # this view not changed
assert run("voice.script", "search") == []                                                          # a search view
assert run("voice.script", "form", other="form") == []       # a quick-create form beside the full one (core)
assert run("voice.script", "list", other="form") == []       # a picker list beside a full form (report.paperformat)
assert len(run("voice.script", "form", other="list")) == 1   # a full list does not fill the form
print("ok")
