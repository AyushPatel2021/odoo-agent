"""The module's own JavaScript against the controllers that answer it.

  route-missing    a URL the JS calls (fetch / rpc / ajax / a wrapper, or `url:`) that no route of this Odoo or the
                   project defines: the call gets the HTML 404 page, and reading it as JSON fails "Unexpected token"
                   (a build called /x/api/automations/... while the controller said /x/api/automation/...)
  response-field   the JS reads `res.<key>` straight off a call to one of the project's routes whose handler returns
                   only dicts without that key: the value is undefined (a build read res.stage_rules from a route that
                   returned stage_automations: every saved rule vanished from the screen, found by the user a day later)
"""
import ast
import os
import re

from .disk_cache import checkout_memo

# positional or route="/a" (17+, over several lines); a path may hold the other quote: <model("res.country"):c>
ROUTE_ARG = re.compile(r"""route\(\s*(?:route\s*=\s*)?(\[[^\]]*\]|(['"])/(?:(?!\2).)*\2)""", re.S)
URLS = re.compile(r"""(['"])(/(?:(?!\1).)*)\1""")
CONST = re.compile(r"""^\s*(\w+)\s*=\s*['"](/[^'"]*)['"]""", re.M)
COMMENT = re.compile(r"/\*.*?\*/|(?<![:\\])//[^\n]*", re.S)
# a call taking a path: fetch('/a'), rpc("/a"), apiRpc(`/a/${id}`), $.post('/a') (a `url:` key is mostly a page link:
# tour steps, act_url actions, so it is not read)
CALL_URL = re.compile(r"""\b[\w$.]*(?:fetch|[Rr]pc|ajax|post|get|put|[Rr]equest|call|send|load)\s*\(\s*(['"`])(/[A-Za-z0-9_])""")
SKIP_DIRS = {"tests", "static", "i18n", "node_modules", "__pycache__", "migrations", "upgrades", "lib"}
# the call helpers add these on a failed call (res.error), and the JS built-ins: never controller keys
_HANDLERS = {}
JS_PROPS = {"length", "constructor", "prototype", "error", "errors", "ok", "statusText", "headers", "redirected", "bodyUsed"}


def _segments(path, js=False):
    """'/a/<int:x>/b' -> ['a', '*', 'b']; '<path:p>' -> '**' (the rest of the path); a JS ${...} part -> '*'; a JS
    path ending in '/' (joined with + to what follows) ends in '**' (a route's own trailing slash means nothing)."""
    tail = js and path.endswith("/") and len(path) > 1
    path = path.rstrip("/") or "/"
    segs = ["**" if s.startswith("<path:") else "*" if s.startswith("<") or "*" in s else s for s in path.strip("/").split("/")]
    return segs + ["**"] if tail else segs


def _match(url, route):
    a, b = _segments(url, js=True), _segments(route)
    for i, (x, y) in enumerate(zip(a, b)):
        if "**" in (x, y):
            return True
        if x != y and "*" not in (x, y):
            return False
    return len(a) == len(b) or a[len(b):] == ["**"]      # '/a/b/' + nothing (a trailing slash) is '/a/b' too


def _url_at(text, i):
    """The path literal starting at text[i] (its quote), a template's ${...} parts made '*' (nested braces too)."""
    q, j, out = text[i], i + 1, []
    while j < len(text) and text[j] != q and text[j] != "\n":
        if q == "`" and text.startswith("${", j):
            depth, j = 1, j + 2
            while j < len(text) and depth:
                depth += {"{": 1, "}": -1}.get(text[j], 0)
                j += 1
            out.append("*")
            continue
        out.append(text[j])
        j += 1
    return re.split(r"[?#\s]", "".join(out))[0], j


def _routes_in(text):
    out = []
    for m in ROUTE_ARG.finditer(text):
        out += [u for _q, u in URLS.findall(m.group(1))]
    return out


def _route_names(text):
    """Names a route decorator takes its path from: @http.route(_simulation_url) / @route(const.COMPLETE_ROUTE)."""
    return re.findall(r"route\(\s*(?:route\s*=\s*)?\[?\s*(?:\w+\.)?([A-Za-z_]\w*)\s*[,)\]]", text)


