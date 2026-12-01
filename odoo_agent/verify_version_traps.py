"""Tests: python3 tests/test_version_traps.py

Version traps: a form that is right in one Odoo version and wrong in the one the module targets (an agent writes
from memory of older, or newer, code). Every rule reads its evidence from THIS checkout, so it fires only on the
versions where the form is wrong, and its message gives the replacement of this version with a file:line of the
checkout.

  owl-export        import { X } from "@odoo/owl" that this checkout's lib/owl/owl.js does not export: OWL 3 on 20
                    has no useState / useRef / useExternalListener (proxy, signal.ref(), useListener), OWL 2 on 17-19
                    has no proxy / signal / useProps. X is undefined, the first call throws
  service-missing   useService("rpc") / env.services.user: no service of that name is registered here (18+: rpc and
                    user are plain imports, 19+: no company service). "Service rpc is not available" on start
  patch-args        patch(Target, "name", {...}): 17+ patch takes (target, extension), the old 3-argument form patches
                    nothing (the string is the extension) and this._super does not exist: use super.method()
  field-registry    registry.category("fields").add("x", MyComponent): 17+ field registry entries are objects
                    { component: MyComponent, ... } (18+ rejects the class at startup, 17 fails when it renders)
  legacy-require    odoo.define(..., require('web.core')): the legacy module names are gone (17+), the module never
                    loads; write an ES module (import ... from "@web/...")
  oe-chatter        <div class="oe_chatter"> in a form on 18+: only <chatter/> is compiled into the chatter, the
                    old div shows the message fields as plain fields
  tcall-text        <t t-call="x" title="Some text"/> on 19+: a plain t-call attribute is a Python expression, the
                    page fails to render; text needs title.translate="..." (or .f)
  invisible-domain  invisible="[('state', '=', 'done')]" (a domain list) on 17+: these attributes are Python
                    expressions now, a non-empty list is always true (the field is always hidden / readonly)
  button-icon       <button icon="edit"> on 17-19: icons there are fa-* / oi-* names, any other value is drawn as an
                    <img src="edit"> (a broken image)
  manifest-qweb     'qweb': [...] in the manifest or the web.assets_qweb bundle on 17+: neither is loaded any more,
                    the templates never reach the browser (put them in web.assets_backend)
  dead-override     def _name_search / fields_view_get / toggle_active on a model where the ORM of this version has no
                    such method: Odoo never calls it (the search / view / archive change does nothing)
  read-group-args   self._read_group(domain, ['amount:sum'], ['partner_id']) (the 16 order, fields then groupby):
                    17+ is _read_group(domain, groupby, aggregates) and returns tuples
  read-group-ui     def read_group override on 19+: the web client groups through formatted_read_group, so the
                    override no longer changes what a list / pivot shows (WARN)
  pass 2:
  xml-tag           <report .../> / <act_window .../> shortcuts: odoo/tools/convert.py of 17+ has no such element, the
                    data file fails the schema check and the install stops
  tour-steps        web_tour.tours entries with steps: [...] (17+ wants steps: () => [...]): the tour fails to start
  js-test           QUnit in static/tests on 18-19 (WARN: core writes Hoot *.test.js in web.assets_unit_tests)
  owl-this          20: props. / state. / env. without this. in a component template (static template = "x" or
                    xml`...`): OWL 3 renders with ctx = { this: component }, the bare name is undefined and it throws
  (bundles, Hoot / QUnit gone, tour step keys and OWL template directives: verify_version_traps_js, pass 3)
  test-helper       self.run_tour / self.phantom_js ...: a browser helper no odoo/tests class defines (start_tour /
                    browser_js are the ones here): AttributeError, the test errors
  route-auth        @http.route(auth='bearer') on 17, auth='force_guest' before 20, a typo: no _auth_method_<name> in this
                    checkout, every call to the route fails
  mail-template-mako ${object.name} in a mail.template record: 17+ renders inline_template {{ }} / QWeb, the text
                    is sent as is
  settings-module   module_x = fields.Boolean() on res.config.settings where no module x exists in this checkout (renamed
                    or gone: sale_coupon -> sale_loyalty ...): ticking the box installs nothing (ir.module.module._get
                    finds no record)
  cron-trigger-test cron.method_direct_trigger() in a TransactionCase on 19+: the job runs in a NEW cursor
                    (ir_cron._process_job), it does not see the test's records and the test reads stale values; core
                    wraps it in `with self.enter_registry_test_mode():` (20: registry_test_mode)
  settings-box      <div class="o_setting_box"> in a res.config.settings view with no <setting> in the file on 17+:
                    the old layout renders but the Settings search never finds these boxes (WARN)
  field params (in verify_framework): group_operator= on 18-19 (WARN deprecated, aggregator=), gone on 20 (ERROR:
                    ignored, the column has no total); read from fields.py's own deprecation warnings
"""
import ast
import difflib
import functools
import glob
import os
import re
import subprocess


def _read(path):
    try:
        return open(path, encoding="utf-8", errors="ignore").read()
    except OSError:
        return ""


def _cite(src, rels, pattern):
    """'rel/path.py:123' of the first line matching pattern in the first of rels (globs) that has one, else None."""
    for rel in [rels] if isinstance(rels, str) else rels:
        for f in sorted(glob.glob(os.path.join(src, rel), recursive=True)):
            for no, line in enumerate(_read(f).split("\n"), 1):
                if re.search(pattern, line):
                    return f"{os.path.relpath(f, src)}:{no}"
    return None


