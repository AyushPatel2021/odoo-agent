"""`odoo-agent try`, run-time steps after the customer pages: what only shows when the module runs.

  employee pages   an employee with none of the module's groups opens /my and every /my list page of the module
                   (an employee can get 403 on a /my list page; reading the code does not show it)
  report preview   each report of the module printed to PDF by the real server, page 1 saved as a PNG to look at
                   (layout bugs, a lost address, a table off the page, only show in the PDF)
  tests again      the module's own tests run a second time on the database, which now holds records of every model
                   (tests that count every record of the database pass on an empty one only)
The press-twice and employee-form steps run in the rolled back shell (try_smoke_user.py, stages 5 and 6); their
results are read here (smoke_notes). The users and records are committed in the database try runs on (the project's)."""
import contextlib
import http.client
import http.cookiejar
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

from .cmd_try import explain, free_port, records

PREVIEWS = os.path.join(tempfile.gettempdir(), "odoo-agent-reports")

from .try_portal import fill_script  # noqa: E402  (fills a setup script's placeholders)

SETUP = r'''
import json
from odoo import Command, fields
from odoo.exceptions import UserError, ValidationError
exec(open(__DOMAIN__).read())          # field_domain, must, last_id, matching (try_domain.py)
MOD, URL = __MOD__, __URL__
gfield = "group_ids" if "group_ids" in env["res.users"]._fields else "groups_id"
data = env["ir.model.data"].search([("module", "=", MOD)])
def ours(model):
    return env[model].browse(data.filtered(lambda d: d.model == model).mapped("res_id")).exists()
# a reused database already holds the user of an earlier call: same user, reset to a plain employee
emp = env["res.users"].with_context(active_test=False).search([("login", "=", "try_employee")], limit=1)
if emp:
    emp.write({"active": True, "password": "try_employee_pw_1", gfield: [Command.set([env.ref("base.group_user").id])]})
else:
    env["res.users"].with_context(no_reset_password=True).create({
        "name": "Try Employee", "login": "try_employee", "password": "try_employee_pw_1",
        gfield: [Command.link(env.ref("base.group_user").id)]})
admin = env.ref("base.user_admin")
env.cr.execute("SELECT password FROM res_users WHERE id = %s", [admin.id])   # given back at the end on a kept database
admin_hash = env.cr.fetchone()[0]
admin.password = "try_admin_pw_1"
for g in ours("res.groups").filtered(lambda g: not g.share):     # the admin prints every report of the module
    try:
        with env.cr.savepoint():
            admin.write({gfield: [Command.link(g.id)]})
    except Exception:
        pass
P = env["ir.config_parameter"].sudo()
(getattr(P, "set_str", None) or P.set_param)("report.url", URL)   # wkhtmltopdf loads the CSS from this server
def fill(f, depth):
    if f.type == "many2one" and f.comodel_name == "res.company":
        return admin.company_id.id          # the company the admin's session runs in (else: a multi-company 403)
    if f.type == "many2one":
        return make(f.comodel_name, depth + 1, dom=field_domain(f)).id or None
    if f.type == "selection":
        return (f.get_values(env) or [None])[0]
    return {"char": "Try", "text": "Try", "html": "<p>Try</p>", "integer": 1, "float": 1.0, "monetary": 1.0,
            "boolean": True, "date": fields.Date.add(fields.Date.today(), days=365) if __import__("re").search(r"(?:^|_)(?:end|stop|to|expir\w*|until|valid\w*|deadline)(?:_|$)", getattr(f, "name", "") or "") else fields.Date.today(),
            "datetime": fields.Datetime.add(fields.Datetime.now(), days=365) if __import__("re").search(r"(?:^|_)(?:end|stop|to|expir\w*|until|valid\w*|deadline)(?:_|$)", getattr(f, "name", "") or "") else fields.Datetime.now()}.get(f.type)
def make(model, depth=0, fresh=False, dom=None):
    """an existing record (fresh: a new one next to it, so the database is not empty), made with every required field;
    dom: the domain of the field it fills (one that matches it)"""
    rec = env[model].search(dom or [], limit=1)
    if not rec and model.startswith("ir."):             # Odoo's own registry records are picked, never made
        rec = env[model].sudo().search([], limit=1)
    if (rec and not fresh) or depth > 3:
        return rec
    try:
        with env.cr.savepoint():
            since = last_id(env[model])
            vals = {n: fill(f, depth) for n, f in env[model]._fields.items() if f.required and f.store and not f.compute}
            vals.update(must(dom or [], model))
            made = not fresh and (matching(env[model], dom, since) if dom else env[model].search([], limit=1))
            if made:
                return made
            vals = {k: v for k, v in vals.items() if v is not None}
            try:
                with env.cr.savepoint():
                    return env[model].create(vals)
            except (UserError, ValidationError):          # the module's own rule: fill what its rules check, once
                extra = rule_fill(env[model], vals, lambda c, d: make(c, depth + 1, dom=d), lambda f: fill(f, depth))
                if not extra:
                    raise
                return env[model].create({**vals, **extra})
    except Exception:
        return rec
for m in ours("ir.model").mapped("model"):
    if m in env and not env[m]._abstract and not env[m]._transient and env[m]._auto:
        make(m, fresh=True)
def with_lines(model):
    """a record whose lines are filled (a statement with no lines showed an empty table: nothing to judge), else any;
    the line fields it could not fill"""
    o2m = [n for n, f in env[model]._fields.items() if f.type == "one2many" and not f.compute]
    for n in o2m:
        rec = env[model].search([(n, "!=", False)], limit=1)
        if rec:
            return rec, []
    return make(model), o2m
reports, norecord = [], []
for r in ours("ir.actions.report"):
    rec, empty = with_lines(r.model) if r.model in env else (None, [])
    if rec and r.report_type == "qweb-pdf":
        reports.append([r.report_name, r.name, rec.id, empty])
    elif r.report_type == "qweb-pdf":
        norecord.append(r.name)
env.cr.commit()
print("TRY_STEPS " + json.dumps({"admin": admin.login, "reports": reports, "norecord": norecord, "admin_hash": admin_hash,
                                 "admin_id": admin.id}))
'''


