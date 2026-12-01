"""Self-check: python3 -m odoo_agent.verify_traps3

Static checks for portal, text and data-file mistakes users report, same pattern as verify_traps.py:

  portal-mine-domain   a /my list route searches with an empty domain (users with full rights see every customer)
  text-ignores-setting customer text says "2 working days" while a company / settings field holds that number
  portal-icon          a portal card with no picture (20: portal.entry image; 17 to 19: portal_docs_entry icon)
  noupdate-override    a data file rewrites another module's noupdate="1" record without unlocking it: skipped on -u
  noupdate-edit        an edit inside <odoo noupdate="1"> of a module installed in the database: -u keeps the old
  unit-twice           a unit span after a field whose label already ends with that unit, "Rate (%)" then "%"
"""
import ast
import functools
import os
import re

from .verify_traps import _tree

UNITS = r"days?|hours?|weeks?|months?|years?|minutes?"


def _module_text(moddir, vfs):
    from .verify_module import _module_py_text
    return _module_py_text(moddir, vfs or {})


def _entries(t):
    """[(model, field, (type, string, default, model))] of one file, in file order."""
    out = []
    try:
        tree = ast.parse(t)
    except SyntaxError:
        return out
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        model = ""
        for n in cls.body:
            if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and n.targets[0].id in ("_name", "_inherit") \
                    and isinstance(n.value, ast.Constant) and not model:
                model = n.value.value
            call = n.value if isinstance(n, ast.Assign) else None
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and isinstance(call.func.value, ast.Name) and call.func.value.id == "fields"):
                continue
            kw = {k.arg: k.value for k in call.keywords if k.arg}
            s = kw.get("string") or (call.args[0] if call.args and "2" not in call.func.attr else None)
            d = kw.get("default")
            out.append((model, n.targets[0].id, (call.func.attr, s.value if isinstance(s, ast.Constant) else "",
                                                 d.value if isinstance(d, ast.Constant) else None, model)))
    return out


def _merge(per_file):
    """{field and (model, field): (type, string, default, model)} of the module's models (by name: the last wins)."""
    out = {}
    for entries in per_file:
        for model, name, val in entries:
            out[(model, name)] = val
            if val[1] or not (out.get(name) or ("", ""))[1]:   # a related copy has no string of its own
                out[name] = val
    return out


def _parse_fields(texts):
    return _merge(_entries(t) for _p, t in texts)


@__import__('odoo_agent.disk_cache', fromlist=['x']).file_memo      # only the edited file is parsed again
def _file_entries(path):
    return _entries(open(path, encoding="utf-8", errors="ignore").read())


@functools.lru_cache(maxsize=64)
def _fields_disk(moddir):
    return _merge(_file_entries(p) for p, _t in _module_text(moddir, {}))


def _fields(moddir, vfs):
    if not moddir:
        return {}
    return _parse_fields(_module_text(moddir, vfs)) if vfs else _fields_disk(moddir)


# ── portal-mine-domain: a "My Claims" page that lists EVERY customer's claims for the service team ──
# core filters the list on the customer: sale/controllers/portal.py _prepare_orders_domain (partner_id child_of the
# commercial partner), 17 to 20
SEARCH = re.compile(r"\.(?:search|search_count|search_read|_read_group)\(\s*(?:domain\s*=\s*)?(\w+|\[\s*\])\s*[,)]")


def _portal_mine_domain(text, added):
    out = []
    for m in re.finditer(r"^( *)@http\.route\(([^)]*)\)\s*\n\1def \w+\(.*\n((?:\1 .*\n|\s*\n)*)", text + "\n", re.M):
        if not re.search(r"['\"]/my/", m.group(2)) or "<int:" in m.group(2).split(",")[0]:
            continue                                  # a detail page reads one record by id
        body = m.group(3)
        start = text.count("\n", 0, m.start(3)) + 1
        for s in SEARCH.finditer(body):
            var = s.group(1)
            if var.startswith("["):
                hit = s
            else:
                uses = [ln for ln in body.split("\n") if re.search(rf"\b{var}\b", ln)]
                empty = [u for u in uses if re.match(rf"\s*{var}\s*=\s*\[\s*\]\s*(#.*)?$", u)]
                if not empty or any(not re.match(rf"\s*{var}\s*=\s*\[\s*\]", u) and not SEARCH.search(u) for u in uses):
                    continue                          # assigned from a helper, or extended (+=, AND, append)
                hit = re.search(rf"^\s*{var}\s*=\s*\[\s*\]", body, re.M)
            ln = start + body.count("\n", 0, hit.start())
            if ln in added:
                out.append((ln, "WARN", "portal-mine-domain", "this /my list searches with an empty domain and relies "
                            "on access rules: a user with full rights (the service team, an admin testing the portal) "
                            "sees EVERY customer's records under My. Filter on the customer like core: "
                            "[('partner_id', 'child_of', [request.env.user.partner_id.commercial_partner_id.id])] "
                            "(sale/controllers/portal.py _prepare_orders_domain)"))
            break
    return out


