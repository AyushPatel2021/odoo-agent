"""`panel`: a local page to set up odoo-agent: Odoo checkouts, project cards, databases, AI agents.

  odoo-agent panel [--port N] [--no-open]

It reads and writes the same files as install.sh, `init` and `setup` (the cards in ~/.config/odoo-agent/projects, the agents' settings,
~/.config/odoo-agent/config.json), so the terminal and the panel always agree. Standard library only; it listens on
127.0.0.1 and every API call needs the token of the page it served.
"""
import glob
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import detect, install, project

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "panel", "index.html")
TOKEN = secrets.token_urlsafe(18)
JOBS = {}
MADE = {}                      # folders made in this panel session: {path: major}, listed even with no module yet
LOCK = threading.Lock()
AGENTS = (("claude", "Claude Code", "CC", "#d97757"), ("agy", "Antigravity CLI", "AG", "#4f8cff"),
          ("codex", "Codex", "CX", "#10a37f"))
SETUP_NAME = {"claude": "claude", "agy": "antigravity", "codex": "codex"}
# card header keys in the order the panel writes them; keys it does not know are kept after them
KEYS = ("path", "source", "odoo", "addons", "db", "python", "port", "author", "website", "license", "depends",
        "tests", "test_kinds", "test_db", "browser_tests", "history", "agent", "allow", "rules",
        "db_user", "db_password", "db_host", "db_port")
ALLOW = ("server", "upgrade", "copies", "newdb", "git")
GUARDED = re.compile(r"(live|prod|production|backup)", re.I)


def _run(cmd, cwd=None, timeout=20):
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=timeout)
        return r.returncode, r.stdout
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


def _psql(db, sql, timeout=8):
    return _run(["psql", "-qtA", "-d", db, "-c", sql], timeout=timeout)[1].strip()


def _major(src):
    return project.odoo_version(src).split(".")[0]


def _tilde(p):
    return p.replace(detect.home(), "~", 1) if p and p.startswith(detect.home()) else p


def _cards():
    """{project path: (file name, header, text)}"""
    out = {}
    for fn in sorted(glob.glob(os.path.join(project.cards_dir(), "*.md"))):
        if os.path.basename(fn).startswith("_"):
            continue
        head, _f, text = project.parse_card(fn)
        if head.get("path"):
            out[head["path"]] = (os.path.basename(fn), head, text)
    return out


# ── read ────────────────────────────────────────────────────────────────
def versions():
    cfg = detect.config()
    chosen, ents, by = cfg.get("odoo", {}), cfg.get("enterprise", {}), {}
    for s in detect.checkouts():
        v = _major(s)
        if v.isdigit():
            by.setdefault(v, []).append(s)
    out = {}
    for v in sorted(by, key=int):
        cands = by[v]
        pick = chosen.get(v) if chosen.get(v) in cands else max(
            cands, key=lambda c: (bool(detect.enterprise_dir(c)), len(detect.projects(c))))
        ent = ents.get(v)
        if ent is None:                                     # not set by hand: the checkout's own enterprise folder
            e = detect.enterprise_dir(pick)
            ent = os.path.normpath(os.path.join(pick, e)) if e else ""
        out[v] = {"chosen": pick, "ent": ent, "entSet": ents.get(v) is not None,
                  "candidates": [[c, "enterprise" if detect.enterprise_dir(c) else "community", len(detect.projects(c)),
                                  os.path.normpath(os.path.join(c, detect.enterprise_dir(c))) if detect.enterprise_dir(c) else ""]
                                 for c in cands]}
    return out


def _project(path, v, card):
    head = card[1] if card else {}
    mods = detect.modules_in(path) if os.path.isdir(path) else []
    from .cmd_init import _git
    git = _git(path, "remote", "get-url", "origin") if os.path.isdir(os.path.join(path, ".git")) else ""
    return {"id": card[0][:-3] if card else f"{os.path.basename(path)}-{v}", "path": path, "v": v,
            "name": os.path.basename(path), "git": git or ("local repository" if os.path.isdir(os.path.join(path, ".git"))
                                                           else "none"),
            "card": card[0] if card else None, "head": head, "modules": mods,
            "inGit": __import__("odoo_agent.history", fromlist=["real_repo"]).real_repo(path) if os.path.isdir(path) else False,
            "rules": _body_rules(card[2]) if card else "",
            "agentOn": head.get("agent", "on").strip().lower() != "off" and (bool(card) or project.scope_everywhere())}


def _body_rules(text):
    m = re.search(r"^- Rules: (.*)$", text, re.M)
    v = m.group(1).strip() if m else ""
    return "" if v.startswith("(house rules for this project") or v == "(none)" else v


