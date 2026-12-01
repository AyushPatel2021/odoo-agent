"""Run: python3 tests/test_error_view_field.py
'Field `x` does not exist' alone (the one line a real session pasted) is a view-validation error: odoo_error answers it
(which stored view names the field, which module to upgrade) instead of "no known error pattern".
"""
import contextlib
import io
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_error  # noqa: E402

ix = SimpleNamespace(db=None, roots=[])
for text, want in (("Field `payslip_generate_and_send_trigger` does not exist", True),
                   ("Error while validating view near:\nField 'x_y' does not exist", True),
                   ("Field 'x_y' does not exist", False)):          # no backticks, no view: not this error
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        got = cmd_error.stale_view_field(ix, text)
    assert got is want, (text, got, buf.getvalue())
    assert not want or "view validation" in buf.getvalue(), buf.getvalue()
print("ok")
