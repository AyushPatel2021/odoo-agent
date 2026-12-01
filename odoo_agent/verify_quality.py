"""Mistakes a user hits in money, dates and data, and code that is not written the way Odoo's own modules are. WARN
unless the code surely breaks."""
import ast
import os
import re

TRUTHY_GUARD = re.compile(r"<=?\s*0(\.0)?\b|>\s*0(\.0)?\b|float_is_zero|float_compare|compare_amounts|is_zero\(|"
                          r"\bif not \w*(amount|total|balance)")


def _src(text, node):
    return ast.get_source_segment(text, node) or ""


_FUNCS = {}


def _funcs(tree):
    # the checks of one run ask this of the same tree dozens of times (38 per edit on a 565-line model): walk it once
    hit = _FUNCS.get(id(tree))
    if hit is None or hit[0] is not tree:
        hit = _FUNCS[id(tree)] = (tree, [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))])
    return list(hit[1])


def settings_prefixes(ix, tree, added, classes, mod=None):
    """res.config.settings gives field names a meaning (res_config.py _get_classified_fields): default_* needs
    default_model, group_* needs implied_group and a boolean / selection type, module_* a boolean / selection. Any
    other use raises when Settings is saved (`default_warranty_months` alone: Settings can never be saved)."""
    src = open(os.path.join(ix.src, "odoo", "addons", "base", "models", "res_config.py"), encoding="utf-8", errors="ignore").read() \
        if os.path.isfile(os.path.join(ix.src, "odoo", "addons", "base", "models", "res_config.py")) else ""
    rules = {p: need for p, need in (("default_", "default_model"), ("group_", "implied_group"), ("module_", None))
             if f"startswith('{p}')" in src}
    out = []
    for cls in classes:
        for st in cls.body:
            if not (isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name)
                    and isinstance(st.value, ast.Call) and st.lineno in added):
                continue
            name, call = st.targets[0].id, st.value
            ftype = getattr(call.func, "attr", "")
            if any(h["module"] != mod for h in _member_hits(ix, "res.config.settings", name)[0]):
                continue                                  # a redefinition keeps implied_group / default_model of the original
            kws = {k.arg for k in call.keywords}
            for prefix, need in rules.items():
                if not name.startswith(prefix):
                    continue
                if need and need not in kws:
                    out.append((st.lineno, "ERROR", "config", f"{name}: a settings field named {prefix}... must have "
                                f"{need}= (Odoo treats the name specially, res_config.py), so saving Settings raises. Rename "
                                f"it (e.g. {name[len(prefix):]}_default) or add {need}="))
                elif prefix in ("group_", "module_") and ftype not in ("Boolean", "Selection"):
                    out.append((st.lineno, "ERROR", "config", f"{name}: a settings field named {prefix}... must be a "
                                "Boolean or Selection (res_config.py), so saving Settings raises. Rename it"))
    return out



def _member_hits(ix, model, name):
    from .cmd_where import member_hits
    return member_hits(ix, model, name)


def check_money_dates(ix, path, lines, added, moddir, vfs):
    """A vendor / customer invoice built from a computed total with no zero / negative guard (Odoo refuses to
    post a negative invoice); a 'day of month' compared with == (a month with fewer days is skipped); '50k'
    stripped to 50; a follow-up activity due today in code that knows the agreed date."""
    if "/tests/" in path:
        return []
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out = []
    # a period document (statement / payout) dated 'today' with no period: a late close lands in the wrong month
    for c in (n for n in tree.body if isinstance(n, ast.ClassDef) and n.lineno in added):
        body = _src(text, c)
        if re.search(r"^\s+_name\s*=\s*['\"][\w.]*(statement|payout|settlement|closing)", body, re.M) \
                and re.search(r"fields\.Date\([^)]*default\s*=\s*(fields\.Date\.(context_)?today|lambda)", body) \
                and not re.search(r"^\s+(date_from|date_to|date_start|date_end|period_\w+|month)\s*=", body, re.M):
            out.append((c.lineno, "WARN", "period-doc", f"{c.name} is a period document dated today with no period: a "
                        "close done in the next month files the old month under the new one. Add date_from / date_to, "
                        "take the sources up to date_to and group reports by them"))
    for fn in _funcs(tree):
        body = _src(text, fn)
        start = fn.lineno
        if not any(ln in added for ln in range(start, (fn.end_lineno or start) + 1)):
            continue
        # the guard may sit in the button that calls this helper (action_create_bill checks, _create_bill creates)
        callers = [_src(text, f) for f in _funcs(tree) if f is not fn and re.search(rf"\.{fn.name}\(", _src(text, f))]
        if re.search(r"['\"]move_type['\"]\s*:\s*['\"](in|out)_invoice['\"]", body) and re.search(r"account\.move['\"]\]\s*(\.\w+\([^)]*\))*\.create\(", body) \
                and not TRUTHY_GUARD.search(body) and not any(TRUTHY_GUARD.search(c) for c in callers):
            out.append((start, "WARN", "negative-move", f"{fn.name} creates an invoice / bill from a computed total with no "
                        "check for a zero or negative total: Odoo refuses to post a negative invoice. Skip it and carry the "
                        "balance to the next period, or create a refund (in_refund / out_refund) instead"))
        # == or the early-exit form `if today.day != company.close_day: continue`: same skipped
        # month. != only against a setting / field (core's `period_start.day != 1` and monthrange checks are fine)
        for m in re.finditer(r"\.day\s*==|==\s*[\w.]*\.day\b|\.day\s*!=\s*(?!\d|calendar|monthrange)[a-z_]\w*\.\w+|"
                             r"(?<![\d)])\b[a-z_]\w*\.\w*day\w*\s*!=\s*[\w.]*\.day\b", body):
            if _whole_month_test(body, m) or _same_month(body, m):
                continue
            out.append((start + body.count("\n", 0, m.start()), "WARN", "day-of-month", "comparing a day of month with ==: in a "
                        "month that has no such day (31, or 29 to 31 in February) or when the job did not run that day, the "
                        "month is skipped. Use >= and remember the last period done (or a monthly scheduled job)"))
        for m in re.finditer(r"re\.sub\(\s*r?['\"]\[\^[^'\"]*(0-9|\\d)[^'\"]*\]['\"]", body):
            # an identifier, not an amount: letters are kept (l10n_ar `[^0-9a-zA-Z]`, sepa `[^A-Z0-9]`) or the text
            # is a tax / identity number cleaned for its check digit (l10n_uy `re.sub("[^0-9]", "", self.vat)`)
            if re.search(r"A-Z|a-z", m.group(0)) or re.match(
                    r"[^\n]*?,\s*[^,\n]*,\s*[\w.]*(vat|ident|iban|cuit|rut|nif|siren|siret|_code|code_)\w*",
                    body[m.end():], re.I):
                continue
            if re.search(r"\b(float|int)\(", body[body.rfind("\n", 0, m.start()) + 1:m.start() + 300]):  # float(re.sub(..)) too
                out.append((start + body.count("\n", 0, m.start()), "WARN", "lossy-number", "stripping every non-digit before "
                            "float() turns '50k' into 50 and '1,5 M' into 15: parse the unit (k / m / thousand) and the "
                            "decimal separator, or ask the outside service to return a plain number"))
        if re.search(r"date_deadline\s*=\s*(fields\.Date\.(today|context_today)|date\.today|datetime\.now)", body) \
                and re.search(r"\b\w*(callback|meeting|agreed|appointment|follow_?up)\w*(_date|_datetime|_at|_time)\b", body):
            ln = start + body.count("\n", 0, re.search(r"date_deadline\s*=", body).start())
            out.append((ln, "WARN", "activity-date", "the follow-up activity is due today although this code has the agreed "
                        "date / time: use that date as date_deadline (in the user's timezone)"))
    return sorted(set(out))


