"""`uses`: every place a field, method, model, xml id or JS symbol is used, with the unit it sits in and
how sure we are. grep (fast C) finds the lines; the index says what each line is inside."""
import collections
import json
import os
import re
import subprocess

from . import project
from .cmd_where import member_hits, model_names, not_found, own_classes
from .index import FRAMEWORK
from .types import SUPER, Types

CAP = 30          # lines per group unless --all
KIND_ORDER = {"python": 0, "button": 1, "view": 2, "js": 3, "py": 4, "xml": 4, "data": 6, "demo": 7}
INCLUDE = ["--include=*.py", "--include=*.xml", "--include=*.js", "--include=*.csv"]
SKIP_DIRS = ["--exclude-dir=i18n", "--exclude-dir=lib", "--exclude-dir=node_modules", "--exclude-dir=__pycache__",
             "--exclude-dir=.git", "--exclude-dir=migrations", "--exclude-dir=upgrades"]


def grep(ix, words):
    """(file, line, text) for whole-word fixed-string matches in every active module (+ the framework)."""
    core, proj = [], []
    for path, root, name, _s in ix.paths:
        p = path.rstrip(os.sep)
        if name == FRAMEWORK:
            core += [os.path.join(p, d) for d in sorted(os.listdir(p)) if d != "addons"]
        elif ix.q("select 1 from active where root=? and module=?", (root, name)):
            (core if project.is_core(root, ix.src) else proj).append(p)
    out = []
    pats = [a for w in words for a in ("-e", w)]
    for dirs, extra in ((core, ["--exclude-dir=tests"]), (proj, [])):
        for i in range(0, len(dirs), 500):
            r = subprocess.run(["grep", "-rnwFI", *INCLUDE, *SKIP_DIRS, *extra, *pats, "--", *dirs[i:i + 500]],
                               capture_output=True, text=True, errors="replace")
            for line in r.stdout.splitlines():
                parts = line.split(":", 2)
                if len(parts) == 3 and parts[1].isdigit():
                    out.append((parts[0], int(parts[1]), parts[2]))
    return out


class Context:
    """What a (file, line) sits in, from the index: smallest unit whose range contains the line."""

    def __init__(self, ix):
        self.ix, self.cache, self.lines = ix, {}, {}
        self.types = Types(ix)
        self.view_model = dict(ix.q("select xid, view_model from records where view_model is not null"))
        self.inherit = dict(ix.q("select xid, inherit from records where inherit is not null"))

    def units(self, file):
        """[(start, end, (span, kind, label, model, view_model))] for one file, each row with its own range."""
        if file not in self.cache:
            q, u = self.ix.q, []
            for model, name, st, en in q("select c.model, m.name, m.start, m.end from members m "
                                         "join classes c on c.id=m.class_id where c.file=?", (file,)):
                u.append((st, en, (en - st, "member", f"{model}.{name}", model, None)))
            for model, st, en in q("select model, line, end from classes where file=?", (file,)):
                u.append((st, en, (en - st, "class", model, model, None)))
            for qual, st, en in q("select qual, start, end from pydefs where file=?", (file,)):
                u.append((st, en, (en - st, "def", qual, None, None)))
            for xid, tag, model, vm, st, en in q("select xid, tag, model, view_model, line, end from records where file=?", (file,)):
                u.append((st, en, (en - st, tag, xid, model, vm or self.model_of_view(xid))))
            for name, st, en in q("select name, line, end from js where file=?", (file,)):
                u.append((st, en, (en - st, "js", name, None, None)))
            self.cache[file] = u
        return self.cache[file]

    def model_of_view(self, xid, depth=0):
        """An inheriting view has no <field name="model">: follow inherit_id up to the base view."""
        while xid and depth < 30 and xid not in self.view_model:
            xid, depth = self.inherit.get(xid), depth + 1
        return self.view_model.get(xid)

    def at(self, file, line):
        best = None
        for s, e, u in self.units(file):
            if s <= line <= e and (best is None or u[0] < best[0]):
                best = u + (s, e)
        return best    # (span, kind, label, model, view_model, start, end) or None

    def tag_at(self, file, line, text):
        """(tag, type) of the XML element whose attributes hold this line: buttons often span several lines."""
        if file not in self.lines:
            self.lines[file] = open(file, encoding="utf-8", errors="ignore").read().split("\n")
        lines = self.lines[file]
        start = line
        while start > max(1, line - 8) and "<" not in lines[start - 1]:
            start -= 1
        head = lines[start - 1][lines[start - 1].rfind("<"):]
        rest = " ".join(lines[start - 1:line + 8])
        tag = re.match(r"<\s*([\w.-]+)", head)
        elem = rest[rest.find(head[:20]):]
        elem = elem[:elem.find(">") + 1] if ">" in elem else elem
        typ = re.search(r"\btype=['\"](\w+)['\"]", elem)
        return (tag.group(1) if tag else "", typ.group(1) if typ else "", elem.strip())

    def roots(self, file, u):
        """Provable record variables of the method that holds the hit (see Types.roots)."""
        if not u or not u[3]:
            return {}
        if u[1] != "member":
            return {"self": u[3]}
        if file not in self.lines:
            self.lines[file] = open(file, encoding="utf-8", errors="ignore").read().split("\n")
        return self.types.roots("\n".join(self.lines[file][u[5] - 1:u[6]]), u[3])


