"""Portal checks: a My Account card that can never show, an empty list shown to the customer (a search filtering
through a model portal users cannot read), an override of a portal method Odoo 20 no longer calls. Facts come from the
checkout (portal_entry.py, the parent controller file)."""
import ast
import os
import re

from .types import Types
from .verify_access import PORTAL, PUBLIC, _access, _can


def _read(p):
    try:
        return open(p, encoding="utf-8", errors="ignore").read()
    except OSError:
        return ""


def _module_py(moddir):
    return "\n".join(_read(os.path.join(r, f)) for r, _d, fs in os.walk(moddir) for f in fs if f.endswith(".py"))


def _dep_counts(ix, moddir, key):
    """A module this one depends on (directly or not) computes the counter in its controllers (account_payment's
    'Invoices to pay' card: account/controllers/portal.py fills overdue_invoice_count)."""
    import json
    try:
        mods = {n: (p, json.loads(d or "[]")) for n, p, d in ix.q("select name, path, depends from modules")}
    except Exception:  # noqa: BLE001  (no index: keep the finding)
        return False
    todo, seen = list(mods.get(os.path.basename(moddir), ("", []))[1]), set()
    while todo:
        m = todo.pop()
        if m in seen or m not in mods:
            continue
        seen.add(m)
        todo += mods[m][1]
        d = os.path.join(mods[m][0], "controllers")
        if os.path.isdir(d) and any(re.search(rf"['\"]{re.escape(key)}['\"]", _read(os.path.join(d, f)))
                                    for f in os.listdir(d) if f.endswith(".py")):
            return True
    return False


def check_portal_cards(ix, lines, added, moddir):
    """portal.entry records (20): a card with no counter and no is_config_card never shows unless the module overrides
    portal.entry._filter_visible_portal_cards; a counter no Python code of the module computes stays at 0 (hidden)."""
    if "_filter_visible_portal_cards" not in _read(os.path.join(ix.src, "addons", "portal", "models", "portal_entry.py")):
        return []
    text, out, py = "\n".join(lines), [], None
    for m in re.finditer(r"<record\b[^>]*model=[\"']portal\.entry[\"'][^>]*>(.*?)</record>", text, re.S):
        ln = text.count("\n", 0, m.start()) + 1
        if ln not in added:
            continue
        body, py = m.group(1), py if py is not None else _module_py(moddir)
        counter = re.search(r"name=[\"']placeholder_count[\"'][^>]*>\s*([\w.]+)\s*<", body)
        config = re.search(r"name=[\"']is_config_card[\"'][^>]*(?:eval=[\"']True|>\s*(?:1|True)\s*<)", body)
        if not counter and not config and "_filter_visible_portal_cards" not in py:
            out.append((ln, "ERROR", "portal-card", "this My Account card has no placeholder_count and is not a config "
                        "card, so Odoo 20 never shows it (portal_entry.py: only config cards, cards with a count, or what "
                        "_filter_visible_portal_cards adds are visible): customers never find the page. Give it a counter "
                        "(placeholder_count + _prepare_portal_counter_values), is_config_card=True, or override "
                        "_filter_visible_portal_cards like portal_discuss/models/portal_entry.py"))
        elif counter and counter.group(1) not in py and not _dep_counts(ix, moddir, counter.group(1)):
            out.append((ln, "ERROR", "portal-card", f"placeholder_count {counter.group(1)!r} is never computed by the "
                        "module (no _prepare_portal_counter_values branch for it): the count stays 0 and the card stays "
                        "hidden. Return (model, domain, 'read') for it in your CustomerPortal._prepare_portal_counter_values"))
    return out


