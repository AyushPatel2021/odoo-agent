"""Run: python3 tests/test_round6_fix_quality.py  (round 6 of the core-sweep fixes, quality rules: the shapes Odoo's
own code uses on purpose stay quiet, the real mistake still fires)."""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_generic, verify_lint, verify_module, verify_quality  # noqa: E402


def module(files, prefix="m_"):
    d = tempfile.mkdtemp(prefix=prefix, dir=os.environ["TMPDIR"])
    for rel, text in files.items():
        os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
        open(os.path.join(d, rel), "w").write(text)
    return d


def rules(fn, code, name, mod=None):
    mod = mod or module({"data/cron.xml": '<odoo><record id="c" model="ir.cron"><field name="code">'
                                          'model._cron_run()</field></record></odoo>'})
    lines = code.split("\n")
    path = os.path.join(mod, "models", "x.py")
    return [f for f in fn(None, path, lines, set(range(1, len(lines) + 1)), mod, {}) if f[2] == name]


# ── loop-query / search-in-loop ──
JOB = "class X:\n    def _cron_run(self):\n{body}"


def job(body):
    return JOB.format(body="\n".join("        " + x for x in body.split("\n")))


def both(code):
    return {f[2] for f in rules(verify_generic.check_generic, code, "loop-query")
            + rules(verify_quality.check_data_integrity, code, "search-in-loop")}


# real (hr_presence _check_presence): one search per employee of a search result
REAL = "employees = self.env['hr.employee'].search([])\nfor employee in employees:\n" \
       "    self.env['res.users.log'].search([('create_uid', '=', employee.user_id.id)])"
assert both(job(REAL)) == {"loop-query", "search-in-loop"}, both(job(REAL))
assert both(job("for move in self:\n    self.env['x.y'].search([('move_id', '=', move.id)])")) == {"loop-query", "search-in-loop"}
for quiet in (
        # an outside service's payload (l10n_ke_edi_oscu `for purchase in data['saleList']`)
        "data = resp.json()\nfor purchase in data['saleList']:\n    self.env['x.y'].search([('n', '=', purchase['n'])])",
        "for res in result.get('reveal_data', []):\n    self.env['x.y'].search([('ip', '=', res['ip'])])",
        # grouped ids (ai_embedding `for res_model, res_ids in ids_per_model.items()`)
        "for model, ids in groups.items():\n    self.env[model].search([('id', 'in', ids)])",
        # a small configuration set (planning_recurrency `for company in companies`)
        "for company in self.env['res.company'].search([]):\n    self.search([('company_id', '=', company.id)])",
        # one model per turn (base_automation `self.env[automation.model_name].search(domain)`)
        "for rule in self.search([]):\n    self.env[rule.model_name].search([('x', '=', rule.id)])",
        # one user per turn (timesheet_grid `.with_user(user).search(...)`)
        "for user in self.env['res.users'].search([]):\n    self.env['x.y'].with_user(user).search([('u', '=', user.id)])",
        # a paged cursor (event_crm `('id', '>', last), limit=batch`)
        "for req in self.search([]):\n    self.env['x.y'].search([('r', '=', req.id), ('id', '>', req.last_id)], limit=50)",
        # re.search is no query
        "for err in self.search([]):\n    re.search('token', err.name)"):
    assert both(job(quiet)) == set(), (quiet, both(job(quiet)))
print("ok: loop-query / search-in-loop: payload, pairs, config sets, per model / user, paged cursor quiet")


# ── number-parse ──
def np(line):
    return rules(verify_generic.check_generic, f"class X:\n    def f(self, answer, kwargs):\n        return {line}\n",
                 "number-parse")