def projects(vers=None):
    vers = vers or versions()
    cards, seen, out = _cards(), set(), []
    for v, ver in vers.items():
        for p in [p for c in ver["candidates"] for p in detect.projects(c[0])]:   # every checkout of the version
            if p not in seen:
                seen.add(p)
                out.append(_project(p, v, cards.get(p)))
    for path, card in cards.items():                         # a card for a folder outside the chosen checkouts
        if path not in seen:
            seen.add(path)
            m = re.match(r"(\d+)", card[1].get("odoo", ""))
            out.append(_project(path, m.group(1) if m else "?", card))
    # wherever they are on disk: the folders of your own runs (shell history, odoo.conf) and the ones added here
    for path, v in {**detect.compose_folders(), **detect.run_folders(), **detect.config().get("folders", {}), **MADE}.items():
        if path not in seen and os.path.isdir(path):
            seen.add(path)
            out.append(_project(path, v or "?", cards.get(path)))
    ids = {}
    for p in out:                                            # two folders with the same name: the id stays unique
        n = ids[p["id"]] = ids.get(p["id"], 0) + 1
        if n > 1:
            p["id"] = f"{p['id']}-{n}"
    return out


def agents(its=None):
    its = install.items([]) if its is None else its
    present = {"claude": os.path.isdir(detect.home(".claude")), "agy": bool(detect.agy_home()),
               "codex": os.path.isdir(detect.home(".codex"))}
    found = {"claude": "~/.claude", "agy": _tilde(detect.agy_home() or ""), "codex": "~/.codex"}
    out = []
    for aid, name, logo, color in AGENTS:
        mine = [it for it in its if it["agent"] == name]

        def has(word):
            hit = [it for it in mine if it["label"].startswith(word) or word in it["label"].split(":")[0]]
            return hit[0]["done"] if hit else None
        out.append({"id": aid, "name": name, "logo": logo, "color": color, "found": found[aid] if present[aid] else None,
                    # the card counts as on while its marked block is there, also an older text of it (the install
                    # refreshes it); the exact-text test showed a card that was in AGENTS.md as off
                    "items": {"tools": has("native tools"),
                              "card": None if has("tool card") is None else _card_present()}})
    tools = next((it["done"] for it in its if it["agent"] == "All agents" and it["label"].startswith("commands")), False)
    return out, tools


def machine(vers):
    nums = [k for k in vers if k.isdigit() and vers[k]["chosen"]]          # a "?" or docker-only version has no checkout
    latest = vers[max(nums, key=int)]["chosen"] if nums else ""
    pg = bool(shutil.which("psql"))
    chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    return {"python": _tilde(detect.python_for(latest)) if latest else "",
            "postgres": {"ok": pg and bool(detect.db_names()), "version": (re.findall(r"\d+\.\d+", _run(["psql", "-V"])[1]) or [""])[0] if pg else "",
                         "dbs": len(detect.db_names())},
            "chrome": {"ok": bool(chrome), "path": chrome or ""}, "tool": _tool_version(), "repo": _tilde(project.REPO),
            "cards": _tilde(project.cards_dir()), "scope": "everywhere" if project.scope_everywhere() else "cards"}


def _tool_version():
    return project.tool_version()


def state(fresh=False):
    if fresh:                                      # Read again: a checkout cloned since the panel started
        detect.checkouts.cache_clear()
        detect.compose_folders.cache_clear()
    vers = versions()
    its = install.items([])
    ags, on_path = agents(its)
    dbn = detect.databases()
    for v, ver in vers.items():
        ver["scratch"] = f"scratch{v}" in dbn
    connected = any(a["items"]["tools"] for a in ags)
    # the panel opens on the setup wizard until the commands, an agent (when one is installed) and a checkout are set
    first = not on_path or (not connected and any(a["found"] for a in ags)) or not detect.config().get("odoo")
    ps = projects(vers)
    for p in ps:                                   # a project of a version with no checkout here (docker): still listed
        if p["v"] not in vers:
            vers[p["v"]] = {"chosen": "", "ent": "", "entSet": False, "candidates": [], "scratch": False}
    vers = dict(sorted(vers.items(), key=lambda kv: (not kv[0].isdigit(), int(kv[0]) if kv[0].isdigit() else 0)))
    return {"machine": machine(vers), "versions": vers, "projects": ps, "agents": ags, "onPath": on_path,
            "home": os.path.expanduser("~"),
            "setup": [{"key": _key(it), "agent": it["agent"], "name": it["label"].split(":")[0],
                       "what": it["label"].split(":", 1)[1].strip() if ":" in it["label"] else "", "on": bool(it["on"]),
                       "done": bool(it["done"])} for it in its], "firstRun": first}


