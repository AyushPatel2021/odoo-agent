"""Waivers for false-alarm findings: a check can be wrong, and an ERROR that is still in the code blocks
every finish. The agent marks a finding as a false alarm with one line in the sidecar file `.odoo-agent/waivers` in
the folder that HOLDS the module (outside the module, so no waiver ships with it; reviews dock waiver comments in the
module code as tool clutter):

    <module>/<file>:<anchor> <rule>: <why it is fine>

The anchor is the def, class, field or record id that holds the flagged line, or a word of the flagged line (line
numbers drift; a bare number is taken as the exact line); a CSV may leave it empty (`x_mod/data/a.csv: csv: why`)
and covers the whole file. Sidecars in that folder and every folder above it are read, never one inside a module.

Comment waivers in the code still work (users' code has them), on the flagged line or the line just above (that rule
on that line only):

    # odoo-agent: allow <rule>: <why it is fine>          (Python)
    <!-- odoo-agent: allow <rule>: <why it is fine> -->   (XML)
    // odoo-agent: allow <rule>: <why it is fine>         (JS)

A CSV has no comments (Odoo loads every line as a row): its waiver goes on the line of __manifest__.py that loads
the file and covers that rule in the whole file.

It must name the finding's exact rule and give a reason of at least 3 words. Version facts read from core source
(an export, a directive, an icon set this Odoo does not have) cannot be waived. Every waiver is shown to the user.

FEATURE rules (a requested capability, security, rights, data, a flow: the user loses something) are never closed by a
code comment and their findings do not say how to waive them: once every output advertised waivers, the model waived
the feature checks themselves (a voice-AI module shipped with no AI after a call-flow waiver) and reviews marked down
exactly those items. Style and static-check findings stay waivable and advertised.
"""
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
WAIVER = re.compile(r"odoo-agent:\s*allow\s+([\w-]+)\s*:\s*(.*?)\s*(?:-->|\*/|$)")


def _locked():
    """Rules that state a version fact checked in core source: every ERROR rule of the version-trap modules, read from
    their source so a new rule there is locked too, plus the icon and QWeb directive checks."""
    rules = {"icon", "qweb"}
    for name in ("verify_version_traps.py", "verify_version_traps_js.py"):
        rules |= set(re.findall(r'"ERROR", "([\w-]+)"', open(os.path.join(HERE, name), encoding="utf-8").read()))
    return rules


# findings no reason makes right: a UI round waived empty-asset in every layout fix and shipped the empty file anyway
NO_REASON = {"empty-asset": "an empty asset file is never needed; delete the file and its line in __manifest__.py"}
LOCKED = _locked()
HOW = ("Intended, not a bug? Add the line `<module>/<file>:<anchor> <rule>: <why, 3+ words>` to .odoo-agent/waivers in "
       "the folder that holds the module (never a comment in the module code: it ships with the module); the anchor is "
       "the def, field or record id holding the flagged line. The user is shown every waiver. Version facts cannot be "
       "waived: change the code.")


def how(found):
    """The HOW line when a finding could be waived (one line per output, not per finding), else ""."""
    return HOW if any(f[3] not in LOCKED and f[3] not in NO_REASON and not feature(f[3])
                      for f in found if f[2] in ("ERROR", "WARN")) else ""


def _manifest_lines(path):
    """The __manifest__.py lines that name this CSV (its waivers live there), or []."""
    d = os.path.dirname(os.path.abspath(path))
    while d != os.path.dirname(d) and not os.path.isfile(os.path.join(d, "__manifest__.py")):
        d = os.path.dirname(d)
    rel = os.path.relpath(os.path.abspath(path), d)
    try:
        return [ln for ln in open(os.path.join(d, "__manifest__.py"), encoding="utf-8").read().split("\n") if rel in ln]
    except OSError:
        return []


