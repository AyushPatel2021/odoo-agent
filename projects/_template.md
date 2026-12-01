<!-- `odoo-agent init` in the project folder writes a filled-in copy of this card; edit what it could not know -->
path: /path/to/odoo-NN/<my_project>
odoo: NN.0 community|enterprise
addons: odoo/addons,addons,enterprise,<my_project>
db: ?
rules: <optional project-only odoo-check rules: placement,mid-list,ticket,dash,banner,migration,help>
python: <venv python with Odoo deps>

# <Project> (Odoo NN)
- Git: <remote> (<main branch>). Main module: `<module>`. Ticket IDs: yes|no.
- Run: <exact command, port>
- Test: <exact command>
- Rules: <project-specific do / do not>
