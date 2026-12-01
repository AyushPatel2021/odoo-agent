"""`mail preview <template> <record> [--html FILE] [--shot [FILE.png]]`: an e-mail template rendered on one record,
without the UI: subject, from / to / cc / reply-to (the partners by name and address) and the body as text.
  <template>  its xml id (stock.mail_template_data_delivery_confirmation) or id
  <record>    the record's id, or a name searched on the template's model (S00042)
  --html F    the rendered body as an HTML file too;  --shot [F]  a PNG of the body (headless Chrome)
Read only: the render runs in a transaction that is rolled back (nothing is sent, nothing is saved).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

from . import live

SCRIPT = r'''
import json
from odoo.tools import html2plaintext
TPL, REC = %(tpl)s, %(rec)s
out = {}
try:
    t = env.ref(TPL) if not str(TPL).isdigit() else env["mail.template"].browse(int(TPL))
    if t._name != "mail.template" or not t.exists():
        raise ValueError("%%s is no mail.template" %% TPL)
    Model = env[t.model]
    rid = int(REC) if str(REC).isdigit() else None
    if rid is None:
        hit = Model.name_search(REC, limit=2)
        if not hit:
            raise ValueError("no %%s record matches %%r" %% (t.model, REC))
        rid = hit[0][0]
    rec = Model.browse(rid).exists()
    if not rec:
        raise ValueError("%%s %%s does not exist" %% (t.model, rid))
    fields = ["subject", "body_html", "email_from", "email_to", "email_cc", "partner_to", "reply_to"]
    vals = t._generate_template([rid], fields)[rid] if hasattr(t, "_generate_template") else t.generate_email(rid, fields)
    partners = env["res.partner"].browse(vals.get("partner_ids") or [])
    body = vals.get("body_html") or ""
    out = {"template": t.display_name, "xmlid": t.get_external_id().get(t.id, ""), "model": t.model, "record": rec.display_name,
           "rid": rid, "subject": vals.get("subject") or "", "from": vals.get("email_from") or "",
           "to": ", ".join(filter(None, [vals.get("email_to") or ""] + ["%%s <%%s>" %% (p.name, p.email or "no e-mail") for p in partners])),
           "cc": vals.get("email_cc") or "", "reply_to": vals.get("reply_to") or "",
           "lang": t._render_lang([rid]).get(rid) or "", "html": str(body), "text": html2plaintext(str(body))}
except Exception as e:  # noqa: BLE001
    out = {"error": "%%s: %%s" %% (type(e).__name__, e)}
env.cr.rollback()
print("MAILPREVIEW " + json.dumps(out, default=str))
'''


def _opt(args, name):
    """--html FILE / --shot [FILE.png]: the value, "" for a bare --shot, None when absent (taken out of args)."""
    if name not in args:
        return None
    i = args.index(name)
    args.pop(i)
    if i < len(args) and not args[i].startswith("--") and (name == "--html" or args[i].endswith(".png")):
        return args.pop(i)
    return ""


def shot(html, out):
    """A PNG of an HTML body with headless Chrome; its profile folder goes with it."""
    exe = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    if not exe:
        return "no Chrome on PATH (google-chrome / chromium): no screenshot"
    tmp = tempfile.mkdtemp(prefix="oa-mail-")
    try:
        page = os.path.join(tmp, "mail.html")
        open(page, "w", encoding="utf-8").write('<meta charset="utf-8"><body style="margin:16px;font-family:sans-serif">'
                                                + html + "</body>")
        subprocess.run([exe, "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={tmp}/profile",
                        "--hide-scrollbars", "--window-size=900,1400", f"--screenshot={out}", "file://" + page],
                       capture_output=True, timeout=60, start_new_session=True)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"screenshot failed: {e}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out if os.path.exists(out) else "screenshot failed"


def run(src, card, args):
    args = list(args)
    if not args or args[0] != "preview" or len(args) < 3:
        print(__doc__)
        return 2
    html_out, png = _opt(args, "--html"), _opt(args, "--shot")
    tpl, rec = args[1], args[2]
    res = live.shell(src, card, SCRIPT % {"tpl": json.dumps(tpl), "rec": json.dumps(rec)}, "MAILPREVIEW ", "mail preview")
    if res.get("error"):
        print(f"odoo-agent mail preview: {res['error']}")
        return 1
    print(f"# {res['template']} ({res['xmlid'] or res['model']}) on {res['model']} {res['rid']} \"{res['record']}\""
          + (f", in {res['lang']}" if res["lang"] else "") + " (rendered, not sent)")
    for k, label in (("subject", "Subject"), ("from", "From"), ("to", "To"), ("cc", "Cc"), ("reply_to", "Reply-To")):
        if res[k]:
            print(f"{label + ':':<10} {res[k]}")
    print("\n" + res["text"].strip())
    if html_out:
        open(html_out, "w", encoding="utf-8").write(res["html"])
        print(f"\nhtml: {html_out}")
    if png is not None:
        out = png or os.path.join(tempfile.gettempdir(), "mail-preview-%s.png" % res["rid"])
        print(f"screenshot: {shot(res['html'], out)}")
    return 0
