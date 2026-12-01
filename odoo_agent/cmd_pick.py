"""`pick`: the text Odoo Lens copied (odoo-agent picker) -> where that element comes from.

  odoo-agent pick <file | - | "the pasted text"> [--full]
    the short pick (click), the full pick (Shift+click) or an xpath line (Alt+click: the views / templates of
    the project, and those naming its literals, are searched for the node it matches). Short output by default:
    1. each OWL component of the chain: class file:line, template, patch() and registry entries that change it
    2. the backend view (model + view type) or the QWeb / portal / website template and its t-call chain,
       rebuilt after inheritance
    3. an inheritance xpath TESTED on that final arch (matches exactly 1 node) + a ready inherit snippet
    4. the .scss / .css source of each CSS rule (not the compiled bundle)
    5. what to run next (sections 1, 4, 5 and the other views tested: --full)
"""
import json
import os
import re
import subprocess
import sys

from . import project

HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pick_lxml.py")


# ── the pack ──────────────────────────────────────────────────────────────────

def load(args):
    if not args:
        raise SystemExit(__doc__)
    a = " ".join(x for x in args if x != "--full")
    if a == "-":
        return sys.stdin.read()
    if len(a) < 400 and "\n" not in a and os.path.isfile(a):
        return open(a, encoding="utf-8", errors="ignore").read()
    return a


def parse(text):
    """The picker's lines: `[odoo-agent pick] ...` then `key: value` lines, indented lines belong to the key above
    (picker.js toText(); both the v1 and the v2 pack). Unknown keys are kept in p['labels']."""
    p = {"css": [], "labels": {}, "classes": [], "attrs": {}, "comps": [], "xpaths": []}
    key = None
    for ln in text.replace("\r", "").split("\n"):
        if ln.startswith("  ") and ln.strip() and key:
            if key == "css rules":
                p["css"].append(ln.strip())
            continue
        if re.match(r"\s*\[odoo-agent pick\] not an Odoo page", ln):
            p["kind"] = "static"
            continue
        m = re.match(r"\s*\[odoo-agent pick\]\s*Odoo ?([^,:]*)(?:, OWL ([^:]*))?:\s*(.*)$", ln)
        if m:
            p["odoo"], p["owl"], where = m.group(1).strip(), (m.group(2) or "").strip(), m.group(3).strip()
            b = re.match(r"backend (\w*) of ([\w.?]+)(?: #(\S+?))?(?:, action (\S+))?$", where)
            if b:
                p.update(kind="backend", view=b.group(1), model=b.group(2).strip("?"), action=(b.group(4) or "").rstrip(","))
            else:
                w = re.match(r"(\w+) page(?: (.*?))?(?:, view (\S+))?$", where)
                p.update(kind=w.group(1) if w else "frontend", main_object=(w.group(2) or "") if w else "",
                         view_xmlid=(w.group(3) or "") if w else "")
            continue
        m = re.match(r"([a-z][\w .()<>$-]*?):(?: (.*))?$", ln)
        if not m:
            continue
        key, val = m.group(1).strip(), (m.group(2) or "").strip()
        if key.startswith("components"):
            for part in val.split(" < ") if key != "components" else []:
                c = re.match(r"([\w$.]+)(?: \(([\w.]+)\))?", part.strip())
                if c:
                    p["comps"].append((c.group(1), c.group(2) or ""))
        elif key in ("element", "field"):
            f = re.search(r"(?:^|, )(?:(field|block) )?(\S+)(?: \(([\w-]+) widget\))?$", val) if key == "field" else \
                re.search(r", (field|block) (\S+)(?: \(([\w-]+) widget\))?$", val)
            if key == "field" and val.startswith("block "):
                p["block"] = val[6:]
            elif f:
                p[f.group(1) or "field"], p["widget"] = f.group(2), f.group(3) or p.get("widget", "")
                val = val[:f.start()]
            e = re.match(r"<(\w[\w-]*)>(?: \.([^\s\"]+))?(?: \"(.*)\")?", val) if key == "element" else None
            if e:
                p["tag"], p["classes"], p["text"] = e.group(1), [c for c in (e.group(2) or "").split(".") if c], e.group(3) or ""
                for k, v in re.findall(r" (?:(#)|name=)([\w-]+)", val[e.end():]):     # the short pick: #id name=x
                    p["attrs"].setdefault("id" if k else "name", v)
        elif key == "html":
            p["html"] = val
            t = re.match(r"<[\w-]+((?:\s+[\w:.@-]+(?:=\"[^\"]*\")?)*)", val)
            p["attrs"] = dict(re.findall(r"([\w:.@-]+)=\"([^\"]*)\"", t.group(1))) if t else {}
        elif key == "url":
            r = re.search(r"\(route (\S+)\)", val)
            p["url"], p["route"] = val.split("  (")[0], r.group(1) if r else ""
        elif key in ("xpath", "xpath alt"):
            p["xpaths"].append(val)
        elif key == "component":               # the short pick: the one component
            c = re.match(r"([\w$.]+)(?: \(([\w.]+)\))?", val)
            if c:
                p["comps"].append((c.group(1), c.group(2) or ""))
        elif key == "template":                # an xml id, a guess from the body class, a view id
            t, b = re.match(r"(\w+\.[\w.]+)", val), re.search(r"body class (o_\w+)", val)
            if t and "guess" not in val:
                p["view_xmlid"] = t.group(1)
            elif t:
                p["template_guess"] = t.group(1)
            if b:
                p["labels"].setdefault("body class", b.group(1))
        elif key == "view":                    # v2: backend `form view_id 12`, frontend the main view xml id
            if p.get("kind") == "backend":
                p["view"] = val.split()[0] if val else p.get("view", "")
                x = re.search(r"(?:^|\s)(\w+\.\w[\w.]*)(?:\s|$)", val)    # the picker reads the view's xml id
                if x:
                    p["view_xmlid"] = x.group(1)
            elif re.match(r"^\w+\.[\w.]+$", val):
                p["view_xmlid"] = val
        elif key in ("lens build", "picker"):     # the lens's build (Odoo Lens; older picks: picker:)
            p["build"] = val
        elif key in ("record", "path", "anchor", "action", "model", "kind") and val:
            p[key] = val.split()[0] if key == "action" else val      # action: xml id (id N, model)
        else:
            p["labels"][key] = val
    # a field written with its model in front (`field: res.partner.name`, as people type it): the bare name is the arch's
    if p.get("model") and str(p.get("field", "")).startswith(p["model"] + "."):
        p["field"] = p["field"][len(p["model"]) + 1:]
    return p


