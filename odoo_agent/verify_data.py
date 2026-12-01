"""Checks on data and view files (XML / CSV) against THIS checkout: records of removed models and fields, wrong
selection values, forbidden inheritance selectors, QWeb directives this version ignores, CSV columns, search
filters on fields Odoo cannot search."""
import ast
import difflib
import functools
import os
import re
import subprocess

from .cmd_where import all_member_names, chain_models, member_hits, own_classes
from .verify_flow import DOMAIN_FIELD, _domain_msg, _module_field_defs, _unsearchable, ignored_keys


@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo      # per edit = a new process (speed)
def upgrade_hint(src, model):
    """Odoo ships its own upgrade scripts (odoo/upgrade_code, <module>/upgrades): one that mentions a removed model
    names what replaced it (19.4-00-ir-access.py turns ir.rule / ir.model.access into ir.access)."""
    dirs = [d for d in (os.path.join(src, "odoo", "upgrade_code"),) if os.path.isdir(d)]
    if not dirs:
        return ""
    r = subprocess.run(["grep", "-rlF", f"'{model}'", *dirs], capture_output=True, text=True)
    files = sorted(r.stdout.split())
    return f" Odoo's own upgrade script {os.path.relpath(files[0], src)} converts it: read it for the replacement" if files else ""


def check_record_fields(ix, lines, added, own=(), own_models=()):
    """<record model="ir.cron"><field name="numbercall"> in data XML: a field the model does not have in THIS version
    fails the whole install (numbercall / doall, gone in 18+; group_ids vs groups_id on menus). A record of a
    model that does not exist at all fails it too (ir.rule, gone in 20)."""
    import xml.parsers.expat
    from .verify_module import _selection
    out, stack, gone, text, sels = [], [], set(), [], {}
    parser = xml.parsers.expat.ParserCreate()
    sel = lambda m, f: sels[(m, f)] if (m, f) in sels else sels.setdefault((m, f), _selection(ix, m, f))

    def end(tag):
        # a Selection field's value in data must be one it offers here (act_window target 'inline', gone in 20);
        # an action's view_mode tokens must be view types of this version (tree on 19+)
        t, attrs = stack.pop()
        if t != "field" or not stack or stack[-1][0] != "record" or {"eval", "ref", "search", "type"} & set(attrs):
            text.clear()
            return
        model, name, value = stack[-1][1].get("model", ""), attrs.get("name", ""), "".join(text).strip()
        text.clear()
        if not value or attrs.get("_ln") not in added or not own_classes(ix, model):
            return
        if model == "ir.actions.act_window" and name == "view_mode":
            vals, toks = sel("ir.ui.view", "type"), [v.strip() for v in value.split(",")]
        else:
            vals, toks = sel(model, name), [value]
        bad = [v for v in toks if vals and v not in vals]
        if bad:
            when = "opening this action fails" if name == "view_mode" else "loading this record fails the install"
            out.append((attrs["_ln"], "ERROR", "selection", f"{model}.{name} = {', '.join(map(repr, bad))} is not a value this "
                        f"Odoo version offers ({', '.join(sorted(vals))}): {when}"))

    def start(tag, attrs):
        parent = stack[-1] if stack else None
        attrs["_ln"] = parser.CurrentLineNumber
        stack.append((tag, attrs))
        text.clear()
        if tag == "record" and parser.CurrentLineNumber in added:
            model = attrs.get("model", "")
            if model and model not in gone and model not in own_models and not own_classes(ix, model):
                gone.add(model)
                rows = rule_access_rows("\n".join(lines), own_models) if model == "ir.rule" and own_classes(ix, "ir.access") else ""
                out.append((parser.CurrentLineNumber, "ERROR", "api", f"model {model!r} does not exist in this Odoo "
                            f"version: loading this record fails the install.{rows or upgrade_hint(ix.src, model)}"))
            return
        if tag != "field" or not parent or parent[0] != "record":
            return
        model, name, ln = parent[1].get("model", ""), attrs.get("name", ""), parser.CurrentLineNumber
        if ln not in added or not name or "@" in name or name.startswith("x_") or name in own or not own_classes(ix, model):
            return
        # chain_models includes _inherits parents: ir.cron gets name / code from ir.actions.server on 18
        from .verify_flow import delegation_chain
        import keyword
        if keyword.iskeyword(name):
            return                                    # 'global': a keyword can only be a field via setattr (ir.rule)
        if any(member_hits(ix, m, name)[0] for m in delegation_chain(ix, model)) or member_hits(ix, "base", name)[0]:
            return
        from .verify_flow import popped_keys
        if any((m, name) in popped_keys(ix.src) for m in delegation_chain(ix, model)):
            return                                    # a create-time key (account.account prefix / code_digits -> code)
        if name in ignored_keys(ix.src):
            f, msg = ignored_keys(ix.src)[name]
            out.append((ln, "ERROR", "api", f"{model}: Odoo ignores {name!r} in this version ({f}: \"{msg}\"): the value "
                        "is silently dropped. Use what that message names"))
            return
        near = difflib.get_close_matches(name, all_member_names(ix, chain_models(ix, model)), 3, 0.6)
        out.append((ln, "ERROR", "api", f"{model} has no field {name!r} in this Odoo version (renamed or removed?)"
                    f"{': closest here: ' + ', '.join(near) if near else ''}: loading this record fails the install. "
                    f"Check: odoo-agent where {model} --fields"))

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text.append
    try:
        parser.Parse("\n".join(lines), True)
    except xml.parsers.expat.ExpatError:
        pass
    return out


