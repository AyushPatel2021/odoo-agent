"""Icons in Odoo 20+. Font Awesome is gone and the `oi-<name>` classes are obsolete: an icon is a name from
Material Symbols (addons/web/icons.py) or odoo_ui_icons, set with icon="name" on a button or
<i class="oi" data-icon="name"/> (core lint: odoo/addons/test_lint/tests/test_icons.py). A fa-* icon shows NOTHING.
icon_names.json maps old names to new ones, mined from Odoo's own migration
commits (c5a40a608280 "apply new icon implementation globally", 2cd69a5e1177 "remove remaining Font Awesome")."""
import glob
import json
import os
import re

from .disk_cache import checkout_memo

OLD = re.compile(r"(?<![\w-])(fa|oi)-([a-z0-9][\w-]*)")
MODIFIERS = {"fw", "lg", "sm", "2x", "3x", "4x", "5x", "spin", "pulse", "stack", "stack-1x", "stack-2x", "inverse",
             "filled", "rotate-90", "rotate-180", "rotate-270", "flip-horizontal", "flip-vertical", "border", "li", "ul"}
NAMED = re.compile(r"""(?<![\w-])(?:data-icon|icon)\s*=\s*["']([a-z][\w-]*)["']""")
_cache = {}


def icon_set(src):
    """Valid names of this checkout, or None before Odoo 20 (no addons/web/icons.py: Font Awesome still ships)."""
    if src not in _cache:
        p = os.path.join(src, "addons", "web", "icons.py")
        names = None
        if os.path.exists(p):
            names = set(re.findall(r"^\s+'([a-z0-9_]+)': \{", open(p).read(), re.M))
            try:
                cfg = json.load(open(os.path.join(src, "addons", "web", "tooling", "icons", "odoo_ui_icons_config.json")))
                names |= {g["css"] for g in cfg["glyphs"]} | {"oi_" + g["css"] for g in cfg["glyphs"]}
            except (OSError, ValueError, KeyError):
                pass
            # a style of its own draws it: [data-icon='o_ai_icon']::before (enterprise 20 ai_social
            # social_post_message_field.scss:2); every other name has no glyph in the two subset fonts (their GSUB
            # ligatures are exactly these names, read with fontTools), so it shows nothing
            names |= _style_names(src)[1]
        _cache[src] = names
    return _cache[src]


CLASS_DEF = re.compile(r"\.((?:fa|oi)-[\w-]+)")
DATA_ICON_DEF = re.compile(r"""data-icon\s*[~^|*$]?=\s*["']([\w-]+)["']""")


def _defined(paths):
    names = set()
    for p in paths:
        try:
            names |= set(CLASS_DEF.findall(open(p, encoding="utf-8", errors="ignore").read()))
        except OSError:
            pass
    return names


@checkout_memo
def _style_names(src):
    """(the fa-* / oi-* classes, the data-icon names) the checkout's styles define: web's font-awesome.css, odoo_ui_icons,
    web/static/src/webclient/icons.scss .oi-fw / .oi-large, spreadsheet's own ... (read once per checkout)."""
    classes, icons = set(), set()
    for top in ["addons"] + [d for d in os.listdir(src) if d.startswith("enterprise")]:
        for css in glob.glob(os.path.join(src, top, "*", "static", "**", "*.*css"), recursive=True):
            try:
                text = open(css, encoding="utf-8", errors="ignore").read()
            except OSError:
                continue
            classes |= set(CLASS_DEF.findall(text))
            icons |= set(DATA_ICON_DEF.findall(text))
        classes |= _defined_in_js(glob.glob(os.path.join(src, top, "*", "static", "src", "**", "*.js"), recursive=True))
    return classes, icons


