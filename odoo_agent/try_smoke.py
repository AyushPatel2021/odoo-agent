"""Run INSIDE `odoo-bin shell` by `odoo-agent try` (env is given): use the module like its user would.
MOD is filled in with the module name. Prints one TRY_RESULT json line; everything is rolled back."""
import json, re, traceback
from unittest import mock
import requests
from lxml import etree
from odoo import fields
from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError, RedirectWarning
from psycopg2 import IntegrityError
from psycopg2.errors import ForeignKeyViolation, NotNullViolation
# no mail leaves a run: try and screens run on the user's own database (with its real mail server). Odoo itself skips
# sending only inside tests (current_test), and 17 to 20 do it in different places: smtplib is the one layer they share
import smtplib as _smtplib


class _NoSmtp:
    def __init__(self, *a, **k):
        pass

    def __getattr__(self, name):
        return lambda *a, **k: (250, b"ok")

    def has_extn(self, *a):
        return False

    def send_message(self, *a, **k):
        return {}

    def sendmail(self, *a, **k):
        return {}


_smtplib.SMTP = _smtplib.SMTP_SSL = _NoSmtp
# nothing the module does here stays: its own commit() (a cron's, a button's) only flushes, also on a cursor it opens
# itself, and the run ends in a rollback (a job that committed kept its changes on the project database)
import odoo.sql_db as _sql_db  # noqa: E402
_sql_db.Cursor.commit = lambda self: self.flush()

MOD = __MOD__
if not hasattr(type(env["res.partner"]), "has_access"):      # Odoo 17: has_access came in 18
    from odoo.models import BaseModel
    def _has_access(self, operation):
        try:
            self.check_access_rights(operation)
            self.check_access_rule(operation)
            return True
        except AccessError:
            return False
    BaseModel.has_access = _has_access
RUN_CRONS = __CRONS__        # its commit() only flushes (above) and mails are not sent: safe on the project DB
JOB_LIMIT = __JOB_LIMIT__    # seconds one scheduled job may take: a hung job must not eat the whole budget
out = []
def stage(name, fn, deny_is_bug=False):
    """deny_is_bug: an AccessError is a bug here (a user of the module's own group pressing its button), not a
    refusal (AccessError subclasses UserError, so it would count as 'handled')."""
    print("TRY_STAGE " + name, flush=True)             # where try's own run was, if it stops outside a step
    before = dict(rec_cache)
    ok = _stage(name, fn, deny_is_bug)
    if not ok:
        # the savepoint rolled back what was made in there: forget it (a later create linking a
        # rolled-back record would raise a foreign key error that reads as the module's)
        for k in set(rec_cache) - set(before):
            rec_cache.pop(k)
    return ok

def _stage(name, fn, deny_is_bug=False):
    try:
        with env.cr.savepoint():
            fn()
        out.append([name, "ok", ""])
        return True
    except AccessError as e:
        # only Odoo's own access refusals (model rights, field groups, record rules) are bugs; a module that raises
        # AccessError itself ("Only the Service Manager can approve") is refusing on purpose
        if deny_is_bug and re.search(r"You are not allowed to|not have enough rights to access the field|top-secret records", str(e)):
            out.append([name, "crash", traceback.format_exc()[-5000:]])
        else:
            out.append([name, "handled", traceback.format_exc(limit=0)[-160:]])
    except IntegrityError as e:
        # NOT NULL / foreign key: the code left out a value the database needs (e.g. company_id taken
        # from a lot without a company, so no record can ever be created), not a refusal. A unique or check
        # constraint is the module's own rule: a refusal.
        col = getattr(getattr(e, "diag", None), "column_name", None)
        ours_empty = col in given and not given[col]       # try had nothing to link there (no record of that model)
        if not ours_empty and (isinstance(e, (NotNullViolation, ForeignKeyViolation))
                               or getattr(e, "pgcode", "") in ("23502", "23503")):
            out.append([name, "crash", "the database refused it: " + traceback.format_exc()[-5000:]])
        else:
            out.append([name, "handled", str(e)[:160]])
    except (UserError, ValidationError, RedirectWarning) as e:
        out.append([name, "handled", str(e)[:160]])
    except Exception:
        out.append([name, "crash", traceback.format_exc()[-5000:]])
    try:                                    # the savepoint is gone if the code committed: start over clean
        env.cr.execute("SELECT 1")
    except Exception:
        env.cr.rollback(); rec_cache.clear()
data = env["ir.model.data"].search([("module", "=", MOD)])
def ours(model):
    return env[model].browse(data.filtered(lambda d: d.model == model).mapped("res_id")).exists()
