"""Self-check: python3 -m odoo_agent.verify_review

Checks from reviewing finished builds against their request (what a user hits that install and tests do not show):

  js-test-no-mount   a Hoot test that imports a helper from a component's file, where no JS test of the module mounts
                     or touches the DOM (mountView / mountWithCleanup / contains): it tests the helper, not the component
  count-lags-job     a count (search_count / orm.searchCount) whose domain is only state = X, where X is written by a
                     scheduled job: the number lags until the job runs
  main-company-only  a data record (or code on env.ref('base.main_company')) that sets a res.company field the module
                     adds, with no default on the field: other and new companies keep nothing
  domain-copied      the same domain (2+ leaves) written in the module's JS and in its Python or XML
  plan-no-leaves     plan_days / plan_hours without compute_leaves=True: holidays count as working days
  wizard-view-dir    a view of a wizard whose Python is in wizard/ written in views/
  sudo-action-no-group        an action_/button_ method that makes account / stock / sale / repair documents as
                              superuser (sudo) with no group check in it and no groups= on its button; for invoices
                              and credit notes (create, post, _reverse_moves, the reversal wizard) only an accounting
                              group counts
  group-user-write-own-model  an access row gives base.group_user create / write on the module's model, and one of the
                              module's own groups gets no more than that
  webhook-signature-params    a signature checked over request.params / **kwargs in a controller whose route has URL
                              arguments: they are in params too, so the signature never matches
  child-no-rule      a read row (no domain) on a model with a required Many2one to a parent that a record rule limits
                     to the user's own records, while the child has no rule: its records of every owner leak
  state-bypass       an approve / validate / confirm method checks a group before it sets state, but state is a
                     plain writable Selection and another group may write the model: state is written directly
  env-with-company / chart-template-ref / settings-hasclass   names that do not exist on this version (crashes)
  webhook-superuser           a method a public / none route runs as superuser (sudo / SUPERUSER_ID) schedules an
                              activity or creates a meeting with no user_id: OdooBot owns it, the salesperson never sees it
  writable-override-flag      a stored Boolean that waives money or approval (under_warranty, is_free, waive_*,
                              override_*, skip_*) writable (readonly=False) by a non-manager group of the module, with
                              no group check in write(); in a form view: shown editable without groups=
  cron-unbatched              a scheduled job that searches with no limit and mails / writes each record in a loop,
                              with no batch and no progress report: one transaction, a timeout loses the whole run
"""
import ast
import functools
import glob
import os
import re

from .odoo_verdicts import odoo_own
from .verify_traps4 import _classes, _fdefs, _model_of


def _files(moddir, vfs, exts):
    """[(path, text)] of the module's files with these extensions (vfs: unsaved edits, {path: lines})."""
    out = []
    for root, dirs, files in os.walk(moddir or ""):
        dirs[:] = [d for d in dirs if not d.startswith((".", "__"))]
        for f in files:
            if f.endswith(exts):
                p = os.path.join(root, f)
                try:
                    out.append((p, "\n".join(vfs[p]) if p in vfs else open(p, encoding="utf-8", errors="ignore").read()))
                except OSError:
                    pass
    return out


def _line(text, pos):
    return text.count("\n", 0, pos) + 1


# ── js-test-no-mount: "a JS unit test for the dashboard number" answered with expect(formatCount(12)).toBe("12") ──
# a test that renders: mounts, or queries / clicks the DOM (core's mail tests mount through start() / openDiscuss())
RENDERS = re.compile(r"\bmount\w*\s*\(|\b(makeView|createView|createWebClient|contains|click|queryAll|queryOne|"
                     r"queryFirst|queryText|waitFor)\s*\(|\.toHave(Count|Text|Class|Value|Attribute)\b|\.toBeVisible\b")
COMPONENT = re.compile(r"\bextends\s+Component\b|\bstatic\s+template\s*=")


def _js_test_no_mount(path, text, added, moddir, vfs):
    if "/static/tests/" not in path or "/tours/" in path or not re.search(r"@odoo/hoot|\bQUnit\b", text):
        return []
    js = dict(_files(moddir, {**vfs, path: text.splitlines()}, (".js",)))
    mod = os.path.basename(moddir)
    # the file imports a helper FROM a component's own file, and no test of the module renders anything (core tests
    # of a service import a service file: quiet)
    comp = None
    for m in re.finditer(rf"""from\s+["']((?:\.\.?/|@{mod}/)[^"']+)["']""", text):
        rel = m.group(1)
        src = os.path.normpath(os.path.join(moddir, "static", "src", rel[len(mod) + 2:]) if rel.startswith("@")
                               else os.path.join(os.path.dirname(path), rel))
        src += "" if src.endswith(".js") else ".js"
        if COMPONENT.search(js.get(src, "")):
            comp = (m, src)
            break
    if not comp or any(RENDERS.search(t) for p, t in js.items() if "/static/tests/" in p and "/tours/" not in p):
        return []
    ln = _line(text, comp[0].start())
    if ln not in added:
        return []
    return [(ln, "WARN", "js-test-no-mount", (
        f"this test imports a helper from the component file {os.path.relpath(comp[1], moddir)} and no JS test of "
        f"{mod} mounts anything: it checks the helper, not what the user sees. Mount the component "
        "(mountWithCleanup) or the view that holds it (mountView with the js_class) on mocked records and assert what "
        "it renders, like core's web/static/tests views tests"))]


# ── count-lags-job: "how many loans are overdue right now" counted as state = 'overdue', which only the daily job sets ──
STATE_ONLY = re.compile(r"""\s*(?:['"][\w.]+['"]\s*,\s*)?\[\s*[(\[]\s*['"]state['"]\s*,\s*['"]=['"]\s*,\s*['"](\w+)['"]"""
                        r"""\s*[)\]]\s*,?\s*\]""")


def _job_states(moddir, vfs):
    """{state value: (job method, its search domain text or '')} written by a method an ir.cron runs (one call deep)."""
    jobs = {m for _p, t in _files(moddir, vfs, (".xml",)) if "ir.cron" in t
            for m in re.findall(r"\bmodel\.(\w+)\(", t)}
    if not jobs:
        return {}
    bodies, owner = {}, {}
    for p, t in _files(moddir, vfs, (".py",)):
        if "/tests/" in p:
            continue
        try:
            tree = ast.parse(t)
        except SyntaxError:
            continue
        for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
            bodies[fn.name] = ast.get_source_segment(t, fn) or ""
        for c in _classes(t):
            for fn in (n for n in c.body if isinstance(n, ast.FunctionDef)):
                owner[fn.name] = _model_of(c)
    out = {}
    for job in jobs & set(bodies):
        body = bodies[job] + "".join(bodies.get(c, "") for c in set(re.findall(r"\.(\w+)\(", bodies[job])) - {job})
        dom = re.search(r"\.search\(\s*(\[[^\]]*\])", body, re.S)
        for v in re.findall(r"""['"]state['"]\s*:\s*['"](\w+)['"]|\.state\s*=\s*['"](\w+)['"]""", body):
            out.setdefault(v[0] or v[1], (job, " ".join(dom.group(1).split()) if dom else "", owner.get(job)))
    return out


def _counted_model(text, at, path):
    """The model a search_count at `at` counts: env['x'].search_count, X.search_count with X = env['x'], a JS
    searchCount("x", ...), self in a class of model x. None when unknown."""
    head = text[max(0, at - 200):at]
    m = re.search(r"""env\[\s*['"]([\w.]+)['"]\s*\](?:\.\w+\([^()]*\))*\.$""", head)
    if m:
        return m.group(1)
    m = re.search(r"(\w+)(?:\.\w+\([^()]*\))*\.$", head)
    if m and m.group(1) != "self":
        a = re.findall(rf"""\b{m.group(1)}\s*=\s*(?:self\.|request\.)?env\[\s*['"]([\w.]+)['"]\s*\]""", text[:at])
        return a[-1] if a else None
    if m and path.endswith(".py"):
        try:
            for c in _classes(text):
                if c.lineno <= _line(text, at) <= (c.end_lineno or c.lineno):
                    return _model_of(c)
        except SyntaxError:
            return None
    js = re.match(r"""\s*['"]([\w.]+)['"]""", text[at:at + 80])
    return js.group(1) if js else None


def _count_lags_job(path, text, added, moddir, vfs):
    if "/tests/" in path or not re.search(r"\b(search_count|searchCount)\s*\(", text):
        return []
    out, states = [], None
    for m in re.finditer(r"\b(search_count|searchCount)\s*\(", text):
        dom = STATE_ONLY.match(text, m.end())
        ln = _line(text, m.start())
        if not dom or ln not in added:
            continue
        states = _job_states(moddir, vfs) if states is None else states
        if dom.group(1) not in states:
            continue
        job, where, jmodel = states[dom.group(1)]
        counted = _counted_model(text, m.start(), path) if m.group(1) == "search_count" else \
            _counted_model(text, m.end(), ".js")
        if jmodel and counted and jmodel != counted:
            continue                      # the job writes that state on another model (a token's 'active' vs a job's)
        out.append((ln, "WARN", "count-lags-job", (
            f"this count is state = '{dom.group(1)}' only, and '{dom.group(1)}' is written by the scheduled job {job}: "
            "between the moment a record qualifies and the next run the number (and a filter with the same domain) "
            "misses it. For a 'right now' number count from the dates the job compares"
            + (f" (its search: {where[:160]})" if where else "") +
            ", or call one method that returns the same domain for the number, the filter and the job")))
    return out


# ── main-company-only: <record id="base.main_company"> sets the module's company setting, other companies get nothing ──
def _company_fields(moddir, vfs):
    """{field: filled for every company} of the plain res.company fields the module adds: a default, or a method of
    the class that sets it (resource fills resource_calendar_id in res.company create())."""
    out = {}
    for p, t in _files(moddir, vfs, (".py",)):
        for c in (_classes(t) if "res.company" in t and "/tests/" not in p else []):
            if _model_of(c) != "res.company":
                continue
            code = "\n".join(ast.unparse(n) for n in c.body if isinstance(n, ast.FunctionDef))
            # an empty x2many is a value ("no tags": documents_hr contract tags preset on the main company), a missing
            # number is not (l10n_fr_hr_payroll plafond_secu read by the salary rules)
            out.update({f: "default" in kw or t in ("Many2many", "One2many") or bool(re.search(rf"\b{f}\b", code))
                        for f, (t, kw, _a) in _fdefs(c).items() if not ({"compute", "related"} & set(kw))})
    return out


