"""What is on this machine, for the installer and `odoo-agent init`, so install needs as little
configuration as possible. Read only: it looks at folders, runs `psql -l` and tries a few pythons, never writes.

  agents()            Claude Code / Codex / Antigravity CLI that are installed, with their config folders
  checkouts()         Odoo source checkouts (a folder holding odoo-bin) under the usual roots
  python_for(src)     a python that has Odoo's dependencies (venvs near the checkout first)
  databases()         Postgres databases (psql -l), scratch<NN> and the Odoo version of each
  projects(src)       folders inside a checkout that hold custom modules (a repo of the user's own)
  history_runs()      the odoo-bin runs in the shell history (addons, -d, -p, -u), oldest first
  config() / save_config(c)   ~/.config/odoo-agent/config.json: the Odoo checkout chosen per version (the one
                      file this module writes, and only when the installer or init is told to)
"""
import functools
import glob
import os
import re
import shutil
import subprocess

from . import project

SKIP = {"node_modules", "snap", "venv", ".venv", "site-packages", "__pycache__", "filestore", "Downloads"}


def home(*parts):
    return os.path.join(os.path.expanduser("~"), *parts)


def agy_home():
    """The Antigravity CLI's own home: the snap sets HOME to ~/snap/antigravity-cli/common (snap.yaml), so its
    global config is <that>/.gemini/config, not ~/.gemini/config. None when it is not installed."""
    snap = home("snap", "antigravity-cli", "common")
    if os.path.isdir(snap):
        return snap
    exe = shutil.which("agy")
    if exe and "/snap/" not in os.path.realpath(exe) and not os.path.realpath(exe).endswith("/snap"):
        return home()
    return None


def agents():
    """[(name, config folder)] for the agents installed here."""
    out = []
    if shutil.which("claude") or os.path.isdir(home(".claude")):
        out.append(("Claude Code", home(".claude")))
    if shutil.which("codex") or os.path.isdir(home(".codex")):
        out.append(("Codex", home(".codex")))
    a = agy_home()
    if a:
        out.append(("Antigravity CLI", os.path.join(a, ".gemini", "config")))
    return out


def is_checkout(d):
    return bool(d) and os.path.isfile(os.path.join(d, "odoo-bin")) and os.path.isfile(os.path.join(d, "odoo", "release.py"))


@functools.lru_cache(None)
def checkouts(roots=None):
    """Odoo checkouts: folders with odoo-bin and odoo/release.py, up to 3 levels under the usual roots, plus the ones
    found anywhere else: chosen by hand (config.json) or started from the shell history (`cd X && ./odoo-bin`)."""
    found = {d for d in [*config().get("odoo", {}).values(), *(r["src"] for r in history_runs())] if is_checkout(d)}
    roots = roots or (home(), "/opt", "/srv", "/usr/local/src")
    for root in roots:
        if not os.path.isdir(root):
            continue
        base = root.rstrip(os.sep).count(os.sep)
        for d, dirs, files in os.walk(root):
            if "odoo-bin" in files and is_checkout(d):
                found.add(d)
                dirs[:] = []                 # nothing below a checkout is another checkout
                continue
            if d.count(os.sep) - base >= 3:
                dirs[:] = []
            else:
                dirs[:] = [x for x in dirs if not x.startswith(".") and x not in SKIP]
    return tuple(sorted(found, key=lambda s: (project.odoo_version(s), s)))


def enterprise_dir(src):
    """The enterprise addons folder of a checkout (web_enterprise inside), relative, or ''. Inside the checkout, else a
    sibling (~/workspace/odoo19_enterprise next to ~/workspace/odoo_19) as '../odoo19_enterprise': the one named with
    this version's number, or the only one there."""
    for d in sorted(glob.glob(os.path.join(src, "*", "web_enterprise"))):
        return os.path.basename(os.path.dirname(d))
    sib = sorted(os.path.dirname(d) for d in glob.glob(os.path.join(os.path.dirname(src), "*", "web_enterprise")))
    nn = project.odoo_version(src).split(".")[0]
    mine = [d for d in sib if nn in re.findall(r"\d+", os.path.basename(d))] or \
        (sib if len(sib) == 1 and not re.search(r"\d", os.path.basename(sib[0])) else [])
    return os.path.join("..", os.path.basename(mine[0])) if mine else ""


OK_DEPS = "import psycopg2, lxml, werkzeug, babel, dateutil"


