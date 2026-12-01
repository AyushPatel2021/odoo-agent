"""`query`: read real data through the ORM (read-only, rolled back), after validating every name against the
index first, so a guessed model/field/path/operator fails in milliseconds instead of in a 10 s shell run.

  odoo-agent query <model> [domain] [field,field,...] [--limit N] [--order "f desc"] [--count]
                   [--group field] [--archived]
"""
import ast
import json
import re
import sys

from . import live
from .cmd_where import ROOT_CLASS, chain_models, model_names, not_found, own_classes
from .index import FRAMEWORK
from .types import Types

OPERATORS = {"=", "!=", ">", ">=", "<", "<=", "like", "not like", "ilike", "not ilike", "=like", "=ilike",
             "in", "not in", "child_of", "parent_of", "any", "not any", "=?"}

PROBE = r'''
import json
M, domain, fields, limit, order, count, group, archived = json.loads(%(args)r)
out = {}
try:
    Model = env[M].sudo()
    if archived:
        Model = Model.with_context(active_test=False)
    if count:
        out["count"] = Model.search_count(domain)
    elif group:
        rows = Model._read_group(domain, [group], ["__count"])
        out["groups"] = [[(g.display_name if hasattr(g, "display_name") else g), n] for g, n in rows]
    else:
        recs = Model.search(domain, limit=limit, order=order or None)
        out["total"] = Model.search_count(domain)
        out["rows"] = recs.read(fields)
except Exception as e:
    out["error"] = repr(e)[:2000]
finally:
    env.cr.rollback()  # read-only probe: undo anything the ORM touched while reading
print("@@QUERY@@" + json.dumps(out, default=str))
'''


def field_defs(ix, model, name):
    """Definition code of `name` across the model's chain (several when modules redefine it)."""
    models = chain_models(ix, model)
    marks = ",".join("?" * len(models))
    codes = [r[0] for r in ix.q(f"""select m.code from members m join classes c on c.id=m.class_id
                                     join active a using(root, module)
                                     where m.name=? and m.kind != 'method' and c.model in ({marks})""", [name] + models)]
    codes += [r[0] for r in ix.q("select code from pydefs where module=? and qual=?", (FRAMEWORK, f"{ROOT_CLASS}.{name}"))]
    return codes


def stored(codes):
    """Odoo: computed fields are not stored unless store=True; related too. Plain fields are stored."""
    joined = " ".join(codes)
    if re.search(r"\bstore\s*=\s*True", joined):
        return True
    return not re.search(r"\b(compute|related)\s*=", joined)


def searchable(codes):
    joined = " ".join(codes)
    return stored(codes) or bool(re.search(r"\b(search|related)\s*=", joined))


def check_path(ix, types, model, path, problems, need):
    """Validate a dotted field path from `model`; need = 'search' | 'stored'."""
    cur = model
    for i, part in enumerate(path.split(".")):
        if part == "id":
            return
        codes = field_defs(ix, cur, part)
        if not codes:
            from .cmd_where import all_member_names
            import difflib
            near = difflib.get_close_matches(part, all_member_names(ix, chain_models(ix, cur)), n=4, cutoff=0.6)
            problems.append(f"field {part!r} does not exist on {cur}" + (f" (closest: {', '.join(near)})" if near else ""))
            return
        last = i == len(path.split(".")) - 1
        if last and need == "search" and not searchable(codes):
            problems.append(f"{cur}.{part} is computed, not stored and has no search method: it cannot be used in a domain")
        if last and need == "stored" and not stored(codes):
            problems.append(f"{cur}.{part} is not stored: it cannot be grouped or ordered by (SQL has no column)")
        if not last:
            nxt = types.comodel(cur, part)
            if not nxt:
                problems.append(f"{cur}.{part} is not relational: cannot follow {path!r} past it")
                return
            cur = nxt


def validate(ix, model, domain, fields, order, group):
    problems, types = [], Types(ix)
    for f in fields:
        if f not in ("id", "display_name"):
            check_path(ix, types, model, f, problems, "read")
    for leaf in domain:
        if leaf in ("&", "|", "!"):
            continue
        if not (isinstance(leaf, (list, tuple)) and len(leaf) == 3 and isinstance(leaf[0], str)):
            problems.append(f"domain item {leaf!r} is not '&', '|', '!' or a (field, operator, value) triple")
            continue
        if leaf[1] not in OPERATORS:
            problems.append(f"operator {leaf[1]!r} in {leaf!r} is not an Odoo domain operator")
        check_path(ix, types, model, leaf[0], problems, "search")
    for part in [p.split()[0] for p in order.split(",") if p.strip()] if order else []:
        check_path(ix, types, model, part, problems, "stored")
    if group:
        check_path(ix, types, model, group.split(":")[0], problems, "stored")
    return problems


