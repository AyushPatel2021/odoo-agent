# Run by try_smoke.py (same globals: env, uenv, MOD, ours, record, value, stage, buttons, RUN_CRONS, Command):
# use the module the way its real users would. Each finding below is a kind of bug that passes install and tests:
# Settings that cannot be saved, an admin who cannot create the main record, a salesperson's button that raises an
# AccessError, a reminder job that crashes only once a record is old enough to qualify.
import ast, inspect, re, textwrap
from datetime import timedelta
own_models = [m for m in ours("ir.model").mapped("model") if m in env and not env[m]._abstract]
user_facing = set(ours("ir.actions.act_window").mapped("res_model")) & set(own_models)

# 1. Settings: open and save as the admin (a field the module adds to the settings can break saving)
if data.filtered(lambda d: d.model == "ir.model.fields" and d.name.startswith("field_res_config_settings__")):
    stage("save Settings as admin", lambda: uenv["res.config.settings"].create({}).execute(), deny_is_bug=True)

# 2. The admin creates one record of each model the module shows in a menu, when the module's own groups may create
#    it (a report view or a log nobody may create is read-only by design)
gfield = "group_ids" if "group_ids" in env["res.users"]._fields else "groups_id"


def try_user(login, name, groups):
    """A test user with exactly these groups; a reused database may hold it from an earlier call (a cron commit)."""
    u = env["res.users"].with_context(active_test=False).search([("login", "=", login)], limit=1)
    if u:
        u.write({"active": True, gfield: [Command.set([g.id for g in groups])]})
        return u
    return env["res.users"].with_context(no_reset_password=True).create(
        {"name": name, "login": login, gfield: [Command.link(g.id) for g in groups]})


all_groups = ours("res.groups").filtered(lambda g: not g.share)
try:
    with env.cr.savepoint():
        everyone = try_user("try_user_all", "Try all groups", list(all_groups) + [env.ref("base.group_user")])
except Exception:
    everyone = None
for m in sorted(user_facing):
    if env[m]._transient or not env[m]._auto:
        continue
    if everyone is None or not env[m].with_user(everyone).has_access("create"):
        continue
    M = uenv[m]
    defaults = M.default_get(list(M._fields))
    vals = {n: value(f, 0) for n, f in M._fields.items() if f.required and f.store and not f.compute and n not in defaults}
    stage("admin creates " + m, lambda M=M, vals=vals: create(M, vals), deny_is_bug=True)

# 2b. A record created from a menu must show in that menu's list: a list filtered on a field the new record does not get
#     (the Assets list filters is_it_asset, a laptop created there is not one) loses it on save. Two of four builds of
#     one module had it; a user found it by hand. Lists filtered by the user or the open record are not checked.
from odoo.tools.safe_eval import safe_eval
for act in ours("ir.actions.act_window"):
    m = act.res_model
    if m not in env or env[m]._transient or not env[m]._auto or not act.domain or act.domain.strip() in ("[]", "") \
            or re.search(r"\b(uid|user|active_id|context|company_ids|allowed_company_ids)\b", act.domain) \
            or not re.search(r"\b(list|tree|kanban|form)\b", act.view_mode or ""):
        continue
    try:
        ctx = safe_eval(act.context or "{}", {"uid": env.uid, "context": {}, "active_id": False, "active_ids": []})
        dom = safe_eval(act.domain)
    except Exception:                                     # noqa: BLE001  (a domain try cannot read is not judged)
        continue
    if ctx.get("create") is False or everyone is None or not env[m].with_user(everyone).has_access("create"):
        continue
    def made_here(M=uenv[m].with_context(**{k: v for k, v in ctx.items() if k.startswith("default_")}), dom=dom, act=act):
        vals = {n: value(f, 0) for n, f in M._fields.items() if f.required and f.store and not f.compute
                and n not in M.default_get(list(M._fields))}
        try:
            with env.cr.savepoint():
                rec = create(M, vals)
        except (UserError, ValidationError):          # the module's own rule: fill what its rules check, once
            extra = rule_fill(M, vals, lambda c, d: record(c, 1, d), lambda f: value(f, 0))
            if not extra:
                raise
            rec = create(M, {**vals, **extra})
        if not M.search(dom + [("id", "=", rec.id)]):
            raise AssertionError(f"a {M._description or M._name} created from the menu '{act.name}' does not show in it: "
                                 f"its list keeps only {act.domain}, and the new record does not match. Give it that value "
                                 f"(a default_<field> in the action's context, or a default / compute on the field), or, when records are "
                                 f"not made from this menu, turn Create off there ('create': False in the action's context)")
    stage(f"create from the menu {act.name}", made_here)

# what a button or a job PRODUCED, not only whether it crashed (an empty paid quotation, staff
# reminders mailed to the customer: both passed as "no problems")
# priced documents only: a repair order or a transfer may rightly start empty (parts added later)
DOCS = {"sale.order": "order_line", "account.move": "invoice_line_ids", "purchase.order": "order_line"}
# the paid repair for an EXPIRED warranty must not be a repair.order with no parts (0.00); an in-warranty repair with
# no parts yet is normal core (the technician adds them), so only the expired walk counts it
EXPIRED_DOCS = {"repair.order": "move_ids"}
walking = {"label": None}

def _docs():
    return dict(DOCS, **(EXPIRED_DOCS if walking["label"] == "expired" else {}))

def last_ids():
    out = {}
    for m in _docs():
        if m in env:
            env.cr.execute('SELECT coalesce(max(id), 0) FROM "%s"' % env[m]._table)
            out[m] = env.cr.fetchone()[0]
    return out

def still_covered():
    """Aging the claim and its warranty by the same 3 years keeps
    'end date >= claim date', so the 'expired' record is still in warranty and its free repair has no parts (normal, not a finding).
    True when the walked record itself says it is still covered."""
    rec = walking.get("rec")
    if not rec or walking.get("label") != "expired":
        return False
    try:
        rec.invalidate_recordset()
        for n, f in rec._fields.items():
            if f.type == "boolean" and re.search(r"(in|under|within)_warranty|warranty_(valid|active|ok)|is_covered", n) and rec[n]:
                return True
    except Exception:                                     # noqa: BLE001
        return False
    return False

def empty_documents(before, what):
    env.flush_all()
    for m, lines in _docs().items():
        if m in EXPIRED_DOCS and still_covered():
            continue
        if m in env and lines in env[m]._fields:
            for d in env[m].sudo().search([("id", ">", before.get(m, 0))]):
                # a repair's price may sit on its quotation
                # (sale_order_id, repair.py), which core's own flow makes; only BOTH empty is an unpriced repair
                quote = d.sale_order_id if m == "repair.order" and "sale_order_id" in d._fields else None
                service = d.repair_service_line_ids if m == "repair.order" and "repair_service_line_ids" in d._fields else None
                # or a priced quotation the same press made on its own (claim.quotation_id, a service line)
                new_quote = m == "repair.order" and "sale.order" in env and env["sale.order"].sudo().search_count(
                    [("id", ">", before.get("sale.order", 0)), ("order_line", "!=", False)])
                if not d[lines] and not (quote and quote.order_line) and not service and not new_quote:
                    outcomes.append("%s created %s %s with no lines (amount 0): where do its lines and prices come "
                                    "from?" % (what, m, d.display_name))