@functools.lru_cache(maxsize=None)
def _translated_attrs(src):
    """Attributes view inheritance may not select on (they are translated): THIS version's TRANSLATED_ATTRS, only when
    its ir_ui_view.py enforces the rule ('may not use attribute ... as a selector')."""
    try:
        view = open(os.path.join(src, "odoo", "addons", "base", "models", "ir_ui_view.py"), encoding="utf-8").read()
        tr = open(os.path.join(src, "odoo", "tools", "translate.py"), encoding="utf-8").read()
    except OSError:
        return frozenset()
    m = re.search(r"^TRANSLATED_ATTRS\s*=\s*\{(.*?)\}", tr, re.S | re.M)
    if "may not use attribute" not in view or not m:
        return frozenset()
    return frozenset(re.findall(r"['\"]([\w-]+)['\"]", m.group(1)))


def check_inherit_selectors(ix, lines, added, path=""):
    """<xpath expr="//field[@name='origin'][@placeholder]"> fails the install ('View inheritance may not use
    attribute placeholder as a selector'): translated attributes (string, placeholder, help ...) change per language.
    Server views only: an OWL template's t-inherit (static/) has no such rule (odoo20 mrp/static/src/
    mrp_forecasted/forecasted_buttons.xml:4 selects //button[@title='Replenish'])."""
    attrs_ = _translated_attrs(ix.src)
    out = []
    if not attrs_ or "/static/" in path:
        return out
    rx = re.compile(r"@(%s)\b" % "|".join(sorted(map(re.escape, attrs_), key=len, reverse=True)))
    for ln in sorted(added):
        line = lines[ln - 1] if ln <= len(lines) else ""
        if "position=" not in line:
            continue
        expr = re.search(r'<xpath[^>]*\bexpr="([^"]*)"', line)
        hit = rx.search(expr.group(1)) if expr else None
        bad = hit.group(1) if hit else next((a for a in re.findall(r'\s([\w-]+)="', line)
                                             if not expr and a in attrs_), None)
        if bad:
            out.append((ln, "ERROR", "view-inherit", f"view inheritance may not select on {bad!r} (a translated attribute) "
                        "in this Odoo version: the install fails. Select by name, id, hasclass() or position in the tree"))
    return out


def _directive(name):
    """t-att-href -> t-att-*: the dynamic tails of a QWeb directive name."""
    return re.sub(r"^(t-(?:att|attf|options|set|value|call|field-options)-).+$", r"\1*", name)


@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo      # per edit = a new process (speed)
def _core_qweb_directives(src):
    """Every t-* attribute the server-side QWeb templates of THIS checkout use (static/ OWL templates excluded)."""
    dirs = [os.path.join(src, d) for d in ("odoo", "addons") if os.path.isdir(os.path.join(src, d))]
    r = subprocess.run(["grep", "-rhoE", "--include=*.xml", "--exclude-dir=static", r"[[:space:]]t-[a-z][a-z0-9_-]*=", *dirs],
                       capture_output=True, text=True)
    return frozenset(_directive(m.strip()[:-1]) for m in r.stdout.split())


def _compiler_has(src, name):
    """ir.qweb of this checkout still compiles the directive (def _compile_directive_<name>)."""
    f = os.path.join(src, "odoo", "addons", "base", "models", "ir_qweb.py")
    key = "_compile_directive_" + name[2:].replace("-", "_")
    try:
        return key + "(" in open(f, encoding="utf-8", errors="ignore").read()
    except OSError:
        return False


def check_qweb_directives(ix, path, lines, added):
    """<span t-esc="lot.name"/> in a server template: Odoo 20's QWeb has no t-esc any more and ignores it, so the
    serial list shows '()' for every line. A directive no core template of this checkout uses is not known here."""
    if "/static/" in path:
        return []                                     # OWL templates: their own directive set
    known, out = _core_qweb_directives(ix.src), []
    if len(known) < 10:
        return out
    skip = _not_server_qweb(path, lines)
    for ln in sorted(added):
        for name in dict.fromkeys(re.findall(r"\s(t-[a-z][\w-]*)=", lines[ln - 1] if ln <= len(lines) else "")):
            if _directive(name) not in known and not (ln in skip[0] or ln in skip[1] and name not in ("t-esc", "t-raw")):
                hint = " (this version renders with t-out)" if "t-out" in known and name in ("t-esc", "t-raw") else ""
                # core stopped using t-raw on 17-19 but the compiler still renders it (deprecated): a WARN there,
                # an ERROR only where the compiler has no such directive (t-esc / t-raw on 20)
                if _compiler_has(ix.src, name):
                    out.append((ln, "WARN", "qweb", f"{name} is deprecated in this Odoo version (still rendered, core no "
                                f"longer uses it){hint}"))
                    continue
                out.append((ln, "ERROR", "qweb", f"{name}: no QWeb template of this Odoo version uses it, so it is not a "
                            f"directive here and is silently ignored{hint}"))
    return out


def _not_server_qweb(path, lines):
    """(lines the client renders, lines of a non-view record): a <template> whose id the module ships to the
    browser through _get_xml_ids_to_load is an Owl template (pos_iot_six pos_six_balance_receipt.xml t-esc); a
    <record model="x"> that is no view holds the module's own markup, read by its code (l10n_mx_edi addenda.xml
    t-xml-node; a t-esc / t-raw there still counts: mail templates render with QWeb)."""
    d = os.path.dirname(os.path.abspath(path))
    while d != "/" and not os.path.isfile(os.path.join(d, "__manifest__.py")):
        d = os.path.dirname(d)
    mod, shipped = os.path.basename(d), set()
    for root, _s, files in os.walk(d) if d != "/" else ():
        for f in files:
            if f.endswith(".py"):
                t = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                for m in re.finditer(r"def _get_xml_ids_to_load\(.*?(?=\n\s*(?:def |@)|\Z)", t, re.S):
                    shipped |= set(re.findall(r"['\"]([\w.]+)['\"]", m.group(0)))
    text = "\n".join(lines)
    client, records = set(), set()
    for m in re.finditer(r"<template\b[^>]*\bid=[\"']([\w.]+)[\"'][^>]*>.*?</template>", text, re.S):
        if m.group(1) in shipped or f"{mod}.{m.group(1)}" in shipped:
            client.update(range(text.count("\n", 0, m.start()) + 1, text.count("\n", 0, m.end()) + 2))
    for m in re.finditer(r"<record\b[^>]*\bmodel=[\"']([\w.]+)[\"'][^>]*>.*?</record>", text, re.S):
        if m.group(1) != "ir.ui.view":
            records.update(range(text.count("\n", 0, m.start()) + 1, text.count("\n", 0, m.end()) + 2))
    return client, records


