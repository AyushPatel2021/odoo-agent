"""Run: python3 tests/test_round7_quality.py  (round 7 of the core-sweep fixes, quality rules: the shapes Odoo's own
code uses on purpose stay quiet, the real mistake still fires)."""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_generic, verify_lint, verify_quality  # noqa: E402


def module(files, prefix="m_"):
    d = tempfile.mkdtemp(prefix=prefix, dir=os.environ["TMPDIR"])
    for rel, text in files.items():
        os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
        open(os.path.join(d, rel), "w").write(text)
    return d


class Ix:
    """an index holding the classes of one other module `base_m` of the same model (another file)."""
    def __init__(self, path, model="x.l"):
        self.path, self.model, self.depends = path, model, {"m_dep": ["base_m"]}
        tree = ast.parse(open(path).read())
        self.rows = []
        for c in (n for n in tree.body if isinstance(n, ast.ClassDef)):
            for st in c.body:
                if isinstance(st, ast.FunctionDef):
                    start = min([d.lineno for d in st.decorator_list] + [st.lineno])
                    self.rows.append(("base_m", path, st.name, "method", start, st.lineno, st.end_lineno))
                elif isinstance(st, ast.Assign) and isinstance(st.value, ast.Call):
                    self.rows.append(("base_m", path, st.targets[0].id, st.value.func.attr, st.lineno, st.lineno,
                                      st.end_lineno))

    def q(self, sql, args=()):
        if "c.parents" in sql:
            return []
        return self.rows if self.model in args else []


def dep(code, other=None, name="m_dep"):
    mod = os.path.join(tempfile.mkdtemp(dir=os.environ["TMPDIR"]), name)     # the index knows m_dep -> base_m
    os.makedirs(mod)
    ix = None
    if other:
        p = os.path.join(mod, "base.py")
        open(p, "w").write(other)
        ix = Ix(p)
    lines = code.split("\n")
    return [f[3] for f in verify_quality._stored_compute_depends(code, ast.parse(code), set(range(1, len(lines) + 1)),
                                                                {}, ix, mod) if f[2] == "depends"]


# ── depends: ORM triggers are transitive, across the model's classes ──
LINE = '''class L(models.Model):
    _name = 'x.l'
    qty = fields.Float()
    product_id = fields.Many2one('x.p')
    partner_id = fields.Many2one('x.r')
    method = fields.Selection([('a', 'A')], compute='_compute_method', store=True)
    bom_id = fields.Many2one('x.b', compute='_compute_bom', store=True, readonly=False)
    flag = fields.Boolean(compute='_compute_flag')
    total = fields.Float(compute='_compute_total', store=True)

    @api.depends({listed})
    def _compute_total(self):
        for line in self:
            line.total = line.qty * (2 if line.{read} else 1)
'''
# the compute methods and their @api.depends live in a dependency module (sale_stock _compute_qty_delivered_method)
BASE = '''class L(models.Model):
    _inherit = 'x.l'

    @api.depends('product_id')
    def _compute_method(self):
        pass

    @api.depends('product_id')
    def _compute_bom(self):
        pass

    @api.depends('partner_id.is_company')
    def _compute_flag(self):
        pass
'''
# the read field (product_id) is an input of a listed compute (method): covered (sale qty_to_invoice lists
# qty_delivered, whose method depends on product_id)
assert dep(LINE.format(listed="'qty', 'method'", read="product_id"), BASE) == []
assert dep(LINE.format(listed="'qty'", read="product_id"), BASE), "product_id read and nothing lists it: fires"
# a compute whose own triggers (from the other module) are listed: covered (crm email_normalized from email_from)
assert dep(LINE.format(listed="'qty', 'product_id'", read="method"), BASE) == []
assert dep(LINE.format(listed="'qty', 'product_id'", read="method")), "no index: the triggers are unknown, fires"
# ... unless the user can set it too (mrp bom_id readonly=False: a BoM switched by hand)
assert dep(LINE.format(listed="'qty', 'product_id'", read="bom_id"), BASE), "editable compute: fires"
# a dotted trigger is only covered by that path: listing partner_id misses a change of partner_id.is_company
# (l10n_es_reports mod349 invoice_type)
assert dep(LINE.format(listed="'qty', 'partner_id'", read="flag"), BASE), "partner_id.is_company not listed: fires"
assert dep(LINE.format(listed="'qty', 'partner_id.is_company'", read="flag"), BASE) == []
# @api.depends(lambda self: ...) is built at run time: unknown, quiet (social social_live_post.py)
assert dep(LINE.format(listed="lambda self: ['qty']", read="product_id"), BASE) == []
print("ok: depends: transitive both ways across classes; editable computes and dotted paths still fire")