# ── 1. components ─────────────────────────────────────────────────────────────

def _mark(ix, root):
    return "" if project.is_core(root, ix.src) else "  <- PROJECT"


def _static(ix, exts, _cache={}):
    """(module, depth, root, path) of every static source file with one of these extensions, dependency order."""
    key = (ix.src, exts)
    if key not in _cache:
        out = []
        for root, mod, path, depth in ix.q("""select m.root, m.name, m.path, a.depth from modules m join active a
                                              on a.root=m.root and a.module=m.name order by a.depth, m.name"""):
            for d, dirs, fs in os.walk(os.path.join(path or "", "static")):
                dirs[:] = sorted(x for x in dirs if x not in ("node_modules", "tests"))
                out += [(mod, depth, root, os.path.join(d, f)) for f in sorted(fs) if f.endswith(exts)]
        _cache[key] = out
    return _cache[key]


def _read(path, _cache={}):
    if path not in _cache:
        try:
            _cache[path] = open(path, encoding="utf-8", errors="ignore").read()
        except OSError:
            _cache[path] = ""
    return _cache[path]


def owl_extensions(ix, tname):
    """Static XML files with <t t-inherit="tname" t-inherit-mode="extension"> (most have no t-name: not indexed)."""
    pat = re.compile(r"<t\b[^>]*\bt-inherit=\"%s\"[^>]*t-inherit-mode=\"extension\"|<t\b[^>]*t-inherit-mode=\"extension\""
                     r"[^>]*\bt-inherit=\"%s\"" % (re.escape(tname), re.escape(tname)))
    out = []
    for mod, _d, root, path in _static(ix, (".xml",)):
        text = _read(path)
        if f'"{tname}"' in text:
            m = pat.search(text)
            if m:
                out.append((mod, root, path, text.count("\n", 0, m.start()) + 1))
    return out


def components(ix, comps):
    """Print the chain; return the OWL templates of it as (t-name, component)."""
    if not comps:
        print("\n## 1. components: none in the pack (a server-rendered QWeb page, or a backend page without ?debug)")
        return []
    print("\n## 1. components (inner < outer)")
    regs = registry_entries(ix, {n for n, _t in comps})
    tpls = []
    for k, (name, tpl) in enumerate(comps[:5]):
        brief = k >= 3                       # the outer ones are framework shells: one line each
        rows = ix.q("""select j.module, j.file, j.line, j.extra, j.root from js j join active a using(root, module)
                       where j.name=? and j.kind in ('component', 'class') order by a.depth""", (name,))
        if not rows:
            print(f"{name}: not in the source index (a class built at runtime, or a module outside the addons path)")
            continue
        mod, file, line, extra, root = rows[0]
        tpl = tpl or (re.search(r"template=([\w.]+)", extra or "") or [None, ""])[1]
        more = f" (+{len(rows) - 1} more classes named {name}: odoo-agent show {name} --all)" if len(rows) > 1 else ""
        print(f"{name} [{mod}] {ix.rel(file)}:{line}{_mark(ix, root)}{more}"
              + (f"  template {tpl}" if brief and tpl else ""))
        if brief:
            if tpl:
                tpls.append((tpl, name))
            continue
        if tpl:
            t = ix.q("""select r.module, r.file, r.line, r.root from records r join active a using(root, module)
                        where r.xid=? and r.tag='owl-template' order by a.depth""", (tpl,))
            print(f"    template {tpl}" + (f" [{t[0][0]}] {ix.rel(t[0][1])}:{t[0][2]}{_mark(ix, t[0][3])}" if t
                                           else ": no XML template (built at runtime, e.g. compiled from the view arch)"))
            if t:
                tpls.append((tpl, name))
            ext = owl_extensions(ix, tpl)
            for m2, r2, f2, l2 in ext[:2]:
                print(f"    template extended by [{m2}] {ix.rel(f2)}:{l2}{_mark(ix, r2)}")
            if len(ext) > 2:
                print(f"    ... {len(ext) - 2} more template extensions")
        pats = ix.q("""select j.module, j.file, j.line, j.name, j.root from js j join active a using(root, module)
                       where j.kind='patch' and j.name in (?, ?) order by a.depth""", (name, name + ".prototype"))
        for m2, f2, l2, n2, r2 in pats[:2]:
            print(f"    patched by [{m2}] {ix.rel(f2)}:{l2}  patch({n2}){_mark(ix, r2)}")
        if len(pats) > 2:
            print(f"    ... {len(pats) - 2} more patches: odoo-agent uses {name}")
        for rname, f2, l2 in regs.get(name, [])[:2]:
            print(f"    registry {rname}  {ix.rel(f2)}:{l2}")
    return tpls


