"""`show`: print exactly one unit of code by NAME (method, field, view record, template, JS symbol,
framework function, or the unit around file:line). Numbered like `cat -n`, ready for an Edit."""
import difflib
import os
import re
import sys

from . import project
from .cmd_outline import units_in_file
from .cmd_where import member_hits, model_names, own_classes
from .index import FRAMEWORK

CAP = 200   # lines per unit unless --full


class Opts:
    full = False
    all = False
    module = None
    resolved = False      # a view / template: its final arch after every inheritance
    xpath = None          # a view / template: test this inherit xpath on its final arch


def print_unit(ix, file, start, end, label, opts, code=None, window=None, model=None):
    if not file:                                   # database-only (Studio) member: show its definition
        print(f"\n── {label}  (database: no source file) ──\n        {code or ''}")
        return
    ix.check_fresh(file)
    try:
        lines = open(file, encoding="utf-8", errors="ignore").read().split("\n")
    except OSError as e:
        print(f"(cannot read {file}: {e})")
        return
    end = min(end, len(lines))
    flags = hazards(lines, start, end) if file.endswith(".py") else {}
    if model is None and label.startswith("method ") and "." in label.split()[1]:
        model = label.split()[1].rsplit(".", 1)[0]
    if model and file.endswith(".py"):
        for n, f in overridden_calls(ix, model, file, lines, start, end).items():
            flags.setdefault(n, []).append(f)
        try:
            for n, f in set_writers(ix, model, lines, start, end).items():
                flags.setdefault(n, []).append(f)
        except Exception:  # noqa: BLE001  (a flag must never break show)
            pass
        for extra in (default_flags, write_once_inputs, branch_drops):
            try:
                for n, fs in extra(ix, model, lines, start, end, flags).items():
                    flags.setdefault(n, []).extend(fs)
            except Exception:  # noqa: BLE001
                pass
    if window and not opts.full:                  # a long unit asked at file:N shows N (a cut would hide it)
        lo, hi = whole_statements(lines, start, end, max(start, window[0]), min(end, window[1]))
        print(f"\n── {label}  {ix.rel(file)}:{lo}-{hi} ── (the whole unit is {start}-{end}: add --full)")
        start, stop = lo, hi
    else:
        print(f"\n── {label}  {ix.rel(file)}:{start}-{end} ──")
        stop = end if opts.full or end - start < CAP else whole_statements(lines, start, end, start, start + CAP - 1)[1]
    for n in range(start, stop + 1):
        print(f"{n:>6}  {lines[n - 1]}")
        for f in flags.get(n, []):
            print(f"        ! {f}")
    if stop < end:
        print(f"   ... {end - stop} more lines (add --full)")


def is_project(ix, root, module):
    return module != FRAMEWORK and not project.is_core(root, ix.src)


def show_member(ix, model, member, opts):
    hits, _models = member_hits(ix, model, member)
    if not hits:
        from .cmd_where import print_class_attr
        return print_class_attr(ix, model, member)
    kinds = {h["kind"] for h in hits}
    what = "method" if kinds == {"method"} else "field " + "/".join(sorted(kinds - {"method"}))
    print(f"# {model}.{member}  ({what}: {len(hits)} definition(s), base first; super() goes up this list)")
    for i, h in enumerate(hits, 1):
        via = f"  (via {h['model']})" if h["model"] != model else ""
        tag = "  <- project" if is_project(ix, h["root"], h["module"]) else ""
        print(f"  {i:>2}. {h['module']:<30} {ix.rel(h['file'])}:{h['start']}-{h['end']}{via}{tag}")
    # bodies: the base, what each project override's super() lands on, the project overrides, or --module/--all
    pick = set()
    # 3 or fewer -> every body (the middle of a 3-definition chain must not be hidden)
    small = len(hits) <= 3 and not opts.module
    for i, h in enumerate(hits):
        if opts.all or small or i == 0 or (opts.module and h["module"] == opts.module):
            pick.add(i)
        elif not opts.module and is_project(ix, h["root"], h["module"]):
            pick.update({i, i - 1})
    if len(hits) >= 2 and kinds == {"method"}:
        for ln in composed_meaning(ix, model, member, hits):
            print(ln)
    if not opts.all and not opts.module and len(pick) == 1 and len(hits) > 1:
        pick.add(len(hits) - 1)            # no project override: show base + the last (outermost) one
    for i in sorted(pick):
        h = hits[i]
        role = "base" if i == 0 else ("outermost" if i == len(hits) - 1 else f"#{i + 1}")
        print_unit(ix, h["file"], h["start"], h["end"], f"{i + 1}. {h['module']} ({role})", opts, h["code"], model=model)
    if len(pick) < len(hits):
        print(f"\n(showing {len(pick)} of {len(hits)} bodies: --all for every one, --module <name> for one)")
    if kinds == {"method"}:
        print_context(ix, model, member, hits)
    return True


