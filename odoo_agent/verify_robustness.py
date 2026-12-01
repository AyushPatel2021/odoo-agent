"""Robustness and security checks: code that works in a demo and fails under real data, users or companies. New
modules only: core does some of these on purpose, and every check stays quiet on core.

  line-search        a loop over invoice / order lines calls a method of the module that (one or two calls deeper)
                     runs a search: one query per line, every close / job (_get_rate per invoice line)
  calendar-naive     a naive datetime into resource.calendar _work_intervals_batch (and the attendance / leave
                     interval methods), which assert timezone-aware bounds; and plan_days / plan_hours results read
                     without a check (False when no working time is found). plan_days itself takes naive as UTC
  job-calls-uncommitted  a scheduled job places outside calls in a loop and commits only at the end: a webhook can
                     answer before its record exists, and one failure undoes every call record
  write-then-raise   a write / assignment followed by raise in the same block: the raise rolls the write back, so
                     the 'failed' state or the note is never saved
  staff-delete       the module has a user and a manager group and the USER group may delete a main document
                     (core: salespeople cru, managers crud on sale.order / crm.lead)
  personal-figures   a model holding a salesperson's own figures (a res.users field + amounts / rates) that every
                     salesperson reads, with no rule on the owner (everyone reads everyone's personal rate)
  child-no-company   lines of a document that has company_id, without a company of their own: no company rule can
                     keep them apart (one company's statement lines in the other's report)
  group-direct       users of a group found through the DIRECT links (group_ids / user_ids): implied members missed
  precision-name     digits='<name>' that no decimal.precision record of this Odoo has (silently 2 digits)
  cascade-restrict   own model A cascades from a core record, own model B restricts A: deleting the core record fails
  markup-translated  _('...<br/>...') posted as HTML: a plain str, escaped, the tags show as text
  sequence-company   an ir.sequence pinned to one company (ref=base.main_company): other companies get no number
  blank-reason       a required reason on a wizard, never stripped: a reason of only spaces is accepted
  constrains-usererror  @api.constrains raising UserError instead of ValidationError
  compute-creates    a _compute_ method that creates records
  dial-blacklist     a button / job whose path reaches a call with no blacklist / opt-out check on the way
  menu-action-children  a menu below the app root with an action AND child menus: the action is unreachable
  job-raise          a scheduled job loop whose body / called method raises with no try: one record stops them all
  stored-today       a stored compute that reads today's date: stale from the next day
  access-branch      an access domain that branches on user.has_group with if / else: one row per group instead
  group-implies-app  a module role (not an accounting one) that implies account.* groups: staff get accounting rights
  settings-on-company  settings on the company form and no res.config.settings
  falsy-id-in        ids collected from a many2one with no set check, then `x.m2o.id in ids`: empty ones all pass
  measure-unstored   a pivot / graph measure on a computed field that is not stored: the view errors
  menu-root-groups   menus under a core root (Invoicing) that the roles the module gives read rights cannot open
  payment-read-nosudo  a compute follows payments / reconciliation without sudo while salespeople read the module
  secret-clear       a token / key / secret / password field shown without password="True", or stored without
                     groups= (every user reads it)
"""
import ast
import glob
import os
import re

SECRET = re.compile(r"(^|_)(token|secret|api_key|apikey|password|passwd|auth_token|private_key)($|_)", re.I)


def _new(moddir):
    from .verify_module import is_new_module
    return bool(moddir) and is_new_module(moddir)


def _py_files(moddir):
    for root, _d, files in os.walk(moddir or ""):
        if "/tests" in root or "/migrations" in root:
            continue
        for f in files:
            if f.endswith(".py"):
                yield os.path.join(root, f)


def _parse(path):
    try:
        return ast.parse(open(path, encoding="utf-8", errors="ignore").read())
    except (SyntaxError, OSError):
        return None


def _call_names(fn):
    return {n.func.attr for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}


def _module_funcs(moddir):
    """{method name: (runs a search itself, names of the methods it calls, most positional args, models defining it)}
    over the module's Python."""
    from .verify_module import _class_models
    out = {}
    for p in _py_files(moddir):
        tree = _parse(p)
        # module-level helpers (tools/*.py) too: their "model" is None
        top = [(n, None) for n in tree.body if isinstance(n, ast.FunctionDef)] if tree else []
        for cls, model in (list(_class_models(tree)) + top) if tree else ():
            for fn in (n for n in ast.walk(cls) if isinstance(n, ast.FunctionDef)):
                calls = _call_names(fn)
                searches = bool(calls & {"search", "search_count", "search_read", "_read_group"})
                old = out.get(fn.name, (False, set(), 0, set()))
                # how many positional arguments a definition of this name takes (self not counted; *args: any)
                takes = 99 if fn.args.vararg else len(fn.args.posonlyargs + fn.args.args) - 1
                out[fn.name] = (old[0] or searches, old[1] | calls, max(old[2], takes), old[3] | {model})
    return out


def _searching(name, funcs, depth=0, seen=None):
    seen = seen or set()
    if name in seen or name not in funcs or depth > 2:
        return False
    seen.add(name)
    own, calls, _takes, _models = funcs[name]
    return own or any(_searching(c, funcs, depth + 1, seen) for c in calls if c in funcs)


ORM_METHODS = {"write", "create", "unlink", "copy", "read", "action_archive", "action_unarchive", "toggle_active"}
LINE_ITER = re.compile(r"(_line_ids|line_ids|order_line|invoice_line_ids|move_line|lines)\b|\blines?\b")


def _job_closure(moddir, funcs):
    """Scheduled jobs (a name with cron, or an ir.cron's model.<method>()) and the module methods they call, 2 deep."""
    jobs = {n for n in funcs if "cron" in n} | (_cron_methods(moddir) & set(funcs))
    for _ in range(2):
        jobs |= {c for j in list(jobs) for c in funcs.get(j, (0, set()))[1] if c in funcs}
    return jobs


def _from_search(loop, fn, text):
    """The loop walks a search() result: the call itself, or a local assigned from one in the same method."""
    it = loop.iter
    if isinstance(it, ast.Call) and isinstance(it.func, ast.Attribute) and it.func.attr in ("search", "search_fetch"):
        return True
    return isinstance(it, ast.Name) and fn is not None and bool(re.search(
        rf"\b{re.escape(it.id)}\s*=\s*[^\n]*\.search(?:_fetch)?\(", ast.get_source_segment(text, fn) or ""))


def check_line_search(path, lines, added, moddir, tree, text):
    out, funcs, jobs = [], None, None
    owner = {}
    for fn in (f for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))):
        for x in ast.walk(fn):
            owner[id(x)] = fn                         # the innermost def wins (walked after its parent)
    for loop in (n for n in ast.walk(tree) if isinstance(n, ast.For) and isinstance(n.target, ast.Name)):
        var = n_var = loop.target.id
        if not (LINE_ITER.search(ast.get_source_segment(text, loop.iter) or "") or n_var.endswith("line")):
            continue
        # one document's own lines in a user action (account_accountant bank widget, partner_commission rules per
        # order line, sale_renting wizard lines): bounded by that document, a per-line lookup with line values is
        # the design. Only a scheduled job (or what it calls) or a loop over a search() result grows with history
        fn = owner.get(id(loop))
        funcs = _module_funcs(moddir) if funcs is None else funcs
        jobs = _job_closure(moddir, funcs) if jobs is None else jobs
        searched = _from_search(loop, fn, text)
        if not searched and not (fn is not None and fn.name in jobs):
            continue
        for c in ast.walk(loop):
            if not (isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.lineno in added):
                continue
            uses = (isinstance(c.func.value, ast.Name) and c.func.value.id == var) or any(
                isinstance(a, ast.Name) and a.id == var or isinstance(a, ast.Attribute) and isinstance(a.value, ast.Name)
                and a.value.id == var for a in list(c.args) + [k.value for k in c.keywords])
            if not uses or c.func.attr in ("search", "search_count", "search_read", "filtered", "mapped"):
                continue
            # line.write(vals) with per-line values cannot be batched (sale_stock_renting rental_processing.py): an
            # ORM call counts only over a search() result, where the model's own override is known (below)
            if c.func.attr in ORM_METHODS and not searched:
                continue
            if c.func.attr in funcs and len(c.args) > funcs[c.func.attr][2]:
                continue        # more arguments than any of the module's defs take: another model's method of that
                #                 name (uom._compute_quantity(qty, uom) is not stock's compute method _compute_quantity)
            # line.write() over `lines = self.env['demand.forecast.line'].search(...)`: only that model's write counts
            # (the module's write override was another model's)
            src = re.search(rf"\b{re.escape(ast.unparse(loop.iter))}\s*=\s*self\.env\[['\"]([\w.]+)['\"]\]", text) \
                if isinstance(loop.iter, ast.Name) else None
            if src and c.func.attr in ORM_METHODS and src.group(1) not in funcs.get(c.func.attr, (0, 0, 0, set()))[3]:
                continue
            if _searching(c.func.attr, funcs):
                out.append((c.lineno, "WARN", "line-search", f"{c.func.attr}() runs a search (itself or a method it "
                            f"calls) and is called once per {var} here: one query per line on every close / job, and "
                            "the cost grows with the history. Read what it needs "
                            "once before the loop (one search with 'in', or _read_group) and look it up in a dict"))
                break
    return out


CAL = re.compile(r"\.(plan_days|plan_hours|_work_intervals_batch|_attendance_intervals_batch|_leave_intervals_batch)\(")
# plan_days / plan_hours read a naive datetime as UTC (make_aware / localized, 17 to 20: "naive means UTC"); the
# interval methods assert an aware one (assert start_dt.tzinfo and end_dt.tzinfo): only those break on a naive value
AWARE_ONLY = {"_work_intervals_batch", "_attendance_intervals_batch", "_leave_intervals_batch"}
# a stored Datetime field (create_date, date_claimed, deadline) or now(): naive in Odoo
NAIVE = re.compile(r"Datetime\.now\(\)|datetime\.now\(\)|datetime\.combine\(|\.\w*(date|_at\b|_on\b|deadline)\w*")
# timezone_datetime() (resource/models/utils.py) returns an aware value (l10n_be_hr_payroll_acerta weekends)
AWARE = re.compile(r"tz|astimezone|localize|tzinfo|UTC|utc|timezone_datetime")


def check_calendar_naive(path, lines, added, tree, text):
    out = []
    # a variable argument (plan_days(days, start)) is followed back to its assignment in the same function
    assigned = {}
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
        for st in ast.walk(fn):
            if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
                assigned[(fn.lineno, st.targets[0].id)] = ast.get_source_segment(text, st.value) or ""
    owner = {}
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
        for n in ast.walk(fn):
            owner.setdefault(id(n), fn.lineno)
    # a parameter of a helper (_add_working_days(self, start, days)) is followed back to what its callers in this
    # file pass (e.g. claim.last_touch_date)
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
        params = [a.arg for a in fn.args.args[1:]]
        for c in (n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == fn.name):
            for i, a in enumerate(c.args[:len(params)]):
                src = ast.get_source_segment(text, a) or ""
                if NAIVE.search(src) and not AWARE.search(src):
                    assigned.setdefault((fn.lineno, params[i]), src)
    for c in (n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)):
        if c.lineno not in added or not CAL.search("." + c.func.attr + "("):
            continue
        args = [(assigned.get((owner.get(id(c)), a.id), a.id) if isinstance(a, ast.Name) else ast.get_source_segment(text, a) or "")
                for a in list(c.args) + [k.value for k in c.keywords]]
        naive = [a for a in args if NAIVE.search(a) and not AWARE.search(a)]
        if naive and c.func.attr in AWARE_ONLY:
            out.append((c.lineno, "WARN", "calendar-naive", f"{c.func.attr}({short(naive[0])}): a stored Datetime is "
                        "naive, and this method asserts timezone-aware bounds (resource/models/resource_calendar.py: "
                        "assert start_dt.tzinfo and end_dt.tzinfo), so it raises. Pass value.replace(tzinfo="
                        "timezone.utc) (from datetime import timezone). plan_days / plan_hours take the naive value "
                        "as UTC themselves"))
        elif c.func.attr in ("plan_days", "plan_hours"):
            # the result is False when no working time is found: .date() / .astimezone() on it raises, on the same
            # line or on a variable read in the next lines (a build's `end.astimezone` one line down was missed)
            line = lines[c.lineno - 1] if c.lineno <= len(lines) else ""
            var = re.match(r"\s*(\w+)\s*=", line)
            after = "\n".join(lines[c.lineno:c.lineno + 6])
            # `deadline and deadline.replace(...)` (helpdesk_sla_status.py) checks it first, like `if deadline`
            uses = var and re.search(rf"\b{var.group(1)}\.(date|replace|strftime|astimezone)\(", after) \
                and not re.search(rf"\bif\s+(not\s+)?{var.group(1)}\b|\b{var.group(1)}\s+(or|and)\b|{var.group(1)}\s*=\s*\w+\s+or\b", after)
            if re.search(r"plan_(days|hours)\([^)]*\)\s*\.(date|replace|strftime|astimezone)\(", line) or uses:
                out.append((c.lineno, "WARN", "calendar-naive", f"{c.func.attr}(...) returns False when the calendar "
                            "has no working time in range (resource_calendar.py plan_days / plan_hours): .date() or "
                            ".astimezone() on it raises. Check the result first"))
    return out


def short(s, n=50):
    return s if len(s) <= n else s[:n] + "..."


OUTSIDE = re.compile(r"\brequests\.(post|get|put|request)\(|\.session\.(post|get)\(|urlopen|httpx\.|\.calls\.create|Calls\.json")


def _commit_advice(ix):
    """How this version commits per record in a job, and what its test must do (a test failed on the commit)."""
    cron = os.path.join(getattr(ix, "src", "") or "", "odoo", "addons", "base", "models", "ir_cron.py")
    has = os.path.isfile(cron) and "def _commit_progress" in open(cron, encoding="utf-8", errors="ignore").read()
    return ("self.env['ir.cron']._commit_progress(1) after every call (ir_cron.py; outside a cron it commits, so the "
            "test that runs the job patches it: patch.object(type(self.env['ir.cron']), '_commit_progress', "
            "return_value=1))" if has else
            "self.env.cr.commit() after every call (this version has no ir.cron._commit_progress); the test that runs "
            "the job patches the commit: patch.object(type(self.env.cr), 'commit')")


def _reads_only(m):
    """An OUTSIDE match that only reads (requests.get / session.get)."""
    return m.group(0).endswith("get(")


