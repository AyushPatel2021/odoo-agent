"""odoo-agent init [folder]: set up a project in a short conversation (Enter keeps what it found).

It reads the checkout, your own odoo-bin runs in the shell history (the database, addons, port and module you use
for this folder), git and `psql`, then asks one thing at a time with that as the answer already filled in:
  1. the database: one of yours (from your runs, or one with this folder's modules installed) or a NEW one
  2. existing database: the addons path, port and main module (-u) from your last run
     new database: its name, demo data or not, and the new module to start with (made inside this folder, which
     goes on the addons path); the database is then created with a fresh install
  3. module identity (author, website, license: every new module's manifest uses them)
  4. tests (required or not, which database they run on, browser tests)
and writes ~/.config/odoo-agent/projects/<name>-<NN>.md (private, outside the repo; $ODOO_AGENT_CARDS overrides).

  --print            show the card it would write, ask nothing, write nothing
  --yes              take every default, no questions (scripts)
  --db NAME | --new-db NAME [--demo] [--module NAME] [--depends a,b]   answers given on the command line
  --odoo NN          the Odoo version of a folder outside every checkout (else asked, guessed from its manifests)
  --force            replace an existing card (kept as <card>.bak)
  --set key=value    change one line of this folder's card (what the agent saves after asking you once)
Reads the project; writes only the card, and for a new database the new module folder and the database."""
import collections
import glob
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys

from . import detect, project