def print_context(ix, model, member, hits):
    """One step around the method: who calls it, what it calls, and which of those the PROJECT overrides.
    An exact answer makes a model stop exploring; the cause is often one call away."""
    from .cmd_trace import calls_of, entry_points, interesting, is_project as proj_def
    from .types import Types
    eps = {}
    # callers need a text search over every module: only for names that are rare enough to be fast
    n_files = ix.q("select count(distinct file) from members m join classes c on c.id = m.class_id where m.name = ?", (member,))[0][0]
    if n_files <= 6:
        try:
            eps = entry_points(ix, model, member)
        except Exception:  # noqa: BLE001  (context is a bonus: never fail the answer)
            eps = {}
    callers = [f"{k[:-1] if k.endswith('s') else k}: {e}" for k in ("buttons", "crons", "server actions", "python callers", "js")
               for e in eps.get(k, [])]
    types, outs, seen = Types(ix), [], set()
    for h in hits:
        for target, meth, _line in calls_of(ix, types, model, h):
            if target == "super" or (target, meth) in seen:
                continue
            seen.add((target, meth))
            th = interesting(ix, target, meth)
            if th:
                own = sorted({x["module"] for x in th if proj_def(ix, x)})
                outs.append(f"{target if target != model else ''}{'.' if target != model else ''}{meth}"
                            + (f"  <- PROJECT overrides it: {', '.join(own)}" if own else ""))
    if not callers and not outs:
        return
    print("\n## context: one call around it (the cause is often here)")
    if callers:
        print("called from: " + "; ".join(callers[:6])[:600] + (f"  (+{len(callers) - 6} more: odoo-agent trace {model}.{member})" if len(callers) > 6 else ""))
    if outs:
        outs.sort(key=lambda o: "PROJECT" not in o)          # project overrides first
        print("it calls: " + "; ".join(outs[:10])[:700])


def show_record(ix, xid, opts):
    if (opts.resolved or opts.xpath) and show_resolved(ix, xid, opts):
        return True
    rows = ix.q("""select r.module, r.tag, r.file, r.line, r.end, r.inherit from records r
                   join active a using(root, module) where r.xid=?""", (xid,))
    if not rows:
        return False
    for mod, tag, file, line, end, inherit in rows:
        print_unit(ix, file, line, end, f"{tag} {xid} [{mod}]" + (f" inherits {inherit}" if inherit else ""), opts)
    kids = ix.q("""select r.xid, r.file, r.line from records r join active a using(root, module)
                   where r.inherit=? order by a.depth, r.xid""", (xid,))
    if kids:
        print(f"\ninherited by {len(kids)}:")
        for k, file, line in kids:
            print(f"  {k:<58} {ix.rel(file)}:{line}")
    return True


def show_named(ix, target, opts):
    """Framework/helper Python (BaseModel.write, float_compare, Many2one) and JS symbols."""
    py = ix.q("""select d.module, d.kind, d.file, d.start, d.end, d.root from pydefs d join active a using(root, module)
                 where d.qual=? order by d.module=?, a.depth""", (target, FRAMEWORK))
    if not py and "." not in target:   # bare name: functions and classes only (method names are too ambiguous)
        py = ix.q("""select d.module, d.kind, d.file, d.start, d.end, d.root from pydefs d join active a using(root, module)
                     where d.name=? and d.kind in ('function', 'class') order by a.depth""", (target,))
    js = ix.q("""select j.module, j.kind, j.file, j.line, j.end, j.extra from js j join active a using(root, module)
                 where j.name=? order by a.depth""", (target,))
    units = [(f"{k} {target} [{m}]", f, s, e) for m, k, f, s, e, _r in py]
    units += [(f"{k} {target} [{m}]" + (f" {x}" if x else ""), f, s, e) for m, k, f, s, e, x in js
              if k != "patch"]
    if not units:
        return False
    # every patch() of a component (patch(ListRenderer.prototype, ...)), in module load order: what really runs
    patches = ix.q("""select j.module, j.file, j.line, j.end from js j join active a using(root, module)
                      where j.kind = 'patch' and (j.name = ? or j.name like ?) order by a.depth, j.file""",
                   (target, target + ".%")) if any(k != "patch" for _m, k, *_r in js) else []
    if patches:
        print(f"# {target} is patched by {len(patches)} (load order; read one: odoo-agent show <file>:<line>)")
        for m, f, s, e in patches[:25]:
            print(f"  {m:<28} {ix.rel(f)}:{s}-{e}")
        if len(patches) > 25:
            print(f"  ... {len(patches) - 25} more")
    # the registry entries that put a component on screen (views:list, fields:char, systray:x): where to swap it
    if any(k in ("component", "class") for _m, k, *_r in js):
        from .cmd_pick import registry_entries
        regs = registry_entries(ix, {target}).get(target, [])
        if regs:
            print(f"# {target} is registered as " + ", ".join(f"{n} ({ix.rel(f)}:{ln})" for n, f, ln in regs[:6])
                  + (f" ... {len(regs) - 6} more" if len(regs) > 6 else ""))
    if len(units) > 1:
        print(f"# {target}: {len(units)} definitions")
        for label, f, s, e in units:
            print(f"  {label:<60} {ix.rel(f)}:{s}-{e}")
    for label, f, s, e in (units if opts.all or len(units) <= 3 else units[:3]):
        print_unit(ix, f, s, e, label, opts)
    if len(units) > 3 and not opts.all:
        print(f"\n(showing 3 of {len(units)}: --all for every one)")
    return True


def show_at(ix, path, line, opts):
    units = [u for u in units_in_file(path) if u["start"] <= line <= u["end"]]
    if not units:                       # a csv, a manifest, a line between units: the lines around it
        print_unit(ix, path, max(1, line - 15), line + 25, f"lines around {line}", opts)
        return True
    u = min(units, key=lambda u: u["end"] - u["start"])
    # a unit longer than fits in one tool answer is shown around the line
    window = (line - 15, line + 15) if u["end"] - u["start"] > 40 else None
    print_unit(ix, path, u["start"], u["end"], f"{u['kind']} {u['name']}", opts, window=window)
    return True


