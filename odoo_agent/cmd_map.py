"""`map`: one page that explains a module: what it adds and changes, how users reach it, where the code is.
Replaces "cat every file to learn the module". Models/overrides come from the index; entry points
(actions, menus, crons, buttons, routes) are read fresh from the module's own files."""
import ast
import collections
import json
import os
import subprocess
import xml.parsers.expat

from . import project
from .cmd_where import member_hits, not_found

ROW_CAP = 12


def parse_records(path):
    """Fresh expat pass over one data XML: each record with its direct fields (text/ref/eval), the root tag
    of a view's arch, and the buttons inside the arch."""
    recs, depth = [], [0]
    st = {"rec": None, "rdepth": 0, "field": None, "arch": None}   # arch = depth of the arch <field>
    p = xml.parsers.expat.ParserCreate()

    def start(tag, attrs):
        d = depth[0] = depth[0] + 1
        rec = st["rec"]
        if rec is None:
            if tag == "record" and attrs.get("id"):
                st.update(rec={"id": attrs["id"], "model": attrs.get("model"), "line": p.CurrentLineNumber,
                               "fields": {}, "buttons": [], "arch_root": None}, rdepth=d)
            elif tag == "menuitem" and attrs.get("id"):
                recs.append({"id": attrs["id"], "model": "menuitem", "line": p.CurrentLineNumber,
                             "fields": dict(attrs), "buttons": [], "arch_root": None})
            return
        if st["arch"] is not None:                      # inside a view arch
            if rec["arch_root"] is None:
                rec["arch_root"] = tag
            if tag == "button" and attrs.get("name"):
                rec["buttons"].append((attrs["name"], attrs.get("type", ""), attrs.get("string", ""), p.CurrentLineNumber))
        elif tag == "field" and d == st["rdepth"] + 1 and attrs.get("name"):
            st["field"] = attrs["name"]
            rec["fields"][attrs["name"]] = attrs.get("ref") or attrs.get("eval") or ""
            if attrs["name"] == "arch":
                st["arch"] = d

    def chars(text):
        rec, f = st["rec"], st["field"]
        if rec is not None and f and st["arch"] is None and text.strip():
            rec["fields"][f] = (rec["fields"].get(f) or "") + text.strip()

    def end(tag):
        d = depth[0]
        depth[0] -= 1
        if st["rec"] is None:
            return
        if st["arch"] == d:
            st["arch"] = None
        if tag == "field" and d == st["rdepth"] + 1:
            st["field"] = None
        if d == st["rdepth"]:
            recs.append(st["rec"])
            st["rec"] = None

    p.StartElementHandler, p.EndElementHandler, p.CharacterDataHandler = start, end, chars
    try:
        p.Parse(open(path, "rb").read(), True)
    except (xml.parsers.expat.ExpatError, OSError):
        pass
    return recs


