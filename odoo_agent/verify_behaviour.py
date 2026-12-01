"""Behaviour checks for new modules: settings nothing reads, webhooks that verify nothing, times without a timezone and\nunlinked meetings, prompts / knowledge that never reach the outside service."""
import ast
import difflib
import functools
import json
import os
import re
import subprocess
import sys

from .cmd_where import all_member_names, chain_models, member_hits, own_classes
from .types import Types
from .verify_traps4 import _model_of
from .verify_module import _class_models, _model_at, _module_defs, _module_py_text, is_new_module, ROUTE_AUTH, WRITES  # noqa: F401


HOUSEKEEPING = {"name", "active", "sequence", "company_id", "currency_id", "color", "display_name", "state", "note",
                "description", "user_id", "partner_id", "date", "create_date", "write_date"}


# where a setting usually lives; a plain data field on a normal model (amount, lead_id) shown in a form is not one
SETTINGS_MODEL = re.compile(r"^res\.(company|config\.settings)$|(^|[._])(config\w*|settings?|profiles?|campaigns?|rules?|"
                            r"personas?|polic(y|ies))([._]|$)")


@functools.lru_cache(maxsize=None)
def _outside_readers(moddir):
    """What reads a field besides the module's Python: its JS, its XML (QWeb expressions only: a form's <field/>
    just shows it), the mixins it inherits (crm.lead's mail.tracking.duration.mixin reads
    crm.stage.rotting_threshold_days) and the modules it depends on (crm's settings write sales_team.* keys)."""
    xml, js = [], []
    for root, _d, files in os.walk(moddir):
        for f in files:
            if f.endswith((".xml", ".js")) and "tests" not in os.path.relpath(root, moddir).split(os.sep):
                (xml if f.endswith(".xml") else js).append(open(os.path.join(root, f), encoding="utf-8", errors="ignore").read())
    mixin_src, deps = "", set()
    try:
        from .verify import closure, index_for
        ix = index_for(os.path.join(moddir, "__manifest__.py"))
        py = "\n".join(t for _p, t in _module_py_text(moddir, {}))
        files = {r[4] for m in set(re.findall(r"['\"]([\w.]*mixin[\w.]*)['\"]", py)) for r in own_classes(ix, m)}
        mixin_src = "\n".join(open(f, encoding="utf-8", errors="ignore").read() for f in files
                               if f and os.path.isfile(f) and not f.startswith(moddir + os.sep))
        man = ast.literal_eval(open(os.path.join(moddir, "__manifest__.py"), encoding="utf-8").read())
        deps = set().union(*(closure(ix, d) for d in man.get("depends") or []))
    except (Exception, SystemExit):  # noqa: BLE001  (no index (it exits outside a checkout) / odd manifest: judge from the module alone)
        pass
    return "\n".join(xml), "\n".join(js), mixin_src, deps


