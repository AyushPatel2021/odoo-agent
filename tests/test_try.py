"""Run: python3 tests/test_try.py
Checks try / test: traceback -> module file:line, log parsing, test selection, cleanup on every exit path and MCP
wiring; subprocess parts are mocked.
"""
import contextlib
import io
import os
import re
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import signal
import subprocess
import sys
import tempfile
import time
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_test, cmd_try, mcp_server  # noqa: E402

MOD = "/w/odoo20/_try_test/crm_ai_voice_agent"
IMPORT_TB = f'''2026-10-17 15:56:36,522 392866 CRITICAL try_x odoo.service.server: Failed to initialize database `try_x`.
Traceback (most recent call last):
  File "/w/odoo20/odoo/modules/module.py", line 541, in load_openerp_module
    __import__(qualname)
  File "{MOD}/__init__.py", line 3, in <module>
    from . import controllers
  File "{MOD}/controllers/main.py", line 11, in <module>
    from odoo.http import make_json_response, request
ImportError: cannot import name 'make_json_response' from 'odoo.http' (/w/odoo20/odoo/http/__init__.py)
'''
out = cmd_try.explain(IMPORT_TB, MOD)
assert out.startswith("ImportError: cannot import name 'make_json_response'"), out
assert out.endswith("at crm_ai_voice_agent/controllers/main.py:11 (<module>)"), out

PARSE = f'''Traceback (most recent call last):
  File "/w/odoo20/odoo/tools/convert.py", line 600, in _tag_record
    raise ParseError(msg) from None
odoo.tools.convert.ParseError: while parsing {MOD}/views/call_views.xml:14
Field "voice_state" does not exist in model "crm.lead"
'''
out = cmd_try.explain(PARSE, MOD)
assert out == 'Field "voice_state" does not exist in model "crm.lead"  at crm_ai_voice_agent/views/call_views.xml:14', out

CHAIN = f'''Traceback (most recent call last):
  File "{MOD}/services/settings.py", line 20, in get_settings
    params.get_param("x")
AttributeError: 'ir.config_parameter' object has no attribute 'get_param'

During handling of the above exception, another exception occurred:

ValueError: AttributeError("'ir.config_parameter' object has no attribute 'get_param'") while evaluating
'model._run()'
'''
out = cmd_try.explain(CHAIN, MOD)
assert out.startswith("AttributeError: 'ir.config_parameter'") and "settings.py:20" in out, out
core = cmd_try.explain('  File "/w/odoo20/odoo/orm/models.py", line 9, in write\nKeyError: 3\n', MOD)
assert "KeyError: 3" in core and "not in your module" in core, core

LOG = ("2026-10-17 15:56:34,939 1 ERROR try_x odoo.modules.loading: Some modules are not loaded, some dependencies "
       "or manifest may be missing: ['acc_move_notify_extra']\n"
       "2026-10-17 15:56:34,940 1 WARNING try_x odoo.modules.module_graph: module stock_report_extra: not installable\n"
       "2026-10-17 15:56:34,941 1 WARNING try_x odoo.addons.crm_ai_voice_agent.models.x: field foo has no help\n"
       + IMPORT_TB)
probs = cmd_try.log_problems(LOG, MOD)
assert probs[0].startswith("ImportError") and "acc_move_notify_extra" not in "".join(probs), probs
assert probs[1] == "warning: field foo has no help" and len(probs) == 2, probs

# ── test: log parsing, one line per cause ────────────────────────────────────
TLOG = f'''2026-10-17 15:58:06,900 1 INFO try_x odoo.addons.m.tests.t: Starting TestA.test_dial ...
2026-10-17 15:58:06,901 1 ERROR try_x odoo.addons.m.tests.t: ERROR: TestA.test_dial
Traceback (most recent call last):
  File "{MOD}/tests/test_a.py", line 40, in test_dial
    call.dial()
  File "{MOD}/services/settings.py", line 20, in get_settings
    params.get_param("x")
AttributeError: 'ir.config_parameter' object has no attribute 'get_param'
2026-10-17 15:58:06,902 1 INFO try_x odoo.addons.m.tests.t: Starting TestA.test_queue ...
2026-10-17 15:58:06,903 1 ERROR try_x odoo.addons.m.tests.t: ERROR: TestA.test_queue
Traceback (most recent call last):
  File "{MOD}/services/settings.py", line 20, in get_settings
    params.get_param("x")
AttributeError: 'ir.config_parameter' object has no attribute 'get_param'
2026-10-17 15:58:07,000 1 INFO try_x odoo.addons.m.tests.t: Starting TestHook.test_status ...
2026-10-17 15:58:07,010 1 ERROR try_x odoo.http: Exception during request handling.
Traceback (most recent call last):
  File "{MOD}/controllers/main.py", line 34, in check
    config = get()
KeyError: 'token'
2026-10-17 15:58:07,030 1 ERROR try_x odoo.addons.m.tests.t: FAIL: TestHook.test_status
Traceback (most recent call last):
  File "{MOD}/tests/test_a.py", line 200, in test_status
    self.assertEqual(r.status_code, 401)
AssertionError: 500 != 401
2026-10-17 15:58:07,044 1 ERROR try_x odoo.tests.result: 1 failed, 2 error(s) of 17 tests when loading database 'try_x'
'''
failed, errors, ran, found = cmd_test.parse(TLOG, MOD)
assert (failed, errors, ran) == (1, 2, 17), (failed, errors, ran)
assert len(found) == 2, found
assert found[0].startswith("2 tests (ERROR TestA.test_dial, ERROR TestA.test_queue): AttributeError") and "settings.py:20" in found[0]
assert found[1].startswith("FAIL TestHook.test_status: AssertionError: 500 != 401  at crm_ai_voice_agent/tests/test_a.py:200")
assert "server side: KeyError: 'token'  at crm_ai_voice_agent/controllers/main.py:34" in found[1], found[1]

# ── test: what runs (tours, lost test files, changed files) ──────────────────
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "shop_x")
    os.makedirs(os.path.join(m, "tests"))
    open(os.path.join(m, "__manifest__.py"), "w").write("{}")
    open(os.path.join(m, "tests", "__init__.py"), "w").write("from . import test_logic\n")
    open(os.path.join(m, "tests", "test_logic.py"), "w").write("class TestLogic(TransactionCase):\n    pass\n"
                                                                "class TestTour(HttpCase):\n    def test_t(self):\n"
                                                                "        self.start_tour('/odoo', 'x')\n")
    open(os.path.join(m, "tests", "test_lost.py"), "w").write("class TestLost(TransactionCase):\n    pass\n")
    files, tours, lost = cmd_test.test_files(m)
    assert len(files) == 2 and list(tours) == ["TestTour"] and [os.path.basename(f) for f in lost] == ["test_lost.py"]
    assert cmd_test.changed_files(m, "models/a.py,static/src/x.js") == ["models/a.py", "static/src/x.js"]
    assert cmd_test.changed_files(m, "") is None                  # not a git checkout: everything counts as changed
    assert cmd_try.module_dir(os.path.join(m, "tests")) == m      # found from inside the module
    # backend-only change: the tour is excluded by tag and named; no browser, no database touched (Sandbox mocked)
    seen = {}

    class FakeSb:
        py, db, mod, template, start, where, on_card, card, careful = "py", "try_1_x", "shop_x", "scratch20", time.time(), "", 0, None, False
        src = "/nonexistent"           # no test_lint there: run_odoo_lint is a no-op

        def __init__(self, *_a):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_e):
            pass

        def left(self):
            return 100

    def fake_install(sb, extra, name):
        seen["tags"] = [a for a in extra if a.startswith("--test-tags")][0]
        return True, [], "2026-10-17 15:58:07,044 1 INFO try_x odoo.tests.result: 0 failed, 0 error(s) of 1 tests\n"
    buf = io.StringIO()
    nocard = mock.patch.object(cmd_try.project, "find_card", return_value=None)
    with mock.patch.object(cmd_try, "Sandbox", FakeSb), mock.patch.object(cmd_try, "install", fake_install), nocard, \
            mock.patch.object(cmd_try.live, "psql", return_value="installed"), \
            mock.patch.object(cmd_try, "free_port", return_value=8091), contextlib.redirect_stdout(buf):
        with mock.patch.dict(os.environ, {"ODOO_AGENT_TEST_DB": "copy"}):           # a harness run on a copy
            rc = cmd_test.run([m, "--changed", "models/a.py", "--db", "copy"])
    text = buf.getvalue()
    assert seen["tags"] == "--test-tags=/shop_x,-/shop_x:TestTour", seen
    assert "browser tests skipped (TestTour): no changed file under static/ or views/" in text, text
    assert "test_lost.py is not imported in tests/__init__.py" in text and rc == 1, text
    assert "1 Python tests ran: 0 failed, 0 errors" in text, text
    os.remove(os.path.join(m, "tests", "test_logic.py"))
    os.remove(os.path.join(m, "tests", "test_lost.py"))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert cmd_test.run([m]) == 0
    assert "no tests" in buf.getvalue()

# Hoot console -> one problem per failed test, counts in the note
res = {"ok": False, "verdict": "FAIL", "hoot": {"result": "FAIL", "seconds": 42}, "issues": ["warning: font"], "console": [
    'trace: [ERROR] %ccolor:#9f1239  HootError: test "fills the street" timed out after 15000 milliseconds\n at x.js:1',
    'error: [HOOT] Test "@m/m/fills the street" failed:\n\nFailed assertions:\n\n1. [assertions] none were run\n',
    'error: [HOOT] Test "@m/m/other" failed:\n\nFailed assertions:\n\n1. [assertions] expected 2 got 3\n',
    'log: [HOOT] "@m" ended %ccolor:#714b67  (passed: 4 / failed: 2 / time: 31619 ms)']}
assert cmd_test.hoot_report(res) == (["hoot FAIL @m/m/fills the street: timed out after 15000 milliseconds",
                                      "hoot FAIL @m/m/other: 1. [assertions] expected 2 got 3"],
                                     ["Hoot JS tests: FAIL: 4 passed, 2 failed (42 s)"]), cmd_test.hoot_report(res)