# ── text-ignores-setting: a mail or help text that says "2 working days" whatever the deadline setting holds ──
def _settings_numbers(fields):
    """{(number, unit): [field, ...]} for integer company / settings fields named with a unit (warranty_reminder_days
    = 2). Several can share a default (response and reminder both 2 days): all are kept, the text picks one."""
    out = {}
    for name, (typ, string, default, model) in fields.items():
        if not isinstance(name, str):
            continue
        u = re.search(rf"\b({UNITS})\b|_({UNITS})\b", f"{name} {string}".lower())
        if model in ("res.company", "res.config.settings") and typ == "Integer" and isinstance(default, int) \
                and not isinstance(default, bool) and default > 0 and u:
            out.setdefault((default, (u.group(1) or u.group(2)).rstrip("s")), []).append(name)
    return out


_SAME = {"answer": "respon", "reply": "respon", "respond": "respon", "remind": "remind", "escalat": "escalat",
         "late": "overdue", "overdue": "overdue", "deadline": "deadline", "due": "deadline"}


def _numbers_in(s, nums):
    for m in re.finditer(rf"\b(\d+)\s+(?:working\s+|business\s+|calendar\s+)?({UNITS})\b", s, re.I):
        names = nums.get((int(m.group(1)), m.group(2).lower().rstrip("s")))
        if names:
            # the setting the sentence is about ("answer in 2 working days": the response one, not the reminder)
            near = s[max(0, m.start() - 80):m.end() + 40].lower()
            stems = set()
            for w in re.findall(r"[a-z]{4,}", near):
                key = next((k for k in _SAME if w.startswith(k)), None)
                stems.add(_SAME[key] if key else w[:6])
            best = max(names, key=lambda n: sum(st in n for st in stems))
            yield m, best


def _text_setting(path, text, added, moddir, vfs):
    fields = _fields(moddir, vfs)
    nums = _settings_numbers(fields)
    if not nums:
        return []
    spots = []
    if path.endswith(".py"):
        # help= of the other fields (the setting's own help may name its default)
        for m in re.finditer(r"^\s+(\w+)\s*=\s*fields\.\w+\((?:(?!\n\s+\w+\s*=\s*fields\.).)*?help\s*=\s*(\(?\s*['\"].*?['\"]\s*\)?)\s*[,)]",
                             text, re.M | re.S):
            if m.group(1) not in {n for ns in nums.values() for n in ns}:
                spots.append((m.start(2), m.group(2)))
    else:
        # what a customer reads: e-mail bodies and subjects, portal / report templates
        for m in re.finditer(r'<field name="(?:body_html|subject)"[^>]*>(.*?)</field>|<template\b.*?</template>', text, re.S):
            spots.append((m.start(), m.group(0)))
    out = []
    for at, s in spots:
        for m, name in _numbers_in(s, nums):
            ln = text.count("\n", 0, at + m.start()) + 1
            if ln in added:
                out.append((ln, "WARN", "text-ignores-setting", f"\"{m.group(0)}\" is typed into the text, but the "
                            f"number is the setting {name}: when the company changes it, the text still says "
                            f"{m.group(1)}. Read the field instead (<t t-out=\"object.company_id.{name}\"/> in a mail "
                            "or template, a sentence without the number in help=)"))
    return out


# ── portal-icon: a card on My Account with no picture ──
@functools.lru_cache(maxsize=8)
def _card_picture(src):
    """'image' (20: portal.entry.image, portal_templates.xml draws entry.image), 'icon' (17 to 19: portal_docs_entry
    draws t-if="icon"), or None."""
    if src is None:
        return "image"
    rd = lambda *p: open(os.path.join(src, "addons", "portal", *p), encoding="utf-8", errors="ignore").read() \
        if os.path.exists(os.path.join(src, "addons", "portal", *p)) else ""   # noqa: E731
    if re.search(r"^\s+image = fields\.Binary", rd("models", "portal_entry.py"), re.M):
        return "image"
    return "icon" if 't-if="icon"' in rd("views", "portal_templates.xml") else None


