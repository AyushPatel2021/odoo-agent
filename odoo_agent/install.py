"""One-command install / uninstall of odoo-agent for every agent on this machine.

  ./install.sh [--yes] [--dry-run] [--only word,word]
  ./install.sh --uninstall [--yes]                   remove exactly what install added
  odoo-agent setup [what on|off [agent]]             later: show or change one choice

To keep configuration to a minimum, it first shows what is on the machine (Odoo checkouts, a
python with Odoo's packages, Postgres, Chrome), then ONE checklist of what it can set up, the
usual choices ticked, one question per item under a header per agent (All agents, Claude Code, Codex,
Antigravity CLI), then what each choice changed. --yes takes the ticked items without asking;
--dry-run shows what would change. Items: the commands on PATH and the `odoo` skill; the native tools (MCP server
`odoo`) for Claude Code / Codex; the tool card in other agents' global instructions; Antigravity CLI (MCP, skill, in
the snap's own home); project cards for project folders without one (`odoo-agent init`). Never touches a project
repository. Re-running is a no-op; every settings
file is backed up before a change.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys

from . import project

TOOLS = ("odoo-agent", "odoo-where", "odoo-sheet", "odoo-check")
MARK_START, MARK_END = "<!-- odoo-agent:start -->", "<!-- odoo-agent:end -->"


def home(*parts):
    return os.path.join(os.path.expanduser("~"), *parts)


def bin_dir():
    path = os.environ.get("PATH", "").split(os.pathsep)
    for cand in (home(".local", "bin"), home("bin")):
        if cand in path:
            return cand, True
    return home(".local", "bin"), False


CODEX_TOOLS = """In Codex the `odoo` MCP server's tools are named mcp__odoo__odoo_show, mcp__odoo__odoo_where,
mcp__odoo__odoo_fields, mcp__odoo__odoo_map, mcp__odoo__odoo_uses, mcp__odoo__odoo_verify (and the other odoo_*). In code
mode they are not in the declared `tools` list but in ALL_TOOLS: call them as
`await tools.mcp__odoo__odoo_show({target: "sale.order.action_confirm"})`, not `odoo-agent` through exec_command.
Same answers; all_modules: "true" is the shell's -d all (code that is not installed in the project database)."""


def card_block():
    from .tool_card import CARD
    return f"{MARK_START}\n## Odoo work: odoo-agent\n{CARD}\n{CODEX_TOOLS}\n{MARK_END}\n"


def _cut(text, start, end):
    """`text` without the marked block start..end (the card block), blank lines around it tidied."""
    if start not in text or end not in text:
        return text
    a, b = text.index(start), text.index(end) + len(end)
    return text[:a].rstrip("\n") + ("\n" if text[:a].strip() else "") + text[b:].lstrip("\n")


def put_card(text):
    """`text` with our card block appended, or the older block in it replaced (an install refreshes its own card)."""
    if MARK_START in text and MARK_END in text:
        a, b = text.index(MARK_START), text.index(MARK_END) + len(MARK_END)
        return text[:a] + card_block() + text[b:].removeprefix("\n")
    return text + ("\n" if text and not text.endswith("\n") else "") + card_block()


def agent_files():
    """Global instruction files of other agents that exist on this machine."""
    out = []
    for d, f in ((".codex", "AGENTS.md"),):
        if os.path.isdir(home(d)):
            out.append(home(d, f))
    return out


def ask(question, yes):
    if yes:
        return True
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def link(src, dst, dry, log):
    if os.path.islink(dst) and os.path.realpath(dst) == os.path.realpath(src):
        return
    # a link left by this repo in its old folder (moved, or a second download): ours, point it here
    tail = os.sep + os.path.relpath(src, project.REPO)
    if os.path.islink(dst) and (not os.path.exists(dst) or os.readlink(dst).endswith(tail)):
        log.append(f"unlink {dst} (it pointed at {os.readlink(dst)})")
        if not dry:
            os.unlink(dst)
    elif os.path.lexists(dst):
        log.append(f"skip   {dst} exists and is not ours (leave it, or remove it and re-run)")
        return
    log.append(f"link   {dst} -> {src}")
    if not dry:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.symlink(src, dst)


