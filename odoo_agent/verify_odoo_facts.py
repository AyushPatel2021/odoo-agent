"""Odoo facts an agent easily gets wrong, each checked against the checkout.

  lot-company     a serial's company_id is False when its product has no company (stock_lot.py: the lot takes the
                  product's company): `lot.company_id` as the company of a new record leaves a required field empty,
                  a ('company_id', 'in', company_ids) filter on serials hides every shared product's machine
  users-sudo      a compute on res.users that reads with sudo(): every internal user can read every user record, so
                  each user's figures (commission, totals) are shown to anyone who opens a user
  empty-upload    request.httprequest.files.getlist(...) without skipping parts with an empty filename: with no file
                  picked the browser still sends one empty part, so an optional upload is refused or stored empty
  global-company  a rule with no groups on a model the module does not define (a core model), filtering
                  company_id without False: it narrows that model for EVERY user and every core flow, and hides the
                  records with no company (serials of shared products, ...). Core's own such rows always keep False.
  qweb-mustache   {{ expr }} in the text of a mail body_html or a QWeb template: only inline-template
                  fields (subject, email_from, partner_to ...) and t-attf-* / t-valuef values render {{ }}; in QWeb
                  text it is printed as-is, so the customer reads "{{ object.name }}"
  cron-skip-window a scheduled job reads a window (search(..., limit=N)) and then skips records of it
                  in Python (continue): the skipped ones come first again every run and can fill the whole window,
                  so newer records are never reached (leads ordered by id, finished ones skipped)
  fixed-record    (new modules) business code takes a core stage or activity type by its xml id
                  (env.ref('crm.stage_lead2')): the user cannot pick another one, the module is not configurable.
                  A setting (Many2one) defaulting to that record fixes it
  own-docs        a model of the module linked to a lead / order / invoice that the Sales "Own Documents
                  Only" group reads with no rule: every salesperson reads every record, while core gives that group
                  its own leads and orders only ("salesmen can read every call")
  hidden-menu     a menu placed under a core menu that core ships INACTIVE (sale.sale_menu_root is
                  active="False" until sale_management turns it on): without that module nobody sees the menu (an
                  accounting user gets no Commissions menu)
  env-sudo        request.env(user=x).sudo(): env(...) returns an Environment, which has no sudo() (records
                  do; odoo/orm/environments.py): AttributeError, so every webhook answers 500.
                  Use env(user=x, su=True) or env['model'].with_user(x).sudo()
  phone-blacklist (new modules) the module dials / texts phone numbers but never reads Odoo's phone
                  blacklist (phone_sanitized_blacklisted on every mail.thread.phone record, e.g. crm.lead) nor records an
                  opt-out in it (phone.blacklist.add): blacklisted numbers are called and "stop calling" is lost
  meeting-lead    a calendar.event made for a lead without opportunity_id: crm counts a lead's meetings by
                  calendar_event_ids (One2many on opportunity_id, 17 to 20), so the lead shows "No Meeting"
  settings-markup a Settings view with the pre-17 <div class="app_settings_block">: 17 to 20 build the
                  Settings page from <app> / <block> / <setting> (core: 0 old blocks, 22+ <app> per version), so the
                  fields show under every app with no tab of their own
  portal-card-zero (20) a My Account card (portal.entry) with placeholder_count is shown only while its count
                  is above 0 (portal_home_counters.js), unless a frontend patch adds the counter to
                  getCountersAlwaysDisplayed (account_portal.js): a customer with no claims yet never sees the card
                  that starts the first one. is_config_card does not help a card with a counter
  code quality, new modules only (core does some of these on purpose):
  action-done         picking / move ._action_done() called directly: skips reservation and validation (core's own
                      flow is button_validate)
  send-mail-thread    template.send_mail(...) for a record with a chatter: the mail is not logged on the record
                      (message_post_with_source does both)
  unlink-raise        an unlink() override that raises: Odoo wants @api.ondelete(at_uninstall=False), so uninstall works
  portal-write        an access row that lets the PORTAL group create / write / delete a model of the module: a
                      portal user can call create over RPC (/web/dataset/call_kw) and skip every check of the
                      controller, e.g. a claim on another customer's serial. The portal needs read;
                      the controller creates with sudo() after its checks
  hidden-required     a button refuses while field F is empty, F is hidden by a condition on G, and that same button
                      is what sets G: from the form F can never be filled first (Replace
                      needs the replacement serial, shown only once solution is 'replace', which Replace sets)
  access-noop         (20) an ir.access row with no group and no domain: 20 treats a groupless row as a RESTRICTION
                      (ir_access.py kind), and an empty restriction does nothing, so it grants nobody anything
                      (rows meant as read access for everyone)
  portal-create-nosudo a customer page (a /my route or a CustomerPortal controller) creates a record of the module
                      WITHOUT sudo(): portal users have no create right (and must not, see portal-write), and the
                      record's create() reads what they cannot (ir.sequence, the manager's contact): 403 for every
                      customer. Check ownership in the controller, then create with sudo()
"""
import ast
import os
import re


def _lot_company_fact(ix):
    """True when this checkout's stock.lot takes its company from the product (company_id False for shared products)."""
    p = os.path.join(getattr(ix, "src", "") or "", "addons", "stock", "models", "stock_lot.py")
    try:
        src = open(p, encoding="utf-8", errors="ignore").read()
    except OSError:
        return False
    return bool(re.search(r"company_id\s*=\s*fields\.Many2one\([^)]*related=['\"]product_id\.company_id['\"]", src, re.S)
                or re.search(r"product_id\.company_id", src))


def _model_ref(body):
    """(module or '', model stem) of a record's model_id ref, attributes in either order (core writes both:
    sale/security/ir_rules.xml has <field ref="model_sale_order_line" name="model_id"/>)."""
    tag = re.search(r'<field\b[^>]*\bname="model_id"[^>]*>', body)
    ref = re.search(r'\bref="(?:(\w+)\.)?model_(\w+)"', tag.group(0)) if tag else None
    return (ref.group(1) or "", ref.group(2)) if ref else None


def check_lot_company(ix, path, lines, added):
    if not path.endswith(".py") or "/tests/" in path:
        return []
    out, fact = [], None
    for ln in sorted(added):
        line = lines[ln - 1] if ln <= len(lines) else ""
        # the company of a NEW record taken from the serial (a vals key, or with_company(lot.company_id) right before
        # a create); core's with_company(lot.company_id).responsible_id or ... falls back and is fine
        lot_value = re.search(r"['\"]company_id['\"]\s*:\s*\b((?:\w+_)?lots?(?:_id)?)\.company_id(?:\.id)?(?![\w.])(?!\s*or\b)", line) or \
            re.search(r"with_company\(\s*\b((?:\w+_)?lots?(?:_id)?)\.company_id\s*\)[^\n]*\.create\(", line)
        lot_filter = re.search(r"\(\s*['\"]company_id['\"]\s*,\s*['\"]in['\"]\s*,[^)]*company_ids", line) and \
            not re.search(r"^\s*domain\s*=|domain=\"", line) and \
            re.search(r"stock\.lot", "\n".join(lines[max(0, ln - 8):ln + 2]))
        if not (lot_value or lot_filter):
            continue
        near = "\n".join(lines[max(0, ln - 3):ln])
        keeps_false = lot_filter and re.search(r"['\"]company_id['\"]\s*,\s*['\"](=|in)['\"]\s*,\s*(False|\[False)", near + line)
        if keeps_false and "/controllers/" in path:
            # the filter keeps False, so 'add False' would be wrong advice; on a
            # customer page the real problem is that a portal user's companies are only their own
            out.append((ln, "WARN", "lot-company", "a customer page filters serials by the portal user's companies "
                        "(user.company_ids): a customer belongs to one company only, so machines sold by the other "
                        "company are hidden from them. Filter by what the customer owns (the serial's customer / "
                        "partner, child_of their commercial partner) and read with sudo()"))
            continue
        if keeps_false:
            continue
        fact = _lot_company_fact(ix) if fact is None else fact
        if not fact:
            return []
        if lot_value:
            out.append((ln, "ERROR", "lot-company", f"{lot_value.group(1)}.company_id is False for a "
                        "serial of a product with no company (the default: stock.lot takes the product's company, "
                        "addons/stock/models/stock_lot.py), so the new record gets an empty company: use "
                        "`lot.company_id or <the user's / record's company>`"))
        else:
            out.append((ln, "ERROR", "lot-company", "this filter keeps only serials whose company_id is one of the user's "
                        "companies, but a serial of a product with no company (the default) has company_id False "
                        "(addons/stock/models/stock_lot.py): add False, e.g. ('company_id', 'in', company_ids.ids + [False])"))
    return out


