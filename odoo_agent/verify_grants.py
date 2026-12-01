"""Access checks: rights that look right but are not. Odoo 20 combines the ir.access rows a user gets with OR, so an
unrestricted row cancels an 'own records only' row for the same users (every salesperson sees every statement); a
portal row with no domain on a core model shows every customer everything; a field restricted to a group, read by a
button of users outside it (AccessError on 'Call now'); a module whose groups the admin is in none of (the admin
cannot create the first record)."""
import csv
import io
import collections
import os
import re

from .verify_access import PORTAL, PUBLIC
from .verify_rights import closure, security

REF = re.compile(r"ref\(\s*['\"]([\w.]+)['\"]\s*\)")


def sudo_entry(src):
    """The method's first lines switch to superuser: `self = self.sudo()` (or .sudo().with_company(...))."""
    return bool(re.search(r"^\s*self\s*=\s*self\.sudo\(\)", (src or "")[:800], re.M))


def _rows(lines, mod):
    """[(line, model, group, ops, domain)] of a 20 ir.access.csv (rows without a group are restrictions: skipped)."""
    out = []
    # the file line each row starts on: a domain spread over lines (hr resource.calendar multi-company rows) shifts
    # every later row, and a finding at the row's index pointed at another model's row
    reader, rows, starts = csv.reader(io.StringIO("\n".join(lines))), [], []
    try:
        for r in reader:
            starts.append(starts and prev + 1 or 1)
            prev = reader.line_num
            rows.append(r)
    except csv.Error:
        return out
    if not rows or "operation" not in rows[0]:
        return out
    h = {k: i for i, k in enumerate(rows[0])}
    gcol = h.get("group_id/id", h.get("group_id:id"))
    for n, r in zip(starts[1:], rows[1:]):
        get = lambda k, r=r: (r[h[k]].strip() if k in h and h[k] < len(r) else "")
        g = r[gcol].strip() if gcol is not None and gcol < len(r) else ""
        if g:
            out.append((n, get("model_id"), g if "." in g else f"{mod}.{g}", get("operation"), get("domain")))
    return out


def _drop_read(ops):
    """What to do with an open row to stop it granting read: a read-only row goes; another keeps its other letters
    ('take r off' a row that was only 'r' left it empty, and the next check asked for 'cu' back)."""
    rest = ops.replace("r", "")
    return ("delete that open row (it only grants read)" if not rest else
            f"take 'r' off the open row and keep '{rest}' on it")


def check_access_rows(ix, path, lines, added, moddir):
    if not path.endswith("ir.access.csv"):
        return []
    mod = os.path.basename(moddir)
    rows = _rows(lines, mod)
    implied, _rules = security(ix, moddir)
    out = []
    for ln, model, group, ops, dom in rows:
        if ln not in added:
            continue
        always = re.fullmatch(r"\[\s*(\(\s*1\s*,\s*['\"]=['\"]\s*,\s*1\s*\)\s*)?\]", dom.replace(" ", " ")) is not None
        if dom and "r" in ops and not always:          # [(1, '=', 1)] limits nothing: not a domain row
            # every group a member of `group` is in: an unrestricted row of any of them grants all records anyway
            members_also = closure(implied, {group})
            open_hit = next(((l_, g, o) for l_, m, g, o, d in rows if m == model and not d and g in members_also
                             and set(ops) <= set(o)), None)    # the open row grants every operation this row limits
            open_row = open_hit[1] if open_hit else None
            # an open READ row only: reading stays unlimited (core does this on purpose, e.g. hr.leave.allocation; by
            # mistake it lets every salesperson read every call): a warning, the request decides
            read_open, read_ops = next(((g, o) for _l, m, g, o, d in rows if m == model and not d and g in members_also
                                        and "r" in o), (None, ""))
            # the SAME group's open row grants read (and maybe delete) and this row the letters it lacks, limited:
            # two rows written for one group split by operation, read all / write own on purpose (hr_holidays
            # allocations, website_slides resources, sign template items, auth_passkey admins' rd + own rud)
            if read_open and not open_row and read_open != group:
                out.append((ln, "WARN", "access-or", f"this row limits {group} to some {model} records, but "
                            f"{'the same group' if read_open == group else read_open} may READ every {model} (an open "
                            "row; rows combine with OR): if these users must see only their own, "
                            + _drop_read(read_ops)))
            if open_row:
                out.append((ln, "ERROR", "access-or", f"this row limits {group} to some {model} records, but "
                            f"{'the same group' if open_row == group else open_row + ' (which ' + group + ' users also have)'} "
                            f"has a row with no domain (line {open_hit[0]}), and Odoo combines rows with OR: the limit "
                            "does nothing, every record is visible. Fix: "
                            + (f"delete line {open_hit[0]} (it grants nothing else)" if not set(open_hit[2]) - set(ops) else
                               f"on line {open_hit[0]} keep only '{''.join(c for c in open_hit[2] if c not in ops)}' for "
                               f"{open_row}") + " (or move that open row to the "
                            "group that may see everything); this row then is that group's only one. Keep one row per "
                            "group: never one shared row whose domain branches on user.has_group (hard to audit)"))
            # the other direction: sales_team.group_sale_salesman IMPLIES the module's 'own records'
            # group and has its own open 'r' row: every salesman holds both rows, the open one wins, everyone reads
            # every commission (the limit never applies to the users it was written for)
            # only when the limited group is a hidden helper of this module (not a role users are given: no privilege /
            # category) reached ONLY through the open group. Core's hierarchy (salesman 'own leads', the higher
            # all-leads / manager groups open) keeps its limit for plain salesmen: quiet (crm/security/ir.access.csv:3)
            directs = {d for d, imps in implied.items() if group in imps and d != group}
            open_below = next((g for _l, m, g, o, d in rows if m == model and not d and "r" in o and g != group
                               and directs and all(x == g or g in closure(implied, {x}) for x in directs)), None) \
                if group.startswith(mod + ".") and not _is_role(moddir, group) else None
            if open_below and not open_row:
                out.append((ln, "ERROR", "access-or", f"this row limits {group} to some {model} records, but every "
                            f"user of {open_below} is also in {group} ({open_below} implies it) and {open_below} has "
                            "a row with no domain: Odoo combines rows with OR, so those users read every record and "
                            "the limit never applies to them. Put the domain on the rows of the groups users really "
                            f"have ({open_below}), or on the open row: " + _drop_read(
                                next((o for _l, m, g, o, d in rows if m == model and not d and g == open_below), "r"))))
        # the same group open twice (no domain, and [(1, '=', 1)]) and the second adds no letter: it grants nothing, it
        # only hides which row is meant (a commission build had four such pairs). Core splits letters over rows
        # (crm: u, c, r on res.partner): quiet
        twin = next((l_ for l_, m, g, o, d in rows if l_ < ln and m == model and g == group and set(ops) <= set(o)
                     and re.fullmatch(r"\[\s*(\(\s*1\s*,\s*['\"]=['\"]\s*,\s*1\s*\)\s*)?\]|", d.strip())
                     and re.fullmatch(r"\[\s*(\(\s*1\s*,\s*['\"]=['\"]\s*,\s*1\s*\)\s*)?\]|", dom.strip())), None)
        if twin:
            out.append((ln, "WARN", "access-twice", f"{group} already has an open row for {model} (line {twin}): "
                        "a second row with no limit (or [(1, '=', 1)]) grants nothing more. Keep one row per group and "
                        "model with all its letters"))
        if group in (PORTAL, PUBLIC) and not dom and "r" in ops and model and not _defined_by(moddir, model) \
                and not _nobodys_records(ix, model):
            out.append((ln, "WARN", "access-portal", f"portal / public users get read on every {model} record (no domain): "
                        "every customer can read all of them. Add a domain to their own records "
                        "(e.g. [('partner_id', 'child_of', user.commercial_partner_id.id)])"))
    return out