@functools.lru_cache(maxsize=None)
def _example_call(src, name):
    """'addons/web/static/src/x.js:12': the first core web client line that calls name( (proxy, signal.ref, useState), the
    form a version's own code uses; not the OWL library, the owl2 compatibility layer or tests. None when no call."""
    if not re.fullmatch(r"[A-Za-z_][\w.]*", name or ""):
        return None
    for f in sorted(glob.glob(os.path.join(src, "addons", "web", "static", "src", "**", "*.js"), recursive=True)):
        if re.search(r"/(owl2|lib|tests?)/", f):
            continue
        for no, line in enumerate(_read(f).split("\n"), 1):
            if re.search(rf"(?<![\w.]){re.escape(name)}\(", line) and not line.lstrip().startswith(("//", "*", "import")):
                return f"{os.path.relpath(f, src)}:{no}"
    return None


ORM = ["odoo/orm/models.py", "odoo/models.py"]


# ── facts of one checkout (cached: one process checks many files) ──
@functools.lru_cache(maxsize=None)
def owl_exports(src):
    """Names @odoo/owl exports here: owl 3 (20) lists them in __export(index_exports, {...}), owl 2 sets exports.X."""
    text = _read(os.path.join(src, "addons", "web", "static", "lib", "owl", "owl.js"))
    m = re.search(r"__export\(index_exports, \{(.*?)\}\);", text, re.S)
    names = set(re.findall(r"^\s+(\w+): \(\) =>", m.group(1), re.M)) if m else set(re.findall(r"^\s*exports\.(\w+) = ", text, re.M))
    # 20: the OWL 2 compatibility layer puts some OWL 2 hooks back on the owl object (useEnv, useComponent ...)
    layer = _read(os.path.join(src, "addons", "web", "static", "src", "owl2", "owl3_compatibility_layer.js"))
    return frozenset(names | set(re.findall(r"^owl\.(\w+) = ", layer, re.M)))


@functools.lru_cache(maxsize=None)
def services(src):
    dirs = [d for d in glob.glob(os.path.join(src, "addons", "*", "static", "src"))
            + glob.glob(os.path.join(src, "odoo", "addons", "*", "static", "src")) + glob.glob(os.path.join(src, "enterprise*"))]
    r = subprocess.run(["grep", "-rhoE", "--include=*.js", r"""(category\(["']services["']\)|[sS]erviceRegistry|services)\.add\(\s*["'][A-Za-z0-9_.]+["']""", *dirs],
                       capture_output=True, text=True)
    return frozenset(m.group(1) for m in re.finditer(r"""["']([\w.]+)["']$""", r.stdout, re.M))


@functools.lru_cache(maxsize=None)
def legacy_modules(src):
    """Names core still defines with odoo.define (17+: only a handful)."""
    r = subprocess.run(["grep", "-rhoE", "--include=*.js", r"""odoo\.define\(\s*["'][^"']+["']""", os.path.join(src, "addons")],
                       capture_output=True, text=True)
    return frozenset(re.findall(r"""["']([^"']+)["']""", r.stdout))


@functools.lru_cache(maxsize=None)
def fact(src, key):
    """One cite per rule: where this checkout shows the new form (None = the old form is still right here)."""
    w = "addons/web/static/src/"
    if key == "patch2":
        return _cite(src, w + "core/utils/patch.js", r"^export function patch\(\s*\w+\s*,\s*\w+\s*\)")
    if key == "field-object":
        return _cite(src, w + "views/fields/char/char_field.js", r"""category\(["']fields["']\)\.add\(["']char["'],\s*charField\)""")
    if key == "chatter-tag":
        f = _cite(src, "addons/mail/static/src/**/form_compiler.js", r"""selector:\s*["']chatter["']""")
        return f if f and not _cite(src, "addons/mail/static/src/**/form_compiler.js", r"oe_chatter") else None
    if key == "expressions":
        return _cite(src, "odoo/addons/base/models/ir_ui_view.py", r'Since 17\.0, the "attrs" and "states"')
    if key == "button-img":
        if os.path.exists(os.path.join(src, "addons", "web", "icons.py")):
            return None                                 # 20+: verify_icons.py owns icon names
        return _cite(src, w + "views/view_button/view_button.js", r"""icon\.tag = ["']img["']""")
    if key == "no-qweb-bundle":
        man = os.path.join(src, "addons", "web", "__manifest__.py")
        if not os.path.exists(man) or "web.assets_qweb" in _read(man):
            return None
        return _cite(src, "addons/web/__manifest__.py", r"""['"]web\.assets_backend['"]\s*:""")
    if key == "read-group-17":                       # 17+: (domain, groupby, aggregates), one line or one per argument
        cite = _cite(src, ORM, r"^\s+def _read_group\(")
        if cite:
            f, no = cite.rsplit(":", 1)
            sig = " ".join(_read(os.path.join(src, f)).split("\n")[int(no) - 1:int(no) + 5])
            return cite if re.search(r"\bdomain\b.*?\bgroupby\b.*?\baggregates\b", sig.split("->")[0]) else None
        return None
    if key == "formatted-read-group":
        return _cite(src, "addons/web/models/models.py", r"groups = self\.formatted_read_group\(")
    if key.startswith("def:"):
        return _cite(src, ORM + ["odoo/addons/base/models/ir_ui_view.py"], rf"^\s+def {key[4:]}\(")
    return None