def show_model(ix, model, opts):
    rows = own_classes(ix, model)
    if not rows:
        return False
    print(f"# {model}: {len(rows)} class(es). A model is too big to print: use `where {model} --fields`, "
          f"`outline <file>`, or `show {model}.<member>`.")
    orders = []
    for _id, mod, kind, _p, file, line, end, _d in rows:
        print(f"  {kind:<7} {mod:<30} {ix.rel(file)}:{line}-{end}")
        try:                            # the class header too (an _order without an id tiebreak can be the bug)
            body = "".join(open(file, encoding="utf-8", errors="ignore").readlines()[line - 1:end])
        except OSError:
            body = ""
        m = re.search(r"^\s+_order\s*=\s*['\"]([^'\"]+)['\"]", body, re.M)
        if m:
            orders.append((mod, m.group(1)))
    if orders:
        mod, order = orders[-1]
        tie = "" if re.search(r"\bid\b", order) else "  (no id at the end: equal values come back in any order)"
        print(f"  _order: '{order}' ({mod}" + (f"; also set by {', '.join(m for m, _o in orders[:-1])}" if len(orders) > 1 else "")
              + f"){tie}")
    return True


def missing_path(ix, target):
    """For a file path that does not exist: the nearest existing folder (in the checkout or an addons root) and the
    files in it, closest names first. 'web/static/src/core/bus/bus_service.js' was read as a member 'js' and answered
    with AssetsBundle.js; on 20 the file is bus/static/src/services/bus_plugin.js."""
    for base in [ix.src or ""] + list(getattr(ix, "roots", []) or []):
        d = os.path.dirname(os.path.join(base, target))
        while len(d) > len(base) + 1 and not os.path.isdir(d):
            d = os.path.dirname(d)
        if len(d) > len(base) + 1 and os.path.isdir(d):
            names = sorted(f for f in os.listdir(d) if not f.startswith("."))
            near = difflib.get_close_matches(os.path.basename(target), names, n=len(names), cutoff=0.3)
            names = near + [n for n in names if n not in near]
            return (f"NOT FOUND: no file {target}. Nearest folder that exists: {ix.rel(d)}/ holds "
                    + ", ".join(names[:12]) + (f" (+{len(names) - 12})" if len(names) > 12 else ""))
    return f"NOT FOUND: no file {target} under the checkout or an addons root"


def not_found(ix, target):
    if "/" in target and re.search(r"\.(?:js|xml|py|scss|css|csv)$", target):
        print(missing_path(ix, target))             # a file path: never a model member named 'js'
        sys.exit(1)
    hint = ix.hidden_hint(target)
    parts = target.split(".")
    for i in range(len(parts) - 1, 0, -1):          # model.member form
        hint = hint or ix.hidden_hint(".".join(parts[:i]), ".".join(parts[i:]))
    if hint:
        print(hint)
        sys.exit(1)
    pool = set(model_names(ix)) | {r[0] for r in ix.q("select xid from records")} \
        | {r[0] for r in ix.q("select qual from pydefs where kind in ('function','class') or module=?", (FRAMEWORK,))} \
        | {r[0] for r in ix.q("select name from js")}
    near = difflib.get_close_matches(target, pool, n=6, cutoff=0.6)
    # '_document_check_access' asked on portal.mixin is a method of the portal CONTROLLER; a bare NOT FOUND reads
    # as 'not in this version' and the caller skips it. Name where the method really is
    member = target.split(".")[-1].split(":")[-1]
    where = ix.q("select qual, file from pydefs where name=? and kind in ('function', 'method') limit 4", (member,)) \
        if member and member != target else []
    if where:
        print(f"NOT FOUND as {target!r}, but {member!r} exists here: " + "; ".join(
            f"{q} ({ix.rel(f)})" for q, f in where) + ". It is not on the model you asked: look it up there.")
        sys.exit(1)
    print(f"NOT FOUND: {target!r} is not a model member, xml id, template, function, class or JS symbol here. "
          "Do not invent it.")
    if near:
        print("closest real names: " + ", ".join(near))
    sys.exit(1)


