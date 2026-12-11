"""Cross-file checks for odoo-check / `odoo-agent verify`: what a per-line lint cannot see.

  view fields     every <field name> in a view arch exists on the view's model (x2many sub-views follow the
                  comodel); Studio fields from the database count
  registration    a new .py is imported by its __init__.py, a data .xml/.csv is in the manifest, a new model
                  has an access row
  depends         inherit_id / ref / env.ref and view fields that come from a module the edited module does
                  not depend on (works by accident when that module happens to be installed)

Files can be virtual (`vfs`: path -> lines), so a proposed patch is judged without touching the repo.
"""
import ast
import functools
import glob
import os
import re
import textwrap
import xml.parsers.expat

from . import project
from .cmd_where import member_hits
from .index import DB_MODULE, FRAMEWORK, Index
from .types import Types
from .own_module import own_pending
from .verify_paths import GUARD, check_paths, null_constraint  # noqa: F401  (moved; still importable from verify)
from .version_facts import access_hint

REF = re.compile(r"""(?:\bref=|env\.ref\(\s*)["'](\w+)\.(\w+)["']""")
_IX = {}
SUBVIEWS = {"list", "tree", "form", "kanban", "graph", "pivot", "calendar"}


def module_of(path):
    d = os.path.dirname(os.path.abspath(path))
    while d != "/":
        if os.path.exists(os.path.join(d, "__manifest__.py")):
            return d
        d = os.path.dirname(d)
    return None


def read(path, vfs):
    if path in vfs:
        return vfs[path]
    try:
        return open(path, encoding="utf-8", errors="ignore").read().split("\n")
    except OSError:
        return None


def index_for(path):
    """One index per checkout: every module of the roots (the edited one may not be installed yet), plus the
    card db's Studio fields. None outside an Odoo checkout."""
    card = project.find_card(os.path.dirname(path))
    src, roots = project.resolve_roots(None, card, cwd=os.path.dirname(path))
    if not src and not roots:
        return None
    mod = module_of(path)        # a module in a folder of the checkout's own git repo: its parent is the root
    if mod and not any(mod.startswith(r.rstrip(os.sep) + os.sep) for r in roots):
        roots = [r for r in roots if not r.startswith(mod)] + [os.path.dirname(mod)]
    key = (src, tuple(roots))
    if key not in _IX:
        ix = Index(src, roots, quiet=True)
        db = card[0].get("db") if card and card[0].get("db", "?") != "?" else None
        if db:
            try:
                ix.db = db
                ix.load_db_fields(db)
            except Exception:  # noqa: BLE001  (db gone / no psql: judge from source only)
                ix.db = None
        _IX[key] = ix
    return _IX[key]


def closure(ix, mod):
    out, todo = set(), [mod]
    while todo:
        m = todo.pop()
        if m not in out:
            out.add(m)
            todo += ix.depends.get(m, [])
    # Odoo turns `'depends': []` into ['base'] (module.py load_manifest): base is always there
    return out | {FRAMEWORK, DB_MODULE, "base"}


def pending_fields(vfs, ix=None):
    """Fields declared in the virtual (patched) files that the index has not seen yet. A diff that
    touches mrp's stock_move.py would make every mrp field of stock.move 'pending', so a sale_stock line reading
    production_id would pass the depends check: a field the index already knows on that model is not new."""
    from .scan_py import scan
    out = {}
    for path, lines in vfs.items():
        if path.endswith(".py"):
            for c in scan(path, "\n".join(lines), "?")[0]:
                out.setdefault(c["model"], set()).update(k for k, v in c["members"].items() if v[0] != "method")
    if ix is not None:
        for model in list(out):
            known = {n for (n,) in ix.q("""select distinct m.name from members m join classes c on c.id = m.class_id
                                           where c.model = ? and m.kind != 'method'""", (model,))}
            out[model] -= known
    return out


# ── view fields ───────────────────────────────────────────────────────────────

def _tree(lines):
    """expat -> nested dicts {tag, attrs, line, kids, text}; None when the XML does not parse."""
    root = {"tag": "#", "attrs": {}, "line": 0, "kids": [], "text": ""}
    stack = [root]
    p = xml.parsers.expat.ParserCreate()

    def start(tag, attrs):
        node = {"tag": tag, "attrs": attrs, "line": p.CurrentLineNumber, "kids": [], "text": ""}
        stack[-1]["kids"].append(node)
        stack.append(node)

    def text(data):
        stack[-1]["text"] += data
    p.StartElementHandler, p.EndElementHandler, p.CharacterDataHandler = start, lambda tag: stack.pop(), text
    try:
        p.Parse("\n".join(lines), True)
    except xml.parsers.expat.ExpatError:
        return None
    return root


def _walk(node):
    yield node
    for k in node["kids"]:
        yield from _walk(k)


def check_view_fields(ix, path, lines, added, mod, vfs):
    out = []
    tree = _tree(lines)
    if not tree:
        return out
    deps, types, extra = closure(ix, mod), Types(ix), pending_fields(vfs, ix)
    for rec in (n for n in _walk(tree) if n["tag"] == "record" and n["attrs"].get("model") == "ir.ui.view"):
        fields = {k["attrs"].get("name"): k for k in rec["kids"] if k["tag"] == "field"}
        model = (fields.get("model") or {}).get("text", "").strip()
        if not model and fields.get("inherit_id"):
            ref = fields["inherit_id"]["attrs"].get("ref", "")
            xid = ref if "." in ref else f"{mod}.{ref}"
            row = ix.q("select view_model from records where xid=? and view_model is not null limit 1", (xid,))
            model = row[0][0] if row else ""
        arch = fields.get("arch")
        if model and arch:
            out += _check_arch(ix, types, arch, model, added, deps, extra, mod)
    return out


_EXPR = {}


def _expr_rules(src):
    """(modifier attributes, names that are not fields) as THIS Odoo version defines them."""
    if src not in _EXPR:
        mods, ignored = {"invisible", "readonly", "required", "column_invisible"}, {"True", "False", "None", "context", "uid"}
        try:
            t = open(os.path.join(src, "odoo", "addons", "base", "models", "ir_ui_view.py"), encoding="utf-8").read()
            m = re.search(r"^VIEW_MODIFIERS = (\(.*?\))", t, re.M)
            mods = set(ast.literal_eval(m.group(1))) if m else mods
            v = open(os.path.join(src, "odoo", "tools", "view_validation.py"), encoding="utf-8").read()
            m = re.search(r"^IGNORED_IN_EXPRESSION = (\{.*?\})", v, re.M | re.S)
            ignored = set(ast.literal_eval(m.group(1))) if m else ignored
        except (OSError, ValueError, SyntaxError):
            pass
        _EXPR[src] = (mods, ignored | {"parent"})
    return _EXPR[src]


def expr_field_names(expr, ignored):
    """Field names an attribute expression reads (`not phone and not mobile` -> phone, mobile), like Odoo does."""
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError:
        return set()
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    called = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    return names - called - ignored


def _on_a_line_model(ix, types, model, name, deps=None):
    """`name` is not on `model` but on the comodel of one of its x2many fields (the rows of a sub-list).
    With `deps` only the x2many fields of modules the view's module depends on count: on
    19 <field name="mobile"/> on res.partner would be skipped because website / point_of_sale add a One2many to a model with
    a mobile field, though a view of a module on `base` can never reach those sub-lists. A Many2many sub-list counts too
    (hr_holidays_attendance 19: <field name="duration" position="after"> on hr.attendance finds the field in the
    linked_overtime_ids Many2many list)."""
    rows = ix.q("""select distinct m.name, c.module from members m join classes c on c.id=m.class_id join active a using(root, module)
                   where c.model = ? and (m.code like '%One2many(%' or m.code like '%Many2many(%')""", (model,))
    known = deps and any(d in ix.depends for d in deps if d not in (FRAMEWORK, DB_MODULE))
    for f in dict.fromkeys(f for f, module in rows if not known or module in deps):
        co = types.comodel(model, f)
        if co and member_hits(ix, co, name)[0]:
            return True
    return False


VIEW_TYPES = ("form", "list", "tree", "kanban", "search", "graph", "pivot", "calendar", "activity")
SUBVIEW_PATH = re.compile(r"/(list|tree|kanban|form|graph|pivot|calendar)\b|field\[@name=[^\]]*\]/")


