"""`ui`: the real screen through Odoo's own browser test tool, kept warm between commands.

  odoo-agent ui start [--db NAME] [--as LOGIN]  start the engine on the project card's database (or NAME)
  odoo-agent ui open <target> [record id] [--as LOGIN] [--size desktop|laptop|tablet|mobile|WxH]
                                                `ui open product.product 1599`: that record, in its own company; a
                                                record opened is checked to BE the screen reached (else FAIL)
  odoo-agent ui check <target> [record id] [--out f.png] [--no-explore]   open, wait until idle, lint, errors,
                                                screenshot, then click each menu / tab / nav button of the page (never
                                                save, delete, send, submit, log out): "click X -> OK | ERROR ..."
  odoo-agent ui shot [target] [--out f.png] [--full] [--size ...] [--ref design.png] [--box "<text|css>"]   also the dark variant when the
                                                page has one; --ref: yours beside the reference, in one picture
  odoo-agent ui click <text | selector>         click the visible element with that text (or CSS selector)
  odoo-agent ui fill <field> <value>            set a form field (many2one: types and picks the first match)
  odoo-agent ui type <text> [--keys Enter,Tab]  real key strokes into the focused element (click it first), then keys
  odoo-agent ui save | errors | steps | eval <js>
  odoo-agent ui pick <css selector | text> [--full]   the element on the open screen -> its view / template source, a
                                                TESTED inherit xpath, the .scss of its CSS (what the picker gives)
  odoo-agent ui download <report xml id | /url> [--record ID] [--out f] [--find "<text>" [--height PT]]   a report as
                                       a real PDF (or any download); --find: a PNG of the PDF's part that starts there
  odoo-agent ui map [module dir]                every screen of the module and its target (actions, portal pages)
  odoo-agent ui crawl [module dir]              check every screen of the module, and the first record of each
  odoo-agent ui reload [module]                 after a code change: upgrade the module, the engine restarts
  odoo-agent ui tour <name> [--url /path]       run a tour      odoo-agent ui hoot <module>   its JS unit tests
  odoo-agent ui save-test <module dir> <name> [--no-run]   the steps since the last `open` as an Odoo tour plus
                                                the HttpCase that runs it, in the module; then runs it once
  odoo-agent ui status | stop                   stop: the engine, its Chrome and Chrome's profile; it says if anything
                                                is left
  --as LOGIN: look as that user (no password needed, none changed); --as portal: a portal
  customer who owns records of the module around the working directory (--as user:portal: the real user
  whose login is "portal").
  Options: --db NAME (else the card's), --addons PATH (else the card's), --json (the raw answer), --own.
  When YOUR Odoo server runs on that database, ui brings it up to date first (odoo-agent sync: an upgrade for
  changed XML / data, a background restart for changed Python) and then works on it: no second server, and what it
  does is real. --own: the engine's own server instead, where everything is rolled back (its own engine, beside the
  one on your server: neither stops the other).
  Every result names its session (login, companies, the action's domain); a click that finds nothing names the page,
  its visible buttons, and why a button of the form is not shown (invisible / groups).

target = a menu, action or view xml id (module.name, or the bare name when it is unique), 'model,id' (or model id), a model, a menu
path ("Sales / Orders"), a /path, an http(s) URL or a local file (any page can be shot). A form view opens the record
given (else the first one, else a new one). Every command runs inside Odoo's test transaction: what it changes (a saved
record, a confirmed order) is rolled back when the engine stops. It stops by itself after 15 idle minutes.

Only Odoo's own pieces are used (odoo-bin shell, HttpCase, ChromeBrowser): Chrome and websocket-client as Odoo's own
browser tests need them, nothing else. Card keys: db, addons, python, ui_login (default admin).
"""
import contextlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

from . import detect, project

ENGINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui_engine.py")
STATE_DIR = os.path.join(__import__("odoo_agent.disk_cache", fromlist=["x"]).BASE, "ui")
IDLE = int(os.environ.get("ODOO_AGENT_UI_IDLE", "900"))
SIZES = ("desktop", "laptop", "tablet", "mobile")      # ui_engine.set_size, or WIDTHxHEIGHT
ADDONS = ""                                           # --addons: an addons path without a project card
OWN = False                                           # --own: the engine's own rolled-back server, even when yours runs


def _paths(db, own=None):
    """The files of the engine slot of db. --own engines have their own slot: one started for a test on the same
    database stopped the engine another session had on the user's server, again and again, mid-session"""
    os.makedirs(STATE_DIR, exist_ok=True)
    base = os.path.join(STATE_DIR, re.sub(r"[^\w.-]", "_", db) + ("@own" if (OWN if own is None else own) else ""))
    return {"state": base + ".json", "sock": base + ".sock", "ready": base + ".ready", "log": base + ".log",
            "lock": base + ".lock",
            "shots": __import__("odoo_agent.disk_cache", fromlist=["x"]).readable("ui/shots")}


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (OSError, TypeError):
        return False


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def setup(card, db=None):
    """(src, db, python, addons path) for the engine, from the card (and --db, --addons)."""
    head = dict(card[0]) if card else {}
    if ADDONS:
        head["addons"] = ADDONS
    src = project.find_source(head.get("path") or os.getcwd()) or project.find_source(os.getcwd())
    if not src:
        sys.exit("odoo-agent ui: not inside an Odoo checkout and no project card (run odoo-agent init)")
    # no card: the run's database when its environment names one (a test harness), as test and try use it
    run_db = os.environ.get("ODOO_AGENT_TEST_DB", "")
    db = db or head.get("db", "") or (run_db if run_db not in ("ask", "copy") else "")
    if not db or db == "?":
        sys.exit("odoo-agent ui: which database? This folder has no project card naming one: pass --db NAME (MCP: "
                 "db=NAME), a database with your module installed (odoo_try's copies are dropped after its run)")
    roots = [os.path.abspath(os.path.join(src, os.path.expanduser(p.strip())))
             for p in (head.get("addons") or "odoo/addons,addons").split(",") if p.strip()]
    base = os.path.join(src, "odoo", "addons")
    if base not in roots:
        roots.insert(0, base)
    # the module the agent works on (around or right under the working folder) is on the path even without a card
    # that names its folder: a run folder outside the card's addons got a 404 on its own model's get_views
    here = _module_dir()
    here = os.path.dirname(here) if here else os.getcwd() if any(
        os.path.isfile(os.path.join(os.getcwd(), d, "__manifest__.py")) for d in os.listdir(os.getcwd())) else None
    if here and not ADDONS and os.path.realpath(here) not in {os.path.realpath(r) for r in roots}:
        roots.append(here)
    py = head.get("python") or detect.python_for(src) or sys.executable
    return src, db, py, ",".join(r for r in roots if os.path.isdir(r))


