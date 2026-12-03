"""Two logic slips that pass every test with one record and every install, found by agents in Odoo's own code:
  or-precedence  `x or 'a' == 'a'`: == binds tighter than or, so it reads `x or True` (always truthy)
  self-in-loop   `self.field` read inside `for rec in self:`: with 2+ records Odoo raises 'Expected singleton' (or a
                 many2one gives the union of all records), the loop variable was meant
check_loops(lines, added, tree) -> [(line, level, rule, message)] on added lines only."""
import ast
import os
import re
import xml.etree.ElementTree as ET

# attributes of a recordset that are fine on many records (not field reads); _attributes are class attributes
RECORDSET_OK = {"env", "pool", "ids", "_ids", "_name", "_context", "_fields", "_description", "_cr", "_uid", "_table",
                "_order", "_rec_name", "_inherit", "_origin", "id"}


def _or_precedence(tree, added):
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.BoolOp) or not isinstance(n.op, ast.Or):
            continue
        for v in n.values[1:]:
            if isinstance(v, ast.Compare) and len(v.ops) == 1 and isinstance(v.ops[0], (ast.Eq, ast.NotEq)) \
                    and isinstance(v.left, ast.Constant) and isinstance(v.comparators[0], ast.Constant) \
                    and v.lineno in added:
                lit = ast.unparse(v)
                head = ast.unparse(ast.BoolOp(op=ast.Or(), values=n.values[:n.values.index(v)]))
                out.append((v.lineno, "WARN", "or-precedence",
                            f"`{head} or {lit}`: == binds tighter than or, so this reads `{head} or "
                            f"{'True' if (v.left.value == v.comparators[0].value) == isinstance(v.ops[0], ast.Eq) else 'False'}"
                            f"` and the comparison never happens. Write `({head} or {ast.unparse(v.left)}) "
                            f"{'==' if isinstance(v.ops[0], ast.Eq) else '!='} {ast.unparse(v.comparators[0])}`"))
    return out


def _settings_methods(tree):
    """ids of functions that see one record: in res.config.settings and TransientModel classes (one wizard per
    dialog), and @api.onchange methods (checked by hand on all Odoo 20 hits)."""
    out = set()
    for c in ast.walk(tree):
        if not isinstance(c, ast.ClassDef):
            continue
        head = ast.unparse(c)[:2000].split("def ")[0]
        if "res.config.settings" in head or any("TransientModel" in ast.unparse(b) for b in c.bases):
            out |= {id(f) for f in ast.walk(c) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for f in ast.walk(tree):
        if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and \
                any(ast.unparse(d).startswith(("api.onchange", "onchange")) for d in f.decorator_list):
            out.add(id(f))
    return out


_ENV_CALLS = {"sudo", "with_context", "with_company", "with_user", "with_env", "with_prefetch"}


def _ensured_at(fn):
    """line of the first self.ensure_one() in fn (None when there is none)."""
    lines = [c.lineno for c in ast.walk(fn) if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
             and c.func.attr == "ensure_one" and isinstance(c.func.value, ast.Name) and c.func.value.id == "self"]
    return min(lines) if lines else None


_RS_CALLS = {"browse", "filtered", "filtered_domain", "search", "sorted", "exists", "mapped"} | {
    "sudo", "with_context", "with_company", "with_user", "with_env", "with_prefetch"}


def _recordset_expr(e):
    """an expression that is a recordset of one model: self, self.<field>, env['m'], .browse / .filtered / .search /
    .sorted ... of one, a - | & b of two. A method of the model (self._groups()) may return a list of recordsets."""
    if isinstance(e, ast.Name):
        return e.id == "self"
    if isinstance(e, ast.Attribute):
        return not e.attr.startswith("_") and e.attr != "env" and _recordset_expr(e.value)
    if isinstance(e, ast.Subscript):
        return isinstance(e.value, ast.Attribute) and e.value.attr == "env"
    if isinstance(e, ast.Call):
        return isinstance(e.func, ast.Attribute) and e.func.attr in _RS_CALLS and _recordset_expr(e.func.value)
    if isinstance(e, ast.BinOp):
        return isinstance(e.op, (ast.Sub, ast.BitOr, ast.BitAnd)) and _recordset_expr(e.left) and _recordset_expr(e.right)
    return False


def _one_record_loop(loop, assigns=None):
    """`for rec in self` (or self.lines / self.filtered(...)) with rec never reassigned in the body: rec is one record.
    A loop over a list of recordsets (sale_subscription: `for subscription in all_subscriptions`, then
    `subscription = subscription.filtered(...)`) is not."""
    if not isinstance(loop.target, ast.Name):
        return False
    it = loop.iter
    if isinstance(it, ast.Name) and it.id != "self":
        # mrp_production.py: `todo = self.browse(ids)` then `for production in todo: production._create_...()`
        if not _recordset_expr((assigns or {}).get(it.id)):
            return False
        it = ast.Name(id="self")
    while isinstance(it, (ast.Call, ast.Attribute)):
        it = it.func if isinstance(it, ast.Call) else it.value
    if not (isinstance(it, ast.Name) and it.id == "self"):
        return False
    return not any(isinstance(n, ast.Name) and n.id == loop.target.id and isinstance(n.ctx, ast.Store)
                   for b in loop.body for n in ast.walk(b))


def _tree_index(tree):
    """what _caller_single needs from one file: its string constants, the ids of its one-record functions, the line
    of each function's ensure_one, and every `x.m(...)` call with the one-record loop variables around it."""
    from collections import Counter
    fns = [f for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))]
    calls = []                                           # (caller fn, call, loop targets above)
    for f in fns:
        stores = Counter(n.id for n in ast.walk(f) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
        assigns = {a.targets[0].id: a.value for a in ast.walk(f) if isinstance(a, ast.Assign) and len(a.targets) == 1
                   and isinstance(a.targets[0], ast.Name) and stores[a.targets[0].id] == 1}

        def walk(node, targets, f=f, assigns=assigns):
            for ch in ast.iter_child_nodes(node):
                if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    continue
                t = targets
                if isinstance(node, ast.For) and ch is not node.iter and _one_record_loop(node, assigns):
                    t = targets | {node.target.id}
                if isinstance(ch, ast.Call) and isinstance(ch.func, ast.Attribute):
                    calls.append((f, ch, t))
                walk(ch, t)
        walk(f, frozenset())
    return {"fns": fns, "calls": calls, "ensured": {id(f): _ensured_at(f) for f in fns},
            "strings": {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)},
            "single": _settings_methods(tree), "loads": _loads(tree), "words": _loads(tree, True)}


