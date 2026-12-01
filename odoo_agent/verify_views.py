"""View checks against THIS version: the RelaxNG view schema (lxml or a stdlib fallback) and QWeb directives\nallowed per view type."""
import ast
import difflib
import functools
import json
import os
import re
import subprocess
import sys

from .cmd_where import all_member_names, chain_models, member_hits, own_classes
from .verify_module import _model_at  # noqa: F401


RNG_SCRIPT = r"""
import json, os, sys
from lxml import etree
rng_dir, path = sys.argv[1], sys.argv[2]
cache, out = {}, []
root = etree.fromstring(sys.stdin.read().encode())
for rec in root.iter('record'):
    if rec.get('model') != 'ir.ui.view' or rec.find("field[@name='inherit_id']") is not None:
        continue
    arch = rec.find("field[@name='arch']")
    kids = [k for k in arch if isinstance(k.tag, str)] if arch is not None else []
    if not kids:
        continue
    tag = kids[0].tag
    rng = os.path.join(rng_dir, tag + '_view.rng')
    if not os.path.exists(rng):
        continue
    if tag not in cache:
        cache[tag] = etree.RelaxNG(etree.parse(rng))
    if not cache[tag].validate(kids[0]):
        errs = [(e.line or kids[0].sourceline, e.message) for e in cache[tag].error_log]
        sharp = [e for e in errs if e[1].startswith(('Invalid attribute', 'Did not expect', 'Element ') ) and 'extra content' not in e[1]]
        out += [list(e) + [tag] for e in (sharp or errs[-1:])][:3]
print(json.dumps(out))
"""


def _lxml_python(ix):
    if os.environ.get("ODOO_AGENT_NO_LXML"):
        return None                                # tests: the stdlib fallback (what a snap such as agy gets)
    try:
        import lxml  # noqa: F401
        return sys.executable
    except ImportError:
        pass
    for p in ("/usr/bin/python3", os.path.join(ix.src, "venv", "bin", "python"), os.path.join(ix.src, ".venv", "bin", "python")):
        if os.path.exists(p) and subprocess.run([p, "-c", "import lxml"], capture_output=True).returncode == 0:
            return p
    return None


@functools.lru_cache(maxsize=None)
def _rng_attrs(rng_dir, vtype):
    """{element: allowed attribute names} from <vtype>_view.rng and the files it includes, stdlib only (no lxml):
    an element's attributes are those reachable through refs without entering a child element. Union over every
    definition of the same element name, so it can only be more permissive than the real schema."""
    import xml.etree.ElementTree as ET
    ns = "{http://relaxng.org/ns/structure/1.0}"
    defines, elements, seen = {}, {}, set()

    def load(name, own=()):
        """A define in the including file overrides the included one of the same name (RelaxNG include)."""
        f = os.path.join(rng_dir, name)
        if f in seen or not os.path.exists(f):
            return
        seen.add(f)
        root = ET.parse(f).getroot()
        mine = {d.get("name") for d in root.iter(ns + "define")}
        for d in root.iter(ns + "define"):
            if d.get("name") not in own:
                defines.setdefault(d.get("name"), []).append(d)
        for inc in root.iter(ns + "include"):
            load(inc.get("href"), set(own) | mine)
    load(f"{vtype}_view.rng")
    if not defines:
        return None

    def attrs(node, stack=()):
        out, any_attr = set(), False
        for k in node:
            if k.tag == ns + "attribute":
                out.add(k.get("name"))
                any_attr |= k.get("name") is None          # <attribute><anyName/></attribute>: anything goes
            elif k.tag == ns + "ref" and k.get("name") not in stack:
                for d in defines.get(k.get("name"), []):
                    a, w = attrs(d, stack + (k.get("name"),))
                    out |= a
                    any_attr |= w
            elif k.tag != ns + "element":
                a, w = attrs(k, stack)
                out |= a
                any_attr |= w
        return out, any_attr
    for ds in defines.values():
        for d in ds:
            for el in d.iter(ns + "element"):
                if el.get("name"):
                    a, w = attrs(el)
                    prev = elements.get(el.get("name"), (set(), False))
                    elements[el.get("name")] = (prev[0] | a, prev[1] or w)
    return elements


