"""General checks for mistakes that come in many spellings ('50k' stripped with re.sub, '50,000' read as 50 via
replace(',', '.')): these look for the shape of the mistake, not one spelling of it.

  number-parse   float() / int() of text that was cleaned with replace / re.sub / strip: thousands separators,
                 units (k, M) and decimal commas get lost
  agreed-date    an activity due 'today + N days' in code that handles an outside service's reply: the reply is
                 where the agreed date / time is
  working-days   a deadline counted with timedelta(days=...) from a setting or field about days, in a module whose
                 fields or settings speak of WORKING days
  loop-query     a search / search_count / write inside a loop over records, in a scheduled job or a helper it calls
  sudo-param     a controller that reads a record with sudo().browse(<id from the URL / form>) and no ownership or
                 token check
  all-history    a scheduled job that searches a growing core table (invoices, orders, moves) with no date bound
  enterprise-depends  the card says `depends: community` and the manifest depends on a module of the enterprise
                 folder
  portal-report-name  a portal route that serves a report of the module's own model with _show_report, and the model
                 has no _get_report_base_filename: the PDF download crashes (500)
"""
import ast
import os
import re

GROWING = ("account.move", "account.move.line", "sale.order", "sale.order.line", "purchase.order", "stock.move",
           "stock.picking", "crm.lead", "account.payment", "account.partial.reconcile", "mail.message")


def _src(text, node):
    return ast.get_source_segment(text, node) or ""


def _cron_methods(moddir, vfs):
    """Method names the module's scheduled jobs call (model.method() in an ir.cron record)."""
    names = set()
    for root, _d, fs in os.walk(moddir):
        for f in fs:
            if f.endswith(".xml"):
                p = os.path.join(root, f)
                text = "\n".join(vfs[p]) if p in vfs else open(p, encoding="utf-8", errors="ignore").read()
                for rec in re.findall(r'<record\b[^>]*model="ir\.cron"[^>]*>.*?</record>', text, re.S):
                    names |= set(re.findall(r"\bmodel\.(\w+)\(", rec))
    return names


