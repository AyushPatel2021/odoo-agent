"""Run: python3 tests/test_round6_fix_traps.py
Core sweep shapes of noupdate-override, commit and required-compute that are correct Odoo code stay quiet; the real
bug shape of each still fires.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent import verify_traps3  # noqa: E402

oc = SourceFileLoader("odoo_check_r6", os.path.join(HERE, "..", "bin", "odoo-check")).load_module()
TMP = tempfile.mkdtemp()


def write(rel, text):
    p = os.path.join(TMP, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


def rules(found, rule):
    return [f[0] for f in found if f[2] == rule]


# ── noupdate-override: an extension (fields the owner never writes, or links added) is not an override ──
OWNER = write("owner/data/a.xml", '<odoo>\n<data noupdate="1">\n<record id="uom" model="x">\n<field name="name">Unit</field>\n'
              '<field name="groups_id" eval="[(4, ref(\'g1\'))]"/>\n</record>\n</data>\n</odoo>\n')
write("owner/__manifest__.py", "{}")
MOD = os.path.dirname(write("m/__manifest__.py", "{'data': ['data/m.xml']}"))


class FakeIndex:
    src = TMP

    def q(self, sql, params):
        return [(OWNER, 3)] if params == ("owner.uom", "owner") else []


def nu(*fields):
    lines = ["<odoo>", '<record id="owner.uom" model="x">', *fields, "</record>", "</odoo>"]
    return rules(verify_traps3._noupdate_override(FakeIndex(), os.path.join(MOD, "data/m.xml"), lines,
                                                  set(range(1, len(lines) + 1)), MOD), "noupdate-override")


assert nu('<field name="name">Piece</field>') == [2]                            # rewrites what the owner wrote
assert nu('<field name="l10n_mx_edi_code">H87</field>') == []                   # l10n_mx_edi uom: its own field
assert nu('<field name="groups_id" eval="[(4, ref(\'m.g2\'))]"/>') == []        # mrp_plm: (4, ref) link added
assert nu('<field name="groups_id" eval="[Command.link(ref(\'m.g2\'))]"/>') == []
assert nu('<field name="groups_id" eval="[(6, 0, [ref(\'m.g2\')])]"/>') == [2]  # replaces the owner's links
assert nu('<field name="code">X</field>', '<field name="name">Y</field>') == [2]  # one owned field is enough
print("ok: noupdate-override extensions")

# ── commit: the core shapes where the code owns the transaction ──


def commit(rel, body):
    path = write(rel, body)
    lines = body.split("\n")
    ln = next(i for i, x in enumerate(lines, 1) if "cr.commit()" in x or "cr.rollback()" in x)
    return oc._commit_owned(path, lines, ln, oc.ast.parse(body))


write("c/__manifest__.py", "{}")
write("c/data/cron.xml", '<odoo><record id="c" model="ir.cron"><field name="code">model._send_all()</field></record></odoo>')
PLAIN = "def action_done(self):\n    self.write({'state': 'done'})\n    self.env.cr.commit()\n"
assert not commit("c/models/a.py", PLAIN)                                       # a button committing: the real bug
assert commit("c/tests/test_a.py", PLAIN)                                       # TransactionCase raises on it
assert commit("c/models/b.py", "def f(self):\n    if self._can_commit():\n        self.env.cr.commit()\n")
assert commit("c/models/v.py", "def f(self):\n    if not config['test_enable']:\n        self.env.cr.commit()\n")
assert commit("c/models/d.py", "def _send_all(self):\n    self.env.cr.commit()\n")       # run by the module's ir.cron
assert commit("c/models/s.py", "def ask(self):\n    for m in self.search([('s', '=', 'x')]):\n        m.ask()\n"
              "        self.env.cr.commit()\n")                                       # l10n_cl_edi batch over a search
assert not commit("c/models/t.py", "def ask(self):\n    for m in self:\n        m.ask()\n        self.env.cr.commit()\n")
assert commit("c/models/e.py", "def go(self):\n    for r in self:\n        try:\n            r.x()\n"
              "        except Exception:\n            pass\n        self.env.cr.commit()\n")      # per-record batch
EXC = "def go(self):\n    try:\n        self.x()\n    except Exception:\n        self.env.cr.rollback()\n"
assert not commit("c/models/f.py", EXC)                       # swallows the caller's work in a plain method
assert commit("c/controllers/main.py", EXC)                   # a controller answering the error itself
assert commit("c/models/g.py", EXC + "    self.env.cr.commit()\n")   # a batch job: rollback the failed step
assert commit("c/models/h.py", EXC + "        raise\n")              # lost either way: the handler re-raises
assert commit("c/cli/run.py", EXC)                                  # a command owns its cursor (populate cli)
assert commit("c/models/k.py", "def f(self):\n    if self.env.context.get('commit_gamification'):\n        self.env.cr.commit()\n")
assert commit("c/models/n.py", "def f(self):\n    with self.env.registry.cursor() as cr:\n        cr.commit()\n")
assert not commit("c/models/o.py", "def f(self):\n    with self.env.cr.savepoint():\n        self.x()\n    self.env.cr.commit()\n")
assert commit("c/controllers/s.py", "def f(self):\n    try:\n        return eval_it()\n    finally:\n        env.cr.rollback()\n")
assert commit("c/controllers/a.py", "def f(self):\n    signup()\n    request.env.cr.commit()\n    request.session.authenticate(db, c)\n")
assert not commit("c/controllers/b.py", "def f(self):\n    write()\n    request.env.cr.commit()\n    return 1\n")
print("ok: commit owned shapes")

# ── required-compute: x2many has no column; an editable field in a wizard / never created without it ──
write("r/__manifest__.py", "{}")
REQ = "from odoo import fields, models\n\n\nclass W(models.{base}):\n    _name = '{model}'\n\n" \
      "    a = fields.{typ}({co}compute='_c', store=True, required=True{ro})\n"


def req(model, base="Model", typ="Char", co="", ro=", readonly=False", extra=""):
    p = write(f"r/models/{model.replace('.', '_')}.py", REQ.format(base=base, model=model, typ=typ, co=co, ro=ro) + extra)
    return p


def run(p, rule="required-compute"):
    lines = open(p).read().split("\n")

    class Ctx:
        version, src, tickets, rules = 19, None, False, set()

        def model_exists(self, n):
            return True

        def field_exists(self, c, n):
            return False

    out = []
    oc.check_py(p, lines, set(range(1, len(lines) + 1)), Ctx(), out)
    return rules(out, rule)


assert run(req("r.wiz", base="TransientModel")) == []                           # event_booth_configurator
assert run(req("r.tags", typ="Many2many", co="'res.partner', ")) == []          # no column, no NOT NULL
assert run(req("r.alone")) == []                                                # nothing in python creates it
assert run(req("r.ro", ro="")) == [7]                                           # readonly: the form never sends it
write("r/models/maker.py", "def f(env):\n    env['r.made'].create({'name': 'x'})\n")
assert run(req("r.made")) == [7]                                                # a create() without it: the bug
write("r/models/maker2.py", "def f(env):\n    env['r.passed'].create({'a': 'x'})\n")
assert run(req("r.passed")) == []
print("ok: required-compute editable / x2many")

DOC = write("c/models/doc.py", "def f(self):\n    \"\"\"Careful: it does a\n    cr.commit() when a connection is new\"\"\"\n"
            "    self.write({})\n    self.env.cr.commit()\n")
assert run(DOC, "commit") == [5]                                                # the docstring text is not a call
print("ok: commit in a docstring")

# ── loop-no-savepoint: the except branch rolls the failed item back itself ──
from odoo_agent import verify_traps5  # noqa: E402
LOOP = "for c in cs:\n    try:\n        c.write({'a': 1})\n        env['ir.cron']._commit_progress(1)\n" \
       "    except Exception:\n        HANDLER\n"
assert rules(verify_traps5.check_loop_savepoint(oc.ast.parse(LOOP.replace("HANDLER", "env['ir.cron']._rollback_progress()")), {2}),
             "loop-no-savepoint") == []
assert rules(verify_traps5.check_loop_savepoint(oc.ast.parse(LOOP.replace("HANDLER", "env.cr.rollback()")), {2}), "loop-no-savepoint") == []
assert rules(verify_traps5.check_loop_savepoint(oc.ast.parse(LOOP.replace("HANDLER", "pass")), {2}), "loop-no-savepoint") == [2]
print("ok: loop-no-savepoint rollback in except")
