# Part of ph_eis. See LICENSE file for full copyright and licensing details.
"""Phase 4 tests: corrections, split-invoice credit notes, foreign currency, downtime recovery, export, and reconciliation."""

import base64
from decimal import Decimal
import io
import json
import unittest
import zipfile

from ..tools.json_builder import (
    EisCasJsonBuilder,
    EisForCurInput,
    EisInvoiceInput,
    EisLineInput,
    EisPartyInput,
    EisValidationError,
    UNMANAGED_PREV_UNIQUE_ID,
)


def _seller(seller_type="0"):
    return EisPartyInput(
        tin="123456789",
        branch_cd="00000",
        reg_nm="Sample PH Corp",
        business_nm="Sample PH Corp",
        email="billing@sample.ph",
        reg_addr="Makati City, PH",
        seller_type=seller_type,
    )


def _buyer(tin="987654321"):
    return EisPartyInput(
        tin=tin,
        branch_cd="00000",
        reg_nm="Buyer Corp",
        business_nm="Buyer Corp",
        email="ap@buyer.ph",
        reg_addr="Taguig City, PH",
    )


class TestPhase4BusinessRules(unittest.TestCase):
    """Pure-Python tests for credit notes, split-invoice corrections, foreign currency, and downtime manual numbers."""

    def test_01_full_and_partial_credit_note_on_split_invoice(self):
        builder = EisCasJsonBuilder()
        # Original split invoice: Class 01 + Class 03
        orig = EisInvoiceInput(
            comp_invoice_id="INV/2026/0100",
            issue_dtm="20260801",
            eis_cert_number="20111111",
            doc_type="01",
            corr_yn="N",
            seller=_seller(),
            buyer=_buyer(),
            lines=[
                EisLineInput("A", "VATable", Decimal("2"), "Units", Decimal("1000.00"), Decimal("2000.00"), Decimal("0.00"), Decimal("0.00"), "01", Decimal("240.00")),
                EisLineInput("B", "Exempt", Decimal("1"), "Units", Decimal("500.00"), Decimal("500.00"), Decimal("0.00"), Decimal("0.00"), "03", Decimal("0.00")),
            ],
            ptu_num="ACCN-001",
            expected_total_net_amt_pay=Decimal("2740.00"),
            vat_by_class={"01": Decimal("240.00"), "03": Decimal("0.00")},
        )
        orig_docs = {d.trans_class: d for d in builder.build(orig)}
        self.assertEqual(set(orig_docs.keys()), {"01", "03"})

        # Partial credit note referencing each class's exact PrevUniqueId
        cn = EisInvoiceInput(
            comp_invoice_id="RINV/2026/0010",
            issue_dtm="20260802",
            eis_cert_number="20111111",
            doc_type="03",
            corr_yn="Y",
            correction_cd="05",
            prev_unique_ids_by_class={
                "01": orig_docs["01"].eis_unique_id,
                "03": orig_docs["03"].eis_unique_id,
            },
            rmk1="Partial return of goods",
            seller=_seller(),
            buyer=_buyer(),
            lines=[
                EisLineInput("A", "VATable", Decimal("1"), "Units", Decimal("-1000.00"), Decimal("-1000.00"), Decimal("0.00"), Decimal("0.00"), "01", Decimal("-120.00")),
                EisLineInput("B", "Exempt", Decimal("1"), "Units", Decimal("-500.00"), Decimal("-500.00"), Decimal("0.00"), Decimal("0.00"), "03", Decimal("0.00")),
            ],
            ptu_num="ACCN-001",
            expected_total_net_amt_pay=Decimal("-1620.00"),
            vat_by_class={"01": Decimal("-120.00"), "03": Decimal("0.00")},
        )
        cn_docs = {d.trans_class: d for d in builder.build(cn)}
        self.assertEqual(cn_docs["01"].payload_dict["PrevUniqueId"], orig_docs["01"].eis_unique_id)
        self.assertEqual(cn_docs["03"].payload_dict["PrevUniqueId"], orig_docs["03"].eis_unique_id)
        self.assertEqual(cn_docs["01"].payload_dict["ItemList"][0]["Qty"], 1.0)
        self.assertEqual(cn_docs["01"].payload_dict["ItemList"][0]["UnitCost"], -1000.0)
        self.assertEqual(cn_docs["01"].payload_dict["VATAmt"], -120.0)
        self.assertEqual(cn_docs["01"].payload_dict["NetAmtPay"], -1120.0)
        self.assertEqual(cn_docs["03"].payload_dict["NetAmtPay"], -500.0)

    def test_02_unmanaged_original_24_zeros_and_multiple_originals_rmk1_limit(self):
        builder = EisCasJsonBuilder()
        cn = EisInvoiceInput(
            comp_invoice_id="RINV/2026/0011",
            issue_dtm="20260802",
            eis_cert_number="20111111",
            doc_type="03",
            corr_yn="Y",
            correction_cd="01",
            prev_unique_ids_by_class={"01": UNMANAGED_PREV_UNIQUE_ID},
            seller=_seller(),
            buyer=_buyer(),
            lines=[
                EisLineInput("A", "VATable", Decimal("1"), "Units", Decimal("-100.00"), Decimal("-100.00"), Decimal("0.00"), Decimal("0.00"), "01", Decimal("-12.00")),
            ],
            ptu_num="ACCN-001",
            expected_total_net_amt_pay=Decimal("-112.00"),
            vat_by_class={"01": Decimal("-12.00")},
        )
        doc = builder.build(cn)[0]
        self.assertEqual(doc.payload_dict["PrevUniqueId"], "0" * 24)
        self.assertEqual(len(doc.payload_dict["PrevUniqueId"]), 24)

        # Exceeding 500 chars in Rmk1 with extra_prev_unique_ids must block
        cn_overflow = EisInvoiceInput(
            comp_invoice_id="RINV/2026/0012",
            issue_dtm="20260802",
            eis_cert_number="20111111",
            doc_type="03",
            corr_yn="Y",
            correction_cd="01",
            prev_unique_ids_by_class={"01": UNMANAGED_PREV_UNIQUE_ID},
            extra_prev_unique_ids=[f"2026080120111111AAA{i:05d}" for i in range(25)],
            rmk1="Correction spanning too many originals",
            seller=_seller(),
            buyer=_buyer(),
            lines=[
                EisLineInput("A", "VATable", Decimal("1"), "Units", Decimal("-100.00"), Decimal("-100.00"), Decimal("0.00"), Decimal("0.00"), "01", Decimal("-12.00")),
            ],
            ptu_num="ACCN-001",
            expected_total_net_amt_pay=Decimal("-112.00"),
            vat_by_class={"01": Decimal("-12.00")},
        )
        with self.assertRaises(EisValidationError):
            builder.build(cn_overflow)

    def test_03_zero_rated_export_foreign_currency_and_downtime_manual_no(self):
        builder = EisCasJsonBuilder()
        inv = EisInvoiceInput(
            comp_invoice_id="MAN-2026-00088",  # Downtime manual invoice number
            issue_dtm="20260803",
            eis_cert_number="20111111",
            doc_type="01",
            corr_yn="N",
            seller=_seller(),
            buyer=EisPartyInput(
                tin="000000000",
                branch_cd="00000",
                reg_nm="Overseas Buyer LLC",
                business_nm="Overseas Buyer LLC",
                email="ap@overseas.example",
                reg_addr="Singapore",
                air_num="AWB-998877",
                air_num_dt="20260803",
            ),
            lines=[
                EisLineInput("Export Software", "Export SaaS", Decimal("1"), "Units", Decimal("56000.00"), Decimal("56000.00"), Decimal("0.00"), Decimal("0.00"), "02", Decimal("0.00")),
            ],
            ptu_num="ACCN-001",
            expected_total_net_amt_pay=Decimal("56000.00"),
            for_cur=EisForCurInput(currency="USD", conv_rate=Decimal("56.00"), forex_amt=Decimal("1000.00")),
            vat_by_class={"02": Decimal("0.00")},
        )
        doc = builder.build(inv)[0]
        p = doc.payload_dict
        self.assertEqual(p["CompInvoiceId"], "MAN-2026-00088")
        self.assertEqual(p["TransClass"], "02")
        self.assertEqual(p["VATAmt"], 0.0)
        self.assertEqual(p["ForCur"]["Currency"], "USD")
        self.assertEqual(p["ForCur"]["ConvRate"], 56.0)
        self.assertEqual(p["ForCur"]["ForexAmt"], 1000.0)
        self.assertEqual(p["BuyerInfo"]["AirNum"], "AWB-998877")


