"""Tests: python3 tests/test_version_traps_js.py

Version traps, pass 3: JS tests, tours, OWL templates and asset bundles that are right in one Odoo version and wrong
in the one the module targets. Every rule reads its evidence from THIS checkout (quiet where it is missing) and its
message quotes a file:line of the checkout.

  asset-bundle       'assets': {'web.qunit_suite_tests': [...]} naming a bundle of a core module that no manifest,
                     include or t-call-assets of this Odoo defines (QUnit suite gone on 20, web.assets_unit_tests and
                     the lazy bundles new in 18, web.assets_common / point_of_sale.assets gone): files never load
  js-alias-import    import { test } from "@odoo/hoot" where no file of addons/web/static/lib declares that alias
                     (Hoot is 18+) or the alias file exports no such name: the test module never loads
  qunit-gone         QUnit.module / QUnit.test on a checkout without addons/web/static/lib/qunit (20): QUnit is not
                     defined, the suite fails to load
  tour-step-key      a tour step key (extra_trigger, isCheck, position ...) the StepSchema of this Odoo does not list
                     (18+): every step is validated and the console.error fails the HttpCase tour
  tour-key           test: true / sequence ... on the tour object, not in this Odoo's TourSchema (18+, WARN: the
                     registry rejects it in debug mode)
  tour-run           run: "text Hello" where this Odoo's tour action helper has no "text" (18+: edit; 17: no edit):
                     the step throws
  owl-template       an OWL template (static/**/*.xml or xml`...`) using a directive this checkout's owl.js does
                     not compile (t-raw on 20, t-call-slot on 17-19, t-slot on 20 from owl 3.0 alpha.50): "Unknown QWeb directive", the template does not
                     compile (on <t> it is ignored). Deprecated-but-working ones (t-raw on 17-19, t-esc on 20) WARN
  hoot-mail-models   a Hoot test that mounts a view or the web client (mountView, mountWebClient) in a module that
                     depends on mail (directly or through its depends) without defineMailModels(), where this
                     checkout's mail test helpers define it (18+): mail's services start with the test and ask the
                     mock server for discuss.channel, the test fails with an unverified error
  list-widget-readonly  a field widget registered here, used in a list that is not editable, that edits only when
                     !props.readonly and whose extractProps returns no readonly: Field passes readonly=true on a row
                     that is not in edition (17-20 field.js), so the cell never edits in place (WARN, with how core's
                     priority stars do it)
  double-input-hook  a subclass of a core field calling useInputField on an input its parent's setup() already hooks:
                     both commit, the parent's unsaved update wins, a value typed in a list row is never saved
  confirm-no-cancel  ConfirmationDialog props with cancelLabel but no cancel callback: the template renders the
                     Cancel button only when props.cancel is set (17-20 confirmation_dialog.xml), so it is gone
  test-helper-args   self.url_open(url, head=True) and other HttpCase helpers called with a keyword the signature of
                     this Odoo does not take (head= is gone on 19+: method="HEAD"): TypeError when the test runs
(QUnit on 18-19, steps: [...] and unknown self.*_tour helpers are verify_version_traps.py: js-test, tour-steps,
test-helper; QUnit helpers / web_test_helpers paths are verify_runtime js-import-missing.)
"""
import ast
import difflib
import functools
import glob
import os
import re

from .project import is_oca
import subprocess

from .detect import _depends
from .verify_version_traps import _cite, _read


def _grep(pattern, paths, include):
    r = subprocess.run(["grep", "-rnoE", f"--include={include}", pattern, *[p for p in paths if os.path.exists(p)]],
                       capture_output=True, text=True)
    return r.stdout.splitlines()


def _grep_l(pattern, *dirs):
    """JS files under dirs that match (the module itself may patch in its own tour actions or define aliases)."""
    dirs = [d for d in dirs if d and os.path.isdir(d)]
    if not dirs:
        return []
    return subprocess.run(["grep", "-rlE", "--include=*.js", pattern, *dirs], capture_output=True, text=True).stdout.split()


def _addon_roots(src):
    return [os.path.join(src, "addons"), os.path.join(src, "odoo", "addons")] + sorted(glob.glob(os.path.join(src, "enterprise*")))


def _rel(src, f):
    return os.path.relpath(f, src)


# ── facts of one checkout (cached) ──
@functools.lru_cache(maxsize=None)
def bundles(src):
    """{bundle: 'manifest:line'} for every bundle a core manifest fills or includes, plus t-call-assets names."""
    out = {}
    for root in _addon_roots(src):
        for man in sorted(glob.glob(os.path.join(root, "*", "__manifest__.py"))):
            try:
                tree = ast.parse(_read(man))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Dict):
                    for k, v in zip(node.keys, node.values):
                        if isinstance(k, ast.Constant) and k.value == "assets" and isinstance(v, ast.Dict):
                            for bk in v.keys:
                                if isinstance(bk, ast.Constant) and isinstance(bk.value, str):
                                    own = bk.value.split(".")[0] == os.path.basename(os.path.dirname(man))
                                    if own or bk.value not in out:    # cite the bundle's own module when it fills it
                                        out[bk.value] = f"{_rel(src, man)}:{bk.lineno}"
                if isinstance(node, (ast.Tuple, ast.List)) and len(node.elts) == 2 and all(isinstance(e, ast.Constant) for e in node.elts) \
                        and node.elts[0].value == "include" and isinstance(node.elts[1].value, str):
                    out.setdefault(node.elts[1].value, f"{_rel(src, man)}:{node.lineno}")
    for line in _grep(r"""t-call-assets=["'][a-z_0-9.]+""", _addon_roots(src), "*.xml"):
        f, no, m = line.split(":", 2)
        out.setdefault(re.split(r"""["']""", m)[1], f"{_rel(src, f)}:{no}")
    return out


@functools.lru_cache(maxsize=None)
def core_modules(src):
    return frozenset(os.path.basename(os.path.dirname(m)) for root in _addon_roots(src)
                     for m in glob.glob(os.path.join(root, "*", "__manifest__.py")))


@functools.lru_cache(maxsize=None)
def aliases(src):
    """{'@odoo/hoot': file} from the `@odoo-module alias=` headers of addons/web/static/lib (Hoot is 18+), plus
    {'@odoo/o-spreadsheet': None} for aliases core defines elsewhere (odoo.define("@odoo/x" ...): exports unknown)."""
    lib = os.path.join(src, "addons", "web", "static", "lib")
    out = {}
    for line in _grep(r"""(@odoo-module alias=|odoo\.define\(\s*["'])@odoo/[A-Za-z0-9_-]+""", _addon_roots(src), "*.js"):
        f, _no, m = line.split(":", 2)
        name = "@odoo/" + m.split("@odoo/", 1)[1]
        out[name] = f if f.startswith(lib + os.sep) and "alias=" in m else out.get(name)
    for f in _grep_l(r"odoo\.define\(\s*$", *_addon_roots(src)):         # odoo.define(\n    "@odoo/o-spreadsheet",
        for name in re.findall(r"""odoo\.define\(\s*["'](@odoo/[\w-]+)""", _read(f)[:2000]):
            out.setdefault(name, None)
    return out


