# Loaded with exec() inside odoo-bin shell by try's scripts (try_smoke, try_steps, try_portal): `env` is theirs.
# A required link a record maker fills must match the field's own domain (a tool that must be a storable product);
# a record the maker cannot make leaves every check that needs one "not run".


def field_domain(f):
    """The field's own domain as a search domain: names of the record being made (company_id) read as False; a
    domain that cannot be read gives []."""
    import ast
    d = getattr(f, "domain", None)
    if callable(d):
        try:
            d = d(env[f.model_name])  # noqa: F821
        except Exception:
            return []
    if isinstance(d, str):
        class Blank(ast.NodeTransformer):
            def visit_Name(self, n):
                return n if n.id in ("True", "False", "None") else ast.copy_location(ast.Constant(False), n)
        try:
            d = eval(compile(ast.fix_missing_locations(Blank().visit(ast.parse(d, mode="eval"))), "<domain>", "eval"),
                     {"__builtins__": {}})
        except Exception:
            return []
    return list(d) if isinstance(d, (list, tuple)) else []


def must(dom, model):
    """{field: value} a new record needs to match the domain: its plain = / in terms joined by AND (an OR is left)."""
    def parse(i):
        t = dom[i]
        if t in ("&", "|"):
            a, i = parse(i + 1)
            b, i = parse(i)
            return (t, a, b), i
        if t == "!":
            a, i = parse(i + 1)
            return ("!", a), i
        return t, i + 1
    out, nodes, i = {}, [], 0
    try:
        while i < len(dom):
            n, i = parse(i)
            nodes.append(n)
    except (IndexError, TypeError):
        return {}

    def walk(n):
        if isinstance(n, tuple) and n and n[0] == "&":
            walk(n[1])
            walk(n[2])
        elif isinstance(n, (list, tuple)) and len(n) == 3 and isinstance(n[0], str) and n[1] in ("=", "in"):
            v = n[2][0] if n[1] == "in" and isinstance(n[2], (list, tuple)) and n[2] else n[2]
            if "." not in n[0] and n[0] in env[model]._fields:  # noqa: F821
                out[n[0]] = v
    for n in nodes:
        walk(n)
    return out


def last_id(M):
    return M.search([], order="id desc", limit=1).id or 0


def matching(M, dom, since=0):
    """A record of M that matches dom: an existing one, else the one a linked create just made (after id `since`:
    a template makes its variant) given the domain's values; empty when there is none."""
    rec = M.search(dom or [], limit=1)
    if rec or not dom:
        return rec
    need = must(dom, M._name)
    new = M.search([("id", ">", since)], limit=1)
    if new and need:
        try:
            with env.cr.savepoint():  # noqa: F821
                new.write(need)
        except Exception:
            return M.browse()
        return M.search(dom, limit=1)
    return M.browse()


def rule_fill(M, vals, link, plain):
    """Values for the empty fields M's @api.constrains methods check, for a second create after the module refused
    the first with its own rule (an IT asset needs an IT category). A link takes the module's own record of the
    comodel when it ships one (data that passes its rules), else link(comodel, field domain); others plain(field)."""
    extra = {}
    for meth in M._constraint_methods:
        names = meth._constrains(M) if callable(meth._constrains) else meth._constrains
        for n in names:
            f = M._fields.get(n.split(".")[0])
            if f is None or vals.get(f.name) or not f.store or f.compute:
                continue
            if f.type == "many2one":
                own = ours(f.comodel_name)  # noqa: F821  (the loading script's)
                extra[f.name] = own[:1].id if own else link(f.comodel_name, field_domain(f)).id
            elif f.type not in ("one2many", "many2many", "boolean"):
                v = plain(f)
                # a rule checking a text often wants it unique (a serial number): never the same text twice
                extra[f.name] = f"{v} {__import__('uuid').uuid4().hex[:8]}" if isinstance(v, str) and f.type == "char" else v
    return {k: v for k, v in extra.items() if v}
