"""`why`: why can user X not see / open / do Y. Runs AS that user on the project database, in a READ ONLY,
rolled-back transaction, and names the exact blocker, the group that would lift it and the file defining it.

  odoo-agent why <login> <target>
    target: a menu (complete name "Sales / Configuration" or xml id), model,id ("sale.order,42"), a model,
            an action xml id, any record xml id, or a /route

Odoo 20: ir.access (a row with no group RESTRICTS everyone, base/models/ir_access.py:131 and _access_domain);
17 to 19: ir.model.access (a row with no group GRANTS everyone) and ir.rule (global rules restrict).
"""
import json
import os
import re
import sys

from . import live, project

PROBE = r'''
import inspect, json, re
from odoo.exceptions import AccessError
from odoo.tools.safe_eval import safe_eval
LOGIN, KIND, TARGET = json.loads(%(args)r)
out = {"lines": []}
LETTER = {"read": "r", "write": "u", "create": "c", "unlink": "d"}
V20 = "ir.access" in env


BRIEF = []          # non-empty: only BLOCK lines (the first blocked operation already got the full detail)


def say(level, text, xmlid=None):
    if BRIEF and level in ("GRANT", "NOTE"):
        return
    tail = 0
    for ln in reversed(out["lines"]):
        if ln[0] not in ("GRANT", "MORE"):
            break
        tail += 1
    if level == "GRANT" and tail >= 4:
        if out["lines"][-1][0] != "MORE":
            out["lines"].append(["MORE", "more groups give it as well", None])
        return
    out["lines"].append([level, text, xmlid])


def xid(rec):
    return rec.sudo().get_external_id().get(rec.id) or ""        # "" = a database record without xml id


def gname(groups):
    return ", ".join(f"{g.display_name} ({xid(g) or g.id})" for g in groups.sudo())


def gfield(rec):
    # 17/18: groups_id, 19/20: group_ids (ir_ui_menu.py, ir_actions.py); ir.actions.client has none
    return next((rec[f] for f in ("group_ids", "groups_id") if f in rec._fields), env["res.groups"])


def can(recs, op):
    if hasattr(type(recs), "has_access"):          # 18+ (models.py has_access)
        return recs.has_access(op)
    try:                                            # 17
        recs.check_access_rights(op)
        recs.check_access_rule(op)
        return True
    except AccessError:
        return False


def rows(model, op):
    """(rows with a group, rows without) for op. 20: ir.access, 17-19: ir.model.access."""
    if V20:
        acc = env["ir.access"].sudo().search([("model_id.model", "=", model), ("active", "=", True)])
        acc = acc.filtered(lambda a: LETTER[op] in a.operation)
    else:
        acc = env["ir.model.access"].sudo().search([("model_id.model", "=", model), ("active", "=", True),
                                                    (f"perm_{op}", "=", True)])
    return acc.filtered("group_id"), acc.filtered(lambda a: not a.group_id)


def matches(rec, dom, ctx):
    try:
        return bool(rec.sudo().with_context(active_test=False).filtered_domain(safe_eval(dom or "[]", ctx)))
    except Exception:  # noqa: BLE001
        return None


def model_level(model, op):
    """True when the user has some op permission on the model, else say why and who has it."""
    if can(uenv[model].browse(), op):
        return True
    perms, _free = rows(model, op)
    mine = perms.filtered(lambda a: a.group_id.id in gids)
    if mine:
        for a in mine:
            say("BLOCK", f"{op} on {model}: the user's row {a.name!r} ({a.group_id.display_name}) has a domain "
                         f"that allows no record: {a.domain}", xid(a))
    else:
        say("BLOCK", f"{op} on {model}: no access row gives {op} to any group of this user", None)
    for a in perms - mine:
        say("GRANT", f"group {gname(a.group_id)} gives {op} on {model} (row {a.name!r})", xid(a))
    if not perms:
        say("NOTE", f"no group at all has {op} on {model}", None)
    return False


def overrides(rec):
    names = ("_check_access", "check_access", "_access_domain", "check_access_rule", "_filtered_access")
    found = []
    for cls in type(rec).mro():
        for n in names:
            f = cls.__dict__.get(n)
            if f and getattr(cls, "_name", None) and cls.__module__.startswith("odoo.addons."):
                try:
                    found.append(f"{inspect.getsourcefile(f)}:{inspect.getsourcelines(f)[1]} {n}")
                except (TypeError, OSError):
                    pass
    return found


def record_level(rec, op):
    ru = rec.with_env(uenv)
    if can(ru, op):
        return True
    restricted = False
    if V20:
        failed = uenv["ir.access"]._get_failed_accesses(ru, op)            # ir_access.py _get_failed_accesses
        ctx = uenv["ir.access"]._eval_context()
        for a in failed.sudo():
            if a.group_id:
                say("BLOCK", f"{op}: row {a.name!r} of the user's group {a.group_id.display_name} does not match "
                             f"this record: {a.domain}", xid(a))
            else:
                restricted = True
                say("BLOCK", f"{op}: restriction {a.name!r} (no group: applies to EVERY user) drops this record: "
                             f"{a.domain}", xid(a))
        others, _free = rows(rec._name, op)
        others = others.filtered(lambda a: a.group_id.id not in gids)
        dom = lambda a: a.domain
        grp = lambda a: a.group_id
    else:
        failed = uenv["ir.rule"]._get_failing(ru, op).sudo()                 # ir_rule.py _get_failing
        ctx = uenv["ir.rule"]._eval_context()
        for r in failed:
            if r.groups:
                say("BLOCK", f"{op}: rule {r.name!r} of the user's group(s) {r.groups.mapped('display_name')} does "
                             f"not match this record: {r.domain_force}", xid(r))
            else:
                restricted = True
                say("BLOCK", f"{op}: global rule {r.name!r} (no group: applies to EVERY user) drops this record: "
                             f"{r.domain_force}", xid(r))
        others = env["ir.rule"].sudo().search([("model_id.model", "=", rec._name), ("active", "=", True),
                                               (f"perm_{op}", "=", True), ("groups", "!=", False)])
        others = others.filtered(lambda r: not (set(r.groups.ids) & gids))
        dom = lambda r: r.domain_force
        grp = lambda r: r.groups
    if not failed:
        say("BLOCK", f"{op}: no access row or rule fails, the model's own code refuses it", None)
        for o in overrides(rec)[:5]:
            say("NOTE", f"access override: {o}", None)
    elif restricted:
        say("NOTE", "a row without a group restricts everyone: no group lifts it, the record must match its domain", None)
    else:
        for o in others:
            if matches(rec, dom(o), ctx):
                say("GRANT", f"group {gname(grp(o))} would allow {op} on it ({o.name!r})", xid(o))
    return False


def companies(rec):
    for fname in ("company_id", "company_ids"):
        comps = rec.sudo()[fname] if fname in rec._fields else env["res.company"]
        if not comps:
            continue
        if not (comps & user.company_ids):
            say("BLOCK", f"multi-company: the record belongs to {comps.mapped('name')}; the user's allowed companies "
                         f"are {user.company_ids.mapped('name')}", None)
        elif user.company_id not in comps:
            say("NOTE", f"multi-company: the record is in {comps.mapped('name')}, not the user's default company "
                        f"{user.company_id.name!r}: it shows only while that company is ticked in the switcher", None)


def analyze_model(model, rec=None):
    ok, no = [], []
    for op in ("read", "write", "create", "unlink"):
        if model_level(model, op) and (rec is None or op == "create" or record_level(rec, op)):
            ok.append(op)
        else:
            no.append(op)
            BRIEF.append(op)
    out["verdict"] = (f"{'/'.join(ok) or 'nothing'} allowed, {'/'.join(no) or 'nothing'} refused"
                      + (" on this record" if rec else f" on {model}"))
    if no:
        out["verdict"] = ("BLOCKED: " if "read" in no else "partly blocked: ") + out["verdict"]


def analyze_record(rec):
    rec = rec.sudo().with_context(active_test=False)
    if not rec.exists():
        say("BLOCK", f"{rec._name},{rec.id} does not exist (deleted, or a wrong id)", None)
        return
    out["head"] = f"{rec._name},{rec.id} {rec.display_name!r}"
    if "active" in rec._fields and not rec.active:
        say("NOTE", "the record is archived: lists hide it unless the Archived filter is on", None)
    companies(rec)
    analyze_model(rec._name, rec)


def action_model(act):
    return (act["res_model"] if "res_model" in act._fields else act["model"] if "model" in act._fields
            else act["model_name"] if "model_name" in act._fields else None) or None


def analyze_action(act):
    act = env[act._name].sudo().browse(act.id)
    out["head"] = f"{act._name} {act.name!r}"
    g = gfield(act)
    if g and not (set(g.ids) & gids):
        use = ("running it is refused" if act._name == "ir.actions.server"
               else "it is left out of the Action / Print menus (get_bindings)")
        say("BLOCK", f"the action is limited to {gname(g)}: {use}", xid(act))
    model = action_model(act)
    if model and model in env:
        model_level(model, "read")
        if act._name == "ir.actions.server" and not g:
            model_level(model, "write")       # run(): no groups -> write access on the model (ir_actions.py)
    for menu in env["ir.ui.menu"].sudo().search([("action", "=", f"{act._name},{act.id}")], limit=3):
        seen = menu.id in uenv["ir.ui.menu"]._visible_menu_ids(False)
        say("NOTE", f"opened from menu {menu.complete_name!r}: {'visible' if seen else 'NOT visible'} to the user",
            xid(menu))


def analyze_menu(menu):
    out["head"] = f"menu {menu.complete_name!r}"
    no_one = env.ref("base.group_no_one", raise_if_not_found=False)
    m = menu
    while m:
        if not m.active:
            say("BLOCK", f"menu {m.complete_name!r} is archived", xid(m))
        g = gfield(m)
        mine = set(g.ids) & gids
        if g and not mine:
            say("BLOCK", f"menu {m.complete_name!r} needs one of: {gname(g)}", xid(m))
        elif g and no_one and mine == {no_one.id}:
            say("NOTE", f"menu {m.complete_name!r} needs Technical Features: visible in debug mode only", xid(m))
        m = m.parent_id
    if menu.action:
        model = action_model(menu.action)
        if model and model in env and not model_level(model, "read"):
            say("NOTE", f"the menu's action opens {model}: a menu whose model the user cannot read is hidden", None)
        g = gfield(menu.action.sudo())
        if g and not (set(g.ids) & gids):
            say("NOTE", f"its action is limited to {gname(g)} (Action / Print menus, server action run)",
                xid(menu.action))
    vis = uenv["ir.ui.menu"]._visible_menu_ids(False)
    if not menu.action:
        kids = env["ir.ui.menu"].sudo().search([("id", "child_of", menu.id), ("id", "!=", menu.id)])
        if not any(k.id in vis for k in kids):
            say("BLOCK", f"a folder menu shows only when a sub-menu is visible: none of its {len(kids)} is", None)
    dbg = uenv["ir.ui.menu"]._visible_menu_ids(True)
    out["verdict"] = f"menu {'visible' if menu.id in vis else 'NOT visible'}"
    say("ODOO", "Odoo's own check (_visible_menu_ids): "
        + ("visible" if menu.id in vis else "NOT visible" + (", visible in debug mode" if menu.id in dbg else "")), None)
    if menu.id not in vis and not any(level == "BLOCK" for level, _t, _x in out["lines"]):
        say("BLOCK", "hidden, but by nothing checked here: look for overrides of _visible_menu_ids / "
                     "_load_menus_blacklist", None)


def find_menu(text):
    norm = lambda s: [p.strip().lower() for p in re.split(r"[/>]", s or "") if p.strip()]
    parts = norm(text)
    Menu = env["ir.ui.menu"].sudo().with_context(active_test=False, lang="en_US")
    cands = Menu.search([("name", "=ilike", parts[-1])]) or Menu.search([("name", "ilike", parts[-1])], limit=20)
    hits = (cands.filtered(lambda m: norm(m.complete_name) == parts)
            or cands.filtered(lambda m: norm(m.complete_name)[-len(parts):] == parts) or cands[:5])
    if len(hits) > 1:
        say("NOTE", "several menus match, checking the first: " + "; ".join(hits[:5].mapped("complete_name")), None)
    return hits[:1]


CHECKS = re.compile(r"check_access|_document_check_access|has_group|has_access|_is_internal|_is_portal|sudo\(\)|"
                    r"\.search(_read|_count|_fetch)?\(|raise |Forbidden|NotFound|AccessError|company|access_token")


def analyze_route(path):
    import werkzeug.exceptions
    import werkzeug.routing
    out["head"] = f"route {path}"
    adapter = env["ir.http"].routing_map().bind("localhost")
    endpoint = None
    for method in ("GET", "POST"):
        try:
            endpoint, _args = adapter.match(path.split("?")[0], method=method)
            break
        except werkzeug.routing.RequestRedirect as e:
            say("NOTE", f"redirects to {e.new_url}", None)
            return
        except werkzeug.exceptions.MethodNotAllowed:
            continue
        except werkzeug.exceptions.NotFound:
            say("BLOCK", "no route matches this path (404): is the module installed?", None)
            return
    if endpoint is None:
        say("BLOCK", "the route exists but accepts neither GET nor POST", None)
        return
    r = endpoint.routing
    auth = r.get("auth")
    utype = out["user"]["type"]
    say("NOTE", f"auth={auth!r} type={r.get('type')!r} methods={r.get('methods')} website={r.get('website', False)}", None)
    if auth == "user" and utype == "public":
        say("BLOCK", "auth='user' needs a logged-in user: the public user gets the login page", None)
    elif auth == "bearer":
        say("NOTE", "auth='bearer': an API key in the Authorization header, or a session", None)
    elif auth == "none":
        say("NOTE", "auth='none': no user and no database env: the code itself decides everything", None)
    else:
        say("OK", f"auth={auth!r} lets a {utype} user in; what the controller then checks:", None)
    bound = endpoint.func
    ctrl = type(bound.__self__)
    helpers, seen = [], set()

    def scan(cls, name, f):
        f = getattr(f, "original_endpoint", f)
        try:
            src, start = inspect.getsourcelines(f)
            fn = inspect.getsourcefile(f)
        except (TypeError, OSError):
            return
        say("NOTE", f"{cls.__name__}.{name} at {fn}:{start}", None)
        hits = [(start + i, ln.strip()) for i, ln in enumerate(src) if CHECKS.search(ln)]
        for n, ln in hits[:8]:
            say("CODE", f"{fn}:{n}: {ln[:150]}", None)
        helpers.extend(h for h in re.findall(r"self\.(_\w+)\(", "".join(src)) if h not in seen)

    for cls in ctrl.mro():                      # the route and every override of it, most derived first
        if bound.__name__ in cls.__dict__:
            scan(cls, bound.__name__, cls.__dict__[bound.__name__])
    for name in helpers[:6]:                    # one level into the controller's own helpers (domains live there)
        if name in seen:
            continue
        seen.add(name)
        owner = next((c for c in ctrl.mro() if name in c.__dict__), None)
        if owner and callable(owner.__dict__[name]):
            scan(owner, name, owner.__dict__[name])


def main():
    global user, uenv, gids
    U = env["res.users"].sudo().with_context(active_test=False)
    user = U.search([("login", "=", LOGIN)], limit=1)
    if not user:
        near = U.search(["|", ("login", "ilike", LOGIN), ("name", "ilike", LOGIN)], limit=6).mapped("login")
        out["error"] = f"no user with login {LOGIN!r}" + (f" (close: {', '.join(near)})" if near else "")
        return
    gids = set(user._get_group_ids()) if hasattr(user, "_get_group_ids") else set(user.groups_id.ids)
    utype = ("public" if user.has_group("base.group_public") else "portal" if user.has_group("base.group_portal")
             else "internal")
    out["user"] = {"login": user.login, "name": user.name, "id": user.id, "type": utype,
                   "company": user.company_id.name, "companies": user.company_ids.mapped("name")}
    if not user.active:
        say("BLOCK", "the user is archived: cannot log in at all", None)
    # every allowed company ticked: the best case the user can reach with the company switcher
    uenv = env(user=user.id, context=dict(env.context, allowed_company_ids=user.company_ids.ids))
    if KIND == "route":
        return analyze_route(TARGET)
    if KIND == "record":
        model, rid = [p.strip() for p in TARGET.split(",")]
        if model not in env:
            out["error"] = f"no model {model!r} in this database"
            return
        return analyze_record(env[model].browse(int(rid)))
    if KIND == "name":
        rec = env.ref(TARGET, raise_if_not_found=False) if re.match(r"^\w+\.\w+$", TARGET) else None
        if rec is not None and rec._name == "ir.ui.menu":
            return analyze_menu(rec)
        if rec is not None and rec._name.startswith("ir.actions."):
            return analyze_action(rec)
        if rec is not None:
            return analyze_record(rec)
        if TARGET in env:
            out["head"] = f"model {TARGET}"
            return analyze_model(TARGET)
    menu = find_menu(TARGET)
    if not menu:
        out["error"] = f"{TARGET!r} is no xml id, model or menu name in this database"
        return
    analyze_menu(menu)


try:
    env.cr.rollback()
    env.cr.execute("SET TRANSACTION READ ONLY")        # the database refuses any write from here on
    main()
except Exception as e:  # noqa: BLE001
    import traceback
    out["error"] = traceback.format_exc()[-2000:]
finally:
    env.cr.rollback()
print("@@WHY@@" + json.dumps(out, default=str))
'''