def check_generic(ix, path, lines, added, moddir, vfs):
    if "/tests/" in path or not path.endswith(".py"):
        return []
    if os.path.basename(path) == "__manifest__.py":
        return community_depends(ix, path, lines)
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out = []
    funcs = {f.name: f for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
    jobs = _cron_methods(moddir, vfs)
    # a job and the helpers it calls (one level): that is where a loop runs over every record
    # (not an ORM override: `records.write(...)` in the job also reaches write() from every form and import, and
    # the job writes its own subset: l10n_hk_hr_payroll l10n_hk_rental.py)
    job_like = set(jobs) | {c for j in jobs if j in funcs for c in re.findall(r"\.(\w+)\(", _src(text, funcs[j]))
                            if c in funcs and c not in ("write", "create", "unlink", "copy")}
    module_text = text + "".join(open(os.path.join(r, f), encoding="utf-8", errors="ignore").read()
                                 for r, _d, fs in os.walk(moddir) for f in fs if f.endswith((".py", ".xml")))
    working = re.search(r"(?i)working[ _]days?", module_text)
    for name, fn in funcs.items():
        body = _src(text, fn)
        start = fn.lineno
        if not any(ln in added for ln in range(start, (fn.end_lineno or start) + 1)):
            continue
        at = lambda m: start + body.count("\n", 0, m.start())          # noqa: E731
        # replace(',', '.') reads a thousands comma as a decimal point; re.sub of every non-digit drops units; a body
        # that handles units itself (k / thousand / million) is fine
        units = re.search(r"(?i)['\"\\(|]\s*k\b|thousand|million|lakh", body)
        for ln in ([] if units else _lossy_parses(fn, text)):
            out.append((ln, "WARN", "number-parse", "a number read from text after replace / strip / re.sub: "
                        "'50,000' becomes 50 (comma read as decimal point), '50k' becomes 50, '1.234,5' breaks. Parse "
                        "thousands separators and units (k, M, thousand) explicitly, or have the source return a number"))
            break
        if re.search(r"date_deadline\s*=\s*[^,\n]*(today|now)\(\)?\s*\+?\s*(timedelta|relativedelta)?", body) \
                and re.search(r"\b(response|reply|result|answer|analysis)\s*(\.json\(\)|\[|\.get\()|\.json\(\)|\bchoices\b|"
                              r"def \w+\(self,\s*(response|reply|result|answer|analysis)\b", body) \
                and not name.startswith("_cron"):   # a cron reminder's 'response_deadline' is not a reply
            m = re.search(r"date_deadline\s*=", body)
            out.append((at(m), "WARN", "agreed-date", "the activity is due today + N days, but this code handles a "
                        "reply (outside service / AI): a time agreed with the customer belongs there. Read the agreed "
                        "date / time from the reply (typed) and use it as date_deadline / the meeting start, in the "
                        "user's timezone"))
        # only a deadline: a delay ADDED to a start date and kept as a due / limit date. Calendar periods are fine:
        # a reminder window or month start (timesheet_grid res_company.py `today - timedelta(days=delay + 1)`), a
        # week start (`- timedelta(days=d.weekday())`), day iteration, a search horizon (website_sale delivery_carrier)
        calendar_days = re.search(r"\b\w*(deadline|due|limit|expir|until|remind|follow|next_\w*date)\w*['\"\]]*\s*[:=]"
                                  r"(?!=)[^\n]*\+\s*timedelta\(\s*days\s*=\s*[\w.]*(day|delay|days|deadline)\w*",
                                  body, re.I) or (
            ".weekday()" not in body              # counting weekdays itself (l10n_be allocating paid time off)
            and re.search(r"86400|\)\.days\b|\.days\s*(>=|>|<)", body) and re.search(r"(>=|>|<=|<)\s*[\w.]*_days\b", body))
        if working and calendar_days and not re.search(r"plan_days|resource_calendar|_get_work_days|work_days|plan_hours", body):
            m = calendar_days
            out.append((at(m), "WARN", "working-days", "a deadline counted in CALENDAR days (timedelta(days=...)) in a "
                        "module that speaks of WORKING days: over a weekend it fires 2 days early. Count with the "
                        "company's calendar: company.resource_calendar_id.plan_days(n, start)"))
        if name in job_like:
            for loop in (n for n in ast.walk(fn) if isinstance(n, ast.For)):
                if not _per_record_loop(loop, fn):
                    continue
                for call in ast.walk(loop):
                    if isinstance(call, ast.Call) and getattr(call.func, "attr", "") in ("search", "search_count", "read_group",
                                                                                          "_read_group") \
                            and call.lineno > loop.lineno and _orm_query_per_item(call, fn):
                        out.append((call.lineno, "WARN", "loop-query", f"{name} runs for every record (a scheduled job "
                                    "or its helper) and queries once per record inside the loop: search once before "
                                    "the loop (domain with 'in') and group the result"))
                        break
        if name in jobs:
            for m in re.finditer(r"env\[['\"]([\w.]+)['\"]\]\.(?:sudo\(\)\.)?search\((\[[^\]]*\]|\w+)?", body):
                if m.group(1) in GROWING and not re.search(r"date|limit|create_date|write_date|last_", _domain_text(body, m)) \
                        and not PENDING.search(_domain_text(body, m)) \
                        and "limit=" not in body[m.end():m.end() + 120]:
                    out.append((at(m), "WARN", "all-history", f"the scheduled job {name} reads every {m.group(1)} ever "
                                "made on each run: it gets slower every month. Bound it (records since the last run / "
                                "the period being closed) and keep the last run date"))
                    break
        if "@http.route" in _src(text, fn) or any("route" in _src(text, d) for d in fn.decorator_list):
            args = {a.arg for a in fn.args.args[1:]} | ({fn.args.kwarg.arg} if fn.args.kwarg else set())
            from .own_module import own_models
            own = own_models(moddir, vfs)
            for m in re.finditer(r"env\[['\"]([\w.]+)['\"]\]\.sudo\(\)\.browse\(\s*(?:int\()?\s*(\w+)", body):
                # the module's own records only (core browses public data such as a delivery method this way)
                if m.group(1) in own and (m.group(2) in args or m.group(2) in ("kw", "kwargs", "post")):
                    if not re.search(r"_document_check_access|access_token|check_access|has_access|partner_id\s*[!=]=|"
                                     r"commercial_partner_id|\bnot in [\w.()]+\.ids|\bin [\w.()]+\.ids|_check_\w+\(|"
                                     r"request\.session|assert |"
                                     # core 20 enterprise shapes: frontdesk _verify_token(record, token), a consteq() of a
                                     # secret (marketing_automation webhook, knowledge invite), the owner compared with
                                     # the user (voip upload_recording), membership in a relation (appointment avatars)
                                     r"_verify_\w+\(|consteq\(|\benv\.user\s*[!=]=|[!=]=\s*(request\.)?env\.user\b|"
                                     r"\bin [\w.()]+_ids\b|"
                                     # the owner link compared after the browse (hr_attendance 20 `attendance.employee_id
                                     # != employee`, ai `..channel_id.id != channel_id`), the website visibility domain
                                     # (website_event_track filtered_domain(_get_event_tracks_domain(..)))
                                     r"\.\w+_id(?:\.id)?\s*!=\s*[\w.]+|filtered_domain\(", body) \
                            and not ("token" in args and re.search(r"[(,%]\s*token\b", "\n".join(  # passed on, not just received
                                text.split("\n")[fn.body[0].lineno - 1:fn.end_lineno]))) \
                            and not os.path.basename(moddir.rstrip("/")).startswith("test_") \
                            and not _public_by_design(ix, fn, text, body, m, moddir, path, funcs):
                        out.append((at(m), "ERROR", "sudo-param", f"{name} reads a record with sudo().browse() of an id "
                                    "taken from the URL / form, with no ownership or token check: anyone can open any "
                                    "record by changing the number. Use self._document_check_access(model, id, "
                                    "access_token) (portal) or check the owner before sudo()"))
                    break
            m = re.search(r"_document_check_access\(\s*['\"]([\w.]+)['\"]", body)
            # once per model: one missing method, however many routes serve its report
            if "_show_report(" in body and m and m.group(1) in own \
                    and "def _get_report_base_filename" not in module_text \
                    and not any(f[2] == "portal-report-name" and f" the {m.group(1)} report " in f[3] for f in out):
                out.append((at(m), "ERROR", "portal-report-name", f"{name} serves the {m.group(1)} report with "
                            "_show_report, which names the file with record._get_report_base_filename(): "
                            f"{m.group(1)} has none, so the PDF download fails with a 500 (AttributeError). Add "
                            "def _get_report_base_filename(self) to the model"))
    return out


def community_depends(ix, path, lines):
    """`depends: community` in the project card: a manifest that depends on a module of the enterprise folder."""
    from . import detect, project
    card = project.find_card(os.path.dirname(os.path.dirname(os.path.abspath(path))))
    if not card or card[0].get("depends", "").strip().lower() not in ("community", "community only"):
        return []
    src = getattr(ix, "src", None) or project.find_source(path)
    ent = detect.enterprise_dir(src) if src else ""
    names = set(detect.modules_in(os.path.join(src, ent))) if ent else set()
    text = "\n".join(lines)
    try:
        deps = ast.literal_eval(text).get("depends", [])
    except (ValueError, SyntaxError, AttributeError):
        return []
    out = []
    for d in deps:
        if d in names:
            n = next((i for i, ln in enumerate(lines, 1) if re.search(r"['\"]" + re.escape(d) + r"['\"]", ln)), 1)
            out.append((n, "ERROR", "enterprise-depends", f"'{d}' is an enterprise module, and this project's modules are "
                        "community only (card `depends: community`): the module would not install without enterprise. "
                        "Depend on its community base, or change the project setting in odoo-agent panel"))
    return out


# ── loop-query: only a query per RECORD of a growing table is the N+1 ──
# a handful of configuration rows (companies, websites, journals, proxy users, rules, recurrences, models): one query
# each is the design (planning planning_recurrency.py `for company in companies`, l10n_it_edi `for proxy_user in`,
# data_recycle `for recycle_model in self`, account_reports snapshot `for report in reports_to_snapshot`); split_every / chunk loops are the batching itself
SMALL_SET = re.compile(r"^(\w+_)?(compan(y|ies)|websites?|journals?|warehouses?|proxy_users?|servers?|providers?|"
                       r"currenc(y|ies)|countr(y|ies)|langs?|rules?|automations?|challenges?|recurrenc(y|ies)|models?|"
                       r"reports?|batch(es)?|chunks?|"
                       # records people make one by one: a campaign, a tax return per period, a report export
                       # (mass_mailing _action_send_statistics, account_reports _send_submission_reminder)
                       r"mailings?|returns?|exports?)$")


def _payload(node, fn, depth=0):
    """node is data that is not a recordset: an outside service's JSON (data['items'], result.get('x', []), .items()),
    a literal list, a range / zip / groupby (l10n_ke_edi_oscu `for purchase in data['saleList']`, website_crm_iap_reveal
    `for res in result.get('reveal_data', [])`, ai_embedding `for res_model, res_ids in ids_per_model.items()`)."""
    if depth > 3:
        return False
    if isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.Dict, ast.ListComp, ast.SetComp, ast.DictComp,
                         ast.GeneratorExp, ast.Constant, ast.JoinedStr)):
        return True
    if isinstance(node, ast.Subscript):
        return isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str)
    if isinstance(node, ast.Call):
        f = node.func
        if isinstance(f, ast.Name):
            if f.id in ("range", "zip", "groupby", "dict", "split_every"):
                return True
            if f.id in ("list", "sorted", "reversed", "enumerate", "set", "tuple") and node.args:
                return _payload(node.args[0], fn, depth + 1)
        if isinstance(f, ast.Attribute):
            if f.attr in ("items", "values", "keys", "get", "json", "split", "splitlines", "getlist", "loads"):
                return True
        return False
    if isinstance(node, ast.Name):
        for n in ast.walk(fn):                     # where the name comes from: an assignment or an outer loop target
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == node.id for t in n.targets) \
                    and _payload(n.value, fn, depth + 1):
                return True
            if isinstance(n, ast.For) and node.id in {x.id for x in ast.walk(n.target) if isinstance(x, ast.Name)} \
                    and (isinstance(n.target, ast.Tuple) or _payload(n.iter, fn, depth + 1)):
                return True
    return False


