"""Checks for general Odoo mistakes the server tests never show, found only when users run the module. Version facts
are read from THIS checkout, so the same rule stays quiet where the version does not have the trap.

  owl-props       (JS) `static props` / `static defaultProps` on a component where this checkout's Owl layer throws
                  on them (20: owl3_compatibility_layer.js): the screen opens an error dialog
  regen-sequence  one method deletes records of a sequence-numbered model of the module and creates them again: each
                  rerun burns a new number and drops what users typed
  action-path     an action <field name="path"> another module (or this one) already uses: the path is unique in
                  the database, so the second install fails; or a path Odoo refuses (a '/', capitals, 'm-' ...)
  app-icon        an application whose static/description/icon.png is a byte copy of another module's icon
  search-unstored (called from verify_flow) a search on a field the previous version stored and this one computes with
                  a search= method (20: product.category complete_name), which may not match like the column did
  app-page        static/description/index.html with tags the Apps screen strips (html_sanitize), images that do not
                  exist, a banner the manifest does not list in images
"""
import ast
import functools
import hashlib
import os
import re


def _read(*parts):
    try:
        return open(os.path.join(*parts), encoding="utf-8", errors="ignore").read()
    except OSError:
        return ""


def _manifest(moddir):
    try:
        return ast.literal_eval(_read(moddir, "__manifest__.py")) or {}
    except (ValueError, SyntaxError):
        return {}


# ── owl-props ─────────────────────────────────────────────────────────────────
OWL_LAYER = ("addons", "web", "static", "src", "owl2", "owl3_compatibility_layer.js")
STATIC_PROPS = re.compile(r"^\s*(?:static\s+(props|defaultProps)\s*=|[A-Z]\w*\.(props|defaultProps)\s*=)")


@functools.lru_cache(maxsize=None)
def owl_props_throw(src):
    """This checkout's web client throws when a component class declares props / defaultProps (Odoo 20)."""
    text = _read(src, *OWL_LAYER)
    return "constructor.props" in text and "throw" in text


def check_owl_props(ix, path, lines, added):
    if "/static/" not in path or not owl_props_throw(ix.src):
        return []
    out = []
    for ln in sorted(added):
        m = STATIC_PROPS.match(lines[ln - 1] if ln <= len(lines) else "")
        if m:
            out.append((ln, "ERROR", "owl-props", f"static {m.group(1) or m.group(2)} on a component: this Odoo's Owl throws "
                        f"when the component starts ({'/'.join(OWL_LAYER)}), so the screen opens an error dialog. "
                        "Declare them in the class body: props = useProps({...}) with useProps imported from "
                        "@odoo/owl (core: addons/web/static/src/webclient/actions/action_install_kiosk_pwa.js)"))
    return out


# ── regen-sequence ────────────────────────────────────────────────────────────
def _sequence_models(moddir, vfs):
    """Models of the module whose create() or a default takes its name from ir.sequence."""
    from .verify_module import _class_models, _module_py_text
    out = set()
    for _p, text in _module_py_text(moddir, vfs):
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for cls, model in _class_models(tree):
            if model and re.search(r"\.next_by_(code|id)\(", ast.get_source_segment(text, cls) or ""):
                out.add(model)
    return out


def check_regen_sequence(ix, path, lines, added, moddir, vfs):
    if "/tests/" in path:
        return []
    from .verify_module import _class_models
    from .verify_rights import _methods, model_calls
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    seq, methods, out = None, None, []
    for cls, model in _class_models(tree):
        for fn in (f for f in cls.body if isinstance(f, ast.FunctionDef) and model):
            if not added & set(range(fn.lineno, (fn.end_lineno or fn.lineno) + 1)):
                continue
            calls = model_calls(ast.get_source_segment(text, fn) or "", model)
            dropped = {m for m, meth, _s, _l in calls if meth == "unlink"}
            if not dropped:
                continue
            seq = seq if seq is not None else _sequence_models(moddir, vfs)
            if not dropped & seq:
                continue
            methods = methods if methods is not None else _methods(moddir, vfs)
            made = {m for m, meth, _s, _l in calls if meth == "create"}
            for m, meth, _s, _l in calls:                 # one hop: self._create_statements()
                if (m, meth) in methods and meth != fn.name:
                    made |= {t for t, sub, _s2, _l2 in model_calls(methods[(m, meth)], m) if sub == "create"}
            for m in sorted(dropped & seq & made):
                out.append((fn.lineno, "WARN", "regen-sequence", f"{fn.name} deletes {m} records and creates them "
                            "again, and their name comes from ir.sequence: every rerun (a month closed twice) takes a "
                            "new number and loses what users typed on the old records. Update the existing drafts in "
                            "place, or carry name and the user-entered fields over to the new ones (and test a rerun)"))
    return out


