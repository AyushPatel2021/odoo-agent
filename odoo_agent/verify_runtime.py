"""Runtime checks: bugs that pass install and only break when the code runs. They are bugs, not style, so they run on every module, on the added lines only.

  constrains-unstored  @api.constrains on a computed / related field that is not stored and has no inverse, or on a
                       dotted name: Odoo never runs the constraint for it
  depends-unsearchable @api.depends('a.b') where a is computed, not stored and has no search=: Odoo cannot find the
                       records to recompute when b changes (e.g. sale.order.project_ids)
  js-import-missing    import { X } from "@web/..." where that file of this checkout exports no X: a missing
                       import breaks the whole backend
  pg-name-long         a model table or many2many relation table over PostgreSQL's 63 characters (report.<module>.<id>)
  sql-percent          a lone % in SQL run with parameters (or in SQL()), %% / %s in SQL run without them
  write-recursion      a write() override that writes the same model again with no guard: RecursionError

A search domain on a non-stored computed field without search= is already verify_flow.check_search_domains.
"""
import ast
import difflib
import functools
import os
import re
import subprocess
from xml.etree import ElementTree

from .cmd_where import ROOT_CLASS, member_hits, own_classes
from .index import FRAMEWORK
from .types import RE_COMODEL, SAME_MODEL, Types
from . import history, project
from .disk_cache import checkout_memo


def _rp(path):
    """A file named in a message: from its own checkout (addons/web/...), else its full path. relpath from the
    folder the check runs in gave ../../../../home/... for a project kept outside the checkout."""
    path = os.path.abspath(path)
    return project.rel(path, project._source_above(path))


def check_runtime(ix, path, lines, added, moddir=None, vfs=None):
    if path.endswith(".js"):
        return check_js_imports(ix, path, lines, added, moddir, vfs or {})
    if path.endswith(".xml"):
        return check_parent_outside_lines(ix, path, lines, added) if ix is not None and "/tests/" not in path else []
    if not path.endswith(".py") or "/tests/" in path:
        return []
    # dead code: a migration script in a module that was never installed anywhere
    if "/migrations/" in path and moddir and 1 in added:
        from .verify_module import is_new_module
        from .core_scope import in_core
        # Odoo's own modules are released ones: databases of the previous series upgrade through them (helpdesk's
        # migrations/10.0.1.2), even where the checkout is no git tree and the module reads as new
        if is_new_module(moddir) and not in_core(moddir):
            return [(1, "WARN", "new-migration", "a migration script in a NEW module: no database has an older version "
                     "of it, so it never runs. Remove the migrations/ folder (data and defaults belong in the module)")]
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    out = check_sql_percent(added, tree) + check_write_recursion(added, tree) + check_pg_names(added, tree) \
        + check_upload_unchecked(lines, added, tree) + check_paid_share_gross(lines, added, tree) + check_waiting_difference(lines, added) + check_document_on_create(lines, added, tree) + check_portal_as_odoobot(lines, added, tree) + check_meeting_twice(lines, added, tree) + check_repair_warranty(lines, added, tree) + check_return_source(lines, added) + check_equality_special_case(lines, added, tree) + (check_prompt_undated(lines, added, tree, moddir, vfs or {}) if moddir else [])
    from .verify_loops import check_loops      # or-precedence, self-in-loop
    out += check_loops(lines, added, tree, moddir, vfs, path)
    from .verify_fixmined import check_fixmined   # shapes of bugs Odoo itself fixed (create self, company, sudo, sequence)
    out += check_fixmined(ix, path, lines, added, tree, moddir)
    if ix is not None:
        from .verify_flow import _module_field_defs
        mdefs = _module_field_defs(moddir, vfs or {}) if moddir else {}
        out += check_constrains_unstored(ix, added, tree, mdefs) + check_depends_unsearchable(ix, added, tree, mdefs)
        out += check_company_dependent_loop(ix, lines, added, tree) + check_read_after_super(ix, path, lines, added, tree)
        out += check_single_model_method(ix, lines, added, tree) + check_maybe_unbound(lines, added, tree, ix)
        out += check_reacting_writes(ix, path, lines, added, tree, vfs or {})
        out += check_one_way_sync(ix, added, tree)
        if moddir and __import__("odoo_agent.verify_module", fromlist=["x"]).is_new_module(moddir):
            out += check_default_prefix(ix, added, tree)     # a released module's field names are its API
        # Odoo's way of fixing a released module
        out += check_bypasses_setter(ix, path, lines, added, tree)
        out += check_update_drops(ix, path, lines, added, tree, vfs or {})
        if moddir:
            from .verify_module import is_new_module
            out += check_conditional_super(ix, path, lines, added, tree, moddir)
            out += check_hook_in_base(ix, path, lines, added, tree, moddir)
            # the stable-version rules are for Odoo's own released modules (inside the checkout), not for a
            # project's module, where a new field in your own module is ordinary work (test_odoo_check)
            from .project import find_source
            src = find_source(moddir)
            parent = os.path.dirname(os.path.abspath(moddir))
            core = bool(src) and (parent in (os.path.join(src, "addons"), os.path.join(src, "odoo", "addons"))
                                  or os.path.basename(parent).startswith("enterprise"))
            old = None if is_new_module(moddir) or not core else _old_text(path, vfs or {})
            out += check_stable_release(ix, path, lines, added, tree, moddir, old) if old else []
            out += check_dropped_hook_call(ix, path, lines, added, tree, old) if old else []
    return out


def _codes(ix, mdefs, model, field):
    """Full definition source of model.field across its chain, plus the module's own definition."""
    from .verify_flow import _def_text
    codes = [_def_text(h.get("file", ""), h.get("start") or h.get("line") or 1, h.get("end") or h.get("line") or 1)
             or h.get("code") or "" for h in member_hits(ix, model, field)[0] if h["kind"] != "method"]
    return codes + ([mdefs[(model, field)]] if (model, field) in mdefs else [])


def _decorated(cls, deco):
    """(decorator line, function, [string args]) of every @api.<deco>(...) method of a class."""
    for fn in (s for s in cls.body if isinstance(s, ast.FunctionDef)):
        for d in fn.decorator_list:
            if isinstance(d, ast.Call) and ast.unparse(d.func) == f"api.{deco}":
                yield d.lineno, fn, [a.value for a in d.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]


# ── constrains-unstored: Odoo 20 odoo/orm/models.py:572-574 (19:
# orm/models.py:539-541, 18: models.py:922-924, 17: models.py:871-873) warns for a name that is no field or a field
# that is not (store or inverse or inherited): such a field is never in the create / write values _validate_fields
# compares with, so the method never runs for it. Dotted names are ignored (odoo/orm/decorators.py:71-72) ──
def _writeable(codes):
    # judge the field() keywords, not the `name = ` in front: a field NAMED related is a plain Char (base ir_model.py
    # `related = fields.Char(...)`); store="True" is a true value too (l10n_au_hr_payroll_account l10n_au_super_fund.py)
    joined = " ".join(re.sub(r"^\s*\w+\s*[:=][^(]*?\(", "(", c, count=1) for c in codes)
    if re.search(r"\bstore\s*=\s*(?:True\b|['\"]\w)|\binverse\s*=", joined) or not re.search(r"\b(compute|related)\s*=", joined):
        return True
    return bool(re.search(r"\brelated\s*=", joined) and re.search(r"\breadonly\s*=\s*False", joined))


def check_constrains_unstored(ix, added, tree, mdefs):
    from .verify_module import _class_models
    out = []
    for cls, model in _class_models(tree):
        # an AbstractModel mixin constrains fields its concrete heirs declare (account_avatax
        # account_external_tax_mixin.py: partner_id / fiscal_position_id come from account.move / sale.order)
        abstract = any(ast.unparse(b).endswith("AbstractModel") for b in cls.bases)
        for ln, _fn, names in _decorated(cls, "constrains") if model else ():
            if ln not in added:
                continue
            for name in names:
                if "." in name:
                    out.append((ln, "WARN", "constrains-unstored", f"@api.constrains('{name}'): Odoo ignores dotted "
                                "names (odoo/orm/decorators.py:71), so this method never runs when that field changes. "
                                f"Constrain '{name.split('.')[0]}' here, and the target field on its own model"))
                    continue
                codes = _codes(ix, mdefs, model, name)
                if not codes and not abstract:
                    known = own_classes(ix, model) or any(m == model for m, _f in mdefs)
                    if known:
                        out.append((ln, "WARN", "constrains-unstored", f"@api.constrains('{name}'): {model} has no field "
                                    f"'{name}', so this method never runs for it (Odoo logs 'is not a field name', "
                                    "odoo/orm/models.py:572 on 20)"))
                elif not _writeable(codes):
                    out.append((ln, "WARN", "constrains-unstored", f"@api.constrains('{name}'): {model}.{name} is "
                                "computed or related, not stored and has no inverse: it is never in the values a "
                                "create / write saves, so Odoo never runs this constraint when it changes (it logs 'is "
                                "not writeable', odoo/orm/models.py:574 on 20, odoo/models.py:873 on 17). Constrain the "
                                "stored fields it is computed from, or store it"))
    return out


# ── depends-unsearchable: Odoo 20 odoo/orm/fields.py:964-971 (19:
# orm/fields.py:840, 18: fields.py:831, 17: fields.py:809): a field before the last step of a dependency must be
# _description_searchable (store, search= or compute_sql=, fields.py:1030-1031) or the ORM cannot reverse the path to
# the records to recompute. Related fields are taken as searchable (they are when their target is, fields.py:690) ──
def _comodel(types, mdefs, model, field):
    found = types.comodel(model, field)
    if not found and (model, field) in mdefs:
        m = RE_COMODEL.search("x = " + mdefs[(model, field)])
        found = m and (m.group(1) or m.group(2))
    return found


def check_depends_unsearchable(ix, added, tree, mdefs):
    from .verify_flow import _unsearchable
    from .verify_module import _class_models
    out, types = [], Types(ix)
    for cls, model in _class_models(tree):
        # the ORM stops a wizard's dependency at its first hop into a regular model (fields.py:944-948)
        if not model or any("TransientModel" in ast.unparse(b) for b in cls.bases):
            continue
        for ln, _fn, paths in _decorated(cls, "depends"):
            for path in paths if ln in added else ():
                cur, segs = model, path.split(".")
                for i, seg in enumerate(segs[:-1]):
                    if _unsearchable(ix, cur, seg, mdefs):
                        out.append((ln, "WARN", "depends-unsearchable", f"@api.depends('{path}'): {cur}.{seg} is "
                                    "computed, not stored and has no search=, so Odoo cannot find which records to "
                                    f"recompute when {'.'.join(segs[i + 1:])} changes: they keep the old value (Odoo warns "
                                    "'should be searchable' at load, odoo/orm/fields.py:964 on 20, odoo/fields.py:809 on "
                                    f"17). Store {seg}, give it search=, or depend on the stored fields it is computed from"))
                        break
                    cur = _comodel(types, mdefs, cur, seg)
                    if not cur:
                        break
    return out


# ── js-import-missing: Odoo maps @<module>/<path> to
# <module>/static/src/<path>.js or <path>/index.js (odoo/tools/js_transpiler.py:67-95 on 20) and turns a named import
# into `const { X } = require(...)` (js_transpiler.py:447): a name the file does not export is undefined, the first
# use throws, and at module level (extends / patch) the module and every module importing it fail to load ──
IMPORT = re.compile(r"""^[ \t]*import\s+(?:[\w$]+\s*,\s*)?\{([^}]*)\}\s*from\s*(["'])([^"']+)\2""", re.M)
EXPORT_DECL = re.compile(r"^[ \t]*export\s+(?:default\s+)?(?:async\s+)?(?:function\s*\*?|class|const|let|var)\s+([\w$]+)", re.M)
EXPORT_LIST = re.compile(r"^[ \t]*export\s*\{([^}]*)\}", re.M)
EXPORT_STAR = re.compile(r"""^[ \t]*export\s*\*\s*(?:as\s+([\w$]+)\s*)?from\s*["']([^"']+)["']""", re.M)
EXPORT_ASSIGN = re.compile(r"\bObject\.assign\(\s*__exports\s*,\s*\{([^}]*)\}")
MOCK_ASSIGN = re.compile(r"\breturn\s+Object\.assign\(\s*[\w$]+\s*,\s*\{([^}]*)\}")
EXPORT_UNKNOWN = re.compile(r"^[ \t]*export\s+(?:const|let|var)\s*[\[{]", re.M)    # destructured: names not parsed


def _js_target(ix, moddir, here, spec):
    """(module dir or None, file or None) the import spec names; (None, None) when it is not checkable."""
    if spec.startswith("."):
        p = os.path.normpath(os.path.join(os.path.dirname(here), spec))
        mod_dir = moddir
    elif spec.startswith("@") and "/" in spec and not spec.startswith("@odoo/"):
        mod, _s, rest = spec[1:].partition("/")
        roots = [(getattr(ix, "root_of", None) or {}).get(mod), os.path.dirname(moddir or "")]
        src = getattr(ix, "src", "") or ""
        roots += [os.path.join(src, "addons"), os.path.join(src, "odoo", "addons")] if src else []
        mod_dir = next((os.path.join(r, mod) for r in roots if r and os.path.isfile(os.path.join(r, mod, "__manifest__.py"))), None)
        if not mod_dir or rest.startswith("../lib"):
            return None, None
        p = os.path.normpath(os.path.join(mod_dir, "static", "src", rest))
    else:
        return None, None
    for f in (p, p + ".js", os.path.join(p, "index.js")):
        if f.endswith(".js") and os.path.isfile(f):
            return mod_dir, f
    return mod_dir, _alias_file(mod_dir, spec) if spec.startswith("@") else None


def _alias_file(mod_dir, spec):
    """18 / 19 legacy test helpers are named by an `/** @odoo-module alias=<spec> */` header, not by their path
    (odoo18 web/static/tests/legacy/helpers/utils.js is @web/../tests/helpers/utils; js_transpiler.py:670). Without
    this, core 18 sale/static/tests/sale_product_field_tests.js:3 gets a false js-import-missing ERROR."""
    pat = re.compile(rf"@odoo-module\b[^\n]*\balias={re.escape(spec)}(?=[\s*])")
    for root, _d, files in os.walk(os.path.join(mod_dir, "static")):
        for fn in files:
            if fn.endswith(".js"):
                p = os.path.join(root, fn)
                with open(p, encoding="utf-8", errors="ignore") as fh:
                    if pat.search(fh.read(500)):
                        return p
    return None


def _read_js(f, vfs):
    if f in vfs:
        return "\n".join(vfs[f])
    try:
        return open(f, encoding="utf-8", errors="ignore").read()
    except OSError:
        return ""


def js_exports(ix, f, vfs, depth=0):
    """Names the file exports (following export * from), or None when they cannot all be read."""
    text = _read_js(f, vfs)
    if EXPORT_UNKNOWN.search(text) or depth > 4:
        return None
    names = set(EXPORT_DECL.findall(text))
    names |= {"default"} if re.search(r"^[ \t]*export\s+default\b", text, re.M) else set()
    for m in EXPORT_LIST.finditer(text):
        names |= {re.split(r"\s+as\s+", e.strip())[-1] for e in m.group(1).split(",") if e.strip()}
    # a bundled library's `Object.assign(__exports, { Registry, helpers, ... })` (o_spreadsheet.js)
    names |= {k for m in EXPORT_ASSIGN.finditer(text) for k in _object_keys(m.group(1))}
    for m in EXPORT_STAR.finditer(text):
        if m.group(1):
            names.add(m.group(1))
            continue
        _d, sub = _js_target(ix, None, f, m.group(2))
        more = js_exports(ix, sub, vfs, depth + 1) if sub else None
        if more is None:
            return None
        names |= more
    return names


def _object_keys(body):
    """Keys of a JS object literal body: `a, b: c, d` gives a, b, d."""
    return {k.split(":")[0].strip() for k in re.sub(r"//[^\n]*|/\*.*?\*/", "", body, flags=re.S).split(",") if k.strip()}


_MOCKED = {}


def _mocked_names(ix):
    """Names hoot test mocks add to the module they replace (web/static/tests/_framework/mock_indexed_db.hoot.js
    `return Object.assign(indexedDBModule, { _OriginalIndexedDB: IndexedDB })`): a test may import them."""
    src = getattr(ix, "src", "") or ""
    if src not in _MOCKED:
        _MOCKED[src] = set()
        for top in ("addons", os.path.join("odoo", "addons")):
            for root, _d, files in os.walk(os.path.join(src, top, "web", "static", "tests")) if src else ():
                for fn in files:
                    if fn.endswith(".hoot.js"):
                        text = _read_js(os.path.join(root, fn), {})
                        _MOCKED[src] |= {k for m in MOCK_ASSIGN.finditer(text) for k in _object_keys(m.group(1))}
                        # mock_functions.hoot.js: `functionsModule.clearMemoizeCaches = ...; return functionsModule;`
                        for ret in set(re.findall(r"\breturn\s+(\w+)\s*;", text)):
                            _MOCKED[src] |= set(re.findall(rf"(?<![\w$.]){ret}\.(\w+)\s*=(?!=)", text))
    return _MOCKED[src]


def _removed_from_assets(path, moddir):
    """The manifest takes this file out of its bundles with ('remove', glob) (knowledge 18:
    ('remove', 'knowledge/static/tests/legacy/**/*')) and adds it to no bundle by its own name: it never loads."""
    import glob
    man = os.path.join(moddir or "", "__manifest__.py")
    try:
        text = open(man, encoding="utf-8", errors="ignore").read()
        assets = ast.literal_eval(text).get("assets", {}) if "'remove'" in text or '"remove"' in text else {}
    except (OSError, ValueError, SyntaxError, AttributeError):
        return False
    here, base = os.path.realpath(path), os.path.dirname(os.path.realpath(moddir))
    removed = named = False
    for entries in assets.values():
        for e in entries if isinstance(entries, list) else ():
            pat = e[-1] if isinstance(e, (list, tuple)) and e and isinstance(e[-1], str) else e if isinstance(e, str) else ""
            if not pat or ("*" in pat) and not (isinstance(e, (list, tuple)) and e[0] == "remove"):
                continue
            hits = {os.path.realpath(f) for f in glob.glob(os.path.join(base, pat), recursive=True)}
            if here in hits:
                if isinstance(e, (list, tuple)) and e[0] == "remove":
                    removed = True
                else:
                    named = True
    return removed and not named


def _only_in_dead_bundles(ix, path, moddir):
    """Every bundle the module's manifest lists this file in belongs to another module and is named nowhere else in
    the checkout (no manifest fills it, no template or code loads it): nothing ever serves it (pos_settle_due 18
    'point_of_sale.assets_qunit_tests', a bundle point_of_sale no longer has)."""
    import glob
    from .verify_version_traps_js import _addon_roots
    src = getattr(ix, "src", None)
    try:
        assets = ast.literal_eval(open(os.path.join(moddir or "", "__manifest__.py"), encoding="utf-8",
                                       errors="ignore").read()).get("assets")
    except (OSError, ValueError, SyntaxError, AttributeError):
        return False
    if not src or not isinstance(assets, dict):
        return False
    here, base, own = os.path.realpath(path), os.path.dirname(os.path.realpath(moddir)), os.path.basename(moddir.rstrip("/"))
    names = {b for b, entries in assets.items() for e in (entries if isinstance(entries, list) else ())
             if not (isinstance(e, (list, tuple)) and e and e[0] == "remove")
             for pat in [e[-1] if isinstance(e, (list, tuple)) and e and isinstance(e[-1], str) else e if isinstance(e, str) else ""]
             if pat and here in {os.path.realpath(f) for f in glob.glob(os.path.join(base, pat), recursive=True)}}
    man = os.path.realpath(os.path.join(moddir, "__manifest__.py"))
    for b in names or [None]:
        if b is None or b.split(".")[0] == own:
            return False
        # the owner module declares its bundles, and this is not one of them
        try:
            theirs = next((ast.literal_eval(open(m, encoding="utf-8", errors="ignore").read()).get("assets")
                           for d in _addon_roots(src) for m in [os.path.join(d, b.split(".")[0], "__manifest__.py")]
                           if os.path.isfile(m)), None)
        except (OSError, ValueError, SyntaxError, AttributeError):
            return False
        if not isinstance(theirs, dict) or b in theirs:
            return False
        r = subprocess.run(["grep", "-rlF", "--include=*.py", "--include=*.xml", "--include=*.js", b,
                            *[d for d in _addon_roots(src) if os.path.isdir(d)]], capture_output=True, text=True)
        if {os.path.realpath(x) for x in r.stdout.split()} - {man}:
            return False
    return True


def _listed_in_assets(path, moddir):
    """The module's manifest lists this file in some asset bundle (a glob or its name); True when it cannot tell (no
    manifest, no assets key, a file outside static/). pos_online_payment_self_order 18 names one tour file of
    static/tests/tours/ and leaves the others out: they never load, their imports are never resolved.
    ponytail: only the module's own manifest; a file another module lists by path reads as unlisted."""
    import glob
    try:
        assets = ast.literal_eval(open(os.path.join(moddir or "", "__manifest__.py"), encoding="utf-8",
                                       errors="ignore").read()).get("assets")
    except (OSError, ValueError, SyntaxError, AttributeError):
        return True
    if not isinstance(assets, dict) or "/static/" not in path:
        return True
    here, base = os.path.realpath(path), os.path.dirname(os.path.realpath(moddir))
    for entries in assets.values():
        for e in entries if isinstance(entries, list) else ():
            if isinstance(e, (list, tuple)) and e and e[0] == "remove":
                continue
            pat = e[-1] if isinstance(e, (list, tuple)) and e and isinstance(e[-1], str) else e if isinstance(e, str) else ""
            if pat and here in {os.path.realpath(f) for f in glob.glob(os.path.join(base, pat), recursive=True)}:
                return True
    return False


def _skipped_test_spans(text):
    """[(start, end)] of the argument lists of test.todo( / test.skip( / describe.skip( calls (hoot): code that never
    runs. Parentheses are counted; strings and comments are not parsed (a ')' inside one ends the span early, which
    only makes the span shorter)."""
    out = []
    for m in re.finditer(r"\b(?:test|describe|it)\.(?:todo|skip)\s*\(", text):
        depth, i = 1, m.end()
        while i < len(text) and depth:
            depth += {"(": 1, ")": -1}.get(text[i], 0)
            i += 1
        out.append((m.start(), i))
    return out


@functools.lru_cache(maxsize=64)
def _xml_words(moddir):
    """Every word of the module's static XML templates."""
    words = set()
    for d, _s, fs in os.walk(os.path.join(moddir, "static")):
        for f in fs:
            if f.endswith(".xml"):
                try:
                    words |= set(re.findall(r"\w+", open(os.path.join(d, f), encoding="utf-8", errors="ignore").read()))
                except OSError:
                    pass
    return frozenset(words)


def _xml_mentions(moddir, word):
    return word in _xml_words(os.path.abspath(moddir))


