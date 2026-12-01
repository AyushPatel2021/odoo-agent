"""`test`: run the module's OWN tests on the project's database (like `try`), failures with file:line.

  odoo-agent test [module_dir] [--budget seconds] [--changed a.py,static/src/x.js]
    Python tests: -i <module> --test-enable --test-tags /<module> (HttpCase url_open tests included).
    Browser tests only when needed: tours (start_tour / browser_js) only when a changed file is under static/
    or views/ or is the tour test itself; Hoot JS tests (static/tests/**/*.test.js) only when static/ changed.
    Changed files: --changed, else git (uncommitted + untracked), else every file (a new module).
    Budget: 300 s, 600 s when Hoot tests run (the first run builds the JS test bundles).
    --js: only the Hoot JS tests, with the module installed (seconds after the first call; upgraded again
    when a file outside static/ changes), for the edit-and-rerun loop on JS.
    --test Class.method | Class | test_method: only that test (tags /<module>:Class.method), while debugging it.
    --browser always|never (card rule browser_tests: ask | always | never):
    tours run only by that rule, unset = a QUESTION is returned. Python and Hoot tests are the fast default.
    A backend-only module never starts a browser; a skipped browser test is always named with the reason.
"""
import contextlib
import glob
import io
import json
import os
import re
import shutil
import subprocess
import time

from . import cmd_try, history, project

SUMMARY = re.compile(r"(\d+) failed, (\d+) error\(s\) of (\d+) tests")
CLASS = re.compile(r"^class (\w+)\(", re.M)
BLOCKS = cmd_try.BLOCKS     # problem line -> the whole failure it sums up (traceback / Hoot message): say, repeat_note


def test_files(moddir):
    """-> (test files, {tour class: file}, test files tests/__init__.py does not import)."""
    files = sorted(f for f in glob.glob(os.path.join(moddir, "tests", "*.py")) if not f.endswith("__init__.py"))
    tours, init = {}, ""
    try:
        init = open(os.path.join(moddir, "tests", "__init__.py"), encoding="utf-8", errors="ignore").read()
    except OSError:
        pass
    for f in files:
        text = open(f, encoding="utf-8", errors="ignore").read()
        heads = list(CLASS.finditer(text))
        for i, m in enumerate(heads):
            body = text[m.start():heads[i + 1].start() if i + 1 < len(heads) else len(text)]
            if re.search(r"\b(start_tour|browser_js)\(", body):
                tours[m.group(1)] = f
    stem = lambda f: os.path.basename(f)[:-3]  # noqa: E731
    lost = [f for f in files if stem(f).startswith("test") and not re.search(rf"\b{stem(f)}\b", init)]
    return files, tours, lost


def changed_files(moddir, arg):
    """Module-relative paths, or None when unknown (no git): then everything counts as changed."""
    if arg:
        return [os.path.relpath(os.path.abspath(p), moddir) if os.path.isabs(p) or os.path.exists(p) else p
                for p in arg.split(",") if p]
    git = history.git_cmd(moddir)
    a = subprocess.run(git + ["diff", "--name-only", "--relative", "HEAD", "--", "."], capture_output=True, text=True)
    b = subprocess.run(git + ["ls-files", "-o", "--exclude-standard"], capture_output=True, text=True)
    if a.returncode or b.returncode:
        return None
    return (a.stdout + b.stdout).split()


def tour_browser(py):
    """Odoo's tour runner needs Chrome on PATH and websocket-client in Odoo's python -> None or why not."""
    if not any(shutil.which(b) for b in ("google-chrome", "chromium", "chromium-browser", "google-chrome-stable")):
        return "no Chrome on PATH (google-chrome / chromium)"
    if subprocess.run([py, "-c", "import websocket"], capture_output=True).returncode:
        return f"websocket-client is not installed in {py}"
    return None


def hoot_browser(py):
    """Hoot runs in Odoo's own browser test tool: the same needs as a tour."""
    return tour_browser(py)


def _tax_hint(why):
    """'AssertionError: 1150.0 != 1000.0' is often the company's default
    sale tax on the test's invoice line, not a wrong formula. Say so when two amounts differ by a usual tax rate."""
    m = re.search(r"AssertionError: (-?[\d.]+) != (-?[\d.]+)", why)
    try:
        a, b = (float(m.group(1)), float(m.group(2))) if m else (0, 0)
    except ValueError:
        return why
    lo, hi = sorted((abs(a), abs(b)))
    if lo and any(abs(hi / lo - r) < 0.0005 for r in (1.05, 1.06, 1.07, 1.08, 1.1, 1.12, 1.15, 1.16, 1.18, 1.19, 1.2, 1.21, 1.25)):
        return why + (f" ({hi:g} = {lo:g} + {round((hi / lo - 1) * 100)}%: the company's default sale tax is probably on "
                      "the test's invoice line; set tax_ids on the line, or compare with amount_untaxed / price_subtotal)")
    return why