def _state_of(name):
    """The running engine of a state file name (<db>.json) in STATE_DIR, or None."""
    if not name.endswith(".json"):
        return None
    try:
        st = json.load(open(os.path.join(STATE_DIR, name)))
    except (OSError, ValueError):
        return None
    return st if isinstance(st, dict) and st.get("db") and running(st["db"], name.endswith("@own.json")) else None


def _registry_seq(db):
    """The database's registry change counter (Odoo bumps it on every install / upgrade), '' when unreadable."""
    for sql in ("SELECT max(id) FROM orm_signaling_registry", "SELECT last_value FROM base_registry_signaling"):
        try:
            r = subprocess.run(["psql", "-qtAX", "-d", db, "-c", sql], capture_output=True, text=True, timeout=8)
        except (OSError, subprocess.SubprocessError):
            return ""
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    return ""


def running(db, own=None):
    p = _paths(db, own)
    try:
        st = json.load(open(p["state"]))
    except (OSError, ValueError):
        return None
    return st if alive(st.get("pid")) and os.path.exists(p["sock"]) else None


def _attach_cmd(server):
    """odoo-bin shell with the user's server's own python, config, addons and data folder (its session store)."""
    from .server_sync import _argv, _without
    argv = _argv(server["pid"])
    k = next(i for i, a in enumerate(argv) if a.endswith("odoo-bin"))
    opts = _without(argv[k + 1:], {"-u", "--update", "-i", "--init", "-p", "--http-port", "--xmlrpc-port",
                                   "--gevent-port", "--longpolling-port", "--dev", "--workers", "--max-cron-threads"},
                    {"--stop-after-init", "server"})
    return argv[:k + 1] + ["shell"] + opts + ["--no-http", "--log-level=warn"]


