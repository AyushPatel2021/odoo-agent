"""`error`: from an error message or traceback to the code and the value that is wrong.

  odoo-agent error "<traceback or message>" [model.method ...]   (model.method = where the action starts)
    every frame of the traceback mapped to the unit (method) in THIS checkout, project frames marked;
    "Expected singleton: X()" / "X(1, 2)": the relational fields to X used on that path (the frames, or the methods
    you name), with how each gets its value, so the one that is EMPTY (or holds several records) stands out.
"""
import os
import re

from . import project
from .cmd_outline import units_in_file

FRAME = re.compile(r'File "([^"]+)", line (\d+), in (<?\w+>?)')   # <module>: import-time frames
SINGLETON = re.compile(r"Expected singleton:\s*([\w.]+)\(([^)]*)\)")
ATTR = re.compile(r"\.([a-z_][a-z0-9_]*)\b")


def local_file(ix, path):
    """A traceback path from any machine -> the same file in this checkout (matched on its addons-relative tail)."""
    if os.path.isfile(path):
        return path
    parts = path.replace("\\", "/").split("/")
    for i in range(len(parts) - 1, 0, -1):
        if parts[i - 1] in ("addons", "odoo") or os.path.isdir(os.path.join(ix.src or "", *parts[i - 1:i])):
            tail = os.path.join(*parts[i:])
            for root in list(ix.roots) + [os.path.join(ix.src or "", "odoo")]:
                cand = os.path.join(root, tail)
                if os.path.isfile(cand):
                    return cand
    return None


def unit_at(path, line):
    best = None
    for u in units_in_file(path):
        if u["start"] <= line <= u["end"] and (best is None or u["start"] >= best["start"]):
            best = u
    return best


def suspects(ix, model, bodies, owners):
    """Relational fields to `model` used in these code bodies, ON the models of this path, with how each gets its
    value (compute / related = empty while its source is empty)."""
    from .cmd_where import chain_models, member_hits
    names = {n for body in bodies for n in ATTR.findall(body)}
    owners = {m for o in owners for m in chain_models(ix, o)}
    if not names or not owners:
        return []
    marks = ",".join("?" * len(names))
    rows = ix.q(f"""select c.model, m.name, m.code, c.module from members m join classes c on c.id = m.class_id
                    join active a using(root, module) where m.name in ({marks}) and m.kind = 'Many2one'
                    and (m.code like ? or m.code like ?)""", list(names) + [f"%'{model}'%", f'%"{model}"%'])
    out, seen = [], set()
    for owner, name, code, mod in rows:
        key = (owner, name)
        if key in seen or owner not in owners:
            continue
        seen.add(key)
        how = ("computed" if "compute=" in code else "related" if "related=" in code else "stored, set by the user or code")
        src = ""
        comp = re.search(r"compute=['\"](\w+)['\"]", code)
        if comp:   # where the value comes from: the compute's @api.depends
            sig = next((h["code"] for h in member_hits(ix, owner, comp.group(1))[0] if h["kind"] == "method"), "")
            dep = re.search(r"@api\.depends\(([^)]*)\)", sig or "")
            src = f"\n      value from {comp.group(1)}" + (f", depends on {dep.group(1)}" if dep else "")
        out.append((how != "stored, set by the user or code", f"{owner}.{name} ({how}) [{mod}]: {code[:140]}{src}"))
    return [t for _r, t in sorted(out, key=lambda x: not x[0])]


CALLSITE = re.compile(r"\.([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*)\(")


def reach(ix, starts, depth=3, limit=80):
    """Methods reached from the starting methods (calls, any depth <= 3) PLUS every compute method of the models
    they touch: a recompute runs without a visible call (closing writes lines -> _compute_is_complete)."""
    from .cmd_trace import calls_of, interesting
    from .types import Types
    types, seen, todo, out, models = Types(ix), set(), [(s, 0) for s in starts], [], set()
    while todo and len(out) < limit:
        target, d = todo.pop(0)
        model, _, meth = target.rpartition(".")
        if (model, meth) in seen:
            continue
        seen.add((model, meth))
        hits = interesting(ix, model, meth) or []
        for h in hits:
            out.append((model, meth, h))
            models.add(model)
            if d < depth:
                todo += [(f"{t}.{m}", d + 1) for t, m, _l in calls_of(ix, types, model, h) if t != "super"]
    for model in models:   # computes of the touched models
        for name, code in ix.q("""select m.name, m.code from members m join classes c on c.id = m.class_id
                                  join active a using(root, module) where c.model = ? and m.kind != 'method'
                                  and m.code like '%compute=%'""", (model,)):
            comp = re.search(r"compute=['\"](\w+)['\"]", code or "")
            if comp and (model, comp.group(1)) not in seen:
                seen.add((model, comp.group(1)))
                out += [(model, comp.group(1), h) for h in (interesting(ix, model, comp.group(1)) or [])]
    return out


