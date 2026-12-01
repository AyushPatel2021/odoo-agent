"""odoo-check --patch: apply a proposed diff (or a markdown answer holding ```diff blocks) to temp copies and
report which lines it adds, without touching the repo."""
import os
import re
import subprocess
from . import history


def git(cwd, *args):
    r = subprocess.run([*history.git_cmd(cwd), *args], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def recount(text):
    """Fix hunk line counts (model-written diffs often get them wrong); blank lines in a hunk are context."""
    out, hunk, raw = [], None, {}
    for line in text.split("\n") + ["@@END"]:
        if line.startswith(("@@", "--- ", "+++ ", "diff ")) or hunk is None:
            if hunk is not None:
                head, body = hunk
                while body and body[-1] == " ":                # trailing blank lines are not part of the hunk
                    body.pop()
                # a blank line inside ADDED code can lose its '+' in markdown; between two added lines it is added
                # too, not context (as context it matches nothing and the hunk FAILS)
                bare, k = raw[id(body)], 1
                while k < len(body) - 1:
                    e = k
                    while e < len(body) and body[e] == " " and bare[e]:
                        e += 1
                    if e > k and e < len(body) and body[k - 1][:1] == "+" and body[e][:1] == "+":
                        body[k:e] = ["+"] * (e - k)
                    k = max(e, k + 1)
                old = sum(1 for b in body if b[:1] in (" ", "-"))
                new = sum(1 for b in body if b[:1] in (" ", "+"))
                m = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)", head)
                out.append(f"@@ -{m.group(1)},{old} +{m.group(2)},{new} @@{m.group(3)}" if m else head)
                out += body
                hunk = None
            if line.startswith("@@") and line != "@@END":
                hunk = (line, [])
                raw[id(hunk[1])] = []                           # True where the line had no prefix at all
            elif line != "@@END":
                out.append(line)
        else:
            raw[id(hunk[1])].append(line == "")
            hunk[1].append(line if line[:1] in (" ", "-", "+", "\\") else " " + line)
    return "\n".join(out) + "\n"