def mcp_targets(bindir):
    """(agent, present?, installed?, add(), remove()) for each agent that can run the `odoo` MCP server."""
    tool = os.path.join(bindir, "odoo-agent")
    out = []
    claude = shutil.which("claude")
    if claude and os.path.isdir(home(".claude")):
        have = subprocess.run([claude, "mcp", "get", "odoo"], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              timeout=60).returncode == 0
        out.append(("Claude Code", have,
                    lambda: subprocess.run([claude, "mcp", "add", "-s", "user", "odoo", "--", tool, "mcp"], capture_output=True, stdin=subprocess.DEVNULL),
                    lambda: subprocess.run([claude, "mcp", "remove", "-s", "user", "odoo"], capture_output=True, stdin=subprocess.DEVNULL)))
    toml = home(".codex", "config.toml")
    if os.path.isdir(home(".codex")):
        text = open(toml).read() if os.path.exists(toml) else ""
        block = f'# odoo-agent:start\n[mcp_servers.odoo]\ncommand = "{tool}"\nargs = ["mcp"]\n# odoo-agent:end\n'

        def add_codex(text=text):
            _backup(toml)                         # the user's own file, before our first change
            open(toml, "a").write(("\n" if text and not text.endswith("\n") else "") + block)

        def rm_codex():
            t = open(toml).read()
            a, b = t.index("# odoo-agent:start"), t.index("# odoo-agent:end") + len("# odoo-agent:end\n")
            open(toml, "w").write(t[:a] + t[b:])
        out.append(("Codex", "# odoo-agent:start" in text, add_codex, rm_codex))
    return out


# ── Antigravity CLI ──
# The snap sets HOME to ~/snap/antigravity-cli/common (detect.agy_home), so its global config is there; and a strict
# snap cannot open hidden folders of the real home (~/.local/bin), so it runs the tool from the repo path
AGY_TOOL = os.path.join(project.REPO, "bin", "odoo-agent")


AGY_MCP = {"command": AGY_TOOL, "args": ["mcp"]}


def _load(path):
    try:
        return json.load(open(path))
    except (OSError, ValueError):
        return {}


def _save(path, data, dry):
    # a file that does not parse (a comment, a trailing comma) would read as {} and be replaced by our keys alone,
    # losing every setting of the user's: leave it untouched and say so
    try:
        text = open(path).read() if os.path.exists(path) else ""
        json.loads(text) if text.strip() else None
    except (OSError, ValueError):
        print(f"skip   {path} is not valid JSON, so it was left unchanged: fix it (or move it away), then re-run")
        return
    if not dry:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _backup(path)
        if data == {}:                  # ours were the only keys: no file is the same as {} for every CLI
            if os.path.exists(path):
                os.remove(path)
            return
        # the file's own layout (indent, or one line), non-ASCII text and final newline: on then off gives the
        # user's bytes back
        m = re.match(r"[{\[][ \t]*\n([ \t]+)", text)
        indent = m.group(1) if m else None if text.strip() and "\n" not in text.strip() else 2
        open(path, "w", encoding="utf-8").write(json.dumps(data, indent=indent, ensure_ascii=False)
                                                + ("\n" if text.endswith("\n") else ""))


def agy_state(cfg):
    """(mcp, skill) present?"""
    # the entry must point at THIS repo: after a move the old path no longer runs
    return (_load(os.path.join(cfg, "mcp_config.json")).get("mcpServers", {}).get("odoo") == AGY_MCP,
            os.path.islink(os.path.join(cfg, "skills", "odoo")))


def agy_tools(cfg, on, dry, log):
    """The `odoo` MCP server and the odoo skill in Antigravity CLI: on=True adds, False removes (only ours)."""
    mcp, skill = agy_state(cfg)
    cur = _load(os.path.join(cfg, "mcp_config.json")).get("mcpServers", {}).get("odoo")
    # a server of the user's own named 'odoo' stays; ours from an old folder of this repo is updated
    if on and not mcp and (cur is None or str((cur or {}).get("command", "")).endswith(os.sep + os.path.join("bin", "odoo-agent"))):
        c = _load(os.path.join(cfg, "mcp_config.json"))
        c.setdefault("mcpServers", {})["odoo"] = AGY_MCP
        _save(os.path.join(cfg, "mcp_config.json"), c, dry)
        log.append(f"mcp    Antigravity CLI: server 'odoo' in {cfg}/mcp_config.json")
    elif not on and "odoo" in _load(os.path.join(cfg, "mcp_config.json")).get("mcpServers", {}):
        c = _load(os.path.join(cfg, "mcp_config.json"))
        c["mcpServers"].pop("odoo")
        _save(os.path.join(cfg, "mcp_config.json"), c, dry)
        log.append("mcp    Antigravity CLI: server 'odoo' removed")
    if on:
        link(os.path.join(project.REPO, "skills", "odoo"), os.path.join(cfg, "skills", "odoo"), dry, log)
        # the snap cannot open top-level hidden folders of the real home; a plain agy install (config in ~) can
        if os.sep + "snap" + os.sep in cfg and re.match(r"\.(?!\.)", os.path.relpath(project.REPO, home())):
            log.append(f"NOTE   {project.REPO} is inside a hidden folder: the Antigravity snap cannot read it; move the repo")
    elif skill and os.path.realpath(os.path.join(cfg, "skills", "odoo")).startswith(project.REPO):
        log.append(f"unlink {cfg}/skills/odoo")
        if not dry:
            os.unlink(os.path.join(cfg, "skills", "odoo"))


