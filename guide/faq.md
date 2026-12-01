# FAQ

## Which agents does it work with?
Claude Code, Codex and Antigravity CLI get the skill and the native tools. Any other agent that can run a
shell command can use the `odoo-agent` commands; `./install.sh --only card` adds a short tool card to its global
instructions.

## Does it change my code or my database on its own?
No. It answers questions and checks what the agent writes. `try`, `test` and `screens` install the module on the
project's database when the agent runs them, and roll back everything else they do there.

## It says "odoo-agent is off in this folder".
By default it works only in project folders with a card. Give the folder a card in the panel (Projects, Add an
existing folder) or with `odoo-agent init`, or switch it on everywhere: `odoo-agent setup scope everywhere`.

## A check is wrong. What do I do?
Add one line to `.odoo-agent/waivers` in the folder that holds the module (`<module>/<file>:<anchor> <rule>: <why>`).
The agent can do it too; every waived finding is still listed in odoo-check's output, so you see it.
