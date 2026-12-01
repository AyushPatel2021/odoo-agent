"""Run: python3 tests/test_legacy_baseline.py
Problems already in old code are left alone unless the module is checked whole: an edit of one line in a legacy file
made the whole-file import check demand a rewrite of an old @api.multi. A whole module check (--scope module, audit,
ODOO_AGENT_FULL_MODULES, a manifest of an older Odoo) keeps them.
Needs the Odoo 19 checkout at ~/workspace/odoo19 (skipped without it).
"""
import json
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.join(HERE, "..")
SRC = os.path.expanduser("~/workspace/odoo19")
PY = next((p for p in (os.path.expanduser("~/python3_venv/bin/python"), os.path.join(SRC, "venv", "bin", "python"))
           if os.path.exists(p)), sys.executable)                 # a python that can import this Odoo
sys.path.insert(0, REPO)

if not os.path.isdir(os.path.join(SRC, "odoo")):
    print("skipped: no Odoo 19 checkout")
    sys.exit(0)


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


def run(cwd, *args, env=None):
    return subprocess.run([sys.executable, os.path.join(REPO, "bin", "odoo-check"), *args], cwd=cwd, capture_output=True,
                          text=True, env=env).stdout


with tempfile.TemporaryDirectory() as d:
    proj = os.path.join(d, "proj")
    write(proj, "legacy_mod/__manifest__.py", "{'name': 'L', 'version': '19.0.1.0.0', 'depends': ['base'], 'license': 'LGPL-3'}\n")
    write(proj, "legacy_mod/__init__.py", "from . import models\n")
    write(proj, "legacy_mod/models/__init__.py", "from . import partner\n")
    write(proj, "legacy_mod/models/partner.py", "from odoo import api, fields, models\n\n\nclass ResPartner(models.Model):\n"
          "    _inherit = 'res.partner'\n\n    legacy_code = fields.Char()\n\n    @api.multi\n    def old(self):\n"
          "        return True\n")
    cards = os.path.join(d, "cards")
    write(cards, "legacy-19.md", f"path: {proj}\nsource: {SRC}\nodoo: 19.0\naddons: odoo/addons,addons,{proj}\n"
          f"db: none\npython: {PY}\ntests: no\n")
    env = dict(os.environ, ODOO_AGENT_CARDS=cards, ODOO_AGENT_NO_VERIFY_CACHE="1")
    for c in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "old"]):
        subprocess.run(["git", *c], cwd=proj, check=True)
    f = os.path.join(proj, "legacy_mod", "models", "partner.py")
    s = open(f).read().replace("    legacy_code = fields.Char()\n", "    legacy_code = fields.Char()\n    note = fields.Char(help='n')\n")
    open(f, "w").write(s)

    out = run(proj, "legacy_mod", env=env)                        # a feature in an old file: the old import error is left
    assert "ERROR" not in out and "1 finding already in legacy_mod/models/partner.py" in out, out
    cached = {k: v for k, v in env.items() if k != "ODOO_AGENT_NO_VERIFY_CACHE"}
    for _ in range(2):                                            # the second run reuses the cache: the count stays
        out = run(proj, "legacy_mod", env=cached)
        assert "ERROR" not in out and "1 finding already in legacy_mod/models/partner.py" in out, out
    out = run(proj, "--scope", "module", "legacy_mod", env=env)   # an audit: it is there
    assert "partner.py:10: ERROR [" in out, out
    out = subprocess.run([sys.executable, os.path.join(REPO, "bin", "odoo-agent"), "audit", "legacy_mod"], cwd=proj,
                         capture_output=True, text=True, env=env).stdout
    assert "partner.py:10: ERROR [" in out, out
    out = run(proj, "legacy_mod", env=dict(env, ODOO_AGENT_FULL_MODULES="legacy_mod"))   # the request asks to migrate it
    assert "partner.py:10: ERROR [" in out, out
    open(f, "w").write(s.replace("fields.Char(help='n')", "fields.Charr(help='n')"))   # a mistake of this change: kept
    out = run(proj, "legacy_mod", env=env)
    assert "partner.py:8: ERROR [import]" in out and "Charr" in out, out
    open(f, "w").write(s)
    m = os.path.join(proj, "legacy_mod", "__manifest__.py")         # an 18.0 module in a 19 checkout is being migrated
    text = open(m).read()
    open(m, "w").write(text.replace("19.0.1.0.0", "18.0.1.0.0"))
    subprocess.run(["git", "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "v18", "--", m], cwd=proj, check=True)
    out = run(proj, "legacy_mod", env=env)
    assert "partner.py:10: ERROR [" in out, out

    # a module with nothing changed: audit still reads it all; check <file> says it saw no changed line, not "clean"
    open(m, "w").write(text)
    subprocess.run(["git", "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qam", "all"], cwd=proj, check=True)
    out = subprocess.run([sys.executable, os.path.join(REPO, "bin", "odoo-agent"), "audit", "legacy_mod"], cwd=proj,
                         capture_output=True, text=True, env=env).stdout
    assert out.count("partner.py:10: ERROR [") == 1, out              # @api.multi once, not again as [import]
    out = run(proj, "legacy_mod/models/partner.py", env=env)
    assert "no changed line in the 1 file given" in out and "odoo-agent audit legacy_mod" in out and "no finding" not in out, out

    # a check run from the agent's shell (no file named, a repo with no remote): the session's recorded start keeps
    # the commits made before it out of "your change", as the MCP server already did
    import time
    from odoo_agent import project as pj
    sid = f"legacy-shell-{os.getpid()}"
    json.dump({"cwd": proj, "start": time.time()}, open(pj._session_file(sid), "w"))
    old = run(proj, env=dict(env, CLAUDE_CODE_SESSION_ID="none-" + sid))
    new = run(proj, env=dict(env, CLAUDE_CODE_SESSION_ID=sid))
    os.remove(pj._session_file(sid))
    assert "partner.py:10: ERROR" in old and "partner.py:10: ERROR" not in new, (old, new)

    # a style file emptied by this change but still in the manifest's assets: an empty file ships in the bundle
    man = os.path.join(proj, "legacy_mod", "__manifest__.py")
    open(man, "w").write(text.replace("'license'", "'assets': {'web.assets_backend': ['legacy_mod/static/src/**/*']}, 'license'"))
    write(proj, "legacy_mod/static/src/x.scss", ".o_x { color: red; }\n")
    subprocess.run(["git", "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qam", "scss"], cwd=proj, check=True)
    subprocess.run(["git", "add", "-A"], cwd=proj, check=True)
    subprocess.run(["git", "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "scss2"], cwd=proj, check=True)
    write(proj, "legacy_mod/static/src/x.scss", "/* nothing left */\n")
    out = run(proj, "legacy_mod/static/src/x.scss", env=env)
    assert "x.scss:1: WARN [empty-asset]" in out, out
print("ok")
