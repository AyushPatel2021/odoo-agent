"""Self-check: python3 -m odoo_agent.verify_integrations

Integration mistakes (portal rules, currencies, outside calls and webhooks, routes, overrides), as checks on the code:

  portal-partner      portal rule `partner_id = user.partner_id` while the module stores / searches the COMMERCIAL
                      partner: a contact person of a company customer sees none of the company's records
  portal-responsible  a 'Responsible' user field defaults to the current user and the portal controller creates the
                      record with sudo() without setting it: the CUSTOMER becomes the responsible and gets the
                      reminders
  currency-mix        amount_residual (document currency) divided by / combined with amount_total_signed or a
                      balance (company currency): every foreign-currency document gets a wrong share
  cron-commit         a scheduled job places outside calls (dials, sends) in a loop with no commit while the service
                      calls the module's webhook back: the webhook reads the record before the job commits
  webhook-timeout     a webhook of a voice call waits up to N s for an outside service (an AI): Twilio waits 15 s for
                      the reply, then hangs up
  dup-industry        the module creates a res.partner.industry Odoo already ships: partners carry Odoo's, the copy
                      never matches them
"""
import ast
import functools
import os
import re

OUTBOUND = re.compile(r"\brequests\.(get|post|put|patch|delete|request)\(|urllib\.request|http\.client|"
                      r"\bSession\(\)\.(get|post|request)\(")
VOICE = re.compile(r"<Response\b|VoiceResponse\(|<Gather\b|<Say\b|ConversationRelay")   # the module answers calls


def _files(moddir, ext):
    for r, ds, fs in os.walk(moddir):
        ds[:] = [d for d in ds if d not in ("tests", "static", "__pycache__")]
        for f in fs:
            if f.endswith(ext):
                p = os.path.join(r, f)
                yield p, open(p, encoding="utf-8", errors="ignore").read()


def _funcs(moddir, vfs=None):
    """{name: [(path, lineno, source, decorators)]} of every function of the module (every same-named one)."""
    if not vfs:                                       # files on disk do not change during one check: parse once
        return _funcs_on_disk(moddir)
    return _parse_funcs(moddir, vfs)


@functools.lru_cache(maxsize=32)
def _funcs_on_disk(moddir):
    return _parse_funcs(moddir, None)


@functools.lru_cache(maxsize=32)
def _module_text(moddir):
    return "".join(t for _p, t in _files(moddir, ".py")), "".join(t for _p, t in _files(moddir, ".xml"))


def _parse_funcs(moddir, vfs):
    out = {}
    for p, t in _files(moddir, ".py"):
        t = "\n".join(vfs[p]) if vfs and p in vfs else t
        try:
            tree = ast.parse(t)
        except SyntaxError:
            continue
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                deco = " ".join(ast.get_source_segment(t, x) or "" for x in fn.decorator_list)
                out.setdefault(fn.name, []).append((p, fn.lineno, ast.get_source_segment(t, fn) or "", deco))
    return out


def _reach(funcs, start, hops=5):
    """every function reachable from `start` (method and plain calls)."""
    seen, todo = set(), list(start)
    for _h in range(hops):
        nxt = []
        for n in todo:
            if n in seen or n not in funcs:
                continue
            seen.add(n)
            for _p, _l, src, _d in funcs[n]:
                nxt += [c for c in re.findall(r"(?:\.|(?<![\w.]))(\w+)\(", src) if c in funcs]
        todo = nxt
    return seen


def _routes(funcs, public_only=True):
    """http routes of the module (public / none auth only by default: what an outside service calls)."""
    return [n for n, entries in funcs.items() for _p, _l, _s, deco in entries if re.search(r"\broute\(", deco)
            and (not public_only or re.search(r"auth\s*=\s*['\"](public|none)['\"]", deco))]


# ── portal-partner (claims stored on the commercial partner, the portal rule compares the user's own) ──
PORTAL_EQ = re.compile(r"\(\s*['\"](\w+)['\"]\s*,\s*['\"]=['\"]\s*,\s*user\.partner_id(?:\.id)?\s*\)")


