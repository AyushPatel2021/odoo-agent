"""What a module being written owns: the models it creates and the names made of its own words. A name the module
will define but has not written yet is a note ("your module does not define it yet"), not a crash report."""
import os
import re

PENDING = "your module does not define it yet"
STOP = {"line", "lines", "wizard", "mixin", "base", "report", "settings", "config", "model", "data", "custom"}


def _words(name):
    return {w for w in re.split(r"[._]", name.lower()) if len(w) >= 4 and w not in STOP}


def own_models(moddir, vfs=None):
    """Models the module creates (`_name = 'x'`), from its files on disk and the virtual ones."""
    from .verify_module import _module_py_text
    # `_name = 'crm.team'` next to `_inherit = [..., 'crm.team']` extends a model, it does not create it
    # (odoo19 crm/models/crm_team.py; core-flow-access said "only no group may read crm.team", crm/models/res_users.py:15)
    return {m for _p, t in _module_py_text(moddir, vfs or {}) for c in re.split(r"\n(?=class )", t)
            for m in re.findall(r"^\s+_name\s*=\s*['\"]([\w.]+)['\"]", c, re.M)
            if not re.search(rf"^\s+_inherit\s*=[^\n]*['\"]{re.escape(m)}['\"]", c, re.M)}


def belongs(name, moddir, vfs=None, target=None):
    """`name` (a model, or a method / field of `target`) is the module's own: one of its models, or made of the
    module's own words (module name, its models' names) that are not words of the target model (crm.lead)."""
    if not moddir:
        return False
    models = own_models(moddir, vfs)
    if name in models or (target and target in models):
        return True
    words = _words(os.path.basename(moddir)).union(*(_words(m) for m in models)) - _words(target or "")
    return bool(_words(name) & words)


MISSING = re.compile(r"(?:^|: )(?P<model>[\w.]+) has no (field|method) '(?P<name>\w+)'"
                     r"|^field '(?P<name2>\w+)' does not exist on (?P<model2>[\w.]+)")


def own_pending(found, moddir, vfs=None):
    """Every '<model> has no field / method x' where x is the module's own name (one rewrite for all the checks that
    say it): 'renamed or removed?' and a 'closest' guess are wrong for a name the module simply has not written yet."""
    out = []
    for f in found:
        m = MISSING.search(f[3]) if f[1] == "ERROR" and PENDING not in f[3] else None
        model, name = (m["model"] or m["model2"], m["name"] or m["name2"]) if m else (None, None)
        if m and belongs(name, moddir, vfs, model):
            f = (f[0], f[1], f[2], f"{f[3][:m.end()]}: {PENDING} (add it to {model} in your module, or use the "
                                   "name you did write)")
        out.append(f)
    return out


def line_text(path, ln):
    """The offending line as it is now, so the agent edits it without reading the file again (a 27 KB file was
    rewritten three times to answer one finding)."""
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            text = next((t for i, t in enumerate(fh, 1) if i == ln), "").strip()
    except OSError:
        return ""
    return f"\n    line {ln}: {text[:160]}" if text else ""