def check_js_imports(ix, path, lines, added, moddir, vfs):
    if "/static/" not in path:
        return []
    text, out = "\n".join(lines), []
    # a test file its manifest lists in no bundle never loads (a source file that is not listed: not-in-assets)
    if moddir and (_removed_from_assets(path, moddir) or "/static/tests/" in path and not _listed_in_assets(path, moddir)):
        return out
    mocked = _mocked_names(ix) if "/static/tests/" in path else set()
    skipped = _skipped_test_spans(text)
    # the text with string literals and // comments blanked (same length): `describe("ensureFocus", ...)` names it
    code = re.sub(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|//[^\n]*', lambda x: " " * len(x.group(0)), text)
    for m in IMPORT.finditer(text):
        first = text.count("\n", 0, m.start()) + 1
        if not set(range(first, first + m.group(0).count("\n") + 1)) & added:
            continue
        spec = m.group(3)
        mod_dir, f = _js_target(ix, moddir, path, spec)
        if mod_dir and not f:
            out.append((first, "ERROR", "js-import-missing", f"import from \"{spec}\": no such file in this Odoo "
                        f"({project.rel(mod_dir, getattr(ix, 'src', None))}/static/src has no {spec.split('/', 1)[-1]}.js or /index.js, "
                        "odoo/tools/js_transpiler.py:67): the module never loads, nor any module that imports it"))
            continue
        exported = js_exports(ix, f, vfs) if f else None
        if exported is None:
            continue
        for item in re.sub(r"//[^\n]*|/\*.*?\*/", "", m.group(1), flags=re.S).split(","):
            name = re.split(r"\s+as\s+", item.strip())[0]
            if name and name not in exported and name not in mocked:
                kept = ""
                local = re.split(r"\s+as\s+", item.strip())[-1]
                # used only inside test.todo(...) / test.skip(...) bodies (html_editor selection.test.js): never runs
                uses = [u.start() for u in re.finditer(rf"(?<![\w$.]){re.escape(local)}(?![\w$])", code)
                        if not m.start() <= u.start() < m.end()]
                if uses and all(any(a <= u < b for a, b in skipped) for u in uses):
                    continue
                # only stored on the component (`this.escape = escape;`, mail thread.js) and that property is read
                # nowhere: not in this file, not in a template of the module: storing undefined throws nothing
                stored = [re.match(rf"this\.(\w+)\s*=\s*{re.escape(local)}\s*[;\n]", code[code.rfind("\n", 0, u) + 1:].lstrip())
                          for u in uses]
                if uses and all(stored) and moddir and not any(
                        len(re.findall(rf"\.{p.group(1)}\b", code)) > 1 or _xml_mentions(moddir, p.group(1)) for p in stored):
                    uses, kept = [], stored[0].group(1)
                # never used past its import: undefined, but nothing reads it (a leftover import of DropdownItem)
                if not uses:
                    out.append((first, "WARN", "js-import-missing", f"\"{spec}\" exports no {name} in this Odoo "
                                f"({project.rel(f, getattr(ix, 'src', None))}) and nothing here uses it"
                                + (f" (only stored as this.{kept}, read nowhere)" if kept else "") + ": it is undefined "
                                "(harmless through the transpiler, no throw). Remove the import"))
                    continue
                near = difflib.get_close_matches(name, sorted(exported), n=3, cutoff=0.6)
                out.append((first, "ERROR", "js-import-missing", f"\"{spec}\" exports no {name} in this Odoo "
                            f"({project.rel(f, getattr(ix, 'src', None))}): the import is undefined (Odoo turns it into const {{ {name} }} = "
                            "require(...), odoo/tools/js_transpiler.py:447), the first use throws, and at module level "
                            "the module and every module importing it fail to load (a whole backend once)"
                            + (f". Exported names close to it: {', '.join(near)}" if near else "")))
    # a test file only listed in bundles nothing serves never loads (one grep of the checkout, only when it found one)
    if out and "/static/tests/" in path and moddir and _only_in_dead_bundles(ix, path, moddir):
        return []
    return out


# ── pg-name-long: check_pg_name
# refuses names over 63 characters (odoo/orm/utils.py:94-99 on 20, odoo/models.py:135-140 on 17) for every model's
# _table, AbstractModel too (odoo/orm/model_classes.py:228), and for a many2many relation (fields_relational.py:1338,
# 17: fields.py:4796), whose default is '<table1>_<table2>_rel' of the sorted tables (fields_relational.py:1325-1330) ──
def check_pg_names(added, tree):
    from .verify_module import _class_models
    out = []
    for cls, model in _class_models(tree):
        vals = {s.targets[0].id: s for s in cls.body if isinstance(s, ast.Assign) and len(s.targets) == 1
                and isinstance(s.targets[0], ast.Name)}
        tab = vals.get("_table") or vals.get("_name")
        table = tab.value.value.replace(".", "_") if tab and isinstance(tab.value, ast.Constant) \
            and isinstance(tab.value.value, str) else (model or "").replace(".", "_")
        if tab and tab.lineno in added and len(table) > 63:
            out.append((tab.lineno, "ERROR", "pg-name-long", f"table name '{table}' is {len(table)} characters: "
                        "PostgreSQL allows 63 and Odoo refuses the model at install, an AbstractModel too ('Table name "
                        "... is too long', odoo/orm/utils.py:99 via model_classes.py:228 on 20). For a report model "
                        "report.<module>.<template>, shorten the template id"))
        abstract = any("AbstractModel" in ast.unparse(b) for b in cls.bases)
        for s in vals.values():
            if s.lineno not in added or not isinstance(s.value, ast.Call) or not ast.unparse(s.value.func).endswith("Many2many"):
                continue
            kw = {k.arg: k.value for k in s.value.keywords}
            pos = [a.value if isinstance(a, ast.Constant) else None for a in s.value.args]
            rel = kw.get("relation")
            rel = rel.value if isinstance(rel, ast.Constant) else (pos[1] if len(pos) > 1 else None)
            if not rel:
                como = kw.get("comodel_name")
                como = como.value if isinstance(como, ast.Constant) else (pos[0] if pos else None)
                computed = ("compute" in kw or "related" in kw) and not (
                    isinstance(kw.get("store"), ast.Constant) and kw["store"].value is True)
                if abstract or computed or not isinstance(como, str) or not table:
                    continue        # an abstract model's relation is named per inheriting model
                rel = "%s_%s_rel" % tuple(sorted([table, como.replace(".", "_")]))
            if isinstance(rel, str) and len(rel) > 63:
                out.append((s.lineno, "ERROR", "pg-name-long", f"many2many {s.targets[0].id}: relation table '{rel}' "
                            f"is {len(rel)} characters, PostgreSQL allows 63 and Odoo refuses it at install (odoo/orm/"
                            "fields_relational.py:1338 on 20). Give relation='<short>_rel' with column1= / column2="))
    return out


# ── sql-percent: Cursor.execute hands the
# params to psycopg2 (odoo/sql_db.py:418 on 20), which reads every % as a placeholder when there are params and none
# when there are not; SQL() always formats, so % must be %% even with no params (odoo/tools/sql.py:58-59, :136) ──
LONE = re.compile(r"%(?!s|\(\w+\)s)")


def _sql_text(node, fn):
    """The literal SQL text of a query argument (a str, an f-string, a name assigned once in the function), or None."""
    if isinstance(node, ast.Name) and fn is not None:
        vals = [s.value for s in ast.walk(fn) if isinstance(s, (ast.Assign, ast.AugAssign, ast.AnnAssign))
                for t in (s.targets if isinstance(s, ast.Assign) else [s.target])
                if isinstance(t, ast.Name) and t.id == node.id]
        node = vals[0] if len(vals) == 1 else None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "x" for v in node.values)
    return None


def check_sql_percent(added, tree):
    out = []
    funcs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call) and n.lineno in added and n.args):
        fn = next((f for f in reversed(funcs) if f.lineno <= call.lineno <= (f.end_lineno or 0)), None)
        func = ast.unparse(call.func)
        if func == "SQL" or func.endswith(".SQL"):
            sql = _sql_text(call.args[0], fn)
            if sql is not None and LONE.search(sql.replace("%%", "")):
                out.append((call.lineno, "ERROR", "sql-percent", "SQL() with a lone %: SQL always %-formats its code, "
                            "even with no arguments, so it raises (odoo/tools/sql.py:136 on 20). Write %% (LIKE 'a%%', "
                            "n %% 12), or pass the pattern as an argument"))
            continue
        if not (isinstance(call.func, ast.Attribute) and call.func.attr == "execute"
                and re.search(r"(^|[._])cr$", ast.unparse(call.func.value))):
            continue
        sql = _sql_text(call.args[0], fn)
        if sql is None:
            continue
        params = call.args[1] if len(call.args) > 1 else next((k.value for k in call.keywords if k.arg == "params"), None)
        has = params is not None and not (isinstance(params, ast.Constant) and params.value is None)
        if has and LONE.search(sql.replace("%%", "")):
            out.append((call.lineno, "ERROR", "sql-percent", "cr.execute(sql, params) with a lone % in the SQL: "
                        "psycopg2 reads it as a placeholder (IndexError: tuple index out of range, or 'unsupported "
                        "format character'; Cursor.execute passes the params on, odoo/sql_db.py:418 on 20). Write %% "
                        "(LIKE 'a%%', n %% 12), or pass the pattern as a parameter"))
        elif not has and re.search(r"%%|%s|%\(\w+\)s", sql):
            out.append((call.lineno, "ERROR", "sql-percent", "cr.execute(sql) WITHOUT params: psycopg2 sends the SQL as "
                        "written (odoo/sql_db.py:418 on 20), so %s / %(name)s reach PostgreSQL unfilled and %% stays "
                        "two characters (a syntax error in a modulo, two wildcards in LIKE). Pass the params, or write "
                        "a single %"))
    return out


# ── write-recursion: an
# override runs before core's `if not self: return True` (odoo/orm/models.py:3846 on 20), so a write() override that
# writes its own model again with no condition calls itself forever, an EMPTY recordset included ──
SAME = {"sudo", "with_user", "with_company", "with_env", "with_prefetch", "filtered", "filtered_domain", "sorted",
        "exists", "browse", "search", "ensure_one"}


def _same_model(node, local):
    """True when node is self (or a local holding self's model) through same-model calls only; with_context is a
    guard flag on purpose, so it does not count."""
    while True:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in SAME:
            node = node.func.value
        elif isinstance(node, ast.Subscript):
            node = node.value
        else:
            return isinstance(node, ast.Name) and (node.id == "self" or node.id in local)


def check_write_recursion(added, tree):
    out = []
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "write"):
        if not fn.args.args or fn.args.args[0].arg != "self":
            continue
        local = set()
        for st in fn.body:
            if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
                if _same_model(st.value, local):
                    local.add(st.targets[0].id)
            if isinstance(st, (ast.If, ast.For, ast.While, ast.Try, ast.With, ast.FunctionDef, ast.Return)):
                continue                                      # under a condition: may well be the guard
            for c in ast.walk(st):
                if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == "write" \
                        and c.lineno in added and _same_model(c.func.value, local):
                    out.append((c.lineno, "ERROR", "write-recursion", f"write() calls {ast.unparse(c.func.value)}"
                                ".write(...) on its own model with no condition: that write runs this override again, "
                                "which writes again, on an EMPTY recordset too (the override runs before core's `if "
                                "not self: return True`, odoo/orm/models.py:3846 on 20): RecursionError. Put it under "
                                "a condition the inner call fails (if moved and 'x' in vals:), or pass with_context("
                                "<flag>) and skip on the flag"))
    return out


# ── upload-unchecked (a portal upload saved as a "photo" whatever it is, instead of testing upload.mimetype in the
# controller). accept="image/*" is a hint to the browser only: a request
# made by hand sends any file, and the server stores it as the claim's photo ──
def check_upload_unchecked(lines, added, tree):
    out = []
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        if not any(ast.unparse(d.func if isinstance(d, ast.Call) else d).endswith("route") for d in fn.decorator_list):
            continue
        body = "\n".join(lines[fn.lineno - 1:fn.end_lineno])
        m = re.search(r"\.files\.(getlist|get)\(|\.files\[", body)
        if not m or "ir.attachment" not in body or re.search(r"mimetype|content_type|guess_mime|imghdr|image_process", body):
            continue
        no = fn.lineno + body[:m.start()].count("\n")
        if no in added or fn.lineno in added:
            out.append((no, "WARN", "upload-unchecked", "uploaded files are stored with no check of their type: "
                        "accept= in the form only guides the browser, a request made by hand sends any file. Test it "
                        "here before creating the attachment (upload.mimetype / upload.content_type startswith "
                        "'image/' for photos, or the types the request allows) and refuse the rest with a message"))
    return out


# ── prompt-undated: the language model does not know
# what day it is: without today's date (and the time zone) in what it is sent, it cannot turn "tomorrow at 10" into a
# date, so the meeting is never booked ──
# the CURRENT time: a call, or the prompt saying it ('Days from today' in a tool description, a strftime of a lead date
# are not: a module with both still books no meeting)
DATED = re.compile(r"now\(|today\(|context_today|[Tt]oday is|[Nn]ow is|[Cc]urrent (date|time)")


def check_prompt_undated(lines, added, tree, moddir, vfs):
    from .verify_module import _module_py_text
    texts = [t for p, t in _module_py_text(moddir, vfs) if "/tests/" not in p]
    if not any("calendar.event" in t for t in texts):
        return []                                         # the module books no meeting: a date may not matter
    from .verify_traps2 import _prompt_no_date
    if any(_prompt_no_date(t, set(range(1, t.count("\n") + 2)), moddir, vfs) for t in texts):
        return []                                         # prompt-no-date already says it (in some file of the module)
    prompts, dated, text = [], set(), "\n".join(lines)
    for t in texts:
        try:
            tr = ast.parse(t)
        except SyntaxError:
            continue
        for fn in (n for n in ast.walk(tr) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            body = ast.get_source_segment(t, fn) or ""
            dated |= {fn.name} if DATED.search(body) else set()
            if re.search(r"""['"]role['"]\s*:\s*['"]system""", body) or "prompt" in fn.name:
                prompts.append(body)
    calls = re.compile(r"\.(%s)\(" % "|".join(map(re.escape, dated))) if dated else None
    if not prompts or any(DATED.search(b) or (calls and calls.search(b)) for b in prompts) \
            or any(re.search(r"(?i)today is|current date", t) for t in texts):
        return []                                         # a prompt (or a helper it calls) gives the date
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        body = ast.get_source_segment(text, fn) or ""
        m = re.search(r"""['"]role['"]\s*:\s*['"]system""", body)
        if m:
            no = fn.lineno + body[:m.start()].count("\n")
            if no in added or fn.lineno in added:
                return [(no, "WARN", "prompt-undated", "the language model is never told what day and time it is now "
                         "(no date in any prompt), so it cannot turn 'tomorrow at 10' into a date and the meeting is "
                         "never booked at the agreed time: put today's date, weekday and the user's time zone in the "
                         "system prompt")]
    return []


# ── paid-share-gross: the paid share
# of an invoice skips the credit notes reconciled with it (they are not cash) but still divides by the invoice's FULL
# total: invoice 1000, 300 paid, 700 credited -> 30 % instead of 100 % of what was due, so the credit note takes back
# the wrong amount. Count the credit-note offset as settled, or divide by the total minus the credit notes
# (reversed_entry_id) ──
def check_paid_share_gross(lines, added, tree):
    out = []
    text = "\n".join(lines)
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        body = ast.get_source_segment(text, fn) or ""
        if not (re.search(r"matched_(debit|credit)_ids|account\.partial\.reconcile", body)
                and re.search(r"\.move_id\.move_type\s+(not\s+)?in\b", body) and "refund" in body
                and re.search(r"/\s*\(?\s*(\w+\s*\*\s*)?(total|abs\(|\w*amount_total)", body) and "amount_total" in body):
            continue
        if re.search(r"reversed_entry_id|reversal|amount_residual|net_due", body):
            continue
        m = re.search(r"amount_total", body)
        no = fn.lineno + body[:m.start()].count("\n")
        if no in added or fn.lineno in added:
            out.append((no, "WARN", "paid-share-gross", f"{fn.name}: credit notes reconciled with the invoice are left "
                        "out of what is paid, but the share is still divided by the invoice's full total, so it never "
                        "reaches 100 % once a credit note closes the invoice (1000 invoiced, 300 paid, 700 credited: "
                        "30 % instead of 100 % of what was due). Divide by the total minus the credit notes that reverse "
                        "it (account.move reversed_entry_id), or count the credit-note offset as settled"))
    return out


# ── waiting-difference ('waiting' shows -109.50 the day after a payout). A 'waiting / pending / to pay' figure written as (earned or due) minus (paid): the paid side holds money
# paid in the period for EARLIER periods, so the difference goes negative or double counts ──
WAITING = re.compile(r"\.(\w*(waiting|pending|to_pay|outstanding)\w*)\s*=\s*(?!.*\bmax\()(.+)\s-\s(.*\bpaid\w*.*)$")


def _summed_over(lines, no, name):
    """The recordset a local total was summed over (`full = sum(lines.mapped('x'))` -> 'lines'), or None."""
    for ln in reversed(lines[max(0, no - 31):no - 1]):
        a = re.match(rf"\s*{re.escape(name)}\s*=\s*(.+)$", ln)
        if a:
            b = re.search(r"\b(\w+)\.(?:mapped|filtered)\(|\bfor\s+\w+\s+in\s+(\w+)", a.group(1))
            return (b.group(1) or b.group(2)) if b else None
    return None


def check_waiting_difference(lines, added):
    out = []
    for no in sorted(added):
        m = WAITING.search(lines[no - 1]) if 0 < no <= len(lines) else None
        a, b = (m.group(3).strip(), m.group(4).strip()) if m else ("", "")
        # two totals of the SAME lines (full - paid of this month's lines) are what is still open: no difference of
        # two periods (a build rewrote a correct figure for it)
        if m and re.fullmatch(r"\w+", a) and re.fullmatch(r"\w+", b) \
                and _summed_over(lines, no, a) and _summed_over(lines, no, a) == _summed_over(lines, no, b):
            continue
        if m:
            out.append((no, "WARN", "waiting-difference", f"{m.group(1)} = {m.group(3).strip()[:40]} - "
                        f"{m.group(4).strip()[:40]}: the paid side counts what was paid in this period, also for "
                        "earlier periods, so this goes negative (-109.50 waiting the day after a payout). "
                        "Compute what is waiting from what is still open (the lines not paid out yet), not as the "
                        "difference of two totals"))
    return out


# ── document-on-create (an expired claim makes a 0-price quotation the moment it is submitted, left behind when the
# claim is rejected). create() makes another business document before anyone reviewed the record, and no reject /
# cancel path removes it ──
DOC_CREATE = re.compile(r"env\[['\"](sale\.order|account\.move|repair\.order|stock\.picking|purchase\.order)['\"]\]"
                        r"(?:\.\w+\([^)]*\))*\.create\(")


def check_document_on_create(lines, added, tree):
    text, out = "\n".join(lines), []
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        fns = {f.name: f for f in cls.body if isinstance(f, ast.FunctionDef)}
        if "create" not in fns:
            continue
        src = {n: ast.get_source_segment(text, f) or "" for n, f in fns.items()}

        def reach(n, depth=2):
            parts = [src.get(n, "")]
            for c in set(re.findall(r"\.(_?\w+)\(", src.get(n, ""))) if depth else ():
                if c in src and c != n:
                    parts += reach(c, depth - 1)
            return parts
        made = DOC_CREATE.search("\n".join(reach("create")))
        if not made or fns["create"].lineno not in added:
            continue
        # made only for records already in a confirmed / done state (purchase_stock purchase_order_line.py create:
        # `lines.filtered(lambda l: l.order_id.state == 'purchase')._create_or_update_picking()`, repair
        # sale_order.py `state in ('sale', 'done')`): a follow-up document of an approved one, nothing to reject
        if re.search(r"\bstate\s*(?:==|in)\s*[\[(]?\s*['\"](?:sale|purchase|done|posted|confirmed|approved|validated)['\"]",
                     src["create"]):
            continue
        stops = "\n".join(x for n in src if re.search(r"reject|refuse|cancel|decline", n) for x in reach(n))
        if re.search(r"action_cancel|_action_cancel|button_cancel|unlink\(|['\"]cancel['\"]", stops):
            continue
        out.append((fns["create"].lineno, "WARN", "document-on-create", f"create() makes a {made.group(1)} as soon as "
                    "the record is saved, before anyone reviewed it, and no reject / cancel path removes it: a "
                    "rejected record leaves it behind. Make it when the request says (on approval, by a button), or "
                    "cancel it with the record"))
    return out


# ── portal-as-odoobot (portal claims get OdooBot as Responsible and the service team never sees them). A logged-in customer's route switches to the superuser (base.user_root /
# SUPERUSER_ID) and creates there: every env.user default (responsible, activities, author) becomes OdooBot. Public
# webhooks (auth='public' / 'none', e.g. Twilio callbacks) have no user and are left out ──
ROOT_USER = re.compile(r"user\s*=\s*[^,)]*(user_root|SUPERUSER_ID)|with_user\([^)]*(user_root|SUPERUSER_ID)")


def check_portal_as_odoobot(lines, added, tree):
    text, out = "\n".join(lines), []
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        route = next((d for d in fn.decorator_list if isinstance(d, ast.Call) and ast.unparse(d.func).endswith("route")), None)
        if route is None or not re.search(r"auth\s*=\s*['\"]user['\"]", ast.unparse(route)):
            continue
        body = ast.get_source_segment(text, fn) or ""
        m = ROOT_USER.search(body)
        if not m or ".create(" not in body[m.end():]:
            continue
        # it creates only technical records (html_editor controllers main.py: an svg ir.attachment as the superuser
        # for the mimetype check): no Responsible, no activity, nobody's work to lose
        made = [ln for ln in body[body.rfind("\n", 0, m.start()) + 1:].split("\n") if ".create(" in ln]
        if made and all(re.search(r"\bir\.\w|[Aa]ttachment", ln) for ln in made):
            continue
        no = fn.lineno + body[:m.start()].count("\n")
        if no in added or fn.lineno in added:
            out.append((no, "WARN", "portal-as-odoobot", "this logged-in customer's page switches to OdooBot (the "
                        "superuser) and creates records there: every default taken from the current user (Responsible, "
                        "activities, the author of messages) becomes OdooBot, so the team does not see them as theirs. "
                        "Create with sudo() (keeps the customer as the user) and set the responsible from the settings "
                        "or the team"))
    return out


# ── meeting-twice (each callback gets 2 activities). A calendar.event linked to
# the record (res_model_id / res_id) already gets a Meeting activity there from calendar itself
# (addons/calendar/models/calendar_event.py:849-875 on 20); scheduling another one in the same step doubles it.
# Event and activity in opposite branches of an if are fine ──
EVENT = re.compile(r"calendar\.event['\"]\]\S*\.create\(")


def check_meeting_twice(lines, added, tree):
    text, out = "\n".join(lines), []
    srcs = {f.name: (f, ast.get_source_segment(text, f) or "") for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)}
    makes_act = re.compile(r"activity_schedule\(|mail\.activity['\"]\]\S*\.create\(")
    for name, (fn, body) in srcs.items():
        # the step and the helpers it calls (event in one helper, activity in another)
        whole = body + "".join(srcs[h][1] for h in set(re.findall(r"self\.(_\w+)\(", body)) if h in srcs and h != name)
        if not (EVENT.search(whole) and re.search(r"['\"]res_id['\"]", whole) and makes_act.search(whole)):
            continue
        # reuses the Meeting activity calendar made (looks it up first): fine
        if re.search(r"activity_ids\.filtered\([^)]*calendar_event_id|calendar_event_id\s*==", whole):
            continue
        apart = False                                    # if: event / else: activity (or the other way round)

        def deep(src):                                   # a branch and the helpers it calls
            return src + "".join(srcs[h][1] for h in set(re.findall(r"self\.(_\w+)\(", src)) if h in srcs and h != name)
        for node in (x for x in ast.walk(fn) if isinstance(x, ast.If)):
            yes = deep("\n".join(ast.get_source_segment(text, b) or "" for b in node.body))
            no = deep("\n".join(ast.get_source_segment(text, b) or "" for b in node.orelse))
            if (EVENT.search(yes) and makes_act.search(no)) or (EVENT.search(no) and makes_act.search(yes)):
                apart = True
            # the activity only when no meeting is linked ('if ... and not self.meeting_event_id:'): a build was told
            # five times although its branch said exactly that
            if makes_act.search(yes) and re.search(r"\bnot\s+[\w.]*event_id\b", ast.get_source_segment(text, node.test) or ""):
                apart = True
        if apart or not (set(range(fn.lineno, (fn.end_lineno or fn.lineno) + 1)) & set(added)):
            continue
        out.append((fn.lineno, "WARN", "meeting-twice", f"{name} creates a calendar.event linked to the record (res_id) "
                    "AND an activity (here or in a helper it calls): calendar already puts a Meeting activity on the "
                    "record for a linked event (calendar_event.py create), so the user gets two. Reuse that one "
                    "(lead.activity_ids filtered on calendar_event_id) or create the activity only when no meeting "
                    "was booked"))
        break                                            # once per file
    return out

# ── repair-warranty (a covered repair's parts get billed). repair.order
# has under_warranty (addons/repair/models/repair.py:62 on 20): a repair made for a warranty case that does not set it
# is invoiced like any other ──
REPAIR_CREATE = re.compile(r"env\[['\"]repair\.order['\"]\](?:\.\w+\([^)]*\))*\.create\(")


def check_repair_warranty(lines, added, tree):
    text = "\n".join(lines)
    if not re.search(r"(?i)warrant", text):
        return []
    out = []
    srcs = {f.name: ast.get_source_segment(text, f) or "" for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)}
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        body = ast.get_source_segment(text, fn) or ""
        m = REPAIR_CREATE.search(body)
        if not m or re.search(r"['\"]under_warranty['\"]", body):
            continue
        # the values may come from a helper: create(self._prepare_repair_values())
        line = body[m.end():body.find("\n", m.end())]
        if any(re.search(r"['\"]under_warranty['\"]", srcs.get(h, "")) for h in re.findall(r"self\.(_?\w+)\(", line)):
            continue
        no = fn.lineno + body[:m.start()].count("\n")
        if no in added or fn.lineno in added:
            out.append((no, "WARN", "repair-warranty", "this repair.order is made for a warranty case but does not set "
                        "under_warranty (repair.order field): its parts are invoiced like any repair. Pass "
                        "'under_warranty': <the claim is covered> when you create it"))
    return out


# ── return-source (the replaced machine comes back 'from Vendors', the serial then sits at the customer AND in
# stock, -1 at Vendors). A receipt made for a customer's return without location_id
# takes the receipt type's default source: the vendor location ──
PICK_CREATE = re.compile(r"env\[['\"]stock\.picking['\"]\](?:\.\w+\([^)]*\))*\.create\(")


def check_return_source(lines, added):
    text, out = "\n".join(lines), []
    for m in PICK_CREATE.finditer(text):
        seg, depth, i = text[m.end():], 1, 0
        while depth and i < len(seg):
            depth += {"(": 1, ")": -1}.get(seg[i], 0)
            i += 1
        arg = seg[:i]
        no = text.count("\n", 0, m.start()) + 1
        if no in added and re.search(r"in_type|incoming|receipt", arg, re.I) and re.search(r"['\"]partner_id['\"]", arg) \
                and not re.search(r"['\"]location_id['\"]", arg):
            out.append((no, "WARN", "return-source", "a receipt from a customer (a return) without location_id: it takes "
                        "the receipt type's default source, the vendors' location, so stock shows the item still at the "
                        "customer and -1 at Vendors. Set 'location_id' to the customer location "
                        "(partner.property_stock_customer)"))
    return out


# ── company-dependent: a field declared
# company_dependent=True holds one value per company; written in a loop over records of several companies without
# with_company(<record>.company_id), every record writes the value of env.company ──
def _class_models(tree):
    """{id(node): model} for every node inside a model class (its _name, else its first _inherit)."""
    out = {}
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        model = None
        for st in cls.body:
            if isinstance(st, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ("_name", "_inherit") for t in st.targets):
                v = st.value.elts[0] if isinstance(st.value, (ast.List, ast.Tuple)) and st.value.elts else st.value
                if isinstance(v, ast.Constant) and isinstance(v.value, str):
                    if st.targets[0].id == "_name" or model is None:
                        model = v.value
        if model:
            for n in ast.walk(cls):
                out[id(n)] = model
    return out


def _company_dependent_kw(code):
    """The field declaration passes company_dependent=True."""
    import textwrap
    try:
        tree = ast.parse(textwrap.dedent(code))
    except SyntaxError:
        return False
    return any(isinstance(n, ast.Call) and any(k.arg == "company_dependent" and isinstance(k.value, ast.Constant)
                                               and k.value.value is True for k in n.keywords) for n in ast.walk(tree))


