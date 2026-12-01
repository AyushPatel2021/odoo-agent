"""odoo-agent: answers "what really exists in this Odoo" from the source and the database, in one call.

  odoo-agent init [folder] [--print] [--force]  write this project's card, filled in (db, addons, python, run)
  odoo-agent setup [tools on|off [agent] | odoo <major> <path>]   show / change the installer's choices
  odoo-agent shell [--rollback] [--no-mail] [--no-print] [--safe] [script.py | -]   a scenario script, no side effects
  odoo-agent mail preview <template> <record> [--html F] [--shot [F.png]]   an e-mail rendered, no UI, nothing sent
  odoo-agent edited [module ...] [--db NAME]   views and e-mail templates edited in the database that differ from their
                                       XML (a code change would overwrite them)
  An agent may run every command here, the settings ones too (init, init --set key=value, setup, panel),
  when the user asks it to set odoo-agent up, turn it on / off, or change a project card.
  odoo-agent panel [--port N] [--no-open]        the same choices, cards, databases and agents in a local page
  odoo-agent cache clean                        drop stale cache files, give the indexes' free space back
  odoo-agent db [list [major] | drop <name>]     the databases per version (size, modules, card); drop one + filestore
  odoo-agent info                               version, addons roots, db filter, project card
  odoo-agent --version                          this tool's own version (release, commit and date)
  odoo-agent env                                running servers (port, db, upgrade?), the project db, python, free ports
  odoo-agent show <target>                      the exact code of one unit, numbered, chain-aware:
        sale.order.action_confirm | sale.order action_confirm   method/field: base, your overrides, super() target
        sale.view_order_form                    view / record / template (+ who inherits it)
        BaseModel.write | float_compare         framework and helper Python
        ListController | ListController.setup   JS components, classes, methods, functions, registry entries
        path/to/file.py:123                     the whole unit around a line (instead of sed -n slices)
  odoo-agent outline <file | module>            every unit with its line range
  odoo-agent map [module]                       one page: models, overrides, menus/actions/buttons/crons/routes, views, JS
  odoo-agent trace <menu | action | model.method> [--depth N]   click -> action -> views -> buttons -> super() chain -> calls
  odoo-agent triggers <model> <field>           everything that runs when it changes: computes, onchange, overrides, automations
  odoo-agent writers <model> <field> [--all]    every place that SETS it; flags write-once guards and overwriting create/write
  odoo-agent fixpoints <model.method | file:line>   where Odoo would fix a wrong value: chain, hooks + overriders,
                                                callers, whole lists, core path + its context flags
  odoo-agent impact [--since rev]               what a diff touches and can break; install mistakes; tests to run
  odoo-agent uses <model.member | model | xml_id | js_name>   every use, in which unit, certain/likely/ambiguous
  odoo-agent where <model> [member | --fields [word] | --methods [word | --all] | --views]
  odoo-agent where --xmlid <id> | --grep <text> | '$scss-var' | .css-class | <module>/static/<file>  (front end)
  odoo-agent sheet <model> [--view list]        live merged truth from the database (read-only)
  odoo-agent query <model> [domain] [f1,f2] [--limit N --order "f desc" --count --group f --archived]
                                                read real data via the ORM; names validated before it runs
  odoo-agent why <login> <menu | model,id | action xml id | /route>   why that user cannot see / open / do it (read-only)
  odoo-agent compare <verA> <verB> <target>     the same model / member / xml id / symbol in two Odoo versions
  odoo-agent history [status | snapshot]        a folder without git: what changed since the session started
  odoo-agent sync [--dry-run]                   your running server up to date: upgrade for XML / data, a
                                                background restart for Python, nothing for JS / SCSS
  odoo-agent ui open|check|shot|click|fill|save|tour|hoot|save-test|stop   the real screen in Odoo's own browser
                                                tool, kept warm (about 1 s a command), every change rolled back
  odoo-agent try [module_dir] [--budget s]       install + use it on the project's database: views, buttons, crons, routes
  odoo-agent screens [module_dir] [--db ..]      every backend + portal screen of the module in a real browser, ~1 min
  odoo-agent test [module_dir] [--changed f,..] [--db ..] [--browser always|never] [--js] [--test Class.method]   its own tests (--js: only the JS tests, seconds)
  odoo-agent skeleton <module> [--model x.y] [--depends a,b] [--dir PATH] [--portal] [--portal-path /my/x] [--wizard] [--report] [--demo]   a core-shaped module
  odoo-agent access [module_dir] [--write]      its access file in this version's format (20: ir.access.csv), old rows converted
  odoo-agent example <words> | --modules <request>   where core already does a pattern (file:line) / the closest core modules
  odoo-agent check [files | --since rev]        Odoo mistakes in the lines you added
  odoo-agent verify [--patch <diff|answer.md>]  cross-file checks: view fields exist, files registered, depends
  odoo-agent audit <module folder>              every problem of the module, old code too (verify leaves old problems alone)
  odoo-agent facts                              this Odoo version's verified facts and traps (only this version)
  odoo-agent error "<traceback|message>" [model.method ...]  frames -> code; singleton -> the empty field
  odoo-agent render <model> <view type>         a screen element by element, which module adds each (project marked)
  odoo-agent senders <model>                   what sends mail / runs on a model, as which user, project first
  odoo-agent pick <file | - | text> [--full]    a pasted Odoo Lens pick or xpath -> view / template source,
                                                a TESTED inherit xpath + snippet, the .scss source of its CSS rules
  odoo-agent mcp                                the same answers as native agent tools (MCP over stdio)
  odoo-agent picker [--print]                   the Odoo Lens bookmark page (--print: only the link)
  odoo-agent card                              the tool card (for other agents' global instructions)

Options: -d <db> | -d all (filter to installed modules; default: the card's db), -p <addons,path>,
--rebuild, --full (no line cap), --all (every definition), --module <name> (only that module's body).
"""
import contextlib
import io
import os
import signal
import subprocess
import sys

