"""Who can press a button, and may that group do what the button does (salespeople who see a "Start Call" button
but may not write the model get an AccessError). Rights, implied groups and record rules are read from THIS
checkout's security files (ir.access.csv / ir.model.access.csv, res.groups implied_ids, ir.rule) and the module's own.

  access-group  a button (type="object") a group can see runs a method of the module that creates / writes / deletes
                model X without sudo (also through a variable: X = self.env['x'].with_company(c); X._close()), and
                that group (with every group it implies) has no such right on X
  record-rule   a new model with a Many2one to a model whose records a group only sees through a record rule, while
                the new model has no rule at all: that group sees the new records of every parent
"""
import ast
import functools
import glob
import os
import re
import textwrap

from .verify_access import PORTAL, PUBLIC, _access, _can, access_files
from .verify_lint import _transients

REF = re.compile(r"ref\(\s*['\"]([\w.]+)['\"]\s*\)")
# implied_ids commands that REMOVE a group: (3, ref('x')) / Command.unlink(ref('x')) (account_accountant_security.xml
# 18 takes account.group_account_readonly away from group_account_basic)
UNLINK = re.compile(r"""\(\s*3\s*,\s*ref\([^)]*\)\s*\)|Command\.unlink\(\s*ref\([^)]*\)\s*\)""")


def _installed(ix, moddir):
    try:
        deps = ast.literal_eval(open(os.path.join(moddir, "__manifest__.py"), encoding="utf-8").read()).get("depends", [])
    except (OSError, ValueError, SyntaxError):
        deps = []
    out, todo = set(), list(deps) + ["base"]
    while todo:
        m = todo.pop()
        if m not in out:
            out.add(m)
            todo += ix.depends.get(m, [])
    return out | {os.path.basename(moddir)}


def _records(text, model):
    """(xml id, {field: (ref / eval / text)}) of every <record model="model"> in an XML text."""
    for m in re.finditer(rf'<record\b[^>]*\bmodel="{re.escape(model)}"[^>]*>(.*?)</record>', text, re.S):
        xid = re.search(r'\bid="([\w.]+)"', m.group(0)[:m.group(0).find(">")])
        fields = {}
        for f in re.finditer(r'<field\s+name="(\w+)"([^>]*?)(?:/>|>(.*?)</field>)', m.group(1), re.S):
            fields[f.group(1)] = (f.group(2) or "") + " " + (f.group(3) or "")
        yield (xid.group(1) if xid else ""), fields