def _portal_icon(ix, lines, added):
    kind = _card_picture(getattr(ix, "src", None))
    root = _tree("\n".join(lines)) if kind else None
    if root is None:
        return []
    out = []
    # the image kind is Odoo 20 (portal.entry): its odoo/tools/convert.py reads type="bytes" and warns "Since 20.0,
    # use type=bytes instead of type=base64", so the advice must not trip the old-syntax check right after
    for el in root.iter():
        if kind == "image" and el.tag == "record" and el.attrib.get("model") == "portal.entry":
            f = {c.attrib.get("name"): c for c in el.children if c.tag == "field"}
            if "image" not in f and (f["category"].text.strip() if "category" in f else "") != "alert":
                out.append((el.line, "WARN", "portal-icon", "this portal card has no image: every core card on My "
                            "Account has one (18 of 20; the 2 without are alert cards), so it looks unfinished. Add "
                            "<field name=\"image\" type=\"bytes\" file=\"<module>/static/src/img/<name>.svg\"/> with a "
                            "64 x 64 transparent SVG like portal/static/src/img/portal-*.svg"))
        sets = {c.attrib.get("t-set"): c.attrib.get("t-value", "") for c in el.children}
        # alert cards (bg_color 'alert ...', sale "Quotations to review") and t-if="False" placeholders have none in core
        if kind == "icon" and el.attrib.get("t-call") == "portal.portal_docs_entry" and "icon" not in el.attrib \
                and "icon" not in sets and "alert" not in sets.get("bg_color", "") and el.attrib.get("t-if") != "False":
            out.append((el.line, "WARN", "portal-icon", "this portal card has no icon: core cards t-set icon to a 64 x 64 "
                        "SVG (sale: '/sale/static/src/img/bag.svg'), so it looks unfinished next to them. Add "
                        "<t t-set=\"icon\" t-value=\"'/<module>/static/src/img/<name>.svg'\"/>"))
    return [f for f in out if f[0] in added]


# ── noupdate-edit: edited e-mail templates do not change after -u (records in a noupdate="1" file) ──
@functools.lru_cache(maxsize=8)
def _installed(db):
    from .index import installed_modules
    try:
        return installed_modules(db)
    except (SystemExit, OSError):
        return set()


def _noupdate_edit(ix, lines, added, moddir):
    db = getattr(ix, "db", None)
    if not db or not added or len(added) >= len([x for x in lines if x.strip()]) \
            or os.path.basename(moddir) not in _installed(db):
        return []                                     # a new file or a module not installed yet: -i loads it all
    text = "\n".join(lines)
    for m in re.finditer(r'<(odoo|data)\b[^>]*noupdate="(1|True)"[^>]*>(.*?)</\1>', text, re.S):
        a, b = text.count("\n", 0, m.start()) + 1, text.count("\n", 0, m.end()) + 1
        hit = min((x for x in added if a <= x <= b), default=None)
        if hit:
            return [(hit, "WARN", "noupdate-edit", f"this record is in a noupdate=\"1\" block and {os.path.basename(moddir)} "
                     f"is installed in {db}: -u keeps the old record, so the change does not show. Reinstall the module "
                     "on a test database, or reload the record once (delete it, or write the new values from a shell)")]
    return []


# ── noupdate-override: a data file rewrites ANOTHER module's record that is locked (noupdate="1" where it is
# declared): Odoo writes it on the first install, then skips it on every -u (orm models.py _load_records:
# `if not (update and d_noupdate)`), so a later fix of the module never reaches the database. Only the OWNER's own
# definition locks: an existing xml id keeps the noupdate it got when created (ir_model.py _build_update_xmlids_query
# updates model / res_id / write_date only), so a noupdate block of a third module locks nothing ──
def _locked_at(path, line, text=None):
    """Is the record at path:line inside an <odoo noupdate="1"> / <data noupdate="1"> element?"""
    try:
        text = open(path, encoding="utf-8", errors="ignore").read() if text is None else text
    except OSError:
        return False
    head = "\n".join(text.split("\n")[:max(line - 1, 0)])
    stack = []
    for m in re.finditer(r"<(/?)(odoo|data|openerp)\b([^>]*)>", head):
        if m.group(1):
            stack and stack.pop()
        elif not m.group(3).rstrip().endswith("/"):
            stack.append(bool(re.search(r'noupdate=["\'](1|True|true)["\']', m.group(3))))
    return any(stack)


