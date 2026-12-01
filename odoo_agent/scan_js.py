"""JavaScript scanner for Odoo ES modules: OWL components, classes + methods, functions, consts,
registry entries, patches. Brace matching skips strings, comments, template literals and regex literals."""
import bisect
import re

MAX_BYTES = 600_000  # bigger files with long lines are bundles/minified: skip
MAX_HANDWRITTEN = 5_000_000  # a big hand-written file (short lines) is scanned up to this size
# a plain script wrapped in one (function () { ... })(): its functions are all indented. Listed only when the file has
# no top-level unit (a 16,460-line website script outlined as "no functions found", the agent grepped it 40 times)
RE_INNER_FUNC = re.compile(r"(?m)^[ \t]+(?:async\s+)?function\s*\*?\s*([\w$]+)\s*\(")
RE_CLASS = re.compile(r"(?m)^([ \t]*)(?:export\s+(?:default\s+)?)?class\s+([\w$]+)(?:\s+extends\s+([\w.$]+))?\s*\{")
RE_FUNC = re.compile(r"(?m)^(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s*([\w$]+)\s*\(")
RE_CONST = re.compile(r"(?m)^export\s+(?:const|let|var)\s+([\w$]+)\s*=")
RE_REGISTRY = re.compile(r"registry\s*\.\s*category\(\s*[\"']([\w.]+)[\"']\s*\)\s*"
                         r"(?:\.\s*category\(\s*[\"']([\w.]+)[\"']\s*\)\s*)?\.\s*add\(\s*[\"']([^\"']+)[\"']")
RE_PATCH = re.compile(r"\bpatch\(\s*([\w.$]+)")
RE_METHOD = re.compile(r"(?m)^([ \t]+)(?:static\s+)?(?:async\s+)?(?:get\s+|set\s+)?\*?([\w$]+)\s*\([^)]*\)\s*\{")
REGEX_PREV = set("(,=:[!&|?{};+-*%<>~^")


def match_close(s, i):
    """Index of the bracket closing s[i] ('{', '(' or '['), or len(s)-1 if unbalanced."""
    pairs = {"{": "}", "(": ")", "[": "]"}
    stack = [pairs[s[i]]]
    j, n = i + 1, len(s)
    tmpl = []                      # template-literal nesting: depth of stack when `${` opened
    prev = s[i]
    while j < n:
        c = s[j]
        if c in "\"'":
            j += 1
            while j < n and s[j] != c:
                j += 2 if s[j] == "\\" else 1
        elif c == "`" or (c == "}" and tmpl and len(stack) == tmpl[-1]):
            if c == "}":
                tmpl.pop()
                stack.pop()
            j += 1
            while j < n and s[j] != "`":
                if s[j] == "\\":
                    j += 2
                    continue
                if s[j] == "$" and j + 1 < n and s[j + 1] == "{":
                    stack.append("}")
                    tmpl.append(len(stack))
                    j += 1
                    break
                j += 1
        elif c == "/" and j + 1 < n and s[j + 1] == "/":
            j = s.find("\n", j)
            j = n if j < 0 else j
        elif c == "/" and j + 1 < n and s[j + 1] == "*":
            j = s.find("*/", j + 2)
            j = n if j < 0 else j + 1
        elif c == "/" and (prev in REGEX_PREV or s[max(0, j - 7):j].rstrip().endswith("return")):
            j += 1
            in_class = False
            while j < n and s[j] != "\n":
                if s[j] == "\\":
                    j += 2
                    continue
                if s[j] == "[":
                    in_class = True
                elif s[j] == "]":
                    in_class = False
                elif s[j] == "/" and not in_class:
                    break
                j += 1
        elif c in pairs:
            stack.append(pairs[c])
        elif c in ")]}":
            if stack and stack[-1] == c:
                stack.pop()
                if not stack:
                    return j
        if not c.isspace():
            prev = c
        j += 1
    return n - 1


