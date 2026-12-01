"""Run: python3 tests/test_round10_ex_q.py  (round 10: access-group, security, check-company, depends: the shapes Odoo's
own code uses on purpose stay quiet, the real mistake still fires)."""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_access, verify_quality, verify_rights  # noqa: E402
from odoo_agent.index import Index  # noqa: E402


def write(root, files):
    for rel, text in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(text)


def grp(xid, implied=()):
    imp = "".join(f"Command.link(ref('{i}')), " for i in implied)
    return (f'<record id="{xid}" model="res.groups"><field name="name">{xid}</field>'
            + (f'<field name="implied_ids" eval="[{imp}]"/>' if implied else "") + "</record>\n")


def model(name, body="    x = fields.Char()\n", kind="Model"):
    return f"from odoo import fields, models\n\n\nclass C(models.{kind}):\n    _name = '{name}'\n{body}"


def form(on, buttons):
    return (f'<odoo><record id="v" model="ir.ui.view"><field name="model">{on}</field><field name="arch" type="xml">\n'
            f'<form><header>{buttons}</header></form></field></record></odoo>\n')


# ── access-group: superuser env, entries gated on the right, admin-only screens, wizard openers ──
methods = {("app.doc", "a"): "def a(self):\n    self.sudo().env['m.thing'].create({})\n",
           ("app.doc", "b"): "def b(self):\n    self.env['m.thing'].create({})\n",
           ("app.doc", "c"): "def c(self):\n    T = self.sudo().env['m.thing']\n    T.create({})\n"}
# hr_recruitment_sign 20 validate_signature: self.sudo().env['sign.request'].create(...)
assert verify_rights._writes("app.doc", "a", methods) == set()
assert verify_rights._writes("app.doc", "c", methods) == set()
assert verify_rights._writes("app.doc", "b", methods) == {("m.thing", "c")}, "the user's own env still counts"
print("ok: access-group: self.sudo().env['x'] is the superuser env")

HEAD = "id,name,model_id,group_id/id,operation,domain\n"
src = tempfile.mkdtemp()
write(src, {
    "odoo-bin": "", "odoo/release.py": "version_info = (20, 0, 0, 'final', 0, '')\n",
    "odoo/addons/base/__manifest__.py": "{'name': 'base', 'depends': []}",
    "odoo/addons/base/models/res_partner.py": model("res.partner"),
    "odoo/addons/base/models/res_config.py": model("res.config.settings", kind="TransientModel"),
    "odoo/addons/base/security/base_groups.xml": "<odoo>" + grp("group_user") + grp("group_system") + "</odoo>\n",
    "odoo/addons/base/security/ir.access.csv": HEAD + "s,s,res.config.settings,base.group_system,cru,\n",
    "addons/app/__manifest__.py": "{'name': 'app', 'depends': ['base']}",
    "addons/app/models/app_doc.py": model("app.doc"),
    "addons/app/security/app_security.xml": "<odoo>" + grp("group_app_user", ["base.group_user"])
                                            + grp("group_app_manager", ["app.group_app_user"]) + "</odoo>\n",
    "addons/app/security/ir.access.csv": HEAD + "d,d,app.doc,app.group_app_user,ru,\n"
                                                "dm,dm,app.doc,app.group_app_manager,crud,\n",
    "addons/app/views/app_views.xml": (
        '<odoo><record id="act_doc" model="ir.actions.act_window"><field name="name">D</field>'
        '<field name="res_model">app.doc</field></record>\n'
        '<menuitem id="menu_root" name="App" groups="app.group_app_user">\n'
        '    <menuitem id="menu_doc" name="Docs" action="act_doc"/>\n</menuitem></odoo>\n'),
    "addons/m/__manifest__.py": "{'name': 'm', 'depends': ['app']}",
    "addons/m/models/m_thing.py": model("m.thing") + "\n\nclass W(models.TransientModel):\n    _name = 'm.wiz'\n"
                                  "    x = fields.Char()\n",
    "addons/m/models/m_doc.py": ("from odoo import models\n\n\nclass D(models.Model):\n    _inherit = 'app.doc'\n\n"
                                 "    def action_open(self):\n        self.env['m.thing'].create({})\n\n\n"
                                 "class S(models.TransientModel):\n    _inherit = 'res.config.settings'\n\n"
                                 "    def action_open(self):\n        self.env['m.thing'].create({})\n"),
    "addons/m/security/ir.access.csv": HEAD + "t,t,m.thing,app.group_app_user,r,\nu,u,m.thing,app.group_app_manager,crud,\n",
})
ix = Index(src, [os.path.join(src, "odoo", "addons"), os.path.join(src, "addons")], quiet=True)
M = os.path.join(src, "addons", "m")


