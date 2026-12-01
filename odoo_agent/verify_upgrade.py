"""Version check from Odoo itself: the checkout ships odoo/upgrade_code/<version>-<name>.py, the scripts Odoo uses to
rewrite module code to each new version's syntax (tree -> list, t-call bodies, ir.model.access -> ir.access, base64
-> bytes, date filters...). Run on a throwaway COPY of the module, any file they change is written in an older
version's syntax. New Odoo versions add scripts, so this check grows with the checkout, not with our memory.

Never run `odoo-bin upgrade_code` for this: odoo-bin adds the checkout's own addons to the path and the scripts
rewrite core files too. migrate() is called with ONLY the copy.
"""
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

RUNNER = r'''
import json, os, sys, types
from importlib.machinery import SourceFileLoader
# `import odoo.cli.upgrade_code` imports the whole server (3.4 of the 3.5 s per verify). upgrade_code.py has
# its own standalone mode (no server import) when its odoo imports fail: load it as a plain file, and give the scripts
# a bare 'odoo' package so odoo.upgrade_code.tools_etree imports without running odoo/__init__.py
for name, path in (("odoo", os.path.join(SRC, "odoo")), ("odoo.upgrade_code", os.path.join(SRC, "odoo", "upgrade_code"))):
    pkg = types.ModuleType(name)
    pkg.__path__ = [path]
    sys.modules[name] = pkg
uc = SourceFileLoader("odoo_agent_upgrade_code", os.path.join(SRC, "odoo", "cli", "upgrade_code.py")).load_module()
# the copy first, the checkout's addons only so scripts can READ the module's dependencies (ir-access reads them);
# the glob limits the files a script may rewrite to the copy, and only files under the copy are ever saved
paths = [COPY] + [p for p in (os.path.join(SRC, "odoo", "addons"), os.path.join(SRC, "addons")) if os.path.isdir(p)] \
    + [os.path.join(SRC, d) for d in os.listdir(SRC) if d.startswith("enterprise")]
done = {}
# ir-access only converts ir.model.access.csv rows and ir.rule records, but reads every core security file first
# (2.5 of the 3 s per verify): skip it when the module has neither
old_access = False
for root, _dirs, files in os.walk(COPY):
    for fn in files:
        if fn == "ir.model.access.csv" or fn.endswith(".xml") and 'model="ir.rule"' in open(
                os.path.join(root, fn), encoding="utf-8", errors="ignore").read():
            old_access = True
for name, module in uc.get_upgrade_code_scripts(uc.parse_version("1.0"), uc.parse_version(uc.release.version)):
    if any(k in name for k in ("l10n", "account-groups", "tax", "example")):   # need accounting data / a sample
        continue
    if "ir-access" in name and not old_access:
        continue
    fm = uc.FileManager(paths, MOD + "/**/*")
    try:
        module.upgrade(fm)
    except Exception:
        continue
    for f in fm:
        if f.dirty and str(f.path).startswith(COPY + os.sep):
            done.setdefault(str(f.path), [name, f.content is None])
            if f.content is None:
                os.remove(f.path)
            elif hasattr(f, "_save"):
                f._save()
            else:                                   # 18/19 FileAccessor has no _save: migrate() writes it itself
                f.path.write_text(f.content)
print("UPGRADE_RESULT " + json.dumps(done))
'''


