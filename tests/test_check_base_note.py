"""Run: python3 tests/test_check_base_note.py  (a bare odoo-check in a repository with unpushed commits says which
lines count as the change, and how to check only the uncommitted edits)."""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-check")
d = tempfile.mkdtemp()
mod = os.path.join(d, "my_mod")
os.makedirs(os.path.join(mod, "models"))
open(os.path.join(mod, "__manifest__.py"), "w").write("{'name': 'm', 'depends': ['base'], 'license': 'LGPL-3'}\n")
open(os.path.join(mod, "__init__.py"), "w").write("from . import models\n")
open(os.path.join(mod, "models", "__init__.py"), "w").write("")
g = lambda *a: subprocess.run(["git", "-C", mod, *a], capture_output=True, text=True, check=True)  # noqa: E731
g("init", "-q")
g("-c", "user.email=a@b", "-c", "user.name=a", "add", ".")
g("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "first")
open(os.path.join(mod, "models", "__init__.py"), "w").write("# x\n")
g("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qam", "second")
out = subprocess.run([sys.executable, TOOL], cwd=mod, capture_output=True, text=True, env=dict(os.environ)).stdout
assert "odoo-check: lines added since" in out and "--since HEAD" in out, out
print("ok: a bare run names the lines it counts")
