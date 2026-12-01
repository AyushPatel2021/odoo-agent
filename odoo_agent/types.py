"""Tiny type inference for Odoo record chains, from the index: which model does
`self.sudo().partner_id.carrier_ids[0]` land on? Only provable steps; anything else -> None (unknown)."""
import re

# recordset methods that return records of the SAME model
SAME_MODEL = {"sudo", "with_context", "with_user", "with_company", "with_env", "with_prefetch", "filtered",
              "filtered_domain", "sorted", "exists", "ensure_one", "browse", "search", "search_fetch",
              "copy", "create", "new"}
SEG = r"\.(\w+)(\((?:[^()]|\([^()]*\))*\))?(?:\[[^\]]*\])?"      # .name   .name(...)   .name[0]
SEG_NC = r"\.\w+(?:\((?:[^()]|\([^()]*\))*\))?(?:\[[^\]]*\])?"  # same, no capture groups (for embedding)
SUPER = r"\bsuper\((?:[^()]|\([^()]*\))*\)"                      # super() / super(Cls, self.with_context(..))
RE_COMODEL = re.compile(r"=\s*fields\.(?:Many2one|One2many|Many2many)\(\s*(?:comodel_name\s*=\s*)?['\"]([\w.]+)['\"]"
                        r"|comodel_name\s*=\s*['\"]([\w.]+)['\"]")