def _schema_by_attrs(ix, rng_dir, lines, added):
    """Fallback when no Python with lxml is around (e.g. inside a snap): unknown attributes per element."""
    from .verify import _tree, _walk
    tree = _tree(lines)
    out = []
    for rec in (n for n in _walk(tree or {"kids": []}) if n.get("tag") == "record" and n["attrs"].get("model") == "ir.ui.view"):
        fields = {k["attrs"].get("name"): k for k in rec["kids"] if k["tag"] == "field"}
        arch = fields.get("arch")
        if not arch or not arch["kids"] or "inherit_id" in fields:
            continue
        root = arch["kids"][0]
        allowed = _rng_attrs(rng_dir, root["tag"])
        if not allowed:
            continue
        for node in _walk(root):
            ok, anything = allowed.get(node["tag"], (None, True))
            if ok is None or anything or node["line"] not in added:
                continue
            for attr in node["attrs"]:
                if attr not in ok and not attr.startswith(("t-", "data-")):
                    out.append([node["line"], f"Invalid attribute {attr} for element {node['tag']}", root["tag"]])
    return out


@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo      # per edit = a new process (speed)
def _core_attr_pairs(src, vtype):
    """(element, attribute) pairs that core views of THIS view type use (a group string= in a form says nothing
    about a group in a search view)."""
    from .verify import _tree, _walk
    r = subprocess.run(["grep", "-rlsE", "--include=*.xml", f"<{vtype}[ >]", os.path.join(src, "addons")],
                       capture_output=True, text=True)
    pairs = set()
    for f in r.stdout.split():
        tree = _tree(open(f, encoding="utf-8", errors="ignore").read().split("\n"))
        for node in _walk(tree or {"kids": []}):
            if node.get("tag") == vtype:
                for sub in _walk(node):
                    pairs.update((sub["tag"], a) for a in sub["attrs"])
    return frozenset(pairs)


def _core_uses(ix, msg, vtype=None):
    """An attribute that core views of this checkout use on that element (in a view of the same type) is accepted
    at runtime: the schema files lag behind the code sometimes."""
    m = re.match(r"Invalid attribute (\S+) for element (\S+)", msg)
    if not m:
        return False
    if vtype:
        return (m.group(2), m.group(1)) in _core_attr_pairs(ix.src, vtype)
    return subprocess.run(["grep", "-rqsE", "--include=*.xml", rf"<{m.group(2)}\b[^>]*\b{m.group(1)}=",
                           os.path.join(ix.src, "addons")]).returncode == 0


def _allowed_hint(rng_dir, vt, elem):
    allowed = (_rng_attrs(rng_dir, vt) or {}).get(elem, (set(), False))[0]
    return f"; a <{elem}> in a {vt} view takes: {', '.join(sorted(allowed)) or 'no attributes at all'}"


def check_view_schema(ix, path, lines, added):
    rng_dir = os.path.join(ix.src, "odoo", "addons", "base", "rng")
    if not os.path.isdir(rng_dir) or "ir.ui.view" not in "\n".join(lines):
        return []
    # every unknown attribute at once (a validator reports one at a time: fixing one revealed the next, then crashed)
    out, seen = [], set()
    for ln, msg, vt in _schema_by_attrs(ix, rng_dir, lines, added):
        if _core_uses(ix, msg, vt):
            continue
        elem = msg.rsplit(" ", 1)[-1]
        seen.add((ln, msg))
        out.append((ln, "ERROR", "view-schema", f"this Odoo version's view schema rejects it: {msg} (install fails with "
                    f"'Invalid XML'): remove that attribute{_allowed_hint(rng_dir, vt, elem)}"))
    py = _lxml_python(ix)
    if not py:
        return out
    r = subprocess.run([py, "-c", RNG_SCRIPT, rng_dir, path], input="\n".join(lines), capture_output=True, text=True)
    try:
        errs = json.loads(r.stdout or "[]")
    except ValueError:
        return []
    errs = [(ln, msg) for ln, msg, vt in errs if not _core_uses(ix, msg, vt) and (ln, msg) not in seen
            and not (msg.startswith("Invalid attribute") and any(s[0] == ln for s in seen))]
    return out + [(ln, "ERROR", "view-schema", f"this Odoo version's view schema rejects it: {msg} (install fails with "
             "'Invalid XML'; compare with a core view of the same type: odoo-agent show <xml_id>)")
            for ln, msg in errs if ln in added or not added]