def _per_record_loop(loop, fn):
    """loop runs once per record of a table that grows (not over payload data, pairs or a small configuration set)."""
    if isinstance(loop.target, ast.Tuple) and not (isinstance(loop.iter, ast.Call)
                                                   and getattr(loop.iter.func, "id", "") == "enumerate"):
        return False                               # key / value pairs: grouped ids, one query per group
    target = loop.target.elts[-1] if isinstance(loop.target, ast.Tuple) else loop.target
    if isinstance(target, ast.Name) and SMALL_SET.match(target.id):
        return False
    return not _payload(loop.iter, fn)


def _orm_query_per_item(call, fn):
    """call is an ORM query that could be merged across the loop's items."""
    recv = call.func.value
    if isinstance(recv, ast.Name) and recv.id in ("re", "regex"):       # re.search() is no query
        return False
    if call.args and isinstance(call.args[0], ast.Constant):            # imap_server.search(None, '(UNSEEN)')
        return False
    rtext = ast.unparse(recv)
    # a different user each turn (timesheet_grid res_company.py `.with_user(user).search(...)`): cannot be merged
    if "with_user(" in rtext:
        return False
    # a paged cursor (limit= and ('id', '>', last_id)): the batching is already there (a cron working through a
    # table page by page)
    if any(k.arg == "limit" for k in call.keywords) and re.search(r"\(\s*['\"]id['\"]\s*,\s*['\"]>=?['\"]",
                                                                ast.unparse(call)):
        return False
    # a different model each turn (base_automation `self.env[automation.model_name].search(domain)`, data_recycle
    # `model = self.env[recycle_model.res_model_name]`): one query per model is the minimum
    def per_model(e):
        return any(isinstance(s, ast.Subscript) and isinstance(s.value, ast.Attribute) and s.value.attr == "env"
                   and not isinstance(s.slice, ast.Constant) for s in ast.walk(e))
    if per_model(recv) or isinstance(recv, ast.Name) and any(
            isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == recv.id for t in n.targets)
            and per_model(n.value) for n in ast.walk(fn)):
        return False
    return True


