"""Runtime traps a field review of a connector build found, each a crash or a silent no-op the module's own tests and try
did not reach (they called inner functions; no job of that kind was queued).

  undefined-name     a name a function uses that is not imported, defined or a builtin: NameError the first time the
                     line runs (a webhook used fields.Datetime.now() with no `fields` import: every call answered 500)
  json-str           a value written with str(dict) (Python repr, single quotes) into a field the module reads back with
                     json.loads: the read fails and the reader falls back to its default (a cancellation was exported
                     to the shop as 'shipped')
  bad-selection      a domain value that is not a value of that selection field in this Odoo version (sale.order state
                     'done', removed in 17): the filter silently matches nothing
  missing-method     a method called on an object of a class the module defines, which that class does not have
                     (client.get_records() on the module's own API client): AttributeError on every run
  dead-switch        an on/off or mode field of the module's own model that no code, view condition or script reads:
                     the user changes it and nothing happens
  noop-action        a button method that only returns, or a public method that only logs that it is done: the button
                     or job step does nothing (a 'pricelist export' that wrote 'completed' and synced nothing)
  stale-compute      a stored compute that reads other records with search(): it is recomputed only when its
                     @api.depends fields change, so the stored figure goes stale
  demo-in-code       code or a data file takes a record that only demo data creates (env.ref('product.product_product_4')):
                     on a database without demo data it is missing (None with raise_if_not_found=False, an install
                     error in a data file)
  loop-no-savepoint  a loop that creates records inside try / except Exception with no savepoint: a failing item keeps
                     what it made before the error, and a database error aborts every later item
  commit-in-request  _commit_progress / cr.commit() that a button reaches: outside a scheduled job it commits the user's
                     request halfway, so a later error no longer rolls back
  label-case         a field label starting with a lowercase letter (string='orders'): Odoo labels are capitalised
  import-taxes       an order / invoice line made from another system's data with a price and no tax_ids: Odoo puts the
                     product's default taxes on it, so the imported total differs from the source (a 0%-tax shop order
                     of 20.90 came in at 29.79)
  validate-ignored   picking.button_validate() / production.button_mark_done() called for its effect with the result
                     dropped: when quantities differ it returns the backorder (or another) wizard INSTEAD of validating,
                     so the delivery silently stays open
"""
import ast
import builtins
import os
import re
import symtable

BUILTINS = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__package__", "__spec__", "__loader__", "__path__",
                                 "__builtins__", "__class__", "__annotations__", "__dict__", "__module__", "__qualname__"}
SEARCHES = {"search", "search_count", "search_read", "search_fetch", "_search", "_read_group", "read_group"}
ORM = {"create", "write", "unlink", "search", "browse", "read", "ensure_one", "filtered", "mapped", "sorted", "sudo",
       "with_context", "with_user", "with_company", "exists", "copy", "get", "update", "append", "items", "keys",
       "values", "format", "join", "split", "strip", "replace", "lower", "upper"}


def check_traps5(ix, path, lines, added, moddir=None, vfs=None):
    if not moddir or not added:
        return []
    vfs = vfs or {}
    out = []
    if path.endswith(".py"):
        tree = _parse(lines)
        if tree is None:
            return []
        out += check_undefined(path, lines, added)
        if "/tests/" in path:
            return out
        mod = _Module(moddir, vfs)
        out += check_json_str(lines, added, mod)
        from .core_scope import in_core
        out += check_bad_selection(ix, tree, added, core=in_core(path))
        out += check_missing_method(tree, added, mod)
        out += check_import_taxes(tree, added, mod)
        # judgement calls: for the code being built now (core does each of these on purpose somewhere: it commits
        # after an outside call, keeps demo fallbacks, computes stored defaults with search())
        if _new(moddir) and not re.search(r"(?:^|/)demo/|demo\w*\.py$", path):
            out += check_dead_switch(tree, lines, added, mod)
            out += check_noop_action(tree, added, mod)
            out += check_stale_compute(tree, added, mod.xml)
            if not (_demo_module(moddir) or "/populate/" in path):   # these run with demo data on purpose
                out += check_demo_in_code(ix, lines, added)
            out += check_loop_savepoint(tree, added, mod)
            out += check_commit_in_request(tree, added, mod)
            out += check_label_case(tree, added)
            out += check_validate_ignored(tree, added)
    elif path.endswith(".xml") and not re.search(r"(?:^|/)demo/|demo[^/]*\.xml$", path) and "/tests/" not in path \
            and not _demo_module(moddir) and not _loaded_later(path, moddir, vfs):
        out += check_demo_in_data(ix, lines, added)
    return out


def _demo_module(moddir):
    name = os.path.basename(os.path.normpath(moddir))
    return name.endswith("_demo") or name.startswith("test_")


def _loaded_later(path, moddir, vfs):
    """A file not loaded as install data: a manifest 'demo' entry, a chart template file (account.chart.template
    reads data/template/ by name) or one the module's Python loads on demand (convert_file('point_of_sale',
    'data/scenarios/clothes_data.xml', ...) after loading the demo it needs)."""
    from .verify_cr import _manifest
    rel = os.path.relpath(path, moddir)
    return rel in (_manifest(moddir).get("demo") or []) or rel.startswith(os.path.join("data", "template", "")) \
        or any(f"'{rel}'" in t or f'"{rel}"' in t for f, t in _Module(moddir, vfs).real.items()
               if not f.endswith("__manifest__.py"))


def _new(moddir):
    try:
        from .verify_module import is_new_module
        return is_new_module(moddir)
    except Exception:  # noqa: BLE001  (no git, unreadable: treat as not new)
        return False


def _parse(lines):
    try:
        return ast.parse("\n".join(lines))
    except (SyntaxError, ValueError):
        return None