def _setup_hint(why, text, moddir):
    """Test-setup facts that cost builds 5 to 15 minutes of reruns, said when the failure matches (checked in 17-20
    source): accountant's in_payment state, setup_other_company's payment methods, the database's public holidays."""
    raised = (re.findall(r"^AssertionError: .*", text, re.M) or [""])[-1]
    tests = "".join(open(f, encoding="utf-8", errors="ignore").read() for f in glob.glob(os.path.join(moddir, "tests", "*.py")))
    if "in_payment" in raised and "paid" in raised.replace("in_payment", ""):
        return why + (" (with the Accountant app installed a registered payment leaves the invoice in_payment until a "
                      "bank statement line matches it: assert payment_state in ('in_payment', 'paid'))")
    if "setup_other_company" in tests and re.search(r"residual|payment_state|not_paid|in_payment|'paid'", raised):
        return why + (" (setup_other_company() leaves its bank journal's payment method lines without payment_account_id: "
                      "a payment there gets no journal entry and the invoice keeps its residual. Set payment_account_id "
                      "to that company's outstanding account, as setUpClass does for company 1 in account/tests/common.py)")
    # a payment registered in a test and a figure that stays 0: the payment made no journal entry (a bank journal
    # whose payment method line has no outstanding account, usual with the Accountant app), so nothing reconciles;
    # one build spent 2.5 min and three debug runs before the hint came
    if "account.payment.register" in tests and re.search(r"AssertionError: (?:0(?:\.0+)? != |\S+ != 0(?:\.0+)?\b)", raised) \
            and "setup_other_company" not in tests:
        return why + (" (if it reads a payment: a registered payment gets no journal entry when the bank journal's "
                      "payment method line has no payment_account_id (outstanding account), usual with the Accountant "
                      "app; then nothing reconciles. Check payment.move_id; set payment_account_id on "
                      "journal.inbound_payment_method_line_ids in setUp, as account/tests/common.py does)")
    code = "".join(open(f, encoding="utf-8", errors="ignore").read() for f in glob.glob(os.path.join(moddir, "**", "*.py"), recursive=True)
                   if f"{os.sep}tests{os.sep}" not in f)
    if "compute_leaves=True" in code and re.search(r"datetime\(\d|date\(\d|\d{4}-\d\d-\d\d", raised):
        return why + (" (compute_leaves=True counts the test database's public holidays (resource.calendar.leaves with "
                      "no resource): one may fall in the span. Delete them in setUp, or pick dates and assert around them)")
    return why


def why_of(text, moddir):
    """cmd_try.explain + two gaps of test logs: a psycopg error has no 'Error' in its name
    (NotNullViolation: the reason is the 'DETAIL: Failing row' line), and a SyntaxError's own frame has no
    ', in' (the place would read as tests/__init__.py, the importer, not the broken line)."""
    msg, _sep, at = cmd_try.explain(text, moddir).partition("  at ")
    exc = re.findall(r"^((?:\w+\.)+\w+): (.+)$", text, re.M)
    if exc and not cmd_try.EXC.search(text):
        msg = f"{exc[-1][0].rsplit('.', 1)[-1]}: {exc[-1][1]}"[:300]
    bad = re.findall(r'File "([^"]+)", line (\d+)$', text, re.M)
    if msg.startswith(("SyntaxError", "IndentationError")) and bad and bad[-1][0].startswith(moddir + os.sep):
        at = f"{os.path.relpath(bad[-1][0], os.path.dirname(moddir))}:{bad[-1][1]}"
    # a template error names its template and element (QWebError: Template / Element lines): "SyntaxError at
    # ir_qweb.py:891 (not in your module)" alone cost a build 113 s to find a t-call title
    tpl = re.search(r"^\s*Template: (\S+)", text, re.M)
    elem = re.search(r"^\s*Element: (.+)$", text, re.M)
    if tpl:
        at = f"template {tpl.group(1)}" + (f", element {elem.group(1).strip()[:120]}" if elem else "")
    return msg + (f"  at {at}" if at else "")


def parse(log, moddir):
    """-> (failed, errors, run, [finding]) from an --test-enable log."""
    found = SUMMARY.findall(log)
    failed, errors, ran = (sum(int(x[i]) for x in found) for i in range(3))
    out, segment, texts = [], [], {}
    for lvl, _lg, text in cmd_try.records(log):
        msg = text.split(": ", 1)[-1]
        if msg.startswith("Starting ") and " ..." in msg.splitlines()[0]:
            segment = []                                   # a new test: server errors belong to it
        elif lvl in ("ERROR", "CRITICAL") and re.match(r"(FAIL|ERROR): ", msg):
            kind, name = msg.split(": ", 1)[0], msg.split(": ", 1)[1].splitlines()[0]
            why = _setup_hint(why_of(text, moddir), text, moddir)
            server = [t for t in segment if f"{os.sep}tests{os.sep}" not in "".join(re.findall(r'File "([^"]+)"', t))]
            if server:
                why += f"; server side: {why_of(server[-1], moddir)}"
            # "0 failed, 1 error(s) of 0 tests": a broken fixture stops every test of its class (module) unseen
            fix = re.match(r"((?:setUp|tearDown)(?:Class|Module)) \(([\w.]+)\)", name.strip())
            out.append((why, f"{kind} {fix[1]} of {fix[2].rsplit('.', 1)[-1]} (none of its tests ran)" if fix
                        else f"{kind} {name.strip()}"))
            texts.setdefault(why, text)
        elif lvl == "CRITICAL" and "Failed to initialize database" in text:
            # the module is committed as installed BEFORE its tests are imported: a test file that does not import
            # (ImportError, SyntaxError) crashes the run with the module installed, and no summary line at all
            mine, why = os.path.join(moddir, "tests") + os.sep in text, why_of(text, moddir)
            if "not in your module" in why:                # e.g. a depends missing from the addons path: the core frame
                why = why.partition("  at ")[0]            # that raised it is no lead
            out.append((why, "a test file did not import, none of the module's tests ran" if mine
                        else "the module did not load, no test ran"))
            texts.setdefault(why, text)
        elif lvl in ("ERROR", "CRITICAL") and "Traceback" in text:
            segment.append(text)
    if errors and not ran and not out:
        out.append(("Odoo named no failing test (a setUpModule, or a test module that did not import)",
                    f"{errors} error(s) before any test ran"))
    groups = {}                                            # one line per cause: 3 tests, same broken line
    for why, test in out:
        groups.setdefault(_tax_hint(why), []).append(test)
        texts.setdefault(_tax_hint(why), texts.get(why, ""))
    lines = {f"{t[0]}: {why}" if len(t) == 1 else f"{len(t)} tests ({', '.join(t)}): {why}": why for why, t in groups.items()}
    BLOCKS.update({line: texts[why] for line, why in lines.items() if texts.get(why)})
    return failed, errors, ran, list(lines)


