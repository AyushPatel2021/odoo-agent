"""`writers`: every place that SETS a field, and the traps in how it is set (the "why is this value stale /
wrong?" question; `triggers` is the opposite direction).

  odoo-agent writers <model> <field> [--all]     e.g. writers mrp.production date_deadline
    the field definition (compute / default / related), then every assignment `rec.field = ...`,
    `rec.write({'field': ...})`, `create/copy({'field': ...})` and `vals['field'] = ...` in a create/write
    override, in any module, whose record is provably of <model>. Each with the conditions it runs under.
    Flagged first:
      WRITE-ONCE   assigned only while the field is empty (`if not rec.field:`): later changes are ignored
      OVERWRITES   a create/write override sets vals['field'] without looking at it: the caller's value is lost
Example: both mrp lines this prints flagged, mrp_production.py:493 and mrp/models/stock_move.py:262, are easy to
miss when reading alone.
"""
import ast
import os
import re

from . import project
from .cmd_uses import grep
from .cmd_where import _kwargs, chain_models, member_hits, model_names, not_found, own_classes
from .verify import closure
from .scan_py import _is_model_class, _scan_model
from .types import Types

CAP = 25


def _module(ix, file):
    for path, root, name, _s in ix.paths:     # longest path first
        if file.startswith(path):
            return name, project.is_core(root, ix.src)
    return "?", True


def _guards(fn, node):
    """Conditions `node` runs under, innermost first: enclosing if / else, and earlier `if c: continue/return`."""
    parent = {c: p for p in ast.walk(fn) for c in ast.iter_child_nodes(p)}
    out, cur = [], node
    while cur in parent and cur is not fn:
        p = parent[cur]
        if isinstance(p, (ast.If, ast.IfExp)):
            neg = cur in (p.orelse if isinstance(p.orelse, list) else [p.orelse])
            if cur is not p.test:
                out.append((p.test, neg))
        for block in ("body", "orelse"):
            stmts = getattr(p, block, None)
            if isinstance(stmts, list) and cur in stmts:
                for st in stmts[:stmts.index(cur)]:
                    if (isinstance(st, ast.If) and not st.orelse and st.body
                            and isinstance(st.body[-1], (ast.Continue, ast.Return))):
                        out.append((st.test, True))
        cur = p
    return out


def _write_once(field, guards):
    f = re.escape(field)
    for node, neg in guards:
        test = ast.unparse(node)
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            continue                      # `not rec.f or ...`: also runs when it is set
        if not neg and re.search(rf"\bnot\s+[\w.]+\.{f}\b(?!\s*\()|\.{f}\s+(?:is|==)\s+(?:False|None)\b", test):
            return f"{test}, line {node.lineno}"
        if neg and re.fullmatch(rf"[\w.]+\.{f}", test):
            return f"not {test}, line {node.lineno}"
    return None


def _dict_key(d, field):
    return isinstance(d, ast.Dict) and any(isinstance(k, ast.Constant) and k.value == field for k in d.keys)


def _sites(fn, field):
    """(node, receiver expr text | None, how) for every write of `field` inside fn. Receiver None = a vals dict."""
    for node in ast.walk(fn):
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            for t in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                if isinstance(t, ast.Attribute) and t.attr == field:
                    yield node, ast.unparse(t.value), "assign"
                elif (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name)
                      and isinstance(t.slice, ast.Constant) and t.slice.value == field):
                    yield node, None, "vals"
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            meth, recv = node.func.attr, node.func.value
            args = list(node.args) + [k.value for k in node.keywords if k.arg in ("vals", "vals_list", "default")]
            dicts = [e for a in args for e in (a.elts if isinstance(a, (ast.List, ast.Tuple)) else [a])]
            if meth == "setdefault" and isinstance(recv, ast.Name) and node.args and \
                    isinstance(node.args[0], ast.Constant) and node.args[0].value == field:
                yield node, None, "setdefault"
            elif meth == "update" and isinstance(recv, ast.Name) and any(_dict_key(d, field) for d in dicts):
                yield node, None, "vals"
            elif meth in ("write", "create", "copy", "update", "new") and any(_dict_key(d, field) for d in dicts):
                yield node, ast.unparse(recv), meth


