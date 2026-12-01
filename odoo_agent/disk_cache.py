"""Speed: odoo-check runs as a NEW process on every Write / Edit, and without this spends most of its 10 s per edit
re-deriving facts of the Odoo checkout (grep of every core field call, every core security file, the SQL
constraints of every class of a model). A session makes dozens of edits.

  checkout_memo  results that depend only on the checkout: key = the function's own source + every checkout folder's
                 git HEAD and git index time (+ the arguments). Not a git checkout: no cache, computed as before.
  file_memo      results of ONE file (the module's own files change on every edit): key = path + mtime + size.

Lesson kept (memory 'cache key = every input'): an import cache once keyed on the path only served Odoo 17's answer
for 20. Keys here hold every input; a cache that cannot be keyed safely is skipped, never guessed.
"""
import functools
import hashlib
import inspect
import os
import pickle
import re
import subprocess
import sys
import tempfile

BASE = os.environ.get("ODOO_AGENT_CACHE") or os.path.expanduser("~/.cache/odoo-agent")


def shared(src, default):
    """The folder of the caches keyed on a checkout's content (the source index, checkout_memo): safe to share between
    runs. ODOO_AGENT_SHARED_CACHE when set (the test suite points it at the real cache, else every test file re-indexes
    a checkout, ~40 s each) unless src is under the temp folder (a test fixture keeps its index private); else
    default (the cache). Everything a run writes about its own work stays in ODOO_AGENT_CACHE."""
    s = os.environ.get("ODOO_AGENT_SHARED_CACHE")
    if s and not os.path.realpath(src or "/").startswith(os.path.realpath(tempfile.gettempdir()) + os.sep):
        return s
    return default


def readable(sub):
    """A folder for files the agent is told to open (reports, screenshots, PDF previews). An agent in a strict snap
    (Antigravity) cannot read ~/.cache or the host's /tmp, only its own snap folder: it got 'permission denied'."""
    snap = os.environ.get("ODOO_AGENT_FROM_SNAP", "")
    common = os.path.expanduser(f"~/snap/{snap}/common") if re.fullmatch(r"[\w.-]+", snap) else ""
    d = os.path.join(common, "odoo-agent", sub) if common and os.path.isdir(common) else os.path.join(BASE, sub)
    os.makedirs(d, exist_ok=True)
    return d


@functools.lru_cache(maxsize=16)
def checkout_key(src):
    """git HEAD + index time of every real folder of the checkout (odoo, addons, enterprise*), or None."""
    parts = []
    try:
        dirs = sorted(d for d in os.listdir(src) if d in ("odoo", "addons") or d.startswith("enterprise"))
    except OSError:
        return None
    seen = set()
    for d in dirs:
        real = os.path.realpath(os.path.join(src, d))
        r = subprocess.run(["git", "-C", real, "rev-parse", "--show-toplevel", "HEAD"], capture_output=True, text=True)
        if r.returncode:
            return None                               # not git: no safe key
        top, head = r.stdout.split()
        if top in seen:
            continue
        seen.add(top)
        try:
            idx = os.path.getmtime(os.path.join(top, ".git", "index"))
        except OSError:
            idx = 0
        # ponytail: an edit to a core file without any git command keeps the old key; the index time catches
        # checkout / reset / add. A full `git status` costs about a second on a core checkout, too slow per edit.
        parts.append(f"{top}@{head}@{idx}")
    return "|".join([os.path.realpath(src)] + parts)


def _path(kind, fn, key, slot="", base=None):
    """slot: what the value is FOR (checkout folder + arguments) without what makes it stale (code, git state): a new
    pickle of the same slot replaces the old ones (else they pile up, never pruned)."""
    h = hashlib.sha1(key.encode()).hexdigest()[:16]
    return os.path.join(base or BASE, f"{kind}_{fn.__module__.rsplit('.', 1)[-1]}_{fn.__name__}_{slot + '_' if slot else ''}{h}.pickle")


@functools.lru_cache(maxsize=None)
@functools.lru_cache(maxsize=1)
def _package_hash():
    """Every .py of odoo_agent: a cached result also depends on the helpers its function calls (a helper edit served
    stale results when only the decorated function's own source was in the key)."""
    h = hashlib.sha1()
    d = os.path.dirname(os.path.abspath(__file__))
    for f in sorted(os.listdir(d)):
        if f.endswith(".py"):
            with open(os.path.join(d, f), "rb") as fh:
                h.update(f.encode() + fh.read())
    return h.hexdigest()