def _is_role(moddir, group):
    """The module's group is a role users are given (privilege_id in 19+, category_id before): not a hidden helper."""
    xmlid = group.split(".", 1)[1]
    for r, _d, fs in os.walk(moddir):
        for f in fs:
            # the module's own code hands the group out (hr_attendance gives its officer group to every attendance
            # manager): users get it directly, not only through the implying group
            if f.endswith(".py") and xmlid in open(os.path.join(r, f), encoding="utf-8", errors="ignore").read():
                return True
    for r, _d, fs in os.walk(moddir):
        for f in fs:
            if f.endswith(".xml"):
                text = open(os.path.join(r, f), encoding="utf-8", errors="ignore").read()
                m = re.search(r'<record\b[^>]*id="%s"[^>]*model="res\.groups"[^>]*>(.*?)</record>' % re.escape(xmlid), text, re.S)
                if m:
                    return bool(re.search(r'name="(privilege_id|category_id)"', m.group(1)))
    return True                                       # not found here: treat as a role (stay quiet)


def _nobodys_records(ix, model):
    """Portal read on every record of `model` shows no customer another's data: a wizard (TransientModel: the ORM
    keeps each user to the ones they created; auth_totp_portal auth_totp.wizard, mrp_subcontracting
    mrp.production.serials), or shared reference data with no stored link to a partner (website_sale fiscal
    positions and payment terms, mrp_subcontracting products and uom.uom, website_crm_partner_assign crm.stage)."""
    try:
        cls = ix.q("select c.id, c.file, c.line from classes c where c.model = ?", (model,))
    except Exception:  # noqa: BLE001  (no index: keep the finding)
        return False
    if not cls:
        return False
    for _id, f, line in cls:
        try:
            head = open(f, encoding="utf-8", errors="ignore").read().split("\n")[line - 1]
        except (OSError, IndexError, TypeError):
            continue
        if re.match(r"\s*class \w+\([^)]*TransientModel", head):
            return True
    # ponytail: the fields of an _inherits parent are not looked at (the index does not keep _inherits)
    def links(m, kinds=("Many2one", "Many2many", "One2many")):
        """Comodels of m's stored relational fields of those kinds."""
        out = set()
        for (c,) in ix.q("select m.code from members m join classes c on c.id = m.class_id where c.model = ? and "
                         f"m.kind in ({','.join('?' * len(kinds))})", (m, *kinds)):
            co = re.search(r"fields\.\w+\(\s*(?:comodel_name\s*=\s*)?['\"]([\w.]+)['\"]", c or "")
            if co and not re.search(r"\bstore\s*=\s*False", c or ""):
                out.add(co.group(1))
        return out
    # a partner field, or one through a parent document (sale.order.line -> sale.order.partner_id); the company / user
    # every record has is no owner
    if model in ("res.partner", "res.users") or "res.partner" in links(model):
        return False                                  # the customers themselves, or records linked to one
    return not any("res.partner" in links(co) for co in links(model, ("Many2one",)) - {model}
                   if not co.startswith("res."))


def _defined_by(moddir, model):
    """The module defines the model itself (its own rows are expected there)."""
    for r, _d, fs in os.walk(moddir):
        for f in fs:
            if f.endswith(".py") and re.search(rf"_name\s*=\s*['\"]{re.escape(model)}['\"]",
                                               open(os.path.join(r, f), encoding="utf-8", errors="ignore").read()):
                return True
    return False


