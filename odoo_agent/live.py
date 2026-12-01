"""Talking to real Odoo: running servers, the safety gate, and a read-only `odoo-bin shell` runner."""
import configparser
import json
import os
import re
import socket
import subprocess
import sys

# odoo-bin long options we care about (optparse accepts any unambiguous prefix, e.g. --addons=)
LONG = {"--database": "db", "--http-port": "port", "--xmlrpc-port": "port", "--config": "conf",
        "--addons-path": "addons", "--update": "update", "--init": "init", "--db_user": "db_user",
        "--test-enable": "test", "--test-tags": "test", "--test-file": "test", "--stop-after-init": "once",
        "--dev": "dev"}
SHORT = {"-d": "db", "-p": "port", "-c": "conf", "-u": "update", "-i": "init"}
FLAGS = {"test", "once"}


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def parse_args(argv):
    """odoo-bin argv -> {db, port, conf, addons, update, init, test, once, dev, shell}."""
    out, i = {"shell": "shell" in argv}, 0
    while i < len(argv):
        a = argv[i]
        key, val = None, None
        if a.startswith("--"):
            name, _eq, val = a.partition("=")
            hits = [k for k in LONG if k == name] or [k for k in LONG if k.startswith(name) and len(name) > 4]
            key = LONG[hits[0]] if len(hits) == 1 else None
            if key and not _eq and key not in FLAGS:
                val = argv[i + 1] if i + 1 < len(argv) else ""
                i += 1
        elif a in SHORT:
            key, val = SHORT[a], argv[i + 1] if i + 1 < len(argv) else ""
            i += 1
        if key:
            out[key] = True if key in FLAGS else val
        i += 1
    return out


def read_conf(path):
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read(os.path.expanduser(path))
        return dict(cp["options"]) if cp.has_section("options") else {}
    except (configparser.Error, OSError):
        return {}


def started_by(pid):
    """Who started this server: an agent (its shell leaves its mark in the server's environment: Claude Code
    CLAUDECODE, Codex CODEX_*, Antigravity's snap or its own variables), odoo-agent's ui engine, or the user in a
    terminal (a terminal / tmux / an editor among its parents). Agents and users follow different rules for a
    server (restart it or ask first): `env` says which."""
    try:
        env = dict(kv.split("=", 1) for kv in open(f"/proc/{pid}/environ", "rb").read().decode("utf-8", "replace")
                   .split("\0") if "=" in kv)
    except OSError:
        env = {}
    if "OA_UI_CONF" in env:
        return "odoo-agent's ui engine"
    if env.get("CLAUDECODE") or env.get("CLAUDE_CODE_SESSION_ID"):
        sid = env.get("CLAUDE_CODE_SESSION_ID", "")
        return "an agent: Claude Code" + (f" (session {sid[:8]})" if sid else "")
    if any(k.startswith("CODEX_") for k in env):
        return "an agent: Codex"
    if env.get("SNAP_NAME", "").startswith("antigravity") or any(k.startswith(("ANTIGRAVITY", "GEMINI_CLI")) for k in env):
        return "an agent: Antigravity"
    p, seen = pid, 0
    while p and p > 1 and seen < 12:
        try:
            stat = open(f"/proc/{p}/stat").read()
            cmd = open(f"/proc/{p}/cmdline", "rb").read().decode("utf-8", "replace").replace("\0", " ")
        except OSError:
            break
        name = os.path.basename(cmd.split(" ", 1)[0]) if cmd else ""
        if re.search(r"\b(claude|codex|agy|antigravity)\b", cmd):
            return f"an agent ({name})"
        if re.search(r"(?:^|[-/])(gnome-terminal|konsole|xterm|kitty|alacritty|terminator|tilix|wezterm|tmux|screen|"
                     r"sshd|code|pycharm|idea)", name):
            return f"you, in a terminal ({name})"
        p = int(stat.rsplit(")", 1)[1].split()[1])
        seen += 1
    return "unknown (detached from its terminal)"


def servers():
    """Every running odoo-bin process, with its effective db/port (args, then its config file)."""
    out = []
    for line in run(["ps", "-eo", "pid=,etime=,args="]).stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3 or "odoo-bin" not in parts[2] or "ps -eo" in parts[2]:
            continue
        pid, etime, args = parts
        # the real argument list: a wrapper (bash -c "... odoo-bin ...", flock, timeout) only NAMES odoo-bin inside a
        # string; split on spaces it looked like the server itself, and its own argv has no odoo-bin (StopIteration)
        try:
            argv = [x for x in open(f"/proc/{pid}/cmdline", "rb").read().decode(errors="replace").split("\0") if x]
            if os.stat(f"/proc/{pid}").st_uid != os.getuid():
                continue                                  # another user's server is not ours to sync or restart
        except OSError:
            argv = args.split()
        if not any(os.path.basename(a) == "odoo-bin" or a.endswith("/odoo-bin") for a in argv):
            continue
        at = [i for i, x in enumerate(argv) if x.endswith("odoo-bin")][0]
        a = parse_args(argv[at + 1:])
        conf_path = a.get("conf") or os.path.expanduser("~/.odoorc")
        conf = read_conf(conf_path)
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            cwd = ""
        # the interpreter as started (a venv python is a symlink: /proc/<pid>/exe would show the system python)
        exe = argv[0] if "python" in os.path.basename(argv[0]) else ""
        if exe and not os.path.isabs(exe) and cwd:
            exe = os.path.normpath(os.path.join(cwd, exe))
        mode = ("UPGRADE" if a.get("update") or a.get("init") else "test" if a.get("test") else
                "shell" if a.get("shell") else "one-shot" if a.get("once") else "server")
        # `odoo-bin -u mod` without --stop-after-init upgrades at start, then SERVES for hours: once its port answers
        # it is the user's server (it read as an upgrade forever: try waited for it, sync saw no server, and an agent
        # killed the user's server three times to get past it)
        if mode == "UPGRADE" and not a.get("once") and not a.get("test") and not a.get("shell") \
                and str(a.get("port") or conf.get("http_port") or 8069).isdigit() \
                and not port_free(int(a.get("port") or conf.get("http_port") or 8069)):
            mode = "server"
        out.append({"pid": int(pid), "etime": etime, "mode": mode, "db": a.get("db") or conf.get("db_name") or "",
                    "port": a.get("port") or conf.get("http_port") or ("" if mode != "server" else "8069"),
                    "update": a.get("update") or a.get("init") or "", "dev": a.get("dev") or "",
                    "conf": conf_path if (a.get("conf") or os.path.exists(conf_path)) else "", "cwd": cwd,
                    "python": exe, "args": args,
                    # the checkout it runs from (env groups the servers by it: another version's server is not ours)
                    "src": os.path.dirname(os.path.normpath(os.path.join(cwd, argv[at]))) if cwd or os.path.isabs(argv[at]) else ""})
    return out