def _defined_in_js(paths):
    """a style a script injects: `.fa-small {` (odoo18 spreadsheet o_spreadsheet.js:9217)"""
    names = set()
    for p in paths:
        try:
            text = open(p, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        if ".fa-" in text or ".oi-" in text:
            names |= set(re.findall(r"\.((?:fa|oi)-[\w-]+)\s*\{", text))
    return names


def class_set(src):
    """17-19: the fa-* / oi-* classes some style of the checkout defines, or None when web ships no Font Awesome (20+
    uses icon_set)."""
    fa = os.path.join(src, "addons/web/static/src/libs/fontawesome/css/font-awesome.css")
    return _style_names(src)[0] if os.path.isfile(fa) else None


# the attributes Odoo's own lint reads for icons: every name ending in class / icon (odoo20 test_lint/tests/test_icons.py
# iter_icon_values); id="fa-resize" (17 web_editor editor.xml:233) is no icon
ICON_ATTR = re.compile(r"""(?<![\w-])[\w:-]*(?:class|icon)\s*=\s*(["'])(.*?)\1|\b(?:icon|className)\s*:\s*(["'`])(.*?)\3""")


def _attr_tokens(code):
    return [(m.group(1), m.group(2), (a.group(2) or a.group(4) or "")[m.end():m.end() + 1])
            for a in ICON_ATTR.finditer(code) for m in OLD.finditer(a.group(2) or a.group(4) or "")]


def check_classes_old(src, lines, added, path=None):
    """17-19 have no icon registry but ship the styles that define every icon class: a class= / icon=
    name none of them (nor the module's own styles) defines shows nothing. Only class / icon values: id="fa-resize"
    (17 web_editor editor.xml:233) is no icon; a name cut by a template (fa-caret-{{dir}}) is not judged."""
    names = class_set(src) if src else None
    if not names or icon_set(src):
        return []
    d = os.path.dirname(os.path.abspath(path)) if path else "/"
    while d != "/" and not os.path.isfile(os.path.join(d, "__manifest__.py")):
        d = os.path.dirname(d)
    if d != "/":
        names = names | _defined(glob.glob(os.path.join(d, "static", "**", "*.*css"), recursive=True)) \
            | _defined_in_js(glob.glob(os.path.join(d, "static", "src", "**", "*.js"), recursive=True))
    # sizes, no glyph: oi-large is a utility class ("matches 'oi-large' utility-class", 17 font-awesome.css:22)
    glyphless = {"fa-" + m for m in MODIFIERS} | {"oi-large"} | {n for n in names if re.fullmatch(r"(fa|oi)-(fw|lg|\d+x)", n)}
    out = []
    for ln in sorted(added):
        code = lines[ln - 1] if 0 < ln <= len(lines) else ""
        if "<!--" in code or code.lstrip().startswith(("//", "*", "#")):
            continue
        used = {f"{p}-{n}" for p, n, nxt in _attr_tokens(code) if not n.endswith("-") and nxt not in ("{", "$", "#")}
        bad = sorted(n for n in used - names - glyphless if not re.fullmatch(r"fa-\d+x", n))
        # a size / style class next to a real glyph (fa-1x, oi-fw, fa-solid) changes nothing: only an element whose
        # every icon class is unknown shows nothing (core 17: 73 hits before, nearly all modifiers)
        if bad and not (used & names - glyphless):
            out.append((ln, "ERROR", "icon", f"{', '.join(bad)}: not an icon class of this Odoo version (no style of "
                        "it defines the class: web's font-awesome.css, odoo_ui_icons): it shows nothing"))
    return out


def check_icons_js(ix, lines, added):
    """icon: "name" / icon: "fa-name" in JS (systray items, command palette, dialogs)."""
    names = icon_set(ix.src) if ix is not None else None
    # `icon:` is a generic key (html_editor align_plugin.js `icon: "left"`, a CSS class "o_signature_icon"): only a
    # Material name (with an underscore) or an fa- / oi- class is judged
    js = [(ln, m.group(1)) for ln in sorted(added) if 0 < ln <= len(lines)
          for m in re.finditer(r"""\bicon\s*:\s*["']([a-z][\w -]*)["']""", lines[ln - 1])
          if re.search(r"(^|\s)(fa|oi)-|^[a-z0-9]+_[a-z0-9_]+$", m.group(1)) and not m.group(1).startswith("o_")]
    if not js:
        return []
    if not names:
        return check_classes_old(ix.src, lines, {ln for ln, _n in js}) if ix is not None else []
    out = []
    for ln, n in js:
        n = n.split()[-1]                                # "fa fa-x" -> fa-x
        if n.startswith(("fa-", "oi-")):
            out.append((ln, "ERROR", "icon", f"icon {n!r}: Font Awesome / oi-<name> classes show nothing in this Odoo "
                        "version: use a name of addons/web/icons.py"))
        elif n not in names and n.removesuffix("_f") not in names:
            out.append((ln, "ERROR", "icon", f"icon {n!r} is not in this Odoo's icon set (addons/web/icons.py, "
                        "odoo_ui_icons): it shows nothing"))
    return out


def _table():
    return json.load(open(os.path.join(os.path.dirname(__file__), "icon_names.json")))


def _value_finding(ln, n, table, where):
    """An icon NAME held as a value (a record field, a dict key) on 20+: fa-* / oi-* -> ERROR with the 20 name. Other
    names are not judged: enterprise 20 data holds names outside the subset fonts (beach_access), not ours to flag."""
    n = n.split()[-1]                                    # "fa fa-truck" -> fa-truck
    if not n.startswith(("fa-", "oi-")):
        return None
    fix = f"use {table[n]!r}" if n in table else "pick a name in addons/web/icons.py, searchable by its tags"
    return (ln, "ERROR", "icon", f"{where} {n!r}: Font Awesome / oi-<name> classes show nothing in this Odoo "
            "version, the value is a name of addons/web/icons.py (" + fix + ")")


# <field name="icon">fa-tasks</field>: mail.activity.type.icon is a Material Symbols name in 20 (mail_activity_type.py:43,
# shown as data-icon in activity.xml:22); a path (ir.module.module icon /base/static/...) is no icon name
FIELD_ICON = re.compile(r"""<field\s+name=["'](?:icon|\w+_icon)["'][^>]*>\s*([a-z][\w -]*?)\s*</field>""")
PY_ICON = re.compile(r"""["'](?:icon|\w+_icon)["']\s*:\s*["']((?:fa fa-|fa-|oi-)[a-z0-9][\w-]*)["']""")


def check_icons_py(ix, lines, added):
    """'icon': 'fa-truck' in Python (a client action, a notification, a values dict for a record) on 20+."""
    names = icon_set(ix.src) if ix is not None else None
    if not names:
        return []
    table, out = _table(), []
    for ln in sorted(added):
        code = lines[ln - 1] if 0 < ln <= len(lines) else ""
        if code.lstrip().startswith("#"):
            continue
        for m in PY_ICON.finditer(code):
            f = _value_finding(ln, m.group(1), table, "icon")
            if f:
                out.append(f)
    return out


def check_icons(ix, path, lines, added):
    names = icon_set(ix.src)
    if not names:
        return check_classes_old(ix.src, lines, added, path)
    table = _table()
    out = []
    for ln in sorted(added):
        code = lines[ln - 1] if ln <= len(lines) else ""
        if "<!--" in code:
            continue
        for m in FIELD_ICON.finditer(code):
            f = _value_finding(ln, m.group(1), table, "field icon")
            if f:
                out.append(f)
        old = [f"{p}-{n}" for p, n, _x in _attr_tokens(code) if n not in MODIFIERS and not re.fullmatch(r"\d{1,2}x", n)]
        if old:
            fix = ", ".join(f"{o} -> {table[o]}" for o in old if o in table)
            out.append((ln, "ERROR", "icon", f"{', '.join(old)}: Font Awesome / oi-<name> classes show nothing in this "
                        "Odoo version. Use icon=\"name\" on a <button>, <i class=\"oi\" data-icon=\"name\"/> elsewhere"
                        + (f" ({fix})" if fix else " (pick a name in addons/web/icons.py, searchable by its tags)")))
        for m in NAMED.finditer(code):
            n = m.group(1)
            # <field icon="icon"> (list: the field holding the icon, base ir_ui_menu_views.xml) or a widget's icon
            # option (card.properties icon="stat_0"): not drawn as data-icon
            if re.match(r"<field\b", code[code.rfind("<", 0, m.start()):]) and not m.group(0).startswith("data-icon"):
                continue
            if n not in names and n.removesuffix("_f") not in names and not n.startswith(("fa-", "oi-")) and n != "oi":
                # data-icon / a button's icon= show nothing: ERROR; icon= on a field is a widget option
                sure = m.group(0).startswith("data-icon") or "<button" in code
                out.append((ln, "ERROR" if sure else "WARN", "icon", f"icon '{n}' is not in this Odoo's icon set (addons/web/icons.py, "
                            "odoo_ui_icons): it shows nothing" + (f"; did you mean {table['fa-' + n]}?" if 'fa-' + n in table else "")))
    return out


# ── emoji-icon: an emoji drawn as an icon in UI markup. A user's single-page app (one plain JS file building HTML in
# template strings) put an emoji on every menu entry and button; the user called them "cartoon emoji". Odoo screens
# use the version's icon set. Only an emoji that starts an element's text, a button string, or an icon / textContent
# value: one inside a sentence is text, and a comment is no markup ──
EMOJI = ("(?:[\U0001F300-\U0001F64F\U0001F680-\U0001F6FF\U0001F900-\U0001F9FF\U0001FA70-\U0001FAFF\U0001F1E6-\U0001F1FF]"
         # BMP symbols drawn as emoji: only with the emoji selector U+FE0F, or the ones emoji by default (Unicode
         # Emoji_Presentation); a plain check mark, star or arrow is a typographic sign
         "|[\u2300-\u23ff\u2600-\u27bf\u2b00-\u2bff]\ufe0f"
         "|[\u231a\u231b\u23e9-\u23ec\u23f0\u23f3\u25fd\u25fe\u2614\u2615\u2648-\u2653\u267f\u2693\u26a1\u26aa\u26ab"
         "\u26bd\u26be\u26c4\u26c5\u26ce\u26d4\u26ea\u26f2\u26f3\u26f5\u26fa\u26fd\u2705\u270a\u270b\u2728\u274c\u274e"
         "\u2753-\u2755\u2757\u2795-\u2797\u27b0\u27bf\u2b1b\u2b1c\u2b50\u2b55])")
EMOJI_AT = re.compile(rf""">\s*({EMOJI})|\bstring\s*=\s*["']\s*({EMOJI})|\bicon\s*:\s*["'`]\s*({EMOJI})"""
                      rf"""|\b(?:textContent|innerText|innerHTML)\s*\+?=\s*["'`]\s*({EMOJI})""")


def check_emoji_icons(src, path, lines, added):
    if not added or not path.endswith((".xml", ".js")) or "/tests/" in path or "/static/lib/" in path:
        return []
    def blank(m):                                        # comments out, line numbers kept
        return re.sub(r"[^\n]", " ", m.group(0))
    text = "\n".join(lines)
    text = re.sub(r"<!--.*?-->", blank, text, flags=re.S) if path.endswith(".xml") else \
        re.sub(r"/\*.*?\*/|(?<![:\"'`\\/])//[^\n]*", blank, text, flags=re.S)
    if src and icon_set(src):
        use = ('<i class="oi" data-icon="name"/> (icon="name" on a <button>), a name of addons/web/icons.py: Font '
               "Awesome is gone in this version")
    else:
        use = '<i class="fa fa-name"/> (Font Awesome, shipped with web) or <i class="oi oi-name"/>'
    out, said = [], set()
    for m in EMOJI_AT.finditer(text):
        g = next(i for i in range(1, 5) if m.group(i))
        ln = text.count("\n", 0, m.start(g)) + 1
        label = re.split(r"[<\"'`$\n]", text[m.end(g):m.end(g) + 120], maxsplit=1)[0]
        label = re.sub(rf"^(?:{EMOJI}|[\u200d\ufe0f\U0001F3FB-\U0001F3FF\s])+", "", label).strip()   # a ZWJ sequence: one emoji
        if ln not in added or ln in said or len(label.split()) > 4:     # a sentence that starts with an emoji is text
            continue
        # a knowledge article's icon is an emoji by design (knowledge.article.icon; knowledge article_plugin.js
        # `icon: "📄"` next to articleId)
        if g == 3 and re.search(r"article", text[max(0, m.start() - 300):m.end() + 300], re.I):
            continue
        if g == 1:
            before = text[:m.start()]
            tag = re.search(r"<([\w.:-]+)([^<>]*)$", before)
            # a record's value (<field name="content">, a mail body) is data, an e-mail template has no icon font:
            # only views / templates / pages (field arch). Core 17 to 20 has emoji there as big empty-state pictures
            # (<span class="fs-1">, o-EmojiPicker-empty), never on a button or menu: alone, an emoji counts there only.
            # Read up to the emoji (its own <field name="icon">🔑 included), the whole file before it: an article
            # body runs past 20000 characters (esg article data). A template rendered as an article body
            # (knowledge_article_user_onboarding) is content too
            upto = text[:m.start(g)]
            field = re.findall(r"<field\b[^>]*\bname=[\"'](\w+)[^>]*(?<!/)>|</field>", upto)
            tpl = re.findall(r"<template\b[^>]*\bid=[\"']([\w.]+)|</template>", upto)
            if (field and field[-1] and field[-1] != "arch") or (tpl and tpl[-1] and re.search(r"mail|digest|article", tpl[-1])):
                continue
            # html_editor's banner draws its icon as an emoji (banner_plugin.js insertBanner(..., "💡", ...))
            if tag and "o_editor_banner_icon" in tag.group(2):
                continue
            if not label and not (tag and (tag.group(1).lower() in ("button", "a", "li", "label", "summary", "option", "th")
                                           or re.search(r"icon|btn|nav|menu|tab", tag.group(2), re.I))):
                continue
        said.add(ln)
        out.append((ln, "WARN", "emoji-icon", f"{m.group(g)} used as an icon" + (f" ({label!r})" if label else "")
                    + f": emoji draw differently on every system and look out of place on an Odoo screen; use this "
                    f"version's icon set: {use}"))
    return out
