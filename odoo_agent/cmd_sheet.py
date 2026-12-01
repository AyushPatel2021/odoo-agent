"""`sheet`: one page with the MERGED truth about a model, assembled by a loaded Odoo (read-only):
fields, the final view after all inheritance, the view chain, access rights, record rules, actions/menus.
Cached per database until a module, field or view changes."""
import json
import os
import sys

from . import live, project

CACHE = os.path.expanduser("~/.cache/odoo-sheet")

# Runs INSIDE `odoo-bin shell` (env is a superuser env). Reads only, prints one JSON line, rolls back.
PROBE = r'''
import json
from lxml import etree
M, VTYPE = json.loads(%(args)r)
out = {"model": M}
try:
    if M not in env:
        out["error"] = "model not in registry"
    else:
        Model = env[M].sudo()
        imf = {f.name: f for f in env["ir.model.fields"].sudo().search([("model", "=", M)])}
        fields = []
        for name, f in sorted(Model._fields.items()):
            row = {"name": name, "type": f.type, "store": bool(f.store), "required": bool(f.required),
                   "readonly": bool(f.readonly), "modules": imf[name].modules if name in imf else ""}
            comodel, compute, related = (getattr(f, a, None) for a in ("comodel_name", "compute", "related"))
            if comodel: row["comodel"] = comodel
            if compute: row["compute"] = compute if isinstance(compute, str) else getattr(compute, "__name__", "fn")
            if related: row["related"] = ".".join(related) if isinstance(related, (list, tuple)) else related
            if f.type == "selection":
                try:
                    sel = f._description_selection(env)
                    row["selection"] = [k for k, _l in sel][:20]
                except Exception:
                    pass
            fields.append(row)
        out["fields"] = fields
        try:
            arch = Model.get_views([(False, VTYPE)])["views"][VTYPE]["arch"]
        except Exception as e:
            arch, out["view_error"] = None, str(e)
        out["arch"] = arch
        View = env["ir.ui.view"].sudo().with_context(active_test=True)
        base = View.search([("model", "=", M), ("type", "=", VTYPE), ("mode", "=", "primary")], order="priority, id", limit=1)
        chain, todo = [], list(base)
        while todo:
            v = todo.pop(0)
            added = []
            if v.inherit_id:
                try:
                    root = etree.fromstring(v.arch_db.encode())
                    specs = list(root) if root.tag == "data" else [root]
                    for spec in specs:
                        for node in spec.iter("field"):
                            if node is not spec and node.get("name"):
                                added.append(node.get("name"))
                except Exception:
                    pass
            chain.append({"xmlid": v.xml_id or "(db only: id %%d)" %% v.id, "inherit": bool(v.inherit_id),
                          "priority": v.priority, "added": sorted(set(added))})
            todo += list(v.inherit_children_ids.filtered(lambda c: c.active and c.mode == "extension"))
        out["chain"] = chain
        acl = []
        if "ir.model.access" in env:
            for a in env["ir.model.access"].sudo().search([("model_id.model", "=", M)]):
                acl.append({"group": a.group_id.get_external_id().get(a.group_id.id) or a.group_id.name or "(everyone)",
                            "perm": "".join(c for c, p in zip("crud", (a.perm_create, a.perm_read, a.perm_write, a.perm_unlink)) if p)})
        if "ir.access" in env:
            for a in env["ir.access"].sudo().search([("model_id.model", "=", M)]):
                acl.append({"group": a.group_id.get_external_id().get(a.group_id.id) or "(everyone)",
                            "perm": a.operation, "domain": a.domain or ""})
        out["access"] = acl
        rules = []
        if "ir.rule" in env:
            for r in env["ir.rule"].sudo().search([("model_id.model", "=", M)]):
                gids = r.groups.get_external_id()
                rules.append({"name": r.name, "groups": [gids.get(g.id) or g.name for g in r.groups] or ["(global)"],
                              "domain": r.domain_force or "", "perm": "".join(c for c, p in zip("crud", (r.perm_create, r.perm_read, r.perm_write, r.perm_unlink)) if p)})
        out["rules"] = rules
        acts = []
        for a in env["ir.actions.act_window"].sudo().search([("res_model", "=", M)]):
            menus = env["ir.ui.menu"].sudo().with_context(active_test=False).search([("action", "=", "ir.actions.act_window,%%d" %% a.id)])
            acts.append({"xmlid": a.get_external_id().get(a.id) or "", "name": a.name, "view_mode": a.view_mode,
                         "domain": a.domain or "", "context": a.context or "", "menus": [m.complete_name for m in menus]})
        out["actions"] = acts
except Exception as e:
    out["error"] = repr(e)
finally:
    env.cr.rollback()  # read-only probe: undo anything the ORM touched while reading
print("@@SHEET@@" + json.dumps(out))
'''



