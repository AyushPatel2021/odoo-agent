"""Checks for NEW code against THIS Odoo version's own source: the mistakes a model makes when it writes an API
from memory of another version.

  api           a call to a method the model does not have here (renamed / removed): ERROR + closest names
  config        a res.config.settings field with config_parameter of a type this version refuses
  selection     a literal value written to a Selection field that the field does not offer
  view-schema   a primary view arch that this version's RelaxNG schema (base/rng/*.rng) rejects
  public-user   an auth='public'/'none' route that writes with sudo(): everything it creates or posts is
                authored by / owned by the Public user unless the author / user is set explicitly
"""
import ast
import difflib
import functools
import importlib.util
import json
import os
import re
import subprocess
import sys

from .cmd_where import all_member_names, chain_models, member_hits, own_classes
from .types import Types, chain_calls
from . import history

SEL_PAIR = re.compile(r"\(\s*['\"]([^'\"]+)['\"]\s*,")
WRITES = re.compile(r"\.(create|message_post|_message_log|message_notify|send_mail|write)\(")
ROUTE_AUTH = re.compile(r"auth\s*=\s*['\"](public|none)['\"]")


NOT_RECORD = {"env", "values", "items", "keys", "get", "setdefault", "pop", "append", "extend", "add", "format"}


def framework_method(ix, name):
    """A method of any framework model class (BaseModel, CachedModel, ...), not only the root class. Not any def under
    odoo/: Environment.tz (20) hid `company.resource_calendar_id.tz` (gone from resource.calendar in 20)."""
    from .index import FRAMEWORK
    return bool(ix.q("select 1 from pydefs where module = ? and name = ? and kind = 'method' and substr(qual, 1, "
                     "instr(qual, '.') - 1) in ('BaseModel', 'Model', 'AbstractModel', 'TransientModel', 'CachedModel') "
                     "limit 1", (FRAMEWORK, name)))


def _module_defs(moddir, vfs):
    """Every `def name` of the module (disk + virtual files): methods it adds itself."""
    names = set()
    for root, _d, files in os.walk(moddir):
        for f in files:
            if f.endswith(".py"):
                p = os.path.join(root, f)
                body = "\n".join(vfs[p]) if p in vfs else open(p, encoding="utf-8", errors="ignore").read()
                names |= set(re.findall(r"^\s*def\s+(\w+)", body, re.M))
    for p, lines in vfs.items():
        if p.startswith(moddir + os.sep) and p.endswith(".py"):
            names |= set(re.findall(r"^\s*def\s+(\w+)", "\n".join(lines), re.M))
    return names


def _model_at(lines):
    """line -> the model of the class that line sits in."""
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return lambda ln: None
    spans = [(c.lineno, c.end_lineno or c.lineno, m) for c, m in _class_models(tree)]
    return lambda ln: next((m for a, b, m in spans if a <= ln <= b), None)


def _class_models(tree):
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        vals = {s.targets[0].id: s.value for s in cls.body if isinstance(s, ast.Assign) and len(s.targets) == 1
                and isinstance(s.targets[0], ast.Name)}
        name, inh = vals.get("_name"), vals.get("_inherit")
        model = name.value if isinstance(name, ast.Constant) else None
        if not model and isinstance(inh, ast.Constant):
            model = inh.value
        elif not model and isinstance(inh, ast.List) and inh.elts and isinstance(inh.elts[0], ast.Constant):
            model = inh.elts[0].value
        yield cls, model


