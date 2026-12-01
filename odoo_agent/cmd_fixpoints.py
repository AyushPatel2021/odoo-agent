"""`fixpoints`: WHERE Odoo's own developers would fix a wrong value, before the diff is written.

  odoo-agent fixpoints <model.method | model method | file:line>
    for the method that PRODUCES the wrong value:
      chain      every definition in run order; overrides that call super() only under a condition
      hooks      the self._x() it calls and which modules override each: Odoo's usual fix places
      callers    other paths that reach it: a fix here covers all of them
      lists      loops over a list a method returns: one rule should cover the whole list
      core path  core methods that set the same fields, and the context flags core passes when calling them
    then a 5-line checklist.
A fix can be correct yet sit on the reported caller, one item or a new field, where Odoo would fix the producing
method, its hook, the whole list, or reuse core's path with its context flags.
"""
import ast
import collections
import re
import textwrap

from . import project
from .cmd_show import file_path
from .cmd_trace import ORM_NOISE, body, calls_of, entry_points, interesting
from .cmd_uses import grep
from .cmd_where import member_hits, model_names
from .cmd_writers import _more_roots, _sites
from .index import FRAMEWORK
from .types import Types

LIST_NOISE = {"items", "values", "keys", "mapped", "filtered", "sorted", "range", "enumerate", "zip", "split",
              "get", "search", "browse", "exists", "with_context", "sudo", "ids"}


def _fn(h):
    """The ast FunctionDef of one definition, or None."""
    try:
        tree = ast.parse(textwrap.dedent("\n".join(body(h["file"], h["start"], h["end"]))))
    except SyntaxError:
        return None
    return next((n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))), None)


def super_note(fn, meth):
    """'' (always calls super), 'no super()' or 'super() only when <cond>'."""
    if fn is None:
        return ""
    parent = {c: p for p in ast.walk(fn) for c in ast.iter_child_nodes(p)}
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == meth and isinstance(n.func.value, ast.Call)
             and isinstance(n.func.value.func, ast.Name) and n.func.value.func.id == "super"]
    if not calls:
        return "no super(): replaces the code below it"
    cur = calls[0]
    while cur in parent and parent[cur] is not fn:
        p = parent[cur]
        if isinstance(p, (ast.If, ast.IfExp)) and cur is not p.test:
            return f"super() only when {'not ' if cur in (p.orelse if isinstance(p.orelse, list) else [p.orelse]) else ''}" \
                   f"{ast.unparse(p.test)[:70]}"
        cur = p
    stmts = fn.body
    top = cur if cur in stmts else None
    for st in stmts[:stmts.index(top)] if top else []:
        if isinstance(st, ast.If) and any(isinstance(s, ast.Return) for s in st.body):
            return f"returns early when {ast.unparse(st.test)[:70]}, line {fn.lineno + st.lineno - 1}"
    return ""


def resolve(ix, args):
    """(model, method) from 'model.method', 'model method' or 'file:line'."""
    if len(args) == 2:
        return args[0], args[1]
    target = args[0]
    m = re.match(r"^(.+?\.py):(\d+)$", target)
    if m and file_path(ix, m.group(1)):
        rows = ix.q("""select c.model, m.name, m.end - m.start from members m join classes c on c.id=m.class_id
                       where c.file=? and m.kind='method' and m.start<=? and m.end>=? order by 3""",
                    (file_path(ix, m.group(1)), int(m.group(2)), int(m.group(2))))
        return (rows[0][0], rows[0][1]) if rows else (None, None)
    parts, models = target.split("."), model_names(ix)
    for i in range(len(parts) - 1, 0, -1):
        if ".".join(parts[:i]) in models:
            return ".".join(parts[:i]), ".".join(parts[i:])
    return None, None


def _mod(ix, h):
    core = h["module"] == FRAMEWORK or project.is_core(h["root"], ix.src)
    return h["module"] + ("" if core else " (project)")