def _record_fields(text, start):
    """{name: eval or ''} of the top-level <field>s of the <record> opening at text[start], or None if unreadable."""
    import xml.etree.ElementTree as ET
    head = re.match(r"<record\b[^>]*?(/?)>", text[start:])
    if not head:
        return None
    if head.group(1):
        return {}
    end = text.find("</record>", start)
    if end < 0:
        return None
    try:
        el = ET.fromstring(text[start:end + 9])
        return {c.get("name"): c.get("eval") or "" for c in el if c.tag == "field"}
    except ET.ParseError:                              # &nbsp; and co: fall back to every <field name>
        return {n: "" for n in re.findall(r'<field\s+name="(\w+)"', text[start:end])}


# Command.link(ref(..)) / (4, ref(..)) lists only: links added to the record, nothing it holds is replaced
ADDITIVE = re.compile(r"\s*\[\s*((\(\s*4\s*,\s*ref\(['\"][\w.]+['\"]\)\s*\)|Command\.link\(\s*ref\(['\"][\w.]+['\"]\)\s*\))"
                      r"\s*,?\s*)+\]\s*")


def _noupdate_override(ix, path, lines, added, moddir):
    from .verify_cr import _manifest
    # a manifest 'demo' file loads with noupdate=True (modules/loading.py load_data: noupdate=kind == 'demo')
    if ix is None or "/demo/" in path or os.path.relpath(path, moddir) in (_manifest(moddir).get("demo") or []):
        return []
    mod, text, out = os.path.basename(moddir), "\n".join(lines), []
    for m in re.finditer(r'<(record|template)\b[^>]*\bid="(\w+)\.(\w+)"', text):
        other, name = m.group(2), m.group(3)
        ln = text.count("\n", 0, m.start()) + 1
        # an override that is itself noupdate="1" is written once on purpose (demo files load noupdate too)
        if other == mod or ln not in added or _locked_at(path, ln, text):
            continue
        decl = [(f, a) for f, a in ix.q("select file, line from records where xid = ? and module = ?",
                                        (f"{other}.{name}", other))
                if f and not os.path.abspath(f).startswith(os.path.abspath(moddir) + os.sep)]
        if not decl or not any(_locked_at(f, a) for f, a in decl):
            continue
        # an extension, not an override: it only links more records ((4, ref) / Command.link: mrp_plm
        # security/mrp_plm.xml adds groups to base.user_admin), or it only sets fields the owner's own record never
        # writes (l10n_mx_edi uom data sets l10n_mx_edi_code on uom records; l10n_be_hr_payroll sets category_ids /
        # dmfa_code on hr_work_entry types): nothing the owner wrote is replaced. An empty owner record proves nothing
        mine = _record_fields(text, m.start()) if m.group(1) == "record" else None
        if mine is not None and mine and all(ADDITIVE.fullmatch(v) for v in mine.values()):
            continue
        theirs = {}
        for f, a in decl:
            try:
                t = open(f, encoding="utf-8", errors="ignore").read()
            except OSError:
                theirs = None
                break
            hit = re.compile(rf'<record\b[^>]*\bid="(?:{re.escape(other)}\.)?{re.escape(name)}"').search(t)
            got = _record_fields(t, hit.start()) if hit else None
            if got is None:
                theirs = None
                break
            theirs.update(got)
        if mine is not None and theirs and not set(mine) & set(theirs):
            continue
        # unlocked by the module first: <function name="write" model="ir.model.data"> ... {'noupdate': False}
        if re.search(r"ir\.model\.data", text) and re.search(r"noupdate", text) and re.search(rf"\b{re.escape(name)}\b",
                                                                                              text[:m.start()]):
            continue
        out.append((ln, "WARN", "noupdate-override", f"{other}.{name} is locked against updates (noupdate=\"1\" in "
                    f"{os.path.relpath(decl[0][0], ix.src)}): this record is written on the first install of {mod}, then "
                    "skipped on every -u, so a later change here never reaches the database. Unlock it before (a "
                    "<function name=\"write\" model=\"ir.model.data\"> that searches module/name and writes "
                    "{'noupdate': False}) and lock it again after"))
    return out


# ── unit-twice: "Rate (%)" then <span>%</span>: the % drifts to the far right of the column ──
# % and money signs only: those drift to the far right of an oe_inline row. A word unit after a field whose
# label repeats it ("Seniority (years)" + "years") is plain wording that core uses (l10n_be_hr_contract_salary)
UNIT = re.compile(r"^(%|[$€£¥₹])$")


