"""Run: python3 tests/test_traps.py
Checks the verify_traps.py rules: each fires on the wrong shape and stays quiet on the fixed form.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import runpy
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
for m in ("verify_traps", "verify_traps2", "verify_traps3", "verify_integrations", "verify_traps4", "verify_review"):
    runpy.run_module("odoo_agent." + m, run_name="__main__")