def run(ix, args, opts):
    if not args:
        raise SystemExit("usage: odoo-agent show <model.member | model member | xml_id | name | file:line> [--all] [--full] [--module m]")
    if len(args) == 2:
        if show_member(ix, args[0], args[1], opts):
            return
        from .cmd_where import cmd_member
        return cmd_member(ix, args[0], args[1])        # prints NOT FOUND with the closest names
    target = args[0]
    m = re.match(r"^(.+?):(\d+)$", target)
    if m and file_path(ix, m.group(1)):
        return show_at(ix, file_path(ix, m.group(1)), int(m.group(2)), opts)
    # 'repair/models/repair.py:40-80' and 'x/models/y.py:_method' are answered, not NOT FOUND
    m = re.match(r"^(.+?):(\d+)-(\d+)$", target)
    if m and file_path(ix, m.group(1)):
        a_, b_ = int(m.group(2)), int(m.group(3))
        return print_unit(ix, file_path(ix, m.group(1)), min(a_, b_), max(a_, b_), os.path.basename(m.group(1)), opts)
    m = re.match(r"^(.+?\.(?:py|js)):(\w+)$", target)
    if m and file_path(ix, m.group(1)):
        fp = file_path(ix, m.group(1))
        hit = next((i for i, ln in enumerate(open(fp, encoding="utf-8", errors="ignore"), 1)
                    if re.match(rf"\s*(?:async\s+)?(?:def|class|function)\s+{re.escape(m.group(2))}\b|\s*{re.escape(m.group(2))}\s*\(", ln)), None)
        if hit:
            return show_at(ix, fp, hit, opts)
    path = file_path(ix, target)
    if path:                            # a small file whole, a big one as its outline
        n = sum(1 for _ in open(path, encoding="utf-8", errors="ignore"))
        if n <= CAP or opts.full:
            return print_unit(ix, path, 1, n, os.path.basename(path), opts)
        from .cmd_outline import outline_file
        print(f"{ix.rel(path)} has {n} lines; its outline (then `show {target}:<line>`):")
        return outline_file(path, ix.src)
    if show_record(ix, target, opts):
        return
    parts = target.split(".")
    models = model_names(ix)
    # module.model_x_y: the ir.model record Odoo makes for every model (no data file holds it): answered NOT FOUND
    auto = re.fullmatch(r"(\w+)\.model_(\w+)", target)
    made = next((mdl for mdl in models if auto and mdl.replace(".", "_") == auto.group(2)), None)
    if made:
        print(f"{target} is the ir.model record Odoo creates for the model {made} (every model gets one, model_ + its "
              "name with _; no data file holds it): use it in ir.access rows, ref() and binding_model_id. The model:")
        return show_model(ix, made, opts)
    owner = None                       # longest real model prefix: its members are the best suggestions
    for i in range(len(parts) - 1, 0, -1):
        model, member = ".".join(parts[:i]), ".".join(parts[i:])
        if model in models and "." not in member:
            owner = owner or (model, member)
            if show_member(ix, model, member, opts):
                return
    if show_named(ix, target, opts):
        return
    if show_model(ix, target, opts):
        return
    if owner:
        from .cmd_where import cmd_member
        return cmd_member(ix, *owner)      # NOT FOUND + the model's closest member names
    not_found(ix, target)


def file_path(ix, p):
    """A file as given, or relative to the Odoo checkout (callers pass addons/x/y.py from their project folder)."""
    roots = [p] + ([os.path.join(ix.src, p), os.path.join(ix.src, "addons", p), os.path.join(ix.src, "odoo", "addons", p)]
                   + [os.path.join(ix.src, d, p) for d in os.listdir(ix.src) if d.startswith("enterprise")]
                   if ix and ix.src and os.path.isdir(ix.src) else [])
    for cand in roots:                  # 'repair/models/repair.py' is addons/repair/models/repair.py
        if cand and os.path.isfile(cand):
            return os.path.abspath(cand)
    # a path inside the agent's own module ('models/warranty_claim.py', as a finding prints it): the module folders
    # of the working directory and of the project roots
    import glob
    for base in [os.getcwd()] + [r for r in (getattr(ix, "roots", None) or []) if isinstance(r, str)]:
        hits = glob.glob(os.path.join(glob.escape(base), "*", p)) + glob.glob(os.path.join(glob.escape(base), p))
        if len(hits) == 1:
            return os.path.abspath(hits[0])
    return None


# a decisive line can be READ and not connected (the deadline set only while empty; an empty rule_id put in a list
# then tested with 'in'). Flag such lines where the model reads them
def hazards(lines, start, end):
    """{line number: [flag]} for WRITE-ONCE assignments and falsy ids tested with 'in' inside lines start..end."""
    import ast
    import textwrap
    src = textwrap.dedent("\n".join(lines[start - 1:end]))
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return {}
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and isinstance(node.test, ast.UnaryOp) and isinstance(node.test.op, ast.Not) \
                and isinstance(node.test.operand, ast.Attribute):
            target = ast.unparse(node.test.operand)
            # a text constant set while empty is a default, not a value with inputs (flagged on an agent's own
            # `if not loan.return_condition: loan.return_condition = 'good'`)
            for a in (x for b in node.body for x in ast.walk(b) if isinstance(x, ast.Assign)
                      and not (isinstance(x.value, ast.Constant) and isinstance(x.value.value, str))):
                if any(ast.unparse(t) == target for t in a.targets):
                    out.setdefault(start + a.lineno - 1, []).append(
                        f"WRITE-ONCE: {target} is set only while empty; a later change of its inputs never reaches it")
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in ("create", "write")):
        body = ast.unparse(fn)
        for a in (x for x in ast.walk(fn) if isinstance(x, ast.Assign)):
            for t in a.targets:
                if isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant) and isinstance(t.slice.value, str) \
                        and isinstance(t.value, ast.Name) and t.value.id in ("vals", "values", "val", "v"):
                    key = t.slice.value
                    if not re.search(rf"['\"]{key}['\"]\s*(not\s+)?in\b|get\(\s*['\"]{key}['\"]", body):
                        out.setdefault(start + a.lineno - 1, []).append(
                            f"OVERWRITES: {ast.unparse(t)} is set without looking at the value the caller passed")
    # next(iter(x)) with no default raises StopIteration on an empty argument
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "next" and len(node.args) == 1 \
                and isinstance(node.args[0], ast.Call) and getattr(node.args[0].func, "id", "") == "iter" \
                and node.args[0].args:
            base = re.split(r"[.(\[]", ast.unparse(node.args[0].args[0]))[0]
            params = {a.arg for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) for a in f.args.args} - {"self", "cls"}
            if base not in params:
                continue                                  # only what a CALLER passes can come in empty
            before = "\n".join(src.split("\n")[:node.lineno - 1])
            if re.search(rf"\bif\s+(not\s+)?{re.escape(base)}\b|\b{re.escape(base)}\s+and\b", before):
                continue                                  # guarded: `if not x: return` / `if x:` above
            out.setdefault(start + node.lineno - 1, []).append(
                f"EMPTY-INPUT: {ast.unparse(node)[:60]} raises StopIteration when it is empty (a caller passing "
                "{} or an empty recordset crashes here)")
    try:
        from .verify_robustness import check_falsy_id_in
        slots = _first_per_key_slots(tree)
        for ln, _sev, _rule, msg in check_falsy_id_in(set(range(1, src.count("\n") + 2)), tree):
            lst = msg.split(" ", 1)[0]
            slot = (f"; and the record with an EMPTY one still takes its key's slot ({slots[lst][0]} at :"
                    f"{start + slots[lst][1] - 1}): skip it in the loop's if, so it neither enters the list nor claims "
                    "the key") if lst in slots else ""
            out.setdefault(start + ln - 1, []).append("FALSY-ID: " + msg.split(". Skip")[0][:220] + slot)
    except Exception:  # noqa: BLE001  (a flag must never break show)
        pass
    return out