def check_portal_partner(path, lines, added, moddir):
    text = "\n".join(lines)
    if not (path.endswith(".csv") or path.endswith(".xml")):
        return []
    code = _module_text(moddir)[0]
    if "commercial_partner_id" not in code:
        return []
    cvars = set(re.findall(r"(\w+)\s*=\s*[^\n]*commercial_partner_id", code))   # partner = user...commercial_partner_id
    out = []
    for i, line in enumerate(lines, 1):
        if i not in added:
            continue
        portal = "group_portal" in line or (path.endswith(".xml") and "group_portal" in text and "domain_force" in line)
        m = PORTAL_EQ.search(line)
        # only when the module fills / searches THAT field with the commercial partner (core's per-contact records,
        # payment tokens and mail notifications, compare the user's own contact on purpose)
        f = m.group(1) if m else ""
        fed = m and re.search(rf"['\"]{f}['\"]\s*:\s*[^,\n)]*"
                              rf"(commercial_partner_id|\b(?:{'|'.join(map(re.escape, cvars)) or '_none_'})\b)", code)
        if portal and m and fed:
            out.append((i, "ERROR", "portal-partner", f"the portal rule shows a customer only records whose {m.group(1)} "
                        "is the user's OWN contact, but the module stores and searches the commercial partner "
                        "(commercial_partner_id): a contact person of a company customer sees none of the company's "
                        f"records. Use [('{m.group(1)}', 'child_of', user.commercial_partner_id.id)] like core "
                        "(sale/security: message_partner_ids child_of commercial partner)"))
    return out


# ── portal-responsible (user_id default env.user, the portal controller creates with sudo() without it) ──
def _env_user_defaults(moddir):
    """{model: [field]} of Many2one('res.users') fields that default to the current user."""
    out = {}
    for _p, t in _files(moddir, ".py"):
        for cls in re.split(r"\n(?=class )", t):
            name = re.search(r"_name\s*=\s*['\"]([\w.]+)['\"]", cls) or re.search(r"_inherit\s*=\s*['\"]([\w.]+)['\"]", cls)
            if not name:
                continue
            for m in re.finditer(r"^\s+(\w+)\s*=\s*fields\.Many2one\(\s*(?:comodel_name\s*=\s*)?['\"]res\.users['\"]"
                                 r"(?:(?!\n\s+\w+\s*=\s*fields\.).)*?default\s*=\s*lambda\s+self\s*:\s*self\.env\.(user|uid)\b",
                                 cls, re.M | re.S):
                out.setdefault(name.group(1), []).append(m.group(1))
    return out


def check_portal_responsible(path, lines, added, moddir):
    if not path.endswith(".py") or "/controllers/" not in path:
        return []
    defaults = _env_user_defaults(moddir)
    text = "\n".join(lines)
    out = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    user_spans = [(fn.lineno, fn.end_lineno) for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                  for deco in [" ".join(ast.get_source_segment(text, x) or "" for x in fn.decorator_list)]
                  if re.search(r"\broute\(", deco) and not re.search(r"auth\s*=\s*['\"](public|none)['\"]", deco)]
    for m in re.finditer(r"env\[['\"]([\w.]+)['\"]\]\.sudo\(\)\.create\(\s*(\{.*?\})\s*\)", text, re.S):
        at = text.count("\n", 0, m.start()) + 1
        if not any(a <= at <= b for a, b in user_spans):
            continue                                  # not a logged-in customer's route
        model, vals = m.group(1), m.group(2)
        for field in defaults.get(model, []):
            if not re.search(rf"['\"]{field}['\"]\s*:", vals):
                ln = text.count("\n", 0, m.start()) + 1
                if ln in added:
                    out.append((ln, "ERROR", "portal-responsible", f"{model}.{field} defaults to the current user, and "
                                "this route creates the record with sudo() as the portal customer without setting it: the "
                                "CUSTOMER becomes the responsible, so reminders, activities and escalations go to the "
                                f"customer. Set '{field}' here (the team's default responsible from the settings, or "
                                "False and assign it later)"))
                break
    return out