class _Module:
    """The module's own Python and XML, read once per check run."""
    _cache = {}

    def __init__(self, moddir, vfs):
        key = (os.path.realpath(moddir), tuple(sorted(vfs)))
        if key not in _Module._cache:
            py, xml, js = {}, [], []
            for root, dirs, files in os.walk(moddir):
                dirs[:] = [d for d in dirs if not d.startswith(".") and d != "__pycache__"]
                for f in files:
                    p = os.path.join(root, f)
                    if f.endswith(".py"):
                        py[p] = "\n".join(vfs[p]) if p in vfs else open(p, encoding="utf-8", errors="ignore").read()
                    elif f.endswith((".xml", ".js")):
                        (xml if f.endswith(".xml") else js).append(open(p, encoding="utf-8", errors="ignore").read())
            _Module._cache = {key: (py, "\n".join(xml), "\n".join(js))}
        self.py, self.xml, self.js = _Module._cache[key]
        self.real = {p: t for p, t in self.py.items() if "/tests/" not in p}

    def buttons(self):
        return set(re.findall(r"<button\b(?=[^>]*\btype=['\"]object['\"])[^>]*\bname=['\"](\w+)['\"]", self.xml)) | \
            set(re.findall(r"<button\b[^>]*\bname=['\"](\w+)['\"][^>]*\btype=['\"]object['\"]", self.xml))


# ── undefined-name ──
def check_undefined(path, lines, added):
    src = "\n".join(lines)
    if re.search(r"^\s*from\s+[\w. ]+?\s+import\s+\*", src, re.M):        # also `from .. escpos import *`
        return []
    try:
        top = symtable.symtable(src, path, "exec")
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return []
    defined = {s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}
    missing, where = set(), set()             # where: (line of the def / class / lambda, name) it is undefined in

    def walk(t):
        for s in t.get_symbols():
            n = s.get_name()
            if not s.is_referenced() or n in BUILTINS or n in defined:
                continue
            # a name the scope binds itself (parameter, assignment, loop target) is never undefined: Python 3.13's
            # symtable marks the locals of a NESTED def as global too (def top(groupby): every local was an ERROR)
            implicit = s.is_global() and not s.is_declared_global() and not (
                s.is_local() or s.is_parameter() or s.is_assigned() or s.is_imported() or s.is_namespace()) \
                if t.get_type() != "module" else not (s.is_assigned() or s.is_imported() or s.is_namespace())
            if implicit:
                missing.add(n)
                where.add((t.get_lineno() if t.get_type() != "module" else 0, n))
        for c in t.get_children():
            walk(c)
    walk(top)
    # a name made global by an assignment in a function ('global X; X = 1') is defined
    for node in ast.walk(tree):
        if isinstance(node, ast.Global):
            missing -= set(node.names)
    if not missing:
        return []
    # each use with the scope it sits in: the line to show is a use in the scope where the name is undefined ('self'
    # in a @staticmethod, not a valid self.x in __init__ above it)
    uses = []

    def scan(node, scope):
        for c in ast.iter_child_nodes(node):
            if isinstance(c, ast.Name) and isinstance(c.ctx, ast.Load) and c.id in missing:
                uses.append((c, scope))
            scope_of = c.lineno if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)) \
                else scope
            scan(c, scope_of)
    scan(tree, 0)
    exact = {c.id for c, sc in uses if (sc, c.id) in where}
    out, said = [], set()
    for node in [c for c, sc in uses if (sc, c.id) in where or c.id not in exact]:
        if node.lineno in added and node.id not in said:
            said.add(node.id)
            out.append((node.lineno, "ERROR", "undefined-name", f"{node.id!r} is used here but this function has no "
                        f"{node.id!r} parameter (a @staticmethod, or a function outside the class): NameError the first "
                        "time this line runs. Use a method with self, or call the class / module function directly"
                        if node.id in ("self", "cls") else
                        f"{node.id!r} is used here but never imported or defined "
                        "in this file: NameError the first time this line runs (a webhook that used fields.Datetime.now() "
                        "with no `from odoo import fields` answered 500 to every call). Import it"))
    return out


# ── json-str ──
STR_WRITE = re.compile(r"""(?:['"](\w+)['"]\s*:|\.(\w+)\s*=)\s*str\(\s*(?:([\{\[])|(\w+)\s*\))""")
JSON_READ = re.compile(r"json\.loads\(\s*[\w.]*?\.(\w+)\s*[,)]")


def check_json_str(lines, added, mod):
    read = set()
    for text in mod.real.values():
        read |= set(JSON_READ.findall(text))
    if not read:
        return []
    out = []
    for ln in sorted(added):
        line = lines[ln - 1] if ln <= len(lines) else ""
        for m in STR_WRITE.finditer(line):
            field, var = m.group(1) or m.group(2), m.group(4)
            if field not in read:
                continue
            if var and not any(re.match(rf"\s*{re.escape(var)}\s*=\s*(?:[\{{\[]|dict\()", lines[i])
                               for i in range(max(0, ln - 60), ln - 1)):
                continue                                 # str() of something that is no dict / list
            out.append((ln, "ERROR", "json-str", f"{field} is written with str(...) (Python's repr: single quotes, "
                        f"True/None) but the module reads it with json.loads: that read fails and falls back to its "
                        "default (a cancellation was exported as 'shipped'). Write json.dumps(...)"))
    return out


# ── bad-selection ──
def _typos(wrong, allowed, vals):
    """{wrong value: the allowed value it misspells} for the values of wrong that are a near miss ('timesheets' /
    'timesheet') of an allowed value that vals does not hold already."""
    import difflib
    rest = sorted(set(allowed) - set(vals))
    return {w: m[0] for w in wrong for m in [difflib.get_close_matches(w, rest, 1, 0.85)] if m}


def _selection_values(ix, model, field, _seen=None, adds=False):
    """The values a selection field takes in this checkout (every selection_add of every module, so a value an
    extension adds is never called wrong), or None when the selection is computed. adds=True: also the values a
    model only adds (its base selection is in a parent model: _name + _inherit, a mixin)."""
    rows = ix.q("select c.file, m.code from members m join classes c on c.id = m.class_id where c.model = ? "
                "and m.name = ? and m.kind = 'Selection'", (model, field))
    values, known = set(), False
    for file, code in rows:
        call = _field_call(code)
        if call is None:
            continue
        kw = {k.arg: k.value for k in call.keywords}
        sel = kw.get("selection", call.args[0] if call.args else None)
        if sel is not None:
            vals = _literal_pairs(sel, file)
            if vals is None:
                return None                              # a method / lambda: computed, not checkable
            values |= vals
            known = True
        if "selection_add" in kw:
            values |= _literal_pairs(kw["selection_add"], file) or set()
    return values if known or (adds and values) else None


