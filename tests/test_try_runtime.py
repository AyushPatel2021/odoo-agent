"""Run: python3 tests/test_try_runtime.py
try / test / screens at run time: our own ui engine is stopped before a run on its database, the cron note asks no
question, screens keep inside the MCP budget.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import contextlib
import io
import signal
import sys
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_try, cmd_ui  # noqa: E402

# F7: the ui engine open on the database try writes made try fail with LockNotAvailable: it is stopped first, and said
sb = object.__new__(cmd_try.Sandbox)
sb.tool, sb.mod, sb.template, sb.db, sb.moddir = "try", "m", "scratch19", "odoo19-test-db", "/nonexistent/m"
sb.old, sb.tmp, sb.on_card = {}, None, "odoo19-test-db"
stopped, err = [], io.StringIO()
with mock.patch.object(cmd_ui, "running", lambda db: {"pid": 4242} if db == "odoo19-test-db" else None), \
        mock.patch.object(cmd_ui, "stop", lambda db: stopped.append(db) or True), contextlib.redirect_stderr(err):
    sb._enter()
for s, h in sb.old.items():
    signal.signal(s, h)
os.rmdir(sb.tmp)
assert stopped == ["odoo19-test-db"], stopped
assert "stopped odoo-agent's own ui engine on odoo19-test-db (pid 4242)" in err.getvalue(), err.getvalue()
print("F7: own ui engine stopped first")

# G2: a scheduled job that changed nothing on a record set to its domain is not a question in the notes (the agent
# ignored it; an IT asset job acts only when the company has a maintenance team, which try cannot know)
import json  # noqa: E402
res = {"stages": [["cron IT check", "ok", ""]], "norecord": [], "skipped": [], "noaccess": [], "outcomes": [],
       "touched": {"IT check": 0, "Old one": 0},
       "jobs": {"IT check": {"model": "maintenance.equipment", "set": ["asset_state = assigned"], "changed": []}}}


class FakeRun:
    mod, moddir, template = "m", "/nonexistent/m", "scratch19"

    def left(self):                                   # no time left: the steps after the smoke run are skipped
        return 0

    def odoo(self, *_a, **_k):
        return 0, "TRY_RESULT " + json.dumps(res), False

    def left(self):
        return 0


with mock.patch.object(cmd_try, "install", lambda sb: (True, [], "")), \
        mock.patch("builtins.open", mock.mock_open(read_data="__MOD__")):
    probs, notes = cmd_try.run_try(FakeRun())
assert not any("?" in n for n in notes) and not probs, (probs, notes)
print("G2: no question in the cron notes")

# try's own run stopping between steps (a deleted record reused after a 'remove' button) is said as try's, with the step
# it was after: a build read 'not in your module: look at what your code passed it' and searched the cache for the cause
_tb = ("TRY_STAGE view m.view_form\nTRY_STAGE button m.mapping.action_remove_mapping\nTraceback (most recent call last):\n"
       '  File "<string>", line 200, in <module>\n  File "/odoo/orm/fields.py", line 1886, in __get__\n'
       "odoo.exceptions.MissingError: Record does not exist or has been deleted.\n")


class CrashRun(FakeRun):
    def odoo(self, *_a, **_k):
        return 1, _tb, False


with mock.patch.object(cmd_try, "install", lambda sb: (True, [], "")), \
        mock.patch.object(cmd_try, "public_routes", lambda m: []), \
        mock.patch("builtins.open", mock.mock_open(read_data="__MOD__")):
    probs, notes = cmd_try.run_try(CrashRun())
_p = [p for p in probs if "MissingError" in p]
assert _p and "in try's own run after the step 'button m.mapping.action_remove_mapping'" in _p[0] \
    and "look at what your code passed it" not in _p[0], probs
print("try's own stop named with its step")

# A11: screens keeps inside its budget (MCP: about 140 s): the screens past it are named with how to open them
import shutil  # noqa: E402
import tempfile  # noqa: E402
from odoo_agent import cmd_screens  # noqa: E402
clock = [0]


class FakeSb:
    db, paths, py, careful, budget = "try_x", "", "python3", False, None

    def __init__(self, moddir, budget, tool, on_card):
        FakeSb.budget = budget

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def left(self):
        return FakeSb.budget - clock[0]

    def odoo(self, *a, **k):
        return 0, "", False


def fake_call(engine, cmd, args, db=None):
    clock[0] += 70                                    # each screen costs 70 s here
    return {}


said = {}
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "it_asset")
    os.makedirs(m)
    open(os.path.join(m, "__manifest__.py"), "w").write("{}")
    with mock.patch.object(cmd_try, "Sandbox", FakeSb), mock.patch.object(cmd_try, "rule", lambda *a: "always"), \
            mock.patch.object(shutil, "which", lambda x: "/usr/bin/" + x), \
            mock.patch.object(cmd_try, "db_choice", lambda *a: (False, None)), \
            mock.patch.object(cmd_try.live, "psql", lambda *a: "installed"), \
            mock.patch("odoo_agent.disk_cache.readable", lambda p: os.path.join(d, p)), \
            mock.patch.object(cmd_ui, "screens_of", lambda md: [("A", "m.a"), ("B", "m.b"), ("C", "m.c"), ("D", "m.d")]), \
            mock.patch.object(cmd_ui, "call", fake_call), mock.patch.object(cmd_ui, "stop", lambda db: None), \
            mock.patch.object(cmd_try, "say", lambda tool, sb, probs, notes: said.update(probs=probs) or 1):
        cmd_screens.run([m, "--budget", "140"])
assert FakeSb.budget == 140, FakeSb.budget
assert clock[0] == 140, clock                       # two opened, the other two not started past the budget
assert any("not opened within the 140 s budget (2 screens): m.c, m.d" in p and "do=check" in p for p in said["probs"]), said
print("A11: screens keep inside the budget and name the rest")

# portal pages are looked at on the engine's own rolled-back server: on the user's running server each came back
# 'add --own', which the MCP tool cannot pass
for portal, want in ((False, False), (True, True)):
    said.clear()
    clock[0] = 0
    cmd_ui.OWN = False
    pages = [("A", "m.a")] + ([("My claims", "/my/claims")] if portal else [])
    with tempfile.TemporaryDirectory() as d:
        m = os.path.join(d, "it_asset")
        os.makedirs(m)
        open(os.path.join(m, "__manifest__.py"), "w").write("{}")
        with mock.patch.object(cmd_try, "Sandbox", FakeSb), mock.patch.object(cmd_try, "rule", lambda *a: "always"), \
                mock.patch.object(shutil, "which", lambda x: "/usr/bin/" + x), \
                mock.patch.object(cmd_try, "db_choice", lambda *a: (False, None)), \
                mock.patch.object(cmd_try.live, "psql", lambda *a: "installed"), \
                mock.patch("odoo_agent.disk_cache.readable", lambda p: os.path.join(d, p)), \
                mock.patch.object(cmd_ui, "screens_of", lambda md, pages=pages: pages), \
                mock.patch.object(cmd_ui, "call", lambda *a, **k: {}), mock.patch.object(cmd_ui, "stop", lambda db: None), \
                mock.patch.object(cmd_try, "say", lambda tool, sb, probs, notes: said.update(notes=notes) or 1):
            cmd_screens.run([m, "--budget", "140"])
    assert cmd_ui.OWN is want and any("own server" in n for n in said["notes"]) is want, (portal, cmd_ui.OWN, said)
cmd_ui.OWN = False
print("screens use the engine's own server for portal pages")

# G1: a wizard is opened through the button that launches it, with the context the web client gives it (the button's
# context, active_model / active_id / active_ids, the action's own context), not EMPTY ("Please select at least one
# asset to assign" was counted as a fine refusal and the assign / return / repair flows never ran)
import ast  # noqa: E402
from xml.etree import ElementTree as etree  # noqa: E402
src = open(os.path.join(os.path.dirname(cmd_try.SMOKE), "try_smoke_user.py")).read()
ns = {"re": __import__("re"), "fields": mock.Mock(), "safe_eval": lambda e, c: eval(e, {}, dict(c)), "models": mock.Mock(BaseModel=type(None).__class__)}
tree = ast.parse(src)
exec(compile(ast.Module([n for n in tree.body if isinstance(n, ast.FunctionDef)
                         and n.name in ("field_values", "shows", "opened_action")], []), "x", "exec"), ns)


class Rec:
    id, ids, _fields = 7, [7], {"asset_state": mock.Mock(type="selection")}
    asset_state = "assigned"

    def __getitem__(self, k):
        return getattr(self, k)

    def with_context(self, ctx):
        self.ctx = ctx
        return self

    def action_open_return_wizard(self):
        return {"type": "ir.actions.act_window", "res_model": "it.asset.return.wizard", "target": "new",
                "context": {"active_ids": self.ids, "default_asset_ids": self.ids}}


ns["env"] = mock.MagicMock(uid=2, context={"lang": "en_US"})
ns["env"].__contains__.return_value = True
ns["env"].__getitem__.return_value = mock.Mock(_transient=True)
b = etree.fromstring('<button name="action_open_return_wizard" type="object" context="{\'action_type\': \'damaged\'}" '
                     'invisible="asset_state != \'assigned\'"/>')
rec = Rec()
assert ns["shows"](rec, b)
rec.asset_state = "available"
assert not ns["shows"](rec, b), "the button is hidden on an available asset: not that record"
wmodel, ctx, view = ns["opened_action"]("maintenance.equipment", b, rec)
assert wmodel == "it.asset.return.wizard" and rec.ctx == {"action_type": "damaged"}, (wmodel, rec.ctx)
assert ctx == {"lang": "en_US", "action_type": "damaged", "active_model": "maintenance.equipment", "active_id": 7,
               "active_ids": [7], "default_asset_ids": [7]}, ctx
assert "Form(uenv[wmodel].with_context(ctx), view=view)" in src and "form.save()" in src   # web_save, like the browser
print("G1: a wizard opens from its button with the button's context")

# G1 follow-up: the wizard runs once per value of a field that chooses its branch; a branch that reads a readonly
# field the form showed but did not send (no force_save, filled by an onchange) is a problem that names the field
# (user point 4: "Reassign to Previous Holder" with previous_holder_id empty after the browser's save)
import contextlib as _cl  # noqa: E402


class ValidationError(Exception):
    pass


class FakeForm:
    def __init__(self, model, view=None):
        tree = etree.fromstring('<form><field name="restore_choice"/><field name="previous_holder_id" readonly="1"/>'
                                '<button name="action_confirm" type="object"/></form>')
        object.__setattr__(self, "_view", {"tree": tree, "fields": {
            "restore_choice": {"type": "selection", "selection": [("available", "A"), ("previous_holder", "P")]},
            "previous_holder_id": {"type": "many2one", "relation": "hr.employee"}}})
        object.__setattr__(self, "_values", {"restore_choice": "available", "previous_holder_id": False})

    def _get_modifier(self, n, mod):
        return mod == "readonly" and n == "previous_holder_id"

    def __setattr__(self, n, v):
        self._values[n] = v
        if n == "restore_choice":                     # the onchange fills the readonly field
            self._values["previous_holder_id"] = 4 if v == "previous_holder" else False

    def save(self):
        vals = dict(self._values, previous_holder_id=False)      # readonly without force_save: not sent

        class Wiz(dict):
            def with_context(self, ctx):
                return self

            def action_confirm(self):
                if self["restore_choice"] == "previous_holder" and not self["previous_holder_id"]:
                    raise ValidationError("The target employee is inactive or not selected for reassignment.")
        return Wiz(vals)


env2 = mock.MagicMock()
env2.cr.savepoint = _cl.nullcontext
g = {"re": __import__("re"), "traceback": __import__("traceback"), "Form": FakeForm, "env": env2,
     "uenv": mock.MagicMock(), "UserError": ValidationError, "ValidationError": ValidationError,
     "_Undo": type("_Undo", (Exception,), {}), "rec_cache": {}, "out": [], "outcomes": [], "driven": set(),
     "wizards": set(), "branches": {}, "ok_once": set(), "fill": lambda form: None}
exec(compile(ast.Module([n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("unsent", "drive")], []),
             "x", "exec"), g)
opener = lambda: ("it.asset.complete.repair.wizard", {}, False)     # noqa: E731
assert g["drive"]("wizard opened by Complete Repair", opener, "Laptop", keep=False) is None and not g["outcomes"]
assert g["branches"]["wizard opened by Complete Repair"] == [("restore_choice", ["previous_holder"])], g["branches"]
assert g["drive"]("wizard opened by Complete Repair", opener, "Laptop", ("restore_choice", "previous_holder")) is None
assert len(g["outcomes"]) == 1 and "restore_choice = previous_holder" in g["outcomes"][0] \
    and "previous_holder_id, readonly without force_save" in g["outcomes"][0], g["outcomes"]
# the same view with force_save="1": the value is sent, nothing to say
FakeForm.save = lambda self: type("W", (dict,), {"with_context": lambda s, c: s, "action_confirm": lambda s: None})(self._values)
g["outcomes"].clear()
assert g["drive"]("wizard opened by Complete Repair", opener, "Laptop", ("restore_choice", "previous_holder")) is None
assert not g["outcomes"], g["outcomes"]
# a wizard the module opens from a MENU is opened with its action's context, not left to the empty open
assert 'for act in ours("ir.actions.act_window"):\n    if act.target != "new"' in src and "from_menu" in src
print("G1: one pass per branch value; a readonly field the save dropped is named")

# a crash on a NOT NULL column of a line the form lists readonly without force_save names that field (the convert
# wizard's equipment_id: the save did not send it)
class LineForm(FakeForm):
    def __init__(self, model, view=None):
        super().__init__(model, view)
        sub = etree.fromstring('<list><field name="equipment_id" readonly="1"/><field name="serial_no"/></list>')
        self._view["fields"]["line_ids"] = {"type": "one2many", "relation": "it.asset.convert.wizard.line",
                                            "edition_view": {"tree": sub}}

    def save(self):
        raise RuntimeError('null value in column "equipment_id" of relation "it_asset_convert_wizard_line" violates '
                           'not-null constraint')


g["Form"], g["out"] = LineForm, []
g["drive"]("wizard opened by the menu action Convert", opener, "(no record)")
assert g["out"] and g["out"][0][1] == "crash" and "equipment_id on its it.asset.convert.wizard.line lines" in g["out"][0][0], g["out"]
print("G1: a NOT NULL crash names the readonly line field the save dropped")
