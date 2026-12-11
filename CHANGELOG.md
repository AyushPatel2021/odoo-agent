# Changelog

One entry per release, newest first.

## 0.1.1

- `ui click` finds a CSS selector that starts with a tag (`input.o_searchview_input`), and a text like "Ref: 12" is
  still found by its text.
- `ui open` waits for a cold Odoo that is still building its assets, instead of failing on the first try.
- `odoo-check` works outside a project: it finds the checkout from the module's version and your setup, or takes
  `--source <checkout>`. A wrong path or option now gives a clear error.
- Fewer false alarms on Odoo's own code: test code, relational fields used as a whole in a loop, files whose import a
  commit removed (now reported as dead code), Enterprise overrides of Community code, and Hoot test mocks. A typo next
  to valid selection values is still caught.

## 0.1.0 (first release)

- The `odoo` skill: your agent looks every Odoo name up before it writes, and checks what it changed as much as the
  change needs.
- Look-ups over your real checkout and database: `show`, `where`, `uses`, `map`, `trace`, `fixpoints`, `example`,
  `compare`; the live database, read-only: `sheet`, `query`, `why`, `env`.
- Proof: `check` and `verify --patch` on the lines you changed, `impact`, `try` (install, every view, button, cron and
  route, rolled back), `test`, `screens` and `ui` in a real browser.
- Native tools (the MCP server `odoo`) for Claude Code, Codex and Antigravity CLI, and a tool card for any other agent.
- The panel: projects and their cards, databases, permissions, agents, and Odoo Lens.
- Odoo 17, 18, 19 and 20, Community and Enterprise.
- One-command install and uninstall (`./install.sh`).