# "[errors] 1 unverified error(s)" alone hid the cause for 22 runs: the thrown error and where it came from stay
res = {"ok": False, "result": "FAIL", "seconds": 9, "console": [
    'error: Error: Cannot find a definition for model "discuss.channel": could not get model from server environment\n'
    '    at getModel (http://h/web/static/lib/hoot/hoot.js:10:5)\n    at mock (http://h/web/assets/1/web.assets_unit_tests_setup.min.js:9:1)'
    '\n    at MockServer.x (http://h/m/static/tests/m.test.js:7:3)',
    'error: [HOOT] Test "@m/m/list" failed:\n\nFailed assertions:\n\n1. [toBe] expected values to be strictly equal\n'
    '> Expected: 1\n> Received: 0\n\n2. [errors] 1 unverified error(s)\n\nError during test:\n\n'
    'Cannot find a definition for model "discuss.channel": could not get model from server environment color:#714b67;font-weight:bold\n',
    'log: [HOOT] "@m" ended (passed: 0 / failed: 1 / time: 5 ms)']}
with tempfile.TemporaryDirectory() as cache, mock.patch("odoo_agent.disk_cache.BASE", cache):
    probs, notes = cmd_test.hoot_report(res, "m")
    assert probs == ['hoot FAIL @m/m/list: 1. [toBe] expected values to be strictly equal | > Expected: 1 | > Received: 0 | '
                     '2. [errors] 1 unverified error(s) | Cannot find a definition for model "discuss.channel": could not '
                     'get model from server environment | at MockServer.x (http://h/m/static/tests/m.test.js:7:3)'], probs
    assert notes[0] == "Hoot JS tests: FAIL: 0 passed, 1 failed (9 s)" and notes[1].startswith("browser console"), notes
    assert "at getModel" in open(notes[1].rsplit(": ", 1)[1]).read()            # the whole console, lib frames too
    assert notes[2].startswith("rerun only the JS tests") and "test <module dir> --js" in notes[2], notes
    # the same first failure as the last run of the module: the whole failure block and one line, once per repeat
    outs = []
    for p in (probs, probs, ["hoot FAIL @m/m/other: x"]):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd_test.repeat_note("/tmp/m", p)
        outs.append(buf.getvalue())
    assert outs[0] == "" and outs[2] == "", outs
    assert outs[1].count("same failure as the last run") == 1 and "    > Received: 0" in outs[1], outs[1]

# ── cleanup on every exit path ───────────────────────────────────────────────
calls = []


def fake_run(cmd, **_kw):
    calls.append(cmd)
    return subprocess.CompletedProcess(cmd, 0, "", "")


def sandbox():
    sb = object.__new__(cmd_try.Sandbox)
    sb.tool, sb.mod, sb.template, sb.db, sb.moddir = "try", "m", "scratch20", "try_1_abc", "/nonexistent/m"
    sb.old, sb.tmp, sb.on_card = {}, None, False
    return sb


with mock.patch.object(cmd_try.subprocess, "run", fake_run), mock.patch.object(cmd_try, "sweep"):
    for boom in (RuntimeError("crash"), "signal"):
        calls.clear()
        try:
            with sandbox() as sb:
                assert ["createdb", "-T", "scratch20", "try_1_abc"] in calls
                tmp = sb.tmp
                if boom == "signal":
                    os.kill(os.getpid(), signal.SIGTERM)     # the handler turns it into SystemExit -> __exit__
                    time.sleep(1)
                raise boom
        except (RuntimeError, SystemExit) as e:
            assert boom != "signal" or "stopped by signal" in str(e), e
        assert ["dropdb", "--if-exists", "--force", "try_1_abc"] in calls, calls
        assert not os.path.exists(tmp)
    assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL     # handlers restored

# the project DB (--db card): nothing created, nothing dropped, our temp dir still removed
with mock.patch.object(cmd_try.subprocess, "run", fake_run), mock.patch.object(cmd_try, "sweep") as sw:
    calls.clear()
    sb = sandbox()
    sb.on_card, sb.db = True, "proj20"
    with sb:
        tmp = sb.tmp
    assert calls == [] and not sw.called and not os.path.exists(tmp), calls

# ── ONE database per project: the card's db for everything (no scratch, no test_db, no copy to choose); no card / no db /
# a missing db stops with what the user does; a --db the agent passes is noted and not used ──
with tempfile.TemporaryDirectory() as d:
    fn = os.path.join(d, "p.md")
    open(fn, "w").write("path: /p\ndb: proj20\ntest_db: copy\n\n# notes\n")
    card1 = cmd_try.project.parse_card(fn)
    _env = {k: v for k, v in os.environ.items() if k != "ODOO_AGENT_TEST_DB"}
    with mock.patch.dict(os.environ, _env, clear=True):
        with mock.patch.object(cmd_try.live, "psql", return_value="1"):
            assert cmd_try.db_choice(card1, "/x/m", {"db": None, "remember": False}) == (True, None)   # test_db: ignored
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                assert cmd_try.db_choice(card1, "/x/m", {"db": "copy", "remember": False}) == (True, None)
            assert "--db copy is not used: this project runs everything on its database proj20" in err.getvalue(), err.getvalue()
        for crd, psql, want in ((None, "1", "has no project card"), (cmd_try.project.parse_card_text("db: ?\n")[0:1] + ("c.md",), "1",
                                                                    "names no database"),
                                (card1, "", "does not exist here")):
            with mock.patch.object(cmd_try.live, "psql", return_value=psql):
                try:
                    cmd_try.db_choice(crd, "/x/m", {"db": None, "remember": False})
                    raise AssertionError(want)
                except SystemExit as e:
                    assert want in str(e), (want, e)
    with mock.patch.dict(os.environ, {"ODOO_AGENT_TEST_DB": "copy"}):                    # a harness still gets its copy
        assert cmd_try.db_choice(card1, "/x/m", {"db": None, "remember": False}) == (False, None)
print("ok: one database per project")