def _const_str(node, consts):
    """A string built from literals and module constants ('a.' + 'b', PARAM + 'b'), else None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return consts.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _const_str(node.left, consts), _const_str(node.right, consts)
        return a + b if a is not None and b is not None else None
    return None


def check_dead_settings(lines, added, moddir, vfs):
    """A field / setting the module adds that no code reads: shown in a view, does nothing (a configured prompt that
    never reaches the call, a retries setting nobody uses). Users count it as a missing feature."""
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    texts, out, model_at = None, [], _model_at(lines)
    # module-level string constants: config_parameter=PARAM + 'rest_enabled' with PARAM = 'shop_x.'
    consts = {n.targets[0].id: n.value.value for n in tree.body if isinstance(n, ast.Assign) and len(n.targets) == 1
              and isinstance(n.targets[0], ast.Name) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Call) and getattr(node.value.func, "attr", "") and node.lineno in added
                and isinstance(getattr(node.value.func, "value", None), ast.Name) and node.value.func.value.id == "fields"):
            continue
        name, ftype = node.targets[0].id, node.value.func.attr
        kw = {k.arg: k.value for k in node.value.keywords}
        if name in HOUSEKEEPING or ftype in ("One2many", "Many2many", "Properties") or {"compute", "related", "inverse"} & set(kw):
            continue
        key = _const_str(kw.get("config_parameter"), consts)
        model = model_at(node.lineno) or ""
        # module_* installs a module, group_* sets an implied group: the settings framework itself acts on them
        if model == "res.config.settings" and name.startswith(("module_", "group_")):
            continue
        # default_model= stores an ir.default (l10n_be_hr_payroll's default_fuel_card), selection_add= extends a field
        # another module reads (l10n_us_check_printing's account_check_printing_layout), search= is a filter field
        # (timesheet_grid's is_my_department_rule), readonly=True is not configured by anyone (hr_payroll's
        # created_by_user), a *_description text is there to be read by people (hr_payroll's input_description)
        if {"default_model", "selection_add", "search"} & set(kw) or name.endswith(("_description", "_note", "_help")) \
                or getattr(kw.get("readonly"), "value", None) is True:
            continue
        if not (key or SETTINGS_MODEL.search(model) or PROMPTY.search(name)):
            continue                                  # plain data on a normal model: showing it is its use
        # tests fill every field in: that is not the module using it
        texts = texts if texts is not None else [(p, t) for p, t in _module_py_text(moddir, vfs) if "/tests/" not in p]
        defline = lines[node.lineno - 1]
        used = False
        for p, text in texts:
            body = text.replace(defline, "") if p.endswith(os.path.basename(moddir)) or defline in text else text
            # keys built from a prefix: PARAM = 'voice_ai.'; get_str(PARAM + 'max_calls')
            prefix, _dot, leaf = (key or "").rpartition(".")
            if re.search(rf"\b{re.escape(name)}\b", body) or (key and key in body) \
                    or (prefix and re.search(rf"['\"]{re.escape(leaf)}['\"]", body) and prefix + "." in body):
                used = True
                break
        if not used:
            xml, js, mixin_src, deps = _outside_readers(moddir)
            word = rf"\b{re.escape(name)}\b"
            # rule.x in the python code a data record carries (l10n_ch_hr_payroll's salary rules read
            # rule.l10n_ch_13th_month_included in amount_python_compute)
            used = re.search(rf"""\bt-[\w-]+="[^"]*{word}|\bt-[\w-]+='[^']*{word}""", xml) or re.search(word, js) \
                or re.search(rf"\.{re.escape(name)}\b", xml) \
                or re.search(word, mixin_src) or (key and key.split(".")[0] in deps) \
                or _dynamic_name(name, texts) or _dependents_read(moddir, name) or _upstream_field(moddir, model, name, deps)
        if not used:
            what = f"setting {name!r} (config_parameter {key!r})" if key else f"field {name!r}"
            out.append((node.lineno, "WARN", "dead-setting", f"{what} is defined (and maybe shown) but no code of the module "
                        "reads it: it does nothing. Wire it into the code it configures (e.g. send it with the call / use it "
                        "in the cron), or remove it"))
    return out


VERIFY_WORDS = re.compile(r"(?i)token|secret|signature|hmac|compare_digest|consteq|RequestValidator|api_key|apikey|"
                          r"passw|pwd|uuid|_check_\w*|_verify\w*|_validate\w*|authenticat")


SKIPPABLE = re.compile(r"(?i)\bif\s+(not\s+)?\w*(token|secret|key)\w*\s+and\b|\bif\s+\w*(token|secret|key)\w*\s*:\s*$"
                       r"|\bif\s+\w*(token|secret|key)\w*\s+and\s+"
                       r"|\bif\s+not\s+\w*(token|secret|key)\w*\s*:\s*(#[^\n]*)?\n\s*return\s+True\b", re.M)


PLAIN_COMPARE = re.compile(r"(?i)\w*(token|secret|signature)\w*\s*[!=]=\s*\w|\w\s*[!=]=\s*\w*(token|secret|signature)\w*")


def route_writes(body, own):
    """The route changes data: an ORM write, sudo(), a chatter post, or a call into the module's own code (`own`)."""
    return bool(WRITES.search(body) or re.search(r"\.(sudo|unlink)\(", body) or set(re.findall(r"\.(\w+)\(", body)) & own)


