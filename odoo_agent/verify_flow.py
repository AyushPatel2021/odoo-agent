"""Checks for NEW modules that call the outside world (a phone call, an AI service, a webhook): the gaps that
install fine and break on the first real call. All facts come from THIS checkout or from the module itself.

  api           request.<attr> that no code of this checkout uses (request.jsonrequest is gone in 20)
  api           a field name in an env['model'].create / write dict that the model does not have (tests included)
  call-flow     the call's reply only speaks: nothing listens to the customer or connects the AI
  not-sent      a prompt built into a local variable that is never used, or only logged
  webhook       a Twilio callback route that never checks X-Twilio-Signature
  cron-tz       calling hours checked with self.env.user.tz inside a scheduled job (the job's user, not the salesperson)
"""
import ast
import difflib
import functools
import os
import re
import subprocess

from .cmd_where import all_member_names, chain_models, member_hits, own_classes
from .verify_cr import stored_before, unstored_msg
from .verify_framework import _read


ENV_MODEL = re.compile(r"env\[\s*['\"]([\w.]+)['\"]\s*\](?:\.\w+\([^()]*\))*\.(?:create|write)$")


@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo      # per edit = a new process (speed)
def popped_keys(src):
    """Keys core create / write take out of the values before saving (account.payment 'write_off_line_vals'):
    passing them is valid even though they are not fields."""
    dirs = [os.path.join(src, d) for d in ("odoo", "addons") if os.path.isdir(os.path.join(src, d))]
    rx = r"\b(vals|values|vals_list\[[a-z0-9_]+\]|val|v|data)\.pop\(['\"][a-z_0-9]+['\"]|\bdel (vals|values)\[['\"][a-z_0-9]+['\"]\]"
    r = subprocess.run(["grep", "-rlE", "--include=*.py", rx, *dirs], capture_output=True, text=True)
    out = set()                                       # (model, key): only for the model whose own code pops it
    for f in r.stdout.split():
        text = _read(f)
        models = set(re.findall(r"_(?:name|inherit)\s*=\s*['\"]([\w.]+)['\"]", text))
        keys = {a or b for a, b in re.findall(r"pop\(['\"](\w+)|del (?:vals|values)\[['\"](\w+)", text)}
        out |= {(m, k) for m in models for k in keys}
    return frozenset(out)


@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo
def routed_keys(src):
    """{(model, other model)}: a create / write that passes the values another model has fields for on to that model
    (account.asset._split_assets_variants_vals: account_depreciation_id goes to account.asset.variant), so a key of
    the other model is valid on this one."""
    import glob
    dirs = [d for d in [os.path.join(src, "odoo"), os.path.join(src, "addons")] + glob.glob(os.path.join(src, "enterprise*"))
            if os.path.isdir(d)]
    r = subprocess.run(["grep", "-rlE", "--include=*.py", r"env\[['\"][a-z_.]+['\"]\]\._fields", *dirs],
                       capture_output=True, text=True)
    out = set()
    for f in r.stdout.split():
        for cls in re.split(r"\n(?=class )", _read(f)):
            models = set(re.findall(r"^    _(?:name|inherit)\s*=\s*['\"]([\w.]+)['\"]", cls, re.M))
            for m in re.finditer(r"\n    def \w+\(.*?(?=\n    def |\Z)", cls, re.S):
                body = m.group(0)
                # {k: vals[k] for k in vals if k in variant_fields}, variant_fields from env['x']._fields
                if re.search(r"\{\s*(\w+)\s*:\s*(vals|values)\[\1\]\s+for\s+\1\s+in\s+(vals|values)\s+if\s+\1\s+in\b", body):
                    out |= {(mo, o) for mo in models
                            for o in re.findall(r"env\[['\"]([\w.]+)['\"]\]\._fields", body) if o != mo}
    return frozenset(out)


@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo      # per edit = a new process (speed)
def ignored_keys(src):
    """{key: (file, Odoo's own message)}: values a model's create / write drops with a warning in THIS checkout
    (20: ir.attachment 'datas' -> warnings.warn("Use raw, datas has beeen removed"); values.pop('datas'))."""
    dirs = [os.path.join(src, d) for d in ("odoo", "addons") if os.path.isdir(os.path.join(src, d))]
    r = subprocess.run(["grep", "-rn", "-A2", "--include=*.py", "-E", r"if ['\"]\w+['\"] in (vals|values)\b", *dirs],
                       capture_output=True, text=True)
    out, key = {}, None
    for ln in r.stdout.splitlines():
        m = re.search(r"if ['\"](\w+)['\"] in (?:vals|values)\b", ln)
        if m:
            key = m.group(1)
            continue
        w = re.search(r"warnings\.warn\(\s*['\"]([^'\"]+)", ln)
        if key and w and re.search(r"remov|deprecat|ignor|use ", w.group(1), re.I):
            out.setdefault(key, (os.path.relpath(ln.split("-", 1)[0].split(":", 1)[0], src), w.group(1)))
        if ln == "--":
            key = None
    return out


_SAME_MODEL = {"sudo", "with_context", "with_company", "with_user", "with_env", "with_prefetch", "search", "search_fetch",
               "browse", "create", "new", "exists", "filtered", "filtered_domain", "sorted", "ensure_one", "union"}


def _env_models(fn_src):
    """{variable: model} for `Move = self.env['stock.move']` / `att = request.env['ir.attachment'].sudo()`. Only
    through methods that return the same model: env['website'].viewref(...) is an ir.ui.view, a chart template's
    ref(...) any record (website.py 988, l10n_hu_edi res_company.py 73)."""
    return {m.group(1): m.group(2) for m in re.finditer(
        r"^\s*(\w+)\s*=\s*[\w.]*env\[\s*['\"]([\w.]+)['\"]\s*\]((?:\.\w+\([^()]*\))*)\s*$", fn_src, re.M)
        if all(c in _SAME_MODEL for c in re.findall(r"\.(\w+)\(", m.group(3)))}