# ── replacement tables (the right form of each version; used only when the checkout lacks the old name) ──
OWL_NEW = {     # OWL 2 name -> OWL 3 (Odoo 20) form, from odoo/upgrade_code/owl3-migration.py and core 20 usage
    "useState": 'proxy (import { proxy } from "@odoo/owl"; this.state = proxy({...}))',
    "reactive": 'proxy (import { proxy } from "@odoo/owl")',
    "useRef": 'signal.ref() (import { signal } from "@odoo/owl"; this.inputRef = signal.ref(), t-ref="this.inputRef")',
    "useExternalListener": 'useListener (import { useListener } from "@odoo/owl"; useListener(window, "click", handler))',
    "useChildSubEnv": "useSubEnv",
    "onRendered": "onPatched / onMounted",
}
OWL_OLD = {     # OWL 3 name -> OWL 2 (Odoo 17-19) form
    "proxy": 'useState (import { useState } from "@odoo/owl")',
    "signal": "useState for state, useRef for a t-ref",
    "useProps": "static props = {...} and this.props",
    "useListener": "useExternalListener",
    "computed": "a getter on the component",
    "effect": "useEffect",
    "types": "static props = { x: { type: String } }",
}
SERVICE_NEW = {
    "rpc": ('import { rpc } from "@web/core/network/rpc"; then await rpc("/my/route", params)', "core/network/rpc.js",
            r"^export (async )?function rpc|^export const rpc"),
    "user": ('import { user } from "@web/core/user"; user.userId, user.context, await user.hasGroup("base.group_user")',
             "core/user.js", r"^export const user\b"),
    "company": ('import { user } from "@web/core/user"; user.activeCompany, user.allowedCompanies', "core/user.js",
                r"get activeCompany\("),
}
DEAD = {        # method -> (the method this version calls instead, its def to cite)
    "_name_search": ("_search_display_name(self, operator, value) returning a domain (or set _rec_names_search = "
                     "['name', 'ref'])", "_search_display_name"),
    "fields_view_get": ("_get_view(self, view_id=None, view_type='form', **options) returning (arch, view)", "_get_view"),
    "toggle_active": ("action_archive / action_unarchive", "action_archive"),
}


# ── JS ──
def _is_class(src, text, name):
    """Is name a component class: defined in this file, or imported from a core file that exports it as a class
    (core also exports objects with capital names: PaymentTermLineIds = {...})."""
    if re.search(rf"^\s*(export\s+)?class\s+{name}\b", text, re.M):
        return True
    m = re.search(rf"""import\s*\{{[^}}]*\b{name}\b[^}}]*\}}\s*from\s*["']@(\w+)/([^"']+)["']""", text)
    if not m:
        return False
    for base in ("addons", os.path.join("odoo", "addons")):
        f = os.path.join(src, base, m.group(1), "static", "src", m.group(2) + ".js")
        if os.path.exists(f):
            return bool(re.search(rf"^export\s+class\s+{name}\b", _read(f), re.M))
    return False


IMPORT = re.compile(r"""import\s*\{([^}]*)\}\s*from\s*["']@odoo/owl["']""")


def check_js(src, path, lines, added, moddir, vfs):
    out = []
    text = re.sub(r"/\*.*?\*/", lambda c: "\n" * c.group(0).count("\n"), "\n".join(lines), flags=re.S)  # keep line numbers
    owl = owl_exports(src)
    for m in IMPORT.finditer(text):
        ln = text.count("\n", 0, m.start()) + 1
        if len(owl) < 20 or not set(range(ln, ln + m.group(0).count("\n") + 1)) & added:
            continue
        for item in re.sub(r"//[^\n]*|/\*.*?\*/", "", m.group(1), flags=re.S).split(","):
            name = re.split(r"\s+as\s+", item.strip())[0]
            if not name or name in owl:
                continue
            new = "proxy" in owl
            fix = (OWL_NEW if new else OWL_OLD).get(name)
            near = difflib.get_close_matches(name, sorted(owl), 3, 0.6)
            ex = _example_call(src, re.match(r"[\w.]*", fix or "").group(0))
            out.append((ln, "ERROR", "owl-export", f'"@odoo/owl" has no {name} in this Odoo (OWL {"3" if new else "2"}, '
                        f"addons/web/static/lib/owl/owl.js): it imports as undefined and the component throws when it "
                        f"starts. Use {fix or ('one of ' + ', '.join(near) if near else 'what core of this version uses: odoo-agent example ' + name)}"
                        + (f" (core does it at {ex})" if ex else "")))
    known = None
    for ln in sorted(added):
        code = lines[ln - 1] if ln <= len(lines) else ""
        for name in re.findall(r"""useService\(\s*["']([\w.]+)["']\s*\)|\benv\.services\.(\w+)""", code):
            name = name[0] or name[1]
            if known is None:
                own = "\n".join(_read(f) for f in glob.glob(os.path.join(moddir or "/nonexistent", "static", "**", "*.js"), recursive=True))
                own += "\n".join("\n".join(v) for k, v in (vfs or {}).items() if k.endswith(".js"))
                known = services(src) | set(re.findall(r"""\.add\(\s*["']([\w.]+)["']""", own))
            if len(known) < 20 or name in known:
                continue
            fix, rel, pat = SERVICE_NEW.get(name, (None, None, None))
            cite = _cite(src, "addons/web/static/src/" + rel, pat) if rel else None
            near = difflib.get_close_matches(name, sorted(known), 3, 0.6)
            out.append((ln, "ERROR", "service-missing", f'no service "{name}" is registered in this Odoo: the component '
                        f'fails to start ("Service {name} is not available"). '
                        + (f"Here it is a plain import: {fix} ({cite})" if fix and cite else
                           f"Services here close to it: {', '.join(near)}" if near else "Look it up: odoo-agent where --grep " + name)))
        if re.search(r"""\bpatch\(\s*[\w.$]+\s*,\s*["'`]""", code) and fact(src, "patch2"):
            out.append((ln, "ERROR", "patch-args", "patch(target, \"name\", {...}) is the 16 form: here patch takes "
                        f"(target, extension) ({fact(src, 'patch2')}), so the string is patched in and your methods are not. "
                        "Write patch(Target.prototype, { setup() { super.setup(...arguments); ... } }) (super., not this._super)"))
        m = re.search(r"""category\(\s*["']fields["']\s*\)\.add\(\s*["'][\w.]+["']\s*,\s*([A-Z]\w*)\s*[,)]""", code)
        if m and fact(src, "field-object") and _is_class(src, text, m.group(1)):
            out.append((ln, "ERROR", "field-registry", f"the fields registry takes an object here, not the component class "
                        f"({fact(src, 'field-object')}): add(\"x\", {{ component: {m.group(1)}, supportedTypes: [\"char\"] }}); "
                        "the class alone fails when the view loads"))
    if re.search(r"\bodoo\.define\(", text):
        core = legacy_modules(src)
        for ln in sorted(added):
            code = lines[ln - 1] if ln <= len(lines) else ""
            for name in re.findall(r"""\brequire\(\s*["']([\w.]+)["']\s*\)""", code):
                if name not in core and not name.startswith("@"):
                    out.append((ln, "ERROR", "legacy-require", f"require('{name}'): this Odoo has no legacy module of that "
                                "name (odoo.define modules are gone from core), so this module never loads. Write an ES "
                                "module: import { ... } from \"@web/...\" (odoo-agent where --grep <name> for the new path)"))
    return out


