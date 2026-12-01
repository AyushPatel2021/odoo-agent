"""Python scanner: Odoo model classes (fields, methods, line ranges) and every other class/function."""
import ast


def str_list(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.List, ast.Tuple)):
        return [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return None


def _start(node):
    """First line of a def including its decorators."""
    return min([d.lineno for d in getattr(node, "decorator_list", [])] + [node.lineno])


def _sig(fn):
    decos = " ".join("@" + ast.unparse(d) for d in fn.decorator_list)
    prefix = "async def" if isinstance(fn, ast.AsyncFunctionDef) else "def"
    return f"{decos} {prefix} {fn.name}({ast.unparse(fn.args)})".strip()


FIELD_TYPES = {"Boolean", "Integer", "Float", "Monetary", "Char", "Text", "Html", "Selection", "Date", "Datetime",
               "Binary", "Image", "Many2one", "One2many", "Many2many", "Many2oneReference", "Reference", "Json",
               "Properties", "PropertiesDefinition", "Id", "Serialized"}


def _field_call(value):
    """`fields.Char(...)` -> 'Char'; a bare `Char(...)` (imported field class, as the 19+ ORM writes) too."""
    if not isinstance(value, ast.Call):
        return None
    f = value.func
    if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "fields":
        return f.attr
    if isinstance(f, ast.Name) and f.id in FIELD_TYPES:
        return f.id
    return None


def _magic_fields(tree, path, mod):
    """The ORM adds create_uid/create_date/... at class creation: add_default('create_date', Datetime(...))."""
    out = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("add", "add_default")
                and len(node.args) == 2 and isinstance(node.args[0], ast.Constant) and _field_call(node.args[1])):
            name = node.args[0].value
            out.append({"qual": f"BaseModel.{name}", "kind": "field:" + _field_call(node.args[1]), "file": path,
                        "module": mod, "start": node.lineno, "line": node.lineno, "end": node.end_lineno,
                        "code": f"{name} = {ast.unparse(node.args[1])}  # added by the ORM to every model"})
    return out


def _scan_model(cls):
    name, parents, delegates, members = None, [], [], {}
    for st in cls.body:
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
            members[st.name] = ["method", st.lineno, st.end_lineno, _sig(st), _start(st)]
            continue
        if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name) and st.value is not None:
            tgts, val = [st.target.id], st.value
        elif isinstance(st, ast.Assign):
            # every target: `_name = _description = 'hr.mixin'` names the model too
            tgts, val = [t.id for t in st.targets if isinstance(t, ast.Name)], st.value
        else:
            continue
        for tgt in tgts:
            if tgt == "_name":
                name = (str_list(val) or [None])[0]
            elif tgt == "_inherit":
                parents = str_list(val) or []
            elif tgt == "_inherits" and isinstance(val, ast.Dict):
                delegates = [k.value for k in val.keys if isinstance(k, ast.Constant)]
            else:
                ftype = _field_call(val)
                if ftype:
                    members[tgt] = [ftype, st.lineno, st.end_lineno, f"{tgt} = {ast.unparse(val)}", st.lineno]
    model = name or (parents[0] if len(parents) == 1 else None)
    if not model:
        return None
    return {"model": model, "kind": "define" if name and name not in parents else "extend",
            "parents": [p for p in parents if p != model] + delegates,
            "line": cls.lineno, "end": cls.end_lineno, "cls": cls.name, "members": members}


def _is_model_class(cls):
    for st in cls.body:
        if isinstance(st, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ("_name", "_inherit") for t in st.targets):
            return True
    return False


def scan(path, text, mod):
    """-> (model classes, pydefs). pydefs = non-model classes, their methods, and top-level functions."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return [], []
    classes, defs = [], []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            if _is_model_class(node):
                c = _scan_model(node)
                if c:
                    c.update(module=mod, file=path)
                    classes.append(c)
                    continue
            bases = [ast.unparse(b) for b in node.bases]
            defs.append({"qual": node.name, "kind": "class", "file": path, "module": mod, "start": _start(node),
                         "line": node.lineno, "end": node.end_lineno, "code": f"class {node.name}({', '.join(bases)})"})
            for st in node.body:
                if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    defs.append({"qual": f"{node.name}.{st.name}", "kind": "method", "file": path, "module": mod,
                                 "start": _start(st), "line": st.lineno, "end": st.end_lineno, "code": _sig(st)})
                elif (isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name)
                      and _field_call(st.value)):   # e.g. BaseModel's magic fields: id, create_date, write_uid
                    defs.append({"qual": f"{node.name}.{st.targets[0].id}", "kind": "field:" + _field_call(st.value),
                                 "file": path, "module": mod, "start": st.lineno, "line": st.lineno,
                                 "end": st.end_lineno, "code": f"{st.targets[0].id} = {ast.unparse(st.value)}"})
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defs.append({"qual": node.name, "kind": "function", "file": path, "module": mod, "start": _start(node),
                         "line": node.lineno, "end": node.end_lineno, "code": _sig(node)})
    if any(d["qual"] == "BaseModel" for d in defs) or "class MetaModel" in text:
        defs += _magic_fields(tree, path, mod)
    return classes, defs