# ── the harness choice (ODOO_AGENT_TEST_DB: benchmarks, this suite): test_db / browser_tests, a QUESTION when unset ──
with tempfile.TemporaryDirectory() as d:
    fn = os.path.join(d, "p.md")
    open(fn, "w").write("path: /p\ndb: proj20\nbrowser_tests: ask\n\n# notes\nkeep me\n")
    card = lambda: cmd_try.project.parse_card(fn)  # noqa: E731
    assert cmd_try.options(["m", "--db", "card", "--remember", "--budget", "9"]) == \
        (["m"], 9, {"db": "card", "browser": None, "remember": True})
    assert cmd_try.rule(card(), "test_db", None, ("card", "copy")) is None
    assert cmd_try.rule(card(), "browser_tests", None, ("always", "never")) is None          # "ask" = undecided
    with mock.patch.dict(os.environ, {"ODOO_AGENT_TEST_DB": "copy"}):
        assert cmd_try.rule(card(), "test_db", None, ("card", "copy")) == "copy"             # runs
        assert cmd_try.rule(card(), "test_db", "card", ("card", "copy")) == "copy"           # the runner's db wins
    with mock.patch.dict(os.environ, {"ODOO_AGENT_BROWSER_TESTS": "never"}):
        assert cmd_try.rule(card(), "browser_tests", "always", ("always", "never")) == "always"  # other flags win
    try:
        cmd_try.rule(card(), "test_db", "a b;drop", ("card", "copy"))
        raise AssertionError("bad value accepted")
    except SystemExit as e:
        assert "card, copy" in str(e)
    assert cmd_try.rule(card(), "test_db", "scratch20", ("card", "copy")) == "scratch20"     # an existing DB's name
    with mock.patch.object(cmd_try.live, "psql", return_value="1"):                         # it exists: reused, kept
        assert cmd_try._harness_choice(None, "/x/m", {"db": "scratch20", "remember": False}) == ("scratch20", None)
    with mock.patch.object(cmd_try.live, "psql", return_value=""):
        try:
            cmd_try._harness_choice(None, "/x/m", {"db": "nosuchdb", "remember": False})
            raise AssertionError("missing database accepted")
        except SystemExit as e:
            assert "no database 'nosuchdb'" in str(e)
    on, q = cmd_try._harness_choice(card(), "/x/shop_x", {"db": None, "remember": False})
    # the project's own database is never offered: odoo-agent only reads it
    assert not on and "project DB" not in q and "copy of scratch" in q and "--db NAME" in q, q
    on, q = cmd_try._harness_choice(None, "/x/shop_x", {"db": None, "remember": False})    # no card: ASKED, never a silent copy
    assert not on and "--db NAME" in q and "--db copy" in q and "project DB" not in q, q
    # --db card (or the project database by name) runs on a throwaway copy OF THE PROJECT DATABASE: it is only read
    with mock.patch.object(cmd_try.live, "psql", return_value="1"):
        got = cmd_try._harness_choice(card(), "/x/m", {"db": "card", "remember": True})
        assert got == ("proj20", None) and isinstance(got[0], cmd_try.CopyOf), got
        assert isinstance(cmd_try._harness_choice(card(), "/x/m", {"db": "proj20", "remember": False})[0], cmd_try.CopyOf)
        # the card's saved choice beats a database name the model makes up (a session tested in odoo19-test-db)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            got = cmd_try._harness_choice(card(), "/x/m", {"db": "odoo19-test-db", "remember": False})
        assert isinstance(got[0], cmd_try.CopyOf) and got[0] == "proj20" and "is not used" in err.getvalue(), got
    with mock.patch.object(cmd_try.live, "psql", return_value=""):                       # the card's db is gone
        try:
            cmd_try._harness_choice(card(), "/x/m", {"db": None, "remember": False})
            raise AssertionError("missing project database accepted")
        except SystemExit as e:
            assert "does not exist here" in str(e), e
    text = open(fn).read()
    assert text.startswith("path: /p\ndb: proj20\nbrowser_tests: ask\ntest_db: card\n\n") and "keep me" in text, text
    # a copy of the project database: Sandbox copies it (not scratchNN); no scratchNN here: the project's db instead
    with mock.patch.object(cmd_try.project, "find_source", return_value="/src"), \
            mock.patch.object(cmd_try.project, "find_card", return_value=card()), \
            mock.patch.object(cmd_try, "addons_path", return_value=""), mock.patch.object(cmd_try, "python", return_value=""), \
            mock.patch.object(cmd_try.project, "major", return_value="19"), contextlib.redirect_stderr(io.StringIO()):
        with mock.patch.object(cmd_try.live, "psql", return_value="1"), \
                mock.patch.dict(os.environ, {"ODOO_AGENT_TEST_DB": "copy"}):
            assert cmd_try.Sandbox("/x/m", 9, "test", cmd_try.CopyOf("proj20")).template == "proj20"
            assert cmd_try.Sandbox("/x/m", 9, "test", False).template == "scratch19"
        # outside a harness: never a copy (the user: one database per project, no scratch, no throwaway copies)
        with mock.patch.dict(os.environ, {k: v for k, v in os.environ.items() if k != "ODOO_AGENT_TEST_DB"}, clear=True):
            try:
                cmd_try.Sandbox("/x/m", 9, "test", False)
                raise AssertionError("a copy was made outside a harness")
            except SystemExit as e:
                assert "never on a copy" in str(e), e
    # unset -> try / test return the question (exit 3), no database touched
    open(fn, "w").write("path: /p\ndb: proj20\n\nnotes\n")
    m = os.path.join(d, "shop_x")
    os.makedirs(os.path.join(m, "tests"))
    open(os.path.join(m, "__manifest__.py"), "w").write("{}")
    open(os.path.join(m, "tests", "__init__.py"), "w").write("from . import test_ui\n")
    open(os.path.join(m, "tests", "test_ui.py"), "w").write("class TestTour(HttpCase):\n    def test_t(self):\n"
                                                             "        self.start_tour('/odoo', 'x')\n")
    buf = io.StringIO()
    # one database per project: try asks nothing and goes to the card's database; test still asks the browser question
    _env = {k: v for k, v in os.environ.items() if k != "ODOO_AGENT_TEST_DB"}
    with mock.patch.dict(os.environ, _env, clear=True), mock.patch.object(cmd_try.project, "find_card", return_value=card()), \
            mock.patch.object(cmd_try.live, "psql", return_value="1"), \
            mock.patch.object(cmd_try, "Sandbox", side_effect=RuntimeError("the card's database")), \
            contextlib.redirect_stdout(buf):
        _cwd = os.getcwd()
        try:
            cmd_try.run([m])
            raise AssertionError("try asked instead of running on the card's database")
        except RuntimeError as e:
            assert "the card's database" in str(e)
        finally:
            os.chdir(_cwd)                            # odoo-check's static pass chdirs into the module (removed later)
        assert cmd_test.run([m, "--changed", "views/v.xml"]) == 3
    out = buf.getvalue()
    assert out.count("QUESTION") == 1 and "--db NAME" not in out and "--browser always|never" in out, out
    assert "browser tour tests (TestTour, about 1 min)" in out, out
    # answered + remembered: the next call asks nothing and the tour is skipped by the rule
    seen = {}
    buf = io.StringIO()
    with mock.patch.object(cmd_try.project, "find_card", side_effect=lambda *_: card()), \
            mock.patch.object(cmd_try, "Sandbox", FakeSb), mock.patch.object(cmd_try, "install", fake_install), \
            mock.patch.object(cmd_try.live, "psql", return_value="installed"), \
            mock.patch.object(cmd_try, "free_port", return_value=8091), contextlib.redirect_stdout(buf):
        with mock.patch.dict(os.environ, {"ODOO_AGENT_TEST_DB": "copy"}):           # a harness run on a copy
            cmd_test.run([m, "--changed", "views/v.xml", "--db", "copy", "--browser", "never", "--remember"])
            cmd_test.run([m, "--changed", "views/v.xml"])
    assert "QUESTION" not in buf.getvalue() and "browser_tests: never (project rule)" in buf.getvalue(), buf.getvalue()
    assert "test_db: copy" in open(fn).read() and "browser_tests: never" in open(fn).read()
    assert seen["tags"] == "--test-tags=/shop_x,-/shop_x:TestTour", seen

# a stray process (e.g. a tour's Chrome) is found by its temp dir / db name in argv and killed by PID
token = f"odoo-agent-try_unit_{os.getpid()}"
p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", token])
time.sleep(0.3)
assert cmd_try.strays([token]) == [p.pid]
cmd_try.kill([p.pid])
assert p.wait(5) == -signal.SIGKILL

# options + stale sweep only drops try_<dead pid>_* copies
assert cmd_try.options(["m", "--budget", "60"])[:2] == (["m"], 60)
dropped = []
with mock.patch.object(cmd_try.subprocess, "run", return_value=subprocess.CompletedProcess(
        [], 0, f"try_{os.getpid()}_aa\ntry_999999_bbbbbb\ntry_manual\n", "")), mock.patch.object(cmd_try, "drop", dropped.append):
    cmd_try.sweep()
assert dropped == ["try_999999_bbbbbb"], dropped

# ── MCP: listed, loaded upfront, run as a subprocess ─────────────────────────
tools = {t["name"]: t for t in mcp_server.tool_list()}
assert tools["odoo_try"]["_meta"]["anthropic/alwaysLoad"] and "changed" in tools["odoo_test"]["inputSchema"]["properties"]
with mock.patch.object(mcp_server, "sandboxed", return_value=("try m: no problems", False)) as sbx:
    r = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "odoo_test", "arguments": {"module_dir": "m", "changed": "a.py"}}})
assert sbx.call_args[0] == ("test", {"module_dir": "m", "changed": "a.py"}) and not r["result"]["isError"]
def fake_popen(out, rc):
    """subprocess.Popen whose run printed `out` (into the file sandboxed gives it) and ended with `rc`."""
    def make(argv, stdout=None, **kw):
        stdout.write(out)
        return mock.Mock(returncode=rc, wait=mock.Mock(return_value=rc))
    return mock.patch.object(subprocess, "Popen", side_effect=make)


with fake_popen("try m: 1 problem", 1) as pop:
    text, err = mcp_server.sandboxed("try", {"module_dir": "/x/m", "budget": "60"})
assert pop.call_args[0][0][1:] == ["try", "/x/m", "--budget", "60"] and not err and text == "try m: 1 problem"   # problems are the answer, not a failed call
with fake_popen("test m: no problems", 0) as pop:                                # the kept-copy JS loop
    mcp_server.sandboxed("test", {"module_dir": "/x/m", "js": "true"})
assert pop.call_args[0][0][1:] == ["test", "/x/m", "--budget", "300", "--js"], pop.call_args
assert "js" in tools["odoo_test"]["inputSchema"]["properties"]

# harness's skeleton / example: listed for MCP and mapped to the CLI argv
spec = {t[0]: t for t in mcp_server.TOOLS}
assert {"odoo_skeleton", "odoo_example"} <= set(tools)
assert spec["odoo_skeleton"][4]({"module": "x_claim", "model": "x.claim", "dir": "/tmp/d"}) == \
    ["skeleton", "x_claim", "--model", "x.claim", "--dir", "/tmp/d"]
assert spec["odoo_example"][4]({"words": "return picking"}) == ["example", "return", "picking"]
assert spec["odoo_example"][4]({"words": "warranty claims", "modules": "true"}) == ["example", "--modules", "warranty", "claims"]
from odoo_agent import cli  # noqa: E402
with tempfile.TemporaryDirectory() as d, mock.patch("odoo_agent.cmd_skeleton.run", return_value=0) as sk, \
        mock.patch.object(cli, "context", return_value=(None, "/src", [], None)):
    assert cli.main(["skeleton", "x_claim", "--dir", d]) == 0 and sk.call_args[0] == ("/src", ["x_claim", "--dir", d])

# Odoo's own lint (17/18 run): nothing ran = a skip note, not "ran"; ver_tp's failure is not ver_t's; the whole assertion
with tempfile.TemporaryDirectory() as src:
    os.makedirs(os.path.join(src, "odoo", "addons", "test_lint", "tests"))
    open(os.path.join(src, "odoo", "addons", "test_lint", "tests", "t.py"), "w").write("class ManifestLinter(BaseCase):\n")
    rec = "2026-10-19 17:55:09,839 1 ERROR db odoo.addons.test_lint.tests.test_manifests: "
    fail = (rec + "FAIL: ManifestLinter.test_manifests\nTraceback\nAssertionError: Items in the first set but not the "
            "second:\n'bogus_key' : Unknown manifest keys in module '{}'.\n")
    logs = ["", rec + "Failed to load registry\nModuleNotFoundError: No module named 'astroid'\n",
            "", fail.format("ver_tp") + fail.format("ver_t") + rec + "1 failed, 0 error(s) of 3 tests when loading database\n"]
    sb = mock.Mock(src=src, odoo=lambda *_a: (0, logs.pop(0), False))
    with mock.patch.object(cmd_try, "free_port", return_value=8130), mock.patch.object(cmd_try.live, "psql", return_value=""):
        assert cmd_test.run_odoo_lint(sb, "/x/ver_t") == ([], ["Odoo's own lint skipped: ModuleNotFoundError: No module "
                                                                "named 'astroid'"])
        probs, notes = cmd_test.run_odoo_lint(sb, "/x/ver_t")
    assert probs == ["Odoo's own lint: Items in the first set but not the second: 'bogus_key' : Unknown manifest keys in "
                     "module 'ver_t'."] and notes == ["Odoo's own lint ran (ManifestLinter)"], (probs, notes)
    # test_lint already in the database (a reused one): no install start, only the lint run itself
    logs[:] = [fail.format("ver_t") + rec + "1 failed, 0 error(s) of 3 tests when loading database\n"]
    with mock.patch.object(cmd_try, "free_port", return_value=8130), \
            mock.patch.object(cmd_try.live, "psql", return_value="installed"):
        assert cmd_test.run_odoo_lint(sb, "/x/ver_t")[1] == ["Odoo's own lint ran (ManifestLinter)"] and not logs