def _main_company_only(path, text, added, moddir, vfs):
    if "base.main_company" not in text or "/tests/" in path or "demo" in path.split(os.sep)[-1] or "/demo/" in path:
        return []
    sets = []                                       # (line, field)
    if path.endswith(".xml"):
        for rec in re.finditer(r"""<record\b[^>]*\bid=["']base\.main_company["'][^>]*>(.*?)</record>""", text, re.S):
            sets += [(_line(text, rec.start(1) + f.start()), f.group(1))
                     for f in re.finditer(r"""<field\s+name=["'](\w+)["']""", rec.group(1))]
    elif path.endswith(".py"):
        for m in re.finditer(r"""ref\(\s*['"]base\.main_company['"]\s*\)\s*(?:\.write\(\s*\{([^}]*)\}|\.(\w+)\s*=[^=])""",
                             text):
            names = re.findall(r"""['"](\w+)['"]\s*:""", m.group(1)) if m.group(1) is not None else [m.group(2)]
            sets += [(_line(text, m.start()), n) for n in names]
    sets = [(ln, f) for ln, f in sets if ln in added]
    fields = _company_fields(moddir, vfs) if sets else {}
    return [(ln, "WARN", "main-company-only", (
        f"{f} is set only on base.main_company and the field has no default: every other company, and each company "
        f"created later, keeps it empty. Give {f} a default on res.company (it then applies to every company), or "
        "fall back in the code that reads it"))
        for ln, f in sets if f in fields and not fields[f]]


# ── domain-copied: "the urgent domain is copied in a JS constant and in an XML action / a Python method": the
# same 2+ leaf domain in the module's JS and in its Python or XML, so a change to one copy leaves the other behind
# (core: 1 such pair in ~2450 modules of 17-20) ──
LEAF = re.compile(r"""[\[(]\s*(["'])([\w.]+)\1\s*,\s*(["'])([^"'\s]{1,12})\3\s*,\s*"""
                  r"""(\[[^\[\]]*\]|\([^()]*\)|"[^"]*"|'[^']*'|[^,\[\]()]+?)\s*[\])]""")
LEAF_SEP = re.compile(r"""\s*,\s*(?:(["'])[|&!]\1\s*,\s*)*""")


def _leaf_value(v):
    v = v.strip().strip("\"'").strip()
    v = {"true": "True", "false": "False", "null": "False", "none": "False"}.get(v.lower(), v)
    return re.sub(r"\s+", "", v).replace('"', "'").replace("(", "[").replace(")", "]")


def _domains(text):
    """[(frozenset of (field, op, value), first line, last line)] of the domains of 2+ leaves written in text."""
    out, cur, last = [], [], None
    for m in LEAF.finditer(text):
        leaf = (m.group(2), m.group(4), _leaf_value(m.group(5)), _line(text, m.start()))
        if not (cur and LEAF_SEP.fullmatch(text, last, m.start())):
            out.append(cur)
            cur = []
        cur.append(leaf)
        last = m.end()
    out.append(cur)
    return [(frozenset(lf[:3] for lf in g), g[0][3], g[-1][3]) for g in out if len(g) > 1]


def _client_side(p):
    return p.endswith(".js") and "/static/" in p


def _domain_copied(path, text, added, moddir, vfs):
    # only a client constant against an XML action / view: a Python method's domain beside a JS widget's is two layers
    # each enforcing its own side (sale_management _product_id_domain + the template line product picker,
    # timesheet_grid_holidays reminder domain + grid model, voip res.users search + flow node picker)
    if "/tests/" in path or not (_client_side(path) or (path.endswith(".xml") and "/static/" not in path)):
        return []
    mine = [d for d in _domains(text) if added & set(range(d[1], d[2] + 1))]
    if not mine:
        return []
    other = {}
    for p, t in _files(moddir, vfs, (".js", ".py", ".xml")):
        if p != path and "/tests/" not in p and _client_side(p) != _client_side(path) and (_client_side(p) or "/static/" not in p) \
                and not p.endswith(".py"):
            for leaves, ln, _end in _domains(t):
                other.setdefault(leaves, f"{os.path.relpath(p, moddir)}:{ln}")
    return [(ln, "WARN", "domain-copied", (
        f"this domain is also written in {other[leaves]}: two copies of one rule drift apart when one is changed. "
        "Keep it in one place: in the JS only (the count and the opened list use the same constant), or on the "
        "server only (one model method gives the count and the action)"))
        for leaves, ln, _end in mine if leaves in other]


# ── plan-no-leaves: calendar.plan_days(3, now) for "3 working days": compute_leaves is False by default
# (resource_calendar.py plan_days / plan_hours), so public holidays and closing days count as work days. Every core
# call passes it ──
def _plan_no_leaves(path, text, added):
    if not path.endswith(".py") or "/tests/" in path or not re.search(r"\.plan_(days|hours)\s*\(", text):
        return []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    return [(n.lineno, "WARN", "plan-no-leaves", (
        f"{n.func.attr}() without compute_leaves=True counts public holidays and the company's closing days as "
        "working days (compute_leaves is False by default). Pass compute_leaves=True"))
        for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
        and n.func.attr in ("plan_days", "plan_hours") and n.lineno in added and len(n.args) < 3
        and not any(k.arg in ("compute_leaves", None) for k in n.keywords)
        # plan_hours(0, dt) only snaps dt to the next working moment (helpdesk_sla_status.py): no leave can change it
        and not (n.args and isinstance(n.args[0], ast.Constant) and n.args[0].value == 0)]


# ── wizard-view-dir: the wizard's Python is in wizard/ but its form sits in views/ (core keeps both in wizard/;
# 3 to 7 l10n exceptions per version, so a placement rule, never judged on Odoo's own modules) ──
def _wizard_view_dir(path, text, added, moddir, vfs):
    if not path.endswith(".xml") or os.path.relpath(path, moddir).split(os.sep)[0] != "views":
        return []
    models = [(m.group(1), _line(text, m.start())) for m in re.finditer(r'<field\s+name="model">\s*([\w.]+)\s*<', text)]
    models = [(m, ln) for m, ln in models if ln in added]
    if not models:
        return []
    wizards = set()
    for p, t in _files(os.path.join(moddir, "wizard"), vfs, (".py",)):
        wizards |= {_model_of(c) for c in _classes(t) if any("TransientModel" in ast.unparse(b) for b in c.bases)}
    return [(ln, "WARN", "wizard-view-dir", (
        f"{m} is a wizard whose Python is in wizard/, but this view of it is in views/: core keeps a wizard's views "
        "next to its Python (wizard/<name>_views.xml, listed in the manifest 'data')"))
        for m, ln in models if m in wizards - {"res.config.settings"}]


# ── sudo-action-no-group: a Refund button runs self.sudo() and posts a credit note, with no group check anywhere: any
# user who may write the record (or call the method by RPC) creates money and stock documents ──
DOC = r"""\[\s*['"](account\.(?:move|move\.line|move\.reversal|payment)|stock\.(?:picking|move)|sale\.order|""" \
      r"""purchase\.order|repair\.order|payment\.transaction|pos\.order)['"]\s*\]"""
# env['account.move'].sudo().create(, or a credit note reversed as superuser: move.sudo()._reverse_moves(
SUDO_DOC = re.compile(DOC + r"\.sudo\(\)\.(?:create|write)\(|\.sudo\(\)\.(_reverse_moves|reverse_moves|refund_moves|"
                      r"modify_moves)\(")
DOCS = re.compile(DOC + r"(?:\.sudo\(\))?\.(?:create|write)\(|(?<!super\(\))\.(action_post|_post|_reverse_moves|"
                  r"reverse_moves|refund_moves|modify_moves|button_validate|_action_done|action_create_payments|"
                  r"_create_invoices)\(")
GUARD = re.compile(r"\b(has_group|user_has_groups|_check_access|check_access|check_access_rights|check_access_rule|"
                   r"is_admin|is_system|_is_admin|_is_system)\b")
# invoices, payments, credit notes: only an accounting group decides (the module's own service group holds no
# accounting rights, which is why the code runs as superuser)
ACC_GUARD = re.compile(r"""\b(?:has_group|user_has_groups)\(\s*['"]account\.|\[['"]account\.move['"]\]\.check_access|"""
                       r"\b_?is_(?:admin|system)\b")
ACC_ACTS = {"action_post", "_post", "_reverse_moves", "reverse_moves", "refund_moves", "modify_moves",
            "action_create_payments", "_create_invoices"}


def _sudo_action_no_group(path, text, added, moddir, vfs):
    if not path.endswith(".py") or "/tests/" in path or ".sudo()" not in text or not DOCS.search(text):
        return []
    xml = "\n".join(t for _p, t in _files(moddir, vfs, (".xml",)))
    out = []
    for cls in _classes(text):
        methods = {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}
        for name, fn in methods.items():
            if not name.startswith(("action_", "button_")) or not added & set(range(fn.lineno, fn.end_lineno + 1)):
                continue
            # the method and the class's methods it calls (one level: a _check_manager() helper holds the check)
            src = ast.get_source_segment(text, fn) or ""
            src += "\n".join(ast.get_source_segment(text, methods[c]) or "" for c in set(re.findall(r"\.(\w+)\(", src))
                             if c in methods and c != name)
            # the documents are made as superuser: env[doc].sudo().create, or the whole record runs as self.sudo()
            docs = list(SUDO_DOC.finditer(src)) or "self.sudo()" in src and list(DOCS.finditer(src)) or []
            accs = [d for d in docs if (d.group(1) or "").startswith("account.") or d.group(2) in ACC_ACTS]
            doc, acc = (accs or docs or [None])[0], bool(accs)
            if not doc or (ACC_GUARD if acc else GUARD).search(src):
                continue
            buttons = re.findall(rf"""<button\b[^>]*\bname=["']{name}["'][^>]*>""", xml)
            shown = r"""\bgroups=["'][^"']*\b(account\.|base\.group_system)""" if acc else r"\bgroups="
            if buttons and all(re.search(shown, b) for b in buttons):
                continue
            what = f"{doc.group(1)} records" if doc.group(1) else f"documents ({doc.group(2)})"
            group = "account.group_account_invoice" if acc else "<module>.group_manager"
            out.append((fn.lineno, "WARN", "sudo-action-no-group", (
                f"{name} makes {what} as superuser (sudo) with no {'accounting ' if acc else ''}group check: any user "
                f"who may write this record (or call {name} by RPC) gets them made. Check the group in the method "
                f"first (if not self.env.user.has_group('{group}'): raise AccessError) and put groups= on its button")))
    return out


