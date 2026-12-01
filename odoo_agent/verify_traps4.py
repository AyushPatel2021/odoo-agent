"""Self-check: python3 -m odoo_agent.verify_traps4

More traps, same pattern as verify_traps.py:

  params-getlist  request.params (or a route's **kwargs, or a helper's argument that holds one of them) .getlist():
                  request.params is a plain dict in Odoo 17 to 20 (odoo/http.py dict(get_http_params(), **args)),
                  AttributeError on every request (for example a webhook's signature check)
  setting-recompute  a stored compute whose @api.depends names a company setting the module adds
                  ('company_id.loan_days'), on a model with a state / stage: changing the setting rewrites the value
                  on every existing record, closed ones included
"""
import ast
import functools
import os


def _is_params(node):
    return isinstance(node, ast.Attribute) and node.attr == "params" and isinstance(node.value, ast.Name) \
        and node.value.id == "request"


def _route_kwarg(fn):
    """The **kwargs name of an @http.route method (built from request.params: a dict too)."""
    routed = any("route" in ast.unparse(d) for d in fn.decorator_list)
    return fn.args.kwarg.arg if routed and fn.args.kwarg else None


def _getlists(fn, names):
    """Lines of `<name>.getlist(` in fn for a name that holds a plain dict (request.params counts always)."""
    return [n.lineno for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "getlist" and (_is_params(n.func.value)
                                              or isinstance(n.func.value, ast.Name) and n.func.value.id in names)]


def _scan(texts):
    """(direct getlist lines per path, calls that pass a dict: [(path, line, callee, position or keyword)],
    defs per name: [(path, fn)])."""
    direct, passes, defs = {}, [], {}
    for p, t in texts:
        try:
            tree = ast.parse(t)
        except SyntaxError:
            continue
        for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            defs.setdefault(fn.name, []).append((p, fn))
            kw = _route_kwarg(fn)
            names = {kw} if kw else set()
            direct.setdefault(p, set()).update(_getlists(fn, names))
            for c in (n for n in ast.walk(fn) if isinstance(n, ast.Call)):
                callee = c.func.attr if isinstance(c.func, ast.Attribute) else getattr(c.func, "id", None)
                holds = lambda a: _is_params(a) or isinstance(a, ast.Name) and a.id in names   # noqa: E731
                passes += [(p, c.lineno, callee, i) for i, a in enumerate(c.args) if holds(a)]
                passes += [(p, c.lineno, callee, k.arg) for k in c.keywords if k.arg and holds(k.value)]
    return direct, passes, defs


def _param(fn, pos):
    names = [a.arg for a in fn.args.posonlyargs + fn.args.args]
    if names[:1] in (["self"], ["cls"]):
        names = names[1:]
    if isinstance(pos, str):
        return pos if pos in names + [a.arg for a in fn.args.kwonlyargs] else None
    return names[pos] if pos < len(names) else None


# ── setting-recompute: Settings > loan days 14 to 21 moves the due date of every lent AND returned loan ──
# core reads the setting INSIDE the compute and never names it in the depends: sale.order validity_date
# (sale/models/sale_order.py @api.depends("company_id"), then company_id.quotation_validity_days), 0 hits in 20 addons/
def _fdefs(cls):
    """{name: (fields.<type>, {keyword: node}, first positional arg)} of a class body."""
    out = {}
    for n in cls.body:
        c = n.value if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) else None
        if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and isinstance(c.func.value, ast.Name) \
                and c.func.value.id == "fields":
            out[n.targets[0].id] = (c.func.attr, {k.arg: k.value for k in c.keywords if k.arg},
                                    c.args[0].value if c.args and isinstance(c.args[0], ast.Constant) else None)
    return out


def _model_of(cls):
    """_name, else the (first) _inherit."""
    got = {}
    for n in cls.body:
        if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and n.targets[0].id in ("_name", "_inherit"):
            v = n.value.elts[0] if isinstance(n.value, ast.List) and n.value.elts else n.value
            got[n.targets[0].id] = v.value if isinstance(v, ast.Constant) else ""
    return got.get("_name") or got.get("_inherit", "")


