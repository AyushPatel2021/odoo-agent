"""`where`: models, members and the super() chain, from the index (successor of the odoo-where script)."""
import difflib
import json
import os
import re
import sys

from . import project
from .index import FRAMEWORK

ROOT_CLASS = "BaseModel"   # every model's methods/fields finally resolve here


def not_found(what, name, pool, ix=None, member=None):
    hint = ix.hidden_hint(member and name or name, member) if ix else None
    if hint:
        print(hint)
        sys.exit(1)
    near = difflib.get_close_matches(member or name, list(pool), n=6, cutoff=0.6)
    # a member asked on the wrong class (portal.mixin._document_check_access lives on the
    # portal CONTROLLER) reads as 'not in this version'. Say where a method of that name really is
    if ix is not None and member:
        try:
            where = ix.q("select qual, file from pydefs where name=? and kind in ('function', 'method') limit 4", (member,))
            # model methods live in members / classes, not pydefs: name the OTHER models that have it
            where += [(f"{mdl}.{member}", f) for mdl, f in ix.q(
                "select distinct c.model, c.file from members m join classes c on m.class_id = c.id "
                "where m.name = ? and c.model != ? limit 4", (member, name))]
        except Exception:                                 # noqa: BLE001
            where = []
        if where:
            print(f"NOT FOUND as a member of {name}, but {member!r} exists here: " + "; ".join(
                f"{q} ({ix.rel(f)})" for q, f in where[:5]) + ". It belongs there, not to the model you asked.")
            # its signature too: each redirect cost a second look-up of the same method
            try:
                row = ix.q("select c.file, m.line from members m join classes c on m.class_id = c.id where m.name = ? "
                           "and m.kind = 'method' and c.model != ? limit 1", (member, name)) or \
                    ix.q("select file, line from pydefs where name = ? and kind in ('function', 'method') limit 1", (member,))
                if row:
                    lines = open(row[0][0], encoding="utf-8", errors="ignore").read().split("\n")
                    sig = lines[row[0][1] - 1].strip()
                    k = row[0][1]
                    while not sig.rstrip().endswith(":") and k < len(lines) and k < row[0][1] + 6:
                        sig += " " + lines[k].strip()
                        k += 1
                    print(f"  {ix.rel(row[0][0])}:{row[0][1]}: {sig}")
            except Exception:                         # noqa: BLE001  (a hint must never break the answer)
                pass
            if near:
                print("closest names on " + name + ": " + ", ".join(near))
            sys.exit(1)
    if ix is not None and ix.src and all(project.is_core(r, ix.src) for r in ix.roots) and project.cards_under(ix.src):
        # no project card for this folder: only stock Odoo was searched, so "does not exist" would be a lie
        print(f"NOT FOUND in stock Odoo only: {what} {member or name!r}. Project modules and the database were NOT "
              f"searched because {os.getcwd()} is not inside a project folder: run from the project folder "
              f"(cd <project> && odoo-agent ...), then conclude.")
        sys.exit(1)
    if ix is not None and what == "model" and "." not in name:
        # `where ListController` said a real JS class "does not exist": it is no model, but it is there
        js = ix.q("select module, file, line from js where name = ? limit 1", (name,))
        if js:
            print(f"{name!r} is no model: it is a JS name in {js[0][0]} ({ix.rel(js[0][1])}:{js[0][2]}): "
                  f"odoo-agent show {name} | uses {name}")
            sys.exit(1)
    if ix is not None and member:
        # `where res.groups group_sale` is a record id asked as a member (the answer offered
        # _add_groupby_values and the build read 4 core security files): name the records of that model instead
        try:
            recs = ix.q("select distinct r.xid, r.file, r.line from records r join active a using(root, module) "
                        "where r.model = ? and r.xid like ? order by length(r.xid) limit 6", (name, f"%{member}%"))
        except Exception:                                 # noqa: BLE001  (a hint must never break the answer)
            recs = []
        if recs:
            print(f"NOT FOUND as a field or method of {name}: {member!r} reads as a record id. Records of {name} "
                  "with it in their id (use as ref='module.id'): "
                  + ", ".join(f"{x} ({ix.rel(f)}:{ln})" for x, f, ln in recs))
            sys.exit(1)
    # a name the agent is about to add itself is no invention (a build read "do not invent it" on its designed fields)
    print(f"NOT FOUND: {what} {member or name!r} does not exist in these addons roots. Do not use it as if Odoo had it; "
          "a name your own module adds (your design names it) is yours to write.")
    if ix is not None and not ix.db and (member or name or "").startswith("x_"):
        print("note: x_ fields are usually Studio / manual fields that live only in the database; without a "
              "database (-d <db> or the card's db:) they cannot be seen, so check with -d before concluding.")
    if near:
        print("closest real names: " + ", ".join(near))
    if ix is not None and member:
        # the agent guessed the model too (x_studio_handoff on project.project when it is sale.order.handoff_call_date)
        for word in [w for w in re.split(r"_+", re.sub(r"^x_(studio_)?", "", member)) if len(w) >= 4][:2]:
            hits = [h for h in name_contains(ix, word) if h[0] != name]
            if hits:
                print(f"names containing '{word}' on other models: "
                      + ", ".join(f"{m}.{n} ({'method' if k == 'method' else k})" for m, n, k in hits[:6]))
    sys.exit(1)


