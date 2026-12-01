"""Run: python3 tests/test_skill_no_fa.py
The skill never pushes an agent toward Font Awesome on Odoo 20: every line of skills/ that names a fa-* icon says it is
for 17-19 only, or that it shows nothing on 20 (and the 20 section says what to use instead).
"""
import glob
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import re

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills")
bad = []
for p in glob.glob(os.path.join(ROOT, "**", "*.md"), recursive=True):
    for n, line in enumerate(open(p, encoding="utf-8"), 1):
        if re.search(r"\bfa-[a-z*]", line) and not re.search(r"17-19|show[s]? nothing|is GONE", line):
            bad.append(f"{os.path.relpath(p, ROOT)}:{n}: {line.strip()}")
assert not bad, "\n".join(bad)
versions = open(os.path.join(ROOT, "odoo", "references", "versions.md"), encoding="utf-8").read()
assert "icons.py" in versions.split("## 20", 1)[1], "the 20 section names the icon set to use"
print("test_skill_no_fa: ok")
