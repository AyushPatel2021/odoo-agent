"""Run by a python WITH lxml (the tool's own python may have none): `python pick_lxml.py < job.json`.

For each target (a backend view, a QWeb template or an OWL template) it builds the final arch the way Odoo does
(the base, then every extension in order, located with Odoo's rules: xpath with hasclass(), <field name>, or any
tag by its attributes), tests the xpath candidates on it and says which file:line put each matched node there.
Standalone on purpose: stdlib + lxml, no Odoo import, so it runs for any checkout (17 to 20).
"""
import copy
import json
import re
import sys

from lxml import etree

SRC = "data-oa-src"          # set on nodes an extension inserted: "xid|file"
# odoo/tools/template_inheritance.py PYTHON_ATTRIBUTES (18 to 20): add / remove join them as python with and / or
PY_ATTRS = {"readonly", "required", "invisible", "column_invisible", "t-if", "t-elif"}
MAJOR = 99                   # the checkout's major version (the job's "major"): 17 joins every attribute plainly
ATTRS = "data-oa-attrs"      # set on nodes an extension changed with position="attributes": "name,name|xid|file|line;..."


def _hasclass(context, *cls):            # odoo/addons/base/models/ir_ui_view.py _hasclass
    return set(context.context_node.attrib.get("class", "").split()).issuperset(cls)


etree.FunctionNamespace(None)["hasclass"] = _hasclass
_files = {}


def _root(path):
    if path not in _files:
        try:
            _files[path] = etree.parse(path, etree.XMLParser(remove_comments=True)).getroot()
        except (OSError, etree.XMLSyntaxError):
            _files[path] = None
    return _files[path]


def _same(rid, xid):
    return rid == xid or (rid and "." not in rid and xid.endswith("." + rid))


def _elems(node):
    return [k for k in node if isinstance(k.tag, str)]


def find(entry):
    """-> (arch or spec list, info) for one view entry; arch for a base, the spec nodes for an extension."""
    root = _root(entry["file"])
    if root is None:
        return None, {}
    xid, role = entry["xid"], entry["role"]
    if entry["tag"] == "owl-template":
        if role == "base":
            return next((t for t in root.iter("t") if t.get("t-name") == xid), None), {}
        if role == "self":                   # a primary t-inherit: its own content are specs on the parent
            node = next((t for t in root.iter("t") if t.get("t-name") == xid), None)
            return (_elems(node) if node is not None else None), {}
        specs = [t for t in root.iter("t") if t.get("t-inherit") == entry["parent"]
                 and t.get("t-inherit-mode", "primary") == "extension"]
        return [s for t in specs for s in _elems(t)], {}
    for rec in root.iter("record", "template"):
        if not _same(rec.get("id"), xid):
            continue
        if rec.tag == "template":
            info = {"primary": rec.get("primary") in ("True", "1"), "inactive": rec.get("active") in ("False", "0"),
                    "priority": int(rec.get("priority") or 16)}
            if role == "base":
                t = etree.Element("t", {"t-name": xid})
                t.extend(copy.deepcopy(k) for k in rec)
                t.sourceline = rec.sourceline
                return t, info
            return _elems(rec), info
        fields = {f.get("name"): f for f in rec.iter("field") if f.getparent() is rec}
        arch = fields.get("arch")
        mode = (fields.get("mode").text or "").strip() if fields.get("mode") is not None else ""
        pr = fields.get("priority")
        act = fields.get("active")
        info = {"primary": mode == "primary", "inactive": act is not None and (act.get("eval") or act.text or "") in ("False", "0"),
                "priority": int((pr.get("eval") or pr.text or 16) if pr is not None else 16)}
        kids = _elems(arch) if arch is not None else []
        if role == "base":
            return (kids[0] if kids else None), info
        if len(kids) == 1 and kids[0].tag == "data":
            kids = _elems(kids[0])
        return kids, info
    return None, {}


def locate(arch, spec):                  # odoo/tools/template_inheritance.py locate_node
    if spec.tag == "xpath":
        try:
            nodes = arch.xpath(spec.get("expr") or "")
        except etree.XPathError:
            return None
        return nodes[0] if nodes and isinstance(nodes[0], etree._Element) else None
    if spec.tag == "field":
        return next((n for n in arch.iter("field") if n.get("name") == spec.get("name")), None)
    return next((n for n in arch.iter(spec.tag)
                 if all(n.get(a) == spec.get(a) for a in spec.attrib if a != "position")), None)