from . import project


class _Lazy:
    """A command module imported on first use: importing all of them up front cost about 0.09 s per command."""
    def __init__(self, name):
        self._name = name

    def __getattr__(self, attr):
        import importlib
        return getattr(importlib.import_module(f"odoo_agent.{self._name}"), attr)


cmd_compare, cmd_env, cmd_impact, cmd_map, cmd_query, cmd_trace, cmd_outline, cmd_sheet, cmd_show, cmd_uses, cmd_where = (
    _Lazy(n) for n in ("cmd_compare", "cmd_env", "cmd_impact", "cmd_map", "cmd_query", "cmd_trace", "cmd_outline",
                       "cmd_sheet", "cmd_show", "cmd_uses", "cmd_where"))
from .index import Index, Stale, rescan

HERE = os.path.dirname(os.path.realpath(__file__))


def parse(argv):
    opts = cmd_show.Opts()
    opts.path, opts.db, opts.rebuild, opts.refresh = None, None, False, False
    args, it = [], iter(argv)
    for a in it:
        if a in ("-p", "--path"):
            opts.path = next(it, None)
        elif a in ("-d", "--db"):
            opts.db = next(it, None)
        elif a == "--rebuild":
            opts.rebuild = True
        elif a == "--refresh":
            opts.refresh = True
        elif a == "--full":
            opts.full = True
        elif a == "--all":
            opts.all = True
        elif a == "--module":
            opts.module = next(it, None)
        elif a == "--resolved":
            opts.resolved = True
        elif a == "--xpath":
            opts.xpath = next(it, None)
        else:
            args.append(a)
    return args, opts


def context(opts):
    card = None if opts.path else project.find_card(os.getcwd())
    src, roots = project.resolve_roots(opts.path, card)
    db = opts.db
    if db is None and card and card[0].get("db", "?") != "?":
        db = card[0]["db"]
    return card, src, roots, (None if db == "all" else db)


