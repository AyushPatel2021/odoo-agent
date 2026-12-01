"""The tool card: the short text that tells any AI agent when and how to use odoo-agent."""

# the verification steps, ONE text for every agent (the card in Codex's AGENTS.md and other agents' global
# instructions; skills/odoo/SKILL.md repeats it)
VERIFY = """Check what the change needs, on the FINAL code (after your last change; nothing else will remind you):
odoo-check for every change; odoo-agent test <module> (MCP: odoo_test) when the module has tests; odoo-agent try
<module> (odoo_try: installs it on the card db, opens views, presses buttons, runs crons) for a new module or a view /
data change; for a new module and after a view / JS / portal change also odoo-agent screens <module> (odoo_ui
do=screens). Not try or screens for a one-line Python fix."""

CARD = """Use `odoo-agent` (installed) INSTEAD of grep / cat / sed for Odoo lookups: it reads the real source
of this Odoo version + project, filtered to what the db has installed plus a module being built and its manifest
depends (every module: all_modules=true in the MCP tools, `-d all` in the shell); it is never wrong about names.
  odoo-agent map [module]            one page: models, overrides, menus, actions, buttons, crons, routes, views
  odoo-agent show <model.member>     exact code of a field/method, every override in super() order
             show <xml_id | JsName | path/file.py:123>   a view/record, a JS component or function (your own
                                      scripts too: instead of grep -C / sed -n on a .js), the unit around a line
  odoo-agent outline <file>          what is in a file with line ranges (instead of reading it whole)
  odoo-agent where <model> [field]   what exists; NOT FOUND means it does not exist (do not invent it)
  odoo-agent uses <model.member>     every use, certain / ambiguous;  trace <model.method | menu>  click -> code
  odoo-agent query <model> "[domain]" f1,f2   real data, read-only;  impact   what your diff touches and breaks
  odoo-agent example <pattern words>  HOW core writes a pattern in THIS version (a cron, a settings field, a header
                                      button, access rows, red list rows, a record rule, a wizard, a report), with
                                      file:line, in one call: use it before any grep of the source for an example
Native tools: when odoo_show / odoo_where / odoo_fields / odoo_map / odoo_uses / odoo_trace are in your tool list
(the `odoo` MCP server), call them directly: same answers, no shell.
Which element of a screen the user means, and which module adds it: odoo_render <model> <view type>.
Who really sends mail / runs a cron on a model, and as which user: odoo_senders <model>.
If it worked in an older Odoo version, compare: odoo_compare (or `odoo-agent compare 19 . <model.method>`).
Check your work before you answer: wrote files? odoo_verify with NO arguments checks every changed file (a new
module included); a patch answer? odoo_verify with the diff. It finds what crashes in THIS Odoo version (APIs that do
not exist here, old access files, view schema errors), missing view fields, broken paths, missing depends.
""" + VERIFY + """
Studio fields (x_studio_*, x_*) live only in the database: `odoo-agent where <model> <x_field>` shows them.
Never write a model, field, method or xml id you have not seen in odoo-agent output or in a file you opened.
Nothing checks for you: after your work run these checks yourself and report their output.
Check only what this session changed (its files, the modules it touched); a whole module or project only when the user
asks. Ignore findings in code you did not change, unless the user asked, your change depends on it or breaks it."""
