"""'This version' fact sheet, read from THE checkout (never from memory): the syntax a new module must use here. One
source for the new-module checklist, so a model writes the right tag / file / API the first time (a hand-written
checklist gets these wrong, e.g. 'list, not tree' on 17 or 'owl directives in calendar' on 18)."""
import functools
import glob
import os
import re


def _read(*parts):
    try:
        return open(os.path.join(*parts), encoding="utf-8", errors="ignore").read()
    except OSError:
        return ""


def _any(src, pattern, rel_glob):
    for f in glob.glob(os.path.join(src, rel_glob), recursive=True):
        if re.search(pattern, _read(f)):
            return True
    return False


@functools.lru_cache(maxsize=None)
def facts(src):
    """Short lines, each one checked against this checkout's source."""
    out = []
    view = _read(src, "odoo", "addons", "base", "models", "ir_ui_view.py")
    tag = "list" if re.search(r"\(\s*['\"]list['\"]\s*,", view) else "tree"
    out.append(f"list views: <{tag}> (view_mode '{tag},form')")
    from .verify_module import _owl_rules
    rules = _owl_rules(src)
    if rules:
        out.append(f"t-* directives only in {', '.join(sorted(rules[0]))} views (not in form, list, search)")
    # the kanban template name core itself uses here (18 deprecates kanban-box, 19+ needs card)
    import subprocess
    counts = {n: len(subprocess.run(["grep", "-rlE", "--include=*.xml", f't-name="{n}"', os.path.join(src, "addons")],
                                    capture_output=True, text=True).stdout.split()) for n in ("card", "kanban-box")}
    if counts["card"] or counts["kanban-box"]:
        best = max(counts, key=counts.get)
        out.append(f'kanban: <t t-name="{best}">' + (" (not kanban-box)" if best == "card" else ""))
    chatter = "<chatter/>" if _any(src, r"<chatter\b", "addons/crm/views/*.xml") else '<div class="oe_chatter">'
    out.append(f"chatter in forms: {chatter}")
    if os.path.isfile(os.path.join(src, "odoo", "addons", "base", "models", "ir_access.py")):
        out.append("access: security/ir.access.csv (id,name,model_id,group_id/id,operation,domain; model NAME, "
                   "operation 'crud' / 'r'); no group + a domain = a record rule (no ir.rule / ir.model.access)")
    else:
        out.append("access: security/ir.model.access.csv (model_id:id = model_x_y, perm_read ...) + ir.rule records")
    icp = _read(src, "odoo", "addons", "base", "models", "ir_config_parameter.py")
    if "def get_param" in icp:
        out.append("settings values: ir.config_parameter get_param / set_param")
    elif "def get_str" in icp:
        out.append("settings values: ir.config_parameter get_str / get_int / get_bool / get_float (+ set_*); no get_param")
    users = _read(src, "odoo", "addons", "base", "models", "res_users.py")
    m = re.search(r"^\s+(group_ids|groups_id)\s*=\s*fields\.", users, re.M)
    if m:
        out.append(f"user groups field: res.users.{m.group(1)}")
    from .verify_framework import framework_facts
    _api, routes, aliases, params, _dep = framework_facts(src)
    if routes:
        out.append(f"route types: {', '.join(sorted(routes))}" + (f" ({', '.join(aliases)} is a deprecated alias)" if aliases else ""))
    fsrc = "".join(_read(f) for f in glob.glob(os.path.join(src, "odoo", "orm", "fields*.py")) + [os.path.join(src, "odoo", "fields.py")])
    if "aggregator" in params and re.search(r"['\"]group_operator['\"] in attrs", fsrc):
        out.append("report totals on a field: aggregator='sum' / 'avg' (group_operator still works, deprecated)")
    elif "aggregator" in params:
        out.append("report totals on a field: aggregator='sum' / 'avg' (not group_operator)")
    elif "group_operator" in params:
        out.append("report totals on a field: group_operator='sum' / 'avg'")
    cron = _read(src, "odoo", "addons", "base", "models", "ir_cron.py")
    if cron and "numbercall" not in cron:
        out.append("ir.cron: no numbercall / doall fields")
    cal = _read(src, "addons", "resource", "models", "resource_calendar.py")
    names = [n for n in ("plan_days", "plan_hours", "get_work_hours_count", "_works_on_date") if re.search(rf"^\s+def {n}\(", cal, re.M)]
    if names and "resource_calendar_id" in _read(src, "addons", "resource", "models", "res_company.py"):
        out.append(f"working days / hours: company.resource_calendar_id (resource.calendar "
                   f"{' / '.join(names)}), not a fixed Monday to Friday")
    js = _read(src, "odoo", "tools", "js_transpiler.py")
    if re.search(r"def is_odoo_module\(content\)", js):    # 17: only annotated files are modules (18+: by url)
        out.append("every JS file under static/src starts with /** @odoo-module **/ (else the whole asset bundle breaks)")
    from .project import odoo_version
    if re.match(r"(saas-)?(2\d|[3-9]\d)", odoo_version(src)):      # 20+: checked on a real 20 database
        out.append('qweb t-call: pass values as attributes (<t t-call="portal.portal_searchbar" title.translate="Claims"/>); '
                   'a t-set inside the t-call body never reaches it')
    from .verify_ui import _default_to_on
    if _default_to_on(src):
        out.append('mail.template with partner_to / email_to: add <field name="use_default_to" eval="False"/> (default True '
                   'sends to the record\'s default recipients instead)')
    from .verify_icons import icon_set
    if icon_set(src):    # 20+: Font Awesome is gone
        out.append('icons: icon="edit" on a <button>, <i class="oi" data-icon="edit"/> elsewhere (Material Symbols '
                   'names, addons/web/icons.py); fa-* and oi-<name> classes show nothing')
    from .verify_cr import owl_props_throw
    if owl_props_throw(src):    # 20: web/static/src/owl2/owl3_compatibility_layer.js throws on them
        out.append("OWL components: props = useProps({...}) from @odoo/owl; static props / defaultProps throw on "
                   "start (error dialog)")
    cat = _read(src, "addons", "product", "models", "product_category.py")
    if "_search_complete_name" in cat and not re.search(r"complete_name = fields\.Char\([^)]*store=True", cat):
        out.append("product.category complete_name is computed, not stored: find categories by name / parent_id, "
                   "never by '=' on the 'A / B' path (it matches nothing)")
    # 19+ draw a filled date as a <button> until it gets focus
    if "o_daterange_start w-100 text-start" in _read(src, "addons", "web", "static", "src", "views", "fields", "datetime",
                                                      "datetime_field.xml"):
        out.append("a filled date field is a <button> until clicked: a tour clicks [name=x] button, then fills the "
                   "input (users click a date to edit it)")
    # after-edit rules that fired in most new-module runs (owl-export, view-schema, selection, hoot-mail-models):
    # said before the first file, read from the same source as each rule
    from .verify_version_traps import OWL_NEW, owl_exports
    owl = owl_exports(src)
    gone = [n for n in ("useState", "useRef") if len(owl) >= 20 and "proxy" in owl and n not in owl]
    if gone:
        out.append(f"@odoo/owl has no {' / '.join(gone)}: " + "; ".join(OWL_NEW[n] for n in gone))
    from .verify_views import _rng_attrs
    group = (_rng_attrs(os.path.join(src, "odoo", "addons", "base", "rng"), "search") or {}).get("group")
    if group and not {"expand", "string"} & group[0]:
        out.append("search views: a plain <group> around the group-by filters (expand= / string= fail the install)")
    acts = _read(src, "odoo", "addons", "base", "models", "ir_actions.py")
    m = re.search(r"_name = ['\"]ir\.actions\.act_window['\"].*?\n\s+target = fields\.Selection\(\[(.*?)\]", acts, re.S)
    if m and "'inline'" not in m.group(1):
        targets = " / ".join(re.findall(r"\('(\w+)'\s*,", m.group(1)))
        out.append(f"act_window target: {targets} (no 'inline')")
    # more rules that fired in most 19 / 20 sessions (search-operator, import of odoo.http, res.groups fields,
    # owl-this): said before the first file, each read from the source its rule reads
    from .verify_traps2 import _eq_becomes_in
    if _eq_becomes_in(src):
        out.append("search= methods get 'in' / 'not in', never '='")
    if os.path.isdir(os.path.join(src, "odoo")) and not os.path.isfile(os.path.join(src, "odoo", "__init__.py")):
        out.append("controllers: from odoo import http")
    groups = _read(src, "odoo", "addons", "base", "models", "res_groups.py")
    if re.search(r"^\s+user_ids = fields\.", groups, re.M) and re.search(r"^\s+privilege_id = fields\.", groups, re.M):
        out.append("res.groups: user_ids, privilege_id (no users / category_id)")
    from .verify_version_traps import OWL_CTX, _cite
    if _cite(src, "addons/web/static/lib/owl/owl.js", OWL_CTX):
        out.append("OWL templates: this.state / this.props, never bare")
    if re.search(r"^export function defineMailModels\b", _read(src, "addons", "mail", "static", "tests", "mail_test_helpers.js"), re.M):
        out.append('Hoot tests mounting a view in a module that depends on mail: defineMailModels() '
                   '(@mail/../tests/mail_test_helpers) next to defineModels([...])')
    # what Gemini builds wrote the old way most (sessions on 20, errors the user had to paste back)
    if "class BinaryBytes" in _read(src, "odoo", "tools", "binary.py"):
        # "raw bytes" sent a build to isinstance(v, bytes), False for a BinaryValue, and into b64decode ('Incorrect padding')
        out.append("Binary / Image fields read as BinaryValue: bytes(v), never b64decode; write BinaryBytes(data) "
                   "(odoo.tools) or base64 str")
    qweb = _read(src, "odoo", "addons", "base", "models", "ir_qweb.py")
    if qweb and "_compile_directive_esc" not in qweb:
        out.append("QWeb: t-out (no t-esc / t-raw)")
    partner = _read(src, "odoo", "addons", "base", "models", "res_partner.py")
    gone = [f for f in ("mobile", "company_type") if partner and not re.search(rf"^\s+{f} = fields\.", partner, re.M)]
    if gone:
        out.append(f"res.partner: no {' / '.join(gone)} (phone, is_company)")
    move = _read(src, "addons", "stock", "models", "stock_move.py")
    if move and not re.search(r"^\s+name = fields\.", move, re.M) and re.search(r"^\s+uom_id = fields\.", move, re.M):
        out.append("stock.move: no name (description_picking); unit uom_id, not product_uom")
    return tuple(out)