# reading the stock base of a method mrp overrides leads to a wrong conclusion: flag calls that another module overrides
def overridden_calls(ix, model, file, lines, start, end):
    """{line: flag} for self._x(...) calls in lines start..end whose method another installed module also defines."""
    from .cmd_where import member_hits
    out, seen = {}, set()
    own = os.path.realpath(file)
    for n in range(start, end + 1):
        for name in re.findall(r"\bself\.(_\w+)\(", lines[n - 1]):
            if name in seen:
                continue
            seen.add(name)
            try:
                defs = [h for h in member_hits(ix, model, name)[0] if h.get("kind") == "method" and h.get("file")]
            except Exception:  # noqa: BLE001
                continue
            others = [h for h in defs[1:] if os.path.realpath(h["file"]) != own]
            if others:
                out[n] = (f"OVERRIDDEN: {model}.{name} is also defined in "
                          + ", ".join(f"{h['module']} ({ix.rel(h['file'])}:{h['start']})" for h in others[:3])
                          + ": the call runs the last one, not only the base")
    return out


# under a read of a one2many, the writers of its inverse field that live in OTHER modules (who else fills
# sale_line.move_ids is often the cause)
_SET_CACHE = {}


def set_writers(ix, model, lines, start, end, limit=2):
    """{line: flag} for reads of model's one2many fields whose inverse is also set by another module."""
    from .cmd_writers import writers
    out, seen = {}, set()
    for n in range(start, end + 1):
        for name in re.findall(r"\.(\w+)\b", lines[n - 1]):
            if name in seen or len(seen) >= 8 or len(out) >= limit:
                continue
            seen.add(name)
            defs = [h for h in member_hits(ix, model, name)[0] if h["kind"] == "One2many"]
            m = re.search(r"One2many\(\s*(?:comodel_name\s*=\s*)?['\"]([\w.]+)['\"]\s*,\s*(?:inverse_name\s*=\s*)?['\"](\w+)['\"]",
                          (defs[0]["code"] or "") if defs else "")
            if not m:
                continue
            comodel, inverse = m.groups()
            key = (id(ix), comodel, inverse)
            if key not in _SET_CACHE:
                inv = [h for h in member_hits(ix, comodel, inverse)[0] if h["kind"] != "method"]
                home = inv[0]["module"] if inv else None
                _SET_CACHE[key] = [r for r in writers(ix, comodel, inverse)[0] if home and r[9] != home and r[10]]
            others = _SET_CACHE[key]
            if others:
                w = others[:2]
                out[n] = (f"SET: {name} = every {comodel} whose {inverse} is this record; also put there by "
                          + "; ".join(f"{r[9]} {r[3]}.{r[4]} ({ix.rel(r[5])}:{r[6]})" for r in w)
                          + ": those records are in this set too")
    return out


# a boolean method that 2+ modules extend with `super() and/or <x>`: print what it
# means as a whole, and the callers that branch on it (one message for False is wrong for the other reasons)
def _fn_of(h):
    import ast
    src = "\n".join(open(h["file"], encoding="utf-8", errors="ignore").read().split("\n")[h["start"] - 1:h["end"]])
    return ast.parse(__import__("textwrap").dedent(src)).body[0]


# "the base" alone is opaque and hides the base's own structural reason: the base, unparsed from
# its returns: `if T: return X` -> "X if T", the last `return Y` -> "else Y", plus the locals those returns use
def base_reasons(fn, cap=300):
    import ast
    flat = lambda n: re.sub(r"\s+", " ", ast.unparse(n))
    said, local = [], {}
    for st in fn.body:
        if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
            local[st.targets[0].id] = flat(st.value)
        elif isinstance(st, ast.If) and st.body and isinstance(st.body[-1], ast.Return) and st.body[-1].value:
            said.append((f"{flat(st.body[-1].value)} if {flat(st.test)}", st))
        elif isinstance(st, ast.Return) and st.value:
            said.append(((f"else {flat(st.value)}" if said else flat(st.value)), st))
    if not said:
        return ""
    used = {n.id for _t, st in said for n in ast.walk(st) if isinstance(n, ast.Name)}
    text = "; ".join(t for t, _s in said) + "".join(f"   ({k} = {v})" for k, v in local.items() if k in used)
    return text if len(text) <= cap else text[:cap - 3] + "..."


