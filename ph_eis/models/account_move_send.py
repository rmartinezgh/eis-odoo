# Part of ph_eis. See LICENSE file for full copyright and licensing details.

import base64

from odoo import api, models
from odoo.exceptions import UserError

from ..tools.compat import parse_ph_tin_and_branch


class AccountMoveSend(models.AbstractModel):
    _inherit = "account.move.send"

    @api.model
    def _is_ph_eis_applicable(self, move) -> bool:
        return (
            move.move_type in ("out_invoice", "out_refund")
            and move.state == "posted"
            and move.company_id.eis_mode != "disabled"
        )

    @api.model
    def _get_all_extra_edis(self) -> dict:
        res = super()._get_all_extra_edis()
        res["ph_eis"] = {
            "label": self.env._("BIR EIS E-Invoice"),
            "is_applicable": self._is_ph_eis_applicable,
            "help": self.env._(
                "Validate, sign, and attach the BIR EIS JSON e-invoice (and enqueue for BIR transmission when in Sandbox/Production)."
            ),
        }
        return res

    @api.model
    def _get_alerts(self, moves, moves_data):
        alerts = super()._get_alerts(moves, moves_data)
        eis_moves = moves.filtered(lambda m: "ph_eis" in (moves_data[m].get("extra_edis") or []))
        if not eis_moves:
            return alerts

        # Warn if any move is in Sandbox mode
        sandbox_moves = eis_moves.filtered(lambda m: m.company_id.eis_mode == "sandbox")
        if sandbox_moves:
            alerts["ph_eis_sandbox_mode"] = {
                "level": "warning",
                "message": self.env._(
                    "BIR EIS is in Sandbox mode. Generated invoices are watermarked 'TEST - NOT A VALID INVOICE'."
                ),
            }

        # Block if PTI is missing in Generate or Production mode (RMC 98-2026)
        missing_pti = eis_moves.filtered(
            lambda m: m.company_id.eis_mode in ("generate", "production")
            and (not m.company_id.eis_pti_number or not m.company_id.eis_pti_date)
        )
        if missing_pti:
            alerts["ph_eis_missing_pti"] = {
                "level": "danger",
                "message": self.env._(
                    "Permit to Issue (PTI) Number and Date are required before issuing official e-invoices (RMC 98-2026)."
                ),
            }

        # Warn if a Philippine company buyer has no TIN and has not been confirmed
        missing_buyer_tin = eis_moves.filtered(
            lambda m: m.partner_id.commercial_partner_id.is_company
            and m.partner_id.commercial_partner_id.country_id.code == "PH"
            and not parse_ph_tin_and_branch(m.partner_id.commercial_partner_id.vat)[0]
            and not m.eis_unregistered_buyer_confirmed
        )
        if missing_buyer_tin:
            alerts["ph_eis_missing_buyer_tin"] = {
                "level": "danger",
                "message": self.env._(
                    "One or more Philippine company buyers have no TIN. Add their 9-digit TIN or confirm "
                    "unregistered buyer (000000000) on the invoice's BIR EIS tab."
                ),
            }

        return alerts

    @api.model
    def _call_web_service_before_invoice_pdf_render(self, invoices_data):
        """Validate, sign, and (if sandbox/production) enqueue EIS docs BEFORE PDF rendering.

        Never calls the BIR HTTP API synchronously so a BIR outage never blocks invoice delivery.
        """
        super()._call_web_service_before_invoice_pdf_render(invoices_data)
        for invoice, invoice_data in invoices_data.items():
            if "ph_eis" not in (invoice_data.get("extra_edis") or []):
                continue
            try:
                if invoice.company_id.eis_mode in ("sandbox", "production"):
                    invoice.action_eis_queue()
                else:
                    active = invoice.eis_document_ids.filtered(
                        lambda d: not d.replacement_document_id and d.state != "rejected"
                    )
                    if not active:
                        invoice.action_eis_generate()
                    else:
                        validated = active.filtered(lambda d: d.state == "validated")
                        if validated:
                            validated.action_sign()
                invoice._eis_ensure_json_attachments()
            except UserError as exc:
                invoice_data["error"] = {
                    "error_title": self.env._("BIR EIS generation failed for %s", invoice.name),
                    "errors": [str(exc)],
                }

    @api.model
    def _get_invoice_extra_attachments(self, move):
        attachments = super()._get_invoice_extra_attachments(move)
        if move.company_id.eis_mode != "disabled" and move.eis_has_signed_doc:
            json_atts = self.env["ir.attachment"].search([
                ("res_model", "=", "account.move"),
                ("res_id", "=", move.id),
                ("mimetype", "=", "application/json"),
                ("name", "like", "%.json"),
            ])
            attachments |= json_atts
        return attachments
