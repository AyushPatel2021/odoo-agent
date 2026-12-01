"""Incremental odoo-check: a module's verify ran 17 times in one build at ~1 min each (every file's checks walk the
whole module). The findings of each file are kept with a hash of its text, and a run checks again only

  - the files whose text changed, and every file that names a model one of them names (a view and its model's
    Python, a wizard and the model it writes, an access row and its model: `x.y` and `model_x_y` are one name),
  - everything, when a file came or went, a manifest / __init__.py / .csv changed, or anything else the findings can
    depend on changed: the checks themselves, the Odoo checkout's commit, the project card, git HEAD and the diff
    base, the ODOO_AGENT_* environment.

ODOO_AGENT_NO_VERIFY_CACHE=1 checks everything.
"""
import glob
import hashlib
import json
import os
import re
import subprocess

MODEL = re.compile(r"""['">]\s*([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+)\s*['"<]|\bmodel_(?!id\b)([a-z][a-z0-9_]+)""")
EXT = (".py", ".xml", ".js", ".csv", ".scss", ".css")
# the app icon / page pictures: the manifest's app-icon finding reads them (a changed icon.png kept the old "same
# picture as fleet" warning, while a fresh odoo-check said clean)
PICTURES = re.compile(r"/static/description/[^/]+\.(?:png|svg|jpe?g|gif|webp)$")
FULL = re.compile(r"(?:__manifest__|__init__)\.py$|\.csv$|/static/description/[^/]+\.(?:png|svg|jpe?g|gif|webp)$")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _sha(text):
    return hashlib.sha1(text.encode("utf-8", "surrogateescape")).hexdigest()


def _read(path):
    try:
        return open(path, encoding="utf-8", errors="surrogateescape").read()
    except OSError:
        return ""


# a 20 ir.access.csv names its model bare (`,demand.forecast.override,`): its rows' findings follow that model's Python
CSV_MODEL = re.compile(r"(?m)(?:^|,)([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+)(?=,|\s*$)")


# a view that extends another one: views of OTHER models are built on it (the variant form on the template form), so
# its button / field findings follow those models' Python, which it never names. Any model code change rechecks it
ANY_MODEL_CODE = "__model_code__"


def _refs(text):
    out = {(a or b).replace(".", "_") for a, b in MODEL.findall(text)} | {m.replace(".", "_") for m in CSV_MODEL.findall(text)}
    if re.search(r"name=['\"]inherit_id['\"]", text) or re.search(r"^class \w+\(models\.", text, re.M):
        out.add(ANY_MODEL_CODE)
    return sorted(out)


def _git_head(cwd):
    r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True)
    return r.stdout.strip()


def run_key(cwd, base, src, card):
    """Everything outside the checked files that the findings depend on."""
    tool = [(f, os.stat(f).st_mtime_ns, os.stat(f).st_size)
            for f in sorted(glob.glob(os.path.join(ROOT, "odoo_agent", "*.py"))) + [os.path.join(ROOT, "bin", "odoo-check")]]
    env = sorted((k, v) for k, v in os.environ.items() if k.startswith("ODOO_AGENT_") and k != "ODOO_AGENT_NO_VERIFY_CACHE")
    return _sha(repr((tool, env, cwd, base, _git_head(cwd), src and _git_head(src), card)))


def _universe(paths):
    """Every checkable file of the modules the paths belong to: a finding of one file can come from a file of its
    module that is not being checked (only w.js checked, the manifest that bundles it changed)."""
    mods, out = set(), set(paths)
    for p in paths:
        d = os.path.dirname(os.path.abspath(p))
        while d != "/" and not os.path.isfile(os.path.join(d, "__manifest__.py")):
            d = os.path.dirname(d)
        if d != "/":
            mods.add(d)
    for m in mods:
        for root, dirs, files in os.walk(m):
            dirs[:] = [x for x in dirs if not x.startswith((".", "__pycache__"))]
            out |= {os.path.join(root, f) for f in files if f.endswith(EXT) or PICTURES.search(os.path.join(root, f))}
    return sorted(out)


