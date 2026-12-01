"""Run: python3 tests/test_round3_runtime.py
Round 3 of the core sweep (Odoo 18 / 19 / 20): false alarms of conditional-super, maybe-unbound, read-after-super,
company-dependent and single-model-method that a proof removes. Each pattern: the core shape stays quiet, the bug the
rule is for still fires (fake Odoo 20 checkout for the rules that ask the index).
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import index, verify_flow, verify_runtime as vr  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def lines_of(fn, body, *a):
    L = body.splitlines()
    return [g[0] for g in fn(L, set(range(1, len(L) + 1)), ast.parse(body), *a)]


def fdef(body):
    return next(n for n in ast.walk(ast.parse(body)) if isinstance(n, ast.FunctionDef))


# ── conditional-super: when the other override calls super() ──
S = lambda body: vr._super_only_when(ast.parse(body).body[0].body, "m", body)  # noqa: E731
# the test itself calls super() (l10n_mx_edi_pos `if not (msg := super().m()):`): every path calls it
assert S("def m(self):\n    if not (r := super().m()):\n        return 1\n    return r\n") is None
assert S("def m(self):\n    if not self.a:\n        return 1\n    return super().m()\n") == "self.a"
# a recordset split in two, each part handed to super() (pos_online_payment write); a second part that is not
# self - first still fires
SPLIT = ("def m(self):\n    a = self.filtered('x')\n    b = {}\n    if a:\n        super(C, a).m()\n"
         "    if b:\n        super(C, b).m()\n    return True\n")
assert S(SPLIT.format("self - a")) is None
assert S(SPLIT.format("self.browse()")) == "a"
print("ok: conditional-super: super() in the test, a split recordset")

# my override acts only where the other one calls super() (else branch, local reads, *args, a non-leaving if);
# acting in the other's own case fires
P = lambda other, mine: vr._passes_through_there(fdef(other), fdef(mine), vr._super_only_when(  # noqa: E731
    fdef(other).body, "m", other), None, None)
OTHER = "def m(self, *args):\n    if self.code != 'b':\n        return super().m(*args)\n    return 2\n"
ELSE = "def m(self, *args):\n    if self.code == '{}':\n        return 1\n    else:\n        return super().m(*args)\n"
assert P(OTHER, ELSE.format("a"))
assert not P(OTHER, ELSE.format("b"))
LOCAL = ("def m(self, *args):\n    flag = self.mode == 'x'\n    if self.code == '{}' and flag:\n"
         "        return 1\n    return super().m(*args)\n")
assert P(OTHER, LOCAL.format("a"))           # a local read with no call before the test is no action
assert not P(OTHER, LOCAL.format("b"))
RUN_ON = "def m(self, *args):\n    if self.code == '{}':\n        self.x = 1\n    return super().m(*args)\n"
assert P(OTHER, RUN_ON.format("a"))
assert not P(OTHER, RUN_ON.format("b"))
# super(C, self.with_context(...)) hands another context on: not a pass-through
CTX = "def m(self, *args):\n    if self.code == 'b':\n        return super(C, self{}).m(*args)\n    return 1\n"
assert P(OTHER, CTX.format(""))
assert not P(OTHER, CTX.format(".with_context(k=1)"))
print("ok: conditional-super: else / local / run-on / *args / context pass-through")

# account_edi_ubl_cii `[*_children('account.edi.xml.cii')]` over _inherit_children: every value is a model name
MODELS = ("def m(self):\n    def kids(model):\n        out = {model}\n"
          "        for c in self.env.registry[model]._inherit_children:\n            out |= kids(c)\n        return out\n"
          "    return [*kids('a.b'), *kids('c.d')]\n")
assert vr._returns_models(fdef(MODELS))
assert not vr._returns_models(fdef(MODELS.replace("._inherit_children", ".children")))
assert vr._returns_literals(fdef("def m(self):\n    return [*super().m(), 'x']\n")) == ("values", frozenset({"x"}))
assert vr._returns_literals(fdef("def m(self):\n    return [*super().m(), self.code]\n")) is None
print("ok: conditional-super: literal / model-name helper lists")

with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/base/models/a.py", "from collections import defaultdict\nfrom odoo import api, models, fields\n"
          "class Tx(models.Model):\n    _name = 'pay.tx'\n    provider_code = fields.Char()\n    operation = fields.Char()\n"
          "    code = fields.Char()\n    method_id = fields.Many2one('pay.method')\n"
          "    def _proc(self, vals):\n        return {}\n    def _export(self):\n        return {}\n"
          "class Method(models.Model):\n    _name = 'pay.method'\n    def _get_sdd_codes(self):\n        return []\n"
          "class P(models.Model):\n    _name = 'p.doc'\n    name = fields.Char()\n"
          "    def _label(self):\n        return ''\n    def _label2(self):\n        return ''\n"
          "class A(models.Model):\n    _name = 'a.doc'\n    ref_id = fields.Many2one('b.doc')\n"
          "    tag_ids = fields.Many2many('t.tag')\n    def _go(self):\n        self.ref_id.tag_ids = False\n"
          "    def _go2(self):\n        self.tag_ids = False\n    def _log(self, x):\n        pass\n"
          "class B(models.Model):\n    _name = 'b.doc'\n    tag_ids = fields.Many2many('t.tag')\n"
          "class T(models.Model):\n    _name = 't.tag'\n"
          "class Partner(models.Model):\n    _name = 'res.partner'\n    property_x = fields.Char(company_dependent=True)\n"
          "class Users(models.Model):\n    _name = 'res.users'\n    def _notify_only(self):\n        pass\n"
          "class Dev(models.Model):\n    _name = 'u.dev'\n    user_id = fields.Many2one('res.users')\n"
          "    def _classify(self):\n        by_user = defaultdict(lambda: self.env['u.dev'])\n"
          "        for d in self:\n            by_user[d.user_id] |= d\n        return by_user\n"
          "class Prod(models.Model):\n    _name = 'prod.t'\n    name = fields.Char()\n    taxes_id = fields.Many2many('acc.tax')\n"
          "class Tax(models.Model):\n    _name = 'acc.tax'\n    def _flatten(self):\n        return self\n")
    mods = {
        # payment_flutterwave: super() skipped only for its own pending token transactions
        "pay_flutter": "class X(models.Model):\n    _inherit = 'pay.tx'\n    def _proc(self, vals):\n"
                       "        if not self._fw_pending():\n            return super()._proc(vals)\n        return {'fw': 1}\n"
                       "    def _fw_pending(self):\n        return self.filtered_domain([('provider_code', '=', 'fw'), "
                       "('operation', '=', 'token')])\n",
        # account_sepa_direct_debit: the codes a helper lists, each override appending its own
        "pay_sdd": "class X(models.Model):\n    _inherit = 'pay.tx'\n    def _export(self):\n"
                   "        if self.code in self.method_id._get_sdd_codes():\n            return {'sdd': 1}\n"
                   "        return super()._export()\n"
                   "class Y(models.Model):\n    _inherit = 'pay.method'\n    def _get_sdd_codes(self):\n"
                   "        res = super()._get_sdd_codes()\n        res.append('sdd')\n        return res\n",
        # account_reports: a context key only it sets
        "reports_mod": "class X(models.Model):\n    _inherit = 'p.doc'\n    def _label(self):\n"
                       "        if self.env.context.get('show_more_info'):\n            return 'more'\n"
                       "        return super()._label()\n    def _print(self):\n"
                       "        return self.with_context(show_more_info=True)._label()\n",
        # website_sale_subscription: a field of a module it builds on (sub_base), unknown to the other side
        "sub_base": "class X(models.Model):\n    _inherit = 'p.doc'\n    is_sub = fields.Boolean()\n",
        "sub_web": "class X(models.Model):\n    _inherit = 'p.doc'\n    def _label2(self):\n"
                   "        if self.is_sub:\n            return 'S'\n        return super()._label2()\n",
    }
    deps = {"sub_web": "['sub_base']"}
    for mod, body in mods.items():
        write(src, f"addons/{mod}/__manifest__.py", "{'name': '%s', 'depends': %s}" % (mod, deps.get(mod, "['base']")))
        write(src, f"addons/{mod}/models/a.py", "from odoo import models, fields\n" + body)
    write(src, "addons/ax_mod/__manifest__.py", "{'name': 'ax_mod', 'depends': ['base']}")
    ix = index.Index(src, [os.path.join(src, "addons"), os.path.join(src, "odoo", "addons")], quiet=True)

    def found(body, rule):
        path = write(src, "addons/ax_mod/models/m.py", body)
        verify_flow._MDEFS.clear()
        ix.__dict__.pop("_context_key_mods", None)
        L = body.splitlines()
        return sorted(g[0] for g in vr.check_runtime(ix, path, L, set(range(1, len(L) + 1)),
                                                     os.path.join(src, "addons", "ax_mod"), {}) if g[2] == rule)

    head = "from odoo import api, models\nclass M(models.Model):\n    _inherit = '{}'\n"
    CS = "conditional-super"
    # a helper that filters on literal code fields: the other's own case is provider_code 'fw', operation 'token'
    fw = head.format("pay.tx") + "    def _proc(self, vals):\n        if self.provider_code != '{}':\n" \
        "            return super()._proc(vals)\n        return {{'mine': 1}}\n"
    assert found(fw.format("adyen"), CS) == []
    assert found(fw.format("fw"), CS) == [4]
    # the codes the helper lists (every definition: literals only)
    sdd = head.format("pay.tx") + "    def _export(self):\n        if self.code == '{}':\n            return {{'mine': 1}}\n" \
        "        return super()._export()\n"
    assert found(sdd.format("iso"), CS) == []
    assert found(sdd.format("sdd"), CS) == [4]
    # a context key no module but the other names; named here too, it is not the other's own case any more
    lab = head.format("p.doc") + "    def _label(self):\n        return super()._label() + '{}'\n"
    assert found(lab.format("!"), CS) == []
    assert found(lab.format("show_more_info"), CS) == [4]
    # a field of the other's dependency, this override always calls super(); dispatching itself: both can apply
    lab2 = head.format("p.doc") + "    def _label2(self):\n{}        return super()._label2() + '!'\n"
    assert found(lab2.format(""), CS) == []
    assert found(lab2.format("        if self.name == 'q':\n            return 'Q'\n"), CS) == [4]
    print("ok: conditional-super: helper filter / helper codes / own context key / family field")

    # inlining a one-line helper; two definitions of it: no inlining
    assert vr._inline_helpers(ix, "not self._fw_pending()").startswith("not self.filtered_domain(")
    assert vr._inline_helpers(ix, "not self._label()") == "not self._label()"

    # the framework's own method returns at once on an empty recordset: `if not self: return True` is no skip
    class Ix:
        pass
    fake = Ix()
    base = write(src, "fw/models.py", "class BaseModel:\n    def unlink(self):\n        if not self:\n"
                 "            return True\n        return 1\n    def write(self, vals):\n        return 1\n")
    fake.__dict__["_member_hits"] = {
        ("x.y", "unlink"): ([{"module": vr.FRAMEWORK, "kind": "method", "file": base, "start": 2, "line": 2,
                              "end": 5}], ["x.y"]),
        ("x.y", "write"): ([{"module": vr.FRAMEWORK, "kind": "method", "file": base, "start": 6, "line": 6,
                             "end": 7}], ["x.y"])}
    assert vr._empty_like_base(fake, "x.y", "unlink", "self")
    assert not vr._empty_like_base(fake, "x.y", "write", "self")
    assert not vr._empty_like_base(fake, "x.y", "unlink", "self.a")
    print("ok: conditional-super: inlined helper, empty recordset like the base")

    # read-after-super: the other definition writes tag_ids of a related b.doc, not of self; a values-dict key
    ras = head.format("a.doc") + "    def {0}(self):\n        super().{0}()\n        {1}\n"
    assert found(ras.format("_go", "self._log(self.tag_ids)"), "read-after-super") == []
    assert found(ras.format("_go2", "self._log(self.tag_ids)"), "read-after-super") == [6]
    assert found(ras.format("_go2", "self.env['b.doc'].create({'tag_ids': []})"), "read-after-super") == []
    print("ok: read-after-super: write on another model, a values-dict key")

    # company-dependent: a loop over with_company(...) records, a compute over self; a plain loop over self fires
    cd = head.format("res.partner") + "    {}\n    def f(self, company):\n        for p in self{}:\n" \
        "            p.property_x = 1\n"
    assert found(cd.format("pass", ".with_company(company)"), "company-dependent") == []
    assert found(cd.format("@api.depends('name')", ""), "company-dependent") == []
    assert found(cd.format("pass", ""), "company-dependent") == [7]
    print("ok: company-dependent: with_company loop, compute")

    # single-model-method: the key of a dict the helper fills as by_user[d.user_id]; a groupby field of _read_group
    smm = head.format("u.dev") + "    def f(self):\n        for user, devs in self._classify().items():\n" \
        "            {}._notify_only()\n"
    assert found(smm.format("user"), "single-model-method") == []
    assert found(smm.format("devs"), "single-model-method") == [6]
    rg = head.format("prod.t") + "    def f(self):\n        for tax, ids in self._read_group([], groupby=['{}'], " \
        "aggregates=['id:array_agg']):\n            tax._flatten()\n"
    assert found(rg.format("taxes_id"), "single-model-method") == []
    assert found(rg.format("name"), "single-model-method") == [6]
    print("ok: single-model-method: dict key from a helper, _read_group key")

# ── maybe-unbound ──
MU = vr.check_maybe_unbound
# `case int() as c` binds (chart_template should_delay); a case without the capture fires
M = "def f(x):\n    if x:\n        c = 1\n    match x:\n        case int(){}:\n            print(c)\n"
assert lines_of(MU, M.format(" as c")) == []
assert lines_of(MU, M.format("")) == [6]
# for / else that raises: only the break with the value set reaches the read (website_forum edit_answer)
FE = "def f(xs):\n    for x in xs:\n        if x:\n            a = x\n            break\n{}    return a\n"
assert lines_of(MU, FE.format("    else:\n        raise ValueError()\n")) == []
assert lines_of(MU, FE.format("")) == [6]
# a loop over a dict grouped from the tested recordset (l10n_fr_hr_holidays `fr_leaves.grouped(...)`)
GR = "def f(leaves):\n    if leaves:\n        h = 1\n    by = {}.grouped('c')\n    for k, v in by.items():\n        print(h)\n"
assert lines_of(MU, GR.format("leaves")) == []
assert lines_of(MU, GR.format("others")) == [6]
# `w = a and b` read under `if w:` says a (hr_attendance is_weekly_flexible); `a or b` does not
AL = "def f(a, b):\n    w = a {} b\n    if a:\n        v = 1\n    if w:\n        print(v)\n"
assert lines_of(MU, AL.format("and")) == []
assert lines_of(MU, AL.format("or")) == [6]
# a witness with a falsy default, set beside the value (ubl_20 epd_tax_to_discount); a truthy default fires
WI = "def f(c):\n    w = {}\n    if c:\n        w = g()\n        v = 1\n    if w:\n        print(v)\n"
assert lines_of(MU, WI.format("{}")) == []
assert lines_of(MU, WI.format("{1: 2}")) == [7]
# a flag set False beside the value, every other binding True (fec export unaffected_earnings_line)
FL = "def f(c):\n    w = True\n    if c:\n        v = 1\n        w = False\n    w = {}\n    if not w:\n        print(v)\n"
assert lines_of(MU, FL.format("True")) == []
assert lines_of(MU, FL.format("x()")) == [8]
# read after a sibling `if not acc: name = ...`, acc set only beside name (bank_rec_widget auto-balance line)
SB = ("def f(p, s):\n    acc = {}\n    if p:\n        name = 1\n        if s:\n            acc = 2\n"
      "    if not acc:\n        name = 3\n    return name\n")
assert lines_of(MU, SB.format("None")) == []
assert lines_of(MU, SB.format("5")) == [9]
# `if w := expr:` sets it, read under `if w:` (account portal access_token); another name fires
WA = "def f(kw):\n    if t := kw.get('t'):\n        d = 1\n    if {}:\n        print(d)\n"
assert lines_of(MU, WA.format("t")) == []
assert lines_of(MU, WA.format("kw")) == [5]
# a `global` name is bound at module level (stock_traceability)
assert lines_of(MU, "def f():\n    global rec\n    if rec == 0:\n        rec = 1\n    return rec\n") == []
assert lines_of(MU, "def f(r):\n    if r == 0:\n        rec = 1\n    return rec\n") == [4]
print("ok: maybe-unbound: match capture, for-else, grouped source, alias, witness, flag, sibling if, walrus, global")
print("ok")
