"""Design and UI lint for new code (all WARN: nothing crashes, but a user sees the gap). The Odoo
facts each message relies on are read from THIS checkout (mail's skip-author rule, the portal counters JS, the test
framework's import warning).

  group-recipients  users taken from a whole group (group.user_ids) on a model with company_id, no company filter
  portal-counter    a portal entry with placeholder_count on a page where customers create records: hidden at 0
  digit-selection   a Selection whose keys are all numbers ('12', '24'): a number setting belongs in an Integer
  tests-import      `from . import tests` in the module root: the test framework loads in production
  schedule          fixed schedule values in scheduling code: weekday() < 5, hour < 9, timedelta(days=5) in a cron
  portal-author     a portal route creates a record as the customer and its create posts with no author: the customer
                    is the author, and mail never notifies a message's author
  smart-button      a form with no button_box while the model links to pickings / repairs / invoices / orders
  statusbar         a form of a model with a state Selection and no statusbar
  chatter           a log / call / history model with no mail.thread; a mail.thread model whose forms have no chatter
  stat-button       an oe_stat_button with no count in it
"""
import ast
import functools
import os
import re

DOCS = ("stock.picking", "repair.order", "account.move", "sale.order", "purchase.order", "mrp.production")
LOG_WORDS = {"log", "logs", "call", "calls", "history", "attempt", "attempts"}
GROUP_USERS = re.compile(r"(env\.ref\([^)]*\)|\b\w*group\w*)(?:\.sudo\(\))?\.(user_ids|all_user_ids|users)\b(?!\s*\))")


def _read(*parts):
    try:
        return open(os.path.join(*parts), encoding="utf-8", errors="ignore").read()
    except OSError:
        return ""


def _has_field(ix, model, field, mdefs):
    from .cmd_where import member_hits
    return (model, field) in mdefs or bool(member_hits(ix, model, field)[0])


def _tree(lines):
    try:
        return ast.parse("\n".join(lines))
    except SyntaxError:
        return None