def composed_meaning(ix, model, member, hits, max_callers=4):
    import ast
    parts = []
    for h in hits[1:]:
        try:
            fn = _fn_of(h)
        except Exception:  # noqa: BLE001
            return []
        rets = [n.value for n in ast.walk(fn) if isinstance(n, ast.Return) and isinstance(n.value, ast.BoolOp)]
        for r in rets:
            calls_super = any("super()" in ast.unparse(v) for v in r.values)
            if calls_super:
                op = "AND" if isinstance(r.op, ast.And) else "OR"
                extra = " ".join(re.sub(r"\s+", " ", ast.unparse(v))[:120] for v in r.values if "super()" not in ast.unparse(v))
                parts.append(f"[{h['module']}] {op} {extra}")
    if len(parts) < 1:
        return []
    try:
        base = base_reasons(_fn_of(hits[0])) if hits[0].get("file") else ""
    except Exception:  # noqa: BLE001
        base = ""
    import subprocess
    try:
        callers = subprocess.run(["grep", "-rnE", "--include=*.py", "--include=*.xml", rf"\b{member}\b",
                                  *[p for p, _r, _n, _s in ix.paths]], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        callers = ""
    branch = list(dict.fromkeys(c for c in callers.splitlines() if f"{member}(" in c and f"def {member}" not in c
                                and "/tests/" not in c and "super()" not in c))[:max_callers]
    out = [f"= {model}.{member} as a whole: {len(parts) + 1} separate reasons, one per line (super() order):",
           f"  [{hits[0]['module']}, the base] {base or '(see its body)'}"] + [f"  {p}" for p in parts]
    if branch:
        out.append("callers that branch on it (each False reason above lands here; one message for all of them is "
                   "wrong for the others):")
        out += [f"  {ix.rel(c.split(':', 2)[0])}:{c.split(':', 2)[1]}  {c.split(':', 2)[2].strip()[:100]}" for c in branch]
    return out


# ── flags for lines that hide a bug ──
def _unit_tree(lines, start, end):
    import ast
    import textwrap
    try:
        return ast.parse(textwrap.dedent("\n".join(lines[start - 1:end])))
    except SyntaxError:
        return None


def _first_per_key_slots(tree):
    """{list name: (slot text, line)}: `if k not in S: L.append(..); S.add(k)` (or S[k] = ..), the first record per
    key fills L and claims the key in S."""
    import ast
    out = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.If) and isinstance(node.test, ast.Compare) and isinstance(node.test.ops[0], ast.NotIn)
                and isinstance(node.test.comparators[0], ast.Name)):
            continue
        seen = node.test.comparators[0].id
        claim = next((x for b in node.body for x in ast.walk(b) if
                      (isinstance(x, ast.Call) and getattr(x.func, "attr", "") == "add" and getattr(x.func.value, "id", "") == seen)
                      or (isinstance(x, ast.Assign) and any(isinstance(t, ast.Subscript) and getattr(t.value, "id", "") == seen
                                                            for t in x.targets))), None)
        if claim is None:
            continue
        for x in (x for b in node.body for x in ast.walk(b)):
            if isinstance(x, ast.Call) and getattr(x.func, "attr", "") == "append" and isinstance(x.func.value, ast.Name):
                out[x.func.value.id] = (ast.unparse(claim).split("(")[0] + ("(...)" if isinstance(claim, ast.Call) else ""),
                                        claim.lineno)
    return out


def branch_flags(lines, start, end, lo, hi):
    """{line: flag}: the first read line of an if / else branch (plain name or attribute test) whose `if` line is
    above the lines read, so the reader cannot see which case the lines belong to."""
    import ast
    tree, out = _unit_tree(lines, start, end), {}
    for node in ast.walk(tree) if tree else ():
        if not (isinstance(node, ast.If) and node.orelse):
            continue
        neg = isinstance(node.test, ast.UnaryOp) and isinstance(node.test.op, ast.Not)
        test = node.test.operand if neg else node.test
        iff = start + node.lineno - 1
        if not isinstance(test, (ast.Name, ast.Attribute)) or iff > lo - 5:      # the if is in (or just above) the read
            continue
        name = ast.unparse(test)
        for stmts, holds in ((node.body, not neg), (node.orelse, neg)):
            a, b = start + stmts[0].lineno - 1, start + stmts[-1].end_lineno - 1
            if a <= hi and b >= lo and not (len(stmts) == 1 and isinstance(stmts[0], ast.If) and stmts is node.orelse
                                            and lines[a - 1].lstrip().startswith("elif")):
                out.setdefault(max(a, lo), []).append(
                    f"BRANCH: lines {max(a, lo)}-{min(b, hi)} run only when {'' if holds else 'not '}{name} (if at :{iff})")
    return out


def _truth_attrs(t):
    import ast
    if isinstance(t, ast.Attribute):
        return [t]
    if isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not):
        return _truth_attrs(t.operand)
    if isinstance(t, ast.BoolOp):
        return [a for v in t.values for a in _truth_attrs(v)]
    return []


def default_flags(ix, model, lines, start, end, _flags=None):
    """{line: flag}: a condition testing x.f where f has a truthy literal default (Boolean True, a non-empty selection)."""
    import ast
    import textwrap
    from .types import Types
    tree, out, done = _unit_tree(lines, start, end), {}, set()
    if tree is None:
        return out
    types = Types(ix)
    roots = types.roots(textwrap.dedent("\n".join(lines[start - 1:end])), model)
    for node in ast.walk(tree):
        if not isinstance(node, (ast.If, ast.IfExp, ast.While)):
            continue
        for a in _truth_attrs(node.test):
            f = a.attr
            if f == "active" or f.startswith("_") or f in done:
                continue
            xm = types.expr_model(ast.unparse(a.value), roots)
            if not xm:
                continue
            for h in reversed([h for h in member_hits(ix, xm, f)[0] if h["kind"] in ("Boolean", "Selection")]):
                m = re.search(r"\bdefault\s*=\s*(True\b|'[^']+'|\"[^\"]+\")", h["code"] or "")
                if m:
                    done.add(f)
                    out.setdefault(start + a.lineno - 1, []).append(
                        f"DEFAULT: {f} is {m.group(1)} unless a writer sets it ({ix.rel(h['file'])}:{h['line']} "
                        f"default={m.group(1)}): a {xm} created without it has {m.group(1)} here")
                    break
                if re.search(r"\bdefault\s*=", h["code"] or ""):
                    break                                 # the last explicit default wins (False, a lambda)
    return out


