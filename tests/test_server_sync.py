"""Run: python3 tests/test_server_sync.py  (sync: what a change needs on the user's running server, and the
commands built from that server's own command line; no server is started)."""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import server_sync  # noqa: E402

# 1 the server's command turned into a one-shot upgrade: its python, addons, config, database; no port, no -u of its own
argv = ["/venv/bin/python", "./odoo-bin", "-c", "/etc/odoo.conf", "--addons-path=a,b", "-d", "shop", "-p", "8069",
        "-u", "old_mod", "--dev=xml", "--workers=2"]
up = server_sync.upgrade_cmd(argv, ["shop_x", "shop_a"])
assert up[:2] == ["/venv/bin/python", "./odoo-bin"], up
assert "-c" in up and "/etc/odoo.conf" in up and "--addons-path=a,b" in up and up[up.index("-d") + 1] == "shop", up
assert "-p" not in up and "8069" not in up and "old_mod" not in up and "--dev=xml" not in up, up
assert "--stop-after-init" in up and "--no-http" in up and "--workers=0" in up, up
assert up[up.index("-u") + 1] == "shop_a,shop_x", up

# 2 what changed decides what is done: a view -> data, Python -> code, static JS -> assets; tests do not count
root = tempfile.mkdtemp()
mod = os.path.join(root, "shop_x")
for rel in ("__manifest__.py", "models/order.py", "views/order.xml", "static/src/order.js", "tests/test_x.py"):
    os.makedirs(os.path.dirname(os.path.join(mod, rel)), exist_ok=True)
    open(os.path.join(mod, rel), "w").write("x")
since = time.time() + 1
later = since + 10
for rel in ("models/order.py", "views/order.xml", "static/src/order.js", "tests/test_x.py"):
    os.utime(os.path.join(mod, rel), (later, later))
card = ({"path": root, "addons": root}, None, "")
server_sync.live.psql = lambda db, sql: "shop_x"
ch = server_sync.changes(card, "shop", since)
assert ch["shop_x"]["code"] == ["models/order.py"] and ch["shop_x"]["data"] == ["views/order.xml"], ch
assert ch["shop_x"]["assets"] == ["static/src/order.js"], ch
os.utime(os.path.join(mod, "__manifest__.py"), (later, later))                 # a manifest: upgrade AND restart
ch = server_sync.changes(card, "shop", since)
assert "__manifest__.py" in ch["shop_x"]["code"] and "__manifest__.py" in ch["shop_x"]["data"], ch
server_sync.live.psql = lambda db, sql: ""                                      # not installed: nothing counts
assert server_sync.changes(card, "shop", since) == {}
print("ok")

# an upgrade's errors: the database's own "Some modules are not loaded" line about OTHER modules (installed there,
# not on this addons path) comes at every start and is no failure of this upgrade; naming the module it is
LOG = ("2026-10-29 05:26:37,444 127280 ERROR scratch20 odoo.modules.loading: Some modules are not loaded, some "
       "dependencies or manifest may be missing: ['acc_move_notify_cr', 'cr_portal_rma']\n"
       "2026-10-29 05:26:38,001 127280 INFO scratch20 odoo.modules.loading: 80 modules loaded\n")
assert server_sync.upgrade_errors(LOG, ["credit_control_cr"]) == []
assert len(server_sync.upgrade_errors(LOG, "cr_portal_rma")) == 1
bad = LOG + "2026-10-29 05:26:39,002 127280 ERROR scratch20 odoo.modules.registry: Failed to load registry\n"
assert server_sync.upgrade_errors(bad, ["credit_control_cr"]) == [bad.splitlines()[-1]]
print("ok: upgrade errors")

# odoo_ui db=<name> in a folder without a project card: the user's server is synced with no card (it read card[0] and
# crashed with TypeError 'NoneType' object is not subscriptable)
from unittest import mock  # noqa: E402
from odoo_agent import cmd_ui, live  # noqa: E402
_srv = {"pid": os.getpid(), "dev": "", "port": 8069}
with mock.patch.object(server_sync, "user_server", return_value=_srv), \
        mock.patch.object(server_sync, "started_at", return_value=0), \
        mock.patch.object(server_sync, "last_sync", return_value=0), \
        mock.patch.object(live, "upgrade_running", return_value=False):
    assert cmd_ui._user_server(None, "scratch_nocard", quiet=True) == _srv
    assert server_sync.run_sync(None, "scratch_nocard", dry=True, quiet=True) == {"server": _srv, "did": [], "changes": {}}
print("ok: sync without a project card")

# a server Odoo 19+ restarted by itself (kill -HUP) carries ODOO_HTTP_SOCKET_FD / ODOO_READY_SIGHUP_PID in its
# environment: copied into the restarted server it adopted a dead socket and crashed at once (OSError: Bad file
# descriptor), while sync said "your server runs again"
import signal  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402
tmp = tempfile.mkdtemp()
fake = os.path.join(tmp, "odoo-bin")
open(fake, "w").write(
    "import os, socket, sys, time\n"
    "if os.environ.get('ODOO_HTTP_SOCKET_FD') or 'die' in sys.argv:\n"
    "    sys.exit('OSError: [Errno 9] Bad file descriptor')\n"
    "s = socket.socket(); s.bind(('127.0.0.1', int(sys.argv[1]))); s.listen(); time.sleep(30)\n")


def _old_server():
    """A detached process with the variables a self-restarted Odoo has (detached: reaped when it is killed)."""
    out = subprocess.run(["sh", "-c", f"'{sys.executable}' -c 'import time; time.sleep(60)' >/dev/null 2>&1 & echo $!"],
                         env=dict(os.environ, ODOO_HTTP_SOCKET_FD="5", ODOO_READY_SIGHUP_PID="1"),
                         capture_output=True, text=True)
    return int(out.stdout.strip())


old = _old_server()
time.sleep(0.3)
env = server_sync._environ(old)
assert "ODOO_HTTP_SOCKET_FD" not in env and "ODOO_READY_SIGHUP_PID" not in env and env.get("PATH")
s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
srv = {"pid": old, "port": port, "db": "scratch_sync", "cwd": tmp}
with mock.patch.object(server_sync, "_argv", return_value=[sys.executable, fake, str(port)]):
    log, pid = server_sync.restart(srv)
    assert pid and os.path.exists(f"/proc/{pid}"), open(log).read()[-300:]
    os.kill(pid, signal.SIGKILL)
    # a server that stops right after starting is said, with its last lines
    with mock.patch.object(server_sync, "_argv", return_value=[sys.executable, fake, str(port), "die"]):
        srv2 = dict(srv, pid=_old_server())
        assert server_sync.restart(srv2)[1] is None
        with mock.patch.object(server_sync, "user_server", return_value=dict(srv2, pid=_old_server(), dev="")), \
                mock.patch.object(server_sync, "started_at", return_value=0), \
                mock.patch.object(server_sync, "last_sync", return_value=0), \
                mock.patch.object(server_sync, "changes", return_value={"m": {"code": True, "data": False, "assets": False}}):
            did = server_sync.run_sync(None, "scratch_sync", quiet=True)["did"]
            assert "did NOT start again" in did[-1] and "Bad file descriptor" in did[-1], did
print("ok: a restart drops Odoo's own restart variables and says when the server did not come back")