@__import__('odoo_agent.disk_cache', fromlist=['x']).checkout_memo      # per edit = a new process (speed)
def _owl_rules(src):
    """(view types whose arch is a qweb template, directives allowed there) from THIS version's ir_ui_view.py."""
    try:
        text = open(os.path.join(src, "odoo", "addons", "base", "models", "ir_ui_view.py"), encoding="utf-8").read()
    except OSError:
        return None
    qweb = re.search(r"def _is_qweb_based_view\(self, view_type\):\s*return (.+)", text)
    body = re.search(r"def _validate_qweb_directive.*?allowed_directives = (\[.*?\])(.*?)if \(not next", text, re.S)
    if not qweb or not body:
        return None
    types = set(re.findall(r"['\"](\w+)['\"]", qweb.group(1)))    # 17 writes ("kanban", "gantt"), 18+ single quotes
    # modules extend it (mail: activity, web_hierarchy: hierarchy, web_gantt: gantt ...): every override counts
    r = subprocess.run(["grep", "-rh", "-A3", "--include=ir_ui_view.py", "def _is_qweb_based_view", src],
                       capture_output=True, text=True)
    types |= set(re.findall(r"view_type == ['\"](\w+)['\"]", r.stdout))
    # t-att-class / t-attf-class take the class branch of _validate_attributes before its t-* branch: any view
    cls = re.search(r"for attr, expr in node\.items\(\):\s*if attr in \(([^)]*)\)", text)
    anywhere = re.findall(r"['\"](t-[\w-]+)['\"]", cls.group(1)) if cls else []
    return types, re.findall(r"\"(t-[^\"]+)\"", body.group(1) + body.group(2)), anywhere


