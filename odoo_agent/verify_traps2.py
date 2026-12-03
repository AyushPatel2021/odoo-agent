"""Self-check: python3 -m odoo_agent.verify_traps2

More traps (split out of verify_traps.py, same pattern): each one installs and passes the tests, and breaks for a
user in the browser.

  compute-access       a count on a core form reads the module's records with the user's rights
  search-operator      a search= method that only handles '=' on 19+ (the ORM sends 'in')
  prompt-no-date       an AI prompt asks for YYYY-MM-DD and never says what day it is
  server-action-write  a menu runs a server action with no groups on a model its users may only read
  form-no-record       a menu opens a form-only window action with no res_id (a new blank record)
"""
import functools
import os
import re

from .verify_traps import _El, _tree


# ── compute-access: a count on crm.lead reads the module's calls without sudo, every salesman's lead form crashes ──
@functools.lru_cache(maxsize=64)
def _module_scan(moddir):
    """(read groups per own model, the module's XML text). Read rights: ir.access.csv in 20, ir.model.access.csv in 17
    to 19; '' = every user. Cached per process: files on disk do not change during one check."""
    import csv
    reads, xml = {}, []
    for r, _d, fs in os.walk(moddir):
        for f in fs:
            p = os.path.join(r, f)
            if f.endswith(".xml"):
                xml.append(open(p, encoding="utf-8", errors="ignore").read())
            if f in ("ir.access.csv", "ir.model.access.csv"):
                for row in csv.DictReader(open(p, encoding="utf-8", errors="ignore")):
                    g = (row.get("group_id/id") or row.get("group_id:id") or "").strip()
                    model = (row.get("model_id/id") or row.get("model_id:id") or row.get("model_id") or "").strip()
                    # 17 to 19: model_id:id = module.model_x_y; 20: model_id = x.y
                    key = model.split(".")[-1].removeprefix("model_") if ("model_id:id" in row or "model_id/id" in row) \
                        else model.replace(".", "_")
                    if f == "ir.access.csv" and not g:
                        continue              # 20: a row without group RESTRICTS (base/models/ir_access.py:131)
                    if (row.get("perm_read") or "1").strip() == "1" and "r" in (row.get("operation") or "r"):   # short rows: None
                        reads.setdefault(key, set()).add(g)
    return reads, "".join(xml)


def _module_only(groups, moddir, xml):
    """Every group that may read is one the module creates and no core group implies: users of the core app
    (salesmen on crm.lead) are not in it. A core app group (stock.group_stock_user, as core repair grants) is fine."""
    mod = os.path.basename(moddir)
    # portal / public readers say nothing about internal users (a portal row must not hide the AccessError
    # every stock user gets on the serial form)
    groups = {g for g in groups if g not in ("base.group_portal", "base.group_public")}
    if not groups or any(g in ("", "base.group_user") or ("." in g and not g.startswith(mod + ".")) for g in groups):
        return False
    for rec in re.finditer(r'<record\b[^>]*id="(\w+\.\w+)"[^>]*>(.*?)</record>', xml, re.S):
        if not rec.group(1).startswith(mod + ".") and "implied_ids" in rec.group(2) and \
                any(g.split(".")[-1] in rec.group(2) for g in groups):
            return False
    return True


def _on_core_screen(field, moddir, xml, model=None):
    """The field is added to a screen of another module (inherit_id of a core view) for everyone: no groups on that
    view record nor on any element around the field (a stat button on the crm.lead form; core stock puts groups= on
    a wrapper of its product form additions)."""
    mod = os.path.basename(moddir)
    root = _tree("<all>" + re.sub(r"<\?xml[^>]*\?>", "", xml) + "</all>")
    if root is None:
        return False
    for rec in (e for e in root.iter() if e.tag == "record" and e.attrib.get("model") == "ir.ui.view"):
        fields_ = {f.attrib.get("name"): f for f in rec.children if f.tag == "field"}
        parent = (fields_.get("inherit_id") or _El("", {}, 0, None)).attrib.get("ref", "")
        if "." not in parent or parent.startswith(mod + ".") or "groups_id" in fields_ or "group_ids" in fields_:
            continue
        if model and "model" in fields_ and fields_["model"].text.strip() != model:
            continue                                  # a same-named field of another model (hr employee types)
        arch = fields_.get("arch")
        for el in (arch.iter() if arch is not None else ()):
            if el.tag == "field" and el.attrib.get("name") == field:
                up, guarded = el, False
                while up is not None and up is not arch:
                    guarded = guarded or "groups" in up.attrib
                    up = up.parent
                if not guarded:
                    return True
    return False


