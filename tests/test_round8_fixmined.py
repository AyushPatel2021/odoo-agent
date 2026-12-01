"""Run: python3 tests/test_round8_fixmined.py  (round 8: checks learned from Odoo's own [FIX] commits. For each rule the
code before a real fix fires, the code after it is quiet, and correct code is quiet.)"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent.verify_fixmined import check_fixmined  # noqa: E402

HEAD = "from odoo import api, fields, models\n\n\n"


def run(body, rule, moddir=None, path="/x/m/models/a.py"):
    text = HEAD + body
    lines = text.split("\n")
    found = check_fixmined(None, path, lines, range(1, len(lines) + 1), ast.parse(text), moddir)
    return [lines[ln - 1].strip() for ln, _lvl, r, _m in found if r == rule]


# ── create-self-records: base_vat res_partner.py (19), self passed where the created records are meant ──
VAT = """class ResPartner(models.Model):
    _inherit = 'res.partner'

    @api.model_create_multi
    def create(self, vals_list):
        res = super().create(vals_list)
        if self.env.context.get('import_file'):
            self.env.remove_to_compute(self._fields['vies_valid'], {})
        return res
"""
assert run(VAT.format("self"), "create-self-records") == ["self.env.remove_to_compute(self._fields['vies_valid'], self)"]
assert run(VAT.format("res"), "create-self-records") == []
loops = """class A(models.Model):
    _name = 'x.a'

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        for rec in self:
            rec.name = 'x'
        self._compute_total()
        vals_list[0]['ref'] = self._compute_reference('x')
        self.with_context(a=1).browse(records.ids)._compute_total()
        return records
"""
assert run(loops, "create-self-records") == ["for rec in self:", "self._compute_total()"]
# write() is not create: self is the records there
assert run(VAT.format("self").replace("@api.model_create_multi\n    def create(self, vals_list)",
                                      "def write(self, vals_list)"), "create-self-records") == []
print("ok: create-self-records")

# ── env-company-record: hr_expense_extract hr_expense.py (19, c9ac0b7c80) ──
EXP = """class HrExpense(models.Model):
    _name = 'hr.expense'
    company_id = fields.Many2one('res.company')

    def _autosend_for_digitization(self):
{}
"""
before = ("        if self.env.company.expense_extract_show_ocr_option_selection == 'auto_send':\n"
          "            self.filtered('extract_can_show_send_button')._send_batch_for_digitization()")
after = ("        self.filtered(lambda e:\n"
         "            e.company_id.expense_extract_show_ocr_option_selection == 'auto_send'\n"
         "            and e.extract_can_show_send_button\n"
         "        )._send_batch_for_digitization()")
# the setting is a field this module adds to res.company (hr_expense_extract res_company.py)
xmod = tempfile.mkdtemp()
os.makedirs(os.path.join(xmod, "models"))
open(os.path.join(xmod, "models", "res_company.py"), "w").write(
    HEAD + "class ResCompany(models.Model):\n    _inherit = 'res.company'\n\n"
    "    expense_extract_show_ocr_option_selection = fields.Selection([('auto_send', 'Auto')])\n")


def exp(body, **kw):
    return run(body, "env-company-record", xmod, **kw)


assert exp(EXP.format(before)) == [
    "if self.env.company.expense_extract_show_ocr_option_selection == 'auto_send':"]
assert exp(EXP.format(after)) == []
# quiet: a fallback for records without a company, a model with no company_id, a default
fallback = "        return (self.company_id or self.env.company).expense_extract_show_ocr_option_selection"
assert exp(EXP.format(fallback)) == []
assert exp(EXP.format(before).replace("    company_id = fields.Many2one('res.company')\n", "")) == []
assert exp(EXP.format(before).replace("def _autosend_for_digitization", "def _default_mode")) == []
# base's own company fields (currency_id, country_id): the active company is often what is meant
assert exp(EXP.format(before.replace("expense_extract_show_ocr_option_selection", "currency_id"))) == []
# the value used as data (a calendar for a planning view), not as a switch: quiet
calendar = "        cal = self.env.company.expense_extract_show_ocr_option_selection\n        self.filtered('x').write({'m': cal})"
assert exp(EXP.format(calendar)) == []
# a caller that sets the company on purpose: invoices.with_company(company)._autosend_for_digitization()
caller = EXP.format(before) + "\n    def go(self, company):\n        self.with_company(company)._autosend_for_digitization()\n"
assert exp(caller) == []
print("ok: env-company-record")

# ── param-no-sudo: l10n_fr_pdp account_edi_proxy_user.py (18, 76cfc85c51) ──
PDP = """class AccountEdiProxyClientUser(models.Model):
    _inherit = 'account_edi_proxy_client.user'

    def _get_iap_params(self, company):
        return {{
            'dbuuid': company.env['ir.config_parameter']{}.get_param('database.uuid'),
        }}
"""
assert run(PDP.format(""), "param-no-sudo") == ["'dbuuid': company.env['ir.config_parameter'].get_param('database.uuid'),"]
assert run(PDP.format(".sudo()"), "param-no-sudo") == []
via_var = """class A(models.Model):
    _name = 'x.a'

    def go(self):
        ICP = self.env['ir.config_parameter']
        su = self.env['ir.config_parameter'].sudo()
        return ICP.get_param('database.uuid'), su.get_param('database.uuid')

    def _cron_go(self):
        return self.env['ir.config_parameter'].get_param('database.uuid')

    def _own(self):
        return self.env['ir.config_parameter'].get_param('my_module.batch_size')
"""
assert run(via_var, "param-no-sudo") == ["return ICP.get_param('database.uuid'), su.get_param('database.uuid')"]
settings = """class S(models.TransientModel):
    _inherit = 'res.config.settings'

    def get_values(self):
        return self.env['ir.config_parameter'].get_param('web.base.url')
"""
assert run(settings, "param-no-sudo") == []
print("ok: param-no-sudo")

# ── sequence-default-company: delivery_dhl_rest dhl_request.py + data xml (18, e330341f0e) ──
mod = tempfile.mkdtemp()
os.makedirs(os.path.join(mod, "data"))
SEQ = """<odoo><data noupdate="1">
    <record id="seq_ci" model="ir.sequence">
        <field name="name">Commercial invoice</field>
        <field name="code">delivery_dhl_rest.commercial_invoice</field>{}
    </record>
</data></odoo>"""
DHL = """class DHLProvider(models.Model):
    _name = 'x.dhl'

    def _get_number(self, carrier):
        return carrier.env['ir.sequence'].sudo().next_by_code('delivery_dhl_rest.commercial_invoice')
"""
open(os.path.join(mod, "data", "dhl.xml"), "w").write(SEQ.format(""))
assert run(DHL, "sequence-default-company", mod) == [
    "return carrier.env['ir.sequence'].sudo().next_by_code('delivery_dhl_rest.commercial_invoice')"]
open(os.path.join(mod, "data", "dhl.xml"), "w").write(SEQ.format('\n        <field name="company_id" eval="False"/>'))
assert run(DHL, "sequence-default-company", mod) == []
# a code this module does not define: nothing to say
assert run(DHL.replace("delivery_dhl_rest.commercial_invoice", "sale.order"), "sequence-default-company", mod) == []
print("ok: sequence-default-company")