def login(sb, port, user, password):
    """-> an opener with the session cookie, or None."""
    web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    auth = json.dumps({"jsonrpc": "2.0", "method": "call", "params": {"db": sb.db, "login": user, "password": password}})
    sb.login_error = ""
    try:
        body = web.open(urllib.request.Request(f"http://127.0.0.1:{port}/web/session/authenticate", data=auth.encode(),
                                               headers={"Content-Type": "application/json"}), timeout=30).read()
    except OSError as e:                              # HTTPError, or the server went away (URLError): no session
        sb.login_error = f"{type(e).__name__}: {e}"[:160]
        return None
    if b'"error"' in body[:200]:
        # the reason, for the note ("the admin could not log in" alone was unexplained)
        try:
            err = json.loads(body).get("error", {})
            sb.login_error = (err.get("data", {}).get("message") or err.get("message") or "")[:160]
        except ValueError:
            sb.login_error = body[:160].decode(errors="ignore")
        return None
    return web


def logged(sb, name, before):
    """-> (the module's explanation of the last server error since `before`, new offset)."""
    log = open(os.path.join(sb.tmp, f"{name}.log"), errors="ignore").read()
    tb = [t for lvl, _lg, t in records(log[before:]) if lvl in ("ERROR", "CRITICAL")]
    return (explain(tb[-1], sb.moddir) if tb else ""), len(log)


def employee_pages(sb, web, port, pages):
    """An employee without the module's groups: /my and each /my list page must answer (a redirect is fine)."""
    found, before = [], logged(sb, sb.weblog, 10 ** 12)[1]
    for url in ["/my"] + [u for u in pages if "<" not in u]:
        try:
            r = web.open(f"http://127.0.0.1:{port}{url}", timeout=max(5, min(30, sb.left())))
            bad = "the login page" if "/web/login" in r.geturl() else None
        except urllib.error.HTTPError as e:
            bad = e.code
        except (OSError, http.client.HTTPException) as e:    # no answer in time: one finding of its own, never a crash
            found.append(f"employee page {url}: no answer within {max(5, min(30, sb.left()))} s ({type(e).__name__}: {e})")
            continue
        why, before = logged(sb, sb.weblog, before)
        if bad:
            found.append(f"employee page {url}: {bad} for an employee with none of the module's groups (an internal "
                         "user who clicks the portal card): guard the list with has_access('read') like core "
                         "(addons/sale/controllers/portal.py) or give base.group_user read on what it searches"
                         + (f"; server: {why}" if why else ""))
    return found


