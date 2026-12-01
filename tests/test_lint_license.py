"""Run: python3 tests/test_lint_license.py
Checks that Odoo's own LGPL license lint rule is not reported for a company module under OPL-1, while any other lint
failure still is.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_test, cmd_try  # noqa: E402

T = "2026-10-27 12:00:00,000 4242 {lvl} lintdb {lg}: "
LOG = (T.format(lvl="INFO", lg="odoo.addons.test_lint.tests.test_manifests") + "Starting ManifestLinter.test_manifests ...\n"
       + T.format(lvl="ERROR", lg="odoo.addons.test_lint.tests.test_manifests") + "FAIL: ManifestLinter.test_manifests\n"
       "Traceback (most recent call last):\nAssertionError: 'LGPL-3' != 'OPL-1' - LGPL-3 + OPL-1 : Module 'service_visit' is "
       "opensource and should be licensed under the LGPL license.\n"
       + T.format(lvl="ERROR", lg="odoo.addons.test_lint.tests.test_icons") + "FAIL: TestIcons.test_icons\n"
       "Traceback (most recent call last):\nAssertionError: Module 'service_visit' uses an unknown icon name\n"
       + T.format(lvl="INFO", lg="odoo.tests.result") + "2 failed, 0 error(s) of 5 tests when loading database 'lintdb'\n")
SRC = os.environ.get("ODOO20_SRC", os.path.expanduser("~/workspace/odoo20"))
sb = type("Sb", (), {"src": SRC, "db": "lintdb", "odoo": lambda self, args, name: (1, LOG, 0)})()
cmd_try.live.psql = lambda db, q: "installed"
probs, _ran = cmd_test.run_odoo_lint(sb, "/tmp/x/service_visit")
assert not any("licensed under" in p for p in probs), probs
assert any("unknown icon name" in p for p in probs), probs

# "Setting manifest key installable to the default": a key the committed manifest of an EXISTING module already had is
# the user's own manifest, not this change (a UI run removed 'installable' because odoo_test listed it as a failure)
import subprocess  # noqa: E402
import tempfile  # noqa: E402
from odoo_agent import verify_module  # noqa: E402
KEY = (LOG.split("\n")[0] + "\n" + T.format(lvl="ERROR", lg="odoo.addons.test_lint.tests.test_manifests") + "FAIL: ManifestLinter.test_manifests\n"
       "Traceback (most recent call last):\nAssertionError: True != True : Setting manifest key installable to the default "
       "manifest value for module 'ui_bench'. You can remove this key from the dict\n" + LOG.split("\n")[-2] + "\n")
sb.odoo = lambda args, name: (1, KEY, 0)
with tempfile.TemporaryDirectory() as d:
    mod = os.path.join(d, "ui_bench")
    os.makedirs(mod)
    open(os.path.join(mod, "__manifest__.py"), "w").write("{'name': 'UI Bench', 'installable': True}\n")
    probs, notes = cmd_test.run_odoo_lint(sb, mod)
    assert any("installable" in p for p in probs), probs            # no git: a module being built, its finding stays
    for c in (["init", "-q"], ["add", "."], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"]):
        subprocess.run(["git", "-C", d, *c], check=True, capture_output=True)
    verify_module.is_new_module.cache_clear()
    probs, notes = cmd_test.run_odoo_lint(sb, mod)
    assert not probs and any("installable only repeat the default" in n for n in notes), (probs, notes)
print("ok")