def _caller_single(tree, single, mod=None):
    """names of methods every caller hands one record: `rec._m()` on a for-loop variable, or `self._m()` after
    self.ensure_one() / inside a method already known single (mrp_unbuild.py: action_unbuild does ensure_one, then
    self._generate_consume_moves()). Callers are this file's, plus the module's other files when mod is given. A
    method with no caller (a button, another module) is never single; super() calls are the override chain."""
    own = [f for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))]
    idx = [_tree_index(tree)] + (mod["indexes"] if mod else [])
    single = single | {i for x in idx[1:] for i in x["single"]}
    ensured = {k: v for x in idx for k, v in x["ensured"].items()}
    # the framework calls these on many records: compute= / inverse= / constraint names (a string in the file),
    # @api.* decorated methods (constrains, depends, ondelete); a public method is a button / RPC entry point
    strings = set().union(*(x["strings"] for x in idx))
    names = {f.name for f in own if f.name.startswith("_") and not f.name.startswith("__") and f.name not in strings
             and not any(ast.unparse(d).startswith(("api.", "model_create")) for d in f.decorator_list)}
    buttons = set()
    if mod:
        # with the module's own files at hand, a public method is single when its only entry points are object
        # buttons on one record (form / kanban / list row, never a list <header>) and callers proven single below
        # (repair.py action_create_sale_order: the repair form button only). Any other XML or JS mention (server
        # action code, cron, orm.call) and any override (super(): its callers live in other modules) keep it firing.
        names = {n for n in names if n not in mod["xml_other"] and n not in mod["js"]}
        for f in own:
            if f.name.startswith("_") or f.name in strings or f.name in mod["xml_other"] or f.name in mod["js"] \
                    or f.decorator_list or _calls_super(f):
                continue
            names.add(f.name)
            if f.name in mod["xml_buttons"]:
                buttons.add(f.name)
    calls = {}                                           # method name -> [(caller fn, call, loop targets above)]
    for x in idx:
        for site in x["calls"]:
            if site[1].func.attr in names:
                calls.setdefault(site[1].func.attr, []).append(site)
    out, changed = set(), True
    while changed:
        changed = False
        for name, sites in calls.items():
            if name in out:
                continue
            ok = True
            for f, c, targets in sites:
                r = c.func.value
                while isinstance(r, ast.Call) and isinstance(r.func, ast.Attribute) and r.func.attr in _ENV_CALLS:
                    r = r.func.value
                if isinstance(r, ast.Call) and isinstance(r.func, ast.Name) and r.func.id == "super":
                    continue
                if _one_record_expr(r):
                    continue
                if not isinstance(r, ast.Name):
                    ok = False
                elif r.id == "self":
                    e = ensured[id(f)]
                    ok = id(f) in single or f.name in out or (e is not None and e < c.lineno)
                else:
                    ok = r.id in targets
                if not ok:
                    break
            if ok and (name in buttons or any(not (isinstance(c.func.value, ast.Call) and isinstance(c.func.value.func, ast.Name)
                                                   and c.func.value.func.id == "super") for _f, c, _t in sites)):
                out.add(name)
                changed = True
        for name in buttons - set(calls) - out:          # only reached from one-record buttons
            out.add(name)
            changed = True
    return out