def check_job_calls(path, lines, added, moddir, tree, text, ix=None):
    fns = [f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)]
    jobs = {f.name for f in fns if "cron" in f.name}
    for f in fns:
        if f.name in jobs:
            jobs |= _call_names(f)
    if not any(isinstance(n, ast.For) and n.lineno in added for f in fns if f.name in jobs for n in ast.walk(f)):
        return []                                    # no new loop in a job here: the module walk below finds nothing
    # methods that reach an outside call, up to 3 calls deep (e.g. the job's loop -> _start_call ->
    # _place_call -> _voice_http -> requests.request)
    # writes = the outside calls that change something there; a GET (requests.get, session.get) only reads, so a
    # rollback just means reading again next run (l10n_employment_hero payrun fetch, product_barcodelookup images)
    direct, writes, commits, calls_of = set(), set(), set(), {}
    for p in _py_files(moddir):
        t = _parse(p)
        src = open(p, encoding="utf-8", errors="ignore").read() if t else ""
        for f in (n for n in ast.walk(t) if isinstance(n, ast.FunctionDef)) if t else ():
            calls_of.setdefault(f.name, set()).update(_call_names(f))
            seg = ast.get_source_segment(src, f) or ""
            if OUTSIDE.search(seg):
                direct.add(f.name)
                # a call caught by the method's own try (social_instagram _post_instagram, voip sub-order comments:
                # the failure is written on the record and the job goes on) does not undo the others
                caught = [(x.body[0].lineno, x.body[-1].end_lineno) for x in ast.walk(f) if isinstance(x, ast.Try)
                          and x.handlers and x.body]
                if any(not _reads_only(m) and not any(a <= f.lineno + seg.count("\n", 0, m.start()) <= b for a, b in caught)
                       for m in OUTSIDE.finditer(seg)):
                    writes.add(f.name)
            if re.search(r"\.commit\(\)|_commit_progress\(", seg):
                commits.add(f.name)
    calling, writing, committing = set(direct), set(writes), set(commits)
    for _ in range(3):
        calling |= {n for n, cs in calls_of.items() if cs & calling}
        writing |= {n for n, cs in calls_of.items() if cs & writing}
        committing |= {n for n, cs in calls_of.items() if cs & committing}
    out = []
    for f in fns:
        if f.name not in jobs:
            continue
        for loop in (n for n in ast.walk(f) if isinstance(n, ast.For)):
            body = ast.get_source_segment(text, loop) or ""
            calls = _call_names(loop)
            if not (OUTSIDE.search(body) or calls & calling) or loop.lineno not in added:
                continue
            # only reads there; a method of the loop commits each item itself (l10n_mx_edi, account_online); each
            # item's call caught in a try of the loop body, so one failure stops nothing (hr_attendance_zkteco,
            # whatsapp account refresh, l10n_nl_reports status poll)
            if not (calls & writing or any(not _reads_only(m) for m in OUTSIDE.finditer(body))) \
                    or calls & committing or any(isinstance(x, ast.Try) and x.handlers for b in loop.body for x in ast.walk(b)):
                continue
            # one batch (for e in res[:BATCH]) and the job commits it with _commit_progress (l10n_sa_hr_payroll_gosi)
            if isinstance(loop.iter, ast.Subscript) and isinstance(loop.iter.slice, ast.Slice) \
                    and re.search(r"\.commit\(\)|_commit_progress\(", ast.get_source_segment(text, f) or ""):
                continue
            if not re.search(r"\.commit\(\)|_commit_progress\(", body):
                out.append((loop.lineno, "WARN", "job-calls-uncommitted", f"{f.name} (a scheduled job) makes outside "
                            "calls in this loop and commits only when the job ends: the other side can answer (a "
                            "webhook) before the record of the call exists, and one failure rolls back every call made "
                            "so far. Commit each one: " + _commit_advice(ix)))
                break
    return out


def check_write_then_raise(path, lines, added, tree, text):
    out = []
    for blk in (n for n in ast.walk(tree) if hasattr(n, "body") and isinstance(getattr(n, "body"), list)):
        for body in (blk.body, getattr(blk, "orelse", []) or [], getattr(blk, "finalbody", []) or []):
            wrote = None
            for st in body:
                if isinstance(st, ast.Expr) and isinstance(st.value, ast.Call) and getattr(st.value.func, "attr", "") == "write":
                    wrote = st
                elif isinstance(st, ast.Assign) and any(isinstance(t, ast.Attribute) and t.attr in ("state", "status")
                                                        for t in st.targets):
                    wrote = st
                elif isinstance(st, ast.Expr) and re.search(r"\.commit\(\)", ast.get_source_segment(text, st) or ""):
                    wrote = None
                elif isinstance(st, ast.Raise) and wrote is not None and wrote.lineno in added:
                    out.append((wrote.lineno, "WARN", "write-then-raise", "this write is followed by raise in the same "
                                "block: the raise rolls the whole transaction back, so the state / note written here "
                                "is never saved. Return a message instead, write it in a separate transaction "
                                "(a new cursor), or raise first"))
                    wrote = None
    return out


def _acl_rows(moddir):
    """[(model, group, ops)] of the module's access files (20 ir.access.csv and 17-19 ir.model.access.csv)."""
    import csv
    rows = []
    for root, _d, files in os.walk(os.path.join(moddir or "", "security")):
        for f in files:
            if not f.endswith(".csv"):
                continue
            for r in csv.DictReader(open(os.path.join(root, f), encoding="utf-8", errors="ignore")):
                g = (r.get("group_id/id") or r.get("group_id:id") or "").strip()
                m = (r.get("model_id") or r.get("model_id:id") or "").strip()
                if m.startswith("model_"):
                    m = m[len("model_"):].replace("_", ".")
                ops = r.get("operation") or "".join(c for c, k in (("r", "perm_read"), ("c", "perm_create"),
                                                                   ("w", "perm_write"), ("d", "perm_unlink"))
                                                    if (r.get(k) or "").strip() == "1")
                dom = (r.get("domain") or "").strip()
                rows.append((m, g, ops, dom, f, r.get("id", "")))
    return rows


def _models(moddir):
    """{model: source of its class} for the module's own models."""
    out = {}
    for p in _py_files(moddir):
        src = open(p, encoding="utf-8", errors="ignore").read()
        for cls in re.split(r"\nclass ", src):
            m = re.search(r"""^\s+_name\s*=\s*['"]([\w.]+)['"]""", cls, re.M)
            if m and not re.match(r"\w+\(models\.TransientModel\)", cls):
                out[m.group(1)] = cls
    return out


def _unlink_raises(src):
    """An unlink override whose body raises (hr_payroll payslips past draft). Line by line: a nested regex over \\s
    backtracked for minutes on a long unlink with no raise (account_online_synchronization)."""
    for m in re.finditer(r"^([ \t]*)def unlink\(self\b[^\n]*\n", src, re.M):
        indent = len(m.group(1))
        for line in src[m.end():].split("\n"):
            if not line.strip():
                continue
            if len(line) - len(line.lstrip()) <= indent:
                break
            if re.match(r"\s*raise\b", line):
                return True
    return False


def check_access_rows(path, lines, added, moddir):
    """staff-delete and personal-figures, on the module's access CSV."""
    if not path.endswith(".csv"):
        return []
    rows, models, out = _acl_rows(moddir), _models(moddir), []
    from .verify_odoo_facts import _owner_rules
    owned = _owner_rules(moddir)
    # a manager group of the module: in a row, or only defined in security XML (it then inherits the user rows:
    # e.g. the service team's crud is the only row on claims)
    sec = "".join(open(os.path.join(r, f), encoding="utf-8", errors="ignore").read()
                  for r, _d, fs in os.walk(os.path.join(moddir or "", "security")) for f in fs if f.endswith(".xml"))
    has_mgr = any(re.search(r"manager|admin", g) for _m, g, _o, _d, _f, _i in rows) or \
        bool(re.search(r'<record\b[^>]*id="[\w.]*(manager|admin)\w*"[^>]*model="res\.groups"', sec))
    for m, g, ops, dom, f, rid in rows:
        if os.path.basename(f) != os.path.basename(path):
            continue
        ln = next((i for i, l in enumerate(lines, 1) if l.startswith(rid + ",")), 0)
        if ln not in added:
            continue
        src = models.get(m, "")
        main = "mail.thread" in src and re.search(r"^\s+state\s*=\s*fields\.Selection", src, re.M)
        # quiet when the delete is already narrowed: the model refuses it in Python for anything past draft
        # (@api.ondelete / an unlink that raises: hr_payroll payslips, account_asset), a rule or domain keeps it to
        # the user's own records (sign templates, social posts: create_uid = user), or the group is the settings
        # admin (base.group_system), no staff role
        guarded = "@api.ondelete(" in src or _unlink_raises(src)
        if main and "d" in ops and g and not re.search(r"manager|admin|portal|group_system|group_erp_manager", g) \
                and has_mgr and not guarded and not dom and m not in owned and m.replace(".", "_") not in owned:
            out.append((ln, "WARN", "staff-delete", f"{g} (the user group) may delete {m}, the main document: core "
                        "keeps delete for managers (sale.order, crm.lead: salespeople cru, managers crud). Give the "
                        "user group 'cru' and let the manager delete (or archive with active)"))
        if src and "r" in ops and not dom and re.search(r"group_sale_salesman$|group_.*_user$", g) and \
                re.search(r"fields\.Many2one\(\s*(comodel_name\s*=\s*)?['\"]res\.users['\"]", src) and \
                re.search(r"^\s+(?:\w+_)?(rate|percent|commission|target|quota)s?(?:_\w+)?\s*=\s*fields\.(Float|"
                          r"Monetary|Integer)", src, re.M) \
                and m not in owned and m.replace(".", "_") not in owned:
            out.append((ln, "WARN", "personal-figures", f"{g} reads every {m} record, and {m} holds a salesperson's "
                        "own figures (a res.users field with rates / amounts): each salesperson sees everyone's. Add a "
                        "row with a domain for the group, e.g. ['|', ('user_id', '=', user.id), ('user_id', '=', "
                        "False)]"))
    return out


def _company_ruled(moddir):
    """Models the module keeps apart per company through a rule of their own, often through the parent link
    (hr_payroll 19 hr.payslip.input: domain_force [('payslip_id.company_id', 'in', company_ids)]; 20 an
    ir.access.csv row with that domain): the lines need no company_id field for that."""
    from .verify_odoo_facts import _model_ref
    found = {m for m, _g, _o, dom, _f, _i in _acl_rows(moddir) if "company_id" in dom}
    for f in glob.glob(os.path.join(moddir or "", "**", "*.xml"), recursive=True):
        for m in re.finditer(r'<record\b[^>]*model="ir\.rule"[^>]*>(.*?)</record>',
                             open(f, encoding="utf-8", errors="ignore").read(), re.S):
            ref = _model_ref(m.group(1))
            if ref and "company_id" in m.group(1):
                found.add(ref[1].replace("_", "."))
    return {x.replace("_", ".") for x in found}


def _parent_form_only(moddir, child, link):
    """The lines are only seen inside their parent: a One2many of the module shows them in the parent's form, no
    window action / report of the module opens them on their own, and a Python action that does is filtered on the
    parent (hr_payroll hr.payroll.headcount.line: action_open_lines, domain [('headcount_id', '=', self.id)];
    sale_commission plan targets, mrp_plm routing changes). The parent's company rule then gates them."""
    c = re.escape(child)
    py = [open(p, encoding="utf-8", errors="ignore").read() for p in _py_files(moddir)]
    if not any(re.search(rf"fields\.One2many\(\s*(?:comodel_name\s*=\s*)?['\"]{c}['\"]", t) for t in py):
        return False
    for f in glob.glob(os.path.join(moddir or "", "**", "*.xml"), recursive=True):
        x = open(f, encoding="utf-8", errors="ignore").read()
        acts = re.findall(r'<record\b[^>]*model="ir\.actions\.(?:act_window|report)"[^>]*>.*?</record>|<(?:report|act_window)\b[^>]*>', x, re.S)
        if any(re.search(rf'>\s*{c}\s*<|="{c}"', a) for a in acts):
            return False                              # a window action / report of its own
    for t in py:
        for m in re.finditer(rf"['\"]res_model['\"]\s*:\s*['\"]{c}['\"]", t):
            around = t[max(0, m.start() - 400):m.end() + 400]
            if not re.search(rf"['\"]domain['\"]\s*:[^\n]*['\"]{re.escape(link)}['\"]", around):
                return False
    return True


def check_child_company(path, lines, added, moddir, text):
    if not path.endswith(".py"):
        return []
    models, out = _models(moddir), []
    companied = {m for m, src in models.items() if re.search(r"^\s+company_id\s*=\s*fields\.", src, re.M)}
    for cls in re.finditer(r"\nclass \w+\(models\.Model\):(.*?)(?=\nclass |\Z)", "\n" + text, re.S):
        body = cls.group(1)
        name = re.search(r"""^\s+_name\s*=\s*['"]([\w.]+)['"]""", body, re.M)
        if not name or name.group(1) in companied:
            continue
        parent = re.search(r"""^\s+(\w+_id)\s*=\s*fields\.Many2one\(\s*['"]([\w.]+)['"][^)]*required\s*=\s*True""", body, re.M) \
            or re.search(r"""^\s+(\w+_id)\s*=\s*fields\.Many2one\(\s*['"]([\w.]+)['"][^)]*ondelete\s*=\s*['"]cascade""", body, re.M)
        # money lines only: they land in reports per company (answer / question lines do not)
        money = re.search(r"fields\.Monetary\(|\w*(amount|commission|total|price|cost)\w*\s*=\s*fields\.Float", body)
        ruled = _company_ruled(moddir)
        # a sibling line model of the same parent with a company rule of its own: the module keeps lines of that
        # document apart per company, so lines without one are the gap even when only the parent's form shows them
        # (hr_payroll 18: hr.payslip.line ruled, hr.payslip.input / worked_days not, readable over RPC; enterprise
        # b9b588dda added their rules in 19)
        sibling = parent and any(m not in (name.group(1), parent.group(2)) and m.replace("_", ".") in ruled and re.search(
            rf"""fields\.Many2one\(\s*['"]{re.escape(parent.group(2))}['"]""", src) for m, src in models.items())
        if parent and parent.group(2) in companied and money and name.group(1).replace("_", ".") not in ruled \
                and (sibling or not _parent_form_only(moddir, name.group(1), parent.group(1))):
            ln = text[:text.find(name.group(0).strip())].count("\n") + 1
            if ln in added:
                out.append((ln, "WARN", "child-no-company", f"{name.group(1)} belongs to a {parent.group(2)} (which has a "
                            "company) but has no company_id of its own: no company rule can keep these lines apart, "
                            "so users of one company can read and write the other's lines (lists, reports, RPC). Add "
                            "company_id = "
                            f"fields.Many2one(related='{parent.group(1)}.company_id', store=True) and a company "
                            "restriction"))
    return out


