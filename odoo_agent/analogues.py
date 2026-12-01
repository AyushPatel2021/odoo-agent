"""Closest core modules to a request: before designing a new module, read how this checkout already does the
same job or talks to the same outside service (read sms_twilio before writing a Twilio caller). Generic: the request's words are matched against every core module's technical name, manifest
(name, summary, category, description), the models it defines and the outside hosts its Python calls. Typos are
matched to the nearest known word ("twillio" -> twilio), each model's own label names the record types a module
defines ("Lot/Serial" is stock.lot). The per-module documents are cached next to the index and rebuilt when a
module changes, so a lookup takes well under a second.

  find(ix, text, limit=6) -> [{"module", "path", "title", "why", "score"}]
  lines(ix, text, limit=6) -> printable lines (for the brief and `odoo-agent example --modules`)
"""
import ast
import collections
import difflib
import hashlib
import json
import math
import os
import re
import subprocess

from . import project

STOP = set("""a about after again all also an and any are as at be because been before being both but by can could did
do does doing done each else every few first for from get give go going good had has have he her here him his how i if in
into is it its just know let like make many may me more most must my need needs new no not now of on once only or other
our out over own plan please prefer same see she should show so some such take tell than that the their them then there
these they thing things this those through to too under until up us use used using very want was way we well were what
when where which while who why will with would yes you your odoo module modules model models field fields data create
created creating okay ok hi hello also everything something etc based different type types all
# everyday verbs and fillers: they name no feature, yet some module title or wizard label happens to hold them
able about above across add after again against already always am another anyone anything around ask back best
better big come comes check choose choosing day days done down easy even ever every fast find fine full gets
give given gives going got great help high however just keep kind last later less little long look low made
main many might much never next nothing one ones only open part per person put quick rather real really
right same say second set several since small someone soon start still sure take taking than thank thanks till
 today too try two upon various via vs want wants way week whole within without work works write
writing wrong year""".split())
HOST_NOISE = {"www", "api", "com", "org", "net", "io", "co", "odoo", "localhost", "example", "http", "https", "html"}
SKIP_PREFIX = ("test_", "l10n_", "theme_", "hw_")
CENTRAL = 20                    # central words of the request looked up (each yields at most one module)
MIN_FIT = 2.0                   # a word only in a description (or among 100 models) does not make an owner
CONTEXT = 0.5                   # weight of the request's other words a candidate owner also matches
COVER_N = 30                    # key words of the request whose coverage scales the final score
COVER = 3.0
GENERIC = 0.08                  # a word in more than this share of modules is context, never a concept
RECORD = 6.0                    # weight of a record type the request names
CORE = 0.9                      # modules under more than this share of all modules (base, mail): no record owner
HUB = 0.6                       # an ancestor of more than this share of all modules is a hub
STRUCT = ("phrases", "name", "hosts", "models", "title")   # what a module IS; its description is not
STRONG = 6.0                    # an owner this clear (name + title, or name + host) needs no context
COMMON = 0.03                   # a word in more modules than this (customer) never stands alone
DOC_FORMAT = 4                  # bump when docs() output changes: rebuilds the cache
WEIGHTS = {"phrases": 4.0, "name": 3.0, "hosts": 3.0, "models": 2.0, "title": 2.0, "desc": 1.0}


def words(text):
    return re.findall(r"[a-z][a-z0-9]+", text.lower())