def _field_call(code):
    try:
        node = ast.parse((code or "").strip()).body[0]
    except (SyntaxError, IndexError, ValueError):
        return None
    value = getattr(node, "value", None)
    return value if isinstance(value, ast.Call) else None


def _literal_pairs(node, file):
    if isinstance(node, ast.Name):
        try:
            mod = ast.parse(open(file, encoding="utf-8", errors="ignore").read())
        except (OSError, SyntaxError, ValueError):
            return None
        node = next((a.value for a in mod.body if isinstance(a, ast.Assign) and len(a.targets) == 1
                     and isinstance(a.targets[0], ast.Name) and a.targets[0].id == node.id), None)
        if node is None:
            return None
    if not isinstance(node, (ast.List, ast.Tuple)):
        return None
    out = set()
    for e in node.elts:
        if isinstance(e, (ast.Tuple, ast.List)) and e.elts and isinstance(e.elts[0], ast.Constant):
            out.add(e.elts[0].value)
        else:
            return None
    return out


def _comodel(ix, model, field):
    for (code,) in ix.q("select m.code from members m join classes c on c.id = m.class_id where c.model = ? and "
                        "m.name = ? and m.kind = 'Many2one'", (model, field)):
        call = _field_call(code)
        if call is not None:
            kw = {k.arg: k.value for k in call.keywords}
            target = call.args[0] if call.args else kw.get("comodel_name")
            if isinstance(target, ast.Constant) and isinstance(target.value, str):
                return target.value
    return None


def _env_model(node):
    """'sale.order' of self.env['sale.order'] (also through .sudo() / .with_company(...) / .with_context(...))."""
    while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        node = node.func.value
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "env":
        sl = node.slice
        if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
            return sl.value
    return None


def _domain_tuples(arg, lists):
    if isinstance(arg, ast.List):
        return [e for e in arg.elts if isinstance(e, (ast.Tuple, ast.List))]
    if isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Add):
        return _domain_tuples(arg.left, lists) + _domain_tuples(arg.right, lists)
    if isinstance(arg, ast.Name):
        return lists.get(arg.id, [])
    return []


