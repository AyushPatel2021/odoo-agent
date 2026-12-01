"""`odoo-agent try`: call the module's public routes (webhooks) with a REAL record and its token.

A webhook that crashes on every call (request.params.getlist on a plain dict) would still read as
"refused (HTTP 404): fine" if the URL got id 1 and token 'x', since the controller answers 404 before its code runs.
Here one record of each of the module's models is made (inside the route calls' rolled-back transaction, see
try_route_harness.py), and each route's
<int:x_id> / <model(...):x> / token parts get the record whose model matches the parameter name, and its token.
ponytail: a route that checks an outside signature (X-Twilio-Signature) still refuses the unsigned call with a 4xx;
signing needs the module's own secret setting, not known here.
"""
import re

# run by try_route_harness inside the test transaction (env and MOD given): `out` = {model: {"id", "tokens"}}
SETUP = r'''
import secrets
from odoo import fields
ids = env["ir.model.data"].search([("module", "=", MOD), ("model", "=", "ir.model")]).mapped("res_id")
models = [m for m in env["ir.model"].browse(ids).mapped("model")
          if m in env and not env[m]._abstract and not env[m]._transient and env[m]._auto]
def value(f):
    if f.type == "many2one":
        return env[f.comodel_name].sudo().search([], limit=1).id
    if f.type == "selection":
        return (f.get_values(env) or [False])[0]
    return {"char": "Try", "text": "Try", "html": "<p>Try</p>", "integer": 1, "float": 1.0, "monetary": 1.0,
            "boolean": True, "date": fields.Date.add(fields.Date.today(), days=365) if __import__("re").search(r"(?:^|_)(?:end|stop|to|expir\w*|until|valid\w*|deadline)(?:_|$)", getattr(f, "name", "") or "") else fields.Date.today(),
            "datetime": fields.Datetime.add(fields.Datetime.now(), days=365) if __import__("re").search(r"(?:^|_)(?:end|stop|to|expir\w*|until|valid\w*|deadline)(?:_|$)", getattr(f, "name", "") or "") else fields.Datetime.now()}.get(f.type)
out = {}
for m in models:
    M = env[m].sudo()
    rec = M.search([], order="id desc", limit=1)
    if not rec:
        try:
            with env.cr.savepoint():
                defaults = M.default_get(list(M._fields))
                rec = M.create({n: value(f) for n, f in M._fields.items()
                                if f.required and f.store and not f.compute and n not in defaults})
        except Exception:
            continue
    if hasattr(rec, "_portal_ensure_token"):
        try:
            rec._portal_ensure_token()
        except Exception:
            pass
    for n, f in M._fields.items():
        # a token the module sets only when it queues the real thing (e.g. access_token set in its
        # queue method): give the record one, as that method would, so the webhook finds its record
        if "token" in n and f.type == "char" and f.store and not f.compute and not f.related and not rec[n]:
            try:
                with env.cr.savepoint():
                    rec[n] = secrets.token_urlsafe(24)
            except Exception:
                pass
    toks = {n: rec[n] for n, f in M._fields.items() if "token" in n and f.type == "char" and f.store and rec[n]}
    out[m] = {"id": rec.id, "tokens": toks}
# the module's own settings filled in: an outside service only calls a configured module, and a webhook that stops
# at "no auth token set" never reaches the code that handles the call (where a crash may sit)
S = env["res.config.settings"]
ICP = env["ir.config_parameter"].sudo()
names = [d.name.split("__", 1)[1] for d in env["ir.model.data"].search([("module", "=", MOD), ("model", "=", "ir.model.fields"),
                                                                        ("name", "=like", "field_res_config_settings__%")])]
for n in names:
    f = S._fields.get(n)
    if f is None or f.type not in ("char", "boolean"):
        continue
    dummy = "True" if f.type == "boolean" else "trysecret0123456789"
    key = getattr(f, "config_parameter", None)
    if key:
        p = ICP.search([("key", "=", key)], limit=1)
        if not p:
            ICP.create({"key": key, "value": dummy})
        elif not p.value or p.value == "False":
            p.value = dummy
    elif f.related and f.related.startswith("company_id."):
        target = f.related.split(".", 1)[1]
        if "." not in target and target in env.company._fields and not env.company[target]:
            env.company.sudo()[target] = True if f.type == "boolean" else dummy
env.flush_all()                         # the request threads read the same test cursor
'''


# signed like the outside services sign their calls (dummy values: a correct module refuses them with a 4xx; a module
# that crashes WHILE checking the signature shows a 5xx)
SIGNED = {"X-Twilio-Signature": "dHJ5c2lnbmF0dXJl", "Stripe-Signature": "t=1,v1=00", "X-Hub-Signature-256": "sha256=00"}


def _model_for(param, recs):
    """the record for a URL parameter: call_id -> voice.agent.call, claim -> warranty.claim, else the only model"""
    word = re.sub(r"_?(id|ids)$", "", param)
    hits = [m for m in recs if word and (word in m.split(".") or m.endswith("." + word) or word in m.replace(".", "_"))]
    if hits:
        return min(hits, key=len)
    return next(iter(recs)) if len(recs) == 1 else None


def fill(url, recs):
    """-> (url with real ids and tokens, token for the form, model used or None)"""
    used, token = None, None
    def one(m):
        nonlocal used, token
        conv, name = m.group(1) or "", m.group(2)
        mm = re.match(r"model\(['\"]([\w.]+)['\"]\)", conv)
        model = mm.group(1) if mm and mm.group(1) in recs else _model_for(name, recs)
        if "token" in name:
            r = recs.get(used or model or "", {})
            token = token or next(iter(r.get("tokens", {}).values()), None)
            return token or "x"
        if model:
            used = used or model
            if not token:
                token = next(iter(recs[model].get("tokens", {}).values()), None)
            return str(recs[model]["id"])
        return "1" if conv.startswith("int") else "x"
    return re.sub(r"<(?:(\w+(?:\([^)]*\))?):)?(\w+)>", one, url), token, used


def request_for(url, kind, recs):
    """-> (url with real ids and tokens, body, headers): the call the outside service would send"""
    import json
    import urllib.parse
    real, tok, _used = fill(url, recs)
    if kind == "json":
        return real, json.dumps({"jsonrpc": "2.0", "method": "call", "params": {}}).encode(), {
            "Content-Type": "application/json", **SIGNED}
    form = {"CallSid": "CA0", "CallStatus": "completed", "From": "+15550000000", "To": "+15550000001", "Digits": "1",
            "token": tok or "x", "access_token": tok or "x"}
    return real, urllib.parse.urlencode(form).encode(), {"Content-Type": "application/x-www-form-urlencoded", **SIGNED}


if __name__ == "__main__":
    recs = {"voice.agent.call": {"id": 7, "tokens": {"access_token": "T0K"}}, "voice.agent": {"id": 3, "tokens": {}}}
    assert fill("/voice/turn/<int:call_id>", recs) == ("/voice/turn/7", "T0K", "voice.agent.call"), fill("/voice/turn/<int:call_id>", recs)
    assert fill("/voice/<int:call_id>/<string:token>", recs)[0] == "/voice/7/T0K"
    assert fill("/v/<model('voice.agent'):agent>", recs)[0] == "/v/3"
    assert fill("/x/<int:other_id>", {"a.b": {"id": 2, "tokens": {}}})[0] == "/x/2"       # the only model
    assert fill("/x/<int:zzz_id>", recs)[0] == "/x/1"                                     # no match: as before
    print("ok")
