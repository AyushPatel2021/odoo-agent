"""Core mode: checking Odoo's own community / enterprise modules drops the HOUSE rules (conventions for the user's
modules: help=, the 'Part of Odoo' header, tests, one model per file, ...). Odoo's own code does not follow them, and
a sweep of every 18 / 19 / 20 core module made them most of the findings. Every other rule stays on.

Core = a module folder directly in the checkout's odoo/addons, addons or enterprise tree (a folder holding
web_enterprise), and tracked by that tree's git when it is a git checkout. A custom folder inside the checkout
(custom_project/, custom_modules/) or a module of yours copied into addons/ (untracked) keeps every rule.
"""
import functools
import os
import re
import subprocess

from .project import find_source

HOUSE = frozenset({"help", "help-needed", "identity", "tests", "one-model", "command", "js-test", "manifest-lint",
                   "demo-ref", "wizard-dir", "wizard-view-dir", "label-case",
                   # layout / convention rules: Odoo's own views and settings follow Odoo's own layout
                   "xpath-position", "state-field", "settings-box", "settings-menu", "settings-on-company",
                   # a question for the user's own change; Odoo's own branching on one value is its design
                   "selection-family",
                   # UI and convention choices (whole core sweep: every finding of these on core was STYLE or a
                   # false alarm, never a bug): Odoo's own views, buttons and constraint style are Odoo's design
                   "active-shown", "app-icon-none", "avatar-img", "button-colour", "constrains-usererror", "core-views",
                   "create-multi", "negative-move", "schedule", "smart-button", "stable-new-field", "stat-button",
                   "statusbar",
                   # one Odoo module setting another's record at install is Odoo's own setup (later changes ship as
                   # upgrade scripts); the rule still guards the user's modules
                   "noupdate-override",
                   # "justify it in a comment" is a convention for the user's code; every core commit read by hand was
                   # deliberate (around an external call, framework cursors, crons)
                   "commit",
                   # core's public routes are outside-service callbacks and anonymous visitors by design; a search on a
                   # non-stored field core writes against its own search method
                   "public-user", "search-unstored",
                   # labels of a selection that are its own keys (a legal 0 / 50 / 100 % set): Odoo's wording choice
                   "digit-selection",
                   # house conventions for the user's code; every core row was an FA or a style opinion
                   "core-portal", "send-mail-thread", "cron-batch", "bus-broadcast", "report-border", "orow-sentence",
                   "staff-delete", "blank-reason", "js-test-no-mount", "emoji-icon",
                   # a naming opinion on field names Odoo already released
                   "default-prefix"})


def _core_root(root, src):
    return root in (os.path.join(src, "odoo", "addons"), os.path.join(src, "addons")) \
        or os.path.isfile(os.path.join(root, "web_enterprise", "__manifest__.py"))


