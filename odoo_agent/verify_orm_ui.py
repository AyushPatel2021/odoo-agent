"""ORM and UI checks: runtime errors that install fine and break when a user opens the screen or the job runs.
Bugs, not style: every module, added lines only.

  order-unstored  _order, a list's default_order or order= of a search / _read_group on a computed field that is not
                  stored: "Cannot convert ... to SQL because it is not stored" (odoo20 orm/fields.py:1376)
  search          a record rule's domain_force on such a field (the Python / filter / action domains are
                  verify_flow.check_search_domains and verify_data.check_xml_domains)
  view-groups     an inherited ir.ui.view record (not mode primary) with groups_id / group_ids on the record: the
                  install stops ("Inherited view cannot have 'groups' defined on the record", ir_ui_view.py _check_groups,
                  17 to 20); groups go on the elements inside the arch
  filter-period   a date filter's default_period that the version refuses at install (ir_ui_view.py
                  _validate_tag_filter, 18+): year / month (+-N), the quarters, its own custom options; 20 adds today,
                  this_week, this_month, this_quarter, this_year
  relative-date   Python building 'Yesterday' / 'In N days' / 'N days ago' text for a date (WARN): core shows it with
                  widget="remaining_days" (17 to 19) or widget="relative_date" (20) on the date field itself
  resids-await    `const ids = this.getSelectedResIds()` / `...getResIds(true)` with no await: both return a Promise
                  (relational_model/dynamic_list.js async getResIds, 17 to 20), so the server gets no ids
  manifest-file   a 'data' / 'demo' entry of the manifest naming a file the module does not have: the install
                  stops with FileNotFoundError (odoo/tools/misc.py file_open)
  bus-service-17  useService("bus_service") on 17: bus_service is async: true (bus/static/src/services/bus_service.js
                  17:25), env.js 17:115 stores true as its method list and useService (core/utils/hooks.js 17)
                  loops over it (hooks.js 17:132): TypeError at mount, the whole web client stays blank (18 has no async on it)
  bus-broadcast   a bus message sent on the 'broadcast' channel (WARN): every open tab gets it, portal and public
                  visitors too; core only subscribes to it (bus/models/ir_websocket.py), it never sends there
  js-state-write  orm.write() of state / stage from the browser (WARN): no orm.write in odoo20 addons/*/static sets
                  one; a state change is a public model method called with orm.call (user modules only)
  private-call    a type="object" button or orm.call() of a method whose name starts with _: "Private methods ...
                  cannot be called remotely" (odoo20 orm/models.py:207, get_public_method)
  view-heir-model a button / field added to a view that views of OTHER models are built on (the variant form
                  product_normal_form_view under the template form): the method or field must exist on those models
                  too (methods are not delegated by _inherits): "The method 'product.product.x' does not exist"
  owl-handler     a t-on-* handler of a component's template naming what the component does not have; on Odoo 20 (Owl 3)
                  a bare name is undefined: the template context is {this} (web/static/lib/owl/owl.js:3715, 4174)
  active-shown    the active field shown in a form / list of the module's own model (WARN: archive ribbon + actions)
  app-icon-file   web_icon / a settings <app logo=...> pointing at a file that does not exist (blank tile,
                  base/models/ir_ui_menu.py:65); app-icon-none: application True and no menu has a web_icon (WARN)
  cron-batch      a scheduled job that search(..., limit=N) with no _commit_progress (19+) / _notify_progress (18): the
                  rest waits a whole interval, it never continues right away (base/models/ir_cron.py)
  systray-button  a <button> with no styling class (btn, o_nav_entry, a Dropdown toggler, or a class the module's own
                  stylesheet styles) in a component the module puts in the top bar (WARN): the browser draws its own grey box. Core's plain top-bar entries carry o_nav_entry (styled in
                  web/static/src/webclient/navbar/navbar.scss, 17 to 20); its class-less buttons are Dropdown togglers
"""
import ast
import functools
import os
import re
import xml.parsers.expat

from .scan_js import RE_CLASS, match_close

SEARCHES = {"search", "search_read", "search_fetch", "_read_group", "read_group", "formatted_read_group",
            "web_search_read", "web_read_group"}


def check_orm_ui(ix, path, lines, added, moddir=None, vfs=None):
    if not moddir or not added or "/tests/" in path:
        return []
    vfs = vfs or {}
    v = __import__("odoo_agent.project", fromlist=["x"]).major(getattr(ix, "src", None)) if ix is not None else 0
    out = []
    if path.endswith(".py"):
        try:
            tree = ast.parse("\n".join(lines))
        except SyntaxError:
            return []
        if path.endswith("__manifest__.py"):
            return check_app_manifest(lines, added, tree, moddir, vfs) + check_manifest_files(lines, added, moddir, vfs)
        if ix is not None:
            out += check_order_py(ix, v, lines, added, tree, moddir, vfs)
        if v >= 18:
            out += check_cron_batch(v, path, added, moddir, vfs)
        out += check_bus_broadcast(v, lines, added) + check_relative_date(v, lines, added)
    elif path.endswith(".xml"):
        if "/static/" in path:
            out += check_owl_handlers(v, path, lines, added, moddir, vfs) + check_systray_button(lines, added, moddir, vfs)
        else:
            out += check_view_records(ix, v, lines, added, moddir, vfs) + check_view_install(v, lines, added)
            from .verify_view_heirs import check_view_heirs     # a button / field that other models' views inherit
            out += check_view_heirs(ix, path, lines, added, moddir, vfs)
    elif path.endswith(".js"):
        out += check_orm_private(lines, added) + check_bus_use_service(v, lines, added) + check_resids_await(lines, added)
        from .odoo_verdicts import odoo_own                  # a style rule for the user's modules, not Odoo's own
        if not odoo_own(moddir, getattr(ix, "src", "") or ""):
            out += check_js_state_write(lines, added, ix)
    return out


