"""Run: python3 tests/test_traps5.py
The runtime traps a field review of a connector build found (verify_traps5): each fires on the bad form and stays
quiet on the fixed one.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_traps5 as v  # noqa: E402
from odoo_agent.index import Index  # noqa: E402

SRC = os.environ.get("ODOO20_SRC", os.path.expanduser("~/workspace/odoo20"))
if not os.path.isdir(SRC):
    print("skipped: no Odoo 20 checkout")
    sys.exit(0)
ix = Index(SRC, [SRC + "/addons", SRC + "/odoo/addons"], quiet=True)
v._new = lambda moddir: True                     # the module is being built now (the judgement checks run)

API = '''class ShopClient:
    def __init__(self, url):
        self.url = url

    def get(self, what):
        return {}
'''
BAD = {
    "controllers/hook.py": '''import json
from odoo import http
from odoo.http import request


class Hook(http.Controller):
    @http.route('/x/hook', type='http', auth='public', csrf=False)
    def hook(self, **kw):
        request.env['x.job'].sudo().create({'name': 'hook', 'stamp': fields.Datetime.now()})
        return 'ok'
''',
    "models/api.py": API,
    "models/job.py": '''import json
import requests
from odoo import api, fields, models
from .api import ShopClient


class Job(models.Model):
    _name = 'x.job'
    _description = 'Job'

    name = fields.Char()
    payload = fields.Text()
    total_orders = fields.Integer(string='total orders', compute='_compute_total', store=True)
    auto_export_products = fields.Boolean(string='Auto export')

    @api.depends('name')
    def _compute_total(self):
        for rec in self:
            rec.total_orders = self.env['sale.order'].search_count([('state', 'in', ('sale', 'done'))])

    def client(self):
        return ShopClient('http://shop')

    def action_cancel_order(self):
        self.create({'name': 'cancel', 'payload': str({'status': 'cancelled'})})

    def run(self):
        status = json.loads(self.payload).get('status', 'shipped')
        self.client().get_records('orders')
        for row in [1, 2]:
            try:
                self.env['res.partner'].create({'name': str(row)})
            except Exception:
                pass
        return status

    def action_sync_prices(self):
        self.message_post(body='Price sync completed.')

    def action_import_now(self):
        return True

    def action_run_now(self):
        self._notify()

    def _notify(self):
        self.env['ir.cron']._commit_progress(1)

    def fallback(self):
        return self.env.ref('product.product_product_4', raise_if_not_found=False)

    def import_order(self, row):
        data = requests.get('http://shop/orders').json()
        order = self.env['sale.order'].create({'partner_id': 1, 'order_line': [(0, 0, {
            'product_id': 1, 'product_uom_qty': 1, 'price_unit': data.get('price', 0.0)})]})
        order.picking_ids.button_validate()
        return order
''',
    "views/job.xml": '''<odoo><record id="v" model="ir.ui.view"><field name="model">x.job</field><field name="arch" type="xml">
<form><button name="action_import_now" type="object"/><button name="action_run_now" type="object"/>
<field name="auto_export_products"/></form></field></record></odoo>''',
    "data/data.xml": '''<odoo><record id="d" model="x.job"><field name="name">d</field>
<field name="product_id" ref="product.product_product_4"/></record></odoo>''',
}
WANT = {"undefined-name", "json-str", "bad-selection", "missing-method", "dead-switch", "noop-action", "stale-compute",
        "demo-in-code", "loop-no-savepoint", "commit-in-request", "label-case", "import-taxes", "validate-ignored"}

GOOD = {
    "controllers/hook.py": BAD["controllers/hook.py"].replace("from odoo import http", "from odoo import fields, http"),
    "models/api.py": API,
    "models/job.py": BAD["models/job.py"]
    .replace("string='total orders', compute='_compute_total', store=True", "string='Total orders', compute='_compute_total'")
    .replace("('sale', 'done')", "('sale',)")
    .replace("str({'status': 'cancelled'})", "json.dumps({'status': 'cancelled'})")
    .replace(".get_records('orders')", ".get('orders')")
    .replace("            try:\n                self.env['res.partner']", "            with self.env.cr.savepoint():\n                self.env['res.partner']")
    .replace("            except Exception:\n                pass\n", "")
    .replace("self.message_post(body='Price sync completed.')", "self.env['product.pricelist'].search([]).write({'active': True})")
    .replace("    def action_import_now(self):\n        return True", "    def action_import_now(self):\n        return self.run()")
    .replace("        self.env['ir.cron']._commit_progress(1)", "        self.message_post(body='done')")
    .replace("self.env.ref('product.product_product_4', raise_if_not_found=False)", "self.env['product.product'].browse()")
    .replace("    def run(self):\n", "    def run(self):\n        if self.auto_export_products:\n            pass\n")
    .replace("'price_unit': data.get('price', 0.0)}", "'price_unit': data.get('price', 0.0), 'tax_ids': [Command.clear()]}")
    .replace("order.picking_ids.button_validate()", "order.picking_ids.with_context(skip_backorder=True).button_validate()")
    .replace("from odoo import api, fields, models", "from odoo import Command, api, fields, models"),
    "views/job.xml": BAD["views/job.xml"],
    "data/data.xml": BAD["data/data.xml"].replace("product.product_product_4", "product.product_category_all"),
}


def findings(files):
    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "x_shop")
        for rel, text in {"__manifest__.py": "{'name': 'x', 'depends': ['sale']}", **files}.items():
            os.makedirs(os.path.dirname(os.path.join(mod, rel)), exist_ok=True)
            open(os.path.join(mod, rel), "w").write(text)
        v._Module._cache = {}
        got = []
        for rel in files:
            lines = files[rel].split("\n")
            got += [(rel, f[0], f[2]) for f in v.check_traps5(ix, os.path.join(mod, rel), lines,
                                                              set(range(1, len(lines) + 1)), mod, {})]
        return got


bad = findings(BAD)
assert {r for _f, _l, r in bad} == WANT, (WANT - {r for _f, _l, r in bad}, bad)
assert ("controllers/hook.py", 9, "undefined-name") in bad and ("data/data.xml", 2, "demo-in-code") in bad, bad
good = findings(GOOD)
assert good == [], good
print("ok: the 13 runtime traps fire on the bad module and not on the fixed one")

# no false alarm on names a file defines in every way Python allows
SAFE = '''import os as _os
from x import (a,
               b)
try:
    import lxml
except ImportError:
    lxml = None
X, (Y, Z) = 1, (2, 3)


def f(p, *args, k=1, **kw):
    global G
    G = 1
    q = [i for i in range(p) if i]
    with open(p) as fh:
        pass
    for m in q:
        pass
    try:
        pass
    except Exception as e:
        print(e)
    lam = lambda t: t + p
    return _os, a, b, lxml, X, Y, Z, q, fh, m, lam, G, args, kw, __name__, super, len


class C:
    attr = 1
    other = attr + 1

    def g(self):
        return self.attr, C, f
'''
assert v.check_undefined("m.py", SAFE.split("\n"), set(range(1, 40))) == []
assert [f[2] for f in v.check_undefined("m.py", ["def f():", "    return missing_name"], {2})] == ["undefined-name"]
print("ok: undefined-name is quiet on every way a name is defined")
# 'self' in a @staticmethod: the line shown is that use, not a valid self.x in __init__ above it (it named line 58,
# self.base_url = base_url, and the agent read the wrong place twice)
STATIC = """class Client:
    def __init__(self, url):
        self.url = url

    @staticmethod
    def _error_text(res):
        root = self._parse(res)
        return root
