"""`try`: install the module you are writing on the project's database (the card's db), then use it like its user would.

  odoo-agent try [module_dir] [--budget seconds]     (default: the module around the current folder, 300 s)
    install (or upgrade), open every view of the module through the ORM, render its reports, click every
    type="object" button, run every cron, call every public route, then upgrade once more.
    Each crash is reported with the file:line in YOUR module where it broke.

Database: the card's db, the one the user chose or created (odoo-agent init / the panel); every run uses it directly.
Only $ODOO_AGENT_TEST_DB (set by whoever runs the tool: a test harness, CI) picks another: a name, `card` or `copy` (a
throwaway copy try_<pid>_<id>, dropped with its filestore at the end, also on errors, timeouts and Ctrl-C).
The copy's template (that harness only): card key try_template, else $ODOO_AGENT_TRY_TEMPLATE, else scratch<major>.
Without $ODOO_AGENT_TEST_DB there is no copy and no fallback: no card db, no run. Ports 8090-8099 only.
"""
import ast
import contextlib
import fcntl
import io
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
import uuid

from . import live, project
from .cmd_error import FRAME, unit_at

FILESTORE = os.path.expanduser("~/.local/share/Odoo/filestore")
# $ODOO_AGENT_PORTS=8130-8139 moves a run off the default range (parallel test sessions)
_LO, _HI = (os.environ.get("ODOO_AGENT_PORTS") or "8090-8099").split("-")
PORTS = range(int(_LO), int(_HI) + 1)
EXC = re.compile(r"^(?:[\w.]+\.)?\w*(?:Error|Exception|Warning|Exit)\b.*", re.M)
RECORD = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d+ \d+ (\w+) \S+ (\S+): ", re.M)


def _calls_outside(moddir):
    for root, _d, files in os.walk(moddir or ""):
        if "/tests" in root.replace(os.sep, "/"):
            continue
        for f in files:
            if f.endswith(".py") and re.search(r"\brequests\.(?:get|post|put|patch|delete|request|Session)\b|urlopen\(|"
                                               r"\bhttpx\.|http\.client", open(os.path.join(root, f), encoding="utf-8",
                                                                             errors="ignore").read()):
                return True
    return False


# ── where it broke ────────────────────────────────────────────────────────────

def explain(text, moddir):
    """Traceback / log text -> 'Exception: message  at module/file.py:12 (model.method)'. The location is the
    last frame inside the module (else the last frame), or the XML file:line of a ParseError."""
    excs = EXC.findall(text)
    plain = [e for e in excs if "ParseError" not in e and "while evaluating" not in e] or [e for e in excs if "ParseError" not in e]
    msg = plain[-1] if plain else excs[-1] if excs else (text.strip().splitlines() or ["?"])[-1]
    if not plain and "while parsing" in msg:            # a view error: the cause is the line after
        after = text.split(msg, 1)[1].strip().splitlines()
        msg = after[0] if after else msg
    if msg.rstrip().endswith(":") and msg in text:      # the reason is on the next lines (else it reads as empty)
        after = text.split(msg, 1)[1]
        why = re.search(r"\n\n([^\n]+)\n+\s*View error context", after) if "validating view" in msg else None
        nxt = why.group(1) if why else next((ln.strip() for ln in after.splitlines() if ln.strip()), "")
        msg = f"{msg.rstrip()} {nxt}" if nxt else msg
    base = os.path.dirname(moddir)
    frames = [(p, int(n), f) for p, n, f in FRAME.findall(text) if p != "<string>"]   # <string>: try's own script
    mine = [fr for fr in frames if fr[0].startswith(moddir + os.sep)]
    xml = re.search(r"while parsing (\S+?):(\d+)", text)
    if xml and xml.group(1).startswith(moddir + os.sep):
        at = f"{os.path.relpath(xml.group(1), base)}:{xml.group(2)}"
    elif mine:
        path, line, func = mine[-1]
        try:
            u = unit_at(path, line)
        except (OSError, SyntaxError, ValueError):
            u = None
        at = f"{os.path.relpath(path, base)}:{line} ({u['name'] if u else func})"
    elif "FileNotFoundError" in text and moddir and re.search(re.escape(os.path.basename(moddir)) + r"[/\\]", msg):
        # the install loading a manifest entry that has no file: no frame is the module's, the manifest is the cause
        at = f"{os.path.basename(moddir)}/__manifest__.py (a 'data' / 'demo' line names a file the module does not have)"
    elif frames:
        path, line, func = frames[-1]
        at = f"{path}:{line} ({func}, not in your module: look at what your code passed it)"
    else:
        at = ""
    return f"{msg.strip()[:300]}" + (f"  at {at}" if at else "")


def records(log):
    """odoo log -> [(level, logger, text)] (a record runs until the next timestamped line)."""
    heads = list(RECORD.finditer(log))
    return [(m.group(1), m.group(2), log[m.start():heads[i + 1].start() if i + 1 < len(heads) else len(log)])
            for i, m in enumerate(heads)]


def own_errors(recs, mod):
    """ERROR / CRITICAL texts of these records, without the template's own missing modules (another project's modules
    installed in scratchNN but not on this addons path: Odoo logs them as an ERROR, the install itself is fine)."""
    return [t for lvl, _lg, t in recs if lvl in ("ERROR", "CRITICAL")
            and not (("Some modules are not loaded" in t or "Some modules have inconsistent states" in t)
                     and f"'{mod}'" not in t)]


def log_problems(log, moddir):
    """ERROR / CRITICAL records (tracebacks first) and warnings that name the module -> short findings."""
    mod = os.path.basename(moddir)
    recs = records(log)
    bad = own_errors(recs, mod)
    out = [explain(t, moddir) for t in bad if "Traceback" in t or "while parsing" in t]
    out = out or [t.split(": ", 1)[-1].strip()[:300] for t in bad]
    BLOCKS.update(zip(out, [t for t in bad if "Traceback" in t or "while parsing" in t] or bad))   # shown inline by say
    out += ["warning: " + t.split(": ", 1)[-1].strip()[:250] for lvl, lg, t in recs
            if lvl == "WARNING" and (f"odoo.addons.{mod}" in lg or f"{os.sep}{mod}{os.sep}" in t or f" {mod}:" in t)]
    return list(dict.fromkeys(out))


# ── the throwaway database ────────────────────────────────────────────────────

def checkout_path(arg):
    if arg and not os.path.isabs(arg) and not os.path.exists(arg):
        # a path written relative to the Odoo checkout (.uibench/x/m, addons/sale) from another folder: seen through
        # Antigravity's bridge, where the command runs in the run folder
        src = project.find_source(os.getcwd())
        if src and os.path.exists(os.path.join(src, arg)):
            return os.path.join(src, arg)
    return arg


def module_dir(arg):
    arg = checkout_path(arg)
    d = os.path.abspath(arg or os.getcwd())
    while d != "/" and not os.path.isfile(os.path.join(d, "__manifest__.py")):
        d = os.path.dirname(d)
    if d == "/" and not arg:
        # an addons folder (the run's working folder): the module in it being built, else the only / newest one
        from .verify_module import is_new_module
        def ls(d):
            try:
                return sorted(x for x in os.listdir(d) if not x.startswith(".") and os.path.isdir(os.path.join(d, x)))
            except OSError:
                return []
        here = os.getcwd()
        found = [os.path.join(r, x) for r in [here] + [os.path.join(here, y) for y in ls(here)]
                 for x in ls(r) if os.path.isfile(os.path.join(r, x, "__manifest__.py"))]
        new = [m for m in found if is_new_module(m)] or found
        if new:
            d = max(new, key=lambda m: max(os.path.getmtime(os.path.join(r, f)) for r, _ds, fs in os.walk(m) for f in fs))
            print(f"odoo-agent: module {d}" + (f" (newest of {len(new)}; pass the folder for another)" if len(new) > 1 else ""))
            return d
    if d == "/" and (not arg or os.path.realpath(arg) == os.path.realpath(os.getcwd())):
        # `screens .` from the checkout (Antigravity's shell starts there): the project's module, when it has one
        card = project.find_card(os.getcwd())
        mods = project.module_dirs(card[0]["path"]) if card and card[0].get("path") else []
        if len(mods) == 1:
            print(f"odoo-agent: module {mods[0]} (the project's module; pass the folder for another)")
            return mods[0]
    if d == "/":
        sys.exit("odoo-agent: no __manifest__.py in this folder, above or below it: pass the module folder")
    return d


