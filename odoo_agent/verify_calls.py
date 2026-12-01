"""Checks for new modules that place calls through an outside voice / AI service: the call reply
that never reaches an AI, a prompt built but never sent, Twilio callbacks without signature, calling hours in the
scheduled job user's timezone."""
import ast
import difflib
import functools
import os
import re
import subprocess

from .cmd_where import all_member_names, chain_models, member_hits, own_classes


SPEAKS = re.compile(r"<Say\b|\.say\(|<Play\b|\.play\(")


# hands the call on (a stream / relay to the AI, a person, a queue); the twilio library's methods only where it is used
HANDS_ON = re.compile(r"<Connect\b|<Stream\b|<Dial\b|ConversationRelay|<Enqueue\b")


HANDS_ON_LIB = re.compile(r"\.(connect|stream|dial|enqueue|conversation_relay)\(")


GATHERS = re.compile(r"<Gather\b|\.gather\(")


AI_WORDS = re.compile(r"(?i)\b(ai|llm|openai|groq|ollama|gemini|anthropic|gpt|agent|prompt)\b")


def _gather_reaches_ai(texts):
    """A <Gather> only counts when the route that receives the speech (or a helper, 3 hops) calls an outside AI."""
    from .verify_module import OUTBOUND
    funcs = {}
    for t in texts:
        try:
            tree = ast.parse(t)
        except SyntaxError:
            continue
        for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            funcs[fn.name] = ast.get_source_segment(t, fn) or ""
    todo = [n for n, b in funcs.items() if re.search(r"SpeechResult|speech_result|Digits", b)]
    seen = set()
    outbound = ai = False
    for _hop in range(6):
        nxt = []
        for n in todo:
            if n in seen:
                continue
            seen.add(n)
            # e.g. _ask_llm -> chat (names the AI) -> _request (the HTTP call): the outside call and the
            # AI words sit in different helpers on the same path, so count them over everything the speech reaches
            outbound = outbound or (bool(OUTBOUND.search(funcs[n])) and "api.twilio.com" not in funcs[n])
            ai = ai or bool(AI_WORDS.search(funcs[n]))
            if outbound and ai:
                return True
            # method calls (self.x(), obj.x()) and plain function calls (_request(...) in a services module)
            nxt += [c for c in re.findall(r"(?:\.|(?<![\w.]))(\w+)\(", funcs[n]) if c in funcs]
        todo = nxt
    return False


def check_voice_reply(lines, added, module_text, texts=()):
    """The TwiML a voice route returns: if the module only speaks, or gathers speech that no AI ever answers, the
    customer talks to nobody, though the module is about an AI call (Say + Pause, then the call ends;
    or a fixed question list in a Gather loop)."""
    if not (SPEAKS.search(module_text) and AI_WORDS.search(module_text)):
        return []
    lib = re.search(r"from twilio|import twilio", module_text)
    if HANDS_ON.search(module_text) or (lib and HANDS_ON_LIB.search(module_text)):
        return []
    if GATHERS.search(module_text) and _gather_reaches_ai(texts or [module_text]):
        return []
    for ln in sorted(added):
        if ln <= len(lines) and re.search(r"<Response\b|VoiceResponse\(", lines[ln - 1]):
            return [(ln, "WARN", "call-flow", "the call's reply only speaks (Say / Play), or gathers speech that no AI "
                     "answers: the customer talks to nobody, so nothing is understood or qualified. "
                     "Either <Gather input=\"speech\" action=...> to a route that asks the AI for the next reply each turn, "
                     "or <Connect><Stream url=...> to the voice / AI service (its URL in settings) with the call id and "
                     "token, so it can fetch the prompt and post the result back")]
    return []


def check_unused_prompt(lines, added):
    """prompt_text = industry.get_compiled_prompt(lead), then never used (or only logged): the AI never gets it."""
    from .verify_module import PROMPTY
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out = []
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        logged = {id(n) for c in ast.walk(fn) if isinstance(c, ast.Call)
                  and re.match(r"_?logger\.|logging\.|print$", ast.get_source_segment(text, c.func) or "")
                  for n in ast.walk(c)}
        for a in (n for n in ast.walk(fn) if isinstance(n, ast.Assign) and len(n.targets) == 1
                  and isinstance(n.targets[0], ast.Name) and n.lineno in added):
            name = a.targets[0].id
            if not (PROMPTY.search(name) or PROMPTY.search(" ".join(re.findall(r"\.(\w+)", ast.get_source_segment(text, a.value) or "")))):
                continue
            # context = {'lang': ...} right before _() calls: _ reads it from the caller's frame, no outside service
            # (core: hr_payroll hr_payslip._compute_name, web_studio studio_approval._create_request)
            if isinstance(a.value, ast.Dict) and any(isinstance(k, ast.Constant) and k.value == "lang" for k in a.value.keys):
                continue
            loads = [n for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load)]
            if not loads or all(id(n) in logged for n in loads):
                how = "only logged" if loads else "never used"
                out.append((a.lineno, "WARN", "not-sent", f"{name!r} is built here but {how} in {fn.name}(): the AI / "
                            "voice service never gets it. Send it with the call (request body / stream parameter) or "
                            "serve it from a route the service calls"))
    return out