@checkout_memo
def root_routes(root):
    """Every route path the Python files of an addons root (or the framework) declare. Cached per checkout state
    (this function's own code is part of the cache key: _routes_in changes need a change here, v4 = constant, keyword and quoted-converter routes)."""
    out, consts, names = set(), {}, set()
    for dp, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for f in files:
            if f.endswith(".py"):
                try:
                    text = open(os.path.join(dp, f), encoding="utf-8", errors="ignore").read()
                except OSError:
                    continue
                consts.update(CONST.findall(text))     # a route path kept as a constant, here or in a const.py
                if "route(" in text:
                    out.update(_routes_in(text))
                    names.update(_route_names(text))
    return out | {consts[n] for n in names if n in consts}


def _project_handlers(project_dir, vfs):
    """{route path: (file, line, function, keys or None)} of the project's modules (the folder holding the module):
    keys = every key of the dicts its returns build, None when some return is not a dict literal."""
    out = {}
    for dp, dirs, files in os.walk(project_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        if dp.count(os.sep) - project_dir.count(os.sep) > 4:
            dirs[:] = []
        for f in files:
            if not f.endswith(".py"):
                continue
            p = os.path.join(dp, f)
            try:
                text = vfs.get(p) if vfs.get(p) is not None else open(p, encoding="utf-8", errors="ignore").read()
            except OSError:
                continue
            if "route(" not in text:
                continue
            try:
                tree = ast.parse(text)
            except (SyntaxError, ValueError):
                continue
            consts = dict(CONST.findall(text))
            for fn in ast.walk(tree):
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                decs = [ast.unparse(d) for d in fn.decorator_list if "route" in ast.unparse(d)]
                paths = [u for d in decs for u in _routes_in(d)] + [consts[n] for d in decs for n in
                                                                    _route_names(d) if n in consts]
                if paths:
                    keys = _returned_keys(fn)
                    for u in paths:
                        out[u] = (p, fn.lineno, fn.name, keys)
    return out


def _returned_keys(fn):
    """Keys of the dict literals the function returns (directly or through request.make_json_response / a json
    dumps), or None when some return gives something else (then nothing can be said)."""
    keys = set()
    for node in ast.walk(fn):
        if not isinstance(node, ast.Return) or node.value is None:
            continue
        v = node.value
        while isinstance(v, ast.Call) and v.args and re.search(r"make_json_response|dumps|Response", ast.unparse(v.func)):
            v = v.args[0]
        if not isinstance(v, ast.Dict) or any(k is None or not isinstance(k, ast.Constant) for k in v.keys):
            return None
        keys.update(k.value for k in v.keys)
    return keys or None


def _response_vars(text, end, stop=None):
    """Names bound to the answer of the call whose URL ends at `end`: `const res = await call('/u')`, or the
    parameter of the `.then(...)` after it (a fetch Response read with .json() is skipped for the next then)."""
    start = text.rfind("\n", 0, end) + 1
    head = re.search(r"(?:const|let|var)\s+(\w+)\s*=\s*(?:await\s+)?[^;\n]*$", text[start:end])
    if head:
        return [(head.group(1), end)]
    names = []
    limit = min(end + 1500, stop or len(text))        # a .then after the next call is that call's
    for m in re.finditer(r"\.then\(\s*(?:async\s*)?(?:function\s*\(\s*(\w+)|\(?\s*(\w+)\s*\)?\s*=>)", text[end:limit]):
        name = m.group(1) or m.group(2)
        body = text[end + m.end():end + m.end() + 1200]
        if re.search(rf"\b{name}\s*\.\s*(?:json|text)\s*\(", body):
            continue                                   # the fetch Response: its data comes in the next then
        names.append((name, end + m.end()))
        break
    return names


def check_contract(path, lines, added, moddir, vfs, roots=()):
    if not path.endswith(".js") or "/static/" not in path or not added:
        return []
    # comments blanked out (same length, the line numbers stay): a URL in a comment is no call
    text = COMMENT.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), "\n".join(lines))
    if re.search(r"/(?:tests?|tours?)/|tour\w*\.js$", path):
        return []                                      # tours and tests navigate pages, they call no route of their own
    calls = []
    for m in CALL_URL.finditer(text):
        url, end = _url_at(text, m.start(1))
        # a host-like first segment (/share_target.localhost/: web_mobile's share target) is a pseudo URL the
        # native mobile app answers itself, never a server route
        if "/static/" not in url and not re.search(r"\.\w{2,4}$", url) \
                and not re.match(r"/[\w-]+\.localhost(?:/|$)", url):
            calls.append((url, m.start(1), end + 1))
    if not calls:
        return []
    line_of = lambda pos: text.count("\n", 0, pos) + 1  # noqa: E731
    calls = [c for c in calls if line_of(c[1]) in added]
    if not calls:
        return []
    project = os.path.dirname(os.path.abspath(moddir))
    if vfs:
        handlers = _project_handlers(project, vfs)
    else:                             # one read per run: a check of every JS file of a big addons folder read it again each time
        handlers = _HANDLERS.get(project) or _HANDLERS.setdefault(project, _project_handlers(project, {}))
    own = set(handlers)
    known = set(own)
    for r in roots:
        if os.path.isdir(r):
            known |= root_routes(r)
    own_first = {_segments(u)[0] for u in own}
    out = []
    starts = sorted(c[1] for c in calls)
    for url, at, end in calls:
        ln = line_of(at)
        hit = [r for r in known if _match(url, r)]
        if not hit:
            mine = _segments(url)[0] in own_first
            close = sorted((r for r in own if len(_segments(r)) == len(_segments(url))),
                           key=lambda r: -sum(a == b for a, b in zip(_segments(r), _segments(url))))[:1]
            out.append((ln, "ERROR" if mine else "WARN", "route-missing", f"{url} is called here, but no route of this "
                        "Odoo or the project answers it: the call gets the HTML 404 page, and reading it as JSON fails "
                        "('Unexpected token')" + (f". The closest route of the project: {close[0]}" if close else "")
                        + ". Call the route the controller declares, or declare this one"))
            continue
        h = next((handlers[r] for r in hit if r in handlers and handlers[r][3]), None)
        if not h:
            continue
        nxt = next((x for x in starts if x > at), None)
        for name, pos in _response_vars(text, end, nxt):
            seen, window = set(), text[pos:min(pos + 2500, nxt or len(text))]   # up to the next call
            # the name bound again (the next call's answer in the same variable) ends this answer's reads
            again = re.search(rf"(?<![\w.$]){re.escape(name)}\s*=(?!=)", window)
            window = window[:again.start()] if again else window
            for m in re.finditer(rf"(?<![\w.$]){re.escape(name)}\s*\.\s*(\w+)\b(?!\s*\()", window):
                key = m.group(1)
                if key in h[3] or key in JS_PROPS or key in seen:
                    continue
                # barcodeData.actionId = this.props.actionId (stock_barcode main.js): the code sets the key itself, a
                # write and not a read; later reads of it find it set
                if re.match(r"\s*=(?![=>])", window[m.end():]):
                    seen.add(key)
                    continue
                before, after = window[:m.start()].rsplit("\n", 1)[-1], window[m.end():m.end() + 6]
                if re.search(r"(?:\bif\s*\(|\bwhile\s*\(|!\s*|&&\s*|\(\s*)$", before) and re.match(r"\s*(?:\)|&&|\?|\|\|\s*!)", after) \
                        or re.search(r"!\s*$", before) or re.match(r"\s*\|\|\s*['\"`]", after + window[m.end() + 6:m.end() + 12]):
                    continue                           # a test (if (res.x), !res.x) or a message with a text fallback
                seen.add(key)
                rel = os.path.relpath(h[0], project)
                out.append((line_of(pos + m.start()), "WARN", "response-field", f"{name}.{key} is read from the answer "
                            f"of {url}, but its controller ({rel}:{h[1]} {h[2]}) returns only {', '.join(sorted(h[3]))}: "
                            f"{name}.{key} is undefined here (a list read this way stays empty on screen; calling a "
                            "method on it throws). Read the key the controller returns, or return this one"))
    return out