def all_paths(ix, model, field):
    """Every way the field gets its value, each followed to its source: [('company_id', ['company_id','journal_id','line_ids']), ...]."""
    from .cmd_where import member_hits
    defs = [h for h in member_hits(ix, model, field)[0] if h["kind"] != "method"]
    code = " ".join(h["code"] or "" for h in defs)
    firsts = []
    rel = re.search(r"related=['\"]([\w.]+)['\"]", code)
    if rel:
        firsts.append(rel.group(1).split(".")[0])
    comp = re.search(r"compute=['\"](\w+)['\"]", code)
    if comp:
        sig = next((h["code"] for h in member_hits(ix, model, comp.group(1))[0] if h["kind"] == "method"), "") or ""
        dep = re.search(r"@api\.depends\(([^)]*)\)", sig)
        if dep:
            firsts += [p.split(".")[0] for p in re.findall(r"['\"]([\w.]+)['\"]", dep.group(1))]
    out = []
    for f in dict.fromkeys(firsts):
        if f != field:
            out.append((f, empty_reason(ix, model, f)))
    return out


def empty_reason(ix, model, field, depth=0, seen=None):
    """Follow where a computed / related field gets its value. If the chain ends at a list of records (x2many),
    the field is EMPTY whenever that list is: say so ("currency_id <- journal_id <- line_ids")."""
    from .cmd_where import member_hits
    seen = seen or set()
    if depth > 3 or (model, field) in seen:
        return None
    seen.add((model, field))
    defs = [h for h in member_hits(ix, model, field)[0] if h["kind"] != "method"]
    if not defs:
        return None
    if defs[0]["kind"] in ("One2many", "Many2many"):
        return [field]
    code = " ".join(h["code"] or "" for h in defs)
    paths = []
    rel = re.search(r"related=['\"]([\w.]+)['\"]", code)
    if rel:
        paths.append(rel.group(1))
    comp = re.search(r"compute=['\"](\w+)['\"]", code)
    if comp:
        sig = next((h["code"] for h in member_hits(ix, model, comp.group(1))[0] if h["kind"] == "method"), "") or ""
        dep = re.search(r"@api\.depends\(([^)]*)\)", sig)
        if dep:
            paths += re.findall(r"['\"]([\w.]+)['\"]", dep.group(1))
    for path in paths:
        first = path.split(".")[0]
        if first == field:
            continue
        chain = empty_reason(ix, model, first, depth + 1, seen)
        if chain:
            return [field] + chain
    return None


def call_sites(ix, singleton, reached):
    """Lines in the reached code that call a method on a field pointing to the singleton's model."""
    from .cmd_where import member_hits
    sites = []
    for model, meth, h in reached:
        lines = open(h["file"], encoding="utf-8", errors="ignore").read().split("\n")[h["start"] - 1:h["end"]]
        for i, text in enumerate(lines, h["start"]):
            for field, called in CALLSITE.findall(text):
                defs = [x for x in member_hits(ix, model, field)[0] if x["kind"] == "Many2one" and
                        re.search(rf"['\"]{re.escape(singleton)}['\"]", x["code"] or "")]
                if not defs:   # the field may sit on a related record: accept any Many2one of that name to the model
                    defs = [x for x in ix.q("""select c.model, m.code from members m join classes c on c.id = m.class_id
                                               where m.name = ? and m.kind = 'Many2one' and m.code like ?""",
                                            (field, f"%{singleton}%"))]
                if defs:
                    code = defs[-1]["code"] if isinstance(defs[-1], dict) else defs[-1][1]
                    empty = "compute=" in (code or "") or "related=" in (code or "")
                    chain = empty_reason(ix, model, field) if empty else None
                    rank = 0 if chain else (1 if empty else 2)
                    why = (f"   <- EMPTY whenever {model} has no {chain[-1]}: {' <- '.join(chain)}" if chain else
                           "   <- computed/related: empty until its source is set" if empty else "")
                    sites.append((rank, f"{ix.rel(h['file'])}:{i}  {model}.{meth}: {text.strip()[:100]}{why}"))
    return [t for _k, t in sorted(set(sites))]


