"""Run: python3 tests/test_core_scope.py
Core mode (odoo_agent/core_scope.py) and the rules that fired on Odoo's own 18 / 19 / 20 code (core sweep):
each core pattern stays quiet and the real mistake still fires.
1. The core boundary on a fake checkout: a module of addons/, odoo/addons, an enterprise tree (and a test module nested
   in one) is core; a custom folder inside the checkout, an untracked module copied into addons/, a module outside the
   checkout are the user's. drop_house drops only house rules (and parse errors of core test fixtures) there.
2. Rules on the real checkouts ~/workspace/odoo18..20 (each skipped when absent).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import core_scope  # noqa: E402
from odoo_agent.verify_module import check_identity  # noqa: E402


def put(path, text=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(text)
    return path


# ── 1. boundary ──
with tempfile.TemporaryDirectory() as d:
    src = os.path.join(d, "odoo20")
    put(os.path.join(src, "odoo-bin"))
    put(os.path.join(src, "odoo", "release.py"), "version_info = (20, 0, 0, 'final', 0, '')\n")
    man = "{'name': 'x', 'author': 'Odoo S.A.'}\n"
    sale = put(os.path.join(src, "addons", "sale", "models", "sale.py"), "# Part of Odoo. See LICENSE file for full copyright and licensing details.\n")
    put(os.path.join(src, "addons", "sale", "__manifest__.py"), man)
    base = put(os.path.join(src, "odoo", "addons", "base", "models", "ir.py"))
    put(os.path.join(src, "odoo", "addons", "base", "__manifest__.py"), man)
    nested = put(os.path.join(src, "odoo", "addons", "base", "tests", "test_modules", "tm", "__manifest__.py"), man)
    put(os.path.join(src, "enterprise_20", "web_enterprise", "__manifest__.py"), man)
    ent = put(os.path.join(src, "enterprise_20", "sign", "models", "s.py"))
    put(os.path.join(src, "enterprise_20", "sign", "__manifest__.py"), man)
    fixture = put(os.path.join(src, "odoo", "addons", "test_assets", "static", "bad.xml"), "<!-- x -->")
    put(os.path.join(src, "odoo", "addons", "test_assets", "__manifest__.py"), man)
    own = put(os.path.join(src, "custom_project", "loan", "models", "loan.py"), "# Part of Odoo. See LICENSE file for full copyright and licensing details.\n")
    put(os.path.join(src, "custom_project", "loan", "__manifest__.py"), man)
    custom = put(os.path.join(src, "custom_modules", "fleet_x", "models", "f.py"))
    put(os.path.join(src, "custom_modules", "fleet_x", "__manifest__.py"), man)
    # an enterprise-looking name without web_enterprise is a folder of the user's
    fake_ent = put(os.path.join(src, "enterprise_custom", "mine", "models", "m.py"))
    put(os.path.join(src, "enterprise_custom", "mine", "__manifest__.py"), man)
    outside = put(os.path.join(d, "elsewhere", "m", "models", "m.py"))
    put(os.path.join(d, "elsewhere", "m", "__manifest__.py"), man)
    # a tarball checkout (no git): the folder decides
    for p in (sale, base, nested, ent, fixture):
        assert core_scope.in_core(p), p
    for p in (own, custom, fake_ent, outside):
        assert not core_scope.in_core(p), p
    # a git checkout: a module of yours copied into addons/ (untracked) is yours
    core_scope._core_dir.cache_clear()
    core_scope._tracked.cache_clear()
    copied = put(os.path.join(src, "addons", "my_loan", "models", "l.py"))
    put(os.path.join(src, "addons", "my_loan", "__manifest__.py"), man)
    git = ["git", "-C", src, "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run(git + ["init", "-q"], check=True)
    subprocess.run(git + ["add", "addons/sale", "odoo"], check=True)
    subprocess.run(git + ["commit", "-qm", "core"], check=True)
    assert core_scope.in_core(sale) and core_scope.in_core(base) and core_scope.in_core(nested)
    assert not core_scope.in_core(copied), "untracked module in addons/ is the user's"
    # an enterprise copy (no .git of its own) inside the community git checkout is still Odoo's (the VM layout)
    assert core_scope.in_core(ent), "untracked enterprise copy inside the community repo"
    found = [(sale, 1, "WARN", "identity", "m"), (sale, 2, "WARN", "help-needed", "m"), (sale, 3, "WARN", "conditional-super", "m"),
             (sale, 4, "ERROR", "xml", "m"), (fixture, 1, "ERROR", "xml", "m"), (own, 1, "WARN", "identity", "m"),
             (own, 2, "WARN", "tests", "m"), (copied, 1, "WARN", "one-model", "m")]
    assert core_scope.drop_house(found) == [found[2], found[3], found[5], found[6], found[7]], core_scope.drop_house(found)
    # identity: Odoo's header / author inside Odoo's own modules is right; in the user's module it is a mistake
    hdr = ["# Part of Odoo. See LICENSE file for full copyright and licensing details."]
    assert check_identity(sale, hdr, {1}) == []
    assert [f[2] for f in check_identity(own, hdr, {1})] == ["identity"]
    mpath = os.path.join(src, "addons", "sale", "__manifest__.py")
    assert check_identity(mpath, ["{'author': 'Odoo S.A.'}"], {1}) == []
    assert [f[2] for f in check_identity(os.path.join(src, "custom_project", "loan", "__manifest__.py"),
                                         ["{'author': 'Odoo S.A.'}"], {1})] == ["identity"]
print("ok: core boundary")

# ── 2. rules on the real checkouts ──
import types  # noqa: E402
from odoo_agent import verify_icons, verify_import, verify_review, verify_version_traps, verify_version_traps_js  # noqa: E402
from odoo_agent.verify_views import check_owl_directives  # noqa: E402
from odoo_agent.verify_view_heirs import check_view_heirs  # noqa: E402


def src_of(v):
    s = os.path.expanduser(f"~/workspace/odoo{v}")
    return s if os.path.isdir(os.path.join(s, "odoo")) else None


def index(src):
    from odoo_agent.index import Index
    return Index(src, [src + "/addons", src + "/odoo/addons"], quiet=True)


ran = 0
# owl-template: t-model on a useState key throws on OWL 3 (20) only; OWL 2 (18 / 19) takes any assignable path,
# though its owl.js also says "Invalid t-model expression"
for v in (18, 19, 20):
    src = src_of(v)
    if not src:
        continue
    tm = verify_version_traps_js._owl_template_hits(src, ['<input t-model="state.barcode"/>'], {1},
                                                     js_text="this.state = useState({barcode: ''})")
    assert bool(tm) == (v >= 20), (v, tm)
    ran += 1

# cron-trigger-test: 19 / 20 run the job in a new cursor (ir_cron.py _run_job: cls.pool.cursor()); test mode entered on
# an ExitStack, through allow_pdf_render(), or an Http* base is the guard core uses
CRON = ("from odoo.tests import TransactionCase\n\n\nclass T({base}):\n    def test_x(self):\n{body}")
for v in (18, 19, 20):
    src = src_of(v)
    if not src:
        continue
    for base, body, fires in (
            ("TransactionCase", "        self.cron.method_direct_trigger()\n", v >= 19),
            ("TransactionCase", "        with contextlib.ExitStack() as stack:\n"
             "            stack.enter_context(self.enter_registry_test_mode())\n"
             "            self.cron.method_direct_trigger()\n", False),
            ("TransactionCase", "        with self.allow_pdf_render():\n            self.cron.method_direct_trigger()\n", False),
            ("PaymentHttpCommon", "        self.cron.method_direct_trigger()\n", False),
            # an HttpCase two files away (sms tests/common.py MockSMS(HttpCase) <- SMSCase <- SMSCommon), and the
            # module's own base in its tests/common.py
            ("SMSCommon", "        self.cron.method_direct_trigger()\n", False),
            ("LoanHttpBase", "        self.cron.method_direct_trigger()\n", False),
            ("LoanTxnBase", "        self.cron.method_direct_trigger()\n", v >= 19),
            # the ExitStack entered AFTER the call does not guard it
            ("TransactionCase", "        with contextlib.ExitStack() as stack:\n            self.cron.method_direct_trigger()\n"
             "            stack.enter_context(self.enter_registry_test_mode())\n", v >= 19)):
        lines = CRON.format(base=base, body=body).split("\n")
        with tempfile.TemporaryDirectory() as d:
            put(os.path.join(d, "loan", "__manifest__.py"), "{'name': 'loan'}")
            put(os.path.join(d, "loan", "tests", "common.py"), "from odoo.tests import HttpCase, TransactionCase\n\n\n"
                "class LoanHttpBase(\n    HttpCase,  # the portal pages\n):\n    pass\n\n\nclass LoanTxnBase(TransactionCase):\n    pass\n")
            tp = os.path.join(d, "loan", "tests", "test_cron.py")
            got = verify_version_traps.check_cron_trigger(src, lines, set(range(1, len(lines) + 1)), tp)
        assert bool(got) == fires, (v, base, body, got)
        ran += 1

# emoji-icon: a knowledge article's icon (its <field name="icon">, an icon: next to articleId), an html_editor banner
# icon and a long article body are emoji by design; an emoji on a view's button still fires
src = src_of(20) or src_of(19) or src_of(18)
if src:
    pad = "<p>" + "x" * 25000 + "</p>"
    art = ['<odoo>', '<record id="a" model="knowledge.article">', '<field name="icon">🔑</field>',
           '<field name="body" type="html"><div>' + pad, '<i class="o_editor_banner_icon mb-3">💡</i>',
           '<div class="o_editor_banner">', '<a class="btn">🎉</a>', '</div></div></field>', '</record>', '</odoo>']
    p = "/tmp/m/data/article.xml"
    assert verify_icons.check_emoji_icons(src, p, art, set(range(1, 11))) == [], verify_icons.check_emoji_icons(src, p, art, set(range(1, 11)))
    js = ['bus.trigger("knowledge.sidebar.insertNewArticle", {', '    articleId,', '    icon: "📄",', '});']
    assert verify_icons.check_emoji_icons(src, "/tmp/m/static/src/a.js", js, {1, 2, 3, 4}) == []
    view = ['<odoo>', '<record id="v" model="ir.ui.view">', '<field name="arch" type="xml">', '<form>',
            '<button name="go" type="object" string="📊 Reports"/>', '<i class="o_editor_banner_icon">💡</i>',
            '</form>', '</field>', '</record>', '</odoo>']
    got = verify_icons.check_emoji_icons(src, "/tmp/m/views/v.xml", view, set(range(1, 11)))
    assert [f[0] for f in got] == [5], got
    js2 = ['const menu = [{', '    name: "Reports",', '    icon: "📊",', '}];']
    assert [f[0] for f in verify_icons.check_emoji_icons(src, "/tmp/m/static/src/m.js", js2, {1, 2, 3, 4})] == [3]
    ran += 4

# icon (20): <field icon="..."> names the field holding the icon / a widget option, not a data-icon
src = src_of(20)
if src:
    ix = types.SimpleNamespace(src=src)
    lines = ['<field icon="icon" name="name" string="Menu"/>', '<field name="p" widget="card.properties" icon="stat_0"/>',
             '<i class="oi" data-icon="cirle"/>', '<button name="go" type="object" icon="square2"/>']
    got = verify_icons.check_icons(ix, "/tmp/m/views/v.xml", lines, {1, 2, 3, 4})
    assert [(f[0], f[2]) for f in got] == [(3, "icon"), (4, "icon")], got
    ran += 1
for v in (18, 19):                                   # no icons.py: the 20 icon-set rule does not run
    src = src_of(v)
    if src:
        assert verify_icons.icon_set(src) is None
        ran += 1

# import: a name the partially initialised module does define is a cycle of importing one file alone
src = src_of(20)
if src:
    msg = "cannot import name '{}' from partially initialized module 'odoo.tools.partner_identifiers' (most likely due to a circular import)"
    assert verify_import._circular_artefact(src, msg.format("ADDITIONAL_IDENTIFIERS_METADATA"))
    assert not verify_import._circular_artefact(src, msg.format("NO_SUCH_NAME_X"))
    assert not verify_import._circular_artefact(src, "cannot import name 'x' from 'odoo.tools'")
    ran += 1

# binary-bytes (20): bytes into `raw` are taken (fields_binary.py convert_to_cache), bytes into another Binary raise
src = src_of(20)
if src:
    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "m")
        put(os.path.join(mod, "__manifest__.py"), "{'name': 'm'}")
        py = ["class R(models.Model):", "    _name = 'r.r'", "    raw = fields.Binary()", "    file = fields.Binary()",
              "    def go(self):", "        self.write({'raw': b'x'})", "        self.raw = b'y'", "        self.file = b'z'"]
        p = put(os.path.join(mod, "models", "r.py"), "\n".join(py))
        got = [f for f in verify_review.check_review(types.SimpleNamespace(src=src), p, py, set(range(1, 9)), mod, {})
               if f[2] == "binary-bytes"]
        assert [f[0] for f in got] == [8], got
    ran += 1

# view-heir-model (18): a field mail adds to the server action form reaches ir.cron through its delegate=True
# Many2one; a field no model of the chain has still fires
src = src_of(18)
if src:
    ix = index(src)
    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "m")
        put(os.path.join(mod, "__manifest__.py"), "{'name': 'm', 'depends': ['mail']}")
        vh = ['<odoo>', '<record id="v" model="ir.ui.view">', '<field name="model">ir.actions.server</field>',
              '<field name="inherit_id" ref="base.view_server_action_form"/>', '<field name="arch" type="xml">',
              '<xpath expr="//field[@name=\'model_id\']" position="after">', '<field name="activity_type_id"/>',
              '<field name="x_nowhere"/>', '</xpath>', '</field>', '</record>', '</odoo>']
        got = check_view_heirs(ix, put(os.path.join(mod, "views", "v.xml"), "\n".join(vh)), vh, set(range(1, 13)), mod, {})
        assert [f[0] for f in got] == [8] and "ir.cron" in got[0][3], got
    ran += 1

# owl-directive: an extension landing in the form's nested <kanban> (marketing campaign form, activity kanban) and
# t-attf-class anywhere (ir_ui_view.py _validate_attributes: the class branch comes first) are allowed; t-if in the
# form itself still fires
for v in (18, 19, 20):
    src = src_of(v)
    if not src:
        continue
    with tempfile.TemporaryDirectory() as d:
        parent = put(os.path.join(d, "p", "views", "p.xml"), "\n".join([
            '<odoo>', '<record id="pf" model="ir.ui.view">', '<field name="model">x.camp</field>', '<field name="arch" type="xml">',
            '<form><sheet><div name="top"/>', '<field name="line_ids"><kanban><templates><t t-name="card">',
            '<div name="mail_details" class="o_ma_box"/>', '</t></templates></kanban></field>', '</sheet></form>',
            '</field>', '</record>', '</odoo>']))
        ix = types.SimpleNamespace(src=src, q=lambda sql, args=(): [(parent,)] if args and "pf" in args[0] else [])
        ext = ['<odoo>', '<record id="e" model="ir.ui.view">', '<field name="model">x.camp</field>',
               '<field name="inherit_id" ref="p.pf"/>', '<field name="arch" type="xml">',
               '<xpath expr="//div[@name=\'mail_details\']" position="after">', '<div t-if="record.x.raw_value"/>', '</xpath>',
               '<xpath expr="//div[hasclass(\'o_ma_box\')]" position="inside">', '<span t-out="record.y.value"/>', '</xpath>',
               '<div name="top" position="inside">', '<span t-if="x"/>', '<span t-attf-class="a {{b}}"/>', '</div>',
               '</field>', '</record>', '</odoo>']
        got = check_owl_directives(ix, ext, set(range(1, 19)))
        assert [(f[0], f[2]) for f in got] == [(13, "owl-directive")], (v, got)
    ran += 1
print(f"ok: {ran} rule cases on the real checkouts")

# a depends finding in a core module's test is dropped; in core code and in the user's tests it stays
from odoo_agent import core_scope as _cs  # noqa: E402
from unittest import mock  # noqa: E402
with mock.patch.object(_cs, "in_core", side_effect=lambda p: "/custom_project/" not in p):
    got = _cs.drop_house([("/src/addons/account/tests/t.py", 1, "WARN", "depends", "x"),
                          ("/src/addons/account/models/m.py", 1, "WARN", "depends", "x"),
                          ("/src/custom_project/m/tests/t.py", 1, "WARN", "depends", "x")])
    assert [g[0] for g in got] == ["/src/addons/account/models/m.py", "/src/custom_project/m/tests/t.py"], got
print("ok: depends in core tests")

# anything in core's own test code is dropped (core sweep A0192 test_new_api fixture model, A0526 static/tests mock):
# a test_* module, tests/ and static/tests/; the same rule in core code and in the user's test module stays
with tempfile.TemporaryDirectory() as d, mock.patch.object(_cs, "in_core", side_effect=lambda p: "/custom/" not in p):
    put(os.path.join(d, "odoo", "addons", "test_orm", "__manifest__.py"), "{}")
    put(os.path.join(d, "custom", "test_mine", "__manifest__.py"), "{}")
    rows = [(os.path.join(d, "odoo", "addons", "test_orm", "models", "m.py"), 1, "WARN", "self-in-loop", "x"),
            (os.path.join(d, "addons", "web", "static", "tests", "p.test.js"), 1, "ERROR", "js-import-missing", "x"),
            (os.path.join(d, "addons", "sale", "models", "m.py"), 1, "WARN", "self-in-loop", "x"),
            (os.path.join(d, "addons", "sale", "models", "test_utils.py"), 1, "WARN", "self-in-loop", "x"),
            (os.path.join(d, "custom", "test_mine", "models", "m.py"), 1, "WARN", "self-in-loop", "x")]
    assert _cs.drop_house(rows) == rows[2:], _cs.drop_house(rows)
print("ok: core test code dropped")
