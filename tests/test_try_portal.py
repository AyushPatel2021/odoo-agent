"""Run: python3 tests/test_try_portal.py
Checks which customer pages try opens and with which owned record.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent.try_portal import record_for, user_routes  # noqa: E402

owned = {"warranty.claim": 2, "warranty.warranty": 5}
assert record_for("/my/warranty-claims/<int:claim_id>", owned) == 2           # parameter name -> model
assert record_for("/my/warranties/<int:warranty_id>", owned) == 5
assert record_for('/my/w/<model("warranty.warranty"):w>', owned) == 5           # converter names the model
assert record_for("/my/claims/page/<int:page>", owned) == 1                      # a pager page, not a record
# a generic <int:record_id> with several owned models: the path names the model; unknown -> not opened (a policy id sent
# to the claim page read as "the page refuses its own owner", a 35-minute false alarm)
ins = {"contract.policy": 7, "contract.claim": 9}
assert record_for("/my/contracts/claims/<int:record_id>", ins) == 9
assert record_for("/my/contracts/policies/<int:record_id>", ins) == 7
assert record_for("/my/contracts/x/<int:id>", ins) is None
assert record_for("/my/things/<int:record_id>", {"x.thing": 4}) == 4             # one owned model: that one
with tempfile.TemporaryDirectory() as d:
    os.makedirs(os.path.join(d, "controllers"))
    open(os.path.join(d, "controllers", "portal.py"), "w").write(
        "@http.route(['/my/claims', '/my/claims/page/<int:page>'], type='http', auth='user', website=True)\n"
        "@http.route('/my/claims/submit', type='http', auth='user', methods=['POST'])\n"
        "@http.route('/twilio/hook', type='http', auth='public')\n"
        "@http.route('/my/claims/data', type='jsonrpc', auth='user')\n")
    assert user_routes(d) == ["/my/claims", "/my/claims/page/<int:page>"], user_routes(d)   # GET customer pages only
print("ok")