def _content(arch, spec, src):
    out = []
    for c in _elems(spec):
        if c.get("position") == "move":
            n = locate(arch, c)
            if n is not None and n.getparent() is not None:
                n.getparent().remove(n)
                out.append(n)
            continue
        n = copy.deepcopy(c)
        n.set(SRC, src)
        out.append(n)
    return out


def apply(arch, specs, src):
    """-> number of specs that did not locate (Odoo would refuse the view; here it is counted and skipped)."""
    missed = 0
    for spec in specs:
        if spec.tag == "data":
            missed += apply(arch, _elems(spec), src)
            continue
        node = locate(arch, spec)
        if node is None:
            missed += 1
            continue
        pos = spec.get("position", "inside")
        if pos == "attributes":
            names = ",".join(a.get("name") for a in spec.iter("attribute"))
            node.set(ATTRS, ";".join(filter(None, [node.get(ATTRS), f"{names}|{src}|{spec.sourceline}"])))
            for a in spec.iter("attribute"):
                name, val = a.get("name"), (a.text or "").strip()
                if a.get("add") or a.get("remove"):
                    # template_inheritance.py: the separator as written (" or " keeps its spaces), " " = any spaces
                    sep = a.get("separator", ",")
                    if MAJOR >= 18 and (name in PY_ATTRS or name.startswith("decoration-")):     # "(value) or (add)"
                        val = node.get(name) or ""
                        rm, op = a.get("remove"), sep.strip()
                        if rm and re.match(rf"^\(*{re.escape(rm)}\)*$", val):
                            val = ""
                        elif rm:
                            for pat in (f"({rm}) {op} ", f" {op} ({rm})", f"{rm} {op} ", f" {op} {rm}"):
                                if pat in val:
                                    val = val.replace(pat, "", 1)
                                    break
                        add = a.get("add")
                        node.set(name, f"({val}) {op} ({add})" if add and val else add or val)
                        continue
                    sep = None if sep == " " else sep
                    gone = {v.strip() for v in (a.get("remove") or "").split(sep)}
                    vals = [v.strip() for v in (node.get(name) or "").split(sep)]
                    vals = [v for v in vals if v not in gone] + [v.strip() for v in (a.get("add") or "").split(sep) if v.strip()]
                    node.set(name, (sep or " ").join(vals))
                elif val:
                    node.set(name, val)
                elif name in node.attrib:
                    del node.attrib[name]
        elif pos == "inside":
            node.extend(_content(arch, spec, src))
        elif pos == "after":
            for n in reversed(_content(arch, spec, src)):
                node.addnext(n)
        elif pos == "before":
            for n in _content(arch, spec, src):
                node.addprevious(n)
        elif pos == "replace":
            new = _content(arch, spec, src)
            parent = node.getparent()
            if parent is None:
                if new:                      # replacing the root: the arch becomes the new root's content
                    arch.clear()
                    arch.tag, arch.text = new[0].tag, new[0].text
                    arch.attrib.update(new[0].attrib)
                    arch.extend(_elems(new[0]))
                continue
            for n in new:
                node.addprevious(n)
            parent.remove(node)
    return missed


def build(target):
    arch, info0, applied, missed, skipped = None, {}, [], 0, set()
    for e in target["entries"]:
        if e["role"] == "self":
            skipped.discard(e["xid"])        # skipped as a primary child of its parent: here it IS the view
        elif e.get("parent") in skipped:
            skipped.add(e["xid"])
            continue
        got, info = find(e)
        if e["role"] == "base":
            if got is None:
                return None, {"error": f"base {e['xid']} not found in {e['file']}"}
            arch, info0 = copy.deepcopy(got), info
            arch.set(SRC, f"{e['xid']}|{e['file']}")
            continue
        if arch is None or got is None:
            continue
        if (info.get("primary") or info.get("inactive")) and e["role"] != "self":
            skipped.add(e["xid"])             # a primary copy is its own view; an inactive one (a website option) is off
            continue
        missed += apply(arch, got, f"{e['xid']}|{e['file']}")
        applied.append(e["xid"])
    return arch, {"applied": applied, "missed": missed, "priority": info0.get("priority", 16)}


def origin(node):
    n = node
    while n is not None and n.get(SRC) is None:
        n = n.getparent()
    xid, path = (n.get(SRC) if n is not None else "|").split("|", 1)
    return {"xid": xid, "file": path, "line": node.sourceline}


