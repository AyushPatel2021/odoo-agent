"""Run: python3 tests/test_install_checklist.py
Checks the one-checklist installer, the Antigravity CLI item and `odoo-agent init` against a fake home; nothing outside
the temp folder is touched.
"""
import json
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import tempfile

ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


def write(root, rel, body=""):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p




def _j(p):
    return json.load(open(p)) if os.path.exists(p) else {}

with tempfile.TemporaryDirectory() as fake:
    cards = os.path.join(fake, "cards")
    os.makedirs(cards)
    os.makedirs(os.path.join(fake, ".claude"))
    os.makedirs(os.path.join(fake, ".local", "bin"))
    agy = os.path.join(fake, "snap", "antigravity-cli", "common", ".gemini", "config")
    write(agy, "mcp_config.json", json.dumps({"mcpServers": {"other": {"command": "x"}}}))
    src = os.path.join(fake, "work", "odoo20")
    write(src, "odoo-bin")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base'}")
    write(src, "enterprise_20/web_enterprise/__manifest__.py", "{'name': 'web_enterprise'}")
    repo = os.path.join(src, "project_20", "shop")
    write(repo, "shop_rules/__manifest__.py", "{'name': 'Shop rules', 'depends': ['base', 'shared_tools']}")
    write(src, "project_20/libs/shared_tools/__manifest__.py", "{'name': 'Shared', 'depends': ['base']}")
    subprocess.run(["git", "init", "-q", repo], check=True)
    env = dict(os.environ, HOME=fake, ODOO_AGENT_CARDS=cards, ODOO_AGENT_CACHE=os.path.join(fake, ".cache"),
               PATH=os.path.join(fake, ".local", "bin") + os.pathsep + os.environ["PATH"])

    def run(*args, tool="install.sh"):
        r = subprocess.run([os.path.join(ROOT, tool), *args], env=env, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=300)
        assert r.returncode in (0, 1), r.stdout + r.stderr
        return r.stdout

    out = run("--dry-run")
    assert "Odoo 20  ~/work/odoo20 (enterprise, 1 project folder)" in out, out
    assert "project cards for 1 project folder(s) without one (shop)" in out, out
    # one header per agent, in order, each item under the agent it changes
    heads = [out.index(f"\n{h}\n") for h in ("All agents", "Antigravity CLI")]
    assert heads == sorted(heads), out
    # whole words: "card" (the tool card) never picks "project cards for N folders" (it wrote a card for every folder)
    assert "  x project cards" not in run("--dry-run", "--only", "card")
    assert "  x project cards" in run("--dry-run", "--only", "cards")
    assert not os.listdir(cards) and "odoo" not in _j(os.path.join(agy, "mcp_config.json"))["mcpServers"], "a dry run writes nothing"

    out = run()                                          # no terminal, no --yes: shows the plan, changes nothing
    assert "not a terminal: run ./install.sh --yes" in out and "odoo" not in _j(os.path.join(agy, "mcp_config.json"))["mcpServers"], out
    assert not os.path.exists(os.path.join(fake, ".config", "odoo-agent", "config.json")), out

    out = run("--only", "antigravity")
    # after the install: what each choice changed, per agent (the choices not taken say so)
    tail = out[out.index("what each choice changed:"):]
    assert "Antigravity CLI\n  native tools (MCP server 'odoo') and the odoo skill: done\n      mcp    Antigravity CLI" in tail, tail
    assert "odoo-agent setup` shows or changes any choice later" in out, out
    mcp = _j(os.path.join(agy, "mcp_config.json"))["mcpServers"]
    assert mcp["odoo"] == {"command": os.path.join(ROOT, "bin", "odoo-agent"), "args": ["mcp"]} and "other" in mcp, mcp
    assert os.path.realpath(os.path.join(agy, "skills", "odoo")) == os.path.join(ROOT, "skills", "odoo")
    assert not os.path.exists(os.path.join(fake, ".claude", "settings.json")), "--only antigravity: Claude untouched"
    assert not os.listdir(cards), out

    out = run("--only", "antigravity")
    assert "= native tools (MCP server 'odoo') and the odoo skill: look-ups as tool calls (already set up)" in out, out
    assert "nothing to do: already installed" in out, out

    out = run("--yes")
    card = open(os.path.join(cards, "shop-20.md")).read()
    assert f"path: {repo}\n" in card and "odoo: 20.0 enterprise" in card, card
    assert "addons: odoo/addons,addons,enterprise_20,project_20/shop,project_20/libs" in card, card   # the dependency's folder
    assert "`shop_rules`" in card and "odoo-agent test" in card, card
    assert not os.path.exists(os.path.join(fake, ".claude", "settings.json")), "install writes no Claude Code settings"

    out = run("init", repo, "--print", tool="bin/odoo-agent")
    assert out.startswith(f"path: {repo}\n"), out
    assert f"- Run: cd {src} && " in out, out           # the license hint once overwrote src: "cd  && ./odoo-bin"
    out = run("init", repo, tool="bin/odoo-agent")
    assert "already has a card" in out, out
    out = run("init", src, tool="bin/odoo-agent")
    assert "is the Odoo checkout itself" in out and "project_20/shop" in out, out

    # ── odoo-agent setup: every installer choice, changed one at a time ──
    def setup(*args, rc=0):
        r = subprocess.run([os.path.join(ROOT, "bin", "odoo-agent"), "setup", *args], env=env, capture_output=True,
                           text=True, stdin=subprocess.DEVNULL, timeout=120)
        assert r.returncode == rc, (args, r.returncode, r.stdout + r.stderr)
        return r.stdout
    out = setup()
    assert "Odoo source per version" in out and "20   ~/work/odoo20" in out, out
    setup("tools", "off", "antigravity")
    assert "odoo" not in _j(os.path.join(agy, "mcp_config.json"))["mcpServers"]
    assert not os.path.lexists(os.path.join(agy, "skills", "odoo"))
    setup("tools", "on", "antigravity")
    assert "odoo" in _j(os.path.join(agy, "mcp_config.json"))["mcpServers"]
    assert os.path.islink(os.path.join(agy, "skills", "odoo"))
    assert "Codex is not installed here" in setup("tools", "on", "codex", rc=1)
    if __import__("shutil").which("claude"):       # the MCP server of Claude Code, through its own `claude mcp`
        assert "mcp    Claude Code: server 'odoo' removed" in setup("tools", "off", "claude")
        assert "odoo" not in json.load(open(os.path.join(fake, ".claude.json"))).get("mcpServers", {})
        assert "mcp    Claude Code: server 'odoo' -> odoo-agent mcp" in setup("tools", "on", "claude")
        assert "odoo" in json.load(open(os.path.join(fake, ".claude.json")))["mcpServers"]
    setup("tools", "on", rc=2)                       # which agent: required
    setup("color", "on", rc=2)
    other = os.path.join(fake, "other", "odoo19")
    write(other, "odoo-bin")
    write(other, "odoo/release.py", "version_info = (19, 0, 0, 'final', 0, '')\n")
    assert "is not an Odoo 20 checkout (it is Odoo 19)" in setup("odoo", "20", other, rc=1)
    setup("odoo", "19", other)
    assert json.load(open(os.path.join(fake, ".config", "odoo-agent", "config.json")))["odoo"]["19"] == other
    assert "19   ~/other/odoo19" in setup()

    out = run("--uninstall", "--yes")
    mcp = _j(os.path.join(agy, "mcp_config.json"))["mcpServers"]
    assert "odoo" not in mcp and "other" in mcp, mcp
    assert not os.path.lexists(os.path.join(agy, "skills", "odoo")), out
    # ── interactive: a real terminal (pty), answers typed line by line ──
    import pty
    import select

    def tty(args, answers, tool="install.sh", cwd=None):
        pid, fd = pty.fork()
        if pid == 0:
            if cwd:
                os.chdir(cwd)
            os.execve(os.path.join(ROOT, tool), [tool, *args], env)
        os.write(fd, "".join(a + "\n" for a in answers).encode())
        out = b""
        while True:
            r, _w, _x = select.select([fd], [], [], 120)
            if not r:
                break
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
        os.waitpid(pid, 0)
        return out.decode(errors="ignore").replace("\r", "")

    src2 = os.path.join(fake, "other", "odoo20b")          # a second Odoo 20 checkout: the installer asks which one
    write(src2, "odoo-bin")
    write(src2, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    # answers: checkout 2 for Odoo 20, then n to every item (nothing installed, the choice is saved)
    out = tty([], ["1"] + ["n"] * 12)
    assert "Odoo 20: 2 checkouts" in out and "which one for Odoo 20? [2]" in out, out   # default: the enterprise one
    cfg = json.load(open(os.path.join(fake, ".config", "odoo-agent", "config.json")))
    assert cfg["odoo"]["20"] == src2, cfg
    assert "commands on PATH" in out and "[Y/n]" in out and "nothing changed" in out, out

    # init, interactive, existing project: Enter everywhere = the card it found (card exists: --force)
    out = tty(["init", repo, "--force"], [""] * 14, tool="bin/odoo-agent")
    assert "Database: the one this project runs on" in out and "a NEW database (fresh install)" in out, out
    assert "Module identity" in out and "write tests for every new module (no: no tests/ folder at all)? [Y/n]" in out, out
    assert "card written" in out, out
    # init, new database, a new module: the plan (--print shows it; nothing is created)
    newdir = os.path.join(src, "custom_modules", "20")
    os.makedirs(newdir)
    out = run("init", newdir, "--print", "--new-db", "shop_dev", "--module", "shop_extra", "--depends", "sale", tool="bin/odoo-agent")
    assert "db: shop_dev" in out and "addons: odoo/addons,addons,enterprise_20,custom_modules/20" in out, out
    assert "would: create the module shop_extra" in out and "installs base,shop_extra" in out, out
    assert "no demo data" in out and "Git: none (local development)" in out and "custom_modules-20-20.md" not in out, out
    out = run("init", newdir, "--print", "--new-db", "shop_dev", "--demo", tool="bin/odoo-agent")
    assert "with demo data" in out, out
    # --set changes one line of the card
    out = run("init", "--set", "author=My Company", tool="bin/odoo-agent") if False else ""
    r = subprocess.run([os.path.join(ROOT, "bin", "odoo-agent"), "init", "--set", "author=My Company"], cwd=repo, env=env,
                       capture_output=True, text=True)
    assert "author: My Company" in open(os.path.join(cards, "shop-20.md")).read(), r.stdout + r.stderr
print("ok")