# ── number-parse: text cleaned INSIDE float() / int(), in a format the code does not control ──
# the file writes the decimal comma itself (l10n_it_xml_export tax_report.py f"{total:.2f}".replace('.', ','), SQL
# REPLACE / to_char): it reads back its own format
OWN_COMMA = re.compile(r"""\.replace\(\s*['"]\.['"]\s*,\s*['"],['"]|REPLACE\([^)]*'\.'\s*,\s*','|to_char\(""")


def _lossy_parses(fn, text):
    """lines of fn where float() / int() reads text cleaned with replace(',', '.') or a re.sub that drops letters."""
    if OWN_COMMA.search(text):
        return []
    out = []
    for call in ast.walk(fn):
        if not (isinstance(call, ast.Call) and getattr(call.func, "id", "") in ("float", "int") and call.args):
            continue
        for c in ast.walk(call.args[0]):         # the cleaning happens on the text float() reads, not on its result:
            if not isinstance(c, ast.Call) or not isinstance(c.func, ast.Attribute):    # format(int(x), ',d').replace
                continue
            a = [x.value if isinstance(x, ast.Constant) else None for x in c.args]
            if c.func.attr == "replace" and a[:2] == [",", "."] and not _machine_field(c.func.value):
                out.append(call.lineno)
                break
            # re.sub that drops letters ('50k' -> 50); whitespace or an anchored prefix (a country code before a
            # VAT number: account partner.py re.sub(r'^\D{2}', '', vat); a TOTP code: auth_totp re.sub(r'\s', '', t))
            # loses no unit
            if c.func.attr == "sub" and getattr(c.func.value, "id", "") == "re" and isinstance(a[0] if a else None, str) \
                    and re.search(r"\\D|\[\^|\\W|\[a-zA-Z", a[0]) and not a[0].startswith("^"):
                out.append(call.lineno)
                break
    return sorted(set(out))


