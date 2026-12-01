"""Run: python3 tests/test_removed_fields.py
Checks settings field names Odoo treats specially, and a field an older version had that no model has now.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-check")


def write(root, rel, body):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)


with tempfile.TemporaryDirectory() as ws:
    old, src = os.path.join(ws, "odoo19"), os.path.join(ws, "odoo20")
    for d, v in ((old, 19), (src, 20)):
        write(d, "odoo-bin", "")
        write(d, "odoo/release.py", f"version_info = ({v}, 0, 0, 'final', 0, '')\n")
        write(d, "odoo/addons/base/__manifest__.py", "{'name': 'base', 'depends': []}")
    write(old, "odoo/addons/base/models/res_groups.py", "from odoo import fields, models\nclass G(models.Model):\n"
          "    _name = 'res.groups'\n    users = fields.Many2many('res.users')\n")
    write(src, "odoo/addons/base/models/res_groups.py", "from odoo import fields, models\nclass G(models.Model):\n"
          "    _name = 'res.groups'\n    user_ids = fields.Many2many('res.users')\n")
    write(src, "odoo/addons/base/models/res_config.py", "if name.startswith('default_'):\n    pass\n"
          "elif name.startswith('group_'):\n    pass\nelif name.startswith('module_'):\n    pass\n")
    write(src, "odoo/addons/base/models/res_config_settings.py", "from odoo import fields, models\nclass S(models.TransientModel):\n"
          "    _name = 'res.config.settings'\n    name = fields.Char()\n")
    proj = os.path.join(src, "project_20", "repo")
    write(proj, "m/__manifest__.py", "{'name': 'm', 'depends': ['base']}\n")
    write(proj, "m/__init__.py", "from . import models\n")
    write(proj, "m/models/__init__.py", "from . import a, s\n")
    write(proj, "m/models/a.py", "from odoo import models\nclass A(models.Model):\n    _inherit = 'res.groups'\n"
          "    def notify(self, xid):\n        return self.env.ref(xid).users\n"
          "    def ok(self, xid):\n        return self.env.ref(xid).user_ids\n")
    write(proj, "m/models/s.py", "from odoo import fields, models\nclass S(models.TransientModel):\n"
          "    _inherit = 'res.config.settings'\n"
          "    default_months = fields.Integer(help='m')\n"
          "    default_x = fields.Integer(default_model='res.partner', help='x')\n"
          "    group_y = fields.Char(implied_group='base.group_user', help='y')\n"
          "    months = fields.Integer(help='m')\n")
    write(proj, "m/views/r.xml", '<odoo><template id="r">\n<t t-foreach="g.users" t-as="u"/>\n'
          '<span t-attf-title="{{ g.user_ids }}"/>\n</template></odoo>\n')
    for c in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *c], cwd=proj, check=True)
    env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(ws, ".cache"), ODOO_AGENT_CARDS=os.path.join(ws, "cards"))
    out = subprocess.run([sys.executable, TOOL], cwd=proj, env=env, capture_output=True, text=True).stdout
    assert "a.py:5: ERROR [api] self.env.ref(xid).users: no model" in out, out
    assert not [l for l in out.splitlines() if "a.py:7:" in l and "[api]" in l], out   # user_ids exists now
    assert "s.py:4: ERROR [config] default_months" in out, out             # default_ without default_model
    assert "s.py:5: ERROR [config]" not in out, out                        # default_ with default_model is fine
    assert "s.py:6: ERROR [config] group_y" in out, out                    # group_ must be Boolean / Selection
    assert "s.py:7: ERROR [config]" not in out, out
    assert "r.xml:2: ERROR [api] g.users in a template" in out, out      # QWeb read of a removed field
    assert "r.xml:3: ERROR [api]" not in out, out
print("ok")
