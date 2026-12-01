"""Run: python3 tests/test_ported_false_alarms_a.py
False alarms the core sweeps (Odoo 18 / 19 / 20) proved with a per-finding classifier, now decided by the rules
themselves (depends, not-imported, not-in-manifest, not-in-assets, conditional-super, read-after-super,
maybe-unbound): each proven shape stays quiet, and the mistake the rule is for still fires (fake Odoo 19 checkout).
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ["ODOO_AGENT_SHARED_CACHE"] = os.environ["ODOO_AGENT_CACHE"]   # a throwaway checkout: its own index
from odoo_agent import index, verify, verify_flow, verify_runtime as vr  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def lines_of(fn, body, *a):
    L = body.splitlines()
    return [g[0] for g in fn(L, set(range(1, len(L) + 1)), ast.parse(body), *a)]


# ── maybe-unbound: definite assignment (the other branch raises / returns, a try's handler leaves) ──
MU = vr.check_maybe_unbound
assert lines_of(MU, "def f(a):\n    if a:\n        v = 1\n    else:\n        raise ValueError()\n    print(v)\n") == []
assert lines_of(MU, "def f(a):\n    if a:\n        v = 1\n    else:\n        print(a)\n    print(v)\n") == [6]
LC = "def f(xs):\n    for x in xs:\n        if x:\n            v = x\n        else:\n            {}\n        print(v)\n"
assert lines_of(MU, LC.format("continue")) == []
assert lines_of(MU, LC.format("pass")) == [7]
# set under `x != 'p'`, read under `x == 'q'` (a value the set test lets through); `x == 'p'` still fires
NE = "def f(x):\n    if x != 'p':\n        v = 1\n    if x == '{}':\n        print(v)\n"
assert lines_of(MU, NE.format("q")) == []
assert lines_of(MU, NE.format("p")) == [5]
print("ok: maybe-unbound definite assignment")

with tempfile.TemporaryDirectory() as src:
    os.environ["ODOO_AGENT_CACHE"] = os.path.join(src, ".cache")
    os.environ["ODOO_AGENT_SHARED_CACHE"] = os.environ["ODOO_AGENT_CACHE"]
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (19, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/cli/command.py", "def load_addons_commands(command):\n"
                                      "    for p in paths:\n        glob(f'*/cli/{command}.py')\n")
    write(src, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "odoo/addons/base/models/m.py", "from odoo import fields, models\n\n\nclass P(models.Model):\n"
          "    _name = 'res.partner'\n    name = fields.Char()\n\n    def _get_vals(self, kind):\n        return {}\n"
          "\n    def write(self, vals):\n        return True\n\n    def create(self, vals):\n        return self\n")
    # an optional module (nobody depends on it) and an auto_install one that needs only base
    write(src, "addons/extra_mod/__manifest__.py", "{'name': 'extra_mod', 'depends': ['base']}")
    write(src, "addons/extra_mod/models/m.py", "from odoo import fields, models\n\n\nclass T(models.Model):\n"
          "    _name = 'extra.thing'\n    name = fields.Char()\n\n\nclass P(models.Model):\n"
          "    _inherit = 'res.partner'\n    extra_id = fields.Many2one('extra.thing')\n"
          "    line_ids = fields.One2many('extra.thing', 'name')\n\n"
          "    def write(self, vals):\n        self.line_ids = False\n        # self.child_ids = False\n"
          "        return super().write(vals)\n\n"
          "    def create(self, vals):\n        res = super().create(vals)\n        res.line_ids = False\n        return res\n")
    write(src, "addons/extra_auto/__manifest__.py", "{'name': 'extra_auto', 'depends': ['base'], 'auto_install': True}")
    write(src, "addons/extra_auto/models/m.py", "from odoo import fields, models\n\n\nclass P(models.Model):\n"
          "    _inherit = 'res.partner'\n    auto_id = fields.Many2one('res.partner')\n")
    # conditional-super: an override that calls super() only when `not self.is_x`, and one copied in two modules
    write(src, "addons/pay_a/__manifest__.py", "{'name': 'pay_a', 'depends': ['base']}")
    write(src, "addons/pay_a/models/m.py", "from odoo import models\n\n\nclass P(models.Model):\n"
          "    _inherit = 'res.partner'\n\n    def _get_vals(self, kind):\n        if self.is_x:\n"
          "            return {'a': 1}\n        return super()._get_vals(kind)\n")
    write(src, "addons/web/__manifest__.py", "{'name': 'web', 'depends': ['base']}")
    write(src, "addons/web/views/page.xml", '<odoo><template id="p"><script src="/my_mod/static/src/linked.js"/>'
                                            '</template></odoo>\n')
    write(src, "addons/test_shop/__manifest__.py", "{'name': 'test_shop', 'depends': ['base']}")
    write(src, "addons/test_shop/static/src/fixture.js", "export const a = 1;\n")
    write(src, "addons/test_shop/static/src/other.js", "export const a = 1;\n")
    write(src, "addons/test_shop/i18n/test_shop.pot", "#. module: test_shop\n"
                                                      "#: code:addons/test_shop/static/src/fixture.js:0\n")
    write(src, "addons/my_mod/__manifest__.py", "{'name': 'my_mod', 'depends': ['base'], 'data': [], 'assets': {"
          "'web.assets_backend': ['/my_mod/static/src/slash.js'], 'web.assets_frontend': ('my_mod/static/src/tup.js',)}}")
    write(src, "addons/my_mod/__init__.py", "from . import models\n")
    write(src, "addons/my_mod/models/__init__.py", "from . import a\n")
    write(src, "addons/my_mod/models/a.py", "from ..tools.helper import f\n")
    write(src, "addons/my_mod/tools/__init__.py", "")
    write(src, "addons/my_mod/tools/helper.py", "def f():\n    pass\n")
    write(src, "addons/my_mod/tools/lonely.py", "def g():\n    pass\n")
    write(src, "addons/my_mod/cli/mycmd.py", "def run():\n    pass\n")
    write(src, "addons/my_mod/scripts/fix.py", "def main():\n    pass\n\n\nif __name__ == '__main__':\n    main()\n")
    write(src, "addons/my_mod/scripts/run.py", "import sys\n\n\ndef main():\n    pass\n\n\nmain()\n")
    write(src, "addons/my_mod/models/loader.py", "def load():\n    return file_path('my_mod/static/src/tpl/d.xml')\n")
    write(src, "addons/my_mod/data/empty.csv", "id,name\n")
    write(src, "addons/my_mod/data/rows.csv", "id,name\nx,y\n")
    for f in ("slash.js", "tup.js", "linked.js", "tpl/d.xml", "zz.js"):
        write(src, f"addons/my_mod/static/src/{f}", "export const a = 1;\n" if f.endswith(".js") else "<templates/>\n")
    write(src, "addons/no_deps/__manifest__.py", "{'name': 'no_deps', 'depends': []}")
    ix = index.Index(src, [os.path.join(src, "addons"), os.path.join(src, "odoo", "addons")], quiet=True)
    my = os.path.join(src, "addons", "my_mod")

    def reg(rel, rule, moddir=my):
        p = os.path.join(moddir, rel)
        L = open(p).read().splitlines() or [""]
        return [g for g in verify.check_registration(ix, p, L, set(range(1, len(L) + 1)), moddir, {}) if g[2] == rule]

    # ── not-imported: a relative import from another file, a cli command, a standalone script ──
    for rel in ("tools/helper.py", "cli/mycmd.py", "scripts/fix.py", "scripts/run.py"):
        assert reg(rel, "not-imported") == [], rel
    assert reg("tools/lonely.py", "not-imported")
    print("ok: not-imported")

    # ── not-in-manifest: a CSV with only its header holds nothing ──
    assert reg("data/empty.csv", "not-in-manifest") == []
    assert reg("data/rows.csv", "not-in-manifest")
    print("ok: not-in-manifest")

    # ── not-in-assets: '/'-prefixed and tuple entries, a <script src> of another module, a .py reading it by path,
    # a test module's fixture listed in its .pot ──
    for rel in ("static/src/slash.js", "static/src/tup.js", "static/src/linked.js", "static/src/tpl/d.xml"):
        assert reg(rel, "not-in-assets") == [], rel
    assert reg("static/src/zz.js", "not-in-assets")
    ts = os.path.join(src, "addons", "test_shop")
    assert reg("static/src/fixture.js", "not-in-assets", ts) == []
    assert reg("static/src/other.js", "not-in-assets", ts)
    print("ok: not-in-assets")

    # ── depends: base is always there, presence guards, an auto_install module that needs only my depends ──
    def dep(mod, body, rule="depends"):
        L = body.splitlines()
        added = set(range(1, len(L) + 1))
        return [g[0] for g in verify.check_foreign(ix, L, added, mod, {}) + verify.check_refs(ix, L, added, mod)
                if g[2] == rule]

    assert dep("no_deps", "from odoo import models\n\n\nclass P(models.Model):\n    _inherit = 'res.partner'\n") == []
    assert dep("no_deps", "from odoo import models\n\n\nclass P(models.Model):\n    _inherit = 'extra.thing'\n") == [5]
    G = "from odoo import models\n\n\nclass P(models.Model):\n    _inherit = 'res.partner'\n\n    def f(self):\n" \
        "        if {}:\n            return self.extra_id.name\n"
    for guard in ("self.env.get('extra.thing') is not None", "self.env.registry.get('extra.thing')",
                  "self.env.ref('extra_mod.x', raise_if_not_found=False)",
                  "self.env['ir.module.module']._is_installed('extra_mod')"):
        assert dep("my_mod", G.format(guard)) == [], guard
    assert dep("my_mod", G.format("self.name")) == [9]
    assert dep("my_mod", G.format("True").replace("extra_id", "auto_id")) == []
    assert dep("my_mod", "def f(env):\n    return env.ref('extra_auto.x')\n") == []
    assert dep("my_mod", "def f(env):\n    return env.ref('extra_mod.x')\n") == [2]
    print("ok: depends")

    def found(mod, body, rule):
        path = write(src, f"addons/{mod}/models/m.py", body)
        verify_flow._MDEFS.clear()
        L = body.splitlines()
        return sorted(g[0] for g in vr.check_runtime(ix, path, L, set(range(1, len(L) + 1)),
                                                     os.path.join(src, "addons", mod), {}) if g[2] == rule)

    head = "from odoo import models\n\n\nclass P(models.Model):\n    _inherit = 'res.partner'\n\n"
    # ── conditional-super: in pay_a's own case (self.is_x) this override only passes the call through ──
    write(src, "addons/pay_b/__manifest__.py", "{'name': 'pay_b', 'depends': ['base']}")
    cs = head + "    def _get_vals(self, kind):\n        if {}:\n            return super()._get_vals(kind)\n" \
        "        return {{'b': 1}}\n"
    assert found("pay_b", cs.format("self.is_x"), "conditional-super") == []
    assert found("pay_b", cs.format("self.is_y"), "conditional-super") == [7]
    # the same override copied into a sibling module: either load order gives the same result
    same = head + "    def _get_vals(self, kind):\n        if self.is_x:\n            return {'a': 1}\n" \
        "        return super()._get_vals(kind)\n"
    assert found("pay_b", same, "conditional-super") == []
    assert found("pay_b", same.replace("'a': 1", "'a': 2"), "conditional-super") == [7]
    print("ok: conditional-super")

    # ── read-after-super: the cited line is a comment; the records super().create() just made ──
    ras = head + "    def write(self, vals):\n        res = super().write(vals)\n        self._log(self.{})\n" \
        "        return res\n"
    assert found("pay_b", ras.format("child_ids"), "read-after-super") == []
    assert found("pay_b", ras.format("line_ids"), "read-after-super") == [9]
    cr = head + "    def create(self, vals):\n        recs = super().create(vals)\n        for r in recs:\n" \
        "            r._log({}.line_ids)\n        return recs\n"
    assert found("pay_b", cr.format("r"), "read-after-super") == []
    assert found("pay_b", cr.format("self"), "read-after-super") == [10]
    print("ok: read-after-super")
print("ok")