# a field ABOUT the secret is no secret: a flag, a date, a count, or the name / label shown for it (token_name is the
# token's display name), and token_endpoint is the public URL of the endpoint, not the key
SECRET_ABOUT = re.compile(r"^(has|is)_|_(expires?|expiry|expiration(_time|_date)?|validity|at|date|count|ids?|set|saved|"
                          r"state|status|name|label|description|type|kind|prefix|hint|last4|url|endpoint)$")


def _admin_only(path, name, model=None):
    """The module declares the field for a protected group (groups="base.group_system", as delivery_ups ups_passwd):
    showing it to the admin who types it in is the design, nobody else ever reads it. With the view's model known,
    only a field of that model counts (l10n_be_codabox: a same-named group_system field of another wizard)."""
    d = os.path.dirname(os.path.abspath(path))
    while d != os.path.dirname(d) and not os.path.isfile(os.path.join(d, "__manifest__.py")):
        d = os.path.dirname(d)
    if not os.path.isfile(os.path.join(d, "__manifest__.py")):
        return False
    pat = re.compile(rf"^\s+{re.escape(name)}\s*=\s*fields\.\w+\((?:[^()]|\([^()]*\))*\)", re.M)
    for root, _d, files in os.walk(d):
        for f in files:
            if not f.endswith(".py"):
                continue
            text = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
            for m in pat.finditer(text):
                if _groups_protect(m.group(0)) and (model is None or _class_model(text, m.start())[0] in (model, None)):
                    return True
    return False


# the secret word must END the name: usps_extra_data_payment_token_request, previous_regular_statement_token_no
# (l10n_in_hr_payroll) are a request payload and a statement number; a device's push address (ocn_token on
# res.partner, mail_mobile; push_token, social_push_notifications) only works with the server's own sender keys
SECRET_END = re.compile(r"(token|secret|api_?key|passw(or)?d|private_key)$", re.I)
PUSH_ADDRESS = re.compile(r"^(ocn|push|fcm|device)_token$")
# groups= that every internal user has protects nothing (l10n_at_pos 19 res_company.py: the Fiskaly key with
# groups='base.group_user' is read by every user; 20 moved it to base.group_system)
BROAD_GROUPS = {"base.group_user", "base.group_portal", "base.group_public", "base.group_everyone"}
ADMIN_GROUP = re.compile(r"manager|admin|group_system|group_erp_manager|group_no_one")


def _groups_protect(code):
    g = re.search(r"\bgroups\s*=\s*['\"]([^'\"]*)['\"]|\bgroups\s*=\s*fields\.NO_ACCESS", code or "")
    return bool(g) and (g.group(1) is None or bool(set(x.strip() for x in g.group(1).split(",")) - BROAD_GROUPS))


def _nothing_kept(code):
    """The field keeps no secret on the record: store=False, computed / related without store=True, a settings
    config parameter, or a key the record mints itself for its own share / display link (a uuid default,
    _default_access_token, pos_enterprise prep display default=lambda self: self._ensure_access_token())."""
    stored = re.search(r"\bstore\s*=\s*True", code)
    return bool(re.search(r"\bstore\s*=\s*False|config_parameter\s*=", code)) \
        or (bool(re.search(r"\b(compute|related)\s*=", code)) and not stored) \
        or bool(re.search(r"\bdefault\s*=[^,]*(uuid|_default_\w*token|\w*token\w*\()", code))


def _url_token(name, text):
    """A token the module puts into a URL itself (?access_token=..., a share / invite link) is that link's key:
    whoever reads the record is meant to send it (hr_contract_salary offer access_token)."""
    # the URL must read the FIELD itself (offer.access_token): a local variable named token in a URL is not this field
    return "token" in name and bool(re.search(
        rf"[?&](?:access_)?token=[^\n]*\.{name}\b|\burl\b[^\n]*\.{name}\b|\.{name}\b[^\n]*\burl\b", text))


def _public_by_design(name, moddir):
    """The module's own controller hands the value to the browser ('firebase_web_api_key': website.firebase_web_api_key,
    social_push_notifications controllers/main.py): a key every visitor receives is public by design (a Firebase web
    key), hiding it from internal users protects nothing."""
    for p in glob.glob(os.path.join(moddir or "", "controllers", "*.py")) if moddir else ():
        text = open(p, encoding="utf-8", errors="ignore").read()
        if re.search(rf"""['"]{name}['"]\s*:\s*[\w.]+\.{name}\b""", text):
            return True
    return False


def _copied_by_readers(ix, moddir, model, name):
    """A module view shows the field read-only with a copy button (CopyClipboardChar) and only a module role reads the
    model: the role is meant to copy it into the other system (l10n_ch_hr_payroll swissdec declaration result
    credential_password, read by payroll users only). A model every internal user reads still fires (l10n_eg_iot
    iot.box proxy token)."""
    if ix is None or not model or not moddir:
        return False
    # a masked one (password="True" next to the copy button, pos_platform_order_grabfood partner client secret) is
    # the module saying it IS a secret: it keeps firing
    shown = False
    for root, _d, files in os.walk(moddir):
        for f in files:
            if f.endswith(".xml"):
                for tag in re.findall(rf"""<field\b[^>]*\bname=["']{name}["'][^>]*>""",
                                      open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()):
                    if "CopyClipboard" in tag and not re.search(r"""\bpassword=["'](1|True|true)""", tag):
                        shown = True
    if not shown:
        return False
    try:
        from .verify_access import _access
        readers = {g for g, o in _access(ix, moddir).get(model, []) if "r" in o}
    except Exception:  # noqa: BLE001  no manifest / index: judge from the field alone
        return False
    return bool(readers) and not any(not g or g in BROAD_GROUPS for g in readers)


def _internal_by_design(args, name, moddir):
    """groups='base.group_user' written on the field AND a module method reads it as the user (no sudo): the author
    chose every internal user as the audience because a normal user's step needs it (l10n_at_pos: each cashier's
    pos.order signs the receipt with company.l10n_at_fiskaly_api_key / api_secret, pos_order.py). Without such a
    read the explicit group protects nothing and it still fires."""
    g = re.search(r"\bgroups\s*=\s*['\"]([^'\"]*)['\"]", args or "")
    if not g or not {x.strip() for x in g.group(1).split(",")} <= BROAD_GROUPS:
        return False
    for p in _py_files(moddir):
        if "/tests/" in p:
            continue
        for line in open(p, encoding="utf-8", errors="ignore").read().split("\n"):
            if re.search(rf"\.{name}\b", line) and "sudo(" not in line and not re.match(rf"\s*{name}\s*=", line) \
                    and not re.search(r"\bvals\b|\bin\s*\(|\.(write|update)\(", line):
                return True
    return False


def _transient(path, line):
    try:
        L = open(path, encoding="utf-8", errors="ignore").read().split("\n")
    except OSError:
        return False
    return "TransientModel" in (L[line - 1] if 0 < line <= len(L) else "")


def _secret_kept_apart(ix, moddir, model, name, code, here_text=""):
    """Only the people who need the secret can read it, judged on every definition of the field on the model (this
    module's code plus the checkout index): a field groups= of a real group on any definition (an _inherit override
    keeps it: whatsapp_oauth token = fields.Char(required=False) over whatsapp's groups=group_whatsapp_admin), a
    field that keeps nothing (see _nothing_kept), a wizard or settings model (one user's dialog: iot add.iot.box
    token, res.config.settings keys only settings admins open), a model whose readers are all managers / admins
    (sale_shopee shopee.shop: sales_team.group_sale_manager only; certificate.certificate: base.group_system), or a
    personal row each user reads only of their own (voip res.users.settings: rule user_id = user.id)."""
    defs = [(code, here_text, None)] if code else []
    if ix is not None and model:
        try:
            for c_code, f, line, kind in ix.q("select m.code, c.file, c.line, c.kind from members m join classes c on "
                                              "m.class_id=c.id where c.model=? and m.name=?", (model, name)):
                defs.append((c_code or "", None, (f, line, kind)))
        except Exception:  # noqa: BLE001  an index without these tables: judge from the module alone
            pass
    if any(_groups_protect(c) for c, _t, _w in defs):
        return True
    types = {t.group(1) for c, _t, _w in defs for t in [re.search(r"fields\.(\w+)\(", c)] if t}
    if types and not types & {"Char", "Text"}:
        return True
    for c, t, where in defs:
        if _nothing_kept(c):
            return True
        if t is None and where:
            try:
                t = open(where[0], encoding="utf-8", errors="ignore").read()
            except OSError:
                t = ""
        if _url_token(name, t or ""):
            return True
        if where and where[2] == "define" and _transient(where[0], where[1]):
            return True
    if model == "res.config.settings":
        return True
    if ix is None or not model or not moddir:
        return False
    try:
        from .verify_access import _access
        from .verify_rights import security
        readers = {g for g, o in _access(ix, moddir).get(model, []) if "r" in o}
        if readers and all(g and ADMIN_GROUP.search(g) for g in readers):
            return True
        _implied, rules = security(ix, moddir)
    except Exception:  # noqa: BLE001  no manifest / index: judge from the field alone
        return False
    return any((not gs or set(gs) <= BROAD_GROUPS) and re.search(r"['\"]user_id['\"]\s*,\s*['\"]=['\"]\s*,\s*(user\.id|uid)\b", d)
               for gs, d in rules.get(model, []))


def _class_model(text, pos):
    """The model of the class that holds text[pos] (its _name, else its _inherit), and whether it is a wizard."""
    head = text.rfind("\nclass ", 0, pos)
    body = text[head:pos] if head >= 0 else text[:pos]
    m = re.search(r"""^\s+_name\s*=\s*['"]([\w.]+)['"]""", body, re.M) or \
        re.search(r"""^\s+_inherit\s*=\s*\[?\s*['"]([\w.]+)['"]""", body, re.M)
    return (m.group(1) if m else None), bool(re.match(r"\s*class \w+\([^)]*TransientModel", body))


def _view_model(lines, ln):
    """The model of the view record that holds line ln (its <field name="model">)."""
    top = next((i for i in range(ln - 1, -1, -1) if "<record" in lines[i]), None)
    if top is None:
        return None
    for i in range(top, len(lines)):
        m = re.search(r'<field\s+name="model"\s*>\s*([\w.]+)\s*<', lines[i])
        if m:
            return m.group(1)
        if "</record>" in lines[i]:
            break
    return None


def check_secret(path, lines, added, text, ix=None, moddir=None):
    out = []
    if path.endswith(".xml"):
        for ln in sorted(added):
            line = lines[ln - 1] if ln <= len(lines) else ""
            m = re.search(r'<field\b[^>]*\bname="(\w+)"', line)
            if not m:
                continue
            tag = line[m.start():]                           # the whole <field> tag, also when it spans lines
            for nxt in lines[ln:ln + 8]:
                if ">" in tag:
                    break
                tag += " " + nxt
            tag = tag[:tag.find(">") + 1] if ">" in tag else tag
            # <field name="access_token">PROJECT_2</field> (or eval= / ref=) sets a value in a data record
            # (project_demo.xml 20): nothing is shown on a screen
            data = re.search(r'<field\b[^>]*>[^<]+</field>', line) or re.search(r'\b(?:eval|ref)=', tag)
            name = m.group(1)
            if not SECRET.search(name) or not SECRET_END.search(name) or SECRET_ABOUT.search(name) \
                    or PUSH_ADDRESS.search(name) or data or re.search(r'\bpassword=["\'](1|True|true)', tag) \
                    or re.search(r'\b(?:column_)?invisible=["\'](1|True)["\']', tag):
                continue
            # a read-only value with a copy button is shown on purpose, to be pasted into the other system
            # (whatsapp webhook_verify_token into Meta, iot pairing token into the box): masking it defeats that
            if re.search(r'widget=["\']CopyClipboard', tag):
                continue
            model = _view_model(lines, ln)
            if _admin_only(path, name, model) or _secret_kept_apart(ix, moddir, model, name, None):
                continue
            out.append((ln, "WARN", "secret-clear", f"{name} is shown in clear: add password=\"True\" so the "
                        "key is masked on screen"))
    elif path.endswith(".py"):
        for m in re.finditer(r"^\s+(\w+)\s*=\s*fields\.Char\((.*?)\)\s*$", text, re.M | re.S):
            ln = text.count("\n", 0, m.start()) + 1
            name, args = m.group(1), m.group(2)
            if ln not in added or not SECRET.search(name) or not SECRET_END.search(name) or SECRET_ABOUT.search(name) \
                    or PUSH_ADDRESS.search(name):
                continue
            model, wizard = _class_model(text, m.start())
            if wizard or _groups_protect(args) or _nothing_kept(args) or _url_token(name, text) \
                    or _secret_kept_apart(ix, moddir, model, name, m.group(0), text) \
                    or _public_by_design(name, moddir) or _copied_by_readers(ix, moddir, model, name) \
                    or _internal_by_design(args, name, moddir):
                continue
            out.append((ln, "WARN", "secret-clear", f"{name} is a secret stored on the record without "
                        "groups=: every user who can read the record reads it (RPC too). Add groups='base.group_system' "
                        "(or the module's manager group) and read it with sudo() wherever a normal user's action "
                        "needs it (a button that builds a URL or signs a request with it), or keep it in a config "
                        "parameter"))
    return out


def check_robustness(ix, path, lines, added, moddir=None, vfs=None):
    if "/tests/" in path or not _new(moddir):
        return []
    text = "\n".join(lines)
    out = check_access_rows(path, lines, added, moddir) + check_secret(path, lines, added, text, ix, moddir) \
        + check_sequence_company(path, lines, added) + check_menu_action_children(path, lines, added, moddir) \
        + check_access_branch(path, lines, added) + check_group_implies_app(path, lines, added, moddir) \
        + check_settings_on_company(path, lines, added, moddir, vfs) + check_measure_unstored(path, lines, added, moddir) \
        + check_menu_root_groups(ix, path, lines, added, moddir)
    if path.endswith(".py"):
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return out
        out += check_line_search(path, lines, added, moddir, tree, text) + check_calendar_naive(path, lines, added, tree, text) \
            + check_job_calls(path, lines, added, moddir, tree, text, ix) + check_write_then_raise(path, lines, added, tree, text) \
            + check_child_company(path, lines, added, moddir, text) + check_group_direct(path, lines, added, moddir, ix) \
            + check_precision_name(ix, path, lines, added, moddir) + check_cascade_restrict(path, added, moddir, tree) \
            + check_markup_translated(added, tree, moddir, ix) + check_blank_reason(lines, added, moddir, text) \
            + check_post_html(added, tree) + check_recursive_depends(added, tree) + check_meeting_activity(added, tree, text) \
            + check_constrains_compute(added, tree) + check_dial_blacklist(path, added, moddir, tree, text) \
            + check_dial_paths(path, added, moddir, tree, text) \
            + check_job_raise(path, added, moddir, tree, text) + check_stored_today(added, tree, text) \
            + check_falsy_id_in(added, tree) + check_payment_read_nosudo(added, moddir, tree, text)
    return out