def _check_arch(ix, types, node, model, added, deps, extra, mod, expr_ok=True, vtype=""):
    from .verify_views import widget_type_findings
    out = []
    mods, ignored = _expr_rules(ix.src)
    ignored = ignored | {"true", "false"}
    if node["attrs"].get("position") == "attributes":
        # only <attribute> children count there: Odoo skips anything else (template_inheritance.py iterates
        # 'attribute'), so a <field name="column_invisible"> is no field of the model, and it changes nothing
        out = []
        for k in (k for k in node["kids"] if k["tag"] != "attribute" and k["line"] in added):
            inner = [d for d in _walk(k) if d["tag"] == "attribute"]
            if inner:
                # getiterator('attribute') reaches <attribute> at any depth: the wrapper (a <t t-if>) is dropped and
                # its attributes apply to every record (l10n_in_reports 19 account_return_views.xml)
                cond = next((f'{a}="{v}"' for a, v in k["attrs"].items() if a.startswith("t-")), "")
                out.append((k["line"], "WARN", "view-field", f"<{k['tag']}{' ' + cond[:60] if cond else ''}> around "
                            "<attribute> inside position=\"attributes\": Odoo applies the <attribute> children anyway and "
                            "drops the wrapper, so its condition is never evaluated. Put the condition in the attribute value"))
                continue
            # <field name="x" invisible="1"/> next to an <attribute> expression that reads x: written to bring x into
            # the view, which 17+ does itself for any field a modifier reads (pos_self_order point_of_sale_dashboard.xml,
            # l10n_es_edi_tbai_pos pos_order_view.xml): a harmless leftover, not a lost setting
            if k["tag"] == "field" and "invisible" in k["attrs"] and not k["text"].strip() and not k["kids"] \
                    and project.major(ix.src) >= 17:
                continue
            out.append((k["line"], "WARN", "view-field", f"<{k['tag']} name=\"{k['attrs'].get('name', '')}\"> inside "
                        "position=\"attributes\" is ignored by Odoo (only <attribute> children are applied): write "
                        f"<attribute name=\"{k['attrs'].get('name', '')}\">...</attribute>"))
        return out
    for kid in node["kids"]:
        # an inherited view reaching INTO a sub-view (xpath .../list/..., <field name="lines" position="inside">)
        # holds the line model's names: not checkable against this model
        here_ok = expr_ok
        if kid["tag"] == "xpath" and SUBVIEW_PATH.search(kid["attrs"].get("expr", "")):
            here_ok = False
        if kid["tag"] == "field" and kid["attrs"].get("position") == "inside" and model and \
                types.comodel(model, kid["attrs"].get("name", "")):
            here_ok = False
        if kid["tag"] == "groupby":                   # list <groupby name="partner_id">: the grouped record's fields
            here_ok = False
        if kid["tag"] in ("xpath", "field") and kid["attrs"].get("position") and any(
                "parent." in v for d in _walk(kid) for v in d["attrs"].values()):
            here_ok = False                           # `parent.` only exists inside a sub-list: not this model
        # names read by invisible / readonly / required / decoration-* must be fields of the model: the view fails else
        if model and here_ok and kid["line"] in added:
            for attr, expr in kid["attrs"].items():
                if (attr in mods or attr.startswith("decoration-")) and expr and not attr.startswith("t-"):
                    for name in sorted(expr_field_names(expr, ignored)):
                        if _on_a_line_model(ix, types, model, name, deps):
                            continue                  # likely a sub-list row reached by an xpath: ambiguous, skip
                        for f in _field_finding(ix, model, name, kid["line"], deps, extra, mod):
                            if f[1] == "ERROR":
                                out.append((f[0], "ERROR", "view-field", f"{attr}=\"{expr[:60]}\" reads {name!r}, which does "
                                            f"not exist on {model}: the view fails to load (odoo-agent where {model} --fields)"))
        sub = model
        if kid["tag"] == "field" and kid["attrs"].get("name") and model:
            name = kid["attrs"]["name"]
            if kid["line"] in added and here_ok and "position" not in kid["attrs"] and kid["attrs"].get("widget"):
                kind = next((h["kind"] for h in member_hits(ix, model, name)[0] if h["kind"] != "method"), None)
                out += widget_type_findings(ix, kind or _own_field_on_disk(ix, mod, model, name), kid, vtype)
            if kid["line"] in added:
                found = _field_finding(ix, model, name, kid["line"], deps, extra, mod)
                # inside an xpath into a sub-view (//form//div[@name='invoice_lines'], //list/field[...]) or a name of
                # a line model: the node belongs to the x2many comodel, not to `model`
                # (inside such an xpath the depends note is about the wrong model too: pos_enterprise 20
                # pos_order_view.xml //list/field[...] adds pos.order.line.preparation_time, not pos.order's)
                if not here_ok or any(f[1] == "ERROR" for f in found) and _on_a_line_model(ix, types, model, name, deps):
                    found = []
                out += found
            # an x2many sub-view (<field name="line_ids"><list>...) holds the comodel's fields; a locator
            # (<field name="x" position="after">) holds fields of the same model
            if "position" not in kid["attrs"] and any(k["tag"] in SUBVIEWS for k in kid["kids"]):
                sub = types.comodel(model, name)
        out += _check_arch(ix, types, kid, sub, added, deps, extra, mod, here_ok,
                           kid["tag"] if kid["tag"] in VIEW_TYPES else vtype)
    return out


def _field_finding(ix, model, name, line, deps, extra, mod):
    if name in extra.get(model, ()):
        return []
    defs = {h["module"] for h in member_hits(ix, model, name)[0] if h["kind"] != "method"}
    if not defs:        # a field delegated through Many2one(delegate=True) (ir.cron -> ir.actions.server on 18)
        from .verify_flow import delegation_chain
        defs = {h["module"] for m in delegation_chain(ix, model) for h in member_hits(ix, m, name)[0] if h["kind"] != "method"}
    if not defs and not _own_field_on_disk(ix, mod, model, name):
        return [(line, "ERROR", "view-field", f"field {name!r} does not exist on {model}: the view fails to load "
                                              f"(odoo-agent where {model} --fields)")]
    # defs empty here: the module itself attaches it after the class (base ir_rule.py setattr(IrRule, 'global', ...))
    if defs and not defs & deps:
        return [(line, "WARN", "depends", f"{model}.{name} comes from {', '.join(sorted(defs))}, which {mod} does not "
                                          f"depend on: add it to depends in __manifest__.py")]
    return []


def _own_field_on_disk(ix, mod, model, name):
    """`name` is a field of `model` in the module's own .py files as they are on disk now. The index can be older
    than a file (one built before the edit and kept by a long-lived process, a .py changed by a shell command the
    check was not told about): a field the module has written is not missing."""
    from .scan_py import scan
    root = ix.root_of.get(mod)
    moddir = os.path.join(root, mod) if root else ""
    for dp, dirs, files in os.walk(moddir):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("tests", "static", "__pycache__")]
        for f in files:
            if f.endswith(".py") and f != "__manifest__.py":
                p = os.path.join(dp, f)
                try:
                    text = open(p, encoding="utf-8", errors="ignore").read()
                    classes = scan(p, text, mod)[0]
                except (OSError, SyntaxError, ValueError):
                    continue
                kind = next((c["members"][name][0] for c in classes if c["model"] == model and
                             c["members"].get(name, ("method",))[0] != "method"), None)
                if kind:
                    return kind                   # the field's type (truthy): fields.Boolean -> "Boolean"
                # a field named by a keyword is set after the class: setattr(IrRule, 'global', fields.Boolean(...))
                # (base ir_rule.py); the class must be one of this model's
                m = re.search(rf"""^setattr\(\s*(\w+)\s*,\s*['"]{re.escape(name)}['"]\s*,\s*(?:fields\.(\w+)|(\w+))""", text, re.M)
                if m and any(c["model"] == model and c.get("cls") == m.group(1) for c in classes):
                    ftype = m.group(2) or (re.search(rf"^{m.group(3)}\s*=\s*fields\.(\w+)", text, re.M) or [None, None])[1]
                    if ftype:
                        return ftype
    return False


# ── registration and depends ──────────────────────────────────────────────────

def _imported_elsewhere(moddir, mod, dotted, vfs):
    """`from odoo.addons.<mod>.tools import x` / `from ..tools import x` in any file of the module loads it too."""
    pkg, _dot, last = dotted.rpartition(".")
    # `from odoo.addons.<mod>[.pkg] import const, utils [as x]` loads <pkg>/utils.py as well
    pat = re.compile(rf"addons\.{re.escape(mod)}\.{re.escape(dotted)}\b|^\s*from\s+\.+{re.escape(last)}\b"
                     rf"|addons\.{re.escape(mod)}{re.escape('.' + pkg if pkg else '')}\s+import\s+\(?[^)\n]*\b{re.escape(last)}\b"
                     rf"|^\s*from\s+\.+\S*\s+import\s+.*\b{re.escape(dotted.split('.')[-1])}\b"
                     # loaded by name at run time (populate 20: importlib.import_module('populate_worker'))
                     rf"""|import_module\(\s*['"][\w.]*\b{re.escape(last)}['"]""", re.M)
    for root, _d, files in os.walk(moddir):
        for f in files:
            if f.endswith(".py"):
                p = os.path.join(root, f)
                text = "\n".join(vfs[p]) if p in vfs else open(p, encoding="utf-8", errors="ignore").read()
                # (a package's own files importing each other do not load the package)
                own = (os.path.relpath(root, moddir) + os.sep).startswith(dotted.replace(".", os.sep) + os.sep)
                if pat.search(text) or not own and _relative_imports_reach(text, os.path.relpath(root, moddir), dotted):
                    return True
    return False


def _relative_imports_reach(text, pkg, dotted):
    """A relative import of this file, resolved from its package, loads `dotted` (`from ..tools.helper import f` in
    models/a.py loads tools/helper.py; the text patterns above miss the dotted middle)."""
    if "from ." not in text:
        return False
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return False
    pkg = [] if pkg == "." else pkg.replace(os.sep, ".").split(".")
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and n.level and n.level - 1 <= len(pkg):
            target = pkg[:len(pkg) - (n.level - 1)] + (n.module.split(".") if n.module else [])
            for x in [target] + [target + [a.name] for a in n.names]:
                x = ".".join(x)
                if x == dotted or x.startswith(dotted + "."):
                    return True
    return False