def live_card(card, db, roots):
    """The card a live (read-only, rolled back) command runs with: --db names its database, also in a folder with no
    card (a run folder's own database: 'query: needs a project card for this folder')."""
    if not db:
        return card
    if card:
        return (dict(card[0], db=db),) + tuple(card[1:])
    return ({"db": db, "addons": ",".join(roots)}, f"(no project card: --db {db})", "")


def cmd_info(card, src, roots, db):
    print(f"odoo {project.odoo_version(src) if src else '?'}  source: {src}")
    for r in roots:
        print(f"  {'core   ' if project.is_core(r, src) else 'project'} {r}")
    print(f"  db filter: {db or 'none (all available modules)'}")
    if card:
        rules = {k: card[0].get(k, "ask") for k in ("test_db", "browser_tests")}
        print("  try/test rules: " + ", ".join(f"{k}: {v}" for k, v in rules.items())
              + "  (ask = the tool asks; set with --remember)")
        print(f"\n## project card: {card[1]}\n{card[2]}")


def main(argv=None):
    try:
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    except ValueError:                     # called on a worker thread (the panel): only the main thread may set it
        pass
    argv = sys.argv[1:] if argv is None else argv
    project.session_start_env()            # run from the agent's shell: its session's start, as the MCP server knows it
    project.db_login_env()                 # the card's database login, for every Odoo / psql the tool runs
    if argv[:1] in (["--version"], ["version"]):      # a copy has no .git: the stamp git archive filled in
        print(f"odoo-agent {project.tool_version()}")
        return 0
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(_agent_note() + __doc__)
        return 0
    if "--help" in argv[1:] or "-h" in argv[1:]:     # `init --help` ran init, `panel --help` started the panel
        print(_agent_note() + _usage(argv[0]))
        return 0
    from . import bridge
    if argv[0] == "bridge":                       # on the host: runs the commands of agents in a strict snap
        return bridge.run(argv[1:])
    if argv[0] != "mcp" and bridge.in_snap():     # in the snap: Odoo, its Python and psql only run on the host
        return bridge.forward("odoo-agent", argv)
    if argv[0] == "mcp":                          # native agent tools over stdio
        from . import mcp_server
        return mcp_server.serve()
    if argv[0] == "card":               # the tool card, for AGENTS.md / other agents' global instructions
        from .tool_card import CARD
        print(CARD)
        return 0
    if argv[0] == "on":                 # is odoo-agent on in this folder? (the snap's MCP server asks the host)
        print("on" if project.agent_on(os.getcwd()) else "off")
        return 0
    if argv[0] not in ("init", "cache", "panel", "setup", "picker", "history", "card", "db") and not project.agent_on(os.getcwd()):
        # off in this folder (`agent: off`, or no card while odoo-agent works only in folders with one)
        print(project.OFF_HERE)
        return 0
    if argv[0] in ("try", "test", "screens"):     # the card's `allow:` (panel > Permissions) holds from the shell too
        from .permissions import refused_action
        why = refused_action({"tool_name": "Bash", "tool_input": {"command": f"odoo-agent {argv[0]}"}}, os.getcwd())
        if why:
            print(why)
            return 1
    if argv[0] == "verify":             # odoo-check incl. cross-file checks; `verify --patch answer.md`
        argv = ["check"] + argv[1:]
    if argv[0] == "audit":              # every problem of a module, old ones too (a review, before a migration)
        argv = ["check", "--scope", "module"] + argv[1:]
    if argv[0] == "check":              # standalone tool, still its own script
        return subprocess.call([os.path.join(project.REPO, "bin", "odoo-check")] + argv[1:])
    if argv[0] == "init":               # the project card, filled in from this machine
        return __import__("odoo_agent.cmd_init", fromlist=["run"]).run(argv[1:])
    if argv[0] == "db":                 # the panel's Databases page: list per version, drop with its filestore
        return __import__("odoo_agent.cmd_db", fromlist=["run"]).run(argv[1:])
    if argv[0] == "cache":              # stale pickles + free index pages (the cache can grow past 1 GB)
        return __import__("odoo_agent.disk_cache", fromlist=["cache_command"]).cache_command(argv[1:])
    if argv[0] == "panel":              # the local setup page: checkouts, project cards, databases, agents
        return __import__("odoo_agent.cmd_panel", fromlist=["run"]).run(argv[1:])
    if argv[0] == "setup":              # show / change one installer choice without re-running install
        return __import__("odoo_agent.install", fromlist=["setup"]).setup(argv[1:])
    if argv[0] == "picker":             # the Odoo Lens bookmarklet: no checkout, no database
        return __import__("odoo_agent.cmd_picker", fromlist=["run"]).run(argv[1:])
    if argv[0] == "history":            # the private change history of a project folder without git
        return __import__("odoo_agent.history", fromlist=["run"]).run(argv[1:])
    if argv[0] == "sync":               # the user's running server brought up to date (upgrade / restart)
        return __import__("odoo_agent.server_sync", fromlist=["run"]).run(argv[1:])
    if argv[0] == "facts":              # this checkout's version facts only (references/versions.md mixes 17 to 20)
        return facts_command()
    if argv[0] == "ui":                 # Odoo's own browser engine: resolves targets itself, no index
        from . import cmd_ui
        return cmd_ui.run(None, None, project.find_card(os.getcwd()), None, argv[1:]) or 0
    if argv[0] in ("try", "test", "screens"):   # a database of their own: no index, no card db needed
        return __import__(f"odoo_agent.cmd_{argv[0]}", fromlist=["run"]).run(argv[1:])
    args, opts = parse(argv)           # options may come before or after the command
    if not args:
        print(__doc__)
        return 0
    cmd, args = args[0], args[1:]
    card, src, roots, db = context(opts)
    if cmd == "info":
        return cmd_info(card, src, roots, db) or 0
    if cmd == "skeleton":
        return __import__("odoo_agent.cmd_skeleton", fromlist=["run"]).run(src, args) or 0
    if cmd == "access":                 # the access file in this version's format (20: ir.access.csv, operation column)
        return __import__("odoo_agent.cmd_access", fromlist=["run"]).run(src, args) or 0
    if cmd == "compare":
        return cmd_compare.run(src, card, args) or 0
    if cmd == "env":
        return cmd_env.run(card, src) or 0
    if cmd == "shell":                  # odoo-bin shell with --rollback / --no-mail / --no-print guards
        return __import__("odoo_agent.cmd_shell", fromlist=["run"]).run(src, live_card(card, opts.db, roots), args) or 0
    if cmd == "mail":                   # a template rendered on a record, no UI (rolled back, nothing sent)
        return __import__("odoo_agent.cmd_mail", fromlist=["run"]).run(src, live_card(card, opts.db, roots), args) or 0
    if cmd == "sheet":
        return cmd_sheet.run(src, live_card(card, opts.db, roots), args, opts.refresh) or 0
    if cmd == "why":
        return __import__("odoo_agent.cmd_why", fromlist=["run"]).run(src, live_card(card, opts.db, roots), roots, args) or 0
    if cmd == "outline" and args and os.path.isfile(args[0]):
        return cmd_outline.run(None, args, src) or 0   # a file needs no index
    commands = {"where": lambda ix: cmd_where.run(ix, args), "show": lambda ix: cmd_show.run(ix, args, opts),
                "outline": lambda ix: cmd_outline.run(ix, args, src),
                "uses": lambda ix: cmd_uses.run(ix, args, opts),
                "map": lambda ix: cmd_map.run(ix, args, opts),
                "query": lambda ix: cmd_query.run(ix, src, live_card(card, opts.db, roots), args),
                "trace": lambda ix: cmd_trace.run(ix, args),
                "impact": lambda ix: cmd_impact.run(ix, args),
                "triggers": lambda ix: __import__("odoo_agent.cmd_triggers", fromlist=["run"]).run(ix, args),
                "writers": lambda ix: __import__("odoo_agent.cmd_writers", fromlist=["run"]).run(ix, args),
                "fixpoints": lambda ix: __import__("odoo_agent.cmd_fixpoints", fromlist=["run"]).run(ix, args),
                "error": lambda ix: __import__("odoo_agent.cmd_error", fromlist=["run"]).run(ix, args),
                "render": lambda ix: __import__("odoo_agent.cmd_render", fromlist=["run"]).run(ix, args),
                "senders": lambda ix: __import__("odoo_agent.cmd_senders", fromlist=["run"]).run(ix, args),
                "example": lambda ix: __import__("odoo_agent.cmd_example", fromlist=["run"]).run(ix, args),
                "edited": lambda ix: __import__("odoo_agent.cmd_edited", fromlist=["run"]).run(
                    ix, live_card(card, opts.db, roots), args),
                "pick": lambda ix: __import__("odoo_agent.cmd_pick", fromlist=["run"]).run(
                    ix, args + (["--full"] if getattr(opts, "full", False) else []))}
    if cmd not in commands:
        print(f"odoo-agent: unknown command {cmd!r}\n{__doc__}", file=sys.stderr)
        return 2
    for _attempt in range(3):
        ix = Index(src, roots, db=db, rebuild=opts.rebuild)
        buf = io.StringIO()    # print only a complete, fresh answer
        try:
            with contextlib.redirect_stdout(buf):
                commands[cmd](ix)
        except Stale as st:
            print(f"odoo-agent: {st.name} changed since it was indexed, rescanning it", file=sys.stderr)
            rescan(ix.con, src, st.root, st.name, st.path)
            continue
        except SystemExit:
            sys.stdout.write(buf.getvalue())
            raise
        sys.stdout.write(buf.getvalue())
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())


