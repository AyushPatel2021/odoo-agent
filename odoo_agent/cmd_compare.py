"""`compare`: the same thing in two Odoo versions (migration work).

  odoo-agent compare <verA> <verB> <target>      ver = 18 | 20 | /path/to/odoo-checkout
    model.member   definition diff + who defines/overrides it in each version
    model          fields added / removed / changed type, methods added / removed
    xml id | JS symbol | framework/helper name     text diff of the unit
    module         everything the module builds on (methods / fields it overrides, views it inherits, components it
                   patches): changed, gone or the same in the other version (a migration's to-do list)
Each side indexes that checkout's core trees, plus the matching project (same card name, other version).
"""
import difflib
import glob
import os
import re
import sys

from . import project
from .cmd_where import all_member_names, chain_models, member_hits, model_names
from .index import FRAMEWORK, Index

FIELD_TYPE = re.compile(r"=\s*(?:fields\.)?(\w+)\(")


def checkout(ver, src):
    found = _checkout(ver, src)
    if src and os.path.abspath(found) != os.path.abspath(src):
        mine, theirs = project.odoo_version(src).split(".")[0], project.odoo_version(found).split(".")[0]
        if mine and mine == theirs:   # another copy of THIS version: may be newer and already hold the fix
            sys.exit(f"odoo-agent compare: {found} is another Odoo {mine} checkout; compare against a different major "
                     f"version (e.g. {int(mine) - 1}), or pass this checkout itself (.)")
    return found


def _checkout(ver, src):
    if os.path.isfile(os.path.join(ver, "odoo-bin")):
        return os.path.abspath(ver)
    for base in ([os.path.dirname(src)] if src else []) + [os.path.expanduser("~/workspace")]:
        cand = os.path.join(base, f"odoo{ver}")
        if os.path.isfile(os.path.join(cand, "odoo-bin")):
            return cand
    sys.exit(f"odoo-agent compare: no Odoo {ver} checkout found (looked for odoo{ver} next to {src}); pass its path")


def side(ver, src, card):
    """(label, Index) for one version: its core roots + the same project in that version, if carded."""
    co = checkout(ver, src)
    roots = [os.path.join(co, "odoo", "addons"), os.path.join(co, "addons")]
    roots += sorted(p for p in glob.glob(os.path.join(co, "enterprise*")) if os.path.isdir(p))
    proj = None
    if card:
        stem = re.sub(r"-\d+$", "", os.path.splitext(os.path.basename(card[1]))[0])
        for fn in glob.glob(os.path.join(project.cards_dir(), f"{stem}-*.md")):
            head = project.parse_card(fn)[0]
            if head.get("path", "").startswith(co + os.sep) and head.get("addons"):
                proj = fn
                roots = [os.path.join(co, os.path.expanduser(p.strip())) for p in head["addons"].split(",") if p.strip()]
    roots = list(dict.fromkeys(r for r in roots if os.path.isdir(r)))
    label = f"{project.odoo_version(co)}" + (f" + {os.path.basename(proj)[:-3]}" if proj else "")
    return label, Index(co, roots)


def text_of(ix, file, start, end):
    try:
        lines = open(file, encoding="utf-8", errors="ignore").read().split("\n")
    except OSError:
        return []
    return lines[start - 1:end]


def diff(a_label, a_lines, b_label, b_lines):
    if a_lines == b_lines:
        print("  identical")
        return
    for line in difflib.unified_diff(a_lines, b_lines, a_label, b_label, n=3, lineterm=""):
        print("  " + line)


def compare_member(sides, model, member):
    found = [(label, ix, member_hits(ix, model, member)[0]) for label, ix in sides]
    print(f"# {model}.{member}")
    for label, ix, hits in found:
        if not hits:
            print(f"\n## {label}: NOT DEFINED")
            continue
        print(f"\n## {label}: {len(hits)} definition(s)")
        for h in hits:
            print(f"  {h['module']:<28} {ix.rel(h['file'])}:{h['start']}-{h['end']}")
            print(f"      {h['code'][:200]}")
    (la, ia, ha), (lb, ib, hb) = found
    if ha and hb:
        base_a = next((h for h in ha if h["module"] != FRAMEWORK), ha[0])
        base_b = next((h for h in hb if h["module"] != FRAMEWORK), hb[0])
        mods_a, mods_b = {h["module"] for h in ha}, {h["module"] for h in hb}
        if mods_a != mods_b:
            print(f"\nmodules: only in {la}: {', '.join(sorted(mods_a - mods_b)) or '-'};"
                  f" only in {lb}: {', '.join(sorted(mods_b - mods_a)) or '-'}")
        print(f"\n## base definition diff ({base_a['module']} {la} -> {base_b['module']} {lb})")
        diff(f"{la}:{ia.rel(base_a['file'])}", text_of(ia, base_a["file"], base_a["start"], base_a["end"]),
             f"{lb}:{ib.rel(base_b['file'])}", text_of(ib, base_b["file"], base_b["start"], base_b["end"]))