def older_diff(ix, target):
    """The previous major version of the suspect method, if that checkout is on disk: WHY it fails now."""
    import contextlib
    import io
    from . import cmd_compare
    try:
        mine = int(project.odoo_version(ix.src).split(".")[0])
    except (ValueError, AttributeError):
        return ""
    if not os.path.isfile(os.path.join(os.path.expanduser(f"~/workspace/odoo{mine - 1}"), "odoo-bin")):
        return ""
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            cmd_compare.run(ix.src, project.find_card(os.getcwd()), [str(mine - 1), ix.src, target])
    except (SystemExit, Exception):  # noqa: BLE001  (a missing older checkout must not break the answer)
        return ""
    diff = [ln for ln in buf.getvalue().splitlines() if ln.lstrip().startswith(("-", "+", "@@")) and not ln.lstrip().startswith(("---", "+++"))]
    return (f"\nhow {target} changed since Odoo {mine - 1} (why it breaks NOW):\n" + "\n".join(diff[:12])) if diff else ""


ARCHIVE = re.compile(r"\.action_archive\(|\.toggle_active\(|['\"]active['\"]\s*:\s*False|\.active\s*=\s*False")


def archived_then_read(ix, singleton, reached):
    """Second general way a value goes EMPTY: records of the error's model are ARCHIVED on this path, and code that
    runs afterwards reads them back through a relation, which skips archived records (active_test)."""
    from .cmd_where import member_hits
    if not [h for h in member_hits(ix, singleton, "active")[0] if h["kind"] == "Boolean"]:
        return [], []
    archives, reads = [], []
    for model, meth, h in reached:
        lines = open(h["file"], encoding="utf-8", errors="ignore").read().split("\n")[h["start"] - 1:h["end"]]
        for i, text in enumerate(lines, h["start"]):
            if ARCHIVE.search(text):
                archives.append(f"{ix.rel(h['file'])}:{i}  {model}.{meth}: {text.strip()[:100]}")
            for field in ATTR.findall(text):
                for x in member_hits(ix, model, field)[0]:
                    if x["kind"] in ("Many2one", "One2many", "Many2many") and re.search(rf"['\"]{re.escape(singleton)}['\"]", x["code"] or ""):
                        # most telling first: ANOTHER model's list of these records (a wizard's / parent's x2many)
                        rank = (model == singleton) * 2 + (x["kind"] == "Many2one")
                        reads.append((rank, f"{ix.rel(h['file'])}:{i}  {model}.{meth} reads {field} ({x['kind']}): {text.strip()[:90]}"))
                        break
    return archives, [r for _k, r in sorted(set(reads))]


def dropped_at_create(ix, model, key):
    """ORM rule (models.py create): a value passed for a COMPUTED field is kept only if the field is editable
    (readonly=False / inverse) or precompute; otherwise it is recomputed and the passed value is lost."""
    from .cmd_where import member_hits
    defs = [h for h in member_hits(ix, model, key)[0] if h["kind"] != "method"]
    code = " ".join(h["code"] or "" for h in defs)
    if "compute=" not in code:
        return None
    if re.search(r"readonly\s*=\s*False|inverse=|precompute\s*=\s*True", code):
        return None
    comp = re.search(r"compute=['\"](\w+)['\"]", code).group(1)
    sig = next((h["code"] for h in member_hits(ix, model, comp)[0] if h["kind"] == "method"), "") or ""
    dep = re.search(r"@api\.depends\(([^)]*)\)", sig)
    return f"recomputed by {comp}" + (f" from {dep.group(1)}" if dep else "")