def check_create_keys(ix, lines, added, own=(), moddir=None):
    """env['res.users'].create({'groups_id': ...}): a key the model has no field for raises at runtime. Also through a
    variable (Move = self.env['stock.move']; Move.create({...})), inside one2many commands ((0, 0, {...}),
    Command.create({...}): stock.move with 'name' / 'product_uom' on 20), and keys Odoo
    drops with a warning ('datas' on ir.attachment: photos saved as 0 bytes)."""
    from .types import Types
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out, types, seen, ignored = [], Types(ix), set(), ignored_keys(ix.src)
    var_models, var_refs = {}, {}
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        fsrc = ast.get_source_segment(text, fn) or ""
        vm = _env_models(fsrc)
        # the record env.ref returns, never a field read on it (`.product_variant_id` of a template is a product)
        refs = dict(re.findall(r"^\s*(\w+)\s*=\s*self\.env\.ref\(\s*['\"]([\w.]+)['\"][^()]*\)\s*(?:#.*)?$", fsrc, re.M))
        for sub in ast.walk(fn):
            var_models[id(sub)], var_refs[id(sub)] = vm, refs

    def value_model(v, ctx):
        """model of `record.id` when provable: a variable from env.ref('xid'), or env.ref('xid') itself"""
        if not (isinstance(v, ast.Attribute) and v.attr == "id") or not moddir:
            return None
        src_ = ast.get_source_segment(text, v.value) or ""
        m = re.fullmatch(r"self\.env\.ref\(\s*['\"]([\w.]+)['\"]\s*\)", src_)
        xid = m.group(1) if m else (var_refs.get(ctx, {}).get(src_) if isinstance(v.value, ast.Name) else None)
        return _xmlid_model(ix, moddir, xid) if xid else None

    def dict_of(node):
        """{...} itself, or the dict a variable holds: `vals = {...}` assigned once in the same function
        ((0, 0, move_vals) in a picking's move_ids)"""
        if isinstance(node, ast.Dict) or not isinstance(node, ast.Name):
            return node if isinstance(node, ast.Dict) else None
        fn = next((f for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and f.lineno <= node.lineno <= (f.end_lineno or f.lineno)), None)
        found = [a.value for a in ast.walk(fn) if isinstance(a, ast.Assign) and len(a.targets) == 1
                 and getattr(a.targets[0], "id", "") == node.id] if fn else []
        return found[0] if len(found) == 1 and isinstance(found[0], ast.Dict) else None

    def check_dict(model, d, ctx=None):
        for k, v in zip(d.keys, d.values):
            if not (isinstance(k, ast.Constant) and isinstance(k.value, str)):
                continue
            key = k.value
            # a relation filled with a record of another model: product.template id in product_id (MissingError)
            vmodel = value_model(v, ctx)
            target = types.comodel(model, key) if vmodel else None
            # any other model is another table (even product.product delegating to product.template): not this record
            if vmodel and target and vmodel != target and k.lineno in added:
                out.append((k.lineno, "ERROR", "record-type", f"{model}.{key} expects a {target} record, but this is the id "
                            f"of a {vmodel} record (a different table): the line points at a wrong or missing record "
                            f"(MissingError). Use the {target} record (e.g. product.template -> product_variant_id)"))
            # one2many / many2many commands: check the line dicts against the comodel
            for cmd in (v.elts if isinstance(v, (ast.List, ast.Tuple)) else []):
                inner = None
                if isinstance(cmd, ast.Tuple) and len(cmd.elts) == 3:
                    inner = dict_of(cmd.elts[2])
                elif isinstance(cmd, ast.Call) and getattr(cmd.func, "attr", "") == "create" and cmd.args:
                    inner = dict_of(cmd.args[0])
                co = types.comodel(model, key) if inner is not None else None
                if co and own_classes(ix, co):
                    check_dict(co, inner, ctx)
            if k.lineno not in added or (model, key, k.lineno) in seen or key in own or key.startswith("x_"):
                continue
            seen.add((model, key, k.lineno))
            if key in ignored and not member_hits(ix, model, key)[0]:
                f, msg = ignored[key]
                out.append((k.lineno, "ERROR", "api", f"{model}: Odoo ignores {key!r} in this version ({f}: \"{msg}\"): the "
                            "value is silently dropped (a file saved this way is empty). Use what that message names"))
                continue
            if member_hits(ix, model, key)[0] or member_hits(ix, "base", key)[0] or (model, key) in popped_keys(ix.src) \
                    or any(member_hits(ix, o, key)[0] for m_, o in routed_keys(ix.src) if m_ == model) \
                    or _class_assigned(ix, model, key):       # a field of a custom Field class (ai Vector)
                continue
            near = difflib.get_close_matches(key, all_member_names(ix, chain_models(ix, model)), 3, 0.6)
            out.append((k.lineno, "ERROR", "api", f"{model} has no field {key!r} in this Odoo version (renamed or "
                        f"removed?){': closest here: ' + ', '.join(near) if near else ''}: the create / write raises "
                        f"'Invalid field'. Check: odoo-agent where {model} --fields"))

    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args
                and node.func.attr in ("create", "write")):
            continue
        m = ENV_MODEL.search(ast.get_source_segment(text, node.func) or "")
        model = m.group(1) if m else _recv_model(node.func.value, var_models.get(id(node), {}), types)
        if not model or not own_classes(ix, model):
            continue
        arg, dicts = node.args[0], []
        if isinstance(arg, ast.Dict):
            dicts = [arg]
        elif isinstance(arg, (ast.ListComp, ast.GeneratorExp)) and isinstance(arg.elt, ast.Dict):
            dicts = [arg.elt]                             # create([{...} for f in files])
        elif isinstance(arg, ast.Name):                   # vals = [] ... vals.append({...}) ... create(vals)
            fn = next((f for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and f.lineno <= node.lineno <= (f.end_lineno or f.lineno)), None)
            for sub in (ast.walk(fn) if fn else []):
                if isinstance(sub, ast.Call) and getattr(sub.func, "attr", "") == "append" and sub.args \
                        and isinstance(sub.args[0], ast.Dict) and getattr(sub.func.value, "id", "") == arg.id:
                    dicts.append(sub.args[0])
                elif isinstance(sub, ast.Assign) and any(getattr(t, "id", "") == arg.id for t in sub.targets) \
                        and isinstance(sub.value, ast.Dict):
                    dicts.append(sub.value)
        else:
            dicts = [e for e in getattr(arg, "elts", []) if isinstance(e, ast.Dict)]
        for d in dicts:
            check_dict(model, d, id(node))
    return out


