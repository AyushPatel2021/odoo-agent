"""Run: python3 tests/test_lint_once.py
Checks that odoo_test runs Odoo's own lint again only when the module's code changed.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
with tempfile.TemporaryDirectory() as cache:
    os.environ["ODOO_AGENT_CACHE"] = cache
    from odoo_agent import cmd_test  # noqa: E402

    calls = []
    cmd_test.run_odoo_lint = lambda sb, moddir, light=False: (calls.append(1) or (["Odoo's own lint: x"], ["Odoo's own lint ran"]))
    sb = type("Sb", (), {"src": os.environ.get("ODOO20_SRC", os.path.expanduser("~/workspace/odoo20"))})()
    from odoo_agent.disk_cache import checkout_key  # noqa: E402
    if not checkout_key(sb.src):           # an Odoo checkout without git (a tarball): no cache key, the lint always runs
        print("skipped: the Odoo checkout is not a git repository")
        sys.exit(0)
    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "m")
        os.makedirs(os.path.join(mod, "tests"))
        os.makedirs(os.path.join(mod, "models"))
        open(os.path.join(mod, "__manifest__.py"), "w").write("{'name': 'm'}")
        open(os.path.join(mod, "models", "a.py"), "w").write("x = 1\n")
        open(os.path.join(mod, "tests", "test_a.py"), "w").write("y = 1\n")
        assert cmd_test.lint_once(sb, mod)[0] == ["Odoo's own lint: x"] and len(calls) == 1
        assert cmd_test.lint_once(sb, mod)[0] == ["Odoo's own lint: x"] and len(calls) == 1     # same code: cached
        open(os.path.join(mod, "tests", "test_a.py"), "w").write("y = 22\n")                   # test loop: still cached
        assert cmd_test.lint_once(sb, mod)[0] and len(calls) == 1
        time.sleep(0.01)
        open(os.path.join(mod, "models", "a.py"), "w").write("x = 12\n")                       # module code: runs again
        cmd_test.lint_once(sb, mod)
        assert len(calls) == 2, calls
        cmd_test.run_odoo_lint = lambda sb, moddir, light=False: (calls.append(1) or ([], ["Odoo's own lint skipped: astroid"]))
        open(os.path.join(mod, "models", "a.py"), "w").write("x = 123\n")
        cmd_test.lint_once(sb, mod)
        cmd_test.lint_once(sb, mod)
        assert len(calls) == 4, calls                                                          # a skip is never cached
print("ok")
