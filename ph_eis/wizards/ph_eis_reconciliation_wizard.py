# Part of ph_eis. See LICENSE file for full copyright and licensing details.

import base64
import csv
import io

from odoo import fields, models
from odoo.exceptions import UserError


class PhEisReconciliationWizard(models.TransientModel):
    _name = "ph.eis.reconciliation.wizard"
    _description = "BIR EIS Reconciliation Report"

    company_id = fields.Many2one(
        "res.company",
        string="Company",
        required=True,
        default=lambda self: self.env.company,
    )
    date_from = fields.Date(
        string="From Date",
        required=True,
        default=lambda self: fields.Date.context_today(self).replace(day=1),
    )
    date_to = fields.Date(
        string="To Date",
        required=True,
        default=fields.Date.context_today,
    )
    line_ids = fields.One2many("ph.eis.reconciliation.line", "wizard_id", string="Reconciliation Lines", readonly=True)
    missing_count = fields.Integer(string="Missing EIS", readonly=True)
    rejected_count = fields.Integer(string="Rejected", readonly=True)
    mismatch_count = fields.Integer(string="Amount Mismatch", readonly=True)
    matched_count = fields.Integer(string="Matched", readonly=True)

    def action_compute(self):
        """Compare posted Odoo invoices/credit notes with their active EIS documents."""
        self.ensure_one()
        moves = self.env["account.move"].search([
            ("company_id", "=", self.company_id.id),
            ("move_type", "in", ("out_invoice", "out_refund")),
            ("state", "=", "posted"),
            ("invoice_date", ">=", self.date_from),
            ("invoice_date", "<=", self.date_to),
        ], order="invoice_date asc, id asc")

        lines = []
        missing = rejected = mismatch = matched = 0

        for move in moves:
            active_docs = move.eis_document_ids.filtered(lambda d: not d.replacement_document_id)
            rec_lines = move.line_ids.filtered(lambda l: l.display_type == "payment_term")
            odoo_net = round(sum(rec_lines.mapped("balance")), 2)
            eis_net = round(sum(active_docs.mapped("net_amt_pay")), 2)
            diff = round(odoo_net - eis_net, 2)

            if not active_docs:
                status = "missing"
                missing += 1
            elif any(d.state == "rejected" for d in active_docs):
                status = "rejected"
                rejected += 1
            elif abs(diff) >= 0.01:
                status = "mismatch"
                mismatch += 1
            elif all(d.state == "accepted" for d in active_docs):
                status = "matched"
                matched += 1
            else:
                status = "pending"

            lines.append((0, 0, {
                "move_id": move.id,
                "invoice_date": move.invoice_date,
                "odoo_amount": odoo_net,
                "eis_amount": eis_net,
                "difference": diff,
                "doc_count": len(active_docs),
                "eis_state": move.eis_state,
                "status": status,
            }))

        self.write({
            "line_ids": [(5, 0, 0)] + lines,
            "missing_count": missing,
            "rejected_count": rejected,
            "mismatch_count": mismatch,
            "matched_count": matched,
        })
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_export_csv(self):
        self.ensure_one()
        if not self.line_ids:
            self.action_compute()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "Invoice",
            "Invoice Date",
            "Odoo Net Payable (PHP)",
            "EIS Net Payable (PHP)",
            "Difference",
            "EIS Doc Count",
            "EIS State",
            "Reconciliation Status",
        ])
        for line in self.line_ids:
            writer.writerow([
                line.move_id.name,
                str(line.invoice_date or ""),
                f"{line.odoo_amount:.2f}",
                f"{line.eis_amount:.2f}",
                f"{line.difference:.2f}",
                line.doc_count,
                line.eis_state or "",
                line.status,
            ])
        att = self.env["ir.attachment"].create({
            "name": f"BIR_EIS_Reconciliation_{self.date_from}_{self.date_to}.csv",
            "type": "binary",
            "datas": base64.b64encode(buf.getvalue().encode("utf-8")),
            "mimetype": "text/csv",
        })
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{att.id}?download=true",
            "target": "self",
        }


class PhEisReconciliationLine(models.TransientModel):
    _name = "ph.eis.reconciliation.line"
    _description = "BIR EIS Reconciliation Line"

    wizard_id = fields.Many2one("ph.eis.reconciliation.wizard", required=True, ondelete="cascade")
    move_id = fields.Many2one("account.move", string="Invoice", readonly=True)
    invoice_date = fields.Date(string="Invoice Date", readonly=True)
    odoo_amount = fields.Float(string="Odoo Net Payable (PHP)", digits=(16, 2), readonly=True)
    eis_amount = fields.Float(string="EIS Net Payable (PHP)", digits=(16, 2), readonly=True)
    difference = fields.Float(string="Difference", digits=(16, 2), readonly=True)
    doc_count = fields.Integer(string="EIS Docs", readonly=True)
    eis_state = fields.Char(string="EIS Status", readonly=True)
    status = fields.Selection(
        selection=[
            ("matched", "Matched"),
            ("pending", "Pending Transmission"),
            ("missing", "Missing EIS Document"),
            ("rejected", "Rejected by BIR"),
            ("mismatch", "Amount Mismatch"),
        ],
        string="Reconciliation",
        readonly=True,
    )