KEEP_MODEL = {"sudo", "with_context", "with_company", "with_user", "with_env", "filtered", "filtered_domain", "sorted",
              "exists", "browse", "ensure_one"}


def _recv_model(expr, var_models, types):
    """The model of a write / create receiver: a known variable, then each field of the chain to its comodel
    (`renewal_so.order_line.write` writes sale.order.line, not sale.order); unknown on the way: None. Only the root
    name was read, so line fields were checked against the order (enterprise 20 tests: 20 false 'api' ERRORs)."""
    if isinstance(expr, ast.Name):
        return var_models.get(expr.id)
    if isinstance(expr, ast.Subscript):                                   # recs[0]
        return _recv_model(expr.value, var_models, types)
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and expr.func.attr in KEEP_MODEL:
        return _recv_model(expr.func.value, var_models, types)
    if isinstance(expr, ast.Attribute):
        base = _recv_model(expr.value, var_models, types)
        return types.comodel(base, expr.attr) if base else None
    return None


# ── searches on fields Odoo cannot search; defaults that read this module's new fields on other models ──
SEARCH_CALLS = {"search", "search_count", "search_read", "search_fetch", "_search", "_read_group", "read_group"}
DOMAIN_FIELD = re.compile(r"\(\s*['\"]([\w.]+)['\"]\s*,\s*['\"]")


def delegation_chain(ix, model, depth=0):
    """chain_models + the models reached through a Many2one(..., delegate=True) field (ir.cron -> ir.actions.server on
    18: the cron record READS / WRITES name, code, state of its server action)."""
    out = list(chain_models(ix, model))
    if depth > 3:
        return out
    marks = ",".join("?" * len(out))
    for (code,) in ix.q(f"""select m.code from members m join classes c on c.id=m.class_id join active a using(root, module)
                           where c.model in ({marks}) and m.code like '%delegate=True%'""", out):
        m = re.search(r"Many2one\(\s*(?:comodel_name\s*=\s*)?['\"]([\w.]+)['\"]", code or "")
        if m and m.group(1) not in out:
            out += [x for x in delegation_chain(ix, m.group(1), depth + 1) if x not in out]
    return out


_MDEFS = {}


def _module_field_defs(moddir, vfs):
    """{(model, field): definition source} for every field this module defines (new models and _inherit extensions)."""
    if not vfs and moddir in _MDEFS:
        return _MDEFS[moddir]
    from .verify_module import _module_py_text, _class_models
    defs = _MDEFS[moddir] = {} if not vfs else {}
    for _p, text in _module_py_text(moddir, vfs):
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for cls, model in _class_models(tree):
            for st in cls.body:
                if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name) \
                        and isinstance(st.value, ast.Call) and "fields." in (ast.get_source_segment(text, st.value.func) or ""):
                    defs[(model, st.targets[0].id)] = ast.get_source_segment(text, st.value) or ""
    return defs


@functools.lru_cache(maxsize=4096)
def _def_text(path, start, end):
    """The whole field definition from its source file (the index keeps only its first characters)."""
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            return "".join(f.readlines()[int(start) - 1:int(end)])
    except (OSError, ValueError):
        return ""


def _unsearchable(ix, model, field, mdefs, sort=False):
    """True when every definition of model.field is computed and nothing makes it searchable: not stored, no search=,
    not related=, no compute_sql= (20: searchable in SQL), not company_dependent (stored in jsonb). sort=True: can it
    be in an ORDER BY (a search= method does not make it sortable, odoo20 orm/fields.py:1376)."""
    codes = [_def_text(h.get("file", ""), h.get("start") or h.get("line") or 1, h.get("end") or h.get("line") or 1)
             or h.get("code") or "" for h in member_hits(ix, model, field)[0]]
    codes += [mdefs[(model, field)]] if (model, field) in mdefs else []
    ok = r"\b(related|compute_sql)\s*=|company_dependent\s*=\s*True" if sort else \
        r"\b(search|related|compute_sql)\s*=|company_dependent\s*=\s*True"
    return bool(codes) and all("compute=" in c and not re.search(r"store\s*=\s*['\"]?True", c) and not re.search(
        ok, c) for c in codes)


def _domain_msg(model, field, where):
    return (f"{model}.{field} is computed and not stored (no search=): Odoo cannot search it, so {where}. Store it "
            "(store=True), give it a search= method, or filter the records in Python after the search")