def report_previews(sb, web, port, reports):
    """-> (problems, notes): each PDF report printed once, page 1 as a PNG under PREVIEWS/<module>/."""
    from .disk_cache import readable
    # per database too: runs of the same module name in parallel wrote over each other's previews
    out = os.path.join(readable("previews") if os.environ.get("ODOO_AGENT_FROM_SNAP") else PREVIEWS,
                       f"{sb.mod}-{getattr(sb, 'db', '') or os.getpid()}")
    os.makedirs(out, exist_ok=True)
    probs, notes, before = [], [], logged(sb, sb.weblog, 10 ** 12)[1]
    for name, title, rid, *rest in reports:
        empty = rest[0] if rest else []
        try:
            # the server runs in test mode (rolled back), where Odoo answers HTML instead of a PDF unless asked
            ctx = urllib.parse.quote('{"force_report_rendering": true}')
            wait = max(10, min(120, sb.left()))
            r = web.open(f"http://127.0.0.1:{port}/report/pdf/{name}/{rid}?context={ctx}", timeout=wait)
            pdf = r.read()
        except urllib.error.HTTPError as e:
            raw = e.read().decode(errors="ignore")
            page = os.path.join(out, re.sub(r"\W", "_", name) + ".error.html")
            open(page, "w").write(raw)
            # the error itself, not the page's menu ("403 | My Website Discuss Calendar" said nothing)
            msg = re.search(r'(?s)<(?:pre|div)[^>]*(?:o_error_detail|alert|error_message|o_exception)[^>]*>(.*?)</(?:pre|div)>', raw)
            # else the page's own heading and first sentence ("403: Forbidden ... could not be authorized"), not
            # the website menu around it
            head = re.search(r"(?s)<h1[^>]*>(.*?)</h1>(?:.*?<p[^>]*>(.*?)</p>)?", raw)
            body = re.sub(r"<[^>]+>", " ", msg.group(1) if msg else " ".join(x for x in head.groups() if x) if head else "")
            hint = (": the admin may not read that record (a record rule, or its company is not one of the admin's "
                    "allowed companies)" if e.code == 403 else "")
            pdf = (" ".join(body.split())[:160] or str(e.code)).encode() + (hint + f" (the page: {page})").encode()
        except (OSError, http.client.HTTPException) as e:     # a timeout or a dropped connection: one finding, go on
            slow = isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError)
            pdf = (f"no answer within {wait} s: the report is slow or stuck rendering" if slow
                   else f"the connection failed ({type(e).__name__}: {e})").encode()
        why, before = logged(sb, sb.weblog, before)
        if not pdf.startswith(b"%PDF"):
            probs.append(f"report {name} ({title}): no PDF ({pdf[:700].decode(errors='ignore').strip() or 'empty'})"
                         + (f": {why}" if why else ""))
            continue
        base = os.path.join(out, re.sub(r"\W", "_", name))
        if os.path.exists(base + ".error.html"):
            os.remove(base + ".error.html")           # an earlier failed print of this report
        open(base + ".pdf", "wb").write(pdf)
        subprocess.run(["pdftoppm", "-png", "-singlefile", "-f", "1", "-l", "1", "-r", "70", base + ".pdf", base],
                       capture_output=True, timeout=60)
        info = subprocess.run(["pdfinfo", base + ".pdf"], capture_output=True, text=True, timeout=30).stdout
        pages = re.search(r"Pages:\s+(\d+)", info)
        notes.append(f"look at the report preview {base}.png ({title}, page 1 of {pages.group(1) if pages else '?'}, "
                     f"record {rid}): open the image and check the layout (address, table, totals, empty boxes)"
                     + (f"; this record has no {', '.join(empty)} (none could be made): the line table is not shown"
                        if empty else "")
                     if os.path.isfile(base + ".png") else f"report {name}: PDF at {base}.pdf (no pdftoppm for a PNG)")
    return probs, notes