# ── order-unstored ──
def _order_fields(order):
    """'date desc, partner_id.name, amount:sum' -> ['date', 'partner_id', 'amount']"""
    out = []
    for term in order.split(","):
        word = term.strip().split(" ")[0].strip("\"'")
        name = word.split(":")[0].split(".")[0]
        if re.fullmatch(r"[a-z_]\w*", name) and name != "__count":
            out.append(name)
    return out


SORT_HOOKS = ("_order_field_to_sql", "_order_to_sql", "_field_to_sql", "search_fetch", "web_search_read", "_search")


def _unsortable(ix, model, field, mdefs, moddir, vfs):
    """computed, not stored, and no override of the model sorts on it itself (knowledge.article.search_fetch orders on
    is_user_favorite, enterprise knowledge/models/knowledge_article.py:758)."""
    from .cmd_where import member_hits
    from .verify_flow import _def_text, _unsearchable
    if not _unsearchable(ix, model, field, mdefs, sort=True):
        return False
    word = re.compile(rf"['\"]{re.escape(field)}\b|\b{re.escape(field)}['\"]")
    for hook in SORT_HOOKS:
        if any(word.search(_def_text(h.get("file", ""), h.get("start") or h.get("line") or 1, h.get("end") or 1)
                           or h.get("code") or "") for h in member_hits(ix, model, hook)[0]):
            return False
    from .verify_module import _module_py_text
    own = "".join(t for _p, t in _module_py_text(moddir, vfs))
    return not any(word.search(m.group(0)) for hook in SORT_HOOKS
                   for m in re.finditer(rf"def {hook}\(.*?(?=\n    (?:def |@)|\nclass |\Z)", own, re.S))


def _order_msg(v, model, field, where):
    if v and v < 18:
        return "WARN", (f"{model}.{field} is computed and not stored: Odoo 17 leaves it out of the ORDER BY with only a "
                        f"log line, so {where} is not sorted as written. Sort on a stored field, or store it")
    return "ERROR", (f"{model}.{field} is computed and not stored: Odoo cannot sort on it, so {where} raises \"Cannot "
                     f"convert {model}.{field} to SQL because it is not stored\" (orm/fields.py). Sort on a stored field "
                     "(the one it is computed from), or store it (store=True)")


def check_order_py(ix, v, lines, added, tree, moddir, vfs):
    from .verify_flow import _module_field_defs
    from .verify_module import _class_models, _model_at
    text, mdefs, out = "\n".join(lines), _module_field_defs(moddir, vfs), []

    def flag(ln, model, order, where):
        for f in dict.fromkeys(_order_fields(order)):
            if model and _unsortable(ix, model, f, mdefs, moddir, vfs):
                lvl, msg = _order_msg(v, model, f, where)
                out.append((ln, lvl, "order-unstored", msg))

    for cls, model in _class_models(tree):
        for st in cls.body:
            if isinstance(st, ast.Assign) and st.lineno in added and any(getattr(t, "id", "") == "_order" for t in st.targets) \
                    and isinstance(st.value, ast.Constant) and isinstance(st.value.value, str):
                flag(st.lineno, model, st.value.value, "every list, search and read of the model")
    model_at = _model_at(lines)
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in SEARCHES
                and node.lineno in added):
            continue
        order = next((k.value for k in node.keywords if k.arg in ("order", "orderby")), None)
        if not (isinstance(order, ast.Constant) and isinstance(order.value, str)):
            continue
        recv = ast.get_source_segment(text, node.func.value) or ""
        m = re.search(r"env\[\s*['\"]([\w.]+)['\"]\s*\]", recv)
        model = m.group(1) if m else (model_at(node.lineno) if re.match(r"self(\.(sudo|with_context|with_company)\(.*\))*$", recv) else None)
        flag(node.lineno, model, order.value, f"this {node.func.attr}()")
    return out


# ── view records: default_order, active shown, private buttons, record rules, menu icons, settings logo ──
def _model_of_ref(ix, ref, moddir, vfs):
    from .own_module import own_models
    ref = ref.split(".")[-1]
    models = set(own_models(moddir, vfs))
    if ix is not None:
        models |= {r[0] for r in ix.q("select distinct model from classes where model is not null")}
    return next((m for m in models if "model_" + m.replace(".", "_") == ref), None)


def _file_of(ix, moddir, vfs, mod, rel):
    """Does module `mod` ship the file `rel`? None when the module is unknown here (not checked)."""
    base = moddir if mod == os.path.basename(moddir) else None
    if base is None and ix is not None:
        row = ix.q("select path from modules where name=? limit 1", (mod,))
        base = row[0][0] if row else None
    if base is None:
        return None
    p = os.path.join(base, rel.lstrip("/"))
    return os.path.exists(p) or p in vfs


def _web_icon_names(moddir, vfs, mod, rel):
    """Does a menu of the module show mod/rel as its web_icon?"""
    pat = re.compile(rf"""web_icon=["']\s*{re.escape(mod)}\s*,\s*{re.escape(rel)}\s*["']""")
    texts = ["\n".join(v) for k, v in (vfs or {}).items() if k.endswith(".xml")]
    texts += [open(os.path.join(r, f), encoding="utf-8", errors="ignore").read()
              for r, _d, fs in os.walk(moddir) for f in fs if f.endswith(".xml")]
    return any(pat.search(t) for t in texts)