def check_company_dependent_loop(ix, lines, added, tree):
    text, out, fired, rest, types, roots = "\n".join(lines), [], set(), [], None, {}
    models = _class_models(tree)
    plain = {id(n) for c in ast.walk(tree) if isinstance(c, ast.ClassDef) for n in ast.walk(c)}
    for loop in (n for n in ast.walk(tree) if isinstance(n, ast.For) and isinstance(n.target, ast.Name)):
        var = loop.target.id
        if id(loop) not in models and id(loop) in plain:
            continue        # a plain Python class (an XML builder's lang.text = ...) holds no records
        # `for visit in self: visit.company_id = ...` must not be flagged because SOME model has a
        # company_dependent company_id: a loop over self is checked on the class's own model only
        it = ast.get_source_segment(text, loop.iter) or ""
        # `for r in self.with_company(company):` (account_return _set_default_values): already per company; a loop
        # over self in a compute / inverse / onchange: the form's company is the one meant (account_report
        # _inverse_active writes active_selection for env.company, as the user edits it there)
        if "with_company(" in it or re.match(r"self\b", it) and _field_method(tree, loop, text):
            continue
        own_model = models.get(id(loop)) if re.match(r"self\b", it) else None
        # `products = ....with_company(cost.company_id)` then `for product in products:` (stock_landed_costs 18
        # stock_landed_cost.py): the loop's records already carry their company
        if isinstance(loop.iter, ast.Name) and any(
                isinstance(a, ast.Assign) and any(isinstance(t, ast.Name) and t.id == loop.iter.id for t in a.targets)
                and a.lineno < loop.lineno and "with_company(" in (ast.get_source_segment(text, a.value) or "")
                for a in ast.walk(tree)):
            continue
        fns = [f for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
               and f.lineno <= loop.lineno <= f.end_lineno]
        fn_here = min(fns, key=lambda f: f.end_lineno - f.lineno) if fns else None
        for node in ast.walk(loop):
            if not isinstance(node, (ast.Assign, ast.AugAssign)):
                continue
            tgt = node.targets[0] if isinstance(node, ast.Assign) else node.target
            if not isinstance(tgt, ast.Attribute):
                continue
            seg = ast.get_source_segment(text, tgt) or ""
            if not seg.startswith(var + ".") or "with_company(" in seg:
                continue
            # a method that works in the current company's frame: it reads the field's current (env.company) value
            # or names env.company / allowed_company_ids itself, so the new value is computed for env.company and
            # belongs there (stock_account product.py _update_standard_price: `(qty * product.standard_price +
            # value) / new_qty`, `avg_cost` read with allowed_company_ids=self.env.company.ids)
            if fn_here is not None and any(
                    isinstance(n, ast.Attribute) and (n.attr == tgt.attr and isinstance(n.ctx, ast.Load)
                                                      or n.attr == "company" and isinstance(n.value, ast.Attribute)
                                                      and n.value.attr == "env")
                    or isinstance(n, ast.keyword) and n.arg == "allowed_company_ids"
                    for n in ast.walk(fn_here)):
                continue
            # a statement over several lines counts when ANY of its lines is added
            if not any(n in added for n in range(node.lineno, (node.end_lineno or node.lineno) + 1)):
                rest.append((node.lineno, tgt.attr))
                continue
            # the receiver's model when Types proves it (`for line in self.line_ids: line.product_id.f = ...`)
            recv = own_model
            if id(loop) in models:
                fn = [f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and any(n is loop for n in ast.walk(f))]
                if fn:
                    types = types or Types(ix)
                    if id(fn[-1]) not in roots:
                        roots[id(fn[-1])] = types.roots(ast.get_source_segment(text, fn[-1]) or "", models[id(loop)])
                    recv = types.expr_model(seg[:-len(tgt.attr) - 1], roots[id(fn[-1])]) or own_model
            # a field of a test model (test_orm.company declares text, count, partner_id company_dependent) is none of
            # the user's records; the keyword is read from the declaration, not matched as text
            rows = [] if tgt.attr in fired else ix.q("""select m.code from members m join classes c on c.id = m.class_id
                       join active a using(root, module) where m.name = ? and m.code like '%company_dependent%'
                       and c.module not like 'test\\_%' escape '\\' and c.file not like '%/tests/%'""" + (" and c.model = ?" if recv else ""),
                       (tgt.attr, recv) if recv else (tgt.attr,))
            # (a row without source text keeps the SQL match)
            hit = any(_company_dependent_kw(r[0]) if isinstance(r[0], str) else True for r in rows)
            # receiver unknown: the loop variable's name points at a model whose field of that name is plain
            # (sale_project `so_line.project_id =` is sale.order.line's project_id, not product.template's company
            # dependent one; helpdesk `team.project_id`)
            if hit and not recv and tgt.attr not in fired:
                last = var.split("_")[-1]
                named = [r for r in ix.q("""select c.model, m.code from members m join classes c on c.id = m.class_id
                            join active a using(root, module) where m.name = ? and c.file not like '%/tests/%'""",
                                         (tgt.attr,)) if len(r) > 1 and isinstance(r[1], str) and "fields." in r[1]
                         and r[0].split(".")[-1] in (var, last, var.rstrip("s"))]
                if named and not any(_company_dependent_kw(r[1]) for r in named):
                    continue
            if tgt.attr in fired or hit:
                fired.add(tgt.attr)
                out.append((node.lineno, "WARN", "company-dependent", f"{tgt.attr} is company_dependent (one value per "
                            f"company), written here for each {var} without with_company: every record gets the value "
                            f"of env.company, not of {var}.company_id. Add .with_company({var}.company_id) to "
                            f"{seg[:-len(tgt.attr) - 1][:60]}"))
    # the same write elsewhere in the file, untouched by the diff, has the same flaw
    out += [(ln, "WARN", "company-dependent", f"the same write of {attr} (not in your diff) also has no with_company: "
             "fix it too") for ln, attr in rest if attr in fired]
    return out


# ── read after super (an override reads move_orig_ids AFTER super()._action_cancel(), which has already cleared
# them, so the activity is never logged) ──
def _parents_of(path):
    d = os.path.dirname(os.path.abspath(path))
    while d != os.path.dirname(d):
        yield d
        d = os.path.dirname(d)


def check_read_after_super(ix, path, lines, added, tree):
    """An override reads x.F after super().M() while another definition of M in the chain writes F."""
    from .verify_module import _class_models
    out, text = [], "\n".join(lines)
    for cls, model in _class_models(tree):
        for fn in (s for s in cls.body if isinstance(s, ast.FunctionDef) and model):
            calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                     and n.func.attr == fn.name and isinstance(n.func.value, ast.Call)
                     and getattr(n.func.value.func, "id", "") == "super"]
            # an override of a compute: refining the value super() computed is the point of it; an onchange / inverse
            # is the same field flow (timesheet_grid project_task.py _onchange_project_id, sale_timesheet
            # project_task.py _inverse_partner_id: they adjust what the parent just set or cleared on the form)
            if not calls or fn.name.startswith(("_compute_", "_onchange_", "_inverse_")) \
                    or any(ast.unparse(d).startswith("api.onchange") for d in fn.decorator_list):
                continue
            after = calls[0].end_lineno
            reads = {}
            parents = {c: p for p in ast.walk(fn) for c in ast.iter_child_nodes(p)}
            # `self.f = new or self.f` sets f: the old value as a fallback is no stale read
            sets = {id(n): t.attr for st in ast.walk(fn) if isinstance(st, ast.Assign)
                    for t in st.targets if isinstance(t, ast.Attribute) for n in ast.walk(st.value)}
            # ... also the records any super() returned (purchase_stock stock.py _create_return: `picking =
            # super()._create_return()`): the override only ever sees them as super() left them
            born = _created_names(fn, fn.name)
            # a read tested together with the keys of vals (repair stock_move.py write: `not move.sale_line_id and
            # "sale_line_id" not in vals`, `move.sale_line_id and any(f in vals for f in (...))`): the override
            # reasons on the state after the write on purpose
            params = {a.arg for a in fn.args.args[1:]}
            vals_keys = {id(x) for t in ast.walk(fn) if isinstance(t, ast.If) and any(
                isinstance(c, ast.Compare) and isinstance(c.ops[0], (ast.In, ast.NotIn))
                and getattr(c.comparators[0], "id", "") in params for c in ast.walk(t.test))
                for x in ast.walk(t.test) if isinstance(x, ast.Attribute)}
            for n in ast.walk(fn):
                # x.F, or 'F' handed to a helper that reads it by name
                name = n.attr if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load) else \
                    n.value if isinstance(n, ast.Constant) and isinstance(n.value, str) else ""
                if sets.get(id(n)) == name or id(n) in vals_keys:
                    continue
                # read on the records super().create() just made: they had no value before the call
                if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in born:
                    continue
                # a key of the values dict ('f' in vals, vals.get('f'), vals['f']) or the field of a domain leaf
                # (('f', 'in', self.ids)), not the record's field
                par = parents.get(n)
                # ... or the key of a values dict being built ({'company_id': company.id}: a value written, not read)
                if isinstance(n, ast.Constant) and (
                        isinstance(par, ast.Dict) and n in par.keys
                        or isinstance(par, ast.Compare) and par.left is n and isinstance(par.ops[0], (ast.In, ast.NotIn))
                        or isinstance(par, ast.Subscript) or isinstance(par, ast.Tuple) and len(par.elts) == 3
                        and par.elts[0] is n or isinstance(par, ast.Call) and getattr(par.func, "attr", "") == "get"):
                    continue
                if name and n.lineno > after and n.lineno in added and re.fullmatch(r"[a-z_][a-z0-9_]*_ids?", name):
                    reads.setdefault(name, n.lineno)
            # the value kept BEFORE super() (`orders = self.order_id`, then `orders | self.order_id` after): the
            # override wants the new value too, on purpose
            before = {n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load)
                      and n.lineno < calls[0].lineno}
            reads = {f: ln for f, ln in reads.items() if f not in before}
            if not reads:
                continue
            hits = member_hits(ix, model, fn.name)[0]
            # ... also one named otherwise (sale's _get_invoiced is the compute= of invoice_ids)
            if any(re.search(rf"""\bcompute\s*=\s*['"]{fn.name}['"]""", "\n".join(_file_lines(h.get("file", ""))))
                   for h in hits if h["kind"] == "method"):
                continue
            own_mod = next((os.path.basename(d) for d in _parents_of(path) if os.path.isfile(os.path.join(d, "__manifest__.py"))), "")
            for h in hits:
                if h["kind"] != "method" or os.path.abspath(h.get("file", "")) == os.path.abspath(path):
                    continue
                # a module built on this one overrides above it: its super() never comes back down here after
                # this read (dep-triage: 7 core rows)
                if own_mod and own_mod in _all_deps(ix, h["module"]):
                    continue
                try:
                    src = open(h["file"], encoding="utf-8", errors="ignore").read().split("\n")
                except OSError:
                    continue
                start, end = h.get("start") or h.get("line") or 1, h.get("end") or h.get("line") or 1
                for k in range(start - 1, min(end, len(src))):
                    for f, ln in list(reads.items()):
                        # ... in code, not in a comment or a string (SQL, a docstring)
                        m = re.search(rf"""['"]{f}['"]\s*:\s*\[\s*(\(\s*5|Command\.(clear|set|unlink))|([\w.]+)\.{f}\s*=[^=]""", src[k])
                        # an assignment on another record (moves.line_ids.partner_id =, mapping.x =) changes nothing
                        # on self: only self or a loop variable over self counts
                        recv = m.group(3) if m else None
                        # (the records super() returned, `res = super().create(vals)`, are the ones being handled)
                        if m and recv and recv != "self" and not re.search(
                                rf"\bfor {re.escape(recv)} in self\b|^\s*{re.escape(recv)}\s*=\s*super\(",
                                "\n".join(src[start - 1:end]), re.M):
                            continue
                        if m and _changes_at(h["file"], src, f, k + 1) \
                                and not _writes_other_model(ix, h, src, f, k + 1, model) \
                                and _clears(src[start - 1:end], f):
                            out.append((ln, "WARN", "read-after-super", f"{f} is read here after super().{fn.name}(), "
                                        f"but {h['module']}'s {fn.name} changes it ({_rp(h['file'])}:{k + 1}: "
                                        f"{src[k].strip()[:70]}): you get the value AFTER that change. Read it into a "
                                        f"variable before calling super()"))
                            del reads[f]
    return out


def _clears(body, f):
    """The method empties field f somewhere (`x.f = False`, `'f': []`, Command.clear / unlink / delete, (5, ...)).
    A method that only ever SETS f builds it (account_move_reversal.py reverse_moves `self.new_move_ids = moves`,
    website_event _update_website_menus `event.menu_id = root_menu`): an override after super() reads that result on
    purpose (dep-triage: 66 core rows); what it must not miss is a value the parent wiped."""
    text = "\n".join(body)
    empty = r"(?:False|None|\[\s*\]|\[\s*(?:\(\s*[235]\b|Command\.(?:clear|unlink|delete))|\w+\.env\[['\"][\w.]+['\"]\]\s*$)"
    return bool(re.search(rf"\.{f}\s*=(?!=)\s*(?:[\w.]+\s*=\s*)*{empty}", text, re.M)
                or re.search(rf"\.{f}\s*-=", text)
                or re.search(rf"['\"]{f}['\"]\s*:\s*{empty}", text, re.M))


def _created_names(fn, meth="create"):
    """Names that hold only records super().meth() returned (also through sudo() / filtered() / a loop over them)."""
    keep = ("sudo", "with_context", "with_company", "with_user", "filtered", "filtered_domain", "sorted")

    def root(v):
        while isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute) and v.func.attr in keep:
            v = v.func.value
        return v
    born = set()
    for _ in range(3):
        for n in ast.walk(fn):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                v = root(n.value)
                if _is_super(v, meth) or isinstance(v, ast.Name) and v.id in born:
                    born.add(n.targets[0].id)
            if isinstance(n, (ast.For, ast.comprehension)) and isinstance(n.target, ast.Name):
                v = root(n.iter)
                if isinstance(v, ast.Name) and v.id in born:
                    born.add(n.target.id)
    # every binding of those names must be one of these (no rebinding to other records)
    for n in ast.walk(fn):
        if isinstance(n, ast.Assign) and any(isinstance(x, ast.Name) and x.id in born for x in n.targets):
            v = root(n.value)
            if not (_is_super(v, meth) or isinstance(v, ast.Name) and v.id in born):
                return set()
    return born


_CHANGE_TREES = {}


def _changes_at(f, src, field, line):
    """The cited line really changes field: `x.field = ...` (chained / tuple / augmented targets), a values dict key
    on that line, or a write() spanning it; not a comment or text inside a string. True when the file does not parse."""
    if f not in _CHANGE_TREES:
        try:
            _CHANGE_TREES[f] = ast.parse("\n".join(src))
        except SyntaxError:
            _CHANGE_TREES[f] = None
    t = _CHANGE_TREES[f]
    if t is None:
        return True
    for n in ast.walk(t):
        if not getattr(n, "lineno", None) or not n.lineno <= line <= getattr(n, "end_lineno", n.lineno):
            continue
        if isinstance(n, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            if any(isinstance(x, ast.Attribute) and x.attr == field for tg in (n.targets if isinstance(n, ast.Assign)
                                                                                else [n.target]) for x in ast.walk(tg)):
                return True
        if isinstance(n, ast.Dict) and any(isinstance(k, ast.Constant) and k.value == field and k.lineno == line
                                           for k in n.keys) and not _returned_literal(t, n):
            return True
        if isinstance(n, ast.Call) and getattr(n.func, "attr", "") in ("write", "update", "setdefault", "__setitem__"):
            return True
    return False


def _returned_literal(tree, node):
    """node is (inside) the literal a `return` hands back: values for the caller, nothing written here (account
    account_tax.py _prepare_tax_line_repartition_grouping_key `return {..., 'tax_ids': [Command.set(...)]}`)."""
    parents = _CHANGE_TREES.setdefault(("parents", id(tree)), {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)})
    cur = parents.get(node)
    while isinstance(cur, (ast.Dict, ast.List, ast.Tuple)):
        cur = parents.get(cur)
    return isinstance(cur, ast.Return)


# ── single-model method (a helper's dict of documents holds records of several models and the loop calls a method
# only one of them has: AttributeError on the others) ──
def _single_model_def(ix, meth):
    """(model, file, line) when meth is a method of exactly one model that no other model inherits, else None."""
    cache = ix.__dict__.setdefault("_single_model_def", {})
    if meth not in cache:
        rows = ix.q("""select c.model, c.file, m.line from members m join classes c on c.id = m.class_id
                       join active a using(root, module) where m.name = ? and m.kind = 'method'""", (meth,))
        models = {r[0] for r in rows}
        cache[meth] = None
        if len(models) == 1 and None not in models and "base" not in models:
            model = rows[0][0]
            framework = ix.q("select 1 from pydefs where module = ? and qual = ? limit 1", (FRAMEWORK, f"{ROOT_CLASS}.{meth}"))
            heirs = ix.q("""select 1 from classes c join active a using(root, module)
                            where c.model != ? and c.parents like ? limit 1""", (model, f'%"{model}"%'))
            if not framework and not heirs:
                cache[meth] = rows[0]
    return cache[meth]


def _method_def(ix, meth):
    """(FunctionDef, its file text, its model) of a method defined on one model only, else (None, "", None)."""
    row = _single_model_def(ix, meth)
    try:
        text = open(row[1], encoding="utf-8", errors="ignore").read()
        fn = next(d for d in ast.walk(ast.parse(text)) if isinstance(d, ast.FunctionDef) and d.name == meth
                  and d.lineno == row[2])
        return fn, text, row[0]
    except (TypeError, OSError, SyntaxError, StopIteration):
        return None, "", None


def _returns_model(types, helper, text, model):
    """The one model every `return` of helper gives: typed by Types, or `param.field...` where only one comodel
    is reached by that field name over all models. None when unknown or mixed."""
    found = set()
    roots = types.roots(ast.get_source_segment(text, helper) or "", model) if model else {}
    for ret in (n for n in ast.walk(helper) if isinstance(n, ast.Return) and n.value is not None):
        expr = ast.get_source_segment(text, ret.value) or ""
        got = types.expr_model(expr, roots) if roots else None
        mm = not got and re.match(r"\s*(\w+)\.(\w+)((?:\.(?:filtered|sorted|sudo|with_context|with_company)\(.*)?)\s*$",
                                  expr, re.S)
        if mm:
            owners = {r[0] for r in types.ix.q("""select distinct c.model from members m join classes c on c.id = m.class_id
                                                  join active a using(root, module) where m.name = ? and m.kind != 'method'""",
                                               (mm.group(2),))}
            co = {types.comodel(o, mm.group(2)) for o in owners}
            got = co.pop() if len(co) == 1 else None
        found.add(got)
    return found.pop() if len(found) == 1 else None


# lxml element methods the stdlib Element lacks (keyed_xml_differ.py: node.addnext, node.getparent)
_LXML = {"addnext", "addprevious", "getparent", "getnext", "getprevious", "xpath", "iterancestors", "iterchildren",
         "iterdescendants", "itersiblings", "getroottree"}


def _self_rooted(fn, node, seen=()):
    """node is self..., or a name this function sets from self... (`to_send = self.filtered_domain(d)`)."""
    if isinstance(node, ast.Name) and node.id != "self":
        values = [n.value for n in ast.walk(fn) if isinstance(n, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == node.id for t in n.targets)]
        return node.id not in seen and bool(values) and all(_self_rooted(fn, v, (*seen, node.id)) for v in values)
    while isinstance(node, (ast.Attribute, ast.Call, ast.Subscript)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return isinstance(node, ast.Name) and node.id == "self"


def check_single_model_method(ix, lines, added, tree):
    """x._m(...) added in a loop over a dict (.items/.keys/.values) or over a helper's result, _m defined on one model
    only, x not resolved to that model by Types and no _name / isinstance / hasattr guard in the function."""
    from .verify_module import _class_models
    out, types, text = [], Types(ix), "\n".join(lines)
    for cls, model in _class_models(tree):
        for fn in (s for s in cls.body if isinstance(s, ast.FunctionDef)):
            body = ast.get_source_segment(text, fn) or ""
            if re.search(r"\._name\s*(?:[!=]=|(?:not\s+)?in\b)|\bisinstance\(|\bhasattr\(", body):
                continue
            roots = types.roots(body, model) if model else {}
            for loop in (n for n in ast.walk(fn) if isinstance(n, ast.For) and isinstance(n.iter, ast.Call)
                         and isinstance(n.iter.func, ast.Attribute)):
                attr = loop.iter.func.attr
                if not (attr in ("items", "keys", "values") or (attr.startswith("_") and attr not in SAME_MODEL)):
                    continue
                key = loop.target.elts[0] if isinstance(loop.target, ast.Tuple) and loop.target.elts else loop.target
                if attr in ("items", "keys", "values") and not _from_helper(fn, loop.iter.func.value):
                    continue        # a dict this method builds itself (grouped('location_id'), defaultdict): one model
                names = {n.id for n in ast.walk(loop.target) if isinstance(n, ast.Name)}
                for call in (n for st in loop.body for n in ast.walk(st) if isinstance(n, ast.Call)):
                    f = call.func
                    if not (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in names
                            and call.lineno in added):
                        continue
                    if any(hasattr(t, f.attr) for t in (dict, list, str, set, ElementTree.Element)) or f.attr in _LXML:
                        continue    # rule_item.get('depends'), node.set(...): a dict / list / str / xml node, not a record
                    hit = _single_model_def(ix, f.attr)
                    x = f.value.id
                    # a record of the class's own model from a helper on self (`for sms_api, sms in
                    # to_send._split_by_api()` in sms.sms), or a grouping key named after the model (`for calendar,
                    # tasks in by_calendar.items()` for resource.calendar, `sol` for sale.order.line)
                    # The key may be a tuple (`for (product, location, lot, ...), qty in reserved.items()` in stock's
                    # stock_quant.py) and the name a short form of the model's last word (`emp` for hr.employee in
                    # hr_attendance.py)
                    parts = hit[0].split(".") if hit else []
                    keys = {key.id} if isinstance(key, ast.Name) else set()
                    src_name = loop.iter.func.value
                    made = [n.value for n in ast.walk(fn) if isinstance(n, ast.Assign) and isinstance(src_name, ast.Name)
                            and any(getattr(t, "id", None) == src_name.id for t in n.targets)]
                    # a tuple key only when this method builds the dict from its own _read_group (a helper's
                    # dict of (doc, user) keys may hold anything)
                    if isinstance(key, ast.Tuple) and made and all(
                            isinstance(v, (ast.Dict, ast.DictComp)) or getattr(getattr(v, "func", None), "attr", "") == "_read_group"
                            for v in made):
                        keys = {n.id for n in ast.walk(key) if isinstance(n, ast.Name)}
                    if hit and (hit[0] == model and _self_rooted(fn, loop.iter.func.value)
                                or attr in ("items", "keys") and x in keys
                                and (x in (parts[-1], "_".join(parts), "".join(p[0] for p in parts) if len(parts) > 1 else "")
                                     or len(x) >= 3 and parts[-1].startswith(x))):
                        continue
                    # a helper of this file that searches that one model: its result holds only those records
                    # (`for connection in product._xero_connections_for_push()` over env['xero.connection'].search)
                    hname = loop.iter.func.value.func.attr if attr in ("items", "keys") and isinstance(
                        loop.iter.func.value, ast.Call) and isinstance(loop.iter.func.value.func, ast.Attribute) else attr
                    if attr in ("items", "keys") and isinstance(loop.iter.func.value, ast.Name):
                        made_by = [n.value for n in ast.walk(fn) if isinstance(n, ast.Assign) and any(
                            getattr(t, "id", "") == loop.iter.func.value.id for t in n.targets)]
                        hname = made_by[0].func.attr if len(made_by) == 1 and isinstance(made_by[0], ast.Call) \
                            and isinstance(made_by[0].func, ast.Attribute) else attr
                    helper = next((d for d in ast.walk(tree) if isinstance(d, ast.FunctionDef) and d.name == hname), None)
                    htext, hmodel = text, model
                    if helper is None and hit:
                        # ... or a method of one model in another file (`for dataset in token._allowed_datasets()` in a
                        # controller, the method on the token model)
                        helper, htext, hmodel = _method_def(ix, hname)
                    made = set(re.findall(r"""env\[\s*['"]([\w.]+)['"]\s*\]""", ast.get_source_segment(htext, helper) or "")) \
                        if helper else set()
                    # (for a dict that helper builds, only its values: l10n_be 274_XX `mappings.grouped('code')`)
                    is_key = attr == "keys" or attr == "items" and getattr(key, "id", None) == x
                    if hit and made == {hit[0]} and not (hname != attr and is_key):
                        continue
                    # ... or that returns one relational field (`connection.field_map_ids.filtered(...)`)
                    if hit and helper and not (hname != attr and is_key) \
                            and _returns_model(types, helper, htext, hmodel) == hit[0]:
                        continue
                    # ... or the key of a dict that helper fills as `res[rec.user_id] |= rec` (auth_totp_mail
                    # _classify_by_user), or a groupby field of `self._read_group(..., groupby=['taxes_id'])`
                    if hit and x == getattr(key, "id", None) and (
                            is_key and helper and _dict_key_model(types, helper, htext, hmodel) == hit[0]
                            or attr == "_read_group" and _group_key_model(types, loop, x, model, roots) == hit[0]):
                        continue
                    if hit and roots.get(x) != hit[0]:
                        out.append((call.lineno, "WARN", "single-model-method", f"{x} can be a record of any model "
                                    f"here; {f.attr} exists only on {hit[0]} ({_rp(hit[1])}:{hit[2]}): a "
                                    f"record of another model in it raises AttributeError. Check {x}._name first"))
    return out


# ── equality special case (`not x.F` widened with `or x.F == y.F`, so only the exact reported value passes; the same value merged with anything else still takes the old path) ──
def check_equality_special_case(lines, added, tree):
    """An added condition `not E or E == O` (O not a constant): the guard lets through one exact value of E."""
    out, text = [], "\n".join(lines)
    # a whole file (a new file, or --scope module on committed code) widens no existing guard: `not logo or logo ==
    # default_logo` written in one go is the intended test. The rule is for a diff that adds `or x == v`
    if len(added) >= len(lines) - 1:
        return out
    for node in ast.walk(tree):
        if not (isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or)):
            continue
        negated = {ast.get_source_segment(text, v.operand) for v in node.values
                   if isinstance(v, ast.UnaryOp) and isinstance(v.op, ast.Not)}
        for v in node.values:
            if not (isinstance(v, ast.Compare) and len(v.ops) == 1 and isinstance(v.ops[0], ast.Eq)
                    and v.lineno in added and not isinstance(v.comparators[0], ast.Constant)):
                continue
            left, right = ast.get_source_segment(text, v.left), ast.get_source_segment(text, v.comparators[0])
            # `not s.product_id or s.product_id == product`: a line for every product or for this one (39 times in
            # core: company_id, product_id), not one value of the same field let through
            last = lambda e: e.rsplit(".", 1)[-1]  # noqa: E731
            if last(left).endswith("_id") and last(right) != last(left) and left in negated:
                continue
            if left in negated or right in negated:
                out.append((v.lineno, "WARN", "equality-special-case", f"the guard now also passes when {left} == "
                            f"{right} exactly: any other value (that one plus anything else, or after a change) still "
                            "takes the old path. Find what the guard should really test instead of matching one value"))
    return out