def addons_path(card, moddir):
    """The module's own folder first (the copy being written wins over any other copy), then the project roots."""
    _src, roots = project.resolve_roots(None, card, cwd=moddir)
    out = [os.path.dirname(moddir)]
    for r in roots:
        r = os.path.dirname(r) if os.path.isfile(os.path.join(r, "__manifest__.py")) else r
        if r not in out and project.module_dirs(r):
            out.append(r)
    return ",".join(out)


def python(card):
    for p in ((card[0] if card else {}).get("python"), os.environ.get("ODOO_PYTHON"), sys.executable,
              os.path.expanduser("~/python3_venv/bin/python")):
        if p and live.check_python(p)[0]:
            return p
    sys.exit("odoo-agent: no python with Odoo's dependencies (set python: in the project card, or $ODOO_PYTHON)")


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def strays(tokens):
    """Processes left by our runs: our temp dir / db name in their arguments or environment (every odoo-bin we start
    gets TMPDIR=<our temp dir>, and so does the Chrome a tour test spawns). Never our own process or its parent."""
    out, me = [], {os.getpid(), os.getppid()}
    for d in os.listdir("/proc"):
        if not d.isdigit() or int(d) in me:
            continue
        try:
            seen = open(f"/proc/{d}/cmdline", "rb").read() + b"\0" + open(f"/proc/{d}/environ", "rb").read()
        except OSError:
            continue
        if any(t and t.encode() in seen for t in tokens):
            out.append(int(d))
    return out


def kill(pids):
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def drop(db):
    kill(strays([f"-d\0{db}\0"]))
    subprocess.run(["dropdb", "--if-exists", "--force", db], capture_output=True, timeout=120)
    shutil.rmtree(os.path.join(FILESTORE, db), ignore_errors=True)


# the tool's own copies only (Sandbox names them try_<pid>_<6 hex>): a user database such as try_2024_backup never matches
OWN_COPY = re.compile(r"try_(\d{1,7})_[0-9a-f]{6}$")


def sweep():
    """try_<pid>_* copies of a run that died without cleaning up (SIGKILL): drop them now."""
    r = subprocess.run(["psql", "-d", "postgres", "-tAc", "select datname from pg_database where datname like 'try\\_%'"],
                       capture_output=True, text=True)
    for db in r.stdout.split():
        m = OWN_COPY.match(db)
        if m and not alive(int(m.group(1))):
            drop(db)


def free_port():
    # ponytail: check-then-bind race with a parallel run; fine at a few runs at a time
    for p in PORTS:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    sys.exit(f"odoo-agent: no free port in {PORTS.start}-{PORTS.stop - 1}")