def checked_press(rec, meth, u, what):
    before = last_ids()
    res = getattr(rec.with_user(u), meth)()
    empty_documents(before, what)
    return res

# 3. A normal user of each of the module's groups presses the buttons that group can see
pressed = 0
for g in ours("res.groups").filtered(lambda g: not g.share)[:3]:
    try:
        with env.cr.savepoint():
            u = try_user("try_user_%s" % g.id, "Try " + g.name, [g, env.ref("base.group_user")])
    except Exception:
        continue
    for model, meth, bgroups in sorted(buttons):
        if pressed >= 40 or model not in env or not env[model].with_user(u).has_access("read"):
            continue                                      # this user never sees that screen
        wanted = [x.strip() for x in bgroups.split(",") if x.strip() and not x.strip().startswith("!")]
        if wanted and not any(u.has_group(x) for x in wanted):
            continue                                      # the button is hidden for this user
        rec = record(model)
        if not rec or not hasattr(rec, meth) or not rec.with_user(u).has_access("read"):
            continue                                      # a record this user cannot see (record rules)
        pressed += 1
        what = "button %s.%s as %s" % (model, meth, g.name)
        stage(what, lambda rec=rec, meth=meth, u=u, what=what: checked_press(rec, meth, u, what), deny_is_bug=True)

# 4. Scheduled jobs on records old enough to qualify (dates moved 40 days back), and how many records each touched
def backdate():
    for m in own_models:
        M = env[m]
        if M._transient or not M._auto:
            continue
        # only real date / timestamp columns: a company_dependent Date is jsonb ("jsonb - interval"
        # would fail in try's own SQL and read as the module's cron failing)
        env.cr.execute("SELECT column_name FROM information_schema.columns WHERE table_name = %s AND data_type IN "
                       "('date', 'timestamp without time zone')", [M._table])
        dated = {r[0] for r in env.cr.fetchall()}
        # create_date / write_date only where the table has them (_log_access = False: neither, a tombstone log)
        cols = [f.name for f in M._fields.values() if f.store and f.type in ("date", "datetime") and not f.compute
                and f.name in dated and f.name not in ("create_date", "write_date")] + \
            [c for c in ("create_date", "write_date") if c in dated]
        if cols:
            env.cr.execute('UPDATE "%s" SET %s' % (M._table, ", ".join('"%s" = "%s" - interval \'40 days\'' % (c, c) for c in cols)))
    env.invalidate_all()

# A job acts on the records its search() selects (a loan that is lent and past its due date): a record left in its
# default state (draft) gives "changed nothing" on a correct job. Read the domain from the job's code and the methods
# it calls, and bring one record into it before the run.
SEARCHES = ("search", "search_count", "search_read", "search_fetch", "_search", "filtered_domain")
TODAY = "<today>"                                         # a value the code computes (today, now, the company...)

def domain_leaves(dom):
    """[(field, operator, value)] that select records: '&' keeps both sides, '|' the first one, '!' none."""
    items = list(dom.elts)
    def term():
        n = items.pop(0)
        if isinstance(n, ast.Constant) and n.value in ("&", "|", "!"):
            first = term() if items else []
            if n.value == "!":
                return []
            second = term() if items else []
            return first + second if n.value == "&" else first
        if isinstance(n, (ast.Tuple, ast.List)) and len(n.elts) == 3 and all(
                isinstance(e, ast.Constant) and isinstance(e.value, str) for e in n.elts[:2]):
            try:
                val = ast.literal_eval(n.elts[2])
            except Exception:                         # noqa: BLE001 a computed value: today, self.env.company...
                val = TODAY
            return [(n.elts[0].value, n.elts[1].value, val)]
        return []
    out = []
    while items:
        out += term()
    return out

def searched_model(node, model):
    """self.env['x.y'].sudo().search -> 'x.y'; self.search / model.search -> the job's own model."""
    while True:
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
            return node.slice.value
        if isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, (ast.Attribute, ast.Subscript)):
            node = node.value
        else:
            return model

def job_domain(code, model, source, depth=0):
    """-> (model, leaves) of the first search the code makes, following model.x() / self.x() calls two deep
    (source(model, name) -> that method's source or None); None when no literal domain is found."""
    try:
        tree = ast.parse(textwrap.dedent(code or ""))
    except SyntaxError:
        return None
    lists = {n.targets[0].id: n.value for n in ast.walk(tree) if isinstance(n, ast.Assign) and len(n.targets) == 1
             and isinstance(n.targets[0], ast.Name) and isinstance(n.value, ast.List)}       # domain = [...]; search(domain)
    calls = sorted((n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)),
                   key=lambda n: (n.lineno, n.col_offset))
    for n in calls:
        if n.func.attr in SEARCHES:
            dom = n.args[0] if n.args else next((k.value for k in n.keywords if k.arg == "domain"), None)
            dom = lists.get(dom.id) if isinstance(dom, ast.Name) else dom
            leaves = domain_leaves(dom) if isinstance(dom, ast.List) else []
            if leaves:
                return searched_model(n.func.value, model), leaves
    for n in calls if depth < 2 else []:
        if isinstance(n.func.value, ast.Name) and n.func.value.id in ("model", "self", "records"):
            found = job_domain(source(model, n.func.attr), model, source, depth + 1)
            if found:
                return found
    return None

class _Skip(Exception):
    pass

def wanted(f, op, val):
    """The value field f needs so that (f, op, val) selects the record; _Skip when try cannot tell."""
    if f.type in ("date", "datetime") and op in ("<", "<=", ">", ">=", "=") and val == TODAY:
        now = fields.Date.today() if f.type == "date" else fields.Datetime.now()
        return now if op == "=" else now + timedelta(days=-40 if op in ("<", "<=") else 1)
    if val == TODAY:
        raise _Skip
    if f.type == "boolean" and op in ("=", "!="):
        return bool(val) == (op == "=")
    if f.type == "selection" and op in ("!=", "not in"):
        bad = val if isinstance(val, (list, tuple)) else [val]
        other = [v for v in (f.get_values(env) or []) if v not in bad]
        if other:
            return other[0]
    elif f.type == "many2one" and op == "!=" and val is False:
        if record(f.comodel_name):
            return record(f.comodel_name).id
    elif op in ("=", "in") and (not isinstance(val, (list, tuple)) or val):
        return val[0] if isinstance(val, (list, tuple)) else val
    raise _Skip

def method_source(model, name):
    try:
        return inspect.getsource(getattr(type(env[model]), name))
    except (AttributeError, KeyError, OSError, TypeError):
        return None

