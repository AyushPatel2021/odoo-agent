"""Run: python3 tests/test_cmd_db.py
`odoo-agent db`: the panel's Databases page as a command. drop asks for the name and refuses a protected database (the
panel's own drop_db does both); an agent needs the card's newdb permission for it, like dropdb."""
import io
import os
import sys
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_db, cmd_panel, permissions  # noqa: E402

ROWS = [{"name": "proj_db", "v": "20", "mods": 120, "size": "80 MB", "ent": True, "used": "proj-20.md", "guard": True,
         "scratch": False, "cmd": "", "port": "", "match": False},
        {"name": "scratch20", "v": "20", "mods": 40, "size": "30 MB", "ent": False, "used": None, "guard": False,
         "scratch": True, "cmd": "", "port": "", "match": False}]
with mock.patch.object(cmd_panel, "versions", return_value={"20": {}}), mock.patch.object(cmd_panel, "dbs", return_value=ROWS):
    buf = io.StringIO()
    with redirect_stdout(buf):
        cmd_db.run(["list"])
    out = buf.getvalue()
assert "Odoo 20: 2 databases" in out and "card proj-20.md, protected" in out and "(scratch)" in out, out
dropped = []
with mock.patch.object(cmd_panel, "drop_db", side_effect=lambda n, c: dropped.append((n, c))):
    with redirect_stdout(io.StringIO()):
        cmd_db.run(["drop", "scratch20", "--confirm", "scratch20"])
assert dropped == [("scratch20", "scratch20")], dropped
with mock.patch.object(cmd_panel, "drop_db", side_effect=ValueError("proj_db is protected")):
    try:
        cmd_db.run(["drop", "proj_db", "--confirm", "proj_db"])
        raise AssertionError("a protected database was dropped")
    except SystemExit as e:
        assert "protected" in str(e), e
names = [label for key, rx, label in permissions.REFUSED_ACTIONS if rx.search("odoo-agent db drop scratch20 --confirm scratch20")]
assert names == ["create or drop databases"], names
assert not any(rx.search("odoo-agent db list") for _k, rx, _l in permissions.REFUSED_ACTIONS)
print("ok: odoo-agent db lists and drops like the panel, guarded like dropdb")