def check_data_integrity(ix, path, lines, added, moddir, vfs):
    """Markup mixed with plain text (the text is escaped: notes show raw <p> tags), an Html field sent to
    an outside service without html2plaintext, a stored compute that reads fields its @api.depends does not list (the
    value never updates, a cost stays 0), a search inside a loop (one query per record)."""
    if "/tests/" in path:
        return []
    from .verify_flow import _module_field_defs
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    from .verify_module import _class_models
    out, defs = [], _module_field_defs(moddir, vfs)
    html_fields = {n for (_m, n), code in defs.items() if re.match(r"fields\.Html\(", code)}
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) and node.lineno in added:
            sides = [_src(text, node.left), _src(text, node.right)]
            if any(x.startswith("Markup(") for x in sides) and any(re.match(r"['\"f]", x) and "<" in x for x in sides):
                out.append((node.lineno, "WARN", "html-concat", "Markup + a plain string: the plain string is escaped, so "
                            "its tags show as text. Build it with Markup('...%s...') % value (values get escaped, the "
                            "template does not) or markupsafe's join"))
        # an Html field glued to plain text ((lead.description or '') + note, f"{lead.description}\n{note}")
        parts = [_src(text, node.left), _src(text, node.right)] if isinstance(node, ast.BinOp) \
            and isinstance(node.op, ast.Add) else [_src(text, v.value) for v in node.values
                                                   if isinstance(v, ast.FormattedValue)] if isinstance(node, ast.JoinedStr) else []
        # every part Html (an Html field, or a local holding one: `d = self.description or ""`): Markup + Markup is
        # Markup, nothing is escaped
        html_part = lambda x: _html_ref(x, html_fields) or (re.fullmatch(r"\w+", x) and any(
            _html_ref(re.sub(r"\s+if\s+.+?\s+else\s+(''|\"\")\s*$", "", a), html_fields)
            for a in re.findall(rf"^\s*{x}\s*=\s*(.+)$", text[:text.find(x + " +")], re.M)))
        if getattr(node, "lineno", 0) in added and any(_html_ref(x, html_fields) for x in parts) \
                and not (isinstance(node, ast.BinOp) and all(html_part(x) for x in parts)) \
                and not any(re.match(r"(Markup|plaintext2html|html_sanitize|is_html_empty)\(", x) for x in parts) \
                and not _html_concat_harmless(tree, node, defs, html_fields):
            out.append((node.lineno, "WARN", "html-concat", "an Html field joined with plain text: the text is escaped "
                        "and line breaks are lost, so notes show raw tags. Append Markup('<p>%s</p>') % text "
                        "(or plaintext2html(text)) to the field value"))
    for fn in _funcs(tree):
        body = _src(text, fn)
        if not any(ln in added for ln in range(fn.lineno, (fn.end_lineno or fn.lineno) + 1)):
            continue
        if re.search(r"\b(requests\.(post|put|get)|urlopen|httpx\.)", body) and "html2plaintext" not in body:
            # the read's real type: not a method (`_logger.error(`: mail gif.py), not an HTTP response / exception
            # attribute (`response.content`: website_forum get_url_title), not this model's own non-Html field of the
            # same name (l10n_dk_reports wizard `description = fields.Char`)
            model = next((m for c, m in _class_models(tree) if c.lineno <= fn.lineno <= (c.end_lineno or 0)), None)
            plain = {n for (mm, n), code in defs.items() if mm == model and not code.startswith("fields.Html(")}
            hit = next((f for f in html_fields | {"description", "note"} if any(
                not re.match(r"(response|resp|res|req|request|r|result|e|err|error|exc|_logger|logger|log)$", m.group(1))
                and not (m.group(1) == "self" and f in plain)
                for m in re.finditer(rf"\b(\w+)\.{f}\b(?!\s*\()", body))), None)
            if hit and (hit in html_fields or re.search(rf"['\"]\w*['\"]\s*:\s*[\w.]+\.{hit}\b", body)):
                out.append((fn.lineno, "WARN", "html-outside", f"{fn.name} sends {hit} (an Html field) to an outside "
                            "service as is: the service gets <p> tags. Send html2plaintext(value) (odoo.tools)"))
        # only in scheduled jobs (they loop over every record); core computes and buttons search per record too
        from .verify_generic import _per_record_loop, _orm_query_per_item
        for loop in (n for n in ast.walk(fn) if isinstance(n, ast.For) and re.match(r"_?cron", fn.name)
                     and _per_record_loop(n, fn)):
            target = _src(text, loop.target)
            for call in ast.walk(loop):
                if isinstance(call, ast.Call) and getattr(call.func, "attr", "") in ("search", "search_count") \
                        and call.lineno in added and target and re.search(rf"\b{re.escape(target)}\b", _src(text, call)) \
                        and call.lineno > loop.lineno and _orm_query_per_item(call, fn):
                    out.append((call.lineno, "WARN", "search-in-loop", f"a search per {target} inside the loop: one query "
                                "per record. Search once before the loop (domain with 'in') and group the result "
                                "(_read_group / grouped())"))
                    break
    out += _stored_compute_depends(text, tree, added, defs, ix, moddir)
    return sorted(set(out))