def registry_entries(ix, names):
    """{component: [(category:key, file, line)]} in load order: the registry entries whose value names it
    (`add("x", X)`, `{component: X}`, `{Renderer: X}`), or names an object of the same file that does (`add("char", charField)` with
    `const charField = {component: CharField, ...}`)."""
    from .scan_js import match_close
    regs = {}
    for name, file, line, end in ix.q("""select j.name, j.file, j.line, j.end from js j join active a
                                         using(root, module) where j.kind='registry' order by a.depth, j.file, j.line"""):
        text = _read(file)
        if not any(n in text for n in names):
            continue
        entry = "\n".join(text.split("\n")[line - 1:end])
        body = entry
        val = re.search(r"\.add\(\s*[\"'][^\"']+[\"']\s*,\s*(\w+)\s*[,)]", entry)
        obj = val and re.search(rf"\b(?:const|let|var)\s+{val.group(1)}\s*=\s*\{{", text)
        if obj:
            body += text[obj.end() - 1:match_close(text, obj.end() - 1) + 1]
        for n in names:
            if re.search(rf"(?:\b\w+\s*:\s*|\.add\(\s*[\"'][^\"']+[\"']\s*,\s*){re.escape(n)}\b", body):
                regs.setdefault(n, []).append((name, file, line))
    return regs


# ── 2./3. views, templates, xpath ─────────────────────────────────────────────

def _rec(ix, xid):
    r = ix.q("""select r.xid, r.tag, r.file, r.inherit, r.module, r.root, r.extra, r.line from records r join active a
                using(root, module) where r.xid=? and r.tag in ('record', 'template', 'owl-template') order by a.depth""", (xid,))
    return r[0] if r else None


def entries(ix, xid, depth=0):
    """Views to apply, in order, for the final arch of xid: its base (through primary parents), then extensions."""
    row = _rec(ix, xid)
    if not row:
        return []
    _x, tag, file, inherit, mod, _root, extra, _line = row
    if tag == "owl-template":
        if inherit and extra != "extension" and depth < 4:
            out = entries(ix, inherit, depth + 1) + [dict(xid=xid, tag=tag, file=file, role="self", parent=inherit)]
        else:
            out = [dict(xid=xid, tag=tag, file=file, role="base")]
        return out + [dict(xid=f"{m}:{ix.rel(f)}", tag=tag, file=f, role="ext", parent=xid)
                      for m, _r, f, _l in owl_extensions(ix, xid)]
    if inherit and depth < 4:
        out = entries(ix, inherit, depth + 1) + [dict(xid=xid, tag=tag, file=file, role="self", parent=inherit)]
    else:
        out = [dict(xid=xid, tag=tag, file=file, role="base")]
    return out + _descendants(ix, xid, set())


def _descendants(ix, xid, seen):
    out = []
    for kid, tag, file in ix.q("""select r.xid, r.tag, r.file from records r join active a using(root, module)
                                  where r.inherit=? and r.tag in ('record', 'template') order by a.depth, r.xid""", (xid,)):
        if kid in seen:
            continue
        seen.add(kid)
        out.append(dict(xid=kid, tag=tag, file=file, role="ext", parent=xid))
        out += _descendants(ix, kid, seen)
    return out


def _q(s):
    return f"'{s}'" if "'" not in s else f'"{s}"'