def check_users_sudo(path, lines, added):
    if not path.endswith(".py") or "/tests/" in path:
        return []
    text = "\n".join(lines)
    if "res.users" not in text or "sudo()" not in text:
        return []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out = []
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        body = ast.get_source_segment(text, cls) or ""
        if not re.search(r"_inherit\s*=\s*\[?\s*['\"]res\.users['\"]", body):
            continue
        # money figures only (Float / Monetary): core computes links and flags on users with sudo, which is fine
        computes = {k.value.value for st in cls.body if isinstance(st, ast.Assign) and isinstance(st.value, ast.Call)
                    and getattr(st.value.func, "attr", "") in ("Float", "Monetary")
                    for k in st.value.keywords if k.arg == "compute" and isinstance(k.value, ast.Constant)}
        for fn in (n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in computes and n.lineno in added):
            src = ast.get_source_segment(text, fn) or ""
            if ".sudo()" in src and not re.search(r"env\.user\b|env\.uid\b|self\.env\.user\.id|== self\.env\.user", src):
                out.append((fn.lineno, "ERROR", "users-sudo", f"{fn.name} computes figures on res.users with sudo(): every "
                            "internal user can read every user record (base: res.users read for all employees), so "
                            "these figures of EVERY user are shown to anyone who opens a user. Compute them only for "
                            "the current user (record == self.env.user, else 0) or keep them on the module's own model "
                            "behind its record rules"))
    return out


def _plain_upload_form(moddir):
    """The module has a plain HTML form with a file input (a portal / website page posting the form itself): a JS
    upload (the web client, social posts) sends only the picked files, a plain form always sends the field."""
    for root, _d, fs in os.walk(moddir or "."):
        for f in fs:
            if f.endswith(".xml"):
                t = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                # documents' share page posts the form from the input's own onchange: never without a file
                optional = [i for i in re.findall(r"<input\b[^>]*type=['\"]file['\"][^>]*>", t, re.S)
                            if not re.search(r"onchange=['\"][^'\"]*submit", i)]
                if re.search(r"<form\b[^>]*method=['\"]post['\"]", t, re.I) and optional:
                    return True
    return False


def check_empty_upload(path, lines, added, moddir=None):
    if not path.endswith(".py") or "/tests/" in path or not moddir or not _plain_upload_form(moddir):
        return []
    out = []
    for ln in sorted(added):
        line = lines[ln - 1] if ln <= len(lines) else ""
        if re.search(r"httprequest\.files\.getlist\(", line):
            near = "\n".join(lines[ln - 1:ln + 40])         # the rest of the function: a filename check anywhere
            near = near.split("\n    def ")[0].split("\n    @")[0]
            # a real filter on the name (not the name used as the attachment's name)
            # 'if not f or not f.filename', '[f for f in files if f and f.filename]' are filters too (a build spent 5
            # minutes searching where the warning came from for code that already skipped them)
            if not re.search(r"\b(?:if|and|or|not)\s+(?:not\s+)?[\w.]+\.filename\b|\.filename\s*(and|or|!=|==)|"
                             r"filter\w*\([^)]*filename|for \w+ in [\w.()']+ if [\w.]+\.filename", near):
                out.append((ln, "WARN", "empty-upload", "with no file picked the browser still sends ONE empty part (no "
                            "filename, application/octet-stream) and werkzeug keeps it: skip parts whose filename is "
                            "empty, or an optional upload is refused / stored as an empty file"))
    return out


def check_odoo_facts(ix, path, lines, added, moddir=None, vfs=None):
    if "/tests/" in path:
        return []
    return check_lot_company(ix, path, lines, added) + check_users_sudo(path, lines, added) + \
        check_empty_upload(path, lines, added, moddir) + check_global_company(path, lines, added, moddir, ix) + \
        check_qweb_mustache(path, lines, added) + check_cron_skip_window(path, lines, added) + \
        check_fixed_record(path, lines, added, moddir) + check_own_docs(path, lines, added, moddir) + \
        check_hidden_menu(ix, path, lines, added, moddir) + check_env_sudo(path, lines, added) + \
        check_phone_blacklist(path, added, moddir) + check_meeting_lead(path, lines, added) + \
        check_settings_markup(ix, path, lines, added) + check_portal_card_zero(path, lines, added, moddir) + \
        check_code_quality(path, lines, added, moddir) + check_portal_write(path, lines, added, moddir) + \
        check_hidden_required(path, lines, added, moddir) + check_access_noop(path, lines, added, moddir) + \
        check_portal_create_nosudo(path, lines, added, moddir)


# ── global-company, qweb-mustache, cron-skip-window, fixed-record ──
COMPANY_IN = re.compile(r"""company_id['"]\s*,\s*['"](?:in|child_of|=)['"]""")


def _own_models(moddir):
    names = set()
    for root, _dirs, files in os.walk(moddir or ""):
        for f in files:
            if f.endswith(".py"):
                src = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                names |= set(re.findall(r"^\s+_name\s*=\s*['\"]([\w.]+)", src, re.M))
    return {n.replace(".", "_") for n in names}


def check_global_company(path, lines, added, moddir, ix=None):
    """Rules without groups on a core model that filter company_id without keeping False (see the module doc)."""
    found = []                                           # (line, model)
    text = "\n".join(lines)
    if path.endswith("ir.access.csv"):
        import csv
        import io
        rows = list(csv.reader(io.StringIO(text)))
        head = rows[0] if rows else []
        if not {"model_id", "group_id/id", "domain"} <= set(head):
            return []
        for i, r in enumerate(rows[1:], 2):
            r = dict(zip(head, r))
            if not (r.get("group_id/id") or "").strip() and COMPANY_IN.search(r.get("domain") or "") \
                    and "False" not in r["domain"]:
                found.append((i, r["model_id"].strip().replace(".", "_")))
    elif path.endswith(".xml") and 'model="ir.rule"' in text:
        for m in re.finditer(r'<record\b[^>]*\bmodel="ir\.rule"[^>]*>(.*?)</record>', text, re.S):
            body = m.group(1)
            # only a ref into ANOTHER module (stock.model_stock_lot): an unprefixed ref is a model the module also
            # inherits, and core uses those for models whose company is required (hr.work.entry, 17 / 18)
            ref = _model_ref(body)
            model = ref if ref and ref[0] and ref[0] != os.path.basename(os.path.normpath(moddir or "")) else None
            dom = re.search(r'name="domain_force"[^>]*>(.*?)</field>|name="domain_force"[^>]*eval="([^"]*)"', body, re.S)
            dom = (dom.group(1) or dom.group(2) or "") if dom else ""
            if model and 'name="groups"' not in body and COMPANY_IN.search(dom) and "False" not in dom:
                found.append((text.count("\n", 0, m.start()) + 1, model[1]))
    if not found:
        return []
    own = _own_models(moddir)
    mod = os.path.basename(os.path.normpath(moddir or ""))

    def elsewhere(model):
        """Some other module of the checkout defines or inherits it (a model only this module names is its own, even
        before its file is written: a csv written a moment before the model file got this ERROR)."""
        try:
            return ix is None or bool(ix.q("select 1 from classes where replace(model, '.', '_') = ? and module != ? limit 1",
                                           (model.removeprefix("model_"), mod)))
        except Exception:  # noqa: BLE001  (an index that cannot answer: keep the finding)
            return True
    return [(ln, "ERROR", "global-company", f"this rule has no groups, so it narrows {model.replace('_', '.')} (not a "
             "model of this module) for EVERY user and every core flow, and its company filter drops the records "
             "with no company (core leaves company_id empty on shared ones, e.g. serials of a product with no company). "
             "Give the rule the module's group(s), or keep False: ('company_id', 'in', company_ids + [False])")
            for ln, model in found if ln in added and model not in own and elsewhere(model)]