def _compute_access(text, lines, added, moddir, vfs, ix=None, path=None):
    import ast
    from .own_module import own_models
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    own = own_models(moddir, vfs)
    if not own:
        return []
    reads, xml = _module_scan(moddir)
    xml += "".join("\n".join(v) for k, v in vfs.items() if k.endswith(".xml"))
    out = []
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        src = ast.get_source_segment(text, cls) or ""
        inh = re.search(r"_inherit\s*=\s*['\"]([\w.]+)['\"]", src)
        if not inh or inh.group(1) in own or inh.group(1) == "res.config.settings" or re.search(r"^\s+_name\s*=", src, re.M):
            continue                                  # settings screens are for administrators
        o2m = {m.group(1): m.group(2) for m in re.finditer(
            r"^\s+(\w+)\s*=\s*fields\.(?:One2many|Many2many)\(\s*(?:comodel_name\s*=\s*)?['\"]([\w.]+)['\"]", src, re.M)}
        computes = {m.group(2): m.group(1) for m in re.finditer(
            r"^\s+(\w+)\s*=\s*fields\.\w+\((?:(?!\n\s+\w+\s*=\s*fields\.).)*?compute\s*=\s*['\"](\w+)['\"]", src, re.M | re.S)
            if "groups=" not in src[m.start():src.find("\n", m.end())]}
        for fn in (n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in computes):
            body = ast.get_source_segment(text, fn) or ""
            if "sudo()" in body:
                continue
            field = computes[fn.name]
            if not _on_core_screen(field, moddir, xml, inh.group(1)):
                continue
            hits = [(model, m) for model in own for m in re.finditer(rf"env\[['\"]{re.escape(model)}['\"]\]", body)] + \
                    [(model, m) for f, model in o2m.items() if model in own for m in re.finditer(rf"\.{f}\b", body)]
            for model, m in hits:
                if not _module_only(reads.get(model.replace(".", "_"), set()), moddir, xml):
                    continue
                ln = fn.lineno + body[:m.start()].count("\n")
                if ln in added:
                    out.append((ln, "ERROR", "compute-access", f"{inh.group(1)}.{field} is shown to every user of "
                                f"that app, but {fn.name} reads {model} with the user's rights: users outside the "
                                f"module's groups get an AccessError on the whole {inh.group(1)} form. Count with "
                                f"self.env['{model}'].sudo()._read_group(...) (or sudo() the records), or put "
                                f"groups= on the field and its button"))
                break
        # ── core-flow-access (account.move._post -> _create_commission_lines searches commission.rule with the
        # user's rights, so a billing user, not accountant, not salesperson, cannot post an invoice). An override (calls super) and the helpers of this class it calls run for every user of the
        # core step: an own model read there without sudo() needs a read row for every internal user. ──
        funcs = {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name not in computes}
        # steps no ordinary user runs, or run on the user's own documents: module install / update (administrators),
        # the publisher warranty cron (superuser), printing a report of records the user already reads
        # an attachment is read / changed only by users who may read / change its document (ir_attachment.py check)
        if inh.group(1) in ("ir.module.module", "publisher_warranty.contract", "ir.actions.report", "ir.attachment"):
            funcs = {}
        flow = [n for n in funcs.values() if "super(" in (ast.get_source_segment(text, n) or "")]
        for fn in list(flow):
            body = ast.get_source_segment(text, fn) or ""
            flow += [funcs[c] for c in re.findall(r"\.(_?\w+)\(", body) if c in funcs and funcs[c] not in flow]
        helpers = _private_reads(moddir) if flow else {}
        for fn in flow:
            body = ast.get_source_segment(text, fn) or ""
            opted = _caller_opt_in_lines(fn, cls) | _own_link_guard_lines(fn, {
                t.id for st in cls.body if isinstance(st, ast.Assign) and "fields." in ast.unparse(st.value)
                for t in st.targets if isinstance(t, ast.Name)})
            for model in own:
                # _check_company_domain() only builds a domain: no record is read (hr res_users.py 20)
                # self.sudo().env[...] is a superuser env too (account partner.py 20 write)
                # a bare env['x'] (an empty recordset to collect into: sale payment_transaction.py 130, mrp
                # stock_move.py 235 on 20) reads nothing; nor does a read only when the caller asks for it through
                # its vals or context (hr res_users.py 184 create_employee_id, set by HR screens only; mrp
                # stock_move.py 16 default_production_id, set by the manufacturing order form)
                groups = reads.get(model.replace(".", "_"), set())
                # has_access() / check_access() only ask (account_reports mail_message.py 11); a private method that
                # reads nothing (sale_subscription _get_reason_to_reopen: env.ref + ids; sign _default_access_token:
                # a uuid); a read behind has_group() of a reader group (mrp_plm report 25, quality_control ir_http 14)
                # or behind an early return unless the context / the record's model asks (account_reports
                # mail_compose_message.py 45, mail_activity.py 13)
                m = next((x for x in re.finditer(rf"(?<!sudo\(\)\.)env\[['\"]{re.escape(model)}['\"]\](?!\s*\.\s*(with_user\(|sudo\(|_check_company_domain\(|has_access\(|check_access\())", body)
                          if _reads_at(body, x, helpers) and fn.lineno + body[:x.start()].count("\n") not in opted
                          and fn.lineno + body[:x.start()].count("\n") not in _gated_lines(fn, model, groups)), None)
                # no read row in this module: the model's rows live where it is defined (account.bank.statement.line
                # in account): unknown here, not "no group may read it"
                # 20's base.group_everyone: every user, portal and public user (its implied_by_ids)
                if not m or not groups or "" in groups or "base.group_user" in groups or "base.group_everyone" in groups:
                    continue
                if ix is not None and _step_users_read(ix, inh.group(1), model, groups, os.path.basename(moddir)):
                    continue
                # the core step itself refuses everyone outside one group (account.move._post: `if not self.env.su and
                # not ...has_group('account.group_account_invoice'): raise AccessError`), and that group may read the
                # model (l10n_id_efaktur's ranges): whoever can finish the step can do this read
                if ix is not None and getattr(ix, "src", None) and (guard := _step_guard(ix, inh.group(1), fn.name)) \
                        and _implied_closure(_acl_and_groups(tuple(ix.paths))[2], guard[0]) & groups:
                    continue
                # the Odoo way, proven on 20 by running each as that user: a mixin with no access rows (mail.thread's
                # mail gateway runs as root, ir.websocket, base) has users nobody can name here: unknown, not everyone;
                # a compute of a field with groups= runs for those groups only (account credit_to_invoice: invoicing
                # users, who read sale.order)
                if ix is not None and _no_acl_core(ix, inh.group(1)):
                    continue
                # Odoo's own code: a method never called on this model does not run; a compute of a field Odoo computes
                # as superuser (compute_sudo=True, or stored without compute_sudo=False: mrp product_uom.py allowed_uom_ids)
                from .odoo_verdicts import odoo_own
                in_checkout = ix is not None and odoo_own(moddir, getattr(ix, "src", None))
                if in_checkout and never_runs_on(ix.src, fn.name, inh.group(1), _ix_key(ix)):
                    continue
                from .odoo_verdicts import ACCESS, verified
                if in_checkout and verified(ACCESS, os.path.basename(moddir), inh.group(1), fn.name, model, moddir, ix.src):
                    continue
                if ix is not None and fn.name.startswith("_compute_") and _compute_as_root(ix, inh.group(1), fn.name):
                    continue
                # every path into this private step starts at a button only groups that may do it see (l10n_th's _post
                # hook: Confirm is for invoicing users; stock_sms: Validate is for inventory users)
                if in_checkout and fn.name.startswith("_") and _entries_gated(ix, inh.group(1), fn.name, model, moddir, need_of(body, m)):
                    continue
                # only opening a dialog, not the core step: a button method that makes the module's own wizard to
                # show it (account_peppol action_peppol_open_rejection_wizard) or hands back _get_records_action()
                # (l10n_in_edi button_request_cancel); whoever may click it is given the wizard (as the newer check)
                stmt_ = body[m.start():m.start() + 400].split("\n\n")[0]
                if re.match(r"(action|button)_", fn.name) and (                  # public: a button runs it
                        model in _wizard_models(moddir) or "_get_records_action(" in stmt_.split(")\n")[0] + stmt_[:300]):
                    continue
                # a helper that makes the module's own wizard and hands back its action (l10n_fr_reports
                # _prepare_submission, l10n_be_soda's import): opening a dialog the step's users are given
                if model in _wizard_models(moddir) and re.search(r"['\"]res_model['\"]\s*:|_get_records_action\(|ir\.actions\.act_window", body):
                    continue
                # ... or through the wizard's own helper that builds that action (l10n_lu_reports _open_submission_wizard)
                if model in _wizard_models(moddir):
                    from .verify_grants import _model_methods
                    hcall = re.match(r"\s*\.\s*(?:with_\w+\([^)]*\)\s*\.\s*)*(\w+)\(", body[m.end():])
                    hsrc = "\n".join(d[3] for d in _model_methods(moddir, vfs, "", "").get(model, {}).get(hcall.group(1) if hcall else "", []))
                    if not hsrc and hcall and ix is not None and getattr(ix, "src", None):
                        hsrc = _defs_anywhere(ix.src, hcall.group(1))         # inherited from another module
                    if re.search(r"['\"]res_model['\"]\s*:|_get_records_action\(|ir\.actions\.act_window|['\"]target['\"]\s*:\s*['\"]new", hsrc):
                        continue
                # every caller in the checkout runs it as superuser (product_template.py 843 products.sudo()...
                # ._update_uom, product_product.py `self = self.sudo()` then self._filter_to_unlink())
                if ix is not None and (fn.name.startswith("_") or not _screen_calls(ix, fn.name)) and (
                        _callers_all_sudo(ix, fn.name, community_of=path) or _callers_all_autovacuum(ix, fn.name)):
                    continue
                if ix is not None and fn.name.startswith("_compute_") and \
                        _field_groups_read(ix, inh.group(1), fn.name, groups, os.path.basename(moddir)):
                    continue
                # a button only some groups see (a wizard opened from it: peppol's rejection wizard, the stock SMS
                # confirmation): fine when those groups may do what the step does on the model
                stmt = body[m.start():m.start() + 200].split("\n")[0]
                from .verify_grants import _model_methods
                call = re.match(r"\s*\.\s*(?:with_\w+\([^)]*\)\s*\.\s*)*(\w+)\(", body[m.end():])
                hsrc = "\n".join(d[3] for d in _model_methods(moddir, vfs, "", "").get(model, {}).get(call.group(1) if call else "", []))
                from .verify_grants import sudo_entry
                if sudo_entry(hsrc):
                    continue                  # the called method switches to superuser first (`self = self.sudo()`)
                need = "c" if ".create(" in stmt + hsrc else "w" if re.search(r"\.(write|unlink)\(", stmt + hsrc) else "r"
                if ix is not None and re.match(r"_?(action|button)_", fn.name):
                    from .verify_grants import _buttons_only_for_readers
                    if _buttons_only_for_readers(ix, inh.group(1), fn.name, model, moddir, need):
                        continue
                ln = fn.lineno + body[:m.start()].count("\n")
                if ln in added:
                    # 31 to 62 ERRORs per version on core sale / mrp / stock (a heuristic: the read
                    # rows of implied groups are not followed). Only a module being built now gets the ERROR
                    from .verify_module import is_new_module
                    sev = "ERROR" if is_new_module(moddir) else "WARN"
                    out.append((ln, sev, "core-flow-access", f"{fn.name} runs inside {inh.group(1)}'s own step "
                                f"(an override of it, or called from one) for every user of that app, but reads {model} "
                                f"with the user's rights and only {', '.join(sorted(groups)) or 'no group'} may read it: "
                                f"anyone else (e.g. a billing user) gets an AccessError and cannot do the core step. "
                                f"Use self.env['{model}'].sudo() here"))
    return out


# ── search-operator: a filter on a computed boolean returns the OPPOSITE records on Odoo 20 ──
@functools.lru_cache(maxsize=8)
def _eq_becomes_in(src):
    """19+: the ORM turns '=' into 'in' (booleans: 'in' [True]) before it calls a field's search method
    (odoo/orm/fields.py, the search= docs). 17 / 18 pass '=' through."""
    p = os.path.join(src or "", "odoo", "orm", "fields.py")
    return src is None or (os.path.exists(p) and "are transformed to ``'in'``" in open(p, encoding="utf-8").read())


def _search_operator(ix, text, added):
    if not _eq_becomes_in(getattr(ix, "src", None)):
        return []
    out = []
    for m in re.finditer(r"^( +)def (_search_\w+)\(self, operator, value\):\n((?:\1 .*\n|\s*\n)*)", text + "\n", re.M):
        body = m.group(3)
        picks_eq = re.search(r"operator\s*(==|!=)\s*['\"]!?=['\"]|operator\s+(not\s+)?in\s*\(\s*['\"]!?=['\"]", body)
        # handles 'in' only when the OPERATOR is compared with it (a domain tuple ('state', 'not in', ...) is not)
        handles_in = re.search(r"operator\s*(==|!=)\s*['\"](not )?in['\"]|operator\s+(not\s+)?in\s*[(\[{][^)\]}]*['\"](not )?in['\"]", body)
        # NotImplemented, or a UserError (ValidationError, AccessError: its subclasses), makes the ORM call the method
        # again with '=' per value (orm/domains.py _optimize_field_search_method, 19+): core relies on it (purchase
        # _search_is_late). Any other raise (ValueError) is not caught: every filter fails
        fallback = re.search(r"NotImplemented|\braise\s+(?:\w+\.)?(?:UserError|ValidationError|AccessError|RedirectWarning)\b", body)
        if picks_eq and not handles_in and not fallback:
            ln = text.count("\n", 0, m.start()) + 1 + body.count("\n", 0, picks_eq.start()) + 1
            if ln in added:
                out.append((ln, "ERROR", "search-operator", f"{m.group(2)} only handles '=' / '!=', but this Odoo "
                            "turns '=' into 'in' (booleans: operator 'in', value [True]) before it calls the method: "
                            + ("every filter reaches the raise, which the ORM does not catch (only UserError and "
                               "NotImplemented make it retry with '='). " if re.search(r"\braise\b", body) else
                               "every filter falls into the other branch and returns the OPPOSITE records. ")
                            + "Handle operator 'in' / 'not in', and return NotImplemented for anything else "
                            "(odoo/orm/fields.py, the search= docs)"))
    return out


# ── prompt-no-date: the prompt asks the AI for "YYYY-MM-DDTHH:MM" but never says what day it is ──
# a value that carries the DATE (a weekday and time alone cannot become YYYY-MM-DD)
DATE_IN = re.compile(r"strftime\([^)]*(%[YdxFcj]|DATE)|isoformat\(|\b(date|Date)\.today\(|context_today\(|"
                     r"to_string\(|\{\s*(now|today|local_now|current_date)\s*[}!:]|%\s*\(?\s*(now|today|local_now)\b(?!\.strftime)")
# an instruction to a model (plain API code says 'json' and 'prompt' too: social_facebook, l10n_employment_hero)
PROMPT = re.compile(r"(?i)\byou are\b|\b(reply|respond|answer)\s+(only\s+)?with\b|['\"]role['\"]\s*:\s*['\"]system['\"]")
FUNC = re.compile(r"^( +)def (\w+)\(.*\n((?:\1 .*\n|\s*\n)*)", re.M)