def _parent_methods(ix, tree, text):
    """{class name: methods its parent controller defines} for classes inheriting a class imported from
    odoo.addons.<mod>.controllers.<file> (read from that file in the checkout)."""
    imports = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("odoo.addons.") and ".controllers." in (n.module or ""):
            path = os.path.join(ix.src, "addons", *n.module.split(".")[2:]) + ".py"
            if not os.path.isfile(path):
                path = os.path.join(ix.src, "odoo", "addons", *n.module.split(".")[2:]) + ".py"
            for a in n.names:
                imports[a.asname or a.name] = path
        # `from odoo.addons.portal.controllers import portal` + class X(portal.CustomerPortal)
        elif isinstance(n, ast.ImportFrom) and (n.module or "").startswith("odoo.addons.") and n.module.endswith(".controllers"):
            for a in n.names:
                for root in (os.path.join(ix.src, "addons"), os.path.join(ix.src, "odoo", "addons")):
                    path = os.path.join(root, *n.module.split(".")[2:], a.name + ".py")
                    if os.path.isfile(path):
                        imports[(a.asname or a.name) + ".*"] = path
    out = {}
    for c in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        for b in c.bases:
            name = ast.get_source_segment(text, b) or ""
            name = name if name in imports else name.split(".")[0] + ".*" if "." in name else name
            if name in imports and os.path.isfile(imports[name]):
                out[c.name] = set(re.findall(r"^\s+def\s+(\w+)\(", _read(imports[name]), re.M))
    return out


@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo      # per edit = a new process (speed)
def _core_controller_defines(src, name):
    """Some core controller defines this method (parents inherit across files and modules)."""
    import subprocess
    dirs = [os.path.join(src, d) for d in os.listdir(src) if d in ("odoo", "addons") or d.startswith("enterprise")]
    r = subprocess.run(["grep", "-rlE", "--include=*.py", rf"^\s+def {re.escape(name)}\(", *dirs], capture_output=True, text=True)
    return any("/controllers/" in f for f in r.stdout.split())


def check_portal_overrides(ix, lines, added):
    """A private method in a controller that extends a core one, which that core controller does not define: Odoo never
    calls it (_prepare_home_portal_values, gone in 20: the card counter is never computed)."""
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    parents, out = _parent_methods(ix, tree, text), []
    for c in (n for n in tree.body if isinstance(n, ast.ClassDef) and n.name in parents):
        calls = set(re.findall(r"self\.(\w+)\(", ast.get_source_segment(text, c) or ""))
        for f in c.body:
            if not (isinstance(f, ast.FunctionDef) and f.name.startswith("_") and not f.name.startswith("__")
                    and f.lineno in added and "super()" in (ast.get_source_segment(text, f) or "")):
                continue
            if f.name not in parents[c.name] and f.name not in calls and not _core_controller_defines(ix.src, f.name):
                out.append((f.lineno, "ERROR", "portal-override", f"{f.name} overrides a method the parent controller does "
                            "not have in this Odoo version: Odoo never calls it (and super() fails if it ever runs). "
                            "Look up the method core uses now (portal: _prepare_portal_counter_values for card counts)"))
    return out


def _related_models(ix, types, model, field, depth=0):
    """Models a (related) field reads through: tracking on product.product -> product.template."""
    from .cmd_where import member_hits
    if depth > 3:
        return []
    hits = member_hits(ix, model, field)[0]
    code = " ".join(h.get("code") or "" for h in hits)
    rel = re.search(r"related\s*=\s*['\"]([\w.]+)['\"]", code)
    # a field the model only has through _inherits (product.product.tracking lives on product.template): reading it
    # reads the delegated model
    definers = {h["model"] for h in hits if h.get("kind") != "method"} - {"base", "BaseModel"}
    out, cur = sorted(definers) if definers and model not in definers else [], model
    for step in (rel.group(1).split(".")[:-1] if rel else []):
        cur = types.comodel(cur, step)
        if not cur:
            break
        out.append(cur)
    return out


