"""`odoo-agent mcp`: the tool as NATIVE agent tools (Model Context Protocol over stdio, stdlib only).

Small models pick tools from their tool list (Grep, Read) and rarely type an unfamiliar shell command, so the
same answers are offered here as first-class tools: odoo_show, odoo_where, odoo_map, odoo_uses, odoo_trace,
odoo_triggers, odoo_writers, odoo_fixpoints, odoo_outline, odoo_fields, odoo_compare, odoo_pick, odoo_verify, odoo_try, odoo_test, odoo_query. Each runs the CLI in-process in the session's working directory.

  claude --mcp-config '{"mcpServers": {"odoo": {"command": "odoo-agent", "args": ["mcp"]}}}'
"""
import contextlib
import io
import os as _os                 # the dispatcher imports os locally (a local name there)
import os
import json
import re
import sys

PROTOCOL = "2024-11-05"

TOOLS = [
    # several targets in one call, like odoo_where: a model that sends one tool call per turn otherwise spends a
    # turn per shown member
    ("odoo_show", "Exact source code of Odoo things by name, with every override in super() order: a field or "
     "method (`sale.order.action_confirm`), a view/record xml id (`sale.view_order_form`), a JS component, or "
     "`path/file.py:123` (the whole unit around that line). Several targets separated by commas are shown in ONE "
     "call. Use this INSTEAD of Grep/Read/sed for Odoo code. A view / QWeb / OWL template: resolved=true gives its "
     "FINAL arch after every inheritance (each node marked with the module that added or changed it); xpath=<expr> "
     "tests your inherit xpath on that final arch before you write it (the node it locates, or the closest).",
     {"target": "model.member | xml_id | JsName | path/file.py:line; several separated by commas",
      "resolved": "optional, true: the final arch of a view / template after every inheritance",
      "xpath": "optional: an inherit xpath to test on the view / template's final arch, e.g. //field[@name='partner_id']"},
     ["target"], "show"),
    ("odoo_where", "Does it exist, and where? `model` alone lists every class defining/extending it; with `member` "
     "(a field or method name) it lists every definition with its signature or field definition, including "
     "Studio/database-only fields, the EFFECTIVE copy/store/readonly after ORM defaults, and SQL constraints on it. NOT FOUND means it does not exist: do not invent it. "
     "Front end: `model` = a SCSS variable ($o-brand-primary) or CSS property (--x): where it is defined and used; a "
     "CSS class (.o_form_label): the rules that style it and the templates that put it on; a static file "
     "(module/static/...): the asset bundles that load it, or that it is in none.",
     {"model": "e.g. sale.order, or $o-brand-primary / .o_form_label / module/static/src/x.js", "member": "optional field or method name; several of the same model separated by "
                                       "commas are checked in ONE call (e.g. partner_id, amount_total, action_confirm)"}, ["model"],
     lambda a: ["where", a["model"]] + ([a["member"]] if a.get("member") else [])),
    ("odoo_fields", "All fields of a model (name, type, module), Studio/database-only fields included. Use it "
     "before writing a view, domain or vals dict.",
     {"model": "e.g. project.project"}, ["model"], lambda a: ["where", a["model"], "--fields"]),
    ("odoo_facts", "The verified facts and traps of THIS Odoo version only (list tag, access file, OWL, search "
     "methods, renamed fields ...). Read it once before writing code for an Odoo version you are not sure of.",
     {}, [], lambda a: ["facts"]),
    ("odoo_map", "One page explaining a module: models it defines/extends, core methods it overrides, menus, "
     "actions, buttons, crons, routes, views, JS. Use it FIRST on an unfamiliar module instead of reading its files.",
     {"module": "technical module name, e.g. sale_stock"}, ["module"], lambda a: ["map", a["module"]]),
    ("odoo_outline", "Everything in a file (classes, fields, methods, records, components) with line ranges, "
     "without reading the whole file.",
     {"path": "path to a .py / .xml / .js file, or a module name"}, ["path"], lambda a: ["outline", a["path"]]),
    ("odoo_uses", "Every place a field/method/xml id/JS symbol is used, labelled certain / likely / ambiguous, "
     "with the method or view each use sits in. Use before changing or removing something.",
     {"target": "model.member | xml_id | name"}, ["target"], lambda a: ["uses", a["target"]]),
    ("odoo_trace", "From a click to the code: for a menu/action xml id the views and every button with its method; "
     "for `model.method` what reaches it (buttons, crons, callers), its super() chain in run order and what each "
     "definition calls.",
     {"target": "model.method | menu or action xml id"}, ["target"], lambda a: ["trace", a["target"]]),
    ("odoo_triggers", "Everything that runs when a field changes: computed fields depending on it, onchange, "
     "constraints, write() overrides, tracking, and the database's automation rules with their actions.",
     {"model": "e.g. project.task", "field": "e.g. state"}, ["model", "field"],
     lambda a: ["triggers", a["model"], a["field"]]),
    ("odoo_writers", "Every place that SETS a field (the opposite of odoo_triggers): computes, create/write overrides, "
     "write()/create()/copy() calls and assignments in any module, each with the conditions it runs under. Flags "
     "WRITE-ONCE computes (`if not rec.field:` keeps a stale value) and create/write overrides that OVERWRITE the "
     "value the caller passed. Use it when a value is stale, wrong or different from what the code passes.",
     {"model": "e.g. mrp.production", "field": "e.g. date_deadline"}, ["model", "field"],
     lambda a: ["writers", a["model"], a["field"]]),
    ("odoo_fixpoints", "Before writing a bug fix: where Odoo's developers would fix a wrong value. For the method that "
     "produces it: its definitions in run order (conditional super() marked), the hooks it calls and which modules "
     "override them, its other callers, lists it loops over, and core methods setting the same fields with the context "
     "flags core passes. Fix there, not on the one reported caller.",
     {"target": "model.method | file:line of the method producing the wrong value"}, ["target"],
     lambda a: ["fixpoints", a["target"]]),
    ("odoo_compare", "How the same method / field / model / xml id differs between another Odoo version and THIS "
     "checkout: definition diff plus who overrides it in each. Use it when the user says it worked in an older version, "
     "or asks to compare e.g. 19 and 20 code flow. A module name: everything it builds on (methods / fields it "
     "overrides, views it inherits, components it patches), each changed, gone or the same: a migration's to-do list.",
     {"target": "model.member | model | xml_id | JS symbol | module", "other_version": "e.g. 19 (an OLDER or different major version)"},
     ["target", "other_version"], "compare"),
    ("odoo_error", "Start here for a bug with an error: paste the traceback or message. Maps every traceback frame to "
     "the method in this checkout (project frames marked); for 'Expected singleton: X()' lists the X-valued fields used "
     "on that path and how each gets its value, so the EMPTY one stands out. Optional: methods on the path.",
     {"error": "the traceback or error message", "methods": "optional: space-separated model.method on the path"},
     ["error"], lambda a: ["error", a["error"]] + (a.get("methods") or "").split()),
    ("odoo_render", "What a screen is made of: the primary view of that type and EVERY view inheriting it, with the "
     "fields / widgets each module adds (project modules marked). Use it to find which element the user means "
     "('the projects list on the card') and which module owns it, before changing a view.",
     {"model": "e.g. project.project", "view_type": "kanban | form | list | search | ..."}, ["model", "view_type"],
     lambda a: ["render", a["model"], a["view_type"]]),
    ("odoo_senders", "What ACTUALLY sends mail or runs on a model here: crons (and the user they run as: no user = "
     "superuser, shown as OdooBot), methods sending mail and whether they set an author, mail templates, follower "
     "subscriptions. Project code first; modules the project does not depend on are flagged as likely red herrings.",
     {"model": "e.g. account.move"}, ["model"], lambda a: ["senders", a["model"]]),
    ("odoo_pick", "The user pasted an `[odoo-agent pick]` block (Odoo Lens on a live Odoo page)? "
     "Call this FIRST with the whole block: the OWL components (class file:line, template, patches, registry), the "
     "backend view or QWeb / portal / website template after inheritance, an inherit xpath TESTED to match exactly "
     "that element with a ready snippet, and the .scss / .css source of its CSS rules.",
     {"pack": "the whole pasted text: the [odoo-agent pick] block, or the one xpath line (Alt+click)",
      "full": "true: every section (the whole component chain, patches, css source, next steps); default short"},
     ["pack"], lambda a: ["pick", a["pack"]] + (["--full"] if str(a.get("full", "")).lower() in ("true", "1", "yes") else [])),
    ("odoo_verify", "Check your work BEFORE you answer. Wrote or edited files? Call it with NO arguments: it checks "
     "every changed / new file of the repository (a whole new module included). Answering with a patch? Pass the "
     "diff. Reports what crashes at install or at runtime in THIS Odoo version (APIs that do not exist here, old "
     "access files, view schema errors, forbidden directives, wrong selection values, invented imports), view "
     "fields that do not exist, broken related/@api.depends paths, unregistered files, missing depends. Read-only.",
     {"diff": "optional: unified diff text, paths relative to the repository root",
      "scope": "optional: changes (default: what this change wrote; problems already in old code are left alone and "
               "counted) or module (every problem of the module, old ones too: a migration, a review, 'fix all bugs')",
      "module": "optional, with scope=module: the module folder or name to check whole"}, [], "verify"),
    ("odoo_skeleton", "Start a NEW module shaped like a core document (sale.order / crm.lead): workflow model, list, "
     "form, kanban, search, pivot, graph, action, app menu, user / manager groups, access rows, tests; wizard=true adds a "
     "cancel wizard, report=true a PDF report, demo=true demo records (each only when the request asks for one); portal=true adds customer pages like helpdesk. Read from THIS checkout, so tags and file formats match "
     "this Odoo version: rename and extend it.",
     {"module": "technical name of the new module", "model": "optional: e.g. x.claim, or every model of your design comma-separated (x.claim,x.claim.line,x.claim.type): the first is the main document, each other gets a model, list / form, action, menu and access rows", "depends": "optional: e.g. base,mail",
      "dir": "optional: folder to write it in (default: the working directory)",
      "portal": "optional: true for customer pages (My Account card, list, record page with messages)",
      "portal_path": "optional: the portal URL the user asked for, e.g. /my/loans (implies portal; default "
                     "/my/<module-with-dashes>)",
      "wizard": "optional: true for a cancel wizard (a popup asking why)",
      "report": "optional: true for a PDF report of the record",
      "demo": "optional: true for demo records in every state (Odoo 19+ loads them only into a database made with demo data)",
      "settings": "optional: true for a Settings page section (res.config.settings) in this version's markup",
      "extension": "optional: true for a module that only extends core models (fields on res.partner / sale.order): "
                   "manifest and packages, no model, group or menu of its own"}, ["module"],
     lambda a: ["skeleton", a["module"]] + [x for k in ("model", "depends", "dir") if a.get(k) for x in (f"--{k}", a[k])]
     + (["--portal-path", a["portal_path"]] if a.get("portal_path") else [])
     + [f"--{k}" for k in ("portal", "wizard", "report", "demo", "settings", "extension") if str(a.get(k, "")).lower() in ("true", "1", "yes")]),
    ("odoo_example", "Where core Odoo already does a pattern (e.g. 'portal list detail create', 'return picking'), "
     "with file:line to copy from. modules=true: the closest core modules to a whole request instead.",
     {"words": "the pattern, or the request text when modules=true", "modules": "optional: true for the closest modules"},
     ["words"], lambda a: ["example"] + (["--modules"] if str(a.get("modules", "")).lower() in ("true", "1", "yes") else [])
     + a["words"].split()),
    ("odoo_try", "Install the module you wrote and use it: opens every view, renders reports, clicks every button, "
     "runs every cron, calls public routes, upgrades once more. Each crash comes back with the file:line in your "
     "module. Use it after a backend change, before you finish (about 1 minute). It runs ON the project's database "
     "(the card's db, the one database of the project): only the install / upgrade of the module stays; its test "
     "users, test records, clicks, jobs, pages and route calls are rolled back, so there is nothing to clean up "
     "(never delete records by name after it). No mail leaves a run.",
     {"module_dir": "optional: the module folder (default: the module around the working directory)",
      "budget": "optional: seconds (default 300)"}, [], "try"),
    ("odoo_ui", "The real screen in Odoo's own browser test tool, kept warm (about a second per command, every change "
     "rolled back). Use it ONLY for a UI change (view, template, portal / website page, dashboard, JS) or a whole new "
     "module. do=check target=<action / menu xmlid | model | model,id | menu path | /url> (errors + screenshot, then "
     "it clicks each menu / tab / nav button of the page and reports each click: OK or the error it threw), "
     "do=shot target=.. ref=<the user's design png> (your screen beside it in one picture; a dark variant too when the "
     "page has one), "
     "do=click target=<label | a button's name= e.g. action_approve | css>, do=fill field=<name> value=<text>, "
     "do=type value=<text> keys=Enter,Tab (real key strokes into the element you clicked: a widget's own input, a list cell), "
     "do=save, do=download target=<report xmlid | /url> (a real PDF), do=map / crawl (every screen of the module), "
     "do=pick target=<css selector | text> (an element of the open screen -> its view / template source, a TESTED "
     "inherit xpath and the .scss of its CSS: what to edit for a change the user points at), "
     "do=save_test module_dir=.. name=.. (the steps since the last check/open as an Odoo tour + its test), "
     "do=reload after a code change, do=stop when done. as=portal looks as a portal customer who owns records. "
     "do=screens module_dir=..: upgrades your module on the project's database, then every backend and portal screen (about 1 min): the "
     "check after a view / portal / JS change.",
     {"do": "check | open | shot | click | fill | type | save | errors | download | pick | map | crawl | screens | tour | hoot | save_test | reload | stop",
      "target": "for check / open / shot / click / download / pick", "field": "for fill", "value": "for fill / type", "keys": "for type: Enter, Tab, Escape, Backspace, ArrowDown, ArrowUp (comma-separated)",
      "as": "optional: a login, or portal", "size": "optional: desktop | mobile | WxH",
      "ref": "for shot: a reference image (png) the user gave", "explore": "optional for check: false = no click-through",
      "record": "optional for download: record id", "module_dir": "for save_test / map / crawl / screens / reload", "name": "for save_test / tour",
      "db": "optional: an EXISTING database where the module is installed (default: the project card's); not copy"},
     ["do"],
     lambda a: ["ui", a["do"].replace("_", "-")]
     + ([a["module_dir"]] if a.get("do") in ("save_test", "map", "crawl", "reload") and a.get("module_dir") else [])
     + ([a["name"]] if a.get("do") in ("save_test", "tour") and a.get("name") else [])
     + ([a["target"]] if a.get("target") else []) + ([a["field"], a.get("value", "")] if a.get("do") == "fill" else [])
     + ([a.get("value", "")] + (["--keys", a["keys"]] if a.get("keys") else []) if a.get("do") == "type" else [])
     + (["--as", a["as"]] if a.get("as") else []) + (["--size", a["size"]] if a.get("size") else [])
     + (["--record", a["record"]] if a.get("record") else []) + (["--db", a["db"]] if a.get("db") else [])
     + (["--ref", a["ref"]] if a.get("ref") else [])
     + (["--no-explore"] if str(a.get("explore", "")).lower() in ("false", "0", "no") else [])),
    ("odoo_test", "Run the module's OWN tests on the project's database (the card's db; each test rolls back its own records): counts plus each failing "
     "test with the file:line where it broke. Browser tests (tours, Hoot JS) run only when changed files touch "
     "static/ or views/; a skipped one is named with the reason. A QUESTION reply: ask the user, call again.",
     {"module_dir": "optional: the module folder (default: the module around the working directory)",
      "budget": "optional: seconds (default 300)", "changed": "optional: comma-separated changed files",
      "test": "optional: ONE test to run, Class.method / Class / test_method: seconds while you debug it",
      "browser": "optional: always | never (tour tests)",
      "js": "optional: true = ONLY the Hoot JS tests, with the module installed: seconds per JS edit "
            "after the first call (upgraded again when a file outside static/ changes)",
      "remember": "optional: true = save the answers in the project card"}, [], "test"),
    ("odoo_why", "Why can a user NOT see / open / do something? Runs as that user on the project database, read-only: "
     "menu and parent menu groups, the model's access rows per operation, the record rules that drop the record, "
     "multi-company, action groups, a route's auth and what its controller checks. Names the group that would grant "
     "it and the file:line of the blocking row or rule. Use it instead of psql / shell digging.",
     {"login": "the user's login, e.g. demo", "target": "menu (\"Sales / Configuration\" or xml id) | model,id "
      "(sale.order,42) | model | action xml id | /route"}, ["login", "target"],
     lambda a: ["why", a["login"], a["target"]]),
    # the shell's `odoo-agent query` ran as a background task the agent polled (Antigravity): one call here
    ("odoo_query", "Real data of the project database (the card's db), READ-ONLY and rolled back, in one call: the "
     "records of a model that match a domain, with the fields you name, a count or a group by. Every model / field / "
     "operator is checked against the source first. Use it INSTEAD of psql or an odoo-bin shell.",
     {"model": "e.g. sale.order", "domain": "optional: a Python list, e.g. [('state', '=', 'sale')]",
      "fields": "optional: comma-separated, e.g. name,partner_id,amount_total (default: display_name)",
      "limit": "optional: rows (default 20)", "order": "optional: e.g. date_order desc",
      "count": "optional: true = only the number of records", "group": "optional: a field to group and count by",
      "archived": "optional: true = archived records too"}, ["model"],
     lambda a: ["query", a["model"]] + ([a.get("domain") or "[]"] if a.get("domain") or a.get("fields") else [])
     + ([a["fields"]] if a.get("fields") else [])
     + [x for k in ("limit", "order", "group") if a.get(k) for x in (f"--{k}", str(a[k]))]
     + [f"--{k}" for k in ("count", "archived") if str(a.get(k, "")).lower() in ("true", "1", "yes")]),
]