def checked(paths, check_file, key, side=None):
    """check_file(path) for each path, reusing the findings of files nothing changed for. `side`: a list check_file
    appends to (the findings left out as already there): kept per file too, so a reused file still counts them."""
    side = [] if side is None else side
    if os.environ.get("ODOO_AGENT_NO_VERIFY_CACHE"):
        return [f for p in paths for f in check_file(p)]
    from .disk_cache import BASE
    store = os.path.join(BASE, "verify-files", _sha(os.getcwd()) + ".json")       # one per folder checked from
    try:
        old = json.load(open(store))
    except (OSError, ValueError):
        old = {}
    every = _universe(paths)
    if old.get("key") != key or sorted(old.get("hashes", {})) != every:
        old = {"hashes": {}, "found": {}, "side": {}}   # a file came or went (or anything outside them changed)
    cur = {p: {"h": _sha(t), "refs": _refs(t)} for p, t in ((p, _read(p)) for p in every)}
    prev = old["hashes"]
    changed = [p for p in every if p not in prev or prev[p]["h"] != cur[p]["h"]]
    if not prev or any(FULL.search(p) for p in changed):
        dirty = set(paths)
    else:
        touched = {r for p in changed for r in cur[p]["refs"] + prev[p]["refs"]}
        # model code changes reach the views that extend others; Python files do not listen to each other's token
        listen = lambda p: set(cur[p]["refs"]) - ({ANY_MODEL_CODE} if p.endswith(".py") else set())  # noqa: E731
        dirty = set(changed) | {p for p in paths if touched & listen(p)}
    found, kept, kept_side = [], {}, {}
    for p in paths:
        n = len(side)
        if p in dirty or p not in old["found"]:
            got = check_file(p)
        else:
            got = [tuple(f) for f in old["found"][p]]
            side.extend(tuple(f) for f in old.get("side", {}).get(p, []))
        kept[p] = [list(f) for f in got]
        kept_side[p] = [list(f) for f in side[n:]]
        found += got
    try:
        os.makedirs(os.path.dirname(store), exist_ok=True)
        tmp = f"{store}.{os.getpid()}"
        json.dump({"key": key, "hashes": cur, "found": kept, "side": kept_side}, open(tmp, "w"))
        os.replace(tmp, store)
    except OSError:
        pass
    return found


def dep_files(moddir, roots):
    """(path, mtime_ns, size) of every file of the modules moddir depends on (its manifest 'depends', followed) that
    sit in one of these folders: an edit there changes what the module does."""
    import ast
    out, seen, todo = [], {os.path.basename(moddir)}, [moddir]
    while todo:
        try:
            deps = ast.literal_eval(open(os.path.join(todo.pop(), "__manifest__.py"), encoding="utf-8").read()).get("depends")
        except (OSError, ValueError, SyntaxError, AttributeError):
            continue
        for name in [n for n in deps or [] if isinstance(n, str) and n not in seen]:
            seen.add(name)
            d = next((os.path.join(r, name) for r in roots if os.path.isfile(os.path.join(r, name, "__manifest__.py"))), None)
            if not d:
                continue                              # core, or not on this path: the checkout key holds it
            todo.append(d)
            for root, dirs, files in os.walk(d):
                dirs[:] = [x for x in dirs if not x.startswith(".") and x != "__pycache__"]
                for f in files:
                    st = os.stat(os.path.join(root, f))
                    out.append((os.path.join(root, f), st.st_mtime_ns, st.st_size))
    return sorted(out)


# ── the whole answer again: verify was called again and again with nothing changed (17 reruns after zero edits in
# 10 builds). Same key, same files, same text in every file of their modules and of the project modules they depend
# on = the last answer, said to be one. The output is copied on its way out (it still goes to stdout as it comes) ──

class Run:
    def __init__(self, key, paths):
        import io
        import sys
        self.seen = self.rc = None
        self.real, self.path = sys.stdout, None
        if os.environ.get("ODOO_AGENT_NO_VERIFY_CACHE") or not paths:
            return
        from .disk_cache import BASE
        self.path = os.path.join(BASE, "verify-runs", _sha(os.getcwd()) + ".json")      # one per folder checked from
        every = _universe(paths)
        mods = sorted({os.path.dirname(p) for p in every if p.endswith("__manifest__.py")})
        self.key = _sha(repr((key, sorted(paths), [(p, _sha(_read(p))) for p in every],
                              [dep_files(m, [os.path.dirname(m)]) for m in mods])))
        try:
            old = json.load(open(self.path))
        except (OSError, ValueError):
            old = {}
        if old.get("key") == self.key:
            self.seen = (f"verify: nothing changed since the run at {old['at']}: same result (no file it checks "
                         f"changed; nothing was checked again):\n" + old["text"].rstrip("\n"))
            self.rc = old["rc"]
            return
        self.out, sys.stdout = io.StringIO(), self

    def write(self, s):
        self.out.write(s)
        return self.real.write(s)

    def flush(self):
        self.real.flush()

    def done(self, rc):
        """The answer was printed: keep it for the next call (never a crash of the check itself). -> rc"""
        import sys
        import time
        if sys.stdout is self:
            sys.stdout = self.real
        text = self.out.getvalue() if self.path and self.seen is None else ""
        if text and "Traceback (most recent call last)" not in text:
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                json.dump({"key": self.key, "at": time.strftime("%H:%M"), "text": text, "rc": rc}, open(self.path, "w"))
            except OSError:
                pass
        return rc
