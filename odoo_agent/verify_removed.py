"""A field name that existed in the previous Odoo version and that NO model defines in this checkout, read on an
object whose type the other checks cannot tell (`self.env.ref(group_xmlid).users` crashes a reminder job on 20,
`photo.datas` breaks a PDF). Data-driven: the old names come from the previous version's checkout
next to this one, the current names from the index, so a future rename is caught the same way."""
import ast
import json
import os
import re
import subprocess

from .verify_module import _module_defs, _module_py_text


def _release(src):
    m = re.search(r"version_info\s*=\s*\((\d+)", open(os.path.join(src, "odoo", "release.py"), errors="ignore").read()) \
        if os.path.isfile(os.path.join(src, "odoo", "release.py")) else None
    return int(m.group(1)) if m else None


def older_checkouts(src):
    """Checkouts of older versions beside this one (odoo17..19 next to odoo20): an agent writes from memory of
    any of them (res.groups users was gone already in 19)."""
    cur = _release(src)
    parent = os.path.dirname(src.rstrip("/"))
    # only siblings named like a version checkout (odoo17 .. odoo19): a test's checkout in /tmp/tmpXXXX took
    # another parallel test's fake older checkout (/tmp/tmpYYYY) as 'the previous version' (flaky suite)
    return [p for p in (os.path.join(parent, d) for d in sorted(os.listdir(parent)) if cur and re.match(r"odoo\d+$", d))
            if p != src.rstrip("/") and os.path.isdir(os.path.join(p, "odoo")) and (_release(p) or 99) < cur]


@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo      # per edit = a new process (speed)
def field_names(src):
    """Every field name a checkout defines (odoo, addons, enterprise), cached on disk per checkout."""
    cache = os.path.join(os.environ.get("ODOO_AGENT_CACHE") or os.path.expanduser("~/.cache/odoo-agent"),
                         "field_names_" + re.sub(r"\W", "_", src.rstrip("/")) + ".json")
    try:
        if os.path.getmtime(cache) > os.path.getmtime(os.path.join(src, "odoo", "release.py")):
            return set(json.load(open(cache)))
    except (OSError, ValueError):
        pass
    dirs = [os.path.join(src, d) for d in os.listdir(src) if d in ("odoo", "addons") or d.startswith("enterprise")]
    r = subprocess.run(["grep", "-rhoE", "--include=*.py", r"^\s+[a-z_][a-z0-9_]*\s*=\s*fields\.[A-Z]\w+", *dirs],
                       capture_output=True, text=True)
    names = sorted({ln.split("=")[0].strip() for ln in r.stdout.splitlines()})
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    json.dump(names, open(cache, "w"))
    return set(names)


def removed_names(ix):
    """Field names some older version defined and nothing in this checkout defines (field, method or attribute).
    Once per index (a run checks many files; each call re-read and re-joined about 100k names)."""
    if "_removed_names" in ix.__dict__:
        return ix.__dict__["_removed_names"]
    old = set().union(*[field_names(p) for p in older_checkouts(ix.src)]) if older_checkouts(ix.src) else set()
    if not old:
        return set()
    now = field_names(ix.src) | {n for (n,) in ix.q("select distinct name from members")} \
        | {n for (n,) in ix.q("select distinct name from pydefs where kind not in ('function', 'class')")}
    ix.__dict__["_removed_names"] = {n for n in old - now if len(n) > 3}
    return ix.__dict__["_removed_names"]


def _stored_attrs(trees):
    """Attribute names assigned (`x.name = ...`, `a.x, a.y = ...`) in these parsed trees or source texts."""
    out = set()
    for t in trees:
        try:
            t = ast.parse(t) if isinstance(t, str) else t
        except (SyntaxError, ValueError):
            continue
        out |= {n.attr for n in ast.walk(t) if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store)}
    return out


def check_removed_names(ix, lines, added, moddir, vfs, path=""):
    if re.search(r"/(migrations|upgrades)/", path):     # a migration reads the old schema on purpose
        return []
    gone = removed_names(ix)
    if not gone:
        return []
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    text, own, out, seen = "\n".join(lines), None, [], set()
    # names bound to imported modules (itertools.cycle, `from odoo.tests import common` then common.users) are no records
    mods = {(a.asname or a.name).split(".")[0] for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
            for a in n.names}
    # `self` in a class that is no model (a TestCase: no _name / _inherit) is not a record; its
    # attributes come from setUpClass, also in another module's test base (odoo20 mrp/tests/test_order.py:1373
    # self.scrap_location, set by odoo.addons.stock.tests.common)
    plain = [(c.lineno, c.end_lineno or c.lineno) for c in ast.walk(tree) if isinstance(c, ast.ClassDef) and not any(
        isinstance(s, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ("_name", "_inherit") for t in s.targets)
        for s in c.body)]
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Attribute) and node.attr in gone and node.lineno in added) or (node.lineno, node.attr) in seen:
            continue
        if isinstance(node.value, ast.Name) and node.value.id in ("self", "cls") and any(a <= node.lineno <= b for a, b in plain):
            continue
        root = node.value
        while isinstance(root, ast.Attribute):
            root = root.value
        if isinstance(root, ast.Name) and root.id in mods and root.id not in ("self", "cls"):
            continue
        # in a TestCase a local bound from the test's own helpers / lists is no record either, the same as self.<x>:
        # bus/tests/common.py `for ws in self._websockets: if ws.connected` (a websocket-client object)
        if isinstance(root, ast.Name) and any(a <= node.lineno <= b for a, b in plain) and _from_test_self(tree, node, root.id):
            continue
        # attributes the module assigns, also in a tuple or in another file (odoo20 sale/tests/
        # test_product_attribute_value.py:30 `cls.product_template, cls.archived_template = ...`; stock/tests/common.py
        # :141 `cls.scrap_location = ...` read in test_move.py:4722): false ERRORs on every later self.<name>
        own = _module_defs(moddir, vfs) | set(re.findall(r"^\s+(\w+)\s*=\s*fields\.", text, re.M)) \
            | _stored_attrs([tree] + [t for p, t in _module_py_text(moddir, vfs) if re.search(r"\.\w+\s*[,=]", t)]) \
            if own is None else own
        if node.attr in own or re.search(rf"\.{re.escape(node.attr)}\s*=[^=]", text):
            continue                                     # the module defines or assigns it itself (cls.users = ...)
        # the read is guarded by a field-exists test: `'f' in rec and rec.f` / hasattr(rec, 'f') (odoo19 mrp_mps
        # 'is_subcontracting_location' in move.location_dest_id: the field comes with an optional module)
        if re.search(rf"""['"]{re.escape(node.attr)}['"]\s+in\s+[\w.]|hasattr\([^,()]+,\s*['"]{re.escape(node.attr)}['"]""", text):
            continue
        seen.add((node.lineno, node.attr))
        recv = ast.get_source_segment(text, node.value) or ""
        record_like = bool(re.search(r"\benv\b|^self\b|^rec\b|^record", recv))
        out.append((node.lineno, "ERROR" if record_like else "WARN", "api",
                    f"{recv[-40:]}.{node.attr}: no model in this Odoo version has a field '{node.attr}' any more (an older version had it): "
                    "AttributeError when this runs. Look it up: odoo-agent where --grep "
                    f"\"{node.attr[:-1] if node.attr.endswith('s') else node.attr}\" (e.g. res.groups users became user_ids, "
                    "ir.attachment datas became raw)"))
    return out