def check_owl_directives(ix, lines, added):
    """`t-att-href` in a form / list arch: Odoo refuses owl directives outside qweb-based views (kanban ...)."""
    from .verify import _tree, _walk
    rules = _owl_rules(ix.src)
    tree = _tree(lines) if rules else None
    if not tree:
        return []
    qweb_types, allowed, anywhere = rules
    always = [d for d in allowed if d == "t-translation"] + [re.escape(a) + "$" for a in anywhere]
    out = []
    for rec in (n for n in _walk(tree) if n["tag"] == "record" and n["attrs"].get("model") == "ir.ui.view"):
        fields = {k["attrs"].get("name"): k for k in rec["kids"] if k["tag"] == "field"}
        arch = fields.get("arch")
        if not arch or not arch["kids"]:
            continue
        vtype = arch["kids"][0]["tag"]
        if "inherit_id" in fields:
            ref = fields["inherit_id"]["attrs"].get("ref", "")
            row = ix.q("select file from records where xid = ? or xid = ? limit 1", (ref, ref.split(".")[-1]))
            parent = _tree(open(row[0][0], encoding="utf-8", errors="ignore").read().split("\n")) if row else None
            vtype, pa = None, None
            for prec in (n for n in _walk(parent or {"tag": "", "attrs": {}, "kids": []}) if n.get("tag") == "record"
                         and n["attrs"].get("id") == ref.split(".")[-1]):
                pa = next((k for k in prec["kids"] if k["tag"] == "field" and k["attrs"].get("name") == "arch"), None)
                vtype = pa["kids"][0]["tag"] if pa and pa["kids"] else None
            if not vtype:
                continue                                       # unknown parent type: do not guess
        views = qweb_types | {"form", "list", "tree", "search", "graph", "pivot"}

        def visit(node, vt, top):                # a sub-view (kanban inside a form's one2many) has its own type
            vt = node["tag"] if node is not top and node["tag"] in views else vt
            yield node, vt
            for k in node["kids"]:
                yield from visit(k, vt, top)
        if "inherit_id" in fields and pa and pa["kids"]:
            # an extension lands where its xpath points: inside the form's nested <kanban> it is that kanban's
            # template (marketing_automation_sms on the campaign form's activity kanban)
            ptypes = list(visit(pa["kids"][0], vtype, pa["kids"][0]))
            nested = any(t in qweb_types for _n, t in ptypes) and vtype not in qweb_types
            todo = []
            for pos in (k for n in arch["kids"] for k in (n["kids"] if n["tag"] == "data" else [n])):
                anchor = _xpath_anchor(pos)
                got = {t for n, t in ptypes if anchor and _anchor_match(n, anchor)}
                if len(got) == 1:
                    todo.append((pos, got.pop()))
                elif not nested:
                    todo.append((pos, vtype))                  # no sub-view to land in: the parent's type
                # else: the target is not found or ambiguous next to a sub-view: do not guess
            hits = [x for pos, t in todo for x in visit(pos, t, pos)]
        else:
            hits = visit(arch["kids"][0], vtype, arch["kids"][0])
        for node, vt in hits:
            if vt not in views:
                continue                         # an xpath / data wrapper whose view type is unknown: do not guess
            ok = allowed if vt in qweb_types else always
            for attr in node["attrs"]:
                if attr.startswith("t-") and node["line"] in added and not any(re.match(d, attr) for d in ok):
                    out.append((node["line"], "ERROR", "owl-directive", f"{attr} is not allowed in a {vt} view in this Odoo "
                                f"version (only in {', '.join(sorted(qweb_types))} views): install fails with 'Forbidden owl "
                                "directive'. Use a field widget (e.g. widget=\"url\") or a plain attribute instead"))
    return out


def _xpath_anchor(pos):
    """(tag, attribute, value) of the last step with a predicate of an extension's target: //div[@name='x']/i ->
    ('div', 'name', 'x'); hasclass('c') -> ('div', 'class', 'c'); <field name="x" position=...> -> ('field', 'name', 'x')."""
    if pos["tag"] != "xpath":
        return (pos["tag"], "name", pos["attrs"]["name"]) if pos["attrs"].get("position") and pos["attrs"].get("name") \
            else None
    steps = re.findall(r"([\w*-]+)\[(?:@([\w-]+)\s*=\s*['\"]([^'\"]*)['\"]|hasclass\(\s*['\"]([\w-]+)['\"]\s*\))\]",
                       pos["attrs"].get("expr", ""))
    if not steps:
        return None
    tag, attr, val, cls = steps[-1]
    return (tag, "class", cls) if cls else (tag, attr, val)


def _anchor_match(node, anchor):
    tag, attr, val = anchor
    if tag not in ("*", node["tag"]):
        return False
    return val in node["attrs"].get("class", "").split() if attr == "class" else node["attrs"].get(attr) == val


# ── widget-type: a field widget on a boolean it does not format (its checkbox HTML shows as text) ──
# Every core field formatter returns text except formatBoolean, which returns markup (web/views/fields/formatters.js,
# 17 to 20); a widget made for other types prints formatter(value) with t-esc (badge: t-esc="formattedValue"), so a
# boolean under widget="badge" shows '<div class="o-checkbox ...">' as raw text.
# ponytail: booleans only; other type mismatches are not flagged because 17/18 supportedTypes lists are incomplete
# (core puts statinfo on a many2one, analytic_distribution on a json field). Widen with a core-usage allow list.
def _js_text(f, a, b):
    try:
        return "\n".join(open(f, encoding="utf-8", errors="ignore").read().split("\n")[a - 1:b])
    except OSError:
        return ""