# text after an opening or closing tag; a lowercase expression (whatsapp previews show "{{Location name}}" on
# purpose); no quote in the text (a '>' inside an attribute value is not the end of the tag)
TEXT_MUSTACHE = re.compile(r"""<(/?\w+)([^>]*)>([^<"]*\{\{\s*[a-z_][^<"]*\}\})""")


def check_qweb_mustache(path, lines, added):
    if not path.endswith(".xml") or "/static/" in path:
        return []
    out, inside = [], None                               # inside: the closing tag of the QWeb text (body / template)
    for ln, line in enumerate(lines, 1):
        rest = line
        if inside is None:
            m = re.search(r'<field\s+name="body_html"[^>]*>|<template\b[^>]*>', line)
            if not m:
                continue
            inside, rest = ("</field>" if "body_html" in m.group(0) else "</template>"), line[m.start():]
        # ponytail: {{ }} only when it is element text on the line (>.. {{ x }} ..<); text that starts on its own line
        # is not seen (upgrade: carry the text context across lines)
        for t in TEXT_MUSTACHE.finditer(rest):
            if ln in added and t.group(1).lstrip("/") not in ("attribute", "field") and not re.search(r'name="t-(attf|valuef)', t.group(2)):
                out.append((ln, "ERROR", "qweb-mustache", "{{ ... }} in QWeb text is printed as-is (only subject / "
                            "email_from / partner_to style fields and t-attf-* / t-valuef values render it): use "
                            '<t t-out="object.name"/> in the text'))
                break
        if inside in rest[1:]:
            inside = None
    return out


def _marks(loop):
    """The loop writes on its own record (rec.x = ..., rec.write(...)): skipped records leave the window (core's
    ai_documents sets ai_to_sort = False first)."""
    var = loop.target.id if isinstance(loop.target, ast.Name) else None
    for n in ast.walk(loop):
        tgt = n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, ast.AugAssign) else []
        if any(isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == var for t in tgt):
            return True
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "write" \
                and isinstance(n.func.value, ast.Name) and n.func.value.id == var:
            return True
    return False


def _filters_in_python(fn, var):
    """The window `var` is narrowed after the search: a loop over it that skips (continue), .filtered /
    .filtered_domain on it, or the window handed to a method of the module (campaign._due_leads(leads))."""
    for n in ast.walk(fn):
        if isinstance(n, ast.For) and isinstance(n.iter, ast.Name) and n.iter.id == var \
                and any(isinstance(c, ast.Continue) for b in n.body for c in ast.walk(b)) and not _marks(n):
            return n.lineno
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            if n.func.attr in ("filtered", "filtered_domain") and isinstance(n.func.value, ast.Name) and n.func.value.id == var:
                return n.lineno
            # a helper that SELECTS (its name says so): a _queue_leads(leads) that only creates the calls, the
            # domain already excludes the called leads
            if re.match(r"_(due|eligib|filter|pending|ready|select|pick|todo|to_call|allowed|valid)", n.func.attr) and any(isinstance(a, ast.Name) and a.id == var or isinstance(a, ast.Call)
                                                   and isinstance(a.func, ast.Attribute) and isinstance(a.func.value, ast.Name)
                                                   and a.func.value.id == var for a in n.args):
                return n.lineno
    return None


def check_cron_skip_window(path, lines, added):
    if not path.endswith(".py"):
        return []
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    fns = [f for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))]
    # a job and the methods it calls by name (one hop: _cron_dial -> self.search(...)._dial())
    jobs = {f.name for f in fns if "cron" in f.name}
    for f in fns:
        if f.name in jobs:
            jobs |= {n.func.attr for n in ast.walk(f) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    out = []
    for fn in fns:
        if fn.name not in jobs:
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                    and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute) \
                    and node.value.func.attr == "search" and any(
                        k.arg == "limit" and not (isinstance(k.value, ast.Constant) and k.value.value == 1)
                        for k in node.value.keywords):
                order = next((k.value.value for k in node.value.keywords if k.arg == "order"
                              and isinstance(k.value, ast.Constant) and isinstance(k.value.value, str)), "")
                if re.search(r"last|attempt|next_|retry", order):
                    continue                      # the fix itself: the window rotates (core bank statement cron, 20)
                at = _filters_in_python(fn, node.targets[0].id)
                if at and node.lineno in added:
                    out.append((node.lineno, "WARN", "cron-skip-window", f"{fn.name} (run by a scheduled job) reads a "
                                f"window of records (limit=) and narrows it in Python afterwards (line {at}): the "
                                "records it drops come first again on every run and can fill the whole window, so "
                                "newer ones are never reached. Put the conditions in the search domain (not called "
                                "yet, attempts left, due date), order by the last attempt, or mark skipped records"))
    return out

# mail_activity_data_todo is the generic to-do every module uses, mail_activity_data_warning the system's own
# "something failed" type (sale_subscription_stock sale_order: delivery creation failed); stages and the other
# activity types are choices
FIXED_REF = re.compile(r"""\.ref\(\s*['"]((\w+)\.(\w*(?:stage|activity_data_(?!(?:todo|warning)\b)\w+|activity_type)\w*))['"]""")


def check_fixed_record(path, lines, added, moddir):
    if not path.endswith(".py") or "/migrations/" in path or not moddir:
        return []
    from .verify_module import is_new_module
    mod = os.path.basename(os.path.normpath(moddir))
    out = []
    for ln in sorted(added):
        line = lines[ln - 1] if ln <= len(lines) else ""
        m = FIXED_REF.search(line)
        if not m or m.group(2) == mod or "default" in line or not is_new_module(moddir):
            continue
        # an activity type compared, not chosen: finding the activity the flow scheduled itself to close it
        # (l10n_be_reports_post_wizard vat_pay_wizard.mark_paid: activity_type_id == env.ref(...))
        if "activity" in m.group(3) and re.search(r"(==|!=)\s*self\.env\.ref\(|\.ref\([^)]*\)\s*(==|!=)", line):
            continue
        # the value seeds a record that has an xml id ('xml_id': ..., 'values': {...}): an editable server action /
        # template the user can change afterwards (marketing_automation_crm marketing_campaign)
        if _seeds_xml_record(lines, ln):
            continue
        out.append((ln, "WARN", "fixed-record", f"{m.group(1)} is taken by its xml id in the module's logic: the user "
                    "cannot choose another stage / activity type. If the request asks for configuration, read it from a "
                    f"setting or a field (a Many2one with default=lambda self: self.env.ref('{m.group(1)}', False))"))
    return out


def _seeds_xml_record(lines, ln):
    """Line ln sits in a dict literal of a function that also names an 'xml_id' key (seed data of a record)."""
    start = next((i for i in range(ln - 1, 0, -1) if re.match(r"\s*def ", lines[i - 1])), 1)
    end = next((i for i in range(ln + 1, len(lines) + 1) if re.match(r"\s*def ", lines[i - 1])), len(lines) + 1)
    return bool(re.search(r"['\"]xml_id['\"]\s*:", "\n".join(lines[start - 1:end - 1])))