def routes(path):
    """@http.route(...) handlers in one python file -> (paths, type, auth, Class.method, line)."""
    try:
        tree = ast.parse(open(path, encoding="utf-8", errors="ignore").read())
    except (SyntaxError, ValueError, OSError):
        return []
    out = []
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        for fn in (n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            for d in fn.decorator_list:
                if isinstance(d, ast.Call) and ast.unparse(d.func).split(".")[-1] == "route":
                    kw = {k.arg: ast.unparse(k.value) for k in d.keywords}
                    paths = ast.unparse(d.args[0]) if d.args else kw.get("route", "")
                    out.append((paths, kw.get("type", "'http'"), kw.get("auth", "'user'"), f"{cls.name}.{fn.name}", fn.lineno))
    return out


def files_of(path):
    for dp, dirs, files in os.walk(path):
        dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", ".git", "i18n", "lib", "node_modules", "migrations"))
        for f in sorted(files):
            yield os.path.join(dp, f)


def capped(items, opts, cap=ROW_CAP):
    return items if opts.full or len(items) <= cap else items[:cap] + [f"... {len(items) - cap} more (--full)"]


def run(ix, args, opts):
    name = os.path.basename(os.path.abspath(args[0])) if args and os.path.isdir(args[0]) else (args[0] if args else None)
    if not name:   # default: the module you are standing in
        d = os.getcwd()
        while d != "/" and not os.path.exists(os.path.join(d, "__manifest__.py")):
            d = os.path.dirname(d)
        name = os.path.basename(d) if d != "/" else None
    row = ix.q("select a.root, m.path, m.depends from active a join modules m on m.root=a.root and m.name=a.module "
               "where a.module=?", (name,)) if name else []
    if not row:
        not_found("module", name or "?", {r[0] for r in ix.q("select module from active")}, ix)
    root, path, depends = row[0]
    core = project.is_core(root, ix.src)
    used_by = sorted(m for m, deps in ix.depends.items() if name in deps
                     and ix.q("select 1 from active where module=?", (m,)))
    print(f"# map: {name}  (Odoo {project.odoo_version(ix.src)}, {'core' if core else 'project'})  {ix.rel(path)}")
    print(f"depends: {', '.join(json.loads(depends)) or '-'}   |   used by: {', '.join(capped(used_by, opts, 8)) or '-'}")

    sizes, by_ext = [], collections.Counter()
    for fp in files_of(path):
        ext = os.path.splitext(fp)[1]
        if ext in (".py", ".xml", ".js", ".csv", ".scss", ".css"):
            n = sum(1 for _ in open(fp, encoding="utf-8", errors="ignore"))
            by_ext[ext] += 1
            sizes.append((n, os.path.relpath(fp, path)))
    sizes.sort(reverse=True)
    print("size: " + ", ".join(f"{n} {e}" for e, n in by_ext.most_common()) + f"   |   lines: {sum(s for s, _ in sizes)}"
          + "   |   biggest: " + ", ".join(f"{f} {n}" for n, f in sizes[:4]))
    if not core:
        # every file of a project module by folder: agents listed them with find before reading
        folders = collections.OrderedDict()
        for _n, f in sorted(sizes, key=lambda x: x[1]):
            if os.path.basename(f) != "__init__.py":
                folders.setdefault(os.path.dirname(f) or ".", []).append(os.path.basename(f))
        print("files: " + "; ".join(f"{d}/ {', '.join(fs)}" for d, fs in folders.items())[:900])
    churn = [f for f in subprocess.run(["git", "-C", path, "log", "-n", "300", "--format=", "--name-only", "--", "."],
                                       capture_output=True, text=True).stdout.split()
             if "__pycache__/" not in f and not f.endswith(".pyc")]
    # one commit that imported everything says nothing about where the work happens
    if churn and collections.Counter(churn).most_common(1)[0][1] > 1:
        top_dir = subprocess.run(["git", "-C", path, "rev-parse", "--show-toplevel"], capture_output=True, text=True).stdout.strip()
        top = collections.Counter(os.path.relpath(os.path.join(top_dir, f), path) for f in churn).most_common(5)
        print("most changed (last 300 commits): " + ", ".join(f"{f} {n}" for f, n in top))

    classes = ix.q("select id, model, kind, parents, file, line from classes where root=? and module=? order by file, line", (root, name))
    per_model = collections.OrderedDict()
    for cid, model, kind, parents, file, line in classes:
        mem = ix.q("select name, kind from members where class_id=?", (cid,))
        e = per_model.setdefault(model, {"kind": kind, "loc": f"{ix.rel(file)}:{line}", "fields": [], "methods": [], "parents": set()})
        e["kind"] = "define" if kind == "define" else e["kind"]
        e["parents"] |= set(json.loads(parents))
        e["fields"] += [n for n, k in mem if k != "method"]
        e["methods"] += [n for n, k in mem if k == "method"]
    for label, kind in (("defines", "define"), ("extends", "extend")):
        models = [(m, e) for m, e in per_model.items() if e["kind"] == kind]
        if not models:
            continue
        models.sort(key=lambda x: -(len(x[1]["fields"]) + len(x[1]["methods"])))
        print(f"\n## models it {label} ({len(models)}, biggest first)")
        for model, e in (models if opts.full else models[:ROW_CAP]):
            over = [m for m in e["methods"] if any(h["module"] != name for h in member_hits(ix, model, m)[0])]
            redef = [f for f in e["fields"] if any(h["module"] != name for h in member_hits(ix, model, f)[0])]
            line = f"  {model:<36} {e['loc']:<48} {len(e['fields'])} fields, {len(e['methods'])} methods"
            if e["parents"]:
                line += f"   mixins: {', '.join(sorted(e['parents']))}"
            print(line)
            if over:
                print(f"      overrides {len(over)}: {', '.join(capped(sorted(over), opts, 10))}")
            if redef:
                print(f"      redefines fields {len(redef)}: {', '.join(capped(sorted(redef), opts, 10))}")
        if len(models) > ROW_CAP and not opts.full:
            print(f"  ... {len(models) - ROW_CAP} more models (--full)")

    recs = [(fp, r) for fp in files_of(path) if fp.endswith(".xml") and f"{os.sep}static{os.sep}" not in fp
            for r in parse_records(fp)]
    by_model = collections.defaultdict(list)
    for fp, r in recs:
        by_model[r["model"]].append((fp, r))

    def rows(model, fmt):
        return [fmt(fp, r) for fp, r in by_model.get(model, [])]

    print("\n## how users reach it")
    sections = [
        ("menus", rows("menuitem", lambda fp, r: f"{r['fields'].get('name', r['id'])}"
                       + (f" -> {r['fields']['action']}" if r['fields'].get('action') else "")
                       + (f"  (under {r['fields']['parent']})" if r['fields'].get('parent') else ""))),
        ("actions", rows("ir.actions.act_window", lambda fp, r: f"{r['id']} \"{r['fields'].get('name', '')}\" "
                         f"model={r['fields'].get('res_model', '?')} modes={r['fields'].get('view_mode', '')}")),
        ("server actions", rows("ir.actions.server", lambda fp, r: f"{r['id']} \"{r['fields'].get('name', '')}\" "
                                f"on {r['fields'].get('model_id', '?')}: {(r['fields'].get('code') or '').splitlines()[0][:70] if r['fields'].get('code') else r['fields'].get('state', '')}")),
        ("crons", rows("ir.cron", lambda fp, r: f"{r['id']} \"{r['fields'].get('name', '')}\" on {r['fields'].get('model_id', '?')}: "
                       f"{(r['fields'].get('code') or '').strip()[:60]}  every {r['fields'].get('interval_number', '?')} {r['fields'].get('interval_type', '')}")),
        ("reports", rows("ir.actions.report", lambda fp, r: f"{r['id']} \"{r['fields'].get('name', '')}\" "
                         f"model={r['fields'].get('model', '?')} {r['fields'].get('report_name', '')}")),
    ]
    buttons = [f"{r['fields'].get('model') or r['id']}: {b[0]} ({b[1] or 'no type'}) \"{b[2]}\"  {os.path.relpath(fp, path)}:{b[3]}"
               for fp, r in by_model.get("ir.ui.view", []) for b in r["buttons"]]
    sections.append(("buttons", buttons))
    rts = [f"{p} [{t.strip(chr(39))}, {a.strip(chr(39))}]  {m}  {os.path.relpath(fp, path)}:{ln}"
           for fp in files_of(path) if fp.endswith(".py") for p, t, a, m, ln in routes(fp)]
    sections.append(("routes", rts))
    for label, items in sections:
        if items:
            print(f"  {label} ({len(items)}):")
            for it in capped(items, opts):
                print(f"      {it}")
    if not any(items for _l, items in sections):
        print("  (no menus, actions, buttons, crons or routes: a technical/backend module)")

    views = by_model.get("ir.ui.view", [])
    if views:
        print(f"\n## views ({len(views)})")
        per = collections.defaultdict(list)
        for fp, r in views:
            target = r["fields"].get("model") or "?"
            inh = r["fields"].get("inherit_id")
            per[target].append(f"inherits {inh}" if inh else (r["arch_root"] or "?"))
        for model, kinds in sorted(per.items()):
            print(f"  {model:<36} {', '.join(capped(kinds, opts, 8))}")

    js = ix.q("select kind, name, extra from js where root=? and module=? order by kind, name", (root, name))
    if js:
        print("\n## frontend")
        groups = collections.defaultdict(list)
        for kind, n, extra in js:
            if kind != "method":
                tpl = [x[9:] for x in extra.split() if x.startswith("template=")]
                groups[kind].append(n + (f" [{tpl[0]}]" if tpl else ""))
        for kind in ("component", "registry", "patch", "class", "function", "const"):
            if groups.get(kind):
                print(f"  {kind:<10} ({len(groups[kind])}): {', '.join(capped(groups[kind], opts, 10))}")

    acl_rows = sum(max(0, sum(1 for _ in open(fp, encoding="utf-8", errors="ignore")) - 1)
                   for fp in files_of(path) if os.path.basename(fp) in ("ir.model.access.csv", "ir.access.csv"))
    groups_n, rules_n = len(by_model.get("res.groups", [])), len(by_model.get("ir.rule", []))
    if acl_rows or groups_n or rules_n:
        print(f"\n## security\n  access rows: {acl_rows}   groups: {groups_n}   record rules: {rules_n}")
    print(f"\nnext: `odoo-agent outline {ix.rel(path)}/<file>`, `odoo-agent show <model.member>`, `odoo-agent uses <name>`")