# the index look-ups: the card's database hides uninstalled modules, all_modules=true is the shell's `-d all`
SCOPED = {"odoo_show", "odoo_where", "odoo_fields", "odoo_map", "odoo_outline", "odoo_uses", "odoo_trace",
          "odoo_triggers", "odoo_writers", "odoo_fixpoints", "odoo_error", "odoo_render", "odoo_senders", "odoo_pick",
          "odoo_example"}
ALL_MODULES = ("optional: true = every module in the source, installed or not (shell: -d all); default: the modules "
               "installed in the project database plus the depends of a module being built")


MAX_OUT = 3000     # Antigravity moves bigger results into a file the model must open (seen at 4.4k, 9.7k and 12k chars)


def cap(text, tool):
    """Keep a tool result readable in one piece: errors first (verify), then cut at a line with a narrowing hint."""
    if tool == "odoo_verify":
        lines = text.splitlines()
        head = lines[:1] if lines and lines[0].startswith("verify: nothing changed since") else []   # a repeat says so first
        lines = lines[len(head):]
        text = "\n".join(head + [ln for ln in lines if " ERROR [" in ln] + [ln for ln in lines if " ERROR [" not in ln])
    if len(text) <= MAX_OUT or tool == "odoo_facts":     # read once, whole: a cut list of facts misleads
        return text
    cut = text.rfind("\n", 0, MAX_OUT)
    if tool == "odoo_show":
        if text[cut:].count("\n") <= 12 and len(text) - cut <= 1500:
            return text                       # the unit's last few lines: cutting them hides the end of a branch
        cut = _statement_end(text, cut)
    rest = text[cut:].count("\n")
    if tool == "odoo_show" and re.search(r"(?m)^# \S+ \[\w+\]: final arch after", text):
        return text[:cut] + (f"\n... ({rest} more lines cut: pass xpath=<a group, page or div of it> with resolved=true "
                             "for that part of the final arch)")
    return (text[:cut] + f"\n... ({rest} more lines cut to keep this readable: ask a narrower question, e.g. odoo_where "
            "<model> <member>, odoo_fields <model> <filter>, odoo_show <model.member>)")