def alias_exports(src, spec, depth=0):
    """Names an @odoo/<x> alias file exports; its `export * from "@odoo/<y>"` lines follow the other alias (20: hoot
    re-exports hoot-dom). None when they cannot all be read."""
    from .verify_runtime import EXPORT_STAR, js_exports
    f = aliases(src).get(spec)
    if not f or depth > 3:                     # None: core defines the alias, but not with a readable export list
        return None
    text, names = _read(f), set()
    for m in EXPORT_STAR.finditer(text):
        if m.group(2).startswith("@odoo/") and not m.group(1):
            sub = alias_exports(src, m.group(2), depth + 1)
            if sub is None:
                return None
            names |= sub
    text = EXPORT_STAR.sub(lambda m: "" if m.group(2).startswith("@odoo/") and not m.group(1) else m.group(0), text)
    own = js_exports(None, f, {f: text.split("\n")})
    return None if own is None else frozenset(names | own)


@functools.lru_cache(maxsize=None)
def tour_schema(src):
    """(step keys, tour keys, step cite, tour cite) from web_tour's StepSchema / TourSchema (18-19) or stepSchema* / tourSchema (20)."""
    steps, tour, cite, tcite = set(), set(), None, None
    for f in sorted(glob.glob(os.path.join(src, "addons", "web_tour", "static", "src", "**", "*.js"), recursive=True)):
        text = _read(f)
        for m in re.finditer(r"^const ([sS]tepSchema\w*|[tT]ourSchema) = \{\n(.*?)^\};", text, re.S | re.M):
            keys = set(re.findall(r"^    (\w+):", m.group(2), re.M))
            (tour if m.group(1).lower() == "tourschema" else steps).update(keys)
            at = f"{_rel(src, f)}:{text.count(chr(10), 0, m.start()) + 1}"
            if m.group(1).lower().startswith("step"):
                cite = cite or at
            else:
                tcite = tcite or at
    return (frozenset(steps), frozenset(tour), cite, tcite) if len(steps) >= 4 else (frozenset(), frozenset(), None, None)


HELPER = re.compile(r"^(export class (?:RunningTourActionHelper|TourHelpers)\b|patch\((?:RunningTourActionHelper|TourHelpers)\.prototype,).*?$(.*?)^\}", re.S | re.M)


def _helper_methods(text):
    return {n for m in HELPER.finditer(text) for n in re.findall(r"^    (?:async )?([a-z]\w*)\(", m.group(2), re.M)} - {"constructor"}


@functools.lru_cache(maxsize=None)
def tour_actions(src):
    """(action names, cite) of the tour action helper (17 class RunningTourActionHelper, 18 class TourHelpers, 19+ an
    empty class TourHelpers filled by patch(TourHelpers.prototype, {...})), with the actions other core modules
    patch in (stock_barcode: scan)."""
    names, cite = set(), None
    for f in sorted(glob.glob(os.path.join(src, "addons", "web_tour", "static", "src", "**", "*.js"), recursive=True)):
        text = _read(f)
        found = _helper_methods(text)
        if found:
            names |= found
            cite = cite or f"{_rel(src, f)}:{text.count(chr(10), 0, HELPER.search(text).start()) + 1}"
    for line in _grep(r"patch\((RunningTourActionHelper|TourHelpers)\.prototype", _addon_roots(src), "*.js"):
        names |= _helper_methods(_read(line.split(":", 1)[0]))
    return frozenset(names), cite


@functools.lru_cache(maxsize=None)
def owl_directives(src):
    """(exact t-* names owl.js compiles, prefixes, {name: cite of its deprecation warning}, cite of the
    Unknown QWeb directive throw); None when owl.js is not there."""
    f = os.path.join(src, "addons", "web", "static", "lib", "owl", "owl.js")
    text = _read(f)
    if "Unknown QWeb directive" not in text:
        return None
    lines = text.split("\n")
    exact = set(re.findall(r"""["'](t-[a-z][\w-]*)["']""", text))
    prefixes = {p for p in re.findall(r"""startsWith\(["'](t-[\w-]+)["']\)""", text)} | {"t-att", "t-on-", "t-model", "t-translation"}
    # Odoo's own template loader consumes t-inherit / t-inherit-mode before OWL compiles (17: no core/templates.js)
    exact |= {"t-inherit", "t-inherit-mode"} | set(re.findall(r"""["'](t-[a-z][\w-]*)["']""", _read(os.path.join(src, "addons", "web", "static", "src", "core", "templates.js"))))
    deprecated = {}
    for no, ln in enumerate(lines, 1):
        m = re.search(r"(t-[a-z][\w-]*) has been (deprecated|renamed)", ln)
        if m:
            deprecated.setdefault(m.group(1), f"addons/web/static/lib/owl/owl.js:{no}")
    throw = next(f"addons/web/static/lib/owl/owl.js:{no}" for no, ln in enumerate(lines, 1) if "Unknown QWeb directive" in ln)
    return frozenset(exact), frozenset(prefixes), deprecated, throw


def _signal_model(src, js_text):
    """(cite of OWL's t-model signal check, names of proxy / useState objects in the component code) when this Odoo's
    OWL binds t-model to signals only (20), else None. `state` counts always (the usual name of useState)."""
    text = _read(os.path.join(src, "addons", "web", "static", "lib", "owl", "owl.js"))
    # OWL 2 (Odoo 17-19) also says "Invalid t-model expression" but takes any assignable path: gate on the major
    ver = re.search(r"""\b(?:const|var|let)\s+version\s*=\s*["'](\d+)\.""", text)
    lines = text.split("\n")
    no = next((i for i, ln in enumerate(lines, 1) if "Invalid t-model expression" in ln), None)
    if not no or not ver or int(ver.group(1)) < 3:
        return None
    names = set(re.findall(r"\b(?:this\.)?(\w+)\s*=\s*(?:useState|proxy|reactive)\(", js_text or "")) | {"state"}
    return f"addons/web/static/lib/owl/owl.js:{no}", names


# ── asset-bundle (manifest) ──
TEST_HINT = {"qunit": "web.assets_unit_tests", "unit_tests": "web.qunit_suite_tests"}


