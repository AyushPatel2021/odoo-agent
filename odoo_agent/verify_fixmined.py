"""Checks learned from bugs Odoo itself fixed (small [FIX] commits), so the same mistake is found again elsewhere.

  create-self-records   in create() (@api.model_create_multi / @api.model) `self` is the empty model, the new records
                        are what super().create() returned: remove_to_compute(field, self), self.write(),
                        self._compute_x(), `for r in self` act on no record (base_vat res_partner.py create)
  env-company-record    a method of a model with its own company_id that works on several records (for r in self,
                        self.filtered) switches on a module's company setting read from self.env.company
                        (`if self.env.company.x == 'auto_send'`): records of another company get the active
                        company's behaviour (hr_expense_extract hr_expense.py)
  param-no-sudo         ir.config_parameter read of a base key (database.*, web.base.url) without sudo(): only
                        Settings admins may read it, every other user gets an AccessError
                        (l10n_fr_pdp account_edi_proxy_user.py)
  sequence-default-company  next_by_code('x') where this module's data creates sequence x with no company_id field:
                        the record takes the installing company (ir.sequence default env.company), next_by_code only
                        finds sequences of the current company or of none, so other companies get no number
                        (delivery_dhl_rest dhl_request.py)
"""
import ast
import glob
import os
import re

CREATE_DECOS = {"model", "model_create_multi", "model_create_single"}
# record-only calls on self: on the empty model they do nothing (or raise on ensure_one / message_post)
RECORD_CALLS = {"write", "update", "unlink", "filtered", "filtered_domain", "mapped", "sorted", "ensure_one", "exists",
                "modified", "invalidate_recordset", "message_post", "message_subscribe", "_message_log"}
PARAM_GETTERS = {"get_param", "get_str", "get_int", "get_bool", "get_float"}
# methods that run as the superuser (crons run as base.user_root, install hooks get a superuser env)
SU_METHODS = re.compile(r"^(_cron|_gc_|_register_hook$|init$|_auto_init$|_post_init|_pre_init|_uninstall|_install)")


def _deco_names(fn):
    out = set()
    for d in fn.decorator_list:
        d = d.func if isinstance(d, ast.Call) else d
        out.add(d.attr if isinstance(d, ast.Attribute) else getattr(d, "id", ""))
    return out


def _class_models(tree):
    from .verify_module import _class_models as cm
    return cm(tree)


def _touched(fn, added):
    return any(fn.lineno <= ln <= (fn.end_lineno or fn.lineno) for ln in added)


def _is_self(n):
    return isinstance(n, ast.Name) and n.id == "self"


# ── create-self-records | base_vat res_partner.py: remove_to_compute(..., self) after res = super().create() ──
def _create_self(fn):
    hits = []
    for n in ast.walk(fn):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            a = n.func.attr
            if a in ("remove_to_compute", "add_to_compute") and len(n.args) >= 2 and _is_self(n.args[1]):
                hits.append((n.lineno, f"{a}(..., self)"))
            # a compute / inverse method takes no argument; self._compute_reference(code, **values) is a helper
            # returning a value (payment payment_transaction.py create, base ir_ui_menu.py create)
            elif _is_self(n.func.value) and (a in RECORD_CALLS or a.startswith(("_compute_", "_inverse_"))
                                             and not n.args and not n.keywords):
                hits.append((n.lineno, f"self.{a}()"))
        elif isinstance(n, ast.Attribute) and _is_self(n.value) and n.attr in ("ids", "_ids") \
                and isinstance(n.ctx, ast.Load):
            hits.append((n.lineno, f"self.{n.attr}"))
        elif isinstance(n, (ast.For, ast.comprehension)) and _is_self(n.iter):
            hits.append((getattr(n, "lineno", None) or n.iter.lineno, "for ... in self"))
    return hits