"""
got = v.check_undefined("m.py", STATIC.split("\n"), set(range(1, 10)))
assert [(f[0], f[2]) for f in got] == [(7, "undefined-name")] and "@staticmethod" in got[0][3], got
print("ok: undefined-name shows the line where the name is undefined")

# try says when the module's outside calls were answered by its stub (a connector's imports were reported working on
# empty answers)
from odoo_agent import cmd_try  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    os.makedirs(os.path.join(d, "m", "models"))
    open(os.path.join(d, "m", "models", "a.py"), "w").write("x = 1\n")
    assert not cmd_try._calls_outside(os.path.join(d, "m"))
    open(os.path.join(d, "m", "models", "b.py"), "w").write("import requests\nr = requests.get('http://x')\n")
    assert cmd_try._calls_outside(os.path.join(d, "m"))
print("ok: try names the outside calls it stubbed")

# stale-compute on a pivot / graph measure: never "make it not stored" (measure-unstored asks the opposite)
import ast  # noqa: E402
src = BAD["models/job.py"]
lines_ = src.split("\n")
plain = v.check_stale_compute(ast.parse(src), set(range(1, len(lines_) + 1)))
assert plain and "Make it not stored" in plain[0][3], plain
measured = v.check_stale_compute(ast.parse(src), set(range(1, len(lines_) + 1)),
                                 '<pivot><field name="total_orders" type="measure"/></pivot>')
assert measured and "stays stored" in measured[0][3] and "not stored," not in measured[0][3], measured
print("ok: stale-compute on a measure keeps it stored")