def _keys(block):
    """Top-level keys of an object literal / items of an array literal (props declarations)."""
    depth, flat = 0, []
    for c in block[1:-1]:
        if c in "{[(":
            depth += 1
        elif c in "}])":
            depth -= 1
        elif depth == 0:
            flat.append(c)
    flat = "".join(flat)
    keys = re.findall(r"[\"']?([\w$*]+)\??[\"']?\s*:", flat)
    keys += re.findall(r"(?:^|,)\s*([\w$]+)\s*(?=,|$)", flat)            # shorthand { a, b }
    keys += re.findall(r"[\"']([\w$*?]+)[\"']\s*(?=,|$)", flat)           # array form ["a", "b?"]
    keys += ["..." + s for s in re.findall(r"\.\.\.([\w$.]+)", flat)]     # spread: props inherited from another object
    return list(dict.fromkeys(k.rstrip("?") for k in keys))


def js_module_name(path):
    """addons/web/static/src/views/list/list_controller.js -> @web/views/list/list_controller"""
    m = re.search(r"/([\w-]+)/static/src/(.+)\.js$", path)
    return f"@{m.group(1)}/{m.group(2)}" if m else ""


def scan(path, text, mod):
    if len(text) > MAX_HANDWRITTEN or (len(text) > MAX_BYTES and len(text) > 200 * (text.count("\n") + 1)):
        return []
    nl = [i for i, c in enumerate(text) if c == "\n"]

    def line(pos):
        return bisect.bisect_right(nl, pos - 1) + 1

    jsmod, out = js_module_name(path), []

    def add(name, kind, start, end, extra="", base=""):
        out.append({"name": name, "kind": kind, "file": path, "line": line(start), "end": line(end),
                    "extra": extra, "jsmod": jsmod, "module": mod, "base": base})

    for m in RE_CLASS.finditer(text):
        indent, name, base = m.group(1), m.group(2), m.group(3) or ""
        open_i = m.end() - 1
        close = match_close(text, open_i)
        body = text[open_i:close + 1]
        tm = re.search(r"static\s+template\s*=\s*[\"'`]([\w.]+)", body)
        pm = re.search(r"static\s+props\s*=\s*([\[{])", body)
        props = _keys(body[pm.start(1):match_close(body, pm.start(1)) + 1]) if pm else []
        is_comp = base.endswith("Component") or bool(tm)
        extra = " ".join(x for x in (f"extends {base}" if base else "", f"template={tm.group(1)}" if tm else "",
                                     f"props={','.join(props)}" if props else "") if x)
        add(name, "component" if is_comp else "class", m.start(), close, extra, base.split(".")[-1])
        method_indent = len(indent.expandtabs()) + 4  # ponytail: assumes 4-space class bodies (Odoo style)
        for mm in RE_METHOD.finditer(body):
            if len(mm.group(1).expandtabs()) != method_indent or mm.group(2) in ("if", "for", "while", "switch", "catch", "function"):
                continue
            mo = body.find("{", mm.end() - 1)
            mclose = match_close(body, mo)
            add(f"{name}.{mm.group(2)}", "method", open_i + mm.start(2), open_i + mclose)
    for m in RE_FUNC.finditer(text):
        po = m.end() - 1
        brace = text.find("{", match_close(text, po))
        add(m.group(1), "function", m.start(), match_close(text, brace) if brace >= 0 else po)
    for m in RE_CONST.finditer(text):
        rest = re.match(r"\s*(?:async\s*)?(?:\([^)]*\)\s*=>\s*|[\w$]+\s*=>\s*)?([{\[(])", text[m.end():])
        end = match_close(text, m.end() + rest.end() - 1) if rest else text.find("\n", m.end())
        add(m.group(1), "const", m.start(), end)
    for m in RE_REGISTRY.finditer(text):
        cat = m.group(1) + (f".{m.group(2)}" if m.group(2) else "")
        open_i = text.find("(", m.start() + m.group(0).rfind("add("))
        add(f"{cat}:{m.group(3)}", "registry", m.start(), match_close(text, open_i))
    for m in RE_PATCH.finditer(text):
        add(m.group(1), "patch", m.start(), match_close(text, m.start() + m.group(0).index("(")))
    if not out:
        for m in RE_INNER_FUNC.finditer(text):
            brace = text.find("{", match_close(text, m.end() - 1))
            add(m.group(1), "function", m.start(), match_close(text, brace) if brace >= 0 else m.end())
    return out