def name_contains(ix, word, project_only=True):
    """(model, member, kind) whose member NAME contains `word`; project and database ones (not stock Odoo) by default."""
    from . import project
    rows = ix.q("""select distinct c.model, m.name, m.kind, c.root from members m join classes c on c.id=m.class_id
                   join active a using(root, module) where m.name like ? order by m.name""", (f"%{word.lower()}%",))
    return sorted({(m, n, k) for m, n, k, root in rows if not (project_only and project.is_core(root, ix.src))})


def model_names(ix):
    return {r[0] for r in ix.q("select distinct c.model from classes c join active a using(root, module)")}


def own_classes(ix, model):
    return ix.q("""select c.id, c.module, c.kind, c.parents, c.file, c.line, c.end, a.depth
                   from classes c join active a using(root, module) where c.model=?
                   order by a.depth, c.module, c.file, c.line""", (model,))


def chain_models(ix, model):
    """model + every model it inherits from (mixins, _inherits), transitively, and `base`: what a module adds to base
    (phone_validation's _phone_format) every model has (else a wrong NOT FOUND)."""
    cache = ix.__dict__.setdefault("_chain_models", {})   # one index = one answer per model (550 asks per edit)
    if model not in cache:
        out, todo = [], ["base", model]
        while todo:
            m = todo.pop()
            if m in out:
                continue
            out.append(m)
            for row in own_classes(ix, m):
                todo += json.loads(row[3])
        cache[model] = out
    return list(cache[model])


def member_hits(ix, model, member):
    """Every definition of member across the chain, base first: framework root, mixins, then the model."""
    cache = ix.__dict__.setdefault("_member_hits", {})   # one index = one answer (hundreds of asks per edit)
    if (model, member) not in cache:
        cache[(model, member)] = _member_hits(ix, model, member)
    hits, models = cache[(model, member)]
    return [dict(h) for h in hits], list(models)


def _member_hits(ix, model, member):
    models = chain_models(ix, model)
    marks = ",".join("?" * len(models))
    rows = ix.q(f"""select c.model, c.module, m.kind, c.file, m.line, m.end, m.start, m.code, a.depth, a.root
                    from members m join classes c on c.id=m.class_id join active a using(root, module)
                    where m.name=? and c.model in ({marks})""", [member] + models)
    hits = [{"model": r[0], "module": r[1], "kind": r[2], "file": r[3], "line": r[4], "end": r[5],
             "start": r[6], "code": r[7], "depth": r[8], "root": r[9]} for r in rows]
    for r in ix.q("""select d.kind, d.file, d.line, d.end, d.start, d.code, d.root from pydefs d
                     join active a using(root, module) where d.module=? and d.qual=?""", (FRAMEWORK, f"{ROOT_CLASS}.{member}")):
        hits.append({"model": ROOT_CLASS, "module": FRAMEWORK, "kind": r[0].replace("field:", ""), "file": r[1],
                     "line": r[2], "end": r[3], "start": r[4], "code": r[5], "depth": -1, "root": r[6]})
    hits.sort(key=lambda h: (h["model"] == model, h["depth"], h["module"], h["file"], h["line"]))
    return hits, models


def all_member_names(ix, models):
    marks = ",".join("?" * len(models))
    return {r[0] for r in ix.q(f"""select distinct m.name from members m join classes c on c.id=m.class_id
                                   join active a using(root, module) where c.model in ({marks})""", models)}


