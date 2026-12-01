"""Run: python3 tests/test_review_fixes.py
Checks false alarms and bugs found on core code or input, each reduced to the smallest case; failing cases are listed.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
import traceback
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import verify_data, verify_removed  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def module(d):
    mod = os.path.join(d, "mod")
    write(mod, "__manifest__.py", "{'name': 'm', 'data': ['data/demo.xml']}")
    return mod


def case_load_order_redeclared(d):
    """A record defined, used, then declared again further down to update it (odoo20 sale/data/sale_demo.xml :239 /
    :252 / :574) is defined BEFORE the use: only the first definition counts."""
    mod = module(d)
    lines = ['<odoo>', '<record id="so_9" model="sale.order"/>', '<record id="l1" model="sale.order.line">',
             '<field name="order_id" ref="so_9"/>', '</record>', '<record id="so_9" model="sale.order">',
             '<field name="note">x</field>', '</record>', '<record id="l2" model="sale.order.line">',
             '<field name="order_id" ref="so_late"/>', '</record>', '<record id="so_late" model="sale.order"/>', '</odoo>']
    p = write(mod, "data/demo.xml", "\n".join(lines))
    got = verify_data.check_load_order(p, lines, set(range(1, len(lines) + 1)), mod, {})
    assert [f[0] for f in got] == [10], got                     # only the real forward reference


def case_load_order_inherits_parent_id(d):
    """A record of an _inherits model also gets its parent's xml id <id>_<parent model> (odoo20 orm/models.py:4715):
    odoo20 mrp/data/mrp_demo.xml:139 refers to product_product_computer_desk_leg_product_template."""
    mod = module(d)
    lines = ['<odoo>', '<record id="desk_leg" model="product.product"/>', '<record id="b" model="mrp.bom">',
             '<field name="product_tmpl_id" ref="desk_leg_product_template"/>', '</record>',
             '<record id="c" model="mrp.bom">', '<field name="product_tmpl_id" ref="nothing_product_template"/>',
             '</record>', '</odoo>']
    p = write(mod, "data/demo.xml", "\n".join(lines))
    got = verify_data.check_load_order(p, lines, set(range(1, len(lines) + 1)), mod, {})
    assert [f[0] for f in got] == [7], got


def case_removed_name_tuple_assign(d):
    """An attribute the test class assigns itself in a tuple (odoo20 sale/tests/test_product_attribute_value.py:30
    `cls.product_template, cls.archived_template = ...`) is not a removed field."""
    mod = module(d)
    keep = verify_removed.removed_names
    verify_removed.removed_names = lambda ix: {"product_template", "users_gone"}
    try:
        py = ["class T:", "    _inherit = 'x.y'", "    def setUpClass(cls):",
              "        cls.product_template, cls.other = cls.env['product.template'].create([{}, {}])",
              "    def test_x(self):", "        self.product_template.name", "        self.users_gone.name"]
        got = verify_removed.check_removed_names(None, py, set(range(1, len(py) + 1)), mod, {})
    finally:
        verify_removed.removed_names = keep
    assert [(f[0], f[1]) for f in got] == [(7, "ERROR")], got


def case_removed_name_other_file_and_owl(d):
    """`cls.scrap_location = ...` in the module's tests/common.py (odoo20 stock/tests/common.py:141) read in another
    test file is not a removed field; `this.favorite` in an OWL template (odoo20 stock/static/src/allocation_report/
    out_line/out_line.xml:26) is a JS object, not a record."""
    mod = module(d)
    write(mod, "tests/common.py", "class C:\n    @classmethod\n    def setUpClass(cls):\n        cls.scrap_location = 1\n")
    keep = verify_removed.removed_names
    verify_removed.removed_names = lambda ix: {"scrap_location", "favorite", "datas"}
    try:
        py = ["class T(C):", "    _inherit = 'x.y'", "    def test_x(self):", "        self.scrap_location.id"]
        got = verify_removed.check_removed_names(None, py, {1, 2, 3, 4}, mod, {})
        assert got == [], got
        xml = ['<t t-name="x"><span t-if="o.favorite"/><span t-out="photo.datas"/>'
               '<t t-if="is_view_active(\'website_sale.favorite\')"/><t t-call="website_sale.favorite"/></t>']
        got = verify_removed.check_removed_names_xml(None, xml, {1}, mod, {}, os.path.join(mod, "views", "t.xml"))
        assert sorted(f[3].split(" in a")[0] for f in got) == ["o.favorite", "photo.datas"], got
        got = verify_removed.check_removed_names_xml(None, ['<span t-if="this.favorite"/>'], {1}, mod, {},
                                                     os.path.join(mod, "static", "src", "t.xml"))
        assert got == [], got
    finally:
        verify_removed.removed_names = keep


def case_removed_name_test_base_other_module(d):
    """`self.scrap_location` in a TestCase whose base class comes from ANOTHER module (odoo20 mrp/tests/
    test_order.py:1373, set in odoo.addons.stock.tests.common) is a test attribute; in a model class it is a read."""
    mod = module(d)
    keep = verify_removed.removed_names
    verify_removed.removed_names = lambda ix: {"scrap_location"}
    try:
        py = ["from odoo.addons.stock.tests.common import TestStockCommon", "class T(TestStockCommon):",
              "    def test_x(self):", "        self.scrap_location.id", "class M(models.Model):", "    _inherit = 'stock.move'",
              "    def f(self):", "        return self.scrap_location"]
        got = verify_removed.check_removed_names(None, py, set(range(1, 9)), mod, {})
    finally:
        verify_removed.removed_names = keep
    assert [f[0] for f in got] == [8], got


def case_owl_inherit_selector(d):
    """An OWL template's t-inherit xpath may select on a translated attribute (odoo20 mrp/static/src/mrp_forecasted/
    forecasted_buttons.xml:4 //button[@title='Replenish']); a server view may not."""
    from odoo_agent import verify_data as vd
    keep = vd._translated_attrs
    vd._translated_attrs = lambda src: {"string", "title"}
    try:
        line = ['<xpath expr="//button[@title=\'Replenish\']" position="after">']
        ix = SimpleNamespace(src="")
        assert vd.check_inherit_selectors(ix, line, {1}, "/m/static/src/b.xml") == []
        assert [f[1] for f in vd.check_inherit_selectors(ix, line, {1}, "/m/views/b.xml")] == ["ERROR"]
    finally:
        vd._translated_attrs = keep