def check_manifest(src, path, lines, added, moddir):
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    known, core, out = bundles(src), core_modules(src), []
    if len(known) < 20:
        return _manifest_lint(src, tree, added, is_oca(path))
    own = os.path.basename(moddir or os.path.dirname(path))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for k, v in zip(node.keys, node.values):
            if not (isinstance(k, ast.Constant) and k.value == "assets" and isinstance(v, ast.Dict)):
                continue
            for bk in v.keys:
                name = bk.value if isinstance(bk, ast.Constant) and isinstance(bk.value, str) else None
                mod = (name or "").split(".")[0]
                if not name or bk.lineno not in added or name in known or mod == own or mod not in core:
                    continue
                same = sorted(b for b in known if b.split(".")[0] == mod)
                near = [b for b in difflib.get_close_matches(name, same or sorted(known), 3, 0.6)]
                hint = next((h for key, h in TEST_HINT.items() if key in name and h in known), None)
                if hint:
                    near = [hint] + [b for b in near if b != hint]
                out.append((bk.lineno, "ERROR", "asset-bundle", f"no manifest, include or t-call-assets of this Odoo defines "
                            f"the bundle {name!r}, so nothing loads it and these files never reach the browser. "
                            + (f"Bundles here close to it: {', '.join(f'{b} ({known[b]})' for b in near)}" if near else
                               f"The bundles of {mod} here: {', '.join(same[:6]) or 'none'}")))
    return out + _manifest_lint(src, tree, added, is_oca(path))


# ── JS ──
IMPORT = re.compile(r"""import\s*\{([^}]*)\}\s*from\s*["'](@odoo/[\w-]+)["']""")
OLD_STEP = {"extra_trigger": "a separate step before it with that trigger (steps run in order)",
            "isCheck": "drop it: a step without run only waits for its trigger",
            "position": "tooltipPosition", "alt_trigger": "trigger with a selector list (a, b)",
            "skip_trigger": "a separate step", "in_modal": "a trigger starting with .modal", "shadow_dom": "a trigger with :shadow",
            "auto": "drop it", "mobile": "isActive: [\"mobile\"]", "edition": "isActive: [\"enterprise\"]",
            "noPrepend": "drop it", "width": "drop it", "consumeEvent": "drop it", "timeout": "drop it"}
OLD_TOUR = {"test": "drop it (registry tours are test tours)", "sequence": "drop it", "rainbowMan": "drop it",
            "rainbowManMessage": "drop it", "fadeout": "drop it", "checkDelay": "drop it", "wait_for": "drop it",
            "name": "drop it (the registry key is the name)"}
RUN_SWAP = {"text": "edit", "edit": "text", "remove_text": "clear", "text_blur": "edit", "drag_and_drop_native": "drag_and_drop",
            "keydown": "press", "press": "keydown", "clear": "remove_text", "fill": "text"}


def _owl_template_hits(src, lines, added, spans=None, js_text=""):
    """t-* attributes the checkout's owl.js does not compile, on the added lines (inside spans for xml``)."""
    owl = owl_directives(src)
    if not owl:
        return []
    exact, prefixes, deprecated, throw = owl
    out, text = [], "\n".join(lines)
    signals = _signal_model(src, js_text)
    text = re.sub(r"<!--.*?-->", lambda c: re.sub(r"[^\n]", " ", c.group(0)), text, flags=re.S)
    for tag in re.finditer(r"<([A-Za-z][\w.:-]*)(\s[^<>]*)?>", text):
        for am in re.finditer(r"""\s(t-[a-z][\w.-]*)\s*=\s*["']""", tag.group(2) or ""):
            ln = text.count("\n", 0, tag.start(2) + am.start()) + 1
            attr = am.group(1)
            if ln not in added or (spans is not None and not any(a <= ln <= b for a, b in spans)):
                continue
            if tag.group(1) == "t" and attr not in ("t-raw", "t-esc", "t-out", "t-call-slot", "t-slot"):
                continue                               # OWL ignores unknown attributes on <t> (t-options next to t-esc)
            if attr in deprecated:
                new = "t-out" if attr in ("t-esc", "t-raw") else "t-call-slot" if attr == "t-slot" else None
                if attr == "t-slot":
                    continue                           # an owl that still has t-slot (deprecated) runs it: no warning
                out.append((ln, "WARN", "owl-template", f"{attr} is deprecated in this Odoo's OWL ({deprecated[attr]}): "
                            f"use {new or 'the new directive'}"
                            + (" (t-out escapes unless the value is markup())" if new == "t-out" else "")))
            elif attr == "t-model" and signals and re.match(r"(?:this\.)?\w+\.\w", (tag.group(2) or "")[am.end():]) \
                    and re.match(r"(?:this\.)?(\w+)\.", (tag.group(2) or "")[am.end():]).group(1) in signals[1]:
                # OWL 3: t-model needs a signal; a key of a proxy / useState object throws when the input renders
                expr = re.match(r"[^\"']*", (tag.group(2) or "")[am.end():]).group(0)
                out.append((ln, "ERROR", "owl-template", f"t-model=\"{expr}\": the OWL of this Odoo binds t-model to a "
                            f"signal only ({signals[0]}: 'Invalid t-model expression'), and {expr.rsplit('.', 1)[0]} is a "
                            "proxy / useState object: the component throws when it renders. Make the value a signal "
                            "(searchTerm = signal(\"\") in web/static/src/core/emoji_picker/emoji_picker.js, bound as "
                            "t-model=\"this.searchTerm\", read as this.searchTerm())"))
            elif attr not in exact and not any(attr.startswith(p) for p in prefixes):
                fix = {"t-raw": 't-out (with markup() on the value for HTML)', "t-call-slot": "t-slot",
                       "t-slot": "t-call-slot"}.get(attr)
                near = difflib.get_close_matches(attr, sorted(exact), 3, 0.7)
                out.append((ln, "ERROR", "owl-template", f"{attr}: the OWL of this Odoo has no such directive: "
                            + ("on <t> it is ignored and renders nothing" if tag.group(1) == "t" else
                               f"it throws \"Unknown QWeb directive\" ({throw}), the template does not compile and the "
                               "component never renders") + ". Use"
                            f" {fix or (', '.join(near) if near else 'a directive core of this version uses')}"))
    return out


def _siblings(lines, ln):
    """The lines of the same object literal as line ln: same indentation, up and down until a shallower line."""
    ind = len(lines[ln - 1]) - len(lines[ln - 1].lstrip())
    out = []
    for step in (-1, 1):
        i = ln - 1 + step
        while 0 <= i < len(lines):
            cur = lines[i]
            if cur.strip():
                d = len(cur) - len(cur.lstrip())
                if d < ind:
                    break
                if d == ind:
                    out.append(cur)
            i += step
    return out