# ── group-direct (managers who get the group through another group never get the reminder). res.users.group_ids / res.groups.user_ids are the DIRECT links only (res_users.py:251,
# res_groups.py:23); core asks all_group_ids / all_user_ids (fleet_vehicle.py:51, im_livechat res_groups.py:17) ──
def _other_group_models(moddir):
    """Models of the module named like a group that are not res.groups (voip.call.group): their user_ids is the
    model's own member list, with no implied members to miss."""
    out, fields_to = set(), {}
    for p in _py_files(moddir) if moddir else ():
        src = open(p, encoding="utf-8", errors="ignore").read()
        out |= {m for m in re.findall(r"""^\s+_name\s*=\s*['"]([\w.]+)['"]""", src, re.M)
                if "group" in m and m != "res.groups"}
        # group_id = fields.Many2one('res.group.functional') (documents documents_access.py): a flat member list on
        # another model, so its user_ids has no implied members to miss. Kept as the field name itself.
        for f, co in re.findall(r"""^\s+(\w*group\w*)\s*=\s*fields\.Many2(?:one|many)\(\s*(?:comodel_name\s*=\s*)?['"]([\w.]+)['"]""",
                                src, re.M):
            fields_to.setdefault(f, set()).add(co)
    return out | {f for f, cos in fields_to.items() if "res.groups" not in cos}


def _held_directly(ix, group):
    """No group of the checkout implies `group` (security / data res.groups implied_ids, 20's implied_by_ids) and no
    setting adds it to employees (implied_group=): every member holds it directly, so user_ids is all of them
    (hr_expense_stripe mails the first base.group_system user; l10n_uy_edi notifies account.group_account_manager)."""
    if ix is None or not getattr(ix, "paths", None) or not getattr(ix, "src", None) or "." not in group:
        return False
    import subprocess
    from .verify_traps2 import _acl_and_groups
    try:
        implied = _acl_and_groups(tuple(ix.paths))[2]
    except Exception:  # noqa: BLE001  (no index: keep the finding)
        return False
    if any(group in gs for gs in implied.values()):
        return False
    return subprocess.run(["grep", "-rqE", "--include=*.py", rf"""implied_group\s*=\s*['"]{re.escape(group)}['"]""", ix.src]
                          ).returncode == 1


def check_group_direct(path, lines, added, moddir=None, ix=None):
    out, others, text = [], None, "\n".join(lines)
    for ln in sorted(added):
        line = lines[ln - 1] if ln <= len(lines) else ""
        ref = re.search(r"ref\(\s*['\"]([\w.]+)['\"]", line)
        if ref and _held_directly(ix, ref.group(1)):
            continue
        if re.search(r"""['"]group_ids['"]\s*,\s*['"](in|=|child_of)['"]""", line):
            # ('group_ids', '=', False) asks "no group set" on a record (documents: ir.actions.server.group_ids
            # next to an all_group_ids leaf), never who is a member
            if re.search(r"""['"]group_ids['"]\s*,\s*['"]=['"]\s*,\s*(False|\[\s*\])""", line):
                continue
            # a domain on another model's group_ids (ir.actions.server, ir.ui.menu): only res.users has implied members
            env = re.findall(r"""env\[\s*['"]([\w.]+)['"]\s*\]""", "\n".join(lines[max(0, ln - 6):ln]))
            if env and env[-1] != "res.users":
                continue
            out.append((ln, "WARN", "group-direct", "('group_ids', 'in', group) finds only users given the group "
                        "DIRECTLY (res_users.py:251): a manager who has it through an implied group (an admin) is "
                        "missed. Search ('all_group_ids', 'in', group) like core (fleet_vehicle.py:51)"))
            continue
        hit = re.search(r"(env\.ref\([^)]*\)|\b\w*group\w*)(?:\.sudo\(\))?\.user_ids\b(?!\s*=[^=])", line)
        if not hit or re.search(r"user_ids\s*\.(ids\s*=|write)|Command\.|\(4,|\(6,", line):
            continue
        var = hit.group(1)
        # the same group's DIRECT members are written here (helpdesk_timesheet helpdesk_team.py: the feature is
        # switched off, the group's implied_ids unlinked and its user_ids cleared): reading user_ids is right
        if not var.startswith("env.") and re.search(
                rf"\b{re.escape(var)}(?:\.sudo\(\))?\.(write\(\s*\{{\s*['\"]user_ids['\"]|user_ids\s*=[^=])", text):
            continue
        # call_group.user_ids / allowed_call_group_ids.user_ids on voip.call.group (voip voip_queue.py): another model's
        # own member list
        others = _other_group_models(moddir) if others is None else others
        stem = re.sub(r"(_ids|_id|s)$", "", var)
        if var in others or any(stem.endswith("_".join(m.split(".")[-2:])) for m in others):
            continue
        out.append((ln, "WARN", "group-direct", "group.user_ids holds only users given the group DIRECTLY "
                    "(res_groups.py:23): users who have it through an implied group are missed. Use "
                    "group.all_user_ids like core (im_livechat/models/res_groups.py:17)"))
    return out



# ── precision-name (digits='Product Unit of Measure', renamed 'Product Unit' in 20
# (uom/data/uom_data.xml:6): precision_get finds no row and silently uses 2 digits, decimal_precision.py:24-28) ──
def _precision_in(dirs):
    import glob
    names = set()
    for f in (f for d in dirs for f in glob.glob(os.path.join(d, "*", "data", "*.xml"))):
        text = open(f, encoding="utf-8", errors="ignore").read()
        if 'model="decimal.precision"' in text:
            names |= set(re.findall(r'model="decimal\.precision"[^>]*>\s*<field name="name">([^<]+)<', text))
    return names


@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo      # 0.2 s per edit without the cache
def _core_precision_names(src):
    return _precision_in([os.path.join(src, d) for d in ("addons", os.path.join("odoo", "addons"))]
                         + [os.path.join(src, d) for d in os.listdir(src) if d.startswith("enterprise")])


def _precision_names(src, roots=()):
    core = {os.path.realpath(os.path.join(src, d)) for d in os.listdir(src) if d.startswith("enterprise")} \
        | {os.path.realpath(os.path.join(src, d)) for d in ("addons", os.path.join("odoo", "addons"))}
    return _core_precision_names(src) | _precision_in([r for r in roots if os.path.realpath(r) not in core])   # enterprise too


_PREC = {}


def check_precision_name(ix, path, lines, added, moddir):
    src = getattr(ix, "src", "") or ""
    if not src:
        return []
    if src not in _PREC:
        _PREC[src] = _precision_names(src, [r for r in (getattr(ix, "roots", None) or []) if isinstance(r, str)])
    names = set(_PREC[src])
    if not names:
        return []
    for r, _d, fs in os.walk(moddir or ""):                # the module's own precisions
        for f in fs:
            if f.endswith(".xml"):
                names |= set(re.findall(r'model="decimal\.precision"[^>]*>\s*<field name="name">([^<]+)<',
                                        open(os.path.join(r, f), encoding="utf-8", errors="ignore").read()))
    out = []
    for ln in sorted(added):
        line = lines[ln - 1] if ln <= len(lines) else ""
        # a keyword argument (the string ends the argument), never a local `digits = '+' + digits[2:]`
        for m in re.finditer(r"""\bdigits\s*=\s*['"]([^'"]+)['"]\s*(?=[,)]|$)""", line):
            if re.match(r"\s*digits\s*=", line) and not line.rstrip().endswith((",", ")")):
                continue
            if m.group(1) not in names:
                out.append((ln, "WARN", "precision-name", f"no decimal precision is named '{m.group(1)}' in this Odoo "
                            f"(precision_get then silently uses 2 digits, base/models/decimal_precision.py): use one of "
                            f"{', '.join(sorted(n for n in names if 'ORM' not in n))}"))
    return out



# ── cascade-restrict (commission.line cascades from account.move.line, a statement
# line restricts commission.line, so editing a reset invoice (Odoo recreates its lines) fails on the foreign key).
# Default ondelete of a required Many2one is 'restrict' (odoo/orm/fields_relational.py:279) ──
def _m2os(tree):
    """([(model, field, comodel, ondelete, lineno)] of the Many2one fields of a parsed file, {models it creates})."""
    out, created = [], set()
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        names = {st.targets[0].id: st.value.value for st in cls.body if isinstance(st, ast.Assign)
                 and isinstance(st.targets[0], ast.Name) and isinstance(st.value, ast.Constant)
                 and st.targets[0].id in ("_name", "_inherit")}
        model = names.get("_name") or names.get("_inherit")
        if "_name" in names:
            created.add(names["_name"])
        for st in cls.body:
            v = st.value if isinstance(st, ast.Assign) else None
            if not (model and isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute) and v.func.attr == "Many2one"):
                continue
            kw = {k.arg: k.value for k in v.keywords}
            co = v.args[0] if v.args else kw.get("comodel_name")
            if not isinstance(co, ast.Constant) or "related" in kw or "compute" in kw:
                continue
            req = isinstance(kw.get("required"), ast.Constant) and kw["required"].value is True
            # a wizard's (TransientModel) required Many2one defaults to cascade (fields_relational.py:273), so it never
            # blocks a delete (marketing_automation marketing.campaign.test campaign_id, hr_appraisal request.appraisal)
            transient = any("TransientModel" in ast.unparse(b) for b in cls.bases)
            od = kw["ondelete"].value if isinstance(kw.get("ondelete"), ast.Constant) else (
                "cascade" if req and transient else "restrict" if req else "set null")
            out.append((model, st.targets[0].id, co.value, od, st.lineno))
    return out, created


def check_cascade_restrict(path, added, moddir, tree):
    if not moddir:
        return []
    every, own = [], set()
    for p in _py_files(moddir):
        t = tree if os.path.abspath(p) == os.path.abspath(path) else _parse(p)
        if t is not None:
            fs, created = _m2os(t)
            every += [(p,) + f for f in fs]
            own |= created
    out = []
    for p, model, field, co, od, ln in every:
        if os.path.abspath(p) != os.path.abspath(path) or ln not in added or od != "restrict" or co not in own:
            continue
        for _p2, m2, f2, co2, od2, _l2 in every:
            if m2 == co and od2 == "cascade" and co2 not in own and co2 not in ("res.company", "res.users", "res.partner"):
                out.append((ln, "WARN", "cascade-restrict", f"{co} is deleted with its {co2} ({m2}.{f2} ondelete="
                            f"'cascade'), but {model}.{field} is ondelete='restrict' (a required Many2one is restrict by "
                            f"default, fields_relational.py:279): deleting a {co2} (Odoo does it in normal use, e.g. a "
                            f"draft invoice's lines are recreated on edit) then fails on the foreign key. "
                            # a line of money already reported (a statement line, a payout) must not vanish with it:
                            # a build picked the cascade it was offered first and a paid statement's total changed
                            + (f"{model} holds money (an amount on a statement / payout): never cascade, it would "
                               "silently change a document already approved or paid. Refuse the delete with a clear "
                               f"message (@api.ondelete on {co} naming that document), or set null to keep the line"
                               if re.search(r"fields\.Monetary|\bamount\w*\s*=\s*fields\.Float",
                                            _models(moddir).get(model, "")) else
                               f"Pick one: cascade / set null here, or refuse the delete with a clear message "
                               f"(@api.ondelete on {co})")))
                break
    return out



# ── markup-translated (_('...<br/>Summary: %(summary)s<br/>...') posted through a helper:
# _() returns a plain str, message_post escapes it, the chatter shows the tags as text). An action's 'help' is
# rendered as HTML (core writes it this way), so it is left alone ──
HTML_TAG = re.compile(r"<(p|b|br|ul|li|strong|i|a|div|span|table)\b")


# message_post / message_notify body= and a dict 'message' posted later escape a str: never a safe sink by name
POSTED = {"body", "message", "subject"}


def _html_names(moddir, ix):
    """A lookup: is this name an Html field (of the module, else of any model of the checkout)."""
    own = set()
    for p in _py_files(moddir) if moddir else ():
        own |= set(re.findall(r"^\s+(\w+)\s*=\s*fields\.Html\(", open(p, encoding="utf-8", errors="ignore").read(), re.M))
    memo = {}

    def html(name, anywhere=True):
        if name in own:
            return True
        if not anywhere or ix is None:
            return False
        if name not in memo:
            try:
                memo[name] = bool(ix.q("select 1 from members where name=? and code like '%fields.Html(%' limit 1", (name,)))
            except Exception:  # noqa: BLE001  an index without members: the module's own fields only
                memo[name] = False
        return memo[name]
    return html


def _html_sink(n, parent, html, fn_of, text_of_module, depth=0):
    """The translated string ends in a place that renders a str as HTML (sanitized, not escaped): an Html field
    (assignment, create vals key, keyword of the field's name, default= method), activity_schedule note=, an action's
    help. Followed through string building (% / + / format / f-string / another _() / join) and one local variable."""
    cur = n
    while True:
        up = parent.get(id(cur))
        if isinstance(up, ast.keyword):
            call = parent.get(id(up))
            fname = getattr(call.func, "id", None) or getattr(call.func, "attr", "")
            if fname in ("_", "format", "Markup"):
                cur = call
                continue
            return up.arg in ("note", "help") or (up.arg not in POSTED and bool(up.arg) and html(up.arg))
        if isinstance(up, (ast.BinOp, ast.JoinedStr, ast.FormattedValue, ast.IfExp, ast.BoolOp, ast.List, ast.Tuple)):
            cur = up
            continue
        if isinstance(up, ast.Attribute) and isinstance(parent.get(id(up)), ast.Call) and parent[id(up)].func is up \
                and up.attr in ("format", "join", "strip"):
            cur = parent[id(up)]
            continue
        if isinstance(up, ast.Call) and (getattr(up.func, "id", None) == "_" or getattr(up.func, "attr", "") in ("_", "join")):
            cur = up
            continue
        if isinstance(up, ast.Dict):
            key = next((k for k, v in zip(up.keys, up.values) if v is cur), None)
            return isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value not in POSTED \
                and (key.value == "help" or html(key.value, anywhere=False))
        if isinstance(up, (ast.Assign, ast.AugAssign)):
            targets = up.targets if isinstance(up, ast.Assign) else [up.target]
            for t in targets:
                if isinstance(t, ast.Attribute) and html(t.attr):
                    return True
                if isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant) and t.slice.value == "help":
                    return True
                if isinstance(t, ast.Name) and depth == 0:
                    fn = fn_of.get(id(up))
                    uses = [x for x in ast.walk(fn) if isinstance(x, ast.Name) and x.id == t.id
                            and isinstance(x.ctx, ast.Load)] if fn else []
                    return bool(uses) and all(_html_sink(x, parent, html, fn_of, text_of_module, 1) for x in uses)
            return False
        if isinstance(up, ast.Return):
            fn = fn_of.get(id(up))
            # def _default_body(self): return _('... <a href=...>dashboard</a>'), body = fields.Html(default=_default_body)
            return bool(fn) and bool(re.search(rf"fields\.Html\([^\n]*\bdefault\s*=\s*(lambda[^\n]*\.)?{fn.name}\b",
                                               text_of_module()))
        return False