# tests_again runs the module's jobs first only when the module defines one
from odoo_agent import try_steps  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    os.makedirs(os.path.join(d, "data"))
    open(os.path.join(d, "data", "a.xml"), "w").write('<odoo><record id="x" model="ir.actions.server"/></odoo>')
    assert not try_steps.has_crons(d)
    open(os.path.join(d, "data", "c.xml"), "w").write("<odoo><record id='j' model='ir.cron'/></odoo>")
    assert try_steps.has_crons(d)
    sb = mock.Mock(mod="m", odoo=lambda *_a, **_k: (0, "JOB_RAN Close month\nnoise\nJOB_RAN Remind\n", False))
    assert try_steps.run_jobs(sb) == ["Close month", "Remind"]
# ── try says when it did not do its job ──────────────────────────────────────
# a step the budget killed is a problem naming the test it was in (was: "skipped the second test run: budget used up")
with tempfile.TemporaryDirectory() as d:
    sb = sandbox()
    sb.tmp, sb.lock, sb.start = d, None, time.time()
    sb.left = iter([20, 0.5]).__next__

    def slow_popen(args, log, stdin=False):
        open(os.path.join(d, log), "w").write("2026-10-28 11:00:00,000 1 INFO try_1 odoo.addons.m.tests.test_m: "
                                              "Starting TestM.test_receipt_pdf ...\n")
        return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    sb.popen = slow_popen
    _rc, _log, timed = sb.odoo(["-u", "m"], "tests_again")
    assert timed and sb.cut[0][0] == "tests_again", sb.cut
    assert sb.cut[0][1].startswith("the second test run") and "it was in TestM.test_receipt_pdf" in sb.cut[0][1], sb.cut


class CutSb:
    mod, where, start, timings = "m", "on a copy of scratch20", time.time(), []
    src, db, template, on_card = "/x", "try_1_abcdef", "scratch20", False

    def __init__(self, *_a):
        self.cut = [("install", "install x"), ("tests_again", "the second test run was stopped after 870 s")]

    def left(self):
        return 0

    def __enter__(self):
        return self

    def __exit__(self, *_e):
        pass


buf = io.StringIO()
with mock.patch.object(cmd_try, "db_choice", return_value=(False, None)), mock.patch.object(cmd_try, "Sandbox", CutSb), \
        mock.patch.object(cmd_try, "module_dir", return_value="/x/m"), \
        mock.patch.object(cmd_try, "static_hangs", return_value=["tests/t.py:9: [pdf-render-hang] hangs"]), \
        mock.patch.object(cmd_try, "run_try", return_value=([], ["upgrade ran"])), contextlib.redirect_stdout(buf):
    assert cmd_try.run(["/x/m"]) == 1
out = buf.getvalue()
assert "2 problems" in out and "1. tests/t.py:9: [pdf-render-hang]" in out and "2. the second test run was stopped" in out, out
assert "install x" not in out, out                     # install reports its own timeout

# the main model could not be made: a problem, and what needed a record says "not run" (was: notes under "no problems")
import json  # noqa: E402
RES = {"stages": [["create product.product", "handled", "duplicate key value violates unique constraint "
                   "product_product_combination_uniq"], ["create tool.loan", "handled", 'null value in column "tool_id"'],
                  ["view m.form", "ok", ""]], "skipped": ["report m.receipt", "button tool.loan.action_lend"],
       "noaccess": [], "touched": {"Mark overdue": 0}, "outcomes": [], "norecord": ["tool.loan"]}
sb = mock.Mock(mod="m", moddir="/x/m", template="scratch20", leftovers=[], clashes=[], left=lambda: 0,
               odoo=lambda *_a, **_k: (0, "TRY_RESULT " + json.dumps(RES), False))
with mock.patch.object(cmd_try, "install", return_value=(True, [], "")):
    probs, notes = cmd_try.run_try(sb)
assert len(probs) == 1 and probs[0].startswith('no tool.loan record could be made (null value in column "tool_id")'), probs
assert "NOT run: report m.receipt, button tool.loan.action_lend" in probs[0], probs
assert "not run on records: scheduled job 'Mark overdue' ran with no tool.loan record to work on" in notes, notes
assert not any(n.startswith("not clicked") or "changed nothing" in n for n in notes), notes
# a hang odoo-check found first: the tests are not run again (they would wait for the budget)
sb.careful, sb.flag, sb.hangs, sb.left = False, "-u", ["x"], lambda: 500
with mock.patch.object(cmd_try, "install", return_value=(True, [], "")), \
        mock.patch.object(try_steps_mod := __import__("odoo_agent.try_steps", fromlist=["x"]), "tests_again",
                          side_effect=AssertionError("tests run again despite a hang")), \
        mock.patch.object(cmd_try, "public_routes", return_value=[]), \
        mock.patch("odoo_agent.try_portal.user_routes", return_value=[]), \
        mock.patch.object(try_steps_mod, "run_steps", return_value=([], [])), \
        mock.patch.object(try_steps_mod, "rolled_back_server", lambda _sb: contextlib.nullcontext(({}, {}, 0))):
    probs, notes = cmd_try.run_try(sb)
assert "not run: the module's tests again (a test would hang the run until the budget kills it)" in notes, notes

# odoo-check's hang rules run on every line of the test files BEFORE any Odoo run (needs a real checkout)
bench = os.path.expanduser("~/workspace/odoo20/.uibench")
if os.path.isdir(bench):
    with tempfile.TemporaryDirectory(dir=bench) as d:
        os.makedirs(os.path.join(d, "m", "tests"))
        open(os.path.join(d, "m", "__manifest__.py"), "w").write("{'name': 'm', 'depends': ['base']}\n")
        pdf = ("from odoo.tests import TransactionCase\n\n\nclass T(TransactionCase):\n    def test_pdf(self):\n"
               "        %sself.env['ir.actions.report'].with_context(force_report_rendering=True)._render_qweb_pdf('m.r', [1])\n")
        open(os.path.join(d, "m", "tests", "test_m.py"), "w").write(pdf % "")
        hangs = cmd_try.static_hangs(os.path.join(d, "m"))
        assert len(hangs) == 1 and hangs[0].startswith("tests/test_m.py:6: [pdf-render-hang]"), hangs
        open(os.path.join(d, "m", "tests", "test_m.py"), "w").write(pdf % "with self.allow_pdf_render():\n            ")
        assert cmd_try.static_hangs(os.path.join(d, "m")) == []

# the record maker: making a product.template makes its product.product variant; reuse it, never create a second one
# (product_product_combination_uniq). The functions are run from the scripts' own source with a fake env.
import ast as _ast  # noqa: E402
import contextlib as _cl  # noqa: E402
from odoo_agent import try_portal  # noqa: E402


class F:
    def __init__(self, type, comodel_name=None, required=True):
        self.type, self.comodel_name, self.required, self.store, self.compute = type, comodel_name, required, True, None


class Model:
    def __init__(self, env, name, flds):
        self.env, self._name, self._fields, self.rows = env, name, flds, []

    def search(self, _dom, limit=None, **_k):
        return Rec(self, self.rows[:1])

    def default_get(self, _names):
        return {}

    def create(self, vals):
        if self._name == "product.product" and any(r["product_tmpl_id"] == vals.get("product_tmpl_id") for r in self.rows):
            raise ValueError("duplicate key value violates unique constraint product_product_combination_uniq")
        self.rows.append({**vals, "id": len(self.rows) + 1})
        if self._name == "product.template":
            self.env["product.product"].rows.append({"product_tmpl_id": len(self.rows), "id": 1})
        return Rec(self, self.rows[-1:])

    def __bool__(self):
        return False


class Rec:
    def __init__(self, model, rows):
        self.model, self.rows = model, rows
        self.id = rows[0]["id"] if rows else False

    def __bool__(self):
        return bool(self.rows)


class Env(dict):
    cr = mock.Mock(savepoint=_cl.nullcontext)

    def __init__(self):
        super().__init__()
        self["product.template"] = Model(self, "product.template", {"name": F("char")})
        self["product.product"] = Model(self, "product.product", {"product_tmpl_id": F("many2one", "product.template")})


def defs(src, names, ns):
    tree = _ast.parse(src)
    exec(compile(_ast.Module([n for n in tree.body if isinstance(n, _ast.FunctionDef) and n.name in names], []), "x", "exec"), ns)
    if "exec(open(__DOMAIN__).read())" in src:       # the shared helpers the script loads (try_domain.py)
        exec(open(os.path.join(os.path.dirname(cmd_try.SMOKE), "try_domain.py")).read(), ns)
    return ns


fake_fields = mock.Mock(Date=mock.Mock(today=lambda: None), Datetime=mock.Mock(now=lambda: None))
env = Env()                                          # try_smoke.py: record() / value()
ns = defs(open(cmd_try.SMOKE).read(), {"record", "value"}, {"env": env, "rec_cache": {}, "fields": fake_fields, "out": [],
                                                             "as_user": env.__getitem__, "create": lambda M, v: M.create(v)})
ns["stage"] = lambda name, fn, *a: (fn(), True)[1]
assert ns["record"]("product.product") and len(env["product.product"].rows) == 1, env["product.product"].rows
env = Env()                                          # try_steps.py SETUP: make() / fill()
ns = defs(try_steps.SETUP, {"make", "fill"}, {"env": env, "fields": fake_fields, "admin": None})
assert ns["make"]("product.product") and len(env["product.product"].rows) == 1, env["product.product"].rows
env = Env()                                          # try_portal.py SETUP: make() / fill()
ns = defs(try_portal.SETUP, {"make", "fill"}, {"env": env, "fields": fake_fields, "home": None})
assert ns["make"]("product.product") and len(env["product.product"].rows) == 1, env["product.product"].rows

