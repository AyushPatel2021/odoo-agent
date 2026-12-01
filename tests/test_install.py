"""Run: python3 tests/test_install.py
Checks install / re-install / uninstall against a fake home folder.
"""
import json
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

with tempfile.TemporaryDirectory() as fake:
    for d in (".claude", ".codex", ".local/bin"):
        os.makedirs(os.path.join(fake, d))
    settings = os.path.join(fake, ".claude", "settings.json")
    mine = {"model": "x"}
    json.dump(mine, open(settings, "w"))
    open(os.path.join(fake, ".codex", "AGENTS.md"), "w").write("# my codex rules\n")
    open(os.path.join(fake, ".codex", "config.toml"), "w").write('model = "x"\n')
    env = dict(os.environ, HOME=fake, PATH=os.path.join(fake, ".local", "bin") + os.pathsep + os.environ["PATH"])

    def run(*args):
        r = subprocess.run([os.path.join(ROOT, "install.sh"), *args], env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout

    out = run("--yes")
    assert "link" in out and "card" in out, out
    assert json.load(open(settings)) == mine, "install leaves Claude Code's settings.json alone"
    assert os.path.islink(os.path.join(fake, ".local", "bin", "odoo-agent"))
    assert "odoo-agent:start" in open(os.path.join(fake, ".codex", "AGENTS.md")).read()
    assert '[mcp_servers.odoo]' in open(os.path.join(fake, ".codex", "config.toml")).read()
    assert "mcp    Claude Code" in out, out
    assert "odoo" in json.load(open(os.path.join(fake, ".claude.json")))["mcpServers"]

    again = run("--yes")
    assert "nothing to do" in again, again                                   # idempotent
    agents = os.path.join(fake, ".codex", "AGENTS.md")
    assert "tools.mcp__odoo__odoo_show(" in open(agents).read()           # code mode: the MCP tools' real names
    text = open(agents).read()
    a, b = text.index("<!-- odoo-agent:start -->"), text.index("<!-- odoo-agent:end -->")
    open(agents, "w").write(text[:a] + "<!-- odoo-agent:start -->\nold card\n" + text[b:] + "# after\n")
    run("--yes")                                                             # an older card is replaced, not kept
    text = open(agents).read()
    assert text.count("odoo-agent:start") == 1 and "old card" not in text and "mcp__odoo__odoo_where" in text, text
    assert text.startswith("# my codex rules\n") and text.endswith("<!-- odoo-agent:end -->\n# after\n"), text
    open(agents, "w").write(text.replace("# after\n", ""))

    out = run("--uninstall")                                                 # no terminal: a plan, nothing removed
    assert "not a terminal" in out and "would do this:" in out and "unlink" in out and os.path.islink(os.path.join(fake, ".local", "bin", "odoo-agent")), out
    out = run("--uninstall", "--yes")
    assert not os.path.exists(os.path.join(fake, ".claude", "skills")), "the skills folder install made goes too"
    assert not os.path.exists(os.path.join(fake, ".agents")) and os.path.isdir(os.path.join(fake, ".claude"))
    leftover = [f for d in (".claude", ".codex") for f in os.listdir(os.path.join(fake, d)) if ".bak-odoo-agent" in f]
    # the files back to the user's own version lose their backup
    assert leftover == [], (leftover, out)
    assert json.load(open(settings)) == mine
    assert open(os.path.join(fake, ".codex", "AGENTS.md")).read() == "# my codex rules\n"
    assert open(os.path.join(fake, ".codex", "config.toml")).read() == 'model = "x"\n'
    assert "odoo" not in json.load(open(os.path.join(fake, ".claude.json"))).get("mcpServers", {})
    assert not os.listdir(os.path.join(fake, ".local", "bin"))
    # it says what it keeps (your settings and cards, the index cache) and how to remove it
    if os.path.isdir(os.path.join(fake, ".config", "odoo-agent")):
        assert "~/.config/odoo-agent" in out and "rm -rf" in out, out

# a copy made with git archive (no .git) still says which build it is: the VERSION stamp git fills in
if subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"], capture_output=True).returncode == 0:
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(f"git -C {ROOT} archive --prefix=x/ HEAD | tar -x -C {d}", shell=True, check=True)
        v = subprocess.run(["python3", os.path.join(d, "x", "bin", "odoo-agent"), "--version"], capture_output=True,
                           text=True).stdout
        assert v.startswith("odoo-agent ") and "local" not in v and "Format" not in v, v

# an agent file that held only our card goes with it (the installer made it); one with the user's own text stays
with tempfile.TemporaryDirectory() as fake:
    for d in (".codex", ".local/bin"):
        os.makedirs(os.path.join(fake, d))
    env = dict(os.environ, HOME=fake, PATH=os.path.join(fake, ".local", "bin") + os.pathsep + os.environ["PATH"])
    subprocess.run([os.path.join(ROOT, "install.sh"), "--yes"], env=env, capture_output=True, text=True)
    made = os.path.exists(os.path.join(fake, ".codex", "AGENTS.md"))
    subprocess.run([os.path.join(ROOT, "install.sh"), "--uninstall", "--yes"], env=env, capture_output=True, text=True)
    assert not made or not os.path.exists(os.path.join(fake, ".codex", "AGENTS.md")), "an empty AGENTS.md was left"

# --help prints the usage and installs nothing; no ~/.claude (no Claude Code): no ~/.claude/skills made, so a second
# run does not take Claude Code for installed
with tempfile.TemporaryDirectory() as fake:
    os.makedirs(os.path.join(fake, ".local", "bin"))
    env = dict(os.environ, HOME=fake, PATH=os.path.join(fake, ".local", "bin") + os.pathsep + os.environ["PATH"])
    r = subprocess.run([os.path.join(ROOT, "install.sh"), "--help"], env=env, capture_output=True, text=True)
    assert r.returncode == 0 and "--uninstall" in r.stdout and not os.listdir(os.path.join(fake, ".local", "bin")), r.stdout
    r = subprocess.run([os.path.join(ROOT, "install.sh"), "--yes", "--only", "commands"], env=env, capture_output=True, text=True)
    assert os.path.islink(os.path.join(fake, ".local", "bin", "odoo-agent")), r.stdout + r.stderr
    assert not os.path.exists(os.path.join(fake, ".claude")), r.stdout

import sys  # noqa: E402
sys.path.insert(0, ROOT)
from odoo_agent import install  # noqa: E402
# the repo moved (out of that folder): setup again re-points the old command links and the Antigravity MCP entry
# (they were skipped as "not ours" / kept the dead path); a server of the user's own named 'odoo' stays
with tempfile.TemporaryDirectory() as fake:
    src = os.path.join(install.project.REPO, "bin", "odoo-agent")
    dst = os.path.join(fake, "odoo-agent")
    os.symlink("/gone/odoo-agent-main 1/odoo-agent/bin/odoo-agent", dst)
    log = []
    install.link(src, dst, False, log)
    assert os.path.realpath(dst) == os.path.realpath(src), log
    mine = os.path.join(fake, "mine")
    os.symlink("/etc/hostname", mine)
    install.link(src, mine, False, log)
    assert os.readlink(mine) == "/etc/hostname" and "not ours" in log[-1], log
    cfg = os.path.join(fake, "cfg")
    os.makedirs(cfg)
    mcp = os.path.join(cfg, "mcp_config.json")
    json.dump({"mcpServers": {"odoo": {"command": "/gone/x/bin/odoo-agent", "args": ["mcp"]}}}, open(mcp, "w"))
    install.agy_tools(cfg, True, False, [])
    assert json.load(open(mcp))["mcpServers"]["odoo"] == install.AGY_MCP, open(mcp).read()
    json.dump({"mcpServers": {"odoo": {"command": "npx", "args": ["my-odoo"]}}}, open(mcp, "w"))
    install.agy_tools(cfg, True, False, [])
    assert json.load(open(mcp))["mcpServers"]["odoo"]["command"] == "npx", open(mcp).read()
print("ok")