def check_csv_header(ix, path, lines, added):
    """A data CSV loads into the model its file name names (ir.access.csv -> ir.access): every column must be a field of
    that model. ir.access.csv with ir.model.access columns (perm_read ...): the install fails."""
    model = os.path.basename(path)[:-4]
    if 1 not in added or not lines or not own_classes(ix, model):
        return []
    import csv
    head = next(csv.reader([lines[0]]), [])
    bad = [c for c in (h.strip().split(":")[0].split("/")[0].split(".")[0] for h in head)
           if c and c != "id" and "@" not in c and not member_hits(ix, model, c)[0] and not member_hits(ix, "base", c)[0]]
    if not bad and "model_id" in head:              # 20's model_id column takes the model NAME, not an xml id
        col, out = head.index("model_id"), []
        for i, row in enumerate(csv.reader(lines[1:]), 2):
            v = row[col].strip() if len(row) > col else ""
            # a model whose technical name looks like one (model_x.y) is the right value, not an xml id
            if i in added and (v.startswith("model_") or ".model_" in v) and not own_classes(ix, v):
                out.append((i, "ERROR", "api", f"model_id {v!r} is an xml id; this column takes the model's technical "
                            f"name ({re.sub(r'^.*model_', '', v).replace('_', '.')}?): the install fails with 'No "
                            "matching record found'"))
        return out
    if not bad:
        return []
    from .version_facts import access_hint
    hint = access_hint(ix.src) if os.path.basename(path) in ("ir.access.csv", "ir.model.access.csv") else ""
    hint = (access_rows_hint(ix.src, path, lines) if model == "ir.access" else "") or hint
    return [(1, "ERROR", "api", f"{os.path.basename(path)} loads into {model}, which has no field "
             f"{', '.join(repr(b) for b in bad)} in this Odoo version: the install fails (the file NAME is right, the "
             f"COLUMNS are not). " + (hint[:1].upper() + hint[1:] if hint else f"Use the columns of a core "
             f"{os.path.basename(path)} (e.g. grep -rl --include={os.path.basename(path)} . addons | head -1) or: "
             f"odoo-agent where {model} --fields"))]


def check_xml_domains(ix, lines, added, moddir, vfs):
    """<filter domain="[('is_overdue', '=', True)]"/> in a search view on a non-stored computed field: the view is
    rejected at install. Same for an action's domain (fails when the action opens)."""
    import xml.parsers.expat
    out, stack, mdefs = [], [], [None]
    rec = {"rmodel": None, "vals": {}, "found": [], "cur": None, "text": []}
    parser = xml.parsers.expat.ParserCreate()

    def start(tag, attrs):
        ln = parser.CurrentLineNumber
        if tag == "record":
            rec.update(rmodel=attrs.get("model"), vals={}, found=[], cur=None)
        elif tag == "field" and stack and stack[-1] == "record":
            rec.update(cur=(attrs.get("name"), ln), text=[])
        elif tag == "filter" and attrs.get("domain") and ln in added and rec["rmodel"] == "ir.ui.view":
            # only search-view filters: a <field domain="..."> filters the RELATED model's records, not this one
            rec["found"].append((ln, attrs["domain"], "this view is rejected at install"))
        stack.append(tag)

    def end(tag):
        stack.pop()
        if tag == "field" and stack and stack[-1] == "record" and rec["cur"]:
            name, ln = rec["cur"]
            rec["vals"][name] = ("".join(rec["text"]).strip(), ln)
            rec["cur"] = None
        if tag != "record":
            return
        vals, target = rec["vals"], None
        if rec["rmodel"] == "ir.actions.act_window":
            target = vals.get("res_model", ("",))[0]
            dom = vals.get("domain")
            if dom and dom[1] in added:
                rec["found"].append((dom[1], dom[0], "opening this action fails"))
        elif rec["rmodel"] == "ir.ui.view":
            target = vals.get("model", ("",))[0]
        for ln, dom, where in rec["found"]:
            for field in {f.split(".")[0] for f in DOMAIN_FIELD.findall(dom)}:
                mdefs[0] = mdefs[0] if mdefs[0] is not None else _module_field_defs(moddir, vfs)
                if target and _unsearchable(ix, target, field, mdefs[0]):
                    out.append((ln, "ERROR", "search", _domain_msg(target, field, where)))
        rec["found"] = []

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = lambda d: rec["text"].append(d) if rec["cur"] else None
    try:
        parser.Parse("\n".join(lines), True)
    except xml.parsers.expat.ExpatError:
        pass
    return out