def check_js(src, path, lines, added, moddir, vfs):
    text = re.sub(r"/\*.*?\*/", lambda c: "\n" * c.group(0).count("\n"), "\n".join(lines), flags=re.S)
    tlines = text.split("\n")
    out = []
    # js-alias-import
    al = aliases(src)
    lib = os.path.isdir(os.path.join(src, "addons", "web", "static", "lib", "owl"))
    for m in IMPORT.finditer(text):
        spec, ln = m.group(2), text.count("\n", 0, m.start()) + 1
        if spec == "@odoo/owl" or not lib or not set(range(ln, ln + m.group(0).count("\n") + 1)) & added:
            continue
        if spec not in al:
            if _grep_l(rf"""(alias=|odoo\.define\(\s*["']){re.escape(spec)}\b""", moddir):
                continue
            qunit = os.path.isdir(os.path.join(src, "addons", "web", "static", "lib", "qunit"))
            cite = _cite(src, "addons/web/static/tests/helpers/utils.js", r"^export (async )?function getFixture") if qunit else None
            out.append((ln, "ERROR", "js-alias-import", f'no "{spec}" in this Odoo (no file of addons/web/static/lib declares '
                        f"alias={spec}; Hoot is 18+), so this test module never loads. "
                        + ("Here tests are QUnit: QUnit.module / QUnit.test with helpers from \"@web/../tests/helpers/utils\" "
                           f"({cite}), listed in 'web.qunit_suite_tests'" if cite else "Look it up: odoo-agent where --grep " + spec)))
            continue
        names = alias_exports(src, spec)
        if not names or len(names) < 5:
            continue
        for item in re.sub(r"//[^\n]*", "", m.group(1)).split(","):
            name = re.split(r"\s+as\s+", item.strip())[0]
            if name and name not in names:
                near = difflib.get_close_matches(name, sorted(names), 3, 0.6)
                out.append((ln, "ERROR", "js-alias-import", f'"{spec}" exports no {name} in this Odoo ({_rel(src, al[spec])}): '
                            "the import is undefined and the test throws" + (f". Close: {', '.join(near)}" if near else "")))
    # qunit-gone
    if lib and not os.path.isdir(os.path.join(src, "addons", "web", "static", "lib", "qunit")) and "hoot" in str(al):
        for ln in sorted(added):
            if ln <= len(tlines) and re.search(r"\bQUnit\.(module|test|skip|only|debug)\(", tlines[ln - 1]):
                cite = _cite(src, "addons/web/__manifest__.py", r"""['"]web\.assets_unit_tests['"]\s*:""")
                out.append((ln, "ERROR", "qunit-gone", "QUnit is not in this Odoo (addons/web/static/lib has no qunit): "
                            "QUnit is not defined and the test file fails to load. Write a Hoot test: import { describe, test, "
                            'expect } from "@odoo/hoot" in static/tests/*.test.js, listed in \'web.assets_unit_tests\''
                            + (f" ({cite})" if cite else "")))
                break
    # tours
    if re.search(r"""category\(\s*["']web_tour\.tours["']\s*\)""", text):
        steps, tour, scite, tcite = tour_schema(src)
        actions, acite = tour_actions(src)
        own = [text] + [_read(f) for f in _grep_l(r"patch\((RunningTourActionHelper|TourHelpers)\.prototype", moddir)]
        actions = actions | {n for t in own for n in _helper_methods(t)}
        calls = []
        for c in re.finditer(r"""category\(\s*["']web_tour\.tours["']\s*\)\s*\.add\(""", text):
            depth, i = 1, c.end()
            while i < len(text) and depth:
                depth += {"(": 1, ")": -1}.get(text[i], 0)
                i += 1
            first = text.count("\n", 0, c.start()) + 1
            nxt = next((x for x in tlines[first:] if x.strip()), "")      # the tour object's own keys: its indentation
            calls.append((first, text.count("\n", 0, i) + 1, len(nxt) - len(nxt.lstrip())))
        for ln in sorted(added):
            code = tlines[ln - 1] if ln <= len(tlines) else ""
            m = re.match(r"\s*(\w+)\s*:", code)
            call = next((c for c in calls if c[0] < ln <= c[1]), None)
            if m and not call:
                m = None                               # website helpers (registerWebsitePreviewTour) take other options
            if m:
                ind = len(code) - len(code.lstrip())
                kind = "tour" if ind == call[2] else "step" if any(re.match(r"\s*trigger\s*:", x) for x in _siblings(tlines, ln)) else None
            if m and kind == "step" and steps and m.group(1) in OLD_STEP and m.group(1) not in steps and m.group(1) not in tour:
                out.append((ln, "ERROR", "tour-step-key", f"step key {m.group(1)}: not in this Odoo's tour StepSchema "
                            f"({scite}): every step is validated and the console.error fails the tour in a test. "
                            f"Use {OLD_STEP[m.group(1)]}; keys here: {', '.join(sorted(steps))}"))
            elif m and kind == "tour" and tour and m.group(1) in OLD_TOUR and m.group(1) not in tour and m.group(1) not in steps:
                out.append((ln, "WARN", "tour-key", f"tour key {m.group(1)}: not in this Odoo's TourSchema ({tcite}): the "
                            f"tours registry rejects it in debug mode. {OLD_TOUR[m.group(1)].capitalize()}; tour keys here: "
                            f"{', '.join(sorted(tour))}"))
            r = re.search(r"""\brun\s*:\s*["'`]([^"'`]*)""", code)
            if r and len(actions) >= 5:
                for todo in r.group(1).split("&&"):
                    act = (todo.strip().split() or [""])[0].split("(")[0]
                    if act and re.fullmatch(r"[a-z_]\w*", act) and act not in actions:
                        new = RUN_SWAP.get(act) if RUN_SWAP.get(act) in actions else None
                        near = [new] if new else difflib.get_close_matches(act, sorted(actions), 3, 0.6)
                        out.append((ln, "ERROR", "tour-run", f'run: "{act} ...": this Odoo\'s tour helper has no {act} '
                                    f"action ({acite}), the step throws and the tour fails. Use "
                                    f"{', '.join(near) if near else 'one of ' + ', '.join(sorted(actions))}"))
    if "/static/tests/" in path:
        out += _mail_models_hits(src, text, tlines, added, moddir, vfs or {})
    out += _list_widget_readonly(src, path, text, added, moddir, vfs or {})
    out += _button_template_loop(text, added, moddir, vfs or {})
    out += _double_input_hook(src, text, added)
    out += _confirm_no_cancel(src, text, added)
    # inline templates: xml`...`
    spans = [(text.count("\n", 0, m.start()) + 1, text.count("\n", 0, m.end()) + 1) for m in re.finditer(r"\bxml\s*`[^`]*`", text)]
    if spans:
        out += _owl_template_hits(src, tlines, added, spans, text)
    return out