def check_bad_selection(ix, tree, added, core=False):
    """core: Odoo's own module, where a stale value next to valid ones (an upgrade leftover) and a stale case of a
    dispatch over one value are dead but harmless (every such core row read by hand); a user's module still hears."""
    if ix is None:
        return []
    out, cache = [], {}
    for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        lists = {}                                       # domain = [...] in this function (and domain + [...])
        for n in ast.walk(fn):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                got = _domain_tuples(n.value, lists)
                if got:
                    lists[n.targets[0].id] = lists.get(n.targets[0].id, []) + got
        for call in [n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                     and n.func.attr in SEARCHES]:
            model = _env_model(call.func.value)
            arg = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "domain"), None)
            if not model or arg is None:
                continue
            for t in _domain_tuples(arg, lists):
                if len(t.elts) != 3 or not all(isinstance(e, ast.Constant) for e in t.elts[:2]):
                    continue
                path, op, val = t.elts[0].value, t.elts[1].value, t.elts[2]
                if op not in ("=", "!=", "in", "not in") or not isinstance(path, str) or t.lineno not in added:
                    continue
                vals = [val.value] if isinstance(val, ast.Constant) else \
                    [e.value for e in val.elts if isinstance(e, ast.Constant)] if isinstance(val, (ast.Tuple, ast.List)) else []
                vals = [v for v in vals if isinstance(v, str)]
                parts, where = path.split("."), model
                for hop in parts[:-1]:
                    where = _comodel(ix, where, hop) if where else None
                if not where or len(parts) > 2 or not vals:
                    continue
                key = (where, parts[-1])
                if key not in cache:
                    cache[key] = _selection_values(ix, *key)
                allowed = cache[key]
                wrong = [v for v in vals if allowed is not None and v not in allowed]
                # ('state', 'in', ['purchase', 'done']) on 20's purchase.order (purchase_order.py, 'done' gone): a
                # leftover next to a valid value, the filter still matches what it meant; unless a wrong value is a
                # typo of a value the list lacks (crm_sale_project 'timesheets' for 'timesheet': those lines are missed)
                if core and wrong and len(wrong) < len(vals) and not _typos(wrong, allowed, vals):
                    continue
                if wrong:
                    out.append((t.lineno, "ERROR" if len(wrong) == len(vals) else "WARN", "bad-selection", f"{', '.join(map(repr, wrong))} is not a value of "
                                f"{where}.{parts[-1]} in this Odoo ({', '.join(sorted(allowed))}): the filter silently "
                                "matches nothing for it. Use a value the field has"))
    # rec.tracking != 'none' (20 has lot / serial, no tracking is False): a compare of a record's selection with a
    # value the field does not have, on a record whose model is provable (self, a typed variable): always true / false
    from .types import Types
    from .cmd_where import chain_models
    from .verify_module import _class_models
    types = Types(ix)
    for cls, model in _class_models(tree):
        for fn in (n for n in ast.walk(cls) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            body = ast.unparse(fn)
            roots = None
            # if x.sex == 'male' / elif x.sex == 'female' / elif x.sex == 'other' / else (l10n_au_hr_payroll_account
            # l10n_au_super_stream.py): a stale case of a dispatch over the same value is dead code, nothing is missed
            chain_of, elifs = {}, {id(n.orelse[0]) for n in ast.walk(fn) if isinstance(n, ast.If)
                                   and len(n.orelse) == 1 and isinstance(n.orelse[0], ast.If)}
            for top in (n for n in ast.walk(fn) if isinstance(n, ast.If) and id(n) not in elifs):
                tests, n = [], top
                while True:
                    tests.append(n.test)
                    if not (len(n.orelse) == 1 and isinstance(n.orelse[0], ast.If)):
                        break
                    n = n.orelse[0]
                for t in tests:
                    chain_of[id(t)] = tests
            for cmp in [n for n in ast.walk(fn) if isinstance(n, ast.Compare) and n.lineno in added and len(n.ops) == 1
                        and isinstance(n.left, ast.Attribute) and isinstance(n.ops[0], (ast.Eq, ast.NotEq, ast.In, ast.NotIn))]:
                right = cmp.comparators[0]
                vals = [right.value] if isinstance(right, ast.Constant) else \
                    [e.value for e in right.elts if isinstance(e, ast.Constant)] if isinstance(right, (ast.Tuple, ast.List, ast.Set)) else []
                vals = [v for v in vals if isinstance(v, str) and v]
                if not vals:
                    continue
                roots = roots if roots is not None else types.roots(body, model)
                recv = ast.unparse(cmp.left.value)
                head, _, rest = recv.partition(".")
                where = roots.get(head) and (types.walk(roots[head], "." + rest) if rest else roots[head])
                if not where:
                    # the parameter of `records.filtered(lambda x: x.state in [...])`: a record of `records`
                    lam = next((c for c in ast.walk(fn) if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                                and c.func.attr in ("filtered", "sorted", "mapped") and c.args
                                and isinstance(c.args[0], ast.Lambda) and [a.arg for a in c.args[0].args.args] == [head]
                                and c.args[0].lineno <= cmp.lineno <= (c.args[0].end_lineno or c.args[0].lineno)), None)
                    if lam is not None:
                        h2, _, r2 = ast.unparse(lam.func.value).partition(".")
                        base = roots.get(h2) and (types.walk(roots[h2], "." + r2) if r2 else roots[h2])
                        where = base and (types.walk(base, "." + rest) if rest else base)
                if not where:
                    continue
                key = (where, cmp.left.attr)
                if key not in cache:
                    chain = chain_models(ix, where)
                    per = [x for x in (_selection_values(ix, m, cmp.left.attr) for m in chain) if x is not None]
                    added_vals = [_selection_values(ix, m, cmp.left.attr, adds=True) or set() for m in chain]
                    cache[key] = set().union(*per, *added_vals) if per else None
                allowed = cache[key]
                left = ast.unparse(cmp.left)
                if core and allowed and set(vals) & allowed and set(vals) - allowed \
                        and not _typos(set(vals) - allowed, allowed, vals):
                    continue
                if core and allowed and any(t is not cmp and isinstance(t, ast.Compare) and isinstance(t.ops[0], ast.Eq)
                                   and ast.unparse(t.left) == left and isinstance(t.comparators[0], ast.Constant)
                                   and t.comparators[0].value in allowed for t in chain_of.get(id(cmp), ())) \
                        and not _typos(vals, allowed, vals):
                    continue
                if allowed and not set(vals) & allowed:
                    out.append((cmp.lineno, "ERROR", "bad-selection", f"{', '.join(map(repr, vals))} is not a value of "
                                f"{where}.{cmp.left.attr} in this Odoo ({', '.join(sorted(allowed))}): this test is always "
                                f"{'false' if isinstance(cmp.ops[0], (ast.Eq, ast.In)) else 'true'}. An empty selection is False"))
                elif allowed and set(vals) - allowed:
                    # some values gone (account.payment 'in_process', removed in 20): the records it meant are missed
                    wrong = [v for v in vals if v not in allowed]
                    out.append((cmp.lineno, "WARN", "bad-selection", f"{', '.join(map(repr, wrong))} is not a value of "
                                f"{where}.{cmp.left.attr} in this Odoo ({', '.join(sorted(allowed))}): that part of the "
                                "test never matches. Use the value that replaced it, or drop it"))
    return out


# ── missing-method ──
def _plain_classes(mod):
    """{class name: (methods and attributes, ok)} of the module's own non-Odoo classes."""
    classes, dynamic = {}, set()
    for text in mod.real.values():
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            continue
        dynamic |= {n.args[0].id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                    and n.func.id == "setattr" and n.args and isinstance(n.args[0], ast.Name)}
        for c in [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]:
            attrs = {s.targets[0].id for s in c.body if isinstance(s, ast.Assign) and len(s.targets) == 1
                     and isinstance(s.targets[0], ast.Name)}
            if attrs & {"_name", "_inherit"} or any(re.search(r"Model|Controller|Exception|Error|Warning|Enum|TypedDict|"
                                                              r"NamedTuple|Protocol|Thread|Mixin",
                                                              ast.unparse(b)) for b in c.bases):
                continue
            names = attrs | {f.name for f in c.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
            names |= {t.attr for n in ast.walk(c) if isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign))
                      for t in (n.targets if isinstance(n, ast.Assign) else [n.target])
                      if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self"}
            bases = [ast.unparse(b) for b in c.bases if ast.unparse(b) != "object"]
            classes[c.name] = (names, bases, any(isinstance(d, ast.Name) and d.id == "dataclass" for d in c.decorator_list))
    # a base the module defines adds its names; any other base: unknown, the class is not checked. Nor is a class
    # filled at runtime: setattr(SMTPConnection, name, ...) over smtplib's names (base ir_mail_server.py), __getattr__
    out = {}
    for name, (names, bases, _dc) in classes.items():
        ok = all(b in classes for b in bases) and name not in dynamic and "__getattr__" not in names
        for b in bases:
            if b in classes:
                names = names | classes[b][0]
        if ok:
            out[name] = names
    return out


def check_missing_method(tree, added, mod):
    classes = _plain_classes(mod)
    if not classes:
        return []
    factories = {}                                       # function name -> class it returns
    for text in mod.real.values():
        try:
            t = ast.parse(text)
        except (SyntaxError, ValueError):
            continue
        for fn in [n for n in ast.walk(t) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            rets = [r for r in ast.walk(fn) if isinstance(r, ast.Return)]
            made = {r.value.func.id for r in rets if isinstance(r.value, ast.Call)
                    and isinstance(r.value.func, ast.Name) and r.value.func.id in classes}
            if made and len(made) == 1 and all(isinstance(r.value, ast.Call) and isinstance(r.value.func, ast.Name)
                                               and r.value.func.id in made for r in rets):
                factories.setdefault(fn.name, set()).update(made)
    factories = {k: next(iter(v)) for k, v in factories.items() if len(v) == 1}

    def made_by(call):
        if not isinstance(call, ast.Call):
            return None
        f = call.func
        if isinstance(f, ast.Name):
            return f.id if f.id in classes else factories.get(f.id)
        if isinstance(f, ast.Attribute):
            return factories.get(f.attr)
        return None
    out = []
    for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        assigned = {}
        for n in ast.walk(fn):
            targets = [t for t in getattr(n, "targets", []) or [getattr(n, "target", None)] if isinstance(t, ast.Name)] \
                if isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.For, ast.With)) else []
            for t in targets:
                assigned.setdefault(t.id, []).append(made_by(n.value) if isinstance(n, ast.Assign) else None)
        kinds = {v: c[0] for v, c in assigned.items() if c[0] and all(x == c[0] for x in c)}
        for n in ast.walk(fn):
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)) or n.lineno not in added:
                continue
            obj = n.func.value
            cls = kinds.get(obj.id) if isinstance(obj, ast.Name) else made_by(obj)
            meth = n.func.attr
            if cls and meth not in classes[cls] and not meth.startswith("__"):
                out.append((n.lineno, "ERROR", "missing-method", f"{meth}() is called on a {cls}, which the module "
                            f"defines without it: AttributeError every time this runs (a returns import called "
                            f"client.get_records() and failed on every run). Use a method {cls} has, or add it"))
    return out