class Types:
    def __init__(self, ix):
        self.ix, self.cache = ix, {}

    def comodel(self, model, field):
        """Comodel of a relational field on `model` (any class of its chain), else None."""
        key = (model, field)
        if key not in self.cache:
            from .cmd_where import chain_models
            models = chain_models(self.ix, model)
            marks = ",".join("?" * len(models))
            found, related = None, None
            self.cache[key] = None                    # a related chain that loops back stops here
            for (code,) in self.ix.q(f"""select m.code from members m join classes c on c.id=m.class_id join active a using(root, module)
                                         where m.name=? and c.model in ({marks})""", [field] + models):
                mm = RE_COMODEL.search(code or "")
                if mm:
                    found = mm.group(1) or mm.group(2)
                    break
                rel = re.search(r"""fields\.(?:Many2one|One2many|Many2many)\((?:[^()]|\([^()]*\))*?\brelated\s*=\s*['"]([\w.]+)['"]""", code or "")
                related = related or (rel and rel.group(1))
            if not found and related:
                # fields.Many2one(related='lead_id.partner_id') names no model: follow the chain
                cur = model
                for part in related.split("."):
                    cur = cur and self.comodel(cur, part)
                found = cur
            self.cache[key] = found
        return self.cache[key]

    def walk(self, model, chain):
        """Follow `.seg.seg(...)` from `model`; None as soon as a step is not provable."""
        for name, call in re.findall(SEG, chain):
            if call:
                if name in SAME_MODEL:
                    continue
                if name == "mapped":
                    mm = re.match(r"\(\s*['\"]([\w.]+)['\"]", call)
                    if not mm:
                        return None
                    for part in mm.group(1).split("."):
                        model = self.comodel(model, part)
                        if not model:
                            return None
                    continue
                return None
            model = self.comodel(model, name)
            if not model:
                return None
        return model

    def roots(self, body, model):
        """{name: model}: `self`, plus variables of a method body whose model is provable:
        `for line in self.order_line:`, `p = self.partner_id`, `o = self.original_id or self`,
        `co = original.copy(default={...` (call continuing on later lines), `t = self.env['x'].browse(i)`."""
        roots, plain = {"self": model}, plain_vars(body)
        for _ in range(3):           # later passes: aliases built on aliases
            for mm in re.finditer(r"(?:\bfor\s+(\w+)\s+in\s+(.+?):\s*(?:#.*)?$|^[ \t]*(\w+)\s*=\s*(?!=)(.+)$)", body, re.M):
                var, expr = (mm.group(1), mm.group(2)) if mm.group(1) else (mm.group(3), full_expr(body, *mm.span(4)))
                if var and var not in roots and var not in plain:
                    target = self.expr_model(expr, roots)
                    if target:
                        roots[var] = target
        roots.update(self.lambda_roots(body, roots, plain))
        # a name bound again to something else (`composer = env['sms.composer']` then `composer =
        # env['whatsapp.composer']`, `for partner in partners_dict` over strings, a lambda parameter of the same name):
        # which binding a read sees is not provable here, so the name is unknown (a constant False / None is no rebind)
        for var in [v for v in roots if v != "self"]:
            exprs = [m.group(1) for m in re.finditer(rf"\bfor\s+(?:\w+\s*,\s*)*{var}\b(?:\s*,\s*\w+)*\s+in\s+([^\n]+?)(?::\s*$|\s+if\b|\]|\)|\}})",
                                                     body, re.M)]
            exprs += [full_expr(body, *m.span(1)) for m in re.finditer(rf"^[ \t]*{var}\s*=(?!=)\s*(.+)$", body, re.M)]
            if re.search(rf"\blambda\b[^:]*\b{var}\b[^:]*:", body) and \
                    self.lambda_roots(body, {k: m for k, m in roots.items() if k != var}, plain).get(var) != roots[var]:
                roots.pop(var)
                continue
            for e in exprs:
                if re.fullmatch(r"\s*(False|None|\[\]|\{\}|\(\)|''|\"\")\s*", e):
                    continue
                if self.expr_model(e, {k: m for k, m in roots.items() if k != var} | {var: roots[var]}) != roots[var]:
                    roots.pop(var)
                    break
        return roots

    def lambda_roots(self, body, roots, plain=()):
        """{name: model} for lambda parameters: in `recs.filtered(lambda m: m.production_id)` (also mapped / sorted(key=
        lambda ...) / grouped) m is a record of recs' model, so a field read on m can be checked. Only when every lambda
        of that name in the body sits on a receiver of ONE known model and the name is bound nowhere else (`for m in`,
        `m = ...`): a `lambda l: l[0]` over a list beside it keeps l unknown."""
        lam, clash = {}, set()
        for _ in range(2):           # second pass: `lambda l: l.move_ids.filtered(lambda m: ...)`
            known = {**roots, **{v: m for v, m in lam.items() if v not in clash}}
            lam, clash, seen = {}, set(), {}
            for mm in re.finditer(r"\.(?:filtered|sorted|mapped|grouped)\(\s*(?:key\s*=\s*)?lambda\s+(\w+)\s*:", body):
                target, var = self.expr_model(body[_receiver_start(body, mm.start()):mm.start()], known), mm.group(1)
                if var in roots or var in plain:
                    continue
                if not target or lam.get(var, target) != target:
                    clash.add(var)
                lam[var], seen[var] = target, seen.get(var, 0) + 1
            for var in lam:
                if len(re.findall(rf"\blambda\b[^:]*\b{var}\b[^:]*:", body)) > seen[var] \
                        or re.search(rf"\bfor\s+(?:\w+\s*,\s*)*{var}\b|^[ \t]*{var}\s*=(?!=)|\bdef\s+\w+\([^)]*\b{var}\b", body, re.M):
                    clash.add(var)
        return {v: m for v, m in lam.items() if v not in clash and m}

    def expr_model(self, expr, roots):
        """Model of a record expression, or None. `a or b` / `a and b`: the first side that resolves."""
        names = "|".join(sorted(map(re.escape, roots), key=len, reverse=True))
        # a false 'stock.move has no method activity_schedule' would make the agent drop a working fix:
        # split on and / or only OUTSIDE brackets; ` and ` inside a lambda cut the chain short
        # `a and b` is b when a is set (`packaging and packaging.product_id` is a product): only the last and-operand
        for part in _split_top(_split_top(expr.strip(), "and")[-1], "or"):
            mm = re.match(rf"\s*(?:(?:\w+\.)?env\[\s*['\"]([\w.]+)['\"]\s*\]|\b({names})\b)", part)
            if not mm:
                continue
            model, pos = (mm.group(1) or roots.get(mm.group(2))), mm.end()
            while model:
                step = RE_STEP.match(part, pos)
                if not step:
                    break
                name, pos = step.group(1), step.end()
                if part[pos:pos + 1] == "(":
                    if name not in SAME_MODEL:
                        model = None
                        break
                    close = _close(part, pos)
                    if close is None or part[close:close + 1] != ")":
                        model = None         # an unbalanced call (continues on the next line): unknown, not a guess
                        break
                    pos = close + 1
                else:
                    model = self.comodel(model, name)
                while model and part[pos:pos + 1] == "[":
                    close = _close(part, pos)
                    key = part[pos + 1:close].strip()
                    # rec[0] / rec[:1] keep the model; rec['user_id'] reads that field; rec[name] (an int or a field
                    # name: l10n_eu_oss_reports res_company.py 20) or a blank (a masked string): unknown
                    if not re.fullmatch(r"-?\d+|-?\d*\s*:\s*-?\d*", key):
                        model = self.comodel(model, key.strip("'\"")) if re.fullmatch(r"(['\"])\w+\1", key) else None
                    pos = close + 1
            rest = part[pos:].strip()
            if model and (not rest or rest[0] in "),:#"):
                return model
        return None

    def targets(self, code, member, roots):
        """For each `<root><chain>.member` in `code`: the model it lands on (None = unknown).
        Roots are the names in `roots` and `env['x']`."""
        out, m = [], re.escape(member)
        names = "|".join(sorted(map(re.escape, roots), key=len, reverse=True))
        pat = rf"(?:\b({names})|env\[\s*['\"]([\w.]+)['\"]\s*\])((?:{SEG})*?)\.{m}\b"
        for mm in re.finditer(pat, code):
            root_model = roots.get(mm.group(1)) if mm.group(1) else mm.group(2)
            out.append(self.walk(root_model, mm.group(3)) if root_model else None)
        return out