# ── group-user-write-own-model: the module adds its own User / Manager groups, but a row of its access file also lets
# base.group_user (every employee) create or write its model: the groups decide nothing ──
def _group_user_write(path, text, added, moddir, vfs):
    base = os.path.basename(path)
    if base not in ("ir.access.csv", "ir.model.access.csv"):
        return []
    xml = "\n".join(t for _p, t in _files(moddir, vfs, (".xml",)))
    local = {a or b for a, b in re.findall(
        r"""<record\b[^>]*\bid=["'](?:\w+\.)?(\w+)["'][^>]*model=["']res\.groups["']"""
        r"""|<record\b[^>]*model=["']res\.groups["'][^>]*\bid=["'](?:\w+\.)?(\w+)["']""", xml)}
    if not local:
        return []
    models = set()
    for _p, t in _files(moddir, vfs, (".py",)):
        if "_name" in t and "/tests/" not in _p:
            models |= {_model_of(c) for c in _classes(t) if any(ast.unparse(b) in ("models.Model", "Model") for b in c.bases)
                       and any(isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "_name" for n in c.body)}
    import csv
    rows = list(csv.reader(text.split("\n")))
    head = rows[0] if rows else []
    col = {h.split(":")[0].split("/")[0]: i for i, h in enumerate(head)}
    if "model_id" not in col or "group_id" not in col:
        return []

    def model(r):
        m = r[col["model_id"]].split(".", 1)[-1] if ":" in head[col["model_id"]] else r[col["model_id"]]
        return next((x for x in models if m in (x, "model_" + x.replace(".", "_"))), None)

    def ops(r):                       # 'crud' letters (17-19: perm_read .. perm_unlink set to 1)
        if "operation" in col:
            return set(r[col["operation"]].strip())
        return {p[5] for p in ("perm_read", "perm_write", "perm_create", "perm_unlink")
                if p in col and r[col[p]].strip() in ("1", "True", "true")}

    rows = [(i + 1, r) for i, r in enumerate(rows) if i and len(r) >= len(head) and model(r)]
    groups_of = {}            # {model: {own group: its rights}} (a blind copy renames the folder: by local id)
    for _i, r in rows:
        g = r[col["group_id"]].strip()
        if g.split(".")[-1] in local and not g.startswith("base."):
            groups_of.setdefault(model(r), {}).setdefault(g, set()).update(ops(r))
    # employees limited to their own records (core hr_expense: the 20 row's domain, or an ir.rule on user) are meant
    own = {m for m in models if re.search(r"""<record\b[^>]*model=["']ir\.rule["'](?:(?!</record>).)*model_""" +
                                          m.replace(".", "_") + r"""\b(?:(?!</record>).)*\buser\b""", xml, re.S)}
    # the own group has its own record rule on the model: the rules decide what each one may write (documents: every
    # employee writes documents.document where user_permission = 'edit', documents_document_write_manager_rule
    # widens it for group_documents_manager)
    rules = re.findall(r"""<record\b[^>]*model=["']ir\.rule["'][^>]*>(.*?)</record>""", xml, re.S)

    # A global write rule (no groups) on the model does the same for everyone (documents.access: write only where
    # document_id.user_permission = 'edit')
    def ruled(m, g):
        mine = [b for b in rules if re.search(rf"\bmodel_{m.replace('.', '_')}\b", b)]
        return any(re.search(rf"""ref\(\s*['"](?:\w+\.)?{g.split('.')[-1]}['"]\s*\)""", b) for b in mine) or any(
            'name="groups"' not in b and "domain_force" in b
            and not re.search(r"""name=["']perm_write["'][^>]*eval=["'](0|False)""", b)
            and not re.search(r"""\[\s*\(\s*1\s*,\s*['"]=['"]\s*,\s*1\s*\)\s*\]""", b) for b in mine)
    # an own group that gets nothing more than every employee already has (a Manager with delete on top is quiet)
    useless = sorted((i, g, model(r)) for i, r in rows if i in added and r[col["group_id"]].strip() == "base.group_user"
                     and ops(r) & {"c", "u", "w"} and model(r) not in own
                     and not re.search(r"\buser\b", r[col["domain"]] if "domain" in col else "")
                     for g, o in groups_of.get(model(r), {}).items() if o <= ops(r) and not ruled(model(r), g))
    return [(i, "WARN", "group-user-write-own-model", (
        f"this row lets base.group_user (every employee) create or write {m}, and {g} gets no more than that: the "
        f"group decides nothing. Grant create and write only to {g} (base.group_user read at most)"))
        for i, g, m in useless if (i, g, m) == next(u for u in useless if u[0] == i)]      # once per row


# ── webhook-signature-params: Twilio's RequestValidator over dict(request.params): request.params also holds the
# route's URL arguments (<int:call_id>, the dispatcher adds them: odoo/http dispatcher), so the signature never
# matches the signed POST fields ──
SIGN_CALL = re.compile(r"^validate$|signature", re.I)     # RequestValidator.validate, _check_signature, hmac.new


def _webhook_signature_params(path, text, added):
    if not path.endswith(".py") or "/tests/" in path or "request.params" not in text and "**" not in text:
        return []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    routes = [f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and any(
        isinstance(d, ast.Call) and ast.unparse(d.func).endswith("route") and "<" in ast.unparse(d) for d in f.decorator_list)]
    if not routes:
        return []
    out = []
    for fn in [f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)]:
        kwargs = fn.args.kwarg.arg if fn in routes and fn.args.kwarg else None
        for n in ast.walk(fn):
            name = getattr(n, "func", None)
            name = getattr(name, "attr", None) or getattr(name, "id", None) if isinstance(n, ast.Call) else None
            if not name or not (SIGN_CALL.search(name) or ast.unparse(n.func) == "hmac.new") or n.lineno not in added:
                continue
            args = [ast.unparse(a) for a in n.args + [k.value for k in n.keywords]]
            if any(a in ("request.params", "dict(request.params)", kwargs) for a in args if a):
                out.append((n.lineno, "WARN", "webhook-signature-params", (
                    f"{name}() checks the signature over request.params (or **kwargs), which also hold the route's URL "
                    "arguments (<int:...> in the path): the signed fields never match, so every real call is refused. "
                    "Pass the posted fields only: request.httprequest.form.to_dict()")))
    return out


# ── child-no-rule: the calls are limited to the user's own leads, but the call's transcript lines (a required
# Many2one to the call) have no rule and a plain read row: every user who reads them reads every owner's lines ──
OWN_DOMAIN = re.compile(r"\buser\.(?!company|env)")          # user.id, user.partner_id (not the multi-company rules)


def _own_records(dom):
    """A rule that keeps users to their own records. hr's employee rule names user.id too, but OR'd with
    ('company_id', 'in', company_ids + [False]) (hr/security/hr_security.xml hr_employee_comp_rule): the user
    clauses WIDEN the multi-company rule, every employee of the user's companies stays readable."""
    return bool(OWN_DOMAIN.search(dom)) and "company_ids" not in dom


def _acl_rows(text):
    """[(line, model token, group, 'crud' letters, domain)] of an access CSV (20: model_id, operation; 17-19: perm_*)."""
    import csv
    rows = list(csv.reader(text.split("\n")))
    head = [h.strip() for h in rows[0]] if rows else []
    col = {h.split(":")[0].split("/")[0]: i for i, h in enumerate(head)}
    if "model_id" not in col or "group_id" not in col:
        return []
    out = []
    for i, r in enumerate(rows[1:], 2):
        if len(r) < len(head):
            continue
        ops = r[col["operation"]].strip() if "operation" in col else "".join(
            c for c, p in (("r", "perm_read"), ("u", "perm_write"), ("c", "perm_create"), ("d", "perm_unlink"))
            if p in col and r[col[p]].strip() in ("1", "True", "true"))
        out.append((i, r[col["model_id"]].strip(), r[col["group_id"]].strip(), ops,
                    r[col["domain"]].strip() if "domain" in col else ""))
    return out


@functools.lru_cache(maxsize=4)
def _core_acl(src):
    """{model: [(module, group, ops, domain)]} of the checkout's ir.access.csv rows (20)."""
    from .verify_access import access_files
    out = {}
    for f in access_files(src):
        if f.endswith("ir.access.csv"):
            m = f.split(os.sep)[-3]
            for _l, t, g, o, d in _acl_rows(open(f, encoding="utf-8", errors="ignore").read()):
                out.setdefault(t, []).append((m, g if "." in g or not g else f"{m}.{g}", o, d))
    return out