def run_hoot(sb, mod):
    """Hoot tests in Odoo's own browser test tool on the run's database (the ui engine: one browser, rolled back, closed)."""
    from . import cmd_ui
    card = ({"path": sb.moddir, "db": sb.db, "addons": sb.paths, "python": sb.py,
             "ui_login": (sb.card[0].get("ui_login") if getattr(sb, "own_db", False) and sb.card else "") or "admin"}, None, "")
    try:
        res = cmd_ui.call(card, "hoot", {"module": mod, "timeout": int(max(30, sb.left() - 60))}, db=sb.db,
                          timeout=int(max(60, sb.left())))
    except SystemExit as e:
        return [f"hoot: {e}"], []
    finally:
        cmd_ui.stop(sb.db)
    if res.get("error"):
        return [f"hoot: {res['error'][:400]}"], []
    return hoot_report(res, mod)


def _plain(line):
    """A console line without Hoot's %c styling and the CSS arguments that fill it (color:#714b67;font-weight:bold)."""
    return re.sub(r" *color:#[0-9a-fA-F]+(;[\w-]+:[\w-]+)* *", " ", line.replace("%c", "")).strip()


def _stack_top(text, msg):
    """The first frame outside Hoot / the libs under the console line that carries msg (where the error was thrown)."""
    at = text.find(msg[:80])
    for ln in text[at:].splitlines()[1:12] if at >= 0 else []:
        # Hoot, the libs and the mock server (web.assets_unit_tests_setup) are never the cause
        if re.match(r"\s+at ", ln) and not re.search(r"/static/lib/|/hoot|_setup\b", ln):
            return ln.strip()
    return ""


def hoot_report(res, mod=None):
    """The runner's console (the engine's hoot answer) -> one problem per failed Hoot test (name: the failed
    assertions, the error thrown and where) and the pass/fail counts. With mod, a failure also writes the whole
    console to a report file: the lines kept here are capped."""
    h = res.get("hoot") or res
    console = [_plain(c) for c in res.get("console", [])]
    text = "\n".join(console)
    why = dict(re.findall(r'HootError: test "([^"]+)" (.+)', text))
    fails = {}
    # one console message per failed test: its body ends with the message, not at the next console line
    for full, body in (m.groups() for c in console for m in [re.search(r'\[HOOT\] Test "([^"]+)" failed:(.*)', c, re.S)] if m):
        # Hoot's own lines: "N. [label] message", "> Received: x" details, then the thrown error after "Error during
        # test:". "[errors] 1 unverified error(s)" alone says nothing: the error text under it is the cause
        keep, errs = [], False
        for ln in (x.strip() for x in body.splitlines()):
            if re.match(r"Errors? during test:", ln):
                errs = True
            elif ln and (errs or re.match(r"\d+(\.\d+)*\. |> ", ln)):
                keep.append(ln)
                top = _stack_top(text, ln) if errs else ""
                if top and top not in keep:
                    keep.append(top)
        reason = " | ".join(keep)
        fails[full] = why.get(full.rsplit("/", 1)[-1]) or (reason[:600] + " ..." if len(reason) > 600 else reason)
        BLOCKS[f"hoot FAIL {full}: {fails[full]}"] = body.strip()
    counts = re.findall(r"passed: (\d+) / failed: (\d+)", text)
    head = f"{h.get('result') or res.get('verdict', 'FAIL')}" + (f": {counts[-1][0]} passed, {counts[-1][1]} failed" if counts else "")
    issues = [i for i in res.get("issues", []) if not i.startswith("warning:")]     # e.g. fonts still loading
    probs = [f"hoot FAIL {name}: {reason}" for name, reason in fails.items()]
    if not res.get("ok") and not probs:
        probs = [f"hoot {head}"] + issues[:3]
    notes = [f"Hoot JS tests: {head} ({h.get('seconds', '?')} s)"]
    if mod and not res.get("ok") and res.get("console"):
        from .disk_cache import BASE
        path = os.path.join(__import__("odoo_agent.disk_cache", fromlist=["x"]).readable("reports"), f"hoot_{mod}_{time.strftime('%Y%m%d-%H%M%S')}_{os.getpid()}.txt")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w").write(text + "\n")
            notes.append(f"browser console of the Hoot run, every line: {path}")
        except OSError:
            pass
    if mod and not res.get("ok"):
        notes.append(f"rerun only the JS tests after a JS edit (seconds, {mod} stays installed): "
                     "odoo-agent test <module dir> --js (MCP: odoo_test js=true)")
    return probs, notes


