"""Run: python3 tests/test_example_patterns.py
odoo-agent example answers a module pattern (a cron, a settings field, a header button, access rows, a red list row ...)
with the idiom core writes for it in THIS checkout, in its first three places: word matching on names found a good one
for 4 of 25 common patterns on 20 (an agent then ran ~25 core greps). Each case: the words, and what the source at
one of the first three places printed must hold. Older checkouts give their own idiom (17: oe_chatter / kanban-box /
_trigger() batches are accepted where they are that version's)."""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import re
import subprocess
import sys

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent")
CASES = [
    ("settings field stored as a system parameter", r"config_parameter\s*="),
    ("save a value from the settings page in ir.config_parameter", r"config_parameter\s*="),
    ("daily cron that marks overdue records", r'model="ir\.cron"'),
    ("process records in chunks in a cron", r"_commit_progress\(|_notify_progress\(|\._trigger\(\)"),
    ("approve button that changes the status", r'<button[^>]*name="action_\w+"'),
    ("show late records in red in the list view", r"decoration-danger="),
    ("csv access file for a new model and the internal user group", r"base\.group_user"),
    ("salesperson sees only his own leads", r"user_id"),
    ("auto increment reference number like SO001", r"next_by_code\("),
    ("make sure the end date is not before the start date", r"@api\.constrains\("),
    ("progress stages bar at the top of the form", r'widget="statusbar"'),
    ("chatter on a form", r"<chatter|oe_chatter"),
    # agents' own words: they got product helpers or nothing, then read res_config.py / grepped crm, fleet
    ("config_parameter", r"config_parameter\s*="),
    ("record model ir.config_parameter key", r'config_parameter\s*=|model="ir\.config_parameter"'),
    ("menuitem settings action res_config_settings", r"""['"]module['"]\s*:"""),
]


def first_places(out):
    return re.findall(r"((?:addons|odoo)/[\w./-]+\.(?:py|xml|csv|js)):(\d+)", out)[:3]


ran = 0
for v in (20, 17):
    src = os.path.expanduser(f"~/workspace/odoo{v}")
    if not os.path.isdir(os.path.join(src, "odoo")):
        continue
    for words, pat in CASES:
        out = subprocess.run([sys.executable, TOOL, "example", *words.split()], cwd=src, capture_output=True, text=True,
                             env=dict(os.environ, ODOO_AGENT_SCOPE="everywhere"), timeout=180).stdout
        good = False
        for rel, n in first_places(out):
            lines = open(os.path.join(src, rel), encoding="utf-8", errors="ignore").read().splitlines()
            good |= any(re.search(pat, ln) for ln in lines[max(0, int(n) - 4):int(n) + 3])
        assert good, (v, words, out[:600])
        ran += 1
print(f"ok: {ran} pattern cases")

# 20: "return icon" names icons of addons/web/icons.py (agents grepped that file 2 to 3 times)
src20 = os.path.expanduser("~/workspace/odoo20")
if os.path.isfile(os.path.join(src20, "addons", "web", "icons.py")):
    out = subprocess.run([sys.executable, TOOL, "example", "return", "icon"], cwd=src20, capture_output=True, text=True,
                         env=dict(os.environ, ODOO_AGENT_SCOPE="everywhere"), timeout=120).stdout
    names = re.search(r"# icon names for 'return'[^:]*\): (.*)", out)
    assert names and "arrow_back" in names.group(1).split(", "), out[:600]
    icons = open(os.path.join(src20, "addons", "web", "icons.py")).read()
    assert all(f"'{n}':" in icons for n in names.group(1).split(", ")), "every name printed exists"
    print("ok: icon names by tag")

