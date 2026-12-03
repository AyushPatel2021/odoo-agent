"""Where am I: the Odoo checkout, its version, the project card, and the addons roots to index."""
import glob
import os
import re
import subprocess
import time

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


MOVED_NOTE = "_moved-to-config.md"


def cards_dir():
    """The project cards: $ODOO_AGENT_CARDS, else ~/.config/odoo-agent/projects (outside the repo: a new zip or clone
    of the tool keeps them). Cards an older version kept in <repo>/projects are moved there once."""
    if os.environ.get("ODOO_AGENT_CARDS"):
        return os.environ["ODOO_AGENT_CARDS"]
    new = os.path.join(os.path.expanduser("~"), ".config", "odoo-agent", "projects")
    # inside a snap (Antigravity) ~ is the snap's own home: a move there would hide the cards from the host
    if _moved.get(new) is None and not os.environ.get("SNAP"):
        _moved[new] = move_old_cards(os.path.join(REPO, "projects"), new)
    return new                                       # made by the one that writes a card (a dry run writes nothing)


_moved = {}


def move_old_cards(old, new):
    """Move the cards (and their .bak) of old into new when new holds no card yet; never overwrite one there. A note in
    old says where they went. -> the file names moved."""
    mine = lambda d: [f for f in sorted(os.listdir(d)) if (f.endswith(".md") or f.endswith(".md.bak"))  # noqa: E731
                      and not f.startswith("_")] if os.path.isdir(d) else []
    todo = mine(old)
    if not todo or any(f.endswith(".md") for f in mine(new)):
        return []
    import shutil
    os.makedirs(new, exist_ok=True)
    done = []
    for f in todo:
        if not os.path.exists(os.path.join(new, f)):
            try:
                shutil.move(os.path.join(old, f), os.path.join(new, f))
                done.append(f)
            except OSError:                          # another process moved it first
                pass
    if done:
        try:
            open(os.path.join(old, MOVED_NOTE), "w").write(
                f"<!-- the project cards moved to {new} (odoo-agent keeps them outside the repo now) -->\n")
        except OSError:
            pass
    return done


def _source_above(start):
    d = os.path.abspath(start)
    while d != "/":
        b = os.path.join(d, "odoo-bin")
        if os.path.exists(b):
            # a link to the real one (~/workspace/20/odoo-bin -> 20/odoo/odoo-bin): the checkout is where it points;
            # the link's folder has no odoo/release.py and every project beside it read as Odoo '?'
            real = os.path.dirname(os.path.realpath(b))
            return real if os.path.islink(b) and os.path.isfile(os.path.join(real, "odoo", "release.py")) else d
        d = os.path.dirname(d)
    return None


def find_source(start):
    """The Odoo checkout = nearest parent directory holding odoo-bin."""
    if _source_above(start):
        return _source_above(start)
    # a project kept outside the checkout (/opt/custom-addons): its card names the checkout (source:)
    card = _find_card(os.path.abspath(start))
    s = card[0].get("source", "") if card else ""
    if s and os.path.exists(os.path.join(s, "odoo-bin")):
        return s
    # no checkout above and no card (a module folder anywhere): `odoo-check --source <checkout>`, else the checkout
    # chosen for the module's version (manifest '20.0.1.0.0' -> config.json odoo.20). Outside a project every version
    # check was skipped, and the user had nothing to point it at
    s = os.environ.get("ODOO_AGENT_SOURCE", "")
    if s:
        return os.path.abspath(os.path.expanduser(s)) if os.path.exists(os.path.join(os.path.expanduser(s), "odoo-bin")) else None
    return _configured_source(os.path.abspath(start))


