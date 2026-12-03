"""Run: python3 tests/test_ui_explore.py
`ui check` clicks through the page (ui_engine.Engine.explore) on a fake page, no Odoo started: one line per click with
the error and its first stack frame, a dropdown's items clicked after the dropdown, the click / time budget naming what
was not reached, a dialog the page load left open never blamed on a click, the page opened again at the end. Then the
client side: the report lines, --ref (yours beside the reference, Pillow / ffmpeg / neither), the MCP arguments.
"""
import ast
import contextlib
import io
import json
import os
import re
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_ui, mcp_server  # noqa: E402

SRC = open(os.path.join(os.path.dirname(cmd_ui.__file__), "ui_engine.py"), encoding="utf-8").read()
tree = ast.parse(SRC)
engine = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Engine")
keep = [n for n in engine.body if isinstance(n, ast.Assign) and any(
    isinstance(t, ast.Tuple) or getattr(t, "id", "") in ("CANDS", "AFTER") for t in n.targets)
    or isinstance(n, ast.FunctionDef) and n.name in ("explore", "explore_one", "reach", "click_problems", "cmd_check", "nav")]
split = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "split_db_data")
ns = {"json": json, "re": re, "time": __import__("time"), "COLD_WAIT": 150}
exec(compile(ast.fix_missing_locations(ast.Module([split, ast.ClassDef(name="Explore", bases=[], keywords=[], body=keep,
                                                                      decorator_list=[], type_params=[])], [])),
             "ui_engine.py", "exec"), ns)
BASE = "http://127.0.0.1:8069"
STACK = ("Uncaught TypeError: Cannot read properties of undefined (reading 'toUpperCase')\n"
         f"    at {BASE}/x/static/src/app.js:16:96\n    at Array.map (<anonymous>)\n"
         f"    at renderReminderRulesList ({BASE}/x/static/src/app.js:16:60)\n    at btn.onclick ({BASE}/x/app.js:40:9)")


class Page(ns["Explore"]):
    """Buttons Dashboard (fine), Reminders (throws), More (a dropdown with Help, which opens a dialog, and Docs, whose
    view stays empty); an error dialog left open by the page load."""

    def __init__(self):
        self.errors, self.console, self.clicked, self.navigated = [], [], [], 0
        self.open_menu, self.dialogs, self.page = False, 1, {"rpc": [], "js": []}
        self.emptied = []
        self.b = mock.Mock(navigate_to=lambda url, wait_stop=True: self.reload())

    def reload(self):
        self.navigated += 1
        self.open_menu, self.dialogs = False, 1

    def base_url(self):
        return BASE

    def cands(self):
        out = [{"key": f"BUTTON.nav|{t}", "label": t, "menu": False} for t in ("Dashboard", "Reminders", "More")]
        return out + ([{"key": f"A.dropdown-item|{t}", "label": t, "menu": True} for t in ("Help", "Docs")]
                      if self.open_menu else [])

    def js(self, expr, timeout=20):
        if expr == "location.href":
            return BASE + "/crm"
        if expr.startswith("JSON.stringify({\n      errors"):
            return json.dumps({"errors": ["ERROR DIALOG: Oops (from the page load)"], "dialog": self.dialogs,
                               "emptied": self.emptied, "added": getattr(self, "added", 0)})
        if expr.startswith("JSON.stringify({rpc"):
            return json.dumps(self.page)
        if "c.e.click()" in expr or "p.e.click()" in expr:
            key = json.loads(re.search(r'x\.key === ("[^"]*")', expr).group(1))
            self.clicked.append(key)
            label = key.split("|")[1]
            if label == "Reminders":
                self.errors.append(STACK)
            elif label == "More":
                self.open_menu = not self.open_menu
            elif label == "Help":
                self.dialogs += 1
            elif label == "Docs":
                self.emptied = ["div#content"]
                self.added = getattr(self, "draws", 0)
            return None
        if ".some((x) => x.key ===" in expr:
            key = json.loads(re.search(r'x\.key === ("[^"]*")', expr).group(1))
            return any(c["key"] == key for c in self.cands())
        if ".map((c) => c.key)" in expr:
            return [c["key"] for c in self.cands()]
        if ".map((c) => ({key" in expr:
            return self.cands()
        return None

    def reset_page_log(self):
        self.errors.clear()
        self.emptied = []
        self.added = 0

    def idle(self, backend=True, timeout=20):
        return 100, ""

    def press_escape(self):
        self.open_menu = False
        self.dialogs = 1

    def orphan_models(self):
        return set()