# ── dead-switch ──
SWITCH = re.compile(r"^(?:auto|enable|allow|use|export|import|sync|send|show|calculate|force|apply|skip|notify)_|"
                    r"_(?:enabled|mode|behaviou?r|policy|strategy|source|action|on_\w+)$")
SETTINGS = re.compile(r"^res\.(company|config\.settings)$")


def _class_model(c):
    for s in c.body:
        if isinstance(s, ast.Assign) and len(s.targets) == 1 and isinstance(s.targets[0], ast.Name) \
                and s.targets[0].id in ("_name", "_inherit") and isinstance(s.value, ast.Constant):
            return s.targets[0].id, s.value.value
    return None, None


def check_dead_switch(tree, lines, added, mod):
    out = []
    every = "\n".join(mod.real.values())
    for c in [n for n in tree.body if isinstance(n, ast.ClassDef)]:
        kind, model = _class_model(c)
        if kind != "_name" or not model or SETTINGS.search(model):
            continue                                     # the module's own models (settings: dead-setting)
        for s in c.body:
            if not (isinstance(s, ast.Assign) and len(s.targets) == 1 and isinstance(s.targets[0], ast.Name)
                    and isinstance(s.value, ast.Call) and getattr(s.value.func, "attr", "") in ("Boolean", "Selection")
                    and s.lineno in added):
                continue
            name = s.targets[0].id
            kw = {k.arg for k in s.value.keywords}
            if not SWITCH.search(name) or kw & {"compute", "related"}:
                continue
            uses = len(re.findall(rf"\b{re.escape(name)}\b", every))
            in_xml = re.search(rf"""(?:invisible|readonly|required|column_invisible|domain|context|filter_domain|"""
                               rf"""decoration-\w+|t-if|t-elif|t-att[\w-]*|t-out|t-esc|eval)=["'][^"']*\b{re.escape(name)}\b""",
                               mod.xml)
            if uses <= 1 and not in_xml and not re.search(rf"\b{re.escape(name)}\b", mod.js):
                out.append((s.lineno, "WARN", "dead-switch", f"{name!r} is a switch the user can set, but no code, view "
                            "condition or script of the module reads it: changing it does nothing (21 of a connector's "
                            "store settings were like this). Read it where it applies, or remove it"))
    return out


# ── noop-action ──
LOGS = {"log", "info", "debug", "warning", "message_post"}