# what only Twilio sends / expects (CallSid alone also travels in AI-service payloads, 'twilio' in our own field names)
TWILIO_ROUTE = re.compile(r"(?i)twiml|CallStatus|SpeechResult|RecordingUrl|AnsweredBy|<Response\b|VoiceResponse\(")


NOT_TWILIO = re.compile(r"json\.loads|get_json_data\(|get_json\(|Authorization|Bearer|type\s*=\s*['\"]json")


def check_twilio_signature(lines, added, module_text):
    from .verify_module import VERIFY_WORDS, route_writes
    signed = re.search(r"X-Twilio-Signature|HTTP_X_TWILIO_SIGNATURE|RequestValidator", module_text, re.I)
    own = set(re.findall(r"^\s*def\s+(\w+)", module_text, re.M))
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out = []
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        deco = " ".join(ast.get_source_segment(text, d) or "" for d in fn.decorator_list)
        if "route" not in deco or not re.search(r"auth\s*=\s*['\"](public|none)", deco) or fn.lineno not in added:
            continue
        code = ast.get_source_segment(text, fn) or ""
        body = deco + code
        # a route that only reads (serves TwiML) cannot plant data; a module that checks the signature somewhere is
        # trusted on routes that verify anything, a route that verifies nothing gets this one finding (not two)
        if not route_writes(code, own - {fn.name}) or (signed and VERIFY_WORDS.search(code.split(":", 1)[-1])):
            continue
        if TWILIO_ROUTE.search(body) and not NOT_TWILIO.search(body):
            out.append((fn.lineno, "WARN", "webhook", f"route {fn.name} is called by Twilio but never checks the "
                        "X-Twilio-Signature header: whoever learns the URL (and its token) can post fake call results. "
                        "Check it: base64(HMAC-SHA1(auth token, full URL + POST params sorted by name, each name+value)) "
                        "compared with hmac.compare_digest to the header (or twilio's RequestValidator)"))
    return out


# the call graph is by name only: `record.write(...)` in a cron must not reach every module def named write
ORM_CALLS = {"write", "create", "unlink", "search", "browse", "read", "copy", "ensure_one", "sudo", "with_context",
             "mapped", "filtered", "_to_utc"}


# `record.tz or self.env.user.tz`: the record's zone comes first, the user's is only the last resort
TZ_FALLBACK = re.compile(r"(?<![\w.])(?!(self\.)?env\.)[A-Za-z_][\w.]*\.\w*tz\w*\s+or\s+(self\.)?(env\.user\.tz\b|"
                         r"env\.context\.get\(['\"]tz['\"]\)|_context\.get\(['\"]tz['\"]\))")


USER_TZ = r"self\.env\.user\.tz\b|env\.context\.get\(['\"]tz|_context\.get\(['\"]tz"