def stale_reads(ix, model, method):
    """General ORM trap: a compute that READS a computed field missing from its own @api.depends. Recomputes are only
    ordered by declared dependencies, so it can run while that field is not recomputed yet (stale / EMPTY), e.g.
    right after a new line is added: an 'if there are no lines' shortcut does not protect it."""
    from .cmd_where import member_hits
    out = []
    for h in member_hits(ix, model, method)[0]:
        if h["kind"] != "method" or not h["file"]:
            continue
        body = "\n".join(open(h["file"], encoding="utf-8", errors="ignore").read().split("\n")[h["start"] - 1:h["end"]])
        dep = re.search(r"@api\.depends\(([^)]*)\)", body)
        declared = {p.split(".")[0] for p in re.findall(r"['\"]([\w.]+)['\"]", dep.group(1))} if dep else set()
        loopvar = re.search(r"for (\w+) in self", body)
        var = loopvar.group(1) if loopvar else "self"
        assigned = set(re.findall(rf"\b{var}\.(\w+)\s*=(?!=)", body))      # what this compute WRITES
        for field in dict.fromkeys(re.findall(rf"\b{var}\.(\w+)", body)):
            if field in declared or field in assigned:
                continue
            fdefs = [x for x in member_hits(ix, model, field)[0] if x["kind"] != "method"]
            if fdefs and any("compute=" in (x["code"] or "") or "related=" in (x["code"] or "") for x in fdefs):
                out.append(f"  {ix.rel(h['file'])}:{h['start']}  {model}.{method} reads {var}.{field} (computed) but its "
                           f"@api.depends({', '.join(sorted(declared)) or 'nothing'}) does not include {field}: the ORM may run "
                           f"{method} BEFORE {field} is recomputed, so {field} can still be EMPTY even when the record already "
                           "has lines (a 'no lines' shortcut does not protect it); adding it to depends orders the recompute")
    return out


def new_since_previous(ix, path, model):
    """Is this creation NEW in this version? The same file of the previous major version never creates `model`."""
    try:
        mine = int(project.odoo_version(ix.src).split(".")[0])
    except (ValueError, AttributeError):
        return ""
    older_root = os.path.expanduser(f"~/workspace/odoo{mine - 1}")
    rel = os.path.relpath(path, ix.src) if ix.src and path.startswith(ix.src) else None
    if not rel or not os.path.isfile(os.path.join(older_root, "odoo-bin")):
        return ""
    older = os.path.join(older_root, rel)
    if not os.path.isfile(older):
        return f"NEW since Odoo {mine - 1}: this file does not exist there"
    text = open(older, encoding="utf-8", errors="ignore").read()
    if not re.search(rf"\[['\"]{re.escape(model)}['\"]\](?:\.\w+\(\))*\.create\(", text):
        return (f"NEW since Odoo {mine - 1}: in {mine - 1} this file never creates {model} records, so this creation "
                f"(and its empty start) is a {mine}.0 change: say so when comparing versions")
    return ""


def origin(ix, model, reached):
    """Where records of `model` are created on this path (else in the same files), with each passed value that the
    ORM DROPS because the field is computed and not editable."""
    files = {h["file"] for _m, _f, h in reached}
    pat = re.compile(rf"\[['\"]{re.escape(model)}['\"]\](?:\.\w+\(\))*\.create\(")
    out = []
    for f in sorted(files):
        lines = open(f, encoding="utf-8", errors="ignore").read().split("\n")
        for i, text in enumerate(lines):
            if pat.search(text):
                block = "\n".join(lines[i:i + 12])
                keys = list(dict.fromkeys(re.findall(r"['\"](\w+)['\"]\s*:", block.split("})")[0])))
                dropped = [(k, dropped_at_create(ix, model, k)) for k in keys]
                out.append(f"  {ix.rel(f)}:{i + 1}  {text.strip()[:110]}  (keys: {', '.join(keys) or '?'})")
                newness = new_since_previous(ix, f, model)
                if newness:
                    out.append(f"      {newness}")
                out += [f"      {k} passed here is DROPPED: computed and not editable, {why}" for k, why in dropped if why]
                indent = len(text) - len(text.lstrip())
                for j in range(i + 1, min(i + 40, len(lines))):
                    t = lines[j]
                    if t.strip() and len(t) - len(t.lstrip()) < indent - 4:
                        break                       # left the block that created the record
                    if re.match(r"\s*(if|elif)\s", t):
                        cond = re.sub(r'^(if|elif)\s+', '', t.strip()).rstrip(':')
                        out.append(f"      then, only IF {cond} ({ix.rel(f)}:{j + 1}): when that is false, "
                                   "nothing is added to the new record: that is the precondition to state")
                        for name in dict.fromkeys(re.findall(r"\b([a-z_]\w*)\b", cond)):
                            for k in range(j - 1, max(i - 25, -1), -1):
                                m2 = re.match(rf"\s*{re.escape(name)}\s*=(?!=)\s*(.+)", lines[k])
                                if m2:
                                    out.append(f"        where {name} = {m2.group(1).strip()[:90]} ({ix.rel(f)}:{k + 1})")
                                    out.append(f"        => the new record stays EMPTY exactly when {name} is zero / empty (e.g. "
                                               f"{m2.group(1).strip()[:60]} gives 0): THAT is the failing case, state it in plain "
                                               "words as the precondition (not the opposite, non-zero case)")
                                    break
                        break
    return out