def upgrade_findings(src, moddir, python=None):
    """[(path, line, script, new_line)] for every module file Odoo's upgrade scripts would rewrite."""
    if not os.path.isdir(os.path.join(src, "odoo", "upgrade_code")):
        return []
    tmp = tempfile.mkdtemp(prefix="odoo-agent-upgrade-")
    try:
        copy = os.path.join(tmp, os.path.basename(moddir))
        shutil.copytree(moddir, copy, ignore=shutil.ignore_patterns("__pycache__", ".git", "*.pyc"))
        subprocess.run(["chmod", "-R", "u+w", tmp])        # read-only copies
        code = RUNNER.replace("SRC", repr(src)).replace("COPY", repr(tmp)).replace("MOD", repr(os.path.basename(moddir)))
        r = subprocess.run([python or sys.executable, "-c", code], capture_output=True, text=True, timeout=300,
                           cwd=tmp, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        line = next((ln for ln in r.stdout.splitlines() if ln.startswith("UPGRADE_RESULT ")), None)
        if not line:
            return []
        out = []
        for path, (script, deleted) in json.loads(line.split(" ", 1)[1]).items():
            if not path.startswith(copy + os.sep):
                continue                      # never anything outside the copy
            rel = os.path.relpath(path, copy)
            if not os.path.exists(os.path.join(moddir, rel)):
                out.append((os.path.join(moddir, rel), 1, script, f"Odoo adds {rel}"))
                continue
            if deleted:
                out.append((os.path.join(moddir, rel), 1, script, "Odoo removes this file (replaced by the new format)"))
                continue
            old = open(os.path.join(moddir, rel), encoding="utf-8", errors="ignore").read().split("\n")
            new = open(path, encoding="utf-8", errors="ignore").read().split("\n")
            prose = _prose_lines(rel, old)
            for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new).get_opcodes():
                if tag != "equal" and not _prose_only(rel, old[i1:i2], new[j1:j2], prose, i1) \
                        and _norm(old[i1:i2]) != _norm(new[j1:j2]):
                    # the first line of the block that really changes: the block's first line was shown, identical
                    # to the file (a stat button whose <i class="fa ..."> sat on the next line), 10 calls to find out
                    k = next((k for k in range(min(i2 - i1, j2 - j1)) if i1 + k + 1 not in prose
                              and _norm([old[i1 + k]]) != _norm([new[j1 + k]])), 0)
                    out.append((os.path.join(moddir, rel), i1 + k + 1, script,
                                " ".join(x.strip() for x in (new[j1 + k:j1 + k + 1] if i2 - i1 == j2 - j1 else new[j1 + k:j2]))[:160]))
                    break                     # one finding per file and script: the first place it rewrites
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _norm(lines):
    """The lines as markup compares: whitespace, quote style, `/>` spacing and attribute order left out."""
    text = re.sub(r"\s+", " ", " ".join(ln.strip() for ln in lines)).replace("'", '"')
    text = re.sub(r"\s*/>", "/>", text)
    return re.sub(r'<([\w.:-]+)((?:\s+[\w.:-]+="[^"]*")*)\s*(/?)>',
                  lambda m: "<" + m.group(1) + "".join(sorted(re.findall(r'\s+[\w.:-]+="[^"]*"', m.group(2))))
                  + m.group(3) + ">", text)


def _prose_lines(rel, lines):
    """Line numbers (1-based) of comments and docstrings: some scripts rewrite words there too (tree-to-list turns
    'tree view' into 'list view'), which is not old syntax (a docstring must not give an ERROR on 18+)."""
    starts = ("#",) if rel.endswith(".py") else ("//", "/*", "*") if rel.endswith(".js") else ("<!--",)
    out = {i for i, ln in enumerate(lines, 1) if ln.strip().startswith(starts)}
    if rel.endswith(".py"):
        import ast
        try:
            tree = ast.parse("\n".join(lines))
        except SyntaxError:
            return out
        for n in ast.walk(tree):
            body = getattr(n, "body", None)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and body \
                    and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                out.update(range(body[0].lineno, (body[0].end_lineno or body[0].lineno) + 1))
    return out


def _prose_only(rel, old, new, prose, start):
    """The rewrite changes only comments / docstrings: whole comment lines, or a trailing comment after the same code."""
    mark = "#" if rel.endswith(".py") else "//" if rel.endswith(".js") else None
    if len(old) != len(new):
        return bool(old) and all(start + k + 1 in prose for k in range(len(old)))
    return all(start + k + 1 in prose or (mark and o.split(mark, 1)[0] == n.split(mark, 1)[0] and mark in o)
               for k, (o, n) in enumerate(zip(old, new)))


