"""`shell [--rollback] [--no-mail] [--no-print] [--safe] [script.py | -]`: odoo-bin shell on the project's database
(the card's db / python / addons, or --db), with the guards a scenario test needs instead of writing them by hand:
  --rollback  nothing is saved: commit() does nothing and everything is rolled back at the end
  --no-mail   no e-mail leaves: ir.mail_server.send_email and its SMTP session record each message instead (listed
              at the end)
  --no-print  no print job leaves: calls to PrintNode (api.printnode.com, any host with 'print' in it) are recorded and
              answered with a fake success
  --safe      all three
The script comes from the file, or stdin (`-`, or nothing); `env` is there as in odoo-bin shell.
"""
import os
import subprocess
import sys

from . import live

PRE = r'''
import json as _oa_json
_oa_blocked = []
'''
NO_MAIL = r'''
_oa_ims = type(env["ir.mail_server"])
def _oa_send(self, message, *a, **kw):
    _oa_blocked.append("mail not sent: to %s, subject %r" % (message.get("To"), str(message.get("Subject") or "")[:80]))
    return message.get("Message-Id") or "<oa-blocked>"
class _OaSmtp:                                  # a session that sends nothing: the mail queue connects first
    def send_message(self, message, *a, **kw):
        _oa_blocked.append("mail not sent: to %s, subject %r" % (message.get("To"), str(message.get("Subject") or "")[:80]))
        return {}
    def sendmail(self, frm, to, *a, **kw):
        _oa_blocked.append("mail not sent: to %s" % (to,))
        return {}
    def quit(self): pass
    def close(self): pass
def _oa_connect(self, *a, **kw):
    return _OaSmtp()
_oa_ims.send_email = _oa_send
if hasattr(_oa_ims, "_connect__"):
    _oa_ims._connect__ = _oa_connect
if hasattr(_oa_ims, "connect"):
    _oa_ims.connect = _oa_connect
'''
NO_PRINT = r'''
import requests as _oa_rq
class _OaFake:
    status_code = 201; ok = True; text = "1"; content = b"1"; headers = {}
    def json(self): return 1
    def raise_for_status(self): pass
_oa_real = _oa_rq.Session.request
def _oa_request(self, method, url, *a, **kw):
    if "print" in str(url).lower():
        _oa_blocked.append("print job not sent: %s %s" % (method.upper(), url))
        return _OaFake()
    return _oa_real(self, method, url, *a, **kw)
_oa_rq.Session.request = _oa_request
for _m in ("get", "post", "put", "delete", "request"):
    _f = getattr(_oa_rq, _m)
    def _oa_wrap(*a, _f=_f, _m=_m, **kw):
        url = a[1] if _m == "request" and len(a) > 1 else a[0] if a else kw.get("url", "")
        if "print" in str(url).lower():
            _oa_blocked.append("print job not sent: %s %s" % (_m.upper() if _m != "request" else str(a[0]).upper(), url))
            return _OaFake()
        return _f(*a, **kw)
    setattr(_oa_rq, _m, _oa_wrap)
'''
ROLLBACK = r'''
env.cr.commit = lambda: None
'''
POST = r'''
for _l in _oa_blocked:
    print("[odoo-agent shell] " + _l)
'''


def run(src, card, args):
    args = list(args)
    flags = {a for a in args if a in ("--rollback", "--no-mail", "--no-print", "--safe")}
    rest = [a for a in args if a not in flags]
    if "--safe" in flags:
        flags |= {"--rollback", "--no-mail", "--no-print"}
    if rest and rest[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    script = sys.stdin.read() if not rest or rest[0] == "-" else open(rest[0], encoding="utf-8").read()
    head, db = live.guard(card, "shell")
    body = PRE + (NO_MAIL if "--no-mail" in flags else "") + (NO_PRINT if "--no-print" in flags else "") \
        + (ROLLBACK if "--rollback" in flags else "") + "\n" + script + "\n" + POST \
        + ("env.cr.rollback()\nprint('[odoo-agent shell] rolled back: nothing was saved')\n" if "--rollback" in flags else "")
    python = head.get("python") or os.environ.get("ODOO_PYTHON") or sys.executable
    cmd = [python, os.path.join(src, "odoo-bin"), "shell", "-d", db, f"--addons-path={live.addons_arg(src, head)}",
           "--no-http", "--log-level=warn"]
    if head.get("lock"):
        cmd = ["flock", head["lock"]] + cmd
    print(f"odoo-agent shell on {db}" + (f" ({', '.join(sorted(flags - {'--safe'}))})" if flags else
                                         " (no guards: commits, mail and print jobs are real)"), file=sys.stderr)
    return subprocess.run(cmd, input=body, text=True, cwd=src).returncode