def guard_idiom(ix, model, field):
    """How this model's own code already handles an empty `field` (the idiomatic guard / fallback to reuse)."""
    from .cmd_where import own_classes
    pat = re.compile(rf"\.{re.escape(field)}\s+or\s+|if not [\w.]*\.{re.escape(field)}\b|\.{re.escape(field)}\s+and\s+")
    out = []
    for row in own_classes(ix, model):
        f, start, end = row[4], row[5], row[6]
        lines = open(f, encoding="utf-8", errors="ignore").read().split("\n")[start - 1:end]
        out += [f"  {ix.rel(f)}:{n}  {t.strip()[:120]}" for n, t in enumerate(lines, start) if pat.search(t)]
    return out[:4]


def run(ix, args):
    if not args:
        raise SystemExit(__doc__)
    text, starts = args[0], args[1:]
    if stale_view_field(ix, text):
        return
    acc = ACCESS.search(text)
    if acc and not FRAME.search(text):
        return access_writes(ix, acc.group(1))
    frames = FRAME.findall(text)
    bodies, printed, owners = [], False, set()
    frame_starts = []   # module methods in the traceback: the walk below starts from them too
    if frames:
        print("# traceback frames in this checkout (last = where it broke)")
        for path, line, func in frames:
            local = local_file(ix, path)
            if not local:
                continue
            u = unit_at(local, int(line))
            if u and "." in u["name"]:
                owners.add(u["name"].rsplit(".", 1)[0])
                if f"{os.sep}addons{os.sep}" in local and f"{os.sep}odoo{os.sep}addons{os.sep}base{os.sep}" not in local:
                    frame_starts.append(u["name"])
            if u:
                lines = open(local, encoding="utf-8", errors="ignore").read().split("\n")[u["start"] - 1:u["end"]]
                bodies.append("\n".join(lines))
            framework = bool(ix.src) and local.startswith(os.path.join(ix.src, "odoo") + os.sep)
            root = next((r for r in ix.roots if local.startswith(r + os.sep)), "")
            proj = "" if framework or not root or project.is_core(root, ix.src) else "  <- project"
            print(f"  {ix.rel(local)}:{line}  {u['name'] if u else func}{proj}")
            printed = True
        if printed:
            print("  read one: odoo-agent show <path>:<line>")
    for target in starts:                     # methods the caller already suspects (e.g. from trace)
        from .cmd_where import member_hits
        model, _, meth = target.rpartition(".")
        owners.add(model)
        for h in member_hits(ix, model, meth)[0]:
            if h["kind"] == "method" and h["file"]:
                bodies.append("\n".join(open(h["file"], encoding="utf-8", errors="ignore").read().split("\n")[h["start"] - 1:h["end"]]))
    m = SINGLETON.search(text)
    starts = list(dict.fromkeys(starts + frame_starts))
    if m and starts:   # walk the path from the given entry methods / traceback frames, recomputes included
        reached = reach(ix, starts, limit=160)
        archives, reads = archived_then_read(ix, m.group(1), reached)
        if archives and reads:
            print(f"\n# MOST LIKELY: {m.group(1)} records are ARCHIVED on this path, then read back through a relation")
            print("archived here:")
            for line in archives[:4]:
                print(f"  {line}")
            print(f"read afterwards through a relation to {m.group(1)} (archived records are skipped, active_test, so "
                  "the read is EMPTY; reading with_context(active_test=False) AFTER the archive keeps them, while the "
                  "same context added after the field was already read does not):")
            for line in reads[:6]:
                print(f"  {line}")
            readers = sorted({re.search(r"  ([\w.]+)\.\w+ reads", x).group(1) for x in reads if re.search(r"  ([\w.]+)\.\w+ reads", x)})
            if len(readers) > 1:
                print(f"these {len(readers)} models read them back on this path, so a fix must cover each: {', '.join(readers)}")
        # 'Expected singleton: stock.move(7, 9)' must not get the EMPTY advice (that is the 0-record
        # case); with 2+ ids the question is which line demands one record and where the second one joined
        multi = len([x for x in m.group(2).split(",") if x.strip()]) >= 2
        if multi:
            ones = []
            for model, meth, h in reached:
                if not h.get("file"):
                    continue
                src = open(h["file"], encoding="utf-8", errors="ignore").read().split("\n")
                for i in range(h["start"] - 1, min(h["end"], len(src))):
                    one = re.search(r"(\w+)\.ensure_one\(\)", src[i])
                    if one and (one.group(1) != "self" or model == m.group(1)):
                        ones.append(f"  {project.rel(h['file'], getattr(ix, 'src', None))}:{i + 1}  "
                                    f"{model}.{meth}: {src[i].strip()[:100]}")
            print(f"\n# {m.group(1)}({m.group(2).strip()}): TWO OR MORE records where the code wants one. Not an empty "
                  "value: find (1) the line that demands one record, (2) where the second record joined the set")
            if ones:
                print("lines on this path that demand ONE record (overrides in other modules included):")
                print("\n".join(list(dict.fromkeys(ones))[:10]))
            print("then: which step made the second record (a copy / split / new line instead of updating the first), "
                  "and why it was not merged into the first (odoo_writers on the fields that decide it)")
        sites = [] if multi else call_sites(ix, m.group(1), reached)
        if sites:
            strong = [x for x in sites if "EMPTY whenever" in x]
            print(f"\n# calls on a {m.group(1)} field in the code that runs from {', '.join(starts)} (incl. recomputes)")
            if strong:
                print(f"MOST LIKELY ({len(strong)}): the value comes from a list of records, so it is EMPTY when that "
                      "list is empty (e.g. a session/statement with no lines, cash count 0, nothing ordered):")
                for line in strong[:5]:
                    print(f"  {line}")
                top = re.search(r"  ([\w.]+)\.(\w+): .*?<- EMPTY whenever ([\w.]+) has no (\w+): (\w+)", strong[0])
                if top:
                    tmodel, tmeth, smodel, _lst, sfield = top.groups()
                    print(f"\nevery source of {smodel}.{sfield} (all of them must be empty for the error):")
                    for f, chain in all_paths(ix, smodel, sfield):
                        print(f"  {sfield} <- {f}: " + (" <- ".join(chain) + "  => EMPTY too" if chain else "can be set independently"))
                    stale = stale_reads(ix, tmodel, tmeth)
                    if stale:
                        print("\nORDER TRAP (why a guard like 'no lines -> skip' does not save it):")
                        print("\n".join(stale[:3]))
                    print(f"\nCHECKLIST before you pick any other cause: (1) can {smodel} have no {_lst} at this moment, OR have {_lst} "
                          f"while {sfield} is not recomputed yet (see ORDER TRAP)? "
                          f"(2) then {sfield} is empty through every source above; (3) {tmeth} runs on it (recompute or call). "
                          "To reject this suspect, name the step that is false and cite the code that makes it false.")
                    older = older_diff(ix, f"{tmodel}.{tmeth}")
                    if older:
                        print(older)
                        print("scope: this line differs from the previous Odoo version, so say which versions the bug affects "
                              "(likely only this one) and what changed")
                    made = origin(ix, smodel, reached)
                    if made:
                        print(f"\nwhere {smodel} records are created (with the values passed):")
                        print("\n".join(made[:14]))
                        rule = None
                        for rel in ("odoo/orm/models.py", "odoo/models.py"):
                            f = os.path.join(ix.src or "", rel)
                            if os.path.isfile(f):
                                src_lines = open(f, encoding="utf-8", errors="ignore").read().split("\n")
                                n = next((i for i, t in enumerate(src_lines) if "protect editable computed fields" in t), None)
                                if n is not None:
                                    rule = f"{rel}:{n + 1}-{n + 3}"
                                    break
                        if rule and any("DROPPED" in x for x in made):
                            print(f"      (ORM rule: {rule}: only editable or precomputed computed fields keep a create value)")
                    idiom = guard_idiom(ix, smodel, sfield)
                    if idiom:
                        print(f"\nhow {smodel}'s own code already handles an empty {sfield} (reuse this pattern in the fix):")
                        print("\n".join(idiom))
            rest = [x for x in sites if x not in strong]
            if rest:
                print(f"less likely ({len(rest)}), first {min(5, len(rest))}:")
                for line in rest[:5]:
                    print(f"  {line}")
    if m:
        model, inside = m.group(1), m.group(2).strip()
        what = "an EMPTY" if not inside else "SEVERAL"
        print(f"\n# 'Expected singleton: {model}({inside})': code that needs exactly one {model} got {what} recordset")
        found = suspects(ix, model, bodies, owners)
        if found:
            print(f"{model} fields used on this path (computed / related ones first: they are empty when their source is):")
            for line in found[:10]:
                print(f"  {line}")
        elif not bodies:
            print("no frames or methods given: pass the traceback, or the methods on the path "
                  "(odoo-agent error \"<msg>\" model.method ...); odoo-agent trace <model.method> finds them")
        if what != "SEVERAL":                         # the empty-source question is for the 0-record case only
            print("then ask, for each: is its source set at this moment? (no lines yet, no journal yet, archived record, "
                  "onchange not run, multi-company)")
    if not frames and not m and js_error(ix, text):
        return
    if not frames and not m:
        print("no traceback frames and no known error pattern: paste the full traceback")


