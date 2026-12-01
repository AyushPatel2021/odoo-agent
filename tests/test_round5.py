"""Run: python3 tests/test_round5.py  (round 5 of the core-sweep fixes: patterns Odoo's own code uses on purpose stay
quiet, the real mistake still fires)."""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_quality  # noqa: E402


def stored(src):
    L = src.split("\n")
    return [f[2] for f in verify_quality._stored_compute_depends(src, ast.parse(src), set(range(1, len(L) + 1)), {})]


BASE = '''class L(models.Model):
    _name = 'x.line'
    order_id = fields.Many2one('x.order', required=True, ondelete='cascade')
    display_type = fields.Selection([('line_section', 'S')], readonly=True)
    state = fields.Selection([('a', 'A'), ('b', 'B')])
    qty = fields.Float()
    total = fields.Float(compute='_compute_total', store=True)

    @api.depends('qty')
    def _compute_total(self):
        for line in self:
            line.total = 0 if line.display_type else line.qty * len(line.order_id) + (1 if line.{extra} else 0)
'''
# set at creation: a readonly field and a cascading parent link need no @api.depends entry
assert stored(BASE.replace("{extra}", "qty")) == [], stored(BASE.replace("{extra}", "qty"))
# a field that changes (state) still has to be listed
assert stored(BASE.replace("{extra}", "state")) == ["depends"], stored(BASE.replace("{extra}", "state"))
print("ok: stored compute: set-once fields")

# conditional-super: two format parsers in a chain (each checks its own format of the same file)
from odoo_agent import verify_runtime  # noqa: E402
assert verify_runtime._format_dispatch("not self._check_ofx(attachment)", ast.parse(
    "def _parse_bank_statement_file(self, attachment):\n    root = self._check_camt(attachment)\n    if root is not None:\n"
    "        return 1\n    return super()._parse_bank_statement_file(attachment)\n").body[0])
assert not verify_runtime._format_dispatch("not self._check_ofx(attachment)", ast.parse(
    "def _parse_bank_statement_file(self, attachment):\n    return super()._parse_bank_statement_file(attachment)\n").body[0]), \
    "no check of its own: the order matters"
assert not verify_runtime._format_dispatch("vals.get('group_ids')", ast.parse("def write(self, vals):\n    return 1\n").body[0])
print("ok: conditional-super: format dispatch")

# secret-clear: a share-link token the module builds a URL with is no secret; an API key still is
from odoo_agent import verify_robustness  # noqa: E402
share = ("class I(models.Model):\n    _name = 'x.invite'\n    access_token = fields.Char()\n\n"
         "    def _url(self):\n        return f'/invite?access_token={self.access_token}'\n")
assert verify_robustness.check_secret("/m/models/i.py", share.split("\\n"), set(range(1, 10)), share) == []
key = "class C(models.Model):\n    _name = 'x.carrier'\n    api_key = fields.Char()\n"
assert [f[2] for f in verify_robustness.check_secret("/m/models/c.py", key.split("\\n"), {3}, key)] == ["secret-clear"]
print("ok: secret-clear: share-link tokens")

# maybe-unbound: scope, opposite comparisons, a helper that always raises (each would be a NameError claim on core)
def mu(src):
    t = ast.parse(src)
    return [f[3].split(" ")[0] for f in verify_runtime.check_maybe_unbound(src.split("\n"), set(range(1, 99)), t)]
assert mu("def f(self, n):\n    if n:\n        x = [1 for _ in range(n)]\n    return _('a')\n") == [], "comprehension _"
assert mu("def f(self):\n    def method():\n        return 1\n    def patch():\n        if self:\n            method = 2\n"
          "    return method\n") == [], "a def binds the name; a sibling def is another scope"
assert mu("def f(self, q):\n    if q <= 0:\n        t = 1\n    if q > 0:\n        t = 2\n    return t\n") == [], "q <= 0 / q > 0"
assert mu("def f(self, q):\n    if q <= 0:\n        t = 1\n    if q > 1:\n        t = 2\n    return t\n") == ["t"], "not opposite"
RAISE = "def _stop(self, m):\n    raise ValueError(m)\n\ndef f(self, c):\n    if c.vat:\n        n = c.vat\n    else:\n        self._stop('x')\n    return n\n"
assert mu(RAISE) == [], "the else calls a helper that always raises"
assert mu(RAISE.replace("raise ValueError(m)", "return m")) == ["n"], "a helper that returns does not end the path"
print("ok: maybe-unbound: scopes, opposite comparisons, raising helpers")