def _calls_super(fn):
    return any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id == "super" for c in ast.walk(fn))


def _one_record_expr(r):
    """`x[:1]`, `x[0]`, `x[-1]`, `env[...].browse(int(v))` / `.browse(5)`: one record whatever x holds."""
    if isinstance(r, ast.Subscript):
        sl = r.slice
        if isinstance(sl, ast.Constant) and sl.value in (0, -1):
            return True
        return isinstance(sl, ast.Slice) and sl.lower is None and sl.step is None and isinstance(sl.upper, ast.Constant) \
            and sl.upper.value == 1
    if isinstance(r, ast.Call) and isinstance(r.func, ast.Attribute) and r.func.attr == "browse" and len(r.args) == 1:
        a = r.args[0]
        return isinstance(a, ast.Constant) and isinstance(a.value, int) or \
            isinstance(a, ast.Call) and isinstance(a.func, ast.Name) and a.func.id == "int"
    return False


def _always_returns(body):
    """the loop body ends in return / raise on every path: it only ever runs for the first record, the method
    treats self as one (pos_session.py action_pos_session_closing_control: both branches return)."""
    last = body[-1] if body else None
    if isinstance(last, (ast.Return, ast.Raise)):
        return True
    return isinstance(last, ast.If) and bool(last.orelse) and _always_returns(last.body) and _always_returns(last.orelse)


