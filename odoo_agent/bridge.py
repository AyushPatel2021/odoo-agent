"""A host bridge for agents in a strict snap (Antigravity CLI).

Inside the snap the host's Python with Odoo's packages (a venv pointing into ~/.pyenv), psql and the Postgres socket
are not visible, so odoo-agent can look code up but cannot run Odoo, tests, try or the ui engine; a model then reads
odoo-agent's own source to find out why. TCP to 127.0.0.1 is allowed, so:

  odoo-agent bridge          on the host (a user service the installer sets up): listens on 127.0.0.1, runs the
                             odoo-agent / odoo-check commands it gets, in their folder, and sends back the output
  odoo-agent ... (in snap)   forwards the whole command to it and prints what the host run printed, with its exit code

Only odoo-agent and odoo-check run (no shell), only with the token from the config file the bridge writes into the
snap's own home (readable by this user only), only in a folder that exists.
"""
import glob
import hmac
import json
import os
import secrets
import socket
import socketserver
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = ".odoo-agent-bridge.json"
SNAPS = ("antigravity-cli",)            # strict snaps of agents; a classic snap (code) runs odoo-agent itself
MAX_REQUEST = 8 * 1024 * 1024           # a long request fits, nothing bigger
LOG = os.path.join(os.environ.get("ODOO_AGENT_CACHE") or os.path.expanduser("~/.cache/odoo-agent"), "bridge.log")
TOOLS = {"odoo-agent", "odoo-check"}
# exact names only: a prefix would let the caller point ODOO_AGENT_CACHE / ODOO_AGENT_CARDS at files it planted (a cache
# pickle, a card's python:) and run code on the host
FORWARD_ENV = ("ODOO_AGENT_FROM_SNAP", "CLAUDE_CODE_SESSION_ID", "ODOO_AGENT_SESSION_START")
MAX_SECONDS = 3 * 3600                   # one command (a try / test run takes minutes)


def in_snap():
    """Inside the strict snap of an agent: its bridge config is there, or the snap is one known to hide the host."""
    common = os.environ.get("SNAP_USER_COMMON", "")
    return bool(common) and (os.path.exists(os.path.join(common, NAME)) or os.environ.get("SNAP_NAME") in SNAPS)


def config_paths():
    """Where the bridge writes its port and token: the common home of each agent snap installed (the snap reads it
    there; the host's ~/.config is hidden from it)."""
    return [os.path.join(d, NAME) for d in (os.path.expanduser(f"~/snap/{n}/common") for n in SNAPS) if os.path.isdir(d)]


def _recv(conn):
    buf = b""
    while not buf.endswith(b"\n"):
        part = conn.recv(65536)
        if not part:
            break
        buf += part
    return json.loads(buf or b"{}")


# ── host side ──
class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            self.request.settimeout(30)                  # a client that never sends ties up no thread
            line = self.rfile.readline(MAX_REQUEST + 1)
            self.request.settimeout(None)
            if len(line) > MAX_REQUEST:
                raise ValueError("request too big")
            ans = run_request(json.loads(line or b"{}"), self.server.token)
        except Exception as e:  # noqa: BLE001  (one bad request never stops the bridge)
            ans = {"rc": 1, "out": "", "err": f"odoo-agent bridge: {e}\n"}
        self.wfile.write((json.dumps(ans) + "\n").encode())


def run_request(req, token):
    if not hmac.compare_digest(str(req.get("token", "")), token):
        return {"rc": 1, "out": "", "err": "odoo-agent bridge: wrong token\n"}
    argv, cwd = req.get("argv") or [], req.get("cwd") or ""
    if not argv or argv[0] not in TOOLS or not all(isinstance(a, str) for a in argv):
        return {"rc": 1, "out": "", "err": "odoo-agent bridge: only odoo-agent and odoo-check run here\n"}
    home = os.path.realpath(os.path.expanduser("~"))
    if argv[1:] == ["on"]:
        # read only, no other argument: any folder of the home may ask (no card there is an answer too: off, or on)
        real = os.path.realpath(cwd) if cwd else ""
        if not os.path.isdir(real) or not real.startswith(home + os.sep) or real.startswith(os.path.join(home, "snap") + os.sep):
            real = home
    else:
        real = os.path.realpath(cwd) if cwd else ""
        if not os.path.isdir(real) or not any(real == r or real.startswith(r + os.sep) for r in allowed_roots()):
            return {"rc": 1, "out": "", "err": f"odoo-agent bridge: {cwd!r} is not inside a project folder (a project "
                    "card's path) or an Odoo checkout\n"}
    env = dict(os.environ, **{k: v for k, v in (req.get("env") or {}).items() if isinstance(v, str) and k in FORWARD_ENV})
    import time
    t0 = time.time()
    try:
        r = subprocess.run([sys.executable, os.path.join(REPO, "bin", argv[0]), *argv[1:]], cwd=real, env=env,
                           input=req.get("stdin") or "", capture_output=True, text=True, timeout=MAX_SECONDS)
    except subprocess.TimeoutExpired:
        return {"rc": 124, "out": "", "err": f"odoo-agent bridge: stopped after {MAX_SECONDS} s\n"}
    try:                                         # what ran for the sandboxed agent, for the user to look at
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a") as f:
            f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "argv": [a[:200] for a in argv[:12]],
                                "cwd": real, "rc": r.returncode, "s": round(time.time() - t0, 1)}) + "\n")
    except OSError:
        pass
    return {"rc": r.returncode, "out": r.stdout, "err": r.stderr}