# ── inherited views anchor on elements their parent really has ──
def _view_texts(ix, moddir, parent, any_module=False, skip=None):
    """The parent view's arch + every view extending it (transitively) in modules this module installs with: an anchor
    may be an element another dependency adds (sale_stock's field in the sale form)."""
    import ast as _ast
    mod = os.path.basename(moddir)
    try:
        deps = _ast.literal_eval(open(os.path.join(moddir, "__manifest__.py"), encoding="utf-8").read()).get("depends", [])
    except (OSError, ValueError, SyntaxError):
        return None
    # the parent's own module is installed too (inherit_id points at it), with its dependencies
    installed, todo = {mod}, list(deps) + ["base", parent.split(".")[0]]
    while todo:
        m = todo.pop()
        if m not in installed:
            installed.add(m)
            todo += ix.depends.get(m, [])
    # + the auto_install modules Odoo installs with them: portal_rating (portal + rating) under appointment's
    # appointment_rating_views.xml
    from .verify import _auto_closure
    installed = set(_auto_closure(ix, frozenset(installed)))
    own = {}                                          # this module's own views: xid -> (inherit, arch text)
    for root, _d, files in os.walk(moddir):
        for f in files:
            if f.endswith(".xml"):
                t = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                for rec in re.finditer(r'<record\b[^>]*\bid="([\w.]+)"[^>]*>(.*?)</record>', t, re.S):
                    inh = re.search(r'name="inherit_id"\s+ref="([\w.]+)"', rec.group(2))
                    xid = rec.group(1) if "." in rec.group(1) else f"{mod}.{rec.group(1)}"
                    ref = inh.group(1) if inh else None
                    own[xid] = (ref if not ref or "." in ref else f"{mod}.{ref}", rec.group(2))
    root, hops = parent, 0                            # anchors resolve in the WHOLE tree: climb to its root view first
    while hops < 10:
        up = (own.get(root) or (None,))[0] or next((r for (r,) in ix.q("select inherit from records where xid=? and inherit is not null", [root])), None)
        if not up:
            break
        root, hops = up, hops + 1
    texts, seen, todo, found = [], set(), [root], False
    while todo:
        x = todo.pop()
        if x in seen:
            continue
        seen.add(x)
        # skip: the view being checked (its own anchors matched themselves; the caller adds what it adds above)
        if x in own and x != skip:
            texts.append(own[x][1]); found = True
        for (f, a, b) in ix.q("select file, line, end from records where xid=?", [x]) if x != skip else ():
            texts.append("".join(open(f, encoding="utf-8", errors="ignore").readlines()[a - 1:b])); found = True
        todo += [xid for (xid, mm) in ix.q("select xid, module from records where inherit=?", [x]) if any_module or mm in installed]
        todo += [k for k, (inh, _t) in own.items() if inh == x]
    return "\n".join(texts) if found else None


def _norm(v):
    """%(module.action)d and %(action)d name the same action: compare without the module prefix."""
    return re.sub(r"%\((?:[\w]+\.)?([\w]+)\)d", r"%(\1)d", v)


def _has_element(text, tag, attrs):
    # quoted values may hold '>': stock's <div t-if="record.count_picking_backorders.raw_value > 0" name="...">
    for el in re.finditer(rf"""<{re.escape(tag)}\b((?:[^>"']|"[^"]*"|'[^']*')*)>""", text) if tag != "*" else []:
        found = dict((k, _norm(v)) for k, v in re.findall(r"([\w-]+)\s*=\s*['\"]([^'\"]*)['\"]", el.group(1)))
        if all(found.get(k) == _norm(v) for k, v in attrs):
            return True
    # an ancestor may rename the element: <attribute name="name">action_x</attribute> (sale_project's wizard button)
    return tag != "*" and re.search(rf"<{re.escape(tag)}\b", text) is not None and all(
        re.search(rf'<attribute\s+name=["\']{re.escape(k)}["\']\s*>\s*{re.escape(v)}\s*</attribute>', text) for k, v in attrs)


def check_inherit_locators(ix, path, lines, added, moddir):
    """<xpath expr="//field[@name='date_deadline']" position="after"> on a parent that has no such field: the install
    fails ('Element ... cannot be located in parent view'). Only simple anchors are judged (tag + @attr='value')."""
    if "/tests/" in os.path.abspath(moddir):
        return []          # a fixture module of another module's tests, broken on purpose (base test_install_fail)
    text, out = "\n".join(lines), []
    # a commented-out anchor installs nothing (sales_team's crm_team_member_views.xml); keep the line numbers
    text = re.sub(r"<!--.*?-->", lambda m: re.sub(r"[^\n]", " ", m.group(0)), text, flags=re.S)
    mod = os.path.basename(moddir)
    for rec in re.finditer(r'<record\b[^>]*model="ir\.ui\.view"[^>]*>(.*?)</record>', text, re.S):
        body = rec.group(1)
        inh = re.search(r'name="inherit_id"\s+ref="([\w.]+)"', body)
        if not inh:
            continue
        parent = inh.group(1) if "." in inh.group(1) else f"{mod}.{inh.group(1)}"
        start = text[:rec.start()].count("\n") + 1
        ptext = None
        for off, line in enumerate(body.split("\n")):
            ln = start + text[rec.start():rec.start(1)].count("\n") + off
            if ln not in added or 'position="' not in line or "<attribute" in line:
                continue
            x = re.search(r'<xpath\b[^>]*\bexpr="([^"]+)"', line)
            if x:
                last = re.search(r"(?:^|/)([\w*]+)((?:\[[^\]]+\])*)$", x.group(1).strip())
                if not last or last.group(1) in ("*", "..", "."):
                    continue
                preds = re.findall(r"\[([^\]]+)\]", last.group(2))
                attrs = [re.fullmatch(r"\s*@([\w-]+)\s*=\s*['\"]([^'\"]+)['\"]\s*", p) for p in preds]
                if any(a is None for a in attrs):
                    continue                          # hasclass(), positions, contains(): not judged
                tag, attrs = last.group(1), [a.groups() for a in attrs]
            else:
                m = re.search(r'<(\w+)\b([^>]*)\bposition="', line)
                if not m or m.group(1) in ("xpath", "data", "attribute"):
                    continue
                key = re.search(r'(?<![\w-])(name|id)="([^"]+)"', line)      # not t-name=
                if not key:
                    continue
                tag, attrs = m.group(1), [key.groups()]
            if ptext is None:                         # + this view's own body: it may anchor on what it added above
                # (the elements it ADDS: its own anchors, `<filter name="reconciled" position="after">`, matched themselves
                # and a filter 20 removed passed)
                rid = re.search(r'\bid="([\w.]+)"', rec.group(0)[:rec.start(1) - rec.start()])
                skip = (rid.group(1) if "." in rid.group(1) else f"{mod}.{rid.group(1)}") if rid else None
                ptext = _view_texts(ix, moddir, parent, skip=skip) or ""
            # what the view added ABOVE this anchor, re-read at each anchor: base_vat adds <div name="vat_vies_container"/>
            # in its first xpath and fills it in the second (res_partner_views.xml)
            own = re.sub(r'<\w+\b[^>]*\bposition="[^"]*"[^>]*>', "", "\n".join(body.split("\n")[:off]))
            ptext_own = (ptext + "\n" + own) if ptext else ""
            if ptext_own and not _has_element(ptext_own, tag, attrs):
                what = f"<{tag}{''.join(f' {k}=\"{v}\"' for k, v in attrs)}>"
                if _has_element(_view_texts(ix, moddir, parent, any_module=True, skip=skip) or "", tag, attrs):
                    out.append((ln, "WARN", "view-inherit", f"{what} exists only in a view of a module this one does not "
                                f"depend on (extending {parent}): add that module to depends, or the install fails "
                                "whenever it is not installed"))
                    continue
                out.append((ln, "ERROR", "view-inherit", f"{parent} has no {what} (nor do the installed views extending it): "
                            "the install fails ('cannot be located in parent view'). Anchor on an element that view has "
                            f"(odoo-agent show {parent})"))
            elif ptext_own and (late := _late_adder(ix, parent, body, tag, attrs)):
                what = f"<{tag}{''.join(f' {k}=\"{v}\"' for k, v in attrs)}>"
                out.append((ln, "ERROR", "view-inherit", f"{what} is not in {parent} itself: {late[0]} adds it, with "
                            f"priority {late[1]}, and views extending the same parent are applied in priority order, "
                            f"so it is not there yet for this view (priority {late[2]}): the install fails ('cannot be "
                            f"located in parent view'). Set inherit_id to {late[0]}"))
    return out