def _git(path, *args):
    try:
        return subprocess.run(["git", "-C", path, *args], capture_output=True, stdin=subprocess.DEVNULL, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _rel(src, p):
    p = os.path.abspath(os.path.join(src, os.path.expanduser(p.strip())))
    return os.path.relpath(p, src) if p == src or p.startswith(src + os.sep) else p


class Ask:
    """One question at a time; Enter keeps the answer shown. Without a terminal (or --yes) every default is taken."""

    def __init__(self, live):
        self.live = live

    def text(self, q, default=""):
        if not self.live:
            return default
        try:
            a = input(f"{q}" + (f" [{default}]" if default else "") + ": ").strip()
        except EOFError:
            self.live = False
            return default
        return a or default

    def yes(self, q, default=True):
        a = self.text(q + (" [Y/n]" if default else " [y/N]")) if self.live else ""
        return default if not a else a.lower().startswith("y")

    def pick(self, q, options, default=1):
        """options: [(value, label)]; the answer is a number or a typed value."""
        if not self.live:
            return options[default - 1][0]
        print(q)
        for i, (_v, label) in enumerate(options, 1):
            print(f"  {i}) {label}")
        a = self.text("  choose", str(default))
        return options[int(a) - 1][0] if a.isdigit() and 1 <= int(a) <= len(options) else a


def _taken_ports(src):
    """Ports a running server uses, or another checkout's runs use (the card took 8069, the port of the user's
    running Odoo 20, for an Odoo 19 project)."""
    from . import live
    ports = {str(s["port"]) for s in live.servers() if s["port"]}
    return ports | {r["port"] for r in detect.history_runs() if r["port"] and r["src"] and r["src"] != src}


def _free_port(start=8069, src=""):
    taken = _taken_ports(src)
    for p in range(start, start + 50):
        if str(p) in taken:
            continue
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", p)):
                return str(p)
    return str(start)


def _alias_for(src):
    """A shell alias that goes to this checkout (alias odoo18='... cd ~/workspace/odoo18'), or ''."""
    for f in (detect.home(".bashrc"), detect.home(".bash_aliases"), detect.home(".zshrc")):
        try:
            text = open(f).read()
        except OSError:
            continue
        for name, body in re.findall(r"^\s*alias\s+([\w-]+)=['\"](.*)['\"]\s*$", text, re.M):
            if re.search(r"cd\s+(" + re.escape(src.replace(detect.home(), "~")) + "|" + re.escape(src) + r")/?\s*$", body):
                return name
    return ""


def _manifest_field(root, key):
    """The most common value of a manifest key among this folder's modules, never Odoo's own."""
    import ast
    vals = []
    for m in detect.modules_in(root):
        try:
            v = ast.literal_eval(open(os.path.join(root, m, "__manifest__.py"), encoding="utf-8").read()).get(key)
        except (OSError, ValueError, SyntaxError, AttributeError):
            continue
        if isinstance(v, str) and v.strip() and "odoo s.a" not in v.lower() and "odoo.com" not in v.lower():
            vals.append(v.strip())
    return collections.Counter(vals).most_common(1)[0][0] if vals else ""


def _identity_default(root, key, fallback="", fallback_from=""):
    """(suggested value, label suffix): the suggestion always says where it came from, so a company name taken from
    the folder's modules never looks like the tool's own default."""
    val = _manifest_field(root, key)
    if val:
        n = sum(1 for m in detect.modules_in(root) if val in open(os.path.join(root, m, "__manifest__.py"),
                                                                  encoding="utf-8", errors="ignore").read())
        return val, f" (used by {n} module(s) in this folder)"
    return fallback, (f" ({fallback_from})" if fallback and fallback_from else "")


def _guess_db(nn, mods):
    same = [d for d, v in detect.databases().items() if v == nn and not re.match(r"^(scratch|try_|uib|n1_)", d)]
    scored = sorted(((detect.installed(d, mods), d) for d in same), reverse=True)
    return [d for n, d in scored if n][:3]


def _demo_flag(nn, demo):
    """17-18 load demo data unless --without-demo=all; 19+ only with --with-demo (odoo/tools/config.py)."""
    if int(nn) >= 19:
        return ["--with-demo"] if demo else []
    return [] if demo else ["--without-demo=all"]


def conversation(path, argv):
    """-> (card file name, card text, actions [(what, fn)], notes) or (None, None, None, [why])."""
    def opt(k):
        return argv[argv.index(k) + 1] if k in argv and argv.index(k) + 1 < len(argv) else ""
    ask = Ask(sys.stdin.isatty() and "--yes" not in argv and "--print" not in argv)
    path = os.path.abspath(path)
    src = project.find_source(path)
    # outside the checkout: the card names it (also when an older card of this folder already did)
    source_key = src if src and not project._source_above(path) else ""
    if not src:                                      # a project folder outside the checkout: which Odoo?
        majors = sorted({v for s in detect.checkouts() for v in [project.odoo_version(s).split(".")[0]] if v.isdigit()},
                        key=int)            # a saas checkout ('saas~17') would crash key=int
        if not majors:
            return None, None, None, ["no Odoo checkout found on this machine (one elsewhere: odoo-agent setup odoo <version>"
                                      " <path>; none: clone one, then run ./install.sh)"]
        # the version its manifests or your runs name, not simply the latest checkout here
        mine = detect.guess_major(path) or detect.run_folders().get(path, "")
        want = opt("--odoo") or ask.text(f"Odoo version of this folder (it is outside every checkout; found {', '.join(majors)})",
                                         mine if mine in majors else majors[-1])
        src = detect.checkout_for(want)
        # an OCA repository is community code, tested on community: a checkout without Enterprise when there is one
        # (one near the repository: a community checkout beside the OCA clones);
        # none there: the usual checkout, without its Enterprise addons (below)
        if os.path.isdir(path) and any(project.is_oca(os.path.join(path, m)) for m in os.listdir(path)
                                       if os.path.isdir(os.path.join(path, m))):
            near = os.path.dirname(os.path.dirname(path.rstrip(os.sep)))
            plain = [c for c in detect.checkouts((near,)) if near != detect.home()
                     and project.odoo_version(c).split(".")[0] == str(want) and not detect.enterprise_dir(c)]
            src = plain[0] if plain else src
        if not src:
            return None, None, None, [f"no Odoo {want} checkout here (one elsewhere: odoo-agent setup odoo {want} <path>)"]
        source_key = src
    top = _git(path, "rev-parse", "--show-toplevel")
    # the project = its git repository: inside the checkout, or outside it when the repository holds the modules
    root = top if top and path.startswith(top) and (top.startswith(src + os.sep) or (source_key and detect.modules_in(top))) \
        else path
    if root == path and os.path.isfile(os.path.join(path, "__manifest__.py")):
        root = os.path.dirname(path)                 # run in a module folder: its parent is the addons folder
    if root == src:
        found = detect.projects(src)
        return None, None, None, [f"{root} is the Odoo checkout itself: run init in your project's folder"
                                  + (" (" + ", ".join(os.path.relpath(p, src) for p in found[:8]) + ")" if found else "")]
    own_git = os.path.exists(os.path.join(root, ".git"))
    version, ent = project.odoo_version(src), detect.enterprise_dir(src)
    if any(project.is_oca(os.path.join(root, m)) for m in (os.listdir(root) if os.path.isdir(root) else [])
           if os.path.isdir(os.path.join(root, m))):
        ent = ""                                       # OCA modules depend on community only
    nn = version.split(".")[0].replace("saas-", "")
    mods = detect.modules_in(root)
    # modules one level down (custom/ of a docker folder): those sub-folders go on the addons path, not root
    homes = [root] if mods else [q for q in (os.path.join(root, x) for x in sorted(os.listdir(root) if os.path.isdir(root) else []) if not x.startswith("."))
                                 if os.path.isdir(q) and detect.modules_in(q)] or [root]
    homes = list(detect.docker_addons(root)) or homes        # docker: the host folders its compose mounts as addons
    mods = mods or [m for q in homes for m in detect.modules_in(q)]
    base = os.path.basename(root)
    name = f"{os.path.basename(os.path.dirname(root))}-{base}" if re.fullmatch(r"\d+", base) else base
    remote = _git(root, "remote", "get-url", "origin") if own_git else ""
    if ask.live:
        print(f"odoo-agent init: {root}\n  Odoo {version} {'enterprise' if ent else 'community'} "
              f"({src.replace(detect.home(), '~')}), {len(mods)} module(s), "
              + (f"git {remote}" if remote else "git, no remote" if own_git else "no git repository") + "\n")
    notes, actions = [], []
    runs = detect.runs_for(src, root)
    # 1. the database
    seen = list(dict.fromkeys(r["db"] for r in reversed(runs) if r["db"]))
    guess = [d for d in (_guess_db(nn, mods) if mods else []) if d not in seen]
    conf = detect.docker_db(root)                            # an odoo.conf here naming a database this host has
    guess = ([conf] if conf and conf not in seen else []) + [d for d in guess if d != conf]
    choices = [(d, f"{d}  (your runs of this folder)") for d in seen[:4]] + \
        [(d, f"{d}  (" + ("the odoo.conf of this folder names it" if d == conf else "has these modules installed") + ")")
         for d in guess] + \
        [("?", "none for now (db: ? in the card)"), ("NEW", "a NEW database (fresh install)")]
    # the default never creates anything unasked: a known database, else none; NEW only when a person is at the
    # keyboard in a folder with no module yet (and the last question, Write ... and do the above?, still guards it)
    first = 1 if seen or guess else (len(choices) if ask.live and not mods else len(choices) - 1)
    db = "NEW" if opt("--new-db") else opt("--db") or ask.pick("Database: the one this project runs on (look-ups see only its modules)", choices, first)
    new = db == "NEW"
    module, deps, demo = "", "base", False
    if new:
        db = opt("--new-db") or ask.text("  name of the new database", re.sub(r"\W+", "_", name.lower()).strip("_") + f"_{nn}")
        if db in detect.db_names():
            return None, None, None, [f"a database named {db} exists: choose it, or another name"]
        demo = "--demo" in argv or ask.yes("  load demo data (sample records to click through)?", False)
        start = re.sub(r"\W+", "_", base.lower()).strip("_")
        module = opt("--module") or ask.text("  first module to create, technical name (Enter = none)",
                                             "" if mods or not re.match(r"^[a-z]", start) else start)
        if module and not re.fullmatch(r"[a-z][a-z0-9_]*", module):
            return None, None, None, [f"{module!r}: a module name is lower case letters, digits and _"]
        if module:
            deps = opt("--depends") or ask.text("  modules it depends on, comma separated", "base")
        use_ent = bool(ent) and ask.yes("  use the enterprise addons too?", True)
        addons = ",".join(x for x in ("odoo/addons", "addons", ent if use_ent else "", _rel(src, root)) if x)
        port = _free_port(src=src)
    else:
        mine = [r for r in runs if r["db"] == db]
        if mine and mine[-1]["addons"]:
            default_addons = ",".join(a.rstrip("/") for a in mine[-1]["addons"])
            if "odoo/addons" not in default_addons.split(","):      # odoo-bin adds it itself; the tool indexes the list
                default_addons = "odoo/addons," + default_addons
        else:
            default_addons = ",".join(x for x in ("odoo/addons", "addons", ent, *(_rel(src, q) for q in homes)) if x)
            for f in detect.dep_folders(src, root) + (detect.installed_folders(src, root, db) if db != "?" else []):
                if _rel(src, f) not in default_addons.split(","):
                    default_addons += "," + _rel(src, f)
        addons = ask.text("Addons path: the folders Odoo loads modules from", default_addons)
        # your own last run of this database, else a port no server of another checkout uses (not a bare 8069)
        port = ask.text("Port: where this project's server listens",
                        mine[-1]["port"] if mine and mine[-1]["port"] else _free_port(src=src))
        # no "main module" question: nothing reads it; the run line keeps the -u of your own last run
        module = mine[-1]["update"] if mine and mine[-1]["update"] else ""
        if db in guess and db != conf:
            notes.append(f"db: {db} has this folder's modules installed (not from your runs): check it")
    py = ask.text("Python with Odoo's packages: runs try and test", detect.python_for(src))
    # 3. module identity, 4. tests
    if ask.live:
        print("\nModule identity: every new module's manifest uses these (never 'Odoo S.A.')")
    # hint, not src: reusing src here gave the Run line "cd  &&" and ran a new database's install in the wrong folder
    val, hint = _identity_default(root, "author", _git(root, "config", "user.name"), "your git user.name")
    author = ask.text("  author" + hint, val)
    val, hint = _identity_default(root, "website")
    website = ask.text("  website" + hint, val)
    val, hint = _identity_default(root, "license", "LGPL-3")
    lic = ask.text("  license: LGPL-3, OPL-1, AGPL-3 or Other proprietary" + hint, val)
    if ask.live:
        print("\nTests: what the agent writes (they run on this project's database, like try)")
    tests = "required" if ask.yes("  write tests for every new module (no: no tests/ folder at all)?", True) else "no"
    from .history import real_repo
    history = "" if real_repo(root) else ("private" if ask.yes(
        "\nNo git here: let odoo-agent keep a private change history of this folder (in ~/.cache/odoo-agent,"
        " nothing in the folder), so its checks see what changed?", True) else "none")
    browser = ask.pick("  browser (tour) tests: slower, they open Chrome", [("ask", "ask each time"), ("always", "always"), ("never", "never")], 1)
    # the card
    mine = [r for r in runs if r["db"] == db]
    run_line = mine[-1]["line"] if mine and not new else \
        f"./odoo-bin --addons={addons} -d {db if db != '?' else '<database>'} -p {port}" + (f" -u {module}" if module and not new else "")
    alias = _alias_for(src)
    head = [f"path: {root}"] + ([f"source: {source_key}"] if source_key else []) + [
        f"odoo: {version} {'enterprise' if ent and ent in addons.split(',') else 'community'}", f"addons: {addons}",
        f"db: {db}"] + ([f"python: {py}"] if py else []) + [f"port: {port}"] \
        + [f"{k}: {v}" for k, v in (("author", author), ("website", website), ("license", lic)) if v] \
        + [f"tests: {tests}", f"browser_tests: {browser}"] \
        + ([f"history: {history}"] if history else [])
    branch = (_git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").replace("origin/", "")
              or _git(root, "branch", "--show-current")) if own_git else ""
    body = [f"# {name.replace('-', ' ').replace('_', ' ').title()} (Odoo {nn})",
            f"- Git: {remote or ('local repository' if own_git else 'none (local development)')}" + (f" ({branch})" if branch else "")
            + ". Modules: " + (", ".join(f"`{m}`" for m in mods[:12]) + (f" and {len(mods) - 12} more" if len(mods) > 12 else "")
                               if mods else "none yet") + ".",
            # a run line of your own may already cd somewhere; a path with a space is quoted
            "- Run: " + ("" if re.match(r"\s*cd\s", run_line) else f"{alias} && " if alias else f"cd {shlex.quote(src)} && ")
            + run_line,
            # with tests: no, a "Test: odoo-agent test" line would still make the agent write tests/
            "- Test: no test files (tests: no); check the work with odoo-agent try <module folder>" if tests == "no" else
            # one database for everything: install, upgrade, test, try and screens run on it (no scratch, no copies)
            f"- Test: odoo-agent test <module folder> (on {db if db != '?' else 'the card database, once it has one'}: "
            "install, test and try all run there)",
            "- Rules: (house rules for this project, if any; `rules:` in the header turns on project-only checks)"]
    text = "\n".join(head) + "\n\n" + "\n".join(body) + "\n"
    if new:
        if module and not os.path.exists(os.path.join(root, module)):
            actions.append((f"create the module {module} in {root} (odoo-agent skeleton, depends {deps})",
                            lambda: subprocess.run([sys.executable, os.path.join(project.REPO, "bin", "odoo-agent"), "skeleton",
                                                    module, "--depends", deps, "--dir", root], cwd=src).returncode == 0))
        install = ",".join(dict.fromkeys(["base"] + ([module] if module else [d.strip() for d in deps.split(",")])))
        cmd = [py or "python3", "odoo-bin", "-d", db, "--addons-path=" + ",".join(
            os.path.join(src, os.path.expanduser(a.strip())) for a in addons.split(",") if a.strip()), "-i", install,
            "--stop-after-init", "--no-http"] + _demo_flag(nn, demo)
        actions.append((f"create the database {db} (Odoo {nn}, {'with' if demo else 'no'} demo data, installs {install}; "
                        "1 to 3 minutes)", lambda: _create_db(cmd, src, db)))
    return f"{name}-{nn}.md", text, actions, notes


def _create_db(cmd, src, db):
    log = os.path.join(__import__("odoo_agent.disk_cache", fromlist=["x"]).BASE, f"init-{db}.log")
    os.makedirs(os.path.dirname(log), exist_ok=True)
    with open(log, "w") as f:
        ok = subprocess.run(cmd, cwd=src, stdout=f, stderr=subprocess.STDOUT).returncode == 0
    if not ok:
        print(f"  failed: see {log}\n  " + "\n  ".join(open(log).read().splitlines()[-6:]))
    return ok


def card_for(path, odoo=""):
    """-> (file name, card text, notes): the card with every default, no questions (the installer, the panel).
    odoo: the major of a folder outside every checkout (else guessed)."""
    fname, text, _actions, notes = conversation(path, ["--yes"] + (["--odoo", str(odoo)] if odoo else []))
    return fname, text, notes


def _card_of(root):
    return next((c for c in glob.glob(os.path.join(project.cards_dir(), "*.md"))
                 if project.parse_card(c)[0].get("path") == root), None)


def run(argv):
    if "--set" in argv:
        i = argv.index("--set")
        pair = argv[i + 1] if i + 1 < len(argv) else ""
        card = project.find_card(os.getcwd())
        if not card or "=" not in pair:
            print("odoo-agent init --set: " + ("no card for this folder: run odoo-agent init first" if not card else "use key=value"))
            return 1
        from .cmd_try import remember
        k, v = (x.strip() for x in pair.split("=", 1))
        if k not in project.CARD_KEYS:
            print(f"odoo-agent init --set: {k} is no card key (known: {', '.join(project.CARD_KEYS)}); the card is unchanged")
            return 1
        if project.bad_value(k, v):
            print(f"odoo-agent init --set: {project.bad_value(k, v)}; the card is unchanged")
            return 1
        remember(card, k, v)
        print(f"{card[1]}: {k}: {v}")
        return 0
    valued = {"--db", "--new-db", "--module", "--depends", "--odoo"}
    args = [a for i, a in enumerate(argv) if not a.startswith("--") and (i == 0 or argv[i - 1] not in valued)]
    fname, text, actions, notes = conversation(os.path.abspath(args[0]) if args else os.getcwd(), argv)
    if not fname:
        print("odoo-agent init: " + "; ".join(notes))
        return 1
    if "--print" in argv:
        print(text + "".join(f"\nnote: {n}" for n in notes) + "".join(f"\nwould: {w}" for w, _f in actions))
        return 0
    root = text.split("\n", 1)[0][len("path: "):]
    have = _card_of(root)
    if have and "--force" not in argv:
        print(f"odoo-agent init: {root} already has a card: {have} (--print shows a fresh one, --force replaces it, "
              "--set key=value changes one line)")
        return 0
    dest = have or os.path.join(project.cards_dir(), fname)
    n = 2
    while not have and os.path.exists(dest):        # another folder of the same name has this file name:
        dest = os.path.join(project.cards_dir(), fname[:-3] + f"-{n}.md")   # do not overwrite that project's card
        n += 1
    print("\n" + text + "".join(f"\nnote: {n}" for n in notes) + "".join(f"\nthen: {w}" for w, _f in actions))
    if sys.stdin.isatty() and "--yes" not in argv and not Ask(True).yes(
            f"\nWrite {dest.replace(detect.home(), '~')}" + (" and do the above" if actions else ""), True):
        print("nothing written")
        return 0
    if have:
        shutil.copy(have, have + ".bak")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    open(dest, "w").write(text)
    if "\nhistory: private" in text:
        # the first snapshot now: edits made before the first check / session would become the starting point
        from . import history as _history
        _history.ensure(root)
    print(f"card written: {dest}")
    for what, fn in actions:
        print(f"... {what}", flush=True)
        if not fn():
            return 1
    if actions:
        print("done: `odoo-agent info` shows what the tool sees; start your agent in this folder")
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