def _prompt_no_date(text, added, moddir, vfs):
    out = []
    funcs = {f.group(2): f.group(3) for _p, t in (_module_text(moddir, vfs) if moddir else [("", text)])
             for f in FUNC.finditer(t + "\n")}
    funcs.update({f.group(2): f.group(3) for f in FUNC.finditer(text + "\n")})
    # the functions that build the chat messages ('role': ...): the date may go in there instead
    if any(DATE_IN.search(b) for b in funcs.values() if re.search(r"['\"]role['\"]\s*:", b)):
        return []
    # the date can also be asked in an AI TOOL schema ('description': 'Local start time as
    # YYYY-MM-DDTHH:MM.'), not in the prompt function; with no message builder giving today's date it cannot work
    for t in re.finditer(r"""['"]description['"]\s*:\s*['"][^'"\n]*(YYYY-MM-DD|ISO ?8601)""", text, re.I):
        ln = text.count("\n", 0, t.start()) + 1
        if ln in added and not any(DATE_IN.search(b) for b in funcs.values()
                                   if re.search(r"['\"](role|system)['\"]|system_prompt|instructions", b)):
            out.append((ln, "ERROR", "prompt-no-date", "this AI tool asks for a date (" + t.group(1) + ") but no "
                        "message the module sends the AI gives today's DATE: 'tomorrow at 10' cannot become a date. "
                        "Put the current date, weekday and timezone in the system prompt (fields.Datetime.now() in the "
                        "customer's / user's tz, strftime('%A %Y-%m-%d %H:%M'))"))
    for m in FUNC.finditer(text + "\n"):
        body = m.group(3)
        ask = re.search(r"YYYY-MM-DD|ISO ?8601|\bdd/mm/yyyy\b", body, re.I)
        if not ask or not PROMPT.search(body):
            continue
        helpers = [funcs.get(c, "") for c in re.findall(r"self\.(_\w+)\(", body)]
        if any(DATE_IN.search(x) for x in [body] + helpers):
            continue
        ln = text.count("\n", 0, m.start()) + 1 + body.count("\n", 0, ask.start()) + 1
        if ln in added:
            out.append((ln, "ERROR", "prompt-no-date", f"{m.group(2)} asks the AI for a date ({ask.group(0)}) but "
                        "the prompt never gives today's DATE: 'tomorrow at 10' cannot become a date (a weekday and "
                        "time alone are not enough). Put the current date, weekday and timezone in the prompt "
                        "(fields.Datetime.now() in the customer's / user's tz, strftime('%A %Y-%m-%d %H:%M'))"))
    return out


def _module_text(moddir, vfs):
    from .verify_module import _module_py_text
    return _module_py_text(moddir, vfs or {})


# ── server-action-write: a "My Commission" server action without groups on a model users may only read ──
@functools.lru_cache(maxsize=64)
def _rights(moddir):
    """{own model (x_y): {group: (read, write)}} from the module's access file (17 to 20); local groups get the
    module prefix so they compare with menu groups= refs."""
    import csv
    rights, mod = {}, os.path.basename(moddir)
    for r, _d, fs in os.walk(moddir):
        for f in fs:
            if f in ("ir.access.csv", "ir.model.access.csv"):
                for row in csv.DictReader(open(os.path.join(r, f), encoding="utf-8", errors="ignore")):
                    g = (row.get("group_id/id") or row.get("group_id:id") or "").strip()
                    model = (row.get("model_id/id") or row.get("model_id:id") or row.get("model_id") or "").strip()
                    key = model.split(".")[-1].removeprefix("model_") if ("model_id:id" in row or "model_id/id" in row) \
                        else model.replace(".", "_")
                    if f == "ir.access.csv" and not g:
                        continue
                    g = g if "." in g or not g else f"{mod}.{g}"
                    op = row.get("operation") or ""
                    read = "r" in op or (row.get("perm_read") or "").strip() == "1"
                    write = "u" in op or (row.get("perm_write") or "").strip() == "1"
                    rw = rights.setdefault(key, {})
                    rw[g] = (rw.get(g, (False, False))[0] or read, rw.get(g, (False, False))[1] or write)
    return rights


def _menus(text, mod):
    """{menu id: (groups, parent id)} from <menuitem> tags, nested or with parent= (ids without this module's prefix)."""
    local = lambda x: x.removeprefix(mod + ".") if x else x   # noqa: E731
    menus, stack = {}, []
    for m in re.finditer(r"<menuitem\b([^>]*?)(/?)>|</menuitem>", text):
        if m.group(0) == "</menuitem>":
            stack and stack.pop()
            continue
        at = dict(re.findall(r'([\w-]+)="([^"]*)"', m.group(1)))
        mid = local(at.get("id", ""))
        groups = {local(g.strip()) if "." in g else g.strip() for g in at.get("groups", "").split(",")
                  if g.strip() and not g.strip().startswith("!")}
        action = "" if at.get("active") == "False" else local(at.get("action", ""))    # an archived menu is hidden
        menus[mid] = (groups, local(at.get("parent")) or (stack[-1] if stack else None), action)
        if not m.group(2):
            stack.append(mid)
    return menus


def _implying(xml, mod, groups):
    """groups plus every group of the module that implies one of them (a manager implies the user group)."""
    full = lambda g: g if "." in g else f"{mod}.{g}"   # noqa: E731
    implied = {full(m.group(1)): {full(r) for r in re.findall(r"ref\(['\"]([\w.]+)['\"]\)", m.group(2))}
               for m in re.finditer(r'<record\b[^>]*id="([\w.]+)"[^>]*model="res\.groups"[^>]*>(.*?)</record>', xml, re.S)}
    out, grew = set(groups), True
    while grew:
        new = {g for g, imp in implied.items() if g not in out and imp & out}
        out, grew = out | new, bool(new)
    return out


def _open_to(menus, mid, ro, writers, mod):
    """A user of the read-only group ro sees menu mid: every level up the menu tree has no groups, or a group that is
    not a writer and holds ro (every internal group holds base.group_user, base.group_user holds them all). A parent
    of another module stops the walk."""
    full = lambda g: g if "." in g else f"{mod}.{g}"   # noqa: E731
    seen = set()
    while mid in menus and mid not in seen:
        seen.add(mid)
        groups, parent, _a = menus[mid]
        if groups and not any(full(g) not in writers and (full(g) == ro or "base.group_user" in (ro, full(g)))
                              for g in groups if full(g) not in ("base.group_portal", "base.group_public")):
            return False
        mid = parent
    return True


def _server_action_write(lines, added, moddir):
    text = "\n".join(lines)
    out, mod = [], os.path.basename(moddir)
    if "ir.actions.server" not in text:
        return out
    menus = _menus(_module_scan(moddir)[1] + text, mod)   # any file of the module
    for m in re.finditer(r'<record\b[^>]*id="([\w.]+)"[^>]*model="ir\.actions\.server"[^>]*>(.*?)</record>', text, re.S):
        rid, body = m.group(1).removeprefix(mod + "."), m.group(2)
        model = re.search(r'name="model_id"\s+ref="(?:\w+\.)?model_(\w+)"', body)
        if not model or re.search(r'name="(groups_id|group_ids)"', body):
            continue
        rights = _rights(moddir).get(model.group(1), {})
        writers = _implying(_module_scan(moddir)[1] + text, mod, {g for g, (_r, w) in rights.items() if w})
        # portal / public users have no backend menu
        ro = sorted(g for g, (r, w) in rights.items() if r and not w and g not in ("base.group_portal", "base.group_public")
                    and any(a == rid and _open_to(menus, k, g, writers, mod) for k, (_g, _p, a) in menus.items()))
        ln = text.count("\n", 0, m.start()) + 1
        if ro and ln in added:
            out.append((ln, "ERROR", "server-action-write", f"{rid} is a server action with no groups: Odoo runs it "
                        f"only for users who may WRITE {model.group(1).replace('_', '.')} (base/models/ir_actions.py), "
                        f"so {', '.join(ro)} (read only) get an AccessError from the menu. Give "
                        "the action group_ids (groups_id before 19) of the users who open it, or open a window action"))
    return out


# ── form-no-record: a "My Commission" menu that opens a BLANK new res.users form, not the salesman's figures ──
def _form_no_record(lines, added, moddir, vfs):
    """A menu opens a form-only window action with no res_id: the web client shows a new empty record every click.
    Core does this only for settings and wizards (transient records); 0 other menus in 20 (measured)."""
    text = "\n".join(lines)
    transient = {m for _p, t in _module_text(moddir, vfs) for c in re.split(r"\n(?=class )", t) if "TransientModel" in c
                 for m in re.findall(r"_name\s*=\s*['\"]([\w.]+)['\"]", c)}
    menus = set(re.findall(r'<menuitem\b[^>]*\baction="([\w.]+)"', text + _module_scan(moddir)[1]))
    out = []
    for m in re.finditer(r'<record\b[^>]*id="([\w.]+)"[^>]*model="ir\.actions\.act_window"[^>]*>(.*?)</record>', text, re.S):
        rid, body = m.group(1), m.group(2)
        mode = re.search(r'name="view_mode">\s*([\w,]+)', body)
        model = re.search(r'name="res_model">\s*([\w.]+)', body)
        real_id = re.search(r'name="res_id"(?![^>]*eval="(False|0|None)")', body)    # eval="False" opens a new one
        if not mode or mode.group(1).strip() != "form" or not model or real_id \
                or re.search(r'name="target">\s*(new|inline|fullscreen)', body) or rid not in menus \
                or model.group(1) in transient or model.group(1).endswith(("config.settings", "wizard")):
            continue
        ln = text.count("\n", 0, m.start()) + 1
        if ln in added:
            out.append((ln, "ERROR", "form-no-record", f"the menu opens {rid}, a form of {model.group(1)} with no "
                        "res_id: every click shows a NEW empty record (a salesman gets 'not allowed to create'), not "
                        "the user's own data. Open it from a server action / method that returns the record "
                        "(res_id = the user's record), or a list / kanban filtered on the user"))
    return out