# a show cut at 3000 chars can end inside an `elif (...)` and hide its last test: extend the cut
# to the end of the numbered statement it lands in (bracket depth of the code lines since the unit header)
def _statement_end(text, cut, extra=1200):
    depth = 0
    for ln in text[:cut].split("\n"):
        if ln.startswith("── "):
            depth = 0
        m = re.match(r"\s*\d+  (.*)$", ln)
        if m:
            code = re.sub(r"#.*$", "", re.sub(r"'[^'\n]*'|\"[^\"\n]*\"", "", m.group(1)))
            depth = max(0, depth + sum(code.count(c) for c in "([{") - sum(code.count(c) for c in ")]}"))
    pos = cut
    while depth > 0 and pos < min(len(text), cut + extra):
        nxt = text.find("\n", pos + 1)
        nxt = len(text) if nxt < 0 else nxt
        m = re.match(r"\s*\d+  (.*)$", text[pos + 1:nxt])
        if m:
            code = re.sub(r"#.*$", "", re.sub(r"'[^'\n]*'|\"[^\"\n]*\"", "", m.group(1)))
            depth += sum(code.count(c) for c in "([{") - sum(code.count(c) for c in ")]}")
        pos = nxt
    return pos


def verify(diff, scope="", module=""):
    """odoo-check is its own script: run it as a subprocess and CAPTURE it (stdout is the MCP channel).
    No diff: check the files changed in the working tree (what a model that writes files has actually done)."""
    import os
    import subprocess
    import tempfile
    from . import project
    if not (diff or "").strip():
        # outside git odoo-check checks every module under the folder; a clean run names what it read
        if module and not os.path.isdir(module):     # a module name: its folder under the working directory
            module = next((r for r, _d, f in os.walk(os.getcwd()) if os.path.basename(r) == module
                           and "__manifest__.py" in f and r.count(os.sep) - os.getcwd().count(os.sep) <= 3), module)
        # a module with no scope: that module's files (it was ignored, and the answer was another module's 8 ERRORs)
        whole = ["--scope", "module"] + ([module] if module else []) if scope == "module" else [module] if module else []
        r = subprocess.run([os.path.join(project.REPO, "bin", "odoo-check"), *whole], capture_output=True, text=True, timeout=600)
        out = "\n".join(ln for ln in (r.stdout + r.stderr).splitlines() if "[help]" not in ln or "new fields" in ln).strip()
        if not re.search(r" (ERROR|WARN) \[", out):
            out = (out or "verify: no problems found in the changed files") + " (it checks names, APIs and versions; it does not show that the bug is fixed)"
        # findings are the answer, not a failed call (the agent UI showed "MCP task ... failed" for a clean run that
        # found problems): an error is a crash of the check itself
        return out, _crashed(out, r.returncode)
    with tempfile.NamedTemporaryFile("w", suffix=".diff", delete=False) as f:
        f.write(diff)
    try:
        r = subprocess.run([os.path.join(project.REPO, "bin", "odoo-check"), "--patch", f.name],
                           capture_output=True, text=True, timeout=600)
        out = (r.stdout + r.stderr).strip()
        return (out or "verify: no problems found (it checks names, APIs and versions; it does not show that the bug is "
                "fixed)"), _crashed(out, r.returncode) or "patch: no file of the patch could be applied" in out
    finally:
        os.unlink(f.name)