@functools.lru_cache(maxsize=None)
def access_example(src):
    """(file name, header, example rows) of a core access CSV of THIS checkout (so 'wrong columns' is not misread
    as 'wrong file name'): a group grant and, in 20, a record rule row (no group, a domain)."""
    import csv
    import io
    from .verify_access import access_files
    files = sorted(access_files(src), key=lambda f: (f"{os.sep}crm{os.sep}security" not in f, f))
    for f in files:
        rows = list(csv.reader(io.StringIO(_read(f))))
        if len(rows) < 2:
            continue
        head = [h.strip() for h in rows[0]]
        col = {h: i for i, h in enumerate(head)}
        gcol = next((col[c] for c in ("group_id/id", "group_id:id") if c in col), None)
        if gcol is None:
            continue
        grant = next((r for r in rows[1:] if len(r) > gcol and r[gcol] and not (r[col["domain"]] if "domain" in col and col["domain"] < len(r) else "")), None)
        rule = next((r for r in rows[1:] if "domain" in col and len(r) > col["domain"] and not r[gcol] and r[col["domain"]]), None)
        if grant:
            out = io.StringIO()
            csv.writer(out, lineterminator="\n").writerows([r for r in (grant, rule) if r])
            return os.path.basename(f), ",".join(head), tuple(out.getvalue().strip().split("\n"))
    return None


def access_hint(src):
    """'security/ir.access.csv, header: ...; example row: ...' for messages about access files."""
    ex = access_example(src) if src else None
    if not ex:
        return ""
    name, head, rows = ex
    return (f"this Odoo uses security/{name} with the header `{head}`; example row from core: `{rows[0]}`"
            + (f"; a record rule (no group, a domain): `{rows[1]}`" if len(rows) > 1 else ""))