ONCE = '''class P(models.Model):
    _name = 'x.p'
    name = fields.Char(compute='_compute_name', store=True)
    date = fields.Date()
    state = fields.Char()

    @api.depends('state')
    def _compute_name(self):
        for pay in self:
            if {guard}pay.state == 'paid':
                pay.name = self.env['ir.sequence'].next_by_code('x', sequence_date=pay.date)
'''
assert dep(ONCE.format(guard="not pay.name and ")) == [], "filled once while empty (account_payment _compute_name)"
assert dep(ONCE.format(guard="")), "recomputed every time from an unlisted date: fires"
LOOP = '''class Q(models.Model):
    _name = 'x.q'
    survey_id = fields.Many2one('x.s')
    is_page = fields.Boolean()
    page_id = fields.Many2one('x.q', compute='_compute_page', store=True)

    @api.depends({listed})
    def _compute_page(self):
        for question in self:
            question.page_id = question if question.is_page else False
'''
assert dep(LOOP.format(listed="'survey_id.question_ids.is_page'")) == [], "parent and back down (survey page_id)"
assert dep(LOOP.format(listed="'survey_id'")), "is_page not listed: fires"
assert dep(LOOP.format(listed="'survey_id'"), name="test_m") == [], "a test_* fixture module"
print("ok: depends: filled-once guard, parent-and-back path, test modules quiet")


# ── check-company ──
def cc(cls, base="models.Model", files=None):
    mod = module(files or {})
    code = f"class C({base}):\n    _name = 'x.c'\n" + "\n".join("    " + x for x in cls.split("\n")) + "\n"
    lines = code.split("\n")
    return [f for f in verify_quality.check_core_style(None, os.path.join(mod, "models", "x.py"), lines,
                                                       set(range(1, len(lines) + 1)), mod, {}) if f[2] == "check-company"]


CO = "company_id = fields.Many2one('res.company')"
assert cc(f"{CO}\njournal_id = fields.Many2one('account.journal')"), "a free link to another company's journal"
for kw in ("readonly=True", "compute='_compute_j'", "related='move_id.journal_id'"):
    # set by code, never picked (l10n_uy_edi document move_id, sale_subscription log origin_order_id)
    assert not cc(f"{CO}\njournal_id = fields.Many2one('account.journal', {kw})"), kw
VIEW = {"views/v.xml": '<odoo><field name="journal_id" domain="[(\'company_id\', \'=\', company_id)]"/></odoo>'}
assert not cc(f"{CO}\njournal_id = fields.Many2one('account.journal')", files=VIEW), "the form limits it (documents_account)"
assert cc(f"{CO}\njournal_id = fields.Many2one('account.journal')",
          files={"views/v.xml": '<odoo><field name="journal_id" domain="[(\'type\', \'=\', \'sale\')]"/></odoo>'})
# the module's views never let the user pick it (l10n_au super stream payment_id invisible="1"; isoc return_id
# in no view of a model that has views)
J = f"{CO}\njournal_id = fields.Many2one('account.journal')"
assert not cc(J, files={"views/v.xml": '<odoo><field name="journal_id" invisible="1"/></odoo>'})
assert not cc(J, files={"views/v.xml": '<odoo><field name="model">x.c</field><field name="name"/></odoo>'})
assert cc(J, files={"views/v.xml": '<odoo><field name="journal_id" invisible="1"/><field name="journal_id"/></odoo>'})
assert cc(J, files={"views/v.xml": '<odoo><field name="model">x.other</field></odoo>'}), "no view of x.c yet: fires"


class CoIx:
    """account.report: indexed, no company; res.partner: has one."""
    def q(self, sql, args=()):
        if "c.parents" in sql:
            return []
        if "m.name in" in sql:
            return [(1,)] if "res.partner" in args else []
        return [(1,)] if args and args[0] in ("account.report", "res.partner") else []


def cci(line, mod):
    code = f"class C(models.Model):\n    _name = 'x.c'\n    {CO}\n    {line}\n"
    lines = code.split("\n")
    return [f for f in verify_quality.check_core_style(CoIx(), os.path.join(mod, "models", "x.py"), lines,
                                                       set(range(1, len(lines) + 1)), mod, {}) if f[2] == "check-company"]


