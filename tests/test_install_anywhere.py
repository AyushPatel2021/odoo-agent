"""Run: python3 tests/test_install_anywhere.py
A new user's machine where nothing sits where we would put it: HOME with a space, the repo a zip download in a
folder with a space (no git, execute bits lost), a checkout 4 folders deep that only the shell history knows, a run
from an odoo.conf, a project folder outside every checkout, a docker project with no checkout of its version, a plain
Antigravity install. Install, init and the panel must find, list and add all of it (fake HOME in a temp folder)."""
import json
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import shutil
import stat
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
tmp = tempfile.mkdtemp()
home = os.path.join(tmp, "my home")
os.environ.update(HOME=home, ODOO_AGENT_CARDS=os.path.join(home, "cards"),
                  PATH=os.pathsep.join([os.path.join(home, ".local", "bin"), "/usr/bin", "/bin"]))   # no real agent CLI
os.makedirs(os.environ["ODOO_AGENT_CARDS"])


def write(path, body=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(body)
    return path


def checkout(path, major):
    write(os.path.join(path, "odoo-bin"))
    write(os.path.join(path, "odoo", "release.py"), f"version_info = ({major}, 0, 0, 'final', 0, '')\n")
    write(os.path.join(path, "addons", "sale", "__manifest__.py"), "{'name': 'Sale'}")
    return path


def module(folder, name, major):
    write(os.path.join(folder, name, "__manifest__.py"), f"{{'name': '{name}', 'version': '{major}.0.1.0.0'}}")
    return folder


deep = checkout(os.path.join(home, "deep a", "b", "c", "odoo_19"), 19)        # 4 folders down: the scan stops at 3
portal = module(os.path.join(home, "workspace", "odoo19_repo", "shop-portal"), "portal_x", 19)
other = module(os.path.join(home, "elsewhere", "other19"), "other_x", 19)
docker = module(os.path.join(home, "test_docker", "odoo16", "odoo16", "custom"), "mod16", 16)
nested = module(os.path.join(home, "test_docker", "odoo19", "custom"), "oal_conf", 19)          # modules one level down
write(os.path.join(home, "deep a", "b", "c", "odoo19_enterprise", "web_enterprise", "__manifest__.py"), "{}")  # sibling
write(os.path.join(home, "odoo19.conf"), f"[options]\naddons_path = {deep}/addons,{other}\ndb_name = other_db\nhttp_port = 8071\n")
write(os.path.join(home, ".bash_history"),
      f'cd "{deep}" && ./odoo-bin --addons=addons,../../../../workspace/odoo19_repo/shop-portal -d portal19 -p 8070\n'
      f'"{deep}/odoo-bin" -c ~/odoo19.conf\n'
      f'source ~/venvs/o19/bin/activate && cd "{deep}" && ./odoo-bin -d scratch19\n')

from odoo_agent import cmd_init, cmd_panel, detect, install, project  # noqa: E402

# 1 the history: the checkout a run started in, relative addons read from it, a run from a conf file
runs = detect.history_runs()
assert [r["src"] for r in runs] == [deep, deep, deep], runs
assert runs[2]["python"] == os.path.join(home, "venvs", "o19", "bin", "python"), runs[2]   # the venv it ran with
assert runs[1]["addons"] == [f"{deep}/addons", other] and runs[1]["db"] == "other_db" and runs[1]["port"] == "8071", runs[1]
assert deep in detect.checkouts(), detect.checkouts()
found = detect.run_folders()
assert found == {portal: "19", other: "19"}, found                           # the checkout's own addons left out
assert detect.guess_major(docker) == "16"
assert [r["db"] for r in detect.runs_for(deep, portal)] == ["portal19"]

# 2 install: the folders found by the runs get a card offer too
assert portal in install.cardless() and other in install.cardless(), install.cardless()

# 3 init for a folder outside every checkout: its checkout and the database of its runs
fname, text, notes = cmd_init.card_for(portal)
head = project.parse_card_text(text)[0]
assert fname == "shop-portal-19.md" and head["source"] == deep and head["db"] == "portal19" and head["port"] == "8070", text
assert f'- Run: cd "{deep}" && ./odoo-bin' in text, text                     # the run's own cd, not a second one
assert detect.enterprise_dir(deep) == os.path.join("..", "odoo19_enterprise")
subprocess.run(["git", "init", "-q", portal], check=True)
os.makedirs(os.path.join(portal, "portal_x", "models"))
for start in (os.path.join(portal, "portal_x"), os.path.join(portal, "portal_x", "models")):   # a module folder, deeper
    assert project.parse_card_text(cmd_init.card_for(start)[1])[0]["path"] == portal, start
text = cmd_init.card_for(os.path.dirname(nested))[1]
head = project.parse_card_text(text)[0]
assert nested in head["addons"].split(",") and "`oal_conf`" in text, text
assert "../odoo19_enterprise" in head["addons"].split(",") and head["odoo"] == "19.0 enterprise", text   # no run: the sibling

# 4 the panel lists every one of them, wherever it is
paths = {p["path"]: p["v"] for p in cmd_panel.projects()}
assert paths.get(portal) == "19" and paths.get(other) == "19", paths
r = cmd_panel.add_folder(docker)                                             # docker: Odoo 16, no 16 checkout here
assert r == {"path": docker, "v": "16", "modules": 1}, r
try:
    cmd_panel.add_folder(deep)
    raise AssertionError("a checkout is not a project folder")
except ValueError as e:
    assert "checkout" in str(e)
st = cmd_panel.state(fresh=True)
assert {p["path"]: p["v"] for p in st["projects"]}.get(docker) == "16"
assert st["versions"]["16"]["chosen"] == "" and list(st["versions"]) == ["16", "19"], st["versions"]
assert st["versions"]["19"]["ent"] == os.path.join(home, "deep a", "b", "c", "odoo19_enterprise"), st["versions"]["19"]
# a card that names no version: listed under "?", the page still loads
loose = os.path.join(home, "loose")
os.makedirs(loose)
write(os.path.join(os.environ["ODOO_AGENT_CARDS"], "loose.md"), f"path: {loose}\n\n# Loose\n")
assert {p["path"]: p["v"] for p in cmd_panel.state()["projects"]}[loose] == "?"
# a card made from the panel for the outside folder names its checkout
d = cmd_panel.defaults(portal, "19")
assert d["head"]["source"] == deep, d
cmd_panel.save_card(portal, "19", {k: d["head"][k] for k in ("odoo", "addons", "db", "port")})
assert project.find_source(os.path.join(portal, "portal_x")) == deep
assert portal not in install.cardless()

# 5 a checkout 5 folders deep that no run names: added by path, its version read from release.py
far = checkout(os.path.join(home, "a", "b", "c", "d", "odoo_17"), 17)
assert far not in detect.checkouts()
out = cmd_panel.add_checkout(far)
assert out["rc"] == 0 and cmd_panel.versions()["17"]["chosen"] == far, out
try:
    cmd_panel.add_checkout(portal)
    raise AssertionError("not a checkout")
except ValueError as e:
    assert "not an Odoo checkout" in str(e)

# 6 the zip download: a folder with a space, no git, the execute bits lost; plain Antigravity (config in ~/.gemini)
repo = os.path.join(tmp, "odoo-agent-main 1", "odoo-agent")
shutil.copytree(ROOT, repo, ignore=lambda d, names: [n for n in names if n in (".git", "research", "tests", "__pycache__")
                                                     or (os.path.basename(d) == "projects" and n != "_template.md")])
for t in install.TOOLS:
    os.chmod(os.path.join(repo, "bin", t), 0o644)
write(os.path.join(home, ".local", "bin", "agy"), "#!/bin/sh\nexit 0\n")
os.chmod(os.path.join(home, ".local", "bin", "agy"), 0o755)
os.makedirs(os.path.join(home, ".claude"))
env = dict(os.environ, ODOO_AGENT_CARDS="")
env.pop("ODOO_AGENT_CARDS")                                      # the default: ~/.config/odoo-agent/projects of the fake HOME
r = subprocess.run(["bash", os.path.join(repo, "install.sh"), "--yes"], env=env, capture_output=True, text=True, timeout=300)
assert r.returncode == 0, r.stdout + r.stderr
assert all(os.stat(os.path.join(repo, "bin", t)).st_mode & stat.S_IXUSR for t in install.TOOLS)
assert "hidden folder" not in r.stdout, r.stdout                             # only the snap cannot read hidden folders
mcp = json.load(open(os.path.join(home, ".gemini", "config", "mcp_config.json")))["mcpServers"]["odoo"]
assert mcp["command"] == os.path.join(repo, "bin", "odoo-agent") and os.path.isfile(mcp["command"]), mcp
# the linked command runs from the spaced folder and knows the outside project's checkout
r = subprocess.run([os.path.join(home, ".local", "bin", "odoo-agent"), "init", "--print"], cwd=portal, env=env,
                   capture_output=True, text=True, timeout=120)
assert r.returncode == 0 and f"path: {portal}" in r.stdout and f"source: {deep}" in r.stdout, r.stdout + r.stderr

shutil.rmtree(tmp, ignore_errors=True)
print("ok: install, init and the panel find and add folders anywhere")
