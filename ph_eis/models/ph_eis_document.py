# Part of ph_eis. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models
from odoo.exceptions import UserError

from ..tools.crypto import EisCryptoError, sign_jws
from .ph_eis_mapping import TRANS_CLASS_SELECTION

# Fields frozen permanently once a document is signed (or beyond)
IMMUTABLE_SIGNED_FIELDS = frozenset({
    "company_id",
    "branch_id",
    "move_id",
    "eis_unique_id",
    "company_invoice_no",
    "doc_type",
    "trans_class",
    "issue_date",
    "is_correction",
    "correction_code",
    "previous_unique_id",
    "remarks",
    "schema_version",
    "environment",
    "payload_json",
    "payload_sha256",
    "jws_token",
    "signed_at",
    "signed_by",
    "key_pair_id",
    "tot_net_item_sales",
    "total_discount",
    "other_tax_rev",
    "tot_net_sales_aft_disct",
    "vat_amt",
    "withhold_income",
    "withhold_bus_vat",
    "withhold_bus_pt",
    "other_non_tax_charge",
    "net_amt_pay",
})

SIGNED_OR_LATER_STATES = frozenset({
    "signed",
    "queued",
    "submitted",
    "processing",
    "accepted",
    "rejected",
    "error",
})


class PhEisDocument(models.Model):
    _name = "ph.eis.document"
    _description = "BIR EIS Electronic Invoice Document"
    _order = "issue_date desc, id desc"
    _rec_name = "eis_unique_id"
    _check_company_auto = True

    # --- Links ---
    company_id = fields.Many2one("res.company", string="Company", required=True, index=True)
    currency_id = fields.Many2one(related="company_id.currency_id", string="Currency", store=True)
    branch_id = fields.Many2one("res.partner", string="Branch", help="Issuing branch partner record.")
    move_id = fields.Many2one(
        "account.move",
        string="Invoice / Credit Note",
        required=True,
        ondelete="restrict",
        index=True,
    )
    corrected_document_id = fields.Many2one(
        "ph.eis.document",
        string="Corrected EIS Document",
        ondelete="restrict",
    )
    replacement_document_id = fields.Many2one(
        "ph.eis.document",
        string="Replacement EIS Document",
        ondelete="restrict",
        help="Set when a rejected document is replaced by a new EIS document.",
    )
    submission_id = fields.Many2one(
        "ph.eis.submission",
        string="Submission Batch",
        ondelete="restrict",
        index=True,
    )

    # --- Identity ---
    eis_unique_id = fields.Char(
        string="BIR EIS Unique ID",
        size=24,
        required=True,
        copy=False,
        index=True,
    )
    company_invoice_no = fields.Char(string="Company Invoice/CM No.", size=50, required=True, index=True)
    doc_type = fields.Selection(
        selection=[
            ("01", "01 - Invoice"),
            ("03", "03 - Credit Memo / Credit Note"),
        ],
        string="Document Type",
        required=True,
    )
    trans_class = fields.Selection(
        selection=TRANS_CLASS_SELECTION,
        string="Transaction Classification",
        required=True,
    )
    issue_date = fields.Date(string="Issue Date", required=True, index=True)
    schema_version = fields.Char(string="Schema Version", default="CAS_v2.2", required=True)
    environment = fields.Selection(
        selection=[
            ("generate", "Generate Only"),
            ("sandbox", "Sandbox"),
            ("production", "Production"),
        ],
        string="Environment",
        required=True,
    )

    # --- Correction ---
    is_correction = fields.Boolean(string="Is Correction", default=False)
    correction_code = fields.Selection(
        selection=[
            ("01", "01 - Error"),
            ("02", "02 - Duplication"),
            ("03", "03 - Addition / Reduction"),
            ("04", "04 - Cancellation"),
            ("05", "05 - Return"),
            ("09", "09 - Others"),
        ],
        string="Correction Code",
    )
    previous_unique_id = fields.Char(string="Previous EIS Unique ID", size=24)
    remarks = fields.Char(string="Remarks (Rmk1)", size=500)

    # --- Content & Cryptographic Integrity ---
    payload_json = fields.Text(string="JSON Payload (UTF-8)", required=True)
    payload_sha256 = fields.Char(string="Payload SHA-256", size=64, required=True)
    jws_token = fields.Text(string="Signed JWS Token", copy=False)
    signed_at = fields.Datetime(string="Signed At", readonly=True, copy=False)
    signed_by = fields.Many2one("res.users", string="Signed By", readonly=True, copy=False)
    key_pair_id = fields.Char(string="Signing Key-Pair ID (kid)", readonly=True, copy=False)

    # --- Amounts (PHP) ---
    tot_net_item_sales = fields.Monetary(string="Total Net Item Sales", currency_field="currency_id")
    total_discount = fields.Monetary(string="Document Discounts", currency_field="currency_id")
    other_tax_rev = fields.Monetary(string="Other Taxable Revenue", currency_field="currency_id")
    tot_net_sales_aft_disct = fields.Monetary(string="Total Net Sales After Discount", currency_field="currency_id")
    vat_amt = fields.Monetary(string="VAT Amount", currency_field="currency_id")
    withhold_income = fields.Monetary(string="Withholding Income Tax", currency_field="currency_id")
    withhold_bus_vat = fields.Monetary(string="Withholding Business VAT", currency_field="currency_id")
    withhold_bus_pt = fields.Monetary(string="Withholding Percentage Tax", currency_field="currency_id")
    other_non_tax_charge = fields.Monetary(string="Other Non-Taxable Charges", currency_field="currency_id")
    net_amt_pay = fields.Monetary(string="Net Amount Payable", currency_field="currency_id")

    # --- State & Results ---
    state = fields.Selection(
        selection=[
            ("draft", "Draft"),
            ("validated", "Validated"),
            ("signed", "Signed"),
            ("queued", "Queued"),
            ("submitted", "Submitted"),
            ("processing", "Processing"),
            ("accepted", "Accepted"),
            ("rejected", "Rejected"),
            ("error", "Technical Error"),
        ],
        string="State",
        default="draft",
        required=True,
        index=True,
    )
    bir_result_code = fields.Char(string="BIR Result Code", readonly=True)
    bir_result_message = fields.Text(string="BIR Result Message", readonly=True)
    validation_warnings = fields.Text(string="Validation Warnings", readonly=True)

    _uniq_eis_unique_id = models.Constraint(
        "unique(eis_unique_id)",
        "BIR EIS Unique ID must be unique and can never be reused.",
    )

    # -------------------------------------------------------------------------
    # Immutability Enforcement (ORM-level for ALL users, including superuser)
    # -------------------------------------------------------------------------

    def write(self, vals):
        forbidden = IMMUTABLE_SIGNED_FIELDS.intersection(vals.keys())
        if forbidden:
            signed_recs = self.filtered(lambda d: d.state in SIGNED_OR_LATER_STATES)
            if signed_recs:
                raise UserError(
                    self.env._(
                        "Signed BIR EIS documents are immutable and cannot be modified "
                        "(attempted to change: %(fields)s on %(uids)s). Issue a credit note instead.",
                        fields=", ".join(sorted(forbidden)),
                        uids=", ".join(signed_recs.mapped("eis_unique_id")),
                    )
                )
        return super().write(vals)

    def unlink(self):
        raise UserError(
            self.env._(
                "BIR EIS documents cannot be deleted. Issued e-invoices must be preserved for audit "
                "and corrected via a new document referencing the original."
            )
        )

    # -------------------------------------------------------------------------
    # Signing Action
    # -------------------------------------------------------------------------

    def action_sign(self):
        """Sign validated EIS document(s) using RS256 JWS over the exact stored payload bytes."""
        Log = self.env["ph.eis.log"]
        for doc in self:
            if doc.state != "validated":
                raise UserError(
                    self.env._(
                        "Document %(uid)s must be in 'Validated' state before signing (current: %(state)s).",
                        uid=doc.eis_unique_id,
                        state=doc.state,
                    )
                )
            company = doc.company_id
            env_type = "production" if doc.environment == "production" else "sandbox"
            private_key = company._eis_get_secret("private_key", env_type)
            key_id = company._eis_get_active_key_id()
            if not private_key or not key_id:
                raise UserError(
                    self.env._(
                        "Cannot sign e-invoice %(uid)s: missing signing private key or Key-Pair ID (kid) "
                        "for %(env)s environment.",
                        uid=doc.eis_unique_id,
                        env=env_type,
                    )
                )
            try:
                jws_token = sign_jws(doc.payload_json.encode("utf-8"), private_key, key_id)
            except EisCryptoError as exc:
                Log.log_event(company, "error", message=str(exc), record=doc)
                raise UserError(self.env._("JWS signing failed: %s", exc)) from exc

            # Write signing artifacts BEFORE transitioning state to 'signed'
            doc.write({
                "jws_token": jws_token,
                "signed_at": fields.Datetime.now(),
                "signed_by": self.env.user.id,
                "key_pair_id": key_id,
                "state": "signed",
            })
            Log.log_event(
                company,
                "sign",
                message=f"Signed EIS document {doc.eis_unique_id} (class {doc.trans_class}, sha256={doc.payload_sha256[:12]}...)",
                record=doc,
            )
        return True