def _html_ref(src, html_fields):
    m = re.fullmatch(r"\(?\s*([\w.]*)\.(\w+)(\s+or\s+(''|\"\"))?\s*\)?", src.strip())
    return bool(m) and (m.group(2) in html_fields
                        or m.group(2) == "description" and re.search(r"(lead|opportunit)\w*$", m.group(1)))


_PARENTS = {}
PARSERS = {"fromstring", "fragment_fromstring", "fragments_fromstring", "document_fromstring", "HTML", "XML"}


def _html_concat_harmless(tree, node, defs, html_fields):
    """The text never becomes an Html value, or nothing is lost when it does:
    - it is assigned to a plain-text field (account account.py _compute_display_name: display_name = f"...{description}")
    - it goes straight into an HTML parser to be inspected (ai_documents _ai_setup_sort_actions:
      lxml.html.fromstring(f"<div>{self.ai_sort_prompt or ''}</div>"))
    - the plain side is one-line labels (a field's string, record names, literals with no tag) with at most a trailing
      line break before the Html value, whose own block tags start the new line (l10n_au stp submit:
      _fields['stp_terms'].string + "\\n" + self.terms; mail followers edit: names + "\\n" + self.message)."""
    if id(tree) not in _PARENTS:
        _PARENTS.clear()
        _PARENTS[id(tree)] = {id(c): p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    parents, cur = _PARENTS[id(tree)], node
    while id(cur) in parents and isinstance(parents[id(cur)], (ast.BinOp, ast.BoolOp, ast.IfExp, ast.JoinedStr, ast.FormattedValue)):
        cur = parents[id(cur)]
    up = parents.get(id(cur))
    if isinstance(up, ast.Call) and cur in up.args and (getattr(up.func, "attr", "") or getattr(up.func, "id", "")) in PARSERS:
        return True
    if isinstance(up, ast.Assign) and up.value is cur and len(up.targets) == 1 and isinstance(up.targets[0], ast.Attribute):
        attr = up.targets[0].attr
        codes = [c for (_m, n), c in defs.items() if n == attr]
        if attr not in html_fields and (attr == "display_name" or codes and all(re.match(r"fields\.(Char|Text|Selection)\(", c)
                                                                                for c in codes)):
            return True
    if isinstance(node, ast.BinOp):
        html = [s for s in (node.left, node.right) if _html_ref(ast.unparse(s), html_fields)]
        plain = [s for s in (node.left, node.right) if s not in html]
        # the labels come first: text glued AFTER the Html value runs on after its last block (`description + note`)
        return len(html) == 1 and len(plain) == 1 and plain[0] is node.left and _one_line_labels(plain[0])
    return False


def _one_line_labels(e):
    """Text made of labels only: literals with no tag and no line break but a trailing one, a field's .string, record
    names (.name, .display_name, ", ".join(x.mapped('display_name'))), translations of such literals."""
    if isinstance(e, ast.Constant):
        return not isinstance(e.value, str) or ("<" not in e.value and "\n" not in e.value.rstrip("\n"))
    if isinstance(e, ast.Attribute):
        return e.attr in ("string", "name", "display_name")
    if isinstance(e, ast.Compare):
        return True
    if isinstance(e, ast.BoolOp):
        return all(_one_line_labels(v) for v in e.values)
    if isinstance(e, ast.BinOp) and isinstance(e.op, ast.Add):
        return _one_line_labels(e.left) and _one_line_labels(e.right)
    if isinstance(e, ast.IfExp):
        return _one_line_labels(e.body) and _one_line_labels(e.orelse)
    if isinstance(e, ast.Call):
        fname = getattr(e.func, "attr", "") or getattr(e.func, "id", "")
        if fname == "join" and isinstance(e.func.value, ast.Constant) and len(e.args) == 1:
            a = e.args[0]
            return _one_line_labels(e.func.value) and isinstance(a, ast.Call) and getattr(a.func, "attr", "") == "mapped" \
                and len(a.args) == 1 and isinstance(a.args[0], ast.Constant) and a.args[0].value in ("name", "display_name")
        if fname in ("_", "_lt") and e.args:
            return _one_line_labels(e.args[0])
    return False


def _stored_compute_depends(text, tree, added, defs, ix=None, moddir=None):
    out = []
    if moddir and os.path.basename(moddir.rstrip("/")).startswith("test_"):
        return out                               # a test fixture module (test_http stargate.py): no stored data to keep right
    from .verify_module import _class_models
    models = dict((id(c), m) for c, m in _class_models(tree))
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        own = {t.id for st in cls.body if isinstance(st, ast.Assign) for t in st.targets
               if isinstance(t, ast.Name) and isinstance(st.value, ast.Call) and "fields." in _src(text, st.value.func)}
        stored, triggers, set_once, editable = {}, {}, set(), set()
        # an _inherit class re-declaring an inherited field's attributes only (crm `email_normalized =
        # fields.Char(index='trigram')`, computed in mail.thread.blacklist): its triggers live elsewhere, unknown here
        names = {t.id: st.value for st in cls.body if isinstance(st, ast.Assign) for t in st.targets if isinstance(t, ast.Name)}
        inherit_only = "_inherit" in names and not (isinstance(names.get("_name"), ast.Constant) and names["_name"].value
                                                     not in ast.unparse(names["_inherit"]))
        attrs_only = {"index", "tracking", "copy", "groups", "readonly", "required", "store", "compute_sudo", "translate",
                      "prefetch", "precompute", "default_export_compatible"}
        for st in cls.body if inherit_only else ():
            if isinstance(st, ast.Assign) and isinstance(st.value, ast.Call) and "fields." in _src(text, st.value.func) \
                    and not st.value.args and {k.arg for k in st.value.keywords} <= attrs_only:
                own.discard(st.targets[0].id)
        for st in cls.body:
            if isinstance(st, ast.Assign) and isinstance(st.value, ast.Call) and "fields." in _src(text, st.value.func):
                kw = {k.arg: k.value for k in st.value.keywords}
                # a value fixed at creation never changes, so no recompute can be missed: readonly and not computed
                # (display_type, move_type, res_model), or a line's required parent link that cascades (order_id)
                is_true = lambda k: isinstance(kw.get(k), ast.Constant) and kw[k].value in (True, "True", "1")  # noqa: E731
                if "compute" not in kw and "related" not in kw and (is_true("readonly") or (
                        _src(text, st.value.func).endswith("Many2one") and is_true("required")
                        and isinstance(kw.get("ondelete"), ast.Constant) and kw["ondelete"].value == "cascade")):
                    set_once.add(st.targets[0].id)
                if isinstance(kw.get("related"), ast.Constant) and isinstance(kw["related"].value, str):
                    triggers[st.targets[0].id] = {kw["related"].value}
                elif isinstance(kw.get("compute"), ast.Constant):
                    triggers[st.targets[0].id] = kw["compute"].value
                    if "inverse" in kw or isinstance(kw.get("readonly"), ast.Constant) and not kw["readonly"].value:
                        editable.add(st.targets[0].id)   # the user can set it: its inputs do not decide it alone
                # readonly=False: an editable default, core lists only the triggers on purpose
                if "compute" in kw and isinstance(kw["compute"], ast.Constant) and "store" in kw and "readonly" not in kw \
                        and isinstance(kw["store"], ast.Constant) and kw["store"].value is True:
                    stored[kw["compute"].value] = st.targets[0].id
        fdeps, dynamic = {}, set()                       # compute method -> the paths its @api.depends lists
        for fn in (f for f in cls.body if isinstance(f, ast.FunctionDef)):
            for d in fn.decorator_list:
                if isinstance(d, ast.Call) and _src(text, d.func).endswith("depends"):
                    fdeps.setdefault(fn.name, set()).update(
                        a.value for a in d.args if isinstance(a, ast.Constant) and isinstance(a.value, str))
                    if any(not isinstance(a, ast.Constant) for a in d.args):
                        dynamic.add(fn.name)     # @api.depends(lambda self: ...): a list built at run time (unknown)
        # the model's other classes (dependency modules, mixins) add fields and @api.depends of overrides: Odoo
        # merges the depends of every override of a compute (fields.py get_depends walks the MRO)
        mtrig, mdeps, medit, monce = _model_triggers(ix, models.get(id(cls)), moddir)
        # readonly=False that no view of the module lets the user edit (sale_renting sale_order.py is_rental_order:
        # invisible="1" only, set from the context default and its compute): only its triggers move it
        editable |= medit
        if editable & own and moddir:
            views = _module_xml(moddir)
            editable -= {e for e in editable & own if _never_picked(views, e, models.get(id(cls)))}
        set_once |= monce - set(triggers)
        # a Many2oneReference and its model_field are one value: listing the id covers its model name (data_recycle
        # data_recycle_record.py res_id / res_model_name, both set when the record is generated)
        pairs = {st.targets[0].id: k.value.value for st in cls.body
                 if isinstance(st, ast.Assign) and isinstance(st.value, ast.Call) and isinstance(st.targets[0], ast.Name)
                 and _src(text, st.value.func).endswith("Many2oneReference")
                 for k in st.value.keywords if k.arg == "model_field" and isinstance(k.value, ast.Constant)}
        for m, roots in mdeps.items():
            fdeps[m] = fdeps.get(m, set()) | roots if roots is not None and m not in dynamic else None
        for name, trig in list(triggers.items()):
            if isinstance(trig, str):
                triggers[name] = fdeps.get(trig)               # no @api.depends: unknown triggers, never covered
        triggers = {**mtrig, **triggers}
        for fn in (f for f in cls.body if isinstance(f, ast.FunctionDef) and f.name in stored):
            if fn.name in dynamic or fdeps.get(fn.name, ()) is None:
                continue
            deps = set(fdeps.get(fn.name, ()))
            # a listed path triggers on every hop: 'a.b.c' covers a change of a, a.b and a.b.c
            covered = lambda t: any(p == t or p.startswith(t + ".") for p in deps)  # noqa: E731
            # ORM triggers are transitive (fields.py resolve_depends / models.py _modified_triggers): a related or
            # computed field whose own triggers are all listed is covered through them (crm email_normalized from
            # listed email_from) unless the user can also set it (readonly=False / inverse: mrp bom_id), and the
            # inputs of a listed computed field trigger it, so they trigger this one too (sale qty_to_invoice lists
            # qty_delivered, which depends on product_id through qty_delivered_method)
            while True:
                more = {n for n, t in triggers.items() if t and n not in editable and not covered(n)
                        and all(covered(x) for x in t)}
                more |= {x for d in {p.split(".")[0] for p in deps} if triggers.get(d) for x in triggers[d]} - deps
                # a listed field computed elsewhere whose compute this model overrides with more @api.depends
                # (planning_field_service_sale_timesheet planning_slot.py: _compute_sale_line_id depends on
                # partner_id, so a partner change recomputes sale_line_id and, through it, sale_order_id)
                more |= {x for d in {p.split(".")[0] for p in deps} for x in fdeps.get(f"_compute_{d}") or ()} - deps
                if not more:
                    break
                deps |= more
            listed = deps
            deps = {p.split(".")[0] for p in deps}
            deps |= {pairs[d] for d in deps if d in pairs}
            # a guard that freezes the value ('if rec.state == "done": continue') is not a dependency
            body = re.sub(r"^\s*if [^\n]*:\s*(#[^\n]*)?\n\s*continue\b.*$|^\s*if [^\n]*:\s*continue\b.*$", "",
                          _src(text, fn), flags=re.M)
            loop = "|".join(set(re.findall(r"\bfor (\w+) in self\b", body))) or "rec|record|line"
            if re.search(rf"\bnot (?:{loop})\.{stored[fn.name]}\b", body):
                continue       # filled once, only while empty (account_payment _compute_name `not payment.name`,
                               # sale_subscription `not order.origin_order_id`): later changes are ignored on purpose
            # a path that goes to the parent and back down its lines reaches this record's own field
            # (survey `survey_id.question_and_page_ids.is_page`, slides `channel_id.slide_ids.is_category`)
            deps |= {p.split(".")[-1] for p in listed if re.fullmatch(r"\w+_id\.\w+_ids\.\w+", p)}
            reads = {m.group(1) for m in re.finditer(rf"\b(?:{loop})\.(\w+)\b(?!\s*=[^=])", body)}
            assigned = set(re.findall(r"\.(\w+)\s*=[^=]", body))     # fields this method computes itself
            # a currency / unit read only for its rounding precision is not a trigger (core never lists it)
            assigned |= {f for f in reads if not re.search(
                rf"\b(?:{loop})\.{f}\b(?!\.(round|compare_amounts|is_zero|rounding|decimal_places)\b)", body)}
            # creation stamps and the id never change once the record exists
            missing = sorted((reads & own) - deps - assigned - set_once
                             - {stored[fn.name], "company_id", "id", "create_date", "create_uid"}
                             - _left_out_on_purpose(_src(text, fn), body, loop, stored[fn.name]))
            if missing and _recomputed_by_hand(moddir, stored[fn.name]):
                continue
            # a wizard's input no view lets the user change: filled once when the wizard opens (hr_expense
            # hr_expense_split.py currency_id, from the expense in default_get)
            # (its form, or the form of the wizard holding it as lines)
            if missing and moddir and "TransientModel" in " ".join(_src(text, b) for b in cls.bases):
                me = models.get(id(cls))
                hold = {me} | {m for (m, _f), d in defs.items()
                               if re.search(rf"""One2many\(\s*(?:comodel_name\s*=\s*)?['"]{re.escape(me or '')}['"]""", d)}
                views = _model_views(moddir, hold)
                missing = [f for f in missing if not (f not in triggers and views and _never_picked(views, f, me))]
            if missing and any(ln in added for ln in range(fn.lineno, (fn.end_lineno or fn.lineno) + 1)):
                out.append((fn.lineno, "WARN", "depends", f"{fn.name} computes the stored field {stored[fn.name]} from "
                            f"{', '.join(missing)}, which @api.depends does not list: the stored value is not updated when "
                            "they change (it can stay 0). Add them to @api.depends"))
    return out


_FILE_LINES = {}


def _model_triggers(ix, model, moddir):
    """({field: paths its related / @api.depends list, or None when unknown}, {compute method: merged @api.depends
    paths}, {computed fields the user can also set}, {fields fixed at creation}) over every class of `model` and its parents in the modules the
    checked module depends on (index)."""
    if not ix or not model or not moddir:
        return {}, {}, set(), set()
    import json
    from .verify import closure
    try:
        mods = closure(ix, os.path.basename(moddir.rstrip("/")))
        models, todo = {model}, [model]
        while todo and len(models) < 30:
            for (parents,) in ix.q("select c.parents from classes c join active a using(root, module) where c.model = ?",
                                   (todo.pop(),)):
                for par in json.loads(parents or "[]"):
                    if par not in models:
                        models.add(par)
                        todo.append(par)
        rows = ix.q("select c.module, c.file, m.name, m.kind, m.start, m.line, m.end from members m join classes c on "
                    f"c.id = m.class_id join active a using(root, module) where c.model in ({','.join('?' * len(models))})",
                    tuple(models))
    except Exception:  # noqa: BLE001  (no index)
        return {}, {}, set(), set()
    def seg(file, a, b):
        if file not in _FILE_LINES:
            try:
                _FILE_LINES[file] = open(file, encoding="utf-8", errors="ignore").read().split("\n")
            except OSError:
                _FILE_LINES[file] = []
        return "\n".join(_FILE_LINES[file][int(a) - 1:int(b)])
    computes, mdeps, editable, once = {}, {}, set(), set()
    for mod, file, name, kind, start, line, end in rows:
        if mod not in mods:
            continue
        if kind == "method":
            dec = seg(file, start, line - 1)
            for d in re.findall(r"@api\.depends\((.*?)\)\s*(?=@|$)", dec, re.S):
                roots = set(re.findall(r"['\"]([\w.]+)['\"]", d))
                dyn = "lambda" in d or not roots and d.strip()
                mdeps[name] = None if dyn or mdeps.get(name, set()) is None else mdeps.get(name, set()) | roots
        elif kind not in ("const",) and kind[:1].isupper():
            code = seg(file, start, end)
            rel = re.search(r"\brelated\s*=\s*['\"]([\w.]+)['\"]", code)
            comp = re.search(r"\bcompute\s*=\s*['\"](\w+)['\"]", code)
            if rel:
                computes[name] = {rel.group(1)}
            elif comp:
                computes[name] = comp.group(1)
                if re.search(r"\binverse\s*=|\breadonly\s*=\s*False", code):
                    editable.add(name)
            # fixed at creation (as in _stored_compute_depends): readonly and plain, or a cascading required parent
            elif re.search(r"\breadonly\s*=\s*True", code) or kind == "Many2one" and re.search(
                    r"\brequired\s*=\s*True", code) and re.search(r"\bondelete\s*=\s*['\"]cascade", code):
                once.add(name)
    trig = {f: (mdeps.get(c) if isinstance(c, str) else c) for f, c in computes.items()}
    return trig, mdeps, editable, once


def _has_company(ix, model, moddir=None):
    """True / False: the model has a company_id (or company_ids) field or its own _check_company_domain; None unknown."""
    import json
    try:
        models, todo = {model}, [model]                # its mixins and _inherits parents hold fields too
        while todo and len(models) < 30:
            for (parents,) in ix.q("select c.parents from classes c join active a using(root, module) where c.model = ?",
                                   (todo.pop(),)):
                for par in json.loads(parents or "[]"):
                    if par not in models:
                        models.add(par)
                        todo.append(par)
        marks = ",".join("?" * len(models))
        rows = ix.q("select 1 from members m join classes c on c.id = m.class_id join active a using(root, module) "
                    f"where c.model in ({marks}) and m.name in ('company_id', 'company_ids', '_check_company_domain') "
                    "limit 1", tuple(models))
        known = ix.q("select 1 from classes c join active a using(root, module) where c.model = ? limit 1", (model,))
    except Exception:  # noqa: BLE001  (no index)
        return None
    if rows:
        return True
    if moddir:                                     # a model of this module, not indexed yet
        for root, _d, files in os.walk(moddir):
            for f in files:
                t = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read() if f.endswith(".py") else ""
                if re.search(rf"_(?:name|inherit)\s*=\s*\[?['\"]{re.escape(model)}['\"]", t):
                    # the model's own class, not another class of the same file (account_reports account_report.py
                    # holds account.report, without company, next to report lines that have one)
                    try:
                        from .verify_module import _class_models
                        own = [c for c, m in _class_models(ast.parse(t)) if m == model]
                    except SyntaxError:
                        own = []
                    if any(isinstance(st, ast.Assign) and any(getattr(x, "id", "") in ("company_id", "company_ids")
                                                              for x in st.targets) for c in own for st in c.body):
                        return True
                    known = known or [1]
    return False if known else None


def check_company_comodel(ix, path, lines, added, moddir):
    """check_company=True on a Many2one whose comodel has no company: the field's domain reads company_id there."""
    out = []
    for ln in sorted(added):
        code = lines[ln - 1] if ln <= len(lines) else ""
        m = re.search(r"fields\.Many2one\(\s*(?:comodel_name\s*=\s*)?['\"]([\w.]+)['\"]", code)
        if not m:
            continue
        call = " ".join(lines[ln - 1:ln + 5])
        call = call[:call.find(")") + 1] if ")" in call else call
        if re.search(r"check_company\s*=\s*True", call) and _has_company(ix, m.group(1), moddir) is False:
            out.append((ln, "ERROR", "check-company", f"check_company=True on a link to {m.group(1)}, which has no "
                        "company_id: the field's domain reads company_id on it (odoo/orm/fields_relational.py "
                        "_description_domain, models.py _check_company_domain), so the view fails. Drop check_company here"))
    return out


def check_core_style(ix, path, lines, added, moddir, vfs):
    """Code written the way Odoo's own modules are: one model per file, wizards in wizard/,
    company checks, status fields that are not copied and are tracked, Command instead of tuples, no catch-all except,
    translations formatted after _()."""
    if "/tests/" in path:
        return []
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out, rel = [], os.path.relpath(path, moddir)
    classes = [c for c in tree.body if isinstance(c, ast.ClassDef)
               and re.search(r"_(name|inherit)\s*=", _src(text, c)) and "models." in " ".join(_src(text, b) for b in c.bases)]
    def model(c):
        m = re.search(r"^\s+_(name|inherit)\s*=\s*['\"]([\w.]+)['\"]", _src(text, c), re.M)
        return m.group(2) if m else c.name
    # one model per file: res_company.py holding res.company AND res.config.settings (both _inherit) is two
    distinct = list(dict.fromkeys(model(c) for c in classes))
    if len(distinct) > 1 and any(c.lineno in added for c in classes[1:]):
        out.append((classes[1].lineno, "WARN", "one-model", f"{len(distinct)} models in {rel} ({', '.join(distinct)}): Odoo "
                    "puts one model per file, named after it (res_company.py, res_config_settings.py), also for "
                    "inherited ones (skills/odoo-guidelines/guidelines/module_structure.md)"))
    for c in classes:
        bases = " ".join(_src(text, b) for b in c.bases)
        body = _src(text, c)
        if re.search(r"^\s+_auto\s*=\s*False", body, re.M):
            continue
        if "TransientModel" in bases and "res.config.settings" not in body and not rel.startswith("wizard") \
                and c.lineno in added:
            out.append((c.lineno, "WARN", "wizard-dir", f"{c.name} is a wizard (TransientModel) in {rel}: core keeps "
                        "wizards in wizard/ (Python and its views), imported from wizard/__init__.py"))
        # the links whose comodel has a company (crm.stage has none: check_company on it broke an install)
        linked = [(f, co) for f, co in re.findall(r"^\s+(\w+)\s*=\s*fields\.Many2one\(\s*(?:comodel_name\s*=\s*)?['\"]"
                                                 r"((?:res\.partner|product|stock|account|crm|sale)[\w.]*)['\"]", body, re.M)
                  # an unknown comodel (not in the index) is no company model either: account_reports
                  # account_report_snapshot.py report_id; with no index at all, judge by the name
                  if (_has_company(ix, co, moddir) is True if ix else True)]
        linked = _unguarded_links(c, bases, text, linked, moddir)
        if re.search(r"^\s+_name\s*=", body, re.M) and re.search(r"^\s+company_id\s*=\s*fields\.Many2one", body, re.M) \
                and "_check_company_auto" not in body and c.lineno in added and linked:
            out.append((c.lineno, "WARN", "check-company", f"{c.name} has company_id and links to company records "
                        f"({', '.join(f for f, _co in linked[:4])}): add _check_company_auto = True and check_company=True "
                        "on those Many2one fields (as core does) so a record cannot point to another company's data"))
        state = re.search(r"^\s+(state)\s*=\s*fields\.Selection\((.*?)\)\s*$", body, re.M | re.S)
        if state and c.lineno in added and "mail.thread" in body and ("copy=False" not in state.group(2) or "tracking" not in state.group(2)):
            out.append((c.lineno + body[:state.start()].count("\n"), "WARN", "state-field", f"{state.group(1)}: core status "
                        "fields have copy=False (a duplicate starts fresh) and tracking=True (changes show in the chatter)"))
    ignored = _ignored_excepts(tree, lines)
    for ln in sorted(added):
        code = lines[ln - 1].split("#")[0] if ln <= len(lines) else ""
        if re.search(r"[\[(,]\s*\(\s*[0-6]\s*,\s*(0|False|\w+\.id|\w+)\s*,", code) and re.search(r"_ids['\"]?\s*[:=]|_ids['\"]\s*:", code + (lines[ln - 2] if ln > 1 else "")):
            out.append((ln, "WARN", "command", "x2many command tuples ((0, 0, vals), (6, 0, ids), (4, id)): core uses "
                        "Command.create / Command.set / Command.link (from odoo import Command)"))
        if ln in ignored:
            out.append((ln, "WARN", "broad-except", "catching every exception and ignoring it hides real bugs (and can leave the "
                        "transaction broken): catch the specific errors you expect (UserError, ValidationError, "
                        "requests.RequestException, ...)"))
        # an escaped quote (\") inside the text is no end of the string: _("The line \"%s\" has no account.", x) fired
        if re.search(r"\b_\(\s*f['\"]|\b_\(\s*(['\"])(?:\\.|(?!\1)[^\\])*\1\s*%", code):
            out.append((ln, "WARN", "translation", "_() of an already formatted string: the translated text is never "
                        "found. Pass the values to _(): _(\"Claim %s approved\", name)"))
    return sorted(set(out))


# ── check-company: only links the record's company does not already bound ──
def _unguarded_links(c, bases, text, linked, moddir):
    """the (field, comodel) links of class c that can still point to another company's record."""
    if "TransientModel" in bases or os.path.basename(moddir.rstrip("/")).startswith("test_"):
        # a wizard's rows are thrown away: the records it writes are checked by their own model (account_asset
        # wizard/asset_modify.py); a test_* module's models only serve its tests
        return []
    if "_check_company(" in text:                 # the class checks the company itself (self._check_company() in write)
        return []
    decl = {}
    for st in c.body:
        if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name) \
                and isinstance(st.value, ast.Call):
            decl[st.targets[0].id] = {k.arg: k.value for k in st.value.keywords if k.arg}
    comp = decl.get("company_id", {})
    rel = comp.get("related")
    # company_id = related('journal_id.company_id'): the company follows that link (account_auto_transfer
    # transfer_model.py), so the link cannot point elsewhere
    source = rel.value.split(".")[0] if isinstance(rel, ast.Constant) and isinstance(rel.value, str) else None
    left, views = [], None
    name = next((st.value.value for st in c.body if isinstance(st, ast.Assign) and getattr(st.targets[0], "id", "") == "_name"
                 and isinstance(st.value, ast.Constant)), None)
    for f, co in linked:
        kw = decl.get(f, {})
        dom = ast.unparse(kw["domain"]) if "domain" in kw else ""
        if f == source or "company" in dom or "related" in kw or "compute" in kw \
                or any(isinstance(kw.get(k), ast.Constant) and kw[k].value is True for k in ("check_company", "readonly")):
            # a domain on the company or check_company=True limits the choice (account_asset account_asset.py:
            # check_company=True on each account); a related / computed / readonly link is set by code from the
            # record's own data, never picked by the user (sale_subscription sale_order_log.py, l10n_uy_edi
            # l10n_uy_edi_document.py move_id)
            continue
        if views is None:
            views = _module_xml(moddir)
        # the module's form limits the choice (documents_account documents_account_folder_setting_views.xml:
        # <field name="journal_id" domain="[('company_id', '=', company_id)]"/>)
        if re.search(rf"<field\s(?=[^>]*\bname=['\"]{f}['\"])[^>]*\bdomain=(\"[^\"]*|'[^']*)company", views):
            continue
        # no view of the module lets the user pick it: shown readonly / invisible only, or not shown at all while the
        # module has views of the model (l10n_au_hr_payroll_account super stream payment_id invisible="1",
        # l10n_be_reports isoc_prepayment_pay_form return_id): the code sets it from the record's own data
        if _never_picked(views, f, name):
            continue
        if _company_safe_reads(moddir, f, name or ""):
            continue
        # the class checks the company of that link itself (l10n_in_reports_gstr 18 gst_return_period.py
        # _check_tax_unit: @api.constrains('tax_unit_id') comparing its main_company_id with company_id)
        if any(isinstance(fn, ast.FunctionDef) and "company" in ast.unparse(fn)
               and any(f"'{f}'" in ast.unparse(d) for d in fn.decorator_list if "constrains" in ast.unparse(d))
               for fn in c.body):
            continue
        # the inverse of a One2many of the linked model: the parent's form fills it (account_fiscal_categories 19
        # account_account.py rate_ids -> related_account_id, one rate row per company on a shared account)
        if name and _o2m_inverse(views, moddir, name, f):
            continue
        left.append((f, co))
    return left


