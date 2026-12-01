"""`env`: the running Odoo world in one call: servers (pid, port, db, upgrade in progress), the project's
database, python and free ports. Replaces ps/ss//proc/venv archaeology at the start of every session."""
import os

from . import live, project


def fmt_server(s, db):
    bits = [f"pid {s['pid']:<7}", f"up {s['etime']:>11}", f"{s['mode']:<8}"]
    bits.append(f":{s['port']}" if s["port"] else "      ")
    bits.append(f"db={s['db'] or '(any: dbfilter/manager)'}")
    if s["update"]:
        bits.append(f"-u/-i {s['update']}")
    if s["dev"]:
        bits.append(f"--dev={s['dev']}")
    line = "  " + "  ".join(bits)
    if db and s["db"] == db:
        line += "   <- THIS PROJECT'S DB" + (": schema changing, wait" if s["mode"] == "UPGRADE" else
                                             ": do not run -u/-i while it is up; test on another port")
    return line


def run(card, src):
    head = card[0] if card else {}
    db = head.get("db") if head.get("db", "?") != "?" else None
    print(f"# env  (Odoo {project.odoo_version(src) if src else '?'} at {src or '?'})")
    if card:
        print(f"card: {card[1]}  db={head.get('db', '?')}" + (f"  lock={head['lock']}" if head.get("lock") else "")
              + ("  live=no" if head.get("live", "").lower() == "no" else ""))
    else:
        print(f"card: none for this folder (copy {project.REPO}/projects/_template.md into {project.cards_dir()})")
    py = head.get("python") or os.environ.get("ODOO_PYTHON")
    if py:
        ok, why = live.check_python(py)
        print(f"python: {py}  " + ("(has Odoo's dependencies)" if ok else f"(NOT usable: {why})"))
    srv = live.servers()
    print(f"\nrunning Odoo processes ({len(srv)}):" if srv else "\nrunning Odoo processes: none")
    # grouped by the checkout each runs from: the only server running was another version's, listed bare under this
    # project, and the agent took it for this project's
    groups = {}
    for s in srv:
        groups.setdefault(s.get("src") or "", []).append(s)
    for g in sorted(groups, key=lambda g: (g != src, g)):
        ver = project.odoo_version(g) if g else "?"
        mine = bool(src) and g == src
        print(f"  Odoo {ver} at {g or '(checkout unknown)'}: " + ("THIS project's checkout" if mine else
              "ANOTHER checkout" + (f", another version (this project is {project.odoo_version(src)})"
                                    if src and ver != project.odoo_version(src) else "")
              + ": not this project's server, do not use its port or database"))
        for s in sorted(groups[g], key=lambda s: (s["db"] != db, s["pid"])):
            print(fmt_server(s, db if mine else None))
            print(f"      cwd {s['cwd']}  python {s['python']}" + (f"  conf {s['conf']}" if s["conf"] else ""))
            print(f"      started by {live.started_by(s['pid'])}")
    port = str(head.get("port") or "")
    taken = next((s for s in srv if str(s["port"]) == port and s.get("src") != src), None)
    if taken:
        print(f"  the card's port {port} is used by pid {taken['pid']} (another checkout): this project's server needs "
              "another port (fix the card's port: line)")
    if db:
        exists = live.psql(db, "select 1")
        if exists is None:
            print(f"\ndatabase {db}: DOES NOT EXIST (or no access). Fix the card's db: line.")
        else:
            n = live.psql(db, "select count(*) from ir_module_module where state='installed'")
            base = live.psql(db, "select latest_version from ir_module_module where name='base'")
            last = live.psql(db, "select to_char(max(write_date), 'YYYY-MM-DD HH24:MI') from ir_module_module")
            pending = live.psql(db, "select string_agg(name, ', ') from ir_module_module "
                                    "where state in ('to upgrade','to install','to remove')")
            store = os.path.expanduser(f"~/.local/share/Odoo/filestore/{db}")
            print(f"\ndatabase {db}: {n} modules installed, base {base}, last module change {last}"
                  + (f", filestore {store}" if os.path.isdir(store) else ", no filestore dir"))
            if pending:
                print(f"  pending module operations (an interrupted -u/-i?): {pending}")
    if card and db and src:
        # the exact commands for THIS project: agents guessed them (python3 -c "import odoo", another checkout's
        # odoo-bin, an invented -c path) and failed five times
        py = head.get("python") or "python3"
        bin_, opts = f"{py} {os.path.join(src, 'odoo-bin')}", f"-d {db} --addons-path={live.addons_arg(src, head)}"
        print(f"\ncommands for this project (run from {src}):\n  shell:  {bin_} shell {opts} --no-http\n"
              f"  server: {bin_} {opts} --http-port={head.get('port') or 8069}\n"
              "  (reading data: odoo-agent query; a script that writes records of the project database asks the user "
              "first)")
    used = {int(s["port"]) for s in srv if str(s["port"]).isdigit()}
    free = [p for p in range(8069, 8100) if p not in used and live.port_free(p)][:5]
    print(f"\nfree ports for a test server: {' '.join(map(str, free)) or 'none in 8069-8099'}"
          "  (also pass a free --gevent-port)")