def ready_for_job(c):
    """Bring one record into the job's domain, by the module's own button when one leads there, else by write().
    -> {"model", "set": [what was set], "rec"} or None when the domain cannot be read."""
    found = job_domain(c.code if c.state == "code" else "", c.model_id.model, method_source)
    if not found or found[0] not in env:
        return None
    model, leaves = found
    rec = record(model)
    if not rec:
        return None
    rec = rec[:1].sudo()
    vals, done = {}, {}
    for name, op, val in leaves:
        f = rec._fields.get(name)
        if f is None or not f.store:
            continue
        try:
            vals[name] = wanted(f, op, val)
            done[name] = "%s %s %s" % (name, op, "today" if val == TODAY else val)
        except _Skip:
            pass
    if not vals:
        return None
    if any(rec._fields[n].type == "selection" and rec[n] != v for n, v in vals.items()):
        try:                                              # the buttons start where a new record starts (draft); the
            with env.cr.savepoint():                      # one try clicked on may already be past that state
                rec = rec.copy()
        except Exception:                                 # noqa: BLE001 (a unique field): the record itself
            rec.invalidate_recordset()
    for name in [n for n in vals if rec._fields[n].type == "selection" and rec[n] != vals[n]]:
        for bmodel, meth, _g in sorted(buttons):
            if bmodel != model or not hasattr(rec, meth):
                continue
            try:
                with env.cr.savepoint():
                    getattr(rec, meth)()
                    rec.invalidate_recordset()
                    if rec[name] != vals[name]:
                        raise _Skip
                done[name] += " (by %s)" % meth
                vals.pop(name)
                break
            except Exception:                             # noqa: BLE001 a button that does not lead there
                rec.invalidate_recordset()
    try:
        with env.cr.savepoint():
            rec.write(vals)
    except Exception as e:                                # noqa: BLE001
        done["write"] = "could not write %s: %s" % (", ".join(vals), str(e)[:80])
    # what try itself wrote must not count as the job's work (touched counts this hour's writes)
    for m in own_models:
        if not env[m]._transient and env[m]._auto and env[m]._log_access:
            env.cr.execute('UPDATE "%s" SET write_date = write_date - interval \'40 days\' WHERE write_date >= '
                           'now() - interval \'1 hour\'' % env[m]._table)
    env.invalidate_all()
    return {"model": model, "set": list(done.values()), "rec": rec}

def snapshot(rec):
    rec.invalidate_recordset()
    # access_token: portal.mixin makes it on first use (an activity's link), not the job
    return {n: rec[n] for n, f in rec._fields.items() if f.store and n not in ("write_date", "write_uid", "access_token") and f.type in
            ("selection", "boolean", "date", "datetime", "char", "integer", "float", "monetary", "many2one")}

class JobTimeoutError(Exception):
    pass

def run_limited(name, run, limit):
    """run() within `limit` seconds: a statement timeout on the cursor (a long query or a lock wait, which a Python
    alarm cannot break while psycopg2 waits) and an alarm a little later for Python that loops. Defined here, above
    the cron loop below that calls it (this script runs top to bottom)."""
    import signal
    from psycopg2.errors import QueryCanceled
    said = "scheduled job '%s' did not finish in %d s: " % (name, limit)
    def ring(*_a):
        raise JobTimeoutError(said + "still running its Python code")
    env.cr.execute("SHOW statement_timeout")
    before = env.cr.fetchone()[0]
    env.cr.execute("SET statement_timeout = %s", ["%ds" % limit])
    old = signal.signal(signal.SIGALRM, ring)
    signal.alarm(limit + 5)
    try:
        run()
    except QueryCanceled as e:
        sql = " ".join((getattr(e.cursor, "query", None) or b"").decode(errors="replace").split())[:120]
        ctx = " ".join((getattr(e.diag, "context", None) or "").split())
        raise JobTimeoutError(said + "one SQL statement still running (%s)%s" % (
            sql or "?", ", waiting for a row another transaction holds: " + ctx if "tuple" in ctx else "")) from e
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
    env.cr.execute("SET statement_timeout = %s", [before])     # a failed run: the stage's savepoint undoes the SET

def counted_run(c):
    for m in own_models:
        if not env[m]._transient:
            record(m)                                     # at least one record of each model
    backdate()
    job = ready_for_job(c)
    shot = snapshot(job["rec"]) if job else {}
    act0 = env["mail.activity"].sudo().search([], order="id desc", limit=1).id or 0 if "mail.activity" in env else 0
    # a database without mail (base + web only): no mail_message table (try read it on every database)
    has_mail = "mail.message" in env
    if has_mail:
        env.cr.execute("SELECT max(id) FROM mail_message")
    msg0 = (env.cr.fetchone()[0] or 0) if has_mail else 0
    before = last_ids()
    # a job may commit per record (ir.cron._commit_progress, as Odoo asks: it "just commits" outside a cron run,
    # ir_cron.py:886); inside try's savepoint that raises "Pending savepoints not released" on a
    # correct job. The copy is thrown away: a commit is a no-op here
    from unittest.mock import patch as _patch
    with _patch.object(env.cr, "commit", lambda: None):
        run_limited(c.name, lambda: (c.ir_actions_server_id.with_user(c.user_id).run(), env.flush_all()), JOB_LIMIT)
    empty_documents(before, "scheduled job '%s'" % c.name)
    # who the job's messages reached: a reminder / escalation that reaches only customers is mis-addressed
    for msg in (env["mail.message"].sudo().search([("id", ">", msg0), ("message_type", "!=", "notification")]) if has_mail else []):
        partners = msg.partner_ids | env["mail.mail"].sudo().search([("mail_message_id", "=", msg.id)]).recipient_ids
        text = "%s %s" % (msg.subject or "", msg.body or "")
        staff = partners.filtered(lambda p: p.user_ids and not all(u.share for u in p.user_ids))
        if partners and not staff and re.search(r"(?i)remind|escalat|overdue|late|follow[- ]?up|deadline", text):
            outcomes.append("scheduled job '%s' sent '%s' only to %s (customers, no staff): check its recipients "
                            "(mail.template use_default_to, partner_ids)" % (c.name, (msg.subject or text)[:60].strip(),
                                                                           ", ".join(partners.mapped("display_name"))[:80]))
    n = 0
    for m in own_models:
        M = env[m]
        if not M._transient and M._auto and M._log_access:
            env.cr.execute('SELECT count(*) FROM "%s" WHERE write_date >= now() - interval \'1 hour\'' % M._table)
            n += env.cr.fetchone()[0]
    if has_mail:
        env.cr.execute("SELECT count(*) FROM mail_message WHERE id > %s", [msg0])
    touched[c.name] = n + (env.cr.fetchone()[0] if has_mail else 0)
    if job:
        after = snapshot(job["rec"])
        show = lambda v: v.display_name if hasattr(v, "display_name") else str(v)  # noqa: E731
        jobs[c.name] = {"model": job["model"], "set": job["set"],
                        "changed": ["%s %s -> %s" % (n, show(v), show(after[n])) for n, v in shot.items() if after.get(n) != v]}
        acts = env["mail.activity"].sudo().search_count([("id", ">", act0)]) if "mail.activity" in env else 0
        if acts:
            jobs[c.name]["changed"].append("new activities: %d" % acts)

for c in (ours("ir.cron") if RUN_CRONS else []):
    stage("cron " + c.name, lambda c=c: counted_run(c))

# ── 5. press twice (try steps): a close / batch / wizard button pressed again by the lowest group that sees
# it. Examples: a month close that takes a new number and drops the typed note on the second close, or "not allowed
# to delete" for the accountant (the first close had no drafts to delete). Everything here is rolled back. ──
class _Undo(Exception):
    pass

TYPED = "TRYTYPED"
closure = lambda u: u.all_group_ids if "all_group_ids" in u._fields else u[gfield]  # noqa: E731
group_users = env["res.users"].search([("login", "=like", "try\\_user\\_%"), ("login", "!=", "try_user_all")])

def ids_now():
    out = {}
    for m in own_models:
        if not env[m]._transient and env[m]._auto:
            env.cr.execute('SELECT id FROM "%s"' % env[m]._table)
            out[m] = {r[0] for r in env.cr.fetchall()}
    return out