# ── Odoo-way checks (a fix made at the reported path's narrowest spot, where Odoo routes each fix through the
# extension point sibling modules already override, and keeps stable API) ──
_LINES = {}


def _file_lines(f):
    if f not in _LINES:
        try:
            _LINES[f] = open(f, encoding="utf-8", errors="ignore").read().split("\n")
        except OSError:
            _LINES[f] = []
    return _LINES[f]


def _hit_text(h):
    start, end = h.get("start") or h.get("line") or 1, h.get("end") or h.get("line") or 1
    return start, "\n".join(_file_lines(h.get("file", ""))[start - 1:end])


def _all_deps(ix, mod, seen=None):
    seen = set() if seen is None else seen
    for d in ix.depends.get(mod, []):
        if d not in seen:
            seen.add(d)
            _all_deps(ix, d, seen)
    return seen


def _load_key(ix, mod, memo=None):
    """Odoo's normal load order: (depth, name), depth = the longest depends path down to base (18 graph.py
    __iter__, 19+ module_graph.py)."""
    memo = {} if memo is None else memo
    if mod not in memo:
        memo[mod] = 0                                     # a cycle guard
        memo[mod] = max((_load_key(ix, d, memo)[0] + 1 for d in ix.depends.get(mod, [])), default=0)
    return memo[mod], mod


def _is_super(n, name):
    return isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == name \
        and isinstance(n.func.value, ast.Call) and getattr(n.func.value.func, "id", "") == "super"


def _neg(c):
    return c[4:] if c.startswith("not ") else f"not ({c})"


def _always_super(stmts, name, rest=False):
    """Every path through stmts (then a tail that calls super() when rest) calls super().name() or raises. pos_hr
    hr_employee.py 20 write: `if 'active' in vals: ... if c: return super().write(vals) ...` falls through to a
    top-level `return super().write(vals)`, so no path skips it."""
    for i, st in enumerate(stmts):
        if isinstance(st, ast.Raise):
            return True
        if isinstance(st, ast.If):
            tail = _always_super(stmts[i + 1:], name, rest)
            return _always_super(st.body, name, tail) and _always_super(st.orelse, name, tail)
        if any(_is_super(n, name) for n in ast.walk(st)):
            return True
        if isinstance(st, ast.Return):
            return False
    return rest


def _super_only_when(stmts, name, text):
    """The condition under which this block calls super().name(); None when every path calls it, or none does."""
    if _always_super(stmts, name):
        return None
    has = lambda nodes: any(_is_super(n, name) for st in nodes for n in ast.walk(st))
    exits = lambda b: bool(b) and isinstance(b[-1], (ast.Return, ast.Raise))
    early, partial = [], []
    guard = lambda c: " and ".join([_neg(e) for e in early] + ([c] if c else [])) or None
    split = _split_supers(stmts, name)
    for st in stmts:
        test = ast.get_source_segment(text, st.test) if isinstance(st, ast.If) else ""
        # `if not (msg := super().m()):` (l10n_mx_edi_pos, website_sale_renting): the test itself calls it, on every
        # path that gets here; `if opm: super(C, opm).m()` + `if rest: super(C, rest).m()` with rest = self - opm
        # (pos_online_payment write): every record reaches it
        if isinstance(st, ast.If) and any(_is_super(n, name) for n in ast.walk(st.test)) or st in split:
            return guard(None)
        if not has([st]):
            # `if c: raise UserError(...)` stops the whole call, Odoo's and every override's: not a skipped super
            # (stock res_config_settings.py 20 set_values)
            if isinstance(st, ast.If) and exits(st.body) and not isinstance(st.body[-1], ast.Raise) and not st.orelse:
                early.append(test)
            continue
        if not isinstance(st, ast.If):
            return guard(None)
        b, o = has(st.body), has(st.orelse)
        if b and o:
            return guard(None)
        if b and exits(st.body) and not st.orelse:
            partial.append(test)                  # `if c: return super()...`: the fall-through may call it too
            continue
        # an earlier `if c: return super()...` still calls it (payment_authorize's _send_refund_request: other
        # providers return super() first, a later branch on the gateway's answer calls it again)
        last = test if b else _neg(test)
        return guard(" or ".join(f"({c})" for c in partial + [last]) if partial else last)
    return guard(partial[0]) if partial else None


def _compare_literals(cmp, consts=None):
    """(key, {literals}) of `x.f == 'a'` / `x.f in ('a', 'b')` (also != / not in); a Name comparator resolves through
    consts (a literal tuple / set / list of the file). The key is the compared name (f of x.f, so tx.f and self.f
    match). None for anything else."""
    if not (isinstance(cmp, ast.Compare) and len(cmp.ops) == 1
            and isinstance(cmp.ops[0], (ast.Eq, ast.NotEq, ast.In, ast.NotIn))):
        return None
    right = cmp.comparators[0]
    if isinstance(right, ast.Name) and consts and right.id in consts:
        right = consts[right.id]
    elts = [right] if isinstance(cmp.ops[0], (ast.Eq, ast.NotEq)) else \
        getattr(right, "elts", None) if isinstance(right, (ast.Tuple, ast.List, ast.Set)) else None
    if not elts or not all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in elts):
        return None
    left = cmp.left
    key = left.attr if isinstance(left, ast.Attribute) else left.id if isinstance(left, ast.Name) else ast.unparse(left)
    return key, frozenset(e.value for e in elts)


def _format_dispatch(cond, fn, df=None):
    """The other override's condition calls self._check_X / _is_X / _detect_X(arg) and this override (in its first
    statements) calls a different such method on the same argument name. The condition may test a local the other
    override set from that call (camt: `root = self._check_camt(raw_file)`, then `if root is not None`; extract:
    `all_ocr, any_ocr = self._check_attachments_ocrizable(attachments)`), and this override may check each item
    of the argument (csv: `for att in attachments: self._check_file_format(att.name)`)."""
    pat = r"self\.(_(?:check|is|detect|get)_\w*?(?:file|format|type|\w{2,6}))\(([\w.]+)\)"
    if df is not None:
        used = set(re.findall(r"\b\w+\b", cond))
        cond += "\n" + "\n".join(ast.unparse(n.value) for n in ast.walk(df) if isinstance(n, ast.Assign) and any(
            isinstance(x, ast.Name) and x.id in used for t in n.targets for x in ast.walk(t)))
    theirs = re.findall(pat, cond)
    if not theirs:
        return False
    # an argument the other override derived from its parameter (l10n_be_coda: record_data = raw_file.decode(...))
    alias, params = {}, {a.arg for a in df.args.args} if df is not None else set()
    for n in ast.walk(df) if df is not None else ():
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                and n.targets[0].id not in params:
            v = n.value
            while isinstance(v, (ast.Attribute, ast.Call, ast.Subscript)):
                v = v.func if isinstance(v, ast.Call) else v.value
            if isinstance(v, ast.Name) and v.id != "self":
                alias[n.targets[0].id] = v.id
    theirs = [(t, alias.get(a, a)) for t, a in theirs]
    head = fn.body[:3]
    loops = {g.target.id: g.iter.id for n in head for g in ast.walk(n) if isinstance(g, (ast.For, ast.comprehension))
             and isinstance(g.target, ast.Name) and isinstance(g.iter, ast.Name)}
    root = lambda a: loops.get(a.split(".")[0], a.split(".")[0])  # noqa: E731
    mine = re.findall(pat, "\n".join(ast.unparse(s) for s in head))
    return any(root(a) == root(b) and m != t for t, a in theirs for m, b in mine)


def _str_consts(tree):
    """Module-level NAME = 'literal' (or a tuple / list / set of literals) of a parsed file."""
    return {t.id: n.value for n in getattr(tree, "body", []) if isinstance(n, ast.Assign) for t in n.targets
            if isinstance(t, ast.Name) and (isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)
                                            or isinstance(n.value, (ast.Tuple, ast.List, ast.Set)))}


def _disjoint_literals(cond, fn, theirs_consts=None, our_consts=None):
    """The other override's super() condition and this override compare the same name only with different literals.
    A module constant resolves in its own file (pos_platform_order_grabfood / _gofood: `self.provider_code !=
    PROVIDER_CODE`, 'grabfood' in one file and 'gofood' in the other)."""
    try:
        theirs = [c for c in (_compare_literals(n, theirs_consts) for n in ast.walk(ast.parse(cond, mode="eval"))) if c]
    except SyntaxError:
        return False
    ours = {}
    for c in filter(None, (_compare_literals(n, our_consts) for n in ast.walk(fn))):
        ours.setdefault(c[0], set()).update(c[1])
    return any(k in ours and not vals & ours[k] for k, vals in theirs)


def check_conditional_super(ix, path, lines, added, tree, moddir):
    """The diff overrides X.M; another module, unrelated in the module graph, overrides X.M with a conditional super."""
    from .verify_module import _class_models
    from .core_scope import community, in_core
    import textwrap
    out, own = [], os.path.basename(moddir)
    deps = _all_deps(ix, own)
    # only modules the project's database has installed: a migration folder on the addons path that the project never
    # installs was named as the override that skips super
    from .verify_traps3 import _installed
    live = _installed(ix.db) if getattr(ix, "db", None) else set()
    for cls, model in _class_models(tree):
        for fn in (s for s in cls.body if isinstance(s, ast.FunctionDef) and model):
            if not any(fn.lineno <= ln <= fn.end_lineno for ln in added):
                continue
            # the defining implementation (no super() in it) is not skipped by an override above it
            if not any(_is_super(n, fn.name) for n in ast.walk(fn)):
                continue
            for h in member_hits(ix, model, fn.name)[0]:
                other = h["module"]
                if h["kind"] != "method" or other == own or other in deps or own in _all_deps(ix, other) \
                        or (live and other not in live):
                    continue
                # this module loads after the other one in Odoo's normal order (depth, name): its override sits above
                # and runs first; only an install session of the other module in between flips that (cs-triage: 140
                # of 276 core leftovers had that order)
                if _load_key(ix, own) > _load_key(ix, other):
                    continue
                # no database to ask: a custom module outside Odoo's source and outside this module's folder (another
                # project, a migration folder) does not ship with it
                f = os.path.realpath(h.get("file") or "")
                # Odoo's own community module and an enterprise override (website_sale_collect 18 vs
                # website_sale_stock_renting): community ships and is tested without it, the enterprise side owns that order
                if f and community(ix.src, path) and not community(ix.src, f) and in_core(path):
                    continue
                if not live and f and not f.startswith(os.path.realpath(ix.src) + os.sep) \
                        and not f.startswith(os.path.dirname(os.path.realpath(moddir)) + os.sep):
                    continue
                start, body = _hit_text(h)
                try:
                    df = next(n for n in ast.parse(textwrap.dedent(body)).body if isinstance(n, ast.FunctionDef))
                except (SyntaxError, StopIteration):
                    continue
                cond = _super_only_when(df.body, fn.name, textwrap.dedent(body))
                # two localizations of different countries (l10n_ar / l10n_in), or both overrides dispatch on the same
                # value with different literals (proxy_type 'pdp' / 'nemhandel', qr_method 'emv_qr' / 'sct_qr'): the
                # other one skips super() only for a case this override never handles
                if cond and (own.startswith("l10n_") and other.startswith("l10n_")
                             and own.split("_")[1] != other.split("_")[1]
                             or _disjoint_literals(cond, fn, _str_consts(_parse_file(h.get("file"))), _str_consts(tree))):
                    continue
                # a format dispatch: the other skips super() on its own format check of an argument
                # (self._check_ofx(attachment)) and this one dispatches on a different check of the same argument
                # (self._check_camt(attachment)): a file is never both formats, the order changes nothing
                if cond and (_format_dispatch(cond, fn, df) or _kind_dispatch(cond, df, fn) or _loops_only_on(cond, fn)
                             or _absorbing(df, fn)):
                    continue
                # demo data: a localisation replacing the generic demo set (l10n_in demo/account_demo.py
                # _get_demo_data) changes no production behaviour; a skip only for a keyword the other override added
                # itself (website_sale payment_token.py is_express_checkout, res_partner.py order_sudo): only its own
                # calls pass it; a skip the condition proves is a no-op write (web_studio studio_mixin.py: vals is one
                # non-stored display_name)
                if cond and ("/demo/" in path or "/demo/" in (h.get("file") or "")
                             or _own_kwarg(cond, df, fn, model_hits=member_hits(ix, model, fn.name)[0])
                             or re.search(r"\blen\(vals\)\s*==\s*1\b", cond) and re.search(r"\bnot [\w.\[\]]+\.store\b", cond)):
                    continue
                # the same override copied into a sibling module (no module constant in it): either order gives the same
                if cond and ast.dump(df.args) == ast.dump(fn.args) and [ast.dump(x) for x in _plain_body(df)] == \
                        [ast.dump(x) for x in _plain_body(fn)] and not re.search(r"\b[A-Z][A-Z_]{2,}\b", ast.unparse(df)):
                    continue
                # in the other module's own case (super() skipped) this override would only pass the call through
                if cond and _passes_through_there(df, fn, cond, h.get("file"), path, ix):
                    continue
                flat = cond and _inline_helpers(ix, _inline_locals(cond, df))
                if cond and not _own_case(ix, other, own, deps, flat) and not _own_context(ix, other, flat) \
                        and not _empty_like_base(ix, model, fn.name, cond) \
                        and not (_super_only_when(fn.body, fn.name, "\n".join(lines)) is None
                                 and _family_field(ix, other, own, deps, flat)):
                    ln = start - 1 + next(n.lineno for n in ast.walk(df) if _is_super(n, fn.name))
                    out.append((fn.lineno, "WARN", "conditional-super", f"{other} overrides {fn.name} and calls super() "
                                f"only when {cond[:80]} ({_rp(h['file'])}:{ln}): your override runs only when "
                                "your module loads after it, which the module graph does not guarantee (install order, "
                                "update mode). Put the change in a method every override reaches (a new hook called "
                                f"from {fn.name}'s base), or say why the condition always holds here"))
                    break
    return out


def _own_kwarg(cond, df, fn, model_hits=()):
    """cond (when super() IS called) is `not k` or `not k or ...`: the skip needs k, a parameter with a default that df
    declares, this override does not name, and no definition without super() (the base) declares: a keyword the
    other override introduced, passed only by its own callers."""
    try:
        c = ast.parse(cond, mode="eval").body
    except SyntaxError:
        return False
    terms = c.values if isinstance(c, ast.BoolOp) and isinstance(c.op, ast.Or) else [c]
    parts = [t.operand for t in terms if isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not)]
    a = df.args
    opt = {x.arg for x in a.args[len(a.args) - len(a.defaults):]} | {x.arg for x, d in zip(a.kwonlyargs, a.kw_defaults)
                                                                     if d is not None}
    mine = {x.arg for x in fn.args.args + fn.args.kwonlyargs + fn.args.posonlyargs}
    need = {p.id for p in parts if isinstance(p, ast.Name)} & opt - mine
    if not need:
        return False
    import textwrap
    for h in model_hits:
        if h.get("kind") != "method":
            continue
        try:
            d = next(n for n in ast.parse(textwrap.dedent(_hit_text(h)[1])).body if isinstance(n, ast.FunctionDef))
        except (SyntaxError, StopIteration):
            return False
        if not any(_is_super(n, fn.name) for n in ast.walk(d)) and \
                need & {x.arg for x in d.args.args + d.args.kwonlyargs + d.args.posonlyargs}:
            return False
    return True


def _plain_body(fn):
    """The body without its docstring and a leading self.ensure_one()."""
    b = list(fn.body)
    if b and isinstance(b[0], ast.Expr) and isinstance(b[0].value, ast.Constant) and isinstance(b[0].value.value, str):
        b = b[1:]
    if b and isinstance(b[0], ast.Expr) and ast.unparse(b[0].value) == "self.ensure_one()":
        b = b[1:]
    return b


def _file_consts(f):
    """Module-level literal constants of a file (`STATES = ('a', 'b')`)."""
    try:
        tree = ast.parse("\n".join(_file_lines(f))) if f else None
    except SyntaxError:
        return {}
    out = {}
    for n in tree.body if tree else []:
        if isinstance(n, ast.Assign):
            for x in n.targets:
                if isinstance(x, ast.Name):
                    try:
                        out[x.id] = ast.literal_eval(n.value)
                    except (ValueError, TypeError, SyntaxError):
                        pass
    return out


class _Logic:
    """Conditions over self / the parameters as DNF: atoms are (expr text, frozenset of values, True = in / False = not
    in), or (expr text, None, truth) for an opaque test matched by its text only."""

    def __init__(self, params, rename, consts, facts=None):
        self.params, self.rename, self.consts, self.facts = set(params), rename, consts, facts or (lambda n: None)

    def text(self, e):
        """The expression with my parameter names renamed to the other override's (by position); None when it reads
        a local variable (not the same value in both overrides)."""
        for n in ast.walk(e):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id not in self.params | {"self"} \
                    and not n.id.isupper() and n.id not in ("len", "bool", "isinstance", "any", "all"):
                return None
            if isinstance(n, (ast.NamedExpr, ast.Lambda, ast.ListComp, ast.GeneratorExp, ast.SetComp, ast.DictComp)):
                return None
        e2 = ast.parse(ast.unparse(e), mode="eval").body
        for n in ast.walk(e2):
            if isinstance(n, ast.Name) and n.id in self.rename:
                n.id = self.rename[n.id]
        return ast.unparse(e2)

    def values(self, e):
        try:
            v = ast.literal_eval(e)
        except (ValueError, TypeError, SyntaxError):
            v = self.consts.get(e.id) if isinstance(e, ast.Name) and e.id.isupper() else None
        # `x in self.method_id._get_sdd_codes()`: every definition returns string literals only
        f = self.facts(e.func.attr) if isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute) \
            and not e.args and not e.keywords else None
        if f and f[0] == "values":
            return f[1]
        if isinstance(v, (str, int, bool)) or v is None and isinstance(e, ast.Constant):
            return frozenset([v])
        if isinstance(v, (list, tuple, set, frozenset, dict)) and all(isinstance(x, (str, int)) for x in v):
            return frozenset(v)
        return None

    def atom(self, e, truth):
        if isinstance(e, ast.Compare) and len(e.ops) == 1 and isinstance(e.ops[0], (ast.Eq, ast.NotEq, ast.In, ast.NotIn)):
            left, got = self.text(e.left), self.values(e.comparators[0])
            if left is not None and got is not None and (isinstance(e.ops[0], (ast.In, ast.NotIn)) or len(got) == 1):
                return left, got, isinstance(e.ops[0], (ast.Eq, ast.In)) == truth
        x = self.text(e)
        return (x, None, truth) if x is not None else None

    def dnf(self, e, truth=True):
        """A list of alternatives, each a list of atoms (a weaker form of e: unread parts are left out); None when
        it grows too big."""
        if isinstance(e, ast.UnaryOp) and isinstance(e.op, ast.Not):
            return self.dnf(e.operand, not truth)
        if isinstance(e, ast.BoolOp):
            parts = [self.dnf(v, truth) for v in e.values]
            if any(p is None for p in parts):
                return None
            if isinstance(e.op, ast.Or) == truth:
                return [alt for p in parts for alt in p]
            out = [[]]
            for p in parts:
                out = [a + b for a in out for b in p]
                if len(out) > 32:
                    return None
            return out
        # a non-empty `self._x_pending()` that filters on code fields (filtered_domain([('provider_code', '=',
        # 'flutterwave'), ('operation', '=', 'online_token')])) says those fields hold those literals; an empty one
        # says nothing
        f = self.facts(e.func.attr) if truth and isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute) \
            and not e.args and not e.keywords and getattr(e.func.value, "id", "") == "self" else None
        if f and f[0] == "filter":
            return [[("self." + k, v, True) for k, v in f[1]]]
        a = self.atom(e, truth)
        # a part that cannot be read (a local variable) proves nothing: dropping it from an alternative only makes
        # that alternative wider, so a contradiction found without it still holds
        return [[a]] if a else [[]]


def _clash(a, b):
    """Two atoms that cannot both hold."""
    if a[0] != b[0]:
        return False
    if a[1] is None or b[1] is None:
        return a[1] is None and b[1] is None and a[2] != b[2]
    if a[2] and b[2]:
        return not a[1] & b[1]
    if a[2] != b[2]:
        return (a[1] <= b[1]) if a[2] else (b[1] <= a[1])
    return False


def _unsat(alt):
    return any(_clash(x, y) for i, x in enumerate(alt) for y in alt[i + 1:])


def _acts(fn, name):
    """When this override does more than pass the call through: a list of (pass-through tests seen before, test of the
    acting step or None = always); None when the body cannot be read that way."""
    params = [a.arg for a in fn.args.args[1:]]
    # super(C, self.with_context(x)) hands other records / another context on: not a plain pass-through
    plain = lambda c: _is_super(c, name) and [ast.unparse(a) for a in c.args] == params[:len(c.args)] \
        and all(k.arg == ast.unparse(k.value) or k.arg is None for k in c.keywords) \
        and all(ast.unparse(a) == "self" for a in c.func.value.args[1:])  # noqa: E731
    if fn.args.vararg:
        params = params + ["*" + fn.args.vararg.arg]
    out, passed, res = [], [], None
    body = _plain_body(fn)
    while body:
        st, body = body[0], body[1:]
        # `if T: ...; return x` + `else: <rest>` (l10n_ca_payment_cpa005): the else runs on as the rest of the body
        if isinstance(st, ast.If) and st.orelse and st.body and isinstance(st.body[-1], (ast.Return, ast.Raise)) \
                and not any(_is_super(n, name) for x in st.body for n in ast.walk(x)):
            st, body = ast.If(test=st.test, body=st.body, orelse=[]), st.orelse + body
        if isinstance(st, ast.If) and not st.orelse and len(st.body) == 1 and isinstance(st.body[0], ast.Return):
            v = st.body[0].value
            if (isinstance(v, ast.Call) and plain(v)) or (res and isinstance(v, ast.Name) and v.id == res):
                passed.append(st.test)                  # `if P: return super().m(...)` / `if P: return res`
                continue
        # `is_card_validation = self.operation == 'validation' and ...` (payment_paypal 20): a local read, no call
        if isinstance(st, ast.Assign) and all(isinstance(t, ast.Name) for t in st.targets) \
                and not any(isinstance(n, (ast.Call, ast.NamedExpr)) for n in ast.walk(st.value)):
            continue
        if res is None and not out and isinstance(st, ast.Assign) and len(st.targets) == 1 \
                and isinstance(st.targets[0], ast.Name) and isinstance(st.value, ast.Call) and plain(st.value):
            res = st.targets[0].id                      # `res = super().m(...)` first
            continue
        if isinstance(st, ast.Return) and st.value is not None and (
                (isinstance(st.value, ast.Call) and plain(st.value)) or (res and isinstance(st.value, ast.Name) and st.value.id == res)):
            return out                                  # the last step passes through
        if isinstance(st, ast.If) and not st.orelse and not any(_is_super(n, name) for n in ast.walk(st)):
            out.append((list(passed), st.test))         # acts only when its test holds (then leaves, or runs on)
            continue
        out.append((list(passed), None))
        return out
    return out


def _passes_through_there(df, fn, cond, ofile, mfile, ix=None):
    """Every alternative of the other override's own case (cond false: it skips super()) meets one of my
    pass-through tests, or contradicts the test of each step where I act: the load order changes nothing."""
    ob = _plain_body(df)
    # the other override must test its condition before it changes anything: only local assignments come first
    first = next((i for i, st in enumerate(ob) if isinstance(st, ast.If) or any(_is_super(n, fn.name) for n in ast.walk(st))),
                 len(ob))
    if any(not (isinstance(st, ast.Assign) and all(isinstance(x, ast.Name) for x in st.targets)) for st in ob[:first]):
        return False
    op, mp = [a.arg for a in df.args.args[1:]], [a.arg for a in fn.args.args[1:]]
    if df.args.vararg or df.args.kwarg or fn.args.vararg or fn.args.kwarg or len(op) != len(mp):
        op = mp = []                    # `*args` (payment_toss_payments): only tests on self can be compared
    facts = (lambda n: _helper_facts(ix, n)) if ix is not None else None
    olg, mlg = _Logic(op, {}, _file_consts(ofile), facts), _Logic(mp, dict(zip(mp, op)), _file_consts(mfile), facts)
    try:
        own = olg.dnf(ast.parse(cond, mode="eval").body, truth=False)
    except SyntaxError:
        return False
    acts = _acts(fn, fn.name)
    if not own or acts is None:
        return False
    for passed, test in acts:
        for alt in own:
            ok = False
            for p in passed:
                neg = mlg.dnf(p, truth=False)
                if neg is not None and all(_unsat(alt + n) for n in neg):
                    ok = True
                    break
            if not ok and test is not None:
                x = mlg.dnf(test)
                ok = x is not None and all(_unsat(alt + y) for y in x)
            if not ok:
                return False
    return True


_FLAG = re.compile(r"""\.filtered\(\s*(?:["'](\w+)["']|lambda\s+(\w+)\s*:\s*\2\.(\w+)\s*)\)""")


def _kind_setter(ix, parent, line_model, flag, field):
    """(method, hit, callers, modules): the outermost method of parent that builds `flag` lines with `field` (up to 3
    calls deep), called from 2+ places; None when there is none."""
    texts = {}
    for model in {parent, line_model}:
        for name, f, start, line, end in ix.q("""select m.name, c.file, m.start, m.line, m.end from members m join
                classes c on c.id = m.class_id join active a using(root, module) where c.model = ? and m.kind = 'method'""",
                                              (model,)):
            texts.setdefault((model, name), []).append(_hit_text({"file": f, "start": start, "line": line, "end": end})[1])
    level = {n: 0 for (m, n), ts in texts.items() if any(re.search(rf"""['"]{flag}['"]\s*:\s*True""", t)
                                                        and re.search(rf"""['"]{field}['"]\s*:""", t) for t in ts)}
    for depth in range(1, 4):
        new = {n for (m, n), ts in texts.items() if m == parent and n not in level
               and any(re.search(rf"\.{c}\(", t) for t in ts for c in level)}
        level.update({n: depth for n in new})
    for name in sorted((n for n, d in level.items() if d), key=lambda n: -level[n]):
        r = subprocess.run(["grep", "-rnE", "--include=*.py", rf"\.{name}\(", *ix.roots], capture_output=True, text=True)
        callers = [_rp(f) + ":" + ln for f, ln, code in (x.split(":", 2) for x in r.stdout.splitlines())
                   if "/tests/" not in f and "super(" not in code]
        if len(callers) < 2:
            continue
        hits = [h for h in member_hits(ix, parent, name)[0] if h["kind"] == "method"]
        return name, hits[0], callers, sorted({h["module"] for h in hits[1:]}), set(level)
    return None


