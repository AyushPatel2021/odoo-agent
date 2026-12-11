"""The `ui` engine. It runs INSIDE `odoo-bin shell` (fed on stdin by cmd_ui), so it only uses what an Odoo dev machine
has: Odoo's own HttpCase and ChromeBrowser (odoo/tests/common.py) and the standard library.

One test case holds one browser for the whole session: every command (open, click, fill, shot, ...) runs in the test
transaction, so whatever it changes is rolled back when the engine stops. Commands come as one JSON line on a unix
socket, the answer is one JSON line. The engine stops by itself after `idle` seconds without a command.

Attached mode ($OA_UI_CONF has "attach": {"url"}): the user's own server is already running on the database, so the
engine starts no server and no test transaction. Chrome goes to the user's server, logged in with a session the
engine writes into the session store both processes share. What a command does there is real.

Config: the JSON in $OA_UI_CONF: {sock, ready, idle, login, shots, portal_setup, attach}.
"""
import base64
import contextlib
import json
import os
import re
import socket
import time
import traceback
import unittest

import odoo
from odoo.service import server
from odoo.tests import common

# no mail leaves a run: try and screens run on the user's own database (with its real mail server). Odoo itself skips
# sending only inside tests (current_test), and 17 to 20 do it in different places: smtplib is the one layer they share
import smtplib as _smtplib


class _NoSmtp:
    def __init__(self, *a, **k):
        pass

    def __getattr__(self, name):
        return lambda *a, **k: (250, b"ok")

    def has_extn(self, *a):
        return False

    def send_message(self, *a, **k):
        return {}

    def sendmail(self, *a, **k):
        return {}


_smtplib.SMTP = _smtplib.SMTP_SSL = _NoSmtp

CONF = json.loads(os.environ["OA_UI_CONF"])
MAJOR = int(re.match(r"(?:saas~)?(\d+)", str(odoo.release.version_info[0])).group(1))
ATTACH = CONF.get("attach")
# the web app object moved in 20 (odoo/http/router.py); 17 to 19 have it on odoo.http
ROOT = getattr(odoo.http, "root", None) or __import__("odoo.http.router", fromlist=["root"]).root
HTTP = None
if not ATTACH:
    odoo.tools.config["test_enable"] = True
    HTTP = server.ThreadedServer(ROOT)
    HTTP.http_spawn()
    server.server = HTTP                  # HttpCase.http_port() reads the running server from here (18, 19)
    for _ in range(100):                  # the socket opens in a thread; 20 has no httpd attribute (port from config)
        if MAJOR >= 20 or getattr(HTTP, "httpd", None):
            break
        time.sleep(0.05)

# what the page itself records: requests in flight, RPC errors, JS errors, the time of the last DOM change
INJECT = r"""
(() => {
  if (window.__oa) return;
  const oa = window.__oa = {pending: 0, rpc: [], js: [], last: Date.now(), emptied: new Set()};
  const LONG = /\/websocket|\/longpolling|\/bus\/|presence|\/web\/webclient\/version_info/;
  const rpcError = (url, text) => { try { const j = JSON.parse(text); if (j && j.error) oa.rpc.push(
      'RPC error: ' + ((j.error.data && j.error.data.message) || j.error.message) + ' (' + url.slice(0, 80) + ')'); } catch (e) {} };
  // a JSON call answered with an HTML page (a login page, a 404 page served with 200): the view then renders nothing
  const asJson = (url, init) => /json|call_kw|dataset|\/api\//.test(url) || /json/i.test(JSON.stringify((init && init.headers) || {}));
  const of = window.fetch;
  window.fetch = function (input, init) {
    const url = String((input && input.url) || input), long = LONG.test(url);
    if (!long) oa.pending++;
    return of.apply(this, arguments).then((r) => {
      if (!long) oa.pending--;
      if (r.status >= 400) oa.rpc.push('HTTP ' + r.status + ': ' + url.slice(0, 120));
      else if (asJson(url, init) && /html/.test(r.headers.get('content-type') || ''))
        oa.rpc.push('a JSON call answered with HTML: ' + url.slice(0, 120));
      else if (/json|call_kw|dataset/.test(url)) r.clone().text().then((t) => rpcError(url, t)).catch(() => {});
      return r;
    }, (e) => { if (!long) oa.pending--; oa.rpc.push('request failed: ' + url.slice(0, 120)); throw e; });
  };
  const open = XMLHttpRequest.prototype.open, send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (m, url) { this.__oaUrl = String(url); return open.apply(this, arguments); };
  XMLHttpRequest.prototype.send = function () {
    const url = this.__oaUrl || '', long = LONG.test(url);
    if (!long) { oa.pending++; this.addEventListener('loadend', () => {
      oa.pending--;
      if (this.status >= 400) oa.rpc.push('HTTP ' + this.status + ': ' + url.slice(0, 120));
      else if (asJson(url) && /html/.test(this.getResponseHeader('content-type') || ''))
        oa.rpc.push('a JSON call answered with HTML: ' + url.slice(0, 120));
      else if (typeof this.responseText === 'string') rpcError(url, this.responseText);
    }); }
    return send.apply(this, arguments);
  };
  // the first stack frame with the message: "at renderX (app.js:12:5)" says where a click-rendered view broke
  const frame = (err) => { const m = String((err && err.stack) || '').match(/\n\s*(at .*)/); return m ? ' ' + m[1] : ''; };
  addEventListener('error', (e) => oa.js.push(String(e.message || e.error) + frame(e.error)));
  addEventListener('unhandledrejection', (e) => oa.js.push('promise: ' + String(e.reason && (e.reason.message || e.reason)) + frame(e.reason)));
  // an element a script emptied (innerHTML = '' and then a throw): the view a click should draw stays blank
  const watch = () => new MutationObserver((recs) => { oa.last = Date.now();
      for (const r of recs) {
        if (r.removedNodes.length && r.target.nodeType === 1 && !r.target.childElementCount) oa.emptied.add(r.target);
        // elements the page drew: a mode switch (Edit) empties one part by design (a t-if) and draws another
        for (const n of r.addedNodes) if (n.nodeType === 1) oa.added = (oa.added || 0) + 1;
      } })
    .observe(document, {subtree: true, childList: true, attributes: true, characterData: true});
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', watch); else watch();
})();
"""

# the outermost visible clickable elements of the current action (a dashboard's cards)
CARDS_ELEMS = r"""(() => { const root = document.querySelector('.o_action_manager') || document.body;
  const all = [...root.querySelectorAll('[role=button], button, a, .card, [class*="card"], [class*="tile"]')].filter(e =>
    e.offsetParent !== null && !e.closest('.o_control_panel, .o_main_navbar, .dropdown-menu, .o_cp_switch_buttons') &&
    // a toggle group (7 / 30 / 90 days) switches the view it is on: no card
    !e.closest('.btn-group, [role=group], [role=tablist], [role=radiogroup]') &&
    (e.getAttribute('role') === 'button' || getComputedStyle(e).cursor === 'pointer'));
  return all.filter(e => !all.some(o => o !== e && o.contains(e))); })()"""
# those that show a number: {i, label, n, count} (count: a whole number, not money or a percentage)
CARDS = r"""(() => { const els = """ + CARDS_ELEMS + r""";
  return els.map((e, i) => { const t = (e.innerText || '').replace(/\s+/g, ' ').trim();
    const m = t.match(/(^|\s)(\d[\d,.  ]*)(?=\s|$)/); if (!m || t.length > 80) return null;
    const n = m[2].replace(/[,.  ]/g, ''); const money = /[$€£₹%]|\d[.,]\d{1,2}(\s|$)/.test(t);
    return {i, label: t.slice(0, 60), n, count: !money}; }).filter(Boolean); })()"""
# how many records the view that opened holds: the pager total, grouped counts, or the rows / cards shown
LISTED = r"""(() => { const v = document.querySelector('.o_action_manager .o_list_view, .o_action_manager .o_kanban_view, .o_action_manager .o_form_view');
  if (!v) return {view: null};
  const view = v.classList.contains('o_form_view') ? 'form' : v.classList.contains('o_list_view') ? 'list' : 'kanban';
  if (view === 'form') return {view, n: 1};
  if (v.closest('.o_view_sample_data') || v.classList.contains('o_view_sample_data') || v.querySelector('.o_view_sample_data') || document.querySelector('.o_action_manager .o_view_nocontent'))
    return {view, n: 0};                                  // an empty list shows sample records: none are real
  const groups = [...v.querySelectorAll('.o_group_header .o_group_name, .o_kanban_group .o_column_title')];
  if (groups.length) { let n = 0; for (const g of groups) { const m = (g.innerText || '').match(/\((\d+)\)\s*$/); if (m) n += +m[1]; } return {view, n}; }
  // the totals of the list's footer (sum="..."): a card showing a SUM, not a record count, matches one of them
  const sums = [...v.querySelectorAll('tfoot td, .o_list_footer td')].map(t => (t.innerText || '').replace(/[^\d]/g, '')).filter(Boolean);
  const pager = document.querySelector('.o_pager_limit');
  if (pager && (pager.innerText || '').trim()) return {view, sums, n: +(pager.innerText.replace(/\D/g, ''))};
  return {view, sums, n: v.querySelectorAll('.o_data_row, .o_kanban_record:not(.o_kanban_ghost)').length}; })()"""
COLD_WAIT = 150                                   # seconds a cold server may take to build its bundles
STATE = r"""JSON.stringify((() => {
  const oa = window.__oa || {pending: 0, last: 0};
  const vis = (s) => [...document.querySelectorAll(s)].filter((e) => e.offsetParent !== null).length;
  return {ready: document.readyState, pending: oa.pending, quiet: Date.now() - oa.last,
          spin: vis('.o_loading_indicator, .o_blockUI, .fa-spin'),
          backend: !!document.querySelector('.o_web_client'),
          view: !!document.querySelector('.o_action_manager > *, .o_home_menu, .o_error_dialog'),
          // an asset bundle arrived in the last second: the server is still building / sending them (a cold start)
          assets: performance.getEntriesByType('resource').some((e) => e.name.includes('/web/assets/')
            && performance.now() - e.responseEnd < 1000)};
})())"""