def _run_by_hand(ix, parts, lines):
    """A .py Odoo never imports on purpose: a cli command (odoo/cli/command.py loads <module>/cli/<command>.py
    itself), a script with `if __name__ == '__main__':` and no model, or one that runs its work at its top level and
    defines no class."""
    if parts[0] == "cli" and len(parts) == 2:
        cmd = os.path.join(ix.src or "", "odoo", "cli", "command.py")
        if os.path.isfile(cmd) and "/cli/{command}.py" in open(cmd, encoding="utf-8", errors="ignore").read():
            return True
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return False
    classes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    if any(re.match(r"models\.(Model|AbstractModel|TransientModel)$", ast.unparse(b)) for c in classes for b in c.bases):
        return False
    if any(isinstance(n, ast.If) and "__name__" in ast.unparse(n.test) and "__main__" in ast.unparse(n.test)
           for n in tree.body):
        return True
    return not classes and any(isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
                               and not ast.unparse(n.value.func).startswith(("logging.", "_logger.")) for n in tree.body)


def _has_code(lines):
    """False for an empty or comment-only .py (nothing to import)."""
    try:
        return bool(ast.parse("\n".join(lines)).body)
    except SyntaxError:
        return True


_FULL_IMPORTS = {}


def _imported_by_other_module(ix, mod, dotted):
    """`from odoo.addons.<mod>.<dotted> import x` (or `... .<pkg> import <dotted's last>`) in a module that depends on
    <mod>: that import loads the file (social_linkedin loads social/controllers/main.py). One scan per module."""
    key = (id(ix), mod)
    if key not in _FULL_IMPORTS:
        found = set()
        # `from ...pos_enterprise.models.data_validator import x` (a relative import out of the addons folder: pos_urban_piper
        # 19) loads it the same way; a user deeper than one depends step counts too
        rx = re.compile(rf"^\s*(?:from\s+(?:odoo\.addons\.|\.\.\.)({re.escape(mod)}\b[\w.]*)\s+import\s+\(?([\w\s,]*)"
                        rf"|import\s+odoo\.addons\.({re.escape(mod)}\b[\w.]*))", re.M)
        users = [m for m in (getattr(ix, "depends", None) or {}) if m != mod and mod in closure(ix, m)]
        for m in users:
            root = ix.root_of.get(m)
            for dp, dirs, files in os.walk(os.path.join(root, m) if root else os.devnull):
                dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("static", "i18n", "__pycache__")]
                for f in files:
                    if f.endswith(".py"):
                        try:
                            text = open(os.path.join(dp, f), encoding="utf-8", errors="ignore").read()
                        except OSError:
                            continue
                        for x in rx.finditer(text):
                            if x.group(3):
                                found.add(x.group(3))
                                continue
                            found.add(x.group(1))
                            found.update(f"{x.group(1)}.{n.split()[0]}" for n in x.group(2).split(",") if n.split())
        _FULL_IMPORTS[key] = found
    want = f"{mod}.{dotted}"
    return any(d == want or d.startswith(want + ".") for d in _FULL_IMPORTS[key])


def _loaded_from_python(moddir, mod, rel, vfs):
    """A .py of the module names this data file (`convert_file(env, 'point_of_sale', 'data/scenarios/x.xml')`,
    `file_open('mod/test_files/a.csv')`) or its folder (`f'mod/test_files/{name}'`): loaded on demand."""
    folder = os.path.dirname(rel)
    for dp, _d, files in os.walk(moddir):
        for f in files:
            if f.endswith(".py"):
                p = os.path.join(dp, f)
                text = "\n".join(vfs[p]) if p in vfs else open(p, encoding="utf-8", errors="ignore").read()
                if rel in text or folder and f"{mod}/{folder}/" in text:
                    return True
    return False


