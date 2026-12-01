"""`sync`: bring the user's own running Odoo server up to date with the files, without the user doing anything.

  odoo-agent sync [--dry-run]       for the project card's database

What changed since the server started (or since the last sync) decides what is done:
  XML, data, csv, a manifest     `-u <modules>` in a separate process; the running server reloads its registry by
                                 itself on its next request (Odoo's database signaling, odoo/orm/environments.py)
  JS, SCSS, static XML           nothing: the asset bundle is rebuilt from the files' dates on the next page load
  Python (or a manifest)         a restart: the server is stopped and started again in the background with the SAME
                                 command, working folder and environment, its output in a log file; the upgrade
                                 runs between the stop and the start. A server started with --dev=reload restarts
                                 itself: nothing to do
Only modules of the project's own folders that are installed in the database count.
"""
import json
import os
import re
import signal
import subprocess
import sys
import time

from . import detect, live, project

STATE = os.path.join(__import__("odoo_agent.disk_cache", fromlist=["x"]).BASE, "sync")
DATA = (".xml", ".csv")
CODE = (".py",)
ASSETS = (".js", ".scss", ".css", ".xml")


def user_server(db):
    """The user's running Odoo server on db (not an upgrade, a test run or a shell), or None. No database named: None,
    never a server started without -d (psql -d "" would read another database, and sync would restart that server)."""
    if not db or db.strip() in ("?", ""):
        return None
    return next((s for s in live.servers() if s["mode"] == "server" and s["db"] == db), None)


def started_at(pid):
    """When the process started (epoch seconds), from /proc."""
    try:
        ticks = int(open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[19])
        boot = next(int(ln.split()[1]) for ln in open("/proc/stat") if ln.startswith("btime"))
        return boot + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return 0


def _safe(db):
    return re.sub(r"[^\w.-]", "_", db)


def _state_path(db):
    os.makedirs(STATE, exist_ok=True)
    return os.path.join(STATE, _safe(db) + ".json")


def last_sync(db, pid):
    try:
        st = json.load(open(_state_path(db)))
    except (OSError, ValueError):
        return 0
    return st.get("at", 0) if st.get("pid") == pid else 0


def project_modules(card):
    """{module name: folder} of the card's own folders (not core, not enterprise); none without a card."""
    if not card:
        return {}
    head = card[0]
    src = project.find_source(head.get("path") or os.getcwd())
    out = {}
    for entry in (head.get("addons") or "").split(","):
        root = os.path.abspath(os.path.join(src or "", os.path.expanduser(entry.strip()))) if entry.strip() else ""
        if not root or not os.path.isdir(root) or (src and project.is_core(root, src)):
            continue
        for m in detect.modules_in(root):
            out.setdefault(m, os.path.join(root, m))
    path = head.get("path", "")
    for m in detect.modules_in(path) if os.path.isdir(path) else []:
        out.setdefault(m, os.path.join(path, m))
    return out


def changes(card, db, since):
    """{module: {"code": [...], "data": [...], "assets": [...]}} of installed project modules changed after since."""
    mods = project_modules(card)
    installed = set(live.psql(db, "select name from ir_module_module where state = 'installed'").split()) if mods else set()
    out = {}
    for name, folder in mods.items():
        if name not in installed:
            continue
        hit = {"code": [], "data": [], "assets": []}
        for root, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("__pycache__", "node_modules", "tests")]
            static = os.sep + "static" + os.sep in root + os.sep
            for f in files:
                p = os.path.join(root, f)
                try:
                    if os.path.getmtime(p) <= since:
                        continue
                except OSError:
                    continue
                rel = os.path.relpath(p, folder)
                if f == "__manifest__.py":
                    hit["code"].append(rel)
                    hit["data"].append(rel)
                elif static and f.endswith(ASSETS):
                    hit["assets"].append(rel)
                elif f.endswith(CODE):
                    hit["code"].append(rel)
                elif f.endswith(DATA):
                    hit["data"].append(rel)
        if any(hit.values()):
            out[name] = hit
    return out


def _argv(pid):
    return [a for a in open(f"/proc/{pid}/cmdline", "rb").read().decode(errors="replace").split("\0") if a]


RESTART_ONLY = ("ODOO_HTTP_SOCKET_FD", "ODOO_READY_SIGHUP_PID")


def _environ(pid):
    try:
        raw = open(f"/proc/{pid}/environ", "rb").read().decode(errors="replace")
    except OSError:
        return dict(os.environ)
    env = dict(kv.split("=", 1) for kv in raw.split("\0") if "=" in kv)
    # a server Odoo 19+ restarted itself (kill -HUP, --dev=reload) got its listening socket and its parent's pid in
    # these: copied into a new server it adopts a dead socket (OSError: Bad file descriptor) and signals a stale pid
    for k in RESTART_ONLY:
        env.pop(k, None)
    return env


def _without(args, drop_value, drop_flag):
    """odoo-bin options without the given ones (with their value when they take one)."""
    out, i = [], 0
    while i < len(args):
        a = args[i]
        name = a.split("=", 1)[0]
        if name in drop_flag:
            i += 1
            continue
        if name in drop_value:
            i += 1 if "=" in a else 2
            continue
        out.append(a)
        i += 1
    return out


def upgrade_cmd(argv, modules):
    """The server's own command (same python, addons, config, database) turned into a one-shot upgrade."""
    k = next(i for i, a in enumerate(argv) if a.endswith("odoo-bin"))
    opts = _without(argv[k + 1:], {"-u", "--update", "-i", "--init", "-p", "--http-port", "--xmlrpc-port",
                                   "--gevent-port", "--longpolling-port", "--dev", "--workers"},
                    {"--stop-after-init", "server"})
    return argv[:k + 1] + opts + ["-u", ",".join(sorted(modules)), "--stop-after-init", "--no-http", "--workers=0"]


