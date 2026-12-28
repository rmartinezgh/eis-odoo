# Part of ph_eis. See LICENSE file for full copyright and licensing details.

import json
from datetime import datetime, timezone
from decimal import Decimal

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from odoo.tests import TransactionCase, tagged

from ..models.res_company import DEFAULT_BIR_CERT_PUBLIC_KEY
from ..tools.compat import parse_ph_tin_and_branch, to_manila_date
from ..tools.crypto import (
    EisCryptoError,
    aes_decrypt,
    aes_encrypt,
    decrypt_secret,
    encrypt_secret,
    generate_auth_key,
    generate_eis_unique_id,
    generate_submit_id,
    hmac_signature,
    rsa_encrypt,
    sign_jws,
    verify_jws,
)
from ..tools.json_builder import (
    EisCasJsonBuilder,
    EisForCurInput,
    EisInvoiceInput,
    EisLineInput,
    EisPartyInput,
    EisValidationError,
)


def _generate_test_rsa_keypair() -> tuple[str, str]:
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


@tagged("post_install", "-at_install")
class TestPhEisCryptoAndBuilder(TransactionCase):

    def _base_seller(self, seller_type="0"):
        return EisPartyInput(
            tin="123456789",
            branch_cd="00000",
            reg_nm="Sample Seller Corp.",
            business_nm="Sample Seller",
            email="billing@seller.ph",
            reg_addr="123 Ayala Ave, Makati City, Philippines",
            seller_type=seller_type,
        )

    def _base_buyer(self):
        return EisPartyInput(
            tin="987654321",
            branch_cd="00001",
            reg_nm="Sample Buyer Inc.",
            business_nm="",
            email="ap@buyer.ph",
            reg_addr="456 Ortigas Ave, Pasig City, Philippines",
        )

    # -------------------------------------------------------------------------
    # Section 14 Fixed Cryptographic Test Vectors
    # -------------------------------------------------------------------------

    def test_fixed_hmac_and_aes_vectors(self):
        self.assertEqual(
            hmac_signature("X8TD8UUEDTK7", "20260801093015", "POST", "/api/authentication"),
            "Bearer l4Lg+SMueMFmbSz9G/5icqA5S94IfaZ+lpGY4CdntS0=",
        )
        self.assertEqual(
            hmac_signature(
                "WmZq4t7w!z$C&F)J@NcRfUjXn2r5u8x/",
                "20260801093015",
                "GET",
                "/api/invoice_result/20111111-20260801-be3cfa2c0b1e",
            ),
            "Bearer 3sJwvLxfHYEizhlc2WxcpVKBTWaRZjHe2jJJXrDT9OM=",
        )
        self.assertEqual(
            aes_encrypt("jws1,jws2", "WmZq4t7w!z$C&F)J@NcRfUjXn2r5u8x/"),
            "FG7CTnNeYi/ON3kXPFtZjw==",
        )
        self.assertEqual(
            aes_encrypt('{"Nm":"Peña"}', "WmZq4t7w!z$C&F)J@NcRfUjXn2r5u8x/"),
            "NbMbkIP2xcL/lDHcrqAPcQ==",
        )
        self.assertEqual(
            aes_decrypt("NbMbkIP2xcL/lDHcrqAPcQ==", "WmZq4t7w!z$C&F)J@NcRfUjXn2r5u8x/"),
            '{"Nm":"Peña"}',
        )

    def test_rsa_encrypt_and_245_byte_limit(self):
        auth_json = json.dumps({
            "userId": "testuser01",
            "password": "StrongPassword!123",
            "authKey": generate_auth_key(),
        })
        enc = rsa_encrypt(auth_json, DEFAULT_BIR_CERT_PUBLIC_KEY)
        self.assertTrue(len(enc) > 100)

        with self.assertRaises(EisCryptoError):
            rsa_encrypt("x" * 246, DEFAULT_BIR_CERT_PUBLIC_KEY)

    def test_jws_sign_and_verify_utf8_preserved(self):
        priv_pem, pub_pem = _generate_test_rsa_keypair()
        payload = '{"CompInvoiceId":"INV-1","BuyerInfo":{"RegNm":"Peña Trading"}}'.encode("utf-8")
        token = sign_jws(payload, priv_pem, "keypair01")
        header, verified_payload = verify_jws(token, pub_pem)
        self.assertEqual(header, {"alg": "RS256", "kid": "keypair01"})
        self.assertEqual(verified_payload, payload)

    def test_secret_envelope_encryption(self):
        master = "external-server-master-key-do-not-store-in-db"
        token = encrypt_secret("my-secret-pass", master)
        self.assertNotIn("my-secret-pass", token)
        self.assertEqual(decrypt_secret(token, master), "my-secret-pass")
        with self.assertRaises(EisCryptoError):
            decrypt_secret(token, "wrong-master-key")

    def test_identifiers_and_manila_midnight(self):
        uid = generate_eis_unique_id("20260801", "20111111")
        self.assertEqual(len(uid), 24)
        self.assertTrue(uid.startswith("2026080120111111"))
        self.assertEqual(uid, uid.upper())

        sid = generate_submit_id("20111111", "20260801")
        self.assertRegex(sid, r"^20111111-20260801-[0-9a-f]{12}$")

        # 2026-08-01 16:30 UTC == 2026-08-02 00:30 Asia/Manila
        utc_dt = datetime(2026, 8, 1, 16, 30, 0, tzinfo=timezone.utc)
        self.assertEqual(to_manila_date(utc_dt).strftime("%Y%m%d"), "20260802")

        self.assertEqual(parse_ph_tin_and_branch("123-456-789-101"), ("123456789", "00101"))
        self.assertEqual(parse_ph_tin_and_branch("123-456-789"), ("123456789", "00000"))

    # -------------------------------------------------------------------------
    # Section 14 Reference Invoice & Builder Edge Cases
    # -------------------------------------------------------------------------

    def test_reference_invoice_exact_numbers(self):
        builder = EisCasJsonBuilder()
        docs = builder.build(EisInvoiceInput(
            comp_invoice_id="SI-2026-0001",
            issue_dtm="20260801",
            eis_cert_number="20111111",
            doc_type="01",
            corr_yn="N",
            seller=self._base_seller(),
            buyer=self._base_buyer(),
            lines=[
                EisLineInput(
                    nm="Product A", desc="VATable Product A",
                    qty=Decimal("2.00"), unit="Units",
                    unit_cost=Decimal("1500.00"), sales_amt=Decimal("3000.00"),
                    reg_dscnt_amt=Decimal("300.00"), spe_dscnt_amt=Decimal("0.00"),
                    trans_class="01", vat_amt=Decimal("324.00"),
                ),
                EisLineInput(
                    nm="Product B", desc="VAT-Exempt Product B",
                    qty=Decimal("1.00"), unit="Units",
                    unit_cost=Decimal("500.00"), sales_amt=Decimal("500.00"),
                    reg_dscnt_amt=Decimal("0.00"), spe_dscnt_amt=Decimal("0.00"),
                    trans_class="03", vat_amt=Decimal("0.00"),
                ),
            ],
            withhold_income=Decimal("64.00"),
            ptu_num="AC_001_012026_000001",
            expected_total_net_amt_pay=Decimal("3460.00"),
        ))
        self.assertEqual(len(docs), 2)
        d01, d03 = docs[0], docs[1]
        self.assertEqual(d01.trans_class, "01")
        self.assertEqual(d01.tot_net_sales_aft_disct, Decimal("2700.00"))
        self.assertEqual(d01.vat_amt, Decimal("324.00"))
        self.assertEqual(d01.withhold_income, Decimal("54.00"))
        self.assertEqual(d01.net_amt_pay, Decimal("2970.00"))

        self.assertEqual(d03.trans_class, "03")
        self.assertEqual(d03.tot_net_sales_aft_disct, Decimal("500.00"))
        self.assertEqual(d03.vat_amt, Decimal("0.00"))
        self.assertEqual(d03.withhold_income, Decimal("10.00"))
        self.assertEqual(d03.net_amt_pay, Decimal("490.00"))

        # Verify JSON parses cleanly and numbers are JSON numbers (not strings)
        parsed = json.loads(d01.payload_json)
        self.assertIsInstance(parsed["NetAmtPay"], (int, float))
        self.assertEqual(parsed["BuyerInfo"]["BusinessNm"], "Sample Buyer Inc.")
        self.assertNotIn("ForCur", parsed)

    def test_1000_lines_accepted_1001_blocked(self):
        builder = EisCasJsonBuilder()
        line = EisLineInput(
            nm="Item", desc="Item", qty=Decimal("1.00"), unit="EA",
            unit_cost=Decimal("10.00"), sales_amt=Decimal("10.00"),
            reg_dscnt_amt=Decimal("0.00"), spe_dscnt_amt=Decimal("0.00"),
            trans_class="03", vat_amt=Decimal("0.00"),
        )
        docs_1000 = builder.build(EisInvoiceInput(
            comp_invoice_id="SI-1000", issue_dtm="20260801", eis_cert_number="20111111",
            doc_type="01", corr_yn="N", seller=self._base_seller(), buyer=self._base_buyer(),
            lines=[line] * 1000, ptu_num="PTU-1", expected_total_net_amt_pay=Decimal("10000.00"),
        ))
        self.assertEqual(len(docs_1000[0].payload_dict["ItemList"]), 1000)

        with self.assertRaises(EisValidationError):
            builder.build(EisInvoiceInput(
                comp_invoice_id="SI-1001", issue_dtm="20260801", eis_cert_number="20111111",
                doc_type="01", corr_yn="N", seller=self._base_seller(), buyer=self._base_buyer(),
                lines=[line] * 1001, ptu_num="PTU-1", expected_total_net_amt_pay=Decimal("10010.00"),
            ))

    def test_doc_type_02_rbe_and_length_validations(self):
        builder = EisCasJsonBuilder()
        base_line = EisLineInput(
            nm="Peña Goods", desc="Special item", qty=Decimal("0.50"), unit="KG",
            unit_cost=Decimal("100.00"), sales_amt=Decimal("50.00"),
            reg_dscnt_amt=Decimal("0.00"), spe_dscnt_amt=Decimal("0.00"),
            trans_class="02", vat_amt=Decimal("0.00"),
        )
        # DocType 02 must be rejected
        with self.assertRaises(EisValidationError):
            builder.build(EisInvoiceInput(
                comp_invoice_id="DM-1", issue_dtm="20260801", eis_cert_number="20111111",
                doc_type="02", corr_yn="Y", correction_cd="03",
                seller=self._base_seller(), buyer=self._base_buyer(),
                lines=[base_line], ptu_num="PTU-1", expected_total_net_amt_pay=Decimal("50.00"),
            ))

        # Class 04 disallowed for non-RBE seller
        rbe_line = EisLineInput(
            nm="RBE Item", desc="RBE", qty=Decimal("1.00"), unit="EA",
            unit_cost=Decimal("100.00"), sales_amt=Decimal("100.00"),
            reg_dscnt_amt=Decimal("0.00"), spe_dscnt_amt=Decimal("0.00"),
            trans_class="04", vat_amt=Decimal("0.00"),
        )
        with self.assertRaises(EisValidationError):
            builder.build(EisInvoiceInput(
                comp_invoice_id="SI-RBE", issue_dtm="20260801", eis_cert_number="20111111",
                doc_type="01", corr_yn="N", seller=self._base_seller("0"), buyer=self._base_buyer(),
                lines=[rbe_line], ptu_num="PTU-1", expected_total_net_amt_pay=Decimal("100.00"),
            ))

        # Over-length item name rejected (never silently truncated)
        long_line = EisLineInput(
            nm="A" * 101, desc="desc", qty=Decimal("1.00"), unit="EA",
            unit_cost=Decimal("100.00"), sales_amt=Decimal("100.00"),
            reg_dscnt_amt=Decimal("0.00"), spe_dscnt_amt=Decimal("0.00"),
            trans_class="03", vat_amt=Decimal("0.00"),
        )
        with self.assertRaises(EisValidationError):
            builder.build(EisInvoiceInput(
                comp_invoice_id="SI-LONG", issue_dtm="20260801", eis_cert_number="20111111",
                doc_type="01", corr_yn="N", seller=self._base_seller(), buyer=self._base_buyer(),
                lines=[long_line], ptu_num="PTU-1", expected_total_net_amt_pay=Decimal("100.00"),
            ))

        # Fractional qty + UTF-8 'ñ' + ForCur
        docs = builder.build(EisInvoiceInput(
            comp_invoice_id="SI-EXP", issue_dtm="20260801", eis_cert_number="20111111",
            doc_type="01", corr_yn="N", seller=self._base_seller(), buyer=self._base_buyer(),
            lines=[base_line], ptu_num="PTU-1", expected_total_net_amt_pay=Decimal("50.00"),
            for_cur=EisForCurInput(currency="USD", conv_rate=Decimal("50.00"), forex_amt=Decimal("1.00")),
        ))
        self.assertIn("Peña Goods", docs[0].payload_json)
        self.assertEqual(docs[0].payload_dict["ForCur"]["Currency"], "USD")