def _never_picked(views, f, model):
    """no view of the module lets the user set field f: every <field name=f> is readonly / invisible, or there is
    none while the module has views of the model."""
    # a column of a list that is not editable shows the value, nobody picks it there (account_asset 20
    # account_asset_variant_views.xml parent_id in an edit="0" list whose rows run action=) - when the module has a form
    # of the model or the rows open a method: else Odoo opens a generated form where every field is editable
    form = bool(model) and any(re.search(rf'<field name="model">\s*{re.escape(model)}\s*<', r) and "<form" in r
                               for r in re.findall(r"<record\b[^>]*>.*?</record>", views, re.S))
    tags = [m.group(0) for m in re.finditer(rf"<field\s[^>]*\bname=['\"]{f}['\"][^>]*>", views)
            if not _readonly_list(views[:m.start()], form) and not re.search(r"\b(ref|eval)=", m.group(0))]
    return all(re.search(r"\b(readonly|invisible|column_invisible)=['\"](1|True|true)['\"]", t) for t in tags) and bool(
        tags or model and re.search(rf"name=['\"]model['\"]>\s*{re.escape(model)}\s*<", views))


def _module_xml(moddir):
    out = []
    for root, _d, files in os.walk(moddir):
        for x in files:
            if x.endswith(".xml"):
                try:
                    out.append(open(os.path.join(root, x), encoding="utf-8", errors="ignore").read())
                except OSError:
                    pass
    return "\n".join(out)


