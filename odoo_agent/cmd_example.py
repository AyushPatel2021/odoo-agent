"""`odoo-agent example <words>`: where core already does a pattern ("portal list detail create", "working day
reminder", "return picking"), with file:line, so a new module copies a proven implementation instead of guessing.
`odoo-agent example --modules <request text>` lists the closest core modules instead (analogues.py).

Two passes over the index, both generic: (1) candidates = core methods, functions, models and XML records whose
name, model, xml id, file path or module holds a word of the query (idf-weighted, the name counts most); (2) the
best candidates are re-scored on their source (decorators and body: route URLs, the calls they make), so
"working day reminder" prefers the reminder job that actually counts working days.
"""
import collections
import math
import os
import re

from . import analogues, project

NAME, MODEL, PLACE, BODY = 3.0, 1.5, 1.0, 1.0


def _tokens(*texts):
    return {analogues.stem(w) for t in texts for w in re.findall(r"[a-z][a-z0-9]+", (t or "").replace("_", " ").lower())}


def candidates(ix, query):
    """[(kind, label, model, file, start, end, module)] whose name / model / xml id / file holds a query word."""
    core = [r for r in ix.roots if project.is_core(r, ix.src)] + [project.framework_dir(ix.src)]
    seen, out = set(), []
    for t in query:
        like = f"%{t}%"
        rows = ix.q("""select 'method', m.name, c.model, c.file, m.start, m.end, c.module, c.root from members m
                       join classes c on c.id=m.class_id where m.kind='method' and (m.name like ? or c.model like ?)""", (like, like))
        rows += ix.q("""select d.kind, d.qual, '', d.file, d.start, d.end, d.module, d.root from pydefs d
                        where d.kind in ('function', 'method', 'class') and (d.qual like ? or d.file like ?)""", (like, like))
        rows += ix.q("""select r.tag, r.xid, coalesce(r.view_model, r.model, ''), r.file, r.line, r.end, r.module, r.root
                        from records r where r.tag in ('record', 'template') and r.xid like ?""", (like,))
        for kind, label, model, file, start, end, module, root in rows:
            if root in core and (file, start) not in seen and f"{os.sep}tests{os.sep}" not in file:
                seen.add((file, start))
                out.append((kind, label, model, file, start, end, module))
    return out


def _body(file, start, end):
    try:
        with open(file, encoding="utf-8", errors="ignore") as fh:
            lines = fh.readlines()
    except OSError:
        return ""
    return "".join(lines[max(start - 1, 0):min(end or start, start + 200)])


def find(ix, text, limit=8):
    query = [t for t in dict.fromkeys(analogues.stem(w) for w in re.findall(r"[a-z][a-z0-9]+", text.lower()))
             if t not in analogues.STOP and len(t) > 2]
    cands = candidates(ix, query)
    if not cands:
        return []
    toks = [(_tokens(c[1].rsplit(".", 1)[-1]), _tokens(c[1], c[2]), _tokens(os.path.relpath(c[3], ix.src), c[6])) for c in cands]
    df = collections.Counter(t for name, model, place in toks for t in name | model | place if t in query)
    idf = {t: math.log((len(cands) + 1) / (df[t] + 0.5)) for t in query}

    def score(i, body=None):
        name, model, place = toks[i]
        s, hit = 0.0, set()
        for t in query:
            w = NAME if any(x.startswith(t) for x in name) else MODEL if any(x.startswith(t) for x in model) else \
                PLACE if any(x.startswith(t) for x in place) else BODY if body and any(x.startswith(t) for x in body) else 0
            if w:
                s, hit = s + w * idf[t], hit | {t}
        return s * len(hit) / len(query), hit

    first = sorted(range(len(cands)), key=lambda i: -score(i)[0])[:60]
    final = []
    for i in first:
        kind, label, model, file, start, end, module = cands[i]
        s, hit = score(i, _tokens(_body(file, start, end)))
        final.append((s, i, hit))
    final.sort(key=lambda x: -x[0])
    # one line per method: the original definition (lowest in the dependency order), its overrides counted
    groups = {}
    for s, i, hit in final:
        kind, label, model = cands[i][:3]
        key = (kind, model, label.rsplit(".", 1)[-1]) if kind == "method" else (kind, label, cands[i][3])
        groups.setdefault(key, []).append((s, i, hit))
    out = []
    for members in sorted(groups.values(), key=lambda g: -g[0][0])[:limit]:
        s, _i, hit = members[0]
        kind, label, model, file, start, end, module = cands[min(members, key=lambda m: ix.depth(cands[m[1]][6]))[1]]
        what = f"{model}.{label}" if kind == "method" and model else label
        out.append({"module": module, "where": f"{ix.rel(file)}:{start}", "kind": kind, "what": what,
                    "matches": sorted(hit), "score": round(s, 1), "overrides": len(members) - 1})
    return out


