# Fed to `odoo-bin shell` by cmd_try.call_routes on the project's own database: every public route call runs in ONE
# test transaction (Odoo's HttpCase: the registry in test mode, the HTTP server in this process, every request on the
# test cursor, commit() a savepoint), rolled back at the end, so nothing a route does stays. A route call on a real
# server committed: a public remove_all route deleted every lead, contact and meeting of a project database.
# The records and settings the calls need (try_routes.SETUP) are made inside that same transaction.
# Placeholders (each between double underscores): CALLS ([[url, kind], ...]), MOD, HELPERS (try_routes' SETUP,
# SIGNED and request_for).
# Prints one line: OA_ROUTES <json>.
import json
import logging
import re
import time
import traceback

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


_smtplib.SMTP = _smtplib.SMTP_SSL = _NoSmtp           # no mail leaves the run (17 to 20 send in different places)

CALLS = json.loads(__CALLS__)
MOD = __MOD__
__HELPERS__
MAJOR = int(re.match(r"(?:saas~)?(\d+)", str(odoo.release.version_info[0])).group(1))
ROOT = getattr(odoo.http, "root", None) or __import__("odoo.http.router", fromlist=["root"]).root
odoo.tools.config["test_enable"] = True
HTTP = server.ThreadedServer(ROOT)
HTTP.http_spawn()
server.server = HTTP                                  # HttpCase.http_port() reads the running server from here (18, 19)
for _ in range(100):                                  # the socket opens in a thread; 20 has no httpd attribute
    if MAJOR >= 20 or getattr(HTTP, "httpd", None):
        break
    time.sleep(0.05)


class _Grab(logging.Handler):
    def __init__(self):
        super().__init__(logging.ERROR)
        self.items = []

    def emit(self, record):
        text = record.getMessage()
        if record.exc_info:
            text += "\n" + "".join(traceback.format_exception(*record.exc_info))
        self.items.append(text)


GRAB = _Grab()
logging.getLogger().addHandler(GRAB)
OUT = []


class OdooAgentRoutes(common.HttpCase):
    test_tags = {"standard", "post_install"}
    test_module = "odoo_agent_try"

    def test_routes(self):
        glob = {"env": self.env, "MOD": MOD}
        try:
            exec(SETUP, glob)                         # one record + token per model, the module's settings filled
        except Exception:  # noqa: BLE001
            pass
        recs = glob.get("out", {})
        # url_open itself lets the request through (it carries the test cookie, and in 19 / 20 releases the test lock
        # for the request); allow_requests on top released that lock twice ('cannot release un-acquired lock')
        for url, kind in CALLS:
            GRAB.items.clear()
            row = {"url": url}
            try:
                real, data, headers = request_for(url, kind, recs)
                r = self.url_open(real, data=data, headers=headers, timeout=30, allow_redirects=False)
                row["status"] = r.status_code
                if kind == "json" and r.text.startswith("{"):
                    row["error"] = r.json().get("error")
            except Exception as e:  # noqa: BLE001
                row.update(status=0, exc=f"{type(e).__name__}: {e}"[:400])
            row["log"] = list(GRAB.items)[-3:]
            OUT.append(row)

from odoo.tests.result import OdooTestResult  # noqa: E402
from odoo.tests.suite import OdooSuite  # noqa: E402

_result = OdooTestResult()                            # Odoo's own runner: it sets current_test (20 asserts it)
OdooSuite([OdooAgentRoutes("test_routes")])(_result)
try:
    HTTP.stop()
except Exception:  # noqa: BLE001
    pass
print("OA_ROUTES " + json.dumps(OUT if OUT or not _result.errors else [{"harness": str(_result.errors[0][1])[-600:]}]),
      flush=True)