def check_markup_translated(added, tree, moddir=None, ix=None):
    parent, out, fn_of = {}, [], {}
    for n in ast.walk(tree):
        for ch in ast.iter_child_nodes(n):
            parent[id(ch)] = n
    for fn in (f for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))):
        for x in ast.walk(fn):
            fn_of.setdefault(id(x), fn)       # walk order: the outer function first, nested defs keep it
    html, mod_text = None, []

    def text_of_module():
        if not mod_text:
            mod_text.append("\n".join(open(p, encoding="utf-8", errors="ignore").read() for p in _py_files(moddir)))
        return mod_text[0]
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and (getattr(n.func, "id", None) == "_" or getattr(n.func, "attr", None) == "_")
                and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)
                and HTML_TAG.search(n.args[0].value) and n.lineno in added):
            continue
        up = parent.get(id(n))
        if isinstance(up, ast.Call) and getattr(up.func, "id", getattr(up.func, "attr", "")) == "Markup":
            continue
        if isinstance(up, ast.Assign) and any(isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant)
                                              and t.slice.value == "help" for t in up.targets) \
                or isinstance(up, ast.keyword) and up.arg == "help" \
                or isinstance(up, ast.Dict) and any(isinstance(k, ast.Constant) and k.value == "help" and v is n
                                                    for k, v in zip(up.keys, up.values)):
            continue
        # an Html field / activity note= / action help renders the str as HTML (account_asset asset_modify.py
        # informational_text, hr_appraisal_survey activity note=, hr_referral body default=, esg_project help +=)
        html = html or _html_names(moddir, ix)
        if _html_sink(n, parent, html, fn_of, text_of_module):
            continue
        out.append((n.lineno, "WARN", "markup-translated", "_('...<br/>...') returns a plain str: where it is posted or "
                    "shown as HTML, Odoo escapes it and the tags show as text. Build the HTML with markupsafe.Markup "
                    "(Markup('<br/>').join(lines), or Markup(_('...%s...')) % value so values stay escaped)"))
    return out



# ── sequence-company (a sequence pinned to base.main_company: next_by_code only finds sequences of the current
# company or of none, ir_sequence.py:303, so the second company's records get no number) ──
def check_sequence_company(path, lines, added):
    # demo data seeds the demo company only (l10n_au_hr_payroll_account_demo.xml: base.demo_company_au)
    if not path.endswith(".xml") or "demo" in os.path.basename(path) or "/demo/" in path:
        return []
    out, text = [], "\n".join(lines)
    for m in re.finditer(r'<record\b[^>]*model="ir\.sequence"[^>]*>(.*?)</record>', text, re.S):
        c = re.search(r'<field\s+name="company_id"\s+ref="([\w.]+)"', m.group(1))
        ln = text.count("\n", 0, m.start(1) + (c.start() if c else 0)) + 1
        if c and ln in added:
            out.append((ln, "WARN", "sequence-company", f"this sequence belongs to {c.group(1)} only: next_by_code looks "
                        "for one of the user's current company or of no company (base/models/ir_sequence.py:303), so "
                        "records of every other company get no number. Leave company_id empty (one sequence for all)"))
    return out



# ── blank-reason: a reject reason of only spaces is accepted. required=True
# lets "   " through (only an empty value is refused); the reason must be stripped and refused when blank ──
def check_blank_reason(lines, added, moddir, text):
    if not re.search(r"models\.TransientModel|_transient\s*=\s*True", text):
        return []
    own = "".join(open(p, encoding="utf-8", errors="ignore").read() for p in _py_files(moddir))
    out = []
    for m in re.finditer(r"^\s+(\w*(?:reason|motive|justification|explanation)\w*)\s*=\s*fields\.(?:Char|Text)\((.*?)\)\s*$",
                         text, re.M | re.S):
        ln = text.count("\n", 0, m.start()) + 1
        if ln in added and re.search(r"required\s*=\s*True", m.group(2)) and \
                not re.search(rf"{m.group(1)}\b[^\n]*\.strip\(\)", own):
            out.append((ln, "WARN", "blank-reason", f"{m.group(1)} is required, but required=True accepts a value of only "
                        "spaces: strip it before you use it and refuse a blank one with a clear UserError"))
    return out



# ── constrains-usererror / compute-creates: UserError raised in an @api.constrains (odoo/orm/decorators.py:66:
# it "should raise ValidationError"); dashboards that create records inside a compute (a read that writes: every list open adds rows, and readers without create rights crash) ──
def _create_guarded(call, fn):
    """The create only runs for a record a search did not find: `search(...) or create(...)`, or under
    `if not x:` where x comes from a search (l10n_co_edi_pos journal sequence, pos_urban_piper journal): an
    idempotent lazy setup, not a row added on every read."""
    parents = {c: n for n in ast.walk(fn) for c in ast.iter_child_nodes(n)}
    searched = {t.id for n in ast.walk(fn) if isinstance(n, ast.Assign) and re.search(r"\.(search|_search|search_read)\(",
                                                                                     ast.unparse(n.value))
                for t in n.targets if isinstance(t, ast.Name)}
    # the compute does nothing unless a caller asks for it: `if not self.env.context.get('payslip_no_recompute'):
    # return` first (hr_payroll 18 _compute_line_ids): a plain read never sets that key, only the recompute button
    first = fn.body[0] if fn.body and not isinstance(fn.body[0], ast.Expr) else (fn.body[1:2] or [None])[0]
    if isinstance(first, ast.If) and first.body and isinstance(first.body[-1], ast.Return) and not first.orelse \
            and re.fullmatch(r"not self\.env\.context\.get\(['\"]\w+['\"]\)", ast.unparse(first.test)):
        return True
    # create(vals) of a list filled only for records a lookup did not find (account_reports _compute_audit_status:
    # `if account in status_by_account: ... else: create_vals.append(...)`): it adds each missing row once
    arg = call.args[0] if call.args and isinstance(call.args[0], ast.Name) else None
    if arg is not None:
        adds = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr == "append" and ast.unparse(n.func.value) == arg.id]

        def missing_only(n):
            cur_ = n
            while cur_ in parents:
                up_ = parents[cur_]
                if isinstance(up_, ast.If) and isinstance(up_.test, ast.Compare) and len(up_.test.ops) == 1 and (
                        (isinstance(up_.test.ops[0], ast.In) and cur_ in up_.orelse)
                        or (isinstance(up_.test.ops[0], ast.NotIn) and cur_ in up_.body)):
                    return True
                cur_ = up_
            return False
        if adds and all(missing_only(n) for n in adds):
            return True
    cur = call
    while cur in parents:
        up = parents[cur]
        if isinstance(up, ast.BoolOp) and isinstance(up.op, ast.Or) and cur is not up.values[0] \
                and re.search(r"\.search\(", ast.unparse(up.values[0])):
            return True
        if isinstance(up, ast.If) and cur in up.body:
            test = ast.unparse(up.test)
            if re.search(r"\.search(_count)?\(", test) or ({n.id for n in ast.walk(up.test) if isinstance(n, ast.Name)}
                                                           & searched and re.search(r"\bnot\b", test)):
                return True
        cur = up
    return False


def check_constrains_compute(added, tree):
    out = []
    # a wizard's compute runs once, when its dialog opens (hr_referral send mail / web_studio export wizards)
    wizard = {id(f) for c in ast.walk(tree) if isinstance(c, ast.ClassDef) and "TransientModel" in ast.unparse(c.bases)
              for f in c.body}
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
        decos = [ast.unparse(d) for d in fn.decorator_list]
        is_constr = any(d.startswith(("api.constrains", "constrains")) for d in decos)
        # a field compute takes self only; `_compute_products(self, company, products)` / @api.model is a batch job
        is_compute = fn.name.startswith("_compute_") and len(fn.args.args) == 1 and not fn.args.vararg \
            and not any(d in ("api.model", "model") for d in decos)
        for n in ast.walk(fn):
            if is_constr and isinstance(n, ast.Raise) and n.exc is not None and n.lineno in added:
                name = getattr(getattr(n.exc, "func", n.exc), "id", "") or getattr(getattr(n.exc, "func", n.exc), "attr", "")
                if name == "UserError":
                    out.append((n.lineno, "WARN", "constrains-usererror", f"{fn.name} is an @api.constrains and raises "
                                "UserError: a constraint raises ValidationError (odoo/orm/decorators.py:66), which the "
                                "form shows as a validation message and imports and tests expect"))
            # Command.create(vals) in the record's own one2many value is a line saved with the record (hr_payslip
            # worked days, approvals product lines), the standard lines compute
            if is_compute and isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "create" \
                    and n.lineno in added and id(fn) not in wizard and ast.unparse(n.func.value) != "Command" \
                    and not _create_guarded(n, fn):
                out.append((n.lineno, "WARN", "compute-creates", f"{fn.name} creates records while it computes: every "
                            "read (opening a list, a dashboard) adds rows, and a user without create rights gets an "
                            "AccessError just by looking. Compute from existing records; create them in a button or job"))
                break
    return out



# ── dial-blacklist: the job skips blacklisted numbers, the 'Call now' button does not (it dials a blocked number
# and a customer who has just said stop), while the module-wide phone-blacklist check is satisfied by the job. Every button / job that reaches a call must pass a blacklist / opt-out check on its way ──
DIAL = re.compile(r"/Calls\.json|\.calls\.create|/Messages\.json|_send_sms\b", re.I)   # a NEW call (/Calls/<sid>.json updates one)
# Odoo applies the phone blacklist to mass SMS marketing only (mass_mailing_sms): an SMS counts when the button / job
# works on prospects; a dunning reminder (account_followup res.partner) or employees' work numbers (hr_referral
# campaign) are transactional / internal messages. A voice call counts everywhere
SMS = re.compile(r"/Messages\.json|_send_sms\b", re.I)
PROSPECTS = re.compile(r"^(crm\.lead|mailing\.\w+|marketing\.\w+|event\.registration)$")
GUARD = re.compile(r"blacklist|opt_?out|do_not_call|dnc\b|stop_call", re.I)


def _module_memo(fn):
    """One answer per module state in this process: every file of a run asked again over the whole module (~15 s of
    a 56-file verify). Keyed on the .py files' paths and texts (mtimes are coarse: two writes can share one)."""
    memo = {}

    def wrapper(moddir):
        key = (moddir, tuple((p, open(p, "rb").read()) for p in sorted(_py_files(moddir))))
        if key not in memo:
            memo.clear()
            memo[key] = fn(moddir)
        return memo[key]
    return wrapper


@_module_memo
def _func_sources(moddir):
    out, consts = {}, set()
    for p in _py_files(moddir):                       # URL constants (TWILIO_API = '.../Calls.json')
        # also X = BASE + '/Calls.json'
        consts |= set(re.findall(r"^([A-Z_][A-Z0-9_]*)\s*=\s*[^\n]*?['\"][^'\"\n]*(?:/Calls\.json|/Messages\.json)",
                                 open(p, encoding="utf-8", errors="ignore").read(), re.M))
    for p in _py_files(moddir):
        tree = _parse(p)
        src = open(p, encoding="utf-8", errors="ignore").read()
        for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)) if tree else ():
            body = ast.get_source_segment(src, fn) or ""
            if any(re.search(rf"\b{c}\b", body) for c in consts):
                body += "\n# /Calls.json"
            old = out.get(fn.name, ("", set()))
            out[fn.name] = (old[0] + body, old[1] | _call_names(fn))
    return out


def check_dial_blacklist(path, added, moddir, tree, text):
    if not moddir or "/controllers/" in path:
        return []
    funcs = _func_sources(moddir)
    if not any(DIAL.search(b) for b, _c in funcs.values()):
        return []
    out = []
    from .verify_module import _class_models
    model_of = {id(f): model for cls, model in _class_models(tree) for f in ast.walk(cls)}
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
        if not (fn.name.startswith(("action_", "_cron", "button_")) and fn.lineno in added):
            continue
        # the button itself from THIS file: another wizard's same-named action_send (hr_referral campaign vs alert
        # mail wizard) is not on its path; its callees are followed by name over the module
        own = ast.get_source_segment(text, fn) or ""
        seen, todo, guarded = {fn.name}, [c for c in _call_names(fn) if c in funcs], bool(GUARD.search(own))
        calls_hit, sms_hit = bool(DIAL.search(own) and not SMS.search(own)), bool(SMS.search(own))
        while todo and len(seen) < 60:
            name = todo.pop()
            if name in seen or name not in funcs:
                continue
            seen.add(name)
            body, calls = funcs[name]
            calls_hit = calls_hit or bool(re.search(r"/Calls\.json|\.calls\.create", body, re.I))
            sms_hit = sms_hit or bool(SMS.search(body))
            guarded = guarded or bool(GUARD.search(body))
            todo += [c for c in calls if c in funcs]
        dials = calls_hit or (sms_hit and bool(PROSPECTS.match(model_of.get(id(fn)) or "")))
        if dials and not guarded:
            out.append((fn.lineno, "WARN", "dial-blacklist", f"{fn.name} places a call, but nothing on its way to the "
                        "call checks the phone blacklist or the lead's opt-out ('stop calling'): the scheduled job's "
                        "filter does not cover a button. Refuse a blacklisted number here too (phone_sanitized_blacklisted)"))
    return out