# ── list-widget-readonly: a list row that is not in edition gets readonly=true from Field (17:230, 18:423, 19:464,
# 20:474 of web/static/src/views/fields/field.js: `readonly: readonly || !record.isInEdition || false, ...propsFromNode`):
# only a widget whose extractProps returns its own readonly (priority: readonly: dynamicInfo.readonly) edits there ──
FIELD_REG = re.compile(r"""registry\.category\(\s*["']fields["']\s*\)\s*\.add\(\s*["']([\w.]+)["']""")


def _list_widget_readonly(src, path, text, added, moddir, vfs):
    field_cite = _cite(src, "addons/web/static/src/views/fields/field.js", r"readonly: readonly \|\| !record\.isInEdition")
    regs = [(m.group(1), text.count("\n", 0, m.start()) + 1) for m in FIELD_REG.finditer(text)]
    if not regs or not added or not field_cite or not moddir:
        return []
    web = "addons/web/static/src/"
    auto = _cite(src, web + "model/relational_model/record.js", r"const save = !this\.isInEdition")
    # the widget's own templates (its static template names, in any folder of the module), not its neighbours'
    tnames = re.findall(r"""\btemplate\s*=\s*["']([\w.]+)["']""", text)
    tmpl = " ".join(b for b in (_read(f) for f in glob.glob(os.path.join(moddir, "static", "**", "*.xml"), recursive=True))
                    if any(re.search(rf"""t-name=["']{re.escape(n)}["']""", b) for n in tnames))
    props_at = text.find("extractProps")
    both = text + tmpl
    # the edit runs only when !props.readonly: an edit getter (isEditable, canEdit) or an if around the edit in the
    # JS. "isInEdition ? !props.readonly : true" or "autosave || !props.readonly" is a rule of the widget's own;
    # !props.readonly in a flag that is no edit (canOpen, a hotkey's isAvailable) or a template t-if that hides a
    # picker only hides that bit: the widget still shows its value in the row, as core's fields do
    gate = re.compile(r"(\bif\s*\(\s*|\bget\s+\w*[Ee]dit\w*\s*\(\s*\)\s*\{\s*return\b[^;{}]*)$")
    gated = any(not re.search(r"(\|\||\?)\s*$", text[max(0, m.start() - 6):m.start()])
                and not re.match(r"\s*(\|\||\?)", text[m.end():]) and gate.search(text[max(0, m.start() - 200):m.start()])
                # a display getter that formats the readonly cell its own way edits nothing (hr_payroll
                # amount_with_rule_unit_field: get formattedValue() { if (!this.props.readonly) return super... })
                and not re.search(r"get\s+\w*[Ff]ormat\w*\s*\(\s*\)\s*\{[^{}]*$", text[max(0, m.start() - 200):m.start()])
                for m in re.finditer(r"!\s*(?:this\.)?props\.readonly\b", text)) and not (
        props_at >= 0 and re.search(r"\breadonly\s*:", text[props_at:]))
    # the early return is the same gate: `if (this.props.readonly) return;` before the edit (a 19 U-A widget; the rule
    # did not see it and the agent found the readonly row by itself in the browser, 2 min)
    early = re.compile(r"if\s*\(\s*(?:this\.)?props\.readonly\s*\)\s*(?:\{\s*)?return\b")
    gated = gated or bool(early.search(text)) and not (props_at >= 0 and re.search(r"\breadonly\s*:", text[props_at:]))
    # 17-19: record.update() of a row that is not in edition only changes the value in the browser (counted below
    # only for a widget that does edit in that row)
    unsaved = not auto and "record.update(" in text and not re.search(r"\bsave\s*[:},]|\.save\(", text)
    # an isEditable override that leans on props.readonly (in a core field reused: `extends ProgressBarField`,
    # `...progressBarField`): the row's readonly still reaches the component and core's input saves through it, so no
    # override makes the cell edit. A subclass that overrides no isEditable shows the value in the row as core does
    own_ro = props_at >= 0 and re.search(r"\breadonly\s*:", text[props_at:])
    # an isEditable with an alternative of its own (`!this.props.readonly || this.env.config.viewType === "list"`)
    # edits the readonly row: core's input then saves itself (shouldSave: props.readonly). Proven in a browser on 17
    # and 20: the value saved in place; its one fault is Enter (below)
    own_rule = re.search(r"get\s+isEditable\s*\(\s*\)\s*\{[^}]*props\.readonly[^}]*\|\|[^}]*\}", text)
    overrides = not own_ro and not own_rule and re.search(r"get\s+isEditable\s*\(\s*\)\s*\{[^}]*props\.readonly", text) and re.search(
        r"isEditable|props\.readonly|record\.update\(|<input|t-on-change|useInputField|\.\.\.\s*\w+Field\b", both)
    # a widget that edits WHILE readonly itself (its own inline editor: props.readonly && ..., the click stopped, the
    # value saved with record.update) works too: core's subclass is fine then
    handles_ro = re.search(r"props\.readonly\s*&&|if\s*\(\s*(?:this\.)?props\.readonly\s*\)(?!\s*(?:\{\s*)?return\b)", text) and \
        "stopPropagation" in both and "record.update(" in text
    overrides = overrides and not handles_ro
    # a widget that does edit in the row (its own readonly rule, or its own editor for the readonly row) through an
    # <input>: keydown bubbles to the list cell, and Enter on a row not in edition opens the record
    # (onCellKeydownReadOnlyMode), so the input must stop its keydown. Its template may sit in any folder of the module
    edits_row = (props_at >= 0 and re.search(r"dynamicInfo\.readonly|\breadonly\s*:", text[props_at:])) or handles_ro \
        or own_rule \
        or re.search(r"props\.readonly\s*&&\s*!|!\s*(?:this\.)?props\.readonly\s*\|\||viewType\s*===?\s*[\"']list[\"']\s*\|\||"
                     r"shouldSave\s*:[^\n]*(?:viewType|autosave)|props\.autosave\s*\|\||"
                     r"if\s*\(\s*!\s*this\.isEditable\s*\)\s*\{[^}]*stopPropagation", text)
    # ^ the readonly row edited another way: an option that lifts readonly (props.readonly && !props.autosave), or the
    # list view type itself (viewType === "list" / !readonly || isInList); 3 U-A answers did, and Enter opened the record
    # a core field reused (import from @web/views/fields/...): its input is in core's template, not the module's
    for imp in re.findall(r"""from\s+["']@web/(views/fields/[\w/]+)["']""", text):
        tmpl += " " + _read(os.path.join(src, "addons", "web", "static", "src", imp + ".xml"))
    unsaved = unsaved and edits_row
    enter = edits_row and re.search(r"<input\b", text + tmpl) and not _stops_keydown(text, tmpl)
    if not (gated or unsaved or overrides or enter):
        return []
    lists = []
    for f in glob.glob(os.path.join(moddir, "**", "*.xml"), recursive=True):
        if "/static/" in f:
            continue
        body = "\n".join(vfs[f]) if f in vfs else _read(f)
        lists += [(f, m.group(0)) for m in re.finditer(r"<(list|tree)\b[^>]*>.*?</\1>", body, re.S)
                  # multi_edit: a selected row is in edition, its cells edit
                  if not re.search(r"\b(editable|multi_edit)=", m.group(0).split(">", 1)[0])]
    prio = _cite(src, web + "views/fields/priority/priority_field.js", r"readonly: dynamicInfo\.readonly")
    stop = _cite(src, web + "views/fields/priority/priority_field.xml", r"t-on-click[.\w]*\.stop")
    opens = _cite(src, web + "views/list/list_renderer.js", r"this\.props\.openRecord\(record")
    save = (f"record.update() saves a record that is not in edition by itself here ({auto})" if auto else
            "save it yourself: record.update(changes, { save: true }) (core's priority: "
            f"{_cite(src, web + 'views/fields/priority/priority_field.js', r'save: this.props.autosave')})")
    # the working shape, as core's priority does it, in this version's own form (shown, not described: models given only
    # the rule kept overriding isEditable)
    save_line = ("await this.props.record.update({ [this.props.name]: value });   // saves itself here" if auto else
                 "await this.props.record.update({ [this.props.name]: value }, { save: true });")
    shape = (" The shape that works: a component whose descriptor has "
             "extractProps: (fieldInfo, dynamicInfo) => ({ readonly: dynamicInfo.readonly }) (or a subclass with its own "
             "editor for the readonly row: props.readonly && ...); a click handler: "
             "if (this.props.readonly) return; ev.stopPropagation(); this.state.editing = true; (the template shows an "
             f"<input t-if=\"state.editing\"> or the text); on change: {save_line}; and the input stops its own "
             "keydown (t-on-keydown with ev.stopPropagation(), Enter commits): a key that bubbles to the list cell opens "
             "the record on Enter (list_renderer onCellKeydownReadOnlyMode)")
    out = []
    for name, ln in regs:
        used = next((f for f, body in lists if re.search(rf"""widget=["']{re.escape(name)}["']""", body)), None)
        if used and not (gated or unsaved or overrides):
            keys = _cite(src, web + "views/list/list_renderer.js", r"^\s*onCellKeydownReadOnlyMode\(")
            out.append((ln, "WARN", "list-widget-readonly",
                        f"widget {name} edits in a list that is not editable ({os.path.relpath(used, moddir)}) through "
                        "an <input>, but nothing handles its keydown: the key bubbles to the list cell, and Enter on a "
                        f"row that is not in edition opens the record ({keys}: onCellKeydownReadOnlyMode, case \"enter\" calls openRecord). Stop it on "
                        "the input: t-on-keydown=\"onKeydown\" with ev.stopPropagation(), and on Enter commit the value "
                        "yourself (blur the input or call record.update)."))
        elif used:
            why = ("so Field gives the widget readonly=true ({}) and its !props.readonly branch never runs: the cell "
                   "cannot be edited in place".format(field_cite) if gated else
                   "so Field still gives the component readonly=true ({}): overriding isEditable or reusing a core "
                   "field's input does not make the cell edit and save in place".format(field_cite) if overrides else
                   "so record.update() there changes the value in the browser only: nothing is saved")
            out.append((ln, "WARN", "list-widget-readonly",
                        f"widget {name} is used in a list that is not editable ({os.path.relpath(used, moddir)}): a row "
                        f"there is not in edition, {why}. If the user wants to edit in the cell, let the widget decide "
                        "its own readonly like core's priority stars: extractProps returns readonly: dynamicInfo.readonly "
                        f"(the view's readonly rule only, {prio}); stop the click (t-on-click.stop, {stop}) or the row "
                        f"opens the record ({opens}); {save}." + shape))
    return out



