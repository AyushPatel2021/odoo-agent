"""Access checks for NEW modules, from the access rules of THIS checkout and of the module:

  portal-access  a portal page reads a record the portal user cannot read (claim.lot_id.name with no portal rule on
                 stock.lot): customers get 403 Access Denied on their own claims list
  button-access  a group may read a model but not write it, yet a button it can see writes that model: AccessError
                 for that group (salespeople cannot start a call)
"""
import ast
import csv
import functools
import io
import os
import re

from .types import Types

PORTAL, PUBLIC = "base.group_portal", "base.group_public"
# 20: base.group_everyone is implied by portal, public and internal users (base_groups.xml implied_by_ids): its rows
# (mail's discuss.channel member rule) are portal / public rows too
EVERYONE = "base.group_everyone"
# records whose access follows their parent record (ir.attachment checks res_model / res_id), not their own rules
# ponytail: a fixed list; read the overrides of check_access from the source if more such models matter
FOLLOWS_PARENT = {"ir.attachment", "mail.message", "mail.followers", "rating.rating"}


def test_module(moddir):
    """Odoo's own test modules (test_*, category Hidden/Tests): installed only by the test runner, no real users."""
    try:
        return os.path.basename(moddir.rstrip(os.sep)).startswith("test_") or \
            "Hidden/Tests" in open(os.path.join(moddir, "__manifest__.py"), encoding="utf-8").read()
    except OSError:
        return False


def _writes_all_sudo(moddir, vfs, model):
    """True when the module's own class of `model` writes its records, and every write runs as superuser
    (`self.sudo().write(...)`, records from `self.sudo().search(...)`, `self = self.sudo()`): create-only rights
    are then a decision (a proposal the user may not change; approval writes with sudo), not a trap."""
    sites = _write_sites(moddir, vfs, model)
    return bool(sites) and all(sites)


def _write_sites(moddir, vfs, model):
    """[True when it runs as superuser] for every write of `model`'s records in the module's own class of it."""
    from .verify_module import _class_models, _module_py_text
    sites = []
    for _p, t in _module_py_text(moddir, vfs):
        try:
            tree = ast.parse(t)
        except SyntaxError:
            continue
        for cls, m in _class_models(tree):
            if m != model:
                continue
            for fn in (n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name not in ("create", "write")):
                body = ast.get_source_segment(t, fn) or ""
                su = {a.targets[0].id for a in ast.walk(fn) if isinstance(a, ast.Assign) and len(a.targets) == 1
                      and isinstance(a.targets[0], ast.Name) and ".sudo()" in ast.unparse(a.value)}
                for c in ast.walk(fn):
                    recv = None
                    if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == "write":
                        recv = c.func.value
                    elif isinstance(c, ast.Assign) and any(isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name)
                                                           and x.value.id in ("self", "rec", "record") for x in c.targets):
                        recv = next(x.value for x in c.targets if isinstance(x, ast.Attribute))
                    if recv is None:
                        continue
                    text = ast.unparse(recv)
                    sites.append(".sudo()" in text or text.split(".")[0] in su or "self = self.sudo()" in body)
    return sites

def _rows(text, models):
    """[(model, group, ops)] from one access CSV, ir.access.csv (20: model, group_id/id, operation) or
    ir.model.access.csv (model_id:id, group_id:id, perm_read ...). models None: a model by xid comes back as '?<xid>'."""
    out = []
    rows = list(csv.DictReader(io.StringIO(text)))
    for r in rows:
        r = {k.strip(): v.strip() for k, v in r.items() if isinstance(k, str) and isinstance(v, str)}   # extra cells: a list
        model = r.get("model_id") or ""
        if not model:
            xid = (r.get("model_id:id") or r.get("model_id/id") or "").split(".")[-1]
            xid = xid[6:] if xid.startswith("model_") else xid
            model = models.get(xid, "") if models is not None else xid and "?" + xid
        group = r.get("group_id/id") or r.get("group_id:id") or r.get("group_id") or ""
        if "operation" in r:
            ops = r["operation"]
        else:
            ops = "".join(c for c, k in (("c", "perm_create"), ("r", "perm_read"), ("u", "perm_write"), ("d", "perm_unlink"))
                          if r.get(k) == "1")
        if model and (group or "operation" not in r):   # 20 ir.access: no group = a restriction (kind), never a grant
            out.append((model, group, ops))
    return out