@functools.lru_cache(maxsize=256)
def _import_removed(init, stem):
    """'<sha> <subject>' of the last commit whose diff of init has a line naming stem, when init names it no more: that
    commit removed the import. None without git, without such a commit, or on a shallow history that lacks it."""
    import subprocess
    try:
        if re.search(rf"\b{re.escape(stem)}\b", open(init, encoding="utf-8", errors="ignore").read()):
            return None                                  # the saved file still names it: the edit at hand drops it
        r = subprocess.run(["git", "-C", os.path.dirname(init), "log", "-1", "--format=%h %s",
                            f"-G(^|[^A-Za-z0-9_]){re.escape(stem)}([^A-Za-z0-9_]|$)", "--", os.path.basename(init)],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def check_registration(ix, path, lines, added, moddir, vfs):
    out, mod = [], os.path.basename(moddir)
    rel = os.path.relpath(path, moddir)
    base = os.path.basename(path)
    parts = rel.split(os.sep)
    if parts[:2] == ["static", "src"] and path.endswith((".js", ".scss", ".css", ".xml")) and added:
        out += _not_in_assets(moddir, mod, rel, vfs, getattr(ix, "roots", None) or ())
    if parts[0] in ("tests", "migrations", "upgrades", "static", "i18n", "doc", "docs") or not added:
        return out
    # not loaded through __init__.py on purpose: a vendored library (imports itself), IoT box drivers and interfaces
    # (the IoT box loads iot_handlers/ itself), a file without code (an empty leftover), a file marked
    # `# TODO remove in master` (sale_stock / purchase_stock report/stock_valuation_report.py 19: a stable branch keeps
    # it on purpose, unimported, until master deletes it)
    if path.endswith(".py") and base not in ("__init__.py", "__manifest__.py") and \
            not set(parts[:-1]) & {"_vendor", "lib", "iot_handlers"} and _has_code(lines) \
            and not _run_by_hand(ix, parts, lines) \
            and not any(re.search(r"(?i)#.*\bremove\b.*\bmaster\b", ln) for ln in lines):
        stem, here = base[:-3], os.path.dirname(path)
        while True:                                           # this file, then each package up to the module
            init = read(os.path.join(here, "__init__.py"), vfs) or []
            dotted = os.path.relpath(os.path.join(here, stem), moddir).replace(os.sep, ".")
            if not re.search(rf"\b{re.escape(stem)}\b", "\n".join(init)) and not _imported_elsewhere(moddir, mod, dotted, vfs) \
                    and not _imported_by_other_module(ix, mod, dotted):
                what = "this file" if stem == base[:-3] else f"the {stem}/ package"
                if not os.path.exists(os.path.join(here, "__init__.py")) and os.path.join(here, "__init__.py") not in vfs:
                    # the __init__.py is simply not written yet: a quiet pending note, not a block per model file
                    from .own_module import PENDING
                    out.append((1, "ERROR", "not-imported", f"{what} needs `from . import {stem}` in "
                                f"{os.path.relpath(os.path.join(here, '__init__.py'), moddir)}: {PENDING}"))
                    break
                # the import is often the NEXT edit of the same batch (model file first, then __init__.py): a note
                # while the module is being written, still an ERROR in a full odoo-check. A whole package
                # (controllers/ with its own __init__.py) left out of the module's __init__.py is no next edit: two
                # builds wrote their webhooks and forgot it until verify, so it blocks now
                from .own_module import PENDING
                where = os.path.relpath(os.path.join(here, '__init__.py'), moddir)
                gone = _import_removed(os.path.join(here, "__init__.py"), stem)
                if gone:
                    # the import was there once and a commit took it out: a leftover file (account
                    # onboarding_onboarding.py, removed by ac106704f3c2 with the invoice onboarding), not a lost feature
                    out.append((1, "WARN", "not-imported", f"dead: {what} is a leftover: commit {gone} removed `from . "
                                f"import {stem}` from {where} and nothing loads it since. Delete it, or restore the "
                                f"import if that removal was a mistake"))
                    break
                if what == "this file":
                    msg = f"{what} is not imported in {where}: {PENDING} for Odoo, which never loads it. Add `from . import {stem}` there"
                else:
                    msg = (f"{what} is not imported in {where}: Odoo never loads it (none of its routes / models exist). "
                           f"Add `from . import {stem}` to {where}")
                out.append((1, "ERROR", "not-imported", msg))
                break
            if here == moddir:
                break
            stem, here = os.path.basename(here), os.path.dirname(here)
        out += _new_model_access(lines, added, moddir, vfs, ix.src)
    elif path.endswith((".xml", ".csv")):
        man = "\n".join(read(os.path.join(moddir, "__manifest__.py"), vfs) or [])
        # chart templates (account reads data/template/*.csv itself), populate data, and files the module's Python
        # loads by path (convert_file of a scenario, a test's file_open) are loaded without the manifest
        # a CSV with only its header holds nothing to miss
        if rel.replace(os.sep, "/") not in man and parts[0] != "populate" and parts[:2] != ["data", "template"] \
                and not (path.endswith(".csv") and sum(1 for x in lines if x.strip()) <= 1) \
                and not (path.endswith(".xml") and not re.search(r"<(?!/?(?:odoo|data|openerp)\b|\?xml|!--)\w", re.sub(r"(?s)<!--.*?-->", "", "\n".join(lines)))) \
                and not (path.endswith(".xml") and _foreign_xml_root(lines)) \
                and not _loaded_from_python(moddir, mod, rel.replace(os.sep, "/"), vfs):
            # an unloaded file never breaks the install (core keeps leftovers like crm/views/assets.xml): WARN
            out.append((1, "WARN", "not-in-manifest", f"{rel} is not in {mod}/__manifest__.py data: it is never loaded, so whatever it holds is missing (the install itself does not fail). Add '{rel}' to the manifest's 'data' list"))
    return out


def _foreign_xml_root(lines):
    """The XML's root element is not an Odoo data file's (<odoo> / <openerp> / <data>): an ODT style sheet or an old
    report header (base 18 report/corporate_odt_header.xml <office:document-styles>), never meant for 'data'."""
    root = re.search(r"<([A-Za-z_][\w:.-]*)", re.sub(r"(?s)<!--.*?-->|<\?.*?\?>|<!DOCTYPE[^>]*>", "", "\n".join(lines)))
    return bool(root) and root.group(1) not in ("odoo", "openerp", "data")


def glob_match(path, pattern):
    """Odoo's asset glob: ** spans folders (also none), * and ? stay inside one folder; a leading '/' is dropped."""
    rx, k, pattern = "", 0, pattern.lstrip("/")
    while k < len(pattern):
        if pattern.startswith("**/", k):
            rx, k = rx + "(?:.*/)?", k + 3
        elif pattern.startswith("**", k):
            rx, k = rx + ".*", k + 2
        elif pattern[k] == "*":
            rx, k = rx + "[^/]*", k + 1
        elif pattern[k] == "?":
            rx, k = rx + "[^/]", k + 1
        else:
            rx, k = rx + re.escape(pattern[k]), k + 1
    return re.fullmatch(rx, path) is not None


_ASSET_PATTERNS = {}


def asset_patterns(roots):
    """Every file pattern an 'assets' entry of any module under these addons roots adds (cached per process)."""
    import ast as _ast
    key = tuple(sorted(roots))
    if key not in _ASSET_PATTERNS:
        pats = []
        for root in key:
            for man in glob.glob(os.path.join(root, "*", "__manifest__.py")):
                try:
                    assets = (_ast.literal_eval(open(man, encoding="utf-8", errors="ignore").read()) or {}).get("assets")
                except (OSError, SyntaxError, ValueError, AttributeError):
                    continue
                for entries in (assets or {}).values() if isinstance(assets, dict) else []:
                    # Odoo reads a tuple / set of entries like a list
                    for e in entries if isinstance(entries, (list, tuple, set)) else []:
                        p = e if isinstance(e, str) else e[-1] if isinstance(e, (list, tuple)) and e and \
                            e[0] not in ("remove", "include") else None
                        if isinstance(p, str):
                            pats.append(p)
        _ASSET_PATTERNS[key] = pats
    return _ASSET_PATTERNS[key]


def _not_in_assets(moddir, mod, rel, vfs, roots=()):
    """A static/src file that no 'assets' entry matches (the module's own manifest, as written now, or any other
    module's) is never loaded: the component, style or template silently does not exist in the browser (the install
    and the Python tests pass). Service workers and lazily loaded libraries are not bundled on purpose."""
    import ast as _ast
    # loaded another way on purpose: libraries (loadJS), service workers (a route), website snippets and editor
    # files (the website builder adds them per page), translation-only templates
    if re.search(r"(^|/)(lib|libs|snippets|to_translate)/|service_worker|serviceworker|\.edit\.(js|xml|scss)$"
                 r"|(^|/)user_custom_", rel.replace(os.sep, "/")):
        return []
    text = "\n".join(read(os.path.join(moddir, "__manifest__.py"), vfs) or [])
    try:
        assets = (_ast.literal_eval(text) or {}).get("assets") or {}
    except (SyntaxError, ValueError, AttributeError):
        return []
    path = f"{mod}/{rel.replace(os.sep, '/')}"
    own = [e if isinstance(e, str) else e[-1] for entries in (assets.values() if isinstance(assets, dict) else [])
           if isinstance(entries, (list, tuple, set)) for e in entries
           if isinstance(e, str) or isinstance(e, (list, tuple)) and e and e[0] not in ("remove", "include")]
    pats = own + asset_patterns(tuple(roots) or (os.path.dirname(moddir),))
    if any(isinstance(p, str) and glob_match(path, p) for p in pats):
        return []
    # a page template loads it itself (<script src="/mod/static/..."> / <link href>): a settings script was flagged
    # here, and taking it OUT of the bundle (where it ran twice) was the fix
    for root, _d, files in os.walk(moddir):
        for f in files:
            # ... or an ir.asset record names it (<asset><path>mod/static/...</path>, website's configurator tour,
            # switched on by code)
            body = "\n".join(read(os.path.join(root, f), vfs) or []) if f.endswith((".xml", ".html")) else ""
            if body and (f"/{path}" in body or f">{path}<" in body):
                return []
            # ... or its Python reads it by path (file_open / file_path)
            if f.endswith(".py") and _loads_path(path).search("\n".join(read(os.path.join(root, f), vfs) or [])):
                return []
    # ... or another module links / reads it (a <script src> in web's page template)
    import subprocess
    other = [r for r in tuple(roots) or (os.path.dirname(moddir),) if os.path.isdir(r)]
    hits = subprocess.run(["grep", "-rlF", "--include=*.py", "--include=*.xml", path] + other,
                          capture_output=True, text=True).stdout.split() if other else []
    for h in hits:
        if not os.path.realpath(h).startswith(os.path.realpath(moddir) + os.sep) and "/i18n/" not in h \
                and _loads_path(path).search(open(h, encoding="utf-8", errors="ignore").read()):
            return []
    # a test module's fixture: the translation export reads it (listed in the module's .pot)
    if mod.startswith("test_") and any(f"code:addons/{path}:" in open(p, encoding="utf-8", errors="ignore").read()
                                       for p in glob.glob(os.path.join(moddir, "i18n", "*.pot"))):
        return []
    # portal / website code goes to the frontend bundle (a portal counter patch was told 'web.assets_backend')
    body = "\n".join(read(os.path.join(moddir, rel), vfs) or [])
    front = re.search(r"@web/public/|@portal/|@website/|publicWidget|\bInteraction\b|PortalHomeCounters", body) \
        or re.search(r"(^|/)(interactions|frontend|portal|website)(/|_)", rel.replace(os.sep, "/"))
    folder = os.path.dirname(rel.replace(os.sep, "/"))
    hint = (f"portal / website code: 'web.assets_frontend': ['{mod}/{folder}/**/*']" if front else
            f"backend code: 'web.assets_backend': ['{mod}/static/src/**/*']")
    return [(1, "WARN", "not-in-assets", f"{rel} is in no asset bundle (no 'assets' entry of {mod} or another module "
             f"matches it): the browser never loads it, so what it defines does not exist there (the install and the "
             f"Python tests still pass). Add it to 'assets' ({hint})")]


def _loads_path(path):
    return re.compile(rf"""(file_open|file_path|get_module_resource|src=|href=|<path>|['"]/)\(?\s*['"]?/?{re.escape(path)}""")


@functools.lru_cache(maxsize=8)
def _acl_everywhere(roots):
    """Every model named (dotted or model_x_y) in a security/*.csv of any module under these addons folders."""
    out = set()
    for r in roots:
        for f in glob.glob(os.path.join(r, "*", "security", "*.csv")) + glob.glob(os.path.join(r, "*", "ir*.access.csv")):
            try:
                for row in open(f, errors="ignore").read().split("\n")[1:]:
                    out.update(c.strip().split(".")[-1] if c.strip().startswith(("model_", "base.model_")) or ".model_" in c
                               else c.strip() for c in row.split(",")[1:4])
            except OSError:
                pass
    return frozenset(out)


def _sudo_only(name, moddir):
    """The module reaches the model only as env['name'].sudo() (bus.bus, a rate-limit log): no rows on purpose."""
    uses = [m.group(1) for f in glob.glob(os.path.join(moddir, "**", "*.py"), recursive=True) if "/tests/" not in f
            for m in re.finditer(rf"""env\[['"]{re.escape(name)}['"]\](\s*\.sudo\(\))?""", open(f, errors="ignore").read())]
    return bool(uses) and all(uses)


def _module_xml(moddir, vfs):
    """Every XML text of the module (unsaved files first)."""
    paths = set(glob.glob(os.path.join(moddir, "**", "*.xml"), recursive=True)) | \
        {p for p in vfs if p.startswith(moddir + os.sep) and p.endswith(".xml")}
    return "\n".join("\n".join(read(p, vfs) or []) for p in paths)


def _core_module(moddir):
    """Odoo's own module (core_scope.in_core): a user's module writing its model before its view must still hear about
    the missing rows."""
    from .core_scope import in_core
    return in_core(moddir)


def _new_model_access(lines, added, moddir, vfs, src=None):
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    out = []
    from .verify_access import test_module
    if test_module(moddir):
        return []        # Odoo's test modules (test_read_group, test_orm 20 'test_orm.model.no_access'): no real users
    sec = os.path.join(moddir, "security")
    acl = "\n".join("\n".join(read(os.path.join(sec, f), vfs) or []) for f in
                    set(os.listdir(sec) if os.path.isdir(sec) else []) | {os.path.basename(p) for p in vfs if os.path.dirname(p) == sec}
                    if f.endswith((".csv", ".xml")))     # rows as <record model="ir.model.access"> too (auth_totp 19)
    # the access file at the module root, listed in 'data' as 'ir.model.access.csv' (test_convert 19)
    acl += "\n" + "\n".join("\n".join(read(os.path.join(moddir, f), vfs) or []) for f in ("ir.model.access.csv", "ir.access.csv"))
    abstract = {"models.AbstractModel", "AbstractModel"}
    copied = set()                      # models another class of the file inherits under a new _name
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        v = {t.id: s.value for s in cls.body if isinstance(s, ast.Assign) for t in s.targets if isinstance(t, ast.Name)}
        try:
            par = ast.literal_eval(v["_inherit"]) if isinstance(v.get("_name"), ast.Constant) and "_inherit" in v else ()
        except ValueError:
            par = ()
        copied |= ({par} if isinstance(par, str) else set(par)) - {v["_name"].value if par else None}
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        bases = {ast.unparse(b) for b in cls.bases}
        if bases & abstract:
            abstract.add(cls.name)         # a class of this file built on it is abstract too (website mixins.py)
            continue
        vals = {t.id: s for s in cls.body if isinstance(s, ast.Assign) for t in s.targets if isinstance(t, ast.Name)}
        name_node = vals.get("_name")
        if not (name_node and isinstance(name_node.value, ast.Constant) and name_node.lineno in added):
            continue
        name = name_node.value.value
        # a model with no field holds no data to protect: helper methods only (crm_iap_mine crm.iap.lead.helpers)
        if not any(isinstance(st, ast.Assign) and "fields." in ast.unparse(st.value) for st in cls.body):
            continue
        inherit = vals.get("_inherit")
        if inherit and name in (ast.literal_eval(inherit.value) if isinstance(inherit.value, (ast.Constant, ast.List)) else []):
            continue
        # a base other classes of the file copy (_name = 'b', _inherit = name) that no view or action opens: only its
        # copies are used, each with its own rows (l10n_es_reports 20 aeat_return_submission_wizard.py: the
        # mod111/115/... wizards inherit 'l10n_es_reports.modelos.submission.wizard')
        if name in copied and not re.search(rf"""['">]{re.escape(name)}['"<]""", _module_xml(moddir, vfs)):
            continue
        # ir.model.access.csv names the model by xmlid (model_x_y); 20's ir.access.csv by its dotted name
        # ... or a module that builds on it gives the rows (loyalty's models: sale_loyalty / pos_loyalty), or base
        # does (website's ir.module.module), or the model is only ever used with sudo()
        # ... or, on 20, nothing in the module's XML names it: 20 dropped the load warning for a model without rows (19
        # modules/loading.py "have no access rules") and its internal models dropped the 19 placeholder rows 0,0,0,0
        # (bus.bus, ir.model.inherit, sign.request.item.value): superuser-only on purpose
        roots = tuple(sorted({os.path.dirname(os.path.abspath(moddir).rstrip(os.sep))} |
                             ({os.path.join(src, "addons"), os.path.join(src, "odoo", "addons")} if src else set())))
        if f"model_{name.replace('.', '_')}" not in acl and not re.search(rf"(^|,){re.escape(name)}(,|$)", acl, re.M) \
                and not ({name, f"model_{name.replace('.', '_')}"} & _acl_everywhere(roots)) \
                and not _sudo_only(name, moddir) \
                and not (project.major(src) >= 20 and _core_module(moddir) and not re.search(
                    rf"""['">]{re.escape(name)}['"<]|\bmodel_{re.escape(name.replace('.', '_'))}\b""", _module_xml(moddir, vfs))):
            hint = access_hint(src)       # the exact header and a core row of THIS version
            out.append((name_node.lineno, "WARN", "access", f"new model {name!r} has no row in security/*.csv: only "
                                                           f"the superuser can use it (add access rows{': ' + hint if hint else ''})"))
    return out


def check_refs(ix, lines, added, mod, py=False):
    out, deps = [], closure(ix, mod)
    masked = fns = None
    for ln in sorted(added):
        text = lines[ln - 1] if ln <= len(lines) else ""
        for m in REF.finditer(text):
            other = m.group(1)
            # env.ref('x.y', False) / raise_if_not_found=False: a soft dependency, the code handles a missing x
            if re.match(r"\s*,\s*(False\b|raise_if_not_found\s*=\s*False)", text[m.end():]):
                continue
            if other not in deps and other in ix.root_of and not _auto_with(ix, other, deps) and py:
                if masked is None:
                    from .verify_flow import _mask_strings
                    masked = _mask_strings("\n".join(lines)).split("\n")
                    try:
                        fns = [n for n in ast.walk(ast.parse("\n".join(lines))) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
                    except SyntaxError:
                        fns = []
                # the ref sits in a string this code writes out, not runs (web_studio 18 export.py: eval="obj().env.ref(
                # 'website.default_website')" of an exported data file)
                if masked[ln - 1][m.start():m.start() + 1] == " " and text[m.start()] != " ":
                    continue
                # the function tests a field of a module that brings `other` along (l10n_es_edi_facturae 19:
                # fields_get(['account_return_periodicity']) is account_reports', and l10n_es_reports auto-installs
                # with l10n_es + account_reports)
                fn = min((f for f in fns if f.lineno <= ln <= (f.end_lineno or f.lineno)),
                         key=lambda f: (f.end_lineno or f.lineno) - f.lineno, default=None)
                body = "\n".join(lines[fn.lineno - 1:fn.end_lineno or fn.lineno]) if fn else ""
                gmods = {r[0] for g in ({a or b for a, b in GUARD.findall(body)} | _soft_field_guards(body)) for r in ix.q(
                    "select c.module from members m join classes c on c.id = m.class_id where m.name = ?", (g,))}
                if any(other in closure(ix, g) or _auto_with(ix, other, deps | closure(ix, g)) for g in gmods):
                    continue
            if other not in deps and other in ix.root_of and not _auto_with(ix, other, deps):
                out.append((ln, "WARN", "depends", f"refers to {other}.*, but {mod} does not depend on {other}: "
                                                   "add it to depends in __manifest__.py"))
    return out


def check_foreign(ix, lines, added, mod, vfs):
    """Python code that USES another module without depending on it: (1) _inherit of a model that only modules
    outside depends define, (2) reads of fields (also through relations: a.b.c) defined only outside depends."""
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    from .verify_module import framework_method
    out, deps, types, extra = [], closure(ix, mod), Types(ix), pending_fields(vfs, ix)
    seen_null = set()
    from .verify_flow import _mask_strings
    masked = _mask_strings("\n".join(lines)).split("\n")
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        vals = {t.id: (s.value, s.lineno) for s in cls.body if isinstance(s, ast.Assign)
                for t in s.targets if isinstance(t, ast.Name)}     # `_name = _description = 'x'` too
        inh = vals.get("_inherit")
        parents = []
        if inh and isinstance(inh[0], ast.Constant):
            parents = [inh[0].value]
        elif inh and isinstance(inh[0], ast.List):
            parents = [e.value for e in inh[0].elts if isinstance(e, ast.Constant)]
        own = vals.get("_name")
        model = own[0].value if own and isinstance(own[0], ast.Constant) else (parents[0] if parents else None)
        if inh and inh[1] in added:
            for p in parents:
                definers = {r[0] for r in ix.q("select c.module from classes c where c.model = ? and c.kind = 'define'", (p,))}
                if definers and not definers & deps:
                    out.append((inh[1], "WARN", "depends", f"_inherit {p!r}: defined in {', '.join(sorted(definers))}, which "
                                                           f"{mod} does not depend on (is that module even used here?): add it to 'depends', or inherit the model the project really uses"))
        if not model:
            continue
        helpers = {f.name: "\n".join(lines[f.lineno - 1:f.end_lineno or f.lineno]) for f in cls.body
                   if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for node in ast.walk(cls):
            if not (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))):
                continue
            body = "\n".join(lines[node.lineno - 1:node.end_lineno or node.lineno])
            dead = _dead_hook_lines(node, helpers)
            self_alias = set(re.findall(r"^[ \t]*(\w+)\s*=\s*self(?:\.(?:with_\w+|sudo)\([^()\n]*(?:\([^()\n]*\)[^()\n]*)*\))*[ \t]*$", body, re.M))
            # only variables whose model is provable (self, `for line in self.order_line`, ...): any other
            # lowercase name (a datetime, a dict, a record of another model) would be typed as this class's model
            roots = types.roots(body, model)
            # `'x' in self._fields` / hasattr(rec, 'x'): a soft dependency the code already guards
            guarded = {a or b for a, b in GUARD.findall(body)} | _soft_field_guards(body)
            env_guarded = set(re.findall(r"""['"]([\w.]+)['"]\s+(?:not\s+)?in\s+[\w.]*\benv(?:\.registry)?\b(?!\s*\[)""", body))
            # env.get('x') / env.registry.get('x') test the model too; an xml id read softly, or an installed-module
            # check, tests the module itself
            env_guarded |= set(re.findall(r"""\benv(?:\.registry)?\.get\(\s*['"]([\w.]+)['"]""", body))
            mod_guarded = set(re.findall(r"""\.ref\(\s*['"](\w+)\.\w+['"]\s*,\s*(?:raise_if_not_found\s*=\s*)?False\b"""
                                         r"""|(?:_is_installed|module_installed|ensure_installed)\(\s*['"](\w+)['"]""", body))
            mod_guarded = {a or b for a, b in mod_guarded}
            # 'base_vat' in self.env['ir.module.module']._installed() (partner_autocomplete 19)
            mod_guarded |= set(re.findall(r"""['"](\w+)['"]\s+(?:not\s+)?in\s+[^\n]*\._installed\(\)""", body))
            # ir.module.module looked up by name (its state tested), base.module_x, a settings toggle module_x read;
            # also inside a helper of the same class the body calls (delivery_envia 20 stock_picking.py:
            # self._envia_needs_l10n_br_edi() tests l10n_br_edi_stock's state)
            mods_re = r"""\.ref\(\s*['"]base\.module_(\w+)['"]|\bmodule_(\w+)\b"""
            mods_more = r"""|\._get\(\s*['"](\w+)['"]|\(\s*['"]name['"]\s*,\s*['"]=['"]\s*,\s*['"](\w+)['"]\s*\)"""
            for text in [body] + [helpers[h] for h in set(re.findall(r"\bself\.(_\w+)\(", body)) if h in helpers]:
                rx = mods_re + mods_more if "ir.module.module" in text else mods_re
                mod_guarded |= {next(g for g in t if g) for t in re.findall(rx, text)}
            # 'x' in record: a record answers from its _fields, the same soft check as 'x' in rec._fields
            if roots:
                guarded |= set(re.findall(rf"""['"](\w+)['"]\s+(?:not\s+)?in\s+(?:{'|'.join(map(re.escape, roots))})(?:\.\w+)*\b(?![.\[(])""",
                                          body))
            chain_re = re.compile(rf"(?<![\w.])({'|'.join(map(re.escape, roots))})\.((?:[a-z_][a-z0-9_]*\.)*[a-z_][a-z0-9_]*)")
            for ln in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                if ln not in added or ln > len(lines):
                    continue
                code = lines[ln - 1].split("#")[0]
                for mm in chain_re.finditer("" if ln in dead else code):
                    var, chain = mm.groups()
                    cur, many = roots[var], False
                    # null-case is about READING an empty value on one record: not a write (`line.date_planned = d`),
                    # not text in a string (SQL), not a filtered() predicate (an empty value just drops the record)
                    before = (lines[ln - 2] if ln > 1 else "") + "\n" + code[:mm.start()]
                    i = before.rfind("filtered(")
                    # ... nor `self` of a one-record method (ensure_one), or its alias `line = self.with_company(...)`: its
                    # caller picks the record (a product line for _get_rental_pricing_description, sale 18
                    # _reset_price_unit after `if not line.product_id`); the rule is about loops over every line of an order
                    no_null = (masked[ln - 1][mm.start():mm.start() + 1] == " ") or \
                        (i >= 0 and before[i:].count("(") > before[i:].count(")")) or \
                        ((var == "self" or var in self_alias) and "self.ensure_one()" in body)
                    written = chain.split(".")[-1] if re.match(r"\s*=(?!=)", code[mm.end():]) else None
                    segs = chain.split(".")
                    for k, seg in enumerate(segs):
                        if not cur or seg in extra.get(cur, ()) or seg in guarded:
                            break
                        hits = member_hits(ix, cur, seg)[0]
                        # create / write / get_base_url live on the ORM (or on model 'base'): every model has them,
                        # whatever other modules override them
                        if any(h["module"] == FRAMEWORK or h["model"] == "base" for h in hits) or framework_method(ix, seg):
                            if all(h["kind"] == "method" for h in hits):
                                break
                            cur = types.comodel(cur, seg)
                            continue
                        # test modules define nothing real, except for themselves (test_access_rights 18 models.py
                        # reads the currency_id its own res.partner class adds)
                        hits = [h for h in hits if not h["module"].startswith("test_") or h["module"] == mod]
                        defs = {h["module"] for h in hits}
                        if not defs:
                            break
                        # the body already checks a field of that same module ('bom_ids' in product._fields guards
                        # mrp.bom.type in its filtered()): a soft dependency, not a missing depends
                        if not defs & deps and guarded and any(_guard_needs(ix, g, defs, cur) for g in guarded):
                            break
                        # `if 'stock.quant' not in self.env: return`: a model of that module checked in the registry
                        if not defs & deps and env_guarded and {r[0] for g in env_guarded for r in ix.q(
                                "select c.module from classes c where c.model = ? and c.kind = 'define'", (g,))} & defs:
                            break
                        # ... or it is guarded on the module, or that module is auto_install on my depends alone
                        if not defs & deps and (defs & mod_guarded or defs & _auto_closure(ix, deps)):
                            break
                        # a plain class attribute (`_order = ...`) is not indexed, only the @property overrides of it
                        if not defs & deps and all(h["kind"] == "method" for h in hits) and _class_attr(ix, cur, seg, deps):
                            break
                        # every caller of this method (a compute= of that module's field, a call in a module that
                        # depends on it) only runs with that module installed
                        if not defs & deps and _only_reached_with(ix, node.name, frozenset(defs)):
                            break
                        if not defs & deps:
                            what = "calls" if all(h["kind"] == "method" for h in hits) else "reads"
                            # a CORE module cannot just take a new depends; the code goes in
                            # the bridge module that depends on both, or is guarded
                            core = any(n == mod and project.is_core(r, ix.src) for _p, r, n, _s in ix.paths)
                            advice = (f"in core, move this code to a module that depends on both {mod} and "
                                      f"{sorted(defs)[0]} (a bridge like {mod.split('_')[0]}_{sorted(defs)[0].split('_')[0]}), or "
                                      f"guard it with '{seg}' in {cur}._fields" if core else
                                      "add it to depends IN your diff (a depends entry is part of the fix; only a version bump needs approval)")
                            out.append((ln, "WARN", "depends", f"{what} {cur}.{seg}, defined only in {', '.join(sorted(defs))}, "
                                                               f"which {mod} does not depend on: {advice}"))
                            break
                        if all(h["kind"] == "method" for h in hits):
                            break
                        # an empty value reads as False / an empty recordset and raises nothing (`.name`, `==`, `in`,
                        # `or`, a plain assignment): only a method called on it can fail or silently do nothing
                        # (`line.product_uom._compute_quantity(...)` on a section line)
                        call = segs[k + 1] if k == len(segs) - 2 and code[mm.end():].lstrip().startswith("(") else None
                        # through a One2many / Many2many (order.order_line.product_id) the empty values drop out of the set
                        # ensure_one() on it states the method needs that value: the raise is the intent (sale_stock_renting)
                        if call and call not in EMPTY_SAFE and call != "ensure_one" and (cur, seg) not in seen_null \
                                and not no_null and not many and seg != written:
                            hit = null_constraint(ix, cur, seg)
                            if hit and _callee_takes_empty(ix, types.comodel(cur, seg), call):
                                hit = None
                            # the records come from a helper of this class that filters (sale_loyalty 18:
                            # order_lines = self._get_not_rewarded_order_lines(), which keeps lines with a product_id)
                            if hit and _origin_excludes(body, var, seg, hit[1], helpers):
                                hit = None
                            if hit and (_origin_excludes(body, var, seg, hit[1]) or
                                        _guarded_above(lines[node.lineno - 1:ln], seg, hit[1], _related_siblings(ix, cur, hit[0]))):
                                hit = None
                            if hit and (var == "self" or var in self_alias) and _callers_guard(ix, node.name, seg, hit[1]):
                                hit = None
                            if hit:          # once per field and file: a guarded use above says nothing of this one
                                seen_null.add((cur, seg))
                                out.append((ln, "WARN", "null-case", f"calls {call}() on {hit[0]}, which a SQL constraint "
                                            f"forces to be EMPTY in some records:{hit[1].split('[')[0].strip()[:160]}: on an "
                                            "empty value that call fails or does nothing: guard it or handle that case"))
                        many = many or any(h["kind"] in ("One2many", "Many2many") for h in hits)
                        cur = types.comodel(cur, seg)
    return sorted(set(out))


_AUTO = {}


def _guard_needs(ix, name, defs, model=None):
    """A guard on field / method `name` holds only when a module of `defs` is installed: every module defining it is
    one of them or depends on one ('payment_provider_id' in ..._fields is account_payment, which depends on payment).
    With `model`, the modules defining it on that model count when there are any (l10n_de_pos_cert 18:
    hasattr(self, 'is_reward_line') is pos_loyalty's on pos.order.line, though sale_loyalty has one on sale.order.line)."""
    q = "select c.module from members m join classes c on c.id = m.class_id where m.name = ?"
    mods = {r[0] for r in ix.q(q + " and c.model = ?", (name, model))} if model else set()
    mods = mods or {r[0] for r in ix.q(q, (name,))}
    return bool(mods) and all(m in defs or closure(ix, m) & defs for m in mods)


def _soft_field_guards(body):
    """Field names the body tests softly beyond GUARD: `rec._fields.get('x')`, `'x' in self.env['m']._fields`,
    `'x' in self.env['m']` (repair 20: 'service_policy' not in self.env['product.template']),
    `env['m'].fields_get(['x'])` (l10n_es_edi_facturae 18: account_reports' account_tax_periodicity)."""
    out = set(re.findall(r"""_fields\.get\(\s*['"](\w+)['"]""", body))
    out |= set(re.findall(r"""['"](\w+)['"]\s+(?:not\s+)?in\s+[\w.]*\benv\[[^\]]+\](?:\._fields\b|(?![.\[(]))""", body))
    for args in re.findall(r"""\.fields_get\(\s*(?:allfields\s*=\s*)?\[([^\]]*)\]""", body):
        out |= set(re.findall(r"""['"](\w+)['"]""", args))
    return out


def _dead_hook_lines(fn, helpers):
    """Lines of `fn` that only run when another module overrides a hook: `x = self._hook()` then `if x:`, or
    `if self._hook():`, where this class's own _hook only returns a falsy constant (purchase_mrp purchase.py:
    _get_sale_order_line_product() returns False here; sale_purchase_stock's override returns the line)."""
    def falsy_hook(call):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and
                isinstance(call.func.value, ast.Name) and call.func.value.id == "self"):
            return False
        src = helpers.get(call.func.attr)
        try:
            body = ast.parse(textwrap.dedent(src)).body[0].body if src else []
        except SyntaxError:
            return False
        body = [b for b in body if not (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant))]
        return len(body) == 1 and isinstance(body[0], ast.Return) and (
            body[0].value is None or isinstance(body[0].value, ast.Constant) and not body[0].value.value)
    hooked = {t.id for st in ast.walk(fn) if isinstance(st, ast.Assign) and falsy_hook(st.value)
              for t in st.targets if isinstance(t, ast.Name)}
    dead = set()
    for st in ast.walk(fn):
        if isinstance(st, ast.If) and (isinstance(st.test, ast.Name) and st.test.id in hooked or falsy_hook(st.test)):
            dead |= set(range(st.body[0].lineno, (st.body[-1].end_lineno or st.body[-1].lineno) + 1))
    return dead