def numbers(m, ids):
    f = env[m]._fields.get("name")
    return sorted(str(n) for n in env[m].browse(sorted(ids)).exists().mapped("name")) if f and f.type == "char" else []

def type_into(m, ids):
    """what a user writes on the made records between the presses (a note) -> the fields that took it"""
    done = []
    for n, f in env[m]._fields.items():
        if f.type in ("char", "text", "html") and f.store and not f.compute and not f.related and not f.readonly \
                and n not in ("name", "access_token", "access_url", "email", "phone", "website_url"):
            try:
                with env.cr.savepoint():
                    env[m].browse(sorted(ids)).write({n: TYPED})
                done.append(n)
            except Exception:
                pass
    return done

def lowest_user(model, bgroups):
    wanted = [x.strip() for x in bgroups.split(",") if x.strip() and not x.strip().startswith("!")]
    seen = [u for u in group_users if env[model].with_user(u).has_access("read")
            and (not wanted or any(u.has_group(x) for x in wanted))]
    return min(seen, key=lambda u: (len(closure(u)), u.id)) if seen else None

def press_twice(model, meth, u):
    M = env[model].with_user(u)
    gname = ", ".join((u[gfield] & ours("res.groups")).mapped("name")) or u.name
    if M._transient:                                      # the user opens the wizard (its defaults) and presses
        try:
            defaults = M.default_get(list(M._fields))
        except (UserError, ValidationError):              # it refuses to open with nothing selected: its guard,
            raise _Undo                                   # not a crash of the module (Create RFQs with no suggestion)
        rec = create(M, {n: value(f, 0) for n, f in M._fields.items()
                         if f.required and f.store and not f.compute and n not in defaults})
    else:
        rec = record(model).with_user(u)
        if not rec or not rec.has_access("read"):
            raise _Undo
    if not hasattr(rec, meth):
        raise _Undo
    before = ids_now()
    try:
        with env.cr.savepoint():
            getattr(rec, meth)()                          # the first press: stage 3 owns its errors
    except AccessError:
        if M._transient:                                  # stage 3 cannot open a wizard the admin made: say it here
            stage("button %s.%s as %s" % (model, meth, gname), lambda: getattr(rec, meth)(), deny_is_bug=True)
        raise _Undo
    except Exception:
        raise _Undo
    env.flush_all()
    mid = ids_now()
    made = {m: mid[m] - before.get(m, set()) for m in mid if mid[m] - before.get(m, set())}
    if not made and not M._transient:
        raise _Undo                                       # made nothing: not a batch / close button
    nums = {m: numbers(m, ids) for m, ids in made.items()}
    typed = {m: type_into(m, ids) for m, ids in made.items()}
    what = "pressed twice: %s.%s as %s" % (model, meth, gname)
    if stage(what, lambda: getattr(rec, meth)(), deny_is_bug=True):
        env.flush_all()
        after = ids_now()
        for m, ids in made.items():
            gone, new = ids - after.get(m, set()), after.get(m, set()) - mid.get(m, set())
            renamed = numbers(m, new if gone else ids) if nums[m] and (new or not gone) else nums[m]
            lost = [f for f in typed[m] if not env[m].search_count([(f, "ilike", TYPED)])]
            if renamed != nums[m] or lost:
                outcomes.append("%s: %s%s%s: a rerun must keep the numbers and what users typed (update the "
                                "records in place, or carry name and user fields over)" % (
                                    what, "it deleted the %d %s the first press made and created new ones; " % (len(gone), m)
                                    if gone and new else "",
                                    "the number changed (%s became %s)" % (", ".join(nums[m][:2]), ", ".join(renamed[:2]))
                                    if renamed != nums[m] else "",
                                    ("; " if renamed != nums[m] else "") + "what was typed in %s is gone" % ", ".join(lost)
                                    if lost else ""))
    raise _Undo

twice = 0
for model, meth, bgroups in sorted(buttons):
    u = lowest_user(model, bgroups) if model in env and twice < 12 else None
    if u:
        twice += 1
        kept = dict(rec_cache)
        try:
            with env.cr.savepoint():
                press_twice(model, meth, u)
        except Exception:                                 # _Undo or a setup failure: nothing stays
            pass
        rec_cache.clear()
        rec_cache.update(kept)                            # records made in there are rolled back

# ── 6. an employee of the core app, with NONE of the module's groups, opens the core screens the module extends
# (example: the lead form crashes for every salesman when a count reads the module's model without sudo) ──
mod_groups = ours("res.groups")
admins = env.ref("base.group_system") | env.ref("base.group_erp_manager")

def core_group(model):
    """the lowest internal group that may read the model and is not the module's (sales salesman for crm.lead)"""
    acl = env["ir.model.access"].search([("model_id.model", "=", model), ("perm_read", "=", True)])
    gs = acl.mapped("group_id").filtered(lambda g: not g.share and g not in mod_groups and g not in admins)
    size = lambda g: len(g.all_implied_ids if "all_implied_ids" in g._fields else g | g.trans_implied_ids)  # noqa: E731
    return min(gs, key=lambda g: (size(g), g.id)) if gs else None

def open_as(u, model, root):
    M = env[model].with_user(u)
    arch = M.get_views([(root.id, root.type)])["views"][root.type]["arch"]
    names = sorted({f.get("name") for f in etree.fromstring(arch).iter("field")} & set(M._fields))
    rec = M.search([], limit=1)
    if rec:
        rec.read(names)                                   # what the screen computes and shows, as this user

staff, opened = {}, set()
for v in views:
    root = v
    while root.mode != "primary" and root.inherit_id:
        root = root.inherit_id
    m = v.model
    if root.type not in ("form", "tree", "list", "kanban") or not v.inherit_id or m not in env or m in own_models \
            or m == "res.config.settings" or env[m]._transient or (m, root.id) in opened:
        continue
    g = core_group(m)
    if not g:
        continue
    if g.id not in staff:
        try:
            with env.cr.savepoint():
                staff[g.id] = try_user("try_staff_%s" % g.id, "Try " + g.name, [g, env.ref("base.group_user")])
        except Exception:
            staff[g.id] = None
    u = staff[g.id]
    if not u or closure(u) & mod_groups:                  # every user of that app gets the module's group: by design
        continue
    opened.add((m, root.id))
    stage("employee opens %s %s as %s" % (m, root.type, g.name), lambda u=u, m=m, root=root: open_as(u, m, root),
          deny_is_bug=True)

# ── 7. walk the decision path (pressing every button ONCE, in name order, on one 'new' record makes each decision
# button hit its state guard, so a branch such as an expired claim's paid quotation never runs). On a new record of each main model the forward buttons are pressed in rounds until none more can run;
# then once more on a new record whose own date fields are 3 years back (expired, overdue). Rolled back. ──
BACKWARD = re.compile(r"cancel|reject|refus|draft|reset|archive|unlink|delete|back|undo|reopen|^action_view|"
                      r"^action_open|^action_show|print|preview|test|send|mail|share")
walk_notes = []

def fresh(m, u):
    M = env[m].with_user(u)
    try:
        defaults = M.default_get(list(M._fields))
    except (UserError, ValidationError):                  # the module refuses a new record here: its own rule
        raise _Undo
    return create(M, {n: value(f, 0) for n, f in M._fields.items()
                      if f.required and f.store and not f.compute and n not in defaults})

