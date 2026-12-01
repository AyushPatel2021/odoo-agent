"""Run: python3 tests/test_groups_field_reach.py
groups-field follows a button into the helpers it calls: only self._x() / self.<relational field>._x() resolved on
that model (not every model with a method of that name), never a call on sudo records, and one finding per helper
at its own read however many buttons reach it (fake Odoo 20 checkout).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-check")


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


CALL = """from odoo import fields, models
class C(models.Model):
    _name = 'm.call'
    _description = 'c'
    token = fields.Char(groups='base.group_system', help='t')
    line_ids = fields.One2many('m.line', 'call_id', help='l')
    def action_a(self):
        return self._sync()
    def action_b(self):
        return self._sync()
    def action_lines(self):
        self.line_ids._push()
    def action_loop_sudo(self):
        for rec in self.sudo():
            rec._url()
            rec.line_ids._push()
    def action_bound(self):
        recs = self.search([])
        recs_sudo = recs.sudo()
        recs_sudo._url()
    def action_callback(self):
        for rec in self.sudo():
            rid = rec.id
            rec._helper_kw(
                fresh=rec.token,
            )
            def _run(env, rid=rid):
                fresh = env['m.call'].browse(rid).exists()
                return fresh.token
            self.env.cr.postcommit.add(_run)
    def action_settings(self):
        settings_sudo = self.env['m.line'].sudo()
        line = settings_sudo._get_line()
        return line.secret_token
    def _sync(self):
        return 'x?t=%s' % self.token
    def _url(self):
        return self.token
    def _helper_kw(self, fresh):
        return fresh
    def action_push(self):
        return self._push()
    def _push(self):
        return self.id
class O(models.Model):
    _name = 'm.other'
    _description = 'o'
    token = fields.Char(groups='base.group_system', help='t')
    def _push(self):
        return self.token
    def action_conf(self):
        return self.token
"""
LINE = """from odoo import fields, models
class L(models.Model):
    _name = 'm.line'
    _description = 'l'
    call_id = fields.Many2one('m.call', help='c')
    secret_token = fields.Char(groups='base.group_system', help='s')
    def _push(self):
        return self.secret_token
    def _get_line(self):
        return self[:1]
    def action_line(self):
        return self.secret_token
"""

with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    proj = os.path.join(src, "project_20", "repo")
    write(proj, "m/__manifest__.py", "{'name': 'm', 'depends': ['base'], 'data': ['security/ir.access.csv', "
          "'views/v.xml']}\n")
    write(proj, "m/__init__.py", "from . import models\n")
    write(proj, "m/models/__init__.py", "from . import c, line\n")
    write(proj, "m/models/c.py", CALL)
    write(proj, "m/models/line.py", LINE)
    write(proj, "m/security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
          "a,a,m.call,base.group_user,r,\nb,b,m.line,base.group_user,r,\nc,c,m.other,base.group_user,r,\n")
    buttons = "".join(f'<button name="{b}" type="object" string="{b}"/>' for b in (
        "action_a", "action_b", "action_lines", "action_loop_sudo", "action_bound", "action_callback", "action_settings", "action_push", "action_conf", "action_line"))
    write(proj, "m/views/v.xml", (
        '<odoo><record id="f" model="ir.ui.view"><field name="model">m.call</field><field name="arch" type="xml">\n'
        f'<form><header>{buttons}</header></form>\n</field></record>\n</odoo>\n'))
    for c in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *c], cwd=proj, check=True)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))
    out = subprocess.run([sys.executable, TOOL], cwd=proj, env=env, capture_output=True, text=True).stdout
    hits = [ln for ln in out.split("\n") if "[groups-field]" in ln]
    # 3: one finding for the helper two buttons reach, at its read (c.py:36), not one per button at the def lines
    assert any("m/models/c.py:36: ERROR [groups-field] action_a and 1 more button reach _sync()" in h
               for h in hits), out
    assert not [h for h in hits if "c.py:8: " in h or "c.py:10: " in h], out
    # 1: self.line_ids._push() is m.line's _push (m/models/line.py:8); self._push() is m.call's own (no read), not
    # m.other's _push of the same name (c.py:50)
    assert any("m/models/line.py:8: ERROR [groups-field] action_lines reaches _push()" in h for h in hits), out
    assert not [h for h in hits if "c.py:50" in h or "action_push" in h], out
    # 2: helpers called on sudo records run as superuser: a loop over self.sudo(), a field off one, a *_sudo name,
    # a record returned by a call on one
    assert not [h for h in hits if "action_loop_sudo" in h or "action_bound" in h or "action_settings" in h], out
    # 2: the fresh env of an after-commit callback is the user's, even inside a sudo loop; and a keyword argument
    # (fresh=rec.token,) of a call over several lines does not bind a name
    assert any("m/models/c.py:29: ERROR [groups-field] action_callback reads token" in h for h in hits), out
    # a button calls the method of its view's model: m.call's form has no action_conf, m.other's is not that button
    # (hr_expense_stripe: Settings buttons and res.company methods of the same name)
    assert not [h for h in hits if "action_conf" in h], out
    # but a button of m.call's form may run on the comodel of one of its fields (a list embedded for line_ids)
    assert any("m/models/line.py:12: ERROR [groups-field] action_line reads secret_token" in h for h in hits), out
    assert len(hits) == 4, out

# typed reads and wider reach: a core relational field (self.company_id._x() on base's company_id) and env['x']._x()
# are followed; a read typed to a model whose field of that name has no groups= is not that field; a docstring is no
# read; a sudo argument makes the callee's parameter sudo; a record a module method returns is typed; a wizard is
# seen by whoever may open it (only a base.group_system block of a form: nobody else)
DOC = """from odoo import fields, models
class Doc(models.Model):
    _inherit = 'base.doc'
    def action_c(self):
        return self.company_id._tok()
    def action_e(self):
        return self.env['res.company']._tok()
    def action_s(self):
        for d in self.sudo():
            comp = d.company_id
            self.env['m.svc']._dest(comp)
    def action_p(self):
        return self.env['m.svc']._dest2(self.company_id)
    def action_r(self):
        card = self._make()
        return card.stripe_id
    def action_doc(self):
        return self.company_id._doc()
    def _make(self):
        card = self.env['m.card'].create({
            'name': 'x',
        })
        return card