def allowed_roots():
    """The folders a sandboxed agent may run commands in: the project cards' paths and the Odoo checkouts, each inside
    the user's home (never the snap's own writable home)."""
    from . import detect, project
    home = os.path.realpath(os.path.expanduser("~"))
    roots = [project.parse_card(f)[0].get("path", "") for f in glob.glob(os.path.join(project.cards_dir(), "*.md"))]
    roots += list(detect.checkouts())
    out = []
    for r in roots:
        r = os.path.realpath(os.path.expanduser(r)) if r else ""
        if r and r.startswith(home + os.sep) and not r.startswith(os.path.join(home, "snap") + os.sep):
            out.append(r)
    return out


def _write_private(path, data):
    """The token file, in a folder the snap can write: never through a link it planted, always 0600. Written whole
    under a fresh name and renamed into place: a reader saw the empty file between create and write (rename replaces
    a planted link, it does not follow it)."""
    tmp = f"{path}.{secrets.token_hex(6)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def serve(port=0):
    token = secrets.token_hex(24)
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads, srv.token = True, token
    for p in config_paths():
        _write_private(p, {"port": srv.server_address[1], "token": token, "pid": os.getpid()})
    print(f"odoo-agent bridge: 127.0.0.1:{srv.server_address[1]} for {len(config_paths())} snap home(s)", flush=True)
    try:
        srv.serve_forever()
    finally:
        for p in config_paths():
            if os.path.exists(p):
                os.remove(p)
    return 0


# ── snap side ──
def forward(tool, argv):
    """Run `tool argv` on the host through the bridge -> its exit code (output printed as the host printed it)."""
    path = os.path.join(os.environ["SNAP_USER_COMMON"], NAME)
    try:
        conf = json.load(open(path))
        # a pipe nobody closes (a shell tool's stdin) must not hang the command: read only what is there now
        import select
        ready = sys.stdin is not None and not sys.stdin.isatty() and (
            not hasattr(sys.stdin, "fileno") or _fileno_ok() and select.select([sys.stdin], [], [], 0.5)[0])
        stdin = sys.stdin.read() if ready else ""
        req = {"token": conf["token"], "argv": [tool, *argv], "cwd": os.getcwd(), "stdin": stdin,
               "env": dict({k: v for k, v in os.environ.items() if k.startswith(FORWARD_ENV)},
                           ODOO_AGENT_FROM_SNAP=os.environ.get("SNAP_NAME", "snap"))}
        with socket.create_connection(("127.0.0.1", int(conf["port"])), timeout=10) as s:
            s.settimeout(None)                         # a try / test run takes minutes
            s.sendall((json.dumps(req) + "\n").encode())
            ans = _recv(s)
    except (OSError, ValueError, KeyError) as e:
        sys.stderr.write(
            f"odoo-agent: this agent runs in a sandbox (snap {os.environ.get('SNAP_NAME')}) where Odoo, its Python and "
            f"psql cannot run, and the odoo-agent bridge on the host did not answer ({type(e).__name__}). Ask the user "
            "to run on the host: systemctl --user start odoo-agent-bridge. Do not look into odoo-agent's own code.\n")
        return 2
    sys.stdout.write(ans.get("out", ""))
    sys.stderr.write(ans.get("err", ""))
    sys.stdout.flush()
    return int(ans.get("rc", 1))


def _fileno_ok():
    try:
        sys.stdin.fileno()
        return True
    except (OSError, ValueError, AttributeError):
        return False


def run(argv):
    port = int(argv[argv.index("--port") + 1]) if "--port" in argv else 0
    return serve(port)