def agy_uninstall(cfg, dry, log):
    agy_tools(cfg, False, dry, log)
    bridge_set(False, dry, log)


# ── the host bridge for Antigravity's strict snap (odoo_agent/bridge.py): a user service on 127.0.0.1 ──
BRIDGE_UNIT = "odoo-agent-bridge.service"


def bridge_unit_path():
    return home(".config", "systemd", "user", BRIDGE_UNIT)


def bridge_unit():
    py = sys.executable if sys.executable and os.access(sys.executable, os.X_OK) else "/usr/bin/python3"
    return ("[Unit]\nDescription=odoo-agent bridge: runs the odoo-agent / odoo-check commands of Antigravity CLI "
            "(a strict snap with no Odoo, psql or Odoo Python) on the host, on 127.0.0.1 with a token\n\n"
            f"[Service]\nExecStart={shlex.quote(py)} {shlex.quote(os.path.join(project.REPO, 'bin', 'odoo-agent'))} bridge\nRestart=on-failure\n"
            "RestartSec=3\n\n[Install]\nWantedBy=default.target\n")


def _real_home():
    """systemctl --user acts on this user's real session: an install into another HOME (a test) must not touch it."""
    import pwd
    return os.path.realpath(home()) == os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)


def _systemctl(*args):
    if _real_home():
        return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)
    return subprocess.CompletedProcess(args, 1, "", "")


def bridge_done():
    p = bridge_unit_path()
    if not (os.path.exists(p) and open(p).read() == bridge_unit()):
        return False
    return not _real_home() or _systemctl("is-active", BRIDGE_UNIT).stdout.strip() == "active"


def bridge_set(on, dry, log):
    """on: write the user unit, enable and (re)start it; off: stop, disable, remove it (only ours)."""
    p = bridge_unit_path()
    if on:
        if not dry:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "w").write(bridge_unit())
            for args in (["daemon-reload"], ["enable", BRIDGE_UNIT], ["restart", BRIDGE_UNIT]):
                _systemctl(*args)
        log.append(f"bridge Antigravity CLI: user service {BRIDGE_UNIT} (127.0.0.1, token; audit log "
                   "~/.cache/odoo-agent/bridge.log)")
    elif os.path.exists(p):
        if not dry:
            _systemctl("disable", "--now", BRIDGE_UNIT)
            os.remove(p)
            _systemctl("daemon-reload")
        log.append(f"bridge Antigravity CLI: user service {BRIDGE_UNIT} removed")


# ── step by step: the Odoo path per version, then one question per item ──
def machine():
    """What is here, in a few lines (read only)."""
    from . import detect
    cos = detect.checkouts()
    py = detect.python_for(cos[0]) if cos else ""
    lines = [f"  python   {py or 'none with the Odoo packages (psycopg2, lxml, werkzeug, babel): try / test need one'}"]
    dbs = detect.db_names()
    # no list at all: say the server did not answer ("0 databases" read as an empty server)
    down = shutil.which("psql") and not dbs and subprocess.run(["psql", "-lqtA"], capture_output=True, stdin=subprocess.DEVNULL,
                                                               timeout=10).returncode != 0
    lines.append("  postgres not reachable: start it, or set PGHOST / PGUSER / PGPASSWORD (docker or another host)" if down
                 else f"  postgres {len(dbs)} database{'s' * (len(dbs) != 1)} (each project uses the one its card names)"
                 if shutil.which("psql") else "  postgres no psql: the database commands are off")
    chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    lines.append(f"  chrome   {chrome or 'none: screens / browse / ui need Chrome or Chromium'}")
    return lines


