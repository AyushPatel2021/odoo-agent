"""Self-check: python3 -m odoo_agent.verify_traps

Traps a warranty-style module falls into. All are generic (same in Odoo 17 to 20) and silent on core:

  context-today   bare `context_today` in a view expression: a FUNCTION in the web client (py_builtin.js), comparing
                  it throws and the whole list shows "Oops!"
  portal-image    a portal page shows an attachment through /web/image or /web/content with no access_token: portal
                  users cannot read ir.attachment (base ir.access rows), the picture answers 403
  draft-number    the .name of an account.move the same method created and did not post, put in a message: a draft
                  entry has no number yet ("credit note False created")
  attf-dict       a dict / set literal right after #{ or {{ in a t-attf-* value: the format string is not nested, the
                  page crashes at render (TokenError)
"""
import os
import re

VIEW_EXPR = re.compile(r'''\b(?:decoration-\w+|invisible|readonly|required|column_invisible)\s*=\s*"([^"]*)"''')
BARE_TODAY = re.compile(r"\bcontext_today\b(?!\s*\()")
# odoo/tools/translate.py FORMAT_REGEX: #\{(.+?)\} ends at the FIRST }, so a dict breaks it; {{ (.+?) }} ends at the
# first }} and core uses {{ {...}[key] }} safely (pos_appointment calendar_event_views.xml)
ATTF_DICT = re.compile(r'''\bt-attf-[\w-]+\s*=\s*"[^"]*?#\{\s*\{''')
# an attachment by id (not /web/image/<model.name>/..., a record field such as a product picture)
ATT_URL = re.compile(r"/web/(?:image|content)/(?![a-z_]+\.[a-z_.]+/)")
TEMPLATE = re.compile(r"<template\b[^>]*>.*?</template>", re.S)


def _xml(lines, added):
    out = []
    text = "\n".join(lines)
    for ln in sorted(added):
        code = lines[ln - 1] if ln <= len(lines) else ""
        if "<!--" in code:
            continue
        if any(BARE_TODAY.search(v) for v in VIEW_EXPR.findall(code)):
            out.append((ln, "ERROR", "context-today", "context_today without () in a view expression: in the web "
                        "client it is a function, comparing it crashes the whole view (\"Oops!\"). Use today "
                        "(a date string), e.g. decoration-danger=\"deadline < today\""))
        if ATTF_DICT.search(code):
            out.append((ln, "ERROR", "attf-dict", "a dict literal right after #{ in a t-attf-* value: the "
                        "first } closes the expression and the page crashes at render (TokenError). t-set the value "
                        "first, then use #{the_value} (or write {{ {...}[key] }}, which ends at }})"))
    for m in TEMPLATE.finditer(text):
        body = m.group(0)
        if not re.search(r"portal", body[:300]) and 't-call="portal.' not in body:
            continue
        # a token anywhere in the template (message_thread token=...) would hide a tokenless photo link:
        # only each URL's own line (and the next, for a wrapped attribute) counts; every URL
        bad = [ln for ln in (text.count("\n", 0, m.start() + u.start()) + 1 for u in ATT_URL.finditer(body))
               if "access_token" not in " ".join(lines[ln - 1:ln + 1])]
        if not bad:
            continue
        ln = bad[0]
        if ln in added:
            out.append((ln, "ERROR", "portal-image", "a portal page shows an attachment through /web/image or "
                        "/web/content with no access_token: portal users cannot read ir.attachment, the picture "
                        "answers 403. Give the attachments a token in the controller "
                        "(attachment_ids.sudo().generate_access_token()) and add ?access_token=... to the URL, like "
                        "project's portal task page"))
    return out