def age(rec, days=1100, linked_only=False):
    """this record's own date fields (and those of the module's records it points to) `days` back"""
    # the records it points to too: a claim is 'expired' through its lot's warranty dates (fields the module added
    # to stock.lot); only date fields this module defines are moved
    targets = ([] if linked_only else [rec]) + [rec[n] for n, f in rec._fields.items() if f.type == "many2one" and f.store and rec[n]]
    for r in targets:
        mine = {d.name.split("__", 1)[-1] for d in data if d.model == "ir.model.fields"
                and d.name.startswith("field_%s__" % r._name.replace(".", "_"))}
        cols = [n for n, f in r._fields.items() if n in mine and f.store and f.type in ("date", "datetime") and not f.compute]
        if cols:
            env.cr.execute('UPDATE "%s" SET %s WHERE id = %%s' % (r._table, ", ".join(
                '"%s" = coalesce("%s", now()) - interval \'%d days\'' % (c, c, days) for c in cols)), [r.id])
    env.invalidate_all()

def walk(m, u, label):
    walking["label"] = label
    rec = fresh(m, u)
    walking["rec"] = rec
    if label == "expired":
        age(rec)
        if still_covered():                           # dates compared to each other moved together: push the
            age(rec, linked_only=True)                # warranty records further back than the claim
    todo = sorted({meth for mm, meth, _g in buttons if mm == m and hasattr(rec, meth) and not BACKWARD.search(meth)})
    done, refused = [], {}
    for _round in range(5):
        moved = False
        for meth in todo:
            if meth in done:
                continue
            try:
                with env.cr.savepoint():
                    checked_press(rec, meth, u, "button %s.%s on a %s record (decision path)" % (m, meth, label))
                done.append(meth)
                refused.pop(meth, None)                   # it ran in a later round: not "never ran"
                moved = True
            except AccessError as e:
                refused[meth] = " ".join(str(e).split())[:70]
            except Exception as e:                        # noqa: BLE001 (crashes are stage 3's to report)
                refused[meth] = " ".join(str(e).split())[:70]
        if not moved:
            break
    walking["label"] = None
    return todo, done, refused

walker = everyone or env.ref("base.user_admin")
for m in sorted(user_facing)[:2]:
    if env[m]._transient or not env[m]._auto or not env[m].with_user(walker).has_access("create"):
        continue
    for label in ("new", "expired"):
        todo, done, refused = [], [], []
        try:
            with env.cr.savepoint():
                todo, done, refused = walk(m, walker, label)
                raise _Undo
        except _Undo:
            if todo:
                walk_notes.append("%s, %s record: %d of %d forward buttons ran (%s)%s" % (
                    m, label, len(done), len(todo), ", ".join(done) or "none",
                    "; never ran: " + "; ".join("%s (%s)" % kv for kv in sorted(refused.items())[:4]) if refused else ""))
        except Exception as e:                            # noqa: BLE001 (no record could be made: stage 2 reports it)
            walk_notes.append("%s, %s record: could not be created (%s)" % (m, label, " ".join(str(e).split())[:90]))
out.append(["decision path", "note", " | ".join(walk_notes)])


def view_fields(act, M):
    """The fields the web client reads: those of the action's first two views as this user gets them (get_view drops
    the nodes of groups the user is not in). Reading all fields failed on core res.users (totp_secret) for anyone.
    The views are the action's own (act.views: view_ids, then view_id, as the web client opens them): an action with
    its own form was reported for the fields of the model's default form."""
    names = []
    views = [tuple(v) for v in (act.views or [])] or [(False, t.strip()) for t in (act.view_mode or "list").split(",")]
    for view_id, vtype in views[:2]:
        try:
            arch = M.get_view(view_id or None, vtype)["arch"]
        except Exception:                                 # noqa: BLE001 (a view type the model has none of)
            continue
        names += [n for n in re.findall(r'<field\b[^>]*?\bname="(\w+)"', arch) if n in M._fields and n not in names]
    return names or None

def open_menu(act, M, dom):
    """An AccessError on a menu may have no line of the module in it (the read of a computed field), which is hard to
    trace. Name the field(s) whose read fails for this user."""
    fields_ = view_fields(act, M)
    try:
        with env.cr.savepoint():
            return M.search_read(dom, fields_, limit=5)
    except AccessError as e:
        recs, bad = M.search(dom, limit=5), []
        for name in fields_ or list(M._fields):
            f = M._fields[name]
            try:
                with env.cr.savepoint():
                    env.invalidate_all()
                    recs.read([name])
            except AccessError:
                how = "related %s" % (f.related if isinstance(f.related, str) else ".".join(f.related)) if f.related else "compute %s" % f.compute if isinstance(f.compute, str) else ""
                bad.append("%s (%s)" % (name, how) if how else name)
        if not bad:
            raise
        raise AccessError("%s Reading field %s of %s fails for this user: compute it with sudo() if the user may see "
                          "the value, or give the field groups= of who may" % (str(e).splitlines()[0], ", ".join(bad[:4]), M._name)) from None

# ── 8. who reaches what (e.g. an accounting Administrator who sees no menu of the module, a service agent who cannot
# read the invoices its refund needs). Every menu of the module, as a user with ONLY one role: each group of the
# module, and the usual roles of the core apps it builds on. A menu a role sees but whose list raises AccessError is a
# bug; which roles see which menu is a lead to hold against the request (not a verdict). Rolled back. ──
from odoo.tools.safe_eval import safe_eval
CORE_ROLES = ("base.group_user", "sales_team.group_sale_salesman", "sales_team.group_sale_manager",
              "account.group_account_invoice", "account.group_account_readonly", "account.group_account_manager",
              "stock.group_stock_user", "stock.group_stock_manager", "hr.group_hr_user", "project.group_project_user")
roles = list(mod_groups.filtered(lambda g: not g.share)) + [g for g in (env.ref(x, False) for x in CORE_ROLES) if g]
menus = ours("ir.ui.menu").filtered(lambda m: m.action and m.action._name == "ir.actions.act_window"
                                    and m.action.res_model in env)
seen_by = {m.id: [] for m in menus}
for g in roles[:14] if menus else []:
    try:
        with env.cr.savepoint():
            u = try_user("try_role_%s" % g.id, "Try role " + g.name, list({g, env.ref("base.group_user")}))
            # _visible_menu_ids keeps a leaf "visible" even when its app root is hidden from the user (it stops at
            # the first hidden parent): reachable = the menu AND every parent up to the root (e.g.
            # a menu under Invoicing, which salespeople cannot open)
            seen = set(env["ir.ui.menu"].with_user(u)._visible_menu_ids())
            def reachable(m):
                while m:
                    if m.id not in seen:
                        return False
                    m = m.parent_id
                return True
            visible = {m.id for m in menus if reachable(m)}
            for m in menus.filtered(lambda m: m.id in visible):
                seen_by[m.id].append(g.display_name)
                act = m.action
                dom = act.domain or "[]"
                stage("%s opens menu %s" % (g.display_name, m.complete_name),
                      lambda u=u, act=act, dom=dom: open_menu(act, env[act.res_model].with_user(u).with_context(
                          **(safe_eval(act.context or "{}", {"uid": u.id, "user": u}) if isinstance(act.context, str) else {})
                      ), safe_eval(dom, {"uid": u.id, "user": u}) if isinstance(dom, str) else dom), deny_is_bug=True)
            raise _Undo
    except _Undo:
        pass
    except Exception as e:                                # noqa: BLE001 (a role that cannot be made is not the module's)
        seen_by.setdefault("errors", []).append("%s: %s" % (g.display_name, " ".join(str(e).split())[:80]))