def check_view_records(ix, v, lines, added, moddir, vfs):
    from .verify_flow import DOMAIN_FIELD, _domain_msg, _module_field_defs, _unsearchable
    from .own_module import own_models
    out, stack, mdefs = [], [], [None]
    rec = {}
    parser = xml.parsers.expat.ParserCreate()

    def defs():
        mdefs[0] = mdefs[0] if mdefs[0] is not None else _module_field_defs(moddir, vfs)
        return mdefs[0]

    def icon(ln, mod_path, what):
        mod, _s, rel = mod_path.partition(",")
        if ln in added and rel and "," not in rel and _file_of(ix, moddir, vfs, mod.strip(), rel.strip()) is False:
            out.append((ln, "ERROR", "app-icon-file", f"{what} {mod_path!r}: {mod.strip()} has no file {rel.strip()}, so the "
                        "app shows a blank tile (ir.ui.menu reads nothing and says nothing). Add the picture there "
                        "(a 140x140 png), or point at a file that exists"))

    def start(tag, attrs):
        ln = parser.CurrentLineNumber
        if tag == "record":
            rec.clear()
            rec.update(rmodel=attrs.get("model"), vals={}, refs={}, cur=None, text=[], arch=[], sub=0)
        elif tag == "field" and stack and stack[-1] == "record" and rec:
            rec.update(cur=(attrs.get("name"), ln), text=[])
            if attrs.get("ref"):
                rec["refs"][attrs.get("name")] = attrs["ref"]
        elif rec.get("cur") and rec["cur"][0] == "arch":
            top = not rec["arch"]
            rec["arch"].append((tag, attrs, ln, rec["sub"], top))
            rec["sub"] += tag == "field"
        if tag == "menuitem" and attrs.get("web_icon"):
            icon(ln, attrs["web_icon"], "web_icon")
        if tag == "button" and attrs.get("type") == "object" and (attrs.get("name") or "").startswith("_") and ln in added:
            out.append((ln, "ERROR", "private-call", f"button name={attrs['name']!r} type=\"object\": a method whose name "
                        "starts with _ is private and Odoo refuses to call it from the browser (\"Private methods "
                        "... cannot be called remotely\", orm/models.py get_public_method). Call a public method "
                        f"({attrs['name'].lstrip('_')}) that calls it"))
        if tag == "app" and (attrs.get("logo") or attrs.get("name") == os.path.basename(moddir)):
            url = attrs.get("logo") or f"/{attrs['name']}/static/description/icon.png"
            m = re.match(r"/(\w+)/(.+)$", url)
            # the same missing file named by a menu's web_icon is reported there once (one picture to add)
            if m and ln in added and _file_of(ix, moddir, vfs, m.group(1), m.group(2)) is False \
                    and not _web_icon_names(moddir, vfs, m.group(1), m.group(2)):
                out.append((ln, "ERROR", "app-icon-file", f"the settings app {attrs.get('name')!r} shows {url}"
                            f"{'' if attrs.get('logo') else ' (no logo=: the default)'}, which does not exist: a broken "
                            "picture in the Settings side bar. Add the file or point logo= at one that exists"))
        stack.append(tag)

    def end(tag):
        stack.pop()
        if rec.get("cur") and rec["cur"][0] == "arch" and tag == "field" and stack and stack[-1] != "record":
            rec["sub"] -= 1
        if tag == "field" and stack and stack[-1] == "record" and rec.get("cur"):
            name, ln = rec["cur"]
            rec["vals"][name] = ("".join(rec["text"]).strip(), ln)
            rec["cur"] = None
        if tag == "record" and rec:
            finish()

    def finish():
        vals, rmodel = rec["vals"], rec["rmodel"]
        if rmodel == "ir.ui.menu" and vals.get("web_icon"):
            icon(vals["web_icon"][1], vals["web_icon"][0], "web_icon")
        if rmodel == "ir.rule" and ix is not None and vals.get("domain_force") and vals["domain_force"][1] in added:
            target = _model_of_ref(ix, rec["refs"].get("model_id", ""), moddir, vfs)
            for field in sorted({f.split(".")[0] for f in DOMAIN_FIELD.findall(vals["domain_force"][0])}):
                if target and _unsearchable(ix, target, field, defs()):
                    out.append((vals["domain_force"][1], "ERROR", "search", _domain_msg(
                        target, field, "every search and read of it by the users of this rule fails")))
        if rmodel != "ir.ui.view" or not rec["arch"]:
            return
        model = vals.get("model", ("",))[0]
        root = rec["arch"][0][0]
        own = model in own_models(moddir, vfs)
        for tag, attrs, ln, sub, top in rec["arch"]:
            if tag in ("list", "tree") and top and attrs.get("default_order") and ln in added and ix is not None:
                for f in dict.fromkeys(_order_fields(attrs["default_order"])):
                    if _unsortable(ix, model, f, defs(), moddir, vfs):
                        lvl, msg = _order_msg(v, model, f, "opening this list")
                        out.append((ln, lvl, "order-unstored", f"default_order: {msg}"))
            if tag == "field" and attrs.get("name") == "active" and sub == 0 and root in ("form", "list", "tree") \
                    and own and ln in added and (model, "active") in defs() \
                    and not re.fullmatch(r"\s*(1|True|true)\s*", attrs.get("invisible") or attrs.get("column_invisible") or "") \
                    and attrs.get("widget") != "boolean_toggle" and attrs.get("optional") != "hide":
                # widget="boolean_toggle" is core's on / off switch for settings-like records (account.tax,
                # account.account in 20), optional="hide" keeps the column hidden until the user adds it
                out.append((ln, "WARN", "active-shown", f"the active field is shown in the {root} of {model}: a user "
                            "archives with the Action menu, not by ticking a box. Hide it (invisible=\"1\"), show a ribbon on archived records "
                            "(<widget name=\"web_ribbon\" title=\"Archived\" bg_color=\"text-bg-danger\" "
                            "invisible=\"active\"/> at the top of the sheet) and let users archive with the Action menu "
                            "(Archive / Unarchive come with the active field) and an Archived filter in the search view"))

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = lambda d: rec["text"].append(d) if rec.get("cur") else None
    try:
        parser.Parse("\n".join(lines), True)
    except xml.parsers.expat.ExpatError:
        pass
    return out