def run(ix, args):
    if args[:1] == ["--modules"]:
        text = " ".join(args[1:])
        out = analogues.lines(ix, text)
        print("\n".join(out) if out else f"no core module matches {text!r}")
        return 0
    if not args:
        print("usage: odoo-agent example <words>   e.g. example portal list detail create\n"
              "       odoo-agent example --modules <request text>")
        return 2
    if len(args) == 1 and re.search(r"[^\w\s]", args[0]) or any(re.match(r"[\w]+-[\w-]+$|<|t-", a) for a in args):
        # markup / an attribute (decoration-danger, t-att-class, <list ...): the words of method names matched
        # 'danger' in Python and sent the agent to grep -r over the views. Lines of code that hold it instead
        from .cmd_where import code_lines
        lines = code_lines(ix, args[0], args[1:], every=True)
        if lines:
            print(f"where the code uses '{' '.join(args)}': " + lines[0])
            print("\n".join(lines[1:]))
            return 0
    front, back = front_anchors(ix, args), back_anchors(ix, args)
    if front and not back:
        print("\n".join(front))
        return 0
    if back:
        # the idiom first, then the ranked places by name: a request that names a concept ("... reminder activity
        # on working days") still gets the code that does the rest
        print("\n".join(front + back))
        found = find(ix, " ".join(args), limit=5)
        if found:
            print("by name (the rest of the request):")
            for f in found:
                print(f"   {f['where']:<70} {f['kind']:<8} {f['what'][:70]}  [{', '.join(f['matches'])}]")
        return 0
    found = find(ix, " ".join(args))
    if not found:
        print(f"no core code matches {' '.join(args)!r}: try other words (a model, a verb in method names)")
        return 0
    print(f"where core does '{' '.join(args)}' (read one: odoo-agent show <file>:<line>):")
    for f in found:
        more = f" (+{f['overrides']} overrides)" if f["overrides"] else ""
        print(f"   {f['where']:<70} {f['kind']:<8} {f['what'][:70]}{more}  [{', '.join(f['matches'])}]")
    return 0


# ── the front end: the words of a UI request ("a systray counter", "a confirm dialog", "live through the bus") matched
# Python method names (_get_invoice_counterpart_..., action_close_dialog) and the agent went to grep -r over the
# web client. Each concept maps to the one call core makes for it, shown where core makes it ──