# ── a data file refers to a record of its own module that is loaded LATER (or never) ──
DEF_ID = re.compile(r"<(?:record|template|menuitem|report|act_window)\b[^>]*?\bid=[\"']([\w.]+)[\"']", re.S)
XML_REF = re.compile(r"%\(([\w.]+)\)d|(?<![\w-])ref=[\"']([\w.]+)[\"']|(?<![\w-])eval=\"([^\"]*\bref\([^\"]*)\""
                     r"|<menuitem\b([^>]*)|\bgroups=[\"']([\w.,!\s]+)[\"']")


def _file_ids(text, csv_file):
    """{xml id: line} a data file defines: the FIRST definition (a later <record> with the same id only updates it;
    odoo20 sale_demo.xml:574 re-declares sale_order_9 of :239, a false load-order ERROR on :252)."""
    if not csv_file:
        out = {}
        for m in DEF_ID.finditer(text):
            out.setdefault(m.group(1), text.count("\n", 0, m.start()) + 1)
        # <function model="ir.model.data" name="_update_xmlids"> with {'xml_id': 'stock.stock_location_stock', ...}
        # creates the id too (stock_data.xml 20, for the warehouse's locations)
        for m in re.finditer(r"""['"]xml_id['"]\s*:\s*['"]([\w.]+)['"]""", text):
            out.setdefault(m.group(1), text.count("\n", 0, m.start()) + 1)
        return out
    import csv as _csv
    rows = list(_csv.reader(text.splitlines()))
    if not rows or "id" not in rows[0]:
        return {}
    col = rows[0].index("id")
    return {r[col]: i for i, r in enumerate(rows[1:], 2) if len(r) > col and r[col]}