RE_STEP = re.compile(r"\s*\.\s*(\w+)\s*")
# a variable also assigned a plain value (`ids = set(...)`, later `ids = env[...].browse(ids)`) is not a record at
# every line: product_template_attribute_line.py 20 calls remaining_pav.remove() on the set
PLAIN = re.compile(r"^[ \t]*(\w+)\s*=\s*(?:(?:set|list|dict|tuple|sorted|len|str|int|float|defaultdict)\(|[\[{'\"\d-])", re.M)


def plain_vars(body):
    return set(PLAIN.findall(body))


def full_expr(body, start, end):
    """body[start:end] (one line) plus the lines it runs on while a bracket stays open: `p = self.member_ids.filtered(`
    then `lambda m: ...` then `).partner_id` is a res.partner (knowledge_article.py 17), not a member."""
    i = start
    while i < end:
        if body[i] in "'\"":
            q = body.find(body[i], i + 1)
            i = end if q == -1 else q + 1
        elif body[i] in "([{":
            close = _close(body, i)
            if close >= end:
                end = len(body) if body.find("\n", close) == -1 else body.find("\n", close)
            i = close + 1
        else:
            i += 1
    return body[start:end]



def _split_top(expr, ops="or|and"):
    """expr split on ' and ' / ' or ' (ops) at bracket depth 0 (strings skipped)."""
    parts, depth, start, i, q = [], 0, 0, 0, None
    while i < len(expr):
        c = expr[i]
        if q:
            q = None if c == q and expr[i - 1] != "\\" else q
        elif c in "'\"":
            q = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth == 0:
            m = re.match(rf"\s+(?:{ops})\s+", expr[i:])
            if m and i > start:
                parts.append(expr[start:i])
                start = i = i + m.end()
                continue
        i += 1
    return parts + [expr[start:]]


def _receiver_start(code, end):
    """Start of the record expression ending at code[end]: back over names, dots and whole bracket groups, so
    `self.env['x'].search([..]).filtered(` gives the full receiver, not the text after its last `)`."""
    i, depth = end, 0
    while i > 0:
        c = code[i - 1]
        if c in ")]}":
            depth += 1
        elif c in "([{":
            if not depth:
                break
            depth -= 1
        elif not depth and not (c.isalnum() or c in "_."):
            j = i
            while j < end and code[j].isspace():
                j += 1
            if not (c.isspace() and code[j:j + 1] == "."):   # `root   .search(`: a padded placeholder, a wrapped chain
                break
        i -= 1
    return i


def _close(code, i):
    from .scan_js import match_close           # balanced brackets that skip strings
    return match_close(code, i)


def chain_calls(types, code, roots):
    """Every method call reached by walking record chains in one line of code:
    [(model or 'super', method)]. `self.with_context(c)._action_confirm()` gives with_context AND
    _action_confirm on the same model; a field hop moves to its comodel; an unknown return type stops."""
    out = []
    names = "|".join(sorted(map(re.escape, roots), key=len, reverse=True))
    for mm in re.finditer(rf"\b({names})\b(?!\s*=[^=])|env\[\s*['\"]([\w.]+)['\"]\s*\]|\bsuper\s*\(", code):
        if mm.group(0).startswith("super"):
            end = _close(code, mm.end() - 1)
            step = RE_STEP.match(code, end + 1)
            if step and code[step.end():step.end() + 1] == "(":
                out.append(("super", step.group(1)))
            continue
        model, pos = (roots.get(mm.group(1)) if mm.group(1) else mm.group(2)), mm.end()
        if mm.group(1) and code[max(0, mm.start() - 1):mm.start()] == ".":
            continue                                  # `x.self`: not a root
        while model:
            step = RE_STEP.match(code, pos)
            if not step:
                break
            name, pos = step.group(1), step.end()
            if code[pos:pos + 1] == "(":
                close = _close(code, pos)
                out.append((model, name))
                lam = re.match(r"\(\s*lambda\s+(\w+)\s*:", code[pos:close])
                if lam and name in ("filtered", "sorted", "mapped", "grouped", "sorted"):
                    # filtered(lambda so: so._should_be_locked()): the lambda's parameter is a record of `model`
                    out += chain_calls(types, code[pos + lam.end():close], {**roots, lam.group(1): model})
                if name in SAME_MODEL:
                    pos = close + 1
                elif name == "mapped":
                    arg = re.match(r"\(\s*['\"]([\w.]+)['\"]", code[pos:])
                    for part in (arg.group(1).split(".") if arg else []):
                        model = model and types.comodel(model, part)
                    if not arg:
                        model = None
                    pos = close + 1
                else:
                    break                             # return type unknown: stop walking
            else:
                model = types.comodel(model, name)    # field hop
            while code[pos:pos + 1] == "[":           # indexing keeps the model: rec.lines[0]
                pos = _close(code, pos) + 1
    return out