# ── broad-except: a catch-all that swallows the error, without the author's own justification ──
def _ignored_excepts(tree, lines):
    """lines of `except:` / `except Exception:` handlers whose body only passes / continues."""
    out = set()
    for tr in (n for n in ast.walk(tree) if isinstance(n, ast.Try)):
        for i, h in enumerate(tr.handlers):
            if h.type is not None and not (isinstance(h.type, ast.Name) and h.type.id in ("Exception", "BaseException")):
                continue
            if not all(isinstance(s, (ast.Pass, ast.Continue)) or isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)
                       for s in h.body):
                continue                          # it logs / raises / returns a fallback: the error is handled
            near = " ".join(lines[max(0, h.lineno - 2):h.lineno])
            if re.search(r"noqa:?\s*BLE001|pylint:\s*disable=[\w,-]*(W0718|W0703|W0702|broad-except|bare-except)", near):
                continue                          # the author's justified marker (web_studio controllers/report.py)
            if any(isinstance(p.body[0], ast.Raise) and p.body[0].exc is None for p in tr.handlers[:i]):
                continue                          # `except OperationalError: raise` first: the transaction errors pass
            if any(isinstance(n, ast.Raise) and n.exc is not None and ast.unparse(n.exc).split("(")[0]
                   == (ast.unparse(h.type) if h.type else "Exception") for b in tr.body for n in ast.walk(b)):
                continue                          # the try raises it itself to skip the item: the catch is the design
                                                  # (hr_contract_salary controllers/main.py `raise Exception` per item)
            if len(tr.body) == 1 and any(isinstance(c, ast.Call) and getattr(c.func, "id", "") in ("int", "float", "round")
                                         for c in ast.walk(tr.body[0])) and not any(
                    isinstance(c, ast.Call) and getattr(c.func, "id", "") not in ("int", "float", "round")
                    for c in ast.walk(tr.body[0])):
                continue                          # one int() / float() / round(): only a bad value can fail there
                                                  # (hr_contract_salary controllers/main.py round(float(value), 2))
            out.add(h.lineno)
    return out