def check_load_order(path, lines, added, moddir, vfs):
    """<button name="%(action_report_x)d"> in views/x.xml while report/x.xml comes later in the manifest:
    'External ID not found' and the install stops (the record does not exist yet when this file loads)."""
    mod = os.path.basename(moddir)
    man_path = os.path.join(moddir, "__manifest__.py")
    try:
        man = ast.literal_eval("\n".join(vfs[man_path]) if man_path in vfs else open(man_path, encoding="utf-8").read())
    except (OSError, ValueError, SyntaxError):
        return []
    files = list(man.get("data") or []) + list(man.get("demo") or [])
    rel = os.path.relpath(path, moddir)
    if rel not in files:
        return []
    pos, defs, unwritten, calls = files.index(rel), {}, [], {}
    for i, f in enumerate(files):
        p = os.path.join(moddir, f)
        if p == path:
            text = "\n".join(lines)
        elif p in vfs:
            text = "\n".join(vfs[p])
        elif os.path.isfile(p):
            text = open(p, encoding="utf-8", errors="ignore").read()
        else:
            unwritten.append(f)                          # listed, not written yet (it may define the id)
            continue
        for xid, ln in _file_ids(text, f.endswith(".csv")).items():
            defs.setdefault(xid.split(".", 1)[1] if xid.startswith(mod + ".") else xid, (i, ln, f))
        if not f.endswith(".csv"):
            for fm in re.finditer(r"<function\b[^>]*?\bname=[\"'](\w+)[\"']", text):
                calls.setdefault(fm.group(1), (i, text.count("\n", 0, fm.start()) + 1, f))
            # <function model="ir.model.data" name="_update_xmlids"> in the file itself: its ids exist from there on,
            # often built in the eval (sale_renting rental_demo.xml: f'sale_renting.{xmlid}' for xmlid in [...]):
            # every quoted name inside it counts
            for fm in re.finditer(r"<function\b[^>]*?\bname=[\"']_update_xmlids[\"'].*?</function>", text, re.S):
                for x in re.findall(r"['\"]([\w.]+)['\"]", fm.group(0)):
                    defs.setdefault(x.split(".", 1)[1] if x.startswith(mod + ".") else x,
                                    (i, text.count("\n", 0, fm.start()) + 1, f))
    # a python method a data file calls as <function> may create ids with ir.model.data._update_xmlids: the ids
    # exist from that <function> on
    for p in sorted({os.path.join(d, x) for d, _s, fs in os.walk(moddir) for x in fs if x.endswith(".py")}
                    | {x for x in vfs if x.endswith(".py") and x.startswith(moddir + os.sep)}) if calls else ():
        try:
            tree = ast.parse("\n".join(vfs[p]) if p in vfs else open(p, encoding="utf-8").read())
        except (OSError, SyntaxError, ValueError):
            continue
        for fn in ast.walk(tree):
            if isinstance(fn, ast.FunctionDef) and fn.name in calls and any(
                    isinstance(c, ast.Call) and getattr(c.func, "attr", "") == "_update_xmlids" for c in ast.walk(fn)):
                for c in ast.walk(fn):
                    if isinstance(c, ast.Constant) and isinstance(c.value, str) and c.value.startswith(mod + "."):
                        defs.setdefault(c.value.split(".", 1)[1], calls[fn.name])
    refs = []                                           # (line, xml id)
    gcells = set()                                      # (line, xml id) of an access csv's group column
    if path.endswith(".csv"):
        import csv as _csv
        rows = list(_csv.reader(lines))
        cols = [i for i, h in enumerate(rows[0] if rows else []) if h.endswith((":id", "/id"))]
        # a many2many cell lists several ids: 'a,b' (base/models/ir_fields.py splits the cell on commas)
        refs = [(n, x.strip()) for n, r in enumerate(rows[1:], 2) for c in cols if n in added and len(r) > c
                for x in r[c].split(",") if x.strip()]
        gcells = {(n, x.strip()) for n, r in enumerate(rows[1:], 2) for c in cols
                  if rows[0][c].startswith("group") and len(r) > c for x in r[c].split(",")}
    else:
        text = "\n".join(lines)
        # (the <template groups="..."> tag itself sets the view's groups at load: not in the span)
        qweb = [t.span(1) for t in re.finditer(r"<template\b[^>]*>(.*?)</template>", text, re.S)]
        for m in XML_REF.finditer(text):
            ln = text.count("\n", 0, m.start()) + 1
            if ln not in added:
                continue
            if m.group(5):
                # groups= inside a QWeb <template> is read when the page renders, not when the file loads (the view
                # check skips qweb views: base ir_ui_view.py _check_xml): website_blog_components.xml
                if any(a <= m.start() < b for a, b in qweb):
                    continue
                refs += [(ln, g.strip().lstrip("!")) for g in m.group(5).split(",") if g.strip()]
            elif m.group(3):                             # eval="[(4, ref('a')), (4, ref('b'))]": load time
                tag = re.match(r"<(\w+)", text[text.rfind("<", 0, m.start()):])
                if tag and tag.group(1) in ("value", "function"):
                    continue                             # a function call's arguments (may create the ids itself)
                # obj().ref('x') of a <field model="account.chart.template"> is a chart template id, not an xml id
                refs += [(ln, x) for x in re.findall(r"(?<![.\w])ref\(\s*['\"]([\w.]+)['\"]", m.group(3))]
            elif m.group(4) is not None:                 # <menuitem parent="..." action="...">
                refs += [(ln, x) for x in re.findall(r"\b(?:parent|action)=[\"']([\w.]+)[\"']", m.group(4))]
                g = re.search(r"\bgroups=[\"']([\w.,!\s]+)[\"']", m.group(4))
                refs += [(ln, x.strip().lstrip("!")) for x in (g.group(1).split(",") if g else []) if x.strip()]
            else:
                # ref= on a tag of a view arch (<button ref="...">) is a plain attribute, not an xml id Odoo resolves
                tag = re.match(r"<(\w+)", text[text.rfind("<", 0, m.start()):]) if m.group(2) else None
                if tag and tag.group(1) not in ("field", "value", "record", "menuitem", "function", "act_window",
                                                "report", "template", "delete", "include"):
                    continue
                refs.append((ln, next(g for g in m.groups() if g)))
    if mod == "base":
        # base_data.sql inserts its first ids (main_company, user_root, group_user ...) before any XML, and
        # modules/db.py create_categories makes every module_category_* from the manifests
        sql = os.path.join(moddir, "data", "base_data.sql")
        for x in re.findall(r"insert into ir_model_data \(name, module[^)]*\) VALUES \('(\w+)', 'base'",
                            open(sql, encoding="utf-8").read() if os.path.isfile(sql) else ""):
            defs[x] = (-1, 0, "data/base_data.sql")
    out, seen = [], set()
    for ln, xid in refs:
        if "." in xid:
            owner, local = xid.split(".", 1)
            if owner != mod:
                continue
        else:
            local = xid
        if local.startswith(("model_", "field_", "selection__")) or (ln, local) in seen \
                or (mod == "base" and local.startswith("module_category_")):
            continue                                     # created from the Python models before any data file
        seen.add((ln, local))
        if local not in defs:
            # a record of an _inherits model also creates its parent's id, <id>_<parent model with _>
            # (product_x_product_template, ir_cron_x_ir_actions_server): odoo20 mrp/data/mrp_demo.xml:139 and
            # stock/views/stock_rule_views.xml:119 gave false ERRORs
            local = max((x for x in defs if local.startswith(x + "_") and "_" in local[len(x) + 1:]), key=len, default=local)
        unlisted = _unlisted_def(moddir, files, local, vfs) if local not in defs and not unwritten else None
        if local not in defs and unwritten:
            from .own_module import PENDING
            out.append((ln, "ERROR", "load-order", f"{xid!r} is not defined yet: {PENDING} ({', '.join(unwritten[:3])} "
                        "still to write); a missing id stops the install ('External ID not found')"))
        elif unlisted:
            # written in a file the manifest does not list yet: the manifest entry is often the next edit (a note while
            # the module is being written, still an ERROR in a full odoo-check)
            from .own_module import PENDING
            out.append((ln, "ERROR", "load-order", f"{xid!r} is defined in {unlisted}, which the manifest does not list: "
                        f"{PENDING} for the install ('External ID not found' stops it). Add {unlisted} to the manifest "
                        f"data list before {rel}" + _group_cell_fix(mod, local, rel, defs, unlisted, (ln, xid) in gcells)))
        elif local not in defs:
            out.append((ln, "ERROR", "load-order", f"{xid!r} is defined in none of {mod}'s manifest data files: 'External ID "
                        "not found' and the install stops. Define it, add its file to the manifest, or fix the id"
                        + _group_cell_fix(mod, local, rel, defs, None, (ln, xid) in gcells)))
        else:
            i, dl, f = defs[local]
            if i > pos or (i == pos and dl > ln):
                where = f"later in this file (line {dl})" if i == pos else f"in {f}, which the manifest loads AFTER {rel}"
                out.append((ln, "ERROR", "load-order", f"{xid!r} is defined {where}: when this line loads the record does "
                            "not exist yet ('External ID not found', the install stops). Move "
                            f"{'the definition above' if i == pos else f + ' before ' + rel + ' in the manifest data list'}"
                            + _group_cell_fix(mod, local, rel, defs, f, (ln, xid) in gcells and i != pos)))
    return out


