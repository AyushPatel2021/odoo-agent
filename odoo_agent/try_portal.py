"""`odoo-agent try`, customer step: log in as a portal customer who owns a record of each of the module's models
and open every logged-in page of the module (/my/...). A portal can answer 403 on the customer's own record list, or
show no records so nothing can be filed; reading the code does not show either.

The customer and the owned records are committed in the database try runs on (the project's): new records only,
never an existing one changed."""
import http.cookiejar
import json
import os
import re
import time
import urllib.error
import urllib.request

from . import project
from .cmd_try import ROUTE, explain, records

DOMAIN_HELPERS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "try_domain.py")


def fill_script(script, mod, **more):
    """A setup script for odoo-bin shell with its placeholders filled: __MOD__, __DOMAIN__ (the shared record helpers,
    try_domain.py) and any __NAME__ given. One place for every sender: the ui engine missed __DOMAIN__ once and every
    portal page of screens / ui --as portal failed with "name '__DOMAIN__' is not defined"."""
    script = script.replace("__MOD__", json.dumps(mod)).replace("__DOMAIN__", json.dumps(DOMAIN_HELPERS))
    for k, v in more.items():
        script = script.replace(f"__{k.upper()}__", json.dumps(v))
    return script


SETUP = r'''
import json
from odoo import Command, fields
exec(open(__DOMAIN__).read())          # field_domain, must, last_id, matching (try_domain.py)
MOD = __MOD__
gfield = "group_ids" if "group_ids" in env["res.users"]._fields else "groups_id"
# a reused database already holds the customer of an earlier call: same user, reset to a plain portal user
customer = env["res.users"].with_context(active_test=False).search([("login", "=", "try_customer")], limit=1)
if customer:
    customer.write({"active": True, "password": "try_customer_pw_1", gfield: [Command.set([env.ref("base.group_portal").id])]})
    partner = customer.partner_id
else:
    partner = env["res.partner"].create({"name": "Try Customer", "email": "try_customer@example.com"})
    customer = env["res.users"].with_context(no_reset_password=True).create({
        "name": "Try Customer", "login": "try_customer", "password": "try_customer_pw_1", "partner_id": partner.id,
        gfield: [Command.link(env.ref("base.group_portal").id)]})
def make(model, depth=0, dom=None):
    """an existing record of the model, else one with every required field filled (links made the same way); dom:
    the domain of the field it fills (one that matches it)"""
    rec = env[model].search(dom or [], limit=1)
    if not rec and model.startswith("ir."):             # Odoo's own registry records are picked, never made
        rec = env[model].sudo().search([], limit=1)
    if rec or depth > 3:
        return rec
    since = last_id(env[model])
    vals = {n: fill(f, depth) for n, f in env[model]._fields.items() if f.required and f.store and not f.compute}
    vals.update(must(dom or [], model))
    made = matching(env[model], dom, since) if dom else env[model].search([], limit=1)   # template -> its variant
    return made or env[model].create({k: v for k, v in vals.items() if v is not None})
# customer pages run in the website's company (website=True routes): records and the customer live there
home = (env["website"].search([], limit=1).company_id if "website" in env else env.company) or env.company
def fill(f, depth):
    if f.type == "many2one" and f.comodel_name == "res.company":
        return home.id
    if f.type == "many2one":
        return make(f.comodel_name, depth + 1, dom=field_domain(f)).id or None
    if f.type == "selection":
        return (f.get_values(env) or [None])[0]
    return {"char": "Try", "text": "Try", "html": "<p>Try</p>", "integer": 1, "float": 1.0, "monetary": 1.0,
            "boolean": True, "date": fields.Date.add(fields.Date.today(), days=365) if __import__("re").search(r"(?:^|_)(?:end|stop|to|expir\w*|until|valid\w*|deadline)(?:_|$)", getattr(f, "name", "") or "") else fields.Date.today(),
            "datetime": fields.Datetime.add(fields.Datetime.now(), days=365) if __import__("re").search(r"(?:^|_)(?:end|stop|to|expir\w*|until|valid\w*|deadline)(?:_|$)", getattr(f, "name", "") or "") else fields.Datetime.now()}.get(f.type)
owned, shown = {}, {}
models = env["ir.model.data"].search([("module", "=", MOD), ("model", "=", "ir.model")])
mine = [m for m in env["ir.model"].browse(models.mapped("res_id")).mapped("model") if m in env]
# a document the others link to first (the policy before its claims), so each record links to the customer's own
def links_in(m):
    return sum(1 for f in env[m]._fields.values() if f.type == "many2one" and f.comodel_name in mine and f.comodel_name != m)
for m in sorted(mine, key=links_in):
    M = env[m] if m in env else None
    f = M._fields.get("partner_id") if M is not None else None
    if M is None or M._abstract or M._transient or not M._auto or not f or f.comodel_name != "res.partner" or not f.store \
            or getattr(M, "_original_module", MOD) != MOD:      # only the models this module defines
        continue
    try:
        with env.cr.savepoint():
            # ALWAYS a new record of its own, never an existing one: it took the project's first record, gave it to
            # the test customer and wrote TRYMARK<id> into its name and text, committed; the agent then deleted the
            # "TRYMARK" records as try's leftovers, and a real record was gone
            vals = {n: fill(fld, 0) for n, fld in M._fields.items() if fld.required and fld.store and not fld.compute}
            vals["partner_id"] = partner.id
            if "company_id" in M._fields:
                vals["company_id"] = home.id
            # also link existing records where optional (product, serial...), so the pages render what a real
            # record shows; fall back to the required fields alone if that combination is refused
            extra = {n: env[fld.comodel_name].search([], limit=1).id for n, fld in M._fields.items()
                     if fld.type == "many2one" and fld.store and not fld.compute and not fld.required
                     and n not in ("partner_id", "company_id", "user_id", "create_uid", "write_uid")}
            # a link to another document of this module is the customer's own one made above: a claim on somebody
            # else's policy was refused to its owner by the module's own portal check, a false alarm an agent chased
            # for 80 steps (and then patched the module's create() for the test customer)
            own = {n: owned[fld.comodel_name] for n, fld in M._fields.items() if fld.type == "many2one" and fld.store
                   and not fld.compute and isinstance(owned.get(fld.comodel_name), int)}
            vals.update(own)
            extra.update(own)
            try:
                with env.cr.savepoint():
                    rec = M.create({k: v for k, v in {**vals, **extra}.items() if v})
            except Exception:
                rec = M.create({k: v for k, v in vals.items() if v is not None})
            customer.write({"company_ids": [Command.link(home.id)], "company_id": home.id})
            if "company_id" in rec._fields and rec.company_id and rec.company_id != home:
                # its company follows another record (related / computed): the website's customer cannot see it, a
                # limit of this test, not a bug of the module
                owned[m] = "could not make one in the website's company (%s follows another record)" % m
                continue
            owned[m] = rec.id
            # a mark in the record's text fields, to see that the customer's page SHOWS the record (a blank page
            # would pass when the name is in the breadcrumb)
            mark = "TRYMARK%d" % rec.id
            for n, fld in M._fields.items():
                if fld.type in ("text", "html", "char") and fld.store and not fld.compute and not fld.related \
                        and n not in ("access_token", "access_url", "email", "phone", "website_url"):
                    try:
                        with env.cr.savepoint():
                            rec[n] = mark
                    except Exception:
                        pass
            shown[m] = [mark] + ([rec.display_name] if len(rec.display_name or "") > 5 and "Try" not in rec.display_name else [])
    except Exception as e:
        owned[m] = "could not make one: %s" % str(e)[:120]
env.cr.commit()
print("TRY_PORTAL " + json.dumps({"owned": owned, "shown": shown}))
'''


