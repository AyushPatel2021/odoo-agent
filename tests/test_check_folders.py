"""Run: python3 tests/test_check_folders.py
odoo-check outside git: a folder argument checks every file of it, a bare run checks every module under the folder
(both used to print nothing, read as "clean"), and a clean run says what it checked. odoo_verify (MCP) too.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "bin", "odoo-check")
sys.path.insert(0, os.path.join(HERE, ".."))

VIEW = ('<odoo>\n<record id="v" model="ir.ui.view">\n<field name="name">x</field>\n<field name="model">res.partner</field>\n'
        '<field name="arch" type="xml">\n<form>\n<button name="a" type="object" class="oe_stat_button" icon="{}"/>\n'
        '</form>\n</field>\n</record>\n</odoo>\n')


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def run(cwd, *args):
    r = subprocess.run([sys.executable, TOOL, *args], cwd=cwd, capture_output=True, text=True, env=ENV)
    return r.returncode, r.stdout + r.stderr


with tempfile.TemporaryDirectory() as root:
    root = os.path.realpath(root)
    ENV = dict(os.environ, HOME=root, ODOO_AGENT_CACHE=os.path.join(root, ".cache"),
               ODOO_AGENT_CARDS=os.path.join(root, "cards"))
    os.makedirs(os.path.join(root, "cards"))
    write(root, "odoo-bin", "")
    write(root, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(root, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(root, "odoo/addons/base/models/p.py", "from odoo import fields, models\nclass P(models.Model):\n    _name = 'res.partner'\n"
          "class V(models.Model):\n    _name = 'ir.ui.view'\n    name = fields.Char()\n    model = fields.Char()\n"
          "    arch = fields.Text()\n")
    write(root, "addons/web/__manifest__.py", "{'name': 'web', 'depends': ['base']}")
    write(root, "addons/web/icons.py", "ICONS = {\n    'attach_money': {\n        'tags': []},\n}\n")
    proj = os.path.join(root, "custom")                                   # no git anywhere above
    write(proj, "srx/__manifest__.py", "{'name': 'srx', 'depends': ['web'], 'data': ['views/a.xml']}")
    write(proj, "srx/__init__.py", "")
    write(proj, "srx/tests/__init__.py", "from . import test_a\n")
    write(proj, "srx/tests/test_a.py", "from odoo.tests import TransactionCase\n\n\nclass TestA(TransactionCase):\n"
          "    def test_a(self):\n        self.assertTrue(self.env['res.partner'])\n")
    view = write(proj, "srx/views/a.xml", VIEW.format("fa-usd"))
    write(proj, "notes/readme.xml", "<x/>\n")                              # not a module: not read by a bare run

    code, out = run(proj, "srx")                                           # a folder argument
    assert code == 1 and "a.xml:7: ERROR [icon] fa-usd" in out and "attach_money" in out, out
    code, out = run(proj)                                                  # no git, no argument
    assert code == 1 and "ERROR [icon] fa-usd" in out and "not in a git repo" not in out, out

    open(view, "w").write(VIEW.format("attach_money"))
    code, out = run(proj)
    assert code == 0 and out == "odoo-check: 5 files of 1 module checked, no finding\n", out
    code, out = run(proj, "srx/views/a.xml")
    assert code == 0 and out == "odoo-check: 1 file of 1 module checked, no finding\n", out
    # a static/src file no 'assets' entry loads: never in the browser; quiet once the manifest bundles it
    widget = write(proj, "srx/static/src/w.js", "export const w = 1;\n")
    code, out = run(proj, "srx/static/src/w.js")
    assert "WARN [not-in-assets] static/src/w.js is in no asset bundle" in out and "web.assets_backend" in out, out
    # portal code: the frontend bundle is named, not the backend one
    portal_js = write(proj, "srx/static/src/interactions/p.js",
                      "import { PortalHomeCounters } from '@portal/interactions/portal_home_counters';\n")
    code, out = run(proj, "srx/static/src/interactions/p.js")
    assert "'web.assets_frontend': ['srx/static/src/interactions/**/*']" in out and "assets_backend" not in out, out
    os.remove(portal_js)
    # a page template loads it with its own <script src>: loaded, no finding (taking it out of the bundle was the fix)
    page = write(proj, "srx/views/page.xml", '<odoo><template id="p"><script src="/srx/static/src/w.js"/></template></odoo>')
    code, out = run(proj, "srx/static/src/w.js")
    assert "not-in-assets" not in out, out
    os.remove(page)
    man = os.path.join(proj, "srx", "__manifest__.py")
    open(man, "w").write("{'name': 'srx', 'depends': ['web'], 'data': ['views/a.xml'], "
                         "'assets': {'web.assets_backend': ['srx/static/src/**/*']}}")
    code, out = run(proj, "srx/static/src/w.js")
    assert "not-in-assets" not in out, out
    os.remove(widget)
    open(man, "w").write("{'name': 'srx', 'depends': ['web'], 'data': ['views/a.xml']}")
    os.makedirs(os.path.join(root, "empty"))
    code, out = run(os.path.join(root, "empty"))
    assert code == 0 and out.startswith("odoo-check: no file to check"), out

    # a local-only git repo whose one commit is the existing module (committed before the agent session): the old
    # lines are not the session's change once the MCP server says when the session started
    import shutil
    import time
    gp = os.path.join(root, "gitproj")
    shutil.copytree(proj, gp)
    open(os.path.join(gp, "srx/views/a.xml"), "w").write(VIEW.format("fa-usd"))
    g = lambda *a, **e: subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], cwd=gp,  # noqa: E731
                                       capture_output=True, env=dict(ENV, **e), check=True)
    g("init", "-q")
    g("add", "-A")
    g("commit", "-qm", "existing module", GIT_COMMITTER_DATE="2026-01-01T00:00:00", GIT_AUTHOR_DATE="2026-01-01T00:00:00")
    code, out = run(gp)
    assert code == 1 and "ERROR [icon] fa-usd" in out, out                          # no session start: as before
    ENV["ODOO_AGENT_SESSION_START"] = str(time.time())
    code, out = run(gp)
    assert code == 0 and "ERROR" not in out, out
    open(os.path.join(gp, "srx/views/a.xml"), "a").write("<!-- x -->\n")          # the session's own edit counts
    code, out = run(gp)
    assert code == 0 and "1 file of 1 module checked" in out, out
    del ENV["ODOO_AGENT_SESSION_START"]

    # odoo_verify with no diff: the same run, and a clean answer says what was checked
    from odoo_agent import mcp_server
    old, env = os.getcwd(), dict(os.environ)
    os.chdir(proj)
    os.environ.update(ENV)
    try:
        text, err = mcp_server.verify("")
    finally:
        os.chdir(old)
        os.environ.clear()
        os.environ.update(env)
    assert not err and "5 files of 1 module checked, no finding" in text and "does not show that the bug" in text, text

# a bare run in a 19 checkout with a big untracked tree: other versions' modules and files older than the session
# are not this session's change (an untracked custom_modules/17 and /18 gave ~400 findings, none in the edited file)
import importlib.machinery  # noqa: E402
import importlib.util  # noqa: E402
import time  # noqa: E402
_spec = importlib.util.spec_from_loader("odoo_check", importlib.machinery.SourceFileLoader("odoo_check", TOOL))
_oc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_oc)
with tempfile.TemporaryDirectory() as top:
    os.makedirs(os.path.join(top, "odoo"))
    open(os.path.join(top, "odoo-bin"), "w").close()
    open(os.path.join(top, "odoo", "release.py"), "w").write("version_info = (19, 0, 0, 'final', 0, '')\n")
    subprocess.run(["git", "init", "-q", top], check=True)
    subprocess.run(["git", "-C", top, "add", "-A"], check=True)
    subprocess.run(["git", "-C", top, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"], check=True)
    for mod, ver, n, age in (("custom_modules/17/m17", "17.0.1.0", 150, 0), ("custom_modules/old19", "19.0.1.0", 100, 3 * 86400),
                             ("custom_modules/new19", "19.0.1.0", 1, 0)):
        os.makedirs(os.path.join(top, mod))
        open(os.path.join(top, mod, "__manifest__.py"), "w").write("{'version': '%s'}" % ver)
        os.utime(os.path.join(top, mod, "__manifest__.py"), (time.time() - (age or 3 * 86400),) * 2)
        for i in range(n):
            p = os.path.join(top, mod, f"f{i}.py")
            open(p, "w").close()
            if age:
                os.utime(p, (time.time() - age,) * 2)
    _got = [os.path.relpath(f, top) for f in _oc.changed_files(top)]
    assert _got == ["custom_modules/new19/f0.py"], (len(_got), _got[:5])

# a module with no Odoo checkout above it and no card naming one: the version checks cannot run, and a bare
# "no finding" read as clean (a 20.0 module copied out of its workspace hid an Enter-opens-the-record bug)
with tempfile.TemporaryDirectory() as root:
    root = os.path.realpath(root)
    ENV = dict(os.environ, HOME=root, ODOO_AGENT_CACHE=os.path.join(root, ".cache"),
               ODOO_AGENT_CARDS=os.path.join(root, "cards"), ODOO_AGENT_SCOPE="everywhere")
    os.makedirs(os.path.join(root, "cards"))
    write(root, "loose/m/__manifest__.py", "{'name': 'm', 'version': '20.0.1.0.0'}")
    write(root, "loose/m/views/a.xml", "<odoo/>\n")
    code, out = run(root, "loose/m")
    assert "no Odoo checkout" in out and "loose/m" in out and "skipped" in out, out

print("test_check_folders: ok")