# ── currency-mix (1 - amount_residual / amount_total_signed) ──
def check_currency_mix(path, lines, added):
    """`move.amount_residual / move.amount_total_signed`, also through a variable (`total = abs(move.amount_total_
    signed)` then `move.amount_residual / total`). One record, two amounts, two currencies: wrong for foreign
    documents. The same amount in both currencies (amount_total_signed / amount_total) is the RATE: quiet."""
    if not path.endswith(".py") or "/tests/" in path:
        return []
    doc = re.compile(r"\b(\w+)\.amount_(residual|total|untaxed|tax)\b(?!_signed|_in_currency|_currency)")
    comp = re.compile(r"\b(\w+)\.amount_(residual|total|untaxed|tax)_signed\b")
    out, held = [], {}                              # variable -> (record, 'doc' / 'company', amount)
    for i, line in enumerate(lines, 1):
        code = line.split("#", 1)[0]
        if re.match(r"\s*def ", code):
            held = {}
        a_ = re.match(r"\s*(\w+)\s*=\s*(.+)", code)
        rhs = a_.group(2) if a_ else code
        if a_ and "/" not in rhs:
            d, c = doc.findall(rhs), comp.findall(rhs)
            if len(d) + len(c) == 1:
                held[a_.group(1)] = (d[0][0], "doc", d[0][1]) if d else (c[0][0], "company", c[0][1])
        if "/" not in rhs:
            continue
        pairs = [(r, "doc", k) for r, k in doc.findall(rhs)] + [(r, "company", k) for r, k in comp.findall(rhs)]
        pairs += [held[n] for n in set(re.findall(r"\b(\w+)\b", rhs)) if n in held]
        for rec in {p[0] for p in pairs}:
            ds = {k for r, side, k in pairs if r == rec and side == "doc"}
            cs = {k for r, side, k in pairs if r == rec and side == "company"}
            if i in added and ds and cs and ds != cs:
                out.append((i, "ERROR", "currency-mix", f"{rec}.amount_{'/'.join(sorted(ds))} is in the document's "
                            f"currency and {rec}.amount_{'/'.join(sorted(cs))}_signed in the company's: for an EUR "
                            "invoice in a USD company the share is wrong. Take both from the same side: amount_residual "
                            "/ amount_total, or amount_residual_signed / amount_total_signed (account/models/account_move.py)"))
                break
    return out


# ── cron-commit and webhook-timeout ──
@functools.lru_cache(maxsize=8)
def _has_commit_progress(src):
    p = os.path.join(src or "", "odoo", "addons", "base", "models", "ir_cron.py")
    return os.path.exists(p) and "def _commit_progress" in open(p, encoding="utf-8").read()


def check_cron_commit(ix, path, lines, added, moddir, vfs):
    if not path.endswith(".py"):
        return []
    funcs = _funcs(moddir, vfs)
    if not _routes(funcs):
        return []                                     # no webhook to race with
    jobs = set()
    for t in [_module_text(moddir)[1]]:
        for rec in re.findall(r'<record\b[^>]*model="ir\.cron"[^>]*>.*?</record>', t, re.S):
            jobs |= set(re.findall(r"\bmodel\.(\w+)\(", rec))
    out = []
    for job in sorted(jobs & set(funcs)):
        p, ln, src, _deco = funcs[job][0]
        if os.path.abspath(p) != os.path.abspath(path) or not any(x in added for x in range(ln, ln + src.count("\n") + 1)):
            continue
        reach = _reach(funcs, [job])
        bodies = [e[2] for n in reach for e in funcs[n]]
        loops = any(isinstance(x, ast.For) for b in bodies for x in ast.walk(ast.parse(_dedent(b))))
        calls_out = any(OUTBOUND.search(b) for b in bodies)
        commits = any(re.search(r"\bcr\.commit\(\)|_commit_progress\(", b) for b in bodies)
        # the request itself tells the service where to call back (Twilio 'Url' / 'StatusCallback', a callback_url
        # key) in the same function as the outside call: a field named webhook_url elsewhere is not it (core mail)
        callback = re.compile(r"['\"](Url|StatusCallback|status_callback|statusCallback|callback_url|callbackUrl)['\"]\s*:")
        calls_back = any(callback.search(e[2]) and any(OUTBOUND.search(x[2]) for c in _reach(funcs, [n], 3) for x in funcs[c])
                         for n in reach for e in funcs[n])
        if loops and calls_out and calls_back and not commits:
            how = "self.env['ir.cron']._commit_progress(1)" if _has_commit_progress(getattr(ix, "src", None)) \
                else "self.env.cr.commit()"
            out.append((ln, "ERROR", "cron-commit", f"the scheduled job {job} places outside calls in a loop inside ONE "
                        "transaction, while the service calls this module's webhook back within seconds: the webhook "
                        "does not see the new state yet (it reads 'queued' or no record) and a failure later in the loop "
                        f"rolls back calls already placed. Commit after each record ({how}), as core crons do"))
    return out