# ── menu-action-children (the accountants' Statements list cannot be opened): a menu below the app root with an action AND child menus renders as a dropdown button, its action is never offered
# (web/static/src/webclient/navbar/navbar.xml:157-185). The app root is fine: opening the app runs its action ──
def check_menu_action_children(path, lines, added, moddir):
    if not path.endswith(".xml") or not moddir:
        return []
    mod = os.path.basename(moddir)
    allxml = ""
    for root, _d, fs in os.walk(moddir):
        allxml += "".join(open(os.path.join(root, f), encoding="utf-8", errors="ignore").read() for f in fs if f.endswith(".xml"))
    parents = {m.group(1).split(".")[-1] for m in re.finditer(r'<menuitem\b[^>]*\bparent="([\w.]+)"', allxml)}
    text, out = "\n".join(lines), []
    for m in re.finditer(r'<menuitem\b([^>]*?)(/?)>', text):
        attrs = m.group(1)
        mid = re.search(r'\bid="([\w.]+)"', attrs)
        if not (mid and re.search(r'\baction="', attrs) and re.search(r'\bparent="', attrs)):
            continue
        nested = m.group(2) != "/" and re.match(r"\s*<menuitem\b", text[m.end():])
        ln = text.count("\n", 0, m.start()) + 1
        if ln in added and (mid.group(1).split(".")[-1] in parents or nested):
            out.append((ln, "WARN", "menu-action-children", f"menu {mid.group(1)} has an action AND child menus: Odoo shows "
                        "it as a dropdown of its children and its own action can never be clicked "
                        "(web/static/src/webclient/navbar/navbar.xml:157-185). Move the action to a child menu"))
    return out



# ── job-raise (one salesperson's old draft statement makes the monthly close raise, so the job stops for EVERY
# company and crashes daily): a scheduled job that loops over records and raises (itself or in
# a module method it calls in the loop) with no try: one bad record stops all the others ──
RAISES = re.compile(r"raise\s+(UserError|ValidationError|AccessError)\b")


def _cron_methods(moddir):
    names = set()
    for root, _d, fs in os.walk(moddir or ""):
        for f in fs:
            if f.endswith(".xml"):
                t = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                for rec in re.findall(r'<record\b[^>]*model="ir\.cron"[^>]*>(.*?)</record>', t, re.S):
                    names |= set(re.findall(r"\bmodel\.(\w+)\(", rec))
    return names


def _unreached_write_raise(name, src, loop):
    """write() / create() raises only for some keys ('state' in vals) and the job writes none of them (it writes
    reminder_sent / escalated flags): the raise cannot happen there (a build added savepoints for nothing)."""
    if name not in ("write", "create"):
        return False
    written = set(re.findall(r"""\.write\(\s*\{([^}]*)\}""", loop))
    keys = {k for w in written for k in re.findall(r"""['"](\w+)['"]\s*:""", w)}
    # judged per override that raises: the module's write()s of all its models are pooled in src (helpdesk: the
    # raising one is res.partner's, guarded on company_id; the job writes a ticket's stage_id)
    raising = [d for d in re.split(r"(?=def \w+\(self)", src) if RAISES.search(d)]
    for d in raising:
        guarded = {a or b for a, b in re.findall(r"""['"](\w+)['"]\s+in\s+vals\b|vals\.get\(\s*['"](\w+)['"]""", d)}
        if not (guarded and keys and not keys & guarded):
            return False
    return bool(raising)


def check_job_raise(path, added, moddir, tree, text):
    if not moddir or "/tests/" in path:
        return []
    jobs = _cron_methods(moddir)
    funcs = _func_sources(moddir)
    everything = "\n".join(b for b, _c in funcs.values())
    out = []
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
        if not (fn.name in jobs or fn.name.startswith("_cron")):
            continue
        for loop in (n for n in ast.walk(fn) if isinstance(n, ast.For)):
            if loop.lineno not in added or any(isinstance(n, ast.Try) for n in ast.walk(loop)):
                continue
            body = ast.get_source_segment(text, loop) or ""
            calls = [n for n in ast.walk(loop) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
            called = {n.func.attr for n in calls}
            # a flag the loop hands the callee (with_context(cron_skip_connection_errs=True) in l10n_ec_edi_stock,
            # l10n_be_codabox_from_cron, catch_errors=True in l10n_au_hr_payroll_api) that the callee reads turns its
            # raise into a log for the job
            def flags(c):
                return {k.arg for n in calls if n.func.attr == c for k in n.keywords
                        if k.arg and not (isinstance(k.value, ast.Constant) and not k.value.value)}
            # a context flag is read by any helper down the call (l10n_be_codabox reads its flag two calls deeper)
            ctx = [f for f in flags("with_context") if re.search(rf"""context\.get\(\s*['"]{f}['"]""", everything)]

            def flagged(c):
                return bool(ctx) or any(re.search(rf"\bif\b[^\n]*\b{f}\b", funcs[c][0]) for f in flags(c))
            culprit = "the loop" if RAISES.search(body) else next(
                (c for c in sorted(called) if c in funcs and c != fn.name and RAISES.search(funcs[c][0])
                 and not _unreached_write_raise(c, funcs[c][0], body) and not flagged(c)), None)
            if culprit:
                out.append((loop.lineno, "WARN", "job-raise", f"scheduled job {fn.name} loops over records and "
                            f"{culprit if culprit == 'the loop' else culprit + '()'} raises: one record that fails "
                            "(an old draft, a missing setting) stops the job for EVERY other record, every run. Skip "
                            "and log that record (or catch per record with a savepoint) and go on"))
                break
    return out



# ── stored-today (a stored 'is late / this month' figure computed from today): a STORED compute
# that reads today's date is computed once, when its depends change, and is wrong the next day. Not stored (computed
# at read), or a scheduled job that rewrites it ──
TODAY = re.compile(r"fields\.(Date|Datetime)\.(today|now|context_today)\(|\b(date|datetime)\.(today|now)\(|context_today\(")


# a value valid ON a date (a payroll rule parameter, a currency rate, the fiscal year): today is the as-of date of a
# lookup, the stored value is not a figure relative to today (l10n_ch_hr_payroll _get_parameter_from_code(..., today),
# account_3way_match currency _convert(..., today))
LOOKUP_AT = re.compile(r"^(_get_parameter_from_code|_rule_parameter|_convert|_get_conversion_rate|_get_rates|"
                       r"compute_fiscalyear_dates)$")
SAME_DATE = {"to_date", "to_datetime", "context_today", "context_timestamp"}   # still today, another type


def _today_moves(fn):
    """The first use of today in fn that makes the value depend on the day it is computed: a comparison, date
    arithmetic, a duration from now (helpdesk sla_deadline_hours: get_work_duration_data(now, deadline)). None when
    today only stamps a value (rec.date = today, x = x or today: a creation / event stamp, sale_subscription,
    l10n_be_hr_payroll dmfa file date) or is the as-of date of a lookup (LOOKUP_AT)."""
    parents = {c: n for n in ast.walk(fn) for c in ast.iter_child_nodes(n)}
    names, uses = set(), []
    def fresh(n):
        # today.replace(day=1, month=m, year=y) keeps nothing of today (l10n_in_reports_gstr period dates)
        return isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "replace" \
            and {"day", "month", "year"} <= {k.arg for k in n.keywords}
    for n in ast.walk(fn):
        if isinstance(n, ast.Call) and TODAY.match(ast.unparse(n)) and not fresh(n) \
                and not (isinstance(parents.get(n), ast.Attribute) and fresh(parents.get(parents.get(n)))):
            uses.append(n)
            p = parents.get(n)
            if isinstance(p, ast.Assign) and all(isinstance(t, ast.Name) for t in p.targets):
                names |= {t.id for t in p.targets}
    uses += [n for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id in names and isinstance(n.ctx, ast.Load)]

    def moves(n):
        p = parents.get(n)
        if isinstance(p, ast.BoolOp) and isinstance(p.op, ast.Or):
            return n is p.values[0] and moves(p)          # `x or today`: a stand-in for a missing value
        if isinstance(p, ast.IfExp) and n is not p.test:
            return moves(p)
        if isinstance(p, (ast.Tuple, ast.List, ast.FormattedValue, ast.JoinedStr)) or (
                isinstance(p, ast.BinOp) and isinstance(p.op, ast.Mod) and isinstance(p.left, ast.Constant)):
            return moves(p)                               # written into a text: '.DMFA.%s' % now.strftime(..)
        if isinstance(p, ast.Attribute):                  # now.date(), today.replace(day=1), now.strftime(..), today.year
            q = parents.get(p)
            return moves(q if isinstance(q, ast.Call) and q.func is p else p)
        if isinstance(p, ast.Call) and n is not p.func:
            name = ast.unparse(p.func).split(".")[-1]
            return False if LOOKUP_AT.match(name) else moves(p) if name in SAME_DATE else True
        if isinstance(p, (ast.Assign, ast.AnnAssign)) or (isinstance(p, ast.Dict) and n in p.values) \
                or isinstance(p, ast.keyword):
            return False                                  # a stamp (or a variable whose own uses are judged)
        return True
    return next((n for n in uses if moves(n)), None)


def check_stored_today(added, tree, text):
    out = []
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        # a wizard lives for one dialog: nobody reads its value the next day (sign_send_request, hr_payroll_index_wizard)
        if "TransientModel" in ast.unparse(cls.bases):
            continue
        stored = {}
        for st in cls.body:
            v = st.value if isinstance(st, ast.Assign) else None
            if isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute):
                kw = {k.arg: k.value for k in v.keywords}
                # readonly=False: a creation-time default the user changes (hr_payslip_run date_start, esg_report
                # period): the stored value is the user's, not a figure that follows today
                if isinstance(kw.get("compute"), ast.Constant) and isinstance(kw.get("store"), ast.Constant) \
                        and kw["store"].value is True and ast.unparse(kw.get("readonly", ast.Constant(True))) != "False":
                    stored.setdefault(kw["compute"].value, []).append(st.targets[0].id)
        for fn in (n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in stored):
            # `if batch.sdd_required_collection_date: continue` (account_sepa_direct_debit): a set value is never
            # recomputed, today only fills an empty one
            keep = [n for n in ast.walk(fn) if isinstance(n, ast.If) and isinstance(n.test, ast.Attribute)
                    and n.test.attr in stored[fn.name] and any(isinstance(b, ast.Continue) for b in n.body)]
            use = None if keep else _today_moves(fn)
            if use is not None and fn.lineno in added:
                out.append((fn.lineno, "WARN", "stored-today", f"{', '.join(stored[fn.name])} is STORED but {fn.name} "
                            f"compares or counts from today's date (line {use.lineno}: {ast.unparse(use)[:60]}): it is "
                            "computed when its depends change and is wrong the next day. Leave it not stored (computed "
                            "at read, add search= if it is filtered on), or rewrite it from a daily scheduled job"))
    return out



# ── access-branch ("a python if/else on user.has_group, hard to audit"): one shared access row whose domain branches on the user's groups. Core never does it: one row per group ──
def check_access_branch(path, lines, added):
    if not path.endswith(("ir.access.csv", ".xml")):
        return []
    out = []
    for ln in sorted(added):
        line = lines[ln - 1] if ln <= len(lines) else ""
        if re.search(r"has_group\(", line) and re.search(r"\bif\b.*\belse\b", line):
            out.append((ln, "WARN", "access-branch", "this access domain branches on user.has_group (if / else): core "
                        "writes one row per group instead (each with its own domain), which an auditor can read and "
                        "Odoo combines by group. Split it into one row per group"))
    return out



# ── group-implies-app ("the technician / service group implies account"): a role of the module given another app's rights (accounting) so its button can make
# an invoice / credit note. Core keeps roles narrow: the button does the accounting part with sudo() after its own
# checks. A group that IS about accounting (accountant, billing, commission) may imply it ──
def _works_on_journal_items(moddir):
    """The module adds its own fields to journal items (esg maps emissions on account.move.line): its roles work on
    accounting records, so implying the invoicing role is the module's own flow."""
    for p in _py_files(moddir) if moddir else ():
        src = open(p, encoding="utf-8", errors="ignore").read()
        if re.search(r"""_inherit\s*=\s*\[?\s*['"]account\.move\.line['"]""", src) and re.search(r"=\s*fields\.\w+\(", src):
            return True
    return False


def check_group_implies_app(path, lines, added, moddir=None):
    if not path.endswith(".xml") or _works_on_journal_items(moddir):
        return []
    text, out = "\n".join(lines), []
    for m in re.finditer(r'<record\b(?=[^>]*model="res\.groups")[^>]*\bid="([\w.]+)"[^>]*>(.*?)</record>', text, re.S):
        gid, body = m.group(1), m.group(2)
        name = (re.search(r'name="name"[^>]*>([^<]*)<', body) or [None, ""])[1]
        if re.search(r"(?i)account|billing|invoic|financ|commission|payout|bookkeep", gid + " " + name):
            continue
        imp = re.search(r'name="implied_ids"[^>]*eval="([^"]*)"', body)
        # only the accounting ROLES (billing, read-only, bookkeeper, accountant, adviser) give invoices / payments /
        # journals; account.group_delivery_invoice_address or group_cash_rounding are display features (website_sale
        # res_groups.xml 20 links the first to base.group_user)
        apps = re.findall(r"ref\(['\"](account\.group_account_(?:invoice|readonly|basic|user|manager))['\"]\)",
                          imp.group(1)) if imp else []
        ln = text.count("\n", 0, m.start(2) + (body.find("implied_ids") if imp else 0)) + 1
        if apps and ln in added:
            out.append((ln, "WARN", "group-implies-app", f"group {gid} ({name or 'no name'}) implies {', '.join(apps)}: "
                        "every user of this role becomes an accounting user (invoices, payments, journals). If a button "
                        "of the module must make an invoice / credit note, keep the role narrow and do that part with "
                        "sudo() inside the button, after the module's own checks (who may, which record)"))
    return out



# ── settings-on-company ("settings on the res.company form instead of res.config.settings"): the module's settings typed on the company form; core puts them in Settings
# (res.config.settings fields related to the company ones), where admins look for them ──
def check_settings_on_company(path, lines, added, moddir, vfs=None):
    if not path.endswith(".xml") or not moddir:
        return []
    text = "\n".join(lines)
    m = re.search(r'name="inherit_id"\s+ref="base\.view_company_form"', text)
    if not m or text.count("\n", 0, m.start()) + 1 not in added:
        return []
    py = "".join(open(p, encoding="utf-8", errors="ignore").read() for p in _py_files(moddir)) \
        + "".join("\n".join(v) for k, v in (vfs or {}).items() if k.endswith(".py"))   # files of the same patch
    if "res.config.settings" in py:
        return []
    ln = text.count("\n", 0, m.start()) + 1
    if ln not in added:
        return []
    return [(ln, "WARN", "settings-on-company", "the module's settings are on the company form, and it has no "
             "res.config.settings: core puts settings in Settings (a res.config.settings field related='company_id.<f>' "
             "with readonly=False, in a settings block of the module's app), where the admin looks for them")]



