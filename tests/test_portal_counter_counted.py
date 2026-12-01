"""Run: python3 tests/test_portal_counter_counted.py
portal-counter: a My Account card hidden at 0 matters when customers create the FIRST counted record from its page.
Quiet when the page creates something else on the counted records (a payment promise on outstanding invoices).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_lint  # noqa: E402


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


CTRL = ("class P(CustomerPortal):\n    def _prepare_portal_counter_values(self, counter):\n"
        "        if counter == 'x_count':\n            return '%s', [], 'read'\n"
        "        return super()._prepare_portal_counter_values(counter)\n\n"
        "    @http.route('/my/credit/promise', type='http', auth='user', methods=['POST'])\n"
        "    def promise(self, **kw):\n"
        "        for company in overdue.company_id:\n"
        "            request.env['%s'].sudo().with_company(company).create({'partner_id': 1})\n")
with tempfile.TemporaryDirectory() as src:
    write(src, "addons/portal/static/src/js/portal.js", "getCountersAlwaysDisplayed() {\n    return [];\n}\n")
    ix = types.SimpleNamespace(src=src)
    mod = os.path.join(src, "custom", "credit_x")
    write(mod, "__manifest__.py", "{'name': 'x', 'depends': ['portal']}\n")
    # the customer creates the first counted record there (claims counted, a claim created): hidden at 0 is a trap
    write(mod, "controllers/portal.py", CTRL % ("credit.promise", "credit.promise"))
    got = verify_lint._portal_counter(ix, mod, "x_count", "/my/credit", 7)
    assert [g[2] for g in got] == ["portal-counter"], got
    # the card counts outstanding invoices, the page records a promise on them: nothing to act on at 0
    write(mod, "controllers/portal.py", CTRL % ("account.move", "credit.promise"))
    assert verify_lint._portal_counter(ix, mod, "x_count", "/my/credit", 7) == []
print("ok")
