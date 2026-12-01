"""Run: python3 tests/test_design_untested_parts.py
Checks try's error explanations, finding the module, the claim check, the qweb / mail checks and look-ups on the
real checkout.
"""
import io
import json
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.join(HERE, "..")
sys.path.insert(0, REPO)
from odoo_agent import cmd_try  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "claims")
    write(m, "__manifest__.py", "{'name': 'claims'}")
    # try shows the reason after 'near:' / 'processed:'
    view = ("Traceback\nodoo.tools.convert.ParseError: while parsing /m/x/views/v.xml:20\nError while validating view "
            "near:\n\n<form>\n  <field name=\"bad\"/>\n\nField \"bad\" does not exist in model \"x.y\"\n\nView error context:\n{}")
    assert 'Field "bad" does not exist' in cmd_try.explain(view, "/m/x")
    csv = "Exception: Module loading x failed: file x/security/ir.access.csv could not be processed:\nNo matching record\n"
    assert "No matching record" in cmd_try.explain(csv, "/m/x")
    # odoo_try / odoo_test find the module under the working folder themselves
    cwd = os.getcwd()
    os.chdir(d)
    try:
        with redirect_stdout(io.StringIO()):
            assert cmd_try.module_dir(None) == m
    finally:
        os.chdir(cwd)

    # a claim citation that does not hold is reported; a core reference is not (a private script: skipped when absent)
    claims = os.path.join(REPO, "research", "bench", "check_claims.py")
    built = os.path.join(d, "built")
    write(built, "C01/models/a.py", "x = 1\n" * 10)
    reqs = os.path.join(d, "reqs.json")
    json.dump({"modules": {"C01": {"R1": ["BUILT", "models/a.py:3 x"], "R2": ["BUILT", "models/a.py:40 x"],
                                   "R3": ["PARTIAL", "nothing cited"], "R4": ["MISSING", ""]}}}, open(reqs, "w"))
    core = os.path.join(d, "core")
    write(core, "addons/mail/models/mail_thread.py", "")
    if os.path.exists(claims):
        r = subprocess.run([sys.executable, claims, reqs, built, core], capture_output=True, text=True)
        assert r.returncode == 1 and "1 do not hold" in r.stdout and "R2 models/a.py:40: past the end" in r.stdout, r.stdout
        assert "uncited: R3" in r.stdout, r.stdout
    else:
        print("skipped: claim check (the private claim checker is not in this checkout)")

# a t-set the called template reads is lost in 20; a template's partner_to is ignored while use_default_to is on
with tempfile.TemporaryDirectory() as src:
    from types import SimpleNamespace
    from odoo_agent.verify_ui import check_qweb_and_mail
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "addons/mail/models/mail_template.py", "    use_default_to = fields.Boolean(\n        'D',\n        default=True)\n")
    write(src, "addons/portal/views/t.xml", '<template id="portal_record_sidebar"><div t-out="entries"/></template>\n')
    ix = SimpleNamespace(src=src, q=lambda sql, args: [(os.path.join(src, "addons/portal/views/t.xml"), 1)]
                         if args == ("portal.portal_record_sidebar",) else [])
    xml = ('<odoo><template id="x"><t t-call="portal.portal_record_sidebar">\n<t t-set="entries">E</t>\n</t>'
           '<t t-call="portal.portal_record_sidebar" entries="entries"/></template>\n'
           '<record id="m" model="mail.template"><field name="partner_to">{{ object.user_id.partner_id.id }}</field></record>\n'
           '<record id="n" model="mail.template"><field name="partner_to">{{ object.user_id.partner_id.id }}</field>'
           '<field name="use_default_to" eval="False"/></record></odoo>\n').split("\n")
    found = check_qweb_and_mail(ix, os.path.join(src, "m", "views", "v.xml"), xml, set(range(1, len(xml) + 1)))
    assert [(f[0], f[1], f[2]) for f in found] == [(2, "ERROR", "qweb-call"), (4, "ERROR", "mail-recipients")], found
    # a user mailed at its own address: the default recipient is the same person
    same = ['<odoo><record id="s" model="mail.template"><field name="model_id" ref="base.model_res_users"/>',
            '<field name="email_to">{{ object.email_formatted }}</field></record></odoo>']
    assert check_qweb_and_mail(ix, os.path.join(src, "m", "views", "v.xml"), same, {1, 2}) == []
    other = [same[0], '<field name="email_to">{{ ctx.get("email_to") }}</field></record></odoo>']
    assert [f[2] for f in check_qweb_and_mail(ix, os.path.join(src, "m", "views", "v.xml"), other, {1, 2})] == ["mail-recipients"]

# on the real checkout: base members, xml ids, files, csv and relative paths
proj = os.path.expanduser("~/workspace/odoo20/project_20")
if os.path.isdir(proj):
    def agent(*args):
        # no project card of this machine: the look-up sees the whole checkout
        return subprocess.run([os.path.join(REPO, "bin", "odoo-agent"), *args], cwd=proj, capture_output=True,
                              text=True, timeout=300, env=dict(os.environ, ODOO_AGENT_CARDS=tempfile.mkdtemp())).stdout
    assert "phone_validation" in agent("where", "crm.lead", "_phone_format")
    assert "is an xml id, not a model" in agent("where", "portal.portal_my_home")
    assert "id,name,model_id" in agent("show", "addons/sales_team/security/ir.access.csv")
    assert "its outline" in agent("show", "addons/sale/models/sale_order.py")
    lst = agent("where", "sale.order", "--fields", "amount")
    assert "amount_total Monetary" in lst and len(lst) < 2000, lst
print("ok")