def _unlisted_def(moddir, files, local, vfs):
    """The module's .xml / .csv file (not in the manifest lists) that defines id `local`, or None."""
    for p in sorted(set(vfs) | {os.path.join(d, f) for d, _s, fs in os.walk(moddir) for f in fs}):
        rel = os.path.relpath(p, moddir)
        if not p.startswith(moddir + os.sep) or rel in files or not p.endswith((".xml", ".csv")) \
                or rel.split(os.sep)[0] in ("static", "tests", "i18n") \
                or rel.startswith(os.path.join("data", "template", "")):   # account.chart.template loads these by name
            continue
        try:
            text = "\n".join(vfs[p]) if p in vfs else open(p, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        if any((x.split(".", 1)[1] if x.startswith(os.path.basename(moddir) + ".") else x) == local
               for x in _file_ids(text, p.endswith(".csv"))):
            return rel
    return None


# ── 20's ir.access.csv written in the 17-19 format (perm_read ... columns) in every build: the message carries the
# same rows converted (perm_* -> operation, model_x_y -> x.y), so one edit of the file fixes it ──
def access_rows_hint(src, path, lines, most=15):
    from .cmd_access import converted_rows, old_format
    from .cmd_skeleton import access_csv
    text = "\n".join(lines)
    if not old_format(text):
        return ""
    moddir = os.path.dirname(os.path.abspath(path))
    while moddir != "/" and not os.path.isfile(os.path.join(moddir, "__manifest__.py")):
        moddir = os.path.dirname(moddir)
    rows = access_csv(src, converted_rows(text, moddir))[1].strip().split("\n")
    more = len(rows) - 1 - most
    return ("replace the whole file with these lines (the same grants in this version's columns: one line per "
            "`...`): " + " ".join(f"`{r}`" for r in rows[:most + 1])
            + (f" and {more} more rows: odoo-agent access {os.path.relpath(moddir)} --write writes them all"
               if more > 0 else f" (or: odoo-agent access {os.path.relpath(moddir)} --write)"))


# ── load-order: the access csv's group cell spelled out (flagged again and again, the model did not see what to write) ──
def _group_cell_fix(mod, local, rel, defs, groups_file, is_group):
    """The corrected group cell of an access csv row and the manifest order it needs; '' for any other reference."""
    if not is_group:
        return ""
    own = sorted(f"{mod}.{x}" for x in defs if x.startswith("group_") and "." not in x)
    cell = f"{mod}.{local}" if local in defs or groups_file or not own else f"one of your groups ({', '.join(own[:4])})"
    where = f"'{groups_file}'" if groups_file else f"the security xml that defines <record id=\"{local}\" model=\"res.groups\">"
    return (f". Write the cell as {cell} or a core group such as base.group_user, and list {where} ABOVE '{rel}' in "
            "the manifest 'data' list: a group defined in the module's own xml must load before the csv")


# ── ir.rule on 20: the row that replaces it, not a pointer to the upgrade script (builds read the 788-line script
# for 25 s to 1.5 min each time). As odoo/upgrade_code/19.4-00-ir-access.py converts it: a rule's domain goes on an
# ir.access row of its group with the operations it restricts; a rule with no group is a row with no group ──

def rule_access_rows(xml, own_models=()):
    """Every <record model="ir.rule"> of `xml` -> the ir.access.csv lines that replace it, as one hint sentence."""
    import csv
    import io
    names = {"model_" + m.replace(".", "_"): m for m in own_models}
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    for tag, body in re.findall(r'(<record\b[^>]*\bmodel="ir\.rule"[^>]*>)(.*?)</record>', xml, re.S):
        rid = (re.search(r'\bid="([^"]+)"', tag) or [None, "rule"])[1]
        ref = (re.search(r'name="model_id"[^>]*\bref="([\w.]+)"', body) or [None, ""])[1].rsplit(".", 1)[-1]
        model = names.get(ref) or ref[len("model_"):].replace("_", ".")
        if not model:
            continue
        dom = re.search(r'name="domain_force"[^>]*\beval="([^"]*)"', body) or \
            re.search(r'name="domain_force"[^>]*>(.*?)</field>', body, re.S)
        dom = " ".join((dom[1] if dom else "").replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">").split())
        groups = re.findall(r"ref\(['\"]([\w.]+)['\"]\)", (re.search(r'name="groups"[^>]*\beval="([^"]*)"', body) or [None, ""])[1])
        ops = "".join(c for c, k in (("c", "create"), ("r", "read"), ("u", "write"), ("d", "unlink"))
                      if not re.search(rf'name="perm_{k}"[^>]*\beval="(False|0)"', body))
        for g in groups or [""]:
            w.writerow([rid.rsplit(".", 1)[-1] + (f"_{g.rsplit('.', 1)[-1]}" if len(groups) > 1 else ""), rid.rsplit(".", 1)[-1].replace("_", " "), model, g, ops, dom])
    rows = buf.getvalue().strip()
    return (" On this version a record rule is a row of security/ir.access.csv (id,name,model_id,group_id/id,operation,domain); "
            f"these rows replace the ir.rule records of this file: {rows.replace(chr(10), ' | ')} (a row with no group "
            "applies to everyone, like a global rule; on a group's row the domain limits that group's operations)") if rows else ""


