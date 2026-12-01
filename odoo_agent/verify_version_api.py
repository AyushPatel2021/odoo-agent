"""Version API checks: calls and values that work in one Odoo version and break in another, each read from the
source of the Odoo version the module runs on (17 to 20). Added lines only; a version where the code works gets
nothing.

  uom-rounding        <x>uom<..>.rounding on 20: uom.uom has no rounding (odoo20 addons/uom/models/uom_uom.py:108-128
                      round / compare / is_zero); 17 / 18 uom_uom.py:66 a field, 19 :39 a computed one: quiet there
  activity-type       activity_schedule(<an id / a record / a number>, ...): its first argument is the activity type's
                      XML ID, split on '.' (base/models/ir_model.py _xmlid_lookup: 17 :2209, 18 :2293, 19 :2301,
                      20 :2355): "'int' object has no attribute 'split'"
  orm-call-ids        orm.call(model, method) / orm.call(model, method, []) of a method that is not @api.model:
                      call_kw takes args[0] as the ids (17 odoo/api.py:465, 20 odoo/service/model.py:43): IndexError
  bs-prefix           var(--bs-x) in a module's style when every bundle it is in compiles Bootstrap with $variable-prefix:
                      '' (17-20 web/static/src/scss/bootstrap_overridden.scss in web._assets_backend_helpers; the
                      frontend gets it from website / 19+ html_editor), so --bs-x is never defined and the rule does
                      nothing (WARN). A bundle that keeps bs- (odoo20 web_studio.report_assets, frontdesk): quiet
  settings-menu       a menu opening res.config.settings for users outside base.group_system: its only ACL row is
                      base.group_system (base/security/ir.access.csv:117 on 20, ir.model.access.csv on 17-19) (WARN)
  append-only-acl     write / unlink always raise (an append-only log) but the ACL gives create / write / delete to
                      non-system groups: anyone can create fake entries over RPC (WARN)
  search-scalar       a search= method that does arithmetic with `value` and handles no 'in': 19+ turn '=' into 'in'
                      with an OrderedSet (odoo/orm/domains.py _operator_equal_as_in, 19 :1300 / 20 :1349; fields.py
                      19 :148 / 20 :156 "all '=' are transformed to 'in'"): timedelta(days=OrderedSet([5])) raises
  icon (js)           icon: "name" in JS with a name that is not in this version's icon set (verify_icons.py)
  icon (py)           'icon': 'fa-truck' in Python on 20+: Font Awesome shows nothing, the 20 name is given (verify_icons.py)
  emoji-icon          an emoji drawn as an icon in markup (a JS template string, icon: / textContent values; XML in
                      verify_module) where the version's icon set belongs (WARN, verify_icons.py)
"""
import ast
import fnmatch
import glob
import os
import re
import xml.parsers.expat

from .disk_cache import checkout_memo
from .verify_module import _class_models, _module_py_text

MODEL_DECORATORS = {"model", "model_create_multi", "model_create_single"}


def check_version_api(ix, path, lines, added, moddir=None, vfs=None):
    if not moddir or not added or "/tests/" in path:
        return []
    vfs = vfs or {}
    src = getattr(ix, "src", None)
    out = []
    if path.endswith(".py") and not path.endswith("__manifest__.py"):
        try:
            tree = ast.parse("\n".join(lines))
        except SyntaxError:
            return []
        out += check_uom_rounding(ix, lines, added)
        out += check_activity_type(tree, added)
        out += check_append_only(tree, added, moddir, vfs)
        out += check_search_scalar(src, tree, lines, added)
        from .verify_icons import check_icons_py
        out += check_icons_py(ix, lines, added)
    elif path.endswith(".js"):
        out += check_orm_call_ids(lines, added, moddir, vfs)
        from .verify_icons import check_icons_js
        out += check_icons_js(ix, lines, added)
        from .verify_icons import check_emoji_icons
        out += check_emoji_icons(src, path, lines, added)
    elif path.endswith(".xml"):
        out += check_styles(src, lines, added, path)
        if "/static/" not in path:
            out += check_settings_menu(ix, lines, added, moddir, vfs)
    elif path.endswith((".scss", ".css")):
        out += check_styles(src, lines, added, path)
    return out


# ── uom-rounding ──
UOM_ROUNDING = re.compile(r"\b(\w*uom(?:_\w+)?)\s*\.\s*rounding\b")