def check_app_manifest(lines, added, tree, moddir, vfs):
    try:
        man = ast.literal_eval(tree.body[0].value) if tree.body and isinstance(tree.body[0], ast.Expr) else {}
    except ValueError:
        return []
    if not (isinstance(man, dict) and man.get("application")):
        return []
    ln = next((i for i, l in enumerate(lines, 1) if re.search(r"['\"]application['\"]\s*:", l)), 1)
    if ln not in added:
        return []
    xml = "".join(_texts(moddir, vfs, ".xml", static=False))
    roots = [t for t in re.findall(r"<menuitem\b[^>]*>", xml) if not re.search(r"\bparent=", t)]
    if re.search(r"web_icon", xml) or not roots:
        return []                                    # no app menu of its own: it extends another app (sale_management)
    return [(ln, "WARN", "app-icon-none", "application: True but no menu of the module has a web_icon: the app shows "
             "a blank tile in the home menu. Put web_icon=\"<module>,static/description/icon.png\" on the root "
             "menuitem and add that picture")]


def _texts(moddir, vfs, ext, static=None):
    """Texts of the module's files with that extension (vfs wins); static=True only static/, False only outside."""
    seen = {}
    for root, dirs, files in os.walk(moddir):
        dirs[:] = [d for d in dirs if d not in ("node_modules", "__pycache__", "tests")]
        for f in files:
            if f.endswith(ext):
                seen[os.path.join(root, f)] = None
    for p in vfs:
        if p.startswith(moddir.rstrip("/") + "/") and p.endswith(ext):
            seen[p] = None
    out = []
    for p in seen:
        if static is not None and ("/static/" in p) != static:
            continue
        try:
            out.append("\n".join(vfs[p]) if p in vfs else open(p, encoding="utf-8", errors="ignore").read())
        except OSError:
            pass
    return out


# ── private-call (JS) ──
ORM_CALL = re.compile(r"""\borm(?:\.silent)?\.call\(\s*([^,()]+?)\s*,\s*["'`](_\w+)["'`]""")


def check_orm_private(lines, added):
    text, out = "\n".join(lines), []
    for m in ORM_CALL.finditer(text):
        ln = text.count("\n", 0, m.start(2)) + 1
        if ln in added:
            out.append((ln, "ERROR", "private-call", f"orm.call({m.group(1)}, {m.group(2)!r}): a method whose name starts "
                        "with _ is private and Odoo refuses to call it from the browser (\"Private methods ... cannot "
                        "be called remotely\", orm/models.py get_public_method). Call a public method "
                        f"({m.group(2).lstrip('_')}) that calls it"))
    return out


# ── owl-handler ──
OWL_BASE = {"props", "env", "render", "constructor", "setup", "__owl__", "el"}
JS_WORDS = set("true false null undefined NaN Infinity this new typeof instanceof in of void delete await async function "
               "return if else let const var console window Math RegExp Array Object Date JSON Number String Boolean "
               "parseInt parseFloat Promise Symbol Set Map document event ev __globals__ debugger eval and or not gt "
               "gte lt lte".split())


def _components(moddir, vfs):
    return _components_on_disk(moddir) if not vfs else _scan_components(moddir, vfs)


@functools.lru_cache(maxsize=32)
def _components_on_disk(moddir):
    return _scan_components(moddir, {})


def _members_in(body):
    names = set(re.findall(r"(?m)^\s+(?:static\s+)?(?:async\s+)?(?:get\s+|set\s+)?\*?([\w$]+)\s*\(", body))
    names |= set(re.findall(r"(?m)^\s+(?:static\s+)?([\w$#]+)\s*[=:]", body))
    return names | set(re.findall(r"\bthis\.([\w$]+)\s*=(?!=)", body))


