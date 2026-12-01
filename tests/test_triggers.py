"""Run: python3 tests/test_triggers.py
Checks what runs when a field changes (throwaway database for automations, dropped after).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "odoo-agent")
DB = f"oa_test_triggers_{os.getpid()}"

subprocess.run(["createdb", DB], check=True)
try:
    subprocess.run(["psql", "-q", "-d", DB, "-c", """
        create table ir_module_module(name text, state text); insert into ir_module_module values ('base','installed');
        create table ir_model_fields(id serial, model text, name text, ttype text, relation text, related text,
            store bool, depends text, compute text, state text);
        insert into ir_model_fields(model, name, state) values ('shop.task', 'state', 'base');
        create table ir_model(id serial, model text); insert into ir_model(model) values ('shop.task');
        create table base_automation(id serial, name jsonb, model_id int, trigger text, active bool, filter_domain text);
        insert into base_automation(name, model_id, trigger, active, filter_domain)
            values ('{"en_US": "Ping on done"}', 1, 'on_state_set', true, '[("state", "=", "done")]');
        create table base_automation_ir_model_fields_rel(base_automation_id int, ir_model_fields_id int);
        insert into base_automation_ir_model_fields_rel values (1, 1);
        create table ir_act_server(id serial, base_automation_id int, state text, name jsonb, code text, sequence int);
        insert into ir_act_server(base_automation_id, state, name, sequence)
            values (1, 'next_activity', '{"en_US": "Schedule a meeting"}', 1);"""], check=True)
    with tempfile.TemporaryDirectory() as src:
        files = {"odoo-bin": "", "odoo/release.py": "version_info = (18, 0, 0, 'final', 0, '')\n",
                 "odoo/models.py": "class BaseModel:\n    _name = None\n",
                 "odoo/fields.py": ("class Field:\n    def _setup_attrs(self, attrs):\n"
                                    "        if attrs.get('company_dependent'):\n            pass\n"
                                    "            attrs['copy'] = attrs.get('copy', False)\n"),
                 "addons/base/__manifest__.py": "{'name': 'base', 'depends': []}",
                 "addons/base/models/m.py": (
                     "from odoo import api, models, fields\n"
                     "class Task(models.Model):\n    _name = 'shop.task'\n"
                     "    state = fields.Selection([('draft', 'D'), ('done', 'X')], tracking=True, help='s')\n"
                     "    is_closed = fields.Boolean(compute='_compute_closed', help='c')\n"
                     "    @api.depends('state')\n    def _compute_closed(self):\n        pass\n"
                     "    @api.onchange('state')\n    def _onchange_state(self):\n        pass\n"
                     "    @api.constrains('state')\n    def _check_state(self):\n        pass\n"
                     "    account_id = fields.Many2one('shop.account', company_dependent=True, help='a')\n"
                     "    _sql_constraints = [('done_needs_account', \"CHECK(state != 'done' OR account_id IS NOT NULL)\", 'Needs an account')]\n"
                     "    def write(self, vals):\n        if 'state' in vals:\n            pass\n        return super().write(vals)\n"
                     "class Project(models.Model):\n    _name = 'shop.project'\n"
                     "    task_ids = fields.One2many('shop.task', 'project_id', help='t')\n"
                     "    done_count = fields.Integer(compute='_compute_done', help='d')\n"
                     "    @api.depends('task_ids.state')\n    def _compute_done(self):\n        pass\n")}
        for rel, body in files.items():
            p = os.path.join(src, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "w").write(body)
        env = dict(os.environ, ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))
        r = subprocess.run([sys.executable, TOOL, "-d", DB, "triggers", "shop.task", "state"], cwd=src, env=env,
                           capture_output=True, text=True)
        out = r.stdout + r.stderr
        for needle in ("tracked: yes", "_compute_closed('state') -> recomputes is_closed",
                       "shop.project._compute_done('task_ids.state') -> recomputes done_count",   # through a relation
                       "onchange", "_onchange_state", "constraints", "_check_state",
                       "write() overrides that mention 'state'", "#1 \"Ping on done\"  trigger=on_state_set (fields state)",
                       "action next_activity: Schedule a meeting"):
            assert needle in out, f"missing {needle!r}\n{out}"
        assert "done_needs_account: CHECK(state != 'done' OR account_id IS NOT NULL)" in out, out   # SQL constraint
        r = subprocess.run([sys.executable, TOOL, "where", "shop.task", "account_id"], cwd=src, env=env, capture_output=True, text=True)
        assert "copy=False (company_dependent: odoo/fields.py:5)" in r.stdout and "done_needs_account" in r.stdout, r.stdout
        r = subprocess.run([sys.executable, TOOL, "where", "shop.project", "done_count"], cwd=src, env=env, capture_output=True, text=True)
        assert "copy=False (computed: ORM default)" in r.stdout and "NOT stored: not searchable" in r.stdout and "readonly" in r.stdout, r.stdout
finally:
    subprocess.run(["dropdb", "--if-exists", "--force", DB])
print("ok")