def check_bypasses_setter(ix, path, lines, added, tree):
    """An added write of F on lines picked by a flag (x.filtered('is_k').F = v / .write({'F': ..})) while core builds
    those lines with F through a setter that other modules extend; quiet when the diff calls that setter."""
    from .verify_module import _class_models
    out, text, types = [], "\n".join(lines), Types(ix)
    plus = "\n".join(lines[i - 1] for i in sorted(added) if i <= len(lines))
    for cls, model in _class_models(tree):
        for fn in (s for s in cls.body if isinstance(s, ast.FunctionDef) and model):
            if not any(fn.lineno <= ln <= fn.end_lineno for ln in added):
                continue
            local = {t.id: ast.get_source_segment(text, n.value) for n in ast.walk(fn) if isinstance(n, ast.Assign)
                     for t in n.targets if isinstance(t, ast.Name)}
            roots = None
            for n in ast.walk(fn):
                if getattr(n, "lineno", 0) not in added:
                    continue
                writes = [(t.value, t.attr) for t in getattr(n, "targets", []) if isinstance(n, ast.Assign)
                          and isinstance(t, ast.Attribute)]
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "write" \
                        and n.args and isinstance(n.args[0], ast.Dict):
                    writes += [(n.func.value, k.value) for k in n.args[0].keys if isinstance(k, ast.Constant)]
                for recv, field in writes:
                    src = ast.get_source_segment(text, recv) or ""
                    src = local.get(src, src) if isinstance(recv, ast.Name) else src
                    m = _FLAG.search(src)
                    cm = re.fullmatch(r"(\w+)\.(\w+)", src[:m.start()].strip()) if m else None
                    if not cm:
                        continue
                    roots = roots or types.roots(ast.get_source_segment(text, fn) or "", model)
                    parent = roots.get(cm.group(1))
                    line_model = types.comodel(parent, cm.group(2)) if parent else None
                    hit = line_model and _kind_setter(ix, parent, line_model, m.group(1) or m.group(3), field)
                    if not hit or any(re.search(rf"\.{c}\(", plus) for c in hit[4]):
                        continue
                    name, h, callers, mods, _ = hit
                    out.append((n.lineno, "WARN", "bypasses-core-setter", f"core sets {field} through {name} "
                                f"({_rp(h['file'])}:{h['line']}), called from {', '.join(callers[:3])}"
                                f"{' and more' if len(callers) > 3 else ''}; other modules extend it "
                                f"({', '.join(mods) or 'none yet'}). Writing {field} directly skips those (e.g. labels, "
                                f"rewards, dates they refresh). Call {name}, or say why its side effects are wrong here"))
    return out


_STABLE = ("a fix to a released version must work without a database upgrade and without breaking other modules' "
           "overrides; Odoo adds a new hook and keeps the old name")


def _old_text(path, vfs):
    """The file before the change: the disk copy when the change is virtual (verify --patch), else git HEAD."""
    if path in vfs:
        return "\n".join(_file_lines(path)) if os.path.exists(path) else None
    r = subprocess.run([*history.git_cmd(os.path.dirname(path)), "show", f"HEAD:./{os.path.basename(path)}"],
                       capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def _used_elsewhere(ix, model, name, own, path):
    """Modules other than own that override model.name, or files other than path that call .name(."""
    mods = {h["module"] for h in member_hits(ix, model, name)[0] if h["kind"] == "method" and h["module"] != own}
    r = subprocess.run(["grep", "-rlE", "--include=*.py", rf"\.{name}\(", *ix.roots], capture_output=True, text=True)
    calls = [_rp(f) for f in r.stdout.split() if os.path.abspath(f) != os.path.abspath(path)
             and not any(f"/{m}/" in f for m in mods)]
    return sorted(mods) + calls[:2]


def check_stable_release(ix, path, lines, added, tree, moddir, old):
    """A change to a released module: a new stored field, a removed / renamed method or a changed signature that
    other modules override or call."""
    from .verify_module import _class_models
    try:
        before = {cls.name: (cls, model) for cls, model in _class_models(ast.parse(old))}
    except SyntaxError:
        return []
    out, own = [], os.path.basename(moddir)
    # a test_* module is no released API: only Odoo's test runs install it (odoo/addons/test_testing_utilities)
    if own.startswith("test_"):
        return out
    deps = _all_deps(ix, own) | {FRAMEWORK}
    sig = lambda f: ([a.arg for a in f.args.posonlyargs + f.args.args], len(f.args.defaults), bool(f.args.vararg),
                     bool(f.args.kwarg))
    for cls, model in _class_models(tree):
        if cls.name not in before or not model:
            continue
        old_cls = before[cls.name][0]
        old_fns = {s.name: s for s in old_cls.body if isinstance(s, ast.FunctionDef)}
        new_fns = {s.name: s for s in cls.body if isinstance(s, ast.FunctionDef)}
        old_names = {t.id for s in old_cls.body if isinstance(s, ast.Assign) for t in s.targets if isinstance(t, ast.Name)}
        for s in cls.body:
            if not (isinstance(s, ast.Assign) and s.lineno in added and len(s.targets) == 1
                    and isinstance(s.targets[0], ast.Name) and s.targets[0].id not in old_names
                    and isinstance(s.value, ast.Call) and ast.unparse(s.value.func).startswith("fields.")):
                continue
            kw = {k.arg: ast.unparse(k.value) for k in s.value.keywords}
            if s.value.func.attr == "One2many" or (("compute" in kw or "related" in kw) and kw.get("store") != "True"):
                continue
            out.append((s.lineno, "WARN", "stable-new-field", f"new stored field {s.targets[0].id} in the released "
                        f"module {own}: every database needs a module upgrade before this code runs. {_STABLE}"))
        for name, f in old_fns.items():
            if name not in new_fns:
                if any(h["module"] in deps for h in member_hits(ix, model, name)[0] if h["kind"] == "method"):
                    continue                     # only an override went: the method itself stays
                used = _used_elsewhere(ix, model, name, own, path)
                if used:
                    out.append((cls.lineno, "WARN", "stable-removed-method", f"{name} is removed or renamed, but "
                                f"{', '.join(used[:4])} override or call it. {_STABLE}"))
                continue
            (oa, od, ov, ok), (na, nd, nv, nk) = sig(f), sig(new_fns[name])
            g = new_fns[name]
            breaks = na[:len(oa)] != oa or len(na) - nd > len(oa) - od or (ov and not nv) or (ok and not nk)
            if breaks and any(g.lineno <= ln <= g.body[0].lineno for ln in added):
                used = _used_elsewhere(ix, model, name, own, path)
                if used:
                    out.append((g.lineno, "WARN", "stable-signature", f"the signature of {name} changed, but "
                                f"{', '.join(used[:4])} override or call it with the old one. {_STABLE}"))
    return out


# ── Odoo-way checks, part 2 (a downstream override re-derives state before super() where Odoo adds a hook in the
# base module; a fix to how a field is set leaves an update path without it) ──
_CLEARS = r"""['"]{f}['"]\s*:\s*\[\s*(\(\s*5|Command\.(clear|set|unlink))|\.{f}\s*=[^=]"""


def check_hook_in_base(ix, path, lines, added, tree, moddir):
    """INFO: an override reads x.F (or 'F') BEFORE super().M() while M in a module this one depends on clears F."""
    from .verify_module import _class_models
    out, own = [], os.path.basename(moddir)
    deps = _all_deps(ix, own)
    for cls, model in _class_models(tree):
        for fn in (s for s in cls.body if isinstance(s, ast.FunctionDef) and model):
            sup = [n.lineno for n in ast.walk(fn) if _is_super(n, fn.name)]
            if not sup:
                continue
            reads = {}
            for n in ast.walk(fn):
                name = n.attr if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load) else \
                    n.value if isinstance(n, ast.Constant) and isinstance(n.value, str) else ""
                if name and n.lineno < sup[0] and n.lineno in added and re.fullmatch(r"[a-z_][a-z0-9_]*_ids?", name):
                    reads.setdefault(name, n.lineno)
            for h in (h for h in member_hits(ix, model, fn.name)[0] if h["kind"] == "method" and h["module"] in deps):
                start, body = _hit_text(h)
                for k, src in enumerate(body.split("\n")):
                    f = next((f for f in reads if re.search(_CLEARS.format(f=f), src)), None)
                    if f:
                        out.append((reads.pop(f), "NOTE", "hook-in-base", f"{f} is read before super().{fn.name}() "
                                    f"because {h['module']}'s {fn.name} clears it ({_rp(h['file'])}:"
                                    f"{start + k}). Odoo's way: a small hook method in {h['module']}, called in "
                                    f"{fn.name} just before that line, that this module overrides; every module that "
                                    "needs that moment can then use it without re-deriving the state before super()"))
    return out


def _update_sites(ix, model):
    """[(file, start, end, method, message)]: methods that look up an existing `model` record and branch create /
    update, where the create path hands an input whole to a helper and the update path drops its values."""
    from .cmd_show import branch_drops
    cache = ix.__dict__.setdefault("_update_sites", {})
    if model not in cache:
        cache[model] = []
        for root in ix.roots:                    # a stock tree's functions come from the disk cache (one grep: ~1 s)
            find = _update_candidates if project.is_core(root, ix.src) else _update_candidates.uncached
            for f, start, end, name in find(ix.src or root, model, root):
                for ln, msgs in branch_drops(ix, model, _file_lines(f), start, end).items():
                    cache[model] += [(f, start, end, name, ln, m) for m in msgs]
    return cache[model]


@checkout_memo
def _update_candidates(src, model, root):
    """[(file, start, end, name)]: the functions under `root` that look up an existing `model` record (env['model'] and
    a .search( in one function). Only source text: a stock tree's answer is kept per checkout."""
    out = []
    r = subprocess.run(["grep", "-rlF", "--include=*.py", f"env['{model}']", root], capture_output=True, text=True)
    for f in (f for f in r.stdout.split() if "/tests/" not in f):
        lines = open(f, encoding="utf-8", errors="ignore").read().split("\n")
        try:
            fns = [n for n in ast.walk(ast.parse("\n".join(lines))) if isinstance(n, ast.FunctionDef)]
        except SyntaxError:
            continue
        for fn in fns:
            text = "\n".join(lines[fn.lineno - 1:fn.end_lineno])
            if f"env['{model}']" in text and ".search(" in text:
                out.append((f, fn.lineno, fn.end_lineno, fn.name))
    return out


def check_update_drops(ix, path, lines, added, tree, vfs):
    """The diff sets F of model X; elsewhere an existing X is updated on a path that drops the values (F among them)
    its create path hands to a helper, and the diff leaves that path untouched."""
    from .verify_module import _class_models
    out, text, types = [], "\n".join(lines), Types(ix)
    for cls, model in _class_models(tree):
        for fn in (s for s in cls.body if isinstance(s, ast.FunctionDef) and model):
            if not any(fn.lineno <= ln <= fn.end_lineno for ln in added):
                continue
            # a compute method: the stored value follows its dependencies, on the update path too (mrp
            # mrp_production.py _compute_date_deadline from move_finished_ids)
            if any(ast.unparse(d).startswith("api.depends") for d in fn.decorator_list):
                continue
            roots = types.roots(ast.get_source_segment(text, fn) or "", model)
            for n in ast.walk(fn):
                for t in (getattr(n, "targets", []) if isinstance(n, ast.Assign) and n.lineno in added else []):
                    if not (isinstance(t, ast.Attribute) and roots.get(getattr(t.value, "id", "")) == model):
                        continue
                    for f, start, end, meth, ln, msg in _update_sites(ix, model):
                        keys = re.search(r"reads values (.+?); the update path", msg)
                        if not keys or t.attr not in keys.group(1).split(", ") or (
                                f in vfs and vfs[f][start - 1:end] != _file_lines(f)[start - 1:end]):
                            continue
                        # the update path only takes a record its search already matches on that field (mrp
                        # stock_rule.py _run_manufacture: _make_mo_get_domain filters ('reference_ids', 'in', ...))
                        if _searched_on(f, start, end, t.attr):
                            continue
                        out.append((n.lineno, "WARN", "update-drops", f"{model}.{t.attr} is set here, but "
                                    f"{meth} ({_rp(f)}:{ln}) updates an existing {model} on a path that "
                                    f"drops what its create path passes: {msg.split(': ', 1)[1][:260]}. A record updated "
                                    "there never gets those values or links. Fix that path too, or say why it does not "
                                    "matter here"))
                        break
    return out


def _searched_on(f, start, end, field):
    """The function f:start-end (or a *domain* helper of the same file it calls) has a domain term on field."""
    src = _file_lines(f)
    text = "\n".join(src[start - 1:end])
    for helper in set(re.findall(r"\.(_?\w*domain\w*)\(", text)):
        at = next((i for i, x in enumerate(src) if re.match(rf"\s*def {helper}\(", x)), None)
        if at is not None:
            ind = len(src[at]) - len(src[at].lstrip())
            j = at + 1
            while j < len(src) and (not src[j].strip() or len(src[j]) - len(src[j].lstrip()) > ind):
                j += 1
            text += "\n" + "\n".join(src[at:j])
    return bool(re.search(rf"\(\s*['\"]{re.escape(field)}['\"]\s*,", text))


# ── maybe unbound (a new variable set inside one `if` branch and read in code the other branch reaches, a NameError
# on that path) ──
def _block_of(parents, node):
    """The statement list that holds node's statement (a branch body), else []."""
    cur = node
    while cur in parents:
        par = parents[cur]
        for field in ("body", "orelse", "finalbody", "handlers"):
            blk = getattr(par, field, None)
            if isinstance(blk, list) and cur in blk:
                return blk
        cur = par
    return []


_NEG_OP = {ast.NotEq: ast.Eq, ast.IsNot: ast.Is, ast.NotIn: ast.In, ast.Gt: ast.LtE, ast.GtE: ast.Lt}


def _strip_not(t, val):
    while isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not):
        t, val = t.operand, not val
    # one canonical form per test: `q > 0` is `not q <= 0`, `x is not None` is `not x is None` (website_sale 20
    # sale_order.py: set under `if quantity <= 0:` and under `if quantity > 0:`, two opposite tests)
    if isinstance(t, ast.Compare) and len(t.ops) == 1 and type(t.ops[0]) in _NEG_OP:
        t, val = ast.Compare(left=t.left, ops=[_NEG_OP[type(t.ops[0])]()], comparators=t.comparators), not val
    return t, val


def _facts(t, val, out):
    """Conditions known to hold when test t is val: `a and b` true gives a and b, `a or b` false gives not a, not b."""
    t, val = _strip_not(t, val)
    if isinstance(t, ast.BoolOp) and isinstance(t.op, ast.And) == val:
        for v in t.values:
            _facts(v, val, out)
    else:
        out.append((t, val))
        # `x.id` false means x is empty (mrp_production.py _compute_location_src_id: `x.id or fallback.id` reads
        # fallback only where x is empty, the guard that set it was `not x or not y`)
        if not val and isinstance(t, ast.Attribute) and t.attr == "id":
            out.append((t.value, False))
    return out


def _implied(t, val, facts, consts):
    """Test t is val whenever every fact holds: the same test, every part of an `and` (one of an `or`), or
    `x == v` / `x in (...)` known for a subset of the values tested here."""
    t, val = _strip_not(t, val)
    # the very same test first: `if updates or 'quantity' in vals:` twice (stock_move_line.py write) is one fact,
    # not a part of it
    if any(f_val == val and ast.dump(f) == ast.dump(t) for f, f_val in facts):
        return True
    if isinstance(t, ast.BoolOp):
        parts = [_implied(v, val, facts, consts) for v in t.values]
        return all(parts) if isinstance(t.op, ast.And) == val else any(parts)
    need = _compare_literals(t, consts)
    if not need:
        return False
    # x is one of need's values (`x in S` true), or none of them (`x != 'p'` true): a fact `x in H` proves the first
    # when H <= S, the second when H and S share no value
    pos = val == isinstance(t.ops[0], (ast.Eq, ast.In))
    for f, f_val in facts:
        have = _compare_literals(f, consts)
        if have and f_val == isinstance(f.ops[0], (ast.Eq, ast.In)) and ast.dump(f.left) == ast.dump(t.left) \
                and (have[1] <= need[1] if pos else not have[1] & need[1]):
            return True
    return False


def _sentinel_exit(fn, parents, sts, name, ld):
    """The value is set beside a witness that has a sentinel default, and a check of that sentinel before the read
    leaves (mrp_workorder.py 20: `best = datetime.max`, the loop sets best and best_workcenter together, then
    `if best == datetime.max: raise`, so best_workcenter is bound after it)."""
    blocks = [_block_of(parents, s) for s in sts]
    assigns = [n for n in ast.walk(fn) if isinstance(n, ast.Assign) and len(n.targets) == 1
               and isinstance(n.targets[0], ast.Name)]
    witnesses = {n.targets[0].id for b in blocks for n in b if n in assigns and n.targets[0].id != name}
    for w in witnesses:
        outside = {ast.dump(n.value) for n in assigns if n.targets[0].id == w and not any(n in b for b in blocks)}
        if len(outside) != 1 or any(isinstance(n, (ast.AugAssign, ast.AnnAssign)) and getattr(n.target, "id", "") == w
                                    for n in ast.walk(fn)):
            continue
        sentinel = outside.pop()
        for i in (n for n in ast.walk(fn) if isinstance(n, ast.If) and max(s.lineno for s in sts) < n.lineno < ld.lineno
                  and n.body and isinstance(n.body[-1], (ast.Raise, ast.Return, ast.Continue))):
            t = i.test
            hit = isinstance(t, ast.Compare) and len(t.ops) == 1 and isinstance(t.ops[0], (ast.Eq, ast.Is)) \
                and isinstance(t.left, ast.Name) and t.left.id == w and ast.dump(t.comparators[0]) == sentinel
            hit = hit or (isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not) and isinstance(t.operand, ast.Name)
                          and t.operand.id == w and sentinel in (ast.dump(ast.Constant(v)) for v in (None, False, 0, "")))
            blk, cur = _block_of(parents, i), ld
            while hit and cur in parents and cur is not fn:
                if cur in blk:
                    return True
                cur = parents[cur]
    return False


def _binds_all(stmts, name):
    """Every path through these statements binds name (or leaves: return / raise / continue / break)."""
    for st in stmts:
        if isinstance(st, (ast.Return, ast.Raise, ast.Continue, ast.Break)):
            return True
        if isinstance(st, ast.If) and _binds_all(st.body, name) and _binds_all(st.orelse, name):
            return True
        if isinstance(st, (ast.With, ast.AsyncWith)) and _binds_all(st.body, name):
            return True
        if isinstance(st, ast.Try) and _binds_all(st.body, name) and all(_binds_all(h.body, name) for h in st.handlers):
            return True
        if not isinstance(st, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.AsyncWith, ast.Match)) \
                and name in _targets(st):
            return True
    return False


def _targets(node):
    """Names a statement binds directly (not inside its sub-blocks)."""
    out, tgts = set(), []
    if isinstance(node, ast.Assign):
        tgts = node.targets
    elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and node.value is not None:
        tgts = [node.target]
    elif isinstance(node, (ast.For, ast.AsyncFor)):
        tgts = [node.target]
    elif isinstance(node, (ast.With, ast.AsyncWith)):
        tgts = [i.optional_vars for i in node.items if i.optional_vars is not None]
    elif isinstance(node, (ast.Import, ast.ImportFrom)):
        out |= {(a.asname or a.name).split(".")[0] for a in node.names}
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        out.add(node.name)
    for x in tgts:
        out |= {n.id for n in ast.walk(x) if isinstance(n, ast.Name)}
    return out