def stem(w):
    """invoice / invoices / invoicing -> invoic; deliveries -> delivery (crude, but the same on both sides)."""
    for suf in ("ies", "ing", "ed", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 4 and not w.endswith("ss"):
            w = w[:-len(suf)] + ("y" if suf == "ies" else "")
            break
    return w[:-1] if w.endswith("e") and len(w) > 4 else w


def terms(text):
    return {stem(w) for w in words(text) if w not in STOP}


def _manifest(path):
    try:
        return ast.literal_eval(open(os.path.join(path, "__manifest__.py"), encoding="utf-8").read())
    except (OSError, ValueError, SyntaxError):
        return {}


def _grep(roots, pattern):
    """{module dir: {(file, line, match)}} for an extended regex over the (non-test) Python of these roots."""
    out = collections.defaultdict(set)
    for root in roots:
        r = subprocess.run(["grep", "-rIonE", "--include=*.py", pattern, root], capture_output=True, text=True)
        for line in r.stdout.splitlines():
            path, _, rest = line.partition(":")
            num, _, hit = rest.partition(":")
            rel = os.path.relpath(path, root).split(os.sep)
            if len(rel) > 1 and "tests" not in rel and num.isdigit():
                out[os.path.join(root, rel[0])].add((path, int(num), hit))
    return out


def docs(ix):
    """Per core module: the text fields scored by find(); cached per checkout, keyed on the modules' signatures."""
    rows = [r for r in ix.q("select root, name, path, sig from modules order by root, name") if project.is_core(r[0], ix.src)]
    key = hashlib.sha1(json.dumps([DOC_FORMAT, rows]).encode()).hexdigest()
    from .index import db_path
    cache = db_path(ix.src or "|".join(ix.roots))[:-len(".sqlite")] + "-analogues.json"
    try:
        data = json.load(open(cache))
        if data.get("key") == key:
            return data["docs"]
    except (OSError, ValueError):
        pass
    models, spans = collections.defaultdict(set), collections.defaultdict(list)
    for root, module, model, file, line, end in ix.q("select root, module, model, file, line, end from classes where kind='define'"):
        models[(root, module)].add(model)
        spans[file].append((line, end, model))
    roots = sorted({r[0] for r in rows})
    hosts = _grep(roots, r"https?://[A-Za-z0-9.-]+\.[a-z]{2,}")
    labels = _grep(roots, r"_description = ['\"][^'\"]+")
    out = []
    for root, name, path, _sig in rows:
        if name.startswith(SKIP_PREFIX) or "_test" in name:
            continue
        man = _manifest(path)
        if not man or man.get("installable") is False:
            continue
        # each model's own label (`_description` inside its class): "Lot/Serial" is stock.lot
        records = sorted({(m, re.split(r"['\"]", hit, 1)[-1]) for file, num, hit in labels.get(path, ())
                          for st, en, m in spans.get(file, ()) if st <= num <= en})
        out.append({"module": name, "records": records, "path": project.rel(path, ix.src), "title": str(man.get("name", "")),
                    "summary": str(man.get("summary", "")), "category": str(man.get("category", "")),
                    "desc": str(man.get("description", ""))[:1500], "models": sorted(models[(root, name)]),
                    "depends": man.get("depends", []),
                    "labels": sorted(re.split(r"['\"]", x[2], 1)[-1] for x in labels.get(path, ())),
                    "hosts": sorted({h[2].split("//", 1)[-1].lower() for h in hosts.get(path, ())
                                     if "//localhost" not in h[2] and "//127." not in h[2]})})
    try:
        json.dump({"key": key, "docs": out}, open(cache, "w"))
    except OSError:
        pass
    return out


def _fields(d):
    return {"name": terms(d["module"].replace("_", " ")),
            "hosts": {stem(p) for h in d["hosts"] for p in h.split(".") if p not in HOST_NOISE and len(p) > 2},
            "models": terms(" ".join(d["models"] + d["labels"]).replace(".", " ").replace("_", " ")),
            "title": terms(f"{d['title']} {d['summary']} {d['category']}"),
            "desc": terms(d["desc"]),
            # two-word names ("credit note", "serial number", "meeting room") from titles and record labels
            "phrases": pairs(" | ".join([d["module"].replace("_", " "), d["title"], d["summary"]] + d["models"] + d["labels"]))}


def pairs(text):
    out = set()
    for chunk in re.split(r"[|.,:;()/]", text.lower()):
        ws = [stem(w) for w in words(chunk) if w not in STOP]
        out |= {f"{a} {b}" for a, b in zip(ws, ws[1:])}
    return out


_FIELDS = {}


def _all_fields(ix):
    ds = docs(ix)
    key = id(ds) if not ds else (ds[0]["module"], len(ds), ds[-1]["path"])
    if key not in _FIELDS:
        _FIELDS.clear()
        _FIELDS[key] = [_fields(d) for d in ds]
    return ds, _FIELDS[key]


def find(ix, text, limit=6):
    """Per concept of the request (repeated, rare in module text, and clearly owned by some module), the core
    module that OWNS it: in its technical name, its manifest title / summary, a record type it defines ("serial":
    stock.lot "Lot/Serial"), a host it calls; the module the others build on wins over its add-ons, ties go to
    the module that also matches the request's other words. Modules owning several concepts, and whose whole
    text covers more of the request, rank first. Words found only in descriptions are never concepts."""
    ds, fields = _all_fields(ix)
    n = len(ds) or 1
    df = collections.Counter(t for f in fields for t in set().union(*(f[k] for k in STRUCT)))
    asked = collections.Counter(stem(w) for w in words(text) if w not in STOP and stem(w) not in STOP)
    asked.update(p for chunk in re.split(r"[\n.,:;!?()]", text) for p in pairs(chunk))
    vocab = sorted(t for t in df if " " not in t)
    for t in [t for t in asked if t not in df and " " not in t and len(t) >= 5]:
        # other word form ("deliver" -> delivery), else a typo ("twillio" -> twilio)
        forms = [u for u in vocab if u.startswith(t) and len(u) <= len(t) + 3]
        near = [max(sorted(forms), key=df.get)] if forms else difflib.get_close_matches(t, vocab, n=1, cutoff=0.85)
        if near:
            asked[near[0]] += asked.pop(t)
    # how generic a word is comes from ALL module text (descriptions included: "team", "company" are everyday
    # business words there); only words that also name something (structured fields) can be concepts
    df_all = collections.Counter(t for f in fields for t in set().union(*f.values()))
    idf = {t: math.log(n / df_all[t]) for t in asked if t in df}
    context_words = set(idf)
    top = max(idf.values(), default=1) or 1
    avg_models = sum(len(f["models"]) for f in fields) / n or 1
    by_name = {d["module"]: d for d in ds}
    memo = {}

    def ancestors(m, seen=()):
        if m not in memo:
            deps = set(by_name[m]["depends"]) if m in by_name else set()
            memo[m] = deps.union(*(ancestors(x, seen + (m,)) for x in deps if x not in seen))
        return memo[m]

    # a hub sits under most modules (base, mail, portal): it owns a word only through its name or title, never
    # through its record types or hosts; a module defining 100+ models owns none of them in particular
    under = collections.Counter(a for m in by_name for a in ancestors(m))
    owns = collections.defaultdict(dict)                 # word -> {module index: how well it owns the word}
    for i, (d, f) in enumerate(zip(ds, fields)):
        hub = under[d["module"]] > HUB * n
        for k, w in WEIGHTS.items():
            if k in STRUCT and not (hub and k not in ("name", "title", "phrases")):
                w = w / max(1.0, len(f[k]) / (3 * avg_models)) ** 0.5 if k == "models" else w
                for t in f[k] & idf.keys():
                    owns[t][i] = owns[t].get(i, 0) + w
        # a record type the module defines, named by the request ("serial": stock.lot "Lot/Serial", "portal":
        # portal.entry): the shorter its label, the more it is exactly that thing. Not for the modules under
        # nearly everything (base, mail): their hundreds of records (publisher_warranty.contract) are incidental
        if under[d["module"]] <= CORE * n:
            best = {}
            for _model, label in d["records"]:
                lt = terms(label)
                for t in lt & idf.keys():
                    best[t] = max(best.get(t, 0), RECORD * (0.5 + 0.5 / len(lt)))
            for t, w in best.items():
                owns[t][i] = owns[t].get(i, 0) + w
    # the request's concepts: repeated, rare in module text, and clearly owned by some module
    central = sorted((t for t in idf if df[t] <= GENERIC * n and max(owns[t].values(), default=0) >= MIN_FIT),
                     key=lambda t: (-min(asked[t], 4) * idf[t] * max(owns[t].values()) ** 0.5, t))[:CENTRAL]

    # each concept goes to its best owner; a module owning several of the request's concepts (repair: repair and
    # repair order) ranks above one that owns a single word
    owned = {}
    for t in central:
        cands = []
        for i, own in owns[t].items():
            if own >= MIN_FIT:
                f = fields[i]
                context = sum(idf[o] / top for o in context_words if o != t and any(o in f[k] for k in STRUCT))
                # alone, a word names a module only when the module is clearly about it (name and title, or the
                # service it calls: twilio); else it needs the request's other words too (customer, serial)
                if context or (own >= STRONG and df[t] <= COMMON * n):
                    cands.append((own + CONTEXT * context, ds[i], f))
        # the module the others build on owns the word (sale_commission, not pos_sale_commission; stock, the
        # origin of serial numbers, not the field service add-on that also says "serial" in its title)
        # (measured: requiring the ancestor to own it as well as the add-on loses stock for "serial")
        owners = {c[1]["module"] for c in cands}
        cands = [c for c in cands if not ancestors(c[1]["module"]) & owners]
        if cands:
            score, d, f = max(cands, key=lambda c: (c[0], c[1]["module"]))
            entry = owned.setdefault(d["module"], [0.0, d, f, []])
            entry[0] += score * idf[t] * min(asked[t], 4) ** 0.5
            entry[3].append(t)
    # how much of the request the module's whole text covers (descriptions included): the AI voice module that
    # also speaks of calls, leads and activities beats a planning app that only shares the word "plan"
    key_words = sorted(asked, key=lambda t: (-min(asked[t], 4) * math.log(n / max(df_all[t], 1)), t))[:COVER_N]
    weight = sum(math.log(n / max(df_all[t], 1)) for t in key_words) or 1

    def cover(f):
        return sum(math.log(n / max(df_all[t], 1)) for t in key_words if any(t in v for v in f.values())) / weight

    picked = sorted(((round(sc * (1 + COVER * cover(f)), 1), d, {k: [o for o in central if o in f[k]] for k in WEIGHTS}, ts)
                     for sc, d, f, ts in owned.values()), key=lambda p: (-p[0], p[1]["module"]))
    # the modules the request names (hr_maintenance) or whose models it extends (maintenance.equipment) come first;
    # then only their family: a word match elsewhere ('asset': website's theme.ir.asset, 'company': auth_ldap) is
    # another meaning of a common word
    named = [by_name[m] for m in dict.fromkeys(re.findall(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b", text.lower()))
             if m in by_name]
    defines = {m: d for d in ds if under[d["module"]] <= HUB * n for m in d["models"]}
    named += [defines[m] for m in dict.fromkeys(re.findall(r"\b[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+\b", text.lower()))
              if m in defines]
    named = list({d["module"]: d for d in named if under[d["module"]] <= HUB * n}.values())
    if named:
        names = {d["module"] for d in named}
        kin = names.union(*(ancestors(m) for m in names)) | {m for m in by_name if ancestors(m) & names}
        rank = {p[1]["module"]: p for p in picked}
        picked = [rank.get(d["module"]) or (0, d, {}, []) for d in named] + \
            [p for p in picked if p[1]["module"] in kin - names and under[p[1]["module"]] <= HUB * n]
    picked = picked[:limit]
    said = {}
    for w in words(text):
        said.setdefault(stem(w), w)
    out = []
    for score, d, hits, ts in picked:
        for_ = ", ".join(f"'{' '.join(said.get(x, x) for x in t.split())}'" for t in ts[:3])
        own = [m for m in d["models"] if re.search(rf"(?<![\w.]){re.escape(m)}(?![\w])", text.lower())]
        for_ = f"for {for_}" if for_ else (f"defines {', '.join(own[:3])}, which the request names" if own
                                           else "named by the request")
        why = [f"{for_}: {d['title']}" + (f": {d['summary']}" if d["summary"] else "")]
        called = [h for h in d["hosts"] if any(t in h for t in hits.get("hosts", []))]
        if called:
            why.append("calls " + ", ".join(called[:2]))
        # the record types that made it the owner ("stock.lot (Lot/Serial)"), else its models named like the request
        recs = [f"{m} ({label})" for m, label in d["records"] if terms(label) & set(ts)]
        ms = recs or [m for m in d["models"] if terms(m.replace(".", " ").replace("_", " ")) & set(hits.get("models", []))]
        if ms:
            why.append("models " + ", ".join(ms[:3]) + (f" (+{len(ms) - 3})" if len(ms) > 3 else ""))
        matched = sorted({t for v in hits.values() for t in v})
        if matched:
            why.append("matches " + ", ".join(matched[:6]))
        out.append({"module": d["module"], "path": d["path"], "title": d["title"], "why": re.sub(r"\s*[\u2013\u2014]\s*", ": ", "; ".join(why)), "score": round(score, 1)})
    return out


def lines(ix, text, limit=6):
    found = find(ix, text, limit)
    if not found:
        return []
    return (["closest core modules (read how each does it before designing; `odoo-agent map <module>` lists its parts):"]
            + [f"   {f['module']} ({f['path']}): {f['why']}" for f in found])


# ── the core files to read per part before writing it: a strong model reads 13 to 30 whole core files (the closest
# modules' security xml, mail templates, portal / webhook controllers, crons, settings) before its first write, a small
# one 0 to 3. The parts the requests build, each with 2 to 3 files of this checkout: the closest modules' own file first,
# then a core file that shows the part well ──
PART_ASKS = {
    "security": r".",                                                     # every module has access rights
    "data": r"\b(e-?mails?|mail(ed|s)?|templates?|notif\w*)\b",
    "controllers": r"\b(portal|website|webhooks?|callbacks?|controllers?|routes?|endpoints?|my account|apis?|twill?io|"
                   r"whatsapp|sms|payment provider)\b",
    # "reminder (days)" names a delay setting, not a job (a module with no cron was sent to read a cron example)
    "cron": r"\b(crons?|schedul\w*|daily|weekly|monthly|every (day|week|month|hour|night)|remind(?:ers?)?\b(?!\s*\((?:days?|hours?)\))|escalat\w*|"
            r"automatic\w*|each month|of the month)\b",
    "settings": r"\b(settings?|configur\w*)\b",
}
PART_FALLBACK = {
    "security": ["addons/crm/security/crm_security.xml", "addons/hr_expense/security/hr_expense_security.xml"],
    "data": ["addons/sale/data/mail_template_data.xml", "addons/hr_expense/data/mail_templates.xml"],
    "controllers": ["addons/sale/controllers/portal.py", "addons/sms_twilio/controllers/controllers.py"],
    "cron": ["addons/sale/data/ir_cron.xml", "addons/mail/models/mail_mail.py"],
    "settings": ["addons/crm/models/res_config_settings.py", "addons/sale/models/res_config_settings.py"],
}

PART_BEST = {"security": r"_security\.xml$", "data": r"mail_template", "controllers": r"^(portal|main|controllers)\.py$",
             "cron": r"cron", "settings": r"."}           # the file that shows the part best, among the closest modules'


def parts_of(text):
    """The parts a module for these requests builds (security always)."""
    return [p for p, pat in PART_ASKS.items() if re.search(pat, text, re.I)]


def _part_candidates(moddir, part):
    def ls(sub, ext):
        d = os.path.join(moddir, sub)
        return sorted(os.path.join(d, f) for f in (os.listdir(d) if os.path.isdir(d) else []) if f.endswith(ext))

    def has(path, needle):
        try:
            return needle in open(path, encoding="utf-8", errors="ignore").read()
        except OSError:
            return False
    if part == "security":
        return sorted(ls("security", ".xml"), key=lambda f: not f.endswith("_security.xml"))
    if part == "data":
        return [f for f in ls("data", ".xml") if has(f, '"mail.template"')]
    if part == "controllers":
        # a /my customer portal first (a public group site, mail_group's portal.py, was the example for one)
        return sorted((f for f in ls("controllers", ".py") if not f.endswith("__init__.py")),
                      key=lambda f: (not has(f, "CustomerPortal"), not f.endswith("portal.py")))
    if part == "cron":
        return sorted((f for f in ls("data", ".xml") if has(f, '"ir.cron"')), key=lambda f: "cron" not in f) + \
            [f for f in ls("models", ".py") if has(f, "_commit_progress")]
    # a setting kept in ir.config_parameter / on the company first, not website's fields related to the website
    return sorted((f for f in ls("models", ".py") + ls("wizard", ".py") if f.endswith("res_config_settings.py")),
                  key=lambda f: not has(f, "config_parameter="))


def _shows(part, path):
    """The file shows the part the usual way (sorting only: a part with no such test keeps its order)."""
    try:
        t = open(path, encoding="utf-8", errors="ignore").read()
    except OSError:
        return False
    if part == "controllers":
        return "CustomerPortal" in t
    if part == "settings":
        return t.count("config_parameter=") >= max(1, t.count("related="))
    return True


def part_files(ix, text, parts=None, limit=3):
    """{part: [paths relative to the checkout]}: per part the request builds, the closest core modules' own file for it
    (at most 2), then the fallback that shows it, `limit` in all."""
    src = ix.src or ""
    found = find(ix, text, limit=8)
    out = {}
    for part in parts or parts_of(text):
        own = [f for m in found for f in _part_candidates(os.path.join(src, m["path"]), part)[:1]]
        own = sorted(own, key=lambda f: not re.search(PART_BEST[part], os.path.basename(f)))[:2]
        rest = [os.path.join(src, f) for f in PART_FALLBACK[part] if os.path.isfile(os.path.join(src, f))]
        # the file offered first must show the part the usual way: a public group site (mail_group's portal) was the
        # example for a /my customer page, website's settings (fields related to the website) for a company setting
        ranked = sorted(own + rest, key=lambda f: not _shows(part, f))
        out[part] = list(dict.fromkeys(project.rel(f, src) for f in ranked))[:limit]
    return out