def run(args):
    rest, budget, opts = cmd_try.options(args)
    moddir = cmd_try.module_dir(rest[0] if rest else None)
    mod = os.path.basename(moddir)
    files, tours, lost = test_files(moddir)
    hoots = glob.glob(os.path.join(moddir, "static", "tests", "**", "*.test.js"), recursive=True)
    changed = changed_files(moddir, args[args.index("--changed") + 1] if "--changed" in args else "")
    if "--js" in args:
        card = project.find_card(moddir) or project.find_card(os.getcwd())
        if cmd_try.rule(card, "browser_tests", opts["browser"], ("always", "never")) == "never":
            print(f"test {mod} --js: not run: this project's rule is browser_tests: never (no browser tests)")
            return 0
        if not hoots:
            print(f"test {mod} --js: no Hoot JS tests (static/tests/**/*.test.js). Nothing ran")
            return 0
        return js_only(moddir, budget, opts)
    if not files and not hoots:
        from .project import tests_off
        print(f"test {mod}: no tests (no {mod}/tests/*.py, no static/tests/*.test.js). Nothing ran"
              + (" (the user asked for no tests: none are needed)." if tests_off(moddir) else
                 ": write a TransactionCase for the business logic, then call this again."))
        return 0
    probs = [f"{os.path.relpath(f, os.path.dirname(moddir))} is not imported in tests/__init__.py: its tests never run"
             for f in lost]
    notes, tags = [], [f"/{mod}"]
    # --test Class.method / Class / test_method: one test, seconds instead of the whole module (a build ran 13 full
    # runs to debug one test)
    one = args[args.index("--test") + 1] if "--test" in args[:-1] else ""
    if one:
        tags = [f"/{mod}:{one}" if one[:1].isupper() else f"/{mod}.{one}"]
        notes.append(f"not the whole module: only {one} ran (--test); run without it before you finish")
    touch = lambda *pre: changed is None or any(c.startswith(pre) for c in changed)  # noqa: E731
    # --browser always on the command line runs the tours whatever changed (a test just saved by `ui save-test`)
    ui = tours and (opts["browser"] == "always" or touch("static/", "views/")
                    or any(os.path.relpath(f, moddir) in changed for f in tours.values()))
    card = project.find_card(moddir) or project.find_card(os.getcwd())
    on_card, question = cmd_try.db_choice(card, moddir, opts)
    browser = cmd_try.rule(card, "browser_tests", opts["browser"], ("always", "never"))
    if browser and opts["remember"] and opts["browser"]:
        cmd_try.remember(card, "browser_tests", browser)
    asks = [question] if question else []
    if ui and not browser:
        asks.append(f"This change touches the UI: run the browser tour tests ({', '.join(sorted(tours))}, about "
                    f"{len(tours)} min) or only the fast Python + JS unit (Hoot) tests? Always / never in this project? "
                    "-> --browser always|never")
    if asks:
        print(cmd_try.QUESTION + "".join(f"\n  {a}" for a in asks))
        return 3
    sb = cmd_try.Sandbox(moddir, budget, "test", on_card)
    if tours:
        why = None if ui else "no changed file under static/ or views/, nor a tour test"
        why = why or ("browser_tests: never (project rule)" if browser == "never" else None) or tour_browser(sb.py)
        if why:
            tags += [f"-/{mod}:{c}" for c in tours]
            notes.append(f"browser tests skipped ({', '.join(sorted(tours))}): {why}")
    run_js = hoots and browser != "never" and (opts["browser"] == "always" or touch("static/"))
    if hoots and browser == "never":
        notes.append(f"browser tests skipped ({len(hoots)} Hoot JS test files): browser_tests: never (project rule)")
    elif hoots and not run_js:
        notes.append(f"browser tests skipped ({len(hoots)} Hoot JS test files): no changed file under static/")
    elif run_js and hoot_browser(sb.py):
        notes.append(f"browser tests skipped ({len(hoots)} Hoot JS test files): {hoot_browser(sb.py)}")
        run_js = False
    seen = same_as_last(sb, moddir, tags, run_js)
    if seen:                                          # nothing in the module changed since the last test call
        print(seen[0])
        return seen[1]
    if run_js and "--budget" not in args:          # a fresh copy builds the JS test bundles first: minutes
        sb.deadline = sb.start + 600
    green = _green(sb, moddir)
    only = green.narrow() if not run_js and not one else None     # only test files changed since the last green run: those run
    if only:
        notes.append(f"only the changed test files ran ({', '.join(only[0])}): no other file of the module changed "
                     f"since the full green run at {green.at}, so the other tests' result stands")
    run_tags = only[1] + [t for t in tags if t.startswith("-")] if only else tags
    with sb:
        _ok, install_probs, log = cmd_try.install(sb, ["--test-enable", f"--test-tags={','.join(run_tags)}",
                                                      f"--http-port={cmd_try.free_port()}", "--gevent-port=0",
                                                      "--log-level=info"], "tests")
        state = cmd_try.live.psql(sb.db, f"select state from ir_module_module where name = '{mod}'")
        ok = state == "installed"
        failed, errors, ran, found = parse(log, moddir)
        timed = [p for p in install_probs if p.startswith("did not finish")]
        probs += found + timed
        if not timed and not ran and not ok:
            # not the crash parse() already reported (same reason or same place: why_of words some reasons better)
            bad = [p for p in install_probs if not p.startswith("warning:")
                   and not any(x and x in f for x in p.partition("  at ")[::2] for f in found)]
            probs += ["install: " + p for p in bad]
            if not bad and not found:              # 'installable': False: odoo-bin skips it without a word, rc 0
                probs.append(f"{mod} is not installed after the run (state: {state or 'not in the module list'}) and "
                             "Odoo logged no error, so no test ran: check 'installable' and 'depends' in __manifest__.py")
        elif not timed and files:
            # the narrowed run in the same line: "13 tests ran" after 17 read as 4 lost tests (the reason sat in
            # another note the summary did not show)
            notes.append(f"{ran} Python tests ran: {failed} failed, {errors} errors"
                         + (f" (only the changed test files: {', '.join(only[0])})" if only else "") if ran else
                         "0 Python tests ran: the problem above stopped them before the first test" if errors or found else
                         "0 Python tests ran: are the classes TransactionCase / HttpCase and imported in tests/__init__.py?")
        if ok and sb.left() > 40 and not one:
            # not on a single-test debug run (40 to 84 s each): the full run before the finish lints once
            p, n = lint_once(sb, moddir)
            probs, notes = probs + p, notes + n
        if run_js and ok and sb.left() > 45:
            p, n = run_hoot(sb, mod)
            probs, notes = probs + p, notes + n
        elif run_js:
            notes.append("browser tests skipped (Hoot): " + ("the module did not install" if not ok else "budget used up"))
    if not one:                                       # one test passing says nothing of the others
        green.record(ok and ran and not failed and not errors and not probs, only)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cmd_try.say("test", sb, probs, notes)
        repeat_note(moddir, probs)
    print(buf.getvalue(), end="")
    if ok and not any(p.startswith("did not finish") for p in probs):
        remember_result(sb, moddir, tags, run_js, buf.getvalue(), rc)
    return rc


