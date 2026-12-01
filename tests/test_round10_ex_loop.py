"""Run: python3 tests/test_round10_ex_loop.py
self-in-loop: `self.f.<scalar field>` read on every path before the loop proves self.f is one record (l10n_es_pos
pos_order.py), and `self.f.m()` with m never reading its records is fine (sale_project product_product.py); a
relational read, a read behind `and` or after the loop, and a method reading its records keep firing.
"""
import ast
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from odoo_agent.verify_loops import check_loops  # noqa: E402

HEAD = """from odoo import api, fields, models


class Config(models.Model):
    _name = 'c'
    is_es = fields.Boolean()
    partner_id = fields.Many2one('res.partner')


class Order(models.Model):
    _name = 'o'
    config_id = fields.Many2one('c')
    tmpl_id = fields.Many2one('t')
    partner_id = fields.Many2one('res.partner')
"""


def fires(body):
    src = HEAD + body
    lines = src.split("\n")
    return [f[0] for f in check_loops(lines, set(range(1, len(lines) + 1)), ast.parse(src)) if f[2] == "self-in-loop"]


def line_of(body, text):
    return (HEAD + body).split("\n").index(next(x for x in (HEAD + body).split("\n") if text in x)) + 1


# ── scalar read before the loop ──
GUARD = """
    def _invoice(self):
        if not self.config_id.is_es:
            return super()._invoice()
        for order in self:
            order.partner_id = self.config_id.partner_id
        return super()._invoice()
"""
assert fires(GUARD) == [], "self.config_id.is_es already raised for 2+ configs"
RELATIONAL = GUARD.replace("self.config_id.is_es:", "self.config_id.partner_id:")
assert fires(RELATIONAL) == [line_of(RELATIONAL, "order.partner_id =")], "a many2one read gives the union, no proof"
SHORT = GUARD.replace("if not self.config_id.is_es:", "if self.env.context.get('x') and self.config_id.is_es:")
assert fires(SHORT) == [line_of(SHORT, "order.partner_id =")], "behind and: may never run"
AFTER = """
    def _invoice(self):
        for order in self:
            order.partner_id = self.config_id.partner_id
        return self.config_id.is_es
"""
assert fires(AFTER) == [line_of(AFTER, "order.partner_id =")], "read after the loop proves nothing in it"
REASSIGNED = GUARD.replace("            return super()._invoice()\n", "            return super()._invoice()\n"
                           "        self = self.browse(self.env.context['ids'])\n")
assert fires(REASSIGNED) == [line_of(REASSIGNED, "order.partner_id =")], "self rebound: the proof is lost"
print("ok: scalar read before the loop")

# ── method that never reads its records ──
FREE = """

class Tmpl(models.Model):
    _name = 't'

    def _map(self):
        return {'a': 1}

    def _general(self, policy):
        return self.with_context(x=1).env and self._map().get(policy)

    @api.model
    def _static(self, policy):
        return policy

    def _reads(self, policy):
        return self.name or policy

    def _over(self, policy):
        return super()._over(policy)


class Product(models.Model):
    _name = 'p'
    tmpl_id = fields.Many2one('t')

    def _inverse(self):
        for product in self:
            product.x = self.tmpl_id.M(product.policy)
"""
for m in ("_map", "_static"):
    assert fires(FREE.replace(".M(", f".{m}(")) == [], m
for m in ("_reads", "_over", "_general", "_unknown"):     # _general: self.with_context(...) is a records use
    assert fires(FREE.replace(".M(", f".{m}(")) == [line_of(FREE, "self.tmpl_id.M(")], m
print("ok: record-free methods")