# ── falsy-id-in (core had this in sale_stock sale_order_line.py:327): ids collected as rec.m2o.id with no check that m2o is set put False in the
# collection, and a later `x.m2o.id in coll` lets EVERY record with an empty m2o pass ──
def _m2o_id(node):
    """'f' for <expr>.f.id, else None."""
    if isinstance(node, ast.Attribute) and node.attr == "id" and isinstance(node.value, ast.Attribute):
        return node.value.attr
    return None


def check_falsy_id_in(added, tree):
    out = []
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
        parent = {}
        for n in ast.walk(fn):
            for ch in ast.iter_child_nodes(n):
                parent[id(ch)] = n
        filled = {}                                       # collection name -> m2o field, filled unguarded
        for n in ast.walk(fn):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("append", "add") \
                    and isinstance(n.func.value, ast.Name) and n.args and _m2o_id(n.args[0]):
                f, up, guarded = _m2o_id(n.args[0]), parent.get(id(n)), False
                truthy = re.compile(rf"\.{f}\b(?!\s*\.)")      # x.f itself, not x.f.state
                while up is not None and up is not fn:
                    if isinstance(up, (ast.If, ast.IfExp)) and truthy.search(ast.unparse(up.test)):
                        guarded = True
                    if isinstance(up, (ast.For, ast.comprehension)):
                        src = ast.unparse(up.iter)
                        # the loop walks a search whose domain already requires f (sale_planning
                        # _post_process_planning_sale_line: ('sale_line_id', 'in', sol_planning.ids))
                        if isinstance(up.iter, ast.Name) and any(
                                isinstance(a, ast.Assign) and any(isinstance(t, ast.Name) and t.id == up.iter.id
                                                                  for t in a.targets)
                                and re.search(rf"""\.search\w*\(.*['"]{f}['"], (['"](in|child_of)['"]|['"]!=['"], False)""",
                                              ast.unparse(a.value))
                                for a in ast.walk(fn)):
                            guarded = True
                        # a loop over .filtered('f') / filtered(lambda r: r.f), or `if not x.f: continue` in its body
                        if re.search(rf"filtered\(\s*['\"]{f}['\"]|filtered\(lambda[^)]*\.{f}\b", src) or any(
                                isinstance(b, ast.If) and isinstance(b.test, ast.UnaryOp) and isinstance(b.test.op, ast.Not)
                                and truthy.search(ast.unparse(b.test)) and any(isinstance(x, ast.Continue) for x in b.body)
                                for b in getattr(up, "body", [])):
                            guarded = True
                    up = parent.get(id(up))
                if not guarded:
                    filled[n.func.value.id] = f
        for n in ast.walk(fn):
            if isinstance(n, ast.Compare) and any(isinstance(o, ast.In) for o in n.ops) and _m2o_id(n.left) \
                    and isinstance(n.comparators[0], ast.Name) and filled.get(n.comparators[0].id) == _m2o_id(n.left) \
                    and n.lineno in added:
                out.append((n.lineno, "WARN", "falsy-id-in", f"{n.comparators[0].id} collects .{_m2o_id(n.left)}.id "
                            f"without checking that {_m2o_id(n.left)} is set, so it can hold False, and this `in` test then "
                            f"lets every record whose {_m2o_id(n.left)} is EMPTY pass. Skip empty ones when you collect "
                            f"(if rec.{_m2o_id(n.left)}: ...) or test the record, not its id"))
                # every `in` test of the list, not only the first (:336 and :343)
    return out



# ── measure-unstored ("the statement pivot uses the non-stored 'payable' as a measure, which errors"): grouping reads a column, a computed field that is not stored has none and raises
# "Cannot convert ... because it is not stored" (odoo/orm/fields.py:1376). related= without store is fine ──
GROUP_HOOKS = {"_read_group_select", "_read_group_postprocess_aggregate", "read_group", "_read_group",
               "formatted_read_group"}


def check_measure_unstored(path, lines, added, moddir):
    if not path.endswith(".xml") or not moddir:
        return []
    text, out = "\n".join(lines), []
    from .verify_module import _class_models
    # per model: mrp.production.qty_producing is stored, mrp.workorder.qty_producing is not (mrp 20); a name match
    # on another model of the module was a false ERROR
    unstored, stored, served = set(), set(), set()
    for p in _py_files(moddir):
        src = open(p, encoding="utf-8", errors="ignore").read()
        tree = _parse(p)
        for cls, model in (_class_models(tree) if tree else ()):
            # the model answers its computed measures itself (account_budget budget.line overrides _read_group_select
            # / _read_group_postprocess_aggregate for the budget amounts)
            if any(isinstance(st, ast.FunctionDef) and st.name in GROUP_HOOKS for st in cls.body):
                served.add(model)
            for st in cls.body:
                if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name) \
                        and isinstance(st.value, ast.Call) and "fields." in (ast.get_source_segment(src, st.value.func) or ""):
                    d = ast.get_source_segment(src, st.value) or ""
                    if "compute=" in d and not re.search(r"store\s*=\s*True|compute_sql|related\s*=", d):
                        unstored.add((model, st.targets[0].id))
                    else:
                        stored.add(st.targets[0].id)
    views = [(m.start(), m.end(), re.search(r'<field name="model">([\w.]+)</field>', m.group(0)))
             for m in re.finditer(r"<record\b[^>]*>.*?</record>", text, re.S)]
    for m in re.finditer(r'<field\b[^>]*\bname="(\w+)"[^>]*\btype="measure"|<field\b[^>]*\btype="measure"[^>]*\bname="(\w+)"', text):
        name = m.group(1) or m.group(2)
        ln = text.count("\n", 0, m.start()) + 1
        model = next((v[2].group(1) for v in views if v[0] <= m.start() < v[1] and v[2]), None)
        # no view record around it (a bare arch): only a name the module never stores anywhere
        hit = (model, name) in unstored and model not in served if model else \
            name in {f for _m, f in unstored} and name not in stored
        if hit and ln in added:
            out.append((ln, "ERROR", "measure-unstored", f"{name} is a measure here but a computed field that is not "
                        "stored: the pivot / graph groups in SQL and raises 'Cannot convert ... because it is not "
                        "stored' (odoo/orm/fields.py:1376). Store it (store=True with its depends) or measure a stored field"))
    return out



# ── menu-root-groups: the module's menus hang
# under a core app root that only some groups open (Invoicing: account.group_account_readonly / _invoice,
# account/views/account_menuitem.xml:6), while its access rows give read rights to other roles (salespeople) who
# then have no menu at all ──
@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo
def _core_menu_tree(src):
    """{module.menu_id: (parent full id or '', [groups])} of every core menuitem."""
    tree = {}
    roots = [os.path.join(src, "addons"), os.path.join(src, "odoo", "addons")] + \
        [os.path.join(src, d) for d in os.listdir(src) if d.startswith("enterprise")]
    for root in roots:
        for mod in (os.listdir(root) if os.path.isdir(root) else []):
            vdir = os.path.join(root, mod, "views")
            for f in (os.listdir(vdir) if os.path.isdir(vdir) else []):
                if not f.endswith(".xml"):
                    continue
                text = open(os.path.join(vdir, f), encoding="utf-8", errors="ignore").read()
                for tag in re.findall(r"<menuitem\b[^>]*>", text, re.S):
                    mid = re.search(r'\bid="([\w.]+)"', tag)
                    if not mid:
                        continue
                    full = mid.group(1) if "." in mid.group(1) else f"{mod}.{mid.group(1)}"
                    par = re.search(r'\bparent="([\w.]+)"', tag)
                    grp = re.search(r'\bgroups="([^"]+)"', tag)
                    # a bare group is the declaring module's (hr_recruitment report_hr_recruitment:
                    # groups="group_hr_recruitment_user"); '-group' takes a group away, it opens nothing
                    gs = [g.strip() for g in grp.group(1).split(",")] if grp else []
                    tree[full] = ((par.group(1) if "." in par.group(1) else f"{mod}.{par.group(1)}") if par else "",
                                  [g if "." in g else f"{mod}.{g}" for g in gs if g and not g.startswith("-")])
    return tree


def check_menu_root_groups(ix, path, lines, added, moddir):
    if not path.endswith(".xml") or not moddir or ix is None or not getattr(ix, "src", None):
        return []
    text = "\n".join(lines)
    if "<menuitem" not in text:
        return []
    tree, out = _core_menu_tree(ix.src), []
    # base.group_user read rows are reference data every app reads (stock gives it stock.warehouse, stock.package.type
    # in 20 so a salesperson can pick a warehouse), not a role that works in the module and needs a menu.
    # Only a role that WORKS in the module needs a menu: a group with create / write rows. A read-only row gives
    # another app's role the records it meets through a link (l10n_be_hr_payroll gives fleet.fleet_group_manager
    # read on the Dimona records, project users read industry_fsm_report's worksheet templates), and base's admin /
    # technical groups (base.group_system, group_no_one, group_everyone) are no business role
    mod = os.path.basename(moddir)
    q = lambda g: g if "." in g else f"{mod}.{g}"  # noqa: E731
    # A wizard row is for a button's dialog, never a menu (sale_tiktok: stock users' picking ship wizard)
    wizards = set()
    for p in _py_files(moddir):
        for c in re.split(r"\nclass ", open(p, encoding="utf-8", errors="ignore").read()):
            n = re.search(r"""^\s+_name\s*=\s*['"]([\w.]+)['"]""", c, re.M)
            if n and re.match(r"\w+\([^)]*TransientModel", c):
                wizards.add(n.group(1).replace(".", "_"))
    # (a read row limited to the role's own records, as a salesperson's commission lines, is made for that role too)
    readers = {q(r[1]) for r in _acl_rows(moddir) if r[1] and "r" in r[2] and (set(r[2]) & set("cwu") or r[3])
               and not q(r[1]).startswith("base.") and r[0].split("model_")[-1].replace(".", "_") not in wizards}
    try:
        from .verify_rights import closure, security
        implied = security(ix, moddir)[0]
    except Exception:  # noqa: BLE001  no manifest / index: compare the groups as written
        implied, closure = {}, (lambda _i, gs: set(gs))
    # the module's own menus (every view file: a nested menu's parent is often the module's own root; l10n_hk_hr_payroll_empf
    # declares l10n_hk_hr_payroll.menu_l10n_hk_manulife_mpf, in another module's namespace)
    tree, own = dict(tree), []
    for f in glob.glob(os.path.join(moddir, "**", "*.xml"), recursive=True):
        x = open(f, encoding="utf-8", errors="ignore").read()
        # the module sets another menu's groups itself (sale_timesheet_enterprise opens timesheet_grid's
        # configuration menu to timesheet approvers: <record id="timesheet_grid..." model="ir.ui.menu"> group_ids)
        for rid, ev in re.findall(r'<record\b[^>]*\bid="([\w.]+)"[^>]*model="ir\.ui\.menu"[^>]*>\s*'
                                  r'<field\s+name="(?:group_ids|groups_id)"\s+eval="([^"]*)"', x):
            refs = [q(r) for r in re.findall(r"ref\(['\"]([\w.]+)['\"]\)", ev)]
            if refs and q(rid) in tree:
                keep = [] if re.search(r"Command\.set|\(\s*6\s*,", ev) else tree[q(rid)][1]
                tree[q(rid)] = (tree[q(rid)][0], sorted(set(keep) | set(refs)))
        for tag in re.findall(r"<menuitem\b[^>]*>", x, re.S):
            mid, par = re.search(r'\bid="([\w.]+)"', tag), re.search(r'\bparent="([\w.]+)"', tag)
            if mid and q(mid.group(1)) not in tree:
                tree[q(mid.group(1))] = (q(par.group(1)) if par else "", [])
            if mid and par:
                own.append(q(par.group(1)))

    def opening(parent):
        cur, seen = parent, set()
        while cur and cur not in seen:                    # the nearest ancestor that sets groups
            seen.add(cur)
            if tree.get(cur, ("", []))[1]:
                return tree[cur][1]
            cur = tree.get(cur, ("", []))[0]
        return []

    def opens(g, groups):
        # a reader of the same app, or one that implies an opening group (point_of_sale group_pos_manager implies
        # group_pos_user), opens the menu
        return not groups or g.split(".")[0] in {x.split(".")[0] for x in groups} | {mod} \
            or bool(closure(implied, {g}) & set(groups))

    menus = []
    for m in re.finditer(r"<menuitem\b[^>]*>", text, re.S):
        par = re.search(r'\bparent="([\w.]+)"', m.group(0))
        if par and q(par.group(1)) in tree:
            menus.append((text.count("\n", 0, m.start()) + 1, q(par.group(1)), opening(q(par.group(1)))))
    # a reader is left out only when NO menu of the module opens for it (hr_contract_salary 19: the salary package
    # menus are HR managers', the offer refusal reasons sit in the recruitment configuration its recruiters open)
    every = [opening(par) for par in own if par in tree]
    for ln, parent, groups in menus:
        left_out = sorted(g for g in readers if not any(opens(g, gs) for gs in every + [groups]))
        if ln in added and groups and left_out:
            out.append((ln, "WARN", "menu-root-groups", f"this menu hangs under {parent}, which only "
                        f"{', '.join(groups)} open, but the module gives {', '.join(left_out)} read rights: those "
                        "users have no menu to reach their records. Give the module its own app menu (root) or add "
                        "a menu for them under an app they open"))
            break
    return out



# ── payment-read-nosudo: a salesperson's dashboard that follows the payment's reconciliation (matched_*_ids / the
# counterpart move) with the user's rights; a salesperson reads only customer
# invoices and refunds (sale/security/ir.access.csv), so it raises AccessError once a payment is reconciled ──
PAYMENT_LINKS = re.compile(r"\.(matched_debit_ids|matched_credit_ids|full_reconcile_id|payment_id|reconciled_lines_ids|"
                           r"_get_reconciled_payments|_get_reconciled_invoices_partials|counterpart\w*)\b|account\.partial\.reconcile")