class Sandbox:
    """One throwaway copy of the template + a temp dir, torn down on every exit path (finally + SIGTERM/INT/HUP)."""

    def __init__(self, moddir, budget, tool, on_card=False):
        copy_of, on_card = (str(on_card), False) if isinstance(on_card, CopyOf) else (None, on_card)
        self.tool, self.moddir, self.mod, self.on_card = tool, moddir, os.path.basename(moddir), on_card
        self.start, self.deadline = time.time(), time.time() + budget
        self.src = project.find_source(moddir) or project.find_source(os.getcwd())
        if not self.src:
            sys.exit(f"odoo-agent {tool}: {moddir} is not inside an Odoo checkout (no odoo-bin above it)")
        self.card = project.find_card(moddir) or project.find_card(os.getcwd())
        head = self.card[0] if self.card else {}
        self.template = copy_of or template(self.card, self.src)
        self.copy_of = bool(copy_of)                  # a project's database: its server may be attached (dump_copy)
        # ONE database per project (the user's rule): a throwaway copy is for the benchmarks and the test suite only
        # (ODOO_AGENT_TEST_DB). A second try on the code from before the session ran on a copy of the project's
        # database and told the agent "there is no scratch20 database here, so this runs on a throwaway copy"
        if not on_card and not os.environ.get("ODOO_AGENT_TEST_DB"):
            sys.exit(f"odoo-agent {tool}: runs only on the project's database (the card's db: line), never on a copy")
        self.paths, self.py = addons_path(self.card, moddir), python(self.card)
        self.db, self.tmp, self.old = f"{os.environ.get('ODOO_AGENT_TRY_PREFIX') or 'try'}_{os.getpid()}_{uuid.uuid4().hex[:6]}", None, {}
        # the project's own database runs everything (crons, routes: the user's choice); the lock and the card's login
        # (a real database's admin is not 'admin') still apply there
        self.own_db = on_card is True
        self.lock = head.get("lock") if self.own_db else None
        self.where = f"on a copy of {self.template}"
        if isinstance(on_card, str):                  # an existing database the user named: reused, never dropped
            # said as the database to use (the old "(kept: ...)" read as a warning: one build refused to run try on it,
            # another warned the user about it)
            self.db, self.where = on_card, f"in {on_card} (this run's database: use it for every test and try; " \
                "only the module's install stays, try's test records are rolled back)"
        elif on_card:                                 # the project's own DB: nothing is created or dropped
            _h, self.db = live.guard(self.card, tool)
            self.where = f"on your project DB {self.db}"
            busy = [x for x in live.servers() if x["db"] == self.db and x["mode"] in ("test", "one-shot")]
            if busy:
                sys.exit(f"odoo-agent {tool}: a {busy[0]['mode']} run is using {self.db} (pid {busy[0]['pid']}); "
                         "wait for it to finish, then call again")
            if self.lock:
                with open(self.lock, "a") as lk:
                    try:
                        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError:
                        sys.exit(f"odoo-agent {tool}: the card's lock {self.lock} is held (a server or upgrade on "
                                 f"{self.db}); stop it, then call again")

    def left(self):
        return self.deadline - time.time()

    def __enter__(self):
        try:
            return self._enter()
        except BaseException:                         # a signal / failure while copying: still clean up
            self.__exit__()
            raise

    def _enter(self):
        def bye(signum, _frame):
            raise SystemExit(f"odoo-agent {self.tool}: stopped by signal {signum} (the copy was dropped)")
        for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            try:
                self.old[s] = signal.signal(s, bye)
            except ValueError:                        # not the main thread: finally still cleans up
                pass
        self.tmp = tempfile.mkdtemp(prefix=f"odoo-agent-{self.db}-")
        self.setup_s = 0
        self.stop_own_ui()
        if self.on_card:
            return self
        _t0 = time.time()
        sweep()
        # /tmp, not gettempdir(): the template is shared by every session and the test suite (tests set their own TMPDIR)
        copy_of = getattr(self, "copy_of", False)
        with open(f"/tmp/odoo-agent-try-{self.template}.lock", "w") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)            # one copy of the template at a time
            for _ in range(15):
                r = subprocess.run(["createdb", "-T", self.template, self.db], capture_output=True, text=True)
                if r.returncode == 0:              # attachments (asset bundles!) live in the filestore: hard links,
                    if os.path.isdir(os.path.join(FILESTORE, self.template)):   # instant; Odoo never edits one in place
                        subprocess.run(["cp", "-al", os.path.join(FILESTORE, self.template), os.path.join(FILESTORE, self.db)])
                    self.leftovers = self.clear_leftovers()
                    self.broken = broken_others(self, park=True)
                    self.setup_s = time.time() - _t0
                    return self
                if "being accessed by other users" not in r.stderr:
                    break
                if copy_of:
                    # the project's DB has its server attached (createdb -T needs no one connected): dump and restore
                    if dump_copy(self.template, self.db):
                        if os.path.isdir(os.path.join(FILESTORE, self.template)):
                            subprocess.run(["cp", "-al", os.path.join(FILESTORE, self.template), os.path.join(FILESTORE, self.db)])
                        self.leftovers = self.clear_leftovers()
                        self.broken = broken_others(self, park=True)
                        self.setup_s = time.time() - _t0
                        return self
                    break
                time.sleep(2)
        users = live.psql("postgres", f"select string_agg(distinct application_name || ' pid ' || pid, ', ') "
                                      f"from pg_stat_activity where datname = '{self.template}'")
        sys.exit(f"odoo-agent {self.tool}: cannot copy {self.template}: {r.stderr.strip()}"
                 + (f" (connected: {users}; stop that server or set try_template in the card)" if users else ""))

    def stop_own_ui(self):
        """odoo-agent's own ui engine holds a transaction open on its database: a run there (or a copy of it) failed
        with LockNotAvailable and the agent killed every connection with pg_terminate_backend. Stop it first, say so."""
        from . import cmd_ui
        for db in dict.fromkeys([self.db if self.on_card else self.template, self.db]):
            st = cmd_ui.running(db)
            if st and cmd_ui.stop(db):
                print(f"note: stopped odoo-agent's own ui engine on {db} (pid {st.get('pid')}) first: its open "
                      f"transaction locks the rows {self.tool} writes. The next odoo_ui call starts it again",
                      file=sys.stderr)

    def __exit__(self, *exc):
        kill(strays([self.tmp] if self.on_card else [self.tmp, f"-d\0{self.db}\0"]))
        if not self.on_card:
            drop(self.db)
        if self.tmp:
            shutil.rmtree(self.tmp, ignore_errors=True)
        for s, h in self.old.items():
            signal.signal(s, h)

    def popen(self, args, log, stdin=False):
        cmd = (["flock", self.lock] if self.lock else []) + [self.py, os.path.join(self.src, "odoo-bin")] + args + [
            "-d", self.db, f"--addons-path={self.paths}", f"--db-filter=^{self.db}$", "--max-cron-threads=0"]
        p = subprocess.Popen(cmd, cwd=self.src, stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                             stdout=open(os.path.join(self.tmp, log), "w"), stderr=subprocess.STDOUT, text=True,
                             start_new_session=True, env={**os.environ, "TMPDIR": self.tmp})
        return p

    def stop(self, p):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if p.poll() is not None:
                break
            try:
                os.killpg(p.pid, sig)
                p.wait(15)
            except (OSError, subprocess.TimeoutExpired):
                pass
        kill(strays([self.tmp]))                      # e.g. the Chrome of a tour test

    def odoo(self, args, name, stdin=None):
        """Run odoo-bin on the copy within the budget -> (returncode, log, timed_out)."""
        if self.left() < 10:
            return None, "", True
        p = self.popen(args, f"{name}.log", stdin is not None)
        timed_out, t0 = False, time.time()
        try:
            p.communicate(stdin, timeout=self.left())
        except subprocess.TimeoutExpired:
            timed_out = True
            self.hung = hung_in(p.pid, os.path.join(self.tmp, f"{name}.log"))
            # every step the budget killed is a problem of the verdict (run() lists them), never a "skipped" note
            self.cut = getattr(self, "cut", []) + [(name, f"{STEPS.get(name, name)} was stopped after "
                                                          f"{time.time() - t0:.0f} s (budget used up): "
                                                          + (self.hung or "raise --budget"))]
        finally:
            self.stop(p)
            # where a call's minute goes (one line in the report file, never in the model's context)
            self.timings = getattr(self, "timings", []) + [f"{name} {time.time() - t0:.0f}s"]
        return p.returncode, open(os.path.join(self.tmp, f"{name}.log"), errors="ignore").read(), timed_out

    def install_flag(self):
        state = live.psql(self.db if self.on_card else self.template, f"select state from ir_module_module where name = '{self.mod}'")
        return "-u" if state == "installed" else "-i"

    def clear_leftovers(self):
        """Tables of this module's models that an earlier, uninstalled version left in the template (no ir_model row
        owns them): a fresh install would trip over their old rows ('column contains null values'). Dropped in the
        copy only; the template is untouched."""
        self.clashes = []
        state = live.psql(self.db, f"select state from ir_module_module where name = '{self.mod}'")
        if state is None or state == "installed":     # no database to look at, or an upgrade: nothing is left over
            return []
        names = set()
        for r, ds, fs in os.walk(self.moddir):
            ds[:] = [d for d in ds if d not in ("tests", "static", "__pycache__")]
            for f in fs:
                if f.endswith(".py"):
                    names |= set(re.findall(r"^\s+_name\s*=\s*['\"]([\w.]+)['\"]", open(os.path.join(r, f), errors="ignore").read(), re.M))
        out = []
        for n in sorted(names):
            t = n.replace(".", "_")
            if live.psql(self.db, f"select to_regclass('public.{t}') is not null and not exists "
                                  f"(select 1 from ir_model where model = '{n}')") == "t":
                live.psql(self.db, f'drop table "{t}" cascade')
                out.append(t)
            owner = live.psql(self.db, f"select string_agg(d.module, ', ') from ir_model_data d join ir_module_module m "
                                       f"on m.name = d.module and m.state = 'installed' where d.model = 'ir.model' "
                                       f"and d.name = 'model_{t}' and d.module != '{self.mod}'")
            if owner:                                 # another installed module already defines this model
                self.clashes.append(f"{n} ({owner})")
        return out


# ── using the module ──────────────────────────────────────────────────────────

SMOKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "try_smoke.py")
DB_REFUSAL = re.compile(r"null value in column|violates \w+(?:-\w+)? constraint|duplicate key|foreign key", re.I)   # runs inside odoo-bin shell

ROUTE = re.compile(r"@(?:http\.)?route\(\s*(\[[^\]]*\]|['\"][^'\"]+['\"])([^)]*)\)")


def public_routes(moddir):
    out = []
    for root, _d, files in os.walk(moddir):
        for f in files:
            if f.endswith(".py"):
                for m in ROUTE.finditer(open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()):
                    if re.search(r"auth\s*=\s*['\"](public|none)", m.group(2)):
                        kind = "json" if re.search(r"type\s*=\s*['\"](json|jsonrpc)", m.group(2)) else "http"
                        out += [(url, kind) for url in re.findall(r"['\"](/[^'\"]+)['\"]", m.group(1))]
    return out