def write_once_inputs(ix, model, lines, start, end, flags):
    """{line: flag}: under a WRITE-ONCE compute, who else writes its inputs (then the value it kept is stale)."""
    from .cmd_writers import input_writers, resolve_path
    out = {}
    for n in sorted(flags):
        if not any(f.startswith("WRITE-ONCE:") for f in flags[n]) or not only_once(lines, start, end, flags, n):
            continue
        head = "\n".join(lines[max(0, start - 4):n])
        dep = re.findall(r"@api\.depends\(([^)]*)\)\s*\n\s*def \w+", head)
        meth = re.findall(r"def (\w+)\(", head)
        if not dep:
            continue
        says = []
        for p in re.findall(r"['\"]([\w.]+)['\"]", dep[-1]):
            m, f = resolve_path(ix, model, p) if "." in p else (model, p)
            w = input_writers(ix, m, f, skip={f"{model}.{meth[-1]}"} if meth else ()) if m else []
            if w:
                says.append(f"{p} ({m}.{f}) is also written by " + "; ".join(w))
        if says:
            out[n] = ["WRITE-ONCE input: " + ". ".join(says)[:400] + ": after any of those runs, this value is stale"]
    return out


def open_depth(lines, start, end):
    """{line: bracket depth at its end} for lines start..end (a cut must not land inside a statement)."""
    import io
    import tokenize
    depth, at = 0, {}
    try:
        for tok in tokenize.generate_tokens(io.StringIO("\n".join(lines[start - 1:end]) + "\n").readline):
            if tok.type == tokenize.OP and tok.string in "([{":
                depth += 1
            elif tok.type == tokenize.OP and tok.string in ")]}":
                depth -= 1
            at[start + tok.end[0] - 1] = depth
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    out, d = {}, 0
    for n in range(start, end + 1):
        d = at.get(n, d)
        out[n] = d
    return out


def whole_statements(lines, start, end, lo, hi):
    """(lo, hi) moved so neither cuts a bracketed statement: hi forward to its end, lo back to its start."""
    d = open_depth(lines, start, end)
    while hi < end and d.get(hi, 0) > 0 and hi - lo < 400:
        hi += 1
    while lo > start and d.get(lo - 1, 0) > 0:
        lo -= 1
    return lo, hi


def _keys_read(fn, names):
    """Constant keys read from any of `names` in fn: n.get('k') / n['k']."""
    import ast
    out = []
    for x in ast.walk(fn):
        if isinstance(x, ast.Call) and getattr(x.func, "attr", "") == "get" and x.args \
                and isinstance(x.args[0], ast.Constant) and isinstance(x.args[0].value, str) \
                and ast.unparse(x.func.value).split(".")[-1] in names:
            out.append(x.args[0].value)
        elif isinstance(x, ast.Subscript) and isinstance(x.slice, ast.Constant) and isinstance(x.slice.value, str) \
                and ast.unparse(x.value).split(".")[-1] in names:
            out.append(x.slice.value)
    return list(dict.fromkeys(out))


def branch_drops(ix, model, lines, start, end, _flags=None):
    """{if line: flag}: `if not rec: <create path> else: <update path>` where the create path hands an input whole
    to a helper and the update path reads only some of its attributes: the keys the helper reads that the update
    path never reads."""
    import ast
    tree, out = _unit_tree(lines, start, end), {}
    for node in ast.walk(tree) if tree else ():
        if not (isinstance(node, ast.If) and node.orelse):
            continue
        tests = node.test.values if isinstance(node.test, ast.BoolOp) else [node.test]
        if not any(isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not) and isinstance(t.operand, ast.Name) for t in tests):
            continue
        upd = [x for b in node.orelse for x in ast.walk(b)]
        for call in (x for b in node.body for x in ast.walk(b) if isinstance(x, ast.Call) and isinstance(x.func, ast.Attribute)):
            whole = [a.value.id if isinstance(a, ast.Starred) else a.id for a in call.args
                     if isinstance(getattr(a, "value", a), ast.Name) and isinstance(a, (ast.Starred, ast.Name))]
            for y in whole:
                attrs = sorted({ast.unparse(x) for x in upd if isinstance(x, ast.Attribute) and getattr(x.value, "id", "") == y})
                if not attrs or any(isinstance(x, ast.Name) and x.id == y and not any(
                        isinstance(p, ast.Attribute) and p.value is x for p in upd) for x in upd):
                    continue                              # the update path does not use it, or passes it whole too
                defs = ix.q("""select c.model, c.module, c.file, m.start, m.end from members m join classes c on c.id=m.class_id
                               join active a using(root, module) where m.name=? and m.kind='method'""", (call.func.attr,))
                keys = []
                for _m, _mod, f, s, e in defs:
                    try:
                        fn = _fn_of({"file": f, "start": s, "end": e})
                    except Exception:  # noqa: BLE001
                        continue
                    params = {a.arg for a in fn.args.args} - {"self"}
                    keys += _keys_read(fn, params)
                seen_upd = set(_keys_read(ast.Module(body=node.orelse, type_ignores=[]), {"values", y}))
                dropped = [k for k in dict.fromkeys(keys) if k not in seen_upd]
                if len(dropped) < 2:
                    continue
                b0, b1 = start + node.body[0].lineno - 1, start + node.body[-1].end_lineno - 1
                o0, o1 = start + node.orelse[0].lineno - 1, start + node.orelse[-1].end_lineno - 1
                msg = (f"BRANCH DROPS: the create path ({b0}-{b1}) passes {y} to {call.func.attr}, which reads values "
                       f"{', '.join(dropped[:6])}; the update path ({o0}-{o1}) uses {', '.join(attrs)[:120]} only: an "
                       "existing record gets none of those")
                hm = defs[0][0] if defs else None
                for meth, f, s, e, mod in ix.q("""select m.name, c.file, m.start, m.end, c.module from members m
                                                  join classes c on c.id=m.class_id join active a using(root, module)
                                                  where c.model=? and m.kind='method' and m.name like '%update%'""", (hm,)):
                    try:
                        hit = [k for k in _keys_read(_fn_of({"file": f, "start": s, "end": e}), {"values"}) if k in dropped]
                    except Exception:  # noqa: BLE001
                        continue
                    if hit:
                        msg += f" (compare {mod} {hm}.{meth} {ix.rel(f)}:{s}: its update path reads {', '.join(hit[:3])})"
                        break
                out.setdefault(start + node.lineno - 1, []).append(msg)
                break
    return out