# ── Python ────────────────────────────────────────────────────────────────────
def check_py_lint(ix, path, lines, added, moddir, vfs):
    from .verify_flow import _module_field_defs
    from .verify_module import _class_models
    tree = _tree(lines)
    if tree is None:
        return []
    text, out, mdefs = "\n".join(lines), [], _module_field_defs(moddir, vfs)
    if os.path.basename(path) == "__init__.py" and os.path.dirname(path) == moddir:
        for ln in sorted(added):
            if ln <= len(lines) and re.match(r"\s*from\s+\.\s+import\s+.*\btests\b", lines[ln - 1]):
                core = re.search(r'"Importing test framework"\s*\n?\s*"([^"]+)"', _read(ix.src, "odoo", "tests", "common.py"))
                out.append((ln, "WARN", "tests-import", "the module root imports its tests: Odoo finds tests/ by itself "
                            "when tests run, and importing them loads the test framework on every server start"
                            + (f" (Odoo logs: Importing test framework{core.group(1)})" if core else "")
                            + ". Remove `tests` from this import"))
    for cls, model in _class_models(tree):
        if not model:
            continue
        csrc = ast.get_source_segment(text, cls) or ""
        company = _has_field(ix, model, "company_id", mdefs)
        for fn in (n for n in cls.body if isinstance(n, ast.FunctionDef)):
            fsrc = lines[fn.lineno - 1:fn.end_lineno]
            sched = re.search(r"cron|eligib|_should_|_due\b|window|allowed|_can_", fn.name) and \
                not re.search(r"gc|vacuum|clean|purge|unlink|archive", fn.name)
            for i, line in enumerate(fsrc):
                ln = fn.lineno + i
                if ln not in added:
                    continue
                code = line.split("#")[0]
                m = GROUP_USERS.search(code)
                stmt = "\n".join(fsrc[i:i + 4])           # .filtered(lambda u: rec.company_id in ...) on the next line
                if m and company and "compan" not in stmt and not re.search(r"\bin\s+\S*" + re.escape(m.group(0)), code) \
                        and "has_group" not in code and _sends_to_group(code, m, "\n".join(fsrc)):
                    var = re.match(r"\s*(\w+)\s*=", code)
                    later = "\n".join(fsrc[i + 1:])
                    # the company filter may sit on the next line (account_avatax `.filtered(\n lambda user:
                    # move.company_id in user.company_ids)`)
                    if not (var and re.search(rf"\b{var.group(1)}\b.{{0,40}}\n?.{{0,80}}compan", later)):
                        out.append((ln, "WARN", "group-recipients", f"users of a whole group ({m.group(0)}) on {model}, "
                                    "which has company_id: users of EVERY company get these notifications / tasks. Keep "
                                    "the record's company, e.g. .filtered(lambda u: rec.company_id in u.company_ids)"))
                for sm in re.finditer(r"\.weekday\(\)\s*(<=?|>=?|in|not in)\s*[\(\[{]?\s*\d|\.hour\s*(<=?|>=?)\s*\d+\b", code):
                    if "hour" in sm.group(0) and not sched:
                        continue                      # hour < 12 = morning / afternoon (half-day leaves), not a schedule
                    out.append((ln, "WARN", "schedule", f"fixed schedule value ({sm.group(0).strip()}): Monday to Friday / "
                                "office hours written into the code. Use a setting, or the company's working calendar "
                                f"({_calendar_hint(ix.src)})"))
                    break
                else:
                    dm = re.search(r"timedelta\(\s*(days|weeks)\s*=\s*([2-9]|\d\d+)", code)   # days=1: "since yesterday"
                    if sched and dm:
                        out.append((ln, "WARN", "schedule", f"fixed {dm.group(1)} in a scheduling method ({fn.name}: "
                                    f"{dm.group(0)}): make the number a setting with this default"))
        for st in cls.body:
            if isinstance(st, ast.Assign) and st.lineno in added and isinstance(st.value, ast.Call) \
                    and ast.unparse(st.value.func).endswith("Selection") and st.value.args \
                    and isinstance(st.value.args[0], ast.List) and getattr(st.targets[0], "id", "") != "priority":
                keys = [e.elts[0].value for e in st.value.args[0].elts if isinstance(e, ast.Tuple) and e.elts
                        and isinstance(e.elts[0], ast.Constant) and isinstance(e.elts[0].value, str)]
                if len(keys) >= 2 and len(keys) == len(st.value.args[0].elts) and all(k.isdigit() for k in keys) \
                        and _number_choice(st.value.args[0].elts) \
                        and sorted(int(k) for k in keys) != list(range(min(int(k) for k in keys), min(int(k) for k in keys) + len(keys))):
                    out.append((st.lineno, "WARN", "digit-selection", f"Selection of numbers ({', '.join(keys)}): the "
                                "user can only pick these values and code must convert text to numbers. A number setting "
                                "is an Integer field with that default; on a per-record field (months per product) keep an "
                                "Integer on the record that may stay empty, and fall back to the company setting when it is "
                                "(a default of 12 on every record means the setting is never used)"))
        name_st = next((s for s in cls.body if isinstance(s, ast.Assign) and getattr(s.targets[0], "id", "") == "_name"), None)
        if name_st is not None and name_st.lineno in added and "TransientModel" not in ast.unparse(cls) \
                and "AbstractModel" not in ast.unparse(cls) and re.split(r"[._]", model)[-1] in LOG_WORDS \
                and "mail.thread" not in csrc and not re.search(r"_auto\s*=\s*False", csrc) \
                and (model, "state") in mdefs \
                and _has_form(moddir, vfs, model):       # a lifecycle (queued, done, failed), not a system trace
            out.append((name_st.lineno, "WARN", "chatter", f"{model} records events with a state (a log / call / history) but has no "
                        "mail.thread: nobody sees who changed what, and nothing can be posted on it. Add "
                        "_inherit = ['mail.thread'] and a chatter on its form"))
    return out


def _has_form(moddir, vfs, model):
    """The module ships a form view of the model, where a chatter would show. A technical log seen only as a list
    (voip voip_call.py 18: an editable list) or inside another record's form (l10n_sa_edi l10n_sa_edi_log.py 20) is
    never opened on its own."""
    from .verify_ui import _module_xml, _views
    return "form" in _views(_module_xml(moddir, vfs), model)