# selection: values from a module constant (selection_add=DOCUMENT_STATES)
import tempfile  # noqa: E402
from unittest import mock  # noqa: E402
from odoo_agent import verify_module  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    f = os.path.join(d, "doc.py")
    open(f, "w").write("DOCUMENT_STATES = [\n    ('stock_sent', 'Sent'),\n    ('stock_failed', 'Error'),\n]\n")
    hits = [{"code": "state = fields.Selection([('invoice_sent', 'Sent')])", "file": f, "root": d},
            {"code": "state = fields.Selection(selection_add=DOCUMENT_STATES, ondelete={})", "file": f, "root": d}]
    with mock.patch.object(verify_module, "member_hits", return_value=(hits, [])):
        assert verify_module._selection(None, "x.doc", "state") == {"invoice_sent", "stock_sent", "stock_failed"}
print("ok: selection: a module constant's values")

# access: rows given by a module built on this one, an abstract parent class of the file, a sudo-only model
from odoo_agent import verify  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    def w(rel, text):
        os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
        open(os.path.join(d, rel), "w").write(text)
    w("lib/models/a.py", "")
    w("lib_sale/security/ir.model.access.csv", "id,name,model_id:id,group_id:id,perm_read\nx,x,lib.model_lib_card,,1\n")
    w("lib/models/b.py", "def f(self):\n    self.env['lib.bus'].sudo().create({})\n")
    verify._acl_everywhere.cache_clear()

    def acc(src):
        return [f[3].split("'")[1] for f in verify._new_model_access(src.split("\n"), set(range(1, 30)), os.path.join(d, "lib"), {})]
    assert acc("class C(models.Model):\n    _name = 'lib.card'\n    x = fields.Char()\n") == [], "rows in a module built on it"
    assert acc("class B(models.AbstractModel):\n    _name = 'lib.m'\n\nclass M(B):\n    _name = 'lib.mm'\n") == [], "abstract parent"
    assert acc("class B(models.Model):\n    _name = 'lib.bus'\n    x = fields.Char()\n") == [], "only used with sudo()"
    assert acc("class L(models.Model):\n    _name = 'lib.log'\n    x = fields.Char()\n") == ["lib.log"], "no rows anywhere still warns"
print("ok: access: rows elsewhere, abstract parents, sudo-only models")
with tempfile.TemporaryDirectory() as d:
    os.makedirs(os.path.join(d, "m", "security"))
    open(os.path.join(d, "m", "security", "security.xml"), "w").write(
        '<odoo><record model="ir.model.access" id="a"><field name="model_id" ref="model_m_wiz"/></record></odoo>\n')
    verify._acl_everywhere.cache_clear()
    acc2 = lambda src: verify._new_model_access(src.split("\n"), set(range(1, 9)), os.path.join(d, "m"), {})  # noqa: E731
    assert acc2("class W(models.TransientModel):\n    _name = 'm.wiz'\n    x = fields.Char()\n") == [], "rows in a security xml"
    assert acc2("class H(models.Model):\n    _name = 'm.helpers'\n\n    def f(self):\n        return 1\n") == [], "no fields"
    assert acc2("class L(models.Model):\n    _name = 'm.log'\n    x = fields.Char()\n"), "a real model still warns"
print("ok: access: xml rows, field-less helper models")

# not-imported: a file loaded by name at run time (importlib.import_module) is imported
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "pop")
    os.makedirs(os.path.join(m, "utils")); os.makedirs(os.path.join(m, "models"))
    open(os.path.join(m, "models", "s.py"), "w").write("import importlib\nf = importlib.import_module('populate_worker').init\n")
    assert verify._imported_elsewhere(m, "pop", "utils.populate_worker", {})
    assert not verify._imported_elsewhere(m, "pop", "utils.other_worker", {})
print("ok: not-imported: import_module by name")

# stored compute: an inherited field re-declared for its attributes only is no plain field of this class
RE = ("class L(models.Model):\n    _inherit = 'crm.lead'\n    email_normalized = fields.Char(index='trigram')\n"
      "    note = fields.Char(string='Note')\n    email_state = fields.Selection([('a', 'A')], compute='_c', store=True)\n\n"
      "    @api.depends('email_from')\n    def _c(self):\n        for lead in self:\n            lead.email_state = lead.email_normalized and lead.{x}\n")
assert stored(RE.format(x="email_from")) == [], stored(RE.format(x="email_from"))
assert stored(RE.format(x="note")) == ["depends"], "a real new field still counts"
print("ok: stored compute: attribute-only re-declarations")

# core mode: a deprecation WARN on Odoo's own code is dropped, an OWL ERROR stays; outside core both stay
from odoo_agent import core_scope  # noqa: E402
dep = ("/x/a.xml", 3, "WARN", "owl-template", "t-esc is deprecated in this Odoo's OWL (x): use t-out")
err = ("/x/a.xml", 4, "ERROR", "owl-template", "t-model=\"a.b\": the OWL of this Odoo binds t-model to a signal")
with mock.patch.object(core_scope, "in_core", return_value=True):
    assert core_scope.drop_house([dep, err]) == [err]
