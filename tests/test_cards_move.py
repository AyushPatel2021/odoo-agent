"""Run: python3 tests/test_cards_move.py
Project cards live in ~/.config/odoo-agent/projects, outside the repo (a new zip of the tool keeps them): the cards an
older version kept in <repo>/projects move there once, nothing is overwritten, a second run moves nothing,
ODOO_AGENT_CARDS still wins, and inside a snap nothing moves (fake HOME and a temp repo)."""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
tmp = tempfile.mkdtemp()
os.environ["HOME"] = os.path.join(tmp, "home")
os.environ.pop("ODOO_AGENT_CARDS", None)
os.environ.pop("SNAP", None)
from odoo_agent import project  # noqa: E402

repo = os.path.join(tmp, "odoo-agent-main 1", "odoo-agent")
old = os.path.join(repo, "projects")
os.makedirs(old)
for name, text in (("_template.md", "path: /path/to/x\n"), ("acme-18.md", "path: /w/acme\n"), ("acme-18.md.bak", "old\n"),
                   ("shop-19.md", "path: /w/shop\n")):
    open(os.path.join(old, name), "w").write(text)
project.REPO = repo
new = os.path.join(os.environ["HOME"], ".config", "odoo-agent", "projects")

# inside a snap the snap's own home is ~: nothing moves
os.environ["SNAP"] = "/snap/antigravity-cli/1"
assert project.cards_dir() == new and not os.path.exists(new)
del os.environ["SNAP"]
project._moved.clear()

# 1 the first use moves the cards and their .bak, never the template; a note says where they went
assert project.cards_dir() == new
assert sorted(os.listdir(new)) == ["acme-18.md", "acme-18.md.bak", "shop-19.md"], os.listdir(new)
assert sorted(os.listdir(old)) == [project.MOVED_NOTE, "_template.md"], os.listdir(old)
assert project.MOVED_NOTE.startswith("_") and new in open(os.path.join(old, project.MOVED_NOTE)).read()
assert project._find_card("/w/acme/mod")[0]["path"] == "/w/acme"

# 2 a second run (another process) moves nothing; a card written to the old folder later does not replace a new one
open(os.path.join(old, "acme-18.md"), "w").write("path: /stale\n")
assert project.move_old_cards(old, new) == []
project._moved.clear()
project.cards_dir()
assert open(os.path.join(new, "acme-18.md")).read() == "path: /w/acme\n"
# a target that already holds the same file name is never overwritten, even when it holds no other card
other = os.path.join(tmp, "other")
os.makedirs(other)
open(os.path.join(other, "acme-18.md.bak"), "w").write("mine\n")
assert project.move_old_cards(old, other) == ["acme-18.md"] and open(os.path.join(other, "acme-18.md.bak")).read() == "mine\n"

# 3 ODOO_AGENT_CARDS still wins
os.environ["ODOO_AGENT_CARDS"] = os.path.join(tmp, "mine")
assert project.cards_dir() == os.path.join(tmp, "mine")
print("ok: cards moved once to ~/.config/odoo-agent/projects")

# the card's database login reaches every Odoo / psql the tool runs (PGUSER / PGPASSWORD / PGHOST / PGPORT), and the
# panel writes those keys; a card without them leaves the environment as it is
_cards = os.path.join(tmp, "login-cards")
os.makedirs(_cards)
os.environ["ODOO_AGENT_CARDS"] = _cards
_proj = os.path.join(tmp, "proj")
os.makedirs(os.path.join(_proj, "sub"))
open(os.path.join(_cards, "p.md"), "w").write(f"path: {_proj}\ndb: p20\ndb_user: agytest\ndb_password: s3cret\n"
                                              "db_host: 127.0.0.1\ndb_port: 5432\n\nbody\n")
for _v in project.PG_ENV.values():
    os.environ.pop(_v, None)
project.db_login_env(os.path.join(_proj, "sub"))
assert (os.environ.get("PGUSER"), os.environ.get("PGPASSWORD"), os.environ.get("PGHOST"), os.environ.get("PGPORT")) \
    == ("agytest", "s3cret", "127.0.0.1", "5432"), {v: os.environ.get(v) for v in project.PG_ENV.values()}
for _v in project.PG_ENV.values():
    os.environ.pop(_v, None)
project.db_login_env(tmp)                                    # no card here: nothing set
assert not any(os.environ.get(v) for v in project.PG_ENV.values())
from odoo_agent import cmd_panel  # noqa: E402
_t = cmd_panel.card_text({"path": _proj, "db": "p20", "db_user": "agytest", "db_password": "s3cret", "db_host": ""})
assert "db_user: agytest" in _t and "db_password: s3cret" in _t and "db_host" not in _t, _t
print("ok: the card's database login")