rec_cache, skipped, noaccess, touched, outcomes, jobs = {}, [], [], {}, [], {}
given = {}                     # the values try passed to its last create (what a database error is blamed on)
def create(M, vals):
    # and the defaults that came back EMPTY (a wizard's lead from the context it is opened from): try's own gap.
    # A default that was set and then emptied by the module's create (e.g. company_id) stays a bug.
    given.clear()
    given.update({k: v for k, v in M.default_get(list(M._fields)).items() if not v})
    given.update(vals)
    return M.create(vals)
uenv = env(user=env.ref("base.user_admin").id)        # click as the admin user (groups, record rules), not as root
def as_user(model):
    if uenv[model].has_access("read"):
        return uenv[model]
    if model not in noaccess:                          # admin lacks the module's group: use root, and say so
        noaccess.append(model)
    return env[model]
exec(open(__DOMAIN__).read())          # field_domain, must, last_id, matching (try_domain.py)
def value(f, depth):
    if f.type == "many2one":
        return record(f.comodel_name, depth + 1, field_domain(f)).id
    if f.type == "selection":
        return (f.get_values(env) or [False])[0]
    return {"char": "Try", "text": "Try", "html": "<p>Try</p>", "integer": 1, "float": 1.0, "monetary": 1.0,
            "boolean": True, "date": fields.Date.add(fields.Date.today(), days=365) if __import__("re").search(r"(?:^|_)(?:end|stop|to|expir\w*|until|valid\w*|deadline)(?:_|$)", getattr(f, "name", "") or "") else fields.Date.today(),
            "datetime": fields.Datetime.add(fields.Datetime.now(), days=365) if __import__("re").search(r"(?:^|_)(?:end|stop|to|expir\w*|until|valid\w*|deadline)(?:_|$)", getattr(f, "name", "") or "") else fields.Datetime.now()}.get(f.type)
norecord_why = {}


def record(model, depth=0, dom=None):
    """One record to click on: an existing one, else one created with every required field filled. dom: the domain of
    the field it fills (a tool that must be a storable product): one that matches it, else a new one made to."""
    key = model if not dom else f"{model}|{dom!r}"
    # a button that deleted it (a 'remove mapping' / purge action): try clicked on the deleted record next and its own
    # run stopped with a MissingError no step of the module showed
    if key in rec_cache and rec_cache[key] and not rec_cache[key].exists():
        del rec_cache[key]
    if key not in rec_cache:
        M = as_user(model)
        try:
            with env.cr.savepoint():
                rec = M.search(dom or [], limit=1)
        except Exception:
            try:
                with env.cr.savepoint():
                    dom, rec = None, M.search([], limit=1)  # a domain this database cannot search: as before
            except Exception:
                # a model that cannot be searched at all (no table: _table_sql '(0)' like core's res.users.apikeys.show):
                # its error was reported on the crons that asked for a record of it
                rec_cache[key] = M
                return M
        if not rec and model.startswith("ir."):
            # Odoo's own registry records (a field, a model) are picked, never made: try created an ir.model.fields,
            # core refused it, and the note blamed the module (its mapping button never ran)
            try:
                rec = env[model].sudo().search(dom or [], limit=1) or env[model].sudo().search([], limit=1)
            except Exception:
                rec = env[model].sudo().search([], limit=1)
        if not rec and depth < 3:
            since = last_id(M)
            # a wizard that refuses to open with nothing selected ("Select suggestions still to order"): its guard,
            # said as a refusal; it stopped the whole run as "using the module: UserError" before
            got = {}
            if not stage("open " + model + " (its defaults)", lambda: got.update(M.default_get(list(M._fields)))):
                rec_cache[key] = M
                return M
            defaults = got
            # a default that came back EMPTY counts as none: a wizard's claim_id defaults from the context it is
            # opened from (default_claim_id), and outside it try left the required link null and reported a problem
            vals = {n: value(f, depth) for n, f in M._fields.items()
                    if f.required and f.store and not f.compute and not defaults.get(n)}
            vals.update(must(dom or [], model))
            # making a linked record can make one of this model too (a product.template makes its product.product
            # variant): use that one, given the domain's values; a second create would break a unique key
            made = matching(M, dom, since) if dom else M.search([], limit=1)
            if made:
                rec_cache[key] = made
                return made
            at = len(out)
            if not stage("create " + model, lambda: rec_cache.__setitem__(key, create(M, vals))) or key not in rec_cache:
                # refused by the module's own rule (an IT asset needs an IT category): fill the fields its rules check
                # once, links from the module's own data first (its IT categories), and try again
                extra = rule_fill(M, vals, lambda c, d: record(c, depth + 1, d), lambda f: value(f, depth)) if out[at:] and out[at][1] == "handled" else {}
                if extra and stage("create " + model, lambda: rec_cache.__setitem__(key, create(M, {**vals, **extra}))) \
                        and key in rec_cache:
                    del out[at]                       # the first refusal was try's own gap, not the module's
                    return rec_cache[key]
                rec_cache[key] = M
                # a required link left empty because the module itself refused try's record of that model (an IT
                # asset must have an IT category): the module's own rule, not a create that does not work
                for n, f in M._fields.items():
                    if f.type == "many2one" and f.required and n in vals and not vals[n]:
                        why = next((t for nm, st, t in out if nm == "create " + f.comodel_name and st == "handled"
                                    and not re.search(r"null value in column|violates \w+(?:-\w+)? constraint|duplicate key|foreign key", t, re.I)), None)
                        if why:
                            norecord_why[model] = [n, f.comodel_name, " ".join(why.split())[:140]]
                            break
            return rec_cache[key]
        rec_cache[key] = rec
    return rec_cache[key]