def _xmlid_instead(ix, name):
    """An xml id passed as the model (portal.portal_my_home): answer where it is instead of NOT FOUND. Several ids
    (comma-separated) each get their answer; an id under the wrong module (sale.group_sale_salesman) gets the id of
    the same name in the module that has it (sales_team.group_sale_salesman)."""
    names = [n.strip() for n in name.split(",") if n.strip()]
    found, said = False, []
    for n in names:
        rows = ix.q("select r.file, r.line from records r join active a using(root, module) where r.xid=?", (n,))
        if rows:
            found = True
            said.append(f"{n} is an xml id, not a model:" + "".join(f"\n{ix.rel(f)}:{ln}  (odoo-agent show {n})" for f, ln in rows))
        elif "." in n:
            same = [x for (x,) in ix.q("select distinct r.xid from records r join active a using(root, module) "
                                        "where r.xid glob ? limit 3", ("*." + n.split(".", 1)[1],))]
            if same:
                found = True
                said.append(f"{n} is no xml id here; the same name exists as: {', '.join(same)} (odoo-agent show {same[0]})")
            elif len(names) > 1:
                said.append(f"{n}: NOT FOUND (no model, no xml id)")
    if found:
        print("\n".join(said))
        raise SystemExit(0 if all(" is an xml id" in x for x in said) else 1)


def cmd_model(ix, model):
    rows = own_classes(ix, model)
    if not rows:
        _xmlid_instead(ix, model)
        not_found("model", model, model_names(ix), ix)
    print(f"# {model}")
    for _id, mod, kind, parents, file, line, _end, _d in rows:
        if kind == "define":
            p = json.loads(parents)
            print(f"define  {mod:<28} {ix.rel(file)}:{line}" + (f"  inherits: {', '.join(p)}" if p else ""))
    for _id, mod, kind, parents, file, line, _end, _d in rows:
        if kind == "extend":
            p = json.loads(parents)
            print(f"extend  {mod:<28} {ix.rel(file)}:{line}" + (f"  +mixins: {', '.join(p)}" if p else ""))


def cmd_member(ix, model, member):
    if not own_classes(ix, model):
        _xmlid_instead(ix, model)
        not_found("model", model, model_names(ix), ix)
    hits, models = member_hits(ix, model, member)
    if not hits and print_class_attr(ix, model, member):
        return
    if not hits:
        not_found(f"member of {model}:", model, all_member_names(ix, models), ix, member)
    kinds = {h["kind"] for h in hits}
    print(f"# {model}.{member}  ({'method' if kinds == {'method'} else 'field ' + '/'.join(sorted(kinds - {'method'}))})")
    print("base first; each later one wraps the one above (super() goes up this list)")
    for h in hits:
        via = f"  (via {h['model']})" if h["model"] != model else ""
        loc = ix.rel(h['file']) + (f":{h['line']}" if h["file"] else "")
        print(f"{h['kind']:<10} {h['module']:<28} {loc}{via}")
        print(f"           {h['code'][:300]}")
    if len({h["module"] for h in hits}) < len(hits):
        print("note: same module listed twice = order follows that module's models/__init__.py imports")
    if kinds != {"method"}:
        eff = effective(ix, hits, member)
        if eff:
            print(f"effective (all definitions merged, ORM defaults applied): {eff}")
        for line in sql_constraints(ix, model, member):
            print(line)


