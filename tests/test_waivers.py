"""Run: python3 tests/test_waivers.py
Checks that `odoo-agent: allow <rule>: <reason>` waives a finding only with a reason, the right rule and line, never a
version fact.
"""
import json
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent.waivers import LOCKED  # noqa: E402

CHECK = os.path.join(HERE, "..", "bin", "odoo-check")
HEAD = "from odoo import models, fields\nclass A(models.Model):\n    _inherit = 'res.partner'\n"
BAD = "    x = fields.Char(related='nope_field')"


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
    return p


def check(src, rel, body):
    write(src, rel, body)
    r = subprocess.run([CHECK, rel], cwd=src, capture_output=True, text=True,
                       env={**os.environ, "ODOO_AGENT_CACHE": os.path.join(src, ".cache")})
    return r.returncode, r.stdout


fails = 0


def expect(name, ok, out=""):
    global fails
    if not ok:
        fails += 1
        print(f"FAIL {name}\n{out}")


with tempfile.TemporaryDirectory() as src:
    write(src, "odoo-bin", "")
    write(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
    write(src, "odoo/models.py", "class BaseModel:\n    _name = None\n")
    write(src, "addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(src, "addons/base/models/p.py", "from odoo import models, fields\nclass P(models.Model):\n"
          "    _name = 'res.partner'\n    name = fields.Char()\n")
    write(src, "addons/web/__manifest__.py", "{'name': 'web', 'depends': ['base']}")
    write(src, "addons/web/icons.py", "ICONS = {\n    'check': {'tags': []},\n}\n")
    write(src, "addons/x_mod/__manifest__.py", "{'name': 'x_mod', 'depends': ['web'], 'data': ['views/v.xml']}")
    write(src, "addons/x_mod/__init__.py", "from . import models\n")
    write(src, "addons/x_mod/models/__init__.py", "from . import a\n")
    py = "addons/x_mod/models/a.py"

    rc, out = check(src, py, HEAD + BAD + "\n")
    expect("no waiver: ERROR", rc == 1 and "ERROR [related]" in out, out)

    rc, out = check(src, py, HEAD + "    # odoo-agent: allow related: the field comes from a module loaded later\n" + BAD + "\n")
    expect("waiver above: WAIVED, exit 0", rc == 0 and "WAIVED [related]" in out
           and "(waived: the field comes from a module loaded later)" in out and "ERROR" not in out, out)

    rc, out = check(src, py, HEAD + BAD + "  # odoo-agent: allow related: the field comes from a module loaded later\n")
    expect("waiver on the line: WAIVED", rc == 0 and "WAIVED [related]" in out, out)

    rc, out = check(src, py, HEAD + "    # odoo-agent: allow related: ok\n" + BAD + "\n")
    expect("short reason: still ERROR", rc == 1 and "ERROR [related]" in out and "at least 3 words" in out, out)

    rc, out = check(src, py, HEAD + "    # odoo-agent: allow api: the field comes from a module loaded later\n" + BAD + "\n")
    expect("wrong rule: still ERROR", rc == 1 and "ERROR [related]" in out and "names [api]" in out, out)

    rc, out = check(src, py, HEAD + "    # odoo-agent: allow related: the field comes from a module loaded later\n\n"
                    + BAD + "\n")
    expect("two lines above: no effect", rc == 1 and "ERROR [related]" in out and "WAIVED" not in out
           and "the waiver here" not in out, out)

    rc, out = check(src, "addons/x_mod/views/v.xml",
                    '<odoo>\n<!-- odoo-agent: allow icon: our own icon font is loaded here -->\n<i class="fa fa-check"/>\n'
                    '</odoo>\n')
    expect("version fact: cannot be waived", rc == 1 and "ERROR [icon]" in out and "cannot be waived" in out, out)
    expect("locked set read from the trap modules", {"icon", "qweb", "owl-export", "tour-run"} <= LOCKED
           and "related" not in LOCKED and "api" not in LOCKED, sorted(LOCKED))

    # every output that shows a waivable finding says how to mark an intended case, once; a version fact does not
    rc, out = check(src, py, HEAD + BAD + "\n")
    expect("how-to line", out.count(".odoo-agent/waivers") == 1, out)
    rc, out = check(src, "addons/x_mod/views/v.xml", '<odoo>\n<i class="fa fa-check"/>\n</odoo>\n')
    expect("no how-to for a version fact", "ERROR [icon]" in out and ".odoo-agent/waivers" not in out, out)

    # a CSV has no comments: its waiver sits on the manifest line that loads it
    csv_rel = "addons/x_mod/data/x.csv"
    write(src, "addons/x_mod/__manifest__.py", "{'name': 'x_mod', 'depends': ['web'], 'data': [\n"
          "    'views/v.xml',\n    'data/x.csv',  # odoo-agent: allow csv: the loader script strips these notes\n]}")
    rc, out = check(src, csv_rel, "id,name\n# a note\n")
    expect("csv waiver in the manifest", rc == 0 and "WAIVED [csv]" in out, out)
    write(src, "addons/x_mod/__manifest__.py", "{'name': 'x_mod', 'depends': ['web'], 'data': ['views/v.xml', 'data/x.csv']}")
    rc, out = check(src, csv_rel, "id,name\n# a note\n")
    expect("csv without waiver", rc == 1 and "ERROR [csv]" in out, out)
    os.remove(os.path.join(src, csv_rel))

    env = {**os.environ, "ODOO_AGENT_CACHE": os.path.join(src, ".cache")}

    # odoo_verify (MCP) runs odoo-check: the waived finding is listed, not an error
    write(src, py, HEAD + "    # odoo-agent: allow related: the field comes from a module loaded later\n" + BAD + "\n")
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "odoo_verify", "arguments": {}}}
    r = subprocess.run([sys.executable, os.path.join(HERE, "..", "bin", "odoo-agent"), "mcp"], cwd=os.path.join(src, "addons", "x_mod"),
                       env=env, capture_output=True, text=True, input=json.dumps(msg) + "\n", timeout=300)
    answer = json.loads(r.stdout.splitlines()[0])["result"]["content"][0]["text"] if r.stdout.strip() else r.stderr
    expect("verify: waived", "WAIVED [related]" in answer and "ERROR [related]" not in answer, answer)