# ── XML ──
@functools.lru_cache(maxsize=8)
def _tcall_attrs_are_python(src):
    """19+: a plain attribute of a t-call is a Python expression (ir_qweb.py _compile_directive_call: _compile_expr
    for every key not starting with t-); text needs .translate / .f. 17 and 18 read them otherwise."""
    q = os.path.join(src or "", "odoo", "addons", "base", "models", "ir_qweb.py")
    body = open(q, encoding="utf-8", errors="ignore").read() if os.path.isfile(q) else ""
    call = body[body.find("def _compile_directive_call"):][:6000]
    return "not key.startswith('t-')" in call and "_compile_expr(value" in call


def check_tcall_attrs(src, lines, added):
    """<t t-call="x" title="Warranty Claims"/>: the title is compiled as Python, a SyntaxError when the page renders
    (a build lost a 218 s test run and a 113 s hunt to it; the test output named no template)."""
    if not _tcall_attrs_are_python(src):
        return []
    text, out = "\n".join(lines), []
    for el in re.finditer(r"<t\b[^>]*\bt-call=[^>]*>", text):
        for a in re.finditer(r"""\s([\w.:-]+)=(["'])(.*?)\2""", el.group(0), re.S):
            name, value = a.group(1), a.group(3)
            if name.startswith("t-") or name.endswith((".f", ".translate")) or not value.strip():
                continue                               # an empty value is no expression error (core: box_values="")
            try:
                compile(value, "<t-call>", "eval")
                continue
            except SyntaxError:
                pass
            ln = text.count("\n", 0, el.start() + a.start()) + 1
            if ln in added:
                out.append((ln, "ERROR", "tcall-text", f"{name}=\"{value[:40]}\" on a t-call is read as Python on this "
                            "Odoo (odoo/addons/base/models/ir_qweb.py _compile_directive_call), so the page fails to "
                            f"render with a SyntaxError. Text goes in {name}.translate=\"{value[:40]}\" (or {name}.f "
                            f"for a format string); a Python value stays {name}=\"expression\""))
    return out


def check_xml(src, path, lines, added):
    if "/static/" in path:
        return []                                      # OWL templates: verify_version_traps_js
    out = check_data_xml(src, lines, added) + check_tcall_attrs(src, lines, added)
    for ln in sorted(added):
        code = lines[ln - 1] if ln <= len(lines) else ""
        if "<!--" in code:
            continue
        if re.search(r"""<div\b[^>]*class=["'][^"']*\boe_chatter\b""", code) and fact(src, "chatter-tag"):
            out.append((ln, "ERROR", "oe-chatter", "<div class=\"oe_chatter\"> is the 17 form: this Odoo only turns "
                        f"<chatter/> into the chatter ({fact(src, 'chatter-tag')}), the div shows its message fields as "
                        "plain fields. Write <chatter/> after </sheet>"))
        m = re.search(r"""\s(invisible|readonly|required|column_invisible)=["']\s*\[\s*\(""", code)
        if m and fact(src, "expressions"):
            out.append((ln, "ERROR", "invisible-domain", f"{m.group(1)}=\"[(...)]\" is a domain: since 17 this attribute is "
                        f"a Python expression ({fact(src, 'expressions')}), a non-empty list is always true. Write "
                        f"{m.group(1)}=\"state == 'done'\" (and / or / not for several conditions)"))
        for icon in re.findall(r"""<button\b[^>]*\sicon=["']([^"']+)["']""", code):
            if not icon.startswith(("fa-", "oi-", "/", "http")) and "." not in icon and fact(src, "button-img"):
                out.append((ln, "ERROR", "button-icon", f"icon=\"{icon}\": in this Odoo a button icon is a Font Awesome "
                            f"name (fa-pencil, fa-check ...) or oi-*; any other value is drawn as an image src "
                            f"({fact(src, 'button-img')}), a broken image. Material names (edit, check) are Odoo 20 only"))
    return out