def _crashed(out, rc, fine=(0, 1)):
    return rc not in fine or "Traceback (most recent call last)" in (out or "")


def show_many(target, extra=()):
    """odoo_show of one or several comma-separated targets; each part keeps its own size cap (one 3000-char cap over
    the whole answer would cut the second and third source away)."""
    parts = [t.strip() for t in str(target).split(",") if t.strip()][:6]
    # 'models/x.py:277,387': the second line number keeps the file (it was shown as the target '387': NOT FOUND)
    for i in range(1, len(parts)):
        if re.fullmatch(r"\d+(?:-\d+)?", parts[i]) and ":" in parts[i - 1]:
            parts[i] = parts[i - 1].rsplit(":", 1)[0] + ":" + parts[i]
    if len(parts) <= 1:
        return call(["show", parts[0] if parts else str(target), *extra])
    out, err = [], False
    for t in parts:
        text, e = call(["show", t, *extra])
        out.append(f"=== {t} ===\n{cap(text, 'odoo_show')}")
        err = err or e
    return "\n\n".join(out), err


def compare(args):
    """Other version vs THIS checkout (never a newer copy of the same version: it may already hold the fix)."""
    import os
    from . import project
    src = project.find_source(os.getcwd())
    if not src:
        return "odoo_compare: not inside an Odoo checkout", True
    mine = project.odoo_version(src).split(".")[0]
    other = str(args["other_version"]).strip().split(".")[0]
    if other == mine:
        return f"odoo_compare: this checkout is already Odoo {mine}; pass another version (e.g. {int(mine) - 1})", True
    return call(["compare", other, src, args["target"]])