def _child_no_rule(ix, path, text, added, moddir, vfs):
    from .verify_access import PORTAL, PUBLIC, _access
    from .verify_rights import BROAD, _installed, closure, security
    mod = os.path.basename(moddir)
    children = {}                                        # {child model: (field, parent)} required Many2one
    for _p, t in _files(moddir, vfs, (".py",)):
        if "/tests/" in _p or "Many2one" not in t:
            continue
        for c in _classes(t):
            if not any(isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "_name" for n in c.body) \
                    or "Transient" in ast.unparse(c.bases) or "Abstract" in ast.unparse(c.bases):
                continue
            for f, (typ, kw, arg) in _fdefs(c).items():
                parent = arg or (kw["comodel_name"].value if isinstance(kw.get("comodel_name"), ast.Constant) else None)
                if typ == "Many2one" and parent and ast.unparse(kw.get("required", ast.Constant(False))) == "True":
                    children.setdefault(_model_of(c), (f, parent))
    rows = [r for r in _acl_rows(text) if r[0] in added and "r" in r[3] and not r[4]]
    if not children or not rows:
        return []
    implied, rules = security(ix, moddir)
    acc, inst = _access(ix, moddir), _installed(ix, moddir)
    v20, mine = os.path.basename(path) == "ir.access.csv", _acl_rows(text)
    core = _core_acl(ix.src) if v20 else {}
    q = lambda g: g if "." in g or not g else f"{mod}.{g}"
    out, said = [], set()
    for line, tok, g, _ops, _dom in rows:
        model = next((m for m in children if tok in (m, "model_" + m.replace(".", "_"), f"{mod}.model_" + m.replace(".", "_"))), None)
        if not model or model in said or q(g) in (PORTAL, PUBLIC, "") or not g:
            continue
        field, parent = children[model]
        if any(OWN_DOMAIN.search(d) or f"{field}." in d for _gs, d in rules.get(model, [])):
            continue                                     # the child has an own-records rule of its own
        if v20:          # 20: read rows of the parent with their domains (an own-records row limits that group)
            prow = [r for r in core.get(parent, []) if r[0] in inst] + \
                   [(mod, q(gg), o, d) for _l, t, gg, o, d in mine if t == parent]
            own = [(frozenset([g2] if g2 else []), d) for _m, g2, o, d in prow if "r" in o and _own_records(d)]
            seeing_all = {g2 for _m, g2, o, d in prow if "r" in o and g2 and not _own_records(d)}
        else:            # 17-19: ir.rule records; a group with read access and no own-records rule sees them all
            # rules of one group are OR'ed: a second rule of that group without the user (appointment's
            # appointment_type_rule_internal_published: is_published = True next to the staff_user_ids one) widens
            # the own-records one into a list filter
            wide = [gs for gs, d in rules.get(parent, []) if gs and not _own_records(d)]
            own = [(gs, d) for gs, d in rules.get(parent, []) if _own_records(d) and not any(gs & w for w in wide)]
            limited = set().union(*(gs for gs, _d in own))
            seeing_all = {x for x, o in acc.get(parent, []) if "r" in o and x and x not in limited}
        own = [(gs, d) for gs, d in own if not gs or gs - BROAD - {PORTAL, PUBLIC}]
        if not own:
            continue
        if not all(gs for gs, _d in own) or not closure(implied, {q(g)}) & seeing_all:
            said.add(model)
            dom = re.sub(r"\(\s*(['\"])", lambda m: f"({m.group(1)}{field}.", own[0][1])
            out.append((line, "WARN", "child-no-rule", (
                f"{parent} is limited to the user's own records by a record rule, but {model} (a child of it through "
                f"{field}, required) has no rule and this row lets {g} read every {model}: those users read the "
                f"{model} records of every other owner's {parent}. Add a rule on {model} through its parent, e.g. "
                f"{dom[:160]} ({'a domain on this row' if v20 else 'an ir.rule'})")))
    return out


# ── state-bypass: action_approve checks the manager group, but state is a plain writable Selection and the agents'
# access row gives write: an agent writes {'state': 'approved'} by RPC (or an import) and the check never runs ──
APPROVE = re.compile(r"^(?:action_|button_)?(?:approve|validate|confirm)")
ACL_FILES = ("ir.access.csv", "ir.model.access.csv")
GROUP_CHECK = re.compile(r"""\b(?:has_group|user_has_groups)\(\s*['"]([\w.]+)['"]""")


def _state_bypass(path, text, added, moddir, vfs):
    from .verify_rights import _security, closure
    if not path.endswith(".py") or "/tests/" in path or "has_group" not in text and "user_has_groups" not in text:
        return []
    out = []
    for cls in _classes(text):
        if not any(isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "_name" for n in cls.body):
            continue
        fdefs, model = _fdefs(cls), _model_of(cls)
        fname = next((f for f in ("state", "stage") if f in fdefs and fdefs[f][0] == "Selection"), None)
        if not fname or any(k in fdefs[fname][1] for k in ("compute", "related")) \
                or ast.unparse(fdefs[fname][1].get("readonly", ast.Constant(False))) == "True":
            continue
        methods = {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}
        wsrc = ast.get_source_segment(text, methods["write"]) or "" if "write" in methods else ""
        # write() guards state only when it checks the user's group on a change of it: not when it merely stamps a
        # date, and not a raise keyed on a context flag (any RPC caller sends the flag; a reader marked it bypassable)
        if re.search(rf"""['"]{fname}['"]""", wsrc) and re.search(r"has_group|user_has_groups|_check_access", wsrc):
            continue                                     # write() looks at state changes itself
        sets = re.compile(rf"""['"]{fname}['"]\s*:|\.{fname}\s*=[^=]""")
        for name, fn in methods.items():
            if not APPROVE.match(name):
                continue
            src = ast.get_source_segment(text, fn) or ""
            src += "\n".join(ast.get_source_segment(text, methods[c]) or "" for c in set(re.findall(r"\.(\w+)\(", src))
                             if c in methods and c != name)
            group = GROUP_CHECK.search(src)
            if not group or not sets.search(src):
                continue
            g = group.group(1).split(".")[-1]
            line = next((n.lineno for n in cls.body if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == fname), fn.lineno)
            if line not in added and fn.lineno not in added:
                continue
            # the groups that may write the model but are not the approving one (nor imply it) in this module's csv
            writers = []
            mod = os.path.basename(moddir)
            implied = _security([(mod, p) for p, _t in _files(moddir, {}, (".xml",))])[0]
            for p, t in _files(moddir, vfs, (".csv",)):
                for _l, tok, wg, ops, _d in _acl_rows(t) if os.path.basename(p) in ACL_FILES else []:
                    if tok in (model, "model_" + model.replace(".", "_")) and "u" in ops and wg \
                            and wg != "base.group_portal" and g not in {x.split(".")[-1] for x in closure(
                                implied, {wg if "." in wg else f"{mod}.{wg}"})}:
                        writers.append(wg)
            if writers:
                out.append((line, "WARN", "state-bypass", (
                    f"{name} checks the group {group.group(1)} before it sets {fname}, but {fname} is a plain writable "
                    f"field and {writers[0]} may write {model}: such a user writes {fname} directly (RPC, import, an "
                    f"editable list) and skips the check. Guard {fname} in write(): when {fname} changes, check the "
                    f"user's group there (if not self.env.user.has_group(...): raise AccessError); a context key is "
                    f"no guard, any RPC caller can send it. Or make it readonly=True in Python")))
                break
    return out


# ── write-time crashes: names that do not exist on this version (each crashed a real install or test run) ──
#   env-with-company      self.env.with_company(c): Environment has no with_company (odoo/orm/environments.py), records do
#   settings-hasclass     //div[hasclass('settings')] in a Settings view: 17+ settings forms are <app> / <block> /
#                         <setting>, no element has class settings (cannot be located in parent view)
#   chart-template-ref    super().setUpClass(chart_template_ref='x'): 18+ AccountTestInvoicingCommon.setUpClass(cls)
#                         takes no argument (TypeError); the chart is chosen by a class decorator
ENV_WITH_COMPANY = re.compile(r"\benv\.with_company\(")
SETTINGS_CLASS = re.compile(r"""<xpath\b[^>]*\bexpr=["'][^"']*(?:hasclass\(\s*\\?['"]settings\\?['"]\s*\)|@class\s*=\s*\\?['"]settings\\?['"])""")


def _crash_names(ix, path, lines, added):
    from .project import major
    ver, out = major(getattr(ix, "src", None)), []
    text = "\n".join(lines)
    for ln in sorted(added):
        line = lines[ln - 1] if ln <= len(lines) else ""
        if path.endswith(".py") and ENV_WITH_COMPANY.search(line) and not line.lstrip().startswith("#"):
            out.append((ln, "ERROR", "env-with-company", (
                "env.with_company() does not exist: the Environment has no with_company, only records do "
                "(AttributeError when this runs). Call it on a recordset: self.with_company(company), "
                "self.env['x.y'].with_company(company), or self.with_company(company).env for the environment")))
        # 20: a Binary / Image field reads as a BinaryValue of RAW bytes (odoo/tools/binary.py): b64decode on it turns
        # the uploaded file into garbage (a reader caught it in a strong model's module; core 20 never does it)
        b64 = ver >= 20 and path.endswith(".py") and re.search(r"b64decode\(\s*[\w.]+\.(\w+)\s*\)", line)
        if b64 and (b64.group(1) in _binary_fields(text, path) or b64.group(1) == "datas"):
            out.append((ln, "ERROR", "binary-b64", (
                f"{b64.group(1)} is a Binary field: on {ver} it reads as raw bytes (a BinaryValue), so b64decode turns "
                f"the file into garbage. Use the value as bytes (bytes(rec.{b64.group(1)}), or .content)")))
        # 20: writing bytes to a Binary field raises "use BinaryValue instead of bytes" (fields_binary.py
        # convert_to_cache: a str is read as base64, bytes only for `raw`); b64encode(...) returns bytes, so the
        # pre-20 idiom `rec.file = base64.b64encode(data)` breaks at runtime (seen in Gemini builds, 2 of them)
        put = ver >= 20 and path.endswith(".py") and re.search(
            r"""(?:\.(\w+)\s*=|["'](\w+)["']\s*:)\s*(?:b["']|base64\.b64encode\((?:(?!\)\.decode\().)*$)""", line)
        # `raw` is the one field 20 takes bytes on (fields_binary.py convert_to_cache: "we know bytes are raw")
        if put and (put.group(1) or put.group(2)) != "raw" and (put.group(1) or put.group(2)) in _binary_fields(text, path):
            f = put.group(1) or put.group(2)
            out.append((ln, "ERROR", "binary-bytes", (
                f"{f} is a Binary field: on {ver} writing bytes to it raises TypeError \"use BinaryValue instead of "
                f"bytes\" (a str is read as base64, and b64encode returns bytes). Write the raw file as "
                f"BinaryBytes(data) (from odoo.tools import BinaryBytes), as core does")))
        if path.endswith(".py") and "/tests/" in path and ver >= 18 and re.search(r"\.setUpClass\([^)]*\bchart_template_ref\s*=", line):
            out.append((ln, "ERROR", "chart-template-ref", (
                f"setUpClass() takes no chart_template_ref on {ver}: the test class fails with TypeError. Drop the "
                "argument and choose the chart with a decorator on the class: "
                "@AccountTestInvoicingCommon.setup_chart_template('be_comp') or "
                "@AccountTestInvoicingCommon.setup_country('be')")))
        if path.endswith(".xml") and ver >= 17 and SETTINGS_CLASS.search(line) and "res.config.settings" in text:
            out.append((ln, "ERROR", "settings-hasclass", (
                f"the Settings form has no element with class 'settings' on {ver} (it is <app name=\"...\">, "
                "<block> and <setting>): the install fails with 'cannot be located in parent view'. Anchor on the "
                "app: //app[@name='<module>'] or on a <setting id=\"...\"> / <block name=\"...\"> the parent view has "
                "(odoo-agent show base.res_config_settings_view_form)")))
    return out