@contextlib.contextmanager
def rolled_back_server(sb):
    """-> (customer setup, employee setup, port): both setups and a server on the project database inside ONE test
    transaction (try_serve_harness.py), rolled back when the block ends. The pages try opens and the reports it prints
    run on that server; nothing they or the setups write stays (they were committed, and an agent then deleted the
    test records by name with a real one among them). Each setup is a dict, or a problem string."""
    from .try_portal import SETUP as PORTAL_SETUP
    port = free_port()
    ready, done = os.path.join(sb.tmp, "serve.ready"), os.path.join(sb.tmp, "serve.done")
    flush = lambda src: src.replace("env.cr.commit()", "env.flush_all()")  # noqa: E731
    setup = (f"exec({flush(fill_script(PORTAL_SETUP, sb.mod))!r}, dict(globals()))\n"
             f"exec({flush(fill_script(SETUP, sb.mod, url=f'http://127.0.0.1:{port}'))!r}, dict(globals()))\n")
    src = (open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "try_serve_harness.py")).read()
           .replace("__SETUP__", repr(setup)).replace("__READY__", repr(ready)).replace("__DONE__", repr(done))
           .replace("__WAIT__", str(max(30, int(sb.left()) - 20))))
    p = sb.popen(["shell", f"--http-port={port}", "--gevent-port=0", "--log-level=error"], "pages.log", stdin=True)
    try:
        p.stdin.write(src)
        p.stdin.close()
        while sb.left() > 10 and p.poll() is None and not os.path.exists(ready):
            time.sleep(0.3)
        log = open(os.path.join(sb.tmp, "pages.log"), errors="ignore").read()
        mp, ms = re.search(r"TRY_PORTAL (.*)", log), re.search(r"TRY_STEPS (.*)", log)
        why = explain(log, sb.moddir) if not os.path.exists(ready) else ""
        cust = json.loads(mp.group(1)) if mp else f"customer pages: could not create a portal customer ({why or 'no answer'})"
        staff = json.loads(ms.group(1)) if ms else f"try steps: could not make the employee and the records ({why or 'no answer'})"
        yield cust, staff, port
    finally:
        open(done, "w").close()                       # the test ends: its transaction is rolled back
        try:
            p.wait(timeout=60)
        except subprocess.TimeoutExpired:
            pass
        sb.stop(p)


def run_steps(sb, pages, shared):
    """-> (problems, notes): employee pages + report previews on the rolled-back server (rolled_back_server). shared = (setup
    result, port, log name) of a server the customer pages already use."""
    port, got = shared[1], shared[0]
    if isinstance(got, str):
        return [got], []
    missed = [f"not run: the report preview of {', '.join(got['norecord'])} (no record of its model could be made)"] \
        if got.get("norecord") else []
    if not pages and not got["reports"]:
        return [], missed
    sb.weblog, p = shared[2][:-4], None
    probs, notes = [], []
    try:
        if pages:
            web = login(sb, port, "try_employee", "try_employee_pw_1")
            probs += employee_pages(sb, web, port, pages) if web else ["employee pages: the employee could not log in"]
            notes.append(f"{len([u for u in pages if '<' not in u]) + 1} customer pages opened as an employee with "
                         "none of the module's groups")
        if got["reports"]:
            web = login(sb, port, got["admin"], "try_admin_pw_1")
            if web:
                pr, nt = report_previews(sb, web, port, got["reports"])
                probs, notes = probs + pr, notes + nt
            else:
                notes.append(f"skipped the report previews: the admin ({got['admin']}) could not log in"
                             + (f" ({sb.login_error})" if getattr(sb, "login_error", "") else ""))
    finally:
        if p:
            sb.stop(p)
    return probs, notes + missed