def _scan_components(moddir, vfs):
    """{template name: [(class, members or None when a base class is not this module's)]} of the module's JS classes
    that render it: a static template, or inherited from a base class of the module."""
    classes, patched = {}, {}
    for text in _texts(moddir, vfs, ".js", static=True):
        for m in RE_CLASS.finditer(text):
            body = text[m.end() - 1:match_close(text, m.end() - 1) + 1]
            tm = re.search(r"static\s+template\s*=\s*[\"'`]([\w.]+)", body)
            opaque = bool(re.search(r"Object\.assign\(\s*this\b|\bthis\[", body))
            classes[m.group(2)] = (tm.group(1) if tm else None, (m.group(3) or "").split(".")[-1], _members_in(body), opaque)
        for m in re.finditer(r"\bpatch\(\s*([\w$]+)\.prototype\s*,\s*(\{|[\w$]+)", text):   # patch(X.prototype, {...} | obj)
            at = m.end() - 1 if m.group(2) == "{" else None
            if at is None:
                d = re.search(rf"\b(?:const|let|var)\s+{re.escape(m.group(2))}\s*=\s*\{{", text)
                at = d.end() - 1 if d else None
            if at is not None:
                patched.setdefault(m.group(1), set()).update(_members_in(text[at:match_close(text, at) + 1]))

    def members(name, depth=0):
        _tmpl, base, names, opaque = classes[name]
        names = names | patched.get(name, set())
        if opaque or depth > 5:
            return None
        if base == "Component":
            return names | OWL_BASE
        inherited = members(base, depth + 1) if base in classes else None
        return None if inherited is None else names | inherited     # a core base class: its members are unknown

    def template(name, depth=0):
        tmpl, base = classes[name][:2]
        return tmpl or (template(base, depth + 1) if base in classes and depth < 5 else None)

    out = {}
    for name in classes:
        if template(name):
            out.setdefault(template(name), []).append((name, members(name)))
    return out


def _free_names(expr):
    """(names used bare, this.x names called or used as the handler) of a t-on expression."""
    e = re.sub(r"`(?:\\.|[^`])*`|'(?:\\.|[^'])*'|\"(?:\\.|[^\"])*\"", "''", expr).strip()
    params = set()
    for p in re.findall(r"\(([^()]*)\)\s*=>", e) + re.findall(r"([\w$]+)\s*=>", e):
        params |= set(re.findall(r"[A-Za-z_$][\w$]*", p))
    this = {n for n in re.findall(r"\bthis\s*\.\s*([\w$]+)", e)
            if re.search(rf"\bthis\s*\.\s*{re.escape(n)}\s*\(|(^|[?:]|=>)\s*this\s*\.\s*{re.escape(n)}\s*($|:)", e)}
    e = re.sub(r"(\?\.|\.)\s*[A-Za-z_$][\w$]*", "", e)            # member reads: a.b, a?.b
    bare = set(re.findall(r"(?<![\w$])([A-Za-z_$][\w$]*)(?![\w$])(?!\s*:(?!\s*[\w$]+\s*$))", e))
    bare |= set(re.findall(r"\?\s*([A-Za-z_$][\w$]*)\s*:", e))        # the first branch of a ? b : c
    return bare - params - JS_WORDS, this


def check_owl_handlers(v, path, lines, added, moddir, vfs):
    comps = None
    out, stack = [], []
    templates = []                                   # [name, locals, [(line, attr, expr)]]
    parser = xml.parsers.expat.ParserCreate()

    def start(tag, attrs):
        ln = parser.CurrentLineNumber
        if attrs.get("t-name") and not attrs.get("t-inherit-mode") == "extension":
            templates.append([attrs["t-name"], set(), [], len(stack), bool(attrs.get("t-inherit"))])
        cur = templates[-1] if templates and not templates[-1][0].startswith("\0") else None
        if cur is not None:
            for k, val in attrs.items():
                if k in ("t-set", "t-as", "t-slot-scope"):
                    cur[1].add(val.strip())
                    if k == "t-as":
                        cur[1].update(val.strip() + s for s in ("_index", "_value", "_first", "_last"))
                elif k.startswith("t-on-"):
                    at = next((i for i in range(ln, min(ln + 30, len(lines) + 1)) if f"{k}=" in lines[i - 1]), ln)
                    cur[2].append((at, k, val))
        stack.append(tag)

    def end(tag):
        stack.pop()
        if templates and len(stack) == templates[-1][3] and not templates[-1][0].startswith("\0"):
            templates[-1][0] = "\0" + templates[-1][0]          # closed: later handlers are not this template's

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    try:
        parser.Parse("\n".join(lines), True)
    except xml.parsers.expat.ExpatError:
        return []
    for name, local, handlers, _depth, inherits in templates:
        name = name.lstrip("\0")
        mine = [(ln, k, e) for ln, k, e in handlers if ln in added]
        if not mine:
            continue
        comps = comps if comps is not None else _components(moddir, vfs)
        bound = comps.get(name)
        if not bound:
            continue                                 # a sub-template (t-call) or a core component's: context unknown
        known = [(c, m) for c, m in bound if m is not None]
        for ln, k, expr in mine:
            bare, this = _free_names(expr)
            said = set()
            for n in sorted(bare - local) if not inherits else ():   # a primary t-inherit: the parent's names
                has = [c for c, m in known if n in m]
                if v >= 20:
                    fix = f"write this.{n}" if has or not known else f"add a method {n} to {known[0][0]} and write this.{n}"
                    out.append((ln, "ERROR", "owl-handler", f'{k}="{expr}": Odoo 20 runs Owl 3, where a template sees '
                                "only `this` and its own t-set / t-foreach / t-slot-scope names, so the bare name "
                                f"{n} is undefined and the click raises \"Invalid handler expression: the t-on "
                                f"expression should evaluate to a function, but got 'undefined'\". {fix[:1].upper() + fix[1:]}"))
                    said.add(n)
                # Owl 2: an arrow handler is a function whatever its body names; an unknown name in it is only an
                # undefined argument at click time (mrp_workorder employees_panel: () => props.setSessionOwner(id, pin))
                elif known and len(known) == len(bound) and not has and "=>" not in expr:
                    out.append((ln, "ERROR", "owl-handler", f'{k}="{expr}": {known[0][0]} (the component of template '
                                f"{name}) has no method or field {n}, so the click raises \"Invalid handler expression ... "
                                f"got 'undefined'\". Add the method, or name one it has"))
                    said.add(n)
            for n in sorted(this - said):
                if known and len(known) == len(bound) and not any(n in m for _c, m in known):
                    out.append((ln, "ERROR", "owl-handler", f'{k}="{expr}": {known[0][0]} (the component of template '
                                f"{name}) has no method or field {n}, so this.{n} is undefined and the click fails. Add "
                                "the method to the component, or name one it has"))
    return out