# an AccessError message with no traceback ("not allowed to modify ... records
# (product.product)"): list the code that writes that model's fields, with or without sudo, in the installed modules
ACCESS = re.compile(r"(?is)not allowed to (?:modify|create|delete|write|access|read)\b[^()]{0,120}\(\s*([a-z_]+(?:\.[a-z_0-9]+)+)\s*\)")


def access_writes(ix, model, cap=14):
    import subprocess
    fields = [n for (n,) in ix.q("""select distinct m.name from members m join classes c on c.id = m.class_id
                                    join active a using(root, module) where c.model = ? and m.kind != 'method'""", (model,))]
    # field names many models share (name, state, company_id) match everything: keep the ones few models have
    rare = [f for f in fields if ix.q("""select count(distinct c.model) from members m join classes c on c.id = m.class_id
                                         where m.name = ? and m.kind != 'method'""", (f,))[0][0] <= 3]
    print(f"# AccessError on {model}: the user may not change it. Code that writes its fields, with or without sudo "
          "(the ones WITHOUT sudo run with the user's rights):")
    if not rare:
        print("  no field of it is distinctive enough to search: look for create() / write() of that model")
        return
    paths = [p for p, _r, _n, _s in ix.paths]
    # every rare field, not the first 60 the database returns (a pull adding fields pushed qty_available out)
    pat = r"\.(" + "|".join(map(re.escape, rare)) + r")\s*(\+=|-=|=)[^=]|" + re.escape(model) + r"['\"]\]\S*\.(write|create)\("
    try:
        hits = subprocess.run(["grep", "-rnE", "--include=*.py", pat, *paths], capture_output=True, text=True,
                              timeout=30).stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired):
        hits = []
    hits = [h for h in hits if "/tests/" not in h]
    # writes that reach the model through a link to it (line.product_id....qty_available +=) are the cross-model ones
    # a user's flow runs; country localisations last
    links = {n for n, code in ix.q("""select distinct m.name, m.code from members m join classes c on c.id = m.class_id
                                      join active a using(root, module) where m.code like ?""", (f"%Many2one(%{model}%",))
             if re.search(rf"Many2one\(\s*(comodel_name\s*=\s*)?['\"]{re.escape(model)}['\"]", code or "")}
    lhs = lambda h: re.split(r"\s(?:\+|-)?=\s", h.split(":", 2)[-1], maxsplit=1)[0]
    via = lambda h: any(f".{l}." in lhs(h) for l in links)
    hits.sort(key=lambda h: (not via(h), "/l10n_" in h, "sudo()" in h))
    for h in hits[:cap]:
        f, n, code = h.split(":", 2)
        print(f"  {'sudo   ' if 'sudo()' in code else 'NO sudo'}  {ix.rel(f)}:{n}  {code.strip()[:110]}")
    if not hits:
        print("  no direct writes found: look for create() of that model, or a related / inverse field that writes it")
    print("then: which of these runs in the issue's steps as the user who got the error?")