def case_env_class_attribute(d):
    """`self.env['procurement.group'].Procurement(...)` (odoo18 mrp/tests/test_procurement.py:590) calls a class
    attribute (a namedtuple), not a removed method; a lowercase unknown method is still reported."""
    from odoo_agent import verify_framework as vf, verify_module as vm
    mod = module(d)
    keep = vf.member_hits, vf.all_member_names, vf.chain_models, vm.framework_method
    vf.member_hits, vf.all_member_names, vf.chain_models = (lambda ix, m, n: ([], None)), (lambda ix, ms: []), (lambda ix, m: [m])
    vm.framework_method = lambda ix, name: False
    try:
        py = ["def f(env):", "    env['procurement.group'].Procurement(1, 2)", "    env['procurement.group'].run_gone()"]
        got = vf.check_env_methods(SimpleNamespace(q=lambda *a: [(1,)]), py, {1, 2, 3}, mod, {})
    finally:
        vf.member_hits, vf.all_member_names, vf.chain_models, vm.framework_method = keep
    assert [(f[0], f[2]) for f in got] == [(3, "api")], got


def case_abstract_depends(d):
    """An AbstractModel's @api.depends names fields its concrete models add (odoo18 stock/models/
    stock_replenish_mixin.py:17): the registry never resolves it (odoo20 orm/registry.py:731), so no ERROR; the same
    path on a regular model still is one."""
    from odoo_agent import verify, verify_paths as vp
    keep = vp.member_hits, vp.Types, verify.closure, verify.pending_fields
    vp.member_hits = lambda ix, m, n: ([], None)
    vp.Types = lambda ix: SimpleNamespace(comodel=lambda m, f: None)
    verify.closure, verify.pending_fields = (lambda ix, mod: set()), (lambda vfs, ix=None: {})
    try:
        py = ["from odoo import api, fields, models", "class M(models.AbstractModel):", "    _name = 'x.mixin'",
              "    @api.depends('product_id')", "    def _c(self):", "        pass",
              "class R(models.Model):", "    _name = 'x.real'", "    @api.depends('product_id')", "    def _c(self):",
              "        pass"]
        got = vp.check_paths(None, py, set(range(1, 12)), "x", {})
    finally:
        vp.member_hits, vp.Types, verify.closure, verify.pending_fields = keep
    assert [(f[0], f[1]) for f in got] == [(9, "ERROR")], got