def dbs(v, path=None, fresh=False):
    if fresh:
        detect.databases.cache_clear()
    names = [n for n, ver in detect.databases().items() if ver == v]
    sizes = dict(ln.split("|", 1) for ln in _psql("postgres", "select datname, pg_size_pretty(pg_database_size(datname)) "
                                                             "from pg_database").splitlines() if "|" in ln)
    runs = {}
    for r in detect.history_runs():
        if r["db"]:
            runs[r["db"]] = r
    used = {h.get("db"): os.path.basename(p) for p, (_f, h, _t) in _cards().items() if h.get("db")}
    mods = detect.modules_in(path) if path and os.path.isdir(path) else []
    out = []
    for n in sorted(names):
        row = _psql(n, "select count(*) filter (where state='installed'), "
                       "coalesce(bool_or(name='web_enterprise' and state='installed'), false) from ir_module_module")
        cnt, ent = (row.split("|") + ["0", "f"])[:2] if row else ("0", "f")
        r = runs.get(n)
        out.append({"name": n, "v": v, "mods": int(cnt or 0), "size": sizes.get(n, ""), "ent": ent == "t",
                    "cmd": r["line"] if r else "", "port": r["port"] if r else "", "used": used.get(n),
                    "match": bool(mods) and detect.installed(n, mods) > 0, "scratch": bool(re.match(r"^scratch\d+$", n)),
                    "guard": bool(used.get(n)) or bool(GUARDED.search(n))})
    return out


def defaults(path, v=""):
    """What `odoo-agent init --yes` would write for this folder (database guess, addons, python, identity)."""
    from .cmd_init import _identity_default, card_for
    _fn, text, notes = card_for(path, v)
    head = project.parse_card_text(text)[0] if text else {}
    if not text:                       # no checkout of this version here (docker): what the folder itself says
        mounts = list(detect.docker_addons(path)) or [path]
        head = {"odoo": f"{v}.0" if v else "", "addons": ",".join(mounts), "db": detect.docker_db(path) or "?"}
    src = {k: _identity_default(path, k)[1].strip(" ()") for k in ("author", "website", "license")}
    return {"head": head, "notes": notes, "from": src}


def db_addons(db, path, v):
    """How this database is run: the addons path of the command that last started it, else the folders holding its
    installed modules. -> {source, cmd, port, ent, custom: [..], rows: [[entry, kind, modules]]}"""
    src = versions().get(v, {}).get("chosen") or project.find_source(path) or ""
    run = next((r for r in reversed(detect.history_runs()) if r["db"] == db and r["addons"]), None)
    ent_dir = detect.enterprise_dir(src) if src else ""
    if run:
        entries, how = run["addons"], "cmd"
    else:
        entries, how = [os.path.relpath(f, src) if src and f.startswith(src) else f
                        for f in [path] + detect.installed_folders(src, path, db)], "installed"
        if _psql(db, "select count(*) from ir_module_module where name='web_enterprise' and state='installed'") not in ("", "0") \
                and ent_dir:
            entries.insert(0, ent_dir)
    rows, custom, ent = [], [], False
    for e in entries:
        full = os.path.abspath(os.path.join(src, os.path.expanduser(e)))
        kind = "Odoo" if full.rstrip("/") in (os.path.join(src, "odoo", "addons"), os.path.join(src, "addons")) else \
            "Enterprise" if ent_dir and full.rstrip("/") == os.path.normpath(os.path.join(src, ent_dir)) else "Custom"
        if kind == "Odoo":
            continue                                       # Odoo adds its own folders itself (odoo/modules/module.py)
        rows.append([e, kind, len(detect.modules_in(full))])
        if kind == "Enterprise":
            ent = True
        else:
            custom.append(_tilde(full) if not full.startswith(src) else os.path.relpath(full, src))
    return {"source": how, "cmd": run["line"] if run else "", "port": run["port"] if run else "", "ent": ent,
            "custom": custom, "rows": rows}


def folders(path):
    """Sub-folders of path for the folder picker: [{name, path, modules}] (hidden ones left out)."""
    base = os.path.abspath(os.path.expanduser(path or "~"))
    if not os.path.isdir(base):
        return {"path": base, "parent": os.path.dirname(base), "items": [], "error": f"{_tilde(base)} is not a folder"}
    items = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        names = []
    for n in names:
        p = os.path.join(base, n)
        if n.startswith(".") or not os.path.isdir(p) or n in ("node_modules", "__pycache__"):
            continue
        items.append({"name": n, "path": p, "modules": len(detect.modules_in(p))})
    return {"path": base, "tilde": _tilde(base), "parent": os.path.dirname(base), "items": items[:400],
            "modules": len(detect.modules_in(base))}


