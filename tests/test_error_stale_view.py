"""Run: python3 tests/test_error_stale_view.py
error on "Field `x` does not exist" from a view validation: the stored views of the database that name x, their
module, and whether its code on disk still names it -> upgrade the stale module(s), never edit arch_db.
The traceback tail is a real one (an install of maintenance on a database whose hr_payroll was older than its code).
"""
import contextlib
import io
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_error, live  # noqa: E402

TB = '''Traceback (most recent call last):
  File "/srv/odoo_19/odoo/tools/convert.py", line 616, in _tag_root
    raise ParseError(msg) from None  # Restart with "--log-handler odoo.tools.convert:DEBUG" for complete traceback
odoo.tools.convert.ParseError: while parsing /srv/odoo_19/addons/maintenance/views/res_config_settings_views.xml:5
Error while validating view near:

<form string="Settings" class="oe_form_configuration" js_class="base_settings">
                    <field name="is_root_company" invisible="1"/>

Field `payslip_generate_and_send_trigger` does not exist

View error context:
{'file': '/srv/odoo_19/addons/maintenance/views/res_config_settings_views.xml',
 'line': 1,
 'name': 'res.config.settings.view.form.inherit.maintenance',
 'view': ir.ui.view(6311,),
 'view.model': 'res.config.settings',
 'view.parent': ir.ui.view(176,),
 'xmlid': 'res_config_settings_view_form'}
'''

with tempfile.TemporaryDirectory() as d:
    for mod, xml in (("hr_payroll", '<field name="payslip_batch_auto"/>'), ("maintenance", '<field name="x"/>'),
                     ("hr_payroll_extra", '<field name="payslip_generate_and_send_trigger"/>')):
        os.makedirs(os.path.join(d, mod, "views"))
        open(os.path.join(d, mod, "__manifest__.py"), "w").write("{}")
        open(os.path.join(d, mod, "views", "v.xml"), "w").write(f"<odoo>{xml}</odoo>")
    asked = []

    def psql(db, sql):
        asked.append((db, sql))
        return ("5483|hr_payroll|res.config.settings|res.config.settings.view.form.inherit.hr.payroll\n"
                "7001|hr_payroll_extra|res.config.settings|extra")

    live.psql = psql
    ix = types.SimpleNamespace(db="proj_db_x", roots=[d], src=d)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cmd_error.run(ix, [TB])
    text = out.getvalue()
    assert asked and asked[0][0] == "proj_db_x" and "payslip_generate_and_send_trigger" in asked[0][1], asked
    assert not any(w in asked[0][1].lower() for w in ("update ", "insert ", "delete ")), asked
    assert "hr_payroll: view 5483" in text and "MOST LIKELY: in proj_db_x, hr_payroll is OLDER than the code" in text, text
    assert "-u hr_payroll --stop-after-init" in text and "Never edit arch_db" in text, text
    assert "hr_payroll_extra: view 7001" in text and "still names" in text, text   # its code still has it: not stale

    # no stored view names it: the module being loaded is the one to look at
    live.psql = lambda db, sql: ""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cmd_error.run(ix, [TB])
    assert "no stored view in proj_db_x" in out.getvalue(), out.getvalue()

print("ok")