OWN_GROUP = "sales_team.group_sale_salesman"
# the record's OWNING link (a call of a lead); a helper link (a campaign's test_lead_id) is configuration
DOC_LINK = re.compile(r"""^\s+(?:lead|opportunity|order|sale_order|move|invoice)_id\s*=\s*fields\.Many2one\(\s*"""
                      r"""(?:comodel_name\s*=\s*)?['"](crm\.lead|sale\.order|account\.move)['"]""", re.M)


def _linked_models(moddir):
    """Models of the module with a Many2one to a lead / order / invoice: {model: comodel}."""
    out = {}
    for root, _d, files in os.walk(moddir or ""):
        if "/tests" in root:
            continue
        for f in files:
            if f.endswith(".py"):
                src = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                for cls in re.split(r"\nclass ", src):
                    name = re.search(r"""^\s+_name\s*=\s*['"]([\w.]+)['"]""", cls, re.M)
                    link = DOC_LINK.search(cls)
                    if name and link and not re.match(r"\w+\(models\.TransientModel\)", cls):   # wizards
                        out[name.group(1)] = link.group(1)
    return out


def _owner_rules(moddir):
    """Models that have a rule / domain row naming an owner (user_id, create_uid, salesman)."""
    found = set()
    for root, _d, files in os.walk(moddir or ""):
        for f in files:
            p = os.path.join(root, f)
            if f.endswith(".csv"):
                import csv
                for r in csv.DictReader(open(p, encoding="utf-8", errors="ignore")):
                    if re.search(r"user_id|create_uid|user\.id", r.get("domain") or ""):
                        found.add((r.get("model_id") or "").strip())
            elif f.endswith(".xml"):
                text = open(p, encoding="utf-8", errors="ignore").read()
                for m in re.finditer(r'<record\b[^>]*model="ir\.rule"[^>]*>(.*?)</record>', text, re.S):
                    ref = _model_ref(m.group(1))
                    if ref and re.search(r"user_id|create_uid|user\.id", m.group(1)):
                        found.add(ref[1])
    return found


def check_own_docs(path, lines, added, moddir):
    if not path.endswith(".csv") or not moddir:
        return []
    from .verify_module import is_new_module
    if not is_new_module(moddir):
        return []                     # core keeps some logs / reports readable to all salespeople on purpose
    import csv
    import io
    rows = list(csv.reader(io.StringIO("\n".join(lines))))
    if not rows:
        return []
    head = rows[0]
    model_col = "model_id" if "model_id" in head else "model_id:id" if "model_id:id" in head else None
    group_col = "group_id/id" if "group_id/id" in head else "group_id:id" if "group_id:id" in head else None
    if not (model_col and group_col):
        return []
    linked, ruled, out = None, None, []
    for i, r in enumerate(rows[1:], 2):
        r = dict(zip(head, r))
        if (r.get(group_col) or "").strip() != OWN_GROUP or (r.get("domain") or "").strip() or i not in added:
            continue
        model = (r.get(model_col) or "").strip()
        model = model[len("model_"):].replace("_", ".") if model_col == "model_id:id" else model
        linked = _linked_models(moddir) if linked is None else linked
        key = next((m for m in linked if m == model or m.replace(".", "_") == model.replace(".", "_")), None)
        if not key:
            continue
        ruled = _owner_rules(moddir) if ruled is None else ruled
        if key in ruled or key.replace(".", "_") in ruled:
            continue
        out.append((i, "WARN", "own-docs", f"Sales / Own Documents Only reads every {key} record (no rule): each "
                    f"salesperson sees the {key} of everyone's {linked[key]} records, while core gives this group its "
                    "own leads and orders only. Add a row / rule for the group with a domain on the owner, e.g. "
                    f"[('{'lead_id' if linked[key] == 'crm.lead' else 'order_id' if linked[key] == 'sale.order' else 'move_id'}"
                    ".user_id', '=', user.id)]"))
    return out



@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo
def _inactive_menus(src):
    """{module.menu_id: [modules that turn it on]} for every core menu shipped with active="False"."""
    off, on = {}, {}
    roots = [os.path.join(src, "addons"), os.path.join(src, "odoo", "addons")] + \
        [os.path.join(src, d) for d in os.listdir(src) if d.startswith("enterprise")]
    for root in roots:
        for mod in (os.listdir(root) if os.path.isdir(root) else []):
            for dirpath, _d, files in os.walk(os.path.join(root, mod)):
                for f in files:
                    if not f.endswith(".xml") or "/tests" in dirpath:
                        continue
                    text = open(os.path.join(dirpath, f), encoding="utf-8", errors="ignore").read()
                    if "menu" not in text:
                        continue
                    for tag in re.findall(r"<menuitem\b[^>]*>", text, re.S):
                        mid = re.search(r'\bid="([\w.]+)"', tag)
                        if not mid:
                            continue
                        full = mid.group(1) if "." in mid.group(1) else f"{mod}.{mid.group(1)}"
                        if re.search(r'\bactive="(False|0)"', tag):
                            off[full] = []
                        elif re.search(r'\bactive="(True|1)"', tag):
                            on.setdefault(full, []).append(mod)
                    for m in re.finditer(r'<record\b[^>]*id="([\w.]+)"[^>]*model="ir\.ui\.menu"[^>]*>(.*?)</record>', text, re.S):
                        full = m.group(1) if "." in m.group(1) else f"{mod}.{m.group(1)}"
                        if re.search(r'name="active"[^>]*eval="(True|1)"', m.group(2)):
                            on.setdefault(full, []).append(mod)
    return {k: sorted(set(on.get(k, []))) for k in off}


def check_hidden_menu(ix, path, lines, added, moddir):
    if not path.endswith(".xml") or not moddir or ix is None or not getattr(ix, "src", None):
        return []
    text = "\n".join(lines)
    if "parent=" not in text:
        return []
    from .verify_module import is_new_module
    if not is_new_module(moddir):
        return []                     # core's sale_loyalty puts its menu there on purpose (seen with sale_management)
    off = _inactive_menus(ix.src)
    from .verify import closure
    mod = os.path.basename(os.path.normpath(moddir))
    deps, out = None, []
    for ln in sorted(added):
        line = lines[ln - 1] if ln <= len(lines) else ""
        m = re.search(r'\bparent="([\w.]+)"', line)
        if not m or m.group(1) not in off:
            continue
        deps = closure(ix, mod) if deps is None else deps
        on = off[m.group(1)]
        if set(on) & deps:
            continue
        out.append((ln, "WARN", "hidden-menu", f"{m.group(1)} is shipped INACTIVE by core (active=\"False\"); only "
                    f"{', '.join(on) or 'no installed module'} turns it on, and this module does not depend on "
                    f"{'it' if len(on) == 1 else 'them'}: without {on[0] if on else 'that'} nobody sees this menu. Put the "
                    "menu under the module's own root menu (or an active core one), or depend on the module that "
                    "turns it on"))
    return out



def check_env_sudo(path, lines, added):
    if not path.endswith(".py"):
        return []
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "sudo" \
                and isinstance(n.func.value, ast.Call):
            inner = n.func.value.func
            if (isinstance(inner, ast.Attribute) and inner.attr == "env" or isinstance(inner, ast.Name) and inner.id == "env") \
                    and n.lineno in added:
                out.append((n.lineno, "ERROR", "env-sudo", "env(...) returns an Environment, and an Environment has no "
                            "sudo() (only records do; odoo/orm/environments.py): this line raises AttributeError every "
                            "time. Write env(user=..., su=True), or call .sudo() on records (env['model'].sudo())"))
    return out



# what SENDS a text or places a call through a telephony API, in Python. Not the word 'SMS' in a label (delivery_envia's
# carrier form, appointment's reminder option), and not Odoo's own SMS framework: its mass composer filters the
# blacklist itself (sms.composer mass_use_blacklist) and _message_sms / sms.sms are one notice to one record's contact
# (sign's OTP, account_followup's reminder, frontdesk_sms's arrival notice), not a campaign.
# ponytail: a campaign looping _message_sms over leads goes quiet; judge loops over sends if one shows up
DIALS = re.compile(r"Calls\.json|/Calls\b|Messages\.json|\.(calls|messages)\.create\(|\bdial\w*\s*\(", re.I)