def check_uom_rounding(ix, lines, added):
    from .cmd_where import member_hits
    hits = [(ln, m) for ln in sorted(added) if 0 < ln <= len(lines)
            for m in UOM_ROUNDING.finditer(lines[ln - 1].split("#")[0]) if not m.group(1).endswith("_qty")]
    if not hits or ix is None or not ix.q("select 1 from classes where model='uom.uom' limit 1") \
            or member_hits(ix, "uom.uom", "rounding")[0]:
        return []                                    # 17-19: uom.uom.rounding is a field (19: computed)
    return [(ln, "ERROR", "uom-rounding", f"{m.group(0)}: uom.uom has no rounding field in this Odoo version (addons/"
             "uom/models/uom_uom.py: the precision is the 'Product Unit' decimal accuracy), so this raises "
             "AttributeError. Use the unit's methods: float_is_zero(q, precision_rounding=u.rounding) -> u.is_zero(q), "
             "float_compare(a, b, precision_rounding=u.rounding) -> u.compare(a, b), float_round(q, "
             "precision_rounding=u.rounding) -> u.round(q)") for ln, m in hits]


# ── activity-type ──
RECORD_CALLS = {"ref", "browse", "search", "create", "sudo", "with_user", "with_context", "filtered", "_get_activity_type"}


def _recordish(node, assigned, depth=0):
    """An id, a number or a record (not an xml id string) as far as the code shows."""
    if isinstance(node, ast.Constant):
        return not isinstance(node.value, str) and node.value is not None
    if isinstance(node, ast.Attribute):
        return node.attr == "id" or node.attr.endswith("_id") or node.attr.endswith("_type")
    if isinstance(node, ast.Call):
        f = node.func
        return isinstance(f, ast.Attribute) and f.attr in RECORD_CALLS
    if isinstance(node, ast.Subscript):
        return isinstance(node.value, ast.Attribute) and node.value.attr == "env"
    if isinstance(node, ast.Name) and depth < 2 and node.id in assigned:
        return all(_recordish(v, assigned, depth + 1) for v in assigned[node.id])
    return False


def check_activity_type(tree, added):
    out = []
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        assigned = {}
        for st in ast.walk(fn):
            if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
                assigned.setdefault(st.targets[0].id, []).append(st.value)
        for call in (n for n in ast.walk(fn) if isinstance(n, ast.Call)):
            if getattr(call.func, "attr", "") != "activity_schedule" or not call.args or call.lineno not in added:
                continue
            arg = call.args[0]
            if _recordish(arg, assigned):
                out.append((call.lineno, "ERROR", "activity-type", f"activity_schedule({ast.unparse(arg)}, ...): the "
                            "first argument is the activity type's XML ID string (e.g. 'mail.mail_activity_data_todo'); "
                            "Odoo splits it on '.' (base/models/ir_model.py _xmlid_lookup), so an id or a record raises "
                            "\"'int' object has no attribute 'split'\" and the whole transaction rolls back. Pass the "
                            f"xml id, or activity_type_id={ast.unparse(arg)} as a keyword"))
    return out


# ── orm-call-ids ──
ORM_CALL = re.compile(r"""\borm(?:\.silent)?\.call\(\s*(?:(["'`])([\w.]+)\1|([\w$.]+))\s*,\s*(["'`])(\w+)\4\s*(\)|,\s*\[\s*\]\s*[,)])""")