def check_webhooks(lines, added, new_module=True):
    """A public callback route (auth='public' / 'none' with csrf=False) must verify its caller, always, with a
    constant-time compare: an optional token, `==`, or nothing at all lets anyone write into the database."""
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    src = "\n".join(lines)
    funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    out = []
    for fn in funcs.values():
        deco = " ".join(ast.get_source_segment(src, d) or "" for d in fn.decorator_list)
        if not (ROUTE_AUTH.search(deco) and re.search(r"csrf\s*=\s*False", deco)):
            continue
        if not any(ln in added for ln in range(fn.lineno, (fn.end_lineno or fn.lineno) + 1)):
            continue
        body = ast.get_source_segment(src, fn) or ""
        # verification often lives in a helper the route calls: judge route + helpers together
        helpers = [funcs[n] for n in re.findall(r"\.(\w+)\(", body) if n in funcs and VERIFY_WORDS.search(n)]
        text = body + "\n".join(ast.get_source_segment(src, h) or "" for h in helpers)
        where = f"route {fn.name}"
        if re.search(r"<[^>]*(token|uuid|secret|key)[^>]*>", deco):
            continue                                  # a secret in the URL itself (/web/hook/<rule_uuid>)
        # another decorator checks the caller (pos_platform_order_grabfood: @auth.require_oauth above the route)
        if any(VERIFY_WORDS.search(d) or re.search(r"(?i)auth|require", d)
               for d in (ast.get_source_segment(src, x) or "" for x in fn.decorator_list) if "route" not in d):
            continue
        # a visitor's browser form that checks CSRF itself (appointment appointment_form_submit: validate_csrf only for
        # logged-in sessions, embedded forms lose the cookie): not a server-to-server callback
        if "validate_csrf(" in body:
            continue
        # an OAuth redirect (code + state): the provider's one-time state is the caller check, usually done in the
        # model method the route hands it to (an OAuth callback was warned 'verifies nothing' on two days)
        names = {a.arg for a in fn.args.args + fn.args.kwonlyargs} | set(re.findall(r"""\.get\(\s*['"](\w+)['"]""", body))
        if {"state", "code"} <= names and re.search(r"\(\s*[^)]*\bstate\b", body.split(":", 1)[-1]):
            continue
        if not VERIFY_WORDS.search(text.split(":", 1)[-1] if text else ""):
            if not new_module or not route_writes(body, set(funcs) - {fn.name}):
                continue                              # existing code may verify by fetching back; a read-only route is harmless
            # refuses unknown callers: an explicit 401 / 403 / AccessDenied (iot get_handlers: Unauthorized when no box has
            # that identifier; ai_mcp /oauth/token: AccessDenied from the code + PKCE redeem), or a record looked up from
            # the request and the route stops when none matches (iot receive_iot_log: _search_box(mac), if not: return)
            if re.search(r"\b(Unauthorized|Forbidden|AccessDenied)\b|status\s*=\s*40[13]\b|abort\(\s*40[13]", body) or \
                    re.search(r"(\w+)\s*=\s*[^\n]*(?:\.|\b)_?(?:search\w*|_get_by\w*|get_by\w*)\([^\n]*\n(?:[^\n]*\n)?"
                              r"\s*if\s+not\s+\1\b[^\n]*:\s*\n\s*(?:return|raise)\b", body):
                continue
            if re.search(r"website\s*=\s*True", deco) and re.search(r"type\s*=\s*['\"]json", deco):
                continue                              # the shop's own browser RPC (cart update): the visitor's session is the caller
            from .verify_calls import NOT_TWILIO, TWILIO_ROUTE
            if TWILIO_ROUTE.search(deco + body) and not NOT_TWILIO.search(deco + body):
                continue                              # check_twilio_signature reports it, naming the exact header check
            out.append((fn.lineno, "WARN", "webhook", f"{where} is public with csrf=False and verifies nothing: anyone can "
                        "call it. Check a shared secret or the provider's signature header (e.g. X-Twilio-Signature, "
                        "Stripe-Signature) and refuse (403) when it does not match"))
            continue
        if SKIPPABLE.search(text):
            out.append((fn.lineno, "WARN", "webhook", f"{where}: the caller check is skipped when the secret / token setting "
                        "is empty: refuse the request instead (an unset secret must not mean 'open')"))
        if PLAIN_COMPARE.search(text) and not re.search(r"compare_digest|consteq", text):
            out.append((fn.lineno, "WARN", "webhook", f"{where}: compare the token / signature with hmac.compare_digest "
                        "(or odoo.tools.misc.consteq), not ==: a plain compare leaks it by timing"))
    return out