# ── search-unstored (verify_flow.check_search_domains) ──────────────────────
@functools.lru_cache(maxsize=None)
def stored_before(ix, model, field):
    """(old version, search method, 'file:line') when model.field is computed with search= here and not stored, while
    the same file of the previous version's checkout beside this one stored it; else None.
    ponytail: same relative file only; a field moved to another file between versions is not seen."""
    from .cmd_where import member_hits
    from .verify_flow import _def_text
    from .verify_removed import _release, older_checkouts
    olds = older_checkouts(ix.src)
    if not olds:
        return None
    old = max(olds, key=lambda p: _release(p) or 0)
    for h in member_hits(ix, model, field)[0]:
        code = _def_text(h.get("file", ""), h.get("start") or h.get("line") or 1, h.get("end") or h.get("line") or 1)
        method = re.search(r"\bsearch\s*=\s*['\"](\w+)", code)
        if not method or "compute=" not in code or re.search(r"store\s*=\s*True", code):
            continue
        rel = os.path.relpath(h["file"], ix.src)
        try:
            tree = ast.parse(_read(old, rel))
        except (SyntaxError, ValueError):
            continue
        text = _read(old, rel)
        for st in ast.walk(tree):
            if isinstance(st, ast.Assign) and any(isinstance(t, ast.Name) and t.id == field for t in st.targets) \
                    and re.search(r"store\s*=\s*True", ast.get_source_segment(text, st) or ""):
                return _release(old), method.group(1), f"{rel}:{h.get('line')}"
    return None


def unstored_msg(model, field, info):
    old, method, where = info
    return (f"{model}.{field} was a stored column in {old}; here it is computed and searched through {method} "
            f"({where}), which may not match what the column matched (20: product.category complete_name compares "
            "the text with each category's own name, so '=' on 'All / Saleable' finds nothing, silently). Read that "
            "method, or search on stored fields (name, parent_id ...)")


# ── action-path ───────────────────────────────────────────────────────────────
ACTION_REC = re.compile(r"<record\b[^>]*\bmodel=[\"']ir\.actions\.[\w.]+[\"'][^>]*>(.*?)</record>", re.S)
PATH_FIELD = re.compile(r"<field\s+name=[\"']path[\"']\s*>\s*([^<\s]+)\s*</field>")


def _paths(text):
    """[(path, line)] of every action record of an XML text."""
    out = []
    for m in ACTION_REC.finditer(text):
        p = PATH_FIELD.search(m.group(1))
        if p:
            out.append((p.group(1), text.count("\n", 0, m.start(1) + p.start()) + 1))
    return out


@functools.lru_cache(maxsize=None)
def _indexed_paths(ix):
    """{path: [module]} of every action of the indexed checkout and project roots (files the index saw)."""
    out = {}
    for mod, f in ix.q("select distinct module, file from records where model like 'ir.actions.%'"):
        for p, _ln in _paths(_read(f)):
            out.setdefault(p, []).append(mod)
    return out


def check_action_paths(ix, path, lines, added, moddir, vfs):
    if not re.search(r"^    path = fields\.Char", _read(ix.src, "odoo", "addons", "base", "models", "ir_actions.py"), re.M):
        return []                                              # 17: actions have no path
    mine = _paths("\n".join(lines))
    if not any(ln in added for _p, ln in mine):
        return []
    mod = os.path.basename(moddir)
    own = {}
    for root, _d, files in os.walk(moddir):
        for f in files:
            p = os.path.join(root, f)
            if f.endswith(".xml") and p != path:
                for pth, _ln in _paths("\n".join(vfs[p]) if p in vfs else _read(p)):
                    own.setdefault(pth, []).append(os.path.relpath(p, moddir))
    from .verify import closure
    deps = closure(ix, mod)
    seen, out = {}, []
    for pth, ln in mine:
        if ln in added and (not re.fullmatch(r"[a-z][a-z0-9_-]*", pth) or pth.startswith(("m-", "action-")) or pth == "new"):
            good = re.sub(r"[^a-z0-9_-]+", "-", pth.lower()).strip("-_")
            if not re.fullmatch(r"[a-z][a-z0-9_-]*", good) or good.startswith(("m-", "action-")) or good == "new":
                good = f"{mod.replace('_', '-')}-{good}".rstrip("-")
            out.append((ln, "ERROR", "action-path", f"path {pth!r}: an action path takes only lowercase letters, digits, "
                        "_ and -, starts with a letter, and is not 'new' or 'm-...' / 'action-...' "
                        f"(odoo/addons/base/models/ir_actions.py _check_path), so this install fails. Write {good!r}"))
            continue
        twice = seen.get(pth)
        seen.setdefault(pth, ln)
        others = sorted(set(m for m in _indexed_paths(ix).get(pth, []) if m != mod))
        if ln not in added or not (others or own.get(pth) or twice):
            continue
        where = others + own.get(pth, []) + ([f"line {twice}"] if twice else [])
        hard = twice or own.get(pth) or any(m in deps for m in others)
        out.append((ln, "ERROR" if hard else "WARN", "action-path", f"path {pth!r} is already used by "
                    f"{', '.join(where[:4])}: a path is unique in the database (ir.actions _path_unique), so "
                    + ("this install fails" if hard else "a database with both modules cannot install the second")
                    + f". Start it with the module name, e.g. {mod.replace('_', '-')}-{pth}"))
    return out


