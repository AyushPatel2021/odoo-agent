"""readonly-unsaved: a field shown readonly in the lines of an x2many in a form, whose value comes from the line dicts
the parent's default_get / onchange builds, with no force_save="1". The web client leaves a
readonly field out of what it saves unless force_save is set (web/static/src/model/relational_model/record.js
_getChanges: `this._isReadonly(fieldName) && !this.activeFields[fieldName].forceSave` -> continue, 17 to 20), so the
value is lost: a required one fails the save ("Missing required value"), another is empty when the button runs.
Not for a top-level default_get value: create() runs default_get again for every field not sent
(odoo/orm/models.py _add_missing_default_values), so that one comes back; a line has no such second chance. Not for a
non-stored compute either: it is computed again on the server. Not (yet) for a top-level field an @api.onchange sets:
in core 17 to 20 those are ~20 display-only fields per version (delivery_message, display_price), all harmless.
"""
import ast
import os
import re
import xml.parsers.expat

TRUE = {"1", "True", "true"}


def _models(moddir, vfs):
    """{model: {'fields': {name: kwargs}, 'filled': [(default_get / onchange method text, {dict keys})]}}"""
    from .verify_module import _class_models, _module_py_text
    out = {}
    for _p, text in _module_py_text(moddir, vfs):
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for cls, model in _class_models(tree):
            if not model:
                continue
            m = out.setdefault(model, {"fields": {}, "filled": []})
            for node in cls.body:
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and len(node.targets) == 1 \
                        and isinstance(node.targets[0], ast.Name) and isinstance(node.value.func, ast.Attribute):
                    call = node.value
                    kw = {k.arg: getattr(k.value, "value", True) for k in call.keywords if k.arg}
                    if call.args and isinstance(call.args[0], ast.Constant):
                        kw.setdefault("comodel_name", call.args[0].value)
                    m["fields"][node.targets[0].id] = kw
                elif isinstance(node, ast.FunctionDef):
                    if node.name == "default_get" or any("onchange" in ast.unparse(d) for d in node.decorator_list):
                        keys = {k.value for n in ast.walk(node) if isinstance(n, ast.Dict)
                                for k in n.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
                        m["filled"].append((ast.unparse(node), keys))
                    else:
                        m.setdefault("used", []).append(ast.unparse(node))
    return out


def _form_fields(text):
    """[(line, model, x2many path, field attrs)] of every <field> inside a form view record of this XML file."""
    out, stack, rec = [], [], {}
    p = xml.parsers.expat.ParserCreate()

    def start(tag, attrs):
        if tag == "record":
            rec.clear()
            rec["view"] = attrs.get("model") == "ir.ui.view"
        elif tag == "field" and rec.get("view") and not rec.get("arch") and attrs.get("name") == "model":
            rec["model_open"] = True
        elif tag == "field" and attrs.get("name") == "arch":
            rec["arch"] = True
        elif rec.get("arch"):
            if tag == "form" and not stack:
                rec["form"] = True
            if tag == "field" and rec.get("form"):
                path = [a.get("name") for t, a in stack if t == "field"]
                out.append((p.CurrentLineNumber, rec.get("model"), path, attrs))
            stack.append((tag, attrs))

    def end(tag):
        if rec.get("arch") and stack:
            stack.pop()
        elif tag == "field" and rec.get("arch"):
            rec["arch"] = False
        rec.pop("model_open", None)

    def data(s):
        if rec.get("model_open") and s.strip():
            rec["model"] = s.strip()

    p.StartElementHandler, p.EndElementHandler, p.CharacterDataHandler = start, end, data
    try:
        p.Parse(text, True)
    except xml.parsers.expat.ExpatError:
        return []
    return out


def check_force_save(path, lines, added, moddir, vfs):
    if not path.endswith(".xml") or "/static/" in path or not moddir or not added:
        return []
    found = _form_fields("\n".join(lines))
    if not found:
        return []
    models, out = _models(moddir, vfs or {}), []
    for ln, model, x2m, attrs in found:
        if ln not in added or not model or attrs.get("force_save") in TRUE or attrs.get("readonly", "") not in TRUE | {""}:
            continue
        parent, owner, ok = model, model, True
        for name in x2m:                                   # the model of a field inside an x2many's own list / form
            parent, owner = owner, (models.get(owner, {}).get("fields", {}).get(name) or {}).get("comodel_name")
            if not owner:
                ok = False
                break
        m = models.get(owner) if ok else None
        name = attrs.get("name")
        spec = (m or {}).get("fields", {}).get(name)
        if spec is None or (not attrs.get("readonly") and spec.get("readonly") is not True) or spec.get("compute") or spec.get("related"):
            continue
        if not x2m or not any(name in keys and x2m[-1] in body for body, keys in models.get(parent, {}).get("filled", ())):
            continue
        how = f"the lines {parent} builds for {x2m[-1]} (default_get / onchange) set it"
        required = spec.get("required") is True or attrs.get("required") in TRUE
        # only shown: the wizard has its actions and none of them, nor a line method, reads the value back
        # (mail.resend.message lines' message,
        # sms.resend lines' partner_name: the actions read the notification and the partner): nothing is lost
        if not required and models.get(parent, {}).get("used") and not any(re.search(rf"\.{re.escape(name)}\b(?!\s*=[^=])|['\"]{re.escape(name)}['\"]", b)
                                     for mod_ in (parent, owner) for b in models.get(mod_, {}).get("used", ())):
            continue
        out.append((ln, "ERROR" if required else "WARN", "readonly-unsaved",
                    f"{name} is readonly in this form and {how}, but the web client does not save a readonly field "
                    "unless it has force_save=\"1\" (web/static/src/model/relational_model/record.js)"
                    + (": the save fails with 'Missing required value'" if required else ": it is empty when the button runs")
                    + ": add force_save=\"1\" to this field"))
    return out
