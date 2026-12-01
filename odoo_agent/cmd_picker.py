"""`odoo-agent picker`: the Odoo Lens bookmarklet (odoo_agent/picker/picker.js). Prints the bookmarklet and
writes a page with a link to drag onto the bookmarks bar; on any Odoo 17 to 20 page a click on it starts the picker:
hover shows the element, a click copies a context pack for an AI agent (Esc cancels)."""
import os
import re
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))


def build():
    # the Lens build: the first 7 of picker.js's sha1; every pick prints it ("lens build: ..."), the panel shows it
    import hashlib
    return hashlib.sha1(open(os.path.join(HERE, "picker", "picker.js"), "rb").read()).hexdigest()[:7]


def source():
    src = open(os.path.join(HERE, "picker", "picker.js"), encoding="utf-8").read()
    # every pick names the build, so a stale bookmark shows
    return src.replace("__PICKER_BUILD__", build())


def bookmarklet():
    src = source()
    # comments out (a bookmarklet is one line: a // comment would swallow the rest of the code), indentation, and the
    # comment at the end of a code line (" // why"), never inside a string or a template literal running over lines:
    # the link is tens of thousands of chars and Firefox caps a bookmark URL near 64k (tests/test_picker.py runs
    # every check on this body too)
    lines, tick = [], 0
    for ln in src.splitlines():
        s = ln.strip()
        if not s or (not tick and s.startswith("//")):
            continue
        i, pre = s.find(" // "), re.sub(r"\\.", "", s[:max(s.find(" // "), 0)])
        if i > 0 and not tick and not any(pre.count(q) % 2 for q in "'\"`"):
            s = s[:i].rstrip()
        tick = (tick + re.sub(r"\\.", "", s).count("`")) % 2
        # a line that ends a statement, opens a block or continues a list goes on the same line as the next one (a
        # space, where a newline costs 3 chars as %0A): no semicolon insertion can differ there. Never inside a
        # template literal (its newlines are text) nor after a // left in a string or a comment
        lines.append(s + (" " if not tick and s[-1] in ";{," and "//" not in s else "\n"))
    body = "".join(lines).rstrip()
    return "javascript:" + urllib.parse.quote(body, safe="(){}[];,.=:+-*/!?&|<>'\"`$_@#%^~ ")


def run(args):
    link = bookmarklet()
    out = os.path.join(__import__("odoo_agent.disk_cache", fromlist=["x"]).BASE, "picker.html")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    # the page is odoo_agent/picker/page.html (the odoo-agent look, self-contained); {{LINK}} = the bookmarklet
    page = open(os.path.join(HERE, "picker", "page.html"), encoding="utf-8").read()
    open(out, "w", encoding="utf-8").write(page.replace("{{BUILD}}", build()).replace("{{LINK}}", link.replace("&", "&amp;").replace('"', "&quot;")))
    print(f"odoo-agent picker: open file://{out} and drag 'Odoo Lens' onto the bookmarks bar ({len(link)} chars)")
    if "--print" in args:
        print(link)
    return 0