def _only_reached_with(ix, name, defs):
    """Every use of method `name` in the checkout (tests, its defs and super() calls left out) sits in a module that is
    one of `defs` or depends on one: the method never runs without them (sale_mrp's _compute_sale_price is only the
    compute of stock_delivery's sale_price). No use at all proves nothing (called by a built name)."""
    import subprocess
    roots = [r for r in getattr(ix, "roots", None) or [] if os.path.isdir(r)]
    if not roots or name.startswith("__"):
        return False
    cache = ix.__dict__.setdefault("_only_reached", {})
    if (name, defs) in cache:
        return cache[(name, defs)]
    r = subprocess.run(["grep", "-rnwE", "--include=*.py", "--include=*.xml", "--include=*.js", re.escape(name), *roots],
                       capture_output=True, text=True)
    used = False
    for hit in r.stdout.splitlines():
        f, _ln, line = hit.split(":", 2)
        if "/tests/" in f or re.match(rf"\s*(async\s+)?def\s+{re.escape(name)}\b", line) \
                or re.search(rf"super\([^)]*\)\.{re.escape(name)}\(", line):
            continue
        m = next((n for p, _r, n, _s in ix.paths if f.startswith(p)), None)
        if not m or not closure(ix, m) & defs:
            cache[(name, defs)] = False
            return False
        used = True
    cache[(name, defs)] = used
    return used