PARSE_TIME = re.compile(r"\bstrptime\(|dateutil\.parser|\bparser\.parse\(|\bparse_datetime\(|fromisoformat\(|"
                        r"Datetime\.(to_datetime|from_string)\(")


def _call_args(body, i):
    """The text between the parentheses of the call whose name ends at body[i:] (balanced, may span lines)."""
    j = body.find("(", i)
    depth = 0
    for k in range(j, len(body)):
        depth += {"(": 1, ")": -1}.get(body[k], 0)
        if depth == 0:
            return body[j + 1:k], body[k + 1:k + 10]
    return body[j + 1:], ""


def _no_shift(body, m):
    """This parse moves no wall-clock time: only a date ('%Y-%m-%d', DEFAULT_SERVER_DATE_FORMAT, .date() after it), UTC text,
    Odoo's own UTC server text (DEFAULT_SERVER_DATETIME_FORMAT: account_external_tax's ICP date), or an offset the
    author chose to drop (dateutil ignoretz=True on an API's '+0000' time: social_facebook's created_time)."""
    args, after = _call_args(body, m.end() - 1 if body[m.end() - 1] == "(" else m.end())
    if re.search(r"\bignoretz\s*=\s*True|SERVER_DATETIME_FORMAT\b", args) or re.match(r"\s*\.date\(\)", after):
        return True
    # parser.parse(api_time).strftime(...) / .replace(tzinfo=None): the parsed offset is dropped on purpose, the same as
    # ignoretz=True (social_twitter / social_youtube social_stream: the API's '...Z' publish time)
    tail = body[body.find(args, m.end()) + len(args) + 1:][:40]
    if m.group(0).startswith(("dateutil", "parser")) and re.match(r"\s*\.(strftime\(|replace\(\s*tzinfo\s*=\s*None)", tail):
        return True
    # Datetime.from_string(<a parse above>.strftime(...)): the inner parse decides
    inner = PARSE_TIME.search(body, m.end(), m.end() + len(args)) if m.group(0).startswith("Datetime") else None
    if inner and _no_shift(body, inner):
        return True
    fmt = re.search(r",\s*(?:['\"]([^'\"]*)['\"]|(\w*DATE_FORMAT)\b)", args) if m.group(0).startswith("strptime") else None
    # a literal Z / %z in the format: the text is UTC or carries its offset (esg's ADEME '%Y-%m-%dT%H:%M:%SZ')
    return bool(fmt and (fmt.group(2) or not re.search(r"%[HIMSXcTp]", fmt.group(1)) or re.search(r"Z$|%z", fmt.group(1))))


def _date_only(body, m, ix):
    """The parsed value only ends up as a date: a local read only by format_date(), or the value of a create() key that
    is a fields.Date of the created model (l10n_employment_hero res_company: payPeriodEnding shown with format_date,
    datePaid stored in account.move.date)."""
    start = body.rfind("\n", 0, m.start()) + 1
    head = body[start:m.start()]
    var = re.match(r"\s*(\w+)\s*=\s*(?:datetime\.|fields\.|dateutil\.)?$", head)
    if var:
        rest = body[body.find("\n", m.end()):]
        uses = [u for u in re.finditer(rf"\b{re.escape(var.group(1))}\b", rest)]
        return bool(uses) and all(re.search(r"format_date\([^()]*$", rest[max(0, u.start() - 80):u.start()]) for u in uses)
    key = re.search(r"['\"](\w+)['\"]\s*:\s*(?:datetime\.|fields\.|dateutil\.)?$", head)
    made = re.search(r"\.env\[['\"]([\w.]+)['\"]\](?:\.sudo\(\))?\.create\(", body[:m.start()])
    if key and made and ix:
        from .cmd_query import field_defs
        codes = field_defs(ix, made.group(1), key.group(1))
        return bool(codes) and all(re.search(r"fields\.Date\(", c) for c in codes)
    return False