p = Page()
res = p.explore()
assert res["clicks"] == [
    'click "Dashboard" -> OK',
    "click \"Reminders\" -> ERROR TypeError: Cannot read properties of undefined (reading 'toUpperCase') at "
    "/x/static/src/app.js:16:96 in renderReminderRulesList",
    'click "More" -> OK',
    'click "More > Help" -> OK (opened a dialog)',
    'click "More > Docs" -> ERROR div#content is empty after the click (the view it should show did not render)',
], res["clicks"]
assert res["not_reached"] == [] and p.navigated == 1, (res, p.navigated)      # the checked screen again at the end
# a revealed item: its dropdown opened again first
assert p.clicked[-2:] == ["BUTTON.nav|More", "A.dropdown-item|Docs"], p.clicked

# a mode switch: the click empties one part (a t-if turned off) and draws others: no blank-view error
p = Page()
p.draws = 5
res = p.explore()
assert 'click "More > Docs" -> OK' in res["clicks"], res["clicks"]

# the budget: what was not reached is named
p = Page()
p.EXPLORE_CAP = 2
res = p.explore()
assert len(res["clicks"]) == 2 and res["not_reached"] == ["More"] and "not reached" in res["explored"], res

# check: a click that broke the page fails the check, with one issue pointing at the clicks
p = Page()
p.cmd_shot = lambda *a, **k: {"ok": True, "issues": [], "screenshot": "s.png"}
res = p.cmd_check("/crm", explore=True)
assert res["ok"] is False and res["issues"] == ["2 click(s) broke the page (clicks below)"], res
p = Page()
p.cmd_shot = lambda *a, **k: {"ok": True, "issues": [], "screenshot": "s.png"}
assert "clicks" not in p.cmd_check("/crm")                                   # crawl / screens: no click-through

# the report
out = io.StringIO()
with contextlib.redirect_stdout(out):
    rc = cmd_ui.report({"ok": False, "url": "u", "issues": ["1 click(s) broke the page (clicks below)"],
                        "clicks": ['click "A" -> OK', 'click "B" -> ERROR boom at f (/a.js:1:2)'],
                        "not_reached": ["C"], "explored": "2 click(s) in 1 s; not reached: 1",
                        "screenshot": "s.png", "screenshot_dark": "s-dark.png", "dark_how": "prefers-color-scheme: dark emulated"})
text = out.getvalue()
assert rc == 1 and '    click "B" -> ERROR boom at f (/a.js:1:2)' in text and "not reached: C" in text, text
assert "dark variant: s-dark.png  (prefers-color-scheme: dark emulated)" in text, text
out = io.StringIO()
with contextlib.redirect_stdout(out):
    cmd_ui.report({"ok": True, "url": "u", "clicks": [], "not_reached": []})
assert "nothing to click" in out.getvalue(), out.getvalue()