def check_admin_groups(ix, path, lines, added, moddir):
    """The module defines groups and the admin is in none of them (no user_ids / users with base.user_admin, no core
    group the admin has implies them): the admin cannot use the app until someone adds the group by hand."""
    text = "\n".join(lines)
    first = re.search(r'<record\b[^>]*model="res\.groups"', text)
    if not first or text.count("\n", 0, first.start()) + 1 not in added:
        return []
    xml = "\n".join(open(os.path.join(r, f), encoding="utf-8", errors="ignore").read()
                    for r, _d, fs in os.walk(moddir) for f in fs if f.endswith(".xml"))
    groups = re.findall(r'<record\b[^>]*model="res\.groups"[^>]*>(.*?)</record>', xml, re.S)
    # only role groups the module's access rows depend on (feature switches like crm.group_use_lead are enabled
    # from Settings and gate nothing)
    mod = os.path.basename(moddir)
    ids = set(re.findall(r'<record\b[^>]*id="([\w.]+)"[^>]*model="res\.groups"', xml)) | \
        set(re.findall(r'<record\b[^>]*model="res\.groups"[^>]*id="([\w.]+)"', xml))
    # only the module's NEW groups: a record that extends another module's group (helpdesk_timesheet adds implied_ids
    # to helpdesk.group_helpdesk_user, demo data extends base.default_user_group) adds no role; a settings feature
    # switch (implied_group=, account_accountant.group_fiscal_year) is no role the admin needs either
    ids = {i.split(".", 1)[-1] for i in ids if "." not in i or i.startswith(mod + ".")}
    from .verify_rights import _feature_groups
    feats = _feature_groups(ix)
    ids = {i for i in ids if f"{mod}.{i}" not in feats}
    # the admin gets a group from the user side (approvals: <record id="base.user_admin"> groups_id (4, ref(group)),
    # frontdesk 18: base.default_user, copied to every new user) or through another module's group implying it
    # (hr_referral: hr_recruitment.group_hr_recruitment_interviewer implies group_hr_recruitment_referral_user)
    for m in re.finditer(r'<record\b([^>]*)>(.*?)</record>', xml, re.S):
        rid = re.search(r'\bid="([\w.]+)"', m.group(1))
        rid = rid.group(1) if rid else ""
        if rid in ("base.user_admin", "base.default_user") or ("." in rid and not rid.startswith(mod + ".")
                                                               and 'model="res.groups"' in m.group(1)):
            refs = {r.split(".")[-1] for r in re.findall(r"ref\(\s*['\"]([\w.]+)['\"]", m.group(2))
                    if "." not in r or r.startswith(mod + ".")}
            if refs & ids and rid.startswith("base.") and 'model="res.users"' in m.group(1):
                return []                             # the admin holds one of them: the app's top group as core does
            ids -= refs
    # this file must define one of them (approval_demo.xml only extends base.default_user_group)
    here = set(re.findall(r'<record\b[^>]*id="([\w.]+)"[^>]*model="res\.groups"', text)) | \
        set(re.findall(r'<record\b[^>]*model="res\.groups"[^>]*id="([\w.]+)"', text))
    if not ids or not {i.split(".", 1)[-1] for i in here if "." not in i or i.startswith(mod + ".")} & ids:
        return []
    rows = "\n".join(open(os.path.join(r, f), encoding="utf-8", errors="ignore").read()
                     for r, _d, fs in os.walk(moddir) for f in fs if f.endswith(".csv"))
    mine = [ln for ln in rows.splitlines() for i in ids if re.search(rf"(^|,)({re.escape(i)}|{re.escape(mod)}\.{re.escape(i)}),", ln)]
    if not mine:
        return []
    # the groups only add rows on other modules' models (partner_commission: read rules on commission purchase
    # orders), while the module's own models are granted to its dependencies' groups the admin holds
    own = set(re.findall(r"""_name\s*=\s*['"]([\w.]+)['"]""", "\n".join(
        open(os.path.join(r, f), encoding="utf-8", errors="ignore").read() for r, _d, fs in os.walk(moddir)
        for f in fs if f.endswith(".py"))))
    stems = {"model_" + m.replace(".", "_") for m in own}
    if own and not any(c.strip().split(".")[-1] in stems or c.strip() in own for ln in mine for c in ln.split(",")[1:4]):
        return []
    if not groups or any(re.search(r'name="(user_ids|users)"[^>]*base\.user_(admin|root)', g) for g in groups):
        return []
    # the admin gets them through a core group: <record id="base.group_system"> ... implied_ids ... (or implied_by)
    if re.search(r'<record\b[^>]*id="base\.group_(system|user)"[^>]*>.*?implied_ids.*?</record>', xml, re.S) \
            or any('name="implied_by_ids"' in g for g in groups):
        return []
    ln = text.count("\n", 0, first.start()) + 1
    return [(ln, "WARN", "admin-groups", "the admin is in none of this module's groups (no group lists base.user_admin "
             "in user_ids): after install even the admin cannot use the app until someone adds the group by hand. Like "
             "core, give the top group <field name=\"user_ids\" eval=\"[Command.link(ref('base.user_root')), "
             "Command.link(ref('base.user_admin'))]\"/>")]


def _sudo_names(body, seed=()):
    """Names in body that hold sudo records: bound to a sudo() value or named *_sudo, a loop variable over one
    (planning_planning.py 72 on 20: e.employee_token for e in employees_sudo; voip _sync_pbx: for g in self.sudo()),
    or a name bound to a field or call off one (destination = did.destination_ref inside for did in self.sudo();
    settings = settings_sudo._find_or_create_for_user(user)). A fresh env (an after-commit callback's
    env['x'].browse(id), voip_did_number.py 571) is the user's: not sudo."""
    sudo = set(seed) | set(re.findall(r"\b(\w+)\s*=\s*[^\n]*\.sudo\(\)", body)) | set(re.findall(r"\b(\w+_sudo)\b", body)) \
        | set(re.findall(r"\bfor\s+(\w+)\s+in\s+[\w.]*\.sudo\(\)", body))
    for _ in range(2):
        sudo |= {v for v, it in re.findall(r"\bfor\s+(\w+)\s+in\s+(\w+)", body) if it in sudo}
        # an assignment, not a keyword argument of a call over several lines (did_number=did.did_number,)
        sudo |= {v for v, it in re.findall(r"^\s*(\w+) = (\w+)\.[^\n]*(?<!,)$", body, re.M) if it in sudo}
    return sudo


def _unsudo_read(body, fname, own_free=False, typer=None, owners=(), seed=(), dead=()):
    """The first read of .fname that is not through sudo(): not `x.sudo().f`, not a name holding sudo records
    (_sudo_names); not self.f when own_free (this model's f has no groups=). With typer ((root, chain) -> model or
    None): a read typed to a model that is not one of `owners` (the models whose f has groups=) is another field of
    that name (card.stripe_id on a model whose stripe_id is free, hr_expense_stripe_card.py 739 on 20)."""
    body = _prose_out(_env_names(body)[0])        # same length per line: offsets and line numbers hold
    sudo = _sudo_names(body, seed)
    for m in re.finditer(rf"(?<!sudo\(\))(?<![\w.])(\w+)?((?:\.\w+(?:\([^()]*\))?)*?)\.{re.escape(fname)}\b", body):
        root = m.group(1) or ""
        if root in sudo or ".sudo()" in m.group(2) or (own_free and root == "self" and not m.group(2)) \
                or body[:m.start()].count("\n") in dead:     # dead: line offsets that cannot run (dead_lines)
            continue
        typed = typer(root, m.group(2)) if typer and root else None
        if typed and typed not in owners:
            continue
        return m
    return None


def _writes(chain, models):
    """One of the (model, method source) steps changes a record of `models` (write / create / unlink, or rec.f = v)."""
    return any(m in models and re.search(r"\.(write|create|unlink)\(|^\s*\w+(\.\w+)*\.\w+\s*=(?!=)", b, re.M)
               for m, b in chain)