# ── Python ──
def check_py(src, path, lines, added):
    out = []
    if os.path.basename(path) == "__manifest__.py":
        if fact(src, "no-qweb-bundle"):
            for ln in sorted(added):
                code = lines[ln - 1] if ln <= len(lines) else ""
                if re.search(r"""^\s*['"]qweb['"]\s*:""", code) or "web.assets_qweb" in code:
                    out.append((ln, "ERROR", "manifest-qweb", "the 'qweb' manifest key and the web.assets_qweb bundle are "
                                "not loaded by this Odoo: the templates never reach the browser. List the .xml with the "
                                f"JS in 'assets': {{'web.assets_backend': [...]}} ({fact(src, 'no-qweb-bundle')})"))
        return out
    out += check_route_auth(src, lines, added) + check_settings_modules(src, path, lines, added)
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return out
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        if not any(re.search(r"\b(Model|AbstractModel|TransientModel)\b", ast.unparse(b)) for b in cls.bases):
            continue
        for fn in (n for n in cls.body if isinstance(n, ast.FunctionDef) and n.lineno in added):
            if fn.name in DEAD and not fact(src, "def:" + fn.name):
                new, anchor = DEAD[fn.name]
                cite = fact(src, "def:" + anchor)
                if cite:
                    out.append((fn.lineno, "ERROR", "dead-override", f"def {fn.name}: this Odoo's ORM has no {fn.name} any "
                                f"more, so nothing calls this override and its change never happens. Override {new} "
                                f"({cite})"))
            if fn.name == "read_group" and fact(src, "formatted-read-group"):
                out.append((fn.lineno, "WARN", "read-group-ui", "def read_group: the web client of this Odoo groups lists, "
                            f"kanban and pivots through formatted_read_group ({fact(src, 'formatted-read-group')}), so this "
                            "override no longer changes what users see. Override _read_group (or formatted_read_group)"))
    if not fact(src, "read-group-17"):
        return out
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "_read_group" \
                and node.lineno in added:
            second = node.args[1] if len(node.args) > 1 else None
            # 'amount:sum' / '__count' are aggregates; 'date:month' is a groupby with a granularity (core does that)
            agg = isinstance(second, (ast.List, ast.Tuple)) and any(
                isinstance(e, ast.Constant) and isinstance(e.value, str) and (e.value == "__count" or re.search(
                    r":(sum|avg|min|max|count|count_distinct|array_agg|bool_and|bool_or|sum_currency|recordset)$", e.value))
                for e in second.elts)
            if agg or any(k.arg in ("fields", "lazy", "orderby") for k in node.keywords):
                out.append((node.lineno, "ERROR", "read-group-args", "_read_group(domain, fields, groupby) is the 16 "
                            f"order: here it is _read_group(domain, groupby, aggregates) ({fact(src, 'read-group-17')}) and "
                            "it returns tuples: for partner, total in self._read_group(domain, ['partner_id'], "
                            "['amount:sum'])"))
    return out


def check_version_traps(ix, path, lines, added, moddir=None, vfs=None):
    src = getattr(ix, "src", None)
    if not src or not os.path.isdir(os.path.join(src, "odoo")):
        return []
    if "/tests/" in path:                              # pass 2: test files have their own version traps
        if path.endswith(".js") and "/static/" in path:
            return check_js_tests(src, lines, added)
        if path.endswith(".py"):
            return check_py_tests(src, path, lines, added) + check_cron_trigger(src, lines, added, path)
        return []
    if path.endswith(".js") and "/static/" in path:
        return check_js(src, path, lines, added, moddir, vfs) + check_tours(src, lines, added) \
            + check_owl_this(src, path, lines, added, moddir, vfs)
    if path.endswith(".xml"):
        return check_xml(src, path, lines, added) + (check_owl_this(src, path, lines, added, moddir, vfs)
                                                     if "/static/" in path else [])
    if path.endswith(".py"):
        return check_py(src, path, lines, added)
    return []


# ── pass 2: bundles, data tags, OWL directives, JS / Python tests, tours, route auth, settings boxes ──
def _dirs(src):
    return [os.path.join(src, d) for d in ("addons", os.path.join("odoo", "addons"))] + glob.glob(os.path.join(src, "enterprise*"))


def _grep(src, pattern, include, dirs=None):
    r = subprocess.run(["grep", "-rhoE", f"--include={include}", pattern, *(dirs or _dirs(src))], capture_output=True, text=True)
    return r.stdout


@functools.lru_cache(maxsize=None)
def data_tags(src):
    text = _read(os.path.join(src, "odoo", "tools", "convert.py"))
    tags = set(re.findall(r"""['"](\w+)['"]\s*:\s*self\._tag_\w+""", text)) | set(
        re.findall(r"""['"](\w+)['"]""", (re.search(r"DATA_ROOTS\s*=\s*\[([^\]]*)\]", text) or re.match("", "")).group(0)))
    return frozenset(tags), _cite(src, "odoo/tools/convert.py", r"self\._tags = \{")


def check_data_xml(src, lines, added):
    from .verify import _tree
    tags, cite = data_tags(src)
    tree = _tree(lines) if len(tags) > 5 else None
    out = []
    if tree:
        for root in tree["kids"]:
            for kid in root["kids"] + [k for d in root["kids"] if d["tag"] == "data" for k in d["kids"]]:
                if kid["tag"] not in tags and kid["line"] in added and root["tag"] in ("odoo", "openerp"):
                    out.append((kid["line"], "ERROR", "xml-tag", f"<{kid['tag']}> is not a data element in this Odoo: the "
                                f"loader knows {', '.join(sorted(tags - {'odoo', 'openerp', 'data'}))} ({cite}), so the file "
                                "fails the schema check and the install stops. "
                                + {"report": 'Write <record id="..." model="ir.actions.report"> with name, model, report_type, '
                                             'report_name, binding_model_id fields',
                                   "act_window": 'Write <record id="..." model="ir.actions.act_window"> with name, res_model, '
                                                 'view_mode fields'}.get(kid["tag"], "")))
    text = "\n".join(lines)
    mako = _cite(src, "addons/mail/models/mail_render_mixin.py", r"def _render_template_inline_template\(") \
        if 'model="mail.template"' in text and "${" in text else None
    for ln in sorted(added) if mako else []:
        if ln <= len(lines) and "${" in lines[ln - 1] and "<!--" not in lines[ln - 1]:
            out.append((ln, "ERROR", "mail-template-mako", "${...} is the mako syntax of Odoo 14 and before: this Odoo "
                        f"renders mail.template fields with inline_template ({mako}) / QWeb, so the text goes out as is "
                        "(\"${object.name}\"). Write {{ object.name }} in subject / email_to / partner_to and "
                        "<t t-out=\"object.name\"/> in body_html"))
    if "res.config.settings" in text and not re.search(r"<setting\b", text):
        cite = _cite(src, "addons/web/static/src/views/form/form_compiler.js", r"""selector:\s*["']setting["']""")
        for ln in sorted(added)[:200] if cite else []:
            if ln <= len(lines) and re.search(r"""class=["'][^"']*\bo_setting_box\b""", lines[ln - 1]):
                out.append((ln, "WARN", "settings-box", "<div class=\"o_setting_box\"> is the Settings layout before 17: "
                            f"this Odoo compiles <setting> into the searchable box ({cite}), so the Settings search never "
                            "finds these fields. Write <block title=\"...\"><setting id=\"x\" string=\"Label\" help=\"...\">"
                            "<field name=\"x\"/></setting></block> inside the <app>"))
                break
    return out


