"""Run: python3 tests/test_env_versions.py
env groups the running servers by checkout and says which one is this project's (the only server running was the
user's Odoo 20 on :8069, listed bare under an Odoo 19 project), and init never proposes a port another server uses.
"""
import contextlib
import io
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_env, cmd_init, detect, live  # noqa: E402

with tempfile.TemporaryDirectory() as d:
    co = {}
    for v in ("19", "20"):
        co[v] = os.path.join(d, f"odoo{v}")
        os.makedirs(os.path.join(co[v], "odoo"))
        open(os.path.join(co[v], "odoo", "release.py"), "w").write(f"version_info = ({v}, 0, 0, 'final', 0, '')\n")
        open(os.path.join(co[v], "odoo-bin"), "w").write("")
    other = {"pid": 900, "etime": "1:00", "mode": "server", "db": "odoo_20_custom", "port": "8069", "update": "",
             "dev": "", "conf": "", "cwd": co["20"], "python": "", "src": co["20"]}
    live.servers = lambda: [other]
    live.psql = lambda db, sql: None
    card = ({"db": "proj_db_x", "port": "8069"}, "proj-19.md", "")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cmd_env.run(card, co["19"])
    text = out.getvalue()
    assert f"Odoo 20.0 at {co['20']}: ANOTHER checkout, another version (this project is 19.0)" in text, text
    assert "not this project's server" in text and "the card's port 8069 is used by pid 900" in text, text

    # a server of this checkout on this project's db is marked as such
    live.servers = lambda: [other, dict(other, pid=901, db="proj_db_x", port="8099", cwd=co["19"], src=co["19"])]
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cmd_env.run(({"db": "proj_db_x", "port": "8099"}, "proj-19.md", ""), co["19"])
    text = out.getvalue()
    assert f"Odoo 19.0 at {co['19']}: THIS project's checkout" in text and "<- THIS PROJECT'S DB" in text, text
    assert text.index("THIS project's checkout") < text.index("ANOTHER checkout"), text
    assert "the card's port" not in text, text

    # init: 8069 (the Odoo 20 server's, running) and 8070 (another checkout's runs) are never proposed
    live.servers = lambda: [other]
    detect.history_runs = lambda: [{"port": "8070", "src": co["20"]}, {"port": "8071", "src": co["19"]}]
    p = cmd_init._free_port(src=co["19"])
    assert p not in ("8069", "8070") and int(p) >= 8071, p

print("ok")