m = module({})
assert not cci("report_id = fields.Many2one('account.report')", m), "comodel without company (account_reports snapshot)"
assert not cci("rec_id = fields.Many2one('sale.unknown.model')", m), "a comodel the index does not know"
assert cci("partner_id = fields.Many2one('res.partner')", m), "helpdesk ticket partner_id shape keeps firing"
# _has_company reads the model's own class only, not another class of the same file (account_reports
# account_report.py: account.report next to lines that have company_id)
m2 = module({"models/r.py": "class R(models.Model):\n    _name = 'x.r'\n    name = fields.Char()\n\n\n"
                            "class RL(models.Model):\n    _name = 'x.rl'\n    company_id = fields.Many2one('res.company')\n"})


class NoIx:
    def q(self, sql, args=()):
        return []


assert verify_quality._has_company(NoIx(), "x.r", m2) is False
assert verify_quality._has_company(NoIx(), "x.rl", m2) is True
print("ok: check-company: readonly / computed / related links, view domains, company-less comodels quiet")


# ── broad-except: the try raises the caught class itself to skip an item ──
def be(body):
    return verify_quality._ignored_excepts(ast.parse(body), body.split("\n"))


SKIP = "for i in items:\n    try:\n        v = i.mapped('x')\n        if not v:\n            raise Exception\n" \
       "        out.append(v[0])\n    except Exception:\n        pass\n"
assert not be(SKIP), "hr_contract_salary submit: raise Exception as the skip signal"
assert be(SKIP.replace("            raise Exception\n", "            continue\n")), "a plain swallow still fires"
print("ok: broad-except: own raise as the skip signal quiet")


# ── day-of-month: month already compared ──
def dom(cond):
    code = f"class X:\n    def f(self, a, b):\n        if a.month == b.month:\n            if {cond}:\n                return 1\n"
    lines = code.split("\n")
    return [f for f in verify_quality.check_money_dates(None, "/m/models/x.py", lines, set(range(1, len(lines) + 1)),
                                                       "/m", {}) if f[2] == "day-of-month"]


assert not dom("a.day == b.day"), "same month, same day: one date (hr_payroll payslip run name)"
assert dom("a.day == c.day"), "another date's day: fires"
code = "class X:\n    def f(self, a, b):\n        if a.day != b.day:\n            return 1\n"
assert [f for f in verify_quality.check_money_dates(None, "/m/models/x.py", code.split("\n"), {1, 2, 3, 4}, "/m", {})
        if f[2] == "day-of-month"], "website_sale_renting pickup.day != return.day: fires"
print("ok: day-of-month: a day compared once the month matched quiet")


# ── group-recipients ──
def gr(line, body=""):
    m = verify_lint.GROUP_USERS.search(line)
    return verify_lint._sends_to_group(line, m, line + "\n" + body)


SEND = "rec.message_post(partner_ids=users.partner_id.ids)"
assert gr("users = self.env.ref('account.group_account_manager').user_ids", SEND)
assert not gr("self.env.ref('account.group_account_user').all_user_ids._bus_send('x', {})", SEND), "refresh signal"
assert not gr("ids = self.env.ref('helpdesk.group_helpdesk_user').users.ids",
              "def _compute_domain_user_ids(self):\n    t.domain_user_ids = ids + t.team_id.message_partner_ids.user_ids.ids")
print("ok: group-recipients: bus refresh and computes quiet")


# ── loop-query: records people make one by one; an ORM override is no job helper ──
def lq(body, extra=""):
    mod = module({"data/cron.xml": '<odoo><record id="c" model="ir.cron"><field name="code">'
                                   'model._cron_run()</field></record></odoo>'})
    code = "class X:\n    def _cron_run(self):\n" + "\n".join("        " + x for x in body.split("\n")) + "\n" + extra
    lines = code.split("\n")
    return [f for f in verify_generic.check_generic(None, os.path.join(mod, "models", "x.py"), lines,
                                                    set(range(1, len(lines) + 1)), mod, {}) if f[2] == "loop-query"]


assert not lq("for mailing in self.search([]):\n    self.env['l.t'].search([('m', '=', mailing.id)])")
assert lq("for employee in self.search([]):\n    self.env['l.t'].search([('e', '=', employee.id)])")
WRITE = "    def write(self, vals):\n        for rental in self:\n            self.env['x.r'].search([('e', '=', rental.id)])\n"
assert not lq("self.search([]).write({'state': 'close'})", WRITE), "write() serves every caller (l10n_hk rental)"
assert lq("self.search([])._close()", WRITE.replace("def write(self, vals)", "def _close(self)")), "a job helper fires"
print("ok: loop-query: campaign / return / export loops and ORM overrides quiet")