def _stops_keydown(text, tmpl):
    """An input's keydown kept from the list cell: t-on-keydown.stop, or a handler that calls stopPropagation. A handler
    that only blurs on Enter still lets the key reach the row, which opens the record (a U-A module did exactly that)."""
    stop = re.compile(r"stop(?:Immediate)?Propagation")
    for mods, value in re.findall(r"""t-on-keydown((?:\.\w+)*)=["']([^"']*)""", text + tmpl):
        if ".stop" in mods or stop.search(value):    # .stop, or an inline (ev) => ev.stopPropagation()
            return True
        name = re.sub(r"^this\.", "", value.strip())
        m = re.search(rf"^\s*(?:async\s+)?{re.escape(name)}\s*\([^)]*\)\s*\{{(.*?)^\s{{0,4}}\}}", text, re.M | re.S) \
            if re.fullmatch(r"\w+", name) else None
        if m and stop.search(m.group(1)):
            return True
    return bool(re.search(r"addEventListener\(\s*[\"']keydown[\"'][^;]*stop(?:Immediate)?Propagation", text, re.S))

# ── Hoot tests of a module that depends on mail: hoot-mail-models ──
# views and the web client: a bare component (mountWithCleanup) starts no mail service that reads mail models
MOUNT = re.compile(r"\b(mountView|mountViewInDialog|mountWebClient)\s*\(")


@functools.lru_cache(maxsize=None)
def _core_depends(src):
    return {os.path.basename(os.path.dirname(m)): _depends(m) for root in _addon_roots(src)
            for m in glob.glob(os.path.join(root, "*", "__manifest__.py"))}


def _mail_chain(src, moddir, vfs):
    """[module, ..., 'mail'] when the module depends on mail through its depends, else None. Hoot loads the test's
    addon with every module it depends on (web/static/tests/_framework/module_set.hoot.js), mail's services too."""
    man = os.path.join(moddir, "__manifest__.py")
    try:
        mine = ast.literal_eval("\n".join(vfs[man]) if man in vfs else _read(man)).get("depends", [])
    except (ValueError, SyntaxError, AttributeError):
        return None
    deps = dict(_core_depends(src))
    for m in glob.glob(os.path.join(os.path.dirname(moddir), "*", "__manifest__.py")):   # the project's own modules
        deps.setdefault(os.path.basename(os.path.dirname(m)), _depends(m))
    seen, todo = set(), [[os.path.basename(moddir), d] for d in mine]
    while todo:
        chain = todo.pop(0)
        if chain[-1] == "mail":
            return chain
        if chain[-1] not in seen:
            seen.add(chain[-1])
            todo += [chain + [d] for d in deps.get(chain[-1], [])]
    return None


