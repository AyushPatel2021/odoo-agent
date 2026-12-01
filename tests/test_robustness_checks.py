"""Run: python3 tests/test_robustness_checks.py
Checks the rules of verify_robustness.py: each fires on its bad form and stays quiet on the fixed one.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ.pop("CLAUDE_CODE_SESSION_ID", None)   # the session running the tests must not lend its project folder
from odoo_agent import verify_module, verify_robustness  # noqa: E402

verify_module.is_new_module = lambda m: True


def run(moddir, rel, text):
    path = os.path.join(moddir, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(text)
    L = text.splitlines()
    return sorted({(g[0], g[2]) for g in verify_robustness.check_robustness(None, path, L, set(range(1, len(L) + 1)), moddir)})


with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "x_mod")
    # line-search: a scheduled job's per-line call to a method that searches (two calls deep)
    got = run(m, "models/a.py", "class A(models.Model):\n    _name = 'x.st'\n    def _cron_close(self):\n"
              "        for line in self.env['x.line'].search([]):\n            line._rate()\n"         # 5
              "    def _rate(self):\n        return self._lookup()\n"
              "    def _lookup(self):\n        return self.env['x.rule'].search([], limit=1)\n")
    assert (5, "line-search") in got, got
    got = run(m, "models/a.py", "class A(models.Model):\n    _name = 'x.st'\n    def close(self, lines):\n"
              "        rules = self.env['x.rule'].search([])\n        for line in lines:\n            line.rate = 1\n")
    assert not [g for g in got if g[1] == "line-search"], got
    # core shape (stock_move.py 20): uom._compute_quantity(qty, uom) per line is uom.uom's method, not the module's
    # compute method of the same name (it takes no argument)
    got = run(m, "models/a.py", "class A(models.Model):\n    _name = 'x.st'\n    def close(self, lines):\n"
              "        for line in lines:\n            line.uom_id._compute_qty(line.qty, self.uom_id)\n"
              "    def _compute_qty(self):\n        self.qty = self.env['x.rule'].search_count([])\n")
    assert not [g for g in got if g[1] == "line-search"], got
    # calendar-naive: a stored datetime (through a helper parameter) into the interval methods, which assert an
    # aware value; plan_days takes a naive value as UTC (17 to 20), so it is quiet there
    bad = ("class B(models.Model):\n    _name = 'x.cl'\n    def _due(self):\n"
           "        self.d = self._add(self.date_claimed, 2)\n"
           "    def _add(self, start, days):\n        return self.env.company.resource_calendar_id._work_intervals_batch(start, start)\n")
    assert (6, "calendar-naive") in run(m, "models/b.py", bad)
    good = bad.replace("self._add(self.date_claimed, 2)", "self._add(self.date_claimed.replace(tzinfo=UTC), 2)")
    assert not [g for g in run(m, "models/b.py", good) if g[1] == "calendar-naive"]
    plan = bad.replace("_work_intervals_batch(start, start)", "plan_days(days, start)")
    assert not [g for g in run(m, "models/b.py", plan) if g[1] == "calendar-naive"]
    # job-calls-uncommitted: outside calls in a job loop with no commit; quiet with _commit_progress
    bad = ("class C(models.Model):\n    _name = 'x.call'\n    def _cron_dial(self):\n"
           "        for lead in self.env['crm.lead'].search([]):\n            self._place(lead)\n"          # 4
           "    def _place(self, lead):\n        requests.post(URL, data={}, timeout=8)\n")
    assert (4, "job-calls-uncommitted") in run(m, "models/c.py", bad)
    good = bad.replace("self._place(lead)\n", "self._place(lead)\n            self.env['ir.cron']._commit_progress(1)\n")
    assert not [g for g in run(m, "models/c.py", good) if g[1] == "job-calls-uncommitted"]
    # write-then-raise
    got = run(m, "models/w.py", "class W(models.Model):\n    _name = 'x.w'\n    def go(self):\n"
              "        self.write({'state': 'failed'})\n        raise UserError('no')\n")
    assert (4, "write-then-raise") in got, got
    # staff-delete (a manager group exists) and personal-figures (salespeople read everyone's rate)
    os.makedirs(os.path.join(m, "security"), exist_ok=True)
    open(os.path.join(m, "security", "groups.xml"), "w").write(
        '<odoo><record id="group_x_manager" model="res.groups"><field name="name">M</field></record></odoo>')
    run(m, "models/doc.py", "class D(models.Model):\n    _name = 'x.doc'\n    _inherit = ['mail.thread']\n"
        "    state = fields.Selection([('a', 'A')])\n")
    run(m, "models/rule.py", "class R(models.Model):\n    _name = 'x.rule'\n"
        "    user_id = fields.Many2one(comodel_name='res.users')\n    rate = fields.Float()\n")
    csv = ("id,name,model_id,group_id/id,operation,domain\n"
           "a,a,x.doc,x_mod.group_x_user,crud,\n"                                                    # 2
           "b,b,x.rule,sales_team.group_sale_salesman,r,\n")                                          # 3
    got = run(m, "security/ir.access.csv", csv)
    assert (2, "staff-delete") in got and (3, "personal-figures") in got, got
    got = run(m, "security/ir.access.csv", csv.replace("crud", "cru") +
              "c,c,x.rule,sales_team.group_sale_salesman,r,\"['|', ('user_id', '=', user.id), ('user_id', '=', False)]\"\n")
    assert not [g for g in got if g[1] in ("staff-delete", "personal-figures")], got
    # a quotation counter is no personal figure ('quota' inside quotation_count)
    run(m, "models/rule.py", "class R(models.Model):\n    _name = 'x.rule'\n"
        "    user_id = fields.Many2one(comodel_name='res.users')\n    quotation_count = fields.Integer()\n")
    assert not [g for g in run(m, "security/ir.access.csv", csv) if g[1] == "personal-figures"]
    run(m, "models/rule.py", "class R(models.Model):\n    _name = 'x.rule'\n"
        "    user_id = fields.Many2one(comodel_name='res.users')\n    rate = fields.Float()\n")
    # child-no-company: money lines of a document with a company, without their own company
    run(m, "models/st.py", "class S(models.Model):\n    _name = 'x.statement'\n    company_id = fields.Many2one('res.company')\n")
    got = run(m, "models/stl.py", "class L(models.Model):\n    _name = 'x.statement.line'\n"
              "    statement_id = fields.Many2one('x.statement', required=True)\n    amount = fields.Monetary()\n")
    assert (2, "child-no-company") in got, got
    # secret-clear: shown without password, stored without groups
    got = run(m, "views/settings.xml", '<odoo><field name="twilio_auth_token"/>\n<field name="api_key" password="True"/></odoo>')
    assert got == [(1, "secret-clear")], got
    # core shape (project_demo.xml 20): a value set in a data record shows nothing on screen
    got = run(m, "data/demo.xml", '<odoo><record id="r" model="rating.rating">\n'
              '<field name="access_token">PROJECT_2</field>\n<field name="api_key" eval="False"/></record></odoo>')
    assert not [g for g in got if g[1] == "secret-clear"], got
    got = run(m, "models/k.py", "class K(models.Model):\n    _name = 'x.k'\n    call_token = fields.Char()\n"
              "    api_key = fields.Char(groups='base.group_system')\n")
    assert got == [(3, "secret-clear")], got
print("ok")

# the early-exit form of a day-of-month job (if today.day != company.close_day: continue)
from odoo_agent import verify_quality  # noqa: E402
PYD = ("class S(models.Model):\n    _name = 'x.s'\n    def _cron_close(self):\n        today = fields.Date.today()\n"
       "        for company in self.env['res.company'].search([]):\n"
       "            if today.day != company.close_day:\n                continue\n"                               # 6
       "            if today.day != 1:\n                pass\n")
LD = PYD.splitlines()
got = [g[0] for g in verify_quality.check_money_dates(None, "/x/x_mod/models/s.py", LD, set(range(1, len(LD) + 1)), "/x/x_mod", None)
       if g[2] == "day-of-month"]
assert got == [6], got
print("ok")

# lot-company: a filter that already keeps False is quiet in models; on a customer page the advice is
# about the portal user's companies, not 'add False'
from odoo_agent import verify_odoo_facts  # noqa: E402
LOT = ["from odoo.http import request", "class P(CustomerPortal):", "    def lots(self):",
       "        return request.env['stock.lot'].search(['|', ('company_id', '=', False), ('company_id', 'in', request.env.user.company_ids.ids)])"]
got = [(g[0], g[1], g[3][:30]) for g in verify_odoo_facts.check_lot_company(None, "/x/x_mod/controllers/portal.py", LOT, {4})]
assert got == [(4, "WARN", "a customer page filters serial")], got
assert verify_odoo_facts.check_lot_company(None, "/x/x_mod/models/m.py", LOT, {4}) == []
verify_odoo_facts._lot_company_fact = lambda ix: "fact"
assert verify_odoo_facts.check_lot_company(None, "/x/x_mod/models/m.py", LOT, {4}) == []
LOT[3] = "        return request.env['stock.lot'].search([('company_id', 'in', request.env.user.company_ids.ids)])"
assert [g[1] for g in verify_odoo_facts.check_lot_company(None, "/x/x_mod/models/m.py", LOT, {4})] == ["ERROR"]
# a fallback after .id is the fix itself: never flagged again (the regex backtracked over .id)
V = ["        vals = {'company_id': lot.company_id.id or request.env.company.id}",
     "        vals = {'company_id': lot.company_id.id}"]
assert [g[0] for g in verify_odoo_facts.check_lot_company(None, "/x/x_mod/models/m.py", V, {1, 2})] == [2]
print("ok")

# group-direct: direct group links miss implied members; all_* and writes are quiet
G = ["class X(models.Model):", "    _name = 'x.g'", "    def _managers(self):",
     "        return self.env['res.users'].search([('group_ids', 'in', self.env.ref('x_mod.group_manager').id)])",  # 4
     "    def _m2(self):", "        return self.env.ref('x_mod.group_manager').user_ids",                         # 6
     "    def _ok(self):", "        return self.env['res.users'].search([('all_group_ids', 'in', 1)])",
     "    def _ok2(self, group):", "        group.all_user_ids", "        group.user_ids = [Command.link(1)]",
     "        vals = {'group_ids': [Command.link(1)]}"]
got = [(g[0], g[2]) for g in verify_robustness.check_group_direct("/x/x_mod/models/g.py", G, set(range(1, len(G) + 1)))]
assert got == [(4, "group-direct"), (6, "group-direct")], got
print("ok")

# core-flow-access: an override of a core step (and its helper) reads an own model with the
# user's rights while only some groups may read it; quiet with sudo() and with a base.group_user read row
from odoo_agent import verify_traps2  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "x_comm")
    run(m, "models/rule.py", "class R(models.Model):\n    _name = 'x.rule'\n")
    os.makedirs(os.path.join(m, "security"))
    acl = os.path.join(m, "security", "ir.access.csv")
    open(acl, "w").write("id,name,model_id,group_id/id,operation,domain\na,a,x.rule,account.group_account_user,r,\n")
    MV = ["class M(models.Model):", "    _inherit = 'account.move'", "    def _post(self, soft=True):",
          "        res = super()._post(soft)", "        self._make()", "        return res", "    def _make(self):",
          "        rules = self.env['x.rule'].search([])"]                                                  # 8
    chk = lambda L: [(g[0], g[2]) for g in verify_traps2._compute_access("\n".join(L), L, set(range(1, len(L) + 1)), m, {})
                     if g[2] == "core-flow-access"]
    assert chk(MV) == [(8, "core-flow-access")], chk(MV)
    assert chk(MV[:7] + ["        rules = self.env['x.rule'].sudo().search([])"]) == []
    # core shapes (hr res_users.py, sale ir_actions_report.py 20): a domain builder reads nothing, and a report
    # override reads the records the user prints
    assert chk(MV[:7] + ["        rules = self.env['x.rule']._check_company_domain(self.env.company)"]) == []
    assert chk(["class M(models.Model):", "    _inherit = 'ir.actions.report'", "    def _render_qweb_pdf(self, ref, res_ids=None):",
                "        res = super()._render_qweb_pdf(ref, res_ids)", "        self.env['x.rule'].browse(res_ids).write({})",
                "        return res"]) == []
    # core shapes (mrp stock_rule.py, account partner.py 20): every group that writes the core model may read the own
    # model through a group it implies or a bridge module's read row (sale_mrp: salesmen read mrp.bom); a superuser env
    core = os.path.join(d, "acct")
    run(core, "security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
        "a,a,account.move,acct.group_billing,cru,\nb,b,account.move,acct.group_manager,crud,\n")
    run(core, "security/groups.xml", '<odoo><record id="group_manager" model="res.groups"><field name="implied_ids" '
        'eval="[Command.link(ref(\'group_billing\'))]"/></record></odoo>\n')
    fake = type("Ix", (), {"paths": [(core + "/", d, "acct", 0), (m + "/", d, "x_comm", 0)]})()
    chk_ix = lambda L: [(g[0], g[2]) for g in verify_traps2._compute_access(
        "\n".join(L), L, set(range(1, len(L) + 1)), m, {}, fake) if g[2] == "core-flow-access"]
    assert chk_ix(MV) == [(8, "core-flow-access")], chk_ix(MV)        # billing users cannot read x.rule: real
    bridge = os.path.join(d, "x_comm_acct")
    run(bridge, "security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\nc,c,x.rule,acct.group_billing,r,\n")
    fake.paths.append((bridge + "/", d, "x_comm_acct", 0))
    verify_traps2._acl_and_groups.cache_clear()
    assert chk_ix(MV) == [], chk_ix(MV)
    assert chk(MV[:7] + ["        rules = self.sudo().env['x.rule'].search([])"]) == []
    # mrp.bom shape (mrp stock_rule.py 20): the own module grants read to the core app's user group, and every group
    # that writes the core model implies it (manager -> billing here, stock manager -> stock user in core)
    mm = os.path.join(d, "x_mrp")
    run(mm, "models/bom.py", "class B(models.Model):\n    _name = 'x.bom'\n")
    run(mm, "security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\na,a,x.bom,acct.group_billing,r,\n")
    fake2 = type("Ix", (), {"paths": [(core + "/", d, "acct", 0), (mm + "/", d, "x_mrp", 0)]})()
    BM = [x.replace("x.rule", "x.bom") for x in MV]
    assert [g for g in verify_traps2._compute_access("\n".join(BM), BM, set(range(1, 9)), mm, {}, fake2)
            if g[2] == "core-flow-access"] == []
    assert [g[0] for g in verify_traps2._compute_access("\n".join(BM), BM, set(range(1, 9)), mm, {})
            if g[2] == "core-flow-access"] == [8]                   # without the checkout's groups: still reported
    # core shapes on 20: an empty recordset to collect into reads nothing (sale payment_transaction.py 130), a read
    # only when the caller's vals / context ask for it (hr res_users.py 184, mrp stock_move.py 16) is not every user's
    assert chk(MV[:7] + ["        rules = self.env['x.rule']"]) == []
    SW = MV[:2] + ["    rule_id = fields.Many2one('x.rule', store=False)"] + MV[2:7]     # a switch a screen sets
    assert chk(SW + ["        if vals.get('rule_id'):", "            rules = self.env['x.rule'].browse(1).name"]) == []
    assert chk(SW + ["        if vals.get('state') == 'open':",                       # a stored value: every user's flow
                     "            rules = self.env['x.rule'].search([])"]) == [(10, "core-flow-access")]
    assert chk(MV[:7] + ["        Rule = self.env['x.rule']", "        rules = Rule.search([])"]) == [(8, "core-flow-access")]
    assert chk(MV[:7] + ["        if self.env.context.get('default_rule_id'):",
                         "            rules = self.env['x.rule'].browse(1).name"]) == []
    assert chk(MV[:7] + ["        if self.state:", "            rules = self.env['x.rule'].search([])"]) == [(9, "core-flow-access")]
    # enterprise 20 shapes: has_access() only asks; a private helper that reads nothing; a read behind has_group() of a
    # reader group; after an early return unless the context asks or the record is an own-model one
    assert chk(MV[:7] + ["        if not self.env['x.rule'].has_access('read'):", "            return",
                         "        rules = self.env['x.rule'].search([])"]) == []
    assert chk(MV[:7] + ["        if self.env.user.has_group('account.group_account_user'):",
                         "            rules = self.env['x.rule'].search([])"]) == []
    assert chk(MV[:7] + ["        if self.env.user.has_group('base.group_portal'):",          # not a reader group: real
                         "            rules = self.env['x.rule'].search([])"]) == [(9, "core-flow-access")]
    assert chk(MV[:7] + ["        if self.res_model != 'x.rule':", "            return 1",
                         "        rules = self.env['x.rule'].search([])"]) == []
    assert chk(MV[:7] + ["        if self.env.context.get('skip'):", "            return 1",   # the normal case reads
                         "        rules = self.env['x.rule'].search([])"]) == [(10, "core-flow-access")]
    run(m, "models/helper.py", "class H:\n    def _token(self):\n        return 'u'\n")
    assert chk(MV[:7] + ["        t = self.env['x.rule']._token()"]) == []
    # Settings administrators write the core model too (payment.transaction: base.group_system + billing): only the
    # ordinary writers must read the own model
    run(core, "security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
        "a,a,account.move,acct.group_billing,cru,\nb,b,account.move,acct.group_manager,crud,\ns,s,account.move,base.group_system,crud,\n")
    verify_traps2._acl_and_groups.cache_clear()
    assert chk_ix(MV) == [], chk_ix(MV)                                # billing reads x.rule (bridge row), admin skipped
    open(acl, "a").write("b,b,x.rule,base.group_user,r,\n")
    verify_traps2._module_scan.cache_clear() if hasattr(verify_traps2._module_scan, "cache_clear") else None
    assert chk(MV) == [], chk(MV)
print("ok")

# precision-name: a precision renamed in this checkout; known and own names are quiet
with tempfile.TemporaryDirectory() as d:
    src = os.path.join(d, "odoo")
    os.makedirs(os.path.join(src, "addons", "uom", "data"))
    open(os.path.join(src, "addons", "uom", "data", "uom_data.xml"), "w").write(
        '<odoo><record id="p" model="decimal.precision">\n  <field name="name">Product Unit</field></record></odoo>')
    m = os.path.join(d, "x_mod")
    run(m, "data/p.xml", '<odoo><record id="q" model="decimal.precision"><field name="name">Rate</field></record></odoo>')
    ix = type("Ix", (), {"src": src, "roots": []})()
    P = ["    a = fields.Float(digits='Product Unit of Measure')", "    b = fields.Float(digits='Product Unit')",
         "    c = fields.Float(digits='Rate')", "    d = fields.Float(digits=(16, 2))",
         # a local variable named digits is no field argument (run N1-40)
         "        digits = '+' + digits[2:]", "        digits = '00'", "        digits='Nope',"]
    got = [(g[0], g[2]) for g in verify_robustness.check_precision_name(ix, os.path.join(m, "models/x.py"), P, set(range(1, 8)), m)]
    assert got[-1] == (7, "precision-name"), got
    got = got[:-1]
    assert got == [(1, "precision-name")], got
print("ok")

# cascade-restrict: own A cascades from a core line, own B restricts A (required = restrict);
# quiet when B cascades too
import ast  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "x_mod")
    run(m, "models/a.py", "class A(models.Model):\n    _name = 'x.a'\n"
        "    line_id = fields.Many2one('account.move.line', required=True, ondelete='cascade')\n")
    B = "class B(models.Model):\n    _name = 'x.b'\n    a_id = fields.Many2one('x.a', required=True)\n"
    p = os.path.join(m, "models/b.py")
    run(m, "models/b.py", B)
    got = [(g[0], g[2]) for g in verify_robustness.check_cascade_restrict(p, {3}, m, ast.parse(B))]
    assert got == [(3, "cascade-restrict")], got
    assert "Pick one: cascade" in verify_robustness.check_cascade_restrict(p, {3}, m, ast.parse(B))[0][3]
    # B holds money (a statement line): never cascade, refuse or set null
    BM = B + "    amount = fields.Monetary(help='a')\n"
    run(m, "models/b.py", BM)
    msg = verify_robustness.check_cascade_restrict(p, {3}, m, ast.parse(BM))[0][3]
    assert "never cascade" in msg and "Pick one: cascade" not in msg, msg
    B2 = B.replace("required=True)", "required=True, ondelete='cascade')")
    run(m, "models/b.py", B2)
    assert verify_robustness.check_cascade_restrict(p, {3}, m, ast.parse(B2)) == []
print("ok")

# markup-translated: a translated string with tags is a plain str; Markup() and action help quiet
T = ("def f(self):\n    self._post(_(\n        'Call.<br/>Summary: %(s)s', s=1))\n"
     "    a = Markup(_('<b>ok</b>'))\n    action['help'] = self.env._('<p>None yet</p>')\n")
got = [(g[0], g[2]) for g in verify_robustness.check_markup_translated(set(range(1, 7)), ast.parse(T))]
assert got == [(2, "markup-translated")], got
print("ok")

# sequence-company: a sequence pinned to the main company; quiet without company_id
SQ = ['<odoo noupdate="1">', '    <record id="seq" model="ir.sequence">', '        <field name="code">x.claim</field>',
      '        <field name="company_id" ref="base.main_company"/>', '    </record>', '</odoo>']
got = [(g[0], g[2]) for g in verify_robustness.check_sequence_company("/x/x_mod/data/seq.xml", SQ, set(range(1, 7)))]
assert got == [(4, "sequence-company")], got
assert verify_robustness.check_sequence_company("/x/x_mod/data/seq.xml", SQ[:3] + SQ[4:], set(range(1, 6))) == []
print("ok")

# a project that asks for no tests (its card's `tests: no`) gets no 'add tests' warning
from odoo_agent import project as _pj  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    proj = os.path.join(d, "proj")
    m = os.path.join(proj, "x_mod")
    run(m, "__manifest__.py", "{'name': 'x'}")
    os.makedirs(os.path.join(d, "cards"))
    _cards = os.environ.get("ODOO_AGENT_CARDS")
    os.environ["ODOO_AGENT_CARDS"] = os.path.join(d, "cards")
    try:
        assert not _pj.tests_off(m) and verify_module.check_tests_present(m, {1})
        open(os.path.join(d, "cards", "proj.md"), "w").write(f"path: {proj}\ntests: no\n\n# proj\n")
        assert _pj.tests_off(m)
        assert verify_module.check_tests_present(m, {1}) == []                 # no 'add tests' warning
    finally:
        os.environ.pop("ODOO_AGENT_CARDS") if _cards is None else os.environ.update(ODOO_AGENT_CARDS=_cards)
print("ok")

# speed: the heavy lint key changes with a method signature or icon markup, not with a body line
from odoo_agent import cmd_test  # noqa: E402
SRC20 = os.path.expanduser("~/workspace/odoo20")
from odoo_agent.disk_cache import checkout_key  # noqa: E402
if os.path.isdir(SRC20) and checkout_key(SRC20):     # no git: no cache key to compare (a tarball checkout)
    with tempfile.TemporaryDirectory() as d:
        m = os.path.join(d, "x_mod")
        run(m, "models/a.py", "class A(models.Model):\n    _name = 'x.a'\n    def go(self):\n        return 1\n")
        k1 = cmd_test._heavy_key(SRC20, m)
        run(m, "models/a.py", "class A(models.Model):\n    _name = 'x.a'\n    def go(self):\n        return 2\n")
        assert cmd_test._heavy_key(SRC20, m) == k1
        run(m, "models/a.py", "class A(models.Model):\n    _name = 'x.a'\n    def go(self, x):\n        return 2\n")
        assert cmd_test._heavy_key(SRC20, m) != k1
print("ok")

# blank-reason: a required reason on a wizard is never stripped; quiet once it is
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "x_mod")
    W = ("class W(models.TransientModel):\n    _name = 'x.reject'\n    reason = fields.Text(required=True)\n"
         "    def go(self):\n        self.claim_id.reject(self.reason)\n")
    run(m, "wizard/w.py", W)
    L = W.splitlines()
    assert [(g[0], g[2]) for g in verify_robustness.check_blank_reason(L, {3}, m, W)] == [(3, "blank-reason")]
    W2 = W.replace("reject(self.reason)", "reject(self.reason.strip())")
    run(m, "wizard/w.py", W2)
    assert verify_robustness.check_blank_reason(W2.splitlines(), {3}, m, W2) == []
print("ok")

# odoo_show forms that used to return NOT FOUND: path relative to addons, a line range, file:function
import io, contextlib  # noqa: E401,E402
from odoo_agent import cmd_show  # noqa: E402
if os.path.isdir(os.path.join(SRC20, "addons", "repair")):
    ix = type("Ix", (), {"src": SRC20, "rel": staticmethod(lambda p: os.path.relpath(p, SRC20))})()
    assert cmd_show.file_path(ix, "repair/models/repair.py").endswith("addons/repair/models/repair.py")
print("ok")

# constrains-usererror and compute-creates
CC = ("class A(models.Model):\n    _name = 'x.a'\n    @api.constrains('rate')\n    def _check_rate(self):\n"
      "        if self.rate < 0:\n            raise UserError('no')\n"                                   # 6
      "    def _compute_dash(self):\n        self.env['x.line'].create({})\n"                            # 8
      "    @api.constrains('b')\n    def _check_b(self):\n        raise ValidationError('ok')\n")
got = [(g[0], g[2]) for g in verify_robustness.check_constrains_compute(set(range(1, 12)), ast.parse(CC))]
assert got == [(6, "constrains-usererror"), (8, "compute-creates")], got
print("ok")

# dial-blacklist: the button reaches the call with no blacklist check; the job is guarded
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "x_mod")
    run(m, "models/call.py", "API = 'https://api.twilio.com/2010-04-01/Accounts/%s/Calls.json'\n"
        "class C(models.Model):\n    _name = 'x.call'\n    def _place(self):\n        requests.post(API % 'x')\n"
        "    def action_hangup(self):\n        requests.post('https://api.twilio.com/Calls/%s.json' % self.sid)\n")
    LEAD = ("class L(models.Model):\n    _inherit = 'crm.lead'\n    def action_call_now(self):\n        self.env['x.call'].create({})._place()\n"
            "    def _cron_call(self):\n        for lead in self.search([('phone_sanitized_blacklisted', '=', False)]):\n"
            "            lead.action_call_now()\n")
    p = os.path.join(m, "models/lead.py"); run(m, "models/lead.py", LEAD)
    got = [(g[0], g[2]) for g in verify_robustness.check_dial_blacklist(p, set(range(1, 9)), m, ast.parse(LEAD), LEAD)]
    assert got == [(3, "dial-blacklist")], got
print("ok")

# menu-action-children: an action on a menu that has children; quiet on the app root and on a leaf
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "x_mod")
    MX = ['<odoo>', '<menuitem id="root" name="X" action="act_a"/>', '<menuitem id="m_st" name="S" parent="root" action="act_s"/>',
          '<menuitem id="m_sub" name="Sub" parent="m_st" action="act_b"/>', '</odoo>']
    run(m, "views/menus.xml", "\n".join(MX))
    got = [(g[0], g[2]) for g in verify_robustness.check_menu_action_children(os.path.join(m, "views/menus.xml"), MX, {1, 2, 3, 4, 5}, m)]
    assert got == [(3, "menu-action-children")], got
print("ok")

# job-raise: a job's loop calls a method that raises; quiet with a try per record
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "x_mod")
    J = ("class S(models.Model):\n    _name = 'x.s'\n    def _cron_close(self):\n        for company in self.env['res.company'].search([]):\n"
         "            self._close(company)\n    def _close(self, company):\n        if self.search([('state', '=', 'draft')]):\n"
         "            raise UserError('draft')\n")
    run(m, "models/s.py", J)
    got = [(g[0], g[2]) for g in verify_robustness.check_job_raise(os.path.join(m, "models/s.py"), set(range(1, 9)), m, ast.parse(J), J)]
    assert got == [(4, "job-raise")], got
    J2 = J.replace("            self._close(company)\n", "            try:\n                self._close(company)\n            except UserError:\n                continue\n")
    run(m, "models/s.py", J2)
    assert verify_robustness.check_job_raise(os.path.join(m, "models/s.py"), set(range(1, 12)), m, ast.parse(J2), J2) == []
    # write() raises only when 'state' is written; the job writes a flag: quiet. Writing state: said
    W = ("class S(models.Model):\n    _name = 'x.s'\n    def _cron_remind(self):\n        for c in self.search([]):\n"
         "            c.write({'reminder_sent': True})\n    def write(self, vals):\n        if 'state' in vals:\n"
         "            raise UserError('managers only')\n        return super().write(vals)\n")
    run(m, "models/s.py", W)
    assert verify_robustness.check_job_raise(os.path.join(m, "models/s.py"), set(range(1, 10)), m, ast.parse(W), W) == []
    W2 = W.replace("{'reminder_sent': True}", "{'state': 'late'}")
    run(m, "models/s.py", W2)
    assert [g[2] for g in verify_robustness.check_job_raise(os.path.join(m, "models/s.py"), set(range(1, 10)), m,
                                                            ast.parse(W2), W2)] == ["job-raise"]
print("ok")

# stored-today: a stored compute reading today; quiet when not stored
ST = ("class A(models.Model):\n    _name = 'x.a'\n    late = fields.Boolean(compute='_compute_late', store=True)\n"
      "    def _compute_late(self):\n        for r in self:\n            r.late = r.due < fields.Date.today()\n")
assert [(g[0], g[2]) for g in verify_robustness.check_stored_today(set(range(1, 7)), ast.parse(ST), ST)] == [(4, "stored-today")]
ST2 = ST.replace(", store=True", "")
assert verify_robustness.check_stored_today(set(range(1, 7)), ast.parse(ST2), ST2) == []
print("ok")

# access-branch
AB = ["id,name,model_id,group_id/id,operation,domain",
      "r,r,x.s,,r,\"[(1, '=', 1)] if user.has_group('x.mgr') else [('user_id', '=', user.id)]\""]
assert [g[2] for g in verify_robustness.check_access_branch("/x/m/security/ir.access.csv", AB, {2})] == ["access-branch"]
print("ok")

# a test failure off by a usual tax rate names the default tax; other mismatches stay as they were
assert "default sale tax" in cmd_test._tax_hint("AssertionError: 1150.0 != 1000.0  at m/tests/t.py:4")
assert cmd_test._tax_hint("AssertionError: 6 != 10  at m/tests/t.py:4") == "AssertionError: 6 != 10  at m/tests/t.py:4"
print("ok")

# group-implies-app: a service role implying accounting; quiet for an accountant role
GX = ['<odoo>', '<record id="group_service" model="res.groups">', '<field name="name">Service Team</field>',
      '<field name="implied_ids" eval="[Command.link(ref(\'stock.group_stock_user\')), Command.link(ref(\'account.group_account_invoice\'))]"/>',
      '</record>', '<record id="group_commission_accountant" model="res.groups">', '<field name="name">Accountant</field>',
      '<field name="implied_ids" eval="[Command.link(ref(\'account.group_account_invoice\'))]"/>', '</record>', '</odoo>']
got = [g[2] for g in verify_robustness.check_group_implies_app("/x/m/security/groups.xml", GX, set(range(1, 11)))]
assert got == ["group-implies-app"], got
# core shape (website_sale res_groups.xml 20): an accounting display feature group is not an accounting role
GF = ['<odoo>', '<record id="base.group_user" model="res.groups">',
      '<field name="implied_ids" eval="[Command.link(ref(\'account.group_delivery_invoice_address\'))]"/>', '</record>', '</odoo>']
assert verify_robustness.check_group_implies_app("/x/m/security/groups.xml", GF, set(range(1, 6))) == []
print("ok")

# settings-on-company
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "x_mod")
    run(m, "models/c.py", "class C(models.Model):\n    _inherit = 'res.company'\n    close_day = fields.Integer()\n")
    V = ['<odoo>', '<record id="v" model="ir.ui.view">', '<field name="inherit_id" ref="base.view_company_form"/>', '</record>', '</odoo>']
    run(m, "views/c.xml", "\n".join(V))
    assert [g[2] for g in verify_robustness.check_settings_on_company(os.path.join(m, "views/c.xml"), V, {1, 2, 3, 4, 5}, m)] == ["settings-on-company"]
print("ok")

# falsy-id-in: unguarded m2o ids then an `in` test; quiet when guarded
FI = ("def f(self, moves):\n    rules = []\n    for m in moves:\n        rules.append(m.rule_id.id)\n"
      "    return moves.filtered(lambda x: x.rule_id.id in rules)\n")
assert [(g[0], g[2]) for g in verify_robustness.check_falsy_id_in(set(range(1, 6)), ast.parse(FI))] == [(5, "falsy-id-in")]
FI2 = FI.replace("        rules.append(m.rule_id.id)", "        if m.rule_id:\n            rules.append(m.rule_id.id)")
assert verify_robustness.check_falsy_id_in(set(range(1, 7)), ast.parse(FI2)) == []
print("ok")
# falsy-id-in stays quiet on `if not x.f: continue` and on loops over .filtered('f')
for body in ("    for l in lines:\n        if not l.rule_id:\n            continue\n        ids.add(l.rule_id.id)\n",
             "    for l in lines.filtered('rule_id'):\n        ids.add(l.rule_id.id)\n"):
    G = "def f(self, lines, moves):\n    ids = set()\n" + body + "    return moves.filtered(lambda m: m.rule_id.id in ids)\n"
    assert verify_robustness.check_falsy_id_in(set(range(1, 20)), ast.parse(G)) == [], G
print("ok")

# measure-unstored
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "x_mod")
    run(m, "models/s.py", "class S(models.Model):\n    _name = 'x.s'\n    payable = fields.Monetary(compute='_c')\n"
        "    total = fields.Monetary(compute='_c', store=True)\n")
    PV = ['<pivot>', '<field name="payable" type="measure"/>', '<field name="total" type="measure"/>', '</pivot>']
    got = [(g[0], g[2]) for g in verify_robustness.check_measure_unstored(os.path.join(m, "views/v.xml"), PV, {1, 2, 3, 4}, m)]
    assert got == [(2, "measure-unstored")], got
    # core shape (mrp_production_views.xml 20): the same name is stored on the view's model, unstored on another one
    run(m, "models/w.py", "class W(models.Model):\n    _name = 'x.w'\n    qty = fields.Float(compute='_c')\n"
        "class P(models.Model):\n    _name = 'x.p'\n    qty = fields.Float()\n")
    PW = ['<odoo><record id="v" model="ir.ui.view"><field name="model">x.p</field><field name="arch" type="xml">',
          '<pivot><field name="qty" type="measure"/></pivot>', '</field></record>',
          '<record id="w" model="ir.ui.view"><field name="model">x.w</field><field name="arch" type="xml">',
          '<pivot><field name="qty" type="measure"/></pivot>', '</field></record></odoo>']
    got = [(g[0], g[2]) for g in verify_robustness.check_measure_unstored(os.path.join(m, "views/w.xml"), PW, set(range(1, 7)), m)]
    assert got == [(5, "measure-unstored")], got
print("ok")

# menu-root-groups: menus under a core root other roles cannot open; quiet under the own root
if os.path.isdir(os.path.join(SRC20, "addons", "account")):
    ixm = type("Ix", (), {"src": SRC20})()
    with tempfile.TemporaryDirectory() as d:
        m = os.path.join(d, "x_comm")
        run(m, "security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
            "a,a,x.line,sales_team.group_sale_salesman,r,\"[('user_id', '=', user.id)]\"\n")
        MN = ['<odoo>', '<menuitem id="root" name="C" parent="account.menu_finance"/>', '</odoo>']
        got = [g[2] for g in verify_robustness.check_menu_root_groups(ixm, os.path.join(m, "views/m.xml"), MN, {1, 2, 3}, m)]
        assert got == ["menu-root-groups"], got
        MN2 = ['<odoo>', '<menuitem id="root" name="C" web_icon="x_comm,static/description/icon.png"/>', '</odoo>']
        assert verify_robustness.check_menu_root_groups(ixm, os.path.join(m, "views/m.xml"), MN2, {1, 2, 3}, m) == []
        # core shape (stock product_views.xml 20): a base.group_user read row is reference data, not a role
        run(m, "security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\na,a,x.line,base.group_user,r,\n")
        assert verify_robustness.check_menu_root_groups(ixm, os.path.join(m, "views/m.xml"), MN, {1, 2, 3}, m) == []
print("ok")

# payment-read-nosudo
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "x_comm")
    run(m, "security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\na,a,x.dash,sales_team.group_sale_salesman,r,\n")
    PD = ("class D(models.TransientModel):\n    _name = 'x.dash'\n    def _compute_paid(self):\n"
          "        for inv in self.env['account.move'].search([]):\n            x = inv.line_ids.matched_credit_ids\n")
    assert [g[2] for g in verify_robustness.check_payment_read_nosudo(set(range(1, 7)), m, ast.parse(PD), PD)] == ["payment-read-nosudo"]
    PD2 = PD.replace("self.env['account.move']", "self.env['account.move'].sudo()")
    assert verify_robustness.check_payment_read_nosudo(set(range(1, 7)), m, ast.parse(PD2), PD2) == []
print("ok")

# dial-paths: button and job without an in-progress check, no lead filter
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "voice_x")
    run(m, "__manifest__.py", "{'name': 'v'}\n")
    run(m, "data/cron.xml", '<odoo><record id="c" model="ir.cron"><field name="code">model._cron_go()</field></record></odoo>\n')
    bad = ("from odoo import models\nURL = BASE + '/Calls.json'\n\nclass L(models.Model):\n    _inherit = 'crm.lead'\n"
           "    def action_call(self):\n        return self._dial()\n    def _dial(self):\n        requests.post(URL)\n"
           "    def _cron_go(self):\n        for lead in self.env['crm.lead'].search([('phone', '!=', False)]):\n"
           "            lead._dial()\n")
    got = [g for g in run(m, "models/lead.py", bad) if g[1] == "dial-paths"]
    assert [g[0] for g in got] == [6, 10], got
    good = bad.replace("        return self._dial()", "        if self._eligible():\n            return self._dial()") \
        .replace("    def _cron_go(self):", "    def _eligible(self):\n        return not self.call_ids.filtered(lambda c: c.state in ('ringing', 'queued'))\n"
                 "    def _cron_go(self):") \
        .replace("[('phone', '!=', False)]", "[('phone', '!=', False), ('create_date', '>=', start), ('call_ids', '=', False)]")
    assert not [g for g in run(m, "models/lead.py", good) if g[1] == "dial-paths"], run(m, "models/lead.py", good)
    # a per-rule history read: said, unless the same path also reads the lead's calls over every rule
    scoped = good.replace("        for lead in self.env['crm.lead']",
                          "        done = self.env['x.call'].search([('rule_id', '=', 1), ('outcome', '=', 'final')])\n"
                          "        for lead in self.env['crm.lead']")
    def msgs(text):
        run(m, "models/lead.py", text)
        return " ".join(g[3] for g in verify_robustness.check_robustness(
            None, os.path.join(m, "models/lead.py"), text.splitlines(), set(range(1, len(text.splitlines()) + 1)), m))
    assert "per campaign / profile" in msgs(scoped)
    both = scoped.replace("        for lead in self.env['crm.lead']",
                          "        busy = self.env['x.call'].search([('lead_id', 'in', ids), '|', ('state', 'in', ['a', 'b']), "
                          "('outcome', 'in', FINAL)])\n        for lead in self.env['crm.lead']")
    assert "per campaign / profile" not in msgs(both)
print("ok")

# show flags the WRITE-ONCE assignment and the falsy id tested with 'in' where they are read
from odoo_agent import cmd_show  # noqa: E402
L = ["    def _compute_d(self):", "        for p in self:", "            if not p.date_deadline:",
     "                p.date_deadline = p.x", "    def _q(self, moves):", "        ids = []",
     "        for m in moves:", "            ids.append(m.rule_id.id)", "        return moves.filtered(lambda m: m.rule_id.id in ids)"]
fl = cmd_show.hazards(L, 1, len(L))
assert any("WRITE-ONCE" in f for f in fl.get(4, [])), fl
assert any("FALSY-ID" in f for fs in fl.values() for f in fs), fl
assert cmd_show.hazards(["    def f(self):", "        if self.a:", "            self.a = 1"], 1, 3) == {}
assert cmd_show.hazards(["    def f(self):", "        if not self.a:", "            self.a = 'good'"], 1, 3) == {}
print("ok")

# show: a vals key overwritten in create is named; a guarded one and another dict are not
ow = ["    def create(self, vals):", "        vals['extra_cost'] = 1", "        if 'name' not in vals:",
      "            vals['name'] = 2", "        data = {}", "        data['x'] = 3"]
assert list(cmd_show.hazards(ow, 1, 6)) == [2], cmd_show.hazards(ow, 1, 6)     # vals overwritten; guarded / data ignored
print("ok")

# models.ValidationError does not exist in odoo.models (AttributeError when raised)
if os.path.isdir(SRC20):
    from odoo_agent import verify_framework  # noqa: E402

    class _Ix:
        src = SRC20
    L = ["from odoo import models, fields", "class C(models.Model):", "    _name = 'x.c'",
         "    def go(self):", "        raise models.ValidationError('no')", "        models.Model", "        x = models.search"]
    got = [g for g in verify_framework.check_framework_names(_Ix(), L, set(range(1, 8))) if "odoo.models has no" in g[3]]
    assert [g[0] for g in got] == [5], got
print("ok")

# body built in a variable a few lines above the message_post
from odoo_agent import verify_flow  # noqa: E402
L = ["def f(self, lead, s):", "    body = (f'<p><b>Result</b>: {s}</p>')", "    lead.message_post(body=body)"]
assert [g[0] for g in verify_flow.check_markup(L, {1, 2, 3}) if g[2] == "markup"] == [3]
L2 = ["def f(self, lead, s):", "    body = Markup('<p>{}</p>').format(s)", "    lead.message_post(body=body)"]
assert not [g for g in verify_flow.check_markup(L2, {1, 2, 3}) if g[2] == "markup"]
print("ok")

# ' and ' inside a lambda split the chain (false 'no method' ERROR); an unbalanced call is unknown
from odoo_agent.types import _split_top  # noqa: E402
assert _split_top("a.filtered(lambda m: m.x and m.y).z or b") == ["a.filtered(lambda m: m.x and m.y).z", "b"]
assert _split_top("x and 'a and b'") == ["x", "'a and b'"]
print("ok")

# class attributes (_order) are found in the class bodies, never 'belongs to res.partner'
import subprocess as _sp  # noqa: E402
if os.path.isdir(SRC20):
    _out = _sp.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent"), "where", "hr.employee", "_order"],
                   cwd=SRC20, capture_output=True, text=True).stdout
    assert "class attribute" in _out and "hr_employee.py" in _out and "NOT FOUND" not in _out, _out
print("ok")

# under a one2many read, the writers of its inverse in OTHER modules (sale_mrp fills move_ids)
if os.path.isdir(SRC20):
    _out = _sp.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent"),
                    "show", "sale.order.line._get_outgoing_incoming_moves"], cwd=SRC20, capture_output=True, text=True).stdout
    assert "! SET: move_ids = every stock.move whose sale_line_id is this record" in _out and "sale_mrp" in _out, _out[-800:]
print("ok")

# writers lists the values that leave the field empty (the finished move has no rule_id)
if os.path.isdir(SRC20):
    _out = _sp.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent"),
                    "writers", "stock.move", "rule_id"], cwd=SRC20, capture_output=True, text=True).stdout
    assert "left empty by" in _out and "_get_move_finished_values" in _out, _out[:600]
print("ok")

# next(iter(<parameter>)) with no default is flagged; self / a guarded one is not
L = ["    def _docs(self, changes):", "        first = next(iter(changes))", "        return first"]
assert any("EMPTY-INPUT" in f for f in cmd_show.hazards(L, 1, 3).get(2, [])), cmd_show.hazards(L, 1, 3)
L2 = ["    def _docs(self, changes):", "        if not changes:", "            return", "        return next(iter(changes))"]
assert not cmd_show.hazards(L2, 1, 4)
L3 = ["    def _one(self):", "        return next(iter(self))"]
assert not cmd_show.hazards(L3, 1, 2)
print("ok")

# an AccessError message with no traceback lists the writes to that model's fields
if os.path.isdir(SRC20):
    _out = _sp.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent"),
                    "error", "not allowed to modify Product records (product.product)"], cwd=SRC20, capture_output=True, text=True).stdout
    assert "AccessError on product.product" in _out and "qty_available" in _out, _out[:600]
print("ok")

# a company_dependent field written per record without with_company
if os.path.isdir(SRC20):
    import ast as _ast
    from odoo_agent.verify_runtime import check_company_dependent_loop
    from odoo_agent.index import Index
    _ix = Index(SRC20, [SRC20 + '/addons', SRC20 + '/odoo/addons'], quiet=True)
    L = ["def f(self):", "    for line in self:", "        line.product_id.sudo().standard_price = 3"]
    got = check_company_dependent_loop(_ix, L, {1, 2, 3}, _ast.parse("\n".join(L)))
    assert got and "with_company(line.company_id)" in got[0][3] and "line.product_id.sudo()" in got[0][3], got
    L[2] = "        line.product_id.with_company(line.company_id).sudo().standard_price = 3"
    assert not check_company_dependent_loop(_ix, L, {1, 2, 3}, _ast.parse("\n".join(L)))
print("ok")

# a boolean chain extended with `super() and not ...` prints its whole meaning. Needs an Odoo 20 checkout from
# before res.partner._can_edit_commercial_fields was split (set ODOO_CHAIN_CHECKOUT); skipped otherwise
_PORTAL = os.environ.get("ODOO_CHAIN_CHECKOUT", "")
if os.path.isdir(_PORTAL):
    _out = _sp.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent"),
                    "show", "res.partner._can_edit_commercial_fields"], cwd=_PORTAL, capture_output=True, text=True).stdout
    assert "as a whole: 3 separate reasons" in _out and "[portal, the base] True if not self.parent_id" in _out \
        and "portal.py" in _out, _out[:800]                     # the base spelled out
print("ok")

# a field the index already knows is not 'pending' because its file is in the diff;
# and lambda parameters over a typed set are typed (cross-module field reads in filtered(lambda m: ...))
if os.path.isdir(SRC20):
    from odoo_agent.verify import pending_fields
    from odoo_agent.types import Types
    from odoo_agent.index import Index
    _ix20 = Index(SRC20, [SRC20 + '/addons', SRC20 + '/odoo/addons'], quiet=True)
    _vfs = {"/x/mrp/models/stock_move.py": ["from odoo import fields, models", "class M(models.Model):",
                                             "    _inherit = 'stock.move'", "    production_id = fields.Many2one('mrp.production')",
                                             "    brand_new_field_x = fields.Char()"]}
    _p = pending_fields(_vfs, _ix20).get("stock.move", set())
    assert "brand_new_field_x" in _p and "production_id" not in _p, _p
    _roots = Types(_ix20).roots("moves = self.move_ids\nmoves = moves.filtered(lambda m: m.state)\n", "sale.order.line")
    assert _roots.get("m") == "stock.move", _roots
    for _b in ("self.env['stock.move'].search([]).filtered(lambda m: m.state)\n",
               "x = env['stock.move'].sudo().browse(ids)\nx.sorted(key=lambda m: m.state)\n",
               "self.env['stock.move'].search([\n    ('a', '=', 1),\n]).mapped(lambda m: m.state)\n"):
        assert Types(_ix20).roots(_b, "sale.order.line").get("m") == "stock.move", _b
    assert "m" not in Types(_ix20).roots("foo(self.move_ids).filtered(lambda m: m.state)\n", "sale.order.line")
print("ok")

# sudo-param: a public route browsing an own record by an id from the URL with no check stays an ERROR; the checks core
# 20 enterprise does (frontdesk _verify_token, consteq of a secret, owner == user, membership in a relation) are quiet
from odoo_agent import verify_generic  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "x_desk")
    run(m, "models/desk.py", "class D(models.Model):\n    _name = 'x.desk'\n")
    HEAD = ["from odoo import http", "from odoo.http import request", "class C(http.Controller):",
            "    @http.route('/desk/<int:desk_id>/<string:token>', type='http', auth='public')",
            "    def desk(self, desk_id, token):", "        desk = request.env['x.desk'].sudo().browse(desk_id)"]
    ctl = os.path.join(m, "controllers", "main.py")

    def sp(extra):
        L = HEAD + extra
        run(m, "controllers/main.py", "\n".join(L) + "\n")
        return [g[0] for g in verify_generic.check_generic(None, ctl, L, set(range(1, len(L) + 1)), m, {}) if g[2] == "sudo-param"]
    assert sp(["        return desk.name"]) == [6]
    for check in ("        if not self._verify_token(desk, token):", "        if not consteq(desk.secret, token):",
                  "        if request.env.user != desk.user_id:", "        if request.env.user not in desk.member_ids:"):
        assert sp([check, "            return request.not_found()", "        return desk.name"]) == [], check
    # an owner link compared after the browse, the website visibility domain, a token handed to the next route
    assert sp(["        if desk.employee_id != me:", "            return {}", "        return desk.name"]) == []
    assert sp(["        desk = desk.filtered_domain(self._visible_domain())", "        return desk.name"]) == []
    assert sp(["        return request.redirect('/desk/%s/%s' % (desk.id, token))"]) == []
    assert sp(["        return desk.name"]) == [6], "a token only received is no check"
# a str body with HTML tags is escaped by message_post; a computed field fed by the same field of a related record of
# its model wants recursive=True; a meeting made for a record already brings its activity
import ast as _ast
from odoo_agent import verify_robustness as _vr
_src = """
class S(models.Model):
    _name = 'q.s'
    carry_to_id = fields.Many2one('q.s')
    state = fields.Selection([('a', 'A')], compute='_compute_state', store=True)

    @api.depends('carry_to_id.state')
    def _compute_state(self):
        pass

    def note(self):
        self.message_post(body='<p>Closed by <b>%s</b></p>' % self.env.user.name)
        self.message_post(body=Markup('<p>ok</p>'))
        self.message_post(body='<p>raw</p>', body_is_html=True)

    def book(self):
        self.env['calendar.event'].create({'name': 'Call', 'res_model_id': 1, 'res_id': self.id})
        self.activity_schedule('mail.mail_activity_data_todo')
