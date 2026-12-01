"""Run: python3 tests/test_outside_layouts.py
Projects kept outside the Odoo checkout, enterprise kept beside it: an enterprise folder next to the checkout is core
(it was listed as "project", so its overrides read as the project's own), `why` prints a project file's real path (it
printed it relative to the checkout: ../../elsewhere/...), and odoo-check run from a sub folder of a module in a folder
without git checks that module (it found "no file to check").
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import cmd_screens, cmd_try, cmd_why, project  # noqa: E402


def write(root, rel, body=""):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


with tempfile.TemporaryDirectory() as root:
    root = os.path.realpath(root)
    src = os.path.join(root, "workspace", "odoo_19")
    write(src, "odoo-bin")
    write(src, "odoo/release.py", "version_info = (19, 0, 0, 'final', 0, '')\n")
    ent = os.path.join(root, "workspace", "odoo19_enterprise")
    write(ent, "web_enterprise/__manifest__.py", "{'name': 'web_enterprise'}")
    proj = os.path.join(root, "workspace", "odoo19_repo", "shop-portal")
    write(proj, "my_mod/__manifest__.py", "{'name': 'm', 'depends': ['base'], 'data': ['views/v.xml']}")
    write(proj, "my_mod/views/v.xml", '<odoo>\n<record id="my_action" model="ir.actions.act_window">\n'
                                       '<field name="res_model">res.partner</field>\n</record>\n</odoo>\n')

    # 1. enterprise beside the checkout is core; the project folder and an in-checkout enterprise keep their kind
    assert project.is_core(ent, src)
    assert not project.is_core(proj, src)
    assert project.is_core(os.path.join(src, "enterprise_19"), src)

    # 2. why locates a record of an outside project by its real path, not ../../ from the checkout
    where = cmd_why.locate("my_mod.my_action", [proj], src)
    assert where == os.path.join(proj, "my_mod", "views", "v.xml") + ":2", where

    # 3. odoo-check from a sub folder of a module (no git anywhere) checks that module
    env = dict(os.environ, HOME=root, ODOO_AGENT_CARDS=os.path.join(root, "cards"))
    os.makedirs(os.path.join(root, "cards"))
    r = subprocess.run([sys.executable, os.path.join(HERE, "..", "bin", "odoo-check")], cwd=os.path.join(proj, "my_mod", "views"),
                       capture_output=True, text=True, env=env)
    out = r.stdout + r.stderr
    assert "no file to check" not in out and "1 module" in out, out

    # 5. where <JS class>: no model, but it exists; an unknown name stays NOT FOUND
    write(src, "addons/web/__manifest__.py", "{'name': 'web', 'depends': ['base']}")
    write(src, "addons/web/static/src/list_controller.js", "export class ListController extends Component {}\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    tool = os.path.join(HERE, "..", "bin", "odoo-agent")
    out = subprocess.run([sys.executable, tool, "where", "ListController"], cwd=src, capture_output=True, text=True, env=env)
    assert "is no model: it is a JS name in web" in out.stdout and "Do not invent" not in out.stdout, out.stdout + out.stderr
    out = subprocess.run([sys.executable, tool, "where", "NoSuchThing"], cwd=src, capture_output=True, text=True, env=env)
    assert "NOT FOUND" in out.stdout, out.stdout + out.stderr

# 4. the template's missing modules are not the module's install failure, in try and in screens alike
LOG = ("2026-10-30 06:55:15,880 1 ERROR db odoo.modules.loading: Some modules are not loaded, some dependencies or "
       "manifest may be missing: ['other_cr']\n")
assert cmd_try.own_errors(cmd_try.records(LOG), "my_mod") == []
assert cmd_try.own_errors(cmd_try.records(LOG.replace("other_cr", "my_mod")), "my_mod")
assert "own_errors(" in open(cmd_screens.__file__).read()

print("ok")
