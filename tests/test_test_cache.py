"""Run: python3 tests/test_test_cache.py
Checks that a test call on an unchanged module repeats the last result, and any edit or another database runs Odoo
again.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
import time
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_test, disk_cache  # noqa: E402

with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "shop_x")
    os.makedirs(os.path.join(m, "tests"))
    open(os.path.join(m, "__manifest__.py"), "w").write("{}")
    open(os.path.join(m, "tests", "test_a.py"), "w").write("x = 1\n")

    class Sb:
        src, mod, db, template, on_card = d, "shop_x", "scratch_x", "scratch20e", "scratch_x"

    with mock.patch.object(disk_cache, "BASE", os.path.join(d, "cache")), \
            mock.patch.object(disk_cache, "checkout_key", return_value="ck1"), \
            mock.patch.object(cmd_test.cmd_try.live, "psql", return_value="1"):       # no real database
        sb, tags = Sb(), ["/shop_x"]
        assert cmd_test.same_as_last(sb, m, tags, False) is None
        cmd_test.remember_result(sb, m, tags, False, "test shop_x on scratch_x (60 s): no problems\n", 0)
        text, rc = cmd_test.same_as_last(sb, m, tags, False)
        assert rc == 0 and "nothing changed since the run at" in text and "no problems" in text, text
        time.sleep(0.01)
        open(os.path.join(m, "tests", "test_a.py"), "w").write("x = 22\n")      # a test edited: runs again
        assert cmd_test.same_as_last(sb, m, tags, False) is None
        cmd_test.remember_result(sb, m, tags, False, "test shop_x: 1 problem\n", 1)
        assert cmd_test.same_as_last(sb, m, tags, False)[1] == 1
        sb.db = sb.on_card = "other_db"                                           # another database: runs again
        assert cmd_test.same_as_last(sb, m, tags, False) is None
        assert cmd_test.same_as_last(Sb(), m, tags + ["-/shop_x:Tour"], False) is None   # other tags: runs again
        # try keeps its own result under its own key, and says it was a try call
        assert cmd_test.same_as_last(Sb(), m, ["try"], False, "try") is None
        cmd_test.remember_result(Sb(), m, ["try"], False, "try shop_x: no problems\n", 0)
        text, rc = cmd_test.same_as_last(Sb(), m, ["try"], False, "try")
        assert rc == 0 and text.startswith("try shop_x: nothing changed since the run at "), text
        # a run that failed for the environment is never replayed: the next call runs again (A10)
        for env_fail in ("1. install: psycopg2.errors.LockNotAvailable: canceling statement due to lock timeout",
                         "1. using the module: psycopg2.OperationalError: server closed the connection unexpectedly",
                         "1. did not finish within the budget (300 s): raise --budget"):
            cmd_test.remember_result(Sb(), m, ["try"], False, f"try shop_x (34 s): 1 problem\n  {env_fail}\n", 1)
            assert cmd_test.same_as_last(Sb(), m, ["try"], False, "try") is None, env_fail
        cmd_test.remember_result(Sb(), m, ["try"], False, "try shop_x: 1 problem\n  1. install: ValueError: bad\n", 1)
        assert cmd_test.same_as_last(Sb(), m, ["try"], False, "try")[1] == 1, "a code failure still stands"
# test --js: the module's Hoot tests on ONE kept copy, built once and reused while only static/ changes; the daily
# tidy drops a kept copy unused for a day (and only the tool's own try_js_<hash> copies)
import io  # noqa: E402
import json  # noqa: E402
import subprocess  # noqa: E402
import contextlib  # noqa: E402
from odoo_agent import cmd_try, cmd_ui  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "shop_js")
    for rel, text in (("__manifest__.py", "{}"), ("models/a.py", "x = 1\n"), ("static/tests/a.test.js", "a\n")):
        os.makedirs(os.path.dirname(os.path.join(m, rel)), exist_ok=True)
        open(os.path.join(m, rel), "w").write(text)
    k0 = cmd_test.js_copy_key(m, "t", "p")
    open(os.path.join(m, "static/tests/a.test.js"), "w").write("b\n")
    assert cmd_test.js_copy_key(m, "t", "p") == k0, "a JS edit keeps the copy"
    open(os.path.join(m, "models/a.py"), "w").write("x = 2\n")
    assert cmd_test.js_copy_key(m, "t", "p") != k0, "a Python edit rebuilds it"

    class JsSb:
        template, paths, py, start, mod, where, timings = "t", "p", "py", time.time(), "shop_js", "on a copy of t", []
        db, on_card = "try_1_aa", False

        def __init__(self, *_a):
            pass

        def left(self):
            return 100

        def __enter__(self):
            return self

        def __exit__(self, *_e):
            pass
    built, calls, said = [], [], []
    base = os.path.join(d, "cache")
    with mock.patch.object(disk_cache, "BASE", base), mock.patch.object(cmd_try, "Sandbox", JsSb), \
            mock.patch.object(cmd_try, "db_choice", return_value=(False, None)), \
            mock.patch.object(cmd_test, "hoot_browser", return_value=None), \
            mock.patch.object(cmd_try, "install", lambda sb, *a: built.append(1) or (True, [], "")), \
            mock.patch.object(cmd_test.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")), \
            mock.patch.object(cmd_try, "drop"), mock.patch.object(cmd_ui, "stop"), \
            mock.patch.object(cmd_try.live, "psql", return_value="installed"), \
            mock.patch.object(cmd_try, "say", lambda tool, sb, probs, notes: said.append(notes) or 0), \
            mock.patch.object(cmd_ui, "call", lambda card, cmd, args, db=None, timeout=0: calls.append(db) or
                              {"ok": True, "result": "PASS", "seconds": 2, "console": ["(passed: 1 / failed: 0"]}):
        for _ in range(2):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                assert cmd_test.run([m, "--js"]) == 0
        kept = cmd_test.js_copy_name(m)
        assert built == [1] and calls == [kept, kept], (built, calls)        # built once, the second call reused it
        assert said[1][0] == f"reused the kept copy {kept} (no Python / XML / manifest change since it was built)" \
            and said[1][1].startswith("Hoot JS tests: PASS"), said
        open(os.path.join(m, "models/a.py"), "w").write("x = 3\n")
        with contextlib.redirect_stdout(io.StringIO()):
            cmd_test.run([m, "--js"])
        assert built == [1, 1], "a Python edit rebuilt the copy"
        mark = os.path.join(base, "js_copies", kept + ".json")
        assert json.load(open(mark))["key"] == cmd_test.js_copy_key(m, "t", "p")
    # the daily tidy: a fresh kept copy stays, an old or unmarked one goes, a database that only looks alike stays
    old = time.time() - 2 * 86400
    stale = os.path.join(base, "js_copies", "try_js_bbbbbbbb.json")
    open(stale, "w").write("{}")
    os.utime(stale, (old, old))
    dropped = []

    def psql(argv, **_k):
        if argv[0] == "dropdb":
            dropped.append(argv[-1])
        out = f"{kept}\ntry_js_bbbbbbbb\ntry_js_cccccccc\ntry_js_mine\ntry_manual\n" if "datname like" in argv[-1] else "0"
        return subprocess.CompletedProcess(argv, 0, out, "")
    with mock.patch.object(disk_cache.subprocess, "run", psql), mock.patch.object(cmd_try, "FILESTORE", os.path.join(d, "fs")):
        disk_cache.tidy(base, tmp=d)
    assert sorted(dropped) == ["try_js_bbbbbbbb", "try_js_cccccccc"], dropped
    assert os.path.exists(mark) and not os.path.exists(stale)
print("ok")

# only the changed test files run once everything was green; any other change, a helper file or a red run = all
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "shop_x")
    os.makedirs(os.path.join(m, "tests"))
    open(os.path.join(m, "__manifest__.py"), "w").write("{}")
    open(os.path.join(m, "models.py"), "w").write("x = 1\n")
    open(os.path.join(m, "tests", "__init__.py"), "w").write("from . import test_a, test_b, common\n")
    open(os.path.join(m, "tests", "test_a.py"), "w").write("class TestA(TransactionCase):\n    pass\n")
    open(os.path.join(m, "tests", "test_b.py"), "w").write("class TestB(TransactionCase):\n    pass\n")
    open(os.path.join(m, "tests", "common.py"), "w").write("def make():\n    pass\n")

    class Sb:
        src, db, template, on_card = d, "scratch_x", "scratch20e", "scratch_x"

    def touch(rel, text):
        time.sleep(0.01)
        open(os.path.join(m, rel), "w").write(text)

    with mock.patch.object(disk_cache, "BASE", os.path.join(d, "cache")), \
            mock.patch.object(disk_cache, "checkout_key", return_value="ck1"):
        g = cmd_test._green(Sb(), m)
        assert g.narrow() is None                                   # never green yet: everything
        g.record(True, None)
        touch("tests/test_b.py", "class TestB(TransactionCase):\n    x = 2\n")
        g = cmd_test._green(Sb(), m)
        assert g.narrow() == (["tests/test_b.py"], ["/shop_x:TestB"]), g.narrow()
        g.record(True, g.narrow())                                  # TestB green again: nothing left to run
        assert cmd_test._green(Sb(), m).narrow() is None
        touch("tests/test_a.py", "class TestA(TransactionCase):\n    y = 1\n")
        touch("models.py", "x = 2\n")                               # the code changed too: everything
        assert cmd_test._green(Sb(), m).narrow() is None
        cmd_test._green(Sb(), m).record(True, None)
        touch("tests/common.py", "def make():\n    return 1\n")     # a helper without a test class: everything
        assert cmd_test._green(Sb(), m).narrow() is None
        cmd_test._green(Sb(), m).record(False, None)                # a red full run forgets the green state
        touch("tests/test_a.py", "class TestA(TransactionCase):\n    y = 3\n")
        assert cmd_test._green(Sb(), m).narrow() is None

# the daily tidy: old caches, reports and tmp state go; recent ones, the private history and sync state stay
import time  # noqa: E402
from odoo_agent import disk_cache  # noqa: E402
with tempfile.TemporaryDirectory() as base, tempfile.TemporaryDirectory() as tmp:
    old = time.time() - 30 * 86400

    def put(rel, age=None, root=base):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write("x")
        if age:
            os.utime(p, (age, age))
        return p
    keep = [put("new.sqlite"), put("reports/new.txt"), put("history/abc.git/HEAD", old), put("sync/db.json", old),
            put("odoo-agent-new.json", root=tmp)]
    gone = [put("old.sqlite", old), put("old.sqlite-wal", old), put("old-analogues.json", old), put("again_x.ok", old),
            put("reports/screens/m/a.png", old), put("ui/shots/s.png", old), put("browse/shots/a.png"),
            put("history/sessions/sid1", old), put("odoo-agent-old.json", old, tmp)]
    listed = {p for p, _n in disk_cache.tidy(base, dry=True, tmp=tmp, dbs=False)}
    assert all(os.path.exists(p) for p in gone), "a dry run removes nothing"
    disk_cache.tidy(base, tmp=tmp, dbs=False)
    assert [p for p in keep if not os.path.exists(p)] == [], keep
    assert [p for p in gone if os.path.exists(p)] == [], gone
    assert os.path.join(base, "browse") in listed and os.path.join(base, "old.sqlite") in listed, listed
    assert disk_cache.daily(base, spawn=False) and not disk_cache.daily(base, spawn=False), "once a day"
    # only the tool's own database copies may ever be dropped: never a user's try_2024_backup
    from odoo_agent.cmd_try import OWN_COPY
    assert OWN_COPY.match("try_90850_a193d3") and not [n for n in ("try_2024_backup", "try_1_prod", "try_123_abcdef0",
                                                                   "try_99999999999_abcdef") if OWN_COPY.match(n)]
# test --js: the module's Hoot tests on ONE kept copy, built once and reused while only static/ changes; the daily
# tidy drops a kept copy unused for a day (and only the tool's own try_js_<hash> copies)
import io  # noqa: E402
import json  # noqa: E402
import subprocess  # noqa: E402
import contextlib  # noqa: E402
from odoo_agent import cmd_try, cmd_ui  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "shop_js")
    for rel, text in (("__manifest__.py", "{}"), ("models/a.py", "x = 1\n"), ("static/tests/a.test.js", "a\n")):
        os.makedirs(os.path.dirname(os.path.join(m, rel)), exist_ok=True)
        open(os.path.join(m, rel), "w").write(text)
    k0 = cmd_test.js_copy_key(m, "t", "p")
    open(os.path.join(m, "static/tests/a.test.js"), "w").write("b\n")
    assert cmd_test.js_copy_key(m, "t", "p") == k0, "a JS edit keeps the copy"
    open(os.path.join(m, "models/a.py"), "w").write("x = 2\n")
    assert cmd_test.js_copy_key(m, "t", "p") != k0, "a Python edit rebuilds it"

    class JsSb:
        template, paths, py, start, mod, where, timings = "t", "p", "py", time.time(), "shop_js", "on a copy of t", []
        db, on_card = "try_1_aa", False

        def __init__(self, *_a):
            pass

        def left(self):
            return 100

        def __enter__(self):
            return self

        def __exit__(self, *_e):
            pass
    built, calls, said = [], [], []
    base = os.path.join(d, "cache")
    with mock.patch.object(disk_cache, "BASE", base), mock.patch.object(cmd_try, "Sandbox", JsSb), \
            mock.patch.object(cmd_try, "db_choice", return_value=(False, None)), \
            mock.patch.object(cmd_test, "hoot_browser", return_value=None), \
            mock.patch.object(cmd_try, "install", lambda sb, *a: built.append(1) or (True, [], "")), \
            mock.patch.object(cmd_test.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")), \
            mock.patch.object(cmd_try, "drop"), mock.patch.object(cmd_ui, "stop"), \
            mock.patch.object(cmd_try.live, "psql", return_value="installed"), \
            mock.patch.object(cmd_try, "say", lambda tool, sb, probs, notes: said.append(notes) or 0), \
            mock.patch.object(cmd_ui, "call", lambda card, cmd, args, db=None, timeout=0: calls.append(db) or
                              {"ok": True, "result": "PASS", "seconds": 2, "console": ["(passed: 1 / failed: 0"]}):
        for _ in range(2):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                assert cmd_test.run([m, "--js"]) == 0
        kept = cmd_test.js_copy_name(m)
        assert built == [1] and calls == [kept, kept], (built, calls)        # built once, the second call reused it
        assert said[1][0] == f"reused the kept copy {kept} (no Python / XML / manifest change since it was built)" \
            and said[1][1].startswith("Hoot JS tests: PASS"), said
        open(os.path.join(m, "models/a.py"), "w").write("x = 3\n")
        with contextlib.redirect_stdout(io.StringIO()):
            cmd_test.run([m, "--js"])
        assert built == [1, 1], "a Python edit rebuilt the copy"
        mark = os.path.join(base, "js_copies", kept + ".json")
        assert json.load(open(mark))["key"] == cmd_test.js_copy_key(m, "t", "p")
    # the daily tidy: a fresh kept copy stays, an old or unmarked one goes, a database that only looks alike stays
    old = time.time() - 2 * 86400
    stale = os.path.join(base, "js_copies", "try_js_bbbbbbbb.json")
    open(stale, "w").write("{}")
    os.utime(stale, (old, old))
    dropped = []

    def psql(argv, **_k):
        if argv[0] == "dropdb":
            dropped.append(argv[-1])
        out = f"{kept}\ntry_js_bbbbbbbb\ntry_js_cccccccc\ntry_js_mine\ntry_manual\n" if "datname like" in argv[-1] else "0"
        return subprocess.CompletedProcess(argv, 0, out, "")
    with mock.patch.object(disk_cache.subprocess, "run", psql), mock.patch.object(cmd_try, "FILESTORE", os.path.join(d, "fs")):
        disk_cache.tidy(base, tmp=d)
    assert sorted(dropped) == ["try_js_bbbbbbbb", "try_js_cccccccc"], dropped
    assert os.path.exists(mark) and not os.path.exists(stale)
print("ok")

# the key holds every input: a copy of X and X itself are two keys, a changed template (dropped and made again, or
# written to) runs again, the database unreadable = no replay, an edit in a project module it depends on runs again
with tempfile.TemporaryDirectory() as d:
    m, dep = os.path.join(d, "proj", "shop_x"), os.path.join(d, "proj", "shop_base")
    for rel, text in ((m, "{'depends': ['shop_base', 'sale']}"), (dep, "{'depends': ['base']}")):
        os.makedirs(rel)
        open(os.path.join(rel, "__manifest__.py"), "w").write(text)
    open(os.path.join(dep, "models.py"), "w").write("x = 1\n")

    class Itself:
        src, mod, db, template, on_card, paths = d, "shop_x", "proj_db", "scratch20", "proj_db", os.path.join(d, "proj")

    class CopyOfIt(Itself):
        db, template, on_card = "try_1_ab", "proj_db", False

    state = {"stamp": "s1"}

    def fake_psql(db, sql):
        return None if state["stamp"] is None else "42" if "pg_database" in sql else state["stamp"]
    with mock.patch.object(disk_cache, "BASE", os.path.join(d, "cache")), \
            mock.patch.object(disk_cache, "checkout_key", return_value="ck1"), \
            mock.patch.object(cmd_test.cmd_try.live, "psql", fake_psql):
        cmd_test.remember_result(Itself(), m, ["try"], False, "try shop_x: no problems\n", 0)
        assert cmd_test.same_as_last(Itself(), m, ["try"], False, "try")[0].startswith(
            "try shop_x: nothing changed since the run at ")
        assert cmd_test.same_as_last(CopyOfIt(), m, ["try"], False, "try") is None, "a copy of X is not X"
        cmd_test.remember_result(CopyOfIt(), m, ["try"], False, "try shop_x: 1 problem\n", 1)
        assert cmd_test.same_as_last(CopyOfIt(), m, ["try"], False, "try")[1] == 1
        state["stamp"] = "s2"                                     # the template changed: runs again
        assert cmd_test.same_as_last(CopyOfIt(), m, ["try"], False, "try") is None
        # the database itself: a changed configuration stamp (a cron / view / setting fixed by hand) runs again too
        assert cmd_test.same_as_last(Itself(), m, ["try"], False, "try") is None, "a hand fix in the database itself"
        state["stamp"] = None                                     # not readable: never replayed
        assert cmd_test.same_as_last(Itself(), m, ["try"], False, "try") is None
        state["stamp"] = "s2"
        time.sleep(0.01)
        open(os.path.join(dep, "models.py"), "w").write("x = 22\n")           # the project module it depends on
        assert cmd_test.same_as_last(Itself(), m, ["try"], False, "try") is None
print("ok: every input in the key")

# test --js on the project's database (one database for everything): no copy is built or renamed, the module is upgraded
# there once and reused while only static/ changes, the Hoot tests run on that database
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "shop_js")
    for rel, text in (("__manifest__.py", "{}"), ("models/a.py", "x = 1\n"), ("static/tests/a.test.js", "a\n")):
        os.makedirs(os.path.dirname(os.path.join(m, rel)), exist_ok=True)
        open(os.path.join(m, rel), "w").write(text)

    class OwnSb:
        template, paths, py, start, mod, where, timings = "t", "p", "py", time.time(), "shop_js", "", []
        db, on_card = "projdb", True

        def __init__(self, *_a):
            pass

        def left(self):
            return 100

        def __enter__(self):
            return self

        def __exit__(self, *_e):
            pass
    built, calls, said, ran = [], [], [], []
    with mock.patch.object(disk_cache, "BASE", os.path.join(d, "cache")), mock.patch.object(cmd_try, "Sandbox", OwnSb), \
            mock.patch.object(cmd_try, "db_choice", return_value=(True, None)), \
            mock.patch.object(cmd_test, "hoot_browser", return_value=None), \
            mock.patch.object(cmd_try, "install", lambda sb, *a: built.append(1) or (True, [], "")), \
            mock.patch.object(cmd_test.subprocess, "run", lambda *a, **k: (ran.append(a) if "RENAME" in str(a) else None)
                              or subprocess.CompletedProcess([], 0, "", "")), \
            mock.patch.object(cmd_try, "drop", lambda *a: ran.append(a)), mock.patch.object(cmd_ui, "stop"), \
            mock.patch.object(cmd_try.live, "psql", return_value="installed"), \
            mock.patch.object(cmd_try, "say", lambda tool, sb, probs, notes: said.append((sb.where, notes)) or 0), \
            mock.patch.object(cmd_ui, "call", lambda card, cmd, args, db=None, timeout=0: calls.append(db) or
                              {"ok": True, "result": "PASS", "seconds": 2, "console": ["(passed: 1 / failed: 0"]}):
        for _ in range(2):
            with contextlib.redirect_stdout(io.StringIO()):
                assert cmd_test.run([m, "--js"]) == 0
    assert built == [1] and calls == ["projdb", "projdb"] and ran == [], (built, calls, ran)
    assert said[1][0] == "on your project DB projdb" and said[1][1][0].startswith("shop_js is up to date on projdb"), said
print("ok: test --js on the project database")


# the card's own database: a hand fix in it (a cron, a view, a setting) changes the key, a rolled-back test run does not
from unittest import mock as _mock  # noqa: E402
from odoo_agent import cmd_test as _ct  # noqa: E402


class _SB:
    on_card, db = True, "proj_db"


stamps = iter(["2026-01-01 10:00:00", "2026-01-01 10:00:00", "2026-01-02 09:00:00"])
with _mock.patch.object(_ct.cmd_try.live, "psql", side_effect=lambda db, q: "12345" if "pg_database" in q else next(stamps)):
    k1, k2, k3 = _ct.db_key(_SB()), _ct.db_key(_SB()), _ct.db_key(_SB())
assert k1 == k2 and k1 != k3, (k1, k2, k3)
print("ok: a hand fix in the card's database forces a new run")