# ── webhook-superuser: the Twilio webhook (auth='public') loads the call with sudo() and the call then schedules the
# lead's follow-up activity with no user_id: the activity belongs to OdooBot / __system__, the salesperson never sees it ──
SU = re.compile(r"\bSUPERUSER_ID\b|\bsu=True\b|\.sudo\(\)")
NOT_HOPS = {"sudo", "browse", "exists", "search", "search_count", "create", "write", "get", "ensure_one", "filtered",
            "mapped", "with_context", "with_user", "with_company", "make_response", "not_found", "render", "dumps",
            "loads", "get_param", "get_str", "redirect", "_get_call"}


def _methods(trees):
    """{name: [FunctionDef]} over the module's classes."""
    out = {}
    for tree in trees:
        for cls in [c for c in ast.walk(tree) if isinstance(c, ast.ClassDef)]:
            for f in cls.body:
                if isinstance(f, ast.FunctionDef):
                    out.setdefault(f.name, []).append(f)
    return out


def _calls(fn):
    return {getattr(n.func, "attr", None) or getattr(n.func, "id", None)
            for n in ast.walk(fn) if isinstance(n, ast.Call)} - {None}


def _superuser_reach(moddir, vfs, path, text):
    """Names of the module's methods a public / none route runs as superuser (the route, the methods it calls, 3 hops)."""
    trees = []
    for _p, t in _files(moddir, {**vfs, path: text.splitlines()}, (".py",)):
        if "/tests/" not in _p:
            try:
                trees.append(ast.parse(t))
            except SyntaxError:
                pass
    methods = _methods(trees)
    routes = [f for fs in methods.values() for f in fs if any(
        isinstance(d, ast.Call) and ast.unparse(d.func).endswith("route") and re.search(
            r"""auth=['"](public|none)['"]""", ast.unparse(d)) for d in f.decorator_list)]
    # the route runs as superuser: it or a controller helper it calls takes sudo() / SUPERUSER_ID
    seen, todo = set(), [f for f in routes if SU.search(ast.unparse(f)) or any(
        SU.search(ast.unparse(h)) for c in _calls(f) if c.startswith("_") for h in methods.get(c, ()))]
    for _hop in range(4):
        nxt = []
        for f in todo:
            if f.name not in seen:
                seen.add(f.name)
                nxt += [h for c in _calls(f) - NOT_HOPS for h in methods.get(c, ())]
        todo = nxt
    return seen


def _webhook_superuser(path, text, added, moddir, vfs):
    if not path.endswith(".py") or "/tests/" in path or not re.search(r"activity_schedule\(|mail\.activity|calendar\.event",
                                                                       text):
        return []
    reach, out = None, []
    for cls in _classes(text):
        for fn in [f for f in cls.body if isinstance(f, ast.FunctionDef)]:
            for n in ast.walk(fn):
                if not isinstance(n, ast.Call) or n.lineno not in added:
                    continue
                f, kws = ast.unparse(n.func), {k.arg for k in n.keywords}
                vals = " ".join(ast.unparse(a) for a in n.args)
                what = "activity" if f.endswith(".activity_schedule") and not {"user_id", "activity_user_id_fname", None} & kws else \
                    "activity" if re.search(r"""\[['"]mail\.activity['"]\](\.sudo\(\))?\.create$""", f) and "user_id" not in vals else \
                    "meeting" if re.search(r"""\[['"]calendar\.event['"]\](\.sudo\(\))?\.create$""", f) and "user_id" not in vals else ""
                if not what:
                    continue
                # the vals come from a _prepare_* helper handed the user (appointment_google_reserve: {**values} from
                # _prepare_calendar_event_values(staff_user=staff_user, ...), which sets user_id / the organizer)
                spread = set(re.findall(r"\*\*(\w+)", vals)) | {a.id for a in n.args if isinstance(a, ast.Name)}
                if what == "meeting" and any(
                        isinstance(a, ast.Assign) and any(isinstance(t, ast.Name) and t.id in spread for t in a.targets)
                        and isinstance(a.value, ast.Call) and re.search(r"(^|\.)_prepare\w*$", ast.unparse(a.value.func))
                        and any("user" in (k.arg or "") for k in a.value.keywords) for a in ast.walk(fn)):
                    continue
                reach = _superuser_reach(moddir, vfs, path, text) if reach is None else reach
                if fn.name in reach:
                    out.append((n.lineno, "WARN", "webhook-superuser", (
                        f"{fn.name} runs as superuser from a public route (sudo() / SUPERUSER_ID) and makes this {what} "
                        "with no user_id: it belongs to OdooBot, so the salesperson never sees it. Pass the record's own "
                        "user (user_id=lead.user_id.id, falling back to a set default user)")))
    return out


# ── writable-override-flag: under_warranty is a stored compute with readonly=False, the service team may write the
# claim and the form shows the box: they tick it (in the form or over RPC) and an expired claim is repaired for free ──
FLAG = re.compile(r"^(?:is_)?(?:under_warranty|free|free_of_charge|no_charge|waived?|waive_\w+|override_\w+|\w+_override|"
                  r"skip_\w+)$")
BOSS = re.compile(r"manager|admin|group_system|group_erp_manager", re.I)


def _flags(text):
    """[(line, field, model)]: the stored, writable money / approval Booleans of a Python file."""
    out = []
    for cls in _classes(text):
        for n in cls.body:
            c = n.value if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) else None
            if not isinstance(c, ast.Call) or ast.unparse(c.func) != "fields.Boolean" or not FLAG.match(n.targets[0].id):
                continue
            kw = {k.arg: ast.unparse(k.value) for k in c.keywords if k.arg}
            computed = "compute" in kw or "related" in kw
            if kw.get("store", "False" if computed else "True") == "True" and \
                    kw.get("readonly", "True" if computed else "False") == "False":
                out.append((n.lineno, n.targets[0].id, _model_of(cls)))
    return out


def _writers(moddir, vfs, model):
    """the module's own groups below manager that its access file lets write the model."""
    import csv
    out = set()
    for p, t in _files(moddir, vfs, (".csv",)):
        rows = list(csv.reader(t.splitlines())) if os.path.basename(p) in ("ir.access.csv", "ir.model.access.csv") else []
        head = rows[0] if rows else []
        col = {h.split(":")[0].split("/")[0]: i for i, h in enumerate(head)}
        if "model_id" not in col or "group_id" not in col:
            continue
        for r in rows[1:]:
            if len(r) < len(head):
                continue
            m = r[col["model_id"]].split(".", 1)[-1] if ":" in head[col["model_id"]] else r[col["model_id"]]
            g = r[col["group_id"]].strip()
            write = "w" in r[col["operation"]] or "u" in r[col["operation"]] if "operation" in col else \
                "perm_write" in col and r[col["perm_write"]].strip() in ("1", "True", "true")
            if m in (model, "model_" + model.replace(".", "_")) and write and g and not BOSS.search(g) \
                    and g not in ("base.group_portal", "base.group_public"):
                out.add(g)
    return out


def _shown(moddir, vfs, model, field):
    """[(path, line, editable)] of the flag in the model's form views (editable: no groups=, not readonly="1", visible)."""
    out = []
    for p, t in _files(moddir, vfs, (".xml",)):
        for rec in re.finditer(r"<record\b[^>]*ir\.ui\.view.*?</record>", t, re.S):
            if "<form" not in rec.group() or not re.search(rf"""<field name=["']model["']>{re.escape(model)}<""",
                                                           rec.group()):
                continue
            for f in re.finditer(rf"""<field\b[^>]*\bname=["']{field}["'][^>]*>""", rec.group()):
                out.append((p, _line(t, rec.start() + f.start()), not re.search(
                    r"""\bgroups=|\breadonly=["'](1|True|true)["']|\binvisible=["'](1|True|true)["']""", f.group())))
    return out


def _writable_flag(path, text, added, moddir, vfs):
    if not path.endswith((".py", ".xml")) or "/tests/" in path:
        return []
    py = [(p, t) for p, t in _files(moddir, {**vfs, path: text.splitlines()}, (".py",)) if "/tests/" not in p]
    flags = [(p, ln, f, m) for p, t in py if "fields.Boolean" in t for ln, f, m in _flags(t)]
    out = []
    for p, ln, f, m in flags:
        # the field: RPC writes it whatever the view shows; the view field: when it shows the box to everyone
        here = _shown(moddir, {**vfs, path: text.splitlines()}, m, f)
        hits = [ln] if p == path and ln in added else [x for q, x, e in here if e and q == path and x in added]
        groups = _writers(moddir, vfs, m) if hits else ()
        # a write() of the model that checks a group before the flag changes decides it
        guarded = any(re.search(rf"\b{f}\b", s) and re.search(r"\b(has_group|user_has_groups)\(", s) for _p, t in py
                      for c in _classes(t) if _model_of(c) == m for n in c.body if isinstance(n, ast.FunctionDef)
                      and n.name == "write" for s in [ast.get_source_segment(t, n) or ""])
        for x in hits if groups and not guarded else ():
            out.append((x, "WARN", "writable-override-flag", (
                f"{f} decides what the customer pays or what gets approved, and {', '.join(sorted(groups))} (not a "
                f"manager group) may write {m} with the box editable in the form: they tick it (or write it by RPC) "
                f"and the rule it skips is gone. Make {f} readonly in Python (computed only), or check the manager "
                "group in write() before it changes, and put groups=\"<module>.group_manager\" on the view field")))
    return out


# ── cron-unbatched: the daily job searches every open claim (no limit) and, one by one, posts a reminder, plans working
# days and writes a date: one transaction for all of them, a timeout loses the whole run and the next one starts over ──
EFFECT = re.compile(r"\.(message_post|message_notify|send_mail|activity_schedule|plan_days|plan_hours|write|"
                    r"_message_log)\(")


