"""XML scanner (expat, exact start/end lines): data records, views, templates, menus, OWL templates."""
import xml.parsers.expat

DATA_TAGS = {"record", "template", "menuitem", "report", "act_window", "asset"}


def _full(rid, mod):
    return rid if "." in rid else f"{mod}.{rid}"


def scan(path, data, mod, static=False):
    """-> list of records: {id, tag, model, view_model, inherit, file, line, end, extra}."""
    out, stack = [], []          # stack of (tag, record-dict or None)
    field = {"name": None, "text": []}
    p = xml.parsers.expat.ParserCreate()

    def start(tag, attrs):
        line = p.CurrentLineNumber
        rec = None
        if static:
            if tag == "t" and attrs.get("t-name") and not any(r for _t, r in stack if r):
                rec = {"id": attrs["t-name"], "tag": "owl-template", "model": None, "view_model": None,
                       "inherit": attrs.get("t-inherit"), "extra": attrs.get("t-inherit-mode", "")}
        elif tag in DATA_TAGS and attrs.get("id"):
            rec = {"id": _full(attrs["id"], mod), "tag": tag, "model": attrs.get("model"), "view_model": None,
                   "inherit": _full(attrs["inherit_id"], mod) if attrs.get("inherit_id") else None, "extra": ""}
            if tag == "menuitem":
                bits = dict(attrs)
                if not bits.get("parent"):     # nested <menuitem> inside <menuitem>: the parent is implied
                    outer = next((r for t, r in reversed(stack) if r and r["tag"] == "menuitem"), None)
                    if outer:
                        bits["parent"] = outer["id"]
                rec["extra"] = " | ".join(f"{k}={bits[k]}" for k in ("name", "parent", "action", "sequence") if bits.get(k))
            elif tag == "template":
                rec["extra"] = attrs.get("name", "")
        elif tag == "field" and stack and stack[-1][1] and stack[-1][1]["tag"] == "record":
            owner = stack[-1][1]
            if attrs.get("name") == "inherit_id" and attrs.get("ref"):
                owner["inherit"] = _full(attrs["ref"], mod)
            field["name"], field["text"] = attrs.get("name"), []
        if rec:
            rec.update(file=path, line=line, module=mod)
        stack.append((tag, rec))

    def chars(text):
        if field["name"]:
            field["text"].append(text)

    def end(tag):
        _tag, rec = stack.pop()
        if tag == "field" and field["name"] and stack and stack[-1][1]:
            owner = stack[-1][1]
            if field["name"] == "model" and owner.get("model") == "ir.ui.view":
                owner["view_model"] = "".join(field["text"]).strip() or None
            elif field["name"] == "name" and not owner["extra"]:
                owner["extra"] = "".join(field["text"]).strip()[:80]
            field["name"] = None
        if rec:
            rec["end"] = p.CurrentLineNumber
            out.append(rec)

    p.StartElementHandler, p.EndElementHandler, p.CharacterDataHandler = start, end, chars
    try:
        p.Parse(data, True)
    except xml.parsers.expat.ExpatError:
        pass  # keep what parsed before the error
    return out