def _auto_closure(ix, deps):
    """deps plus every auto_install module Odoo installs with them, transitively (stock_account on stock + account,
    then sale_stock on sale + stock_account)."""
    key = frozenset(deps)
    cache = ix.__dict__.setdefault("_auto_closure", {})
    if key not in cache:
        cur, grew = set(deps), True
        while grew:
            grew = False
            for m in list(ix.root_of):
                if m not in cur and _auto_with(ix, m, cur):
                    cur |= closure(ix, m)
                    grew = True
        cache[key] = cur
    return cache[key]


def _class_attr(ix, model, name, mods):
    """`name` is assigned at class level on `model` (or its parents) in one of `mods`, or on the ORM's BaseModel."""
    from .cmd_where import chain_models
    from .index import FRAMEWORK
    models = chain_models(ix, model)
    rows = ix.q(f"select file, line, end from classes c join active a using(root, module) where c.model in "
                f"({','.join('?' * len(models))}) and c.module in ({','.join('?' * len(mods))})", (*models, *mods))
    rows += ix.q("select file, line, end from pydefs where module = ? and kind = 'class' and name = 'BaseModel'", (FRAMEWORK,))
    for f, a, b in rows:
        try:
            body = "".join(open(f, encoding="utf-8", errors="ignore").readlines()[a - 1:b])
        except OSError:
            continue
        if re.search(rf"^ {{4}}{re.escape(name)}\s*(:[^=\n]+)?=(?!=)", body, re.M):
            return True
    return False


