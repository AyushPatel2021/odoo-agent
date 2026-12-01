"""Run: python3 tests/test_index_isolation.py
Checks that a session sees only its own folder's names in a shared index, hidden folders are never project code, and a
reused folder does not answer with stale rows.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(text)


def module(root, name, field):
    write(os.path.join(root, name, "__manifest__.py"), f"{{'name': '{name}', 'depends': ['base']}}")
    write(os.path.join(root, name, "models", "m.py"),
          f"from odoo import models, fields\nclass M(models.Model):\n    _name = '{name}.thing'\n    {field} = fields.Char()\n")


def repo(path):
    os.makedirs(path, exist_ok=True)
    subprocess.run(["git", "init", "-q", path], check=True)


with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    from odoo_agent import project
    from odoo_agent.cmd_where import model_names, name_contains
    from odoo_agent.index import Index
    write(os.path.join(src, "odoo-bin"), "")
    write(os.path.join(src, "odoo", "release.py"), "version_info = (20, 0, 0, 'final', 0, '')\n")
    module(os.path.join(src, "addons"), "base", "name")
    hidden = os.path.join(src, "project_20", ".runs")
    run_a, run_b = os.path.join(hidden, "A"), os.path.join(hidden, "B")
    repo(run_a)
    repo(run_b)
    module(run_a, "sib", "zz_sibling_only")
    module(run_b, "own", "zz_own_field")

    def ix(cwd, fresh=True):
        src_, roots = project.resolve_roots(None, None, cwd=cwd)
        return Index(src_, roots, quiet=True, fresh=fresh)

    assert "sib.thing" in model_names(ix(run_a))                      # the sibling is in the shared file now
    b = ix(run_b, fresh=False)
    assert "own.thing" in model_names(b), "a run's own folder (a git repo under .runs) is indexed"
    assert "sib.thing" not in model_names(b) and not name_contains(b, "zz_sibling"), "sibling run leaked"
    assert not b.q("select 1 from classes where model='sib.thing'"), "unjoined query sees another root"

    # hidden folders are not roots and not modules: cwd in .runs itself, or a .hidden module next to a real one
    assert run_a not in project.resolve_roots(None, None, cwd=hidden)[1] and hidden not in project.resolve_roots(None, None, cwd=hidden)[1]
    module(os.path.join(src, "project_20"), ".old", "zz_hidden")
    assert not project.module_dirs(os.path.join(src, "project_20"))

    # the same folder reused by a new session (runner: rm -rf + mkdir): old rows must be gone, no full refresh
    shutil.rmtree(run_b)
    repo(run_b)
    module(run_b, "own2", "zz_new_field")
    b = ix(run_b, fresh=False)
    assert not name_contains(b, "zz_own"), "rows of the folder's previous content answered"
    assert name_contains(b, "zz_new"), "a quick look-up sees the folder's current module"
    # an agent session that cd's into a sibling project (company module next to the runs) still answers for its
    # own folder, recorded per session id
    module(os.path.join(src, "project_20"), "company_mod", "zz_company")
    os.environ["CLAUDE_CODE_SESSION_ID"] = f"isolation-test-{os.getpid()}"
    __import__("json").dump({"cwd": run_b}, open(project._session_file(os.environ["CLAUDE_CODE_SESSION_ID"]), "w"))
    try:
        side = ix(os.path.join(src, "project_20", "company_mod"), fresh=False)
        assert not name_contains(side, "zz_company") and name_contains(side, "zz_new"), "sibling project visible"
        assert not project.find_card(os.path.join(src, "project_20", "company_mod"))
    finally:
        os.remove(project._session_file(os.environ.pop("CLAUDE_CODE_SESSION_ID")))

    # a card database filters to its installed modules; a project module being built is not installed yet, so it and
    # its manifest depends (recursively) stay in scope, other uninstalled core code stays hidden
    from odoo_agent import index as index_mod
    core = os.path.join(src, "addons")
    module(core, "mail", "zz_mail_only")
    write(os.path.join(core, "portal", "__manifest__.py"), "{'name': 'portal', 'depends': ['mail']}")
    write(os.path.join(core, "portal", "models", "m.py"),
          "from odoo import models, fields\nclass M(models.Model):\n    _name = 'portal.thing'\n    zz_portal_only = fields.Char()\n")
    module(core, "stock", "zz_stock_only")
    new = os.path.join(src, "project_20", "newmod")
    write(os.path.join(new, "__manifest__.py"), "{'name': 'newmod', 'depends': ['portal']}")
    write(os.path.join(new, "models", "m.py"), "")
    real = index_mod.installed_modules
    index_mod.installed_modules = lambda db: {"base"}
    try:
        src_, roots = project.resolve_roots(None, None, cwd=new)
        scoped_ix = Index(src_, roots + [os.path.join(src, "project_20")], db="odoo_agent_no_such_db", rebuild=True, quiet=True)
        names = model_names(scoped_ix)
        assert "portal.thing" in names and "mail.thing" in names, "the new module's depends answered NOT INSTALLED"
        assert "stock.thing" not in names and scoped_ix.hidden_hint("stock.thing"), "uninstalled core code leaked in"
        assert "all_modules=true" in scoped_ix.hidden_hint("stock.thing")
    finally:
        index_mod.installed_modules = real
print("test_index_isolation: ok")