def check_phone_blacklist(path, added, moddir):
    """Once per module, on its manifest: outbound calls / texts with no word of the phone blacklist anywhere."""
    if not path.endswith("__manifest__.py") or 1 not in added or not moddir:
        return []
    from .verify_module import is_new_module
    if not is_new_module(moddir):
        return []
    text = py = ""
    for root, _d, files in os.walk(moddir):
        if "/tests" in root:
            continue
        for f in files:
            if f.endswith((".py", ".xml")):
                t = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                text += t
                py += t if f.endswith(".py") else ""
    if not (DIALS.search(py) and re.search(r"\.(phone|mobile)\b|phone_sanitized", text)) or "blacklist" in text.lower():
        return []
    return [(1, "WARN", "phone-blacklist", "the module calls or texts phone numbers but never looks at Odoo's phone "
             "blacklist: skip records whose phone_sanitized_blacklisted is True (every mail.thread.phone model, e.g. "
             "crm.lead, has it) and record an opt-out ('stop calling') with env['phone.blacklist'].sudo().add(number)")]



def _dict_keys(node):
    return {k.value for k in node.keys if isinstance(k, ast.Constant)} if isinstance(node, ast.Dict) else None


def check_meeting_lead(path, lines, added):
    if not path.endswith(".py") or "calendar.event" not in "\n".join(lines):
        return []
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    out = []
    for fn in [f for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        dicts = {}                                         # variable -> keys of the dict literal assigned to it
        for n in ast.walk(fn):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) and _dict_keys(n.value) is not None:
                dicts[n.targets[0].id] = _dict_keys(n.value)
        for n in ast.walk(fn):
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "create" and n.args):
                continue
            target = n.func.value
            while isinstance(target, ast.Call) and isinstance(target.func, ast.Attribute):     # .sudo() / .with_context()
                target = target.func.value
            if not (isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant)
                    and target.slice.value == "calendar.event"):
                continue
            arg = n.args[0]
            keys = _dict_keys(arg) if isinstance(arg, ast.Dict) else dicts.get(arg.id) if isinstance(arg, ast.Name) else None
            src = ast.get_source_segment("\n".join(lines), fn) or ""
            if keys is None or "opportunity_id" in keys or "opportunity_id" in src or not re.search(r"crm\.lead|lead", src):
                continue
            if n.lineno in added:
                out.append((n.lineno, "WARN", "meeting-lead", "this meeting is made for a lead without opportunity_id: "
                            "crm counts a lead's meetings by calendar_event_ids (One2many on opportunity_id), so the lead "
                            "shows 'No Meeting' and its Meetings button is empty. Set 'opportunity_id': lead.id"))
    return out



def check_settings_markup(ix, path, lines, added):
    # a client template under static/ is the Settings renderer itself (web settings_form_view settings_app.xml puts
    # the class on its own div), not a settings view arch
    if not path.endswith(".xml") or "app_settings_block" not in "\n".join(lines) or "/static/" in path:
        return []
    src = getattr(ix, "src", None) if ix is not None else None
    from . import project
    try:
        major = int(str(project.odoo_version(src)).split(".")[0]) if src else 20
    except (ValueError, TypeError):
        major = 20
    if major < 17:
        return []
    return [(ln, "WARN", "settings-markup", f"<div class=\"app_settings_block\"> is the Settings markup before 17: Odoo "
             f"{major} builds the Settings page from <app string=\"...\" name=\"<module>\"> with <block> and <setting> "
             "inside (see any core res_config_settings_views.xml), so these fields show under every app with no tab")
            for ln in sorted(added) if ln <= len(lines) and "app_settings_block" in lines[ln - 1]][:1]



def portal_counted(ctrl, key):
    """The model a portal counter counts in the module's controllers (20: _prepare_portal_counter_values returns
    (model, domain, mode); older: values[key] = env[model].search_count(...)), or None."""
    # the key's line and up to three lines below it (sale_subscription 20: domain = ..., then return 'sale.order', ...),
    # the first hit wins (the next counter's return comes later)
    at = re.search(r"""['"]%s['"]""" % re.escape(key), ctrl)
    near = "\n".join(ctrl[at.start():].split("\n")[:4]) if at else ""
    m = re.search(r"""return\s*\(?\s*['"]([\w.]+)['"]|env\[['"]([\w.]+)['"]\]""", near)
    return (m.group(1) or m.group(2)) if m else None


def check_portal_card_zero(path, lines, added, moddir):
    if not path.endswith(".xml") or 'model="portal.entry"' not in "\n".join(lines) or not moddir:
        return []
    from .verify_module import is_new_module
    if not is_new_module(moddir):
        return []
    ctrl = ""
    for root, _d, files in os.walk(moddir):
        if "/controllers" in root + "/":
            ctrl += "".join(open(os.path.join(root, f), encoding="utf-8", errors="ignore").read() for f in files if f.endswith(".py"))
    if not re.search(r"""methods\s*=\s*\[[^\]]*['"]POST['"]|route\([^)]*/(new|create|submit)""", ctrl):
        return []                     # the portal only lists: a card hidden at 0 has nothing to start
    # the records the customer creates from the portal (the claim)
    created = set(re.findall(r"""env\[['"]([\w.]+)['"]\][^\n]{0,60}?\.create\(""", ctrl))
    text, out = "\n".join(lines), []
    for m in re.finditer(r'<record\b[^>]*model="portal\.entry"[^>]*>(.*?)</record>', text, re.S):
        body = m.group(1)
        key = re.search(r'name="placeholder_count"[^>]*>\s*([\w.]+)\s*<', body)
        # what the counter counts (20: _prepare_portal_counter_values returns (model, domain, mode); older: a values
        # key = env[model].search_count): a card counting what the customer CREATES there is hidden at 0; counting
        # the customer's machines is fine, and no machine means nothing to claim
        model = portal_counted(ctrl, key.group(1)) if key else None
        if model and model not in created:
            continue
        # kept visible at 0 only by the frontend patch core uses (is_config_card + a counter stays hidden: two
        # warranty builds set it as told and the card never showed)
        js = "".join(open(os.path.join(r, f), encoding="utf-8", errors="ignore").read()
                     for r, _d, fs in os.walk(moddir) for f in fs if f.endswith(".js"))
        if key and not ("getCountersAlwaysDisplayed" in js and key.group(1) in js):
            ln = text.count("\n", 0, m.start()) + 1
            if ln in added:
                out.append((ln, "WARN", "portal-card-zero", f"this My Account card counts {key.group(1)}: it shows only "
                            "while that count is above 0 (portal/static/src/interactions/portal_home_counters.js), so a "
                            "customer with none yet never sees the card that starts the first one. Keep the counter and "
                            "add it to the always-shown ones with a frontend patch, as account does "
                            "(account/static/src/interactions/account_portal.js): patch(PortalHomeCounters.prototype, "
                            "{ getCountersAlwaysDisplayed() { return super.getCountersAlwaysDisplayed(...arguments)"
                            f".concat(['{key.group(1)}']); }} }}) in a file listed in 'web.assets_frontend'. is_config_card "
                            "does not show a card that has a counter (portal.entry _filter_visible_portal_cards)"))
    return out



def _logs_after(tree, call):
    """The function around `call` also posts on the chatter (staff mail by send_mail, then message_post)."""
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef) and fn.lineno <= call.lineno <= (fn.end_lineno or fn.lineno):
            return any(isinstance(x, ast.Call) and getattr(x.func, "attr", "").startswith("message_post")
                       for x in ast.walk(fn))
    return False