def pick_checkouts(live, dry):
    """One Odoo checkout per version: asked when a version has several (Enter = the one shown), saved in
    ~/.config/odoo-agent/config.json for init and new projects outside a checkout."""
    from . import detect
    by = {}
    for s in detect.checkouts():
        v = project.odoo_version(s).split(".")[0]
        if v.isdigit():             # a saas checkout ('saas~17', release.py) would crash sorted(key=int)
            by.setdefault(v, []).append(s)
    if not by:
        print("  no Odoo checkout found under ~, /opt, /srv (3 folders deep) or in your odoo-bin runs: elsewhere, give its"
              " path in the panel (Odoo versions, Add a checkout) or with `odoo-agent setup odoo <version> <path>`; none at all: clone one"
              " (git clone https://github.com/odoo/odoo), then re-run")
        return
    cfg = detect.config()
    chosen = cfg.setdefault("odoo", {})
    for v in sorted(by, key=int):
        cands = by[v]
        label = lambda c: f"{c.replace(home(), '~')} ({'enterprise' if detect.enterprise_dir(c) else 'community'}" + \
            (f", {len(detect.projects(c))} project folder" + ("s" if len(detect.projects(c)) > 1 else "") if detect.projects(c) else "") + ")"
        best = chosen.get(v) if chosen.get(v) in cands else max(cands, key=lambda c: (bool(detect.enterprise_dir(c)), len(detect.projects(c))))
        if len(cands) == 1 or not live:
            print(f"  Odoo {v:<3} {label(best)}" + (f"  ({len(cands)} found; --yes took this one)" if len(cands) > 1 else ""))
        else:
            print(f"  Odoo {v}: {len(cands)} checkouts")
            for i, c in enumerate(cands, 1):
                print(f"     {i}) {label(c)}")
            try:
                a = input(f"     which one for Odoo {v}? [{cands.index(best) + 1}]: ").strip()
            except EOFError:
                a = ""
            best = cands[int(a) - 1] if a.isdigit() and 1 <= int(a) <= len(cands) else best
        chosen[v] = best
    if not dry:
        detect.save_config(cfg)


# every item belongs to one agent and is asked under that agent's header (a choice made for one agent must not look
# like it applies to another); the summary says what changed
AGENTS = ("All agents", "Claude Code", "Codex", "Antigravity CLI")


def ask_each(its, live, dry):
    """One question per item under its agent's header, default shown (Enter takes it); items already set up are only
    reported."""
    out, head = [], None
    for it in its:
        if it["agent"] != head:
            head = it["agent"]
            print(f"\n{head}")
        if it["done"]:
            print(f"  = {it['label']} (already set up)")
            continue
        if not live:
            print(f"  {'x' if it['on'] else '-'} {it['label']}" + ("" if it["on"] else " (off)"))
            if it["on"]:
                out.append(it)
            continue
        try:
            a = input(f"  {it['label']}? {'[Y/n]' if it['on'] else '[y/N]'} ").strip().lower()
        except EOFError:
            a = ""
        if (it["on"] and not a) or a.startswith("y"):
            out.append(it)
    return out


def cardless():
    """Project folders without a card."""
    from . import detect
    have = {project.parse_card(c)[0].get("path") for c in __import__("glob").glob(os.path.join(project.cards_dir(), "*.md"))}
    # inside a checkout, or anywhere your own odoo-bin runs (shell history, odoo.conf) load modules from
    found = [p for src in detect.checkouts() for p in detect.projects(src)] + list(detect.run_folders()) \
        + list(detect.compose_folders())
    return [p for p in dict.fromkeys(found) if p not in have]