def _client_serialized(fn, deco, moddir):
    """The module's own web client sends this value: a JS file that calls this route (its URL) or this method (its
    name) and builds the dates with serializeDate / serializeDateTime, Odoo's UTC wire format (appointment
    calendar_view update_custom, accountant_knowledge audit_report copy_audit_report)."""
    if not moddir:
        return False
    keys = re.findall(r"['\"](/[\w/<>:.-]+)['\"]", deco) or [fn.name]
    for root, _d, files in os.walk(os.path.join(moddir, "static", "src")):
        for f in files:
            if f.endswith(".js"):
                try:
                    js = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                except OSError:
                    continue
                if re.search(r"\bserializeDate(Time)?\(", js) and any(f'"{k}"' in js or f"'{k}'" in js for k in keys):
                    return True
    return False


TZ_WORDS = re.compile(r"pytz|astimezone|ZoneInfo|zoneinfo|context_timestamp|tzinfo|\.localize\(|\btz\b|_tz\b|utc", re.I)


def _link_fields(ix, target, owner):
    """Fields of `target` (calendar.event) that point at `owner` (crm.lead -> opportunity_id), from this checkout."""
    if not ix or not owner:
        return []
    types = Types(ix)
    names = all_member_names(ix, chain_models(ix, target))
    return sorted(n for n in names if types.comodel(target, n) == owner)


def check_time_and_links(lines, added, model_of_line, ix=None, new_module=True, moddir=None):
    """A date / time parsed from text and stored with no timezone conversion in that function (the customer's
    '10 AM' becomes 10:00 UTC). And a calendar.event created from another record without linking it to that
    record (res_model + res_id, or opportunity_id for crm leads): it never shows on the lead."""
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    src, out = "\n".join(lines), []
    if re.search(r"^from odoo\.tests\b|^from odoo\.addons\.\w+\.tests\b", src, re.M):
        return out                                    # a test file: its meetings and dates are fixtures, not a feature
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        rng = range(fn.lineno, (fn.end_lineno or fn.lineno) + 1)
        if not any(ln in added for ln in rng):
            continue
        body = ast.get_source_segment(src, fn) or ""
        m = next((x for x in PARSE_TIME.finditer(body) if not _no_shift(body, x) and not _date_only(body, x, ix)), None)
        line = body[body.rfind("\n", 0, m.start()) + 1:body.find("\n", m.end())] if m else ""
        if m and "%H" not in line and re.search(r"\bdate\.fromisoformat|\.date\(\)|['\"]%[Yd][-/.]%m[-/.]%[dY]['\"]", line):
            m = None                                  # a date without a time: no timezone to convert
        external = re.search(r"\bkwargs\b|\brequest\.|\bpayload\b|\bparams\b|\.json\(\)|json\.loads\(|data\.get\(|"
                             r"response\b|result\.get\(", body)
        # stored: a create / write, or a field set on a record (`rec.date_start = `); not a local `start_date = `
        # handed to a search or the context (website_sale_renting's cart routes, the gantt's get_gantt_data)
        if new_module and m and external and not TZ_WORDS.search(body) and re.search(r"\.(create|write)\(|\.\w*(date|time|deadline)\w*\s*=(?!=)", body) \
                and not _client_serialized(fn, " ".join(ast.get_source_segment(src, d) or "" for d in fn.decorator_list), moddir):
            ln = fn.lineno + body[:m.start()].count("\n")
            out.append((ln, "WARN", "timezone", f"{fn.name}: a date / time parsed from text is stored with no timezone "
                        "conversion: Odoo stores UTC, so a customer's '10 AM' becomes 10:00 UTC. Convert from the user's "
                        "(or the customer's) timezone first (pytz / zoneinfo, then astimezone(UTC))"))
        dicts = {}                                    # event_vals = {...}; ...create(event_vals)
        for st in ast.walk(fn):
            if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name) \
                    and isinstance(st.value, ast.Dict):
                dicts[st.targets[0].id] = st.value
        for c in (n for n in ast.walk(fn) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "create"):
            recv = ast.get_source_segment(src, c.func.value) or ""
            # with_context(default_res_model=..., default_res_id=...) links it as well as the create keys do
            if "calendar.event" not in recv or not c.args or re.search(r"default_(res_model|res_id|opportunity_id)", recv):
                continue
            arg = c.args[0]
            d = arg if isinstance(arg, ast.Dict) else dicts.get(getattr(arg, "id", None))
            if d is None:
                continue
            keys = {k.value for k in d.keys if isinstance(k, ast.Constant)}
            # keys added later: vals['res_id'] = ... / vals.update(...)
            keys |= set(re.findall(rf"{re.escape(getattr(arg, 'id', '') or 'x')}\[['\"](\w+)['\"]\]\s*=", body))
            owner = model_of_line(c.lineno) or ("crm.lead" if re.search(r"crm\.lead|\blead\b|opportunit", body) else None)
            links = _link_fields(ix, "calendar.event", owner)
            if owner and owner != "calendar.event" and links and not set(links) & keys:
                out.append((c.lineno, "WARN", "link", f"a meeting created for {owner} does not set {' / '.join(links)}: "
                            f"res_model + res_id alone do not put it on the record (smart button, list of meetings); set "
                            f"{links[0]}"))
                continue
            if owner and owner != "calendar.event" and not {"res_id", "opportunity_id"} & keys:
                out.append((c.lineno, "WARN", "link", f"a meeting created from {owner} is not linked to the record: set "
                            "res_model + res_id (and opportunity_id for crm.lead) so it shows on it and in its smart button"))
    return out


