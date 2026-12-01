"""Run: python3 tests/test_live_db_no_card.py
query / why / sheet with --db and no project card run on that database (read-only, rolled back), with the index's
roots as the addons path; with a card, --db names the database instead of the card's. No --db, no card: refused.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cli, live  # noqa: E402

live.upgrade_running = lambda db: None
roots = ["/o/odoo/addons", "/o/addons", "/o/.runs/r1"]
head, db = live.guard(cli.live_card(None, "uib_x_main", roots), "query")
assert db == "uib_x_main" and head["addons"] == ",".join(roots), head
card = ({"db": "scratch20", "addons": "addons,custom", "live": ""}, "/p/card.md", "body")
head, db = live.guard(cli.live_card(card, "uib_x_main", roots), "query")
assert db == "uib_x_main" and head["addons"] == "addons,custom"
assert cli.live_card(card, None, roots) is card                     # no --db: the card as it is
try:
    live.guard(cli.live_card(None, None, roots), "query")
    raise AssertionError("no card and no --db must be refused")
except SystemExit as e:
    assert "has no project card" in str(e) and "--db" in str(e)
try:                                                                 # the card's `live: no` still holds
    live.guard(cli.live_card((dict(card[0], live="no"), "/p", ""), "uib_x", roots), "query")
    raise AssertionError("live: no ignored")
except SystemExit as e:
    assert "live: no" in str(e)
print("ok")