def _nobody(m):
    # a menu for system administrators (the Settings pattern of core apps) is normal, not a gap: say who it is for
    sysg = env.ref("base.group_system", raise_if_not_found=False)
    gfield = "group_ids" if "group_ids" in m._fields else "groups_id"
    if sysg and sysg in m[gfield]:
        return "administrators only (Settings, as in core apps)"
    return "no role of the module (admins only)"
out.append(["who reaches what", "note", " | ".join(
    "%s: %s" % (m.complete_name, ", ".join(seen_by[m.id]) or _nobody(m)) for m in menus[:12])])

# ── 9. what each role may do with each model of the module (never give a user access wrongly: e.g. salespeople who
# read every other salesperson's rate, a portal user who creates claims on serials it does not own, an accounting
# admin with no access at all). One user per role (the roles above
# plus a portal customer): r c w d it may do on each model, and how many of ALL records it sees. Rolled back. ──
audit = []
portal_group = env.ref("base.group_portal", False)
for g in (roles[:14] + ([portal_group] if portal_group else [])) if own_models else []:
    try:
        with env.cr.savepoint():
            share = g == portal_group
            u = try_user("try_audit_%s" % g.id, "Try audit " + g.name, [g] if share else list({g, env.ref("base.group_user")}))
            if share and not u.partner_id.parent_id:
                u.partner_id.parent_id = env["res.partner"].create({"name": "Try Audit Customer", "is_company": True})
            parts = []
            for m in sorted(own_models):
                if env[m]._transient or not env[m]._auto:
                    continue
                M = env[m].with_user(u)
                ops = "".join(c for c, op in (("r", "read"), ("c", "create"), ("w", "write"), ("d", "unlink"))
                              if M.has_access(op))
                if ops:
                    seen = M.search_count([]) if "r" in ops else 0
                    total = env[m].sudo().search_count([])
                    # why it sees fewer: its companies, or a rule / domain row (an agent could not tell which and
                    # called "accounting sees 3 of 10" as designed without checking)
                    why = ""
                    if "r" in ops and seen < total:
                        if m == "res.company":
                            why = " (the other %d are companies this user is not in)" % (total - seen) \
                                if seen == len(u.company_ids) else " (a rule hides %d)" % (total - seen)
                        elif "company_id" in env[m]._fields and env[m]._fields["company_id"].store:
                            mine = env[m].sudo().search_count([("company_id", "in", u.company_ids.ids + [False])])
                            why = (" (the other %d are in companies this user is not in)" % (total - seen) if seen == mine
                                   else " (a rule or a domain row hides %d)" % (mine - seen))
                        else:
                            why = " (a rule or a domain row hides %d)" % (total - seen)
                        why = (" SEES NONE" if not seen else "") + why
                    parts.append("%s %s %d/%d%s" % (m, ops, seen, total, why))
            if parts:
                audit.append("%s: %s" % (g.display_name, ", ".join(parts)))
            raise _Undo
    except _Undo:
        pass
    except Exception as e:                                # noqa: BLE001 (a role that cannot be made is not the module's)
        audit.append("%s: could not be checked (%s)" % (g.display_name, " ".join(str(e).split())[:60]))
out.append(["what each role may do", "note", " | ".join(audit)[:1800]])

# ── 10. a company setting rewrites closed records: a stored compute that depends on company_id.<setting>
# (Settings > loan days 14 to 21 moves the due date of every RETURNED loan). Each setting the module adds to
# res.company that such a compute depends on is changed while a record sits in its last state; a stored value that
# moves is a problem (verify_traps4.py setting-recompute says it from the code). Rolled back. ──
co_settings = {f.name for f in ours("ir.model.fields") if f.model == "res.company" and f.store and not f.compute
               and not f.related and f.ttype in ("integer", "float", "boolean", "date", "many2one")}
def bumped(co, name):
    f, old = co._fields[name], co[name]
    if f.type == "many2one":
        return env[f.comodel_name].search([("id", "!=", old.id)], limit=1).id or False
    return not old if f.type == "boolean" else fields.Date.add(old or fields.Date.today(), days=7) \
        if f.type == "date" else (old or 0) + 7
def company_path(M, dep):
    """'company_id.loan_days' -> 'company_id' when it ends on a module setting of res.company, else None."""
    parts, T = dep.split("."), M
    for p in parts[:-1]:
        pf = T._fields.get(p)
        if pf is None or not pf.comodel_name:
            return None
        T = env[pf.comodel_name]
    return ".".join(parts[:-1]) if T._name == "res.company" and parts[-1] in co_settings and len(parts) > 1 else None
for m in own_models if co_settings else []:
    M = env[m]
    sf = M._fields.get("state")
    if M._transient or sf is None or sf.type != "selection":
        continue
    for fname, f in M._fields.items():
        for dep in (M.pool.field_depends.get(f, ()) if f.store and f.compute else ()):
            path = company_path(M, dep)
            rec = record(m)[:1].sudo() if path else None
            if not rec:
                continue
            closed = (sf.get_values(env) or [None])[-1]
            try:
                with env.cr.savepoint():
                    rec.write({"state": closed})
                    env.add_to_compute(f, rec)            # a back-dated record: its value from the setting as it is
                    env.flush_all()
                    co, before = rec.mapped(path)[:1], rec[fname]
                    setting = dep.rsplit(".", 1)[1]
                    old = co[setting]
                    co.write({setting: bumped(co, setting)})
                    env.flush_all()
                    if rec[fname] != before:
                        outcomes.append("changing the company setting %s (%s to %s) rewrote %s.%s of a record in state "
                                        "'%s' (%s to %s): every existing record moves, closed ones included. Drop '%s' "
                                        "from @api.depends and read the setting inside the compute, or set it in "
                                        "create() / an onchange" % (setting, old, co[setting], m, fname, closed,
                                                                    before, rec[fname], dep))
                    raise _Undo
            except _Undo:
                pass
            except Exception:                             # noqa: BLE001 (the state or setting cannot be written here)
                pass

# ── 11. role walk: the menus of the module each of its own roles reaches, parents included ("Loan Manager: the menu
# Configuration" while its only child needs Administration / Settings: Odoo hides a menu with no visible child, so the
# manager has no Configuration). A module menu that none of the module's roles reaches, only an admin, is named: hold
# it against the request (a menu the user gave to a role must be in that role's list). Rolled back. ──
all_menus = ours("ir.ui.menu")
mgfield = "group_ids" if "group_ids" in env["ir.ui.menu"]._fields else "groups_id"
walked, admin_only = [], []
own_roles = list(mod_groups.filtered(lambda g: not g.share))
# a core role the module gives its menus to (Accounting / Administrator for an approve menu) is a role of the module
# too: walked only its own groups, try said such a menu was "seen by no role, only by admins"
sysg_ = env.ref("base.group_system", raise_if_not_found=False)
own_roles += [g for g in all_menus.mapped(mgfield) if not g.share and g not in own_roles and g != sysg_]
for g in own_roles[:8] if all_menus else []:
    try:
        with env.cr.savepoint():
            u = try_user("try_walk_%s" % g.id, "Try walk " + g.name, list({g, env.ref("base.group_user")}))
            seen = set(env["ir.ui.menu"].with_user(u)._visible_menu_ids())
            def reaches(m):
                while m:
                    if m.id not in seen:
                        return False
                    m = m.parent_id
                return True
            mine = all_menus.filtered(reaches)
            walked.append((g, mine))
            raise _Undo
    except _Undo:
        pass
    except Exception:                                     # noqa: BLE001 (a role that cannot be made is not the module's)
        pass