PROMPTY = re.compile(r"(?i)(^|_)(prompt|knowledge|script|instructions?|guidelines?|faqs?|persona|playbook|briefing|"
                     r"context)(_|$)")


OUTBOUND = re.compile(r"\brequests\.(post|get|put|request)\(|urllib|httpx|http\.client|\.calls\.create\(|"
                      r"\bParameter\(|<Parameter|websocket|\.stream\(|json\s*=|data\s*=\s*json\.dumps")


def check_prompt_reach(lines, added, moddir, vfs):
    """Text the user writes for an outside service (a prompt, a knowledge base, an industry playbook) must reach
    the data sent to it. Field read only by views / the record itself = the agent never sees it."""
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    texts = [(p, t) for p, t in _module_py_text(moddir, vfs) if "/tests/" not in p]   # a test reading it sends nothing
    # functions that talk to the outside, plus the helpers they call (one hop): what they read reaches the service
    reach = ""
    funcs, methods = {}, {}
    for p, text in texts:
        try:
            t = ast.parse(text)
        except SyntaxError:
            continue
        for fn in (n for n in ast.walk(t) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            deco = " ".join("@" + (ast.get_source_segment(text, d) or "") for d in fn.decorator_list)
            funcs[fn.name] = deco + "\n" + (ast.get_source_segment(text, fn) or "")
        for cls in (n for n in t.body if isinstance(n, ast.ClassDef)):
            methods.setdefault(_model_of(cls), []).extend(
                " ".join("@" + (ast.get_source_segment(text, d) or "") for d in f.decorator_list) + "\n"
                + (ast.get_source_segment(text, f) or "")
                for f in cls.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)))
    # pushed (an outbound call) or pulled (a route the service calls to fetch it: a "knowledge API")
    outbound = [b for b in funcs.values() if OUTBOUND.search(b) or re.search(r"@(http\.)?route\(", b)]
    # callers of those send too: action_place_call -> api.register_session(self._build_session_payload()) (2 rounds)
    for _up in range(2):
        names = {n for n, b in funcs.items() if b in outbound}
        outbound += [b for b in funcs.values() if b not in outbound
                     and any(c in names for c in re.findall(r"\.(\w+)\(", b))]
    seen, frontier = set(), list(outbound)
    for _depth in range(4):                           # helpers of helpers: payload -> _build_prompt -> the field
        nxt = []
        for b in frontier:
            reach += b
            for name in re.findall(r"\.(\w+)\(", b):
                if name in funcs and name not in seen:
                    seen.add(name)
                    nxt.append(funcs[name])
        frontier = nxt
    if not outbound:
        return []
    # the models whose own methods talk to the service: a prompt-named field of another model is UI text for a person
    # or is handed on through helpers this check cannot follow (core: account_reports return_submission_wizard
    # 'instructions', hr_payroll hr_salary_rule 'user_instructions', ai ir_actions_server 'ai_action_prompt')
    sending = {m for m, bodies in methods.items() if any(b in outbound for b in bodies)}
    out = []
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        if _model_of(cls) not in sending:
            continue
        out += _unsent_fields(cls, added, reach)
    return out


