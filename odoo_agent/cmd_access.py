"""odoo-agent access [module_dir] [--write]: the module's access rows in THIS checkout's format, from its own models
and groups. Odoo 20 has security/ir.access.csv (id,name,model_id,group_id/id,operation,domain: the model NAME, the
operation a subset of 'crud'); 17 to 19 keep ir.model.access.csv (model_id:id, perm_read ...). Agents wrote the 20 file
from memory in the old format in every build (no field perm_read, model_id as an xml id): an existing old-format file
is converted row by row (perm_* -> operation, model_x_y -> x.y, no group -> base.group_everyone, as Odoo's own
upgrade script odoo/upgrade_code/19.4-00-ir-access.py does); without one, rows are made from the models and groups.
--write writes security/ir.access.csv (17-19: security/ir.model.access.csv); the manifest's 'data' must list it.
"""
import csv
import io
import os
import re

CLASS = re.compile(r"^class \w+\(([^)]*)\):[^\n]*\n((?:[ \t]+[^\n]*\n|[ \t]*\n)*)", re.M)
PERMS = (("c", "perm_create"), ("r", "perm_read"), ("u", "perm_write"), ("d", "perm_unlink"))   # 'crud' order


def new_format(src):
    return bool(src) and os.path.isfile(os.path.join(src, "odoo", "addons", "base", "models", "ir_access.py"))


def models(moddir):
    """[(model name, transient?)] of the models the module creates (_name, not an extension, not abstract)."""
    out = []
    for root, dirs, files in os.walk(moddir):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in ("__pycache__", "tests", "static"))
        for f in sorted(files):
            if not f.endswith(".py"):
                continue
            for bases, body in CLASS.findall(open(os.path.join(root, f), encoding="utf-8", errors="ignore").read() + "\n"):
                name = re.search(r"^\s+_name\s*=\s*['\"]([\w.]+)['\"]", body, re.M)
                inherit = re.search(r"^\s+_inherit\s*=\s*(.+)$", body, re.M)
                if name and "Abstract" not in bases and not (inherit and f"'{name[1]}'" in inherit[1].replace('"', "'")):
                    out.append((name[1], "Transient" in bases))
    return list(dict.fromkeys(out))


def groups(moddir):
    """xml ids of the res.groups records the module defines (module.group_x)."""
    mod, out = os.path.basename(moddir), []
    for root, dirs, files in os.walk(moddir):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("static", "tests")]
        for f in sorted(files):
            if f.endswith(".xml"):
                for tag in re.findall(r"<record\b[^>]*>", open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()):
                    rid = re.search(r"\bid=['\"]([\w.]+)['\"]", tag)
                    if rid and re.search(r"\bmodel=['\"]res\.groups['\"]", tag):
                        out.append(rid[1] if "." in rid[1] else f"{mod}.{rid[1]}")
    return out


def made_rows(moddir):
    """(id, name, model, group, ops, domain) for each model x group: a manager / admin group gets crud, another cru;
    no group of its own: base.group_user crud. Wizards: base.group_user crud."""
    own, out = groups(moddir), []
    for model, transient in models(moddir):
        ref = model.replace(".", "_")
        for g in ["base.group_user"] if transient or not own else own:
            short = g.split(".")[-1]
            out.append((f"access_{ref}_{short}", f"{model} {short}", model, g,
                        "crud" if g == "base.group_user" or re.search(r"manager|admin", short) else "cru", ""))
    return out


def converted_rows(text, moddir):
    """The rows of an ir.model.access-style CSV (perm_read ... columns, model_id:id = model_x_y) as ir.access rows."""
    names = {"model_" + m.replace(".", "_"): m for m, _t in models(moddir)}
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        r = {(k or "").strip(): (v or "").strip() for k, v in row.items() if k}
        model = next((v for k, v in r.items() if k.startswith("model_id")), "")
        if re.search(r"(^|\.)model_\w+$", model):
            x = model.rsplit(".", 1)[-1] if "." in model else model
            model = names.get(x) or x[len("model_"):].replace("_", ".")
        ops = "".join(c for c, k in PERMS if r.get(k, "").lower() in ("1", "true")) if any(k in r for _c, k in PERMS) \
            else r.get("operation", "")
        if not model or not ops:
            continue                                  # a row granting nothing: 20 needs an operation
        group = next((v for k, v in r.items() if k.startswith("group_id")), "") or "base.group_everyone"
        out.append((r.get("id", ""), r.get("name") or model, model, group, ops, r.get("domain", "")))
    return out


def old_format(text):
    return bool(re.search(r"\bperm_(read|write|create|unlink)\b", text.split("\n", 1)[0]))


def access_text(src, moddir):
    """(file name, text) of the module's access file in this checkout's format, and how it was made."""
    from .cmd_skeleton import access_csv
    sec = os.path.join(moddir, "security")
    old = next((os.path.join(sec, f) for f in ("ir.access.csv", "ir.model.access.csv")
                if os.path.isfile(os.path.join(sec, f))), None)
    text = open(old, encoding="utf-8").read() if old else ""
    if old and new_format(src) and old_format(text):
        name, out = access_csv(src, converted_rows(text, moddir))
        return name, out, f"converted from {os.path.relpath(old, moddir)} (perm_* columns -> operation)"
    name, out = access_csv(src, made_rows(moddir))
    return name, out, "made from the module's models and groups (check the operations: crud = all, r = read only)"


def run(src, args):
    from . import cmd_try
    write = "--write" in args
    rest = [a for a in args if not a.startswith("--")]
    moddir = cmd_try.module_dir(rest[0] if rest else None)
    if not src:
        print("odoo-agent access: run inside an Odoo checkout (the format depends on the version)")
        return 2
    name, text, how = access_text(src, moddir)
    if text.count("\n") < 2:
        print(f"access {os.path.basename(moddir)}: no model of its own (_name) found, nothing to write")
        return 1
    print(f"security/{name} for {os.path.basename(moddir)}, {how}:\n{text}", end="")
    path = os.path.join(moddir, "security", name)
    if write and os.path.isfile(path) and old_format(open(path, encoding="utf-8").read()) != new_format(src):
        print(f"not written: {path} is already in this Odoo's format (only a file in the other format is replaced)")
    elif write:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "w", encoding="utf-8").write(text)
        print(f"written: {path} (the manifest's 'data' must list 'security/{name}', after the groups file)")
    return 0
