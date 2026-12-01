# How it works

1. **Look it up first.** An index of your project's real addons path (core, enterprise, custom), filtered to the
   modules installed in your database, answers in about a second: does this model, field, method, view or XML id
   exist, what is its signature, who overrides it, in which order.
2. **See the live truth.** Read-only access to your database: the final view after every inheritance, Studio fields,
   access rights, record rules, menus and real data.
3. **Check like a reviewer.** `odoo-check` checks the lines that changed: version breakers (errors), senior Odoo
   rules (warnings), missing access rows, files not registered in the manifest, broken dependencies.
4. **Use it like a user.** `try` installs the module on the project's database and uses it: every view, report,
   button, cron and public route, the customer and employee pages, then an upgrade. Everything it does there is rolled
   back at the end; only the module's install stays.
5. **Prove the fix.** `impact` shows what a change touches and breaks, and `verify --patch` judges a proposed diff
   before it is applied, so a fix lands where the value really goes wrong.

The skill has the agent run the checks that fit the change and show their real output before it says done:
`odoo-check` always, `test` when the module has tests, `try` and `screens` for a new module or a view, data or JS
change.

## Privacy and safety

- The index and every check run locally. odoo-agent does not send your code anywhere; your agent talks to its model as
  it always does.
- The database look-ups (`sheet`, `query`, `why`) are read-only.
- `try`, `test` and `screens` run on the project's one database (the card's `db`). Their test users, test records,
  page visits, button presses, cron runs and route calls are rolled back at the end; only the install or upgrade of the
  module stays. No mail leaves a run.
- What the agent may do in a folder is set in its card (`allow:`, the panel's Permissions page): Claude Code asks you
  before the actions it leaves out, and odoo-agent's own `try`, `test` and `screens` refuse to run when they are
  switched off.
- The installer changes only agent settings (after asking) and links in your PATH, each backed up first.
