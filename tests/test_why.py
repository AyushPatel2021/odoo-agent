"""Run: python3 tests/test_why.py
Checks why: target kinds, file lookup, report, MCP + CLI wiring, then one real run on a scratch database copy
(WHY_NO_ODOO=1 skips it).
"""
import io
import contextlib
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "bin", "odoo-agent")
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import cmd_why, mcp_server  # noqa: E402

# ── target kinds ──
assert cmd_why.kind("/my/orders") == "route"
assert cmd_why.kind("sale.order,42") == cmd_why.kind("sale.order, 42") == "record"
assert cmd_why.kind("sale.menu_sale_config") == cmd_why.kind("sale.order") == cmd_why.kind("Sales") == "name"
assert cmd_why.kind("Sales / Configuration") == cmd_why.kind("Sales/Orders/Quotations") == "menu"

# ── the probe is valid Python once its arguments are filled in (a stray % would break the formatting) ──
compile(cmd_why.PROBE % {"args": '["demo", "record", "sale.order,1"]'}, "probe", "exec")
assert "SET TRANSACTION READ ONLY" in cmd_why.PROBE and cmd_why.PROBE.rstrip().splitlines()[-1].startswith("print(")

# ── xml id -> file:line (XML id=, CSV first column, module-prefixed ids, tests/static skipped) ──
with tempfile.TemporaryDirectory() as ws:
    mod = os.path.join(ws, "addons", "my_mod")
    for rel, text in {"__manifest__.py": "{}",
                      "security/ir.access.csv": "id,name,model_id,group_id,operation,domain\n"
                                                "access_thing,Thing,model_thing,,r,\nrule_thing,R,model_thing,,r,\"[]\"\n",
                      "views/menus.xml": "<odoo>\n  <menuitem id=\"my_mod.menu_root\" name=\"Root\"/>\n"
                                         "  <record id='action_x' model='ir.actions.act_window'/>\n</odoo>\n",
                      "tests/fake.xml": "<odoo><record id=\"menu_root\"/></odoo>\n"}.items():
        os.makedirs(os.path.dirname(os.path.join(mod, rel)), exist_ok=True)
        open(os.path.join(mod, rel), "w").write(text)
    roots = [os.path.join(ws, "addons")]
    assert cmd_why.locate("my_mod.rule_thing", roots, ws) == "addons/my_mod/security/ir.access.csv:3"
    assert cmd_why.locate("my_mod.menu_root", roots, ws) == "addons/my_mod/views/menus.xml:2"
    assert cmd_why.locate("my_mod.action_x", roots, ws) == "addons/my_mod/views/menus.xml:3"
    assert cmd_why.locate("my_mod.access", roots, ws) is None            # a prefix of a real id is no match
    assert cmd_why.locate("other.menu_root", roots, ws) is None
    assert "created in the UI" in cmd_why.where("__export__.ir_access_9_abc", roots, ws)
    assert "no xml id" in cmd_why.where("", roots, ws)

    # ── report: file next to the row, MORE line, verdict from the probe or from the BLOCK count ──
    data = {"user": {"login": "demo", "name": "Marc", "id": 5, "type": "internal", "company": "A", "companies": ["A"]},
            "head": "sale.order,1 'S1'",
            "lines": [["BLOCK", "read: rule drops it", "my_mod.rule_thing"], ["GRANT", "group G", "my_mod.access_thing"],
                      ["MORE", "more groups give it as well", None], ["NOTE", "plain note", None]]}
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        cmd_why.report(data, roots, ws)
    text = buf.getvalue()
    assert "BLOCK read: rule drops it  [my_mod.rule_thing addons/my_mod/security/ir.access.csv:3]" in text, text
    assert "      ... more groups give it as well" in text and "NOTE  plain note\n" in text, text
    assert text.rstrip().endswith("VERDICT: BLOCKED: 1 reason(s) above"), text
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        cmd_why.report(dict(data, lines=[], verdict="menu visible"), roots, ws)
    assert buf.getvalue().rstrip().endswith("VERDICT: menu visible")

# ── MCP: listed, and the call maps to `why <login> <target>` ──
spec = next(t for t in mcp_server.TOOLS if t[0] == "odoo_why")
assert spec[3] == ["login", "target"] and spec[4]({"login": "demo", "target": "sale.order,1"}) == ["why", "demo", "sale.order,1"]
assert "odoo_why" in [t["name"] for t in mcp_server.tool_list()]
reply = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "odoo_why", "arguments": {"login": "demo"}}})
assert reply["result"]["isError"] and "missing argument(s): target" in reply["result"]["content"][0]["text"], reply

# ── CLI: wrong arity prints the usage; no card -> the live gate refuses before Odoo starts ──
with tempfile.TemporaryDirectory() as ws:
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(ws, ".cache"), ODOO_AGENT_CARDS=os.path.join(ws, "cards"))
    os.makedirs(os.path.join(ws, "cards"))
    open(os.path.join(ws, "odoo-bin"), "w").close()                 # a (fake) Odoo checkout
    r = subprocess.run([sys.executable, TOOL, "why", "demo"], cwd=ws, env=env, capture_output=True, text=True)
    assert r.returncode == 1 and "odoo-agent why <login> <target>" in r.stdout + r.stderr, r.stdout + r.stderr
    r = subprocess.run([sys.executable, TOOL, "why", "demo", "sale.order,1"], cwd=ws, env=env, capture_output=True, text=True)
    assert r.returncode == 1 and "has no project card" in r.stdout + r.stderr, r.stdout + r.stderr