def candidates(p, qweb):
    """Xpaths to try, most specific first; the first that matches exactly 1 node wins."""
    tag, attrs = p.get("tag") or "*", p["attrs"]
    out = [(x, "picker's xpath") for x in p["xpaths"] if x.startswith(("/", "("))]
    for x in p["xpaths"] if qweb else []:   # anchor + DOM positions: <t> renders no tag, JS may add siblings
        out += [("dom:" + x, "position in the page (t elements counted through)")]
        out += [(v, "position adjusted (the page has siblings the template does not)") for v in _shifted(x)]
        out += [("dom:" + v, "position adjusted (the page has siblings the template does not)") for v in _shifted(x)]
    tq = tag if qweb else "*"
    if p.get("field") and not qweb:
        out.append((f"//field[@name={_q(p['field'])}]", f"field {p['field']}"))
    if attrs.get("id"):
        out.append((f"//{tq}[@id={_q(attrs['id'])}]", "id"))
    name = attrs.get("name") or ""
    if name and name != p.get("field"):
        nt = tag if qweb or tag in ("button", "page", "group", "div", "a") else "*"
        out.append((f"//{nt}[@name={_q(name)}]", f"name {name}"))
    if attrs.get("data-snippet"):            # data-name is a label: not an identifier
        out.append((f"//*[@data-snippet={_q(attrs['data-snippet'])}]", "data-snippet"))
    # the expression a t-field / t-out prints in or under the element (data-oe-expression, set for editors)
    for expr in list(dict.fromkeys(re.findall(r'data-oe-expression="([^"]+)"', p.get("html") or "")))[:2] if qweb else []:
        out.append((f"//{tq}[descendant-or-self::*[@t-field={_q(expr)} or @t-out={_q(expr)} or @t-esc={_q(expr)}]]",
                    f"prints {expr}"))
    rec_field = re.search(r"\bfield (\w+)", p.get("record") or "")
    if qweb and rec_field:
        out.append((f"//{tq}[descendant-or-self::*[contains(@t-field, {_q('.' + rec_field.group(1))})]]",
                    f"t-field .{rec_field.group(1)}"))
    # Studio order (name / id, then anchor + position, then an Odoo / module class); Bootstrap
    # classes and text (@string, the label, normalize-space) never: they change with the theme and the language
    classes = sorted([c for c in p["classes"] if ODOO_CLS.match(c)], key=lambda c: (not re.match(r"o_|oe_", c), -len(c)))
    path = re.sub(r"\s*>\s*[^>]*$", "", p.get("path") or "")      # the path ends with the element itself
    anchors = [a for a in re.findall(r"#([\w-]+)|\.(o_[\w-]+)", (p.get("anchor") or "") + " " + path)][::-1]
    for c in classes[:6]:
        xp = f"//{tq}[hasclass({_q(c)})]"
        out.append((xp, f"class {c}"))
        for ida, cla in anchors[:2]:             # the same under a stable ancestor from the pack's path
            anc = f"//*[@id={_q(ida)}]" if ida else f"//*[hasclass({_q(cla)})]"
            out.append((anc + xp, f"class {c} under {'#' + ida if ida else '.' + cla}"))
    if len(classes) >= 2:
        out.append((f"//{tq}[hasclass({', '.join(_q(c) for c in classes[:2])})]", f"classes {classes[0]} {classes[1]}"))
    if qweb:                                 # a class the template sets with t-att-class / t-attf-class
        for c in classes[:3]:
            out.append((f"//{tq}[contains(@t-attf-class, {_q(c)}) or contains(@t-att-class, {_q(c)})]", f"dynamic class {c}"))
    block = p.get("block") if "data-snippet" not in attrs and re.match(r"s_\w+$", p.get("block") or "") else ""
    blk = f"//*[@data-snippet={_q(block)}]" if block else ""
    for c in classes[:2] if blk else []:     # the block is the element's container: an anchor, not the element
        out.append((f"{blk}//{tq}[hasclass({_q(c)})]", f"class {c} under block {block}"))
    if blk:
        out.append((blk, f"block {block} (the container of the element)"))
    return list(dict.fromkeys(out))


ODOO_CLS = re.compile(r"(o_|oe_|o-|s_)")


def lxml_run(ix, job):
    from .verify_views import _lxml_python
    py = _lxml_python(ix)
    if not py:
        return None
    major = project.odoo_version(ix.src).split(".")[0] if ix.src else ""
    job = dict(job, major=int(major)) if major.isdigit() else job
    r = subprocess.run([py, HELPER], input=json.dumps(job), capture_output=True, text=True, timeout=120)
    if r.returncode:
        print(f"(xpath test failed: {r.stderr.strip().splitlines()[-1] if r.stderr.strip() else r.returncode})")
        return []
    return json.loads(r.stdout)


WEAK = ("class", "classes", "dynamic", "string", "text", "block", "position adjusted")


def _shifted(xp):
    """//div[@id='wrap']/section[1]/div[2]/h1[1] -> the same with one or two of the [n > 1] steps counted down: the
    DOM can hold siblings that JS inserted (a parallax background), the template does not."""
    m = re.match(r"(//\w+\[@(?:id|name)=[^\]]+\])((?:/[\w-]+\[\d+\])+)$", xp)
    if not m:
        return []
    steps = re.findall(r"/([\w-]+)\[(\d+)\]", m.group(2))
    out = []
    for i, (_t, n) in enumerate(steps):
        for j in range(i, len(steps)):
            if int(n) > 1 and (j == i or int(steps[j][1]) > 1):
                v = [list(s) for s in steps]
                v[i][1] = str(int(v[i][1]) - 1)
                if j != i:
                    v[j][1] = str(int(v[j][1]) - 1)
                out.append(m.group(1) + "".join(f"/{t}[{k}]" for t, k in v))
    return list(dict.fromkeys(out))


def _best(results, inner=False, p=None):
    """-> (result, candidate). Exactly 1 node, or several narrowed to the one that looks like the pick (same
    attributes / text, else the outermost, or the innermost when the pick sits in an x2many / sub-list). Class /
    text candidates (weak) only when no strong one matched anywhere."""
    want = {k: v for k, v in (p or {}).get("attrs", {}).items() if k in ("name", "id", "type", "placeholder", "href", "title")}
    text = " ".join(((p or {}).get("text") or "").split())

    def score(r):
        same = sum(r.get("attrs", {}).get(k) == v for k, v in want.items()) + (bool(text) and r.get("text") == text)
        return (-same, r["depth"] * (-1 if inner else 1))

    def take(res, c):
        if c["count"] == 1:
            return res, c
        pick = sorted(c["refined"], key=score)[0]
        return res, dict(pick, why=f"{c['why']}: {c['xpath']} matches {c['count']}, narrowed to this one", count=1)

    # a backend view is known (the action's, else the default): its order counts first; the templates of a QWeb
    # t-call chain are all plausible: the best candidate counts first, wherever it matches
    hits = [((_weak(c), i, k) if res["kind"] == "view" else (_weak(c), k, -(c["count"] == 1), i), res, c)
            for i, res in enumerate(results) for k, c in enumerate(res.get("cands", [])) if c["count"] == 1 or c.get("refined")]
    return take(*min(hits, key=lambda h: h[0])[1:]) if hits else (None, None)