def _body(fn):
    body = list(fn.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        body = body[1:]                                  # the docstring
    return body


def check_noop_action(tree, added, mod):
    buttons, out = mod.buttons(), []
    # a base method other classes of the module override (a mapping base's action_auto_map) is a hook, not a no-op
    defined = {}
    for text in mod.real.values():
        for name in re.findall(r"^\s+def (\w+)\(", text, re.M):
            defined[name] = defined.get(name, 0) + 1
    for c in [n for n in tree.body if isinstance(n, ast.ClassDef) and _class_model(n)[1]]:
        for fn in [f for f in c.body if isinstance(f, ast.FunctionDef) and f.lineno in added]:
            body = _body(fn)
            empty = all(isinstance(s, ast.Pass) or (isinstance(s, ast.Return) and (
                s.value is None or isinstance(s.value, ast.Constant))) for s in body)
            logs = [s for s in body if isinstance(s, ast.Expr) and isinstance(s.value, ast.Call)
                    and getattr(s.value.func, "attr", "") in LOGS]
            only_logs = logs and all(s in logs or isinstance(s, ast.Return) and (
                s.value is None or isinstance(s.value, ast.Constant)) for s in body) and \
                re.search(r"(?i)complet|done|success|finish|imported|exported|synced", ast.unparse(logs[-1]))
            # every button for it is shown to developers only (groups base.group_no_one, invisible="not is_superuser"):
            # a hook localisations fill in (hr_payroll action_export_payslip)
            tags = re.findall(r"<button\b[^>]*\bname=['\"]%s['\"][^>]*>" % re.escape(fn.name), mod.xml)
            dev = tags and all(re.search(r"group_no_one|not is_superuser", t) for t in tags)
            if empty and fn.name in buttons and defined.get(fn.name, 0) <= 1 and not dev and \
                    not re.search(r"reload|refresh|cancel|close|discard|dummy|noop|back", fn.name) and \
                    not re.search(rf"\b{re.escape(fn.name)}\b", mod.js):
                out.append((fn.lineno, "WARN", "noop-action", f"the button {fn.name} does nothing (its method only "
                            "returns): the user presses it and nothing happens. Build what it is for, or remove it"))
            elif only_logs and not fn.name.startswith("_"):
                out.append((fn.lineno, "WARN", "noop-action", f"{fn.name} only writes that it is done and does nothing "
                            "else: the job or button reports success for work never done (a 'pricelist export' that "
                            "synced nothing). Build it, or say it is not built"))
    return out


# ── stale-compute ──
def check_stale_compute(tree, added, xml=""):
    out = []
    for c in [n for n in tree.body if isinstance(n, ast.ClassDef)]:
        methods = {f.name: f for f in c.body if isinstance(f, ast.FunctionDef)}
        for s in c.body:
            if not (isinstance(s, ast.Assign) and isinstance(s.value, ast.Call) and s.lineno in added
                    and isinstance(s.value.func, ast.Attribute)):
                continue
            kw = {k.arg: k.value for k in s.value.keywords}
            comp, store = kw.get("compute"), kw.get("store")
            if not (isinstance(comp, ast.Constant) and isinstance(store, ast.Constant) and store.value is True):
                continue
            ro = kw.get("readonly")
            if s.value.func.attr not in ("Integer", "Float", "Monetary") or (isinstance(ro, ast.Constant) and ro.value is False):
                continue                                 # a stored default the user may change is meant to stay
            fn = methods.get(comp.value)
            reads = fn and [n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                            and n.func.attr in SEARCHES and _env_model(n.func.value)]
            # depends on the records it counts (a One2many, a dotted path): recomputed when they change, as core does
            dep_names = [a.value for d in (fn.decorator_list if fn else []) if "depends" in ast.unparse(d)
                         for a in getattr(d, "args", []) if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            relational = {t.targets[0].id for t in c.body if isinstance(t, ast.Assign) and isinstance(t.value, ast.Call)
                          and isinstance(t.targets[0], ast.Name)
                          and getattr(t.value.func, "attr", "") in ("One2many", "Many2many", "Many2one")}
            if any("." in d or d in relational for d in dep_names):
                continue
            # @api.depends(lambda self: self._issues_dependencies()): a list built in code, not readable here
            # (hr_payroll 20 hr_payslip.py issues / warning_count)
            if any("depends" in ast.unparse(d) and any(not isinstance(a, ast.Constant) for a in getattr(d, "args", []))
                   for d in (fn.decorator_list if fn else [])):
                continue
            if reads:
                deps = next((ast.unparse(d) for d in fn.decorator_list if "depends" in ast.unparse(d)), "no @api.depends")
                name = s.targets[0].id if isinstance(s.targets[0], ast.Name) else ""
                # a pivot / graph measure must stay stored (measure-unstored): "make it not stored" sent a connector's
                # dashboard back and forth between the two rules
                measure = name and re.search(r'<field\b[^>]*\bname=["\']%s["\'][^>]*\btype=["\']measure' % name, xml)
                fix = ("It is a pivot / graph measure, so it stays stored: depend on the records it reads (a One2many "
                       "and its fields, e.g. @api.depends('order_ids.amount_total'))") if measure else \
                    "Make it not stored, or depend on the fields it reads"
                out.append((s.lineno, "WARN", "stale-compute", f"{s.targets[0].id if isinstance(s.targets[0], ast.Name) else 'this field'}"
                            f" is stored, but {comp.value} reads other records with {reads[0].func.attr}(): it is "
                            f"recomputed only when {deps} changes, so the stored value goes stale. {fix}"))
    return out


# ── demo-in-code / demo in a data file ──
REF = re.compile(r"""(?:\bref=|env\.ref\(\s*|\bref\(\s*)["'](\w+)\.(\w+)["']""")
DEMO = re.compile(r"(?:^|/)demo/|demo[^/]*\.xml$")


def _demo_only(ix, xid):
    files = [r[0] for r in ix.q("select file from records where xid = ?", (xid,))]
    return bool(files) and all(DEMO.search(f) for f in files)


def _demo_aware_lines(lines):
    """Lines whose demo reference is handled: inside a function or an `if` about demo data (`if
    env.ref('base.module_x').demo:`, _load_demo_data), or an env.ref(..., False) used only as a test (`if ref(..):`,
    `stage = ref(.., False)` then `if stage:`): without demo data the code takes the other branch on purpose."""
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return set()
    out = set()
    span = lambda n: range(n.lineno, (n.end_lineno or n.lineno) + 1)  # noqa: E731
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and "demo" in n.name.lower() \
                or isinstance(n, ast.If) and re.search(r"\bdemo\b|\.demo\b", ast.unparse(n.test)):
            out.update(span(n))
        # `a and b` tests a; `ref(.., False) or fallback` USES whatever it gets (a demo product on real orders)
        tests = [n.test] if isinstance(n, (ast.If, ast.IfExp, ast.While)) else n.values[:-1] \
            if isinstance(n, ast.BoolOp) and isinstance(n.op, ast.And) else []
        for t in tests:
            for c in ast.walk(t):
                if isinstance(c, ast.Call) and _soft_ref(c):
                    out.update(span(c))
        # stage = env.ref('x', raise_if_not_found=False) ... if stage: (every use of the name is behind a test of it)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for a in (x for x in ast.walk(n) if isinstance(x, ast.Assign) and len(x.targets) == 1
                      and isinstance(x.targets[0], ast.Name) and isinstance(x.value, ast.Call) and _soft_ref(x.value)):
                name = a.targets[0].id
                # uses from the assignment on (l10n_ec_edi __init__.py: `for company in companies` above is another name)
                uses = [u for u in ast.walk(n) if isinstance(u, ast.Name) and u.id == name and u is not a.targets[0]
                        and u.lineno >= a.lineno]
                tested = lambda t: any(isinstance(u, ast.Name) and u.id == name for u in ast.walk(t))  # noqa: E731
                guards = [(i.lineno, i.end_lineno or i.lineno) for i in ast.walk(n) if isinstance(i, ast.If)
                          and i.lineno > a.lineno and tested(i.test)]
                # `if not x ...: return` exits without it: the rest of the function has it (hr_work_entry_contract_attendance
                # _generate_attendances). `render(x and x.id)` is no guard: the page works only with demo data
                guards += [(i.lineno, n.end_lineno or i.lineno) for i in ast.walk(n) if isinstance(i, ast.If)
                           and i.lineno > a.lineno and tested(i.test) and i.body
                           and isinstance(i.body[-1], (ast.Return, ast.Raise, ast.Continue))]
                # `x or env.ref('mod.real_record')`: without demo data the record the module ships is used
                # (industry_fsm_report __init__.py post_init: fsm_worksheet_template2 or ...fsm_worksheet_template)
                fallback = {id(o.values[0]) for o in ast.walk(n) if isinstance(o, ast.BoolOp) and isinstance(o.op, ast.Or)
                            and isinstance(o.values[-1], ast.Call) and getattr(o.values[-1].func, "attr", "") == "ref"
                            and not _soft_ref(o.values[-1])}
                rest = [u for u in uses if id(u) not in fallback]
                if uses and all(any(g0 <= u.lineno <= g1 for g0, g1 in guards) for u in rest):
                    out.update(span(a))
    return out


def _soft_ref(call):
    """env.ref('x.y', raise_if_not_found=False) / ref('x.y', False)"""
    return getattr(call.func, "attr", getattr(call.func, "id", "")) == "ref" and (
        any(k.arg == "raise_if_not_found" and isinstance(k.value, ast.Constant) and k.value.value is False
            for k in call.keywords)
        or len(call.args) > 1 and isinstance(call.args[1], ast.Constant) and call.args[1].value is False)


def check_demo_in_code(ix, lines, added):
    if ix is None:
        return []
    out, aware = [], None
    for ln in sorted(added):
        for m in REF.finditer(lines[ln - 1] if ln <= len(lines) else ""):
            xid = f"{m.group(1)}.{m.group(2)}"
            if _demo_only(ix, xid):
                aware = _demo_aware_lines(lines) if aware is None else aware
                if ln in aware:
                    continue
                out.append((ln, "WARN", "demo-in-code", f"{xid} exists only in demo data: on a real database (no demo) "
                            "it is missing, and with raise_if_not_found=False the code silently gets nothing (a "
                            "connector put a demo product on unmapped order lines). Use a setting or a record of the module"))
    return out


def check_demo_in_data(ix, lines, added):
    if ix is None:
        return []
    out = []
    for ln in sorted(added):
        for m in REF.finditer(lines[ln - 1] if ln <= len(lines) else ""):
            xid = f"{m.group(1)}.{m.group(2)}"
            if _demo_only(ix, xid):
                out.append((ln, "ERROR", "demo-in-code", f"this data file uses {xid}, which only demo data creates: "
                            "installing on a database without demo data fails here. Move the record to demo/, or make "
                            "the one it needs"))
    return out


# ── loop-no-savepoint ──
def check_loop_savepoint(tree, added, mod=None):
    out = []
    for loop in [n for n in ast.walk(tree) if isinstance(n, (ast.For, ast.While))]:
        for t in [n for n in loop.body if isinstance(n, ast.Try)]:
            broad = [h for h in t.handlers if h.type is None or ast.unparse(h.type) in ("Exception", "BaseException")]
            if not broad or any(isinstance(n, ast.Raise) for h in broad for n in ast.walk(h)) or t.lineno not in added:
                continue
            # the except branch rolls the failed item back itself (cr.rollback(), ir.cron _rollback_progress:
            # marketing_automation marketing_campaign.py, sale_subscription _subscription_rollback_cursor)
            if any(isinstance(n, ast.Call) and "rollback" in ast.unparse(n.func) for h in broad for n in ast.walk(h)):
                continue
            makes = [n for s in t.body for n in ast.walk(s) if isinstance(n, ast.Call)
                     and getattr(n.func, "attr", "") in ("create", "write", "unlink")]
            saved = any("savepoint" in ast.unparse(n) for s in t.body for n in ast.walk(s) if isinstance(n, ast.With)) \
                or any("savepoint" in ast.unparse(n) for n in ast.walk(loop) if isinstance(n, ast.With) and t in ast.walk(n))
            if makes and not saved and not _reported_per_batch(tree, loop, broad, mod):
                out.append((t.lineno, "WARN", "loop-no-savepoint", "each item creates records inside try / except "
                            "Exception with no savepoint: a failing item keeps what it made before the error (an order "
                            "record with no sales order, then skipped as 'already imported'), and a database error "
                            "aborts every later item. Put the item in `with self.env.cr.savepoint():`"))
    return out


def _reported_per_batch(tree, loop, handlers, mod):
    """The except branch posts the failure on the item (message_post / _message_log) and every caller of the method
    commits or rolls back around each call: the partial item is kept on purpose and shown on it, and a database error
    loses only that batch (enterprise 18-20 delivery_starshipit get_starshipit_price_update, called per carrier by
    stock_picking.py _cron_starshipit_fetch_and_update_prices with commit / rollback)."""
    if mod is None or not any(isinstance(n, ast.Call) and getattr(n.func, "attr", "") in ("message_post", "_message_log")
                              for h in handlers for n in ast.walk(h)):
        return False
    fns = [f for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
           and f.lineno <= loop.lineno <= (f.end_lineno or f.lineno)]
    if not fns:
        return False
    name, calls, covered = max(fns, key=lambda f: f.lineno).name, set(), set()
    for p, text in mod.py.items():
        if "/tests/" in p or f".{name}(" not in text:
            continue
        try:
            other = ast.parse(text)
        except SyntaxError:
            return False
        calls |= {(p, id(n)) for n in ast.walk(other) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == name}
        for t in (n for n in ast.walk(other) if isinstance(n, ast.Try)):
            if any(isinstance(n, ast.Call) and "rollback" in ast.unparse(n.func) for h in t.handlers for n in ast.walk(h)):
                covered |= {(p, id(n)) for b in t.body for n in ast.walk(b) if isinstance(n, ast.Call)}
    return bool(calls) and calls <= covered


# ── commit-in-request ──
def check_commit_in_request(tree, added, mod):
    buttons = mod.buttons()
    if not buttons:
        return []
    calls, defs = {}, set()
    for text in mod.real.values():
        try:
            t = ast.parse(text)
        except (SyntaxError, ValueError):
            continue
        for fn in [n for n in ast.walk(t) if isinstance(n, ast.FunctionDef)]:
            defs.add(fn.name)
            calls.setdefault(fn.name, set()).update(
                n.func.attr for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute))
    reach, todo = set(), [b for b in buttons if b in defs]
    while todo:
        n = todo.pop()
        if n in reach:
            continue
        reach.add(n)
        todo += [c for c in calls.get(n, ()) if c in defs and c not in ORM and c not in reach]
    out = []
    for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in reach]:
        # `if auto_commit:` on a parameter of the method: the caller chooses to commit per item on purpose (a
        # connector sync, idempotent against the remote API: sale_tiktok tiktok_item.py _sync_inventory)
        params = {a.arg for a in fn.args.args + fn.args.kwonlyargs}
        flag = lambda t: isinstance(t, ast.Name) and t.id in params or isinstance(t, ast.BoolOp) \
            and isinstance(t.op, ast.And) and any(isinstance(v, ast.Name) and v.id in params for v in t.values)  # noqa: E731
        flagged = {id(c) for i in ast.walk(fn) if isinstance(i, ast.If) and flag(i.test) for b in i.body for c in ast.walk(b)}
        for n in ast.walk(fn):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.lineno in added and id(n) not in flagged and (
                    n.func.attr == "_commit_progress"):
                out.append((n.lineno, "WARN", "commit-in-request", f"a button reaches this commit ({fn.name}): outside a "
                            "scheduled job _commit_progress / cr.commit() commits the user's request halfway, so a later "
                            "error no longer rolls back. Commit only in the job itself, or not at all"))
    return out


