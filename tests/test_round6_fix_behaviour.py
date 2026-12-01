"""Run: python3 tests/test_round6_fix_behaviour.py
Round 6 of the core sweep (Odoo 18 / 19 / 20): false-alarm shapes of dead-setting, view-inherit, new-migration,
timezone, phone-blacklist, bs-prefix, single-model-method and conditional-super that a proof removes. Each shape: the
core case stays quiet, the bug the rule is for still fires.
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import index, verify, verify_behaviour as vb, verify_data as vd, verify_module, verify_odoo_facts  # noqa: E402
from odoo_agent import verify_runtime as vr, verify_version_api as vva, core_scope  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def every(body):
    return set(range(1, len(body.splitlines()) + 1))


with tempfile.TemporaryDirectory() as src:
    # ── dead-setting ──
    mods = {
        # a module built on base_set reads company.x_bms_id (l10n_au_hr_payroll_account)
        "user_mod": ("['base_set']", "class C(models.Model):\n    _inherit = 'res.company'\n"
                     "    def go(self):\n        return self.env.company.x_bms_id\n"),
        # the field of a dependency, redefined with tracking=True (l10n_ch_hr_payroll_elm_transmission)
        "up_mod": ("['base']", "class R(models.Model):\n    _name = 'x.rule'\n    x_round = fields.Boolean()\n"
                   "    def r(self):\n        return self.x_round\n"),
    }
    for mod, (deps, body) in mods.items():
        write(src, f"addons/{mod}/__manifest__.py", "{'name': '%s', 'depends': %s}" % (mod, deps))
        write(src, f"addons/{mod}/models/a.py", "from odoo import models, fields\n" + body)
    write(src, "addons/base_set/__manifest__.py", "{'name': 'base_set', 'depends': ['up_mod']}")
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)
    verify.index_for = lambda path: ix
    md = os.path.join(src, "addons", "base_set")

    def dead(body, data=""):
        write(md, "models/s.py", body)
        if data:
            write(md, "data/rules.xml", data)
        vb._outside_readers.cache_clear()
        vb._dependents.cache_clear()
        return sorted(g[0] for g in vb.check_dead_settings(body.splitlines(), every(body), md, {}))

    head = "from odoo import fields, models\nclass S(models.TransientModel):\n    _inherit = 'res.config.settings'\n"
    # default_model= (an ir.default), selection_add=, search=, readonly=True, a *_description text
    assert dead(head + "    default_fuel = fields.Boolean(default_model='hr.version')\n"
                "    layout = fields.Selection(selection_add=[('x', 'X')])\n"
                "    is_mine = fields.Boolean(search='_s')\n    made_by_user = fields.Boolean(readonly=True)\n"
                "    input_description = fields.Char()\n") == []
    # still fires: a plain setting nothing reads
    assert dead(head + "    retries = fields.Integer()\n") == [4]
    comp = "from odoo import fields, models\nclass C(models.Model):\n    _inherit = 'res.company'\n"
    # read by a module that depends on this one; a name nobody reads still fires
    assert dead(comp + "    x_bms_id = fields.Char()\n    x_other = fields.Char()\n") == [5]
    # read under a built name: self.env.company[f"x_{kind}_last_fetched_date"]; a prefix-only f-string is not enough
    fetch = comp + "    x_sale_last_fetched_date = fields.Datetime()\n    def f(self, kind):\n" \
        "        return self.env.company[f\"x_{kind}_last_fetched_date\"]\n"
    assert dead(fetch) == []
    assert dead(fetch.replace('f"x_{kind}_last_fetched_date"', 'f"x_sale_{kind}"')) == [4]
    # python code a data record carries (a salary rule's amount_python_compute reads rule.x_included)
    rule = "from odoo import fields, models\nclass R(models.Model):\n    _inherit = 'x.rule'\n" \
        "    x_included = fields.Boolean()\n"
    data = "<odoo><record id='r' model='x.rule'><field name='code'>result = [r for r in rules if r.x_included]</field>" \
        "</record></odoo>\n"
    assert dead(rule, data) == []
    os.remove(os.path.join(md, "data/rules.xml"))
    assert dead(rule) == [4]
    # the field of a dependency redefined here (tracking=True)
    assert dead(rule.replace("x_included = fields.Boolean()", "x_round = fields.Boolean(tracking=True)")) == []
    print("ok: dead-setting: framework kwargs, dependents, built names, data python, redefined upstream field")

    # ── view-inherit (a checkout of its own: an index is built once per folder) ──
    src = tempfile.mkdtemp(dir=src)
    for mod, deps, auto in (("p_base", "['base']", False), ("p_rate", "['base']", False),
                            ("p_portal_rate", "['p_base', 'p_rate']", True), ("p_app", "['p_base', 'p_rate']", False)):
        write(src, f"addons/{mod}/__manifest__.py", "{'name': '%s', 'depends': %s, 'auto_install': %s, 'data': ['views/v.xml']}" % (mod, deps, auto))
    write(src, "addons/p_base/views/v.xml", '<odoo>\n<record id="form" model="ir.ui.view">\n<field name="arch" type="xml">'
          '\n<form><field name="vat"/>\n<div t-if="record.n.raw_value > 0" class="row" name="counts"/></form>\n'
          '</field>\n</record>\n</odoo>\n')
    write(src, "addons/p_portal_rate/views/v.xml", '<odoo>\n<record id="form_rate" model="ir.ui.view">\n'
          '<field name="inherit_id" ref="p_base.form"/>\n<field name="arch" type="xml">\n'
          '<field name="vat" position="after"><label for="comment"/></field>\n</field>\n</record>\n</odoo>\n')
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)
    app = os.path.join(src, "addons", "p_app")

    def anchors(arch):
        body = ('<odoo>\n<record id="v" model="ir.ui.view">\n<field name="inherit_id" ref="p_base.form"/>\n'
                '<field name="arch" type="xml">\n' + arch + '</field>\n</record>\n</odoo>\n')
        p = write(app, "views/v.xml", body)
        return sorted((g[0], g[1]) for g in vd.check_inherit_locators(ix, p, body.splitlines(), every(body), app))

    # an element this view added in its first xpath, anchored in the second (base_vat)
    assert anchors('<xpath expr="//field[@name=\'vat\']" position="after">\n<div name="box"/>\n</xpath>\n'
                   '<xpath expr="//div[@name=\'box\']" position="inside">\n<span/>\n</xpath>\n') == []
    # a quoted '>' before the name (stock's picking_type_backorder_count div); a commented-out anchor
    assert anchors('<xpath expr="//div[@name=\'counts\']" position="after">\n<span/>\n</xpath>\n'
                   '<!-- <xpath expr="//div[@name=\'gone\']" position="replace"/> -->\n') == []
    # an auto_install module of the depends (portal_rating under appointment) adds the label
    assert anchors('<xpath expr="//label[@for=\'comment\']" position="attributes">\n'
                   '<attribute name="invisible">1</attribute>\n</xpath>\n') == []
    # still fires: an anchor no view has, uncommented
    assert anchors('<xpath expr="//div[@name=\'gone\']" position="replace"/>\n') == [(5, "ERROR")]
    print("ok: view-inherit: own anchor added above, quoted '>', comments, auto_install neighbours")

    # ── new-migration: Odoo's own modules are released ones ──
    mig = os.path.join(src, "addons", "p_app", "migrations", "1.1", "pre-migrate.py")
    write(src, "addons/p_app/migrations/1.1/pre-migrate.py", "def migrate(cr, version):\n    pass\n")
    real_new = verify_module.is_new_module
    verify_module.is_new_module = lambda m: True
    try:
        core_scope.in_core = lambda p: False
        assert [g[2] for g in vr.check_runtime(ix, mig, ["def migrate(cr, version):", "    pass"], {1, 2}, app)] == ["new-migration"]
        core_scope.in_core = lambda p: True
        assert vr.check_runtime(ix, mig, ["def migrate(cr, version):", "    pass"], {1, 2}, app) == []
    finally:
        verify_module.is_new_module = real_new
    print("ok: new-migration: quiet on core, fires on a new module of the user")

    # ── phone-blacklist: the word SMS in a label / Odoo's SMS framework is no telephony send ──
    pm = os.path.join(src, "addons", "p_phone")
    man = write(src, "addons/p_phone/__manifest__.py", "{'name': 'p_phone', 'depends': ['sms']}")
    write(src, "addons/p_phone/views/v.xml", "<odoo><field name='x' string='Send SMS'/></odoo>\n")
    write(src, "addons/p_phone/models/m.py", "def notify(self):\n    self.partner_id._message_sms(body='x', "
          "partner_ids=self.partner_id.ids)\n    return self.partner_id.phone\n")
    verify_module.is_new_module = lambda m: True
    try:
        assert verify_odoo_facts.check_phone_blacklist(man, {1}, pm) == []
        write(src, "addons/p_phone/models/m.py", "def call(self):\n    requests.post(BASE + '/Calls.json', "
              "data={'To': self.lead_id.phone})\n")
        assert [g[2] for g in verify_odoo_facts.check_phone_blacklist(man, {1}, pm)] == ["phone-blacklist"]
    finally:
        verify_module.is_new_module = real_new
    print("ok: phone-blacklist: labels and Odoo's SMS framework quiet, a telephony API fires")

# ── timezone ──
def tz(body):
    L = body.splitlines()
    return [g[0] for g in vb.check_time_and_links(L, every(body), lambda ln: "x.y", None, True) if g[2] == "timezone"]


T = "def f(self, **kwargs):\n    d = {}\n    self.write({'date_x': d})\n"
for parse in ("datetime.strptime(kwargs['d'], DEFAULT_SERVER_DATE_FORMAT)",       # a date only
              "datetime.strptime(\n        kwargs['d'], '%Y-%m-%d'\n    ).date()",  # a date, .date() on the next line
              "datetime.strptime(kwargs['d'], DEFAULT_SERVER_DATETIME_FORMAT)",   # Odoo's own UTC text
              "datetime.strptime(kwargs['d'], '%Y-%m-%dT%H:%M:%SZ')",             # UTC text (esg ADEME)
              "dateutil.parser.parse(kwargs['d'], ignoretz=True)"):               # an offset dropped on purpose
    assert tz(T.replace("d = {}", "d = " + parse)) == [], parse
# a local value handed to the context / a search, nothing stored (website_sale_renting's cart routes)
CTX = "def f(self, **kwargs):\n    start_date = fields.Datetime.to_datetime(kwargs['d'])\n" \
    "    request.update_context(start_date=start_date)\n"
assert tz(CTX) == []
assert tz(CTX.replace("request.update_context(start_date=start_date)", "self.date_start = start_date")) == [2]
assert tz(T.replace("d = {}", "d = datetime.strptime(kwargs['d'], '%Y-%m-%d %H:%M')")) == [2]
print("ok: timezone: dates, UTC text and dropped offsets quiet; a local wall-clock time fires")

# ── bs-prefix: var(--bs-x, fallback) works when --bs-x is not defined ──
real_cite = vva._bs_cite
vva._bs_cite = lambda s, p: "web/static/src/scss/bootstrap_overridden.scss:63"
try:
    css = ".a { padding: var(--bs-list-group-border-width, 1px); }\n.b { color: var(--bs-border-color); }\n"
    assert [g[0] for g in vva.check_styles("/nowhere", css.splitlines(), every(css))] == [2]
finally:
    vva._bs_cite = real_cite
print("ok: bs-prefix: a var() with a fallback is quiet")

# ── single-model-method: a tuple dict key / a short name of the model ──
class Hit:
    pass


def smm(body):
    real = vr._single_model_def
    vr._single_model_def = lambda ix, name: ("stock.location", "addons/stock/models/stock_location.py", 1) \
        if name == "should_bypass" else None
    try:
        L = body.splitlines()
        return [g[0] for g in vr.check_single_model_method(None, L, every(body), ast.parse(body))]
    finally:
        vr._single_model_def = real


LOOP = ("from odoo import models\nclass Q(models.Model):\n    _name = 'stock.quant'\n    def f(self):\n"
        "        res = self._read_group([], ['product_id', 'location_id', 'lot_id'], ['qty:sum'])\n"
        "        res = {(p, location, lot): q for p, location, lot, q in res}\n"
        "        for KEY, qty in res.items():\n            if VAR.should_bypass():\n                pass\n")
try:
    import odoo_agent.verify_runtime as _r
    _r.Types.roots = lambda self, body, model: {}
except AttributeError:
    pass
assert smm(LOOP.replace("KEY", "(product, location, lot)").replace("VAR", "location")) == []
assert smm(LOOP.replace("KEY", "loc").replace("VAR", "loc")) == []
assert smm(LOOP.replace("KEY", "(product, rec, lot)").replace("VAR", "rec")) == [8]
# a helper's dict with tuple keys may hold anything: still fires
assert smm(LOOP.replace("res.items()", "self._helper().items()").replace("KEY", "(product, location, lot)")
           .replace("VAR", "location")) == [8]
print("ok: single-model-method: tuple keys and short model names quiet; an unnamed record fires")

# ── conditional-super ──
fd = lambda body: next(n for n in ast.walk(ast.parse(body)) if isinstance(n, ast.FunctionDef))  # noqa: E731
P = "def _parse(self, raw_file):\n"
CAMT = fd(P + "    root = self._check_camt(raw_file)\n    if root is not None:\n        return 1\n"
          "    return super()._parse(raw_file)\n")
OFX = fd(P + "    if not self._check_ofx(raw_file):\n        return super()._parse(raw_file)\n    return 2\n")
CODA = fd(P + "    for enc in ('utf_8',):\n        record_data = raw_file.decode(enc)\n"
          "    if not self._check_coda(record_data):\n        return super()._parse(raw_file)\n    return 3\n")
# the other tests a local set from its own check / an argument derived from the parameter
assert vr._format_dispatch("not (root is not None)", OFX, CAMT)
assert vr._format_dispatch("not self._check_coda(record_data)", OFX, CODA)
# still fires: the same check on both sides
assert not vr._format_dispatch("not self._check_ofx(raw_file)", OFX, OFX)
# file kinds: the OCR's images vs a UBL override acting only on XML; two XML overrides still fire
OCR = fd("def _type(self, file_data):\n    if 'jpeg' in file_data['mimetype']:\n        return 'jpg'\n"
         "    return super()._type(file_data)\n")
UBL = fd("def _type(self, file_data):\n    tree = file_data['xml_tree']\n    if tree is not None and tree.findtext('X') == 'a':\n"
         "        return 'ubl'\n    return super()._type(file_data)\n")
assert vr._kind_dispatch("not ('jpeg' in file_data['mimetype'])", OCR, UBL)
assert not vr._kind_dispatch("not (tree is not None and tree.findtext('X') == 'b')", UBL, UBL)
# the other skips super() only on an empty self.move_ids; this one only loops over it (still fires: it writes)
LOOP_F = fd("def reverse_moves(self, is_modify=False):\n    moves = self.move_ids\n    if is_modify:\n"
            "        for m in moves.filtered('x'):\n            m.go()\n    return super().reverse_moves(is_modify)\n")
assert vr._loops_only_on("self.move_ids", LOOP_F)
assert not vr._loops_only_on("self.move_ids", fd("def reverse_moves(self, is_modify=False):\n"
                                                 "    self.code = '1'\n    return super().reverse_moves(is_modify)\n"))
# the absorbing value: False under `not x and super()`, True under `if c: return True`; a value of its own fires
SUBS = fd("def _ok(self):\n    if self.recurring:\n        return False\n    return super()._ok()\n")
assert vr._absorbing(SUBS, fd("def _ok(self):\n    return not self.event_id and super()._ok()\n"))
assert not vr._absorbing(SUBS, fd("def _ok(self):\n    return not self.event_id or super()._ok()\n"))
DON = fd("def _can(self, f=None):\n    if f == 'image' and self.d:\n        return True\n    return super()._can(f)\n")
assert vr._absorbing(DON, fd("def _can(self, f=None):\n    if f == 'x':\n        return True\n    return super()._can(f)\n"))
assert not vr._absorbing(DON, fd("def _can(self, f=None):\n    if f == 'x':\n        return False\n    return super()._can(f)\n"))
print("ok: conditional-super: format checks through locals, file kinds, loops on an empty field, absorbing values")
# an earlier `if c: return super()` keeps counting (payment_authorize: other providers first, then the gateway answer)
AUTH = ("def m(self):\n    if self.provider_code != 'authorize':\n        return super().m()\n    st = self.x()\n"
        "    if st == 'voided':\n        return 1\n    else:\n        return super().m()\n")
cond = vr._super_only_when(fd(AUTH).body, "m", AUTH)
assert "provider_code != 'authorize'" in cond, cond
assert vr._disjoint_literals(cond, fd("def m(self):\n    if self.provider_code != 'adyen':\n        return super().m()\n"))
# a module constant resolves in its own file (grabfood / gofood PROVIDER_CODE); the same constant value still fires
mine = fd("def m(self):\n    if self.provider_code != PROVIDER_CODE:\n        return super().m()\n    return 1\n")
K = lambda v: {"PROVIDER_CODE": ast.Constant(v)}  # noqa: E731
assert vr._disjoint_literals("self.provider_code != PROVIDER_CODE", mine, K("grab"), K("go"))
assert not vr._disjoint_literals("self.provider_code != PROVIDER_CODE", mine, K("go"), K("go"))
print("ok: conditional-super: earlier super paths and module constants")
# a local set once from the context shows its key (sale_subscription's skip_line_status_compute)
SKIP = fd("def _c(self):\n    skip = self.env.context.get('skip_x')\n    if skip:\n        return\n    super()._c()\n")
assert vr._inline_locals("not skip", SKIP) == "not self.env.context.get('skip_x')"
assert vr._inline_locals("not other", SKIP) == "not other"
print("ok: conditional-super: locals inlined into the condition")
# still fires: this override changes its argument on the way (hr_holidays_attendance pops '_from_attendance')
PH = fd("def _adapt(self, vals):\n    if not vals.get('cal'):\n        return False\n    return super()._adapt(vals)\n")
assert not vr._absorbing(PH, fd("def _adapt(self, vals):\n    if vals.pop('_from_att', False):\n        return False\n"
                                "    return super()._adapt(vals)\n"))
assert vr._absorbing(PH, fd("def _adapt(self, vals):\n    if vals.get('_from_att'):\n        return False\n"
                            "    return super()._adapt(vals)\n"))
print("ok: conditional-super: an absorbing override that changes its argument still fires")