def _mail_models_hits(src, text, tlines, added, moddir, vfs):
    cite = _cite(src, "addons/mail/static/tests/mail_test_helpers.js", r"^export function defineMailModels\b")
    if not cite or not moddir or re.search(r"\b(defineMailModels|mailModels)\b", text):
        return []
    # a helper file (no test or describe of its own: core's documents views helpers, sign's action_utils) mounts for
    # the test file that imports it, and that file defines the models
    if not re.search(r"\b(test|describe)(\.\w+)*\s*\(", text):
        return []
    # models of another file (defineProjectModels() calls defineMailModels, hrModels spreads mailModels) may have them
    if re.search(r"""import\s*\{[^}]*\b\w+Models\b[^}]*\}\s*from\s*["'](?!@web/)""", text):
        return []
    ln = next((n for n in sorted(added) if n <= len(tlines) and MOUNT.search(tlines[n - 1])), None)
    chain = ln and _mail_chain(src, moddir, vfs)
    if not chain:
        return []
    return [(ln, "ERROR", "hoot-mail-models", f"this module depends on mail ({' -> '.join(chain)}), so Hoot starts "
             "mail's services with this test and they ask the mock server for mail models it does not have: the test "
             'fails with "Cannot find a definition for model discuss.channel" (an unverified error). Call '
             'defineMailModels() from "@mail/../tests/mail_test_helpers" at the top of the file, next to your '
             f"defineModels([...]) ({cite}), as core tests of mail-dependent modules do")]


# ── Python tests: test-helper-args ──
@functools.lru_cache(maxsize=None)
def test_methods(src):
    """{method: (keyword names, takes **kw, cite)} of BaseCase / TransactionCase / HttpCase in odoo/tests/common.py."""
    f = os.path.join(src, "odoo", "tests", "common.py")
    try:
        tree = ast.parse(_read(f))
    except SyntaxError:
        return {}
    out = {}
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef) and n.name in ("BaseCase", "TransactionCase", "HttpCase")):
        for fn in (n for n in cls.body if isinstance(n, ast.FunctionDef)):
            a = fn.args
            out[fn.name] = (frozenset(x.arg for x in a.posonlyargs + a.args + a.kwonlyargs), a.kwarg is not None,
                            f"odoo/tests/common.py:{fn.lineno}")
    return out


def check_tests_py(src, path, lines, added):
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    meths, out = test_methods(src), []
    own = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    if len(meths) < 20:
        return []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and node.lineno in added and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "self"):
            continue
        name = node.func.attr                      # a helper name no class defines: verify_version_traps test-helper
        if name in own:
            continue                               # the test class has its own authenticate(*, db=None) ...
        if name in meths and name in ("url_open", "start_tour", "browser_js", "authenticate", "make_jsonrpc_request", "opener"):
            known, kw, cite = meths[name]
            for k in node.keywords:
                if k.arg and not kw and k.arg not in known:
                    out.append((node.lineno, "ERROR", "test-helper-args", f"self.{name}(..., {k.arg}=...): {name} of this Odoo "
                                f"takes no {k.arg} ({cite}: {', '.join(sorted(known - {'self'}))}), TypeError when the test "
                                "runs" + (": use method='HEAD'" if k.arg == "head" and "method" in known else "")))
    if "allow_pdf_render" in meths:
        # a real PDF in a TransactionCase: wkhtmltopdf asks this server for the CSS and waits forever for the test lock
        common = open(os.path.join(src, "odoo", "tests", "common.py"), encoding="utf-8").read()
        cite = f"odoo/tests/common.py:{common[:common.index('def allow_pdf_render')].count(chr(10)) + 1}"
        for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
            if any("HttpCase" in ast.unparse(b) for b in cls.bases):
                continue                           # HttpCase lets the renderer in by itself
            for fn in (n for n in cls.body if isinstance(n, ast.FunctionDef)):
                body = ast.unparse(fn)
                if "force_report_rendering" not in body or "allow_pdf_render" in body:
                    continue
                # no wkhtmltopdf runs: the PDF engine patched, or the record's own attached file printed (account's
                # original vendor bill report reads message_main_attachment_id); a call in assertRaises fails first
                if re.search(r"_run_pdf_engine|_run_wkhtmltopdf|message_main_attachment_id", body):
                    continue
                raises = {ln for w in ast.walk(fn) if isinstance(w, ast.With)
                          and any("assertRaises" in ast.unparse(i.context_expr) for i in w.items)
                          for ln in range(w.lineno, w.end_lineno + 1)}
                for c in ast.walk(fn):
                    if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr in (
                            "_render_qweb_pdf", "_render") and c.lineno in added and c.lineno not in raises:
                        out.append((c.lineno, "ERROR", "pdf-render-hang", "a real PDF (force_report_rendering) in a "
                                    "TransactionCase hangs: wkhtmltopdf waits for the test lock until the run is killed. "
                                    f"Render it inside `with self.allow_pdf_render():` ({cite}), "
                                    "as core does"))
    return out



# ── button-template-loop: web.ListView (and KanbanView) t-call {{ props.buttonTemplate }} inside themselves (17:13,
# 18:13, 19:16, 20:8 of list_controller.xml); a buttonTemplate naming a primary copy of the WHOLE view template calls
# the view again, which calls it again: the page hangs and the list never shows (a 17 build) ──
BUTTON_TPL = re.compile(r"""\bbuttonTemplate\s*[:=]\s*["']([\w.]+)["']""")


def _button_template_loop(text, added, moddir, vfs):
    names = {m.group(1): text.count("\n", 0, m.start()) + 1 for m in BUTTON_TPL.finditer(text)}
    names = {n: ln for n, ln in names.items() if ln in added}
    if not names or not moddir:
        return []
    whole = {}
    for root, _dirs, files in os.walk(os.path.join(moddir, "static")):
        for f in files:
            if f.endswith(".xml"):
                p = os.path.join(root, f)
                body = "\n".join(vfs[p]) if p in vfs else _read(p)
                for m in re.finditer(r"<t\b[^>]*>", body):
                    tag = m.group(0)
                    name = re.search(r't-name="([\w.]+)"', tag)
                    base = re.search(r't-inherit="(web\.(?:ListView|KanbanView))"', tag)
                    if name and base:
                        whole[name.group(1)] = base.group(1)
    return [(ln, "ERROR", "button-template-loop", f"buttonTemplate is {n}, a copy of the whole {whole[n]} template, "
             f"which calls its buttonTemplate inside itself: the view renders itself without end and the page hangs. "
             f"Make {n} inherit {whole[n]}.Buttons, or set it as the Controller's template instead")
            for n, ln in sorted(names.items(), key=lambda x: x[1]) if n in whole]


# ── double-input-hook: a subclass of a core field whose setup() (super.setup()) already binds useInputField to an input,
# binding a second useInputField to the same input: both commit every change, and the parent's update without save
# wins, so a value typed in a list row is never saved (an 18 U-A build; with its own t-ref instead it passed) ──
def _hook_keys(text):
    """(line, key) per useInputField({...}) call: the refName, the ref expression (20: ref: this.x), else 'input'."""
    out = []
    for m in re.finditer(r"\buseInputField\(\s*\{", text):
        depth, i = 1, m.end()
        while i < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        body = text[m.end():i]
        k = re.search(r"""\brefName\s*:\s*["'](\w+)["']|\bref\s*:\s*([\w.]+)""", body)
        out.append((text.count("\n", 0, m.start()) + 1, (k.group(1) or k.group(2)) if k else "input",
                    bool(re.search(r"\bshouldSave\s*:", body))))
    return out