@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo      # 0.85 s per edit without the cache
def access_files(src):
    """Every access CSV of the checkout (core + enterprise)."""
    out = []
    for d in [os.path.join(src, x) for x in os.listdir(src) if x in ("odoo", "addons") or x.startswith("enterprise")]:
        for root, _dirs, files in os.walk(d):
            out += [os.path.join(root, f) for f in files if f in ("ir.access.csv", "ir.model.access.csv")]
    return tuple(out)


def _access(ix, moddir):
    """{model: [(group, ops)]} for this checkout + the module (cached per checkout)."""
    key = ix.src
    if key not in _ACCESS:
        models = {m.replace(".", "_"): m for (m,) in ix.q("select distinct model from classes where model is not null")}
        acc = {}
        for mod, model, group, ops in _core_rows(ix.src):
            model = models.get(model[1:], "") if model.startswith("?") else model
            if model:
                acc.setdefault(model, []).append((group if "." in group or not group else f"{mod}.{group}", ops, mod))
        _ACCESS[key] = (acc, models)
    acc, models = _ACCESS[key]
    mod = os.path.basename(moddir)
    # only rules of modules that will be installed: this module's depends closure
    try:
        deps = ast.literal_eval(open(os.path.join(moddir, "__manifest__.py"), encoding="utf-8").read()).get("depends", [])
    except (OSError, ValueError, SyntaxError):
        deps = []
    installed, todo = set(), list(deps) + ["base"]
    while todo:
        m = todo.pop()
        if m not in installed:
            installed.add(m)
            todo += ix.depends.get(m, [])
    acc = {k: [(g, o) for g, o, m in v if m in installed] for k, v in acc.items()}
    for f in ("ir.access.csv", "ir.model.access.csv"):
        p = os.path.join(moddir, "security", f)
        if os.path.isfile(p):
            for model, group, ops in _rows(open(p, encoding="utf-8", errors="ignore").read(), models):
                acc.setdefault(model, []).append((group if "." in group or not group else f"{mod}.{group}", ops))
    return acc


_ACCESS = {}


@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo      # 0.1 s per edit without the cache
def _core_rows(src):
    """[(module, model or '?<xid>', group, ops)] of every access CSV of the checkout."""
    return [(f.split(os.sep)[-3],) + r for f in access_files(src)
            for r in _rows(open(f, encoding="utf-8", errors="ignore").read(), None)]


def _module_rows(moddir):
    """{model: [(group, ops)]} of the module's own access file only."""
    mod, acc = os.path.basename(moddir), {}
    for f in ("ir.access.csv", "ir.model.access.csv"):
        p = os.path.join(moddir, "security", f)
        if os.path.isfile(p):
            for model, group, ops in _rows(open(p, encoding="utf-8", errors="ignore").read(), {}):
                acc.setdefault(model, []).append((group if "." in group or not group else f"{mod}.{group}", ops))
    return acc


def _can(acc, model, groups, op):
    """Some rule gives one of `groups` (or everyone: no group) the operation on `model`."""
    return any(op in ops and (not g or g in groups) for g, ops in acc.get(model, []))