def case_mcp_stdin(d):
    """The MCP server's stdin is the protocol channel: an in-process command that reads stdin (odoo_pick with pack '-',
    cmd_pick.load) consumed every later request and the server never answered again."""
    import io
    from odoo_agent import cli, mcp_server
    seen, keep, keep_in = [], cli.main, sys.stdin
    cli.main = lambda argv: seen.append(sys.stdin.read()) or 0
    sys.stdin = io.StringIO('{"jsonrpc": "2.0", "id": 3, "method": "ping"}\n')
    try:
        mcp_server.call(["pick", "-"])
        rest = sys.stdin.read()
    finally:
        cli.main, sys.stdin = keep, keep_in
    assert seen == [""] and '"ping"' in rest, (seen, rest)


def case_saas_checkout(d):
    """A saas checkout (release.py `version_info = ('saas~17', 4, ...)`) next to a normal one crashed the installer's
    and init's sorted(..., key=int) with ValueError."""
    import contextlib
    import io
    from odoo_agent import cmd_init, detect, install
    srcs = []
    for name, ver in (("odoo_saas", "('saas~17', 4, 0, 'final', 0, '')"), ("odoo20", "(20, 0, 0, FINAL, 0, '')")):
        write(d, f"{name}/odoo-bin", "")
        write(d, f"{name}/odoo/release.py", f"version_info = {ver}\n")
        srcs.append(os.path.join(d, name))
    keep = detect.checkouts, detect.checkout_for, detect.config
    detect.checkouts, detect.config = (lambda roots=None: tuple(srcs)), (lambda: {})
    detect.checkout_for = lambda major: ""
    try:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            install.pick_checkouts(False, True)
        assert "Odoo 20" in out.getvalue(), out.getvalue()
        notes = cmd_init.conversation(os.path.join(d, "outside"), ["--yes"])[3]
        assert len(notes) == 1 and notes[0].startswith("no Odoo 20 checkout here"), notes
    finally:
        detect.checkouts, detect.checkout_for, detect.config = keep


def case_init_same_name_card(d):
    """`odoo-agent init` in a second folder with the same name and version (two `my_project` folders of Odoo 18)
    wrote projects/my_project-18.md over the FIRST project's card."""
    import contextlib
    import io
    from odoo_agent import cmd_init
    cards = os.path.join(d, "cards")
    first = write(cards, "my_project-18.md", "path: /w/odoo18/project_18/my_project\n\nmy house rules\n")
    keep, keep_env = cmd_init.conversation, os.environ.get("ODOO_AGENT_CARDS")
    os.environ["ODOO_AGENT_CARDS"] = cards
    cmd_init.conversation = lambda path, argv: ("my_project-18.md", "path: /w/odoo18/other/my_project\n\nnew\n", [], [])
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            cmd_init.run(["/w/odoo18/other/my_project", "--yes"])
    finally:
        cmd_init.conversation = keep
        if keep_env is None:
            os.environ.pop("ODOO_AGENT_CARDS")
        else:
            os.environ["ODOO_AGENT_CARDS"] = keep_env
    assert "my house rules" in open(first).read(), open(first).read()
    assert sorted(os.listdir(cards)) == ["my_project-18-2.md", "my_project-18.md"], os.listdir(cards)