if walked:
    reached = set().union(*(set(m.ids) for _g, m in walked))
    admin_seen = set(uenv["ir.ui.menu"]._visible_menu_ids())
    admin_only = all_menus.filtered(lambda m: m.id not in reached and m.id in admin_seen)
    admin_only = admin_only.filtered(lambda m: m.parent_id not in admin_only)      # the topmost one says it
    # in the module's own app only: a menu added under core Settings / Technical is for admins by design
    top = lambda m: m if not m.parent_id else top(m.parent_id)                     # noqa: E731
    admin_only = admin_only.filtered(lambda m: top(m) in all_menus)
    # a menu that itself asks for the system administrators (the Settings pattern of core apps) is meant for them
    sysg = env.ref("base.group_system", raise_if_not_found=False)
    admin_only = admin_only.filtered(lambda m: not sysg or sysg not in m[mgfield])
for m in admin_only[:5]:
    kids = m.child_id.filtered(lambda c: c in all_menus)
    need = ", ".join(sorted({x.display_name for c in kids for x in c[mgfield]})) if kids else ""
    outcomes.append("menu %s is seen by no role of the module (%s), only by admins%s: if the request gives it to one "
                    "of these roles (a Configuration menu for the manager), that role cannot reach it; give the menu "
                    "and its children the role's group" % (m.complete_name, ", ".join(g.display_name for g, _m in walked),
                                                           " (its children need %s)" % need if need else ""))

# ── 8. a wizard opened the way the user opens it | G1 ──
# The buttons above open a wizard EMPTY (no active_id, no default_*): "Please select at least one asset" passed as a
# fine refusal and the real assign / return / repair flows never ran. Here the button that launches the wizard is
# pressed on a record where it shows, the wizard opens with the context the web client gives it (the button's context,
# active_model / active_id / active_ids, the action's context) in a Form: onchanges and web_save like the browser, so a
# readonly field without force_save is NOT sent. Empty required fields are filled, the wizard's own button pressed. A
# refusal there is a gap; a success stays, so a later wizard (return after assign) finds a record in its state.
try:
    from odoo.tests import Form
except ImportError:
    from odoo.tests.common import Form
from odoo import models
from odoo.tools.safe_eval import safe_eval


def field_values(rec, expr):
    vals = {}
    for n in set(re.findall(r"[A-Za-z_]\w*", expr or "")) & set(rec._fields):
        v = rec[n]
        vals[n] = (v.id if rec._fields[n].type == "many2one" else v.ids) if isinstance(v, models.BaseModel) else v
    return vals


def shows(rec, b):
    expr = b.get("invisible")
    if not expr:
        return True
    try:
        return not safe_eval(expr, {**field_values(rec, expr), "context": dict(env.context), "uid": env.uid,
                                    "context_today": fields.Date.context_today(rec)})
    except Exception:                                     # noqa: BLE001 an expression try cannot read: assume shown
        return True


def opened_action(model, b, rec):
    """The wizard action a user gets pressing b on rec, its context as the web client builds it, else None."""
    try:
        bctx = safe_eval(b.get("context") or "{}", {**field_values(rec, b.get("context")), "context": {},
                                                    "uid": env.uid, "active_id": rec.id})
    except Exception:                                     # noqa: BLE001
        bctx = {}
    name = b.get("name")
    if b.get("type") == "object":
        if not hasattr(rec, name):
            return None
        act = getattr(rec.with_context(bctx), name)()
    else:
        xid = re.match(r"%\(([\w.]+)\)d$", name or "")
        act = env["ir.actions.actions"]._for_xml_id(xid.group(1)) if xid else None
    if not isinstance(act, dict) or act.get("type") != "ir.actions.act_window" or act.get("res_id") \
            or act.get("res_model") not in env or not env[act["res_model"]]._transient:
        return None
    actx = act.get("context") or {}
    if isinstance(actx, str):
        actx = safe_eval(actx, {"active_id": rec.id, "active_ids": rec.ids, "active_model": model, "uid": env.uid,
                                "context": dict(bctx)})
    ctx = {k: v for k, v in env.context.items()}
    ctx.update(bctx, active_model=model, active_id=rec.id, active_ids=rec.ids)
    ctx.update(actx)
    view = act.get("view_id") or next((v for v, t in act.get("views") or [] if t == "form" and v), False)
    return act["res_model"], ctx, view[0] if isinstance(view, (list, tuple)) else view


def fill(form):
    for n, info in form._view["fields"].items():
        try:
            if form._values.get(n) or not form._get_modifier(n, "required") or form._get_modifier(n, "readonly") \
                    or form._get_modifier(n, "invisible"):
                continue
            if info["type"] == "many2one":
                r = record(info["relation"])
                if r:
                    setattr(form, n, r[:1])
            elif info["type"] == "selection":
                setattr(form, n, info["selection"][0][0])
            elif info["type"] in ("char", "text", "html"):        # a reason "of at least 10 characters" passes
                setattr(form, n, "Filled in by odoo-agent try")
            elif info["type"] in ("integer", "float", "monetary", "boolean", "date", "datetime"):
                setattr(form, n, value(env[form._record._name]._fields[n], 0))
        except Exception:                                 # noqa: BLE001 a field try cannot type into: save says it
            pass


launchers = []
for v in ours("ir.ui.view"):
    if v.type == "form" and v.model in env and not env[v.model]._transient:
        launchers += [(v.model, b) for b in etree.fromstring(v.arch_db.encode()).iter("button")
                      if b.get("type") in ("object", "action") and b.get("name")]
def unsent(form):
    """Fields the form shows with a value but does not send on save (readonly, no force_save): the wizard's code
    reads them EMPTY after a browser save (a previous holder filled by an onchange, an asset on a return line)."""
    forced = {x.get("name") for x in form._view["tree"].iter("field") if x.get("force_save") in ("1", "True", "true")}
    names = []
    for n in form._view["fields"]:
        try:
            if n != "id" and n not in forced and form._values.get(n) and form._get_modifier(n, "readonly"):
                names.append(n)
        except Exception:                                 # noqa: BLE001
            pass
    return names