def _kwv(kw, k):
    return kw[k].value if isinstance(kw.get(k), ast.Constant) else None


@functools.lru_cache(maxsize=256)
def _classes(text):
    try:
        return [c for c in ast.walk(ast.parse(text)) if isinstance(c, ast.ClassDef)]
    except SyntaxError:
        return []


def _setting_recompute(texts, path, added):
    classes = [(p, c) for p, t in texts for c in _classes(t)]
    # a setting = a plain stored field the module adds to res.company (Settings shows it through a related field)
    settings = {f for _p, c in classes if _model_of(c) == "res.company" for f, (_t, kw, _a) in _fdefs(c).items()
                if not ({"compute", "related"} & set(kw))}
    out = []
    for p, cls in classes:
        if p != path or not settings:
            continue
        fd = _fdefs(cls)
        closing = [f for f, (t, _kw, _a) in fd.items() if f == "state" and t == "Selection" or f == "stage_id"]
        if not closing:
            continue
        company = {f for f, (t, kw, a) in fd.items() if t == "Many2one" and (kw.get("comodel_name") and
                   _kwv(kw, "comodel_name") or a) == "res.company"} | {"company_id"}
        methods = {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}
        for f, (_t, kw, _a) in fd.items():
            m = methods.get(_kwv(kw, "compute") or "")
            if not m or not _kwv(kw, "store"):
                continue
            for d in m.decorator_list:
                if not (isinstance(d, ast.Call) and ast.unparse(d.func) == "api.depends"):
                    continue
                for a in d.args:
                    parts = a.value.split(".") if isinstance(a, ast.Constant) and isinstance(a.value, str) else []
                    if len(parts) > 1 and parts[-1] in settings and parts[-2] in company and a.lineno in added:
                        out.append((a.lineno, "WARN", "setting-recompute", (
                            f"{f} is a stored compute that depends on the company setting {a.value}: changing that "
                            f"setting recomputes and rewrites {f} on EVERY existing record, closed ones ({closing[0]}) "
                            "included" + (", and drops values users typed in (readonly=False)"
                                          if _kwv(kw, "readonly") is False else "") +
                            f". Set it once: drop '{a.value}' from @api.depends and read the setting inside the "
                            "compute (it then runs at creation and when the record's own fields change, like "
                            "sale.order validity_date: @api.depends('company_id')), or fill it in create() / an "
                            "onchange")))
    return out