def cmd_list(ix, model, want_fields, extra=()):
    if not own_classes(ix, model):
        not_found("model", model, model_names(ix), ix)
    models = chain_models(ix, model)
    marks = ",".join("?" * len(models))
    rows = ix.q(f"""select m.name, m.kind, c.module, c.model from members m join classes c on c.id=m.class_id
                    join active a using(root, module) where c.model in ({marks})
                    order by c.model=?, a.depth""", models + [model])
    last = {}
    for name, kind, mod, origin in rows:
        if (kind == "method") != want_fields:
            last[name] = (kind if want_fields else "", mod, origin)
    if want_fields:   # magic fields every model has (id, create_date, ...) unless overridden
        for qual, kind in ix.q("select qual, kind from pydefs where module=? and qual like ? and kind like 'field:%'",
                               (FRAMEWORK, ROOT_CLASS + ".%")):
            last.setdefault(qual.split(".", 1)[1], (kind[6:], FRAMEWORK, ROOT_CLASS))
    # grouped per module, one line each (a padded table is 23 kB for sale.order fields, 85 kB for methods);
    # a word filters, and inherited methods (BaseModel, mixins) are counted unless asked for
    word = next((x for x in extra if not x.startswith("--")), "")
    groups, hidden = {}, {}
    for name in sorted(last):
        kind, mod, origin = last[name]
        if word and word not in name:
            continue
        if not want_fields and origin != model and not word and "--all" not in extra:
            hidden[origin] = hidden.get(origin, 0) + 1
            continue
        groups.setdefault((mod, origin), []).append(f"{name} {kind}".strip())
    for (mod, origin), names in sorted(groups.items(), key=lambda g: (g[0][1] != model, g[0])):
        print(f"{mod}" + (f" (via {origin})" if origin != model else "") + ": " + ", ".join(names))
    if hidden:
        print("inherited, not listed (add a word to filter, or --all): "
              + ", ".join(f"{n} from {o}" for o, n in sorted(hidden.items(), key=lambda h: -h[1])))


def cmd_views(ix, model):
    rows = ix.q("""select r.xid, r.inherit, r.file, r.line, a.depth from records r join active a using(root, module)
                   where r.view_model=? order by r.inherit is not null, a.depth, r.xid""", (model,))
    if not rows:
        not_found("views for model", model, {r[0] for r in ix.q("select distinct view_model from records where view_model is not null")})
    for xid, inherit, file, line, _d in rows:
        print(f"{xid:<60} {ix.rel(file)}:{line}" + (f"  inherits {inherit}" if inherit else ""))


def cmd_xmlid(ix, xid):
    rows = ix.q("select r.file, r.line from records r join active a using(root, module) where r.xid=?", (xid,))
    if not rows:
        not_found("xml id", xid, {r[0] for r in ix.q("select xid from records")}, ix)
    for file, line in rows:
        print(f"{ix.rel(file)}:{line}")


def cmd_grep(ix, text, also=()):
    names = sorted(x for x in model_names(ix) if text in x and all(a in x for a in also))
    for m in names:
        print(m)
    if names:
        return
    # no model name holds it: the text in the code of the active modules (our hints send `where --grep "def x"` or a
    # css class here; an empty answer sent agents back to grep -r over the whole source)
    lines = code_lines(ix, text, also)
    if not lines:
        print(f"NOT FOUND: no model name and no line of the active modules' code contains {' + '.join(map(repr, (text, *also)))}")
        sys.exit(1)
    print(f"no model name contains {text!r}; " + lines[0])
    print("\n".join(lines[1:]))


def code_lines(ix, text, also=(), every=False):
    """[header, line, ...] of the active modules' code holding text (and every word of also), or []. The project's
    own lines come first, then examples spread over many modules (30 lines of one app sent an agent to grep -r for
    more variety). every: the examples come from every module of the checkout, installed or not."""
    import subprocess
    mods = {os.path.join(r, m): project.is_core(r, ix.src) for r, m in ix.q("select root, module from active")
            if os.path.isdir(os.path.join(r, m))}
    if every:
        mods.update({d: True for r in ix.roots if project.is_core(r, ix.src) for d in project.module_dirs(r)})
    out = subprocess.run(["grep", "-rnF", "--include=*.py", "--include=*.xml", "--include=*.js",
                          "--include=*.scss", "--include=*.csv", "--", text, *sorted(mods)], capture_output=True,
                         text=True).stdout.splitlines()
    out = [ln for ln in out if all(a in ln.split(":", 2)[-1] for a in also)]
    if not out:
        return []
    def mod_of(line):
        f = line.split(":", 1)[0]
        return next((d for d in mods if f.startswith(d + os.sep)), "")
    own = [ln for ln in out if not mods.get(mod_of(ln), True)]
    per, core = {}, []
    for ln in out:
        if mods.get(mod_of(ln), True) and per.setdefault(mod_of(ln), 0) < 2:
            per[mod_of(ln)] += 1
            core.append(ln)
    shown = own[:15] + core[:30 - min(len(own), 15)]
    head = (f"{len(out)} lines of code do, in {len({mod_of(ln) for ln in out})} modules"
            + (f" (the project's {len(own)} first, then at most 2 per module)" if own else " (at most 2 per module)")
            + ("; add words to narrow it" if len(out) > len(shown) else "") + ":")
    return [head] + ["  " + (ln[len(ix.src) + 1:] if ix.src and ln.startswith(ix.src + os.sep) else ln) for ln in shown]


