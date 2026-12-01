"""`odoo-agent db`: the panel's Databases page in the terminal.

  odoo-agent db [list] [major]          every Odoo database per version: size, modules, enterprise, the project card that
                                        uses it, protected or not
  odoo-agent db drop <name> [--confirm <name>]   drop it and its filestore (asks you to type the name; a database a
                                        project card uses, or named like a live copy, is refused)
"""
import sys

from . import cmd_panel


def run(argv):
    if argv[:1] == ["drop"]:
        names = [a for a in argv[1:] if not a.startswith("--")]
        if not names:
            sys.exit("usage: odoo-agent db drop <name> [--confirm <name>]")
        name = names[0]
        confirm = argv[argv.index("--confirm") + 1] if "--confirm" in argv and argv.index("--confirm") + 1 < len(argv) \
            else (input(f"type {name} to drop it and its filestore: ").strip() if sys.stdin.isatty() else "")
        try:
            cmd_panel.drop_db(name, confirm)
        except ValueError as e:
            sys.exit(f"odoo-agent db drop: {e}")
        print(f"dropped {name} and its filestore")
        return 0
    if argv[:1] not in ([], ["list"]):
        sys.exit(__doc__)
    want = [a for a in argv[1:] if a.isdigit()] if argv[:1] == ["list"] else []
    vers = sorted(cmd_panel.versions(), key=lambda v: int(v) if v.isdigit() else 0)
    for v in [v for v in vers if not want or v in want]:
        rows = cmd_panel.dbs(v)
        print(f"Odoo {v}: {len(rows)} database{'s' * (len(rows) != 1)}")
        for d in rows:
            tags = [t for t, on in (("enterprise", d["ent"]), (f"card {d['used']}", d["used"]), ("protected", d["guard"]),
                                    ("scratch", d["scratch"])) if on]
            print(f"  {d['name']:<34} {d['size']:>9}  {d['mods']:>4} modules" + (f"  ({', '.join(tags)})" if tags else ""))
    return 0
