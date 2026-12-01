"""Findings on Odoo's own code that a run as the real users (or a review of the code path) showed are not bugs, where
no general rule can see it. Only for code inside the Odoo checkout; keyed by what the code does, not by line, so a
pull that moves lines keeps them. Each entry: (module, model, method, model or field read) -> the evidence."""

ACCESS = {
    ("event_crm", "event.registration", "write", "event.lead.rule"):
        "selling or confirming registrations needs an event group, and every event group includes the registration "
        "desk, which may read lead rules (17.0 to 20.0; pos_event's own tour as a POS user without an event group sells "
        "nothing on 18.0 and cannot load events on 20.0)",
    ("event_crm", "event.registration", "_apply_lead_generation_rules", "event.lead.rule"):
        "same path as event.registration write: only users with an event group create registrations",
    ("hr", "resource.resource", "_get_resource_without_contract", "hr.version"):
        "run as a Manufacturing administrator planning a work order on a work center: fine",
    ("hr_holidays", "resource.calendar.leaves", "_reevaluate_leaves", "hr.leave"):
        "public holidays are added by Time Off users; employees and HR users without Time Off rights are refused by the "
        "record rule first",
    ("stock_landed_costs", "stock.move", "_get_landed_cost", "stock.valuation.adjustment.lines"):
        "run as an Inventory user validating a receipt with landed costs installed: fine",
    ("l10n_my_edi", "account.move", "_get_active_myinvois_document", "myinvois.document"):
        "run in a Malaysian company: purchase users open bills, invoicing users print and reverse them: fine",
    ("l10n_id", "res.partner.bank", "_get_qr_vals", "l10n_id.qris.transaction"):
        "QR values are built when invoicing users print: run in an Indonesian company, fine",
    ("l10n_th", "account.move", "_reverse_moves", "l10n_th.tax.invoice"):
        "purchase users may not open the credit note wizard; invoicing users reverse Thai bills: run, fine",
    ("purchase", "res.company", "_get_accrual_candidate_lines", "purchase.order.line"):
        "accruals are computed by accountants (stock valuation closing and its report): run, fine",
    ("sale", "res.company", "_get_accrual_candidate_lines", "sale.order.line"):
        "accruals are computed by accountants (stock valuation closing and its report): run, fine",
    ("sale_commission", "res.users", "write", "sale.commission.plan.user"):
        "run: an Access Rights administrator moves a salesperson into a team with an ended plan, fine; sales "
        "administrators may not edit users at all",
    ("sale_subscription", "account.move", "_post", "sale.order.log"):
        "run: an invoicing user posts the first invoice of a subscription, its commit-time log update included, fine",
    ("account_reports", "res.company", "write", "account.return.type"):
        "the opening date is set in the Accounting settings by accounting administrators, who may read return types",
    ("hr_payroll", "res.company", "create_payroll_config", "payroll.config.settings"):
        "the payroll configuration timeline creates versions for payroll administrators (run, fine); payroll officers "
        "may only read configurations, so their refusal is the intended one",
    ("mrp", "product.product", "_search_qty_available_new", "mrp.bom"):
        "the Available Products filter is only in Inventory (a location's Products, Reporting > Stock), and Inventory "
        "access reads BoMs; a Product: Create user alone opens no product list at all",
}

GROUPS_FIELD = {
    ("whatsapp", "whatsapp.account", "button_subscribe_webhook", "shared_webhook_secret"):
        "the account form is only reachable from WhatsApp admin menus (Configuration, Templates, Messages), and those "
        "admins may read the secret",
}

FIELDS = {
    ("ai_website_sale", "product.image", "_ai_read", "product_variant_id"):
        "images are made from a product template on 20 (no variant link): the fallback after `if self.product_tmpl_id` "
        "does not run",
    ("l10n_sa_hr_payroll_attendance", "resource.calendar", "_l10n_sa_get_expected_check_in", "tz"):
        "its only caller passes the attendance employee's resource, which is required: `self.tz` after "
        "`resource.tz if resource else` does not run",
    ("l10n_sa_edi_pos", "pos.order", "_l10n_sa_is_phase_2_applicable", "journal_id"):
        "groundwork for POS ZATCA documents, not wired yet (reviewed)",
    ("l10n_sa_edi_pos", "pos.order", "_l10n_sa_is_phase_2_applicable", "l10n_sa_edi_document_id"):
        "groundwork for POS ZATCA documents, not wired yet (reviewed)",
}


import functools


@functools.lru_cache(maxsize=1024)
def odoo_own(moddir, src):
    """The module is Odoo's own code: in a core addons root of the checkout (addons, odoo/addons, enterprise*) and
    tracked by that root's git. A project inside the checkout folder (project_NN) or a scratch module is not."""
    import os
    import subprocess
    if not src or not moddir:
        return False
    src, moddir = os.path.abspath(src), os.path.abspath(moddir)
    parent = os.path.dirname(moddir)
    roots = [os.path.join(src, "addons"), os.path.join(src, "odoo", "addons")] + \
        [os.path.join(src, d) for d in (os.listdir(src) if os.path.isdir(src) else ()) if d.startswith("enterprise")]
    if parent not in roots:
        return False
    r = subprocess.run(["git", "-C", parent, "ls-files", "--error-unmatch", os.path.join(moddir, "__manifest__.py")],
                       capture_output=True, text=True)
    return r.returncode == 0


def verified(table, module, model, method, target, moddir, src):
    """True when the finding is a verified non-bug of Odoo's own code."""
    return (module, model, method, target) in table and odoo_own(moddir, src)