def cell(v):
    if isinstance(v, list) and len(v) == 2 and isinstance(v[0], int) and isinstance(v[1], str):
        return f"{v[1]} [{v[0]}]"                       # many2one
    if isinstance(v, list):
        return f"[{len(v)}: {', '.join(map(str, v[:5]))}{', ...' if len(v) > 5 else ''}]"
    if v is False:
        return "-"
    s = str(v).replace("\n", " ")
    return s if len(s) <= 60 else s[:57] + "..."


def table(rows, fields):
    cols = ["id"] + [f for f in fields if f != "id"]
    cells = [[cell(r.get(c)) for c in cols] for r in rows]
    widths = [min(40, max([len(c)] + [len(row[i]) for row in cells])) for i, c in enumerate(cols)]
    print("  " + "  ".join(c.ljust(w) for c, w in zip(cols, widths)))
    for row in cells:
        print("  " + "  ".join(v[:w].ljust(w) for v, w in zip(row, widths)))


def run(ix, src, card, args):
    opts = {"limit": 20, "order": "", "count": False, "group": "", "archived": False}
    pos, it = [], iter(args)
    for a in it:
        if a == "--limit":
            opts["limit"] = int(next(it, 20))
        elif a == "--order":
            opts["order"] = next(it, "")
        elif a == "--group":
            opts["group"] = next(it, "")
        elif a in ("--count", "--archived"):
            opts[a[2:]] = True
        else:
            pos.append(a)
    if not pos:
        raise SystemExit(__doc__)
    model = pos[0]
    if model not in model_names(ix) or not own_classes(ix, model):
        not_found("model", model, model_names(ix), ix)
    try:
        domain = ast.literal_eval(pos[1]) if len(pos) > 1 and pos[1].strip() else []
    except (ValueError, SyntaxError) as e:
        sys.exit(f"odoo-agent query: the domain must be a Python literal list, e.g. \"[('state', '=', 'sale')]\": {e}")
    if not isinstance(domain, list):
        sys.exit("odoo-agent query: the domain must be a list")
    fields = [f.strip() for f in pos[2].split(",") if f.strip()] if len(pos) > 2 else ["display_name"]
    problems = validate(ix, model, domain, fields, opts["order"], opts["group"])
    if problems:
        print(f"NOT RUN: {len(problems)} problem(s) found before touching the database:")
        for p in problems:
            print(f"  - {p}")
        sys.exit(1)
    data = live.shell(src, card, PROBE % {"args": json.dumps([model, domain, fields, opts["limit"], opts["order"],
                                                             opts["count"], opts["group"], opts["archived"]])},
                      "@@QUERY@@", "query")
    if data.get("error"):
        if re.match(rf"KeyError\(['\"]{re.escape(model)}['\"]\)", str(data["error"])):
            # the code index knows the model, the database's registry does not: say which of the two is missing
            # (a bare KeyError sent an agent to write its own odoo-bin shell scripts on the project database)
            mod = live.psql(card[0]["db"], "select m.state from ir_model_data d join ir_module_module m on m.name = d.module "
                            f"where d.model = 'ir.model' and d.name = 'model_{model.replace('.', '_')}' limit 1")
            sys.exit(f"odoo-agent query: {model} is not loaded in {card[0]['db']}: "
                     + (f"its module is '{mod}' there, but not on the addons path query uses ({card[0].get('addons')}): "
                        "fix the card's addons" if mod == "installed" else
                        "its module is not installed there yet: odoo_test (or odoo_try) installs it"))
        sys.exit(f"odoo-agent query: Odoo refused it: {data['error']}")
    db = card[0]["db"]
    head = f"# {model}  {json.dumps(domain) if domain else '(all records)'}  db={db}"
    if opts["archived"]:
        head += "  (archived included)"
    if opts["count"]:
        print(f"{head}\n{data['count']} record(s)")
    elif opts["group"]:
        print(f"{head}  grouped by {opts['group']}")
        for g, n in data["groups"]:
            print(f"  {n:>8}  {cell(g)}")
    else:
        print(f"{head}  -> {len(data['rows'])} of {data['total']} record(s)" + (f", order {opts['order']}" if opts["order"] else ""))
        if data["rows"]:
            table(data["rows"], fields)
