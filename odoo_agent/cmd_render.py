"""`render`: what a screen is made of, element by element, and which module puts each element there.

  odoo-agent render <model> <view type>        e.g. render project.project kanban
    the primary view(s) of that type and EVERY view that inherits them, in load order, with the fields each one
    adds or changes (widget, and the related model for list-like widgets), project modules marked. Use it before
    changing "the X on the card / form / list": it shows which element the user actually sees and who owns it.
"""
import os

from . import project
from .types import Types
from .verify import _tree, _walk

LISTY = {"many2many_tags", "one2many", "many2many", "list", "many2many_checkboxes", "many2many_avatar_user"}


def _arch(path, xid):
    tree = _tree(open(path, encoding="utf-8", errors="ignore").read().split("\n"))
    if not tree:
        return None, None
    name = xid.split(".", 1)[-1]
    for rec in (n for n in _walk(tree) if n["tag"] == "record" and n["attrs"].get("id") == name):
        fields = {k["attrs"].get("name"): k for k in rec["kids"] if k["tag"] == "field"}
        return fields.get("arch"), (fields.get("mode") or {}).get("text", "").strip()
    return None, None


def _describe(ix, types, model, node):
    out = []
    for n in _walk(node):
        if n["tag"] != "field" or "name" not in n["attrs"] or "position" in n["attrs"]:
            continue
        f, widget = n["attrs"]["name"], n["attrs"].get("widget", "")
        com = types.comodel(model, f) if widget in LISTY or not widget else None
        extra = f" = a list of {com} records" if com and (widget in LISTY) else (f" -> {com}" if com else "")
        out.append(f"{f}{' (widget ' + widget + ')' if widget else ''}{extra}  [line {n['line']}]")
    return out


def run(ix, args):
    if len(args) < 2:
        raise SystemExit(__doc__)
    model, vtype = args[0], args[1].replace("tree", "list")
    rows = ix.q("""select r.xid, r.inherit, r.file, r.line, r.module, r.root from records r join active a using(root, module)
                   where r.view_model=? order by a.depth, r.xid""", (model,))
    types = Types(ix)
    primaries = []
    for xid, inherit, file, line, mod, root in rows:
        if inherit:
            continue
        arch, _mode = _arch(file, xid)
        if arch and arch["kids"] and arch["kids"][0]["tag"] == vtype:
            primaries.append(xid)
    if not primaries:
        raise SystemExit(f"no {vtype} view for {model} (odoo-agent where {model} --views lists them)")
    children = {}
    for xid, inherit, file, line, mod, root in rows:
        if inherit:
            children.setdefault(inherit if "." in inherit else f"{mod}.{inherit}", []).append((xid, file, line, mod, root))
    print(f"# {model} {vtype}: {len(primaries)} primary view(s) and what each inheriting view adds (load order)")
    for prim in primaries:
        file, line, mod, root = next((r[2], r[3], r[4], r[5]) for r in rows if r[0] == prim)
        arch, _ = _arch(file, prim)
        print(f"\n{prim}  [{mod}] {ix.rel(file)}:{line}  (base)")
        for d in _describe(ix, types, model, arch)[:25]:
            print(f"    {d}")
        todo = [(c, 1) for c in children.get(prim, [])]
        while todo:
            (xid, f2, l2, m2, r2), depth = todo.pop(0)
            arch2, mode = _arch(f2, xid)
            proj = "" if project.is_core(r2, ix.src) else "   <- PROJECT"
            print(f"{'  ' * depth}+ {xid}  [{m2}] {ix.rel(f2)}:{l2}{'  (primary copy)' if mode == 'primary' else ''}{proj}")
            for top in (arch2 or {"kids": []})["kids"]:
                where = top["attrs"].get("expr") or (f"field {top['attrs'].get('name')}" if top["tag"] == "field" else top["tag"])
                pos = top["attrs"].get("position", "")
                adds = _describe(ix, types, model, top)
                if adds or pos in ("replace", "attributes"):
                    print(f"{'  ' * depth}    at {where} ({pos or 'inside'}): " + ("; ".join(adds[:6]) or "(changes attributes)")[:400])
            todo = [(c, depth + 1) for c in children.get(xid, [])] + todo
    print("\nThe screen the user sees = the base plus every '+' view above. A list-like widget (many2many_tags, ...) is"
          " what users call 'the X list' on that screen: change THAT element in the module that adds it.")