def check_portal_search(ix, lines, added, moddir):
    """A search in a customer controller (a class extending CustomerPortal / with /my routes) without sudo, whose domain
    reads a model portal users cannot read: the customer gets an empty list, no error (stock.lot filtered on
    product_id.tracking, a related field of product.template: no serial shown)."""
    text = "\n".join(lines)
    if "/my" not in text and "CustomerPortal" not in text:
        return []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    acc, types, out = _access(ix, moddir), Types(ix), []
    groups = {PORTAL, PUBLIC}
    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr in ("search", "search_count", "search_read", "search_fetch") and call.lineno in added
                and call.args and isinstance(call.args[0], ast.List)):
            continue
        recv = ast.get_source_segment(text, call.func.value) or ""
        m = re.fullmatch(r"request\.env\[\s*['\"]([\w.]+)['\"]\s*\]", recv)
        if not m:
            continue                                         # sudo(), another receiver: not the customer's search
        for leaf in call.args[0].elts:
            if not (isinstance(leaf, ast.Tuple) and leaf.elts and isinstance(leaf.elts[0], ast.Constant)
                    and isinstance(leaf.elts[0].value, str)):
                continue
            path, cur, blocked = leaf.elts[0].value, m.group(1), None
            steps = path.split(".")
            for k, step in enumerate(steps):
                seen = [types.comodel(cur, step)] if k < len(steps) - 1 else []
                seen = [x for x in seen if x] + _related_models(ix, types, cur, step)
                blocked = next((x for x in seen if not _can(acc, x, groups, "r")), None)
                if blocked or k == len(steps) - 1:
                    break
                cur = seen[0] if seen else None
                if not cur:
                    break
            if blocked:
                out.append((call.lineno, "ERROR", "portal-search", f"this customer search filters on {path!r}, which "
                            f"reads {blocked}: portal users cannot read {blocked}, so the search silently returns nothing "
                            "for every customer. Filter on a stored field of the record itself, or search with sudo() "
                            "after limiting the domain to the customer's own records"))
    return out


# ── upload-list: a route reads several uploaded files from its parameters. Odoo merges httprequest.files into the
# route's kwargs as a plain dict (get_http_params: {**args, **form, **files}), which keeps only the FIRST file per
# name: the parameter is ONE FileStorage, and `for photo in attachments` walks its bytes (a 20 build's portal photo
# upload crashed on .mimetype; its tests never posted a file). Core reads them with httprequest.files.getlist ──
FILE_USE = re.compile(r"\.(read|mimetype|filename|content_type|save|stream)\b")


def _merges_files(src):
    for rel in (("odoo", "http", "requestlib.py"), ("odoo", "http.py")):
        t = _read(os.path.join(src, *rel))
        m = re.search(r"def get_http_params\(self\)[\s\S]{0,600}?\*\*self\.httprequest\.files", t)
        if m:
            return os.path.join(*rel)
    return ""


def check_upload_list(ix, lines, added):
    text = "\n".join(lines)
    if "route" not in text or "for " not in text:
        return []
    cite = _merges_files(ix.src)
    if not cite:
        return []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef) or not any("route" in ast.unparse(d) for d in fn.decorator_list):
            continue
        params = {a.arg for a in fn.args.args + fn.args.kwonlyargs}
        kw = fn.args.kwarg.arg if fn.args.kwarg else None
        for loop in (n for n in ast.walk(fn) if isinstance(n, ast.For) and n.lineno in added):
            it = loop.iter
            name = it.id if isinstance(it, ast.Name) and it.id in params else None
            if not name and kw and isinstance(it, ast.Call) and isinstance(it.func, ast.Attribute) and it.func.attr == "get" \
                    and isinstance(it.func.value, ast.Name) and it.func.value.id == kw and it.args \
                    and isinstance(it.args[0], ast.Constant):
                name = it.args[0].value
            var = loop.target.id if isinstance(loop.target, ast.Name) else None
            if not (name and var):
                continue
            body = "\n".join(ast.unparse(s) for s in loop.body)
            if re.search(rf"\b{re.escape(var)}{FILE_USE.pattern}", body):
                out.append((loop.lineno, "ERROR", "upload-list", f"'{name}' comes into the route as ONE uploaded file, the "
                            f"first one: Odoo merges the request's files into the route's parameters as a plain dict "
                            f"({cite} get_http_params), so this loop walks that file's bytes, not the files, and "
                            f"{var}.{FILE_USE.search(body).group(1)} fails. Read every file with "
                            f"request.httprequest.files.getlist('{name}')"))
    return out
