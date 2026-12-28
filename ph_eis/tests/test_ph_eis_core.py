# Part of ph_eis. See LICENSE file for full copyright and licensing details.

import json
import os
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.l10n_ph.tests.common import TestPhCommon
from ..tools.crypto import verify_jws


def _make_rsa_pair():
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    pub_pem = priv.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    return priv_pem, pub_pem


@tagged("post_install_l10n", "post_install", "-at_install")
class TestPhEisCore(TestPhCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data["company"]
        cls.priv_pem, cls.pub_pem = _make_rsa_pair()

        cls.company.write({
            "vat": "123-456-789-000",
            "street": "123 Ayala Avenue",
            "city": "Makati City",
            "email": "seller@company.ph",
            "eis_mode": "generate",
            "eis_seller_type": "0",
            "eis_pti_number": "PTI-2026-00001",
            "eis_pti_date": date(2026, 7, 1),
            "eis_ptu_number": "AC_001_012026_000001",
            "eis_cert_number": "20111111",
            "eis_sandbox_cert_number": "20111111",
            "eis_sandbox_key_id": "testkid01",
            "eis_secret_backend": "env",
        })

        ChartTemplate = cls.env["account.chart.template"].with_company(cls.company)
        cls.tax_vat_12 = ChartTemplate.ref("l10n_ph_tax_sale_12")
        cls.tax_exempt = ChartTemplate.ref("l10n_ph_tax_sale_0_exempt")
        cls.tax_zr = ChartTemplate.ref("l10n_ph_tax_sale_0_zr")
        cls.tax_wh_2 = ChartTemplate.ref("l10n_ph_tax_sale_2_wi120")

        cls.buyer_ph = cls.env["res.partner"].create({
            "name": "Peña Buyer Corporation",
            "is_company": True,
            "country_id": cls.env.ref("base.ph").id,
            "vat": "987-654-321-101",
            "street": "456 Ortigas Ave",
            "city": "Pasig City",
            "email": "buyer@pena.ph",
        })
        cls.buyer_no_tin = cls.env["res.partner"].create({
            "name": "Unregistered PH Corp",
            "is_company": True,
            "country_id": cls.env.ref("base.ph").id,
        })
        cls.product_a = cls.env["product.product"].create({"name": "Product A", "list_price": 1500.0})
        cls.product_b = cls.env["product.product"].create({"name": "Product B", "list_price": 500.0})

    def _env_secrets_patch(self):
        return patch.dict(
            os.environ,
            {
                f"PH_EIS_{self.company.id}_SANDBOX_PRIVATE_KEY": self.priv_pem,
                f"PH_EIS_{self.company.id}_SANDBOX_PASSWORD": "TestPassword!123",
                f"PH_EIS_{self.company.id}_SANDBOX_APP_SECRET": "X8TD8UUEDTK7",
                "PH_EIS_MASTER_KEY": "test-external-master-key-12345",
            },
        )

    def test_01_reference_invoice_generate_sign_and_immutability(self):
        """Reference invoice: 2 lines (VATable + Exempt) + 2% EWT -> 2 signed immutable EIS docs."""
        move = self.env["account.move"].create({
            "move_type": "out_invoice",
            "partner_id": self.buyer_ph.id,
            "invoice_date": date(2026, 8, 1),
            "invoice_line_ids": [
                Command.create({
                    "product_id": self.product_a.id,
                    "name": "Product A",
                    "quantity": 2.0,
                    "price_unit": 1500.0,
                    "discount": 10.0,  # 300.00 regular discount
                    "tax_ids": [Command.set([self.tax_vat_12.id, self.tax_wh_2.id])],
                }),
                Command.create({
                    "product_id": self.product_b.id,
                    "name": "Product B",
                    "quantity": 1.0,
                    "price_unit": 500.0,
                    "tax_ids": [Command.set([self.tax_exempt.id, self.tax_wh_2.id])],
                }),
            ],
        })
        move.action_post()

        with self._env_secrets_patch():
            docs = move.action_eis_generate()

        self.assertEqual(len(docs), 2)
        self.assertEqual(move.eis_state, "signed")
        by_class = {d.trans_class: d for d in docs}
        d01, d03 = by_class["01"], by_class["03"]

        self.assertAlmostEqual(d01.tot_net_sales_aft_disct, 2700.00, places=2)
        self.assertAlmostEqual(d01.vat_amt, 324.00, places=2)
        self.assertAlmostEqual(d01.withhold_income, 54.00, places=2)
        self.assertAlmostEqual(d01.net_amt_pay, 2970.00, places=2)

        self.assertAlmostEqual(d03.tot_net_sales_aft_disct, 500.00, places=2)
        self.assertAlmostEqual(d03.vat_amt, 0.00, places=2)
        self.assertAlmostEqual(d03.withhold_income, 10.00, places=2)
        self.assertAlmostEqual(d03.net_amt_pay, 490.00, places=2)

        # Verify JWS signature and UTF-8 'ñ' preservation
        header, payload_bytes = verify_jws(d01.jws_token, self.pub_pem)
        self.assertEqual(header["kid"], "testkid01")
        parsed = json.loads(payload_bytes.decode("utf-8"))
        self.assertEqual(parsed["BuyerInfo"]["RegNm"], "Peña Buyer Corporation")
        self.assertEqual(parsed["BuyerInfo"]["BranchCd"], "00101")

        # Post-signing immutability on ph.eis.document (even with sudo)
        with self.assertRaises(UserError):
            d01.sudo().write({"payload_json": "{}"})
        with self.assertRaises(UserError):
            d01.sudo().unlink()

        # Post-signing immutability on account.move
        with self.assertRaises(UserError):
            move.button_draft()
        with self.assertRaises(UserError):
            move.button_cancel()
        with self.assertRaises(UserError):
            move.unlink()

        # Credit note against split invoice links each class to its original EisUniqueId
        credit = self.env["account.move"].create({
            "move_type": "out_refund",
            "reversed_entry_id": move.id,
            "partner_id": self.buyer_ph.id,
            "invoice_date": date(2026, 8, 2),
            "eis_correction_code": "05",
            "eis_correction_reason": "Returned defective goods",
            "invoice_line_ids": [
                Command.create({
                    "product_id": self.product_a.id,
                    "name": "Product A",
                    "quantity": 1.0,
                    "price_unit": 1500.0,
                    "discount": 10.0,
                    "tax_ids": [Command.set([self.tax_vat_12.id])],
                }),
            ],
        })
        credit.action_post()
        with self._env_secrets_patch():
            cn_docs = credit.action_eis_generate()

        self.assertEqual(len(cn_docs), 1)
        cn_payload = json.loads(cn_docs[0].payload_json)
        self.assertEqual(cn_payload["DocType"], "03")
        self.assertEqual(cn_payload["CorrYN"], "Y")
        self.assertEqual(cn_payload["CorrectionCd"], "05")
        self.assertEqual(cn_payload["PrevUniqueId"], d01.eis_unique_id)
        self.assertEqual(cn_payload["ItemList"][0]["Qty"], 1.0)
        self.assertEqual(cn_payload["ItemList"][0]["UnitCost"], -1500.0)
        self.assertEqual(cn_payload["VATAmt"], -162.0)

    def test_02_missing_tin_and_missing_pti_guards(self):
        move = self.env["account.move"].create({
            "move_type": "out_invoice",
            "partner_id": self.buyer_no_tin.id,
            "invoice_date": date(2026, 8, 1),
            "invoice_line_ids": [
                Command.create({
                    "product_id": self.product_b.id,
                    "name": "Product B",
                    "quantity": 1.0,
                    "price_unit": 500.0,
                    "tax_ids": [Command.set([self.tax_exempt.id])],
                }),
            ],
        })
        move.action_post()

        # Unconfirmed PH company buyer without TIN must block
        with self.assertRaises(UserError):
            move.action_eis_validate()

        # Confirming allows generation with 000000000
        move.eis_unregistered_buyer_confirmed = True
        docs = move.action_eis_validate()
        parsed = json.loads(docs[0].payload_json)
        self.assertEqual(parsed["BuyerInfo"]["Tin"], "000000000")

        # Missing PTI blocks official generate mode
        self.company.eis_pti_number = False
        move2 = move.copy({"invoice_date": date(2026, 8, 2), "eis_unregistered_buyer_confirmed": True})
        move2.action_post()
        with self.assertRaises(UserError):
            move2.action_eis_validate()

    def test_03_single_tin_enforcement_and_branch_allowed(self):
        # Branch sharing the SAME 9-digit TIN is allowed
        branch = self.env["res.company"].create({
            "name": "Branch 001",
            "country_id": self.env.ref("base.ph").id,
            "vat": "123-456-789-001",
            "eis_mode": "generate",
        })
        self.assertEqual(branch.eis_mode, "generate")

        # Second legal entity with a DIFFERENT 9-digit TIN must be blocked (RMC 110-2026)
        other = self.env["res.company"].create({
            "name": "Different Legal Entity Corp",
            "country_id": self.env.ref("base.ph").id,
            "vat": "555-666-777-000",
        })
        with self.assertRaises(ValidationError):
            other.write({"eis_mode": "generate"})

    def test_04_production_mode_guardrail_and_log_sanitization(self):
        # Production mode blocked when PTT / prod host / connection test / confirm missing
        with self.assertRaises(ValidationError):
            self.company.write({"eis_mode": "production"})

        # Encrypted DB secret storage & log redaction check
        with self._env_secrets_patch():
            self.company.eis_secret_backend = "encrypted_db"
            self.company._eis_set_encrypted_secret("password", "SuperSecretPass!99", "sandbox")
            self.assertNotIn("SuperSecretPass!99", self.company.eis_sandbox_password_enc or "")
            self.assertEqual(self.company._eis_get_secret("password", "sandbox"), "SuperSecretPass!99")

        log = self.env["ph.eis.log"].log_event(
            self.company,
            "error",
            message='Failed auth: Bearer abcdef123456 {"password": "SuperSecretPass!99"}',
        )
        self.assertNotIn("abcdef123456", log.message)
        self.assertNotIn("SuperSecretPass!99", log.message)
        with self.assertRaises(UserError):
            log.write({"message": "tampered"})
        with self.assertRaises(UserError):
            log.unlink()

    def test_05_vat_inclusive_and_foreign_currency(self):
        tax_incl = self.env["account.tax"].create({
            "name": "12% VAT Incl Test",
            "amount": 12.0,
            "amount_type": "percent",
            "type_tax_use": "sale",
            "price_include_override": "tax_included",
            "tax_group_id": self.tax_vat_12.tax_group_id.id,
        })
        move_incl = self.env["account.move"].create({
            "move_type": "out_invoice",
            "partner_id": self.buyer_ph.id,
            "invoice_date": date(2026, 8, 1),
            "invoice_line_ids": [
                Command.create({
                    "product_id": self.product_b.id,
                    "name": "VAT Inclusive Item",
                    "quantity": 1.0,
                    "price_unit": 1120.0,
                    "tax_ids": [Command.set([tax_incl.id])],
                }),
            ],
        })
        move_incl.action_post()
        docs = move_incl.action_eis_validate()
        self.assertAlmostEqual(docs[0].tot_net_sales_aft_disct, 1000.00, places=2)
        self.assertAlmostEqual(docs[0].vat_amt, 120.00, places=2)
        self.assertAlmostEqual(docs[0].net_amt_pay, 1120.00, places=2)

        # Foreign currency USD invoice
        usd = self.env.ref("base.USD")
        usd.active = True
        self.env["res.currency.rate"].create({
            "name": date(2026, 8, 1),
            "currency_id": usd.id,
            "company_id": self.company.id,
            "inverse_company_rate": 55.0,
        })
        move_usd = self.env["account.move"].create({
            "move_type": "out_invoice",
            "partner_id": self.buyer_ph.id,
            "currency_id": usd.id,
            "invoice_date": date(2026, 8, 1),
            "eis_airway_bill_no": "AWB-12345",
            "eis_airway_bill_date": date(2026, 8, 1),
            "invoice_line_ids": [
                Command.create({
                    "product_id": self.product_b.id,
                    "name": "Export Goods",
                    "quantity": 2.0,
                    "price_unit": 100.0,
                    "tax_ids": [Command.set([self.tax_zr.id])],
                }),
            ],
        })
        move_usd.action_post()
        docs_usd = move_usd.action_eis_validate()
        payload_usd = json.loads(docs_usd[0].payload_json)
        self.assertEqual(payload_usd["TransClass"], "02")
        self.assertEqual(payload_usd["ForCur"]["Currency"], "USD")
        self.assertEqual(payload_usd["ForCur"]["ForexAmt"], 200.0)
        self.assertEqual(payload_usd["NetAmtPay"], 11000.0)
        self.assertEqual(payload_usd["BuyerInfo"]["AirNum"], "AWB-12345")

    def test_06_neutralize_sql(self):
        with self._env_secrets_patch():
            self.company.eis_secret_backend = "encrypted_db"
            self.company._eis_set_encrypted_secret("password", "SecretForNeutralize", "sandbox")
            self.assertTrue(self.company.eis_sandbox_password_enc)

        sql_path = os.path.join(os.path.dirname(__file__), "..", "data", "neutralize.sql")
        with open(sql_path, "r", encoding="utf-8") as f:
            self.env.cr.execute(f.read())
        self.company.invalidate_recordset()
        self.assertEqual(self.company.eis_mode, "disabled")
        self.assertFalse(self.company.eis_sandbox_password_enc)