def drive(what, opener, name, variant=None, keep=True):
    """Open the wizard opener() names, fill and save it, press its button: None (done, or not a wizard), or the
    refusal. Kept on success (keep), undone otherwise; a variant (field, value) is always undone."""
    kept, lost, form = dict(rec_cache), [], None
    try:
        with env.cr.savepoint():
            opened = opener()
            if not opened:
                driven.add(what)
                return None
            wmodel, ctx, view = opened
            wizards.add(wmodel)
            form = Form(uenv[wmodel].with_context(ctx), view=view)
            if variant:
                setattr(form, *variant)
            fill(form)
            if what not in branches:                      # the values that choose a branch, other than this one
                branches[what] = [(n, [v for v, _l in info["selection"] if v != form._values.get(n)])
                                  for n, info in form._view["fields"].items() if info["type"] == "selection"
                                  and not form._get_modifier(n, "readonly") and not form._get_modifier(n, "invisible")]
            shown = {n: form._values.get(n) for n in unsent(form)}
            wiz = form.save()
            lost = [n for n in shown if not wiz[n]]
            go = [x.get("name") for x in form._view["tree"].iter("button") if x.get("type") == "object"
                  and x.get("name") and not x.get("special")]
            if go:
                getattr(wiz.with_context(ctx), go[0])()
            env.flush_all()
            if variant or not keep:
                ok_once.add(what)
                raise _Undo
            driven.add(what)
            return None
    except _Undo:
        rec_cache.clear()
        rec_cache.update(kept)
        return None
    except AssertionError as e:                           # Form: a required field try could not fill
        why = "try could not fill it: %s" % e
    except (UserError, ValidationError) as e:
        why = " ".join(str(e).split())[:200]
    except Exception:                                     # noqa: BLE001
        driven.add(what)
        col = re.search(r'null value in column "(\w+)" of relation "(\w+)"', traceback.format_exc())
        for info in (form._view["fields"].values() if form is not None and col else ()):
            sub = info.get("edition_view") if isinstance(info, dict) else None
            if sub and any(x.get("name") == col.group(1) and x.get("readonly") in ("1", "True", "true")
                           and x.get("force_save") not in ("1", "True", "true") for x in sub["tree"].iter("field")):
                lost.append("%s on its %s lines" % (col.group(1), info.get("relation")))   # the line list's
        out.append([what + (" with %s = %s" % variant if variant else "") + " " + name
                    + (" (readonly without force_save, not sent on save: %s)" % ", ".join(lost) if lost else ""),
                    "crash", traceback.format_exc()[-5000:]])
        why = None
    rec_cache.clear()
    rec_cache.update(kept)
    if why and lost:                                      # the browser's save dropped what the code then needed
        outcomes.append("%s%s on %s refused: %s. The form showed a value in %s, readonly without force_save: the "
                        "save did not send it and the wizard read it empty (add force_save=\"1\", or fill it in "
                        "default_get)" % (what, " with %s = %s" % variant if variant else "", name, why.rstrip("."),
                                          ", ".join(lost)))
        return None
    return why


def where_shows(model, b):
    """The newest records where b shows: the records of the module's own menus first (its IT assets, not any
    equipment), where users press it; and before them the record the last wizards worked on (the asset just assigned
    and returned is the one sent to repair, then repaired: a previous holder exists only there)."""
    recs = uenv[model].browse([r.id for r in recent if r._name == model]).exists()
    for act in ours("ir.actions.act_window").filtered(lambda a: a.res_model == model):
        try:
            recs |= uenv[model].search(safe_eval(act.domain or "[]", {"uid": env.uid, "context": {}}),
                                       limit=30, order="id desc")
        except Exception:                                 # noqa: BLE001 a domain try cannot evaluate
            pass
    recs |= uenv[model].search([], limit=30, order="id desc") | record(model)
    return [r for r in recs if shows(r, b)][:4]


driven, wizards, refused, branches, ok_once, recent = set(), set(), {}, {}, set(), []
# two sweeps: the second starts from the records the first left (the asset just assigned and returned is the one
# sent to repair, then repaired with 'previous holder': only such an asset has one)
done_ever = set()
for _sweep in range(2):
    driven.clear()
    for _round in range(3):                                   # assign first, then the return finds an assigned asset
        progressed = False
        for model, b in launchers:
            what = "wizard opened by %s on %s" % (b.get("string") or b.get("name"), model)
            if what in driven or not env[model].has_access("read"):
                continue
            for rec in where_shows(model, b):
                opener = lambda model=model, b=b, rec=rec: opened_action(model, b, rec)    # noqa: E731
                why = drive(what, opener, rec.display_name, keep=False)        # a dry run: the branches start from here
                if what in ok_once:
                    # once per value of a field that chooses the branch (restore to stock / to the previous holder / to
                    # another employee): a branch that reads an empty readonly field fails only there. 4 passes, undone
                    # (on up to 3 records: a previous holder exists only on an asset that had one)
                    for variant in [(n, v) for n, vals in branches.get(what, []) for v in vals][:4]:
                        for r in [rec] + [x for x in where_shows(model, b) if x != rec][:2]:
                            vwhy = drive(what, lambda r=r: opened_action(model, b, r), r.display_name, variant)
                            if not vwhy:
                                break                         # ran, or its problem is said
                        if vwhy:
                            out.append(["%s with %s = %s on %s refused: %s" % (what, variant[0], variant[1],
                                                                              r.display_name, vwhy), "handled", vwhy[:160]])
                    why = drive(what, opener, rec.display_name)                 # then for real: the next wizard needs it
                    if what in driven:
                        recent.insert(0, rec)
                if what in driven:
                    progressed = True
                    refused.pop(what, None)
                    break
                refused[what] = (rec.display_name, why)
        if not progressed:
            break
    done_ever |= driven

# wizards the module opens from a MENU (no record): with their action's context, required fields filled. A refusal
# there (a CSV to upload, nothing to convert) is said, not a problem: try has no file or data to give
for act in ours("ir.actions.act_window"):
    if act.target != "new" or act.res_model not in env or not env[act.res_model]._transient \
            or act.res_model in wizards or act.binding_model_id:
        continue
    # only an action a menu opens: one a form button opens (with active_ids) has no menu, and saving it empty is no
    # user path (an advance payment wizard needs its purchase order)
    if not env["ir.ui.menu"].sudo().with_context(active_test=False).search_count(
            [("action", "=", "ir.actions.act_window,%d" % act.id)]):
        continue

    def from_menu(act=act):
        ctx = dict(env.context)
        ctx.update(safe_eval(act.context or "{}", {"uid": env.uid, "context": {}, "active_id": False, "active_ids": []}))
        return act.res_model, ctx, act.view_id.id or False
    what = "wizard opened by the menu action %s" % act.name
    why = drive(what, from_menu, "(no record)")
    if why:
        out.append([what + " refused: " + why, "handled", why[:160]])

# a refusal for missing input is a gap (the wizard never gets what it needs from where users open it); any other
# refusal may be the rule working on the values try typed: said, not a problem
MISSING = re.compile(r"\b(select|please|upload|required|missing|empty|no \w+ (?:to|found|selected)|at least)\b", re.I)
for what, (name, why) in refused.items():
    if what not in done_ever and why:
        text = "%s (as a user opens it, required fields filled, on up to 4 records where the button shows) refused " \
               "on %s: %s" % (what, name, why)
        if MISSING.search(why):
            outcomes.append(text)
        else:
            out.append([text, "handled", why[:160]])
# a wizard opened above: its EMPTY open in the button stage says nothing (no record, no context); a finding of both
# sweeps is said once
seen = set()
out[:] = [s for s in out if not (s[0].startswith("wizard opened by") and (s[0] in seen or seen.add(s[0])))]
out[:] = [s for s in out if not (s[1] == "handled" and any(s[0].startswith("button %s." % w) for w in wizards))]