def unchanged_route_files(moddir, urls):
    """The urls whose controller file git shows unchanged (tracked, not modified): problems there were not made by
    the change being tried (a run asked to fix 25 crashes of existing routes called without their arguments)."""
    try:
        top = subprocess.run(["git", "-C", moddir, "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                             timeout=20).stdout.strip()
        dirty = subprocess.run(["git", "-C", moddir, "status", "--porcelain", "--", "."], capture_output=True,
                               text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    if not top:
        return set()
    changed = {os.path.realpath(os.path.join(top, ln[3:].split(" -> ")[-1])) for ln in dirty.splitlines() if ln[3:]}
    out = set()
    for root, _d, files in os.walk(moddir):
        for f in files:
            p = os.path.realpath(os.path.join(root, f))
            if f.endswith(".py") and p not in changed:
                text = open(p, encoding="utf-8", errors="ignore").read()
                out |= {u for u in urls if f"'{u}'" in text or f'"{u}"' in text}
    return out


def call_routes(sb, routes):
    """Call each public route like the outside service would (grade_build's way), all in ONE rolled-back test
    transaction (try_route_harness.py): a route that deletes or commits leaves nothing behind. A 5xx or a JSON-RPC
    server error is a crash; a 4xx is a refusal (fine). -> (problems, notes)"""
    import inspect
    from . import try_routes as tr
    helpers = "\n\n".join(inspect.getsource(f) for f in (tr._model_for, tr.fill, tr.request_for))
    stdin = (open(os.path.join(os.path.dirname(__file__), "try_route_harness.py")).read()
             .replace("__CALLS__", repr(json.dumps([[u, k] for u, k in routes])))
             .replace("__MOD__", json.dumps(sb.mod))
             .replace("__HELPERS__", f"SIGNED = {tr.SIGNED!r}\nSETUP = {tr.SETUP!r}\n\n{helpers}"))
    _rc, log, timed_out = sb.odoo(["shell", f"--http-port={free_port()}", "--gevent-port=0", "--log-level=error"],
                                  "routes", stdin=stdin)
    m = re.search(r"^OA_ROUTES (.*)", log, re.M)
    rows = json.loads(m.group(1)) if m else []
    if not rows or "harness" in rows[0]:
        return [], [] if timed_out else ["public routes not called (the rolled-back test run did not start): "
                                         + (rows[0]["harness"] if rows else explain(log, sb.moddir))[-300:]]
    found, needs = [], []
    for row in rows:
        url, err = row["url"], row.get("error")
        if row.get("exc"):
            found.append(f"route {url}: no answer ({row['exc'].split(':')[0]})")
        elif row["status"] >= 500 or (err and not re.search(r"AccessError|UserError|ValidationError|AccessDenied",
                                                             json.dumps(err))):
            tb = row["log"][-1] if row["log"] else ((err or {}).get("data") or {}).get("debug") or ""
            if needs_args(tb, sb.moddir):
                needs.append(url)
            else:
                found.append(f"route {url}: server error: " + (explain(tb, sb.moddir) if tb else "see the reply"))
    # try sends no parameters: a handler that requires one (an id the page always sends) fails in Odoo's dispatch
    # before its code runs. Not a bug: 16 such routes the change never touched were reported as broken
    return found, [f"routes that need parameters try cannot know (called without them, their code did not run): "
                   f"{len(needs)}: " + ", ".join(needs[:6]) + (" ..." if len(needs) > 6 else "")] if needs else []


NEEDS_ARGS = re.compile(r"\w+\(\) missing \d+ required (?:positional|keyword-only) arguments?")


def needs_args(tb, moddir):
    """The route handler itself was called without a required parameter: the TypeError's last frame is Odoo's
    dispatch, not the module (a module function called wrongly from inside the handler stays a problem)."""
    frames = FRAME.findall(tb)
    top = os.path.realpath(moddir) + os.sep
    return bool(NEEDS_ARGS.search(tb)) and not (frames and os.path.realpath(frames[-1][0]).startswith(top))


def install(sb, extra=(), name="install"):
    """-> (installed?, problems, log). Warnings that name the module are problems too, but do not block."""
    sb.flag = sb.install_flag()                       # -u = the module was already there: this run IS an upgrade
    rc, log, timed_out = sb.odoo([sb.flag, sb.mod, "--stop-after-init"] + list(extra or
                                 ["--no-http", "--log-level=warn"]), name)
    if timed_out:
        return False, [f"did not finish within the budget ({int(time.time() - sb.start)} s): "
                       + (getattr(sb, "hung", "") or "raise --budget")], log
    probs = log_problems(log, sb.moddir)
    if not getattr(sb, "broken", None):               # a kept database (not parked): Odoo's own list names them
        sb.broken = [n for m in re.findall(r"Some modules have inconsistent states[^\[]*\[([^\]]*)\]", log)
                     if f"'{sb.mod}'" not in m for n in re.findall(r"'(\w+)'", m)]
    errors = [p for p in probs if not p.startswith("warning:")]
    if rc and not errors:
        probs.append(f"odoo-bin exited with {rc}: " + (log.strip().splitlines() or ["(no output)"])[-1][:300])
    return not (rc or errors), probs, log


SETTING_STOP = re.compile(r"(?i)\b(set|configure|choose|define|select)\b[^.]{0,60}\b(journal|account|setting|template|"
                          r"product|company|sequence|default)|\bno (journal|account|template)\b|\bsettings?\b")


def setting_stops(stages):
    """['button x (its message)'] of the buttons the module refused because a setting is missing."""
    return [f"{n} ({' '.join(t.split())[:100]})" for n, st, t in stages
            if st == "handled" and n.startswith(("button", "wizard opened by")) and SETTING_STOP.search(t)]


def run_try(sb):
    """-> (problems, notes)."""
    from .try_steps import run_steps, smoke_notes, tests_again
    ok, probs, _log = install(sb)
    probs = ["install: " + p for p in probs]
    left = [f"dropped tables an earlier uninstalled version left in {sb.template}: {', '.join(sb.leftovers)}"] \
        if getattr(sb, "leftovers", None) else []
    if getattr(sb, "clashes", None):                  # the template, not the module: say so before any install error
        left.append(f"the template {sb.template} already has a module defining the same model: "
                    f"{'; '.join(sb.clashes)}. Install problems may come from that module, not yours: use a clean "
                    "template (card key try_template)")
    if not ok:
        return probs, left
    notes = left
    rc, log, timed_out = sb.odoo(["shell", "--no-http", "--log-level=error"], "smoke",
                                 stdin=open(SMOKE).read().replace("__MOD__", json.dumps(sb.mod))
                                 .replace("__CRONS__", "True")
                                 .replace("__JOB_LIMIT__", "60")
                                 .replace("__EXTRA__", json.dumps(os.path.join(os.path.dirname(SMOKE), "try_smoke_user.py")))
                                 .replace("__DOMAIN__", json.dumps(__import__("odoo_agent.try_portal", fromlist=["x"]).DOMAIN_HELPERS)))
    m = re.search(r"TRY_RESULT (.*)", log)
    if m:
        res = json.loads(m.group(1))
        for name, state, text in res["stages"]:
            frames = FRAME.findall(text)
            if state == "crash" and "JobTimeoutError: " in text:     # try stopped it at its own limit: say so first
                probs.insert(0, hung_job(text, sb.moddir))
                sb.hung_jobs = getattr(sb, "hung_jobs", []) + [name.split(" ", 1)[-1]]
            elif state == "crash" and len(frames) > 1 and frames[-2][0] == "<string>" and frames[-1][0].endswith("sql_db.py"):
                # try's own SQL failed (no module code between): a bug in odoo-agent, never the module's
                # the exception line itself: an SQL error's text ends with the caret line (it showed only "^")
                err = next((ln.strip() for ln in reversed(text.splitlines()) if re.match(r"[\w.]+(?:Error|Exception)\b", ln.strip())),
                           explain(text, sb.moddir))
                notes.append(f"try's own check of {name} failed (an odoo-agent bug, not your module: ignore it): {err[:160]}")
            elif state == "crash":
                probs.append(f"{name}: {explain(text, sb.moddir)}")
                BLOCKS[probs[-1]] = text
        kinds = [n.split(" ", 1)[0] for n, _s, _t in res["stages"]]
        none = res.get("norecord", [])
        chain = res.get("norecord_why") or {}
        for mdl in [m for m in none if m in chain]:   # the module refused try's linked record: its own rule
            field, comodel, said = chain[mdl]
            notes.append(f"no {mdl} record could be made: its required {field} needs a {comodel}, and the module "
                         f"refused try's {comodel} with its own message ({said}). If that rule is right, nothing to "
                         f"fix; what needs a {mdl} was not run: " + (", ".join(res["skipped"][:6]) or "its crons"))
        none = [m for m in none if m not in chain]
        # refused in the module's own words (a UserError / ValidationError), not a database error try caused itself
        # by leaving a column empty (null value in column ..., a duplicate key): those stay problems
        # ... or a wizard that refused to OPEN with nothing selected (its default_get guard)
        mine = lambda n, m: n in ("create " + m, "open " + m + " (its defaults)")  # noqa: E731
        own_no = lambda m: any(mine(n, m) and st == "handled" and not DB_REFUSAL.search(t)  # noqa: E731
                               for n, st, t in res["stages"])
        for mdl in [m for m in none if own_no(m)]:
            said = next(" ".join(t.split())[:140] for n, st, t in res["stages"] if mine(n, mdl) and st == "handled")
            notes.append(f"no {mdl} record could be made: the module refused try's with its own message ({said}). If that "
                         "rule is right, nothing to fix; what needs one was not run: " + (", ".join(res["skipped"][:6]) or "its crons"))
        none = [m for m in none if not own_no(m)]
        for mdl in none:                              # nothing to click on: the checks below did not run
            why = next((" ".join(t.split())[:160] for n, _s, t in res["stages"] if n == "create " + mdl), "")
            probs.append(f"no {mdl} record could be made" + (f" ({why})" if why else "") + ", so what needs one was "
                         "NOT run: " + (", ".join(res["skipped"][:8]) or "the crons on its records") + ". Make the "
                         "create work with only the required fields (or say which record try should use)")
        notes.append(", ".join(f"{kinds.count(k)} {k}s" for k in ("view", "report", "button", "cron", "admin", "save") if k in kinds)
                     or "no views, reports, buttons or crons")
        # a button refused because a SETTING is missing (a journal, an account, a template): its whole path never ran
        # here, and "fine if expected" hid that (a commission build never ran approve-and-bill)
        setting = setting_stops(res["stages"])
        if setting:
            # "not ..." keeps it in the answer (other notes go to the report file the model does not read)
            notes.append("not run: these buttons stopped at a missing setting, so the path behind them NEVER ran here: "
                         + "; ".join(setting[:3]) + ". Give the setting a default (data / the company), or make the "
                         "module's tests set it in setUp and press the button")
        handled = [f"{n} ({' '.join(t.split())[:80]})" for n, s, t in res["stages"] if s == "handled"
                   and f"{n} (" not in " ".join(setting)]
        if handled:
            notes.append("refused with a message (fine if expected): " + "; ".join(handled[:4]))
        if res["noaccess"]:
            notes.append("admin cannot read " + ", ".join(res["noaccess"]) + ": its groups do not include the "
                         "module's, so those were opened as superuser (fine if only special users should see them)")
        probs += [f"result: {o}" for o in dict.fromkeys(res.get("outcomes", []))]
        for cron, n in sorted(res.get("touched", {}).items()):
            job = res.get("jobs", {}).get(cron)           # the record try brought into the job's own domain
            if not n and none:
                notes.append(f"not run on records: scheduled job '{cron}' ran with no {', '.join(none)} record to work on")
                continue
            if not job:
                notes.append(f"not checked: could not read the job's domain ('{cron}'), so its records are only "
                             "dated 40 days back")
            if job and (n or job["changed"]):
                notes.append(f"scheduled job '{cron}' ran on a {job['model']} record set to what its domain selects "
                             f"({'; '.join(job['set'])}): {n} records and messages touched"
                             + (f", on that record: {', '.join(job['changed'])}" if job["changed"] else ""))
            # changed nothing: not printed. The job often acts only under a condition try cannot know (an IT asset
            # job that needs a maintenance team on the company), and the open question was ignored by the agent
        notes += smoke_notes(res["stages"])
        # every outside call answers a stub here: a 'no problems' says the import / sync code ran on empty answers, not
        # that it works (a connector's catalog and order import were reported working and imported nothing real)
        if _calls_outside(sb.moddir):
            notes.append("not checked: the module's outside calls (requests / http) were answered by a stub here, so the "
                         "import, export and sync code ran on empty answers. Run them once against the real service (or "
                         "a recorded answer in a test) before saying they work")
        if res["skipped"] and not none:
            notes.append("not clicked (no record of that model, or no such method): " + ", ".join(res["skipped"][:6]))
    elif not timed_out:                               # a timeout is listed with every other step the budget killed
        said = explain(log, sb.moddir)
        last = re.findall(r"^TRY_STAGE (.+)$", log, re.M)
        if "not in your module" in said:
            # no frame of the module: try's own run stopped between steps (a build hunted the cache for the cause of a
            # MissingError 'at fields.py ... look at what your code passed it')
            said = (said.split("  at ")[0] + f"  in try's own run{' after the step ' + repr(last[-1]) if last else ''}, "
                    "with no line of your module in it: if that step deletes or archives records, that is expected and "
                    "try's to handle; otherwise run try once more. Nothing to look up in odoo-agent's files")
        probs.append("using the module: " + said)
    routes = public_routes(sb.moddir)
    if routes and sb.left() > 30:
        found, why = call_routes(sb, routes)
        notes += why
        same = unchanged_route_files(sb.moddir, [r[0] for r in routes])
        old = [f for f in found if re.match(r"route (\S+):", f) and re.match(r"route (\S+):", f).group(1) in same]
        probs += [f for f in found if f not in old]
        if old:
            notes.append(f"existing routes (their controller file is unchanged in git, so not from your change; fix only "
                         f"if the request asks): {len(old)}: " + "; ".join(o[:110] for o in old[:4]))
        notes.append(f"{len(routes)} public routes called")
    from .try_portal import customer_pages, user_routes
    from .try_steps import rolled_back_server
    pages = user_routes(sb.moddir)
    if sb.left() > 60:
        # the setups, the customer / employee pages and the report previews on ONE server whose transaction is rolled
        # back at the end (try_serve_harness.py): nothing of them stays on the project database
        with rolled_back_server(sb) as (cust, staff, port):
            if pages:
                probs += customer_pages(sb, pages, (cust, port, "pages.log"))
                notes.append(f"{len(pages) + 1} customer pages opened as a portal customer who owns a record")
                notes += getattr(sb, "portal_notes", [])
            p, n = run_steps(sb, pages, (staff, port, "pages.log"))
            probs, notes = probs + p, notes + n
    if getattr(sb, "flag", "-i") == "-u" and sb.left() > 30:
        notes.append("upgrade ran (the install above upgraded the module on a database that already held it and "
                     "the records of earlier calls)")
    elif sb.left() > 30:                              # a module that cannot be upgraded breaks the next deployment
        _rc, log, _t = sb.odoo(["-u", sb.mod, "--stop-after-init", "--no-http", "--log-level=warn"], "upgrade")
        probs += ["upgrade: " + p for p in log_problems(log, sb.moddir) if not p.startswith("warning:")]
        notes.append("upgrade ran")
    else:
        notes.append("skipped the upgrade check: budget used up")
    if getattr(sb, "hangs", None):                    # odoo-check found a test that hangs the run: the problem says so
        notes.append("not run: the module's tests again (a test would hang the run until the budget kills it)")
    elif sb.left() > 60:                              # the module's tests once more, on a database with records
        p, n = tests_again(sb)
        probs, notes = probs + p, notes + n
    return probs, notes


def own_db_steps(sb):
    """What the user does on the project database after a run on a copy, from the module's changed files: a restart
    for Python, -u <module> for data / views / the manifest, a hard refresh for JS / SCSS / static XML."""
    from . import history
    card = getattr(sb, "card", None) or project.find_card(sb.moddir)
    db = (card[0] if card else {}).get("db", "")
    if getattr(sb, "on_card", None) or not db or db == "?":
        return ""
    git = history.git_cmd(sb.moddir)
    # every file, an untracked one too: a NEW module (untracked folder) gave one "?? ./" line, no step at all, and
    # the agent went looking how to install on the user's database
    out = subprocess.run([*git, "status", "--porcelain", "--untracked-files=all", "--", "."], capture_output=True,
                         text=True).stdout
    files = [ln[3:].strip() for ln in out.splitlines() if ln[3:].strip()]
    py = any(f.endswith(".py") for f in files)
    data = any(f.endswith((".xml", ".csv")) and "/static/" not in f or f.endswith("__manifest__.py") for f in files)
    assets = any("/static/" in f and f.endswith((".js", ".scss", ".css", ".xml")) for f in files)
    # not installed there yet (or its install failed): -u does nothing for it, -i installs it
    state = live.psql(db, f"select state from ir_module_module where name = '{sb.mod}'")
    new = state is not None and state not in ("installed", "to upgrade")
    steps = (["restart your Odoo server (Python changed)"] if py and not new else []) + \
        ([f"install the module: -i {sb.mod}" if new else f"upgrade the module: -u {sb.mod}"] if data or py or new else []) + \
        (["hard refresh the browser (Ctrl+Shift+R, or ?debug=assets)"] if assets else [])
    if not steps:
        return ""
    from . import server_sync
    sync = " (or odoo-agent sync: it does the upgrade and the restart of your running server)" if \
        server_sync.user_server(db) and (py or data) else ""
    head = card[0] if card else {}
    src = project.find_source(sb.moddir) or ""
    line = (f"cd {src} && {head.get('python') or 'python3'} odoo-bin --addons-path={head['addons']} -d {db} "
            f"{'-i' if new else '-u'} {sb.mod} --stop-after-init") if src and head.get("addons") and (data or py or new) else ""
    # the exact command: a request "install it on the database X" is then the user's one line, not a hunt
    return f"on your database {db}: " + "; ".join(steps) + sync + (f" (the command: {line})" if line else "")


def say(tool, sb, probs, notes):
    try:
        mine = own_db_steps(sb)
        probs, notes = baseline(tool, sb, probs, notes)
    except Exception:  # noqa: BLE001  (a hint never breaks the result)
        mine = ""
    if mine:
        notes = notes + [mine]
    if getattr(sb, "timings", None):
        notes = notes + ["odoo runs: " + ", ".join(sb.timings) + f" (setup {getattr(sb, 'setup_s', 0):.0f}s)"]
    secs = int(time.time() - sb.start)
    head = f"{tool} {sb.mod} {sb.where} ({secs} s): "
    print(head + (f"{len(probs)} problem{'s' if len(probs) != 1 else ''}" if probs else "no problems"))
    if getattr(sb, "broken", None):                   # first: else the agent reads Odoo's ERROR on them as its own
        print("  note: " + broken_note(sb))
    for i, p in enumerate(probs, 1):
        print(f"  {i}. {p}")
    for ln in first_failure(probs):
        print(ln)
    lines = [f"  checked: {n}" if not n.startswith(("not ", "refused", "skipped", "browser", "no ", "admin ", "look ", "rerun ", "on your database",
                                                     "already there", "before your change"))
             else f"  note: {n}" for n in notes]
    # context: every problem and every note that asks or warns stays here; the plain "checked: what ran" lines go to a
    # report file the model can read when it wants them (they were half of a try answer, read on every later call)
    keep = [ln for ln in lines if not ln.startswith("  checked: ") or "check:" in ln or "?" in ln or " tests ran" in ln
            or "lint" in ln]
    rest = [ln for ln in lines if ln not in keep]
    for ln in keep:
        print(ln)
    # every failure uncut: a long assertion message was cut in the answer and in this file, and a build debugged its
    # test with self.fail(f'DIAG ...') runs to read it (15 min)
    full = [b for p in probs for b in [BLOCKS.get(p) or BLOCKS.get(p.split(": ", 1)[-1])] if b]
    # this run supersedes the module's older reports: after a green run the newest file was still the old failure,
    # read as the current one
    from .disk_cache import readable
    import glob
    for old in glob.glob(os.path.join(readable("reports"), f"{tool}_{sb.mod}_[0-9]*.txt")):
        try:
            os.remove(old)
        except OSError:
            pass
    if rest or full:
        path = os.path.join(readable("reports"), f"{tool}_{sb.mod}_{time.strftime('%Y%m%d-%H%M%S')}_{os.getpid()}.txt")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w").write("\n".join([head.rstrip()] + [f"  {i}. {p}" for i, p in enumerate(probs, 1)] + lines
                                            + [f"\n── failure {i} in full ──\n{RECORD.sub('', b.strip())}"
                                               for i, b in enumerate(full, 1)]) + "\n")
            if full:
                print(f"  every failure in full, nothing cut: {path}")
            if rest:
                print(f"  what ran ({len(rest)} more lines, nothing to fix there): {path}")
        except OSError:
            for ln in rest:
                print(ln)
    return 1 if probs else 0


# ── a run before the session's first edit: agents ran test and try "to see where we start" (about 2 minutes, then
# the same pre-existing problems again after the edit, read as theirs). Not refused: the result is kept as the
# baseline and the run after the edit tells the problems the change brought from those that were already there.
# The session start comes from the MCP server (one per agent session) ──

def baseline(tool, sb, probs, notes):
    try:
        start = float(os.environ.get("ODOO_AGENT_SESSION_START") or 0)
    except ValueError:
        start = 0
    if not start or not os.path.isdir(sb.moddir):
        return probs, notes
    path = _baseline_path(sb.moddir, start, tool)
    newest = max((os.stat(os.path.join(d, f)).st_mtime for d, dirs, files in os.walk(sb.moddir)
                  if not dirs.__setitem__(slice(None), [x for x in dirs if not x.startswith(".") and x != "__pycache__"])
                  for f in files if not f.endswith(".pyc")), default=0)
    if newest <= start:
        if not os.path.exists(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            json.dump(probs, open(path, "w"))
        return probs, notes + [f"before your change: no file of {sb.mod} changed in this session yet, so this {tool} "
                               "checked the module as it was. Its result is kept: make the change, then call "
                               f"{tool} once more; that run names what your change brought and what was already there"]
    if not os.path.exists(path):
        return probs, notes
    norm = lambda p: re.sub(r"\d+", "#", p)  # noqa: E731  (record ids / dates of another copy)
    before = {norm(p) for p in json.load(open(path))}
    old = [p for p in probs if norm(p) in before]
    if not old:
        return probs, notes
    return [p for p in probs if norm(p) not in before], notes + [
        f"already there before your change ({len(old)}: the {tool} before your first edit found {'it' if len(old) == 1 else 'them'} "
        "too, so not from your edit; fix only what the request asks, else name it in your answer): " + " | ".join(old)]


def _baseline_path(moddir, start, tool):
    import hashlib
    from .disk_cache import BASE
    return os.path.join(BASE, "baseline_" + hashlib.sha1(repr((os.path.realpath(moddir), start, tool)).encode())
                        .hexdigest() + ".json")


def options(args):
    """-> (positional, budget, {db, browser, remember})."""
    val = lambda k: args[args.index(k) + 1] if k in args[:-1] else None  # noqa: E731
    rest = [a for i, a in enumerate(args) if not a.startswith("--") and (i == 0 or args[i - 1] not in VALUED)]
    return rest, int(val("--budget") or 300), {"db": val("--db"), "browser": val("--browser"), "remember": "--remember" in args}


# ── per-project rules in the card (test_db: card | copy, browser_tests: ask | always | never) ──

VALUED = ("--budget", "--db", "--browser", "--changed", "--test")
QUESTION = "QUESTION for the user (ask, then call again with the answer; --remember saves it in the project card):"


def template(card, src):
    return ((card[0] if card else {}).get("try_template") or os.environ.get("ODOO_AGENT_TRY_TEMPLATE")
            or f"scratch{project.major(src)}")


def rule(card, key, flag, allowed):
    """--flag, else $ODOO_AGENT_<KEY> (test harnesses), else the card's `key:` line; None = not decided."""
    env = os.environ.get(f"ODOO_AGENT_{key.upper()}")
    # the database is set by whoever RUNS the tool (a test harness, CI): the model's own --db copy must not override it
    # (else it tests on fresh copies next to the session's own database)
    saved = ((card[0] if card else {}).get(key) or "").strip()
    if key == "test_db" and flag and saved not in ("", "ask") and flag != saved and not REMEMBER[0]:
        # the user's saved choice beats a name the model makes up (a session passed db=odoo19-test-db after the card's
        # choice failed, and tested in a database nobody chose): only the user changes it, in the card or the panel
        print(f"note: the project card says test_db: {saved} (the user's choice), so --db {flag} is not used; the user "
              "changes it in the card or the panel" if _first_time(f"test_db {saved} {flag}") else
              f"note: --db {flag} is not used (test_db: {saved})", file=sys.stderr)
        flag = None
    v = ((env if key == "test_db" and env else None) or flag or env or (card[0] if card else {}).get(key) or "ask").strip()
    if v not in allowed + ("ask",) and not (key == "test_db" and re.fullmatch(r"[\w.-]+", v)):
        sys.exit(f"odoo-agent: {key} must be one of {', '.join(allowed)} (got {v!r})")
    if key == "browser_tests" and card and (card[0].get(key) or "").strip() == "never":
        return "never"                  # the user's own "no browser here" beats an agent's --browser always
    return None if v == "ask" else v


def _first_time(note, hours=3):
    """True the first time a note is said in this folder (again after `hours`): the same two notes came with every test
    and try call of a session (9 times), full text each time."""
    import hashlib
    from .disk_cache import BASE
    mark = os.path.join(BASE, "notes", hashlib.sha1(f"{os.getcwd()}|{note}".encode()).hexdigest())
    try:
        if time.time() - os.path.getmtime(mark) < hours * 3600:
            return False
    except OSError:
        pass
    try:
        os.makedirs(os.path.dirname(mark), exist_ok=True)
        open(mark, "w").close()
    except OSError:
        pass
    return True


REMEMBER = [False]                                  # set by db_choice: --remember saves the answer, so it may change it


class CopyOf(str):
    """db_choice's answer for test_db: card: a throwaway copy of this database (the project's), never the database itself."""


def remember(card, key, value):
    """Write / replace `key: value` in the card's header (the lines before the first blank line)."""
    if not card:
        return print(f"note: no project card here, {key}={value} applies to this call only", file=sys.stderr)
    head, _sep, body = open(card[1], encoding="utf-8").read().partition("\n\n")
    lines = [ln for ln in head.splitlines() if not ln.startswith(f"{key}:")] + [f"{key}: {value}"]
    open(card[1], "w", encoding="utf-8").write("\n".join(lines) + "\n\n" + body)


def db_choice(card, moddir, opts):
    """-> (on_card, question). ONE database per project: the card's db, for install, upgrade, test, try and screens
    alike (the user's choice: no scratch template, no test_db / try_template, no throwaway copy to choose). A harness (the
    benchmarks, the test suite) still asks for a copy or another database with ODOO_AGENT_TEST_DB."""
    if os.environ.get("ODOO_AGENT_TEST_DB"):
        return _harness_choice(card, moddir, opts)
    name = os.path.basename(moddir)
    db = ((card[0] if card else {}).get("db") or "").strip()
    if not card:
        sys.exit(f"odoo-agent: {name} has no project card, so no database: the user gives the folder one (odoo-agent init, "
                 "or the panel: choose a database or create a new one)")
    if db in ("", "?"):
        sys.exit(f"odoo-agent: the project card ({card[1]}) names no database: the user chooses one in the panel or with "
                 "odoo-agent init (a new one: odoo-agent init --new-db <name>)")
    if live.psql("postgres", f"select 1 from pg_database where datname = '{db}'") != "1":
        sys.exit(f"odoo-agent: the card's database {db!r} does not exist here: the user creates it (odoo-agent init "
                 f"--new-db {db}) or chooses another one in the panel")
    if opts.get("db") and opts["db"] not in (db, "card") and _first_time(f"one db {db} {opts['db']}"):
        print(f"note: --db {opts['db']} is not used: this project runs everything on its database {db}", file=sys.stderr)
    return True, None


def _harness_choice(card, moddir, opts):
    """The benchmarks' and the test suite's choice (ODOO_AGENT_TEST_DB): a throwaway copy, the card's db, or a name."""
    db = (card[0] if card else {}).get("db", "?")
    REMEMBER[0] = bool(opts.get("remember"))
    v = rule(card, "test_db", opts["db"], ("card", "copy"))
    if v and opts["remember"] and opts["db"] and card:
        remember(card, "test_db", v)
    if v == "card" or (v and v == db):
        # the project's own database is only read by odoo-agent (an install, a pressed button or a job writes there):
        # the run goes to a throwaway copy OF IT (its data and modules), dropped after. It used to copy scratchNN
        # instead, which a machine without one could not do, and not what "test on this project's database" means
        if db in ("?", "") or live.psql("postgres", f"select 1 from pg_database where datname = '{db}'") != "1":
            sys.exit(f"odoo-agent: the card says test_db: card, but its database {db!r} does not exist here: set db: "
                     "in the card (or the panel), or --db copy for a copy of the scratch database")
        if _first_time(f"only read {db}"):
            print(f"note: your project database {db} is only read by odoo-agent: this runs on a throwaway copy of it, "
                  "dropped afterwards", file=sys.stderr)
        return CopyOf(db), None
    if v == "copy":
        return False, None
    if v:
        if live.psql("postgres", f"select 1 from pg_database where datname = '{v}'") != "1":
            sys.exit(f"odoo-agent: there is no database {v!r}: name an existing one, or --db copy")
        return v, None
    tpl = template(card, project.find_source(moddir) or project.find_source(os.getcwd()))
    return False, (f"Which database should {os.path.basename(moddir)} be installed and tried on: an existing "
                   f"scratch or test database (--db NAME: upgraded in place and kept, every check runs), or a new "
                   f"throwaway copy of {tpl} each call (--db copy: slower)? Always this one in this project? --remember")


def run(args):
    rest, budget, opts = options(args)
    moddir = module_dir(rest[0] if rest else None)
    card = project.find_card(moddir) or project.find_card(os.getcwd())
    on_card, question = db_choice(card, moddir, opts)
    if question:
        print(f"{QUESTION}\n  {question}")
        return 3
    hangs = static_hangs(moddir)                      # before any Odoo run: a hanging test costs the whole budget
    sb = Sandbox(moddir, budget, "try", on_card)
    sb.hangs = hangs
    # the same code as the last try call: its result stands (agents re-ran try with nothing changed, 1-2 min each)
    from .cmd_test import remember_result, same_as_last
    seen = same_as_last(sb, moddir, ["try"], False, "try")
    if seen:
        print(seen[0])
        return seen[1]
    with sb:
        probs, notes = run_try(sb)
    probs = hangs + probs + [m for n, m in getattr(sb, "cut", []) if n != "install"]   # install says it itself
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = say("try", sb, probs, notes)
    print(buf.getvalue(), end="")
    # a run that stopped in try's own code says "run try once more": that rerun must run, not repeat this answer
    own = "in try's own run" in buf.getvalue() or "an odoo-agent bug" in buf.getvalue()
    if not any(p.startswith("did not finish") for p in probs) and not getattr(sb, "cut", None) and not own:
        remember_result(sb, moddir, ["try"], False, buf.getvalue(), rc)
    return rc


def hung_in(pgid, log):
    """What a run that ran out of time was doing: the test it was in, and a wkhtmltopdf it was waiting for."""
    try:
        last = [ln.split("Starting ", 1)[1].split(" ...")[0].strip() for ln in open(log, errors="ignore")
                if " Starting " in ln and "tests" in ln][-1:]
    except OSError:
        last = []
    pdf = False
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            pdf = pdf or (os.getpgid(int(pid)) == pgid and open(f"/proc/{pid}/comm").read().strip() == "wkhtmltopdf")
        except OSError:
            continue
    where = f"it was in {last[0]}" if last else ""
    if pdf:
        return (where + ", " if where else "") + ("stuck in wkhtmltopdf: a real PDF (force_report_rendering) in a "
                                                  "TransactionCase must run inside `with self.allow_pdf_render():`")
    return where + ": a hang there, or raise --budget if it is only slow" if where else ""


STEPS = {"smoke": "using the module (views, reports, buttons, crons)", "tests_again": "the second test run (the module's "
         "tests on the database with records)", "upgrade": "the upgrade check", "jobs": "running the scheduled jobs",
         "setups": "the setup of the customer and employee pages", "steps_setup": "the setup of the employee pages"}
HANGS = ("pdf-render-hang",)      # odoo-check rules of a test that hangs a test run until the budget kills it


def static_hangs(moddir):
    """odoo-check's hang rules on every line of the module's test files, before any Odoo run -> problems (try then
    leaves its own test run out: it would only wait for the budget)."""
    import importlib.util
    from importlib.machinery import SourceFileLoader
    try:
        loader = SourceFileLoader("odoo_check_try", os.path.join(project.REPO, "bin", "odoo-check"))
        oc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(oc)
        found = []
        for p in oc.folder_files(os.path.join(moddir, "tests")) if os.path.isdir(os.path.join(moddir, "tests")) else []:
            if p.endswith(".py"):
                lines = open(p, encoding="utf-8-sig", errors="ignore").read().split("\n")
                found += oc.check_file(p, lines, set(range(1, len(lines) + 1)))   # every line, committed ones too
    except Exception:  # noqa: BLE001  a guard: odoo_verify reports the same rules after every edit
        return []
    return [f"{os.path.relpath(path, moddir)}:{ln}: [{rule}] {msg}. The module's tests were not run again: that test "
            "would hang the run until the budget kills it" for path, ln, _lvl, rule, msg in found if rule in HANGS]


# ── a copy of a database that has a server attached (the project's own): createdb -T refuses, a dump does not ──
def dump_copy(src_db, new_db):
    """pg_dump | pg_restore into a new database; False (and nothing left behind) when it fails."""
    if subprocess.run(["createdb", new_db], capture_output=True).returncode:
        return False
    dump = subprocess.Popen(["pg_dump", "-Fc", "--no-owner", src_db], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    rest = subprocess.run(["pg_restore", "--no-owner", "-d", new_db], stdin=dump.stdout, capture_output=True)
    dump.stdout.close()
    if dump.wait() or rest.returncode not in (0, 1):  # 1: warnings only (an extension owned by another role)
        drop(new_db)
        return False
    return True


# ── modules of OTHER projects left half done in the template (to upgrade / to install, their code in no addons folder
# here): Odoo logs "Some modules have inconsistent states" as an ERROR on every install, and try read it as the
# module's own failure (every try of a build failed) ──
def broken_others(sb, park=False):
    """-> names of the modules installed / to upgrade / to install in sb.db whose code is in none of the addons
    folders, other than the module itself and what it depends on. park=True (a throwaway copy only): they are marked
    uninstalled there, so the install neither tries them nor logs an error for them."""
    rows = live.psql(sb.db, "select name from ir_module_module where state in ('installed', 'to upgrade', 'to install')")
    if not rows:
        return []
    dirs = (sb.paths or "").split(",") + [os.path.join(sb.src, "odoo", "addons"), os.path.join(sb.src, "addons")]
    deps = _needs(sb.db, sb.moddir)
    out = [n for n in rows.split() if re.fullmatch(r"\w+", n) and n != sb.mod and n not in deps
           and not any(os.path.isfile(os.path.join(d, n, "__manifest__.py")) for d in dirs if d)]
    if out and park:
        live.psql(sb.db, "update ir_module_module set state = 'uninstalled' where name in (%s)"
                  % ", ".join(f"'{n}'" for n in out))
        sb.parked = True
    return out


def _needs(db, moddir):
    """Every module the module depends on: its manifest, then the dependency rows of the database."""
    try:
        deps = ast.literal_eval(open(os.path.join(moddir, "__manifest__.py")).read()).get("depends") or []
    except (OSError, ValueError, SyntaxError, AttributeError):
        deps = []
    deps = [d for d in deps if isinstance(d, str) and re.fullmatch(r"\w+", d)]
    if not deps:
        return set()
    rows = live.psql(db, "with recursive d(name) as (select unnest(array[%s]::varchar[]) union select dep.name::varchar "
                         "from ir_module_module_dependency dep join ir_module_module m on m.id = dep.module_id "
                         "join d on d.name = m.name) select name from d" % ", ".join(f"'{d}'" for d in deps))
    return set(deps) | set((rows or "").split())


def broken_note(sb):
    b = list(dict.fromkeys(sb.broken))              # once each: a list gathered twice said "10 modules" for 5 names
    names = ", ".join(b[:12]) + (f" and {len(b) - 12} more" if len(b) > 12 else "")
    one = len(b) == 1
    return (f"the database has {len(b)} module{'' if one else 's'} that {'is' if one else 'are'} broken and unrelated "
            f"to yours: {names} (their code is not on the addons path); they do not block your module"
            + ("; marked uninstalled in this throwaway copy only, the template is untouched"
               if getattr(sb, "parked", False) else ""))


# ── the first failure inline: the one-line problems left the model guessing what the assertion said, and it opened
# the report file to find out (26 times in 10 builds; the report only lists what ran). The whole failure behind the
# first problem that has one (traceback tail, assertion, install error lines) comes with the answer, short ──
BLOCKS = {}     # problem line -> the whole failure it sums up (log record / traceback / Hoot message)
INLINE = 24     # lines of it shown (plus a title line)
INLINE_CHARS = 1500     # and characters: the MCP answer is cut at 3000 (mcp_server.MAX_OUT), the notes come after


def first_failure(probs):
    """-> the lines to print under the problems: the first one's whole failure, its first two lines and its tail."""
    block = next((b for p in probs for b in (BLOCKS.get(p), BLOCKS.get(p.split(": ", 1)[-1])) if b), "")
    lines = [ln.rstrip()[:200] for ln in RECORD.sub("", block.strip()).splitlines() if ln.strip()]
    if not lines:
        return []
    head, tail, left = lines[:2], [], INLINE_CHARS - sum(map(len, lines[:2]))
    for ln in reversed(lines[2:]):                    # the tail: where it broke and what was raised
        if len(tail) >= INLINE - 3 or left < len(ln):
            break
        tail.insert(0, ln)
        left -= len(ln)
    cut = len(lines) - len(head) - len(tail)
    return ["  the first failure in full:"] + ["    " + ln for ln in head + ([f"... ({cut} lines cut)"] if cut else []) + tail]


def hung_job(text, moddir):
    """A scheduled job try stopped at its own limit (try_smoke_user.run_limited) -> the problem line, with the
    deepest frame in the module when the stack had one."""
    said = re.findall(r"JobTimeoutError: (.+)", text)[-1].strip()
    mine = [f for f in FRAME.findall(text) if f[0].startswith(moddir + os.sep)]
    at = f", at {os.path.relpath(mine[-1][0], os.path.dirname(moddir))}:{mine[-1][1]} ({mine[-1][2]})" if mine else ""
    return f"{said}{at}; batch it (limit + _commit_progress / a cursor of ids) or narrow its domain"