# ── xml ids of other modules that do not exist: ref="m.x", eval="...ref('m.x')...", %(m.x)d, groups="m.x". Nothing
# checked them: a build's group implied repair.group_repair_user (no such id on 19) and learned it from a test run
# ('External ID not found', the install stops). The index first, then the module's own XML / CSV files (the index
# holds neither base's records nor CSV rows); ids Odoo makes itself (model_x, field_x, module_x) are not in files ──
XMLID_REF = re.compile(r"""\bref=["']([a-z]\w*)\.(\w+)["']|\bref\(\s*["']([a-z]\w*)\.(\w+)["']|%\(([a-z]\w*)\.(\w+)\)d""")
GROUPS_ATTR = re.compile(r"""\bgroups=["']([^"']+)["']""")
MADE = re.compile(r"^(model_|field_|module_|selection__)|_product_(product|template)$")   # + product's variant ids


@functools.lru_cache(maxsize=4096)
def _defined_in_files(path, xid):
    """A definition, not a mention: id="x" in XML (record, menuitem, template...), x as the first CSV column."""
    mod = os.path.basename(path)
    r = subprocess.run(["grep", "-rlE", "--include=*.xml", "--include=*.csv", "-e",
                        rf"""\bid=[\"']({mod}\.)?{xid}[\"']|^"?({mod}\.)?{xid}"?,|[\"']{mod}\.{xid}[\"']""", path], capture_output=True, text=True)
    if r.stdout.strip():
        return True
    # ids the module makes in Python (stock's warehouse locations, event types): the name appears in its code
    r = subprocess.run(["grep", "-rlP", "--include=*.py", "--exclude-dir=tests", "-e", rf"(?<![\w.]){xid}(?!\w)", path],
                       capture_output=True, text=True)
    if r.stdout.strip():
        return True
    # or built from a prefix in its code: 'unspsc_code_' || code, 'res_city_mx_' || state (product_unspsc, l10n_mx hooks)
    pre = [xid[:i + 1] for i, c in enumerate(xid) if c == "_" and i >= 5]
    r = subprocess.run(["grep", "-rlE", "--include=*.py", "--exclude-dir=tests", "-e", "[\"'](" + "|".join(map(re.escape, pre)) + ")[\"']", path],
                       capture_output=True, text=True) if pre else r
    return bool(r.stdout.strip())


def check_foreign_xmlids(ix, lines, added, mod):
    out = []
    for ln in sorted(added):
        text = lines[ln - 1] if 0 < ln <= len(lines) else ""
        # ref('m.x', False): a soft reference the code means to survive a missing id
        refs = [tuple(g for g in m.groups() if g) for m in XMLID_REF.finditer(text)
                if not re.match(r"\s*,\s*(False\b|raise_if_not_found\s*=\s*False)", text[m.end():])]
        refs += [tuple(g.strip().lstrip("!").split(".", 1)) for m in GROUPS_ATTR.finditer(text) for g in m.group(1).split(",")
                 if "." in g]
        for other, xid in dict.fromkeys(refs):
            if other == mod or MADE.search(xid):
                continue
            path = (ix.q("select path from modules where name = ?", (other,)) or [(None,)])[0][0]
            if not path or ix.q("select 1 from records where xid = ? limit 1", (f"{other}.{xid}",)) or _defined_in_files(path, xid):
                continue
            near = sorted({r[0] for r in ix.q("select xid from records where xid like ? limit 20", (f"%.{xid}",))})[:3]
            out.append((ln, "ERROR", "xmlid", f"{other}.{xid} does not exist in this Odoo: no record of {other} has the id "
                        f"{xid!r}, so loading this line stops the install ('External ID not found')"
                        + (f". The id is {', '.join(near)}" if near else ". Look it up: odoo_show / odoo-agent show")))
    return out


# ── an anchor added by a sibling view applied AFTER this one: a settings view inherited base's form and anchored on
# //app[@name='account'], which account's view (priority 40) adds; views extending one parent are applied in priority
# order, so at default 16 the node did not exist yet and the install failed. odoo_show had shown the node in the combined
# view, so the agent saw it "there" ──
def _priority(text):
    m = re.search(r'name="priority"[^>]*?(?:\beval="(\d+)"[^>]*/?>|>\s*(\d+)\s*<)', text)
    return int(m.group(1) or m.group(2)) if m else 16


def _late_adder(ix, parent, body, tag, attrs):
    """(sibling xid, its priority, this view's priority) when only views extending `parent` with a higher priority than
    this one add the anchor, else None."""
    def text_of(xid):
        return "".join("".join(open(f, encoding="utf-8", errors="ignore").readlines()[a - 1:b])
                       for (f, a, b) in ix.q("select file, line, end from records where xid=?", [xid]))
    own = text_of(parent)
    if not own or _has_element(own, tag, attrs) or _has_element(body, tag, attrs):
        return None
    # a primary view starts from the parent's whole result, every extension of it already applied
    if re.search(r'<field\s+name="mode"\s*>\s*primary\s*<', body):
        return None
    # the views `parent` itself extends are applied before it (sale.product_template_form_view extends product's form,
    # which has product_tooltip): an anchor there is in place for every view extending `parent`
    up, hops = parent, 0
    while hops < 10 and (up := next((r for (r,) in ix.q("select inherit from records where xid=? and inherit is not null",
                                                       [up])), None)):
        if _has_element(text_of(up), tag, attrs):
            return None
        hops += 1
    mine = _priority(body)
    have = [(x, _priority(t)) for (x,) in ix.q("select xid from records where inherit=?", [parent])
            for t in [text_of(x)] if _has_element(t, tag, attrs)]
    if not have or any(p <= mine for _x, p in have):
        return None
    x, p = min(have, key=lambda h: h[1])
    return x, p, mine

