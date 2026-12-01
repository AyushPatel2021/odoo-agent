"""Run: python3 tests/test_pick.py
Checks `odoo-agent pick`: a pasted Odoo Lens pack -> component, view and template source, an inherit xpath
matching exactly 1 node, and the .scss source of its CSS rules.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_pick  # noqa: E402

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent")

# the v1 pack and the v2 pack both parse
v1 = cmd_pick.parse('[odoo-agent pick] Odoo 17.0, OWL 2.2: backend form of shop.order #4, action shop.action_orders\n'
                    'element: <input> .o_input.o_shop_note "x", field note (char widget)\n'
                    'components (inner < outer): NoteField (shop.NoteField) < Field (web.Field)\n'
                    'css rules:\n  .o_form_view .o_shop_note {color: red} (web.assets_backend.css)\nhtml: <input class="o_input">\n')
assert (v1["kind"], v1["model"], v1["view"], v1["field"], v1["widget"]) == ("backend", "shop.order", "form", "note", "char"), v1
assert v1["comps"] == [("NoteField", "shop.NoteField"), ("Field", "web.Field")] and len(v1["css"]) == 1, v1
# the picker reads the backend view's xml id; the view type stays the first word
v3 = cmd_pick.parse("[odoo-agent pick] Odoo 20.0: backend form of res.partner #1\n"
                    "view: form base.view_partner_form (id 127)\narch node: <group name=\"credit_limits\">\n"
                    "xpath: //group[@name='credit_limits']\n")
assert (v3["view"], v3["view_xmlid"], v3["xpaths"]) == ("form", "base.view_partner_form", ["//group[@name='credit_limits']"]), v3
assert "view_xmlid" not in cmd_pick.parse("[odoo-agent pick] Odoo 17.0: backend form of x.y\nview: form (id 3)\n"), "no xml id"
v2 = cmd_pick.parse('[odoo-agent pick] Odoo 20.0, OWL 3.0: portal page ir.ui.view(5,), view shop.portal_orders\n'
                    'kind: portal\nview: shop.portal_orders\nelement: <a> .o_shop_link "Open"\nfield: block Orders\n'
                    'xpath: //a[hasclass(\'o_shop_link\')]\nxpath alt: //a[@id=\'x\']\nxpath alt: /t[1]/div[1]/a[1]\n'
                    'css rules: 1 of 1 matched rules shown, 0 cut\n  .o_shop_list .o_shop_link { color: red } (web.assets_frontend) @media (min-width: 1px)\n'
                    'html: <a id="x" href="/my/orders/1" class="o_shop_link">Open</a>\n')
assert (v2["kind"], v2["view_xmlid"], v2["block"], v2["attrs"]["id"]) == ("portal", "shop.portal_orders", "Orders", "x"), v2
assert len(v2["xpaths"]) == 3 and v2["css"][0].startswith(".o_shop_list"), v2

with tempfile.TemporaryDirectory() as src:
    files = {
        "odoo-bin": "", "odoo/release.py": "version_info = (20, 0, 0, 'final', 0, '')\n",
        "odoo/models.py": "class BaseModel:\n    _name = None\n",
        "addons/base/__manifest__.py": "{'name': 'base', 'depends': []}",
        "addons/web/__manifest__.py": "{'name': 'web', 'depends': ['base']}",
        "addons/web/static/src/views/fields/field.js": (
            "import { Component } from \"@odoo/owl\";\n"
            "export class Field extends Component {\n    static template = \"web.Field\";\n}\n"),
        "addons/web/static/src/views/fields/field.xml": (
            "<templates>\n    <t t-name=\"web.Field\">\n        <div class=\"o_field_widget\"><t t-component=\"field\"/></div>\n"
            "    </t>\n</templates>\n"),
        "addons/shop/__manifest__.py": "{'name': 'shop', 'depends': ['web']}",
        "addons/shop/models/m.py": (
            "from odoo import models, fields\nclass Order(models.Model):\n    _name = 'shop.order'\n"
            "    name = fields.Char(help='n')\n    note = fields.Char(help='n')\n"
            "    line_ids = fields.One2many('shop.line', 'order_id', help='l')\n"
            "class Line(models.Model):\n    _name = 'shop.line'\n    name = fields.Char(help='n')\n"
            "    order_id = fields.Many2one('shop.order', help='o')\n"),
        "addons/shop/views/views.xml": (
            "<odoo>\n    <record id=\"view_order_form\" model=\"ir.ui.view\">\n        <field name=\"model\">shop.order</field>\n"
            "        <field name=\"arch\" type=\"xml\">\n            <form>\n                <sheet>\n"
            "                    <field name=\"name\"/>\n"
            "                    <field name=\"line_ids\"><list><field name=\"name\"/></list></field>\n"
            "                </sheet>\n            </form>\n        </field>\n    </record>\n"
            "    <record id=\"action_orders\" model=\"ir.actions.act_window\">\n        <field name=\"res_model\">shop.order</field>\n"
            "        <field name=\"view_id\" ref=\"view_order_form\"/>\n    </record>\n"
            "    <template id=\"portal_orders\" name=\"Orders\">\n        <div class=\"o_shop_list\">\n"
            "            <t t-call=\"shop.portal_order_row\"/>\n        </div>\n    </template>\n"
            "    <template id=\"portal_order_row\" name=\"Order row\">\n"
            "        <a class=\"o_shop_link\" t-att-href=\"order.url\"><span t-field=\"order.name\"/></a>\n    </template>\n"
            "</odoo>\n"),
        "addons/shop/controllers/main.py": (
            "from odoo import http\nfrom odoo.http import request\nclass Shop(http.Controller):\n"
            "    @http.route(['/my/shop'], type='http', auth='user', website=True)\n    def shop(self, **kw):\n"
            "        return request.render('shop.portal_orders', {})\n"),
        "addons/shop/static/src/note_field.js": (
            "import { registry } from \"@web/core/registry\";\nimport { Component } from \"@odoo/owl\";\n"
            "export class NoteField extends Component {\n    static template = \"shop.NoteField\";\n}\n"
            "export const noteField = { component: NoteField };\n"
            "registry.category(\"fields\").add(\"shop_note\", noteField);\n"),
        "addons/shop/static/src/note_field.xml": (
            "<templates>\n    <t t-name=\"shop.NoteField\">\n        <input class=\"o_input o_shop_note\"/>\n    </t>\n</templates>\n"),
        "addons/shop/static/src/shop.scss": ".o_form_view {\n    .o_shop_note {\n        color: red;\n    }\n}\n"
                                            ".o_shop_list .o_shop_link {\n    color: blue;\n}\n",
        # a second module: extends the form (adds the note field), the portal row, and patches the component
        "addons/shop_plus/__manifest__.py": "{'name': 'shop_plus', 'depends': ['shop']}",
        "addons/shop_plus/views/views.xml": (
            "<odoo>\n    <record id=\"view_order_form_plus\" model=\"ir.ui.view\">\n        <field name=\"model\">shop.order</field>\n"
            "        <field name=\"inherit_id\" ref=\"shop.view_order_form\"/>\n        <field name=\"arch\" type=\"xml\">\n"
            "            <field name=\"name\" position=\"after\">\n                <field name=\"note\" widget=\"shop_note\"/>\n"
            "            </field>\n        </field>\n    </record>\n"
            "    <template id=\"portal_order_row_plus\" inherit_id=\"shop.portal_order_row\">\n"
            "        <xpath expr=\"//a[hasclass('o_shop_link')]\" position=\"attributes\">\n"
            "            <attribute name=\"id\">order_link</attribute>\n        </xpath>\n    </template>\n</odoo>\n"),
        "addons/shop_plus/views/flags.xml": (
            "<odoo>\n    <record id=\"view_order_form_flags\" model=\"ir.ui.view\">\n        <field name=\"model\">shop.order</field>\n"
            "        <field name=\"inherit_id\" ref=\"shop.view_order_form\"/>\n        <field name=\"arch\" type=\"xml\">\n"
            "            <field name=\"line_ids\" position=\"attributes\">\n"
            "                <attribute name=\"readonly\">state == 'done'</attribute>\n"
            "                <attribute name=\"class\" add=\"o_a\" separator=\" \"/>\n            </field>\n"
            "            <field name=\"line_ids\" position=\"attributes\">\n"
            "                <attribute name=\"readonly\" add=\"not name\" separator=\" or \"/>\n"
            "                <attribute name=\"class\" add=\"o_b\" separator=\" \"/>\n            </field>\n"
            "        </field>\n    </record>\n</odoo>\n"),
        "addons/shop_plus/static/src/note_patch.js": (
            "import { patch } from \"@web/core/utils/patch\";\nimport { NoteField } from \"@shop/note_field\";\n"
            "patch(NoteField.prototype, {\n    setup() {\n        super.setup();\n    },\n});\n"),
        "addons/shop_plus/static/src/note_field.xml": (
            "<templates>\n    <t t-inherit=\"shop.NoteField\" t-inherit-mode=\"extension\">\n"
            "        <xpath expr=\"//input\" position=\"after\"><span class=\"o_shop_hint\"/></xpath>\n    </t>\n</templates>\n"),
    }
    for rel, body in files.items():
        p = os.path.join(src, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(body)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))

    def pick(text, full=True):
        r = subprocess.run([sys.executable, TOOL, "pick", "-"] + (["--full"] if full else []), input=text, cwd=src, env=env,
                           capture_output=True, text=True)
        return r.stdout + r.stderr

    backend = ("[odoo-agent pick] Odoo 20.0, OWL 3.0: backend form of shop.order #4, action shop.action_orders\n"
               "element: <input> .o_input.o_shop_note, field note (shop_note widget)\n"
               "components (inner < outer): NoteField (shop.NoteField) < Field (web.Field)\n"
               "css rules:\n  .o_form_view .o_shop_note {color: red} (web.assets_web.css)\n"
               "html: <input class=\"o_input o_shop_note\" id=\"note_0\">\n")
    out = pick(backend)
    lxml = "no python with lxml" not in out
    assert "NoteField [shop] addons/shop/static/src/note_field.js:3" in out, out
    assert "template shop.NoteField [shop] addons/shop/static/src/note_field.xml:2" in out, out
    assert "template extended by [shop_plus] addons/shop_plus/static/src/note_field.xml:2" in out, out
    assert "patched by [shop_plus] addons/shop_plus/static/src/note_patch.js:3" in out, out
    assert "registry fields:shop_note" in out, out
    assert "[shop] addons/shop/static/src/shop.scss:2" in out, out          # the nested .o_shop_note, not a bundle
    if lxml:
        # the field comes from the inheriting view: tested on the FINAL arch, which file:line put it there
        assert "//field[@name='note']  matches 1 node in shop.view_order_form" in out, out
        assert "addons/shop_plus/views/views.xml:7, added by shop_plus.view_order_form_plus" in out, out
        assert '<field name="inherit_id" ref="shop.view_order_form"/>' in out, out
        # name sits twice in the final arch (the form and the x2many list): narrowed to the form's one
        out2 = pick(backend.replace("field note (shop_note widget)", "field name (char widget)").replace("NoteField (shop.NoteField) < ", ""))
        assert "matches 2, narrowed to this one" in out2 and "under: form > sheet\n" in out2, out2

    portal = ("[odoo-agent pick] Odoo 20.0, OWL 3.0: portal page ir.ui.view(5,), view shop.portal_orders\n"
              "kind: portal\nview: shop.portal_orders\nelement: <a> .o_shop_link \"S0001\"\n"
              "path: body > div.o_shop_list > a.o_shop_link\n"
              "css rules: 1 of 1 matched rules shown, 0 cut\n  .o_shop_list .o_shop_link { color: blue } (web.assets_frontend)\n"
              "html: <a href=\"/my/orders/1\" class=\"o_shop_link\" id=\"order_link\"><span>S0001</span></a>\n")
    out = pick(portal)
    assert "[shop] addons/shop/static/src/shop.scss:6" in out, out
    if lxml:
        assert "//a[@id='order_link']  matches 1 node in shop.portal_order_row" in out, out   # id set by the extension
        assert "t-call chain: shop.portal_orders -> shop.portal_order_row" in out, out
        assert 'inherit_id="shop.portal_order_row"' in out, out

        # no view in the pack (a public visitor): Odoo 20's body class, else the controller of the route
        bare = portal.replace(", view shop.portal_orders", "").replace("view: shop.portal_orders\n", "")
        out = pick(bare.replace("kind: portal\n", "kind: portal\nbody class: o_shop_portal_orders o_lazy\n"))
        assert "//a[@id='order_link']  matches 1 node in shop.portal_order_row" in out, out
        out = pick(bare.replace("kind: portal\n", "kind: portal\nurl: http://x/my/shop  (route /my/shop)\n"))
        assert "main view shop.portal_orders (not in the pack: from the route /my/shop: Shop.shop" in out, out
        assert "matches 1 node in shop.portal_order_row" in out, out

    # the short pick (click) parses and resolves; the short output (default) keeps the view,
    # the tested xpath and the snippet, drops the chain / css / next; a bare xpath (Alt+click) finds its view
    short = ("[odoo-agent pick] Odoo 20.0, OWL 3.0: backend form of shop.order #4, action shop.action_orders\n"
             "url: http://x/odoo/action-1/4\nelement: <input> .o_input.o_shop_note\nfield: note (shop_note widget)\n"
             "xpath: //field[@name='note']\ncomponent: NoteField (shop.NoteField)\n"
             "run odoo_pick on this for sources, a tested xpath and the inherit snippet\n")
    sp = cmd_pick.parse(short)
    # the identifier lines of a backend pick: action = its xml id (id, model in brackets), the others as labels
    ids = cmd_pick.parse(short + "action: shop.action_orders (id 1, shop.order)\nrecord: shop.order,4\nbutton: action_done (object)\n")
    assert (ids["action"], ids["record"], ids["labels"]["button"]) == ("shop.action_orders", "shop.order,4", "action_done (object)"), ids
    # the lens build line, and the old picker: line of picks copied before the rename
    assert cmd_pick.parse(short + "lens build: 1a2b3c4\n")["build"] == "1a2b3c4" == cmd_pick.parse(short + "picker: 1a2b3c4\n")["build"]
    assert (sp["kind"], sp["model"], sp["field"], sp["xpaths"], sp["comps"]) == (
        "backend", "shop.order", "note", ["//field[@name='note']"], [("NoteField", "shop.NoteField")]), sp
    tp = cmd_pick.parse("[odoo-agent pick] Odoo 20.0: portal page\ntemplate: shop.portal_orders (guess from body class "
                        "o_shop_portal_orders)\nelement: <a> .o_shop_link #order_link\nxpath: //a[@id='order_link']\n")
    assert (tp["kind"], tp["view_xmlid"], tp["template_guess"], tp["labels"]["body class"], tp["attrs"]) == (
        "portal", "", "shop.portal_orders", "o_shop_portal_orders", {"id": "order_link"}), tp
    assert cmd_pick.parse("[odoo-agent pick] Odoo 17.0: portal page\ntemplate: shop.portal_orders\n")["view_xmlid"] == "shop.portal_orders"
    if lxml:
        out = pick(short, full=False)
        assert "//field[@name='note']  matches 1 node in shop.view_order_form" in out and "component: NoteField" in out, out
        assert "## " not in out and "bundle file" not in out and "patched by" not in out and len(out.splitlines()) <= 20, out
        out = pick("[odoo-agent pick] Odoo 20.0: portal page\ntemplate: shop.portal_orders (guess from body "
                   "class o_shop_portal_orders)\nelement: <a> .o_shop_link #order_link\nxpath: //a[@id='order_link']\n", full=False)
        assert "//a[@id='order_link']  matches 1 node in shop.portal_order_row" in out, out
        out = pick("//field[@name='note']", full=False)
        assert "exactly 1 node in 1" in out and 'ref="shop.view_order_form"' in out and "views.xml:7" in out, out
        # Alt+click with the page's identifier lines under the xpath: the xpath line is what is tested
        out = pick("//field[@name='note']\nview: form shop.view_order_form (id 7)\nrecord: shop.order,4\n"
                   "action: shop.action_orders (id 1, shop.order)\n", full=False)
        assert "exactly 1 node in 1" in out and 'ref="shop.view_order_form"' in out, out
        out = pick("//div[hasclass('o_shop_list')]/t[1]", full=False)      # Studio-style anchor + position, qweb
        assert "shop.portal_orders" in out and 'inherit_id="shop.portal_orders"' in out, out
        # several nodes: narrowed by name ancestor / Studio position, never by text
        out = pick("//field[@name='name']", full=False)
        assert "2 nodes, e.g. " in out and "//field[@name='line_ids']//field[@name='name']" in out, out
        assert "@string" not in out and "normalize-space" not in out, out

    # unknown names: said plainly, no traceback
    out = pick("[odoo-agent pick] Odoo 20.0: backend form of no.such #1\nelement: <div> .o_nothing\n"
               "components (inner < outer): NoSuchThing (x.NoSuchThing)\ncss rules:\n  .o_nothing {color: red} (x.css)\n")
    assert "Traceback" not in out and "NoSuchThing: not in the source index" in out, out
    assert "no .scss / .css file under the addons paths defines .o_nothing" in out, out
    out = pick("hello, no pack here")
    assert "no [odoo-agent pick] line" in out and "Traceback" not in out, out

    # show <view | template> --resolved / --xpath: the final arch, each node with the module that put it there, and an
    # inherit xpath tested on it; show <Component>: the registry entries that put it on screen
    def show(*args):
        r = subprocess.run([sys.executable, TOOL, "show", *args, "-p", os.path.join(src, "addons")], cwd=src, env=env,
                           capture_output=True, text=True)
        return r.stdout + r.stderr
    out = show("NoteField")
    assert "NoteField is registered as fields:shop_note (addons/shop/static/src/note_field.js:7)" in out, out
    if lxml:
        out = show("shop.view_order_form", "--resolved")
        assert "final arch after 2 extension(s)" in out, out
        assert '<field name="note" widget="shop_note">    <- added by shop_plus.view_order_form_plus addons/shop_plus/views/views.xml:7' in out, out
        # Odoo 18+ joins a python attribute as python ((a) or (b)), any other one with the separator
        assert '<field name="line_ids" readonly="(state == \'done\') or (not name)" class="o_a o_b">' in out, out
        assert "readonly,class set by shop_plus.view_order_form_flags addons/shop_plus/views/flags.xml:6" in out, out
        out = show("shop.portal_order_row", "--resolved")
        assert 'id="order_link">' in out and "id set by shop_plus.portal_order_row_plus" in out, out
        out = show("shop.view_order_form", "--xpath", "//field[@name='note']")
        assert "1 node(s)" in out and "added by shop_plus.view_order_form_plus" in out and 'ref="shop.view_order_form"' in out, out
        out = show("shop.view_order_form", "--xpath", "//field[@name='nte']")
        assert "0 node(s)" in out and "closest nodes" in out and "//field[@name='note']" in out, out
        out = show("shop.view_order_form", "--xpath", "//field[@name='name']")
        assert "2 node(s)" in out and "Odoo locates the FIRST match" in out, out
        out = show("shop.view_order_form", "--resolved", "--xpath", "//field[@name='line_ids']")
        assert '<list>' in out and '<field name="note"' not in out, out           # only that node's part
        out = show("shop.NoteField", "--resolved")
        assert '<span class="o_shop_hint">    <- added by shop_plus:' in out, out

# odoo_show (MCP) passes resolved / xpath on; a long final arch is cut with the hint to ask for one part
from unittest import mock  # noqa: E402
from odoo_agent import mcp_server  # noqa: E402
got = []
with mock.patch.object(mcp_server, "_on_here", return_value=True), \
        mock.patch.object(mcp_server, "show_many", lambda t, extra: (got.append((t, extra)), ("x", False))[1]):
    mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "odoo_show", "arguments": {
        "target": "sale.view_order_form", "resolved": "true", "xpath": "//field[@name='partner_id']"}}})
assert got == [("sale.view_order_form", ["--resolved", "--xpath", "//field[@name='partner_id']"])], got
big = "# sale.view_order_form [sale]: final arch after 3 extension(s) in load order\n" + "<field name='x'>\n" * 400
assert "pass xpath=<a group, page or div of it> with resolved=true" in mcp_server.cap(big, "odoo_show")
print("ok" + ("" if lxml else " (no python with lxml: xpath checks skipped)"))

# a field typed with its model in front is the bare field of that model
from odoo_agent import cmd_pick as _cp  # noqa: E402
_p = _cp.parse("[odoo-agent pick] Odoo 19.0, OWL 2: backend form of res.partner #1\nfield: res.partner.name\n")
assert _p["field"] == "name", _p
print("ok: pick: a field with its model in front")
