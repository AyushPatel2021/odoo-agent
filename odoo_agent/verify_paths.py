"""Field paths a module writes in Python (a.b.c on typed records) and SQL constraints that force a field EMPTY in
some records (null-case): split out of verify.py."""
import ast
import re

from . import project
from .cmd_where import member_hits
from .types import Types


def null_constraint(ix, model, field, depth=0):
    """(why, constraint) when a SQL constraint forces model.field EMPTY in some records, also through a related
    field built on such a field (project.sale_order_id = related sale_line_id.order_id, NULL on FSM projects)."""
    from .cmd_where import sql_constraints
    for c in sql_constraints(ix, model, field)[1:]:
        # NOT (a IS NULL AND ...) forbids a combination, it forces nothing empty
        sql = re.sub(r"\bNOT\s*\((?:[^()]|\([^()]*\))*\)", "", c, flags=re.I)
        # CHECK(display_type IS NULL OR (product_id IS NULL ...)): display_type is the switch, only the branch is forced
        switch = re.search(r"CHECK\s*\(\s*\(?\s*(\w+)\s+IS\s+NULL\s+OR\b", sql, re.I)
        if switch and switch.group(1) == field:
            continue
        if re.search(rf"\b{re.escape(field)}\s+IS\s+NULL", sql, re.I):
            return f"{model}.{field}", c
    if depth < 2:
        for h in member_hits(ix, model, field)[0]:
            m = re.search(r"related\s*=\s*['\"](\w+)\.", h.get("code") or "")
            if m and m.group(1) != field:
                hit = null_constraint(ix, model, m.group(1), depth + 1)
                if hit:
                    return f"{model}.{field} (related through {hit[0]})", hit[1]
    return None


def check_paths(ix, lines, added, mod, vfs):
    """related='a.b.c' and @api.depends('a.b') on added lines: each step exists and comes from a module in depends."""
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    from .verify import closure, pending_fields, _only_reached_with
    out, deps, types, extra = [], closure(ix, mod), Types(ix), pending_fields(vfs, ix)
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        vals = {t.id: s.value for s in cls.body if isinstance(s, ast.Assign) for t in s.targets if isinstance(t, ast.Name)}
        names = [v.value for k in ("_name", "_inherit") for v in [vals.get(k)] if isinstance(v, ast.Constant)]
        if not names and isinstance(vals.get("_inherit"), ast.List):
            names = [e.value for e in vals["_inherit"].elts[:1] if isinstance(e, ast.Constant)]
        if not names:
            continue
        paths = []
        for st in cls.body:
            if isinstance(st, ast.Assign) and st.lineno in added and isinstance(st.value, ast.Call):
                paths += [(st.lineno, "related", k.value.value, None) for k in st.value.keywords
                          if k.arg == "related" and isinstance(k.value, ast.Constant) and isinstance(k.value.value, str)]
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for d in st.decorator_list:
                    if d.lineno in added and isinstance(d, ast.Call) and ast.unparse(d.func) == "api.depends":
                        paths += [(d.lineno, "depends", a.value, st.name) for a in d.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
        transient = any("TransientModel" in ast.unparse(b) for b in cls.bases)
        abstract = any("AbstractModel" in ast.unparse(b) for b in cls.bases)
        for line, what, path, fname in paths:
            cur = names[0]
            for i, seg in enumerate(path.split(".")):
                # the ORM never resolves a wizard's @depends past its first hop into a regular model
                # ponytail: also skips wizard -> wizard hops (rare); read the comodel's base class if that matters
                if not cur or (transient and what == "depends" and i):
                    break
                if seg in extra.get(cur, ()):
                    cur = None                                   # added by this change: comodel unknown, stop
                    continue
                defs = {h["module"] for h in member_hits(ix, cur, seg)[0] if h["kind"] != "method"}
                if not defs and seg.startswith("x_") and not getattr(ix, "db", None):
                    break                                        # a Studio field lives in the database: not checkable here
                if not defs and abstract and what == "depends":
                    break       # the registry never resolves an AbstractModel's depends (odoo20 orm/registry.py:731,
                    # 18 modules/registry.py:506): a mixin depends on fields its concrete models add (odoo18 stock_replenish_mixin.py:17)
                if not defs:
                    out.append((line, "ERROR", what, f"{what} path {path!r}: {cur} has no field {seg!r}"))
                    break
                # every use of the compute sits in a module that has that one (l10n_be_hr_payroll's
                # _compute_wage_with_holidays: only its own fields name it): it never runs without the field's module
                if not defs & deps and not (fname and _only_reached_with(ix, fname, frozenset(defs))):
                    out.append((line, "WARN", "depends", f"{what} path {path!r}: {cur}.{seg} comes from "
                                                         f"{', '.join(sorted(defs))}, which {mod} does not depend on: add it to 'depends' in __manifest__.py"))
                cur = types.comodel(cur, seg)
    return out


GUARD = re.compile(r"""['"](\w+)['"]\s+in\s+[\w.]*_fields\b|hasattr\([^,()]+,\s*['"](\w+)['"]""")
