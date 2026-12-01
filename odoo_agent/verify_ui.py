"""Backend views like core. A main document of a new module (its own model with a chatter) gets what core gives
sale.order / crm.lead / project.task: list + form + kanban + search (+ pivot / graph when it holds amounts), an action
with a URL path and an empty-state help, a list with badges / avatars / sums / optional columns, a form with a title,
two-column groups and a notebook for its lines, an app menu with an icon. One WARN per document, at its action,
listing what is missing."""
import os
import re

REC = re.compile(r"<record\b[^>]*>.*?</record>", re.S)


def _module_xml(moddir, vfs):
    out = []
    for root, _d, files in os.walk(moddir):
        for f in files:
            if f.endswith(".xml"):
                p = os.path.join(root, f)
                out.append("\n".join(vfs[p]) if p in vfs else open(p, encoding="utf-8", errors="ignore").read())
    return "\n".join(out)


def _views(xml, model):
    """{view type: arch text} of the module's own (not inherited) views of this model."""
    out = {}
    for r in REC.findall(xml):
        if 'model="ir.ui.view"' in r and re.search(rf"<field name=\"model\">{re.escape(model)}</field>", r) \
                and "inherit_id" not in r:
            m = re.search(r"<field name=\"arch\"[^>]*>\s*<(\w+)", r)
            if m and len(r) > len(out.get(m.group(1), "")):
                out[m.group(1)] = r           # the main view of each type (core has small quick-create forms too)
    return out


def _main_documents(moddir, vfs):
    """{model: (class text, {field: definition})} for the module's own models with a chatter."""
    from .verify_module import _module_py_text
    out = {}
    for _p, text in _module_py_text(moddir, vfs):
        for c in re.split(r"\n(?=class )", text):
            m = re.search(r"^\s+_name\s*=\s*['\"]([\w.]+)['\"]", c, re.M)
            if m and "mail.thread" in c and "TransientModel" not in c and not re.search(r"_auto\s*=\s*False", c):
                out[m.group(1)] = {f: d for f, d in re.findall(r"^\s+(\w+)\s*=\s*(fields\.\w+\(.*?)$", c, re.M)}
    return out


def check_views_like_core(ix, path, lines, added, moddir, vfs):
    text = "\n".join(lines)
    acts = [(text.count("\n", 0, m.start()) + 1, m.group(0)) for m in REC.finditer(text)
            if 'model="ir.actions.act_window"' in m.group(0)]
    acts = [(ln, r) for ln, r in acts if ln in added]
    menus = [(i, l) for i, l in enumerate(lines, 1) if i in added and "<menuitem" in l]
    if not acts and not menus:
        return []
    docs, xml, out, seen = _main_documents(moddir, vfs), None, [], set()
    for ln, rec in acts:
        m = re.search(r"<field name=\"res_model\">([\w.]+)</field>", rec)
        if not m or m.group(1) not in docs:
            continue
        model, fields = m.group(1), docs[m.group(1)]
        if model in seen or re.search(r"<field name=\"domain\"", rec):
            continue                        # one report per document, at its main action (not the filtered ones)
        seen.add(model)
        xml = xml or _module_xml(moddir, vfs)
        views, miss = _views(xml, model), []
        miss += [f"a {v} view" for v in ("kanban", "search") if v not in views]
        if any(re.match(r"fields\.Monetary", d) for d in fields.values()) and not {"pivot", "graph"} & set(views):
            miss.append("a pivot or graph view (it holds amounts)")
        allacts = [r for r in REC.findall(xml) if 'model="ir.actions.act_window"' in r
                   and f'<field name="res_model">{model}</field>' in r]
        if not any("<field name=\"path\">" in r for r in allacts) and _has_path(ix.src):
            miss.append("<field name=\"path\"> on the action (the URL /odoo/<path>)")
        if not any("<field name=\"help\"" in r for r in allacts):
            miss.append("an empty-state help on the action (<p class=\"o_view_nocontent_smiling_face\">)")
        lst, form = views.get("list", ""), views.get("form", "")
        if re.search(r"<field name=\"state\"(?![^>]*widget=)", lst):
            miss.append("widget=\"badge\" (with decoration-*) on state in the list")
        for f, d in fields.items():
            if re.match(r"fields\.Many2one\(\s*['\"]res\.users['\"]", d) and re.search(rf"<field name=\"{f}\"(?![^>]*widget=)", lst + form):
                miss.append(f"widget=\"many2one_avatar_user\" on {f}")
            if re.match(r"fields\.Monetary", d) and re.search(rf"<field name=\"{f}\"(?![^>]*sum=)", lst):
                miss.append(f"sum=\"Total\" on {f} in the list")
        if lst and lst.count("<field ") > 6 and "optional=" not in lst:
            miss.append("optional=\"show\" / \"hide\" on the secondary list columns")
        if form and "<h1" not in form:
            miss.append("a title (<div class=\"oe_title\"><h1><field name=\"name\"/></h1></div>) in the form")
        if form and not re.search(r"<group[^>]*>\s*<group", form):
            miss.append("two-column groups (<group><group/><group/></group>) in the form")
        if form and any(re.match(r"fields\.One2many", d) for d in fields.values()) and "<notebook" not in form:
            miss.append("a <notebook> page for its lines in the form")
        if miss:
            out.append((ln, "WARN", "core-views", f"{model} is a main document; core documents (sale.order, crm.lead, "
                        f"project.task) also have: {'; '.join(miss)}"))
    for ln, l in menus:
        tag = re.match(r"<menuitem\b[^>]*>", "\n".join(lines[ln - 1:ln + 8])[l.index("<menuitem"):])
        before = "\n".join(lines[:ln - 1])
        nested = len(re.findall(r"<menuitem\b[^>]*(?<!/)>", before)) > before.count("</menuitem>")
        if tag and not nested and not re.search(r"\b(parent|web_icon|action)=", tag.group(0)):
            out.append((ln, "WARN", "core-views", "app menu with no icon: add web_icon=\"<module>,static/description/"
                        "icon.png\" (and that file), as every core app does"))
    return out


