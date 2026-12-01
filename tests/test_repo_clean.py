"""Run: python3 tests/test_repo_clean.py  (every tracked file reads as a public repo: no dates, run history, model or
benchmark stories, client or people names, private paths)."""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import re
import subprocess
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
GENERIC = (r"\b\d{1,2} (?:Oct|Nov|Dec|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep)\b(?: \d{4})?|\b20\d\d-\d\d-\d\d\b(?! \d\d:\d\d)"
           r"|\bround [A-K]\b|\bN[123] run|\brun \d+\b|\bHARD100\b|\bfriend\b|\bhaiku\b|\bopus\b|\bgraders?\b|research/")
# names and words of the maintainers' own setup are kept in a word list next to the repo that is never published
# (private/banned-words.txt, one regex per line); a clone without it checks the generic part only
_words = os.path.join(ROOT, "private", "banned-words.txt")
_extra = [ln.strip() for ln in open(_words) if ln.strip() and not ln.startswith("#")] if os.path.exists(_words) else []
BANNED = re.compile("|".join([GENERIC] + _extra), re.I)
# lines that must keep a match: the ignore entry that keeps the private folder out, and dated protocol / API versions
ALLOWED = (
    (".gitignore", "research/"),
    ("odoo_agent/mcp_server.py", "PROTOCOL"),
    ("tests/test_robustness_checks.py", "api.twilio.com"),
)
SKIP = {"LICENSE", "tests/test_repo_clean.py", "odoo_agent/VERSION"}   # VERSION: git archive writes the commit date in


def hits():
    git = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True)
    files = git.stdout.split() if git.returncode == 0 else [   # an unzipped copy has no git: every file in it
        os.path.relpath(os.path.join(r, f), ROOT) for r, ds, fs in os.walk(ROOT)
        for f in fs if not (ds.__setitem__(slice(None), [d for d in ds if d not in (".git", "__pycache__")]))]
    out = []
    for f in files:
        if f in SKIP:
            continue
        try:
            lines = open(os.path.join(ROOT, f), encoding="utf-8").read().splitlines()
        except (UnicodeDecodeError, FileNotFoundError):
            continue
        for n, line in enumerate(lines, 1):
            m = BANNED.search(line)
            if m and not any(f == a and w in line for a, w in ALLOWED):
                out.append(f"{f}:{n}: {m.group(0)!r}: {line.strip()[:100]}")
    return out


assert not BANNED.search("cleaned on the third run of the list")
assert BANNED.search("27 Oct (friend's run)") and not BANNED.search("2026-10-17 15:56:36,522 INFO odoo")
found = hits()
if found:
    print("\n".join(found[:60]) + (f"\n... {len(found) - 60} more" if len(found) > 60 else ""))
    sys.exit(f"{len(found)} line(s) a public repo should not have")
print("ok")