# ── Odoo's own lint on the module (version rules Odoo maintains: legacy icons, manifests, security files, routes,
# override signatures). About 5 s on the run's database; only findings in this module's files are reported ──
# real class names (17 to 20); a class a version lacks (TestIcons, TestSecurityFiles before 20) just matches nothing
LINT_TAGS = ",".join(f"/test_lint:{c}" for c in ("TestIcons", "ManifestLinter", "TestSecurityFiles", "RoutesLinter",
                                                  "TestDunderinit", "TestLintOverrideSignatures"))


# the lint can take half of a test call; about half of that is these two classes, which scan all ~200 installed
# modules. They read only method signatures and icon markup: once a full lint passed, they rerun only when those change
HEAVY_LINT = ("TestIcons", "TestLintOverrideSignatures")


def _heavy_key(src, moddir):
    import hashlib
    from .disk_cache import checkout_key
    lines = []
    for root, dirs, fs in os.walk(moddir):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git", "tests")]
        for f in sorted(fs):
            if f.endswith((".py", ".xml")):
                text = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                lines += [ln.strip() for ln in text.splitlines()
                          if (f.endswith(".py") and re.match(r"\s*(def |class |_inherit|_name)", ln))
                          or (f.endswith(".xml") and re.search(r"\bfa\b|fa-|icon|oi-", ln))]
    ck = checkout_key(src)
    return hashlib.sha1(repr((ck, os.path.realpath(moddir), lines)).encode()).hexdigest() if ck else None


def _kept_manifest_key(moddir, reason):
    """ManifestLinter's "Setting manifest key X to the default manifest value" (odoo20 test_lint/tests/test_manifests.py)
    for a key the committed manifest of an EXISTING module already had: the user's own manifest, not this change."""
    m = re.search(r"Setting manifest key (\w+) to the default", reason)
    if not m:
        return None
    from .verify_module import is_new_module
    man = os.path.join(moddir, "__manifest__.py")
    old = subprocess.run([*history.git_cmd(moddir), "show", "HEAD:./__manifest__.py"], capture_output=True, text=True)
    if is_new_module(moddir) or old.returncode or not os.path.exists(man) or not re.search(rf"[\'\"]{m.group(1)}[\'\"]\s*:", old.stdout):
        return None
    return m.group(1)


OCA_KEYS = {"maintainers", "development_status"}


def run_odoo_lint(sb, moddir, light=False):
    from .project import is_oca
    if not os.path.isdir(os.path.join(sb.src, "odoo", "addons", "test_lint")):
        return [], []
    if cmd_try.live.psql(sb.db, "select state from ir_module_module where name = 'test_lint'") != "installed":
        sb.odoo(["-i", "test_lint", "--stop-after-init", "--no-http", "--log-level=error"], "lint_install")
    # 17/18 start the http server in test mode even with --no-http: a free port, not a busy 8069
    tags = ",".join(t for t in LINT_TAGS.split(",") if not (light and t.split(":")[-1] in HEAVY_LINT))
    _rc, log, _t = sb.odoo(["--test-enable", f"--test-tags={tags}", "--stop-after-init", "--no-http",
                            f"--http-port={cmd_try.free_port()}", "--gevent-port=0", "--log-level=test"], "lint")
    if not parse(log, moddir)[2]:     # 17 to 19 test_lint imports astroid (not in Odoo's requirements): nothing ran
        why = next((m.group(0) for m in cmd_try.EXC.finditer(log) if "Warning" not in m.group(0).split(":")[0]),
                   "no lint test ran")
        return [], [f"Odoo's own lint skipped: {why[:200]}"]
    probs, kept = [], []
    for lvl, _lg, text in cmd_try.records(log):
        # \b: the lint of ver_t must not report its sibling ver_tp (ManifestLinter checks every module on the path)
        if lvl in ("ERROR", "CRITICAL") and "FAIL" in text and re.search(rf"\b{re.escape(os.path.basename(moddir.rstrip('/')))}\b", text):
            # the whole assertion: a set diff puts the offending key on the lines after "AssertionError: Items in..."
            # TestLintOverrideSignatures raises TypeError (20): take whatever exception ends the traceback
            exc = list(re.finditer(r"^\w+(?:Error|Exception): ", text, re.M))
            reason = " ".join(text[exc[-1].end():].split()) if exc else ""
            # _test_manifest_license is Odoo's rule for ITS OWN modules (community LGPL-3, enterprise OEEL-1,
            # test_lint/tests/test_manifests.py); a partner or company module may use any license Odoo accepts (OPL-1, Other proprietary ...): not a problem here
            if "should be licensed under" in reason:
                continue
            # OCA manifest keys (maintainers, development_status) are OCA's own: its tooling needs them
            if "Unknown manifest keys" in reason and is_oca(moddir):
                keys = set(re.findall(r"'(\w+)'", reason.split("Unknown manifest keys")[0])) or \
                    set(re.findall(r"'(\w+)'", reason)) - {os.path.basename(moddir.rstrip("/"))}
                if keys and keys <= OCA_KEYS:
                    continue
            key = _kept_manifest_key(moddir, reason)
            if key:                                         # the user's manifest as it was: not this change's to tidy
                kept.append(key)
                continue
            where = re.search(r"file='([^']+)'", text)
            probs.append("Odoo's own lint: " + (os.path.relpath(where.group(1), os.path.dirname(moddir)) + ": " if where else "")
                         + reason[:400])
    tests = os.path.join(sb.src, "odoo", "addons", "test_lint", "tests")
    have = " ".join(open(os.path.join(tests, f), errors="ignore").read() for f in os.listdir(tests) if f.endswith(".py"))
    ran = [t.split(":")[1] for t in tags.split(",") if re.search(rf"^class {t.split(':')[1]}\b", have, re.M)]
    notes = [f"Odoo's own lint ran ({', '.join(ran)})"]
    if kept:
        notes.append(f"Odoo's own lint: manifest key(s) {', '.join(sorted(set(kept)))} only repeat the default value, but "
                     "the module's committed manifest already had them: not from this change, leave them unless the user asks")
    return list(dict.fromkeys(probs)), notes


