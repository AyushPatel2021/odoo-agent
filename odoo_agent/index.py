"""The shared index: one SQLite file per Odoo checkout, one row-set per (addons root, module).

Freshness: every module has a signature (path + mtime + size of its source files). Project roots are
re-signed on every call (they are small); core roots (odoo/addons, addons, enterprise*, the framework)
at most every CORE_RECHECK seconds, since they only change on git pull. Changed modules are rescanned,
in parallel when there are many.
"""
import hashlib
import json
import os
import sqlite3
import sys
import time

from . import project, scan_js, scan_py, scan_xml

FORMAT = 8                      # bump when the scanners' output changes: forces a rescan
CORE_RECHECK = 600
QUICK_RESCAN = 5                # changed project modules a quick look-up may rescan before answering
SKIP = {".git", "node_modules", "__pycache__", "i18n", "migrations", "upgrades", "lib"}
EXTS = (".py", ".xml", ".js", ".csv")
FRAMEWORK = "odoo"              # pseudo-module name for the ORM/framework package
DB_MODULE = "(database)"        # pseudo-module for fields defined only in the database (Studio / manual)
FIELD_TYPE_NAMES = {"many2one": "Many2one", "one2many": "One2many", "many2many": "Many2many", "datetime": "Datetime",
                    "many2one_reference": "Many2oneReference", "html": "Html", "json": "Json", "properties": "Properties",
                    "properties_definition": "PropertiesDefinition"}

SCHEMA = """
create table if not exists meta(k text primary key, v text);
create table if not exists roots(root text primary key, checked real);
create table if not exists modules(root text, name text, path text, sig text, depends text, scanned real,
    primary key(root, name));
create table if not exists classes(id integer primary key, root text, module text, model text, kind text,
    parents text, file text, line int, end int, cls text);
create table if not exists members(class_id int, name text, kind text, line int, end int, start int, code text);
create table if not exists pydefs(root text, module text, qual text, name text, kind text, file text,
    start int, line int, end int, code text);
create table if not exists records(root text, module text, xid text, tag text, model text, view_model text,
    inherit text, file text, line int, end int, extra text);
create table if not exists js(root text, module text, name text, kind text, file text, line int, end int,
    extra text, jsmod text, base text);
create index if not exists i_cls_model on classes(model);
create index if not exists i_cls_mod on classes(root, module);
create index if not exists i_mem_name on members(name);
create index if not exists i_mem_cls on members(class_id);
create index if not exists i_def_qual on pydefs(qual);
create index if not exists i_def_name on pydefs(name);
create index if not exists i_rec_xid on records(xid);
create index if not exists i_rec_vm on records(view_model);
create index if not exists i_rec_inh on records(inherit);
create index if not exists i_js_name on js(name);
create index if not exists i_cls_file on classes(file);
create index if not exists i_def_file on pydefs(file);
create index if not exists i_rec_file on records(file);
create index if not exists i_js_file on js(file);
create index if not exists i_js_kind on js(kind, name);
"""
TABLES_BY_MODULE = ("classes", "pydefs", "records", "js")


# ── scanning one module (runs in worker processes) ────────────────────────────

def _files(moddir, with_tests, framework=False):
    for dp, dirs, files in os.walk(moddir):
        dirs[:] = [d for d in dirs if d not in SKIP and not d.startswith(".") and (with_tests or d != "tests")
                   and not (framework and dp == moddir and d == "addons")]  # odoo/addons is its own root
        for f in files:
            if f.endswith(EXTS):
                yield os.path.join(dp, f)


def signature(moddir, with_tests, framework=False):
    h = hashlib.sha1(str(FORMAT).encode())
    for fp in sorted(_files(moddir, with_tests, framework)):
        try:
            st = os.stat(fp)
        except OSError:
            continue
        h.update(f"{fp}\0{st.st_mtime_ns}\0{st.st_size}\n".encode())
    return h.hexdigest()


def scan_module(args):
    moddir, name, with_tests, framework = args
    out = {"name": name, "path": moddir, "depends": [], "classes": [], "pydefs": [], "records": [], "js": []}
    if not framework:
        try:
            import ast
            out["depends"] = ast.literal_eval(open(os.path.join(moddir, "__manifest__.py"), encoding="utf-8").read()).get("depends", [])
        except (ValueError, SyntaxError, OSError, AttributeError):
            pass
    for fp in _files(moddir, with_tests, framework):
        static = f"{os.sep}static{os.sep}" in fp
        try:
            if fp.endswith(".py") and not fp.endswith("__manifest__.py"):
                classes, defs = scan_py.scan(fp, open(fp, encoding="utf-8", errors="ignore").read(), name)
                out["classes"] += classes
                out["pydefs"] += defs
            elif fp.endswith(".xml"):
                out["records"] += scan_xml.scan(fp, open(fp, "rb").read(), name, static=static)
            elif fp.endswith(".js") and static:
                out["js"] += scan_js.scan(fp, open(fp, encoding="utf-8", errors="ignore").read(), name)
        except (OSError, RecursionError, ValueError):
            continue
    return out