# ── customer pages like core (sale, project, helpdesk portals) ──
def check_portal_like_core(ix, path, lines, added, moddir, vfs):
    """A module with /my pages: list pages with portal_searchbar, portal_table and portal_pager; record pages with
    _document_check_access, portal_record_sidebar and the message thread; its entries in portal_breadcrumbs. One WARN at the first page template of the file."""
    first = next((i for i, l in enumerate(lines, 1) if i in added and 't-call="portal.portal_layout"' in l), None)
    if not first:
        return []
    from .try_portal import user_routes
    from .verify_module import _module_py_text
    routes = user_routes(moddir)
    py = "\n".join(t for _p, t in _module_py_text(moddir, vfs))
    xml = _module_xml(moddir, vfs)
    lists, records = [r for r in routes if "<" not in r and r != "/my"], [r for r in routes if "<" in r and "page" not in r]
    miss = []
    if lists:
        miss += [f"t-call=\"portal.{t}\" on the list page" for t in ("portal_searchbar", "portal_table")
                 if f'portal.{t}"' not in xml]
        if "portal_pager(" not in py and "pager(" not in py:
            miss.append("a pager (portal_pager in the controller, /page/<int:page> route)")
    if records:
        if "_document_check_access(" not in py:
            miss.append("_document_check_access() in the record route (access check + access_token links)")
        miss += [f"t-call=\"portal.{t}\" on the record page" for t in ("portal_record_sidebar", "message_thread")
                 if f'portal.{t}"' not in xml]
    if routes and 'inherit_id="portal.portal_breadcrumbs"' not in xml:
        miss.append('its pages in the breadcrumbs (a template inheriting portal.portal_breadcrumbs)')
    return [(first, "WARN", "core-portal", "customer pages like core (sale, project, helpdesk) also have: "
             + "; ".join(miss))] if miss else []


def _has_path(src):
    """Actions have a URL path since 18 (17: no such field)."""
    try:
        text = open(os.path.join(src, "odoo", "addons", "base", "models", "ir_actions.py"), encoding="utf-8").read()
    except OSError:
        return True
    return bool(re.search(r"^    path = fields\.Char", text, re.M))


