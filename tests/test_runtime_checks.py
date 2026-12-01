"""Run: python3 tests/test_runtime_checks.py
Checks the rules of verify_runtime.py: each fires on its bad form and stays quiet on the fixed one (fake Odoo 20
checkout).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import index, verify_flow, verify_runtime  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def rules(ix, path, text, rule):
    write("/", path, text)                       # the module's own field defs are read from disk
    verify_flow._MDEFS.clear()
    L = text.splitlines()
    return sorted(g[0] for g in verify_runtime.check_runtime(ix, path, L, set(range(1, len(L) + 1)), os.path.dirname(
        os.path.dirname(path)), {}) if g[2] == rule)


with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n    def write(self, vals):\n        pass\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/base/models/p.py", "from odoo import models, fields\nclass P(models.Model):\n    _name = 'res.partner'\n"
          "    name = fields.Char()\n    is_company = fields.Boolean()\n"
          "    company_type = fields.Selection([('a', 'A')], compute='_compute_ct')\n"
          "    ref_name = fields.Char(related='name', readonly=False)\n"
          "    total = fields.Float(compute='_compute_total', inverse='_inverse_total')\n"
          "    def drop_kids(self):\n        self.write({'child_ids': [(5, 0, 0)]})\n")
    write(src, "addons/sale/__manifest__.py", "{'name': 'sale', 'depends': ['base']}")
    write(src, "addons/sale/models/o.py", "from odoo import models, fields\nclass O(models.Model):\n    _name = 'sale.order'\n"
          "    name = fields.Char()\n    partner_id = fields.Many2one('res.partner')\n"
          "    project_ids = fields.Many2many('project.project', compute='_compute_projects')\n"
          "class Pr(models.Model):\n    _name = 'project.project'\n    name = fields.Char()\n")
    write(src, "addons/web/__manifest__.py", "{'name': 'web', 'depends': ['base']}")
    write(src, "addons/web/static/src/core/hooks.js", "export function useService() {}\nexport * from \"./more\";\n"
          "const a = 1;\nexport { a as aliasA };\n")
    write(src, "addons/web/static/src/core/more.js", "export class Foo {}\n")
    write(src, "addons/web/static/src/env/index.js", "export const makeEnv = () => 1;\n")
    write(src, "addons/ax_mod/__manifest__.py", "{'name': 'ax_mod', 'depends': ['sale', 'web']}")
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)
    py = os.path.join(src, "addons/ax_mod/models/m.py")
    head = "from odoo import api, fields, models\nclass M(models.Model):\n    _inherit = 'res.partner'\n"     # 1-3

    # constrains-unstored: a non-stored compute, a dotted name, no such field; quiet on stored,
    # an inverse, a related readonly=False
    for bad in ("company_type", "parent_id.name", "nope"):
        assert rules(ix, py, head + f"    @api.constrains('{bad}')\n    def _c(self):\n        pass\n",
                     "constrains-unstored") == [4], bad
    for good in ("name", "total", "ref_name"):
        assert rules(ix, py, head + f"    @api.constrains('{good}')\n    def _c(self):\n        pass\n",
                     "constrains-unstored") == [], good

    # depends-unsearchable: through sale.order.project_ids, non-stored, no search=; quiet on a stored
    # many2one, on the non-searchable field as the LAST step, and on a wizard
    line = ("from odoo import api, fields, models\nclass L(models.Model):\n    _name = 'x.line'\n"
            "    order_id = fields.Many2one('sale.order')\n    pname = fields.Char(compute='_cp', store=True)\n"
            "    @api.depends('{}')\n    def _cp(self):\n        pass\n")                                    # 6
    assert rules(ix, py, line.format("order_id.project_ids.name"), "depends-unsearchable") == [6]
    assert rules(ix, py, line.format("order_id.partner_id.name"), "depends-unsearchable") == []
    assert rules(ix, py, line.format("order_id.project_ids"), "depends-unsearchable") == []
    wiz = line.format("order_id.project_ids.name").replace("models.Model)", "models.TransientModel)")
    assert rules(ix, py, wiz, "depends-unsearchable") == []
    # the search-domain half of the ask is verify_flow.check_search_domains: it fires on a non-stored compute
    dom = head + "    def go(self):\n        return self.env['res.partner'].search([('company_type', '=', 'a')])\n"
    L = dom.splitlines()
    assert verify_flow.check_search_domains(ix, L, set(range(1, len(L) + 1)), os.path.dirname(os.path.dirname(py)), {})
    dom = dom.replace("company_type", "is_company")
    L = dom.splitlines()
    assert not verify_flow.check_search_domains(ix, L, set(range(1, len(L) + 1)), os.path.dirname(os.path.dirname(py)), {})

    # js-import-missing: a name the file does not export (upgrade_code's ActionManagerPlugin), a file that does not
    # exist; quiet on own, export * from, aliased and index.js exports, and on @odoo/owl
    js = os.path.join(src, "addons/ax_mod/static/src/a.js")
    bad = 'import { useService, ActionManagerPlugin } from "@web/core/hooks";\n'
    assert rules(ix, js, bad, "js-import-missing") == [1]
    assert rules(ix, js, 'import { x } from "@web/core/nope";\n', "js-import-missing") == [1]
    # the core file is named from the checkout, never relative to the folder the check runs in (it printed
    # ../../../../home/.../dropdown.js for a module kept outside the checkout)
    write("/", js, bad)
    _msgs = [g[3] for g in verify_runtime.check_runtime(ix, js, bad.splitlines(), {1}, os.path.dirname(os.path.dirname(js)), {})
             if g[2] == "js-import-missing"]
    assert _msgs and all("(addons/web/static/src/core/hooks.js)" in g or "../" not in g for g in _msgs), _msgs
    good = ('import { useService, Foo, aliasA as b } from "@web/core/hooks";\nimport { makeEnv } from "@web/env";\n'
            'import { Component } from "@odoo/owl";\n')
    assert rules(ix, js, good, "js-import-missing") == []

    # pg-name-long: report.<long module>.<template> (66 characters, Postgres keeps 63), an implicit many2many relation
    rep = "from odoo import models\nclass R(models.AbstractModel):\n    _name = '{}'\n"
    assert rules(ix, py, rep.format("report.customer_vendor_outstanding_report_ex.report_outstanding_ex"),
                 "pg-name-long") == [3]
    assert rules(ix, py, rep.format("report.customer_vendor_outstanding_report_ex.outstanding_pdf"), "pg-name-long") == []
    m2m = ("from odoo import fields, models\nclass T(models.Model):\n    _name = 'x.customer.outstanding.statement'\n"
           "    tag_ids = fields.Many2many('x.customer.outstanding.statement.tag'{})\n")
    assert rules(ix, py, m2m.format(""), "pg-name-long") == [4]
    assert rules(ix, py, m2m.format(", relation='x_outstanding_tag_rel'"), "pg-name-long") == []

    # sql-percent: a lone % with params, %s with no params, a lone % in SQL(); quiet on %%
    # with params, a lone % without params, %% in SQL()
    sql = "from odoo.tools import SQL\nclass S:\n    def go(self, n):\n        {}\n"
    for bad in ("self.env.cr.execute(\"SELECT id %% 12, name FROM t WHERE name LIKE 'a%' AND id = %s\", (n,))",
                "self.env.cr.execute('SELECT id FROM t WHERE id = %s')",
                "q = \"SELECT id FROM t WHERE name LIKE 'a%' AND id = %s\"\n        self._cr.execute(q, [n])",
                "self.env.cr.execute(SQL(\"SELECT id FROM t WHERE name LIKE 'a%'\"))"):
        assert rules(ix, py, sql.format(bad), "sql-percent"), bad
    for good in ("self.env.cr.execute(\"SELECT id %% 12 FROM t WHERE name LIKE 'a%%' AND id = %s\", (n,))",
                 "self.env.cr.execute(\"SELECT id FROM t WHERE name LIKE 'a%'\")",
                 "self.env.cr.execute(SQL(\"SELECT id FROM t WHERE name LIKE 'a%%' AND id = %s\", n))"):
        assert rules(ix, py, sql.format(good), "sql-percent") == [], good

    # write-recursion: the Dashboard owner reset, an unconditional write of a derived recordset after super()
    rec = ("class D(models.Model):\n    _name = 'dashboard.dashboard'\n    def write(self, vals):\n"
           "        res = super().write(vals)\n        moved = self.filtered(lambda d: d.user_id)\n"
           "        {}\n        return res\n")                                                          # 6
    assert rules(ix, py, rec.format("moved.sudo().write({'shared': False})"), "write-recursion") == [6]
    assert rules(ix, py, rec.format("if moved and 'user_id' in vals:\n            moved.sudo().write({'shared': False})"),
                 "write-recursion") == []
    assert rules(ix, py, rec.format("moved.with_context(skip_reset=True).write({'shared': False})"),
                 "write-recursion") == []
    assert rules(ix, py, rec.format("self.partner_id.write({'shared': False})"), "write-recursion") == []

    # upload-unchecked: any upload stored as a photo; testing the mimetype is quiet
    up = ("class C(http.Controller):\n    @http.route('/my/claim', auth='user')\n    def claim(self, **kw):\n"
          "        for f in request.httprequest.files.getlist('photos'):\n"                              # 4
          "            {}\n"
          "            request.env['ir.attachment'].sudo().create({{'name': f.filename, 'raw': f.read()}})\n")
    assert rules(ix, py, up.format("pass"), "upload-unchecked") == [4]
    assert rules(ix, py, up.format("if not (f.mimetype or '').startswith('image/'): continue"), "upload-unchecked") == []

    # prompt-undated: a prompt with no date, so 'tomorrow at 10' is never booked
    pr = ("class V(models.Model):\n    _name = 'voice.call'\n    def _now_text(self):\n        return {}\n"
          "    def _turn(self):\n        msgs = [{{'role': 'system', 'content': 'Lead ' + {}}}]\n"            # 6
          "        self.env['calendar.event'].create({{}})\n"
          "    def _tools(self):\n        return 'days from today'\n")
    assert rules(ix, py, pr.format("'x'", "self.name"), "prompt-undated") == [6]
    assert rules(ix, py, pr.format("str(fields.Datetime.now())", "self._now_text()"), "prompt-undated") == []
    assert rules(ix, py, pr.format("'x'", "self.name").replace("calendar.event", "mail.activity"), "prompt-undated") == []

    # paid-share-gross: credit-note offsets skipped, share still divided by the full total
    ps = ("class M(models.Model):\n    _inherit = 'account.move'\n    def _ratio(self):\n"
          "        total = abs(self.amount_total_signed){}\n        paid = 0.0\n"
          "        for p in self.line_ids.matched_debit_ids:\n"
          "            if p.credit_move_id.move_id.move_type in ('out_refund', 'in_refund'):\n                continue\n"
          "            paid += p.amount\n        return paid / total\n")
    assert rules(ix, py, ps.format(""), "paid-share-gross") == [4]
    assert rules(ix, py, ps.format(" + sum(self.reversal_move_ids.mapped('amount_total_signed'))"), "paid-share-gross") == []
    assert rules(ix, py, ps.format("").replace("if p.credit_move_id.move_id.move_type in ('out_refund', 'in_refund'):\n"
                                               "                continue\n", ""), "paid-share-gross") == []

    # waiting-difference: a negative waiting amount (-109.50)
    wd = "class U(models.Model):\n    _inherit = 'res.users'\n    def _c(self):\n        self.waiting_month = {}\n"
    assert rules(ix, py, wd.format("earned - paid"), "waiting-difference") == [4]
    assert rules(ix, py, wd.format("max(earned - paid, 0.0)"), "waiting-difference") == []
    assert rules(ix, py, wd.format("sum(open_lines.mapped('commission'))"), "waiting-difference") == []
    # two totals of the same lines: full - paid of them is what is still open
    same = ("class U(models.Model):\n    _inherit = 'res.users'\n    def _c(self):\n"
            "        full = sum(lines.mapped('commission_full'))\n        paid = sum(lines.mapped('commission_earned'))\n"
            "        self.waiting_month = full - paid\n")
    assert rules(ix, py, same, "waiting-difference") == []
    assert rules(ix, py, same.replace("sum(lines.mapped('commission_earned'))", "sum(payouts.mapped('amount'))"),
                 "waiting-difference") == [6]

    # document-on-create: a quotation made at submit, left behind on reject
    dc = ("class C(models.Model):\n    _name = 'x.claim'\n    @api.model_create_multi\n    def create(self, vals_list):\n"
          "        recs = super().create(vals_list)\n        recs._quote()\n        return recs\n"
          "    def _quote(self):\n        self.so_id = self.env['sale.order'].create({{}})\n"
          "    def action_reject(self):\n        self.state = 'rejected'{}\n")
    assert rules(ix, py, dc.format(""), "document-on-create") == [4]
    assert rules(ix, py, dc.format("\n        self.so_id._action_cancel()"), "document-on-create") == []

    # portal-as-odoobot
    po = ("class P(http.Controller):\n    @http.route('/my/claim/new', auth='{}', website=True)\n    def new(self, **kw):\n"
          "        env = request.env(user=request.env.ref('base.user_root'), su=True)\n"
          "        env['x.claim'].create({{'name': kw['name']}})\n")
    assert rules(ix, py, po.format("user"), "portal-as-odoobot") == [4]
    assert rules(ix, py, po.format("public"), "portal-as-odoobot") == []
    assert rules(ix, py, po.format("user").replace("request.env(user=request.env.ref('base.user_root'), su=True)",
                                                   "request.env['x.claim'].sudo().env"), "portal-as-odoobot") == []

    # meeting-twice: 2 activities per callback
    mt = ("class V(models.Model):\n    _name = 'v.call'\n    def _book(self, lead, when):\n"
          "        self.env['calendar.event'].create({{'res_id': lead.id, 'start': when}})\n{}")
    assert rules(ix, py, mt.format("        lead.activity_schedule('mail.mail_activity_data_call')\n"), "meeting-twice") == [3]
    assert rules(ix, py, mt.format(""), "meeting-twice") == []
    ap = ("class V(models.Model):\n    _name = 'v.call'\n    def _book(self, lead, when):\n        if when:\n"
          "            self.env['calendar.event'].create({'res_id': lead.id})\n        else:\n"
          "            lead.activity_schedule('mail.mail_activity_data_call')\n")
    assert rules(ix, py, ap, "meeting-twice") == []
    # the activity only when no meeting is linked, with the meeting and the activity in helpers (a build's exact code)
    guard = ("class V(models.Model):\n    _name = 'v.call'\n    def _apply(self, lead, meeting):\n"
             "        if meeting and not self.meeting_event_id:\n            self._book_meeting(lead, meeting)\n"
             "        if not self.meeting_event_id:\n            self._follow_up(lead)\n"
             "    def _book_meeting(self, lead, meeting):\n"
             "        self.meeting_event_id = self.env['calendar.event'].create({'res_id': lead.id})\n"
             "    def _follow_up(self, lead):\n        lead.activity_schedule('mail.mail_activity_data_call')\n")
    assert rules(ix, py, guard, "meeting-twice") == [], rules(ix, py, guard, "meeting-twice")
    unguarded = guard.replace("        if not self.meeting_event_id:\n            self._follow_up(lead)\n", "        self._follow_up(lead)\n")
    assert rules(ix, py, unguarded, "meeting-twice") == [3], rules(ix, py, unguarded, "meeting-twice")

    # new-migration: a migrations/ script in a new module is dead code
    with tempfile.TemporaryDirectory() as md:
        mp = os.path.join(md, "migrations", "20.0.1.0", "post-migrate.py")
        write("/", mp, "def migrate(cr, version):\n    pass\n")
        got = [g for g in verify_runtime.check_runtime(ix, mp, ["def migrate(cr, version):", "    pass"], {1, 2}, md, {}) if g[2] == "new-migration"]
        assert [g[0] for g in got] == [1], got

    # repair-warranty: covered repairs billed
    rw = ("class C(models.Model):\n    _name = 'x.warranty.claim'\n    def action_repair(self):\n"
          "        self.env['repair.order'].create({{'product_id': 1{}}})\n")
    assert rules(ix, py, rw.format(""), "repair-warranty") == [4]
    assert rules(ix, py, rw.format(", 'under_warranty': self.covered"), "repair-warranty") == []

    # return-source
    rs = ("class C(models.Model):\n    _name = 'x.claim'\n    def back(self, in_type):\n"
          "        self.env['stock.picking'].create({{'picking_type_id': in_type.id, 'partner_id': 1{}}})\n")
    assert rules(ix, py, rs.format(""), "return-source") == [4]
    assert rules(ix, py, rs.format(", 'location_id': 9"), "return-source") == []

    # the activity in a helper the step calls; and a step that reuses calendar's Meeting activity
    hp = ("class V(models.Model):\n    _name = 'v.call'\n    def _book(self, lead):\n        e = self._event(lead)\n"
          "        self._act(lead)\n    def _event(self, lead):\n        return self.env['calendar.event'].create({'res_id': lead.id})\n"
          "    def _act(self, lead):\n        lead.activity_schedule('mail.mail_activity_data_meeting')\n")
    assert rules(ix, py, hp, "meeting-twice") == [3]
    assert rules(ix, py, hp.replace("        self._act(lead)\n", "        lead.activity_ids.filtered(lambda a: a.calendar_event_id == e)\n"), "meeting-twice") == []

    # read-after-super: the base clears child_ids, the override reads them after super()
    ras = ("class C(models.Model):\n    _inherit = 'res.partner'\n    def drop_kids(self):\n{}"
           "        res = super().drop_kids()\n{}        return res\n")
    assert rules(ix, py, ras.format("", "        self._log(self.child_ids)\n"), "read-after-super") == [5]
    assert rules(ix, py, ras.format("", "        self._get('child_ids')\n"), "read-after-super") == [5]
    assert rules(ix, py, ras.format("        kids = self.child_ids\n", "        self._log(kids)\n"), "read-after-super") == []
    # its message names the base's file from the checkout, never ../../ from the folder the check runs in
    _t = ras.format("", "        self._log(self.child_ids)\n")
    write("/", py, _t)
    verify_flow._MDEFS.clear()
    _cwd = os.getcwd()
    os.chdir(HERE)
    try:
        _msgs = [g[3] for g in verify_runtime.check_runtime(ix, py, _t.splitlines(), set(range(1, 7)),
                                                            os.path.dirname(os.path.dirname(py)), {}) if g[2] == "read-after-super"]
    finally:
        os.chdir(_cwd)
    assert len(_msgs) == 1 and "(addons/base/" in _msgs[0] and "../" not in _msgs[0], _msgs

# a company_dependent write split over lines counts when its CHANGED line is not the first; the same
# write elsewhere in the file (not in the diff) is listed too; with_company is quiet
import ast as _ast  # noqa: E402


class _Ix:
    def q(self, *a):
        return [(1,)]


CD = ["def f(self):", "    for line in self:", "        line.product_id.with_context(", "            a=1,",
      "        ).sudo().qty_available -= 1", "    for line in self:", "        line.product_id.sudo().qty_available += 1"]
got = [(g[0], g[3][:13]) for g in verify_runtime.check_company_dependent_loop(_Ix(), CD, {4}, _ast.parse("\n".join(CD)))]
assert got == [(3, "qty_available"), (7, "the same writ")], got
CD2 = [ln.replace(".sudo()", ".sudo().with_company(line.company_id)") for ln in CD]
assert verify_runtime.check_company_dependent_loop(_Ix(), CD2, {4}, _ast.parse("\n".join(CD2))) == []

# one file under two +++ headers on a READ-ONLY tree is patched (copy once, without the mode)
from odoo_agent import check_patch  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    f = write(d, "m/a.py", "x = 1\ny = 2\nz = 3\n")
    os.chmod(f, 0o444)
    diff = write(d, "ans.md", "```diff\n--- a/m/a.py\n+++ b/m/a.py\n@@ -1,1 +1,1 @@\n-x = 1\n+x = 9\n"
                 "--- a/m/a.py\n+++ b/m/a.py\n@@ -3,1 +3,1 @@\n-z = 3\n+z = 7\n```\n")
    vfs, added, problems = check_patch.patched(diff, d)[:3]
    assert vfs[f][:3] == ["x = 9", "y = 2", "z = 7"] and added[f] == {1, 3}, (vfs, added, problems)

    # lines that only apply with fuzz, a hunk with context on one side only,
    # and a bare blank line inside added code
    g = write(d, "m/b.py", "".join(f"    v{i} = {i}\n" for i in range(1, 21)))
    def probs(body):
        return check_patch.patched(write(d, "b.md", "```diff\n--- a/m/b.py\n+++ b/m/b.py\n" + body + "```\n"), d)[2]
    assert probs("@@ -5,5 +5,5 @@\n     v5 = 5\n     v6 = 6\n-    v7 = 7\n+    v7 = 70\n     v8 = 8\n     v9 = 9\n") == []
    got = probs("@@ -5,5 +5,5 @@\n         v5 = 5\n     v6 = 6\n-    v7 = 7\n+    v7 = 70\n     v8 = 8\n     v9 = 9\n")
    assert any("different indentation" in x for x in got), got
    got = probs("@@ -2,7 +2,9 @@\n     v2 = 2\n     v3 = 3\n     v4 = 4\n     v5 = 5\n     v6 = 6\n     v7 = 7\n     v8 = 8\n+    w = 1\n+    x = 2\n")
    assert any("7 unchanged lines before" in x for x in got), got
    # a bare blank line inside added code: the code is checked as meant, and the counts are said (git apply rejects
    # it as written: corrupt patch)
    got = probs("@@ -5,4 +5,7 @@\n     v5 = 5\n     v6 = 6\n+    a = 1\n\n+    b = 2\n     v7 = 7\n     v8 = 8\n")
    assert [x for x in got if "line counts" not in x] == [] and any("line counts" in x for x in got), got

# maybe-unbound: set in one branch, read where the other branch goes; quiet with if/else or a default
_mu = ["def f(self, a):", "    if a:", "        v = 1", "    else:", "        pass", "    return v"]
assert [g[2] for g in verify_runtime.check_maybe_unbound(_mu, set(range(1, 7)), _ast.parse("\n".join(_mu)))] == ["maybe-unbound"]
_mu2 = _mu[:4] + ["        v = 2", "    return v"]
assert verify_runtime.check_maybe_unbound(_mu2, set(range(1, 7)), _ast.parse("\n".join(_mu2))) == []
_mu3 = ["def f(self, a):", "    v = 0", "    if a:", "        v = 1", "    return v"]
assert verify_runtime.check_maybe_unbound(_mu3, set(range(1, 6)), _ast.parse("\n".join(_mu3))) == []
# core shapes (stock_move.py / stock_orderpoint.py / stock_picking.py 20): read under the same condition it was set
# under, and `x |= ...` on a parameter of a nested def. The opposite branch still fires
_mu4 = ["def f(self, a):", "    if not a:", "        q = 1", "    for x in self:", "        if a:", "            pass",
        "        else:", "            print(q)", "    if not a:", "        print(q)", "    def g(seen):", "        if self:",
        "            seen |= self", "        return seen", "    return g"]
assert verify_runtime.check_maybe_unbound(_mu4, set(range(1, 16)), _ast.parse("\n".join(_mu4))) == []
_mu6 = ["def f(self, a):", "    if not (q := a.x):", "        return", "    return q"]       # website_sale sale_order.py 20
assert verify_runtime.check_maybe_unbound(_mu6, set(range(1, 5)), _ast.parse("\n".join(_mu6))) == []
_mu5 = ["def f(self, a):", "    if not a:", "        q = 1", "    if a:", "        print(q)"]
assert [g[2] for g in verify_runtime.check_maybe_unbound(_mu5, set(range(1, 6)), _ast.parse("\n".join(_mu5)))] == ["maybe-unbound"]

print("ok: runtime checks")

# a method of ONE model called on a key of a helper's dict; a _name guard,
# a loop over the model's own records, and a method two models have are quiet
with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/base/models/a.py", "from odoo import models, fields\nclass A(models.Model):\n    _name = 'a.doc'\n"
          "    line_ids = fields.One2many('b.doc', 'a_id')\n    def _only_a(self):\n        pass\n    def _both(self):\n        pass\n"
          "    def get(self):\n        pass\n"
          "class B(models.Model):\n    _name = 'b.doc'\n    a_id = fields.Many2one('a.doc')\n    def _both(self):\n        pass\n")
    write(src, "addons/ax_mod/__manifest__.py", "{'name': 'ax_mod', 'depends': ['base']}")
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)
    py = os.path.join(src, "addons/ax_mod/models/m.py")
    head = "from odoo import models\nclass M(models.Model):\n    _inherit = 'b.doc'\n    def f(self):\n"     # 1-4
    bad = "        docs = self._get_docs()\n        for (doc, user), val in docs.items():\n            doc._only_a(val)\n"
    assert rules(ix, py, head + bad, "single-model-method") == [7]
    assert rules(ix, py, head + "        for doc in self._get_docs():\n            doc._only_a()\n", "single-model-method") == [6]
    good = bad.replace("            doc._only_a", "            if doc._name == 'a.doc':\n                doc._only_a")
    assert rules(ix, py, head + good, "single-model-method") == []
    assert rules(ix, py, head + bad.replace("_only_a", "_both"), "single-model-method") == []
    # core shapes (stock_move.py / stock_warehouse.py 20): a dict this method groups itself, and dict.get on a helper's values
    own = "        docs = self.line_ids.grouped('a_id')\n        for doc, lines in docs.items():\n            doc._only_a(lines)\n"
    assert rules(ix, py, head + own, "single-model-method") == []
    assert rules(ix, py, head + "        for doc in self._get_docs().values():\n            doc.get('x')\n", "single-model-method") == []
    assert rules(ix, py, head + "        for doc in self.a_id._get_lines():\n            doc.a_id._only_a()\n",
                 "single-model-method") == []
print("ok: single-model-method")

# `not x.F or x.F == y.F` lets one exact value through; a constant
# (`== '/'`) and an unrelated comparison are quiet
EQ = ["def f(self):", "    if self.a and (not self.d or self.d == self.line_id.d):", "        pass"]
assert [g[0] for g in verify_runtime.check_equality_special_case(EQ, {2}, _ast.parse("\n".join(EQ)))] == [2]
for ok in ("not self.d or self.d == '/'", "not self.d or self.e == self.line_id.d", "not self.d",
           "not s.product_id or s.product_id == product"):           # a line for all variants or for this one
    EQ2 = [EQ[0], f"    if self.a and ({ok}):", EQ[2]]
    assert verify_runtime.check_equality_special_case(EQ2, {2}, _ast.parse("\n".join(EQ2))) == [], ok
EQ3 = [EQ[0], "    if not s.product_id or s.product_id == self.line_id.product_id:", EQ[2]]
assert verify_runtime.check_equality_special_case(EQ3, {2}, _ast.parse("\n".join(EQ3))), "same field both sides"
print("ok: equality-special-case")

# conditional-super, bypasses-core-setter, stable-* (Odoo's way of fixing a
# released module); each fires on the narrow form and stays quiet on the hook / setter / compatible form
with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    BASE = ("from odoo import models, fields\nclass A(models.Model):\n    _name = 'a.doc'\n"
            "    line_ids = fields.One2many('b.doc', 'a_id')\n    def _merge_hook(self, rfqs):\n        pass\n"
            "    def _set_kind(self, amount):\n        self._remove_kind()\n        self._make_kind(amount)\n"
            "    def _make_kind(self, amount):\n"
            "        return self.env['b.doc'].create({'a_id': self.id, 'is_k': True, 'price': amount})\n"
            "    def _remove_kind(self):\n        pass\n    def f1(self):\n        self._set_kind(1)\n"
            "    def f2(self):\n        self._set_kind(2)\n"
            "class B(models.Model):\n    _name = 'b.doc'\n    a_id = fields.Many2one('a.doc')\n    is_k = fields.Boolean()\n"
            "    price = fields.Float()\n")
    base_py = write(src, "addons/base/models/a.py", BASE)
    write(src, "addons/mod_alt/__manifest__.py", "{'name': 'mod_alt', 'depends': ['base']}")
    write(src, "addons/mod_alt/models/a.py", "from odoo import models\nclass A(models.Model):\n    _inherit = 'a.doc'\n"
          "    def _merge_hook(self, rfqs):\n        if self.line_ids:\n            super()._merge_hook(rfqs)\n"
          "    def _set_kind(self, amount):\n        return super()._set_kind(amount)\n")
    write(src, "addons/ax_mod/__manifest__.py", "{'name': 'ax_mod', 'depends': ['base']}")
    write(src, "addons/y_mod/__manifest__.py", "{'name': 'y_mod', 'depends': ['mod_alt']}")
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)

    def ow(fn, mod, body, *extra):
        L = ("from odoo import models\nclass M(models.Model):\n    _inherit = 'a.doc'\n" + body).splitlines()
        path = os.path.join(src, f"addons/{mod}/models/m.py")
        return [g[0] for g in fn(ix, path, L, set(range(4, len(L) + 1)), _ast.parse("\n".join(L)), *extra)]

    over = "    def _merge_hook(self, rfqs):\n        super()._merge_hook(rfqs)\n        self.line_ids.a_id = self\n"
    assert ow(verify_runtime.check_conditional_super, "ax_mod", over, os.path.join(src, "addons/ax_mod")) == [4]
    assert ow(verify_runtime.check_conditional_super, "y_mod", over, os.path.join(src, "addons/y_mod")) == []
    assert ow(verify_runtime.check_conditional_super, "ax_mod", over.replace("_merge_hook", "_merge_post"),
              os.path.join(src, "addons/ax_mod")) == []
    S = lambda body: verify_runtime._super_only_when(_ast.parse(body).body[0].body, "m", body)
    assert S("def m(self):\n    if self.a:\n        super().m()\n") == "self.a"
    assert S("def m(self):\n    if not self:\n        return\n    return super().m()\n") == "self"
    assert S("def m(self):\n    if self.a:\n        return super().m(1)\n    return super().m()\n") is None
    assert S("def m(self):\n    if self.a:\n        return 1\n    else:\n        return super().m()\n") == "not (self.a)"
    # core shape (stock res_config_settings.py 20): `if c: raise` before super stops every override, it skips nothing
    assert S("def m(self):\n    if self.a:\n        raise UserError('x')\n    super().m()\n") is None
    # core shapes (repair stock_move.py, payment_xendit 20): the other module skips super() only for its own records
    # (a field only it defines) or its own value ('xendit'); a condition on anything else still warns
    stub = type("Ix", (), {"q": lambda self, sql, args: [("repair",)] if args == ("repair_id",) else [("stock",)]})()
    oc = verify_runtime._own_case
    assert oc(stub, "repair", "mrp", {"stock"}, "not (self.repair_id)")
    assert oc(stub, "payment_xendit", "website_sale", {"payment"}, 'self.provider_code != "xendit"')
    assert not oc(stub, "purchase_stock", "mrp", {"stock", "purchase"}, "not (self.product_id and order)")

    sb = verify_runtime.check_bypasses_setter
    assert ow(sb, "ax_mod", "    def g(self):\n        self.line_ids.filtered('is_k').price = 5\n") == [5]
    assert ow(sb, "ax_mod", "    def g(self):\n        line = self.line_ids.filtered(lambda l: l.is_k)\n"
              "        line.write({'price': 5})\n") == [6]
    assert ow(sb, "ax_mod", "    def g(self):\n        if self.line_ids.filtered('is_k').price != 5:\n"
              "            self._set_kind(5)\n") == []
    assert ow(sb, "ax_mod", "    def g(self):\n        self.line_ids.price = 5\n") == []

    def st(new):
        L = new.splitlines()
        added = {i + 1 for i, ln in enumerate(L) if ln not in BASE.splitlines()}
        return sorted(g[2] for g in verify_runtime.check_stable_release(ix, base_py, L, added, _ast.parse(new),
                                                                     os.path.join(src, "addons/base"), BASE))
    assert st(BASE.replace("def _merge_hook(", "def _merge_hook2(")) == ["stable-removed-method"]
    assert st(BASE.replace("(self, rfqs):", "(self, rfqs, extra):")) == ["stable-signature"]
    assert st(BASE.replace("(self, rfqs):", "(self, rfqs, extra=None):")) == []
    assert st(BASE.replace("    price = fields.Float()\n", "    price = fields.Float()\n    x = fields.Char()\n")) \
        == ["stable-new-field"]
    assert st(BASE.replace("    price = fields.Float()\n", "    price = fields.Float()\n    x = fields.Char("
                           "compute='_c')\n    def _hook2(self):\n        pass\n")) == []
    ALT = open(os.path.join(src, "addons/mod_alt/models/a.py")).read()        # dropping an override is not a removal
    ALT2 = ALT.replace("    def _set_kind(self, amount):\n        return super()._set_kind(amount)\n", "")
    assert ALT2 != ALT and verify_runtime.check_stable_release(ix, os.path.join(src, "addons/mod_alt/models/a.py"),
        ALT2.splitlines(), set(), _ast.parse(ALT2), os.path.join(src, "addons/mod_alt"), ALT) == []
print("ok: conditional-super, bypasses-core-setter, stable-*")

# hook-in-base (an override captures F before super() because the base clears
# it) and update-drops (the diff sets X.F; an update path of an existing X drops the values its create path passes)
with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/base/models/a.py", "from odoo import models, fields\nclass A(models.Model):\n    _name = 'a.doc'\n"
          "    orig_ids = fields.Many2many('a.doc')\n    deadline = fields.Date()\n    qty = fields.Float()\n"
          "    def _cancel(self):\n        self.write({'orig_ids': [(5, 0, 0)]})\n")
    RULE = ("from odoo import models\nclass R(models.Model):\n    _name = 'r.rule'\n    def _run(self, procs):\n"
            "        for proc in procs:\n            doc = self.env['a.doc'].search([], limit=1)\n"
            "            if not doc:\n                self.env['a.doc'].create(self._prepare_vals(*proc))\n"
            "            else:\n                doc.qty = doc.qty + proc.qty\n"
            "    def _prepare_vals(self, qty, values):\n"
            "        return {'deadline': values.get('deadline'), 'orig_ids': values.get('orig_ids'), 'qty': qty}\n")
    rule_py = write(src, "addons/base/models/rule.py", RULE)
    write(src, "addons/ax_mod/__manifest__.py", "{'name': 'ax_mod', 'depends': ['base']}")
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)
    xdir = os.path.join(src, "addons/ax_mod")

    def ow2(fn, body, *extra):
        L = ("from odoo import models\nclass M(models.Model):\n    _inherit = 'a.doc'\n" + body).splitlines()
        return [g[0] for g in fn(ix, os.path.join(xdir, "models/m.py"), L, set(range(4, len(L) + 1)),
                                 _ast.parse("\n".join(L)), *extra)]

    cap = "    def _cancel(self):\n        docs = self.orig_ids\n        res = super()._cancel()\n        return res\n"
    assert ow2(verify_runtime.check_hook_in_base, cap, xdir) == [5]
    assert ow2(verify_runtime.check_hook_in_base, cap.replace("orig_ids", "line_ids"), xdir) == []
    assert ow2(verify_runtime.check_hook_in_base, "    def _cancel(self):\n        res = super()._cancel()\n"
               "        docs = self.orig_ids\n        return res\n", xdir) == []
    dl = "    def _compute_deadline(self):\n        for doc in self:\n            doc.deadline = 1\n"
    assert ow2(verify_runtime.check_update_drops, dl, {}) == [6]
    assert ow2(verify_runtime.check_update_drops, dl.replace("doc.deadline", "doc.qty"), {}) == []
    fixed = RULE.replace("doc.qty = doc.qty + proc.qty", "doc.write({'qty': doc.qty + proc.qty, "
                         "'deadline': proc.values['deadline'], 'orig_ids': proc.values['orig_ids']})")
    assert ow2(verify_runtime.check_update_drops, dl, {rule_py: fixed.split("\n")}) == []
print("ok: hook-in-base, update-drops")

# api on write / create: the receiver's model follows its field chain (`so.order_line.write` writes sale.order.line);
# only the root name was read, so enterprise 20 tests got 'sale.order has no field price_unit'
with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/sale/__manifest__.py", "{'name': 'sale', 'depends': ['base']}")
    write(src, "addons/sale/models/sale.py", (
        "from odoo import fields, models\nclass S(models.Model):\n    _name = 'sale.order'\n"
        "    name = fields.Char()\n    order_line = fields.One2many('sale.order.line', 'order_id')\n"
        "class L(models.Model):\n    _name = 'sale.order.line'\n    price_unit = fields.Float()\n"
        "    order_id = fields.Many2one('sale.order')\n    vec = Vector(size=3)\n"))
    # a create that passes another model's values on (account.asset -> account.asset.variant): its keys are valid
    write(src, "addons/sale/models/asset.py", (
        "from odoo import api, fields, models\nclass A(models.Model):\n    _name = 'x.asset'\n    name = fields.Char()\n"
        "    @api.model_create_multi\n    def create(self, vals_list):\n        for vals in vals_list:\n"
        "            keep = self.env['x.variant']._fields\n            moved = {k: vals[k] for k in vals if k in keep}\n"
        "        return super().create(vals_list)\n"
        "class V(models.Model):\n    _name = 'x.variant'\n    account_id = fields.Many2one('x.asset')\n"))
    ix = index.Index(src, [os.path.join(src, "addons")], quiet=True)

    def api(body):
        L = ["class T:", "    def test(self):", "        so = self.env['sale.order'].browse(1)"] + body
        return [g[3][:60] for g in verify_flow.check_create_keys(ix, L, set(range(1, len(L) + 1))) if g[2] == "api"]
    assert api(["        so.order_line.write({'price_unit': 0})"]) == []
    assert api(["        so.sudo().order_line[0].write({'price_unit': 0})"]) == []
    assert api(["        so.write({'price_unit': 0})"]) and "sale.order has no field 'price_unit'" in api(["        so.write({'price_unit': 0})"])[0]
    assert "sale.order.line has no field 'nope'" in api(["        so.order_line.write({'nope': 1})"])[0]
    assert api(["        so.unknown_rel.write({'nope': 1})"]) == []                     # unknown on the way: no guess
    assert api(["        self.env['x.asset'].create({'name': 'A', 'account_id': 1})"]) == []   # routed to x.variant
    # a variable keeps env['x']'s model only through methods that return it (sudo, search, browse ...): viewref() /
    # ref() return other records (website.py 988, l10n_hu_edi res_company.py 73)
    assert api(["        v = self.env['sale.order'].viewref('x.view')", "        v.write({'arch_db': 1})"]) == []
    assert api(["        v = self.env['sale.order'].sudo().search([])", "        v.write({'nope': 1})"]), "still typed"
    assert api(["        self.env['x.asset'].create({'name': 'A', 'nope': 1})"]), "a key of neither model still fires"
    # a read on a name bound twice (for line in self.order_line ... for line in lines of dicts: enterprise 20
    # account_report.py 2994 line.columns) is not typed by the first binding
    def reads(body):
        L = ["from odoo import models", "class S(models.Model):", "    _inherit = 'sale.order'", "    def go(self, lines):"] + body
        return [g[3][:50] for g in verify_flow.check_field_reads(ix, L, set(range(1, len(L) + 1)), os.path.join(src, "addons", "x"), {})
                if g[2] == "api"]
    assert reads(["        for line in self.order_line:", "            line.nope"]), "a real missing field still fires"
    assert reads(["        for line in self.order_line:", "            line.price_unit",
                  "        for line in lines:", "            line.columns"]) == []
    # lambda parameters over env['x'] receivers: env['x'].search(..) / .browse(..) / .sudo() and names bound to them
    for body in (["        self.env['sale.order.line'].search([]).filtered(lambda l: l.nope)"],
                 ["        recs = self.env['sale.order.line'].search([('order_id', 'in', self.ids)])",
                  "        recs.mapped(lambda l: l.nope)"],
                 ["        self.env['sale.order.line'].browse(1).sorted(key=lambda l: l.nope)"],
                 ["        self.env['sale.order.line'].sudo().with_context(a=1).search([\n            ('id', '>', 0),\n"
                  "        ]).filtered(lambda l: l.nope)"],
                 ["        self.env['sale.order.line'].nope"]):
        L = "\n".join(body).split("\n")
        assert any("sale.order.line has no field 'nope'" in r for r in reads(L)), (body, reads(L))
    assert reads(["        self.env['sale.order.line'].search([]).filtered(lambda l: l.price_unit and l.order_id.name)",
                  "        self.env['sale.order.line'].browse(1).mapped(lambda l: l.order_id)",
                  "        self.env['sale.order'].search([]).filtered(lambda l: l.name)"]) == []
    # quiet shapes of core 19 that env['x'] typing reached: a string subscript reads a field (hr_maintenance
    # equipment.py), `a and b` is b, a comprehension or a parameter rebinds the name, a field of a custom Field class
    R = "        recs = self.env['sale.order.line'].browse(1)"
    assert reads([R, "        so = self.env['sale.order.line'].browse(1)['order_id']", "        so.order_line"]) == []
    assert reads([R, "        c = recs and recs.order_id", "        c.order_line"]) == []
    assert reads([R, "        for f in ('order_id',):", "            v = recs.sudo()[f]", "            v.order_line"]) == []
    assert reads([R, "        v = recs.sudo()[:1]", "        v.nope"]), "a slice keeps the model"
    assert reads([R, "        c = recs", "        any(c.nope for c in self._conds())"]) == []
    assert reads(["        lines.nope", R.replace("recs", "lines")]) == []     # `lines` is a parameter of go()
    # the module's own field names do not stop the walk on another model (its partner_id on a new model hid
    # crm.lead's self.partner_id.mobile, gone from res.partner in 19), and a relational field given only by related=
    # has that chain's model
    write(src, "addons/x/__manifest__.py", "{'name': 'x', 'depends': ['sale']}")
    write(src, "addons/x/models/c.py", "from odoo import models, fields\nclass C(models.Model):\n    _name = 'x.call'\n"
          "    order_id = fields.Many2one('sale.order')\n    line_ids = fields.One2many(related='order_id.order_line')\n")
    assert any("sale.order has no field 'nope'" in r for r in reads(["        self.order_line.order_id.nope"])), \
        reads(["        self.order_line.order_id.nope"])
    ix2 = index.Index(src, [os.path.join(src, "addons")], quiet=True, rebuild=True)   # x was written after the index
    from odoo_agent.types import Types
    assert Types(ix2).comodel("x.call", "line_ids") == "sale.order.line"
    assert reads([R, "        recs.filtered(lambda l: not l.vec)"]) == []
    # self is not the record: a class defined inside the method (stock_quant.py PriorityQueue), a block run only for
    # another model (website_hr_recruitment's mixin: if self._name == 'hr.job'), a branch the method's context skips
    assert reads(["        class Q:", "            def __init__(self):", "                self.items = []",
                  "            def push(self, x):", "                self.items.append(x)", "        self.nope"]) == \
        ["sale.order has no field 'nope' in this Odoo versio"], "the method's own self still counts"
    assert reads(["        if self._name == 'hr.job' and not self.name:", "            self.company_nope"]) == []
    assert reads(["        self = self.with_context(skip_x=True)", "        if not self.env.context.get('skip_x'):",
                  "            self.nope"]) == []
print("ok: write receiver chain")