def _unit_twice(lines, added, fields):
    """The label shown next to a field: <label for> string, else the field's string; in a <setting> only its FIRST
    child field is labelled, with the setting's string (web/static/src/views/form/form_compiler.js compileSetting)."""
    root = _tree("\n".join(lines))
    if root is None:
        return []
    labels = {e.attrib.get("for"): e.attrib["string"] for e in root.iter() if e.tag == "label" and e.attrib.get("string")}
    out = []
    for el in root.iter():
        for prev, k in zip(el.children, el.children[1:]):
            unit = k.all_text().strip()
            if k.tag != "span" or prev.tag != "field" or not UNIT.match(unit) or prev.attrib.get("nolabel") == "1":
                continue
            up, rec = prev.parent, None
            while up is not None and up.tag not in ("setting", "record"):
                up = up.parent
            if up is not None and up.tag == "setting" and up.children[0] is not prev:
                continue                              # not the setting's field: shown with no label
            while up is not None and up.tag != "record":
                up = up.parent
            model = next((c.text.strip() for c in (up.children if up is not None else []) if c.tag == "field"
                          and c.attrib.get("name") == "model"), "")
            name = prev.attrib.get("name")
            label = prev.attrib.get("string") or (up.attrib.get("string") if up is not None and up.tag == "setting" else "") \
                or labels.get(name) \
                or (fields.get((model, name)) or ("", ""))[1] or (fields.get(name) or ("", ""))[1]
            if re.search(rf"\(\s*{re.escape(unit)}\s*\)\s*$", label, re.I):
                out.append((k.line, "WARN", "unit-twice", f"the label \"{label}\" already ends with ({unit}) and the "
                            f"span after the field shows {unit} again; in an o_row it also drifts to the far right of "
                            "the column. Drop the span (a plain <field>), or drop the unit from string="))
    return [f for f in out if f[0] in added]


# ── variant-twice: a product.product record for a template the module's data also defines ──
def _variant_twice(text, added, moddir):
    """<record model="product.template" id="t"> already makes its variant at install; <record model="product.product">
    with product_tmpl_id ref="t" makes a second one with the same (no) attributes: the install fails on
    product_product_combination_unique (a commission build lost a test run to it)."""
    tmpls, lined = set(), set()
    for root, _d, files in os.walk(moddir or ""):
        for f in files:
            if f.endswith(".xml"):
                t = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                for m in re.finditer(r'<record\b[^>]*model="product\.template"[^>]*>(.*?)</record>', t, re.S):
                    rid = re.search(r'\bid="([\w.]+)"', m.group(0))
                    if rid and "attribute_line_ids" not in m.group(1):
                        tmpls.add(rid.group(1).split(".")[-1])
                # attribute lines added by their own records make real variants
                lined |= {r.split(".")[-1] for r in re.findall(
                    r'model="product\.template\.attribute\.line"[^>]*>(?:(?!</record>).)*?name="product_tmpl_id"[^>]*ref="([\w.]+)"', t, re.S)}
    out = []
    for m in re.finditer(r'<record\b[^>]*model="product\.product"[^>]*>(.*?)</record>', text, re.S):
        ref = re.search(r'name="product_tmpl_id"[^>]*ref="([\w.]+)"', m.group(1))
        ln = text.count("\n", 0, m.start()) + 1
        if ref and ref.group(1).split(".")[-1] in tmpls - lined and "attribute_value_ids" not in m.group(1) and ln in added:
            out.append((ln, "ERROR", "variant-twice", f"product.template {ref.group(1)} already makes its own variant "
                        "when it is installed; this product.product record makes a second with the same attributes, "
                        "so the install fails (product_product_combination_unique). Drop this record and use the "
                        f"template's variant (ref('{ref.group(1)}').product_variant_id), or define only the "
                        "product.product (it makes its template)"))
    return out