def ag(text):
    write(M, {"views/v.xml": text})
    lines = text.split("\n")
    return [f for f in verify_rights.check_button_groups(ix, os.path.join(M, "views/v.xml"), lines,
                                                         set(range(1, len(lines) + 1)), M, {}) if f[2] == "access-group"]


BTN = '<button name="action_open" type="object" groups="app.group_app_user"/>'
assert ag(form("app.doc", BTN)), "a user group without the right still fires"
# spreadsheet_dashboard_documents 20: the entry is offered only when env['spreadsheet.dashboard'].has_access('create')
write(M, {"models/m_gate.py": "from odoo import models\n\n\nclass G(models.Model):\n    _inherit = 'app.doc'\n\n"
                              "    def _can(self):\n        return self.env['m.thing'].has_access('create')\n"})
assert ag(form("app.doc", BTN)) == []
os.remove(os.path.join(M, "models", "m_gate.py"))
# l10n_be_codaclean: a block of the Settings page only the Settings admin reaches, narrowed by groups=
assert ag(form("res.config.settings", BTN)) == []
# l10n_lu_reports 20: the module opens the wizard through the wizard's own opener method
assert not verify_rights._opened_by_code(M, {}, "m.wiz")
write(M, {"models/m_open.py": "from odoo import models\n\n\nclass O(models.Model):\n    _inherit = 'app.doc'\n\n"
                              "    def go(self):\n        return self.env['m.wiz']._open_submission_wizard(self)\n"})
assert verify_rights._opened_by_code(M, {}, "m.wiz")
os.remove(os.path.join(M, "models", "m_open.py"))
print("ok: access-group: gated entries, Settings-only screens, wizard openers")


# ── security (20 ir.access.csv) ──
MANIFEST = "{'name': 'M', 'depends': ['base'], 'data': ['ir.model.access.csv']}\n"
SHEAD = "id,name,model_id,group_id/id,operation,domain"


def sec(files, rows, text="never update"):
    with tempfile.TemporaryDirectory() as d:
        write(d, {"m/__manifest__.py": MANIFEST, **{f"m/{k}": v for k, v in files.items()}})
        m = os.path.join(d, "m")
        return [f for f in verify_access.check_security_rows(None, os.path.join(m, "security/ir.access.csv"),
                                                              [SHEAD] + rows, set(range(1, 20)), m, {}) if text in f[3]]


# sign 20 sign.item.option: every field readonly, the module never writes it: 'cr' + a manager 'cru' is the design
OPT = model("m.opt", "    value = fields.Text(readonly=True)\n")
ROWS = ["a,a,m.opt,m.group_user,cr,", "b,b,m.opt,m.group_manager,cru,"]
assert sec({"models/o.py": OPT}, ROWS) == []
assert sec({"models/o.py": OPT.replace("readonly=True", "")}, ROWS), "an editable field still fires"
# account_transfer 20: lines of a parent the group may create but not update either
PARENT = model("m.doc", "    line_ids = fields.One2many('m.line', 'doc_id')\n") + \
    "\n\nclass L(models.Model):\n    _name = 'm.line'\n    doc_id = fields.Many2one('m.doc')\n    x = fields.Char()\n"
LINES = ["l,l,m.line,m.group_user,cr,", "lm,lm,m.line,m.group_manager,crud,", "dm,dm,m.doc,m.group_manager,crud,"]
assert [f for f in sec({"models/d.py": PARENT}, LINES + ["d,d,m.doc,m.group_user,cr,"]) if "m.line" in f[3]] == []
assert [f for f in sec({"models/d.py": PARENT}, LINES + ["d,d,m.doc,m.group_user,cru,"]) if "m.line" in f[3]], \
    "the user edits the parent, so its lines too: still fires"
# documents 20: a groupless row with a domain is the model's own visibility rule
CO = model("m.log", "    company_id = fields.Many2one('res.company')\n")
assert sec({"models/l.py": CO}, ["a,a,m.log,m.group_user,crud,"], "company rule"), "no rule at all still fires"
assert sec({"models/l.py": CO}, ["a,a,m.log,m.group_user,crud,", "g,g,m.log,,r,[('allowed', '=', True)]"],
           "company rule") == []
print("ok: security: immutable records, lines of a create-only parent, a global visibility rule")


# ── check-company ──
def mod(files):
    d = tempfile.mkdtemp(prefix="m_", dir=os.environ["TMPDIR"])
    write(d, files)
    return d


def cc(cls, files=None, extra=""):
    d = mod(files or {})
    code = f"class C(models.Model):\n    _name = 'x.c'\n" + "\n".join("    " + x for x in cls.split("\n")) + "\n" + extra
    lines = code.split("\n")
    return [f for f in verify_quality.check_core_style(None, os.path.join(d, "models", "x.py"), lines,
                                                       set(range(1, len(lines) + 1)), d, {}) if f[2] == "check-company"]