@functools.lru_cache(maxsize=None)
def _calendar_hint(src):
    cal = _read(src, "addons", "resource", "models", "resource_calendar.py")
    names = [n for n in ("plan_days", "get_work_hours_count", "_works_on_date") if re.search(rf"^\s+def {n}\(", cal, re.M)]
    return (f"company.resource_calendar_id: resource.calendar {' / '.join(names)}" if names
            else "company.resource_calendar_id")


def check_portal_author(ix, path, lines, added, moddir, vfs):
    """A /my route creates a record with sudo() (the user stays the customer) and the model's create posts with no
    author_id: the customer is the author, and mail does not notify a message's author."""
    if "skip_author_id" not in _read(ix.src, "addons", "mail", "models", "mail_thread.py"):
        return []
    tree = _tree(lines)
    if tree is None:
        return []
    from .verify_rights import _methods
    text, methods, out = "\n".join(lines), None, []
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
        deco = " ".join(ast.get_source_segment(text, d) or "" for d in fn.decorator_list)
        if "route" not in deco or "/my" not in deco:
            continue
        for ln in range(fn.lineno, (fn.end_lineno or fn.lineno) + 1):
            m = re.search(r"""env\[\s*['"]([\w.]+)['"]\s*\]\.sudo\(\)(?:\.\w+\([^()]*\))*\.create\(""", lines[ln - 1])
            # the fix this message gives, on the call itself (two builds applied it and were told again)
            if not m or ln not in added or "with_user(" in lines[ln - 1] or "mail_notify_author" in m.group(0):
                continue
            methods = methods if methods is not None else _methods(moddir, vfs)
            body = methods.get((m.group(1), "create"), "")
            for callee in re.findall(r"\.(\w+)\(", body):
                body += "\n" + methods.get((m.group(1), callee), "")
            # a template post or a comment to partners (an internal note never mails the customer anyway)
            post = re.search(r"\.(message_post_with_source|message_post_with_view|message_notify)\("
                             r"|\.(message_post)\((?=[^)]*(mt_comment|partner_ids|message_type=.comment))", body)
            # author_id does NOT help in 20: the current active user is the real author and is skipped (mail_thread.py _message_compute_real_author, ~3159)
            if post and not re.search(r"mail_notify_author|notify_author\s*=\s*True|\.send_mail\(|with_user\(", body):
                out.append((ln, "WARN", "portal-author", f"{m.group(1)} is created here as the customer (sudo() keeps "
                            f"the user), and its create posts with {post.group(1) or post.group(2)}: the customer is the "
                            "active user doing it, so Odoo takes them as the real author and never notifies them "
                            "(mail_thread.py _message_compute_real_author; author_id does not change that), and the "
                            "customer gets no email. Post with .with_context(mail_notify_author=True), or send the "
                            "template with send_mail"))
    return out


# ── XML ───────────────────────────────────────────────────────────────────────
def _transients(moddir, vfs):
    from .verify_module import _module_py_text
    out = set()
    for _p, t in _module_py_text(moddir, vfs):
        for cls in re.split(r"\n(?=class )", t):
            m = re.search(r"_name\s*=\s*['\"]([\w.]+)['\"]", cls)
            if m and re.search(r"^class \w+\([^)]*TransientModel", cls):
                out.add(m.group(1))
    return out


