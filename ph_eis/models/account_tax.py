# Part of ph_eis. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class AccountTax(models.Model):
    _inherit = "account.tax"

    eis_withholding_type = fields.Selection(
        selection=[
            ("auto", "Auto (from BIR ATC)"),
            ("income", "Withholding Tax - Income Tax (WithholdIncome)"),
            ("vat", "Withholding Tax - Business VAT (WithholdBusVAT)"),
            ("pt", "Withholding Tax - Business Percentage Tax (WithholdBusPT)"),
            ("none", "Not a Withholding Tax"),
        ],
        string="EIS Withholding Category",
        default="auto",
        help="Maps withholding taxes on sales invoices to BIR EIS withholding fields. "
        "In Auto mode, ATC starting with WI/WC maps to Income Tax and WV maps to Business VAT.",
    )

    def _eis_get_withholding_category(self) -> str:
        """Return 'income', 'vat', 'pt', or '' for this tax."""
        self.ensure_one()
        if self.eis_withholding_type == "none":
            return ""
        if self.eis_withholding_type in ("income", "vat", "pt"):
            return self.eis_withholding_type

        # Auto detection: must be a withholding tax (is_withholding_tax or negative rate)
        is_wh = bool(getattr(self, "is_withholding_tax", False)) or self.amount < 0
        if not is_wh:
            return ""

        atc = (getattr(self, "l10n_ph_atc", "") or "").strip().upper()
        if atc.startswith("WV"):
            return "vat"
        if atc.startswith(("WI", "WC")):
            return "income"
        if atc.startswith(("WB", "WP", "PT")):
            return "pt"
        # Default fallback for negative/withholding taxes without ATC: income tax withheld
        return "income"