# ── day-of-month: a test every month passes ──
def _same_month(body, m):
    """`a.day == b.day` where the code already compared a.month with b.month: the same date, no month is skipped
    (hr_payroll hr_payslip_run.py names a run 'd MMM y' after `date_end.month == date_start.month`)."""
    line = body[body.rfind("\n", 0, m.start()) + 1:body.find("\n", m.end()) if "\n" in body[m.end():] else len(body)]
    names = re.findall(r"([\w.]+)\.day\b", line)
    if len(names) < 2:
        return False
    a, b = (re.escape(x) for x in names[:2])
    return bool(re.search(rf"\b{a}\.month\s*[!=]=\s*{b}\.month\b|\b{b}\.month\s*[!=]=\s*{a}\.month\b", body[:m.start()]))
def _whole_month_test(body, m):
    """the day compared is the 1st (every month has one: account_intrastat `date_from.day == 1`) or the month's real
    last day (l10n_no_reports `date_to.day != date_utils.end_of(date_to, 'month').day`, pyloan monthrange)."""
    rest = body[m.end():m.end() + 200]
    if re.match(r"[\s\\]*1\b(?!\.)", rest) or re.search(r"\b1\s*==\s*$", body[max(0, m.start() - 10):m.start() + 2]):
        return True
    first, _nl, more = body[m.start():m.end() + 200].partition("\n")
    stmt = first + (more.split("\n")[0] if first.rstrip().endswith("\\") else "")
    return bool(re.search(r"monthrange|end_of\(|last_day|day\s*=\s*31", stmt))