def _dedent(src):
    import textwrap
    return textwrap.dedent(src)


@functools.lru_cache(maxsize=32)
def _is_voice(moddir):
    return bool(VOICE.search("".join(_module_text(moddir))))


def check_webhook_timeout(path, lines, added, moddir, vfs):
    if not path.endswith(".py"):
        return []
    if not _is_voice(moddir):
        return []
    module_text = "".join(_module_text(moddir))
    funcs = _funcs(moddir, vfs)
    consts = {m.group(1): int(m.group(2)) for m in re.finditer(r"^([A-Z_]*TIMEOUT[A-Z_]*)\s*=\s*\(?\s*(\d+)", module_text, re.M)}
    reach = _reach(funcs, _routes(funcs))
    out = []
    entries = [(n, e) for n in sorted(reach) for e in funcs[n] if os.path.abspath(e[0]) == os.path.abspath(path)]
    for n, (p, ln, src, _deco) in entries:
        # the outside call may sit in a helper this function hands the timeout to (e.g. _request)
        out_here = OUTBOUND.search(src) or any(OUTBOUND.search(e[2]) for c in _reach(funcs, [n], 2) - {n} for e in funcs[c])
        for m in re.finditer(r"timeout\s*=\s*(\d+|[A-Z_]+)", src):
            val = int(m.group(1)) if m.group(1).isdigit() else consts.get(m.group(1), 0)
            if val >= 15 and out_here:
                line = ln + src.count("\n", 0, m.start())
                if line in added:
                    out.append((line, "ERROR", "webhook-timeout", f"{n} runs while the phone call waits for this "
                                f"webhook's reply and waits up to {val} s for an outside service: Twilio waits 15 s, "
                                "then plays an error and hangs up. Keep the call under 10 s (timeout=8) and answer "
                                "with a short fallback when it is slower"))
                break
    return out


# ── dup-industry (a module that seeds its own 'Manufacturing': standard partners never match it) ──
@functools.lru_cache(maxsize=8)
def _core_industries(src):
    p = os.path.join(src or "", "odoo", "addons", "base", "data", "res_partner_industry_data.xml")
    if not os.path.exists(p):
        return {}
    t = open(p, encoding="utf-8").read()
    return {m.group(2).strip().lower(): m.group(1) for m in
            re.finditer(r'<record id="(\w+)" model="res.partner.industry">\s*<field name="name">([^<]+)</field>', t)}


def check_dup_industry(ix, path, lines, added):
    if not path.endswith(".xml"):
        return []
    if "/odoo/addons/base/" in path or "/l10n_" in path:
        return []                                     # base ships them; a localization adds its country's ones
    core = _core_industries(getattr(ix, "src", None))
    text = "\n".join(lines)
    out = []
    for m in re.finditer(r'<record\b[^>]*model="res\.partner\.industry"[^>]*>\s*<field name="name">([^<]+)</field>', text):
        name = m.group(1).strip().lower()
        ln = text.count("\n", 0, m.start()) + 1
        if ln in added and (name in core or not core):
            ref = f"base.{core[name]}" if name in core else "base.res_partner_industry_*"
            out.append((ln, "WARN", "dup-industry", f"Odoo already ships the industry '{m.group(1).strip()}' ({ref}); "
                        "partners carry Odoo's record, so this copy never matches them. Point to ref('" + ref + "') "
                        "instead of creating a second one"))
    return out