def check_payment_read_nosudo(added, moddir, tree, text):
    if not moddir:
        return []
    sales_read = any(r[1].startswith("sales_team.") and "r" in r[2] for r in _acl_rows(moddir))
    if not sales_read:
        return []
    out = []
    from .verify_module import _class_models
    # payment.transaction post-processing runs as sudo from the payment flow (sale_subscription
    # payment_transaction.py _create_or_link_to_invoice), never from a salesperson's screen
    flow = {id(f) for cls, model in _class_models(tree) if model == "payment.transaction" for f in ast.walk(cls)}
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):   # helpers too (e.g. a ratio helper)
        if id(fn) in flow:
            continue
        body = ast.get_source_segment(text, fn) or ""
        # a column named in raw SQL is not read with the user's rights (sale_commission achievement_report.py
        # _join_invoices: pay_line.full_reconcile_id in a JOIN)
        starts = [0]
        for line in body.split("\n"):
            starts.append(starts[-1] + len(line) + 1)
        # (start, end) offsets in body; the def line's own indent is cut from body, so col offsets there are approximate
        strings = [(starts[c.lineno - fn.lineno] + c.col_offset - (fn.col_offset if c.lineno == fn.lineno else 0),
                    starts[c.end_lineno - fn.lineno] + c.end_col_offset - (fn.col_offset if c.end_lineno == fn.lineno else 0))
                   for c in ast.walk(fn) if isinstance(c, ast.Constant) and isinstance(c.value, str)
                   and c.end_lineno - fn.lineno < len(starts)]
        m = next((x for x in PAYMENT_LINKS.finditer(body) if not any(a <= x.start() < b for a, b in strings)), None)
        if m and "sudo()" not in body and fn.lineno + body[:m.start()].count("\n") in added:
            out.append((fn.lineno + body[:m.start()].count("\n"), "WARN", "payment-read-nosudo",
                        f"{fn.name} follows the payment ({m.group(0).strip('.')}) with the user's rights, and the module "
                        "gives salespeople read rights: a salesperson may read only customer invoices / refunds "
                        "(sale/security/ir.access.csv), so this raises AccessError once a payment is reconciled. Read the "
                        "payment side with sudo() (the figure is the user's own; the records are not shown)"))
    return out


# ── dial-paths (a job that dials old demo leads, a button that redials a ringing lead or a booked customer, a second
# profile that redials an opted-out customer). The safe shape sends the job AND the button through ONE eligibility
# function that checks the calls in progress, and keeps stop answers on the lead or over ALL its calls ──
OPEN_CALL = re.compile(r"(?:search(?:_count)?|filtered|filtered_domain|any)\W(?:(?!\n\s*\n).){0,240}?(?:\b(?:ACTIVE|OPEN|BUSY|LIVE)_\w*"
                       r"|['\"](?:ringing|calling|in_progress|dialing|initiated|queued)['\"])", re.S)
NEVER_CALLED = re.compile(r"_ids['\"]\s*,\s*['\"]=['\"]\s*,\s*False")
SCOPED_HIST = re.compile(r"\.search\(\s*\[[^\]]*\(\s*['\"](?:campaign|profile|rule|agent|script)_id['\"]\s*,\s*['\"](?:=|in)['\"][^\]]*\]")
LEAD_SEARCH = re.compile(r"(?:\['crm\.lead'\]|\bLead)(?:\.\w+\([^)]*\))*\.search\(")
LEAD_FILTER = re.compile(r"\(\s*['\"]create_date['\"]\s*,\s*['\"]>=?['\"]|safe_eval\(|literal_eval\(|_lead_domain\(")


def _call_args(src, start):
    """The text of the call's arguments whose '(' is at src[start]: up to the matching ')'."""
    depth = 0
    for i in range(start, min(len(src), start + 2000)):
        depth += {"(": 1, ")": -1}.get(src[i], 0)
        if depth == 0:
            return src[start + 1:i]
    return src[start + 1:start + 2000]


def _global_hist(body):
    """A search of the calls by lead with no campaign / profile / rule scope: the lead's answers over ALL its calls
    are read too (a build's per-rule search next to such a check got 7 verify runs and a broken rewrite)."""
    for m in re.finditer(r"\.(?:search|search_count|_read_group)\(", body):
        args = _call_args(body, m.end() - 1)
        if re.search(r"['\"]lead_id['\"]", args) and not re.search(r"['\"](?:campaign|profile|rule|agent|script)_id['\"]", args):
            return True
    return False


def _lead_domain(src):
    """The crm.lead search argument; a variable argument: the function text before the search."""
    m = LEAD_SEARCH.search(src)
    i, depth = m.end(), 1
    while depth and i < len(src):
        depth += {"(": 1, ")": -1}.get(src[i], 0)
        i += 1
    arg = src[m.end():i]
    return src[:m.start()] + arg if re.match(r"\s*\w+\s*[,)]", arg) else arg


def _pushed(body):
    """The selector waits on a date the dial pushes into the future (next_call = now + delay)."""
    gates = set(re.findall(r"\(\s*['\"](\w+)['\"]\s*,\s*['\"]<=?['\"]\s*,\s*now\b", body))
    return any(re.search(rf"['\"]{g}['\"]\s*:\s*now\s*\+", body) for g in gates)


@_module_memo
def _lead_buttons(moddir):
    out = set()
    for p in _py_files(moddir):
        t = _parse(p)
        for cls in (n for n in ast.walk(t) if isinstance(n, ast.ClassDef)) if t else ():
            src = ast.unparse(cls)
            if re.search(r"_inherit = \[?'crm\.lead'", src) or ("TransientModel" in src and re.search(r"\blead_ids?\b\s*=\s*fields", src)):
                out |= {f.name for f in cls.body if isinstance(f, ast.FunctionDef) and f.name.startswith(("action_", "button_"))}
    return out


def check_dial_paths(path, added, moddir, tree, text):
    if not moddir or "/tests/" in path or not tree:
        return []
    here = {fn.name: fn for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)
            and set(range(fn.lineno, (fn.end_lineno or fn.lineno) + 1)) & set(added)}
    crons, buttons = _cron_methods(moddir), _lead_buttons(moddir)
    if not (set(here) & (crons | buttons)):
        return []
    funcs = {k: (b, c | set(re.findall(r"\bself\.(_\w+)\b", b))) for k, (b, c) in _func_sources(moddir).items()}

    def reach(name):
        seen, todo, parts = set(), [name], []
        while todo and len(seen) < 60:
            n = todo.pop()
            if n in seen or n not in funcs:
                continue
            seen.add(n)
            parts.append(funcs[n][0])
            todo += [x for x in funcs[n][1] if x in funcs]
        return parts
    alltext = "".join(open(p, encoding="utf-8", errors="ignore").read() for p in _py_files(moddir))
    flags = set()                                     # the module's crm.lead stop flags the job filters on (= False)
    for name in crons:
        for part in reach(name):
            if LEAD_SEARCH.search(part):
                flags |= {f for f in re.findall(r"\(\s*['\"](\w+)['\"]\s*,\s*['\"]=['\"]\s*,\s*False\s*\)", _lead_domain(part))
                          if re.search(rf"^\s+{f}\s*=\s*fields\.Boolean", alltext, re.M)}
    out = []
    for name in sorted(set(here) & (crons | buttons)):
        parts = reach(name)
        body = "\n\n".join(parts)
        if not (DIAL.search(body) or (re.search(r"['\"]lead_id['\"]\s*:", body) and ".create(" in body)):
            continue
        no, say = here[name].lineno, []
        if name in buttons:
            if not OPEN_CALL.search(body):
                say.append("it dials without checking the lead has a call in progress: pressed while the job's call "
                           "rings, the customer is called twice")
            missed = sorted(f for f in flags if f not in body)
            if missed:
                say.append(f"the job skips leads with {', '.join(missed)}, this button does not: a lead that already "
                           "answered (or asked not to be called) is called again")
        if name in crons and LEAD_SEARCH.search(body):
            if not (OPEN_CALL.search(body) or NEVER_CALLED.search(body) or _pushed(body)):
                say.append("its lead search does not leave out leads with a call in progress: a call still ringing "
                           "when the next run starts is dialed again")
            if SCOPED_HIST.search(body) and not _global_hist(body):
                say.append("it reads the call history per campaign / profile: a second one for the same leads calls "
                           "again a lead that already gave a final answer (read the lead's answers over ALL its calls, "
                           "or keep them on the lead)")
            if not any(LEAD_FILTER.search(_lead_domain(p_)) for p_ in parts if LEAD_SEARCH.search(p_)):
                say.append("its lead search has no filter the user sets (created-from date, a domain): switched on, it "
                           "calls every lead and opportunity with a phone, old ones included")
        if say:
            out.append((no, "WARN", "dial-paths", f"{name}: " + "; ".join(say) + ". Send the job and every button "
                        "through ONE eligibility function (calls in progress, final answers over all calls, opt-out)"))
    return out


# ── post-html / recursive-depends ──
POST_CALLS = {"message_post", "message_notify", "_message_log"}


def _html_str(node):
    """An expression that builds a plain str holding HTML tags: a literal, a % / + / f-string / .format() on one."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return bool(HTML_TAG.search(node.value))
    if isinstance(node, ast.JoinedStr):
        return any(isinstance(v, ast.Constant) and isinstance(v.value, str) and HTML_TAG.search(v.value) for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mod, ast.Add)):
        return _html_str(node.left) or _html_str(node.right)
    if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "format":
        return _html_str(node.func.value)
    return False


def check_post_html(added, tree):
    """message_post(body='<p>...</p>' % x): a str body is escaped (mail_thread.py message_post: 'str content will be
    escaped'), so the chatter shows the tags as text. Also through a helper of the file that returns such a str
    (body=self._summary_html()) or a local name only ever set to one (body = '<p>%s</p>' % x)."""
    out = []
    funcs = [f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)]
    helpers = {f.name for f in funcs if any(isinstance(r, ast.Return) and r.value is not None and _html_str(r.value)
                                            for r in ast.walk(f))}
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and getattr(n.func, "attr", None) in POST_CALLS and n.lineno in added):
            continue
        kw = {k.arg: k.value for k in n.keywords if k.arg}
        if isinstance(kw.get("body_is_html"), ast.Constant) and kw["body_is_html"].value:
            continue
        body = kw.get("body")
        if isinstance(body, ast.Name):
            fn = next((f for f in funcs if f.lineno <= n.lineno <= f.end_lineno and not any(
                g is not f and g.lineno <= n.lineno <= g.end_lineno for g in ast.walk(f) if isinstance(g, ast.FunctionDef))), None)
            sets = [a.value for a in ast.walk(fn) if isinstance(a, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == body.id for t in a.targets)] if fn else []
            sets += [a.value for a in ast.walk(fn) if isinstance(a, ast.AugAssign) and getattr(a.target, "id", None) == body.id] if fn else []
            # every value a plain str (body = '' then body += '<li>...') and one with tags
            plain = all(_html_str(v) or isinstance(v, ast.Constant) and isinstance(v.value, str) for v in sets)
            body = next((v for v in sets if _html_str(v)), None) if plain else None
        elif isinstance(body, ast.Call) and getattr(body.func, "attr", getattr(body.func, "id", None)) in helpers:
            body = ast.Constant("<p>")                   # the helper returns a plain str with tags
        if body is not None and _html_str(body):
            out.append((n.lineno, "WARN", "post-html", f"{n.func.attr}(body=...) gets a plain str with HTML tags: Odoo "
                        "escapes a str body, so the chatter shows the tags as text. Build it with markupsafe.Markup "
                        "(Markup('<p>Closed by <b>%s</b></p>') % name keeps the value escaped)"))
    return out


def check_recursive_depends(added, tree):
    """state computed from carry_to_id.state (a relation to the same model): Odoo warns 'should be declared with
    recursive=True' at every start (odoo/orm/fields.py, setup of the dependencies) and turns it on itself."""
    out = []
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        model = next((st.value.value for st in cls.body if isinstance(st, ast.Assign) and isinstance(st.targets[0], ast.Name)
                      and st.targets[0].id in ("_name", "_inherit") and isinstance(st.value, ast.Constant)), None)
        fields_, rel = {}, {}
        for st in cls.body:
            if isinstance(st, ast.Assign) and isinstance(st.targets[0], ast.Name) and isinstance(st.value, ast.Call) \
                    and getattr(st.value.func, "attr", "") in ("Many2one", "One2many", "Many2many", "Char", "Selection",
                                                                "Float", "Integer", "Monetary", "Boolean", "Date", "Datetime"):
                kw = {k.arg: k.value for k in st.value.keywords if k.arg}
                fields_[st.targets[0].id] = (st, kw)
                co = st.value.args[0] if st.value.args else kw.get("comodel_name")
                if st.value.func.attr in ("Many2one", "One2many", "Many2many") and isinstance(co, ast.Constant):
                    rel[st.targets[0].id] = co.value
        for fn in (st for st in cls.body if isinstance(st, ast.FunctionDef)):
            deps = [a.value for d in fn.decorator_list if isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "depends"
                    for a in d.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            for name, (st, kw) in fields_.items():
                if not (isinstance(kw.get("compute"), ast.Constant) and kw["compute"].value == fn.name):
                    continue
                if isinstance(kw.get("recursive"), ast.Constant) and kw["recursive"].value:
                    continue
                hit = next((d for d in deps if "." in d and d.split(".")[-1] == name and model
                            and all(rel.get(p) == model for p in d.split(".")[:-1])), None)
                if hit and (st.lineno in added or fn.lineno in added):
                    out.append((st.lineno, "WARN", "recursive-depends", f"{name} depends on {hit}, the same field on "
                                "another record of this model: declare it with recursive=True (Odoo warns 'should be "
                                "declared with recursive=True' at every start and recomputes the chain otherwise)"))
    return out


def check_meeting_activity(added, tree, text):
    """calendar.event created for a record (res_model_id / res_id, opportunity_id) and then activity_schedule on it:
    calendar already adds a meeting activity on that record (calendar/models/calendar_event.py create, meeting
    activity types), so the record gets two."""
    out = []
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        body = ast.get_source_segment(text, fn) or ""
        if not re.search(r"""\[['"]calendar\.event['"]\][\s\S]{0,80}?\.create\(""", body):
            continue
        # calendar adds its meeting activity only with res_model_id AND res_id (calendar_event.py create; crm fills
        # them from opportunity_id only through the default_opportunity_id context): opportunity_id alone makes none,
        # and dropping the module's own activity then left the lead with no activity at all
        if not (re.search(r"""['"]res_model_id['"]\s*:""", body) and re.search(r"""['"]res_id['"]\s*:""", body)
                or "default_opportunity_id" in body):
            continue
        # an activity only where no event was made ('if not event:' / the else of 'if event:') is the other branch
        other = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.If):
                t = node.test
                neg = isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not) and isinstance(t.operand, ast.Name)
                branch = node.body if neg else node.orelse if isinstance(t, ast.Name) else []
                other |= {n.lineno for b in branch for n in ast.walk(b) if hasattr(n, "lineno")}
        calls = [c for c in ast.walk(fn) if isinstance(c, ast.Call) and getattr(c.func, "attr", "") == "activity_schedule"]
        for c in calls:
            if c.lineno in added and c.lineno not in other:
                out.append((c.lineno, "WARN", "meeting-activity", "this method creates a calendar.event linked to the "
                            "record and then schedules an activity on it: calendar already adds a meeting activity to the "
                            "linked record (calendar_event.py create), so the record gets two. Drop this activity_schedule, "
                            "or reuse the meeting activity calendar made"))
                break
    return out
