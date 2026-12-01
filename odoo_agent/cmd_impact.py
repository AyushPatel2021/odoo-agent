"""`impact`: what a diff touches, and what can break because of it.

  odoo-agent impact [--since <rev>]    default: uncommitted changes (HEAD + untracked) of the repo you are in
For every unit added / changed / REMOVED: the other overrides in its chain, what reaches it, what still uses
removed code, which views inherit a changed view; then install-time mistakes and the tests to run.
"""
import collections
import os
import re
import subprocess
import sys

from . import history, project
from .cmd_outline import _module_of, units_in_file
from .cmd_trace import entry_points, is_project
from .cmd_uses import collect_member
from .cmd_where import member_hits

MAX_LIST = 6


def git(cwd, *args):
    r = subprocess.run([*history.git_cmd(cwd), *args], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def changes(top, rev):
    """{path: (added_new_lines, removed_old_lines, old_text or None, status)}"""
    out = {}
    names = (git(top, "diff", "--name-status", rev) or "").splitlines()
    names += [f"A\t{f}" for f in (git(top, "ls-files", "--others", "--exclude-standard") or "").split()]
    for line in names:
        status, _tab, rel = line.partition("\t")
        rel = rel.split("\t")[-1]
        if not rel.endswith((".py", ".xml", ".js", ".csv")):
            continue
        path = os.path.join(top, rel)
        added, removed = set(), set()
        for m in re.finditer(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", git(top, "diff", "-U0", rev, "--", rel) or "", re.M):
            o, on, n, nn = int(m.group(1)), int(m.group(2) or 1), int(m.group(3)), int(m.group(4) or 1)
            removed.update(range(o, o + on))
            added.update(range(n, n + nn))
        old = git(top, "show", f"{rev}:{rel}") if status[:1] != "A" else None
        if status[:1] == "A" and os.path.exists(path):
            added = set(range(1, sum(1 for _ in open(path, encoding="utf-8", errors="ignore")) + 1))
        out[path] = (added, removed, old, status[:1])
    return out


def touched(units, lines):
    return [u for u in units if lines and any(u["start"] <= n <= u["end"] for n in lines)]


def leaf(units, lines):
    """What to report: a unit that is ENTIRELY new/removed is reported whole (a new model, not its fields);
    otherwise the innermost touched unit (a changed method, not also its whole class)."""
    whole = [u for u in units if all(n in lines for n in range(u["start"], u["end"] + 1))]
    whole = [u for u in whole if not any(o is not u and o["start"] <= u["start"] and o["end"] >= u["end"] for o in whole)]

    def inside(u, o):
        return o is not u and o["start"] <= u["start"] and o["end"] >= u["end"]
    rest = [u for u in units if u not in whole and not any(inside(u, w) for w in whole)]
    rest = [u for u in rest if not any(o is not u and inside(o, u) for o in rest)]
    return sorted(whole + rest, key=lambda u: u["start"])


def split_member(name):
    model, _dot, member = name.rpartition(".")
    return model, member


def report_member(ix, kind, name, state):
    model, member = split_member(name)
    hits = member_hits(ix, model, member)[0]
    out = []
    if kind == "method" and state != "REMOVED":
        others = [h for h in hits if h["file"] and not h["module"].startswith("odoo")]
        proj = sorted({h["module"] for h in others if is_project(ix, h)})
        if len(hits) > 1:
            out.append(f"chain: {len(hits)} definitions" + (f"; project modules overriding it: {', '.join(proj)}" if proj else ""))
        eps = entry_points(ix, model, member)
        reach = [f"{len(v)} {k}" for k, v in eps.items() if v]
        if reach:
            out.append("reached from: " + ", ".join(reach) + f"   (odoo-agent trace {name})")
    found = (collect_member(ix, model, member, allow_missing=state == "REMOVED")
             if state == "REMOVED" or kind != "method" else None)
    if found:
        certain = [r for r in found[0] if r[0] == "certain"]
        if state == "REMOVED" and certain:
            out.append(f"STILL USED in {len(certain)} place(s): this will break")
            out += [f"   {ix.rel(r[2])}:{r[3]}  {r[4].strip()[:90]}" for r in certain[:MAX_LIST]]
        elif certain and kind == "field":
            out.append(f"used in {len(certain)} certain place(s)   (odoo-agent uses {name})")
    if state == "REMOVED" and hits:
        out.append(f"still defined elsewhere: {', '.join(sorted({h['module'] for h in hits}))[:120]}")
    return out


def report_record(ix, xid, state):
    kids = ix.q("select r.xid, r.file, r.line from records r join active a using(root, module) where r.inherit=?", (xid,))
    out = []
    if kids:
        word = "STILL INHERITED BY" if state == "REMOVED" else "inherited by"
        out.append(f"{word} {len(kids)} view(s): their xpath targets must still exist")
        out += [f"   {k}  {ix.rel(f)}:{n}" for k, f, n in kids[:MAX_LIST]]
    return out


def install_checks(ix, changed):
    """Mistakes that only show at install: new model without access rows, new file not registered."""
    warns = []
    for path, (_a, _r, _old, status) in changed.items():
        if status != "A":
            continue
        moddir = os.path.dirname(path)
        while moddir != "/" and not os.path.exists(os.path.join(moddir, "__manifest__.py")):
            moddir = os.path.dirname(moddir)
        if moddir == "/":
            continue
        rel = os.path.relpath(path, moddir)
        if path.endswith((".xml", ".csv")) and not rel.startswith(("static" + os.sep, "tests" + os.sep)):
            man = open(os.path.join(moddir, "__manifest__.py"), encoding="utf-8").read()
            if f"'{rel}'" not in man and f'"{rel}"' not in man:
                warns.append(f"{ix.rel(path)} is not listed in __manifest__.py (data/demo): Odoo will never load it")
        # the manifest is read by the loader, never imported; a helper (tests/common.py) is imported by its siblings
        if path.endswith(".py") and os.path.basename(path) not in ("__init__.py", "__manifest__.py"):
            init = os.path.join(os.path.dirname(path), "__init__.py")
            stem = os.path.splitext(os.path.basename(path))[0]
            used = rf"\bimport\s+[\w, ]*\b{re.escape(stem)}\b|\bfrom\s+\.{re.escape(stem)}\s+import\b"
            siblings = [os.path.join(os.path.dirname(path), f) for f in os.listdir(os.path.dirname(path))
                        if f.endswith(".py") and f != os.path.basename(path)]
            if os.path.exists(init) and not any(re.search(used, open(f, encoding="utf-8", errors="ignore").read())
                                                for f in siblings):
                warns.append(f"{ix.rel(path)} is not imported in {ix.rel(init)}: its code never runs")
            for u in units_in_file(path):
                if u["kind"] == "model" and ": define " in u["detail"]:
                    model = u["name"]
                    acl = " ".join(open(f, encoding="utf-8", errors="ignore").read() for f in
                                   [os.path.join(dp, fn) for dp, _d, fs in os.walk(moddir) for fn in fs
                                    if fn in ("ir.model.access.csv", "ir.access.csv")])
                    if "model_" + model.replace(".", "_") not in acl and f",{model}," not in acl:
                        warns.append(f"new model {model} has no access rows in security/: only the superuser can use it")
    return warns


def tests_to_run(ix, names, top):
    """Test files in the repo that mention any touched model/member -> module:Class tags."""
    words = sorted({w for n in names for w in (n, split_member(n)[1]) if w and len(w) > 3})
    if not words:
        return []
    test_files = [os.path.join(dp, f) for dp, _d, fs in os.walk(top) if f"{os.sep}tests" in dp + os.sep
                  for f in fs if f.endswith(".py") and f.startswith("test")]
    if not test_files:
        return []
    pats = [a for w in words for a in ("-e", w)]
    hits = subprocess.run(["grep", "-lwF", *pats, "--", *test_files], capture_output=True, text=True).stdout.split()
    tags = collections.OrderedDict()
    for f in hits:
        mod = _module_of(f)
        classes = [u["name"] for u in units_in_file(f) if u["kind"] == "class"]
        for c in classes or [""]:
            tags[f"/{mod}" + (f":{c}" if c else "")] = ix.rel(f)
    return list(tags.items())


def run(ix, args):
    rev = args[args.index("--since") + 1] if "--since" in args else "HEAD"
    top = (git(os.getcwd(), "rev-parse", "--show-toplevel") or "").strip()
    if not top:
        sys.exit("odoo-agent impact: not inside a git repository")
    changed = changes(top, rev)
    # a folder or file named (impact . in a module): only what changed under it (an untracked project_20 in the Odoo
    # checkout made "since HEAD" every one of its 960 files)
    skip = {args.index("--since") + 1} if "--since" in args else set()
    scope = [os.path.abspath(a) for i, a in enumerate(args) if i not in skip and not a.startswith("-") and os.path.exists(a)]
    if scope:
        changed = {p: v for p, v in changed.items()
                   if any(p == s or p.startswith(s.rstrip(os.sep) + os.sep) for s in scope)}
    since = history.since_label(os.getcwd(), rev)     # no git, private history: HEAD = the last snapshot
    if not changed:
        print(f"# impact since {since}: no changed .py/.xml/.js/.csv files")
        return
    print(f"# impact of changes since {since}  ({len(changed)} file(s))")
    names = []
    for path, (added, removed, old, status) in sorted(changed.items()):
        mod = _module_of(path)
        new_units = units_in_file(path) if os.path.exists(path) else []
        old_units = units_in_file(path, module=mod, text=old) if old else []
        new_names = {u["name"] for u in new_units}
        old_names = {u["name"] for u in old_units}
        rows = [("ADDED" if status == "A" or u["name"] not in old_names else "changed", u)
                for u in leaf(touched(new_units, added), added)]
        rows += [("REMOVED", u) for u in leaf(touched(old_units, removed), removed) if u["name"] not in new_names]
        print(f"\n{ix.rel(path)}" + ("  (new file)" if status == "A" else "  (deleted)" if status == "D" else ""))
        if not rows:
            print("   (no unit boundaries touched: comments, imports or module-level code)")
        for state, u in rows:
            names.append(u["name"])
            print(f"   {state:<8} {u['kind']:<9} {u['name']}   lines {u['start']}-{u['end']}")
            extra = []
            if u["kind"] in ("method", "field") and "." in u["name"]:
                extra = report_member(ix, u["kind"], u["name"], state)
            elif u["kind"] in ("record", "template"):
                extra = report_record(ix, u["name"], state)
            for e in extra:
                print(f"            {e}"[:220])
    warns = install_checks(ix, changed)
    if warns:
        print("\ninstall-time problems:")
        for w in warns:
            print(f"   - {w}")
    tests = tests_to_run(ix, names, top)
    print("\ntests that mention what changed:" if tests else "\ntests that mention what changed: none found")
    for tag, f in tests[:15]:
        print(f"   --test-tags={tag}   ({f})")
    card = project.find_card(os.getcwd())
    if card and "Test" in card[2]:
        print("   run them with the project card's test command (odoo-agent info)")