# ── the database ──────────────────────────────────────────────────────────────

def db_path(src):
    from .disk_cache import shared
    base = shared(src, os.environ.get("ODOO_AGENT_CACHE") or os.path.expanduser("~/.cache/odoo-agent"))
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, hashlib.sha1((src or "nosrc").encode()).hexdigest()[:12] + ".sqlite")


def connect(src):
    con = sqlite3.connect(db_path(src), timeout=60)
    con.execute("pragma journal_mode=wal")
    vacuum_if_sparse(db_path(src), con=con)
    con.execute("create table if not exists meta(k text primary key, v text)")
    row = con.execute("select v from meta where k='format'").fetchone()
    if not row or row[0] != str(FORMAT):
        # a format change may change columns: `create table if not exists` would keep the old shape, so drop
        for (t,) in con.execute("select name from sqlite_master where type='table' and name != 'meta'").fetchall():
            con.execute(f"drop table {t}")
        con.execute("insert or replace into meta values('format', ?)", (str(FORMAT),))
    con.executescript(SCHEMA)
    con.commit()
    return con


VACUUM_PAGES = 2560        # 10 MB of 4 kB pages: a smaller index is not worth a VACUUM


def vacuum_if_sparse(path, con=None, wait=False):
    """Rescans delete + insert, so without a VACUUM an index can grow to mostly free pages (82 % free, 364 MB seen).
    Two pragmas cost nothing; when over half of a big index is free, VACUUM it: in a detached process, at most once a
    day per index (a quick look-up must stay instant), or now with wait=True (`odoo-agent cache clean`)."""
    try:
        c = con or sqlite3.connect(path, timeout=60)
        free, pages = c.execute("pragma freelist_count").fetchone()[0], c.execute("pragma page_count").fetchone()[0]
        if pages < VACUUM_PAGES or free * 2 <= pages:
            return False
        if wait:
            c.execute("vacuum")
            return True
        stamp = path + ".vacuumed"
        if os.path.exists(stamp) and time.time() - os.path.getmtime(stamp) < 86400:
            return False
        open(stamp, "w").close()
        import subprocess
        subprocess.Popen([sys.executable, "-c", "import sqlite3, sys; sqlite3.connect(sys.argv[1], timeout=600).execute('vacuum')",
                          path], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except (sqlite3.Error, OSError):
        return False
    finally:
        if con is None and "c" in locals():
            c.close()


def _store(con, root, m, sig):
    for t in TABLES_BY_MODULE:
        if t == "classes":
            con.execute("delete from main.members where class_id in (select id from main.classes where root=? and module=?)", (root, m["name"]))
        con.execute(f"delete from main.{t} where root=? and module=?", (root, m["name"]))
    con.execute("insert or replace into main.modules values(?,?,?,?,?,?)",
                (root, m["name"], m["path"], sig, json.dumps(m["depends"]), time.time()))
    for c in m["classes"]:
        cur = con.execute("insert into main.classes(root,module,model,kind,parents,file,line,end,cls) values(?,?,?,?,?,?,?,?,?)",
                          (root, m["name"], c["model"], c["kind"], json.dumps(c["parents"]), c["file"], c["line"], c["end"], c["cls"]))
        con.executemany("insert into main.members values(?,?,?,?,?,?,?)",
                        [(cur.lastrowid, k, v[0], v[1], v[2], v[4], v[3]) for k, v in c["members"].items()])
    con.executemany("insert into main.pydefs values(?,?,?,?,?,?,?,?,?,?)",
                    [(root, m["name"], d["qual"], d["qual"].rsplit(".", 1)[-1], d["kind"], d["file"], d["start"], d["line"], d["end"], d["code"]) for d in m["pydefs"]])
    con.executemany("insert into main.records values(?,?,?,?,?,?,?,?,?,?,?)",
                    [(root, m["name"], r["id"], r["tag"], r["model"], r["view_model"], r["inherit"], r["file"], r["line"], r.get("end", r["line"]), r["extra"]) for r in m["records"]])
    con.executemany("insert into main.js values(?,?,?,?,?,?,?,?,?,?)",
                    [(root, m["name"], j["name"], j["kind"], j["file"], j["line"], j["end"], j["extra"], j["jsmod"],
                      j.get("base", "")) for j in m["js"]])


def git_head(path):
    """The commit checked out in the git work tree holding `path` (HEAD, through a ref file or packed-refs), None
    outside git. A few small file reads: cheap enough for every refresh."""
    d = os.path.abspath(path)
    while True:
        g = os.path.join(d, ".git")
        if os.path.isdir(g) or os.path.isfile(g):
            break
        if os.path.dirname(d) == d:
            return None
        d = os.path.dirname(d)
    try:
        if os.path.isfile(g):                         # a worktree: "gitdir: <path>"
            g = open(g).read().split(":", 1)[1].strip()
        head = open(os.path.join(g, "HEAD")).read().strip()
        if not head.startswith("ref:"):
            return head
        ref = head[4:].strip()
        common = os.path.join(g, open(os.path.join(g, "commondir")).read().strip()) if os.path.isfile(os.path.join(g, "commondir")) else g
        for base in (g, common):
            if os.path.isfile(os.path.join(base, ref)):
                return open(os.path.join(base, ref)).read().strip()
        for line in open(os.path.join(common, "packed-refs")):
            if line.rstrip().endswith(" " + ref):
                return line.split()[0]
    except (OSError, IndexError):
        return None
    return head


def refresh(con, src, roots, rebuild=False, quiet=False, project_only=False):
    """Bring the index up to date for these roots (+ the framework). Returns the number of modules rescanned.
    project_only (quick look-ups): skip the core trees and rescan at most QUICK_RESCAN changed project modules, but always
    drop the rows of project modules that are gone: a folder reused by a new session must not answer with the
    previous session's names."""
    todo, now = [], time.time()
    # a deleted folder (a scratch module tree) keeps its rows forever otherwise: unjoined queries still see them
    for (gone,) in con.execute("select root from roots").fetchall():
        if not os.path.isdir(gone):
            for name, in con.execute("select name from modules where root=?", (gone,)).fetchall():
                _store(con, gone, {"name": name, "path": "", "depends": [], "classes": [], "pydefs": [], "records": [], "js": []}, "")
            con.execute("delete from modules where root=?", (gone,))
            con.execute("delete from roots where root=?", (gone,))
    fw = project.framework_dir(src)
    units = [(r, project.is_core(r, src), False) for r in roots] + ([(fw, True, True)] if fw else [])
    touched = []
    for root, core, framework in units:
        if project_only and core:
            continue
        checked = con.execute("select checked from roots where root=?", (root,)).fetchone()
        # a git pull moves HEAD: re-sign at once, not up to CORE_RECHECK later (a sweep right after a pull read the
        # old enterprise index and missed fields the pull added)
        head = git_head(root)
        seen = con.execute("select v from meta where k=?", ("head:" + root,)).fetchone()
        if core and not rebuild and checked and now - checked[0] < CORE_RECHECK and (head is None or (seen and seen[0] == head)):
            continue
        if head is not None:
            con.execute("insert or replace into meta values(?,?)", ("head:" + root, head))
        mods = [(root, FRAMEWORK)] if framework else [(d, os.path.basename(d)) for d in project.module_dirs(root)]
        known = dict(con.execute("select name, sig from modules where root=?", (root,)).fetchall())
        for moddir, name in mods:
            tests = framework or not core   # framework tests = odoo/tests (TransactionCase, Form)
            sig = signature(moddir, tests, framework)
            if rebuild or known.get(name) != sig:
                todo.append(((moddir, name, tests, framework), root, sig))
        for gone in set(known) - {n for _d, n in mods}:
            _store(con, root, {"name": gone, "path": "", "depends": [], "classes": [], "pydefs": [], "records": [], "js": []}, "")
            con.execute("delete from modules where root=? and name=?", (root, gone))
        touched.append(root)
    if project_only and len(todo) > QUICK_RESCAN:
        todo, touched = [], []
    if todo:
        if not quiet and len(todo) > 5:
            print(f"odoo-agent: indexing {len(todo)} module(s) ...", file=sys.stderr)
        args = [t[0] for t in todo]
        if len(todo) > 20:
            try:
                from concurrent.futures import ProcessPoolExecutor   # only a full reindex needs it
                with ProcessPoolExecutor(min(8, os.cpu_count() or 2)) as ex:
                    results = list(ex.map(scan_module, args, chunksize=4))
            except (PermissionError, OSError):
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(min(8, os.cpu_count() or 2)) as ex:
                    results = list(ex.map(scan_module, args, chunksize=4))
        else:
            results = [scan_module(a) for a in args]
        for (a, root, sig), m in zip(todo, results):
            _store(con, root, m, sig)
        components_by_inheritance(con)
    for root in touched:
        con.execute("insert or replace into roots values(?,?)", (root, now))
    con.commit()
    return len(todo)


def components_by_inheritance(con):
    """`class VipCard extends PartnerCard` is a component when PartnerCard is one (resolved across files)."""
    for _ in range(10):
        n = con.execute("""update main.js set kind='component' where kind='class' and base != ''
                           and base in (select name from js where kind='component')""").rowcount
        if not n:
            break


class Stale(Exception):
    """A file about to be printed changed after its module was indexed: rescan that module and rerun."""

    def __init__(self, root, name, path):
        super().__init__(f"{name} changed since it was indexed")
        self.root, self.name, self.path = root, name, path


def rescan(con, src, root, name, path):
    framework = name == FRAMEWORK
    tests = framework or not project.is_core(root, src)
    _store(con, root, scan_module((path, name, tests, framework)), signature(path, tests, framework))
    con.commit()


class Index:
    """The active view: roots in addons-path order (first copy of a module wins), optionally only the
    modules installed in a database. Commands query through `self.con` joined with temp table `active`."""

    def __init__(self, src, roots, db=None, rebuild=False, quiet=False, fresh=True):
        self.src, self.roots, self.db = src, roots, db
        self.con = connect(src or "|".join(roots))   # no checkout (-p on a bare tree): key on the roots
        if fresh:                                    # fresh=False: answer from what is indexed, instantly
            refresh(self.con, src, roots, rebuild, quiet)
        else:                                        # quick: only the small project roots, never the core trees
            refresh(self.con, src, roots, quiet=True, project_only=True)
        self.depends, self.root_of, self.paths = {}, {}, []
        order = roots + ([project.framework_dir(src)] if project.framework_dir(src) else [])
        for root in order:
            for name, deps, path, scanned in self.con.execute(
                    "select name, depends, path, scanned from modules where root=?", (root,)):
                if name not in self.root_of:
                    self.root_of[name], self.depends[name] = root, json.loads(deps)
                    self.paths.append((path.rstrip(os.sep) + os.sep, root, name, scanned or 0))
        self.paths.sort(key=lambda p: -len(p[0]))
        keep = set(self.root_of)
        if db:
            have = installed_modules(db) & keep
            # a module being built is not installed yet: it and everything its manifest depends on (recursively)
            # are in scope, or a look-up of portal / mail code it extends answers NOT INSTALLED on a clean database
            todo = [m for m in keep - have if src and m != FRAMEWORK and not project.is_core(self.root_of[m], src)]
            while todo:
                m = todo.pop()
                if m in keep and m not in have:
                    have.add(m)
                    todo += self.depends.get(m, [])
            keep = have | {FRAMEWORK}
        self.hidden = set(self.root_of) - keep        # in source, but not installed in the db
        self._depth = {}
        self.con.execute("create temp table if not exists active(root text, module text, depth int)")
        self.con.execute("delete from active")
        self.con.executemany("insert into active values(?,?,?)",
                             [(self.root_of[m], m, self.depth(m)) for m in keep])
        self.con.execute("create index if not exists temp.i_active on active(root, module)")
        # the index file is shared by every folder of this checkout (other projects, other agent sessions): this
        # connection sees only its own roots, so no other folder's names reach a query (members go through classes)
        self.con.execute("create temp table if not exists visible(root text primary key)")
        self.con.execute("delete from visible")
        self.con.executemany("insert or ignore into visible values(?)", [(r,) for r in order] + [(f"db:{db}",)] * bool(db))
        for t in ("modules",) + TABLES_BY_MODULE:
            self.con.execute(f"create temp view if not exists {t} as select * from main.{t} where root in (select root from visible)")
        if db:
            self.load_db_fields(db)

    def load_db_fields(self, db):
        """Fields that exist only in the database (Studio x_studio_*, manual x_*): source can't show them.
        Stored as the pseudo-module DB_MODULE under root 'db:<name>', reloaded on every open (never stale),
        active only for this connection. Their `code` uses the fields.X('comodel') form the type inference reads."""
        import subprocess
        q = ("select model, name, ttype, coalesce(relation,''), coalesce(related,''), store, coalesce(depends,''), "
             "coalesce(compute,'') <> '' from ir_model_fields where state='manual' order by model, name")
        r = subprocess.run(["psql", "-d", db, "-tAF", "\t", "-c", q], capture_output=True, text=True)
        if r.returncode:
            return
        root = f"db:{db}"
        self.con.execute("delete from main.members where class_id in (select id from main.classes where root=?)", (root,))
        self.con.execute("delete from main.classes where root=?", (root,))
        by_model = {}
        for line in r.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) == 8:
                by_model.setdefault(parts[0], []).append(parts[1:])
        for model, fields in by_model.items():
            cid = self.con.execute("insert into main.classes(root,module,model,kind,parents,file,line,end,cls) values(?,?,?,?,?,?,?,?,?)",
                                   (root, DB_MODULE, model, "extend", "[]", "", 0, 0, "(database)")).lastrowid
            rows = []
            for name, ttype, relation, related, store, _deps, computed in fields:
                ftype = FIELD_TYPE_NAMES.get(ttype, ttype.capitalize())
                args = [f"'{relation}'"] if relation else []
                args += [f"related='{related}'"] if related else []
                args += ["store=True"] if store == "t" and (related or computed == "t") else []
                args += ["compute=<database code>"] if computed == "t" else []
                code = f"{name} = fields.{ftype}({', '.join(args)})  # database-only field (Studio / manual), no source file"
                rows.append((cid, name, ftype, 0, 0, 0, code))
            self.con.executemany("insert into main.members values(?,?,?,?,?,?,?)", rows)
        self.con.execute("insert into active values(?,?,?)", (root, DB_MODULE, 10_000))   # applied last, like Studio
        self.con.commit()

    def depth(self, m, seen=()):
        """Dependency depth (base = 0, framework = -1): sorting by it gives Odoo's load order between dependents."""
        if m == FRAMEWORK:
            return -1
        if m in self._depth:
            return self._depth[m]
        if m in seen:
            return 0
        d = 1 + max((self.depth(x, seen + (m,)) for x in self.depends.get(m, [])), default=-1)
        self._depth[m] = d
        return d

    def check_fresh(self, file):
        if not file:
            return                                   # database-only member: nothing on disk to compare
        """Raise Stale if `file` changed after its module was scanned (core roots are only re-signed every
        CORE_RECHECK s): guarantees that printed line ranges always match the file on disk."""
        for path, root, name, scanned in self.paths:
            if file.startswith(path):
                try:
                    if os.path.getmtime(file) > scanned:
                        raise Stale(root, name, path.rstrip(os.sep))
                except OSError:
                    pass
                return

    def hidden_hint(self, name, member=None):
        """If `name` (module / model / xml id / symbol, or model+member) exists only in modules that the db
        filter hides, say so: that is 'not installed', not 'does not exist'."""
        if not self.hidden:
            return None
        mods = set()
        if member:
            mods = {m for (m,) in self.q("select c.module from members x join classes c on c.id=x.class_id "
                                         "where c.model=? and x.name=?", (name, member))}
        else:
            if name in self.hidden:
                mods.add(name)
            for sql in ("select module from classes where model=?", "select module from records where xid=?",
                        "select module from js where name=?", "select module from pydefs where qual=?"):
                mods |= {m for (m,) in self.q(sql, (name,))}
        mods &= self.hidden
        if not mods:
            return None
        what = f"{name}.{member}" if member else name
        return (f"NOT INSTALLED: {what!r} exists in module(s) {', '.join(sorted(mods))}, but they are not installed "
                f"in database {self.db!r}. Install them, or pass -d all (MCP tools: all_modules=true) to work on uninstalled code.")

    def q(self, sql, args=()):
        # memo per Index object (one per command / MCP call / check run): a whole-module check sent 1,561 queries,
        # 617 distinct, 0.9 of its 1.2 s in repeats. Any write on this connection (a refresh) clears it.
        memo = self.__dict__.get("_qmemo")
        if memo is None or memo[0] != self.con.total_changes:
            memo = self._qmemo = (self.con.total_changes, {})
        try:
            key = (sql, tuple(args))
            hit = memo[1].get(key)
        except TypeError:                     # an unhashable argument: no memo
            return self.con.execute(sql, args).fetchall()
        if hit is None:
            hit = memo[1][key] = self.con.execute(sql, args).fetchall()
        return list(hit)

    def rel(self, path):
        return project.rel(path, self.src)


def installed_modules(db):
    import subprocess
    out = subprocess.run(["psql", "-d", db, "-tAc", "select name from ir_module_module where state='installed'"],
                         capture_output=True, text=True)
    if out.returncode:
        raise SystemExit(f"odoo-agent: cannot read installed modules from {db!r}: {out.stderr.strip()}")
    return set(out.stdout.split())