def upgrade_running(db):
    return next((s for s in servers() if s["mode"] == "UPGRADE" and s["db"] == db), None)


def port_free(port):
    with socket.socket() as s:
        s.settimeout(0.2)
        return s.connect_ex(("127.0.0.1", port)) != 0


def guard(card, tool):
    """The project card's db, or exit with the reason it must not be touched live."""
    if not card:
        from . import project
        # what still works: a run folder (a test harness) names its database in the environment
        run_db = os.environ.get("ODOO_AGENT_TEST_DB", "")
        how = (f"pass --db {run_db} (MCP: db={run_db}), this run's database" if run_db not in ("", "ask", "copy")
               else "pass --db <database> (MCP: db=<database>) for this one call, or ask the user which database")
        sys.exit(f"odoo-agent {tool}: this folder has no project card, so no database is chosen: {how}. "
                 f"(A card is made with odoo-agent init; template: projects/_template.md of the tool, in {project.cards_dir()})")
    head = card[0]
    db = head.get("db", "?")
    if db == "?":
        sys.exit(f"odoo-agent {tool}: the project card has `db: ?`. Ask the user which database, then fill it in "
                 "(odoo-agent init --set db=<name>), or pass -d <database> for this one call.")
    if head.get("live", "").lower() == "no":
        sys.exit(f"odoo-agent {tool}: the card says `live: no` for this project ({card[1]}). Use show/where instead.")
    busy = upgrade_running(db)
    if busy:
        sys.exit(f"odoo-agent {tool}: an install/upgrade is running on {db} (pid {busy['pid']}), the schema may be "
                 f"mid-change. Wait for it to finish.")
    return head, db


def addons_arg(src, head):
    """The card's addons as odoo-bin's --addons-path: ~ expanded, relative entries joined to the checkout (a card's
    ~/workspace/... path was joined as <checkout>/~/workspace/..., the module was not loaded, and every query of its
    models was a KeyError)."""
    return ",".join(os.path.join(src, os.path.expanduser(p.strip())) for p in (head.get("addons") or "addons").split(",")
                    if p.strip())


def shell(src, card, script, marker, tool):
    """Run `script` in `odoo-bin shell` on the card's db (read-only by contract: scripts end in rollback)
    and return the JSON printed after `marker`."""
    head, db = guard(card, tool)
    python = head.get("python") or os.environ.get("ODOO_PYTHON") or sys.executable
    addons = addons_arg(src, head)
    cmd = [python, os.path.join(src, "odoo-bin"), "shell", "-d", db, f"--addons-path={addons}",
           "--no-http", "--log-level=error"]
    if head.get("lock"):
        cmd = ["flock", head["lock"]] + cmd
    print(f"loading Odoo on {db} (read-only) ...", file=sys.stderr)
    r = run(cmd, input=script, cwd=src, timeout=900)
    line = next((l for l in r.stdout.splitlines() if l.startswith(marker)), None)
    if not line:
        sys.exit(f"odoo-agent {tool}: odoo-bin shell failed:\n{(r.stderr or r.stdout)[-2000:]}")
    return json.loads(line[len(marker):])


def db_stamp(db):
    """Changes whenever a module, field or view changes (cache key for live answers)."""
    q = ("select coalesce(max(write_date)::text,'') from ir_module_module union all "
         "select coalesce(max(write_date)::text,'') from ir_model_fields union all "
         "select coalesce(max(write_date)::text,'') from ir_ui_view")
    r = run(["psql", "-d", db, "-tAc", q])
    if r.returncode:
        sys.exit(f"odoo-agent: cannot read database {db!r}: {r.stderr.strip()}")
    return r.stdout.replace("\n", "|")


def psql(db, sql):
    r = run(["psql", "-d", db, "-tAc", sql])
    return r.stdout.strip() if r.returncode == 0 else None


def check_python(python):
    """Does this interpreter have Odoo's dependencies? (the system python usually does not)"""
    if not python or not os.path.exists(python):
        return False, f"{python or '(none)'} does not exist"
    r = run([python, "-c", "import babel, lxml, psycopg2, werkzeug; print('ok')"])
    return (r.stdout.strip() == "ok"), (r.stderr.strip().splitlines() or [""])[-1]
