# Install and setup

## Requirements
- Linux or macOS, `python3` (3.12 tested; the tool itself uses only the standard library), `git`, an Odoo source
  checkout.
- For the live commands and `try` / `test`: a PostgreSQL database and a Python with Odoo's packages (the venv Odoo
  runs with). A Postgres in docker or on another host works through the usual `PGHOST`, `PGPORT`, `PGUSER` and
  `PGPASSWORD` variables.
- For screens and screenshots: Chrome or Chromium.

The first look-up builds the index of the checkout (about 15 s for Odoo 20 community); later ones take under a second.

## What `./install.sh` does, step by step
1. **Shows what it found**: a Python with Odoo's packages, your Postgres databases, Chrome.
2. **Odoo source per version**: every Odoo checkout it found under `~`, `/opt` and `/srv`, or that your own odoo-bin
   runs started from. When a version has more than one, it asks which to use and remembers it in
   `~/.config/odoo-agent/config.json`.
3. **One question per item, under the agent it changes.** Each says what it does and why; items already set up are only
   reported:
   ```
   All agents
     commands on PATH (~/.local/bin) and the odoo skill: the agent looks Odoo up instead of guessing? [Y/n]

   Claude Code
     native tools (MCP server 'odoo'): look-ups as tool calls, no shell needed? [Y/n]

   Codex
     native tools (MCP server 'odoo'): look-ups as tool calls, no shell needed? [Y/n]

   Antigravity CLI
     native tools (MCP server 'odoo') and the odoo skill: look-ups as tool calls? [Y/n]
   ```
4. Then it does what you said yes to and prints what each choice changed. Every settings file is backed up first, your
   project repositories are never touched, and running it again changes nothing. Restart your agents afterwards.

| Option | What it does |
|---|---|
| `./install.sh --yes` | take every default without asking |
| `./install.sh --only antigravity,codex` | install only the items whose agent or name has one of the words |
| `./install.sh --dry-run` | show what would change |
| `./install.sh --uninstall` | remove exactly what the installer added |

**Antigravity CLI** runs in a strict snap: inside it there is no Odoo Python, no `psql` and no Postgres socket. The
"host bridge" item sets up a user service (`odoo-agent-bridge`, systemd --user) that listens on 127.0.0.1 with a token
only you can read; inside the snap, `odoo-agent` and `odoo-check` send their command to it. It runs only those two
tools, only in folders of your home, and logs every command to `~/.cache/odoo-agent/bridge.log`.

To update: `git pull`, or unpack a new copy and run its `./install.sh`. Your project cards and settings stay in
`~/.config/odoo-agent`. `odoo-agent --version` shows which build you have.
