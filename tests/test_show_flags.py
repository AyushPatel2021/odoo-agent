"""Run: python3 tests/test_show_flags.py
Checks the show / writers flags: each has a minimal positive and an ordinary negative.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "bin", "odoo-agent")
sys.path.insert(0, os.path.join(HERE, ".."))

SHOP = '''from odoo import api, models, fields, Command
class Order(models.Model):
    _name = 'shop.order'
    deadline = fields.Date(compute='_compute_deadline', store=True, help='d')
    note = fields.Char(help='n')
    line_ids = fields.One2many('shop.line', 'order_id', help='l')
    @api.depends('line_ids.deadline')
    def _compute_deadline(self):
        for order in self:
            if not order.deadline:
                order.deadline = min(order.line_ids.mapped('deadline'), default=False)
    def action_push(self):
        for order in self:
            for line in order.line_ids:
                line.deadline = order.note
    def _sync(self):
        for order in self:
            vals = {}
            vals['deadline'] = order.deadline
            order.line_ids = [Command.update(l.id, vals) for l in order.line_ids]
    def _scratch(self):
        data = {}
        data['deadline'] = 1
        return data
    def _can_go(self):
        if not self.note:
            return True
        kids = self.line_ids.filtered(lambda l: l.flag)
        return len(kids) == 1
    def _run(self, procs):
        for proc in procs:
            rec = self.search([], limit=1)
            if not rec:
                vals = self._prepare(*proc)
            else:
                rec.note = proc.qty
    def _run_ok(self, procs):
        for proc in procs:
            rec = self.search([], limit=1)
            if not rec:
                vals = self._prepare(*proc)
            else:
                rec.write(self._prepare(*proc))
    def _prepare(self, a, b, values):
        return {'x': values.get('k1'), 'y': values['k2'], 'z': values.get('k3')}
class Line(models.Model):
    _name = 'shop.line'
    order_id = fields.Many2one('shop.order', help='o')
    deadline = fields.Date(help='d')
    flag = fields.Boolean(default=True, help='f')
    plain = fields.Boolean(help='p')
    def _check(self):
        for line in self:
            if line.flag and line.plain:
                return 1
            if line.plain:
                return 2
'''
EXT = '''from odoo import models
class Order(models.Model):
    _inherit = 'shop.order'
    def _can_go(self):
        return super()._can_go() and not self.line_ids
'''

with tempfile.TemporaryDirectory() as src:
    files = {"odoo-bin": "", "odoo/release.py": "version_info = (20, 0, 0, 'final', 0, '')\n",
             "odoo/models.py": "class BaseModel:\n    _name = None\n",
             "addons/base/__manifest__.py": "{'name': 'base', 'depends': []}",
             "addons/shop/__manifest__.py": "{'name': 'shop', 'depends': ['base']}",
             "addons/shop/models/m.py": SHOP,
             "addons/shop_ext/__manifest__.py": "{'name': 'shop_ext', 'depends': ['shop']}",
             "addons/shop_ext/models/m.py": EXT,
             "addons/shop_more/__manifest__.py": "{'name': 'shop_more', 'depends': ['shop']}",
             "addons/shop_more/models/m.py": ("from odoo import models, fields\nclass P(models.Model):\n"
                                              "    _inherit = 'shop.line'\n    plain = fields.Boolean(compute='_c', help='p')\n")}
    for rel, body in files.items():
        p = os.path.join(src, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(body)
    os.environ.update(ODOO_AGENT_CACHE=os.path.join(src, ".cache"), ODOO_AGENT_CARDS=os.path.join(src, "cards"))
    run = lambda *a: (lambda r: r.stdout + r.stderr)(subprocess.run([sys.executable, TOOL, *a], cwd=src, env=os.environ,
                                                                    capture_output=True, text=True))
    M = os.path.join(src, "addons/shop/models/m.py")
    L = SHOP.split("\n")
    ln = lambda text: next(i for i, x in enumerate(L, 1) if text in x)

    # the base of a super() chain is spelled out reason by reason
    out = run("show", "shop.order._can_go")
    assert "as a whole: 2 separate reasons" in out and "[shop, the base] True if not self.note; else len(kids) == 1" in out, out
    assert "(kids = self.line_ids.filtered(lambda l: l.flag))" in out and "[shop_ext] AND not self.line_ids" in out, out
    assert "as a whole" not in run("show", "shop.order._prepare"), "no chain, no block"

    # the WRITE-ONCE compute names who else writes its input; writers lists the computes that read a field
    out = run("show", "shop.order._compute_deadline")
    assert "WRITE-ONCE input: line_ids.deadline (shop.line.deadline) is also written by shop.order.action_push" in out, out
    out = run("writers", "shop.line", "deadline")
    assert "read by computes: shop.order.deadline (_compute_deadline" in out and "WRITE-ONCE: the compute sets it only while empty, so a later write of shop.line.deadline" in out, out
    assert "read by computes" not in run("writers", "shop.line", "plain")

    from odoo_agent import cmd_show as _cs  # noqa: E402
    W = ["    def _c(self):", "        for r in self:", "            if r.x:", "                r.d = r.x",
         "            elif not r.d:", "                r.d = False"]
    fw = _cs.hazards(W, 1, 6)
    assert 6 in fw and not _cs.only_once(W, 1, 6, fw, 6), fw                    # another branch sets it: not once
    W2 = ["    def _c(self):", "        for r in self:", "            if not r.d:", "                r.d = r.x"]
    fw = _cs.hazards(W2, 1, 4)
    assert _cs.only_once(W2, 1, 4, fw, 4), fw

    # a dict filled key by key and written through Command.update onto the asked model
    assert f"shop.order._sync  addons/shop/models/m.py:{ln(chr(39) + 'deadline' + chr(39) + '] = order.deadline')}" in out \
        and "written onto shop.line by Command.update" in out, out
    assert "_scratch" not in out, out

    # create path hands the input whole to a helper, update path reads one attribute
    from odoo_agent import cmd_show, project  # noqa: E402
    from odoo_agent.index import Index  # noqa: E402
    ix = Index(*project.resolve_roots(None, project.find_card(src), cwd=src), db=None, quiet=True, fresh=False)
    a, b = ln("def _run(self"), ln("def _run_ok(self") - 1
    got = cmd_show.branch_drops(ix, "shop.order", L, a, b)
    assert list(got) == [ln("if not rec:")] and "reads values k1, k2, k3" in got[ln("if not rec:")][0], got
    assert not cmd_show.branch_drops(ix, "shop.order", L, b + 1, ln("def _prepare(") - 1)       # update passes it whole

    # a truthy literal default on a tested field; a field without default is quiet
    a, b = ln("def _check(self"), len(L) - 1
    got = cmd_show.default_flags(ix, "shop.line", L, a, b)
    assert list(got) == [ln("if line.flag and")] and "DEFAULT: flag is True" in got[ln("if line.flag and")][0], got

    # a falsy id in a first-per-key loop also names the key slot
    F = ["    def _q(self, moves):", "        ids, seen = [], set()", "        for m in moves:",
         "            if m.wh_id.id not in seen:", "                ids.append(m.rule_id.id)", "                seen.add(m.wh_id.id)",
         "        return moves.filtered(lambda m: m.rule_id.id in ids)"]
    fl = cmd_show.hazards(F, 1, len(F))
    assert any("seen.add(...) at :6" in f for f in fl.get(7, [])), fl
    F2 = [F[0], "        ids = []", "        for m in moves:", "            ids.append(m.rule_id.id)", F[-1]]
    assert not any("slot" in f for fs in cmd_show.hazards(F2, 1, 5).values() for f in fs)

    # a slice that starts inside an else branch names the condition; a slice that shows the if does not
    B = ["    def f(self, is_buy):", "        if is_buy:", "            a = 1", "            b = 2", "        else:", "            c = 3",
         "            c = 3", "            d = 4", "            e = 5", "            g = 6", "        return a"]
    assert cmd_show.branch_flags(B, 1, 11, 7, 10) == {7: ["BRANCH: lines 7-10 run only when not is_buy (if at :2)"]}, \
        cmd_show.branch_flags(B, 1, 11, 7, 10)
    assert cmd_show.branch_flags(B, 1, 11, 2, 10) == {}                                        # the if is shown
    assert cmd_show.branch_flags(B, 1, 11, 6, 10) == {}                                        # 4 lines above: seen
    B[1] = "        if is_buy > 1:"
    assert cmd_show.branch_flags(B, 1, 11, 7, 10) == {}                                        # not a plain name

    # a cut never lands inside a bracketed statement
    S = ["    def f(self):", "        x = 1", "        if a and (", "            b or", "            c", "        ):",
         "            pass"]
    assert cmd_show.whole_statements(S, 1, 7, 1, 4) == (1, 6)
    assert cmd_show.whole_statements(S, 1, 7, 4, 7) == (3, 7)
    assert cmd_show.whole_statements(S, 1, 7, 1, 2) == (1, 2)
    from odoo_agent import mcp_server  # noqa: E402
    t = "── m  f.py:1-9 ──\n" + "\n".join(f"{n:>6}  x = 1" for n in range(1, 60)) + \
        "\n    60      if a and (\n    61          b or\n    62          c\n    63      ):\n    64          pass\n"
    old, mcp_server.MAX_OUT = mcp_server.MAX_OUT, len(t) - 50
    t += "".join(f"{n:>6}  y = 2\n" for n in range(65, 85))          # a long tail: really cut, after line 63
    try:
        got = mcp_server.cap(t, "odoo_show")
        assert "    63      ):" in got and "    70  " not in got, got[-300:]
        assert "    63      ):" not in mcp_server.cap(t, "odoo_where")
    finally:
        mcp_server.MAX_OUT = old

    # the MCP look-ups have the shell's -d all as all_modules=true (only the index look-ups; try/test keep their db)
    seen = []
    real_call, mcp_server.call = mcp_server.call, lambda argv: (seen.append(argv), ("x", False))[1]
    try:
        def tool(name, **a):
            return mcp_server.handle({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": a}})
        tool("odoo_where", model="sale.order", member="partner_id", all_modules="true")
        tool("odoo_show", target="a.b, c.d", all_modules="true")
        tool("odoo_map", module="portal")
        assert seen == [["where", "sale.order", "partner_id", "-d", "all"], ["show", "a.b", "-d", "all"],
                        ["show", "c.d", "-d", "all"], ["map", "portal"]], seen
    finally:
        mcp_server.call = real_call
    schema = {t["name"]: t["inputSchema"]["properties"] for t in mcp_server.tool_list()}
    assert "all_modules" in schema["odoo_show"] and "all_modules" in schema["odoo_fields"]
    assert "all_modules" not in schema["odoo_try"] and "all_modules" not in schema["odoo_verify"]
print("ok")