def _renders_on_thread(tree, call, text, moddir):
    """Does the record the mail renders on have a chatter? The template's model (env.ref of the template in the
    method, its model_id in the module's XML), else the model of the class around the call. Unknown: yes."""
    pys = {os.path.join(r, f): open(os.path.join(r, f), encoding="utf-8", errors="ignore").read()
           for r, _d, fs in os.walk(moddir) for f in fs if f.endswith(".py") and "/tests" not in r}
    threads = set()
    for t in pys.values():
        for cls in re.split(r"\n(?=class )", t):
            m = re.search(r"_name\s*=\s*['\"]([\w.]+)['\"]", cls) or re.search(r"_inherit\s*=\s*['\"]([\w.]+)['\"]", cls)
            if m and re.search(r"_inherit\s*=\s*[\[(]?[^\n]*['\"]mail\.thread['\"]", cls):
                threads.add(m.group(1).replace(".", "_"))
    fn = next((f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)
               and f.lineno <= call.lineno <= (f.end_lineno or f.lineno)), None)
    seg = ast.get_source_segment(text, fn) or "" if fn else ""
    model = None
    ref = re.search(r"env\.ref\(\s*['\"](?:[\w]+\.)?(\w+)['\"]", seg)
    if ref:
        for r, _d, fs in os.walk(moddir):
            for f in (x for x in fs if x.endswith(".xml")):
                x = open(os.path.join(r, f), encoding="utf-8", errors="ignore").read()
                m = re.search(rf'id="{ref.group(1)}"[^>]*>(?:(?!</record>).)*?name="model_id"\s+ref="(?:\w+\.)?model_(\w+)"',
                              x, re.S)
                model = model or (m and m.group(1))
    if not model:
        cls = next((c for c in ast.walk(tree) if isinstance(c, ast.ClassDef)
                    and c.lineno <= call.lineno <= (c.end_lineno or c.lineno)), None)
        m = re.search(r"_(?:name|inherit)\s*=\s*['\"]([\w.]+)['\"]", ast.get_source_segment(text, cls) or "") if cls else None
        model = m and m.group(1).replace(".", "_")
    return not model or model in threads


def _sql_view_class(tree, fn):
    """The method belongs to a model with _auto = False (a SQL view / report): its rows are not records an uninstall
    deletes, so a raising unlink blocks nothing (esg esg_carbon_emission_report)."""
    cls = next((c for c in ast.walk(tree) if isinstance(c, ast.ClassDef) and fn in c.body), None)
    return bool(cls) and any(isinstance(a, ast.Assign) and any(getattr(t, "id", "") == "_auto" for t in a.targets)
                             and isinstance(a.value, ast.Constant) and a.value.value is False for a in cls.body)


def check_code_quality(path, lines, added, moddir):
    if not path.endswith(".py") or not moddir or "/migrations/" in path:
        return []
    from .verify_module import is_new_module
    if not is_new_module(moddir):
        return []
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    out = []
    thread = "mail.thread" in "".join(
        open(os.path.join(r, f), encoding="utf-8", errors="ignore").read()
        for r, _d, fs in os.walk(moddir) for f in fs if f.endswith(".py") and "/tests" not in r)
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.lineno in added):
            continue
        is_super = isinstance(n.func.value, ast.Call) and getattr(n.func.value.func, "id", "") == "super"
        # mail.activity._action_done marks an activity done, it moves no stock (sign sign_request: sign_activity_ids)
        activity = re.search(r"(?i)activit", ast.get_source_segment("\n".join(lines), n.func.value) or "")
        if n.func.attr == "_action_done" and "/tests/" not in path and not is_super and not activity \
                and not _own_done_step(tree, n, "\n".join(lines)):   # an override's super() is fine
            out.append((n.lineno, "WARN", "action-done", "_action_done() validates the transfer directly: no "
                        "reservation, no availability check, stock can go negative. Let the transfer be validated by "
                        "the warehouse (button_validate) or confirm and assign it (action_confirm, action_assign)"))
        elif n.func.attr == "send_mail" and thread and "/tests/" not in path and not _logs_after(tree, n) \
                and _renders_on_thread(tree, n, "\n".join(lines), moddir):
            out.append((n.lineno, "WARN", "send-mail-thread", "template.send_mail(...) sends the mail but logs nothing "
                        "on the record's chatter: record.message_post_with_source(template, "
                        "subtype_xmlid='mail.mt_comment') sends it and keeps it in the history"))
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef) and fn.name == "unlink" and fn.lineno in added and \
                any(isinstance(x, ast.Raise) for x in ast.walk(fn)) and not _sql_view_class(tree, fn):
            out.append((fn.lineno, "WARN", "unlink-raise", "unlink() that raises to forbid a delete: Odoo wants "
                        "@api.ondelete(at_uninstall=False) on a _unlink_except_<reason> method, so uninstalling the "
                        "module still works"))
    return out



def check_portal_write(path, lines, added, moddir):
    if not path.endswith(".csv") or not moddir:
        return []
    from .verify_module import is_new_module
    if not is_new_module(moddir):
        return []                     # core's portal writes (subcontracting, forum, wishlist) come with their own rules
    try:                              # Odoo's own test modules (category Hidden/Tests) grant what their tests need
        if os.path.basename(moddir).startswith("test_") or \
                "Hidden/Tests" in open(os.path.join(moddir, "__manifest__.py"), encoding="utf-8").read():
            return []
    except OSError:
        pass
    import csv
    import io
    reader, rows, starts = csv.reader(io.StringIO("\n".join(lines))), [], []
    last = 0
    for r in reader:                                  # the file line each row starts on (a domain may span lines)
        rows.append(r)
        starts.append(last + 1)
        last = reader.line_num
    if not rows:
        return []
    head, out = rows[0], []
    gcol = next((c for c in ("group_id/id", "group_id:id") if c in head), None)
    if not gcol:
        return []
    from .verify_grants import _wizards
    wizards = _wizards(moddir, {})
    for i, r in zip(starts[1:], rows[1:]):
        r = dict(zip(head, r))
        if i not in added or not re.search(r"(^|\.)group_portal$", (r.get(gcol) or "").strip()):
            continue
        # 20's operation spells write "u" (crud); 17 to 19 have perm_* columns
        ops = (r.get("operation") or "").replace("u", "w") or "".join(
            c for c, k in (("c", "perm_create"), ("w", "perm_write"), ("d", "perm_unlink")) if (r.get(k) or "").strip() == "1")
        bad = "".join(c for c in "cwd" if c in ops)
        model = r.get("model_id") or r.get("model_id:id") or "?"
        # the Odoo way: a record rule keeps the portal user to their own records (partner_id = user.partner_id): an RPC
        # call then reaches only those, as on core's portal models
        # a wizard's records are its creator's only (TransientModel): the portal user reaches no one else's
        scope = _portal_scope(moddir, model, (r.get("domain") or "").strip(), bad) if bad else None
        if bad and (scope == "flag" or _transient(moddir, model, wizards)):
            continue
        # own records that link to nothing of anyone else (a passkey), or only to records the portal may read anyway (a
        # product, a forum post); a core model the module did not define has its own business checks (subcontracting)
        links = _risky_links(moddir, model)
        if bad and scope == "own" and ((links is None and _odoo_own_guess(moddir))
                                       or (links is not None and not [c for c in links if not _portal_reads(moddir, c)])):
            continue
        if bad and scope == "own" and _links_checked(moddir, model, (r.get("domain") or "").strip()):
            continue
        if bad and scope == "own":
            out.append((i, "WARN", "portal-write", f"the portal group may {'/'.join({'c': 'create', 'w': 'write', 'd': 'delete'}[c] for c in bad)} "
                        f"{model} records limited to their own (the domain): Odoo's way, but a portal user can still call "
                        "it over RPC (/web/dataset/call_kw) with links to records that are not theirs (another customer's "
                        "serial on their own claim). Check those links in a constraint, or make the domain cover them"))
            continue
        if bad:
            out.append((i, "ERROR", "portal-write", f"the portal group gets {'/'.join({'c': 'create', 'w': 'write', 'd': 'delete'}[c] for c in bad)} "
                        f"on {model}: a portal user can call it over RPC (/web/dataset/call_kw) and skip every check of "
                        "your controller (e.g. a claim on another customer's serial). Give the portal read only and let "
                        "the controller create / write with sudo() after it checks what the customer owns"))
    return out