def _source(fn):
    try:
        return hashlib.sha1((inspect.getsource(fn) + _package_hash()).encode()).hexdigest()
    except (OSError, TypeError):
        return None


def checkout_memo(fn):
    """fn(src, *args) whose result depends only on the checkout `src` (and the hashable args)."""
    mem = {}

    @functools.wraps(fn)
    def wrapper(src, *args):
        if (src, args) in mem:
            return mem[(src, args)]
        key, code = checkout_key(src), _source(fn)
        value = None
        if key and code:
            slot = hashlib.sha1(f"{os.path.realpath(src)}|{args!r}".encode()).hexdigest()[:8]
            p = _path("checkout", fn, f"{code}|{key}|{args!r}", slot, shared(src, BASE))
            try:
                with open(p, "rb") as f:
                    value = pickle.load(f)
            except (OSError, pickle.UnpicklingError, EOFError, AttributeError, ImportError):
                value = fn(src, *args)
                _save(p, value)
                _prune(p)
        else:
            value = fn(src, *args)
        mem[(src, args)] = value
        return value
    wrapper.uncached = fn
    return wrapper


def file_memo(fn):
    """fn(path) whose result depends only on that file's content. One store per function (a dict of every file seen),
    loaded once per process and written back once at exit."""
    import atexit
    state = {"store": None, "dirty": False, "path": None}

    def store():
        if state["store"] is None:
            code = _source(fn)
            state["path"] = _path("file", fn, code) if code else None
            state["store"] = {}
            if state["path"]:
                try:
                    with open(state["path"], "rb") as f:
                        state["store"] = pickle.load(f)
                except (OSError, pickle.UnpicklingError, EOFError, AttributeError, ImportError):
                    pass
                atexit.register(lambda: state["dirty"] and _save(state["path"], state["store"]))
        return state["store"]

    @functools.wraps(fn)
    def wrapper(path):
        try:
            st = os.stat(path)
        except OSError:
            return fn(path)
        k, stamp = os.path.realpath(path), (st.st_mtime_ns, st.st_size)
        hit = store().get(k)
        if hit and hit[0] == stamp:
            return hit[1]
        value = fn(path)
        store()[k] = (stamp, value)
        state["dirty"] = True
        return value
    wrapper.uncached = fn
    return wrapper


def _save(p, value):
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = f"{p}.{os.getpid()}"
        with open(tmp, "wb") as f:
            pickle.dump(value, f)
        os.replace(tmp, p)                            # atomic: parallel processes never read half a file
    except (OSError, pickle.PicklingError, TypeError):
        pass


def _prune(keep):
    """Older pickles of the same slot (the name up to the last hash) go when a new one is written."""
    import glob
    for old in glob.glob(glob.escape(keep.rsplit("_", 1)[0]) + "_*.pickle"):
        if old != keep and len(old) == len(keep):
            try:
                os.remove(old)
            except OSError:
                pass


# ── odoo-agent cache clean: ~/.cache/odoo-agent can grow past 1 GB ──
SLOT = re.compile(r"^checkout_.+_[0-9a-f]{8}_[0-9a-f]{16}\.pickle$")
FILE_STORE = re.compile(r"^(file_.+)_[0-9a-f]{16}\.pickle$")