def case_py310_fstrings(d):
    """The installer accepts Python 3.10+ (install.py main), but an f-string with a backslash or its own quote inside
    {} only parses from 3.12 (PEP 701): one such line makes its whole file fail to import on 3.10 / 3.11."""
    import glob
    import io
    import tokenize
    root = os.path.join(HERE, "..")
    bad = []
    for f in glob.glob(os.path.join(root, "odoo_agent", "*.py")) + glob.glob(os.path.join(root, "bin", "*")):
        try:
            toks = list(tokenize.generate_tokens(io.StringIO(open(f, encoding="utf-8").read()).readline))
        except (OSError, UnicodeDecodeError, tokenize.TokenError, SyntaxError):
            continue
        stack = []
        for t in toks:
            if t.type == tokenize.FSTRING_START:
                stack.append([t.string.lstrip("rRfFbBuU")[:1], t.start[0], False])
            elif t.type == tokenize.FSTRING_END:
                q, ln, b = stack.pop()
                if b:
                    bad.append(f"{os.path.basename(f)}:{ln}")
            elif stack and t.type != tokenize.FSTRING_MIDDLE and ("\\" in t.string or (
                    t.type == tokenize.STRING and t.string.lstrip("rRbBuU")[:1] == stack[-1][0])):
                stack[-1][2] = True
    assert not bad, f"f-strings that need Python 3.12: {bad}"


def case_since_unknown_rev(d):
    """`odoo-check --since origin/mian` (a typo) made every diff empty and exited 0 as if all were clean."""
    import subprocess
    git = lambda *a: subprocess.run(["git", "-c", "user.email=r@x", "-c", "user.name=r", *a], cwd=d,  # noqa: E731
                                    capture_output=True, text=True, check=True)
    write(d, "a.txt", "x\n")
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "base")
    check = os.path.join(HERE, "..", "bin", "odoo-check")
    bad = subprocess.run([sys.executable, check, "--since", "origin/mian"], cwd=d, capture_output=True, text=True)
    good = subprocess.run([sys.executable, check, "--since", "HEAD"], cwd=d, capture_output=True, text=True)
    assert bad.returncode != 0 and "does not know this revision" in bad.stderr, (bad.returncode, bad.stderr)
    assert good.returncode == 0, good.stdout + good.stderr


def case_odd_files(d):
    """odoo-check on odd files: a UTF-8 BOM is fine for Python (it gave a false ERROR [syntax] U+FEFF); a latin-1 .py
    without a coding line does not import (it passed every check, bytes dropped by errors='ignore'); a truncated XML
    file got no finding at all. Outside an Odoo checkout: only the per-file checks run."""
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("odoo_check_t", os.path.join(HERE, "..", "bin", "odoo-check"))
    oc = importlib.util.module_from_spec(importlib.util.spec_from_loader("odoo_check_t", loader))
    loader.exec_module(oc)
    mod = module(d)
    files = {"models/bom.py": "﻿x = 1\n".encode(), "models/latin.py": "# caf\xe9\nx = 1\n".encode("latin-1"),
             "models/cookie.py": "# -*- coding: latin-1 -*-\n# caf\xe9\nx = 1\n".encode("latin-1"),
             "views/v.xml": b"<odoo><record id='v' model='ir.ui.view'>\n", "views/ok.xml": b"<odoo/>\n", "views/empty.xml": b""}
    cwd = os.getcwd()
    try:
        got = {}
        for rel, body in files.items():
            p = os.path.join(mod, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "wb").write(body)
            got[rel] = [(f[1], f[2], f[3]) for f in oc.check_file(p) if f[3] in ("syntax", "xml")]
    finally:
        os.chdir(cwd)
    assert got == {"models/bom.py": [], "models/latin.py": [(1, "ERROR", "syntax")], "models/cookie.py": [],
                   "views/v.xml": [(2, "ERROR", "xml")], "views/ok.xml": [], "views/empty.xml": []}, got