def _unsent_fields(cls, added, reach):
    out = []
    for node in cls.body:
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Call) and getattr(node.value.func, "attr", "") in ("Text", "Html", "Char")
                and node.lineno in added):
            continue
        name = node.targets[0].id
        kw = {k.arg for k in node.value.keywords}
        if not PROMPTY.search(name) or {"compute", "related"} & kw or re.search(rf"\b{re.escape(name)}\b", reach):
            continue
        out.append((node.lineno, "WARN", "not-sent", f"{name!r} reads like text for the outside service (prompt / knowledge / "
                    "playbook) but no code that calls the service (or a helper it calls) uses it: the agent never sees it. "
                    "Send it with the call (payload / stream parameters) or remove it"))
    return out


def check_dropped_keys(lines, added, moddir, vfs):
    """Path-aware: prompt / knowledge text put into a dict a builder returns, where every caller of that builder
    only picks OTHER keys and never passes the whole dict on: the live call never gets it (for example the payload
    holds 'system_prompt' and the route reads only 'industry_code' and 'contact_name')."""
    texts = [(p, t) for p, t in _module_py_text(moddir, vfs) if "/tests/" not in p]   # a test reading it sends nothing
    funcs = {}
    for p, text in texts:
        try:
            t = ast.parse(text)
        except SyntaxError:
            continue
        for fn in (n for n in ast.walk(t) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            funcs.setdefault(fn.name, []).append((fn, text))
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    fields_here = {n.targets[0].id: n.lineno for n in ast.walk(tree)
                   if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)
                   and isinstance(n.value, ast.Call) and getattr(n.value.func, "attr", "") in ("Text", "Html", "Char")
                   and n.lineno in added and PROMPTY.search(n.targets[0].id)}
    out = []
    for field, line in fields_here.items():
        # helpers that turn the field into text (industry._format_prompt(lead) reads system_prompt_template and returns
        # a string) carry it too: a call to one counts as reading the field (up to 3 hops)
        pat = rf"\.{re.escape(field)}\b"
        for _hop in range(3):
            carriers = {name for name, defs in funcs.items() for fn, text in defs
                        if re.search(pat, ast.get_source_segment(text, fn) or "")
                        and not OUTBOUND.search(ast.get_source_segment(text, fn) or "")
                        and (rets := [r for r in ast.walk(fn) if isinstance(r, ast.Return) and r.value is not None])
                        and not any(isinstance(r.value, ast.Dict) for r in rets)}
            new = "|".join(rf"\.{re.escape(c)}\(" for c in sorted(carriers) if rf"\.{re.escape(c)}\(" not in pat)
            if not new:
                break
            pat += "|" + new
        verdicts = []                                   # per function that reads the field: reaches / dropped / unknown
        for name, defs in funcs.items():
            for fn, text in defs:
                body = ast.get_source_segment(text, fn) or ""
                if not re.search(pat, body):
                    continue
                if OUTBOUND.search(body):
                    verdicts.append("reaches")
                    continue
                # the value may go through a local first: system_prompt = industry.system_prompt ... {'system_prompt': system_prompt}
                local = {}
                for a in (n for n in ast.walk(fn) if isinstance(n, (ast.Assign, ast.AugAssign))):
                    for t in (a.targets if isinstance(a, ast.Assign) else [a.target]):
                        if isinstance(t, ast.Name):
                            local[t.id] = local.get(t.id, "") + (ast.get_source_segment(text, a.value) or "")
                src_of = lambda v: (ast.get_source_segment(text, v) or "") + "".join(
                    local.get(n.id, "") for n in ast.walk(v) if isinstance(n, ast.Name))
                keys = [k.value for r in ast.walk(fn) if isinstance(r, ast.Return) and isinstance(r.value, ast.Dict)
                        for k, v in zip(r.value.keys, r.value.values) if isinstance(k, ast.Constant)
                        and re.search(pat, src_of(v))]
                if not keys:
                    verdicts.append("unknown")
                    continue
                key = keys[0]
                used, callers = False, 0
                for cdefs in funcs.values():
                    for cfn, ctext in cdefs:
                        cbody = ast.get_source_segment(ctext, cfn) or ""
                        if not re.search(rf"\.{re.escape(name)}\(", cbody) or cfn is fn:
                            continue
                        callers += 1
                        var = re.search(rf"(\w+)\s*=\s*[\w.()\[\]'\"]*\.{re.escape(name)}\(", cbody)
                        if not var:
                            used = True                 # result used inline (sent / returned directly): assume it goes on
                            break
                        v = re.escape(var.group(1))
                        if re.search(rf"{v}\[['\"]{re.escape(key)}['\"]\]|{v}\.get\(['\"]{re.escape(key)}['\"]|\*\*{v}\b|"
                                     rf"json\.dumps\({v}\b|json\s*=\s*{v}\b|data\s*=\s*{v}\b|return\s+{v}\b|"
                                     rf"{v}\.items\(\)|{v}\.update\(|\({v}\)", cbody):
                            used = True
                            break
                    if used:
                        break
                verdicts.append("reaches" if used or not callers else f"dropped:{name}:{key}")
        dropped = [v for v in verdicts if v.startswith("dropped")]
        if dropped and not any(v == "reaches" for v in verdicts):
            _d, fname, key = dropped[0].split(":")
            out.append((line, "WARN", "not-sent", f"{field!r} is put in {fname}()'s result as {key!r}, but every caller of "
                        f"{fname}() reads other keys and never passes the whole result on: the live call never gets it. "
                        f"Send {key!r} with the call (e.g. as a stream parameter or in the request) or fetch it in the "
                        "service from a route"))
    return out