def check_traps4(ix, path, lines, added, moddir=None, vfs=None):
    if not path.endswith(".py") or "/tests/" in path:
        return []
    text = "\n".join(lines)
    from .verify_module import _module_py_text
    texts = [(p, t) for p, t in (_module_py_text(moddir, vfs or {}) if moddir else []) if p != path] + [(path, text)]
    out = _setting_recompute(texts, path, added) if "depends" in text else []
    if "getlist" not in text and "request.params" not in text and "route" not in text:
        return out
    direct, passes, defs = _scan(texts)
    hits = {ln: "request.params" for ln in direct.get(path, ())}
    for p, ln, callee, pos in passes:
        for dp, fn in defs.get(callee, []):
            name = _param(fn, pos)
            for gl in (_getlists(fn, {name}) if name else []):
                if dp == path:
                    hits.setdefault(gl, f"{name} (request.params, passed in {os.path.basename(p)}:{ln})")
                if p == path:
                    hits.setdefault(ln, f"request.params, which {callee} reads with {name}.getlist "
                                        f"({os.path.basename(dp)}:{gl})")
    return out + [(ln, "ERROR", "params-getlist", f"{what} is a plain dict in Odoo 17 to 20 (odoo/http.py: "
                  "dict(get_http_params(), **args)), it has no getlist: AttributeError on every request. Read repeated "
                  "form values with request.httprequest.form.getlist(name) (a werkzeug MultiDict)")
                 for ln, what in sorted(hits.items()) if ln in added]


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "voice")
        os.makedirs(os.path.join(mod, "tools"))
        os.makedirs(os.path.join(mod, "controllers"))
        api = ["def signature_valid(token, url, params, signature):",
               "    return url + ''.join(k + v for k in sorted(params) for v in params.getlist(k))",
               "def signature_ok(token, url, form, signature):",
               "    return url + ''.join(k + v for k in sorted(form) for v in form.getlist(k))"]
        ctl = ["class Main(http.Controller):", "    def _check(self, call):",
               "        return voice_api.signature_valid(t, request.httprequest.url, request.params, s)",
               "    def _check2(self, call):",
               "        return voice_api.signature_ok(t, request.httprequest.url, request.httprequest.form, s)",
               "    @http.route('/v/hook', type='http', auth='public')", "    def hook(self, **kw):",
               "        ids = kw.getlist('ids') + request.params.getlist('x')",
               "        return request.httprequest.form.getlist('ids')"]
        open(os.path.join(mod, "tools/voice_api.py"), "w").write("\n".join(api))
        cp = os.path.join(mod, "controllers/main.py")
        got = [(f[0], f[2]) for f in check_traps4(None, cp, ctl, set(range(1, 10)), mod, {})]
        assert got == [(3, "params-getlist"), (8, "params-getlist")], got
        open(cp, "w").write("\n".join(ctl))
        ap = os.path.join(mod, "tools/voice_api.py")
        got = [(f[0], f[2]) for f in check_traps4(None, ap, api, set(range(1, 5)), mod, {})]
        assert got == [(2, "params-getlist")], got
        ctl[2] = ctl[4]
        got = [(f[0], f[2]) for f in check_traps4(None, ap, api, set(range(1, 5)), mod, {cp: ctl})]
        assert got == [], got
        # setting-recompute: the loan's due date follows Settings > default loan days, returned loans included
        lend = os.path.join(d, "lend")
        os.makedirs(os.path.join(lend, "models"))
        open(os.path.join(lend, "models", "res_company.py"), "w").write(
            "class C(models.Model):\n    _inherit = 'res.company'\n    loan_days = fields.Integer(default=14)\n"
            "    loan_label = fields.Char(compute='_compute_label')\n")
        loan = ["class Loan(models.Model):", "    _name = 'x.loan'", "    state = fields.Selection([('lent', 'Lent')])",
                "    other_company_id = fields.Many2one('res.company')",
                "    due = fields.Date(compute='_compute_due', store=True, readonly=False)",
                "    ref = fields.Char(compute='_compute_ref', store=True)",
                "    shown = fields.Date(compute='_compute_shown')",
                "    @api.depends('lend_date', 'company_id.loan_days')", "    def _compute_due(self):", "        pass",
                "    @api.depends('company_id.currency_id', 'company_id.name', 'company_id.loan_label')",
                "    def _compute_ref(self):", "        pass",
                "    @api.depends('other_company_id.loan_days')", "    def _compute_shown(self):", "        pass",
                "    @http.route('/my/loans')", "    def page(self):", "        pass"]
        lp = os.path.join(lend, "models", "loan.py")
        found = check_traps4(None, lp, loan, set(range(1, 20)), lend, {})
        assert [(f[0], f[2]) for f in found] == [(8, "setting-recompute")], found
        assert "readonly=False" in found[0][3] and "company_id.loan_days" in found[0][3], found[0][3]
        fixed = loan[:7] + ["    @api.depends('lend_date')"] + loan[8:]          # reads the setting inside
        assert check_traps4(None, lp, fixed, set(range(1, 20)), lend, {}) == []
        nostate = [ln for ln in loan if "state" not in ln]
        assert check_traps4(None, lp, nostate, set(range(1, 19)), lend, {}) == []
    print("ok")
