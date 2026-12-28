# Part of ph_eis_discount. See LICENSE file for full copyright and licensing details.

{
    "name": "Philippines - BIR EIS Discount Privileges Bridge",
    "version": "20.0.1.0.0",
    "category": "Accounting/Localizations/EDI",
    "summary": "Maps Odoo l10n_ph_invoice Senior Citizen, PWD, and Special discount privileges to BIR EIS JSON fields.",
    "author": "Custom PH EIS Team",
    "countries": ["ph"],
    "depends": [
        "ph_eis",
        "l10n_ph_invoice",
    ],
    "images": [
        "static/description/icon.png",
    ],
    "auto_install": True,
    "installable": True,
    "license": "OPL-1",
}
