"""`trace`: from where a user clicks to the code that runs.

  odoo-agent trace <menu xml id | action xml id>   menu path, action, views, every button and its method
  odoo-agent trace <model.method> [--depth N]      what reaches it, the super() chain in run order, what each
                                                   definition calls (resolved to model.method), N levels deep
"""
import collections
import os
import re
import sys

from . import project
from .cmd_map import parse_records
from .cmd_uses import collect_member
from .cmd_where import member_hits, model_names
from .index import FRAMEWORK
from .types import SAME_MODEL, Types, chain_calls

ORM_NOISE = SAME_MODEL | {"mapped", "read", "ids", "search_count", "search_read", "_read_group", "read_group",
                          "write", "create", "unlink", "copy", "env", "flush_model", "invalidate_recordset"}


def body(file, start, end):
    try:
        return open(file, encoding="utf-8", errors="ignore").read().split("\n")[start - 1:end]
    except OSError:
        return []


def calls_of(ix, types, model, h):
    """Outgoing calls of one definition: [(target_model or 'super', method, line_no)], via record chains."""
    lines = body(h["file"], h["start"], h["end"])
    roots = types.roots("\n".join(lines), model)
    out, seen = [], set()
    for i, text in enumerate(lines[1:], h["start"] + 1):
        code = re.sub(r"#.*$", "", text)
        for target, meth in chain_calls(types, code, roots):
            if (target, meth) not in seen:
                seen.add((target, meth))
                out.append((target, meth, i))
    return out


def interesting(ix, model, meth):
    """Hide plain ORM verbs unless some module actually overrides them on that model."""
    hits = [h for h in member_hits(ix, model, meth)[0] if h["kind"] == "method"]
    if not hits:
        return None
    if meth in ORM_NOISE and all(h["module"] == FRAMEWORK for h in hits):
        return None
    return hits


def is_project(ix, h):
    return h["module"] != FRAMEWORK and not project.is_core(h["root"], ix.src)


def show_chain(ix, types, model, meth, depth, max_depth, seen, indent=""):
    hits = interesting(ix, model, meth)
    if not hits:
        return
    key = (model, meth)
    if key in seen:
        print(f"{indent}  (already traced above: {model}.{meth})")
        return
    seen.add(key)
    print(f"{indent}{model}.{meth}: {len(hits)} definition(s); runs outermost first, each super() goes down")
    for n, h in enumerate(reversed(hits), 1):
        tag = "  <- project" if is_project(ix, h) else ""
        calls = [c for c in calls_of(ix, types, model, h) if c[0] == "super" or interesting(ix, c[0], c[1])]
        named = ", ".join("super()" if t == "super" else (m if t == model else f"{t}.{m}") for t, m, _l in calls)
        print(f"{indent}  {n:>2}. {h['module']:<28} {ix.rel(h['file'])}:{h['start']}-{h['end']}{tag}")
        if named:
            print(f"{indent}        calls: {named}"[:260])
        if depth < max_depth:
            for t, m, _l in calls:
                if t != "super" and (t, m) != key:
                    show_chain(ix, types, t, m, depth + 1, max_depth, seen, indent + "        ")


def entry_points(ix, model, meth):
    """Buttons, JS, python callers (certain uses) + crons / server actions whose code calls it."""
    found = collect_member(ix, model, meth)
    rows = [r for r in (found[0] if found else []) if r[0] == "certain"]
    out = collections.defaultdict(list)
    for _g, kind, file, line, text, where in rows:
        if kind == "button":
            label = re.search(r'string=["\']([^"\']*)', text)
            out["buttons"].append(f"\"{label.group(1) if label else ''}\" in {where}  {ix.rel(file)}:{line}")
        elif kind == "js":
            out["js"].append(f"{where or ix.rel(file)}  {ix.rel(file)}:{line}")
        elif kind == "python" and where != f"{model}.{meth}":
            out["python callers"].append(f"{where}  {ix.rel(file)}:{line}")
    model_ref = "model_" + model.replace(".", "_")
    files = [f for (f,) in ix.q("""select distinct r.file from records r join active a using(root, module)
                                   where r.model in ('ir.cron', 'ir.actions.server')""")]
    if files:   # only parse the cron/server-action files that mention the method at all
        import subprocess
        files = subprocess.run(["grep", "-lwF", "-e", meth, "--", *files], capture_output=True, text=True).stdout.split()
    for file in files:
        for r in parse_records(file):
            code, ref = r["fields"].get("code") or "", r["fields"].get("model_id") or ""
            if r["model"] in ("ir.cron", "ir.actions.server") and ref.split(".")[-1] == model_ref \
                    and re.search(rf"\.{re.escape(meth)}\(", code):
                kind = "crons" if r["model"] == "ir.cron" else "server actions"
                xid = r["id"] if "." in r["id"] else f"{_module_of(ix, file)}.{r['id']}"
                out[kind].append(f"{xid} \"{r['fields'].get('name', '')}\": {code.strip()[:80]}  {ix.rel(file)}:{r['line']}")
    return out


