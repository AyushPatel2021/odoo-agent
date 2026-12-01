"""Run: python3 tests/test_isolation.py
The suite never touches this machine's live state (real sessions use it at the same time): every test file imports
tests/_isolate.py first; after it the session file, config, caches and ui / sync / history state all point at the
test's own temp folder; and a few tests that write that state (history, sync, switches) leave the
real /tmp/odoo-agent-*, ~/.config/odoo-agent and ~/.cache/odoo-agent unchanged. Real sessions may write there while
this runs, so a change counts only when it holds the test's own temp folder name (oa-test-).
"""
import os
REAL_CACHE = os.environ.get("ODOO_AGENT_SHARED_CACHE") or os.environ.get("ODOO_AGENT_CACHE") \
    or os.path.expanduser("~/.cache/odoo-agent")
REAL_CONFIG = os.path.expanduser("~/.config/odoo-agent")
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import glob
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from odoo_agent import cmd_ui, disk_cache, history, index, project, server_sync  # noqa: E402

# every test file imports _isolate before odoo_agent
for f in sorted(glob.glob(os.path.join(HERE, "test_*.py"))):
    lines = open(f, encoding="utf-8").read().split("\n")
    first = [i for i, ln in enumerate(lines) if re.match(r"(import|from) (_isolate|odoo_agent)\b", ln)]
    assert first and lines[first[0]].startswith("import _isolate"), f"{f}: import _isolate before odoo_agent"

# everything a run writes points at the test's own folder
for path in (project._session_file("agy-latest"), disk_cache.BASE, history.BASE,
             cmd_ui.STATE_DIR, server_sync.STATE, tempfile.gettempdir()):
    assert path.startswith(_isolate.ROOT), path
assert "CLAUDE_CODE_SESSION_ID" not in os.environ and os.environ["ODOO_AGENT_SCOPE"]
# the index of a real checkout is shared (content-keyed, ~40 s to build); a fixture's stays private
assert index.db_path(os.path.expanduser("~/workspace/odoo20")).startswith(REAL_CACHE + os.sep)
assert index.db_path(tempfile.mkdtemp()).startswith(_isolate.ROOT)

SHARED = re.compile(r"[0-9a-f]{12}(\.sqlite.*|-analogues\.json)$|checkout_.*\.pickle$|\.vacuumed$")


def snapshot():
    files = glob.glob("/tmp/odoo-agent-*")
    for top in (REAL_CACHE, REAL_CONFIG):
        for d, _dirs, names in os.walk(top):
            files += [os.path.join(d, n) for n in names if not SHARED.search(n)]
    out = {}
    for p in files:
        try:
            st = os.stat(p)
            out[p] = (st.st_mtime_ns, st.st_size)
        except OSError:
            pass
    return out


def leaked(before):
    bad = []
    for p, st in snapshot().items():
        if before.get(p) != st and os.path.isfile(p):
            try:
                with open(p, "rb") as fh:
                    if b"oa-test-" in fh.read(4 << 20):
                        bad.append(p)
            except OSError:
                pass
    return bad


env = {k: v for k, v in os.environ.items() if k not in ("TMPDIR", "ODOO_AGENT_CACHE")}

# the detector itself: a write to the real /tmp that names a test folder is caught
before = snapshot()
probe = f"/tmp/odoo-agent-session-isolation-probe-{os.getpid()}.json"
try:
    subprocess.run([sys.executable, "-c", f"open({probe!r}, 'w').write('{{\"cwd\": \"/tmp/oa-test-x\"}}')"], check=True)
    assert leaked(before) == [probe], leaked(before)
finally:
    os.remove(probe)

for name in [n for n in ("test_history.py", "test_server_sync.py", "test_switches.py") if os.path.exists(os.path.join(HERE, n))]:
    before = snapshot()
    r = subprocess.run([sys.executable, os.path.join(HERE, name)], env=env, capture_output=True, text=True, timeout=900)
    assert r.returncode == 0, (name, r.stdout[-2000:], r.stderr[-2000:])
    bad = leaked(before)
    assert not bad, f"{name} wrote the live state: {bad}"
print("isolation: ok")