_COMPANY_ONLY = re.compile(r"^[\s\[\]()'\",|&!]*(?:\(\s*['\"]company_ids?['\"]\s*,[^)]*\)[\s\[\]()'\",|&!]*)*$")


class _Own:
    """A domain that decides per record (own partner, a computed access flag): not a company-only one."""
    @staticmethod
    def search(dom):
        dom = (dom or "").strip()
        return bool(dom) and dom not in ("[]", "[(1, '=', 1)]", "[(1,'=',1)]") and not _COMPANY_ONLY.match(dom)


_OWN = _Own()


def _transient(moddir, model, wizards):
    """The model is a TransientModel (a wizard) of this module or of a module beside it (auth_totp.wizard for
    auth_totp_portal)."""
    name = model if "model_" not in model else None
    if name is None:                                  # 17 to 19: model_x_y -> any wizard whose name maps to it
        xid = model.split(".")[-1].removeprefix("model_")
        return any(w.replace(".", "_") == xid for w in wizards)
    if name in wizards:
        return True
    import subprocess
    r = subprocess.run(["grep", "-rlE", "--include=*.py", rf"""_name\s*=\s*['"]{re.escape(name)}['"]""",
                        os.path.dirname(os.path.abspath(moddir))], capture_output=True, text=True)
    return any(re.search(rf"""class \w+\(\s*models\.TransientModel\s*\)\s*:(?:(?!\nclass )[\s\S])*?_name\s*=\s*['"]{re.escape(name)}['"]""",
                         open(f, encoding="utf-8", errors="ignore").read()) for f in r.stdout.split())


_FLAG = re.compile(r"""['"][\w.]*(?:access|permission)\w*['"]\s*,|,\s*['"]access['"]""")


_PERSONAL = {"res.users", "res.partner", "res.company", "res.currency", "res.country", "res.country.state", "res.lang",
             "uom.uom", "ir.attachment"}


def _odoo_own_guess(moddir):
    """Odoo's own module (a core addons root, tracked by its git): the checkout is two or three levels up."""
    from .odoo_verdicts import odoo_own
    up = os.path.dirname(os.path.dirname(os.path.abspath(moddir)))
    return odoo_own(moddir, up) or odoo_own(moddir, os.path.dirname(up))


def _portal_reads(moddir, comodel):
    """The portal (or everyone / the public) may read `comodel` per an access file of the checkout around moddir."""
    import subprocess
    root = os.path.dirname(os.path.abspath(moddir))
    r = subprocess.run(["grep", "-rhE", "--include=ir.access.csv", "--include=ir.model.access.csv",
                        rf"(,{re.escape(comodel)},|model_{re.escape(comodel.replace('.', '_'))},)", root, os.path.dirname(root)],
                       capture_output=True, text=True)
    return any(re.search(r"group_(portal|public|everyone)\b", ln) and (",r" in ln or ",1," in ln) for ln in r.stdout.splitlines())


def _links_checked(moddir, model, row_domain):
    """Every Many2one of `model` a portal user could point elsewhere is checked: an @api.constrains of the class names
    it (account_sepa_direct_debit sdd.mandate _validate_partner_bank_id: the IBAN must be the customer's), or the
    portal row's domain limits it (website_knowledge favorites: ('article_id.website_published', '=', True)). The
    class is looked up in this module, then in the modules next to it (a core model the module grants on)."""
    import glob as _glob
    name = model if "model_" not in model else None
    stem = model.split(".")[-1].removeprefix("model_")
    files = [p for p, _t in __import__("odoo_agent.verify_module", fromlist=["x"])._module_py_text(moddir, {})]
    files += _glob.glob(os.path.join(os.path.dirname(os.path.abspath(moddir)), "*", "models", "*.py"))
    for p in files:
        try:
            text = open(p, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        for cls in re.split(r"\n(?=class )", text):
            names = re.findall(r"^    _name\s*=\s*['\"]([\w.]+)['\"]", cls, re.M)
            if not names or not (names[0] == name or (name is None and names[0].replace(".", "_") == stem)):
                continue
            links = [f for f, c in re.findall(r"^    (\w+)\s*=\s*fields\.Many2one\(\s*(?:comodel_name\s*=\s*)?['\"]([\w.]+)['\"]",
                                               cls, re.M) if c not in _PERSONAL]
            checked = " ".join(re.findall(r"@api\.constrains\(([^)]*)\)", cls)) + " " + row_domain
            return bool(links) and all(re.search(rf"['\"]{f}(?:['\"]|\.)", checked) for f in links)
    return False


def _risky_links(moddir, model):
    """The Many2one comodels of `model` in this module's Python that a portal user could point at someone else's
    record of (not the user, partner, company or currency), [] when there are none, None when the module does not
    define the model (unknown: a core model)."""
    from .verify_module import _module_py_text
    name = model if "model_" not in model else None
    for _p, text in _module_py_text(moddir, {}):
        for cls in re.split(r"\n(?=class )", text):
            names = re.findall(r"^    _name\s*=\s*['\"]([\w.]+)['\"]", cls, re.M)
            if names and (names[0] == name or (name is None and names[0].replace(".", "_") == model.split(".")[-1].removeprefix("model_"))):
                return [c for c in re.findall(r"fields\.Many2one\(\s*(?:comodel_name\s*=\s*)?['\"]([\w.]+)['\"]", cls)
                        if c not in _PERSONAL]
    return None


def _portal_scope(moddir, model, row_domain, ops):
    """How the module limits the portal's `ops` on `model`, the Odoo way: "flag" when every operation is behind the
    model's own per-record access logic (user_has_write_access, res_access_write, user_permission, the 'access'
    operator), "own" when behind a domain on the user's own records (partner_id = user.partner_id: it limits whose
    record, not which records it links to), None when nothing but a company domain limits it. Domains: the row's own
    (20), the module's rows without a group (20) and its ir.rule records for the portal or for everyone (17 to 19)."""
    xid = model.split(".")[-1].removeprefix("model_") if "model_" in model else model.replace(".", "_")
    covers = [("cwd", row_domain)] if row_domain else []
    for root, _d, fs in os.walk(moddir):
        for f in fs:
            p = os.path.join(root, f)
            if f == "ir.access.csv":
                import csv
                import io
                for row in csv.DictReader(io.StringIO(open(p, encoding="utf-8", errors="ignore").read())):
                    if (row.get("model_id") or "").strip() == model and not (row.get("group_id/id") or "").strip():
                        covers.append(((row.get("operation") or "crud").replace("u", "w"), row.get("domain") or ""))
            elif f.endswith(".xml"):
                text = open(p, encoding="utf-8", errors="ignore").read()
                for m in re.finditer(r'<record\b[^>]*model="ir\.rule"[^>]*>(.*?)</record>', text, re.S) if "ir.rule" in text else ():
                    body = m.group(1)
                    if not re.search(rf"""ref=["'](?:\w+\.)?model_{re.escape(xid)}["']""", body):
                        continue
                    groups = re.search(r'name="groups"[^>]*eval="([^"]*)"', body)
                    if groups and "group_portal" not in groups.group(1):
                        continue
                    dom = re.search(r'name="domain_force"[^>]*>(.*?)</field>', body, re.S)
                    off = {c for c, k in (("w", "perm_write"), ("c", "perm_create"), ("d", "perm_unlink"))
                           if re.search(rf'name="{k}"[^>]*eval="(False|0)"', body)}
                    covers.append(("".join(set("cwd") - off), dom.group(1) if dom else ""))
    levels = []
    for op in ops:
        doms = [d for o, d in covers if op in o and _OWN.search(d)]
        levels.append("flag" if any(_FLAG.search(d) for d in doms) else "own" if doms else None)
    return None if None in levels or not levels else "own" if "own" in levels else "flag"


def _method_facts(moddir):
    """{method: (fields it refuses on while empty, fields it assigns)} for the module's Python."""
    out = {}
    for root, _d, files in os.walk(moddir or ""):
        if "/tests" in root:
            continue
        for f in files:
            if not f.endswith(".py"):
                continue
            try:
                tree = ast.parse(open(os.path.join(root, f), encoding="utf-8", errors="ignore").read())
            except SyntaxError:
                continue
            for fn in ast.walk(tree):
                if not isinstance(fn, ast.FunctionDef):
                    continue
                need, sets = set(), set()
                for n in ast.walk(fn):
                    # if not self.F: raise ...
                    if isinstance(n, ast.If) and isinstance(n.test, ast.UnaryOp) and isinstance(n.test.op, ast.Not) \
                            and isinstance(n.test.operand, ast.Attribute) and isinstance(n.test.operand.value, ast.Name) \
                            and n.test.operand.value.id in ("self", "rec", "claim", "record") \
                            and any(isinstance(b, ast.Raise) for b in n.body):
                        need.add(n.test.operand.attr)
                    if isinstance(n, ast.Assign):
                        for t in n.targets:
                            if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name):
                                sets.add(t.attr)
                    if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "write" and n.args \
                            and isinstance(n.args[0], ast.Dict):
                        sets |= {k.value for k in n.args[0].keys if isinstance(k, ast.Constant)}
                if need:
                    out[fn.name] = (need, sets)
    return out