def _weak(c):
    """Class / text candidates, and the picker's class-only or positional /t[1]/div[1] xpaths (the latter is relative
    to a view the pack names by database id only)."""
    if c["why"] == "picker's xpath":         # strong: names an id / name / data- / for / string, or a bare //tag
        return not (re.search(r"@(id|name|for|data-[\w-]+|t-name)\s*=", c["xpath"]) or re.match(r"//\w+$", c["xpath"]))
    return c["why"].startswith(WEAK)


def backend_targets(ix, p):
    model, vtype = p.get("model"), (p.get("view") or "").replace("tree", "list")
    if not model:
        return []
    rows = ix.q("""select r.xid, r.inherit from records r join active a using(root, module)
                   where r.view_model=? and r.tag='record' order by a.depth, r.xid""", (model,))
    refs = set()
    act = ix.q("select file, line, end, module from records where xid=? and tag='record'", (p.get("action") or "",))
    if act:                                  # the views the action and its act_window.view records name
        file, line, end, amod = act[0]
        text = _read(file)
        refs = set(re.findall(r'ref="([\w.]+)"', "\n".join(text.split("\n")[line - 1:end])))
        short = p["action"].split(".", 1)[-1]
        for blk in re.findall(r"<record\b(?:(?!</record>).)*?ref=\"(?:\w+\.)?%s\"(?:(?!</record>).)*</record>" % re.escape(short),
                              text, re.S):
            refs.update(re.findall(r'name="view_id"\s+ref="([\w.]+)"', blk))
        refs = {r if "." in r else f"{amod}.{r}" for r in refs}
    if p.get("view_xmlid"):                  # the view the page shows (the picker read its xml id)
        refs.add(p["view_xmlid"])
    wanted = [x for x, _i in rows if x in refs]
    xids = wanted + [x for x, inh in rows if not inh and x not in wanted]
    return [{"label": x, "kind": "view", "wanted": x in wanted, "entries": entries(ix, x),
             "vtype": vtype if vtype in ("form", "list", "kanban", "search", "calendar", "pivot", "graph", "activity",
                                         "gantt", "map", "cohort", "hierarchy") else None}
            for x in xids[:25]]


def resolve(ix, p, owl):
    """Test the candidates on the view / template, its t-calls, then the components' OWL templates."""
    qweb = p.get("kind") != "backend"
    cands = candidates(p, qweb)
    if not cands:
        return [], None, None, cands
    done, results = set(), []
    if qweb:
        level = [p["view_xmlid"]] if p.get("view_xmlid") else []
        for _depth in range(3):                 # the main view, its t-calls, theirs
            targets = [{"label": x, "kind": "qweb", "entries": entries(ix, x)} for x in level if x not in done]
            done.update(level)
            targets = [t for t in targets if t["entries"]][:30]
            if not targets:
                break
            got = lxml_run(ix, {"targets": targets, "cands": cands})
            if got is None:
                return None, None, None, cands
            results += got
            res, best = _best(got, p=p)
            if best and not _weak(best):
                break
            level = []
            for r in got:
                for c in r.get("tcalls", []):
                    p.setdefault("via", {}).setdefault(c, r["label"])
                    level.append(c)
    else:
        targets = backend_targets(ix, p)
        got = lxml_run(ix, {"targets": targets, "cands": cands})
        if got is None:
            return None, None, None, cands
        wanted = {t["label"] for t in targets if t["wanted"]}     # the action's views, then the default (priority)
        results += sorted(got, key=lambda r: (r["label"] not in wanted, r.get("priority", 16)))
    inner = any(re.search(r"X2Many|ListRenderer|One2Many|KanbanRenderer", n) for n, _t in p["comps"][:4])
    res, best = _best(results, inner, p)
    if not best and owl:
        got = lxml_run(ix, {"targets": [{"label": t, "kind": "owl", "entries": entries(ix, t)} for t, _n in owl],
                            "cands": cands}) or []
        results += got
        res, best = _best(got, inner, p)
    return results, res, best, cands


def snippet(res, best, p):
    xp = best["xpath"]
    if res["kind"] == "owl":
        return (f'<t t-inherit="{res["label"]}" t-inherit-mode="extension">\n    <xpath expr="{xp}" position="after">\n'
                f'        <!-- your change -->\n    </xpath>\n</t>')
    short = re.sub(r"\W", "_", res["label"].split(".", 1)[-1])
    if res["kind"] == "qweb":
        return (f'<template id="{short}_custom" inherit_id="{res["label"]}">\n    <xpath expr="{xp}" position="after">\n'
                f'        <!-- your change -->\n    </xpath>\n</template>')
    return (f'<record id="{short}_custom" model="ir.ui.view">\n    <field name="name">{p["model"]}.{res.get("root", "view")}.custom'
            f'</field>\n    <field name="model">{p["model"]}</field>\n    <field name="inherit_id" ref="{res["label"]}"/>\n'
            f'    <field name="arch" type="xml">\n        <xpath expr="{xp}" position="after">\n'
            f'            <!-- your change -->\n        </xpath>\n    </field>\n</record>')