# no reason makes an empty asset right: its waiver is refused (a UI round waived it and shipped the empty file)
import tempfile as _tf
_d = _tf.mkdtemp(); _p = os.path.join(_d, "x.scss")
open(_p, "w").write("/* odoo-agent: allow empty-asset: the user asked to keep it */\n")
from odoo_agent import waivers as _w  # noqa: E402
_kept, _waived = _w.waive([(_p, 1, "WARN", "empty-asset", "no code left")])
assert _kept and "cannot be waived" in _kept[0][4] and not _waived, (_kept, _waived)

# a FEATURE rule is never closed by a code comment and no output says how to waive it (a model waived call-flow on a
# voice-AI module that had dropped its AI; reviews marked down every waived feature item). Style rules stay waivable.
_p = os.path.join(_d, "call.py")
open(_p, "w").write("# odoo-agent: allow call-flow: the script replaces the AI here\nx = 1\n"
                    "# odoo-agent: allow help: the field is named after its label\ny = 2\n")
_kept, _waived = _w.waive([(_p, 2, "WARN", "call-flow", "no AI in the call"), (_p, 4, "WARN", "help", "no help=")])
expect("feature waiver does not close", [k[3] for k in _kept] == ["call-flow"] and _kept[0][4].endswith(
    "a waiver does not close this: fix it, or explain in your final answer why the user does not need it)")
       and [w[3] for w in _waived] == ["help"], (_kept, _waived))
expect("no how-to for feature rules", _w.how([(_p, 2, "WARN", r, "") for r in (
    "call-flow", "smart-button", "group-implies-app", "one-model", "public-user", "core-portal", "portal-author",
    "portal-sudo", "send-mail-thread")]) == "", "")