# ── a browser (OWL / JS) error: its frames are in minified bundles (web.assets_web.min.js:768), which map to no file.
# "X is not defined" names a symbol: where it is defined (exported) and which files use it, the project's first,
# with whether each imports it. Seen: a vendor patch copied core code that used a constant without importing it ──

JS_UNDEFINED = re.compile(r"ReferenceError:\s*(\w+) is not defined")
JS_ERROR = re.compile(r"OwlError|ReferenceError|TypeError: Cannot read properties|is not a function|\.min\.js:\d+")


def js_error(ix, text):
    if not JS_ERROR.search(text):
        return False
    m = JS_UNDEFINED.search(text)
    print("# a browser (JS / OWL) error: its frames are in the bundled assets (*.min.js), not in source files")
    if not m:
        print("  the cause is the line after 'cause' / 'Caused by' in the browser console; for a symbol in it: "
              "odoo-agent where --grep <symbol> (or odoo_example <symbol>) finds where it is defined and used")
        return True
    name = m.group(1)
    from .cmd_where import code_lines
    defs = code_lines(ix, f"const {name}", (), every=True) or code_lines(ix, f"{name} =", (), every=True)
    print(f"'{name} is not defined': a file uses {name} without defining or importing it.")
    if len(defs) > 1:
        print("  defined:")
        print("\n".join(d for d in defs[1:6] if "export" in d or "const" in d) or "\n".join(defs[1:4]))
    uses = [ln for ln in code_lines(ix, name, (), every=False)[1:] if ".js:" in ln]
    if uses:
        print("  used in (the project's first): check each file imports it from where it is defined")
        print("\n".join(uses[:8]))
    return True