def check_search_domains(ix, lines, added, moddir, vfs):
    """self.search([('phone_blacklisted', '=', False)]) on crm.lead: the field is computed, store=False, no search=,
    so the scheduled job crashes on every run."""
    from .verify_module import _model_at
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    model_at, mdefs, out, funcs = _model_at(lines), None, [], None
    OPS = {"=", "!=", "<", ">", "<=", ">=", "in", "not in", "like", "ilike", "not like", "not ilike", "=like", "=ilike",
           "child_of", "parent_of", "any", "not any"}

    def tuples(node):
        """TOP-LEVEL domain leaves ('field', 'op', value) of a list / Domain([...]) / a & b: not the ones inside a leaf's
        value (('calendar_user_ids', 'not any', [('is_primary', '=', True)]) is about the comodel)."""
        if isinstance(node, ast.BinOp):
            return tuples(node.left) + tuples(node.right)
        if isinstance(node, ast.Call) and node.args and (getattr(node.func, "id", "") == "Domain" or getattr(node.func, "attr", "") == "Domain"):
            return tuples(node.args[0])
        if not isinstance(node, (ast.List, ast.Tuple)):
            return []
        return [el for el in node.elts if isinstance(el, ast.Tuple) and len(el.elts) == 3
                and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in el.elts[:2])
                and el.elts[1].value in OPS]

    def domain_source(node, fn):
        """the domain a search gets: a literal, a local variable assigned in the same function, or one hop into a
        helper of this module that returns it (agent._get_auto_enqueue_lead_domain())"""
        nonlocal funcs
        if isinstance(node, (ast.List, ast.Tuple)):
            return tuples(node)
        if isinstance(node, ast.Name) and fn:
            assigns = [a for a in ast.walk(fn) if isinstance(a, (ast.Assign, ast.AugAssign)) and any(
                isinstance(t, ast.Name) and t.id == node.id for t in (a.targets if isinstance(a, ast.Assign) else [a.target]))]
            return tuples(assigns[0].value) if len(assigns) == 1 else []   # reused for several models: unknown
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if funcs is None:
                from .verify_module import _module_py_text
                funcs = {}
                for _p, t in _module_py_text(moddir, vfs):
                    try:
                        for f in ast.walk(ast.parse(t)):
                            if isinstance(f, ast.FunctionDef):
                                funcs[f.name] = None if f.name in funcs else f   # a name defined twice: ambiguous
                    except SyntaxError:
                        pass
            helper = funcs.get(node.func.attr)
            return [t for r in ast.walk(helper) if isinstance(r, (ast.Return, ast.Assign)) for t in tuples(r.value)] if helper else []
        return []

    enclosing = {}
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        for sub in ast.walk(fn):
            enclosing.setdefault(id(sub), fn)
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in SEARCH_CALLS
                and node.args and node.lineno in added):
            continue
        recv = ast.get_source_segment(text, node.func.value) or ""
        m = re.search(r"env\[\s*['\"]([\w.]+)['\"]\s*\]", recv)
        model = m.group(1) if m else (model_at(node.lineno) if re.match(r"self(\.(sudo|with_context|with_company)\(.*\))*$", recv) else None)
        if not model:
            continue
        seen = set()
        for el in domain_source(node.args[0], enclosing.get(id(node))):
            field = el.elts[0].value.split(".")[0]
            mdefs = mdefs if mdefs is not None else _module_field_defs(moddir, vfs)
            # delegation parents too: ir.cron searches its server action's model_id (delegate=True, base ir_model.py)
            if field not in seen and own_classes(ix, model) and (model, field) not in mdefs and field != "id" \
                    and not field.startswith("x_") \
                    and not any(member_hits(ix, m, field)[0] for m in delegation_chain(ix, model)) \
                    and not member_hits(ix, "base", field)[0] \
                    and not _class_assigned(ix, model, field):       # a field of a custom Field class (ai Vector)
                seen.add(field)
                near = difflib.get_close_matches(field, all_member_names(ix, chain_models(ix, model)), 3, 0.6)
                out.append((node.lineno, "ERROR", "api", f"{model} has no field {field!r} in this Odoo version{': closest here: ' + ', '.join(near) if near else ''}: "
                            f"this {node.func.attr}() raises 'Invalid field' at runtime"))
            if field not in seen and _unsearchable(ix, model, field, mdefs):
                seen.add(field)
                out.append((node.lineno, "ERROR", "search", _domain_msg(model, field, f"this {node.func.attr}() raises at runtime")))
            info = field not in seen and stored_before(ix, model, field)
            if info:
                seen.add(field)
                out.append((node.lineno, "WARN", "search-unstored", unstored_msg(model, field, info)))
    return out


def check_cross_defaults(ix, lines, added, moddir, vfs):
    """default=lambda self: self.env.company.warranty_default_months on product.template, where this module adds
    warranty_default_months to res.company: at install Odoo fills the new column for every existing product and runs the
    default before res.company's new column exists ('column res_company.... does not exist')."""
    from .verify_module import _model_at
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    mdefs, model_at, out = _module_field_defs(moddir, vfs), _model_at(lines), []
    from .verify_module import _module_py_text
    new_models = {m for _p, t in _module_py_text(moddir, vfs)      # _name = ... in this module: no rows yet
                  for m in re.findall(r"^\s+_name\s*=\s*['\"]([\w.]+)['\"]", t, re.M)}
    funcs, order = {f.name: f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)}, None
    # names bound to imported modules: fields.Date.today().year is a date's attribute, not a field read
    # (l10n_ch_hr_payroll_elm_transmission import tax rates wizard: default=lambda self: fields.Date.today().year)
    mods = {(a.asname or a.name).split(".")[0] for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
            for a in n.names}
    # a wizard's rows live an hour (TransientModel vacuum): at install there are none to fill, like a new model
    # (l10n_nl_reports_sbr_status_info tax report wizard: password default reads the company's new field)
    transient = [(c.lineno, c.end_lineno or c.lineno) for c in ast.walk(tree) if isinstance(c, ast.ClassDef)
                 and any("TransientModel" in ast.unparse(b) for b in c.bases)]
    for st in ast.walk(tree):
        if not (isinstance(st, ast.Assign) and isinstance(st.value, ast.Call) and st.lineno in added
                and "fields." in (ast.get_source_segment(text, st.value.func) or "")):
            continue
        here = model_at(st.lineno)
        if not here or here in new_models or not own_classes(ix, here) or any(a <= st.lineno <= b for a, b in transient):
            continue                                  # a NEW model has no rows at install: its defaults run later
        if not _has_column(ast.get_source_segment(text, st.value) or ""):
            continue                                  # no column of its own: Odoo never fills it with the default
        name = st.targets[0].id if isinstance(st.targets[0], ast.Name) else None
        if name and any(h["module"] != os.path.basename(moddir) for h in member_hits(ix, here, name)[0]):
            continue                                  # the field exists already: no new column, no default run
        order = order if order is not None else _model_init_order(moddir, vfs)
        for kw in st.value.keywords:
            if kw.arg != "default":
                continue
            node = kw.value
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in funcs:
                node = funcs[node.value]                  # default='_default_months'
            # without its strings: env['loyalty.program'] reads no field 'program'
            src = _mask_strings(ast.get_source_segment(text, node) or "")
            # source order, not set order: one run and the next name the same field. `.ref(` is a call, not a field
            calls = {id(c.func) for c in ast.walk(node) if isinstance(c, ast.Call)}

            def root(a):
                while isinstance(a, (ast.Attribute, ast.Call, ast.Subscript)):
                    a = a.func if isinstance(a, ast.Call) else a.value
                return a.id if isinstance(a, ast.Name) else None
            reads = {a.attr for a in ast.walk(node) if isinstance(a, ast.Attribute) and id(a) not in calls
                     and root(a) not in mods}
            for attr in (x for x in dict.fromkeys(re.findall(r"\.(\w+)\b(?!\s*\()", src)) if x in reads):
                owners = [m for (m, f) in sorted(mdefs) if f == attr and m != here and own_classes(ix, m)
                          and m != "res.config.settings"   # settings are transient: no column filled at install
                          and _has_column(mdefs[(m, f)])
                          # Odoo creates the tables in the order the module defines its classes
                          # (registry.load, registry.init_models): a model defined earlier has its column already
                          and not (m in order and here in order and order.index(m) < order.index(here))]
                # env.company.x reads res.company.x, whatever other model of the module has an x
                if re.search(r"(?:env\.compan(?:y|ies)|company_id)\.%s\b" % attr, src):
                    owners = [m for m in owners if m == "res.company"]
                elif re.search(r"env\.user\.%s\b" % attr, src):
                    owners = [m for m in owners if m == "res.users"]
                if owners:
                    out.append((st.lineno, "ERROR", "load-order", f"this default reads {owners[0]}.{attr}, a field this module "
                                f"adds to {owners[0]}: at install Odoo runs the default for every existing {here} record "
                                f"before {owners[0]}'s new column exists, so the install fails. Use a plain default "
                                "(the value itself) or compute it lazily (a compute / onchange), not in default="))
                    break
    return out