def _auto_with(ix, other, deps):
    """`other` is auto_install and everything it waits for is in deps (my depends closure): Odoo installs it whenever
    my module is. An enterprise module never comes with a community one (the enterprise folder may be absent)."""
    root = ix.root_of.get(other)
    if (root, other) not in _AUTO:
        try:
            man = ast.literal_eval(open(os.path.join(root, other, "__manifest__.py"), encoding="utf-8").read()) if root else {}
        except (OSError, SyntaxError, ValueError):
            man = {}
        ai = man.get("auto_install") if isinstance(man, dict) else None
        need = set(man.get("depends") or ["base"]) if ai is True else set(ai) if isinstance(ai, (list, tuple)) else None
        _AUTO[(root, other)] = (need, "enterprise" in os.path.basename(os.path.normpath(root or "")))
    need, ent = _AUTO[(root, other)]
    mine_ent = any("enterprise" in os.path.basename(os.path.normpath(ix.root_of.get(m) or "")) for m in deps)
    return need is not None and need <= deps and (mine_ent or not ent)


# recordset methods that work on an empty recordset (they return an empty one, or nothing to do)
EMPTY_SAFE = {"sudo", "with_context", "with_company", "with_user", "with_env", "with_prefetch", "filtered",
              "filtered_domain", "mapped", "sorted", "grouped", "exists", "browse", "search", "search_count", "union",
              "write", "unlink", "read", "invalidate_recordset", "_read_group", "read_group", "concat", "fetch", "ids",
              # an empty recordset checks the model-level right (orm models.py check_access docstring; documents 20
              # _onchange_attachment_id: self.attachment_id.check_access('read'))
              "check_access", "has_access", "check_access_rights", "check_access_rule"}


def _guarded_above(fn_lines, seg, constraint, extra=()):
    """The function tests the value (or a field its constraint ties it to: display_type, or one of `extra`) before this
    line: `if not line.product_id: continue`, `if line.display_type:`, `x.f and ...`, a filtered() on it."""
    names = {seg} | set(extra) | set(re.findall(r"\b([a-z_][a-z0-9_]*)\b", (constraint or "").split(":", 1)[-1])) - SQL_WORDS
    f = rf"\.(?:{'|'.join(map(re.escape, sorted(names)))})\b(?!\.\w+\s*\()"     # the call itself is no test
    text = "\n".join(x.split("#")[0] for x in fn_lines)
    # (`bool(self.product_id) and self.product_id._is_published()`: website_sale 20 sale_order_line.py)
    return bool(re.search(rf"^\s*(?:el)?(?:if|while)\b[^:\n]*(?:\n[^:\n]*){{0,3}}{f}|{f}\)?\s+(?:or|and)\b|\b(?:or|and)\s+(?:not\s+)?[\w.]*{f}"
                          rf"|filtered\([^\n]*{f}", text, re.M))


def _callee_takes_empty(ix, model, method, depth=0):
    """Every definition of `method` on `model` handles an empty recordset itself: it starts with `if not self: return`
    (uom 18 _compute_quantity: `if not (self and qty and to_unit): return qty`) or never reads the records, only
    self.env (uom 20 compare / is_zero: the precision of 'Product Unit'), or only hands them on: the same method on a
    field of self that takes empty, a field of self joined with `|` (product.product 20 _get_available_uoms:
    self.product_tmpl_id._get_available_uoms() | self.extra_uom_ids)."""
    if (model, method) in _TAKING:
        return True               # a cycle (res.partner -> user_ids -> res.users, delegated to res.partner) adds no raise
    _TAKING.add((model, method))
    try:
        return _all_take_empty(ix, model, method, depth)
    finally:
        _TAKING.discard((model, method))


_TAKING = set()


def _all_take_empty(ix, model, method, depth):
    hits = [h for h in member_hits(ix, model, method)[0] if h["kind"] == "method"] if model else []
    for h in hits:
        try:
            src = "".join(open(h["file"], encoding="utf-8", errors="ignore").readlines()[h["line"] - 1:h["end"]])
            fn = ast.parse(textwrap.dedent(src)).body[0]
        except (OSError, SyntaxError, IndexError, TypeError):
            return False
        body = [b for b in fn.body if not (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant))]
        first = body[0] if body else None
        if isinstance(first, ast.If) and first.body and isinstance(first.body[0], ast.Return) and \
                re.search(r"^not \(?self\b|\bor not self\b|^not self\b", ast.unparse(first.test)):
            continue
        up = {id(k): n for b in body for n in ast.walk(b) for k in ast.iter_child_nodes(n)}
        if not all(_self_use_takes_empty(ix, n, up, model, method, depth)
                   for n in (n for b in body for n in ast.walk(b) if isinstance(n, ast.Name) and n.id == "self")):
            return False
    return bool(hits)


def _self_use_takes_empty(ix, node, up, model, method, depth):
    """This use of self raises nothing on an empty recordset: self.env, field reads (False / empty on no record:
    product 18 get_product_multiline_description_sale reads display_name), recordset-safe calls on the way, the same
    method on a field of self that takes empty (bus 20 res.partner _bus_channels -> user_ids._bus_channels()), a
    field joined with `|`, `return self` (bus.listener.mixin), a loop over it, a truth test, super(..., self)."""
    cur, read = model, False
    while True:
        a = up.get(id(node))
        if isinstance(a, ast.Attribute) and a.value is node:
            if a.attr == "env":
                return True
            b = up.get(id(a))
            if isinstance(b, ast.Call) and b.func is a:
                if a.attr in EMPTY_SAFE:
                    node = b
                    continue
                return a.attr == method and read and depth < 2 and _callee_takes_empty(ix, cur, method, depth + 1)
            if not cur or not (a.attr in ("id", "ids", "display_name", "_origin") or any(
                    h["kind"] != "method" for m in (cur, "base") for h in member_hits(ix, m, a.attr)[0])):
                return False
            cur, read, node = Types(ix).comodel(cur, a.attr), True, a
            continue
        if isinstance(a, ast.BinOp) and isinstance(a.op, ast.BitOr):
            return True
        if isinstance(a, ast.Subscript) and a.value is node and isinstance(a.slice, ast.Slice):
            node = a
            continue
        return read or isinstance(a, (ast.Return, ast.BoolOp, ast.UnaryOp, ast.If, ast.IfExp)) \
            or isinstance(a, ast.For) and a.iter is node \
            or isinstance(a, ast.Call) and getattr(a.func, "id", "") == "super"


def _related_siblings(ix, model, why):
    """The fields of `model` related through the same many2one as a null value (documents 20 documents.document raw
    and mimetype, both related to attachment_id): a test on one of them is a test on the link."""
    m = re.search(r"\(related through [\w.]+\.(\w+)\)", why or "")
    if not m:
        return set()
    rows = ix.q("select m.name, m.code from members m join classes c on c.id = m.class_id where c.model = ? and "
                "m.kind != 'method'", (model,))
    return {m.group(1)} | {n for n, code in rows if re.search(rf"related\s*=\s*['\"]{m.group(1)}\.", code or "")}