def waive(found, vfs=None):
    """found: (path, line, level, rule, msg) tuples -> (kept, waived). A waived finding leaves `kept` and comes back in
    `waived` with its reason; a waiver that does not hold stays in `kept` with a note saying why."""
    kept, waived, cache = [], [], {}
    for f in found:
        path, ln, level, rule, msg = f
        if path not in cache:
            try:
                cache[path] = vfs[path] if vfs and path in vfs else \
                    open(path, encoding="utf-8", errors="ignore").read().split("\n")
            except OSError:
                cache[path] = []
        lines = cache[path]
        marks = [m.groups() for i in (ln - 1, ln - 2) if 0 <= i < len(lines) for m in WAIVER.finditer(lines[i])]
        if path.endswith(".csv"):
            marks += [m.groups() for ml in cache.setdefault(path + "|manifest", _manifest_lines(path))
                      for m in WAIVER.finditer(ml)]
        # the sidecar outside the module (.odoo-agent/waivers), matched on the anchor, not on a line number
        marks += [(r, why) for _p, anchor, r, why in cache.setdefault(path + "|sidecar", sidecar_entries(path))
                  if anchored(lines, ln, anchor, path)]
        mine = [m for m in marks if m[0] == rule]
        # a sidecar line for this file and rule whose anchor misses the line was silent: a build kept seeing the WARN
        # after its waiver and could not tell whether the waiver was read at all
        missed = [a for _p, a, r, _w in cache[path + "|sidecar"] if r == rule] if not mine else []
        if missed:
            kept.append(f[:4] + (msg + f" (the waiver anchor '{missed[0]}' does not hold this line: use the anchor "
                                       f"'{anchor_for(lines, ln)}')",))
        elif not mine:
            if marks:
                kept.append(f[:4] + (msg + f" (the waiver here names [{marks[0][0]}], this finding is [{rule}])",))
            else:
                kept.append(f)
        elif rule in NO_REASON:
            kept.append(f[:4] + (msg + f" (cannot be waived: {NO_REASON[rule]})",))
        elif feature(rule):
            kept.append(f[:4] + (msg + f" ({NOT_CLOSED})",))
        elif rule in LOCKED:
            kept.append(f[:4] + (msg + f" (cannot be waived: [{rule}] is a fact of this Odoo version, read from its "
                                        "source; change the code)",))
        elif len(mine[0][1].split()) < 3:
            kept.append(f[:4] + (msg + " (the waiver needs a reason of at least 3 words: why is this a false alarm?)",))
        else:
            waived.append((path, ln, "WAIVED", rule, f"{msg} (waived: {mine[0][1]})"))
    return kept, waived


# ── feature rules: a code comment never closes them, and no output says how to waive them ──
NOT_CLOSED = "a waiver does not close this: fix it, or explain in your final answer why the user does not need it"
FEATURE = {
    # a requested capability or flow the user loses
    "call-flow", "smart-button", "stat-button", "statusbar", "chatter", "chatter-model", "core-views", "list-no-form",
    "form-no-record", "button-menu", "hidden-menu", "menu-action-children", "send-mail-thread", "not-sent",
    "mail-recipients", "group-recipients", "one-way-sync", "dropped-hook-call", "bypasses-core-setter", "update-drops",
    "html-outside", "prompt-no-date", "prompt-undated", "meeting-lead", "meeting-activity", "meeting-twice",
    "activity-type", "activity-date", "cron-skip-window", "cron-batch", "dial-blacklist", "phone-blacklist",
    "dial-paths", "upload-unchecked", "empty-upload", "all-history", "app-page", "settings-markup", "settings-box",
    "dead-setting", "action-done", "fixed-record", "hidden-required", "blank-reason", "period-doc", "report-frame",
    # module layout that reviews judge like a feature
    "one-model", "wizard-dir", "wizard-view-dir",
    # security and rights
    "group-implies-app", "public-user", "core-portal", "security", "record-rule", "users-sudo", "env-sudo",
    "sudo-param", "admin-groups", "group-direct", "groups-field", "view-groups", "menu-root-groups", "core-flow-access",
    "compute-access", "append-only-acl", "button-access", "personal-figures", "own-docs", "staff-delete", "secret-clear",
    "xss", "webhook", "webhook-timeout", "mail-white",
    # data: records lost, wrong or leaked across companies
    "check-company", "global-company", "main-company-only", "child-no-company", "sequence-company", "lot-company",
    "line-search", "calendar-naive", "job-calls-uncommitted", "write-then-raise", "precision-name", "cascade-restrict",
    "markup-translated", "compute-creates", "job-raise", "portal-card-zero", "unlink-raise",
}