# ── check-company: links whose every reader handles the company itself ──
def _company_safe_reads(moddir, f, model):
    """Every read of the link in the module's Python (a bare truthiness test aside) is filtered by
    _check_company_domain() within the next lines (pos_urban_piper product_template.py: the aggregator's pricelist is
    kept only if pricelist.filtered_domain(pricelist._check_company_domain(store.company_id))), or sits in report/ (a
    filter of a reporting query: sale_commission commission_plan.py team_id, read only by achievement_report.py, whose
    SQL joins / converts per company): a pick of another company's record is ignored, never used. A read is
    `<recv>.f` whose receiver is self or named after the model (aggregator.sudo().pricelist_id on
    urbanpiper.store.aggregator): the same field name on other models (store.preset_id.pricelist_id) is not it."""
    words = set(re.split(r"[._]", model)) - {"", "res", "ir"}
    reads = []
    for root, _d, files in os.walk(moddir):
        if "tests" in root.split(os.sep):
            continue
        for x in files:
            if x.endswith(".py"):
                try:
                    lines = open(os.path.join(root, x), encoding="utf-8", errors="ignore").read().split("\n")
                except OSError:
                    continue
                rel = os.path.relpath(root, moddir).split(os.sep)[0]
                for i, ln in enumerate(lines):
                    for m in re.finditer(rf"(\w+)(?:\.sudo\(\))?\.{f}\b(?!\s*=[^=])", ln):
                        if (m.group(1) == "self" or set(m.group(1).split("_")) & words) and not re.search(
                                rf"\b(not|if)\s+{re.escape(m.group(0))}\s*(:|$|\)|and\b|or\b)", ln):
                            reads.append((rel, lines, i))
    return bool(reads) and all(rel == "report" or any("_check_company_domain(" in x for x in lines[i:i + 5])
                               for rel, lines, i in reads)


