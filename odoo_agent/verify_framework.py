"""Framework names written from memory, checked against THIS checkout: request attributes, odoo.api names, route
types, field parameters, deprecated members (with Odoo's own message)."""
import ast
import difflib
import functools
import os
import re
import subprocess

from .cmd_where import all_member_names, chain_models, member_hits, own_classes


@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo      # per edit = a new process (speed)
def _core_request_attrs(src):
    # framework + community only: enterprise keeps stale uses (17's iot still reads request.jsonrequest, gone there)
    dirs = [os.path.join(src, d) for d in ("odoo", "addons") if os.path.isdir(os.path.join(src, d))]
    r = subprocess.run(["grep", "-rhoE", "--include=*.py", r"\brequest\.[a-z_][A-Za-z0-9_]*", *dirs],
                       capture_output=True, text=True)
    return frozenset(m[len("request."):] for m in r.stdout.split())


def check_request_attrs(ix, lines, added):
    text = "\n".join(lines)
    if not re.search(r"from odoo(\.http)? import .*\b(request|http)\b", text):
        return []
    known, out, seen = _core_request_attrs(ix.src), [], set()
    if len(known) < 20:
        return []                                        # no checkout to compare with
    # a local `request` (a loop variable over sign.request records, a parameter, an assignment) is not the http request
    local = set()
    try:
        for n in ast.walk(ast.parse(text)):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names = {a.arg for a in n.args.args + n.args.kwonlyargs}
                names |= {t.id for x in ast.walk(n) if isinstance(x, (ast.For, ast.comprehension, ast.Assign, ast.With))
                          for t in ast.walk(getattr(x, "target", None) or (x.targets[0] if isinstance(x, ast.Assign) else ast.Pass()))
                          if isinstance(t, ast.Name)}
                if "request" in names:
                    local |= set(range(n.lineno, (n.end_lineno or n.lineno) + 1))
    except SyntaxError:
        pass
    for ln in sorted(added):
        if ln > len(lines) or ln in local:
            continue
        # not inside a plain string ('internal-request.png', content_disposition('request.csr')); f-strings still count
        code = re.sub(r"""(?<![\w])(['"])(?:(?!\1)[^\\]|\\.)*\1""", "''", lines[ln - 1].split("#")[0])
        for attr in re.findall(r"(?<![\w.])(?:http\.)?request\.([a-z_]\w*)", code):
            if attr in known or attr in seen:
                continue
            seen.add(attr)
            near = difflib.get_close_matches(attr, sorted(known), 3, 0.5)
            out.append((ln, "ERROR", "api", f"request.{attr}: no code of this Odoo version uses it (removed or invented): "
                        f"AttributeError when the route runs{': closest here: ' + ', '.join(near) if near else ''}. "
                        "JSON body: request.get_json_data(); form / query values: the route's **kwargs or request.params"))
    return out


# ── framework names written from memory, read from THIS checkout ──
def _read(*parts):
    try:
        return open(os.path.join(*parts), encoding="utf-8", errors="ignore").read()
    except OSError:
        return ""