def _texts(moddir, ext):
    return "".join(_read(r, f) for r, _d, fs in os.walk(moddir) for f in fs if f.endswith(ext))


# ── app-icon, app-page (manifest) ─────────────────────────────────────────────
def _md5(path):
    try:
        data = open(path, "rb").read()
    except OSError:
        return None
    # a PNG ends at its IEND chunk: bytes appended after it are no new picture (a build appended text to a copied core
    # icon to get past this check)
    end = data.find(b"IEND") if data.startswith(b"\x89PNG") else -1
    return hashlib.md5(data[:end + 8] if end >= 0 else data).hexdigest()


@functools.lru_cache(maxsize=None)
def _icons(ix):
    """[(module, md5, is core)] of every indexed module that has static/description/icon.png."""
    core = [os.path.join(ix.src, d) + os.sep for d in os.listdir(ix.src) if d in ("odoo", "addons") or d.startswith("enterprise")]
    out = []
    for name, mpath in ix.q("select name, path from modules"):
        h = _md5(os.path.join(mpath or "", "static", "description", "icon.png"))
        if h:
            out.append((name, h, any(mpath.startswith(c) for c in core)))
    return out


def check_app_page(ix, path, lines, added, moddir):
    man, mod, out = _manifest(moddir), os.path.basename(moddir), []
    desc = os.path.join(moddir, "static", "description")
    app = man.get("application") or re.search(rf"web_icon=[\"']{mod},static/description/icon\.png", _texts(moddir, ".xml"))
    h = _md5(os.path.join(desc, "icon.png")) if app else None
    icons = _icons(ix) if h else []
    # a core module of the same name with this very icon: the core module itself, staged as new
    if h and not any(n == mod and c and i == h for n, i, c in icons):
        same = sorted({n for n, i, _c in icons if i == h and n != mod})
        if same:
            out.append((1, "WARN", "app-icon", f"{mod}'s static/description/icon.png is the same picture as the icon of "
                        f"{', '.join(same[:3])}{' ...' if len(same) > 3 else ''}: Odoo shows it for this app in Apps, "
                        "in the Settings sidebar and on the home menu, so users cannot tell the apps apart. Give the "
                        "app its own icon before publishing"))
    page = _read(desc, "index.html")
    from .project import is_oca
    if page and not is_oca(desc):                 # OCA: oca-gen-addon-readme writes this page, <style> included
        tags = sorted(set(t.lower() for t in re.findall(r"<(style|script|link)\b", page, re.I)))
        if tags:
            out.append((1, "WARN", "app-page", f"static/description/index.html has <{'>, <'.join(tags)}>: the Apps "
                        "screen strips them (html_sanitize in base/models/ir_module.py _get_desc). Use plain markup "
                        "and style= attributes"))
        missing = []
        for src in re.findall(r"<img\b[^>]*\bsrc=[\"']([^\"']+)[\"']", page, re.I):
            if "//" in src or src.startswith("data:"):
                continue
            rel = src.split(f"/{mod}/", 1)[1] if f"/{mod}/" in src else (src if "static/" in src else os.path.join("static", "description", src))
            if not os.path.isfile(os.path.join(moddir, rel.lstrip("/"))):
                missing.append(src)
        if missing:
            out.append((1, "WARN", "app-page", f"index.html shows {', '.join(missing[:3])}, which the module does not "
                        "have (a relative src is read from static/description/): the Apps page shows a broken image"))
    images = man.get("images") or []
    gone = [i for i in images if not os.path.isfile(os.path.join(moddir, i))]
    if gone:
        out.append((1, "WARN", "app-page", f"manifest images lists {', '.join(gone)}, which does not exist"))
    if os.path.isfile(os.path.join(desc, "banner.png")) and "static/description/banner.png" not in images:
        out.append((1, "WARN", "app-page", "static/description/banner.png exists but the manifest has no "
                    "'images': ['static/description/banner.png']: the app store shows no banner"))
    return out


def check_cr(ix, path, lines, added, moddir, vfs):
    """Dispatch by file kind (called from verify_module.check_new_code)."""
    if path.endswith("__manifest__.py"):
        return check_app_page(ix, path, lines, added, moddir)
    if path.endswith(".js"):
        return check_owl_props(ix, path, lines, added)
    if path.endswith(".py"):
        return check_regen_sequence(ix, path, lines, added, moddir, vfs)
    if path.endswith(".xml"):
        return check_action_paths(ix, path, lines, added, moddir, vfs)
    return []