def _supported(ix, body, f, depth=0):
    m = re.search(r"\bsupportedTypes\s*:\s*\[([^\]]*)\]", body)
    if m:
        return set(re.findall(r"""["'](\w+)["']""", m.group(1)))
    for name in re.findall(r"\.\.\.\s*(\w+)", body) if depth < 5 else ():
        rows = sorted(ix.q("select file, line, end from js where kind = 'const' and name = ?", (name,)),
                      key=lambda r: r[0] != f)                    # the object of that name in the same file first
        found = _supported(ix, _js_text(*rows[0]), rows[0][0], depth + 1) if rows else None
        if found is not None:
            return found
    return None


def widget_types(ix, widget, vtype=""):
    """supportedTypes of a field widget as registered in this Odoo (a 'list.x' registration first in a list); None when
    the registration or its object cannot be read."""
    for key in ([f"fields:{vtype}.{widget}"] if vtype else []) + [f"fields:{widget}"]:
        for f, a, b in ix.q("select file, line, end from js where kind = 'registry' and name = ?", (key,)):
            call = _js_text(f, a, b)
            m = re.search(r"""\.add\(\s*["'][\w.]+["']\s*,\s*(\w+)\s*[,)]""", call)
            if not m:
                return _supported(ix, call, f)                   # an inline object: add("x", { ...charField })
            rows = sorted(ix.q("select file, line, end from js where kind = 'const' and name = ?", (m.group(1),)),
                          key=lambda r: r[0] != f)
            return _supported(ix, _js_text(*rows[0]), rows[0][0]) if rows else None
    return None


def widget_type_findings(ix, kind, node, vtype):
    """kind: the field's type (fields.<Kind>), node: the <field> with a widget."""
    widget = node["attrs"].get("widget", "")
    if (kind or "").lower() != "boolean" or not widget:
        return []
    sup = widget_types(ix, widget, "list" if vtype == "tree" else vtype)
    if sup is None or "boolean" in sup:
        return []
    name = node["attrs"].get("name")
    return [(node["line"], "ERROR", "widget-type", f"widget=\"{widget}\" is made for {', '.join(sorted(sup))} fields and "
             f"{name} is a boolean: the page shows the boolean's formatted value, an HTML checkbox, as raw text "
             "('<div class=\"o-checkbox ...\">'). Drop the widget, use boolean_toggle / boolean_icon, or show a "
             "Selection or Char field with the badge")]


# ── a form or list made as a stub and never filled: a build's skeleton views of voice.script (28 fields) still showed
# only `name`, so nothing of the model could be set on screen, and the module counted those requests as built (blind
# features 5 of 10). Only the module's own models with at least STUB_MIN other fields ──
STUB_MIN = 3
STUB_SKIP = {"name", "display_name", "active", "sequence", "company_id", "currency_id", "color"}
STUB_VIEW = re.compile(r"<record\b[^>]*\bmodel=[\"']ir\.ui\.view[\"'][^>]*>(.*?)</record>", re.S)


def _own_model_fields(moddir, vfs):
    """{model: [field names]} of the models this module defines (_name), read from its Python files."""
    out = {}
    for dp, dirs, files in os.walk(moddir):
        dirs[:] = [d for d in dirs if d not in ("tests", "__pycache__") and not d.startswith(".")]
        for f in files:
            if not f.endswith(".py"):
                continue
            p = os.path.join(dp, f)
            try:
                tree = ast.parse(vfs.get(p) if vfs.get(p) is not None else open(p, encoding="utf-8").read())
            except (OSError, SyntaxError, ValueError):
                continue
            for c in (n for n in tree.body if isinstance(n, ast.ClassDef)):
                names, model, inherit = [], None, ""
                for st in c.body:
                    if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
                        t, v = st.targets[0].id, st.value
                        if t == "_name" and isinstance(v, ast.Constant) and isinstance(v.value, str):
                            model = v.value
                        elif t == "_inherit":
                            inherit = ast.dump(v)
                        elif isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute) and \
                                isinstance(v.func.value, ast.Name) and v.func.value.id == "fields" and \
                                not any(k.arg in ("readonly", "compute", "related", "groups") for k in v.keywords):
                            names.append(t)       # a field the user could set (system-set ones: a rename-only form)
                # _name = _inherit = 'res.partner' (account 18) extends core's model, it is not the module's own
                if model and repr(model) not in inherit and f"'{model}'" not in inherit:
                    out.setdefault(model, []).extend(names)
    return out