FRAMEWORK_ATTRS = {"id", "ids", "env", "pool", "display_name", "create_date", "write_date", "create_uid", "write_uid"}


def _mask_strings(text):
    """The code with every string literal and comment blanked (same length, same lines): docstrings say 'picking.
    Returned serials ...', which is not a read of 'Returned'."""
    import io
    import tokenize
    rows = text.split("\n")
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type not in (tokenize.STRING, tokenize.COMMENT) + tuple(getattr(tokenize, n) for n in
                                ("FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END") if hasattr(tokenize, n)):
                continue
            (sr, sc), (er, ec) = tok.start, tok.end
            for r in range(sr, er + 1):
                a, b = (sc if r == sr else 0), (ec if r == er else len(rows[r - 1]))
                rows[r - 1] = rows[r - 1][:a] + " " * (b - a) + rows[r - 1][b:]
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    return "\n".join(rows)


def _xmlid_model(ix, moddir, xmlid):
    """Model of the record behind env.ref('mod.name'): the module's own XML first, then the index."""
    mod, _, name = xmlid.rpartition(".")
    if not mod or mod == os.path.basename(moddir):
        for root, _d, files in os.walk(moddir):
            for f in files:
                if f.endswith(".xml"):
                    m = re.search(rf'<record\s+id="{re.escape(name)}"\s+model="([\w.]+)"|<record\s+model="([\w.]+)"\s+id="{re.escape(name)}"',
                                  open(os.path.join(root, f), encoding="utf-8", errors="ignore").read())
                    if m:
                        return m.group(1) or m.group(2)
    rows = ix.q("select model from records where xid=? and model is not null limit 1", [xmlid if mod else f"{os.path.basename(moddir)}.{name}"])
    return rows[0][0] if rows else None