def feature(rule):
    """The rule judges a feature, security, rights or data (portal-*, access*, *sudo* too): a comment does not close it."""
    return rule in FEATURE or rule.startswith(("portal-", "access")) or "sudo" in rule


# ── sidecar waivers: one file OUTSIDE the module, so no waiver ships in the module's code ──
SIDECAR = os.path.join(".odoo-agent", "waivers")
ENTRY = re.compile(r"^\s*([^\s:#]+):(\S*)\s+([\w-]+)\s*:\s*(.*?)\s*$")
# a field is `name = fields.Char(`: `now = fields.Datetime.now()` inside a method made 'now' the anchor of its lines
DEF = re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+(\w+)|^\s*(\w+)\s*=\s*fields\.\w+\(|\bid=[\"']([\w.]+)[\"']")


def module_root(path):
    """The folder with the __manifest__.py that holds `path`, or None."""
    d = os.path.dirname(os.path.abspath(path))
    while d != os.path.dirname(d) and not os.path.isfile(os.path.join(d, "__manifest__.py")):
        d = os.path.dirname(d)
    return d if os.path.isfile(os.path.join(d, "__manifest__.py")) else None


def sidecar_entries(path):
    """(file, anchor, rule, reason) of each sidecar line naming `path`: .odoo-agent/waivers of the folder that holds
    the module and of every folder above it. A sidecar inside the module is not read (it would ship with it)."""
    full, mod = os.path.abspath(path), module_root(path)
    d, out = os.path.dirname(mod or full), []
    while True:
        try:
            rows = open(os.path.join(d, SIDECAR), encoding="utf-8", errors="ignore").read().split("\n")
        except OSError:
            rows = []
        for row in rows:
            m = ENTRY.match(row)
            if m and (os.sep + full).endswith(os.sep + os.path.normpath(m.group(1)).lstrip(os.sep)):
                out.append(m.groups())
        if d == os.path.dirname(d):
            return out
        d = os.path.dirname(d)


def bad_rows(path):
    """[(sidecar, line number, row)] of the sidecar lines above `path` that are not in the waiver format: they are
    skipped, so the finding stays (a build wrote its waivers as prose and told the user they recorded its choices)."""
    full, mod = os.path.abspath(path), module_root(path)
    d, out = os.path.dirname(mod or full), []
    while True:
        side = os.path.join(d, SIDECAR)
        try:
            rows = open(side, encoding="utf-8", errors="ignore").read().split("\n")
        except OSError:
            rows = []
        out += [(side, i, r.strip()) for i, r in enumerate(rows, 1)
                if r.strip() and not r.lstrip().startswith("#") and not ENTRY.match(r)]
        if d == os.path.dirname(d):
            return out
        d = os.path.dirname(d)


def anchored(lines, ln, anchor, path):
    """The sidecar anchor holds line `ln`: a word of that line, or the def / field / record id nearest above it; a
    number is that exact line; empty or * is the whole file, for a CSV only (like its manifest waiver)."""
    if anchor in ("", "*"):
        return path.endswith(".csv")
    if anchor.isdigit():
        return int(anchor) == ln
    if 0 < ln <= len(lines) and re.search(rf"(?<!\w){re.escape(anchor)}(?!\w)", lines[ln - 1]):
        return True
    for i in range(min(ln, len(lines)) - 1, -1, -1):
        m = DEF.search(lines[i])
        if m:
            return anchor in m.groups()
    return False


def anchor_for(lines, ln):
    """The anchor to write in the sidecar for line `ln`: the def, field or record id holding it, else the line number."""
    for i in range(min(ln, len(lines)) - 1, -1, -1):
        m = DEF.search(lines[i])
        if m:
            return next(g for g in m.groups() if g)
    return str(ln)
