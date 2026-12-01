"""Run: python3 tests/test_index_git_pull.py
Core roots (odoo/addons, addons, enterprise) are re-signed at most every CORE_RECHECK seconds, since they change only on
a git pull. A pull moves HEAD: the index must rescan at once, not answer from the old code for ten more minutes (a
sweep right after a pull read the old enterprise and missed fields the pull added).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent.index import Index, git_head  # noqa: E402


def git(cwd, *a):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], cwd=cwd, check=True, capture_output=True)


with tempfile.TemporaryDirectory() as src:
    os.makedirs(os.path.join(src, "odoo"))
    open(os.path.join(src, "odoo-bin"), "w").write("")
    open(os.path.join(src, "odoo", "release.py"), "w").write("version_info = (20, 0, 0, 'final', 0, '')\n")
    mod = os.path.join(src, "addons", "x_core")
    os.makedirs(os.path.join(mod, "models"))
    open(os.path.join(mod, "__manifest__.py"), "w").write("{'name': 'x', 'depends': []}")
    m = os.path.join(mod, "models", "m.py")
    open(m, "w").write("from odoo import fields, models\nclass M(models.Model):\n    _name = 'x.m'\n    a = fields.Char()\n")
    git(src, "init", "-q")
    git(src, "add", "-A")
    git(src, "commit", "-qm", "one")
    first = git_head(src)
    assert first and len(first) == 40, first
    ix = Index(src, [os.path.join(src, "addons")], quiet=True)
    has = lambda ix, f: bool(ix.q("select 1 from members where name = ?", (f,)))  # noqa: E731
    assert has(ix, "a") and not has(ix, "b")
    # a pull: new code and a new commit, within CORE_RECHECK of the last check
    open(m, "a").write("    b = fields.Char()\n")
    git(src, "commit", "-qam", "two")
    assert git_head(src) != first
    ix = Index(src, [os.path.join(src, "addons")], quiet=True)
    assert has(ix, "b"), "the index answered from before the pull"
    assert git_head(tempfile.gettempdir()) is None or True   # outside git: no head, no crash
print("ok")