def _walrus(node):
    """Names bound by := in an expression part that always runs (not under and / or / if-else / a lambda)."""
    out = set()

    def go(n, sure):
        if isinstance(n, ast.NamedExpr) and sure:
            out.add(n.target.id)
        if isinstance(n, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            return
        for _f, v in ast.iter_fields(n):
            for j, k in enumerate(v if isinstance(v, list) else [v]):
                if isinstance(k, ast.AST) and not isinstance(k, ast.stmt):
                    go(k, sure and not (isinstance(n, ast.BoolOp) and j > 0) and not isinstance(n, ast.IfExp))
    go(node, True)
    return out


class _Defined:
    """Definite assignment over a function's real control flow: a raise / return / continue / break ends the path, a
    loop body may run zero times, any statement of a try may raise into a handler. answer: var bound at the read."""

    raisers = frozenset()                       # set per file by check_maybe_unbound: methods that always raise

    def __init__(self, var, line):
        self.var, self.line, self.answer, self.breaks = var, line, None, []

    def reads(self, st):
        return any(isinstance(n, ast.Name) and n.id == self.var and n.lineno == self.line for n in ast.walk(st))

    def at(self, st, D):
        for n in ast.walk(st):
            if isinstance(n, ast.Name) and n.id == self.var and n.lineno == self.line and isinstance(n.ctx, ast.Load):
                self.answer = (self.var in D) and self.answer is not False
                return

    def run(self, stmts, D):
        for st in stmts:
            if D is None:
                return None
            D = self.one(st, D)
        return D

    def one(self, st, D):
        D = set(D)
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if self.reads(st):                  # a closure: bound at the def means bound at every later call
                self.answer = (self.var in D) and self.answer is not False
            return D | {st.name}
        if isinstance(st, ast.ClassDef):
            return D | {st.name}
        if not isinstance(st, (ast.If, ast.While, ast.For, ast.AsyncFor, ast.With, ast.AsyncWith, ast.Try, ast.Match)):
            if self.reads(st):
                self.at(st, D)
            D |= _walrus(st)
            if isinstance(st, ast.Break) and self.breaks:
                self.breaks[-1].append(D)           # what the code after the loop gets from this break
            # a call of a method of this file that always raises (`self._redirect_to_misconfigured_company_number(m)`,
            # l10n_de_reports 20) ends the path like a raise
            raiser = isinstance(st, ast.Expr) and isinstance(st.value, ast.Call) and \
                isinstance(st.value.func, ast.Attribute) and st.value.func.attr in _Defined.raisers
            return None if raiser or isinstance(st, (ast.Return, ast.Raise, ast.Continue, ast.Break)) else D | _targets(st)
        head = [st.test] if isinstance(st, (ast.If, ast.While)) else [st.iter] if isinstance(st, (ast.For, ast.AsyncFor)) \
            else [i.context_expr for i in st.items] if isinstance(st, (ast.With, ast.AsyncWith)) \
            else [st.subject] if isinstance(st, ast.Match) else []
        for e in head:
            if self.reads(e):
                self.at(e, D)
            D |= _walrus(e)
        if isinstance(st, ast.If):
            a, b = self.run(st.body, D), self.run(st.orelse, D)
            return b if a is None else a if b is None else a & b
        if isinstance(st, (ast.For, ast.AsyncFor, ast.While)):
            self.breaks.append([])
            self.run(st.body, D | _targets(st))
            broke = self.breaks.pop()
            if isinstance(st, ast.While) and isinstance(st.test, ast.Constant) and st.test.value is True:
                return None if not any(isinstance(n, ast.Break) for n in ast.walk(st)) else D
            e = self.run(st.orelse, D)
            # after the loop: its else ran (the loop ended), or a break left it (website_forum question_edit_answer:
            # `answer = record; break` with an else that raises)
            ends = broke + ([e] if e is not None else [])
            return set.intersection(*ends) if ends else None
        if isinstance(st, (ast.With, ast.AsyncWith)):
            return self.run(st.body, D | _targets(st))
        if isinstance(st, ast.Try):
            b = self.run(st.body, D)
            outs = [self.run(st.orelse, b) if b is not None else None]
            outs += [self.run(h.body, D | ({h.name} if h.name else set())) for h in st.handlers]
            live = [o for o in outs if o is not None]
            out = set.intersection(*live) if live else None
            if st.finalbody:
                f = self.run(st.finalbody, D)
                if f is None:
                    return None
                out = None if out is None else out | f
            return out
        for c in st.cases:                      # a match may hit no case
            self.run(c.body, D)
        return D


def _bound(fn, var, line):
    """True when var is bound on every path that reaches its read at line in fn; None / False when not proven."""
    if any(isinstance(n, (ast.Delete, ast.Global, ast.Nonlocal)) and var in ast.unparse(n) for n in ast.walk(fn)):
        return None
    a = fn.args
    d = _Defined(var, line)
    d.run(fn.body, {x.arg for x in a.args + a.kwonlyargs + a.posonlyargs} | {x.arg for x in (a.vararg, a.kwarg) if x})
    return d.answer


def _bound_in_inner_scope(ld, name, parents, fn):
    """A comprehension, nested def or lambda between the read and fn binds name (target, parameter or local)."""
    cur = ld
    while cur in parents and parents[cur] is not fn:
        cur = parents[cur]
        if isinstance(cur, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            if any(isinstance(t, ast.Name) and t.id == name for g in cur.generators for t in ast.walk(g.target)):
                return True
        elif isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            a = cur.args
            if name in {x.arg for x in a.args + a.kwonlyargs + a.posonlyargs + [a.vararg, a.kwarg] if x}:
                return True
            if not isinstance(cur, ast.Lambda) and any(isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Store)
                                                       for st in cur.body for n in ast.walk(st)):
                return True
    return False


def check_maybe_unbound(lines, added, tree, ix=None):
    out = []
    # the model of each method (field definitions through ix prove what a record's required fields hold)
    from .verify_module import _class_models
    models = {id(f): m for c, m in _class_models(tree) if m for f in ast.walk(c)
              if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
    text, models_live = "\n".join(lines), {}
    # methods whose last statement raises and that never return (a "raise a redirect" helper)
    _Defined.raisers = frozenset(f.name for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
                                 and f.body and isinstance(f.body[-1], ast.Raise)
                                 and not any(isinstance(r, (ast.Return, ast.Yield)) for r in ast.walk(f)))
    # literal tuples / sets / lists of the file (`x in STATES`)
    consts = {t.id: n.value for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.value, (ast.Tuple, ast.List, ast.Set))
              for t in n.targets if isinstance(t, ast.Name)}
    # ... and string constants, also as members of those (base ir_asset.py `AFTER_DIRECTIVE = 'after'`,
    # `DIRECTIVES_WITH_TARGET = [AFTER_DIRECTIVE, ...]`, read under `elif directive == AFTER_DIRECTIVE:`)
    strs = {t.id: n.value for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
            and isinstance(n.value.value, str) for t in n.targets if isinstance(t, ast.Name)}
    consts = {k: type(v)(elts=[strs.get(getattr(e, "id", None), e) for e in v.elts], ctx=ast.Load())
              if not isinstance(v, ast.Set) else ast.Set(elts=[strs.get(getattr(e, "id", None), e) for e in v.elts])
              for k, v in consts.items()}
    consts.update(strs)
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        parents = {}
        for p in ast.walk(fn):
            for c in ast.iter_child_nodes(p):
                parents[c] = p
        def ifs_of(node):
            """(if node, branch) pairs around node, innermost first, inside this function."""
            res, cur = [], node
            while cur in parents and cur is not fn:
                par = parents[cur]
                if isinstance(par, ast.If):
                    res.append((par, "body" if cur in par.body else "orelse" if cur in par.orelse else "test"))
                elif isinstance(par, ast.IfExp):   # `len(starts) if weekly else n`: a branch too
                    res.append((par, "body" if cur is par.body else "orelse" if cur is par.orelse else "test"))
                cur = par
            return res
        stores, loads = {}, {}
        def own_scope(n):
            """A binding of fn itself: not one of a nested def / lambda / comprehension (`[x for _ in r]` keeps the
            module's `_`; studio_approval.py `method = ...` in a sibling nested def), a walrus binds outside."""
            cur = n
            while cur in parents and parents[cur] is not fn:
                cur = parents[cur]
                if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)) or \
                        isinstance(cur, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)) \
                        and not isinstance(parents.get(n), ast.NamedExpr):
                    return False
            return True
        for n in ast.walk(fn):
            if isinstance(n, ast.Name) and not (isinstance(n.ctx, ast.Store) and isinstance(parents.get(n), ast.AugAssign)):
                if isinstance(n.ctx, ast.Store) and not own_scope(n):
                    continue
                (stores if isinstance(n.ctx, ast.Store) else loads).setdefault(n.id, []).append(n)
            # `def method(...)` / `class X` binds its name (studio_approval.py `return method`)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n is not fn and own_scope(n):
                stores.setdefault(n.name, []).append(n)
            # `case int() as command, *rest:` binds too (chart_template.py should_delay)
            for bound in ((n.name,) if isinstance(n, (ast.MatchAs, ast.MatchStar)) and n.name else
                          (n.rest,) if isinstance(n, ast.MatchMapping) and n.rest else ()):
                stores.setdefault(bound, []).append(n)
        # `x |= y` binds nothing new (x is already bound); a parameter of a nested def / lambda is bound
        # (stock_picking.py 20 _explore(impacted_pickings, explored_moves, ...) inside a method)
        args = {a.arg for a in ast.walk(fn) if isinstance(a, ast.arg)}
        # `global rec` (stock_traceability.py): bound at module level, not here
        args |= {x for n in ast.walk(fn) if isinstance(n, (ast.Global, ast.Nonlocal)) for x in n.names}

        for name, sts in stores.items():
            if name in args or not all(s.lineno in added for s in sts):
                continue
            # `if not (x := ...):` binds x whenever the if is reached: its test is not one of the branches
            guards = [[(i, b) for i, b in ifs_of(s) if b != "test"] for s in sts]
            if not all(guards):
                continue                                    # set at least once outside any if
            inner = {g[0][0] for g in guards}               # the ifs whose branch sets it
            # set in both the body and the else of one if (an elif chain counts as its else): bound after it
            branches = {}
            for g in guards:
                for i, b in g:
                    branches.setdefault(i, set()).add(b)
            # ... but only when each side binds it on EVERY path: `if A: d = 1 / elif B: d = 2` with no final else
            # leaves d unset when neither holds (the elif is the outer if's else, but not a full one)
            if any({"body", "orelse"} <= bs and (not isinstance(i, ast.If)
                                                 or _binds_all(i.body, name) and _binds_all(i.orelse, name))
                   for i, bs in branches.items()):
                continue
            # ... or by two sibling ifs of opposite tests (`if c.id:` sets it, `if not c.id:` sets it too)
            polarity = {}
            for g in guards:
                t, val = _strip_not(g[0][0].test, g[0][1] == "body")
                polarity.setdefault((ast.dump(t), id(_block_of(parents, g[0][0]))), set()).add(val)
            if any(len(v) == 2 for v in polarity.values()):
                continue
            for ld in loads.get(name, []):
                if ld.lineno not in added or ld.lineno < min(s.lineno for s in sts):
                    continue
                # a comprehension / nested def / lambda around the read binds the name itself (`{account_id: ... for
                # account_id, x in d.items()}`, account_automatic_entry_wizard.py 18): its own scope, not fn's
                if _bound_in_inner_scope(ld, name, parents, fn):
                    continue
                # read inside `except E as name:`: the handler binds it (an earlier `name = ...` in an if was taken
                # as its only binding)
                cur, caught = ld, False
                while cur in parents and cur is not fn and not caught:
                    cur = parents[cur]
                    caught = isinstance(cur, ast.ExceptHandler) and cur.name == name
                if caught:
                    continue
                # a flag set True beside the value (`incremental = True; since = ...`), the value read under `if flag:`:
                # the flag says the branch ran
                flags = {st.targets[0].id for g_s in sts for blk in [_block_of(parents, g_s)] for st in blk
                         if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name)
                         and isinstance(st.value, ast.Constant) and st.value.value is True}
                if flags and any(b == "body" and isinstance(i.test, ast.Name) and i.test.id in flags
                                 for i, b in ifs_of(ld)):
                    continue
                around = {i for i, _b in ifs_of(ld)}
                # read under the same condition the value was set under (`if use_new_cursor: cr = ...` then
                # `if use_new_cursor: cr.commit()`, or the else of `if bypass:` after `if not bypass: q = ...`)
                facts = [f for i, b in ifs_of(ld) if b != "test" for f in _facts(i.test, b == "body", [])]
                # ... or read after `a and` / `a or` in one expression (`if to_update and f(qty_back):`)
                # ... or inside `for x in E:` (E is not empty), or after `if c: return` (c is false here, purchase
                # account_invoice.py 20: set in the else of `if from_edi:`, read after `if from_edi: return`)
                cur, sib, comp = ld, [], []
                while cur in parents and cur is not fn:
                    par = parents[cur]
                    if isinstance(par, ast.BoolOp) and cur in par.values:
                        for v in par.values[:par.values.index(cur)]:
                            _facts(v, isinstance(par.op, ast.And), facts)
                    # a comprehension iterates its first source (voip res_users.py 20: read in a comprehension over
                    # shared_dids, which is only filled in the branch that sets the name): used for the filled-container
                    # proof only (the lead's round 5 test keeps `if lines: v = 1` + `[v for x in lines]` firing)
                    if isinstance(par, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)) \
                            and not any(x is ld for x in ast.walk(par.generators[0].iter)):
                        comp.append((par.generators[0].iter, True))
                    if isinstance(par, ast.For) and cur in par.body:
                        it = par.iter
                        it = it.args[0] if isinstance(it, ast.Call) and getattr(it.func, "id", "") == "enumerate" and it.args else it
                        facts.append((it, True))
                        facts += [(x, True) for x in _nonempty_sources(it, stores, parents)]
                    blk = _block_of(parents, cur) if isinstance(cur, ast.stmt) else []
                    for st in blk[:blk.index(cur)] if cur in blk else ():
                        if isinstance(st, ast.If) and st.body \
                                and isinstance(st.body[-1], (ast.Return, ast.Raise, ast.Continue)):
                            _facts(st.test, False, facts)
                        if isinstance(st, ast.If) and not st.orelse and any(name in _targets(x) for x in st.body):
                            sib.append(st)
                    cur = par
                facts += _alias_facts(facts, stores, parents)
                facts += _flag_facts(fn, facts, parents, ld)
                facts += _call_site_facts(ld, fn, parents, stores)
                # tests of a guard that cannot be false hold at the read too ('f' in self, a required field, ...)
                if id(fn) not in models_live:               # a compute / onchange sees unsaved records
                    models_live[id(fn)] = not (any(isinstance(d, ast.Call) and getattr(d.func, "attr", "") in (
                        "depends", "onchange", "depends_context") for d in fn.decorator_list) or re.search(
                        rf"""\b(?:compute|inverse)\s*=\s*['"]{fn.name}['"]""", text))
                live = models_live[id(fn)]
                ctx = (ix, models.get(id(fn)), fn, parents, stores, facts, live)
                facts += [(a, True) for g in guards for a in ast.walk(g[0][0].test)
                          if isinstance(a, (ast.Compare, ast.Name, ast.Attribute)) and _always_true(a, ctx)]
                domain = lambda x: _required_value(ix, models[id(fn)], x) if ix and live and id(fn) in models and \
                    isinstance(_root_name(x), ast.Name) and _one_record(_root_name(x), fn, parents, stores, facts) \
                    else None  # noqa: E731
                same = _enumerated(guards, sts, ld, parents, facts, consts, fn, domain) or any(
                    _filtered_guard(g[0][0].test, g[0][1], ld, parents, facts, consts, stores)
                    or _subset_guard(g[0][0].test, g[0][1], facts, stores, parents) for g in guards) \
                    or any(_implied(_walrus_name(g[0][0].test, stores, parents), g[0][1] == "body", facts, consts) for g in guards) \
                    or _sentinel_exit(fn, parents, sts, name, ld) or _witness(parents, sts, name, facts, stores, args) \
                    or _filled_witness(parents, sts, name, facts + comp, args) or _sentinel_loop(parents, sts, ld, stores) \
                    or any(_any_guard(g[0][0].test, g[0][1], ld, parents, facts, consts) for g in guards)
                # ... or read after a sibling `if T: name = ...` that sets it too (bank_rec_widget.py: `if not account:
                # name = ...`): only the path where T was false needs the proof
                for st in sib if not same else ():
                    f2 = _facts(st.test, False, list(facts))
                    f2 += _alias_facts(f2, stores, parents)
                    if any(_implied(_walrus_name(g[0][0].test, stores, parents), g[0][1] == "body", f2, consts) for g in guards) \
                            or _witness(parents, sts, name, f2, stores, args) or _filled_witness(parents, sts, name, f2, args):
                        same = True
                        break
                # ... or bound on every path to the read (the other branches raise / return / continue): the innermost
                # function that holds both the set and the read
                if not inner & around and not same:
                    lo = min(s.lineno for s in sts)
                    same = _bound(min((f for f in ast.walk(fn) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
                                       and f.lineno <= lo <= f.end_lineno and f.lineno <= ld.lineno <= f.end_lineno),
                                      key=lambda f: f.end_lineno - f.lineno), name, ld.lineno) is True
                if not inner & around and not same and not any(isinstance(parents.get(ld), ast.comprehension) for _ in [0]):
                    out.append((ld.lineno, "WARN", "maybe-unbound", f"{name} is set only inside the if at line "
                                f"{min(i.lineno for i in inner)}, but read here where that branch may not have run: "
                                "NameError on the other path. Set it before the if (a default), or read it inside"))
                    break
    return out


# ── reacting write overrides (a fix re-runs a core setter; the setter writes a field that another module's write()
# override reacts to by resetting data that must stay) ──
def _method_src(ix, model, meth, vfs=None):
    out = []
    for h in member_hits(ix, model, meth)[0]:
        if h["kind"] != "method" or not h.get("file"):
            continue
        s, e = h.get("start") or h.get("line") or 1, h.get("end") or h.get("line") or 1
        new = (vfs or {}).get(h["file"]) or (vfs or {}).get(os.path.abspath(h["file"]))
        if new is not None:
            # the same patch changes this method: read it as patched (a context-key check added to the reacting
            # write() was not seen, and the warning stayed)
            body = _patched_def(new, meth, s)
            if body:
                out.append((h, body[1], body[0]))
                continue
        try:
            src = open(h["file"], encoding="utf-8", errors="ignore").read().split("\n")
        except OSError:
            continue
        out.append((h, "\n".join(src[s - 1:e]), s))
    return out


def _patched_def(lines, meth, near):
    """(start line, source) of `def meth(` in patched lines, the one nearest the indexed line; to its dedent."""
    starts = [i for i, ln in enumerate(lines) if re.match(r"\s*def %s\(" % re.escape(meth), ln)]
    if not starts:
        return None
    i = min(starts, key=lambda k: abs(k + 1 - near))
    indent = len(lines[i]) - len(lines[i].lstrip())
    j = i + 1
    while j < len(lines) and (not lines[j].strip() or len(lines[j]) - len(lines[j].lstrip()) > indent):
        j += 1
    return i + 1, "\n".join(lines[i:j])


def _fields_written(ix, model, meth, depth=3, seen=None, mods=None):
    """Fields a method writes on its own records, following self._x() calls on the same model. mods (a dict) gets
    {field: modules whose code writes it}."""
    seen = seen if seen is not None else set()
    if depth < 0 or meth in seen:
        return set()
    seen.add(meth)
    got = set()
    for h, body, _s in _method_src(ix, model, meth):
        here = set(re.findall(r"\b(?:self|order|rec|record)\.([a-z_]\w*)\s*=(?!=)", body))
        here |= {f for w in re.findall(r"\b(?:self|order|rec|record)\.write\(\{([^}]*)\}", body)
                 for f in re.findall(r"['\"]([a-z_]\w*)['\"]\s*:", w)}
        for f in here if mods is not None else ():
            mods.setdefault(f, set()).add(h.get("module"))
        got |= here
        for sub in set(re.findall(r"\b(?:self|order)\.(_?[a-z]\w*)\(", body)) - {"write", "ensure_one", "filtered", "mapped"}:
            got |= _fields_written(ix, model, sub, depth - 1, seen, mods)
    return got


def check_reacting_writes(ix, path, lines, added, tree, vfs=None):
    from .verify_module import _class_models
    out, text = [], "\n".join(lines)
    parents = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    for cls, model in _class_models(tree):
        if not model:
            continue
        for node in ast.walk(cls):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.lineno in added):
                continue
            recv = ast.get_source_segment(text, node.func.value) or ""
            if not re.match(r"self\b|order\b", recv) or node.func.attr in ("write", "create", "ensure_one"):
                continue
            meth = node.func.attr
            if not [h for h in member_hits(ix, model, meth)[0] if h["kind"] == "method"]:
                continue
            writers = {}
            fields = _fields_written(ix, model, meth, mods=writers)
            flags = set(re.findall(r"with_context\((\w+)\s*=", recv))
            # calls that follow this one in the same block: one that writes the reset field again restores it
            # (website_sale_collect sale_order.py _apply_pending_cac_selection: set_delivery_line(), then
            # set_pickup_location() sets the pickup address the carrier reaction cleared)
            stmt = node
            while stmt in parents and not isinstance(stmt, ast.stmt):
                stmt = parents[stmt]
            blk = _block_of(parents, stmt)
            later = [c.func.attr for st in blk[blk.index(stmt) + 1:] if stmt in blk for c in ast.walk(st)
                     if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                     and re.match(r"self\b|order\b", ast.get_source_segment(text, c.func.value) or "")]
            for h, body, s in _method_src(ix, model, "write", vfs):
                if os.path.abspath(h["file"]) == os.path.abspath(path):
                    continue
                for k, ln in enumerate(body.split("\n")):
                    m = re.search(r"['\"]([a-z_]\w*)['\"]\s+in\s+vals", ln)
                    if not m or m.group(1) not in fields or (flags and any(f in body for f in flags)):
                        continue
                    # the reaction ships in the module that writes the field: it is the setter's own designed
                    # effect, every caller gets it (account_reports account_return.py: _mark_completed /
                    # _mark_uncompleted write audit_status, and account_reports's own write() reopens the return)
                    if h.get("module") in writers.get(m.group(1), ()):
                        continue
                    # only a reaction that RESETS data of the same record (not one that reads or searches elsewhere)
                    nxt = next((x.strip() for x in body.split("\n")[k + 1:k + 8]
                                if re.search(r"\b(?:self|order|rec|record)\.[a-z_]\w*\s*=(?!=)", x)), "")
                    if not nxt:
                        continue
                    reset = re.search(r"\.([a-z_]\w*)\s*=", nxt).group(1)
                    if any(reset in _fields_written(ix, model, c) for c in later):
                        continue
                    # 'the same value is written, no reset' misses a clear to False on the way: name the places
                    # that clear it
                    clears = ""
                    from .project import find_source
                    src = find_source(os.path.dirname(path))
                    if src:
                        g = subprocess.run(["git", "-C", src, "grep", "-n", "-E", rf"\.{m.group(1)} = False|['\"]{m.group(1)}['\"]: False",
                                            "--", "addons", "odoo/addons"], capture_output=True, text=True)
                        hits = [x.split(":", 2) for x in g.stdout.splitlines() if "/tests/" not in x][:2]
                        clears = ("; it is also set to False on the way (" + ", ".join(f"{f}:{n}" for f, n, _x in hits)
                                  + "), and the override sees that change first") if hits else ""
                    out.append((node.lineno, "WARN", "reacting-write", f"{meth}() writes {m.group(1)}{clears}, and "
                                f"{h['module']}'s write() reacts to it ({_rp(h['file'])}:{s + k}: "
                                f"{nxt[:70]}). Calling it here runs that too: check it keeps what the issue says must "
                                "stay. Odoo's way: pass a context flag with the call and let that override skip its "
                                "reaction when the flag is set"))
                    break
            if len(out) >= 2:
                return out
    return out


# ── dropped hook call (a deleted code path whose hook another module overrides: that module's behaviour silently
# stops) ──
def check_dropped_hook_call(ix, path, lines, added, tree, old):
    from .verify_module import _class_models
    if not old or not added:
        return []
    new_calls = set(re.findall(r"\bself\.(_[a-z]\w+)\(", "\n".join(lines)))
    gone = set(re.findall(r"\bself\.(_[a-z]\w+)\(", old)) - new_calls
    if not gone:
        return []
    own = os.path.basename(os.path.dirname(os.path.dirname(path)))
    out = []
    for _cls, model in _class_models(tree):
        for name in sorted(gone):
            mods = sorted({h["module"] for h in member_hits(ix, model, name)[0] if h["kind"] == "method"} - {own})
            if mods:
                out.append((min(added), "WARN", "dropped-hook-call", f"your diff removes the call to {name}(), which "
                            f"{', '.join(mods[:3])} override(s): their behaviour on this path stops. Keep the call (fix "
                            "around it), or say why those modules must no longer run here"))
        if out:
            break
    return out[:2]


# ── mistakes found in review of AI-written modules (a default_ field name on a document, a view domain on parent.
# outside a sub-list, dates and a duration kept in sync one way only) ──
def _field_call(node):
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and \
        isinstance(node.func.value, ast.Name) and node.func.value.id == "fields"


def _class_fields(cls):
    return {t.id: st.value for st in cls.body if isinstance(st, ast.Assign) and _field_call(st.value)
            for t in st.targets if isinstance(t, ast.Name)}


def _kw(call, name):
    v = next((k.value for k in call.keywords if k.arg == name), None)
    return v.value if isinstance(v, ast.Constant) else v


def _cite(src, rel, pattern):
    """rel:line of the first line matching pattern in this checkout (core example in a message), else rel."""
    try:
        for n, t in enumerate(open(os.path.join(src, rel), encoding="utf-8"), 1):
            if re.search(pattern, t):
                return f"{rel}:{n}"
    except OSError:
        pass
    return rel


def check_default_prefix(ix, added, tree):
    """default_<x> on a document model: default_get reads the context key default_<field> (odoo/orm/models.py
    default_get), so `default_warehouse_id` reads as 'the default of warehouse_id'. Core keeps default_ names for
    configuration records (journal, pos.config, activity type) that hold a default for OTHER records: only a model with
    the field itself, or a state / stage (a document), is flagged, in a new module, never a computed / related one.
    res.config.settings: verify_quality.settings_prefixes"""
    from .verify_module import _class_models
    out = []
    for cls, model in _class_models(tree):
        if not model or model == "res.config.settings":
            continue
        own = _class_fields(cls)
        has = lambda f: f in own or any(h["kind"] != "method" for h in member_hits(ix, model, f)[0])  # noqa: E731
        for name, call in own.items():
            line = call.lineno
            if line not in added or not name.startswith("default_") or _kw(call, "related") or _kw(call, "compute"):
                continue
            base = name[len("default_"):]
            if not (has(base) or has("state") or has("stage_id")):
                continue
            new = f"preferred_{base}" if has(base) else base
            out.append((line, "WARN", "default-prefix", f"{name} on {model}: Odoo reads a context key default_<field> as "
                        f"the default of <field>, so a context {{'default_{base}': ...}} fills {base}, never this field "
                        f"(only 'default_{name}' would). Rename it, e.g. {new}; default_ names belong in "
                        "res.config.settings (with default_model=) or on a configuration record"))
    return out


def check_parent_outside_lines(ix, path, lines, added):
    """`parent` is in a record's evaluation context only when it is a line edited inside its parent form
    (web/static/src/model/relational_model/record.js evalContext); the server does not check `parent.` paths
    (ir_ui_view.py _check_field_paths skips them), so the view installs and the dropdown fails when opened."""
    from .types import Types
    from .verify import SUBVIEW_PATH, SUBVIEWS, _on_a_line_model
    from .verify_traps import _tree
    root = _tree("\n".join(lines))
    if root is None:
        return []
    types, out = Types(ix), []
    for rec in (e for e in root.iter() if e.tag == "record" and e.attrib.get("model") == "ir.ui.view"):
        flds = {f.attrib.get("name"): f for f in rec.children if f.tag == "field"}
        model, arch = flds.get("model") and flds["model"].text.strip(), flds.get("arch")
        if not model or arch is None:
            continue
        # a standalone view of a model some one2many holds can be that one2many's sub-view (form_view_ref)
        if ix.q("""select 1 from members where code like '%One2many(%' and (code like ? or code like ?) limit 1""",
                (f"%'{model}'%", f'%"{model}"%')):
            continue

        def on_lines(el):
            """An inheritance spec reaching into a sub-view, or one we cannot place: treat as a line (quiet)."""
            if el.tag == "xpath":
                expr = el.attrib.get("expr", "")
                if SUBVIEW_PATH.search(expr):
                    return True
                m = re.search(r"field\[@name=['\"](\w+)['\"]\]\s*$", expr)
                name = m and m.group(1)
            elif el.tag == "field" and "position" in el.attrib:
                name = el.attrib.get("name")
            else:
                return False
            if not name:
                return False
            if el.attrib.get("position") == "inside" and types.comodel(model, name):
                return True
            return _on_a_line_model(ix, types, model, name) or not member_hits(ix, model, name)[0]

        def walk(el, sub):
            for k in el.children:
                ksub = sub or on_lines(k)
                if not ksub and k.line in added:
                    for attr, v in k.attrib.items():
                        m = re.search(r"\bparent\.(\w+)", v)
                        if m and not attr.startswith("t-"):
                            out.append((k.line, "ERROR", "parent-outside-lines", f"{attr}=\"{v[:60]}\" reads "
                                        f"parent.{m.group(1)}, but this <{k.tag}> is not inside a one2many / many2many "
                                        "sub-view (<field name=\"line_ids\"><list>...): `parent` only exists for a line "
                                        "edited in its parent form, so the view breaks when this is evaluated. Use the "
                                        f"record's own field ({m.group(1)})"))
                            break
                walk(k, ksub or (k.tag == "field" and any(c.tag in SUBVIEWS for c in k.children)))
        walk(arch, False)
    return out


ARITH = (ast.Add, ast.Sub)


def _sync_reads(expr, var):
    """Fields of `var` an arithmetic expression combines (date_start + days, (date_end - date_start).days)."""
    if not any(isinstance(n, ast.BinOp) and isinstance(n.op, ARITH) for n in ast.walk(expr)):
        return []
    return sorted({n.attr for n in ast.walk(expr) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
                   and n.value.id == var})


def _assigns(fn):
    """(target var, field, value) of every `x.field = value` in a method."""
    for n in ast.walk(fn):
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Attribute) \
                and isinstance(n.targets[0].value, ast.Name):
            yield n.targets[0].value.id, n.targets[0].attr, n.value, n.lineno


DATEISH = re.compile(r"date|start|end|stop|deadline|days|duration")
SYNC_TYPES = {"Date", "Datetime", "Integer", "Float"}


