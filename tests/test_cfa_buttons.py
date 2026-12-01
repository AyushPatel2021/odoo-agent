"""Run: python3 tests/test_cfa_buttons.py
core-flow-access: a step run only from buttons limited to groups that may do what it does on the module's model is
fine; the right needed counts (a step that creates a record its button groups may only read is not).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent.verify_grants import _buttons_only_for_readers, _module_rights  # noqa: E402

with tempfile.TemporaryDirectory() as d:
    mod = os.path.join(d, "x_flow")
    os.makedirs(os.path.join(mod, "security"))
    open(os.path.join(mod, "security", "ir.access.csv"), "w").write(
        "id,name,model_id,group_id/id,operation,domain\n"
        "a,a,x.flow,account.group_account_invoice,r,\n"
        "b,b,x.flow,account.group_account_manager,crud,\n")
    view = os.path.join(d, "move_views.xml")
    open(view, "w").write('<odoo><button name="action_send_x" type="object" groups="account.group_account_invoice"/>'
                          '<button name="action_open_x" type="object"/></odoo>')
    ix = type("Ix", (), {"q": lambda self, sql, args=(): [(view,)]})()
    assert _buttons_only_for_readers(ix, "account.move", "action_send_x", "x.flow", mod, "r")       # readers see it
    assert not _buttons_only_for_readers(ix, "account.move", "action_send_x", "x.flow", mod, "c")   # creates: managers only
    assert not _buttons_only_for_readers(ix, "account.move", "action_open_x", "x.flow", mod, "r")   # a button for everyone
    assert not _buttons_only_for_readers(ix, "account.move", "action_none", "x.flow", mod, "r")     # no button: unknown
    # the groups of an enclosing element count, implied groups too (an officer implies the user group); a method only
    # another model's method of the same name calls takes that model's buttons
    open(view, "w").write('<odoo><div groups="account.group_account_manager"><a name="action_wrap" type="object"/></div>'
                          '<button name="action_tmpl" type="object" groups="x_flow.group_officer"/></odoo>')
    os.makedirs(os.path.join(mod, "data"))
    open(os.path.join(mod, "data", "groups.xml"), "w").write(
        '<odoo><record id="group_officer" model="res.groups"><field name="implied_ids" '
        'eval="[(4, ref(\'account.group_account_invoice\'))]"/></record></odoo>')
    asked = []

    class Ix:
        paths = ((mod, "", "x_flow", ""),)

        def q(self, sql, args=()):
            asked.append(args)
            if "members" in sql:
                return [("product.template", "def action_tmpl(self):\n    return self.variant_ids.action_tmpl()")]
            return [(view,)]
    assert _buttons_only_for_readers(Ix(), "account.move", "action_wrap", "x.flow", mod, "c")       # div groups
    assert _buttons_only_for_readers(Ix(), "account.move", "action_tmpl", "x.flow", mod, "r")       # implied
    assert not _buttons_only_for_readers(Ix(), "account.move", "action_tmpl", "x.flow", mod, "c")
    assert "product.template" in asked[-1]                           # the caller's views were looked at
    # 20 access files spell write "u"
    assert _module_rights(mod, "x.flow", "w") == {"account.group_account_manager"}
    # no access row here for a model (its rows live where it is defined): unknown, the rule says nothing
    assert _module_rights(mod, "account.bank.statement.line") == set()
    old = os.path.join(d, "x_old")                                   # 17 to 19: ir.model.access.csv
    os.makedirs(os.path.join(old, "security"))
    open(os.path.join(old, "security", "ir.model.access.csv"), "w").write(
        "id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink\n"
        "a,a,model_x_flow,account.group_account_invoice,1,0,0,0\n")
    assert _module_rights(old, "x.flow", "r") == {"account.group_account_invoice"}
    assert _module_rights(old, "x.flow", "c") == set()
# a step no screen runs directly, whose every caller returns first unless the user is in a group that may do it
from odoo_agent.verify_grants import _callers_guarded  # noqa: E402
with tempfile.TemporaryDirectory() as src:
    os.makedirs(os.path.join(src, "addons", "y", "models"))
    caller = os.path.join(src, "addons", "y", "models", "product.py")

    class Six:
        paths = ()

        def __init__(self):
            self.src = src

        def q(self, sql, args=()):
            return []
    guard = ("class P:\n    def set_qty(self, q):\n        if not q or not self.env.user.has_group('x_flow.group_officer'):\n"
             "            return\n        return self.action_track()\n")
    open(caller, "w").write(guard)
    rights = {"x_flow.group_officer"}
    assert _callers_guarded(Six(), "action_track", rights)
    open(caller, "w").write(guard.replace("x_flow.group_officer", "base.group_user"))
    __import__("odoo_agent.verify_traps2", fromlist=["x"]).caller_sources.cache_clear()     # same process, new file
    assert not _callers_guarded(Six(), "action_track", rights)              # the guard lets everyone through
    open(caller, "w").write(guard)
    __import__("odoo_agent.verify_traps2", fromlist=["x"]).caller_sources.cache_clear()
    assert _callers_guarded(Six(), "action_track", rights)
    open(os.path.join(src, "addons", "y", "screen.js"), "w").write("this.orm.call('p', 'action_track', [])")
    __import__("odoo_agent.verify_traps2", fromlist=["x"]).caller_sources.cache_clear()
    assert not _callers_guarded(Six(), "action_track", rights)              # a screen calls it directly
# the Odoo ways the runtime checks proved on 20: code after `if not vals.get('<own field>'): continue` runs only in the
# module's own flows; a mixin with no access rows has unknown users; a compute of a field with groups= runs for them
import ast as _ast  # noqa: E402
from odoo_agent.verify_traps2 import _own_link_guard_lines, _no_acl_core, _field_groups_read  # noqa: E402
fn = _ast.parse("def create(self, vals_list):\n    for vals in vals_list:\n        if not vals.get('repair_id') or 'x' not in vals:\n"
                "            continue\n        r = self.env['repair.order'].browse(vals['repair_id'])\n"
                "    moves = super().create(vals_list)\n    for move in moves:\n        if not move.state:\n            continue\n"
                "        move.env['repair.order'].search([])\n").body[0]
assert _own_link_guard_lines(fn, {"repair_id"}) == {5}                  # line 10 is behind a core field: still checked
with tempfile.TemporaryDirectory() as root:
    m = os.path.join(root, "acc")
    os.makedirs(os.path.join(m, "security"))
    open(os.path.join(m, "security", "ir.access.csv"), "w").write(
        "id,name,model_id,group_id/id,operation,domain\na,a,res.partner,base.group_partner_manager,crud,\n")

    class Fix:
        paths = ((m, "", "acc", ""),)

        def q(self, sql, args=()):
            return [("credit = fields.Monetary(compute='_compute_credit', groups='acc.group_invoice')",)]
    assert _no_acl_core(Fix(), "mail.thread") and not _no_acl_core(Fix(), "res.partner")
    assert _field_groups_read(Fix(), "res.partner", "_compute_credit", {"acc.group_invoice"}, "sale")
    assert not _field_groups_read(Fix(), "res.partner", "_compute_credit", {"sales_team.group_sale_salesman"}, "sale")
# a read of the activity's own document, behind res_model == that model, is the document its handler may read
from odoo_agent.verify_traps2 import _gated_lines  # noqa: E402
fn = _ast.parse("def action_x(self):\n    lead = False\n    if self.res_model == 'crm.lead' and self.res_id:\n"
                "        lead = self.env['crm.lead'].browse(self.res_id)\n    self.env['crm.lead'].search([])\n").body[0]
assert _gated_lines(fn, "crm.lead", set()) == {4}
# more Odoo ways, each proven by running the step as the real user on 20: a read Odoo catches itself (try / except
# AccessError), a hook every caller runs through sudo(), a list filled only in the module's own flow, 20's
# base.group_everyone (declared through implied_by_ids)
from odoo_agent.verify_traps2 import _drop_access_try, _callers_all_sudo, _acl_and_groups, _implied_closure  # noqa: E402
fn = _ast.parse("def _bom_find(self, products):\n    products = products.filtered(lambda p: p)\n    try:\n"
                "        return self.search([])\n    except AccessError:\n        return False\n").body[0]
assert "self.search" not in _ast.unparse(_drop_access_try(fn)) and "products.filtered" in _ast.unparse(_drop_access_try(fn))
with tempfile.TemporaryDirectory() as src:
    os.makedirs(os.path.join(src, "addons", "p", "models"))
    f = os.path.join(src, "addons", "p", "models", "t.py")

    class Six2:
        def __init__(self):
            self.src = src
    for body, want in (("    def write(self, vals):\n        products.sudo().with_context(a=True)._hook(1)\n", True),
                       ("    def unlink(self):\n        self = self.sudo()\n        x = self._hook()\n", True),
                       ("    def unlink(self):\n        x = self._hook()\n", False),
                       ("    def _hook(self):\n        return super()._hook()\n", False)):    # only super(): no caller
        open(f, "w").write("class T:\n" + body)
        __import__("odoo_agent.verify_traps2", fromlist=["x"]).caller_sources.cache_clear()
        assert _callers_all_sudo(Six2(), "_hook") is want, body
fn = _ast.parse("def create(self, vals_list):\n    todo = []\n    for vals in vals_list:\n"
                "        if not vals.get('create_employee'):\n            continue\n        todo.append(vals)\n"
                "    if todo:\n        self.env['hr.employee'].create(todo)\n").body[0]
assert 8 in _own_link_guard_lines(fn, {"create_employee"})
with tempfile.TemporaryDirectory() as root:
    m = os.path.join(root, "base")
    os.makedirs(os.path.join(m, "security"))
    open(os.path.join(m, "security", "groups.xml"), "w").write(
        '<odoo><record id="group_everyone" model="res.groups"><field name="implied_by_ids" '
        'eval="[Command.link(ref(\'base.group_user\')), Command.link(ref(\'base.group_portal\'))]"/></record></odoo>')
    implied = _acl_and_groups(((m, "", "base", ""),))[2]
    assert "base.group_everyone" in _implied_closure(implied, "base.group_user")
# opt-ins: a field this module adds, set in the values by its own screens; a context key read into a name first
from odoo_agent.verify_traps2 import _caller_opt_in_lines  # noqa: E402
cls = _ast.parse("class P:\n    _inherit = 'purchase.order'\n    alternative_po_ids = fields.One2many('x', 'y')\n"
                 "    def write(self, vals):\n        if vals.get('alternative_po_ids'):\n"
                 "            self.env['purchase.order.group'].create({})\n        if vals.get('state'):\n"
                 "            self.env['purchase.order.group'].search([])\n"
                 "    def _check_create(self):\n        rid = self.env.context.get('active_repair_id')\n        if rid:\n"
                 "            self.env['repair.order'].browse(rid)\n").body[0]
w, c = [n for n in cls.body if isinstance(n, _ast.FunctionDef)]
assert _caller_opt_in_lines(w, cls) == {6}            # the module's own field; a core field (state) is every flow
assert _caller_opt_in_lines(c, cls) == {12}
print("ok")