def items(argv):
    """[{agent, label, on, done, run(dry, log)}] for what can be installed here, in AGENTS order. label = one short
    line: what it does and why."""
    from . import detect
    bindir, on_path = bin_dir()
    skill = os.path.join(project.REPO, "skills", "odoo")
    links = [(os.path.join(project.REPO, "bin", t), os.path.join(bindir, t)) for t in TOOLS] + \
        [(skill, d) for d in (home(".claude", "skills", "odoo"), home(".agents", "skills", "odoo"))
         if ".claude" not in d or os.path.isdir(home(".claude"))]   # no ~/.claude of ours: it reads as Claude Code installed

    def tools(dry, log):
        for a, b in links:
            link(a, b, dry, log)
        if not on_path:
            log.append(f"NOTE   {bindir} is not on your PATH yet: open a new login shell (Ubuntu and Debian add it "
                       "once it exists), else add it to ~/.bashrc")
    out = [dict(agent="All agents", label=f"commands on PATH ({bindir.replace(home(), '~')}) and the odoo skill: the "
                "agent looks Odoo up instead of guessing", on=True, setup="./install.sh --only commands",
                done=all(os.path.islink(b) and os.path.realpath(b) == os.path.realpath(a) for a, b in links), run=tools)]
    a = detect.agy_home()
    for agent, have, add, _rm in mcp_targets(bindir):
        def run_mcp(dry, log, agent=agent, add=add):
            log.append(f"mcp    {agent}: server 'odoo' -> odoo-agent mcp")
            if not dry:
                add()
        out.append(dict(agent=agent, label="native tools (MCP server 'odoo'): look-ups as tool calls, no shell needed",
                        on=True, done=have, run=run_mcp,
                        setup=f"odoo-agent setup tools on|off {agent.split()[0].lower()}"))
    for f in agent_files():
        def run_card(dry, log, f=f):
            text = open(f).read() if os.path.exists(f) else ""
            log.append(f"card   {f}")
            if not dry:
                open(f, "w").write(put_card(text))
        out.append(dict(agent="Codex",
                        label=f"tool card in {f.replace(home(), '~')}: tells the agent when to use odoo-agent", on=True,
                        setup="./install.sh --only card",
                        done=os.path.exists(f) and card_block() in open(f).read(), run=run_card))
    if a:
        cfg = os.path.join(a, ".gemini", "config")
        mcp, sk = agy_state(cfg)
        out.append(dict(agent="Antigravity CLI", label="native tools (MCP server 'odoo') and the odoo skill: look-ups "
                        "as tool calls", on=True, done=mcp and sk, setup="odoo-agent setup tools on|off antigravity",
                        run=lambda dry, log: agy_tools(cfg, True, dry, log)))
    if a and a != home():                            # only the strict snap needs the bridge, not a plain agy install
        out.append(dict(agent="Antigravity CLI", label="host bridge: Antigravity runs in a strict sandbox with no Odoo, "
                        "psql or Odoo Python; a user service on 127.0.0.1 (token-protected, only odoo-agent / "
                        "odoo-check, audit log) runs those commands on the host so test, try and ui work there too",
                        on=True, done=bridge_done(), setup="odoo-agent setup bridge on|off",
                        run=lambda dry, log: bridge_set(True, dry, log)))
    todo = cardless()
    if todo:
        def cards(dry, log):
            from . import cmd_init
            for p in todo:
                fname, text, _notes = cmd_init.card_for(p)
                if fname and not os.path.exists(os.path.join(project.cards_dir(), fname)):
                    log.append(f"card   {os.path.join(project.cards_dir(), fname).replace(home(), '~')} ({p.replace(home(), '~')})")
                    if not dry:
                        os.makedirs(project.cards_dir(), exist_ok=True)
                        open(os.path.join(project.cards_dir(), fname), "w").write(text)
        names = ", ".join(os.path.basename(p) for p in todo[:4]) + (f" and {len(todo) - 4} more" if len(todo) > 4 else "")
        out.append(dict(agent="All agents", label=f"project cards for {len(todo)} project folder(s) without one ({names}):"
                        " each project's database, addons and python" + ("" if len(todo) <= 5 else
                                                                         " (many: `odoo-agent init` per project is often better)"),
                        on=len(todo) <= 5, done=False, run=cards, setup="odoo-agent init <project folder>"))
    return sorted(out, key=lambda it: AGENTS.index(it["agent"]))


def summary(its, picked, logs, dry=False):
    """What each choice changed (would change, with --dry-run), per agent."""
    lines, head = ["what each choice would change (dry run, nothing written):" if dry else "what each choice changed:"], None
    for it in its:
        if it["agent"] != head:
            head = it["agent"]
            lines.append(head)
        name = it["label"].split(":")[0]
        if it["done"]:
            lines.append(f"  {name}: already set up, unchanged")
        elif it not in picked:
            lines.append(f"  {name}: no, unchanged")
        else:
            got = logs.get(id(it)) or []
            lines.append(f"  {name}: " + (("would do" if dry else "done") if got else "nothing to change"))
            lines += [f"      {x}" for x in got]
    return lines


