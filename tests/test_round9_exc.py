"""Run: python3 tests/test_round9_exc.py  (core exceptions: a listed finding on Odoo's own code is dropped by its
def anchor and series; an unlisted rule / anchor, or a user module, keeps it)."""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import core_scope  # noqa: E402

with tempfile.TemporaryDirectory() as d:
    src = os.path.join(d, "odoo20")
    os.makedirs(os.path.join(src, "odoo"))
    open(os.path.join(src, "odoo", "release.py"), "w").write("version_info = (20, 0, 0, 'final', 0, '')\n")
    py = os.path.join(src, "addons", "mrp", "models", "m.py")
    os.makedirs(os.path.dirname(py))
    open(py, "w").write("class P(models.Model):\n    _inherit = 'x'\n\n    def _plan(self):\n        a = 1\n        return a\n")
    exc = {("20", "mrp/models/m.py", "_plan", "maybe-unbound")}
    with mock.patch.object(core_scope, "_EXC", exc), mock.patch.object(core_scope, "in_core", return_value=True):
        hit = (py, 6, "WARN", "maybe-unbound", "m")
        assert core_scope.drop_house([hit]) == [], "listed: dropped"
        assert core_scope.drop_house([(py, 6, "WARN", "self-in-loop", "m")]), "another rule stays"
        assert core_scope.drop_house([(py, 2, "WARN", "maybe-unbound", "m")]), "another anchor (class P) stays"
    with mock.patch.object(core_scope, "_EXC", exc), mock.patch.object(core_scope, "in_core", return_value=False):
        assert core_scope.drop_house([(py, 6, "WARN", "maybe-unbound", "m")]), "a user module keeps every finding"
    with mock.patch.object(core_scope, "_EXC", {("18", "mrp/models/m.py", "_plan", "maybe-unbound")}), \
            mock.patch.object(core_scope, "in_core", return_value=True):
        assert core_scope.drop_house([(py, 6, "WARN", "maybe-unbound", "m")]), "another series stays"
print("ok: core exceptions by series, path, def anchor and rule")
with tempfile.TemporaryDirectory() as d:
    csvp = os.path.join(d, "a.csv"); open(csvp, "w").write("id,name,model_id\naccess_x,x,model_x\n")
    assert core_scope._anchor(csvp, 2) == "access_x"
    xml = os.path.join(d, "v.xml"); open(xml, "w").write('<odoo>\n<menuitem\n    id="menu_x"\n    name="X"/>\n</odoo>\n')
    assert core_scope._anchor(xml, 2) == "menu_x"
print("ok: core exception anchors: csv row ids and multi-line XML elements")