def check_xml_lint(ix, path, lines, added, moddir, vfs):
    from .verify import _tree as xml_tree, _walk
    from .verify_flow import _module_field_defs
    from .own_module import own_models
    tree = xml_tree(lines)
    if not tree:
        return []
    out, mdefs, own = [], _module_field_defs(moddir, vfs), own_models(moddir, vfs)
    for rec in (n for n in _walk(tree) if n["tag"] == "record"):
        fields = {k["attrs"].get("name"): k for k in rec["kids"] if k["tag"] == "field"}
        kind = rec["attrs"].get("model")
        pc = fields.get("placeholder_count") if kind == "portal.entry" else None
        if pc and pc["line"] in added:                # 20: a portal.entry record
            out += _portal_counter(ix, moddir, pc["text"].strip(), (fields.get("url") or {}).get("text", "").strip(), pc["line"])
        if kind == "ir.ui.view" and fields.get("arch") and (fields.get("type") or {}).get("text", "").strip() != "qweb":
            out += _button_colours(fields["arch"], added)
        if kind != "ir.ui.view" or fields.get("inherit_id") or not fields.get("arch"):
            continue
        model = (fields.get("model") or {}).get("text", "").strip()
        form = next((k for k in fields["arch"]["kids"] if k["tag"] == "form"), None)
        if not form or form["line"] not in added or model not in own:
            continue
        nodes = list(_walk(form))
        # a line whose state is a related copy of its document's (commission CR): core lines have neither
        line_of = "related=" in mdefs.get((model, "state"), "")
        # a wizard (TransientModel) is a dialog: a stat-button box has nowhere to lead
        if not line_of and not any(n["attrs"].get("name") == "button_box" for n in nodes) \
                and model not in _transients(moddir, vfs):
            links = sorted({d for (m, f), code in mdefs.items() if m == model for d in DOCS
                            if re.search(rf"fields\.(Many2one|One2many|Many2many)\(\s*(comodel_name\s*=\s*)?['\"]{re.escape(d)}['\"]", code)
                            and not _line_of(ix, d, model)})
            if links:
                out.append((form["line"], "WARN", "smart-button", f"{model} links to {', '.join(links)}, but its form has "
                            "no button_box: users cannot jump to those documents. Add <div class=\"oe_button_box\" "
                            "name=\"button_box\"> with a stat button (and a count) per linked document"))
        if not line_of and _has_field(ix, model, "state", mdefs) and "Selection(" in mdefs.get((model, "state"), "Selection(") \
                and not _has_field(ix, model, "stage_id", mdefs) and model not in _no_table(moddir, vfs) \
                and not any("statusbar" in n["attrs"].get("widget", "") for n in nodes) \
                and not any(n["attrs"].get("name") == "state" and n["attrs"].get("invisible") in ("1", "True")
                            for n in nodes):
            # a statusbar subclass (stock_picking_locked_statusbar) is one; state kept invisible="1" on purpose (a
            # detail pop-up like stock.move.operations.form in 20) is the author's choice
            out.append((form["line"], "WARN", "statusbar", f"{model} has a state, but its form shows no statusbar: add "
                        "<header> with <field name=\"state\" widget=\"statusbar\"/> (and the buttons that move it)"))
        for b in nodes:
            if b["tag"] == "button" and "oe_stat_button" in b["attrs"].get("class", "") and b["line"] in added \
                    and not any(k["tag"] == "field" for k in _walk(b)) and "t-" not in str(b["attrs"]) \
                    and "_id" not in b["attrs"].get("invisible", "") \
                    and re.search(r"[^s]s$", b["attrs"].get("name", "")):     # opens a LIST (action_view_calls), not one record
                out.append((b["line"], "WARN", "stat-button", f"smart button {b['attrs'].get('name', '')} shows no count: "
                            "add a computed Integer (e.g. x_count) and <field name=\"x_count\" widget=\"statinfo\"/> inside it"))
    for ln in sorted(added):                         # 17-19: <t t-set="placeholder_count" t-value="'x_count'"/>
        m = re.search(r"""t-set=["']placeholder_count["']\s+t-value=["']'(\w+)'""", lines[ln - 1] if ln <= len(lines) else "")
        if m:
            near = "\n".join(lines[max(0, ln - 8):ln + 8])
            url = re.search(r"""t-set=["']url["']\s+t-value=["']'(/[^']*)'""", near)
            out += _portal_counter(ix, moddir, m.group(1), url.group(1) if url else "", ln)
    return out + _form_chatter(ix, lines, added, moddir, vfs, tree)


def _no_table(moddir, vfs):
    """Models of the module with no table of their own rows (_auto = False reports)."""
    from .verify_module import _module_py_text
    return {m.group(1) for _p, t in _module_py_text(moddir, vfs) for c in re.split(r"\n(?=class )", t)
            for m in [re.search(r"_name\s*=\s*['\"]([\w.]+)['\"]", c)] if m and re.search(r"_auto\s*=\s*False", c)}


