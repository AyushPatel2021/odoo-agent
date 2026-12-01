"""view-heir-model: a button or field added to a view that views of OTHER models are built on.

The variant form (product.product, product_normal_form_view) is a primary view on the template form
(product_template_form_view): every button a module adds to the template form shows on the variant form too, and Odoo
runs it on product.product. A method defined only on product.template then crashes there ("The method
'product.product.action_view_df_forecasts' does not exist"). Fields come through _inherits (product.product has every
template field); methods do not. The checks of each button's method on its own view's model passed, and try / screens
open only the module's own screens, so nothing saw it before a user clicked.
"""
import ast
import json
import os
import re
import xml.parsers.expat

from .cmd_where import member_hits, own_classes


def _delegates(ix, row):
    """The _inherits targets of one class row (file, line, end): the index keeps them among the parents."""
    try:
        src = "\n".join(open(row[4], encoding="utf-8", errors="ignore").read().split("\n")[row[5] - 1:row[6]])
    except (OSError, TypeError):
        return set()
    m = re.search(r"_inherits\s*=\s*\{([^}]*)\}", src)
    return set(re.findall(r"['\"]([\w.]+)['\"]\s*:", m.group(1))) if m else set()


def method_models(ix, model):
    """model and the models its methods come from: _inherit parents and mixins, NOT _inherits delegates."""
    cache = ix.__dict__.setdefault("_method_models", {})
    if model not in cache:
        out, todo = [], ["base", model]
        while todo:
            m = todo.pop()
            if m in out:
                continue
            out.append(m)
            for row in own_classes(ix, m):
                todo += [p for p in json.loads(row[3]) if p not in _delegates(ix, row)]
        cache[model] = out
    return cache[model]