@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo      # 1.3 s per edit without the cache
def framework_facts(src):
    """What this Odoo exports and accepts: odoo.api names, route types (+ deprecated aliases with Odoo's message),
    field parameters, and members marked @deprecated (with their message)."""
    import glob
    api = _read(src, "odoo", "api", "__init__.py") or _read(src, "odoo", "api.py")
    api_names = set(re.findall(r"^\s*(\w+),?\s*$", api, re.M)) | set(re.findall(r"^(?:def|class)\s+(\w+)", api, re.M)) \
        | set(sum((x.replace(" ", "").split(",") for x in re.findall(r"import\s+([\w, ]+?)\s*(?:#.*)?$", api, re.M)), [])) \
        | set(re.findall(r"^(?: {4})?(\w+)\s*(?::[^=\n]+)?=(?!=)", api, re.M))   # `Self = None` outside TYPE_CHECKING too
    http = "".join(_read(f) for f in glob.glob(os.path.join(src, "odoo", "http", "*.py")) + [os.path.join(src, "odoo", "http.py")])
    routes = set(re.findall(r"routing_type\s*=\s*['\"](\w+)['\"]", http))
    aliases = {m.group(1): m.group(2) for m in re.finditer(
        r"routing\.get\(['\"]type['\"]\)\s*==\s*['\"](\w+)['\"]\s*:\s*warnings\.warn\(\s*['\"]([^'\"]+)", http)}
    fsrc = "".join(_read(f) for f in glob.glob(os.path.join(src, "odoo", "orm", "fields*.py")) + [os.path.join(src, "odoo", "fields.py")])
    params = set(re.findall(r"^    (\w+)\s*(?::[^=\n]+)?=", fsrc, re.M)) | set(re.findall(r"^    (\w+)\s*:\s*[\w\[\], |.'\"]+$", fsrc, re.M))
    params |= set(re.findall(r"(\w+)\s*(?::[^,=)]+)?=", " ".join(re.findall(r"def __init__\(self,([^)]*)\)", fsrc, re.S))))
    params |= set(re.findall(r"['\"](\w+)['\"] in attrs|attrs\.(?:pop|get)\(['\"](\w+)", fsrc) and
                  [a or b for a, b in re.findall(r"['\"](\w+)['\"] in attrs|attrs\.(?:pop|get)\(['\"](\w+)", fsrc)])
    # core is correct: any keyword a core field definition passes is a parameter here
    r = subprocess.run(["grep", "-rhoE", "--include=*.py", r"fields\.[A-Z]\w+\([^#]*",
                        *[os.path.join(src, d) for d in os.listdir(src) if d in ("odoo", "addons") or d.startswith("enterprise")]],
                       capture_output=True, text=True)
    params |= set(re.findall(r"[(,]\s*(\w+)\s*=(?!=)", r.stdout))
    alldirs = [os.path.join(src, d) for d in os.listdir(src) if d in ("odoo", "addons") or d.startswith("enterprise")]
    r = subprocess.run(["grep", "-rhA6", "--include=*.py", "_valid_field_parameter(self, field, name)", *alldirs],
                       capture_output=True, text=True)
    params |= set(re.findall(r"name\s*==\s*['\"](\w+)['\"]|['\"](\w+)['\"]\s*(?:,|\))", r.stdout) and
                  {a or b for a, b in re.findall(r"name\s*==\s*['\"](\w+)['\"]|['\"](\w+)['\"]\s*(?=[,)])", r.stdout)})
    r = subprocess.run(["grep", "-rhA3", "--include=*.py", "-E", r"@(api\.)?deprecated\(", os.path.join(src, "odoo", "orm")],
                       capture_output=True, text=True)
    deprecated = {m.group(2): m.group(1) for m in re.finditer(
        r"deprecated\(\s*['\"]([^'\"]+)['\"][^\n]*\n(?:\s*@[^\n]*\n)*\s*def\s+(\w+)", r.stdout)}
    return frozenset(api_names), frozenset(routes), aliases, frozenset(params), deprecated


