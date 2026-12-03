"""Run: python3 tests/test_ui_find.py
`ui click` finds its target with FIND (odoo_agent/ui_engine.py) in a real headless Chrome: a CSS selector that starts
with a tag (input.o_searchview_input) is a selector, not a text to look for ("nothing visible to click matches" while
the next `ui type` typed into that very input); a text the browser cannot parse as CSS ("Mr. Smith", "Ref: 12") is
still found by its text.
"""
import ast
import json
import os
import shutil
import signal
import subprocess
import tempfile
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)

src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "odoo_agent", "ui_engine.py")).read()
FIND = next(ast.literal_eval(n.value) for n in ast.parse(src).body
            if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "FIND")
chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
if not chrome:
    print("skip: no Chrome")
    raise SystemExit(0)

QUERIES = ["input.o_searchview_input", "button.btn-primary", "div#side [name=x]", ".o_hidden_only",
           "Mr. Smith", "Ref: 12", "Save", "action_confirm"]
page = f"""<!doctype html><html><body>
<div class="o_searchview"><input class="o_searchview_input o_input" id="sv"></div>
<button class="btn btn-primary" id="bp">Go</button>
<div id="side"><span name="x" id="sx">x</span></div>
<span class="o_hidden_only" style="display:none">hidden</span>
<button id="smith">Mr. Smith</button><button id="ref">Ref: 12</button>
<button id="save">Save</button><button name="action_confirm" id="conf">Confirm</button>
<pre id="out"></pre>
<script>const FIND = {FIND};
document.getElementById('out').textContent = JSON.stringify({json.dumps(QUERIES)}.map((q) => {{
  try {{ const [e] = FIND(q); return e ? e.id : null; }} catch (err) {{ return 'THROW ' + err.name; }} }}));</script>
</body></html>"""
tmp = tempfile.mkdtemp(prefix="oa-find-")
try:
    open(os.path.join(tmp, "p.html"), "w").write(page)
    p = subprocess.Popen([chrome, "--headless=new", "--disable-gpu", f"--user-data-dir={tmp}/prof", "--dump-dom",
                          f"file://{tmp}/p.html"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                         start_new_session=True)
    try:
        dom, _ = p.communicate(timeout=60)
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)          # the whole Chrome tree, on every path
        except ProcessLookupError:
            pass
    got = json.loads(dom.split('<pre id="out">')[1].split("</pre>")[0].replace("&quot;", '"'))
    want = ["sv", "bp", "sx", None, "smith", "ref", "save", "conf"]
    assert got == want, list(zip(QUERIES, got, want))
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print("ok")

# Page.navigate gives up after 20 s while a fresh engine builds its assets: `ui open` FAILed "Page.navigate" on the
# first try. nav() navigates again (and marks the cold start) until it answers, COLD_WAIT at most
import time  # noqa: E402
cls = next(n for n in ast.parse(src).body if isinstance(n, ast.ClassDef) and any(
    isinstance(m, ast.FunctionDef) and m.name == "nav" for m in n.body))
nav = next(m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name == "nav")
ns = {"time": time, "COLD_WAIT": 150}
exec(compile(ast.Module([nav], []), "ui_engine.py", "exec"), ns)


class FakeBrowser:
    def __init__(self, fails):
        self.fails, self.calls = fails, 0

    def navigate_to(self, url, wait_stop=False):
        self.calls += 1
        if self.calls <= self.fails:
            raise TimeoutError(f"Page.navigate({{'url': '{url}'}})")


class Eng:
    pass


e = Eng(); e.b = FakeBrowser(2); e.cold = False
ns["nav"](e, "http://x/odoo")
assert e.b.calls == 3 and e.cold, (e.b.calls, e.cold)
e = Eng(); e.b = FakeBrowser(0); e.cold = False
ns["nav"](e, "http://x/odoo")
assert e.b.calls == 1 and not e.cold
ns["COLD_WAIT"] = -1                                         # past the wait: the timeout is the answer
e = Eng(); e.b = FakeBrowser(5); e.cold = False
try:
    ns["nav"](e, "http://x/odoo")
    raise AssertionError("no TimeoutError after COLD_WAIT")
except TimeoutError:
    pass
print("ok: nav")
