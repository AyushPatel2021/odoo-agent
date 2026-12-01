# How a senior Odoo dev writes it (every project, every version 17+)

Version-specific syntax is in versions.md; project-only rules (ticket comments, code placement for
cherry-picks, client do/don't) are in the project card. `odoo-check` enforces the lines marked [check].
Source for most of this: Odoo's own guidelines (`skills/odoo-guidelines/` in the Odoo 20 source),
with their master-only syntax removed.

## Extend, don't rewrite
- Override the method the chain already uses (`odoo-where <model> <method>`), call `super()`, return its
  result. Put the logic another module may override in its own small `_method`.
- Methods are private (`_name`) unless they must be callable over RPC or from a button.
- `create` takes a list: `@api.model_create_multi def create(self, vals_list)` [check].
- Do not use `odoo.http.request` inside models (absent in crons, tests, shell); pass values in.

## Views
- Anchor inheritance on names, never on position: `<field name="partner_id" position="after">`, or
  `//page[@name='other_information']`, never `//group[2]` [check]. Open the parent arch first.
- An inheriting view keeps the parent's id pattern with `.inherit.<detail>` in its `name`; a variant
  view uses `mode="primary"`. Do not re-add fields the parent already shows.
- Forms: two-group layout `<group><group/><group/></group>`, only the fields that inform.
- Banners: `<div class="alert alert-warning" role="alert">` outside `<sheet>`, right after `</header>`,
  without `mb-0` [check].
- Buttons look like Odoo's: `btn-primary` for the one main action, `btn-secondary` (or no class) for the
  rest, `btn-link` for light actions. Never colour a backend button red / green / yellow (`btn-danger`,
  `btn-success`, `btn-warning`) or by `style=`: a destructive one gets `confirm="..."` [check]. Colours
  come from the theme's classes (`text-muted`, `text-bg-*`, `decoration-*`), not hex values, so dark mode
  keeps working.

## Data and integrity
- `@api.onchange` is UI-only. Real rules go in `@api.constrains` or SQL constraints (syntax per version).
- `@api.depends` lists every field the compute reads. Stored computes have no side effects.
- `_order` and search domains use STORED fields only (`odoo-where <model> <field>` shows `store=`).
- Give `help=` to fields whose meaning is not obvious (computed rules, units, side effects); plain fields need none. `copy=False` on sequence names, states that should reset, approvals,
  signed/uploaded files, unique links.
- Never `cr.commit()` / `cr.rollback()` unless you own the cursor; justify any you keep in a comment [check].
  To survive an error, use `with self.env.cr.savepoint():`.
- Catch specific exceptions over the smallest block; let the rest reach the framework.

## Performance
- One ORM call for the whole set: no `create`/`search`/`search_count` inside a loop; use
  `_read_group` + a dict instead of a count per record.
- Conditions go in the domain, not in `.filtered()` after the search. Sets/dicts over nested loops.
- `index=True` only on fields you actually search on.

## Text and approvals
- No em dash or en dash in user-facing text (`string=`, `help=`, selections, banners, messages): use a
  colon [check]. Translate only static literals: `_("Order %s", name)`, not `_("Order " + name)`.
- Never change a manifest `version` or add/edit a migration script without asking first [check].

## Testing hygiene
- One database per project: the card's db, where install, test, try and screens all run. A database you made
  yourself for an experiment: when done, `dropdb <db>` AND `rm -rf ~/.local/share/Odoo/filestore/<db>`.
- Kill processes by PID, never `pkill -f` (it kills the agent's own shell). Close headless browsers,
  also on failure.

## Fix a bug like Odoo does
- Fix where the paths meet: the method that raises or builds the wrong value, not the one caller the issue
  names (a copy, an action, a wizard). Every other caller (`odoo-agent uses <model>.<method>`) is then fixed too.
- Go through the hook its sibling modules already extend (a `_prepare_*` / `_get_*_vals` / `_set_*`), or add a
  small overridable one, and put the fix in the module that brings the data (the one that depends on both).
- Reuse core's path for the same event: when core re-applies a setting on a similar change (it calls a method
  when an address changes), call that method rather than re-running its step and writing fields by hand.
- Stable rules: no rename or removal of a method others may override, no behaviour change no failing case needs.
- A fallback for an empty value (`responsible or self.env.user`) goes inside the shared helper, not at your one
  call. A rule for one item of a list the code loops over applies to every item unless that item is different.
- A predicate that answers two questions (structure and documents) is split into one method per reason, each
  override moved to its reason; a new helper that calls only the base part skips the overrides.