# ── label-case ──
LABELLED = {"Char", "Text", "Html", "Integer", "Float", "Monetary", "Boolean", "Date", "Datetime", "Binary", "Image"}


def check_label_case(tree, added):
    out = []
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
                and n.func.value.id == "fields" and n.lineno in added):
            continue
        label = next((k.value for k in n.keywords if k.arg == "string"), None)
        if label is None and n.func.attr in LABELLED and n.args:
            label = n.args[0]
        if isinstance(label, ast.Constant) and isinstance(label.value, str) and re.match(r"[a-z]", label.value) \
                and "_" not in label.value \
                and not re.match(r"[a-z]+[A-Z]|e-mail|iOS|eBay|iPhone", label.value):
            out.append((n.lineno, label.value))
    if not out:
        return []
    # one line for the file: 24 labels said one by one made a 6,000-character message for a style point
    names = ", ".join(repr(v) for _l, v in out[:12]) + (f" and {len(out) - 12} more" if len(out) > 12 else "")
    return [(out[0][0], "WARN", "label-case", f"{len(out)} field label(s) in this file start with a lowercase letter "
             f"({names}): Odoo labels are capitalised ('{out[0][1][:1].upper() + out[0][1][1:]}')")]


# ── validate-ignored ──
def check_validate_ignored(tree, added):
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Attribute) \
                and n.value.func.attr in ("button_validate", "button_mark_done") and n.lineno in added \
                and not re.search(r"skip_backorder|cancel_backorder|picking_ids_not_to_backorder|skip_sms|"
                                  r"skip_immediate|skip_consumption", ast.unparse(n.value.func.value)):
            out.append((n.lineno, "WARN", "validate-ignored", f"{n.value.func.attr}() returns a wizard (backorder, "
                        "immediate transfer, ...) INSTEAD of validating when the quantities differ, and its result is "
                        "dropped here: the transfer silently stays open. Check the result (a dict means it did not "
                        "validate), or set the quantities and pass the context the wizard would (skip_backorder=True, "
                        "picking_ids_not_to_backorder=...)"))
    return out


