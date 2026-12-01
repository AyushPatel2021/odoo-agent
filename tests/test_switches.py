"""Run: python3 tests/test_switches.py  (every per-folder switch of the card and every setup switch: the default when
the key is missing and what each value does; temp HOME, cards and folders, no Odoo, no model session)."""
import io
import json
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import shutil
import sys
import tempfile
from contextlib import redirect_stdout
from importlib.machinery import SourceFileLoader

REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, REPO)
tmp = tempfile.mkdtemp()
for k in [k for k in os.environ if k.startswith("CLAUDE")]:
    del os.environ[k]                             # the session id would scope cwd to this session's own folder
os.environ.update(ODOO_AGENT_CARDS=os.path.join(tmp, "cards"), ODOO_AGENT_CACHE=os.path.join(tmp, "cache"),
                  HOME=os.path.join(tmp, "home"))
# no real claude / codex: their own commands would reach past the temporary HOME
os.environ["PATH"] = os.pathsep.join(d for d in os.environ["PATH"].split(os.pathsep)
                                     if not any(os.path.exists(os.path.join(d, x)) for x in ("claude", "codex")))
os.makedirs(os.environ["ODOO_AGENT_CARDS"])
from odoo_agent import cmd_panel, permissions, project  # noqa: E402


def write(rel, body):
    p = os.path.join(tmp, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


write("odoo18/odoo-bin", "")
write("odoo18/odoo/release.py", "version_info = (18, 0, 0, 'final', 0, '')\n")
on_dir, off_dir = os.path.join(tmp, "odoo18", "shop"), os.path.join(tmp, "odoo18", "quiet")
for d in (on_dir, off_dir):
    write(f"odoo18/{os.path.basename(d)}/shop_x/__manifest__.py", "{'name': 'x', 'depends': ['base']}")
    write(f"odoo18/{os.path.basename(d)}/shop_x/views/v.xml", "<odoo>\n<tree/>\n</odoo>\n")


def card(path, **keys):
    cmd_panel.save_card(path, "18", dict(keys))


# 1 agent_on / card_list: no card or no key = on / None, `agent: off` = off in that folder only
assert project.agent_on(on_dir) and project.card_list(on_dir, "allow") is None
card(off_dir, agent="off")
assert not project.agent_on(off_dir) and project.agent_on(on_dir), "a switch of one folder reached another"
card(off_dir, agent="")

# 2 the panel with EVERY action switched off writes `none`, not an empty value (that was dropped, so a missing key
# allowed every action)
card(off_dir, allow="")
head = project.find_card(off_dir)[0]
assert head["allow"] == "none", head
for cmd in ("git commit -m x", "createdb x", "odoo-agent try shop_x", "./odoo-bin -d x"):
    assert permissions.refused_action({"tool_name": "Bash", "tool_input": {"command": cmd}}, off_dir), cmd
# no allow: line: commit / push and creating / dropping databases are off by default; try / test / screens on
for cmd in ("git commit -m x", "git push", "createdb x", "dropdb x"):
    assert permissions.refused_action({"tool_name": "Bash", "tool_input": {"command": cmd}}, on_dir), cmd
assert not permissions.refused_action({"tool_name": "Bash", "tool_input": {"command": "odoo-agent try shop_x"}}, on_dir)
assert project.allowed(on_dir) == {"server", "upgrade", "copies", "testdata"}
card(off_dir, allow="git,copies")
assert not permissions.refused_action({"tool_name": "Bash", "tool_input": {"command": "git push"}}, off_dir)
assert permissions.refused_action({"tool_name": "Bash", "tool_input": {"command": "dropdb x"}}, off_dir)

# 6 `rules: on` (the panel's "Project-only checks" switch) turns every house rule on; a named list only those
oc = SourceFileLoader("oc", os.path.join(REPO, "bin", "odoo-check")).load_module()
cwd = os.getcwd()
card(on_dir, rules="on")
assert oc.Ctx(os.path.join(on_dir, "shop_x", "__manifest__.py")).rules == oc.PROJECT_RULES
card(on_dir, rules="ticket,dash")
assert oc.Ctx(os.path.join(on_dir, "shop_x", "__manifest__.py")).rules == {"ticket", "dash"}
card(on_dir, rules="")
assert oc.Ctx(os.path.join(on_dir, "shop_x", "__manifest__.py")).rules == set()
os.chdir(cwd)

# 7 browser_tests: never = no Chrome: screens stops before any database or browser work
from odoo_agent import cmd_screens, cmd_try  # noqa: E402
cmd_try.Sandbox = lambda *a, **k: (_ for _ in ()).throw(AssertionError("screens started a sandbox"))
card(on_dir, browser_tests="never", test_db="copy")
buf = io.StringIO()
with redirect_stdout(buf):
    assert cmd_screens.run([os.path.join(on_dir, "shop_x")]) == 0
assert "browser_tests: never" in buf.getvalue(), buf.getvalue()
try:
    cmd_try.rule(project.find_card(on_dir), "browser_tests", "sometimes", ("always", "never"))
    raise AssertionError("a wrong value passed")
except SystemExit as e:
    assert "browser_tests must be one of always, never" in str(e), e
assert cmd_try.rule(None, "test_db", None, ("card", "copy")) is None          # no card: ask

# 8 a value the tool does not understand is refused where it is written
from odoo_agent import cmd_init  # noqa: E402
try:
    card(on_dir, allow="server,servers")
    raise AssertionError("the panel saved an unknown action")
except ValueError as e:
    assert "servers unknown" in str(e), e
os.chdir(on_dir)
with redirect_stdout(io.StringIO()) as out:
    assert cmd_init.run(["--set", "browser_tests=no"]) == 1
assert "browser_tests: no is not one of ask, always, never" in out.getvalue(), out.getvalue()
assert "browser_tests: never" in open(project.find_card(on_dir)[1]).read(), "the refused value was written"
with redirect_stdout(io.StringIO()):
    assert cmd_init.run(["--set", "tests=ask"]) == 0
# a key no card has is refused (an agent wrote dummy: 1 into the card)
with redirect_stdout(io.StringIO()) as out:
    assert cmd_init.run(["--set", "dummy=1"]) == 1
assert "dummy is no card key" in out.getvalue() and "dummy:" not in open(project.find_card(on_dir)[1]).read(), out.getvalue()
# the module identity Odoo's own lint refuses never reaches the card (a headless build saved website=odoo.com)
with redirect_stdout(io.StringIO()) as out:
    assert cmd_init.run(["--set", "website=https://www.odoo.com"]) == 1
assert "odoo.com is not this project's site" in out.getvalue() and \
    "website: https://www.odoo.com" not in open(project.find_card(on_dir)[1]).read(), out.getvalue()
os.chdir(cwd)

# 9 setup tools on, then off: each agent's own settings come back byte-identical after off
home = os.environ["HOME"]
user = {".claude/settings.json": json.dumps({"permissions": {"allow": ["Bash(ls)"]}, "model": "my-model",
                                           "note": "café"}, indent=4, ensure_ascii=False) + "\n",
        ".codex/config.toml": 'model = "gpt"\n\n[mcp_servers.other]\ncommand = "x"\n',
        "snap/antigravity-cli/common/.gemini/config/mcp_config.json": json.dumps({"mcpServers": {"gh": {"command": "gh"}}})}
for rel, text in user.items():
    os.makedirs(os.path.dirname(os.path.join(home, rel)), exist_ok=True)
    open(os.path.join(home, rel), "w").write(text)
from odoo_agent import install  # noqa: E402


def setup(*argv):
    with redirect_stdout(io.StringIO()) as out:
        rc = install.setup(list(argv))
    return rc, out.getvalue()


def files():
    return {rel: open(os.path.join(home, rel)).read() for rel in user}


assert setup("tools", "on", "codex")[0] == 0 and "[mcp_servers.odoo]" in files()[".codex/config.toml"]
setup("tools", "off", "codex")
assert files() == user, files()[".codex/config.toml"]
assert setup("tools", "on", "antigravity")[0] == 0 and '"odoo"' in files()["snap/antigravity-cli/common/.gemini/config/mcp_config.json"]
setup("tools", "off", "antigravity")
assert files() == user and not os.path.lexists(os.path.join(home, "snap/antigravity-cli/common/.gemini/config/skills/odoo"))
assert setup("tools", "sideways")[0] == 2 and setup("tools", "on", "gemini")[0] == 2   # usage, nothing written
assert files() == user
shutil.rmtree(tmp, ignore_errors=True)
# the card's browser_tests: never beats an agent's --browser always (the user's rule wins)
from odoo_agent import cmd_try as _ct  # noqa: E402
assert _ct.rule(({"browser_tests": "never"}, "c.md", ""), "browser_tests", "always", ("always", "never")) == "never"
assert _ct.rule(({"browser_tests": "always"}, "c.md", ""), "browser_tests", "never", ("always", "never")) == "never"
assert _ct.rule(({}, "c.md", ""), "browser_tests", "always", ("always", "never")) == "always"
# allow: without server = the ui engine works on the user's own running server only, never starts one
from odoo_agent import cmd_ui as _cu  # noqa: E402
_saved = (_cu.setup, _cu._user_server, _cu.running)
_cu.setup, _cu._user_server = (lambda card, db=None: ("/src", "pdb", "py", "addons")), (lambda *a, **k: None)
_cu.running = lambda db: (_ for _ in ()).throw(RuntimeError("went on to start"))
try:
    for allow, refused in (("git,copies", True), ("none", True), ("server,copies", False)):
        try:
            _cu.start(({"allow": allow, "db": "pdb"}, "c.md", ""), quiet=True)
        except SystemExit as e:
            assert refused and "do not allow starting Odoo servers" in str(e), (allow, e)
        except RuntimeError:
            assert not refused, allow
        else:
            raise AssertionError(allow)
finally:
    _cu.setup, _cu._user_server, _cu.running = _saved
# allow: testdata (panel "Make test customers and records") is the only way the ui engine gets to write a portal
# customer into a real database; a card with no allow: line does not give it
from odoo_agent import project as _pj  # noqa: E402
assert "testdata" in _pj.LISTS["allow"]
_conf = lambda allow: "testdata" in {x.strip().lower() for x in (allow or "").split(",")}  # noqa: E731
assert _conf("server, testdata") and not _conf("") and not _conf(None) and not _conf("server,copies")
# odoo-agent only in project folders with a card (`setup scope cards`): no card -> off, the commands and the
# MCP tools say so; a card -> on; the env override (benchmark runs) wins over the saved choice
import json as _json  # noqa: E402
import subprocess as _sp  # noqa: E402
import tempfile as _tf2  # noqa: E402
from unittest import mock as _mock  # noqa: E402
with _tf2.TemporaryDirectory() as _h:
    os.makedirs(os.path.join(_h, ".config", "odoo-agent"))
    _cfg = os.path.join(_h, ".config", "odoo-agent", "config.json")
    _bare = os.path.join(_h, "bare")
    os.makedirs(_bare)
    with _mock.patch.dict(os.environ, {"HOME": _h, "ODOO_AGENT_SCOPE": "", "CLAUDE_CODE_SESSION_ID": ""}):
        assert not _pj.agent_on(_bare)                                            # default: only folders with a card
        _json.dump({"scope": "everywhere"}, open(_cfg, "w"))
        assert _pj.agent_on(_bare)
        _json.dump({"scope": "cards"}, open(_cfg, "w"))
        assert not _pj.agent_on(_bare)
        with _mock.patch.dict(os.environ, {"ODOO_AGENT_SCOPE": "everywhere"}):
            assert _pj.agent_on(_bare)
        _r = _sp.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent"),
                      "where", "res.partner"], cwd=_bare, capture_output=True, text=True, env=dict(os.environ))
        assert "odoo-agent is off in this folder" in _r.stdout, _r.stdout + _r.stderr
        from odoo_agent import mcp_server as _ms  # noqa: E402
        _old = os.getcwd()
        os.chdir(_bare)
        try:
            assert _ms.handle({"id": 1, "method": "tools/list"})["result"]["tools"] == []
            _res = _ms.handle({"id": 2, "method": "tools/call", "params": {"name": "odoo_where", "arguments": {"model": "x"}}})
            assert "off in this folder" in _res["result"]["content"][0]["text"], _res
        finally:
            os.chdir(_old)
