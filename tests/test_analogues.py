"""Run: python3 tests/test_analogues.py
Checks the closest core modules for a request, `example` patterns with file:line, and the skeleton generated in each
checkout's own syntax (real Odoo checkouts, skipped when absent).
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import analogues, cmd_example, cmd_skeleton, project, version_facts  # noqa: E402
from odoo_agent.index import Index  # noqa: E402

PROMPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "research", "bench", "prompts")
SRC20 = os.path.expanduser("~/workspace/odoo20")

if os.path.isdir(SRC20):
    src, roots = project.resolve_roots(None, None, cwd=SRC20)
    ix = Index(src, roots, quiet=True, fresh=False)
    # fresh=False never builds the index (a quick look-up must not wait: a build takes minutes); on a
    # cold cache only the manifests are searched, so the module lists below need an index built by an earlier lookup
    # an earlier test of the suite may have indexed only part of the checkout (some roots): that is cold too
    if not set(roots) <= {r for (r,) in ix.q("select distinct root from modules")}:
        print("skip: no index yet in this cache (cold); run any odoo-agent lookup once")
        sys.exit(0)
    analogues.docs(ix)                                   # first call builds the per-module cache
    # the 3 sample request texts are private data: skipped when absent
    # N2: serial numbers (stock.lot "Lot/Serial") and the customer's My Account pages (portal), not only repair
    samples = [("N1", {"sms_twilio", "voip", "ai", "crm"}), ("N2", {"repair", "stock", "portal"}),
               ("N3", {"sale_commission", "account"})]
    if not os.path.isdir(PROMPTS):
        print("skipped: the sample request cases (the private sample requests are not in this checkout)")
    cases = [(open(os.path.join(PROMPTS, f"{n}.txt")).read(), want) for n, want in samples if os.path.isdir(PROMPTS)] + [
        *([("send a whatsapp message to the customer when the delivery order is validated, with the tracking link",
            {"whatsapp"})] if any(os.path.isdir(os.path.join(r, "whatsapp")) for r in roots) else []),   # enterprise only
        *([("employees should book meeting rooms from the website, see free time slots and get a calendar invite",
            {"room", "appointment", "calendar"})] if any(os.path.isdir(os.path.join(r, "appointment")) for r in roots) else []),
        ("pay our vendors by bank transfer: group the vendor bills in a batch and export a SEPA credit transfer file "
         "for the bank", {"account_iso20022", "account"}),
    ]
    analogues.find(ix, "warm the docs cache")       # the first call per checkout builds the cache once
    for text, want in cases:
        t = time.process_time()                    # CPU time: the suite runs files in parallel, wall time is noise
        got = analogues.find(ix, text)
        names = {f["module"] for f in got}
        assert time.process_time() - t < 1, f"slow: {time.process_time() - t:.1f}s"
        assert want <= names, (want - names, names)
        assert all(f["why"] and "–" not in f["why"] and "—" not in f["why"] for f in got)
    if os.path.isdir(PROMPTS):
        lines = analogues.lines(ix, cases[0][0])
        assert lines[0].startswith("closest core modules") and any("api.twilio.com" in ln for ln in lines), lines
        stock = next(f for f in analogues.find(ix, cases[1][0]) if f["module"] == "stock")
        assert "stock.lot (Lot/Serial)" in stock["why"], stock             # the record type that made it the owner
        assert [f["module"] for f in analogues.find(ix, cases[1][0])] == [f["module"] for f in analogues.find(ix, cases[1][0])]

    for words, where in (("return picking", "stock/models/stock_picking.py"), ("twilio sms send", "sms_twilio/"),
                         ("portal list detail create", "controllers/portal.py")):
        t = time.process_time()
        found = cmd_example.find(ix, words)
        assert time.process_time() - t < 3, f"slow: {time.process_time() - t:.1f}s"
        assert any(where in f["where"] for f in found[:3]), (words, [f["where"] for f in found])
        assert all(":" in f["where"] for f in found)
    # attachments on a customer page: the portal chatter leads, not every Binary field of core
    anch = cmd_example.back_anchors(ix, ["portal", "list", "detail", "create", "record", "attachments"])
    assert anch and "portal.message_thread" in anch[0] and not any("fields.Binary(" in a for a in anch), anch[:2]

for v in (17, 18, 19, 20):
    src = os.path.expanduser(f"~/workspace/odoo{v}")
    if not os.path.isdir(src):
        continue
    with tempfile.TemporaryDirectory() as tmp:
        assert cmd_skeleton.run(src, ["skel_t", "--model", "skel.t", "--depends", "base,mail", "--dir", tmp]) == 0
        mod = os.path.join(tmp, "skel_t")
        for dp, _ds, fs in os.walk(mod):
            for f in fs:
                p = os.path.join(dp, f)
                if f.endswith(".py"):
                    ast.parse(open(p).read(), p)
                elif f.endswith(".xml"):
                    ET.parse(p)
        man = ast.literal_eval(open(os.path.join(mod, "__manifest__.py")).read())
        acc_name, head, _rows = version_facts.access_example(src)
        assert f"security/{acc_name}" in man["data"] and man["version"].startswith(f"{v}.0.")
        assert open(os.path.join(mod, "security", acc_name)).read().splitlines()[0] == head
        views = open(os.path.join(mod, "views", "skel_t_views.xml")).read()
        tag = "tree" if v == 17 else "list"                  # what core uses in each version
        assert f"<{tag} " in views and f"<field name=\"view_mode\">{tag},kanban,form,pivot,graph</field>" in views, views
        assert ('<t t-name="card">' in views) == (v >= 18) and ('<field name="path">' in views) == (v >= 18)
        groups = open(os.path.join(mod, "security", "skel_t_groups.xml")).read()
        assert ("res.groups.privilege" in groups) == (v >= 19) and ('name="user_ids"' in groups) == (v >= 19)
        assert ("<chatter/>" in views) == (v >= 18)
        assert cmd_skeleton.run(src, ["skel_t", "--dir", tmp]) == 1     # never overwrites
        # --portal adds the customer pages in this version's card format (installed with its tests on 17 to 20)
        assert cmd_skeleton.run(src, ["skel_p", "--portal", "--dir", tmp]) == 0
        tpl = open(os.path.join(tmp, "skel_p", "views", "skel_p_portal_templates.xml")).read()
        ET.fromstring(tpl.split("?>", 1)[1])
        assert ('model="portal.entry"' in tpl) == (v >= 20) and ('inherit_id="portal.portal_my_home"' in tpl) == (v < 20)
        man = ast.literal_eval(open(os.path.join(tmp, "skel_p", "__manifest__.py")).read())
        assert {"mail", "portal"} <= set(man["depends"]) and "views/skel_p_portal_templates.xml" in man["data"]
        assert "/my/skel-p" in tpl and "/my/loans" not in tpl              # the default: the module name
        # the user's own URL ('customers see their loans at /my/loans') replaces it, and implies --portal
        assert cmd_skeleton.run(src, ["skel_q", "--portal-path", "/my/loans", "--dir", tmp]) == 0
        ctl = open(os.path.join(tmp, "skel_q", "controllers", "portal.py")).read()
        assert "'/my/loans'" in ctl and "skel-q" not in ctl, ctl
    # dir naming the working folder itself (agy's MCP server runs IN the project folder): the module goes in it, not
    # in <folder>/<folder>
    with tempfile.TemporaryDirectory() as tmp:
        proj = os.path.join(tmp, "assets_b")
        os.makedirs(proj)
        here = os.getcwd()
        os.chdir(proj)
        try:
            assert cmd_skeleton.run(src, ["skel_d", "--dir", "assets_b"]) == 0
        finally:
            os.chdir(here)
        assert os.path.isdir(os.path.join(proj, "skel_d")) and not os.path.exists(os.path.join(proj, "assets_b")), os.listdir(proj)
print("test_analogues: ok")

# the example offered first shows the part the usual way: a /my customer portal, a setting stored as a parameter
from odoo_agent.analogues import _shows, parts_of  # noqa: E402
with tempfile.TemporaryDirectory() as _d:
    _a, _b = os.path.join(_d, "a.py"), os.path.join(_d, "b.py")
    open(_a, "w").write("class GroupPortal(http.Controller):\n    pass\n")
    open(_b, "w").write("class P(CustomerPortal):\n    pass\n")
    assert not _shows("controllers", _a) and _shows("controllers", _b)
    open(_a, "w").write("x = fields.Char(related='website_id.x')\ny = fields.Char(related='website_id.y')\n")
    open(_b, "w").write("days = fields.Integer(config_parameter='m.days')\n")
    assert not _shows("settings", _a) and _shows("settings", _b)
# a "reminder (days)" setting is no scheduled job
assert "cron" not in parts_of('add a setting "Visit report reminder (days)" with default 7')
assert "cron" in parts_of("send a reminder to the customer every day")
print("ok: example files that show the part")

# the skeleton names what each file holds (builds cat-ed every file and compacted before their first model code)
from odoo_agent.cmd_skeleton import _inside  # noqa: E402
assert _inside("class A:\n    _name = 'x.a'\n    name = fields.Char()\n    def go(self):\n        pass\n", "models/a.py") \
    == "  (x.a; fields name; methods go)"
assert _inside('<odoo><record id="v1" model="ir.ui.view"/><menuitem id="m1"/></odoo>', "views/v.xml") == "  (ids v1, m1)"
print("ok: skeleton names what its files hold")