# ── import-taxes ──
OUTSIDE = re.compile(r"\brequests\.(?:get|post|put|patch|delete|request|Session)\b|urlopen\(|\bhttpx\.|http\.client|"
                     r"\bclient\.(?:get|post|put)\(")
LINE_KEYS = ("order_line", "invoice_line_ids", "line_ids")


def check_import_taxes(tree, added, mod):
    if not any(OUTSIDE.search(t) for t in mod.real.values()):
        return []                                        # no outside data: the default taxes are the user's intent
    out = []
    for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        if not re.search(r"(?i)import|sync|fetch|pull|webhook|order|invoice", fn.name):
            continue
        src = ast.unparse(fn)
        if not re.search(r"order_line|invoice_line_ids|sale\.order\.line|account\.move\.line", src):
            continue
        # dict literals with a price; a dict given its taxes later (var['tax_ids'] = ..., var.update(tax_ids=...)) is set
        named = {}
        for n in ast.walk(fn):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                    and isinstance(n.value, ast.Dict):
                named[id(n.value)] = n.targets[0].id
        for d in [n for n in ast.walk(fn) if isinstance(n, ast.Dict)]:
            keys = {k.value for k in d.keys if isinstance(k, ast.Constant)}
            if "price_unit" not in keys or keys & {"tax_ids", "tax_id", "display_type"} or d.lineno not in added:
                continue
            var = named.get(id(d))
            if var and re.search(rf"\b{re.escape(var)}\[['\"]tax_ids?['\"]\]|\b{re.escape(var)}\.update\([^)]*tax_ids?", src):
                continue
            out.append((d.lineno, "WARN", "import-taxes", "this line gets a price from the other system but no tax_ids: "
                        "Odoo puts the product's default taxes on it, so the total no longer matches the source (a 0%-tax "
                        "shop order of 20.90 was imported at 29.79). Set tax_ids from the source's taxes "
                        "(Command.set([...]), or Command.clear() for none)"))
    return out