def _configured_source(start):
    """The checkout config.json names for the Odoo major of the module at / above / right under `start`."""
    mans = []
    d = start if os.path.isdir(start) else os.path.dirname(start)
    for _ in range(4):                                     # the module of a file a few folders down
        mans.append(os.path.join(d, "__manifest__.py"))
        d = os.path.dirname(d)
    if os.path.isdir(start):                               # a folder of modules
        mans += sorted(os.path.join(start, x, "__manifest__.py") for x in os.listdir(start))[:50]
    for m in mans:
        try:
            v = re.search(r"""['"]version['"]\s*:\s*['"](\d+)\.\d""", open(m, encoding="utf-8").read())
        except OSError:
            continue
        if v:
            from . import detect                           # (detect imports this module)
            s = (detect.config().get("odoo") or {}).get(v.group(1), "")
            return s if s and os.path.exists(os.path.join(s, "odoo-bin")) else None
    return None


def odoo_version(src):
    """'19.0' from odoo/release.py (no import: the tool runs with any python)."""
    try:
        txt = open(os.path.join(src, "odoo", "release.py")).read()
        m = re.search(r"version_info\s*=\s*\(([^)]*)\)", txt)
        return ".".join(p.strip().strip("'\"") for p in m.group(1).split(",")[:2]).replace("'saas~", "saas-")
    except (OSError, AttributeError, TypeError):
        return "?"


def major(src):
    v = odoo_version(src) if src else "?"
    return int(float(v)) if re.match(r"^\d+(\.\d+)?$", v) else 0


def parse_card(fn):
    text = open(fn, encoding="utf-8").read()
    return parse_card_text(text)[0], fn, text


def parse_card_text(text):
    """(header dict, body): header = `key: value` lines up to the first blank line."""
    head, _sep, body = text.partition("\n\n")
    return dict(re.findall(r"^(\w+):\s*(.*)$", head, re.M)), body


def _session_file(sid):
    import tempfile
    return os.path.join(tempfile.gettempdir(), f"odoo-agent-session-{re.sub(r'[^A-Za-z0-9_-]', '', sid)[:60]}.json")


def session_cwd():
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if not sid and os.environ.get("ODOO_AGENT_FROM_SNAP"):
        # Antigravity's shell starts in the checkout and passes no session id: the folder of its latest session;
        # `query` from there said "not inside a project folder"
        sid = "agy-latest"
        try:
            if time.time() - os.path.getmtime(_session_file(sid)) > 6 * 3600:
                return None
        except OSError:
            return None
    try:
        import json
        return json.load(open(_session_file(sid))).get("cwd") if sid else None
    except (OSError, ValueError):
        return None


def is_oca(path):
    """A module of an OCA repository (its manifest's author names the OCA): it follows OCA's own conventions
    (oca-gen-addon-readme writes static/description/index.html, the template keeps installable, each module keeps its
    original author, `maintainers` is a manifest key)."""
    d = os.path.abspath(path if os.path.isdir(path) else os.path.dirname(path))
    for _ in range(4):
        man = os.path.join(d, "__manifest__.py")
        if os.path.isfile(man):
            try:
                return "Odoo Community Association" in open(man, encoding="utf-8", errors="ignore").read()
            except OSError:
                return False
        d = os.path.dirname(d)
    return False


def find_card(cwd):
    """Project card whose `path:` contains cwd (longest match), else the card of this agent session's folder
    (run from the Odoo root, the project is still known). Header = `key: value` lines up to the first blank."""
    cwd = scoped(cwd)
    best = _find_card(cwd)
    alt = None if best else session_cwd()
    return best or (_find_card(alt) if alt and alt != cwd else None)


def cards_under(src):
    """Project cards whose path is inside this Odoo checkout (a plain core checkout has none)."""
    return [fn for fn in glob.glob(os.path.join(cards_dir(), "*.md"))
            if parse_card(fn)[0].get("path", "").startswith(src.rstrip(os.sep) + os.sep)]


def _find_card(cwd):
    best = None
    for fn in glob.glob(os.path.join(cards_dir(), "*.md")):
        card = parse_card(fn)
        path = card[0].get("path", "")
        if path and (cwd == path or cwd.startswith(path + os.sep)) and (not best or len(path) > len(best[0]["path"])):
            best = card
    return best


