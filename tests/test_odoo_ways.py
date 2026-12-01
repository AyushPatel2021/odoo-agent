"""Run: python3 tests/test_odoo_ways.py
The Odoo patterns the access and field checks follow on Odoo's own code, each proven by running the step as the real
users: cache calls read nothing; a stored or compute_sudo compute runs as superuser; a method never called on its model
does not run (calls inside methods that never run do not count); a step that refuses everyone outside a group first
limits its users to it; a wizard helper inherited from another module still opens a dialog; the verified list only
applies inside the checkout; Odoo's own test modules are not portal findings.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import re
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_traps2 as t  # noqa: E402
from odoo_agent.odoo_verdicts import ACCESS, verified  # noqa: E402
from odoo_agent import verify_odoo_facts  # noqa: E402

# cache calls touch no record
body = "self.env['product.value'].invalidate_model()\nself.env['product.value'].search([])\n"
ms = list(re.finditer(r"env\['product\.value'\]", body))
assert not t._reads_at(body, ms[0]) and t._reads_at(body, ms[1])


class Ix:
    paths = ()

    def __init__(self, src, rows=()):
        self.src, self.rows = src, rows

    def q(self, sql, args=()):
        return [r for r in self.rows if args and r[0] == args[-1] or not args]


with tempfile.TemporaryDirectory() as src:
    def put(rel, text):
        p = os.path.join(src, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(text)
        for f in (t.never_runs_on, t._step_guard_at, t._defs_anywhere, t.caller_sources):
            f.cache_clear()
    # never called on its model: no call at all; a call only inside a method that never runs; a call on another model
    put("addons/a/models/s.py", "class S(models.Model):\n    _name = 'x.s'\n    move_id = fields.Many2one('account.move')\n"
        "    def _dead(self):\n        return self._helper()\n    def _helper(self):\n        return self.nope\n"
        "    def action_go(self):\n        return self._live()\n    def _live(self):\n        return 1\n")
    put("addons/a/views/v.xml", '<odoo><button name="action_go" type="object"/></odoo>')
    ix = Ix(src)
    k = t._ix_key(ix)
    assert t.never_runs_on(src, "_dead", "x.s", k) and t.never_runs_on(src, "_helper", "x.s", k)
    assert not t.never_runs_on(src, "_live", "x.s", k) and not t.never_runs_on(src, "action_go", "x.s", k)
    # a step that refuses everyone outside a group first
    put("addons/acc/models/m.py", "class M(models.Model):\n    _name = 'account.move'\n    def _post(self, soft=True):\n"
        "        if not self.env.su and not self.env.user.has_group('account.group_account_invoice'):\n"
        "            raise AccessError('no')\n        return self\n")
    assert t._step_guard_at(src, "account.move", "_post")[0] == "account.group_account_invoice"
    assert t._step_guard_at(src, "account.move", "_other") is None
    # an inherited wizard helper that builds the dialog's action
    put("addons/rep/wizard/w.py", "class W(models.TransientModel):\n    _name = 'x.wiz'\n    def _open_submission_wizard(self, r):\n"
        "        return self.create({})._get_records_action(target='new')\n")
    assert "_get_records_action" in t._defs_anywhere(src, "_open_submission_wizard")

# stored computes and compute_sudo=True run as superuser; a plain compute does not
rows = [("allowed", "allowed = fields.Many2many(compute='_compute_allowed')"), ("allowed", "allowed = fields.Many2many(compute_sudo=True)"),
        ("count", "count = fields.Integer(compute='_compute_count')"),
        ("total", "total = fields.Float(compute='_compute_total', store=True)")]


class Ix2:
    paths = ()
    src = None

    def q(self, sql, args=()):
        if "like" in sql:
            return [(n, c) for n, c in rows if args[-1].strip("%") in c]
        return [(c,) for n, c in rows if n == args[-1]]
assert t._compute_as_root(Ix2(), "x", "_compute_allowed") and t._compute_as_root(Ix2(), "x", "_compute_total")
assert not t._compute_as_root(Ix2(), "x", "_compute_count")

# the verified list applies to Odoo's own code only, not to a project module of the same name
key = next(iter(ACCESS))
import subprocess  # noqa: E402
with tempfile.TemporaryDirectory() as src:
    core = os.path.join(src, "addons", key[0])
    proj = os.path.join(src, "project_20", key[0])                    # a project inside the checkout folder
    for m in (core, proj):
        os.makedirs(m)
        open(os.path.join(m, "__manifest__.py"), "w").write("{}")
    subprocess.run(["git", "init", "-q", src], check=True)
    subprocess.run(["git", "-C", src, "add", "addons"], check=True)
    assert verified(ACCESS, *key, moddir=core, src=src)
    assert not verified(ACCESS, *key, moddir=proj, src=src)

# Odoo's own test modules are not portal-write findings
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "test_portal_x")
    os.makedirs(os.path.join(m, "security"))
    open(os.path.join(m, "__manifest__.py"), "w").write("{'name': 't', 'category': 'Hidden'}")
    L = ["id,name,model_id,group_id/id,operation,domain", "a,a,x.y,base.group_portal,crud,"]
    import odoo_agent.verify_module as vm
    keep = vm.is_new_module
    vm.is_new_module = lambda mo: True
    try:
        assert verify_odoo_facts.check_portal_write(os.path.join(m, "security", "ir.access.csv"), L, {2}, m) == []
        n = os.path.join(d, "x_portal")
        os.makedirs(os.path.join(n, "security"))
        open(os.path.join(n, "__manifest__.py"), "w").write("{'name': 'x'}")
        assert verify_odoo_facts.check_portal_write(os.path.join(n, "security", "ir.access.csv"), L, {2}, n), "a module's own grant still fires"
    finally:
        vm.is_new_module = keep
print("ok")
