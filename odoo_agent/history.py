"""A private change history for project folders that have no git, so "what changed" works there too.

The project card says `history: private` (asked by init and the panel when a folder has no git). odoo-agent then
keeps its own git repository for the folder in ~/.cache/odoo-agent/history/: nothing is written inside the folder,
the user's own work is never committed anywhere. A snapshot is taken when an agent session starts (and with
`odoo-agent history snapshot`), so "changed" means changed since then, exactly as uncommitted work in a git repo.
`history: none` turns it off: the tool then checks whole files and says so.

Every git call of the tool goes through git_cmd(path): a folder in a real repository keeps plain `git -C path`.
"""
import hashlib
import os
import subprocess

from . import project
from .disk_cache import BASE as _CACHE

BASE = os.path.join(_CACHE, "history")
# code changes only: environments, dumps, filestores and archives would copy gigabytes into ~/.cache
IGNORE = ("__pycache__/", "*.pyc", "*.pyo", "node_modules/", ".git", "*.log", ".DS_Store", "venv/", ".venv/", "env/",
          "*.sql", "*.dump", "*.gz", "*.zip", "*.tar", "*.7z", "filestore/", "*.sqlite", "*.db", ".cache/")


def real_repo(path):
    """True when path is inside a git repository of its own."""
    d = os.path.abspath(path if os.path.isdir(path) else os.path.dirname(path))
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return True
        up = os.path.dirname(d)
        if up == d:
            return False
        d = up


def project_root(path):
    """The card folder of path when its card asks for a private history and the folder has no git, else None."""
    if real_repo(path):
        return None
    card = project.find_card(os.path.abspath(path if os.path.isdir(path) else os.path.dirname(path)))
    if not card or card[0].get("history", "").strip().lower() != "private":
        return None
    root = card[0].get("path", "")
    home = os.path.realpath(os.path.expanduser("~"))
    if not root or not os.path.isdir(root) or os.path.realpath(root) in (home, "/"):
        return None                                  # never a history of the whole home folder
    return root


def git_dir(root):
    return os.path.join(BASE, hashlib.sha1(os.path.abspath(root).encode()).hexdigest()[:16] + ".git")


def git_cmd(path):
    """The git command to run for path: the private history of its project, or plain git -C path."""
    root = project_root(path)
    if not root:
        return ["git", "-C", path]
    ensure(root)
    return ["git", f"--git-dir={git_dir(root)}", f"--work-tree={root}", "-C", path]


# the private history is the tool's own: the user's global git settings (commit signing that asks for a passphrase,
# hooks, aliases, templates) must not run on its snapshots
ISOLATED = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")


def _git(root, *args):
    return subprocess.run(["git", f"--git-dir={git_dir(root)}", f"--work-tree={root}", "-C", root, *args], env=ISOLATED,
                          capture_output=True, text=True, stdin=subprocess.DEVNULL)


def ensure(root):
    """Create the private history of root with a first snapshot of what is there now."""
    gd = git_dir(root)
    if os.path.isdir(gd):
        return False
    os.makedirs(BASE, exist_ok=True)
    subprocess.run(["git", "init", "-q", "--bare", gd], check=True, capture_output=True, env=ISOLATED)
    subprocess.run(["git", f"--git-dir={gd}", "config", "core.bare", "false"], check=True, capture_output=True, env=ISOLATED)
    os.makedirs(os.path.join(gd, "info"), exist_ok=True)
    open(os.path.join(gd, "info", "exclude"), "w").write("\n".join(IGNORE) + "\n")
    open(os.path.join(gd, "description"), "w").write(f"odoo-agent private history of {root}\n")
    snapshot(root)
    return True


def snapshot(root):
    """Record the folder as it is now; -> True when something changed since the last snapshot."""
    _git(root, "add", "-A")
    if _git(root, "diff", "--cached", "--quiet").returncode == 0 and _git(root, "rev-parse", "-q", "--verify", "HEAD").returncode == 0:
        return False
    r = _git(root, "-c", "user.name=odoo-agent", "-c", "user.email=odoo-agent@localhost", "commit", "-q",
             "--no-verify", "-m", "snapshot")
    return r.returncode == 0


def snapshot_for(cwd):
    """At the start of a session: snapshot the private history of the project around cwd (no-op elsewhere)."""
    root = project_root(cwd)
    if root:
        if not ensure(root):
            snapshot(root)
    return root


def since_label(path, rev):
    """How to name `rev` to the user: in a private history HEAD is the last snapshot, not a commit of theirs."""
    root = project_root(path) if rev == "HEAD" else None
    if not root or not os.path.isdir(git_dir(root)):
        return rev
    last = _git(root, "log", "-1", "--format=%cr").stdout.strip()
    return f"the last snapshot ({last})" if last else "the last snapshot"


def run(argv):
    import sys
    cwd = os.getcwd()
    root = project_root(cwd)
    sub = argv[0] if argv else "status"
    if not root:
        card = project.find_card(cwd)
        why = ("this folder is in a git repository: git already keeps its history" if real_repo(cwd) else
               "the project card has no `history: private` (odoo-agent init or the panel sets it)" if card else
               "no project card here (odoo-agent init)")
        print(f"odoo-agent history: off: {why}")
        return 0
    if sub == "snapshot":
        changed = snapshot(root) if not ensure(root) else True
        print("odoo-agent history: snapshot taken" if changed else "odoo-agent history: nothing changed since the last one")
        return 0
    ensure(root)
    st = _git(root, "status", "--short").stdout.strip().splitlines()
    last = _git(root, "log", "-1", "--format=%cr").stdout.strip()
    print(f"odoo-agent history: private, for {root} (last snapshot {last or 'now'}); "
          f"{len(st)} file(s) changed since" + ("".join(f"\n  {ln}" for ln in st[:30])))
    if sub not in ("status", "snapshot"):
        print("usage: odoo-agent history [status | snapshot]", file=sys.stderr)
    return 0