# ── write ───────────────────────────────────────────────────────────────
def card_text(fields, old_text=None, modules=(), git=""):
    """The card: header `key: value` lines, a blank line, the body (kept from the old card when there is one)."""
    head = dict(project.parse_card_text(old_text)[0]) if old_text else {}
    for k, v in fields.items():
        if k in ("rules_text",):
            continue
        if k == "allow" and v == "":
            v = "none"          # every switch off; a missing key would mean the default actions allowed
            #                     (project.DEFAULT_ALLOW)
        if v in (None, ""):
            head.pop(k, None)
        else:
            head[k] = str(v)
    for k in ("test_db", "try_template"):         # read by nothing since one database runs everything: not kept
        head.pop(k, None)
    order = [k for k in KEYS if k in head] + [k for k in head if k not in KEYS]
    lines = [f"{k}: {head[k]}" for k in order]
    tests = head.get("tests", "required")
    test_line = ("- Test: no test files (tests: no); prove the work with odoo-agent try <module folder>"
                 if tests == "no" else "- Test: odoo-agent test <module folder>"
                 + (f" (kinds: {head['test_kinds']})" if head.get("test_kinds") else ""))
    rules = fields.get("rules_text")
    if old_text and "\n\n" in old_text:
        body = old_text.split("\n\n", 1)[1]
        if modules:     # the body's module list was written once ("none yet") and went stale as modules came
            body = re.sub(r"(^- Git: [^\n]*?Modules: )[^\n]*$", lambda m: m.group(1) + ", ".join(f"`{x}`" for x in modules[:12])
                          + (f" and {len(modules) - 12} more" if len(modules) > 12 else "") + ".", body, count=1, flags=re.M)
        body = re.sub(r"^- Test: .*$", test_line, body, count=1, flags=re.M) if re.search(r"^- Test: ", body, re.M) \
            else body.rstrip("\n") + "\n" + test_line + "\n"
        if rules is not None:
            new = f"- Rules: {rules.strip() or '(none)'}"
            body = re.sub(r"^- Rules: .*$", lambda _m: new, body, count=1, flags=re.M) if re.search(r"^- Rules: ", body, re.M) \
                else body.rstrip("\n") + "\n" + new + "\n"
    else:
        path = head.get("path", "")
        name = os.path.basename(path)
        nn = re.match(r"(\d+)", head.get("odoo", "")).group(1) if re.match(r"(\d+)", head.get("odoo", "")) else ""
        body = "\n".join([f"# {name.replace('_', ' ').replace('-', ' ').title()} (Odoo {nn})",
                          f"- Git: {git or 'none (local development)'}. Modules: "
                          + (", ".join(f"`{m}`" for m in modules[:12]) if modules else "none yet") + ".",
                          test_line, f"- Rules: {(rules or '').strip() or '(none)'}"]) + "\n"
    return "\n".join(lines) + "\n\n" + body


def card_name(path, v):
    """The card file name init would use for this folder (a second folder with the same name gets -2)."""
    have = _cards().get(path)
    if have:
        return have[0]
    base = os.path.basename(path)
    name = f"{os.path.basename(os.path.dirname(path))}-{base}" if re.fullmatch(r"\d+", base) else base
    fn, i = f"{name}-{v}.md", 2
    while os.path.exists(os.path.join(project.cards_dir(), fn)):
        fn, i = f"{name}-{v}-{i}.md", i + 1
    return fn


def save_card(path, v, fields):
    fn = card_name(path, v)
    full = os.path.join(project.cards_dir(), fn)
    old = open(full, encoding="utf-8").read() if os.path.exists(full) else None
    if old:
        shutil.copyfile(full, full + ".bak")
    fields = dict(fields, path=path)
    if fields.get("rules_text") is not None:     # the house rules decide the project-only checks (no separate switch)
        fields["rules"] = ",".join(rules_from_text(fields["rules_text"]))
    if fields.get("python"):    # a picked venv folder means its interpreter; one without Odoo's packages cannot run try
        py = detect.resolve_python(fields["python"])
        if not py:
            raise ValueError(f"python: no Python interpreter in {fields['python']} (pick a venv folder or its bin/python)")
        if not detect._has_deps(py):
            raise ValueError(f"python: {_tilde(py)} lacks Odoo's packages (psycopg2, lxml, werkzeug, babel, dateutil): "
                             "pick the venv Odoo runs with")
        fields["python"] = py
    bad = [project.bad_value(k, v) for k, v in fields.items() if v not in (None, "")]
    if any(bad):
        raise ValueError("; ".join(filter(None, bad)))
    if not fields.get("source") and not project.find_source(path):
        # a folder outside any checkout: the card names it, else ui, sync and the checks find no Odoo for it
        fields["source"] = detect.checkout_for(v) or ""
    if not old:
        fields.setdefault("odoo", f"{v}.0")
    from .cmd_init import _git
    text = card_text(fields, old, detect.modules_in(path) if os.path.isdir(path) else [],
                     _git(path, "remote", "get-url", "origin") if os.path.isdir(os.path.join(path, ".git")) else "")
    os.makedirs(project.cards_dir(), exist_ok=True)
    open(full, "w", encoding="utf-8").write(text)
    if "allow" in fields:
        claude_allow(path, fields.get("allow", ""), fields.get("db") or project.parse_card_text(text)[0].get("db", ""))
    return {"file": fn, "text": text}


