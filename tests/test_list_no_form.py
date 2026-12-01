"""Run: python3 tests/test_list_no_form.py
A menu that opens a list with no form: clicking a row does nothing in the web client (list-no-form). Silent when the
action has a form, a view_ids form, an editable list, <list action=...>, or the model is a SQL report.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_traps2  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


def views(mode, list_attrs='create="0" edit="0"', model="credit.followup.log", extra=""):
    return ['<odoo>',
            f'<record id="log_list" model="ir.ui.view"><field name="model">{model}</field><field name="arch" type="xml">',
            f'<list string="Reminders Sent" {list_attrs}><field name="name"/></list></field></record>',
            '<record id="action_log" model="ir.actions.act_window"><field name="name">Reminders Sent</field>',
            f'<field name="res_model">{model}</field><field name="view_mode">{mode}</field>{extra}</record>',
            '<menuitem id="menu_log" action="action_log"/>', '</odoo>']


def found(mod, lines):
    verify_traps2._module_scan.cache_clear()
    return [(f[0], f[2]) for f in verify_traps2.check_traps2(None, os.path.join(mod, "views/log.xml"), lines,
                                                              set(range(1, len(lines) + 1)), mod, {})]


with tempfile.TemporaryDirectory() as d:
    mod = os.path.join(d, "credit_x")
    write(mod, "__manifest__.py", "{'name': 'x', 'depends': ['sale']}\n")
    write(mod, "models/log.py", "from odoo import models\nclass Log(models.Model):\n    _name = 'credit.followup.log'\n")
    write(mod, "report/aging.py", "from odoo import models\nclass Aging(models.Model):\n"
                                  "    _name = 'credit.aging'\n    _auto = False\n")
    # the bug: list only, rows open nothing
    assert found(mod, views("list")) == [(4, "list-no-form")], found(mod, views("list"))
    assert found(mod, views("list,pivot", model="sale.order")) == [(4, "list-no-form")]
    # fixed: form in view_mode, a view_ids form, an editable list, a row action, a SQL report, a dialog
    assert found(mod, views("list,form")) == []
    assert found(mod, views("list", extra="<field name=\"view_ids\" eval=\"[(0, 0, {'view_mode': 'form', "
                                          "'view_id': ref('log_form')})]\"/>")) == []
    assert found(mod, views("list", list_attrs='editable="bottom"')) == []
    assert found(mod, views("list", list_attrs='action="action_open_invoice" type="object"')) == []
    assert found(mod, views("pivot,list", model="credit.aging")) == []
    assert found(mod, views("list", extra='<field name="target">new</field>')) == []
    # a read-only log locked on purpose (core: create, edit and delete off) is not a gap
    assert found(mod, views("list", list_attrs='create="false" edit="false" delete="false"')) == []
    # not on a menu: opened from a button that may add its own views
    lines = views("list")
    lines[5] = ""
    assert found(mod, lines) == []
print("ok")