def model_shape(ix, model):
    """{field: type}, {method names} across the model's chain (incl. mixins)."""
    models = chain_models(ix, model)
    marks = ",".join("?" * len(models))
    fields, methods = {}, set()
    for name, kind, code in ix.q(f"""select m.name, m.kind, m.code from members m join classes c on c.id=m.class_id
                                     join active a using(root, module) where c.model in ({marks})
                                     order by a.depth""", models):
        if kind == "method":
            methods.add(name)
        else:
            fields[name] = kind
    return fields, methods


def compare_model(sides, model):
    print(f"# {model}")
    shapes = []
    for label, ix in sides:
        if model not in model_names(ix):
            print(f"\n## {label}: model does NOT EXIST")
            shapes.append(None)
        else:
            shapes.append(model_shape(ix, model))
    if None in shapes:
        return
    (la, _), (lb, _) = sides
    (fa, ma), (fb, mb) = shapes
    rows = [("fields removed", sorted(set(fa) - set(fb))), ("fields added", sorted(set(fb) - set(fa))),
            ("fields changed type", sorted(f"{f}: {fa[f]} -> {fb[f]}" for f in set(fa) & set(fb) if fa[f] != fb[f])),
            ("methods removed", sorted(ma - mb)), ("methods added", sorted(mb - ma))]
    print(f"\n{la} -> {lb}: {len(fa)} -> {len(fb)} fields, {len(ma)} -> {len(mb)} methods")
    for title, items in rows:
        if items:
            print(f"\n{title} ({len(items)}):")
            for i in range(0, len(items), 4):
                print("  " + "   ".join(f"{x:<34}" for x in items[i:i + 4]).rstrip())


def unit(ix, target):
    """(location, lines) for an xml id, JS symbol or python def, else None."""
    for sql in ("select r.file, r.line, r.end from records r join active a using(root, module) where r.xid=?",
                "select d.file, d.start, d.end from pydefs d join active a using(root, module) where d.qual=?",
                "select j.file, j.line, j.end from js j join active a using(root, module) where j.name=?"):
        row = ix.q(sql + " limit 1", (target,))
        if row:
            f, s, e = row[0]
            return f"{ix.rel(f)}:{s}-{e}", text_of(ix, f, s, e)
    return None


def run(src, card, args):
    if len(args) < 3:
        raise SystemExit(__doc__)
    va, vb, target = args[0], args[1], args[2]
    sides = [side(va, src, card), side(vb, src, card)]
    member = args[3] if len(args) > 3 else None
    if member:
        return compare_member(sides, target, member)
    if any(target in model_names(ix) for _l, ix in sides):
        return compare_model(sides, target)
    parts = target.split(".")
    for i in range(len(parts) - 1, 0, -1):
        model, mem = ".".join(parts[:i]), ".".join(parts[i:])
        if any(model in model_names(ix) and mem in all_member_names(ix, chain_models(ix, model)) for _l, ix in sides):
            return compare_member(sides, model, mem)
    if any(ix.q("select 1 from modules where name=? limit 1", (target,)) for _l, ix in sides):
        return compare_module(sides, target)
    found = [(label, unit(ix, target)) for label, ix in sides]
    if not any(u for _l, u in found):
        sys.exit(f"NOT FOUND: {target!r} in either version. Do not invent it.")
    print(f"# {target}")
    for label, u in found:
        print(f"## {label}: {u[0] if u else 'NOT FOUND'}")
    if all(u for _l, u in found):
        diff(f"{found[0][0]}:{found[0][1][0]}", found[0][1][1], f"{found[1][0]}:{found[1][1][0]}", found[1][1][1])