def check_groups_field(ix, path, lines, added, moddir, vfs):
    """A button method reads a field restricted with groups= (without sudo) while the button is shown to users
    outside that group: AccessError for them."""
    from .verify_flow import _module_field_defs
    text = "\n".join(lines)
    restricted, free = {}, collections.defaultdict(set)   # free: models where a field of that name has no groups=
    owners = collections.defaultdict(set)                 # field name -> models where it has groups=
    comodel = {}                                          # (model, relational field) -> comodel
    for (_model, name), code in _module_field_defs(moddir, vfs).items():
        if not re.search(r"groups\s*=", code):
            free[name].add(_model)
        rel = re.match(r"fields\.(?:Many2one|One2many|Many2many)\(\s*(?:comodel_name\s*=\s*)?['\"]([\w.]+)['\"]", code)
        if rel:
            comodel[(_model, name)] = rel.group(1)
        g = re.search(r"groups\s*=\s*['\"]([\w.,]+)['\"]", code)
        # technical admin-only fields (tokens, keys) read by business buttons: business-group fields are read by the
        # very users those groups are for, and core does that everywhere
        # a secret (token, key) limited to the module's manager group is read by every
        # salesperson's call button too
        from .verify_robustness import SECRET
        if g and (set(g.group(1).split(",")) & {"base.group_system", "base.group_erp_manager", "base.group_no_one"}
                  or SECRET.search(name)):
            restricted[name] = set(g.group(1).split(","))
            owners[name].add(_model)
    if not restricted:
        return []
    xml = "\n".join(open(os.path.join(r, f), encoding="utf-8", errors="ignore").read()
                    for r, _d, fs in os.walk(moddir) for f in fs if f.endswith(".xml"))
    # (view model, button method) -> groups that see it ("" = everyone with access): a Settings button calls
    # res.config.settings' method, not res.company's of the same name (hr_expense_stripe res_config_settings.xml 47)
    shown = {}
    for rec in re.finditer(r'<record\b[^>]*>(.*?)</record>', xml, re.S):
        vm = re.search(r'<field name="model">([\w.]+)</field>', rec.group(1))
        for b in re.finditer(r'<button\b([^>]*)>', rec.group(1)):
            name = re.search(r'name="(\w+)"', b.group(1))
            if name and 'type="object"' in b.group(1):
                g = re.search(r'groups="([^"]+)"', b.group(1))
                shown.setdefault((vm and vm.group(1), name.group(1)), set()).add(g.group(1) if g else "")
    implied, _r = security(ix, moddir)
    from .verify_access import _access
    acc, admin = _access(ix, moddir), {"base.group_system", "base.group_erp_manager", "base.group_no_one"}
    here, meths = os.path.abspath(path), _model_methods(moddir, vfs, path, text)
    touched = lambda a, b: any(ln in added for ln in range(a, b + 1))
    out, helpers = [], {}                             # helpers: (def line, name) -> [read line, fields, buttons]
    _RET.clear()
    from .types import Types
    comodel = _Comodels(comodel, Types(ix))           # core fields too: self.company_id._x() runs on res.company
    # 20's base.group_everyone is implied by user, portal and public (implied_by_ids): a row for everyone
    readers = lambda m: {"" if g == "base.group_everyone" else g for g, ops in acc.get(m, []) if "r" in ops}

    from .verify_module import _module_py_text
    from .verify_traps2 import callers_text, dead_lines
    mod_texts = tuple(t for _p, t in _module_py_text(moddir, vfs))
    wizards = _wizards(moddir, vfs)
    by_action = _action_buttons(moddir)

    def audience(groups, views, depth=0):
        """A button with no groups= is seen by whoever may read its view's model: those groups, not 'everyone'. A
        wizard's view is seen by whoever may open the wizard (codabox's connection wizard opens from Settings only,
        l10n_sa_edi's OTP wizard from a base.group_system block of the journal form)."""
        out_ = set()
        for g in groups:
            if g:
                # a flag group (base.group_no_one: debug mode) is held by users who ALSO read the view's model
                rs = set().union(*(readers(vm) for vm in views if vm))
                plain = not rs or "" in rs or closure(implied, set(g.split(","))) & rs
                out_ |= {g} if plain else {menu_side(f"{g},{r}", vm) for vm in views if vm for r in readers(vm)}
                continue
            rs = set()
            for vm in (v for v in views if v):
                op = openers(vm, depth) if vm in wizards and depth < 2 else set()
                rs |= op or {menu_side(r, vm) for r in readers(vm)}
            out_ |= {""} if not rs or "" in rs else rs
        return out_

    menus_ = []

    def menu_side(r, vm):
        """A reader that opens no menu of the model reaches the form only next to a menu's groups (whatsapp_oauth: every
        user reads whatsapp.account, its only menu is for whatsapp.group_whatsapp_admin): r plus the weakest group of
        each set of the shortest menu chain."""
        from .verify_rights import _model_menus
        if not menus_:
            menus_.append(_model_menus(ix, moddir)[0])
        chains = menus_[0].get(vm)
        have = closure(implied, set(r.split(","))) if r else set()
        if not chains or any(all(have & need for need in ch) for ch in chains):
            return r
        least = lambda need: min(sorted(need), key=lambda h: len(closure(implied, {h})))     # noqa: E731
        return ",".join(([r] if r else []) + [least(n) for n in min(chains, key=len)])

    def openers(wiz, depth):
        """Who may open the wizard: the groups on the type="action" buttons of its window actions, and the audience
        of the module's buttons whose method names the wizard's model (env['x.wizard'].create(...), res_model)."""
        out_ = set(by_action.get(wiz, ()))
        if None in out_:
            out_ = (out_ - {None}) | (readers(wiz) or {""})
        lit = re.compile(rf"""['"]{re.escape(wiz)}['"]""")
        for (vm, meth), gs in shown.items():
            if vm != wiz and any(lit.search(df[3]) for df in meths.get(vm, {}).get(meth, ())):
                out_ |= audience(gs, [vm], depth + 1)
        return out_

    def can_write(g, models):
        have = closure(implied, set(g.split(",")))
        return any(have & {w for w, ops in acc.get(m, []) if "u" in ops} for m in models)

    dead_memo = {}

    def dead(body, start, name):
        """Line offsets of body that cannot run (once per method: the caller search reads the whole index)."""
        if (start, name) not in dead_memo:
            dead_memo[(start, name)] = {ln - start for ln in dead_lines(body, start, callers_text(ix, name, mod_texts))}
        return dead_memo[(start, name)]

    def can_read(g, models):
        """g may read one of models (a group that may not read the model fails on its ACL first: not this check)."""
        have = closure(implied, set(g.split(",")))
        return not models or any(not readers(m) or "" in readers(m) or have & readers(m) for m in models)
    for model, ms in meths.items():
        if not any("r" in ops and g and g not in admin for g, ops in acc.get(model, [])):
            continue                                     # only admins can open this model: nobody else sees the button
        # the view's own model, or the comodel of one of its relational fields (a button in the agent_ids list
        # embedded in the voip.queue form runs on voip.queue.agent, voip_queue_views.xml 86)
        views = {None, model} | {vm for (vm, f), cm in comodel.items() if cm == model}
        for meth in sorted(m_ for m_ in ms if any((vm, m_) in shown for vm in views)):
            seen_by = audience(set().union(*(shown.get((vm, meth), set()) for vm in views
                                             if (vm, meth) in shown)), [vm for vm in views if (vm, meth) in shown])
            # a button whose steps change the field's model anyway (account_online_synchronization's reconnect sets
            # the link's tokens): a group that may not change that model is refused there whatever this read does
            chain = [(model, b) for _p, _a, _b, b in ms[meth]] + \
                [(hm, hb) for _p, _a, _b, b in ms[meth] for (hm, _hn), (_hp, _ha, _hb, hb), _sp in _reach(b, model, meths, comodel)]
            blind = lambda fgroups, fname, seen_by=seen_by, chain=chain: [
                g for g in seen_by if not g or (not (closure(implied, set(g.split(","))) & fgroups)
                                                and can_read(g, owners[fname])
                                                and (can_write(g, owners[fname]) or not _writes(chain, owners[fname])))]
            for p, start, end, body in ms[meth]:
                for fname, fgroups in restricted.items() if p == here and touched(start, end) else ():
                    # self.<f> where THIS model's own <f> has no groups= (sign.request.access_token; only
                    # sign.request.item's is base.group_system) is not the restricted one
                    hit = _unsudo_read(body, fname, model in free.get(fname, ()), _typer(body, model, meths, comodel),
                                       owners[fname])
                    if hit:                           # only then look for callers (a search of the whole checkout)
                        hit = _unsudo_read(body, fname, model in free.get(fname, ()),
                                           _typer(body, model, meths, comodel), owners[fname], dead=dead(body, start, meth))
                    if not hit or "sudo()." + fname in body or not blind(fgroups, fname):
                        continue
                    who = blind(fgroups, fname)
                    out.append((start + body[:hit.start()].count("\n"), "ERROR", "groups-field", f"{meth} reads {fname}, "
                                f"which only {', '.join(sorted(fgroups))} may read (groups=), but its button is shown to "
                                f"{'everyone with access' if '' in who else ', '.join(who)}: AccessError for them. Read it "
                                f"with sudo() (self.sudo().{fname}) after checking the user may run this action"))
                    break
                # the field can be read two helpers down (button -> _dial -> _twilio_url): one finding per helper, at
                # its own read, however many buttons reach it
                for (hm, hn), (hp, ha, hb, hbody), sp in _reach(body, model, meths, comodel):
                    if hp != here or not touched(ha, hb):
                        continue
                    for fname, fgroups in restricted.items():
                        hit = _unsudo_read(hbody, fname, hm in free.get(fname, ()), _typer(hbody, hm, meths, comodel, sp),
                                           owners[fname], sp)
                        if hit:
                            hit = _unsudo_read(hbody, fname, hm in free.get(fname, ()),
                                               _typer(hbody, hm, meths, comodel, sp), owners[fname], sp, dead(hbody, ha, hn))
                        if hit and "sudo()." + fname not in hbody and blind(fgroups, fname):
                            h = helpers.setdefault((ha, hn), [ha + hbody[:hit.start()].count("\n"), {}, []])
                            h[0] = min(h[0], ha + hbody[:hit.start()].count("\n"))
                            h[1][fname] = fgroups
                            if meth not in h[2]:
                                h[2].append(meth)
    direct = {ln for ln, *_x in out}
    from .odoo_verdicts import GROUPS_FIELD, verified
    mod_ = os.path.basename(moddir)
    for (_ha, hn), (ln, fields, buttons) in sorted(helpers.items()):
        if ln in direct:
            continue                                     # a button's own read, already reported
        if all(any(verified(GROUPS_FIELD, mod_, k[1], b, f, moddir, getattr(ix, "src", None))
                   for k in GROUPS_FIELD if k[0] == mod_ and k[2] == b and k[3] == f) for b in buttons for f in fields):
            continue                                     # Odoo's own code, checked: not a bug
        groups = sorted(set().union(*fields.values()))
        n = len(buttons) - 1
        more = f" and {n} more button{'s' if n > 1 else ''}" if n else ""
        out.append((ln, "ERROR", "groups-field", f"{buttons[0]}{more} reach{'' if more else 'es'} {hn}(), which reads "
                    f"{', '.join(sorted(fields))}; only {', '.join(groups)} may read it (groups=), but the button is "
                    f"shown to users outside those groups: AccessError for them. Read it with sudo() in {hn} "
                    f"(self.sudo().{min(fields)})"))
    return out