def _py(lines, added):
    out = []
    text = "\n".join(lines)
    # one block per method: from a def to the next def at the same or a lower indent
    for m in re.finditer(r"^( *)def \w+\(.*?(?=^\1def |^\S|\Z)", text, re.S | re.M):
        body = m.group(0)
        start = text.count("\n", 0, m.start()) + 1
        for c in re.finditer(r"^\s*(\w+)\s*=\s*[^\n]*(?:\[['\"]account\.move['\"]\][^\n]*\.create\(|_reverse_moves\()",
                             body, re.M):
            var = c.group(1)
            if re.search(rf"\b{var}\.(?:action_post|_post)\(", body):
                continue
            use = re.search(rf"\{{\s*{var}\.name\s*\}}|%\s*\(?\s*{var}\.name\b|,\s*{var}\.name\s*\)", body)
            if use:
                ln = start + body.count("\n", 0, use.start())
                if ln in added:
                    out.append((ln, "WARN", "draft-number", f"{var} is an account.move this method creates and does "
                                "not post: a draft entry has no number, the message says 'False' or '/'. Use "
                                f"{var}.display_name (shows 'Draft Credit Note (* 12)')"))
    return out


# ── layout traps that only a screenshot shows ──
class _El:
    def __init__(self, tag, attrib, line, parent):
        self.tag, self.attrib, self.line, self.parent = tag, attrib, line, parent
        self.children, self.text = [], ""

    def cls(self):
        return self.attrib.get("class", "").split()

    def iter(self):
        yield self
        for c in self.children:
            yield from c.iter()

    def all_text(self):
        return self.text + "".join(c.all_text() for c in self.children)


def _tree(text):
    """A tiny expat tree with line numbers (no lxml on the tool's python)."""
    import xml.parsers.expat
    root = _El("#root", {}, 1, None)
    cur = [root]
    p = xml.parsers.expat.ParserCreate()

    def start(tag, attrib):
        el = _El(tag, attrib, p.CurrentLineNumber, cur[-1])
        cur[-1].children.append(el)
        cur.append(el)
    p.StartElementHandler = start
    p.EndElementHandler = lambda tag: cur.pop()
    p.CharacterDataHandler = lambda data: setattr(cur[-1], "text", cur[-1].text + data)
    try:
        p.Parse(text, True)
    except xml.parsers.expat.ExpatError:
        return None
    return root


def _dynamic(el):
    return any(k.startswith("t-") for e in el.iter() for k in e.attrib)


COL = re.compile(r"^col(-\w+)?(-\d+)?$")
WHITE = re.compile(r"(?<![\w-])color\s*:\s*(#fff\b|#ffffff\b|white\b|rgb\(\s*255\s*,\s*255\s*,\s*255\s*\))", re.I)