def sandboxed(tool, args):
    """try / test as a SUBPROCESS: its signal handlers and cleanup stay its own, and if this server dies the run
    still drops its database copy. Our own timeout is only a backstop (the run keeps its budget).
    A run still going after REPLY_MAX is left running and the answer says to call again: Antigravity cuts an MCP call
    at 3 minutes, and a 262 s try on a busy machine came back as a timeout, its finished report never seen. The next
    call for the same tool and module waits for that run instead of starting another."""
    import os
    import signal
    import subprocess
    import tempfile
    import time
    from . import project
    key = (tool, os.path.realpath(args.get("module_dir") or os.getcwd()))
    run = _RUNS.get(key)
    if run is None:
        budget = int(args.get("budget") or 300)
        argv = [os.path.join(project.REPO, "bin", "odoo-agent"), tool] + ([args["module_dir"]] if args.get("module_dir") else [])
        argv += ["--budget", str(budget)] + [x for k in ("changed", "db", "browser", "test") if _flag_value(args.get(k))
                                             for x in (f"--{k}", _flag_value(args[k]))]
        argv += ["--remember"] if str(args.get("remember", "")).lower() in ("true", "1", "yes") else []
        argv += ["--js"] if tool == "test" and str(args.get("js", "")).lower() in ("true", "1", "yes") else []
        out = tempfile.TemporaryFile("w+")          # a file, not a pipe: nobody reads while the agent is away
        run = _RUNS[key] = {"p": subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT, text=True),
                            "out": out, "t": time.time(), "budget": budget}
    p = run["p"]
    try:
        p.wait(timeout=max(1, min(REPLY_MAX, run["t"] + run["budget"] + 120 - time.time())))
    except subprocess.TimeoutExpired:
        if time.time() < run["t"] + run["budget"] + 120:
            return (f"odoo-agent {tool} is still running ({int(time.time() - run['t'])} s so far, budget {run['budget']} s): "
                    f"it keeps going. Call odoo_{tool} again with the same module_dir for its result (that call waits "
                    "for this run, it does not start another); meanwhile do not upgrade the module or start its server."), False
        p.send_signal(signal.SIGTERM)                 # it cleans up on SIGTERM
        p.wait()
    _RUNS.pop(key, None)
    run["out"].seek(0)
    text = run["out"].read()
    run["out"].close()
    # 1 = it ran and found problems (the answer); 3 = a question for the user; anything else, or a traceback: a failure
    return text.strip() or "(no output)", _crashed(text, p.returncode, (0, 1, 3))


