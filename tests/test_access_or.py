"""Run: python3 tests/test_access_or.py
Checks that access-or flags an open read row next to an 'own records' rule on an implied helper group, and stays quiet
on core's crm hierarchy.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent.index import Index  # noqa: E402
from odoo_agent.verify_grants import check_access_rows  # noqa: E402

SRC = os.environ.get("ODOO20_SRC", os.path.expanduser("~/workspace/odoo20"))
if not os.path.isdir(SRC):
    print("skipped: no Odoo 20 checkout")
    sys.exit(0)
ix = Index(SRC, [SRC + "/addons", SRC + "/odoo/addons"], quiet=True)
CSV = ("id,name,model_id,group_id/id,operation,domain\n"
       "a,a,x.line,sales_team.group_sale_salesman,r,\n"
       "b,b,x.line,x_mod.group_own,r,\"[('user_id', '=', user.id)]\"\n")
HELPER = ('<odoo><record id="group_own" model="res.groups"><field name="name">own</field></record>'
          '<record id="sales_team.group_sale_salesman" model="res.groups">'
          '<field name="implied_ids" eval="[(4, ref(\'group_own\'))]"/></record></odoo>')
d = tempfile.mkdtemp()
try:
    mod = os.path.join(d, "x_mod")
    os.makedirs(os.path.join(mod, "security"))
    open(os.path.join(mod, "__manifest__.py"), "w").write("{'name': 'x', 'depends': ['sales_team'], 'data': ['security/s.xml', 'security/ir.access.csv']}")
    open(os.path.join(mod, "models.py"), "w").write("class L:\n    _name = 'x.line'\n")
    open(os.path.join(mod, "security", "s.xml"), "w").write(HELPER)
    p = os.path.join(mod, "security", "ir.access.csv")
    open(p, "w").write(CSV)
    lines = CSV.split("\n")
    got = [f[2] for f in check_access_rows(ix, p, lines, set(range(1, len(lines) + 1)), mod) if f[1] == "ERROR"]
    assert got == ["access-or"], got
    # the same group as a real role (a privilege): users may hold it without the salesman group: quiet
    open(os.path.join(mod, "security", "s.xml"), "w").write(HELPER.replace(
        '<field name="name">own</field>', '<field name="name">own</field><field name="privilege_id" ref="x"/>'))
    got = [f[2] for f in check_access_rows(ix, p, lines, set(range(1, len(lines) + 1)), mod) if f[1] == "ERROR"]
    assert got == [], got
    # the open row of the same group grants only read: delete it (taking 'r' off left an empty row); with 'cru' keep 'cu'
    own = CSV.replace("sales_team.group_sale_salesman,r,", "x_mod.group_own,r,")
    open(p, "w").write(own)
    msg = " ".join(f[3] for f in check_access_rows(ix, p, own.split("\n"), {3}, mod) if f[2] == "access-or")
    assert "delete line 2" in msg and "take the letters" not in msg, msg
    own = own.replace("x_mod.group_own,r,\n", "x_mod.group_own,cru,\n", 1)
    open(p, "w").write(own)
    msg = " ".join(f[3] for f in check_access_rows(ix, p, own.split("\n"), {3}, mod) if f[2] == "access-or")
    assert "keep only 'cu'" in msg, msg
    # the same group open twice (no domain, then [(1, '=', 1)]): said on the second row
    twice = ("id,name,model_id,group_id/id,operation,domain\n"
             "a,a,x.line,x_mod.group_own,cru,\n"
             "b,b,x.line,x_mod.group_own,r,\"[(1, '=', 1)]\"\n")
    open(p, "w").write(twice)
    got = [(f[0], f[2]) for f in check_access_rows(ix, p, twice.split("\n"), {2, 3}, mod) if f[2] == "access-twice"]
    assert got == [(3, "access-twice")], got
    split = twice.replace(",cru,\n", ",u,\n")                # letters split over rows, as core does: quiet
    open(p, "w").write(split)
    assert not [f for f in check_access_rows(ix, p, split.split("\n"), {2, 3}, mod) if f[2] == "access-twice"]
finally:
    shutil.rmtree(d)
print("ok")