# ── static twin of the runtime core-flow check (a stock user validating any delivery gets AccessError) ──
def check_core_flow_access(ix, path, lines, added, moddir, vfs):
    """An override of a core flow (stock.picking._action_done, account.move._post, ...) that reads or writes the
    module's own models without sudo(): every user of the core app who runs that flow but is not in the module's
    groups gets an AccessError (validating any delivery, posting any invoice). Skipped when base.group_user may use
    the model, or when the called helper switches to sudo itself."""
    import ast
    from .own_module import own_models
    from .verify_module import _module_py_text
    from .cmd_where import member_hits
    from .verify_traps2 import _gated_lines, _step_users_read
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    own = own_models(moddir, vfs)
    open_to_all = set()
    for r, _d, fs in os.walk(moddir):
        for f in fs:
            if f == "ir.access.csv":
                open_to_all |= {m for _n, m, g, _o, _dom in _rows(open(os.path.join(r, f)).read().split("\n"), os.path.basename(moddir))
                                if g == "base.group_user"}
    helpers = {}                                      # own model method name -> its source
    for _p, t in _module_py_text(moddir, vfs):
        for c in re.split(r"\n(?=class )", t):
            for m in re.finditer(r"\n    def (\w+)\(.*?(?=\n    def |\Z)", c, re.S):
                helpers[m.group(1)] = m.group(0)
    out, per_model = [], None
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        src = ast.get_source_segment(text, cls) or ""
        inh = re.search(r"_inherit\s*=\s*['\"]([\w.]+)['\"]", src)
        if not inh or inh.group(1) in own or re.search(r"^\s+_name\s*=", src, re.M) or "TransientModel" in src:
            continue                                  # a wizard of the core app is run by that app's officers
        core = inh.group(1)
        for fn in (n for n in cls.body if isinstance(n, ast.FunctionDef)):
            if fn.lineno not in added and not any(ln in added for ln in range(fn.lineno, (fn.end_lineno or fn.lineno) + 1)):
                continue
            # a user-run step of the core app (validate, post, confirm, done), not computes / write / settings
            if not re.match(r"_?(action_|button_|_action_)|_?post$|_validate|_done$|_confirm", fn.name):
                continue
            if not any(h["module"] != os.path.basename(moddir) for h in member_hits(ix, core, fn.name)[0]):
                continue                              # not an override of the core flow
            body = ast.get_source_segment(text, fn) or ""
            for m in re.finditer(r"self\.env\[['\"]([\w.]+)['\"]\](?!\.sudo\(\)|\s*\.with_user)(\.(\w+)\()?", body):
                model, call = m.group(1), m.group(3)
                if model not in own or model in open_to_all or (call and "sudo()" in helpers.get(call, "")[:400]):
                    continue
                # no access row in this module for the model (account.bank.statement.line in account_accountant: its
                # rows live in account): who may read it is unknown here, not "nobody"
                if not _module_rights(moddir, model, "r"):
                    continue
                # only opening a form or a wizard reads no record: env['x'].with_context(...)._get_records_action(),
                # a helper that builds an action dict (peppol's _action_open_peppol_form, l10n_in_edi's cancel wizard)
                chain = body[m.end(1):m.end(1) + 300].split("\n\n")[0]
                last = re.findall(r"\.(\w+)\(", chain.split("\n")[0] if "\n" not in chain[:200] else chain[:200])
                opener = next((c for c in last if c not in ("with_context", "with_company")), call)
                if per_model is None:
                    per_model = _model_methods(moddir, vfs, path, text)
                hsrc = "\n".join(d[3] for d in per_model.get(model, {}).get(opener or "", []))    # that model's method
                if sudo_entry(hsrc):
                    continue                          # the method switches to superuser first (`self = self.sudo()`)
                if opener == "_get_records_action" or (hsrc and re.search(r"['\"]type['\"]\s*:\s*['\"]ir\.actions", hsrc)
                        and not re.search(r"\.(search|search_count|browse|create|write|unlink|read|mapped|filtered|"
                                          r"_read_group|read_group|exists)\(", hsrc)):
                    continue
                stmt = body[m.start():m.start() + 300].split("\n")[0]
                need = "c" if ".create(" in stmt + hsrc else "w" if re.search(r"\.write\(|\.unlink\(", stmt + hsrc) else "r"
                ln = fn.lineno + body[:m.start()].count("\n")
                # a step only users of the core model run, all of whom may do it (a payroll user validating a payslip
                # run creates the eMPF report payroll users may create: l10n_hk_hr_payroll); a step behind an early
                # return unless the record is a `model` one (account_reports mail_activity.py 13)
                rights = _module_rights(moddir, model, need)
                if _step_users_read(ix, core, model, rights, os.path.basename(moddir), need) \
                        or ln in _gated_lines(fn, model, rights) \
                        or _buttons_only_for_readers(ix, core, fn.name, model, moddir, need) \
                        or _callers_guarded(ix, fn.name, rights) \
                        or _guarded_step(ix, core, fn.name, rights, text, fn):
                    continue
                from .odoo_verdicts import ACCESS, verified
                if verified(ACCESS, os.path.basename(moddir), core, fn.name, model, moddir, getattr(ix, "src", None)):
                    continue
                out.append((ln, "ERROR", "core-flow-access", f"{core}.{fn.name} runs for every user of that app (a stock "
                            f"user validating a delivery, an accountant posting an invoice), but reads / writes {model} "
                            f"without sudo(): users outside {os.path.basename(moddir)}'s groups get an AccessError and "
                            f"cannot finish the core step. Use self.env['{model}'].sudo() for this step (the core flow "
                            "decides, not the user), or let base.group_user use the model"))
                break
    return out


