"""Run: python3 tests/test_history.py
A project folder without git whose card says `history: private`: odoo-agent keeps its own history of it outside the
folder, so odoo-check sees what changed since the last snapshot (a new view), not every old file, and nothing is
written in the folder. `history: none` (or no card line) keeps the whole-folder check.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "bin", "odoo-check")
AGENT = os.path.join(HERE, "..", "bin", "odoo-agent")
VIEW = ('<odoo>\n<record id="v{n}" model="ir.ui.view">\n<field name="name">x</field>\n<field name="model">res.partner</field>\n'
        '<field name="arch" type="xml">\n<form>\n<div class="oe_button_box" name="button_box">\n'
        '<button name="a" type="object" class="oe_stat_button" icon="{icon}"/>\n</div>\n</form>\n</field>\n</record>\n</odoo>\n')


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def run(cwd, tool, *args):
    r = subprocess.run([sys.executable, tool, *args], cwd=cwd, capture_output=True, text=True, env=ENV)
    return r.returncode, r.stdout + r.stderr


with tempfile.TemporaryDirectory() as root:
    root = os.path.realpath(root)
    ENV = dict(os.environ, HOME=root, ODOO_AGENT_CACHE=os.path.join(root, ".cache"),
               ODOO_AGENT_CARDS=os.path.join(root, "cards"))
    # the user's global git asks to sign every commit with a gpg that always fails: the private history ignores it
    write(root, ".gitconfig", "[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = false\n")
    write(root, "odoo-bin", "")
    write(root, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(root, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(root, "odoo/addons/base/models/p.py", "from odoo import fields, models\nclass P(models.Model):\n    _name = 'res.partner'\n"
          "class V(models.Model):\n    _name = 'ir.ui.view'\n    name = fields.Char()\n    model = fields.Char()\n"
          "    arch = fields.Text()\n")
    write(root, "addons/web/__manifest__.py", "{'name': 'web', 'depends': ['base']}")
    write(root, "addons/web/icons.py", "ICONS = {\n    'attach_money': {\n        'tags': []},\n}\n")
    proj = os.path.join(root, "custom")                                   # no git anywhere above
    write(proj, "srx/__manifest__.py", "{'name': 'srx', 'depends': ['web'], 'data': ['views/a.xml', 'views/b.xml']}")
    write(proj, "srx/__init__.py", "")
    write(proj, "srx/views/a.xml", VIEW.format(n=1, icon="fa-usd"))      # old code, already there
    card = write(root, "cards/srx.md", f"path: {proj}\nhistory: none\n\n# srx\n")

    code, out = run(proj, TOOL)                                            # none: the whole folder
    assert code == 1 and "a.xml:8: ERROR [icon] fa-usd" in out, out
    code, out = run(proj, AGENT, "history")
    assert "history: off" in out and "history: private" in out, out

    open(card, "w").write(f"path: {proj}\nhistory: private\n\n# srx\n")
    code, out = run(proj, AGENT, "history", "snapshot")                   # what a session start does
    assert code == 0 and "snapshot taken" in out, out
    assert sorted(os.listdir(proj)) == ["srx"], os.listdir(proj)          # nothing written in the folder
    code, out = run(proj, TOOL)                                            # nothing changed since
    assert "a.xml" not in out and "new module" not in out, out

    write(proj, "srx/views/b.xml", VIEW.format(n=2, icon="fa-usd"))      # the session adds a view
    write(proj, "nmod/__manifest__.py", "{'name': 'nmod', 'depends': ['web']}")  # and a whole new module
    code, out = run(proj, AGENT, "history")
    assert "2 file(s) changed" in out and "srx/views/b.xml" in out, out
    code, out = run(proj, AGENT, "impact")                                 # HEAD here is the snapshot, no commit
    assert "since the last snapshot (" in out and "since HEAD" not in out, out
    code, out = run(proj, TOOL)
    assert code == 1 and "b.xml:8: ERROR [icon] fa-usd" in out and "a.xml" not in out, out
    assert "nmod/__manifest__.py:1: WARN [tests] this new module" in out and "srx/__manifest__.py" not in out, out

    code, out = run(proj, AGENT, "history", "snapshot")
    code, out = run(proj, TOOL)
    assert "b.xml" not in out, out
print("ok")
