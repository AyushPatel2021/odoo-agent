"""Run: python3 tests/test_session_tools.py  (the tools asked for after an e-mail ticket session: noupdate-override,
`edited`, who started a server, the safe shell's guards, `mail preview` options, `ui download --find`)."""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_edited, cmd_mail, cmd_shell, cmd_ui, live  # noqa: E402

# edited: what a user edits counts (words, images, expressions), not what Odoo adds when it loads a template
xml = '<div><p>Hello <t t-out="object.name"/>,</p><!-- a note with > inside --><img src="/logo.png"/></div>'
db = '<p data-o-mail-quote="1">Hello  <t t-out="object.name" data-o-mail-quote="1"></t>,</p>\n<img src="/logo.png">'
assert cmd_edited._norm({"en_US": db}) == cmd_edited._norm(xml)
assert cmd_edited._norm({"en_US": db.replace("Hello", "Hi")}) != cmd_edited._norm(xml)
assert cmd_edited._norm({"en_US": db.replace("/logo.png", "/other.png")}) != cmd_edited._norm(xml)
print("ok: edited compares what a user edits")


# who started a server: the agent's mark in its environment, else unknown when detached
def started(env):
    p = subprocess.Popen(["sleep", "30"], env=env, start_new_session=True)
    try:
        time.sleep(0.2)
        return live.started_by(p.pid)
    finally:
        p.kill()
        p.wait()


base = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX_", "OA_UI", "ANTIGRAV", "SNAP"))}
assert started(dict(base, CLAUDECODE="1", CLAUDE_CODE_SESSION_ID="abcdef1234")).startswith("an agent: Claude Code (session abcdef12")
assert started(dict(base, CODEX_THREAD_ID="x")) == "an agent: Codex"
assert started(dict(base, OA_UI_CONF="{}")) == "odoo-agent's ui engine"
print("ok: started by")

# the safe shell: mail and print jobs are recorded, not sent; other web calls go through
ns = {}


class MailServer:
    def send_email(self, message, **kw):
        raise AssertionError("a real send")

    def connect(self, *a, **kw):
        raise AssertionError("a real SMTP connection")


ns["env"] = {"ir.mail_server": MailServer()}
exec(cmd_shell.PRE + cmd_shell.NO_MAIL + cmd_shell.NO_PRINT, ns)          # noqa: S102
MailServer().send_email({"To": "a@b.c", "Subject": "Hi"})
MailServer().connect().send_message({"To": "d@e.f", "Subject": "Queued"})
import requests  # noqa: E402
assert requests.post("https://api.printnode.com/printjobs", json={}).status_code == 201
blocked = ns["_oa_blocked"]
assert any("a@b.c" in b for b in blocked) and any("d@e.f" in b for b in blocked) and any("printnode" in b for b in blocked), blocked
print("ok: shell --no-mail --no-print")

# mail preview options
a = ["preview", "t", "r", "--html", "x.html", "--shot"]
assert cmd_mail._opt(a, "--html") == "x.html" and cmd_mail._opt(a, "--shot") == "" and a == ["preview", "t", "r"]
a = ["preview", "t", "--shot", "o.png", "r"]
assert cmd_mail._opt(a, "--shot") == "o.png" and a == ["preview", "t", "r"]
assert cmd_mail._opt(["preview"], "--shot") is None
print("ok: mail preview options")

# ui download --find: a PNG of the PDF's part that starts at the text (a PDF made by Chrome here)
exe = shutil.which("google-chrome") or shutil.which("chromium")
if exe and shutil.which("pdftotext") and shutil.which("pdftoppm"):
    tmp = tempfile.mkdtemp()
    try:
        page = os.path.join(tmp, "r.html")
        open(page, "w").write("<h1>Order S1</h1>" + "<p>line</p>" * 20 + "<h2>Remaining Products</h2><p>Desk 2</p>")
        pdf = os.path.join(tmp, "r.pdf")
        subprocess.run([exe, "--headless=new", "--disable-gpu", f"--user-data-dir={tmp}/profile", "--no-pdf-header-footer",
                        f"--print-to-pdf={pdf}", "file://" + page], capture_output=True, timeout=60, start_new_session=True)
        png, where = cmd_ui.pdf_section(pdf, "Remaining Products", 100)
        assert png and where == 1 and os.path.getsize(png) > 500, (png, where)
        assert cmd_ui.pdf_section(pdf, "Not In It")[0] is None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("ok: download --find")
else:
    print("skipped download --find: no Chrome or poppler")

# noupdate-override: another module's locked record redefined without unlocking it (Odoo 20 source)
SRC = os.environ.get("ODOO20_SRC", os.path.expanduser("~/workspace/odoo20"))
if not os.path.isdir(SRC):
    print("skipped the Odoo 20 cases: no checkout")
    sys.exit(0)
from odoo_agent import verify_traps3  # noqa: E402
from odoo_agent.index import Index  # noqa: E402
ix = Index(SRC, [SRC + "/addons", SRC + "/odoo/addons"], quiet=True)
m = os.path.join(tempfile.mkdtemp(), "m")
os.makedirs(os.path.join(m, "data"))
REC = ['<odoo>', '<record id="stock.mail_template_data_delivery_confirmation" model="mail.template">',
       '<field name="subject">Delivered</field>', '</record>', '</odoo>']
UNLOCK = ['<odoo>', '<function name="write" model="ir.model.data">', '<function name="search" model="ir.model.data">',
          '<value eval="[(\'module\', \'=\', \'stock\'), (\'name\', \'=\', \'mail_template_data_delivery_confirmation\')]"/>',
          '</function>', '<value eval="{\'noupdate\': False}"/>', '</function>'] + REC[1:]
path = os.path.join(m, "data", "mail.xml")
got = verify_traps3._noupdate_override(ix, path, REC, set(range(1, 10)), m)
assert [(f[0], f[2]) for f in got] == [(2, "noupdate-override")], got
assert verify_traps3._noupdate_override(ix, path, UNLOCK, set(range(1, 20)), m) == []
own = [x.replace("stock.mail_template_data_delivery_confirmation", "m.my_template") for x in REC]
assert verify_traps3._noupdate_override(ix, path, own, set(range(1, 10)), m) == []
print("ok: noupdate-override")