def _bounded_domain(call):
    """The job's search is bounded by what it already holds, not by the history: a leaf ('code', 'in', <the codes the
    service just sent>) (l10n_ke_edi_oscu notices / UNSPSC codes), or a leaf on an exchange status ('*status', '=' /
    'in', ...): only the records still waiting for the outside service's answer, which leave that status once it
    comes (l10n_in_reports gstr status, l10n_au_hr_payroll_api ato_status, website_generator request status)."""
    dom = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "domain"), None)
    for leaf in ast.walk(dom) if dom is not None else ():
        if not (isinstance(leaf, (ast.Tuple, ast.List)) and len(leaf.elts) == 3
                and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in leaf.elts[:2])):
            continue
        field, op, value = leaf.elts[0].value, leaf.elts[1].value, leaf.elts[2]
        if op == "in" and not isinstance(value, (ast.List, ast.Tuple, ast.Constant)):
            return True
        if field.split(".")[-1].endswith("status") and op in ("=", "in"):
            return True
    return False


def _cron_unbatched(ix, path, text, added, moddir, vfs):
    if not path.endswith(".py") or "/tests/" in path or "ir.cron" not in _module_xml(moddir):
        return []
    from .verify_integrations import _funcs
    funcs = _funcs(moddir, vfs)
    jobs = set()
    for rec in re.findall(r'<record\b[^>]*model="ir\.cron"[^>]*>.*?</record>', _module_xml(moddir), re.S):
        jobs |= set(re.findall(r"\bmodel\.(\w+)\(", rec))
    v = __import__("odoo_agent.project", fromlist=["x"]).major(getattr(ix, "src", None)) if ix is not None else 0
    how = ("self.env['ir.cron']._notify_progress(done=len(batch), remaining=...)" if v == 18 else
           "self.env['ir.cron']._commit_progress(len(batch), remaining=...)" if v >= 19 or not v else
           "the job's own ir.cron record ._trigger() when more are left")
    out = []
    for job in sorted(jobs & set(funcs)):
        for p, ln, src, _deco in funcs[job]:
            if os.path.abspath(p) != os.path.abspath(path):
                continue
            called = set(re.findall(r"\.(\w+)\(", src)) & set(funcs)
            bodies = [src] + [e[2] for c in called for e in funcs[c]]
            if any(re.search(r"_commit_progress\(|_notify_progress\(|\._trigger\(|\.commit\(\)", b) for b in bodies):
                continue
            try:
                tree = ast.parse(__import__("textwrap").dedent(src))
            except SyntaxError:
                continue

            cls = next((_model_of(c) for c in _classes(text) if c.lineno <= ln <= c.end_lineno), "")

            def search(node):                 # a search(...) / search_fetch(...) with no limit, not over the companies
                return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in (
                    "search", "search_fetch") and not any(k.arg == "limit" and ast.unparse(k.value) != "None"
                                                          for k in node.keywords) and "res.company" not in (
                    ast.unparse(node.func) if "env[" in ast.unparse(node.func) else cls) and not _bounded_domain(node)
            found = {a.targets[0].id: a for a in ast.walk(tree) if isinstance(a, ast.Assign) and len(a.targets) == 1
                     and isinstance(a.targets[0], ast.Name) and search(a.value)}
            for loop in [n for n in ast.walk(tree) if isinstance(n, ast.For)]:
                src_node = found.get(loop.iter.id) if isinstance(loop.iter, ast.Name) else loop if search(loop.iter) \
                    else None
                if not src_node or not isinstance(loop.target, ast.Name):
                    continue
                body = "\n".join(ast.unparse(b) for b in loop.body)
                own = set(re.findall(rf"\b{loop.target.id}\.(\w+)\(", body)) & set(funcs)
                if not (EFFECT.search(body) or re.search(rf"^\s*{loop.target.id}\.\w+\s*=[^=]", body, re.M) or any(
                        EFFECT.search(e[2]) for c in own for e in funcs[c])):
                    continue
                at = ln + src_node.lineno - 1
                if at in added or ln in added:
                    out.append((at, "WARN", "cron-unbatched", (
                        f"the scheduled job {job} searches with no limit and then mails / writes each record one by "
                        "one in a single transaction: with many records it times out, everything done is rolled back "
                        f"and the next run starts over. Take a batch (search(..., limit=200)) and after it call {how}, "
                        "so Odoo runs the job again right away for the rest" + _progress_test_hint(ix, v))))
                break
    return out


def _module_xml(moddir):
    from .verify_integrations import _module_text
    return _module_text(moddir)[1]


def check_review(ix, path, lines, added, moddir=None, vfs=None):
    if not moddir or not path.endswith((".py", ".xml", ".js", ".csv")):
        return []
    text, vfs = "\n".join(lines), vfs or {}
    if path.endswith(".csv"):
        if odoo_own(moddir, getattr(ix, "src", None)):
            return []
        return _group_user_write(path, text, added, moddir, vfs) + (
            _child_no_rule(ix, path, text, added, moddir, vfs) if ix is not None else [])
    out = _js_test_no_mount(path, text, added, moddir, vfs) if path.endswith(".js") else []
    out += _count_lags_job(path, text, added, moddir, vfs) if path.endswith((".py", ".js")) else []
    out += _domain_copied(path, text, added, moddir, vfs) + _plan_no_leaves(path, text, added)
    out += _main_company_only(path, text, added, moddir, vfs) + _webhook_signature_params(path, text, added)
    out += _crash_names(ix, path, lines, added)
    if odoo_own(moddir, getattr(ix, "src", None)):     # core decides these by design (mrp, hr_expense): not judged
        return out
    out += _writable_flag(path, text, added, moddir, vfs) + _cron_unbatched(ix, path, text, added, moddir, vfs)
    return out + _wizard_view_dir(path, text, added, moddir, vfs) + _sudo_action_no_group(path, text, added, moddir, vfs) \
        + _state_bypass(path, text, added, moddir, vfs) + _webhook_superuser(path, text, added, moddir, vfs)




def _binary_fields(text, path=None):
    """Names of the Binary / Image fields this file declares, and (given its path) the rest of its module: a test
    writing b'...' into a field of the module's model slipped through (caught only by the test run)."""
    pat = re.compile(r"^\s+(\w+)\s*=\s*fields\.(?:Binary|Image)\(", re.M)
    names = set(pat.findall(text))
    from .waivers import module_root
    mod = path and module_root(path)
    for f in glob.glob(os.path.join(mod, "**", "*.py"), recursive=True) if mod else ():
        if os.sep + "tests" + os.sep not in f:
            try:
                names |= set(pat.findall(open(f, encoding="utf-8", errors="ignore").read()))
            except OSError:
                pass
    return names


# ── called outside a cron run, _commit_progress just commits, and a test may not commit: the cron-unbatched advice
# says how core's tests run such a job (patching it), else the agent wraps it in `if not test_enable` (a build did) ──
def _progress_test_hint(ix, v):
    src = getattr(ix, "src", None) if ix is not None else None
    if not src or v < 19:
        return ""
    from .verify_version_traps import _cite
    cite = _cite(src, ["addons/website_sale/tests/*.py", "addons/*/tests/*.py"], r'_commit_progress", return_value')
    return (". In its test, patch it as core does (" + cite + ": patch.object(self.env.registry['ir.cron'], "
            "'_commit_progress', return_value=float('inf'))): called outside a cron run it commits, which a test "
            "refuses; no test switch in the module") if cite else ""


