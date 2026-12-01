"""Run: python3 tests/test_bridge.py
The host bridge for a strict snap (Antigravity CLI): only commands inside the snap forward (Claude Code, Codex and a
classic snap such as VS Code run odoo-agent themselves), only odoo-agent / odoo-check run, only with the token, only
in a folder of the user's home; a forwarded command prints what the host run printed and gives its exit code.
"""
import json
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
sys.path.insert(0, ROOT)
from odoo_agent import bridge  # noqa: E402

with tempfile.TemporaryDirectory() as home:
    home = os.path.realpath(home)
    common = os.path.join(home, "snap", "antigravity-cli", "common")
    os.makedirs(common)
    base = {k: v for k, v in os.environ.items() if not k.startswith("SNAP")}

    def snap_env(**kw):
        old = dict(os.environ)
        os.environ.clear()
        os.environ.update(base, **kw)
        try:
            return bridge.in_snap()
        finally:
            os.environ.clear()
            os.environ.update(old)
    assert not snap_env(), "on the host (Claude Code, Codex): nothing forwards"
    assert not snap_env(SNAP_NAME="code", SNAP_USER_COMMON=os.path.join(home, "snap", "code", "common")), "classic snap"
    assert snap_env(SNAP_NAME="antigravity-cli", SNAP_USER_COMMON=common), "the known strict agent snap"

    # the host side refuses what it must not run
    tok = "t" * 48
    ok = lambda **kw: dict({"token": tok, "argv": ["odoo-agent", "history"], "cwd": home}, **kw)  # noqa: E731
    os.environ["HOME"] = home
    assert "wrong token" in bridge.run_request(ok(token="x"), tok)["err"]
    assert "only odoo-agent" in bridge.run_request(ok(argv=["bash", "-c", "id"]), tok)["err"]
    assert "only odoo-agent" in bridge.run_request(ok(argv=["odoo-agent", 1]), tok)["err"]
    assert "not inside a project folder" in bridge.run_request(ok(cwd="/etc"), tok)["err"]
    assert "not inside a project folder" in bridge.run_request(ok(cwd=home + "/../.."), tok)["err"]
    assert "not inside a project folder" in bridge.run_request(ok(cwd=home), tok)["err"], "the home itself is not a project"

    # a real round trip: the bridge on the "host", a client that is "in the snap"
    env = dict(base, HOME=home, ODOO_AGENT_CARDS=os.path.join(home, "cards"), ODOO_AGENT_CACHE=os.path.join(home, ".cache"))
    os.makedirs(os.path.join(home, "cards"))
    srv = subprocess.Popen([sys.executable, os.path.join(ROOT, "bin", "odoo-agent"), "bridge"], env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
    try:
        conf = os.path.join(common, bridge.NAME)
        for _ in range(100):
            if os.path.exists(conf):
                break
            time.sleep(0.1)
        c = json.load(open(conf))
        assert oct(os.stat(conf).st_mode & 0o777) == "0o600" and len(c["token"]) == 48, c
        work = os.path.join(home, "work")
        os.makedirs(work)
        open(os.path.join(home, "cards", "work.md"), "w").write(f"path: {work}\n\n# work\n")   # a project folder
        snap = dict(base, SNAP_NAME="antigravity-cli", SNAP_USER_COMMON=common, HOME=common)
        r = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "odoo-agent"), "history"], cwd=work, env=snap,
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0 and "odoo-agent history: off" in r.stdout, r.stdout + r.stderr
        # a variable the caller sets never reaches the host run: ODOO_AGENT_CACHE / _CARDS would plant code there
        r = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "odoo-agent"), "history"], cwd=work,
                           env=dict(snap, ODOO_AGENT_CARDS=os.path.join(home, "planted")), capture_output=True, text=True,
                           timeout=60)
        assert "no project card here" not in r.stdout, "the host kept its own cards folder: " + r.stdout
        outside = os.path.join(home, "elsewhere")
        os.makedirs(outside)
        r = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "odoo-agent"), "history"], cwd=outside, env=snap,
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 1 and "not inside a project folder" in r.stderr, r.stderr
        r = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "odoo-check"), "nope.xml"], cwd=work, env=snap,
                           capture_output=True, text=True, timeout=60)
        assert "odoo-check" in r.stdout + r.stderr, r.stdout + r.stderr       # ran on the host, said its own thing
        log = [json.loads(ln) for ln in open(os.path.join(home, ".cache", "bridge.log"))]
        assert [e["argv"][0] for e in log] == ["odoo-agent", "odoo-agent", "odoo-check"] and log[0]["cwd"] == work, log
        # the bridge down: one clear line, never a reason to read odoo-agent's code
        os.killpg(srv.pid, 15)
        srv.wait(10)
        json.dump(c, open(conf, "w"))                  # its config left behind (a crash): the port answers nobody
        r = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "odoo-agent"), "history"], cwd=work, env=snap,
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 2 and "systemctl --user start odoo-agent-bridge" in r.stderr, r.stderr
    finally:
        if srv.poll() is None:
            os.killpg(srv.pid, 9)
print("ok")