# ── speed: the lint costs about 40 s on Odoo 20 and runs after EVERY odoo_test, and an agent calls odoo_test many
# times while it fixes its tests: run it again only when the module's code changed ──
def lint_key(src, moddir, tests=False):
    """The checkout + every module file outside tests/ (path, mtime, size): the test loop edits only tests/.
    tests=True: the tests count too (the key of a whole test result)."""
    import hashlib
    from .disk_cache import checkout_key
    files = []
    for root, dirs, fs in os.walk(moddir):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git") + (() if tests else ("tests",))]
        for f in fs:
            st = os.stat(os.path.join(root, f))
            files.append((os.path.relpath(os.path.join(root, f), moddir), st.st_mtime_ns, st.st_size))
    ck = checkout_key(src)
    return hashlib.sha1(repr((ck, os.path.realpath(moddir), sorted(files))).encode()).hexdigest() if ck else None


def lint_once(sb, moddir):
    import json
    from .disk_cache import BASE
    key = lint_key(sb.src, moddir)
    path = os.path.join(BASE, f"lint_{key}.json") if key else None
    if path and os.path.exists(path):
        probs, notes = json.load(open(path))
        return probs, [f"Odoo's own lint: same result as its last run, the module's code did not change since "
                       f"({len(probs)} finding(s))"]
    hk = _heavy_key(sb.src, moddir)
    heavy_ok = os.path.join(BASE, f"lintheavy_{hk}.ok") if hk else None
    light = bool(heavy_ok and os.path.exists(heavy_ok))
    probs, notes = run_odoo_lint(sb, moddir, light=light)
    if light:
        notes = notes + ["Odoo's own lint: icons and override signatures not rerun (unchanged since they passed)"]
    if path and not any("skipped" in n for n in notes):
        os.makedirs(BASE, exist_ok=True)
        json.dump([probs, notes], open(path, "w"))
        if not light and not probs and heavy_ok:
            open(heavy_ok, "w").write("ok")
    return probs, notes


# ── same code, same answer: the build loop calls test again and again, often with nothing changed (each
# call takes about a minute). The key is every module file (tests included), the checkout, the database
# and the test tags; the answer is the last one, said to be a repeat ──

def _result_path(sb, moddir, tags, run_js):
    import hashlib
    from .disk_cache import BASE
    key = lint_key(sb.src, moddir, tests=True)
    if not key:
        return None
    # the tool's own code is an input too: a new check must not get the old answer back as "its result stands"
    import glob
    tool = [(os.path.basename(f), os.stat(f).st_mtime_ns, os.stat(f).st_size)
            for f in sorted(glob.glob(os.path.join(os.path.dirname(os.path.abspath(__file__)), "*.py")))
            + [os.path.join(project.REPO, "bin", "odoo-check")] if os.path.exists(f)]
    where = db_key(sb)                                # the database: itself or a copy of it, and its state
    if None in where:
        return None
    return os.path.join(BASE, "test_" + hashlib.sha1(repr((key, where, tags, bool(run_js), tool, deps_key(sb, moddir)))
                                                       .encode()).hexdigest() + ".json")


# a run that failed for the environment (a lock held by another connection, the database busy or gone, a timeout,
# no copy made) says nothing about the code: never replayed as "its result stands" (an agent touched __manifest__.py
# to get past a replayed LockNotAvailable)
ENV_FAILED = re.compile(r"LockNotAvailable|lock timeout|could not obtain lock|deadlock detected|SerializationFailure|"
                        r"being accessed by other users|database \S+ is busy|connection (?:to server )?(?:lost|refused|"
                        r"closed|was closed)|server closed the connection|terminating connection|OperationalError|"
                        r"InterfaceError|did not finish within the budget|timed? ?out|cannot copy \S+:")


def same_as_last(sb, moddir, tags, run_js, tool="test"):
    """-> (text, rc) of the last test (or try) call on exactly this code, or None."""
    import json
    path = _result_path(sb, moddir, tags, run_js)
    if not path or not os.path.exists(path):
        return None
    d = json.load(open(path))
    if ENV_FAILED.search(d["text"]):                  # the machine failed, not the code: a replay would block a retry
        return None
    return (f"{tool} {sb.mod}: nothing changed since the run at {d['at']}: same result (no file of the module or of the "
            f"project modules it depends on changed, nor the database; nothing ran again):\n" + d["text"].rstrip("\n"), d["rc"])