SQL_WORDS = {"check", "is", "null", "not", "and", "or", "coalesce", "in", "true", "false", "when", "then", "else",
             "end", "case", "like", "between", "unique", "exclude", "using", "with", "where"}


def _origin_excludes(body, var, seg, constraint, helpers=None):
    """The records in `var` cannot hold the empty case: they come from a filtered() on the constraint's switch field
    (`not l.display_type`) or from a search whose domain sets the field (('product_id', 'in', ids)). Followed one loop
    back (`for line in lines:` to `lines = ...`). Both reads of a connector were flagged with the filter in place."""
    switch = re.search(r"CHECK\(\s*(\w+)\s+IS\s+(?:NOT\s+)?NULL", constraint or "")
    # every other field the constraint ties the read one to (COALESCE(res_model, '') <> '' AND res_id IS NOT NULL)
    others = set(re.findall(r"\b([a-z_][a-z0-9_]*)\b", (constraint or "").split(":", 1)[-1])) - {seg} - SQL_WORDS
    names, origin = [var], ""
    # the loop's own iterable (`for a in self.filtered(lambda a: a.res_model in X):`)
    inline = re.search(rf"\bfor\s+{re.escape(var)}\s+in\s+(.+?):[ \t]*$", body, re.M)
    origin += "\n" + inline.group(1) if inline else ""
    for _ in range(2):
        for name in names:
            m = re.search(rf"^[ \t]*{re.escape(name)}\s*=\s*(?!=)(.+)$", body, re.M)
            if m:
                from .types import full_expr
                origin += "\n" + full_expr(body, *m.span(1))
        names = re.findall(rf"\bfor\s+{re.escape(var)}\s+in\s+(\w+)\b", body)
    # a helper of the same class the origin calls returns the records (helpers: method name -> its source)
    origin += "".join("\n" + helpers[h] for h in set(re.findall(r"\bself\.(_\w+)\(", origin)) if h in (helpers or {}))
    if switch and re.search(rf"filtered\([^\n]*\b{switch.group(1)}\b", origin):
        return True
    if any(re.search(rf"filtered\((?![^\n]*\bnot\s+\w+\.{o}\b)[^\n]*\.{o}\b", origin) for o in others | {seg}):
        return True
    # order lines reached through a procurement link (move.sale_line_id, so_line.purchase_line_ids, a search on
    # sale_line_id) were made for a product: a section / note line never gets a move or a linked line
    if re.search(r"\b(?:sale|purchase)_line_ids?\b", origin):
        return True
    # search(domain): the domain variable's own assignments (odoo20 purchase product.py:122 builds it with Domain.AND)
    for d in set(re.findall(r"\.search\(\s*(\w+)\s*[,)]", origin)):
        for m in re.finditer(rf"^[ \t]*{re.escape(d)}\s*=\s*(?!=)(.+)$", body, re.M):
            from .types import full_expr
            origin += "\n" + full_expr(body, *m.span(1))
    # a domain that sets the read field, or a field the constraint empties together with it (a section line has no
    # product_id: ('product_id', 'in', ids) leaves no section lines); tuple or Domain(...) form
    keys = "|".join(re.escape(f) for f in {seg} | {o for o in others if re.search(rf"\b{o}\s+IS\s+NULL", constraint or "")
                                                        and not (switch and o == switch.group(1))})
    return bool(re.search(rf"""[(]\s*['"](?:{keys})['"]\s*,\s*['"](?:in|=|child_of)['"]\s*,\s*(?!False|None)""", origin)
                or re.search(rf"""[(]\s*['"](?:{keys})['"]\s*,\s*['"]!=['"]\s*,\s*(?:False|None)""", origin))


def cross(path, lines, added, vfs=None):
    """-> [(line, level, rule, message)] for one file (real or virtual)."""
    vfs = vfs or {}
    moddir = module_of(path)
    if not moddir or not added:
        return []
    try:
        ix = index_for(path)
    except (Exception, SystemExit):  # noqa: BLE001  (no index possible: the per-line checks still run)
        return []           # resolve_roots raises SystemExit outside a checkout: it would end the whole run
    if not ix:
        return []
    mod = os.path.basename(moddir)
    out = check_registration(ix, path, lines, added, moddir, vfs)
    if path.endswith(".xml"):
        out += check_view_fields(ix, path, lines, added, mod, vfs)
    if path.endswith((".xml", ".py")):
        out += check_refs(ix, lines, added, mod, path.endswith(".py"))
    if path.endswith(".py"):
        out += check_paths(ix, lines, added, mod, vfs)
        out += check_foreign(ix, lines, added, mod, vfs)
        out += check_demo_refs(ix, path, lines, added)
    from .verify_module import check_new_code
    try:
        out += check_new_code(ix, path, lines, added, moddir, vfs)
    except Exception:  # noqa: BLE001  (one broken check must not silence the others)
        if os.environ.get("ODOO_AGENT_DEBUG"):
            import traceback
            traceback.print_exc()
    return own_pending(_once_per_name(out), moddir, vfs)    # the module's own names not written yet, said as such


# ── two rules (chained calls in a model, env[...] calls anywhere) both found set_param missing on one line, so the agent
# read the same error twice in one message: one finding per line and missing name ──
def _once_per_name(out):
    seen, keep = set(), []
    for f in out:
        m = re.search(r"has no (?:method|field) '(\w+)'", f[3]) if f[2] == "api" else None
        if m and (f[0], m.group(1)) in seen:
            continue
        if m:
            seen.add((f[0], m.group(1)))
        keep.append(f)
    return keep


# ── 19+ load no demo data unless --with-demo (odoo/tools/config.py): a test that env.ref()s a demo-only record
# (base.user_demo) stops in setUpClass with "External ID not found" on a database without demo (the default; a few
# core tests do ref demo records, 31 lines of 2580 test files, so a WARN); seen in a build (a test run lost) ──
DEMO_FILE = re.compile(r"(?:^|/)demo/|demo[^/]*\.xml$")


def check_demo_refs(ix, path, lines, added):
    ver = project.major(getattr(ix, "src", None))
    if "/tests/" not in path or ver < 19:
        return []
    from .odoo_verdicts import odoo_own
    if odoo_own(module_of(path), getattr(ix, "src", None)):
        return []           # Odoo's own tests run with demo data (its CI installs it): only the user's tests lack it
    out = []
    for ln in sorted(added):
        text = lines[ln - 1] if ln <= len(lines) else ""
        for m in REF.finditer(text):
            if re.match(r"\s*,\s*(False\b|raise_if_not_found\s*=\s*False)", text[m.end():]):
                continue
            xid = f"{m.group(1)}.{m.group(2)}"
            files = [r[0] for r in ix.q("select file from records where xid = ?", (xid,))]
            if files and all(DEMO_FILE.search(f) for f in files):
                out.append((ln, "WARN", "demo-ref", f"{xid} is demo data, which Odoo {ver} loads only with --with-demo "
                            "(off by default): on a database without it (most project databases) the test stops with "
                            "'External ID not found'. Create the record the test needs in setUpClass"))
    return out



# ── null-case: a private helper whose callers all test the value first: the records never hold the empty case
# (sale_purchase sale_order_line.py _purchase_service_match_supplier <- _purchase_service_create <- a loop under
# `if line.product_id.service_tracking == 'subcontract'`, or write()'s filtered() on that same test) ──
_ENV_CALL = re.compile(r"\.(?:with_company|with_context|with_user|with_env|sudo)\((?:[^()]|\([^()]*\))*\)")


def _callers_guard(ix, name, seg, constraint, depth=0):
    """Every call of private method `name` in the checkout (tests left out) tests `seg` (or a field its constraint ties
    to it) above the call in its function, or sits in another private method whose own callers do (three levels up:
    write() filters, _purchase_increase_ordered_qty -> _purchase_service_create -> _purchase_service_match_supplier).
    A use that is no `.name(` call (a string, a JS / XML reference) or no call at all proves nothing."""
    import subprocess
    roots = [r for r in getattr(ix, "roots", None) or [] if os.path.isdir(r)]
    if not roots or not re.match(r"_(?!_)", name) or depth > 2:
        return False
    r = subprocess.run(["grep", "-rnw", "--include=*.py", "--include=*.xml", "--include=*.js", name, *roots],
                       capture_output=True, text=True)
    seen = False
    for hit in r.stdout.splitlines():
        f, ln, line = hit.split(":", 2)
        if "/tests/" in f or re.match(rf"\s*(async\s+)?def\s+{name}\b", line) or re.search(rf"super\([^)]*\)\.{name}\(", line):
            continue
        if not f.endswith(".py") or not re.search(rf"\.{name}\(", line):
            return False
        text = open(f, encoding="utf-8", errors="ignore").read().split("\n")[:int(ln)]
        ind = len(line) - len(line.lstrip())
        start = next((i for i in range(len(text) - 1, -1, -1) if re.match(r"\s*(async\s+)?def\s", text[i])
                      and len(text[i]) - len(text[i].lstrip()) < ind), None)
        if start is None:
            return False
        fn = [_ENV_CALL.sub("", x) for x in text[start:]]       # r.product_id.with_company(c).service_tracking
        caller = re.match(r"\s*(?:async\s+)?def\s+(\w+)", text[start]).group(1)
        if not (_guarded_above(fn, seg, constraint) or _callers_guard(ix, caller, seg, constraint, depth + 1)):
            return False
        seen = True
    return seen