print("unit parts ok")

# ── one real run: Odoo 20 enterprise, why_test copied from scratch20e (DB + hard-linked filestore) ──
SRC, DB, TEMPLATE = os.environ.get("ODOO20_SRC", os.path.expanduser("~/workspace/odoo20")), "why_test", "scratch20e"
STORE = os.path.expanduser("~/.local/share/Odoo/filestore")
PYTHON = os.environ.get("ODOO_PYTHON", "python3")
have = subprocess.run(["psql", "-d", TEMPLATE, "-tAc", "select 1"], capture_output=True, text=True).stdout.strip() == "1"
if os.environ.get("WHY_NO_ODOO") or not have or not os.path.exists(PYTHON):
    print("real run skipped (WHY_NO_ODOO set, or scratch20e / the venv python missing)")
    sys.exit(0)


def drop():
    subprocess.run(["dropdb", "--if-exists", "--force", DB], capture_output=True)
    shutil.rmtree(os.path.join(STORE, DB), ignore_errors=True)


drop()
try:
    subprocess.run(["createdb", "-T", TEMPLATE, DB], check=True, capture_output=True)
    subprocess.run(["cp", "-al", os.path.join(STORE, TEMPLATE), os.path.join(STORE, DB)], check=True)
    with tempfile.TemporaryDirectory() as cards:
        open(os.path.join(cards, "why.md"), "w").write(
            f"path: {SRC}\nodoo: 20.0 enterprise\naddons: odoo/addons,addons,enterprise_20\ndb: {DB}\npython: {PYTHON}\n\n# why test\n")
        env = dict(os.environ, ODOO_AGENT_CARDS=cards)
        before = subprocess.run(["psql", "-d", DB, "-tAc", "select count(*), max(write_date) from res_users"],
                                capture_output=True, text=True).stdout

        def why(login, target):
            r = subprocess.run([sys.executable, TOOL, "why", login, target], cwd=SRC, env=env, capture_output=True,
                               text=True, timeout=600)
            return r.returncode, r.stdout + r.stderr

        oid = subprocess.run(["psql", "-d", DB, "-tAc", "select o.id from sale_order o join res_users u on u.login='portal' "
                              "join res_partner p on p.id=u.partner_id where o.partner_id not in "
                              "(select id from res_partner where commercial_partner_id=p.commercial_partner_id) limit 1"],
                             capture_output=True, text=True).stdout.strip()
        # a portal user and another customer's order: the portal row of ir.access does not match, with its csv line
        code, out = why("portal", f"sale.order,{oid}")
        assert code == 0 and "BLOCK read: row 'Portal Personal Quotations/Sales Orders'" in out, out
        assert "[sale.sale_order_rule_portal addons/sale/security/ir.access.csv:" in out, out
        assert "GRANT group Sales / Administrator (sales_team.group_sale_manager)" in out, out
        assert "VERDICT: BLOCKED: nothing allowed, read/write/create/unlink refused on this record" in out, out
        # a menu by its path: the menu's own groups, with the file
        code, out = why("demo", "Sales / Configuration")
        assert code == 0 and "menu 'Sales/Configuration' needs one of: Sales / Administrator" in out, out
        assert "addons/sale/views/sale_menus.xml:" in out and "VERDICT: menu NOT visible" in out, out
        # multi-company: a one-company user and the Chicago warehouse; the restriction row (no group) is named
        wid = subprocess.run(["psql", "-d", DB, "-tAc", "select id from stock_warehouse where company_id <> 1 limit 1"],
                             capture_output=True, text=True).stdout.strip()
        if wid:
            code, out = why("md_clerk", f"stock.warehouse,{wid}")
            assert "BLOCK multi-company: the record belongs to" in out, out
            assert "restriction 'Warehouse multi-company' (no group: applies to EVERY user)" in out, out
        # a route: its auth, and the controller's checks one helper deep
        code, out = why("portal", "/my/orders")
        assert code == 0 and "auth='user' lets a portal user in" in out and "addons/sale/controllers/portal.py:" in out, out
        assert "has_access(\"read\")" in out, out
        # an action limited to a group
        code, out = why("demo", "base.ir_profile_query_action_explain")
        assert "the action is limited to Role / Administrator (base.group_system): running it is refused" in out, out
        # unknown login: a clear refusal
        code, out = why("no_such_login", "sale.order")
        assert code == 1 and "no user with login 'no_such_login'" in out, out
        after = subprocess.run(["psql", "-d", DB, "-tAc", "select count(*), max(write_date) from res_users"],
                               capture_output=True, text=True).stdout
        assert before == after, (before, after)          # read-only: nothing written
    print("real run on why_test ok")
finally:
    drop()
    assert not os.path.exists(os.path.join(STORE, DB))