# ── portal pages ──────────────────────────────────────────────────────────────
def _render_vars(moddir, tmpl_id):
    """{template variable: (model, sudo)} from every request.render('<mod>.<tmpl_id>', {...}) of the module's
    controllers: the variable's value traced to request.env['x'] (with or without .sudo())."""
    out = {}
    cdir = os.path.join(moddir, "controllers")
    for root, _d, files in os.walk(cdir if os.path.isdir(cdir) else moddir):
        for f in files:
            if not f.endswith(".py"):
                continue
            text = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
            try:
                tree = ast.parse(text)
            except SyntaxError:
                continue
            funcs = {fn.name: fn for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)}

            def model_of(expr_src, fn_src, depth=0):
                """(model, sudo) of a record expression inside a function, following local assignments / helpers."""
                m = re.search(r"env\[\s*['\"]([\w.]+)['\"]\s*\]((?:\.\w+\([^()]*\))*)", expr_src)
                if m:
                    return m.group(1), "sudo(" in m.group(2) or "sudo(" in expr_src
                name = re.match(r"\s*(\w+)", expr_src)
                if not name or depth > 3:
                    return None
                a = re.search(rf"^\s*{re.escape(name.group(1))}\s*=\s*(.+)$", fn_src, re.M)
                if a:
                    r = model_of(a.group(1), fn_src, depth + 1)
                    return (r[0], r[1] or "sudo(" in expr_src) if r else None
                h = re.match(r"\s*self\.(\w+)\(", expr_src)
                if h and h.group(1) in funcs:
                    ret = [ast.get_source_segment(text, n.value) or "" for n in ast.walk(funcs[h.group(1)])
                           if isinstance(n, ast.Return) and n.value is not None]
                    for rv in ret:
                        r = model_of(rv, ast.get_source_segment(text, funcs[h.group(1)]) or "", depth + 1)
                        if r:
                            return r
                return None

            for fn in funcs.values():
                fsrc = ast.get_source_segment(text, fn) or ""
                for call in (n for n in ast.walk(fn) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "render"
                             and n.args and isinstance(n.args[0], ast.Constant)):
                    if str(call.args[0].value).split(".")[-1] != tmpl_id or len(call.args) < 2:
                        continue
                    arg, pairs = call.args[1], []
                    if isinstance(arg, ast.Dict):
                        pairs = list(zip(arg.keys, arg.values))
                    elif isinstance(arg, ast.Name):           # values = {...}; values.update({...}); values['k'] = v
                        for n in ast.walk(fn):
                            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Dict) and any(
                                    getattr(t, "id", "") == arg.id for t in n.targets):
                                pairs += list(zip(n.value.keys, n.value.values))
                            elif isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "update" \
                                    and getattr(n.func.value, "id", "") == arg.id and n.args and isinstance(n.args[0], ast.Dict):
                                pairs += list(zip(n.args[0].keys, n.args[0].values))
                            elif isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Subscript) \
                                    and getattr(n.targets[0].value, "id", "") == arg.id:
                                pairs.append((n.targets[0].slice, n.value))
                    for k, v in pairs:
                        if isinstance(k, ast.Constant):
                            r = model_of(ast.get_source_segment(text, v) or "", fsrc)
                            if r:
                                out[k.value] = r
    return out


EXPR_ATTRS = re.compile(r'\s(t-(?:out|esc|field|raw|if|elif|value|att-[\w-]+|attf-[\w-]+))="([^"]*)"')


