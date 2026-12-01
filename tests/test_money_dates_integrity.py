"""Run: python3 tests/test_money_dates_integrity.py
Checks the money / dates, data integrity, guideline and core style rules on bad lines and their good twins (fake Odoo 20
checkout).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-check")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


BAD = '''from odoo import Command, _, api, fields, models
from markupsafe import Markup
import re
import requests
class S(models.Model):
    _name = 'x.statement'
    _description = 's'
    _inherit = ['mail.thread']
    company_id = fields.Many2one('res.company', help='c')
    partner_id = fields.Many2one('res.partner', help='p')
    state = fields.Selection([('a', 'A')], help='s')
    amount = fields.Float(help='a')
    total = fields.Float(compute='_compute_total', store=True, help='t')
    note = fields.Html(help='n')
    @api.depends('partner_id')
    def _compute_total(self):
        for rec in self:
            rec.total = rec.amount * 2
    def close(self):
        if fields.Date.today().day == 5:
            self.env['account.move'].create({'move_type': 'in_invoice', 'amount': self.total})
    def parse(self, text):
        return float(re.sub(r'[^0-9.]', '', text))
    def notes(self, answer):
        self.note = Markup('<p>x</p>') + '<b>' + answer
    def append(self, lead, text):
        lead.description = (lead.description or '') + text
    def push(self):
        requests.post('https://x', json={'notes': self.note})
    def follow(self, callback_date):
        self.activity_schedule('mail.mail_activity_data_todo', date_deadline=fields.Date.today())
    def _cron_loop(self):
        for p in self.partner_id:
            self.env['res.partner'].search([('parent_id', '=', p.id)])
    def tr(self, n):
        try:
            return _("Claim %s" % n)
        except:
            pass
    def lines(self):
        self.write({'line_ids': [(0, 0, {'name': 'x'})]})
class T(models.Model):
    _name = 'x.payout.statement'
    _description = 'o'
    date = fields.Date(default=fields.Date.context_today, help='d')
'''
GOOD = '''from odoo import Command, _, api, fields, models
from odoo.tools import html2plaintext
from markupsafe import Markup
import requests
class S(models.Model):
    _name = 'x.statement'
    _description = 's'
    _inherit = ['mail.thread']
    _check_company_auto = True
    company_id = fields.Many2one('res.company', help='c')
    partner_id = fields.Many2one('res.partner', check_company=True, help='p')
    state = fields.Selection([('a', 'A')], copy=False, tracking=True, help='s')
    amount = fields.Float(help='a')
    total = fields.Float(compute='_compute_total', store=True, help='t')
    note = fields.Html(help='n')
    @api.depends('amount')
    def _compute_total(self):
        for rec in self:
            rec.total = rec.amount * 2
    def close(self):
        if self.total <= 0:
            return
        if fields.Date.today().day >= 5:
            self.env['account.move'].create({'move_type': 'in_invoice', 'amount': self.total})
    def notes(self, answer):
        self.note = Markup('<p>%s</p>') % answer
    def append(self, lead, text):
        lead.description = (lead.description or '') + Markup('<p>%s</p>') % text
    def push(self):
        requests.post('https://x', json={'notes': html2plaintext(self.note)})
    def follow(self, callback_date):
        self.activity_schedule('mail.mail_activity_data_todo', date_deadline=callback_date)
    def tr(self, n):
        return _('Claim "%(n)s" done', n=n)
    def lines(self):
        self.write({'line_ids': [Command.create({'name': 'x'})]})
'''
GOOD_PERIOD = '''from odoo import fields, models
class T(models.Model):
    _name = 'x.payout.statement'
    _description = 'o'
    date = fields.Date(default=fields.Date.context_today, help='d')
    date_from = fields.Date(help='f')
'''

with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    for name, model in (("res_partner", "res.partner"), ("res_company", "res.company"), ("account_move", "account.move")):
        write(src, f"odoo/addons/base/models/{name}.py",
              f"from odoo import fields, models\nclass M(models.Model):\n    _name = '{model}'\n    name = fields.Char()\n"
              # res.partner has a company (check-company only names links to models that have one)
              + ("    company_id = fields.Many2one('res.company')\n" if model == "res.partner" else ""))
    write(src, "skills/odoo-guidelines/SKILL.md", "# Odoo addon guidelines\n")
    outs = {}
    for kind, code in (("bad", BAD), ("good", GOOD)):
        proj = os.path.join(src, "project_20", kind)
        write(proj, "m/__manifest__.py", "{'name': 'm', 'depends': ['base']}\n")
        write(proj, "m/__init__.py", "from . import models\n")
        write(proj, "m/models/__init__.py", "from . import s\n")
        write(proj, "m/models/s.py", code)
        if kind == "good":
            write(proj, "m/models/__init__.py", "from . import s, t\n")
            write(proj, "m/models/t.py", GOOD_PERIOD)
        for c in (["init", "-q"], ["add", "-A"]):
            subprocess.run(["git", *c], cwd=proj, check=True)
        env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))
        outs[kind] = subprocess.run([sys.executable, TOOL], cwd=proj, env=env, capture_output=True, text=True).stdout
    b, g = outs["bad"], outs["good"]
    for rule in ("negative-move", "day-of-month", "lossy-number", "activity-date", "html-concat", "html-outside",
                 "depends", "search-in-loop", "one-model", "check-company", "state-field", "command", "broad-except",
                 "translation", "period-doc"):
        assert f"[{rule}]" in b, (rule, b)
        assert f"[{rule}]" not in g, (rule, g)
print("ok")