def run(ix, args):
    if not args:
        raise SystemExit("usage: odoo-agent where <model> [member | --fields | --methods | --views] | --xmlid <id> | --grep <text>")
    if args[0] == "--xmlid":
        return cmd_xmlid(ix, args[1])
    if args[0] == "--grep":
        return cmd_grep(ix, args[1], args[2:])
    if len(args) == 1:                                 # a SCSS / CSS variable, a CSS class, a static file
        from .cmd_where_ui import run as ui_where
        code = ui_where(ix, args[0])
        if code is not None:
            return code
    if len(args) == 1:
        return cmd_model(ix, args[0])
    if args[1] in ("--fields", "--methods"):
        return cmd_list(ix, args[0], args[1] == "--fields", args[2:])
    if args[1] == "--views":
        return cmd_views(ix, args[0])
    names = [m.strip() for m in args[1].split(",") if m.strip()]
    if len(names) > 1 and not own_classes(ix, args[0]):
        # the model itself is missing: one answer, not one per member (repair.fee with 5 members said it 5 times)
        _xmlid_instead(ix, args[0])
        not_found("model", args[0], model_names(ix), ix)
    if len(names) > 1:                                # several members in ONE call, not one call each
        codes = []
        for i, m in enumerate(names):
            if i:
                print()
            try:
                codes.append(cmd_member(ix, args[0], m) or 0)
            except SystemExit as e:                   # NOT FOUND ends one member, not the others
                if e.code and not isinstance(e.code, int):
                    print(e.code)
                codes.append(e.code if isinstance(e.code, int) else 1)
        return max(codes)
    return cmd_member(ix, args[0], args[1])


# ── what the field definitions imply (ORM defaults) and the SQL constraints on it ──

def _kwargs(code):
    import ast
    try:
        call = ast.parse(code.split("#")[0].strip()).body[0].value
    except (SyntaxError, IndexError, AttributeError):
        return {}
    out = {}
    for k in getattr(call, "keywords", []):
        try:
            out[k.arg] = ast.literal_eval(k.value)
        except ValueError:
            out[k.arg] = True                      # a lambda / name: set, value not literal
    return out


def orm_line(src, after, needle):
    """file:line of the ORM rule (first `needle` line after `after`) in THIS checkout's framework source."""
    import glob
    import os
    for f in sorted(glob.glob(os.path.join(src or "", "odoo", "fields.py")) + glob.glob(os.path.join(src or "", "odoo", "orm", "fields*.py"))):
        lines = open(f, encoding="utf-8", errors="ignore").read().splitlines()
        start = next((i for i, ln in enumerate(lines) if after in ln), None)
        if start is not None:
            for i in range(start, min(start + 40, len(lines))):
                if needle in lines[i]:
                    return f"{os.path.relpath(f, src)}:{i + 1}"
    return None


def effective(ix, hits, name):
    """'copy=False (company_dependent, odoo/fields.py:468); not stored; readonly' from the merged definitions."""
    attrs, ftype = {}, None
    for h in hits:
        if h["kind"] != "method":
            attrs.update(_kwargs(h["code"] or ""))
            ftype = ftype or h["kind"]
    if not ftype:
        return ""
    computed, related = bool(attrs.get("compute")), bool(attrs.get("related"))
    store = attrs.get("store", not (computed or related))
    why = None
    if "copy" in attrs:
        copy, why = bool(attrs["copy"]), "set explicitly"
    elif attrs.get("company_dependent"):
        copy, why = False, "company_dependent: " + (orm_line(ix.src, "if attrs.get('company_dependent')", "attrs['copy']") or "ORM default")
    elif related:
        copy, why = False, "related: " + (orm_line(ix.src, "if attrs.get('related')", "attrs['copy']") or "ORM default")
    elif computed and not (store and attrs.get("readonly") is False):
        copy, why = False, "computed: " + (orm_line(ix.src, "if attrs.get('compute')", "attrs['copy']") or "ORM default")
    elif ftype == "One2many":
        copy, why = False, "One2many: " + (orm_line(ix.src, "o2m are not copied by default", "o2m") or "ORM default")
    elif name == "state":
        copy, why = False, "a field named state: " + (orm_line(ix.src, "if name == 'state'", "attrs['copy']") or "ORM default")
    else:
        copy = True
    out = [f"copy={copy}" + (f" ({why})" if why and why != "set explicitly" else "")]
    if not store:
        out.append("NOT stored" + ("" if related or attrs.get("search") else ": not searchable, not usable in _order"))
    if (computed and not attrs.get("inverse") or related) and attrs.get("readonly") is not False:
        out.append("readonly")
    if attrs.get("company_dependent"):
        out.append("company_dependent (one value per company)")
    return "; ".join(out)