def tests_again(sb):
    """-> (problems, notes): the module's tests on the copy that now holds records (browser tours left out)."""
    from .cmd_test import parse, test_files
    files, tours, _lost = test_files(sb.moddir)
    if not files:
        return [], []
    tags = ",".join([f"/{sb.mod}"] + [f"-/{sb.mod}:{c}" for c in tours])
    from .cmd_test import same_as_last
    # smoke runs the module's jobs in a savepoint that is thrown away, so no test run ever sees a database where the
    # monthly close already ran (last-close date set); on a live DB a month later such cron tests fail. On a throwaway copy, run the jobs for real once before this test run
    crons = not sb.on_card and has_crons(sb.moddir)
    seen = not crons and same_as_last(sb, sb.moddir, [f"/{sb.mod}"] + [f"-/{sb.mod}:{c}" for c in tours], False)
    if seen:                                          # the test tool already ran them on exactly this code
        return [], ["tests not run again: the module did not change since its last test call (" +
                    seen[0].split("\n", 2)[1].strip() + ")"]
    # this re-run can cost half of a try call and repeats odoo_test. What it adds is the
    # database WITH records, which matters for the test code: once these test files passed here, they are not run
    # again until they change (code changes are tested by odoo_test, after the last change)
    import hashlib
    from .disk_cache import BASE
    key = hashlib.sha1(repr((os.path.realpath(sb.moddir), sb.db if sb.on_card else sb.template, crons,
                             sorted((f, open(f, "rb").read()) for f in files))).encode()).hexdigest()
    mark = os.path.join(BASE, f"again_{key}.ok")
    if os.path.exists(mark):
        return [], ["tests not run again: these test files already passed on a database with records (after code "
                    "changes odoo_test runs them)"]
    ran_jobs = run_jobs(sb) if crons else []
    _rc, log, timed = sb.odoo(["-u", sb.mod, "--test-enable", f"--test-tags={tags}", "--stop-after-init",
                               f"--http-port={free_port()}", "--gevent-port=0", "--log-level=info"], "tests_again")
    if timed:                                         # a problem of the verdict: run() lists every step the budget killed
        return [], []
    failed, errors, ran, found = parse(log, sb.moddir)
    why = (f"the module's scheduled jobs ({', '.join(ran_jobs)[:120]}) ran on it first, as on a live database: a test "
           "that needs a job's state empty (a last-run / last-close date) sets it itself" if ran_jobs else
           "passes on an empty database only? a test that counts or searches every record (search([]), search_count) "
           "breaks on a real one: search the records the test made")
    probs = [f"tests on a database that already has records: {f} ({why})" for f in found]
    if ran and not failed and not errors:
        os.makedirs(BASE, exist_ok=True)
        open(mark, "w").write(time.strftime("%H:%M"))
    return probs, [f"{ran} tests ran again on a database with records" + (" after the module's scheduled jobs ran"
                                                                         if ran_jobs else "") +
                   f": {failed} failed, {errors} errors"]


def has_crons(moddir):
    """True when the module's data defines a scheduled job (ir.cron record)."""
    for root, _d, names in os.walk(moddir):
        for n in names:
            if n.endswith(".xml") and re.search(r'model=["\']ir\.cron["\']', open(os.path.join(root, n), errors="ignore").read()):
                return True
    return False


def run_jobs(sb):
    """Run the module's scheduled jobs for real (committed) on the throwaway copy; -> the names that ran."""
    code = (f"mod = {sb.mod!r}\n"
            "ids = env['ir.model.data'].search([('module', '=', mod), ('model', '=', 'ir.cron')]).mapped('res_id')\n"
            "for c in env['ir.cron'].browse(ids).exists():\n"
            # a job the smoke run stopped at its time limit would only hang this run until the budget kills it
            f"    if c.name in {getattr(sb, 'hung_jobs', [])!r}:\n"
            "        continue\n"
            "    try:\n"
            "        c.ir_actions_server_id.with_user(c.user_id).run()\n"
            "        env.cr.commit()\n"
            "        print('JOB_RAN', c.name)\n"
            "    except Exception as e:\n"
            "        env.cr.rollback()\n")
    _rc, log, _t = sb.odoo(["shell", "--no-http", "--log-level=error"], "jobs", stdin=code)
    return re.findall(r"^JOB_RAN (.+)$", log, re.M)


def smoke_notes(stages):
    """Notes for the shell stages 5 and 6 (what ran; the crashes are reported with the other stages)."""
    twice = [n for n, _s, _t in stages if n.startswith("pressed twice")]
    staff = [n for n, _s, _t in stages if n.startswith("employee opens")]
    walked = [t for n, s, t in stages if n == "decision path" and s == "note" and t]
    # "look ..." is shown in the answer; a plain checked line goes to the report file the model does not read
    # (a role missing a menu it needs would go unseen)
    return ([f"{len(twice)} buttons pressed twice by the lowest group that sees them"] if twice else []) + \
           ([f"{len(staff)} core screens the module extends opened as an employee without the module's groups"]
            if staff else []) + \
           ([f"decision path walked (new record, then one 3 years old): {walked[0]}"] if walked else []) + \
           [f"look at who reaches each menu (one role per user): is it who the request says may see what? {t}"
            for n, s, t in stages if n == "who reaches what" and s == "note" and t][:1] + \
           [f"look at what each role may do (r read, c create, w write, d delete; records it sees / all): may anyone "
            f"read or change more than the request says (other people's records, a portal user)? {t}"
            for n, s, t in stages if n == "what each role may do" and s == "note" and t][:1]