def check_create_self(tree, added):
    out = []
    for cls, model in _class_models(tree):
        if not model:
            continue
        for fn in cls.body:
            if not (isinstance(fn, ast.FunctionDef) and fn.name == "create" and _deco_names(fn) & CREATE_DECOS
                    and _touched(fn, added)):
                continue
            for ln, what in _create_self(fn):
                if ln in added:
                    out.append((ln, "ERROR", "create-self-records",
                                f"{what} in create(): self is the empty model here, the new records are what "
                                "super().create() returned, so this acts on no record. Use those records "
                                "(res = super().create(vals_list); ... res ...)"))
    return out


# ── env-company-record | hr_expense_extract hr_expense.py: `if self.env.company.<setting>` decided for expenses of
# every company; fixed to e.company_id.<setting> ──
def _model_has_company(ix, model, cls):
    """The model has its own company_id field: declared in this class, or anywhere in its chain (index)."""
    if any(isinstance(s, ast.Assign) and any(getattr(t, "id", "") == "company_id" for t in s.targets) for s in cls.body):
        return True
    if ix is None or not model:
        return False
    from .cmd_where import member_hits
    return any(h["kind"] != "method" for h in member_hits(ix, model, "company_id")[0])


def _company_setting(ix, attr, moddir):
    """attr is a field a module adds to res.company (a feature setting), not one of base's own (id, currency_id,
    country_id, partner_id: the active company's identity, often meant)."""
    if moddir:
        for f in glob.glob(os.path.join(moddir, "**", "*.py"), recursive=True):
            text = open(f, encoding="utf-8", errors="ignore").read()
            if re.search(r"_inherit\s*=\s*['\"]res\.company['\"]", text) and re.search(rf"^\s+{attr}\s*=\s*fields\.", text, re.M):
                return True
    if ix is None:
        return False
    from .cmd_where import member_hits
    return any(h["kind"] != "method" and h["module"] != "base" and h["model"] == "res.company"
               for h in member_hits(ix, "res.company", attr)[0])


def _env_company_attr(n):
    """self.env.company.<attr> -> attr, else None."""
    if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Attribute) and n.value.attr == "company" \
            and isinstance(n.value.value, ast.Attribute) and n.value.value.attr == "env" and _is_self(n.value.value.value):
        return n.attr
    return None


def _fallbacks(fn):
    """ids of nodes inside the fallback of an `or` (move.journal_id.incoterm or self.env.company.incoterm_id): the
    active company's value only when the record has none (stock_account product.py, delivery_dhl delivery_dhl.py)."""
    out = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.BoolOp) and isinstance(n.op, ast.Or):
            for v in n.values[1:]:
                out |= {id(x) for x in ast.walk(v)}
        elif isinstance(n, ast.IfExp):
            out |= {id(x) for x in ast.walk(n.orelse)}
    return out


def _per_record(fn):
    """The method works on several records: `for x in self`, self.filtered(...), self.mapped(...)."""
    return any(isinstance(n, (ast.For, ast.comprehension)) and _is_self(n.iter)
               or isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and _is_self(n.func.value)
               and n.func.attr in ("filtered", "mapped", "grouped")
               for n in ast.walk(fn))


def _decides(fn):
    """ids of env.company reads used as a switch: compared to a literal (`== 'auto_send'`, `in ('manual', 'auto')`) or
    tested for truth in an if. The value itself used as data (a calendar, a unit, a timezone for a planning view) is
    often meant to be the active company's (project_enterprise project_task.py, timesheet_grid hr_employee.py)."""
    out = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Compare) and len(n.ops) == 1:
            other = n.comparators[0]
            lit = isinstance(other, ast.Constant) and isinstance(other.value, str) or isinstance(other, (ast.Tuple, ast.List)) \
                and other.elts and all(isinstance(e, ast.Constant) for e in other.elts)
            if lit and _env_company_attr(n.left):
                out.add(id(n.left))
        elif isinstance(n, (ast.If, ast.IfExp)):
            tests = n.test.values if isinstance(n.test, ast.BoolOp) else [n.test]
            for t in tests:
                t = t.operand if isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not) else t
                if _env_company_attr(t):
                    out.add(id(t))
    return out


