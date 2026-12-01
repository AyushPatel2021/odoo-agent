# Commands

The agent gets all of these as native tools (`odoo_show`, `odoo_where`, `odoo_try`, ...). Run `odoo-agent` with no
argument for the full list with every option.

The ones you will use most:

```bash
odoo-agent show sale.order.action_confirm   # the exact code, every override in run order
odoo-agent where sale.order --fields        # every field of a model, with its type
odoo-agent sheet sale.order                 # the live truth: final views, access, rules, menus
odoo-agent query res.partner "[('is_company','=',True)]" name,email   # real data, read-only
odoo-agent check                            # Odoo mistakes in the lines you changed
odoo-agent try my_module                    # install it and use it, then roll everything back
odoo-agent test my_module                   # its own tests, failures with file:line
odoo-agent screens my_module                # every screen of the module in a real browser
odoo-agent env                              # running servers, the project database, its exact commands
```

## Look up before writing
| Command | Answers |
|---|---|
| `odoo-agent show <model.method \| xml_id \| file:line>` | the exact code of one unit, every override in run order |
| `odoo-agent where <model> [member \| --fields \| --methods \| --views]` | where it is defined and who extends it |
| `odoo-agent uses <target>` | every use, in which unit, certain / likely / ambiguous |
| `odoo-agent outline <file \| module>`, `odoo-agent map [module]` | a file or a whole module on one page |
| `odoo-agent trace <menu \| action \| model.method>` | from a click to the action, views, buttons and the super() chain |
| `odoo-agent triggers <model> <field>` | everything that runs when a field changes |
| `odoo-agent writers <model> <field>` | every place that sets a field |
| `odoo-agent fixpoints <model.method>` | where Odoo would fix a wrong value: hooks, who overrides them, core's own path |
| `odoo-agent render <model> <view type>` | a screen element by element, and which module adds each |
| `odoo-agent senders <model>` | what sends mail or runs on a model, and as which user |
| `odoo-agent example <words>` | where core already does a pattern, with `file:line` |
| `odoo-agent compare <verA> <verB> <target>` | the same model or method in two Odoo versions |
| `odoo-agent pick <file \| ->` | a pasted Odoo Lens pick turned into the view, template and a tested xpath |
| `odoo-agent facts` | this Odoo version's verified facts and traps |

## Live database (read-only)
| Command | Answers |
|---|---|
| `odoo-agent sheet <model>` | the merged truth: fields, final views, access, rules, menus |
| `odoo-agent query <model> [domain] [fields]` | validated, read-only queries through the ORM |
| `odoo-agent why <login> <target>` | why a user cannot see, open or do something |
| `odoo-agent env` | running servers, ports, the project database, and this project's exact shell and server commands |
| `odoo-agent db list [major]` | the databases per version: size, modules, the card that uses each |
| `odoo-agent edited [module ...]` | views and e-mail templates edited in the database that differ from their XML (a code change would overwrite them) |
| `odoo-agent mail preview <template> <record>` | an e-mail rendered for a record, as HTML or a screenshot; nothing is sent |
| `odoo-agent shell [--rollback] [--no-mail] [script.py \| -]` | a scenario script in `odoo-bin shell`, rolled back, no mail sent |

## Build and prove
| Command | Does |
|---|---|
| `odoo-agent skeleton <module>` | a core-shaped new module in this version's style |
| `odoo-agent access [module_dir] [--write]` | the module's access file in this version's format |
| `odoo-agent check [files \| --since rev]` | Odoo mistakes in the lines you added |
| `odoo-agent verify [--patch answer.md]` | cross-file checks; a proposed diff checked before it is applied |
| `odoo-agent audit <module>` | every problem of an existing module, old code too |
| `odoo-agent impact [--since rev]` | what a change touches and can break, and the tests to run |
| `odoo-agent try [module_dir]` | install it and use it: views, reports, buttons, crons, routes, customer pages; rolled back |
| `odoo-agent test [module_dir]` | the module's own tests, reported as failures with `file:line` |
| `odoo-agent screens [module_dir]` | every backend and portal screen of the module in a real browser |
| `odoo-agent error "<traceback>"` | a traceback turned into the code and the empty field behind it |
| `odoo-agent sync` | your running server brought up to date: upgrade for data, a restart for Python |

## The real screen (`ui`)
Odoo's own browser test tool, kept warm between commands (about 1 s each); everything it changes is rolled back.