def _more_roots(types, fn, roots):
    """Records Types.roots cannot prove: `a = (x.ids_a | x.ids_b)` (a union keeps the model) and loops over them."""
    for _ in range(2):
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                name, value = node.targets[0].id, node.value
            elif isinstance(node, ast.For) and isinstance(node.target, ast.Name):
                name, value = node.target.id, node.iter
            else:
                continue
            while isinstance(value, ast.BinOp) and isinstance(value.op, (ast.BitOr, ast.BitAnd, ast.Sub)):
                value = value.left
            if name not in roots:
                m = types.expr_model(ast.unparse(value), roots)
                if m:
                    roots[name] = m
    return roots


def _vals_dict(node, field, fields, loose=False):
    """A dict literal that is values FOR the model: has the key and every key (3 or more) is one of its fields.
    loose: a _prepare_* / *_vals / *_values method of the model itself, whose dict IS values for it
    (sale.order._prepare_confirmation_values returns 2 keys, and is the main writer of state)."""
    if not _dict_key(node, field):
        return False
    keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
    return len(keys) >= (1 if loose else 3) and len(keys) == len(node.keys) and set(keys) <= fields


def _kind(fn, cls_model, model, comp):
    name = fn.name
    if cls_model == model:
        if name in comp.get("compute", ()):
            return "compute"
        if name in comp.get("inverse", ()):
            return "inverse"
        if name in comp.get("default", ()):
            return "default"
    if any("onchange" in ast.unparse(d) for d in fn.decorator_list):
        return "onchange"
    if name in ("create", "write", "copy") and cls_model == model:
        return f"{name}()"
    return "method"


def writers(ix, model, field):
    """[(flag, note, kind, model, method, file, line, code, guards, module, core)] of every write of model.field."""
    types = Types(ix)
    comp = {}
    for h in member_hits(ix, model, field)[0]:
        for k, v in _kwargs(h["code"] or "").items():
            if k in ("compute", "inverse", "default") and isinstance(v, str):
                comp.setdefault(k, set()).add(v)
    fields = {r[0] for r in ix.q(f"""select distinct m.name from members m join classes c on c.id=m.class_id
                                   join active a using(root, module) where m.kind != 'method'
                                   and c.model in ({','.join('?' * len(chain_models(ix, model)))})""", chain_models(ix, model))}
    f = re.escape(field)
    write_re = re.compile(rf"\.{f}\s*[-+|&]?=(?!=)|['\"]{f}['\"]\s*[:\],]")
    hit_lines = {}
    for file, line, text in grep(ix, [field]):
        if file.endswith(".py") and write_re.search(text):
            hit_lines.setdefault(file, set()).add(line)
    defining = {r[1] for r in own_classes(ix, model) if r[2] == "define"}
    sees = {}                 # a module that does not depend on the model's module cannot write it: skip its files
    out = []
    for file, hits in sorted(hit_lines.items()):
        module, core = _module(ix, file)
        if module not in sees:
            sees[module] = bool(closure(ix, module) & defining) or not defining
        if not sees[module]:
            continue
        try:
            text = open(file, encoding="utf-8", errors="ignore").read()
            tree = ast.parse(text)
        except (OSError, SyntaxError, ValueError):
            continue
        lines = text.split("\n")
        for cls in tree.body:
            if not (isinstance(cls, ast.ClassDef) and _is_model_class(cls)):
                continue
            cls_model = (_scan_model(cls) or {}).get("model")
            if not cls_model:
                continue
            for fn in cls.body:
                if not (isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and any(fn.lineno <= h <= fn.end_lineno for h in hits)):
                    continue
                roots, sites = None, list(_sites(fn, field))
                spans = [(n.lineno, n.end_lineno) for n, _r, _h in sites]
                for node in ast.walk(fn):
                    if (isinstance(node, ast.Dict) and not any(a <= node.lineno <= b for a, b in spans)
                            and _vals_dict(node, field, fields, loose=cls_model == model and bool(
                                re.search(r"^_prepare|_vals$|_values$", fn.name)))):
                        line = next(k.lineno for k in node.keys if isinstance(k, ast.Constant) and k.value == field)
                        out.append(("", f"values whose keys are all {model} fields: whoever calls "
                                    f"{fn.name}() writes them", "vals", cls_model, fn.name, file, line,
                                    lines[line - 1].strip(), _guards(fn, node), module, core))
                if any(isinstance(n, ast.Assign) and any(isinstance(t, ast.Subscript) for t in n.targets)
                       for n, _r, how in sites if how == "vals"):
                    if roots is None:
                        roots = _more_roots(types, fn, types.roots("\n".join(lines[fn.lineno - 1:fn.end_lineno]), cls_model))
                    for node, tm, how, wline in _dict_flows(ix, types, fn, field, roots):
                        if tm == model:
                            out.append(("", f"values built key by key, written onto {model} by {how} (:{wline}): that "
                                        "write runs write() and its side effects", "vals", cls_model, fn.name, file,
                                        node.lineno, lines[node.lineno - 1].strip(), _guards(fn, node), module, core))
                for node, recv, how in sites:
                    if recv is None:          # a vals dict: only create/write overrides of the model itself
                        if cls_model != model or fn.name not in ("create", "write"):
                            continue
                    else:
                        if roots is None:
                            roots = _more_roots(types, fn, types.roots("\n".join(lines[fn.lineno - 1:fn.end_lineno]), cls_model))
                        if types.expr_model(recv, roots) != model:
                            continue
                    guards = _guards(fn, node)
                    kind = _kind(fn, cls_model, model, comp)
                    flag = note = ""
                    once = _write_once(field, guards)
                    if once:
                        flag, note = "WRITE-ONCE", f"assigned only while empty ({once}): later changes of its inputs are ignored"
                    elif how == "setdefault":
                        note = "fills it only when the caller passed none"
                    elif recv is None:
                        value = ([v for a in node.args if isinstance(a, ast.Dict) for v in a.values]
                                 if isinstance(node, ast.Call) else [node.value])
                        seen = [ast.unparse(t) for t, _n in guards] + [ast.unparse(v) for v in value]
                        if not any(re.search(rf"['\"]{f}['\"]", t) for t in seen):
                            flag, note = "OVERWRITES", "sets vals without checking it: a value the caller passed is replaced"
                        else:
                            note = "only when the caller's vals say so"
                    code = lines[node.lineno - 1].strip()
                    out.append((flag, note, kind, cls_model, fn.name, file, node.lineno, code, guards, module, core))
    return out, comp