def _security(moddir_files):
    """({group: implied groups}, {model xmlid stem or model: [(groups, domain)]}) from XML files [(module, path)]."""
    implied, rules = {}, {}
    for mod, path in moddir_files:
        try:
            text = open(path, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        q = lambda x: x if "." in x else f"{mod}.{x}"
        if 'model="res.groups"' in text:
            for xid, f in _records(text, "res.groups"):
                if xid and "implied_ids" in f:
                    implied.setdefault(q(xid), set()).update(q(r) for r in REF.findall(UNLINK.sub("", f["implied_ids"])))
                # 19+: the other direction (base_groups.xml 20: group_everyone implied_by group_user / portal / public)
                for r in REF.findall(f.get("implied_by_ids", "")) if xid else ():
                    implied.setdefault(q(r), set()).add(q(xid))
        if 'model="ir.rule"' in text:
            for _xid, f in _records(text, "ir.rule"):
                model = re.search(r'ref="([\w.]+)"', f.get("model_id", ""))
                if model:
                    groups = frozenset(q(r) for r in REF.findall(f.get("groups", "")))
                    rules.setdefault(model.group(1).split(".")[-1], []).append((groups, f.get("domain_force", "").strip()))
    return implied, rules


@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo      # 1.2 s per edit without the cache
def _core_security(src):
    # the disk cache keys on THIS function's source only: touch this line when _security changes (implied_by_ids, unlink)
    files = []
    for d in [os.path.join(src, x) for x in os.listdir(src) if x in ("odoo", "addons") or x.startswith("enterprise")]:
        for p in glob.glob(os.path.join(d, "**", "security", "*.xml"), recursive=True):
            files.append((p.split(os.sep)[-3], p))
    by_mod = {}
    for mod, p in files:
        by_mod.setdefault(mod, []).append((mod, p))
    return {mod: _security(fs) for mod, fs in by_mod.items()}


def _csv_rules(path, mod):
    """20: rows of ir.access.csv with a domain are rules: [(model, groups, domain)]."""
    import csv
    import io
    out = []
    try:
        rows = list(csv.DictReader(io.StringIO(open(path, encoding="utf-8", errors="ignore").read())))
    except (OSError, csv.Error):
        return out
    for r in rows:
        dom, model = (r.get("domain") or "").strip(), (r.get("model_id") or "").strip()
        if dom and model:
            g = (r.get("group_id/id") or "").strip()
            out.append((model, frozenset([g if "." in g else f"{mod}.{g}"] if g else []), dom))
    return out


def security(ix, moddir):
    """(implied: {group: set}, rules: {model: [(groups, domain)]}) for the module and what it installs with."""
    inst, mod = _installed(ix, moddir), os.path.basename(moddir)
    implied, rules = {}, {}
    stems = {m.replace(".", "_"): m for (m,) in ix.q("select distinct model from classes where model is not null")}
    parts = [v for k, v in _core_security(ix.src).items() if k in inst]
    parts.append(_security([(mod, p) for p in glob.glob(os.path.join(moddir, "**", "*.xml"), recursive=True)]))
    for imp, rul in parts:
        for g, s in imp.items():
            implied.setdefault(g, set()).update(s)
        for stem, rs in rul.items():
            model = stems.get(stem[6:] if stem.startswith("model_") else stem)
            if model:
                rules.setdefault(model, []).extend(rs)
    for f in access_files(ix.src) + tuple(glob.glob(os.path.join(moddir, "security", "ir.access.csv"))):
        m = f.split(os.sep)[-3]
        if m in inst and f.endswith("ir.access.csv"):
            for model, groups, dom in _csv_rules(f, m):
                rules.setdefault(model, []).append((groups, dom))
    return implied, rules


def closure(implied, groups):
    out, todo = set(), list(groups)
    while todo:
        g = todo.pop()
        if g not in out:
            out.add(g)
            todo += implied.get(g, ())
    return out


# ── access-group: buttons whose group may not do what the method does ─────────────────────────────────────────
ORM = {"create", "write", "unlink", "copy", "read", "search", "browse", "sudo", "with_context", "ensure_one"}
BROAD = {"base.group_user", "base.group_everyone"}   # framework-wide restrictions, not a business "own records" rule
ADMIN = {"base.group_system", "base.group_erp_manager"}
# what every internal user holds: base.group_user, and base.group_partner_manager (contact creation), which core's
# default user template links for every new user (base_groups.xml base.default_user)
INTERNAL = {"base.group_user", "base.group_partner_manager"}
ENV_WRITE = re.compile(r"""env\[\s*['"]([\w.]+)['"]\s*\]((?:\.\w+\([^()]*\))*)\.(create|write|unlink)\(""")
OP = {"create": "c", "write": "u", "unlink": "d"}
SAME = {"search", "filtered", "filtered_domain", "browse", "with_company", "with_context", "with_user", "sudo", "exists",
        "sorted", "ensure_one", "env"}       # recordset methods that keep the model


def _methods(moddir, vfs):
    """{(model, method): source} of the module's own Python."""
    from .verify_module import _class_models, _module_py_text
    out = {}
    for _p, t in _module_py_text(moddir, vfs):
        try:
            tree = ast.parse(t)
        except SyntaxError:
            continue
        for cls, model in _class_models(tree):
            for fn in cls.body:
                if isinstance(fn, ast.FunctionDef) and model:
                    out[(model, fn.name)] = ast.get_source_segment(t, fn) or ""
    return out


def _writes(model, name, methods, depth=0, seen=None):
    """{(target model, 'c' / 'u')} a method does without sudo, following self.<m>() / env['Y'].<m>() one level into
    the module's own methods."""
    seen = seen if seen is not None else set()
    body = methods.get((model, name), "")
    if not body or (model, name) in seen:
        return set()
    seen.add((model, name))
    out = set()
    for m in ENV_WRITE.finditer(body):
        # self.sudo().env['x'].create(...) runs in the superuser env too (hr_recruitment_sign 20 validate_signature)
        if "sudo(" not in m.group(2) and "with_user(" not in m.group(2) \
                and not re.search(r"\b(?:sudo|with_user)\([^()]*\)\.$", body[:m.start()]):
            out.add((m.group(1), OP[m.group(3)]))
    if re.search(r"^\s*(?:self|rec|record)\.write\(|^\s*(?:self|rec|record)\.(?!env\b)\w+\s*=[^=]", body, re.M):
        out.add((model, "u"))
    if depth < 1:
        recs = {"self"} | set(re.findall(r"\bfor\s+(\w+)\s+in\s+self\b", body))     # claim._resolve() in a loop
        for callee in {c for v, c in re.findall(r"(?<![\w.])(\w+)\.(\w+)\(", body) if v in recs} - ORM:
            out |= _writes(model, callee, methods, depth + 1, seen)
        for other, sudo, callee in re.findall(r"""env\[\s*['"]([\w.]+)['"]\s*\]((?:\.\w+\([^()]*\))*)\.(\w+)\(""", body):
            if "sudo(" not in sudo and (other, callee) in methods:
                out |= _writes(other, callee, methods, depth + 1, seen)
    # Statement = self.env[...].with_company(c); Statement._close_period(); drafts.unlink()
    for target, meth, sudo, _ln in model_calls(body, model):
        if sudo or not target:
            continue
        if meth in OP:
            out.add((target, OP[meth]))
        elif depth < 1 and (target, meth) in methods and meth not in ORM:
            out |= _writes(target, meth, methods, depth + 1, seen)
    return out


def _viewer(acc, model, groups, writes):
    """The groups may not update the view's record: they only read it, or the button writes it too."""
    return not _can(acc, model, groups, "u") and ((model, "u") in writes or not any(_can(acc, model, groups, o) for o in "cd"))


def model_calls(body, model):
    """[(model, method, sudo, line)] of every `<recv>.<method>(...)` in a method's source whose receiver is self,
    self.env['x'], or a variable assigned from them through recordset calls (X = self.env['x'].with_company(c),
    drafts = self.search(...).filtered(...), `for rec in X:`). A field on the way (rec.partner_id) is another model:
    unknown, skipped."""
    try:
        tree = ast.parse(textwrap.dedent(body))
    except SyntaxError:
        return []
    var = {"self": (model, False)}

    def root(node):
        sudo = False
        while True:
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr not in SAME:
                    return None, sudo
                sudo |= node.func.attr in ("sudo", "with_user")
                node = node.func.value
            elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "env" \
                    and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                # self.sudo().env['x']: the superuser env (hr_recruitment_sign 20 validate_signature)
                return node.slice.value, sudo or bool(re.search(r"\b(?:sudo|with_user)\(", ast.unparse(node.value.value)))
            elif isinstance(node, ast.Name) and node.id in var:
                return var[node.id][0], sudo or var[node.id][1]
            else:
                return None, sudo

    out = []
    for node in sorted((n for n in ast.walk(tree) if isinstance(n, (ast.Assign, ast.For, ast.Call))),
                       key=lambda n: (n.lineno, n.col_offset)):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            m = root(node.value)
            var.pop(node.targets[0].id, None) if not m[0] else var.__setitem__(node.targets[0].id, m)
        elif isinstance(node, ast.For) and isinstance(node.target, ast.Name):
            m = root(node.iter)
            var.pop(node.target.id, None) if not m[0] else var.__setitem__(node.target.id, m)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            m, sudo = root(node.func.value)
            if m:
                out.append((m, node.func.attr, sudo, node.lineno))
    return out


def _view_model(ix, rec, mod):
    fields = {k["attrs"].get("name"): k for k in rec["kids"] if k["tag"] == "field"}
    model = (fields.get("model") or {}).get("text", "").strip()
    if not model and fields.get("inherit_id"):
        ref = fields["inherit_id"]["attrs"].get("ref", "")
        row = ix.q("select view_model from records where xid=? and view_model is not null limit 1",
                   (ref if "." in ref else f"{mod}.{ref}",))
        model = row[0][0] if row else ""
    return model, fields.get("arch")


def _opened_by_code(moddir, vfs, model):
    """The module's Python opens or makes the wizard: an action dict with its res_model, or env['x'].create(...)."""
    from .verify_module import _module_py_text
    # or an opener method of the wizard itself: env['x']._open_submission_wizard(self) (l10n_lu_reports 20 account_return.py)
    pat = re.compile(rf"""['"]res_model['"]\s*:\s*['"]{re.escape(model)}['"]|env\[\s*['"]{re.escape(model)}['"]\s*\]"""
                     r"(?:\.\w+\([^()]*\))*\.(?:create|_?\w*open\w*)\(")
    return any(pat.search(t) for _p, t in _module_py_text(moddir, vfs))


def _audience(implied, g, chains):
    """The closures (with what every internal user holds) of the users of group g who see a button on a model opened by
    the menu chains. g opens a menu itself: g. Otherwise only users who also reach the model see it: the roles implying
    g that open a menu (account_asset: billing users have no asset menu, accountants imply billing and open it), or,
    with none, users given g next to a menu's groups (whatsapp's admin form with a base.group_system button)."""
    base = lambda *gs: closure(implied, {*gs, *INTERNAL})
    if not chains or any(all(closure(implied, {g}) & need for need in ch) for ch in chains):
        return [base(g)]
    held = [c | base() for c in _holders(implied, g, chains)]
    least = lambda need: min(sorted(need), key=lambda h: len(closure(implied, {h})))     # the weakest group of a set
    return held or [min((base(g, *map(least, ch)) for ch in chains), key=len)]


def check_button_groups(ix, path, lines, added, moddir, vfs):
    from .verify import _tree
    text = "\n".join(lines)
    if 'type="object"' not in text:
        return []
    tree = _tree(lines)
    if not tree:
        return []
    from .verify import _walk
    mod, acc = os.path.basename(moddir), _access(ix, moddir)
    methods, implied, out, said, menus = _methods(moddir, vfs), None, [], set(), None
    for rec in (n for n in _walk(tree) if n["tag"] == "record" and n["attrs"].get("model") == "ir.ui.view"):
        model, arch = _view_model(ix, rec, mod)
        if not model or not arch:
            continue
        # the groups of every element around a button (a <page groups="..."> of managers): only they see it
        around, todo_ = {}, [(arch, "")]
        while todo_:
            n, up = todo_.pop()
            mine = " ".join(x for x in (up, n["attrs"].get("groups", "")) if x)
            around[id(n)] = up
            todo_ += [(k, mine) for k in n.get("kids", [])]
        for b in (n for n in _walk(arch) if n["tag"] == "button" and n["attrs"].get("type") == "object"):
            name = b["attrs"].get("name", "")
            if b["line"] not in added or (model, name) not in methods:
                continue
            # writes of the view's own record are check_button_rights' job (read-only viewers are often intended)
            every = _writes(model, name, methods)
            todo = {t for t in every if t[0] != model}
            if not todo:
                continue
            implied = implied if implied is not None else security(ix, moddir)[0]
            groups = {g if "." in g else f"{mod}.{g}" for g in re.findall(r"[\w.]+", b["attrs"].get("groups", ""))
                      if not g.startswith("!")}
            # groups="base.group_user" / debug mode / a settings feature group (stock.group_tracking_lot) only filter:
            # who sees the button is still whoever can open the record (stock_picking_views.xml action_return in 20)
            if _filter_only(ix, groups):
                groups = set()
            outer = {g if "." in g else f"{mod}.{g}" for g in re.findall(r"[\w.]+", around.get(id(b), ""))
                     if not g.startswith("!")}
            if not groups and outer and not _filter_only(ix, outer):
                groups = outer                        # the page / group around it decides who sees the button
            if not groups:                            # no groups=: everyone who can open the record sees it
                # minus the Settings admin: its row gives admins technical access, and Odoo links the admin user to
                # every app's admin group (hr_expense_stripe's card rows for base.group_system)
                groups = {g for g, ops in acc.get(model, []) if g and "r" in ops} - ADMIN
                # a wizard's base.group_user row only lets any internal user hold the transient record: when the
                # module's own code opens it, who reaches it is whoever may run that code (hr_sign's contract sign
                # wizard, opened by _open_sign_document_wizard for HR officers; ai_knowledge's add-articles wizard,
                # from the AI agent form of admins). A wizard nothing of the module opens keeps its row's audience
                if groups and groups <= BROAD and model in _transients(moddir, vfs) and _opened_by_code(moddir, vfs, model):
                    continue
            # Settings and technical forms (res.config.settings, ir.model) are reached by the Settings admin, whom
            # Odoo links to every app's admin group (base.user_admin): l10n_co_edi's certify button, data_cleaning's
            # merge button on ir.model
            if model == "res.config.settings" or model.startswith("ir."):
                groups -= ADMIN
            # a model only the Settings admin may read (res.config.settings): a groups= on the block only narrows those
            # admins further (l10n_be_codaclean's Manage Connection under groups="account.group_account_user")
            readers = {g for g, ops in acc.get(model, []) if "r" in ops}
            if readers and readers <= ADMIN:
                continue
            missing = {}                              # (blocked groups) -> ["create repair.order", ...]
            for target, op in sorted(todo):
                if not acc.get(target) or (name, target, op) in said:
                    continue                          # no rights known at all (model of a module not installed)
                if _guarded_write(methods.get((model, name), ""), target, op, acc, implied) \
                        or _menus_grant(ix, moddir, vfs, model, target, op, acc, implied):
                    continue
                # a button named after the document it makes (action_create_purchase_order -> purchase.order) is that
                # app's own action: a user without that app's role is refused by design (l10n_ke_edi_oscu_stock)
                if target.replace(".", "_") in name:
                    continue
                # the module tests that very right before offering the entry (spreadsheet_dashboard_documents 20:
                # can_add_to_dashboard = env['spreadsheet.dashboard'].has_access('create') shows "Add to Dashboard")
                if _access_tested(moddir, vfs, target, op):
                    continue
                # every member of an internal group is an internal user, so holds base.group_user's rights too
                # (l10n_co_edi_pos: a POS user attaching a file needs no ir.attachment row of its own); a group that may
                # only read the view's record is a viewer (account_asset: the read-only accountant group sees Confirm and
                # Compute Depreciation, core shows every button to viewers); one that may create but not update it
                # fails on the button's own write first, which is button-access's job
                menus = menus if menus is not None else _model_menus(ix, moddir)[0]
                blocked = tuple(sorted(g for g in groups - {PORTAL, PUBLIC}
                                       if any(not _can(acc, target, c, op) and not _viewer(acc, model, c, every)
                                              for c in _audience(implied, g, menus.get(model)))))
                if blocked:
                    said.add((name, target, op))
                    missing.setdefault(blocked, []).append(f"{dict(c='create', u='write', d='delete')[op]} {target}")
            for blocked, what in missing.items():
                one = len(blocked) == 1
                out.append((b["line"], "WARN", "access-group", f"button {name} does {', '.join(what)} without sudo, but "
                            f"{', '.join(blocked)} can see it and {'has' if one else 'have'} no such right (nor any group "
                            f"{'it implies' if one else 'they imply'}): those users get an AccessError. Give that group the "
                            "right that fits the job: when these users really work in that app (a warehouse team creating "
                            "transfers), add its user group to your group's implied_ids, as core does (mrp_security.xml); "
                            "when the document is only a by-product of your button (a credit note drafted for a "
                            "service team), create (or delete) it with sudo() for that single step after checking the user may "
                            "press the button: never give a team billing or accounting rights for it"))
    return out


# ── record-rule: a child model of a rule-protected parent with no rule of its own ─────────────────────────────
def _shown(moddir, vfs, model):
    """The module shows `model` to users: a view or an action of the module names it (disk + unsaved files)."""
    pat = re.compile(rf"""(?:name=["'](?:model|res_model)["']>\s*|res_model=["']){re.escape(model)}\b""")
    for root, _d, files in os.walk(moddir):
        for f in files:
            p = os.path.join(root, f)
            if f.endswith(".xml") and pat.search("\n".join(vfs[p]) if p in vfs else open(p, encoding="utf-8", errors="ignore").read()):
                return True
    return any(p.startswith(moddir + os.sep) and p.endswith(".xml") and pat.search("\n".join(t)) for p, t in vfs.items())


def check_child_rules(ix, path, lines, added, moddir, vfs):
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return []
    from .verify_module import _class_models
    acc, sec, out = None, None, []
    for cls, model in _class_models(tree):
        src = ast.get_source_segment("\n".join(lines), cls) or ""
        if not re.search(r"^\s+_name\s*=", src, re.M) or "TransientModel" in ast.unparse(cls) \
                or re.search(r"_auto\s*=\s*False", src) or "AbstractModel" in ast.unparse(cls):
            continue
        for st in cls.body:
            if not (isinstance(st, ast.Assign) and st.lineno in added and isinstance(st.value, ast.Call)
                    and ast.unparse(st.value.func).endswith("Many2one") and st.value.args
                    and isinstance(st.value.args[0], ast.Constant)):
                continue
            parent = st.value.args[0].value
            if not _shown(moddir, vfs, model):
                break                                 # an internal log no view / action shows: nobody browses it
            if acc is None:
                acc, sec = _access(ix, moddir), security(ix, moddir)
            implied, rules = sec
            if rules.get(model):
                break                                 # the new model has rules of its own
            # every internal user may read the new model: open to all employees by design, the parent's "own records"
            # rule is not its audience (appointment.answer.input, calendar.booking: base.group_user 'r'; 20's
            # hr.contract.salary.benefit: base.group_everyone 'r', implied by base.group_user)
            if _can(acc, model, closure(implied, {"base.group_user"}), "r"):
                break
            for groups, dom in rules.get(parent, []):
                readers = sorted(g for g in groups - {PORTAL, PUBLIC} - BROAD if _can(acc, model, closure(implied, {g}), "r"))
                if not readers or not re.search(r"\buser\b", dom):     # [(1, '=', 1)] restricts nothing
                    continue
                field = st.targets[0].id
                hint = re.sub(r"\(\s*(['\"])", lambda m: f"({m.group(1)}{field}.", dom)
                out.append((st.lineno, "WARN", "record-rule", f"{model} links to {parent} ({field}), whose records "
                            f"{', '.join(readers)} only sees through a record rule, but {model} has no rule: those users "
                            f"see the {model} records of every {parent}. Add a rule for that group with the parent's "
                            f"domain through {field}, e.g. {hint[:160]}"))
                break
            if out:
                break
    return out


# ── button-menu: a backend button for a portal / public group, on a model whose menus are internal only: a portal
# user never holds an internal group too, so nobody ever sees it (internal groups add up, see below) ──
def check_button_menu(ix, path, lines, added, moddir, vfs=None):
    if not path.endswith(".xml") or not moddir:
        return []
    mod = os.path.basename(moddir.rstrip("/"))
    q = lambda g: g.strip() if "." in g.strip() else f"{mod}.{g.strip()}"
    to_model, menus, chain = _model_menus(ix, moddir)
    if not to_model:
        return []
    implied, _r = security(ix, moddir)
    text, out = "\n".join(lines), []
    for rec in re.finditer(r'<record[^>]*model="ir\.ui\.view"[^>]*>(.*?)</record>', text, re.S):
        model = re.search(r'<field name="model">([\w.]+)</field>', rec.group(1))
        if not model or model.group(1) not in to_model:
            continue
        for b in re.finditer(r'<button\b([^>]*)>', rec.group(1)):
            g = re.search(r'groups="([^"]+)"', b.group(1))
            name = re.search(r'name="(\w+)"', b.group(1))
            no = text.count("\n", 0, rec.start(1) + b.start()) + 1
            if not g or not name or no not in added:
                continue
            # groups="!X" hides the button from X only: everyone else who opens the record sees it, no audience of its
            # own (planning_views.xml action_self_unassign groups="!planning.group_planning_manager")
            if any(y.strip().startswith("!") for y in g.group(1).split(",")):
                continue
            chains = to_model[model.group(1)]
            # the button narrows an audience: it is reached when SOME user holding its group reaches a menu, i.e. a
            # group implying it (itself included) also implies each menu group of a chain (account_loans: the loan menu
            # is account.group_account_readonly, the button account.group_account_invoice, group_account_user implies
            # both)
            reach = lambda grp, chains=chains: next(_holders(implied, grp, chains), None) is not None
            # groups add up: a user holding the button's group AND a group that opens the model (a menu, or a
            # Many2one / smart button from another form) sees the button, so groups= only narrows the audience
            # (databases res_users_views.xml: a databases manager who is also Access Rights admin; quality_control
            # stock_lot_views.xml: quality users who are inventory users; whatsapp's base.group_erp_manager debug
            # buttons; 20's base.group_user_regular menus, implied by every regular group at runtime). Only a portal
            # / public group can never be held next to the internal groups of the backend menus
            blind = [x for x in (q(y) for y in g.group(1).split(","))
                     if closure(implied, {x}) & {PORTAL, PUBLIC} and not reach(x)]
            if blind and len(blind) == len(g.group(1).split(",")):
                out.append((no, "WARN", "button-menu", f"{name.group(1)} is for {', '.join(blind)} (portal / public users), but no menu "
                            f"that opens {model.group(1)} is open to them and they cannot also hold the internal groups "
                            "that open it: they can never reach the button. Show the action on the portal page, or "
                            "give the button an internal group"))
    return out


def _holders(implied, grp, chains):
    """The closures of the roles that hold grp (itself first, then every group implying it) and open a menu of one of
    the chains."""
    for h in [grp] + [k for k in implied if k != grp]:
        c = closure(implied, {h})
        if grp in c and any(all(c & need for need in ch) for ch in chains):
            yield c


def _model_menus(ix, moddir):
    """({model: [menu chain]}, {menu xmlid: menu}, chain(menu xmlid)) over the menus of the module and of every module
    installed with it: the menu that opens a model often lives in a dependency (hr_contract_salary's offer button on
    hr.contract, whose menu is hr_contract's) or in the base app. A chain lists the group sets of the menu and of each
    parent: a user must hold one group of every set."""
    mod = os.path.basename(moddir.rstrip("/"))
    acts, menus = _menu_xml(moddir, mod, fresh=True)
    acts, menus = dict(acts), dict(menus)
    inst = _installed(ix, moddir) - {mod}
    for name, d in ix.q("select name, path from modules"):
        if name in inst and d:
            a, m = _menu_xml(d, name)
            acts.update(a)
            menus.update(m)

    def chain(mid):
        out, seen = [], set()
        while mid in menus and mid not in seen:
            seen.add(mid)
            if menus[mid]["groups"]:
                out.append(menus[mid]["groups"])
            mid = menus[mid]["parent"]
        return out
    stems = None
    to_model = {}
    for mid, a in menus.items():
        model = acts.get(a["action"])
        if model and model.startswith("stem:"):
            if stems is None:
                stems = {m.replace(".", "_"): m for (m,) in ix.q("select distinct model from classes where model is not null")}
            model = stems.get(model[11:])
        if model:
            to_model.setdefault(model, []).append(chain(mid))
    return to_model, menus, chain


def _menu_xml(d, mod, fresh=False):
    """({action xmlid: res_model}, {menu xmlid: {parent, action, groups}}) of one module's XML, ids qualified. Core
    module folders only change on git pull: cached."""
    return _menu_parse(d, mod) if fresh else _menu_cached(d, mod)


@functools.lru_cache(maxsize=None)
def _menu_cached(d, mod):
    return _menu_parse(d, mod)


def _menu_parse(d, mod):
    q = lambda x: x if "." in x else f"{mod}.{x}"
    acts, menus = {}, {}
    for f in glob.glob(os.path.join(d, "**", "*.xml"), recursive=True):
        try:
            text = open(f, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        if "ir.actions.act_window" in text:
            # attribute order is free: <record model="ir.actions.act_window" id="..."> too
            for m in re.finditer(r"<record\b([^>]*)>(.*?)</record>", text, re.S):
                a = dict(re.findall(r'(\w+)="([^"]*)"', m.group(1)))
                res = re.search(r'<field name="res_model">\s*([\w.]+)\s*<', m.group(2))
                if a.get("model") == "ir.actions.act_window" and a.get("id") and res:
                    acts[q(a["id"])] = res.group(1)
        if "ir.actions.server" in text:
            # 19+ menus open documents through a server action on the model (stock_picking_views.xml
            # method_action_picking_tree_incoming): kept as "stem:model_stock_picking", resolved by the caller
            for m in re.finditer(r"<record\b([^>]*)>(.*?)</record>", text, re.S):
                a = dict(re.findall(r'(\w+)="([^"]*)"', m.group(1)))
                res = re.search(r'<field name="model_id" ref="([\w.]+)"', m.group(2))
                if a.get("model") == "ir.actions.server" and a.get("id") and res:
                    acts[q(a["id"])] = "stem:" + res.group(1).split(".")[-1]
        stack = []                                    # 17+: <menuitem> nested in its parent <menuitem>
        for m in re.finditer(r"<menuitem\b([^>]*?)(/?)>|</menuitem>", text):
            if m.group(0).startswith("</"):
                stack and stack.pop()
                continue
            a = dict(re.findall(r'(\w+)="([^"]*)"', m.group(1)))
            mid = q(a["id"]) if a.get("id") else ""
            if mid:
                menus[mid] = {"parent": q(a["parent"]) if a.get("parent") else (stack[-1] if stack else ""),
                              "action": q(a["action"]) if a.get("action") else "",
                              # groups="!X" only hides the menu from X: no audience restriction of its own
                              "groups": {q(g.strip()) for g in a.get("groups", "").split(",")
                                         if g.strip() and not g.strip().startswith("!")}}
            if not m.group(2):
                stack.append(mid)
    return acts, menus


def _feature_groups(ix):
    """Groups a settings checkbox switches on for every internal user (fields.Boolean(implied_group='x.group_y'))."""
    cache = ix.__dict__.setdefault("_feature_groups", None)
    if cache is None:
        rows = ix.q("select m.code from members m where m.code like '%implied_group%'")
        cache = ix.__dict__["_feature_groups"] = {g for (code,) in rows
                                                  for g in re.findall(r"implied_group\s*=\s*['\"]([\w.]+)['\"]", code or "")}
    return cache


def _filter_only(ix, groups):
    """groups= that only filters who sees a button, it names no audience: base.group_user (internal), base.group_no_one
    (debug mode) and settings feature groups (on for every internal user once the box is ticked)."""
    return bool(groups) and all(g in ("base.group_user", "base.group_no_one") or g in _feature_groups(ix)
                                or _code_switched(ix, g) for g in groups)


def _code_switched(ix, group):
    """A feature group the module's own code links into a user group's implied_ids when a record turns the feature
    on (helpdesk_team.py: use_rating links helpdesk.group_use_rating into group_helpdesk_user): a switch, no audience."""
    row = ix.q("select path from modules where name=? limit 1", (group.split(".")[0],)) if "." in group else []
    return bool(row and row[0][0]) and _switch_in(row[0][0], group)


@functools.lru_cache(maxsize=None)
def _switch_in(d, group):
    for f in glob.glob(os.path.join(d, "models", "*.py")):
        try:
            t = open(f, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        if "implied_ids" in t and re.search(rf"""ref\(\s*['"]{re.escape(group)}['"]""", t):
            return True
    return False


# ── access-group: writes only a group that may do them reaches ──
def _guarded_write(body, target, op, acc, implied):
    """Every write of `target` in the method sits under `if ...has_group('G')` where G (with what it implies) holds the
    right: other users never run it (industry_fsm_report project_task.py action_fsm_worksheet creates the load wizard
    only for industry_fsm.group_fsm_manager, which implies project.group_project_manager, the wizard's ACL group)."""
    try:
        tree = ast.parse(textwrap.dedent(body))
    except SyntaxError:
        return False
    spans = [(closure(implied, {g}), n.body[0].lineno, max(getattr(x, "end_lineno", 0) or 0 for x in n.body))
             for n in ast.walk(tree) if isinstance(n, ast.If)
             for g in re.findall(r"has_group\(\s*['\"]([\w.]+)['\"]", ast.unparse(n.test))]
    verb = dict(c="create", u="write", d="unlink")[op]
    lines = [textwrap.dedent(body)[:m.start()].count("\n") + 1 for m in ENV_WRITE.finditer(textwrap.dedent(body))
             if m.group(1) == target and m.group(3) == verb]
    return bool(lines) and all(any(a <= ln <= b and _can(acc, target, c, op) for c, a, b in spans) for ln in lines)


def _menus_grant(ix, moddir, vfs, model, target, op, acc, implied):
    """A wizard no menu opens and no binding (Action menu) offers is reached through the module's own screens only:
    when every menu of the module sits under a menu (itself or a parent) whose groups may do the write, so does
    everyone who reaches the wizard (esg_hr_fleet's commuting wizard, opened from its report under the ESG root menu of
    esg.esg_group_user, which may create esg.other.emission). A bound wizard (hr_payroll's salary increase on
    hr.employee) is reached from another app: not this case."""
    if model not in _transients(moddir, vfs):
        return False
    to_model, menus, chain = _model_menus(ix, moddir)
    mod = os.path.basename(moddir.rstrip("/"))
    if model in to_model or re.search(r"binding_model_id", __import__("odoo_agent.verify_quality",
                                                                     fromlist=["x"])._module_xml(moddir)):
        return False
    own = [chain(mid) for mid, a in menus.items() if mid.startswith(mod + ".") and a["action"]]
    return bool(own) and all(any(all(_can(acc, target, closure(implied, {h}), op) for h in need) for need in ch)
                             for ch in own)


# ── access-group: entries the module itself gates on the right ──
def _access_tested(moddir, vfs, target, op):
    """The module's Python asks env['target'].has_access('<op>') (or check_access_rights): it hides or refuses the
    entry for users without that right."""
    from .verify_module import _module_py_text
    verb = dict(c="create", u="write", d="unlink")[op]
    pat = re.compile(rf"""env\[\s*['"]{re.escape(target)}['"]\s*\](?:\.\w+\([^()]*\))*\."""
                     rf"""(?:has_access|check_access_rights|check_access)\(\s*['"]{verb}['"]""")
    return any(pat.search(t) for _p, t in _module_py_text(moddir, vfs))