def user_routes(moddir):
    """Logged-in customer pages of the module: GET-able /my/... routes with auth='user' (Odoo's default)."""
    import os
    out = []
    for root, _d, files in os.walk(moddir):
        for f in files:
            if f.endswith(".py"):
                for m in ROUTE.finditer(open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()):
                    opts = m.group(2)
                    # record pages under /my are often auth='public' (an access_token link works without login, as in
                    # sale / helpdesk): a logged-in customer opens them too
                    if re.search(r"auth\s*=\s*['\"]none", opts) or re.search(r"methods\s*=\s*\[\s*['\"]POST['\"]\s*\]", opts) \
                            or re.search(r"type\s*=\s*['\"](json|jsonrpc)", opts):
                        continue
                    out += [u for u in re.findall(r"['\"](/my[^'\"]*)['\"]", m.group(1))]
    return sorted(set(out))


def record_for(url, owned):
    """The owned record a URL parameter means: <model("x.y"):p> names it; <int:claim_id> -> the model whose name
    ends with 'claim'; else the only / first owned record."""
    mod = re.search(r"<model\(['\"]([\w.]+)['\"]\):\w+>", url)
    if mod:
        return owned.get(mod.group(1))
    p = re.search(r"<int:(\w+?)(?:_id)?>", url)
    if p and p.group(1) not in ("page",):
        hits = [v for k, v in owned.items() if k.split(".")[-1] == p.group(1) or k.endswith("." + p.group(1)) or k.endswith("_" + p.group(1))]
        if hits:
            return hits[0]
        if p.group(1) not in ("id", "res", "res_id", "record", "rec"):
            return None                       # <int:claim_id> and no claim could be made: never another model's id
    if p and p.group(1) == "page":
        return 1
    if len(owned) <= 1:
        return next(iter(owned.values()), None)
    # a generic name (<int:record_id>) with several owned models: the path says which (/my/contracts/claims/<...> ->
    # the claim). The first owned record sent a policy id to the claim page, and its redirect read as "the page
    # refuses its own owner", a false alarm an agent chased for 35 minutes
    words = {w[:-3] + "y" if w.endswith("ies") else w[:-1] if w.endswith("s") else w
             for w in re.split(r"[/_-]+", url.split("<", 1)[0].lower()) if w}
    hits = [v for k, v in owned.items() if re.split(r"[._]", k)[-1] in words]
    return hits[0] if len(hits) == 1 else None    # not known: the page is not opened (said in a note), never a guess