# ── a whole module: what it builds on, version A -> B ─────────────────────────

def compare_module(sides, module):
    """Every unit of other modules the module builds on (as read in the first version that has it): python members
    it overrides, views / templates it inherits, JS it patches. Each: changed, gone or identical in the other version."""
    (la, ia), (lb, ib) = sides
    home, other = ((ia, ib), (la, lb)) if ia.q("select 1 from modules where name=? limit 1", (module,)) else ((ib, ia), (lb, la))
    (hx, ox), (hl, ol) = home, other
    print(f"# {module}: what it builds on, {hl} -> {ol} (its own code as in {hl}; only the modules it depends on)")
    from .verify import closure
    under = closure(hx, module) - {module}
    under_o = set().union(*[closure(ox, d) for d in hx.depends.get(module, [])]) - {module}
    rows = []
    for model, name in hx.q("""select distinct c.model, m.name from classes c join members m on m.class_id=c.id
                               where c.module=? and c.model is not null order by c.model, m.name""", (module,)):
        here = [h for h in member_hits(hx, model, name)[0] if h["module"] in under]
        if not here:
            continue                                   # its own field / method: nothing underneath
        there = [h for h in member_hits(ox, model, name)[0] if h["module"] in under_o] if model in model_names(ox) else []
        rows.append(("python", f"{model}.{name}", _units(hx, here), _units(ox, there)))
    for xid, in hx.q("""select distinct inherit from records where module=? and inherit is not null
                        and tag in ('record', 'template', 'owl-template') order by inherit""", (module,)):
        rows.append(("views / templates", xid, _units(hx, _recs(hx, xid, under)), _units(ox, _recs(ox, xid, under_o))))
    for target, in hx.q("select distinct name from js where module=? and kind='patch' order by name", (module,)):
        name = re.sub(r"\.prototype$", "", target)
        rows.append(("JS patches", name, _units(hx, _js(hx, name, under)), _units(ox, _js(ox, name, under_o))))
    if not rows:
        print("  it builds on nothing of other modules (no overrides, inherited views or patches)")
        return
    for kind in dict.fromkeys(k for k, *_r in rows):
        group = [r for r in rows if r[0] == kind]
        same = [r for r in group if _texts(r[2]) == _texts(r[3])]
        print(f"\n## {kind}: {len(group)} ({len(group) - len(same)} changed or gone)")
        for _k, name, a, b in sorted(group, key=lambda r: bool(r[3])):     # GONE first: overrides never called
            if _texts(a) == _texts(b):
                continue
            gone = [m for m in a if m not in b]
            if not b:
                print(f"  GONE     {name}  (nothing defines it in {ol} outside {module})")
                continue
            changed = [m for m in a if m in b and a[m][1] != b[m][1]]
            new = [m for m in b if m not in a]
            print(f"  CHANGED  {name}  " + "; ".join(
                [f"{m} {b[m][0]}" for m in changed][:3] + [f"gone from {', '.join(gone)}"] * bool(gone)
                + [f"new in {', '.join(new)}"] * bool(new)))
        if same:
            print(f"  same     {len(same)}: " + ", ".join(r[1] for r in same[:8]) + (" ..." if len(same) > 8 else ""))
    print(f"\nthe diff of one: odoo-agent compare {la} {lb} <name>")


def _texts(units):
    return {m: t for m, (_where, t) in units.items()}


def _units(ix, hits):
    """{module: (file:line, text)} of the definitions, one per module (its first)."""
    out = {}
    for h in hits:
        out.setdefault(h["module"], (f"{ix.rel(h['file'])}:{h['start']}", "\n".join(text_of(ix, h["file"], h["start"], h["end"]))))
    return out


def _recs(ix, xid, mods):
    return [{"module": m, "file": f, "start": s, "end": e} for m, f, s, e in ix.q(
        """select r.module, r.file, r.line, r.end from records r join active a using(root, module) where r.xid=?
           and r.tag in ('record', 'template', 'owl-template') order by a.depth""", (xid,)) if m in mods]


def _js(ix, name, mods):
    return [{"module": m, "file": f, "start": s, "end": e} for m, f, s, e in ix.q(
        """select j.module, j.file, j.line, j.end from js j join active a using(root, module) where j.name=?
           and j.kind in ('component', 'class', 'function', 'const') order by a.depth""", (name,)) if m in mods]
