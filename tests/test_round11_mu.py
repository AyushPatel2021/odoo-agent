"""Run: python3 tests/test_round11_mu.py
maybe-unbound, round 11: one elif chain of `X == 'a'` links with no else is a dispatch over a closed set of modes
(calendar alarm interval, the invoice move types the send flow lets through): quiet. It still fires when X is a known
selection with a value the links miss, when an else sets nothing, and for chains that are not one constant dispatch.
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import index, verify_runtime as vr  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def mu(body, ix=None):
    L = body.splitlines()
    return [g[0] for g in vr.check_maybe_unbound(L, set(range(1, len(L) + 1)), ast.parse(body), ix)]


# calendar_event.py: interval = alarm.interval; if 'days' / elif 'hours' / elif 'minutes'; read after
CH = ("def f(alarm):\n    interval = alarm.interval\n    if interval == 'days':\n        d = 1\n"
      "    elif interval == 'hours':\n        d = 2\n    elif interval in ('minutes', 'm'):\n        d = 3\n    print(d)\n")
assert mu(CH) == []
assert mu(CH.replace("    print(d)\n", "    else:\n        pass\n    print(d)\n")) == [11]      # else sets nothing
assert mu(CH.replace("    elif interval == 'hours':\n        d = 2\n", "    elif interval == 'hours':\n        pass\n")) == [9]
assert mu(CH.replace("elif interval == 'hours'", "elif alarm.other == 'hours'")) == [9]          # two subjects
assert mu(CH.replace("elif interval == 'hours'", "elif interval")) == [9]                         # a truthiness link
# a single if is no dispatch
assert mu("def f(m):\n    if m == 'a':\n        d = 1\n    print(d)\n") == [4]
print("ok: maybe-unbound: constant elif dispatch")

# a known required selection the chain does not cover still fires
with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/mu_mod/__manifest__.py", "{'name': 'mu_mod', 'depends': ['base']}")
    write(src, "addons/mu_mod/models/rs.py", "from odoo import fields, models\nclass RS(models.Model):\n"
          "    _name = 'mu.ruleset'\n    mode = fields.Selection([('max', 'Max'), ('sum', 'Sum'), ('avg', 'Avg')],"
          " required=True)\n")
    write(src, "addons/mu_mod/models/rule.py", "from odoo import fields, models\nclass R(models.Model):\n"
          "    _name = 'mu.rule'\n    ruleset_id = fields.Many2one('mu.ruleset', required=True)\n")
    subprocess.run(["git", "init", "-q", src])
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)
    head = "from odoo import api, fields, models\nclass R(models.Model):\n    _inherit = 'mu.rule'\n"
    SEL = head + ("    def f(self):\n        self.ensure_one()\n        if self.ruleset_id.mode == 'max':\n"
                  "            r = 1\n        elif self.ruleset_id.mode == 'sum':\n            r = 2\n        return r\n")
    assert mu(SEL, ix) == [10]                                        # 'avg' reaches the read unset
    assert mu(SEL.replace("== 'sum':", "in ('sum', 'avg'):"), ix) == []
print("ok: maybe-unbound: a selection value the chain misses still fires")
