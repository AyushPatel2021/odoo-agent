# Version facts (verified only)

Every line here was checked in the Odoo source of each version, with the evidence given.
Not listed = not verified: check the source yourself. Add new lines with their evidence.

## 17
- `attrs=` and `states=` in views raise "Since 17.0, the attrs and states attributes are no longer used"
  (odoo/addons/base/models/ir_ui_view.py:392). Use `invisible="state == 'done'"`, `readonly=`, `required=`,
  `column_invisible=` directly.
- List views are STILL `<tree>` in 17 (view type `'tree'`, ir_ui_view.py:163). `<list>` starts in 18.
- `name_get()` still exists (odoo/models.py:1694) next to `_compute_display_name` (1678): prefer the compute.
- From 17 on: `@api.private` (odoo/api.py) and `recordset.grouped()` (odoo/models.py) exist.
- Combine domains with `from odoo.osv import expression` + `expression.AND([...])` / `OR` (17 and 18;
  odoo/osv/expression.py). `fields.Domain` does NOT exist before 19.

## 18
- List views are `<list>` (view type `'list'`, odoo/addons/base/models/ir_ui_view.py:153).
- `name_get()` is gone: implement `_compute_display_name` setting `display_name`.
- `read_group(domain, fields, groupby, ...)` still exists (odoo/models.py:2819). `_read_group(domain, groupby, aggregates)`
  is the internal API (odoo/models.py:1978).
- `res.groups.category_id` and `res.users.groups_id` still exist (renamed in 19).
- `ir.cron` has no `numbercall` / `doall` any more (absent in odoo18 ir_cron.py; present in odoo17 ir_cron.py).
- `user_has_groups()` is gone (odoo17 models.py:1559, absent in 18): use `self.env.user.has_group(...)`.
- Field option `group_operator` is deprecated, use `aggregator=` (odoo/fields.py:480-481 maps it with a warning).
- Routes: `type='json'` is the JSON type in 18 (odoo/http.py:2328); `jsonrpc` / `json2` only exist from 19.
- `message_post(subtype=...)` raises ValueError (mail_thread.py:2206 forbidden names): use `subtype_xmlid=`.
- `<chatter/>` in forms exists from 18 (81 core view files).
- Kanban cards: `<t t-name="card">` already from 18; `kanban-box` is deprecated (web kanban_arch_parser.js:9-12).
- QWeb `t-*` directives are allowed only in kanban (and activity / hierarchy / gantt) views, NOT calendar
  (odoo/addons/base/models/ir_ui_view.py `_is_qweb_based_view`).

## 19
- ORM moved to `odoo/orm/` (models.py, fields*.py, table_objects.py).
- `odoo.fields.Domain` arrives (odoo/orm/domains.py): `Domain('a', '=', 1) & Domain(...)`, `Domain.AND([...])`.
  `odoo.osv.expression` still exists but is deprecated (odoo/osv/expression.py).
- `models.Index` / `models.UniqueIndex` arrive with `models.Constraint` (odoo/orm/table_objects.py).
- `read_group` is marked "Deprecated" (odoo/orm/models.py:2755). Use `_read_group` in Python and
  `formatted_read_group` from the web layer (addons/web/models/models.py:802). Its groups carry
  `__extra_domain` (the old `__domain` is gone): AND it with your own domain.
- `_sql_constraints` and `_constraints` are IGNORED with a warning (odoo/orm/model_classes.py:160-163).
  Use `_name_uniq = models.Constraint('unique(name)', "message")` (odoo/orm/table_objects.py:79).
- `res.groups.category_id` is gone: use `privilege_id` (Many2one `res.groups.privilege`).
- `res.users.groups_id` is renamed: `group_ids` (explicit) and `all_group_ids` (with implied groups).
  Record rules use `user.all_group_ids.ids` (addons/mail/security/mail_security.xml).
- Kanban cards: `<t t-name="card">` is REQUIRED (not `kanban-box`, which only warned in 18; addons/sale/views/sale_order_line_views.xml:121). In card templates `record.f.value` is the
  FORMATTED value (a boolean renders as truthy markup): test with `record.f.raw_value`.
- Non-stored computed field depending on the current user needs `@api.depends_context('uid')` (else the value is cached across users).
- i18n export is a subcommand: `odoo-bin i18n export -d <db> -o out.pot <module>` (odoo/cli/i18n.py, absent in 18).
- Backend asset bundle is `web.assets_web` (not `web.assets_backend`) when checking what the browser loads (addons/web/__manifest__.py).

## 20
- `ir.model.access` is gone: model `ir.access` (odoo/addons/base/models/ir_access.py:64).
  CSV `security/ir.access.csv`, header `id,name,model_id,group_id/id,operation,domain`;
  `model_id` is the model NAME (e.g. `sale.order`), `operation` letters like `crud` or `r`.