# ── working-days: only a deadline added to a start date ──
def wd(line):
    mod = module({"data/f.xml": "<odoo><field name='x'>Reminder (working days)</field></odoo>"})
    code = f"class X:\n    def f(self, company, today, d):\n        {line}\n"
    lines = code.split("\n")
    return [f for f in verify_generic.check_generic(None, os.path.join(mod, "models", "x.py"), lines,
                                                    set(range(1, len(lines) + 1)), mod, {}) if f[2] == "working-days"]


assert wd("rec.date_deadline = today + timedelta(days=company.reminder_delay)"), "a due date in calendar days"
assert wd("self.activity_schedule(date_deadline=today + timedelta(days=company.followup_days))")
for quiet in ("start = (today - timedelta(days=company.timesheet_mail_delay + 1)) + relativedelta(day=1)",  # timesheet_grid
              "week_start = today - timedelta(days=today.weekday())",
              "stood_on = d + timedelta(days=days_after)",                                            # hr_leave
              "dates = carrier._search(today, today + timedelta(days=max_range_days + 30))"):          # website_sale
    assert not wd(quiet), quiet
print("ok: working-days: calendar windows, week starts, horizons quiet; a due date still fires")


# ── html-outside: the real type of what is sent ──
def ho(body, extra_fields=""):
    mod = module({"models/m.py": "class M(models.Model):\n    _name = 'x.m'\n    description = fields.Html()\n"
                                 "    error = fields.Html()\n"})
    code = ("class W(models.TransientModel):\n    _name = 'x.w'\n" + extra_fields
            + "    def go(self):\n        r = requests.post('https://x', data={'d': 1})\n"
            + "\n".join("        " + x for x in body.split("\n")) + "\n")
    open(os.path.join(mod, "models", "w.py"), "w").write(code)      # the module's field defs are read from disk
    lines = code.split("\n")
    return [f for f in verify_quality.check_data_integrity(None, os.path.join(mod, "models", "w.py"), lines,
                                                           set(range(1, len(lines) + 1)), mod, {}) if f[2] == "html-outside"]


assert ho("payload = {'text': rec.description}"), "an Html field sent as is"
assert not ho("_logger.error('failed %s', r.text)"), "a logger method, not the Html field (mail gif.py)"
assert not ho("return r.error"), "an attribute of the response"
assert not ho("payload = {'d': self.description}", "    description = fields.Char()\n"), "own Char field (l10n_dk)"
print("ok: html-outside: logger calls, response attributes, same-name Char fields quiet")


# ── lossy-number: an identifier cleaned to digits is no amount ──
def ln_(line):
    code = f"class X:\n    def f(self):\n        v = {line}\n        return int(v)\n"
    lines = code.split("\n")
    return [f for f in verify_quality.check_money_dates(None, "/m/models/x.py", lines, set(range(1, len(lines) + 1)),
                                                       "/m", {}) if f[2] == "lossy-number"]


assert ln_("re.sub('[^0-9]', '', self.amount_text)"), "an amount typed as text: fires"
for quiet in ("re.sub('[^0-9]', '', self.vat)", "re.sub(r'[^0-9a-zA-Z]', '', normalized)",
              "re.sub('[^A-Z0-9]', '', country_identifier)"):
    assert not ln_(quiet), quiet
print("ok: lossy-number: vat / identifiers quiet")


# ── config: config_parameter of THIS field, not the next one ──
from odoo_agent import verify_module  # noqa: E402


class CfgIx:
    src = "/nonexistent"

    def q(self, sql, args=()):
        return []


def cfg(body):
    code = "class S(models.TransientModel):\n    _inherit = 'res.config.settings'\n" + body
    lines = code.split("\n")
    verify_module._config_types = lambda src: {"boolean", "char", "integer"}
    return [f for f in verify_module.check_config(CfgIx(), lines, set(range(1, len(lines) + 1))) if f[2] == "config"]


assert not cfg("    bg = fields.Image(related='company_id.bg', readonly=False)\n"
               "    x = fields.Char(config_parameter='m.x')\n"), "a related Image above a config_parameter Char"
assert cfg("    bg = fields.Image(config_parameter='m.bg')\n"), "an Image with config_parameter still fires"
print("ok: config: the field's own keywords only")