def trace_method(ix, model, meth, max_depth):
    if not interesting(ix, model, meth):
        from .cmd_where import cmd_member
        return cmd_member(ix, model, meth)        # NOT FOUND / not a method, with the closest names
    print(f"# trace {model}.{meth}")
    eps = entry_points(ix, model, meth)
    print("\nreached from:" if eps else "\nreached from: nothing found in views, crons, server actions, JS or python "
          "(maybe called by name through RPC, or dynamically)")
    for kind in ("buttons", "crons", "server actions", "js", "python callers"):
        for i, e in enumerate(eps.get(kind, [])):
            if i == 12:
                print(f"  ... {len(eps[kind]) - 12} more {kind} (odoo-agent uses {model}.{meth})")
                break
            print(f"  {kind[:-1] if kind.endswith('s') else kind:<14} {e}"[:240])
    print()
    show_chain(ix, Types(ix), model, meth, 1, max_depth, set())


def find_record(ix, xid):
    rows = ix.q("select r.file, r.tag, r.model, r.extra from records r join active a using(root, module) where r.xid=?", (xid,))
    return rows[0] if rows else None


def menu_attrs(ix, xid):
    rec = find_record(ix, xid)
    if not rec or rec[1] != "menuitem":
        return None
    return dict(p.split("=", 1) for p in (rec[3] or "").split(" | ") if "=" in p)


def menu_path(ix, xid):
    """'Sales / Orders / Quotations' following parent= (explicit or implied by nesting); a menu without
    name= takes its action's name, as Odoo does."""
    parts, cur = [], xid
    for _ in range(10):
        attrs = menu_attrs(ix, cur)
        if attrs is None:
            break
        name = attrs.get("name")
        if not name and attrs.get("action"):
            act = attrs["action"] if "." in attrs["action"] else f"{cur.split('.')[0]}.{attrs['action']}"
            arow = find_record(ix, act)
            name = (arow[3] if arow else "") or act
        parts.append(name or cur)
        parent = attrs.get("parent")
        if not parent:
            break
        cur = parent if "." in parent else f"{cur.split('.')[0]}.{parent}"
    return " / ".join(reversed(parts)), menu_attrs(ix, xid) or {}


def views_of(ix, model):
    """[(xid, file, record)] for every view record of the model (base + inheriting), parsed fresh."""
    xids = {x for (x,) in ix.q("select r.xid from records r join active a using(root, module) where r.view_model=?", (model,))}
    frontier = set(xids)
    while frontier:
        marks = ",".join("?" * len(frontier))
        kids = {x for (x,) in ix.q(f"""select r.xid from records r join active a using(root, module)
                                         where r.inherit in ({marks})""", list(frontier))} - xids
        xids |= kids
        frontier = kids
    out, files = [], collections.defaultdict(set)
    for xid in xids:
        rec = ix.q("select file from records where xid=? limit 1", (xid,))
        if rec:
            files[rec[0][0]].add(xid)
    for file, wanted in files.items():
        for r in parse_records(file):
            mod = os.path.basename(os.path.dirname(os.path.dirname(file)))
            full = r["id"] if "." in r["id"] else f"{_module_of(ix, file) or mod}.{r['id']}"
            if full in wanted:
                out.append((full, file, r))
    return out