def patched(patch_file, cwd):
    """-> ({abs path: new lines}, {abs path: added line numbers}, problems) for a diff applied to temp copies."""
    import difflib
    import shutil
    import tempfile
    text = open(patch_file, encoding="utf-8", errors="ignore").read()
    if "```" in text:                                   # a markdown answer: keep only its diff blocks
        text = "\n".join(re.findall(r"```(?:diff|patch)\s*\n(.*?)```", text, re.S))
    top = (git(cwd, "rev-parse", "--show-toplevel") or "").strip() or cwd
    rels = []
    for m in re.finditer(r"^\+\+\+ (\S+)", text, re.M):
        rel = m.group(1)
        if rel != "/dev/null":
            rel = rel[2:] if rel[:2] in ("a/", "b/") else rel
            rel = os.path.relpath(rel, top) if os.path.isabs(rel) else rel
            rels.append(rel)
    text = re.sub(r"^(---|\+\+\+) (?:[ab]/)?(\S+)", lambda m: f"{m.group(1)} " + (
        os.path.relpath(m.group(2), top) if os.path.isabs(m.group(2)) and m.group(2) != "/dev/null" else m.group(2)),
        text, flags=re.M)
    counted = recount(text)
    # wrong @@ counts are corrected to check the code, but said: git apply rejects the diff as written (corrupt patch)
    miscount = counted != text
    text = counted
    tmp = tempfile.mkdtemp(prefix="odoo-check-patch-")
    try:
        # one file under several +++ headers is copied once; copyfile drops the mode (a read-only tree makes the
        # second copy fail with PermissionError)
        for rel in dict.fromkeys(rels):
            if os.path.isfile(os.path.join(top, rel)):
                os.makedirs(os.path.dirname(os.path.join(tmp, rel)), exist_ok=True)
                shutil.copyfile(os.path.join(top, rel), os.path.join(tmp, rel))
        # a diff the working tree already holds (`git diff --cached` of staged work): applied again it doubled a
        # new file (its CSV header read as a data row) and its removed lines were "not in the file". Then the files
        # on disk ARE the result, and undoing the diff on the copies gives the before side
        chk = lambda *a: subprocess.run(["git", "apply", "-p0", "--check", *a, "-"], cwd=top, input=text,
                                        capture_output=True, text=True).returncode == 0
        applied = git(top, "rev-parse", "--git-dir") is not None and not chk() and chk("--reverse")
        r = subprocess.run(["patch", "-p0", "-F3", "-N", "-s", "--no-backup-if-mismatch", "-r", "-", "-d", tmp]
                           + (["-R"] if applied else []), input=text, capture_output=True, text=True)
        problems = [ln for ln in (r.stdout + r.stderr).splitlines() if "FAILED" in ln or "malformed" in ln]
        # a hunk with fewer unchanged lines on one side than the other (none after an added
        # block, 6 before and 1 after) FAILS in patch and git apply although every line matches: they read the short
        # side as the start / end of the file
        if problems:
            for entry in re.split(r"(?m)^(?=--- )", text):
                m = re.search(r"(?m)^\+\+\+ (\S+)", entry)
                for h in re.finditer(r"(?ms)^@@ -(\d+)\S* \S+ @@[^\n]*\n(.*?)(?=^@@|\Z)", entry):
                    body = [b for b in h.group(2).split("\n") if b and not b.startswith(("--- ", "+++ "))]
                    marks = [b[:1] in "+-" for b in body]
                    if not m or True not in marks or int(h.group(1)) <= 1:
                        continue
                    lead, trail = marks.index(True), marks[::-1].index(True)
                    if abs(lead - trail) > 2:
                        problems.append(f"{m.group(1)}: the hunk at :{h.group(1)} has {lead} unchanged lines before its "
                                        f"change and {trail} after: patch and git apply need about the same number on "
                                        "both sides (3 each), else they look for it at the start or end of the file")
        # context lines indented 4 spaces too deep apply here with fuzz while git apply rejects them: every context / removed line must exist in the file exactly as written
        if not problems and not applied:
            for entry in re.split(r"(?m)^(?=--- )", text):
                m = re.search(r"(?m)^\+\+\+ (\S+)", entry)
                if not m or not os.path.isfile(os.path.join(top, m.group(1))):
                    continue
                code = open(os.path.join(top, m.group(1)), encoding="utf-8", errors="ignore").read().split("\n")
                if os.path.isfile(os.path.join(tmp, m.group(1))):       # context may hold an earlier entry's lines
                    code += open(os.path.join(tmp, m.group(1)), encoding="utf-8", errors="ignore").read().split("\n")
                exact, loose = set(code), {c.strip() for c in code}
                body = [b for b in entry.split("\n") if b[:1] in (" ", "-") and not b.startswith("--- ")]
                for ln in (b[1:] for b in body if b[1:].strip()):
                    if ln in exact or any(ln.strip()[:70] in p for p in problems):
                        continue
                    problems.append(f"{m.group(1)}: the line '{ln.strip()[:70]}' " + (
                        "has a different indentation in the code" if ln.strip() in loose else "is not in the file")
                        + ": git apply rejects that hunk, copy the line from the file")
        vfs, added = {}, {}
        for rel in dict.fromkeys(rels):
            new_path = os.path.join(tmp, rel)
            if not os.path.isfile(new_path) and not applied:
                continue
            new = open(new_path, encoding="utf-8", errors="ignore").read().split("\n") if os.path.isfile(new_path) else [""]
            old_path = os.path.join(top, rel)
            old = open(old_path, encoding="utf-8", errors="ignore").read().split("\n") if os.path.isfile(old_path) else []
            if applied:                     # the copy holds the before side, the tree the result
                old, new = ([] if new == [""] else new), old
            sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
            vfs[old_path] = new
            added[old_path] = {j + 1 for tag, _i1, _i2, j1, j2 in sm.get_opcodes() if tag in ("replace", "insert") for j in range(j1, j2)}
        if miscount:
            problems.append("the @@ line counts of a hunk do not match its lines: git apply rejects the diff as written "
                            "(corrupt patch); recount each hunk (old and new line numbers) or paste the diff git made")
        return vfs, added, problems
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