def case_own_models_redeclared(d):
    """`_name = 'crm.team'` + `_inherit = ['mail.alias.mixin', 'crm.team']` (odoo19 crm/models/crm_team.py:19) extends
    crm.team: it is not one of the module's own models."""
    from odoo_agent.own_module import own_models
    mod = os.path.join(d, "crm_x")
    write(mod, "models/team.py", "class Team(models.Model):\n    _name = 'crm.team'\n    _inherit = ['mail.alias.mixin', 'crm.team']\n"
                                 "\n\nclass Lead(models.Model):\n    _name = 'crm.x.lead'\n    _inherit = ['mail.thread']\n")
    assert own_models(mod) == {"crm.x.lead"}, own_models(mod)


def case_js_alias_import(d):
    """An 18 / 19 legacy test helper is found by its `@odoo-module alias=` header (odoo18
    web/static/tests/legacy/helpers/utils.js), not by its path."""
    from odoo_agent.verify_runtime import check_js_imports
    mod = module(d)
    addons = os.path.join(d, "addons")
    write(addons, "web/__manifest__.py", "{'name': 'web'}")
    write(addons, "web/static/tests/legacy/helpers/utils.js",
          "/** @odoo-module alias=@web/../tests/helpers/utils default=false */\nexport function click() {}\n")
    ix = SimpleNamespace(root_of={"web": addons}, src="")
    js = ['/** @odoo-module **/', 'import { click } from "@web/../tests/helpers/utils";',
          'import { nope } from "@web/../tests/helpers/utils";', 'import { x } from "@web/../tests/helpers/gone";']
    jp = write(mod, "static/tests/t.js", "\n".join(js))
    got = check_js_imports(ix, jp, js, {1, 2, 3, 4}, mod, {})
    assert [(f[0], f[3][:40]) for f in got] == [(3, '"@web/../tests/helpers/utils" exports no'),
                                                (4, 'import from "@web/../tests/helpers/gone"')], got


def case_ordering_pending_in_one_batch(d):
    """A batch writes the model file, then models/__init__.py; the view, then the manifest entry (cli-compare review
    rows 1033 / 1045): between the two edits the finding says pending."""
    from odoo_agent import verify
    from odoo_agent.own_module import PENDING
    mod = module(d)
    write(mod, "__init__.py", "from . import models\n")
    write(mod, "models/__init__.py", "from . import loan\n")
    py = ["from odoo import models", "class S(models.TransientModel):", "    _inherit = 'res.config.settings'"]
    pp = write(mod, "models/settings.py", "\n".join(py))
    imp = [f for f in verify.check_registration(SimpleNamespace(src=""), pp, py, {1, 2, 3}, mod, {}) if f[2] == "not-imported"]
    assert len(imp) == 1 and imp[0][1] == "ERROR" and PENDING in imp[0][3], imp
    assert "`from . import settings`" in imp[0][3], imp
    # a whole package (controllers/ with its own __init__.py) missing from the module's __init__.py blocks at once
    write(mod, "controllers/__init__.py", "from . import main\n")
    cp = write(mod, "controllers/main.py", "from odoo import http\nclass C(http.Controller):\n    pass\n")
    imp = [f for f in verify.check_registration(SimpleNamespace(src=""), cp, ["from odoo import http"], {1}, mod, {})
           if f[2] == "not-imported"]
    assert len(imp) == 1 and PENDING not in imp[0][3] and "`from . import controllers`" in imp[0][3], imp
    write(mod, "views/settings.xml", '<odoo><record id="action_settings" model="ir.actions.act_window"/></odoo>')
    menu = ['<odoo>', '<menuitem id="m" action="action_settings"/>', '<menuitem id="n" action="action_gone"/>', '</odoo>']
    write(mod, "__manifest__.py", "{'name': 'm', 'data': ['data/demo.xml']}")
    mp = write(mod, "data/demo.xml", "\n".join(menu))
    got = verify_data.check_load_order(mp, menu, {1, 2, 3, 4}, mod, {})
    assert [(f[0], PENDING in f[3]) for f in got] == [(2, True), (3, False)], got
    assert "views/settings.xml" in got[0][3], got