def _layout(lines, added, moddir, vfs=None):
    root = _tree("\n".join(lines))
    if root is None:
        return []
    out = []
    legal = os.path.basename(moddir or "").startswith("l10n_")       # government paper forms keep blanks
    printed = _report_frame(root, added, moddir, vfs, [] if legal else out)
    for tpl in (e for e in root.iter() if e.tag == "template" or (e.tag == "field" and e.attrib.get("type") == "xml")):
        calls = {e.attrib.get("t-call", "") for e in tpl.iter()} | {tpl.attrib.get("inherit_id", "")}
        report = any(c.startswith(("web.external_layout", "web.internal_layout", "web.basic_layout")) for c in calls)
        # web.basic_layout has no company header / footer to clash with: labels, badges and cards draw their own
        # frame there (an insurance card's pill outline was restyled for this warning)
        basic = any(c.startswith("web.basic_layout") for c in calls) and not any(
            c.startswith(("web.external_layout", "web.internal_layout")) for c in calls)
        if (report or tpl.attrib.get("id", "").split(".")[-1] in printed) and not legal and not basic:
            _report_borders(tpl, out)
        portal = any(c.startswith(("portal.portal_layout", "portal.portal_sidebar")) for c in calls)
        for el in tpl.iter():
            if "position" in el.attrib:       # an inheritance spec is a selector, not printed content (l10n_hu_edi)
                continue
            c = el.cls()
            if report and not legal and el.tag == "div" and "row" in c:
                cols = [k for k in el.children if any(COL.match(x) for x in k.cls())]
                boxed = [k for k in cols if any(t.tag == "table" and "table" in t.cls() and "table-borderless" not in t.cls()
                                                for t in k.iter())]
                if len(cols) >= 2 and boxed and not any(x.startswith("offset-") for k in cols for x in k.cls()):
                    out.append((el.line, "WARN", "report-gutter", "PDF columns have no gutter: wkhtmltopdf ignores "
                                "Bootstrap 5 CSS variables, so the bordered table touches the next column. Put the "
                                "table full width, make it table-borderless, or use col-5 offset-1 (stock picking report)"))
            if report and not legal:
                blank_box = any(x.startswith("border") for x in c) and "height" in el.attrib.get("style", "") \
                    and not el.children and not el.text.strip() and not _dynamic(el)
                sign_line = "border-top" in c and el.all_text().strip() and not _dynamic(el)
                if blank_box or sign_line:
                    out.append((el.line, "WARN", "report-blank", "a print-only blank (empty box or signature line) "
                                "nobody fills in: core prints a signature only when the record has one "
                                "(sale report: t-if=\"doc.signature\"). Keep it only if the request asks for a paper form"))
            if portal and ("progress" in c or any(re.fullmatch(r"m[tbsexy]?-n[1-5]", x) for x in c)):
                out.append((el.line, "WARN", "portal-stepper", "a hand-made status stepper / negative margin on a "
                            "portal page: it drifts over its box on narrow screens. Core portal pages show the state as "
                            "one badge next to the record name (helpdesk tickets_followup)"))
                break
            if "o_row" in c:
                kids = el.children
                for i, k in enumerate(kids[1:], 1):
                    words = [w for w in re.findall(r"[^\W\d_]{2,}", k.all_text())]
                    if k.tag == "span" and kids[i - 1].tag == "field" and len(words) >= 4 \
                            and not any(x.tag == "field" for x in kids[i + 1:]) \
                            and "boolean" not in kids[i - 1].attrib.get("widget", ""):
                        out.append((k.line, "WARN", "orow-sentence", "a sentence after a value in an o_row overlaps "
                                    "or wraps in a narrow column: keep a one word unit and move the explanation to "
                                    "the field's help="))
    for rec in (e for e in root.iter() if e.tag == "record" and e.attrib.get("model") == "mail.template"):
        for body in (f for f in rec.children if f.tag == "field" and f.attrib.get("name") == "body_html"):
            for el in body.iter():
                st = el.attrib.get("style", "")
                if WHITE.search(st) and "display: none" not in st.replace("display:none", "display: none"):
                    up, bg = el, False
                    while up is not None and up is not body:
                        bg = bg or re.search(r"background|bgcolor", up.attrib.get("style", "")) or "bgcolor" in up.attrib
                        up = up.parent
                    if not bg:
                        out.append((el.line, "WARN", "mail-white", "white text with no background in an e-mail: "
                                    "unreadable in every mail client. (White text in the CHATTER for one user only is "
                                    "the browser's color_scheme=dark cookie, not the module.)"))
    return [f for f in out if f[0] in added]



def check_traps(ix, path, lines, added, moddir=None, vfs=None):
    if "/tests/" in path:
        return []
    if path.endswith(".xml"):
        return _xml(lines, added) + _layout(lines, added, moddir, vfs)
    if path.endswith(".py"):
        return _py(lines, added)
    return []