def run(ix, args):
    show_all = "--all" in args
    args = [a for a in args if a != "--all"]
    if len(args) == 1 and "." in args[0] and not own_classes(ix, args[0]):   # 'model.field', but not a bare model
        args = args[0].rsplit(".", 1)
    if len(args) < 2:
        raise SystemExit(__doc__)
    model, field = args[0], args[1]
    if not own_classes(ix, model):
        not_found("model", model, model_names(ix), ix)
    defs = [h for h in member_hits(ix, model, field)[0] if h["kind"] != "method"]
    if not defs:
        from .cmd_where import cmd_member
        return cmd_member(ix, model, field)
    rows, comp = writers(ix, model, field)
    print(f"# writers of {model}.{field}  (every place that sets it; flagged ones first)")
    for h in defs:
        code = re.sub(r"\s+", " ", (h["code"] or ""))
        print(f"field  [{h['module']}] {ix.rel(h['file'])}:{h['line']}  {code[:160]}")
    if any("related" in (h["code"] or "") for h in defs):     # any definition, not only the last one
        print("  related: it is written through the field it points to")
    rows.sort(key=lambda r: (not r[0], r[10], r[3] != model, r[2] == "vals", r[2] not in ("compute", "create()", "write()"), r[5], r[6]))
    if not rows:
        print("\nno writes found in Python (only the field definition, the UI or imports set it)")
        return
    # a copy() does not carry a copy=False field; the copy goes through
    # create(), so the create writers below decide its value, even over copy(default={...})
    if any(re.search(r"\bcopy\s*=\s*False", h["code"] or "") for h in defs):
        makers = [f"{r[3]}.{r[4]} {ix.rel(r[5])}:{r[6]}" for r in rows if r[2] in ("create()", "vals") and r[4] == "create"]
        print(f"copy:  copy=False: record.copy() does not carry {field}; the copy is made through create()"
              + (f", where {'; '.join(makers[:3])} set{'s' if len(makers) == 1 else ''} it (also over copy(default=...))"
                 if makers else ", so it starts empty unless a default sets it"))
    empty = left_empty(ix, model, field)
    if empty:
        print(f"left empty by ({model} values without {field}, so records made from them have it EMPTY): "
              + "; ".join(f"{m}.{fn} {ix.rel(f)}:{ln}" for m, fn, f, ln in empty[:5]))
    try:                                  # a stored compute that reads this field keeps a stale copy
        deps = dependents(ix, model, field)
    except Exception:  # noqa: BLE001
        deps = []
    deps = [d for d in deps if "WRITE-ONCE" in d]   # a compute that recomputes is no trap (most fields have one)
    if deps:
        print("read by computes: " + "; ".join(deps))
    flagged = sum(1 for r in rows if r[0])
    print(f"\n{len(rows)} writes" + (f", {flagged} flagged:" if flagged else ":"))
    for flag, note, kind, cls_model, meth, file, line, code, guards, module, core in rows[:None if show_all else CAP]:
        tag = "" if core else "  <- project"
        print(f"{flag or '-':<11} {kind:<9} {cls_model}.{meth}  {ix.rel(file)}:{line}  [{module}]{tag}")
        print(f"            {code[:130]}")
        if guards:
            print(f"            when: {' / '.join(f'not ({ast.unparse(t)})' if n else ast.unparse(t) for t, n in guards[:3])[:160]}")
        if note:
            print(f"            -> {note}")
    if len(rows) > CAP and not show_all:
        print(f"... {len(rows) - CAP} more (--all)")


