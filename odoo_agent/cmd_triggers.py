"""`triggers`: everything that can run when a field changes (the "why did X happen?" question).

  odoo-agent triggers <model> <field>
    computed fields that depend on it (also through relations from other models), onchange, constraints,
    create/write overrides that touch it, tracking, and automation rules from the DATABASE (most are made in the
    UI) with their actions (scheduled activity, email, code, record update).
"""
import re
import subprocess
import sys

from . import project
from .cmd_where import chain_models, member_hits, model_names, not_found, own_classes, sql_constraints
from .index import FRAMEWORK
from .types import Types

DECO = re.compile(r"@api\.(depends|onchange|constrains)\(([^)]*)\)")


def decorated(ix, field):
    """(model, method, kind, path, file, line) for decorated methods whose arguments mention the field."""
    rows = ix.q("""select c.model, m.name, m.code, c.file, m.line, c.module from members m
                   join classes c on c.id=m.class_id join active a using(root, module)
                   where m.kind='method' and m.code like '%@api.%' and m.code like ?""", (f"%{field}%",))
    for model, meth, code, file, line, mod in rows:
        for kind, args in DECO.findall(code):
            for path in re.findall(r"['\"]([\w.]+)['\"]", args):
                if field in path.split("."):
                    yield model, meth, kind, path, file, line, mod


def lands_on(types, model, path, target_model, field):
    """Does walking `path` from `model` touch target_model.field?"""
    cur = model
    for seg in path.split("."):
        if seg == field and cur in target_model:
            return True
        cur = types.comodel(cur, seg) if cur else None
        if not cur:
            return False
    return False


def computed_by(ix, model, method):
    rows = ix.q("""select m.name from members m join classes c on c.id=m.class_id join active a using(root, module)
                   where c.model=? and m.kind != 'method' and (m.code like ? or m.code like ?)""",
                (model, f"%compute='{method}'%", f'%compute="{method}"%'))
    return sorted({r[0] for r in rows})


def db_automations(db, model, field):
    q = f"""select a.id, coalesce(a.name->>'en_US', ''), a.trigger, a.active, coalesce(a.filter_domain, ''),
                   coalesce(string_agg(distinct f.name, ','), '')
            from base_automation a join ir_model m on m.id=a.model_id
            left join base_automation_ir_model_fields_rel r on r.base_automation_id=a.id
            left join ir_model_fields f on f.id=r.ir_model_fields_id
            where m.model='{model}' group by a.id, a.name, a.trigger, a.active, a.filter_domain order by a.id"""
    r = subprocess.run(["psql", "-d", db, "-tAF", "\t", "-c", q], capture_output=True, text=True)
    if r.returncode:
        return None
    autos = []
    for line in r.stdout.splitlines():
        p = line.split("\t")
        if len(p) < 6:
            continue
        aid, name, trigger, active, domain, fields = p[0], p[1], p[2], p[3] == "t", p[4], [x for x in p[5].split(",") if x]
        any_save = trigger in ("on_create_or_write", "on_write", "on_create") and not fields
        if field in fields or any_save or (trigger == "on_create_or_write" and field in domain):
            autos.append({"id": aid, "name": name, "trigger": trigger, "active": active, "domain": domain, "fields": fields})
    if autos:
        ids = ",".join(a["id"] for a in autos)
        acts = subprocess.run(["psql", "-d", db, "-tAF", "\t", "-c",
                               f"select base_automation_id, state, coalesce(name->>'en_US', ''), "
                               f"left(regexp_replace(coalesce(code, ''), '\\s+', ' ', 'g'), 120) from ir_act_server "
                               f"where base_automation_id in ({ids}) order by sequence, id"], capture_output=True, text=True)
        for line in acts.stdout.splitlines():
            p = line.split("\t")
            for a in autos:
                if len(p) >= 3 and a["id"] == p[0]:
                    code = p[3].replace("# Available variables:", "").strip() if len(p) > 3 else ""
                    a.setdefault("actions", []).append(f"{p[1]}: {p[2]}" + (f"  [{code[:80]}]" if p[1] == "code" and code else ""))
    return autos


def run(ix, args):
    if len(args) < 2:
        raise SystemExit(__doc__)
    model, field = args[0], args[1]
    if not own_classes(ix, model):
        not_found("model", model, model_names(ix), ix)
    hits = member_hits(ix, model, field)[0]
    if not hits:
        from .cmd_where import cmd_member
        return cmd_member(ix, model, field)
    targets = set(chain_models(ix, model))
    types = Types(ix)
    print(f"# triggers of {model}.{field}  (what can run when it changes)")
    tracked = [h for h in hits if re.search(r"\btracking\s*=", h["code"] or "")]
    if tracked:
        print(f"\ntracked: yes ({tracked[-1]['module']}): a change posts a tracking message in the chatter")
    groups = {"depends": [], "onchange": [], "constrains": []}
    for m, meth, kind, path, file, line, mod in decorated(ix, field):
        same = m in targets and path.split(".")[0] == field
        if same or (m not in targets and lands_on(types, m, path, targets, field)) or (m in targets and lands_on(types, m, path, targets, field)):
            extra = ""
            if kind == "depends":
                comp = computed_by(ix, m, meth)
                extra = f" -> recomputes {', '.join(comp)}" if comp else ""
            groups[kind].append(f"{m}.{meth}({path!r}){extra}   [{mod}] {ix.rel(file)}:{line}")
    for kind, title in (("depends", "computed fields that depend on it"), ("onchange", "onchange (form only, before save)"),
                        ("constrains", "constraints checked on save")):
        if groups[kind]:
            print(f"\n{title} ({len(groups[kind])}):")
            for g in sorted(set(groups[kind]))[:25]:
                print(f"  {g}")
    cons = sql_constraints(ix, model, field)
    if cons:
        print("\n" + "\n".join(cons))
    for meth in ("write", "create"):
        defs = [h for h in member_hits(ix, model, meth)[0] if h["module"] != FRAMEWORK]
        touching = []
        for h in defs:
            try:
                body = "".join(open(h["file"], encoding="utf-8", errors="ignore").readlines()[h["start"] - 1:h["end"]])
            except OSError:
                body = ""
            if re.search(rf"['\"]{re.escape(field)}['\"]", body):
                touching.append(h)
        if touching:
            print(f"\n{meth}() overrides that mention '{field}' ({len(touching)} of {len(defs)}):")
            for h in touching:
                proj = "" if project.is_core(h["root"], ix.src) else "  <- project"
                print(f"  {h['module']:<28} {ix.rel(h['file'])}:{h['start']}-{h['end']}{proj}")
    if ix.db:
        autos = db_automations(ix.db, model, field)
        if autos is None:
            print("\nautomation rules: could not read base_automation (module not installed?)")
        elif autos:
            print(f"\nautomation rules in database {ix.db} that fire on it ({len(autos)}):")
            for a in autos:
                on = f"fields {','.join(a['fields'])}" if a["fields"] else "any save"
                print(f"  #{a['id']} \"{a['name']}\"  trigger={a['trigger']} ({on}){'' if a['active'] else '  [archived]'}"
                      + (f"  if {a['domain'][:100]}" if a["domain"] and a["domain"] != "[]" else ""))
                for act in a.get("actions", []):
                    print(f"      action {act}")
        else:
            print(f"\nautomation rules in database {ix.db}: none fire on {field}")
    else:
        print("\nautomation rules: unknown (no database: pass -d <db> or set db: in the project card)")
