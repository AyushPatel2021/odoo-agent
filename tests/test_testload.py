"""Run: python3 tests/test_testload.py
Checks that test reports failures before any test ran (setUpClass errors, a test file that does not import, a missing
depends, a non-installable module) from trimmed odoo-bin 20 logs; no Odoo needed.
"""
import contextlib
import io
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
os.environ["ODOO_AGENT_TEST_DB"] = "copy"        # every run here is a mocked harness run on a copy
import sys
import tempfile
import time
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_test, cmd_try  # noqa: E402

MOD = "/w/odoo20/_t/tl_x"
HEAD = "2026-10-22 17:10:29,601 108252 {} testload_1 {}: "
SUMMARY = HEAD.format("ERROR", "odoo.tests.result") + "{} when loading database 'testload_1'\n"

SETUPCLASS = HEAD.format("ERROR", "odoo.tests.suite") + f'''ERROR: setUpClass (odoo.addons.tl_x.tests.test_a.TestA)
Traceback (most recent call last):
  File "{MOD}/tests/test_a.py", line 8, in setUpClass
    cls.cur = cls.env['res.currency'].create({{'symbol': 'Q'}})
  File "/w/odoo20/odoo/orm/models.py", line 4387, in _create
    cr.execute(SQL(
  File "/w/odoo20/odoo/sql_db.py", line 418, in execute
    self._obj.execute(query, params)
psycopg2.errors.NotNullViolation: null value in column "name" of relation "res_currency" violates not-null constraint
DETAIL:  Failing row contains (171, null, Q, null, null, 1, 1, null, after).


''' + SUMMARY.format("0 failed, 1 error(s) of 0 tests")

SETUP = HEAD.format("INFO", "odoo.addons.tl_x.tests.test_b") + "Starting TestB.test_one ...\n" + \
    HEAD.format("ERROR", "odoo.addons.tl_x.tests.test_b") + f'''ERROR: TestB.test_one
Traceback (most recent call last):
  File "{MOD}/tests/test_b.py", line 7, in setUp
    self.cur = self.env['res.currency'].create({{'symbol': 'Q'}})
  File "/w/odoo20/odoo/sql_db.py", line 418, in execute
    self._obj.execute(query, params)
psycopg2.errors.NotNullViolation: null value in column "name" of relation "res_currency" violates not-null constraint
DETAIL:  Failing row contains (171, null, Q).
''' + SUMMARY.format("0 failed, 1 error(s) of 1 tests")

CRASH = HEAD.format("ERROR", "odoo.registry") + "Failed to load registry\n" + \
    HEAD.format("CRITICAL", "odoo.service.server") + '''Failed to initialize database `testload_1`.
Traceback (most recent call last):
  File "/w/odoo20/odoo/modules/loading.py", line 260, in load_module_graph
    suite = loader.make_suite([module_name], 'at_install')
  File "/w/odoo20/odoo/tests/loader.py", line 61, in _get_tests_modules
    tests_mod = importlib.import_module(spec.name)
  File "<frozen importlib._bootstrap>", line 488, in _call_with_frames_removed
{}'''
IMPORT = CRASH.format(f'''  File "{MOD}/tests/__init__.py", line 1, in <module>
    from . import test_c
  File "{MOD}/tests/test_c.py", line 2, in <module>
    from odoo.addons.tl_x.models.helper import thing
ModuleNotFoundError: No module named 'odoo.addons.tl_x.models'
''')
SYNTAX = CRASH.format(f'''  File "{MOD}/tests/__init__.py", line 1, in <module>
    from . import test_d
  File "{MOD}/tests/test_d.py", line 5
    def test_one(self)
                      ^
SyntaxError: expected ':'
''')
DEPENDS = HEAD.format("CRITICAL", "odoo.service.server") + '''Failed to initialize database `testload_1`.
Traceback (most recent call last):
  File "/w/odoo20/odoo/addons/base/models/ir_module.py", line 388, in _state_update
    raise UserError(_(
odoo.exceptions.UserError: You try to install module "tl_x" that depends on module "no_such_module_x".
'''
SKIPPED = HEAD.format("WARNING", "odoo.tests.result") + "0 failed, 0 error(s) of 0 tests when loading database 'x'\n"

# ── parse: each case is a problem with the module's file:line (the files are not on disk: the frame's own name) ──
failed, errors, ran, found = cmd_test.parse(SETUPCLASS, MOD)
assert (failed, errors, ran) == (0, 1, 0), (failed, errors, ran)
assert found == ['ERROR setUpClass of TestA (none of its tests ran): NotNullViolation: null value in column "name" of '
                 'relation "res_currency" violates not-null constraint  at tl_x/tests/test_a.py:8 (setUpClass)'], found

failed, errors, ran, found = cmd_test.parse(SETUP, MOD)         # setUp: per test, the test is named
assert (failed, errors, ran) == (0, 1, 1) and len(found) == 1, found
assert found[0].startswith("ERROR TestB.test_one: NotNullViolation: null value in column \"name\""), found
assert found[0].endswith("at tl_x/tests/test_b.py:7 (setUp)"), found

failed, errors, ran, found = cmd_test.parse(IMPORT, MOD)        # no summary line at all: this was "no problems"
assert (failed, errors, ran) == (0, 0, 0)
assert found == ["a test file did not import, none of the module's tests ran: ModuleNotFoundError: No module named "
                 "'odoo.addons.tl_x.models'  at tl_x/tests/test_c.py:2 (<module>)"], found

found = cmd_test.parse(SYNTAX, MOD)[3]                          # the broken line, not tests/__init__.py (its importer)
assert found == ["a test file did not import, none of the module's tests ran: SyntaxError: expected ':'  at "
                 "tl_x/tests/test_d.py:5"], found