def _form_chatter(ix, lines, added, moddir, vfs, tree):
    """A log / call / history model of the module that is a mail.thread, whose forms (in all its files) never show
    the chatter."""
    from .verify import _walk
    from .verify_module import _module_py_text
    py = "\n".join(t for _p, t in _module_py_text(moddir, vfs))
    out = []
    for rec in (n for n in _walk(tree) if n["tag"] == "record" and n["attrs"].get("model") == "ir.ui.view"):
        fields = {k["attrs"].get("name"): k for k in rec["kids"] if k["tag"] == "field"}
        model = (fields.get("model") or {}).get("text", "").strip()
        form = next((k for k in (fields.get("arch") or {"kids": []})["kids"] if k["tag"] == "form"), None)
        if not form or fields.get("inherit_id") or form["line"] not in added or re.split(r"[._]", model)[-1] not in LOG_WORDS:
            continue
        cls = re.search(rf"_name\s*=\s*['\"]{re.escape(model)}['\"].*?(?=^class |\Z)", py, re.S | re.M)
        if not cls or "mail.thread" not in cls.group(0):
            continue
        xml = "\n".join(_read(os.path.join(r, f)) for r, _d, fs in os.walk(moddir) for f in fs if f.endswith(".xml"))
        if not any(f'<field name="model">{model}</field>' in rec_text and re.search(r"<chatter\b|oe_chatter", rec_text)
                   for rec_text in xml.split("<record")):
            out.append((form["line"], "WARN", "chatter", f"{model} is a mail.thread model, but none of its forms shows the "
                        "chatter: messages, followers and activities stay invisible. Add the chatter at the end of the form"))
        break
    return out


def _portal_counter(ix, moddir, counter, url, line):
    import glob
    js = {os.path.basename(f): _read(f) for f in glob.glob(os.path.join(ix.src, "addons", "portal", "static", "src", "**", "*.js"),
                                                           recursive=True) if "portal" in os.path.basename(f)}
    where = next(((f, re.search(r"\b(_?getCountersAlwaysDisplayed)\(\)\s*\{", t)) for f, t in sorted(js.items())
                  if re.search(r"\b(_?getCountersAlwaysDisplayed)\(\)\s*\{", t)), None)
    if not where or not counter:
        return []
    own_js = "\n".join(_read(os.path.join(r, f)) for r, _d, fs in os.walk(moddir) for f in fs if f.endswith(".js"))
    if counter in own_js:
        return []
    from .verify_module import _module_py_text
    from .verify_odoo_facts import portal_counted
    texts = [t for _p, t in _module_py_text(moddir, {})]
    # it counts the customer's invoices and the page records a promise ON them: at 0 there is nothing to act on
    counted = next((c for c in (portal_counted(t, counter) for t in texts) if c), None)
    for t in texts:
        for m in re.finditer(r"@\w+\.route\(([^)]*)\)\s*\n\s*def\s+\w+\(.*?(?=\n\s*@\w+\.route|\Z)", t, re.S):
            paths = re.findall(r"['\"](/[^'\"]*)['\"]", m.group(1))
            created = set(re.findall(r"""env\[['"]([\w.]+)['"]\][^\n]{0,60}?\.create\(""", m.group(0)))
            if counted and created and counted not in created:
                continue
            if url and any(p.startswith(url) for p in paths) and re.search(r"\.create\(", m.group(0)):
                return [(line, "WARN", "portal-counter", f"placeholder_count {counter!r}: the My Account card is hidden "
                         f"while the count is 0 ({where[0]} shows 0 only for {where[1].group(1)}), "
                         f"but customers create their FIRST record from {url}: they never find the page. Add this "
                         f"counter to {where[1].group(1)} with a patch in your module's frontend JS, as core does "
                         f"(account: static/src/interactions/account_portal.js returns super's list .concat(['invoice_count'])), "
                         "listed in 'web.assets_frontend'. Keep placeholder_count; is_config_card does not show a card "
                         "that has a counter (portal.entry _filter_visible_portal_cards keeps config cards without one)")]
    return []


def _line_of(ix, doc, model):
    """model is a line of doc: doc has a One2many of model (stock.picking.move_ids for stock.move, account.move.line_ids
    in 20). The line form opens from its document, whose Many2one already links back: no smart button needed."""
    rows = ix.q("""select m.code from members m join classes c on c.id = m.class_id join active a using(root, module)
                   where c.model = ? and m.kind = 'One2many'""", (doc,))
    return any(re.search(rf"""One2many\(\s*(?:comodel_name\s*=\s*)?['"]{re.escape(model)}['"]""", code or "") for (code,) in rows)