def _module_views(moddir, vfs, path, text):
    """[(model, kind, shown field names)] of every non-inherited form / list of the module (this file as being written)."""
    out = []
    for dp, dirs, files in os.walk(moddir):
        dirs[:] = [d for d in dirs if d not in ("static", "tests", "__pycache__") and not d.startswith(".")]
        for f in files:
            p = os.path.join(dp, f)
            if not f.endswith(".xml"):
                continue
            try:
                t = text if p == path else vfs.get(p) if vfs.get(p) is not None else open(p, encoding="utf-8").read()
            except OSError:
                continue
            out += [(v[0], v[1], v[2]) for v in _views_in(t)]
    return out


def _views_in(text):
    """[(model, kind, shown, start line, arch line, end line)] of the non-inherited forms / lists in one XML text."""
    out = []
    for m in STUB_VIEW.finditer(text):
        body = m.group(1)
        if re.search(r"name=[\"']inherit_id[\"']", body):
            continue
        model = re.search(r"<field\s+name=[\"']model[\"']\s*>\s*([\w.]+)\s*<", body)
        arch = re.search(r"<field\s+name=[\"']arch[\"'][^>]*>(.*)</field>", body, re.S)
        root = re.match(r"\s*<(form|list|tree)\b", arch.group(1)) if arch else None
        if model and root:
            start = text.count("\n", 0, m.start()) + 1
            out.append((model.group(1), "list" if root.group(1) == "tree" else root.group(1),
                        set(re.findall(r"<field\s+name=[\"'](\w+)[\"']", arch.group(1))),
                        start, start + body[:arch.start()].count("\n"), start + body.count("\n")))
    return out


def check_stub_views(path, lines, added, moddir, vfs):
    """Only when the module has no fuller view of the model: core keeps name-only quick-create forms and picker lists
    beside a full form (project.project, report.paperformat; 6 such views in 660 modules). A list counts as a stub only
    when the model's form is one too (or there is none)."""
    if not path.endswith(".xml") or "/static/" in path:
        return []
    text = "\n".join(lines)
    out, fields, views = [], None, None
    for model, kind, shown, start, line, end in _views_in(text):
        if shown != {"name"} or not any(start <= ln <= end for ln in added):
            continue
        fields = _own_model_fields(moddir, vfs) if fields is None else fields
        more = [f for f in fields.get(model, []) if f not in STUB_SKIP]
        if len(more) < STUB_MIN:
            continue
        views = _module_views(moddir, vfs, path, text) if views is None else views
        fuller = {k for mo, k, sh in views if mo == model and sh - {"name"}}
        if kind in fuller or (kind == "list" and "form" in fuller):
            continue
        out.append((line, "WARN", "stub-view", f"the {kind} view of {model} shows only name, while the model "
                    f"has {len(more)} more fields ({', '.join(more[:6])}{', ...' if len(more) > 6 else ''}): a view "
                    "made as a stub and never filled, so the user cannot see or set them. Add the fields the user "
                    "reads or sets (a form: two groups; a list: the columns that tell records apart)"))
    return out


# ── a wizard field the user can never fill: required, hidden (or left out) in the wizard's form, with no default, no
# default_get and no default_<field> anywhere in the module. Saving the wizard always fails ("missing required
# field"): a build's reject wizard had claim_ids required + invisible, filled by nothing, so no claim could be
# rejected from the screen; try never opened it (the button wanted a state its record did not have) ──
HIDDEN = re.compile(r"""\binvisible=["'](?:1|True|true)["']""")