def start(card, db=None, login=None, quiet=False):
    src, db, py, addons = setup(card, db)
    # two calls for one database at once (two sessions) each started an engine; one lost its state file and ran on
    # unseen. One start per slot at a time: the second waits and then reuses the first one's engine
    import fcntl
    with open(_paths(db)["lock"], "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _start(card, src, db, py, addons, login, quiet)


def _start(card, src, db, py, addons, login=None, quiet=False):
    server = None if OWN else _user_server(card, db, quiet)
    if OWN and not quiet:
        from . import server_sync
        if server_sync.user_server(db):
            # the own engine keeps ONE transaction open for its whole life (that is how it rolls back): a row it
            # changed (a portal user's settings row) stays locked, and the user's server request on it hung 6 minutes
            print(f"odoo-agent ui: your own server also runs on {db}: rows this engine changes stay locked until "
                  "`ui stop`, so requests of your server that touch them wait (a page that hangs there is this "
                  "lock, not your code)", file=sys.stderr)
    raw = card[0].get("allow") if card else None
    allow = project.allow_of(card[0] if card else None)  # no allow: line = project.DEFAULT_ALLOW
    if not server and "server" not in allow:
        # the folder does not let the tool start Odoo servers: on the user's own running server only
        sys.exit(f"odoo-agent ui: this folder's settings do not allow starting Odoo servers (allow: {(raw or '').strip() or 'none'}), "
                 f"and no Odoo server of yours runs on {db}: start yours (the engine then works on it) or allow servers "
                 "in the panel")
    st = running(db)
    portal = _portal_setup(card)
    # an engine started outside the module has no portal customer: started again once a module is known (a build got
    # "--as portal needs the module" three times, with module_dir given)
    # an upgrade (-u) run by another process since the engine started: the engine and its browser kept the views
    # they loaded (a new stat button stayed missing until `ui stop`)
    reg = _registry_seq(db)
    if st and bool(st.get("attached")) == bool(server) and (not server or st.get("server_pid") == server["pid"]) \
            and st.get("addons", addons) == addons and (st.get("portal", True) or not portal) \
            and (not reg or st.get("reg", reg) == reg):
        return st
    if st:
        _stop_slot(db, OWN)                           # the user's server came, went or restarted, or other addons
    p = _paths(db)
    for f in (p["sock"], p["ready"]):
        if os.path.exists(f):
            os.remove(f)
    if os.path.isdir(p["shots"]):                     # screenshots and downloads older than a day
        for f in os.listdir(p["shots"]):
            if time.time() - os.path.getmtime(os.path.join(p["shots"], f)) > 86400:
                os.remove(os.path.join(p["shots"], f))
    port = _free_port()
    conf = {"sock": p["sock"], "ready": p["ready"], "idle": IDLE, "shots": p["shots"], "cwd": os.getcwd(),
            "login": (login if login != "portal" else "") or (card[0].get("ui_login") if card else "") or "admin",
            "portal_setup": portal,
            # allow: testdata (panel: "Make test customers and records"): on the user's own running server too
            "testdata": "testdata" in project.allow_of(card[0] if card else None)}
    cmd = [py, os.path.join(src, "odoo-bin"), "shell", "-d", db, f"--addons-path={addons}", f"--http-port={port}",
           "--gevent-port=0", "--log-level=warn"]
    env, cwd = os.environ, src
    if server:
        from .server_sync import _environ
        conf["attach"] = {"url": f"http://127.0.0.1:{server['port'] or 8069}"}
        cmd, env, cwd = _attach_cmd(server), _environ(server["pid"]), server.get("cwd") or src
        port = int(server["port"] or 8069)
    log = open(p["log"], "w")
    proc = subprocess.Popen(cmd, cwd=cwd, stdin=open(ENGINE), stdout=log, stderr=subprocess.STDOUT,
                            env=dict(env, OA_UI_CONF=json.dumps(conf)), start_new_session=True)
    t0 = time.time()
    if not quiet:
        print(f"odoo-agent ui: starting Odoo's browser engine on {db}" + (
            f", on YOUR running server (port {port}): what it does is real" if server else ", rolled back") + " ...",
            file=sys.stderr, flush=True)
    while time.time() - t0 < 180:
        if os.path.exists(p["ready"]) and os.path.exists(p["sock"]):
            st = {"pid": proc.pid, "db": db, "port": port, "sock": p["sock"], "log": p["log"], "src": src,
                  "started": time.time(), "boot": round(time.time() - t0, 1), "attached": bool(server),
                  "server_pid": server["pid"] if server else None, "addons": addons, "cwd": os.getcwd(),
                  "portal": bool(portal), "reg": _registry_seq(db)}
            json.dump(st, open(p["state"], "w"))
            return st
        if proc.poll() is not None:
            tail = "\n".join(open(p["log"], errors="ignore").read().splitlines()[-15:])
            # the card's database dropped or never made: one line, not psycopg2's traceback
            if re.search(rf'database "{re.escape(db)}" does not exist', tail):
                sys.exit(f"odoo-agent ui: database {db!r} does not exist (the project card's db, or --db): pass --db "
                         "with a database that has the module installed, or create it first")
            # Odoo's browser test class needs websocket-client: a project's own Odoo Python may lack it (the agent
            # got Odoo's traceback and fell back to curl)
            if "websocket-client module is not installed" in tail:
                # the system Python refuses pip (PEP 668): the advice to pip install into it ended in an agent running
                # --break-system-packages; there the distro package is the way, and it is the user's to install
                system = os.path.realpath(cmd[0]).startswith(("/usr/bin/", "/bin/"))
                how = ("the user installs the system package python3-websocket (sudo apt install python3-websocket); "
                       "ask the user, and never use pip --break-system-packages" if system else
                       f"install it with `{cmd[0]} -m pip install websocket-client`")
                sys.exit(f"odoo-agent ui: Odoo's browser engine needs the Python package websocket-client, which this "
                         f"Odoo's Python lacks: {how}, then run ui again")
            sys.exit(f"odoo-agent ui: the engine stopped while starting (exit {proc.returncode}):\n{tail}")
        time.sleep(0.2)
    _kill(proc.pid)
    sys.exit(f"odoo-agent ui: the engine did not start within 180 s; log {p['log']}")


def _module_dir(path=None):
    """The module folder around path / the working directory, or None."""
    from .cmd_try import checkout_path
    d = os.path.abspath(checkout_path(path) or os.getcwd())
    while d != os.path.dirname(d):
        if os.path.exists(os.path.join(d, "__manifest__.py")):
            return d
        d = os.path.dirname(d)
    return None


def _portal_setup(card=None):
    """`try`'s portal customer setup for the module around the working directory, else the project's only module
    (an agent whose shell runs in the checkout got 'needs the module' on every portal page) (no commit: rolled back)."""
    moddir = _module_dir()
    if not moddir and card and card[0].get("path"):
        mods = project.module_dirs(card[0]["path"])
        moddir = mods[0] if len(mods) == 1 else None
    if not moddir:
        return ""
    from .try_portal import SETUP, fill_script
    return fill_script(SETUP, os.path.basename(moddir)).replace("env.cr.commit()", "env.flush_all()")


def screens_of(moddir):
    """[(name, target)] of a module: its window actions, then its customer pages."""
    from .cmd_screens import actions
    from .try_portal import user_routes
    routes = [r for r in user_routes(moddir) if "/page/" not in r]
    # /my only for a module with customer pages: without portal it is a 404 that says nothing about the module
    return [(name, xid) for name, xid in actions(moddir)] + [(r, r) for r in (["/my"] + routes if routes else [])]


def _user_server(card, db, quiet=False):
    """The user's running server on db, brought up to date first (upgrade / restart as the changes need)."""
    from . import live, server_sync
    server = server_sync.user_server(db)
    head = card[0] if card else {}
    if not server or head.get("live", "").lower() == "no":
        return None                                   # `live: no`: the user's server is never touched
    if live.upgrade_running(db) or "upgrade" not in project.allow_of(head):
        # an upgrade already runs, or the folder does not allow upgrades: work on the server as it is, no restart
        if not quiet:
            print(f"odoo-agent ui: your server on {db} is used as it is (not brought up to date: "
                  + ("an install / upgrade is running" if live.upgrade_running(db) else "allow: has no upgrade") + ")",
                  file=sys.stderr)
        return server
    # Python changed: bringing it up to date means killing the server the user started (their terminal, their own
    # start script) and starting it again in the background. Never for a look at the screens: the engine's own
    # server has the new code
    if any(d.startswith("restart") for d in server_sync.run_sync(card, db, dry=True, quiet=True)["did"]):
        own = "server" in project.allow_of(head)
        if not quiet:
            print(f"odoo-agent ui: your server on {db} still runs the old Python (restart it yourself to see the change "
                  "there); " + ("these screens are looked at on the engine's own server (rolled back)" if own else
                                "it is used as it is (this folder does not allow the engine's own server)"),
                  file=sys.stderr)
        return None if own else server
    return server_sync.run_sync(card, db, quiet=quiet)["server"]


def _kill(pid):
    try:
        os.killpg(pid, signal.SIGTERM)                # the engine and its Chrome share one process group
        for _ in range(50):
            if not alive(pid):
                return
            time.sleep(0.1)
        os.killpg(pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass


def _tree(pid):
    """pid and every process below it (Chrome's zygote, GPU and renderer processes are its children)."""
    kids = {}
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                kids.setdefault(int(open(f"/proc/{d}/stat").read().rsplit(")", 1)[1].split()[1]), []).append(int(d))
            except (OSError, IndexError, ValueError):
                pass
    out, todo = [], [pid]
    while todo:
        p = todo.pop()
        out.append(p)
        todo += kids.get(p, [])
    return out


def _profiles(pids):
    """The --user-data-dir folders of these processes (Chrome's temporary profile, ~1.2 GB of state each)."""
    out = set()
    for p in pids:
        try:
            out |= set(re.findall(r"--user-data-dir=([^\0]+)", open(f"/proc/{p}/cmdline").read()))
        except OSError:
            pass
    return {d for d in out if d.startswith(("/tmp/", tempfile.gettempdir() + "/"))}


def _stop_slot(db, own):
    """Stop the engine of one slot: from its state file, or from its ready file when the state is gone (two starts for
    one database once lost it: `ui stop` said not running while the engine and its Chrome ran on). The whole process
    tree goes, and Chrome's profile folder. -> (stopped, leftovers)"""
    st, p = running(db, own), _paths(db, own)
    pid = st and st.get("pid")
    if not pid:
        try:
            pid = json.load(open(p["ready"])).get("pid")
        except (OSError, ValueError, AttributeError):
            pid = None
    pid = pid if pid and alive(pid) else None
    # ... or by the slot's socket in its environment (OA_UI_CONF), when both files are gone
    pid = pid or next(iter(_engines_with(p["sock"])), None)
    tree = _tree(pid) if pid else []
    profiles = _profiles(tree)
    try:                                              # the profiles the engine recorded (Chrome may be gone already)
        profiles |= {d.strip() for d in open(p["ready"] + ".profile") if d.strip().startswith(("/tmp/", tempfile.gettempdir() + "/"))}
    except OSError:
        pass
    if st:
        try:
            send(st, "stop", {}, timeout=20)
        except (OSError, ValueError):
            pass
        for _ in range(100):
            if not alive(st["pid"]):
                break
            time.sleep(0.1)
    if pid:
        _kill(pid)
        for q in tree:                                # a child outside the engine's process group (an orphaned Chrome)
            with contextlib.suppress(OSError):
                os.kill(q, signal.SIGKILL)
    for d in profiles:
        shutil.rmtree(d, ignore_errors=True)
    for f in (p["state"], p["sock"], p["ready"], p["ready"] + ".profile") + ((p["log"],) if db.startswith("try_") else ()):
        if os.path.exists(f):                         # a throwaway copy's log goes with the copy
            os.remove(f)
    time.sleep(0.2)
    left = [q for q in tree if alive(q) and not _zombie(q)] + [d for d in profiles if os.path.exists(d)]
    return bool(pid), left


def _engines_with(sock):
    """The engine processes whose OA_UI_CONF names this socket."""
    out = []
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                env = open(f"/proc/{d}/environ", "rb").read().decode("utf-8", "replace")
            except OSError:
                continue
            m = re.search(r"(?:^|\0)OA_UI_CONF=([^\0]*)", env)
            with contextlib.suppress(ValueError, AttributeError):
                if m and json.loads(m.group(1)).get("sock") == sock:
                    out.append(int(d))
    return out


def _zombie(pid):
    try:
        return open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0] == "Z"
    except (OSError, IndexError):
        return True


def stop(db, report=None):
    """Stop the engines of db (both slots). report: a list that gets what is left running, if anything."""
    got = False
    for own in (False, True):
        stopped, left = _stop_slot(db, own)
        got |= stopped
        if report is not None:
            report += left
    return got


def send(st, cmd, args, timeout=120):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(st["sock"])
    s.sendall((json.dumps({"cmd": cmd, "args": args}) + "\n").encode())
    data = b""
    while not data.endswith(b"\n"):
        chunk = s.recv(1 << 20)
        if not chunk:
            break
        data += chunk
    s.close()
    return json.loads(data or b'{"ok": false, "error": "the engine closed the connection"}')


def call(card, cmd, args, db=None, login=None, timeout=120):
    st = start(card, db, login)
    try:
        return send(st, cmd, args, timeout)
    except (ConnectionRefusedError, FileNotFoundError):
        stop(st["db"])                                # a stale socket (the engine stopped when idle): start again once
        st = start(card, db, login)
    try:
        return send(st, cmd, args, timeout)
    except OSError as e:
        tail = "\n".join(open(st["log"], errors="ignore").read().splitlines()[-12:])
        stop(st["db"])
        return {"ok": False, "error": f"the engine stopped ({e.__class__.__name__}); its log:\n{tail}"}


def report(res, as_json=False):
    if as_json:
        print(json.dumps(res, indent=1))
        return 0 if res.get("ok") else 1
    if res.get("error"):
        print(f"FAIL  {res['error']}")
        return 1
    verdict = "PASS" if res.get("ok") else "FAIL" if res.get("issues") or res.get("result") == "FAIL" else "WARN"
    head = res.get("result") or verdict
    bits = [res.get("url", ""), f"\"{res['title']}\"" if res.get("title") else "", f"{res['ms']} ms" if res.get("ms", -1) >= 0 else ""]
    print(f"{head}  " + "  ".join(b for b in bits if b) + (f"  [db {res['db']}]" if res.get("db") else ""))
    if res.get("session"):
        print(f"  {res['session']}")
    for k in ("clicked", "filled", "typed", "boxed"):
        if res.get(k):
            print(f"  {k}: {res[k]}")
    for i in res.get("issues", []):
        print(f"  - {i}")
    for d in res.get("db_data", []):                    # the database's own leftovers, not the page under test
        print(f"  already in the database: {d}")
    for n in res.get("notes", []):
        print(f"  note: {n}")
    for c in ([] if res.get("ok") else res.get("console", [])[:15]):     # the console only matters on a failure
        print(f"  console {c[:300]}")
    if res.get("file"):
        print(f"  file: {res['file']}  ({res.get('type', '')}, {res.get('size', 0)} bytes"
              + (f", {res['pages']} page(s)" if res.get("pages") is not None else "") + ")")
    if res.get("section"):
        print(f"  section: {res['section']}")
    if res.get("screenshot"):
        print(f"  screenshot: {res['screenshot']}" + ("" if res.get("issues") else "  (nothing flagged on the page"
                                                        + (": the database leftovers above are not from it)" if res.get("db_data") else ")")))
    if res.get("screenshot_dark"):
        print(f"  dark variant: {res['screenshot_dark']}  ({res.get('dark_how', '')}): look at both")
    if res.get("compare"):
        print(f"  compare: {res['compare']}")
    if "clicks" in res:
        print(f"  explored: {res.get('explored', '')}" if res["clicks"] else
              "  explored: nothing to click in the page's main area (no menu, tab or nav button found)")
        for c in res["clicks"]:
            print(f"    {c}")
        if res.get("not_reached"):
            print(f"  not reached: {', '.join(res['not_reached'][:20])}" + (" ..." if len(res["not_reached"]) > 20 else ""))
    if "value" in res:
        print(json.dumps(res["value"], indent=1) if not isinstance(res["value"], str) else res["value"])
    return 0 if res.get("ok") else 1


def _opt(argv, name, default=None, flag=False):
    if name not in argv:
        return default
    i = argv.index(name)
    if flag:
        del argv[i]
        return True
    val = argv[i + 1] if i + 1 < len(argv) else default
    del argv[i:i + 2]
    return val


# ── save-test: the recorded steps as an Odoo tour and its test ─────────────────
def tour_js(name, steps, major):
    url = next((s["open"] for s in steps if "open" in s), "/odoo")
    out = []
    for s in steps:
        if "click" in s:
            out.append({"trigger": s["click"], "run": "click"})
            if "o_form_button_save" in s["click"]:      # wait until saved: a tour may not end on a dirty form
                out.append({"trigger": ".o_form_button_save:not(:visible)" if major >= 20 else ".o_form_saved"})
        elif "fill" in s:
            box = f".o_field_widget[name='{s['fill']}']"
            if s.get("kind") == "checkbox":
                out.append({"trigger": f"{box} input", "run": "click"})
            elif s.get("kind") == "select":
                out.append({"trigger": f"{box} select", "run": f"select {s['value']}"})
            else:
                out.append({"trigger": f"{box} input, {box} textarea", "run": (f"edit {s['value']}" if major >= 18 else f"text {s['value']}")})
                if s.get("kind") == "many2one":
                    out.append({"trigger": f".o-autocomplete--dropdown-item:contains({json.dumps(s['value'])[1:-1]})", "run": "click"})
        elif "type" in s:                             # ui type: the text, then each key (18+ tours press keys)
            if s["type"]:
                out.append({"trigger": s["into"], "run": (f"edit {s['type']}" if major >= 18 else f"text {s['type']}")})
            for k in [k for k in s.get("keys", "").split(",") if k]:
                out.append({"trigger": s["into"], "run": f"press {k}"} if major >= 18 else
                           f"// Odoo 17 tours cannot press {k}: add this step by hand")
    body = ",\n".join("        " + (st if isinstance(st, str) else json.dumps(st)) for st in out)
    test_flag = "\n    test: true," if major < 18 else ""
    return (f'/** @odoo-module **/\nimport {{ registry }} from "@web/core/registry";\n\n'
            f'registry.category("web_tour.tours").add({json.dumps(name)}, {{{test_flag}\n    url: {json.dumps(url)},\n'
            f'    steps: () => [\n{body},\n    ],\n}});\n'), url


def save_test(moddir, name, steps, major):
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        sys.exit("odoo-agent ui save-test: the name is a python identifier (lower case, digits, _)")
    if not [s for s in steps if "open" not in s]:
        sys.exit("odoo-agent ui save-test: nothing recorded since the last `ui open` (click / fill first)")
    mod = os.path.basename(os.path.abspath(moddir))
    js, url = tour_js(name, steps, major)
    tdir = os.path.join(moddir, "static", "tests", "tours")
    os.makedirs(tdir, exist_ok=True)
    files = [os.path.join(tdir, f"{name}.js"), os.path.join(moddir, "tests", f"test_{name}.py")]
    open(files[0], "w").write(js)
    os.makedirs(os.path.join(moddir, "tests"), exist_ok=True)
    cls = "".join(w.capitalize() for w in name.split("_"))
    open(files[1], "w").write(
        "from odoo.tests import HttpCase, tagged\n\n\n@tagged('post_install', '-at_install')\n"
        f"class Test{cls}(HttpCase):\n\n    def test_{name}(self):\n"
        f"        self.start_tour({url!r}, {name!r}, login='admin')\n")
    init = os.path.join(moddir, "tests", "__init__.py")
    have = open(init).read() if os.path.exists(init) else ""
    if f"test_{name}" not in have:
        open(init, "a").write(("\n" if have and not have.endswith("\n") else "") + f"from . import test_{name}\n")
    man = os.path.join(moddir, "__manifest__.py")
    text = open(man).read()
    entry = f"'{mod}/static/tests/tours/**/*'"
    if entry not in text:
        if "'web.assets_tests'" in text or '"web.assets_tests"' in text:
            text = re.sub(r"(['\"]web\.assets_tests['\"]\s*:\s*\[)", rf"\1\n            {entry},", text, count=1)
        elif re.search(r"['\"]assets['\"]\s*:\s*\{", text):
            text = re.sub(r"(['\"]assets['\"]\s*:\s*\{)", rf"\1\n        'web.assets_tests': [\n            {entry},\n        ],", text, count=1)
        else:
            text = re.sub(r"\}\s*$", f"    'assets': {{\n        'web.assets_tests': [\n            {entry},\n        ],\n    }},\n}}\n", text.rstrip())
        open(man, "w").write(text)
        files.append(man)
    return files


def run(ix, src, card, roots, args):
    if not args:
        raise SystemExit(__doc__)
    argv = list(args)
    as_json = _opt(argv, "--json", flag=True)
    db = _opt(argv, "--db")
    login = _opt(argv, "--as")
    if db == "copy":
        # try / test take "copy" (a new throwaway database per call); the engine stays warm on ONE existing database
        sys.exit("odoo-agent ui: db=copy is not supported: the ui engine opens one existing database and rolls back "
                 "every change it makes. Leave db out (the project card's database) or name an existing database "
                 "where the module is installed. For the module's Hoot JS tests with the module installed: "
                 "odoo-agent test <module dir> --js (MCP: odoo_test js=true), seconds per JS edit after the first call")
    db = None if db == "card" else db               # "card" (the answer try / test take): the card's database
    if not db and not (card and card[0].get("db") not in (None, "", "?")):
        # no --db and no database on the card: the one engine started from this folder (19 of 20 UI runs had every
        # call after `ui start --db X` answered "which database?" until they repeated --db on each)
        here = _engines_here()
        db = here[0] if len(here) == 1 else None
    global ADDONS, OWN
    ADDONS = _opt(argv, "--addons") or ""
    OWN = bool(_opt(argv, "--own", flag=True))
    sub, rest = argv[0], argv[1:]
    dbname = db or (card[0].get("db") if card else None)
    if sub == "status":
        st = running(dbname or "") if dbname else None
        print(f"ui engine on {st['db']}: pid {st['pid']}, "
              + (f"on YOUR running server (pid {st.get('server_pid')}, port {st['port']}): changes are real, "
                 if st.get("attached") else f"own server on port {st['port']}: changes are rolled back, ")
              + f"up {int(time.time() - st['started'])} s "
              f"(started in {st['boot']} s); log {st['log']}" if st else "ui engine: not running (any ui command starts it)")
        return 0
    if sub == "stop":
        left = []
        if not dbname:                                # no card, no --db: the engines started from this folder
            mine = _engines_here()
            for d in mine:
                stop(d, left)
            print(f"ui engine stopped on {', '.join(mine)}; every change it made is rolled back" if mine
                  else "ui engine: not running")
        else:
            st = running(dbname, False)
            # no --db: also the engines this folder started on another database (ui open --db x --own), state
            # file or not (an engine shell on another database outlived a stop of the card's database)
            others = [] if db else [d for d in _engines_here() if d != dbname]
            for d in others:
                stop(d, left)
            orphans = [] if db else _orphans_here()
            if stop(dbname, left) or others or orphans:
                print("ui engine stopped; it worked on your running server, so its changes stay (your server keeps "
                      "running)" if st and st.get("attached") else "ui engine stopped; every change it made is rolled back"
                      + (f" (also on {', '.join(others)})" if others else ""))
            else:
                print("ui engine: not running")
            left += [q for q in orphans if alive(q) and not _zombie(q)]
        # a stop that said "stopped" while its Chrome ran on (1.2 GB each) is checked, not assumed
        print(f"still running after the stop: {', '.join(map(str, left))}" if left else
              "checked: no engine process, browser or browser profile of it is left")
        return 0
    if sub == "start":
        st = start(card, db, login)
        print(f"ui engine on {st['db']}: ready (pid {st['pid']}, started in {st.get('boot', 0)} s)")
        return 0
    size, out, full = _opt(rest, "--size"), _opt(rest, "--out"), _opt(rest, "--full", flag=True)
    box = _opt(rest, "--box")                         # shot: a red box around that text / selector
    if size and size not in SIZES and not re.fullmatch(r"\d{3,4}x\d{3,4}", size.lower()):
        # 'WxH' copied from the help ended in "invalid literal for int() with base 10: 'w'"
        sys.exit(f"odoo-agent ui: --size {size!r}: use {', '.join(SIZES)} or a width x height in pixels, e.g. 1280x800")
    url = _opt(rest, "--url")
    no_explore, ref = _opt(rest, "--no-explore", flag=True), _opt(rest, "--ref")
    if ref and not os.path.isfile(ref):
        sys.exit(f"odoo-agent ui: --ref {ref}: no such image file")
    # 'model id' given as one quoted argument ("sale.order 36") is the same as two
    if rest and re.fullmatch(r"[a-z_][\w.]*\s+\d+", rest[0].strip()):
        rest[:1] = rest[0].split()
    rid = rest[1] if sub in ("open", "check", "shot") and len(rest) > 1 and rest[1].isdigit() else None
    if sub in ("open", "check") and not rest:
        sys.exit(f"usage: odoo-agent ui {sub} <target>")
    if sub in ("open", "check", "shot", "click", "fill", "type", "save", "eval", "pick", "errors", "crawl", "map") and dbname:
        older = engine_older_note(dbname)
        if older:
            print(older, flush=True)
    if sub in ("open", "check", "shot", "crawl", "map") and dbname and not OWN:
        try:
            note = stale_note(card, dbname)
        except Exception:  # noqa: BLE001  (a hint never breaks the command)
            note = ""
        if note and sub == "crawl":
            # every screen of an out-of-date database is the old module (a portal page even answered 500 with the
            # new code on the old tables): upgrade it there first, then crawl (screens does both)
            moddir = _module_dir(rest[0] if rest else None)
            if moddir:
                print(f"{dbname} is older than your code: upgrading the module there, then checking every screen "
                      "(odoo-agent screens)", flush=True)
                from . import cmd_screens
                return cmd_screens.run([moddir])
        if note:
            print(note)
    if sub == "map":
        moddir = _module_dir(rest[0] if rest else None) or sys.exit("odoo-agent ui map: not inside a module")
        for name, target in screens_of(moddir):
            print(f"  {target:<60} {name}")
        return 0
    if sub == "crawl":
        moddir = _module_dir(rest[0] if rest else None) or sys.exit("odoo-agent ui crawl: not inside a module")
        bad = 0
        for name, target in screens_of(moddir):
            if "<" in target:
                continue                                  # a route with a parameter: opened from its list
            res = call(card, "check", {"target": target, "login": "portal" if target.startswith("/my") else login}, db=db)
            if "allow: testdata" in (res.get("error") or ""):
                print(f"SKIP  {name}  ({target}): a portal customer would be created in your real database; tick "
                      "'Make test customers and records' in the panel (allow: testdata) to check it here")
                continue
            bad += not res.get("ok")
            print(f"{'PASS' if res.get('ok') else 'FAIL'}  {name}  ({target})" + "".join(f"\n    - {i}" for i in res.get("issues", [])[:5])
                  + (f"\n    - {res['error'][:300]}" if res.get("error") else "") + (f"\n    screenshot: {res['screenshot']}" if res.get("screenshot") else ""))
            if res.get("ok") and not target.startswith("/"):
                row = call(card, "click", {"target": ".o_data_row, .o_kanban_record"}, db=db)
                if row.get("ok") or row.get("issues"):
                    print(f"  {'PASS' if row.get('ok') else 'FAIL'}  first record" + "".join(f"\n    - {i}" for i in row.get("issues", [])[:5]))
                    bad += not row.get("ok")
        return 1 if bad else 0
    if sub == "reload":
        src, dbn, py, addons = setup(card, db)
        # a module name or its folder (the MCP tool passes module_dir; a path made the upgrade look for module './x')
        mod = os.path.basename(os.path.normpath(rest[0])) if rest else os.path.basename(_module_dir() or "") \
            or sys.exit("usage: odoo-agent ui reload <module or module folder>")
        stop(dbn)
        r = subprocess.run([py, os.path.join(src, "odoo-bin"), "-d", dbn, f"--addons-path={addons}", "-u", mod,
                            "--stop-after-init", "--no-http", "--log-level=warn"], cwd=src, capture_output=True, text=True)
        from .server_sync import upgrade_errors
        errs = upgrade_errors(r.stdout + r.stderr, mod)
        print(f"{'upgraded' if r.returncode == 0 and not errs else 'upgrade FAILED'}: {mod} on {dbn}"
              + "".join(f"\n  {e[:300]}" for e in errs[:8]) + "\n  the engine starts again on the next ui command")
        return 1 if r.returncode or errs else 0
    if sub == "save-test":
        if len(rest) < 2:
            sys.exit("usage: odoo-agent ui save-test <module dir> <name> [--no-run]")
        no_run = "--no-run" in rest
        rest = [r for r in rest if r != "--no-run"]
        st = running(dbname or "")
        if not st:
            sys.exit("odoo-agent ui save-test: no engine running: do `ui open`, `ui click`, `ui fill` first")
        steps = send(st, "steps", {})["steps"]
        files = save_test(rest[0], rest[1], steps, project.major(st["src"]))
        print("wrote:\n  " + "\n  ".join(files))
        if no_run:
            return 0
        from . import cmd_test
        return cmd_test.run([rest[0], "--browser", "always"])
    plan = {
        "open": ("open", lambda: {"target": rest[0], "record": rid, "login": login, "size": size}),
        "check": ("check", lambda: {"target": rest[0], "record": rid, "out": out, "size": size, "login": login,
                                    "explore": not no_explore}),
        "shot": ("shot", lambda: {"target": rest[0] if rest else None, "record": rid, "out": out, "full": full,
                                  "size": size, "login": login, "dark": True, "box": box}),
        "click": ("click", lambda: {"target": " ".join(rest)}),
        "fill": ("fill", lambda: {"field": rest[0], "value": " ".join(rest[1:])}),
        "type": ("type", lambda: {"keys": _opt(rest, "--keys") or "", "text": " ".join(rest)}),
        "save": ("save", dict), "errors": ("errors", dict), "steps": ("steps", dict),
        "eval": ("eval", lambda: {"js": " ".join(rest)}),
        "pick": ("pick", lambda: {"target": " ".join(rest), "source": __import__("odoo_agent.cmd_picker", fromlist=["x"]).source()}),
        "tour": ("tour", lambda: {"name": rest[0], "url": url}),
        "hoot": ("hoot", lambda: {"module": rest[0]}),
        "download": ("download", lambda: {"target": rest[0], "record": _opt(rest, "--record"), "out": out, "login": login}),
    }
    if sub not in plan:
        raise SystemExit(__doc__)
    # a subcommand that needs a target / name and got none: its usage, not an IndexError
    if not rest and sub in ("open", "check", "fill", "tour", "hoot", "download", "click", "eval", "pick"):
        line = next((ln.strip() for ln in __doc__.split("\n") if re.search(rf"\bui {sub}\b", ln)), "")
        raise SystemExit(f"odoo-agent ui {sub}: missing its {'name' if sub in ('tour', 'hoot') else 'target'}" + (f"\n  {line}" if line else ""))
    cmd, build = plan[sub]
    find, height = (_opt(rest, "--find"), _opt(rest, "--height")) if sub == "download" else (None, None)
    res = call(card, cmd, build(), db=db, login=login, timeout=900 if sub in ("tour", "hoot") else 120)
    if find and res.get("file", "").endswith(".pdf"):
        png, where = pdf_section(res["file"], find, float(height) if height else None, out)
        if png:
            res["section"] = f"{png}  (page {where}, from {find!r})"
        else:
            res.setdefault("issues", []).append(f"--find: {where}")
            res["ok"] = False
    if ref and res.get("screenshot"):
        res.update(compare_ref(res["screenshot"], ref))
    if sub == "hoot" and not as_json and not res.get("error"):
        # the failed assertions and the error each test threw, as `test` reports them (not the first console lines)
        from . import cmd_test
        probs, notes = cmd_test.hoot_report(res, rest[0])
        print(notes[0] + "".join(f"\n  - {p}" for p in probs) + "".join(f"\n  note: {n}" for n in notes[1:]))
        return 0 if res.get("ok") else 1
    if sub == "pick" and res.get("pack") and not as_json:
        # the pack the user's Odoo Lens click would give, resolved like `odoo-agent pick` (source, xpath, CSS)
        from . import cmd_pick
        from .index import Index
        src_, roots_ = project.resolve_roots(None, card)
        cmd_pick.run(Index(src_, roots_), ["-", "--full"] if full else ["-"], text=res["pack"])
        return 0
    if sub == "steps" and not as_json:
        for s in res.get("steps", []):
            print("  " + json.dumps(s))
        return 0
    rc = report(res, as_json)
    note = bus_note(sub, rest, running(dbname or db or "") if (dbname or db) else None, dbname or db or "")
    if note and not as_json:
        print(note)
    return rc


def bus_note(sub, rest, st, db=""):
    """The engine's own server runs with no websocket (--gevent-port=0): bus notifications never reach its page. A run
    spent 12 turns proving a live update there ('worker DISCONNECTED'); 4 of 4 bus tasks lost 1 to 2 minutes before the
    note came (it was said only on an eval that read the bus). Said once per engine when the module uses the bus."""
    if st and st.get("attached"):
        return ""
    asked = sub == "eval" and re.search(r"\bbus\b|bus_service|busService|subscribe\(", " ".join(rest))
    here = _module_dir() if st and not st.get("bus_said") else None
    uses = here and any(re.search(r"_sendone|_sendmany|bus_service|busService|bus\.bus|\.subscribe\(",
                                  open(os.path.join(r, f), encoding="utf-8", errors="ignore").read())
                        for r, ds, fs in os.walk(here) for f in fs if f.endswith((".py", ".js")))
    if not (asked or uses):
        return ""
    if uses and db:
        try:
            st["bus_said"] = True
            json.dump(st, open(_paths(db)["state"], "w"))
        except (OSError, TypeError):
            pass
    return ("note: this engine's server has no websocket, so bus notifications (bus.bus _sendone, subscribe) never "
            "arrive in its page, and it runs in one transaction that is rolled back: psql or another connection does not "
            "see its writes (read them with ui eval). Prove a live update server-side (the notification queued on the "
            "record's change) and say the cross-browser part is for the user's running server")


# ── the database is older than the module's code: without a server of the user's (sync brings that one up to date) the
# engine showed the screen as it was before the change, and said PASS (seen: an agent "checked" a new list column
# that was not there). The project database is not upgraded behind the user's back: say it, name the ways to see it ──

def stale_note(card, db):
    from . import live, server_sync
    if server_sync.user_server(db):
        return ""
    path = (card[0].get("path") if card else "") or ""
    mods = {os.path.basename(m): m for m in (project.module_dirs(path) if path else [])}
    here = _module_dir()
    if here:
        mods[os.path.basename(here)] = here
    if not mods:
        return ""
    names = ",".join("'%s'" % n.replace("'", "") for n in mods)
    rows = live.psql(db, f"select name, extract(epoch from write_date) from ir_module_module "
                         f"where state = 'installed' and name in ({names})")
    stale = []
    for line in (rows or "").splitlines():
        name, _, at = line.partition("|")
        d = mods.get(name.strip())
        newest = max((os.stat(os.path.join(r, f)).st_mtime for r, dirs, files in os.walk(d)
                      if not dirs.__setitem__(slice(None), [x for x in dirs if not x.startswith(".") and x != "__pycache__"])
                      for f in files if not f.endswith(".pyc")), default=0) if d else 0
        try:
            if newest > float(at) + 1:
                stale.append(name.strip())
        except ValueError:
            pass
    if not stale:
        return ""
    mod = ",".join(stale)
    return (f"NOTE: {', '.join(stale)} changed after its last install / upgrade on {db}: this screen is the module as it "
            f"WAS, without your change (a new field or view line is not on it). To see your change: odoo_ui do=screens "
            f"(shell: odoo-agent screens <module dir>; upgrades {mod} on {db}, then every screen in a real browser, "
            "about 1 min). A server the user runs on it needs a restart after a Python change")


def _orphans_here():
    """Kill the engine processes started from this folder that no state file names any more (their Chrome tree and
    profiles too). -> the pids found."""
    found = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            env = open(f"/proc/{d}/environ", "rb").read().decode("utf-8", "replace")
        except OSError:
            continue
        m = re.search(r"(?:^|\0)OA_UI_CONF=([^\0]*)", env)
        with contextlib.suppress(ValueError, AttributeError):
            if m and json.loads(m.group(1)).get("cwd") == os.getcwd() and int(d) != os.getpid():
                found.append(int(d))
    for pid in found:
        tree = _tree(pid)
        profiles = _profiles(tree)
        _kill(pid)
        for q in tree:
            with contextlib.suppress(OSError):
                os.kill(q, signal.SIGKILL)
        for p in profiles:
            shutil.rmtree(p, ignore_errors=True)
    return found


def pdf_section(pdf, text, height=None, out=None):
    """A PNG of the part of the PDF that starts at `text` (`ui download --find "Remaining Products"`): the page that
    holds it, from just above it, `height` points down (default 320, to the page's end at most), full width.
    -> (png, page) or (None, why). pdftotext / pdftoppm (poppler) do the reading and the rendering."""
    import html as _html
    if not (shutil.which("pdftotext") and shutil.which("pdftoppm")):
        return None, "pdftotext / pdftoppm (poppler-utils) are not installed"
    r = subprocess.run(["pdftotext", "-bbox", pdf, "-"], capture_output=True, text=True)
    want = [w.lower() for w in text.split()]
    for n, page in enumerate(re.findall(r"<page\b(.*?)</page>", r.stdout, re.S), 1):
        ph = float(re.search(r'height="([\d.]+)"', page).group(1))
        pw = float(re.search(r'width="([\d.]+)"', page).group(1))
        words = [(float(a), float(b), _html.unescape(t).lower()) for a, b, t in
                 re.findall(r'<word xMin="[\d.]+" yMin="([\d.]+)" xMax="[\d.]+" yMax="([\d.]+)">([^<]*)</word>', page)]
        for i in range(len(words) - len(want) + 1):
            if all(want[k] in words[i + k][2] if k == len(want) - 1 else words[i + k][2] == want[k]
                   for k in range(len(want))):
                top = max(words[i][0] - 8, 0)
                bottom = min(top + (height or 320), ph)
                dpi = 120
                base = os.path.splitext(out or pdf)[0] + f"-p{n}-find"
                subprocess.run(["pdftoppm", "-f", str(n), "-l", str(n), "-r", str(dpi), "-x", "0",
                                "-y", str(int(top * dpi / 72)), "-W", str(int(pw * dpi / 72)),
                                "-H", str(int((bottom - top) * dpi / 72)), "-png", "-singlefile", pdf, base],
                               capture_output=True)
                return (base + ".png", n) if os.path.exists(base + ".png") else (None, "pdftoppm made no image")
    return None, f"{text!r} is not in the PDF's text (a scanned image, or other words)"


def _engines_here():
    """The databases of the running engines started from this folder."""
    return [st["db"] for st in map(_state_of, sorted(os.listdir(STATE_DIR)) if os.path.isdir(STATE_DIR) else [])
            if st and st.get("cwd") == os.getcwd()]


def engine_older_note(db):
    """A note when the warm engine started before the module's last edit: it serves the Python code and assets it
    loaded (12 of 20 UI runs checked an old module for 1 to 3 minutes; twice a correct fix looked broken)."""
    st = running(db)
    here = _module_dir()
    if not st or not here or st.get("attached"):
        return ""
    newest, name = 0, ""
    for root, dirs, files in os.walk(here):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "__pycache__"]
        for f in files:
            if not f.endswith((".pyc", ".png", ".jpg", ".svg")):
                t = os.stat(os.path.join(root, f)).st_mtime
                if t > newest:
                    newest, name = t, os.path.relpath(os.path.join(root, f), here)
    if newest <= st.get("started", 0) + 1:
        return ""
    return (f"NOTE: the ui engine started {time.strftime('%H:%M:%S', time.localtime(st['started']))}, before your edit "
            f"of {name} ({time.strftime('%H:%M:%S', time.localtime(newest))}): it still serves the code and assets it "
            f"loaded. Run `odoo-agent ui reload {os.path.basename(here)}` (MCP: odoo_ui do=reload module_dir=...) "
            "to upgrade the module and start the engine again")