# ── groups-field: the helpers a button reaches, per model ──
def _model_methods(moddir, vfs, path, text):
    """{model: {method: [(file, first line, last line, source)]}} of the module's classes (path read as text)."""
    import ast
    from .verify_module import _module_py_text, _class_models
    out = collections.defaultdict(lambda: collections.defaultdict(list))
    for p, t in _module_py_text(moddir, vfs):
        p = os.path.abspath(p)
        t = text if p == os.path.abspath(path) else t
        try:
            tree = ast.parse(t)
        except SyntaxError:
            continue
        for cls, model in _class_models(tree):
            for fn in (n for n in cls.body if isinstance(n, ast.FunctionDef)) if model else ():
                out[model][fn.name].append((p, fn.lineno, fn.end_lineno, ast.get_source_segment(t, fn) or ""))
    return out


KEEP = {"filtered", "filtered_domain", "sorted", "with_context", "with_company", "exists", "browse", "search",
        "create", "copy", "ensure_one"}                # calls that return records of the same model


def _walk(cur, chain, meths, comodel, calls):
    """The model of `<record of cur><chain>` (.field, .call()), None once untyped or sudo; adds the module methods it
    calls on the way to calls."""
    for step, call in re.findall(r"\.(\w+)(\([^()]*\))?", chain):
        if not cur or step == "sudo":
            return None
        if call and step in meths.get(cur, {}):
            calls.add((cur, step, call[1:-1]))
        cur = (cur if step in KEEP else _returns(cur, step, meths, comodel)) if call else comodel.get((cur, step))
    return cur


_RET = {}                                              # (id(meths), model, method) -> returned model; None = unknown


def _returns(model, meth, meths, comodel):
    """The model a module method returns when every `return x` in it types to the same one (create_request:
    sign_request = self.env['sign.request'].create(...); return sign_request), else None."""
    key = (id(meths), model, meth)
    if key in _RET:
        return _RET[key]
    _RET[key] = None                                   # a recursive call while typing it: unknown
    found = set()
    for _p, _a, _b, body in meths.get(model, {}).get(meth, ()):
        body2, names = _names(body, model, meths, comodel)
        for root, chain in re.findall(r"^\s*return\s+(\w+)((?:\.\w+(?:\([^()\n]*\))?)*)\s*$", body2, re.M):
            found.add(_walk(names.get(root), chain, meths, comodel, set()))
    _RET[key] = found.pop() if len(found) == 1 else None
    return _RET[key]