| Command | Does |
|---|---|
| `odoo-agent ui start [--db NAME] [--as LOGIN]` | start the engine on the project's database, as that user |
| `odoo-agent ui open <target> [record id] [--size mobile]` | open a menu, action, view, record, `/path` or URL; checks the screen reached is the one asked |
| `odoo-agent ui check <target>` | open it, wait until idle, lint, errors, a screenshot, then click each menu, tab and nav button |
| `odoo-agent ui shot [target] [--full] [--ref design.png]` | a screenshot (and the dark variant); `--ref` puts yours beside a reference |
| `odoo-agent ui click <text \| selector>` | click the visible element with that text or CSS selector |
| `odoo-agent ui fill <field> <value>` | set a form field (a many2one types and picks the first match) |
| `odoo-agent ui type <text> [--keys Enter,Tab]` | real key strokes into the focused element |
| `odoo-agent ui save \| errors \| steps \| eval <js>` | save the form, the page's errors, the steps so far, run JS |
| `odoo-agent ui pick <selector \| text>` | the element on the open screen: its view or template source and a tested inherit xpath |
| `odoo-agent ui download <report \| /url> [--record ID]` | a report as a real PDF (or any download); `--find` a picture of one part |
| `odoo-agent ui map [module]`, `odoo-agent ui crawl [module]` | every screen of the module; check each one and its first record |
| `odoo-agent ui reload [module]` | after a code change: upgrade the module, restart the engine |
| `odoo-agent ui tour <name>`, `odoo-agent ui hoot <module>` | run a tour; run the module's JS unit tests |
| `odoo-agent ui save-test <module> <name>` | the steps since the last `open` become an Odoo tour and the test that runs it |
| `odoo-agent ui status \| stop` | the engine's state; stop it, its Chrome and its profile |

`--as LOGIN` looks as that user (no password needed), `--as portal` as a portal customer who owns records of the
module.

## Setup and housekeeping
| Command | Does |
|---|---|
| `odoo-agent panel [--port N] [--no-open]` | the panel |
| `odoo-agent init [folder]` | this project's card, filled in from your runs, git and Postgres |
| `odoo-agent setup [...]` | show or change the installer's choices |
| `odoo-agent info`, `odoo-agent --version` | what the tool sees here; this build |
| `odoo-agent history [status \| snapshot]` | a folder without git: what changed since the session started |
| `odoo-agent cache clean` | drop stale cache files |
| `odoo-agent mcp` | the same answers as native agent tools (MCP over stdio) |
| `odoo-agent card` | the tool card, for another agent's global instructions |

An ERROR means the code must change. If a check is wrong, one line in `.odoo-agent/waivers` in the folder
that holds the module waives it: `<module>/<file>:<anchor> <rule>: <why it is fine>`. The file sits outside the module,
so no waiver ships with it, and every waived finding is still listed in odoo-check's output.

## A project from the terminal

Run `odoo-agent init` in your project's folder. It reads your own `odoo-bin` runs for that folder in the shell history,
git and Postgres, and asks one thing at a time with what it found already filled in, so Enter is usually the answer:

```
$ cd ~/workspace/odoo18/my_project
$ odoo-agent init
odoo-agent init: ~/workspace/odoo18/my_project
  Odoo 18.0 enterprise (~/workspace/odoo18), 12 module(s), git https://github.com/me/my_project.git

Database: the one this project runs on (look-ups see only its modules)
  1) my_project_db  (your runs of this folder)
  2) none for now (db: ? in the card)
  3) a NEW database (fresh install)
  choose [1]:
Addons path: the folders Odoo loads modules from [odoo/addons,addons,enterprise,my_project]:
Port: where this project's server listens [8069]:
Python with Odoo's packages: runs try and test [~/venv/bin/python]:

Module identity: every new module's manifest uses these (never 'Odoo S.A.')
  author [My Company]:
  website [https://mycompany.com]:
  license: LGPL-3, OPL-1, AGPL-3 or Other proprietary [LGPL-3]:

Tests: what the agent writes (they run on this project's database, like try)
  write tests for every new module (no: no tests/ folder at all)? [Y/n]

Write ~/.config/odoo-agent/projects/my_project-18.md? [Y/n]
```

A new module with a new database, without questions:
`odoo-agent init --new-db shop_dev --module shop_extra --depends sale [--demo]`. `odoo-agent init --print` shows the
card without writing it.
