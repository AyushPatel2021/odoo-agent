"""Run: python3 tests/test_removed_false_alarms.py  (removed-field / request reads: migrations, module receivers and a
local `request` record are no false alarms; a real read of a removed field still fires)."""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_framework, verify_removed  # noqa: E402

GONE = frozenset({"users", "tax_negate", "cycle", "leave_type_request_unit"})


def removed(src, path="/x/addons/m/models/a.py"):
    L = src.split("\n")
    with mock.patch.object(verify_removed, "removed_names", return_value=GONE), \
            mock.patch.object(verify_removed, "_module_defs", return_value=set()), \
            mock.patch.object(verify_removed, "_module_py_text", return_value=[]):
        return [f[3] for f in verify_removed.check_removed_names(None, L, set(range(1, len(L) + 1)), "/x/addons/m", {}, path)]


real = "class A(models.Model):\n    _inherit = 'hr.employee'\n\n    def write(self, vals):\n        x = self.leave_ids.filtered(lambda l: l.leave_type_request_unit != 'hour')\n"
assert removed(real), "a read of a removed field still fires"
mig = "def migrate(cr, version):\n    for tag in env['account.account.tag'].search([]):\n        tag.tax_negate\n"
assert removed(mig, "/x/addons/m/migrations/1.1/post-x.py") == [], "migrations read the old schema"
mod = "import itertools\nfrom odoo.tests import common\n\n@common.users('a')\ndef f(xs):\n    return itertools.cycle(xs)\n"
assert removed(mod) == [], "attributes of imported modules are no records"
print("ok: removed-field reads")


class Ix:
    src = "/nowhere"


req = "from odoo.http import request\n\ndef _check(self):\n    for request in self:\n        request.reminder\n"
L = req.split("\n")
with mock.patch.object(verify_framework, "_core_request_attrs", return_value=frozenset(f"a{i}" for i in range(30))):
    assert verify_framework.check_request_attrs(Ix(), L, set(range(1, len(L) + 1))) == [], "a local request record"
    http = "from odoo.http import request\n\ndef route(self):\n    return request.jsonrequest\n"
    L2 = http.split("\n")
    assert verify_framework.check_request_attrs(Ix(), L2, set(range(1, len(L2) + 1))), "the http request still checked"
print("ok: request attributes")
guard = ("class A(models.Model):\n    _inherit = 'stock.move'\n\n    def f(self, move):\n"
         "        return 'tax_negate' in move.location_dest_id and move.location_dest_id.tax_negate\n")
assert removed(guard) == [], "a read guarded by a field-exists test"
assert removed(guard.replace("'tax_negate' in move.location_dest_id and ", "")), "unguarded still fires"
print("ok: removed-field reads behind a field-exists test")
def removed_xml(line):
    with mock.patch.object(verify_removed, "removed_names", return_value=GONE), \
            mock.patch.object(verify_removed, "_module_defs", return_value=set()):
        return [f[3] for f in verify_removed.check_removed_names_xml(None, [line], {1}, "/x/addons/m", {}, "/x/addons/m/views/a.xml")]


assert removed_xml('<img t-attf-src="/web/image?model=res.users&amp;id={{ u.id }}"/>') == [], "URL text of t-attf"
assert removed_xml('<img t-attf-src="/x/{{ g.users }}"/>'), "an expression inside t-attf still counts"
print("ok: removed-field reads: t-attf text")
with mock.patch.object(verify_framework, "_core_request_attrs", return_value=frozenset(f"a{i}" for i in range(30))):
    s = "from odoo.http import request\n\ndef r(self):\n    return content_disposition('request.csr'), 'internal-request.png'\n"
    assert verify_framework.check_request_attrs(Ix(), s.split("\n"), {4}) == [], "text in a string"
    s = "from odoo.http import request\n\ndef r(self):\n    return f'{request.jsonrequest}'\n"
    assert verify_framework.check_request_attrs(Ix(), s.split("\n"), {4}), "an f-string expression still counts"
print("ok: request attributes: strings")

from odoo_agent import core_scope  # noqa: E402
import tempfile  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    os.makedirs(os.path.join(d, "odoo")); open(os.path.join(d, "odoo", "release.py"), "w").write("version_info = (20, 0, 0, 'final', 0, '')\n")
    old, cur = (os.path.join(d, "addons", "m", "migrations", v, "post.py") for v in ("14.0.2.0.1", "20.0.1.1"))
    found = [(old, 3, "ERROR", "api", "x"), (cur, 3, "ERROR", "api", "x")]
    assert core_scope.drop_house(found) == [found[1]], "a 14.0 script never runs on 20; a 20.0 one does"
print("ok: stale migrations")