def show(node, limit=420):
    n = copy.deepcopy(node)
    for x in n.iter():
        for k in (SRC, ATTRS) if isinstance(x.tag, str) else ():
            x.attrib.pop(k, None)
    n.tail = None
    text = " ".join(etree.tostring(n, encoding="unicode").split())
    return text if len(text) <= limit else text[:limit] + " ..."


def ancestors(node):
    parts, n = [], node.getparent()
    while n is not None:
        key = next((f"[@{a}='{n.get(a)}']" for a in ("name", "id", "t-name") if n.get(a)), "")
        parts.insert(0, n.tag + key)
        n = n.getparent()
    return " > ".join(parts[-6:])


def studio_path(arch, node):
    """Odoo Studio's xpath for a node (web_studio/controllers/keyed_xml_differ.py _get_xpath): the nearest ancestor
    with an identifier that is unique in the arch, then one positional step per level, tag[n] (n counts the same-tag
    siblings before it, like the website editor's data-oe-xpath). No text, no class."""
    steps, n = [], node
    while n is not None:
        for k in ("name", "id", "t-name", "t-call", "t-field"):
            v = n.get(k)
            if n is not node and n is not arch and v and "'" not in v and len(arch.xpath(f"//{n.tag}[@{k}={_lit(v)}]")) == 1:
                return f"//{n.tag}[@{k}={_lit(v)}]" + "".join("/" + s for s in steps)
        par = n.getparent()
        if par is None:
            return "/" + "/".join([f"{n.tag}[1]"] + steps)
        steps.insert(0, f"{n.tag}[{1 + sum(1 for s in n.itersiblings(n.tag, preceding=True))}]")
        n = par
    return ""


def _flat(node):
    """The element children as the browser shows them: a <t> renders no tag, its children take its place."""
    out = []
    for k in _elems(node):
        out += _flat(k) if k.tag == "t" else [k]
    return out


def dom_match(arch, xp):
    """A path the picker counted in the page, //tag[@id='x']/ul[1]/li[2]: the anchor, then per step the n-th rendered
    child of that tag (t elements flattened). -> the arch nodes it lands on."""
    m = re.match(r"(//[\w-]+\[@[\w-]+=(?:'[^']*'|\"[^\"]*\")\])((?:/[\w-]+\[\d+\])+)$", xp)
    if not m:
        return []
    cur = arch.xpath(m.group(1))
    for tag, n in re.findall(r"/([\w-]+)\[(\d+)\]", m.group(2)):
        nxt = []
        for c in cur:
            same = [k for k in _flat(c) if k.tag == tag]
            if len(same) >= int(n):
                nxt.append(same[int(n) - 1])
        cur = list(dict.fromkeys(nxt))
    return cur


def refine(arch, xp, nodes):
    """Several matches: per node, the same xpath with one of its own (non-text) attributes, else under its nearest
    named / id ancestor, else Studio's anchor + position path (kept when it matches that node only). Odoo itself
    takes the first match."""
    out, tail = [], xp if xp.startswith("//") else "//" + xp       # under the ancestor at any depth
    for k, node in enumerate(nodes[:6]):
        found, a = None, node.getparent()
        for attr in ("id", "widget", "invisible", "groups"):      # its own attributes first (never @string: text)
            v = node.get(attr)
            if found is None and v and len(v) < 60 and "'" not in v and len(arch.xpath(f"{xp}[@{attr}={_lit(v)}]")) == 1:
                found = f"{xp}[@{attr}={_lit(v)}]"
        while a is not None and found is None:
            for key in [f"[@{k}={_lit(a.get(k))}]" for k in ("name", "id") if a.get(k) and "'" not in a.get(k)]:
                cand = f"//{a.tag}{key}{tail}"
                try:
                    hit = arch.xpath(cand)
                except etree.XPathError:
                    continue
                if len(hit) == 1 and hit[0] is node:
                    found = cand
                    break
            a = a.getparent()
        if found is None:
            sp = studio_path(arch, node)
            hit = arch.xpath(sp) if sp else []
            found = sp if len(hit) == 1 and hit[0] is node else f"({xp})[{k + 1}]"
        out.append({"xpath": found, "node": show(node), "where": ancestors(node), "depth": len(list(node.iterancestors())),
                    "attrs": {k: v for k, v in node.attrib.items() if k not in (SRC, ATTRS)}, "text": " ".join("".join(node.itertext()).split()),
                    **origin(node)})
    return out