def probe(src, card, model, vtype, refresh=False):
    _head, db = live.guard(card, "sheet")
    key = os.path.join(CACHE, f"{db}.{model}.{vtype}.json")
    stamp = live.db_stamp(db)
    if not refresh and os.path.exists(key):
        cached = json.load(open(key))
        if cached.get("_stamp") == stamp:
            return cached
    data = live.shell(src, card, PROBE % {"args": json.dumps([model, vtype])}, "@@SHEET@@", "sheet")
    data["_stamp"] = stamp
    if not data.get("error"):  # never cache a failed probe
        os.makedirs(CACHE, exist_ok=True)
        json.dump(data, open(key, "w"))
    return data


# ── rendering: compact text a small model can read in one go ─────────────────

KEEP = {"header", "sheet", "group", "notebook", "page", "field", "button", "div", "list", "tree", "kanban",
        "templates", "filter", "separator", "label", "widget", "chatter", "form", "search", "searchpanel"}
SHOW_ATTRS = ("name", "string", "widget", "invisible", "readonly", "required", "column_invisible", "groups",
              "type", "domain", "context", "class", "position")


def render_arch(arch):
    from xml.etree import ElementTree as ET
    try:
        root = ET.fromstring(arch)
    except ET.ParseError as e:
        return [f"  (arch not parseable: {e})"]
    lines = []

    def walk(node, depth, in_sub):
        if node.tag not in KEEP:
            for c in node:
                walk(c, depth, in_sub)
            return
        if node.tag == "div" and "alert" not in (node.get("class") or "") and not (node.get("name") or node.get("invisible")):
            for c in node:
                walk(c, depth, in_sub)
            return
        attrs = " ".join(f'{a}="{node.get(a)}"' for a in SHOW_ATTRS if node.get(a) not in (None, ""))
        lines.append(f"{'  ' * depth}<{node.tag} {attrs}".rstrip() + ">")
        if node.tag == "field" and len(node):
            lines.append(f"{'  ' * (depth + 1)}(embedded subview: odoo-agent sheet <comodel> for its fields)")
            return
        for c in node:
            walk(c, depth + 1, in_sub)
    walk(root, 1, False)
    return lines


def render(d, vtype):
    if d.get("error"):
        sys.exit(f"odoo-agent sheet: {d['model']}: {d['error']}")
    out = [f"# {d['model']}  (live from the database: installed modules only)", "", "## FIELDS"]
    for f in d["fields"]:
        bits = [f["type"] + (f" -> {f['comodel']}" if f.get("comodel") else "")]
        bits.append("stored" if f["store"] else "NOT stored")
        if f["required"]:
            bits.append("required")
        if f.get("compute") and not f.get("related"):
            bits.append(f"compute={f['compute']}")
        if f.get("related"):
            bits.append(f"related={f['related']}")
        if f.get("selection"):
            bits.append("values=" + "|".join(map(str, f["selection"])))
        out.append(f"  {f['name']:<34} {', '.join(bits)}   [{f['modules']}]")
    out += ["", f"## {vtype.upper()} VIEW (final arch, every inheritance applied)"]
    out += render_arch(d["arch"]) if d.get("arch") else [f"  (none: {d.get('view_error', 'no view')})"]
    out += ["", "## VIEW CHAIN (base first; 'adds' = fields that view inserts)"]
    for v in d["chain"]:
        adds = f"  adds: {', '.join(v['added'])}" if v["added"] else ""
        out.append(f"  {'  inherit' if v['inherit'] else 'base   '} {v['xmlid']}{adds}")
    out += ["", "## ACCESS (c=create r=read u=write d=unlink, same letters on every version)"]
    out += [f"  {a['group']:<50} {a['perm']}" + (f"  domain={a['domain']}" if a.get("domain") else "")
            for a in d["access"]] or ["  (no access rows: only superuser can use it)"]
    out += ["", "## RECORD RULES"]
    out += [f"  {r['name']}  [{', '.join(r['groups'])}] {r['perm']}  {r['domain']}" for r in d["rules"]] or ["  (none)"]
    out += ["", "## ACTIONS / MENUS"]
    for a in d["actions"]:
        out.append(f"  {a['xmlid'] or '(db only)'}  \"{a['name']}\"  modes={a['view_mode']}"
                   + (f"  domain={a['domain']}" if a["domain"] not in ("", "[]") else "")
                   + (f"  context={a['context']}" if a["context"] not in ("", "{}") else ""))
        for m in a["menus"]:
            out.append(f"      menu: {m}")
    if not d["actions"]:
        out.append("  (none)")
    return "\n".join(out)



def run(src, card, args, refresh=False):
    if not args:
        raise SystemExit("usage: odoo-agent sheet <model> [--view list|kanban|search|form] [--refresh]")
    vtype = "form"
    if "--view" in args:
        i = args.index("--view")
        vtype = args[i + 1] if i + 1 < len(args) else "form"
        args = args[:i] + args[i + 2:]
    if vtype == "list" and project.major(src) == 17:
        vtype = "tree"  # 17 still calls the list view type 'tree'
    print(render(probe(src, card, args[0], vtype, refresh), vtype))