def check_portal_templates(ix, path, lines, added, moddir):
    """A customer page (a template under portal.* layout / a /my route) that reads a related record the portal user
    has no read rule for: the page answers 403 for every customer."""
    text = "\n".join(lines)
    if "portal" not in text:
        return []
    from .verify_flow import _module_field_defs
    acc, types, out, seen = _access(ix, moddir), Types(ix), [], set()
    mdefs = _module_field_defs(moddir, {})

    def comodel(model, name):
        """the module's own field definitions first (its models are not in the Odoo index), then the index"""
        d = mdefs.get((model, name))
        if d:
            m = re.search(r"fields\.(?:Many2one|One2many|Many2many)\(\s*(?:comodel_name\s*=\s*)?['\"]([\w.]+)['\"]", d)
            return m.group(1) if m else None
        return types.comodel(model, name)
    groups = {PORTAL, PUBLIC, EVERYONE}
    tmpl, scope = None, {}
    for ln, line in enumerate(lines, 1):
        t = re.search(r'<template\s+[^>]*id="([\w.]+)"', line)
        if t:
            tmpl = t.group(1).split(".")[-1]
            scope = {k: v for k, v in _render_vars(moddir, tmpl).items()}
        if not scope:
            continue
        fe = re.search(r't-foreach="(\w+)"[^>]*t-as="(\w+)"', line)
        if fe and fe.group(1) in scope:
            scope[fe.group(2)] = scope[fe.group(1)]
        if ln not in added:
            continue
        for _attr, expr in EXPR_ATTRS.findall(line):
            for mm in re.finditer(r"\b([a-z_]\w*)((?:\.\w+(?:\(\))?)+)", expr):
                root = scope.get(mm.group(1))
                if not root:
                    continue
                model, sudo = root
                if sudo:
                    continue
                steps = re.findall(r"\.(\w+)(\(\))?", mm.group(2))
                for k, (name, call) in enumerate(steps):
                    if name == "sudo":
                        break
                    if call:
                        continue
                    # x.m2o.sudo().name reads only the link with the user's rights, the comodel's field as superuser
                    # (sale_subscription portal templates: sale_order.plan_id.sudo().name)
                    if k + 1 < len(steps) and steps[k + 1][0] == "sudo":
                        break
                    nxt = comodel(model, name)
                    if not nxt:
                        break
                    model = nxt
                    # a bare relation (t-field="claim.product_id") renders its name with sudo (ir_qweb_fields
                    # many2one converter): only reading a field OF the unreadable record fails
                    if k == len(steps) - 1:
                        break
                    if model not in FOLLOWS_PARENT and not _can(acc, model, groups, "r") and (model, ln) not in seen:
                        seen.add((model, ln))
                        out.append((ln, "ERROR", "portal-access", f"{mm.group(0)}: a portal user cannot read {model} (no "
                                    "portal / public access rule in this Odoo or this module), so this page answers 403 "
                                    "Access Denied for every customer. Read it with .sudo() (e.g. "
                                    f"{mm.group(1)}.sudo(){mm.group(2)}) or pass plain values from the controller"))
                        break
    return out


# ── buttons vs write rights ───────────────────────────────────────────────────
def check_button_rights(ix, path, lines, added, moddir, vfs):
    """<button name="action_call" type="object"/> on a model a group may only read (operation 'r' / 'cr'), and the
    method writes the record: that group sees the button and gets an AccessError."""
    from .verify_module import _module_py_text, _class_models
    text = "\n".join(lines)
    if 'type="object"' not in text:
        return []
    acc, mod = _access(ix, moddir), os.path.basename(moddir)
    methods = {}
    for _p, t in _module_py_text(moddir, vfs):
        try:
            tree = ast.parse(t)
        except SyntaxError:
            continue
        for cls, model in _class_models(tree):
            for fn in cls.body:
                if isinstance(fn, ast.FunctionDef):
                    methods[(model, fn.name)] = ast.get_source_segment(t, fn) or ""
    own_models = {(m, "__new__") for _p, t in _module_py_text(moddir, vfs)
                  for m in re.findall(r"^\s+_name\s*=\s*['\"]([\w.]+)['\"]", t, re.M)}
    out, view_model = [], None
    for ln, line in enumerate(lines, 1):
        vm = re.search(r'<field name="model">([\w.]+)</field>', line)
        if vm:
            view_model = vm.group(1)
        b = re.search(r'<button\b[^>]*\bname="(\w+)"[^>]*type="object"|<button\b[^>]*type="object"[^>]*\bname="(\w+)"', line)
        if not b or ln not in added or not view_model:
            continue
        name = b.group(1) or b.group(2)
        body = methods.get((view_model, name), "")
        if not re.search(r"\b(self|rec|record|\w+)\.write\(|^\s*(self|rec|record)\.\w+\s*=[^=]", body, re.M):
            continue
        bgroups = set(re.findall(r"[\w.]+", (re.search(r'groups="([^"]*)"', line) or [None, ""])[1]))
        bgroups = {g if "." in g else f"{mod}.{g}" for g in bgroups}
        if (view_model, "__new__") not in own_models:
            continue                                  # core models: users hold several groups, core rows can't tell
        mine = _module_rows(moddir).get(view_model, [])
        # 'r' alone = an intended read-only viewer (core does it, e.g. stock users on mrp.production); 'cr' without 'u' =
        # can create the record but not update it: the button that writes it fails
        readers = {g for g, ops in mine if "c" in ops and "u" not in ops and g and g not in (PORTAL, PUBLIC)}
        writers = {g for g, ops in mine if "u" in ops}
        blocked = sorted(g for g in readers - writers if not bgroups or g in bgroups)
        if blocked and "" not in writers:
            out.append((ln, "WARN", "button-access", f"button {name} writes {view_model}, but {', '.join(blocked)} may only "
                        f"read it (no 'u' in its access row) and can see the button: they get an AccessError. Give that "
                        "group write access, restrict the button with groups=, or write with a narrow .sudo()"))
    return out