"""
_t, _all = _ast.parse(_src), set(range(1, 40))
assert [f[2] for f in _vr.check_post_html(_all, _t)] == ["post-html"]
assert [f[2] for f in _vr.check_recursive_depends(_all, _t)] == ["recursive-depends"]
assert _vr.check_recursive_depends(_all, _ast.parse(_src.replace("store=True)", "store=True, recursive=True)"))) == []
assert [f[2] for f in _vr.check_meeting_activity(_all, _t, _src)] == ["meeting-activity"]
# opportunity_id alone makes no meeting activity (calendar needs res_model_id and res_id): the module's own is needed
_opp = _src.replace("'res_model_id': 1, 'res_id': self.id", "'opportunity_id': self.id")
assert _vr.check_meeting_activity(_all, _ast.parse(_opp), _opp) == []
# the activity only where no event was made is the other branch
_br = _src.replace("        self.env['calendar.event'].create(", "        event = self.env['calendar.event'].create(").replace(
    "        self.activity_schedule('mail.mail_activity_data_todo')",
    "        if not event:\n            self.activity_schedule('mail.mail_activity_data_todo')")
assert _vr.check_meeting_activity(_all, _ast.parse(_br), _br) == []
print("ok: sudo-param checks")

# post-html through a helper of the file or a local name (body=self._summary_html(), body = f"<p>{x}</p>")
_src = '''
class Call(models.Model):
    _name = 'x.call'

    def _summary_html(self):
        return '<p>%s</p><ul>%s</ul>' % (self.name, self.note)

    def _safe(self):
        return Markup('<p>%s</p>') % self.name

    def done(self, lead, text):
        lead.message_post(body=self._summary_html())
        lead.message_post(body=self._safe())
        body = f"<p>{self.name}</p>"
        lead.message_post(body=body)
        items = ''
        items += '<li>%s</li>' % self.name
        lead.message_post(body=items)
        lead.message_post(body=text)
        ok = Markup('<p>%s</p>') % self.name
        lead.message_post(body=ok)
'''
assert [f[0] for f in _vr.check_post_html(set(range(1, 30)), _ast.parse(_src))] == [12, 15, 18]
print("ok: post-html through helpers")

# calendar-naive: plan_days returns False when no working time is found: a read of its result on the next lines
# without a check is said (a build's `end.astimezone` one line down was missed); a checked result is quiet
with tempfile.TemporaryDirectory() as d:
    m = os.path.join(d, "x_mod")
    bad = ("class B(models.Model):\n    _name = 'x.cl'\n    def _due(self):\n"
           "        end = self.env.company.resource_calendar_id.plan_days(2, self.date_claimed)\n"
           "        self.d = end.astimezone(UTC)\n")
    p = os.path.join(m, "models", "b.py")
    os.makedirs(os.path.dirname(p))
    open(p, "w").write(bad)
    L = bad.splitlines()
    msg = [g[3] for g in verify_robustness.check_robustness(None, p, L, set(range(1, len(L) + 1)), m)
           if g[2] == "calendar-naive"]
    assert msg and "returns False" in msg[0], msg
    good = bad.replace("        self.d = end.astimezone(UTC)\n", "        if end:\n            self.d = end.astimezone(UTC)\n")
    open(p, "w").write(good)
    L = good.splitlines()
    assert not [g for g in verify_robustness.check_robustness(None, p, L, set(range(1, len(L) + 1)), m)
                if g[2] == "calendar-naive"]
print("ok: calendar-naive fix")

# check_company on a link to a model with no company (crm.stage): the field's domain reads company_id there and the
# view fails at install; a link to a company model (or one through its parents) is fine
from odoo_agent import verify_quality as _vq  # noqa: E402


class _CoIx:
    def q(self, sql, args=()):
        if "c.parents" in sql:
            return [('["product.template"]',)] if args[0] == "product.product" else []
        if "m.name in" in sql:
            return [(1,)] if "product.template" in args or "res.partner" in args else []
        return [(1,)]                                        # every model is known


_L = ["    stage_id = fields.Many2one('crm.stage', check_company=True, help='s')",
      "    product_id = fields.Many2one('product.product',",
      "                                 check_company=True, help='p')",
      "    partner_id = fields.Many2one('res.partner', check_company=True, help='p')"]
got = [(g[0], g[2]) for g in _vq.check_company_comodel(_CoIx(), "/m/models/x.py", _L, {1, 2, 3, 4}, None)]
assert got == [(1, "check-company")], got
print("ok: check_company on a model without company")

# job-calls-uncommitted: the advice follows the checkout (_commit_progress is 19+) and says how the test patches it
with tempfile.TemporaryDirectory() as d:
    for v, has in ((20, True), (18, False)):
        src = os.path.join(d, f"o{v}")
        os.makedirs(os.path.join(src, "odoo", "addons", "base", "models"))
        open(os.path.join(src, "odoo", "addons", "base", "models", "ir_cron.py"), "w").write(
            "class C:\n    def _commit_progress(self, processed=0):\n        pass\n" if has else "class C:\n    pass\n")
        adv = verify_robustness._commit_advice(type("Ix", (), {"src": src})())
        assert ("_commit_progress(1)" in adv) == has and "patch.object" in adv, adv
print("ok: commit advice per version")