def customer_pages(sb, routes, shared):
    """-> problems. Log in as the customer and open each page. shared = (setup result, port, log name) of the
    rolled-back server (try_steps.rolled_back_server) the setup ran on."""
    got = shared[0]
    if isinstance(got, str):
        return [got]
    made, shown = got.get("owned", got), got.get("shown", {})
    owned = {k: v for k, v in made.items() if isinstance(v, int)}
    sb.portal_notes = [f"not run: the customer pages of {k} (try could not give the customer one: "
                       f"{v.split(': ', 1)[-1][:90]}); an HttpCase test that logs in as the owner covers them"
                       for k, v in made.items() if not isinstance(v, int)]
    port, logname, p = shared[1], shared[2], None
    logf = f"{sb.tmp}/{logname}"
    found, before = [], len(open(logf, errors="ignore").read()) if os.path.exists(logf) else 0
    try:
        jar = http.cookiejar.CookieJar()
        web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        auth = json.dumps({"jsonrpc": "2.0", "method": "call", "params": {
            "db": sb.db, "login": "try_customer", "password": "try_customer_pw_1"}}).encode()
        try:
            body = web.open(urllib.request.Request(f"http://127.0.0.1:{port}/web/session/authenticate", data=auth,
                                                   headers={"Content-Type": "application/json"}), timeout=30).read()
        except urllib.error.HTTPError as e:
            # a bare "500 at login" is hard to trace: say what the server logged
            tb = [t for lvl, _lg, t in records(open(logf, errors="ignore").read())
                  if lvl in ("ERROR", "CRITICAL")]
            return [f"customer pages: the portal customer's login answered {e.code}: "
                    + (explain(tb[-1], sb.moddir) if tb else "the server logged no error")
                    + " (the module's code runs at login: res.users / res.partner overrides, ir.access rows for portal)"]
        except (urllib.error.URLError, OSError) as e:
            # the page server may never answer (out of budget / did not start): do not let the whole try die
            # with a traceback; a startup error the server logged is the module's, anything else is ours
            tb = [t for lvl, _lg, t in records(open(logf, errors="ignore").read())
                  if lvl in ("ERROR", "CRITICAL")] if os.path.exists(logf) else []
            if tb:
                return [f"customer pages: the page server did not start: {explain(tb[-1], sb.moddir)}"]
            sb.portal_notes.append(f"customer pages not opened: the page server did not answer ({e}); "
                                   "run try again with a bigger --budget")
            return []
        if __import__("os").environ.get("ODOO_AGENT_DEBUG"):
            print("debug auth reply:", body[:300], [c.name for c in jar], flush=True)
        if b'"error"' in body[:200]:
            return ["customer pages: the portal customer could not log in"]
        home = ""
        for url in ["/my"] + routes:
            rid = record_for(url, owned)
            if "token" in url or re.search(r"<(string|path):", url):
                continue                                  # a link variant with an access token: the plain one is opened
            if re.search(r"<", url) and rid is None:
                continue                                  # a page about a record the customer cannot own here
            real = re.sub(r"<[^>]+>", str(rid), url)
            try:
                r = web.open(f"http://127.0.0.1:{port}{real}", timeout=max(5, min(30, sb.left())))
                r.body = r.read().decode("utf-8", "ignore")
                home = r.body if url == "/my" else home
                bad = "login" if "/web/login" in r.geturl() else None
            except urllib.error.HTTPError as e:
                bad = e.code
            except (urllib.error.URLError, OSError) as e:      # no answer in time: not a page error, never a crash
                sb.portal_notes.append(f"customer page {real} not checked: no answer ({e})")
                continue
            if __import__("os").environ.get("ODOO_AGENT_DEBUG"):
                print(f"debug customer page {real}: {bad or 200} -> {r.geturl() if not bad else ''}", flush=True)
                if not bad and "<" in url:
                    m_ = _record_model(url, owned)
                    print("debug shown", m_, shown.get(m_), "hits:", [v for v in shown.get(m_, []) if str(v) in body_of(r)], flush=True)
            log = open(logf, errors="ignore").read()
            if bad and bad >= 500:
                tb = [t for lvl, _lg, t in records(log[before:]) if lvl in ("ERROR", "CRITICAL")]
                found.append(f"customer page {real}: server error: " + (explain(tb[-1], sb.moddir) if tb else "see the reply"))
            elif not bad and "<" in url and "page" not in url and shown and not r.geturl().rstrip("/").endswith("/my") \
                    and "html" in (r.headers.get("Content-Type") or "") \
                    and _record_model(url, owned) in shown and not _shows(body_of(r), shown[_record_model(url, owned)]):
                found.append(f"customer page {real}: the page shows nothing of the record (not its name, not its text "
                             "fields) outside the breadcrumb: values given to a template that never receives them "
                             "(Odoo 20: a t-set inside a t-call is ignored) or an empty template")
            elif not bad and "<" in url and "page" not in url and r.geturl().rstrip("/").endswith("/my"):
                found.append(f"customer page {real}: the customer who owns this record (partner_id) is sent back to "
                             "/my: the page refuses its own owner (access check or a crash caught as a redirect)")
            elif bad in (403, 404) and "<" in url:
                found.append(f"customer page {real}: {bad} for a record the customer owns (partner_id): a portal "
                             "user cannot read something this page reads (sudo after the ownership check?)")
            elif bad == 403:
                found.append(f"customer page {real}: 403 for a logged-in customer")
            before = len(log)
        found += counters(sb, web, port, home, logf)
    finally:
        if p:
            sb.stop(p)
    return found