def check_js_tests(src, lines, added):
    """QUnit on 18-19 (WARN; Hoot on 17 and QUnit on 20 are verify_version_traps_js)."""
    out, text = [], "\n".join(lines)
    web = os.path.join(src, "addons", "web", "static", "lib")
    if os.path.isdir(os.path.join(web, "hoot")) and os.path.isdir(os.path.join(web, "qunit")):
        for ln in sorted(added):
            if ln <= len(lines) and re.search(r"\bQUnit\.(module|test)\b", lines[ln - 1]):
                out.append((ln, "WARN", "js-test", "QUnit test: this Odoo writes its JS tests in Hoot (*.test.js, import "
                            "from \"@odoo/hoot\", bundle 'web.assets_unit_tests', "
                            f"{_cite(src, 'addons/web/__manifest__.py', 'web.assets_unit_tests')}); QUnit is the legacy "
                            "suite here (Odoo 20 has no QUnit at all)"))
                break
    return out + check_tours(src, lines, added, text)


@functools.lru_cache(maxsize=None)
def tour_steps_fn(src):
    """Where this checkout's web_tour calls tour.steps() / requires a function (None: no web_tour here)."""
    return _cite(src, "addons/web_tour/static/src/**/*.js", r"has to be a function|steps: t\.function\(\)|\btour\.steps\(\)")


def check_tours(src, lines, added, text=None):
    """steps: [...] (16 form); step / tour keys are verify_version_traps_js (tour-step-key, tour-key)."""
    if "web_tour.tours" not in (text if text is not None else "\n".join(lines)) or not tour_steps_fn(src):
        return []
    tops = set()                                       # the key lines of each tour object (not a mocked tour JSON)
    for i, code in enumerate(lines):
        if re.search(r"""category\(\s*["']web_tour\.tours["']\s*\)\s*\.add\(""", code):
            key = next((re.match(r"^(\s*)\w+\s*:", c).group(1) for c in lines[i + 1:i + 40] if re.match(r"^\s*\w+\s*:", c)), None)
            for j in range(i + 1, len(lines)) if key is not None else ():
                if lines[j].strip() and len(lines[j]) - len(lines[j].lstrip()) < len(key):
                    break
                if lines[j].startswith(key) and not lines[j][len(key)].isspace():
                    tops.add(j + 1)
    return [(ln, "ERROR", "tour-steps", f"steps: [...] is the 16 form: here steps is a function ({tour_steps_fn(src)}), "
             "the tour fails to start. Write steps: () => [ ... ]")
            for ln in sorted(added) if ln in tops and re.search(r"^\s*steps\s*:\s*\[", lines[ln - 1])]


HELPER = re.compile(r"\bself\.((?:\w+_)?(?:tour|js|browser|phantom)(?:_\w+)?)\(")


@functools.lru_cache(maxsize=None)
def test_helpers(src):
    """Browser-ish helper names any test class of this checkout defines (odoo/tests and every addon's test mixins)."""
    names = set()
    for f in glob.glob(os.path.join(src, "odoo", "tests", "*.py")):
        names |= set(re.findall(r"^\s+def (\w+)\(", _read(f), re.M))
    return frozenset(names | set(re.findall(r"def (\w+)\(", _grep(
        src, r"def (\w+_)?(tour|js|browser|phantom)(_\w+)?\(", "*.py"))))


def check_py_tests(src, path, lines, added):
    helpers, out = test_helpers(src), []
    text = "\n".join(lines)
    if len(helpers) < 20 or "odoo.tests" not in text:
        return []
    for ln in sorted(added):
        code = lines[ln - 1].split("#")[0] if ln <= len(lines) else ""
        for name in HELPER.findall(code):
            if name not in helpers and not re.search(rf"def {name}\(", text):
                cites = [c for c in (_cite(src, "odoo/tests/common.py", rf"^\s+def {n}\(") for n in ("start_tour", "browser_js")) if c]
                out.append((ln, "ERROR", "test-helper", f"self.{name}(...): no test class of this Odoo has it (odoo/tests), "
                            f"AttributeError and the test errors. The browser helpers here: self.start_tour(url, tour_name, "
                            f"login='admin') / self.browser_js(url, code, ready, login) ({', '.join(cites)})"))
    return out


@functools.lru_cache(maxsize=None)
def auth_methods(src):
    return frozenset(re.findall(r"def _auth_method_(\w+)", _grep(src, r"def _auth_method_\w+", "*.py",
                                                                 _dirs(src) + [os.path.join(src, "odoo", "addons")])))


def check_route_auth(src, lines, added):
    text = "\n".join(lines)
    if not re.search(r"@(http\.)?route\(", text):
        return []
    known = auth_methods(src) | set(re.findall(r"def _auth_method_(\w+)", text))
    out = []
    for ln in sorted(added):
        code = lines[ln - 1].split("#")[0] if ln <= len(lines) else ""
        for a in re.findall(r"""\bauth\s*=\s*['"](\w+)['"]""", code):
            if len(known) >= 3 and a not in known:
                out.append((ln, "ERROR", "route-auth", f"auth={a!r}: this Odoo has no such auth method (it has "
                            f"{', '.join(sorted(known))}: _auth_method_<name> in ir_http.py, "
                            f"{_cite(src, 'odoo/addons/base/models/ir_http.py', r'def _auth_method_user')}): every call to "
                            "this route fails"))
    return out


