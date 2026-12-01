"""Run: python3 tests/test_scan_js_plain.py
A big hand-written script wrapped in one (function () { ... })() is outlined function by function (a 1.1 MB,
16,460-line website script outlined as "no functions found"); a minified bundle of the same size is still skipped;
an Odoo ES module does not get its inner helpers listed.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import scan_js  # noqa: E402

BODY = "".join(f"            const v{k} = {{ a: '{{', b: `x ${{1}}` }}; // }} brace in a comment\n" for k in range(160))
FUNCS = "".join(f"        function render{n}View(state) {{\n{BODY}            return v0;\n        }}\n\n" for n in range(101))
IIFE = "/* app */\n(function () {\n    function initApp() {\n" + FUNCS + "    }\n    initApp();\n})();\n"


def test_iife_listed():
    assert len(IIFE) > scan_js.MAX_BYTES, len(IIFE)
    t0 = time.time()
    units = scan_js.scan("/m/static/src/js/app.js", IIFE, "m")
    took = time.time() - t0
    names = [u["name"] for u in units]
    assert names[0] == "initApp" and "render0View" in names and "render100View" in names, names[:5]
    assert len(units) == 102, len(units)
    r = next(u for u in units if u["name"] == "render7View")
    assert IIFE.splitlines()[r["line"] - 1].strip().startswith("function render7View"), r
    assert IIFE.splitlines()[r["end"] - 1].strip() == "}", r
    assert took < 15, took


def test_minified_skipped():
    mini = IIFE.replace("\n", " ")
    assert scan_js.scan("/m/static/src/js/app.min.js", mini, "m") == []


def test_es_module_inner_helpers_not_listed():
    js = ('import { Component } from "@odoo/owl";\nexport class X extends Component {\n    setup() {\n'
          '        function helper() {\n            return 1;\n        }\n    }\n}\n')
    names = [u["name"] for u in scan_js.scan("/m/static/src/x.js", js, "m")]
    assert "helper" not in names and "X" in names, names


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