# ── cron-batch ──
def check_cron_batch(v, path, added, moddir, vfs):
    from .verify_integrations import _funcs, _module_text, _reach
    funcs = _funcs(moddir, vfs)
    jobs = set()
    for rec in re.findall(r'<record\b[^>]*model="ir\.cron"[^>]*>.*?</record>', _module_text(moddir)[1], re.S):
        jobs |= set(re.findall(r"\bmodel\.(\w+)\(", rec))
    out = []
    for job in sorted(jobs & set(funcs)):
        p, ln, src, _deco = funcs[job][0]
        if os.path.abspath(p) != os.path.abspath(path) or not any(x in added for x in range(ln, ln + src.count("\n") + 1)):
            continue
        bodies = [e[2] for n in _reach(funcs, [job]) for e in funcs[n]]
        if any(re.search(r"_commit_progress\(|_notify_progress\(|\._trigger\(", b) for b in bodies):
            continue                                 # reports progress, or schedules itself again (core's way)
        try:
            t = ast.parse(__import__("textwrap").dedent(src))
        except SyntaxError:
            continue
        batched = False                              # the job's own search: a helper's limit is not the batch
        for c in ast.walk(t):
            if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr in ("search", "search_fetch"):
                lim = next((k.value for k in c.keywords if k.arg == "limit"), None)
                if lim is not None and not (isinstance(lim, ast.Constant) and (lim.value is None or (
                        isinstance(lim.value, int) and lim.value <= 1))):
                    batched = True
        if batched:
            how = ("self.env['ir.cron']._commit_progress(len(batch), remaining=...) after each batch (base/models/"
                   "ir_cron.py, 19+)") if v >= 19 else ("self.env['ir.cron']._notify_progress(done=len(batch), "
                                                       "remaining=...) (base/models/ir_cron.py, 18)")
            out.append((ln, "WARN", "cron-batch", f"the scheduled job {job} takes a batch with search(..., limit=...) but "
                        "never reports progress: the records past the batch wait a whole interval, and a crash loses "
                        f"the batch. Tell the scheduler what is left: {how}, so Odoo runs the job again right away"))
    return out


# ── js-state-write ──
ORM_WRITE = re.compile(r"\borm(?:\.silent)?\.write\(")
STATE_KEY = re.compile(r"""(?<![\w.])["']?(state|stage|stage_id)["']?\s*:""")


def _write_handles(ix, model, key):
    """The model's write() override reacts to that key itself (event.registration: vals.get('state') == 'done' logs
    the attendance and updates the mail schedulers): orm.write runs the model's rules for the change."""
    if ix is None or not model:
        return False
    try:
        defs = ix.q("select c.file, m.line, m.end from members m join classes c on c.id = m.class_id where c.model = ? "
                    "and m.name = 'write' and m.kind = 'method'", (model,))
    except Exception:  # noqa: BLE001  (no index: keep the finding)
        return False
    k = re.escape(key)
    for f, a, b in defs:
        try:
            src = "\n".join(open(f, encoding="utf-8", errors="ignore").read().split("\n")[a - 1:b])
        except (OSError, TypeError):
            continue
        if re.search(rf"""vals\.get\(\s*['"]{k}['"]|['"]{k}['"]\s+in\s+vals|vals\[\s*['"]{k}['"]""", src):
            return True
    return False


def check_js_state_write(lines, added, ix=None):
    text, out = "\n".join(lines), []
    for m in ORM_WRITE.finditer(text):
        ln = text.count("\n", 0, m.start()) + 1
        body = text[m.end():m.end() + 400].split(");")[0]
        k = STATE_KEY.search(body)
        model = re.match(r"""\s*["']([\w.]+)["']""", body)
        if ln in added and k and not _write_handles(ix, model and model.group(1), k.group(1)):
            out.append((ln, "WARN", "js-state-write", f"orm.write() sets {k.group(1)} from the browser: the model's own "
                        "rules for that change (checks, the chatter, who may do it) are skipped; the core way is a model "
                        "method (sale.order action_confirm). Add a public method (e.g. action_mark_done, returning what "
                        "the screen shows) "
                        "and call it with this.orm.call(model, \"action_mark_done\", [ids])"))
    return out



# ── bus-broadcast ──
BROADCAST = re.compile(r"""\b_send(?:one|many)\(\s*\[?\s*\(?\s*["']broadcast["']""")


