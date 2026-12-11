"""Run: python3 tests/test_odoo_check.py
Checks that each odoo-check rule fires and clean code passes (fake Odoo 19 checkout and git project).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile
from importlib.machinery import SourceFileLoader

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin")
TOOL = os.path.join(BIN, "odoo-check")


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def sh(cwd, *cmd):
    subprocess.run(cmd, cwd=cwd, check=True, capture_output=True)


OLD_MODEL = """from odoo import models, fields
class Order(models.Model):
    _inherit = 'res.partner'
    old_field = fields.Char()
    def old_one(self):
        return 1
    def old_two(self):
        return 2
"""

with tempfile.TemporaryDirectory() as src:
    os.environ["HOME"] = src  # odoo-where caches under ~/.cache: keep test caches out of the real one
    cards = os.path.join(src, "cards")
    os.environ["ODOO_AGENT_CARDS"] = cards  # no card yet: project-only rules must stay off
    os.makedirs(cards)
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (19, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "odoo/addons/base/models/p.py",
          "from odoo import models\nclass P(models.Model):\n    _name = 'res.partner'\n")
    proj = os.path.join(src, "project_19", "repo")
    mod = "my_mod"
    write(proj, f"{mod}/__manifest__.py", "{\n 'name': 'm',\n 'version': '19.0.1.0',\n 'depends': ['base'],\n 'data': [\n  'a.xml',\n  'b.xml',\n ],\n}\n")
    write(proj, f"{mod}/__init__.py", "from . import models\nfrom . import a\nfrom . import b\n")
    write(proj, f"{mod}/models/__init__.py", "from . import order\n")
    write(proj, f"{mod}/models/order.py", OLD_MODEL)
    write(proj, f"{mod}/views/v.xml", "<odoo>\n<tree string='old'/>\n</odoo>\n")
    sh(proj, "git", "init", "-q")
    sh(proj, "git", "-c", "user.email=t@t", "-c", "user.name=t", "add", ".")
    sh(proj, "git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
    sh(proj, "git", "update-ref", "refs/remotes/origin/main", "HEAD")   # the base is pushed: not this change

    # untouched committed code (it has a <tree> on 19) must NOT be reported
    r = subprocess.run([sys.executable, TOOL], cwd=proj, capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout == "odoo-check: no file to check (no change found here); pass files or a module folder\n", r.stdout

    # bad additions
    write(proj, f"{mod}/models/order.py", OLD_MODEL.replace("    def old_one", """    _sql_constraints = []
    partner = fields.Many2one('res.partnr', help='x')
    def new_mid(self):
        self.env.cr.commit()
        return self.env['sale.ordr'].read_group([], [], [])
    def create(self, vals):
        return super().create(vals)
    def old_two(self):
        return 'shadowed'
    def old_one""") + "    late_field = fields.Char(string='A — B')\n")
    write(proj, f"{mod}/views/v.xml", "<odoo>\n<tree string='old'/>\n<tree/>\n<field name='x' attrs=\"{}\"/>\n<xpath expr=\"//group[2]\" position=\"after\"/>\n</odoo>\n")
    write(proj, f"{mod}/security/ir.access.csv", "id,name\n")
    write(proj, f"{mod}/__manifest__.py", "{\n 'name': 'm',\n 'version': '19.0.1.1',\n 'depends': ['base'],\n 'data': [\n  'new.xml',\n  'a.xml',\n  'b.xml',\n ],\n}\n")
    write(proj, f"{mod}/__init__.py", "from . import models\nfrom . import new\nfrom . import a\nfrom . import b\n")
    out = subprocess.run([sys.executable, TOOL], cwd=proj, capture_output=True, text=True).stdout
    for rule in ["[sql_constraints]", "[read_group]",
                 "comodel 'res.partnr'", "model 'sale.ordr'", "[tree]", "[attrs]", "[version]",
                 "[commit]", "[create-multi]", "[xpath-position]", "[access-csv]",
                 "[duplicate] method 'old_two' is defined twice"]:
        assert rule in out, f"missing {rule}\n{out}"
    for rule in ["[placement]", "[mid-list]", "[ticket]", "[dash]", "[help]"]:      # house rules: opt-in per project card (help too)
        assert rule not in out, f"project-only {rule} fired without a card\n{out}"

    # a card that opts in turns the project-only rules on
    write(cards, "p.md", f"path: {proj}\nrules: placement,mid-list,ticket,dash,banner,migration,help\n\n# p\n")
    out = subprocess.run([sys.executable, TOOL], cwd=proj, capture_output=True, text=True).stdout
    for rule in ["[placement] new method 'new_mid'", "[placement] new field", "new data entry inserted mid-list", "[dash]",
                 "inserted mid-file", "[ticket] new method 'new_mid'", "[help] new field 'late_field'"]:
        assert rule in out, f"missing {rule}\n{out}"
    assert out.count("[tree]") == 1, out  # only the added <tree>, not the committed one
    assert "'partner' has no help" not in out, out

    # clean additions: appended at the end, help=, ticket comment
    sh(proj, "git", "checkout", "-q", ".")
    os.remove(os.path.join(proj, mod, "security", "ir.access.csv"))
    write(proj, f"{mod}/models/order.py", OLD_MODEL.replace("    def old_one", "    # Ticket #1 (x): why\n    new_field = fields.Char(help='h')\n    def old_one")
          + "    # Ticket #1 (x): why\n    def new_last(self):\n        return self.env['res.partner']\n"
          # a property's getter and @x.setter share the name by design: no [duplicate]
          + "    # Ticket #1 (x): why\n    @property\n    def loan(self):\n        return 1\n"
          + "    # Ticket #1 (x): why\n    @loan.setter\n    def loan(self, value):\n        self.x = value\n")
    write(proj, f"{mod}/__init__.py", "from . import models\nfrom . import a\nfrom . import b\nfrom . import new\n")
    r = subprocess.run([sys.executable, TOOL], cwd=proj, capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout == "odoo-check: 2 files of 1 module checked, no finding\n", r.stdout

    # a <tree> view is named
    write(proj, f"{mod}/views/v.xml", "<odoo>\n<tree/>\n</odoo>\n")
    r = subprocess.run([sys.executable, TOOL, os.path.join(proj, mod, "views", "v.xml")], cwd=proj, capture_output=True, text=True)
    assert "[tree]" in r.stdout, (r.returncode, r.stdout, r.stderr)

oc = SourceFileLoader("oc", TOOL).load_module()
lines = ["x", "# Ticket #12: why", "a = 1", "b = 2"]
assert oc.has_ticket(lines, {2, 3, 4}, 4)
assert not oc.has_ticket(["x", "y", "a = 1"], {3}, 3)
print("ok")

# --help prints the usage (it used to run a check of a file named --help and report "no finding")
import subprocess as _sp, sys as _sys, os as _os  # noqa: E401,E402
_r = _sp.run([_sys.executable, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "bin", "odoo-check"), "--help"],
             capture_output=True, text=True, timeout=60)
assert _r.returncode == 0 and _r.stdout.startswith("odoo-check: catch Odoo mistakes") and "checked" not in _r.stdout, _r.stdout
print("ok: odoo-check --help")

# outside a project: an option it does not have was read as a file (`--source ~/odoo20` checked ALL of Odoo 20 for
# minutes), a missing file crashed with a traceback; --source names the checkout, else the one chosen in config.json
# for the manifest's version
import json as _json, tempfile as _tf  # noqa: E401,E402
_tool = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "bin", "odoo-check")
with _tf.TemporaryDirectory() as _d:
    _mod = _os.path.join(_d, "mods", "demo")
    _os.makedirs(_mod)
    open(_os.path.join(_mod, "__manifest__.py"), "w").write("{'name': 'demo', 'version': '20.0.1.0.0'}\n")
    for _args, _want in ((["--bogus", "demo"], "unknown option --bogus"), (["nope.py"], "no such file or folder: nope.py"),
                         (["--source", _d, "demo"], "no odoo-bin there")):
        _r = _sp.run([_sys.executable, _tool] + _args, cwd=_os.path.dirname(_mod), capture_output=True, text=True, timeout=60)
        assert _r.returncode != 0 and _want in _r.stderr and "Traceback" not in _r.stderr, (_args, _r.stderr)
    _src = _os.path.join(_d, "odoo20")
    _os.makedirs(_src)
    open(_os.path.join(_src, "odoo-bin"), "w").write("")
    _cfg = _os.path.join(_os.environ["HOME"], ".config", "odoo-agent")
    _os.makedirs(_cfg, exist_ok=True)
    _old = open(_os.path.join(_cfg, "config.json")).read() if _os.path.exists(_os.path.join(_cfg, "config.json")) else None
    open(_os.path.join(_cfg, "config.json"), "w").write(_json.dumps({"odoo": {"20": _src}}))
    try:
        _sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), ".."))
        from odoo_agent import project as _p
        assert _p.find_source(_mod) == _src, _p.find_source(_mod)                    # the module folder
        assert _p.find_source(_os.path.dirname(_mod)) == _src                          # a folder of modules
        _os.environ["ODOO_AGENT_SOURCE"] = _d                                           # --source wins (no odoo-bin: none)
        assert _p.find_source(_mod) is None
        _os.environ["ODOO_AGENT_SOURCE"] = _src
        assert _p.find_source(_mod) == _src
    finally:
        _os.environ.pop("ODOO_AGENT_SOURCE", None)
        if _old is None:
            _os.remove(_os.path.join(_cfg, "config.json"))
        else:
            open(_os.path.join(_cfg, "config.json"), "w").write(_old)
print("ok: odoo-check outside a project")