REPLY_MAX = 150
_RUNS = {}


def call(argv):
    from .cli import main
    out = io.StringIO()
    code = 0
    # stdin is the MCP channel; `odoo_pick` with pack '-' would read it to EOF (cmd_pick.load) and the server would
    # never answer again. An in-process command gets an empty stdin
    stdin, sys.stdin = sys.stdin, io.StringIO("")
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), contextlib.ExitStack() as stack:
        stack.callback(setattr, sys, "stdin", stdin)
        try:
            code = main(argv) or 0
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
            if e.code and not isinstance(e.code, int):
                print(e.code)
        except Exception as e:  # noqa: BLE001  (a tool error must not kill the server)
            code = 1
            print(f"odoo-agent error: {e!r}")
    text = out.getvalue().strip() or "(no output)"
    if len(text) > MAX_OUT and argv[:1] != ["show"]:      # show: cap() cuts it at a statement's end
        text = text[:MAX_OUT] + f"\n... ({len(text) - MAX_OUT} more characters: ask for something narrower)"
    return text, code not in (0, None)


def tool_list():
    return [{"name": name, "description": desc,
             "inputSchema": {"type": "object", "properties": {k: {"type": "string", "description": v} for k, v in
                                                              {**props, **({"all_modules": ALL_MODULES} if name in SCOPED else {})}.items()},
                             "required": req},
             # load upfront: a deferred tool (name only, schema behind ToolSearch) is one step too many for a
             # small model, which then never calls the odoo_* tools
             "_meta": {"anthropic/alwaysLoad": True}}
            for name, desc, props, req, _f in TOOLS
            # a measuring switch (ODOO_AGENT_NO_SKELETON=1): the skeleton A/B arm builds without it
            if not (name == "odoo_skeleton" and os.environ.get("ODOO_AGENT_NO_SKELETON"))]


def _on_here():
    """odoo-agent is on in the server's folder (the agent session's); a folder deleted under it counts as on."""
    import os
    import subprocess
    import time
    from . import bridge, project
    try:
        here = os.getcwd()
    except OSError:
        return True
    if not bridge.in_snap():
        return project.agent_on(here)
    # in the Antigravity snap ~ is the snap's own home: the host's cards and scope (~/.config/odoo-agent) are out of
    # reach, so ask the host through the bridge (cached a minute); the bridge down: the snap's own answer
    hit = _ON.get(here)
    if hit and time.time() - hit[1] < 60:
        return hit[0]
    try:
        r = subprocess.run([sys.executable, os.path.join(project.REPO, "bin", "odoo-agent"), "on"], cwd=here,
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
        ans = r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        ans = ""
    if ans not in ("on", "off"):
        return project.agent_on(here)
    _ON[here] = (ans == "on", time.time())
    return ans == "on"


_ON = {}


def unwrap(args):
    """The call's own envelope sent as its arguments ({"Arguments": {...}, "ServerName", "ToolName"}): its module was
    dropped, and odoo_verify checked all 48 modules of the folder (87 s) for a two-class change."""
    while isinstance(args, dict) and isinstance(args.get("Arguments"), dict) \
            and set(args) <= {"Arguments", "ServerName", "ToolName"}:
        args = args["Arguments"]
    return args if isinstance(args, dict) else {}


def handle(msg):
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None                                   # a notification (e.g. notifications/initialized)
    if method == "initialize":
        result = {"protocolVersion": (msg.get("params") or {}).get("protocolVersion", PROTOCOL),
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "odoo-agent", "version": "1"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        # off in this folder (no card while odoo-agent works only in folders with one, or `agent: off`): no tools
        result = {"tools": tool_list() if _on_here() else []}
    elif method == "tools/call":
        params = msg.get("params") or {}
        spec = next((t for t in TOOLS if t[0] == params.get("name")), None)
        if not spec:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"unknown tool {params.get('name')}"}}
        args = unwrap(params.get("arguments") or {})
        from . import project
        if not _on_here():
            return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": project.OFF_HERE}],
                                                            "isError": True}}
        # try / test / screens run as their own process and answer within REPLY_MAX: waiting for the warm-up first
        # could pass Antigravity's 3-minute cut again (120 s + 150 s)
        busy = None if spec[4] in ("try", "test") or args.get("do") == "screens" else warm_wait()
        if busy:
            return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": busy}], "isError": True}}
        extra = ["-d", "all"] if spec[0] in SCOPED and str(args.get("all_modules", "")).lower() in ("true", "1", "yes") else []
        args = fix_args(spec, args)
        missing = [r for r in spec[3] if not args.get(r)]
        seen = remembered(spec[0], args)
        if seen:
            return {"jsonrpc": "2.0", "id": mid, "result": seen}
        if missing:
            text, err = f"missing argument(s): {', '.join(missing)}", True
        elif spec[4] == "compare":
            text, err = compare(args)
        elif spec[4] == "verify":
            text, err = verify(args.get("diff", ""), args.get("scope", ""), args.get("module", ""))
        elif spec[0] == "odoo_ui" and args.get("do") == "screens":
            # every screen on the project's database with the agent's code, in this call: the shell command ran as a
            # background task in Antigravity (over its wait limit) and the agent stopped to wait for it
            import os
            from .permissions import refused_action
            why = refused_action({"tool_name": "Bash", "tool_input": {"command": "odoo-agent screens"}},
                                 args.get("module_dir") or os.getcwd())
            # A11: a budget of ~140 s (screens names what it did not reach): Antigravity cuts an MCP call at 3 minutes
            text, err = (why, True) if why else sandboxed("screens", {**args, "budget": min(int(args.get("budget") or 140), 140)})
        elif spec[4] in ("try", "test"):
            # the card's `allow:` (panel > Permissions) holds for the native tools too
            import os
            from .permissions import refused_action
            why = refused_action({"tool_name": "Bash", "tool_input": {"command": f"odoo-agent {spec[4]}"}},
                                 args.get("module_dir") or os.getcwd())
            text, err = (why, True) if why else sandboxed(spec[4], args)
        elif spec[4] == "show":
            text, err = show_many(args["target"], extra + (["--resolved"] if str(args.get("resolved", "")).lower() in ("true", "1", "yes") else [])
                                  + (["--xpath", args["xpath"]] if args.get("xpath") else []))
        elif spec[0] == "odoo_ui" and args.get("module_dir") and _os.path.isdir(args["module_dir"]):
            # the engine finds the module (its portal customer) from the working directory: module_dir was ignored
            # and "--as portal needs the module" came back three times
            here = _os.getcwd()
            try:
                _os.chdir(args["module_dir"])
                text, err = call(spec[4](args) + extra)
            finally:
                _os.chdir(here)
        else:
            text, err = call(spec[4](args) + extra)
        # a part of a multi-target show, or render's "no form view" of a model whose module is not installed yet
        not_here = text.startswith("NOT INSTALLED:") or "=== NOT INSTALLED:" in text.replace("===\n", "=== ") or (
            spec[0] == "odoo_render" and re.match(r"no \w+ view for ", text))
        if spec[0] in SCOPED and not extra and not_here:
            # a new module's look-ups come before its manifest: the agent asked again with all_modules=true for every
            # one (a proof run); answer from the source at once, saying the modules are not installed in the db
            again, err2 = show_many(args["target"], ["-d", "all"]) if spec[4] == "show" else call(spec[4](args) + ["-d", "all"])
            if not again.startswith(("NOT FOUND", "NOT INSTALLED", "no ")) and again != text:
                first = next((ln for ln in text.splitlines() if "NOT INSTALLED:" in ln), text.splitlines()[0])
                head = first.split("NOT INSTALLED: ", 1)[-1].split(", but", 1)[0]
                text, err = (f"(not installed in the project database, answered from the source: {head}; a module that "
                             "depends on them installs them)\n" + again), err2
        many = spec[4] == "show" and "," in str(args.get("target", ""))     # each part was capped on its own
        result = {"content": [{"type": "text", "text": text if many else cap(text, spec[0])}], "isError": err}
        remember(spec[0], args, result)
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