def views(ix, p, owl):
    qweb = p.get("kind") != "backend"
    print("\n## 2. " + ("template and t-call chain" if qweb else "view (final arch after inheritance)"))
    if qweb and p.get("view_from"):
        print(f"main view {p['view_xmlid']} (not in the pack: from the {p['view_from']})")
    if qweb and not p.get("view_xmlid"):
        print("the pack names no main view and no website.page / controller has its route: testing the components' templates only")
    if not qweb and not p.get("model"):
        print("the pack names no model / view (open the page with ?debug=1 and pick again)")
    results, res, best, cands = resolve(ix, p, owl)
    if results is None:
        print("no python with lxml found (needed to test xpaths): pip install lxml, or use the Odoo venv")
        return None, None
    for r in results:
        if r.get("error"):
            print(f"{r['label']}: {r['error']}")
    shown = [r for r in results if "cands" in r]
    if shown:
        for r in shown[:1] if res is None else [res]:
            row = _rec(ix, r["label"])
            loc = f" [{row[4]}] {ix.rel(row[2])}:{row[7]}{_mark(ix, row[5])}" if row else ""
            print(f"{r['label']}{loc}: <{r.get('root')}> + {len(r.get('applied', []))} extensions applied"
                  + (f" ({r['missed']} did not locate: modules not installed together?)" if r.get("missed") else ""))
        others = [r["label"] for r in shown if r is not res]
        if others:
            print(f"also tested: {', '.join(others[:4])}{f' (+{len(others) - 4} more)' if len(others) > 4 else ''}")
        if qweb and res and res["label"] != p.get("view_xmlid"):
            chain, x = [res["label"]], res["label"]
            while x in p.get("via", {}) and len(chain) < 6:
                x = p["via"][x]
                chain.insert(0, x)
            print(f"t-call chain: {' -> '.join(chain)}")
    print("\n## 3. xpath")
    if not best:
        print(f"no candidate matched exactly 1 node in {len(shown)} arch(s). Tried:")
        for xp, why in cands[:8]:
            counts = [c["count"] for r in shown for c in r["cands"] if c["xpath"] == xp]
            print(f"    {xp}  ({why}): {max(counts) if counts else 0} node(s)")
        print("the element may be rendered by JS (not in any arch), or come from a t-call with a dynamic name")
        return res, None
    if best.get("studio") and (re.match(r"/(?!/)|dom:", best["xpath"]) or re.search(r"\)\[\d+\]$", best["xpath"])):
        # an absolute / indexed path found it: give Studio's form (nearest identified ancestor + positions) instead
        best = dict(best, xpath=best["studio"], why=f"{best['why']}: {best['xpath']}, written the Studio way")
    print(f"{best['xpath']}  matches 1 node in {res['label']} ({best['why']}):")
    if _weak(best):
        print("    (a class / text / position match only: check this node is the element you picked)")
    print(f"    {best['node']}")
    added = "" if best["xid"] == res["label"] else f", added by {best['xid']}"
    print(f"    at {ix.rel(best['file'])}:{best['line']}{added}   under: {best.get('where', '')}")
    print("inherit snippet (position: after / before / inside / replace / attributes):")
    print(snippet(res, best, p))
    return res, best


# ── 4. css ────────────────────────────────────────────────────────────────────

def css(ix, rules, mods, own=()):
    if not rules:
        return
    parsed = []
    for k, rule in enumerate(rules):
        m = re.match(r"(.*?) \{(.*)\} \(([^)]*)\)(?: @.*)?$", rule)
        sel = m.group(1) if m else rule.split(" {")[0]
        if sel.endswith("..."):              # cut by the picker: drop the partial last token
            sel = re.sub(r"[\w-]*\.\.\.$", "", sel).rstrip(".:(")
        cls = set(re.findall(r"\.([\w-]+)", sel))
        if re.match(r"^\.[\w-]+$", sel) and not sel.startswith((".o_", ".o-")):
            continue                         # a one-class utility (.cursor-pointer, .px-3): Bootstrap, not the module
        if cls:          # the rules naming the element's own / Odoo classes; the cascade winner (last) first
            parsed.append(((not cls & set(own), not any(c.startswith(("o_", "o-")) for c in cls), -k), sel,
                           m.group(3) if m else ""))
    if parsed:
        print("\n## 4. css source (edit these, not the compiled bundle)")
    files = _static(ix, (".scss", ".css")) if parsed else []
    for n, (_k, sel, bundle) in enumerate(sorted(parsed)[:3]):
        classes = re.findall(r"\.([\w-]+)", sel)
        if not classes:
            continue
        last = classes[-1]
        pat = re.compile(r"\.%s(?![\w-])" % re.escape(last))
        hits = []
        for mod, depth, root, path in files:
            text = _read(path)
            if "." + last not in text:
                continue
            nested = sum(("." + c) in text for c in classes[:-1])          # outer classes nested around it
            for i, ln in enumerate(text.split("\n"), 1):
                if not (pat.search(ln) and ("{" in ln or ln.rstrip().endswith(","))):
                    continue
                on_line = set(re.findall(r"\.([\w-]+)", ln.split("{")[0]))
                score = (4 * (" ".join(sel.split()) in " ".join(ln.split())) + 2 * len(on_line & set(classes[:-1]))
                         - len(on_line - set(classes)) + nested + ln.strip().startswith("." + last)
                         + 2 * (mod in mods) - 3 * ("/static/lib/" in path) + 2 * (not project.is_core(root, ix.src)))
                hits.append((-score, depth, mod, root, path, i, ln.strip()))
        hits.sort()
        print(f"{sel}" + (f"  (bundle file {bundle})" if bundle else ""))
        for _s, _d, mod, root, path, i, ln in hits[:1]:
            print(f"    [{mod}] {ix.rel(path)}:{i}  {ln[:90]}{_mark(ix, root)}")
        if not hits:
            print(f"    no .scss / .css file under the addons paths defines .{last} (an inline <style>, a style= or JS?)")