# "Field `x` does not exist" while validating a view: often NOT the module being installed but another module's view
# in the database, older than that module's code (its stored view still names a field the code removed). The model
# then rewrote arch_db by hand for 28 min; the answer is an upgrade of the stale module(s)
VIEW_FIELD = re.compile(r"Field [`'\"](\w+)[`'\"] does not exist")


def _code_names(ix, module, name):
    """True / False: the module's code on disk still names `name` (a .py / .xml file); None: module not on disk."""
    mod = next((m for r in ix.roots for m in project.module_dirs(r) if os.path.basename(m) == module), None)
    if not mod:
        return None
    word = re.compile(rf"\b{name}\b")
    for dp, _ds, fs in os.walk(mod):
        for f in fs:
            if f.endswith((".py", ".xml")) and word.search(open(os.path.join(dp, f), encoding="utf-8", errors="ignore").read()):
                return True
    return False


def stale_view_field(ix, text):
    m = VIEW_FIELD.search(text)
    # the backtick form is only raised by view validation (ir_ui_view.py, 'Field `%(name)s` does not exist'): a real
    # session pasted that one line, got "no known error pattern" and hand-edited views for 28 minutes
    if not m or "view" not in text.lower() and "`" not in m.group(0):
        return False
    name, db = m.group(1), getattr(ix, "db", None)
    print(f"# view validation: field `{name}` does not exist (a view, maybe of ANOTHER module, names it)")
    if not db:
        print("no project database (card db:): which stored view names it is unknown. Look with "
              f"odoo-agent query on ir.ui.view (arch_db contains {name}); never edit arch_db by hand")
        return True
    from . import live
    rows = live.psql(db, "select v.id, coalesce(d.module, '?'), v.model, v.name from ir_ui_view v left join "
                         "ir_model_data d on d.model = 'ir.ui.view' and d.res_id = v.id "
                         f"where v.arch_db::text ~ '\\m{name}\\M' order by v.id")
    if rows is None:
        print(f"cannot read database {db}")
        return True
    stale, current = {}, {}
    for line in filter(None, rows.split("\n")):
        vid, module, model, vname = (line.split("|") + ["", "", ""])[:4]
        has = _code_names(ix, module, name)
        (current if has else stale).setdefault(module, []).append(f"view {vid} {vname} ({model})"
                                                                + ("" if has is not None else ", module not on disk"))
    if not stale and not current:
        print(f"no stored view in {db} names `{name}`: the view being loaded names it; check that field's model and "
              "spelling in the module that is being installed")
        return True
    for module, views in stale.items():
        print(f"  {module}: {'; '.join(views)}  <- its code no longer names `{name}`")
    for module, views in current.items():
        print(f"  {module}: {'; '.join(views)}  (its code still names `{name}`: is the field's module installed?)")
    if stale:
        print(f"\nMOST LIKELY: in {db}, {', '.join(stale)} {'is' if len(stale) == 1 else 'are'} OLDER than the code "
              f"(the stored view still names `{name}`, the code on disk no longer does). Fix: upgrade "
              f"{'it' if len(stale) == 1 else 'them'} (ask the user first: it is their database): "
              f"odoo-bin -d {db} -u {','.join(sorted(stale))} --stop-after-init, then retry. Other views of those modules "
              "may be stale too (the -u brings them all). Never edit arch_db or ir_ui_view rows by hand.")
    return True