# --ref: one picture, yours left and the reference right at the same height; ffmpeg when Pillow is missing
with tempfile.TemporaryDirectory() as d:
    try:
        from PIL import Image
    except ImportError:
        Image = None
    if Image is not None:
        mine, ref = os.path.join(d, "shot.png"), os.path.join(d, "ref.png")
        Image.new("RGB", (400, 300), "red").save(mine)
        Image.new("RGB", (200, 600), "blue").save(ref)
        got = cmd_ui.compare_ref(mine, ref)
        pic = Image.open(os.path.join(d, "shot-vs-ref.png"))
        assert pic.size == (400 + 16 + 100, 300 + 40), pic.size
        assert pic.getpixel((10, 200)) == (255, 0, 0) and pic.getpixel((450, 200)) == (0, 0, 255)
        assert "left: yours, right: reference" in got["compare"] and "before you say done" in got["compare"], got
        with mock.patch.dict(sys.modules, {"PIL": None}):
            import shutil
            if shutil.which("ffmpeg"):
                os.remove(os.path.join(d, "shot-vs-ref.png"))
                got = cmd_ui.compare_ref(mine, ref)
                assert Image.open(os.path.join(d, "shot-vs-ref.png")).size[1] == 340, got
                assert "left: yours, right: reference" in got["compare"], got
            with mock.patch("shutil.which", return_value=None):
                assert "cannot put the two side by side" in cmd_ui.compare_ref(mine, ref)["compare"]

# the MCP tool: ref= and explore=false reach the command line
spec = next(t for t in mcp_server.TOOLS if t[0] == "odoo_ui")
assert spec[4]({"do": "shot", "target": "/crm", "ref": "/x/design.png"})[-2:] == ["--ref", "/x/design.png"]
assert spec[4]({"do": "check", "target": "/crm", "explore": "false"})[-1] == "--no-explore"
assert "--no-explore" not in spec[4]({"do": "check", "target": "/crm"})
# ui check asks the engine to explore, ui shot for the dark variant; --no-explore turns it off
for argv, want in ((["check", "/crm"], {"explore": True}), (["check", "/crm", "--no-explore"], {"explore": False}),
                   (["shot", "/crm"], {"dark": True})):
    with mock.patch.object(cmd_ui, "call", return_value={"ok": True}) as call, contextlib.redirect_stdout(io.StringIO()), \
            mock.patch("odoo_agent.disk_cache.BASE", tempfile.mkdtemp()):
        cmd_ui.run(None, None, ({"db": "d"}, ""), None, argv + ["--db", "d", "--own"])
    assert all(call.call_args[0][2][k] == v for k, v in want.items()), (argv, call.call_args)
print("ok")

# dashboard cards: a tile ten times larger than the list it opens is an aggregate (a sum), a note; a small mismatch an issue
cards_fn = next(n for n in engine.body if isinstance(n, ast.FunctionDef) and n.name == "cmd_cards")
cns = {"re": re, "CARDS": "CARDS", "CARDS_ELEMS": "ELEMS", "LISTED": "LISTED"}
exec(compile(ast.fix_missing_locations(ast.Module([ast.ClassDef(name="Cards", bases=[], keywords=[], body=[cards_fn],
                                                                decorator_list=[], type_params=[])], [])), "ui_engine.py", "exec"), cns)


class Dash(cns["Cards"]):
    def __init__(self, tiles, listed):
        self.tiles, self.listed, self.n = tiles, listed, 0

    def cmd_open(self, target, login=None):
        self.n = 0
        return {}

    def idle(self, backend=True):
        pass

    def js(self, expr):
        if expr == "CARDS":
            return self.tiles
        if expr == "LISTED":
            return self.listed
        if expr.startswith("location.href"):
            self.n += 1
            return "a" if self.n == 1 else "b"           # the click moved to the list
        return True


res = Dash([{"i": 0, "label": "Rows served", "n": "4,230,960", "count": True}], {"n": 1693, "view": "list"}).cmd_cards("x")
assert not res["issues"] and "aggregate" in res["notes"][0], res
res = Dash([{"i": 0, "label": "Late orders", "n": "12", "count": True}], {"n": 9, "view": "list"}).cmd_cards("x")
assert res["issues"] == ["card 'Late orders' shows 12 but its list has 9 record(s)"], res
print("ok: dashboard cards: aggregate vs count")