def remember_result(sb, moddir, tags, run_js, text, rc):
    import json
    import time
    path = _result_path(sb, moddir, tags, run_js)
    if path:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        json.dump({"at": time.strftime("%H:%M"), "text": text, "rc": rc}, open(path, "w"))


# ── only the test files that changed: the loop "fix a test, run again" re-ran every test of the module. When no file
# outside tests/ changed since the last run where ALL tests passed, the unchanged tests would give the same result
# (same code, same test), so only the classes of the changed test files run. A changed file without a test class (a
# shared helper) or any other change = everything runs ──

class _green:
    def __init__(self, sb, moddir):
        import hashlib
        from .disk_cache import BASE
        self.moddir, self.code = moddir, lint_key(sb.src, moddir)
        where = sb.db if sb.on_card else sb.template
        self.path = os.path.join(BASE, "green_" + hashlib.sha1(repr((os.path.realpath(moddir), where)).encode()).hexdigest()
                                 + ".json") if self.code else None
        self.state = json.load(open(self.path)) if self.path and os.path.exists(self.path) else None
        self.at = (self.state or {}).get("at", "")

    def _tests(self):
        return {os.path.relpath(f, self.moddir): [os.stat(f).st_mtime_ns, os.stat(f).st_size]
                for f in glob.glob(os.path.join(self.moddir, "tests", "*.py"))}

    def narrow(self):
        """-> ([changed test files], [test tags]) or None (= run everything)."""
        if not self.state or self.state["code"] != self.code:
            return None
        now = self._tests()
        if not set(self.state["tests"]) <= set(now) or \
                now.get("tests/__init__.py") != self.state["tests"].get("tests/__init__.py"):
            return None                                   # a test file removed, or the imports changed
        changed = sorted(f for f, v in now.items() if self.state["tests"].get(f) != v)
        classes = {f: CLASS.findall(open(os.path.join(self.moddir, f), encoding="utf-8", errors="ignore").read())
                   for f in changed}
        if not changed or any(not c for c in classes.values()):
            return None
        mod = os.path.basename(self.moddir)
        return changed, [f"/{mod}:{c}" for f in changed for c in classes[f]]

    def record(self, passed, only):
        import time
        if not self.path:
            return
        if not passed:                                # a failure: the next run runs everything again
            if not only and os.path.exists(self.path):
                os.remove(self.path)
            return
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        state = {"code": self.code, "tests": self._tests(), "at": time.strftime("%H:%M")} if not only else \
            dict(self.state, tests={**self.state["tests"], **{f: v for f, v in self._tests().items() if f in only[0]}})
        json.dump(state, open(self.path, "w"))


# ── a fast JS loop: `test <module> --js` runs only the module's Hoot tests, on ONE kept copy with the module
# installed (a fresh copy per JS edit took about 60 s). The copy is kept while the module's Python / XML / manifest
# stay the same (a JS edit needs no upgrade: the asset bundle is rebuilt from the files) and rebuilt when they
# change; the ui engine on it stays warm. Named try_js_<hash of the module folder>: the daily tidy drops it once
# unused for a day (disk_cache.tidy) ──
JS_COPY = "try_js_"


def js_copy_name(moddir):
    import hashlib
    return JS_COPY + hashlib.sha1(os.path.realpath(moddir).encode()).hexdigest()[:8]


def js_copy_key(moddir, template, paths):
    """Everything the kept copy was built from, except static/ (the JS, CSS and images the bundle reads live)."""
    import hashlib
    h = hashlib.sha1(repr((template, paths)).encode())
    for r, ds, fs in os.walk(moddir):
        ds[:] = sorted(d for d in ds if not d.startswith(".") and d != "__pycache__" and (r != moddir or d != "static"))
        for f in sorted(fs):
            if not f.endswith(".pyc"):
                h.update(os.path.relpath(os.path.join(r, f), moddir).encode())
                h.update(open(os.path.join(r, f), "rb").read())
    return h.hexdigest()