def body_view(ix, body):
    """Odoo 20 <body class="o_portal_portal_my_details">: o_ + the response template's xml id with . -> _ (the
    module part may hold _ too: the index decides). o_id_<n> is a database id: not resolvable from source."""
    for cls in (body or "").split():
        m = re.match(r"o_(?!id_\d)([a-z0-9_]+)$", cls)
        parts = m.group(1).split("_") if m else []
        for k in range(1, len(parts)):
            xid = "_".join(parts[:k]) + "." + "_".join(parts[k:])
            if ix.q("select 1 from records where xid=? and tag in ('template', 'record') limit 1", (xid,)):
                return xid
    return ""


def route_view(ix, route):
    """No view in the pack (a public visitor): the website.page record with this url, or the controller of this
    route and the template it renders. -> (xml id, where it was found) or ("", "")."""
    if not route:
        return "", ""
    for file, line, end, mod in ix.q("select file, line, end, module from records where model='website.page'"):
        body = "\n".join(_read(file).split("\n")[line - 1:end])
        v = re.search(r'name="view_id"\s+ref="([\w.]+)"', body)
        if v and re.search(r'<field name="url">\s*%s\s*</field>' % re.escape(route), body):
            return (v.group(1) if "." in v.group(1) else f"{mod}.{v.group(1)}"), f"website.page {ix.rel(file)}:{line}"
    for qual, file, start, end in ix.q("""select d.qual, d.file, d.line, d.end from pydefs d join active a using(root, module)
                                          where d.kind='method' and (d.code like ? or d.code like ?) order by a.depth desc""",
                                       (f"%'{route}'%", f'%"{route}"%')):
        r = re.search(r"render\(\s*[\"']([\w.]+)[\"']", "\n".join(_read(file).split("\n")[start - 1:end]))
        if r:
            return r.group(1), f"route {route}: {qual} {ix.rel(file)}:{start}"
    return "", ""


def run(ix, args, text=None):
    text = load(args) if text is None else text
    # Alt+click: the xpath line, then the identifier lines of the page (view, action, record...) when it has some
    if "[odoo-agent pick]" not in text and re.match(r"\s*[/(]", text):
        return xpath_only(ix, text.strip().splitlines()[0].strip(), "--full" in args)
    p = parse(text)
    # a page with no Odoo (a static prototype from file://; older pickers labelled it "frontend page"): nothing of
    # Odoo's to look up, inherit or xpath
    if p.get("kind") == "static" or (re.search(r"(?m)^url: file://", text) and not p.get("odoo")
                                     and not re.search(r"(?m)^(template|view|body class|action): \S", text)):
        print("odoo-agent pick: not an Odoo page (no Odoo web client or website, a plain HTML file): edit the page's "
              "own HTML / CSS; there is no Odoo view, template or inherit for it")
        return
    if "--full" in args:
        return _run(ix, text)
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        _run(ix, text)
    print(shorten(buf.getvalue()))


def shorten(text):
    """The default output: the view / template, the tested xpath and the snippet; the innermost component in one line.
    The component chain, patches, css source and next steps: --full."""
    out, sec, comp = [], 0, False
    for ln in text.splitlines():
        m = re.match(r"## (\d)\. ", ln)
        if m:
            sec = int(m.group(1))
            continue
        if not ln.strip() or ln.startswith("also tested:"):
            continue
        if sec == 1 and not comp and not ln.startswith(" "):
            out.append("component: " + ln)
            comp = True
        elif sec in (0, 2, 3):
            out.append(ln)
    return "\n".join(out + ["(--full: the whole component chain, patches, the .scss source of the CSS, next steps)"])


def _run(ix, text):
    p = parse(text)
    if not p.get("kind"):
        raise SystemExit("odoo-agent pick: no [odoo-agent pick] line in the text (paste the whole block the picker copied)")
    if p["kind"] != "backend" and not p.get("view_xmlid"):
        p["view_xmlid"] = body_view(ix, p["labels"].get("body class"))
        if not p["view_xmlid"] and p.get("template_guess") and _rec(ix, p["template_guess"]):
            p["view_xmlid"] = p["template_guess"]
        if not p["view_xmlid"]:
            p["view_xmlid"], p["view_from"] = route_view(ix, p.get("route"))
    head = (f"backend {p.get('view') or '?'} of {p.get('model') or '?'}" if p["kind"] == "backend"
            else f"{p['kind']} page {p.get('route') or p.get('url', '')}")
    el = f"<{p.get('tag', '?')}>" + ("." + ".".join(p["classes"]) if p["classes"] else "")
    el += f", field {p['field']}" if p.get("field") else (f", block {p['block']}" if p.get("block") else "")
    ver = project.odoo_version(ix.src) if ix.src else "?"
    warn = f"  (pack from Odoo {p['odoo']}: this checkout is {ver})" if p.get("odoo") and not ver.startswith(p["odoo"].split(".")[0]) else ""
    print(f"# pick: {head}, element {el}{warn}")
    owl = components(ix, p["comps"])
    mods = {r[0] for n, _t in p["comps"] for r in ix.q("select module from js where name=? and kind in ('component', 'class')", (n,))}
    res, best = views(ix, p, owl)
    if res:
        row = _rec(ix, res["label"])
        if row:
            mods.add(row[4])
    css(ix, p["css"], mods, p["classes"])
    nxt = [f"odoo-agent show {', '.join([n for n, _t in p['comps'][:2]] + [t for t, _n in owl[:1]])}"] if p["comps"] else []
    if p.get("kind") == "backend" and p.get("model"):
        nxt.append(f"odoo-agent render {p['model']} {p.get('view') or 'form'}")
        if p.get("field"):
            nxt.append(f"odoo-agent where {p['model']} {p['field']}")
    if res:
        nxt.append(f"odoo-agent show {res['label']}" if res["kind"] != "owl" else f"odoo-agent uses {res['label']}")
    if p.get("view_xmlid") and (not res or res["label"] != p["view_xmlid"]):
        nxt.append(f"odoo-agent show {p['view_xmlid']}")
    print("\n## 5. next\n" + "\n".join(f"    {n}" for n in nxt or ["odoo-agent where --grep <a class or text of the element>"]))