def _self_in_loop(tree, added, mod=None):
    out = []
    single = _settings_methods(tree)
    methods = {f.name for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
    single_names = _caller_single(tree, single, mod) | (_form_only_computes(tree, mod) if mod else set())
    trees = [tree] + (mod["trees"] if mod else [])
    scalars, free = _scalar_fields(trees), _record_free_methods(trees)
    relational = _scalar_fields(trees, relational=True)
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or id(fn) in single or fn.name in single_names:
            continue
        ensured = _ensured_at(fn)                        # self.ensure_one() before the loop: self is one record
        for loop in ast.walk(fn):
            if not (isinstance(loop, ast.For) and isinstance(loop.iter, ast.Name) and loop.iter.id == "self"
                    and isinstance(loop.target, ast.Name)):
                continue
            if ensured is not None and ensured < loop.lineno or _always_returns(loop.body):
                continue
            called = {id(c.func) for b in loop.body for c in ast.walk(b) if isinstance(c, ast.Call)}
            # len(self.x) / self.x.mapped(...) read the whole recordset on purpose
            called |= {id(c.args[0]) for b in loop.body for c in ast.walk(b) if isinstance(c, ast.Call)
                       and isinstance(c.func, ast.Name) and c.func.id == "len" and c.args}
            # self.tmpl_id.m(...) with m never reading its records: which records hold it does not matter
            called |= {id(c.func.value) for b in loop.body for c in ast.walk(b) if isinstance(c, ast.Call)
                       and isinstance(c.func, ast.Attribute) and c.func.attr in free}
            # bool(self.m2o) / `not self.m2o` / `if self.m2o:` / `x in self.m2m` / self.m2m.mapped(..): a relational
            # union never raises, and an existence test on it only differs in a batch mixing set and unset records
            # (mass_mailing utm_campaign.py _compute_ab_testing_completed): no crash, no picked wrong record
            called |= _union_tests(loop.body, relational)
            proven = _one_before(fn, loop, scalars)
            seen = set()
            for b in loop.body:
                for a in ast.walk(b):
                    if isinstance(a, ast.Attribute) and isinstance(a.value, ast.Name) and a.value.id == "self" \
                            and isinstance(a.ctx, ast.Load) and id(a) not in called and a.attr not in RECORDSET_OK \
                            and not a.attr.startswith("_") and not a.attr.isupper() and a.lineno in added and (a.lineno, a.attr) not in seen \
                            and a.attr not in methods and a.attr not in proven:
                        # a.attr in methods: a bound method handed on (delivery_shiprocket ShipRocket(carrier, self.log_xml))
                        seen.add((a.lineno, a.attr))
                        var = loop.target.id
                        out.append((a.lineno, "WARN", "self-in-loop",
                                    f"self.{a.attr} inside `for {var} in self:`: with 2+ records Odoo raises 'Expected "
                                    f"singleton' (a many2one gives all of them at once). Read {var}.{a.attr}"))
    return out


def check_loops(lines, added, tree, moddir=None, vfs=None, path=None):
    """moddir (+ vfs, path of this file): the module's own views / JS / other Python files prove which methods only
    ever run on one record; without it only this file's callers count."""
    mod = _module_facts(moddir, vfs or {}, os.path.abspath(path) if path else None) if moddir else None
    return _or_precedence(tree, added) + _self_in_loop(tree, added, mod)


# ── module facts for self-in-loop: who reaches a method, where a field is shown ──
_VIEW_TAGS = {"form", "list", "tree", "kanban", "search", "graph", "pivot", "calendar", "gantt", "map", "cohort",
              "activity", "grid", "hierarchy", "templates", "template", "t", "qweb"}
_WORD = re.compile(r"[A-Za-z_]\w*")
_FACTS = {}


def _module_files(moddir, vfs, ext):
    for root, dirs, files in os.walk(moddir):
        dirs[:] = [d for d in dirs if d not in ("tests", "__pycache__", "node_modules")]
        for f in files:
            if f.endswith(ext):
                p = os.path.join(root, f)
                try:
                    yield p, "\n".join(vfs[p]) if p in vfs else open(p, encoding="utf-8", errors="ignore").read()
                except OSError:
                    continue


def _xml_views(text):
    """[(element, kind)] for every element of the file: kind = the nearest view type around it (form, list, kanban,
    ...; an inherited view takes the type of the view it extends when that view is in the same file set), else ''."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    out = []

    def walk(el, kind):
        tag = el.tag if isinstance(el.tag, str) else ""
        if tag in _VIEW_TAGS and (tag != "t" or not kind):   # a <t> inside a form is still the form
            kind = "qweb" if tag in ("templates", "template", "t") else tag
        out.append((el, kind))
        for ch in el:
            walk(ch, kind)
    for rec in root.iter():
        if rec.tag == "record" and rec.get("model") == "ir.ui.view":
            arch = next((f for f in rec if f.tag == "field" and f.get("name") == "arch"), None)
            inh = next((f.get("ref") for f in rec if f.tag == "field" and f.get("name") == "inherit_id"), None)
            if arch is not None:
                for ch in arch:
                    walk(ch, ("inherit:" + inh) if inh else "")
    seen = {id(e) for e, _k in out}                     # templates, data records, menus: not a view arch
    rest = []
    for el in root.iter():
        if id(el) not in seen:
            rest.append((el, "qweb" if el.tag in ("template", "t") else ""))
    return out + rest


def _inherited_kind(ref, moddir, view_roots):
    """view type of the view an inherited arch extends: its root tag when it is in this module, else what its xml id
    says (Odoo names views *_form / *_tree / *_list / *_kanban: account.view_move_form). Unknown: ''."""
    own = ref.split(".", 1)[1] if ref.split(".")[0] == os.path.basename(moddir) else ref
    if own in view_roots:
        tag = view_roots[own]
        return "qweb" if tag in ("templates", "template", "t") else tag if tag in _VIEW_TAGS else ""
    words = set(re.split(r"[._]", ref.split(".")[-1]))
    kinds = words & (_VIEW_TAGS - {"t", "qweb", "template", "templates"})
    return kinds.pop() if len(kinds) == 1 else ""


def _module_facts(moddir, vfs, path):
    if not vfs and moddir in _FACTS:
        return _without(_FACTS[moddir], path)
    from collections import Counter
    trees = []
    for p, text in _module_files(moddir, vfs, ".py"):
        try:
            trees.append((os.path.abspath(p), ast.parse(text)))
        except SyntaxError:
            continue
    words, btn = Counter(), Counter()
    shown = {}                                           # word -> set of view kinds it is mentioned in
    view_roots = {}                                      # xml id -> root tag of that view's arch
    parsed = []
    for _p, text in _module_files(moddir, vfs, ".xml"):
        words.update(_WORD.findall(text))
        els = _xml_views(text)
        if els is None:                                  # unreadable XML: every word counts as an unknown mention
            btn.clear()
            for w in _WORD.findall(text):
                shown.setdefault(w, set()).add("")
            continue
        parsed.append(els)
        for el, _k in els:
            if el.tag == "record" and el.get("model") == "ir.ui.view" and el.get("id"):
                arch = next((f for f in el if f.tag == "field" and f.get("name") == "arch"), None)
                if arch is not None and len(arch):
                    view_roots[el.get("id")] = arch[0].tag
    parents = {}
    for els in parsed:
        for el, _k in els:
            for ch in el:
                parents[id(ch)] = el
        for el, kind in els:
            if kind.startswith("inherit:"):
                kind = _inherited_kind(kind.split(":", 1)[1], moddir, view_roots)
            if el.tag != "button" and el.get("type") == "object" or el.tag == "button" and el.get("type") in (None, "object"):
                p, q = parents.get(id(el)), None
                header_of_list = False
                while p is not None:                     # a list <header> button runs on every selected row
                    if p.tag == "header":
                        q = parents.get(id(p))
                        header_of_list = q is not None and q.tag in ("list", "tree")
                        break
                    p = parents.get(id(p))
                if el.get("name") and not header_of_list:
                    btn[el.get("name")] += 1
            for v in list(el.attrib.values()) + [el.text or ""]:
                for w in _WORD.findall(v):
                    shown.setdefault(w, set()).add(kind)
    js = set()
    for _p, text in _module_files(moddir, vfs, ".js"):
        js.update(_WORD.findall(text))
    facts = {"files": trees, "xml_buttons": set(btn), "xml_other": {w for w, n in words.items() if n > btn[w]},
             "shown": shown, "js": js}
    if not vfs:
        if len(_FACTS) > 64:
            _FACTS.clear()
        _FACTS[moddir] = facts
    return _without(facts, path)


def _without(facts, path):
    """the module facts seen from one of its files: the other Python files (that file is parsed fresh)."""
    rest = [(p, t) for p, t in facts["files"] if p != path]
    if "index" not in facts:
        facts["index"] = {}
    for p, t in rest:
        if p not in facts["index"]:
            facts["index"][p] = _tree_index(t)
    return dict(facts, trees=[t for _p, t in rest], indexes=[facts["index"][p] for p, _t in rest])


def _loads(tree, strings=False):
    """attribute names read in one file; with strings: the words of its string constants (not docstrings)."""
    if not strings:
        return {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load)}
    docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
    return {w for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs
            for w in _WORD.findall(n.value)}


def _form_only_computes(tree, mod):
    """compute= / inverse= methods whose fields are never stored and only shown in form views of this module: the
    web client reads them for the one record on screen (base ir_actions.py _compute_webhook_sample_payload,
    appointment_type.py _compute_connectors_displayed). A list / kanban / search / report mention, a read of the field
    or a call of the method in the module's Python, or a JS mention keep the method firing."""
    by_method = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Attribute):
            kw = {k.arg: k.value for k in n.value.keywords}
            for role in ("compute", "inverse"):
                m = kw.get(role)
                if isinstance(m, ast.Constant) and isinstance(m.value, str):
                    st = kw.get("store")
                    stored = role == "compute" and not (st is None or isinstance(st, ast.Constant) and not st.value)
                    by_method.setdefault(m.value, []).append((n.targets[0].id, stored))
    if not by_method:
        return set()
    loads = set().union(_loads(tree), *(x["loads"] for x in mod["indexes"]))
    words = set().union(_loads(tree, True), *(x["words"] for x in mod["indexes"]))
    out = set()
    for m, fields in by_method.items():
        if m in mod["js"] or m in mod["xml_other"] or m in loads:     # self._compute_x() called by hand
            continue
        ok = True
        for name, stored in fields:
            kinds = mod["shown"].get(name, set())
            if stored or kinds != {"form"} or name in mod["js"] or name in loads or name in words:
                ok = False
                break
        if ok:
            out.add(m)
    return out


