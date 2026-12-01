"""Run: python3 tests/test_studio_fields.py
Checks database-only Studio fields (throwaway Postgres database, dropped after).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent")
DB = f"oa_test_studio_{os.getpid()}"

subprocess.run(["createdb", DB], check=True)
try:
    subprocess.run(["psql", "-q", "-d", DB, "-c", """
        create table ir_module_module(name text, state text);
        insert into ir_module_module values ('base', 'installed');
        create table ir_model_fields(model text, name text, ttype text, relation text, related text, store bool,
                                     depends text, compute text, state text);
        insert into ir_model_fields values
          ('res.partner', 'x_studio_projects', 'many2many', 'res.partner', 'child_ids', false, null, null, 'manual'),
          ('res.partner', 'x_studio_rating', 'integer', null, null, true, null, null, 'manual'),
          ('res.partner', 'name', 'char', null, null, true, null, null, 'base');"""], check=True)
    with tempfile.TemporaryDirectory() as src:
        files = {"odoo-bin": "", "odoo/release.py": "version_info = (18, 0, 0, 'final', 0, '')\n",
                 "odoo/models.py": "class BaseModel:\n    _name = None\n",
                 "addons/base/__manifest__.py": "{'name': 'base', 'depends': []}",
                 "addons/base/models/p.py": ("from odoo import models, fields\nclass P(models.Model):\n    _name = 'res.partner'\n"
                                             "    name = fields.Char(help='n')\n"
                                             "    child_ids = fields.One2many('res.partner', 'parent_id', help='c')\n")}
        for rel, body in files.items():
            p = os.path.join(src, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "w").write(body)
        env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))

        def run(*args):
            r = subprocess.run([sys.executable, TOOL, *args], cwd=src, env=env, capture_output=True, text=True)
            return r.returncode, r.stdout + r.stderr

        code, out = run("-d", DB, "where", "res.partner", "x_studio_projects")
        assert code == 0 and "(database)" in out and "fields.Many2many('res.partner', related='child_ids')" in out, out
        code, out = run("-d", DB, "where", "res.partner", "--fields")
        assert "x_studio_rating" in out and "x_studio_projects" in out and "name " in out, out
        code, out = run("-d", DB, "show", "res.partner.x_studio_rating")
        assert "database-only field" in out, out
        code, out = run("-d", "all", "where", "res.partner", "x_studio_rating")       # no db: cannot know
        assert code == 1 and "live only in the database" in out, out
finally:
    subprocess.run(["dropdb", "--if-exists", "--force", DB])          # always: a scratch db never outlives its test
print("ok")