# a scheduled job acts on what its search() selects: try reads that domain (job code, then the methods it calls) and
# brings one record into it; a draft record gave "changed nothing" on a correct job (lent loans past their due date)
smoke_user = open(os.path.join(os.path.dirname(cmd_try.SMOKE), "try_smoke_user.py")).read()
ns = defs(smoke_user, {"domain_leaves", "searched_model", "job_domain", "wanted"},
          {"ast": _ast, "textwrap": __import__("textwrap"), "TODAY": "<today>", "fields": fake_fields,
           "SEARCHES": ("search", "search_count"), "timedelta": __import__("datetime").timedelta})
SRC = {"_cron_overdue": "    def _cron_overdue(self):\n        today = fields.Date.context_today(self)\n"
                        "        loans = self.sudo().search([('state', '=', 'lent'), ('due_date', '<', today)])\n"
                        "        loans.write({'state': 'overdue'})\n",
       "_cron_or": "    def _cron_or(self):\n        domain = ['|', ('state', '=', 'overdue'), '&', ('state', '=', 'lent'),"
                   " ('due_date', '<', fields.Date.today()), ('active', '=', True)]\n"
                   "        self.env['x.loan'].sudo().search_count(domain)\n",
       "_cron_hidden": "    def _cron_hidden(self):\n        self.search(self._domain())\n"}
src = lambda _m, name: SRC.get(name)  # noqa: E731
assert ns["job_domain"]("model._cron_overdue()", "x.loan", src) == ("x.loan", [("state", "=", "lent"), ("due_date", "<", "<today>")])
assert ns["job_domain"]("model._cron_or()", "res.company", src) == ("x.loan", [("state", "=", "overdue"), ("active", "=", True)])
assert ns["job_domain"]("model._cron_hidden()", "x.loan", src) is None        # not checked: could not read it
assert ns["job_domain"]("records = model.search([('done', '!=', True)])", "x.y", src) == ("x.y", [("done", "!=", True)])
import datetime as _dt  # noqa: E402
ns["fields"] = mock.Mock(Date=mock.Mock(today=lambda: _dt.date(2026, 10, 28)))
ns["_Skip"] = type("_Skip", (Exception,), {})
ns["env"] = None
day = F("date")
assert ns["wanted"](day, "<", "<today>") == _dt.date(2026, 9, 18) and ns["wanted"](day, ">=", "<today>") == _dt.date(2026, 10, 29)
assert ns["wanted"](F("boolean"), "!=", True) is False and ns["wanted"](F("selection"), "in", ["lent", "x"]) == "lent"
sel = F("selection")
sel.get_values = lambda _env: ["draft", "lent", "done"]
assert ns["wanted"](sel, "not in", ["draft", "done"]) == "lent"
try:
    ns["wanted"](F("many2one", "res.company"), "=", "<today>")
    raise AssertionError("a computed value of a non-date field cannot be set")
except ns["_Skip"]:
    pass

# ... and the verdict says what the job did on that record, or that its domain could not be read
class JobSb:
    mod, moddir, template = "x_loan", "/w/x_loan", "t"

    def left(self):                                   # no time left: the steps after the smoke run are skipped
        return 0

    def odoo(self, *_a, **_k):
        res = {"stages": [["cron Overdue", "ok", ""], ["cron Other", "ok", ""]], "skipped": [], "noaccess": [],
               "outcomes": [], "norecord": [], "touched": {"Overdue": 2, "Other": 0},
               "jobs": {"Overdue": {"model": "x.loan", "set": ["state = lent (by action_lend)", "due_date < today"],
                                    "changed": ["state lent -> overdue"]}}}
        return 0, "TRY_RESULT " + __import__("json").dumps(res), False
with mock.patch.object(cmd_try, "install", return_value=(True, [], "")):
    _p, notes = cmd_try.run_try(JobSb())
assert ("scheduled job 'Overdue' ran on a x.loan record set to what its domain selects (state = lent (by action_lend); "
        "due_date < today): 2 records and messages touched, on that record: state lent -> overdue") in notes, notes
assert any(n.startswith("not checked: could not read the job's domain ('Other')") for n in notes), notes

# the server of the employee pages went away (another run took its port): no session, not a try traceback
import urllib.error as _ue  # noqa: E402
with mock.patch("urllib.request.OpenerDirector.open", side_effect=_ue.URLError(ConnectionRefusedError(111, "refused"))):
    assert try_steps.login(mock.Mock(db="d"), 1, "u", "p") is None

# the card's allow: (no "copies") holds for MCP odoo_try / odoo_test too, and browser_tests: never stops the Hoot runs
from odoo_agent import permissions  # noqa: E402
with mock.patch.object(permissions, "refused_action", return_value="[odoo-agent] not allowed") as ra, \
        mock.patch.object(mcp_server, "sandboxed") as sbx:
    r = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "odoo_test", "arguments": {"module_dir": "/x/m"}}})
assert not sbx.called and r["result"]["isError"] and "not allowed" in r["result"]["content"][0]["text"], r
assert ra.call_args[0] == ({"tool_name": "Bash", "tool_input": {"command": "odoo-agent test"}}, "/x/m"), ra.call_args
with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"ODOO_AGENT_BROWSER_TESTS": "never"}), \
        mock.patch.object(cmd_try.project, "find_card", return_value=None), mock.patch.object(cmd_test, "js_only") as jo:
    m = os.path.join(d, "shop_js")
    os.makedirs(os.path.join(m, "static", "tests"))
    open(os.path.join(m, "__manifest__.py"), "w").write("{}")
    open(os.path.join(m, "static", "tests", "a.test.js"), "w").write("x")
    os.chdir(d)                                       # an earlier case left the cwd in a removed folder
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert cmd_test.run([m, "--js"]) == 0
    assert not jo.called and "browser_tests: never" in buf.getvalue(), buf.getvalue()

# a required link must match its field's domain (a tool that must be a storable product): read the domain with the
# record's own names as False, and give a new record the domain's plain AND terms (an OR is left alone)
import types as _types  # noqa: E402
_ns = {"env": {"product.product": _types.SimpleNamespace(_fields={"is_storable": 1, "company_id": 1, "type": 1})}}
exec(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "odoo_agent", "try_domain.py")).read(), _ns)
_f = _types.SimpleNamespace(domain="[('is_storable', '=', True), '|', ('company_id', '=', False), ('company_id', '=', company_id)]",
                            model_name="tool.loan")
_d = _ns["field_domain"](_f)
assert _d == [("is_storable", "=", True), "|", ("company_id", "=", False), ("company_id", "=", False)], _d
assert _ns["must"](_d, "product.product") == {"is_storable": True}, "the OR on company_id is left alone"
assert _ns["must"](["&", ("type", "in", ["consu"]), ("x.y", "=", 1)], "product.product") == {"type": "consu"}
assert _ns["field_domain"](_types.SimpleNamespace(domain="[('a', '=', parent.b)]", model_name="m")) == [], "unreadable"

# stage 10: a stored compute that depends on company_id.<a setting the module adds> is changed in Settings (the due
# date of every returned loan moves); currency_id or a plain field of the record is not a module setting
_M = lambda name, **f: _types.SimpleNamespace(_name=name, _fields={k: _types.SimpleNamespace(comodel_name=v)  # noqa: E731
                                                                   for k, v in f.items()})
_models = {"res.company": _M("res.company", loan_days=None, currency_id="res.currency"),
           "x.loan": _M("x.loan", company_id="res.company", lend_date=None)}
_ns = defs(smoke_user, {"company_path"}, {"env": _models, "co_settings": {"loan_days"}})
assert _ns["company_path"](_models["x.loan"], "company_id.loan_days") == "company_id"
assert [_ns["company_path"](_models["x.loan"], d) for d in ("company_id.currency_id", "lend_date", "company_id")] \
    == [None, None, None]
print("ok")

# every setup script sent to odoo-bin shell has its placeholders filled (the ui engine once missed __DOMAIN__: every
# portal page of screens and ui --as portal failed with "name '__DOMAIN__' is not defined")
import re as _re  # noqa: E402
from odoo_agent import try_portal as _tp, try_steps as _ts  # noqa: E402
for _script in (_tp.fill_script(_tp.SETUP, "m"), _tp.fill_script(_ts.SETUP, "m", url="http://127.0.0.1:1")):
    assert not _re.findall(r"__[A-Z]+__", _script), _re.findall(r"__[A-Z]+__", _script)
_ui_src = open(os.path.join(os.path.dirname(cmd_try.SMOKE), "cmd_ui.py")).read()
assert "fill_script(SETUP" in _ui_src, "the ui engine's portal setup must go through fill_script"
print("ok: scripts filled")