# ── list-no-form: "Orders on Credit Hold" / "Reminders Sent" menus whose rows open nothing when clicked ──
def _list_no_form(lines, added, moddir, vfs):
    """A menu opens a list (with pivot / graph at most) and no form: the web client opens a row only when the action
    has a form view (web/static/src/webclient/actions/action_plugin.js openFormView), so a click does nothing.
    Core does it for SQL reports, editable lists (or <list action=...>) and read-only logs (a list with create, edit
    AND delete off, or an action context with create and edit off): 0 other menus in 20 (measured)."""
    text = "\n".join(lines)
    xml = text + _module_scan(moddir)[1]
    menus = {a.split(".")[-1] for a in re.findall(r'<menuitem\b[^>]*\baction="([\w.]+)"', xml)}
    py = [t for _p, t in _module_text(moddir, vfs)]
    no_rows = {m for t in py for c in re.split(r"\n(?=class )", t)
               if "TransientModel" in c or re.search(r"_auto\s*=\s*False", c)
               for m in re.findall(r"_name\s*=\s*['\"]([\w.]+)['\"]", c)}
    views = re.findall(r'<record\b[^>]*model="ir\.ui\.view"[^>]*>(.*?)</record>', xml, re.S)
    out = []
    for m in re.finditer(r'<record\b[^>]*id="([\w.]+)"[^>]*model="ir\.actions\.act_window"[^>]*>(.*?)</record>', text, re.S):
        rid, body = m.group(1), m.group(2)
        mode = re.search(r'name="view_mode">\s*([\w,]+)', body)
        model = re.search(r'name="res_model">\s*([\w.]+)', body)
        modes = {x.strip() for x in mode.group(1).split(",")} if mode else set()
        if "list" not in modes or not modes <= {"list", "pivot", "graph", "search"} or not model \
                or rid not in menus \
                or re.search(r'name="target">\s*(new|inline|fullscreen)', body):
            continue
        model = model.group(1)
        ctx = re.search(r'name="context">(.*?)</field>', body, re.S)
        locked = ctx and all(re.search(r"'%s'\s*:\s*(False|0)" % a, ctx.group(1)) for a in ("create", "edit"))
        if model in no_rows or model.endswith((".report", "config.settings", "wizard")) or locked \
                or re.search(r"'view_mode'\s*:\s*'form'", body):
            continue                  # a view_ids form opens the rows; an action-level read-only log (page views)
        lists = [re.search(r"<list\b[^>]*>", v).group(0) for v in views
                 if re.search(r'name="model">\s*' + re.escape(model) + r"\s*<", v) and re.search(r"<list\b[^>]*>", v)]
        off = lambda tag, a: re.search(r'\b%s="(0|false|False)"' % a, tag)                        # noqa: E731
        # read-only on purpose, the list is the whole UI: create, edit AND delete off (a log); create off on a custom
        # js_class list whose own buttons are the actions (purchase_accountant's Bills To Receive, accrual_list_view);
        # a js_class whose controller opens the row itself (appointment_share_link_list_controller.js openRecord);
        # an analysis action that opens on pivot (hr_payroll's Payroll Analysis: pivot,list); reference data no group
        # of the module may create (l10n_latam_base identification types, l10n_gt_edi phrases)
        from .verify_grants import _module_rights
        if any(re.search(r"\b(editable|action)=", tag) or all(off(tag, a) for a in ("create", "edit", "delete"))
               or (off(tag, "create") and "js_class=" in tag) or _opens_rows(moddir, tag) for tag in lists) \
                or mode.group(1).split(",")[0].strip() == "pivot" \
                or (_module_rights(moddir, model, "r") and not _module_rights(moddir, model, "c")):
            continue
        ln = text.count("\n", 0, m.start()) + 1
        if ln in added:
            out.append((ln, "WARN", "list-no-form", f"the menu opens {rid} as {mode.group(1)} with no form: clicking "
                        f"a row of {model} does nothing (the web client opens a row only with a form view in the "
                        "action). Add form to view_mode (a view_ids form of the module if the core form is too wide for "
                        "these users), or <list action=\"...\" type=\"object\"> to open what the row is about"))
    return out


def _opens_rows(moddir, tag):
    """The list's js_class is registered by the module's own JS, in a file whose controller overrides openRecord."""
    js = re.search(r'\bjs_class="([\w.]+)"', tag)
    if not js:
        return False
    files = {}
    for r, _d, fs in os.walk(os.path.join(moddir, "static")):
        for f in fs:
            if f.endswith(".js"):
                files[os.path.join(r, f)] = open(os.path.join(r, f), encoding="utf-8", errors="ignore").read()
    reg = [t for t in files.values() if re.search(r"""\.add\(\s*['"]%s['"]""" % re.escape(js.group(1)), t)]
    ctrl = {c for t in reg for c in re.findall(r"Controller\s*:\s*(\w+)", t)}
    return any(re.search(r"\bopenRecord\s*\(", t) and any(re.search(r"\bclass\s+%s\b" % c, t) for c in ctrl)
               for t in files.values())


# ── blur-commit: a field widget whose input reaches the record only from its blur handler ──
def _module_xml(moddir, vfs):
    return "".join(t for p, t in vfs.items() if p.endswith(".xml") and p.startswith(moddir + os.sep)) + "".join(
        open(os.path.join(r, f), encoding="utf-8", errors="ignore").read()
        for r, _d, fs in os.walk(moddir) for f in fs if f.endswith(".xml") and os.path.join(r, f) not in vfs)


def _blur_only_commit(lines, added, moddir, vfs):
    """A field widget (registry 'fields') used in a form or list of the module that writes the record from an <input>
    only on blur: a save that does not blur the input first (Alt+S, the save before leaving the page) saves without the
    typed value, and blur() does nothing in a window without focus. Core inputs commit on change and before every save
    (useInputField: NEED_LOCAL_CHANGES / WILL_SAVE_URGENTLY). Core's two blur-only widgets sit in kanban cards (no save):
    not flagged."""
    text = "\n".join(lines)
    names = re.findall(r"""category\(\s*['"]fields['"]\s*\)\s*\.add\(\s*['"]([\w.]+)['"]""", text)
    if not names or ".record.update(" not in text or \
            re.search(r"useInputField|NEED_LOCAL_CHANGES|WILL_SAVE_URGENTLY|commitChanges|useRecordObserver", text):
        return []
    if re.search(r"\bclass\s+\w+\s+extends\s+(?!Component\b)\w+", text):
        return []                                     # a core field underneath (ProgressBarField): its input hook
    xml = _module_xml(moddir, vfs)
    archs = [m.group(0) for m in re.finditer(r"<(form|list|tree)\b.*?</\1>", xml, re.S)]
    if not any(re.search(r"""widget=['"]%s['"]""" % re.escape(n), a) for n in names for a in archs):
        return []                                     # only in kanban cards / dashboards: no record save around it
    for tname in re.findall(r"""static\s+template\s*=\s*['"]([\w.]+)['"]""", text):
        m = re.search(r"""t-name=['"]%s['"](.*?)</t>\s*(?=<t\s+t-name=|</templates>)""" % re.escape(tname), xml, re.S)
        inputs = re.findall(r"""<input\b(?:[^>"']|"[^"]*"|'[^']*')*>""", m.group(1)) if m else []
        # "commit" (17 to 19), "this.commit" (20) or "(ev) => this.commit(ev.target.value)"
        handler = r"""=["'](?:[^"']*?this\.)?(\w+)"""
        blur = {b for i in inputs for b in re.findall("t-on-blur" + handler, i)} - {"ev", "e"}
        keys = {k for i in inputs for k in re.findall("t-on-keydown" + handler, i)} - {"ev", "e"}
        # Enter that calls the commit itself is a second way in; one that only calls blur() is not
        writers = blur | {m.group(1) for m in re.finditer(r"\n    (?:async\s+)?(\w+)\s*\([^)]*\)\s*\{((?:(?!\n    \w).)*)",
                                                         text, re.S) if ".record.update(" in m.group(2)}
        by_key = any(re.search(r"\b%s\s*\([^)]*\)\s*\{(?:(?!\n    \w).)*?this\.(?:%s)\(" % (k, "|".join(writers) or "$^"),
                               text, re.S) for k in keys)
        if blur and not by_key and not any("t-on-change" in i for i in inputs):
            ln = next(i for i, l in enumerate(lines, 1) if ".record.update(" in l)
            if ln in added:
                return [(ln, "WARN", "blur-commit", f"{tname}: the typed value reaches the record only from the input's "
                         "blur: a save that does not blur it first (Alt+S, the save when leaving the page) saves "
                         "without it, and blur() does nothing in a window without focus. Commit on change too, or use "
                         "useInputField (@web/views/fields/input_field_hook) like core inputs")]
    return []


def check_traps2(ix, path, lines, added, moddir=None, vfs=None):
    if "/tests/" in path:
        return []
    if path.endswith(".js") and moddir and "/static/src/" in path:
        return _blur_only_commit(lines, added, moddir, vfs or {})
    if path.endswith(".xml"):
        return _server_action_write(lines, added, moddir) + _form_no_record(lines, added, moddir, vfs or {}) + \
            _list_no_form(lines, added, moddir, vfs or {}) if moddir else []
    if path.endswith(".py"):
        text = "\n".join(lines)
        return _search_operator(ix, text, added) + _prompt_no_date(text, added, moddir, vfs) + \
            (_compute_access(text, lines, added, moddir, vfs or {}, ix, path) if moddir else [])
    return []



# ── who runs a core step: the groups that may change the core model, and the groups each of them implies ──
def _drop_access_try(fn):
    """A copy of fn without the bodies of `try` blocks that catch AccessError."""
    import ast
    import copy
    fn = copy.deepcopy(fn)
    for node in ast.walk(fn):
        if isinstance(node, ast.Try) and any(
                "AccessError" in ast.unparse(h.type) for h in node.handlers if h.type is not None):
            node.body = [ast.Pass()]
    return fn