# ── two Odoo 20 traps that only show when a user tries the module ──
def check_qweb_and_mail(ix, path, lines, added):
    """A t-set inside a t-call's body is ignored in 20 (19 still honoured it as deprecated): the called template gets
    no value, the page renders empty. Core passes values as attributes. And a
    mail.template with partner_to / email_to but use_default_to left at its 19+ default True sends to the record's
    default recipients instead (staff reminders go to the customer)."""
    from .project import odoo_version
    from .verify import _tree as xml_tree, _walk
    tree = xml_tree(lines)
    if not tree:
        return []
    major = int((re.match(r"(?:saas-)?(\d+)", odoo_version(ix.src)) or re.match(r"(\d+)", "0")).group(1))
    out = []
    for n in _walk(tree):
        # OWL t-call bodies do pass t-set; position= marks an inheritance locator, not a call
        if major >= 20 and "t-call" in n["attrs"] and "position" not in n["attrs"] and "/static/" not in path:
            # web.external_layout reads `address` only in the templates it calls
            # (external_layout_standard > external_layout_body > address_layout), so follow the static t-calls
            callee = _callee_chain(ix, n["attrs"]["t-call"])
            for k in n["kids"]:
                # core still t-sets values used INSIDE the body; only a value the called template reads is lost
                # t-set="o" t-value="o.with_context(...)" rebinds a value the caller already has: the callee still
                # gets the outer o, only the context is lost (14 core 20 reports, e.g. purchase_order_templates.xml:22)
                if "t-set" in k["attrs"] and k["line"] in added and callee \
                        and re.search(rf"\b{re.escape(k['attrs']['t-set'])}\b", callee) \
                        and not re.search(rf"\b{re.escape(k['attrs']['t-set'])}\b", k["attrs"].get("t-value", "")):
                    name = k["attrs"]["t-set"]
                    if _callee_sets(callee, name, k["attrs"].get("t-value", ""), n["attrs"], k["attrs"].get("t-valuef")):
                        continue
                    # also used in the body itself (core: t-set o, then the page reads o): only the callee misses it
                    # (an expression of the body, not the t-set itself nor a string such as "fields": ["address"])
                    own = {id(x) for x in _walk(k)}
                    body = " ".join(re.sub(r"'[^']*'|\"[^\"]*\"", "", v) for x in _walk(n) if id(x) not in own
                                    for a, v in x["attrs"].items() if a.startswith("t-") and a not in ("t-call", "t-name", "t-set"))
                    level = "WARN" if re.search(rf"\b{re.escape(name)}\b", body) else "ERROR"
                    lost = ("the body still has it, but the called template (layout, header, footer) never gets it"
                            if level == "WARN" else f"the called template never gets {name}: what it draws from it "
                            "is missing (an empty page; in a report layout the address block)")
                    out.append((k["line"], level, "qweb-call", f"t-set=\"{name}\" inside t-call=\"{n['attrs']['t-call']}\" "
                                f"is ignored in Odoo 20: {lost}. "
                                f"Pass it as an attribute: <t t-call=\"{n['attrs']['t-call']}\" {name}=\"expr\"/> "
                                f"({name}.f=\"text {{{{x}}}}\" for text, {name}.translate=\"Text\"); for HTML, t-set it "
                                f"BEFORE the t-call and pass {name}=\"{name}\""))
        if n["tag"] == "record" and n["attrs"].get("model") == "mail.template" and n["line"] in added and _default_to_on(ix.src):
            fields = {k["attrs"].get("name"): k for k in n["kids"] if k["tag"] == "field"}
            to = next((fields[f] for f in ("partner_to", "email_to") if f in fields
                       and (fields[f].get("text") or "").strip() and fields[f]["attrs"].get("eval") != "False"), None)
            # the default recipient IS the one named: {{ object.partner_id.id }}, or a user / partner record mailed at
            # its own address (auth_signup 20 res.users email_to {{ object.email_formatted }})
            model = (fields.get("model_id") or {}).get("attrs", {}).get("ref", "")
            text = ((to or {}).get("text") or "").strip()
            same = re.fullmatch(r"\{\{\s*object\.partner_id\.id\s*\}\}", text) or \
                re.search(r"model_res_(?:users|partner)$", model) and \
                re.fullmatch(r"\{\{\s*object\.(?:email|email_formatted|partner_id\.id|id)\s*\}\}", text)
            # {{ object.partner_id.email and object.partner_id.id or object.partner_id.parent_id.id }} (sale_gelato 20
            # mail_template_data.xml on sale.order): the partner first, a fallback of that partner; the default
            # recipient is that same partner, only the no-email fallback is lost
            refs = re.findall(r"\bobject\.[\w.]+", text)
            same = same or "object.partner_id.id" in refs and all(re.match(r"object\.partner_id(\.|$)", r) for r in refs)
            if to and "use_default_to" not in fields and not same:
                out.append((to["line"], "ERROR", "mail-recipients", f"{to['attrs']['name']} is ignored: in this Odoo "
                            "mail.template.use_default_to defaults to True, so the mail goes to the record's default "
                            "recipients (often the customer) instead. Add <field name=\"use_default_to\" eval=\"False\"/> "
                            "(as core's templates with partner_to do)"))
    return out