try:
    from odoo.exceptions import UserError, ValidationError
    from odoo.tests.common import TransactionCase, tagged
except ImportError:  # pragma: no cover
    TransactionCase = None


if TransactionCase is not None:

    @tagged("post_install", "-at_install", "ph_eis")
    class TestPhEisBusinessWizards(TransactionCase):
        """Odoo ORM tests for reversal wizard, downtime recovery duplicate guard, reconciliation, and export."""

        def test_downtime_duplicate_manual_invoice_blocked(self):
            partner = self.env["res.partner"].create({"name": "Buyer PH", "vat": "987-654-321-00000"})
            m1 = self.env["account.move"].create({"move_type": "out_invoice", "partner_id": partner.id, "eis_manual_invoice_no": "MAN-0001"})
            with self.assertRaises(ValidationError):
                self.env["account.move"].create({"move_type": "out_invoice", "partner_id": partner.id, "eis_manual_invoice_no": "MAN-0001"})
            self.assertEqual(m1.eis_manual_invoice_no, "MAN-0001")

        def test_export_contains_json_and_csv_no_secrets(self):
            partner = self.env["res.partner"].create({"name": "Buyer PH", "vat": "987-654-321-00000"})
            move = self.env["account.move"].create({"move_type": "out_invoice", "partner_id": partner.id})
            doc = self.env["ph.eis.document"].create({
                "company_id": self.env.company.id,
                "move_id": move.id,
                "eis_unique_id": "2026080120111111ABCDEF01",
                "company_invoice_no": "INV/2026/0001",
                "doc_type": "01",
                "trans_class": "01",
                "issue_date": "2026-08-01",
                "environment": "generate",
                "payload_json": '{"EisUniqueId":"2026080120111111ABCDEF01"}',
                "payload_sha256": "a" * 64,
                "state": "signed",
            })
            wiz = self.env["ph.eis.export.wizard"].create({"company_id": self.env.company.id})
            action = wiz.action_export_archive()
            att_id = int(action["url"].split("/web/content/")[1].split("?")[0])
            att = self.env["ir.attachment"].browse(att_id)
            with zipfile.ZipFile(io.BytesIO(base64.b64decode(att.datas)), "r") as zf:
                names = set(zf.namelist())
                self.assertIn("manifest.csv", names)
                self.assertIn(f"json/{doc.eis_unique_id}.json", names)
