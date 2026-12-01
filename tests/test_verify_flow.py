"""Run: python3 tests/test_verify_flow.py
Checks the verify_flow.py gaps of an AI-call module: every check fires on the wrong module and stays silent on the right
one (fake Odoo 20 checkout).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent")
REQUEST_ATTRS = ("env params httprequest session render redirect make_response make_json_response not_found csrf_token "
                 "db lang website update_env update_context uid context cr geoip registry dispatcher get_json_data").split()


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


def module(root, name, call, tz, twiml, check, json_body, groups):
    """One AI-call module: the bad and good versions differ only in the arguments."""
    write(root, f"{name}/__manifest__.py", f"{{'name': '{name}', 'depends': ['base'], 'data': ['data/cron.xml']}}\n")
    write(root, f"{name}/__init__.py", "from . import models, controllers\n")
    write(root, f"{name}/data/cron.xml", '<odoo><record id="cron" model="ir.cron"><field name="name">Dial</field>'
                                         '<field name="code">model._process_queue()</field></record></odoo>\n')
    write(root, f"{name}/models/__init__.py", "from . import call\n")
    write(root, f"{name}/models/call.py", (
        "import logging\nimport requests\nfrom odoo import fields, models\n_logger = logging.getLogger(__name__)\n"
        "class Call(models.Model):\n    _name = 'ai.call'\n    _description = 'AI call'\n"
        "    name = fields.Char(help='n')\n    user_id = fields.Many2one('res.users', help='u')\n"
        "    system_prompt = fields.Text(help='p')\n"
        "    def _compiled_prompt(self):\n        return 'You are an agent. ' + (self.system_prompt or '')\n"
        "    def start_call(self):\n        prompt_text = self._compiled_prompt()\n"
        "        _logger.info('prompt: %s', prompt_text)\n" + call +
        f"    def _in_hours(self):\n        tz = {tz} or 'UTC'\n        return tz\n"
        "    def _process_queue(self):\n        for call in self.search([]):\n"
        "            if call._in_hours():\n                call.start_call()\n"
        "    def action_my_tz(self):\n        return self.env.user.tz\n"       # a button, no cron reaches it: silent
        "    def canary(self):\n        self.env['res.users'].nope()\n"))      # always flagged: the checks ran
    write(root, f"{name}/controllers/__init__.py", "from . import main\n")
    write(root, f"{name}/controllers/main.py", (
        "from odoo import http\nfrom odoo.http import request\nclass Voice(http.Controller):\n"
        "    @http.route('/ai_call/twiml', type='http', auth='public', csrf=False)\n    def twiml(self, **kw):\n" + check +
        f"        data = {json_body} or kw\n"
        "        call = request.env['ai.call'].sudo().browse(int(data.get('call_id', 0)))\n"
        f"        xml = '<?xml version=\"1.0\"?>'\n        xml += '<Response>{twiml}</Response>'\n"
        "        return request.make_response(xml, [('Content-Type', 'text/xml')])\n"))
    write(root, f"{name}/tests/test_call.py", (
        "from odoo.tests import TransactionCase\nclass T(TransactionCase):\n    def test_user(self):\n"
        f"        self.env['res.users'].create({{'name': 'A', 'login': 'a', '{groups}': [(6, 0, [])]}})\n"))


with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n    def create(self, vals):\n        pass\n"
                                 "    def write(self, vals):\n        pass\n    def sudo(self):\n        pass\n"
                                 "    def browse(self, ids):\n        pass\n    def search(self, domain):\n        pass\n")
    write(src, "odoo/http.py", "".join(f"x = request.{a}\n" for a in REQUEST_ATTRS))   # >= 20 names: the check is on
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "odoo/addons/base/models/res_users.py", (
        "from odoo import fields, models\nclass Users(models.Model):\n    _name = 'res.users'\n"
        "    name = fields.Char()\n    login = fields.Char()\n    tz = fields.Char()\n"
        "    group_ids = fields.Many2many('res.groups')\n"))
    write(src, "odoo/addons/base/models/ir_access.py", (                 # ir.rule / ir.model.access are gone in 20
        "from odoo import fields, models\nclass IrAccess(models.Model):\n    _name = 'ir.access'\n    name = fields.Char()\n"
        "    model_id = fields.Many2one('ir.model')\n    group_id = fields.Many2one('res.groups')\n"
        "    operation = fields.Char()\n    domain = fields.Char()\n"))
    write(src, "odoo/addons/base/models/ir_cron.py", "from odoo import fields, models\nclass IrCron(models.Model):\n"
                                                     "    _name = 'ir.cron'\n    name = fields.Char()\n    code = fields.Text()\n")
    # selection values in data, forbidden inheritance selectors (both read from the fake checkout)
    write(src, "odoo/addons/base/models/ir_actions.py", "from odoo import fields, models\nclass Act(models.Model):\n"
          "    _name = 'ir.actions.act_window'\n    name = fields.Char()\n    view_mode = fields.Char()\n"
          "    target = fields.Selection([('current', 'Current'), ('new', 'New')])\n")
    write(src, "odoo/addons/base/models/ir_ui_view.py", "from odoo import fields, models\nclass View(models.Model):\n"
          "    _name = 'ir.ui.view'\n    model = fields.Char()\n    inherit_id = fields.Many2one('ir.ui.view')\n    arch = fields.Text()\n    type = fields.Selection([('list', 'List'), ('form', 'Form')])\n"
          "    msg = 'View inheritance may not use attribute %r as a selector.'\n")
    write(src, "odoo/tools/translate.py", "TRANSLATED_ATTRS = {\n    'string', 'placeholder', 'help',\n}\n")
    write(src, "odoo/addons/base/models/res_company.py", "from odoo import fields, models\nclass Company(models.Model):\n"
                                                         "    _name = 'res.company'\n    name = fields.Char()\n")
    # an ignored key (Odoo's own warning), groups, stock moves, core QWeb directives (no t-esc)
    write(src, "odoo/addons/base/models/ir_attachment.py", (
        "import warnings\nfrom odoo import fields, models\nclass Att(models.Model):\n    _name = 'ir.attachment'\n"
        "    name = fields.Char()\n    raw = fields.Binary()\n    def _check(self, values):\n"
        "        if 'datas' in values:\n            warnings.warn(\"Use raw, datas has beeen removed\")\n"
        "            values.pop('datas')\n"))
    write(src, "odoo/addons/base/models/res_groups.py", "from odoo import fields, models\nclass Groups(models.Model):\n"
          "    _name = 'res.groups'\n    name = fields.Char()\n    user_ids = fields.Many2many('res.users')\n")
    write(src, "odoo/addons/base/models/stock.py", "from odoo import fields, models\nclass Picking(models.Model):\n"
          "    _name = 'stock.picking'\n    name = fields.Char()\n    move_ids = fields.One2many('stock.move', 'picking_id')\n"
          "class Move(models.Model):\n    _name = 'stock.move'\n    picking_id = fields.Many2one('stock.picking')\n"
          "    product_id = fields.Many2one('res.users')\n    uom_id = fields.Many2one('res.users')\n")
    write(src, "odoo/addons/base/views/templates.xml", "<odoo><template id='t'><div t-name='x' t-out='a' t-if='b' "
          "t-elif='c' t-else='' t-foreach='d' t-as='e' t-set='f' t-value='g' t-call='h' t-field='i' t-att-class='j' "
          "t-attf-href='k'/></template></odoo>\n")
    # what this fake Odoo exports / accepts (api names, route types, field parameters, a deprecated member)
    write(src, "odoo/api/__init__.py", "from odoo.orm.decorators import (\n    constrains,\n    depends,\n    model,\n"
                                       "    model_create_multi,\n    onchange,\n    ondelete,\n)\n")
    write(src, "odoo/http/dispatcher.py", "class Http:\n    routing_type = 'http'\nclass Rpc:\n    routing_type = 'jsonrpc'\n")
    write(src, "odoo/orm/fields.py", "class Field:\n" + "".join(f"    {a} = None\n" for a in (
        "string help readonly required index copy default compute inverse search related store groups company_dependent "
        "aggregator tracking translate size digits selection selection_add ondelete comodel_name inverse_name domain "
        "context precompute compute_sudo").split()))
    write(src, "odoo/orm/models.py", "class BaseModel:\n    @property\n    @deprecated(\"Deprecated since 19.0, use "
                                     "self.env.cr directly\")\n    def _cr(self):\n        return self.env.cr\n")
    write(src, "odoo/addons/base/models/products.py", "from odoo import fields, models\nclass T(models.Model):\n"
          "    _name = 'product.template'\n    name = fields.Char()\n"
          "    product_variant_id = fields.Many2one('product.product')\nclass P(models.Model):\n    _name = 'product.product'\n"
          "    _inherits = {'product.template': 'product_tmpl_id'}\n    product_tmpl_id = fields.Many2one('product.template')\n"
          "class SO(models.Model):\n    _name = 'sale.order'\n    order_line = fields.One2many('sale.order.line', 'order_id')\n"
          "class SOL(models.Model):\n    _name = 'sale.order.line'\n    order_id = fields.Many2one('sale.order')\n"
          "    product_id = fields.Many2one('product.product')\n")
    write(src, "addons/mail/models/mail_thread.py", "class MailThread:\n    def message_post(self, **kwargs):\n"
          "        self._raise_for_invalid_parameters(set(kwargs), forbidden_names={'model', 'res_id', 'subtype'})\n")
    write(src, "odoo/addons/base/views/base_views.xml", '<odoo><record id="view_users_form" model="ir.ui.view">\n'
          '<field name="model">res.users</field><field name="arch" type="xml"><form><field name="login"/></form>\n'
          '</field></record></odoo>\n')                                    # the parent an inherited view anchors on
    write(src, "odoo/upgrade_code/19.4-00-ir-access.py", "rules = [a for a in x if a.type == 'ir.rule']\n")
    bad = os.path.join(src, "project_20", "bad")
    good = os.path.join(src, "project_20", "good")
    module(bad, "caller", "        requests.post('https://api.twilio.com/Calls.json', data={'To': self.name})\n",
           "self.env.user.tz", "<Say>Hello</Say><Pause length=\"1\"/>", "", "request.jsonrequest", "groups_id")
    module(good, "caller", "        requests.post('https://voice.example/call', json={'to': self.name, 'prompt': prompt_text})\n",
           "self.user_id.tz", "<Say>Hello</Say><Connect><Stream url=\"wss://voice.example/stream\"/></Connect>",
           "        if not request.httprequest.headers.get('X-Twilio-Signature'):\n            return request.not_found()\n",
           "request.get_json_data()", "group_ids")
    for repo, head, rule in ((bad, "id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink",
                              '<record id="r" model="ir.rule"><field name="name">own</field><field name="model_id" ref="base.model_res_partner"/>'
                              '<field name="domain_force">[(\'user_id\', \'=\', user.id)]</field></record>'),
                             (good, "id,name,model_id,group_id/id,operation,domain", "")):
        write(repo, "caller/security/ir.access.csv", head + "\n")
        write(repo, "caller/security/rules.xml", f"<odoo>{rule}</odoo>\n")
        # search on a computed non-stored field (python + search view), a default reading a new company field
        store = "" if repo == bad else ", store=True"
        # the load-order crash needs an EXISTING model (its rows get the default at install), as on product.template,
        # defined BEFORE res.company (Odoo creates the tables in class order). The right module is shaped like core
        # account/models/product.py: a Many2many default, a non-stored company field, a model defined after res.company
        users = ("class Users(models.Model):\n    _inherit = 'res.users'\n" + (
            "    months_default = fields.Integer(default=lambda self: self.env.company.months, help='d')\n" if repo == bad else
            "    months_group_ids = fields.Many2many('res.groups', default=lambda self: self.env.company.months, help='g')\n"
            "    months_default = fields.Integer(default=lambda self: self.env.company.months_live, help='d')\n"))
        write(repo, "caller/models/extra.py", (
            "from odoo import fields, models\n" + users + "class Company(models.Model):\n    _inherit = 'res.company'\n"
            "    months = fields.Integer(help='m')\n    months_live = fields.Integer(compute='_compute_live', help='l')\n"
            "class Groups(models.Model):\n    _inherit = 'res.groups'\n"
            "    months_default = fields.Integer(default=lambda self: self.env.company.months, help='d')\n"
            "class Extra(models.Model):\n    _name = 'ai.extra'\n    _description = 'x'\n"
            f"    hot = fields.Boolean(compute='_compute_hot'{store}, help='h')\n"
            "    def _compute_hot(self):\n        self.hot = True\n"
            "    def _domain(self):\n        return [('hot', '=', True)]\n"
            "    def find(self):\n        return self.search(self._domain())\n"))
        write(repo, "caller/models/__init__.py", "from . import call, extra, ship\n")
        dk, mk, gk = ("datas", "product_uom", "users") if repo == bad else ("raw", "uom_id", "user_ids")
        write(repo, "caller/models/ship.py", (
            "from odoo import fields, models\nclass Ship(models.Model):\n    _name = 'ai.ship'\n    _description = 's'\n"
            "    name = fields.Char(help='n')\n"
            "    def send(self, files):\n"
            f"        self.env['ir.attachment'].sudo().create([{{'name': f.name, '{dk}': f.read()}} for f in files])\n"
            f"        self.env['stock.picking'].create({{'move_ids': [(0, 0, {{'product_id': 1, '{mk}': 1}})]}})\n"
            "        group = self.env.ref('caller.group_mgr')\n"
            f"        return group.{gk}\n"))
        api_d, rtype, agg, cr = ("multi", "xmlrpc", "group_operator", "self._cr") if repo == bad else \
                                ("model", "jsonrpc", "aggregator", "self.env.cr")
        write(repo, "caller/models/old.py", (
            "from odoo import api, fields, models\nclass Old(models.Model):\n    _name = 'ai.old'\n    _description = 'o'\n"
            f"    total = fields.Float(help='t', {agg}='avg')\n"
            f"    @api.{api_d}\n    def run(self):\n        return {cr}\n"))
        write(repo, "caller/models/__init__.py", "from . import call, extra, ship, old, chat\n")
        # a product.template id in product_id; HTML in a plain str body; Markup around an f-string
        prod, body, mk = ("tmpl", '"<p>Done</p>"', 'Markup(f"<b>{self.name}</b>")') if repo == bad else \
                         ("var", 'Markup("<p>Done</p>")', 'Markup("<b>{}</b>").format(self.name)')
        write(repo, "caller/models/chat.py", (
            "from markupsafe import Markup\nfrom odoo import fields, models\nclass Chat(models.Model):\n"
            "    _name = 'ai.chat'\n    _description = 'c'\n    name = fields.Char(help='n')\n"
            "    def go(self):\n"
            f"        service = self.env.ref('caller.service_{prod}')\n"
            # the template's variant is a product.product: no record-type ERROR on it
            "        variant = self.env.ref('caller.service_tmpl').product_variant_id\n"
            "        self.env['sale.order'].create({'order_line': [(0, 0, {'product_id': variant.id})]})\n"
            "        self.env['sale.order'].create({'order_line': [(0, 0, {'product_id': service.id})]})\n"
            f"        self.message_post(body={body})\n"
            f"        self.message_post(body={body}, {'subtype' if repo == bad else 'subtype_xmlid'}='mail.mt_note')\n"
            # a field read on a lambda parameter: g is a res.groups, u a res.users (filtered / sorted(key=lambda))
            f"        groups = self.env.user.group_ids.filtered(lambda g: g.{'label' if repo == bad else 'name'})\n"
            f"        groups.user_ids.sorted(key=lambda u: u.{'tzx' if repo == bad else 'tz'})\n"
            f"        return {mk}\n"))
        write(repo, "caller/data/products.xml", '<odoo><record id="service_tmpl" model="product.template"><field '
              'name="name">S</field></record>\n<record id="service_var" model="product.product"><field name="name">'
              'S</field></record></odoo>\n')
        write(repo, "caller/controllers/api.py", (
            "from odoo import http\nclass Api(http.Controller):\n"
            f"    @http.route('/ai/x', type='{rtype}', auth='user')\n    def x(self):\n        return 1\n"))
        write(repo, "caller/controllers/__init__.py", "from . import main, api\n")
        write(repo, "caller/security/groups.xml", '<odoo><record id="group_mgr" model="res.groups"><field name="name">M</field></record></odoo>\n')
        anchor = "loginx" if repo == bad else "login"
        write(repo, "caller/views/users.xml", (
            '<odoo><record id="users_ext" model="ir.ui.view"><field name="model">res.users</field>\n'
            '<field name="inherit_id" ref="base.view_users_form"/><field name="arch" type="xml">\n'
            f'<xpath expr="//field[@name=\'{anchor}\']" position="after"><field name="tz"/></xpath>\n'
            '</field></record></odoo>\n'))
        write(repo, "caller/views/portal.xml", f"<odoo><template id='p'><span t-{'esc' if repo == bad else 'out'}='o.name'/></template></odoo>\n")
        write(repo, "caller/views/search.xml", (
            '<odoo><record id="s" model="ir.ui.view"><field name="model">ai.extra</field><field name="arch" type="xml">\n'
            '<search><filter name="h" domain="[(\'hot\', \'=\', True)]"/></search></field></record></odoo>\n'))
        target, mode, sel = ("inline", "tree,form", "//field[@name='x'][@placeholder]") if repo == bad else \
                            ("new", "list,form", "//field[@name='x']")
        write(repo, "caller/views/views.xml", (
            f'<odoo><record id="a" model="ir.actions.act_window"><field name="name">A</field>\n'
            f'<field name="target">{target}</field>\n<field name="view_mode">{mode}</field></record>\n'
            f'<record id="v" model="ir.ui.view"><field name="arch" type="xml"><data>\n'
            f'<xpath expr="{sel}" position="after"><field name="y"/></xpath>\n</data></field></record></odoo>\n'))
        write(repo, "caller/__manifest__.py", "{'name': 'caller', 'depends': ['base'], 'data': "
                                              "['security/ir.access.csv', 'security/rules.xml', 'data/cron.xml', 'views/views.xml', 'views/search.xml', 'security/groups.xml', 'views/portal.xml', 'data/products.xml', 'views/users.xml']}\n")
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))
    outs = {}
    for repo in (bad, good):
        for c in (["init", "-q"], ["add", "-A"]):
            subprocess.run(["git", *c], cwd=repo, check=True)
        r = subprocess.run([sys.executable, TOOL, "verify"], cwd=os.path.join(repo, "caller"), env=env,
                           capture_output=True, text=True)
        outs[repo] = r.stdout
        if os.environ.get("ODOO_AGENT_DEBUG") and "Traceback" in r.stderr:
            print(r.stderr[-3000:])                   # a check that crashed (its findings are missing)
    out = outs[bad]
    for needle in ("request.jsonrequest: no code of this Odoo version uses it",                      # check_request_attrs
                   "test_call.py:4: ERROR [api] res.users has no field 'groups_id'",                 # check_create_keys,
                   "closest here: group_ids",                                                        # tests included
                   "[call-flow] the call's reply only speaks",                                       # check_voice_reply
                   "[not-sent] 'prompt_text' is built here but only logged in start_call()",         # check_unused_prompt
                   "route twiml is called by Twilio but never checks the X-Twilio-Signature",        # check_twilio_signature
                   "[cron-tz] _in_hours() runs from the scheduled job _process_queue()",             # check_cron_user_tz
                   "model 'ir.rule' does not exist in this Odoo version",                            # removed models,
                   "these rows replace the ir.rule records of this file: r,r,res.partner,,crud,\"[('user_id', '=', user.id)]\"",  # the 20 row
                   "loads into ir.access, which has no field 'perm_read'",                           # old CSV columns
                   "ir.actions.act_window.target = 'inline' is not a value",                         # selection values
                   "ir.actions.act_window.view_mode = 'tree' is not a value",                        # view types
                   "view inheritance may not select on 'placeholder'",                               # selectors
                   "extra.py:21: ERROR [search] ai.extra.hot is computed and not stored",           # python, via helper
                   "search.xml:2: ERROR [search] ai.extra.hot is computed and not stored",          # search view
                   "this default reads res.company.months",                                         # load order
                   "ir.attachment: Odoo ignores 'datas' in this version",                           # ignored key (listcomp)
                   "stock.move has no field 'product_uom'",                                         # nested command
                   "res.groups has no field 'users'",                                               # read via env.ref
                   "res.groups has no field 'label'",                                               # lambda parameter
                   "res.users has no field 'tzx'",                                                  # sorted(key=lambda)
                   "[qweb] t-esc: no QWeb template of this Odoo version uses it",                   # qweb directive
                   "odoo.api has no 'multi' in this Odoo version",                                  # api names
                   "route type='xmlrpc' does not exist in this Odoo version",                       # route types
                   "'group_operator' is not a field parameter in this Odoo version",                # field params
                   "self._cr: Deprecated since 19.0, use self.env.cr directly",                     # Odoo's message
                   "sale.order.line.product_id expects a product.product record, but this is the id of a product.template",
                   "[markup] message_post(body=...) gets a plain str with HTML tags",               # escaped HTML
                   "[xss] Markup() around an f-string",                                             # unescaped values
                   "message_post() refuses 'subtype' in this Odoo version",                         # forbidden params
                   "base.view_users_form has no <field name=\"loginx\">"):                          # locators
        assert needle in out, f"missing {needle!r}\n{out}"
    assert "action_my_tz" not in out, out                # self.env.user.tz outside the cron's reach is fine
    out = outs[good]
    assert "res.users has no method 'nope'" in out, out  # a crash in check_new_code would silence every check
    for wrong in ("no code of this Odoo version uses it", "has no field", "[call-flow]", "is built here but",
                  "never checks the X-Twilio-Signature", "[cron-tz]", "does not exist in this Odoo version", "loads into",
                  "is not a value", "may not select on", "[search]", "[load-order]",
                  "Odoo ignores", "[qweb]", "reading it raises", "odoo.api has no", "route type=",
                  "is not a field parameter", "[deprecated]", "[record-type]", "[markup]", "[xss]", "refuses", "has no <field"):
        assert wrong not in out, f"false positive {wrong!r}\n{out}"
print("ok")