# ── a look-up asked again with nothing changed: answered at once from this session's memory, and the answer says so
# (three proof runs repeated 3 to 11 identical look-ups, maintenance.equipment's fields 3 times, each after a
# context summary). Nothing changed = the project's modules (the index signature of each) and every file the answer cites ──
MEMO_TOOLS = {"odoo_show", "odoo_where", "odoo_fields", "odoo_map", "odoo_outline", "odoo_uses", "odoo_trace",
              "odoo_triggers", "odoo_writers", "odoo_fixpoints", "odoo_compare", "odoo_render", "odoo_example"}
_MEMO = {}


def _memo_state(text):
    import hashlib
    import os
    from . import index, project
    try:
        card = project.find_card(os.getcwd())
        src, roots = project.resolve_roots(None, card)
    except (Exception, SystemExit):  # noqa: BLE001  (no checkout here: never answered from memory)
        return None
    parts = [repr(card and card[0])]
    for r in roots:
        if not (src and project.is_core(r, src)):
            parts += [index.signature(d, True) for d in project.module_dirs(r)]
    for p in sorted(set(re.findall(r"[\w./-]+\.(?:py|xml|js|csv|scss)\b", text))):
        f = next((os.path.join(b, p) for b in (src or "", os.getcwd()) if os.path.isfile(os.path.join(b, p))), None)
        if f:
            st = os.stat(f)
            parts.append(f"{f}:{st.st_mtime_ns}:{st.st_size}")
    return hashlib.sha1("\n".join(parts).encode()).hexdigest()


def remembered(tool, args):
    """The earlier result of the same call, with a first line saying so, or None (not a look-up, new, or changed)."""
    hit = _MEMO.get((tool, json.dumps(args, sort_keys=True))) if tool in MEMO_TOOLS else None
    if not hit or hit[2] is None or hit[2] != _memo_state(hit[1]["content"][0]["text"]):
        return None
    head = f"[odoo-agent] same as your call at {hit[0]} (nothing changed since):\n"
    return {"content": [{"type": "text", "text": head + hit[1]["content"][0]["text"]}], "isError": hit[1]["isError"]}


def remember(tool, args, result):
    import time
    if tool in MEMO_TOOLS and not result["isError"]:
        _MEMO[(tool, json.dumps(args, sort_keys=True))] = (time.strftime("%H:%M"), result,
                                                           _memo_state(result["content"][0]["text"]))


def _crash_log(msg, e):
    """The call and traceback of a failed MCP call, kept where the next look finds it (agy shows only 'exit status 1')."""
    import os
    import time
    import traceback
    try:
        base = os.environ.get("ODOO_AGENT_CACHE") or os.path.expanduser("~/.cache/odoo-agent")
        os.makedirs(base, exist_ok=True)
        with open(os.path.join(base, "mcp-errors.log"), "a") as f:
            f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {json.dumps(msg, default=str)[:2000]}\n")
            f.write("".join(traceback.format_exception(type(e), e, e.__traceback__))[-6000:] + "\n")
    except OSError:
        pass
    traceback.print_exc(file=sys.stderr)