# ── --ref: the screenshot beside the user's reference image, one picture. The user's screens did not match the PNG
# references he gave, and the agent never looked at its screen and the reference together ──
COMPARE_TELL = ("open it and compare your screen with the reference (layout, colours, spacing, icons, texts) before "
                "you say done: name each difference you see and fix it, or say why it stays")


def compare_ref(mine, ref, out=None):
    """{compare: the picture and what to do}: yours left, the reference right, at the same height, labelled. Pillow
    when installed, else ffmpeg, else it says it cannot."""
    out = out or re.sub(r"(\.png)?$", "-vs-ref.png", mine, count=1)
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        Image = None
    if Image is not None:
        a, b = Image.open(mine).convert("RGB"), Image.open(ref).convert("RGB")
        b = b.resize((max(1, round(b.width * a.height / b.height)), a.height))
        img = Image.new("RGB", (a.width + 16 + b.width, a.height + 40), "white")
        img.paste(a, (0, 40))
        img.paste(b, (a.width + 16, 40))
        try:
            font = ImageFont.load_default(size=26)
        except TypeError:                              # Pillow before 10.1: one small bitmap font
            font = ImageFont.load_default()
        draw = ImageDraw.Draw(img)
        draw.text((8, 6), "yours", fill="black", font=font)
        draw.text((a.width + 24, 6), "reference", fill="black", font=font)
        img.save(out)
        return {"compare": f"{out} (left: yours, right: reference, same height): {COMPARE_TELL}"}
    import shutil
    import struct
    if shutil.which("ffmpeg"):
        h = struct.unpack(">II", open(mine, "rb").read(24)[16:24])[1]       # the PNG header's height
        label = ",drawtext=text={}:x=8:y=8:fontsize=26:fontcolor=black"
        for text in (label, ""):                       # an ffmpeg without drawtext (no freetype): no labels
            filt = (f"[1:v]scale=-2:{h}[r];[0:v]pad=iw+16:ih+40:0:40:white{text.format('yours')}[a];"
                    f"[r]pad=iw:ih+40:0:40:white{text.format('reference')}[b];[a][b]hstack=inputs=2")
            r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", mine, "-i", ref, "-filter_complex", filt,
                                "-frames:v", "1", out], capture_output=True, text=True)
            if r.returncode == 0:
                return {"compare": f"{out} (left: yours, right: reference, same height" + ("" if text else ", no labels")
                        + f"): {COMPARE_TELL}"}
    return {"compare": f"cannot put the two side by side here (neither Pillow nor ffmpeg works): open {mine} and {ref} "
                       "and compare them yourself before you say done"}