INPUT_ROOTS = {"kw", "kwargs", "post", "params", "request", "answer", "response", "reply", "message", "body", "text"}


def _machine_field(node):
    """node is one field of a parsed fixed format, not free text: a cell of a parsed row / record (FEC import
    record.get(key), l10n_fr_fec export listrow[11]), an XML node's text (currency_rate_live rate_el.text). Such
    formats carry a decimal comma and no thousands separator; a field of the request / an answer stays free text."""
    while isinstance(node, ast.BoolOp):          # (vals['weight'] or '0.0')
        node = node.values[0]
    if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "str" and node.args:
        node = node.args[0]
    field = isinstance(node, ast.Subscript) or isinstance(node, ast.Attribute) and node.attr in ("text", "attrib") \
        or isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "get"
    root = node
    while isinstance(root, (ast.Subscript, ast.Attribute, ast.Call)):
        root = root.value if not isinstance(root, ast.Call) else root.func
    return field and not (isinstance(root, ast.Name) and root.id in INPUT_ROOTS)


# ── all-history: a domain bound by a pending state reads only the records still waiting ──
# l10n_pl_edi `('l10n_pl_edi_status', '=', 'sent')`, l10n_tr_nilvera `('l10n_tr_nilvera_send_status', 'in', [...])`,
# a record leaves the set once the job handled it. NOT a `*_sent = False` flag: every OLD record still has it False
# (18 website_sale abandoned carts: switching the option on mailed every cart ever made)
PENDING = re.compile(r"""['"]\w*(state|status)['"]\s*,\s*['"](=|in)['"]""")