def check_field_reads(ix, lines, added, moddir, vfs):
    """self.env.user.groups_id (20: group_ids), group.users (user_ids), lead.mobile (gone from crm.lead in 20): a read of
    a field the record's model does not have raises AttributeError when the line runs (schedulers and portal pages)."""
    from .types import Types, RE_STEP, full_expr, plain_vars
    from .verify_module import _class_models, framework_method
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    types, mdefs, out, seen = Types(ix), _module_field_defs(moddir, vfs), [], set()
    masked = _mask_strings(text).split("\n")
    own_fields = {f for (_m, f) in mdefs}
    for cls, model in _class_models(tree):
        if any("AbstractModel" in (ast.get_source_segment(text, b_) or "") for b_ in cls.bases):
            continue                                  # a mixin reads fields the models using it provide
        class_attrs = {t.id for st in cls.body if isinstance(st, (ast.Assign, ast.AnnAssign))
                       for t in (st.targets if isinstance(st, ast.Assign) else [st.target]) if isinstance(t, ast.Name)} \
            | {f.name for f in cls.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}   # constants, properties
        inner = {id(f) for c in ast.walk(cls) if isinstance(c, ast.ClassDef) and c is not cls for f in ast.walk(c)}
        for fn in (n for n in ast.walk(cls) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and id(n) not in inner):
            if not any(ln in added for ln in range(fn.lineno, (fn.end_lineno or fn.lineno) + 1)):
                continue
            body = "\n".join(masked[fn.lineno - 1:fn.end_lineno])
            # env.ref('mod.xmlid') -> a root typed by that record's model (its string was blanked: use the raw span)
            refs, raw = {}, "\n".join(lines[fn.lineno - 1:fn.end_lineno])
            for i, xid in enumerate(dict.fromkeys(re.findall(r"\bself\.env\.ref\(\s*['\"]([\w.]+)['\"]\s*\)", raw))):
                rm = _xmlid_model(ix, moddir, xid)
                if not rm:
                    continue
                refs[f"__ref{i}"] = rm
                for mm in reversed(list(re.finditer(rf"\bself\.env\.ref\(\s*['\"]{re.escape(xid)}['\"]\s*\)", raw))):
                    body = body[:mm.start()] + _same_lines(f"__ref{i}", raw[mm.start():mm.end()]) + body[mm.end():]
            # env['x'] (string blanked too) -> a root typed x: `env['x'].search([]).filtered(lambda p: p.bad)`
            envs = {}
            for mm in reversed(list(re.finditer(r"(?<![\w.])(?:\w+\.)?env\[\s*['\"]([\w.]+)['\"]\s*\]", raw))):
                name = envs.setdefault(mm.group(1), f"__env{len(envs)}")
                if len(name) <= mm.end() - mm.start():
                    body = body[:mm.start()] + _same_lines(name, raw[mm.start():mm.end()]) + body[mm.end():]
            refs.update({v: k for k, v in envs.items()})
            # after the refs (same offsets as raw): env.user / env.company roots
            body = re.sub(r"\bself\.env\.user\b", "__env_user", re.sub(r"\bself\.env\.company\b", "__env_company", body))
            # a class with no model (a TransactionCase) still reads records of env['x'] / env.ref / env.user: a test read
            # mail.mail.mail_template_id in a lambda and learned it from the test run
            roots = {**({"self": model} if model else {}), "__env_user": "res.users", "__env_company": "res.company", **refs}
            for _ in range(3):                            # variables built on those roots (as Types.roots does)
                for mm in re.finditer(r"(?:\bfor\s+(\w+)\s+in\s+(.+?):\s*$|^[ \t]*(\w+)\s*=\s*(?!=)(.+)$)", body, re.M):
                    var, expr = (mm.group(1), mm.group(2)) if mm.group(1) else (mm.group(3), full_expr(body, *mm.span(4)))
                    if var and var not in roots and var not in plain_vars(body) and (t := types.expr_model(expr, roots)):
                        roots[var] = t
            # a name bound again to something else (`for line in self.line_ids` ... `for line in lines` of dicts:
            # enterprise 20 account_report.py) has no one model: not typed, else its dict keys read as missing fields
            for mm in re.finditer(r"(?:\bfor\s+(\w+)\s+in\s+(.+?):\s*$|^[ \t]*(\w+)\s*=\s*(?!=)(.+)$)", body, re.M):
                var, expr = (mm.group(1), mm.group(2)) if mm.group(1) else (mm.group(3), full_expr(body, *mm.span(4)))
                if var in roots and var not in ("self", "__env_user", "__env_company") and not var.startswith("__ref") \
                        and types.expr_model(expr, roots) != roots[var]:
                    roots[var] = None
            # the same for a loop whose iterable spans lines (the regex above sees one line): enterprise 20
            # l10n_be_274_XX.py `for line in self.line_ids` then `for line in self.env['hr.payslip.line'].search(\n...)`
            for lp in ast.walk(fn):
                if isinstance(lp, ast.For) and isinstance(lp.target, ast.Name) and roots.get(lp.target.id) \
                        and lp.target.id != "self" and lp.iter.end_lineno != lp.iter.lineno \
                        and types.expr_model(ast.unparse(lp.iter), roots) != roots[lp.target.id]:
                    roots[lp.target.id] = None
            # a parameter is bound at entry to a value of unknown model (`def f(self, leave)` ... `for leave in
            # hr_leaves:` later: enterprise 19 l10n_be_hr_payroll hr_version.py reads the parameter's holiday_id first)
            for a in fn.args.posonlyargs + fn.args.args[1:] + fn.args.kwonlyargs:
                if a.arg in roots and a.arg != "self":
                    roots[a.arg] = None
            # a comprehension binds it too (`any(c.field_expr for c in domain.iter_conditions())` beside `c = ...`)
            for mm in re.finditer(r"(?<=[^\s:])\s+for\s+(\w+)\s+in\s+([^\n]+)", body):
                var = mm.group(1)
                if roots.get(var) and var != "self" and types.expr_model(re.split(r"\s+if\s+|[)\]}]\s*$", mm.group(2))[0], roots) != roots[var]:
                    roots[var] = None
            roots = {k: v for k, v in roots.items() if v}
            # `self.order_line.filtered(lambda l: l.x)`: l is a sale.order.line inside the lambda
            roots.update(types.lambda_roots(body, roots, plain_vars(body)))
            roots = {k: v for k, v in roots.items() if v}
            if not roots:
                continue                                  # a class with no model: nothing to type
            names = "|".join(sorted(map(re.escape, roots), key=len, reverse=True))
            from .verify_traps2 import dead_lines
            dead = dead_lines(raw, fn.lineno) | _other_self_lines(fn)
            # Odoo's own code, where every caller is in sight: a method never called on this model does not run
            # (pos_stock _get_rounding_difference_vals); a fallback after a value that is always set does not either
            # (hr_leave `employee_id.name or category_id.name`, hr_applicant `display_name or name`)
            from .odoo_verdicts import odoo_own
            in_checkout = ix is not None and odoo_own(moddir, getattr(ix, "src", None))
            safe = _fallback_spans(fn, roots, types, ix) if in_checkout else []
            runs = None                                   # asked only when a finding would be given (a checkout grep)
            for off, line in enumerate(body.split("\n")):
                ln = fn.lineno + off
                if ln not in added or ln in dead:
                    continue
                code = line.split("#")[0]
                for mm in re.finditer(rf"(?<![\w.])({names})\b", code):
                    if any(a <= (ln, mm.start()) < b for a, b in safe):
                        continue
                    cur, pos = roots[mm.group(1)], mm.end()
                    while cur:
                        step = RE_STEP.match(code, pos)
                        if not step or code[step.start():step.start() + 1] != "." and not code[pos:].lstrip().startswith("."):
                            break
                        name, pos = step.group(1), step.end()
                        if (cur, name) == ("uom.uom", "rounding"):
                            break                     # verify_version_api uom-rounding says it, with the 20 replacement
                        if name.startswith("x_"):
                            break                     # a custom field made at runtime (Studio / ir.model.fields: approvals tests)
                        if code[pos:pos + 1] == "(" or name.startswith("_") or name in FRAMEWORK_ATTRS \
                                or name.isupper() or name in class_attrs:
                            break                     # a call (check_api's job), private / framework
                        if any(member_hits(ix, m, name)[0] for m in delegation_chain(ix, cur)) or member_hits(ix, "base", name)[0] \
                                or framework_method(ix, name):     # delegation parents (_inherits) included
                            cur = types.comodel(cur, name)
                            continue
                        # a name the module defines (on any of its models) only after the model's own fields: the
                        # module's partner_id on voice.call stopped crm.lead's self.partner_id.mobile (gone in 19+)
                        if name in own_fields:
                            break
                        if (cur, name, ln) not in seen and own_classes(ix, cur) and not _class_assigned(ix, cur, name):
                            if runs is None:
                                runs = not (in_checkout and _never_runs(ix, fn.name, model))
                            if not runs:
                                break
                            from .odoo_verdicts import FIELDS, verified
                            if in_checkout and verified(FIELDS, os.path.basename(moddir), cur, fn.name, name, moddir, ix.src):
                                break
                            seen.add((cur, name, ln))
                            near = difflib.get_close_matches(name, all_member_names(ix, chain_models(ix, cur)), 3, 0.6)
                            out.append((ln, "ERROR", "api", f"{cur} has no field {name!r} in this Odoo version (renamed or "
                                        f"removed?){': closest here: ' + ', '.join(near) if near else ''}: reading it raises "
                                        f"AttributeError. Check: odoo-agent where {cur} --fields"))
                        break
    return out