views = ours("ir.ui.view")
buttons = set()
for v in views:
    if v.type == "qweb" or v.model not in env:
        continue
    root = v
    while root.mode != "primary" and root.inherit_id:
        root = root.inherit_id
    stage("view " + (v.xml_id or v.name), lambda r=root: as_user(r.model).get_views([(r.id, r.type)]))
    for b in etree.fromstring(v.arch_db.encode()).iter("button"):
        if b.get("type") == "object" and b.get("name"):
            model, f = v.model, b.getparent()
            # the field the button sits IN (a one2many's list); a <field position="..."> of an inherited view is an
            # anchor, not a sub-view (a header button placed before the state Selection crashed try: no comodel_name)
            while f is not None and (f.tag != "field" or f.get("position")):
                f = f.getparent()
            fld = env[v.model]._fields.get(f.get("name")) if f is not None else None
            co = getattr(fld, "comodel_name", None)
            buttons.add((co or model, b.get("name"),
                         b.get("groups") or ""))
class Fake:
    status_code = 200; ok = True; text = "{}"; content = b"{}"; headers = {}
    def json(self): return {"status": "queued", "sid": "CA0", "success": True}
    def raise_for_status(self): pass
with mock.patch("requests.post", return_value=Fake()), mock.patch("requests.get", return_value=Fake()), \
     mock.patch("requests.request", return_value=Fake()), mock.patch.object(requests.Session, "request", return_value=Fake()):
    # the reports whose template the module extends (<template inherit_id="purchase_requisition.report_..._document">):
    # its change renders only through the parent report (a module with nothing else was "no views, reports ...")
    keys = set()
    for v in ours("ir.ui.view"):
        root = v
        while v.type == "qweb" and root.inherit_id:
            root = root.inherit_id
        if v.type == "qweb" and root != v and root.key:
            keys.add(root.key)
    parents = env["ir.actions.report"]
    for key in keys:
        # the report of that template, or of a template that t-calls it (report_purchaserequisitions calls
        # report_purchaserequisition_document)
        callers = env["ir.ui.view"].sudo().search([("type", "=", "qweb"), ("arch_db", "ilike", 't-call="%s"' % key)])
        names = [key] + [k for k in callers.mapped("key") if k]
        parents |= env["ir.actions.report"].sudo().search([("report_name", "in", names)])
    for r in ours("ir.actions.report") | (parents - ours("ir.actions.report")):
        rec = record(r.model) if r.model in env else None
        if rec:
            stage("report " + r.report_name, lambda r=r, rec=rec: uenv["ir.actions.report"]._render_qweb_html(r.report_name, rec.ids))
        else:
            skipped.append("report " + r.report_name)
    for model, meth, _g in sorted(buttons):
        rec = record(model) if model in env else None
        if rec and hasattr(rec, meth):
            stage("button %s.%s" % (model, meth), lambda rec=rec, meth=meth: getattr(rec, meth)())
        else:
            skipped.append("button %s.%s" % (model, meth))
    exec(open(__EXTRA__).read())             # try_smoke_user.py: settings, admin creates, group users, back-dated crons
env.cr.rollback()
# the module's own models try needed a record of and could not make one: what needs it did not run (a problem)
norecord = [m for m in ours("ir.model").mapped("model") if m in rec_cache and m in env and not rec_cache[m]]
print("TRY_RESULT " + json.dumps({"stages": out, "skipped": skipped, "noaccess": noaccess, "touched": touched, "jobs": jobs,
                                   "outcomes": outcomes, "norecord": norecord, "norecord_why": norecord_why}))