# ── dead-setting: readers the module's own text does not name ──
def _dynamic_name(name, texts):
    """The field is read by a built name: l10n_tr_nilvera_einvoice reads
    self.env.company[f"l10n_tr_{invoice_channel}_{journal_type}_last_fetched_date"]."""
    for _p, text in texts:
        for fs in re.findall(r"""\bf(["'])((?:(?!\1).)*\{(?:(?!\1).)*)\1""", text):
            parts = re.split(r"\{[^}]*\}", fs[1])
            # a literal piece after the first {..} (not a bare prefix: f"l10n_be_{a}_{b}" names half the module)
            if max(map(len, parts[1:]), default=0) >= 4 and re.fullmatch(r"\w+".join(map(re.escape, parts)), name):
                return True
    return False


@functools.lru_cache(maxsize=None)
def _dependents(moddir):
    """Folders of the modules that depend on this one directly (they read what it adds)."""
    me = os.path.basename(moddir.rstrip(os.sep))
    try:
        from .verify import index_for
        ix = index_for(os.path.join(moddir, "__manifest__.py"))
        users = {m for m, deps in ix.depends.items() if me in deps}
        return tuple(p.rstrip(os.sep) for p, _r, m, _s in ix.paths if m in users and os.path.isdir(p))
    except (Exception, SystemExit):  # noqa: BLE001  (no index: the module alone)
        return ()


def _dependents_read(moddir, name):
    """A module built on this one reads the field: l10n_au_hr_payroll_account reads l10n_au_hr_payroll's
    company.l10n_au_bms_id. Their views only show it, so code (py / js) and python inside data XML count."""
    dirs = _dependents(moddir)
    if not dirs:
        return False
    grep = lambda pat, *inc: subprocess.run(["grep", "-rEl", "--exclude-dir=tests", *inc, pat, *dirs],
                                            capture_output=True, text=True).stdout.strip()
    return bool(grep(rf"\.{name}\b|['\"]{name}['\"]", "--include=*.py", "--include=*.js")
                or grep(rf"\.{name}\b", "--include=*.xml"))


def _upstream_field(moddir, model, name, deps):
    """A field a module it depends on defines, redefined here (tracking=True added: l10n_ch_hr_payroll_elm_transmission's
    l10n_ch_5_cents_rounding): that module reads it, this one adds no setting."""
    me = os.path.basename(moddir.rstrip(os.sep))
    try:
        from .verify import index_for
        ix = index_for(os.path.join(moddir, "__manifest__.py"))
        return any(h["module"] != me and h["module"] in deps for h in member_hits(ix, model, name)[0])
    except (Exception, SystemExit):  # noqa: BLE001  (no index: the module alone)
        return False