failed = []
def case_load_order_update_xmlids(d):
    """<function model="ir.model.data" name="_update_xmlids"> with {'xml_id': 'mod.loc_stock', ...} creates the id
    (odoo20 stock/data/stock_data.xml:64; stock_demo.xml refers to stock.stock_location_stock)."""
    mod = module(d)
    lines = ['<odoo>', '<function model="ir.model.data" name="_update_xmlids">',
             """<value model="base" eval="[{'xml_id': 'mod.loc_stock', 'record': obj().env.ref('mod.wh').lot_stock_id}]"/>""",
             '</function>', '<record id="q" model="stock.quant"><field name="location_id" ref="mod.loc_stock"/></record>',
             '<record id="r" model="stock.quant"><field name="location_id" ref="mod.loc_none"/></record>', '</odoo>']
    p = write(mod, "data/demo.xml", "\n".join(lines))
    got = verify_data.check_load_order(p, lines, set(range(1, len(lines) + 1)), mod, {})
    assert [f[0] for f in got] == [6], got


for name, fn in [(n, f) for n, f in list(globals().items()) if n.startswith("case_")]:
    with tempfile.TemporaryDirectory() as tmp:
        try:
            fn(tmp)
        except (Exception, SystemExit):  # noqa: BLE001  (a SystemExit inside a check is a failure too)
            failed.append(name)
            traceback.print_exc()
assert not failed, failed
print("ok")

# load-order on an access csv's group cell spells out the cell and the manifest order (flagged 7 times, the install
# stayed broken: the model did not see what to write)
with tempfile.TemporaryDirectory() as d:
    mod = os.path.join(d, "mod")
    write(mod, "__manifest__.py", "{'name': 'm', 'data': ['security/ir.access.csv', 'security/groups.xml']}")
    write(mod, "security/groups.xml", '<odoo><record id="group_m_user" model="res.groups"/></odoo>')
    csv_lines = ["id,name,model_id,group_id/id,operation,domain", "a_user,a,x.a,group_m_user,crud,",
                 "a_bad,a,x.a,group_m_nope,r,"]
    p = write(mod, "security/ir.access.csv", "\n".join(csv_lines))
    got = {f[0]: f[3] for f in verify_data.check_load_order(p, csv_lines, {1, 2, 3}, mod, {})}
    assert "Write the cell as mod.group_m_user" in got[2] and "list 'security/groups.xml' ABOVE " \
        "'security/ir.access.csv'" in got[2], got
    assert "one of your groups (mod.group_m_user) or a core group such as base.group_user" in got[3], got
print("ok: access csv group cell")

# xml ids of other modules must exist: ref() inside eval, ref=, groups= (a build implied repair.group_repair_user, no
# such id on 19; a test run found it). Soft refs, ids made by Odoo or by a module's code, and CSV / base ids are fine
_s19 = os.path.expanduser("~/workspace/odoo19")
if os.path.isdir(os.path.join(_s19, "odoo")):
    from odoo_agent import project as _project  # noqa: E402
    from odoo_agent.index import Index as _Index  # noqa: E402
    from odoo_agent.verify_data import check_foreign_xmlids  # noqa: E402
    _ix = _Index(*_project.resolve_roots(None, None, cwd=_s19))
    _L = ['<field name="implied_ids" eval="[Command.link(ref(\'repair.group_repair_user\'))]"/>',
          '<field name="x" ref="stock.group_stock_user" groups="base.group_user,!base.group_portal"/>',
          '<field name="y" eval="ref(\'repair.nothing_here\', False)"/>',
          '<field name="m" ref="sale.model_sale_order"/><field name="l" ref="base.lang_en"/><field name="s" ref="base.state_us_1"/>',
          '<field name="c" ref="stock.stock_location_stock"/>',
          '<field name="g" ref="sale.group_sale_salesman"/>']
    _got = check_foreign_xmlids(_ix, _L, set(range(1, len(_L) + 1)), "warranty_claim")
    assert [(f[0], f[2]) for f in _got] == [(1, "xmlid"), (6, "xmlid")], _got
    assert "sales_team.group_sale_salesman" in _got[1][3], _got[1][3]
    print("ok: foreign xml ids")