def descendants(ix, model):
    """Models that inherit `model` as a mixin (their `self.x` is the same x)."""
    out, todo = {model}, [model]
    while todo:
        m = todo.pop()
        for (child,) in ix.q("select distinct model from classes where parents like ?", (f'%"{m}"%',)):
            if child not in out:
                out.add(child)
                todo.append(child)
    return out


def classify_member(ix, ctx, hit, model, member, owners, common, defs):
    file, line, text = hit
    if (file, line) in defs or re.search(rf"^\s*(def {re.escape(member)}\(|{re.escape(member)}\s*=\s*fields\.)", text):
        return None
    code = code_part(file, text)
    # a field/method is used as `.x` or quoted 'x' / "x" / 'x.sub' (depends, domains, vals, xml values);
    # the bare word (`name="..."` attribute keys, `_name =`, keyword args, comments) is not a use
    if not re.search(rf"\.{re.escape(member)}\b|['\"]{re.escape(member)}['\".]", code):
        return None
    if file.endswith("__manifest__.py"):
        return None
    u = ctx.at(file, line)
    where = u[2] if u else ""
    m = re.escape(member)
    if file.endswith(".py"):
        own = bool(u and u[3] in owners)
        if own and re.search(rf"{SUPER}\.{m}\b", code):
            return "certain", "python", where
        # resolve every `self / alias / env['x']` + chain + `.x` on the line to the model it lands on
        lands = ctx.types.targets(code, member, ctx.roots(file, u))
        if any(t in owners for t in lands):
            return "certain", "python", where
        quoted = rf"['\"]{m}['\".]"
        on_self = (r"(@api\.(depends|onchange|constrains)|\bself(\.\w+)*\.(write|update|read|mapped|filtered|"
                   r"sorted|_read_group|flush_model|invalidate_recordset)\()")
        if own and re.search(quoted, code) and re.search(on_self, code):
            return "certain", "python", where
        if (lands and None not in lands and not re.search(quoted, code)
                and len(lands) == len(re.findall(rf"\.{m}\b", code))):
            return None                       # every `.x` on the line provably lands on another model
    elif file.endswith(".xml") and u and u[1] in ("record", "template"):
        is_view = u[1] == "template" or u[3] == "ir.ui.view"
        vm = u[4] if is_view else u[3]
        if vm in owners and re.search(rf"name=['\"]{re.escape(member)}['\"]", text):
            tag = ctx.tag_at(file, line, text)
            if tag[0] == "button" and ("object" in tag[1] or not tag[1]):
                return "certain", "button", where, tag[2]      # the whole <button ...> element, labels included
            elif is_view:
                kind = "view"
            else:
                kind = "demo" if re.search(r"(/demo/|_demo\.xml$)", file) else "data"
            return "certain", kind, where
        if (vm or u[3]) and (vm or u[3]) not in owners and re.search(rf"name=['\"]{re.escape(member)}['\"]", text):
            return None                       # <field name="x"> of a record/view of another model: its own field
    elif file.endswith(".js") and re.search(rf"['\"]{re.escape(model)}['\"]", text):
        return "certain", "js", where
    # the name is unique to this model's chain -> likely; also defined elsewhere -> cannot tell which one
    return ("likely" if common == 0 else "ambiguous"), file.rsplit(".", 1)[-1], where


def code_part(file, text):
    """The line without its comment (py `#`, js `//`, xml `<!--`), so comments never count as uses."""
    if file.endswith(".py"):
        return re.sub(r"#.*$", "", text) if "#" in text and not re.search(r"['\"][^'\"]*#", text) else text
    if file.endswith(".js"):
        return re.sub(r"(^|\s)//.*$", "", text)
    if file.endswith(".xml"):
        return "" if text.strip().startswith("<!--") else text
    return text


def module_of(ix, file):
    for path, root, name, _s in ix.paths:
        if file.startswith(path):
            return name, root
    return "?", ""


