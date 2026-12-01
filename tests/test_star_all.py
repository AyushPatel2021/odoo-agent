"""Run: python3 tests/test_star_all.py  (`from .x import *` takes x.__all__, underscore names included: odoo 20
odoo/tools/safe_eval re-exports _BUILTINS that way)."""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_framework  # noqa: E402

src = tempfile.mkdtemp()
pkg = os.path.join(src, "odoo", "tools", "safe")
os.makedirs(pkg)
open(os.path.join(src, "odoo", "__init__.py"), "w").close()
open(os.path.join(src, "odoo", "tools", "__init__.py"), "w").close()
open(os.path.join(pkg, "__init__.py"), "w").write("from .evaluation import *  # noqa: F403\n")
open(os.path.join(pkg, "evaluation.py"), "w").write("__all__ = ['safe_eval', '_BUILTINS']\n_BUILTINS = {}\n_OTHER = 1\n"
                                                    "def safe_eval(x):\n    return x\ndef helper():\n    pass\n")
names = verify_framework.odoo_exports(src, "odoo.tools.safe")
assert names is not None and "_BUILTINS" in names and "safe_eval" in names, names
assert "helper" not in names and "_OTHER" not in names, "outside __all__: not exported by import *"
print("ok: star import takes __all__")