# an agent may change odoo-agent's own settings (setup, a card): many users set it up through their agent
_tool = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent")
_change = " ".join(["odoo-agent", "setup", "scope", "everywhere"])
with _tf2.TemporaryDirectory() as _d:
    _r = _sp.run([sys.executable, _tool] + _change.split()[1:], cwd=_d, capture_output=True, text=True,
                 env=dict(os.environ, ODOO_AGENT_FROM_SNAP="antigravity-cli", HOME=_d))
    assert "not an agent's" not in _r.stdout, _r.stdout
print("ok")

# a note said with every test / try call (9 times in a session) is said in full once, then not again for a while
_n = f"only read test-{os.getpid()}"
assert cmd_try._first_time(_n) and not cmd_try._first_time(_n) and cmd_try._first_time(_n + " other")
print("ok: notes once")


# with no saved choice, odoo-agent works only in folders with a card (it fired in folders with no Odoo at all)
import tempfile as _tf2  # noqa: E402
from unittest import mock as _m2  # noqa: E402
from odoo_agent import project as _pj  # noqa: E402
with _tf2.TemporaryDirectory() as _h2:
    with _m2.patch.dict(os.environ, {"HOME": _h2, "ODOO_AGENT_SCOPE": ""}):
        assert not _pj.scope_everywhere(), "no saved choice: only folders with a card"
print("ok: cards-only by default")

# the card's allow: without `copies` refuses odoo-agent try / test / screens from the shell as well
import subprocess as _sp  # noqa: E402
import tempfile as _tf  # noqa: E402
with _tf.TemporaryDirectory() as _d:
    _cards = os.path.join(_d, "cards")
    os.makedirs(_cards)
    _proj = os.path.join(_d, "proj")
    os.makedirs(_proj)
    open(os.path.join(_cards, "proj.md"), "w").write(f"path: {_proj}\nodoo: 20.0\nallow: server, upgrade\n\n")
    _env = dict(os.environ, ODOO_AGENT_CARDS=_cards)
    _r = _sp.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent"),
                  "try"], cwd=_proj, env=_env, capture_output=True, text=True, timeout=120)
    assert _r.returncode == 1 and "do not allow the agent to run try / test / screens" in _r.stdout, _r.stdout + _r.stderr
print("ok: allow: refuses try / test / screens from the shell")
