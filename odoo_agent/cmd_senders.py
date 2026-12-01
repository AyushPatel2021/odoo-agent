"""`senders`: what ACTUALLY sends mail / runs on a model in this project, and as whom.

  odoo-agent senders <model>                    e.g. senders account.move
    crons on the model (with the user they run as: no user_id = the superuser, whose partner is OdooBot),
    methods that send mail (send_mail / message_post ... and whether they pass an author), mail templates of
    the model, and what subscribes followers. Project code first; standard modules the project does not depend
    on are flagged, so a look-alike feature (a red herring) is easy to rule out.
"""
import re

from . import project
from .cmd_where import chain_models, own_classes
from .verify import _tree, _walk, closure

SEND = re.compile(r"\.(send_mail|message_post|message_post_with_source|_message_log|message_notify|_send_mail|send_mail_batch)\(")
SUBSCRIBE = re.compile(r"\.(message_subscribe|_message_subscribe|_insert_followers)\(|['\"]message_follower_ids['\"]")


def _records(ix, rec_model, model):
    """(xid, module, file, line, fields{name: (text, ref, eval)}) of rec_model records bound to `model`."""
    ref = "model_" + model.replace(".", "_")
    out = []
    files = [f for (f,) in ix.q("""select distinct r.file from records r join active a using(root, module)
                                  where r.model = ?""", (rec_model,))]
    for f in files:
        tree = _tree(open(f, encoding="utf-8", errors="ignore").read().split("\n"))
        for rec in (n for n in _walk(tree or {"kids": []}) if n["tag"] == "record" and n["attrs"].get("model") == rec_model):
            fields = {k["attrs"].get("name"): (k["text"].strip(), k["attrs"].get("ref", ""), k["attrs"].get("eval", ""))
                      for k in rec["kids"] if k["tag"] == "field"}
            mref = fields.get("model_id", ("", "", ""))[1]
            if mref.split(".")[-1] == ref:
                mod = next((r[0] for r in ix.q("select module from records where file = ? limit 1", (f,))), "?")
                out.append((rec["attrs"].get("id"), mod, f, rec["line"], fields))
    return out


def run(ix, args):
    if not args:
        raise SystemExit(__doc__)
    model = args[0]
    proj_mods = {m for m, root in ix.root_of.items() if not project.is_core(root, ix.src)}
    used = set()
    for m in proj_mods:
        used |= closure(ix, m)
    tag = lambda mod: ("   <- PROJECT" if mod in proj_mods else ("" if mod in used else
                       f"   (module {mod} is NOT a dependency of any project module: likely not what runs here)"))
    print(f"# what sends mail / runs on {model} (project first)")
    crons = _records(ix, "ir.cron", model)
    unused = [c for c in crons if c[1] not in used and c[1] not in proj_mods]
    crons = [c for c in crons if c not in unused]
    print(f"\ncrons on {model} ({len(crons)} in modules this project uses; {len(unused)} more in modules it does not use, hidden):")
    for xid, mod, f, line, fields in sorted(crons, key=lambda c: c[1] not in proj_mods)[:8]:
        user = fields.get("user_id", ("", "", ""))[1] or "base.user_root (the superuser, partner OdooBot: default)"
        code = " ".join(fields.get("code", ("", "", ""))[0].split())[:90]
        print(f"  {mod}.{xid}  {ix.rel(f)}:{line}  runs as {user}: {code}{tag(mod)}")
    print(f"\nmethods of {model} that send mail or post messages:")
    for model_name in chain_models(ix, model)[:1]:
        rows = own_classes(ix, model_name)
        hits = []
        for _id, mod, _k, _p, f, start, end, _d in rows:
            lines = open(f, encoding="utf-8", errors="ignore").read().split("\n")[start - 1:end]
            for i, text in enumerate(lines, start):
                if SEND.search(text):
                    call = " ".join(t.strip() for t in lines[i - start:i - start + 4])
                    author = "passes author_id" if "author_id" in call else "NO author_id: the author is the RUNNING user (OdooBot when a cron runs it)"
                    hits.append((mod not in proj_mods, f"  {mod}  {ix.rel(f)}:{i}  {text.strip()[:90]}  [{author}]{tag(mod)}"))
        hits = [h for h in hits if "NOT a dependency" not in h[1]]
        for _k, h in sorted(hits)[:8]:
            print(h)
    templates = [t for t in _records(ix, "mail.template", model) if t[1] in used or t[1] in proj_mods]
    print(f"\nmail templates of {model} ({len(templates)}): (name, from)")
    for xid, mod, f, line, fields in sorted(templates, key=lambda c: c[1] not in proj_mods)[:10]:
        print(f"  {mod}.{xid}  '{fields.get('name', ('',))[0][:50]}'  from {fields.get('email_from', ('?',))[0][:50] or '?'}{tag(mod)}")
    print(f"\nwhat subscribes followers on {model} (project code):")
    for _id, mod, _k, _p, f, start, end, _d in own_classes(ix, model):
        if mod not in proj_mods:
            continue
        lines = open(f, encoding="utf-8", errors="ignore").read().split("\n")[start - 1:end]
        for i, text in enumerate(lines, start):
            if SUBSCRIBE.search(text):
                print(f"  {mod}  {ix.rel(f)}:{i}  {text.strip()[:110]}")
    print("\nnote: email_from on a template only sets the sender ADDRESS; it subscribes nobody and does not set the "
          "message author. Followers get replies; anyone not subscribed does not.")