class Company(models.Model):
    _inherit = 'res.company'
    tok = fields.Char(groups='base.group_system', help='t')
    def _tok(self):
        return self.tok
    def _doc(self):
        \"\"\"The token is cached in `company.tok`.\"\"\"
        return self.id
class Svc(models.AbstractModel):
    _name = 'm.svc'
    _description = 's'
    def _dest(self, company):
        return company.tok
    def _dest2(self, company):
        return company.tok
class Card(models.Model):
    _name = 'm.card'
    _description = 'c'
    name = fields.Char(help='n')
    stripe_id = fields.Char(help='s')
    def action_block(self):
        if any(self.filtered(lambda card: card.stripe_id)):
            return True
class Acct(models.Model):
    _name = 'm.acct'
    _description = 'a'
    stripe_id = fields.Char(groups='base.group_system', help='s')
class Wiz(models.TransientModel):
    _name = 'm.wiz'
    _description = 'w'
    company_id = fields.Many2one('res.company', help='c')
    def action_w(self):
        return self.company_id.tok
class Wiz2(models.TransientModel):
    _name = 'm.wiz2'
    _description = 'w'
    company_id = fields.Many2one('res.company', help='c')
    def action_w2(self):
        return self.company_id.tok
""".replace('\\"', '"')
with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "odoo/addons/base/__init__.py", "from . import models\n")
    write(src, "odoo/addons/base/models/__init__.py", "from . import d\n")
    write(src, "odoo/addons/base/models/d.py", "from odoo import fields, models\nclass Company(models.Model):\n"
          "    _name = 'res.company'\n    name = fields.Char()\nclass Doc(models.Model):\n    _name = 'base.doc'\n"
          "    company_id = fields.Many2one('res.company')\n")
    proj = os.path.join(src, "project_20", "repo")
    write(proj, "m2/__manifest__.py", "{'name': 'm2', 'depends': ['base'], 'data': ['security/ir.access.csv', "
          "'views/v.xml']}\n")
    write(proj, "m2/__init__.py", "from . import models\n")
    write(proj, "m2/models/__init__.py", "from . import doc\n")
    write(proj, "m2/models/doc.py", DOC)
    write(proj, "m2/security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n" + "".join(
        f"{i},{i},{m},base.group_user,r,\n" for i, m in enumerate(("base.doc", "res.company", "m.card", "m.acct", "m.wiz", "m.wiz2"))))
    btn = lambda names: "".join(f'<button name="{b}" type="object" string="{b}"/>' for b in names)
    view = lambda xid, model, body: (f'<record id="{xid}" model="ir.ui.view"><field name="model">{model}</field>'
                                     f'<field name="arch" type="xml"><form>{body}</form></field></record>\n')
    write(proj, "m2/views/v.xml", "<odoo>\n"
          + view("d", "base.doc", "<header>" + btn(("action_c", "action_e", "action_s", "action_p", "action_r", "action_doc"))
                 + '</header><div groups="base.group_system"><button name="%(act_wiz)d" type="action" string="w"/></div>'
                 '<button name="%(act_wiz2)d" type="action" string="w2"/>')
          + view("c", "m.card", btn(("action_block",)))
          + view("w", "m.wiz", btn(("action_w",))) + view("w2", "m.wiz2", btn(("action_w2",)))
          + '<record id="act_wiz" model="ir.actions.act_window"><field name="res_model">m.wiz</field></record>\n'
          + '<record id="act_wiz2" model="ir.actions.act_window"><field name="res_model">m.wiz2</field></record>\n'
          + "</odoo>\n")
    for c in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *c], cwd=proj, check=True)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))
    out = subprocess.run([sys.executable, TOOL], cwd=proj, env=env, capture_output=True, text=True).stdout
    hits = [ln for ln in out.split("\n") if "[groups-field]" in ln]
    line = lambda s: next(i for i, x in enumerate(DOC.split("\n"), 1) if s in x)
    assert any(f"doc.py:{line('return self.tok')}: ERROR [groups-field] action_c and 1 more button reach _tok()" in h
               for h in hits), out                                   # core company_id and env['res.company']
    assert any(f"doc.py:{line('def _dest2') + 1}: ERROR [groups-field] action_p reaches _dest2()" in h for h in hits), out
    assert any(f"doc.py:{line('def action_w2') + 1}: ERROR [groups-field] action_w2 reads tok" in h for h in hits), out
    for quiet in ("action_s", "_dest()", "action_r", "action_doc", "action_block", "action_w reads"):
        assert not [h for h in hits if quiet in h], (quiet, out)
    assert len(hits) == 3, out
print("ok")