def _private_reads(moddir):
    """{private method name: does its body read records} over the module's Python (a name defined twice: reads)."""
    import ast
    out = {}
    for r, _d, fs in os.walk(moddir):
        for f in fs:
            if f.endswith(".py"):
                try:
                    tree = ast.parse(open(os.path.join(r, f), encoding="utf-8", errors="ignore").read())
                except (SyntaxError, ValueError):
                    continue
                own = {}                                # function -> the model of its class (_name, else _inherit)
                for c in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
                    csrc = ast.unparse(c)
                    mm = re.search(r"_name\s*=\s*['\"]([\w.]+)['\"]", csrc) or re.search(r"_inherit\s*=\s*['\"]([\w.]+)['\"]", csrc)
                    for f_ in c.body:
                        own[id(f_)] = mm.group(1) if mm else None
                for fn in ast.walk(tree):
                    if isinstance(fn, ast.FunctionDef) and fn.name.startswith("_"):
                        # what Odoo catches itself does not fail the step: a read inside `try: ... except
                        # AccessError:` (mrp _bom_find: no BoM for a user who may not read them)
                        model_ = own.get(id(fn))
                        fn = _drop_access_try(fn)
                        src = ast.unparse(fn)
                        # reads through self (its model) or env[...]: products.filtered(...) on a parameter is not a
                        # read of the helper's own model. A helper that reads its own model only as superuser
                        # (point_of_sale _alert_old_session: sessions = self.sudo().search(...), then other models
                        # every user reads) does not fail for the user: its env[<other model>] reads are not its
                        # model's, they are judged where that model is checked
                        own_only = model_ and re.search(r"\bself\.sudo\(\)\.(search|browse)", src) and not re.search(
                            r"\bself(?:\.(?!sudo\b)\w+\([^()]*\))*\.(search\w*|read\w*|_read_group|browse|mapped|filtered|exists)\(|"
                            r"\bfor \w+ in self\b(?!\.sudo\b)|self\.\w+_ids?\b|self\.(name|state)\b|env\[['\"]" + re.escape(model_) + r"['\"]\]"
                            r"(?!\.sudo\(\))", src)
                        reads = not own_only and bool(re.search(r"\b(?:self|env\[[^\]]+\])(?:\.\w+\([^()]*\))*\.(search\w*|read\w*|_read_group|"
                                                                r"browse|mapped|filtered|exists)\(|"
                                                                r"\bfor \w+ in self\b|self\.\w+_ids?\b|self\.(name|state)\b", src))
                        out[fn.name] = reads or out.get(fn.name, False)     # defined twice: reads if either does
    return out


def _gated_lines(fn, model, groups):
    """Lines that run only behind has_group() of a group that may read `model`, or after an early return unless the
    context asks / the record is a `model` one (`if self.res_model != 'account.return': return super()...`)."""
    import ast
    out, body = set(), fn.body
    for node in ast.walk(fn):
        test = getattr(node, "test", None) if isinstance(node, (ast.If, ast.IfExp)) else \
            node if isinstance(node, ast.BoolOp) else None
        if test is not None and any(g in groups for g in re.findall(r"has_group\(\s*['\"]([\w.]+)['\"]", ast.unparse(test))):
            out.update(range(node.lineno, node.end_lineno + 1))
    # `if ... and env['m'].has_access('read'):` asks first (account_reports mail_message.py _to_store_defaults)
    for node in ast.walk(fn):
        if isinstance(node, ast.If):
            t = node.test
            parts = t.values if isinstance(t, ast.BoolOp) and isinstance(t.op, ast.And) else [t]
            if any(re.fullmatch(rf"[\w.]*env\[['\"]{re.escape(model)}['\"]\]\.(?:has_access\(.*\)|check_access_rights\(.*raise_exception\s*=\s*False.*\))",
                                ast.unparse(p_)) for p_ in parts):
                for st in node.body:
                    out.update(range(st.lineno, st.end_lineno + 1))
    # the document of an activity / message is the record itself (crm mail_activity.py 22: `if self.res_model ==
    # 'crm.lead' and self.res_id: env['crm.lead'].browse(self.res_id)`): whoever handles it may read it
    for node in ast.walk(fn):
        if isinstance(node, ast.If) and re.search(rf"\bres_model\s*==\s*['\"]{re.escape(model)}['\"]", ast.unparse(node.test)):
            for st in node.body:
                out.update(range(st.lineno, st.end_lineno + 1))
    # an early return for everyone outside a group (l10n_be_soda account_move.py write:
    # `if not self.env.user.has_group('account.group_account_user') or ...: return super().write(vals)`)
    for i, st in enumerate(body):
        if isinstance(st, ast.If) and st.body and isinstance(st.body[-1], ast.Return) and not st.orelse:
            gs = re.findall(r"\bnot\s+[\w.()]*has_group\(\s*['\"]([\w.]+)['\"]", ast.unparse(st.test))
            if gs and isinstance(st.test, (ast.UnaryOp, ast.BoolOp)) and (not isinstance(st.test, ast.BoolOp)
                                                                         or isinstance(st.test.op, ast.Or)) \
                    and all(g in groups for g in gs):
                for later in body[i + 1:]:
                    out.update(range(later.lineno, later.end_lineno + 1))
    for i, st in enumerate(body):
        if isinstance(st, ast.If) and st.body and isinstance(st.body[-1], ast.Return) and not st.orelse \
                and re.search(rf"\bnot\s+[\w.]*context\.get\(|!=\s*['\"]{re.escape(model)}['\"]|"
                              rf"\bnot\s+[\w.]*env\[['\"]{re.escape(model)}['\"]\]\.has_access\(", ast.unparse(st.test)):
            out.update(range(st.end_lineno + 1, (fn.end_lineno or st.end_lineno) + 1))
    return out


def dead_lines(src, first, calls=()):
    """Lines of the method `src` (starting at line `first`) that cannot run: a branch on a parameter that no caller in
    `calls` (source texts) passes, so it keeps its default (sign _cancel(no_access=True): `... if no_access else
    item.access_token`), or a branch skipped by a context key the method sets on self first (hr_holidays
    hr_employee.py write: self = self.with_context(no_leave_resource_calendar_update=True), then
    `if ... and not self.env.context.get('no_leave_resource_calendar_update')`)."""
    import ast
    import textwrap
    try:
        fn = ast.parse(textwrap.dedent(src)).body[0]
    except (SyntaxError, IndexError):
        return set()
    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return set()
    shift, out = first - fn.lineno, set()
    args = fn.args.args[1:]
    fixed = {a.arg: d.value for a, d in zip(args[len(args) - len(fn.args.defaults):], fn.args.defaults)
             if isinstance(d, ast.Constant)}
    fixed.update({a.arg: d.value for a, d in zip(fn.args.kwonlyargs, fn.args.kw_defaults) if isinstance(d, ast.Constant)})
    if fixed and calls:
        pos = [a.arg for a in args]
        for text in calls:
            try:
                tree = ast.parse(textwrap.dedent(text))
            except SyntaxError:
                fixed = {}
                break
            for c in ast.walk(tree):
                if isinstance(c, ast.Call) and getattr(c.func, "attr", None) == fn.name:
                    if any(isinstance(a, ast.Starred) for a in c.args) or any(k.arg is None for k in c.keywords):
                        fixed = {}
                        break
                    for k in {k.arg for k in c.keywords} | set(pos[:len(c.args)]):
                        fixed.pop(k, None)
    else:
        fixed = {}
    ctx = set()
    for st in fn.body:
        if isinstance(st, ast.Assign) and [ast.unparse(t) for t in st.targets] == ["self"] \
                and re.match(r"self\.with_context\(", ast.unparse(st.value)):
            ctx |= {k.arg for k in st.value.keywords if isinstance(k.value, ast.Constant) and k.value.value}

    def taken(test):
        """True / False when the test's value is known, else None."""
        t = ast.unparse(test)
        for k in ctx:
            if re.fullmatch(rf"not [\w.]*context\.get\(['\"]{k}['\"]\)", t):
                return False
        if isinstance(test, ast.Name) and test.id in fixed:
            return bool(fixed[test.id])
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not) and isinstance(test.operand, ast.Name) \
                and test.operand.id in fixed:
            return not fixed[test.operand.id]
        if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And) and any(taken(v) is False for v in test.values):
            return False
        return None
    for node in ast.walk(fn):
        if isinstance(node, (ast.If, ast.IfExp)):
            v = taken(node.test)
            dead = (node.body if v is False else node.orelse if v is True else [])
            for d in dead if isinstance(dead, list) else [dead]:
                out.update(range(d.lineno + shift, d.end_lineno + shift + 1))
    return out