def _calls(body, model, meths, comodel, seed=()):
    """(model, method) of the module's methods body calls on its own records, as the user: self._x(), a name bound to
    self.search() / self.with_context() or a loop over one, self.<relational field>._x() on the comodel (a core field
    too: self.company_id._x()), env['x']._x(). Not on sudo records (x.sudo()._x(), a sudo name), not a name it cannot
    type (a method that exists on 8 models is not all of them). seed: the body's parameters that hold sudo records.
    -> {(model, method, its sudo parameters)}."""
    body, names = _names(body, model, meths, comodel, seed)
    sudo, found = _sudo_names(body, seed), set()
    for m in re.finditer(r"(?<![\w.])(\w+)((?:\.\w+(?:\([^()]*\))?)+)", body):
        if m.group(1) in names and m.group(1) not in sudo:
            _walk(names[m.group(1)], m.group(2), meths, comodel, found)
    # an argument holding sudo records makes that parameter sudo in the callee (service._get_pbx_destination(
    # destination) with destination = did.destination_ref inside for did in self.sudo(), voip_did_number.py 546)
    out = set()
    for cm, meth, args in found:
        params = [re.match(r"def\s+\w+\s*\(([^)]*)\)", df[3]) for df in meths[cm][meth]]
        names_ = [x.split("=")[0].split(":")[0].strip().lstrip("*") for x in (params[0].group(1).split(",") if params[0] else [])][1:]
        given = [a.strip() for a in args.split(",") if a.strip()]
        sp = frozenset(names_[i] for i, a in enumerate(given) if "=" not in a and i < len(names_) and a in sudo) | \
            frozenset(a.split("=")[0].strip() for a in given if "=" in a and a.split("=", 1)[1].strip() in sudo)
        out.add((cm, meth, sp))
    return out


def _reach(body, model, meths, comodel, depth=4):
    """[((model, method), definition, its sudo parameters)] the body reaches through _calls, up to depth calls down.
    A helper reached with sudo arguments by one path and plain ones by another is listed for each."""
    seen, out = set(), []
    todo = [((m, n), sp, 1) for m, n, sp in sorted(_calls(body, model, meths, comodel), key=str)]
    while todo:
        k, sp, d = todo.pop()
        if (k, sp) in seen:
            continue
        seen.add((k, sp))
        for df in meths[k[0]][k[1]]:
            out.append((k, df, sp))
            if d < depth:
                todo += [((m, n), sp2, d + 1) for m, n, sp2 in sorted(_calls(df[3], k[0], meths, comodel, sp), key=str)]
    return out


ENV_MODEL = re.compile(r"""(?:\bself\.)?\benv\[\s*(['"])([\w.]+)\1\s*\]""")


def _prose_out(body):
    """Docstrings and comments blanked (same length, newlines kept): "cached in `company.l10n_pe_edi_stock_token`" in
    a docstring is no read (l10n_pe_edi_stock stock_picking.py 477 on 20)."""
    blank = lambda m: re.sub(r"[^\n]", " ", m.group(0))
    return re.sub(r"#[^\n]*", blank, re.sub(r'"""(?:.|\n)*?"""|\'\'\'(?:.|\n)*?\'\'\'', blank, body))


def _env_names(body):
    """env['x.y'] / self.env["x.y"] -> a name of the same length (offsets and lines hold), and {name: model}."""
    found = {}

    def sub(m):
        name = re.sub(r"\W", "_", "_E" + m.group(2)).ljust(len(m.group(0)), "_")   # always shorter than the match
        found[name] = m.group(2)
        return name
    return ENV_MODEL.sub(sub, body), found


def _names(body, model, meths, comodel, seed=()):
    """(body with env['x'] renamed, {name: model}) for self, env['x'] and the names bound to typed records."""
    body, envs = _env_names(body)
    sudo, names = _sudo_names(body, seed), {"self": model, **envs}
    expr = r"(\w+)((?:\.\w+(?:\([^()\n]*\))?)*)"
    for _ in range(2):
        # x = y.create({ ... over several lines: the call left open at the line end counts too
        binds = re.findall(rf"^\s*(\w+)\s*=\s*{expr}\s*$", body, re.M) + \
            [(v, r, c + o + ")") for v, r, c, o in re.findall(rf"^\s*(\w+)\s*=\s*{expr}(\.\w+\()[\[{{]?\s*$", body, re.M)]
        for v, root, chain in binds + re.findall(rf"\bfor\s+(\w+)\s+in\s+{expr}\s*:", body):
            t = _walk(names.get(root), chain, meths, comodel, set()) if root not in sudo else None
            if t and v not in sudo:
                names[v] = t
        # self.filtered(lambda card: card.f): the lambda's argument is a record of the receiver
        for root, chain, v in re.findall(rf"(?<![\w.]){expr}\.(?:filtered|mapped|sorted)\(\s*(?:key\s*=\s*)?lambda\s+(\w+)\s*:", body):
            t = _walk(names.get(root), chain, meths, comodel, set()) if root not in sudo else None
            if t and v not in sudo:
                names.setdefault(v, t)
    return body, names


def _typer(body, model, meths, comodel, seed=()):
    """(root, chain) -> the model a read `root<chain>.f` is on, or None when it cannot be typed."""
    names = _names(body, model, meths, comodel, seed)[1]
    return lambda root, chain: _walk(names.get(root), chain, meths, comodel, set())


class _Comodels(dict):
    """The module's (model, relational field) -> comodel, then the index's for fields of core / other modules."""
    def __init__(self, own, types):
        super().__init__(own)
        self.types = types

    def get(self, key, default=None):
        v = dict.get(self, key)
        if v is None and key[0] and self.types is not None:
            v = self.types.comodel(*key)
        return v if v is not None else default


def _wizards(moddir, vfs):
    """Models the module defines as TransientModel."""
    from .verify_module import _module_py_text
    return {m for _p, text in _module_py_text(moddir, vfs) for m in re.findall(
        r"class\s+\w+\(\s*models\.TransientModel\s*\)\s*:(?:(?!\nclass\s)[\s\S])*?\n\s+_name\s*=\s*['\"]([\w.]+)['\"]", text)}


def _action_buttons(moddir):
    """{res_model: {groups of each type="action" button opening one of its window actions ("" = no groups)}}, the
    groups of an enclosing element counting (a <div groups="base.group_system"> around the button)."""
    from .verify import _tree, _walk
    files = [os.path.join(r, f) for r, _d, fs in os.walk(moddir) for f in fs if f.endswith(".xml")]
    trees = [t for t in (_tree(open(f, encoding="utf-8", errors="ignore").read().split("\n")) for f in files) if t]
    acts, out = {}, collections.defaultdict(set)
    for tree in trees:
        for n in _walk(tree):
            if n["tag"] == "record" and n["attrs"].get("model") == "ir.actions.act_window":
                rm = next((k["text"].strip() for k in n["kids"] if k["attrs"].get("name") == "res_model"), "")
                if rm:
                    acts[n["attrs"].get("id", "")] = rm
                    if any(k["attrs"].get("name") == "binding_model_id" for k in n["kids"]):
                        out[rm].add(None)        # in the Action menu of another model's records: anyone reading it

    def visit(node, groups):
        groups = node["attrs"].get("groups") or groups
        if node["tag"] == "button" and node["attrs"].get("type") == "action":
            m = re.fullmatch(r"%\(([\w.]+)\)d", node["attrs"].get("name", ""))
            rm = acts.get(m.group(1).split(".")[-1]) if m else None
            if rm:
                out[rm].add(groups)
        if node["tag"] == "menuitem" and acts.get(node["attrs"].get("action", "").split(".")[-1]):
            out[acts[node["attrs"]["action"].split(".")[-1]]].add(node["attrs"].get("groups") or None)
        for k in node["kids"]:
            visit(k, groups)
    for tree in trees:
        visit(tree, "")
    return out