# ── self-in-loop: self.<f> proven one record before the loop, methods that never read their records ──
_RELATIONAL = {"Many2one", "One2many", "Many2many"}
_ENV_ATTRS = {"env", "pool", "_context", "_cr", "_uid", "_name"}


def _scalar_fields(trees, relational=False):
    """field names declared only as non-relational fields (fields.Boolean / Char / ...) in these files: reading one on
    2+ records raises 'Expected singleton', while a many2one / x2many read gives the union. relational: the names
    declared only as many2one / x2many fields instead."""
    kinds = {}
    for t in trees:
        for n in ast.walk(t):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                    and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Attribute) \
                    and isinstance(n.value.func.value, ast.Name) and n.value.func.value.id == "fields":
                kinds.setdefault(n.targets[0].id, set()).add(n.value.func.attr in _RELATIONAL)
    return {k for k, v in kinds.items() if v == {relational}}


def _union_tests(body, relational):
    """ids of the self.<relational field> nodes in body used only as a whole: truth test (bool(), not, if / while /
    ternary test, and / or operand), right side of in / not in, receiver of .mapped()."""
    def rel(e):
        return isinstance(e, ast.Attribute) and isinstance(e.value, ast.Name) and e.value.id == "self" \
            and e.attr in relational
    out = set()
    for b in body:
        for n in ast.walk(b):
            cands = []
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "bool" and len(n.args) == 1:
                cands = n.args
            elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "mapped":
                cands = [n.func.value]
            elif isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
                cands = [n.operand]
            elif isinstance(n, (ast.If, ast.While, ast.IfExp)):
                cands = n.test.values if isinstance(n.test, ast.BoolOp) else [n.test]
            elif isinstance(n, ast.Compare) and all(isinstance(o, (ast.In, ast.NotIn)) for o in n.ops):
                cands = n.comparators
            out |= {id(c) for c in cands if rel(c)}
    return out


