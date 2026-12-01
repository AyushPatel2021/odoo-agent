"""Run: python3 tests/test_show_missing_path.py
show / where on a file path that does not exist: the nearest existing folder and its files, closest names first, not
a member named 'js' ('bus_service.js' answered with AssetsBundle.js; on 20 the file is bus_plugin.js).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_show  # noqa: E402

src = tempfile.mkdtemp()
for rel in ("addons/bus/static/src/services/bus_plugin.js", "addons/bus/static/src/services/worker_plugin.js",
            "addons/web/static/src/core/registry.js"):
    os.makedirs(os.path.dirname(os.path.join(src, rel)), exist_ok=True)
    open(os.path.join(src, rel), "w").write("")
ix = types.SimpleNamespace(src=src, roots=[os.path.join(src, "addons")], rel=lambda p: os.path.relpath(p, src))
got = cmd_show.missing_path(ix, "bus/static/src/services/bus_service.js")       # relative to an addons root
assert got.startswith("NOT FOUND: no file bus/static/src/services/bus_service.js") and \
    "addons/bus/static/src/services/ holds bus_plugin.js" in got, got
got = cmd_show.missing_path(ix, "addons/web/static/src/core/bus/bus_service.js")  # a folder that is not there either
assert "addons/web/static/src/core/ holds" in got and "registry.js" in got, got
assert "under the checkout" in cmd_show.missing_path(ix, "nowhere/x.js")
# not_found takes the path branch for a path, never the member split on '.'
try:
    cmd_show.not_found(ix, "bus/static/src/services/bus_service.js")
    raise AssertionError("no exit")
except SystemExit as e:
    assert e.code == 1
print("ok")