def check_framework_names(ix, lines, added):
    """@api.multi (gone: AttributeError at import), route type='jsonrpc' on 17 / 18 (KeyError on every call),
    fields.Float(group_operator=...) on 20 (ignored: reports SUM durations), self._cr on 19+ (deprecated)."""
    api_names, routes, aliases, params, deprecated = framework_facts(ix.src)
    out, text = [], "\n".join(lines)
    # only Odoo's api: the file imports it from odoo and has no other `api` (a client library's api.lazada ...)
    odoo_api = re.search(r"^from odoo import [^\n]*\bapi\b", text, re.M) and not re.search(
        r"^\s*(?:from (?!odoo\b)\S+ import [^\n]*\bapi\b|import [^\n]*\bas api\b|api\s*=)", text, re.M)
    kwlines = {}                                       # line -> keywords of the fields.X(...) call starting there
    try:
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call) and re.fullmatch(r"fields\.[A-Z]\w+", ast.get_source_segment(text, node.func) or ""):
                kwlines.setdefault(node.lineno, []).extend(k.arg for k in node.keywords if k.arg)
    except SyntaxError:
        pass
    from .verify_flow import _mask_strings
    masked = _mask_strings(text).split("\n")            # 'https://api.twitter.com' and comments are not code
    # models.ValidationError (odoo.models does not export it: AttributeError when it raises)
    odoo_models = re.search(r"^from odoo import [^\n]*\bmodels\b", text, re.M) and not re.search(
        r"^\s*(?:from (?!odoo\b)\S+ import [^\n]*\bmodels\b|import [^\n]*\bas models\b|models\s*=)", text, re.M)
    model_names = models_exports(ix.src) if odoo_models else set()
    for ln in sorted(added):
        code = lines[ln - 1].split("#")[0] if ln <= len(lines) else ""
        for name in re.findall(r"(?<![\w.])models\.([A-Z]\w*)", masked[ln - 1] if ln <= len(masked) else "") if model_names else []:
            if name not in model_names:
                where = "odoo.exceptions" if name.endswith(("Error", "Warning")) else "its own module"
                out.append((ln, "ERROR", "api", f"odoo.models has no {name!r} in this Odoo version: AttributeError when "
                            f"this line runs (import it from {where})"))
        for name in re.findall(r"(?<![\w.])api\.(\w+)", masked[ln - 1] if ln <= len(masked) else "") if odoo_api else []:
            if len(api_names) > 5 and name not in api_names:
                near = difflib.get_close_matches(name, sorted(api_names), 3, 0.5)
                out.append((ln, "ERROR", "api", f"odoo.api has no {name!r} in this Odoo version: the module fails at import"
                            f"{': it offers ' + ', '.join(near) if near else ''}"))
        for t in re.findall(r"\btype\s*=\s*['\"](\w+)['\"]", code) if "route(" in code or "@route" in code else []:
            if t in aliases:
                out.append((ln, "WARN", "deprecated", f"route type={t!r}: {aliases[t]}"))
            elif routes and t not in routes:
                out.append((ln, "ERROR", "api", f"route type={t!r} does not exist in this Odoo version (it has "
                            f"{', '.join(sorted(routes))}): every call to this route fails"))
        if len(params) > 20:
            for kw in kwlines.get(ln, []):
                # group_operator= deprecated on 18-19 (still works), gone on 20
                change = __import__('odoo_agent.verify_version_traps', fromlist=['x']).param_change(ix.src, kw)
                if change:
                    out.append((ln, change[0], "deprecated" if change[0] == "WARN" else "field-param", change[1]))
                elif kw not in params:
                    near = difflib.get_close_matches(kw, sorted(params), 2, 0.6)
                    out.append((ln, "WARN", "field-param", f"{kw!r} is not a field parameter in this Odoo version: Odoo "
                                f"logs 'unknown parameter' and IGNORES it{' (did you mean ' + ' / '.join(near) + '?)' if near else ''}"))
        for name in re.findall(r"\bself\.(_\w+)\b", code):
            # the file's own method of that name (pos_urban_piper webhook controller _check_access) is not Odoo's
            if name in deprecated and not re.search(rf"^\s*def {re.escape(name)}\(", text, re.M):
                out.append((ln, "WARN", "deprecated", f"self.{name}: {deprecated[name]}"))
    return out



@functools.lru_cache(maxsize=None)
def forbidden_params(src):
    """{method: {param, ...}} that mail.thread methods refuse in THIS checkout (message_post(subtype=...) raises
    ValueError on 17 to 20: use subtype_xmlid / subtype_id), read from their _raise_for_invalid_parameters calls."""
    text = _read(src, "addons", "mail", "models", "mail_thread.py")
    out, method = {}, None
    for m in re.finditer(r"^    def (\w+)\(|forbidden_names\s*=\s*\{([^}]*)\}", text, re.M | re.S):
        if m.group(1):
            method = m.group(1)
        elif method:
            out.setdefault(method, set()).update(re.findall(r"['\"](\w+)['\"]", m.group(2)))
    return {k: frozenset(v) for k, v in out.items()}


def check_forbidden_params(ix, lines, added):
    """record.message_post(body=..., subtype='mail.mt_note'): Odoo raises ValueError (Invalid parameters) at runtime."""
    bad, out = forbidden_params(ix.src), []
    if not bad:
        return out
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return out
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in bad and node.lineno in added:
            wrong = [k.arg for k in node.keywords if k.arg in bad[node.func.attr]]
            if wrong:
                out.append((node.lineno, "ERROR", "api", f"{node.func.attr}() refuses {', '.join(map(repr, wrong))} in this Odoo "
                            "version (mail_thread raises ValueError 'Invalid parameters'). For a subtype pass "
                            "subtype_xmlid='mail.mt_note' (or subtype_id)"))
    return out


# ── names imported from odoo.* and methods called on env['model'], read from THIS checkout ──
def _module_file(src, dotted):
    base = os.path.join(src, *dotted.split("."))
    for p in (base + ".py", os.path.join(base, "__init__.py")):
        if os.path.isfile(p):
            return p
    return None