# ── report frame (an AI-written report that draws its own page and table borders):
# a printed report goes through web.html_container (report_layout: assets, one page per record) and a layout
# (external_layout: company header / footer and paper format), its tables use the table classes ──
LAYOUTS = ("web.external_layout", "web.internal_layout", "web.basic_layout")
# a full box (border: / border="1"): core draws one-sided lines inline (account hash report thead) but no grids
BORDER_CSS = re.compile(r"(?<![\w-])border\s*:(?!\s*(?:0|none))", re.I)
STYLE_TABLE = re.compile(r"\b(?:table|td|th|tr)\b[^{}]*\{[^}]*(?<![\w-])border\s*:(?!\s*(?:0|none))", re.I)
TABLE_TAGS = ("table", "thead", "tbody", "tr", "td", "th")


def _module_trees(moddir, vfs):
    for r, ds, fs in os.walk(moddir or "/nonexistent"):
        ds[:] = [d for d in ds if d not in ("tests", "static", "node_modules")]
        for f in fs:
            if f.endswith(".xml"):
                p = os.path.join(r, f)
                t = _tree("\n".join(vfs[p]) if vfs and p in vfs else open(p, encoding="utf-8", errors="ignore").read())
                if t is not None:
                    yield t


def _report_frame(root, added, moddir, vfs, out):
    """Templates of this file a report of the module prints (and the module templates they call); a printed one that
    reaches no web.html_container + layout gets a report-frame WARN."""
    mod = os.path.basename(moddir or "")
    if mod == "web":                                  # the frame itself
        return set()
    trees = list(_module_trees(moddir, vfs)) or [root]
    tpls, bound = {}, set()
    for t in [root] + trees:                       # this file first: its line numbers, its edited text
        for e in t.iter():
            if e.tag == "template" and e.attrib.get("id"):
                tpls.setdefault(e.attrib["id"].removeprefix(mod + "."), e)
            # PDF reports only: a qweb-text / qweb-html / xml export has no page to frame (l10n_be 281.50 xml)
            if e.tag == "report" and e.attrib.get("name") and e.attrib.get("report_type", "qweb-pdf") == "qweb-pdf":
                bound.add(e.attrib["name"].removeprefix(mod + "."))
            if e.tag == "record" and e.attrib.get("model") == "ir.actions.report":
                vals = {f.attrib.get("name"): f.text.strip() for f in e.children if f.tag == "field"}
                if vals.get("report_name") and vals.get("report_type", "qweb-pdf") == "qweb-pdf":
                    bound.add(vals["report_name"].removeprefix(mod + "."))
    mine = {e.attrib.get("id", "").removeprefix(mod + ".") for e in root.iter() if e.tag == "template"}
    printed = set()
    for b in sorted(bound & set(tpls)):
        seen, todo, ext = set(), [b], set()
        while todo:
            t = todo.pop()
            if t in seen:
                continue
            seen.add(t)
            for e in tpls[t].iter():
                c = e.attrib.get("t-call", "")
                short = c.removeprefix(mod + ".")
                if short in tpls:
                    todo.append(short)
                elif c:
                    ext.add(c)
        printed |= seen
        # core labels / badges / tickets print through html_container or basic_layout alone (stock_rule, mo_overview,
        # hr badge): only a template reaching NONE of the frame templates draws its own page
        # an empty <template id="x"/> is a shell: the PDF comes from Python (stock_delivery shipping_reports.xml,
        # _render_qweb_pdf returns the carrier's label attachments), there is no page to frame
        shell = not tpls[b].children and not (tpls[b].text or "").strip()
        if b in mine and tpls[b].line in added and not shell and not any(not c.startswith("web.") or "{" in c for c in ext) \
                and not any(c in ("web.html_container", "web.report_layout") or c.startswith(LAYOUTS) for c in ext):
            out.append((tpls[b].line, "WARN", "report-frame", f"report template {b} goes through none of "
                        "web.html_container, web.external_layout (or internal_layout / basic_layout): the PDF has no "
                        "report assets, company header / footer or paper format margins. Core: "
                        "<t t-call=\"web.html_container\"><t t-foreach=\"docs\" t-as=\"o\"><t t-call=\"web.external_"
                        "layout\">... (sale/report/ir_actions_report_templates.xml)"))
    return {t for t in printed if t in mine}