def _own_wizards(moddir, vfs):
    """{wizard model: (has default_get, [required fields with no default, compute or related])}."""
    out = {}
    for dp, dirs, files in os.walk(moddir):
        dirs[:] = [d for d in dirs if d not in ("tests", "__pycache__") and not d.startswith(".")]
        for f in (f for f in files if f.endswith(".py")):
            p = os.path.join(dp, f)
            try:
                tree = ast.parse(vfs.get(p) if vfs.get(p) is not None else open(p, encoding="utf-8").read())
            except (OSError, SyntaxError, ValueError):
                continue
            for c in (n for n in tree.body if isinstance(n, ast.ClassDef)):
                if not any(isinstance(b, ast.Attribute) and b.attr == "TransientModel" for b in c.bases):
                    continue
                model, req, dget = None, [], False
                for st in c.body:
                    if isinstance(st, ast.FunctionDef) and st.name == "default_get":
                        dget = True
                    if not (isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name)):
                        continue
                    t, v = st.targets[0].id, st.value
                    if t == "_name" and isinstance(v, ast.Constant):
                        model = v.value
                    elif isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute) and \
                            isinstance(v.func.value, ast.Name) and v.func.value.id == "fields":
                        kw = {k.arg: k.value for k in v.keywords}
                        if isinstance(kw.get("required"), ast.Constant) and kw["required"].value is True and \
                                not {"default", "compute", "related"} & set(kw):
                            req.append(t)
                if model:
                    out[model] = (dget, req)
    return out


def _module_text(moddir, vfs):
    parts = []
    for dp, dirs, files in os.walk(moddir):
        dirs[:] = [d for d in dirs if d not in ("tests", "__pycache__", "static") and not d.startswith(".")]
        for f in (f for f in files if f.endswith((".py", ".xml"))):
            p = os.path.join(dp, f)
            try:
                parts.append(vfs.get(p) if vfs.get(p) is not None else open(p, encoding="utf-8").read())
            except OSError:
                pass
    return "\n".join(parts)


def check_wizard_unfilled(path, lines, added, moddir, vfs):
    if not path.endswith(".xml") or "/static/" in path:
        return []
    text = "\n".join(lines)
    out, wizards, alltext = [], None, None
    for m in STUB_VIEW.finditer(text):
        body = m.group(1)
        model = re.search(r"<field\s+name=[\"']model[\"']\s*>\s*([\w.]+)\s*<", body)
        arch = re.search(r"<field\s+name=[\"']arch[\"'][^>]*>(.*)</field>", body, re.S)
        if not (model and arch and re.match(r"\s*<form\b", arch.group(1))) or re.search(r"name=[\"']inherit_id[\"']", body):
            continue
        start = text.count("\n", 0, m.start()) + 1
        if not any(start <= ln <= start + body.count("\n") for ln in added):
            continue
        wizards = _own_wizards(moddir, vfs) if wizards is None else wizards
        dget, req = wizards.get(model.group(1), (True, []))
        if dget or not req:
            continue
        tags = {t.group(1): t.group(0) for t in re.finditer(r"<field\b[^>]*?\bname=[\"'](\w+)[\"'][^>]*>", arch.group(1))}
        for f in req:
            # only a field on the form AND hidden: one left off the form is often filled by another module's action
            # context (core: website page properties, l10n_my_edi), which this module cannot show
            if f not in tags or not HIDDEN.search(tags[f]) or re.search(rf"""\bfilename=["']{f}["']""", arch.group(1)):
                continue                                   # shown, or the upload widget fills it (base.language.import)
            alltext = _module_text(moddir, vfs) if alltext is None else alltext
            if f"default_{f}" in alltext or re.search(rf"""["']{f}["']\s*:""", alltext) or \
                    re.search(rf"""_inherits\s*=\s*\{{[^}}]*["']{f}["']""", alltext):
                continue                                   # an opener passes it, create() vals hold it, or _inherits
            pos = arch.start(1) + arch.group(1).find(tags[f])
            out.append((start + body[:pos].count("\n"), "WARN", "wizard-unfilled", f"{model.group(1)}.{f} is required but "
                        f"hidden in the wizard's form, and nothing fills it (no default, no "
                        f"default_get, no default_{f} in the context that opens it): saving the wizard always fails "
                        f"('missing required field'). Give it a default from the context (e.g. default=lambda self: "
                        "self.env.context.get('active_ids')) or pass default_" + f + " where the wizard is opened"))
    return out