def _default_to_on(src):
    try:
        text = open(os.path.join(src, "addons", "mail", "models", "mail_template.py"), encoding="utf-8").read()
    except OSError:
        return False
    m = re.search(r"use_default_to = fields\.Boolean\((.*?)\)\n", text, re.S)
    return bool(m and "default=True" in m.group(1))


def _template_text(ix, xid):
    """The arch of a template by xml id (from the index), '' when unknown."""
    try:
        rows = ix.q("select r.file, r.line from records r join active a using(root, module) where r.xid=?", (xid,))
    except Exception:  # noqa: BLE001  (no index: no check)
        return ""
    for file, line in rows[:1]:
        lines = open(file, encoding="utf-8", errors="ignore").read().split("\n")[line - 1:]
        end = next((i for i, l in enumerate(lines) if "</template>" in l), len(lines) - 1)
        return "\n".join(lines[:end + 1])
    return ""


def _callee_chain(ix, xid, depth=4):
    """The text of a template plus every template it t-calls by a fixed name, a few levels down (a {{dynamic}}
    t-call is skipped: web.external_layout reaches its variants through external_layout_standard as well)."""
    seen, todo, out = set(), [xid], []
    for _level in range(depth):
        nxt = []
        for x in todo:
            if x in seen:
                continue
            seen.add(x)
            text = _template_text(ix, x)
            out.append(text)
            nxt += re.findall(r't-call="([\w.]+)"', text)
        todo = nxt
    return "\n".join(t for t in out if t)


def _callee_sets(callee, name, value, call_attrs, valuef=None):
    """The called templates make the value themselves, so the lost t-set changes nothing: an own t-set that does not
    read it (website_forum header: _forum_slug = slug(forum)), or `name or expr` where expr, with the call's attributes
    put in, is the caller's own value (website.record_cover: _cp or json.loads(_record.cover_properties), called with
    _record="next_post" and _cp = json.loads(next_post.cover_properties) in website_blog)."""
    norm = lambda e: re.sub(r"\s+", "", e)
    for m in re.finditer(rf't-set="{re.escape(name)}"\s+t-value="([^"]*)"', callee):
        expr = m.group(1)
        # (not under a t-if on the name: website.layout sets additional_title only when the caller gave none)
        if not re.search(rf"\b{re.escape(name)}\b", expr) and \
                not re.search(rf't-(?:if|elif)="[^"]*\b{re.escape(name)}\b', callee[max(0, m.start() - 400):m.start()]):
            return True
        rest = re.fullmatch(rf"\s*{re.escape(name)}\s+or\s+(.+)", expr)
        if rest and value:
            got = rest.group(1)
            for a, v in call_attrs.items():
                if re.fullmatch(r"\w+", a):
                    got = re.sub(rf"\b{re.escape(a)}\b", v, got)
            if norm(got) == norm(value):
                return True
    # every read is `name or D` and the callee sets D to the very text the caller gives (website
    # s_dynamic_snippet_template: snippet_title or snippet_title_default, "Our latest content" both sides)
    if valuef is not None:
        uses = re.findall(rf"\b{re.escape(name)}\b(?!\s*=)(\s+or\s+(\w+))?", callee)
        defaults = {d for _o, d in uses}
        if uses and len(defaults) == 1 and "" not in defaults:
            texts = re.findall(rf't-set="{re.escape(defaults.pop())}"(?:\s+t-valuef="([^"]*)"\s*/>|\s*>([^<]*)</t>)', callee)
            if any(norm(a or b) == norm(valuef) for a, b in texts):
                return True
    return False