# ── button colours in backend views: Odoo styles them btn-primary (the main action) / btn-secondary / btn-link. An
# agent made Disconnect red, Resolve green and Pause yellow; no form header of Odoo 17 to 20 has a red / green / yellow
# button, and none of 3688 core backend views gives a button a colour by style= (website / portal QWeb templates do
# use them, and are not checked here) ──
BUTTON_COLOUR = re.compile(r"\bbtn-(?:outline-)?(danger|success|warning|info)\b")
STYLE_COLOUR = re.compile(r"(?i)(?:^|;)\s*(?:color|background(?:-color)?)\s*:")


def _button_colours(arch, added):
    from .verify import _walk
    out = []
    for n in _walk(arch):
        if n["tag"] != "button" or n["line"] not in added:
            continue
        label = n["attrs"].get("string") or n["attrs"].get("name") or "a button"
        m = BUTTON_COLOUR.search(n["attrs"].get("class", ""))
        if m:
            out.append((n["line"], "WARN", "button-colour", f"button {label!r} is coloured {m.group(0)}: Odoo's views "
                        "style buttons btn-primary (the one main action of the form) or btn-secondary, never red / "
                        "green / yellow (no form header in Odoo has one). Use btn-secondary; a destructive action "
                        "gets confirm=\"...\" instead of a red colour"))
        elif STYLE_COLOUR.search(n["attrs"].get("style", "")):
            out.append((n["line"], "WARN", "button-colour", f"button {label!r} sets its colour with style=: it ignores "
                        "the Odoo theme (dark mode included). Use btn-primary / btn-secondary / btn-link"))
    return out


# ── digit-selection: only a choice between NUMBERS, not named options keyed by digits ──
NUMBER_LABEL = re.compile(r"(?i)\s*(%|percent|x|h|d|days?|weeks?|months?|years?|hours?|minutes?)?\s*")


def _number_choice(elts):
    """every label is its key with at most a unit ('50 %', '12 months'): a pick among numbers. A code list ('01',
    leading zero: l10n_ar account_tax_group.py) or named options keyed by digits ('1' Months / '12' Years in
    account_asset, '404 Not Found' in website_rewrite, '1' Unhappy in im_livechat) is a list of text codes."""
    for e in elts:
        key = e.elts[0].value
        label = next((n.value for n in ast.walk(e.elts[1]) if isinstance(n, ast.Constant) and isinstance(n.value, str)),
                     None) if len(e.elts) > 1 else None
        if key != str(int(key)) or label is None or key not in label \
                or not NUMBER_LABEL.fullmatch(label.replace(key, "", 1)):
            return False
    return True


# ── group-recipients: only when the group's users get something ──
SENDS = re.compile(r"message_post|message_notify|_message_log|_bus_send|activity_schedule|notify|send_mail|"
                   r"message_subscribe|\bpartner_ids|mail\.mail|mail\.activity|_send\(")


def _sends_to_group(code, m, fsrc):
    """the group's users are recipients here: the method sends something, and the line is no test (`if group.users:`
    in helpdesk_timesheet), no change of the group itself (hr_attendance `group.user_ids = [(3, id)]`), no set
    arithmetic with the users at hand (hr_recruitment `self - group.users`, website `group.users & self`) and no domain
    string ('group_id.user_ids', documents)."""
    if not SENDS.search(fsrc) or re.search(r"def _compute_", fsrc):
        return False                              # a compute stores the users (helpdesk _compute_domain_user_ids)
    before, after = code[:m.start()], code[m.end():]
    if re.match(r"\s*\._bus_send\(", after):
        return False                              # a client refresh signal, no notification (account_online_synchronization)
    return not (re.match(r"\s*(if|elif|while|return)\b", code) or re.match(r"\s*=[^=]", after)
                or re.search(r"\bself\s*[-&|]\s*$", before) or re.match(r"\s*[-&|]\s*self\b", after)
                or re.search(r"['\"]\w*$", before))
