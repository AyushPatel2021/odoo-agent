"""Run: python3 tests/test_try_routes.py
Checks that odoo_try calls webhooks with a real record id and its token.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import runpy
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
runpy.run_module("odoo_agent.try_routes", run_name="__main__")

# the customer step makes its OWN records, never takes an existing one: it gave the project's first record to the test
# customer and wrote TRYMARK<id> into its name, committed; the agent then deleted the TRYMARK records as try's
# leftovers, and a real record was gone. Proven live on a database; here: the script cannot reuse one
from odoo_agent.try_portal import SETUP as _PS  # noqa: E402
_loop = _PS.split("for m in env[\"ir.model\"]", 1)[1]
assert "M.search([], limit=1)" not in _loop and "M.create(" in _loop, "the customer's records must be new ones"
assert "rec.partner_id = partner" not in _loop and "rec.company_id = home" not in _loop
print("ok: the customer step never changes an existing record")
# a document the customer owns links to the customer's OWN other documents (the claim to its own policy): a claim on
# somebody else's policy was refused to its owner, a false alarm an agent chased for 80 steps
assert "sorted(mine, key=links_in)" in _PS and "vals.update(own)" in _PS and "extra.update(own)" in _PS
print("ok: the customer's records link to each other")
# an end / expiry date is filled a year after today: start == end broke the module's "end after start" rule, and an
# agent then patched the module's create() for the test customer to get try past it
import re as _re  # noqa: E402
_rx = _re.search(r'search\(r"(\(\?:\^\|_\)[^"]+)", getattr\(f, "name"', _PS).group(1)
assert all(bool(_re.search(_rx, n)) == want for n, want in [("date_end", True), ("expiry_date", True), ("valid_until", True),
                                                          ("date_start", False), ("attendance_date", False), ("date", False)])
print("ok: end dates are filled after the start")
