"""Run: python3 tests/test_ui_args.py  (ui argument handling: a subcommand with no target prints its usage instead of an
IndexError; 'model id' given as one quoted argument is split like two)."""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_ui  # noqa: E402

card = ({"db": "x"}, "/nowhere/card.md")
for sub in ("tour", "check", "fill", "hoot", "download"):
    try:
        with mock.patch.object(cmd_ui, "call", side_effect=AssertionError("must not reach the engine")):
            cmd_ui.run(None, "/src", card, [], [sub])
        raise AssertionError(f"ui {sub} with no target returned")
    except SystemExit as e:
        assert "missing" in str(e) or "usage" in str(e), (sub, str(e))
print("ok: missing target -> usage")

seen = {}
with mock.patch.object(cmd_ui, "call", side_effect=lambda card, cmd, payload, **kw: seen.update(payload) or {"ok": True}):
    try:
        cmd_ui.run(None, "/src", card, [], ["shot", "sale.order 36"])
    except (SystemExit, Exception):  # the printer may need more of the reply; the payload is what matters
        pass
assert seen.get("target") == "sale.order" and seen.get("record") == "36", seen
print("ok: 'model id' as one argument")
