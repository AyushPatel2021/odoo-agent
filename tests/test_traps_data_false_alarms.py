"""Run: python3 tests/test_traps_data_false_alarms.py
False alarms a core sweep (Odoo 18 / 19 / 20, no database) found in noupdate-override, demo-in-code,
bad-selection, undefined-name, missing-method and load-order: each core pattern stays quiet, the user's real bug still
fires.
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_data, verify_flow, verify_traps3, verify_traps5  # noqa: E402

TMP = tempfile.mkdtemp()


def module(name, files):
    d = os.path.join(TMP, name)
    for rel, text in files.items():
        os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
        with open(os.path.join(d, rel), "w", encoding="utf-8") as f:
            f.write(text)
    return d


def rules(found):
    return [(f[0], f[1], f[2]) for f in found]


# ── noupdate-override: only the owner's own noupdate definition locks; a noupdate override is write-once ──
class FakeIndex:
    def __init__(self, src, rows):
        self.src, self.rows = src, rows                 # rows: (xid, module, file, line)

    def q(self, sql, params):
        return [(f, ln) for x, m, f, ln in self.rows if x == params[0] and (len(params) < 2 or m == params[1])]


owner = module("owner", {"data/a.xml": '<odoo>\n<data noupdate="1">\n<record id="locked" model="x"/>\n</data>\n'
                                      '<record id="open" model="x"/>\n</odoo>\n'})
third = module("third", {"data/b.xml": '<odoo>\n<data noupdate="1">\n<record id="owner.open" model="x"/>\n</data>\n'
                                      '</odoo>\n'})
ix = FakeIndex(TMP, [("owner.locked", "owner", owner + "/data/a.xml", 3),
                     ("owner.open", "owner", owner + "/data/a.xml", 5),
                     ("owner.open", "third", third + "/data/b.xml", 3)])
m = module("m", {"__manifest__.py": "{'data': ['data/m.xml'], 'demo': ['data/m_demo_records.xml']}"})


def nu(xid, wrap=("<odoo>", "</odoo>"), rel="data/m.xml"):
    lines = [wrap[0], f'<record id="{xid}" model="x">', '<field name="name">X</field>', "</record>", wrap[1]]
    return verify_traps3._noupdate_override(ix, os.path.join(m, rel), lines, set(range(1, 6)), m)


assert rules(nu("owner.locked")) == [(2, "WARN", "noupdate-override")], nu("owner.locked")   # the real bug
assert nu("owner.open") == []                     # locked only by a third module: no lock (ON CONFLICT keeps noupdate)
assert nu("owner.locked", ('<odoo noupdate="1">', "</odoo>")) == []           # the override is write-once itself
assert nu("owner.locked", rel="data/m_demo_records.xml") == []                # a manifest 'demo' file loads noupdate
print("ok: noupdate-override")

# ── undefined-name: `from .. escpos import *` (hw_escpos 18) brings names in ──
STAR = ["try:", "    from .. escpos.exceptions import *", "except ImportError:", "    pass", "",
        "def f():", "    raise HandleDeviceError()"]
assert verify_traps5.check_undefined("x.py", STAR, set(range(1, 8))) == []
NOSTAR = ["from .. escpos.exceptions import Error", "", "def f():", "    raise HandleDeviceError()"]
assert rules(verify_traps5.check_undefined("x.py", NOSTAR, {4})) == [(4, "ERROR", "undefined-name")]
print("ok: undefined-name")

# ── missing-method: a wrapper class filled by setattr (base ir_mail_server.py SMTPConnection) ──
WRAP = '''import smtplib


class SMTPConnection:
    def __init__(self, server):
        self.__obj__ = smtplib.SMTP(server)


for name in ['starttls', 'login']:
    setattr(SMTPConnection, name, property(lambda self: getattr(self.__obj__, name)))


class Client:
    def __init__(self, url):
        self.url = url


def send(server):
    conn = SMTPConnection(server)
    conn.starttls()
    client = Client('x')
    client.get_records()
'''


class FakeModule:
    real = {"models/mail.py": WRAP}


found = verify_traps5.check_missing_method(ast.parse(WRAP), set(range(1, 30)), FakeModule())
assert [(f[0], f[2]) for f in found] == [(22, "missing-method")], found    # Client still checked, SMTPConnection not
print("ok: missing-method")

# ── load-order: a many2many CSV cell 'a,b', base_data.sql ids in base, chart template refs ──
LO = {"__manifest__.py": "{'data': ['data/a.xml', 'data/rel.csv']}",
      "data/a.xml": '<odoo>\n<record id="a" model="x"/>\n<record id="b" model="x"/>\n</odoo>\n'}


def lo(name, files, rel, extra=None):
    d = module(name, dict(LO, **files) if extra is None else extra)
    text = open(os.path.join(d, rel), encoding="utf-8").read().split("\n")
    return [(f[0], f[2], f[3][:40]) for f in verify_data.check_load_order(os.path.join(d, rel), text,
                                                                           set(range(1, len(text) + 1)), d, {})]


assert lo("lo1", {"data/rel.csv": "id,name,tag_ids/id\nr1,R1,\"a,b\"\n"}, "data/rel.csv") == []
got = lo("lo2", {"data/rel.csv": "id,name,tag_ids/id\nr1,R1,\"a,zz\"\n"}, "data/rel.csv")
assert [(g[0], g[1]) for g in got] == [(2, "load-order")] and "'zz'" in got[0][2], got   # the id that is missing
BASE = {"__manifest__.py": "{'data': ['data/res_partner_data.xml', 'data/res_company_data.xml']}",
        "data/base_data.sql": "insert into ir_model_data (name, module, model, noupdate, res_id) VALUES "
                              "('main_company', 'base', 'res.company', true, 1);\n",
        "data/res_partner_data.xml": '<odoo>\n<record id="main_partner" model="res.partner">\n'
                                     '<field name="company_id" ref="main_company"/>\n'
                                     '<field name="category_id" ref="base.module_category_sales_sales"/>\n'
                                     '</record>\n</odoo>\n',
        "data/res_company_data.xml": '<odoo>\n<record id="main_company" model="res.company"/>\n</odoo>\n'}
assert lo("base", {}, "data/res_partner_data.xml", BASE) == []               # base_data.sql made it first
got = lo("notbase", {}, "data/res_partner_data.xml", BASE)                   # any other module: the real bug
assert [(g[0], g[2][:15]) for g in got] == [(3, "'main_company' ")], got
CHART = {"__manifest__.py": "{'data': [], 'demo': ['demo/demo_data.xml']}",
         "data/template/account.tax-ae.csv": "id,name\ntax_0,Tax 0\n",
         "demo/demo_data.xml": '<odoo>\n<record id="p" model="product.product">\n<field name="taxes_id" '
                               'model="account.chart.template" eval="[Command.set(obj().ref(\'tax_0\').ids)]"/>\n'
                               '</record>\n</odoo>\n'}
assert lo("chart", {}, "demo/demo_data.xml", CHART) == []                    # obj().ref(): the chart template's id
plain = dict(CHART, **{"demo/demo_data.xml": CHART["demo/demo_data.xml"].replace("obj().ref(", "ref(")})
got = lo("chart2", {}, "demo/demo_data.xml", plain)
assert [(g[0], g[1]) for g in got] == [(3, "load-order")] and "none of" in verify_data.check_load_order(
    os.path.join(TMP, "chart2", "demo/demo_data.xml"), plain["demo/demo_data.xml"].split("\n"), {3},
    os.path.join(TMP, "chart2"), {})[0][3], got                              # a plain ref: missing, not "list the csv"
print("ok: load-order (data files)")

# ── the cases below read the Odoo 20 / 19 source ──
SRC = os.environ.get("ODOO20_SRC", os.path.expanduser("~/workspace/odoo20"))
if not os.path.isdir(SRC):
    print("skipped the Odoo 20 cases: no checkout")
    sys.exit(0)
from odoo_agent.index import Index  # noqa: E402
ix20 = Index(SRC, [SRC + "/addons", SRC + "/odoo/addons"], quiet=True)
verify_traps5._new = lambda moddir: True          # the module is being built now (the judgement checks run)

# ── demo-in-code: only files the manifest loads at install; not demo-only modules, not populate/ ──
DEMO_XML = '<odoo>\n<record id="r" model="x.thing">\n<field name="product_id" ref="product.product_product_4"/>\n' \
           '</record>\n</odoo>\n'
DEMO_PY = "from odoo import models\n\n\nclass P(models.Model):\n    _inherit = 'res.partner'\n\n" \
          "    def f(self):\n        return self.env.ref('product.product_product_4')\n"


def demo(name, rel, manifest):
    d = module(name, {"__manifest__.py": manifest, "data/x.xml": DEMO_XML, "data/scenarios/x.xml": DEMO_XML,
                      "models/p.py": DEMO_PY, "populate/p.py": DEMO_PY,
                      "models/load.py": "def load(env):\n    convert_file(env, 'x', 'data/scenarios/x.xml', None)\n"})
    text = open(os.path.join(d, rel), encoding="utf-8").read().split("\n")
    return [(f[0], f[1], f[2]) for f in verify_traps5.check_traps5(ix20, os.path.join(d, rel), text,
                                                                     set(range(1, len(text) + 1)), d, {})
            if f[2] == "demo-in-code"]


MAN = "{'data': ['data/x.xml']}"
assert demo("d1", "data/x.xml", MAN) == [(3, "ERROR", "demo-in-code")]      # the real bug: install data needs demo
assert demo("d2", "data/scenarios/x.xml", MAN) == []                         # loaded on demand by the module's code
assert demo("d3", "data/x.xml", "{'data': [], 'demo': ['data/x.xml']}") == []
assert demo("d4_demo", "data/x.xml", MAN) == []                              # a demo-only module
assert demo("d5", "models/p.py", MAN) == [(8, "WARN", "demo-in-code")]
assert demo("d6", "populate/p.py", MAN) == []
assert demo("d7_demo", "models/p.py", MAN) == []
print("ok: demo-in-code")

# ── load-order (Python default): a default on a field that already exists adds no column, runs no default ──
CROSS_INIT = "from . import res_partner, res_company\n"
CROSS_CO = "from odoo import fields, models\n\n\nclass C(models.Model):\n    _inherit = 'res.company'\n\n" \
           "    x_months = fields.Integer()\n    program = fields.Char()\n"


def cross(name, field_line):
    partner = "from odoo import fields, models\n\n\nclass P(models.Model):\n    _inherit = 'res.partner'\n\n" \
              f"    {field_line}\n"
    d = module(name, {"__manifest__.py": "{'depends': ['base']}", "__init__.py": "from . import models\n",
                      "models/__init__.py": CROSS_INIT, "models/res_partner.py": partner,
                      "models/res_company.py": CROSS_CO})
    lines = partner.split("\n")
    return [(f[0], f[2]) for f in verify_flow.check_cross_defaults(ix20, lines, {7}, d, {})]


assert cross("c1", "x_new = fields.Integer(default=lambda self: self.env.company.x_months)") == [(7, "load-order")]
assert cross("c2", "ref = fields.Char(default=lambda self: self.env.company.x_months)") == []   # base has ref
assert cross("c3", "x_tag = fields.Many2one('res.partner.category', default=lambda self: "
                   "self.env['loyalty.program'].search([], limit=1))") == []    # 'program' sits in a string
print("ok: load-order (defaults)")

# ── bad-selection: values a selection_add of the model adds (base selection in the parent model) ──
SRC19 = os.environ.get("ODOO19_SRC", os.path.expanduser("~/workspace/odoo19"))
if not os.path.isdir(SRC19):
    print("skipped the Odoo 19 case: no checkout")
    sys.exit(0)
ix19 = Index(SRC19, [SRC19 + "/addons", SRC19 + "/odoo/addons"], quiet=True)


def sel(test):
    src = "from odoo import models\n\n\nclass W(models.TransientModel):\n" \
          "    _inherit = 'crm.lead2opportunity.partner.mass'\n" \
          f"\n    def f(self):\n        if {test}:\n            return 1\n"
    return [(f[0], f[1], f[2]) for f in verify_traps5.check_bad_selection(ix19, ast.parse(src), {8})]


assert sel("self.action == 'each_exist_or_create'") == []          # crm_lead_to_opportunity_mass.py selection_add
assert sel("self.action == 'bogus'") == [(8, "ERROR", "bad-selection")]
assert sel("self.action in ('exist', 'bogus')") == [(8, "WARN", "bad-selection")]   # a leftover next to valid ones
print("ok: bad-selection")