if __name__ == "__main__":
    import tempfile

    def put(root, rel, text):
        os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
        open(os.path.join(root, rel), "w").write(text)
        return os.path.join(root, rel)

    def tags(found):
        return [(f[0], f[2]) for f in found]

    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "lend")
        put(mod, "static/src/dash.js", "export function fmt(n) { return String(n); }\n"
                                       "export class Dash extends Component {\n    static template = 'lend.Dash';\n}\n")
        helper = ['import { expect, test } from "@odoo/hoot";', 'import { fmt } from "../src/dash";',
                  'test("fmt", () => { expect(fmt(12)).toBe("12"); });']
        tp = put(mod, "static/tests/dash.test.js", "\n".join(helper))
        put(mod, "static/tests/tours/lend_tour.js", "registry.category('web_tour.tours').add('t', {steps: () => []});")
        assert tags(check_review(None, tp, helper, set(range(1, 4)), mod, {})) == [(2, "js-test-no-mount")]
        mounted = helper + ['test("view", async () => { await mountView({ type: "list", resModel: "x.loan" }); });']
        assert check_review(None, tp, mounted, set(range(1, 5)), mod, {}) == []
        # count-lags-job: the daily job writes 'overdue', the dashboard counts it
        put(mod, "data/cron.xml", '<record model="ir.cron"><field name="code">model._cron_overdue()</field></record>')
        loan = ["class Loan(models.Model):", "    _name = 'x.loan'", "    def _cron_overdue(self):",
                "        self._mark()", "    def _mark(self):",
                "        self.search([('state', '=', 'lent'), ('due_date', '<', today)]).write({'state': 'overdue'})",
                "    def get_count(self):", "        return self.search_count([('state', '=', 'overdue')])",
                "    def get_live(self):",
                "        return self.search_count([('state', 'in', ('lent', 'overdue')), ('due_date', '<', today)])"]
        lp = put(mod, "models/loan.py", "\n".join(loan))
        found = check_review(None, lp, loan, set(range(1, 11)), mod, {})
        assert tags(found) == [(8, "count-lags-job")] and "due_date" in found[0][3] and "_cron_overdue" in found[0][3], found
        js = ['const n = await this.orm.searchCount("x.loan", [', '    ["state", "=", "overdue"],', ']);',
              'const m = await this.orm.searchCount("x.loan", [["state", "=", "lent"]]);']
        jp = put(mod, "static/src/count.js", "\n".join(js))
        assert tags(check_review(None, jp, js, set(range(1, 5)), mod, {})) == [(1, "count-lags-job")]
        os.remove(os.path.join(mod, "data/cron.xml"))                   # no job writes it: a button does, no lag
        assert check_review(None, lp, loan, set(range(1, 11)), mod, {}) == []
        # main-company-only: the activity type set on the main company only
        put(mod, "models/res_company.py", "class C(models.Model):\n    _inherit = 'res.company'\n"
                                          "    loan_type_id = fields.Many2one('mail.activity.type')\n"
                                          "    loan_days = fields.Integer(default=14)\n")
        xml = ['<odoo noupdate="1">', '    <record id="base.main_company" model="res.company">',
               '        <field name="loan_type_id" ref="mail.mail_activity_data_call"/>',
               '        <field name="loan_days">21</field>', '        <field name="name">My Company</field>',
               '    </record>', '</odoo>']
        xp = put(mod, "data/company.xml", "\n".join(xml))
        assert tags(check_review(None, xp, xml, set(range(1, 8)), mod, {})) == [(3, "main-company-only")]
        hook = ["def post_init(env):", "    env.ref('base.main_company').write({'loan_type_id': 3, 'loan_days': 5})"]
        hp = put(mod, "hooks.py", "\n".join(hook))
        assert tags(check_review(None, hp, hook, {1, 2}, mod, {})) == [(2, "main-company-only")]
        put(mod, "models/res_company.py", "class C(models.Model):\n    _inherit = 'res.company'\n"
                                          "    loan_type_id = fields.Many2one('mail.activity.type', default=_call)\n")
        assert check_review(None, xp, xml, set(range(1, 8)), mod, {}) == []
        # domain-copied: the urgent domain in a JS constant and again in the XML action
        js = ['const URGENT = [', '    ["priority", "=", "3"],', '    ["stage", "!=", "done"],', '];',
              'const OPEN = [["stage", "!=", "done"]];']
        jp = put(mod, "static/src/systray.js", "\n".join(js))
        act = ['<odoo><record id="act" model="ir.actions.act_window">',
               """<field name="domain">[('stage', '!=', 'done'), ("priority", '=', '3')]</field>""", '</record></odoo>']
        ap = put(mod, "views/actions.xml", "\n".join(act))
        found = check_review(None, jp, js, set(range(1, 6)), mod, {})
        assert tags(found) == [(2, "domain-copied")] and "views/actions.xml:2" in found[0][3], found
        assert tags(check_review(None, ap, act, {1, 2, 3}, mod, {})) == [(2, "domain-copied")]
        assert check_review(None, jp, js, {5}, mod, {}) == []                        # one leaf only: not judged
        put(mod, "views/actions.xml", act[0] + "<field name=\"domain\">[('priority', '=', '3')]</field></record></odoo>")
        assert check_review(None, jp, js, set(range(1, 6)), mod, {}) == []
        # plan-no-leaves: holidays ignored unless compute_leaves is passed
        plan = ["def deadline(cal, now):", "    a = cal.plan_days(3, now)", "    b = cal.plan_hours(8, now, compute_leaves=True)",
                "    return cal.plan_days(3, now, True)"]
        pp = put(mod, "models/sla.py", "\n".join(plan))
        assert tags(check_review(None, pp, plan, {1, 2, 3, 4}, mod, {})) == [(2, "plan-no-leaves")]
        # wizard-view-dir: the wizard is in wizard/, its form in views/
        put(mod, "wizard/reject.py", "class R(models.TransientModel):\n    _name = 'x.reject'\n")
        wv = ['<odoo><record id="v" model="ir.ui.view">', '<field name="model">x.reject</field>', '</record>',
              '<record id="w" model="ir.ui.view">', '<field name="model">x.loan</field>', '</record></odoo>']
        wp = put(mod, "views/reject_views.xml", "\n".join(wv))
        assert tags(check_review(None, wp, wv, set(range(1, 7)), mod, {})) == [(2, "wizard-view-dir")]
        wp2 = put(mod, "wizard/reject_views.xml", "\n".join(wv))
        assert check_review(None, wp2, wv, set(range(1, 7)), mod, {}) == []
        # sudo-action-no-group: the Refund button posts a credit note as superuser, nobody checks the group
        claim = ["class Claim(models.Model):", "    _name = 'x.claim'",
                 "    def action_refund(self):", "        for c in self.sudo():",
                 "            c.env['account.move'].create({'move_type': 'out_refund'}).action_post()",
                 "    def action_repair(self):", "        self._check_manager()",
                 "        self.env['repair.order'].sudo().create({})",
                 "    def _check_manager(self):", "        if not self.env.user.has_group('x.group_manager'):",
                 "            raise AccessError('no')",
                 "    def action_note(self):", "        self.sudo().message_post(body='done')",
                 "    def action_post(self):", "        self.env['x.claim'].sudo().search([])",
                 "        return super().action_post()"]
        cp = put(mod, "models/claim.py", "\n".join(claim))
        put(mod, "views/claim_views.xml", '<form><button name="action_refund" type="object"/></form>')
        assert tags(check_review(None, cp, claim, set(range(1, 17)), mod, {})) == [(3, "sudo-action-no-group")]
        # a module group on the button is no accounting right for a posted credit note; an accounting group is
        put(mod, "views/claim_views.xml", '<form><button name="action_refund" type="object" groups="x.group_manager"/></form>')
        assert tags(check_review(None, cp, claim, set(range(1, 17)), mod, {})) == [(3, "sudo-action-no-group")]
        put(mod, "views/claim_views.xml", '<form><button name="action_refund" type="object" groups="account.group_account_invoice"/></form>')
        assert check_review(None, cp, claim, set(range(1, 17)), mod, {}) == []
        # group-user-write-own-model: every employee gets what the module's User group gets
        put(mod, "security/groups.xml", '<odoo><record id="group_claim_user" model="res.groups"/>'
                                        '<record id="group_manager" model="res.groups"/></odoo>')
        acl = ["id,name,model_id,group_id/id,operation,domain", "a1,u,x.claim,lend.group_claim_user,cru,",
               "a2,m,x.claim,lend.group_manager,crud,", "a3,all,x.claim,base.group_user,cru,\"[('company_id', 'in', company_ids)]\"",
               "a4,all,x.loan,base.group_user,cru,", "a5,m,x.loan,lend.group_manager,crud,"]
        ap = put(mod, "security/ir.access.csv", "\n".join(acl))
        found = check_review(None, ap, acl, set(range(1, 7)), mod, {})
        assert tags(found) == [(4, "group-user-write-own-model")] and "group_claim_user" in found[0][3], found
        old = ["id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink",
               "a1,u,model_x_claim,group_claim_user,1,1,1,0", "a2,all,model_x_claim,base.group_user,1,1,1,0",
               "a3,all,model_x_claim,base.group_user,1,0,0,0"]
        op = put(mod, "security/ir.model.access.csv", "\n".join(old))
        assert tags(check_review(None, op, old, {1, 2, 3, 4}, mod, {})) == [(3, "group-user-write-own-model")]
        # webhook-signature-params: the signature over request.params, which holds <int:call_id> too
        hook = ["class C(http.Controller):", "    @http.route('/x/<int:call_id>/status', type='http', auth='public')",
                "    def status(self, call_id, **post):", "        sig = request.httprequest.headers.get('X-Twilio-Signature')",
                "        if not RequestValidator(tok).validate(url, dict(request.params), sig):", "            raise Forbidden()",
                "        if not RequestValidator(tok).validate(url, post, sig):", "            raise Forbidden()",
                "        ok = RequestValidator(tok).validate(url, request.httprequest.form.to_dict(), sig)"]
        hp = put(mod, "controllers/main.py", "\n".join(hook))
        assert tags(check_review(None, hp, hook, set(range(1, 10)), mod, {})) == [
            (5, "webhook-signature-params"), (7, "webhook-signature-params")]
        flat = [h.replace("<int:call_id>/", "") for h in hook]                 # no URL argument: params = the form
        assert check_review(None, hp, flat, set(range(1, 10)), mod, {}) == []

    # a fake 20 checkout (crm: salespeople see their own leads) for the rules that read core security / xml ids
    class Ix:
        def __init__(self, src):
            self.src, self.depends, self.root_of = src, {"crm": ["base"], "base": []}, {"base": src, "crm": src}

        def q(self, sql, args=()):
            if "from classes" in sql:
                return [("crm.lead",), ("voice.call",), ("voice.call.line",), ("x.claim",)]
            return []

    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "src")
        put(src, "odoo/release.py", "version_info = (20, 0, 0, 'final', 0, '')\n")
        put(src, "addons/crm/security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
            "r1,own,crm.lead,sales_team.group_sale_salesman,cru,\"['|', ('user_id', '=', user.id), ('user_id', '=', False)]\"\n"
            "r2,all,crm.lead,sales_team.group_sale_manager,crud,\n")
        ix, mod = Ix(src), os.path.join(d, "voice")
        put(mod, "__manifest__.py", "{'name': 'Voice', 'depends': ['crm']}")
        put(mod, "models/call.py", "class Call(models.Model):\n    _name = 'voice.call'\n"
            "    lead_id = fields.Many2one('crm.lead', required=True)\n"
            "class Line(models.Model):\n    _name = 'voice.call.line'\n"
            "    call_id = fields.Many2one('voice.call', required=True)\n")
        # child-no-rule: the calls follow the lead's owner, their lines are readable by every salesperson
        acl = ["id,name,model_id,group_id/id,operation,domain",
               "a1,call,voice.call,sales_team.group_sale_salesman,cru,\"[('lead_id.user_id', '=', user.id)]\"",
               "a2,call all,voice.call,sales_team.group_sale_manager,crud,",
               "a3,line,voice.call.line,sales_team.group_sale_salesman,r,",
               "a4,line all,voice.call.line,sales_team.group_sale_manager,crud,"]
        ap = put(mod, "security/ir.access.csv", "\n".join(acl))
        found = check_review(ix, ap, acl, set(range(1, 6)), mod, {})
        assert tags(found) == [(4, "child-no-rule")] and "('call_id.lead_id.user_id'" in found[0][3], found
        acl[3] = "a3,line,voice.call.line,sales_team.group_sale_salesman,r,\"[('call_id.lead_id.user_id', '=', user.id)]\""
        put(mod, "security/ir.access.csv", "\n".join(acl))
        assert check_review(ix, ap, acl, set(range(1, 6)), mod, {}) == []
        # state-bypass: approve checks the manager group, the user group may write state itself
        put(mod, "security/groups.xml", '<odoo><record id="group_user" model="res.groups"/><record id="group_mgr" '
            'model="res.groups"><field name="implied_ids" eval="[(4, ref(\'group_user\'))]"/></record></odoo>')
        claim = ["class Claim(models.Model):", "    _name = 'x.claim'", "    state = fields.Selection([('new', 'New')])",
                 "    def action_approve(self):", "        if not self.env.user.has_group('voice.group_mgr'):",
                 "            raise AccessError('no')", "        self.write({'state': 'approved'})"]
        put(mod, "security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
            "c1,u,x.claim,group_user,cru,\nc2,m,x.claim,group_mgr,crud,\n")
        cp = put(mod, "models/claim.py", "\n".join(claim))
        assert tags(check_review(ix, cp, claim, set(range(1, 8)), mod, {})) == [(3, "state-bypass")]
        guarded = claim + ["    def write(self, vals):", "        if 'state' in vals and not self.env.user.has_group('voice.group_mgr'):",
                           "            raise UserError('use the buttons')", "        return super().write(vals)"]
        # a raise keyed on a context flag is no guard: any RPC caller sends the flag
        flagged = claim + ["    def write(self, vals):", "        if 'state' in vals and not self.env.context.get('ok'):",
                           "            raise UserError('use the buttons')", "        return super().write(vals)"]
        assert tags(check_review(ix, cp, flagged, set(range(1, 12)), mod, {})) == [(3, "state-bypass")]
        assert check_review(ix, cp, guarded, set(range(1, 12)), mod, {}) == []
        # a write() that only stamps a date when state changes guards nothing
        stamp = claim + ["    def write(self, vals):", "        if 'state' in vals:",
                         "            vals.setdefault('touched', 1)", "        return super().write(vals)"]
        assert tags(check_review(ix, cp, stamp, set(range(1, 12)), mod, {})) == [(3, "state-bypass")]
        put(mod, "security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\nc2,m,x.claim,group_mgr,crud,\n")
        assert check_review(ix, cp, claim, set(range(1, 8)), mod, {}) == []           # only the approvers write
        # write-time crashes: env.with_company, setUpClass(chart_template_ref=), hasclass('settings')
        py = ["def run(self, c):", "    env = self.env.with_company(c)", "    ok = self.env['crm.lead'].with_company(c)",
              "    act = self.env.ref('base.action_res_config_settings')",
              "    good = self.env.ref('base.res_config_setting_act_window')", "    soft = self.env.ref('base.x_y', False)"]
        pp = put(mod, "models/run.py", "\n".join(py))
        assert tags(check_review(ix, pp, py, set(range(1, 7)), mod, {})) == [(2, "env-with-company")]
        # binary-b64: on 20 a Binary field is raw bytes; b64decode of another value is fine
        bpy = ["class K(models.Model):", "    _name = 'k.k'", "    file = fields.Binary()",
               "    def read_it(self):", "        return base64.b64decode(self.file)",
               "    def other(self):", "        return base64.b64decode(self.token_b64)"]
        bp = put(mod, "models/k.py", "\n".join(bpy))
        assert tags(check_review(ix, bp, bpy, set(range(1, 8)), mod, {})) == [(5, "binary-b64")]
        # binary-bytes: bytes (a b'' literal, b64encode without .decode()) into a Binary field raise on 20
        wpy = bpy[:4] + ["        self.file = base64.b64encode(data)", "        self.write({'file': b'raw'})",
                         "        self.file = base64.b64encode(data).decode()", "        self.file = BinaryBytes(data)",
                         "        self.token = base64.b64encode(data)"]
        wp = put(mod, "models/w.py", "\n".join(wpy))
        assert tags(check_review(ix, wp, wpy, set(range(1, 10)), mod, {})) == [(5, "binary-bytes"), (6, "binary-bytes")], \
            tags(check_review(ix, wp, wpy, set(range(1, 10)), mod, {}))
        # ... also in a test file, the field declared in the module's model (models/k.py above)
        twp = ["    def test_a(self):", "        self.env['k.k'].create({'file': b'raw'})"]
        assert tags(check_review(ix, put(mod, "tests/test_w.py", "\n".join(twp)), twp, {1, 2}, mod, {})) == [(2, "binary-bytes")]
        # ... but not into `raw`, which 20 takes as bytes (ir.attachment.raw in core's own tests)
        rpy = ["class R(models.Model):", "    _name = 'r.r'", "    raw = fields.Binary()", "    def go(self):",
               "        self.write({'raw': b'x'})", "        self.raw = b'y'"]
        assert check_review(ix, put(mod, "models/r.py", "\n".join(rpy)), rpy, set(range(1, 7)), mod, {}) == []
        tst = ["class T(AccountTestInvoicingCommon):", "    @classmethod", "    def setUpClass(cls, chart_template_ref=None):",
               "        super().setUpClass(chart_template_ref=chart_template_ref)"]
        tp = put(mod, "tests/test_x.py", "\n".join(tst))
        assert tags(check_review(ix, tp, tst, {1, 2, 3, 4}, mod, {})) == [(4, "chart-template-ref")]
        view = ['<odoo><record id="v" model="ir.ui.view"><field name="model">res.config.settings</field>',
                '<field name="inherit_id" ref="base.res_config_settings_view_form"/><field name="arch" type="xml">',
                """<xpath expr="//div[hasclass('settings')]" position="inside"/>""",
                """<xpath expr="//app[@name='voice']" position="inside"/>""",
                '</field></record><menuitem id="m" action="base.action_res_config_settings"/></odoo>']
        vp = put(mod, "views/settings.xml", "\n".join(view))
        got = tags(check_review(ix, vp, view, set(range(1, 6)), mod, {}))
        assert got == [(3, "settings-hasclass")], got
        put(src, "odoo/release.py", "version_info = (16, 0, 0, 'final', 0, '')\n")      # 16: div.settings existed
        assert tags(check_review(ix, vp, view, {3}, mod, {})) == [] and tags(check_review(ix, tp, tst, {4}, mod, {})) == []
        # webhook-superuser: the public webhook takes sudo(), the call schedules the follow-up with no user_id
        put(mod, "controllers/main.py", "class W(http.Controller):\n"
            "    @http.route('/x/hook/<int:call_id>', type='http', auth='public', csrf=False)\n"
            "    def hook(self, call_id, **post):\n        call = self._get_call(call_id)\n        call._done(post)\n"
            "    def _get_call(self, call_id):\n        return request.env['x.call'].sudo().browse(call_id)\n")
        done = ["class Call(models.Model):", "    _name = 'x.call'", "    def _done(self, post):", "        self._follow()",
                "        self.lead_id.activity_schedule('mail.mail_activity_data_call', user_id=self.lead_id.user_id.id)",
                "    def _follow(self):", "        self.lead_id.activity_schedule('mail.mail_activity_data_call')",
                "        self.env['calendar.event'].create({'name': 'Demo', 'start': now})",
                "        self.lead_id.activity_schedule('mail.mail_activity_data_todo', activity_user_id_fname='user_id')",
                "    def action_retry(self):", "        self.lead_id.activity_schedule('mail.mail_activity_data_todo')"]
        dp = put(mod, "models/call.py", "\n".join(done))
        assert tags(check_review(None, dp, done, set(range(1, 12)), mod, {})) == [
            (7, "webhook-superuser"), (8, "webhook-superuser")]           # action_retry: a button, the user's own
        put(mod, "controllers/main.py", "class W(http.Controller):\n"
            "    @http.route('/x/hook/<int:call_id>', type='http', auth='user')\n"
            "    def hook(self, call_id, **post):\n        request.env['x.call'].sudo().browse(call_id)._done(post)\n")
        assert check_review(None, dp, done, set(range(1, 12)), mod, {}) == []      # a logged-in route: not a webhook
        # ── sudo-action-no-group on credit notes, writable-override-flag, cron-unbatched (a warranty module) ──
        wc = os.path.join(d, "wc")
        put(wc, "security/ir.access.csv", "id,name,model_id,group_id/id,operation,domain\n"
                                          "a1,u,wc.claim,wc.group_user,cru,\na2,m,wc.claim,wc.group_manager,crud,\n")
        put(wc, "views/claim_views.xml", '<odoo><record id="f" model="ir.ui.view"><field name="model">wc.claim</field>'
                                         '<field name="arch" type="xml"><form>\n'
                                         '<field name="under_warranty" readonly="state != \'new\'"/>\n'
                                         '<field name="is_free" groups="wc.group_manager"/>\n</form></field></record>\n'
                                         '<record id="cron" model="ir.cron"><field name="code">model._cron_sla()</field>'
                                         '</record></odoo>')
        wcl = ["class Claim(models.Model):", "    _name = 'wc.claim'",
               "    under_warranty = fields.Boolean(compute='_c', store=True, readonly=False)",
               "    is_free = fields.Boolean()", "    skip_check = fields.Boolean(compute='_c', store=True)",
               "    def action_refund(self):",                                                  # 6
               "        if not self.env.user.has_group('wc.group_user'):", "            raise AccessError('no')",
               "        self.invoice_id.sudo()._reverse_moves([{}], cancel=True)",
               "    def action_credit(self):",                                                  # 10
               "        if not self.env.user.has_group('account.group_account_invoice'):", "            raise AccessError('no')",
               "        self.env['account.move.reversal'].sudo().create({}).refund_moves()",
               "    def action_repair(self):",                                                  # 14
               "        if not self.env.user.has_group('wc.group_user'):", "            raise AccessError('no')",
               "        self.env['repair.order'].sudo().create({})",
               "    def _cron_sla(self):",                                                      # 18
               "        claims = self.search([('state', '=', 'new')])",
               "        for claim in claims:", "            claim._remind()",
               "    def _remind(self):", "        self.message_post(body='late')"]
        wp = put(wc, "models/claim.py", "\n".join(wcl))
        assert tags(check_review(None, wp, wcl, set(range(1, 24)), wc, {})) == [
            (3, "writable-override-flag"), (4, "writable-override-flag"), (19, "cron-unbatched"),
            (6, "sudo-action-no-group")], \
            check_review(None, wp, wcl, set(range(1, 24)), wc, {})
        vp = os.path.join(wc, "views/claim_views.xml")
        view = open(vp).read().splitlines()
        assert tags(check_review(None, vp, view, set(range(1, 6)), wc, {})) == [(2, "writable-override-flag")]
        # write() checks the manager before the flag changes; the job takes a batch: both decided
        safe = wcl[:18] + ["        claims = self.search([('state', '=', 'new')], limit=100)"] + wcl[19:] + [
            "    def write(self, vals):", "        if 'under_warranty' in vals and not self.env.user.has_group('wc.group_manager'):",
            "            raise AccessError('no')"]
        assert tags(check_review(None, wp, safe, set(range(1, 27)), wc, {wp: safe})) == [
            (4, "writable-override-flag"), (6, "sudo-action-no-group")]               # is_free: RPC still writes it
    print("ok")