def clean(base=None):
    """Stale pickles (older code / git states of the same slot, the unslotted ones of older versions, file stores of
    older code), indexes of an older format or of a checkout that is gone, and the free pages of every other index.
    -> (bytes before, bytes after). All of it is rebuilt on demand: nothing the user wrote is here."""
    from .index import vacuum_if_sparse
    base = base or BASE
    # another session or a detached VACUUM may remove a file while this runs: a gone file is skipped (it raised
    # FileNotFoundError into the panel's "Clean stale files")
    def stat(f, what):
        try:
            return what(os.path.join(base, f))
        except OSError:
            return 0

    def gone(path):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
    size = lambda: sum(stat(f, os.path.getsize) for f in os.listdir(base) if os.path.isfile(os.path.join(base, f)))
    if not os.path.isdir(base):
        return 0, 0
    before = size()
    names = sorted(os.listdir(base), key=lambda f: -stat(f, os.path.getmtime))   # newest first
    keep = set()
    for f in names:
        group = (f.rsplit("_", 1)[0] if SLOT.match(f) else "old:" + f if f.startswith("checkout_") and f.endswith(".pickle")
                 else FILE_STORE.match(f).group(1) if FILE_STORE.match(f) else None)
        if group is None:
            continue
        if group in keep or group.startswith("old:"):
            gone(os.path.join(base, f))
        else:
            keep.add(group)
    for f in names:
        p = os.path.join(base, f)
        if not f.endswith(".sqlite") or not os.path.exists(p):
            continue
        if _stale_index(p):
            # an older index format (rebuilt from scratch anyway) or a checkout that is gone (/tmp copies)
            for extra in ("", "-wal", "-shm", ".vacuumed"):
                gone(p + extra)
            gone(p[:-len(".sqlite")] + "-analogues.json")
        else:
            vacuum_if_sparse(p, wait=True)
    return before, size()


def _stale_index(path):
    import sqlite3
    from .index import FORMAT
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            fmt = (con.execute("select v from meta where k='format'").fetchone() or [""])[0]
            roots = [r for (r,) in con.execute("select root from roots")]
        finally:
            con.close()
    except sqlite3.Error:
        return False
    absolute = [r for r in roots if os.path.isabs(r)]
    return fmt != str(FORMAT) or bool(absolute) and not any(os.path.isdir(r) for r in absolute)


# by age: what is rebuilt on demand goes when unused for a while; the user's own things (private history, sync state,
# cards, config) and every database that is not a throwaway copy of the tool are never touched
AGES = {"index": 14, "cache": 14, "reports": 7, "tmp": 2, "js_copy": 1}
DAY = 86400


def _used(p):
    return max(os.path.getatime(p), os.path.getmtime(p))


def _size(p):
    if os.path.isfile(p):
        return os.path.getsize(p)
    return sum(os.path.getsize(os.path.join(r, f)) for r, _d, fs in os.walk(p) for f in fs
               if os.path.isfile(os.path.join(r, f)))


def tidy(base=None, dry=False, now=None, tmp=None, dbs=True):
    """Remove by age -> [(path, bytes)]: indexes unused for 14 days (with their -wal / -shm / analogues), other cache
    files after 14 days, reports and ui screenshots after 7, /tmp/odoo-agent-* after 2, the old browse folder, and
    the tool's own try_<pid>_* database copies (and filestores) whose run is gone, and the kept try_js_<hash> copy
    of `test --js` once unused for a day (its js_copies/<name>.json mark is the last use)."""
    import shutil
    import tempfile
    import time
    base, now = base or BASE, now or time.time()
    gone = []

    def drop(p):
        gone.append((p, _size(p)))
        if not dry:
            shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)

    if os.path.isdir(base):
        for f in os.listdir(base):
            p = os.path.join(base, f)
            if f.endswith(".sqlite"):
                parts = [p + x for x in ("-wal", "-shm", ".vacuumed")] + [p[:-len(".sqlite")] + "-analogues.json"]
                if now - max(_used(x) for x in [p] + [x for x in parts if os.path.exists(x)]) > AGES["index"] * DAY:
                    for x in [p] + [x for x in parts if os.path.exists(x)]:
                        drop(x)
            elif os.path.isfile(p) and not f.endswith((".sqlite-wal", ".sqlite-shm", ".vacuumed", "-analogues.json")) \
                    and now - _used(p) > AGES["cache"] * DAY:
                drop(p)
        if os.path.isdir(os.path.join(base, "browse")):                  # the browse command was removed
            drop(os.path.join(base, "browse"))
        marks = os.path.join(base, "history", "sessions")            # one empty mark per session, not the history
        for f in os.listdir(marks) if os.path.isdir(marks) else []:
            if now - os.path.getmtime(os.path.join(marks, f)) > AGES["cache"] * DAY:
                drop(os.path.join(marks, f))
        import glob
        # and the copies written where a snapped agent can read them (readable())
        for sub in [os.path.join(b, x) for b in [base, *glob.glob(os.path.expanduser("~/snap/*/common/odoo-agent"))]
                    for x in ("reports", os.path.join("ui", "shots"), "previews")]:
            for r, _d, fs in os.walk(sub):
                for f in fs:
                    if now - os.path.getmtime(os.path.join(r, f)) > AGES["reports"] * DAY:
                        drop(os.path.join(r, f))
    tmp = tmp or tempfile.gettempdir()
    for f in os.listdir(tmp):
        p = os.path.join(tmp, f)
        if f.startswith("odoo-agent") and os.path.exists(p) and now - os.path.getmtime(p) > AGES["tmp"] * DAY:
            drop(p)
    if not dbs:
        return gone
    from .cmd_try import FILESTORE, OWN_COPY, alive
    dbs = subprocess.run(["psql", "-d", "postgres", "-tAc", "select datname from pg_database where datname like 'try\\_%'"],
                         capture_output=True, text=True).stdout.split()
    stores = os.listdir(FILESTORE) if os.path.isdir(FILESTORE) else []
    for name in sorted(set(dbs) | {d for d in stores if d.startswith("try_")}):
        m = OWN_COPY.match(name)                                       # the tool's own copies, of a run that is gone
        mark = os.path.join(base, "js_copies", name + ".json")
        if re.match(r"try_js_[0-9a-f]{8}$", name):                    # test --js keeps it between calls: unused a day
            if os.path.exists(mark) and now - os.path.getmtime(mark) <= AGES["js_copy"] * DAY:
                continue
        elif not m or alive(int(m.group(1))):
            continue
        busy = subprocess.run(["psql", "-d", "postgres", "-tAc", f"select count(*) from pg_stat_activity where datname = '{name}'"],
                              capture_output=True, text=True).stdout.strip()
        if busy not in ("", "0"):
            continue
        gone.append((f"database {name}", 0))
        if not dry and name in dbs:
            subprocess.run(["dropdb", "--if-exists", name], capture_output=True)
        if os.path.isdir(os.path.join(FILESTORE, name)):
            drop(os.path.join(FILESTORE, name))
        if os.path.exists(mark):
            drop(mark)
    return gone