def _same_lines(name, span):
    """`name` in place of `span`, same length and same line breaks: a self.env.ref(\n'x.y'\n) over three lines made
    every later finding of the method 2 lines early (enterprise 20 l10n_za_hr_payroll_account test_salary_rules.py)."""
    n = span.count("\n")
    return name + "\n" * n + " " * (len(span) - len(name) - n)


def _never_runs(ix, name, model):
    from .verify_traps2 import never_runs_on, _IX
    _IX[id(ix)] = ix
    return never_runs_on(ix.src, name, model, id(ix))


def _always_set(expr, roots, types, ix):
    """`x.display_name`, or a chain of required Many2one fields ending in the record's required name."""
    t = ast.unparse(expr)
    if re.fullmatch(r"[\w.]+\.display_name", t):
        return True
    parts = t.split(".")
    cur = roots.get(parts[0])
    if not cur or len(parts) < 2:
        return False
    for f in parts[1:]:
        code = " ".join(c for (c,) in ix.q("select m.code from members m join classes c on c.id = m.class_id "
                                             "where c.model = ? and m.name = ? and m.kind != 'method'", (cur, f)))
        if not re.search(r"required\s*=\s*True", code) and not (f == "name" and "related=" in code):
            return False
        cur = types.comodel(cur, f)
    return True


def _fallback_spans(fn, roots, types, ix):
    """((line, col), (line, col)) spans that run only when a value that is always set is empty: never."""
    out = []
    for node in ast.walk(fn):
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) and _always_set(node.values[0], roots, types, ix):
            for v in node.values[1:]:
                out.append(((v.lineno, v.col_offset), (v.end_lineno, v.end_col_offset)))
        elif isinstance(node, ast.IfExp) and _always_set(node.test, roots, types, ix):
            o = node.orelse
            out.append(((o.lineno, o.col_offset), (o.end_lineno, o.end_col_offset)))
    return out


def _other_self_lines(fn):
    """Lines of fn where self is not the class's record: a class defined inside the method (stock_quant.py
    PriorityQueue: self.elements), a block run only for another model (`if self._name == 'hr.job':` in a mixin)."""
    out = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.ClassDef) or (isinstance(node, ast.If) and re.search(
                r"\bself\._name\s*(==|\bin\b)", ast.unparse(node.test))):
            out.update(range(node.lineno, node.end_lineno + 1))
    return out


def _class_assigned(ix, model, name):
    """A class of the model's chain assigns `name` in its body: a field of a Field class the index does not know as
    one (enterprise 19 ai.embedding `embedding_vector = Vector(size=1536)`), so it exists."""
    models = chain_models(ix, model)
    pat = re.compile(rf"^    {re.escape(name)}\s*(?::[^=\n]*)?=(?!=)", re.M)   # ponytail: a class body at 4 spaces
    for file, line, end in ix.q(f"select file, line, end from classes where model in ({','.join('?' * len(models))})", models):
        try:
            if pat.search("".join(open(file, encoding="utf-8", errors="ignore").readlines()[line:end])):
                return True
        except OSError:
            continue
    return False


def check_markup(lines, added):
    """message_post(body="<p>Done</p>") with a plain str: Odoo escapes it, the chatter shows the tags as text.
    Markup(f"<b>{customer_text}</b>"): the value is NOT escaped, so user text becomes HTML (XSS)."""
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and node.lineno in added):
            continue
        fname = getattr(node.func, "attr", "") or getattr(node.func, "id", "")
        # an f-string that only splices fixed text (a literal, a choice of literals, a translated constant) holds no
        # user value; the values go through Markup's own % later (l10n_be_reports account_report.py VAT XML,
        # whatsapp discuss_channel.py `{_("joined the channel")}`)
        if fname == "Markup" and node.args and isinstance(node.args[0], ast.JoinedStr) and all(
                _fixed_text(v.value) for v in node.args[0].values if isinstance(v, ast.FormattedValue)):
            continue
        if fname == "Markup" and node.args and (isinstance(node.args[0], ast.JoinedStr) or isinstance(node.args[0], ast.BinOp)
                                               or (isinstance(node.args[0], ast.Call) and getattr(node.args[0].func, "attr", "") == "format")):
            out.append((node.lineno, "WARN", "xss", "Markup() around an f-string / % / .format(): the values inside are NOT "
                        "escaped, so text from users becomes HTML. Write Markup(\"<b>{}</b>\").format(value) (format on the "
                        "Markup escapes each value)"))
        if fname in ("message_post", "_message_log", "message_notify"):
            for kw in node.keywords:
                v = kw.value
                # body=body, built a few lines above as an f-string with tags
                if isinstance(v, ast.Name):
                    built = [a.value for a in ast.walk(tree) if isinstance(a, ast.Assign) and a.lineno < node.lineno
                             and any(isinstance(t, ast.Name) and t.id == v.id for t in a.targets)]
                    if built and not re.search(r"\bMarkup\b", ast.get_source_segment(text, built[-1]) or ""):
                        v = built[-1].elts[0] if isinstance(built[-1], ast.Tuple) and built[-1].elts else built[-1]
                        while isinstance(v, ast.BinOp):     # 'a' + f'b' + ...
                            v = v.left
                if kw.arg == "body" and (isinstance(v, ast.JoinedStr) or isinstance(v, ast.Constant) and isinstance(v.value, str)) \
                        and re.search(r"<(p|b|br|ul|li|strong|i|a|div|span|table)\b", ast.get_source_segment(text, v) or ""):
                    out.append((node.lineno, "WARN", "markup", f"{fname}(body=...) gets a plain str with HTML tags: Odoo escapes "
                                "it and the chatter shows the tags as text. Build it with markupsafe.Markup (values via "
                                ".format so they stay escaped)"))
    return out


