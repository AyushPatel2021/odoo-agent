"""`screens`: open every screen of a module in a real browser, fast, and report the ones that break.

  odoo-agent screens [module_dir] [--budget seconds]     (on the project's database)
    backend: every window action of the module (its list / kanban / form, and the first record), as admin
    portal:  /my and the module's customer pages, as a portal customer who owns a record (the same setup as try)
    other apps: the forms of other models built on a view the module extends (the product variant form under the
             template form), on their first record, with the module's object buttons pressed there
    A screen fails on a JavaScript or RPC error, Odoo's error dialog, a 404 / 500 page, or nothing drawn in 20 s.

How: the ui engine (Odoo's own HttpCase + ChromeBrowser, kept warm): one browser for every screen, each a single
command of about a second, everything rolled back. Same database rules as try / test (cmd_try.db_choice).
"""
import os
import re
import shutil
import time

from . import cmd_try, project


def actions(moddir):
    """(name, xmlid) of the module's window actions, from its XML (records and the shorthand <act_window>)."""
    mod, out = os.path.basename(moddir), []
    for root, _d, fs in os.walk(moddir):
        if "/tests" in root or "/static" in root:
            continue
        for f in sorted(fs):
            if not f.endswith(".xml"):
                continue
            t = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
            for m in re.finditer(r'<record\b[^>]*\bid="([\w.]+)"[^>]*model="ir\.actions\.act_window"[^>]*>(.*?)</record>|'
                                 r'<record\b[^>]*model="ir\.actions\.act_window"[^>]*\bid="([\w.]+)"[^>]*>(.*?)</record>', t, re.S):
                xid, body = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
                if re.search(r'name="target">\s*new\s*<', body or ""):
                    continue                          # a wizard opens on a record: not a screen on its own
                name = re.search(r'name="name">([^<]+)<', body or "")
                out.append(((name.group(1).strip() if name else xid), xid if "." in xid else f"{mod}.{xid}"))
    return list(dict.fromkeys(out))


def client_actions(moddir):
    """(name, xmlid) of the module's client actions (a dashboard drawn in JavaScript)."""
    mod, out = os.path.basename(moddir), []
    for root, _d, fs in os.walk(moddir):
        if "/tests" in root or "/static" in root:
            continue
        for f in sorted(fs):
            if f.endswith(".xml"):
                t = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                for m in re.finditer(r'<record\b(?=[^>]*model="ir\.actions\.client")[^>]*\bid="([\w.]+)"[^>]*>(.*?)</record>', t, re.S):
                    name = re.search(r'name="name">([^<]+)<', m.group(2))
                    xid = m.group(1)
                    out.append(((name.group(1).strip() if name else xid), xid if "." in xid else f"{mod}.{xid}"))
    return list(dict.fromkeys(out))