def claude_allow(path, allow, db):
    """Claude Code reads per-folder permissions from <folder>/.claude/settings.local.json: the allowed actions are
    pre-approved there (no prompt); odoo-agent's own commands refuse the ones the card leaves out. The file
    is kept out of git with .git/info/exclude (local to this clone, nothing to commit)."""
    want = {"server": [f"Bash(./odoo-bin * -d {db} *)"] if db else [], "copies": ["Bash(odoo-agent try *)",
                                                                             "Bash(odoo-agent test *)",
                                                                             "Bash(odoo-agent screens *)"]}
    rules = ["Bash(odoo-agent *)"] + [r for k in allow.split(",") for r in want.get(k.strip(), [])]
    f = os.path.join(path, ".claude", "settings.local.json")
    data = {}
    try:
        data = json.load(open(f))
    except (OSError, ValueError):
        pass
    perms = data.setdefault("permissions", {})
    mine = [r for r in perms.get("allow", []) if not (r.startswith("Bash(odoo-agent ") or r.startswith("Bash(./odoo-bin * -d "))]
    perms["allow"] = mine + rules
    os.makedirs(os.path.dirname(f), exist_ok=True)
    if os.path.exists(f) and not os.path.exists(f + ".bak-odoo-agent"):
        shutil.copyfile(f, f + ".bak-odoo-agent")          # the user's own file, as it was before the first change
    json.dump(data, open(f, "w"), indent=2)
    exclude = os.path.join(path, ".git", "info", "exclude")
    if os.path.isdir(os.path.dirname(exclude)):
        text = open(exclude).read() if os.path.exists(exclude) else ""
        add = [ln for ln in (".claude/settings.local.json", ".claude/settings.local.json.bak-odoo-agent")
               if ln not in text.splitlines()]
        if add:
            open(exclude, "a").write(("\n" if text and not text.endswith("\n") else "") + "\n".join(add) + "\n")