def check_one_way_sync(ix, added, tree):
    """Y computed (or onchange-set) from X +/- Z with no way back: the user edits Y and X / Z keep the old values.
    Odoo's way (calendar.event): stop computed from start + duration, duration from start + stop, both editable."""
    out = []
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        own = _class_fields(cls)
        meths = {f.name: f for f in cls.body if isinstance(f, ast.FunctionDef)}
        onchange = {}
        for f in meths.values():
            for d in f.decorator_list:
                if isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "onchange":
                    onchange[f.name] = {a.value for a in d.args if isinstance(a, ast.Constant)}
        watched = set().union(*onchange.values()) if onchange else set()

        def reads_back(x, y):
            """x follows y: x is computed from y (its body or its @api.depends, hr.work.entry computes duration in a
            helper), there is an onchange on y, or y has an inverse."""
            call = own.get(x)
            comp = call is not None and _kw(call, "compute")
            if isinstance(comp, str) and comp in meths and any(
                    (isinstance(n, ast.Attribute) and n.attr == y) or (isinstance(n, ast.Constant) and n.value == y)
                    for n in ast.walk(meths[comp])):
                return True
            return y in watched or (own.get(y) is not None and _kw(own[y], "inverse"))

        def editable(f):
            """A field the user can type in: plain, or computed / related with readonly=False or an inverse
            (l10n_be departure notice: a legal notice length computed read-only is no side of a triangle)."""
            call = own.get(f)
            if call is None:
                return True
            if _kw(call, "compute") or _kw(call, "related"):
                return _kw(call, "readonly") is False or bool(_kw(call, "inverse"))
            return _kw(call, "readonly") is not True

        def flag(line, y, srcs, how):
            # dates and numbers only (a list + list of attachments is no triangle); fields of a parent class: by name
            kinds = [own[f].func.attr for f in [y] + srcs if f in own]
            srcs = [s for s in srcs if editable(s)]
            if len(srcs) < 2 or line not in added or not DATEISH.search(" ".join([y] + srcs)) or any(reads_back(s, y) for s in srcs) \
                    or any(k not in SYNC_TYPES for k in kinds) or not ({"Date", "Datetime"} & set(kinds) or not kinds):
                return
            ex = _cite(ix.src, "addons/calendar/models/calendar_event.py", r"^\s+duration = fields\.") if ix else \
                "addons/calendar/models/calendar_event.py"
            out.append((line, "WARN", "one-way-sync", f"{y} is {how} from {' and '.join(srcs)}, but nothing updates "
                        f"{' or '.join(srcs)} when the user edits {y}: they disagree after that edit. Odoo's way: "
                        f"an inverse on {y} that writes {srcs[-1]} back, or compute each side from the other two "
                        f"(calendar.event: stop from start + duration, duration from start + stop, both "
                        f"readonly=False, {ex})"))

        for y, call in own.items():
            comp = _kw(call, "compute")
            if not (isinstance(comp, str) and comp in meths and _kw(call, "readonly") is False
                    and not _kw(call, "inverse")):
                continue
            for var, f, val, _ln in _assigns(meths[comp]):
                srcs = [s for s in _sync_reads(val, var) if s != y and s in own]
                if f == y and len(srcs) >= 2:
                    flag(call.lineno, y, srcs, "computed (editable, no inverse)")
                    break
        for name, fields_on in onchange.items():
            for var, y, val, ln in _assigns(meths[name]):
                srcs = [s for s in _sync_reads(val, var) if s != y and not s.startswith("_") and s not in ("env", "id")]
                if len(srcs) >= 2 and set(srcs) & fields_on and not (
                        own.get(y) is not None and (_kw(own[y], "inverse") or _kw(own[y], "compute"))):
                    flag(ln, y, srcs, f"set by @api.onchange in {name}()")
    return out


def _from_helper(fn, node):
    """Whether the dict looped over is a helper's result: `self._get_docs().items()`, or `docs.items()` after
    `docs = self._get_docs()`. A dict the method fills itself is keyed and filled by its own records."""
    if isinstance(node, ast.Name):
        values = [n.value for n in ast.walk(fn) if isinstance(n, ast.Assign)
                  for t in n.targets if isinstance(t, ast.Name) and t.id == node.id]
        return any(isinstance(v, ast.Call) and _from_helper(fn, v) for v in values)
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr.startswith("_")


def _own_case(ix, other, own, deps, cond):
    """The other module skips super() only for its OWN records or values: a field only it defines (repair_id on
    stock.move, rent_periodicity), or a string naming it ('xendit' in payment_xendit, 'appointment.type' in
    website_appointment). Odoo's dispatch idiom: everything else still reaches super(), so does this override."""
    known = {own} | set(deps)
    common = {p for m in known for p in m.split("_")}
    tokens = {p for p in other.split("_") if len(p) >= 4 and p not in common}
    if any(t in lit.lower() for lit in re.findall(r"""['"]([^'"]+)['"]""", cond) for t in tokens):
        return True
    for name in set(re.findall(r"\.([a-z_]\w*)\b(?!\s*\()", cond)):
        mods = {r[0] for r in ix.q("""select c.module from members m join classes c on c.id = m.class_id
                                       join active a using(root, module) where m.name = ? and m.kind != 'method'""", (name,))}
        if other in mods and not mods & known:
            return True
    return False


# ── conditional-super: what a helper in the other override's condition says ──

def _helper_facts(ix, name):
    """What a no-argument helper method returns, read from EVERY definition of that name in the index:
    ("values", {str}) when each one only returns string literals (`return []`, `res = super().m(); res.append('sdd');
    return res`), ("filter", ((field, {str}), ...)) when there is one, `return self.filtered_domain([(field, '=' /
    'in', literal), ...])` or `return self.filtered(lambda r: r.field == literal and ...)`: a non-empty result holds
    only records whose fields hold those literals. None for anything else."""
    import textwrap
    cache = ix.__dict__.setdefault("_helper_facts", {})
    if name not in cache:
        rows = ix.q("""select c.file, m.start, m.line, m.end from members m join classes c on c.id = m.class_id
                       join active a using(root, module) where m.name = ? and m.kind = 'method'""", (name,))
        got = []
        for f, start, line, end in rows:
            try:
                fn = ast.parse(textwrap.dedent(_hit_text({"file": f, "start": start, "line": line, "end": end})[1])).body[0]
            except (SyntaxError, IndexError):
                fn = None
            got.append(_returns_literals(fn) if isinstance(fn, ast.FunctionDef) and len(fn.args.args) == 1 else None)
            if not got[-1] and isinstance(fn, ast.FunctionDef) and _returns_models(fn):
                got[-1] = "values", frozenset(r[0] for r in ix.q("select distinct model from classes where model is not null"))
            got[-1] = got[-1] or (_filters_on(fn) if isinstance(fn, ast.FunctionDef) else None)
        if not got or None in got or len({g[0] for g in got}) != 1:
            cache[name] = None
        elif got[0][0] == "values":
            cache[name] = "values", frozenset().union(*(g[1] for g in got))
        else:                           # an override could widen the filter: only one definition, or all the same
            cache[name] = got[0] if all(g == got[0] for g in got) else None
    return cache[name]


def _returns_literals(fn):
    """("values", {str}) when the body builds and returns a list of string literals (on top of super()'s), else None."""
    body = _plain_body(fn)
    if not body or not isinstance(body[-1], ast.Return):
        return None
    local = {t.id for st in body for t in getattr(st, "targets", []) if isinstance(t, ast.Name)}
    vals = set()
    for st in body:
        if not isinstance(st, (ast.Assign, ast.AugAssign, ast.Expr, ast.Return)):
            return None
        for n in ast.walk(st):
            if isinstance(n, ast.Constant) and not isinstance(n.value, str) or isinstance(n, ast.Name) and \
                    n.id not in local | {"super"} or isinstance(n, ast.Attribute) and n.attr not in ("append", "extend", fn.name) \
                    or not isinstance(n, (ast.stmt, ast.Call, ast.Attribute, ast.Name, ast.Constant, ast.List, ast.Tuple,
                                          ast.Set, ast.Starred, ast.BinOp, ast.Add, ast.expr_context)):
                return None
            if isinstance(n, ast.Call) and n.args and getattr(n.func, "attr", "") == fn.name:
                return None                         # super().m(x): a parameter could steer it
            if isinstance(n, ast.Constant):
                vals.add(n.value)
    return "values", frozenset(vals)


def _filters_on(fn):
    """("filter", ((field, {str}), ...)) of `return self.filtered_domain([...])` / `return self.filtered(lambda r: ...)`."""
    body = _plain_body(fn)
    v = body[0].value if len(body) == 1 and isinstance(body[0], ast.Return) else None
    if not (isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute) and getattr(v.func.value, "id", "") == "self"
            and len(v.args) == 1 and not v.keywords):
        return None
    arg = v.args[0]
    got = []
    if v.func.attr == "filtered_domain" and isinstance(arg, ast.List) and all(isinstance(t, ast.Tuple) for t in arg.elts):
        for t in arg.elts:                          # no '|' / '!': the leaves are ANDed
            try:
                f, op, val = ast.literal_eval(t)
            except (ValueError, TypeError, SyntaxError):
                continue
            vals = [val] if op == "=" else val if op == "in" and isinstance(val, (list, tuple)) else None
            if isinstance(f, str) and "." not in f and vals and all(isinstance(x, str) for x in vals):
                got.append((f, frozenset(vals)))
    if v.func.attr == "filtered" and isinstance(arg, ast.Lambda) and len(arg.args.args) == 1:
        rec, b = arg.args.args[0].arg, arg.body
        for c in b.values if isinstance(b, ast.BoolOp) and isinstance(b.op, ast.And) else [b]:
            k = _compare_literals(c)
            if k and isinstance(c.left, ast.Attribute) and getattr(c.left.value, "id", "") == rec \
                    and isinstance(c.ops[0], (ast.Eq, ast.In)):
                got.append(k)
    return ("filter", tuple(got)) if got else None


def _split_supers(stmts, name):
    """The first of two sibling `if a: ... super(C, a).name(...)` / `if b: ... super(C, b).name(...)` where
    b = self - a (or a = self - b) is set in stmts: the two calls together cover every record of self."""
    rest = {}
    for st in stmts:
        if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name) \
                and isinstance(st.value, ast.BinOp) and isinstance(st.value.op, ast.Sub) \
                and getattr(st.value.left, "id", "") == "self" and isinstance(st.value.right, ast.Name):
            rest[st.targets[0].id] = st.value.right.id
    def on(st):
        if isinstance(st, ast.If) and isinstance(st.test, ast.Name) and not st.orelse:
            for n in ast.walk(ast.Module(body=st.body, type_ignores=[])):
                if _is_super(n, name) and len(n.func.value.args) == 2 and getattr(n.func.value.args[1], "id", "") == st.test.id:
                    return st.test.id
        return None
    ifs = [(st, on(st)) for st in stmts if on(st)]
    return {a for i, (a, x) in enumerate(ifs) for b, y in ifs[i + 1:] if rest.get(y) == x or rest.get(x) == y}


def _module_dir(f):
    d = os.path.dirname(f)
    while d != os.path.dirname(d) and not os.path.exists(os.path.join(d, "__manifest__.py")):
        d = os.path.dirname(d)
    return d if d != os.path.dirname(d) else None


def _own_context(ix, other, cond):
    """The other override skips super() only under a context key that no module but it (or one built on it) ever
    names: account_reports' `not self.env.context.get('show_more_partner_info')`. That call is its own report's."""
    try:
        own = _Logic([], {}, {}).dnf(ast.parse(cond, mode="eval").body, truth=False)
    except SyntaxError:
        return False
    key = re.compile(r"""context(?:\.get\(|\[)\s*['"](\w+)['"]""")
    keys = [{k for a in alt if a[2] and (a[1] is None or a[1] - {None, False, ""}) for k in key.findall(a[0])}
            for alt in own or []]
    if not keys or not all(keys):
        return False
    cache = ix.__dict__.setdefault("_context_key_mods", {})
    for k in set().union(*keys):
        if k not in cache:
            r = subprocess.run(["grep", "-rlw", "--include=*.py", "--include=*.xml", "--include=*.js", k, *ix.roots],
                               capture_output=True, text=True)
            cache[k] = {os.path.basename(d) for d in map(_module_dir, r.stdout.split()) if d}
    built_on = lambda m: m == other or other in _all_deps(ix, m)  # noqa: E731
    return all(any(all(built_on(m) for m in cache[k]) and cache[k] for k in ks) for ks in keys)


def _inline_helpers(ix, cond):
    """cond with each `self._helper()` replaced by its one-line body when the index has exactly one definition of
    that name, `return <expression over self>` (sale's `_in_sale_scope`: self.env.context.get('in_sales_app'))."""
    try:
        tree = ast.parse(cond, mode="eval")
    except SyntaxError:
        return cond
    import textwrap

    class Sub(ast.NodeTransformer):
        def visit_Call(self, n):
            self.generic_visit(n)
            if not (isinstance(n.func, ast.Attribute) and getattr(n.func.value, "id", "") == "self" and not n.args
                    and not n.keywords):
                return n
            rows = ix.q("""select c.file, m.start, m.line, m.end from members m join classes c on c.id = m.class_id
                           join active a using(root, module) where m.name = ? and m.kind = 'method'""", (n.func.attr,))
            if len(rows) != 1:
                return n
            f, start, line, end = rows[0]
            try:
                fn = ast.parse(textwrap.dedent(_hit_text({"file": f, "start": start, "line": line, "end": end})[1])).body[0]
            except (SyntaxError, IndexError):
                return n
            body = _plain_body(fn) if isinstance(fn, ast.FunctionDef) and len(fn.args.args) == 1 else []
            if len(body) == 1 and isinstance(body[0], ast.Return) and body[0].value is not None and all(
                    x.id == "self" for x in ast.walk(body[0].value) if isinstance(x, ast.Name)) \
                    and not any(isinstance(x, (ast.Lambda, ast.NamedExpr)) for x in ast.walk(body[0].value)):
                return body[0].value
            return n
    return ast.unparse(Sub().visit(tree))


def _empty_like_base(ix, model, name, cond):
    """The other override skips super() only on an empty recordset (timer's `if not self: return True` in unlink),
    and the framework's own method starts with that same `if not self: return`: an empty call is a no-op anyway."""
    try:
        own = _Logic([], {}, {}).dnf(ast.parse(cond, mode="eval").body, truth=False)
    except SyntaxError:
        return False
    if not own or not all(("self", None, False) in alt for alt in own):
        return False
    import textwrap
    for h in member_hits(ix, model, name)[0]:
        if h["module"] == FRAMEWORK and h["kind"] == "method":
            try:
                fn = ast.parse(textwrap.dedent(_hit_text(h)[1])).body[0]
            except (SyntaxError, IndexError):
                return False
            first = _plain_body(fn)[:1] if isinstance(fn, ast.FunctionDef) else []
            return bool(first) and isinstance(first[0], ast.If) and ast.unparse(first[0].test) == "not self" \
                and isinstance(first[0].body[0], ast.Return)
    return False


def _family_field(ix, other, own, deps, cond):
    """Every case where the other override skips super() needs a field set that only the other module or a module
    it builds on defines, none of them known to this one (website_sale_subscription: `not self.recurring_invoice`,
    recurring_invoice from sale_subscription): records of a feature this module never handles. Only asked when this
    override always calls super() (two overrides that each dispatch on their own field, like l10n_in_sale_stock's
    sale_line_id and l10n_in_purchase_stock's purchase_line_id, can meet on one record: a dropship move)."""
    try:
        own_case = _Logic([], {}, {}).dnf(ast.parse(cond, mode="eval").body, truth=False)
    except SyntaxError:
        return False
    known = {own} | set(deps)
    family = {other} | _all_deps(ix, other)
    cache = ix.__dict__.setdefault("_field_mods", {})

    def ok(atom):
        names = re.findall(r"\bself\.([a-z_]\w*)\b(?!\s*\()", atom[0])
        if not atom[2] or atom[1] is not None and not atom[1] - {None, False, "", 0} or len(names) != 1:
            return False
        if names[0] not in cache:
            cache[names[0]] = {r[0] for r in ix.q("""select c.module from members m join classes c on c.id = m.class_id
                join active a using(root, module) where m.name = ? and m.kind != 'method'""", (names[0],))}
        mods = cache[names[0]]
        return bool(mods) and mods <= family and not mods & known
    return bool(own_case) and all(any(ok(a) for a in alt) for alt in own_case)


def _returns_models(fn):
    """`return [*_children('account.edi.xml.cii'), ...]` where the nested _children walks a registry model's
    _inherit_children (account_edi_ubl_cii _get_ubl_cii_importable_models): every value is a model name."""
    body = [st for st in _plain_body(fn) if not isinstance(st, ast.FunctionDef)]
    nested = {st.name for st in fn.body if isinstance(st, ast.FunctionDef)
              and any(getattr(n, "attr", "") == "_inherit_children" for n in ast.walk(st))}
    v = body[0].value if len(body) == 1 and isinstance(body[0], ast.Return) else None
    return isinstance(v, ast.List) and bool(v.elts) and all(
        isinstance(e, ast.Starred) and isinstance(e.value, ast.Call) and getattr(e.value.func, "id", "") in nested
        and len(e.value.args) == 1 and isinstance(e.value.args[0], ast.Constant) for e in v.elts)


# ── maybe-unbound: what else a fact at the read says ──

def _walrus_name(t, stores, parents):
    """`if w := expr:` tests w: the name, when that is its only binding (account portal.py `if access_token :=
    kw.get('token'):` sets token_data, read under a later `if access_token:`)."""
    if isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not):
        return ast.UnaryOp(op=ast.Not(), operand=_walrus_name(t.operand, stores, parents))
    if isinstance(t, ast.NamedExpr) and len(stores.get(t.target.id, [])) == 1 and not _aug(t.target.id, parents):
        return ast.Name(id=t.target.id, ctx=ast.Load())
    return t


def _aug(name, parents):
    """`name += x` somewhere in the function (not in the stores: it rebinds without a new name)."""
    return any(isinstance(n, ast.AugAssign) and getattr(n.target, "id", "") == name for n in parents)


def _single_value(name, stores, parents):
    """The value of a local's only binding when that is a plain `name = value`, else None."""
    st = stores.get(name, [])
    par = parents.get(st[0]) if len(st) == 1 and not _aug(name, parents) else None
    return par.value if isinstance(par, ast.Assign) and len(par.targets) == 1 and par.targets[0] is st[0] else None


def _nonempty_sources(it, stores, parents, depth=0):
    """What a loop that runs proves non-empty besides its iterable: `for c, l in by_company.items()` with
    `by_company = leaves.grouped('company_id')` proves leaves (l10n_fr_hr_holidays hr_leave.py)."""
    out = []
    while depth < 6:
        depth += 1
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Attribute) and it.func.attr in (
                "items", "keys", "values", "grouped", "filtered", "filtered_domain", "mapped", "sorted"):
            it = it.func.value
        elif isinstance(it, ast.Name) and _single_value(it.id, stores, parents) is not None:
            it = _single_value(it.id, stores, parents)
        else:
            break
        out.append(it)
    return out


def _alias_facts(facts, stores, parents):
    """`if is_weekly_flexible:` with `is_weekly_flexible = is_flexible and has_cap` (hr_attendance.py) also says
    is_flexible, when every name in that value is bound once (it cannot change in between)."""
    out = []
    for t, val in facts:
        v = _single_value(t.id, stores, parents) if isinstance(t, ast.Name) else None
        if v is not None and all(len(stores.get(n.id, [])) <= 1 and not _aug(n.id, parents)
                                 for n in ast.walk(v) if isinstance(n, ast.Name)) \
                and not any(isinstance(n, (ast.Call, ast.NamedExpr)) for n in ast.walk(v)):
            out += _facts(v, val, [])
    return out


def _truth(e):
    """The truth of a literal value (`{}`, `[]`, `None`, `True`, `dict()`), else None."""
    if isinstance(e, ast.Constant):
        return bool(e.value)
    if isinstance(e, ast.Dict):
        return bool(e.keys)
    if isinstance(e, (ast.List, ast.Tuple, ast.Set)):
        return bool(e.elts) or None if any(isinstance(x, ast.Starred) for x in e.elts) else bool(e.elts)
    if isinstance(e, ast.Call) and getattr(e.func, "id", "") in ("dict", "list", "set", "tuple") and not e.args \
            and not e.keywords:
        return False
    return None


def _inside(node, block, parents):
    """node is one of block's statements, or nested in one when block never leaves early (no return / raise /
    break / continue in it): the whole block ran whenever node did."""
    if node in block:
        return True
    if any(isinstance(n, (ast.Return, ast.Raise, ast.Break, ast.Continue)) for st in block for n in ast.walk(st)):
        return False
    while node in parents:
        node = parents[node]
        if node in block:
            return True
    return False


def _witness(parents, sts, name, facts, stores, args):
    """A witness set beside the value, every other binding of it a literal of the opposite truth, and the read under
    the witness's truth: the branch ran. ubl_20 `epd_tax_to_discount = {}`, then the branch sets it with the value,
    read under `if epd_tax_to_discount:`; fec export `unaffected_earnings_line = True`, the branch sets it False
    beside the value, read under `not unaffected_earnings_line and ...`."""
    blocks = [b for b in (_block_of(parents, s) for s in sts) if b]
    for t, val in facts:
        # `w == 'up'` false, every other binding is `w = 'up'` (hw_posbox_homepage homepage.py 18: the else sets
        # wired = 'up', ssid is read under `elif ssid:` after `if wired == 'up':`)
        lit = None
        if isinstance(t, ast.Compare) and len(t.ops) == 1 and isinstance(t.ops[0], ast.Eq) and not val \
                and isinstance(t.comparators[0], ast.Constant):
            t, lit = t.left, ast.dump(t.comparators[0])
        if not isinstance(t, ast.Name) or t.id == name or t.id in args or _aug(t.id, parents):
            continue
        binds = []
        for n in stores.get(t.id, []):
            a = parents.get(n)
            while isinstance(a, (ast.Tuple, ast.List, ast.Starred)):
                a = parents.get(a)
            binds.append(a)
        # a binding beside the value may unpack (l10n_ke_edi_oscu_pos pos_order.py: `error, data, _date = ...`)
        beside = [a for a in binds if isinstance(a, ast.Assign) and any(_inside(a, b, parents) for b in blocks)]
        if not binds or any(not (isinstance(a, ast.Assign) and len(a.targets) == 1 and isinstance(a.targets[0], ast.Name))
                            for a in binds if a not in beside):
            continue
        if beside and all((ast.dump(a.value) == lit) if lit else (_truth(a.value) is not None and _truth(a.value) != val)
                          for a in binds if a not in beside):
            return True
    return False


_FILLS = ("append", "add", "update", "extend", "setdefault", "insert")


def _truthy_name(t, val):
    """The local a true test proves non-empty: `w`, `w.get(k)`, `w[k]`, `k in w`, `len(w)`, `w == 3`, `x := w.get(k)`."""
    if isinstance(t, ast.NamedExpr):
        return _truthy_name(t.value, val)
    if not val:
        return None
    if isinstance(t, ast.Call) and isinstance(t.func, ast.Attribute) and t.func.attr == "get" \
            and isinstance(t.func.value, ast.Name):
        return t.func.value.id
    if isinstance(t, ast.Call) and getattr(t.func, "id", "") in ("len", "bool") and len(t.args) == 1:
        t = t.args[0]
    if isinstance(t, ast.Subscript):
        t = t.value
    if isinstance(t, ast.Compare) and len(t.ops) == 1:
        if isinstance(t.ops[0], ast.In):
            t = t.comparators[0]
        elif isinstance(t.ops[0], (ast.Eq, ast.Gt, ast.GtE)) and isinstance(t.comparators[0], ast.Constant) \
                and isinstance(t.comparators[0].value, (int, float)) and t.comparators[0].value > 0:
            t = t.left
    return t.id if isinstance(t, ast.Name) else None


def _empty_value(e):
    """A value that is empty / false: a falsy literal, `self.env['m']` or `x.browse()` (an empty recordset)."""
    if _truth(e) is False:
        return True
    if isinstance(e, ast.Subscript) and isinstance(e.value, ast.Attribute) and e.value.attr == "env":
        return True
    return isinstance(e, ast.Call) and getattr(e.func, "attr", "") == "browse" and not e.args and not e.keywords


def _filled_witness(parents, sts, name, facts, args):
    """A container / counter that starts empty and is only filled (assigned, `|=`, `+=`, `w[k] =`, w.append(...)) in
    the branch that sets name, read under a test that it is non-empty: the branch ran. website controllers main.py
    sitemap `pages = 0`, `pages += 1` beside last_sitemap, read under `elif pages == 1`; stock_picking.py write
    `moves_to_sync_final_location |= ...` beside picking_type; mail_thread.py `bounced_record, ... = False, False`;
    mrp_report_bom_structure.py `operations_planning = {}`, read under `operations_planning.get(operation)`."""
    blocks = [b for b in (_block_of(parents, s) for s in sts) if b]
    for w in {_truthy_name(t, val) for t, val in facts} - {None, name} - set(args):
        empty_out = filled_in = False
        for n in parents:
            val = None
            if isinstance(n, ast.Assign):
                for tg in n.targets:
                    if isinstance(tg, ast.Name) and tg.id == w:
                        val = n.value
                    elif isinstance(tg, ast.Tuple) and isinstance(n.value, ast.Tuple) and len(tg.elts) == len(n.value.elts):
                        val = next((v for x, v in zip(tg.elts, n.value.elts) if getattr(x, "id", "") == w), val)
                    elif isinstance(tg, ast.Subscript) and getattr(tg.value, "id", "") == w:
                        val = tg                                    # w[k] = ...: a fill
                    elif isinstance(tg, (ast.Tuple, ast.List, ast.Starred)) and any(
                            isinstance(x, ast.Name) and x.id == w for x in ast.walk(tg)):
                        val = ast.Name(id="?", ctx=ast.Load())      # bound by unpacking: some value
            elif isinstance(n, (ast.AugAssign, ast.NamedExpr)) and getattr(n.target, "id", "") == w \
                    or isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in _FILLS \
                    and getattr(n.func.value, "id", "") == w:
                val = n
            elif isinstance(n, (ast.For, ast.With, ast.comprehension)) and any(
                    isinstance(x, ast.Name) and x.id == w for x in ast.walk(getattr(n, "target", n)) if x is not n):
                empty_out = None
            if val is None:
                continue
            stmt = n
            while stmt in parents and not isinstance(stmt, ast.stmt):
                stmt = parents[stmt]
            if any(_inside(stmt, b, parents) for b in blocks):
                filled_in = True
            elif isinstance(n, ast.Assign) and _empty_value(val) and empty_out is not None:
                empty_out = True
            else:
                empty_out = None
                break
        if empty_out and filled_in:
            return True
    return False