def flags_for(ix, meths, cap=3):
    """{method: [(context keys, file:line)]}: how core calls it with `with_context(...).method(`."""
    out = collections.defaultdict(list)
    for file, line, text in grep(ix, list(meths)):
        for mm in re.finditer(r"with_context\(([^()]*(?:\([^()]*\)[^()]*)*)\)\s*\.(\w+)\(", text):
            if mm.group(2) in meths and len(out[mm.group(2)]) < cap:
                keys = re.findall(r"(\w+)\s*=", mm.group(1)) + re.findall(r"['\"](\w+)['\"]\s*:", mm.group(1))
                if keys:
                    out[mm.group(2)].append((", ".join(dict.fromkeys(keys)), f"{ix.rel(file)}:{line}"))
    return out


def fields_set(ix, hits):
    """Field names the definitions assign or write."""
    names = set()
    for h in hits:
        fn = _fn(h)
        for node in ast.walk(fn) if fn else ():
            if isinstance(node, ast.Assign):
                names |= {t.attr for t in node.targets if isinstance(t, ast.Attribute)}
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in ("write", "create", "update") and node.args:
                d = node.args[0]
                names |= {k.value for k in getattr(d, "keys", []) if isinstance(k, ast.Constant)}
    return {n for n in names if not n.startswith("_")}


def core_path(ix, model, meth, fields):
    """[(model.method, file:line, shared fields)]: other methods that set 2+ of the same fields (1 if only 1 is set)
    ON THIS MODEL: a grep finds the candidates, then each write is resolved to its model (the recordset written, or
    the class for a vals dict), so res.company.write setting its own `state` is no core path of another model."""
    if not fields:
        return []
    need = min(2, len(fields))
    per = collections.defaultdict(set)
    for file, line, text in grep(ix, sorted(fields)):
        for f in fields:
            if re.search(rf"\.{f}\s*=[^=]|['\"]{f}['\"]\s*:", text):
                per[(file, line)].add(f)
    by_unit = collections.defaultdict(set)
    files = collections.defaultdict(list)
    for (file, line), fs in per.items():
        files[file].append((line, fs))
    for file, items in files.items():
        units = ix.q("""select c.model, m.name, m.start, m.end from members m join classes c on c.id=m.class_id
                        where c.file=? and m.kind='method'""", (file,))
        for line, fs in items:
            for mo, name, s, e in units:
                if s <= line <= e and (mo, name) != (model, meth):
                    by_unit[(mo, name, file, s, e)] |= fs
    types, rows = Types(ix), []
    for (mo, name, file, s, e), fs in by_unit.items():
        if len(fs) >= need:
            fs = _writes_on(ix, types, model, mo, file, s, e, fs)
            if len(fs) >= need:
                rows.append((f"{mo}.{name}", f"{ix.rel(file)}:{s}", fs))
    return sorted(rows, key=lambda r: (-len(r[2]), r[0] != f"{model}.{r[0].rsplit('.', 1)[-1]}", r[1]))


def _writes_on(ix, types, model, cls_model, file, s, e, fields):
    """The fields of `fields` this method really sets on `model`: rec.f = / rec.write({...}) where rec is a `model`
    recordset, or a vals dict inside a method of `model` itself."""
    lines = body(file, s, e)
    try:
        fn = next(n for n in ast.walk(ast.parse(textwrap.dedent("\n".join(lines))))
                  if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))
    except (SyntaxError, StopIteration):
        return set()
    roots, out = None, set()
    for f in fields:
        for _node, recv, _how in _sites(fn, f):
            if recv is None:
                hit = cls_model == model
            else:
                roots = roots if roots is not None else _more_roots(types, fn, types.roots("\n".join(lines), cls_model))
                hit = types.expr_model(recv, roots) == model
            if hit:
                out.add(f)
                break
    return out