def module_dirs(root):
    """Odoo semantics: an addons root holds modules as DIRECT children (or is itself one module)."""
    if os.path.exists(os.path.join(root, "__manifest__.py")):
        return [root]
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    # hidden folders (.git, .venv) are never project code
    return [os.path.join(root, d) for d in names if not d.startswith(".") and os.path.exists(os.path.join(root, d, "__manifest__.py"))]


def resolve_roots(argv_path, card, cwd=None):
    """(src, roots). Order: -p, $ODOO_ADDONS_PATH, card addons:, else auto (core trees + the git root you are in)."""
    cwd = scoped(cwd or os.getcwd())
    src = find_source(cwd)
    ap = argv_path or os.environ.get("ODOO_ADDONS_PATH") or (card and src and card[0].get("addons"))
    if ap:
        roots = [os.path.abspath(os.path.join(src or cwd, os.path.expanduser(p))) for p in ap.split(",") if p.strip()]
        base = os.path.join(src, "odoo", "addons") if src else ""
        # Odoo always loads odoo/addons (base) itself, listed or not (odoo/modules/module.py initialize_sys_path)
        if base and os.path.isdir(base) and base not in roots:
            roots.insert(0, base)
        return src, roots
    if not src:
        raise SystemExit("odoo-agent: not inside an Odoo checkout (no odoo-bin above cwd) and no project card here: run "
                         "odoo-agent init in the project folder, or pass -p <addons_path>")
    roots = [os.path.join(src, "odoo", "addons"), os.path.join(src, "addons")]
    roots += sorted(p for p in glob.glob(os.path.join(src, "enterprise*")) if os.path.isdir(p))
    try:
        top = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True).stdout.strip()
    except OSError:
        top = ""
    if top and top != src and top.startswith(src + os.sep):
        roots.append(top)
    elif cwd != src and not any(cwd.startswith(r) for r in roots) and not hidden_under(cwd, src):
        roots.append(cwd)
    return src, [r for r in roots if os.path.isdir(r)]


def is_core(root, src):
    """The stock trees of the checkout: they only change on git pull."""
    return bool(src) and (root in (os.path.join(src, "odoo", "addons"), os.path.join(src, "addons"))
                          or (os.path.dirname(root) == src and os.path.basename(root).startswith("enterprise"))
                          # enterprise kept beside the checkout (~/odoo19_enterprise): still core, never "project"
                          or os.path.isfile(os.path.join(root, "web_enterprise", "__manifest__.py")))


def framework_dir(src):
    """The ORM/framework package (odoo/ inside the checkout), indexed as the pseudo-module 'odoo'."""
    d = os.path.join(src, "odoo") if src else None
    return d if d and os.path.isfile(os.path.join(d, "release.py")) else None


def rel(path, src):
    if not path:
        return "(database)"                       # Studio / manual fields have no source file
    return os.path.relpath(path, src) if src and path.startswith(src + os.sep) else path


def hidden_under(path, src):
    """True when `path` is (inside) a hidden folder of the checkout (.venv): a git repository there is
    still a project of its own, a bare hidden folder is not."""
    return src and path.startswith(src + os.sep) and any(p.startswith(".") for p in os.path.relpath(path, src).split(os.sep))


def scoped(cwd):
    """An agent session works on ITS folder: a command run after `cd ../other_project` in the same checkout still
    answers for the session's folder (when it was recorded), never for a sibling project it wandered into.
    Outside an agent session, or outside the checkout of the session's folder, cwd is kept."""
    home = session_cwd()
    if not home or not cwd or cwd == home or cwd.startswith(home.rstrip(os.sep) + os.sep):
        return cwd
    src = _source_above(cwd)                       # inside it: a project kept elsewhere is its own project
    return home if src and src == find_source(home) and os.path.isdir(home) else cwd


# ── per-folder settings from the card (the panel writes them) ──
# the card's `allow:` when it has none (panel > Permissions): servers, upgrades, try / test / screens and test records
# on; commit / push and creating / dropping databases off (they were on, and test records off)
DEFAULT_ALLOW = ("server", "upgrade", "copies", "testdata")