def daily(base=None, spawn=True):
    """Once a day (the first agent session of the day): tidy in the background, the session never waits."""
    import time
    base = base or BASE
    stamp = os.path.join(base, "tidy.stamp")
    try:
        if os.path.exists(stamp) and time.time() - os.path.getmtime(stamp) < DAY:
            return False
        os.makedirs(base, exist_ok=True)
        open(stamp, "w").close()
    except OSError:
        return False
    if not spawn:
        return True
    tool = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "odoo-agent")
    subprocess.Popen([sys.executable, tool, "cache", "clean", "--quiet"], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return True


def cache_command(args):
    if args[:1] != ["clean"]:
        print("usage: odoo-agent cache clean [--dry-run]   stale and unused cache (indexes unused 14 days, reports\n"
              "       older than 7 days, /tmp state after 2, leftover try_* copies of runs that are gone); it also runs\n"
              "       by itself once a day. Nothing the user wrote and no other database is touched.", file=sys.stderr)
        return 2
    dry, quiet = "--dry-run" in args, "--quiet" in args
    gone = tidy(dry=dry)
    before, after = (0, 0) if dry else clean()
    if not quiet:
        freed = sum(n for _p, n in gone)
        print(("would remove" if dry else "removed") + f" {len(gone)} item(s), {freed / 1e6:.0f} MB"
              + "".join(f"\n  {p}" for p, _n in gone[:40]) + (f"\n  ... {len(gone) - 40} more" if len(gone) > 40 else ""))
        if not dry:
            print(f"{BASE}: {before / 1e6:.0f} MB -> {after / 1e6:.0f} MB")
    return 0


if __name__ == "__main__":
    import tempfile
    import time
    calls = []

    @file_memo
    def size(path):
        calls.append(path)
        return len(open(path).read())

    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write("a = 1\n")
    try:
        assert size(f.name) == 6 and size(f.name) == 6 and len(calls) == 1
        time.sleep(0.01)
        open(f.name, "w").write("a = 12\n")            # new content: new key, recomputed
        assert size(f.name) == 7 and len(calls) == 2
    finally:
        os.remove(f.name)
    assert checkout_key("/nonexistent") is None
    print("ok")
