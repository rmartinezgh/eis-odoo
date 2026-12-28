# Part of ph_eis. See LICENSE file for full copyright and licensing details.

import base64
import csv
import io

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError


class PhEisDowntimeWizard(models.TransientModel):
    _name = "ph.eis.downtime.wizard"
    _description = "BIR EIS Downtime Recovery Wizard"

    company_id = fields.Many2one(
        "res.company",
        string="Company",
        required=True,
        default=lambda self: self.env.company,
    )
    csv_file = fields.Binary(
        string="Import CSV File",
        help="Optional CSV with columns: invoice_name,manual_invoice_no",
    )
    csv_filename = fields.Char(string="CSV Filename")
    auto_queue = fields.Boolean(
        string="Validate, Sign, and Queue Immediately",
        default=True,
        help="If checked, matched invoices will be validated, signed, and queued for BIR EIS transmission.",
    )
    line_ids = fields.One2many("ph.eis.downtime.wizard.line", "wizard_id", string="Manual Invoices")

    def action_parse_csv(self):
        """Parse uploaded CSV (invoice_name, manual_invoice_no) into wizard lines."""
        self.ensure_one()
        if not self.csv_file:
            raise UserError(self.env._("Please upload a CSV file first."))
        try:
            text = base64.b64decode(self.csv_file).decode("utf-8-sig")
        except Exception as exc:
            raise UserError(self.env._("Unable to read CSV file as UTF-8: %s", exc)) from exc

        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames or "invoice_name" not in reader.fieldnames or "manual_invoice_no" not in reader.fieldnames:
            raise UserError(
                self.env._("CSV must include header columns 'invoice_name' and 'manual_invoice_no'.")
            )

        Move = self.env["account.move"]
        lines_vals = []
        missing_moves = []
        for row in reader:
            inv_name = (row.get("invoice_name") or "").strip()
            manual_no = (row.get("manual_invoice_no") or "").strip()
            if not inv_name or not manual_no:
                continue
            move = Move.search([
                ("company_id", "=", self.company_id.id),
                ("name", "=", inv_name),
                ("move_type", "in", ("out_invoice", "out_refund")),
                ("state", "=", "posted"),
            ], limit=1)
            if not move:
                missing_moves.append(inv_name)
                continue
            lines_vals.append((0, 0, {
                "move_id": move.id,
                "manual_invoice_no": manual_no,
            }))

        if missing_moves:
            raise UserError(
                self.env._(
                    "Could not find posted customer invoice(s): %s",
                    ", ".join(missing_moves),
                )
            )
        if not lines_vals:
            raise UserError(self.env._("No valid rows found in the CSV file."))

        self.line_ids = [(5, 0, 0)] + lines_vals
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_apply(self):
        """Record manual invoice numbers on each invoice, prevent duplicates, and optionally queue."""
        self.ensure_one()
        if not self.env.user.has_group("ph_eis.group_ph_eis_manager"):
            raise AccessError(self.env._("Only an EIS Manager or Administrator can run Downtime Recovery."))
        if not self.line_ids:
            raise UserError(self.env._("Add at least one invoice and manual invoice number."))

        seen_manual = set()
        moves = self.env["account.move"]
        for line in self.line_ids:
            manual_no = (line.manual_invoice_no or "").strip()
            if not manual_no:
                raise UserError(self.env._("Manual Invoice Number is required on every line."))
            if len(manual_no) > 50:
                raise UserError(
                    self.env._("Manual Invoice Number '%s' exceeds the 50-character BIR limit.", manual_no)
                )
            if manual_no in seen_manual:
                raise UserError(
                    self.env._("Duplicate Manual Invoice Number '%s' in the downtime recovery batch.", manual_no)
                )
            seen_manual.add(manual_no)

            move = line.move_id
            if move.eis_has_signed_doc:
                raise UserError(
                    self.env._("Invoice '%s' already has a signed BIR e-invoice.", move.name)
                )
            move.write({"eis_manual_invoice_no": manual_no})
            moves |= move

        if self.auto_queue and moves:
            if self.company_id.eis_mode in ("sandbox", "production"):
                moves.action_eis_queue()
            elif self.company_id.eis_mode == "generate":
                moves.action_eis_generate()

        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("Downtime Recovery Recorded"),
                "message": self.env._("Processed %(count)d downtime invoice(s).", count=len(moves)),
                "type": "success",
                "sticky": False,
            },
        }


class PhEisDowntimeWizardLine(models.TransientModel):
    _name = "ph.eis.downtime.wizard.line"
    _description = "BIR EIS Downtime Recovery Line"

    wizard_id = fields.Many2one("ph.eis.downtime.wizard", required=True, ondelete="cascade")
    company_id = fields.Many2one(related="wizard_id.company_id")
    move_id = fields.Many2one(
        "account.move",
        string="Odoo Invoice",
        required=True,
        domain="[('company_id', '=', company_id), ('move_type', 'in', ('out_invoice', 'out_refund')), ('state', '=', 'posted'), ('eis_has_signed_doc', '=', False)]",
    )
    manual_invoice_no = fields.Char(string="BIR Manual Invoice No.", size=50, required=True)