def _report_borders(tpl, out):
    for el in tpl.iter():
        if (el.tag == "style" and STYLE_TABLE.search(el.text)) or (el.tag in TABLE_TAGS and (
                el.attrib.get("border", "0") not in ("0", "") or BORDER_CSS.search(el.attrib.get("style", "")))):
            out.append((el.line, "WARN", "report-border", "a report that draws its own borders (border= / inline "
                        "border CSS): it clashes with the company layout and the other reports. Use the table classes "
                        "core reports use: <table class=\"table table-sm o_main_table\"> (sale/report/"
                        "ir_actions_report_templates.xml), table-borderless for none, border-top / border-bottom "
                        "classes for one line"))
            return


if __name__ == "__main__":
    xml = ['<list decoration-danger="response_deadline &lt; context_today">',
           '<list decoration-danger="d &lt; context_today().strftime(\'%Y-%m-%d\')">',
           '<span t-attf-class="badge #{ {\'new\': \'a\'}.get(s) }"/>',
           '<template id="portal_claim"><t t-call="portal.portal_layout">',
           '<img t-attf-src="/web/image/#{att.id}/300x300"/>', '</t></template>',
           '<template id="portal_ok"><t t-call="portal.portal_layout">',
           '<img t-attf-src="/web/image/#{att.id}?access_token=#{att.access_token}"/>',
           '<img t-attf-src="/web/image/product.product/#{p.id}/image_128"/>', '</t></template>']
    got = [(f[0], f[2]) for f in check_traps(None, "/m/views/v.xml", xml, set(range(1, 11)))]
    assert sorted(got) == [(1, "context-today"), (3, "attf-dict"), (5, "portal-image")], got
    py = ["class C:", "    def refund(self):",
          "        move = self.env['account.move'].create({'move_type': 'out_refund'})",
          "        self.message_post(body=_('Draft credit note %s created', move.name))",
          "    def posted(self):", "        move = self.env['account.move'].create({})", "        move.action_post()",
          "        self.message_post(body=f'{move.name} posted')"]
    got = [(f[0], f[2]) for f in check_traps(None, "/m/models/c.py", py, set(range(1, 9)))]
    assert got == [(4, "draft-number")], got
    ui = ['<odoo>', '<template id="r"><t t-call="web.external_layout">',
          '<div class="row"><div class="col-6"><table class="table table-sm"><tr><td t-out="o.name"/></tr></table></div>',
          '<div class="col-6"><p>Resolution</p></div></div>',
          '<div class="border rounded" style="height: 140px;"/>',
          '<div class="border-top border-dark pt-1">Technician</div>',
          '<div class="row"><div class="col-6"><table class="table"/></div><div class="col-5 offset-1"/></div>',
          '<span t-attf-class="o_kanban_color_#{x} {{ {\'a\': \'b\'}[s] }}"/>',
          '</t></template>',
          '<template id="p"><t t-call="portal.portal_layout"><div class="progress mb-n3"/></t></template>',
          '<record id="v" model="ir.ui.view"><field name="arch" type="xml"><form><div class="o_row">',
          '<field name="min_margin"/><span>% minimum margin for commission</span></div>',
          '<div class="o_row"><field name="rate"/><span>%</span></div></form></field></record>',
          '<record id="m" model="mail.template"><field name="body_html" type="html">',
          '<div><p style="color: #ffffff;">Hello</p><p style="background: #000; color: white">ok</p></div></field></record>',
          '</odoo>']
    got = sorted((f[0], f[2]) for f in check_traps(None, "/m/report/r.xml", ui, set(range(1, len(ui) + 1)), "/m", {}))
    assert got == [(3, "report-gutter"), (5, "report-blank"), (6, "report-blank"), (10, "portal-stepper"),
                   (12, "orow-sentence"), (15, "mail-white")], got
    print("ok")
