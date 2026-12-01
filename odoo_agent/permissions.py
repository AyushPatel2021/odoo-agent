"""What the project card lets the agent do (`allow:`, set in odoo-agent panel > Permissions): a command it leaves out is
refused with the reason, for the native tools (MCP) as for the shell."""
import re

from . import project

REFUSED_ACTIONS = (
    ("git", re.compile(r"\bgit\s+(?:-C\s+\S+\s+)?(?:commit|push)\b"), "commit or push with git"),
    ("newdb", re.compile(r"\b(?:createdb|dropdb)\b|odoo-agent\s+db\s+drop\b"), "create or drop databases"),
    ("copies", re.compile(r"\bodoo-agent\s+(?:try|test|screens)\b"), "run try / test / screens (on the project database)"),
)


def _odoo_bin_part(cmd):
    """The parts of a shell command that run odoo-bin (from odoo-bin to the next ; && || | or line end): a `-d` of
    another program is no database (`ls -d project/crm/crm_*; odoo-bin -u ... -d crm_db` was refused as
    "create the new database project/crm/crm_*")."""
    return " ".join(m.group(0) for m in re.finditer(r"odoo-bin\b[^;&|\n]*", cmd))


def refused_action(event, cwd):
    """A Bash command the card's `allow:` list leaves out -> the reason to refuse it, else None. No `allow:` key: every
    action is allowed (the default)."""
    if event.get("tool_name") != "Bash":
        return None
    allow = project.allowed(cwd)
    cmd = (event.get("tool_input") or {}).get("command", "")
    what = next((label for key, rx, label in REFUSED_ACTIONS if key not in allow and rx.search(cmd)), None)
    if not what and "odoo-bin" in cmd and " shell" not in cmd:
        card = project.find_card(cwd)
        db = card[0].get("db", "") if card else ""
        m = re.search(r"(?:^|\s)(?:-d|--database)[ =](\S+)", _odoo_bin_part(cmd))
        target = m.group(1) if m else ""
        # starting a server or -u / -i on the project database: the panel's "ask first"
        if "newdb" not in allow and target and target != db and target not in __import__(
                "odoo_agent.detect", fromlist=["x"]).db_names():
            what = f"create the new database {target}"
    if not what:
        return None
    return (f"[odoo-agent] This project's settings do not allow the agent to {what} in this folder (card `allow:`, "
            "set in odoo-agent panel > Permissions). Ask the user to do it, or to allow it there.")