def run(args):
    rest, budget, opts = cmd_try.options(args)
    moddir = cmd_try.module_dir(rest[0] if rest else None)
    mod = os.path.basename(moddir)
    card = project.find_card(moddir) or project.find_card(os.getcwd())
    # browser_tests: never = no Chrome in this folder (the panel: "screens and tours open Chrome")
    if cmd_try.rule(card, "browser_tests", opts["browser"], ("always", "never")) == "never":
        # where the rule comes from: a run looked for it in the card for four calls while the harness had set it
        whence = ("this run's environment (ODOO_AGENT_BROWSER_TESTS=never)" if os.environ.get("ODOO_AGENT_BROWSER_TESTS")
                  else f"the project card {card[1]}" if card else "the project card")
        print(f"screens of {mod} not opened: browser_tests: never, set by {whence}, so no Chrome here; do not look "
              "for a way around it: prove the screens with odoo-agent try (it opens every view through the ORM)")
        return 0
    if not (shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")):
        print(f"screens of {mod} not opened: no Chrome or Chromium on this machine; prove the screens with "
              "odoo-agent try (it opens every view through the ORM)")
        return 0
    on_card, question = cmd_try.db_choice(card, moddir, opts)
    if question:
        print(f"{cmd_try.QUESTION}\n  {question}")
        return 3
    from . import cmd_ui
    from .disk_cache import readable
    shots = os.path.join(readable(os.path.join("reports", "screens")), mod)    # a snapped agent opens them too
    shutil.rmtree(shots, ignore_errors=True)
    os.makedirs(shots, exist_ok=True)
    # the budget holds for the whole call: over MCP it is about 140 s (Antigravity cuts an MCP call at 3 minutes)
    sb = cmd_try.Sandbox(moddir, budget, "screens", on_card)
    probs, notes = [], []
    with sb:
        state = cmd_try.live.psql(sb.db, f"select state from ir_module_module where name = '{mod}'")
        if not state:                                 # a new module: Odoo installs only what its module list knows
            sb.odoo(["shell", "--no-http", "--log-level=error"], "screens_list",
                    stdin="env['ir.module.module'].update_list()\nenv.cr.commit()\n")
        _rc, log, timed = sb.odoo(["-u" if state == "installed" else "-i", mod, "--stop-after-init", "--no-http",
                                   "--log-level=warn"], "screens_install")
        errs = cmd_try.own_errors(cmd_try.records(log), mod)
        if timed or errs:
            probs.append(f"{mod} did not install: " + (cmd_try.explain(errs[-1], moddir) if errs else "out of time"))
            return cmd_try.say("screens", sb, probs, notes)
        engine = ({"path": moddir, "db": sb.db, "addons": sb.paths, "python": sb.py,
                   "ui_login": (card[0].get("ui_login") if getattr(sb, "own_db", False) and card else "") or "admin"}, None, "")
        t0, opened, skipped, look, db_data, later = time.time(), 0, [], [], {}, []
        # portal pages are looked at as a customer, which only the engine's own rolled-back server does: on the user's
        # running server every portal screen came back 'add --own', which the MCP tool cannot pass, and the agent
        # fell back to a shell run polled in the background
        if not cmd_ui.OWN and any(t.startswith("/") for _n, t in cmd_ui.screens_of(moddir)):
            cmd_ui.OWN = True
            notes.append("portal pages: looked at on the engine's own server (rolled back), not on yours")
        try:
            for i, (name, target) in enumerate(cmd_ui.screens_of(moddir)):
                if "<" in target:
                    skipped.append(target)            # a page with a parameter: reached from its list
                    continue
                if sb.left() < 15:                    # out of budget: the rest is named, each one call of its own
                    later.append(target)
                    continue
                kind = "portal" if target.startswith("/") else "backend"
                res = cmd_ui.call(engine, "check", {"target": target, "out": os.path.join(shots, f"{kind}_{i}.png"),
                                                    "login": "portal" if kind == "portal" else None}, db=sb.db)
                opened += 1
                bad = res.get("issues") or ([res["error"].splitlines()[0]] if res.get("error") else [])
                if bad:
                    probs.append(f"screen {name} ({target}): " + "; ".join(dict.fromkeys(bad))[:600])
                db_data.update(dict.fromkeys(res.get("db_data") or []))
                if res.get("screenshot"):
                    look.append(f"{name}: {res['screenshot']}")
            # a dashboard: open it and click each card that shows a count; its list must hold that many records
            for name, target in client_actions(moddir):
                if sb.left() < 30:
                    later.append(target)
                    continue
                res = cmd_ui.call(engine, "cards", {"target": target}, db=sb.db, timeout=max(60, int(sb.left())))
                opened += 1
                bad = res.get("issues") or ([res["error"].splitlines()[0]] if res.get("error") else [])
                if bad:
                    probs.append(f"dashboard {name} ({target}): " + "; ".join(dict.fromkeys(bad))[:900])
                if res.get("cards"):
                    notes.append(f"dashboard {name}: {len(res['cards'])} card(s) clicked: " + ", ".join(
                        f"{c['card'][:30]} {c['shown']}->{c['listed']}" for c in res["cards"][:10]))
            opened += _heir_forms(engine, sb, moddir, shots, probs, notes, later)
        finally:
            cmd_ui.stop(sb.db)
        notes.append(f"{opened} screens opened in {round(time.time() - t0)} s in Odoo's own browser test tool")
        if db_data:
            notes.append(f"already there in the database, not from {mod} (fix only if the request asks): " + " | ".join(db_data))
        if later:
            probs.append(f"not opened within the {budget} s budget ({len(later)} screens): {', '.join(later)}. Open "
                         "each with odoo_ui do=check target=<that target> (one call each), or run `odoo-agent screens "
                         f"{moddir} --budget 600` in a shell")
        if skipped:
            notes.append(f"not opened (a parameter in the route): {', '.join(skipped[:6])}")
        if look:
            notes.append("look at the screens (open the images): " + "; ".join(look[:12]))
        if not cmd_ui.screens_of(moddir):
            notes.append("no window action and no customer page in the module: nothing to open")
    return cmd_try.say("screens", sb, probs, notes)


def _heir_forms(engine, sb, moddir, shots, probs, notes, later):
    """The forms of OTHER apps built on a view the module extends (the product variant form under the template
    form): opened on their first record, the module's object buttons pressed there. Only the module's own menus were
    opened, so a button whose method exists on the template only crashed on the variant form at the first click."""
    from . import cmd_ui
    from .index import Index
    from .verify_view_heirs import module_heirs
    try:
        src, roots = project.resolve_roots(None, project.find_card(moddir), cwd=moddir)
        found = module_heirs(Index(src, roots, quiet=True, fresh=False), moddir)
    except (Exception, SystemExit):  # noqa: BLE001  (an extra look, never a reason to fail screens)
        return 0
    opened = 0
    for model, (view, buttons) in sorted(found.items()):
        rid = cmd_try.live.psql(sb.db, f"select id from {model.replace('.', '_')} order by id limit 1")
        if not rid or not rid.strip().isdigit():
            notes.append(f"{model} ({view}, built on a view {os.path.basename(moddir)} extends): no record to open it on")
            continue
        if sb.left() < 15:
            later.append(f"{model},{rid.strip()}")
            continue
        target = f"{model},{rid.strip()}"
        res = cmd_ui.call(engine, "check", {"target": target, "out": os.path.join(shots, f"heir_{model}.png")}, db=sb.db)
        opened += 1
        bad = res.get("issues") or ([res["error"].splitlines()[0]] if res.get("error") else [])
        if bad:
            probs.append(f"{model} form ({view}: built on a view the module extends) {target}: " + "; ".join(dict.fromkeys(bad))[:600])
            continue
        for b in buttons:
            if sb.left() < 10:
                break
            res = cmd_ui.call(engine, "click", {"target": f"button[name={b}]"}, db=sb.db)
            err = res.get("error") or "; ".join(res.get("issues") or [])
            if err.startswith("nothing visible to click"):
                notes.append(f"{model} {rid.strip()}: button {b} not shown there (its invisible / groups); not pressed")
            elif err:
                probs.append(f"button {b} on the {model} form ({view}, built on a view the module extends): {err[:400]}")
            cmd_ui.call(engine, "open", {"target": target}, db=sb.db)
    if found:
        notes.append("forms of other apps built on views the module extends, opened too: " + ", ".join(sorted(found)))
    return opened