def allow_of(head):
    """The actions a card header allows: its `allow:` list (`none` = nothing), DEFAULT_ALLOW when it has no such line
    (or there is no card)."""
    raw = (head or {}).get("allow")
    if raw is None:
        return set(DEFAULT_ALLOW)
    return {x.strip().lower() for x in raw.split(",") if x.strip()} - {"none"}


def allowed(cwd):
    c = find_card(cwd)
    return allow_of(c[0] if c else None)


def card_list(cwd, key):
    """The card's comma list `key: a, b` as a set, None when the card has no such key (no card: None)."""
    c = find_card(cwd)
    if not c or key not in c[0]:
        return None
    return {x.strip().lower() for x in c[0][key].split(",") if x.strip()}


def agent_on(cwd):
    """False when the card turns odoo-agent off in this folder (`agent: off`). No card: on, unless odoo-agent is set to
    work only in folders with a card (`odoo-agent setup scope cards`, the panel's AI agents page)."""
    c = find_card(cwd)
    if not c:
        return scope_everywhere()
    return c[0].get("agent", "").strip().lower() != "off"


def tests_off(path):
    """The project that holds this path asks for no tests (its card's `tests: no`, asked by init)."""
    card = find_card(os.path.realpath(path or "."))
    return bool(card and card[0].get("tests", "").strip().lower() in ("no", "none", "off"))


def scope_everywhere():
    """odoo-agent works only in project folders with a card (default: the user turns it on per folder in the panel),
    or in every folder (`odoo-agent setup scope everywhere`). ODOO_AGENT_SCOPE overrides the saved choice (benchmark
    runs set everywhere)."""
    v = os.environ.get("ODOO_AGENT_SCOPE")
    if not v:
        from . import detect
        # a snapped agent with the host's bridge down sees no card and no config of the host: on, as before
        v = detect.config().get("scope", "everywhere" if os.environ.get("SNAP") else "cards")
    return v != "cards"


OFF_HERE = ("odoo-agent is off in this folder (no project card, or its card says agent: off). Answer without it, or, "
            "if the user wants it here, turn it on: `odoo-agent init` (no card yet) or `odoo-agent init --set agent=on`")


# the switch keys and their values (a list key takes several, comma separated); other keys are free text
CHOICES = {"agent": ("on", "off"), "tests": ("required", "no", "none", "off", "ask"),
           "browser_tests": ("ask", "always", "never"), "history": ("private", "none"),
           "depends": ("community", "community only", "enterprise")}
LISTS = {"allow": ("server", "upgrade", "copies", "newdb", "git", "testdata", "none"),
         "test_kinds": ("python", "hoot", "tour")}


# every key a card header may hold (the panel's, plus guidance / try_template / ui_login); `init --set` refuses others
CARD_KEYS = ("path", "source", "odoo", "addons", "db", "python", "port", "author", "website", "license", "depends",
             "tests", "test_kinds", "test_db", "browser_tests", "history", "agent", "allow", "rules",
             "guidance", "try_template", "ui_login", "db_user", "db_password", "db_host", "db_port")
# the project preferences an agent saves after asking the user (skills/odoo/SKILL.md); every other key (permissions,
# switches, the database) is the user's to set: an agent gave itself allow=upgrade,copies,server,newdb to install