def _module_members(moddir, vfs):
    """{model: {member names}} of the module's own Python (new code the index may not have yet)."""
    from .verify_module import _class_models, _module_py_text
    out = {}
    for _p, text in _module_py_text(moddir, vfs):
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for cls, model in _class_models(tree):
            if model:
                names = {n.name for n in cls.body if isinstance(n, ast.FunctionDef)}
                names |= {t.id for n in cls.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
                out.setdefault(model, set()).update(names)
    return out


def _records(lines):
    """[(view xml id, model, inherit ref, [(tag, name, type, line, nested in a field)])] of the file's ir.ui.view records."""
    out, stack, cur = [], [], {}
    p = xml.parsers.expat.ParserCreate()

    def start(tag, attrs):
        if tag == "record" and attrs.get("model") == "ir.ui.view":
            cur.clear()
            cur.update(id=attrs.get("id"), model=None, inherit=None, els=[], field=None, depth=len(stack), sub=0, mode=None,
                       xsub=[])
        elif cur and tag == "field" and len(stack) == cur["depth"] + 1:
            cur["field"] = attrs.get("name")
            if attrs.get("name") == "inherit_id":
                cur["inherit"] = attrs.get("ref")
            cur["text"] = []
        elif cur and cur.get("field") == "arch":
            if tag in ("button", "field"):
                cur["els"].append((tag, attrs.get("name"), attrs.get("type"), p.CurrentLineNumber,
                                   cur["sub"] > 0 or any(cur["xsub"])))
            cur["sub"] += tag == "field"
            # an xpath into a field's own subview (//field[@name='fixed_pricelist_rule_ids']/list/...: sale_subscription
            # plan_id): what it adds belongs to the line model, like a nested <field>
            cur["xsub"].append(tag == "xpath" and bool(re.search(r"field\[@name=['\"]\w+['\"]\]/\w", attrs.get("expr") or "")))
        stack.append(tag)

    def chars(t):
        if cur and cur.get("field") in ("model", "mode"):
            cur["text"].append(t)

    def end(tag):
        stack.pop()
        if not cur:
            return
        if tag == "field" and len(stack) == cur["depth"] + 1:
            if cur["field"] in ("model", "mode"):
                cur[cur["field"]] = "".join(cur["text"]).strip()
            cur["field"] = None
        elif tag == "field" and cur.get("field") == "arch":
            cur["sub"] -= 1
            cur["xsub"].pop()
        elif cur.get("field") == "arch" and cur.get("xsub") and len(stack) > cur["depth"] + 1:
            cur["xsub"].pop()
        elif tag == "record" and len(stack) == cur["depth"]:
            # a mode=primary view is a view of its own: its additions never reach its parent's other heirs
            # (project view_task_search_form_project_base on the fsm base, industry_fsm's search base)
            out.append((cur["id"], cur["model"], cur["inherit"] if cur.get("mode") != "primary" else None, cur["els"]))
            cur.clear()

    p.StartElementHandler, p.EndElementHandler, p.CharacterDataHandler = start, end, chars
    try:
        p.Parse("\n".join(lines), True)
    except xml.parsers.expat.ExpatError:
        pass
    return out


def _primary(ix, xid):
    """The view record says <field name="mode">primary</field> (the index keeps no mode)."""
    for f, a, b in ix.q("select file, line, end from records where xid = ?", (xid,)):
        try:
            seg = "\n".join(open(f, encoding="utf-8", errors="ignore").read().split("\n")[a - 1:b])
        except (OSError, TypeError):
            continue
        if re.search(r"name=['\"]mode['\"][^>]*>\s*primary\s*<", seg):
            return True
    return False


def heirs(ix, parent, model):
    """The views of other models built on `parent` (or on a view it extends, in its own model): [(model, xml id)]."""
    chain, seen = [parent], set()
    while chain:
        x = chain.pop()
        if x in seen:
            continue
        seen.add(x)
        # up only through extensions (same model as the parent): a primary view (the variant form on the template
        # form) is a view of its own, what is added to it never reaches its parent
        for (up,) in ix.q("""select v.inherit from records v join records u on u.xid = v.inherit
                             where v.xid = ? and v.view_model = ? and u.view_model = ?""", (x, model, model)):
            if not _primary(ix, x):                  # product_template_only_form_view: primary, same model
                chain.append(up)
    marks = ",".join("?" * len(seen))
    return sorted(set(ix.q(f"""select view_model, xid from records where inherit in ({marks})
                               and view_model is not null and view_model != ?""", [*seen, model])))


def check_view_heirs(ix, path, lines, added, moddir, vfs=None):
    if ix is None or "/views/" not in path and "/data/" not in path and "/report/" not in path:
        return []
    mod, out, own = os.path.basename(moddir), [], None
    for _id, model, inherit, els in _records(lines):
        if not (model and inherit and any(ln in added for _t, _n, _ty, ln, _s in els)):
            continue
        parent = inherit if "." in inherit else f"{mod}.{inherit}"
        # the record must EXTEND its parent (same model); a primary view of another model (ir.cron's form on the
        # server action form) is that model's own view
        if {r[0] for r in ix.q("select view_model from records where xid = ?", (parent,))} - {model, None}:
            continue
        hs = heirs(ix, parent, model)
        if not hs:
            continue
        own = _module_members(moddir, vfs or {}) if own is None else own
        for tag, name, typ, ln, nested in els:
            if ln not in added or not name or nested or (tag == "button" and typ != "object"):
                continue
            for hmodel, hxid in hs:
                if tag == "button":
                    chain = method_models(ix, hmodel)
                    ok = any(h["kind"] == "method" and h["model"] in chain for h in member_hits(ix, hmodel, name)[0]) \
                        or any(name in own.get(m, ()) for m in chain)
                    what = (f"button {name!r} (type object) is added to {parent}, and {hxid} ({hmodel}'s view) is built "
                            f"on that view: the button shows there too and Odoo runs {name} on {hmodel}, which has no "
                            f"such method (\"The method '{hmodel}.{name}' does not exist\"). Define {name} on {hmodel} "
                            f"as well (it may call the {model} one: `return self.{_link(hmodel, model)}.{name}()`), or "
                            f"add the button with a view of {model} only")
                else:
                    # fields come through delegation too: _inherits and Many2one(delegate=True) (ir.cron -> ir.actions.server)
                    from .verify_flow import delegation_chain
                    chain = delegation_chain(ix, hmodel)
                    ok = any(member_hits(ix, m, name)[0] for m in chain) or any(name in own.get(m, ()) for m in chain)
                    what = (f"field {name!r} is added to {parent}, and {hxid} ({hmodel}'s view) is built on that view, "
                            f"but {hmodel} has no field {name}: that form fails to load (\"{hmodel}\".\"{name}\" field is "
                            f"undefined). Add the field to {hmodel} (a related one), or to a view of {model} only")
                if not ok:
                    out.append((ln, "ERROR", "view-heir-model", what))
                    break
    return out


def _link(child, parent):
    """The usual field from a delegating model to its parent (product.product -> product_tmpl_id)."""
    return {"product.template": "product_tmpl_id", "res.partner": "partner_id"}.get(parent, f"<the {parent} field>")


def module_heirs(ix, moddir):
    """{other model: (its view built on a view the module extends, [the module's object buttons there])} for screens:
    the forms of other apps the module's additions reach (the variant form under the template form)."""
    mod, out = os.path.basename(moddir), {}
    for root, dirs, files in os.walk(moddir):
        dirs[:] = [d for d in dirs if d not in ("tests", "static") and not d.startswith(".")]
        for f in (x for x in files if x.endswith(".xml")):
            lines = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read().split("\n")
            for _id, model, inherit, els in _records(lines):
                if not (model and inherit):
                    continue
                parent = inherit if "." in inherit else f"{mod}.{inherit}"
                if {r[0] for r in ix.q("select view_model from records where xid = ?", (parent,))} - {model, None}:
                    continue
                buttons = [n for t, n, ty, _l, sub in els if t == "button" and ty == "object" and n and not sub]
                for hmodel, hxid in heirs(ix, parent, model):
                    got = out.setdefault(hmodel, (hxid, []))
                    got[1].extend(b for b in buttons if b not in got[1])
    return out