# after a run on a copy: what the user does on the project database, from the module's changed files
import subprocess as _sp, types as _ty  # noqa: E402
with tempfile.TemporaryDirectory() as _d:
    _m = os.path.join(_d, "shop")
    os.makedirs(os.path.join(_m, "static", "src")); os.makedirs(os.path.join(_m, "views"))
    for _f in ("__manifest__.py", "views/v.xml", "static/src/a.js", "models.py"):
        open(os.path.join(_m, _f), "w").write("x\n")
    _sp.run(["git", "init", "-q", _d]); _sp.run(["git", "-C", _d, "add", "-A"])
    _sp.run(["git", "-C", _d, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"])
    _sb = _ty.SimpleNamespace(moddir=_m, mod="shop", on_card=False, card=({"db": "proj"}, "c.md", ""))
    assert cmd_try.own_db_steps(_sb) == "", "nothing changed: nothing to do"
    for _f in ("models.py", "views/v.xml", "static/src/a.js"):
        open(os.path.join(_m, _f), "a").write("y\n")
    _t = cmd_try.own_db_steps(_sb)
    assert _t.startswith("on your database proj: restart") and "-u shop" in _t and "hard refresh" in _t, _t
    open(os.path.join(_m, "models.py"), "w").write("x\n"); open(os.path.join(_m, "views/v.xml"), "w").write("x\n")
    assert cmd_try.own_db_steps(_sb) == "on your database proj: hard refresh the browser (Ctrl+Shift+R, or ?debug=assets)"
    # not installed on the project database (a first try, or its install failed there): -i, not -u (which does nothing)
    open(os.path.join(_m, "models.py"), "a").write("y\n")
    _psql, cmd_try.live.psql = cmd_try.live.psql, lambda db, sql: "uninstalled" if "ir_module_module" in sql else None
    try:
        _t = cmd_try.own_db_steps(_sb)
    finally:
        cmd_try.live.psql = _psql
    assert "install the module: -i shop" in _t and "-u shop" not in _t and "restart" not in _t, _t
    # a NEW module git does not track yet, not on the project database: -i and the exact command (it said nothing, and
    # a run asked to "install it on the database" went looking for how)
    open(os.path.join(_d, "odoo-bin"), "w").write("")
    _n = os.path.join(_d, "fresh_mod")
    os.makedirs(os.path.join(_n, "views"))
    for _f in ("__manifest__.py", "views/v.xml"):
        open(os.path.join(_n, _f), "w").write("x\n")
    _sb2 = _ty.SimpleNamespace(moddir=_n, mod="fresh_mod", on_card=False,
                               card=({"db": "proj", "addons": "addons,fresh_mod", "python": "/v/bin/python"}, "c.md", ""))
    _psql, cmd_try.live.psql = cmd_try.live.psql, lambda db, sql: "uninstalled" if "ir_module_module" in sql else None
    try:
        _t = cmd_try.own_db_steps(_sb2)
    finally:
        cmd_try.live.psql = _psql
    assert "install the module: -i fresh_mod" in _t and \
        f"(the command: cd {os.path.realpath(_d)} && /v/bin/python odoo-bin --addons-path=addons,fresh_mod -d proj -i fresh_mod --stop-after-init)" in _t \
        or f"(the command: cd {_d} && /v/bin/python odoo-bin --addons-path=addons,fresh_mod -d proj -i fresh_mod --stop-after-init)" in _t, _t
print("ok: own db steps")

# a module path written relative to the Odoo checkout, given from another folder (Antigravity's bridge runs commands in
# the run folder): try / test find the module
with tempfile.TemporaryDirectory() as _d:
    _d = os.path.realpath(_d)
    open(os.path.join(_d, "odoo-bin"), "w").close()
    os.makedirs(os.path.join(_d, ".runs", "a", "mod_x")); os.makedirs(os.path.join(_d, ".runs", "a", "other"))
    open(os.path.join(_d, ".runs", "a", "mod_x", "__manifest__.py"), "w").write("{}")
    _old = os.path.dirname(os.path.abspath(__file__)); os.chdir(os.path.join(_d, ".runs", "a", "other"))
    try:
        assert cmd_try.module_dir(".runs/a/mod_x") == os.path.join(_d, ".runs", "a", "mod_x")
    finally:
        os.chdir(_old)
print("ok: checkout-relative module path")

# a run before the session's first edit is kept as the baseline; the run after the edit names what was already there
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "shop_b")
    os.makedirs(m)
    open(os.path.join(m, "__manifest__.py"), "w").write("{}")

    class BSb:
        moddir, mod = m, "shop_b"

    start = time.time() + 5                                        # the module's files are older than the session
    with mock.patch.dict(os.environ, {"ODOO_AGENT_SESSION_START": str(start)}), \
            mock.patch("odoo_agent.disk_cache.BASE", os.path.join(d, "cache")):
        old = ["menu X is seen by no role", "date_due of record 7 moved (day 3 to day 10)"]
        probs, notes = cmd_try.baseline("try", BSb(), old, [])
        assert probs == old and notes[0].startswith("before your change"), notes
        os.utime(os.path.join(m, "__manifest__.py"), (start + 10, start + 10))      # the edit
        again = [old[0], "date_due of record 9 moved (day 4 to day 11)"]       # another copy: other ids
        probs, notes = cmd_try.baseline("try", BSb(), again + ["view y: field z missing"], [])
        assert probs == ["view y: field z missing"] and notes[0].startswith("already there before your change (2"), (probs, notes)
        assert cmd_try.baseline("try", BSb(), ["view y: field z missing"], []) == (["view y: field z missing"], [])
    with mock.patch.dict(os.environ, {"ODOO_AGENT_SESSION_START": ""}):                # outside an MCP session: as is
        assert cmd_try.baseline("try", BSb(), old, []) == (old, [])
print("ok: baseline")

# a menu's records are read with the ACTION's own views (act.views: view_ids, then view_id): an action with its own
# form for accountants was reported for the fields of the model's default form (loyalty / project fields)
ns = defs(smoke_user, {"view_fields"}, {"re": __import__("re")})
ARCH = {(None, "list"): '<list><field name="name"/></list>', (None, "form"): '<form><field name="gift_card_count"/></form>',
        (12, "form"): '<form><field name="name"/><field name="credit_hold"/></form>'}
M = mock.Mock(_fields={"name": 1, "credit_hold": 1, "gift_card_count": 1},
              get_view=lambda vid, vtype: {"arch": ARCH[(vid, vtype)]})
own = mock.Mock(views=[(False, "list"), (12, "form")], view_mode="list,form", view_id=False)
assert ns["view_fields"](own, M) == ["name", "credit_hold"], ns["view_fields"](own, M)
plain = mock.Mock(views=[], view_mode="list,form", view_id=False)       # no views computed: the view_mode defaults
assert ns["view_fields"](plain, M) == ["name", "gift_card_count"], ns["view_fields"](plain, M)
print("view_fields: the action's own views")

# the template held 5 modules of another project left "to upgrade" with no code on the addons path: Odoo's
# "inconsistent states" ERROR failed every install of the module (29 try calls, none exercised it)
INC = ("2026-11-02 18:28:56,001 401497 ERROR try_x odoo.modules.loading: Some modules have inconsistent states, some "
       "dependencies may be missing: ['document_searcher_cr', 'product_markdown_cr']\n")
assert cmd_try.log_problems(INC, MOD) == [], cmd_try.log_problems(INC, MOD)
assert cmd_try.log_problems(INC.replace("'product_markdown_cr'", "'crm_ai_voice_agent'"), MOD), "the module's own stays"
with tempfile.TemporaryDirectory() as d:
    for m in ("own_mod", "dep_ok"):                   # code on the addons path
        os.makedirs(os.path.join(d, "path", m))
        open(os.path.join(d, "path", m, "__manifest__.py"), "w").write("{}")
    open(os.path.join(d, "path", "own_mod", "__manifest__.py"), "w").write("{'depends': ['dep_gone']}")
    sql = []

    def fake_psql(db, q):
        sql.append(q)
        if q.startswith("select name from ir_module_module"):
            return "base\nown_mod\ndep_ok\ndep_gone\ndep_of_dep\nother_cr\nmore_cr"
        if q.startswith("with recursive"):           # the module's dependencies, through the database's rows
            return "dep_gone\ndep_of_dep"
        return ""
    bsb = mock.Mock(db="try_1", src=os.path.join(d, "src"), paths=os.path.join(d, "path"),
                    moddir=os.path.join(d, "path", "own_mod"), mod="own_mod", broken=None, parked=False)
    os.makedirs(os.path.join(d, "src", "odoo", "addons", "base"))
    open(os.path.join(d, "src", "odoo", "addons", "base", "__manifest__.py"), "w").write("{}")
    with mock.patch.object(cmd_try.live, "psql", side_effect=fake_psql):
        assert cmd_try.broken_others(bsb) == ["other_cr", "more_cr"], sql
        assert not any(q.startswith("update") for q in sql) and not bsb.parked, "a kept database is never changed"
        bsb.broken = cmd_try.broken_others(bsb, park=True)
    up = [q for q in sql if q.startswith("update")]
    assert up == ["update ir_module_module set state = 'uninstalled' where name in ('other_cr', 'more_cr')"], up
    bsb.start, bsb.timings = time.time(), None
    out = io.StringIO()
    with contextlib.redirect_stdout(out), mock.patch.object(cmd_try, "own_db_steps", return_value=""):
        cmd_try.say("try", bsb, [], [])
    lines = out.getvalue().splitlines()
    assert lines[0].endswith("no problems") and lines[1] == (
        "  note: the database has 2 modules that are broken and unrelated to yours: other_cr, more_cr (their code is "
        "not on the addons path); they do not block your module; marked uninstalled in this throwaway copy only, the "
        "template is untouched"), lines
# a kept database (not parked): the install still counts as done and Odoo's own list names the modules
ksb = mock.Mock(moddir=MOD, mod="crm_ai_voice_agent", broken=None, install_flag=lambda: "-i",
                odoo=lambda *a: (0, INC, False))
assert cmd_try.install(ksb)[:2] == (True, []) and ksb.broken == ["document_searcher_cr", "product_markdown_cr"], ksb.broken
print("ok: unrelated broken modules of the template")


# the first failure comes inline under the problems (assertion, traceback tail, install error), short: the model opened
# the report file to see what failed
def said(probs):
    out = io.StringIO()
    fsb = mock.Mock(mod="crm_ai_voice_agent", moddir=MOD, where="on a copy of t", start=time.time(), timings=None,
                    broken=None)
    with contextlib.redirect_stdout(out), mock.patch.object(cmd_try, "own_db_steps", return_value=""), \
            mock.patch.object(cmd_try, "baseline", lambda tool, sb, p, n: (p, n)):
        cmd_try.say("test", fsb, probs, [])
    return out.getvalue()


_f, _e, _r, tprobs = cmd_test.parse(TLOG, MOD)
text = said(tprobs)
assert "  the first failure in full:" in text, text
block = [ln for ln in text.split("the first failure in full:\n", 1)[1].splitlines() if ln.startswith("    ")]
assert block[0].strip() == "ERROR: TestA.test_dial" and "AttributeError: 'ir.config_parameter'" in block[-1], block
assert not cmd_try.RECORD.search(text.split("in full:", 1)[1].replace("    ", "")), "the log prefix is left out"
iprobs = ["install: " + p for p in cmd_try.log_problems(LOG, MOD)]          # an install error: its traceback
text = said(iprobs)
assert "ImportError: cannot import name 'make_json_response'" in text.split("in full:", 1)[1] and \
    'File "' + MOD + '/controllers/main.py", line 11' in text, text
LONG = ("2026-10-17 15:58:06,901 1 ERROR try_x odoo.addons.m.tests.t: FAIL: TestB.test_long\nTraceback (most recent call last):\n"
        + "".join(f'  File "/w/odoo20/odoo/x{i}.py", line {i}, in f\n    f()\n' for i in range(40))
        + "AssertionError: 3 != 4\n2026-10-17 15:58:07,044 1 ERROR try_x odoo.tests.result: 1 failed, 0 error(s) of 1 tests\n")
text = said(cmd_test.parse(LONG, MOD)[3])
block = [ln for ln in text.split("the first failure in full:\n", 1)[1].splitlines() if ln.startswith("    ")]
assert len(block) <= cmd_try.INLINE and block[-1].strip() == "AssertionError: 3 != 4" and "lines cut" in text, block
assert "the first failure" not in said(["no crm.lead record could be made"]), "no block, no inline part"
print("ok: the first failure inline")


# a scheduled job that hangs (a lock wait, a query or a loop over all history) is stopped at its own limit and named
# first; before, one hung job waited for the whole budget and took every other smoke result with it
import ast as _ast2  # noqa: E402
import psycopg2.errors as _pge  # noqa: E402
_src = open(os.path.join(os.path.dirname(cmd_try.SMOKE), "try_smoke_user.py")).read()
assert "run_limited(c.name, " in _src and "JOB_LIMIT = __JOB_LIMIT__" in open(cmd_try.SMOKE).read()
_ns = {"env": mock.MagicMock()}
_ns["env"].cr.fetchone.return_value = ["0"]
exec(compile(_ast2.Module([n for n in _ast2.parse(_src).body if getattr(n, "name", "") in ("JobTimeoutError", "run_limited")],
                          []), "<string>", "exec"), _ns)
_t0 = time.time()
try:
    _ns["run_limited"]("Monthly close", lambda: time.sleep(30), 0)       # Python: the alarm 5 s after the limit
    raise AssertionError("a job past its limit was not stopped")
except _ns["JobTimeoutError"] as e:
    assert str(e) == "scheduled job 'Monthly close' did not finish in 0 s: still running its Python code", e
assert time.time() - _t0 < 10 and signal.alarm(0) == 0
assert mock.call("SET statement_timeout = %s", ["0s"]) in _ns["env"].cr.execute.call_args_list


class _Canceled(_pge.QueryCanceled):
    cursor = mock.Mock(query=b'UPDATE "res_company" SET "commission_last_closed" = 1')
    diag = mock.Mock(context='while updating tuple (0,5) in relation "res_company"')


def _locked():
    raise _Canceled("canceling statement due to statement timeout")


try:
    _ns["run_limited"]("Monthly close", _locked, 60)
    raise AssertionError("a statement timeout was not reported as the job's limit")
except _ns["JobTimeoutError"] as e:
    _said = str(e)
assert _said == ("scheduled job 'Monthly close' did not finish in 60 s: one SQL statement still running (UPDATE "
                 '"res_company" SET "commission_last_closed" = 1), waiting for a row another transaction holds: while '
                 'updating tuple (0,5) in relation "res_company"'), _said
_tb = (f'Traceback (most recent call last):\n  File "{MOD}/models/res_company.py", line 62, in _cron_commission_close\n'
       '  File "/w/odoo20/odoo/sql_db.py", line 418, in execute\npsycopg2.errors.QueryCanceled: canceling statement\n\n'
       'The above exception was the direct cause of the following exception:\n\nTraceback (most recent call last):\n'
       '  File "<string>", line 380, in run_limited\nJobTimeoutError: ' + _said + "\n")


class HungSb:
    mod, moddir, template = "crm_ai_voice_agent", MOD, "t"

    def left(self):                                   # no time left: the steps after the smoke run are skipped
        return 0

    def odoo(self, *_a, **_k):
        res = {"stages": [["view x", "crash", "Traceback ...\nKeyError: 'x'"], ["cron Monthly close", "crash", _tb]],
               "skipped": [], "noaccess": [], "outcomes": [], "norecord": [], "touched": {}, "jobs": {}}
        return 0, "TRY_RESULT " + json.dumps(res), False


_hsb = HungSb()
with mock.patch.object(cmd_try, "install", return_value=(True, [], "")):
    _p, _n = cmd_try.run_try(_hsb)
assert _p[0] == (_said + ", at crm_ai_voice_agent/models/res_company.py:62 (_cron_commission_close); batch it (limit + "
                 "_commit_progress / a cursor of ids) or narrow its domain"), _p
assert len(_p) == 2 and _hsb.hung_jobs == ["Monthly close"], _p
_jsb = mock.Mock(mod="m", hung_jobs=["Monthly close"], odoo=mock.Mock(return_value=(0, "", False)))
try_steps_mod.run_jobs(_jsb)
assert "if c.name in ['Monthly close']:" in _jsb.odoo.call_args.kwargs["stdin"], _jsb.odoo.call_args
print("ok: a hung scheduled job is stopped at its limit and named first")

# no mail leaves a try / screens run (they run on the user's own database, with its real mail server): the block both
# scripts start with replaces smtplib's clients in their process; run in a child process, this one keeps its smtplib
import subprocess as _spm  # noqa: E402
for _f in ("try_smoke.py", "ui_engine.py"):
    _src = open(os.path.join(os.path.dirname(cmd_try.SMOKE), _f)).read()
    _block = _src[_src.index("# no mail leaves a run"):_src.index("_smtplib.SMTP = _smtplib.SMTP_SSL = _NoSmtp") + 43]
    _code = _block + "\nimport smtplib\ns = smtplib.SMTP('127.0.0.1', 1)\ns.ehlo(); s.starttls(); s.login('u', 'p')\n" \
        "assert s.send_message(None) == {} and s.sendmail('a', ['b'], 'x') == {} and not s.has_extn('SMTPUTF8')\n" \
        "assert smtplib.SMTP_SSL is smtplib.SMTP\nprint('no-mail ok')"
    _r = _spm.run([sys.executable, "-c", _code], capture_output=True, text=True, timeout=60)
    assert _r.stdout.strip() == "no-mail ok", (_f, _r.stdout, _r.stderr[-400:])
print("ok: no mail leaves a run")

# a long assertion message is cut in the answer: the report file holds every failure uncut, and the answer says where
BIG = "x" * 900
LONGMSG = ("2026-10-17 15:58:06,901 1 ERROR try_x odoo.addons.m.tests.t: FAIL: TestB.test_msg\nTraceback (most recent call last):\n"
           '  File "' + MOD + '/tests/test_b.py", line 5, in test_msg\n    self.fail(x)\n'
           f"AssertionError: state in_payment, residual {BIG} END\n"
           "2026-10-17 15:58:07,044 1 ERROR try_x odoo.tests.result: 1 failed, 0 error(s) of 1 tests\n")
text = said(cmd_test.parse(LONGMSG, MOD)[3])
rep = re.search(r"every failure in full, nothing cut: (\S+)", text)
assert rep and f"{BIG} END" in open(rep.group(1)).read() and f"{BIG} END" not in text, text
print("ok: failures uncut in the report")

# --test runs one test: tags /<module>:Class.method, and the MCP tool passes it
assert cmd_try.options(["m", "--test", "TestB.test_msg"])[0] == ["m"]

# test-setup facts said on the failure they explain (accountant's in_payment, setup_other_company, public holidays)
with tempfile.TemporaryDirectory() as _d:
    _m = os.path.join(_d, "m")
    os.makedirs(os.path.join(_m, "tests")); os.makedirs(os.path.join(_m, "models"))
    def _fail(raised):
        return cmd_test.parse("2026-10-17 15:58:06,901 1 ERROR try_x odoo.addons.m.tests.t: FAIL: TestB.test_pay\n"
                              "Traceback (most recent call last):\n" f'  File "{_m}/tests/test_b.py", line 5, in test_pay\n'
                              f"    self.assertEqual(x, y)\nAssertionError: {raised}\n"
                              "2026-10-17 15:58:07,044 1 ERROR try_x odoo.tests.result: 1 failed, 0 error(s) of 1 tests\n", _m)[3][0]
    assert "assert payment_state in ('in_payment', 'paid')" in _fail("'in_payment' != 'paid'")
    assert "payment_account_id" not in _fail("100.0 != 0.0 : amount_residual")
    open(os.path.join(_m, "tests", "test_b.py"), "w").write("cls.other = cls.setup_other_company()\n")
    assert "payment_account_id" in _fail("100.0 != 0.0 : amount_residual")
    assert "public holidays" not in _fail("datetime.date(2026, 5, 4) != datetime.date(2026, 5, 1)")
    open(os.path.join(_m, "models", "a.py"), "w").write("d = cal.plan_days(3, now, compute_leaves=True)\n")
    assert "public holidays" in _fail("datetime.date(2026, 5, 4) != datetime.date(2026, 5, 1)")
print("ok: test-setup facts on their failure")

# a report that answers 403: the error itself, the reason to look for and the saved page; previews per database
import io as _io  # noqa: E402
import urllib.error as _ue  # noqa: E402
from types import SimpleNamespace as _NS  # noqa: E402
from odoo_agent import try_steps as _ts  # noqa: E402
with tempfile.TemporaryDirectory() as _d:
    open(os.path.join(_d, "w.log"), "w").write("")
    _ts.PREVIEWS = os.path.join(_d, "previews")
    _sb = _NS(mod="m", db="try_x_main", tmp=_d, weblog="w", moddir=_d, left=lambda: 60)
    _page = (b"<html><nav>My Website Discuss Calendar</nav><div class='o_error_detail'>You are not allowed to access "
             b"'Statement' (x.statement) records.</div></html>")

    class _Web:
        def open(self, url, timeout=0):
            raise _ue.HTTPError(url, 403, "Forbidden", {}, _io.BytesIO(_page))
    probs, _notes = _ts.report_previews(_sb, _Web(), 1, [["m.report", "Statement", 7, []]])
    assert probs and "not allowed to access 'Statement'" in probs[0] and "allowed companies" in probs[0] \
        and "Discuss" not in probs[0] and "m-try_x_main" in probs[0], probs
print("ok: report 403 says why")

# the broken modules of the database, each once
from odoo_agent.cmd_try import broken_note as _bn  # noqa: E402
assert "has 2 modules" in _bn(_NS(broken=["a", "b", "a", "b"])) and "a, b (" in _bn(_NS(broken=["a", "b", "a", "b"]))
print("ok: broken modules once")

# a button stopped by a missing setting: its path never ran (named apart from the refusals that are fine)
from odoo_agent.cmd_try import setting_stops as _ss  # noqa: E402
_st = [("button x.statement.action_approve", "handled", "UserError: Set the commission bill journal in Settings first."),
       ("button x.claim.action_review", "handled", "UserError: Only new claims can be put under review."),
       ("create x.a", "handled", "UserError: Set the journal")]
assert [s.split(" (")[0] for s in _ss(_st)] == ["button x.statement.action_approve"], _ss(_st)
print("ok: a missing setting is named")

# a 403 page with no detail: its heading and first sentence, never the website menu; a wizard stopped by a setting
with tempfile.TemporaryDirectory() as _d:
    open(os.path.join(_d, "w.log"), "w").write("")
    _ts.PREVIEWS = os.path.join(_d, "previews")
    _sb = _NS(mod="m", db="d1", tmp=_d, weblog="w", moddir=_d, left=lambda: 60)
    _page = b"<html><nav>My Website Discuss Calendar</nav><h1>403: Forbidden</h1><p>could not be authorized.</p></html>"

    class _Web2:
        def open(self, url, timeout=0):
            raise _ue.HTTPError(url, 403, "Forbidden", {}, _io.BytesIO(_page))
    probs, _notes = _ts.report_previews(_sb, _Web2(), 1, [["m.report", "Statement", 7, []]])
    assert "403: Forbidden could not be authorized." in probs[0] and "Discuss" not in probs[0] and "error.html" in probs[0], probs
assert _ss([("wizard opened by Approve on x.statement", "handled", "Set the commission bill journal in the settings.")])
print("ok: 403 heading and wizard settings")

# every public route call runs in ONE rolled-back test transaction: a public remove_all route deleted every lead,
# contact and meeting of a project database when try called it on a real server. The run reads the harness's line
with tempfile.TemporaryDirectory() as _d:
    _m = os.path.join(_d, "x_crm")
    os.makedirs(os.path.join(_m, "controllers"))
    open(os.path.join(_m, "controllers", "main.py"), "w").write(
        "from odoo import http\n\n\nclass C(http.Controller):\n"
        "    @http.route('/x/api/leads/remove_all', type='jsonrpc', auth='public')\n    def remove_all(self):\n"
        "        return {}\n\n"
        "    @http.route(['/x/hook/<int:lead_id>'], type='http', auth='none')\n    def hook(self, lead_id):\n"
        "        return ''\n")
    _routes = cmd_try.public_routes(_m)
    assert sorted(_routes) == [("/x/api/leads/remove_all", "json"), ("/x/hook/<int:lead_id>", "http")], _routes
    _seen = {}

    def _odoo(args, name, stdin=None):
        _seen.update(args=args, stdin=stdin)
        rows = [{"url": "/x/api/leads/remove_all", "status": 200, "error": {"data": {"name": "KeyError"}}, "log": []},
                {"url": "/x/hook/<int:lead_id>", "status": 403, "log": []}]
        return 0, "noise\nOA_ROUTES " + json.dumps(rows) + "\n", False
    _sb = _NS(mod="x_crm", moddir=_m, odoo=_odoo)
    _found, _why = cmd_try.call_routes(_sb, _routes)
    assert _found == ["route /x/api/leads/remove_all: server error: see the reply"] and not _why, (_found, _why)
    assert _seen["args"][0] == "shell" and "--no-http" not in _seen["args"]
    _src = _seen["stdin"]
    assert "__" + "CALLS__" not in _src and "__" + "HELPERS__" not in _src and "__" + "MOD__" not in _src
    assert "commit()" not in _src.split("SETUP = ", 1)[1].split("\n\n", 1)[0], "the setup must not commit"
    compile(_src, "harness", "exec")                  # the filled-in harness is valid Python
    _sb.odoo = lambda *a, **k: (1, 'OA_ROUTES [{"harness": "AssertionError: x"}]', False)
    assert cmd_try.call_routes(_sb, _routes) == ([], ["public routes not called (the rolled-back test run did not "
                                                      "start): AssertionError: x"])
print("ok: public routes run in one rolled-back transaction")

# a handler called without the parameter it requires fails in Odoo's dispatch before its code runs: a note, not a
# problem (16 such routes held one build up); the same TypeError inside the module stays a problem
_tb = ('Traceback (most recent call last):\n  File "/o/odoo/http/routing_map.py", line 218, in route_wrapper\n'
       "TypeError: C.delete_stage() missing 1 required positional argument: 'id'")
assert cmd_try.needs_args(_tb, "/p/x_crm")
assert not cmd_try.needs_args(_tb.replace("/o/odoo/http/routing_map.py", "/p/x_crm/controllers/main.py"), "/p/x_crm")
assert not cmd_try.needs_args(_tb.replace("missing 1 required", "got an unexpected"), "/p/x_crm")
_rows = [{"url": "/x/del", "status": 200, "error": {"data": {"name": "TypeError"}}, "log": [_tb]}]
_sb = _NS(mod="x_crm", moddir="/p/x_crm", odoo=lambda *a, **k: (0, "OA_ROUTES " + json.dumps(_rows), False))
_f, _n = cmd_try.call_routes(_sb, [("/x/del", "json")])
assert _f == [] and "need parameters" in _n[0] and "/x/del" in _n[0], (_f, _n)
print("ok: routes called without their required parameters are notes")

# route problems in a controller file git shows unchanged are notes, not problems: a run was asked to fix 25 crashes
# of existing routes called without their arguments, none from the change being tried
with tempfile.TemporaryDirectory() as _d:
    _m = os.path.join(_d, "x_crm")
    os.makedirs(os.path.join(_m, "controllers"))
    open(os.path.join(_m, "controllers", "old.py"), "w").write("@http.route('/x/old', auth='public')\ndef a(): pass\n")
    open(os.path.join(_m, "controllers", "new.py"), "w").write("@http.route('/x/new', auth='public')\ndef b(): pass\n")
    for _c in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", _d] + _c, check=True, capture_output=True)
    open(os.path.join(_m, "controllers", "new.py"), "a").write("# changed\n")
    assert cmd_try.unchanged_route_files(_m, ["/x/old", "/x/new"]) == {"/x/old"}
print("ok: existing routes' problems are notes")

# try's setups, pages and report previews run on ONE rolled-back server (try_serve_harness.py): the harness gets the
# setups without any commit, the client waits for READY, reads TRY_PORTAL / TRY_STEPS, and DONE ends the test
from odoo_agent import try_steps as _tst  # noqa: E402
with tempfile.TemporaryDirectory() as _d:
    _fed = {}

    class _Proc:
        def __init__(self):
            self.stdin = self

        def write(self, src):
            _fed["src"] = src
            open(os.path.join(_d, "pages.log"), "w").write('TRY_PORTAL {"owned": {"x.y": 3}, "shown": {}}\n'
                                                           'TRY_STEPS {"admin": "admin", "reports": [], "norecord": []}\n')
            open(os.path.join(_d, "serve.ready"), "w").close()

        def close(self):
            pass

        def poll(self):
            return None

        def wait(self, timeout=None):
            _fed["done"] = os.path.exists(os.path.join(_d, "serve.done"))

    _sb = _NS(mod="x_mod", moddir=_d, tmp=_d, left=lambda: 200, popen=lambda args, log, stdin=False: _Proc(),
              stop=lambda p: None)
    with _tst.rolled_back_server(_sb) as (_cust, _staff, _port):
        assert _cust["owned"] == {"x.y": 3} and _staff["admin"] == "admin" and _port, (_cust, _staff)
    assert _fed["done"], "DONE must be written before waiting for the rollback"
    _setup = _fed["src"].split("SETUP, READY, DONE, WAIT = ", 1)[1]
    assert "env.cr.commit()" not in _setup and "flush_all" in _setup and "allow_requests" in _fed["src"]
    compile(_fed["src"], "serve-harness", "exec")
print("ok: setups, pages and previews run on one rolled-back server")

# a report that never answers (or a dropped connection) is one finding, and the run goes on: a raw TimeoutError used to
# end the whole try run and lose every other result
import types  # noqa: E402
import urllib.error  # noqa: E402
from odoo_agent import try_steps  # noqa: E402
_t = tempfile.mkdtemp()
open(os.path.join(_t, "pages.log"), "w").close()
_sb = types.SimpleNamespace(mod="m", db="d", tmp=_t, weblog="pages", moddir=_t, left=lambda: 500)


class _Web:
    def __init__(self, *errs):
        self.errs = list(errs)

    def open(self, *a, **kw):
        raise self.errs.pop(0)


with mock.patch.object(try_steps, "PREVIEWS", _t):
    probs, _n = try_steps.report_previews(_sb, _Web(TimeoutError("timed out"), urllib.error.URLError(TimeoutError()),
                                                    ConnectionResetError("reset")),
                                          8090, [("m.slow", "Slow", 1), ("m.slow2", "Slow 2", 1), ("m.drop", "Drop", 1)])
assert len(probs) == 3 and "no answer within 120 s" in probs[0] and "no answer within 120 s" in probs[1], probs
assert "connection failed (ConnectionResetError" in probs[2], probs
found = try_steps.employee_pages(_sb, _Web(TimeoutError("timed out"), TimeoutError("timed out")), 8090, ["/my/things"])
assert len(found) == 2 and all("no answer within 30 s" in f for f in found) and "has_access" not in found[0], found
print("ok: a report or page that never answers is one finding, try goes on")