def bad_value(key, value):
    """-> what is wrong with `key: value` for a switch key, else None (a typo would silently mean the default)."""
    v = (value or "").strip().lower()
    # the module identity Odoo's own lint test refuses (test_manifests): a website of odoo.com, Odoo S.A. as author (a
    # headless build saved its own guess website=https://www.odoo.com, and every module would then carry it)
    if key == "website" and v.rstrip("/") in ("https://www.odoo.com", "http://www.odoo.com", "https://odoo.com"):
        return "website: odoo.com is not this project's site (Odoo's own lint test fails on it): the author's own url"
    if key == "website" and v and not v.startswith("https://"):
        return f"website: {value} is no https:// url (Odoo's own lint test fails on it)"
    if key == "author" and v.startswith("odoo s"):
        return "author: Odoo S.A. is not the author of the user's module"
    if key in CHOICES and v not in CHOICES[key]:
        return f"{key}: {value} is not one of {', '.join(CHOICES[key])}"
    wrong = [x for x in (x.strip() for x in v.split(",")) if x and x not in LISTS.get(key, (x,))]
    return f"{key}: {', '.join(wrong)} unknown (use {', '.join(LISTS[key])})" if wrong else None


# ── the session's start for commands the agent runs in its shell: commits made before it are not its change. Only the
# MCP server knew it, so `odoo-agent verify` from the shell read a committed module with no git
# remote as all new and asked for fixes of untouched lines (an app icon nobody asked for) ──
def session_start_env():
    """Set ODOO_AGENT_SESSION_START from this agent session's record when it is not set."""
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if os.environ.get("ODOO_AGENT_SESSION_START") or not sid:
        return
    try:
        import json
        start = json.load(open(_session_file(sid))).get("start")
    except (OSError, ValueError):
        return
    if start:
        os.environ["ODOO_AGENT_SESSION_START"] = str(start)


# ── the tool's own version: git when the tool is a clone, else the stamp `git archive` fills in (a copy has no .git) ──
RELEASE = "0.1.0"                 # the release number (CHANGELOG.md); the build after it says which commit


def tool_version():
    """`0.1.0 (<commit> <date>)`: the release, then the commit and its date (a copy without .git: the stamp git
    archive filled in)."""
    r = subprocess.run(["git", "-C", REPO, "log", "-1", "--format=%h %cs"], capture_output=True, text=True)
    if r.returncode == 0 and r.stdout.strip():
        return f"{RELEASE} ({r.stdout.strip()})"
    try:
        stamp = open(os.path.join(REPO, "odoo_agent", "VERSION")).read().strip()
    except OSError:
        stamp = ""
    return f"{RELEASE} ({stamp})" if stamp and not stamp.startswith("$Format") else f"{RELEASE} (local)"


def guidance_light(cwd):
    """`guidance: light` on the project card (or ODOO_AGENT_GUIDANCE=light): for a strong model. The checks and their real
    findings stay; the steering written for small models goes. Off by default."""
    env = os.environ.get("ODOO_AGENT_GUIDANCE", "").strip().lower()
    if env:
        return env == "light"
    c = find_card(cwd)
    return bool(c) and c[0].get("guidance", "").strip().lower() == "light"


# ── the project's database login ──
PG_ENV = {"db_user": "PGUSER", "db_password": "PGPASSWORD", "db_host": "PGHOST", "db_port": "PGPORT"}


def db_login_env(cwd=None):
    """The card's database login (db_user / db_password / db_host / db_port) for every Odoo, psql and createdb the tool
    runs: Odoo leaves an unset login to libpq, which reads PGUSER / PGPASSWORD / PGHOST / PGPORT (sql_db.py
    connection_info_for). Without it a module was installed as the machine's default login while the request named
    another one, and upgrading it as that user failed (must be owner of table)."""
    try:
        card = find_card(cwd or os.getcwd())
    except Exception:  # noqa: BLE001  (a missing or unreadable card leaves the environment as it is)
        return
    for key, var in PG_ENV.items():
        value = (card[0].get(key) or "").strip() if card else ""
        if value:
            os.environ[var] = value


# ── the agent session's id for tools that are not given one: Antigravity's MCP server runs with no session id, so a
# tool that needs the session (its start, its saved requests) asks here ──
def agent_session_id():
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if sid:
        return sid
    try:
        import json
        path = _session_file("agy-latest")
        if time.time() - os.path.getmtime(path) > 6 * 3600:
            return None
        return json.load(open(path)).get("sid")
    except (OSError, ValueError):
        return None