def counters(sb, web, port, home, logf):
    """The badges of /my come from a separate JSON call (/my/counters) the page's JS makes: an override without the
    counter argument of Odoo 20 breaks it for every customer while /my itself answers 200."""
    tags = re.findall(r"<[^>]*data-placeholder_count=[\"']([\w.]+)[\"'][^>]*>", home)
    if not tags:
        return []
    cats = dict(re.findall(r"data-placeholder_count=[\"']([\w.]+)[\"'][^>]*?data-category=[\"']([\w-]*)[\"']", home))
    want = {c: cats.get(c, "") for c in tags} if project.major(sb.src) >= 20 else tags   # 17-19: a list of names
    req = urllib.request.Request(f"http://127.0.0.1:{port}/my/counters", headers={"Content-Type": "application/json"},
                                 data=json.dumps({"jsonrpc": "2.0", "method": "call", "params": {"counters": want}}).encode())
    log0 = len(open(logf, errors="ignore").read())
    try:
        reply = json.loads(web.open(req, timeout=max(5, min(30, sb.left()))).read() or b"{}")
    except (urllib.error.HTTPError, ValueError) as e:
        reply = {"error": str(e)}
    except (urllib.error.URLError, OSError):
        return []                                         # no answer: nothing to say about the badges
    if "error" not in reply:
        return []
    tb = [t for lvl, _lg, t in records(open(logf, errors="ignore").read()[log0:]) if lvl in ("ERROR", "CRITICAL")]
    err = explain(tb[-1], sb.moddir) if tb else json.dumps(reply["error"])[:300]
    return [f"customer page /my: the badge counters (/my/counters, called by the page) fail: {err}. Every badge of the "
            "customer's portal home is missing, not only this module's"]


def body_of(r):
    return getattr(r, "body", "")


def _record_model(url, owned):
    rid = record_for(url, owned)
    return next((m for m, v in owned.items() if v == rid), None)


def _shows(html, name_mark):
    """The record's name or its marked text outside the breadcrumb (and outside <head> / <title>)."""
    html = re.sub(r"(?is)<head>.*?</head>|<ol[^>]*breadcrumb.*?</ol>|<title>.*?</title>", "", html)
    return any(v and str(v) in html for v in name_mark)
