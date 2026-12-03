"""Run: python3 tests/test_runtime_false_alarms.py
False alarms of verify_runtime.py rules on Odoo's own code (core sweep, Odoo 18 / 19 / 20): each core shape stays
quiet, and the bug the rule is for still fires (fake Odoo 20 checkout).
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


# ── maybe-unbound: correlated conditions ──
MU = vr.check_maybe_unbound
# read under `a and b` after the set under `a` (web models.py 20 group_by); under `b` alone it may be unbound
assert lines_of(MU, "def f(a, b):\n    if a:\n        v = 1\n    if a and b:\n        print(v)\n") == []
assert lines_of(MU, "def f(a, b):\n    if a:\n        v = 1\n    if b:\n        print(v)\n") == [5]
# read after `a and` in the same test (stock_move.py 20: `if to_update and float_compare(qty, back...)`)
assert lines_of(MU, "def f(a, b):\n    if a:\n        v = 1\n    if a and v > b:\n        pass\n") == []
assert lines_of(MU, "def f(a, b):\n    if a:\n        v = 1\n    if b and v > b:\n        pass\n") == [4]
# set under `x in (...)`, read under `x == one of them` (survey_user_input.py, ai_session.py 20), literals or a
# constant of the file; a value outside the set still fires
IN = "STATES = ('p', 'q')\ndef f(x):\n    if x in {}:\n        v = 1\n    if x == '{}':\n        print(v)\n"
assert lines_of(MU, IN.format("('p', 'q')", "p")) == []
assert lines_of(MU, IN.format("STATES", "q")) == []
assert lines_of(MU, IN.format("('p', 'q')", "r")) == [6]
# set under `a or not b`, read under `not b` (web models.py 18 `enable_counters or not expand`)
assert lines_of(MU, "def f(a, b):\n    if a or not b:\n        v = 1\n    if not b:\n        print(v)\n") == []
# two sibling ifs of opposite tests both set it (l10n_be hr_payroll_allocating_paid_time_off.py 20)
assert lines_of(MU, "def f(c):\n    if c.id:\n        v = 1\n    if not c.id:\n        v = 2\n    print(v)\n") == []
# a sentinel default checked with a raise before the read (mrp_workorder.py 20); without the raise it fires
WO = ("def f(ws):\n    best = MAX\n    for w in ws:\n        if w.end < best:\n            best = w.end\n"
      "            best_w = w\n{}    return best_w.id\n")
assert lines_of(MU, WO.format("    if best == MAX:\n        raise ValueError('none')\n")) == []
assert lines_of(MU, WO.format("")) == [7]
assert lines_of(MU, WO.format("    if best == OTHER:\n        raise ValueError('none')\n")) == [9]
# set in the else of `if c:`, read after `if c: return` (purchase account_invoice.py 20); no return: it fires
EX = "def f(c):\n    if c.x:\n        pass\n    else:\n        v = 1\n{}    print(v)\n"
assert lines_of(MU, EX.format("    if c.x:\n        return\n")) == []
assert lines_of(MU, EX.format("")) == [6]
# read in a loop over the collection that was tested (l10n_be 274_XX.py 20: `if self.l:` sets, `for r in
# enumerate(self.l)` reads); a loop over something else fires
LP = "def f(self):\n    if self.l:\n        v = 1\n    for i, r in enumerate(self.{}):\n        print(v)\n"
assert lines_of(MU, LP.format("l")) == []
assert lines_of(MU, LP.format("m")) == [5]
print("ok: maybe-unbound correlated conditions")

# ── conditional-super: every path calls super(), disjoint literals ──
S = lambda body: vr._super_only_when(ast.parse(body).body[0].body, "write", body)  # noqa: E731
# pos_hr hr_employee.py 20 write: a nested `return super()` and a top-level `return super()` after the if
POS = ("def write(self, vals):\n    if 'active' in vals:\n        if vals.get('active', True):\n"
       "            if 'company_id' not in vals:\n                return super().write(vals)\n"
       "        for c in self:\n            c.x = 1\n    return super().write(vals)\n")
assert S(POS) is None
assert S(POS.replace("    return super().write(vals)\n", "    return True\n").replace(
    "                return True\n", "                return super().write(vals)\n")) == "'active' in vals"
assert S("def write(self, vals):\n    if self.a:\n        return False\n    return super().write(vals)\n") == "not (self.a)"
D = lambda cond, body: vr._disjoint_literals(cond, ast.parse(body).body[0])  # noqa: E731
assert D("proxy_type != 'nemhandel'", "def f(self, proxy_type):\n    if proxy_type == 'pdp':\n        return 1\n")
assert D("not (qr_method == 'sct_qr')", "def f(self, qr_method):\n    if qr_method in ('emv_qr', 'x'):\n        return 1\n")
assert not D("proxy_type != 'nemhandel'", "def f(self, proxy_type):\n    if proxy_type == 'nemhandel':\n        return 1\n")
assert not D("proxy_type != 'nemhandel'", "def f(self, proxy_type):\n    return self.x\n")

# ── equality-special-case: a whole file (--scope module) is committed code, not a diff widening a guard ──
EQ = ["def f(self):", "    if self.a and (not self.d or self.d == self.line_id.d):", "        pass"]
assert vr.check_equality_special_case(EQ, {1, 2, 3}, ast.parse("\n".join(EQ))) == []
assert [g[0] for g in vr.check_equality_special_case(EQ, {2}, ast.parse("\n".join(EQ)))] == [2]
print("ok: conditional-super paths / literals, equality-special-case whole file")

with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/base/models/a.py", "from odoo import models, fields\n"
          "class A(models.Model):\n    _name = 'a.doc'\n    code = fields.Char()\n"
          "    line_ids = fields.One2many('b.doc', 'a_id', compute='_compute_line_ids')\n"
          "    partner_ids = fields.Many2many('res.partner')\n    other_ids = fields.Many2many('x.other')\n"
          "    def _get_vals(self, kind):\n        return {}\n"
          "    total = fields.Float(compute='_get_total')\n    def _get_total(self):\n        self.line_ids = False\n"
          "    def _apply(self):\n        self.line_ids = False\n"
          "    def _apply2(self):\n        self.other_ids.line_ids = False\n"
          "    def _compute_line_ids(self):\n        for r in self:\n            r.line_ids = False\n"
          "    def _only_a(self):\n        pass\n    def _split(self):\n        return []\n"
          "    def addnext(self):\n        pass\n    def set(self, v):\n        pass\n"
          "class B(models.Model):\n    _name = 'b.doc'\n    a_id = fields.Many2one('a.doc')\n"
          "class P(models.Model):\n    _name = 'res.partner'\n    property_x = fields.Char(company_dependent=True)\n"
          "    note = fields.Char(string='company_dependent=True')\n"
          "class O(models.Model):\n    _name = 'x.other'\n    property_x = fields.Char()\n")
    # a test model declares text company_dependent (test_orm.company in core): no record of the user's
    write(src, "odoo/addons/test_orm/__manifest__.py", "{'name': 'test_orm', 'depends': ['base']}")
    write(src, "odoo/addons/test_orm/models.py", "from odoo import models, fields\nclass C(models.Model):\n"
          "    _name = 'test_orm.company'\n    text = fields.Text(company_dependent=True)\n")
    for mod, body in (
            ("l10n_xx", "        if self.code != 'XX':\n            return super()._get_vals(kind)\n        return {}\n"),
            ("pay_first", "        if kind != 'card':\n            return super()._get_vals(kind)\n        return {}\n")):
        write(src, f"addons/{mod}/__manifest__.py", f"{{'name': '{mod}', 'depends': ['base']}}")
        write(src, f"addons/{mod}/models/a.py", "from odoo import models\nclass A(models.Model):\n    _inherit = 'a.doc'\n"
              "    def _get_vals(self, kind):\n" + body)
    for mod in ("l10n_yy", "apay_second", "ax_mod", "zz_mod"):
        write(src, f"addons/{mod}/__manifest__.py", f"{{'name': '{mod}', 'depends': ['base']}}")
    write(src, "addons/web/__manifest__.py", "{'name': 'web', 'depends': ['base']}")
    write(src, "addons/web/static/src/core/real.js", "export const Real = 1;\n")
    write(src, "addons/web/static/src/core/lib.js", "const Registry = 1;\nObject.assign(__exports, { Registry, helpers: 2 });\n")
    write(src, "addons/web/static/tests/_framework/mock_real.hoot.js",
          "export function mockRealFactory(name, { fn }) {\n    return (r) => {\n        const mod = fn(r);\n"
          "        return Object.assign(mod, {\n            _OriginalReal: 1,\n        });\n    };\n}\n")
    # mock_functions.hoot.js 20: `functionsModule.clearMemoizeCaches = clearMemoizeCaches; return functionsModule;`
    write(src, "addons/web/static/tests/_framework/mock_fns.hoot.js",
          "export function mockFnsFactory(name, { fn }) {\n    return (...a) => {\n        const fnsModule = fn(...a);\n"
          "        fnsModule.clearCaches = () => {};\n        return fnsModule;\n    };\n}\n")
    write(src, "addons/js_mod/__manifest__.py", "{'name': 'js_mod', 'depends': ['web'], 'assets': {'web.assets_unit_tests': "
          "['js_mod/static/tests/**/*', ('remove', 'js_mod/static/tests/legacy/**/*')]}}")
    ix = index.Index(src, [os.path.join(src, "addons"), os.path.join(src, "odoo", "addons")], quiet=True)

    def found(mod, body, rule):
        path = write(src, f"addons/{mod}/models/m.py", body)
        verify_flow._MDEFS.clear()
        L = body.splitlines()
        return [g for g in vr.check_runtime(ix, path, L, set(range(1, len(L) + 1)), os.path.join(src, "addons", mod), {})
                if g[2] == rule]

    def run(mod, body, rule):
        return sorted(g[0] for g in found(mod, body, rule))

    head = "from odoo import models\nclass M(models.Model):\n    _inherit = '{}'\n"
    # conditional-super: another country's localization / another literal of the same parameter is quiet; an
    # unrelated module still hears about both
    over = head.format("a.doc") + "    def _get_vals(self, kind):\n        if kind == 'wire':\n            return {{}}\n" \
        "        return super()._get_vals(kind)\n"
    others = lambda mod, body: {g[3].split()[0] for g in found(mod, body, "conditional-super")}  # noqa: E731
    assert others("l10n_yy", over.format()) == set()
    assert others("apay_second", over.format()) == {"l10n_xx"}           # pay_first: 'card' vs 'wire'
    plain = head.format("a.doc") + "    def _get_vals(self, kind):\n        return dict(super()._get_vals(kind), a=1)\n"
    assert others("ax_mod", plain) == {"l10n_xx"}                        # one finding per method: the first other
    assert others("ax_mod", plain.replace("return dict", "if self.code == 'ZZ':\n            return {}\n        return dict")) \
        == {"pay_first"}
    # a module that loads after the other one (normal order: depth, then name) sits above it: quiet
    assert others("zz_mod", plain) == set(), others("zz_mod", plain)
    print("ok: conditional-super disjoint localizations / literals")

    # read-after-super: refining a compute's value, a line that sets the field, a key of the values dict are quiet;
    # a plain read of the changed field still fires
    ras = head.format("a.doc") + "    def {}(self, vals=None):\n        super().{}()\n{}"
    assert run("ax_mod", ras.format("_compute_line_ids", "_compute_line_ids",
                                   "        for r in self:\n            r.line_ids = r.line_ids.filtered('a_id')\n"),
               "read-after-super") == []
    assert run("ax_mod", ras.format("_get_total", "_get_total", "        self._log(self.line_ids)\n"),
               "read-after-super") == []                                # a compute not named _compute_
    assert run("ax_mod", ras.format("_apply", "_apply", "        self.line_ids = vals or self.line_ids\n"),
               "read-after-super") == []
    assert run("ax_mod", ras.format("_apply", "_apply", "        if 'line_ids' in vals:\n            pass\n"),
               "read-after-super") == []
    assert run("ax_mod", ras.format("_apply", "_apply", "        self.search([('line_ids', 'in', self.ids)])\n"),
               "read-after-super") == []
    assert run("ax_mod", ras.format("_apply", "_apply", "        self._log(self.line_ids)\n"), "read-after-super") == [6]
    # the parent writes line_ids on OTHER records (self.other_ids): self.line_ids is unchanged
    assert run("ax_mod", ras.format("_apply2", "_apply2", "        self._log(self.line_ids)\n"), "read-after-super") == []
    print("ok: read-after-super")

    # company-dependent: a test model's company_dependent text, a declaration that only names the word, a
    # receiver of a model whose property_x is plain: quiet; res.partner's company_dependent property_x fires
    cd = head.format("a.doc") + "    def f(self, partners):\n        for p in {}:\n            p.{} = 1\n"
    assert run("ax_mod", cd.format("partners", "text"), "company-dependent") == []
    assert run("ax_mod", cd.format("partners", "note"), "company-dependent") == []
    assert run("ax_mod", cd.format("self.other_ids", "property_x"), "company-dependent") == []
    assert run("ax_mod", cd.format("partners", "property_x"), "company-dependent") == [6]
    assert run("ax_mod", cd.format("self.partner_ids", "property_x"), "company-dependent") == [6]
    # the loop variable names a model whose field is plain (`for other in ...: other.property_x`): quiet
    assert run("ax_mod", cd.format("partners", "property_x").replace(" p ", " other ").replace("p.property_x", "other.property_x"),
               "company-dependent") == []
    print("ok: company-dependent")

    # single-model-method: a helper on self in the method's own model, a grouping key named after the model, an
    # xml node's set / addnext: quiet; the same loop from another model, or a key of another name, fires
    loop = "    def f(self):\n        todo = self.filtered('code')\n        for kind, doc in todo._split():\n" \
        "            doc._only_a()\n"
    assert run("ax_mod", head.format("a.doc") + loop, "single-model-method") == []
    assert run("ax_mod", head.format("b.doc") + loop, "single-model-method") == [7]
    grp = head.format("b.doc") + "    def f(self):\n        for {0}, lines in self._get_docs().items():\n" \
        "            {0}._only_a()\n"
    assert run("ax_mod", grp.format("doc"), "single-model-method") == []
    assert run("ax_mod", grp.format("rec"), "single-model-method") == [6]
    xml = head.format("b.doc") + "    def f(self):\n        for node in self._nodes():\n            node.set('a', '1')\n" \
        "            node.addnext(node)\n"
    assert run("ax_mod", xml, "single-model-method") == []
    print("ok: single-model-method")

    # js-import-missing: a name a hoot mock adds (in a test), an Object.assign(__exports) export, a file the manifest
    # removes from its bundle, a missing name never used (WARN): quiet or WARN; a used missing name is an ERROR
    def js(rel, body):
        path = write(src, f"addons/js_mod/static/{rel}", body)
        return sorted((g[0], g[1]) for g in vr.check_runtime(ix, path, body.splitlines(), set(range(1, 4)),
                                                              os.path.join(src, "addons", "js_mod"), {})
                      if g[2] == "js-import-missing")
    mock = 'import { Real, _OriginalReal } from "@web/core/real";\nconsole.log(Real, _OriginalReal);\n'
    assert js("tests/real.test.js", mock) == []
    assert js("tests/fns.test.js", 'import { clearCaches } from "@web/core/real";\nclearCaches();\n') == []
    assert js("tests/fns2.test.js", 'import { clearCache } from "@web/core/real";\nclearCache();\n') == [(1, "ERROR")]
    assert js("src/real_use.js", mock) == [(1, "ERROR")]
    assert js("src/lib_use.js", 'import { Registry, helpers } from "@web/core/lib";\nconsole.log(Registry, helpers);\n') == []
    gone = 'import { Gone } from "@web/core/real";\nconsole.log(Gone);\n'
    assert js("tests/legacy/a/old.test.js", gone) == []
    assert js("tests/new.test.js", gone) == [(1, "ERROR")]
    assert js("src/unused.js", 'import { Real, Gone } from "@web/core/real";\nconsole.log(Real);\n') == [(1, "WARN")]
    print("ok: js-import-missing")

# conditional-super / core-flow-access on Odoo's own community code: an enterprise override that skips super()
# (website_sale_collect 18 vs website_sale_stock_renting, A0201) or an unsudoed enterprise caller (hr_contract 18
# resource_resource.py via project_enterprise, A0045) is not the community module's bug; a community one still is
from odoo_agent import verify_traps2  # noqa: E402
with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/base/models/a.py", "from odoo import models\nclass A(models.Model):\n    _name = 'a.doc'\n"
          "    def _get_vals(self, kind):\n        return {}\n")
    skip = "from odoo import models\nclass A(models.Model):\n    _inherit = 'a.doc'\n    def _get_vals(self, kind):\n" \
        "        if kind != 'card':\n            return super()._get_vals(kind)\n        return {}\n"
    write(src, "enterprise_20/web_enterprise/__manifest__.py", "{'name': 'web_enterprise', 'depends': ['base']}")
    write(src, "enterprise_20/aa_ent/__manifest__.py", "{'name': 'aa_ent', 'depends': ['base']}")
    write(src, "enterprise_20/aa_ent/models/a.py", skip)
    write(src, "addons/zz_comm/__manifest__.py", "{'name': 'zz_comm', 'depends': ['base']}")
    write(src, "addons/zz_comm/models/a.py", skip)
    write(src, "addons/a_mine/__manifest__.py", "{'name': 'a_mine', 'depends': ['base']}")
    ix = index.Index(src, [os.path.join(src, d) for d in ("addons", "odoo/addons", "enterprise_20")], quiet=True)
    over = "from odoo import models\nclass M(models.Model):\n    _inherit = 'a.doc'\n    def _get_vals(self, kind):\n" \
        "        return dict(super()._get_vals(kind), a=1)\n"
    path = write(src, "addons/a_mine/models/m.py", over)
    L = over.splitlines()
    got = {g[3].split()[0] for g in vr.check_runtime(ix, path, L, set(range(1, len(L) + 1)), os.path.join(src, "addons", "a_mine"), {})
           if g[2] == "conditional-super"}
    assert got == {"zz_comm"}, got
    # callers: community sudo, enterprise plain: all sudo for a community file, not for the enterprise one
    write(src, "addons/base/models/c.py", "def f(self):\n    self.sudo()._helper_x()\n")
    write(src, "enterprise_20/aa_ent/models/c.py", "def g(self):\n    self._helper_x()\n")
    assert verify_traps2._callers_all_sudo(ix, "_helper_x", community_of=path)
    assert not verify_traps2._callers_all_sudo(ix, "_helper_x")
    assert not verify_traps2._callers_all_sudo(ix, "_helper_x", community_of=os.path.join(src, "enterprise_20/aa_ent/models/a.py"))
    print("ok: enterprise overrides and callers of community core code")