def render(arch):
    """The final arch, one element per line (depth, open tag, its own text), and per line who put it there:
    [depth, tag text, "xid|file|line" of the extension that inserted it or "", ["names|xid|file|line" of attribute edits]]."""
    out = []

    def walk(n, d):
        # a long context / domain / options cut: the line's file:line has it whole
        attrs = " ".join(f'{k}="{" ".join(v.split()) if len(v) <= 60 else " ".join(v.split())[:57] + "..."}"'
                         for k, v in n.attrib.items() if k not in (SRC, ATTRS))
        text = " ".join((n.text or "").split())
        tag = f"<{n.tag}{' ' + attrs if attrs else ''}>" + (text[:80] + (" ..." if len(text) > 80 else "") if text else "")
        own = f"{n.get(SRC)}|{n.sourceline}" if n.get(SRC) and n.getparent() is not None else ""   # the base root: no mark
        out.append([d, tag, own, [a for a in (n.get(ATTRS) or "").split(";") if a]])
        for k in _elems(n):
            walk(k, d + 1)
    walk(arch, 0)
    return out


def closest(arch, xp, n=3):
    """No node matches: the nodes nearest to the xpath's last [@attr='value'] (same attribute, closest value; the
    same tag first), each with an xpath that matches it alone."""
    import difflib
    m = re.search(r"([\w*-]+)\[@([\w-]+)\s*=\s*['\"]([^'\"]*)['\"]\][^/]*$", xp)
    if not m:
        return []
    tag, attr, val = m.groups()
    nodes = [x for x in arch.iter() if isinstance(x.tag, str) and x.get(attr) is not None]
    rank = sorted(nodes, key=lambda x: (-difflib.SequenceMatcher(None, val, x.get(attr)).ratio(), x.tag != tag))
    out = []
    for x in rank[:n]:
        sp = f"//{x.tag}[@{attr}={_lit(x.get(attr))}]"
        sp = sp if len(arch.xpath(sp)) == 1 else studio_path(arch, x)
        out.append({"xpath": sp, "node": show(x, 160), **origin(x)})
    return out


def _lit(v):
    return f"'{v}'" if "'" not in v else f'"{v}"'


def run(job):
    global MAJOR
    MAJOR, results = job.get("major", 99), []
    for t in job["targets"]:
        arch, meta = build(t)
        res = {"label": t["label"], "kind": t["kind"], **meta}
        if arch is None:
            results.append(res)
            continue
        if t.get("vtype") and arch.tag != t["vtype"] and (t["vtype"], arch.tag) != ("list", "tree"):   # 17: <tree>
            continue
        res["root"] = arch.tag
        res["tcalls"] = list(dict.fromkeys(n.get("t-call") for n in arch.iter() if isinstance(n.tag, str)
                                           and n.get("t-call") and "{" not in n.get("t-call") and "$" not in n.get("t-call")))
        res["cands"] = []
        for xp, why in job["cands"]:
            try:
                nodes = dom_match(arch, xp[4:]) if xp.startswith("dom:") else \
                    [n for n in arch.xpath(xp) if isinstance(n, etree._Element)]
            except etree.XPathError as e:
                res["cands"].append({"xpath": xp, "why": why, "count": -1, "error": str(e)})
                continue
            c = {"xpath": xp, "why": why, "count": len(nodes)}
            if t.get("render") and not res.get("lines") and len(nodes) == 1:
                res["lines"] = render(nodes[0])          # resolved + xpath: only that node's part of the arch
            if len(nodes) == 1:
                c.update(node=show(nodes[0]), where=ancestors(nodes[0]), studio=studio_path(arch, nodes[0]), **origin(nodes[0]))
            elif not nodes and job.get("closest"):
                c["closest"] = closest(arch, xp)
            elif nodes and not xp.startswith("dom:"):
                c["refined"] = refine(arch, xp, nodes)
                c["nodes"] = [dict(node=show(n, 160), **origin(n)) for n in nodes[:4]]
            res["cands"].append(c)
        if t.get("render") and not job["cands"]:
            res["lines"] = render(arch)
        results.append(res)
    return results


if __name__ == "__main__":
    print(json.dumps(run(json.load(sys.stdin))))