# ── route-shadow (the portal form's POST is answered by the page's GET handler, no record is ever created). Odoo registers a controller's routes in the ALPHABETICAL order of the method names
# (inspect.getmembers: 17 odoo/http.py:866, 18 :822, 19 :906, 20 odoo/http/routing_map.py) and werkzeug takes the first
# rule that matches: a route with no methods= answers every method ──
def check_route_shadow(path, lines, added):
    if not path.endswith(".py"):
        return []
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out = []
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        by_url = {}
        for fn in (n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            for dec in fn.decorator_list:
                func = getattr(dec, "func", None)
                if not isinstance(dec, ast.Call) or (getattr(func, "attr", None) or getattr(func, "id", None)) != "route":
                    continue
                # the URL strings from the call itself: core writes route URLs holding quotes,
                # /event/<model("event.event"):event>/agenda, that a quote regex would cut apart
                first = dec.args[0] if dec.args else next((k.value for k in dec.keywords if k.arg == "route"), None)
                urls = [first.value] if isinstance(first, ast.Constant) else \
                    [e.value for e in getattr(first, "elts", []) if isinstance(e, ast.Constant)]
                meth = next((k.value for k in dec.keywords if k.arg == "methods"), None)
                methods = ", ".join(str(e.value) for e in getattr(meth, "elts", [])) if meth is not None else None
                for url in urls:
                    by_url.setdefault(url, []).append((fn.name, fn.lineno, methods))
        for url, routes in by_url.items():
            for name, ln, methods in routes:
                later = [r for r in routes if r[2] and r[0] > name]       # a method-limited route registered AFTER it
                if methods is None and later and ln in added:
                    out.append((ln, "ERROR", "route-shadow", f"{name} and {later[0][0]} both answer {url}; {name} has no "
                                f"methods= so it answers every method, and Odoo registers the routes in the order of the "
                                f"method names ({name} first): the {later[0][2].strip()} request goes to {name} and "
                                f"{later[0][0]} never runs. Give {name} methods=['GET'] (or one route that checks "
                                "request.httprequest.method)"))
    return out


# ── override-signature (`def _prepare_portal_counter_values(self)` overrides Odoo 20's
# (self, counter), portal.py:193: /my/counters raises a TypeError and every My Account card breaks, other modules' too) ──
def _params(fn):
    """(positional names without self, required count, takes *args or **kwargs)"""
    # ponytail: **kwargs counts as safe (routes and core helpers pass by keyword); a positional caller still breaks it
    a = fn.args
    names = [x.arg for x in a.posonlyargs + a.args][1:]
    return names, len(names) - len(a.defaults), a.vararg is not None or a.kwarg is not None


def _core_controller_methods(src, text):
    """{base class: {method: ast.FunctionDef}} for the core controller classes this file imports."""
    out = {}
    for m in re.finditer(r"from odoo\.addons\.(\w+)\.controllers\.(\w+) import (\([^)]*\)|[\w, ]+)", text):
        names = {n.strip() for n in m.group(3).replace("(", "").replace(")", "").split(",") if n.strip()}
        for root in ([os.path.join(src, "addons"), os.path.join(src, "odoo", "addons")]
                     + [os.path.join(src, d) for d in os.listdir(src) if d.startswith("enterprise")] if src else []):
            p = os.path.join(root, m.group(1), "controllers", m.group(2) + ".py")
            if os.path.exists(p):
                try:
                    tree = ast.parse(open(p, encoding="utf-8", errors="ignore").read())
                except SyntaxError:
                    break
                for cls in (c for c in tree.body if isinstance(c, ast.ClassDef) and c.name in names):
                    out[cls.name] = {f.name: f for f in cls.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
                break
    return out


def check_override_signature(ix, path, lines, added, moddir):
    if not path.endswith(".py") or "/tests/" in path:
        return []
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    src = getattr(ix, "src", None)
    core_ctrl = _core_controller_methods(src, text) if "/controllers/" in path else {}
    mod = os.path.basename(moddir.rstrip("/"))
    try:                                              # only methods the module can reach: its dependency closure
        from .verify import closure
        man = ast.literal_eval(open(os.path.join(moddir, "__manifest__.py")).read())
        deps = set().union(*(closure(ix, d) for d in man.get("depends", []))) if hasattr(ix, "depends") else None
    except Exception:                                 # noqa: BLE001 (no manifest: compare with every module)
        deps = None
    out = []
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        inh = re.search(r"_inherit\s*=\s*['\"]([\w.]+)['\"]", ast.get_source_segment(text, cls) or "")
        has_name = re.search(r"^\s+_name\s*=", ast.get_source_segment(text, cls) or "", re.M)
        bases = [getattr(b, "id", None) or getattr(b, "attr", None) for b in cls.bases]
        for fn in (n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            if fn.name.startswith("__") or fn.lineno not in added:
                continue
            core = None
            for b in bases:
                if b in core_ctrl and fn.name in core_ctrl[b]:
                    core = (f"{b}.{fn.name}", core_ctrl[b][fn.name])
            if core is None and inh and not has_name and hasattr(ix, "q"):
                try:
                    from .cmd_where import member_hits
                    hits = [h for h in member_hits(ix, inh.group(1), fn.name)[0] if h["module"] != mod and h["kind"] == "method"
                            and (deps is None or h["module"] in deps)]
                except Exception:                     # noqa: BLE001 (an index without that model)
                    hits = []
                if hits:
                    h = min(hits, key=lambda x: x["depth"])
                    if _core_calls_bare(h["file"], fn.name):   # core calls it without arguments itself (l10n_uk_hmrc 20)
                        continue
                    try:
                        node = ast.parse(h["code"].strip().rstrip(":") + ": pass").body[0]
                        core = (f"{inh.group(1)}.{fn.name}", node)
                    except SyntaxError:
                        core = None
            if core is None:
                continue
            cn, creq, _cvar = _params(core[1])
            on, _oreq, ovar = _params(fn)
            if not ovar and len(on) < creq:
                out.append((fn.lineno, "ERROR", "override-signature", f"{fn.name}({', '.join(['self'] + on)}) overrides "
                            f"{core[0]}({', '.join(['self'] + cn)}): Odoo calls it with {creq} argument(s), so every "
                            f"call raises TypeError. Keep the core parameters ({', '.join(cn)}) and pass them to super()"))
    return out


def _core_calls_bare(file, name):
    """True when the module defining `file` calls .name() with no arguments in its .py or .xml files."""
    d = os.path.dirname(os.path.abspath(file))
    while d != "/" and not os.path.isfile(os.path.join(d, "__manifest__.py")):
        d = os.path.dirname(d)
    pat = re.compile(r"\." + re.escape(name) + r"\(\s*\)")
    for r, ds, fs in os.walk(d) if d != "/" else ():
        ds[:] = [x for x in ds if x not in ("tests", "static")]
        for f in fs:
            if f.endswith((".py", ".xml")) and pat.search(open(os.path.join(r, f), errors="ignore").read()):
                return True
    return False


# ── helper-vals (_replacement_move_vals returns {'name', 'product_uom', ...} for
# Command.create inside stock.picking.move_ids; stock.move has neither field in Odoo 20, so Replace crashes) ──
def _env_model(node):
    """'M' for an expression built on env['M'] (env['M'].sudo().create -> M)."""
    while node is not None:
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and \
                getattr(node.value, "attr", getattr(node.value, "id", "")) == "env":
            return node.slice.value
        node = getattr(node, "func", None) or getattr(node, "value", None)
    return None


def check_helper_vals(ix, path, lines, added, moddir):
    if not path.endswith(".py") or "/tests/" in path or not hasattr(ix, "q"):
        return []
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    helpers = {}
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        rets = [r.value for r in ast.walk(fn) if isinstance(r, ast.Return) and isinstance(r.value, ast.Dict)]
        if len(rets) == 1:
            helpers[fn.name] = rets[0]
    if not helpers:
        return []
    parent = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    from .cmd_where import all_member_names, chain_models
    from .types import Types
    types, out, done = Types(ix), [], set()
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
        name = getattr(call.func, "attr", None) or getattr(call.func, "id", None)
        if name not in helpers or name in done:
            continue
        model, via = None, ""
        up = parent.get(call)
        if isinstance(up, ast.Call) and getattr(up.func, "attr", "") in ("create", "write") and _env_model(up.func):
            model = _env_model(up.func)                   # env['M'].create(helper()) (not Command.create)
        else:
            # Command.create(helper()) / (0, 0, helper()) in a list that is the value of key K of a parent create
            node = up
            while node is not None and not isinstance(node, ast.Dict):
                node = parent.get(node)
            if isinstance(node, ast.Dict):
                key = next((k.value for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant)
                            and any(x is call for x in ast.walk(v))), None)
                outer = parent.get(node)
                pmodel = _env_model(outer.func) if isinstance(outer, ast.Call) and \
                    getattr(outer.func, "attr", "") in ("create", "write") else None
                if key and pmodel:
                    model, via = types.comodel(pmodel, key), f" (used for {pmodel}.{key})"
        if not model:
            continue
        done.add(name)
        try:
            known = set(all_member_names(ix, chain_models(ix, model)))
        except Exception:                             # noqa: BLE001
            continue
        if not known:
            continue
        for k in helpers[name].keys:
            if isinstance(k, ast.Constant) and isinstance(k.value, str) and k.value not in known and k.lineno in added:
                out.append((k.lineno, "ERROR", "helper-vals", f"{name} returns the values of a {model}{via}, but {model} "
                            f"has no field {k.value!r} in this Odoo version: the create raises ValueError (Invalid "
                            f"field). Check: odoo-agent where {model} --fields"))
    return out


# ── settings-int-default (max_turns read as get_int(key, 6), field without default=: Settings
# shows 0, the first save stores 0 (res_config.py set_int / set_param), get_int then returns 0, not 6: every call
# ends after one answer and no automatic call passes the 0 to 0 hour window) ──

ZERO = {"0", "0.0", "False", "None", "''", '""', "'0'", '"0"', "'0.0'", '"0.0"'}


def check_settings_default(path, lines, added, moddir):
    if not path.endswith(".py"):
        return []
    text = "\n".join(lines)
    if "res.config.settings" not in text or "config_parameter" not in text:
        return []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    code = "".join(t for p, t in _files(moddir, ".py") if os.path.abspath(p) != os.path.abspath(path)) + text
    xml = "".join(t for _p, t in _files(moddir, ".xml"))
    out = []
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        if "res.config.settings" not in (ast.get_source_segment(text, cls) or "").split("\n", 3)[-1][:400] and \
                not re.search(r"_inherit\s*=\s*['\"]res\.config\.settings['\"]", ast.get_source_segment(text, cls) or ""):
            continue
        for st in cls.body:
            if not (isinstance(st, ast.Assign) and isinstance(st.value, ast.Call) and st.lineno in added
                    and getattr(st.value.func, "attr", "") in ("Integer", "Float")):
                continue
            kw = {k.arg: k.value for k in st.value.keywords}
            key = kw.get("config_parameter")
            if "default" in kw or not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                continue
            if re.search(r"<field name=['\"]key['\"]>\s*" + re.escape(key.value) + r"\s*<", xml) or \
                    re.search(r"set_(?:param|int|float|str)\(\s*['\"]" + re.escape(key.value) + r"['\"]", code):
                continue                              # the module ships the value (stock_barcode data.xml): no 0
            # get_int('mod.key', 6), or the module's own helper with the short name: _get_setting_int('key', 12)
            short = key.value.rsplit(".", 1)[-1]
            m = re.search(r"\(\s*['\"](?:" + re.escape(key.value) + "|" + re.escape(short) + r")['\"]\s*,\s*([^,)]+)\)", code)
            if m and m.group(1).strip() not in ZERO:
                name = getattr(st.targets[0], "id", "?")
                out.append((st.lineno, "ERROR", "settings-default",
                            f"{name} has no default=, but the code reads {key.value!r} with the fallback "
                            f"{m.group(1).strip()}: Settings shows 0 and the first save stores 0 (res_config.py: "
                            f"set_int / set_param of the field value), so the code gets 0, not your fallback. Give the "
                            f"field default={m.group(1).strip()}"))
    return out


def check_integrations(ix, path, lines, added, moddir=None, vfs=None):
    if "/tests/" in path or not moddir:
        return []
    vfs = vfs or {}
    return (check_portal_partner(path, lines, added, moddir) + check_portal_responsible(path, lines, added, moddir)
            + check_currency_mix(path, lines, added) + check_cron_commit(ix, path, lines, added, moddir, vfs)
            + check_webhook_timeout(path, lines, added, moddir, vfs)
            + check_route_shadow(path, lines, added)
            + check_override_signature(ix, path, lines, added, moddir)
            + check_helper_vals(ix, path, lines, added, moddir)
            + check_dup_industry(ix, path, lines, added)
            + check_settings_default(path, lines, added, moddir))


if __name__ == "__main__":
    import tempfile
    def W(root, rel, body):                       # a file written between checks: the per-process cache is stale
        os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
        open(os.path.join(root, rel), "w").write(body)
        _funcs_on_disk.cache_clear()
        _module_text.cache_clear()
        _is_voice.cache_clear()
    ALL = lambda lines: set(range(1, len(lines) + 1))  # noqa: E731
    with tempfile.TemporaryDirectory() as d:
        m = os.path.join(d, "claims")
        W(m, "models/claim.py", "class Claim(models.Model):\n    _name = 'x.claim'\n"
          "    user_id = fields.Many2one('res.users', string='Responsible', default=lambda self: self.env.user)\n")
        ctrl = ("class P(http.Controller):\n    @http.route('/my/claims/new', auth='user')\n    def new(self, **kw):\n"
                "        partner = request.env.user.partner_id.commercial_partner_id\n"
                "        claim = request.env['x.claim'].sudo().create({\n            'partner_id': partner.id,\n        })\n")
        W(m, "controllers/portal.py", ctrl)
        L = ctrl.split("\n")
        got = [(f[0], f[2]) for f in check_integrations(None, os.path.join(m, "controllers/portal.py"), L, ALL(L), m)]
        assert got == [(5, "portal-responsible")], got
        ok = ctrl.replace("'partner_id': partner.id,", "'partner_id': partner.id, 'user_id': False,")
        assert not check_integrations(None, os.path.join(m, "controllers/portal.py"), ok.split("\n"), ALL(ok.split("\n")), m)
        csv = ["id,name,model_id,group_id/id,operation,domain",
               "a,a,x.claim,base.group_portal,r,\"[('partner_id', '=', user.partner_id.id)]\""]
        got = [(f[0], f[2]) for f in check_integrations(None, os.path.join(m, "security/ir.access.csv"), csv, {1, 2}, m)]
        assert got == [(2, "portal-partner")], got
        csv[1] = csv[1].replace("'=', user.partner_id.id", "'child_of', user.commercial_partner_id.id")
        assert not check_integrations(None, os.path.join(m, "security/ir.access.csv"), csv, {1, 2}, m)
        py = ["        ratio = 1 - abs(move.amount_residual) / abs(move.amount_total_signed)",
              "        ok = 1 - move.amount_residual / move.amount_total", "        ok2 = move.amount_residual_signed / move.amount_total_signed"]
        got = [(f[0], f[2]) for f in check_integrations(None, os.path.join(m, "models/c.py"), py, {1, 2, 3}, m)]
        assert got == [(1, "currency-mix")], got
        W(m, "data/cron.xml", '<odoo><record id="c" model="ir.cron"><field name="code">model._cron_dial()</field></record></odoo>')
        hook = ("TIMEOUT = 60\nclass C(models.Model):\n    _name = 'x.call'\n    def _cron_dial(self):\n"
                "        for call in self.search([]):\n            call._dial()\n    def _dial(self):\n"
                "        requests.post('https://api.twilio.com/x', data={'Url': base + '/twiml/1'}, timeout=10)\n"
                "    def _ask_ai(self):\n        return requests.post('https://llm/x', timeout=TIMEOUT)\n"
                "class W(http.Controller):\n    @http.route('/twiml/<int:call_id>', auth='public', csrf=False)\n"
                "    def twiml(self, call_id, **kw):\n        return '<Response><Say>' + request.env['x.call'].sudo().browse(call_id)._ask_ai()\n")
        W(m, "models/call.py", hook)
        L = hook.split("\n")
        got = sorted((f[0], f[2]) for f in check_integrations(None, os.path.join(m, "models/call.py"), L, ALL(L), m))
        assert got == [(4, "cron-commit"), (10, "webhook-timeout")], got
        fixed = hook.replace("            call._dial()\n", "            call._dial()\n            self.env.cr.commit()\n") \
                    .replace("TIMEOUT = 60", "TIMEOUT = 8")
        W(m, "models/call.py", fixed)
        assert not check_integrations(None, os.path.join(m, "models/call.py"), fixed.split("\n"), ALL(fixed.split("\n")), m)
        ind = ['<odoo><record id="ind_m" model="res.partner.industry"><field name="name">Manufacturing</field></record></odoo>']
        got = [f[2] for f in check_integrations(type("I", (), {"src": os.environ.get("ODOO20_SRC", os.path.expanduser("~/workspace/odoo20"))}), os.path.join(m, "data/i.xml"), ind, {1}, m)]
        assert got == ["dup-industry"], got
    rs = ["class P(http.Controller):", "    @http.route('/my/x/new', auth='user', website=True)", "    def x_new(self, **kw):",
          "        return 1", "    @http.route('/my/x/new', auth='user', methods=['POST'])", "    def x_submit(self, **kw):",
          "        return 2"]
    got = [(f[0], f[2]) for f in check_route_shadow("/m/controllers/p.py", rs, set(range(1, 8)))]
    assert got == [(3, "route-shadow")], got
    rs[1] = rs[1].replace("website=True", "website=True, methods=['GET']")
    assert not check_route_shadow("/m/controllers/p.py", rs, set(range(1, 8)))
    print("ok")
