<p align="center">
  <img src="assets/readme/banner.jpg" alt="odoo-agent: your agent writes Odoo from facts, not from memory" width="100%">
</p>

<h3 align="center">Senior Odoo knowledge for any AI coding agent</h3>

<p align="center">
  <img alt="Odoo 17 to 20" src="https://img.shields.io/badge/Odoo-17%20%7C%2018%20%7C%2019%20%7C%2020-714B67">
  <img alt="Community and Enterprise" src="https://img.shields.io/badge/edition-Community%20%2B%20Enterprise-5c5c5c">
  <img alt="Agents" src="https://img.shields.io/badge/agents-Claude%20Code%20%7C%20Codex%20%7C%20Antigravity-4f46e5">
  <img alt="Runs locally" src="https://img.shields.io/badge/runs-locally-2e7d32">
  <img alt="MIT license" src="https://img.shields.io/badge/license-MIT-blue">
</p>

<p align="center">
  <a href="https://odoo-agent.znova.in">Website</a> &nbsp;·&nbsp;
  <a href="#quick-start">Quick start</a> &nbsp;·&nbsp;
  <a href="guide/panel.md">The panel</a> &nbsp;·&nbsp;
  <a href="guide/commands.md">Commands</a> &nbsp;·&nbsp;
  <a href="guide/how-it-works.md">How it works</a> &nbsp;·&nbsp;
  <a href="guide/install.md">Install</a> &nbsp;·&nbsp;
  <a href="guide/faq.md">FAQ</a>
</p>

AI models write Odoo from memory, and that memory mixes Odoo 8 to 20. They invent fields and methods, write code
that installs but breaks in use, and fix bugs at the first place they look. **odoo-agent gives your agent the facts
instead**: every Odoo name it writes is looked up in your real source and database first, and the skill has your
agent run the checks the change needs, the way a senior Odoo reviewer would, before it says "done".

<p align="center">
  <a href="assets/readme/odoo-agent-film.mp4"><img src="assets/readme/film-preview.gif" alt="From the film: a request typed to the agent ('Add visit reports to Sales, with a PDF'), then odoo-agent checking it on the database: verify finds nothing, 5 tests pass" width="85%"></a><br>
  <sub>A moment from the one-minute film. <a href="assets/readme/odoo-agent-film.mp4">Watch it all (MP4)</a></sub>
</p>

## Why odoo-agent

| Without it | With odoo-agent |
|---|---|
| The agent guesses a field name from an older Odoo | The name is looked up in **your** checkout and database before it is written |
| Code installs, then a button crashes for a user | `odoo-agent try` installs it, opens every view, presses every button, runs the crons and the routes |
| A bug is "fixed" at the first place the agent looked | `trace`, `fixpoints` and `impact` show where a value really goes wrong and what a change touches, with `file:line` evidence |
| Version traps (`<tree>` vs `<list>`, renamed APIs, Owl changes) | Version facts read from Odoo's own source; `odoo-check` catches them in the lines you changed |
| Each agent needs its own setup | One install for **Claude Code**, **Codex** and **Antigravity CLI**; any other agent can use the commands |

Works on **Odoo 17, 18, 19 and 20**, Community and Enterprise, with your own custom modules. Runs **locally**: your
code is read where it is and nothing is uploaded by the tool.

<table align="center">
  <tr>
    <td align="center" width="25%"><b>The panel</b><br><sub>a local page for setup, projects, databases, permissions and agents</sub></td>
    <td align="center" width="25%"><b>The commands</b><br><sub><code>show</code>, <code>try</code>, <code>check</code> and every other look-up, for you and the agent</sub></td>
    <td align="center" width="25%"><b>The skill</b><br><sub>the agent looks up before it writes and checks before it says done</sub></td>
    <td align="center" width="25%"><b>Native tools</b><br><sub>the same answers as tool calls (MCP), no shell needed</sub></td>
  </tr>
</table>

## Quick start

```bash
git clone https://github.com/AyushPatel2021/odoo-agent.git
odoo-agent/bin/odoo-agent panel
```

The panel opens in your browser with a short setup: it puts the commands on your PATH, installs the `odoo` skill and
connects your agents. Then open your agent in a project folder and ask for Odoo work as usual.

**Rather let your agent do it?** Clone the repo and tell your agent: *"set up odoo-agent for this project"*. The skill
lets it run the setup (`./install.sh --yes`) and write the project card (`odoo-agent init`) for you. You can also
ask it later to change the card, for example the database or what it may do in that folder.

**Prefer the terminal?** `./install.sh` asks one question per item. [Install and setup](guide/install.md) has every
option and the requirements (Linux or macOS, Python 3, an Odoo checkout; Postgres and Chrome for the live commands).

## What your agent does with it

- **Looks it up before it writes.** Every model, field, method, view and XML id comes from your real checkout and
  database, filtered to what is installed, in about a second.
- **Checks what it changed, as much as the change needs.** `odoo-check` on the changed lines for every edit; `test`
  when the module has tests; `try` (install, every view, button, cron and route, rolled back) and `screens` for a new
  module or a view, data or JS change. A one-line fix does not start a full run.
- **Shows its proof.** It reports the real output of those checks before it says done.

```bash
odoo-agent show sale.order.action_confirm   # the exact code, every override in run order
odoo-agent where sale.order --fields        # every field of a model, with its type
odoo-agent sheet sale.order                 # the live truth: final views, access, rules, menus
odoo-agent check                            # Odoo mistakes in the lines you changed
odoo-agent try my_module                    # install it and use it, then roll everything back
```

[All commands](guide/commands.md) · [The panel](guide/panel.md) · [How it works](guide/how-it-works.md) ·
[Supported agents and project cards](guide/agents.md) · [FAQ](guide/faq.md)

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
