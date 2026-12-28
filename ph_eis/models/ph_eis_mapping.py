# Part of ph_eis. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models


TRANS_CLASS_SELECTION = [
    ("01", "01 - VATable Sales"),
    ("02", "02 - Zero-Rated Sales"),
    ("03", "03 - VAT-Exempt Sales"),
    ("04", "04 - Local Sales of Registered Business Enterprises (RBE)"),
]


class PhEisTaxMapping(models.Model):
    _name = "ph.eis.tax.mapping"
    _description = "BIR EIS Tax Group to Transaction Classification Mapping"
    _order = "company_id, trans_class, id"
    _check_company_auto = True

    company_id = fields.Many2one(
        "res.company",
        string="Company",
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    tax_group_id = fields.Many2one(
        "account.tax.group",
        string="Tax Group",
        required=True,
        check_company=True,
    )
    trans_class = fields.Selection(
        selection=TRANS_CLASS_SELECTION,
        string="BIR Transaction Class",
        required=True,
    )

    _uniq_company_tax_group = models.Constraint(
        "unique(company_id, tax_group_id)",
        "Each Tax Group can only be mapped once per company.",
    )

    @api.model
    def _ensure_default_mappings(self, company):
        """Seed standard l10n_ph tax group mappings for a company if not already present.

        Note: Percentage Tax (Non-VAT) is intentionally NOT auto-mapped; per OPEN_QUESTIONS.md,
        a Non-VAT seller must explicitly select its TransClass in EIS Tax Mapping.
        """
        ChartTemplate = self.env["account.chart.template"].with_company(company)
        defaults = [
            ("l10n_ph_tax_group_vatable", "01"),
            ("l10n_ph_tax_group_zero_rated", "02"),
            ("l10n_ph_tax_group_vat_exempt", "03"),
        ]
        existing_group_ids = set(
            self.search([("company_id", "=", company.id)]).mapped("tax_group_id").ids
        )
        to_create = []
        for xmlid, trans_class in defaults:
            group = ChartTemplate.ref(xmlid, raise_if_not_found=False)
            if group and group.id not in existing_group_ids:
                to_create.append({
                    "company_id": company.id,
                    "tax_group_id": group.id,
                    "trans_class": trans_class,
                })
                existing_group_ids.add(group.id)
        if to_create:
            # sudo(): allow automatic default seeding when an EIS User validates an invoice
            self.sudo().create(to_create)

    @api.model
    def get_trans_class_map(self, company) -> dict[int, str]:
        """Return {tax_group_id: trans_class} for the given company."""
        self._ensure_default_mappings(company)
        mappings = self.search([("company_id", "=", company.id)])
        return {m.tax_group_id.id: m.trans_class for m in mappings}


class PhEisChargeMapping(models.Model):
    _name = "ph.eis.charge.mapping"
    _description = "BIR EIS Product Mapping for Other Charges"
    _order = "company_id, charge_type, id"
    _check_company_auto = True

    company_id = fields.Many2one(
        "res.company",
        string="Company",
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    product_id = fields.Many2one(
        "product.product",
        string="Product",
        required=True,
    )
    charge_type = fields.Selection(
        selection=[
            ("other_tax_rev", "Other Taxable Revenue (OtherTaxRev)"),
            ("other_non_tax_charge", "Other Non-Taxable Charge (OtherNonTaxCharge)"),
        ],
        string="EIS Charge Type",
        required=True,
    )

    _uniq_company_product = models.Constraint(
        "unique(company_id, product_id)",
        "Each Product can only be mapped to one EIS Charge Type per company.",
    )