CC = "company_id = fields.Many2one('res.company')\njournal_id = fields.Many2one('account.journal')"
assert cc(CC), "a free link to another company's journal"
# l10n_in_reports_gstr 18 gst_return_period.py _check_tax_unit
assert cc(CC + "\n@api.constrains('journal_id')\ndef _check_j(self):\n    if self.journal_id.company_id != "
          "self.company_id:\n        raise ValidationError('x')") == []
assert cc(CC + "\n@api.constrains('journal_id')\ndef _check_j(self):\n    if not self.journal_id.active:\n"
          "        raise ValidationError('x')"), "a constraint that does not look at the company still fires"
# account_fiscal_categories 19: the inverse of the parent's One2many, filled by the parent's lines
O2M = {"models/j.py": "class J(models.Model):\n    _inherit = 'account.journal'\n    c_ids = fields.One2many('x.c', "
                      "'journal_id')\n"}
assert cc(CC, O2M) == []
assert cc(CC, {**O2M, "views/v.xml": '<odoo><record id="v" model="ir.ui.view"><field name="model">x.c</field>'
                                    '<field name="arch" type="xml"><form><field name="journal_id"/></form></field>'
                                    '</record></odoo>'}), "a form that lets the user pick it still fires"
# account_asset 20 account_asset_variant_views.xml: only a column of an edit="0" list (and data records)
VIEW = ('<odoo><record id="v" model="ir.ui.view"><field name="model">x.c</field><field name="arch" type="xml">'
        '<list {a}><field name="journal_id"/></list></field></record>'
        '<record id="d" model="x.c"><field name="journal_id" ref="j1"/></record></odoo>')
FORMV = ('<odoo><record id="f" model="ir.ui.view"><field name="model">x.c</field><field name="arch" type="xml">'
         '<form><field name="company_id"/></form></field></record></odoo>')
assert cc(CC, {"views/v.xml": VIEW.format(a='edit="0"'), "views/f.xml": FORMV}) == []
assert cc(CC, {"views/v.xml": VIEW.format(a='edit="0" action="open_it" type="object"')}) == []
assert cc(CC, {"views/v.xml": VIEW.format(a='editable="bottom"'), "views/f.xml": FORMV}), "an editable list still fires"
assert cc(CC, {"views/v.xml": VIEW.format(a='edit="0"')}), "no form: Odoo's generated form lets the user pick it"
print("ok: check-company: own company constraint, parent lines, read-only lists")


# ── depends ──
def dep(code, files=None):
    d = mod(files or {})
    lines = code.split("\n")
    return [f[3] for f in verify_quality._stored_compute_depends(code, ast.parse(code), set(range(1, len(lines) + 1)),
                                                                {}, None, d) if f[2] == "depends"]


# data_recycle 20 data_recycle_record.py: res_id is a Many2oneReference over res_model_name
REF = '''class R(models.Model):
    _name = 'x.r'
    res_model_name = fields.Char()
    res_id = {kind}
    company_id = fields.Many2one('res.company', compute='_compute_company_id', store=True)

    @api.depends('res_id')
    def _compute_company_id(self):
        for rec in self:
            rec.company_id = self.env[rec.res_model_name].browse(rec.res_id).company_id
'''
assert dep(REF.format(kind="fields.Many2oneReference(model_field='res_model_name')")) == []
assert dep(REF.format(kind="fields.Integer()")), "a plain id beside the model name still fires"
# hr_expense hr_expense_split.py: a wizard input its form never lets the user change
WIZ = '''class S(models.TransientModel):
    _name = 'x.split'
    currency_id = fields.Many2one('res.currency')
    product_id = fields.Many2one('product.product')
    has_cost = fields.Boolean(compute='_compute_cost', store=True)

    @api.depends('product_id')
    def _compute_cost(self):
        for split in self:
            split.has_cost = split.product_id.cost(split.currency_id)
'''
V = ('<odoo><record id="v" model="ir.ui.view"><field name="model">x.split</field><field name="arch" type="xml">'
     '<form><field name="product_id"/><field name="currency_id" {a}/></form></field></record></odoo>')
assert dep(WIZ, {"views/v.xml": V.format(a='invisible="1"')}) == []
assert dep(WIZ, {"views/v.xml": V.format(a="")}), "a currency the user can change in the wizard still fires"
assert dep(WIZ.replace("TransientModel", "Model"), {"views/v.xml": V.format(a='invisible="1"')}), \
    "a stored model's field can be written later: still fires"
print("ok: depends: reference pairs, wizard inputs fixed at opening")