def check_chatter_model(ix, path, lines, added, moddir, vfs):
    """<chatter/> in the form of a model that is not a mail.thread: the form fails to open."""
    from .verify_module import _module_py_text
    text = "\n".join(lines)
    out = []
    classes = {}
    for _p, t in _module_py_text(moddir, vfs):
        for c in re.split(r"\n(?=class )", t):
            m = re.search(r"^\s+_name\s*=\s*['\"]([\w.]+)['\"]", c, re.M)
            if m:
                classes[m.group(1)] = c
    for rec in REC.finditer(text):
        body = rec.group(0)
        model = re.search(r"<field name=\"model\">([\w.]+)</field>", body)
        if not model or model.group(1) not in classes or _may_thread(classes, model.group(1)):
            continue                                  # a mixin may bring mail.thread (project.project)
        m = re.search(r"<chatter\b|oe_chatter|message_ids", body)
        ln = text.count("\n", 0, rec.start() + (m.start() if m else 0)) + 1
        if m and ln in added:
            out.append((ln, "ERROR", "chatter-model", f"{model.group(1)} shows a chatter but does not inherit "
                        "mail.thread: the form fails to open. Add _inherit = ['mail.thread'] (and mail in depends) or "
                        "remove the chatter"))
    return out


def _may_thread(classes, model, seen=()):
    """The model is (or may be) a mail.thread: its class names it, or a mixin / mail.* parent, or a parent of
    another module (unknown here), or one of the module's own parents does, followed up the chain (l10n_be_hr_payroll
    l10n_be.dmfa -> l10n.be.onss.batch.declaration -> mail.thread; whatsapp.template -> whatsapp.base.template)."""
    body = classes.get(model, "")
    if "mail.thread" in body:
        return True
    inh = re.search(r"_inherit\s*=\s*(\[[^\]]*\]|[^\n]*)", body)
    for parent in re.findall(r"['\"]([\w.]+)['\"]", inh.group(1)) if inh else ():
        if parent == model or parent in seen:
            continue
        if re.search(r"mixin|^mail\.", parent) or parent not in classes or _may_thread(classes, parent, seen + (model,)):
            return True
    return False


# ── a kanban card reads record.<field>.raw_value / .value of a field the view does not declare: the card gets only the
# fields of its <field> nodes (getFormattedRecord over record.fieldNames, 17 to 20), so record.stage is undefined, the
# first card throws "Cannot read properties of undefined (reading 'raw_value')" and the whole kanban stays empty ──

RECORD_READ = re.compile(r"\brecord\.(\w+)\.(raw_value|value)\b")


def check_kanban_record_fields(ix, path, lines, added):
    out = []
    text = "\n".join(lines)
    for m in re.finditer(r"<kanban\b.*?</kanban>", text, re.S):
        arch = m.group(0)
        # a quoted attribute may hold '>' (t-if="... > 0"); fields used in invisible / readonly / required
        # expressions are loaded with the view too
        declared = set(re.findall(r"""<field\b(?:[^>"']|"[^"]*"|'[^']*')*?\bname=["'](\w+)["']""", arch)) | \
            {"id", "display_name", "write_date", "create_date"}          # loaded with every record
        declared |= set(re.findall(r"\brecord\.(\w+)\?\.", arch))      # read with ?. somewhere: guarded on purpose
        for opts in re.findall(r"""\boptions=(?:"([^"]*)"|'([^']*)')""", arch):   # a widget loads the fields its
            declared |= set(re.findall(r"""['"](\w+)['"]""", opts[0] or opts[1]))  # options name (end_date_field)
        for expr in re.findall(r"""\b(?:invisible|column_invisible|readonly|required)=(?:"([^"]*)"|'([^']*)')""", arch):
            declared |= set(re.findall(r"\b([a-z_]\w*)\b", expr[0] or expr[1]))
        first = text.count("\n", 0, m.start()) + 1
        for r in RECORD_READ.finditer(arch):
            name = r.group(1)
            ln = first + arch.count("\n", 0, r.start())
            if name in declared or (added and ln not in added):
                continue
            declared.add(name)                      # once per field and card
            out.append((ln, "ERROR", "kanban-record-field",
                        f"record.{name}.{r.group(2)} reads {name}, which is not a <field> of this kanban view: the card "
                        f"gets only the fields its view declares, so record.{name} is undefined and the first card throws "
                        f"(the whole kanban stays empty). Add <field name=\"{name}\" invisible=\"1\"/> to the card, or "
                        "use the field in it"))
    return out