def _with_company_only(tree, name):
    """Every call of this method in the file goes through with_company(...): the caller sets env.company to the
    company meant on purpose (account_inter_company_rules account_move.py _inter_company_create_invoices)."""
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == name]
    return bool(calls) and all("with_company(" in ast.unparse(c.func.value) for c in calls)


def check_env_company(ix, tree, added, moddir):
    out = []
    for cls, model in _class_models(tree):
        # Settings: company_id is env.company there by design
        if not model or model == "res.config.settings":
            continue
        for fn in cls.body:
            # a compute (`_compute_encode_uom_in_days`, @api.depends_context('company')) shows the active company's
            # display setting on purpose (hr_timesheet project_project.py); a default is the active company's
            if not isinstance(fn, ast.FunctionDef) or not _touched(fn, added) \
                    or _deco_names(fn) & (CREATE_DECOS | {"onchange", "depends", "depends_context"}) \
                    or fn.name.startswith(("_default", "default_get", "_get_default", "_compute_")) \
                    or not _per_record(fn):
                continue
            hits = [n for n in ast.walk(fn) if _env_company_attr(n) and n.lineno in added]
            if not hits or not _model_has_company(ix, model, cls):
                continue
            fb, switch = _fallbacks(fn), _decides(fn)
            if _with_company_only(tree, fn.name):
                continue
            for n in hits:
                if id(n) in fb or id(n) not in switch:
                    continue
                attr = _env_company_attr(n)
                if not _company_setting(ix, attr, moddir):
                    continue
                out.append((n.lineno, "WARN", "env-company-record",
                            f"self.env.company.{attr} in a method of {model} that works on several records, each with "
                            "its own company_id: records of another company (several companies selected, a cron, the "
                            f"mail gateway) get the active company's setting. Read it per record: rec.company_id.{attr}"))
    return out


# ── param-no-sudo | l10n_fr_pdp account_edi_proxy_user.py: company.env['ir.config_parameter'].get_param('database.uuid')
# raised AccessError for an invoicing user; fixed with .sudo() ──
def _icp_receiver(n, icp_vars):
    """n is the receiver of .get_param: the ir.config_parameter model reached without sudo() (or a variable bound to it)."""
    if isinstance(n, ast.Name):
        return n.id in icp_vars
    chain = n
    while True:
        if isinstance(chain, ast.Call):
            if isinstance(chain.func, ast.Attribute) and chain.func.attr in ("sudo", "with_user"):
                return False
            chain = chain.func
        elif isinstance(chain, ast.Attribute):
            chain = chain.value
        elif isinstance(chain, ast.Subscript):
            if isinstance(chain.slice, ast.Constant) and chain.slice.value == "ir.config_parameter":
                return _env_root_plain(chain.value)
            return False
        else:
            return False


def _env_root_plain(n):
    """The env of env['ir.config_parameter']: self.env / record.env / request.env, with no sudo on the way (a sudo()
    call, su=True, SUPERUSER_ID, or a name that says it: pos_urban_piper urbanpiper_connector.py self.sudo_env)."""
    s = ast.unparse(n)
    return "sudo" not in s and "su=True" not in s and "SUPERUSER" not in s


# keys base itself owns (database identity, base url): read by EDI / IAP registration code that invoicing users run.
# A module's own setting key is not checked: most such reads run in crons, autovacuum, on sudo() records passed in
# from another file, which a file-level look cannot tell (sweep: more false alarms than real ones)
SYSTEM_KEY = re.compile(r"^(database\.|web\.base\.url$)")
ADMIN_GUARD = re.compile(r"has_group\(\s*['\"]base\.group_system['\"]|\.is_admin\(\)|\._is_admin\(\)|\.is_system\b")