FRONT = [
    (("systray",), "category(\"systray\")", (), "a systray item: a component added to the systray registry"),
    (("confirm", "dialog"), "ConfirmationDialog, {", (), "a confirm dialog: dialog service + ConfirmationDialog"),
    (("confirmation",), "ConfirmationDialog, {", (), "a confirm dialog: dialog service + ConfirmationDialog"),
    (("notification",), "this.notification.add(", (), "a toast / success message: the notification service"),
    (("toast",), "this.notification.add(", (), "a toast / success message: the notification service"),
    (("bus",), "busService.subscribe(", (), "live updates, JS side: subscribe to a bus notification type"),
    (("bus",), "._sendone(", (), "live updates, Python side: send it to a channel (res.users / a partner)"),
    (("polling",), "busService.subscribe(", (), "live updates without polling: the bus"),
    (("websocket",), "busService.subscribe(", (), "live updates: the bus over the websocket"),
    (("field", "widget"), "category(\"fields\").add", (), "a field widget: registered in the fields registry"),
    (("client", "action"), "category(\"actions\").add", (), "a client action: registered in the actions registry"),
    (("list", "button"), "buttonTemplate", (), "buttons in a list's control panel: a list view with its own buttonTemplate"),
    (("js_class",), "category(\"views\").add", (), "a view of your own (js_class): registered in the views registry"),
]


def front_anchors(ix, args):
    from .cmd_where import code_lines
    words = {w.lower().strip(",.") for w in args}
    words |= {w[:-1] for w in words if w.endswith("s")}
    out, done = [], set()
    for keys, needle, also, what in FRONT:
        if (needle, what) in done or not all(k in words for k in keys):
            continue
        done.add((needle, what))
        lines = code_lines(ix, needle, also, every=True)
        if lines:
            out.append(f"# {what} ({needle}): " + lines[0])
            out += lines[1:9]
    return out