with mock.patch.object(core_scope, "in_core", return_value=False):
    assert core_scope.drop_house([dep, err]) == [dep, err]
print("ok: core mode: deprecation warnings")

# not-in-assets: a static file an <asset> record of the module's data names (switched on by code) is loaded
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "web_x")
    os.makedirs(os.path.join(m, "data")); os.makedirs(os.path.join(m, "static", "src", "js"))
    open(os.path.join(m, "__manifest__.py"), "w").write("{'name': 'web_x', 'assets': {}}")
    rel = os.path.join("static", "src", "js", "tour.js")
    open(os.path.join(m, rel), "w").write("export const a = 1;\n")
    with mock.patch.object(verify, "asset_patterns", return_value=[]):
        assert verify._not_in_assets(m, "web_x", rel, {}, (d,)), "no bundle, no record: never loaded"
        open(os.path.join(m, "data", "ir_asset.xml"), "w").write(
            '<odoo><asset id="t" active="False"><bundle>web.assets_backend</bundle><path>web_x/static/src/js/tour.js</path></asset></odoo>')
        assert verify._not_in_assets(m, "web_x", rel, {}, (d,)) == []
print("ok: not-in-assets: ir.asset records")

# secret-clear: a key field only system admins can read is shown to them on purpose
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "dlv")
    os.makedirs(os.path.join(m, "models")); os.makedirs(os.path.join(m, "views"))
    open(os.path.join(m, "__manifest__.py"), "w").write("{'name': 'dlv'}")
    open(os.path.join(m, "models", "c.py"), "w").write(
        "class C(models.Model):\n    _inherit = 'delivery.carrier'\n    x_passwd = fields.Char(string='P', groups=\"base.group_system\")\n"
        "    x_api_key = fields.Char(string='K')\n")
    v = os.path.join(m, "views", "v.xml")
    rows = lambda line: [f[2] for f in verify_robustness.check_secret(v, [line], {1}, line)]  # noqa: E731
    assert rows('<field name="x_passwd"/>') == []
    assert rows('<field name="x_api_key"/>') == ["secret-clear"]
print("ok: secret-clear: admin-only fields")

# maybe-unbound: a comprehension binding the same name reads its own variable (regression of the scope fix)
assert mu("def f(self, lines):\n    for line in lines:\n        if line.d:\n            for account_id, v in line.d.items():\n"
          "                pass\n    return {account_id: 1 for account_id, x in lines.items()}\n") == [], "comprehension target"
assert mu("def f(self, lines, other):\n    if lines:\n        account_id = 1\n    return [account_id for x in other]\n") == ["account_id"], \
    "a comprehension that does not bind it still reads fn's variable"
print("ok: maybe-unbound: comprehension binds its own target")

# disk cache: the key changes when ANY file of the package changes, not only the cached function's own source
from odoo_agent import disk_cache  # noqa: E402
def _cached_fn(src):
    return src
with mock.patch.object(disk_cache, "_package_hash", return_value="a"):
    k1 = disk_cache._source(_cached_fn)
with mock.patch.object(disk_cache, "_package_hash", return_value="b"):
    k2 = disk_cache._source(_cached_fn)
assert k1 and k2 and k1 != k2, "a helper edit must give a new cache key"
print("ok: disk cache keys on the whole package")

# Types.roots: a name bound again to another model is unknown; one binding (or the same model again) resolves
from odoo_agent.types import Types  # noqa: E402
_t = Types.__new__(Types)
_t.comodel = lambda m, f: {("sale.order", "order_line"): "sale.order.line"}.get((m, f))
assert _t.roots("for line in self.order_line:\n    line.bad()\n", "sale.order").get("line") == "sale.order.line"
assert "composer" not in _t.roots("composer = self.env['sms.composer']\ncomposer = self.env['whatsapp.composer']\n", "sale.order")
assert _t.roots("lines = self.order_line\nlines = lines.filtered(lambda l: l.x)\n", "sale.order").get("lines") == "sale.order.line"
print("ok: types: rebound names")
# a for line with a trailing comment is typed too
assert _t.roots("for line in self.order_line:  # each line\n    line.bad()\n", "sale.order").get("line") == "sale.order.line"
print("ok: types: for line with a comment")

# maybe-unbound: if / elif with no final else does not bind on every path (a real unset read)
assert mu("def f(self, a, b):\n    if a:\n        d = 1\n    elif b:\n        d = 2\n    return d\n") == ["d"], "if/elif, no else"
assert mu("def f(self, a, b):\n    if a:\n        d = 1\n    elif b:\n        d = 2\n    else:\n        d = 3\n    return d\n") == []
assert mu("def f(self, a, b):\n    if a:\n        d = 1\n    elif b:\n        d = 2\n    else:\n        raise ValueError()\n    return d\n") == []
print("ok: maybe-unbound: if / elif without else")
