# Part of ph_eis. See LICENSE file for full copyright and licensing details.

import base64
from decimal import Decimal
import io
import json
import zipfile

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from ..tools.compat import get_partner_branch_code, parse_ph_tin_and_branch, to_manila_date
from ..tools.json_builder import (
    CENTAVO,
    EisCasJsonBuilder,
    EisForCurInput,
    EisInvoiceInput,
    EisLineInput,
    EisPartyInput,
    EisValidationError,
    UNMANAGED_PREV_UNIQUE_ID,
    UNREGISTERED_BUYER_TIN,
    ZERO,
    q2,
)
from .ph_eis_document import SIGNED_OR_LATER_STATES


def _to_dec(val) -> Decimal:
    """Convert an Odoo float monetary/qty field safely to Decimal via string formatting."""
    return Decimal(str(val or 0))


def _format_address(partner) -> str:
    parts = [
        partner.street,
        partner.street2,
        partner.city,
        partner.state_id.name if partner.state_id else "",
        partner.zip,
        partner.country_id.name if partner.country_id else "",
    ]
    return ", ".join(p.strip() for p in parts if p and p.strip())


class AccountMove(models.Model):
    _inherit = "account.move"

    eis_document_ids = fields.One2many("ph.eis.document", "move_id", string="BIR EIS Documents", copy=False)
    eis_state = fields.Selection(
        selection=[
            ("none", "Not Generated"),
            ("draft", "Draft"),
            ("validated", "Validated"),
            ("signed", "Signed"),
            ("queued", "Queued"),
            ("submitted", "Submitted"),
            ("processing", "Processing"),
            ("accepted", "Accepted"),
            ("partial", "Partially Accepted"),
            ("rejected", "Rejected"),
            ("error", "Technical Error"),
        ],
        string="EIS Status",
        compute="_compute_eis_state",
        store=True,
        copy=False,
    )
    eis_has_signed_doc = fields.Boolean(
        string="Has Signed EIS Document",
        compute="_compute_eis_state",
        store=True,
        copy=False,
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
        string="EIS Correction Code",
        copy=False,
    )
    eis_correction_reason = fields.Char(string="EIS Correction Remarks (Rmk1)", size=500, copy=False)
    eis_unmanaged_original_confirmed = fields.Boolean(
        string="Confirm Unmanaged Original (24 Zeros)",
        copy=False,
        help="Check only if the original invoice being corrected was not issued/managed in this Odoo system.",
    )
    eis_unregistered_buyer_confirmed = fields.Boolean(
        string="Confirm Unregistered PH Company Buyer",
        copy=False,
        help="Required when issuing an e-invoice to a Philippine company without a TIN (uses 000000000).",
    )
    eis_manual_invoice_no = fields.Char(
        string="Manual Invoice No. (Downtime Recovery)",
        size=50,
        copy=False,
        help="BIR-authorized manual invoice number used during system downtime.",
    )
    eis_airway_bill_no = fields.Char(string="Airway Bill Number", size=50, copy=False)
    eis_airway_bill_date = fields.Date(string="Airway Bill Date", copy=False)
    eis_bill_of_lading_no = fields.Char(string="Bill of Lading Number", size=50, copy=False)
    eis_bill_of_lading_date = fields.Date(string="Bill of Lading Date", copy=False)
    eis_discount_remarks = fields.Char(string="EIS Discount Remarks (Rmk2)", size=500, copy=False)

    # -------------------------------------------------------------------------
    # Computed State
    # -------------------------------------------------------------------------

    @api.depends("eis_document_ids.state", "eis_document_ids.replacement_document_id")
    def _compute_eis_state(self):
        for move in self:
            active_docs = move.eis_document_ids.filtered(lambda d: not d.replacement_document_id)
            move.eis_has_signed_doc = any(d.state in SIGNED_OR_LATER_STATES for d in move.eis_document_ids)
            if not active_docs:
                move.eis_state = "none"
                continue
            states = set(active_docs.mapped("state"))
            if states == {"accepted"}:
                move.eis_state = "accepted"
            elif "accepted" in states and ("rejected" in states or "error" in states):
                move.eis_state = "partial"
            elif "rejected" in states:
                move.eis_state = "rejected"
            elif "error" in states:
                move.eis_state = "error"
            elif "processing" in states:
                move.eis_state = "processing"
            elif "submitted" in states:
                move.eis_state = "submitted"
            elif "queued" in states:
                move.eis_state = "queued"
            elif states == {"signed"}:
                move.eis_state = "signed"
            elif "validated" in states:
                move.eis_state = "validated"
            else:
                move.eis_state = "draft"

    # -------------------------------------------------------------------------
    # Post-Signing Immutability on Account Move
    # -------------------------------------------------------------------------

    def _need_cancel_request(self):
        return super()._need_cancel_request() or self.eis_has_signed_doc

    def button_draft(self):
        signed_moves = self.filtered("eis_has_signed_doc")
        if signed_moves:
            raise UserError(
                self.env._(
                    "Cannot reset to draft: %(names)s already has a signed BIR e-invoice. "
                    "An issued e-invoice cannot be altered; create a Credit Note instead.",
                    names=", ".join(signed_moves.mapped("name")),
                )
            )
        return super().button_draft()

    def button_cancel(self):
        signed_moves = self.filtered("eis_has_signed_doc")
        if signed_moves:
            raise UserError(
                self.env._(
                    "Cannot cancel: %(names)s already has a signed BIR e-invoice. "
                    "Create a Credit Note with correction code '04 - Cancellation' instead.",
                    names=", ".join(signed_moves.mapped("name")),
                )
            )
        return super().button_cancel()

    def unlink(self):
        signed_moves = self.filtered("eis_has_signed_doc")
        if signed_moves:
            raise UserError(
                self.env._(
                    "Cannot delete: %(names)s already has a signed BIR e-invoice. "
                    "Issued e-invoices cannot be deleted; create a Credit Note instead.",
                    names=", ".join(signed_moves.mapped("name")),
                )
            )
        return super().unlink()

    # -------------------------------------------------------------------------
    # Extraction Hooks (extensible by ph_eis_discount)
    # -------------------------------------------------------------------------

    def _eis_extract_line_values(self, line, sign: Decimal, rate_to_php: Decimal) -> dict:
        """Extract pre-discount PHP SalesAmt, UnitCost, and item/privilege discounts for one product line.

        Returns dict with Decimal values:
            qty, unit_cost, sales_amt, reg_dscnt_amt, spe_dscnt_amt, sc_amt, pwd_amt, vat_amt
        Overridden by ph_eis_discount when l10n_ph_invoice is installed.
        """
        self.ensure_one()
        qty = abs(_to_dec(line.quantity))
        if qty == ZERO:
            return {
                "qty": ZERO,
                "unit_cost": ZERO,
                "sales_amt": ZERO,
                "reg_dscnt_amt": ZERO,
                "spe_dscnt_amt": ZERO,
                "sc_amt": ZERO,
                "pwd_amt": ZERO,
                "vat_amt": ZERO,
            }

        # Use Odoo's tax engine on the line WITHOUT discount to get exact VAT-exclusive gross subtotal
        company = self.company_id
        base_line_gross = self._prepare_product_base_line_for_taxes_computation(line)
        base_line_gross["discount"] = 0.0
        self.env["account.tax"]._add_tax_details_in_base_line(base_line_gross, company)
        self.env["account.tax"]._round_base_lines_tax_details([base_line_gross], company)

        base_line_net = self._prepare_product_base_line_for_taxes_computation(line)
        self.env["account.tax"]._add_tax_details_in_base_line(base_line_net, company)
        self.env["account.tax"]._round_base_lines_tax_details([base_line_net], company)

        gross_excl_php = q2(_to_dec(base_line_gross["tax_details"]["total_excluded"]) * sign)
        net_excl_php = q2(_to_dec(base_line_net["tax_details"]["total_excluded"]) * sign)

        reg_dscnt = q2(gross_excl_php - net_excl_php)
        unit_cost = q2(gross_excl_php / qty)

        # Extract actual VAT tax amount for this line (excluding withholding taxes)
        vat_amt = ZERO
        for tax_data in base_line_net["tax_details"].get("taxes_data", []):
            tax = tax_data["tax"]
            if not tax._eis_get_withholding_category():
                vat_amt += _to_dec(tax_data["tax_amount"]) * sign

        return {
            "qty": qty,
            "unit_cost": unit_cost,
            "sales_amt": gross_excl_php,
            "reg_dscnt_amt": reg_dscnt,
            "spe_dscnt_amt": ZERO,
            "sc_amt": ZERO,
            "pwd_amt": ZERO,
            "vat_amt": q2(vat_amt),
        }

    def _eis_build_invoice_input(self) -> EisInvoiceInput:
        """Map this posted account.move into a pure-Python EisInvoiceInput."""
        self.ensure_one()
        company = self.company_id

        if company.eis_mode == "disabled":
            raise UserError(self.env._("BIR EIS is disabled for company '%s'.", company.name))
        if self.state != "posted":
            raise UserError(self.env._("Invoice '%s' must be posted before EIS validation.", self.name))
        if self.move_type not in ("out_invoice", "out_refund"):
            raise UserError(self.env._("Only customer invoices and credit notes are supported for BIR EIS."))

        # RMC 98-2026: Permit to Issue (PTI) required before official e-invoices
        if company.eis_mode in ("generate", "production"):
            if not company.eis_pti_number or not company.eis_pti_date:
                raise UserError(
                    self.env._(
                        "Permit to Issue (PTI) Number and Date are required before issuing official "
                        "e-invoices (RMC 98-2026). Configure them in Accounting > Settings > BIR EIS."
                    )
                )

        # Document type & correction detection
        is_refund = self.move_type == "out_refund"
        is_debit = bool(getattr(self, "debit_origin_id", False))
        if is_refund:
            doc_type = "03"
            corr_yn = "Y"
            sign = Decimal("-1")
        elif is_debit:
            doc_type = "01"
            corr_yn = "Y"
            sign = Decimal("1")
        else:
            doc_type = "01"
            corr_yn = "N"
            sign = Decimal("1")

        correction_cd = self.eis_correction_code or ("03" if is_debit else "")

        # Seller info
        seller_tin, seller_branch = parse_ph_tin_and_branch(
            company.vat, get_partner_branch_code(company.partner_id)
        )
        seller = EisPartyInput(
            tin=seller_tin,
            branch_cd=seller_branch,
            reg_nm=(company.eis_registered_name or company.name or "").strip(),
            business_nm=(company.eis_trade_name or "").strip(),
            email=(company.email or "").strip(),
            reg_addr=_format_address(company.partner_id),
            seller_type=company.eis_seller_type or "0",
        )

        # Buyer info
        buyer_partner = self.partner_id.commercial_partner_id
        buyer_tin_raw, buyer_branch = parse_ph_tin_and_branch(
            buyer_partner.vat, get_partner_branch_code(buyer_partner)
        )
        if not buyer_tin_raw:
            if (
                buyer_partner.is_company
                and buyer_partner.country_id.code == "PH"
                and not self.eis_unregistered_buyer_confirmed
            ):
                raise UserError(
                    self.env._(
                        "Buyer '%(buyer)s' is a Philippine company with no TIN. Enter their 9-digit TIN "
                        "or check 'Confirm Unregistered PH Company Buyer' on the EIS tab to use 000000000.",
                        buyer=buyer_partner.name,
                    )
                )
            buyer_tin = UNREGISTERED_BUYER_TIN
        else:
            buyer_tin = buyer_tin_raw

        shipping_partner = self.partner_shipping_id if hasattr(self, "partner_shipping_id") else False
        buyer = EisPartyInput(
            tin=buyer_tin,
            branch_cd=buyer_branch,
            reg_nm=(buyer_partner.name or "").strip(),
            business_nm=(buyer_partner.eis_trade_name or "").strip(),
            email=(self.partner_id.email or buyer_partner.email or "").strip(),
            reg_addr=_format_address(buyer_partner),
            dev_addr=_format_address(shipping_partner) if shipping_partner else "",
            air_num=(self.eis_airway_bill_no or "").strip(),
            air_num_dt=self.eis_airway_bill_date.strftime("%Y%m%d") if self.eis_airway_bill_date else "",
            lad_num=(self.eis_bill_of_lading_no or "").strip(),
            lad_num_dt=self.eis_bill_of_lading_date.strftime("%Y%m%d") if self.eis_bill_of_lading_date else "",
        )

        # Tax group mapping & charge mapping
        tax_class_map = self.env["ph.eis.tax.mapping"].get_trans_class_map(company)
        charge_map = {
            m.product_id.id: m.charge_type
            for m in self.env["ph.eis.charge.mapping"].search([("company_id", "=", company.id)])
        }

        # Foreign currency info
        is_foreign = self.currency_id != company.currency_id
        for_cur = None
        rate_to_php = Decimal("1")
        if is_foreign:
            amt_total_cur = abs(_to_dec(self.amount_total))
            amt_total_php = abs(_to_dec(self.amount_total_signed))
            if amt_total_cur > ZERO:
                rate_to_php = amt_total_php / amt_total_cur
            elif self.invoice_currency_rate:
                rate_to_php = Decimal("1") / _to_dec(self.invoice_currency_rate)
            for_cur = EisForCurInput(
                currency=self.currency_id.name,
                conv_rate=q2(rate_to_php),
                forex_amt=q2(_to_dec(self.amount_total) * sign),
            )

        # Process invoice lines
        product_lines = self.invoice_line_ids.filtered(lambda l: l.display_type == "product")
        if not product_lines:
            raise UserError(self.env._("Invoice '%s' has no product lines.", self.name))

        eis_lines: list[EisLineInput] = []
        other_tax_rev = ZERO
        other_non_tax_charge = ZERO

        for line in product_lines:
            # Check if line is mapped as OtherTaxRev or OtherNonTaxCharge
            charge_type = charge_map.get(line.product_id.id) if line.product_id else None
            if charge_type:
                line_php = q2(_to_dec(-line.balance))  # credit balance = positive revenue
                if charge_type == "other_tax_rev":
                    other_tax_rev += line_php
                else:
                    other_non_tax_charge += line_php
                continue

            # Determine TransClass from non-withholding tax group
            non_wh_taxes = line.tax_ids.filtered(lambda t: not t._eis_get_withholding_category())
            if not non_wh_taxes:
                raise UserError(
                    self.env._(
                        "Invoice line '%(line)s' has no mapped sales tax. Every product line must have "
                        "a tax whose Tax Group is mapped in EIS Tax Mappings.",
                        line=line.name or line.product_id.display_name,
                    )
                )
            mapped_classes = set()
            for tax in non_wh_taxes:
                tc = tax_class_map.get(tax.tax_group_id.id)
                if not tc:
                    raise UserError(
                        self.env._(
                            "Tax group '%(group)s' on line '%(line)s' is not mapped to a BIR Transaction Class. "
                            "Configure it in Accounting > Configuration > BIR EIS > Tax Mappings.",
                            group=tax.tax_group_id.name,
                            line=line.name or line.product_id.display_name,
                        )
                    )
                mapped_classes.add(tc)
            if len(mapped_classes) > 1:
                raise UserError(
                    self.env._(
                        "Invoice line '%(line)s' has multiple conflicting BIR Transaction Classes: %(classes)s.",
                        line=line.name,
                        classes=", ".join(sorted(mapped_classes)),
                    )
                )
            trans_class = next(iter(mapped_classes))

            extracted = self._eis_extract_line_values(line, sign, rate_to_php)
            nm = (line.product_id.display_name if line.product_id else line.name or "").strip()
            desc = " ".join((line.name or nm).split())
            unit = (line.product_uom_id.name if line.product_uom_id else "").strip()

            eis_lines.append(EisLineInput(
                nm=nm,
                desc=desc,
                qty=extracted["qty"],
                unit=unit,
                unit_cost=extracted["unit_cost"],
                sales_amt=extracted["sales_amt"],
                reg_dscnt_amt=extracted["reg_dscnt_amt"],
                spe_dscnt_amt=extracted["spe_dscnt_amt"],
                trans_class=trans_class,
                vat_amt=extracted["vat_amt"],
                sc_amt=extracted["sc_amt"],
                pwd_amt=extracted["pwd_amt"],
            ))

        # Extract actual posted VAT per TransClass and withholding totals directly from posted tax move lines
        vat_by_class: dict[str, Decimal] = {}
        withhold_income = ZERO
        withhold_bus_vat = ZERO
        withhold_bus_pt = ZERO

        for tax_line in self.line_ids.filtered(lambda l: l.display_type == "tax" and l.tax_line_id):
            tax = tax_line.tax_line_id
            wh_cat = tax._eis_get_withholding_category()
            # On sales invoice: VAT is a credit (-balance > 0); withholding tax is a debit (+balance > 0)
            if wh_cat:
                wh_amt = q2(_to_dec(tax_line.balance))  # positive on invoice, negative on credit note
                if wh_cat == "income":
                    withhold_income += wh_amt
                elif wh_cat == "vat":
                    withhold_bus_vat += wh_amt
                elif wh_cat == "pt":
                    withhold_bus_pt += wh_amt
            else:
                tc = tax_class_map.get(tax.tax_group_id.id)
                if tc:
                    vat_by_class[tc] = q2(vat_by_class.get(tc, ZERO) + _to_dec(-tax_line.balance))

        # Expected posted net payable in PHP: receivable balance (positive on invoice, negative on credit note)
        receivable_lines = self.line_ids.filtered(lambda l: l.display_type == "payment_term")
        expected_net_pay = q2(sum((_to_dec(l.balance) for l in receivable_lines), ZERO))

        # Also update ForCur.ForexAmt to match net payable in foreign currency if withholding is present
        if is_foreign and for_cur is not None:
            forex_net = q2(sum((_to_dec(l.amount_currency) for l in receivable_lines), ZERO))
            for_cur = EisForCurInput(
                currency=for_cur.currency,
                conv_rate=for_cur.conv_rate,
                forex_amt=forex_net,
            )

        # PrevUniqueId resolution for corrections / credit notes
        prev_uids_by_class: dict[str, str] = {}
        extra_prev_uids: list[str] = []
        if corr_yn == "Y":
            origin_move = self.reversed_entry_id or getattr(self, "debit_origin_id", False)
            if origin_move:
                # Pre-PTT check in production mode (Annex B Row 17b)
                if (
                    company.eis_mode == "production"
                    and company.eis_ptt_date
                    and origin_move.invoice_date
                    and origin_move.invoice_date < company.eis_ptt_date
                ):
                    raise UserError(
                        self.env._(
                            "Original invoice '%(orig)s' is dated %(orig_dt)s, prior to the company's "
                            "PTT approval date (%(ptt_dt)s). Per BIR Annex B, corrections to pre-PTT "
                            "documents must not be transmitted to EIS.",
                            orig=origin_move.name,
                            orig_dt=origin_move.invoice_date,
                            ptt_dt=company.eis_ptt_date,
                        )
                    )
                for orig_doc in origin_move.eis_document_ids.filtered(lambda d: not d.replacement_document_id):
                    if orig_doc.trans_class not in prev_uids_by_class:
                        prev_uids_by_class[orig_doc.trans_class] = orig_doc.eis_unique_id
                    else:
                        extra_prev_uids.append(orig_doc.eis_unique_id)
            elif self.eis_unmanaged_original_confirmed:
                for tc in {l.trans_class for l in eis_lines}:
                    prev_uids_by_class[tc] = UNMANAGED_PREV_UNIQUE_ID

        issue_date_manila = to_manila_date(self.invoice_date or self.date)
        issue_dtm = issue_date_manila.strftime("%Y%m%d")

        return EisInvoiceInput(
            comp_invoice_id=(self.eis_manual_invoice_no or self.name or "").strip(),
            issue_dtm=issue_dtm,
            eis_cert_number=company._eis_get_active_cert_number(),
            doc_type=doc_type,
            corr_yn=corr_yn,
            correction_cd=correction_cd,
            prev_unique_ids_by_class=prev_uids_by_class,
            extra_prev_unique_ids=extra_prev_uids,
            rmk1=(self.eis_correction_reason or "").strip(),
            seller=seller,
            buyer=buyer,
            lines=eis_lines,
            ptu_num=(company.eis_ptu_number or "").strip(),
            expected_total_net_amt_pay=expected_net_pay,
            rmk2=(self.eis_discount_remarks or "").strip(),
            other_tax_rev=q2(other_tax_rev),
            other_non_tax_charge=q2(other_non_tax_charge),
            withhold_income=q2(withhold_income),
            withhold_bus_vat=q2(withhold_bus_vat),
            withhold_bus_pt=q2(withhold_bus_pt),
            deduct_withhold_bus_pt=company.eis_deduct_withhold_bus_pt,
            allow_rbe_vat=company.eis_allow_rbe_vat,
            for_cur=for_cur,
            vat_by_class=vat_by_class,
        )

    # -------------------------------------------------------------------------
    # Actions: Validate & Generate/Sign
    # -------------------------------------------------------------------------

    def action_eis_validate(self):
        """Validate invoice and create validated ph.eis.document records (one per TransClass)."""
        Doc = self.env["ph.eis.document"]
        Log = self.env["ph.eis.log"]
        builder = EisCasJsonBuilder()
        created_docs = Doc

        for move in self:
            existing_active = move.eis_document_ids.filtered(
                lambda d: not d.replacement_document_id and d.state != "rejected"
            )
            if existing_active:
                raise UserError(
                    self.env._(
                        "Invoice '%s' already has active EIS document(s). Only rejected documents can be replaced.",
                        move.name,
                    )
                )

            try:
                inv_input = move._eis_build_invoice_input()
                built_docs = builder.build(inv_input)
            except EisValidationError as exc:
                Log.log_event(move.company_id, "error", message=str(exc), record=move)
                raise UserError(self.env._("BIR EIS Validation Failed:\n%s", exc)) from exc

            origin_move = move.reversed_entry_id or getattr(move, "debit_origin_id", False)
            orig_by_class = {}
            if origin_move:
                for orig_doc in origin_move.eis_document_ids.filtered(lambda d: not d.replacement_document_id):
                    orig_by_class.setdefault(orig_doc.trans_class, orig_doc)

            rejected_by_class = {
                d.trans_class: d
                for d in move.eis_document_ids.filtered(
                    lambda d: d.state == "rejected" and not d.replacement_document_id
                )
            }

            env_mode = move.company_id.eis_mode
            for built in built_docs:
                # sudo(): check EisUniqueId uniqueness across all companies in the database
                uid = built.eis_unique_id
                while Doc.sudo().search_count([("eis_unique_id", "=", uid)]):
                    # Rebuild if an extraordinarily rare random collision occurs
                    built_docs_retry = builder.build(inv_input)
                    built = next(b for b in built_docs_retry if b.trans_class == built.trans_class)
                    uid = built.eis_unique_id

                orig_doc = orig_by_class.get(built.trans_class)
                doc = Doc.create({
                    "company_id": move.company_id.id,
                    "branch_id": move.company_id.partner_id.id,
                    "move_id": move.id,
                    "corrected_document_id": orig_doc.id if orig_doc else False,
                    "eis_unique_id": built.eis_unique_id,
                    "company_invoice_no": built.payload_dict["CompInvoiceId"],
                    "doc_type": built.payload_dict["DocType"],
                    "trans_class": built.trans_class,
                    "issue_date": to_manila_date(move.invoice_date or move.date),
                    "schema_version": builder.schema_version,
                    "environment": env_mode,
                    "is_correction": built.payload_dict["CorrYN"] == "Y",
                    "correction_code": built.payload_dict["CorrectionCd"] or False,
                    "previous_unique_id": built.payload_dict["PrevUniqueId"] or False,
                    "remarks": built.payload_dict["Rmk1"] or False,
                    "payload_json": built.payload_json,
                    "payload_sha256": built.payload_sha256,
                    "tot_net_item_sales": float(built.tot_net_item_sales),
                    "total_discount": float(built.total_discount),
                    "other_tax_rev": float(built.other_tax_rev),
                    "tot_net_sales_aft_disct": float(built.tot_net_sales_aft_disct),
                    "vat_amt": float(built.vat_amt),
                    "withhold_income": float(built.withhold_income),
                    "withhold_bus_vat": float(built.withhold_bus_vat),
                    "withhold_bus_pt": float(built.withhold_bus_pt),
                    "other_non_tax_charge": float(built.other_non_tax_charge),
                    "net_amt_pay": float(built.net_amt_pay),
                    "state": "validated",
                    "validation_warnings": "\n".join(built.warnings) if built.warnings else False,
                })
                if built.trans_class in rejected_by_class:
                    rejected_by_class[built.trans_class].write({"replacement_document_id": doc.id})
                created_docs |= doc

            Log.log_event(
                move.company_id,
                "validate",
                message=f"Validated {move.name}: generated {len(built_docs)} EIS document(s).",
                record=move,
            )
        return created_docs

    def action_eis_generate(self):
        """Validate, build, and sign EIS documents (used in 'generate' mode and before queueing)."""
        docs = self.action_eis_validate()
        docs.action_sign()
        return docs

    def action_eis_queue(self):
        """Validate/sign (if needed) and enqueue EIS documents into batch submissions.

        Never calls the BIR API synchronously so a BIR outage never blocks invoicing.
        """
        Submission = self.env["ph.eis.submission"]
        submissions = Submission
        for company in self.mapped("company_id"):
            company_moves = self.filtered(lambda m: m.company_id == company)
            signed_docs = self.env["ph.eis.document"]
            for move in company_moves:
                active = move.eis_document_ids.filtered(
                    lambda d: not d.replacement_document_id and d.state != "rejected"
                )
                if not active:
                    active = move.action_eis_generate()
                else:
                    validated = active.filtered(lambda d: d.state == "validated")
                    if validated:
                        validated.action_sign()
                signed_docs |= active.filtered(lambda d: d.state == "signed" and not d.submission_id)
            if signed_docs and company.eis_mode in ("sandbox", "production"):
                submissions |= Submission.create_batch_submissions(company, signed_docs)
        return submissions

    @api.constrains("eis_manual_invoice_no", "company_id")
    def _check_eis_manual_invoice_no_unique(self):
        for move in self:
            if not move.eis_manual_invoice_no:
                continue
            dup = self.search([
                ("id", "!=", move.id),
                ("company_id", "=", move.company_id.id),
                ("eis_manual_invoice_no", "=", move.eis_manual_invoice_no.strip()),
            ], limit=1)
            if dup:
                raise ValidationError(
                    self.env._(
                        "Manual Invoice Number '%(manual)s' is already linked to invoice '%(inv)s'. "
                        "Duplicate manual invoice numbers are not allowed.",
                        manual=move.eis_manual_invoice_no,
                        inv=dup.name,
                    )
                )

    def _eis_ensure_json_attachments(self):
        """Ensure each active signed ph.eis.document has a downloadable UTF-8 .json attachment."""
        Attachment = self.env["ir.attachment"]
        created = Attachment
        for move in self:
            signed_docs = move.eis_document_ids.filtered(
                lambda d: not d.replacement_document_id and d.state in SIGNED_OR_LATER_STATES
            )
            for doc in signed_docs:
                filename = f"{doc.eis_unique_id}.json"
                existing = Attachment.search([
                    ("res_model", "=", "account.move"),
                    ("res_id", "=", move.id),
                    ("name", "=", filename),
                ], limit=1)
                if not existing:
                    created |= Attachment.create({
                        "name": filename,
                        "type": "binary",
                        "datas": base64.b64encode(doc.payload_json.encode("utf-8")),
                        "mimetype": "application/json",
                        "res_model": "account.move",
                        "res_id": move.id,
                    })
        return created

    def action_eis_preview_json(self):
        """Preview formatted BIR EIS JSON payload(s) in a read-only modal."""
        self.ensure_one()
        active_docs = self.eis_document_ids.filtered(
            lambda d: not d.replacement_document_id and d.state != "rejected"
        )
        if active_docs:
            blocks = []
            for doc in active_docs:
                pretty = json.dumps(json.loads(doc.payload_json), indent=2, ensure_ascii=False)
                blocks.append(f"/* {doc.eis_unique_id} (Class {doc.trans_class}, State: {doc.state}) */\n{pretty}")
            preview_text = "\n\n".join(blocks)
        else:
            builder = EisCasJsonBuilder()
            try:
                inv_input = self._eis_build_invoice_input()
                built_docs = builder.build(inv_input)
            except EisValidationError as exc:
                raise UserError(self.env._("Cannot preview JSON — validation failed:\n%s", exc)) from exc
            blocks = []
            for built in built_docs:
                pretty = json.dumps(built.payload_dict, indent=2, ensure_ascii=False)
                blocks.append(f"/* PREVIEW ONLY (Class {built.trans_class}) */\n{pretty}")
            preview_text = "\n\n".join(blocks)

        wiz = self.env["ph.eis.json.preview.wizard"].create({
            "move_id": self.id,
            "preview_json": preview_text,
        })
        return {
            "name": self.env._("BIR EIS JSON Preview - %s", self.name),
            "type": "ir.actions.act_window",
            "res_model": "ph.eis.json.preview.wizard",
            "res_id": wiz.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_eis_check_status(self):
        """Poll BIR Inquiry Result API for all active submissions linked to these invoices."""
        submissions = self.mapped("eis_document_ids.submission_id").filtered(
            lambda s: s.state in ("submitted", "processing", "error")
        )
        if not submissions:
            raise UserError(self.env._("No pending or in-processing BIR EIS submissions found for the selected invoice(s)."))
        submissions.action_poll_result()
        return True

    def action_eis_download_json(self):
        """Download signed BIR EIS JSON payload(s) for this invoice."""
        self.ensure_one()
        signed_docs = self.eis_document_ids.filtered(
            lambda d: not d.replacement_document_id and d.state in SIGNED_OR_LATER_STATES
        )
        if not signed_docs:
            raise UserError(self.env._("No signed BIR EIS documents exist yet for '%s'.", self.name))

        Attachment = self.env["ir.attachment"]
        if len(signed_docs) == 1:
            doc = signed_docs[0]
            self._eis_ensure_json_attachments()
            att = Attachment.search([
                ("res_model", "=", "account.move"),
                ("res_id", "=", self.id),
                ("name", "=", f"{doc.eis_unique_id}.json"),
            ], limit=1)
        else:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for doc in signed_docs:
                    zf.writestr(f"{doc.eis_unique_id}.json", doc.payload_json.encode("utf-8"))
            safe_name = (self.name or str(self.id)).replace("/", "_")
            att = Attachment.create({
                "name": f"BIR_EIS_{safe_name}.zip",
                "type": "binary",
                "datas": base64.b64encode(buf.getvalue()),
                "mimetype": "application/zip",
                "res_model": "account.move",
                "res_id": self.id,
            })
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{att.id}?download=true",
            "target": "self",
        }