def install(argv):
    yes, dry = "--yes" in argv, "--dry-run" in argv
    live = sys.stdin.isatty() and not yes and not dry and "--only" not in argv
    plan_only = not live and not (yes or dry or "--only" in argv)       # no terminal, no --yes: show, change nothing
    if plan_only:
        print("odoo-agent: not a terminal: run ./install.sh --yes (the defaults below) or --dry-run")
    print("odoo-agent: found on this machine")
    print("\n".join(machine()))
    print("\nOdoo source per version:")
    pick_checkouts(live, dry or plan_only)
    its = items(argv)
    if "--only" in argv:                 # --only antigravity,codex: just the items whose agent or label has one of the words
        i = argv.index("--only")
        words = [w.lower() for w in (argv[i + 1] if i + 1 < len(argv) else "").split(",") if w]
        for it in its:
            # whole words: "card" (the Codex tool card) matched "project cards for 25 folders" and wrote a card for
            # every folder without one
            it["on"] = any(re.search(rf"\b{re.escape(w)}\b", f"{it['agent']}: {it['label']}".lower()) for w in words)
    print("\nset up, per agent (Enter = the answer in capitals):" if live else "\nset up, per agent:")
    if plan_only:
        ask_each(its, False, True)
        return ["nothing changed"]
    picked = ask_each(its, live, dry)
    if not picked and any(not it["done"] and it["on"] for it in its):
        return ["nothing changed"]                   # every open item answered no
    logs = {}
    for it in picked:
        it["run"](dry, logs.setdefault(id(it), []))
    if not any(logs.values()):
        return []
    return summary(its, picked, logs, dry)


def uninstall(yes=False, dry=False):
    log = []
    bindir, _ = bin_dir()
    targets = [os.path.join(bindir, t) for t in TOOLS] + [home(".claude", "skills", "odoo"), home(".agents", "skills", "odoo")]
    for dst in targets:
        if os.path.islink(dst) and os.path.realpath(dst).startswith(project.REPO):
            log.append(f"unlink {dst}")
            if not dry:
                os.unlink(dst)
                for up in (os.path.dirname(dst), home(".agents")):     # ~/.claude is Claude Code's: kept
                    if "skills" in dst and os.path.isdir(up) and not os.listdir(up):
                        os.rmdir(up)                    # the skills folder install made (and ~/.agents), now empty
    for agent, have, _add, rm in mcp_targets(bindir):
        if have and ask(f"Remove the odoo-agent MCP server from {agent}?", yes):
            log.append(f"mcp    {agent}: server 'odoo' removed")
            if not dry:
                rm()
    for f in agent_files():
        if os.path.exists(f):
            text = open(f).read()
            if MARK_START in text:
                a, b = text.index(MARK_START), text.index(MARK_END) + len(MARK_END)
                log.append(f"card   removed from {f}")
                rest = text[:a].rstrip("\n") + ("\n" if text[:a].strip() else "") + text[b:].lstrip("\n")
                if not dry:
                    if rest.strip():
                        open(f, "w").write(rest)
                    else:
                        os.remove(f)                      # it held only our card: the installer made it
    from . import detect
    agy = detect.agy_home()
    cfg = agy and os.path.join(agy, ".gemini", "config")
    if cfg and any(agy_state(cfg)) and ask("Remove the odoo-agent tools and skill from Antigravity CLI?", yes):
        agy_uninstall(cfg, dry, log)
    return log


# ── odoo-agent setup: change one installer choice later ──
SETUP_AGENTS = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity CLI",
                "agy": "Antigravity CLI"}
SETUP_USAGE = """odoo-agent setup                                   every installer choice and whether it is on
odoo-agent setup tools on|off <agent>              native tools (MCP server 'odoo'): claude, codex, antigravity
odoo-agent setup bridge on|off                     the host bridge for Antigravity CLI's sandbox (a user service)
odoo-agent setup odoo <major> <checkout path>      the Odoo checkout used for that version
odoo-agent setup scope cards|everywhere            work only in project folders with a card, or in every Odoo folder
odoo-agent setup enterprise <major> <path|none|auto>  that version's enterprise folder (auto: found next to the checkout)"""


