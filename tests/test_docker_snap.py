"""Run: python3 tests/test_docker_snap.py
A docker project (the Odoo source is in the image): its compose file maps the host addons folders (bind mounts only,
never named volumes), its odoo.conf gives the database only when this host has one of that name (its addons_path holds
container paths). The panel's run line quotes a path with a space. Inside the Antigravity snap the MCP server asks the
host whether odoo-agent is on in its folder (the snap cannot read ~/.config). Fake HOME, folders and bridge."""
import json
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
tmp = os.path.realpath(tempfile.mkdtemp())
home = os.path.join(tmp, "home")
os.environ.update(HOME=home, PATH=os.pathsep.join(["/usr/bin", "/bin"]))
os.environ.pop("ODOO_AGENT_CARDS", None)


def write(path, body=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(body)
    return path


from odoo_agent import bridge, cmd_init, cmd_panel, detect, project  # noqa: E402

# 1 a docker folder: compose with a short, a long and a named volume; an odoo.conf with container paths
dk = os.path.join(home, "test_docker", "odoo16")
write(os.path.join(dk, "custom", "mod16", "__manifest__.py"), "{'name': 'm', 'version': '16.0.1.0.0'}")
write(os.path.join(dk, "oca", "web_x", "__manifest__.py"), "{'name': 'w'}")
os.makedirs(os.path.join(dk, "config"))
write(os.path.join(dk, "docker-compose.yml"), """services:
  web:
    image: "odoo:16.0"
    ports:
      - "8069:8069"
    volumes:
      - odoo-web-data:/var/lib/odoo
      - ./config:/etc/odoo
      - "./custom:/mnt/extra-addons:ro"   # the project
      - type: bind
        source: ./oca
        target: /mnt/oca
volumes:
  odoo-web-data:
""")
write(os.path.join(dk, "config", "odoo.conf"), "[options]\naddons_path = /mnt/extra-addons,/mnt/oca\ndb_name = shop16\n")
vols, major = detect.compose_volumes(os.path.join(dk, "docker-compose.yml"))
assert major == "16" and (os.path.join(dk, "config"), "/etc/odoo") in vols and len(vols) == 3, vols   # no named volume
mounts = {os.path.join(dk, "custom"): "16", os.path.join(dk, "oca"): "16"}   # config holds no module, no addons mount
assert detect.docker_addons(dk) == mounts and detect.docker_addons(os.path.join(dk, "custom")) == mounts
assert all(detect.compose_folders().get(k) == v for k, v in mounts.items()), detect.compose_folders()
# the database only when this host has it
detect.db_names = lambda: ()
assert detect.docker_db(dk) == ""
detect.db_names = lambda: ("shop16",)
assert detect.docker_db(dk) == "shop16"

# 2 the panel: listed, version from the image, a card form from the folder itself (no Odoo 16 checkout here)
paths = {p["path"]: p["v"] for p in cmd_panel.projects({})}
assert paths.get(os.path.join(dk, "custom")) == "16", paths
assert cmd_panel.add_folder(dk)["v"] == "16"
d = cmd_panel.defaults(dk, "16")["head"]
assert d == {"odoo": "16.0", "addons": ",".join(mounts), "db": "shop16"}, d

# 3 init when a checkout of that version exists on the host: the mounts on the addons path, the conf's database
src = os.path.join(home, "src", "odoo16")
write(os.path.join(src, "odoo-bin"))
write(os.path.join(src, "odoo", "release.py"), "version_info = (16, 0, 0, 'final', 0, '')\n")
detect.checkouts.cache_clear()
cfg = detect.config()
cfg["odoo"] = {"16": src}
detect.save_config(cfg)
head = project.parse_card_text(cmd_init.card_for(dk, "16")[1])[0]
assert head["db"] == "shop16" and all(m in head["addons"].split(",") for m in mounts), head
assert "/mnt" not in head["addons"], head

# 4 the panel's run line is a shell command even with a space in a path
node = shutil.which("node")
if node:
    page = open(os.path.join(ROOT, "odoo_agent", "panel", "index.html"), encoding="utf-8").read()
    fns = "\n".join(re.search(rf"^function {n}\(.*$", page, re.M).group(0) for n in ("shq", "runLine"))
    js = fns + """
const tilde = s => s; const out = runLine({head: {addons: "addons,/x/my mods", db: "d b", port: 8070}}, "/w/odoo 19");
console.log(out);"""
    out = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30).stdout.strip()
    assert out == "cd '/w/odoo 19' && ./odoo-bin '--addons=addons,/x/my mods' -d 'd b' -p 8070", out
    assert subprocess.run(["sh", "-n", "-c", out]).returncode == 0
    js = fns + 'const tilde = s => s; console.log(shq("~/my odoo"), shq("plain/path"), shq("it\'s"));'
    assert subprocess.run([node, "-e", js], capture_output=True, text=True).stdout.split("\n")[0] == \
        "~/'my odoo' plain/path 'it'\"'\"'s'"

# 5 the snap: its MCP server lists the tools only where the HOST says odoo-agent is on
cfg["scope"] = "cards"
detect.save_config(cfg)
cards = project.cards_dir()                                    # ~/.config/odoo-agent/projects of the fake HOME
on, off, plain = (os.path.join(home, "work", n) for n in ("on", "off", "plain"))
for p in (on, off, plain):
    os.makedirs(p)
write(os.path.join(cards, "on.md"), f"path: {on}\n\n# on\n")
write(os.path.join(cards, "off.md"), f"path: {off}\nagent: off\n\n# off\n")
common = os.path.join(home, "snap", "antigravity-cli", "common")
os.makedirs(common)
base = {k: v for k, v in os.environ.items() if not k.startswith(("SNAP", "ODOO_AGENT_SCOPE"))}
host = subprocess.Popen([sys.executable, os.path.join(ROOT, "bin", "odoo-agent"), "bridge"], env=base,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
try:
    for _ in range(100):
        if os.path.exists(os.path.join(common, bridge.NAME)):
            break
        time.sleep(0.1)
    snap = dict(base, SNAP="/snap/antigravity-cli/1", SNAP_NAME="antigravity-cli", SNAP_USER_COMMON=common, HOME=common)

    def tools(cwd, env):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "odoo-agent"), "mcp"], cwd=cwd, env=env, timeout=60,
                           input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n",
                           capture_output=True, text=True)
        return len(json.loads(r.stdout.splitlines()[0])["result"]["tools"])
    assert tools(on, snap) > 0, "a folder with a card: the tools"
    assert tools(off, snap) == 0, "agent: off in its card (the snap cannot read the card)"
    assert tools(plain, snap) == 0, "scope cards and no card here (the snap cannot read the scope)"
    os.killpg(host.pid, 15)
    host.wait(10)
    os.remove(os.path.join(common, bridge.NAME))
    assert tools(off, snap) > 0, "the bridge down: the snap's own answer, as before (the tool calls say the bridge is down)"
finally:
    if host.poll() is None:
        os.killpg(host.pid, 9)
shutil.rmtree(tmp, ignore_errors=True)
print("ok: docker folders, the quoted run line, the snap asks the host")
