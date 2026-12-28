# Part of ph_eis. See LICENSE file for full copyright and licensing details.

{
    "name": "Philippines - BIR EIS E-Invoicing",
    "version": "20.0.1.0.0",
    "category": "Accounting/Localizations/EDI",
    "summary": "BIR Electronic Invoicing System (EIS) CAS JSON generation, signing, validation, and direct transmission for the Philippines.",
    "description": """
Philippines BIR EIS E-Invoicing (ph_eis)
========================================

Direct taxpayer-to-BIR e-invoicing add-on for Odoo 20 (Community & Enterprise).

Key features:
- Converts posted Philippine customer invoices and credit notes into BIR Annex B (CAS v2.2) JSON.
- Splits mixed-tax invoices by transaction classification (VATable, Zero-Rated, VAT-Exempt, Local Sales of RBEs) with centavo reconciliation.
- Signs e-invoice JSON with RS256 JWS and enforces post-signing immutability.
- Operates directly from the taxpayer's own Odoo server with zero third-party middleware or cloud relay.
""",
    "author": "Custom PH EIS Team",
    "countries": ["ph"],
    "depends": [
        "account",
        "l10n_ph",
        "l10n_ph_invoice",
    ],
    "data": [
        "security/ph_eis_groups.xml",
        "security/ir.access.csv",
        "data/ir_cron_data.xml",
        "views/res_config_settings_views.xml",
        "views/ph_eis_mapping_views.xml",
        "views/ph_eis_document_views.xml",
        "views/ph_eis_submission_views.xml",
        "views/account_move_views.xml",
        "views/account_move_reversal_views.xml",
        "views/ph_eis_wizards_views.xml",
        "views/report_invoice.xml",
        "views/ph_eis_menus.xml",
    ],
    "images": [
        "static/description/banner.png",
    ],
    "installable": True,
    "application": False,
    "license": "OPL-1",
}