def setup_show():
    from . import detect
    print("odoo-agent setup: what is on (change one: odoo-agent setup <what> on|off; restart the agent after)")
    head = None
    for it in items([]):
        if it["agent"] != head:
            head = it["agent"]
            print(head)
        name = it["label"].split(":")[0]
        state = "on " if it["done"] else "off"
        print(f"  {state}  {name}   ({it['setup']})")
    print("where it works: " + ("every Odoo folder" if project.scope_everywhere() else
                                 "only project folders with a card") + "   (odoo-agent setup scope cards|everywhere)")
    print("Odoo source per version   (odoo-agent setup odoo <major> <checkout path>)")
    majors = sorted({v for s in detect.checkouts() for v in [project.odoo_version(s).split(".")[0]] if v.isdigit()}
                    | set(detect.config().get("odoo", {})), key=lambda v: int(v) if v.isdigit() else 0)
    for v in majors:
        print(f"  {v:<4} {(detect.checkout_for(v) or 'none').replace(home(), '~')}")
    return 0


def setup(argv):
    """odoo-agent setup [what on|off [agent]]: reuses the installer's own item functions; -> exit code."""
    from . import detect
    if not argv:
        return setup_show()
    what, rest = argv[0], argv[1:]
    log = []
    if what == "odoo":
        if len(rest) != 2 or not rest[0].isdigit():
            print(SETUP_USAGE)
            return 2
        path = os.path.abspath(os.path.expanduser(rest[1]))
        got = project.odoo_version(path).split(".")[0] if os.path.exists(os.path.join(path, "odoo-bin")) else ""
        if got != rest[0]:
            print(f"odoo-agent setup: {path} is not an Odoo {rest[0]} checkout" + (f" (it is Odoo {got})" if got else
                                                                                     " (no odoo-bin)"))
            return 1
        cfg = detect.config()
        cfg.setdefault("odoo", {})[rest[0]] = path
        detect.save_config(cfg)
        print(f"Odoo {rest[0]}: {path.replace(home(), '~')} (in ~/.config/odoo-agent/config.json)")
        return 0
    if what == "scope":
        if rest[:1] not in (["cards"], ["everywhere"]):
            print(SETUP_USAGE)
            return 2
        cfg = detect.config()
        cfg["scope"] = rest[0]
        detect.save_config(cfg)
        print("odoo-agent works " + ("only in project folders with a card: elsewhere no tools, the commands "
                                     "say it is off (turn a folder on: odoo-agent panel, or odoo-agent init)"
                                     if rest[0] == "cards" else "in every Odoo folder") + "; restart the agents")
        return 0
    if what == "enterprise":         # the panel's Odoo versions page (Change / No enterprise), as a command
        if len(rest) != 2 or not rest[0].isdigit():
            print(SETUP_USAGE)
            return 2
        cfg, v, path = detect.config(), rest[0], rest[1]
        ent = cfg.setdefault("enterprise", {})
        if path == "auto":
            ent.pop(v, None)
        elif path == "none":
            ent[v] = ""
        else:
            full = os.path.abspath(os.path.expanduser(path))
            if not detect.modules_in(full):
                print(f"odoo-agent setup enterprise: {full.replace(home(), '~')} holds no module")
                return 1
            ent[v] = full
        if not ent:
            cfg.pop("enterprise")
        detect.save_config(cfg)
        print(f"Odoo {v}: enterprise " + {"auto": "found next to the checkout", "none": "none"}.get(path, path.replace(home(), "~"))
              + " (in ~/.config/odoo-agent/config.json)")
        return 0
    if what == "bridge" and rest[:1] in (["on"], ["off"]):
        bridge_set(rest[0] == "on", False, log)
        print("\n".join(log) if log else "bridge already off: nothing changed")
        return 0
    if what != "tools" or not rest or rest[0] not in ("on", "off"):
        print(SETUP_USAGE)
        return 2
    on = rest[0] == "on"
    agents = [SETUP_AGENTS.get(x.lower()) for x in rest[1:2]]
    if None in agents or not agents:
        print(SETUP_USAGE)
        return 2
    agy = detect.agy_home()
    agy_cfg = agy and os.path.join(agy, ".gemini", "config")
    present = {"Claude Code": os.path.isdir(home(".claude")), "Antigravity CLI": bool(agy),
               "Codex": os.path.isdir(home(".codex"))}
    for a in agents:
        if not present[a]:
            print(f"odoo-agent setup: {a} is not installed here")
            return 1
        if a == "Antigravity CLI":
            agy_tools(agy_cfg, on, False, log)
        else:
            for agent, have, add, rm in mcp_targets(bin_dir()[0]):
                if agent == a and have != on:
                    (add if on else rm)()
                    log.append(f"mcp    {a}: server 'odoo' " + ("-> odoo-agent mcp" if on else "removed"))
    print("\n".join(log) if log else f"{what} already {rest[0]} for {', '.join(agents)}: nothing changed")
    if log:
        print(f"restart {', '.join(agents)} to load it")
    return 0