def _fixed_text(v):
    """v is fixed text: a literal, `a if c else b` of fixed texts, or _("literal") / env._("literal")."""
    if isinstance(v, ast.Constant):
        return True
    if isinstance(v, ast.IfExp):
        return _fixed_text(v.body) and _fixed_text(v.orelse)
    return isinstance(v, ast.Call) and (getattr(v.func, "id", "") == "_" or getattr(v.func, "attr", "") == "_") \
        and not v.keywords and all(isinstance(a, ast.Constant) for a in v.args)


def _guarded(fn, *args):
    """One check's bug must not silence the others (a crash used to drop every finding of the file)."""
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001
        if os.environ.get("ODOO_AGENT_DEBUG"):
            import traceback
            traceback.print_exc()
        return []


def check_flow(ix, path, lines, added, moddir, vfs, new_module, own):
    """Entry point from verify_module.check_new_code for .py files."""
    from .verify_calls import (check_cron_user_tz, check_join_mapped, check_twilio_signature, check_unused_prompt,
                               check_voice_reply)
    from .verify_framework import (check_env_methods, check_forbidden_params, check_framework_names, check_odoo_imports,
                                   check_request_attrs)
    out = _guarded(check_request_attrs, ix, lines, added) + _guarded(check_search_domains, ix, lines, added, moddir, vfs) \
        + _guarded(check_framework_names, ix, lines, added) + _guarded(check_forbidden_params, ix, lines, added) \
        + _guarded(check_odoo_imports, ix, lines, added) + _guarded(check_env_methods, ix, lines, added, moddir, vfs)
    from .verify_removed import check_removed_names
    out += _guarded(check_removed_names, ix, lines, added, moddir, vfs, path)
    if not new_module:
        return out                       # core tests create on fields made on the fly: 40 false alarms on core
    out += _guarded(check_create_keys, ix, lines, added, own, moddir)
    out += _guarded(check_cross_defaults, ix, lines, added, moddir, vfs)
    out += _guarded(check_field_reads, ix, lines, added, moddir, vfs)
    if "/tests/" in path:
        return out                      # tests may post any body; their HTML never reaches a user
    out += _guarded(check_markup, lines, added)
    from .verify_module import _module_py_text
    texts = [t for p, t in _module_py_text(moddir, vfs) if "/tests/" not in p]
    module_text = "\n".join(texts)
    out += _guarded(check_voice_reply, lines, added, module_text, texts)
    out += _guarded(check_unused_prompt, lines, added)
    out += _guarded(check_twilio_signature, lines, added, module_text)
    out += _guarded(check_cron_user_tz, lines, added, moddir, texts)
    out += _guarded(check_join_mapped, lines, added, moddir, vfs, ix)
    return out


# the checks moved to verify_calls / verify_data / verify_framework stay reachable as verify_flow.<name>
def __getattr__(name):
    import importlib
    for mod in ("verify_data", "verify_calls", "verify_framework"):
        m = importlib.import_module(f".{mod}", __package__)
        if hasattr(m, name):
            return getattr(m, name)
    raise AttributeError(name)


def _has_column(field_src):
    """Whether a field definition gets a column that Odoo fills for existing rows at install. One2many / Many2many
    (fields_relational.py update_db) and non-stored fields (a compute or related without store=True, store=False,
    company_default_for) have none, so a default on them never runs there and a field read from them reads no column."""
    if re.match(r"\s*fields\.(One2many|Many2many)\b", field_src) or re.search(r"\bstore\s*=\s*False", field_src):
        return False
    return not re.search(r"\b(compute|related)\s*=|company_default_for\(", field_src) or \
        bool(re.search(r"\bstore\s*=\s*True", field_src))


def _model_init_order(moddir, vfs):
    """The models of a module in the order Odoo initializes their tables at install: class definition order, which
    follows the imports from the module's __init__.py (MetaModel._module_to_models__, then registry.init_models)."""
    from .verify_module import _class_models
    order, seen = [], set()

    def visit(path):
        if path in seen:
            return
        seen.add(path)
        try:
            tree = ast.parse("\n".join(vfs[path]) if path in vfs else open(path, encoding="utf-8").read())
        except (OSError, SyntaxError, ValueError):
            return
        models = dict(_class_models(tree))
        here = os.path.dirname(path)
        for st in tree.body:
            if isinstance(st, ast.ImportFrom) and st.level == 1:
                for sub in ([st.module] if st.module else [a.name for a in st.names]):
                    base = os.path.join(here, *sub.split("."))
                    visit(os.path.join(base, "__init__.py") if os.path.isdir(base) or base + "/__init__.py" in vfs
                          else base + ".py")
            elif isinstance(st, ast.ClassDef) and models.get(st) and models[st] not in order:
                order.append(models[st])

    visit(os.path.join(moddir, "__init__.py"))
    return order