def facts_command():
    """The facts of this checkout's Odoo only: the ones read from its source (the brief's) and its section of
    skills/odoo/references/versions.md. The whole file mixes 17 to 20, and a 19 session has no use for 20's."""
    src = project.find_source(os.getcwd())
    if not src:
        print("odoo-agent facts: no Odoo checkout found from this folder (run it from the project folder)")
        return 1
    import re
    from .version_facts import facts
    ver = project.odoo_version(src)
    major = re.match(r"(?:saas-)?(\d+)", ver or "")
    print(f"Odoo {ver} ({src}): verified facts of THIS version only")
    print("\n".join(f"- {f}" for f in facts(src)))
    text = open(os.path.join(project.REPO, "skills", "odoo", "references", "versions.md"), encoding="utf-8").read()
    sec = re.search(rf"^## {major.group(1)}\n(.*?)(?=^## |\Z)", text, re.M | re.S) if major else None
    if sec:
        print(sec.group(1).rstrip())
    return 0


# ── <command> --help: agents ask a command for its usage before using it; every command took
# --help as an argument (init wrote a card, panel started its server, where / show / example looked "--help" up) ──
def _usage(cmd):
    out, take = [], False
    for line in __doc__.split("\n"):
        if line.startswith("  odoo-agent "):
            take = line.split()[1] == cmd
        elif not line.startswith("      "):
            take = False
        if take:
            out.append(line)
    return "\n".join(out) if out else __doc__


def _agent_note():
    """Inside an agent session the commands are its odoo_* tools already: an Antigravity build spent 4 shell calls
    reading `--help` / `info` / `skeleton --help` before its first look-up."""
    from . import bridge
    if not (bridge.in_snap() or os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("ODOO_AGENT_FROM_SNAP")):
        return ""
    return ("(In this agent session these commands are your odoo_* tools: odoo_where, odoo_show, odoo_skeleton, "
            "odoo_verify, odoo_test, odoo_try, odoo_ui ... Call the tool; its description has the arguments.)\n\n")
