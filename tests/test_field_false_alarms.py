"""Run: python3 tests/test_field_false_alarms.py
False alarms and misses reported from two connector builds: each rule stays quiet on the correct code it fired on, and
still fires on the wrong form.
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_behaviour, verify_quality, verify_robustness, verify_runtime, waivers  # noqa: E402

ALL = set(range(1, 200))

# translation: an escaped quote inside the text is no end of the string
tr = lambda code: [f for f in verify_quality.check_core_style(None, "m/models/a.py", code.split("\n"), ALL, "", {})  # noqa: E731
                   if f[2] == "translation"]
assert tr('x = _("The line \\"%s\\" has no account.", label)\n') == []
assert tr('x = _("Claim %s approved" % name)\n'), "pre-formatted text still warned"
print("ok: translation")

# webhook: an OAuth redirect hands code + state to the model, which checks the one-time state
HOOK = '''from odoo import http
from odoo.http import request


class C(http.Controller):
    @http.route('/x/oauth/callback', type='http', auth='public', csrf=False)
    def cb(self, state=None, code=None, **kw):
        conn = request.env['x.conn'].sudo()._oauth_callback(state, code=code)
        return request.redirect('/odoo')

    @http.route('/x/hook', type='http', auth='public', csrf=False)
    def hook(self, **kw):
        request.env['x.y'].sudo().create({'name': kw.get('name')})
        return 'ok'
'''
got = verify_behaviour.check_webhooks(HOOK.split("\n"), ALL)
assert [f[0] for f in got] == [12], got
print("ok: webhook")

# maybe-unbound: `except E as error:` binds error
MU = '''def f(self, ok):
    if not ok:
        error = ValueError('x')
        raise error
    try:
        pass
    except ValueError as error:
        error.reconnect = True
        raise
'''
assert verify_runtime.check_maybe_unbound(MU.split("\n"), ALL, ast.parse(MU)) == []
BAD = "def f(a):\n    if a:\n        x = 1\n    return x\n"
assert verify_runtime.check_maybe_unbound(BAD.split("\n"), ALL, ast.parse(BAD))
# a flag set True beside the value, the value read under `if flag:`
MF = "def f(a):\n    inc = False\n    if a:\n        x = 1\n    else:\n        inc = True\n        since = 2\n    if inc:\n        return since\n"
assert verify_runtime.check_maybe_unbound(MF.split("\n"), ALL, ast.parse(MF)) == []
MG = "def f(a, b):\n    inc = False\n    if a:\n        inc = True\n        x = 1\n    if b:\n        return x\n"
assert verify_runtime.check_maybe_unbound(MG.split("\n"), ALL, ast.parse(MG))
print("ok: maybe-unbound")

# secret-clear: a date or a flag about a secret is no secret
sc = lambda name: verify_robustness.check_secret("v.xml", [f'<field name="{name}"/>'], {1}, "")  # noqa: E731
assert sc("token_expires_at") == [] and sc("has_client_secret") == []
assert sc("client_secret") and sc("access_token")
print("ok: secret-clear")

# waiver anchor: `now = fields.Datetime.now()` in a method is no field
W = ["class A:", "    name = fields.Char()", "    def _digest(self):", "        now = fields.Datetime.now()", "        x = 1"]
assert waivers.anchor_for(W, 5) == "_digest" and waivers.anchored(W, 5, "_digest", "a.py") and waivers.anchor_for(W, 2) == "name"
print("ok: waiver anchor")


# company-dependent: a plain Python class (an XML builder) holds no records
class _Ix:
    def q(self, *a):
        return [(1,)]


CD = ["class Api:", "    def put(self, el, default):", "        for lang in el.findall('language'):", "            lang.text = default"]
assert verify_runtime.check_company_dependent_loop(_Ix(), CD, ALL, ast.parse("\n".join(CD))) == []
CM = ["class P(models.Model):", "    _inherit = 'product.product'", "    def put(self):", "        for p in self:",
      "            p.text = 1"]
assert verify_runtime.check_company_dependent_loop(_Ix(), CM, ALL, ast.parse("\n".join(CM)))
print("ok: company-dependent")

# null-case: the records come from a filter on the constraint's switch field, or a domain that sets the field
from odoo_agent import verify  # noqa: E402
C = "CHECK(display_type IS NULL OR (product_id IS NULL))"
assert verify._origin_excludes("w = so.order_line.filtered(lambda l: not l.display_type)\nw.product_id", "w", "product_id", C)
assert verify._origin_excludes("lines = S.search([('product_id', 'in', ids)])\nfor line in lines:\n    line.product_id",
                               "line", "product_id", C)
assert not verify._origin_excludes("w = so.order_line.filtered(lambda l: l.qty)\nw.product_id", "w", "product_id", C)
print("ok: null-case origin")

# core-flow-access: the called method switches to superuser on its first line
from odoo_agent.verify_grants import sudo_entry  # noqa: E402
assert sudo_entry('def _refresh(self, company, products):\n    """Recompute."""\n    self = self.sudo().with_company(company)\n')
assert not sudo_entry("def _refresh(self, company):\n    self = self.with_company(company)\n")
print("ok: core-flow-access follows a sudo entry")

# compute-creates: a batch method named _compute_* (takes arguments / @api.model) is no field compute
CC = ("class A(models.Model):\n    @api.model\n    def _compute_products(self, company, products):\n        self.create({})\n\n"
      "    def _compute_total(self):\n        self.env['x'].create({})\n")
got = [f for f in verify_robustness.check_constrains_compute(ALL, ast.parse(CC)) if f[2] == "compute-creates"]
assert [f[0] for f in got] == [7], got
print("ok: compute-creates on field computes only")

# maybe-unbound: read in `a if test else b` under the test that set it
MI = "def f(w, m):\n    if w:\n        s = [1]\n    return len(s) if w else m\n"
assert verify_runtime.check_maybe_unbound(MI.split("\n"), ALL, ast.parse(MI)) == []
MJ = MI.replace("len(s) if w else m", "len(s) if m else w")
assert verify_runtime.check_maybe_unbound(MJ.split("\n"), ALL, ast.parse(MJ))
print("ok: maybe-unbound under a conditional expression")

# stored-today: now() only as the stand-in for a missing value
ST = ("class L(models.Model):\n    q = fields.Float(compute='_c', store=True)\n\n    def _c(self):\n"
      "        for l in self:\n            o = l.o_ids.sorted(lambda o: (o.create_date or fields.Datetime.now(), o.id))\n"
      "            l.q = o.qty\n")
assert verify_robustness.check_stored_today(ALL, ast.parse(ST), ST) == []
ST2 = ST.replace("(o.create_date or fields.Datetime.now(), o.id)", "(fields.Datetime.now() - o.create_date, o.id)")
assert verify_robustness.check_stored_today(ALL, ast.parse(ST2), ST2)
print("ok: stored-today ignores a fallback")

# line-search: line.write() follows the write of the lines' own model, not another model's override
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "m")
    os.makedirs(os.path.join(m, "models"))
    other = ("from odoo import models\n\n\nclass S(models.Model):\n    _name = 'x.sugg'\n\n    def write(self, vals):\n"
             "        self.search([])\n        return super().write(vals)\n")
    open(os.path.join(m, "models", "s.py"), "w").write(other)
    LS = ("class F(models.Model):\n    _name = 'x.f'\n\n    def go(self):\n        lines = self.env['x.line'].search([])\n"
          "        for line in lines:\n            line.write({'a': 1})\n")
    p_ = os.path.join(m, "models", "f.py")
    open(p_, "w").write(LS)
    assert verify_robustness.check_line_search(p_, LS.split("\n"), ALL, m, ast.parse(LS), LS) == []
    open(os.path.join(m, "models", "s.py"), "w").write(other.replace("x.sugg", "x.line"))
    assert verify_robustness.check_line_search(p_, LS.split("\n"), ALL, m, ast.parse(LS), LS)
print("ok: line-search per model")

# security: create without write is a decision when every write of the module runs as superuser
from odoo_agent import verify_access  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "m")
    os.makedirs(os.path.join(m, "models"))
    os.makedirs(os.path.join(m, "security"))
    py = ("from odoo import models\n\n\nclass O(models.Model):\n    _name = 'x.override'\n\n    def action_approve(self):\n"
          "        self.sudo().write({'state': 'approved'})\n\n    def _expire(self):\n"
          "        old = self.sudo().search([])\n        old.write({'state': 'expired'})\n")
    open(os.path.join(m, "models", "o.py"), "w").write(py)
    csvp = os.path.join(m, "security", "ir.access.csv")
    rows = ["id,name,model_id,group_id/id,operation,domain", "a,x,x.override,m.group_user,cr,"]
    open(csvp, "w").write("\n".join(rows))
    sec = lambda: [f for f in verify_access.check_security_rows(None, csvp, rows, {1, 2}, m, {}) if "never update" in f[3]]  # noqa: E731
    assert sec() == [], sec()
    open(os.path.join(m, "models", "o.py"), "w").write(py.replace("self.sudo().write(", "self.write("))
    assert sec(), "a write with the user's rights still warns"
print("ok: create-only rows with sudo writes")

# verify cache: an access row names its model bare; a view extending another one follows any model code
from odoo_agent.verify_cache import ANY_MODEL_CODE, _refs  # noqa: E402
assert "x_override" in _refs("id,name,model_id,group_id/id,operation,domain\na,x,x.override,m.group_user,cr,\n")
assert ANY_MODEL_CODE in _refs('<record id="v" model="ir.ui.view"><field name="inherit_id" ref="product.x"/></record>')
assert ANY_MODEL_CODE in _refs("from odoo import models\n\nclass P(models.Model):\n    _inherit = 'product.product'\n")
assert ANY_MODEL_CODE not in _refs('<record id="v" model="ir.ui.view"><field name="model">x.y</field></record>')
from odoo_agent import verify_cache  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    here = os.getcwd()
    os.chdir(d)
    py, xml, oth = (os.path.join(d, n) for n in ("p.py", "v.xml", "o.py"))
    open(py, "w").write("class P(models.Model):\n    _inherit = 'product.product'\n    def a(self):\n        pass\n")
    open(xml, "w").write('<odoo><record id="v" model="ir.ui.view"><field name="inherit_id" ref="product.t"/></record></odoo>')
    open(oth, "w").write("class O(models.Model):\n    _name = 'x.o'\n")
    calls = []
    verify_cache.checked([py, xml, oth], lambda p: calls.append(os.path.basename(p)) or [], "k")
    calls.clear()
    open(py, "w").write(open(py).read().replace("def a(", "def b("))
    verify_cache.checked([py, xml, oth], lambda p: calls.append(os.path.basename(p)) or [], "k")
    assert sorted(calls) == ["p.py", "v.xml"], calls
    os.chdir(here)
print("ok: verify cache follows csv models and extended views")

# ui stop: the whole process tree, Chrome's profile; --own engines in a slot of their own
from odoo_agent import cmd_ui  # noqa: E402
assert os.getpid() in cmd_ui._tree(os.getpid())
assert cmd_ui._paths("scratch20", own=True)["sock"] != cmd_ui._paths("scratch20", own=False)["sock"]
assert cmd_ui._engines_with("/nonexistent/engine.sock") == []
print("ok: ui stop helpers")


# Odoo 20 source: a compare with a value the selection does not have, a t-model on a useState key
SRC = os.environ.get("ODOO20_SRC", os.path.expanduser("~/workspace/odoo20"))
if not os.path.isdir(SRC):
    print("skipped the Odoo 20 cases: no checkout")
    sys.exit(0)
from odoo_agent import verify_traps5, verify_version_traps_js  # noqa: E402
from odoo_agent.index import Index  # noqa: E402
ix = Index(SRC, [SRC + "/addons", SRC + "/odoo/addons"], quiet=True)
SEL = '''class S(models.Model):
    _inherit = 'stock.quant'

    def go(self):
        for quant in self:
            if quant.product_id.tracking != 'none':
                pass
            if quant.product_id.tracking in ('lot', 'serial'):
                pass
'''
got = [f for f in verify_traps5.check_bad_selection(ix, ast.parse(SEL), ALL) if "always" in f[3]]
assert [f[0] for f in got] == [6] and "tracking" in got[0][3], got
print("ok: bad-selection on a compare")

tm = lambda expr, js: verify_version_traps_js._owl_template_hits(SRC, [f'<input t-model="{expr}"/>'], {1}, js_text=js)  # noqa: E731
assert tm("this.state.dateFrom", "this.state = useState({dateFrom: ''})"), "t-model on a useState key"
assert tm("this.dateFrom", 'dateFrom = signal("")') == []
assert tm("late_element.model", "") == []
print("ok: t-model needs a signal")

from odoo_agent import version_facts  # noqa: E402
facts = "\n".join(version_facts.facts(SRC)) if hasattr(version_facts, "facts") else open(version_facts.__file__).read()
assert "read as raw bytes" not in facts and "BinaryValue" in facts
print("ok: binary fact")

# single-model-method: a helper returning one relational field holds only that comodel
from odoo_agent.types import Types  # noqa: E402
_h = lambda code, model: verify_runtime._returns_model(Types(ix), ast.parse(code).body[0], code, model)  # noqa: E731
assert _h("def _l(self):\n    return self.order_line.filtered(lambda l: l.product_id)\n", "sale.order") == "sale.order.line"
assert _h("def _l(self, order):\n    return order.order_line\n", None) is None, "order_line is on sale and purchase"
print("ok: single-model-method helper return")

# depends: a model of that module checked in the registry first (an optional feature)
from odoo_agent import verify as _v  # noqa: E402
DEP = '''from odoo import models


class S(models.Model):
    _inherit = 'res.partner'

    def go(self):
        if 'stock.quant' not in self.env:
            return
        warehouse = self.env['stock.warehouse'].search([], limit=1)
        return warehouse.lot_stock_id
'''
_dep = lambda code: [f for f in _v.check_foreign(ix, code.split("\n"), ALL, "base", {}) if f[2] == "depends"]  # noqa: E731
assert _dep(DEP) == [], _dep(DEP)
assert _dep(DEP.replace("        if 'stock.quant' not in self.env:\n            return\n", "")), "unguarded read still warns"
print("ok: depends registry guard")

# view-heir-model: a button added to the template form shows on the variant form, built on it
from odoo_agent.verify_view_heirs import check_view_heirs  # noqa: E402
VH = ['<odoo>', '<record id="v" model="ir.ui.view">', '<field name="model">product.template</field>',
      '<field name="inherit_id" ref="product.product_template_form_view"/>', '<field name="arch" type="xml">',
      '<div name="button_box" position="inside">', '<button name="action_view_x" type="object">',
      '<field name="x_count"/>', '</button>', '</div>', '</field>', '</record>', '</odoo>']
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "m")
    os.makedirs(os.path.join(m, "models"))
    os.makedirs(os.path.join(m, "views"))
    tpl = ("from odoo import fields, models\n\n\nclass T(models.Model):\n    _inherit = 'product.template'\n"
           "    x_count = fields.Integer()\n\n    def action_view_x(self):\n        return {}\n")
    open(os.path.join(m, "models", "t.py"), "w").write(tpl)
    vp = os.path.join(m, "views", "v.xml")
    got = check_view_heirs(ix, vp, VH, set(range(1, 14)), m, {})
    assert [(f[0], f[2]) for f in got] == [(7, "view-heir-model")] and "product.product" in got[0][3], got
    open(os.path.join(m, "models", "p.py"), "w").write(
        "from odoo import models\n\n\nclass P(models.Model):\n    _inherit = 'product.product'\n\n"
        "    def action_view_x(self):\n        return self.product_tmpl_id.action_view_x()\n")
    assert check_view_heirs(ix, vp, VH, set(range(1, 14)), m, {}) == []
    # a view of the template ONLY (mode primary, same model): nothing reaches the variant form
    only = [x.replace("product.product_template_form_view", "product.product_template_only_form_view") for x in VH]
    os.remove(os.path.join(m, "models", "p.py"))
    assert check_view_heirs(ix, vp, only, set(range(1, 14)), m, {}) == []
print("ok: view-heir-model")

# a Domain variable on a field the constraint empties together with the read one (no product -> section line)
PC = "non_accountable_null_fields: CHECK(display_type IS NULL OR (product_id IS NULL AND uom_id IS NULL))"
B = ("domain = Domain.AND([\n    Domain('state', '=', 'purchase'),\n    Domain('product_id', 'in', self.ids),\n])\n"
     "lines = M.search(domain).with_context(a=1)\nfor line in lines:\n    line.uom_id._compute_quantity(1, u)\n")
assert verify._origin_excludes(B, "line", "uom_id", PC)
assert not verify._origin_excludes(B.replace("'product_id', 'in'", "'partner_id', 'in'"), "line", "uom_id", PC)
assert not verify._origin_excludes(B.replace("'product_id', 'in'", "'display_type', '='"), "line", "uom_id", PC)
print("ok: null-case: a Domain variable excludes the empty case")
SC = "non_accountable_null_fields: CHECK(display_type IS NULL OR (product_id IS NULL AND product_uom_id IS NULL))"
assert verify._origin_excludes("for sol in kit_lines.move_id.sale_line_id:\n    sol.product_uom_id._compute_quantity(1, u)\n",
                               "sol", "product_uom_id", SC), "a line a stock move points to has a product"
assert not verify._origin_excludes("for sol in order.order_line:\n    sol.product_uom_id._compute_quantity(1, u)\n",
                                   "sol", "product_uom_id", SC), "every line of an order: sections too"
print("ok: null-case: procurement-linked lines")
MC = "_member_indices_channel_check: CHECK(channel_type = 'chat' OR member_indices IS NULL)"
assert verify._guarded_above(["    if (", "        channel.channel_type == 'chat'",
                              "        and x not in channel.member_indices.split(',')"], "member_indices", MC)
assert not verify._guarded_above(["    y = 1", "    x = channel.member_indices.split(',')"], "member_indices", MC)
print("ok: null-case: a multi-line if tests the switch field")