def _from_test_self(tree, node, name):
    """every binding of name in the function around node is `name = self.<x>...` / `for name in self.<x>` with no
    env in the chain (a test helper's return value or list, not a record of the database)."""
    fns = [f for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
           and f.lineno <= node.lineno <= (f.end_lineno or f.lineno)]
    if not fns:
        return False
    fn = fns[-1]
    vals = [a.value for a in ast.walk(fn) if isinstance(a, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == name for t in a.targets)] \
        + [f.iter for f in ast.walk(fn) if isinstance(f, ast.For) and isinstance(f.target, ast.Name) and f.target.id == name]

    def from_self(v):
        src = ast.unparse(v)
        while isinstance(v, (ast.Call, ast.Attribute, ast.Subscript)):
            v = v.func if isinstance(v, ast.Call) else v.value
        return isinstance(v, ast.Name) and v.id == "self" and not re.search(r"\benv\b|\bbrowse\(|\bsearch|\bcreate\(|\bref\(", src)
    return bool(vals) and all(from_self(v) for v in vals)


def _namedtuple_fields(moddir, vfs):
    """attribute names of the namedtuples the module's python builds (l10n_mx_xml_polizas: Key = namedtuple('Key',
    ['date', 'journal_name', 'name']) handed to the template as move_key)."""
    out = set()
    for _p, t in _module_py_text(moddir, vfs):
        for m in re.finditer(r"namedtuple\(\s*['\"]\w+['\"]\s*,\s*(\[[^\]]*\]|\([^)]*\)|['\"][^'\"]*['\"])", t):
            out |= set(re.findall(r"\w+", m.group(1)))
    return out


NOT_EXPR = {"t-call", "t-call-assets", "t-snippet-call", "t-name", "t-inherit", "t-inherit-mode", "t-ref", "t-as", "t-set",
            "t-translation"}


def check_removed_names_xml(ix, lines, added, moddir, vfs, path=""):
    """The same, in QWeb expressions (t-* attribute values and {{ }}): photo.datas in a report
    (Odoo 20 ir.attachment has raw only) makes every record with photos fail to print; the .py check never sees it.
    Server templates only: an OWL template (static/) reads JS objects, not records (odoo20 stock/static/
    src/allocation_report/out_line/out_line.xml:26 this.favorite, hr_holidays leave_stats.xml:22 gave false ERRORs)."""
    gone = removed_names(ix)
    if not gone or "/static/" in path:
        return []
    own, out = None, []
    for no in sorted(added):
        line = lines[no - 1] if 0 < no <= len(lines) else ""
        # a template / xml id is not a field read: t-call="mod.name", and quoted strings in an expression
        # (odoo18 website_sale/views/templates.xml:1376 is_view_active('website_sale.product_tags') gave a false ERROR)
        # a t-attf-* value is text: only its {{ }} / #{ } parts are expressions (t-attf-src="/web/image?model=res.users")
        exprs = [re.sub(r"'[^']*'|\"[^\"]*\"", "''", e) for e in
                 [v for k, v in re.findall(r'\b(t-[\w-]+)="([^"]*)"', line) if k not in NOT_EXPR and not k.startswith("t-attf-")]
                 + re.findall(r"{{(.*?)}}", line) + re.findall(r"#{(.*?)}", line)]
        for recv, attr in {(r, a) for e in exprs for r, a in re.findall(r"\b([a-z_]\w*)\.([a-z_]\w*)\b", e)}:
            own = _module_defs(moddir, vfs) | _namedtuple_fields(moddir, vfs) if own is None and attr in gone else own
            if attr in gone and attr not in own:
                out.append((no, "ERROR", "api",
                            f"{recv}.{attr} in a template: no model in this Odoo version has a field '{attr}' any more "
                            "(an older version had it): the page / report fails to render. Look it up: odoo-agent "
                            f"where --grep \"{attr[:-1] if attr.endswith('s') else attr}\" (e.g. ir.attachment datas "
                            "became raw, res.groups users became user_ids)"))
    return out