# ── partner-flag: a new flag on res.partner read through a document's partner_id ──
def _partner_flag(text, added, moddir):
    """priority_customer added to res.partner and read as order.partner_id.priority_customer: a quotation addressed to
    a CONTACT of the flagged company (partner_id is the person) reads the contact's own False (a priority-customer
    build showed no badge for them). Read it on commercial_partner_id, or make the field commercial."""
    flags, commercial = set(), ""
    for root, _d, files in os.walk(moddir or ""):
        for f in files:
            if f.endswith(".py"):
                t = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                for cls in re.split(r"\nclass ", t):
                    if re.search(r"_inherit\s*=\s*\[?['\"]res\.partner['\"]", cls):
                        # a flag the user ticks (not computed or related: those follow their own logic)
                        flags |= {n for n, args in re.findall(r"^\s+(\w+)\s*=\s*fields\.Boolean\((.*?)\)\s*$", cls, re.M | re.S)
                                  if not re.search(r"\b(compute|related)\s*=", args)}
                        commercial += cls if "_commercial_fields" in cls else ""
    flags = {f for f in flags if f not in commercial}
    out = []
    for no in sorted(added):
        line = text.split("\n")[no - 1] if no <= text.count("\n") + 1 else ""
        m = re.search(r"(\w*)\.?\bpartner_id\.(\w+)", line)
        # a company's partner_id is the company itself (account_peppol: company.partner_id.routing_scheme)
        if m and m.group(2) in flags and "commercial_partner_id" not in line and "company" not in m.group(1):
            m = re.search(r"\bpartner_id\.(\w+)", line)
            out.append((no, "WARN", "partner-flag", f"partner_id.{m.group(1)}: on a document addressed to a contact "
                        f"person of a flagged company, partner_id is the person, whose {m.group(1)} stays False. Read "
                        f"partner_id.commercial_partner_id.{m.group(1)}, or add {m.group(1)} to res.partner "
                        "_commercial_fields() so contacts follow their company (base/models/res_partner.py)"))
    return out


# ── users-form-only: a user's own figures added only to the Users form, which only administrators open ──
def _users_form_only(text, added, moddir):
    """Computed res.users fields shown only through base.view_users_form (Settings > Users): a salesperson never sees
    them (a commission build's 'my commission this month' sat there). Their own profile is
    base.view_users_form_simple_modif (Preferences), or a menu of the module."""
    rec = re.search(r'<record\b[^>]*model="ir\.ui\.view"[^>]*>(?:(?!</record>).)*?ref="base\.view_users_form"(?:(?!</record>).)*?</record>', text, re.S)
    if not rec:
        return []
    ln = text.count("\n", 0, rec.start()) + 1
    if ln not in added and not any(ln <= a <= ln + rec.group(0).count("\n") for a in added):
        return []
    shown = set(re.findall(r'<field name="(\w+)"', rec.group(0))) - {"name", "model", "arch", "inherit_id", "priority"}
    computed, other = set(), ""
    for root, _d, files in os.walk(moddir or ""):
        for f in files:
            t = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read() if f.endswith((".py", ".xml")) else ""
            if f.endswith(".py"):
                for cls in re.split(r"\nclass ", t):
                    if re.search(r"_inherit\s*=\s*\[?['\"]res\.users['\"]", cls):
                        # figures (amounts, counts) a user reads about themself; a state or a company list on the
                        # Users form is an administrator's (auth_signup, l10n_ke)
                        computed |= {n for n, a in re.findall(r"^\s+(\w+)\s*=\s*fields\.(?:Monetary|Float|Integer)\((.*?)\)\s*$",
                                                              cls, re.M | re.S) if "compute=" in a}
            other += t if f.endswith(".xml") else ""
    mine = sorted(shown & computed)
    if not mine or "view_users_form_simple_modif" in other or re.search(r'<field name="res_model">res\.users</field>', other):
        return []
    return [(ln, "WARN", "users-form-only", f"{', '.join(mine[:4])} only on the Users form (base.view_users_form, "
             "Settings > Users), which only administrators open: a user never sees their own figures there. Show them "
             "on their profile (inherit base.view_users_form_simple_modif, Preferences) or in a menu of the module")]