LINT = r"""JSON.stringify((() => {
  const issues = [], notes = [];
  const visible = (e) => e.offsetParent !== null && e.getClientRects().length;
  const text = document.body ? document.body.innerText : '';
  for (const bad of ['undefined', 'NaN', '[object Object]', 'Invalid Date', '%s']) {
    const re = new RegExp('(^|[^\\w])' + bad.replace(/[[\]%]/g, '\\$&') + '([^\\w]|$)');
    if (re.test(text)) issues.push('text shows "' + bad + '"');
  }
  if (document.documentElement.scrollWidth > window.innerWidth + 2)
    issues.push('page scrolls sideways (' + document.documentElement.scrollWidth + 'px > ' + window.innerWidth + 'px)');
  const clipped = [];
  for (const e of document.querySelectorAll('.o_content *, .o_form_view *, .o_list_view td, .o_kanban_record *')) {
    if (!visible(e) || !e.childNodes.length || e.children.length) continue;
    const cs = getComputedStyle(e);
    if (cs.overflow === 'hidden' && cs.textOverflow !== 'ellipsis' && e.scrollWidth > e.clientWidth + 2 && e.textContent.trim())
      clipped.push('"' + e.textContent.trim().slice(0, 40) + '"');
  }
  if (clipped.length) issues.push(clipped.length + ' text(s) cut off: ' + clipped.slice(0, 4).join(', '));
  for (const d of document.querySelectorAll('.o_error_dialog, .o_dialog_error, .modal .o_error_detail'))
    if (visible(d)) issues.push('ERROR DIALOG: ' + (d.innerText || '').trim().slice(0, 300));
  for (const n of document.querySelectorAll('.o_notification'))
    if (visible(n) && /danger|warning/.test(n.className)) issues.push('notification: ' + (n.innerText || '').trim().slice(0, 200));
  for (const f of document.querySelectorAll('.o_field_invalid'))
    if (visible(f)) issues.push('invalid field: ' + (f.getAttribute('name') || f.className).slice(0, 60));
  if (/^(404|403|500)\b|Not Found|Internal Server Error|Forbidden/i.test(document.title))
    issues.push('the page answered "' + document.title + '"');
  if (document.querySelector('.o_view_nocontent')) notes.push('the view is empty (its "no record" help is shown)');
  return {issues, notes, title: document.title, url: location.href};
})())"""

# find what to click: a CSS selector, or the visible element whose own text matches best
FIND = r"""((q) => {
  const visible = (e) => e && e.offsetParent !== null && e.getClientRects().length;
  // a CSS selector: .x #x [x] a>b a:b, or a tag with a class / id / attribute (input.o_searchview_input); one the
  // browser cannot parse ("Mr. Smith", "Ref: 12") is text after all
  if (/^[.#\[]|[>:=]|^[a-z][a-z0-9-]*[.#\[]/i.test(q)) {
    let all = null;
    try { all = document.querySelectorAll(q); } catch (err) { /* not a selector: its text below */ }
    if (all) { const e = [...all].find(visible); return e ? [e, q] : [null, null]; }
  }
  if (/^[a-z_][a-z0-9_]*$/.test(q)) {                 // a button's method or action name from the view: name="action_x"
    const sel = 'button[name="' + q + '"]', e = [...document.querySelectorAll(sel)].find(visible);
    if (e) return [e, sel];
  }
  const want = q.trim().toLowerCase();
  const pool = [...document.querySelectorAll('button, a, [role=menuitem], [role=tab], [role=button], .dropdown-item,'
    + ' .o_menu_item, .nav-link, .o_kanban_record, .o_data_row, .o_data_cell, label, .o_statusbar_status button,'
    + ' .o_stat_text, .o-autocomplete--dropdown-item, .o_menu_sections a, .o_app')].filter(visible);
  const txt = (e) => (e.innerText || e.textContent || '').trim().replace(/\s+/g, ' ').toLowerCase();
  const e = pool.find((x) => txt(x) === want) || pool.find((x) => txt(x).startsWith(want)) || pool.find((x) => txt(x).includes(want));
  if (!e) return [null, null];
  const tag = e.tagName.toLowerCase(), cls = [...e.classList].filter((c) => /^o_|^btn-/.test(c)).slice(0, 2).map((c) => '.' + c).join('');
  return [e, tag + cls + ':contains("' + (e.innerText || '').trim().split('\n')[0].slice(0, 60).replace(/"/g, '\\"') + '")'];
})"""


# the height the tallest inner scroll container hides (Odoo's .o_content), with the window's size
INNER_SCROLL = """(() => {
  let extra = 0;
  for (const e of document.querySelectorAll('*')) {
    if (e.clientHeight < 200 || e.scrollHeight <= e.clientHeight + 1) continue;
    // the page's scroller reaches the window's bottom; a <pre> in an error dialog's details does not
    const r = e.getBoundingClientRect();
    if (r.bottom < window.innerHeight - 2 || (e.checkVisibility && !e.checkVisibility({visibilityProperty: true}))) continue;
    if (/(auto|scroll)/.test(getComputedStyle(e).overflowY)) extra = Math.max(extra, e.scrollHeight - e.clientHeight);
  }
  return {extra, w: window.innerWidth, h: window.innerHeight};
})()"""


# what the backend shows now: the current action's model and record, its domain, the session's companies
WHERE = """(() => { try {
  const env = odoo.__WOWL_DEBUG__.root.env, c = env.services.action.currentController;
  const comp = env.services.company;
  return {model: c && c.props.resModel || null, id: c && c.props.resId || null,
          title: c && c.displayName || document.title, domain: c && c.action && c.action.domain || null,
          companies: (comp && comp.activeCompanyIds) || ((document.cookie.match(/(?:^|; )cids=([^;]+)/) || [])[1]
                     || '').split(/[-,]/).filter(Boolean).map(Number)};
} catch (e) { return null; } })()"""