def run(ix, args):
    if not args:
        raise SystemExit("usage: odoo-agent fixpoints <model.method | model method | file:line>")
    model, meth = resolve(ix, args)
    hits = interesting(ix, model, meth) if model else None
    if not hits:
        print(f"fixpoints: no method found for {' '.join(args)}; give model.method or file:line inside a method")
        return
    types = Types(ix)
    print(f"# fixpoints {model}.{meth}: where the wrong value is produced")
    print("\nchain (runs outermost first, each super() goes down):")
    calls, fns = collections.OrderedDict(), []
    for n, h in enumerate(reversed(hits), 1):
        fn = _fn(h)
        fns.append((h, fn))
        note = super_note(fn, meth) if n < len(hits) else ""
        print(f"  {n:>2}. {_mod(ix, h):<26} {ix.rel(h['file'])}:{h['start']}" + (f"   ! {note}" if note else ""))
        for t, m, line in calls_of(ix, types, model, h):
            if t == model and m != meth and m.startswith("_"):
                calls.setdefault(m, line)
        # a receiver the types cannot prove (`oldest._merge_x(rfqs)`): a private method of this model by name
        for m in re.findall(r"\.(_[a-z]\w*)\(", "\n".join(body(h["file"], h["start"] + 1, h["end"]))):
            if m != meth and m not in calls and m not in ORM_NOISE:
                calls[m] = 0
    hooks = []
    for m in calls:
        defs = interesting(ix, model, m) or []
        if defs:
            hooks.append((m, defs))
    hooks.sort(key=lambda x: -len(x[1]))
    print("\nhooks it calls (where Odoo usually fixes: override the hook in the module that brings the data):")
    for m, defs in hooks[:8]:
        print(f"  {m:<38} defined {_mod(ix, defs[0])} {ix.rel(defs[0]['file'])}:{defs[0]['start']}"
              + ("" if len(defs) > 1 else "; no override yet"))
        if len(defs) > 1:
            print(("      overridden in " + ", ".join(f"{_mod(ix, d)} {ix.rel(d['file'])}:{d['start']}" for d in defs[1:5])
                   + (f" (+{len(defs) - 5})" if len(defs) > 5 else ""))[:300])
    if not hooks:
        print("  none: if the rule depends on another module's data, add a small hook here and override it there")
    eps = entry_points(ix, model, meth)
    callers = eps.get("python callers", [])
    print(f"\ncallers ({len(callers)} python, {len(eps.get('buttons', []))} buttons, {len(eps.get('crons', []))} crons):"
          " a fix in the producing method covers all of them")
    for c in callers[:6]:
        print(f"  {c}"[:200])
    loops = []
    for h, fn in fns:
        for node in ast.walk(fn) if fn else ():
            if isinstance(node, (ast.For, ast.comprehension)):
                it = node.iter
                inner = [c for c in ast.walk(it) if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                         and c.func.attr not in LIST_NOISE]
                if inner:
                    line = h["start"] + getattr(node, "lineno", getattr(it, "lineno", 1)) - 1
                    loops.append(f"  {ix.rel(h['file'])}:{line}  for {ast.unparse(node.target)} in {ast.unparse(it)}"[:200])
    if loops:
        print("\nlists from a method (fix the rule for every item, or in the method that builds the list):")
        print("\n".join(loops[:5]))
    fields = fields_set(ix, hits)
    rows = core_path(ix, model, meth, fields)[:4]
    if rows:
        print(f"\ncore path (other methods that set the same fields {', '.join(sorted(fields))[:80]}): reuse, do not re-write")
        for name, where, fs in rows:
            print(f"  {name:<44} {where}  sets {', '.join(sorted(fs))}"[:200])
    want = {meth} | {m for m, _d in hooks[:8]} | {r[0].rsplit(".", 1)[-1] for r in rows}
    flags = flags_for(ix, want - ORM_NOISE)
    if flags:
        print("\ncontext flags core passes when calling these (pass the same when you call them):")
        for m, uses in list(flags.items())[:5]:
            print((f"  {m}: " + "; ".join(f"{k} ({w})" for k, w in uses[:2]))[:220])
    print("\nchecklist before the diff:\n"
          "  1. fix in the producing method above or in one of its hooks, not in the one caller on the reported path\n"
          "  2. no hook fits: add a small one in the lowest module and override it in the module that brings the data\n"
          "  3. apply the rule to the whole list the method loops over, not to one item\n"
          "  4. reuse the core path above for the same kind of event, with the context flags core passes\n"
          "  5. no new stored field, no renamed method or changed signature in a released version")