# ── core-flow-access: a step only some groups see. mrp's override of product.product.action_open_quants reads mrp.bom,
# but the On Hand button that runs it is groups="stock.group_stock_user", a group that may read mrp.bom ──
def _buttons_only_for_readers(ix, core, method, target, moddir, need="r"):
    """True when the views of `core` call `method` only from buttons limited to groups that may `need` (r / w / c) on
    `target` (l10n_fr_pdp's Reset to draft creates a flow that its invoicing users may only read: kept). The groups of
    an enclosing element count (account_online_synchronization's Connect bank link sits in a <div groups=...>), and so
    do implied groups (a payroll officer is a payroll user). A method only another model's method of the same name
    calls (product.template.action_open_quants -> product_variant_ids.action_open_quants) takes that model's buttons."""
    from .verify import _tree
    from .verify_traps2 import _acl_and_groups, _implied_closure
    readers = _module_rights(moddir, target, need)
    if not readers:
        return False
    try:
        models = {core} | {r[0] for r in ix.q(
            "select c.model, m.code from members m join classes c on c.id = m.class_id where m.name = ? and c.model != ?",
            (method, core)) if len(r) == 2 and re.search(rf"\.{re.escape(method)}\(", r[1] or "")}
        files = {f for (f,) in ix.q(f"select distinct file from records where model = 'ir.ui.view' and view_model in "
                                    f"({','.join('?' * len(models))})", tuple(models))}
    except Exception:  # noqa: BLE001  (no index: keep the finding)
        return False
    groups = []

    def visit(node, gs):
        gs = node["attrs"].get("groups") or gs
        if node["tag"] in ("button", "a") and node["attrs"].get("name") == method:
            groups.append({x.strip() for x in gs.split(",") if x.strip()})
        for k in node["kids"]:
            visit(k, gs)
    for f in files:
        try:
            tree = _tree(open(f, encoding="utf-8", errors="ignore").read().split("\n"))
        except OSError:
            continue
        if tree:
            visit(tree, "")
    if not groups:
        return False
    implied = _acl_and_groups(tuple(getattr(ix, "paths", ())))[2]
    return all(gs and all(_implied_closure(implied, g) & readers for g in gs) for gs in groups)


def _guarded_step(ix, core, method, rights, text, fn):
    """The core step refuses everyone outside a group first (account _post: has_group('account.group_account_invoice')
    then raise), this override calls super() before the read, and that group may do it."""
    import ast
    from .verify_traps2 import _step_guard, _acl_and_groups, _implied_closure
    if not rights or not getattr(ix, "src", None):
        return False
    guard = _step_guard(ix, core, method)
    if not guard:
        return False
    src = ast.get_source_segment(text, fn) or ""
    if not re.search(rf"super\([^)]*\)\.{re.escape(method)}\(", src):
        return False
    implied = _acl_and_groups(tuple(getattr(ix, "paths", ())))[2]
    return bool(_implied_closure(implied, guard[0]) & rights)


def _callers_guarded(ix, method, rights):
    """True when no screen runs `method` directly (no view button, no JavaScript naming it) and every Python caller
    returns or raises first unless the user is in a group that has `rights` (planning_field_service's set_fsm_quantity:
    `if ... or not self.env.user.has_group('planning.group_planning_user'): return`, then action_assign_serial)."""
    import ast
    import textwrap
    from .verify_traps2 import _acl_and_groups, _implied_closure
    if not rights:
        return False
    try:
        import subprocess
        if ix.q("select 1 from records where model = 'ir.ui.view' and extra like ? limit 1", (f"%{method}%",)) \
                or subprocess.run(["grep", "-rqE", "--include=*.js", "--include=*.xml", rf"""['"]{method}['"]""", ix.src]).returncode == 0:
            return False                              # a screen (a view button, an RPC from JavaScript) runs it directly
    except Exception:  # noqa: BLE001  (no index: keep the finding)
        return False
    from .verify_traps2 import caller_sources
    if not getattr(ix, "src", None):
        return False
    callers = [c for _f, c in caller_sources(ix.src, method)]
    if not callers:
        return False
    implied = _acl_and_groups(tuple(getattr(ix, "paths", ())))[2]
    for code in callers:
        try:
            fn = ast.parse(textwrap.dedent(code)).body[0]
        except (SyntaxError, IndexError):
            return False
        call = next((n.lineno for n in ast.walk(fn) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == method), 0)
        ok = False
        for st in fn.body:
            if st.lineno >= call:
                break
            if isinstance(st, ast.If) and st.body and isinstance(st.body[-1], (ast.Return, ast.Raise)):
                gs = re.findall(r"\bnot\s+[\w.()]*has_group\(\s*['\"]([\w.]+)['\"]", ast.unparse(st.test))
                if gs and all(_implied_closure(implied, g) & rights for g in gs):
                    ok = True
        if not ok:
            return False
    return True


def _module_rights(moddir, target, need="r"):
    """The groups this module's access files give `need` (r / w / c) on `target` (both file formats)."""
    perm = {"r": "perm_read", "w": "perm_write", "c": "perm_create"}[need]
    readers = set()
    for r, _d, fs in os.walk(moddir):
        for f in fs:
            if f == "ir.access.csv":
                readers |= {g for _n, m, g, ops, _dom in _rows(open(os.path.join(r, f)).read().split("\n"),
                                                               os.path.basename(moddir)) if m == target and {"w": "u"}.get(need, need) in ops}
            elif f == "ir.model.access.csv":
                rows = list(csv.reader(open(os.path.join(r, f), encoding="utf-8", errors="ignore")))
                h = {k.strip(): i for i, k in enumerate(rows[0])} if rows else {}
                mcol, gcol, rcol = h.get("model_id:id", h.get("model_id/id")), h.get("group_id:id", h.get("group_id/id")), h.get(perm)
                if None in (mcol, gcol, rcol):
                    continue
                for row in rows[1:]:
                    if len(row) > max(mcol, gcol, rcol) and row[mcol].split(".")[-1] == "model_" + target.replace(".", "_") \
                            and row[rcol].strip() == "1" and row[gcol].strip():
                        g = row[gcol].strip()
                        readers.add(g if "." in g else f"{os.path.basename(moddir)}.{g}")
    return readers

