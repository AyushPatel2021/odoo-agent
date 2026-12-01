"""Run: python3 tests/test_round7_runtime.py
Round 7 of the core sweep (Odoo 18 / 19 / 20): false alarms of verify_runtime.py rules (maybe-unbound,
conditional-super, read-after-super, company-dependent, constrains-unstored, reacting-write, update-drops). Each shape:
the core form stays quiet, the bug the rule is for still fires (fake Odoo 20 checkout for the rules that ask the index).
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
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


MU = vr.check_maybe_unbound

# ── maybe-unbound ──
# a counter / container that starts empty and is filled only beside the value (website sitemap `pages += 1`,
# stock_picking.py `moves |= ...`, mrp_report_bom_structure.py `planning = {}` read under `.get(...)`)
CNT = "def f(rows):\n    pages = 0\n    for r in rows:\n        if r:\n            pages += 1\n            last = r\n" \
      "    if not pages:\n        return\n    elif pages == 1:\n        print(last)\n"
assert lines_of(MU, CNT) == []
assert lines_of(MU, CNT.replace("    pages = 0\n", "    pages = 0\n    pages += len(rows)\n")) == [11]
RS = "def f(self, v):\n    todo = self.env['x']\n    if v:\n        kind = v\n        todo |= self\n    if todo:\n" \
     "        print(kind)\n"
assert lines_of(MU, RS) == []
assert lines_of(MU, RS.replace("    if todo:\n", "    if v or todo:\n")) == [7]
DG = "def f(self, ops, b):\n    plan = {}\n    if b:\n        day = 1\n        plan = self._sim(b)\n    for o in ops:\n" \
     "        if p := plan.get(o):\n            print(day)\n"
assert lines_of(MU, DG) == []
assert lines_of(MU, DG.replace("    plan = {}\n", "    plan = {'a': 1}\n")) == [8]
# unpacked defaults (mail_thread.py `bounced_record, done = False, False`)
BR = "def f(self, e):\n    rec, done = False, False\n    if e:\n        model = e.model\n        rec = self._get(model)\n" \
     "    if rec:\n        print(model)\n"
assert lines_of(MU, BR) == []
assert lines_of(MU, BR.replace("False, False", "self, False")) == [7]
# a sentinel compared in the loop (crm_lead.py save_team_id = None, stock_account `product = False` / product_id)
SN = "def f(rows):\n    last = None\n    for r in rows:\n        t = r.team or -1\n        if t != last:\n" \
     "            last = t\n            won = r.won\n        print(won)\n"
assert lines_of(MU, SN) == []
assert lines_of(MU, SN.replace("    last = None\n", "    last = 0\n")) == [8]
assert lines_of(MU, SN.replace("            last = t\n", "            last = t\n            continue\n")
                .replace("            won = r.won\n", "")) == []      # no read left to judge, the value is not set
SN2 = "def f(moves):\n    product = False\n    for m in moves:\n        if m.product_id != product:\n" \
      "            product = m.product_id\n            it = iter(product)\n        next(it)\n"
assert lines_of(MU, SN2) == []
assert lines_of(MU, SN2.replace("m.product_id != product", "m.name != product")
                .replace("product = m.product_id", "product = m.name")) == [7]
# set under `if any(P(v) for v in L):`, read in `for x in L:` under P(x) (event_event.py, l10n_th)
AG = "def f(pairs):\n    if any(s for (s, _t) in pairs):\n        counts = {}\n    for s, t in pairs:\n        if {}:\n" \
     "            print(counts)\n"
assert lines_of(MU, AG.replace("{}", "s")) == []
assert lines_of(MU, AG.replace("{}", "t")) == [6]
# string constants of the file, also inside a constant list (base ir_asset.py DIRECTIVES_WITH_TARGET)
IA = "A = 'after'\nB = 'before'\nP = 'append'\nWITH = [A, B]\ndef f(d):\n    if d in WITH:\n        idx = 1\n" \
     "    if d == P:\n        pass\n    elif d == {}:\n        print(idx)\n"
assert lines_of(MU, IA.replace("{}", "A")) == []
assert lines_of(MU, IA.replace("{}", "'append2'")) == [11]
# read in a comprehension over the container filled beside it (voip res_users.py)
CP = "def f(self, x, y):\n    dids = self.env['d']\n    if x:\n        route = {}\n        dids |= x\n" \
     "    return [route[d] for d in dids]\n"
assert lines_of(MU, CP) == []
assert lines_of(MU, CP.replace("[route[d] for d in dids]", "[route[d] for d in y]")) == [6]
# `w == 'up'` false and the else sets w = 'up' (hw_posbox_homepage.py); a tuple binding beside (l10n_ke pos_order.py)
WU = "def f(lin):\n    if lin:\n        ssid = 1\n        wired = g()\n    else:\n        wired = 'up'\n" \
     "    if wired == 'up':\n        pass\n    elif ssid:\n        pass\n"
assert lines_of(MU, WU) == []
assert lines_of(MU, WU.replace("        wired = 'up'\n", "        wired = 'down'\n")) == [9]
KE = "def f(self):\n    if not self.failed:\n        error, data, _d = self._call()\n    else:\n        error = {'c': 1}\n" \
     "    if not error:\n        print(data)\n"
assert lines_of(MU, KE) == []
assert lines_of(MU, KE.replace("{'c': 1}", "{}")) == [7]
# the very same `a or b` test twice (stock_move_line.py write)
OR = "def f(u, vals):\n    if u or 'q' in vals:\n        nxt = 1\n    if u or 'q' in vals:\n        print(nxt)\n"
assert lines_of(MU, OR) == []
assert lines_of(MU, OR.replace("    if u or 'q' in vals:\n        print", "    if u or 'r' in vals:\n        print")) == [5]
# `if c: ... else: w = False`, read under `if w:` (web models.py hierarchize, hr_skills is_certificate)
FL = "def f(h, c):\n    if h and c:\n        get = 1\n    else:\n        h = False\n    if h:\n        print(get)\n"
assert lines_of(MU, FL) == []
assert lines_of(MU, FL.replace("        h = False\n", "        pass\n")) == [7]
CE = "def f(c, rows, t):\n    if c:\n        seen = {}\n    for r in rows:\n        if c:\n            cert = r in t\n" \
     "        else:\n            cert = False\n        if cert:\n            print(seen)\n"
assert lines_of(MU, CE) == []
assert lines_of(MU, CE.replace("            cert = False\n", "            cert = r\n")) == [10]
print("ok: maybe-unbound: filled witness, sentinel loop, any() guard, string constants, comprehension, flag")

# ── conditional-super: a keyword the other override added itself ──
fdef = lambda body: next(n for n in ast.walk(ast.parse(body)) if isinstance(n, ast.FunctionDef))  # noqa: E731
OTHER = fdef("def m(self, *, order=False, **kw):\n    if order:\n        return 1\n    return super().m(order=order, **kw)\n")
MINE = fdef("def m(self, *, pos=False, **kw):\n    return super().m(**kw)\n")
assert vr._own_kwarg("not (order)", OTHER, MINE)
assert not vr._own_kwarg("not (order)", OTHER, fdef("def m(self, *, order=False, **kw):\n    return super().m(**kw)\n"))
assert not vr._own_kwarg("not (order) and x", OTHER, MINE)       # the skip does not need the keyword
print("ok: conditional-super: own keyword")

with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n    def write(self, vals):\n        pass\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/base/models/p.py", "from odoo import api, models, fields\nclass P(models.Model):\n"
          "    _name = 'res.partner'\n    name = fields.Char()\n    related = fields.Char(string='Related Field')\n"
          "    total = fields.Float(compute='_ct', store=\"True\")\n    shown = fields.Char(related='name')\n"
          "    property_x = fields.Char(company_dependent=True)\n    child_ids = fields.One2many('res.partner', 'name')\n"
          "    done_ids = fields.Many2many('res.partner')\n    state = fields.Char()\n    pickup = fields.Char()\n"
          "    def _make(self):\n        self.done_ids = self.search([])\n    def _drop(self):\n        self.child_ids = False\n"
          "    def _set_state(self):\n        self.state = 'x'\n    def _set_pickup(self):\n        self.pickup = 'p'\n"
          "    def write(self, vals):\n        if 'state' in vals:\n            for rec in self:\n"
          "                rec.pickup = False\n        return super().write(vals)\n")
    write(src, "addons/ax_mod/__manifest__.py", "{'name': 'ax_mod', 'depends': ['base']}")
    write(src, "addons/ax_other/__manifest__.py", "{'name': 'ax_other', 'depends': ['base']}")
    write(src, "addons/ax_other/models/p.py", "from odoo import models\nclass P(models.Model):\n    _inherit = 'res.partner'\n"
          "    def write(self, vals):\n        if 'pickup' in vals:\n            for rec in self:\n"
          "                rec.state = False\n        return super().write(vals)\n")
    subprocess.run(["git", "init", "-q", src])
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)
    py = os.path.join(src, "addons/ax_mod/models/m.py")

    def run(text, rule):
        write("/", py, text)
        verify_flow._MDEFS.clear()
        L = text.splitlines()
        return sorted(g[0] for g in vr.check_runtime(ix, py, L, set(range(1, len(L) + 1)), os.path.dirname(
            os.path.dirname(py)), {}) if g[2] == rule)

    head = "from odoo import api, fields, models\nclass M(models.{}):\n    _inherit = 'res.partner'\n"

    # constrains-unstored: a field NAMED related, store="True", an AbstractModel mixin; a related field fires
    cu = head + "    @api.constrains('{}')\n    def _c(self):\n        pass\n"
    assert run(cu.format("Model", "related"), "constrains-unstored") == []
    assert run(cu.format("Model", "total"), "constrains-unstored") == []
    assert run(cu.format("Model", "shown"), "constrains-unstored") == [4]
    assert run(cu.format("AbstractModel", "nope"), "constrains-unstored") == []
    assert run(cu.format("Model", "nope"), "constrains-unstored") == [4]
    print("ok: constrains-unstored")

    # company-dependent: the method reads the field's current value / env.company, or loops a with_company set
    cd = head + "    def f(self, partners):\n{}        for p in {}:\n            p.property_x = {}\n"
    m = head.format("Model")
    assert run(cd.format("Model", "", "partners", "1"), "company-dependent") == [6]
    assert run(cd.format("Model", "", "partners", "p.property_x + '1'"), "company-dependent") == []
    assert run(cd.format("Model", "", "partners", "self.env.company.name"), "company-dependent") == []
    assert run(cd.format("Model", "        partners = partners.with_company(1)\n", "partners", "1"),
               "company-dependent") == []
    assert m
    print("ok: company-dependent")

    # read-after-super: a parent that only SETS the field (a result) is read on purpose; one that clears it fires;
    # an onchange override is the field flow
    ras = head.format("Model") + "    def {0}(self):\n        super().{0}()\n        self._log(self.{1})\n    def _log(self, x):\n" \
        "        pass\n"
    assert run(ras.format("_make", "done_ids"), "read-after-super") == []
    assert run(ras.format("_drop", "child_ids"), "read-after-super") == [6]
    write(src, "addons/base/models/p.py", open(os.path.join(src, "addons/base/models/p.py")).read()
          + "    def _onchange_kids(self):\n        self.child_ids = False\n")
    assert run(ras.format("_onchange_kids", "child_ids"), "read-after-super") == []
    # a key of a dict the parent returns is no change of the record
    t = os.path.join(src, "t.py")
    write("/", t, "def g(self):\n    return {'tag_ids': [(5,)]}\ndef h(self):\n    self.write({'tag_ids': [(5,)]})\n")
    src_t = open(t).read().split("\n")
    assert not vr._changes_at(t, src_t, "tag_ids", 2) and vr._changes_at(t, src_t, "tag_ids", 4)
    print("ok: read-after-super")

    # reacting-write: the reaction ships in the module that writes the field (base writes state, base's write
    # resets pickup): quiet; a later call that sets pickup again: quiet
    rw = head.format("Model") + "    def go(self):\n        self._set_state()\n"
    assert vr.check_reacting_writes(ix, py, rw.splitlines(), {5}, ast.parse(rw)) == []
    # another module (ax_other) resets state when pickup is written: fires, unless a later call sets state again
    rw2 = rw.replace("_set_state()", "_set_pickup()")
    assert [g[2] for g in vr.check_reacting_writes(ix, py, rw2.splitlines(), {5}, ast.parse(rw2))] == ["reacting-write"]
    rw3 = rw2 + "        self._set_state()\n"
    assert vr.check_reacting_writes(ix, py, rw3.splitlines(), {5}, ast.parse(rw3)) == []
    print("ok: reacting-write")

    # update-drops: the update path's search (or its *domain* helper) filters on the field
    sr = write(src, "addons/base/models/rule.py", "def run(self):\n    mo = self.env['x'].search(self._get_domain())\n"
               "def _get_domain(self):\n    return [('reference_ids', 'in', [1])]\n")
    assert vr._searched_on(sr, 1, 2, "reference_ids") and not vr._searched_on(sr, 1, 2, "date_deadline")
    print("ok: update-drops")

# ── js-import-missing: a name used only in test.todo / test.skip bodies; a test file its manifest lists in no bundle ──
JS = 'import { gone } from "@x/y";\ntest.todo("a", () => {\n    gone(1);\n});\ntest("b", () => {\n    {}\n});\n'
sp = vr._skipped_test_spans(JS.replace("{}", "ok();"))
assert all(any(a <= u < b for a, b in sp) for u in [JS.index("gone(1)")])
assert not any(a <= JS.replace("{}", "gone(2);").index("gone(2)") < b for a, b in vr._skipped_test_spans(JS.replace("{}", "gone(2);")))
with tempfile.TemporaryDirectory() as d:
    write(d, "m/__manifest__.py", "{'name': 'm', 'assets': {'web.assets_tests': ['m/static/tests/tours/one.js']}}")
    one, two = write(d, "m/static/tests/tours/one.js", ""), write(d, "m/static/tests/tours/two.js", "")
    assert vr._listed_in_assets(one, os.path.join(d, "m")) and not vr._listed_in_assets(two, os.path.join(d, "m"))
print("ok: js-import-missing: skipped tests, unlisted test file")

# ── document-on-create: made only for records already confirmed (purchase_stock purchase_order_line.py) ──
DC = ("class C(models.Model):\n    _name = 'x.claim'\n    def create(self, vals_list):\n        recs = super().create(vals_list)\n"
      "        recs{}._quote()\n        return recs\n    def _quote(self):\n        self.so_id = self.env['sale.order'].create({{}})\n")
assert lines_of(vr.check_document_on_create, DC.format(".filtered(lambda r: r.state == 'purchase')")) == []
assert lines_of(vr.check_document_on_create, DC.format(".filtered(lambda r: r.state == 'draft')")) == [3]
print("ok: document-on-create: confirmed records only")

# ── portal-as-odoobot: only an ir.attachment made as the superuser (html_editor controllers main.py) ──
PO = ("class C:\n    @http.route('/x', auth='user')\n    def f(self):\n"
      "        return request.env['{}'].with_user(SUPERUSER_ID).create({{}})\n")
assert lines_of(vr.check_portal_as_odoobot, PO.format("ir.attachment")) == []
assert lines_of(vr.check_portal_as_odoobot, PO.format("helpdesk.ticket")) == [4]
print("ok: portal-as-odoobot: technical record")

# ── stable-removed-method: a test_* module is no released API ──
OLD = "class M(models.Model):\n    _name = 'x.y'\n    def gone(self):\n        pass\n"
NEW = "class M(models.Model):\n    _name = 'x.y'\n"
assert vr.check_stable_release(None, "/a/test_x/models/m.py", NEW.splitlines(), {1, 2}, ast.parse(NEW), "/a/test_x", OLD) == []
print("ok: stable-removed-method: test module")