@functools.lru_cache(None)
def _has_deps(py):
    try:
        return subprocess.run([py, "-c", OK_DEPS], capture_output=True, stdin=subprocess.DEVNULL, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _python_places(src, extra=()):
    near = [os.path.join(src, v, "bin", "python") for v in ("venv", ".venv", "env")] + \
        [os.path.join(os.path.dirname(src), v, "bin", "python") for v in ("venv", ".venv", "env")] if src else []
    usual = sorted(glob.glob(home("*venv*", "bin", "python"))) + sorted(glob.glob(home(".virtualenvs", "*", "bin", "python"))) \
        + sorted(glob.glob(home(".pyenv", "versions", "*", "bin", "python")))
    # conda environments, an Odoo-named one first: without them the base anaconda on the PATH was taken (it lacked
    # Odoo 20's packages) although an `odoo20` environment had them all
    conda = sorted((p for root in ("anaconda3", "miniconda3", "miniforge3", "mambaforge", ".conda")
                    for p in glob.glob(home(root, "envs", "*", "bin", "python"))),
                   key=lambda p: ("odoo" not in p.lower(), p))
    runs = [r["python"] for r in reversed(history_runs()) if r["python"] and r["src"] == src] if src else []
    return [*extra, *runs, *near, *usual, *conda, shutil.which("python3") or ""]


def python_for(src, extra=()):
    """A python with Odoo's dependencies: given ones, venvs in / next to the checkout, the usual venv folders, then
    the system python. '' when none has them."""
    for py in _python_places(src, extra):
        if py and os.access(py, os.X_OK) and _has_deps(py):
            return py
    return ""


def pythons(src=""):
    """Every python found the same way that has Odoo's dependencies (the panel's choice list), each once."""
    seen, out = set(), []
    for py in _python_places(src):
        real = os.path.realpath(py) if py else ""
        if py and real not in seen and os.access(py, os.X_OK) and _has_deps(py):
            seen.add(real)
            out.append(py)
    return out


def resolve_python(path):
    """A picked path -> its interpreter: a venv folder (/home/x/venv -> its bin/python3 or bin/python), a bin folder, or
    the interpreter itself. '' when there is none."""
    p = os.path.abspath(os.path.expanduser(path or ""))
    if os.path.isfile(p):
        return p if os.access(p, os.X_OK) else ""
    for rel in ("bin/python3", "bin/python", "python3", "python"):
        c = os.path.join(p, rel)
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return ""


@functools.lru_cache(None)
def db_names():
    """The databases psql can list (one call); () without psql or a server."""
    if not shutil.which("psql"):
        return ()
    try:
        r = subprocess.run(["psql", "-lqtA"], capture_output=True, stdin=subprocess.DEVNULL, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ()
    names = [ln.split("|")[0] for ln in r.stdout.splitlines() if ln and "|" in ln]
    return tuple(n for n in names if n and n not in ("postgres", "template0", "template1"))


@functools.lru_cache(None)
def databases():
    """{db name: Odoo major ('19') or ''}: one psql call per database (a few seconds for 50)."""
    out = {}
    for n in db_names():
        try:
            v = subprocess.run(["psql", "-qtA", "-d", n, "-c",
                                "select latest_version from ir_module_module where name='base'"],
                               capture_output=True, stdin=subprocess.DEVNULL, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            v = ""
        m = re.match(r"(?:saas~)?(\d+)\.", v)
        out[n] = m.group(1) if m else ""
    return out


def installed(db, names):
    """How many of these modules are installed in db."""
    if not names:
        return 0
    lst = ",".join("'" + re.sub(r"[^\w]", "", n) + "'" for n in names)
    try:
        r = subprocess.run(["psql", "-qtA", "-d", db, "-c",
                            f"select count(*) from ir_module_module where state='installed' and name in ({lst})"],
                           capture_output=True, stdin=subprocess.DEVNULL, text=True, timeout=5)
        return int(r.stdout.strip() or 0)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return 0


def modules_in(path):
    """Module folders directly inside path (a __manifest__.py in each)."""
    return sorted(os.path.basename(os.path.dirname(m)) for m in glob.glob(os.path.join(path, "*", "__manifest__.py")))


def projects(src):
    """Folders of the user's own modules inside a checkout, never the core / enterprise trees: a git repo holding
    modules (my_project/my_repo) up to 2 levels down, else a plain folder of modules one level down."""
    core = {"odoo", "addons", "doc", "debian", "setup", enterprise_dir(src)}
    repo = lambda q: os.path.exists(os.path.join(q, ".git")) and modules_in(q)   # noqa: E731
    out = []
    for top in sorted(os.listdir(src)):
        p = os.path.join(src, top)
        if top in core or top.startswith(".") or not os.path.isdir(p):
            continue
        subs = [os.path.join(p, x) for x in sorted(os.listdir(p)) if not x.startswith(".")]
        repos = [q for q in subs if os.path.isdir(q) and repo(q)]
        out += repos or ([p] if modules_in(p) else [])
    return out


def _depends(manifest):
    import ast
    try:
        return ast.literal_eval(open(manifest, encoding="utf-8").read()).get("depends", [])
    except (OSError, ValueError, SyntaxError, AttributeError):
        return []


@functools.lru_cache(None)
def _module_dirs(src):
    """{module: [folders holding it]} for the non-core trees of a checkout, up to 4 levels down."""
    core = {os.path.join(src, x) for x in ("odoo", "addons", "doc", "debian", "setup", enterprise_dir(src)) if x}
    out = {}
    base = src.count(os.sep)
    for d, dirs, files in os.walk(src):
        if d in core:
            dirs[:] = []
            continue
        if "__manifest__.py" in files:
            out.setdefault(os.path.basename(d), []).append(os.path.dirname(d))
            dirs[:] = []
            continue
        dirs[:] = [] if d.count(os.sep) - base >= 4 else [x for x in dirs if not x.startswith(".") and x not in SKIP]
    return out


def dep_folders(src, root):
    """Folders outside root that hold modules root's modules depend on (transitively), nearest first: they must be
    on the addons path too (a shared folder of the checkout, an OCA repository)."""
    core = set()
    for x in ("odoo/addons", "addons", enterprise_dir(src)):
        if x:
            core |= set(modules_in(os.path.join(src, x)))
    where, have, todo, out = _module_dirs(src), set(modules_in(root)), list(modules_in(root)), []
    seen = set(todo)
    while todo:
        m = todo.pop()
        folder = root if m in have else None
        man = os.path.join(folder or "", m, "__manifest__.py") if folder else None
        if not man:
            cands = sorted(where.get(m, []), key=lambda f: (os.path.dirname(f) != os.path.dirname(root), len(f)))
            if not cands:
                continue
            folder = cands[0]
            man = os.path.join(folder, m, "__manifest__.py")
            if folder != root and folder not in out:
                out.append(folder)
        for dep in _depends(man):
            if dep not in seen and dep not in core:
                seen.add(dep)
                todo.append(dep)
    return out


def installed_folders(src, root, db):
    """Folders outside core and root that hold modules installed in db: Odoo needs them on the addons path too
    (an OCA repository next to the project). One psql call."""
    try:
        r = subprocess.run(["psql", "-qtA", "-d", db, "-c", "select name from ir_module_module where state='installed'"],
                           capture_output=True, stdin=subprocess.DEVNULL, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return []
    core = set(modules_in(root))
    for x in ("odoo/addons", "addons", enterprise_dir(src)):
        if x:
            core |= set(modules_in(os.path.join(src, x)))
    where, out = _module_dirs(src), []
    for m in r.stdout.split():
        if m in core:
            continue
        cands = sorted(where.get(m, []), key=lambda f: (os.path.dirname(f) != os.path.dirname(root), len(f)))
        if cands and cands[0] not in out:
            out.append(cands[0])
    return out


# ── the user's own odoo-bin runs and the machine config ──
def history_runs():
    """[{line, addons: [raw entries], db, port, update, dev, src, python}] for every odoo-bin run in ~/.bash_history and
    ~/.zsh_history, oldest first. src = the checkout it ran in (`cd X && ./odoo-bin`, `X/odoo-bin`) when the line says;
    relative addons entries are read from it. A run with -c (or none of the options: Odoo then reads ~/.odoorc) takes
    the addons path, database and port its config file gives."""
    import shlex
    out = []
    for f in (home(".bash_history"), home(".zsh_history")):
        try:
            lines = open(f, encoding="utf-8", errors="ignore").read().splitlines()
        except OSError:
            continue
        for ln in lines:
            ln = re.sub(r"^: \d+:\d+;", "", ln)                   # zsh extended history
            if "odoo-bin" not in ln or " shell" in ln:
                continue
            try:
                words = shlex.split(re.split(r"&&|;", ln)[-1])
            except ValueError:
                continue
            run = {"line": ln.strip(), "addons": [], "db": "", "port": "", "update": "", "dev": "", "src": "", "python": ""}
            conf = ""
            it = iter(words)
            for w in it:
                key, eq, val = w.partition("=")
                if key in ("--addons", "--addons-path"):
                    run["addons"] = [a for a in (val if eq else next(it, "")).split(",") if a.strip()]
                elif key in ("-d", "--database"):
                    run["db"] = val if eq else next(it, "")
                elif key in ("-p", "--http-port", "--xmlrpc-port"):
                    run["port"] = val if eq else next(it, "")
                elif key in ("-u", "--update"):
                    run["update"] = val if eq else next(it, "")
                elif key == "--dev":
                    run["dev"] = val if eq else next(it, "")
                elif key in ("-c", "--config"):
                    conf = val if eq else next(it, "")
            cds = re.findall(r"(?:^|&&|;)\s*cd\s+(\"[^\"]+\"|'[^']+'|\S+)", ln)
            cwd = os.path.expanduser(cds[-1].strip("'\"")) if cds else ""
            exe = next((w for w in words if w.endswith("odoo-bin")), "")
            src = os.path.normpath(os.path.join(cwd, os.path.expanduser(os.path.dirname(exe)))) if exe else ""
            run["src"] = src if os.path.isabs(src) and is_checkout(src) else ""
            m = re.search(r"(\S+)/bin/activate\b", ln)
            py = os.path.join(m.group(1), "bin", "python") if m else next(
                (words[i - 1] for i, w in enumerate(words) if w == exe and i and re.search(r"python[\d.]*$", words[i - 1])), "")
            py = os.path.join(cwd, os.path.expanduser(py)) if py and "/" in py else ""
            run["python"] = py if os.path.isabs(py) else ""
            if conf or not (run["addons"] or run["db"]):
                c = _conf(os.path.join(cwd, os.path.expanduser(conf)) if conf else
                          next((x for x in (home(".odoorc"), home(".openerp_serverrc")) if os.path.isfile(x)), ""))
                for k in ("addons", "db", "port"):
                    run[k] = run[k] or c.get(k, run[k])
            out.append(run)
    return out


def _conf(path):
    """{addons, db, port} of an Odoo config file ([options] addons_path, db_name, http_port), {} when unreadable."""
    import configparser
    c = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        c.read(path, encoding="utf-8")
    except (configparser.Error, OSError, UnicodeDecodeError):
        return {}
    if not c.has_section("options"):
        return {}
    o = c["options"]
    val = lambda k: (o.get(k) or "").strip() if (o.get(k) or "").strip() not in ("False", "None") else ""  # noqa: E731
    return {"addons": [a.strip() for a in val("addons_path").split(",") if a.strip()], "db": val("db_name"),
            "port": val("http_port") or val("xmlrpc_port")}


def runs_for(src, root):
    """The history runs whose addons path holds root (relative entries read from src), oldest first."""
    rel = os.path.relpath(root, src).rstrip("/")
    hits = []
    for r in history_runs():
        ents = [a.strip().rstrip("/") for a in r["addons"]]
        if r["src"] and r["src"] != src:                  # a run of another checkout: its relative entries are not ours
            ents = [os.path.join(r["src"], os.path.expanduser(e)) for e in ents]
        if any(e == rel or os.path.abspath(os.path.join(src, os.path.expanduser(e))) == root for e in ents):
            hits.append(r)
    return hits


def guess_major(path):
    """The Odoo major ('17') most of path's module manifests name in their version ('17.0.1.0.0'), else ''."""
    import collections
    seen = collections.Counter()
    for m in modules_in(path):
        try:
            v = open(os.path.join(path, m, "__manifest__.py"), encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        hit = re.search(r"""['"]version['"]\s*:\s*['"](\d+)\.0\.""", v)
        if hit and 8 <= int(hit.group(1)) <= 40:
            seen[hit.group(1)] += 1
    return seen.most_common(1)[0][0] if seen else ""


def is_core(path):
    """A checkout's own trees (odoo/addons, addons) or an enterprise folder: never a project of the user."""
    p = path.rstrip(os.sep)
    return (os.path.basename(p) == "addons" and (is_checkout(os.path.dirname(p)) or is_checkout(os.path.dirname(os.path.dirname(p)))))\
        or os.path.isfile(os.path.join(p, "web_enterprise", "__manifest__.py"))


def run_folders():
    """{folder: Odoo major or ''}: the module folders on the addons path of the user's own runs (shell history, its
    odoo.conf), wherever they are on disk; the checkout trees left out. Major = the checkout the run started in."""
    out = {}
    for r in history_runs():
        for e in r["addons"]:
            e = os.path.expanduser(e.strip())
            bases = [r["src"]] if r["src"] else list(checkouts()) if not os.path.isabs(e) else [""]
            full = next((os.path.normpath(os.path.join(b, e)) for b in bases if os.path.isdir(os.path.join(b, e))), "")
            if not full or full in out or is_core(full) or not modules_in(full):
                continue
            src = project.find_source(full) or r["src"]
            out[full] = project.odoo_version(src).split(".")[0] if src else guess_major(full)
    return out


# ── docker: the source is in the image, the project folders are bind mounts ──
COMPOSE = ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")


def compose_volumes(fn):
    """([(host folder, container path)], Odoo major of its odoo image or '') of a compose file: the bind mounts in the
    short (`- ./custom:/mnt/extra-addons:ro`) and long (`source:` / `target:`) forms; named volumes left out. Plain line
    parsing, no YAML library."""
    try:
        lines = open(fn, encoding="utf-8", errors="ignore").read().splitlines()
    except OSError:
        return [], ""
    base = os.path.dirname(fn)
    host = lambda h: os.path.normpath(os.path.join(base, os.path.expanduser(h))) if h[:1] in (".", "/", "~") else ""  # noqa: E731
    out, src = [], ""
    for ln in lines:
        s = ln.split(" #")[0].strip().lstrip("-").strip().strip("'\"")
        m = re.match(r"([^:\s]+):(/[^:\s]*)(?::\w+)?$", s)
        if m and host(m.group(1)):
            out.append((host(m.group(1)), m.group(2)))
            continue
        m = re.match(r"(source|target):\s*['\"]?([^'\"\s]+)", s)
        if m and m.group(1) == "source":
            src = host(m.group(2))
        elif m and src:
            out.append((src, m.group(2)))
            src = ""
    major = next((m.group(1) for m in (re.search(r"image:\s*['\"]?(?:\S*/)?odoo:(\d+)", ln) for ln in lines) if m), "")
    return out, major


def docker_addons(folder):
    """{host folder: Odoo major or ''}: the addons mounts (container path with 'addons', or a host folder of modules)
    of the compose file in folder or in a parent up to 2 levels up; {} without one."""
    d = os.path.abspath(folder)
    for _ in range(3):
        for c in COMPOSE:
            if os.path.isfile(os.path.join(d, c)):
                vols, major = compose_volumes(os.path.join(d, c))
                return {h: major for h, t in vols if os.path.isdir(h) and ("addons" in t or modules_in(h))}
        d = os.path.dirname(d)
    return {}


@functools.lru_cache(None)
def compose_folders(roots=None):
    """{host folder: major}: the addons mounts of every compose file up to 3 levels under the usual roots."""
    out = {}
    for root in roots or (home(), "/opt", "/srv"):
        if not os.path.isdir(root):
            continue
        base = root.rstrip(os.sep).count(os.sep)
        for d, dirs, files in os.walk(root):
            if any(c in files for c in COMPOSE):
                for h, major in docker_addons(d).items():
                    out.setdefault(h, major)
            dirs[:] = [] if d.count(os.sep) - base >= 3 else [x for x in dirs if not x.startswith(".") and x not in SKIP]
    return out


def docker_db(folder):
    """db_name of an odoo.conf in folder, a sub-folder of it (config/) or its parent, only when a database of that name
    exists on this host (a container's own database often does not); '' otherwise. Its addons_path is never used: it
    holds container paths."""
    for d in (folder, os.path.dirname(os.path.abspath(folder))):
        for f in sorted(glob.glob(os.path.join(d, "*.conf")) + glob.glob(os.path.join(d, "*", "*.conf"))):
            db = _conf(f).get("db")
            if db and db in db_names():
                return db
    return ""


def config():
    try:
        import json
        return json.load(open(home(".config", "odoo-agent", "config.json")))
    except (OSError, ValueError):
        return {}


def save_config(c):
    import json
    os.makedirs(home(".config", "odoo-agent"), exist_ok=True)
    json.dump(c, open(home(".config", "odoo-agent", "config.json"), "w"), indent=2)
    checkouts.cache_clear()                    # a checkout chosen by hand is one of them from now on


def checkout_for(major):
    """The checkout for an Odoo major version: the one the user chose (config), else the only / first one found."""
    chosen = config().get("odoo", {}).get(str(major))
    if chosen and os.path.exists(os.path.join(chosen, "odoo-bin")):
        return chosen
    return next((s for s in checkouts() if project.odoo_version(s).split(".")[0] == str(major)), "")
