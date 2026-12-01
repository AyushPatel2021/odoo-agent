"""`edited [module ...] [--db NAME]`: views and e-mail templates edited in the database (from the UI) that differ
from their XML source. A code change or a reinstall of such a record overwrites the edit: a company's address and
logo typed into a report layout, a template's wording a user changed. Read only.
  views:     ir.ui.view rows Odoo marked arch_updated (edited outside a module load)
  templates: mail.template rows whose subject / body / addresses differ from the <record> in their XML file
"""
import html
import json
import os
import re
import xml.etree.ElementTree as ET

from . import live

FIELDS = ("subject", "body_html", "email_from", "email_to", "email_cc", "partner_to", "reply_to")


def _norm(v):
    """What a user edits: the words, and the images, links and expressions shown (src, href, t-out ...), in order.
    Not the markup around them: Odoo adds data-o-mail-quote attributes and drops wrappers when it loads a template,
    every untouched template differed. Entities, whitespace and the jsonb translation wrapper do not count."""
    if v is None:
        return ""
    if isinstance(v, dict):
        v = v.get("en_US") or next(iter(v.values()), "")
    v = re.sub(r"<!--.*?-->", "", html.unescape(str(v)), flags=re.S)     # comments (the XML parser drops them)
    keep = lambda tag: " ".join(re.findall(r'\b(?:src|href|alt|t-out|t-esc|t-if|t-elif|t-foreach|t-att-\w+|t-attf-\w+)='
                                           r'"([^"]*)"', tag))
    return re.sub(r"\s+", "", re.sub(r"<[^>]*>", lambda m: keep(m.group(0)), v))


def _xml_fields(path, start, end):
    """{field: text} of the <record> at path:start-end (an html field: its inner markup)."""
    try:
        seg = "\n".join(open(path, encoding="utf-8", errors="ignore").read().split("\n")[start - 1:end])
        rec = ET.fromstring(seg.strip())
    except (OSError, ET.ParseError):
        return None
    out = {}
    for f in rec.findall("field"):
        name = f.get("name")
        if name in FIELDS:
            inner = (f.text or "") + "".join(ET.tostring(c, encoding="unicode") for c in f)
            out[name] = inner
    return out


def run(ix, card, args):
    db = (card[0].get("db") if card else None) or getattr(ix, "db", None)
    if not db or db == "?":
        print("odoo-agent edited: no database (the project card's db, or --db NAME)")
        return 1
    mods = [a for a in args if not a.startswith("-")]
    where = (" and d.module in (" + ",".join("'" + re.sub(r"\W", "", m) + "'" for m in mods) + ")") if mods else ""
    views = live.psql(db, "select d.module || '.' || d.name, coalesce(v.name, ''), coalesce(u.login, ''), "
                          "to_char(v.write_date, 'YYYY-MM-DD') from ir_ui_view v join ir_model_data d "
                          "on d.model = 'ir.ui.view' and d.res_id = v.id left join res_users u on u.id = v.write_uid "
                          f"and v.write_uid != 1 where v.arch_updated{where} order by 1")
    if views is None:
        print(f"odoo-agent edited: cannot read database {db}")
        return 1
    found, older = [], []
    for line in filter(None, views.split("\n")):
        xid, name, login, day = line.split("|", 3)
        src = next(iter(ix.q("select file, line from records where xid = ?", (xid,))), None)
        found.append(f"view      {xid}  ({name}): edited in the UI" + (f" by {login} on {day}" if login else "")
                     + (f"; source {ix.rel(src[0])}:{src[1]}" if src else ""))
    cols = ", ".join(f"t.{c}" for c in FIELDS)
    # write_uid: a data load or a script writes as the superuser (1); an edit in the UI as the person who made it
    rows = live.psql(db, f"select json_build_object('xid', d.module || '.' || d.name, 'v', json_build_array({cols}), "
                         "'by', (select login from res_users where id = t.write_uid and t.write_uid != 1), "
                         "'day', to_char(t.write_date, 'YYYY-MM-DD')) "
                         "from mail_template t join ir_model_data d on d.model = 'mail.template' and d.res_id = t.id"
                         f" where true{where} order by d.module, d.name") or ""
    for line in filter(None, rows.split("\n")):
        r = json.loads(line)
        src = next(iter(ix.q("select file, line, end from records where xid = ?", (r["xid"],))), None)
        xml = _xml_fields(*src) if src and src[0] and os.path.isfile(src[0]) else None
        if xml is None:
            continue
        diff = [f for f, v in zip(FIELDS, r["v"]) if f in xml and _norm(v) != _norm(xml[f])]
        if diff and r.get("by"):
            found.append(f"template  {r['xid']}: {', '.join(diff)} edited by {r['by']} on {r['day']} "
                         f"(differ from {ix.rel(src[0])}:{src[1]})")
        elif diff:
            older.append(f"template  {r['xid']}: {', '.join(diff)} differ from {ix.rel(src[0])}:{src[1]} (last written "
                         f"by the superuser on {r['day']}: a module's data, a script or an older version of that file)")
    print(f"# edited in database {db} and different from their XML source ({len(found)})")
    if not found:
        print("  none: no view or e-mail template edited by a user")
    for f in found:
        print("  " + f)
    if older:
        print(f"\n# different, but not edited in the UI ({len(older)}): written by a module, a script or an older file")
        for f in older[:15]:
            print("  " + f)
        if len(older) > 15:
            print(f"  ... and {len(older) - 15} more")
    if not found:
        return 0
    print("\nA change of these records in code (or a reinstall) overwrites what was edited here: carry the edit into "
          "the XML first, or leave these records alone (noupdate records are kept on -u unless a module unlocks them)")
    return 0
