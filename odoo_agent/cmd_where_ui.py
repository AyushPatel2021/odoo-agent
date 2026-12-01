"""`where` for the front end: a SCSS / CSS variable, a CSS class, a static file's asset bundles.

  odoo-agent where '$o-brand-primary'     where the SCSS variable is defined (value) and how often it is used
  odoo-agent where --o-navbar-height      the same for a CSS custom property
  odoo-agent where .o_form_label          the style rules that select the class, and the templates that put it on
  odoo-agent where <module>/static/x.js   the asset bundles that load the file (or: in no bundle, never loaded)

They used to answer "model ... does not exist", and the agent went to grep -r over the whole source.
"""
import ast
import fnmatch
import os
import re
import subprocess
import sys

from . import project


def _mods(ix):
    """{module dir: is core} of the active modules (the project's and core)."""
    return {os.path.join(r, m): project.is_core(r, ix.src) for r, m in ix.q("select root, module from active")
            if os.path.isdir(os.path.join(r, m))}


def _grep(pattern, dirs, includes):
    args = ["grep", "-rnE", *[f"--include={i}" for i in includes], "--", pattern, *sorted(dirs)]
    return subprocess.run(args, capture_output=True, text=True).stdout.splitlines()


def _rel(ix, line):
    return line[len(ix.src) + 1:] if ix.src and line.startswith(ix.src + os.sep) else line


def _spread(ix, lines, mods, cap=12):
    """The project's lines first, then at most 2 per core module."""
    own = [ln for ln in lines if not mods.get(_mod_of(ln, mods), True)]
    per, core = {}, []
    for ln in lines:
        d = _mod_of(ln, mods)
        if mods.get(d, True) and per.setdefault(d, 0) < 2:
            per[d] += 1
            core.append(ln)
    return ["  " + _rel(ix, ln).strip()[:220] for ln in (own[:cap] + core)[:cap + 6]]


def _mod_of(line, mods):
    f = line.split(":", 1)[0]
    return next((d for d in mods if f.startswith(d + os.sep)), "")


def variable(ix, name):
    mods = _mods(ix)
    esc = re.escape(name)
    defs = _grep(rf"(^|[;{{\s]){esc}\s*:", mods, ["*.scss", "*.css"])
    uses = [ln for ln in _grep(rf"{esc}([^A-Za-z0-9_-]|$)", mods, ["*.scss", "*.css", "*.js", "*.xml"])
            if ln not in defs]
    if not defs and not uses:
        print(f"NOT FOUND: no style file of the active modules defines or uses {name}")
        sys.exit(1)                                 # the CLI keeps only exits (as cmd_where's NOT FOUND)
    print(f"# {name}  ({len(defs)} definition(s), {len(uses)} use(s); the project's first)")
    if defs:
        print("defined:")
        print("\n".join(_spread(ix, defs, mods)))
    elif name.startswith("--"):
        print(f"no stylesheet defines {name}: it is set by code or a template at run time (search the name), or "
              f"look up the SCSS variable: where '${name[2:]}'")
    if uses:
        print("used:")
        print("\n".join(_spread(ix, uses, mods, cap=8)))
    return 0


def css_class(ix, name):
    mods = _mods(ix)
    cls = re.escape(name.lstrip("."))
    rules = _grep(rf"\.{cls}([^A-Za-z0-9_-]|$)", mods, ["*.scss", "*.css"])
    marks = [ln for ln in _grep(rf"(^|[^A-Za-z0-9_-]){cls}([^A-Za-z0-9_-]|$)", mods, ["*.xml", "*.js"])
             if re.search(r"class", ln.split(":", 2)[-1], re.I)]
    if not rules and not marks:
        print(f"NOT FOUND: no style rule or template of the active modules uses the class {name}")
        sys.exit(1)                                 # the CLI keeps only exits (as cmd_where's NOT FOUND)
    print(f"# {name}  ({len(rules)} style rule line(s), {len(marks)} template / component line(s); the project's first)")
    if rules:
        print("styled in:")
        print("\n".join(_spread(ix, rules, mods)))
    if marks:
        print("put on elements in:")
        print("\n".join(_spread(ix, marks, mods, cap=8)))
    return 0


def _assets(manifest):
    try:
        data = ast.literal_eval(open(manifest, encoding="utf-8", errors="ignore").read())
    except (OSError, SyntaxError, ValueError):
        return {}
    assets = data.get("assets") if isinstance(data, dict) else None
    return assets if isinstance(assets, dict) else {}


def bundles(ix, path):
    """The bundles whose manifest entries match the file (module/static/... relative to its addons root)."""
    # as given, or relative to the checkout or an addons root (manifests write module/static/...)
    full = next((os.path.abspath(c) for c in [path, os.path.join(ix.src or "", path),
                                               *[os.path.join(r, path) for r in getattr(ix, "roots", []) or []]]
                 if os.path.isfile(c)), "")
    if not full:
        from .cmd_show import missing_path
        print(missing_path(ix, path))
        sys.exit(1)                                 # the CLI keeps only exits (as cmd_where's NOT FOUND)
    d = os.path.dirname(full)
    while d != "/" and not os.path.isfile(os.path.join(d, "__manifest__.py")):
        d = os.path.dirname(d)
    if d == "/":
        print(f"{path} is not inside a module")
        sys.exit(1)                                 # the CLI keeps only exits (as cmd_where's NOT FOUND)
    rel = os.path.relpath(full, os.path.dirname(d))          # module/static/src/x.js, as manifests write it
    hits, removed = [], []
    for mod in dict.fromkeys([d, *_mods(ix)]):         # its own manifest first (a module being written is not active yet)
        for bundle, entries in _assets(os.path.join(mod, "__manifest__.py")).items():
            for e in entries if isinstance(entries, list) else []:
                op, pat = ("add", e) if isinstance(e, str) else (e[0], e[-1]) if isinstance(e, (list, tuple)) and e else (None, None)
                if not isinstance(pat, str) or op == "include":
                    continue
                # glob semantics: '**/' also matches no folder at all (src/**/* holds src/x.js)
                if fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(rel, pat.replace("**/", "")):
                    (removed if op == "remove" else hits).append(f"  {bundle}  (manifest of {os.path.basename(mod)}: "
                                                                 f"{'' if op == 'add' else op + ' '}{pat})")
    if not hits:
        print(f"{rel}: in NO asset bundle: it is never loaded. Add it to the 'assets' of "
              f"{os.path.basename(d)}/__manifest__.py (backend code: 'web.assets_backend'; tests: "
              "'web.assets_unit_tests' or 'web.assets_tests')")
        sys.exit(1)                                 # the CLI keeps only exits (as cmd_where's NOT FOUND)
    print(f"{rel} is loaded by:")
    print("\n".join(dict.fromkeys(hits)))
    if removed:
        print("and taken out of:")
        print("\n".join(dict.fromkeys(removed)))
    return 0


def run(ix, arg):
    """-> exit code, or None when arg is not a front-end name (then `where` looks for a model)."""
    if arg.startswith("$") or arg.startswith("--"):
        return variable(ix, arg)
    if re.fullmatch(r"\.[A-Za-z_][\w-]*", arg):
        return css_class(ix, arg)
    if "/static/" in arg or arg.endswith((".js", ".scss", ".css")) and os.sep in arg:
        return bundles(ix, arg)
    return None
