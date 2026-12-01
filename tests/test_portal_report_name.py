"""Run: python3 tests/test_portal_report_name.py
Checks that a portal PDF download through _show_report is flagged when the model has no _get_report_base_filename.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent.verify_generic import check_generic  # noqa: E402

CTRL = '''from odoo import http
from odoo.addons.portal.controllers.portal import CustomerPortal


class P(CustomerPortal):
    @http.route(['/my/visits/<int:visit_id>'], type='http', auth='user')
    def visit(self, visit_id, access_token=None, report_type=None, **kw):
        visit_sudo = self._document_check_access('service.visit', visit_id, access_token)
        if report_type in ('html', 'pdf'):
            return self._show_report(model=visit_sudo, report_type=report_type, report_ref='service_visit.report_visit')
        return visit_sudo
'''
MODEL = "from odoo import models\n\n\nclass V(models.Model):\n    _name = 'service.visit'\n    _inherit = ['portal.mixin']\n"


def run(model_body, ctrl=CTRL):
    with tempfile.TemporaryDirectory() as root:
        for rel, body in (("__manifest__.py", "{'name': 'x'}"), ("models/visit.py", model_body),
                          ("controllers/portal.py", ctrl)):
            os.makedirs(os.path.dirname(os.path.join(root, rel)) or root, exist_ok=True)
            open(os.path.join(root, rel), "w").write(body)
        path = os.path.join(root, "controllers/portal.py")
        lines = ctrl.splitlines()
        return [f for f in check_generic(None, path, lines, set(range(1, len(lines) + 1)), root, {})
                if f[2] == "portal-report-name"]


assert run(MODEL), "own model served by _show_report with no _get_report_base_filename"
fixed = MODEL + "\n    def _get_report_base_filename(self):\n        return self.name\n"
assert not run(fixed), run(fixed)
# two routes serving the same model's report: one finding (one method to add), not one per route
two = CTRL + CTRL.split("class P(CustomerPortal):\n", 1)[1].replace("def visit(", "def visit_pdf(").replace("/my/visits/", "/my/visit_pdf/")
assert len(run(MODEL, two)) == 1, run(MODEL, two)
print("ok")