def _user_sets(view_text, field, moddir):
    """The user can set `field` on this form: shown, not readonly in the view, not readonly=True in the model."""
    tags = re.findall(r'<field\b[^>]*\bname="%s"[^>]*>' % re.escape(field), view_text)
    if not any(not re.search(r'\breadonly="(1|True|true)"', t) for t in tags):
        return False
    for root, _d, files in os.walk(moddir or ""):
        for f in files:
            if f.endswith(".py") and "/tests" not in root:
                src = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                m = re.search(r"^\s+%s\s*=\s*fields\.\w+\((.*?)\n\s+\w+\s*=\s*fields\." % re.escape(field), src, re.S | re.M)
                if m and re.search(r"readonly\s*=\s*True", m.group(1)):
                    return False
    return True


def check_hidden_required(path, lines, added, moddir):
    if not path.endswith(".xml") or "invisible=" not in "\n".join(lines) or not moddir:
        return []
    text = "\n".join(lines)
    buttons = set(re.findall(r'<button\b[^>]*\bname="(\w+)"[^>]*\btype="object"', text)) | \
        set(re.findall(r'<button\b[^>]*\btype="object"[^>]*\bname="(\w+)"', text))
    if not buttons:
        return []
    facts, out = _method_facts(moddir), []
    for ln in sorted(added):
        line = lines[ln - 1] if ln <= len(lines) else ""
        m = re.search(r'<field\b[^>]*\bname="(\w+)"[^>]*\binvisible="([^"]+)"', line)
        if not m:
            continue
        fld, cond = m.group(1), m.group(2)
        bare = re.sub(r"'[^']*'|\"[^\"]*\"", "", cond)          # 'replace' is a value, not a field
        cond_fields = set(re.findall(r"\b([a-z_]\w*)\b", bare)) - {"and", "or", "not", "in", "True", "False", "None"}
        if len(cond_fields) != 1:
            continue          # ponytail: one-field conditions only (in "a and state != 'approved'" the field shows in time)
        for b in sorted(buttons):
            need, sets = facts.get(b, (set(), set()))
            # a deadlock only when the user cannot set the condition field on the form (e.g. resolution is picked
            # on the form first, so the field shows in time)
            locked = {g for g in cond_fields & sets if not _user_sets(text, g, moddir)}
            if fld in need and locked:
                out.append((ln, "WARN", "hidden-required", f"{b} refuses while {fld} is empty, but this form shows {fld} "
                            f"only when {cond} and {b} itself is what sets {', '.join(sorted(locked))}: the user "
                            f"can never fill {fld} first, so {b} always refuses from the form. Show {fld} before the "
                            "button needs it (or ask for it in a wizard the button opens)"))
                break
    return out



def check_access_noop(path, lines, added, moddir):
    if not path.endswith("ir.access.csv") or not moddir:
        return []
    from .verify_module import is_new_module
    if not is_new_module(moddir):
        return []
    import csv
    import io
    rows = list(csv.reader(io.StringIO("\n".join(lines))))
    if not rows or not {"group_id/id", "domain"} <= set(rows[0]):
        return []
    out = []
    for i, r in enumerate(rows[1:], 2):
        r = dict(zip(rows[0], r))
        if i in added and not (r.get("group_id/id") or "").strip() and not (r.get("domain") or "").strip():
            out.append((i, "ERROR", "access-noop", f"this row has no group and no domain: Odoo 20 reads a row without a "
                        "group as a RESTRICTION (odoo/addons/base/models/ir_access.py: kind), and an empty restriction "
                        f"does nothing, so nobody gets access to {r.get('model_id', '?')} from it. For every internal "
                        "user name base.group_user; for a limit on everyone, write the domain"))
    return out



def check_portal_create_nosudo(path, lines, added, moddir):
    if not path.endswith(".py") or "/controllers/" not in path or not moddir:
        return []
    from .verify_module import is_new_module
    if not is_new_module(moddir):
        return []
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    own = set()
    for root, _d, files in os.walk(moddir):
        for f in files:
            if f.endswith(".py") and "/tests" not in root:
                own |= set(re.findall(r"""^\s+_name\s*=\s*['"]([\w.]+)['"]""",
                                      open(os.path.join(root, f), encoding="utf-8", errors="ignore").read(), re.M))
    out = []
    for cls in [c for c in ast.walk(tree) if isinstance(c, ast.ClassDef)]:
        portal_cls = any("CustomerPortal" in (ast.get_source_segment(text, b) or "") for b in cls.bases)
        for fn in [f for f in cls.body if isinstance(f, ast.FunctionDef)]:
            deco = " ".join(ast.get_source_segment(text, d) or "" for d in fn.decorator_list)
            if "route(" not in deco or not (portal_cls or re.search(r"""['"]/my[/'"]""", deco)):
                continue
            for n in ast.walk(fn):
                if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "create"):
                    continue
                chain = ast.get_source_segment(text, n.func.value) or ""
                m = re.match(r"""request\.env\[\s*['"]([\w.]+)['"]\s*\]$""", chain)
                if m and m.group(1) in own and n.lineno in added:
                    out.append((n.lineno, "ERROR", "portal-create-nosudo", f"the customer page creates {m.group(1)} without "
                                "sudo(): a portal user has no create right on it (and must not get one: RPC would skip "
                                "your checks), and its create() reads what they cannot (ir.sequence, the manager's "
                                "contact), so every customer gets 403. Check what the customer owns here, then "
                                f"request.env['{m.group(1)}'].sudo().create(...)"))
    return out


def _own_done_step(tree, call, text):
    """The _action_done() call is the done step itself: inside the validation step of a document (_action_done,
    button_validate, button_mark_done, production _post_inventory, _action_scrap), or on moves the same function
    creates or confirms first (stock_quant.py _apply_inventory, mrp_unbuild.py action_unbuild in 20)."""
    fns = [f for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
           and f.lineno <= call.lineno <= (f.end_lineno or f.lineno)]
    if not fns:
        return False
    fn = max(fns, key=lambda f: f.lineno)
    if fn.name in ("_action_done", "button_validate", "button_mark_done", "_post_inventory", "_action_scrap"):
        return True
    before = "\n".join((ast.get_source_segment(text, fn) or "").split("\n")[:call.lineno - fn.lineno])
    return bool(re.search(r"\.create\(|\._action_confirm\(", before))