# ── security rules and tests ─────────────────────────────────────────────
def check_security_rows(ix, path, lines, added, moddir, vfs):
    """On security/ir.access.csv (20) or ir.model.access.csv: a portal / public row with no domain gives customers
    EVERY record (and 'u' / 'd' lets them change them); a new model with company_id and no company rule leaks records
    between companies."""
    from .verify_flow import _module_field_defs
    from .verify_module import _module_py_text
    name = os.path.basename(path)
    if name not in ("ir.access.csv", "ir.model.access.csv") or test_module(moddir):
        return []                     # test_documents_full 20: test models, no real users
    mdefs = _module_field_defs(moddir, vfs)
    # models with no stored records to protect: wizards (TransientModel), SQL report views (_auto = False) and
    # AbstractModels, which have no table at all (l10n_ch_hr_payroll l10n_ch_transmission_mixin.py: a rule never applies)
    no_rows, no_table = set(), set()
    for _p, t in _module_py_text(moddir, vfs):
        for cls in re.split(r"\n(?=class )", t):
            m = re.search(r"_name\s*=\s*['\"]([\w.]+)['\"]", cls)
            if m and (re.search(r"^class \w+\([^)]*(TransientModel|AbstractModel)", cls)
                      or re.search(r"_auto\s*=\s*False", cls)):
                no_rows.add(m.group(1))
            if m and re.search(r"_auto\s*=\s*False", cls):
                no_table.add(m.group(1))
    owned = lambda model: any((model, f) in mdefs for f in ("partner_id", "user_id", "commercial_partner_id"))
    rows = list(csv.reader(io.StringIO("\n".join(lines))))
    if not rows:
        return []
    head = [h.strip() for h in rows[0]]
    col = {h: i for i, h in enumerate(head)}
    gcol = next((col[c] for c in ("group_id/id", "group_id:id", "group_id") if c in col), None)
    out, models = [], {}
    cell = lambda row, c: row[col[c]].strip() if c in col and col[c] < len(row) else ""   # noqa: E731
    # every row of the file, added or not: (model, group, ops, domain) - rights add up per group and model
    every = [(cell(r, "model_id"), r[gcol].strip(), cell(r, "operation"), cell(r, "domain")) for r in rows[1:]
             if gcol is not None and gcol < len(r)]
    for n, row in enumerate(rows[1:], 2):
        if gcol is None or gcol >= len(row) or n not in added:
            continue
        group = row[gcol].strip()
        model, dom, ops = cell(row, "model_id"), cell(row, "domain"), cell(row, "operation")
        models.setdefault(model, []).append((group, dom))
        # a model with no table (_auto = False, like core's res.users.apikeys.show 'cr') is never updated (a wizard is:
        # its buttons may write it)
        if group and group not in (PORTAL, PUBLIC) and "c" in ops and "u" not in ops \
                and (model if "." in model else re.sub(r"^(?:\w+\.)?model_", "", model).replace("_", ".")) not in no_table \
                and not _writes_all_sudo(moddir, vfs, model) and not _updates_elsewhere(ix, moddir, vfs, every, model, group):
            out.append((n, "WARN", "security", f"{group} may create {model} but never update it: every later write on "
                        "the record by that user (a status update, the call result, a button that writes it) raises "
                        "an AccessError. Give 'cru' (or write those updates with a narrow .sudo())"))
        # a groupless row of the file with a domain restricts every user, portal included (documents 20:
        # documents.document's global user_permission row): the portal row needs no domain of its own
        if group in (PORTAL, PUBLIC) and "domain" in col and not any(m == model and not g and d for m, g, _o, d in every):
            if not dom and owned(model):          # catalog data (payment terms, tags) is meant to be read by all
                out.append((n, "WARN", "security", f"{group} gets {model} with no domain: every customer sees EVERY record. "
                            "Add a domain on the customer, e.g. [('partner_id', 'child_of', [user.commercial_partner_id.id])]"))
            if re.search(r"[ud]", ops) and not dom:
                out.append((n, "WARN", "security", f"{group} may {'update' if 'u' in ops else ''}{' / ' if 'u' in ops and 'd' in ops else ''}"
                            f"{'delete' if 'd' in ops else ''} {model}: customers can change records directly. Give 'r' (and 'c' "
                            "only if the portal creates them), write from the controller instead"))
    if "domain" in col:                                   # 20: company rules live in the same file
        for model, entries in models.items():
            # company_id related= / compute= from a parent (room.booking from room_id, payslip lines): core puts the
            # company rule on the parent; a rule of another module on the model (planning.slot's in planning) counts;
            # a field with no comodel only overrides an inherited one, whose related= stays in the mixin
            # (appointment.resource: company_id = fields.Many2one(default=False) over resource.mixin's related field)
            # a groupless row with a domain is the model's own visibility rule (documents 20: user_permission, whose
            # compute already checks company_id through is_company_allowed)
            if (model, "company_id") in mdefs and model not in no_rows and not any("company" in d for _g, d in entries) \
                    and not any(m == model and not g and d for m, g, _o, d in every) \
                    and not re.search(r"\b(related|compute)\s*=\s*['\"]", mdefs[(model, "company_id")]) \
                    and re.search(r"Many2one\(\s*['\"]|comodel_name\s*=", mdefs[(model, "company_id")]) \
                    and not _company_rule_elsewhere(ix, moddir, model):
                out.append((2, "WARN", "security", f"{model} has company_id but no company rule: users of one company see "
                            "the other company's records. Add a row with no group and the domain "
                            "[('company_id', 'in', company_ids + [False])]"))
    return out