@functools.lru_cache(maxsize=None)
def _deprecated_params(src):
    """{kw: (message, cite)} field parameters this fields.py renames with a DeprecationWarning."""
    out = {}
    for f in glob.glob(os.path.join(src, "odoo", "orm", "fields*.py")) + [os.path.join(src, "odoo", "fields.py")]:
        text = _read(f)
        for m in re.finditer(r"""if ['"](\w+)['"] in attrs:\s*\n\s*warnings\.warn\(\s*(["'])(.*?)\2""", text):
            out[m.group(1)] = (m.group(3), f"{os.path.relpath(f, src)}:{text.count(chr(10), 0, m.start()) + 1}")
    return out


def param_change(src, kw):
    """(severity, message) for a field parameter that is deprecated here (WARN) or was deprecated in an older checkout
    beside this one and is gone here (ERROR: Odoo ignores it), else None."""
    if not src:
        return None
    here = _deprecated_params(src)
    if kw in here:
        return "WARN", f"{kw}=: {here[kw][0]} ({here[kw][1]})"
    from .verify_removed import older_checkouts
    for old in older_checkouts(src):
        if kw in _deprecated_params(old) and not any(re.search(rf"\b{kw}\b", _read(f)) for f in
                                                      glob.glob(os.path.join(src, "odoo", "orm", "fields*.py")) + [os.path.join(src, "odoo", "fields.py")]):
            msg = _deprecated_params(old)[kw][0]
            new = re.search(r"use ['\"](\w+)['\"]", msg)
            return "ERROR", (f"{kw}= is gone in this Odoo (deprecated before: \"{msg}\"): it is ignored, so the field "
                             f"loses what it set (a list / pivot shows no total)." + (f" Write {new.group(1)}=" if new else ""))
    return None


OWL_CTX = r"const ctx = \{ this: this\.component"
BARE = re.compile(r"(?<![\w.$'\"])(props|state|env)\s*(?:\.|\?\.|\[)")
TEMPLATE_DECL = re.compile(r"""static\s+template\s*=\s*["']([^"']+)["']""")


@functools.lru_cache(maxsize=64)
def _module_templates(moddir):
    """static template = "x" names of the module's JS (one process checks many files of one module)."""
    return frozenset(n for f in glob.glob(os.path.join(moddir or "/nonexistent", "static", "**", "*.js"), recursive=True)
                     for n in TEMPLATE_DECL.findall(_read(f)))


def check_owl_this(src, path, lines, added, moddir=None, vfs=None):
    """20: a component template reading props / state / env without this. (OWL 3 binds the template to
    ctx = { this: component }, owl.js; the 20 upgrade script owl3-migration.py upgrade_this adds the this.)."""
    cite = _cite(src, "addons/web/static/lib/owl/owl.js", OWL_CTX)
    if not cite:
        return []
    if path.endswith(".js"):                           # inline: static template = xml`...`
        text, spans = "\n".join(lines), []
        for m in re.finditer(r"static\s+template\s*=\s*xml\s*`(.*?)`", text, re.S):
            spans.append((text.count("\n", 0, m.start()) + 1, text.count("\n", 0, m.end()) + 1))
    else:
        own = "\n".join("\n".join(v) for k, v in (vfs or {}).items() if k.endswith(".js"))
        comps = _module_templates(moddir) | set(TEMPLATE_DECL.findall(own))
        starts = [(n, m.group(1)) for n, ln in enumerate(lines, 1) for m in re.finditer(r"""\bt-name=["']([^"']+)["']""", ln)]
        spans = [(n, (starts[i + 1][0] - 1) if i + 1 < len(starts) else len(lines)) for i, (n, name) in enumerate(starts)
                 if name in comps]
    out = []
    for a, b in spans:
        block = "\n".join(lines[a - 1:b])
        local = set(re.findall(r"""\bt-(?:set|as|slot-scope)=["'](\w+)["']""", block))
        for ln in sorted(n for n in added if a <= n <= b):
            code = lines[ln - 1]
            vals = re.findall(r"""\st-(?!else\b)[\w.-]+=["']([^"']*)["']""", code) + re.findall(r"\{\{(.*?)\}\}", code)
            if re.search(r"<[A-Z]\w*\b", code):                      # a sub-component: every attribute is an expression
                vals += re.findall(r"""\s[\w.-]+=["']([^"']*)["']""", code)
            vals = [re.sub(r"'[^']*'|`[^`]*`", "''", v) for v in vals]          # 'a == state.x' is a string
            names = sorted({m.group(1) for v in vals for m in BARE.finditer(v)} - local)
            if names:
                out.append((ln, "ERROR", "owl-this", f"{', '.join(n + '.' for n in names)} without this.: OWL 3 in this Odoo "
                            f"renders a component template with ctx = {{ this: component }} ({cite}), so the bare name is "
                            f"undefined and the component throws when it renders. Write this.{names[0]}. (core 20 writes "
                            "this.props / this.state / this.env everywhere; odoo/upgrade_code/owl3-migration.py upgrade_this)"))
    return out


@functools.lru_cache(maxsize=None)
def module_names(src):
    """Every module of this checkout, and the module_x settings fields core itself declares (upsell of absent ones)."""
    mods = {os.path.basename(os.path.dirname(m)) for d in _dirs(src) for m in glob.glob(os.path.join(d, "*", "__manifest__.py"))}
    core = set(re.findall(r"module_(\w+)\s*=\s*fields\.", _grep(src, r"module_\w+\s*=\s*fields\.", "*.py")))
    return frozenset(mods), frozenset(core)


