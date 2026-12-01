# Supported agents

## Claude Code
| Part | What it does |
|---|---|
| Skill | the look-up-first way of working, loaded for Odoo work |
| Native tools | an MCP server named `odoo`: every command as a tool call |

## Codex
| Part | What it does |
|---|---|
| Skill | through `~/.agents/skills` |
| Native tools | the MCP server `odoo` |
| Tool card | a short note in `~/.codex/AGENTS.md` on when to use odoo-agent |

## Antigravity CLI
| Part | What it does |
|---|---|
| Skill and native tools | the MCP server `odoo` and the skill in Antigravity's folders |
| Host bridge | runs `odoo-agent` on the host for Antigravity's sandbox, where Odoo's Python and Postgres are not reachable |

## Any other agent
Every command works from a shell. `./install.sh --only card` adds the tool card to the agent's global instructions.

## Project cards

A project card (`~/.config/odoo-agent/projects/<name>.md`) holds what the agent must know about one project: paths,
database, ports, how to run and test, its permissions and house rules (for example ticket references or code
placement). Cards are private to your machine and live outside this repository, so an update keeps them;
`ODOO_AGENT_CARDS` points elsewhere. Only `projects/_template.md` is part of the repository.
