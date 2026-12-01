"""Run: python3 tests/test_contract.py
route-missing / response-field: the module's own JS against the controllers that answer it. A field build called a
plural URL the controller declares singular (the HTML 404 read as JSON: 'Unexpected token') and read res.stage_rules
from a route returning stage_automations (saved rules vanished from the screen). Both fire; the forms core uses
(<path:>, a route path kept in a constant, a template ${...}, a joined '/x/' + id prefix, guards and text fallbacks,
comments, tours) do not.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import verify_contract  # noqa: E402

CTRL = '''from odoo import http
from odoo.http import request

BASE_URL = '/x/api/legacy'


class Api(http.Controller):
    @http.route('/x/api/automation/list', type='jsonrpc', auth='user')
    def auto_list(self):
        return {'stage_automations': [], 'activity_reminders': []}

    @http.route('/x/api/automation/save', type='jsonrpc', auth='user')
    def auto_save(self, **kw):
        if not kw:
            return {'status': 'error', 'message': 'nothing'}
        return {'status': 'ok', 'rule_id': 1}

    @http.route('/x/api/file/<path:path>', type='http', auth='user')
    def file(self, path):
        return request.make_response(path)

    @http.route(BASE_URL, type='jsonrpc', auth='user')
    def legacy(self):
        return {'ok': 1}

    @http.route(route="/x/api/item/<int:item_id>", type="jsonrpc", auth="user")
    def item(self, item_id):
        return {'name': 'x'}
'''


def run(js, name="app.js"):
    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "x_mod")
        os.makedirs(os.path.join(mod, "controllers"))
        os.makedirs(os.path.join(mod, "static", "src", "js"))
        open(os.path.join(mod, "__manifest__.py"), "w").write("{'name': 'x'}")
        open(os.path.join(mod, "controllers", "main.py"), "w").write(CTRL)
        path = os.path.join(mod, "static", "src", "js", name)
        open(path, "w").write(js)
        lines = js.split("\n")
        verify_contract._HANDLERS.clear()
        return verify_contract.check_contract(path, lines, set(range(1, len(lines) + 1)), mod, {}, [])


# the two field bugs
got = run("async function load() {\n    const res = await apiRpc('/x/api/automations/list');\n    state.rules = res.stage_rules || [];\n}\n")
assert [g[2] for g in got] == ["route-missing"] and got[0][1] == "ERROR" and "closest route of the project: /x/api/automation/list" in got[0][3], got
got = run("async function load() {\n    const res = await apiRpc('/x/api/automation/list');\n    state.rules = res.stage_rules || [];\n"
          "    state.reminders = res.activity_reminders;\n}\n")
assert [(g[0], g[2]) for g in got] == [(3, "response-field")] and "res.stage_rules" in got[0][3] \
    and "returns only activity_reminders, stage_automations" in got[0][3], got
# what core does: none of these fires
ok = run("""async function a(id, p) {
    // rpc("/x/api/nowhere") in a comment is no call
    const r1 = await rpc(`/x/api/item/${id}`);
    const r2 = await rpc(`/x/api/file/${p.dir}/${p.name ? p.name : 'x'}`);
    const r3 = await rpc('/x/api/legacy');
    const r4 = await rpc('/x/api/item/' + id);
    const res = await rpc('/x/api/automation/save', {});
    if (res.error) { notify(res.error); }
    notify(res.message || "Saved");
    if (!res.rule_id) { return; }
    return r1.name + r2 + r3.ok + r4.name;
}
""")
assert ok == [], ok
assert run("rpc('/x/api/nowhere');\n", name="my_tour.js") == []                 # tours navigate pages
# a fetch Response read with .json(): its data comes in the next then
assert run("fetch('/x/api/automation/list').then(r => r.json()).then(data => show(data.stage_automations));\n") == []
# the next call's answer in the same variable name is not this call's
assert run("rpc('/x/api/automation/save', {}).then(function (data) { go(data.rule_id); });\n"
           "rpc('/x/api/automation/list').then(function (data) { go(data.stage_automations); });\n") == []
print("ok")