def _module_methods(moddir, vfs):
    """{(model, method): is @api.model} for every method the module defines."""
    out = {}
    for _p, text in _module_py_text(moddir, vfs):
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for cls, model in _class_models(tree):
            models = [model] if model else []
            for st in cls.body:          # _inherit = ['a', 'b'] / 'a' with no _name
                if isinstance(st, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "_inherit" for t in st.targets):
                    v = st.value
                    models += [e.value for e in (v.elts if isinstance(v, (ast.List, ast.Tuple)) else [v])
                               if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            for f in cls.body:
                if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    deco = {d.attr for d in f.decorator_list if isinstance(d, ast.Attribute)}
                    for m in models:
                        out[(m, f.name)] = bool(deco & MODEL_DECORATORS)
    return out


def check_orm_call_ids(lines, added, moddir, vfs):
    text = "\n".join(lines)                           # \s spans lines: orm.call(\n "model",\n "method",\n [])
    hits = [(ln, m) for m in ORM_CALL.finditer(text) if (ln := text.count("\n", 0, m.start()) + 1) in added]
    if not hits:
        return []
    methods = _module_methods(moddir, vfs)
    out = []
    for ln, m in hits:
        model, meth = m.group(2) or m.group(3), m.group(5)
        # a model in a variable (this.props.resModel): every model of the module that has the method decides
        kinds = [methods[(model, meth)]] if m.group(2) and (model, meth) in methods else \
            [] if m.group(2) else [k for (_m, n), k in methods.items() if n == meth]
        if kinds and not any(kinds) and not meth.startswith("_"):
            out.append((ln, "ERROR", "orm-call-ids", f"orm.call({model if m.group(3) else repr(model)}, {meth!r}) with no ids: {meth} is not "
                        "@api.model, so Odoo takes the first argument as the record ids (call_kw: ids, args = args[0], "
                        "args[1:]) and raises IndexError 'list index out of range'. Decorate it with @api.model, or "
                        "pass the ids: orm.call(model, method, [ids])"))
    return out


# ── bs-prefix ──
EMPTY_PREFIX = re.compile(r"""^\$(?:variable-)?prefix:\s*(['"])\1""", re.M)


def _manifest_assets(man):
    try:
        d = ast.literal_eval(open(man, encoding="utf-8", errors="ignore").read())
    except (OSError, ValueError, SyntaxError):
        return {}
    return d.get("assets") or {} if isinstance(d, dict) else {}


@checkout_memo
def _bs_bundles(src):
    """({bundle: [entries of every manifest of the checkout]}, {asset path: line} of the styles that set Bootstrap's
    prefix to '' (17-20 web bootstrap_overridden.scss :51 / :51 / :51 / :63, website's, 19+ html_editor's))."""
    bundles, empty = {}, {}
    for top in ("odoo/addons", "addons", *[d for d in os.listdir(src) if d.startswith("enterprise")]):
        for man in glob.glob(os.path.join(src, top, "*", "__manifest__.py")):
            for name, entries in _manifest_assets(man).items():
                bundles.setdefault(name, []).extend(entries if isinstance(entries, list) else [])
        for scss in glob.glob(os.path.join(src, top, "*", "static", "**", "*bootstrap_overridden*.scss"), recursive=True):
            m = EMPTY_PREFIX.search(open(scss, encoding="utf-8", errors="ignore").read())
            if m:
                empty[os.path.relpath(scss, os.path.join(src, top))] = m.string.count("\n", 0, m.start()) + 1
    return bundles, empty


def _entry_path(e):
    if isinstance(e, str):
        return e
    if isinstance(e, (list, tuple)) and e and e[0] not in ("include", "remove") and isinstance(e[-1], str):
        return e[-1]
    return None


def _empty_in(bundles, empty, name, seen):
    """The '' prefix file this bundle compiles with (its own entries, then the bundles it includes), or None."""
    if name in seen:
        return None
    seen.add(name)
    for e in bundles.get(name, []):
        p = _entry_path(e)
        if p and p.lstrip("/") in empty:
            return p.lstrip("/")
        if isinstance(e, (list, tuple)) and e and e[0] == "include" and (hit := _empty_in(bundles, empty, e[1], seen)):
            return hit
    return None


def _bs_cite(src, path):
    """The '' prefix file every bundle of this style compiles with (xml: the backend and frontend ones), or None when
    a bundle keeps Bootstrap's bs- (odoo20 web_studio.report_assets, frontdesk.assets_frontdesk, api_doc.assets) or
    nothing loads the file."""
    if not src or not os.path.isdir(src):
        return None
    bundles, empty = _bs_bundles(src)
    if not empty:
        return None
    if path and path.endswith((".scss", ".css")):
        d = os.path.dirname(os.path.abspath(path))
        while d != "/" and not os.path.isfile(os.path.join(d, "__manifest__.py")):
            d = os.path.dirname(d)
        if d == "/":
            return None
        rel = os.path.basename(d) + os.path.abspath(path)[len(d):]
        merged = {k: list(v) for k, v in bundles.items()}
        for k, v in _manifest_assets(os.path.join(d, "__manifest__.py")).items():
            merged.setdefault(k, []).extend(v if isinstance(v, list) else [])
        names = {k for k, v in merged.items() for e in v
                 if (p := _entry_path(e)) and any(fnmatch.fnmatch(rel, g) for g in (p.lstrip("/"), p.lstrip("/").replace("**/", "")))}
    else:
        merged, names = bundles, {"web.assets_backend", "web.assets_frontend"}
    hits = [_empty_in(merged, empty, n, set()) for n in sorted(names)]
    if not hits or not all(hits):
        return None
    return f"{hits[0]}:{empty[hits[0]]}"


def check_styles(src, lines, added, path=None):
    text = "\n".join(lines)
    if "--bs-" not in text:
        return []
    cite = _bs_cite(src, path)
    if not cite:
        return []
    out, when = [], _bs_when(cite, path)
    for ln in sorted(added):
        # var(--bs-x, 1px): the fallback applies when --bs-x is not defined (timesheet_grid aw_timesheet.scss)
        for m in re.finditer(r"var\(\s*--bs-([\w-]+)\s*\)", lines[ln - 1] if 0 < ln <= len(lines) else ""):
            if re.search(rf"--bs-{re.escape(m.group(1))}\s*:", text):
                continue                             # the file sets it itself (odoo20 project_task_kanban_view.scss:7)
            out.append((ln, "WARN", "bs-prefix", f"var(--bs-{m.group(1)}): this Odoo compiles Bootstrap with "
                        f"$variable-prefix: '' ({cite}{when}), so --bs-{m.group(1)} is never defined and this style does "
                        f"nothing. Use var(--{m.group(1)})"))
    return out


def _bs_when(cite, path):
    """', once website is installed': the '' prefix comes from a module the style's own module does not depend on
    (website prepends it to web._assets_frontend_helpers, which frontdesk.assets_frontdesk includes)."""
    d = os.path.dirname(os.path.abspath(path or "/"))
    while d != "/" and not os.path.isfile(os.path.join(d, "__manifest__.py")):
        d = os.path.dirname(d)
    other = cite.split("/")[0]
    if d == "/" or other == os.path.basename(d):
        return ""
    try:
        from .verify import closure, index_for
        return "" if other in closure(index_for(os.path.join(d, "__manifest__.py")), os.path.basename(d)) \
            else f", once {other} is installed"
    except (Exception, SystemExit):  # noqa: BLE001  (no index: say it plainly)
        return ""


# ── settings-menu ──
ACTION = re.compile(r'<record\s(?=[^>]*model="ir\.actions\.act_window")[^>]*?\bid="([\w.]+)"[^>]*>(.*?)</record>', re.S)


def _settings_actions(ix, moddir, vfs, mod):
    """Module action ids (full and short) whose res_model is res.config.settings."""
    out = set()
    for root, _d, files in os.walk(moddir):
        for f in files:
            if f.endswith(".xml") and "/static/" not in root:
                p = os.path.join(root, f)
                t = "\n".join(vfs[p]) if p in vfs else open(p, encoding="utf-8", errors="ignore").read()
                for rid, body in ACTION.findall(t):
                    if re.search(r'name="res_model"[^>]*>\s*res\.config\.settings\s*<', body):
                        out |= {rid, rid if "." in rid else f"{mod}.{rid}"}
    return out


def _menus_in(text, mod):
    """{full id: (groups, parent full id, line)} of a file's <menuitem>s; a nested menuitem's parent is the one around
    it (odoo20 lunch/views/lunch_views.xml:16, the Settings menu inside Configuration)."""
    out, stack = {}, []
    parser = xml.parsers.expat.ParserCreate()
    full = lambda x: x if "." in x else f"{mod}.{x}"

    def start(tag, attrs):
        if tag == "menuitem" and attrs.get("id"):
            parent = full(attrs["parent"]) if attrs.get("parent") else (stack[-1] if stack else None)
            out[full(attrs["id"])] = (attrs.get("groups", ""), parent, parser.CurrentLineNumber, attrs.get("action"))
        stack.append(full(attrs["id"]) if tag == "menuitem" and attrs.get("id") else (stack[-1] if stack else None))

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda tag: stack.pop()
    try:
        parser.Parse(text, True)
    except xml.parsers.expat.ExpatError:
        pass
    return out


def _core_menu(ix, xid):
    if ix is None:
        return None
    for file, _line, _end in ix.q("select file, line, end from records where xid=? and tag='menuitem'", (xid,)):
        try:
            return _menus_in(open(file, encoding="utf-8", errors="ignore").read(), xid.split(".")[0]).get(xid)
        except OSError:
            continue
    return None


def check_settings_menu(ix, lines, added, moddir, vfs):
    text = "\n".join(lines)
    if "menuitem" not in text:
        return []
    mod = os.path.basename(moddir)
    actions = _settings_actions(ix, moddir, vfs, mod)
    if not actions:
        return []
    menus = {}
    for root, _d, files in os.walk(moddir):
        for f in files:
            if f.endswith(".xml") and "/static/" not in root:
                p = os.path.join(root, f)
                menus.update(_menus_in("\n".join(vfs[p]) if p in vfs else open(p, encoding="utf-8", errors="ignore").read(), mod))
    out = []
    for xid, (groups, parent, ln, action) in _menus_in(text, mod).items():
        if ln not in added or not action or action not in actions:
            continue
        # a menu shows only when every menu above it shows: base.group_system at any level is enough
        chain, seen, cur = [groups], {xid}, parent
        while cur and cur not in seen:
            seen.add(cur)
            info = menus.get(cur) or _core_menu(ix, cur)
            if not info:
                break
            chain.append(info[0])
            cur = info[1]
        names = {g.strip().lstrip("!") for gs in chain for g in gs.split(",") if g.strip() and not g.strip().startswith("!")}
        if "base.group_system" not in names:
            who = next((g for g in chain if g), "")
            out.append((ln, "WARN", "settings-menu", f"this menu opens res.config.settings ({action}) for "
                        f"{who or 'every user who sees its app'}, but only base.group_system may read or write "
                        "res.config.settings (base/security ACL): anyone else gets an AccessError. Put "
                        "groups=\"base.group_system\" on the menu (as core does), or keep user-facing options on a "
                        "model of the module"))
    return out


# ── append-only-acl ──
def _always_raises(fn):
    body = [s for s in fn.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    return bool(body) and isinstance(body[0], ast.Raise)


def check_append_only(tree, added, moddir, vfs):
    from .verify_access import _rows
    out = []
    for cls, model in _class_models(tree):
        if not model:
            continue
        blocked = [f for f in cls.body if isinstance(f, ast.FunctionDef) and f.name in ("write", "unlink") and _always_raises(f)]
        if not blocked or not any(f.lineno in added for f in blocked):
            continue
        rows = []
        for root, _d, files in os.walk(os.path.join(moddir, "security")):
            for f in files:
                if f in ("ir.access.csv", "ir.model.access.csv"):
                    p = os.path.join(root, f)
                    t = "\n".join(vfs[p]) if p in vfs else open(p, encoding="utf-8", errors="ignore").read()
                    rows += _rows(t, {model.replace(".", "_"): model})
        loose = sorted({g for m, g, ops in rows if m == model and g and g != "base.group_system" and set(ops) & set("cud")})
        if loose:
            fn = blocked[0]
            out.append((fn.lineno, "WARN", "append-only-acl", f"{model}.{fn.name} always raises (an append-only "
                        f"record), but the access rows give create / write / delete to {', '.join(loose)}: any of "
                        "those users can create fake entries over RPC or an import. Give them read only ('r') and "
                        "create the entries in code with sudo()"))
    return out


# ── search-scalar ──
SCALAR = re.compile(r"\b(?:timedelta|relativedelta)\([^)]*\bvalue\b|\b(?:int|float|abs|round)\(\s*value\b"
                    r"|\bvalue\s*[-+*/%]\s*[\w(]|[-+*/%]\s*value\b(?!\s*\()|\bvalue\s*\.\s*(?:days|date|strftime|lower|upper|strip)\b")
HANDLES = re.compile(r"""operator\s*(==|!=)\s*['"](not )?in['"]|operator\s+(not\s+)?in\s*[(\[{][^)\]}]*['"](not )?in['"]"""
                     r"|isinstance\(\s*value\s*,|NotImplemented|\braise\b")


def check_search_scalar(src, tree, lines, added):
    from .verify_traps2 import _eq_becomes_in
    if not src or not _eq_becomes_in(src):
        return []
    out = []
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name.startswith("_search")):
        args = [a.arg for a in fn.args.args]
        if args[:3] != ["self", "operator", "value"]:
            continue
        body = "\n".join(lines[fn.lineno - 1:fn.end_lineno])
        m = SCALAR.search(body)
        if not m or HANDLES.search(body):
            continue
        ln = fn.lineno + body.count("\n", 0, m.start())
        if ln in added:
            out.append((ln, "ERROR", "search-scalar", f"{fn.name} uses `value` as one number / date, but this Odoo "
                        "turns '=' into 'in' with a SET of values before it calls the method (odoo/orm/domains.py "
                        "_operator_equal_as_in: value = OrderedSet((value,))), so a filter field = N raises TypeError "
                        "here (timedelta(days=OrderedSet([N]))). Handle "
                        "operator 'in' / 'not in' (a list of values), and return NotImplemented for the operators "
                        "you do not support"))
    return out
