"""Run: python3 tests/test_picker.py
Checks that picker.js and the bookmarklet built from it parse as JavaScript, keep no full-line comment, and that the
page the CLI writes links to it.
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)
import shutil
import subprocess
import sys
import tempfile
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from odoo_agent import cmd_picker  # noqa: E402

link = cmd_picker.bookmarklet()
assert link.startswith("javascript:(function") and len(link) < 60000, len(link)
body = urllib.parse.unquote(link[len("javascript:"):])
assert not any(ln.lstrip().startswith("//") for ln in body.splitlines())
node = shutil.which("node")
if node:
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(body)
    for path in (f.name, os.path.join(os.path.dirname(cmd_picker.__file__), "picker", "picker.js")):
        r = subprocess.run([node, "--check", path], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    os.unlink(f.name)

# pack() in headless Chrome on a synthetic page: every matching rule in cascade order, the
# 60-rule cap with the cut count, @media that applies kept, print / :hover rules left out, duplicates folded, inline
# style, and the "key: value" text format `odoo-agent pick` parses. Skipped when there is no Chrome.
import signal  # noqa: E402
import socket  # noqa: E402
import re  # noqa: E402
import time  # noqa: E402
import urllib.request  # noqa: E402

from odoo_agent import cdp  # noqa: E402

exe = shutil.which("google-chrome") or shutil.which("chromium")


def window_ok(got):
    short, xp, full = got
    return (short.startswith("[odoo-agent pick] ") and short.rstrip().endswith("inherit snippet") and xp == "//div[@id='box']\n"
            and "css rules: " in full and "utilities: " in full and len(full) > len(short) > len(xp))

if exe:
    gen = "".join(f".a{{--v{i}:{i}}}" for i in range(70))
    # + a page-wide rule (div), a utility (.me-1), Odoo 20 body class, a website-like block with
    # no id / name under an id'd anchor, a named field and a text-only link (no xpath may use the text)
    html = ("<style>#box{color:red}.a{padding:1px}.a{padding:1px}div{margin:0}*{box-sizing:border-box}.me-1{margin-right:4px}"
            "@media (min-width:1px){.a.b{border:1px solid blue}}"
            "@media print{.a{color:green}}.a:hover{color:pink}</style><style>" + gen + "</style>"
            '<body class="o_portal_portal_my_details o_lazy_js_waiting"><div id="box" class="a b me-1" style="width:10px">hi'
            '<span><b>x</b></span></div><div id="navbarTagGroups"><p>z</p><ul class="nav"><li><a class="nav-link">Home</a></li></ul>'
            '<ul class="nav o_tags"><li><a class="nav-link">Contact us</a></li></ul></div>'
            '<input name="name" class="form-control"></body>')
    tmp = tempfile.mkdtemp(prefix="picker-test-")
    page = os.path.join(tmp, "p.html")
    open(page, "w").write(html)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    chrome = subprocess.Popen([exe, "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={tmp}/profile",
                               f"--remote-debugging-port={port}", "file://" + page],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2)
                break
            except OSError:
                time.sleep(0.5)
        tab = cdp.Tab(next(t for t in cdp.targets(port) if t.get("type") == "page")["webSocketDebuggerUrl"])
        time.sleep(0.5)
        # every check runs the bookmarklet's own code (comments and indentation stripped), the one users get
        src = body
        text = tab.evaluate(src + ";(() => { const t = window.__oaPicker.text(document.getElementById('box')); "
                            "window.__oaPicker.stop(); return t; })()")
        lines = text.splitlines()
        assert lines[0].startswith("[odoo-agent pick] "), lines[0]
        assert all(ln.startswith("  ") or ": " in ln for ln in lines[1:]), text
        keys = [ln.split(": ", 1)[0] for ln in lines[1:] if not ln.startswith("  ")]
        assert keys[:2] == ["url", "kind"] and keys[-1] == "html" and "note" in keys, keys
        # page-wide (div, *) left out, the utility collapsed, the rest capped at 60
        assert "css rules: 60 of 76 matched rules shown, 13 cut, 2 page-wide (*, bare tags) left out, 1 utilities below" in lines, text
        rules = [ln.strip() for ln in lines if ln.startswith("  ")]
        assert len(rules) == 60 and rules[-1] == "#box { color: red } (inline <style>)", rules[-3:]
        assert "@media (min-width: 1px)" in rules[-2] and ".a.b" in rules[-2], rules[-2]
        assert not any("green" in r or "pink" in r or r.startswith(("div ", "* ", ".me-1")) for r in rules)
        assert "utilities: .me-1 { margin-right: 4px }" in lines, text
        assert "inline style: width:10px" in lines and "xpath: //div[@id='box']" in lines, text
        assert "html: <div " in text and "<span>...</span></div>" in text, text           # element + one level
        # Odoo 20 body class -> template guess, no ir.ui.view main object
        assert "template: portal.portal_my_details (guess from body class o_portal_portal_my_details)" in lines, text

        def run(js):
            return tab.evaluate(src + ";(() => { const r = (" + js + "); window.__oaPicker.stop(); return r; })()")
        # three modes: short (6 to 10 lines, ends with the odoo_pick hint), xpath only (1 line), full (above)
        short = run("window.__oaPicker.text(document.getElementById('box'), 'short')").splitlines()
        assert 4 <= len(short) <= 10 and short[0].startswith("[odoo-agent pick] ") and short[-1].startswith("run odoo_pick"), short
        assert "element: <div> #box" in short and not any(ln.startswith(("css", "style", "html")) for ln in short), short
        one = run("window.__oaPicker.text(document.getElementById('box'), 'xpath')")
        assert one == "//div[@id='box']\n", one
        # no id / name: the nearest identified ancestor + positional steps; never the text; hasclass only for o_ classes
        links = run("Array.from(document.querySelectorAll('a.nav-link')).map((a) => window.__oaPicker.pack(a).xpaths)")
        assert links[0][0] == "//div[@id='navbarTagGroups']/ul[1]/li[1]/a[1]", links
        assert links[1][0] == "//div[@id='navbarTagGroups']/ul[2]/li[1]/a[1]", links
        ul = run("window.__oaPicker.pack(document.querySelector('ul.o_tags')).xpaths")
        assert ul == ["//div[@id='navbarTagGroups']/ul[2]", "//div[@id='navbarTagGroups']//ul[hasclass('o_tags')]",
                      "//ul[hasclass('o_tags')]"], ul
        assert run("window.__oaPicker.pack(document.querySelector('input[name=name]')).xpaths[0]") == "//input[@name='name']"
        # the click handler picks the mode from the modifier keys: plain = short, Alt = xpath only, Shift = full
        got = []
        for mods in ("{}", "{altKey: true}", "{shiftKey: true}"):
            got.append(tab.evaluate(src + ";(() => { let t = null; navigator.clipboard.writeText = (x) => { t = x; return Promise.resolve(); };"
                                    "document.getElementById('box').dispatchEvent(new MouseEvent('click', Object.assign({bubbles: true,"
                                    " cancelable: true}, " + mods + "))); window.__oaPicker && window.__oaPicker.stop(); return t; })()"))
        assert window_ok(got), got
        # Ctrl+click (Cmd+click on a Mac) on a field copies its technical name and closes the picker, like every pick;
        # off anything named nothing is copied and the picker keeps running. The page's body class names a portal
        # template (a named thing too): cleared here, put back after the Ctrl+click checks
        body_cls = tab.evaluate("(() => { const c = document.body.className; document.body.className = ''; return c; })()")

        def ctrl_click(where, init):
            return tab.evaluate(src + ";(() => { let t = null; navigator.clipboard.writeText = (x) => { t = x; return Promise.resolve(); };"
                                "const w = document.createElement('div'); w.className = 'o_field_widget o_field_many2one'; w.setAttribute('name', 'partner_id');"
                                "w.innerHTML = '<span id=\"fw\">Azure</span>'; document.body.append(w);"
                                "const o = document.createElement('p'); o.id = 'nf'; o.textContent = 'not a field'; document.body.append(o);"
                                f"document.getElementById('{where}').dispatchEvent(new MouseEvent('click', {init}));"
                                "const on = !!window.__oaPicker; window.__oaPicker && window.__oaPicker.stop(); w.remove(); o.remove(); return [t, on]; })()")
        got_n = ctrl_click("fw", "{ctrlKey: true, bubbles: true}")
        assert got_n == ["partner_id", False], got_n
        assert ctrl_click("fw", "{metaKey: true, bubbles: true}") == ["partner_id", False]
        assert ctrl_click("nf", "{ctrlKey: true, bubbles: true}") == [None, True]
        # a form label is its field too (label for= the input inside the widget); off a field the word goes in the
        # picker's own card, no second card stacks on it
        lab = tab.evaluate(src + ";(() => { let t = null; navigator.clipboard.writeText = (x) => { t = x; return Promise.resolve(); };"
                           "const l = document.createElement('label'); l.className = 'o_form_label'; l.setAttribute('for', 'partner_id_0'); l.textContent = 'Customer';"
                           "const w = document.createElement('div'); w.className = 'o_field_widget o_field_many2one'; w.setAttribute('name', 'partner_id');"
                           "w.innerHTML = '<input id=\"partner_id_0\">'; document.body.append(l, w);"
                           "l.dispatchEvent(new MouseEvent('click', {ctrlKey: true, bubbles: true}));"
                           "const on = !!window.__oaPicker; window.__oaPicker && window.__oaPicker.stop(); l.remove(); w.remove(); return [t, on]; })()")
        assert lab == ["partner_id", False], lab
        # a read-only field: no input carries the label's id, the name in for= finds the widget
        ro = tab.evaluate(src + ";(() => { let t = null; navigator.clipboard.writeText = (x) => { t = x; return Promise.resolve(); };"
                          "const l = document.createElement('label'); l.className = 'o_form_label'; l.setAttribute('for', 'date_order_0'); l.textContent = 'Order Date';"
                          "const w = document.createElement('div'); w.className = 'o_field_widget o_field_datetime'; w.setAttribute('name', 'date_order');"
                          "w.innerHTML = '<span>11/14/2026</span>'; document.body.append(l, w);"
                          "l.dispatchEvent(new MouseEvent('click', {ctrlKey: true, bubbles: true}));"
                          "window.__oaPicker && window.__oaPicker.stop(); l.remove(); w.remove(); return t; })()")
        assert ro == "date_order", ro
        msg = tab.evaluate(src + ";(() => { const before = document.body.children.length;"
                           "const o = document.createElement('p'); o.textContent = 'not a field'; document.body.append(o);"
                           "o.dispatchEvent(new MouseEvent('click', {ctrlKey: true, bubbles: true}));"
                           "const said = (document.querySelector('[data-oa-msg]') || {}).textContent || '';"
                           "const grew = document.body.children.length - before - 1;"
                           "window.__oaPicker && window.__oaPicker.stop(); o.remove(); return [said, grew]; })()")
        assert msg[0].startswith("Nothing named here") and msg[1] == 0, msg
        # Ctrl+click copies the bare technical name of whatever is named, every pick lists the identifiers: Odoo 17 and
        # 20 web client shapes (view_button.xml name / type, statusbar data-value, notebook a / button nav-link name,
        # navbar data-menu-xmlid / data-section), a fake OWL tree with the form arch (groups and separators are named
        # there), the search model (facets, filters, panel sections), env.config.viewId, the menu service, and xml ids
        # read with ir.model.data search_read through a fake orm (the click waits for them)
        tab.evaluate(r"""(() => {
        const X = {'ir.ui.view,77': 'sale.view_order_form', 'ir.ui.view,88': 'base.res_partner_kanban_view',
                   'ir.ui.view,99': 'sale.view_quotation_tree', 'ir.actions.%,312': 'sale.action_view_invoice',
                   'ir.actions.%,400': 'sale.action_quotations', 'ir.ui.view,55': 'sale.view_sales_order_filter'};
        const call = (model, method, args) => {
            const [[, , m], [, , id]] = args[0], x = model === 'ir.model.data' && method === 'search_read' && X[m + ',' + id];
            return new Promise((r) => setTimeout(() => r(x ? [{ module: x.split('.')[0], name: x.split('.').slice(1).join('.') }] : []), 5));
        };
        // the app's root opens the same action as its Quotations menu, as on a real Sales / Purchase app
        const tree = { id: 9, name: 'Sales', xmlid: 'sale.sale_menu_root', actionID: 400, childrenTree: [{ id: 10, name: 'Orders', xmlid: 'sale.sale_order_menu', children: [11],
            childrenTree: [{ id: 11, name: 'Quotations', xmlid: 'sale.menu_sale_quotations', actionID: 400, childrenTree: [] }] }] };
        const node = (el, props, env, kids) => { const c = { props, env: env || {} }; const n = { component: c, bdom: { el }, children: kids || {}, props }; c.__owl__ = n; return n; };
        const fixture = (html, v, model, type, viewId, resId, build) => {
            const w = document.createElement('div'); w.id = '__fx'; w.innerHTML = html; document.body.append(w);
            if (!v) return;
            const q = (s) => w.querySelector(s);
            // the form's action: 17 from the URL hash (#action=400), 18+ the controller's id; the xml id is read
            const action = type !== 'form' ? { xml_id: 'x.action', id: 50, res_model: model } : v === 17 ? { res_model: model } : { id: 400, res_model: model };
            const services = { orm: { call }, action: { currentController: { action, view: { type }, props: { resModel: model, resId, type } } } };
            const byId = (m, id) => (m.id === id ? m : (m.childrenTree || []).map((c) => byId(c, id)).find(Boolean));
            if (v >= 18) services.menu = { getMenu: (id) => (id === 9 ? { id: 9, xmlid: 'sale.sale_menu_root', actionID: 400 } : byId(tree, id)), getCurrentApp: () => tree, getMenuAsTree: () => tree };
            const env = { config: { viewId, viewType: type }, services };
            const act = node(q('#act'), {}, env, build(node, q, env));
            window.odoo = { info: { server_version: v + '.0' }, __WOWL_DEBUG__: { root: node(document.body, {}, { services }, { act }).component } };
        };
        const items = [{ type: 'filter', name: 'my_quotation', description: 'My Quotations', groupId: 1, isActive: true },
                       { type: 'groupBy', name: 'salesperson', fieldName: 'user_id', description: 'Salesperson', groupId: 2 },
                       { type: 'field', fieldName: 'user_id', description: 'Salesperson', groupId: 3 }];
        const sm = { resModel: 'sale.order', searchViewId: 55, facets: [{ groupId: 1 }], getSearchItems: (p) => items.filter(p),
                     getSections: () => [{ fieldName: 'categ_id', type: 'category', description: 'Product Category' }] };
        const arch = '<form><header><button name="action_confirm" type="object"/><field name="state" field_id="state_0"/></header><sheet>' +
            '<div class="oe_button_box" name="button_box"><button name="312" type="action"><field name="invoice_count" field_id="invoice_count_0"/></button></div>' +
            '<group name="sale_header"><field name="partner_id" field_id="partner_id_0"/></group><separator string="Pricing" name="pricing"/>' +
            '<notebook><page name="order_lines" string="Order Lines"><field name="order_line" field_id="order_line_0"/></page></notebook></sheet></form>';
        window.__oaScreens = {
            form: (v) => fixture(`<div class="o_web_client"><nav class="o_main_navbar">` + (v === 17
                ? '<a class="dropdown-item o_app" data-menu-xmlid="sale.sale_menu_root" data-section="9" href="#menu_id=9&action=400"><span id="menu">Sales</span></a>'
                : '<a class="o_nav_entry" data-menu-xmlid="sale.sale_menu_root" data-section="9" href="/odoo/action-400"><span id="menu">Sales</span></a>') +
                `</nav><div class="o_action_manager"><div class="o_action" id="act">
                <div class="o_control_panel"><ol class="breadcrumb"><li class="breadcrumb-item active"><span id="bc">S00005</span></li></ol>
                 <div class="o_searchview"><div class="o_searchview_facet"><span id="fac">My Quotations</span></div></div>
                 <div class="o_dropdown_container o_filter_menu"><span class="o_menu_item" id="fi">My Quotations</span></div>
                 <div class="o_dropdown_container o_group_by_menu"><span class="o_menu_item" id="gi">Salesperson</span></div></div>
                <div class="o_search_panel"><section class="o_search_panel_section"><header class="o_search_panel_section_header"><b id="sp">Product Category</b></header></section></div>
                <div class="o_form_view" id="form"><div class="o_form_renderer">
                 <div class="o_form_statusbar"><button name="action_confirm" type="object" class="btn"><span id="bconf">Confirm</span></button>
                  <div class="o_field_widget o_field_statusbar" name="state"><div class="o_statusbar_status"><button type="button" class="o_arrow_button" data-value="sale" id="sbv">Sales Order</button></div></div></div>
                 <div class="o_form_sheet" id="sheet">
                  <div class="oe_button_box"><button class="oe_stat_button" name="312" type="action" id="smart"><div class="o_field_widget o_field_statinfo" name="invoice_count"><span id="statv">2</span></div></button></div>
                  <div class="o_inner_group" id="grp"><div class="o_wrap_label"><label class="o_form_label" for="partner_id_0" id="plab">Customer</label></div>
                   <div class="o_field_widget o_field_many2one" name="partner_id"><input id="partner_id_0"></div></div>
                  <div class="o_horizontal_separator" id="sep">Pricing</div><label class="o_form_label" id="flab">Terms</label>
                  <div class="o_notebook"><div class="o_notebook_headers"><ul class="nav"><li class="nav-item">` + (v === 17
                    ? '<a class="nav-link active" name="order_lines" href="#" id="tab">Order Lines</a>'
                    : '<button class="nav-link active" name="order_lines" id="tab">Order Lines</button>') +
                  `</li></ul></div><div class="o_notebook_content tab-content"><div class="tab-pane active" id="pane">
                   <div class="o_field_widget o_field_one2many" name="order_line"><table id="lines"><tbody><tr data-id="r1">
                   <td class="o_data_cell" name="product_id" id="cell">Desk</td></tr></tbody></table></div></div></div></div>
                 </div></div></div></div></div></div>`,
                // 17: the record id from the URL hash (the controller's resId left out); 18+: from the controller
                v, 'sale.order', 'form', 77, v === 17 ? undefined : 5, (node, q, env) => {
                    if (v === 17) history.replaceState(null, '', '#id=5&cids=1&action=400&model=sale.order&view_type=form');
                    env.searchModel = sm;
                    const lines = node(q('#lines'), { list: { resModel: 'sale.order.line' } });
                    const xmlDoc = new DOMParser().parseFromString(arch, 'text/xml');
                    return { form: node(q('#form'), { record: { resModel: 'sale.order', resId: 5 }, archInfo: { xmlDoc } }, env, { lines }) };
                }),
            kanban: (v) => fixture(`<div class="o_web_client"><div class="o_action" id="act"><div class="o_kanban_renderer" id="kr">
                <article class="o_kanban_record" id="kcard"><span id="kspan">Azure</span>
                <div class="o_field_widget o_field_many2one_avatar_user" name="user_id"><span id="kfield">Mitchell</span></div>
                <a name="action_open" type="object"><i id="kbtni">o</i></a></article><div id="kempty">.</div></div></div></div>`,
                v, 'res.partner', 'kanban', 88, undefined, (node, q) => ({ kr: node(q('#kr'), { list: { resModel: 'res.partner' } }, {},
                    { card: node(q('#kcard'), { record: { resModel: 'res.partner', resId: 3 } }) }) })),
            // + a <widget> column: its cell has no name and no column id (20), the header at its place names it
            list: (v) => fixture(`<div class="o_web_client"><div class="o_action" id="act"><div class="o_cp_action_menus"><div class="o-dropdown dropdown"><button class="dropdown-toggle"><i class="fa fa-cog" data-tooltip="Actions" id="gear17"></i></button></div></div><div class="o_list_renderer" id="lr"><table><thead><tr>
                <th data-name="amount_total"><span id="ths">Total</span></th><th><span id="thw">Stock</span></th></tr></thead><tbody><tr data-id="r1"><td class="o_data_cell">
                <button name="action_preview" type="object"><span id="lbtns">Preview</span></button></td><td class="o_data_cell"><div class="o_widget"><i id="lwid">!</i></div></td></tr></tbody></table><div id="lempty">.</div></div></div></div>`,
                v, 'sale.order', 'list', 99, undefined, (node, q) => {
                    const lr = node(q('#lr'), { list: { resModel: 'sale.order' } });
                    lr.component.columns = [{ type: 'field', name: 'amount_total' }, { type: 'widget', name: 'qty_at_date_widget', widget: 'qty_at_date_widget' }];
                    return { lr };
                }),
            // the pieces real Odoo 20 screens showed (sale.order form, Enterprise navbar): the order_line column group
            // (td name="product_and_description" + .o_column_group_field, its header without data-name), the chatter,
            // the search input, the gear Actions menu, the Enterprise brand, a dropdown group header, a menu_id link,
            // a nested menu item <a href> that Odoo's own WebClient.onGlobalClick stops on Ctrl+click (mimicked)
            real20: (v) => fixture(`<div class="o_web_client"><nav class="o_main_navbar"><a href="/odoo" class="o_menu_toggle"><span class="o_menu_brand" id="brand">Sales</span></a>
                <div class="o-dropdown--menu dropdown-menu"><div class="dropdown-menu_group dropdown-header" id="mgroup">Orders</div>
                <a class="dropdown-item o_dropdown_menu_group_entry" href="/odoo/action-400" data-menu-xmlid="sale.menu_sale_quotations" data-section="11" id="nested">Quotations</a>
                <a class="dropdown-item" href="#menu_id=11&action=400" id="menuid">Old link</a></div></nav>
                <div class="o_action_manager"><div class="o_action" id="act"><div class="o_control_panel">
                 <div class="o_searchview"><div class="o_searchview_input_container"><input class="o_searchview_input" id="sinput"></div></div>
                 <div class="o_cp_action_menus"><button class="btn o-dropdown dropdown-toggle dropdown" data-tooltip="Actions" aria-label="Actions menu"><i class="oi" id="gear"></i></button></div></div>
                <div class="o_form_view" id="form"><div class="o_form_renderer"><div class="o_form_sheet" id="sheet">
                 <div class="o_field_widget o_field_one2many" name="order_line"><table id="lines"><thead><tr><th><span id="thgroup">Description</span></th></tr></thead>
                 <tbody><tr data-id="r1"><td class="o_data_cell o_field_cell" name="product_and_description" data-column-id="column_19" id="tdgroup">
                 <div class="o_column_group_field" data-field-name="label"><div name="label" class="o_field_widget o_field_sol_label_text"><div name="account_label_text_readonly"><span id="glabel">Ergo Chair</span></div></div></div></td></tr></tbody></table></div>
                </div></div>
                <div class="o-mail-Chatter"><div class="o-mail-Chatter-topbar"><button class="o-mail-Chatter-sendMessage btn" id="send">Send message</button><button class="o-mail-Chatter-logNote btn" id="note">Log note</button>
                 <div class="o-mail-Followers"><button class="o-mail-Followers-button btn"><i id="follow"></i></button></div></div>
                 <div class="o-mail-Message" id="msg"><div class="o-mail-Message-body" id="mbody">hello</div><div class="o-mail-ActionList"><button class="o-mail-ActionList-button o-mail-Message-moreAction" name="more-action:undefined"><i id="more"></i></button>
                 <button class="o-mail-ActionList-button" name="toggle-star"><i id="star"></i></button></div></div>
                 <div class="o-mail-Activity" id="actv"><span id="actvtext">Call</span></div></div></div></div></div></div>`,
                v, 'sale.order', 'form', 77, 5, (node, q, env) => {
                    env.searchModel = sm;
                    const lines = node(q('#lines'), { list: { resModel: 'sale.order.line' } });
                    lines.component.columns = [{ id: 'column_19', type: 'column_group', name: 'product_and_description', fields: [{ name: 'label' }] }];
                    const label = node(q('[name=account_label_text_readonly]'), { name: 'label', record: { resModel: 'sale.order.line', resId: 46 } });
                    lines.children = { label };
                    const xmlDoc = new DOMParser().parseFromString('<form><sheet><field name="order_line" field_id="order_line_0"><list>' +
                        '<column name="product_and_description"><field name="label"/></column></list></field></sheet></form>', 'text/xml');
                    const msg = node(q('#msg'), { message: { id: 1802 } }), actv = node(q('#actv'), { activity: { id: 9 } });
                    return { form: node(q('#form'), { record: { resModel: 'sale.order', resId: 5 }, archInfo: { xmlDoc } }, env, { lines, msg, actv }) };
                }),
            // purchase.order (20): header groups with no name; a group's title (<group string="purchase">) drawn as a
            // separator inside its InnerGroup
            po: (v) => fixture(`<div class="o_web_client"><div class="o_action" id="act"><div class="o_form_view" id="form"><div class="o_form_renderer"><div class="o_form_sheet">
                <div class="o_group row"><div class="o_inner_group grid col-lg-6" id="pog1"><div class="o_cell"><label class="o_form_label" for="partner_id_0">Vendor</label></div>
                 <div class="o_cell"><div class="o_field_widget" name="partner_id"><input id="partner_id_0"></div></div>
                 <div class="o_cell"><div class="o_field_widget" name="partner_ref"><input id="partner_ref_0"></div></div><div class="o_cell" id="pogpad"> </div></div>
                 <div class="o_inner_group grid col-lg-6"><div class="o_field_widget" name="date_order"><input id="date_order_0"></div></div></div>
                <div class="o_group row"><div class="o_inner_group grid col-lg-6"><div class="g-col-md-2"><div class="o_horizontal_separator text-uppercase" id="potitle">purchase</div></div>
                 <div class="o_field_widget" name="user_id"><input id="user_id_0"></div></div></div></div></div></div></div></div>`,
                v, 'purchase.order', 'form', 66, 7, (node, q, env) => {
                    const xmlDoc = new DOMParser().parseFromString('<form><sheet><group><group><field name="requisition_type" invisible="1"/><field name="partner_id" field_id="partner_id_0"/>' +
                        '<field name="partner_ref" field_id="partner_ref_0"/></group><group><field name="date_order" field_id="date_order_0"/></group></group>' +
                        '<group><group name="purchase_info" string="purchase"><field name="user_id" field_id="user_id_0"/></group></group>' +
                        '<field name="order_line"><list><field name="partner_id" invisible="1"/></list></field></sheet></form>', 'text/xml');
                    return { form: node(q('#form'), { record: { resModel: 'purchase.order', resId: 7 }, archInfo: { xmlDoc } }, env) };
                }),
            newform: (v) => fixture(`<div class="o_web_client"><div class="o_action" id="act"><div class="o_form_view" id="form"><div class="o_form_sheet"><span id="nsheet">.</span></div></div></div></div>`,
                v, 'sale.order', 'form', 77, undefined, (node, q, env) => ({ form: node(q('#form'), { record: { resModel: 'sale.order', resId: false } }, env) })),
            web: () => { const h = document.documentElement.dataset; h.viewXmlid = 'website_sale.product'; h.mainObject = 'product.template(5,)';
                fixture(`<div id="wrapwrap"><main><div data-oe-model="product.template" data-oe-id="5" data-oe-field="name"><span id="wname">Desk</span></div>
                <section data-snippet="s_banner" data-name="Banner"><p id="wsnip">x</p></section>
                <div data-oe-model="ir.ui.view" data-oe-id="42" data-oe-xpath="/t[1]/div[1]"><p id="warchp">y</p></div><p id="wplain">z</p></main></div>`); },
        };
        window.__oaEnd = () => { window.__oaPicker && window.__oaPicker.stop(); document.getElementById('__fx').remove(); delete window.odoo;
            delete document.documentElement.dataset.viewXmlid; delete document.documentElement.dataset.mainObject; history.replaceState(null, '', location.pathname); };
        })()""")

        def ctrl(screen, v, where, mods="{ctrlKey: true}"):
            # hover with the key held, then click and wait for the copy (xml ids in flight first); [copied, picker
            # still on, toast]
            return tab.evaluate("(async () => { let t = null; navigator.clipboard.writeText = (x) => { t = x; return Promise.resolve(); };"
                                f"window.__oaScreens.{screen}({v});"
                                "const og = (ev) => { if ((ev.ctrlKey || ev.metaKey) && ev.target.closest('a[href]')) ev.stopImmediatePropagation(); };"
                                "window.addEventListener('click', og, true); window.__pressed = 0; const pr = () => { window.__pressed++; };"
                                "document.addEventListener('mousedown', pr); document.addEventListener('pointerdown', pr);" + src + ";"
                                f"const el = document.getElementById('{where}'), o = Object.assign({{bubbles: true, cancelable: true}}, {mods});"
                                "el.dispatchEvent(new MouseEvent('mousemove', o)); await new Promise((r) => setTimeout(r, 0));"
                                "for (const t of ['pointerdown', 'mousedown', 'pointerup', 'mouseup']) el.dispatchEvent(new MouseEvent(t, o));"
                                "el.dispatchEvent(new MouseEvent('click', o));"
                                "for (let i = 0; i < 150 && t === null; i++) await new Promise((r) => setTimeout(r, 20));"
                                "await new Promise((r) => setTimeout(r, 0));"
                                "const on = !!window.__oaPicker, toast = document.body.lastElementChild.textContent;"
                                "const left = [window.__pressed, document.querySelectorAll('[data-oa-href]').length];"
                                "window.removeEventListener('click', og, true); document.removeEventListener('mousedown', pr); document.removeEventListener('pointerdown', pr);"
                                "window.__oaEnd(); return [t, on, toast, left]; })()")
        common = {"statv": ("invoice_count", "Field name", "sale.order.invoice_count in button sale.action_view_invoice (action 312)"),
                  "smart": ("sale.action_view_invoice", "Button name", "with field invoice_count in form view sale.view_order_form"),
                  "bconf": ("action_confirm", "Button name", "button action_confirm (object) in form view sale.view_order_form"),
                  "sbv": ("sale", "Statusbar value", "sale.order.state = 'sale' (statusbar value)"),
                  "plab": ("partner_id", "Field name", "sale.order.partner_id in form view"), "grp": ("sale_header", "Group name", ""),
                  "sep": ("pricing", "Separator", ""), "tab": ("order_lines", "Page name", '("Order Lines")'),
                  "pane": ("order_lines", "Page name", ""), "cell": ("product_id", "Field name", "sale.order.line.product_id in sale.order.order_line"),
                  "sheet": ("sale.view_order_form", "View xml id", ""), "bc": ("sale.view_order_form", "View xml id", ""),
                  "flab": ("Terms", "Label", 'label "Terms"'),         # a label with no field: its text
                  "fac": ("my_quotation", "Search facet", "facet filter my_quotation in sale.order search view"),
                  "fi": ("my_quotation", "Filter name", ""), "gi": ("user_id", "Filter name", "group by salesperson (user_id)"),
                  "sp": ("categ_id", "Search panel field", "search panel categ_id (category)")}
        cases = [("form", v, k, *e) for v in (17, 20) for k, e in common.items()] + [
            ("form", 17, "menu", "sale.sale_menu_root", "Menu xml id", "(action 400)"),                    # 17: the href
            ("form", 20, "menu", "sale.sale_menu_root", "Menu xml id", "(action sale.action_quotations)"),   # menu service
            ("kanban", 20, "kspan", "res.partner,3", "Record", "in kanban view base.res_partner_kanban_view"),
            ("kanban", 20, "kfield", "user_id", "Field name", "res.partner.user_id"),
            ("kanban", 20, "kbtni", "action_open", "Button name", ""),
            ("kanban", 20, "kempty", "base.res_partner_kanban_view", "View xml id", "of res.partner"),
            ("list", 17, "ths", "amount_total", "Field name", "sale.order.amount_total in list view sale.view_quotation_tree"),
            ("list", 17, "lbtns", "action_preview", "Button name", ""),
            ("list", 17, "lempty", "sale.view_quotation_tree", "View xml id", ""),
            ("web", "", "wname", "name", "Field name", "product.template.name (record 5) in template website_sale.product"),
            ("web", "", "wsnip", "s_banner", "Block name", '("Banner")'),
            ("web", "", "warchp", "ir.ui.view,42", "Template", "at /t[1]/div[1]"),     # no session: the id, not the xml id
            ("web", "", "wplain", "product.template,5", "Record", ""),
            ("list", 17, "thw", "qty_at_date_widget", "Widget name", ""), ("list", 17, "lwid", "qty_at_date_widget", "Widget name", ""),
            ("real20", 20, "glabel", "label", "Field name", "sale.order.line.label in sale.order.order_line"),
            ("real20", 20, "tdgroup", "product_and_description", "Column name", ""),
            ("real20", 20, "thgroup", "product_and_description", "Column name", ""),
            ("real20", 20, "send", "Chatter.sendMessage", "Mail part", ""), ("real20", 20, "note", "Chatter.logNote", "Mail part", ""),
            ("real20", 20, "follow", "Followers.button", "Mail part", ""), ("real20", 20, "mbody", "mail.message,1802", "Record", ""),
            ("real20", 20, "more", "Message.moreAction", "Mail part", ""), ("real20", 20, "star", "toggle-star", "Mail part", "message action"),
            ("real20", 20, "actvtext", "mail.activity,9", "Record", ""),
            ("real20", 20, "sinput", "sale.view_sales_order_filter", "Search view xml id", ""),
            ("real20", 20, "sheet", "sale.view_order_form", "View xml id", ""), ("real20", 20, "gear", "sale.view_order_form", "View xml id", ""),
            ("real20", 20, "brand", "sale.sale_menu_root", "Menu xml id", ""), ("real20", 20, "mgroup", "sale.sale_order_menu", "Menu xml id", ""),
            ("real20", 20, "nested", "sale.menu_sale_quotations", "Menu xml id", ""), ("real20", 20, "menuid", "sale.menu_sale_quotations", "Menu xml id", ""),
            ("po", 20, "pog1", "ir.ui.view,66", "View xml id", ""), ("po", 20, "pogpad", "ir.ui.view,66", "View xml id", ""),
            ("po", 20, "potitle", "purchase_info", "Group name", ""), ("po", 17, "pog1", "ir.ui.view,66", "View xml id", ""),
            ("newform", 20, "nsheet", "sale.view_order_form", "View xml id", ""), ("newform", 17, "nsheet", "sale.view_order_form", "View xml id", ""),
        ]
        bad = []
        for screen, v, where, want, kind, detail in cases:
            got = ctrl(screen, v, where)
            # nothing of the page saw the press, and every link has its href back
            if got[0] != want or got[1] or kind + " copied" not in got[2] or detail not in got[2] or got[3] != [0, 0]:
                bad.append((screen, v, where, want, got))
        assert not bad, "\n".join(map(str, bad))
        assert ctrl("form", 20, "bconf", "{metaKey: true}")[0] == "action_confirm"          # Cmd on a Mac
        # a plain click, Alt and Shift still give the pick, the xpath and the full pick, now with the identifiers
        # that apply: the named things under the pointer, the record, the window action, the active search, the menu
        ids20 = ["view: form sale.view_order_form (id 77)", "record: sale.order,5", "action: sale.action_quotations (id 400, sale.order)",
                 "search: filter my_quotation", "menu: Sales / Orders / Quotations (sale.menu_sale_quotations)"]
        for v, ids in ((20, ids20), (17, ids20[:4])):            # 17: no menu service, the action from the URL hash
            short, alt, full = (ctrl("form", v, "statv", m)[0] for m in ("{}", "{altKey: true}", "{shiftKey: true}"))
            # the header names the action by its xml id once read (20: the controller has its id only)
            assert short.startswith("[odoo-agent pick] Odoo 17.0: backend form of sale.order\n" if v == 17 else
                                    "[odoo-agent pick] Odoo 20.0: backend form of sale.order #5, action sale.action_quotations\n") and all(x in short.splitlines() for x in ids + ["button: sale.action_view_invoice (action 312)"]), short
            assert not any(ln.startswith("menu: ") for ln in short.splitlines()) if v == 17 else True, short
            assert alt == "//field[@name='invoice_count']\n", alt          # Alt+click: the xpath only
            assert "\nkind: backend\n" in full and all(x in full.splitlines() for x in ids[1:]) and len(full) > len(short), full
        lines = {w: ctrl("form", 20, w, "{}")[0].splitlines() for w in ("cell", "partner_id_0", "sbv", "fi")}
        assert 'page: order_lines ("Order Lines")' in lines["cell"] and "group: sale_header" in lines["partner_id_0"], lines
        assert "statusbar: state = sale" in lines["sbv"] and "search item: filter my_quotation" in lines["fi"], lines
        # a group with no name: Alt+click gives its xpath Studio's way ([k] steps), the pick's group line goes by its
        # visible field, Ctrl+click never copies an xpath (the view's xml id instead)
        assert ctrl("po", 20, "pog1", "{altKey: true}")[0] == "/form/sheet/group[1]/group[1]\n"
        assert "group: //field[@name='partner_id']/.." in ctrl("po", 20, "pog1", "{}")[0].splitlines()
        # a pick names the dropdown it is in (its toggle's label: on 17 the icon inside carries it) and the search view;
        # the build line is "lens build:"
        g20 = ctrl("real20", 20, "gear", "{}")[0].splitlines()
        assert 'dropdown: "Actions" in o_cp_action_menus' in g20 and "search view: sale.view_sales_order_filter (id 55)" in g20, g20
        assert g20[-2].startswith("lens build: ") and not any(ln.startswith("picker:") for ln in g20), g20
        g17 = ctrl("list", 17, "gear17", "{}")[0].splitlines()
        assert 'dropdown: "Actions" in o_cp_action_menus' in g17, g17
        assert "\nlens build: " in ctrl("real20", 20, "gear", "{shiftKey: true}")[0]
        acts = run("['http://x/web#action=400&model=sale.order', 'http://x/odoo/action-12/5', 'http://x/odoo/sales/5',"
                   " 'http://x/odoo/sale.order/5', 'http://x/web#action=sale.action_x'].map((u) => window.__oaPicker.actUrl(u))")
        assert acts == ["400", "12", "sales", "", "sale.action_x"], acts
        # the record in the URL: 17 hash, 18+ /odoo paths (the model only when the path names one)
        urls = run("['http://x/web#id=5&cids=1&model=sale.order&view_type=form', 'http://x/odoo/sales/5', 'http://x/odoo/sale.order/5',"
                   " 'http://x/odoo/action-12/5/action-30/7', 'http://x/odoo/sales'].map((u) => window.__oaPicker.recUrl(u))")
        assert urls == [{"model": "sale.order", "id": "5"}, {"model": "", "id": "5"}, {"model": "sale.order", "id": "5"},
                        {"model": "", "id": "7"}, None], urls
        tab.evaluate(f"document.body.className = {body_cls!r}")
        every = run("Array.from(document.querySelectorAll('body *')).flatMap((e) => window.__oaPicker.pack(e).xpaths)")
        assert not any(re.search(r"text\(\)|contains\(|@string|Home|Contact|nav-link|form-control|'nav'", x) for x in every), every
        # `ui pick <selector | text>`: the engine's own expression (ui_engine.cmd_pick) on this page gives the full pack
        import ast  # noqa: E402
        import json  # noqa: E402
        from odoo_agent import cmd_ui  # noqa: E402
        eng_src = open(os.path.join(os.path.dirname(cmd_ui.__file__), "ui_engine.py")).read()
        tree = ast.parse(eng_src)
        ns = {"json": json, "FIND": next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                                         and getattr(n.targets[0], "id", "") == "FIND")}
        exec(compile(ast.Module([next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "cmd_pick")], []),
                     "ui_engine.py", "exec"), ns)
        eng = type("E", (), {"js": lambda self, expr: tab.evaluate(expr)})()
        for target in ("#box", "Contact us", "hi"):
            pack = ns["cmd_pick"](eng, target, cmd_picker.source())["pack"]
            assert pack.startswith("[odoo-agent pick] ") and "\nhtml: " in pack, (target, pack[:200])
        assert "//div[@id='box']" in ns["cmd_pick"](eng, "hi", cmd_picker.source())["pack"]       # the innermost element with the text
        assert "nav-link" in ns["cmd_pick"](eng, "Contact us", cmd_picker.source())["pack"]
        assert tab.evaluate("!!window.__oaPicker") is False                               # the picker stopped
        try:
            ns["cmd_pick"](eng, "no such words here", cmd_picker.source())
            raise AssertionError("a missing element must say so")
        except ValueError as e:
            assert "nothing visible on this screen matches" in str(e), e
        # a plain HTML page (no Odoo, no o_ markers, a static prototype from file://): said to be no Odoo page
        plain = run("(() => { document.body.className = ''; document.querySelectorAll('[class]').forEach((e) => "
                    "e.className = String(e.className).replace(/(^|\\s)o_\\S*/g, ' ')); "
                    "return window.__oaPicker.text(document.getElementById('box'), 'short'); })()").splitlines()
        assert plain[0].startswith("[odoo-agent pick] not an Odoo page") and "odoo_pick has no Odoo source" in plain[-1], plain
    finally:
        os.killpg(chrome.pid, signal.SIGTERM)
        chrome.wait(timeout=15)
        shutil.rmtree(tmp, ignore_errors=True)

# On a REAL Odoo screen (opt-in: LENS_REAL=~/.cache/odoo-agent/ui/<db>@own.json, the state file of an engine started
# with `odoo-agent ui start --db <db> --own`, sale installed; the test's own HOME is a fake one, hence the full path):
# the lens is injected into the engine's page and real MouseEvents are dispatched on real elements, Ctrl+click checked
# against the technical names those elements carry (17 to 20, Community or Enterprise). Every change is rolled back
if os.environ.get("LENS_REAL"):
    import json  # noqa: E402
    from odoo_agent import cmd_ui  # noqa: E402
    st = json.load(open(os.environ["LENS_REAL"]))

    def ev(js):
        r = cmd_ui.send(st, "eval", {"js": js}, 180)
        assert r.get("ok"), r
        return r.get("value")
    ev("window.__lensSrc = " + json.dumps(body) + "; true")
    go = "(async () => { const s = odoo.__WOWL_DEBUG__.root.env.services; %s; await new Promise((r) => setTimeout(r, 3000)); return location.href; })()"
    lens = ("(async () => { const el = [...document.querySelectorAll(%s)].find((e) => e.getClientRects().length); if (!el) return 'NO ELEMENT';"
            " let t = null; navigator.clipboard.writeText = (x) => { t = x; return Promise.resolve(); }; if (window.__oaPicker) window.__oaPicker.stop();"
            " (0, eval)(window.__lensSrc); const o = {bubbles: true, cancelable: true, view: window, ctrlKey: true}, href = location.href;"
            " for (const k of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) el.dispatchEvent(new MouseEvent(k, o));"
            " for (let i = 0; i < 100 && t === null; i++) await new Promise((r) => setTimeout(r, 30));"
            " if (window.__oaPicker) window.__oaPicker.stop(); return location.href === href ? t : 'NAVIGATED ' + t; })()")
    want = [
        # an app first (the navbar shows sections only then; 17's admin may have no Sales menu: another app's)
        (r"const A = s.menu.getApps(); await s.menu.selectMenu(A.find((a) => /^sale\./.test(a.xmlid)) || A.find((a) => !/discuss|^base\./.test(a.xmlid)));"
         " await new Promise((r) => setTimeout(r, 2000)); await s.action.doAction('sale.action_quotations_with_onboarding')", [
            (".o_searchview_input", r"^\w+\.\w*(search|filter)\w*$"), (".o_list_renderer thead th[data-name=partner_id]", "^partner_id$"),
            (".o_menu_sections [data-menu-xmlid]", r"^\w+\.\w+$"), (".o_main_navbar .o_menu_brand, .o_menu_toggle .o_menu_brand", r"^\w+\.\w+$")]),
        ("await s.action.doAction('sale.action_quotations_with_onboarding', {viewType: 'form'})", [
            (".o_form_sheet", r"^sale\.\w*form\w*$"), (".o-mail-Chatter-sendMessage", r"^Chatter\.sendMessage$"),
            (".o-mail-Chatter-logNote", r"^Chatter\.logNote$"), (".o_notebook_headers .nav-link", "^order_lines$")]),
    ]
    if ev("!!odoo.__WOWL_DEBUG__.root.env.services.menu.getApps().find((a) => /^purchase\\./.test(a.xmlid))"):
        # purchase's header groups have no name (Ctrl+click: the form view's xml id); a group's title is drawn as a
        # separator: it gives the group
        want.append(("await s.action.doAction('purchase.purchase_rfq', {viewType: 'form'}); await new Promise((r) => setTimeout(r, 1500));"
                     " document.querySelector('.o_notebook_headers .nav-link[name=purchase_delivery_invoice]').click()", [
            (".o_form_sheet > .o_group > .o_inner_group, .o_form_sheet > .o_inner_group", r"^purchase\.\w*form\w*$"),
            *([(".tab-pane.active .o_horizontal_separator", "^purchase_info$")] if ev("+odoo.info.server_version_info[0]") >= 18 else [])]))
    bad = []
    for nav, checks in want:
        ev(go % nav)
        for sel, pat in checks:
            got = ev(lens % json.dumps(sel))
            if not re.search(pat, str(got)):
                bad.append((sel, pat, got))
    assert not bad, "\n".join(map(str, bad))
    print("ok: real screens of", st["db"])
print("ok")
