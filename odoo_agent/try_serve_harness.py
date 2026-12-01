# Fed to `odoo-bin shell` by cmd_try.rolled_back_server on the project's own database: a server whose every request
# runs in ONE test transaction (Odoo's HttpCase: the registry in test mode, commit() a savepoint), rolled back when try
# is done. try's setups (a portal customer and the records it owns, an employee, the admin's password, report.url)
# are made in that transaction first, then try's own client opens the customer / employee pages and the report
# previews over HTTP. Nothing stays: they were committed on the project database, and an agent then "cleaned up" the
# test records by name and deleted a real one with them.
# Placeholders (each between double underscores): SETUP (python source, run with env), READY / DONE (file paths),
# WAIT (seconds). Prints the setup's own lines (TRY_PORTAL / TRY_STEPS), then OA_SERVE ready.
import contextlib
import inspect
import json
import os
import re
import time

import odoo
from odoo.service import server
from odoo.tests import common

import smtplib as _smtplib


class _NoSmtp:                                         # answers as a mail server would, sends nothing (the ui engine's)
    def __init__(self, *a, **k):
        pass

    def __getattr__(self, name):
        return lambda *a, **k: (250, b"ok")

    def has_extn(self, *a):
        return False

    def send_message(self, *a, **k):
        return {}

    def sendmail(self, *a, **k):
        return {}


_smtplib.SMTP = _smtplib.SMTP_SSL = _NoSmtp

SETUP, READY, DONE, WAIT = __SETUP__, __READY__, __DONE__, __WAIT__
MAJOR = int(re.match(r"(?:saas~)?(\d+)", str(odoo.release.version_info[0])).group(1))
ROOT = getattr(odoo.http, "root", None) or __import__("odoo.http.router", fromlist=["root"]).root
odoo.tools.config["test_enable"] = True
HTTP = server.ThreadedServer(ROOT)
HTTP.http_spawn()
server.server = HTTP
for _ in range(100):
    if MAJOR >= 20 or getattr(HTTP, "httpd", None):
        break
    time.sleep(0.05)


class OdooAgentServe(common.HttpCase):
    test_tags = {"standard", "post_install"}
    test_module = "odoo_agent_try"

    def test_serve(self):
        exec(SETUP, {"env": self.env, "json": json})  # its TRY_PORTAL / TRY_STEPS lines go to the log
        # 19 / 20: requests from try's client carry no test cookie, and the test holds the registry lock; 17 / 18 let
        # requests without the cookie through
        allow = self.allow_requests(all_requests=True) if "all_requests" in inspect.signature(
            getattr(self, "allow_requests", lambda: None)).parameters else contextlib.nullcontext()
        with allow:
            print("OA_SERVE ready", flush=True)
            open(READY, "w").close()
            end = time.time() + WAIT
            while not os.path.exists(DONE) and time.time() < end:
                time.sleep(0.2)


from odoo.tests.result import OdooTestResult  # noqa: E402
from odoo.tests.suite import OdooSuite  # noqa: E402

_result = OdooTestResult()
OdooSuite([OdooAgentServe("test_serve")])(_result)
try:
    HTTP.stop()
except Exception:  # noqa: BLE001
    pass
if _result.errors:
    print("OA_SERVE_ERROR " + json.dumps(str(_result.errors[0][1])[-600:]), flush=True)