def _module_of(ix, file):
    for path, _root, name, _s in ix.paths:
        if file.startswith(path):
            return name
    return None


def trace_action(ix, xid, depth):
    rec = find_record(ix, xid)
    file = rec[0]
    action = next((r for r in parse_records(file) if (r["id"] if "." in r["id"] else f"{xid.split('.')[0]}.{r['id']}") == xid), None)
    if not action:
        sys.exit(f"odoo-agent trace: cannot read {xid} in {ix.rel(file)}")
    f = action["fields"]
    if action["model"] == "ir.actions.server":
        print(f"# trace {xid}: server action \"{f.get('name', '')}\" on {f.get('model_id', '?')}\n  code: {f.get('code', '')[:300]}")
        return
    model = f.get("res_model", "?")
    print(f"# trace {xid}: window action \"{f.get('name', '')}\"  {ix.rel(file)}:{action['line']}")
    print(f"  model {model}   modes {f.get('view_mode', 'list,form')}"
          + (f"   domain {f['domain']}" if f.get("domain") else "") + (f"   context {f['context']}" if f.get("context") else "")
          + (f"   view_id {f['view_id']}" if f.get("view_id") else ""))
    if model not in model_names(ix):
        return
    views = views_of(ix, model)
    print(f"\nviews of {model} ({len(views)}):")
    for vxid, vfile, r in sorted(views, key=lambda v: (bool(v[2]["fields"].get("inherit_id")), v[0])):
        inh = r["fields"].get("inherit_id")
        print(f"  {vxid:<58} {('inherits ' + inh) if inh else (r['arch_root'] or '?')}"[:150])
    buttons = [(b, vxid, vfile) for vxid, vfile, r in views for b in r["buttons"]]
    print(f"\nbuttons ({len(buttons)}):" if buttons else "\nbuttons: none in these views")
    types = Types(ix)
    for (name, btype, label, line), vxid, vfile in buttons:
        if btype == "object" or not btype:
            hits = interesting(ix, model, name)
            proj = [h["module"] for h in hits or [] if is_project(ix, h)]
            what = (f"{len(hits)} def(s)" + (f", project: {', '.join(proj)}" if proj else "")) if hits else "METHOD NOT FOUND"
            print(f"  \"{label}\" -> {model}.{name}  [{what}]  {vxid}  {ix.rel(vfile)}:{line}"[:240])
        else:
            print(f"  \"{label}\" -> action {name}  {vxid}  {ix.rel(vfile)}:{line}"[:240])
    if depth > 1:
        for (name, btype, _l, _line), _v, _f in buttons:
            if (btype == "object" or not btype) and interesting(ix, model, name):
                print()
                show_chain(ix, types, model, name, 2, depth, set())


def run(ix, args):
    depth = 1
    if "--depth" in args:
        i = args.index("--depth")
        depth = int(args[i + 1])
        args = args[:i] + args[i + 2:]
    if not args:
        raise SystemExit(__doc__)
    target = args[0]
    if len(args) == 2:
        return trace_method(ix, args[0], args[1], depth)
    rec = find_record(ix, target)
    if rec and rec[1] == "menuitem":
        path, attrs = menu_path(ix, target)
        print(f"# trace {target}: menu {path}  {ix.rel(rec[0])}")
        act = attrs.get("action")
        if not act:
            print("  (a menu folder: no action)")
            return
        act = act if "." in act else f"{target.split('.')[0]}.{act}"
        print(f"  -> action {act}\n")
        if find_record(ix, act):
            return trace_action(ix, act, depth)
        print(f"  action {act} not found in these addons roots")
        return
    if rec and rec[2] in ("ir.actions.act_window", "ir.actions.server"):
        return trace_action(ix, target, depth)
    parts = target.split(".")
    models = model_names(ix)
    for i in range(len(parts) - 1, 0, -1):
        model, meth = ".".join(parts[:i]), ".".join(parts[i:])
        if model in models and "." not in meth:
            return trace_method(ix, model, meth, max(depth, 1))
    from .cmd_show import not_found
    not_found(ix, target)