def _domain_text(body, m):
    """the search's domain: the literal, or every line building the variable passed (domain = [...]; domain += ...)."""
    d = m.group(2) or ""
    if not re.fullmatch(r"\w+", d):
        return d
    head = body[:m.start()]
    at = max((x.start() for x in re.finditer(rf"^\s*{re.escape(d)}\s*=", head, re.M)), default=-1)
    return head[at:] if at >= 0 else ""


# ── sudo-param: routes that are public by design ──
CONTACT = {"name", "email", "work_email", "phone", "work_phone", "mobile", "mobile_phone"}


def _public_by_design(ix, fn, text, body, m, moddir, path, funcs):
    """A sudo().browse(<URL id>) that shows nothing private: only a picture of the record (frontdesk main.py
    frontdesk_background_image / get_frontdesk_drinks: the kiosk's background and drink images), a record public
    users may read anyway (im_livechat 18: im_livechat.channel has a base.group_public read row), a record whose URL
    the module itself publishes with the bare id (im_livechat 19+: web_page '%s/im_livechat/support/%i' and the
    <script src=".../im_livechat/loader/{{channel_id}}"> embed), or a page that only shows a business contact
    (hr_contract_salary salary_package_thank_you: the HR responsible's name, work email and phone)."""
    var = re.search(rf"(\w+)\s*=\s*[^\n=]*{re.escape(m.group(0))}", body)
    # only pictures: every use of the record is an image field or ir.binary's image stream of it
    if var:
        v = var.group(1)
        rest = re.sub(rf"\b_get_image_stream_from\(\s*{v}\b|\b{v}\.\w*image\w*\b|\bnot {v}\b", "", body[var.end():])
        if "_get_image_stream_from(" in body and not re.search(rf"\b{v}\b", rest):
            return True
    if ix is not None:
        from .verify_access import PUBLIC, _access, _can
        try:
            if _can(_access(ix, moddir), m.group(1), {PUBLIC}, "r"):
                return True
        except Exception:  # noqa: BLE001  (no index / security files)
            pass
    route = re.search(r"route\(\s*\[?\s*['\"](/[^'\"<]+/)<", "".join(_src(text, d) for d in fn.decorator_list))
    if route and route.group(1).count("/") >= 3:
        pre = re.escape(route.group(1))
        for r, _d, fs in os.walk(moddir):
            for f in fs:
                if f.endswith((".py", ".xml")) and os.path.join(r, f) != path:
                    for ln in open(os.path.join(r, f), encoding="utf-8", errors="ignore"):
                        if re.search(rf"\bsrc=[^>]*{pre}\{{\{{", ln) or re.search(rf"{pre}%[sid].*\.id\b", ln):
                            return True
    # only a business contact: every request.render() of the route (and of the self._helper() it hands over to)
    # shows names / emails / phones only, and the route returns nothing else
    helpers = [funcs[c] for c in re.findall(r"\bself\.(_\w+)\(", body) if c in funcs]
    renders = [r for f in [fn] + helpers for r in ast.walk(f) if isinstance(r, ast.Call)
               and _src(text, r.func).endswith("request.render") and len(r.args) > 1]
    rets = [r.value for r in ast.walk(fn) if isinstance(r, ast.Return)]
    if renders and all(isinstance(r.args[1], ast.Dict) and r.args[1].values and all(
            _contact(v) for v in r.args[1].values) for r in renders) and all(isinstance(r, ast.Name) for r in rets):
        return True
    return False


def _contact(node):
    """name / email / phone of a linked record, or several joined with `or`."""
    if isinstance(node, ast.BoolOp):
        return all(_contact(v) for v in node.values)
    return isinstance(node, ast.Attribute) and node.attr in CONTACT