assert np("float(answer.replace(',', '.'))"), "free text read with a decimal comma"
assert np("float(kwargs['amount'].replace(',', '.'))"), "a request field stays free text"
assert np("int(re.sub(r'[^0-9]', '', answer))"), "re.sub of every non-digit drops units"
for quiet in ("'%s' % format(int(n), ',d').replace(',', '.')",                 # formats a number (l10n_cl res_partner)
              "int(re.sub(r'\\s', '', kwargs['totp_token']))",                  # whitespace of a code (auth_totp)
              "int(re.sub(r'^\\D{2}', '', vat) or 0)",                          # a country prefix (account partner)
              "float(listrow[11].replace(',', '.'))",                           # a cell of a fixed format (FEC)
              "float(rate_el.text.replace(',', '.'))",                          # an XML feed (currency_rate_live)
              "float((record.get(key, '') or '0.0').replace(',', '.'))"):       # a parsed record (FEC import)
    assert not np(quiet), quiet
# the file writes the decimal comma itself (l10n_it_xml_export tax_report.py)
assert not rules(verify_generic.check_generic, "class X:\n    def f(self, val):\n        return float(val.replace(',', '.'))\n"
                 "    def g(self, t):\n        return f'{t:.2f}'.replace('.', ',')\n", "number-parse")
print("ok: number-parse: formats, codes, fixed machine formats quiet; free text still fires")


# ── all-history ──
def hist(domain):
    return rules(verify_generic.check_generic, job(f"self.env['account.move'].search({domain})"), "all-history")


assert hist("[('move_type', '=', 'out_invoice')]"), "every invoice ever, each run"
assert not hist("[('l10n_pl_edi_status', '=', 'sent')]"), "a pending status: records leave it once handled"
assert hist("[('cart_recovery_email_sent', '=', False)]"), "old records all have the flag False: no bound"
assert not rules(verify_generic.check_generic, job("domain = [('state', '!=', 'posted'), ('date', '>=', start)]\n"
                                                   "self.env['account.move'].search(domain)"), "all-history")
assert rules(verify_generic.check_generic, job("domain = [('move_type', '=', 'out_invoice')]\n"
                                               "self.env['account.move'].search(domain)"), "all-history")
print("ok: all-history: pending state / variable domain with a date quiet; an unbounded domain still fires")


# ── check-company ──
def cc(cls, base="models.Model", mod=None):
    code = f"class C({base}):\n    _name = 'x.c'\n" + "\n".join("    " + x for x in cls.split("\n")) + "\n"
    return rules(verify_quality.check_core_style, code, "check-company", mod or module({}))


CO = "company_id = fields.Many2one('res.company')"
assert cc(f"{CO}\njournal_id = fields.Many2one('account.journal')"), "a free link to another company's journal"
assert not cc(f"{CO}\njournal_id = fields.Many2one('account.journal')", "models.TransientModel"), "a wizard"
assert not cc("company_id = fields.Many2one('res.company', related='journal_id.company_id')\n"
              "journal_id = fields.Many2one('account.journal')"), "the company follows the link"
assert not cc(f"{CO}\njournal_id = fields.Many2one('account.journal', check_company=True)"), "limited per field"
assert not cc(f"{CO}\njournal_id = fields.Many2one('account.journal', domain=\"[('company_id', '=', company_id)]\")")
assert cc(f"{CO}\npartner_id = fields.Many2one('res.partner')"), "a company's own partner can be linked from another"
assert not cc(f"{CO}\njournal_id = fields.Many2one('account.journal')", mod=module({}, "test_")), "a test module"
msg = cc(f"{CO}\njournal_id = fields.Many2one('account.journal', check_company=True)\n"
         "account_id = fields.Many2one('account.account')")
assert msg and "(account_id)" in msg[0][3], msg
print("ok: check-company: wizards, related company, limited links, test modules quiet")


# ── broad-except ──
def be(body):
    code = "class X:\n    def f(self):\n" + "\n".join("        " + x for x in body.split("\n")) + "\n"
    return rules(verify_quality.check_core_style, code, "broad-except", module({}))