def kind(target):
    """route | record (model,id) | name (xml id, model, or a one-word menu) | menu (a menu path)."""
    t = target.strip()
    if t.startswith("/"):
        return "route"
    if re.match(r"^[\w.]+\s*,\s*\d+$", t):
        return "record"
    if re.match(r"^[\w.]+$", t):
        return "name"
    return "menu"


def locate(xmlid, roots, src):
    """'module.name' -> 'path/file:line' of its record (XML id= or the first CSV column), or None."""
    if not xmlid or "." not in xmlid:
        return None
    module, name = xmlid.split(".", 1)
    xml = re.compile(r"""\bid=["'](?:%s\.)?%s["']""" % (re.escape(module), re.escape(name)))
    csv = re.compile(r"^(?:%s\.)?%s," % (re.escape(module), re.escape(name)))
    for root in roots:
        base = os.path.join(root, module)
        if not os.path.isfile(os.path.join(base, "__manifest__.py")):
            continue
        for d, dirs, files in os.walk(base):
            dirs[:] = [x for x in dirs if x not in ("static", "tests", "i18n", "__pycache__")]
            for fn in sorted(files):
                if not fn.endswith((".xml", ".csv")):
                    continue
                path = os.path.join(d, fn)
                rx = xml if fn.endswith(".xml") else csv
                with open(path, encoding="utf-8", errors="replace") as fh:
                    for n, line in enumerate(fh, 1):
                        if rx.search(line):
                            return f"{project.rel(path, src)}:{n}"
    return None