def report(ix, title, rows, opts, note=""):
    """rows: (group, kind, file, line, text, where). Project code first inside each group."""
    print(f"# {title}" + (f"  ({note})" if note else ""))
    groups = collections.defaultdict(list)
    for r in rows:
        groups[r[0]].append(r)
    for g in ("certain", "likely", "ambiguous"):
        items = groups.get(g, [])
        if not items:
            continue
        if g == "ambiguous" and not opts.all:
            files = collections.Counter(module_of(ix, r[2])[0] for r in items)
            print(f"\nambiguous: {len(items)} hit(s) of a common name in {len(files)} module(s), "
                  f"not provably this model (--all to list): " + ", ".join(f"{m} {n}" for m, n in files.most_common(8)))
            continue
        items.sort(key=lambda r: (project.is_core(module_of(ix, r[2])[1], ix.src), KIND_ORDER.get(r[1], 5),
                                  module_of(ix, r[2])[0], r[2], r[3]))
        print(f"\n{g} ({len(items)})")
        for _g, kind, file, line, text, where in (items if opts.all else items[:CAP]):
            mod = module_of(ix, file)[0]
            print(f"  {mod:<24} {ix.rel(file)}:{line:<6} {kind:<9} {('in ' + where) if where else '':<42} {text.strip()[:110]}")
        if len(items) > CAP and not opts.all:
            print(f"  ... {len(items) - CAP} more (--all)")
    if not rows:
        print("\nno uses found outside its own definitions")


def collect_member(ix, model, member, allow_missing=False):
    """(rows, hits, common) for model.member; rows = (group, kind, file, line, text, where). None if no member,
    unless allow_missing (a member just REMOVED: its definition is gone, but its uses may not be)."""
    hits, _models = member_hits(ix, model, member)
    if not hits and not allow_missing:
        return None
    owners = descendants(ix, model)   # `self` is one of these; NOT the mixins it inherits from (their code runs on many models)
    defs = {(h["file"], h["line"]) for h in hits}
    common = ix.q("""select count(distinct c.model) from members m join classes c on c.id=m.class_id
                     join active a using(root, module) where m.name=?""", (member,))[0][0] - 1
    ctx = Context(ix)
    rows = []
    for hit in grep(ix, [member]):
        c = classify_member(ix, ctx, hit, model, member, owners, common, defs)
        if c:
            rows.append((c[0], c[1], hit[0], hit[1], c[3] if len(c) > 3 else hit[2], c[2]))
    return rows, hits, common


def uses_member(ix, model, member, opts):
    found = collect_member(ix, model, member)
    if not found:
        return False
    rows, hits, common = found
    kind = "method" if {h["kind"] for h in hits} == {"method"} else "field"
    note = f"{kind}; the name is also defined on {common} other model(s)" if common else kind
    report(ix, f"uses of {model}.{member}", rows, opts, note)
    return True


def uses_literal(ix, title, words, opts, same_module=None):
    """Models, xml ids, JS symbols: the name itself is specific, every whole-word hit is a use."""
    ctx, rows = Context(ix), []
    full = words[0]
    for file, line, text in grep(ix, words):
        if same_module and full not in text and module_of(ix, file)[0] != same_module:
            continue      # a short xml id only means this record inside its own module
        short = full.split(".", 1)[-1]
        if same_module and module_of(ix, file)[0] == same_module and re.search(rf"\bid=['\"]{re.escape(short)}['\"]", text):
            continue      # its own definition, not a use
        u = ctx.at(file, line)
        kind = ("define" if re.search(r"_name\s*=", text) else "extend" if "_inherit" in text else file.rsplit(".", 1)[-1])
        rows.append(("certain", kind, file, line, text, u[2] if u else ""))
    report(ix, title, rows, opts)


def run(ix, args, opts):
    if not args:
        raise SystemExit("usage: odoo-agent uses <model.member | model member | model | xml_id | js_name> [--all]")
    if len(args) == 2:
        if not own_classes(ix, args[0]):
            not_found("model", args[0], model_names(ix), ix)
        if not uses_member(ix, args[0], args[1], opts):
            from .cmd_where import cmd_member
            cmd_member(ix, args[0], args[1])
        return
    target = args[0]
    models = model_names(ix)
    if target in models:
        return uses_literal(ix, f"uses of model {target}", [target, "model_" + target.replace(".", "_")], opts)
    rec = ix.q("select module from records r join active a using(root, module) where r.xid=? limit 1", (target,))
    if rec:
        short = target.split(".", 1)[1] if "." in target else target
        return uses_literal(ix, f"uses of {target}", [target, short], opts, same_module=rec[0][0])
    parts = target.split(".")
    for i in range(len(parts) - 1, 0, -1):
        model, member = ".".join(parts[:i]), ".".join(parts[i:])
        if model in models and "." not in member and uses_member(ix, model, member, opts):
            return
    if ix.q("select 1 from js where name=? limit 1", (target,)) or ix.q("select 1 from pydefs where qual=? limit 1", (target,)):
        return uses_literal(ix, f"uses of {target}", [target.split(".")[-1]], opts)
    from .cmd_show import not_found as show_not_found
    show_not_found(ix, target)