def new_folder(v, name, git, parent=None):
    """A new project folder inside parent (default: the version's checkout; e.g. a client folder of that checkout)."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name or ""):
        raise ValueError("letters, digits, '.', '-' and '_' only")
    parent = os.path.abspath(os.path.expanduser(parent)) if parent else versions()[v]["chosen"]
    if not os.path.isdir(parent):
        raise ValueError(f"{_tilde(parent)} is not a folder")
    src = project.find_source(parent)
    if src and _major(src).isdigit():
        v = _major(src)
    path = os.path.join(parent, name)
    if os.path.exists(path):
        raise ValueError(f"{_tilde(path)} already exists")
    os.makedirs(path)
    if git:
        _run(["git", "init", "-q", path])
    MADE[path] = v
    if not src:     # outside every checkout only config.json lists it: it was gone after the panel's next start
        cfg = detect.config()
        cfg.setdefault("folders", {})[path] = str(v)
        detect.save_config(cfg)
    return {"path": path, "v": v}


def add_folder(path, v=None):
    """An existing project folder, wherever it is: listed from now on (config.json folders), its card made on its
    Project card tab. v: the Odoo major, else the checkout it is in, the version its manifests name, or the latest."""
    path = os.path.abspath(os.path.expanduser((path or "").strip()))
    if not os.path.isdir(path):
        raise ValueError(f"{_tilde(path)} is not a folder")
    if detect.is_checkout(path):
        raise ValueError(f"{_tilde(path)} is an Odoo checkout: add it on the Odoo versions page; a project is a folder of your own modules")
    src = project.find_source(path)
    v = str(v or (_major(src) if src else "") or detect.guess_major(path) or detect.run_folders().get(path, "")
            or next(iter(detect.docker_addons(path).values()), "")
            or max(versions() or {"?": 0}, key=lambda x: int(x) if x.isdigit() else 0))
    cfg = detect.config()
    cfg.setdefault("folders", {})[path] = v
    detect.save_config(cfg)
    return {"path": path, "v": v, "modules": len(detect.modules_in(path))}


def add_checkout(path, v=None):
    """`setup odoo <major> <path>` for a checkout anywhere; the major is read from its odoo/release.py."""
    path = os.path.abspath(os.path.expanduser((path or "").strip()))
    if not detect.is_checkout(path):
        raise ValueError(f"{_tilde(path)} is not an Odoo checkout (no odoo-bin and odoo/release.py in it)")
    return _setup("odoo", str(v or _major(path)), path)


def _setup(*argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = install.setup(list(argv))
    return {"rc": rc, "out": buf.getvalue()}


def agent_set(aid, what, on):
    if what == "card":
        # the marked block in each agent's instruction file, written or taken out (on ran the whole installer and its
        # last line, the Antigravity bridge, was the toast; off was refused)
        done = []
        for f in install.agent_files():
            text = open(f).read() if os.path.exists(f) else ""
            new = install.put_card(text) if on else install._cut(text, install.MARK_START, install.MARK_END)
            if new != text:
                open(f, "w").write(new)
            done.append(_tilde(f))
        if not done:
            return {"rc": 1, "out": "no agent instruction file on this machine (~/.codex/AGENTS.md)"}
        return {"rc": 0, "out": ("tool card written to " if on else "tool card taken out of ") + ", ".join(done)}
    return _setup(what, "on" if on else "off", SETUP_NAME[aid])


def drop_db(name, confirm):
    rows = {d["name"]: d for v in versions() for d in dbs(v)}
    d = rows.get(name)
    if not d:
        raise ValueError(f"no database {name}")
    if d["guard"]:
        raise ValueError(f"{name} is protected (a project card uses it, or its name looks like a live copy)")
    if confirm != name:
        raise ValueError("type the database name to confirm")
    rc, out = _run(["dropdb", name], timeout=60)
    if rc:
        raise ValueError(f"dropdb failed: {out[-300:]}")
    shutil.rmtree(detect.home(".local", "share", "Odoo", "filestore", name), ignore_errors=True)
    detect.databases.cache_clear()
    return {"dropped": name}


def job(title, cmd, cwd=None, after=None):
    jid = uuid.uuid4().hex[:10]
    JOBS[jid] = {"title": title, "cmd": " ".join(cmd), "out": "", "done": False, "rc": None, "t0": time.time()}

    def work():
        try:
            # the user's runs, not an agent's: a panel started from an agent's shell passed that session on, and
            # odoo-check then left out every untracked file older than the session ("no file to check")
            env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_SESSION_ID", "ODOO_AGENT_SESSION_START")}
            p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 stdin=subprocess.DEVNULL, env=env)
            for line in p.stdout:
                with LOCK:
                    # a module's whole check is ~35k characters: keeping the last 20k dropped its ERRORs (they come
                    # first) and the panel said "No error"
                    JOBS[jid]["out"] = (JOBS[jid]["out"] + line)[-400000:]
            rc = p.wait()
        except OSError as e:
            rc = 1
            JOBS[jid]["out"] += str(e)
        if rc == 0 and after:
            try:
                after()
            except Exception as e:  # noqa: BLE001
                JOBS[jid]["out"] += f"\n{e}"
        detect.databases.cache_clear()
        JOBS[jid].update(done=True, rc=rc, secs=round(time.time() - JOBS[jid]["t0"]))
    threading.Thread(target=work, daemon=True).start()
    return {"job": jid}


def create_db(v, name, demo=False, ent=True, module="", deps="base", path=None):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name or ""):
        raise ValueError("database name: letters, digits, '-' and '_' only")
    if name in detect.db_names():
        raise ValueError(f"{name} already exists")
    ver = versions()[v]
    src = ver["chosen"]
    addons = ["addons"] + ([ver["ent"]] if ent and ver["ent"] else []) + ([path] if path else [])
    install_mods = ",".join(dict.fromkeys(["base"] + ([module] if module else [d.strip() for d in deps.split(",") if d.strip()])))
    from .cmd_init import _demo_flag
    py = detect.python_for(src) or sys.executable
    cmd = [py, "odoo-bin", "-d", name, "--addons-path=" + ",".join(os.path.join(src, a) if not a.startswith("/") else a
                                                                     for a in addons),
           "-i", install_mods, "--stop-after-init", "--no-http"] + _demo_flag(v, demo)
    return job(f"create database {name}", cmd, cwd=src)


def run_check(path, module, what):
    if what not in ("try", "test", "screens", "check"):
        raise ValueError("unknown check")
    moddir = os.path.join(path, module)
    if what != "check":     # without a card naming an existing database the command only answers "odoo-agent is off here"
        card = project.find_card(moddir)
        db = ((card[0] if card else {}).get("db") or "").strip()
        if not card:
            raise ValueError("this folder has no project card: give it one first (its menu: Card); the card names the "
                             "database try, test and screens run on")
        if db in ("", "?"):
            raise ValueError("the project card names no database yet: choose or create one in the project's settings")
        if db not in detect.db_names():
            raise ValueError(f"the card's database {db} does not exist here: choose another one or create it")
    tool = os.path.join(project.REPO, "bin", "odoo-agent")
    cmd = [sys.executable, os.path.join(project.REPO, "bin", "odoo-check")] if what == "check" else \
        [sys.executable, tool, what, moddir]
    return job(f"odoo-agent {what} {module}", cmd, cwd=moddir if what == "check" else path)


def new_module(path, name, depends):
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name or ""):
        raise ValueError("technical name: lower case letters, digits and '_'")
    # from the project folder: its card names the checkout and turns odoo-agent on there (run from the checkout, which
    # has no card, the skeleton answered "odoo-agent is off in this folder" and the job still said done)
    if not project.find_card(path):
        raise ValueError("this folder has no project card: give it one first (its menu: Card), then make the module")
    return job(f"new module {name}", [sys.executable, os.path.join(project.REPO, "bin", "odoo-agent"), "skeleton", name,
                                      "--depends", depends or "base", "--dir", path], cwd=path)


def set_enterprise(v, path):
    cfg = detect.config()
    if path:
        full = os.path.abspath(os.path.expanduser(path))
        if not detect.modules_in(full):
            raise ValueError(f"{_tilde(full)} holds no module")
        cfg.setdefault("enterprise", {})[v] = full
    else:
        cfg.setdefault("enterprise", {})[v] = ""
    detect.save_config(cfg)
    return {"ok": True}


POST = {
    "card": lambda b: save_card(b["path"], b["v"], b["fields"]),
    "folder": lambda b: new_folder(b["v"], b["name"], b.get("git"), b.get("parent")),
    "module": lambda b: new_module(b["path"], b["name"], b.get("depends")),
    "db": lambda b: create_db(b["v"], b["name"], b.get("demo"), b.get("ent", True), b.get("module", ""),
                              b.get("deps", "base"), b.get("path")),
    "dropdb": lambda b: drop_db(b["name"], b.get("confirm")),
    "agent": lambda b: agent_set(b["agent"], b["what"], b["on"]),
    "connect": lambda b: {"steps": [agent_set(b["agent"], "tools", True)]
                          + ([agent_set(b["agent"], "card", True)] if b["agent"] == "codex" else [])},
    "disconnect": lambda b: {"steps": [agent_set(b["agent"], "tools", False)]},
    "uninstall": lambda b: _steps(install.uninstall, True, empty="nothing of odoo-agent was installed: nothing removed"),
    "reinstall": lambda b: _steps(install.install, ["--yes"], empty="nothing to do: already installed"),
    "setup": lambda b: apply_setup(b),
    "scope": lambda b: _setup("scope", "cards" if b.get("cards") else "everywhere"),
    "checkout": lambda b: add_checkout(b["path"], b.get("v")),
    "addfolder": lambda b: add_folder(b["path"], b.get("v")),
    "enterprise": lambda b: set_enterprise(b["v"], b.get("path", "")),
    "run": lambda b: run_check(b["path"], b["module"], b["what"]),
    # the cache command itself, not cli.main: that sets a SIGPIPE handler, which only the main thread may do, and the
    # panel answers on a worker thread ("signal only works in main thread": the button never cleaned anything)
    "cache": lambda b: {"out": _capture(lambda: __import__("odoo_agent.disk_cache", fromlist=["x"]).cache_command(["clean"]))},
}


def _capture(fn, *a):
    buf = io.StringIO()
    with redirect_stdout(buf):
        fn(*a)
    return buf.getvalue()


def _steps(fn, *a, empty):
    """install() and uninstall() print some lines and return the rest (the terminal prints both): both, never empty."""
    buf = io.StringIO()
    with redirect_stdout(buf):
        got = fn(*a)
    return {"out": (buf.getvalue().rstrip() + "\n\n" + ("\n".join(got) if got else empty)).strip(), "changed": bool(got)}


def _key(it):
    return f"{it['agent']}|{it['setup']}"


def apply_setup(b):
    """The setup wizard: the Odoo checkout and enterprise folder per version, then the chosen install items, run the way
    install() runs them. dry: only what would change, nothing written."""
    dry, cfg, conf = bool(b.get("dry")), detect.config(), []
    for v, path in (b.get("odoo") or {}).items():
        # no source to set (a "?" project version, a docker-only one): nothing to write; it failed the whole Apply
        if path and cfg.get("odoo", {}).get(v) != path:
            conf.append(f"+ odoo {v}: {_tilde(path)}")
            if not dry and _setup("odoo", v, path)["rc"]:
                raise ValueError(f"{_tilde(path)} is not an Odoo {v} checkout")
    for v, path in (b.get("enterprise") or {}).items():
        conf.append(f"+ enterprise {v}: {_tilde(path) or 'none'}")
        if not dry:
            set_enterprise(v, path)
    its, keys, logs = install.items([]), set(b.get("items") or ()), {}
    picked = [it for it in its if _key(it) in keys and not it["done"]]
    buf = io.StringIO()
    with redirect_stdout(buf):
        for it in picked:
            it["run"](dry, logs.setdefault(id(it), []))
    lines = install.summary(its, picked, logs) + [ln for ln in buf.getvalue().splitlines() if ln.strip()]
    if dry:
        lines[0] = "what each choice will change:"
    return {"config": conf, "lines": lines, "changed": bool(conf) or any(logs.values())}


GET = {
    "state": lambda q: state(q.get("fresh") == "1"),
    "dbs": lambda q: dbs(q["v"], q.get("path"), q.get("fresh") == "1"),
    "defaults": lambda q: defaults(q["path"], q.get("v", "")),
    "addons": lambda q: db_addons(q["db"], q["path"], q["v"]),
    "folders": lambda q: folders(q.get("path", "")),
    "pythons": lambda q: {"pythons": [{"path": p, "tilde": _tilde(p)} for p in detect.pythons(detect.checkout_for(q.get("v", "")) or "")]},
    "python": lambda q: _python_answer(q.get("path", "")),
    "job": lambda q: JOBS.get(q["id"], {"error": "no such job"}),
    "picker": lambda q: _picker(),
    "card": lambda q: {"text": open(os.path.join(project.cards_dir(), os.path.basename(q["file"]))).read()},
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _ok(self, q):
        return self.headers.get("X-Panel-Token") == TOKEN or q.get("t") == TOKEN

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path in ("/", "/index.html"):
            if q.get("t") != TOKEN:
                return self._send(403, b"open the link odoo-agent panel printed", "text/plain")
            html = open(PAGE, encoding="utf-8").read().replace("__PANEL_TOKEN__", TOKEN)
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        name = u.path.removeprefix("/api/")
        if name not in GET or not self._ok(q):
            return self._send(404 if name not in GET else 403, {"error": "not found" if name not in GET else "token"})
        try:
            self._send(200, GET[name](q))
        except ValueError as e:      # a refusal the page shows ("Not done ..."): not a failed request in the console
            self._send(200, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            self._send(500, {"error": f"{type(e).__name__}: {e}"})

    def do_POST(self):
        u = urlparse(self.path)
        name = u.path.removeprefix("/api/")
        if name not in POST or not self._ok({}):
            return self._send(404 if name not in POST else 403, {"error": "not found" if name not in POST else "token"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            self._send(200, POST[name](body))
        except ValueError as e:      # a refusal the page shows ("Not done ..."): not a failed request in the console
            self._send(200, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            self._send(500, {"error": f"{type(e).__name__}: {e}"})


def run(argv):
    port = int(argv[argv.index("--port") + 1]) if "--port" in argv else 7461
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{srv.server_address[1]}/?t={TOKEN}"
    print(f"odoo-agent panel: {url}\n  this machine only; Ctrl C stops it", flush=True)
    if "--no-open" not in argv:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


# ── the card's Python: chosen from the ones found (or a picked folder), never typed blind; a venv folder is resolved to
# its interpreter and checked for Odoo's packages before it is saved ──
def _python_answer(path):
    py = detect.resolve_python(path)
    if not py:
        raise ValueError(f"no Python interpreter in {_tilde(os.path.abspath(os.path.expanduser(path or '')))}: pick a venv "
                         "folder or its bin/python")
    if not detect._has_deps(py):
        raise ValueError(f"{_tilde(py)} lacks Odoo's packages (psycopg2, lxml, werkzeug, babel, dateutil): pick the venv "
                         "Odoo runs with")
    return {"path": py, "tilde": _tilde(py)}


# ── house rules -> project-only checks: a rule written in plain words turns on the check that enforces it (a separate
# switch turned all seven on, or none, whatever the rules said) ──
RULE_WORDS = (
    ("ticket", r"\bticket|\btask (?:number|id|#)"),
    ("placement", r"top of the class|bottom of the class|end of the class|where new (?:code|fields|methods)|placement"),
    ("mid-list", r"end of the (?:list|file|manifest)|append|\bmid-list|registration list"),
    ("dash", r"\bdash"),
    ("banner", r"\bbanner|\balert\b"),
    ("migration", r"\bmigration"),
    ("help", r"\bhelp=|tooltip"),
)


def rules_from_text(text):
    return [name for name, pat in RULE_WORDS if re.search(pat, text or "", re.I)]


def _card_present():
    return any(os.path.exists(f) and install.MARK_START in open(f).read() for f in install.agent_files())


def _picker():
    from . import cmd_picker
    return {"link": cmd_picker.bookmarklet(), "build": cmd_picker.build()}

