"""`outline`: what is in a file or a module, one line per unit with its line range (no reading needed)."""
import json
import os
import sys

from . import project, scan_js, scan_py, scan_xml


def units_in_file(path, module=None, text=None):
    """Scan ONE file fresh (independent of the index) -> units sorted by start line.
    unit = {kind, name, start, end, level, detail}. `text` scans other content under this path's name
    (e.g. an old git version); `module` overrides the module used for xml ids."""
    out = []
    mod = module if module is not None else _module_of(path)
    if path.endswith(".py"):
        text = text if text is not None else open(path, encoding="utf-8", errors="ignore").read()
        classes, defs = scan_py.scan(path, text, "")
        for c in classes:
            p = f" inherits {', '.join(c['parents'])}" if c["parents"] else ""
            out.append({"kind": "model", "name": c["model"], "start": c["line"], "end": c["end"], "level": 0,
                        "detail": f"class {c['cls']}: {c['kind']} {c['model']}{p}"})
            for name, (kind, line, end, code, start) in c["members"].items():
                out.append({"kind": "method" if kind == "method" else "field", "name": f"{c['model']}.{name}",
                            "start": start, "end": end, "level": 1,
                            "detail": code if kind == "method" else code.split("(", 1)[0] + "(" + _short_args(code)})
        for d in defs:
            out.append({"kind": d["kind"].split(":")[0], "name": d["qual"], "start": d["start"], "end": d["end"],
                        "level": 1 if "." in d["qual"] else 0, "detail": d["code"]})
    elif path.endswith(".xml"):
        static = f"{os.sep}static{os.sep}" in path
        data = text.encode() if text is not None else open(path, "rb").read()
        for r in scan_xml.scan(path, data, mod, static=static):
            bits = [r["tag"], r["model"] or "", f"view of {r['view_model']}" if r["view_model"] else "",
                    f"inherits {r['inherit']}" if r["inherit"] else "", r["extra"]]
            out.append({"kind": r["tag"], "name": r["id"], "start": r["line"], "end": r.get("end", r["line"]),
                        "level": 0, "detail": " ".join(b for b in bits if b)})
    elif path.endswith(".js"):
        js = text if text is not None else open(path, encoding="utf-8", errors="ignore").read()
        for j in scan_js.scan(path, js, mod):
            out.append({"kind": j["kind"], "name": j["name"], "start": j["line"], "end": j["end"],
                        "level": 1 if j["kind"] == "method" else 0, "detail": f"{j['name']}  {j['extra']}".strip()})
    out.sort(key=lambda u: (u["start"], u["level"]))
    return out


def _short_args(code):
    """'x = fields.Many2one('res.partner', string=..., help=...)' -> "'res.partner', string=...)" kept short."""
    args = code.split("(", 1)[1] if "(" in code else ")"
    return args if len(args) <= 90 else args[:87] + "...)"


def _module_of(path):
    d = os.path.dirname(os.path.abspath(path))
    while d != "/":
        if os.path.exists(os.path.join(d, "__manifest__.py")):
            return os.path.basename(d)
        d = os.path.dirname(d)
    return ""


def outline_file(path, src):
    units = units_in_file(path)
    n = sum(1 for _ in open(path, encoding="utf-8", errors="ignore"))
    print(f"# {project.rel(path, src)}  ({n} lines, {len(units)} units)")
    for u in units:
        span = f"{u['start']}-{u['end']}" if u["end"] != u["start"] else f"{u['start']}"
        print(f"{'    ' * u['level']}{span:>11}  {u['kind']:<10} {u['detail'] or u['name']}"[:240])
    if not units:
        print("  (no classes, functions, records or components found)")


def outline_module(ix, name):
    row = ix.q("select a.root, m.path, m.depends from active a join modules m using(root) "
               "where a.module=? and m.name=?", (name, name))
    if not row:
        from .cmd_where import not_found
        not_found("module", name, {r[0] for r in ix.q("select module from active")}, ix)
    root, path, depends = row[0]
    print(f"# module {name}  {ix.rel(path)}  depends: {', '.join(json.loads(depends)) or '-'}")
    for kind, label in (("define", "defines"), ("extend", "extends")):
        models = [r[0] for r in ix.q("select distinct model from classes where root=? and module=? and kind=? order by model",
                                     (root, name, kind))]
        if models:
            print(f"{label} {len(models)} model(s): {', '.join(models)}"[:600])
    for dp, dirs, files in sorted(os.walk(path)):
        dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", ".git", "i18n", "lib", "node_modules"))
        for f in sorted(files):
            if not f.endswith((".py", ".xml", ".js", ".csv", ".scss", ".css")):
                continue
            fp = os.path.join(dp, f)
            n = sum(1 for _ in open(fp, encoding="utf-8", errors="ignore"))
            units = units_in_file(fp) if f.endswith((".py", ".xml", ".js")) else []
            top = [u["name"] for u in units if u["level"] == 0][:6]
            print(f"  {os.path.relpath(fp, path):<60} {n:>6} lines  {', '.join(top)}"[:220])


def run(ix, args, src):
    if not args:
        raise SystemExit("usage: odoo-agent outline <file | module>")
    target = args[0]
    if not os.path.exists(target):
        # relative to the Odoo checkout, or to one of the project's addons folders (a model in the snap's shell or in
        # another folder writes addons/sale/models/sale_order.py or my_module/models/x.py)
        bases = ([src] if src else []) + list(getattr(ix, "roots", None) or [])
        target = next((os.path.join(b, target) for b in bases if os.path.exists(os.path.join(b, target))), target)
    if os.path.isfile(target):
        return outline_file(os.path.abspath(target), src)
    if os.path.isdir(target) and os.path.exists(os.path.join(target, "__manifest__.py")):
        return outline_module(ix, os.path.basename(os.path.abspath(target)))
    if ix is not None and "/" not in target:
        return outline_module(ix, target)
    near = _nearest(ix, args[0])
    print(f"odoo-agent: {args[0]!r} is neither a file nor a module"
          + (f"; the closest real path: {', '.join(near)}" if near else ""), file=sys.stderr)
    sys.exit(1)


def _nearest(ix, given):
    """Real files close to a mistyped path: the module found wherever it lives (enterprise too), then the same file
    name in another folder of it (sale/models/res_config_settings.py is sale/wizard/...) or a close name
    (ir.model.access.csv is ir.access.csv on 20)."""
    import difflib
    parts = [p for p in given.replace("\\", "/").split("/") if p and p != "addons"]
    if len(parts) < 2 or ix is None:
        return []
    try:
        rows = ix.q("select path from modules where name = ?", (parts[0],))
    except Exception:  # noqa: BLE001
        rows = []
    out = []
    for (mpath,) in rows[:1]:
        files = [os.path.relpath(os.path.join(dp, f), os.path.dirname(mpath)) for dp, _d, fs in os.walk(mpath) for f in fs
                 if f.endswith((".py", ".xml", ".js", ".csv", ".scss"))]
        want = "/".join(parts)
        same = [f for f in files if os.path.basename(f) == parts[-1]]
        picked = same[:3] or difflib.get_close_matches(want, files, n=3, cutoff=0.6)
        rel = getattr(ix, "rel", None)               # as the other answers name it (enterprise_20/helpdesk/...)
        out = [rel(os.path.join(os.path.dirname(mpath), f)) if rel else f for f in picked]
    return out
