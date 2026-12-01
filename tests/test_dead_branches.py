"""Run: python3 tests/test_dead_branches.py
A read in a branch that cannot run is no finding: a branch on a parameter no caller passes (it keeps its default), or a
branch skipped by a context key the method sets on self first. A button whose steps change the field's model anyway
refuses a group that may not change it before any field read matters (groups-field _writes).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent.verify_traps2 import dead_lines  # noqa: E402
from odoo_agent.verify_grants import _writes  # noqa: E402

cancel = '''    def _cancel(self, no_access=True):
        for item in self:
            item.write({'state': 'canceled'})
            item.sudo().write({'token': new_token() if no_access else
                               item.token})
'''
assert dead_lines(cancel, 10, ("    def cancel(self):\n        self.item_ids._cancel()\n",)) == {14}
assert dead_lines(cancel, 10, ("    def x(self):\n        self.item_ids._cancel(False)\n",)) == set()          # passed
assert dead_lines(cancel, 10, ("    def x(self):\n        self.item_ids._cancel(no_access=False)\n",)) == set()
assert dead_lines(cancel, 10, ("    def x(self, **kw):\n        self.item_ids._cancel(**kw)\n",)) == set()      # unknown
assert dead_lines(cancel, 10, ()) == set()                                                              # no caller known

write = '''    def write(self, vals):
        self = self.with_context(skip_calendar=True)
        res = super().write(vals)
        if 'calendar_id' in vals and not self.env.context.get('skip_calendar'):
            leaves = self.leave_ids.filtered(lambda l: l.old_field != 'hour')
        if not self.env.context.get('other_key'):
            self.name
        return res
'''
assert dead_lines(write, 1) == {5}                     # the skipped branch only; the other key's branch runs

assert _writes([("x.link", "def _get_token(self):\n    for link in self:\n        link.access_token = fetch()\n")], {"x.link"})
assert _writes([("x.link", "def f(self):\n    self.write({'a': 1})\n")], {"x.link"})
assert not _writes([("x.link", "def f(self):\n    return self.access_token == other\n")], {"x.link"})
assert not _writes([("x.journal", "def f(self):\n    self.write({'a': 1})\n")], {"x.link"})       # another model
print("ok")