# ── a bare xpath (the picker's Alt+click) ─────────────────────────────────────

CAP = 120


def xpath_only(ix, xp, full=False):
    """No pack, only an xpath: test it on the final arch of the project's views / templates (and the views they
    extend), and of every view whose record names the xpath's literals (@name='x', hasclass('o_x')) when it has
    some. -> the views where it matches exactly 1 node, the node, file:line and the inherit snippet."""
    # the record must hold the xpath's identified nodes as written: <input ... name="name">, <div ... class="... o_x">
    pats = [re.compile(r"<%s\b[^>]*\b%s=[\"']%s[\"']" % (t, re.escape(k), re.escape(v)))
            for t, k, v in re.findall(r"//([\w-]+)\[@([\w-]+)\s*=\s*['\"]([^'\"]+)['\"]\]", xp)]
    pats += [re.compile(r"<%s\b[^>]*\bclass=[\"'][^\"']*\b%s\b" % (t, re.escape(v)))
             for t, v in re.findall(r"//([\w-]+)\[hasclass\(\s*['\"]([^'\"]+)['\"]\s*\)\]", xp)]
    lits = [x.pattern for x in pats]
    roots, seen = [], set()
    for xid, tag, file, line, end, root, vm in ix.q(
            """select r.xid, r.tag, r.file, r.line, r.end, r.root, r.view_model from records r join active a
               using(root, module) where r.tag='template' or (r.tag='record' and r.model='ir.ui.view') order by a.depth desc"""):
        body = "\n".join(_read(file).split("\n")[line - 1:end])
        if not (pats and all(x.search(body) for x in pats)) and (pats or project.is_core(root, ix.src)):
            continue
        top, n = xid, 0                       # the view it ends up in: follow inherit_id to the base
        while n < 6:
            row = _rec(ix, top)
            if not row or not row[3]:
                break
            top, n = row[3], n + 1
        if top not in seen:
            seen.add(top)
            row = _rec(ix, top)
            roots.append((project.is_core(row[5], ix.src) if row else True, top, "qweb" if (row and row[1] == "template") or tag == "template"
                          else "view", vm))
    roots.sort(key=lambda r: r[0])           # project views first
    print(f"# pick: xpath {xp}")
    if not roots:
        print("no view or template of the project" + (" holds those nodes" if lits else "") +
              ": paste the short pick (click) instead, it names the page")
        return
    targets = [{"label": x, "kind": k, "entries": entries(ix, x)} for _c, x, k, _m in roots[:CAP]]
    cands = [(xp, "your xpath"), ("dom:" + xp, "your xpath, t elements counted through")]
    cands += [(v, "position adjusted") for v in _shifted(xp)] + [("dom:" + v, "position adjusted") for v in _shifted(xp)]
    got = lxml_run(ix, {"targets": [t for t in targets if t["entries"]], "cands": cands})
    if got is None:
        print("no python with lxml found (needed to test xpaths): pip install lxml, or use the Odoo venv")
        return
    one, many = [], []
    for r in got:                            # per view: the first candidate that lands on 1 node, else the xpath's count
        k, c = next(((k, c) for k, c in enumerate(r.get("cands", [])) if c["count"] == 1), (9, None))
        if c:
            one.append((r, dict(c, xpath=c["studio"] if c["xpath"] != xp else xp, rank=min(k, 2))))
        elif r.get("cands") and r["cands"][0]["count"] > 1:
            many.append((r, r["cands"][0]))
    if one:                                  # the xpath as written beats t-flattened beats position-adjusted matches
        best = min(c["rank"] for _r, c in one)
        one = [(r, c) for r, c in one if c["rank"] == best]
    print(f"tested on {len(got)} view(s) / template(s){f' (first {CAP} of {len(roots)})' if len(roots) > CAP else ''}: "
          f"exactly 1 node in {len(one)}, several in {len(many)}")
    model = {x: m for _c, x, _k, m in roots}
    for r, c in one[:None if full else 3]:
        row = _rec(ix, r["label"])
        print(f"{r['label']}" + (f" [{row[4]}] {ix.rel(row[2])}:{row[7]}{_mark(ix, row[5])}" if row else ""))
        print((f"    as {c['xpath']} ({c['why']})\n" if c["xpath"] != xp else "") + f"    {c['node']}\n    at {ix.rel(c['file'])}:{c['line']}"
              + ("" if c["xid"] == r["label"] else f", added by {c['xid']}") + f"   under: {c.get('where', '')}")
    for r, c in many[:None if full else 2]:
        print(f"{r['label']}: {c['count']} nodes, e.g. " + "; ".join(x["xpath"] for x in c.get("refined", [])[:3]))
    if len(one) == 1:
        r, c = one[0]
        print("inherit snippet (position: after / before / inside / replace / attributes):")
        print(snippet(r, c, {"model": model.get(r["label"]) or "?"}))
    elif not one:
        print("no view matched exactly 1 node: paste the short pick (click) instead, it names the view / template")