found = cmd_test.parse(DEPENDS, MOD)[3]                         # the core frame that raised it is no lead
assert found == ['the module did not load, no test ran: odoo.exceptions.UserError: You try to install module "tl_x" '
                 'that depends on module "no_such_module_x".'], found

found = cmd_test.parse(SUMMARY.format("0 failed, 2 error(s) of 0 tests"), MOD)[3]   # errors no record explains
assert found == ["2 error(s) before any test ran: Odoo named no failing test (a setUpModule, or a test module that "
                 "did not import)"], found
assert cmd_test.parse(SKIPPED, MOD)[3] == []
assert cmd_test.why_of("ValueError: x\n", MOD) == "ValueError: x"                  # the plain case is explain's


# ── run: what the model reads (problems, rc, the "0 Python tests ran" note) ───
class FakeSb:
    py, db, mod, template, start, where, on_card, card, careful = "py", "t_1", "tl_x", "scratch20", time.time(), "", 0, None, False
    src = "/nonexistent"               # no test_lint there, no checkout key: no lint, nothing cached

    def __init__(self, *_a):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_e):
        pass

    def left(self):
        return 100


def run(log, state, ok=True, install_probs=()):
    with tempfile.TemporaryDirectory() as d:
        m = os.path.join(d, "tl_x")
        os.makedirs(os.path.join(m, "tests"))
        open(os.path.join(m, "__manifest__.py"), "w").write("{}")
        open(os.path.join(m, "tests", "__init__.py"), "w").write("from . import test_a\n")
        open(os.path.join(m, "tests", "test_a.py"), "w").write("class TestA(TransactionCase):\n    pass\n")
        log = log.replace(MOD, m)
        probs = [p.replace(MOD, m) for p in install_probs]
        buf = io.StringIO()
        with mock.patch.object(cmd_try, "Sandbox", FakeSb), mock.patch.object(cmd_try, "install", lambda *_a: (ok, probs, log)), \
                mock.patch.object(cmd_try.project, "find_card", return_value=None), \
                mock.patch.object(cmd_try.live, "psql", return_value=state), \
                mock.patch.object(cmd_try, "free_port", return_value=8091), contextlib.redirect_stdout(buf):
            rc = cmd_test.run([m, "--changed", "models/a.py", "--db", "copy"])
        return rc, buf.getvalue().replace(m, MOD)


rc, text = run(SETUPCLASS, "installed")
assert rc == 1 and "1 problem" in text and "ERROR setUpClass of TestA (none of its tests ran)" in text, text
assert "0 Python tests ran: the problem above stopped them before the first test" in text, text
assert "are the classes TransactionCase" not in text, text

rc, text = run(IMPORT, "installed", ok=False, install_probs=[cmd_try.explain(IMPORT, MOD)])
assert rc == 1 and "1 problem" in text and "a test file did not import" in text and "test_c.py:2" in text, text

# depends: cmd_try.install reports the same crash: said once
rc, text = run(DEPENDS, "uninstalled", ok=False, install_probs=[cmd_try.explain(DEPENDS, MOD)])
assert rc == 1 and "1 problem" in text and "the module did not load" in text and "install:" not in text, text

# an install error parse() does not see (a data file) still comes through
rc, text = run(SKIPPED, "uninstalled", ok=False, install_probs=["ParseError: x  at tl_x/views/v.xml:3"])
assert rc == 1 and "install: ParseError: x  at tl_x/views/v.xml:3" in text, text

# 'installable': False: odoo-bin skips it, rc 0, no error: this was "no problems"
rc, text = run(SKIPPED, "uninstallable", ok=False)
assert rc == 1 and "tl_x is not installed after the run (state: uninstallable)" in text, text
rc, text = run(SKIPPED, None, ok=False)
assert "(state: not in the module list)" in text, text

rc, text = run(SKIPPED, "installed")                            # installed, no test class picked up: the old hint
assert rc == 0 and "are the classes TransactionCase / HttpCase" in text, text
print("ok")

# a template error names its template and element (only "at ir_qweb.py:891" cost a build 113 s)
from odoo_agent.cmd_test import why_of as _why  # noqa: E402
_qt = ("Traceback (most recent call last):\n  File \"/src/odoo/addons/base/models/ir_qweb.py\", line 891, in _compile\n"
       "odoo.addons.base.models.ir_qweb.QWebError: invalid syntax (<unknown>, line 1)\n"
       "    Template: warranty_claim.portal_my_claims\n    Path: /t/t[1]\n"
       "    Element: <t t-call=\"portal.portal_searchbar\" title=\"Warranty Claims\"/>")
_w = _why(_qt, "/m/warranty_claim")
assert "template warranty_claim.portal_my_claims" in _w and 'title="Warranty Claims"' in _w, _w
print("ok: QWeb error names its template")

# a payment registered in a test and a figure that stays 0: the outstanding account hint at the first failure
from odoo_agent.cmd_test import _setup_hint as _sh  # noqa: E402
import tempfile as _tf9  # noqa: E402
with _tf9.TemporaryDirectory() as _d:
    os.makedirs(os.path.join(_d, "tests"))
    open(os.path.join(_d, "tests", "test_pay.py"), "w").write(
        "self.env['account.payment.register'].with_context(active_ids=inv.ids).create({})._create_payments()\n")
    _h = _sh("x", "Traceback\nAssertionError: 0 != 1\n", _d)
    assert "payment_account_id" in _h and "outstanding" in _h, _h
    assert _sh("x", "Traceback\nAssertionError: 'a' != 'b'\n", _d) == "x"
print("ok: payment hint at the first failure")
