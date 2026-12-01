# The panel

`odoo-agent panel` opens a local page in your browser (127.0.0.1, this machine only) for everything odoo-agent
does; every part of it is also a command (below). It follows your system's light or dark mode.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../assets/readme/panel-overview-dark.webp">
    <img src="../assets/readme/panel-overview-light.webp" alt="The panel's overview: project folders, Odoo versions, databases, AI agents and what still needs a decision" width="100%">
  </picture>
</p>

**First start.** A short setup scans the machine (the Python with Odoo's packages, PostgreSQL, Chrome, your Odoo
checkouts and AI agents), asks which checkout and enterprise folder to use per Odoo version, which parts each agent
gets, and shows every file it will change before anything is written. Each changed file is backed up.

**Projects.** Every project folder and its modules, grouped by Odoo version. A project's **card** holds the database
it runs on (pick one or create a new one), the Python, the module identity (author, website, license), how tests are
written and your house rules in plain words. On a module: run `try`, `test`, `screens` or `check`.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../assets/readme/panel-project-dark.webp">
    <img src="../assets/readme/panel-project-light.webp" alt="A project folder: its database, modules, how to run it and which agents are on" width="100%">
  </picture>
</p>

**Permissions.** Per folder: what the agent may do there (start servers, install and upgrade, make test records, run
try / test / screens, create or drop databases, commit and push). By default it may build and test, but not commit,
push or create and drop databases. Allowed actions are pre-approved in Claude Code for that folder, the others wait for
your OK, and odoo-agent's own try, test and screens refuse to run when you switched them off.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../assets/readme/panel-permissions-dark.webp">
    <img src="../assets/readme/panel-permissions-light.webp" alt="Permissions of a project: what the agent may do there" width="100%">
  </picture>
</p>

**AI agents.** One switch per part for Claude Code, Codex and Antigravity CLI: the native tools and Codex's tool card.
And one switch for the whole machine: odoo-agent works only in folders with a card (the default), or everywhere.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../assets/readme/panel-agents-dark.webp">
    <img src="../assets/readme/panel-agents-light.webp" alt="AI agents: the look-up tools per agent" width="100%">
  </picture>
</p>

**Odoo Lens.** A bookmark for any Odoo 17 to 20 page: point at an element and click to copy what your agent needs
about it (its component, view, template and a tested xpath, plus the identifiers that apply: the view, the window
action, the record, the active filters and group-bys, the search view, the menu path, the button, tab and named group,
and the dropdown it sits in, like the gear Actions menu). Alt+click copies
only the xpath (Studio's form: the nearest named node, then steps like `group[1]`). Ctrl+click (Cmd+click on a Mac) copies only the bare technical name of
what you point at: a field (`partner_id`), a button (`action_confirm`, or the action's xml id
`sale.action_view_invoice`), a statusbar value (`sale`), a tab (`order_lines`), a group (its name; a group's title gives the group; a group with no name gives the view instead), a separator or label (its name or text), a
menu's xml id (app tiles, the app name, nested menus too), a search filter (`my_quotation`), a group-by's field
(`user_id`), a search panel field, the search view's xml id (on the search bar), a list column (`product_and_description`),
a chatter part (`Chatter.sendMessage`, `Followers.button`) or the message / activity behind it (`mail.message,12`),
the form view's xml id anywhere else on a form (`sale.view_order_form`), the view's xml id on an empty list or
kanban, the record on a kanban card (`sale.order,42`), or on a website page the field, block or template. The Ctrl+click never reaches the page: no new tab opens. It runs in your browser tab and sends nothing anywhere else: the only call is a read-only lookup of xml ids on that Odoo page's own server.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../assets/readme/panel-picker-dark.webp">
    <img src="../assets/readme/panel-picker-light.webp" alt="Odoo Lens: the picker bookmark and its keys" width="100%">
  </picture>
</p>

**Databases** lists your PostgreSQL databases per version, with the project card that uses each. A database a card
uses, or whose name looks like a production copy, cannot be dropped. **Odoo versions** sets the checkout and
enterprise folder per version. **Settings** cleans stale cache files and removes odoo-agent everywhere.

## Everything in the panel is also a command

Use the panel, the terminal, or both: they read and write the same files.

| In the panel | Command |
|---|---|
| Setup (first start), Run setup again, Install everything | `./install.sh` (`--yes` takes every default, `--dry-run` shows the changes) |
| Odoo versions: checkout per version | `odoo-agent setup odoo <major> <checkout path>` |
| Odoo versions: enterprise folder, No enterprise | `odoo-agent setup enterprise <major> <path \| none \| auto>` |
| Projects: a project's card | `odoo-agent init` in the project folder; one line: `odoo-agent init --set key=value` |
| New project folder, Add an existing folder | `mkdir`, then `odoo-agent init <folder>` |
| New database (with or without a first module) | `odoo-agent init --new-db <name> [--module <name> --depends a,b] [--demo]` |
| Databases: the list per version | `odoo-agent db list [major]` |
| Databases: Drop (with its filestore) | `odoo-agent db drop <name>` (asks you to type the name) |
| New module | `odoo-agent skeleton <module> [--model x.y] [--depends a,b] [--wizard] [--report] [--demo]` |
| Module: try, test, screens, check | `odoo-agent try`, `odoo-agent test`, `odoo-agent screens`, `odoo-agent check` |
| Permissions: what the agent may do | `odoo-agent init --set allow=server,upgrade,copies,testdata` |
| Turn odoo-agent off in this folder | `odoo-agent init --set agent=off` |
| AI agents: native tools | `odoo-agent setup tools on \| off [agent]` |
| AI agents: Codex tool card | `./install.sh --only card` |
| AI agents: only in folders with a card | `odoo-agent setup scope cards \| everywhere` |
| AI agents: Antigravity's host bridge | `odoo-agent setup bridge on \| off` |
| Odoo Lens | `odoo-agent picker` (writes a page with the same button; `--print` prints the link) |
| Settings: Clean stale files | `odoo-agent cache clean [--dry-run]` |
| Settings: Remove odoo-agent everywhere | `./install.sh --uninstall` |

`odoo-agent setup` with no argument lists every item and whether it is on.