def check_traps3(ix, path, lines, added, moddir=None, vfs=None):
    if "/tests/" in path:
        return []
    text = "\n".join(lines)
    if path.endswith(".py"):
        return (_portal_mine_domain(text, added) if "/controllers/" in path else []) + \
            ((_text_setting(path, text, added, moddir, vfs) + _partner_flag(text, added, moddir)) if moddir else [])
    if path.endswith(".xml"):
        fields = _fields(moddir, vfs)
        return _portal_icon(ix, lines, added) + _unit_twice(lines, added, fields) + \
            ((_text_setting(path, text, added, moddir, vfs) + _noupdate_edit(ix, lines, added, moddir)
              + _noupdate_override(ix, path, lines, added, moddir)
              + _variant_twice(text, added, moddir) + _partner_flag(text, added, moddir)
              + _users_form_only(text, added, moddir)) if moddir else [])
    return []


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as _vd:
        _vm = os.path.join(_vd, "x_mod")
        os.makedirs(os.path.join(_vm, "data"))
        _t = ['<odoo>', '<record id="tmpl_fee" model="product.template"><field name="name">Fee</field></record>',
              '<record id="prod_fee" model="product.product">', '<field name="product_tmpl_id" ref="tmpl_fee"/>',
              '</record>', '<record id="prod_x" model="product.product"><field name="name">X</field></record>', '</odoo>']
        open(os.path.join(_vm, "data", "p.xml"), "w").write("\n".join(_t))
        got = [(f[0], f[2]) for f in _variant_twice("\n".join(_t), set(range(1, 8)), _vm)]
        assert got == [(3, "variant-twice")], got
    print("ok: variant-twice")
    with tempfile.TemporaryDirectory() as _pd:
        _pm = os.path.join(_pd, "prio")
        os.makedirs(os.path.join(_pm, "models"))
        open(os.path.join(_pm, "models", "res_partner.py"), "w").write(
            "class P(models.Model):\n    _inherit = 'res.partner'\n    priority_customer = fields.Boolean(help='p')\n")
        so = "class S(models.Model):\n    _inherit = 'sale.order'\n    prio = fields.Boolean(related='partner_id.priority_customer')\n"
        assert [f[2] for f in _partner_flag(so, {3}, _pm)] == ["partner-flag"]
        ok = so.replace("partner_id.priority_customer", "partner_id.commercial_partner_id.priority_customer")
        assert _partner_flag(ok, {3}, _pm) == []
        open(os.path.join(_pm, "models", "res_partner.py"), "a").write(
            "    def _commercial_fields(self):\n        return super()._commercial_fields() + ['priority_customer']\n")
        assert _partner_flag(so, {3}, _pm) == []
    print("ok: partner-flag")
    with tempfile.TemporaryDirectory() as _ud:
        _um = os.path.join(_ud, "comm")
        os.makedirs(os.path.join(_um, "models"))
        os.makedirs(os.path.join(_um, "views"))
        open(os.path.join(_um, "models", "res_users.py"), "w").write(
            "class U(models.Model):\n    _inherit = 'res.users'\n    my_paid = fields.Monetary(compute='_c', help='p')\n")
        uv = ('<odoo><record id="v" model="ir.ui.view"><field name="model">res.users</field>\n'
              '<field name="inherit_id" ref="base.view_users_form"/><field name="arch" type="xml">\n'
              '<field name="login" position="after"><field name="my_paid"/></field></field></record></odoo>')
        open(os.path.join(_um, "views", "u.xml"), "w").write(uv)
        assert [f[2] for f in _users_form_only(uv, {1, 2, 3}, _um)] == ["users-form-only"]
        open(os.path.join(_um, "views", "p.xml"), "w").write('<record><field name="inherit_id" ref="base.view_users_form_simple_modif"/></record>')
        assert _users_form_only(uv, {1, 2, 3}, _um) == []
    print("ok: users-form-only")
    ctl = ["class P(CustomerPortal):", "    @http.route(['/my/claims'], type='http', auth='user')",
           "    def claims(self, **kw):", "        domain = []", "        n = request.env['x.claim'].search_count(domain)",
           "        return request.env['x.claim'].search(domain)",
           "    @http.route(['/my/orders'], type='http', auth='user')", "    def orders(self, **kw):",
           "        domain = []", "        domain += [('partner_id', 'child_of', [p.id])]",
           "        return request.env['sale.order'].search(domain)"]
    got = [(f[0], f[2]) for f in check_traps3(None, "/m/controllers/portal.py", ctl, set(range(1, 12)))]
    assert got == [(4, "portal-mine-domain")], got
    xml = ['<odoo>', '<record id="c" model="portal.entry"><field name="name">Claims</field></record>',
           '<record id="a" model="portal.entry"><field name="category">alert</field></record>',
           '<record id="i" model="portal.entry"><field name="image" type="bytes" file="m/static/x.svg"/></record>',
           '<record id="v" model="ir.ui.view"><field name="model">x.claim</field><field name="arch" type="xml"><form>',
           '<label for="rate"/><div class="o_row"><field name="rate" class="oe_inline"/><span>%</span></div>',
           '<label for="score" string="Score"/><div><field name="score"/><span>%</span></div>',
           '<div class="o_row"><field name="fee"/><span>%</span><field name="rate" nolabel="1"/><span>%</span></div>',
           '<setting><field name="days"/><span>days</span></setting>',
           '<setting string="Reminder"><field name="active"/><div><field name="days"/><span>days</span></div></setting>',
           '</form></field></record>', '</odoo>']
    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "claim")
        os.makedirs(os.path.join(mod, "models"))
        open(os.path.join(mod, "models", "m.py"), "w").write(
            "class Company(models.Model):\n    _inherit = 'res.company'\n"
            "    claim_days = fields.Integer(string='Response Deadline (Working Days)', default=2)\n"
            "class Claim(models.Model):\n    _name = 'x.claim'\n"
            "    date_from = fields.Date()\n    date_to = fields.Date()\n    rate = fields.Float(string='Rate (%)')\n"
            "    fee = fields.Float('Fee')\n    score = fields.Float('Score (%)')\n    days = fields.Integer('Delay (days)')\n"
            "    due = fields.Date(help='Last day to answer: 2 working days after submission.')\n"
            "    ok = fields.Date(help='Last day to answer, counted from the setting.')\n")
        found = check_traps3(None, os.path.join(mod, "views/v.xml"), xml, set(range(1, 12)), mod, {})
        got = sorted((f[0], f[2]) for f in found)
        assert got == [(2, "portal-icon"), (6, "unit-twice")], got
        icon = next(f[3] for f in found if f[2] == "portal-icon")
        assert 'type="bytes"' in icon and "base64" not in icon, icon
        py = open(os.path.join(mod, "models", "m.py")).read().split("\n")
        got = [(f[0], f[2]) for f in check_traps3(None, os.path.join(mod, "models/m.py"), py, set(range(1, 15)), mod, {})]
        assert got == [(12, "text-ignores-setting")], got
        mail = ['<odoo noupdate="1"><record id="t" model="mail.template">',
                '<field name="body_html" type="html"><p>We answer within 2 working days.</p></field>',
                '<field name="subject">Claim {{ object.name }}: answer in <t t-out="object.company_id.claim_days"/> days'
                '</field></record></odoo>']
        got = [(f[0], f[2]) for f in check_traps3(None, os.path.join(mod, "data/mail.xml"), mail, {1, 2, 3}, mod, {})]
        assert got == [(2, "text-ignores-setting")], got
        # two settings of 2 days: the one the sentence is about ("answer": the response deadline, not the reminder)
        open(os.path.join(mod, "models", "m.py"), "a").write(
            "class Company2(models.Model):\n    _inherit = 'res.company'\n"
            "    claim_reminder_days = fields.Integer(string='Reminder (days)', default=2)\n")
        _fields_disk.cache_clear()
        msg = next(f[3] for f in check_traps3(None, os.path.join(mod, "data/mail.xml"), mail, {2}, mod, {}))
        assert "setting claim_days" in msg, msg
        mail2 = [mail[0], mail[1].replace("We answer within", "A reminder goes out after"), mail[2]]
        msg = next(f[3] for f in check_traps3(None, os.path.join(mod, "data/mail.xml"), mail2, {2}, mod, {}))
        assert "setting claim_reminder_days" in msg, msg
        _installed.cache_clear()
        __import__("odoo_agent.index", fromlist=["x"]).installed_modules = lambda db: {"claim"}
        ix = type("Ix", (), {"src": None, "db": "scratch"})
        got = [(f[0], f[2]) for f in check_traps3(ix, os.path.join(mod, "data/mail.xml"), mail, {2}, mod, {})]
        assert got == [(2, "text-ignores-setting"), (2, "noupdate-edit")], got
        assert not [f for f in check_traps3(ix, os.path.join(mod, "data/mail.xml"), mail, {1, 2, 3}, mod, {})
                    if f[2] == "noupdate-edit"]       # a new file: installing loads it
        # 17 to 19: the card is a portal_docs_entry call with an icon t-set (alert cards have none in core)
        os.makedirs(os.path.join(d, "o17", "addons", "portal", "views"))
        open(os.path.join(d, "o17", "addons", "portal", "views", "portal_templates.xml"), "w").write('<div t-if="icon"/>')
        cards = ['<odoo><template id="h" inherit_id="portal.portal_my_home"><div id="x" position="inside">',
                 '<t t-call="portal.portal_docs_entry"><t t-set="title">Claims</t></t>',
                 '<t t-call="portal.portal_docs_entry"><t t-set="icon" t-value="\'/m/static/src/img/c.svg\'"/></t>',
                 '<t t-call="portal.portal_docs_entry"><t t-set="bg_color" t-value="\'alert alert-primary\'"/></t>',
                 '</div></template></odoo>']
        ix17 = type("Ix", (), {"src": os.path.join(d, "o17")})
        assert [(f[0], f[2]) for f in check_traps3(ix17, "/m/views/home.xml", cards, set(range(1, 6)))] == [(2, "portal-icon")]
    print("ok")