class Engine(common.HttpCase):
    test_tags = {"standard", "post_install"}
    test_module = "odoo_agent_ui"

    def test_engine(self):
        b = self.open_browser()
        allow = self.allow_requests(browser=b) if hasattr(self, "allow_requests") else contextlib.nullcontext()
        try:
            with allow:
                self.as_user(CONF.get("login") or "admin")
                self.serve()
        finally:
            b.stop()

    def open_browser(self):
        self.console, self.errors, self.steps, self.login = [], [], [], None
        self.size = (1440, 900)
        engine = self
        console = common.ChromeBrowser._handle_console

        # ChromeBrowser binds its event handlers when it is created: they are wrapped on the class, before
        def handle_console(self_b, type, args=None, stackTrace=None, **kw):  # noqa: A002 (ChromeBrowser's own signature)
            try:
                engine.console.append((type, " ".join(str(self_b._from_remoteobject(a)) for a in (args or []))[:2000]))
            except Exception:  # noqa: BLE001
                pass
            return console(self_b, type, args, stackTrace, **kw)

        def handle_exception(self_b, exceptionDetails, timestamp):
            engine.errors.append((exceptionDetails.get("text", "") + " " + str(self_b._from_remoteobject(
                exceptionDetails.get("exception", {})))).strip()[:2000])   # collected, never a test failure
        common.ChromeBrowser._handle_console, common.ChromeBrowser._handle_exception = handle_console, handle_exception
        for attempt in (1, 2):                      # a busy machine: Chrome misses its first connection (SkipTest)
            try:
                b = self.b = common.ChromeBrowser(type(self) if MAJOR < 18 else self)   # 17 takes the test class
                break
            except unittest.SkipTest:
                if attempt == 2:
                    raise
        # its profile folder, for `ui stop`: when Chrome is gone first, no process names it any more and the folder
        # stayed in /tmp after a stop that said nothing was left
        prof = getattr(b, "user_data_dir", None) or getattr(self, "user_data_dir", None)
        if prof and CONF.get("ready"):
            with open(CONF["ready"] + ".profile", "a") as f:
                f.write(prof + "\n")
        b.error_checker = lambda message: self.errors.append(message[:2000]) and False
        b._websocket_request("Page.addScriptToEvaluateOnNewDocument", params={"source": INJECT})
        return b

    def before_command(self):
        pass

    def after_command(self):
        pass

    # ── helpers ─────────────────────────────────────────────────────────────
    def js(self, expression, timeout=20):
        r = self.b._websocket_request("Runtime.evaluate", params={"expression": expression, "returnByValue": True,
                                                                  "awaitPromise": True}, timeout=timeout)
        if r.get("exceptionDetails"):
            raise RuntimeError("JS: " + str(r["exceptionDetails"].get("exception", {}).get("description")
                                            or r["exceptionDetails"].get("text"))[:500])
        return r.get("result", {}).get("value")

    def portal_user(self):
        """A portal customer who owns records of the module (the setup `try` uses), in this transaction."""
        if not getattr(self, "_portal_done", False):
            out = {}
            exec(CONF["portal_setup"], {"env": self.env, "json": json,                     # noqa: S102
                                         "print": lambda line: out.setdefault("line", line)})
            self._portal_done = True
            self._owned = json.loads(out["line"].split(" ", 1)[1]).get("owned", {}) if out.get("line") else {}
        return "try_customer"

    def as_user(self, login):
        """Log the browser in as this user. No real password is needed (18+: the test login does not check it; 17: it
        is set to the login inside the test transaction, rolled back), and none is changed."""
        if login.startswith("user:"):               # a real user whose login is a keyword (--as user:portal)
            login = login[5:]
        elif login == "portal":
            if not CONF.get("portal_setup"):
                raise ValueError("--as portal needs the module: run ui from inside the module folder")
            login = self.portal_user()
        if login == self.login:
            return
        user = self.env["res.users"].with_context(active_test=False).search([("login", "=", login)], limit=1)
        if not user:
            raise ValueError(f"no user with login {login!r}")
        # 18+ tests accept any password (HttpCase.authenticate patches _check_credentials): writing it locked the
        # user's res_users row for the engine's whole life, and the user's own login on that database hung until
        # `ui stop`. 17 still checks it
        if MAJOR < 18:
            user.password = login
        if "browser" in self.authenticate.__code__.co_varnames:
            self.authenticate(login, login, browser=self.b)
        else:
            self.b.set_cookie("session_id", self.authenticate(login, login).sid, "/", common.HOST)
        self.login = login

    def by_xmlid(self, target):
        """module.name, or a bare name that is unique in the database -> the record, else None."""
        if "." in target:
            return self.env.ref(target, raise_if_not_found=False)
        rows = self.env["ir.model.data"].search([("name", "=", target)], limit=5)
        if len(rows) > 1:
            raise ValueError(f"{target!r} is an xml id in {len(rows)} modules: " + ", ".join(f"{r.module}.{r.name}" for r in rows))
        return self.env[rows.model].browse(rows.res_id).exists() if rows else None

    def explain_missing(self, target):
        """Why an xml id-looking target is not in this database: the engine's database, the module's state."""
        mod = target.split(".")[0] if "." in target else None
        state = self.env["ir.module.module"].search([("name", "=", mod)]).state if mod else None
        if state == "installed":
            # a guessed xml id of an installed module was answered "run it from the project folder, or pass --db" (the
            # database was right): name the module's real screens instead
            import difflib
            names = self.env["ir.model.data"].search([("module", "=", mod), ("model", "=like", "ir.actions.%")]).mapped("name")
            near = difflib.get_close_matches(target.split(".", 1)[1], names, 8, 0) if names else []
            return (f"{target!r}: no such xml id in module {mod} (installed in {self.env.cr.dbname}). Its screens: "
                    + (", ".join(f"{mod}.{n}" for n in near) or "none (no window actions)"))
        return missing_text(target, self.env.cr.dbname, state, odoo.tools.config["addons_path"])

    def url_of(self, target, record=None):
        """menu / action / view xml id (module.name or a unique bare name), 'model,id', a model, a menu path, a
        /path, or a full URL / file -> the URL to open."""
        target = (target or "").strip()
        if re.match(r"^(https?|file)://", target):
            return target
        if os.path.isfile(target):
            return "file://" + os.path.abspath(target)
        if target.startswith("/"):
            return self.base_url() + target
        act = lambda a: self.base_url() + (f"/odoo/action-{self.xmlid(a)}" if MAJOR >= 18 else f"/web#action={self.xmlid(a)}")  # noqa: E731
        if "," in target:
            model, rid = target.split(",", 1)
            self.to_company(model.strip(), rid.strip())
            action = self.action_for(model.strip())
            if MAJOR >= 18:
                return self.base_url() + (f"/odoo/action-{self.xmlid(action)}/{rid.strip()}" if action else f"/odoo/{model.strip()}/{rid.strip()}")
            return self.base_url() + f"/web#model={model.strip()}&id={rid.strip()}&view_type=form"
        rec = self.by_xmlid(target) if re.match(r"^[\w.]+$", target) and target not in self.env else None
        if rec is not None and rec._name == "ir.ui.menu":
            if not rec.action:
                raise ValueError(f"menu {target} has no action (a folder): open one of its sub-menus")
            return act(rec.action.id)
        if rec is not None and rec._name.startswith("ir.actions."):
            if record and rec._name == "ir.actions.act_window":
                return act(rec.id) + (f"/{record}" if MAJOR >= 18 else f"&id={record}&view_type=form")
            return act(rec.id)
        if rec is not None and rec._name == "ir.ui.view":
            # a view: its model's action, on that view type (a form: the record given, else the first one, else new)
            model = rec.model
            action = self.action_for(model)
            if not action:
                raise ValueError(f"view {target} is on {model}, which no window action opens")
            vtype = "list" if rec.type == "tree" else rec.type
            if vtype == "form":
                rid = record or (self.env[model].search([], limit=1).id or "new")
                return act(action) + (f"/{rid}" if MAJOR >= 18 else (f"&id={rid}&view_type=form" if rid != "new" else "&view_type=form"))
            return act(action) + (f"?view_type={vtype}" if MAJOR >= 18 else f"&view_type={vtype}")
        if rec is not None:
            raise ValueError(f"{target} is a {rec._name} record: open a menu, an action, a view, a model or a URL")
        if target in self.env:
            action = self.action_for(target)
            if action:
                return act(action)
            return self.base_url() + (f"/odoo/{target}" if MAJOR >= 18 else f"/web#model={target}&view_type=list")
        parts = [p.strip().lower() for p in re.split(r"[/>]", target) if p.strip()]
        # complete_name is not stored on every version: search the last name, check the whole path here
        menus = self.env["ir.ui.menu"].search([("name", "ilike", parts[-1])]) if parts else []
        menu = next((m for m in menus if m.action and all(p in m.complete_name.lower() for p in parts)), None)
        if menu:
            return act(menu.action.id)
        if re.match(r"^[\w.]+$", target):
            raise ValueError(self.explain_missing(target))
        raise ValueError(f"{target!r} is not a menu / action / view xml id, model, 'model,id', menu path or URL")

    def xmlid(self, action):
        """An action id as its xml id when it has one: a recorded URL then works on another database too."""
        if isinstance(action, str) and not action.isdigit():
            return action
        base = self.env["ir.actions.actions"].browse(int(action))
        rec = self.env[base.type].browse(base.id) if base.exists() and base.type in self.env else base
        return rec.get_external_id().get(rec.id) or rec.id

    def action_for(self, model):
        """The window action a menu opens for this model (its list), else any action on it."""
        acts = self.env["ir.actions.act_window"].search([("res_model", "=", model)])
        menus = self.env["ir.ui.menu"].search([("action", "in", [f"ir.actions.act_window,{a.id}" for a in acts])])
        linked = {int(m.action.id) for m in menus if m.action}
        best = sorted(acts, key=lambda a: (a.id not in linked, "form" in (a.view_mode or "")[:4], a.id))
        return best[0].id if best else None

    def nav(self, url):
        """navigate_to, patient with a server that is still starting: Page.navigate gives up after 20 s while a fresh
        engine's first request builds the asset bundles (a first `ui open` FAILed "Page.navigate", and a shot taken
        right after was blank). Navigate again until it answers, COLD_WAIT at most; the result notes the cold start."""
        t0 = time.time()
        while True:
            try:
                return self.b.navigate_to(url, wait_stop=True)
            except TimeoutError:
                if time.time() - t0 > COLD_WAIT:
                    raise
                self.cold = True

    def idle(self, backend, timeout=None):
        """Wait until nothing loads: no request in flight, no spinner, the DOM quiet for 250 ms (and, on a backend
        URL, a view or the home menu shown). -> (ms, why it is still busy or '')."""
        timeout = timeout or float(os.environ.get("ODOO_AGENT_UI_SETTLE") or 20)  # (a test sets it short)
        t0, why, s, said = time.time(), "", {}, False
        while time.time() - t0 < timeout or (time.time() - t0 < COLD_WAIT and (s.get("ready") not in (None, "complete")
                                                                             or s.get("assets"))):
            # the page itself still loading after the usual wait: a server just (re)started builds its asset bundles
            # first (a first ui open FAILed "never went idle in 20 s", and the next click on the half-loaded page too)
            if not said and time.time() - t0 >= timeout:
                said = True                           # said in the result (the engine's own output goes to its log)
                self.cold = True
            try:
                s = json.loads(self.js(STATE, timeout=5))
            except Exception as e:  # noqa: BLE001  (navigating: the context is gone for a moment)
                why = str(e)[:100]
                time.sleep(0.1)
                continue
            if s["ready"] == "complete" and s["pending"] <= 0 and not s["spin"] and s["quiet"] >= 250 and (
                    not backend or not s["backend"] or s["view"]):
                return int((time.time() - t0) * 1000), ""
            why = ", ".join(x for x in (f"{s['pending']} request(s)" if s["pending"] > 0 else "",
                                         "spinner" if s["spin"] else "", "DOM changing" if s["quiet"] < 250 else "",
                                         "no view yet" if backend and s["backend"] and not s["view"] else "") if x)
            time.sleep(0.08)
        return -1, why

    def report(self, ms=None, why="", extra=None):
        lint = json.loads(self.js(LINT))
        page = json.loads(self.js("JSON.stringify({rpc: (window.__oa||{}).rpc||[], js: (window.__oa||{}).js||[]})"))
        issues = list(dict.fromkeys(lint["issues"] + page["rpc"] + [f"JS error: {e[:300]}" for e in page["js"] + self.errors]))
        if ms == -1 and self.js("!!document.querySelector('.database_expiration_panel, .oe_instance_register')"):
            # Enterprise's subscription panel of an EXPIRED database blocks every screen: the database, not the module
            issues.append("this database's Enterprise subscription has expired: its panel blocks the screen, so no "
                          "screen goes idle. Not the module: use a database that is not expired (or a community one)")
        elif ms == -1:
            issues.append(f"never went idle in 20 s ({why})")
        issues, db_data = split_db_data(issues, self.orphan_models() if page["rpc"] else ())
        unloaded = self.unloaded_modules() if any("field is undefined" in i for i in issues) else []
        if unloaded:
            # installed in the database, missing from the engine's addons path: their views name fields the engine
            # never loaded ("product.product"."df_forecast_count" field is undefined, on a test with the wrong path)
            db_data.append(f"modules installed in {self.env.cr.dbname} but not on this engine's addons path: "
                           f"{', '.join(unloaded[:8])}: their views name fields the engine does not have ('field is "
                           "undefined'); run ui from the project folder, or pass --addons with their folder")
        notes = lint["notes"]
        if getattr(self, "cold", False):
            self.cold = False
            notes = [f"the server was building its assets (a cold start after a restart): waited for the page "
                     f"({ms} ms), not a problem of the page"] + list(notes)
        out = {"ok": not issues, "url": lint["url"], "title": lint["title"], "issues": issues, "notes": notes,
               "db": self.env.cr.dbname, "session": self.who()}
        if db_data:
            out["db_data"] = db_data
        if ms is not None:
            out["ms"] = ms
        out.update(extra or {})
        return out

    def unloaded_modules(self):
        self.env.cr.execute("SELECT name FROM ir_module_module WHERE state = 'installed'")
        loaded = getattr(self.env.registry, "_init_modules", set()) or set()
        return sorted(m for (m,) in self.env.cr.fetchall() if loaded and m not in loaded)

    def orphan_models(self):
        """Models the database still names (ir.model) that no loaded module defines: their leftover records (an
        activity, a follower) make /mail/store and other RPCs fail on every page, whatever module is under test."""
        self.env.cr.execute("SELECT model FROM ir_model")
        return {m for (m,) in self.env.cr.fetchall()} - set(self.env.registry.models)

    def reset_page_log(self):
        self.errors.clear()
        with contextlib.suppress(Exception):
            self.js("window.__oa && (window.__oa.rpc = [], window.__oa.js = [])")

    def set_size(self, size):
        if not size:
            return
        w, h = {"desktop": (1440, 900), "laptop": (1280, 800), "tablet": (820, 1180), "mobile": (390, 844)}.get(
            size, None) or tuple(int(x) for x in str(size).lower().split("x"))
        if (w, h) != self.size:
            self.b._websocket_request("Emulation.setDeviceMetricsOverride", params={
                "width": w, "height": h, "deviceScaleFactor": 1, "mobile": w < 600})
            self.size = (w, h)

    # ── commands ────────────────────────────────────────────────────────────
    def cmd_open(self, target, login=None, size=None, record=None, **_):
        if record and target in self.env:          # `ui open product.product 1599`: that record, in its own company
            target, record = f"{target},{record}", None
        self.as_user(login or CONF.get("login") or "admin")       # --as lasts one open; then the default user again
        self.set_size(size)
        url = self.url_of(target, record)
        self.reset_page_log()
        self.steps = [{"open": url.replace(self.base_url(), "")}]
        t0 = time.time()
        popup = self.popup_action(target) if MAJOR >= 17 and not record else None
        if popup:
            # a wizard (target new) has no page of its own: its URL showed an empty page titled "Odoo". Open the home
            # screen and run the action there, as a button does: the dialog opens over it
            self.nav(self.base_url() + ("/odoo" if MAJOR >= 18 else "/web"))
            self.idle(backend=True)
            self.js(f"odoo.__WOWL_DEBUG__.root.env.services.action.doAction({popup})")
            self.steps.append({"popup": popup})
        else:
            self.nav(url)
        ms, why = self.idle(backend=url.startswith(self.base_url()))
        res = self.report(int((time.time() - t0) * 1000) if ms >= 0 else -1, why)
        wrong = self.reached(self.expected(target, record)) if not popup else ""
        if wrong:
            res["ok"] = False
            res["issues"] = [wrong] + res["issues"]
        elif any(re.search(r"cannot be found|does not exist or has been deleted|Missing Record", i) for i in res["issues"]):
            res["issues"].append(self.who())
        return res

    def expected(self, target, record=None):
        """(model, record id) the target asks for, when it names one: 'model,id', an action with --record, or a
        /odoo/<model>/<id> URL; else None."""
        target = (target or "").strip()
        if "," in target and not target.startswith(("/", "http")):
            model, rid = (x.strip() for x in target.split(",", 1))
            return (model, int(rid)) if rid.isdigit() else None
        m = re.search(r"/odoo/(?:[\w.-]+/)*?([a-z_]+\.[\w.]+)/(\d+)(?:[/?#]|$)", target)
        if m:
            return m.group(1), int(m.group(2))
        if record and str(record).isdigit():
            rec = self.by_xmlid(target) if re.match(r"^[\w.]+$", target) and target not in self.env else None
            if rec is not None and rec._name == "ir.ui.menu":
                rec = rec.action
            if rec is not None and rec._name == "ir.actions.act_window":
                return rec.res_model, int(record)
        return None

    def reached(self, want):
        """An issue when the screen reached is not the record asked for (the open landed elsewhere: another session
        drove the same browser, a redirect, a record the action's domain or the companies hide), else ''."""
        got = self.js(WHERE) or {}
        if not want or not got:
            return ""
        model, rid = want
        if got.get("model") == model and (not rid or got.get("id") == rid):
            return ""
        shown = f"{got.get('model') or 'no record view'}" + (f" {got['id']}" if got.get("id") else "")
        return (f"asked for {model} {rid}, but the screen shows {shown} ({got.get('title') or '?'}): the screenshot is "
                "NOT that record. " + self.who(got))

    def who(self, got=None):
        """Who the session is: login, the companies it sees, the action's domain (a 'cannot be found' is one of them)."""
        got = got if got is not None else (self.js(WHERE) or {})
        return (f"Session: {self.login}, companies {got.get('companies') or '(the user default)'}"
                + (f", action domain {got['domain']}" if got.get("domain") not in (None, "", "[]", []) else ""))

    def to_company(self, model, rid):
        """Open a record in its own company: the session's companies otherwise hide it ('cannot be found')."""
        if model not in self.env or not rid.isdigit():
            return
        rec = self.env[model].sudo().with_context(active_test=False).browse(int(rid)).exists()
        if not rec:
            raise ValueError(f"{model} {rid} does not exist in database {self.env.cr.dbname}")
        company = rec.company_id[:1] if "company_id" in rec._fields else None
        if company:
            self.b.set_cookie("cids", str(company.id), "/", re.sub(r"^https?://|:\d+.*$", "", self.base_url()))

    def popup_action(self, target):
        """The id of the window action `target` names when it opens as a dialog (target new), else None."""
        rec = self.by_xmlid(target) if re.match(r"^[\w.]+$", target or "") and target not in self.env else None
        if rec is not None and rec._name == "ir.ui.menu":
            rec = rec.action
        if rec is not None and rec._name == "ir.actions.act_window" and rec.target == "new":
            return rec.id
        return None

    # the element to highlight: a CSS selector, else the innermost visible element whose text holds it
    BOX = r"""((q) => {
      const vis = (e) => e && e.offsetParent !== null && e.getClientRects().length;
      let e = null;
      if (/^[.#\[]|[>:=]/.test(q)) { try { e = [...document.querySelectorAll(q)].find(vis); } catch (err) {} }
      if (!e) { const want = q.trim().toLowerCase();
        const hits = [...document.querySelectorAll('body *')].filter((x) => vis(x)
          && (x.innerText || '').toLowerCase().includes(want));
        e = hits.find((x) => ![...x.children].some((c) => hits.includes(c))) || null; }
      if (!e) return null;
      e.scrollIntoView({block: 'center'});
      e.dataset.oaBox = '1';
      return e.tagName.toLowerCase() + (e.className && typeof e.className === 'string' ? '.' + e.className.trim().split(/\s+/)[0] : '');
    })"""
    # a red frame over the marked element, on <body> (an outline on the element was cut by its parent's overflow);
    # drawn again after a --full shot grows the window (the element moves)
    BOX_DRAW = r"""(() => { document.getElementById('oa-box')?.remove();
      const e = document.querySelector('[data-oa-box]'); if (!e) return false;
      const r = e.getBoundingClientRect(), d = document.createElement('div'); d.id = 'oa-box';
      Object.assign(d.style, {position: 'absolute', left: (r.left + scrollX - 5) + 'px', top: (r.top + scrollY - 5) + 'px',
        width: (r.width + 10) + 'px', height: (r.height + 10) + 'px', border: '3px solid #e00', borderRadius: '4px',
        zIndex: 2147483647, pointerEvents: 'none', boxSizing: 'border-box'});
      document.body.appendChild(d); return true; })()"""

    def cmd_shot(self, target=None, out=None, full=False, size=None, login=None, record=None, dark=False, box=None, **_):
        res = self.cmd_open(target, login=login, size=size, record=record) if target else {"ok": True}
        self.set_size(size)
        out = out or os.path.join(CONF["shots"], f"shot-{int(time.time() * 1000)}.png")
        boxed = self.js(f"{self.BOX}({json.dumps(box)})") if box else None
        if boxed:
            self.js(self.BOX_DRAW)
        if box and not boxed:
            res.setdefault("issues", []).append(f"--box {box!r}: nothing visible on this screen matches it (no box drawn)")
            res["ok"] = False
        res["screenshot"] = self.capture(out, full)
        if boxed:
            res["boxed"] = boxed
            self.js("document.getElementById('oa-box')?.remove(); document.querySelectorAll('[data-oa-box]')"
                    ".forEach((e) => delete e.dataset.oaBox)")
        if dark:
            res.update(self.dark_shot(out, full))
        return res

    def cmd_check(self, target, out=None, size=None, login=None, record=None, explore=False, **_):
        res = self.cmd_shot(target, out=out, size=size, login=login, record=record)
        if explore and not res.get("error"):
            res.update(self.explore())
            if any(" -> ERROR " in c for c in res["clicks"]):
                res["ok"] = False
                res.setdefault("issues", []).append(f"{sum(' -> ERROR ' in c for c in res['clicks'])} click(s) broke "
                                                    "the page (clicks below)")
        return res

    def cmd_cards(self, target, login=None, **_):
        """A dashboard's clickable cards that show a count: click each, read how many records the list it opens holds.
        A card that opens nothing, or a list whose count differs from the card, is an issue (the request: "every card
        opens a list filtered to exactly that card")."""
        res = self.cmd_open(target, login=login)
        cards = self.js(CARDS) or []
        out, issues = [], []
        for c in cards[:24]:
            self.cmd_open(target, login=login)
            before = self.js("location.href + '|' + document.title")
            clicked = self.js(f"(() => {{ const e = ({CARDS_ELEMS})[{c['i']}]; if (!e) return false; e.click(); return true; }})()")
            if not clicked:
                continue
            self.idle(backend=True)
            got = self.js(LISTED) or {}
            row = {"card": c["label"], "shown": c["n"], "listed": got.get("n"), "view": got.get("view")}
            out.append(row)
            moved = self.js("location.href + '|' + document.title") != before or got.get("view")
            if not moved:
                issues.append(f"card {c['label']!r} opens nothing")
            elif c["count"] and got.get("n") is not None and str(got["n"]) != str(c["n"]) \
                    and str(c["n"]) not in (got.get("sums") or []):
                shown = int(re.sub(r"\D", "", str(c["n"])) or 0)
                if got["n"] and shown >= 10 * int(got["n"]):
                    # ten times more than the records it opens: no count of that list, an aggregate (rows:sum, amounts)
                    res.setdefault("notes", []).append(
                        f"card {c['label']!r} shows {c['n']} and its list has {got['n']} record(s): an aggregate (a sum), "
                        "not a count of that list; if it should be a count, its filter differs")
                else:
                    issues.append(f"card {c['label']!r} shows {c['n']} but its list has {got['n']} record(s)")
        res.setdefault("issues", []).extend(issues)
        res["cards"] = out
        return res

    def cmd_errors(self, **_):
        return self.report()

    def cmd_click(self, target, **_):
        self.reset_page_log()
        found = self.js(f"(() => {{ const [e, sel] = {FIND}({json.dumps(target)}); if (!e) return null;"
                        " e.scrollIntoView({block: 'center'}); e.focus && e.focus();"
                        # what a real mouse sends, at the element's centre: editors that select on mousedown (a canvas
                        # item, a drag handle) react to the press, not to the click event alone
                        " const r = e.getBoundingClientRect(), o = {bubbles: true, cancelable: true, view: window, button: 0,"
                        " clientX: r.left + r.width / 2, clientY: r.top + r.height / 2};"
                        " for (const t of ['pointerdown', 'mousedown', 'pointerup', 'mouseup'])"
                        " e.dispatchEvent(t.startsWith('pointer') ? new PointerEvent(t, {...o, pointerType: 'mouse', isPrimary: true})"
                        " : new MouseEvent(t, o));"
                        " e.click(); return sel; })()")
        if not found:
            raise ValueError(f"nothing visible to click matches {target!r}. " + self.click_context(target))
        self.steps.append({"click": found})
        ms, why = self.idle(backend=True)
        return self.report(ms, why, {"clicked": found})

    def click_context(self, target):
        """Where the engine is and what it can click, and when the button is in the view but not shown, why
        ('nothing visible to click matches' gave no clue that the page was another one)."""
        got = self.js(WHERE) or {}
        seen = self.js("""(() => [...document.querySelectorAll('button, a.btn, .o_stat_info')]
            .filter(e => e.offsetParent !== null).map(e => (e.getAttribute('name') || e.innerText || '').trim().split('\\n')[0])
            .filter(t => t).slice(0, 25))()""") or []
        out = (f"The page: {self.js('location.pathname') or '?'} ({got.get('title') or self.js('document.title') or '?'}"
               + (f", {got['model']}" + (f" {got['id']}" if got.get("id") else "") if got.get("model") else "") + "). "
               + (f"Visible buttons: {', '.join(dict.fromkeys(seen))}." if seen else "No visible button."))
        name = (re.search(r"name=['\"]?([\w.]+)", target) or re.match(r"^\s*([a-z_][\w]*)\s*$", target) or [None, None])[1]
        if name and got.get("model") in self.env:
            with contextlib.suppress(Exception):
                arch = self.env[got["model"]].get_view(view_type="form")["arch"]
                m = re.search(rf"<button\b[^>]*\bname=\"{re.escape(name)}\"[^>]*>", arch)
                if m:
                    why = [f"{a}={v!r}" for a, v in re.findall(r"\b(invisible|groups|column_invisible)=\"([^\"]*)\"", m.group(0))]
                    out += (f" {name} IS in the {got['model']} form, but not shown here"
                            + (f": {', '.join(why)}" if why else " (a parent block hides it, or the user lacks its groups)"))
                elif "<form" in arch:
                    out += f" The {got['model']} form has no button {name}."
        return out + " " + self.who(got)

    def cmd_fill(self, field, value, **_):
        self.reset_page_log()
        kind = self.js(r"""(async (name, value) => {
          const box = [...document.querySelectorAll('.o_field_widget[name="' + name + '"]')].find((e) => e.offsetParent !== null);
          if (!box) return 'missing';
          const sel = box.querySelector('select');
          if (sel) { sel.value = [...sel.options].find((o) => o.text.trim() === value || o.value === value)?.value ?? value;
                     sel.dispatchEvent(new Event('change', {bubbles: true})); return 'select'; }
          const cb = box.querySelector('input[type=checkbox]');
          if (cb) { const want = /^(1|true|yes|on)$/i.test(value); if (cb.checked !== want) cb.click(); return 'checkbox'; }
          // a SelectMenu (widget="selection" on a many2one, 17+): open it and pick the item; typing into its search
          // input only filtered the list, and the field stayed empty while fill said it was filled
          // a record picker (many2one, a Reference field, a widget built on Many2One such as the mail preview's
          // resource_ref): type, then pick the first match; no match is a FAIL (it typed and said PASS)
          const ac = box.querySelector('.o-autocomplete input, .o-autocomplete--input');
          if (ac) {
            ac.focus();
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(ac, value);
            ac.dispatchEvent(new InputEvent('input', {bubbles: true}));
            for (let i = 0; i < 40; i++) {
              const item = [...document.querySelectorAll('.o-autocomplete--dropdown-item, .ui-menu-item')].find((e) =>
                e.offsetParent !== null && !e.closest('.o_m2o_dropdown_option, .o_m2o_no_result, .o_m2o_start_typing')
                && !e.querySelector('.o_loading') && (e.innerText || '').trim());
              if (item) { (item.querySelector('a') || item).click(); return 'many2one'; }
              await new Promise((r) => setTimeout(r, 100));
            }
            return 'many2one: no suggestion for that text';
          }
          const menu = box.querySelector('.o_select_menu');
          if (menu) {
            const tog = menu.querySelector('.o_select_menu_toggler') || menu;
            tog.click();
            const want = value.trim().toLowerCase();
            for (let i = 0; i < 40; i++) {
              const items = [...document.querySelectorAll('.o_select_menu_menu [data-choice-index], .o_select_menu_item')]
                .filter((e) => e.offsetParent !== null);
              const txt = (e) => (e.innerText || '').trim().toLowerCase();
              const item = items.find((e) => txt(e) === want) || items.find((e) => txt(e).startsWith(want))
                || items.find((e) => txt(e).includes(want));
              if (item) { item.click(); return 'selectmenu'; }
              await new Promise((r) => setTimeout(r, 100));
            }
            return 'many2one: no choice of the list reads ' + JSON.stringify(value);
          }
          const inp = box.querySelector('input, textarea, [contenteditable=true]');
          if (!inp) return 'not editable';
          inp.focus();
          if (inp.isContentEditable) { inp.innerText = value; inp.dispatchEvent(new InputEvent('input', {bubbles: true})); }
          else { const proto = inp.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                 Object.getOwnPropertyDescriptor(proto, 'value').set.call(inp, value);
                 inp.dispatchEvent(new InputEvent('input', {bubbles: true})); }
          if (/\bo_field_many2one\b|\bo_field_many2many_tags\b/.test(box.className)) {
            for (let i = 0; i < 40; i++) {
              const item = [...document.querySelectorAll('.o-autocomplete--dropdown-item, .ui-menu-item')].find((e) => e.offsetParent !== null);
              if (item) { (item.querySelector('a') || item).click(); return 'many2one'; }
              await new Promise((r) => setTimeout(r, 100));
            }
            return 'many2one: no suggestion for that text';
          }
          inp.dispatchEvent(new Event('change', {bubbles: true}));
          inp.blur();
          return 'text';
        })""" + f"({json.dumps(field)}, {json.dumps(str(value))})")
        if kind in ("missing", "not editable") or kind.startswith("many2one:"):
            raise ValueError(f"field {field!r}: {kind} on this screen")
        self.steps.append({"fill": field, "value": str(value), "kind": kind})
        ms, why = self.idle(backend=True)
        return self.report(ms, why, {"filled": field, "kind": kind})

    # ── type: real key strokes into the focused element. `fill` sets a known field's value; a custom widget's own input
    # (a search bar in a list, an editable cell) never got the text, and Enter / Tab were never pressed, so the two
    # graded UI misses (the value is not saved, Enter opens the record) were never tested ──
    KEYS = {"Enter": 13, "Tab": 9, "Escape": 27, "Backspace": 8, "ArrowDown": 40, "ArrowUp": 38}

    def cmd_type(self, text, keys="", **_):
        self.reset_page_log()
        focus = self.js("(() => { const e = document.activeElement; if (!e || e === document.body) return null;"
                        " return e.tagName.toLowerCase() + (e.name ? `[name=${e.name}]` : '') + (e.className ? '.' +"
                        " String(e.className).trim().split(/\\s+/).slice(0, 2).join('.') : ''); })()")
        if not focus:
            raise ValueError("nothing has the focus: click the input first (ui click <css>), then ui type")
        bad = [k for k in keys.split(",") if k and k not in self.KEYS]
        if bad:
            raise ValueError(f"unknown key {bad[0]!r}: one of {', '.join(self.KEYS)}")
        if text:
            self.b._websocket_request("Input.insertText", params={"text": text})
        for k in [k for k in keys.split(",") if k]:
            for kind in ("keyDown", "keyUp"):
                self.b._websocket_request("Input.dispatchKeyEvent", params={
                    "type": kind, "key": k, "code": k, "windowsVirtualKeyCode": self.KEYS[k],
                    **({"text": "\r"} if k == "Enter" and kind == "keyDown" else {})})
        self.steps.append({"type": text, "keys": keys, "into": focus})
        ms, why = self.idle(backend=True)
        now = self.js("(() => { const e = document.activeElement; if (!e || e === document.body) return null;"
                      " return 'value' in e ? e.value : (e.innerText || '').slice(0, 200); })()")
        return self.report(ms, why, {"typed": f"{text!r} into {focus}" + (f", then {keys}" if keys else "")
                                     + (f"; the focused element now holds {now!r}" if now is not None else
                                        "; nothing has the focus now (Enter / Tab moved it): reopen the record to read the saved value")})

    def cmd_save(self, **_):
        return self.cmd_click(".o_form_button_save")

    def cmd_eval(self, js, **_):
        try:
            return {"ok": True, "value": self.js(js)}
        except RuntimeError as e:
            # agents write a function body (`return x`, `await fetch(...)`): run it as one, instead of three retries
            if not re.search(r"Illegal return statement|await is only valid", str(e)):
                raise
            body = js.strip().rstrip(";")
            wrapped = f"(async () => {{ {js} }})()" if re.search(r"\breturn\b", js) or ";" in body else \
                f"(async () => ({body}))()"
            return {"ok": True, "value": self.js(wrapped), "note": "ran as the body of an async function"}

    def cmd_pick(self, target, source, mode="full", **_):
        """The Odoo Lens pack of one element, as the picker builds it in the user's browser: the element is a
        CSS selector, a button / link text (as click finds it), else the deepest visible element with that text."""
        pack = self.js(f"""(() => {{
          if (window.__oaPicker) window.__oaPicker.stop();
          {source}
          let [e] = {FIND}({json.dumps(target)});
          if (!e && !/^[.#\\[]|[>:=]|^[a-z][a-z0-9-]*[.#\\[]/i.test({json.dumps(target)})) {{
            const want = {json.dumps(target.strip().lower())}, txt = (x) => (x.innerText || '').trim().replace(/\\s+/g, ' ').toLowerCase();
            const hits = new Set([...document.querySelectorAll('body *')].filter((x) => x.offsetParent !== null && txt(x).includes(want)));
            e = [...hits].find((x) => ![...x.children].some((c) => hits.has(c)));     // the innermost one
          }}
          const t = e ? window.__oaPicker.text(e, {json.dumps(mode)}) : null;
          window.__oaPicker.stop();
          return t;
        }})()""")
        if not pack:
            raise ValueError(f"nothing visible on this screen matches {target!r} (open the screen first: ui open <target>)")
        return {"ok": True, "pack": pack}

    def cmd_hoot(self, module, timeout=600, **_):
        if MAJOR < 18:
            raise ValueError(f"Odoo {MAJOR} has QUnit tests, not hoot (open /web/tests?debug=assets)")
        # a module that is not installed has no test files in the bundle: Hoot runs 0 tests and says "succeeded"
        state = self.env["ir.module.module"].search([("name", "=", module)]).state
        if state != "installed":
            db = self.env.cr.dbname
            raise ValueError(f"{module} is not installed in database {db} (state: {state or 'not in its addons path'}), "
                             "so none of its Hoot tests can run here. Run them with the module installed on the project's "
                             "database (seconds per JS edit after the first call): odoo-agent test <module dir> --js (MCP: "
                             f"odoo_test js=true), or install it in {db} first")
        self.console.clear()
        # debug=assets: the bundle is built from the files' current content (their mtime), so a JS edit shows on the
        # engine kept warm on one copy (test --js); without it the bundle's file list and dates stay cached
        self.b.navigate_to(self.base_url() + f'/web/tests?headless&loglevel=2&preset=desktop&timeout=15000&debug=assets'
                           f'&filter=%22%40{module}%22')
        t0 = time.time()
        while time.time() - t0 < timeout:
            text = "\n".join(m for _t, m in self.console)
            if "Test suite succeeded" in text:
                if re.search(r"no tests to run|Passed 0 tests", text):     # the filter matched nothing: not a pass
                    return {"ok": False, "result": "NO TESTS", "seconds": round(time.time() - t0),
                            "console": [m for _t, m in self.console][-60:],
                            "issues": [f"0 Hoot tests of @{module} ran: are its tests in static/tests/**/*.test.js and "
                                       f"listed in 'web.assets_unit_tests' of {module}'s __manifest__.py?"]}
                return {"ok": True, "result": "PASS", "seconds": round(time.time() - t0),
                        "console": [m for _t, m in self.console][-60:]}
            if re.search(r"tests? failed|Failed tests link", text, re.I):
                time.sleep(1)
                return {"ok": False, "result": "FAIL", "seconds": round(time.time() - t0),
                        "console": [m for _t, m in self.console][-2000:]}
            time.sleep(0.25)
        return {"ok": False, "result": "TIMEOUT", "seconds": timeout}

    def cmd_tour(self, name, url=None, timeout=300, **_):
        self.console.clear()
        self.reset_page_log()
        self.nav(self.url_of(url or ("/odoo" if MAJOR >= 18 else "/web")))
        self.idle(backend=True)
        self.js(f"odoo.startTour({json.dumps(name)}, {{mode: 'auto'}})" if MAJOR >= 18 else
                f"odoo.startTour({json.dumps(name)})", timeout=30)
        t0 = time.time()
        while time.time() - t0 < timeout:
            text = "\n".join(m for _t, m in self.console)
            if "tour succeeded" in text or "test successful" in text:
                return {"ok": True, "result": "PASS", "seconds": round(time.time() - t0)}
            if self.errors or "tour failed" in text.lower():
                return {"ok": False, "result": "FAIL", "seconds": round(time.time() - t0), "issues": self.errors[:10]
                        + [m for t, m in self.console if t == "error"][:10]}
            time.sleep(0.25)
        return {"ok": False, "result": "TIMEOUT", "seconds": timeout}

    def cmd_download(self, target, record=None, out=None, login=None, **_):
        if login:
            self.as_user(login)
        report = None if target.startswith("/") else self.env.ref(target, raise_if_not_found=False)
        if report is not None and report._name == "ir.actions.report":
            ids = [int(record)] if record else self.env[report.model].search([], limit=1).ids
            if not ids:
                raise ValueError(f"no {report.model} record to print {target} for (give --record ID)")
            # Odoo's test patch around wkhtmltopdf releases the test lock, which the engine holds released while it
            # serves pages: take it back for the render (19, 20)
            lock = getattr(common, "_registry_test_lock", None)
            # released only when taken: a timed-out acquire then failed with "cannot release un-acquired lock"
            held = lock.acquire(timeout=60) if lock is not None else False
            try:
                data, kind = self.env["ir.actions.report"].with_context(force_report_rendering=True)._render_qweb_pdf(
                    report.report_name, ids)
            finally:
                if held:
                    lock.release()
            ctype = "application/pdf" if kind == "pdf" else "text/html"
            status = 200
        else:
            r = self.url_open(target if target.startswith("/") else f"/{target}", timeout=120)
            data, ctype, status = r.content, r.headers.get("Content-Type", ""), r.status_code
        ext = ".pdf" if "pdf" in ctype else ".html" if "html" in ctype else ".bin"
        out = out or os.path.join(CONF["shots"], f"download-{int(time.time() * 1000)}{ext}")
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        open(out, "wb").write(data)
        pages = len(re.findall(rb"/Type\s*/Page[^s]", data)) if ext == ".pdf" else None
        issues = [] if status < 400 else [f"HTTP {status}"]
        if ext == ".pdf" and not data.startswith(b"%PDF"):
            issues.append("not a PDF although its type says so")
        return {"ok": not issues, "file": out, "type": ctype, "size": len(data), "pages": pages, "issues": issues,
                "status": status}

    def cmd_steps(self, **_):
        return {"ok": True, "steps": self.steps}

    def serve(self):
        path = CONF["sock"]
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path)
        os.chmod(path, 0o600)
        srv.listen(4)
        srv.settimeout(float(CONF.get("idle", 900)))
        open(CONF["ready"], "w").write(json.dumps({"pid": os.getpid(), "major": MAJOR,
                                                   "port": odoo.tools.config["http_port"]}))
        while True:
            try:
                conn, _a = srv.accept()
            except socket.timeout:
                break                                   # idle: stop, everything is rolled back
            with conn:
                data = b""
                while not data.endswith(b"\n"):
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                try:
                    self.before_command()
                    req = json.loads(data or b"{}")
                    if req.get("cmd") == "stop":
                        conn.sendall(b'{"ok": true, "stopped": true}\n')
                        break
                    fn = getattr(self, "cmd_" + str(req.get("cmd")), None)
                    if not fn:
                        raise ValueError(f"unknown command {req.get('cmd')!r}")
                    res = fn(**req.get("args", {}))
                except Exception as e:  # noqa: BLE001  (one bad command never stops the engine)
                    res = {"ok": False, "error": str(e)[:1500], "trace": traceback.format_exc()[-1500:]}
                self.after_command()
                conn.sendall((json.dumps(res) + "\n").encode())
        srv.close()
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)

    # ── explore: `ui check` clicks through the page. A single-page app drew its views into a div on menu button
    # clicks; check loaded the landing state only and said PASS while two views threw when their button was clicked
    # ("Cannot read properties of undefined (reading 'toUpperCase') at renderX ... at btn.onclick"). Only what opens a
    # view is clicked: nothing that saves, deletes, sends, submits, logs out or leaves the site ──
    EXPLORE_CAP, EXPLORE_BUDGET = 25, 50

    # the clickable elements of the page's main area: [{e, key, label, nav, menu}]. Backend: the action only (the app's
    # menus are every action of the module: crawl / screens check those); a website page: <main>, not header / footer
    CANDS = r"""(() => {
      const backend = !!document.querySelector('.o_web_client');
      const scope = backend ? document.querySelector('.o_action_manager') : (document.querySelector('main, [role=main]') || document.body);
      if (!scope) return [];
      const vis = (e) => e.offsetParent !== null && e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
      const els = [...scope.querySelectorAll('a[href], button, summary, [role=button], [role=tab], [role=menuitem], [role=link],'
        + ' .nav-link, .dropdown-toggle, .dropdown-item, [onclick], [data-bs-toggle]')];
      // a handler bound with addEventListener shows only as the pointer cursor (the outermost such element)
      const plain = scope.querySelectorAll('div, span, li, td, i, img, svg');
      if (plain.length < 4000) for (const e of plain) if (getComputedStyle(e).cursor === 'pointer'
          && !(e.parentElement && getComputedStyle(e.parentElement).cursor === 'pointer')) els.push(e);
      const BAD = /(^|[^a-z])(save|delete|remove|trash|send|submit|post|publish|unpublish|log ?out|sign ?out|sign ?in|log ?in|archive|unarchive|discard|cancel|confirm|validate|approve|reject|refuse|pay|checkout|buy|purchase|import|export|upload|download|print|install|uninstall|upgrade|reset|clear|erase|drop|destroy|duplicate|create|new|add|apply|update|sync|generate|run|execute|merge|lock|unlock|done|share|invite|email|sms|call|unsubscribe|subscribe|accept|decline|refund|close|dismiss|danger)(?![a-z])|[\u{1F5D1}✕✖×❌\u{1F4BE}\u{1F4E4}✉]/iu;
      const words = (s) => String(s || '').replace(/([a-z])([A-Z])/g, '$1 $2').replace(/[_-]/g, ' ');
      // never: form fields, a form's submit, list rows / kanban cards (crawl opens the first), the chatter, and a view's
      // buttons that call the model (17 to 20 ViewButton renders type="object" / "action", special="save" / "cancel")
      const NO = 'input, select, textarea, label, [contenteditable=true], a[download], a[target=_blank], [type=submit], form button:not([type=button]),'
        + ' :disabled, [aria-disabled=true], .o_field_widget, .o_list_renderer, .o_kanban_renderer, .o_data_row, .o_kanban_record,'
        + ' .o-mail-Chatter, .o-mail-Form-chatter, .o_form_statusbar, .o_form_status_indicator, .o_cp_buttons, .o_searchview,'
        + ' .o_control_panel_actions, [type=object], [type=action], [special]';
      const seen = new Set(), out = [];
      for (const e of els) {
        if (!vis(e) || e.closest(NO)) continue;
        const text = (e.innerText || '').trim().replace(/\s+/g, ' ');
        const label = (text.split(' ').length <= 8 ? text : '') || e.getAttribute('aria-label') || e.getAttribute('title') || '';
        const href = e.tagName === 'A' ? e.getAttribute('href') || '' : '';
        if (href && !/^(#|javascript:)/i.test(href)) {
          let u; try { u = new URL(href, location.href); } catch (x) { continue; }
          if (u.origin !== location.origin || /\/web\/(session|login)|logout/.test(u.pathname)) continue;
        }
        if (BAD.test([label, text.slice(0, 80), href, words(e.id), words(e.getAttribute('name')), words(e.className.baseVal ?? e.className)].join(' | '))) continue;
        const pattern = e.tagName + '.' + [...e.classList].sort().join('.');
        const key = pattern + '|' + (label || href || e.outerHTML.slice(0, 80));
        if (seen.has(key)) continue;                                   // 50 rows' "View" buttons: one
        seen.add(key);
        const nav = !!e.closest('nav, [role=tablist], [role=menu], [role=menubar], .nav, .navbar, aside, [class*=sidebar], [class*=menu], [class*=tab]')
          || /^(tab|menuitem)$/.test(e.getAttribute('role') || '') || e.classList.contains('nav-link');
        const menu = !!e.closest('.dropdown-menu, [role=menu], .o-dropdown--menu, .popover');
        out.push({e, key, nav, menu, label: (label || e.tagName.toLowerCase() + (e.id ? '#' + e.id : '')).slice(0, 50)});
      }
      // the innermost of nested ones (a link inside a clickable list item): its click reaches both
      return out.filter((c) => !out.some((o) => o !== c && c.e.contains(o.e))).sort((a, b) => b.nav - a.nav);
    })"""
    # visible error dialogs, open dialogs, containers a script emptied and left empty
    AFTER = r"""JSON.stringify({
      errors: [...document.querySelectorAll('.o_error_dialog, .o_dialog_error, .modal .o_error_detail')].filter((d) => d.offsetParent !== null)
        .map((d) => 'ERROR DIALOG: ' + (d.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 200)),
      dialog: [...document.querySelectorAll('.modal.show, .o_dialog, dialog[open], [role=dialog]')].filter((d) => d.offsetParent !== null || d.open).length,
      added: (window.__oa || {}).added || 0,
      emptied: [...((window.__oa || {}).emptied || [])].filter((e) => e.isConnected && e !== document.body && !e.childElementCount
        && !(e.textContent || '').trim() && getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().width >= 300
        && !e.closest('.dropdown-menu, .tooltip, .popover, .o_popover, [role=menu], [role=tooltip], .o-overlay-container')
        // a list body with no rows is a filter with no records ('0 To Invoice'), drawn as it should be
        && !(e.tagName === 'TBODY' && e.closest('.o_list_renderer, .o_list_view')))
        .slice(0, 2).map((e) => e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (typeof e.className === 'string' && e.className.trim()
          ? '.' + e.className.trim().split(/\s+/).slice(0, 2).join('.') : '')),
    })"""

    def explore(self):
        t0, start = time.time(), self.js("location.href")
        base = start.split("#")[0]
        listing = f"({self.CANDS})().map((c) => ({{key: c.key, label: c.label, menu: c.menu}}))"
        queue = [dict(c, parent=None) for c in self.js(listing) or []]
        clicks, missed, seen = [], [], {c["key"] for c in queue}
        for c in queue:                                   # grows: the items a click reveals (a dropdown) come after
            if len(clicks) >= self.EXPLORE_CAP or time.time() - t0 > self.EXPLORE_BUDGET:
                missed.append(c["label"])
                continue
            try:
                self.explore_one(c, start, base, listing, queue, seen, clicks, missed)
            except Exception as e:  # noqa: BLE001  (the page went away mid-click: the next one starts from the page again)
                missed.append(f"{c['label']} ({str(e)[:100]})")
        if clicks:                                        # the screen checked, for the agent's next click / fill
            self.nav(start)
            self.idle(backend=True, timeout=10)
        self.reset_page_log()
        return {"clicks": clicks, "not_reached": missed,
                "explored": f"{len(clicks)} click(s) in {round(time.time() - t0)} s" + (
                    f"; not reached (the {self.EXPLORE_CAP}-click / {self.EXPLORE_BUDGET} s budget): {len(missed)}" if missed else "")}

    def explore_one(self, c, start, base, listing, queue, seen, clicks, missed):
        """Click one candidate: its line in clicks, what it revealed (a dropdown's items) at the end of the queue."""
        if not self.reach(c, start, base):
            missed.append(c["label"] + " (gone after a reload)")
            return
        before = set(self.js(f"({self.CANDS})().map((c) => c.key)") or []) if not c["parent"] else set()
        self.reset_page_log()
        self.js("window.__oa && (window.__oa.emptied.clear(), window.__oa.added = 0)")
        pre = json.loads(self.js(self.AFTER))
        n_console, shown = len(self.console), set(pre["errors"])
        self.js(f"(() => {{ const c = ({self.CANDS})().find((x) => x.key === {json.dumps(c['key'])});"
                " c.e.scrollIntoView({block: 'center'}); c.e.click(); })()")
        ms, why = self.idle(backend=True, timeout=5)
        after = json.loads(self.js(self.AFTER))
        after["errors"] = [e for e in after["errors"] if e not in shown]     # the dialog the page load left open
        opened = after["dialog"] > pre["dialog"]
        probs = self.click_problems(n_console, after)
        label = json.dumps(c["label"] if not c["parent"] else c["parent"]["label"] + " > " + c["label"], ensure_ascii=False)
        # a page that keeps moving (a clock, an animation) is no error: said, and the click judged on what it broke
        clicks.append(f"click {label} -> " + (f"ERROR {probs[0]}" + (f" (+{len(probs) - 1} more)" if len(probs) > 1 else "")
                                               if probs else "OK" + (" (opened a dialog)" if opened else ""))
                      + (f" (still busy after 5 s: {why})" if ms < 0 else ""))
        revealed = False
        if not c["parent"]:
            for n in self.js(listing) or []:
                if n["menu"] and n["key"] not in before and n["key"] not in seen:
                    seen.add(n["key"])
                    queue.append(dict(n, parent=c))
                    revealed = True
        if opened or revealed or c["parent"]:
            self.press_escape()                           # the dialog / dropdown the click opened

    def reach(self, c, start, base):
        """The candidate on the screen: the page again when a click went elsewhere or it is gone (a dialog left open),
        its dropdown opened again for a revealed item."""
        def there(key):
            return self.js(f"({self.CANDS})().some((x) => x.key === {json.dumps(key)})")
        if self.js("location.href").split("#")[0] == base and (c["parent"] is None and there(c["key"])):
            return True
        if self.js("location.href").split("#")[0] != base or not there((c["parent"] or c)["key"]):
            self.nav(start)
            self.idle(backend=True, timeout=10)
        if c["parent"]:
            self.js(f"(() => {{ const p = ({self.CANDS})().find((x) => x.key === {json.dumps(c['parent']['key'])});"
                    " if (p) p.e.click(); })()")
            self.idle(backend=True, timeout=3)
        return bool(there(c["key"]))

    def click_problems(self, n_console, after):
        """What one click broke: uncaught JS errors (message + first stack frame), failed requests, console errors,
        Odoo error dialogs, a container left empty."""
        origin = re.escape(self.base_url())
        page = json.loads(self.js("JSON.stringify({rpc: (window.__oa||{}).rpc||[], js: (window.__oa||{}).js||[]})"))

        def short(msg):
            lines = [x.strip() for x in str(msg).splitlines() if x.strip()]
            first = re.sub(r"^Uncaught\s+", "", lines[0]) if lines else ""
            ats = [x for x in lines[1:] if x.startswith("at ")]
            at = ats[0] if ats else ""
            # an arrow function inside .map() has no name: the first named frame says which view it was
            named = next((m.group(1) for x in ats[1:4] for m in [re.match(r"at (?:Object\.)?([\w$]+)[\w$. \[\]]* \(", x)]
                          if m and m.group(1) not in ("Array", "Promise", "new")), "")
            at += f" in {named}" if named and re.match(r"at (https?://|/|<anonymous>)", at) else ""
            return re.sub(origin + r"|https?://(127\.0\.0\.1|localhost):\d+", "", (first + (" " + at if at and at not in first else ""))[:300])
        # Chrome's own report has the stack; the page's error event the same error without it: one of the two
        js = [short(e) for e in self.errors] or [short(e) for e in page["js"]]
        cons = [short(m) for t, m in self.console[n_console:] if t == "error"]
        out = list(dict.fromkeys(js + page["rpc"] + after["errors"] + [f"console: {m}" for m in cons if m not in js]))
        out = split_db_data(out, self.orphan_models() if page["rpc"] else ())[0]   # the database's leftovers: not the click
        # an emptied part while the page drew new elements elsewhere is a mode switch (a t-if turned off): not a blank view
        return out + [f"{e} is empty after the click (the view it should show did not render)" for e in after["emptied"]
                      if not out and not after.get("added")]

    def press_escape(self):
        for kind in ("keyDown", "keyUp"):
            self.b._websocket_request("Input.dispatchKeyEvent", params={"type": kind, "key": "Escape", "code": "Escape",
                                                                      "windowsVirtualKeyCode": 27})
        self.idle(backend=True, timeout=2)

    # ── shot: the screenshot, and its dark variant when the page has one. The user's own complaint was a broken dark
    # theme, and the agent only ever saw the light one ──
    DARK = r"""(() => {
      let media = false;
      const walk = (rules) => { for (const r of rules) {
        if (r.media && /prefers-color-scheme:\s*dark/.test(r.media.mediaText)) { media = true; return; }
        if (r.cssRules) walk(r.cssRules); } };
      for (const s of document.styleSheets) { try {
        if (s.media && /prefers-color-scheme:\s*dark/.test(s.media.mediaText)) media = true; else walk(s.cssRules);
      } catch (e) {} }                                   // a stylesheet of another origin cannot be read
      const vis = (e) => e.offsetParent !== null && e.getClientRects().length;
      const toggle = [...document.querySelectorAll('button, [role=switch], [role=button], a, [onclick], input[type=checkbox]')].find((e) => vis(e) && (
        /\b(dark|theme|night)\b/i.test([e.getAttribute('aria-label'), e.getAttribute('title'), e.id, e.getAttribute('name'),
                                        (e.innerText || '').length <= 30 ? e.innerText : ''].join(' '))
        || /(theme|dark-?mode|night-?mode|color-?scheme|mode-?toggle)/i.test(typeof e.className === 'string' ? e.className : '')
        || /^[\u{1F319}\u{1F313}☀☾\u{1F506}]\uFE0F?$/u.test((e.innerText || '').trim())));
      if (toggle) toggle.setAttribute('data-oa-theme-toggle', '1');
      return {media, toggle: toggle && ((toggle.innerText || '').trim() || toggle.getAttribute('aria-label')
                                        || toggle.getAttribute('title') || toggle.tagName.toLowerCase()).slice(0, 40)};
    })()"""

    def capture(self, out, full=False):
        params = {"format": "png"}
        # an Odoo backend page scrolls inside .o_content, not the document: the document is one screen tall and a
        # full shot of the Apps form was 1366x768. Grow the window by what the tallest inner scroller hides, shoot, restore
        inner = full and self.js(INNER_SCROLL)
        if inner and inner.get("extra"):
            w, h = inner["w"], inner["h"]
            self.b._websocket_request("Emulation.setDeviceMetricsOverride", params={
                "width": w, "height": min(h + inner["extra"], 16000), "deviceScaleFactor": 1, "mobile": w < 600})
            try:
                self.js("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                self.js(self.BOX_DRAW)                  # a --box frame follows its element into the grown window
                data = self.b._websocket_request("Page.captureScreenshot", params=params, timeout=30)["data"]
            finally:
                self.b._websocket_request("Emulation.setDeviceMetricsOverride", params={
                    "width": w, "height": h, "deviceScaleFactor": 1, "mobile": w < 600})
            os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
            open(out, "wb").write(base64.b64decode(data))
            return out
        if full:
            m = self.b._websocket_request("Page.getLayoutMetrics")
            c = m.get("cssContentSize") or m.get("contentSize")
            params.update(captureBeyondViewport=True, clip={"x": 0, "y": 0, "width": c["width"], "height": c["height"], "scale": 1})
        data = self.b._websocket_request("Page.captureScreenshot", params=params, timeout=30)["data"]
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        open(out, "wb").write(base64.b64decode(data))
        return out

    def dark_shot(self, out, full=False):
        """{screenshot_dark, dark_how} when the page styles prefers-color-scheme: dark (emulated) or has a theme toggle
        (clicked, then clicked back), else {}."""
        found = self.js(self.DARK) or {}
        dark_out = re.sub(r"(\.png)?$", "-dark.png", out, count=1)
        click = "document.querySelector('[data-oa-theme-toggle]') && document.querySelector('[data-oa-theme-toggle]').click()"
        if found.get("media"):
            self.b._websocket_request("Emulation.setEmulatedMedia", params={"features": [{"name": "prefers-color-scheme", "value": "dark"}]})
            try:
                self.idle(backend=True, timeout=5)
                return {"screenshot_dark": self.capture(dark_out, full), "dark_how": "prefers-color-scheme: dark emulated"}
            finally:
                self.b._websocket_request("Emulation.setEmulatedMedia", params={"features": []})
        if found.get("toggle"):
            self.js(click)
            try:
                self.idle(backend=True, timeout=5)
                return {"screenshot_dark": self.capture(dark_out, full), "dark_how": f"the page's theme toggle {found['toggle']!r} clicked"}
            finally:
                self.js(click)
                self.idle(backend=True, timeout=5)
        return {}


class Attached(Engine):
    """The user's own running server: no server of ours, no test transaction, everything real."""
    sid = None

    def base_url(self):
        return ATTACH["url"]

    def before_command(self):
        self.env.cr.rollback()                      # read what the user's server wrote since the last command

    def after_command(self):
        # nothing held between commands: a row this command read for update or wrote stayed locked until the next
        # command, and the user's own JSON-RPC (authenticate writes res.users) hung 2 minutes until `ui stop`
        self.env.cr.rollback()

    def as_user(self, login):
        if login.startswith("user:"):               # a real user whose login is a keyword (--as user:portal)
            login = login[5:]
        elif login == "portal":
            # a portal customer with records made here would stay in the real database (an agent later deleted such
            # test records by name, a real one with them): only the rolled-back engine looks as a customer
            raise ValueError("--as portal on your running server would leave a test customer and its records in your "
                             "real database: add --own (the engine's own server, everything rolled back)")
        if login == self.login:
            return
        user = self.env["res.users"].search([("login", "=", login)], limit=1)
        if not user:
            raise ValueError(f"no user with login {login!r}")
        self.sid = self.new_session(user)
        self.b.set_cookie("session_id", self.sid, "/", re.sub(r"^https?://|:\d+.*$", "", ATTACH["url"]))
        self.login = login

    def new_session(self, user):
        """A logged-in session for this user, written where the user's server reads its sessions."""
        if MAJOR >= 20:
            from odoo.http import session as http_session
            store, sess = http_session.session_store(), None
            sess = store.new()
            sess.update({"pre_login": user.login, "pre_uid": user.id})
            http_session.finalize(sess, self.env)
        else:
            store = ROOT.session_store
            sess = store.new()
            sess.update({"pre_login": user.login, "pre_uid": user.id})
            sess.finalize(self.env)
        store.save(sess)
        self.env.cr.commit()                        # finalize records the login (after_session_login)
        return sess.sid

    def url_open(self, url, timeout=60, **_):
        import requests
        return requests.get(self.base_url() + url, cookies={"session_id": self.sid}, timeout=timeout)

    def run_attached(self):
        import logging
        # the test runner sets it; here no runner runs (17's ChromeBrowser reads it from the class)
        self._logger = type(self)._logger = logging.getLogger("odoo_agent.ui")
        b = self.open_browser()
        try:
            self.as_user(CONF.get("login") or "admin")
            self.serve()
        finally:
            b.stop()



# defined before the run below: the engine runs at import and never returns, so a function after it does not exist
def split_db_data(issues, orphans):
    """-> (issues, db_data). An RPC error that names a model no loaded module defines comes from records already in
    the database (scratch20: mail.activity rows of warranty.claim), not from the page; when every RPC error is such a
    one, Odoo's error dialog and the 'Odoo Server Error' promise it raises are the same failure."""
    def orphan(i):
        return next((m for m in orphans if i.startswith("RPC error:") and re.search(rf"(?<![\w.]){re.escape(m)}(?![\w.])", i)), None)
    found = [(i, orphan(i)) for i in issues]
    data = [i for i, m in found if m]
    if not data:
        return issues, []
    rpc_left = [i for i, m in found if i.startswith("RPC error:") and not m]
    same = lambda i: not rpc_left and (i.startswith("ERROR DIALOG") or (i.startswith("JS error:")  # noqa: E731
                                                                       and "Odoo Server Error" in i))
    db_data = [f"{i}: the database holds records of {m}, a model no loaded module defines (left by a module that is "
               "not on this addons path), so every page that reads them fails; not from the module under test"
               for i, m in found if m]
    if any(i not in data and same(i) for i in issues):
        db_data[-1] += " (the error dialog on the page is this same failure)"
    return [i for i in issues if i not in data and not same(i)], db_data


def missing_text(target, db, state, addons):
    """The answer for a target the engine finds in neither the xml ids nor the models of its database. 'ui.bench.ticket'
    (a model whose module this engine did not load) read as the xml id of a module 'ui', 'not in its addons path'."""
    mod = target.split(".")[0] if "." in target else None
    if isinstance(addons, (list, tuple)):              # Odoo 19+ keeps the addons path as a list: .split crashed every check
        addons = ",".join(addons)
    on_path = mod and any(os.path.isfile(os.path.join(a.strip(), mod, "__manifest__.py")) for a in addons.split(","))
    if target.count(".") >= 2 and not state:
        why = (f" (as a model: no model {target} in this engine; its module is not loaded: the engine's addons path is "
               f"{addons})")
    else:
        # on the path but never installed here (or its install failed): not "not in its addons path"
        why = f" (module {mod}: {state or ('not installed in this database' if on_path else 'not in its addons path')})" if mod else ""
    if mod and on_path and state != "installed":
        # a new module not installed yet: a proof build was told only "run it from the project folder", which it was,
        # and gave up on seeing its screens
        return (f"{target!r} is not in database {db}" + why + ". To see your module's screens: odoo_ui do=screens "
                f"(shell: odoo-agent screens <module dir>): installs {mod} on the project's database, then opens every "
                "screen in a real browser")
    return (f"{target!r} is not in database {db}" + why + ". The engine opens the database of the project card of the "
            "folder you run it from (or --db): run it from the module's project folder, or pass --db")


from odoo.tests.result import OdooTestResult  # noqa: E402
from odoo.tests.suite import OdooSuite  # noqa: E402

if ATTACH:
    _attached = Attached("test_engine")
    _attached.env = env                             # noqa: F821  (odoo-bin shell's own environment)
    _attached.run_attached()
else:
    _result = OdooTestResult()
    OdooSuite([Engine("test_engine")])(_result)
    with contextlib.suppress(Exception):
        HTTP.stop()
