# Part of ph_eis. See LICENSE file for full copyright and licensing details.

import base64
import csv
import io
import zipfile

from odoo import fields, models
from odoo.exceptions import AccessError, UserError


class PhEisExportWizard(models.TransientModel):
    _name = "ph.eis.export.wizard"
    _description = "BIR EIS Full Data Export (JSON + CSV)"

    company_id = fields.Many2one(
        "res.company",
        string="Company",
        required=True,
        default=lambda self: self.env.company,
    )
    date_from = fields.Date(string="Issue Date From")
    date_to = fields.Date(string="Issue Date To")
    include_jws = fields.Boolean(
        string="Include Signed JWS Files (.jws)",
        default=True,
        help="Includes the RS256 JWS signed tokens alongside raw JSON payloads (never includes private keys or passwords).",
    )

    def action_export_archive(self):
        """Export customer's EIS documents as a ZIP archive with JSON payloads and a CSV manifest with SHA-256 hashes."""
        self.ensure_one()
        if not self.env.user.has_group("ph_eis.group_ph_eis_manager"):
            raise AccessError(
                self.env._("Only an EIS Manager or Administrator can export bulk EIS records (Data Privacy Act).")
            )

        domain = [("company_id", "=", self.company_id.id)]
        if self.date_from:
            domain.append(("issue_date", ">=", self.date_from))
        if self.date_to:
            domain.append(("issue_date", "<=", self.date_to))

        docs = self.env["ph.eis.document"].search(domain, order="issue_date asc, id asc")
        if not docs:
            raise UserError(self.env._("No BIR EIS documents found for the selected criteria."))

        csv_buf = io.StringIO()
        writer = csv.writer(csv_buf)
        writer.writerow([
            "EisUniqueId",
            "CompInvoiceId",
            "DocType",
            "TransClass",
            "IssueDate",
            "Environment",
            "State",
            "NetAmtPay",
            "VATAmt",
            "PayloadSHA256",
            "SignedAt",
            "KeyPairId",
            "BIRResultCode",
            "SubmitId",
        ])

        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for doc in docs:
                zf.writestr(f"json/{doc.eis_unique_id}.json", (doc.payload_json or "").encode("utf-8"))
                if self.include_jws and doc.jws_token:
                    zf.writestr(f"jws/{doc.eis_unique_id}.jws", doc.jws_token.encode("ascii"))
                writer.writerow([
                    doc.eis_unique_id,
                    doc.company_invoice_no,
                    doc.doc_type,
                    doc.trans_class,
                    str(doc.issue_date or ""),
                    doc.environment,
                    doc.state,
                    f"{doc.net_amt_pay:.2f}",
                    f"{doc.vat_amt:.2f}",
                    doc.payload_sha256,
                    str(doc.signed_at or ""),
                    doc.key_pair_id or "",
                    doc.bir_result_code or "",
                    doc.submission_id.submit_id if doc.submission_id else "",
                ])
            zf.writestr("manifest.csv", csv_buf.getvalue().encode("utf-8"))

        self.env["ph.eis.log"].log_event(
            self.company_id,
            "config",
            message=f"Exported {len(docs)} EIS document(s) to ZIP archive.",
            record=self.company_id,
        )

        filename = f"BIR_EIS_Export_{self.company_id.id}_{fields.Date.context_today(self)}.zip"
        att = self.env["ir.attachment"].create({
            "name": filename,
            "type": "binary",
            "datas": base64.b64encode(zip_buf.getvalue()),
            "mimetype": "application/zip",
        })
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{att.id}?download=true",
            "target": "self",
        }