expect("how-to for a style rule", ".odoo-agent/waivers" in _w.how([(_p, 4, "WARN", "help", "")]), "")
# the sidecar .odoo-agent/waivers in the folder that holds the module waives a finding: no waiver ships in the module
_root = _tf.mkdtemp()
_mod = os.path.join(_root, "s_mod")
os.makedirs(os.path.join(_mod, "models"))
open(os.path.join(_mod, "__manifest__.py"), "w").write("{'name': 's'}\n")
_a = os.path.join(_mod, "models", "a.py")
open(_a, "w").write(HEAD + BAD + "\n    def f(self):\n        return 1\n")
_side = os.path.join(_root, ".odoo-agent", "waivers")
os.makedirs(os.path.dirname(_side))
open(_side, "w").write("# false alarms of this project\ns_mod/models/a.py:x related: the field comes from a module loaded later\n")
_kept, _waived = _w.waive([(_a, 4, "ERROR", "related", "related path")])
expect("sidecar waives", not _kept and _waived and "(waived: the field comes from a module loaded later)" in _waived[0][4],
       (_kept, _waived))
open(_a, "w").write(HEAD + "\n\n" + BAD + "\n")                      # the line moved: the anchor still holds it
expect("sidecar anchor survives drift", _w.waive([(_a, 6, "ERROR", "related", "r")])[1], "")
expect("sidecar other anchor", _w.waive([(_a, 3, "ERROR", "related", "r")])[0], "")
_miss = _w.waive([(_a, 3, "ERROR", "related", "r")])[0][0][4]
expect("sidecar anchor miss is said", "anchor 'x' does not hold this line" in _miss, _miss)
open(_side, "w").write("s_mod/models/a.py:x related: ok\n")
expect("sidecar short reason", "at least 3 words" in _w.waive([(_a, 6, "ERROR", "related", "r")])[0][0][4], "")
open(_side, "w").write("s_mod/models/a.py:x call-flow: the script replaces the AI here\n")
expect("sidecar feature not closed", "a waiver does not close this" in _w.waive([(_a, 6, "WARN", "call-flow", "r")])[0][0][4], "")
os.remove(_side)
_inside = os.path.join(_mod, ".odoo-agent", "waivers")                  # inside the module: it would ship, not read
os.makedirs(os.path.dirname(_inside))
open(_inside, "w").write("s_mod/models/a.py:x related: the field comes from a module loaded later\n")
expect("sidecar inside the module is not read", _w.waive([(_a, 6, "ERROR", "related", "r")])[0], "")
os.remove(_inside)
open(_side, "w").write("s_mod/data/x.csv: csv: the loader script strips these notes\n")
_csv = os.path.join(_mod, "data", "x.csv")
os.makedirs(os.path.dirname(_csv))
open(_csv, "w").write("id,name\n# a note\n")
expect("sidecar csv whole file", _w.waive([(_csv, 2, "ERROR", "csv", "r")])[1], "")
# a line written as prose is not read: named, so the agent does not tell the user it waived something
open(_side, "a").write("call-flow is fine because the script replaces the AI\n")
expect("sidecar bad row named", [r[1:] for r in _w.bad_rows(_csv)] == [(2, "call-flow is fine because the script replaces the AI")],
       _w.bad_rows(_csv))
_how = _w.how([(_a, 4, "WARN", "help", "")])
expect("how-to names the sidecar", ".odoo-agent/waivers" in _how and "comment (#" not in _how, _how)

# the sidecar is no module file: odoo-check has nothing to say on it
r = subprocess.run([CHECK, _side], cwd=_root, capture_output=True, text=True,
                   env={**os.environ, "ODOO_AGENT_CACHE": os.path.join(_root, ".cache")})
expect("odoo-check ignores the sidecar", "ERROR" not in r.stdout and "WARN" not in r.stdout, r.stdout)
print("pass" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