@functools.lru_cache(maxsize=256)
def caller_sources(src, name):
    """((file, source of each def), ...) in the checkout `src` whose body calls .name( (tests left out)."""
    import subprocess
    r = subprocess.run(["grep", "-rlE", "--include=*.py", rf"\.{name}\(", src], capture_output=True, text=True)
    out = []
    for f in r.stdout.split():
        if "/tests/" in f:
            continue
        try:
            text = open(f, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        for m in re.finditer(r"^( *)def \w+\(.*?(?=^\1(?:def |@|class )|^\S|\Z)", text, re.S | re.M):
            if f".{name}(" in m.group(0) and not re.match(rf" *def {re.escape(name)}\(", m.group(0)):
                out.append((f, m.group(0)))
    return tuple(out)


def _class_model_at(text, pos):
    """_name or first _inherit of the class `pos` in text falls in."""
    start = max(text.rfind("\nclass ", 0, pos), 0)       # a file may start with its class
    end = text.find("\nclass ", pos)
    cls = text[start:end if end > 0 else None]
    m = re.search(r"^    _name\s*=\s*['\"]([\w.]+)['\"]", cls, re.M) or \
        re.search(r"^    _inherit\s*=\s*\[?\s*['\"]([\w.]+)['\"]", cls, re.M)
    return m.group(1) if m else None


def _receiver_model(ix, code, recv, model_of_self, depth=0):
    """The model of a call receiver in a caller's source: self, a field chain from a typed name, a name bound once
    (`invoice = order.account_move`, `for order in self`); None when unknown."""
    from .types import Types
    recv = re.sub(r"\.(sudo|with_context|with_company|with_user|filtered|sorted|exists)\([^()]*\)", "", recv.strip())
    parts = recv.split(".")
    root = parts[0]
    if root == "self":
        cur = model_of_self
    elif depth < 3:
        bind = re.findall(rf"^\s*(?:{root}\s*=\s*([\w.]+)\s*$|for\s+{root}\s+in\s+([\w.]+)\s*:)", code, re.M)
        exprs = {a or b for a, b in bind}
        if len(exprs) != 1:
            return None
        cur = _receiver_model(ix, code, exprs.pop(), model_of_self, depth + 1)
    else:
        return None
    types = Types(ix)
    for f in parts[1:]:
        if not cur:
            return None
        cur = types.comodel(cur, f)
    return cur


@functools.lru_cache(maxsize=512)
def never_runs_on(src, name, model, ix_key=None, depth=0):
    """True when no call of .name( in the checkout (tests, its own defs and super() chains left out) can be on records
    of `model`: no call at all (pos_stock _get_rounding_difference_vals), or every receiver is another model
    (l10n_sa_edi_pos pos.order._l10n_sa_is_phase_2_applicable: only ever called on account.move)."""
    ix = _IX.get(ix_key)
    import subprocess
    r = subprocess.run(["grep", "-rlE", "--include=*.py", "--include=*.xml", "--include=*.js", rf"\b{re.escape(name)}\b", src],
                       capture_output=True, text=True)
    for f in r.stdout.split():
        if "/tests/" in f or "/static/tests/" in f:
            continue
        text = open(f, encoding="utf-8", errors="ignore").read()
        for m in re.finditer(rf"\b{re.escape(name)}\b", text):
            line = text[text.rfind("\n", 0, m.start()) + 1:text.find("\n", m.end())]
            if re.match(rf"\s*(async\s+)?def\s+{re.escape(name)}\b", line) or re.search(rf"super\([^)]*\)\.{re.escape(name)}\(", line):
                continue
            if not f.endswith(".py") or not re.search(rf"\.{re.escape(name)}\(", line):
                return False                          # a view button, JS, a compute= / string reference: it runs
            if ix is None:
                return False
            recv = re.split(r"[=(,\s]\s*(?=[\w.]+(?:\([^()]*\))*$)", line[:line.find("." + name + "(")].strip())[-1]
            dstart = text.rfind("\n    def ", 0, m.start())
            code = text[dstart:m.start()]
            got = _receiver_model(ix, code, recv, _class_model_at(text, m.start()))
            if got is None or got == model:
                # a call inside a method that never runs itself does not count (pos_stock
                # _create_stock_valuation_lines -> _get_stock_valuation_vals)
                caller = re.match(r"\n    def (\w+)", code)
                cmodel = _class_model_at(text, m.start())
                if depth < 3 and caller and cmodel and caller.group(1) != name \
                        and never_runs_on(src, caller.group(1), cmodel, ix_key, depth + 1):
                    continue
                return False
    return True


_IX = {}


def callers_text(ix, name, extra=()):
    """Source of every method in the checkout that calls .name(, plus `extra` texts (the module being written)."""
    src = getattr(ix, "src", None)
    rows = tuple(c for _f, c in caller_sources(src, name)) if src else ()
    return rows + tuple(t for t in extra if f".{name}(" in t)


NO_READ = {"invalidate_model", "invalidate_recordset", "flush_model", "flush_recordset", "clear_caches",
           "_get_records_action", "has_access", "check_access", "_check_company_domain", "fields_get", "default_get"}


def _reads_at(body, m, helpers=None):
    """env['x'] at m reads: a method follows it, or it is kept in a name that searches / browses later
    (Ldap = self.env['res.company.ldap'] ... Ldap.search). An empty recordset to collect into reads nothing, nor does a
    private method of this module whose body reads nothing."""
    call = re.match(r"\s*\.\s*(\w+)\(", body[m.end():])
    if call and helpers and call.group(1) in helpers and not helpers[call.group(1)]:
        return False
    # cache and metadata calls touch no record and need no access (stock_account _run_avco:
    # env['product.value'].invalidate_model())
    if call and call.group(1) in NO_READ or re.match(r"\s*\.\s*(_fields|_name|_description|_table)\b", body[m.end():]):
        return False
    name = re.search(r"(\w+)\s*=\s*(?:self\.)?$", body[:m.start()].rsplit("\n", 1)[-1])
    # x = env['m'].browse(id) reads nothing until a field of x is: handed to another call or compared by id only
    # (sale_subscription _get_pricing: plan=subscription_plan into a sudo() call), it is no read of the user's
    if call and call.group(1) == "browse" and name and re.match(r"\s*\.\s*browse\([^()]*\)\s*$",
                                                                 body[m.end():].split("\n", 1)[0]):
        return bool(re.search(rf"\b{name.group(1)}\s*\.\s*(?!(?:id|ids|sudo)\b)\w+", body[m.end():]))
    if re.match(r"\s*\.", body[m.end():]):
        return True
    return bool(name) and bool(re.search(rf"\b{name.group(1)}\s*\.\s*(search\w*|browse|read\w*|_read_group|exists|name_search)\(",
                                         body[m.end():]))


@functools.lru_cache(maxsize=256)
def _screen_calls_at(src, name):
    import subprocess
    return subprocess.run(["grep", "-rqE", "--include=*.xml", "--include=*.js", rf"""['"]{re.escape(name)}['"]""", src]).returncode == 0


def _screen_calls(ix, name):
    """A view button or JavaScript names the method: a screen can run it."""
    return bool(getattr(ix, "src", None)) and _screen_calls_at(ix.src, name)


def _callers_all_sudo(ix, name, depth=0, community_of=None):
    """Every call of .name( outside tests (super() calls of its overrides left out) goes through sudo(): on the
    receiver, or on a name the caller bound to sudo() records first, or the caller is a private method that only runs
    as superuser itself and calls it on records of its own self (sale_planning _get_slot_calendar_and_resource:
    `resource = self.resource_id ... resource._get_calendars_validity_within_period(...)`, reached only through
    `self.sudo().with_context(...)._get_resource_work_info(...)`). community_of: the path of Odoo's own community
    file being checked: its enterprise callers do not count (hr_contract 18 resource_resource.py: the only unsudoed
    chain goes through project_enterprise; community ships and is tested without it)."""
    from .core_scope import community, in_core
    found = False
    if not getattr(ix, "src", None):
        return False                                  # no checkout to search: keep the finding
    skip_ent = bool(community_of) and community(ix.src, community_of) and in_core(community_of)
    for _f, code in caller_sources(ix.src, name):
        if skip_ent and not community(ix.src, _f):
            continue
        for m in re.finditer(rf"\.{re.escape(name)}\(", code):
            recv = _stmt_before(code, m.start()).strip()                         # the statement up to the call
            recv = re.split(r"[=(,]\s*(?=[\w.]+(?:\([^()]*\))*$)", recv)[-1] if "super()" not in recv else recv
            if recv.endswith("super()"):
                continue
            found = True
            root = re.match(r"(?:(?:return|yield|await|not|if|elif|and|or)\s+)*(\w+)", recv)
            bound = root and re.search(rf"^\s*{root.group(1)}\s*=\s*[^\n]*\.sudo\(\)", code[:m.start()], re.M)
            if "sudo()" in recv or bound:
                continue
            caller = re.match(r"\s*(?:async\s+)?def\s+(\w+)", code)
            if depth < 2 and caller and caller.group(1).startswith("_") and root \
                    and _self_records(code[:m.start()], root.group(1)) and not _screen_calls(ix, caller.group(1)) \
                    and _callers_all_sudo(ix, caller.group(1), depth + 1, community_of):
                continue
            return False
    return found


def _callers_all_autovacuum(ix, name):
    """Every caller of .name( (tests and super() left out) is an @api.autovacuum method, which ir.autovacuum runs only
    for an admin inside its cron (base ir_autovacuum.py _run_vacuum_cleaner): documents_account
    _get_gc_clear_bin_domain, called by documents' _gc_clear_bin only."""
    if not getattr(ix, "src", None):
        return False
    found = False
    for f, code in caller_sources(ix.src, name):
        if all("super()" in code[code.rfind("\n", 0, m.start()):m.start()] for m in re.finditer(rf"\.{re.escape(name)}\(", code)):
            continue
        try:
            text = open(f, encoding="utf-8", errors="ignore").read()
        except OSError:
            return False
        at = text.find(code)
        head = text[:at].rstrip().rsplit("\n", 3)[-3:] if at > 0 else []
        if not any(re.match(r"\s*@api\.autovacuum\b", h) for h in head):
            return False
        found = True
    return found


@functools.lru_cache(maxsize=256)
def _defs_anywhere(src, name):
    """The source of every `def name(` in the checkout (tests left out), joined."""
    import subprocess
    r = subprocess.run(["grep", "-rlE", "--include=*.py", rf"def {re.escape(name)}\(", src], capture_output=True, text=True)
    out = []
    for f in r.stdout.split():
        if "/tests/" in f:
            continue
        text = open(f, encoding="utf-8", errors="ignore").read()
        out += [m.group(0) for m in re.finditer(rf"\n    def {re.escape(name)}\(.*?(?=\n    def |\n\S|\Z)", text, re.S)]
    return "\n".join(out)


def _wizard_models(moddir):
    from .verify_grants import _wizards
    return _wizards(moddir, {})


ORM_ENTRY = {"create", "write", "unlink", "copy", "action_archive", "action_unarchive", "toggle_active", "name_create"}


def need_of(body, m):
    stmt = body[m.start():m.start() + 200].split("\n")[0]
    return "c" if ".create(" in stmt else "w" if re.search(r"\.(write|unlink)\(", stmt) else "r"


def _entries_gated(ix, core, method, target, moddir, need, depth=0, seen=None):
    """Every caller chain of `method` (in the checkout, tests and super() left out) starts at a public action_ / button_
    method whose buttons only groups that may `need` on `target` see. An ORM entry (create, write, archive ...), an
    RPC-callable public method, a sudo() call or an unknown caller ends the proof the other way, except sudo() (then
    the user's rights do not matter on that path)."""
    from .verify_grants import _buttons_only_for_readers
    seen = seen or set()
    if depth > 3 or (core, method) in seen:
        return False
    seen.add((core, method))
    calls = caller_sources(ix.src, method)
    if not calls:
        return False
    for f, code in calls:
        name = re.match(r"\s*(?:async\s+)?def\s+(\w+)", code)
        if not name:
            return False
        name = name.group(1)
        line = next((ln for ln in code.split("\n") if f".{method}(" in ln), "")
        if "sudo()" in line:
            continue                                  # this path runs as superuser
        try:
            text = open(f, encoding="utf-8", errors="ignore").read()
        except OSError:
            return False
        cmodel = _class_model_at(text, text.find(code)) if code in text else None
        if not cmodel or name in ORM_ENTRY:
            return False
        if re.match(r"(action|button)_", name):
            if not _buttons_only_for_readers(ix, cmodel, name, target, moddir, need):
                return False
            continue
        if not name.startswith("_"):
            return False                              # a public method any user may call over RPC
        # the step refuses everyone outside a group first (account _post: `if not self.env.su and not
        # self.env.user.has_group('account.group_account_invoice'): raise AccessError`), and this call runs after it
        guard = _step_guard(ix, cmodel, name)
        if guard and (re.search(rf"super\([^)]*\)\.{re.escape(name)}\(", code.split(f".{method}(")[0])
                      or guard[1] in code.split(f".{method}(")[0]):
            from .verify_grants import _module_rights
            from .verify_traps2 import _acl_and_groups as _ag
            rights = _module_rights(moddir, target, need)
            implied = _ag(tuple(getattr(ix, "paths", ())))[2]
            if rights and _implied_closure(implied, guard[0]) & rights:
                continue
        if not _entries_gated(ix, cmodel, name, target, moddir, need, depth + 1, seen):
            return False
    return True


@functools.lru_cache(maxsize=256)
def _step_guard_at(src, model, name):
    """(group, guard line) when a definition of `name` on `model` in the checkout starts by refusing everyone outside
    one group (`if not ... has_group('x.y'): raise ...`)."""
    import subprocess
    r = subprocess.run(["grep", "-rlE", "--include=*.py", rf"def {re.escape(name)}\(", src], capture_output=True, text=True)
    for f in r.stdout.split():
        if "/tests/" in f:
            continue
        text = open(f, encoding="utf-8", errors="ignore").read()
        for m in re.finditer(rf"\n    def {re.escape(name)}\(.*?(?=\n    def |\Z)", text, re.S):
            if _class_model_at(text, m.start() + 1) != model:
                continue
            head = "\n".join(m.group(0).split("\n")[:30])
            g = re.search(r"(if not (?:self\.env\.su and not )?self\.env\.user\.has_group\(\s*['\"]([\w.]+)['\"]\s*\)\s*:)\s*\n\s+raise\b", head)
            if g:
                return g.group(2), g.group(1)
    return None


def _step_guard(ix, model, name):
    return _step_guard_at(ix.src, model, name)


def _ix_key(ix):
    _IX[id(ix)] = ix
    return id(ix)


def _compute_as_root(ix, model, compute):
    """Every field `compute` fills on `model` is computed as superuser: compute_sudo=True on one of its definitions,
    or stored without compute_sudo=False (the ORM default for stored computes)."""
    try:
        names = {n for n, c in ix.q("select m.name, m.code from members m join classes c on c.id = m.class_id "
                                     "where c.model = ? and m.kind != 'method' and m.code like ?", (model, f"%{compute}%"))}
    except Exception:  # noqa: BLE001
        return False
    if not names:
        return False
    for n in names:
        code = " ".join(c for (c,) in ix.q("select m.code from members m join classes c on c.id = m.class_id "
                                             "where c.model = ? and m.name = ? and m.kind != 'method'", (model, n)))
        if not (re.search(r"compute_sudo\s*=\s*True", code)
                or (re.search(r"store\s*=\s*True", code) and not re.search(r"compute_sudo\s*=\s*False", code))):
            return False
    return True


def _no_acl_core(ix, core):
    """No access row of the checkout gives anyone write on `core` (a mixin: mail.thread, ir.websocket, base)."""
    writers = _acl_and_groups(tuple(ix.paths))[0]
    return not writers.get(core.replace(".", "_"))


def _field_groups_read(ix, core, compute, readers, mod):
    """Every field `compute` fills on `core` has groups=, and each of those groups may read through `readers`."""
    try:
        codes = [c for (c,) in ix.q("select m.code from members m join classes c on c.id = m.class_id where c.model = ? "
                                    "and m.kind != 'method' and m.code like ?", (core, f"%{compute}%"))]
    except Exception:  # noqa: BLE001
        return False
    gs = [re.search(r"groups\s*=\s*['\"]([\w.,]+)['\"]", c) for c in codes]
    if not codes or not all(gs):
        return False
    writers, readable, implied = _acl_and_groups(tuple(ix.paths))
    rd = {g if "." in g else f"{mod}.{g}" for g in readers}
    return all(_implied_closure(implied, g) & rd for m in gs for g in m.group(1).split(","))


def _own_link_guard_lines(fn, own_fields):
    """Lines after an early `continue` / `return` unless the values or the record carry one of the module's own
    fields (repair stock_move.py create: `if not vals.get('repair_id') ...: continue`, `if not move.repair_id:
    continue`): only the module's own flows pass that link, so its users run what follows."""
    import ast
    out = set()
    for node in ast.walk(fn):
        for body in (getattr(node, "body", None), getattr(node, "orelse", None)):
            if not isinstance(body, list):
                continue
            for i, st in enumerate(body):
                if isinstance(st, ast.If) and st.body and isinstance(st.body[-1], (ast.Continue, ast.Return)):
                    t = ast.unparse(st.test)
                    if any(re.search(rf"\bnot\s+(?:\w+\.get\(\s*['\"]{f}['\"]|\w+\.{f}\b)", t) for f in own_fields):
                        for later in body[i + 1:]:
                            out.update(range(later.lineno, later.end_lineno + 1))
    # a list filled only there, used after the loop (hr res_users.py create: `if employee_create_vals: ...create(...)`)
    filled = {n.func.value.id for n in ast.walk(fn) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "append"
              and isinstance(n.func.value, ast.Name) and n.lineno in out}
    others = {n.func.value.id for n in ast.walk(fn) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "append"
              and isinstance(n.func.value, ast.Name) and n.lineno not in out}
    for node in ast.walk(fn):
        if isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id in filled - others:
            for st in node.body:
                out.update(range(st.lineno, st.end_lineno + 1))
    return out


def _caller_opt_in_lines(fn, cls):
    """Lines of fn that run only when the caller asks for them: inside an `if` on its context, or on a vals key that is
    a non-stored field of this class (a switch a screen sets: hr res_users.py 143 create_employee_id). A stored field
    in vals is the ordinary flow (event_crm: vals.get('state') == 'open' is every confirmation): not an opt-in."""
    import ast
    switches = {t.id for st in cls.body if isinstance(st, ast.Assign) and isinstance(st.value, ast.Call)
                for t in st.targets if isinstance(t, ast.Name)
                and any(k.arg == "store" and isinstance(k.value, ast.Constant) and k.value.value is False
                        for k in st.value.keywords)}
    # a field this module adds to the core model is set by the module's own screens only (purchase_alternative
    # alternative_po_ids): an `if` on it in the values is the module's flow, as a switch is
    own = {t.id for st in cls.body if isinstance(st, ast.Assign) and "fields." in ast.unparse(st.value)
           for t in st.targets if isinstance(t, ast.Name)}
    # a context key read into a name first (repair stock_lot.py: active_repair_id = self.env.context.get(...))
    from_ctx = {t.id for st in ast.walk(fn) if isinstance(st, ast.Assign)
                and re.search(r"context\.get\(", ast.unparse(st.value)) for t in st.targets if isinstance(t, ast.Name)}
    out = set()
    for node in ast.walk(fn):
        if not isinstance(node, ast.If):
            continue
        test = ast.unparse(node.test)
        keys = set(re.findall(r"\bvals(?:_list)?(?:\.get\(|\[)\s*['\"](\w+)['\"]", test)) | \
            set(re.findall(r"['\"](\w+)['\"]\s+in\s+vals\b", test))
        if re.search(r"context\.get\(|\bin self\.(env\.)?_?context\b", test) or (keys and keys <= switches | own) \
                or any(re.search(rf"\b{n}\b", test) for n in from_ctx):
            for st in node.body + node.orelse:
                out.update(range(st.lineno, st.end_lineno + 1))
    return out


def _step_users_read(ix, core, model, readers, mod, need="r"):
    """Every group that may write core (its users: a stock manager runs stock.rule.run) implies a group that may read
    the own model (mrp.bom: stock.group_stock_user, implied by stock.group_stock_manager), counting the read rows
    bridge modules add (sale_mrp lets salesmen read mrp.bom; it installs itself with sale and mrp). With need "c" / "w"
    `readers` are the groups that may create / write it, and only they count. Unknown: False."""
    writers, readable, implied = _acl_and_groups(tuple(ix.paths))
    readers = {g if "." in g else f"{mod}.{g}" for g in readers} | \
        (readable.get(model.replace(".", "_"), set()) if need == "r" else set())
    users = writers.get(core.replace(".", "_"), set())
    # Settings administrators are no ordinary user of an app's step (payment.transaction: system + billing write it,
    # base/security/base_groups.xml:46 implies no app group); a step only they may run is an admin step. Same for the
    # Access Rights administrator (mail's ir.model.fields unlink: base.group_erp_manager writes ir.model.fields)
    plain = users - {"base.group_system", "base.group_erp_manager"}
    return bool(users) and all(_implied_closure(implied, g) & readers for g in plain)


def _implied_closure(implied, group):
    out, todo = set(), [group]
    while todo:
        g = todo.pop()
        if g not in out:
            out.add(g)
            todo += implied.get(g, ())
    return out


@functools.lru_cache(maxsize=4)
def _acl_and_groups(paths):
    """({model (x_y): groups with write / create / unlink}, {model: groups with read}, {group: groups its implied_ids
    name}) over every module of the checkout: security/ access files and res.groups records (security/, data/ XML)."""
    import csv
    writers, readable, implied = {}, {}, {}
    for p, _r, mod, _s in paths:
        full = lambda g: g if "." in g else f"{mod}.{g}"   # noqa: E731
        for sub in ("security", "data"):
            d = os.path.join(p, sub)
            for f in (os.listdir(d) if os.path.isdir(d) else ()):
                path = os.path.join(d, f)
                if f in ("ir.access.csv", "ir.model.access.csv"):
                    for row in csv.DictReader(open(path, encoding="utf-8", errors="ignore")):
                        g = (row.get("group_id/id") or row.get("group_id:id") or "").strip()
                        model = (row.get("model_id/id") or row.get("model_id:id") or row.get("model_id") or "").strip()
                        key = model.split(".")[-1].removeprefix("model_") if ("model_id:id" in row or "model_id/id" in row) \
                            else model.replace(".", "_")
                        op = row.get("operation") or ""
                        if g and (set(op) & set("cud") or any((row.get(k) or "").strip() == "1"
                                                              for k in ("perm_write", "perm_create", "perm_unlink"))):
                            writers.setdefault(key, set()).add(full(g))
                        if g and ("r" in op or (row.get("perm_read") or "").strip() == "1"):
                            readable.setdefault(key, set()).add(full(g))
                elif f.endswith(".xml"):
                    xml = open(path, encoding="utf-8", errors="ignore").read()
                    if "implied_" not in xml:
                        continue
                    for m in re.finditer(r"<record\b([^>]*)>(.*?)</record>", xml, re.S):
                        rid = re.search(r'\bid="([\w.]+)"', m.group(1))
                        imp = re.search(r'name="implied_ids"[^>]*eval="([^"]*)"', m.group(2))
                        if rid and imp and 'model="res.groups"' in m.group(1):
                            implied.setdefault(full(rid.group(1)), set()).update(
                                full(r) for r in re.findall(r"ref\(['\"]([\w.]+)['\"]\)", imp.group(1)))
                        # 20 declares some the other way: base.group_everyone implied_by user, portal, public
                        by = re.search(r'name="implied_by_ids"[^>]*eval="([^"]*)"', m.group(2))
                        if rid and by and 'model="res.groups"' in m.group(1):
                            for r in re.findall(r"ref\(['\"]([\w.]+)['\"]\)", by.group(1)):
                                implied.setdefault(full(r), set()).add(full(rid.group(1)))
    return writers, readable, implied


# ── core-flow-access: a call inside a method that runs as superuser ──
def _stmt_before(code, pos):
    """The statement text up to `pos`, across the lines of an open call (`x = self.sudo().with_context(\\n...\\n)._f(`)."""
    depth, i = 0, pos
    while i > 0:
        c = code[i - 1]
        if c in ")]}":
            depth += 1
        elif c in "([{":
            if depth == 0:
                break
            depth -= 1
        elif c == "\n" and depth == 0:
            break
        i -= 1
    return code[i:pos]


def _self_records(before, root):
    """`root` holds records of the method's own self: it is self, or every assignment to it before the call starts
    from self (self.resource_id, self.env['x'].browse(...))."""
    if root == "self":
        return True
    vals = re.findall(rf"^\s*{re.escape(root)}\s*=\s*(\S.*)$", before, re.M)
    return bool(vals) and all(v.startswith("self.") for v in vals)

if __name__ == "__main__":
    check_traps = check_traps2
    srch = ["class C:", "    def _search_is_overdue(self, operator, value):",
            "        overdue = [('state', 'not in', ['done'])]",
            "        if (operator == '=' and value) or (operator == '!=' and not value):", "            return overdue",
            "        return [('state', '=', 'done')]", "    def _search_late(self, operator, value):",
            "        if operator not in ('in', 'not in'):", "            return NotImplemented", "        return []"]
    got = [(f[0], f[2]) for f in check_traps(None, "/m/models/s.py", srch, set(range(1, 11)))]
    assert got == [(4, "search-operator")], got
    # a UserError for the other operators: the ORM retries with '=' per value (core purchase _search_is_late): quiet;
    # a ValueError is not caught: every filter fails
    rs = ["class W:", "    def _search_state(self, operator, value):", "        if operator != '=':",
          "            raise ValidationError('Unsupported search')", "        return [('end_date', '>=', fields.Date.today())]"]
    assert check_traps(None, "/m/models/w.py", rs, set(range(1, 6))) == []
    rs[3] = "            raise ValueError('Unsupported search')"
    got = [(f[0], f[2], "does not catch" in f[3]) for f in check_traps(None, "/m/models/w.py", rs, set(range(1, 6)))]
    assert got == [(3, "search-operator", True)], got
    pr = ["class A:", "    def _system_prompt(self):", "        return ('Reply with JSON: \"when\": \"YYYY-MM-DDTHH:MM\"')",
          "    def _system_prompt2(self):", "        now = fields.Datetime.now()",
          "        return f'Today is {now}. Reply with JSON: \"when\": \"YYYY-MM-DDTHH:MM\"'",
          "    def _parse(self, text):", "        \"\"\"Customer local 'YYYY-MM-DD HH:MM' to UTC.\"\"\"",
          "    def _prompt3(self):", "        local_now = fields.Datetime.now()",
          "        return 'You are an agent. Local time: %s. JSON callback_at ISO 8601' % (local_now.strftime('%A %H:%M'))",
          "    def _fetch(self):",     # plain API code: json and a date format, no instruction to a model
          "        return requests.post(url, json={'prompt': p, 'from': d.strftime('YYYY-MM-DD')})"]
    got = [(f[0], f[2]) for f in check_traps(None, "/m/models/p.py", pr, set(range(1, 15)))]
    assert got == [(3, "prompt-no-date"), (11, "prompt-no-date")], got
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "voice")
        files = {"models/call.py": "class Call:\n    _name = 'voice.call'\n",
                 "security/ir.access.csv": "id,name,model_id,group_id/id,operation,domain\n"
                                           "# a comment row (short: None values)\n"
                                           "a,a,voice.call,voice.group_voice_user,r,\nr,r,voice.call,,crud,\"[]\"\n",
                 "views/lead.xml": '<odoo><record id="v" model="ir.ui.view"><field name="inherit_id" '
                                   'ref="crm.crm_lead_view_form"/><field name="arch" type="xml"><div name="button_box">'
                                   '<button name="x" type="object"><field name="call_count"/></button></div></field>'
                                   '</record></odoo>'}
        for rel, body in files.items():
            os.makedirs(os.path.dirname(os.path.join(mod, rel)), exist_ok=True)
            open(os.path.join(mod, rel), "w").write(body)
        lead = ["class Lead:", "    _inherit = 'crm.lead'", "    call_ids = fields.One2many('voice.call', 'lead_id')",
                "    call_count = fields.Integer(compute='_compute_call_count')", "    def _compute_call_count(self):",
                "        for lead in self:", "            lead.call_count = len(lead.call_ids)"]
        got = [(f[0], f[2]) for f in check_traps(None, os.path.join(mod, "models/lead.py"), lead, set(range(1, 8)), mod, {})]
        assert got == [(7, "compute-access")], got
        # a portal reader row says nothing about internal users
        open(os.path.join(mod, "security/ir.access.csv"), "a").write("p,p,voice.call,base.group_portal,r,\n")
        got = [(f[0], f[2]) for f in check_traps(None, os.path.join(mod, "models/lead.py"), lead, set(range(1, 8)), mod, {})]
        assert got == [(7, "compute-access")], got
        sa = ['<odoo>', '<record id="act_dash" model="ir.actions.server"><field name="model_id" ref="model_voice_call"/>',
              '<field name="state">code</field></record>', '<menuitem id="m" action="act_dash"/>', '</odoo>']
        got = [(f[0], f[2]) for f in check_traps(None, os.path.join(mod, "views/dash.xml"), sa, set(range(1, 6)), mod, {})]
        assert got == [(2, "server-action-write")], got
        sa[1] = sa[1].replace('ref="model_voice_call"/>', 'ref="model_voice_call"/><field name="group_ids" eval="[]"/>')
        assert not check_traps(None, os.path.join(mod, "views/dash.xml"), sa, set(range(1, 6)), mod, {})
        fm = ['<odoo>', '<record id="act_me" model="ir.actions.act_window"><field name="res_model">res.users</field>',
              '<field name="view_mode">form</field><field name="res_id" eval="False"/></record>', '<menuitem id="m2" action="act_me"/>', '</odoo>']
        got = [(f[0], f[2]) for f in check_traps(None, os.path.join(mod, "views/me.xml"), fm, set(range(1, 6)), mod, {})]
        assert got == [(2, "form-no-record")], got
        # the menu sits under a root for a group that may write (a manager implying it): the read-only users never see it
        open(os.path.join(mod, "security/ir.access.csv"), "a").write("w,w,voice.call,voice.group_voice_writer,cru,\n"
                                                                     "p,p,voice.call,base.group_portal,r,\n")
        sa = ['<odoo>', '<record id="act_dash" model="ir.actions.server"><field name="model_id" ref="model_voice_call"/>',
              '</record><record id="group_voice_manager" model="res.groups"><field name="implied_ids" '
              'eval="[(4, ref(\'group_voice_writer\'))]"/></record>',
              '<menuitem id="root" groups="group_voice_manager"><menuitem id="m" action="act_dash"/></menuitem>', '</odoo>']
        _rights.cache_clear()
        _module_scan.cache_clear()
        assert not check_traps(None, os.path.join(mod, "views/dash.xml"), sa, set(range(1, 6)), mod, {})
        sa[3] = '<menuitem id="root" groups="base.group_user"><menuitem id="m" action="act_dash"/></menuitem>'
        assert [f[2] for f in check_traps(None, os.path.join(mod, "views/dash.xml"), sa, set(range(1, 6)), mod, {})] \
            == ["server-action-write"]
        lead[6] = "            lead.call_count = len(lead.sudo().call_ids)"
        _module_scan.cache_clear()
        assert not check_traps(None, os.path.join(mod, "models/lead.py"), lead, set(range(1, 8)), mod, {})
    print("ok")