def check_api(ix, lines, added, moddir, vfs):
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    out, types, own, seen = [], Types(ix), None, set()
    # NAME tokens per line: a call written in a docstring or a string ("self.foo() failed") is no call
    import io
    import tokenize
    code_names = {}
    try:
        for t in tokenize.generate_tokens(io.StringIO("\n".join(lines)).readline):
            if t.type == tokenize.NAME:
                code_names.setdefault(t.start[0], set()).add(t.string)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        code_names = None
    for cls, model in _class_models(tree):
        # a mixin calls methods that the models using it provide (message_post on a mail.thread model)
        abstract = any("AbstractModel" in (ast.get_source_segment("\n".join(lines), b) or "") for b in cls.bases)
        for fn in (n for n in ast.walk(cls) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            if not any(ln in added for ln in range(fn.lineno, (fn.end_lineno or fn.lineno) + 1)):
                continue
            body = "\n".join(lines[fn.lineno - 1:fn.end_lineno])
            roots = types.roots(body, model) if model else {}
            for ln in range(fn.lineno, (fn.end_lineno or fn.lineno) + 1):
                if ln not in added:
                    continue
                code = lines[ln - 1].split("#")[0]
                # a chain split over lines (black: `self.env["x"]` / `.sudo()` / `.get_param(...)`): read it whole
                k = ln
                while code.lstrip().startswith(".") and k > fn.lineno:
                    k -= 1
                    code = lines[k - 1].split("#")[0].rstrip() + code.strip()
                for target, name in chain_calls(types, code, roots or {"__none__": None}):
                    if target in (None, "super") or (target, name) in seen or name.startswith("__"):
                        continue
                    if code_names is not None and not any(name in code_names.get(i, ()) for i in range(k, ln + 1)):
                        continue
                    seen.add((target, name))
                    if name in NOT_RECORD or name.lstrip("_")[:1].isupper() or (target == model and abstract) \
                            or not own_classes(ix, target) or member_hits(ix, target, name)[0] \
                            or member_hits(ix, "base", name)[0] or framework_method(ix, name):
                        continue                        # (_inherit = 'base' and framework base classes: every model)
                    own = own if own is not None else _module_defs(moddir, vfs)
                    if name in own:
                        continue
                    from .own_module import PENDING, belongs
                    if belongs(name, moddir, vfs, target):     # the module's own method, not written yet
                        out.append((ln, "ERROR", "api", f"{target} has no method {name!r}: {PENDING} (write it, or "
                                    f"call the name you did write)"))
                        continue
                    near = difflib.get_close_matches(name, all_member_names(ix, chain_models(ix, target)), 4, 0.5)
                    out.append((ln, "ERROR", "api", f"{target} has no method {name!r} in this Odoo version (renamed or "
                                f"removed?){': closest here: ' + ', '.join(near) if near else ''}. Check: odoo-agent "
                                f"where {target} --methods"))
    return out


def _config_types(src):
    try:
        text = open(os.path.join(src, "odoo", "addons", "base", "models", "res_config.py"), encoding="utf-8").read()
    except OSError:
        return None
    m = re.search(r"config_parameter.{0,200}?field\.type not in \(([^)]*)\)", text, re.S)
    return set(re.findall(r"'(\w+)'", m.group(1))) if m else None


def check_config(ix, lines, added, mod=None):
    allowed = None
    out = []
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    settings = [range(c.lineno, c.end_lineno + 1) for c, m in _class_models(tree) if m == "res.config.settings"]
    from .verify_quality import settings_prefixes
    out += settings_prefixes(ix, tree, added, [c for c, m in _class_models(tree) if m == "res.config.settings"], mod)
    kwargs = {st.lineno: {k.arg for k in st.value.keywords} for st in ast.walk(tree)
              if isinstance(st, ast.Assign) and isinstance(st.value, ast.Call)}
    for ln in sorted(added):
        if not any(ln in r for r in settings):
            continue
        if ln > len(lines):
            continue
        m = re.search(r"=\s*fields\.(\w+)\(", lines[ln - 1])
        # this field's own keywords, not the next field's (hr_referral `fields.Image(related=...)` above a
        # config_parameter Char)
        if not m or "config_parameter" not in kwargs.get(ln, ()):
            continue
        allowed = allowed if allowed is not None else (_config_types(ix.src) or set())
        ftype = m.group(1).lower()
        if allowed and ftype not in allowed:
            out.append((ln, "ERROR", "config", f"a {m.group(1)} field cannot have config_parameter in this Odoo version "
                        f"(res_config.py allows: {', '.join(sorted(allowed))}): opening Settings will crash. Use Char, or a "
                        "normal field on a model instead"))
    return out


def _selection(ix, model, field):
    """Values a Selection field offers here, or None when unknown (dynamic selection / not a Selection)."""
    from .verify_traps5 import _field_call
    vals, any_sel = set(), False
    hits = member_hits(ix, model, field)[0]
    # a Char in one module that a module depending on it turns into a Selection (l10n_ch_hr_payroll 18
    # hr_salary_rule.py l10n_ch_yearly_statement, a Selection only in l10n_ch_hr_payroll_elm_transmission): the
    # values depend on what is installed, and the Char module's own data loads before the Selection exists
    if any((h.get("kind") or "")[:1].isupper() and h.get("kind") not in ("Selection", "Reference") for h in hits):
        return None
    for h in hits:
        code = h.get("code") or ""
        if "Selection(" not in code:
            continue
        call = _field_call(code)
        if call is None:
            return None
        kw = {k.arg: k.value for k in call.keywords}
        sel = kw.get("selection", call.args[0] if call.args else None)
        if sel is None and "selection_add" not in kw:
            if "related" in kw:
                return None                                # the related field's values: not read here
            continue                                       # a redefinition (tracking=True) keeps the values
        f = h.get("file") or ""
        f = f if os.path.isabs(f) else os.path.join(h.get("root") or "", f)
        for node in (sel, kw.get("selection_add")):
            if node is None:
                continue
            # every part resolved or nothing: PAYMENT_STATE_SELECTION + [('sent', ...)] (account 20 status_in_payment),
            # FLOW_OPEN_STATES_SELECTION + FLOW_SENT_STATES_SELECTION (l10n_fr_pdp pdp_flow.py); a constant built by
            # code (base ir_model.py FIELD_TYPES, a comprehension) or a method is unknown
            got = _selection_literal(node, f)
            if got is None:
                return None
            vals |= got
            any_sel = True
    return vals if any_sel and vals else None


def _selection_literal(node, file, depth=0):
    """Keys of a literal selection: a list / tuple of pairs, a module constant of the field's file, A + B."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _selection_literal(node.left, file, depth), _selection_literal(node.right, file, depth)
        return a | b if a is not None and b is not None else None
    if isinstance(node, ast.Name) and depth < 3:
        try:
            mod = ast.parse(open(file, encoding="utf-8", errors="ignore").read())
        except (OSError, SyntaxError, ValueError):
            return None
        value = next((a.value for a in mod.body if isinstance(a, ast.Assign) and len(a.targets) == 1
                      and isinstance(a.targets[0], ast.Name) and a.targets[0].id == node.id), None)
        return None if value is None else _selection_literal(value, file, depth + 1)
    if isinstance(node, (ast.List, ast.Tuple)):
        out = set()
        for e in node.elts:
            if not (isinstance(e, (ast.Tuple, ast.List)) and e.elts and isinstance(e.elts[0], ast.Constant)
                    and isinstance(e.elts[0].value, str)):
                return None
            out.add(e.elts[0].value)
        return out
    return None


def check_selection(ix, lines, added):
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    out, types = [], Types(ix)
    from .project import odoo_version
    # '' is stored as NULL below 20 (19 orm/fields_selection.py convert_to_cache: `if not value: return None`); 20
    # checks it against the selection first (orm/fields_selection.py:229) and raises
    major = int((re.match(r"(?:saas-)?(\d+)", odoo_version(ix.src) or "") or re.match(r"(\d+)", "0")).group(1))
    for cls, model in _class_models(tree):
        if not model:
            continue
        for fn in (n for n in ast.walk(cls) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            body = "\n".join(lines[fn.lineno - 1:fn.end_lineno])
            roots = types.roots(body, model)
            for node in ast.walk(fn):
                pairs, target = [], None
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in (
                        "create", "write") and node.args and isinstance(node.args[0], ast.Dict):
                    target = types.expr_model(ast.get_source_segment("\n".join(lines), node.func.value) or "", roots)
                    pairs = [(k.value, v.value, k.lineno) for k, v in zip(node.args[0].keys, node.args[0].values)
                             if isinstance(k, ast.Constant) and isinstance(v, ast.Constant) and isinstance(v.value, str)]
                elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Attribute) \
                        and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    target = types.expr_model(ast.get_source_segment("\n".join(lines), node.targets[0].value) or "", roots)
                    pairs = [(node.targets[0].attr, node.value.value, node.lineno)]
                for field, value, ln in pairs if target else []:
                    if ln not in added or value == "" and 0 < major < 20:
                        continue
                    vals = _selection(ix, target, field)
                    if vals and value not in vals:
                        out.append((ln, "ERROR", "selection", f"{target}.{field} has no value {value!r} (it offers: "
                                    f"{', '.join(sorted(vals))}): the write fails with 'Wrong value'. Add it to the "
                                    "selection or use an existing value"))
    return out


def check_public_route(lines, added, own=()):
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    out = []
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        deco = " ".join(ast.get_source_segment("\n".join(lines), d) or "" for d in fn.decorator_list)
        auth = ROUTE_AUTH.search(deco) if re.search(r"csrf\s*=\s*False", deco) else None   # a webhook / callback
        body = "\n".join(lines[fn.lineno - 1:fn.end_lineno])
        text = "\n".join(lines)
        helpers = [h for h in set(re.findall(r"self\.(_\w+)\(", body))         # sudo() inside a helper
                   if re.search(rf"def {re.escape(h)}\(.*?(?=\n    def |\Z)", text, re.S)
                   and re.search(r"sudo\(\)|su=True", re.search(rf"def {re.escape(h)}\(.*?(?=\n    def |\Z)", text, re.S).group(0))]
        if not auth or ("sudo()" not in body and not helpers) or not any(ln in added for ln in range(fn.lineno, fn.end_lineno + 1)):
            continue
        calls_own = set(re.findall(r"\.(\w+)\(", body)) & set(own)       # the module's own methods (they may post)
        # a real user is set in the route or in a helper it calls: with_user(owner) / request.update_env(user=...)
        # (a warning there is noise that costs turns)
        called = [m.group(0) for h in set(re.findall(r"self\.(_\w+)\(", body))
                  for m in [re.search(rf"def {re.escape(h)}\(.*?(?=\n    def |\Z)", text, re.S)] if m] \
            + _module_helpers(body, text)
        # request.env(user=SUPERUSER_ID) sets the user as with_user does (2 of 14 fires were waived for it)
        if not (WRITES.search(body) or calls_own) or any(re.search(r"\bwith_user\(|\bupdate_env\(|author_id|\benv\(\s*user\s*=", t)
                                                          for t in [body] + called):
            continue
        out.append((fn.lineno, "WARN", "public-user", f"route {fn.name} runs as the Public user (auth='{auth.group(1)}'); "
                    "sudo() gives rights, not a user: every record it creates and every chatter message it (or a method "
                    "it calls) posts shows 'Public user' as author / owner. This is not about the token or signature "
                    "check (keep it): give the records a real user where the route loads them, e.g. "
                    "rec = request.env['x.model'].sudo().with_user(SUPERUSER_ID).browse(rec_id) (posts as OdooBot; "
                    "from odoo import SUPERUSER_ID), or pass author_id=lead.user_id.partner_id.id to message_post"))
    return out


def check_new_depends(ix, lines, added, mod):
    """An EXISTING module's manifest gets a dependency that no module of the project used before: if the problem
    happens today, that module is not running here (a look-alike / red herring)."""
    if len(added) >= len(lines) - 1:
        return []                                         # a brand-new module: its depends are all new by nature
    from . import project
    from .verify import closure
    used = set()
    for m, root in ix.root_of.items():
        if not project.is_core(root, ix.src):
            used |= closure(ix, m)
    out = []
    for ln in sorted(added):
        if ln > len(lines):
            continue
        for dep in re.findall(r"['\"](\w+)['\"]", lines[ln - 1].split("#")[0]):
            if dep in ix.root_of and dep not in used:
                out.append((ln, "WARN", "new-dependency", f"depends on {dep!r}, which no module of this project used before: "
                            f"it is not running here today, so it is not what causes the reported behaviour. Keep it only if "
                            "your NEW code needs it; otherwise change the code that really runs (odoo_senders / odoo_trace)"))
    return out


def check_selection_family(ix, lines, added, module=""):
    """`move_type == 'out_invoice'`: one value of a family (out_invoice / out_refund / out_receipt) on the model of
    the class. Ask whether the siblings need the same treatment (credit notes, refunds, receipts ...).
    Only on a selection another module defines (a hook this module widens): the module's own values are its design."""
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    out, seen = [], set()
    pat = re.compile(r"\b(\w+)\s*(?:==|!=)\s*['\"](\w+)['\"]|\(\s*['\"](\w+)['\"]\s*,\s*['\"]!?=['\"]\s*,\s*['\"](\w+)['\"]")
    for cls, model in _class_models(tree):
        if not model:
            continue
        # a function that compares the field with two values of a family branches on them (an invoice here, a credit
        # note there): it leaves none out (two commission builds were told every branch left out the other)
        branched = {}
        for fn in (n for n in ast.walk(cls) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            for x in pat.finditer("\n".join(lines[fn.lineno - 1:fn.end_lineno])):
                f, v = (x.group(1), x.group(2)) if x.group(1) else (x.group(3), x.group(4))
                branched.setdefault((fn.lineno, fn.end_lineno, f), set()).add(v)
        for ln in range(cls.lineno, cls.end_lineno + 1):
            if ln not in added:
                continue
            for m in pat.finditer(lines[ln - 1].split("#")[0]):
                field, value = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
                kin = value.split("_")[0]
                if any(a <= ln <= b and f == field and len({v for v in vs if v.split("_")[0] == kin}) > 1
                       for (a, b, f), vs in branched.items()):
                    continue
                if (field, value) in seen or "_" not in value:
                    continue
                seen.add((field, value))
                if re.search(rf"^\s*{field}\s*=\s*fields\.Selection\((?![^\n]*selection_add)", "\n".join(lines), re.M) or not any(
                        h["module"] != module and "Selection(" in (h.get("code") or "") and "selection_add" not in h["code"]
                        for h in member_hits(ix, model, field)[0]):
                    continue                                   # the module's own selection: never on its own values
                vals = _selection(ix, model, field) or set()
                family = sorted(v for v in vals if v != value and v.split("_")[0] == value.split("_")[0])
                if value in vals and family:
                    out.append((ln, "WARN", "selection-family", f"{field} == {value!r} leaves out {', '.join(family)} of the "
                                "same family. Only if the request is about those too, handle them; otherwise leave the code as it is "
                                "(widening a hook made one run act on every invoice)"))
    return out


def check_imports(lines, added):
    """`from <standard library module> import name`: the name must exist (models invent names like QUOTE_ENTITIES)."""
    import importlib
    out = []
    for ln in sorted(added):
        if ln > len(lines):
            continue
        m = re.match(r"\s*from\s+([\w.]+)\s+import\s+\(?([\w\s,]+)", lines[ln - 1])
        if not m or m.group(1).split(".")[0] not in sys.stdlib_module_names:
            continue
        try:
            mod = importlib.import_module(m.group(1))
        except ImportError:
            out.append((ln, "ERROR", "import", f"no module {m.group(1)!r} in the Python standard library: the module fails to load"))
            continue
        for name in (n.split(" as ")[0].strip() for n in m.group(2).split(",")):
            if name and not hasattr(mod, name) and not (hasattr(mod, "__path__") and importlib.util.find_spec(f"{m.group(1)}.{name}")):
                near = difflib.get_close_matches(name, dir(mod), 3, 0.5)
                out.append((ln, "ERROR", "import", f"{m.group(1)} has no {name!r}: the module fails to load (ImportError)"
                            f"{': did you mean ' + ', '.join(near) if near else ''}"))
    return out


@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo      # per edit = a new process (speed)
def _fields_source(src):
    import glob
    files = glob.glob(os.path.join(src, "odoo", "orm", "fields*.py")) + glob.glob(os.path.join(src, "odoo", "fields*.py"))
    return "\n".join(open(f, encoding="utf-8", errors="ignore").read() for f in files)


def check_field_class_attrs(ix, lines, added):
    """`fields.Date.max`: a name that appears nowhere in this version's field classes is invented."""
    text, out = _fields_source(ix.src), []
    if not text:
        return []
    for ln in sorted(added):
        if ln > len(lines):
            continue
        for cls, attr in re.findall(r"\bfields\.([A-Z]\w+)\.(\w+)\b(?!\s*=[^=])", lines[ln - 1].split("#")[0]):
            if not re.search(rf"^class {cls}\b", text, re.M) or attr.startswith("__") or re.search(rf"^\s*(?:def {re.escape(attr)}\b|{re.escape(attr)}\s*[:=])", text, re.M):
                continue
            if True:
                out.append((ln, "ERROR", "api", f"fields.{cls} has no {attr!r} in this Odoo version: it raises "
                            "AttributeError when this line runs: use plain Python instead (e.g. date.max / min()) or what odoo/orm/fields*.py defines"))
    return out


def _module_py_text(moddir, vfs):
    out = []
    for root, _d, files in os.walk(moddir):
        for f in files:
            if f.endswith(".py"):
                p = os.path.join(root, f)
                out.append((p, "\n".join(vfs[p]) if p in vfs else open(p, encoding="utf-8", errors="ignore").read()))
    return out


def _older_than_session(moddir):
    """Most (80 %) of the module's files were last written before this agent session began
    (ODOO_AGENT_SESSION_START, set by the MCP server)."""
    try:
        start = float(os.environ.get("ODOO_AGENT_SESSION_START") or 0)
    except ValueError:
        start = 0
    if not start:
        return False
    times = [os.path.getmtime(os.path.join(r, f)) for r, d, fs in os.walk(moddir)
             for f in fs if f.endswith((".py", ".xml", ".csv", ".js")) and "__pycache__" not in r]
    return bool(times) and sum(t < start for t in times) >= 0.8 * len(times)


@functools.lru_cache(maxsize=None)
def is_new_module(moddir):
    """The module itself is being built now: its manifest is untracked, newly staged, or added in unpushed commits."""
    man = os.path.join(moddir, "__manifest__.py")
    git = lambda *a: subprocess.run([*history.git_cmd(moddir), *a], capture_output=True, text=True)
    if git("rev-parse", "--show-toplevel").returncode != 0 or git("ls-files", "--error-unmatch", man).returncode != 0:
        # no git, or not tracked (client code copied into an Odoo checkout): new unless its files are older than
        # the agent session (a bug fix in a 41-file module got the new-module coverage, tests and one-model asks)
        return not _older_than_session(moddir)
    if git("diff", "--cached", "--name-only", "--diff-filter=A", "--", man).stdout.strip():
        return True
    if history.project_root(moddir):                     # a private history is never pushed: in a snapshot = old
        return False
    if not git("log", "HEAD", "--not", "--remotes", "--diff-filter=A", "--name-only", "--pretty=format:", "--", man).stdout.strip():
        return False
    # a local-only repo (no remote) whose FIRST commit holds the manifest is a project imported as it was (a copied
    # module, a template repo): every commit is "unpushed" there, so that says nothing about a module being built now
    if not git("remote").stdout.strip():
        first = set(git("rev-list", "--max-parents=0", "HEAD").stdout.split())
        if first & set(git("log", "--diff-filter=A", "--format=%H", "--", man).stdout.split()):
            return False
    # an imported snapshot (a copied repo in one local commit) is not a module being built
    added = git("log", "HEAD", "--not", "--remotes", "--diff-filter=A", "--name-only", "--pretty=format:").stdout.split()
    return len(added) <= 200


def check_new_code(ix, path, lines, added, moddir, vfs):
    from .verify_behaviour import (check_dead_settings, check_dropped_keys, check_prompt_reach, check_time_and_links,
                                   check_webhooks)
    from .verify_views import check_owl_directives, check_view_schema
    from .verify_cr import check_cr                      # owl-props, regen-sequence, action-path, app-icon ...
    out = check_cr(ix, path, lines, added, moddir, vfs)
    from .verify_traps import check_traps                # context-today, portal-image, draft-number, ...: .xml and .py
    out += check_traps(ix, path, lines, added, moddir, vfs)
    out += __import__('odoo_agent.verify_traps2', fromlist=['x']).check_traps2(ix, path, lines, added, moddir, vfs)
    out += __import__('odoo_agent.verify_traps3', fromlist=['x']).check_traps3(ix, path, lines, added, moddir, vfs)
    out += __import__('odoo_agent.verify_integrations', fromlist=['x']).check_integrations(ix, path, lines, added, moddir, vfs)
    out += __import__('odoo_agent.verify_odoo_facts', fromlist=['x']).check_odoo_facts(ix, path, lines, added, moddir, vfs)
    out += __import__('odoo_agent.verify_robustness', fromlist=['x']).check_robustness(ix, path, lines, added, moddir, vfs)
    out += __import__('odoo_agent.verify_runtime', fromlist=['x']).check_runtime(ix, path, lines, added, moddir, vfs)
    out += __import__('odoo_agent.verify_traps4', fromlist=['x']).check_traps4(ix, path, lines, added, moddir, vfs)
    # undefined-name, json-str, bad-selection, missing-method, dead-switch, noop-action, stale-compute, demo-in-code,
    # loop-no-savepoint, commit-in-request, label-case
    out += __import__('odoo_agent.verify_traps5', fromlist=['x']).check_traps5(ix, path, lines, added, moddir, vfs)
    out += __import__('odoo_agent.verify_review', fromlist=['x']).check_review(ix, path, lines, added, moddir, vfs)  # js-test-no-mount, count-lags-job, main-company-only
    out += __import__('odoo_agent.verify_version_traps', fromlist=['x']).check_version_traps(ix, path, lines, added, moddir, vfs)  # 17-20 version traps
    out += __import__('odoo_agent.verify_version_traps_js', fromlist=['x']).check_version_traps_js(ix, path, lines, added, moddir, vfs)  # 17-20 version traps: JS tests, tours, OWL templates, bundles
    out += __import__('odoo_agent.verify_orm_ui', fromlist=['x']).check_orm_ui(ix, path, lines, added, moddir, vfs)
    out += __import__('odoo_agent.verify_force_save', fromlist=['x']).check_force_save(path, lines, added, moddir, vfs)
    out += __import__('odoo_agent.verify_version_api', fromlist=['x']).check_version_api(ix, path, lines, added, moddir, vfs)  # 17-20 version API
    out += __import__('odoo_agent.verify_views', fromlist=['x']).check_stub_views(path, lines, added, moddir, vfs)  # stub-view
    out += __import__('odoo_agent.verify_views', fromlist=['x']).check_wizard_unfilled(path, lines, added, moddir, vfs)  # wizard-unfilled
    out += __import__('odoo_agent.verify_contract', fromlist=['x']).check_contract(  # route-missing, response-field
        path, lines, added, moddir, vfs, list(getattr(ix, 'roots', []) or []) + [__import__('odoo_agent.project', fromlist=['x']).framework_dir(ix.src) or ''])
    if is_new_module(moddir):
        out += check_identity(path, lines, added)
    if path.endswith("__manifest__.py"):
        return out + check_new_depends(ix, lines, added, os.path.basename(moddir)) + check_tests_present(moddir, added) \
            + __import__('odoo_agent.verify_upgrade', fromlist=['x']).check_old_syntax(ix, moddir)
    if path.endswith(".py"):
        out += check_api(ix, lines, added, moddir, vfs)
        out += check_config(ix, lines, added, os.path.basename(moddir))
        out += check_selection(ix, lines, added)
        out += check_public_route(lines, added, _module_defs(moddir, vfs))
        out += check_webhooks(lines, added, is_new_module(moddir))
        out += check_time_and_links(lines, added, _model_at(lines), ix, is_new_module(moddir), moddir=moddir)
        out += check_selection_family(ix, lines, added, os.path.basename(moddir))
        out += check_imports(lines, added)
        from .verify_generic import check_generic
        out += check_generic(ix, path, lines, added, moddir, vfs)
        from .verify_quality import check_core_style, check_data_integrity, check_money_dates
        out += check_money_dates(ix, path, lines, added, moddir, vfs) + check_data_integrity(ix, path, lines, added, moddir, vfs)
        from .verify_quality import check_company_comodel
        out += check_company_comodel(ix, path, lines, added, moddir)
        if is_new_module(moddir):
            out += check_core_style(ix, path, lines, added, moddir, vfs)
        from .verify_portal import check_portal_overrides, check_portal_search, check_upload_list
        out += check_portal_overrides(ix, lines, added) + check_portal_search(ix, lines, added, moddir)
        out += check_upload_list(ix, lines, added)
        if is_new_module(moddir):
            from .verify_grants import check_core_flow_access, check_groups_field
            out += check_groups_field(ix, path, lines, added, moddir, vfs)
            out += check_core_flow_access(ix, path, lines, added, moddir, vfs)
        out += check_field_class_attrs(ix, lines, added)
        out += check_same_label(ix, path, lines, added, moddir)
        from .verify_flow import check_flow
        out += check_flow(ix, path, lines, added, moddir, vfs, is_new_module(moddir), _module_defs(moddir, vfs))
        if is_new_module(moddir):
            from .verify_access import check_portal_reads
            out += check_portal_reads(ix, path, lines, added, moddir, vfs)
            out += check_dead_settings(lines, added, moddir, vfs)
            out += check_prompt_reach(lines, added, moddir, vfs)
            out += check_dropped_keys(lines, added, moddir, vfs)
            from .verify_rights import check_child_rules
            out += check_child_rules(ix, path, lines, added, moddir, vfs)
        from .verify_lint import check_portal_author, check_py_lint
        out += check_py_lint(ix, path, lines, added, moddir, vfs) + check_portal_author(ix, path, lines, added, moddir, vfs)
        from .verify_import import check_import          # the package really imports (any ImportError)
        said = {f[0] for f in out if f[2] == "import"}  # the name check above already explains that line
        out += [f for f in check_import(ix, path, moddir, vfs) if f[0] not in said]
    elif path.endswith(".csv"):
        if is_new_module(moddir):
            from .verify_access import check_security_rows
            out += check_security_rows(ix, path, lines, added, moddir, vfs)
        from .verify_data import check_csv_header
        try:                                         # only CSVs the manifest loads are data (static/ samples are not)
            man = ast.literal_eval(open(os.path.join(moddir, "__manifest__.py"), encoding="utf-8").read())
        except (OSError, ValueError, SyntaxError):
            man = {}
        if os.path.relpath(path, moddir) in (man.get("data") or []) + (man.get("demo") or []):
            out += check_csv_header(ix, path, lines, added)
            from .verify_grants import check_access_rows
            out += check_access_rows(ix, path, lines, added, moddir)
            from .verify_data import check_load_order
            out += check_load_order(path, lines, added, moddir, vfs)
    elif path.endswith(".xml"):
        from .verify_data import check_record_fields
        own_models = {m for _p, t in _module_py_text(moddir, vfs) for m in re.findall(r"_name\s*=\s*['\"]([\w.]+)['\"]", t)}
        out += check_record_fields(ix, lines, added, _module_defs(moddir, vfs), own_models)
        from .verify_data import check_foreign_xmlids
        out += check_foreign_xmlids(ix, lines, added, os.path.basename(moddir))
        from .verify_data import check_inherit_locators, check_inherit_selectors, check_xml_domains, check_qweb_directives
        out += check_inherit_selectors(ix, lines, added, path)
        try:
            out += check_inherit_locators(ix, path, lines, added, moddir)
        except Exception:  # noqa: BLE001  (one check's bug must not silence the others)
            if os.environ.get("ODOO_AGENT_DEBUG"):
                import traceback
                traceback.print_exc()
        out += check_qweb_directives(ix, path, lines, added)
        from .verify_removed import check_removed_names_xml
        try:
            out += check_removed_names_xml(ix, lines, added, moddir, vfs, path)
        except Exception:  # noqa: BLE001
            pass
        out += check_xml_domains(ix, lines, added, moddir, vfs)
        from .verify_data import check_load_order
        out += check_load_order(path, lines, added, moddir, vfs)
        if is_new_module(moddir):
            from .verify_access import check_button_rights, check_portal_templates
            from .verify_rights import check_button_groups
            from .verify_lint import check_xml_lint
            for chk, args in ((check_portal_templates, (ix, path, lines, added, moddir)),
                              (check_button_rights, (ix, path, lines, added, moddir, vfs)),
                              (check_button_groups, (ix, path, lines, added, moddir, vfs)),
                              (__import__("odoo_agent.verify_rights", fromlist=["x"]).check_button_menu,
                               (ix, path, lines, added, moddir, vfs)),
                              (check_xml_lint, (ix, path, lines, added, moddir, vfs))):
                try:
                    out += chk(*args)
                except Exception:  # noqa: BLE001  (one check's bug must not silence the others)
                    if os.environ.get("ODOO_AGENT_DEBUG"):
                        import traceback
                        traceback.print_exc()
        from .verify_portal import check_portal_cards
        out += check_portal_cards(ix, lines, added, moddir)
        if is_new_module(moddir):
            from .verify_grants import check_admin_groups
            out += check_admin_groups(ix, path, lines, added, moddir)
        out += check_view_schema(ix, path, lines, added)
        out += check_owl_directives(ix, lines, added)
        from .verify_icons import check_icons
        from .verify_ui import check_qweb_and_mail
        out += check_icons(ix, path, lines, added) + check_qweb_and_mail(ix, path, lines, added)
        from .verify_icons import check_emoji_icons
        out += check_emoji_icons(getattr(ix, "src", None), path, lines, added)
        from .verify_ui import check_kanban_record_fields
        out += check_kanban_record_fields(ix, path, lines, added)
        if is_new_module(moddir):
            from .verify_ui import check_chatter_model, check_portal_like_core, check_views_like_core
            out += check_chatter_model(ix, path, lines, added, moddir, vfs)
            out += check_views_like_core(ix, path, lines, added, moddir, vfs)
            out += check_portal_like_core(ix, path, lines, added, moddir, vfs)
    return out


def check_tests_present(moddir, added):
    """A new module with no tests of its main flows, or test files tests/__init__.py does not import: Odoo runs none
    (a new module with no tests ships its main flows unchecked)."""
    if 1 not in added or not is_new_module(moddir):
        return []
    from .project import tests_off
    tdir = os.path.join(moddir, "tests")
    if tests_off(moddir):
        # the user / the card asked for no tests: if the agent wrote tests/ anyway, say so instead of checking them
        if os.path.isdir(tdir) and any(f.startswith("test_") and f.endswith(".py") for f in os.listdir(tdir)):
            return [(1, "WARN", "tests", "this project asked for NO tests (the card's `tests: no` or the user): delete "
                     "the tests/ folder of this new module")]
        return []
    files = [f[:-3] for f in os.listdir(tdir) if f.startswith("test_") and f.endswith(".py")] if os.path.isdir(tdir) else []
    if not files:
        return [(1, "WARN", "tests", "this new module has no tests: add tests/test_<flow>.py with TransactionCase tests of "
                 "the main flows (outside services mocked) and import them in tests/__init__.py")]
    init = open(os.path.join(tdir, "__init__.py"), encoding="utf-8").read() if os.path.isfile(os.path.join(tdir, "__init__.py")) else ""
    missing = [f for f in files if not re.search(rf"\b{re.escape(f)}\b", init)]
    return [(1, "WARN", "tests", f"tests/__init__.py does not import {', '.join(missing)}: Odoo never runs those tests")] if missing else []


# checks moved to verify_views / verify_behaviour stay reachable as verify_module.<name>
def __getattr__(name):
    import importlib
    for mod in ("verify_views", "verify_behaviour"):
        m = importlib.import_module(f".{mod}", __package__)
        if hasattr(m, name):
            return getattr(m, name)
    raise AttributeError(name)


# ── the module's own identity (a new module that copies core's 'author': 'Odoo S.A.' and the "Part of Odoo" file
# header) ──
def check_identity(path, lines, added):
    """A new module of the user's that claims to be Odoo's, or whose author differs from the project card's."""
    from . import project
    from .core_scope import in_core
    if in_core(path):
        return []                                  # Odoo's own community / enterprise modules: Odoo's author and header
    card = project.find_card(os.path.dirname(path))
    want = (card[0].get("author", "") if card else "").strip()
    out = []
    for i in sorted(added):
        ln = lines[i - 1] if 0 < i <= len(lines) else ""
        m = re.search(r"""['"]author['"]\s*:\s*['"]([^'"]*)['"]""", ln) if path.endswith("__manifest__.py") else None
        if m and "odoo s.a" in m.group(1).lower():
            out.append((i, "WARN", "identity", f"author '{m.group(1)}': this is your module, not Odoo's"
                        + (f": use the project's author '{want}' (project card)" if want else ": use your company's name")))
        elif m and want and m.group(1).strip() != want and not project.is_oca(path):   # OCA: each module keeps its author
            out.append((i, "WARN", "identity", f"author '{m.group(1)}' differs from the project card's author '{want}'"))
        if i <= 3 and re.match(r"#\s*Part of Odoo\. See LICENSE", ln):
            out.append((i, "WARN", "identity", "the 'Part of Odoo' header is Odoo's own: a module of yours does not carry it"))
    return out


# ── two fields of a model with the same label: Odoo warns at install ("Two fields (a, b) of m have the same label") and
# the user sees two identical names in filters, group-bys and exports (a build had two "Repairs", two "Department",
# a "Location" that stock_maintenance has too) ──
REL_ARG = {"Many2one": 1, "One2many": 2, "Many2many": 4, "Selection": 1, "Reference": 1}   # where the string sits by position


def field_label(name, code):
    """The label Odoo gives a field: string= (or its positional place), else the name without _id / _ids, titled.
    None for a related field without a string (it takes its parent's) or code that does not parse."""
    try:
        call = ast.parse(code.strip().split("\n")[0] if code.count("(") == code.count(")") == 0 else code.strip()).body[0].value
    except (SyntaxError, IndexError, AttributeError):
        return None
    if not isinstance(call, ast.Call):
        return None
    kw = {k.arg: k.value for k in call.keywords if k.arg}
    s = kw.get("string")
    kind = getattr(call.func, "attr", "")
    pos = REL_ARG.get(kind, 0)
    if s is None and len(call.args) > pos and isinstance(call.args[pos], ast.Constant) and isinstance(call.args[pos].value, str):
        s = call.args[pos]
    if isinstance(s, ast.Call) and getattr(s.func, "id", "") == "_" and s.args:      # string=_('X')
        s = s.args[0]
    if isinstance(s, ast.Constant) and isinstance(s.value, str):
        return s.value
    if s is not None or "related" in kw:
        return None
    return (name[:-4] if name.endswith("_ids") else name[:-3] if name.endswith("_id") else name).replace("_", " ").title()


def _dep_modules(ix, moddir):
    """The module and every module it depends on (its manifest's depends and theirs), or None when unknown."""
    from .verify import closure
    try:
        deps = ast.literal_eval(open(os.path.join(moddir, "__manifest__.py"), encoding="utf-8").read()).get("depends") or []
        out = closure(ix, os.path.basename(moddir))
        for d in deps:
            out |= closure(ix, d)
        return out
    except Exception:  # noqa: BLE001  (no manifest or no index: compare with every module)
        return None


def check_same_label(ix, path, lines, added, moddir=None):
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    out = []
    # only classes a database with this module loads: an enterprise module outside its depends with the same _name
    # (partner_commission's commission.rule) gave a false label clash and hid the real one, the name itself
    deps = _dep_modules(ix, moddir) if moddir else None
    for cls, model in _class_models(tree):
        if not model:
            continue
        new = any(isinstance(st, ast.Assign) and getattr(st.targets[0], "id", "") == "_name" for st in cls.body) and \
            not _inherits_itself(cls, model)
        if new and deps and cls.lineno in added | {ln - 1 for ln in added}:
            try:
                from .verify import closure
                mine = os.path.basename(moddir)
                # a module that extends this one's model depends on it: only an unrelated module takes the name
                taken = sorted(m for m in {m for (m,) in ix.q("select distinct c.module from classes c join active a "
                                                              "using(root, module) where c.model = ?", (model,))} - deps
                               if mine not in closure(ix, m) | {"base"})       # no depends = base
            except Exception:  # noqa: BLE001
                taken = []
            if taken:
                prefix = os.path.basename(moddir)
                out.append((cls.lineno, "WARN", "model-name-taken", f"{model} is already the model of {', '.join(taken[:3])}: "
                            "a database with both installs one model from the two classes (their required fields and "
                            f"constraints apply to yours). Name it after your module, e.g. {prefix}.{model.split('.')[-1]}"))
        mine = {}
        for st in cls.body:
            if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name) \
                    and isinstance(st.value, ast.Call) and getattr(st.value.func, "value", None) is not None \
                    and getattr(st.value.func.value, "id", "") == "fields":
                mine[st.targets[0].id] = (st.lineno, field_label(st.targets[0].id, ast.get_source_segment("\n".join(lines), st) or ""))
        if not any(ln in added for ln, _l in mine.values()):
            continue
        labels = {}                                     # label -> field names elsewhere (other modules, other files)
        try:                                            # the model, its mixins and _inherits parents: all their fields
            models, todo = {model}, [model]
            while todo and len(models) < 30:
                for (parents,) in ix.q("select c.parents from classes c join active a using(root, module) where c.model = ?",
                                       (todo.pop(),)):
                    for p in json.loads(parents or "[]"):
                        if p not in models:
                            models.add(p)
                            todo.append(p)
            rows = ix.q("select m.name, m.code, c.file, c.model, c.module from members m join classes c on c.id = m.class_id "
                        f"join active a using(root, module) where c.model in ({','.join('?' * len(models))}) "
                        "and m.kind != 'method'", tuple(models))
            rows = [r[:4] for r in rows if not deps or r[4] in deps or r[4] == os.path.basename(moddir or "")]
        except Exception:  # noqa: BLE001  (no index: the module's own fields only)
            rows = []
        best, elsewhere = {}, {}
        for name, code, file, cmodel in rows:
            if os.path.realpath(file or "") == os.path.realpath(path) and cmodel == model:
                continue                                # this class itself (a parent in the same file still counts)
            lab = field_label(name, code or "")
            if lab and (name not in elsewhere or "string" in (code or "")):
                elsewhere[name] = lab
        # an override here without a string keeps the label it already has (mail's vat stays 'Tax ID')
        for name, (ln, lab) in list(mine.items()):
            src = ast.get_source_segment("\n".join(lines), next(st for st in cls.body if isinstance(st, ast.Assign)
                                                               and getattr(st.targets[0], "id", "") == name)) or ""
            if name in elsewhere and not re.search(r"\bstring\s*=", src) and lab == field_label(name, f"{name} = fields.X()"):
                mine[name] = (ln, elsewhere[name])
        best = {n: lab for n, lab in elsewhere.items() if n not in mine}
        for name, lab in best.items():
            labels.setdefault(lab, []).append(name)           # exact, as Odoo compares (case counts)
        seen_here = {}                                   # a pair inside the file: said once, on the later field
        for name, (ln, lab) in sorted(mine.items(), key=lambda kv: kv[1][0]):
            others = labels.get(lab or "", []) + seen_here.get(lab or "", [])
            if lab:
                seen_here.setdefault(lab, []).append(name)
            if ln in added and lab and others:
                out.append((ln, "WARN", "same-label", f"{name} has the label '{lab}' like {', '.join(sorted(others)[:3])} "
                            f"of {model}: Odoo warns at install and users see two '{lab}' in filters, group-bys and "
                            "exports. Give one a distinct string="))
    return out


# ── public-user: helpers that are module-level functions (`call = _get_call(call_id, token)`) ──
def _module_helpers(body, text):
    """The bodies of the module-level functions (def at column 0) that `body` calls by bare name."""
    return [m.group(0) for h in set(re.findall(r"(?<![.\w])(_\w+)\(", body))
            for m in [re.search(rf"^def {re.escape(h)}\(.*?(?=\n\S|\Z)", text, re.S | re.M)] if m]


# ── model-name-taken: _name repeated inside _inherit is an extension, whatever the layout ──
def _inherits_itself(cls, model):
    """_inherit holds model (a list over several lines: website_event `_inherit = [\\n 'event.event', ...]`) or is
    `_inherit = _name` (website ir_module_module.py): the class extends the existing model."""
    for st in cls.body:
        if isinstance(st, ast.Assign) and getattr(st.targets[0], "id", "") == "_inherit":
            if isinstance(st.value, ast.Name) and st.value.id == "_name":
                return True
            if model in {n.value for n in ast.walk(st.value) if isinstance(n, ast.Constant)}:
                return True
    return False