# a test class has no model, but its env['x'] records are typed: a lambda read a field mail.mail does not have
_s20 = os.path.expanduser("~/workspace/odoo20")
if os.path.isdir(os.path.join(_s20, "odoo")):
    from odoo_agent import project as _project  # noqa: E402
    from odoo_agent.index import Index as _Index  # noqa: E402
    from odoo_agent.verify_flow import check_field_reads  # noqa: E402
    _ix20 = _Index(*_project.resolve_roots(None, None, cwd=_s20))
    with tempfile.TemporaryDirectory() as _d:
        _md = os.path.join(_d, "m_mail")
        os.makedirs(os.path.join(_md, "tests"))
        _T = ["from odoo.tests.common import TransactionCase", "", "", "class TestX(TransactionCase):", "",
              "    def test_mail(self):", "        mails = self.env['mail.mail'].search([])",
              "        sent = mails.filtered(lambda m: m.mail_template_id)", "        ok = mails.filtered(lambda m: m.mail_message_id)"]
        _got = check_field_reads(_ix20, _T, set(range(1, len(_T) + 1)), _md, {})
        assert [(f[0], "mail_template_id" in f[3]) for f in _got] == [(8, True)], _got
    print("ok: field reads in test classes")

# an anchor added by a sibling view of higher priority (account's settings view, 40) is not there yet for a view of
# default priority extending the same parent (proven: the install fails); extending account's view is fine
if os.path.isdir(os.path.join(_s20, "odoo")):
    from odoo_agent.verify_data import _late_adder  # noqa: E402
    _body = '<field name="inherit_id" ref="base.res_config_settings_view_form"/>'
    _late = _late_adder(_ix20, "base.res_config_settings_view_form", _body, "app", [("name", "account")])
    assert _late == ("account.res_config_settings_view_form", 40, 16), _late
    assert _late_adder(_ix20, "base.res_config_settings_view_form", _body + '<field name="priority" eval="50"/>', "app",
                       [("name", "account")]) is None
    assert _late_adder(_ix20, "account.res_config_settings_view_form", _body, "app", [("name", "account")]) is None
    print("ok: anchor added by a later sibling view")

# upload-list: a route parameter (or kw.get) looped as several uploaded files is ONE FileStorage (Odoo merges the
# files into the kwargs as a plain dict); getlist is the way. Read from the checkout's get_http_params
if os.path.isdir(os.path.join(_s20, "odoo")):
    from odoo_agent.verify_portal import check_upload_list  # noqa: E402

    class _IX:
        src = _s20
    _C = ["from odoo import http", "from odoo.http import request", "", "class C(http.Controller):",
          "    @http.route('/my/claim/submit', type='http', auth='user', methods=['POST'])",
          "    def submit(self, problem=None, attachments=(), **post):",
          "        for photo in attachments:",
          "            request.env['ir.attachment'].create({'name': photo.filename, 'raw': photo.read()})",
          "        for f in post.get('docs'):",
          "            f.save('/tmp/x')",
          "        for f in request.httprequest.files.getlist('more'):",
          "            f.read()",
          "        for line in problem.splitlines():",
          "            line.strip()"]
    _got = check_upload_list(_IX, _C, set(range(1, len(_C) + 1)))
    assert [(f[0], f[2]) for f in _got] == [(7, "upload-list"), (9, "upload-list")], _got
    assert "getlist('attachments')" in _got[0][3] and "getlist('docs')" in _got[1][3], _got
    print("ok: upload-list")