def check_cron_user_tz(lines, added, moddir, texts):
    """A scheduled job runs as its own user (OdooBot / admin): self.env.user.tz there is not the salesperson's zone."""
    if not any(re.search(USER_TZ, TZ_FALLBACK.sub("", lines[ln - 1].split("#")[0])) for ln in added if 0 < ln <= len(lines)):
        return []                                    # no new line reads the user's zone: the module walk finds nothing
    text = "\n".join(lines)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    xml = ""
    for root, _d, files in os.walk(moddir):
        xml += "".join(open(os.path.join(root, f), encoding="utf-8", errors="ignore").read() for f in files if f.endswith(".xml"))
    cron_names = set(re.findall(r"model\.(\w+)\(", xml)) | {n for t in texts for n in re.findall(r"def (_cron\w*)\(", t)}
    calls = {}
    for t in texts:
        try:
            fns = [n for n in ast.walk(ast.parse(t)) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        except SyntaxError:
            continue
        for fn in fns:
            calls.setdefault(fn.name, set()).update(c.func.attr for c in ast.walk(fn)
                                                    if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                                                    and c.func.attr not in ORM_CALLS)
    reach, todo = {}, [(c, c) for c in cron_names]
    while todo:                                          # name-based call graph of the module, from every cron method
        name, via = todo.pop()
        if name in reach:
            continue
        reach[name] = via
        todo += [(n, via) for n in calls.get(name, ()) if n in calls]
    out = []
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in reach):
        for ln in range(fn.lineno, (fn.end_lineno or fn.lineno) + 1):
            if ln in added and re.search(USER_TZ,
                                         TZ_FALLBACK.sub("", lines[ln - 1].split("#")[0])):
                where = "is a scheduled job" if reach[fn.name] == fn.name else f"runs from the scheduled job {reach[fn.name]}()"
                out.append((ln, "WARN", "cron-tz", f"{fn.name}() {where}: there "
                            "self.env.user is the job's user (OdooBot / admin), so this time window is checked in the "
                            "wrong timezone. Per record: that record's zone (lead.user_id.tz or the partner's tz); one window for "
                            "all: the company's (self.env.company.partner_id.tz or its resource calendar's tz)"))
                break
    return out


def _core_field(ix, name, mod):
    """A field of that name exists in another module of the checkout."""
    try:
        return bool(ix.q("select 1 from members m join classes c on c.id = m.class_id where m.name = ? and m.kind != 'method' "
                         "and c.module != ? limit 1", (name, mod)))
    except Exception:  # noqa: BLE001
        return False


def check_join_mapped(lines, added, moddir, vfs, ix=None):
    """', '.join(questions.mapped('expected_answer')) where expected_answer is an optional Char: mapped() gives False
    for an empty one and join raises TypeError (the greeting crashes whenever one question has no answer)."""
    from .verify_flow import _module_field_defs
    kinds = {}
    for (_model, name), src in _module_field_defs(moddir, vfs).items():
        m = re.match(r"fields\.(\w+)", src)
        if m:
            # a computed text is what its compute sets (data_cleaning action_display: `or ''`): not judged here
            kinds.setdefault(name, set()).add("opt-text" if m.group(1) in ("Char", "Text", "Html", "Selection")
                                              and not re.search(r"required\s*=\s*True|compute\s*=", src) else "other")
    out = []
    for ln in sorted(added):
        if ln > len(lines):
            continue
        line = lines[ln - 1]
        for j in re.finditer(r"\.join\(", line):
            depth, i = 1, j.end()
            while i < len(line) and depth:
                depth += {"(": 1, ")": -1}.get(line[i], 0)
                i += 1
            arg = line[j.end():i - 1]
            if re.search(r"\bif\b|\bfilter\(|\bor\s", arg):
                continue                                # empty values already dropped / replaced
            for mm in re.finditer(r"\.mapped\(\s*['\"](\w+)['\"]\s*\)", arg):
                f = mm.group(1)
                if kinds.get(f) != {"opt-text"} or f == "display_name":
                    continue
                # filtered on that field first (.filtered('plate'), .filtered(lambda m: m.origin)): no empty one left
                if re.search(rf"""\.filtered\(\s*(['"]{f}['"]|lambda \w+\s*:\s*\w+\.{f}\s*\))""", arg[:mm.start()]):
                    continue
                # ... or the name was bound to such records a few lines up (x = recs.filtered(lambda a: a.f), a search
                # with ('f', '!=', False))
                root = re.search(r"(\w+)(?:\.\w+)*\s*$", arg[:mm.start()])
                bind = next((k for k in range(ln - 1, max(ln - 40, 0), -1)
                             if root and re.match(rf"\s*{root.group(1)}\s*=(?!=)", lines[k - 1])), None) if root else None
                if bind and re.search(rf"""\.filtered\([^\n]*\b{f}\b|['"]{f}['"]\s*,\s*['"]!=['"]\s*,\s*False""",
                                      "\n".join(lines[bind - 1:bind + 5])):
                    continue
                # a name core models use too (name, subject, origin): the receiver may be one of them, where it is
                # set; only a name of this module's own fields alone is known to be the optional one
                if ix is not None and _core_field(ix, f, os.path.basename(moddir)):
                    continue
                out.append((ln, "ERROR", "none-value", f"mapped({f!r}) holds False for every record where {f} is empty "
                            f"(it is not required), and join() raises TypeError on it: join only the filled ones, "
                            f"e.g. ', '.join(v for v in recs.mapped({f!r}) if v)"))
    return out