def check_bus_broadcast(v, lines, added):
    text, out = "\n".join(lines), []
    for m in BROADCAST.finditer(text):
        ln = text.count("\n", 0, m.start()) + 1
        if ln in added:
            how = ("send to the group whose users should see it: self.env.ref('base.group_user')._bus_send("
                   "'<module>/<event>', payload) (users listen to their groups' channels, bus/models/ir_websocket.py "
                   "_build_bus_channel_list)") if v >= 18 else (
                  "on 17 users do not listen to their groups: add a channel for them in an ir.websocket "
                  "_build_bus_channel_list override (e.g. (dbname, '<module>', group id) for users of that group) and "
                  "send there, or send to each user's partner")
            out.append((ln, "WARN", "bus-broadcast", "a bus message on the 'broadcast' channel reaches every open tab, "
                        f"portal users and website visitors too; core sends there only to make every tab reload changed assets "
                        f"(base assetsbundle bundle_changed): {how}"))
    return out



# ── bus-service-17 ──
BUS_USE = re.compile(r"""\buseService\(\s*["'`]bus_service["'`]\s*\)""")


def check_bus_use_service(v, lines, added):
    if v != 17:
        return []
    text = "\n".join(lines)
    return [(text.count("\n", 0, m.start()) + 1, "ERROR", "bus-service-17",
             "useService(\"bus_service\") throws at mount on 17 and the whole web client stays blank: bus_service is "
             "async: true there (bus/static/src/services/bus_service.js:25) and useService loops over that value "
             "(web/static/src/core/utils/hooks.js:132). Use this.env.services.bus_service, as core does on 17")
            for m in BUS_USE.finditer(text) if text.count("\n", 0, m.start()) + 1 in added]



# ── view-groups / filter-period: view records the install refuses ──
VIEW_REC = re.compile(r"<record\b[^>]*\bmodel=[\"']ir\.ui\.view[\"'][^>]*>(.*?)</record>", re.S)
PERIOD_FILTER = re.compile(r"<filter\b[^>]*?\bdate=[\"'][^\"']+[\"'][^>]*?\bdefault_period=[\"']([^\"']+)[\"']|"
                           r"<filter\b[^>]*?\bdefault_period=[\"']([^\"']+)[\"'][^>]*?\bdate=[\"']", re.S)
QUARTERS = {"first_quarter", "second_quarter", "third_quarter", "fourth_quarter"}
RELATIVE_20 = {"today", "this_week", "this_month", "this_quarter", "this_year"}


def check_view_install(v, lines, added):
    text, out = "\n".join(lines), []
    for rec in VIEW_REC.finditer(text):
        # the record's own fields: a groups_id <field> shown inside the arch (website page form) is no record field
        body = re.split(r"<field\s+name=[\"']arch[\"']", rec.group(1))[0]
        g = re.search(r"<field\s+name=[\"'](groups_id|group_ids)[\"']", body)
        if g and re.search(r"<field\s+name=[\"']inherit_id[\"']", body) \
                and not re.search(r"<field\s+name=[\"']mode[\"'][^>]*>\s*primary\s*<", body):
            ln = text.count("\n", 0, rec.start(1) + g.start()) + 1
            if ln in added:
                out.append((ln, "ERROR", "view-groups", f"{g.group(1)} on an inherited view record stops the install "
                            "(\"Inherited view cannot have 'groups' defined on the record\", base/models/ir_ui_view.py "
                            "_check_groups): put groups=\"...\" on the elements the view adds, inside the arch"))
    if v < 18:
        return out
    for m in PERIOD_FILTER.finditer(text):
        ln = text.count("\n", 0, m.start()) + 1
        if ln not in added:
            continue
        tag = text[m.start():text.find(">", m.end() - 1) + 1]
        end = text.find("</filter>", m.start())
        kids = set(re.findall(r"<filter\b[^>]*\bname=[\"'](\w+)", text[m.end():end])) if end > 0 and "/>" not in tag else set()
        ok = QUARTERS | {f"custom_{k}" for k in kids} | (RELATIVE_20 if v >= 20 else set())
        bad = [p for p in (m.group(1) or m.group(2)).split(",") if not re.fullmatch(r"(year|month)([-+][1-9]\d*)?", p) and p not in ok]
        if bad:
            out.append((ln, "ERROR", "filter-period", f"default_period {', '.join(bad)} is refused at install on {v} "
                        "(\"Invalid default period ... for date filter\", base/models/ir_ui_view.py _validate_tag_filter): "
                        "use month, year, month-1, first_quarter ..." + (", this_month, today" if v >= 20 else "")))
    return out



# ── relative-date: a compute method turning (date - today).days into 'Yesterday' / 'In N days' text ──
RELATIVE_TEXT = re.compile(r"""["'](?:[^"'\n]*\b)?(?:Yesterday|Tomorrow|In\s+(?:%[sd]|%\(\w+\)[sd]|\{\w*\}|\d+)\s+days?|"""
                           r"""(?:%[sd]|%\(\w+\)[sd]|\{\w*\}|\d+)\s+days?\s+(?:ago|late|overdue|left))\b""")
COMPUTE_DEF = re.compile(r"^(\s*)def (_compute_\w+)\(", re.M)


def check_relative_date(v, lines, added):
    widget = "relative_date" if v >= 20 else "remaining_days"
    text, out = "\n".join(lines), []
    for m in COMPUTE_DEF.finditer(text):
        nxt = re.compile(rf"^{m.group(1)}(?:def |@)|^\S", re.M).search(text, m.end())
        body = text[m.end():nxt.start() if nxt else len(text)]
        first = text.count("\n", 0, m.start()) + 1
        span = set(range(first, first + body.count("\n") + 1))
        if ".days" in body and RELATIVE_TEXT.search(body) and span & added:
            out.append((first, "WARN", "relative-date", f"{m.group(2)} turns a date into 'Yesterday' / 'In N days' text by "
                        f"hand: core shows it with widget=\"{widget}\" on the date field itself (it also colours overdue "
                        "dates), with no computed text field"))
    return out