def _double_input_hook(src, text, added):
    if "useInputField" not in text or not re.search(r"\bsuper\.setup\(", text):
        return []
    out = []
    for names, imp in re.findall(r"""import\s*\{([^}]*)\}\s*from\s*["']@web/(views/fields/[\w/]+)["']""", text):
        rel = f"addons/web/static/src/{imp}.js"
        core = _read(os.path.join(src, rel))
        for cls in re.findall(r"\b([A-Z]\w*)\b", names):
            if not re.search(rf"\bclass\s+\w+\s+extends\s+{cls}\b", text):
                continue
            theirs = {k for _ln, k, _s in _hook_keys(core)}
            # only a second hook that SAVES: core's own subclasses hook the same input again to swap parse / format
            # (20 mass_mailing FullRangePercentageField), and a ref the subclass makes anew (this.input = signal.ref())
            # is another input
            for ln, k, saves in _hook_keys(text):
                if ln in added and saves and k in theirs and not re.search(rf"{re.escape(k)}\s*=(?!=)", text):
                    out.append((ln, "ERROR", "double-input-hook",
                                f"{cls}.setup() ({_cite(src, rel, r'useInputField')}) already binds useInputField to this "
                                f"input ({k}), and super.setup() runs it: a second useInputField on the same input commits "
                                "every change twice and the parent's update without save wins, so a value typed in a "
                                "list row is never saved. Do not bind it again: override what the parent's hook calls "
                                "(its parse / format methods, the props its shouldSave reads), or give your own input "
                                "its own t-ref"))
    return out

def check_version_traps_js(ix, path, lines, added, moddir=None, vfs=None):
    src = getattr(ix, "src", None)
    if not src or not os.path.isdir(os.path.join(src, "odoo")):
        return []
    if os.path.basename(path) == "__manifest__.py":
        return check_manifest(src, path, lines, added, moddir)
    if path.endswith(".py") and "/tests/" in path:
        return check_tests_py(src, path, lines, added)
    if "/static/" not in path:
        return []
    if path.endswith(".js") and "/static/lib/" not in path:
        return check_js(src, path, lines, added, moddir, vfs)
    if path.endswith(".xml") and "/static/" in path:
        # the component's code beside its template: which names hold a proxy / useState object
        js = "\n".join(_read(os.path.join(os.path.dirname(path), f)) for f in sorted(os.listdir(os.path.dirname(path)))
                       if f.endswith(".js")) if os.path.isdir(os.path.dirname(path)) else ""
        return _owl_template_hits(src, lines, added, js_text=js)
    return []


# ── manifest-lint: Odoo's own lint test (test_lint/tests/test_manifests.py) fails on a checked key set to its default,
# a website of odoo.com or not https, a multi-line summary. It stops at the FIRST one, so a Gemini build needed three
# test runs for three manifest keys: all of them are said here, when the manifest is written. Read from this checkout:
# the defaults (_DEFAULT_MANIFEST in odoo/modules/module.py) and the checked keys (verified_keys of the test) ──
@functools.lru_cache(maxsize=None)
def _manifest_defaults(src):
    mod = _read(os.path.join(src, "odoo", "modules", "module.py"))
    test = _read(os.path.join(src, "odoo", "addons", "test_lint", "tests", "test_manifests.py"))
    m = re.search(r"^_DEFAULT_MANIFEST\s*=\s*(\{.*?^\})", mod, re.S | re.M)
    k = re.search(r"verified_keys\s*=\s*(\[.*?\])", test, re.S)
    if not m or not k:
        return {}, ()
    try:
        return ast.literal_eval(m.group(1)), tuple(ast.literal_eval(k.group(1)))
    except (ValueError, SyntaxError):
        return {}, ()


def _manifest_lint(src, tree, added, oca=False):
    # oca: the OCA template keeps 'installable': True in every manifest (its CI does not run test_lint)
    defaults, checked = _manifest_defaults(src)
    if not defaults:
        return []
    top = next((n for n in ast.walk(tree) if isinstance(n, ast.Dict)), None)
    out = []
    for k, v in zip(top.keys if top else [], top.values if top else []):
        if not (isinstance(k, ast.Constant) and k.lineno in added):
            continue
        try:
            val = ast.literal_eval(v)
        except ValueError:
            continue
        key = k.value
        why = None
        if key in checked and key in defaults and val == defaults[key] and not (oca and key == "installable"):
            why = f"{key} is set to its default ({val!r}): drop the key"
        elif key == "website" and val == "https://www.odoo.com":
            why = "website is odoo.com: use the author's own site, or drop the key"
        elif key == "website" and val and not str(val).startswith("https://"):
            why = f"website {val!r} is no https:// url"
        elif key == "summary" and isinstance(val, str) and "\n" in val:
            why = "summary has several lines: one short line"
        if why:
            out.append((k.lineno, "WARN", "manifest-lint", f"{why}. Odoo's own lint test fails on it (test_lint "
                        "test_manifests, which stops at the first one: every one is listed here)"))
    return out


# ── confirm-no-cancel: a 19 UI build passed cancelLabel alone and saw in its screenshot that the dialog had no Cancel
# button (the template shows it only with props.cancel); read from this checkout's template ──
def _confirm_no_cancel(src, text, added):
    tpl = _read(os.path.join(src, "addons", "web", "static", "src", "core", "confirmation_dialog", "confirmation_dialog.xml"))
    if not re.search(r't-if="(this\.)?props\.cancel"', tpl):
        return []
    out = []
    for m in re.finditer(r"\bConfirmationDialog\s*,\s*\{", text):
        depth, i = 1, m.end()
        while depth and i < len(text):
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        props, ln = text[m.end():i], text.count("\n", 0, m.start()) + 1
        # ...this.archiveDialogProps: spread props may carry cancel (project analytic_account_form_controller: the
        # form's archive dialog props have it)
        if ln in added and re.search(r"\bcancelLabel\s*:", props) and not re.search(r"\bcancel\s*[:(,}]|\bcancel\s*$", props, re.M) \
                and "..." not in props:
            out.append((ln, "WARN", "confirm-no-cancel", "ConfirmationDialog gets cancelLabel but no cancel: this Odoo's "
                        "confirmation_dialog.xml renders the Cancel button only when props.cancel is set, so the dialog "
                        "has no Cancel button. Pass cancel: () => {} (or the code to run on cancel)"))
    return out