def main(argv):
    yes, dry = "--yes" in argv, "--dry-run" in argv
    if "--help" in argv or "-h" in argv:      # before any look-around or question: --help used to run the install
        print(__doc__.strip())
        return 0
    if sys.version_info < (3, 10):
        sys.exit("odoo-agent needs Python 3.10+")
    for t in TOOLS:                      # some unzip tools drop the execute bit of a downloaded zip: the links would not run
        f = os.path.join(project.REPO, "bin", t)
        if not dry and os.path.isfile(f) and not os.access(f, os.X_OK):
            os.chmod(f, os.stat(f).st_mode | 0o111)
    if "--uninstall" in argv:
        # all or nothing: a [y/N] per part left MCP servers running the commands it had just removed
        plan = list(dict.fromkeys(uninstall(True, True)))      # a step logged twice is listed once
        if not plan or dry:
            print("\n".join(plan) or "nothing to remove")
            return 0
        if not yes:
            print("--uninstall would do this:\n" + "\n".join("  " + p for p in plan))
            if not sys.stdin.isatty():
                print("not a terminal: run ./install.sh --uninstall --yes (nothing was removed)")
                return 0
            if not ask("Remove all of the above?", False):
                print("nothing was removed")
                return 0
        log = uninstall(True, False)
        drop_backups(False, log)
        kept = [p.replace(home(), "~") for p in (home(".config", "odoo-agent"), home(".cache", "odoo-agent")) if os.path.isdir(p)]
        if os.path.isdir(home(".local", "bin")) and not os.listdir(home(".local", "bin")):
            log.append("kept   ~/.local/bin, now empty (other tools use it too; rmdir ~/.local/bin if none does)")
        if kept:   # the user's choices and project cards, and the rebuildable index: left for a reinstall
            log.append(f"kept   {', '.join(kept)} (your settings and project cards; the index cache). Remove them with "
                       f"rm -rf {' '.join(kept)}")
        print("\n".join(dict.fromkeys(log)))
        return 0
    log = install(argv)
    print("\n" + ("\n".join(log) if log else "nothing to do: already installed"))
    if not dry and log and log != ["nothing changed"]:     # nothing to do: no restart either
        print("\nnext: restart the agents above to load the changes; in a project folder, `odoo-agent init` writes its"
              " card (database, addons, python filled in); `odoo-agent setup` shows or changes any choice later")
    return 0


# ── backups: one per settings file, the user's own version from before odoo-agent's first change; a full uninstall
# removes it when the file is back to that version (a clean machine kept four stale .bak files) ──
BAK = ".bak-odoo-agent"


def _backup(path):
    """Kept once; replaced while the file holds nothing of ours (an install after an uninstall: the old backup would
    lose what the user changed in between)."""
    if os.path.exists(path) and (not os.path.exists(path + BAK) or "odoo-agent" not in open(path, errors="ignore").read()):
        shutil.copy(path, path + BAK)


def drop_backups(dry, log):
    """After a full uninstall: a backup equal to the file (or of a file that is gone because it was ours alone) goes;
    one that differs is kept and named."""
    from . import detect
    agy = detect.agy_home()
    for path in (home(".codex", "config.toml"), *([os.path.join(agy, ".gemini", "config", "mcp_config.json")] if agy else [])):
        bak = path + BAK
        if not os.path.exists(bak):
            continue
        same = os.path.exists(path) and open(path, "rb").read() == open(bak, "rb").read()
        if not same and path.endswith(".json") and os.path.exists(path):
            # the same settings in our indent=2 form: put the user's own file (and formatting) back
            try:
                same = json.load(open(path)) == json.load(open(bak))
            except ValueError:
                same = False
            if same and not dry:
                shutil.copy(bak, path)
        if same or not os.path.exists(path):
            log.append(f"rm     {bak} (your file is back to it)" if same else f"rm     {bak} (the file was ours alone)")
            if not dry:
                os.remove(bak)
        else:
            log.append(f"kept   {bak}: it differs from your current {os.path.basename(path)} (compare, then remove it)")