def check_old_syntax(ix, moddir):
    """Odoo's own upgrade scripts (odoo/upgrade_code) run on a copy of the module: whatever they rewrite was written in
    an older version's syntax (verify_upgrade.py). Reported on the file and line they change; skipped when the
    checkout has no scripts or no python with Odoo's dependencies."""
    from . import live
    py = next((p for p in (os.environ.get("ODOO_PYTHON"), os.path.expanduser("~/python3_venv/bin/python"))
               if p and os.path.exists(p) and live.check_python(p)[0]), None)
    try:
        found = upgrade_findings(ix.src, moddir, py)
    except Exception:  # noqa: BLE001  (a version helper must never break the check)
        return []
    out = []
    for path, ln, script, new in found:
        ver = script.split("-", 1)[0]
        # reported on the manifest: its own line only when the rewrite is in the manifest, else line 1 + file:line
        man = os.path.basename(path) == "__manifest__.py"
        # ERROR only where the old form is proven to break on the version it targets (checked in source):
        # <tree> (no 'tree' view type, ir_ui_view.py:157), _sql_constraints (dropped with a warning since 19,
        # orm/model_classes.py:175), t-set inside a t-call body (ignored on 20), ir.model.access.csv (old access file,
        # did not install on 20), Owl static props (throws, owl3_compatibility_layer.js:44). The others still work
        # (type='json' is a deprecated alias, routing_map.py:189; context_today() exists, py_builtin.js:85): WARN
        sev = "ERROR" if re.search(r"tree-to-list|sql-constraint|t-call|ir-access|owl3", script) else "WARN"
        if "t-call" in script:
            # a t-set in a t-call body is lost only for the CALLED template (it gets the caller's values
            # + t_call_values, odoo20 ir_qweb.py:2740 / :838); the body itself, and what it calls, read it
            # (t_call_content_values = values.copy(), ir_qweb.py:2693). Flagging every t-set gives 10 core modules of 20 a false ERROR
            reads = tcall_callee_reads(ix, path, os.path.basename(moddir))
            if not any(r == "reads" for _ln, _n, _c, r in reads):
                if not any(r == "unknown" for _ln, _n, _c, r in reads):
                    continue
                sev = "WARN"
            ln, name, callee = next(((a, b, c) for a, b, c, r in reads if r == "reads"), (ln, "", ""))
            new = (f'<t t-call="{callee}" {name}="..."> ({callee} reads {name}: a t-set inside the t-call body does '
                   'not reach the called template on 20)' if name
                   else f"{new} (the called template was not found: check that it does not read the t-set name)")
        # addressed to the file and line the script rewrites (a 5th item: check_file reports it there); the
        # manifest:1 address sent models to the wrong file. A file the script adds has no line yet: the manifest
        if "tree-to-list" in script and new:
            new = re.sub(r"<(/?)tree\b", r"<\1list", new)   # one line with both tags: the script left '<tree>...</list>'
        here = man or not os.path.isfile(path)
        out.append((1 if here and not man else ln, sev, "old-syntax", f"Odoo's own upgrade script {script} rewrites "
                    f"{os.path.relpath(path, moddir) + ' ' if here and not man else 'this file ' if new.startswith('Odoo removes') else 'this line '}for {ver}+: this is an "
                    # with the new form given, the edit is the whole fix: "run on a copy: <script>" sent a Gemini build
                    # into running the script and reading odoo-agent's code (2 minutes)
                    f"older version's syntax. Write the new form" + (f": {new} (edit the line yourself; no need to run "
                    f"the script)" if new else f" (the script's rewrite shows it: odoo/upgrade_code/{script}, run on a "
                    f"copy of the module)")) + (() if here else (path,)))
    return out


