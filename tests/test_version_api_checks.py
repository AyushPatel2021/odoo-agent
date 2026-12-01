"""Run: python3 tests/test_version_api_checks.py
Checks verify_version_api.py, verify_flow, verify_icons and odoo-check access rows on fake Odoo 20 and 17 checkouts:
each fires on the bad form and stays quiet on the fixed one and on the version where the code works.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import index, verify_flow, verify_icons, verify_version_api  # noqa: E402

OC = SourceFileLoader("odoo_check_rk", os.path.join(HERE, "..", "bin", "odoo-check")).load_module()


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def checkout(root, v):
    write(root, "odoo-bin", "")
    write(root, "odoo/release.py", f"version_info = ({v}, 0, 0, 'final', 0, '')\n")
    write(root, "odoo/models.py", "class BaseModel:\n    _name = None\n")
    write(root, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(root, "addons/web/static/src/scss/bootstrap_overridden.scss", "// x\n$variable-prefix: '' !default;\n")
    write(root, "addons/web/__manifest__.py", "{'name': 'web', 'assets': {"
          "'web.assets_backend': [('include', 'web._assets_backend_helpers'), 'web/static/src/**/*'],"
          "'web._assets_backend_helpers': ['web/static/src/scss/bootstrap_overridden.scss'],"
          "'web.assets_frontend': [('include', 'web._assets_frontend_helpers')],"
          "'web._assets_frontend_helpers': [('prepend', 'web/static/src/scss/bootstrap_overridden.scss')]}}")
    uom = "    rounding = fields.Float()\n" if v < 20 else "    def is_zero(self, value):\n        return True\n"
    write(root, "addons/uom/__manifest__.py", "{'name': 'uom', 'depends': ['base']}")
    write(root, "addons/uom/models/uom.py", "from odoo import fields, models\nclass U(models.Model):\n    _name = 'uom.uom'\n"
          "    name = fields.Char()\n" + uom)
    write(root, "addons/stock/__manifest__.py", "{'name': 'stock', 'depends': ['uom']}")
    write(root, "addons/stock/models/move.py", "from odoo import fields, models\nclass M(models.Model):\n    _name = 'stock.move'\n"
          "    quantity = fields.Float()\n    product_uom = fields.Many2one('uom.uom')\n")
    if v >= 19:
        write(root, "odoo/orm/fields.py", "        For instance, all ``'='`` are transformed to ``'in'``, and boolean\n")
    if v >= 20:
        write(root, "addons/web/icons.py", "ICONS = {\n    'check': {\n        'tags': []},\n}\n")
        write(root, "odoo/addons/base/models/ir_access.py", "CRUD_SELECTION = {\n    'crud': 'Create, Read, Update, Delete',\n"
              "    'cr': 'Create, Read',\n    'r': 'Read',\n    'ru': 'Read, Update',\n}\n")
    else:
        write(root, "addons/web/static/src/libs/fontawesome/css/font-awesome.css", ".fa-check:before{}\n.fa-fw{}\n")
        write(root, "addons/web/static/lib/odoo_ui_icons/style.css", ".oi-arrow-right:before{}\n")
    mod = os.path.join(root, "addons", "x_mod")
    write(root, "addons/x_mod/__manifest__.py", "{'name': 'x_mod', 'depends': ['stock'], "
          "'assets': {'web.assets_backend': ['x_mod/static/src/**/*']}}")
    return mod


def rules(found, rule):
    return sorted(f[0] for f in found if f[2] == rule)


PY = ("from datetime import timedelta\nfrom odoo import api, fields, models\nfrom odoo.exceptions import UserError\n"
      "class K(models.Model):\n    _name = 'x.k'\n    date = fields.Date()\n"
      "    def _search_age(self, operator, value):\n"
      "        return [('date', operator, fields.Date.today() - timedelta(days=value))]\n"                 # 8
      "    def _search_ok(self, operator, value):\n"
      "        if operator not in ('in', 'not in', '<', '>'):\n            return NotImplemented\n"
      "        return [('date', operator, value)]\n"
      "    def notify(self):\n        todo = self.env.ref('mail.mail_activity_data_todo')\n"
      "        self.activity_schedule(todo.id, summary='x')\n"                                            # 15
      "        self.activity_schedule(todo, summary='x')\n"                                               # 16
      "        self.activity_schedule(7)\n"                                                                # 17
      "        self.activity_schedule('mail.mail_activity_data_todo', summary='ok')\n"
      "        xid = 'mail.mail_activity_data_todo'\n        self.activity_schedule(xid)\n"
      "    def get_metrics(self):\n        return {}\n"
      "    @api.model\n    def get_ok(self):\n        return {}\n"
      "class L(models.Model):\n    _name = 'x.log'\n    def write(self, vals):\n"                          # 28
      "        raise UserError('append only')\n")
JS = ('export class D extends Component {\n    async load() {\n'
      '        await this.orm.call("x.k", "get_metrics", []);\n'                                           # 3
      '        await this.orm.call(\n            "x.k",\n            "get_metrics"\n        );\n'          # 4
      '        await this.orm.call("x.k", "get_ok", []);\n        await this.orm.call("x.k", "get_metrics", [[]]);\n'
      '        await this.orm.call("x.k", "get_metrics", [this.ids]);\n'
      '        return { icon: "how_to_reg", ok: { icon: "check" } };\n'                                    # 11
      '        await this.orm.call(this.props.resModel, "get_metrics", []);\n'                              # 12
      '        await this.orm.call(this.props.resModel, "get_ok", []);\n    }\n}\n')
MENUS = ('<odoo>\n    <record id="k_settings" model="ir.actions.act_window">\n        <field name="name">S</field>\n'
         '        <field name="res_model">res.config.settings</field>\n    </record>\n'
         '    <menuitem id="k_root" name="K" groups="base.group_user"/>\n'
         '    <menuitem id="k_bad" name="Settings" parent="k_root" action="k_settings"/>\n'                    # 7
         '    <menuitem id="k_ok" name="Settings" parent="k_root" action="k_settings" groups="base.group_system"/>\n'
         '    <menuitem id="k_root2" name="K2" groups="base.group_system"/>\n'
         '    <menuitem id="k_ok2" name="Settings" parent="k_root2" action="k_settings"/>\n'
         '    <menuitem id="k_conf" name="Configuration" groups="base.group_system">\n'
         '        <menuitem id="k_ok3" name="Settings" action="k_settings"/>\n    </menuitem>\n'                 # 12: nested
         '    <menuitem id="k_conf2" name="Configuration" parent="k_root">\n'
         '        <menuitem id="k_bad2" name="Settings" action="k_settings"/>\n    </menuitem>\n</odoo>\n')    # 15

for v in (20, 17):
    with tempfile.TemporaryDirectory() as src:
        os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
        mod = checkout(src, v)
        # styles that draw an icon of their own (read once per checkout, so before the first icon check)
        write(src, "addons/web/static/src/x.scss", "[data-icon='o_custom']::before { content: 'x'; }\n")
        write(src, "addons/web/static/src/core/inject.js", "const css = `.oi-jsdef { color: red; }`;\n")
        write(src, "addons/x_mod/static/src/own.scss", ".fa-own:before { content: 'y'; }\n")
        py = write(src, "addons/x_mod/models/r.py", "")
        ix = index.Index(src, [os.path.join(src, "addons"), os.path.join(src, "odoo", "addons")], quiet=True)
        add = lambda text: set(range(1, len(text.split("\n")) + 1))

        # uom-rounding: gone from uom.uom on 20 only; through a chain, a loop variable, precision_rounding=; the
        # 20 way (u.is_zero) and a currency's rounding stay quiet
        R = ("from odoo import fields, models\nfrom odoo.tools import float_is_zero\nclass R(models.Model):\n"
             "    _name = 'x.r'\n    move_id = fields.Many2one('stock.move')\n    def f(self, moves):\n"
             "        a = self.move_id.product_uom.rounding\n"                                            # 7
             "        for move in moves:\n            float_is_zero(move.quantity, precision_rounding=move.product_uom.rounding)\n"  # 9
             "        uom = self.move_id.product_uom\n        b = uom.rounding  # 11\n"
             "        c = self.move_id.product_uom.is_zero(1.0)\n        d = self.env.company.currency_id.rounding\n"
             "        e = self.product_uom_qty.rounding if False else 0\n")
        L = R.split("\n")
        got = verify_version_api.check_version_api(ix, py, L, add(R), mod, {})
        assert rules(got, "uom-rounding") == ([7, 9, 11] if v == 20 else []), (v, got)
        verify_flow._MDEFS.clear()                       # the field-read check leaves it to uom-rounding (no twin)
        assert not [f for f in verify_flow.check_field_reads(ix, L, add(R), mod, {}) if "rounding" in f[3]], v

        # ir.access.csv operation values (20, labels accepted) / ir.model.access.csv booleans (17)
        out = []
        if v == 20:
            csv = "id,name,model_id,group_id/id,operation,domain\na,a,x.k,base.group_user,rw,\nb,b,x.k,base.group_user,ru,\nc,c,x.k,base.group_user,Read,\n"
            OC.check_access_rows(csv.split("\n"), add(csv), out, src)
        else:
            csv = ("id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink\n"
                   "a,a,model_x_k,base.group_user,1,rw,1,0\nb,b,model_x_k,base.group_user,1,True,1,0\n")
            OC.check_model_access_perms(csv.split("\n"), add(csv), out)
        assert rules(out, "access-row") == [2], (v, out)

        # activity-type, append-only-acl, search-scalar (19+ only)
        write(src, "addons/x_mod/models/k.py", PY)
        acl = "id,name,model_id,group_id/id,operation,domain\nl,l,x.log,base.group_user,cru,\n" if v == 20 else \
            "id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink\nl,l,model_x_log,base.group_user,1,1,1,0\n"
        aclf = write(src, "addons/x_mod/security/" + ("ir.access.csv" if v == 20 else "ir.model.access.csv"), acl)
        found = verify_version_api.check_version_api(ix, os.path.join(mod, "models", "k.py"), PY.split("\n"), add(PY), mod, {})
        assert rules(found, "activity-type") == [15, 16, 17], found
        assert rules(found, "search-scalar") == ([8] if v == 20 else []), found
        assert rules(found, "append-only-acl") == [28], found
        write(src, "addons/x_mod/security/" + os.path.basename(aclf), acl.replace(",cru,", ",r,").replace(",1,1,1,0", ",1,0,0,0"))
        found = verify_version_api.check_version_api(ix, os.path.join(mod, "models", "k.py"), PY.split("\n"), add(PY), mod, {})
        assert rules(found, "append-only-acl") == [], found

        # orm-call-ids, icons in JS
        found = verify_version_api.check_version_api(ix, os.path.join(mod, "static", "src", "k.js"), JS.split("\n"), add(JS), mod, {})
        assert rules(found, "orm-call-ids") == [3, 4, 12], found
        assert rules(found, "icon") == ([11] if v == 20 else []), found
        # icons in XML: 20 names / 17 classes
        x = ('<odoo><template id="t">\n<i class="oi" data-icon="assignment_late"/>\n<i class="oi" data-icon="check"/>\n'
             '<i class="fa fa-assignment-late"/>\n<i class="fa fa-check fa-fw"/>\n<i class="oi oi-arrow-right"/>\n</template></odoo>\n')
        found = verify_icons.check_icons(ix, os.path.join(mod, "views", "v.xml"), x.split("\n"), add(x))
        icons = sorted((f[0], f[1]) for f in found)
        assert icons == ([(2, "ERROR"), (4, "ERROR"), (5, "ERROR"), (6, "ERROR")] if v == 20 else [(4, "ERROR")]), (v, icons)
        # quiet: a name a style draws (20), the bare oi on a button (20), a template-built class, an id, the module's
        # own class, a class a script injects (17)
        x = ('<odoo><template id="t">\n<i class="oi" data-icon="o_custom"/>\n<button icon="oi" data-icon="check"/>\n'
             '<i t-attf-class="fa fa-caret-{{ dir }}"/>\n<div id="fa-resize" class="btn-group"/>\n<i class="fa fa-own"/>\n'
             '<i class="oi oi-jsdef"/>\n<svg class="o_ui_app_icon oi-large"/>\n</template></odoo>\n')
        found = verify_icons.check_icons(ix, os.path.join(mod, "views", "v.xml"), x.split("\n"), add(x))
        assert sorted(f[0] for f in found) == ([4, 6, 7, 8] if v == 20 else []), (v, found)   # 20: fa-/oi- classes are gone

        # bs-prefix: every bundle of the file compiles with prefix '' (a view's inline style: backend + frontend)
        css = ".a { color: var(--bs-border-color); }\n.b { color: var(--border-color); }\n"
        assert rules(verify_version_api.check_styles(src, css.split("\n"), add(css)), "bs-prefix") == [1]
        assert rules(verify_version_api.check_styles(src, css.split("\n"), add(css), os.path.join(mod, "static/src/a.scss")), "bs-prefix") == [1]
        own = ".c { --bs-gap: 2px; margin: var(--bs-gap); }\n"             # the file sets it itself
        assert verify_version_api.check_styles(src, own.split("\n"), add(own)) == []
        write(src, "addons/x_api/__manifest__.py", "{'name': 'x_api', 'assets': {'x_api.assets': ["
              "'web/static/lib/bootstrap/scss/_variables.scss', 'x_api/static/src/a.css']}}")
        assert verify_version_api.check_styles(src, css.split("\n"), add(css), os.path.join(src, "addons/x_api/static/src/a.css")) == []
        assert verify_version_api.check_styles(src, css.split("\n"), add(css), os.path.join(src, "addons/x_api/static/src/b.css")) == []

        # settings-menu
        mp = write(src, "addons/x_mod/views/menus.xml", MENUS)
        found = verify_version_api.check_version_api(ix, mp, MENUS.split("\n"), add(MENUS), mod, {})
        assert rules(found, "settings-menu") == [7, 15], found
    print(f"{v}: ok")
