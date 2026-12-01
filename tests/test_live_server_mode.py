"""Run: python3 tests/test_live_server_mode.py
`odoo-bin -u mod` without --stop-after-init upgrades at start, then serves: once its port answers it is the user's
server, not an upgrade (it read as an upgrade forever: try waited for it, sync saw no server, and an agent killed the
user's server three times to get past it). With --stop-after-init it stays an upgrade."""
import os
import socket
import subprocess
import sys
import tempfile
import time
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import live  # noqa: E402

FAKE = """import socket, sys, time
port = int(sys.argv[sys.argv.index('-p') + 1])
if '--listen' in sys.argv:
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(('127.0.0.1', port)); s.listen()
time.sleep(30)
"""


def free():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


with tempfile.TemporaryDirectory() as d:
    open(os.path.join(d, "odoo-bin"), "w").write(FAKE)
    procs = []
    try:
        port_srv, port_up = free(), free()
        db = f"oa_mode_{os.getpid()}"
        procs.append(subprocess.Popen([sys.executable, os.path.join(d, "odoo-bin"), "-d", db, "-u", "m", "-p",
                                       str(port_srv), "--listen"]))
        procs.append(subprocess.Popen([sys.executable, os.path.join(d, "odoo-bin"), "-d", db + "_b", "-u", "m", "-p",
                                       str(port_up), "--stop-after-init"]))
        for _ in range(50):
            if not live.port_free(port_srv):
                break
            time.sleep(0.1)
        modes = {s["db"]: s["mode"] for s in live.servers() if s["db"] in (db, db + "_b")}
        assert modes == {db: "server", db + "_b": "UPGRADE"}, modes
        assert live.upgrade_running(db) is None and live.upgrade_running(db + "_b")
    finally:
        for p in procs:
            p.kill()
            p.wait()
print("ok: a -u server that serves is the user's server; --stop-after-init stays an upgrade")

# a card's addons entry with ~ is expanded (it was joined as <checkout>/~/..., the module was never loaded, and every
# odoo_query of its models answered KeyError while a hand-run odoo-bin shell read them)
from unittest import mock  # noqa: E402
seen = {}


def _run(cmd, **kw):
    seen["cmd"] = cmd
    return mock.Mock(stdout='OAQ {"ok": 1}\n', stderr="")


with mock.patch.object(live, "guard", return_value=({"addons": "addons, ~/proj/app_store,/abs/ent", "python": "py"}, "db1")), \
        mock.patch.object(live, "run", _run):
    assert live.shell("/src", ({}, ""), "x", "OAQ ", "query") == {"ok": 1}
ap = next(a for a in seen["cmd"] if a.startswith("--addons-path="))
assert ap == "--addons-path=/src/addons," + os.path.expanduser("~/proj/app_store") + ",/abs/ent", ap
print("ok: ~ in the card's addons is expanded for query")

# conda environments are python candidates, an Odoo-named one first, before the python3 on the PATH (the base anaconda
# was taken although an `odoo20` environment had Odoo 20's packages)
import tempfile  # noqa: E402
from odoo_agent import detect  # noqa: E402
with tempfile.TemporaryDirectory() as h, mock.patch.dict(os.environ, {"HOME": h}), \
        mock.patch.object(detect, "history_runs", return_value=[]):
    for env in ("base_tools", "odoo20", "zz"):
        os.makedirs(os.path.join(h, "anaconda3", "envs", env, "bin"))
        open(os.path.join(h, "anaconda3", "envs", env, "bin", "python"), "w").close()
    places = detect._python_places("")
    conda = [p for p in places if "anaconda3" in p]
    assert conda[0].endswith("envs/odoo20/bin/python") and len(conda) == 3, conda
    assert places.index(conda[0]) < len(places) - 1, "conda before the python3 on the PATH"
print("ok: conda environments are searched, an Odoo-named one first")
