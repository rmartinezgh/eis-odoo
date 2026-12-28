# Part of ph_eis. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models
from odoo.exceptions import UserError


class AccountMoveReversal(models.TransientModel):
    _inherit = "account.move.reversal"

    eis_is_active = fields.Boolean(
        string="BIR EIS Active",
        compute="_compute_eis_is_active",
    )
    eis_correction_code = fields.Selection(
        selection=[
            ("01", "01 - Error"),
            ("02", "02 - Duplication"),
            ("03", "03 - Addition / Reduction"),
            ("04", "04 - Cancellation"),
            ("05", "05 - Return"),
            ("09", "09 - Others"),
        ],
        string="BIR EIS Correction Code",
        help="Required by BIR Annex B for credit memos correcting an e-invoice.",
    )
    eis_correction_reason = fields.Char(
        string="BIR EIS Correction Remarks (Rmk1)",
        size=500,
    )

    @api.depends("company_id", "move_ids")
    def _compute_eis_is_active(self):
        for wiz in self:
            has_sales = any(m.move_type in ("out_invoice", "out_refund") for m in wiz.move_ids)
            wiz.eis_is_active = bool(has_sales and wiz.company_id.eis_mode != "disabled")

    def _prepare_default_reversal(self, move):
        vals = super()._prepare_default_reversal(move)
        if self.eis_is_active and move.move_type in ("out_invoice", "out_refund"):
            if not self.eis_correction_code:
                raise UserError(
                    self.env._(
                        "A BIR EIS Correction Code is required when creating a Credit Note for '%s'.",
                        move.name,
                    )
                )
            vals["eis_correction_code"] = self.eis_correction_code
            vals["eis_correction_reason"] = (self.eis_correction_reason or self.reason or "")[:500]
        return vals