def _always_evaluated(node):
    """the sub-expressions of node that always run: not behind and / or, a ternary branch, a lambda or a loop."""
    yield node
    if isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
        return
    kids = [node.values[0]] if isinstance(node, ast.BoolOp) else [node.test] if isinstance(node, ast.IfExp) \
        else list(ast.iter_child_nodes(node))
    for k in kids:
        yield from _always_evaluated(k)


def _one_before(fn, loop, scalars):
    """f such that `self.f.<scalar field>` runs before the loop on every path: that read raises on 2+ records, so
    self.f is one record (or none) from there on (l10n_es_pos pos_order.py _generate_pos_order_invoice:
    `if not self.config_id.is_spanish: return super()...`, then `for order in self: ... self.config_id.x`)."""
    if any(isinstance(n, ast.Name) and n.id == "self" and isinstance(n.ctx, ast.Store) for n in ast.walk(fn)):
        return set()
    out = set()
    for st in fn.body:
        if any(n is loop for n in ast.walk(st)):
            break
        heads = [st.test] if isinstance(st, (ast.If, ast.While)) else [st.iter] if isinstance(st, ast.For) else \
            [] if isinstance(st, (ast.Try, ast.With, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else [st]
        for h in heads:
            for n in _always_evaluated(h):
                if isinstance(n, ast.Attribute) and n.attr in scalars and isinstance(n.value, ast.Attribute) \
                        and isinstance(n.value.value, ast.Name) and n.value.value.id == "self":
                    out.add(n.value.attr)
    return out


def _record_free_methods(trees):
    """method names whose every definition here ignores its records: @api.model, or self only used for self.env /
    calls of other such methods (sale_project product_template.py _get_service_to_general reads a static map)."""
    defs = {}
    for t in trees:
        for c in ast.walk(t):
            if isinstance(c, ast.ClassDef):
                for f in c.body:
                    if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and f.args.args \
                            and f.args.args[0].arg == "self":
                        defs.setdefault(f.name, []).append(f)
    free, changed = set(), True
    while changed:
        changed = False
        for name, fs in defs.items():
            if name not in free and all(_ignores_records(f, free) for f in fs):
                free.add(name)
                changed = True
    return free


def _ignores_records(f, free):
    if any(ast.unparse(d) == "api.model" for d in f.decorator_list):
        return True
    if _calls_super(f):
        return False
    parents = {id(ch): p for p in ast.walk(f) for ch in ast.iter_child_nodes(p)}
    for n in ast.walk(f):
        if isinstance(n, ast.Name) and n.id == "self" and n is not f.args.args[0]:
            p = parents.get(id(n))
            if not (isinstance(p, ast.Attribute) and (p.attr in _ENV_ATTRS or p.attr in free and isinstance(
                    parents.get(id(p)), ast.Call) and parents[id(p)].func is p)):
                return False
    return True