def check_settings_modules(src, path, lines, added):
    text = "\n".join(lines)
    if "res.config.settings" not in text or "module_" not in text:
        return []
    mods, core = module_names(src)
    d = os.path.dirname(os.path.abspath(path))
    while d != os.path.dirname(d) and not os.path.isfile(os.path.join(d, "__manifest__.py")):
        d = os.path.dirname(d)
    sibling = set(os.listdir(os.path.dirname(d))) if os.path.isfile(os.path.join(d, "__manifest__.py")) else set()
    out = []
    for ln in sorted(added):
        m = re.match(r"\s+module_(\w+)\s*=\s*fields\.(Boolean|Selection)\(", lines[ln - 1] if ln <= len(lines) else "")
        if m and len(mods) > 50 and m.group(1) not in mods | core | sibling:
            near = difflib.get_close_matches(m.group(1), sorted(mods), 3, 0.7)
            out.append((ln, "ERROR", "settings-module", f"module_{m.group(1)}: this Odoo has no module {m.group(1)!r} "
                        "(renamed or gone in this version), so ticking the box installs nothing "
                        "(res_config.py: ir.module.module._get finds no record)"
                        + (f". Modules here close to it: {', '.join(near)}" if near else "")))
    return out


@functools.lru_cache(maxsize=None)
def cron_trigger_fact(src):
    """-> (ir_cron cite, the registry test mode helper, its cite) when method_direct_trigger runs the job in a new
    cursor in this checkout (19+: _process_job), else None (17-18 run the server action in the caller's cursor)."""
    rel = "odoo/addons/base/models/ir_cron.py"
    body = _read(os.path.join(src, rel)).partition("def method_direct_trigger(")[2].split("\n    def ", 1)[0]
    if "_process_job(" not in body:
        return None
    common = _read(os.path.join(src, "odoo", "tests", "common.py"))
    name = "registry_test_mode" if re.search(r"def enter_registry_test_mode\(self\):.*deprecated", common) \
        else "enter_registry_test_mode"
    return (_cite(src, rel, r"def method_direct_trigger\("), name,
            _cite(src, "odoo/tests/common.py", rf"^\s+def {name}\("))


def check_cron_trigger(src, lines, added, path=None):
    text = "\n".join(lines)
    fact = "method_direct_trigger" in text and cron_trigger_fact(src)
    if not fact:
        return []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out = []
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        # HttpCase keeps the registry in test mode for the whole test, also through a base of another file (core's
        # SMSCommon -> SMSCase -> MockSMS(HttpCase), PaymentHttpCommon)
        if any(_http_based(src, path, ast.unparse(b).rsplit(".", 1)[-1]) for b in cls.bases):
            continue
        # test mode: a `with` of it, or of allow_pdf_render() (which enters it, odoo/tests/common.py), or the same
        # entered on an ExitStack earlier in the method (stack.enter_context(self.enter_registry_test_mode()),
        # event test_event_mail_schedule.py)
        guard = re.compile(r"registry_test_mode|allow_pdf_render")
        inside = {c.lineno for w in ast.walk(cls) if isinstance(w, ast.With)
                  and any(guard.search(ast.unparse(i.context_expr)) for i in w.items)
                  for c in ast.walk(w) if isinstance(c, ast.Call)}
        for fn in (f for f in ast.walk(cls) if isinstance(f, ast.FunctionDef)):
            starts = [c.lineno for c in ast.walk(fn) if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                      and c.func.attr == "enter_context" and guard.search(ast.unparse(c))]
            inside |= {c.lineno for c in ast.walk(fn) if isinstance(c, ast.Call) and starts and c.lineno > min(starts)}
        for c in ast.walk(cls):
            if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == "method_direct_trigger" \
                    and c.lineno in added and c.lineno not in inside:
                out.append((c.lineno, "ERROR", "cron-trigger-test", "method_direct_trigger() runs the job in a new cursor "
                            f"on this Odoo ({fact[0]}): in a TransactionCase it does not see the records the test made "
                            "and the test reads the old values. Run it like core does: `with "
                            f"self.{fact[1]}(): cron.method_direct_trigger()` ({fact[2]}), or call the job's method "
                            "itself (model._cron_...())"))
    return out


# ── the bases of test classes (cron-trigger-test): {class name: base names} of every tests/ file of the checkout ──
CLASS_LINE = re.compile(r"^class\s+(\w+)\s*\(([^)]*)\)", re.M)
COMMENT = re.compile(r"#[^\n]*")


def _class_bases(texts):
    out = {}
    for text in texts:
        for name, bases in CLASS_LINE.findall(text):
            bases = COMMENT.sub("", bases)
            out.setdefault(name, set()).update(b.strip().rsplit(".", 1)[-1] for b in bases.split(",") if b.strip())
    return out


def _core_test_bases(src):
    from .disk_cache import checkout_memo

    @checkout_memo
    def core_test_bases(src):
        tops = [os.path.join(src, "odoo", "addons"), os.path.join(src, "addons")] + glob.glob(os.path.join(src, "enterprise*"))
        texts = []                                     # whole files: a class line may wrap (class TestMACommon(\n ...)
        for top in (t for t in tops if os.path.isdir(t)):
            for root, dirs, files in os.walk(top):
                dirs[:] = [d for d in dirs if d not in ("static", "i18n", "data", "views") and not d.startswith(".")]
                if os.sep + "tests" in root:
                    for f in (x for x in files if x.endswith(".py")):
                        try:
                            texts.append(open(os.path.join(root, f), encoding="utf-8", errors="ignore").read())
                        except OSError:
                            pass
        return _class_bases(texts)
    return core_test_bases(src)


def _http_based(src, path, name, seen=None):
    """name is HttpCase or inherits it through classes of the checkout or of the checked module's tests."""
    if name == "HttpCase":
        return True
    seen = seen if seen is not None else set()
    if name in seen:
        return False
    seen.add(name)
    bases = set(_core_test_bases(src).get(name, ()))
    if path and not bases:
        d = os.path.dirname(os.path.abspath(path))
        while d != "/" and not os.path.isfile(os.path.join(d, "__manifest__.py")):
            d = os.path.dirname(d)
        texts = []
        for f in glob.glob(os.path.join(d, "**", "*.py"), recursive=True) if d != "/" else ():
            try:
                texts.append(open(f, encoding="utf-8", errors="ignore").read())
            except OSError:
                pass
        bases = _class_bases(texts).get(name, set())
    return any(_http_based(src, path, b, seen) for b in bases)
