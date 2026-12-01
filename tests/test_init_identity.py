"""Run: python3 tests/test_init_identity.py  (odoo-agent init suggests the author the folder's modules already use;
the question must say where the suggestion came from, so a company name never looks like the tool's own default)."""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_init  # noqa: E402

root = tempfile.mkdtemp()
for m in ("a", "b"):
    os.makedirs(os.path.join(root, m))
    open(os.path.join(root, m, "__manifest__.py"), "w").write("{'name': 'x', 'author': 'Acme Ltd'}")
assert cmd_init._identity_default(root, "author", "Me", "your git user.name") == \
    ("Acme Ltd", " (used by 2 module(s) in this folder)")
assert cmd_init._identity_default(tempfile.mkdtemp(), "author", "Me", "your git user.name") == ("Me", " (your git user.name)")
assert cmd_init._identity_default(tempfile.mkdtemp(), "website") == ("", "")
print("ok")