# ── portal routes reading records without sudo; browse() used as an ownership filter ──
KEEP = {"browse", "search", "filtered", "filtered_domain", "exists", "with_context", "with_company", "sorted", "ensure_one"}
NO_ACL = {"id", "ids", "exists", "browse", "sudo", "env", "_name", "with_context", "with_company", "filtered",
          "filtered_domain", "mapped", "sorted", "ensure_one", "search", "search_count", "check_access", "has_access",
          "_ids", "_fields"}


def _own_method_returns(module_text, model, meth):
    """'plain' when the module's method `meth` returns records of `model` in the caller's env (no sudo), 'sudo' when
    it returns them sudo'ed, None when that cannot be told."""
    m = re.search(rf"^(\s*)def {re.escape(meth)}\(self\b.*?(?=^\1def |^\1?class |\Z)", module_text, re.M | re.S)
    if not m:
        return None
    body = m.group(0)
    rets = re.findall(r"^\s*return\s+(\w+)\s*$", body, re.M)
    if not rets or any("sudo(" in r for r in re.findall(r"^\s*return\s+(.+)$", body, re.M)):
        return "sudo" if rets else None
    a = re.search(rf"^\s*{re.escape(rets[-1])}\s*=\s*(.+)$", body, re.M)
    if a and re.search(rf"env\[\s*['\"]{re.escape(model)}['\"]\s*\](?!\.sudo)", a.group(1)) and "sudo(" not in a.group(1):
        return "plain"
    if a and re.match(r"self\.(search|browse|filtered)\(", a.group(1).strip()):
        return "plain"
    return None