def upgrade_errors(output, modules):
    """ERROR / CRITICAL lines of an upgrade, without the database's own "Some modules are not loaded" line about other
    modules (installed there but not on this addons path): it comes at every start and is not this upgrade's failure."""
    mods = [modules] if isinstance(modules, str) else list(modules)
    return [ln for ln in output.splitlines() if (" ERROR " in ln or " CRITICAL " in ln)
            and not ("Some modules are not loaded" in ln and not any(f"'{m}'" in ln for m in mods))]


def _children(pid):
    out = []
    for p in os.listdir("/proc"):
        try:
            if p.isdigit() and int(open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split()[1]) == pid:
                out.append(int(p))
        except (OSError, IndexError, ValueError):
            pass
    return out


def restart(server, upgrade=None):
    """Stop the user's server, run the upgrade if any, start the same command in the background. -> (log, new pid)."""
    pid = server["pid"]
    argv, env, cwd = _argv(pid), _environ(pid), server.get("cwd") or os.getcwd()
    kids = _children(pid)                           # prefork workers: they hold the inherited listening socket
    os.kill(pid, signal.SIGTERM)
    for _ in range(200):
        if not os.path.exists(f"/proc/{pid}"):
            break
        time.sleep(0.1)
    else:
        for p in [pid] + kids:
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
    port = int(server.get("port") or 8069)
    for _ in range(100):                            # the old socket must be gone, or the new server cannot bind
        if live.port_free(port):
            break
        time.sleep(0.1)
    if upgrade:
        r = subprocess.run(upgrade_cmd(argv, upgrade), cwd=cwd, env=env, capture_output=True, text=True)
        bad = upgrade_errors(r.stdout + r.stderr, upgrade)
        if r.returncode or bad:
            print("  upgrade FAILED:\n    " + "\n    ".join((bad or (r.stdout + r.stderr).splitlines())[-8:]))
    log = os.path.join(STATE, f"server-{_safe(server['db'])}.log")
    # the same command; -u / --stop-after-init of the original start are not repeated
    k = next(i for i, a in enumerate(argv) if a.endswith("odoo-bin"))
    again = argv[:k + 1] + _without(argv[k + 1:], {"-u", "--update", "-i", "--init"}, {"--stop-after-init"})
    proc = subprocess.Popen(again, cwd=cwd, env=env, stdout=open(log, "a"), stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, start_new_session=True)
    for _ in range(300):
        if not live.port_free(port) or proc.poll() is not None:
            break
        time.sleep(0.2)
    time.sleep(1)                                   # a server that dies right after binding (bad config, bad fd)
    return log, (proc.pid if proc.poll() is None else None)


def run_sync(card, db, dry=False, quiet=False):
    """-> {"server": ..., "did": [...], "changes": {...}}; does what the changes need, says it in one line each."""
    server = user_server(db)
    if not server:
        return {"server": None, "did": [], "changes": {}}
    since = max(started_at(server["pid"]), last_sync(db, server["pid"]))
    ch = changes(card, db, since)
    data = sorted(m for m, h in ch.items() if h["data"])
    code = sorted(m for m, h in ch.items() if h["code"])
    did = []
    if code and "reload" not in (server.get("dev") or ""):
        did.append(f"restart (Python changed in {', '.join(code)})" + (f" with an upgrade of {', '.join(data)}" if data else ""))
        if not dry:
            log, pid = restart(server, data)
            server = dict(server, pid=pid)
            if pid:
                did.append(f"your server runs again in the background (pid {pid}); its output: {log}")
            else:
                tail = open(log, errors="ignore").read().splitlines()[-6:]
                did.append(f"your server did NOT start again: it stopped at once. Its last lines ({log}):\n    "
                           + "\n    ".join(tail) + "\n  start it with its usual command (the user's), not -u")
    elif data:
        did.append(f"upgrade {', '.join(data)} (your server reloads it by itself)")
        if not dry:
            r = subprocess.run(upgrade_cmd(_argv(server["pid"]), data), cwd=server.get("cwd") or None,
                               env=_environ(server["pid"]), capture_output=True, text=True)
            bad = upgrade_errors(r.stdout + r.stderr, data)
            if r.returncode or bad:
                did.append("upgrade FAILED: " + " | ".join((bad or (r.stdout + r.stderr).splitlines())[-4:])[:600])
    if any(h["assets"] for h in ch.values()):
        did.append("JS / SCSS changed: nothing to do, the next page load uses them")
    if not dry:
        json.dump({"pid": server["pid"], "at": time.time()}, open(_state_path(db), "w"))
    if not quiet:
        for line in did:
            print(f"odoo-agent sync: {line}", file=sys.stderr)
    return {"server": server, "did": did, "changes": ch}


def run(argv):
    card = project.find_card(os.getcwd())
    if not card:
        sys.exit("odoo-agent sync: no project card for this folder (odoo-agent init or the panel)")
    db = card[0].get("db", "")
    res = run_sync(card, db, dry="--dry-run" in argv, quiet=True)
    if not res["server"]:
        print(f"odoo-agent sync: no Odoo server of yours is running on {db}: nothing to bring up to date")
        return 0
    s = res["server"]
    print(f"odoo-agent sync: your server on {db} (pid {s['pid']}, port {s['port']})")
    for line in res["did"] or ["up to date: nothing changed since it started"]:
        print(f"  {line}")
    return 0