# ── the back end: the same for module patterns agents grep for (a Gemini build ran ~25 core greps; the word match above
# found a good example for 4 of 25 of them on 20). Each concept maps to the idiom core writes for it, shown where core
# writes it in THIS checkout; alternatives are tried in order (the first one this version has) ──
BACK = [
    (("setting", "parameter"), [("config_parameter=", ())], "a Settings field saved as a system parameter"),
    (("config", "parameter"), [("config_parameter=", ())], "a Settings field saved as a system parameter"),
    (("parameter", "record"), [('model="ir.config_parameter"', ())], "a system parameter's starting value (ir.config_parameter record in data/)"),
    (("parameter", "key"), [('model="ir.config_parameter"', ())], "a system parameter's starting value (ir.config_parameter record in data/)"),
    (("setting", "menu"), [("{'module'", ("context",)), ('{"module"', ("context",))],
     "an app's own Settings menu: an act_window on res.config.settings with this context, its menuitem groups=\"base.group_system\""),
    (("setting", "action"), [("{'module'", ("context",)), ('{"module"', ("context",))],
     "an app's own Settings menu: an act_window on res.config.settings with this context, its menuitem groups=\"base.group_system\""),
    (("parameter", "integer"), [(".get_int(", ("config_parameter",)), ("get_param(", ("config_parameter",))],
     "reading a system parameter in code"),
    (("parameter", "read"), [(".get_int(", ("config_parameter",)), ("get_param(", ("config_parameter",))],
     "reading a system parameter in code"),
    (("cron",), [('model="ir.cron"', ())], "a scheduled action (ir.cron record in data/)"),
    (("scheduled",), [('model="ir.cron"', ())], "a scheduled action (ir.cron record in data/)"),
    (("cron", "batch"), [("_commit_progress(", ()), ("_notify_progress(", ()), ("._trigger()", ("env.ref(",))],
     "a cron that works in batches"),
    (("cron", "progress"), [("_commit_progress(", ()), ("_notify_progress(", ()), ("._trigger()", ("env.ref(",))],
     "a cron that works in batches"),
    (("scheduled", "batch"), [("_commit_progress(", ()), ("_notify_progress(", ()), ("._trigger()", ("env.ref(",))],
     "a cron that works in batches"),
    (("button", "state"), [('<button name="action_', ('type="object"',))], "a header button calling a method that moves the state"),
    (("button", "header"), [('<button name="action_', ('type="object"',))], "a header button calling a method that moves the state"),
    (("button", "status"), [('<button name="action_', ('type="object"',))], "a header button calling a method that moves the state"),
    (("button", "approve"), [('<button name="action_', ('type="object"',))], "a header button calling a method that moves the state"),
    (("button", "confirm"), [('<button name="action_', ('type="object"',))], "a header button calling a method that moves the state"),
    (("button", "done"), [('<button name="action_', ('type="object"',))], "a header button calling a method that moves the state"),
    (("button", "icon"), [("<button", ('icon="',))], "a button with an icon"),
    (("red",), [('decoration-danger="', ())], "rows / values shown in red (decoration-danger)"),
    (("decoration",), [('decoration-danger="', ())], "rows / values shown in red (decoration-danger)"),
    (("access", "right"), [(",base.group_user,", ())], "access rows for a model (security csv)"),
    (("access", "model"), [(",base.group_user,", ())], "access rows for a model (security csv)"),
    (("rule",), [("('user_id', '=', user.id)", ())], "a record rule: users see only their own records"),
    (("own", "record"), [("('user_id', '=', user.id)", ())], "a record rule: users see only their own records"),
    (("only", "own"), [("('user_id', '=', user.id)", ())], "a record rule: users see only their own records"),
    (("image",), [("fields.Image(", ())], "an image field"),
    # on a customer page "attachments" are the portal chatter's files, not a Binary field (a warranty build got 8
    # Binary fields first); it runs before the upload entries (longer key) and replaces them
    (("portal", "upload"), [('t-call="portal.message_thread"', ())],
     "files on a customer page: the portal chatter (portal.message_thread) lets the customer attach and see them"),
    (("upload",), [("fields.Binary(", ())], "a file upload field (Binary, with a filename field next to it)"),
    (("file", "field"), [("fields.Binary(", ())], "a file upload field (Binary, with a filename field next to it)"),
    (("binary",), [("fields.Binary(", ())], "a file upload field (Binary, with a filename field next to it)"),
    (("statusbar",), [('widget="statusbar"', ())], "the status bar in a form header"),
    (("status", "bar"), [('widget="statusbar"', ())], "the status bar in a form header"),
    (("stage", "bar"), [('widget="statusbar"', ())], "the status bar in a form header"),
    (("chatter",), [("<chatter", ()), ('class="oe_chatter"', ())], "the chatter on a form"),
    (("menu", "icon"), [("web_icon=", ("<menuitem",))], "a top-level app menu with its icon"),
    (("menu", "app"), [("web_icon=", ("<menuitem",))], "a top-level app menu with its icon"),
    (("activity",), [("activity_schedule(", ())], "scheduling an activity for a user"),
    (("email", "template"), [(".send_mail(", ()), ("message_post_with_source(", ())], "sending a mail template from code"),
    (("mail", "template"), [(".send_mail(", ()), ("message_post_with_source(", ())], "sending a mail template from code"),
    (("kanban",), [('t-name="card"', ()), ('t-name="kanban-box"', ())], "a kanban card"),
    (("sequence",), [("next_by_code(", ())], "a sequence number for the record name"),
    (("reference", "number"), [("next_by_code(", ())], "a sequence number for the record name"),
    (("increment",), [("next_by_code(", ())], "a sequence number for the record name"),
    (("unique", "number"), [("next_by_code(", ())], "a sequence number for the record name"),
    (("onchange",), [("@api.onchange(", ())], "an onchange"),
    (("computed", "stored"), [("store=True", ("compute=",))], "a stored computed field"),
    (("compute", "stored"), [("store=True", ("compute=",))], "a stored computed field"),
    (("computed", "saved"), [("store=True", ("compute=",))], "a stored computed field"),
    (("wizard",), [("models.TransientModel", ())], "a wizard (transient model)"),
    (("transient",), [("models.TransientModel", ())], "a wizard (transient model)"),
    (("pdf",), [('model="ir.actions.report"', ())], "a PDF report (ir.actions.report)"),
    (("report", "record"), [('model="ir.actions.report"', ())], "a PDF report (ir.actions.report)"),
    (("constraint",), [("@api.constrains(", ())], "a constraint (@api.constrains)"),
    (("validate", "date"), [("@api.constrains(", ())], "a constraint (@api.constrains)"),
    (("check", "date"), [("@api.constrains(", ())], "a constraint (@api.constrains)"),
    (("start", "end", "date"), [("@api.constrains(", ())], "a constraint (@api.constrains)"),
    (("filter", "today"), [("<filter", ("'today'",)), ("<filter", ("context_today",))], "a search filter on a date before today"),
    (("filter", "date"), [("<filter", ("'today'",)), ("<filter", ("context_today",))], "a search filter on a date before today"),
    (("default", "user"), [("default=lambda self: self.env.user", ())], "a default value from the current user"),
    (("default", "today"), [("default=fields.Date.context_today", ()), ("default=fields.Date.today", ())],
     "a date field that defaults to today"),
]


