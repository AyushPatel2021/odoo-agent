"""Run: python3 tests/test_panel.py  (odoo-agent panel: the card it writes, the per-folder agent switch,
the refused actions, the community-only depends check, and the server's token; temp folders, nothing persists)."""
import json
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
import threading
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
tmp = tempfile.mkdtemp()
os.environ["ODOO_AGENT_CARDS"] = os.path.join(tmp, "cards")
os.makedirs(os.environ["ODOO_AGENT_CARDS"])
from odoo_agent import cmd_panel, permissions, project  # noqa: E402
from odoo_agent.verify_generic import check_generic  # noqa: E402


def write(rel, body):
    p = os.path.join(tmp, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


# a fake Odoo 18 checkout with an enterprise folder and a project folder
src = os.path.join(tmp, "odoo18")
write("odoo18/odoo-bin", "")
write("odoo18/odoo/release.py", "version_info = (18, 0, 0, 'final', 0, '')\n")
write("odoo18/enterprise_18/helpdesk/__manifest__.py", "{'name': 'Helpdesk'}")
write("odoo18/enterprise_18/web_enterprise/__manifest__.py", "{'name': 'Web Enterprise'}")
write("odoo18/addons/sale/__manifest__.py", "{'name': 'Sale'}")
proj = os.path.join(src, "acme")
write("odoo18/acme/acme_sale/__manifest__.py", "{'name': 'x', 'depends': ['sale']}")
os.makedirs(os.path.join(proj, ".git", "info"))

# 1 a new card: header in init's order, body with the test and rules lines
r = cmd_panel.save_card(proj, "18", {"odoo": "18.0 enterprise", "addons": "addons,enterprise_18,acme", "db": "acme_18",
                                     "license": "OPL-1", "depends": "community", "tests": "no", "test_db": "copy",
                                     "rules_text": "ticket number in every comment"})
assert r["file"] == "acme-18.md", r
head, body = project.parse_card_text(r["text"])
assert head["path"] == proj and head["db"] == "acme_18" and head["depends"] == "community", head
assert list(head)[:3] == ["path", "odoo", "addons"], list(head)
assert "- Test: no test files" in body and "- Rules: ticket number in every comment" in body, body
# 2 an update keeps the body, unknown keys and their place; an empty value removes the key
old = open(os.path.join(os.environ["ODOO_AGENT_CARDS"], "acme-18.md")).read().replace("license: OPL-1", "license: OPL-1\nui_login: demo")
open(os.path.join(os.environ["ODOO_AGENT_CARDS"], "acme-18.md"), "w").write(old)
r = cmd_panel.save_card(proj, "18", {"tests": "required", "test_kinds": "python,tour", "depends": "", "agent": "off"})
head, body = project.parse_card_text(r["text"])
assert head["ui_login"] == "demo" and "depends" not in head and head["agent"] == "off", head
assert "- Test: odoo-agent test <module folder> (kinds: python,tour)" in body and "ticket number" in body, body
assert os.path.exists(os.path.join(os.environ["ODOO_AGENT_CARDS"], "acme-18.md.bak"))

# 3 agent: off turns odoo-agent off in that folder
assert not project.agent_on(os.path.join(proj, "acme_sale"))
cmd_panel.save_card(proj, "18", {"agent": ""})
assert project.agent_on(proj)
assert project.agent_on(os.path.join(tmp, "elsewhere"))                  # no card: on

# 4 the allow list: git refused, odoo-bin upgrade on the card db refused, a copy run allowed
cmd_panel.save_card(proj, "18", {"allow": "server,copies"})
ev = lambda cmd: {"tool_name": "Bash", "tool_input": {"command": cmd}}  # noqa: E731
assert "commit or push" in permissions.refused_action(ev("git commit -m x"), proj)
# -u on the card db without `upgrade`: not refused (the panel shows that switch off as "ask first")
upg = dict(ev("./odoo-bin -d acme_18 -u acme_sale --stop-after-init"), session_id=f"pn{os.getpid()}")
assert permissions.refused_action(upg, proj) is None
# another program's -d is no database: `ls -d crm/crm_*; odoo-bin -d <card db> -u ...` was refused as
# "create the new database crm/crm_*"
lsd = ev("ls -d project_20/crm/crm_* ; ./odoo-bin -d acme_18 -u acme_sale --stop-after-init")
assert permissions.refused_action(lsd, proj) is None
assert "new database other_db" in permissions.refused_action(ev("ls -d x/* ; ./odoo-bin -d other_db -i base"), proj)
# the page: a card with no allow: key shows the default (project.DEFAULT_ALLOW); server and upgrade switched
# off are labelled "ask first"
page = open(os.path.join(os.path.dirname(cmd_panel.__file__), "panel", "index.html"), encoding="utf-8").read()
assert ": " + json.dumps(list(project.DEFAULT_ALLOW)) + "," in page and 'const ASK_FIRST = ["server", "upgrade"];' in page
assert '"ask first"' in page and "off: the agent asks you first" in page
assert permissions.refused_action(ev("odoo-agent try acme_sale"), proj) is None
assert permissions.refused_action(ev("ls"), proj) is None
assert permissions.refused_action(ev("git commit -m x"), os.path.join(tmp, "elsewhere"))   # no allow key: git off by default
settings = json.load(open(os.path.join(proj, ".claude", "settings.local.json")))
cmd_panel.save_card(proj, "18", {"allow": "server"})
assert os.path.exists(os.path.join(proj, ".claude", "settings.local.json.bak-odoo-agent"))
assert "Bash(odoo-agent try *)" in settings["permissions"]["allow"], settings
assert ".claude/settings.local.json" in open(os.path.join(proj, ".git", "info", "exclude")).read()

# 5 depends: community refuses an enterprise module in a manifest
cmd_panel.save_card(proj, "18", {"depends": "community"})
man = write("odoo18/acme/acme_desk/__manifest__.py", "{'name': 'x',\n 'depends': ['sale', 'helpdesk']}")
lines = open(man).read().splitlines()
got = check_generic(None, man, lines, set(range(1, len(lines) + 1)), os.path.dirname(man), {})
assert [f[2] for f in got] == ["enterprise-depends"] and got[0][0] == 2, got
cmd_panel.save_card(proj, "18", {"depends": "enterprise"})
assert not check_generic(None, man, lines, set(range(1, len(lines) + 1)), os.path.dirname(man), {})

# 7 the folder picker lists sub-folders with their module counts
f = cmd_panel.folders(src)
assert {i["name"]: i["modules"] for i in f["items"]}["enterprise_18"] == 2, f

# 8 the server: the page and the API need the token
srv = cmd_panel.ThreadingHTTPServer(("127.0.0.1", 0), cmd_panel.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"
for url in ("/", f"/api/folders?path={src}"):
    try:
        urllib.request.urlopen(base + url, timeout=5)
        raise AssertionError(f"{url} served without the token")
    except urllib.error.HTTPError as e:
        assert e.code == 403, e.code
page = urllib.request.urlopen(f"{base}/?t={cmd_panel.TOKEN}", timeout=5).read().decode()
assert "__PANEL_TOKEN__" not in page and cmd_panel.TOKEN in page
got = json.load(urllib.request.urlopen(urllib.request.Request(f"{base}/api/folders?path={src}",
                                                              headers={"X-Panel-Token": cmd_panel.TOKEN}), timeout=5))
assert any(i["name"] == "acme" for i in got["items"]), got
srv.shutdown()

# 9b a new folder inside a client folder of the checkout is listed at once, even with no module yet
os.makedirs(os.path.join(src, "project_18"))
cmd_panel.versions = lambda: {"18": {"chosen": src, "ent": "", "candidates": [[src, "community", 1]]}}
made = cmd_panel.new_folder("18", "shop", True, os.path.join(src, "project_18"))
assert made["path"] == os.path.join(src, "project_18", "shop") and os.path.isdir(os.path.join(made["path"], ".git")), made
assert any(q["path"] == made["path"] and not q["card"] for q in cmd_panel.projects(cmd_panel.versions())), "not listed"
try:
    cmd_panel.new_folder("18", "shop", False, os.path.join(src, "project_18"))
    raise AssertionError("a second folder with the same name")
except ValueError:
    pass

# 10 setup in a temporary HOME: first run, the wizard's dry run and apply, then install and uninstall say what they did
from odoo_agent import detect, install  # noqa: E402
fake = os.path.join(tmp, "home")
os.makedirs(os.path.join(fake, ".codex"))
for k in [k for k in os.environ if k.startswith("CLAUDE")]:
    del os.environ[k]
os.environ["HOME"] = fake
# no claude on PATH: its MCP commands would reach past the temporary HOME
os.environ["PATH"] = os.pathsep.join(d for d in os.environ["PATH"].split(os.pathsep)
                                     if not os.path.exists(os.path.join(d, "claude")))
detect.checkouts.cache_clear()
st = cmd_panel.state()
assert st["firstRun"] and not st["onPath"], (st["firstRun"], st["onPath"])
keys = {i["key"]: i for i in st["setup"]}
# the panel's wiring: commands, the tools and the tool card
want = [k for k in keys if k.startswith("All agents|./install.sh") or k.startswith("Codex|")]
assert len(want) == 3, list(keys)
plan = cmd_panel.apply_setup({"odoo": {"18": src}, "items": want, "dry": True})
assert plan["config"] == [f"+ odoo 18: {src}"] and any("link" in ln for ln in plan["lines"]), plan
assert not os.path.exists(os.path.join(fake, ".local")) and not detect.config(), "the dry run wrote"
done = cmd_panel.apply_setup({"odoo": {"18": src}, "items": want})
assert done["changed"] and detect.config()["odoo"] == {"18": src}, done
assert os.path.islink(os.path.join(fake, ".local", "bin", "odoo-agent"))
assert "odoo-agent:start" in open(os.path.join(fake, ".codex", "config.toml")).read()
assert not cmd_panel.state()["firstRun"]
# a version with no source here (a project whose version is unknown, "?"): nothing to set, the Apply goes through
assert cmd_panel.apply_setup({"odoo": {"18": src, "?": ""}})["config"] == [] and detect.config()["odoo"] == {"18": src}
try:
    cmd_panel.apply_setup({"odoo": {"18": os.path.join(tmp, "elsewhere")}})
    raise AssertionError("a folder without odoo-bin taken as a checkout")
except ValueError:
    pass
rm = cmd_panel.POST["uninstall"]({})
assert rm["changed"] and "unlink" in rm["out"] and "Codex" in rm["out"], rm
rm = cmd_panel.POST["uninstall"]({})
assert not rm["changed"] and "nothing of odoo-agent was installed" in rm["out"], rm
again = cmd_panel.POST["reinstall"]({})
assert again["changed"] and "what each choice changed" in again["out"], again
assert cmd_panel.POST["uninstall"]({})["out"].strip()

# Run in the panel: try / test / screens need a card naming an existing database (else the command only said "odoo-agent
# is off in this folder"), told before anything starts; check reads files and runs without one
from unittest import mock  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    os.makedirs(os.path.join(d, "m"))
    open(os.path.join(d, "m", "__manifest__.py"), "w").write("{}")
    for card, want in ((None, "no project card"), (({"db": "?"}, "c.md", ""), "names no database"),
                       (({"db": "gone_db"}, "c.md", ""), "does not exist here")):
        with mock.patch.object(project, "find_card", return_value=card), \
                mock.patch.object(cmd_panel.detect, "db_names", return_value=["other"]):
            try:
                cmd_panel.run_check(d, "m", "try")
                raise AssertionError("ran without a usable database")
            except ValueError as e:
                assert want in str(e), e
    with mock.patch.object(cmd_panel, "job", return_value={"job": "j"}) as jb:
        assert cmd_panel.run_check(d, "m", "check") == {"job": "j"} and jb.called

# the card's Python: a picked venv folder (or its bin) is its interpreter; one without Odoo's packages is refused
from odoo_agent import detect  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    os.makedirs(os.path.join(d, "venv", "bin"))
    py = os.path.join(d, "venv", "bin", "python3")
    open(py, "w").write("#!/bin/sh\n")
    os.chmod(py, 0o755)
    assert detect.resolve_python(os.path.join(d, "venv")) == py == detect.resolve_python(os.path.join(d, "venv", "bin"))
    assert detect.resolve_python(d) == "" and detect.resolve_python(py) == py
    with mock.patch.object(detect, "_has_deps", return_value=False):
        try:
            cmd_panel.GET["python"]({"path": os.path.join(d, "venv")})
            raise AssertionError("a Python without Odoo's packages was taken")
        except ValueError as e:
            assert "lacks Odoo's packages" in str(e), e
    with mock.patch.object(detect, "_has_deps", return_value=True):
        assert cmd_panel.GET["python"]({"path": os.path.join(d, "venv")})["path"] == py

# house rules decide the project-only checks: the words of a rule turn on its check, no rule = none
assert cmd_panel.rules_from_text("every change needs a ticket number in a comment; new fields go at the top of the class") \
    == ["ticket", "placement"]
assert cmd_panel.rules_from_text("append new menu items at the end of the list, no em dashes") == ["mid-list", "dash"]
assert cmd_panel.rules_from_text("use black formatting") == [] == cmd_panel.rules_from_text("")

# the panel answers on worker threads: "Clean stale files" raised "signal only works in main thread" there
_res = {}
with mock.patch("odoo_agent.disk_cache.tidy", return_value=[]), mock.patch("odoo_agent.disk_cache.clean", return_value=(5e6, 4e6)):
    _th = threading.Thread(target=lambda: _res.update(out=cmd_panel.POST["cache"]({})["out"]))
    _th.start()
    _th.join(60)
assert "removed 0 item(s)" in _res.get("out", "") and "5 MB -> 4 MB" in _res["out"], _res

# a new folder outside every checkout is listed again after a restart (config.json folders), like an added one
with tempfile.TemporaryDirectory() as d, mock.patch.object(cmd_panel.detect, "config", return_value={}), \
        mock.patch.object(cmd_panel.detect, "save_config") as sc, mock.patch.object(cmd_panel.project, "find_source", return_value=None):
    r = cmd_panel.new_folder("20", "p1", False, d)
    assert sc.call_args[0][0]["folders"] == {os.path.join(d, "p1"): "20"}, sc.call_args

# the Codex tool card switch writes and takes out the marked block, and counts an older block as on
from odoo_agent import install  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    f = os.path.join(d, "AGENTS.md")
    open(f, "w").write("# mine\nkeep this\n")
    with mock.patch.object(install, "agent_files", return_value=[f]):
        assert cmd_panel.agent_set("codex", "card", True)["rc"] == 0 and install.MARK_START in open(f).read()
        assert cmd_panel._card_present()
        assert cmd_panel.agent_set("codex", "card", False)["rc"] == 0 and open(f).read() == "# mine\nkeep this\n"
        assert not cmd_panel._card_present()
        open(f, "w").write("x\n" + install.MARK_START + "\nold text\n" + install.MARK_END + "\n")
        assert cmd_panel._card_present()                                   # an older card is still on

# `odoo-agent setup enterprise <major> <path|none|auto>`: the panel's enterprise choice as a command
_cfg = {"odoo": {"19": "/x"}}
with mock.patch.object(cmd_panel.detect, "config", return_value=_cfg), mock.patch.object(cmd_panel.detect, "save_config") as _sc, \
        mock.patch("sys.stdout", new_callable=__import__("io").StringIO):
    assert install.setup(["enterprise", "19", "none"]) == 0 and _sc.call_args[0][0]["enterprise"] == {"19": ""}
    assert install.setup(["enterprise", "19", "auto"]) == 0 and "enterprise" not in _sc.call_args[0][0]
    with tempfile.TemporaryDirectory() as d:
        assert install.setup(["enterprise", "19", d]) == 1                          # no module in it: refused
    assert install.setup(["enterprise", "x"]) == 2

# a job keeps a whole module's check (its ERRORs come first: the last 20k characters lost them, "No error")
import time  # noqa: E402
_jid = cmd_panel.job("long", [sys.executable, "-c", "print('FIRST ERROR'); [print('w' * 99) for _ in range(500)]"])["job"]
for _ in range(100):
    if cmd_panel.JOBS[_jid]["done"]:
        break
    time.sleep(0.1)
assert cmd_panel.JOBS[_jid]["out"].startswith("FIRST ERROR"), cmd_panel.JOBS[_jid]["out"][:80]
print("ok")

# a symlinked odoo-bin beside the checkout (~/workspace/20/odoo-bin -> 20/odoo/odoo-bin): the source is where it points;
# the link's folder has no odoo/release.py, and every project beside it read as Odoo '?' (the setup then failed)
with tempfile.TemporaryDirectory() as _w:
    _co = os.path.join(_w, "20", "odoo")
    os.makedirs(os.path.join(_co, "odoo"))
    open(os.path.join(_co, "odoo-bin"), "w").write("")
    open(os.path.join(_co, "odoo", "release.py"), "w").write("version_info = (20, 0, 0, 'final', 0, '')\n")
    os.symlink(os.path.join(_co, "odoo-bin"), os.path.join(_w, "20", "odoo-bin"))
    os.makedirs(os.path.join(_w, "20", "queue", "m"))
    assert project.find_source(os.path.join(_w, "20", "queue", "m")) == os.path.realpath(_co)
    assert project.odoo_version(project.find_source(os.path.join(_w, "20", "queue"))) == "20.0"
print("ok: a symlinked odoo-bin names the checkout it points to")