# a field assumed always set can be left out of a values dict (the finished move's values never set rule_id)
def left_empty(ix, model, field, min_keys=6):
    """[(class model, method, file, line)]: dicts of 6+ keys, all fields of model, that do not set field, in
    _prepare* / *_vals / *_values methods of installed modules that mention the model."""
    import subprocess
    fields = {n for (n,) in ix.q("""select distinct m.name from members m join classes c on c.id = m.class_id
                                    join active a using(root, module) where c.model = ? and m.kind != 'method'""", (model,))}
    if field not in fields or len(fields) < min_keys:
        return []
    paths = [p for p, _r, _n, _s in ix.paths]
    try:
        hits = set(subprocess.run(["grep", "-rlE", "--include=*.py", r"def (_prepare\w*|\w*_vals|\w*_values)\(", *paths],
                                  capture_output=True, text=True, timeout=30).stdout.split())
        named = set(subprocess.run(["grep", "-rlF", "--include=*.py", f"{model}", *paths],
                                   capture_output=True, text=True, timeout=30).stdout.split())
    except (OSError, subprocess.TimeoutExpired):
        return []
    hits = sorted(hits & named)
    out = []
    for f in hits:
        if "/tests/" in f:
            continue
        try:
            text = open(f, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            continue
        for cls in (c for c in tree.body if isinstance(c, ast.ClassDef)):
            cmodel = (_scan_model(cls) or {}).get("model") if _is_model_class(cls) else None
            for fn in (x for x in cls.body if isinstance(x, ast.FunctionDef)
                       and re.search(r"^_prepare|_vals$|_values$", x.name)):
                for node in (n for n in ast.walk(fn) if isinstance(n, ast.Dict)):
                    keys = [k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
                    if len(keys) >= min_keys and len(keys) == len(node.keys) and set(keys) <= fields and field not in keys:
                        out.append((cmodel or "?", fn.name, f, node.lineno))
    return out


# ── computes that read a field, and the writers of a compute's inputs ──
def resolve_path(ix, model, path):
    """(model, field) at the end of a depends path like 'line_ids.amount', or (None, None)."""
    segs = path.split(".")
    for seg in segs[:-1]:
        defs = [h for h in member_hits(ix, model, seg)[0] if h["kind"] in ("Many2one", "One2many", "Many2many")]
        m = re.search(r"(?:Many2one|One2many|Many2many)\(\s*(?:comodel_name\s*=\s*)?['\"]([\w.]+)['\"]", defs[0]["code"] or "") \
            if defs else None
        m = m or (re.search(r"comodel_name\s*=\s*['\"]([\w.]+)['\"]", defs[0]["code"] or "") if defs else None)
        if not m:
            return None, None
        model = m.group(1)
    return model, segs[-1]


def dependents(ix, model, field, cap=3):
    """['<model>.<field> (<compute>, file:a-b, depends <path>)[ WRITE-ONCE ...]']: stored computes whose @api.depends
    path ends in model.field, WRITE-ONCE ones first."""
    from .cmd_show import hazards, only_once
    out = []
    rows = ix.q("""select c.model, m.name, c.file, m.start, m.end, m.code from members m join classes c on c.id=m.class_id
                   join active a using(root, module) where m.kind='method' and m.code like '%depends%' and m.code like ?""",
                (f"%{field}%",))
    for cm, meth, file, s, e, code in rows:
        for p in re.findall(r"['\"]([\w.]+)['\"]", code.split(" def ")[0]):
            if p.split(".")[-1] != field or resolve_path(ix, cm, p)[0] != model:
                continue
            stored = sorted({n for n, c in ix.q("""select m.name, m.code from members m join classes c on c.id=m.class_id
                                                  join active a using(root, module) where c.model=? and m.kind!='method'
                                                  and m.code like ?""", (cm, f"%{meth}%"))
                             if re.search(rf"compute\s*=\s*['\"]{meth}['\"]", c) and re.search(r"store\s*=\s*True", c)})
            if not stored:
                break
            try:
                lines = open(file, encoding="utf-8", errors="ignore").read().split("\n")
                fl = hazards(lines, s, e)
                once = any(only_once(lines, s, e, fl, n) for n in fl if any("WRITE-ONCE" in f for f in fl[n]))
            except OSError:
                once = False
            out.append((not once, f"{cm}.{'/'.join(stored)} ({meth}, {ix.rel(file)}:{s}-{e}, depends {p})" + (
                f" WRITE-ONCE: the compute sets it only while empty, so a later write of {model}.{field} does not change it "
                f"(only its other writers do: writers {cm} {'/'.join(stored)})"
                if once else "")))
            break
    out.sort(key=lambda o: o[0])
    return [t for _o, t in out[:cap]]


def input_writers(ix, model, field, skip=(), cap=3):
    """['<model>.<method> (file:line)']: the first `cap` writers of model.field that are not create paths."""
    cache = ix.__dict__.setdefault("_input_writers", {})
    if (model, field) not in cache:
        cache[(model, field)] = writers(ix, model, field)[0]
    out = []
    for r in sorted(cache[(model, field)], key=lambda r: r[3] != model):     # the model's own methods first
        name = f"{r[3]}.{r[4]}"
        if r[2] in ("create()", "vals", "default", "compute") or r[4] in ("create", "copy") or name in skip:
            continue
        same = next((i for i, o in enumerate(out) if o[0] == name), None)
        if same is None:
            out.append((name, [f"{ix.rel(r[5])}:{r[6]}"]))
        else:
            out[same][1].append(f":{r[6]}")
    return [f"{n} ({', '.join(locs[:3])})" for n, locs in out[:cap]]


# ── values built key by key, then written: `vals['f'] = x` then Command.update(id, vals),
#    Command.create(vals), (0, 0, vals), (1, id, vals) or recs.write(vals): a writer the dict-literal scan misses ──
def _dict_flows(ix, types, fn, field, roots):
    """[(assign node, target model, how, line of the write)] for dicts filled with `var['field'] = ...` in fn."""
    keyed = {}
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and isinstance(t.slice, ast.Constant) \
                        and t.slice.value == field:
                    keyed.setdefault(t.value.id, node)
    if not keyed:
        return []
    parent = {c: p for p in ast.walk(fn) for c in ast.iter_child_nodes(p)}
    is_var = lambda n: isinstance(n, ast.Name) and n.id in keyed

    def x2m_target(node):
        """(record expr, x2many field) that the command list containing node is assigned / written to."""
        cur = node
        while cur in parent:
            p = parent[cur]
            if isinstance(p, ast.Assign) and isinstance(p.targets[0], ast.Attribute):
                return ast.unparse(p.targets[0].value), p.targets[0].attr
            if isinstance(p, ast.Dict) and cur in p.values:
                k = p.keys[p.values.index(cur)]
                call = parent.get(p)
                if isinstance(k, ast.Constant) and isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute):
                    return ast.unparse(call.func.value), k.value
            cur = p
        return None, None

    out = []
    for node in ast.walk(fn):
        var, how, recv, x2m = None, None, None, None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if getattr(node.func.value, "id", "") == "Command" and node.func.attr in ("update", "create") \
                    and node.args and is_var(node.args[-1]):
                var, how = node.args[-1].id, f"Command.{node.func.attr}"
                recv, x2m = x2m_target(node)
            elif node.func.attr == "write" and node.args and is_var(node.args[0]):
                var, how, recv = node.args[0].id, "write", ast.unparse(node.func.value)
        elif isinstance(node, ast.Tuple) and len(node.elts) == 3 and is_var(node.elts[2]) \
                and isinstance(node.elts[0], ast.Constant) and node.elts[0].value in (0, 1):
            var, how = node.elts[2].id, f"({node.elts[0].value}, ..., {node.elts[2].id})"
            recv, x2m = x2m_target(node)
        if not var or not recv:
            continue
        m = types.expr_model(recv, roots)
        if m and x2m:
            m = resolve_path(ix, m, f"{x2m}.x")[0]
        if m:
            out.append((keyed[var], m, how, node.lineno))
    return out
