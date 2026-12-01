"""Run: python3 tests/test_new_module_age.py
An untracked module (client code copied into an Odoo checkout) whose files are older than the agent session is an
existing module, not one being built: no new-module coverage, tests or one-model asks for a bug fix in it.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_module  # noqa: E402


def is_new(mod):
    verify_module.is_new_module.cache_clear()                # cached per process
    return verify_module.is_new_module(mod)


def module(root, age):
    mod = os.path.join(root, "pareto", "quote_x")
    for rel in ("__manifest__.py", "__init__.py", "models/a.py", "models/b.py", "views/v.xml"):
        p = os.path.join(mod, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write("x\n")
        os.utime(p, (time.time() - age, time.time() - age))
    return mod


now = time.time()
for with_git in (False, True):
    with tempfile.TemporaryDirectory() as d:
        if with_git:                                    # an Odoo checkout that does not track the client folder
            subprocess.run(["git", "init", "-q", d], check=True)
        old, new = module(os.path.join(d, "o"), 3 * 86400), module(os.path.join(d, "n"), 60)
        os.environ["ODOO_AGENT_SESSION_START"] = str(now - 3600)
        assert not is_new(old), "files from 3 days ago: an existing module"
        assert is_new(new), "written in this session: being built"
        open(os.path.join(old, "models", "a.py"), "w").write("y\n")     # the session's one fix keeps it existing
        assert not is_new(old)
        os.environ.pop("ODOO_AGENT_SESSION_START")
        assert is_new(old), "no session start known: as before, untracked = new"
print("ok")