def check_portal_reads(ix, path, lines, added, moddir, vfs):
    """In a customer route (/my/..., auth='public'): `lot = request.env['stock.lot']._my_lots(p).browse(id)` then
    `lot.company_id`: portal users have no read rule on stock.lot, so every submit answers 403. And
    `owned.browse(int(lot_id))` NEVER filters: browse returns that id whatever `owned` holds, so a customer can file
    on someone else's serial."""
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    from .verify_module import _module_py_text
    module_text = "\n".join(t for _p, t in _module_py_text(moddir, vfs))
    acc, out = _access(ix, moddir), []
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        deco = " ".join(ast.get_source_segment(text, d) or "" for d in fn.decorator_list)
        portal = "route" in deco and ("/my" in deco or "auth='public'" in deco or 'auth="public"' in deco)
        typed, derived = {}, {}                     # name -> model (records in the caller's env); name -> source expr
        hist = {}                                   # name -> [(line, model or None)]: what it holds from that line on
        for st in sorted((n for n in ast.walk(fn) if isinstance(n, ast.Assign) and len(n.targets) == 1
                          and isinstance(n.targets[0], ast.Name)), key=lambda n: n.lineno):
            src = ast.get_source_segment(text, st.value) or ""
            name = st.targets[0].id
            typed.pop(name, None)                   # reassigned: only a recognised value keeps it typed
            m = re.match(r"request\.env\[\s*['\"]([\w.]+)['\"]\s*\]((?:\.\w+\([^()]*(?:\([^()]*\)[^()]*)*\))*)$", src.strip())
            m2 = re.match(r"(\w+)\.(browse|search|filtered|exists|with_context)\(", src.strip())
            if "sudo(" in src:                      # a sudo() search / helper result: not the customer's rights
                pass
            elif m:
                calls = re.findall(r"\.(\w+)\(", m.group(2))
                if not (calls and calls[-1] not in KEEP) or _own_method_returns(module_text, m.group(1), calls[-1]) == "plain":
                    if calls and calls[-1] not in KEEP:
                        derived[name] = src
                    typed[name] = m.group(1)
            elif m2 and m2.group(1) in typed:
                typed[name] = typed[m2.group(1)]
                if m2.group(2) == "browse" and m2.group(1) in derived and st.lineno in added and re.search(r"\.browse\(\s*[^)\s]", src):
                    out.append((st.lineno, "ERROR", "ownership", f"{m2.group(1)}.browse(...) does not filter: browse "
                                "returns the record with that id whatever {0} holds, so this 'only their own' check lets "
                                "anyone pick any record. Use `rec = {0}.filtered(lambda r: r.id == wanted_id)` (or search "
                                "with the owner in the domain)".format(m2.group(1))))
            hist.setdefault(name, []).append((st.lineno, typed.get(name)))
        if not portal:
            continue
        said = set()
        for n in ast.walk(fn):
            if not (isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in hist
                    and n.lineno in added and n.attr not in NO_ACL and not n.attr.startswith("_")) or n.value.id in said:
                continue
            model = next((mdl for ln, mdl in reversed(hist[n.value.id]) if ln < n.lineno), None)   # the latest value
            if not model or model in FOLLOWS_PARENT or _can(acc, model, {PORTAL, PUBLIC, EVERYONE}, "r"):
                continue
            parent = next((p for p in ast.walk(fn) if isinstance(p, ast.Call) and p.func is n), None)
            if parent is not None:
                continue                                # a method call: its own code decides
            out.append((n.lineno, "ERROR", "portal-access", f"{n.value.id}.{n.attr}: {n.value.id} holds {model} records "
                        "in the customer's own rights, and a portal user cannot read {0} (no portal / public access "
                        "rule): this route answers 403 for every customer. Read it as {1}.sudo().{2} after checking "
                        "the record is theirs".format(model, n.value.id, n.attr)))
            said.add(n.value.id)                        # once per variable
    return out