assert be("try:\n    self.do()\nexcept:\n    pass"), "swallowed"
assert be("try:\n    self.do()\nexcept Exception:\n    continue"), "swallowed"
for quiet in ("try:\n    self.do()\nexcept:\n    raise UserError('bad file')",                    # reported
              "try:\n    self.do()\nexcept:\n    _logger.error('x')",                              # logged
              "try:\n    self.do()\nexcept Exception:  # noqa: BLE001\n    pass",                  # justified marker
              "try:\n    self.do()\nexcept Exception:  # pylint: disable=W0718\n    pass",
              "try:\n    self.do()\nexcept OperationalError:\n    raise\nexcept Exception:\n    pass",  # web_studio
              "try:\n    value = round(float(value), 2)\nexcept:\n    pass"):                       # one conversion
    assert not be(quiet), quiet
print("ok: broad-except: handled, justified, OperationalError first, one conversion quiet")


# ── day-of-month ──
def dom(cond):
    return rules(verify_quality.check_money_dates, f"class X:\n    def f(self, d, e):\n        return {cond}\n",
                 "day-of-month", module({}))


assert dom("d.day == self.company_id.close_day"), "a fixed day from a setting"
for quiet in ("d.day == 1", "1 == d.day and e.month == 3",
              "d.day != date_utils.end_of(d, 'month').day",
              "d.day == \\\n            calendar.monthrange(d.year, d.month)[1]"):
    assert not dom(quiet), quiet
print("ok: day-of-month: the 1st / the real last day quiet; a fixed day still fires")


# ── digit-selection ──
def ds(src):
    return verify_lint._number_choice(ast.parse(src).body[0].value.elts)


assert ds("[('1', '1 month'), ('3', '3 months'), ('12', '12 months')]")
assert ds("[('0', '0 %'), ('50', '50 %'), ('100', '100 %')]")
assert not ds("[('1', 'Months'), ('12', 'Years')]")                            # named options (account_asset)
assert not ds("[('01', '01 - National'), ('02', '02 - Provincial')]")          # leading zero: a code list (l10n_ar)
assert not ds("[('404', '404 Not Found'), ('301', '301 Moved permanently')]")  # website_rewrite
assert not ds("[('1', _('Unhappy')), ('5', _('Happy'))]")                      # im_livechat rating
print("ok: digit-selection: code lists and named options quiet; a pick among numbers still fires")


# ── group-recipients ──
def gr(line, body=""):
    m = verify_lint.GROUP_USERS.search(line)
    return verify_lint._sends_to_group(line, m, line + "\n" + body)


SEND = "rec.message_post(partner_ids=users.partner_id.ids)"
assert gr("users = self.env.ref('account.group_account_manager').user_ids", SEND)
assert not gr("users = self.env.ref('account.group_account_manager').user_ids", "return users.ids")   # nothing sent
assert not gr("if group.user_ids:", SEND)                                          # a test (helpdesk_timesheet)
assert not gr("self.env.ref('x.group_officer').user_ids = [(3, uid)]", SEND)        # changes the group (hr_attendance)
assert not gr("interviewers = self - recruitment_group.users", SEND)               # set arithmetic (hr_recruitment)
assert not gr("internal = self.env.ref('base.group_user').users & self", SEND)
print("ok: group-recipients: tests, group changes, set arithmetic, no sending quiet")


# ── model-name-taken ──
def inh(src):
    cls = ast.parse(src).body[0]
    return verify_module._inherits_itself(cls, "event.event")


assert inh("class E:\n    _name = 'event.event'\n    _inherit = [\n        'event.event',\n        'website.seo.metadata',\n    ]")
assert inh("class E:\n    _name = 'event.event'\n    _inherit = _name")
assert not inh("class E:\n    _name = 'event.event'\n    _inherit = ['mail.thread']")
print("ok: model-name-taken: _inherit over several lines / = _name is an extension")