@functools.lru_cache(maxsize=None)
def odoo_exports(src, dotted, depth=0):
    """Names `from <dotted> import X` can take in this checkout, or None when unknowable (module __getattr__,
    globals() games, a star import from outside odoo)."""
    path = _module_file(src, dotted)
    if not path or depth > 6:
        return None
    text = _read(path)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    if "globals()[" in text:
        return None
    names = set()
    if "def __getattr__" in text:
        # 17-19 odoo/tests/common.py: `if name != 'Form': raise AttributeError(name)` names exactly what it adds
        fn = next((s for s in tree.body if isinstance(s, ast.FunctionDef) and s.name == "__getattr__"), None)
        first = fn.body[0] if fn and fn.body else None
        test = first.test if isinstance(first, ast.If) and isinstance(first.test, ast.Compare) and \
            first.body and isinstance(first.body[0], ast.Raise) else None
        if not (test and len(test.ops) == 1 and isinstance(test.ops[0], (ast.NotEq, ast.NotIn))):
            return None
        ref = test.comparators[0]
        consts = ref.elts if isinstance(ref, (ast.Tuple, ast.List, ast.Set)) else [ref]
        if not all(isinstance(c, ast.Constant) and isinstance(c.value, str) for c in consts):
            return None
        names |= {c.value for c in consts}
    pkg = dotted if path.endswith("__init__.py") else dotted.rsplit(".", 1)[0]
    if path.endswith("__init__.py"):                       # submodules: `from odoo.tools import misc`
        d = os.path.dirname(path)
        names |= {f[:-3] for f in os.listdir(d) if f.endswith(".py")}
        names |= {f for f in os.listdir(d) if os.path.isfile(os.path.join(d, f, "__init__.py"))}

    def walk(body):
        for st in body:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(st.name)
            elif isinstance(st, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                for t in (st.targets if isinstance(st, ast.Assign) else [st.target]):
                    names.update(n.id for n in ast.walk(t) if isinstance(n, ast.Name))
            elif isinstance(st, ast.Import):
                names.update((a.asname or a.name.split(".")[0]) for a in st.names)
            elif isinstance(st, ast.ImportFrom):
                for a in st.names:
                    if a.name != "*":
                        names.add(a.asname or a.name)
                        continue
                    target = (pkg.rsplit(".", st.level - 1)[0] if st.level > 1 else pkg) + (f".{st.module}" if st.module else "") \
                        if st.level else st.module
                    sub = odoo_exports(src, target, depth + 1) if target and target.split(".")[0] == "odoo" else None
                    if sub is None:
                        raise LookupError(target)
                    star = _dunder_all(src, target)          # `import *` takes __all__ when the module has one
                    names.update(star if star is not None else (n for n in sub if not n.startswith("_")))
            elif isinstance(st, (ast.If, ast.Try, ast.With)):
                for part in ("body", "orelse", "finalbody"):
                    walk(getattr(st, part, []) or [])
                for h in getattr(st, "handlers", []):
                    walk(h.body)
    try:
        walk(tree.body)
    except LookupError:
        return None
    return frozenset(names)


def _dunder_all(src, dotted):
    """The literal __all__ of a module (what `from it import *` takes), or None when it has none."""
    path = _module_file(src, dotted)
    try:
        tree = ast.parse(_read(path)) if path else None
    except SyntaxError:
        return None
    for st in tree.body if tree else []:
        if isinstance(st, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__" for t in st.targets):
            try:
                return set(ast.literal_eval(st.value))
            except ValueError:
                return None
    return None


def check_odoo_imports(ix, lines, added):
    """`from odoo.http import make_json_response` on 20 (only request.make_json_response there): ImportError, the
    module does not even install."""
    out = []
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return out
    for node in ast.walk(tree):
        if not (isinstance(node, ast.ImportFrom) and node.lineno in added and not node.level and node.module
                and node.module.split(".")[0] == "odoo" and not node.module.startswith("odoo.addons")):
            continue
        if not _module_file(ix.src, node.module):
            if not os.path.isdir(os.path.join(ix.src, *node.module.split("."))) and _module_file(ix.src, node.module.rsplit(".", 1)[0]):
                out.append((node.lineno, "ERROR", "import", f"no module {node.module!r} in this Odoo version: the module fails to load"))
            continue
        names = odoo_exports(ix.src, node.module)
        if names is None or len(names) < 3:
            continue
        for a in node.names:
            if a.name != "*" and a.name not in names:
                near = difflib.get_close_matches(a.name, sorted(names), 3, 0.5)
                out.append((node.lineno, "ERROR", "import", f"{node.module} has no {a.name!r} in this Odoo version: ImportError, "
                            f"the module fails to install{': it offers ' + ', '.join(near) if near else ''}. Look it up: "
                            f"odoo-agent where --grep 'def {a.name}'"))
    return out


SAME_MODEL = {"sudo", "with_context", "with_company", "with_user", "with_env", "browse", "search", "exists",
              "filtered", "filtered_domain", "sorted", "ensure_one", "search_fetch", "with_prefetch"}


def _env_model(node, bound):
    """The model of an expression like self.env['x'].sudo().search([]) / a name bound to one, else None."""
    while True:
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
            v = node.value
            if (isinstance(v, ast.Attribute) and v.attr == "env") or (isinstance(v, ast.Name) and v.id == "env"):
                return node.slice.value
            return None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in SAME_MODEL:
            node = node.func.value
            continue
        if isinstance(node, ast.Name):
            return bound.get(node.id)
        return None


def check_env_methods(ix, lines, added, moddir, vfs):
    """env['ir.config_parameter'].sudo().get_param(...) on 20 (gone: get_str / get_int): AttributeError the
    first time the code runs: every webhook, cron and button that reads a setting."""
    from .verify_module import NOT_RECORD, _class_models, _module_defs, framework_method
    out, seen = [], set()
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return out
    own = None
    # model classes: verify_module.check_api already types their calls; here plain functions, controllers, services
    in_model = {ln for cls, model in _class_models(tree) if model for ln in range(cls.lineno, (cls.end_lineno or cls.lineno) + 1)}
    scopes = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]   # names are per function
    for scope in scopes:
        assigns = {}
        for n in ast.walk(scope):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                assigns.setdefault(n.targets[0].id, []).append(n.value)
        bound = {}
        for name, vals in assigns.items():
            if len(vals) == 1:
                m = _env_model(vals[0], {})
                if m:
                    bound[name] = m
        for n in ast.walk(scope):
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.lineno in added) or n.lineno in in_model:
                continue
            meth, model = n.func.attr, _env_model(n.func.value, bound)
            if not model or meth in SAME_MODEL or meth in NOT_RECORD or (n.lineno, meth) in seen:
                continue
            if meth.lstrip("_")[:1].isupper():
                continue        # a class attribute (stock.rule.Procurement, a namedtuple), like check_api
            if not ix.q("select 1 from classes where model = ? limit 1", (model,)):
                continue                                    # a model this module (or an uninstalled one) defines
            if member_hits(ix, model, meth)[0] or member_hits(ix, "base", meth)[0] or framework_method(ix, meth):
                continue
            own = _module_defs(moddir, vfs) if own is None else own
            if meth in own:
                continue
            seen.add((n.lineno, meth))
            names = all_member_names(ix, chain_models(ix, model))
            near = difflib.get_close_matches(meth, sorted(names), 3, 0.5)
            out.append((n.lineno, "ERROR", "api", f"{model} has no method {meth!r} in this Odoo version (removed or "
                        f"invented): AttributeError when this runs{': it has ' + ', '.join(near) if near else ''}. "
                        f"Check: odoo-agent where {model} --methods"))
    return out


@functools.lru_cache(maxsize=None)
def models_exports(src):
    """The names odoo.models exports in this checkout (imports + defs of odoo/models/__init__.py or odoo/models.py)."""
    t = _read(src, "odoo", "models", "__init__.py") or _read(src, "odoo", "models.py")
    if not t:
        return frozenset()
    names = set(re.findall(r"^(?:def|class)\s+(\w+)|^(\w+)\s*=", t, re.M) and
                [a or b for a, b in re.findall(r"^(?:def|class)\s+(\w+)|^(\w+)\s*=", t, re.M)])
    for block in re.findall(r"^from\s+\S+\s+import\s+\(([^)]*)\)|^from\s+\S+\s+import\s+([^\n(]+)$", t, re.M):
        names |= {re.split(r"\s+as\s+", x.strip())[-1] for x in (block[0] or block[1]).replace("\n", ",").split(",") if x.strip()}
    return frozenset(n for n in names if n) if len(names) > 5 else frozenset()
