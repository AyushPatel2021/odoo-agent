"""Import the module's Python package the way the server does, in a separate process with the checkout on
sys.path and no database: every ImportError / SyntaxError / NameError at import time (an odoo.* name this version does
not export, a typo, an SDK the server's Python does not have) is an install blocker, whatever name it is.

Odoo's own Python: the project card's `python:`, $ODOO_PYTHON, <checkout>/venv or .venv, the python of any project
card, then this one; the first that can `import odoo` here. Results are cached per module and file mtimes.
"""
import functools
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

SCRIPT = r"""
import sys, importlib, traceback, json
src, parent, mod = sys.argv[1:4]
sys.path.insert(0, src)
try:
    import odoo, odoo.addons
    from odoo import api, fields, models  # a real checkout (a test's fake one stops here)
except BaseException:
    print("NOODOO"); raise SystemExit
odoo.addons.__path__[:0] = [parent]
for p in sys.argv[4:]:
    odoo.addons.__path__.append(p)
print("ODOO_OK", flush=True)
try:
    importlib.import_module("odoo.addons." + mod)
except BaseException as e:
    tb = traceback.extract_tb(e.__traceback__)
    if isinstance(e, SyntaxError) and e.filename:
        tb.append(traceback.FrameSummary(e.filename, e.lineno or 1, "<module>"))
    print("FAIL " + json.dumps({"type": type(e).__name__, "msg": str(e).split("\n")[0][:300],
                                "frames": [(f.filename, f.lineno) for f in tb]}))
"""


def _candidates(src):
    from . import project
    card = project.find_card(src) or project.find_card(os.getcwd())
    out = [(card[0] if card else {}).get("python"), os.environ.get("ODOO_PYTHON"),
           os.path.join(src, "venv", "bin", "python"), os.path.join(src, ".venv", "bin", "python")]
    for f in sorted(glob.glob(os.path.join(project.cards_dir(), "*.md"))):
        m = re.search(r"^python:\s*(/\S+)", open(f, encoding="utf-8", errors="ignore").read(), re.M)
        out.append(m and m.group(1))
    return [p for p in dict.fromkeys(out + [sys.executable]) if p and os.path.exists(p)]


def _addons_paths(src):
    return [p for p in [os.path.join(src, "addons")] + sorted(glob.glob(os.path.join(src, "enterprise*")))
            if os.path.isdir(p)]


def _stamp(src, moddir):
    h = hashlib.sha1(f"{src}|{moddir}".encode())
    for root, dirs, files in os.walk(moddir):
        dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", "static", "i18n") and not d.startswith("."))
        for f in sorted(files):
            if f.endswith(".py"):
                p = os.path.join(root, f)
                h.update(f"{p}:{os.stat(p).st_mtime_ns}".encode())
    return h.hexdigest()


@functools.lru_cache(maxsize=None)
def import_result(src, moddir):
    """None when the package imports (or nothing can tell), else {type, msg, frames}."""
    stamp = _stamp(src, moddir)             # one cache file per (checkout, module): the latest result only
    cache = os.path.join(tempfile.gettempdir(), f"odoo-agent-import-{hashlib.sha1(f'{src}|{moddir}'.encode()).hexdigest()[:16]}.json")
    try:
        saved = json.load(open(cache))
        if saved["stamp"] == stamp:
            return saved["result"]
    except (OSError, ValueError, KeyError):
        pass
    result = None
    for py in _candidates(src):
        try:
            r = subprocess.run([py, "-c", SCRIPT, src, os.path.dirname(moddir), os.path.basename(moddir)] + _addons_paths(src),
                               capture_output=True, text=True, timeout=60, cwd=tempfile.gettempdir(),
                               env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        except (OSError, subprocess.TimeoutExpired):
            continue
        if "ODOO_OK" not in r.stdout:
            continue                                     # this python cannot run Odoo: try the next one
        fail = next((ln[5:] for ln in r.stdout.splitlines() if ln.startswith("FAIL ")), None)
        result = json.loads(fail) if fail else None
        break
    else:
        return None                                      # no usable python: say nothing
    try:
        json.dump({"stamp": stamp, "result": result}, open(cache, "w"))
    except OSError:
        pass
    return result


def check_import(ix, path, moddir, vfs):
    """The import failure, reported on the deepest frame inside the module when that is the file being checked."""
    if vfs or not ix or not getattr(ix, "src", None):
        return []                                        # a proposed patch is not on disk: nothing to import
    res = import_result(ix.src, moddir)
    if not res:
        return []
    frames = [(f, ln) for f, ln in res["frames"] if f and os.path.abspath(f).startswith(moddir + os.sep)]
    if not frames or os.path.abspath(frames[-1][0]) != os.path.abspath(path):
        return []
    if res["type"] == "SyntaxError":
        return []                                        # the per-line check already reports [syntax] on this file
    line, msg = frames[-1][1] or 1, f"{res['type']}: {res['msg']}"
    mod = os.path.basename(moddir)
    if _circular_artefact(ix.src, res["msg"]):
        return []
    # a name the module itself has to provide (a file or a class not written yet): the module is half written
    m = re.search(r"No module named '(odoo\.addons\.(\w+)[\w.]*)'", res["msg"]) or \
        re.search(r"cannot import name '(\w+)' from (?:partially initialized module )?'odoo\.addons\.(\w+)[\w.]*'", res["msg"])
    if m and m.group(2) == mod:
        from .own_module import PENDING
        return [(line, "ERROR", "import", f"imports {m.group(1)}: {PENDING} (write it, or fix the import); until then "
                                          "the module does not load")]
    return [(line, "ERROR", "import", f"importing the module fails here ({msg}): the server cannot load it, the "
                                      "install stops. Fix this line (look the name up with odoo_where / odoo-agent where)")]


def _circular_artefact(src, msg):
    """'cannot import name X from partially initialized module M' for an X that M defines: a cycle of importing one
    module alone, outside a loaded server (core 20 odoo.tools.partner_identifiers), not a missing name."""
    m = re.search(r"cannot import name '(\w+)' from partially initialized module '([\w.]+)'", msg)
    if not m:
        return False
    base = os.path.join(src, *m.group(2).split("."))
    for f in (base + ".py", os.path.join(base, "__init__.py")):
        try:
            text = open(f, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        name = re.escape(m.group(1))
        return bool(re.search(rf"^(?:{name}\s*[:=]|(?:async\s+)?def\s+{name}\b|class\s+{name}\b)", text, re.M)
                    or re.search(rf"^(?:from\s+\S+\s+)?import\s[^\n]*\b{name}\b", text, re.M))
    return False