- `ir.actions.report.report_file` was removed (a Char field in 19, absent in 20): drop `<field name="report_file">`.
- `<t t-set="data_report_landscape" t-value="True"/>` must sit BEFORE `t-call="web.html_container"`,
  not inside it (inside is ignored, PDF comes out portrait; seen in a rendered PDF). That placement also works in 19.
- `read_group` still exists (odoo/orm/models.py:1932); `formatted_read_group` at addons/web/models/models.py:1022.
- `models.Constraint` at odoo/orm/table_objects.py:88.
- `odoo/osv/expression.py` is GONE: only `odoo.fields.Domain`.
- `ir.rule` is gone too: a row of `ir.access.csv` with NO group and a domain is a restriction (ir_access.py:131);
  `odoo/upgrade_code/19.4-00-ir-access.py` converts old rules.
- `ir.attachment` ignores `datas` (warning "Use raw, datas has beeen removed", ir_attachment.py:535): write `raw`.
- QWeb has no `t-esc` / `t-raw` (no `_compile_directive_esc` in ir_qweb.py; 0 core templates use them): use `t-out`.
- `request.jsonrequest` is gone from the Request (only on the JSON-RPC dispatcher, odoo/http/dispatcher.py:321):
  use `request.get_json_data()`.
- `res.groups.users` is `user_ids` / `all_user_ids` (odoo/addons/base/models/res_groups.py:23-24).
- `act_window` `target` has no `'inline'` any more (values: current, new, fullscreen, main).
- View inheritance may not select on translated attributes (`[@placeholder]`, `[@string]` ...): TRANSLATED_ATTRS in
  odoo/tools/translate.py, enforced by ir_ui_view.py `_valid_inheritance`.
- Font Awesome is GONE (web ships no font-awesome.css, only the .ttf the mail PDF uses): a `fa-*` / `oi-<name>`
  icon shows nothing. Use a name of addons/web/icons.py: `icon="local_shipping"` on a button,
  `<i class="oi" data-icon="history"/>` elsewhere, `<field name="icon">checklist</field>` on an activity type
  (mail_activity_type.py:43). Rewriting a whole file? Keep the 20 names it already had [icon].
- A client action keeps its filters when the user comes back by the breadcrumb with
  `useSetupAction({ getLocalState: () => ({...}) })` and reads them back from `this.props.state`
  (product/static/src/js/pricelist_report/product_pricelist_report.js:76), not with sessionStorage.
- Odoo's own agent skills ship in the Odoo 20 source (`skills/`) and are written for 20/master:
  their `ir.access.csv` and `fields.Domain` advice is wrong for 17-19 projects.

## Version traps (checked by odoo-check, rule in brackets; odoo_agent/verify_version_traps.py)
- OWL 3 on 20: `@odoo/owl` has no `useState` / `reactive` (use `proxy`), `useRef` (use `signal.ref()` with
  `t-ref="this.x"`), `useExternalListener` (use `useListener`). OWL 2 on 17-19 has no `proxy` / `signal` /
  `useProps` (addons/web/static/lib/owl/owl.js) [owl-export].
- Services: no `rpc` / `user` service from 18 (`import { rpc } from "@web/core/network/rpc"`,
  `import { user } from "@web/core/user"`), no `company` service from 19 (`user.activeCompany`) [service-missing].
- `patch(Target.prototype, { setup() { super.setup(...arguments); } })`: two arguments from 17, no name string,
  no `this._super` (web/static/src/core/utils/patch.js:71) [patch-args].
- Fields registry entries are objects from 17: `add("x", { component: MyField })` [field-registry].
- Legacy `odoo.define` / `require('web.core')` modules are gone from 17: ES modules only [legacy-require].
- `<chatter/>` from 18; `<div class="oe_chatter">` is not compiled any more (mail .../form_compiler.js) [oe-chatter].
- `invisible=` / `readonly=` / `required=` take a Python expression from 17; a domain list is always true [invisible-domain].
- Button icons on 17-19 ONLY are `fa-*` / `oi-*`; any other value is drawn as an image (view_button.js) [button-icon].
  On 20 it is the opposite: see the 20 section, a `fa-*` icon shows nothing there [icon].
- No `'qweb'` manifest key and no `web.assets_qweb` bundle from 17: list templates in `web.assets_backend` [manifest-qweb].
- Overrides Odoo never calls: `_name_search` from 18 (use `_search_display_name(operator, value)` or
  `_rec_names_search`), `fields_view_get` from 17 (use `_get_view`), `toggle_active` on 20 (`action_archive` /
  `action_unarchive`) [dead-override]. `read_group` overrides do not change the UI from 19 (web uses
  `formatted_read_group`) [read-group-ui].
- `_read_group(domain, groupby, aggregates)` from 17, returns tuples (the 16 order was fields, groupby) [read-group-args].