# ── depends: inputs left out of @api.depends on purpose ──
def _left_out_on_purpose(src, body, loop, field):
    """Fields a compute reads that are no dependency by design: named in a comment of the method that speaks of
    depending (sale_subscription sale_order.py _compute_is_subscription: "The method don't depend on
    subscription_state to avoid recomputing ..."), or read only to fix up OTHER records (sign ir_actions_server.py
    _compute_sign_template_id: `roles = action.sign_role_ids.filtered(...)` then `roles.sudo().write(...)`)."""
    out = set()
    for c in re.findall(r"#([^\n]*)", src):
        if re.search(r"(?i)\bdepend", c):
            out |= set(re.findall(r"\b\w+\b", c))
    for m in re.finditer(rf"^\s*(\w+)\s*=\s*(?:{loop})\.(\w+)\b[^\n]*$", body, re.M):
        var, f = m.groups()
        rest = body[m.end():]
        if f != field and re.search(rf"\b{var}(?:\.sudo\(\))?\.(write|unlink)\(", rest) \
                and not re.search(rf"\.{field}\s*=[^=][^\n]*\b{var}\b", rest):
            out.add(f)
    return out


def _recomputed_by_hand(moddir, field):
    """The module triggers the stored field's recompute itself (l10n_ch_hr_payroll hr_employee.py:
    env.add_to_compute(..._fields['employee_meta_data'], ...) / _recompute_recordset(['employee_meta_data']), a
    monthly snapshot frozen once the payroll month is closed): it decides when the value moves."""
    if not moddir:
        return False
    pat = re.compile(rf"""add_to_compute\([^\n]*_fields\[['"]{field}['"]\]|_recompute_recordset\([^\n]*['"]{field}['"]""")
    for root, _d, files in os.walk(moddir):
        for x in files:
            if x.endswith(".py") and "tests" not in root.split(os.sep):
                try:
                    if pat.search(open(os.path.join(root, x), encoding="utf-8", errors="ignore").read()):
                        return True
                except OSError:
                    pass
    return False


# ── check-company: a link filled by its parent's One2many ──
def _o2m_inverse(views, moddir, model, f):
    """A One2many('<model>', '<f>') in the module's Python, and no view of the module shows f editable on its own: the
    parent's lines set it."""
    pat = re.compile(rf"""One2many\(\s*(?:comodel_name\s*=\s*)?['"]{re.escape(model)}['"]\s*,\s*(?:inverse_name\s*=\s*)?['"]{f}['"]""")
    from .verify_module import _module_py_text
    if not any(pat.search(t) for _p, t in _module_py_text(moddir, {})):
        return False
    tags = re.findall(rf"<field\s[^>]*\bname=['\"]{f}['\"][^>]*>", views)
    return all(re.search(r"\b(readonly|invisible|column_invisible)=['\"](1|True|true)['\"]", t) for t in tags)


def _readonly_list(before, form=True):
    """The text up to a <field> sits inside a <list> / <tree> with no editable= (or edit="0") as its innermost view,
    whose rows open the module's form (`form`) or a method (action=)."""
    lst = max(before.rfind("<list"), before.rfind("<tree"))
    if lst < 0 or max(before.rfind("<form"), before.rfind("</list>"), before.rfind("</tree>"), before.rfind("<kanban")) > lst:
        return False
    tag = before[lst:before.find(">", lst) + 1]
    return ("editable=" not in tag or bool(re.search(r"""\bedit=['"](0|false|False)['"]""", tag))) \
        and (form or bool(re.search(r"""\saction=['"]""", tag)))


def _model_views(moddir, models):
    """The module's ir.ui.view records on any of `models`, joined."""
    return "\n".join(m.group(0) for m in re.finditer(r'<record\b[^>]*model="ir\.ui\.view"[^>]*>.*?</record>',
                                                      _module_xml(moddir), re.S)
                     if re.search(r'<field name="model">\s*([\w.]+)\s*<', m.group(0))
                     and re.search(r'<field name="model">\s*([\w.]+)\s*<', m.group(0)).group(1) in models)