def check_param_no_sudo(path, tree, added):
    out = []
    for cls, model in _class_models(tree):
        # Settings models and the parameter model itself: only admins get there
        if model in ("ir.config_parameter", "res.config.settings", "res.config"):
            continue
        for fn in (s for s in cls.body if isinstance(s, ast.FunctionDef) and _touched(s, added)):
            # crons / autovacuum / install hooks run as the superuser; a check for the admin group guards the read
            # (base res_users.py authenticate: has_group('base.group_system') before web.base.url.freeze)
            if SU_METHODS.match(fn.name) or "autovacuum" in _deco_names(fn) or ADMIN_GUARD.search(ast.unparse(fn)):
                continue
            su_env = {t.id for a in ast.walk(fn) if isinstance(a, ast.Assign)
                      for t in a.targets if isinstance(t, ast.Name) and not _env_root_plain(a.value)}
            icp_vars = {t.id for a in ast.walk(fn) if isinstance(a, ast.Assign) for t in a.targets
                        if isinstance(t, ast.Name) and _icp_receiver(a.value, set())}
            for n in ast.walk(fn):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in PARAM_GETTERS \
                        and n.lineno in added and n.args and isinstance(n.args[0], ast.Constant) \
                        and SYSTEM_KEY.match(str(n.args[0].value)) \
                        and _icp_receiver(n.func.value, icp_vars - su_env) \
                        and not any(isinstance(x, ast.Name) and x.id in su_env for x in ast.walk(n.func.value)):
                    out.append((n.lineno, "WARN", "param-no-sudo",
                                f"ir.config_parameter.{n.func.attr}({n.args[0].value!r}) without sudo(): only Settings "
                                "admins may read system parameters, any other user running this gets an AccessError. "
                                f"Use env['ir.config_parameter'].sudo().{n.func.attr}(...)"))
    return out


# ── sequence-default-company | delivery_dhl_rest: the commercial invoice sequence had no company_id in its data, took
# the installing company, and next_by_code found nothing in a second company ──
def _module_sequences(moddir):
    """{code: line text} of this module's data ir.sequence records that have no company_id field."""
    out = {}
    for f in glob.glob(os.path.join(moddir, "**", "*.xml"), recursive=True):
        if "/demo/" in f or "demo" in os.path.basename(f) or "/tests/" in f:
            continue
        text = open(f, encoding="utf-8", errors="ignore").read()
        for m in re.finditer(r'<record\b[^>]*model="ir\.sequence"[^>]*>(.*?)</record>', text, re.S):
            code = re.search(r'<field\s+name="code"[^>]*>\s*([^<\s]+)\s*<', m.group(1))
            if code and not re.search(r'name="company_id"', m.group(1)):
                out[code.group(1)] = f"{os.path.relpath(f, moddir)}:{text.count(chr(10), 0, m.start()) + 1}"
    return out


def check_sequence_default_company(tree, added, moddir):
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "next_by_code" and n.lineno in added and n.args
             and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)]
    if not calls or not moddir:
        return []
    seqs, out = _module_sequences(moddir), []
    for n in calls:
        where = seqs.get(n.args[0].value)
        if where:
            out.append((n.lineno, "WARN", "sequence-default-company",
                        f"next_by_code({n.args[0].value!r}): the sequence ({where}) has no company_id field, so it "
                        "is created for the installing company; next_by_code only finds a sequence of the current "
                        "company or of none, so in any other company it returns False. Add "
                        '<field name="company_id" eval="False"/> to the sequence record'))
    return out


def check_fixmined(ix, path, lines, added, tree, moddir):
    if not path.endswith(".py") or "/tests/" in path or "/migrations/" in path or tree is None:
        return []
    added = set(added)
    return check_create_self(tree, added) + check_env_company(ix, tree, added, moddir) \
        + check_param_no_sudo(path, tree, added) + check_sequence_default_company(tree, added, moddir)
