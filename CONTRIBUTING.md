# Contributing to odoo-agent

Thank you for helping. Issues, ideas and pull requests are welcome.

## Report a problem

Open an issue with:
- the Odoo version and whether it is Community or Enterprise;
- the command (or the agent step) and its full output;
- what you expected instead.

A wrong answer from a check (a false alarm, or a mistake it missed) is the most useful report: include the few lines
of code it was about.

## Change the code

1. Fork the repository and create a branch.
2. Keep the tool generic: no customer names, project paths or answers to one specific bug in the code or messages.
   Project-specific facts belong in a project card, not in the tool.
3. Every new check gets a test with at least one case where it fires and one fixed case where it stays quiet.
4. Run the tests:
   ```bash
   for t in tests/test_*.py; do timeout 900 python3 "$t" > /dev/null 2>&1 || echo "FAIL $t"; done
   ```
   Some tests need an Odoo source checkout; point them at yours with `ODOO20_SRC=/path/to/odoo`
   (and `ODOO19_SRC` for the version tests). Tests named `*_slow.py` start Odoo and need a database.
5. Open a pull request that says what changed and why, with the test that proves it.

## Style

- Plain Python 3, standard library only, in the tool itself (`odoo_agent/`).
- Messages the agent reads: short, concrete, with `file:line`, and no em or en dashes.
- A check reports facts from the source or the database, not guesses.

## License

By contributing you agree that your contribution is licensed under the MIT License of this repository.
