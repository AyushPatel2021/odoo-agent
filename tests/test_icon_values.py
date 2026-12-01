"""Run: python3 tests/test_icon_values.py
Icon names held as VALUES on Odoo 20 (a record's icon field, an 'icon' key in Python) get the same check as the icon=
and class= attributes: a fa-* name shows nothing there, the 20 name is given. 17-19 (Font Awesome ships) stay quiet.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_icons  # noqa: E402


def checkout(root, v):
    os.makedirs(os.path.join(root, "odoo"))
    open(os.path.join(root, "odoo", "release.py"), "w").write(f"version_info = ({v}, 0, 0, 'final', 0, '')\n")
    if v >= 20:
        os.makedirs(os.path.join(root, "addons", "web"))
        open(os.path.join(root, "addons", "web", "icons.py"), "w").write(
            "ICONS = {\n    'local_shipping': {\n        'tags': []},\n    'checklist': {\n        'tags': []},\n}\n")
    return types.SimpleNamespace(src=root)


XML = ['<field name="icon">fa-truck</field>',                    # 1 ERROR
       '<field name="icon">checklist</field>',                   # 2 ok
       '<field name="icon">/base/static/img/icons/x.png</field>',  # 3 a module icon path, no name
       '<field name="icon_class">oi-filled</field>']             # 4 a modifier class field, not an icon name
PY = ["        return {'type': 'ir.actions.client', 'icon': 'fa-truck'}",   # 1 ERROR
      "        vals = {'icon': 'local_shipping'}",                              # 2 ok
      "        # 'icon': 'fa-truck' was the 17 name"]                           # 3 a comment

with tempfile.TemporaryDirectory() as d20, tempfile.TemporaryDirectory() as d17:
    ix20, ix17 = checkout(d20, 20), checkout(d17, 17)
    got = verify_icons.check_icons(ix20, "/m/x/data/a.xml", XML, set(range(1, len(XML) + 1)))
    assert [(f[0], f[1]) for f in got] == [(1, "ERROR")], got
    assert "local_shipping" in got[0][3], got
    got = verify_icons.check_icons_py(ix20, PY, set(range(1, len(PY) + 1)))
    assert [(f[0], f[1]) for f in got] == [(1, "ERROR")] and "local_shipping" in got[0][3], got
    assert verify_icons.check_icons_py(ix17, PY, set(range(1, len(PY) + 1))) == []

print("test_icon_values: ok")