# ── resids-await ──
RESIDS = re.compile(r"(?:\b(?:const|let|var)\s+\w+\s*=|[(,]\s*\[?)\s*(?!await\b)((?:this\.)?[\w.]*\bgetSelectedResIds|[\w.]*\.getResIds)\(")


def check_resids_await(lines, added):
    out = []
    for i, line in enumerate(lines, 1):
        m = RESIDS.search(line)
        if i in added and m and "await " not in line[:m.start(1)].split("=")[-1]:
            out.append((i, "ERROR", "resids-await", f"{m.group(1)}() returns a Promise (getResIds is async, "
                        "web/static/src/model/relational_model/dynamic_list.js): without await the server gets a "
                        f"Promise, not ids, and nothing happens. Write: const ids = await {m.group(1)}(true)"))
    return out



# ── manifest-file ──
def _uncomment(line):
    """The line without its # comment (a # inside quotes stays)."""
    q = None
    for i, ch in enumerate(line):
        if q:
            q = None if ch == q else q
        elif ch in "'\"":
            q = ch
        elif ch == "#":
            return line[:i] + " " * (len(line) - i)
    return line


def check_manifest_files(lines, added, moddir, vfs):
    text, out = "\n".join(_uncomment(ln) for ln in lines), []
    for m in re.finditer(r"""['"](data|demo)['"]\s*:\s*\[(.*?)\]""", text, re.S):
        for f in re.finditer(r"""['"]([^'"]+\.(?:xml|csv|sql|yml))['"]""", m.group(2)):
            ln = text.count("\n", 0, m.start(2) + f.start()) + 1
            rel = f.group(1)
            p = os.path.join(moddir, rel)
            if ln in added and not os.path.isfile(p) and p not in vfs:
                out.append((ln, "ERROR", "manifest-file", f"the manifest's {m.group(1)} names {rel}, which the module does "
                            "not have: the install stops with FileNotFoundError. Add the file or take the line out"))
    return out


# ── systray-button ──
SYSTRAY_ADD = re.compile(r"""category\(\s*["'`]systray["'`]\s*\)\s*\.add\(\s*["'`][^"'`]+["'`]\s*,\s*"""
                         r"""(?:\{[^}]*?\bComponent\s*:\s*([\w$]+)|([\w$]+))""")


def _systray_templates(moddir, vfs):
    """Template names of the module's components registered in the top bar: .add("x", {Component: C}) or
    .add("x", item) with `const item = {Component: C}`."""
    texts = _texts(moddir, vfs, ".js", static=True)
    regs = set()
    for t in texts:
        for m in SYSTRAY_ADD.finditer(t):
            if m.group(1):
                regs.add(m.group(1))
                continue
            d = re.search(rf"\b(?:const|let|var)\s+{re.escape(m.group(2))}\s*=\s*\{{[^}}]*?\bComponent\s*:\s*([\w$]+)", t)
            regs.add(d.group(1) if d else m.group(2))
    if not regs:
        return set()
    return {tmpl for tmpl, owners in _components(moddir, vfs).items() if any(c in regs for c, _m in owners)}


STYLED = re.compile(r"^(?:btn(?:-[\w-]+)?|o_nav_entry|dropdown-toggle|o-dropdown[\w-]*|bg-transparent|border-0)$")


def _own_styles(moddir, vfs):
    """Class names the module's own stylesheets give a background or border to."""
    names = set()
    for ext in (".scss", ".css"):
        for t in _texts(moddir, vfs, ext, static=True):
            for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", t):
                if re.search(r"\b(?:background|border|appearance)\b", m.group(2)):
                    names.update(re.findall(r"\.([\w-]+)", m.group(1)))
    return names


def check_systray_button(lines, added, moddir, vfs):
    tmpls = _systray_templates(moddir, vfs)
    if not tmpls:
        return []
    own = None
    out, stack = [], []                               # stack: [tag, template name of this element or its parents]
    parser = xml.parsers.expat.ParserCreate()

    def start(tag, attrs):
        nonlocal own
        ln = parser.CurrentLineNumber
        tmpl = attrs.get("t-name") or (stack[-1][1] if stack else None)
        if tag == "button" and tmpl in tmpls and ln in added and not any(k in attrs for k in ("t-att-class", "t-attf-class")):
            classes = attrs.get("class", "").split()
            outer = next((t for t, _n in reversed(stack) if t != "t"), "")      # a Dropdown styles its toggler (17: a toggler slot)
            own = own if own is not None else _own_styles(moddir, vfs)
            if outer != "Dropdown" and not any(STYLED.match(c) or c in own for c in classes):
                what = f'class="{" ".join(classes)}" (no style of its own)' if classes else "no class"
                out.append((ln, "WARN", "systray-button", f"<button> with {what} in {tmpl}, a top-bar item: the browser "
                            "draws its own grey box around it. Add class \"o_nav_entry\" like core's plain top-bar "
                            "entries (web/static/src/webclient/navbar/navbar.scss styles .o_nav_entry), or make it the "
                            "toggler of a <Dropdown>"))
        stack.append((tag, tmpl))

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda tag: stack.pop()
    try:
        parser.Parse("\n".join(lines), True)
    except xml.parsers.expat.ExpatError:
        return []
    return out