# ── t-call bodies: is the t-set name read by the CALLED template (then it is lost on 20)? ──
def _xml_tree(text):
    """[(tag, attrs, line, parent index)] in document order (expat: exact lines, no lxml needed)."""
    import xml.parsers.expat
    nodes, stack = [], []
    p = xml.parsers.expat.ParserCreate()

    def start(tag, attrs):
        nodes.append((tag, attrs, p.CurrentLineNumber, stack[-1] if stack else -1))
        stack.append(len(nodes) - 1)
    p.StartElementHandler, p.EndElementHandler = start, lambda tag: stack.pop()
    try:
        p.Parse(text, True)
    except xml.parsers.expat.ExpatError:
        return []
    return nodes


DIRECTIVES = ("t-call", "t-snippet-call", "t-if", "t-elif", "t-else", "t-set", "t-foreach")


def tcall_callee_reads(ix, path, mod):
    """[(line, name, callee, 'reads' | 'quiet' | 'unknown')] for each t-set directly inside a t-call body of this file
    (the t-sets Odoo's 19.1-00-t-call script moves). The callee is read from the index: its own arch, the views that
    inherit it and the templates it calls (one level)."""
    try:
        text = open(path, encoding="utf-8", errors="ignore").read()
    except OSError:
        return []
    nodes, out = _xml_tree(text), []
    for i, (tag, attrs, line, parent) in enumerate(nodes):
        if not attrs.get("t-set"):
            continue
        up = parent                                    # the closest directive above must be the t-call itself
        while up >= 0 and not any(k in nodes[up][1] for k in DIRECTIVES):
            up = nodes[up][3]
        # like the script: a t-call with plain attributes (parameters, or position= in an inheritance spec) or in a
        # kanban arch is left alone
        if up < 0 or "t-call" not in nodes[up][1] or any(not k.startswith("t-") for k in nodes[up][1]) \
                or _above(nodes, up, "kanban"):
            continue
        name, callee = attrs["t-set"], nodes[up][1]["t-call"]
        # read inside the body itself: Odoo's script leaves it there (it is the body's value), and so do we
        use = re.compile(rf"(?<![\w.]){re.escape(name)}(?![\w])")
        inside = [n for j, n in enumerate(nodes) if j != i and _under(nodes, j, up)]
        if any(use.search(v) for _t, a, _l, _p in inside for k, v in a.items() if k not in NOT_READS):
            continue
        out.append((line, name, callee, _callee_reads(ix, callee, name, mod)))
    return out


NOT_READS = ("t-set", "t-as", "t-call", "t-name", "t-inherit", "t-inherit-mode")


def _above(nodes, j, tag):
    while j >= 0:
        j = nodes[j][3]
        if j >= 0 and nodes[j][0] == tag:
            return True
    return False


def _under(nodes, j, up):
    while j >= 0:
        j = nodes[j][3]
        if j == up:
            return True
    return False


def _callee_reads(ix, callee, name, mod):
    if not ix or "{" in callee or "%" in callee:
        return "unknown"
    xid = callee if "." in callee else f"{mod}.{callee}"
    use = re.compile(rf"(?<![\w.]){re.escape(name)}(?![\w])")
    seen, todo, found = set(), [xid], False
    for _depth in range(2):
        nxt = []
        for x in todo:
            rows = ix.q("select file, line, end from records where xid=? or inherit=?", (x, x))
            found = found or bool(rows)
            for file, line, end in rows:
                if (file, line) in seen:
                    continue
                seen.add((file, line))
                try:
                    body = "".join(open(file, encoding="utf-8", errors="ignore").readlines()[line - 1:end])
                except OSError:
                    continue
                # only expressions read names: t-* values (not t-set / t-as / t-call / t-name) and {{ }} / #{ }
                exprs = [v[1:-1] for k, v in re.findall(r"""\s(t-[\w.-]+)\s*=\s*("[^"]*"|'[^']*')""", body)
                         if k not in NOT_READS]
                exprs += [x or y for x, y in re.findall(r"\{\{(.*?)\}\}|#\{(.*?)\}", body)]
                if any(use.search(e) for e in exprs):
                    return "reads"
                nxt += re.findall(r"""t-call=["']([\w.]+)["']""", body)
        if not found:
            return "unknown"
        todo = nxt
    return "quiet"

