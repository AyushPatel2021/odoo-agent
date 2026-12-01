"""Run: python3 tests/test_review_followups.py
Checks core-flow-access severity, the t-call old syntax rule, and the checkout memo / index cache cleanup.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sqlite3
import subprocess
import sys
import tempfile

REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, REPO)
from odoo_agent import disk_cache, index, verify_traps2, verify_upgrade as vu  # noqa: E402


def write(base, files):
    for rel, body in files.items():
        p = os.path.join(base, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(body)


def git(cwd, *a):
    subprocess.run(["git", "-C", cwd, "-c", "user.email=t@t", "-c", "user.name=t", *a], check=True, capture_output=True)


# core-flow-access is a heuristic: ERROR only on a module being built now, WARN on one that already existed
MV = ["class M(models.Model):", "    _inherit = 'account.move'", "    def _post(self, soft=True):",
      "        res = super()._post(soft)", "        self._make()", "        return res", "    def _make(self):",
      "        rules = self.env['x.rule'].search([])"]
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "repo", "x_comm")
    write(m, {"__manifest__.py": "{'name': 'x', 'depends': ['account']}", "models/rule.py":
              "from odoo import models\nclass R(models.Model):\n    _name = 'x.rule'\n",
              "security/ir.access.csv": "id,name,model_id,group_id/id,operation,domain\na,a,x.rule,account.group_account_user,r,\n"})
    sev = lambda: [g[1] for g in verify_traps2._compute_access("\n".join(MV), MV, set(range(1, 9)), m, {})
                   if g[2] == "core-flow-access"]
    assert sev() == ["ERROR"], sev()                                # no git: a module being built
    repo = os.path.join(d, "repo")
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "x")
    vm = __import__("odoo_agent.verify_module", fromlist=["x"])
    vm.is_new_module.cache_clear()
    assert sev() == ["WARN"], sev()                                 # local-only repo, module in its first commit: existing
    write(os.path.join(repo, "x_two"), {"__manifest__.py": "{'name': 'two'}"})
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "two")
    assert vm.is_new_module(os.path.join(repo, "x_two"))            # added in a later local commit: being built
    git(d, "clone", "-q", "--bare", repo, os.path.join(d, "remote.git"))
    git(repo, "remote", "add", "origin", os.path.join(d, "remote.git"))
    git(repo, "fetch", "-q", "origin")
    __import__("odoo_agent.verify_module", fromlist=["x"]).is_new_module.cache_clear()      # lru_cache per process
    assert sev() == ["WARN"], sev()                                 # pushed: it existed before this session
print("13 ok")

# t-call old syntax: a t-set in a t-call body is lost only for the CALLED template (odoo20 ir_qweb.py:2740, :838);
# the body itself gets values.copy() (ir_qweb.py:2693). ERROR only when the callee reads the name
with tempfile.TemporaryDirectory() as d:
    lib = os.path.join(d, "lib.xml")
    open(lib, "w").write('<odoo>\n<template id="layout">\n  <title t-out="page_title"/>\n  <t t-out="0"/>\n</template>\n'
                         '<template id="plain">\n  <div><t t-out="0"/></div>\n  <t t-call="x_mod.deep"/>\n</template>\n'
                         '<template id="deep">\n  <span t-esc="deep_name"/>\n</template>\n</odoo>\n')
    RECS = {"x_mod.layout": (lib, 2, 5), "x_mod.plain": (lib, 6, 9), "x_mod.deep": (lib, 10, 12)}

    class IX:
        def q(self, sql, args):
            return [RECS[args[0]]] if args[0] in RECS else []
    page = os.path.join(d, "page.xml")
    open(page, "w").write(
        '<odoo>\n<template id="p">\n'
        '  <t t-call="x_mod.layout">\n    <t t-set="page_title" t-value="\'Partners\'"/>\n  </t>\n'       # 4 reads
        '  <t t-call="x_mod.plain">\n    <t t-set="body_only" t-value="1"/>\n    <span t-out="body_only"/>\n  </t>\n'
        '  <t t-call="x_mod.plain">\n    <t t-set="nobody" t-value="1"/>\n  </t>\n'                       # 11 quiet
        '  <t t-call="x_mod.plain">\n    <t t-set="deep_name" t-value="1"/>\n  </t>\n'                    # 14 reads (deep)
        '  <t t-call="other.missing">\n    <t t-set="x" t-value="1"/>\n  </t>\n'                          # 17 unknown
        '  <t t-call="x_mod.layout" position="before">\n    <t t-set="page_title" t-value="1"/>\n  </t>\n'
        '</template>\n</odoo>\n')
    got = vu.tcall_callee_reads(IX(), page, "x_mod")
    assert got == [(4, "page_title", "x_mod.layout", "reads"), (11, "nobody", "x_mod.plain", "quiet"),
                   (14, "deep_name", "x_mod.plain", "reads"), (17, "x", "other.missing", "unknown")], got
    # wired into check_old_syntax: the script's finding stays an ERROR only when a callee reads the name
    mod = os.path.join(d, "x_mod")
    os.makedirs(os.path.join(mod, "views"))

    class SRC(IX):
        src = d
    real = vu.upgrade_findings

    def run(body):
        f = os.path.join(mod, "views", "v.xml")
        open(f, "w").write(body)
        vu.upgrade_findings = lambda src, moddir, py=None: [(f, 3, "19.1-00-t-call.py", '<t t-call="x"/>')]
        try:
            return [(x[1], x[3]) for x in vu.check_old_syntax(SRC(), mod)]
        finally:
            vu.upgrade_findings = real
    out = run('<odoo>\n<template id="p">\n  <t t-call="x_mod.layout">\n    <t t-set="page_title" t-value="1"/>\n'
              '  </t>\n</template>\n</odoo>\n')
    assert len(out) == 1 and out[0][0] == "ERROR" and "x_mod.layout reads page_title" in out[0][1], out
    assert run('<odoo>\n<template id="p">\n  <t t-call="x_mod.plain">\n    <t t-set="nobody" t-value="1"/>\n'
               '  </t>\n</template>\n</odoo>\n') == []
    out = run('<odoo>\n<template id="p">\n  <t t-call="other.missing">\n    <t t-set="y" t-value="1"/>\n'
              '  </t>\n</template>\n</odoo>\n')
    assert [o[0] for o in out] == ["WARN"], out
    # addressed to the file and line the script rewrites, not __manifest__.py:1 (models opened the manifest)
    vu.upgrade_findings = lambda src, moddir, py=None: [(os.path.join(mod, "views", "v.xml"), 4, "17.5-01-tree-to-list.py", "<list>")]
    try:
        f = vu.check_old_syntax(SRC(), mod)[0]
    finally:
        vu.upgrade_findings = real
    assert f[0] == 4 and f[4] == os.path.join(mod, "views", "v.xml") and "rewrites this line" in f[3], f
print("14 ok")

# dead code is gone
for f, name in (("cdp.py", "def new_target("), ("detect.py", "def conf_files("), ("verify_integrations.py", "def _kinds(")):
    assert name not in open(os.path.join(REPO, "odoo_agent", f)).read(), (f, name)
print("15 ok")

# checkout_memo prunes older pickles of the same slot; sparse indexes are VACUUMed; `odoo-agent cache clean`
with tempfile.TemporaryDirectory() as d:
    disk_cache.BASE = os.path.join(d, "cache")
    src = os.path.join(d, "odoo20")
    write(src, {"odoo/release.py": "x = 1\n", "addons/a.txt": "a\n"})
    git(src, "init", "-q")
    git(src, "add", ".")
    git(src, "commit", "-qm", "1")
    calls = []

    @disk_cache.checkout_memo
    def facts(src_, word):
        calls.append(word)
        return word * 2
    pickles = lambda: sorted(f for f in os.listdir(disk_cache.BASE) if f.startswith("checkout_"))
    assert facts(src, "a") == "aa" and facts(src, "b") == "bb" and len(pickles()) == 2
    open(os.path.join(src, "addons", "a.txt"), "a").write("b\n")      # a new git state: new key, recomputed
    git(src, "commit", "-qam", "2")
    disk_cache.checkout_key.cache_clear()

    @disk_cache.checkout_memo
    def facts(src_, word):                                          # noqa: F811  (a fresh process: no memory)
        calls.append(word)
        return word * 2
    assert facts(src, "a") == "aa" and calls == ["a", "b", "a"]
    assert len(pickles()) == 2, pickles()                           # the old "a" pickle was replaced, "b" kept
    # cache clean: unslotted pickles from before, older file stores, sparse indexes
    old = os.path.join(disk_cache.BASE, "checkout_verify_x_facts_0123456789abcdef.pickle")
    open(old, "wb").write(b"x")
    for i, h in enumerate(("1111111111111111", "2222222222222222")):
        p = os.path.join(disk_cache.BASE, f"file_cmd_where_parse_{h}.pickle")
        open(p, "wb").write(b"y" * 1000)
        os.utime(p, (1000 + i, 1000 + i))
    ixp = os.path.join(disk_cache.BASE, "abc.sqlite")
    con = sqlite3.connect(ixp)
    con.execute("create table t(x text)")
    con.executemany("insert into t values(?)", [("z" * 4000,)] * 3000)
    con.commit()
    con.execute("delete from t")
    con.commit()
    con.close()
    big = os.path.getsize(ixp)
    for name, fmt, root in (("gone.sqlite", str(index.FORMAT), "/nonexistent/odoo/addons"), ("v7.sqlite", "7", d),
                            ("live.sqlite", str(index.FORMAT), d)):
        c = sqlite3.connect(os.path.join(disk_cache.BASE, name))
        c.execute("create table meta(k text primary key, v text)")
        c.execute("create table roots(root text primary key, checked real)")
        c.execute("insert into meta values('format', ?)", (fmt,))
        c.execute("insert into roots values(?, 0)", (root,))
        c.commit()
        c.close()
    assert index.vacuum_if_sparse(ixp, wait=False) and os.path.exists(ixp + ".vacuumed")   # detached, once a day
    assert not index.vacuum_if_sparse(ixp, wait=False)
    before, after = disk_cache.clean()
    left = sorted(os.listdir(disk_cache.BASE))
    assert not os.path.exists(old) and "file_cmd_where_parse_2222222222222222.pickle" in left \
        and "file_cmd_where_parse_1111111111111111.pickle" not in left, left
    assert "live.sqlite" in left and "gone.sqlite" not in left and "v7.sqlite" not in left, left
    assert len(pickles()) == 2 and after < before and os.path.getsize(ixp) < big / 10, (before, after, os.path.getsize(ixp))
    env = dict(os.environ, ODOO_AGENT_CACHE=disk_cache.BASE)
    r = subprocess.run([sys.executable, os.path.join(REPO, "bin", "odoo-agent"), "cache", "clean"], env=env,
                       capture_output=True, text=True)
    assert r.returncode == 0 and "MB ->" in r.stdout, r.stdout + r.stderr
print("16 ok")