def only_once(lines, start, end, flags, n):
    """True when every assignment of the WRITE-ONCE target flagged at line n is a guarded one (an `elif not x.f:` next
    to an unguarded `x.f = ...` is not write-once; core has such pairs)."""
    m = next((re.match(r"WRITE-ONCE: [\w.]*?(\w+) is set", f) for f in flags[n] if f.startswith("WRITE-ONCE:")), None)
    if not m:
        return False
    sets = [k for k in range(start, end + 1) if re.search(rf"\.{m.group(1)}\s*=(?!=)", lines[k - 1])]
    return all(any(f.startswith("WRITE-ONCE:") for f in flags.get(k, [])) for k in sets)


# ── the final arch of a view / template, and an xpath tested on it ────────────

def show_resolved(ix, xid, opts):
    """show <view | QWeb template | OWL template> --resolved: the arch after every inheritance in load order, each node
    an extension inserted or changed marked with it (module, file:line). --xpath <expr>: the inherit xpath tested on
    that arch: the 1 node it locates, the nodes when several (Odoo takes the first), or the closest when none."""
    from .cmd_pick import _rec, entries, lxml_run, snippet
    row = _rec(ix, xid)
    if not row:
        return False
    kind = {"owl-template": "owl", "template": "qweb"}.get(row[1], "view")
    got = lxml_run(ix, {"targets": [{"label": xid, "kind": kind, "entries": entries(ix, xid), "render": bool(opts.resolved)}],
                        "cands": [(opts.xpath, "your xpath")] if opts.xpath else [], "closest": True})
    if got is None:
        print("no python with lxml found (needed to build the arch): pip install lxml, or use the Odoo venv")
        return True
    if not got or got[0].get("error"):
        print(f"{xid}: the arch could not be built ({got[0]['error'] if got else 'not a view or template'})")
        return True
    r = got[0]
    print(f"# {xid} [{row[4]}]: final arch after {len(r['applied'])} extension(s) in load order"
          + (f"; {r['missed']} spec(s) of them locate nothing here (Odoo would refuse that view)" if r["missed"] else ""))

    def at(src, line=None):
        x, f, *ln = src.split("|")
        return f"{x} {ix.rel(f)}:{line or (ln[0] if ln else '?')}"
    if opts.resolved:
        lines = r.get("lines") or []
        for d, tag, own, attrs in lines if opts.full else lines[:CAP * 2]:
            marks = ([f"added by {at(own)}"] if own else []) + [f"{a.split('|', 1)[0]} set by {at(a.split('|', 1)[1])}" for a in attrs]
            print("  " * d + tag + (f"    <- {'; '.join(marks)}" if marks else ""))
        if len(lines) > CAP * 2 and not opts.full:
            print(f"... {len(lines) - CAP * 2} more nodes (--full, or --xpath <expr> for one node)")
    if opts.xpath:
        c = (r.get("cands") or [{}])[0]
        n = c.get("count", 0)
        print(f"\nxpath {opts.xpath}: " + (f"invalid ({c.get('error')})" if n < 0 else f"{n} node(s)"))
        if n == 1:
            print(("" if opts.resolved else f"    {c['node']}\n") + f"    at {ix.rel(c['file'])}:{c['line']}" + (f", added by {c['xid']}" if c["xid"] != xid else "")
                  + f"   under: {c['where']}")
            model = (ix.q("select view_model from records where xid=? and view_model is not null", (xid,)) or [[""]])[0][0]
            print(snippet({"label": xid, "kind": kind, "root": r.get("root")}, {"xpath": opts.xpath}, {"model": model}))
        for k in c.get("refined", []):
            print(f"    {k['xpath']}  ->  {k['node'][:120]}  ({ix.rel(k['file'])}:{k['line']})")
        if c.get("refined"):
            print("    (Odoo locates the FIRST match: use one of the xpaths above to pick the node you mean)")
        if n == 0:
            near = c.get("closest") or []
            print("    no match" + (": closest nodes" if near else ""))
            for k in near:
                print(f"    {k['xpath']}  ->  {k['node']}  ({ix.rel(k['file'])}:{k['line']})")
    return True