# ── security: rights that add up across rows, files and implied groups ──
def _updates_elsewhere(ix, moddir, vfs, every, model, group):
    """The 'cr' row is not the group's last word on the model: another row of the file gives that group (or a
    groupless row everyone) 'u' (sign 20: sign.template 'c' + 'rud' on authorized templates), a group it implies holds
    'u' in an installed module (website_helpdesk_livechat 20: base.group_everyone 'u' on own discuss.channel.member),
    or the model is an append-only log: no row anywhere gives 'u', and the module that defines it never writes it
    nor shows an editable form of it (web_studio 20's
    studio.approval.entry: approve = create, revoke = unlink)."""
    ups = [g for m, g, o, _d in every if m == model and "u" in o]
    if group in ups or "" in ups:
        return True
    acc = _access(ix, moddir) if ix is not None else {}
    from .verify_module import _module_py_text
    own = any(re.search(rf"""_name\s*=\s*['"]{re.escape(model)}['"]""", t) for _p, t in _module_py_text(moddir, vfs))
    if own and (not ups and not any("u" in o for _g, o in acc.get(model, [])) or _immutable(moddir, vfs, model)) \
            and not _write_sites(moddir, vfs, model) and not _editable_form(moddir, model):
        return True
    from .verify_rights import closure, security
    held = closure(security(ix, moddir)[0], {group}) if ix is not None else {group}
    # lines of a parent the group may not update either (account_transfer 20: billing 'cr' on account.transfer.model
    # and on its lines): they are created with a new parent only, and the parent's own row is where it is decided
    rows = acc if ix is not None else {m: [(g, o) for m2, g, o, _d in every if m2 == m and g] for m, *_x in every}
    parents = _parents(moddir, vfs, model)
    if parents and all(_can(rows, p, held, "c") and not _can(rows, p, held, "u") for p in parents):
        return True
    if ix is None:
        return False
    return _can(acc, model, held, "u")


def _immutable(moddir, vfs, model):
    """Every field the module defines on the model is readonly=True: a value record nobody edits once made (sign 20:
    sign.item.option, created by get_selection_ids_from_value and only reused)."""
    from .verify_flow import _module_field_defs
    defs = [d for (m, _f), d in _module_field_defs(moddir, vfs).items() if m == model]
    return bool(defs) and all(re.search(r"\breadonly\s*=\s*True\b", d) for d in defs)


def _parents(moddir, vfs, model):
    """Models of the module holding a One2many of `model`: its parent documents."""
    from .verify_flow import _module_field_defs
    pat = re.compile(rf"""One2many\(\s*(?:comodel_name\s*=\s*)?['"]{re.escape(model)}['"]""")
    return {m for (m, _f), d in _module_field_defs(moddir, vfs).items() if m != model and pat.search(d)}


def _editable_form(moddir, model):
    """A form view of the module on `model` that users may edit (no edit="0")."""
    for root, _d, files in os.walk(moddir):
        for f in (x for x in files if x.endswith(".xml")):
            text = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
            for rec in re.finditer(r'<record\b[^>]*model="ir\.ui\.view"[^>]*>(.*?)</record>', text, re.S):
                if re.search(rf'<field name="model">{re.escape(model)}</field>', rec.group(1)):
                    form = re.search(r"<form\b[^>]*>", rec.group(1))
                    if form and not re.search(r'\bedit="(0|false|False)"', form.group(0)):
                        return True
    return False


def _company_rule_elsewhere(ix, moddir, model):
    """A rule with a company domain on the model in an installed module (ir.rule or a 20 ir.access.csv row)."""
    if ix is None:
        return False
    from .verify_rights import security
    return any("company" in d for _g, d in security(ix, moddir)[1].get(model, []))