def _sentinel_loop(parents, sts, ld, stores):
    """`last = None` before a loop, `if v != last: last = v; name = ...` in it, name read later in the loop body: the
    first pass always enters (no field value is None; a many2one recordset never equals False), so every pass that
    reaches the read has set name (crm_lead.py _pls_get_naive_bayes_probabilities save_team_id, stock_account
    product.py `product = False`, `if move.product_id != product:`)."""
    for st in sts:
        stmt = st
        while stmt in parents and not isinstance(stmt, ast.stmt):
            stmt = parents[stmt]
        i = parents.get(stmt)
        if not (isinstance(i, ast.If) and stmt in i.body and isinstance(i.test, ast.Compare) and len(i.test.ops) == 1
                and isinstance(i.test.ops[0], ast.NotEq) and isinstance(i.test.comparators[0], ast.Name)):
            continue
        sent, e = i.test.comparators[0].id, i.test.left
        # the name is set before anything in the body can leave
        if any(isinstance(n, (ast.Return, ast.Raise, ast.Continue, ast.Break)) for x in i.body[:i.body.index(stmt)]
               for n in ast.walk(x)):
            continue
        # the if body sets the sentinel to the value tested, the last binding before the loop is the literal, nothing
        # else in the loop rebinds it (stock_account product.py _run_avco: two such loops, `product = False` before each)
        binds = [parents.get(n) for n in stores.get(sent, [])]
        ok = lambda c: isinstance(c, ast.Constant) and (c.value is None or c.value is False and isinstance(
            e, ast.Attribute) and e.attr.endswith("_id"))
        loop = parents.get(i)
        while loop is not None and not isinstance(loop, (ast.For, ast.While)):
            loop = parents.get(loop)
        if loop is None or not i.end_lineno < ld.lineno <= loop.end_lineno or not any(
                a in i.body and isinstance(a, ast.Assign) and ast.dump(a.value) == ast.dump(e) for a in binds):
            continue
        before = [a for a in binds if a.lineno < loop.lineno]
        last = max(before, key=lambda a: a.lineno) if before else None
        if not isinstance(last, ast.Assign) or len(last.targets) != 1 or not ok(last.value) \
                or any(loop.lineno <= a.lineno <= loop.end_lineno and a not in i.body for a in binds):
            continue
        # the read is in the same loop body, in a statement after the if
        cur = ld
        while cur in parents and parents[cur] is not loop:
            cur = parents[cur]
        if cur in loop.body and i in ast.walk(cur) or cur in loop.body and loop.body.index(cur) > loop.body.index(
                next(x for x in loop.body if any(n is i for n in ast.walk(x)))):
            return True
    return False


def _flag_facts(fn, facts, parents, ld):
    """`if c: ... else: w = False`, then a read under `if w:`: w true means the if body ran, so c held. web
    models.py search_panel_select_range (`if hierarchize and ...: def get_parent_id ... else: hierarchize = False`,
    read under `if hierarchize:`); hr_skills hr_individual_skill_mixin.py (`is_certificate = ...` under `if
    can_edit...:`, else False, read under `if is_certificate:`)."""
    out = []
    for t, val in facts:
        if not isinstance(t, ast.Name):
            continue
        binds = [n for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id == t.id and isinstance(n.ctx, ast.Store)
                 or isinstance(n, ast.AugAssign) and getattr(n.target, "id", "") == t.id]
        # (the test of w is made after the if: a check before it says nothing about the else)
        for j in (n for n in ast.walk(fn) if isinstance(n, ast.If) and n.orelse
                  and n.end_lineno < getattr(t, "lineno", 0) <= ld.lineno):
            last = j.orelse[-1]
            if not (isinstance(last, ast.Assign) and len(last.targets) == 1 and getattr(last.targets[0], "id", "") == t.id
                    and _truth(last.value) is (not val)):
                continue
            mine = {id(x) for st in j.body for x in ast.walk(st)} | {id(last.targets[0])}
            if any(j.lineno <= b.lineno <= ld.lineno and id(b) not in mine for b in binds):
                continue
            out += _facts(j.test, True, [])
    return out


def _any_guard(test, branch, ld, parents, facts, consts):
    """Set under `if any(P(v) for v in L):`, read in `for x in L:` where P(x) holds: that x made the any() true.
    event_event.py 20 _get_seats_availability: `if any(slot for (slot, _ticket) in slot_tickets):`, read under
    `if slot:` in `for slot, ticket in slot_tickets:`; l10n_th l10n_th_tax_invoice.py create (vals_list)."""
    if branch != "body" or not (isinstance(test, ast.Call) and getattr(test.func, "id", "") == "any" and len(test.args) == 1
                                and isinstance(test.args[0], ast.GeneratorExp) and len(test.args[0].generators) == 1
                                and not test.args[0].generators[0].ifs):
        return False
    gen = test.args[0]
    cur = ld
    while cur in parents:
        cur = parents[cur]
        if isinstance(cur, ast.For) and ast.dump(cur.iter) == ast.dump(gen.generators[0].iter):
            names = lambda t: [n.id for n in ast.walk(t) if isinstance(n, ast.Name)]
            a, b = names(gen.generators[0].target), names(cur.target)
            if len(a) != len(b):
                continue
            ren = dict(zip(a, b))

            class _R(ast.NodeTransformer):
                def visit_Name(self, n):
                    return ast.Name(id=ren.get(n.id, n.id), ctx=n.ctx)
            elt = _R().visit(ast.parse(ast.unparse(gen.elt), mode="eval").body)
            if _implied(elt, True, facts, consts):
                return True
    return False


# ── maybe-unbound: what field definitions, the function's own call sites and the tested values prove ──

def _renamed(e, ren):
    """A copy of expression e with its names renamed (ren: old -> new)."""
    e = ast.parse(ast.unparse(e), mode="eval").body
    for n in ast.walk(e):
        if isinstance(n, ast.Name):
            n.id = ren.get(n.id, n.id)
    return e


def _filtered_guard(test, branch, ld, parents, facts, consts, stores):
    """Set under `if w:` with `w = L.filtered(lambda r: P(r))`, read in `for x in L:` where P(x) holds: x is in w, so w
    was not empty (website_helpdesk_slides helpdesk.py _compute_website_top_channels: teams_without_channel)."""
    v = _single_value(test.id, stores, parents) if branch == "body" and isinstance(test, ast.Name) else None
    if not (isinstance(v, ast.Call) and getattr(v.func, "attr", "") == "filtered" and len(v.args) == 1
            and isinstance(v.args[0], ast.Lambda) and len(v.args[0].args.args) == 1):
        return False
    lam, cur = v.args[0], ld
    while cur in parents:
        cur = parents[cur]
        if isinstance(cur, ast.For) and isinstance(cur.target, ast.Name) \
                and ast.dump(cur.iter) == ast.dump(v.func.value):
            return _implied(_renamed(lam.body, {lam.args.args[0].arg: cur.target.id}), True, facts, consts)
    return False


_SAME_RECORDS = ("sudo", "with_context", "with_company", "with_user")


def _field_path(e):
    """(root, [f1, f2]) of `root.f1.f2` (a trailing .sudo() / .with_context(...) keeps the same records)."""
    while isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute) and e.func.attr in _SAME_RECORDS:
        e = e.func.value
    path = []
    while isinstance(e, ast.Attribute):
        path.insert(0, e.attr)
        e = e.value
    return e, path


def _subset_guard(test, branch, facts, stores, parents):
    """Set under `if w:` with `w = S.f1.f2`, read where `x.f1.f2` is not empty for x of `for x in S`: x is one of S, so
    S.f1.f2 holds those records too (stock_picking.py _compute_shipping_weight: `all_packages =
    self.move_line_ids.result_package_id.outermost_package_id.sudo()`, read in `for package in
    picking.move_line_ids.result_package_id.outermost_package_id` of `for picking in self`)."""
    v = _single_value(test.id, stores, parents) if branch == "body" and isinstance(test, ast.Name) else None
    src, path = _field_path(v) if v is not None else (None, [])
    for t, val in facts if path else ():
        r, tp = _field_path(t)
        binds = stores.get(getattr(r, "id", None), []) if val and tp == path and isinstance(r, ast.Name) else []
        loop = parents.get(binds[0]) if len(binds) == 1 else None
        if isinstance(loop, ast.For) and loop.target is binds[0] and ast.dump(loop.iter) == ast.dump(src):
            return True
    return False


def _call_site_facts(ld, fn, parents, stores):
    """The read is in a helper def of fn that fn only calls: what holds at EVERY call (its loops' iterables are not
    empty, its ifs' tests). sale_project sale_order_line.py _timesheet_service_generation: _can_create_project reads
    map_so_project_templates (set under `if so_line_new_project:`), and is only called in `for so_line in
    so_line_new_project.sorted(...)`."""
    h = next((st for st in fn.body if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))
              and any(n is ld for n in ast.walk(st))), None)
    if h is None or stores.get(h.name) != [h]:
        return []
    inside = {id(n) for n in ast.walk(h)}
    refs = [n for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id == h.name and id(n) not in inside]
    if not refs or any(not (isinstance(parents.get(n), ast.Call) and parents[n].func is n) for n in refs):
        return []
    common = None
    for n in refs:
        got, cur = [], n
        while cur in parents and cur is not fn:
            par = parents[cur]
            if par is not fn and isinstance(par, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                return []                               # called from another closure: runs some other time
            if isinstance(par, ast.If) and cur is not par.test:
                _facts(par.test, cur in par.body, got)
            if isinstance(par, ast.For) and cur in par.body:
                got += [(x, True) for x in [par.iter] + _nonempty_sources(par.iter, stores, parents)]
            cur = par
        keyed = {(ast.dump(t), v): (t, v) for t, v in got}
        common = keyed if common is None else {k: x for k, x in common.items() if k in keyed}
    return list((common or {}).values())


def _field_calls(ix, model, field):
    """The parsed `fields.X(...)` definitions of model.field over its whole chain (extensions too); None when one of
    them is a method or no plain call."""
    import textwrap
    from .verify_flow import _def_text
    out = []
    for h in member_hits(ix, model, field)[0]:
        code = _def_text(h.get("file", ""), h.get("start") or h.get("line") or 1, h.get("end") or h.get("line") or 1) \
            or h.get("code") or ""
        try:
            v = ast.parse(textwrap.dedent(code)).body[0].value
        except (SyntaxError, IndexError, AttributeError):
            return None
        if h["kind"] == "method" or not isinstance(v, ast.Call) or not isinstance(v.func, ast.Attribute):
            return None
        out.append(v)
    return out or None


def _required_value(ix, model, expr):
    """What `self.a.b` holds on a saved record when every step is a required many2one and the last a required
    many2one ("record") or a required selection (frozenset of its keys, every selection_add included); else None.
    hr_attendance hr_attendance_overtime_rule.py: ruleset_id (required) .rate_combination_mode (required, max / sum)."""
    chain = []
    while isinstance(expr, ast.Attribute):
        chain.insert(0, expr.attr)
        expr = expr.value
    if not chain or not isinstance(expr, ast.Name):
        return None
    for k, f in enumerate(chain):
        defs = _field_calls(ix, model, f)
        kinds = {d.func.attr for d in defs or ()}
        if not defs or len(kinds) != 1 or not any(_kw(d, "required") is True for d in defs) \
                or any(_kw(d, "required") is False or _kw(d, "related") or _kw(d, "compute") for d in defs):
            return None
        if kinds == {"Many2one"}:
            model = next((x.value for d in defs for x in d.args[:1] + [w.value for w in d.keywords
                                                                        if w.arg == "comodel_name"]
                          if isinstance(x, ast.Constant) and isinstance(x.value, str)), None)
            if model is None:
                return None
            if k == len(chain) - 1:
                return "record"
        elif kinds == {"Selection"} and k == len(chain) - 1:
            keys = set()
            for d in defs:
                for sel in d.args[:1] + [w.value for w in d.keywords if w.arg in ("selection", "selection_add")]:
                    if not isinstance(sel, (ast.List, ast.Tuple)) or not all(isinstance(p, ast.Tuple) and p.elts
                                                                             and isinstance(p.elts[0], ast.Constant)
                                                                             for p in sel.elts):
                        return None                     # a selection method: its values are not in the code
                    keys |= {p.elts[0].value for p in sel.elts}
            return frozenset(keys) or None
        else:
            return None
    return None


def _one_record(root, fn, parents, stores, facts):
    """root is a non-empty recordset of the method's model (so `root.f` reads a real value or raises): `self` after
    `self.ensure_one()` or a fact that self (or a filter of it) is not empty, or the target of `for r in self`."""
    is_self = lambda e: any(ast.unparse(x) == "self" for x in [e] + _nonempty_sources(e, stores, parents))  # noqa: E731
    if root.id == "self":
        return any(isinstance(st, ast.Expr) and isinstance(st.value, ast.Call) and ast.unparse(st.value.func) ==
                   "self.ensure_one" for st in fn.body) or any(v and is_self(t) for t, v in facts)
    binds = stores.get(root.id, [])
    return len(binds) == 1 and isinstance(parents.get(binds[0]), ast.For) and parents[binds[0]].target is binds[0] \
        and is_self(parents[binds[0]].iter)


def _root_name(e):
    """The name an attribute / subscript chain starts from (`self` of self.a.b)."""
    while isinstance(e, (ast.Attribute, ast.Subscript)):
        e = e.value
    return e


_TRUTHY_CALLS = ("filter", "map", "zip", "iter", "enumerate", "reversed")


def _always_true(t, ctx):
    """A test that cannot be false: `'f' in self` with f a field of the model (BaseModel.__contains__ of a str tests
    the field names: mrp_production.py write `if 'workorder_ids' in self:`), a local whose only value is an iterator
    object (`filter(...)`, mail_message.py) or a `json.dumps(...)` text (never empty, l10n_in_edi account_move.py),
    a required many2one / selection of a non-empty record outside compute / onchange methods (hr_leave_allocation.py
    `if self.employee_id:` after ensure_one)."""
    ix, model, fn, parents, stores, facts, live = ctx
    if isinstance(t, ast.Compare) and len(t.ops) == 1 and isinstance(t.ops[0], ast.In) \
            and isinstance(t.left, ast.Constant) and isinstance(t.left.value, str) \
            and isinstance(t.comparators[0], ast.Name) and t.comparators[0].id == "self":
        return bool(ix and model) and any(h["kind"] != "method" for h in member_hits(ix, model, t.left.value)[0])
    if isinstance(t, ast.Name):
        v = _single_value(t.id, stores, parents)
        return isinstance(v, ast.Call) and (getattr(v.func, "id", "") in _TRUTHY_CALLS
                                            or ast.unparse(v.func) == "json.dumps")
    if isinstance(t, ast.Attribute) and ix and model and live:
        root = _root_name(t)
        return isinstance(root, ast.Name) and _required_value(ix, model, t) is not None \
            and _one_record(root, fn, parents, stores, facts)
    return False


def _enumerated(guards, sts, ld, parents, facts, consts, fn, domain):
    """Sibling ifs (or an elif chain) of `X == 'a'` / `X in (...)` each set the name, and at the read X can only hold
    values they test: a fact `X in S` with S inside them (account_loans pyloan.py _get_day_count: inside `if method in
    {'A/A ISDA', 'A/A AFB'}`, `if method == 'A/A ISDA':` and `if method == 'A/A AFB':` both set year_days_dt2), or
    X a required selection whose every value they handle (domain(X))."""
    def stmt(n):
        while n in parents and not isinstance(n, ast.stmt):
            n = parents[n]
        return n
    by = {}
    for g, s in zip(guards, sts):
        i, b = g[0]
        lit = _compare_literals(i.test, consts)
        if b == "body" and lit and isinstance(i.test.ops[0], (ast.Eq, ast.In)) and stmt(s) in i.body:
            by.setdefault(ast.dump(i.test.left), {})[i] = lit[1]
    for key, ifs in by.items():
        roots, ok = set(), True
        for i in ifs:
            r = i
            while isinstance(parents.get(r), ast.If) and parents[r].orelse == [r]:
                r = parents[r]
                # an earlier link of the chain that neither sets the name nor leaves hides the later ones
                ok &= r in ifs or bool(r.body) and isinstance(r.body[-1], (ast.Return, ast.Raise, ast.Continue,
                                                                          ast.Break))
            roots.add(r)
        blk = _block_of(parents, next(iter(roots)))
        cur = ld
        while cur in parents and not any(cur is x for x in blk):
            cur = parents[cur]
        if not ok or not all(any(r is x for x in blk) for r in roots) or not any(cur is x for x in blk) \
                or blk.index(cur) <= max(blk.index(r) for r in roots):
            continue
        left = next(iter(ifs)).test.left
        base = left
        while isinstance(base, (ast.Attribute, ast.Subscript)):
            base = base.value
        lo = min(r.lineno for r in roots)
        # X keeps its value from the first if to the read
        if not isinstance(base, ast.Name) or any(
                (isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id == base.id
                 or isinstance(n, ast.AugAssign) and getattr(n.target, "id", "") == base.id)
                and lo <= n.lineno <= ld.lineno
                for n in ast.walk(fn)):
            continue
        covered = frozenset().union(*ifs.values())
        have = domain(left)
        if have is not None and have <= covered:
            return True
        # one elif chain of X == 'a' / X in (...) links, each setting the name, with no else: a dispatch over a closed
        # set of modes (calendar alarm interval days / hours / minutes, a mode parameter, the 4 invoice move types the
        # send flow lets through). Only a value that provably reaches it unhandled is a bug: a known selection with
        # a value the links miss (have above) still fires.
        if have is None and len(ifs) >= 2 and len(roots) == 1:
            last = next(iter(roots))
            while len(last.orelse) == 1 and isinstance(last.orelse[0], ast.If):
                last = last.orelse[0]
            if not last.orelse:
                return True
        for f, val in facts:
            h = _compare_literals(f, consts)
            if h and val == isinstance(f.ops[0], (ast.Eq, ast.In)) and ast.dump(f.left) == key and h[1] <= covered:
                return True
    return False


def _writes_other_model(ix, h, src, field, line, model):
    """Every `x.field = ...` on that line of the other definition writes records of a provably different model than
    this one (resource's res.company create: `company.resource_calendar_id.company_id = company.id` writes a
    resource.calendar): the field read here on this model's records is not the one it changes."""
    from .cmd_where import chain_models
    t = _CHANGE_TREES.get(h["file"])
    tgts = [x for n in ast.walk(t) if isinstance(n, (ast.Assign, ast.AugAssign)) and n.lineno <= line <= n.end_lineno
            for x in (n.targets if isinstance(n, ast.Assign) else [n.target])] if t else []
    recv = [x.value for x in tgts if isinstance(x, ast.Attribute) and x.attr == field]
    if not recv or len(recv) != sum(isinstance(x, ast.Attribute) for x in tgts if x.attr == field):
        return False
    types, mine = Types(ix), set(chain_models(ix, model))
    start, end = h.get("start") or h.get("line") or 1, h.get("end") or h.get("line") or 1
    roots = types.roots("\n".join(src[start - 1:end]), h.get("model") or model)
    got = [types.expr_model(ast.unparse(r), roots) for r in recv]
    return all(g and g not in mine for g in got)


def _field_method(tree, node, text):
    """The method holding node is a field's compute / inverse (named in compute= / inverse= in this file) or an
    @api.depends / @api.onchange method."""
    fns = [f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and any(n is node for n in ast.walk(f))]
    if not fns:
        return False
    fn = fns[-1]
    if any(isinstance(d, ast.Call) and getattr(d.func, "attr", "") in ("depends", "onchange", "depends_context")
           for d in fn.decorator_list):
        return True
    return bool(re.search(rf"""\b(?:compute|inverse)\s*=\s*['"]{fn.name}['"]""", text))


def _dict_key_model(types, helper, text, model):
    """The one model of the keys a helper's dict gets (`res[device.user_id] |= device` over self: res.users), when
    every subscript store of the returned dict uses a key Types resolves to that model. None when unknown."""
    rets = {n.value.id for n in ast.walk(helper) if isinstance(n, ast.Return) and isinstance(n.value, ast.Name)}
    if len(rets) != 1 or not model:
        return None
    name, roots, found = rets.pop(), types.roots(ast.get_source_segment(text, helper) or "", model), set()
    for n in ast.walk(helper):
        for t in (n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, ast.AugAssign) else []):
            if isinstance(t, ast.Subscript) and getattr(t.value, "id", "") == name:
                found.add(types.expr_model(ast.unparse(t.slice), roots))
    return found.pop() if len(found) == 1 else None


def _group_key_model(types, loop, x, model, roots):
    """In `for a, b in recs._read_group(domain, groupby=['taxes_id', ...], ...)`, the model of the target name x when
    it stands for a relational groupby field (positions follow groupby)."""
    call = loop.iter
    gb = next((k.value for k in call.keywords if k.arg == "groupby"), call.args[1] if len(call.args) > 1 else None)
    try:
        groups = ast.literal_eval(gb) if gb is not None else None
    except ValueError:
        return None
    elts = loop.target.elts if isinstance(loop.target, ast.Tuple) else []
    pos = next((i for i, e in enumerate(elts) if getattr(e, "id", None) == x), None)
    if not isinstance(groups, (list, tuple)) or pos is None or pos >= len(groups) or not isinstance(groups[pos], str):
        return None
    recv = types.expr_model(ast.unparse(call.func.value), roots or {"self": model})
    return types.comodel(recv, groups[pos].split(":")[0]) if recv and "." not in groups[pos] else None


# ── conditional-super: two overrides that each claim a different kind of file ──
FILE_KINDS = {"image": re.compile(r"jpe?g|png|\bpdf\b|image/"), "json": re.compile(r"json"), "xml": re.compile(r"xml")}


def _with_locals(text, fn):
    """text plus the right-hand sides that set the names it uses inside fn (`tree = file_data['xml_tree']`)."""
    used = set(re.findall(r"\b\w+\b", text))
    return text + "\n" + "\n".join(ast.unparse(n.value) for n in ast.walk(fn) if isinstance(n, ast.Assign) and any(
        isinstance(x, ast.Name) and x.id in used for t in n.targets for x in ast.walk(t))
        or isinstance(n, ast.NamedExpr) and n.target.id in used)


def _file_kind(text):
    kinds = {k for k, rx in FILE_KINDS.items() if rx.search(text)}
    return kinds.pop() if len(kinds) == 1 else None


def _kind_dispatch(cond, df, fn):
    """The other override keeps to itself one kind of file (account_invoice_extract: `'jpeg' in
    file_data['mimetype']`, the OCR's images; l10n_ke_edi_oscu: its eTIMS JSON) and this one acts only on another kind
    (the PINT / UBL overrides: `file_data['xml_tree'] is not None`): no file is both, the order changes nothing."""
    theirs = _file_kind(_with_locals(cond, df))
    mine = [ast.unparse(n.test) for n in fn.body if isinstance(n, ast.If)
            and any(isinstance(r, ast.Return) for st in n.body for r in ast.walk(st))
            and not any(_is_super(c, fn.name) for c in ast.walk(n))]
    mk = {_file_kind(_with_locals(t, fn)) for t in mine}
    return bool(theirs and mine) and None not in mk and theirs not in mk


def _loops_only_on(cond, fn):
    """The other override skips super() only when self.F is empty (helpdesk_account's reverse_moves: `if not
    self.move_ids:` opens a blank refund form) and this override, besides calling super(), only loops over self.F
    (l10n_mx_edi / l10n_hu_edi / l10n_tw_edi_ecpay / l10n_vn_edi_viettel reverse_moves): on an empty F it does nothing."""
    m = re.fullmatch(r"\s*self\.(\w+)\s*", cond)
    if not m:
        return False
    names = {f"self.{m.group(1)}"}

    def on_f(e):
        while isinstance(e, (ast.Call, ast.Attribute, ast.Subscript)):
            if ast.unparse(e) in names:
                return True
            e = e.func if isinstance(e, ast.Call) else e.value
        return ast.unparse(e) in names

    def ok(st):
        if isinstance(st, ast.Return) or isinstance(st, (ast.Expr, ast.Assign)) and (
                any(_is_super(n, fn.name) for n in ast.walk(st)) or ast.unparse(st) == "self.ensure_one()"):
            return True
        if isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant):
            return True                               # a docstring
        if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name) and on_f(st.value):
            names.add(st.targets[0].id)               # moves = self.move_ids
            return True
        if isinstance(st, ast.For):
            return on_f(st.iter)
        if isinstance(st, ast.If):
            return not any(isinstance(n, ast.Call) for n in ast.walk(st.test)) and all(map(ok, st.body + st.orelse))
        return False
    return any(_is_super(n, fn.name) for n in ast.walk(fn)) and all(map(ok, fn.body))


def _absorbing(df, fn):
    """The other override, where it skips super(), returns the absorbing value of this one: False under an AND-style
    predicate (website_sale_subscription's `_is_reorder_allowed`: return False for recurring lines, and website_event_sale
    returns `not self.event_id and super()...`), True under an OR-style one (website_sale's `_can_return_content`
    returns True for donation images, point_of_sale returns True or super()). Either order gives the same answer."""
    rets = [r for r in ast.walk(df) if isinstance(r, ast.Return) and not any(_is_super(n, fn.name) for n in ast.walk(r))]
    vals = {r.value.value if isinstance(r.value, ast.Constant) and isinstance(r.value.value, bool) else None for r in rets}
    if len(vals) != 1 or None in vals:
        return False
    v = vals.pop()
    op = ast.And if v is False else ast.Or

    def ret_ok(e):
        return isinstance(e, ast.Constant) and e.value is v or _is_super(e, fn.name) \
            or isinstance(e, ast.BoolOp) and isinstance(e.op, op) and any(_is_super(x, fn.name) for x in e.values)

    def ok(st):
        if isinstance(st, ast.Return):
            return st.value is not None and ret_ok(st.value)
        if isinstance(st, ast.If):
            return all(map(ok, st.body + st.orelse))
        if isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant):
            return True                               # a docstring
        return isinstance(st, ast.Assign) and all(isinstance(t, ast.Name) for t in st.targets)
    # nothing changed on the way: hr_holidays_attendance pops its private '_from_attendance' key from vals in the
    # test, so skipping it leaves that key behind
    mut = {"pop", "update", "setdefault", "append", "extend", "remove", "clear", "write", "create", "unlink"}
    if any(isinstance(n, ast.Call) and getattr(n.func, "attr", "") in mut for n in ast.walk(fn)):
        return False
    return any(_is_super(n, fn.name) for n in ast.walk(fn)) and all(map(ok, fn.body))


@functools.lru_cache(maxsize=256)
def _parse_file(f):
    try:
        return ast.parse(open(f, encoding="utf-8", errors="ignore").read())
    except (OSError, SyntaxError, ValueError, TypeError):
        return None


def _inline_locals(cond, df):
    """cond with each local the other override sets once (`skip = self.env.context.get('skip_line_status_compute')`
    in sale_subscription's _compute_invoice_status) replaced by its value, so the context key / field shows."""
    one = {}
    for n in ast.walk(df):
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            one[n.targets[0].id] = None if n.targets[0].id in one else n.value
    one = {k: v for k, v in one.items() if v is not None}
    try:
        tree = ast.parse(cond, mode="eval")
    except SyntaxError:
        return cond

    class Sub(ast.NodeTransformer):
        def visit_Name(self, n):
            return one.get(n.id, n) if isinstance(n.ctx, ast.Load) else n
    return ast.unparse(Sub().visit(tree))