# words people use for a concept's own word (generic Odoo vocabulary, not one request's)
SYNONYMS = {"photo": "image", "picture": "image", "logo": "image", "avatar": "image", "todo": "activity",
            "job": "cron", "attachment": "upload", "numbering": "sequence", "scheduler": "cron",
            "popup": "wizard", "dialog": "wizard", "attach": "upload", "chunk": "batch"}


def back_anchors(ix, args):
    from .cmd_where import code_lines
    # every word, dotted names split (ir.config_parameter -> config, parameter), plurals and synonyms folded
    words = set(re.findall(r"[a-z]+", " ".join(args).lower()))
    words |= {w[:-1] for w in words if w.endswith("s")}
    words |= {SYNONYMS[w] for w in list(words) if w in SYNONYMS}
    if "to" in words and "do" in words:
        words.add("activity")
    out, done = icon_names(ix, words), set()
    for keys, alts, what in sorted(BACK, key=lambda e: -len(e[0])):     # the most specific concept first
        if what in done or not all(k in words for k in keys):
            continue
        for needle, also in alts:
            lines = code_lines(ix, needle, also, every=True)
            if lines:
                done.add(what)
                if what.startswith("files on a customer page"):
                    done.add("a file upload field (Binary, with a filename field next to it)")
                out.append(f"# {what} ({needle}): " + lines[0])
                out += lines[1:9]
                break
    return out


# ── icon names: on 20 an icon is a Material Symbols name of addons/web/icons.py (searchable by its tags), and both
# agents grepped that 700-line file 2 to 3 times for a "Return" button icon. Asked with the word icon, the
# names whose name or tags hold the other words ──
ICON_ROW = re.compile(r"""^\s*'(\w+)':\s*\{[^\n]*?'tags':\s*_lt\('([^']*)'\)""", re.M)
NOT_ICON_WORDS = {"icon", "button", "with", "a", "an", "the", "on", "for", "of", "in", "and", "show", "showing", "use"}


def icon_names(ix, words):
    if "icon" not in words:
        return []
    path = os.path.join(getattr(ix, "src", "") or "", "addons", "web", "icons.py")
    try:
        text = open(path, encoding="utf-8").read()
    except OSError:
        return []                                     # before 20: Font Awesome classes, no names file
    want = sorted(w for w in words - NOT_ICON_WORDS if len(w) > 2)
    if not want:
        return []
    named, tagged = [], []
    for name, tags in ICON_ROW.findall(text):
        tag = set(tags.lower().split("|"))
        if any(w in name for w in want):
            named.append(name)
        elif any(w in tag for w in want):
            tagged.append(name)
    found = (named + tagged)[:16]
    if not found:
        return []
    return [f"# icon names for {' '.join(want)!r} (addons/web/icons.py; icon=\"name\" on a <button>, "
            f"<i class=\"oi\" data-icon=\"name\"/> elsewhere): " + ", ".join(found)]