@__import__('odoo_agent.disk_cache', fromlist=['x']).file_memo       # thousands of parses (seconds) per edit without it
def _file_constraints(file):
    """{class line: [(name, sql, message, line)]}: the SQL constraints of every class of one file (18: _sql_constraints,
    19+: models.Constraint)."""
    import ast
    try:
        tree = ast.parse(open(file, encoding="utf-8", errors="ignore").read())
    except (OSError, SyntaxError, ValueError):
        return {}
    out = {}
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        found = []
        for st in cls.body:
            if not (isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name)):
                continue
            tgt, val = st.targets[0].id, st.value
            if tgt == "_sql_constraints" and isinstance(val, (ast.List, ast.Tuple)):
                for e in val.elts:
                    parts = [x.value for x in getattr(e, "elts", []) if isinstance(x, ast.Constant)]
                    if len(parts) >= 2:
                        found.append((parts[0], parts[1], parts[2] if len(parts) > 2 else "", e.lineno))
            elif isinstance(val, ast.Call) and getattr(val.func, "attr", getattr(val.func, "id", "")) == "Constraint":
                parts = [x.value for x in val.args if isinstance(x, ast.Constant)]
                if parts:
                    found.append((tgt.lstrip("_"), parts[0], parts[1] if len(parts) > 1 else "", st.lineno))
        if found:
            out[cls.lineno] = found
    return out


def sql_constraints(ix, model, field):
    """SQL constraints of the model (18: _sql_constraints, 19+: models.Constraint) whose SQL mentions the field."""
    out, seen = [], set()
    for _id, mod, _k, _p, file, line, end, _d in own_classes(ix, model):
        if not file or not file.endswith(".py"):
            continue
        for cname, sql, msg, ln in _file_constraints(file).get(line, []):
            if re.search(rf"\b{re.escape(field)}\b", sql) and cname not in seen:
                seen.add(cname)
                out.append(f"   {cname}: {' '.join(sql.split())}" + (f"  \"{msg}\"" if msg else "")
                           + f"   [{mod}] {ix.rel(file)}:{ln}")
    return [f"SQL constraints on {field} (the database rejects violating rows):"] + out if out else []


# `show hr.employee._order` must not answer NOT FOUND or 'it belongs to res.partner':
# class attributes (_order, _rec_name, _inherit, ...) are not indexed members; read them from the class bodies
def print_class_attr(ix, model, name):
    """Print every `name = ...` in the class bodies of model, in load order; True when one was found."""
    if not name.startswith("_"):
        return False
    rows = ix.q("""select c.module, c.file, c.line, c.end from classes c join active a using(root, module)
                   where c.model = ? order by c.id""", (model,))
    found = []
    for module, file, start, end in rows:
        try:
            lines = open(file, encoding="utf-8", errors="ignore").read().split("\n")[start - 1:end]
        except OSError:
            continue
        body = [ln for ln in lines[1:] if ln.strip()]
        indent = min((len(ln) - len(ln.lstrip()) for ln in body), default=4)
        for i, ln in enumerate(lines):
            if re.match(rf"^ {{{indent}}}{re.escape(name)}\s*=", ln):
                found.append((module, file, start + i, ln.strip()))
    if not found:
        return False
    print(f"# {model}.{name}  (class attribute: {len(found)} assignment(s), load order; the LAST one wins)")
    for module, file, line, code in found:
        print(f"  {module:<28} {ix.rel(file)}:{line}  {code[:200]}")
    if name == "_order" and not re.search(r"\bid\b", found[-1][3]):
        print("  ! no unique tiebreaker (id) in the order that wins: records with equal values come back in any "
              "order (search(limit=1), the first of a list, a 'random' result)")
    return True