def js_only(moddir, budget, opts=None):
    """-> rc. The module's Hoot tests on the project's database (the module upgraded there first when its Python / XML /
    manifest changed); a test harness that asks for a copy gets the kept copy (built first when missing or out of date).
    It always built a copy of scratch<NN>, after the project moved to one database for everything."""
    from . import cmd_ui
    from .disk_cache import BASE
    mod = os.path.basename(moddir)
    card = project.find_card(moddir) or project.find_card(os.getcwd())
    on_card, _q = cmd_try.db_choice(card, moddir, opts or {"db": None, "browser": None, "remember": False})
    sb = cmd_try.Sandbox(moddir, budget, "test", on_card)
    if hoot_browser(sb.py):
        print(f"test {mod} --js: Hoot tests not run: {hoot_browser(sb.py)}")
        return 1
    own = sb.on_card is True                          # the project's database, used directly
    kept = sb.db if own else js_copy_name(moddir)
    stamp = os.path.join(BASE, "js_copies", kept + ".json")   # its key; the file's mtime = last use (tidy reads it)
    key = js_copy_key(moddir, sb.template, sb.paths)
    try:
        old = json.load(open(stamp)).get("key")
    except (OSError, ValueError):
        old = None
    probs, notes = [], []
    state = cmd_try.live.psql(kept, f"select state from ir_module_module where name = '{mod}'") if old == key else None
    if state == "installed":
        notes.append(f"{mod} is up to date on {kept} (no Python / XML / manifest change since): only the JS tests ran"
                     if own else f"reused the kept copy {kept} (no Python / XML / manifest change since it was built)")
    elif own:
        cmd_ui.stop(kept)
        with sb:
            ok, install_probs, _log = cmd_try.install(sb)
            probs += ["install: " + p for p in install_probs if not p.startswith("warning:")]
            if not ok:
                return cmd_try.say("test", sb, probs, notes)
        os.makedirs(os.path.dirname(stamp), exist_ok=True)
        json.dump({"key": key, "moddir": os.path.realpath(moddir)}, open(stamp, "w"))
    else:
        cmd_ui.stop(kept)
        cmd_try.drop(kept)
        with sb:
            ok, install_probs, _log = cmd_try.install(sb)
            probs += ["install: " + p for p in install_probs if not p.startswith("warning:")]
            if not ok:
                return cmd_try.say("test", sb, probs, notes)
            # the copy becomes the kept one: renamed, so the Sandbox's own cleanup has nothing left to drop. The mark
            # first: tidy drops a try_js_ copy without one
            os.makedirs(os.path.dirname(stamp), exist_ok=True)
            json.dump({"key": key, "moddir": os.path.realpath(moddir)}, open(stamp, "w"))
            r = subprocess.run(["psql", "-d", "postgres", "-c", f'ALTER DATABASE "{sb.db}" RENAME TO "{kept}"'],
                               capture_output=True, text=True)
            if r.returncode:
                return cmd_try.say("test", sb, probs + [f"could not keep the copy: {r.stderr.strip()[:200]}"], notes)
            if os.path.isdir(os.path.join(cmd_try.FILESTORE, sb.db)):
                os.rename(os.path.join(cmd_try.FILESTORE, sb.db), os.path.join(cmd_try.FILESTORE, kept))
        notes.append(f"built the kept copy {kept} with {mod} installed; the next `test --js` reuses it while only "
                     "static/ changes")
    sb.where = f"on your project DB {kept}" if own else f"on the kept copy {kept}"
    if not own:
        card = ({"path": moddir, "db": kept, "addons": sb.paths, "python": sb.py, "ui_login": "admin"}, None, "")
    try:                                              # the engine stays warm on the kept copy (stops when idle)
        res = cmd_ui.call(card, "hoot", {"module": mod, "timeout": int(max(30, sb.left() - 30))}, db=kept,
                          timeout=int(max(60, sb.left())))
    except SystemExit as e:
        res = {"error": str(e)}
    os.utime(stamp)
    if res.get("error"):
        probs.append(f"hoot: {res['error'][:400]}")
    else:
        p, n = hoot_report(res, mod)
        probs, notes = probs + p, notes + n
    rc = cmd_try.say("test", sb, probs, notes)
    repeat_note(moddir, probs)
    return rc


# ── the same failure again: a model re-ran one failing Hoot test many times on its one-line summary, editing around it.
# The first problem of the last run is kept per module; when it comes back unchanged, the whole failure is shown ──

def repeat_note(moddir, probs):
    import hashlib
    from .disk_cache import BASE
    path = os.path.join(BASE, "last_fail_" + hashlib.sha1(os.path.realpath(moddir).encode()).hexdigest() + ".json")
    first = re.sub(r"https?://\S+", "", probs[0]) if probs else ""      # ports and asset hashes change per run
    try:
        last = json.load(open(path)).get("first")
    except (OSError, ValueError):
        last = None
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        json.dump({"first": first}, open(path, "w"))
    except OSError:
        pass
    if first and first == last:
        block = BLOCKS.get(probs[0], "")
        print("  same failure as the last run: the last edit did not change it. Read the whole failure below (what was "
              "expected, what came, the first line in your module) before the next edit" + (":" if block else "."))
        if block:
            print("\n".join("    " + ln for ln in block[-3000:].splitlines()))


# ── the database and the project modules are inputs of a result too: a copy of X and X itself were one key (both
# "X"), a template dropped and made again (or written to: a module installed by hand) gave the old answer, and an
# edit in a project module this one depends on did not count ──

def db_key(sb):
    """('db', name, oid) for a database used in place; ('copy', template, oid, its modules + write counters) for a
    throwaway copy. None inside = not readable now (no replay)."""
    oid = lambda n: cmd_try.live.psql("postgres", f"select oid from pg_database where datname = '{n}'")  # noqa: E731
    if sb.on_card:          # the database itself: every run writes there, its own state is the run's business
        # but a hand fix in it (a cron, a server action, a view, a setting, a module) is a new input: the newest
        # write_date of those tables (a test run rolls back and leaves them as they were)
        return ("db", sb.db, oid(sb.db), cmd_try.live.psql(sb.db, (
            "select greatest((select max(write_date) from ir_cron), (select max(write_date) from ir_act_server), "
            "(select max(write_date) from ir_ui_view), (select max(write_date) from ir_config_parameter), "
            "(select max(write_date) from ir_module_module))")))
    return ("copy", sb.template, oid(sb.template), cmd_try.live.psql(sb.template, (
        "select (select md5(string_agg(name || state || coalesce(latest_version, ''), ',' order by name)) from "
        "ir_module_module), (select sum(n_tup_ins + n_tup_upd + n_tup_del) from pg_stat_user_tables)")))


def deps_key(sb, moddir):
    """Every file of the project modules the module depends on (core ones are in the checkout key)."""
    from .verify_cache import dep_files
    roots = [r for r in (getattr(sb, "paths", "") or "").split(",") if r and not project.is_core(r, sb.src)]
    return dep_files(moddir, roots)