def where(xmlid, roots, src):
    if not xmlid:
        return "  (no xml id: created in the database / UI)"
    if xmlid.split(".")[0] in ("__export__", "__custom__", "studio_customization"):
        return f"  ({xmlid}: created in the UI, no file)"
    found = locate(xmlid, roots, src)
    return f"  [{xmlid} {found}]" if found else f"  [{xmlid}]"


def report(data, roots, src):
    u = data.get("user") or {}
    if u:
        print(f"# {u['login']} ({u['name']}, id {u['id']}, {u['type']} user), company {u['company']!r}, "
              f"allowed {u['companies']}")
    if data.get("head"):
        print(f"# target: {data['head']}")
    blocks = 0
    for level, text, xmlid in data["lines"]:
        blocks += level == "BLOCK"
        if level == "MORE":
            print(f"      ... {text}")
            continue
        print(f"{level:<5} {text}" + (where(xmlid, roots, src) if xmlid is not None else ""))
    print("VERDICT: " + (data.get("verdict") or (f"BLOCKED: {blocks} reason(s) above" if blocks else "nothing blocks it")))


def run(src, card, roots, args):
    if len(args) != 2:
        raise SystemExit(__doc__)
    login, target = args
    data = live.shell(src, card, PROBE % {"args": json.dumps([login, kind(target), target.strip()])}, "@@WHY@@", "why")
    if data.get("error"):
        sys.exit(f"odoo-agent why: {data['error']}")
    report(data, roots, src)