@functools.lru_cache(maxsize=None)
def _tracked(root, mod):
    """git of root tracks mod/__manifest__.py; True when root is no git checkout (a tarball: the folder decides)."""
    try:
        r = subprocess.run(["git", "-C", root, "ls-files", "--error-unmatch", os.path.join(mod, "__manifest__.py")],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return True
    if r.returncode == 0 or "not a git repository" in r.stderr:
        return True
    # an enterprise copy (no .git of its own) inside the community checkout: the parent repo does not track it, the
    # folder decides (the VM sweep's enterprise_NN; on a laptop enterprise is its own repo)
    if os.path.isfile(os.path.join(root, "web_enterprise", "__manifest__.py")):
        top = subprocess.run(["git", "-C", root, "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=10)
        return os.path.realpath(top.stdout.strip() or root) != os.path.realpath(root)
    return False


@functools.lru_cache(maxsize=None)
def _core_dir(d):
    src = find_source(d)
    while src and d not in ("/", src) and os.path.dirname(d) != d:
        root = os.path.dirname(d)
        if os.path.isfile(os.path.join(d, "__manifest__.py")) and _core_root(root, src):
            return _tracked(root, os.path.basename(d))
        d = root
    return False


def in_core(path):
    """path is in a module of the Odoo checkout itself (a test module nested in core's tests counts too)."""
    p = os.path.abspath(path)
    return _core_dir(p if os.path.isdir(p) else os.path.dirname(p))


def community(src, path):
    """path is in the checkout's own addons / odoo/addons folders (not an enterprise tree beside them)."""
    p, src = os.path.realpath(path), os.path.realpath(src or "/nonexistent")
    return any(p.startswith(os.path.join(src, *d) + os.sep) for d in (("addons",), ("odoo", "addons")))


def _test_code(path):
    """Odoo's own test code: a file under tests/ or static/tests/, or of a test_* module (test_orm, test_new_api
    fixture models, test_assetsbundle static/invalid_src/xml/invalid_xml.xml broken on purpose). Odoo's CI runs it on
    every commit and no user ever reaches it: nothing there is a user's bug."""
    p = os.path.abspath(path)
    if "tests" in p.split(os.sep)[:-1]:
        return True
    d = os.path.dirname(p)
    while d != os.path.dirname(d):
        if os.path.isfile(os.path.join(d, "__manifest__.py")):
            return os.path.basename(d).startswith("test_")
        d = os.path.dirname(d)
    return False


_SERIES = {}


def _series(path):
    """The Odoo major version of the checkout holding path (odoo/release.py version_info), or None."""
    d = os.path.dirname(os.path.abspath(path))
    seen = []
    while d not in _SERIES and d != os.path.dirname(d):
        seen.append(d)
        rel = os.path.join(d, "odoo", "release.py")
        if os.path.isfile(rel):
            m = re.search(r"version_info\s*=\s*\(\s*(?:\w+\s*\+\s*)?['\"]?(\d+)", open(rel, errors="ignore").read())
            _SERIES[d] = int(m.group(1)) if m else None
            break
        d = os.path.dirname(d)
    for x in seen:
        _SERIES[x] = _SERIES.get(d)
    return _SERIES.get(d)


def stale_migration(path):
    """A migration script of an older series (l10n_vn migrations/14.0.2.0.1 in 20): Odoo runs a script only when its
    version is above the installed one, and every module of this series is installed at <series>.0.x: never runs."""
    m = re.search(r"/(?:migrations|upgrades)/(\d+)\.\d+\.\d+\.\d+\.\d+/", path)
    return bool(m) and (_series(path) or 0) > int(m.group(1))


_EXC = None


def _core_exceptions():
    """{(series, module-relative path, anchor, rule)}: findings on Odoo's own code proven correct by reading, that no
    rule can prove from the code (data that is always there, callers in other modules). core_exceptions.tsv, one reason
    each; kept small on purpose: a provable shape is a rule fix, not a row here."""
    global _EXC
    if _EXC is None:
        _EXC = set()
        f = os.path.join(os.path.dirname(os.path.abspath(__file__)), "core_exceptions.tsv")
        try:
            for ln in open(f, encoding="utf-8").read().splitlines()[1:]:
                p = ln.split("\t")
                if len(p) >= 5 and p[4].strip():
                    _EXC.add((p[0].strip(), p[1].strip(), p[2].strip(), p[3].strip()))
        except OSError:
            pass
    return _EXC


def _anchor(path, line):
    """The def / class (Python) or record / template id (XML) holding the line: an exception survives moved lines."""
    try:
        lines = open(path, encoding="utf-8", errors="ignore").read().split("\n")
    except OSError:
        return ""
    if path.endswith(".csv"):                            # the row's own xml id (first column)
        row = lines[line - 1] if 0 < line <= len(lines) else ""
        return row.split(",", 1)[0].strip().strip('"')
    pat = r"^\s*(?:async\s+)?(?:def|class)\s+(\w+)" if path.endswith(".py") else r"""\bid=["']([\w.]+)["']"""
    if not path.endswith(".py") and 0 < line <= len(lines):
        # an element whose id= sits on one of its next lines (<menuitem\n    id="x")
        j = line - 1
        while j < len(lines) and j < line + 5:
            m = re.search(pat, lines[j])
            if m:
                return m.group(1)
            if ">" in lines[j]:
                break
            j += 1
    for i in range(min(line, len(lines)) - 1, -1, -1):
        m = re.search(pat, lines[i])
        if m:
            return m.group(1)
    return ""


def core_excepted(f):
    """f = (path, line, level, rule, message) on Odoo's own code, listed in core_exceptions.tsv for this series."""
    exc = _core_exceptions()
    if not exc or not in_core(f[0]):
        return False
    m = re.search(r"/(?:addons|enterprise_\d+|odoo/addons)/(.+)$", os.path.abspath(f[0]))
    if not m:
        return False
    rel, series = m.group(1), str(_series(f[0]) or "")
    anchor = _anchor(f[0], f[1] if isinstance(f[1], int) else 0)
    return any((s, rel, anchor, f[3]) in exc for s in (series, "*"))


def drop_house(found):
    """found [(path, line, level, rule, message)] without the house rules on Odoo's own modules (and without
    anything in their test code)."""
    # nothing in a migration script of an older series (any module: it never runs)
    # ... nor a deprecation WARN (t-esc in Owl 3 still renders: when core moves to t-out is Odoo's own schedule)
    # ... nor anything in core's own test code (_test_code: test_* fixture models, static/tests mocks)
    return [f for f in found if not ((f[3] in HOUSE or _test_code(f[0])
                                      or f[3] in ("owl-template", "qweb") and f[2] == "WARN" and "is deprecated" in f[4])
                                     and in_core(f[0]))
            and not stale_migration(f[0]) and not core_excepted(f)]