def _flag_value(v):
    """A command-line value from an MCP argument: `changed: true` (a JSON boolean where a file list is meant) put a bool
    in the argv, Popen raised and the whole MCP server exited (agy: 'server name odoo failed to load'). True means 'work
    it out' (the default), a list is joined."""
    if v is None or isinstance(v, bool):
        return ""
    if isinstance(v, (list, tuple)):
        return ",".join(str(x) for x in v)
    return str(v).strip()


def serve():
    import os
    import time
    # one server per agent session: try / test tell a run before the session's first edit (cmd_try.baseline)
    os.environ.setdefault("ODOO_AGENT_SESSION_START", str(time.time()))
    warm_start()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        try:
            reply = handle(msg)
            out = json.dumps(reply, default=str) if reply is not None else None
        except (Exception, SystemExit) as e:  # noqa: BLE001  (one bad call must not end the server: agy could not
            # start it again; a command run in this process may sys.exit(), which `except Exception` let through)
            _crash_log(msg, e)
            reply = {"jsonrpc": "2.0", "id": msg.get("id") if isinstance(msg, dict) else None,
                     "result": {"content": [{"type": "text", "text": f"odoo-agent: this call failed ({type(e).__name__}: "
                                             f"{e}); the other tools still work, call it again with the arguments its "
                                             "description names"}], "isError": True}}
            out = json.dumps(reply, default=str)
        if out is not None:
            sys.stdout.write(out + "\n")
            sys.stdout.flush()
    return 0


def fix_args(spec, args):
    """An argument under another name or shape is read as the one meant (one Antigravity build: odoo_outline
    got outline= three times after 'missing argument(s): path', odoo_query got fields as a JSON list):
    one unknown argument and one missing required one: it is that one; a list for a comma-separated text: joined."""
    import ast
    args = dict(args)
    unknown = [k for k in args if k not in spec[2] and k != "all_modules"]
    missing = [r for r in spec[3] if not args.get(r)]
    if len(unknown) == 1 and len(missing) == 1:
        args[missing[0]] = args.pop(unknown[0])
    # `odoo_ui do=check module_dir=...` with no target: the module's own first screen (a build got the usage line)
    if spec[0] == "odoo_ui" and args.get("do") in ("check", "open", "shot") and not args.get("target") \
            and args.get("module_dir"):
        args["target"] = module_screen(args["module_dir"]) or ""
    for k, v in list(args.items()):
        if "comma-separated" in spec[2].get(k, ""):
            if isinstance(v, str) and v.strip().startswith("["):
                try:
                    v = ast.literal_eval(v.strip())
                except (ValueError, SyntaxError):
                    pass
            if isinstance(v, (list, tuple)):
                args[k] = ",".join(str(x).strip() for x in v)
    return args


def module_screen(moddir):
    """The first window action a module defines (module.xmlid), else its first model: what `ui check` opens."""
    import os
    name = os.path.basename(os.path.realpath(moddir))
    for root, _dirs, files in sorted(os.walk(moddir)):
        for f in sorted(files):
            if f.endswith(".xml"):
                text = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                m = re.search(r'<record\b[^>]*\bid="([\w.]+)"[^>]*\bmodel="ir\.actions\.act_window"', text) or \
                    re.search(r'<record\b[^>]*\bmodel="ir\.actions\.act_window"[^>]*\bid="([\w.]+)"', text)
                if m:
                    return m.group(1) if "." in m.group(1) else f"{name}.{m.group(1)}"
    for root, _dirs, files in sorted(os.walk(moddir)):
        for f in sorted(files):
            if f.endswith(".py"):
                m = re.search(r"""_name\s*=\s*['"]([\w.]+)['"]""",
                              open(os.path.join(root, f), encoding="utf-8", errors="ignore").read())
                if m:
                    return m.group(1)
    return None


# ── the index warmed when the server starts: the first look-up after an Odoo update rescanned about 1,540 modules
# inside the call and Antigravity cut it at its 3-minute MCP limit, every later call queued behind it. A call now
# waits for the warm-up at most WARM_WAIT seconds, then says the index is still being built ──
WARM_WAIT = 120
_WARM = {}


def warm_start(cwd=None):
    import subprocess
    import time
    from . import project
    cwd = cwd or os.getcwd()
    try:
        if not project.find_card(cwd):
            return
    except (Exception, SystemExit):  # noqa: BLE001  (no card or checkout: nothing to warm)
        return
    code = (f"import os, sys\nos.nice(10)\nsys.path.insert(0, {project.REPO!r})\nfrom odoo_agent import index, project\n"
            f"src, roots = project.resolve_roots(None, project.find_card({cwd!r}), {cwd!r})\n"
            "index.Index(src, roots, quiet=True)\n")
    try:   # stdout is the MCP channel: the warm-up must never write to it
        _WARM["p"] = subprocess.Popen([sys.executable, "-c", code], cwd=cwd, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _WARM["t"] = time.time()
    except OSError:
        pass


def warm_wait():
    """None once the index is ready, else the answer for a tool call that came before it."""
    import subprocess
    import time
    p = _WARM.get("p")
    if p is None:
        return None
    try:
        p.wait(timeout=WARM_WAIT)
    except subprocess.TimeoutExpired:
        return (f"odoo-agent is still indexing this Odoo source (started {int(time.time() - _WARM['t'])} s ago: the first "
                "look-up after an Odoo install or update rescans every module). It keeps going in the background: ask "
                "again in a minute; meanwhile work from the project's own files.")
    _WARM.pop("p", None)
    return None
