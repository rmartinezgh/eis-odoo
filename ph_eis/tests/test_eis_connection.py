# Part of ph_eis. See LICENSE file for full copyright and licensing details.
"""Phase 3 tests: EisClient, MockEisServer, error catalog, batching, retries, and lost-connection recovery."""

from decimal import Decimal
import json
import os
import unittest

from ..tools.crypto import generate_submit_id, sign_jws
from ..tools.eis_client import EisApiError, EisClient, EisNetworkError, SANDBOX_RATE_LIMIT_SECONDS
from ..tools.error_catalog import (
    API_ERROR_CATALOG,
    FAIL_REASON_CATALOG,
    RESULT_STATUS_CATALOG,
    format_bir_error,
    is_retryable_error_code,
)
from ..tools.json_builder import (
    EisCasJsonBuilder,
    EisInvoiceInput,
    EisLineInput,
    EisPartyInput,
)
from .mock_eis_server import MockEisServer, generate_rsa_keypair_pem, make_mock_session


def _build_signed_jws(
    priv_pem: str,
    key_id: str,
    tin: str = "123456789",
    cert_no: str = "20111111",
    comp_inv_id: str = "INV/2026/0001",
    issue_dtm: str = "20260801",
) -> tuple[str, str]:
    builder = EisCasJsonBuilder()
    inv = EisInvoiceInput(
        comp_invoice_id=comp_inv_id,
        issue_dtm=issue_dtm,
        eis_cert_number=cert_no,
        doc_type="01",
        corr_yn="N",
        seller=EisPartyInput(
            tin=tin,
            branch_cd="00000",
            reg_nm="Sample PH Corp",
            business_nm="Sample PH Corp",
            email="billing@sample.ph",
            reg_addr="Makati City, PH",
            seller_type="0",
        ),
        buyer=EisPartyInput(
            tin="987654321",
            branch_cd="00000",
            reg_nm="Buyer Corp",
            business_nm="Buyer Corp",
            email="ap@buyer.ph",
            reg_addr="Taguig City, PH",
        ),
        lines=[
            EisLineInput(
                nm="Consulting",
                desc="Consulting Service",
                qty=Decimal("1"),
                unit="Units",
                unit_cost=Decimal("1000.00"),
                sales_amt=Decimal("1000.00"),
                reg_dscnt_amt=Decimal("0.00"),
                spe_dscnt_amt=Decimal("0.00"),
                trans_class="01",
                vat_amt=Decimal("120.00"),
            )
        ],
        ptu_num="ACCN-001",
        expected_total_net_amt_pay=Decimal("1120.00"),
        vat_by_class={"01": Decimal("120.00")},
    )
    doc = builder.build(inv)[0]
    jws = sign_jws(doc.payload_json.encode("utf-8"), priv_pem, key_id)
    return doc.eis_unique_id, jws


class TestEisClientAndMockServer(unittest.TestCase):
    """Pure-Python tests exercising EisClient end-to-end against MockEisServer."""

    def setUp(self):
        self.priv_pem, self.pub_pem = generate_rsa_keypair_pem()
        self.server = MockEisServer(
            accreditation_id="20111111",
            application_id="APP00001",
            app_secret="X8TD8UUEDTK7",
            user_id="BIRuser",
            password="TestPassword!123",
            registered_tin="123456789",
            taxpayer_public_key_pem=self.pub_pem,
            taxpayer_key_id="kid001",
        )
        self.sleep_calls: list[float] = []
        self._mono = 100.0

        def fake_mono():
            return self._mono

        def fake_sleep(sec):
            self.sleep_calls.append(sec)
            self._mono += sec

        self.client = EisClient(
            base_url="https://eis-cert.bir.gov.ph",
            accreditation_id="20111111",
            application_id="APP00001",
            bir_public_key=self.server.bir_public_key_pem,
            timeout_seconds=30,
            is_sandbox=True,
            session=make_mock_session(self.server),
            monotonic_fn=fake_mono,
            sleep_fn=fake_sleep,
        )

    def test_01_auth_send_poll_happy_path(self):
        auth = self.client.authenticate("BIRuser", "TestPassword!123", "X8TD8UUEDTK7", force_refresh=False)
        self.assertEqual(len(auth.session_key), 32)
        self.assertTrue(auth.auth_token)

        uid, jws = _build_signed_jws(self.priv_pem, "kid001")
        submit_id = generate_submit_id("20111111", "20260801")

        send_res = self.client.send_invoices(submit_id, [jws], auth.auth_token, auth.session_key)
        self.assertEqual(send_res.ref_submit_id, submit_id)
        self.assertTrue(send_res.ack_id.startswith("BIR-"))

        inq = self.client.get_invoice_result(submit_id, auth.auth_token, auth.session_key)
        self.assertEqual(inq.process_status_code, "01")
        self.assertEqual(inq.total_count, 1)
        self.assertEqual(inq.success_count, 1)
        self.assertEqual(inq.fail_count, 0)
        self.assertEqual(inq.processed_documents[0].invoice_uid, uid)
        self.assertEqual(inq.processed_documents[0].result_status_code, "SUC001")

    def test_02_sandbox_10_second_rate_limit(self):
        # 3 consecutive calls with frozen monotonic clock -> 2 sleeps of 10.0s each
        auth = self.client.authenticate("BIRuser", "TestPassword!123", "X8TD8UUEDTK7")
        _uid, jws = _build_signed_jws(self.priv_pem, "kid001")
        submit_id = generate_submit_id("20111111", "20260801")
        self.client.send_invoices(submit_id, [jws], auth.auth_token, auth.session_key)
        self.client.get_invoice_result(submit_id, auth.auth_token, auth.session_key)

        self.assertEqual(len(self.sleep_calls), 2)
        for sec in self.sleep_calls:
            self.assertAlmostEqual(sec, SANDBOX_RATE_LIMIT_SECONDS, places=3)

        # Production mode does NOT sleep between calls
        prod_sleeps: list[float] = []
        prod_client = EisClient(
            base_url="https://eis.bir.gov.ph",
            accreditation_id="20111111",
            application_id="APP00001",
            bir_public_key=self.server.bir_public_key_pem,
            is_sandbox=False,
            session=make_mock_session(self.server),
            monotonic_fn=lambda: 100.0,
            sleep_fn=prod_sleeps.append,
        )
        prod_client.authenticate("BIRuser", "TestPassword!123", "X8TD8UUEDTK7")
        prod_client.authenticate("BIRuser", "TestPassword!123", "X8TD8UUEDTK7")
        self.assertEqual(prod_sleeps, [])

    def test_03_partial_batch_acceptance_and_misspelled_key(self):
        self.server.use_misspelled_docs_key = True  # emit 'proccessdDocuments'
        auth = self.client.authenticate("BIRuser", "TestPassword!123", "X8TD8UUEDTK7")

        uid_ok, jws_ok = _build_signed_jws(self.priv_pem, "kid001", tin="123456789", comp_inv_id="INV/1")
        uid_bad_tin, jws_bad_tin = _build_signed_jws(self.priv_pem, "kid001", tin="999999999", comp_inv_id="INV/2")
        _uid_bad_sig, jws_bad_sig = _build_signed_jws(self.priv_pem, "kid001", comp_inv_id="INV/3")
        # Tamper JWS signature
        jws_tampered = jws_bad_sig[:-4] + ("AAAA" if not jws_bad_sig.endswith("AAAA") else "BBBB")

        submit_id = generate_submit_id("20111111", "20260801")
        self.client.send_invoices(submit_id, [jws_ok, jws_bad_tin, jws_tampered], auth.auth_token, auth.session_key)
        inq = self.client.get_invoice_result(submit_id, auth.auth_token, auth.session_key)

        self.assertEqual(inq.process_status_code, "01")
        self.assertEqual(inq.total_count, 3)
        self.assertEqual(inq.success_count, 1)
        self.assertEqual(inq.fail_count, 2)
        codes = {d.invoice_uid: d.result_status_code for d in inq.processed_documents}
        self.assertEqual(codes[uid_ok], "SUC001")
        self.assertEqual(codes[uid_bad_tin], "ERR001")
        self.assertEqual(codes["UNKNOWN"], "SYN002")

    def test_04_slow_processing_polls(self):
        auth = self.client.authenticate("BIRuser", "TestPassword!123", "X8TD8UUEDTK7")
        _uid, jws = _build_signed_jws(self.priv_pem, "kid001")
        submit_id = generate_submit_id("20111111", "20260801")
        self.server.slow_polls_remaining[submit_id] = 2

        self.client.send_invoices(submit_id, [jws], auth.auth_token, auth.session_key)
        self.assertEqual(self.client.get_invoice_result(submit_id, auth.auth_token, auth.session_key).process_status_code, "02")
        self.assertEqual(self.client.get_invoice_result(submit_id, auth.auth_token, auth.session_key).process_status_code, "02")
        self.assertEqual(self.client.get_invoice_result(submit_id, auth.auth_token, auth.session_key).process_status_code, "01")

    def test_05_faults_e03_e14_e99_and_lost_connection(self):
        auth = self.client.authenticate("BIRuser", "TestPassword!123", "X8TD8UUEDTK7")
        uid, jws = _build_signed_jws(self.priv_pem, "kid001")
        submit_id = generate_submit_id("20111111", "20260801")

        # E03 invalid/expired token
        self.server.queue_fault(code="E03", status=401, message="Token expired")
        with self.assertRaises(EisApiError) as ctx:
            self.client.send_invoices(submit_id, [jws], auth.auth_token, auth.session_key)
        self.assertEqual(ctx.exception.error_code, "E03")
        self.assertFalse(ctx.exception.retryable)

        # E99 server error -> retryable
        self.server.queue_fault(code="E99", status=500, message="Server error")
        with self.assertRaises(EisApiError) as ctx:
            self.client.send_invoices(submit_id, [jws], auth.auth_token, auth.session_key)
        self.assertEqual(ctx.exception.error_code, "E99")
        self.assertTrue(ctx.exception.retryable)

        # Lost connection AFTER BIR received the batch -> raises EisNetworkError, then inquiry succeeds!
        self.server.force_timeout_after_accepting_submit = True
        with self.assertRaises(EisNetworkError):
            self.client.send_invoices(submit_id, [jws], auth.auth_token, auth.session_key)

        # Querying with the same submit_id confirms BIR already processed it
        inq = self.client.get_invoice_result(submit_id, auth.auth_token, auth.session_key)
        self.assertEqual(inq.process_status_code, "01")
        self.assertEqual(inq.processed_documents[0].invoice_uid, uid)
        self.assertEqual(inq.processed_documents[0].result_status_code, "SUC001")

        # Sending the same submit_id again produces E14 (duplicate submitId)
        with self.assertRaises(EisApiError) as ctx:
            self.client.send_invoices(submit_id, [jws], auth.auth_token, auth.session_key)
        self.assertEqual(ctx.exception.error_code, "E14")

    def test_06_batch_size_over_100_rejected_and_error_catalog(self):
        with self.assertRaises(ValueError):
            self.client.send_invoices("20111111-20260801-000000000001", ["tok"] * 101, "tok", "A" * 32)

        for code in list(API_ERROR_CATALOG) + list(RESULT_STATUS_CATALOG) + list(FAIL_REASON_CATALOG):
            msg = format_bir_error(code)
            self.assertIn(code, msg)
            self.assertGreater(len(msg), len(code) + 10)
        self.assertTrue(is_retryable_error_code("E99"))
        self.assertTrue(is_retryable_error_code("E19"))
        self.assertFalse(is_retryable_error_code("E01"))
        self.assertFalse(is_retryable_error_code("ERR001"))


# -----------------------------------------------------------------------------
# Odoo ORM Integration Tests (run inside Odoo test runner with PG 16+)
# -----------------------------------------------------------------------------

try:
    from odoo.tests.common import TransactionCase, tagged
except ImportError:  # pragma: no cover - standalone pure-Python test run
    TransactionCase = None


if TransactionCase is not None:

    @tagged("post_install", "-at_install", "ph_eis")
    class TestPhEisSubmissionFlow(TransactionCase):
        """Odoo ORM tests for queueing, batch splitting (100 vs 101), E03/E14/lost-connection recovery, and log safety."""

        @classmethod
        def setUpClass(cls):
            super().setUpClass()
            cls.priv_pem, cls.pub_pem = generate_rsa_keypair_pem()
            cls.server = MockEisServer(
                accreditation_id="20111111",
                application_id="APP00001",
                app_secret="X8TD8UUEDTK7",
                user_id="BIRuser",
                password="TestPassword!123",
                registered_tin="123456789",
                taxpayer_public_key_pem=cls.pub_pem,
                taxpayer_key_id="kid001",
            )
            cls.company = cls.env.company
            cls.company.write({
                "vat": "123-456-789-00000",
                "eis_mode": "sandbox",
                "eis_seller_type": "0",
                "eis_sandbox_cert_number": "20111111",
                "eis_sandbox_app_id": "APP00001",
                "eis_sandbox_user_id": "BIRuser",
                "eis_sandbox_key_id": "kid001",
                "eis_sandbox_host": "https://eis-cert.bir.gov.ph",
                "eis_bir_public_key": cls.server.bir_public_key_pem,
                "eis_secret_backend": "env",
                "eis_batch_size": 100,
            })

        def setUp(self):
            super().setUp()
            os.environ["PH_EIS_SANDBOX_PASSWORD"] = "TestPassword!123"
            os.environ["PH_EIS_SANDBOX_APP_SECRET"] = "X8TD8UUEDTK7"
            os.environ["PH_EIS_SANDBOX_PRIVATE_KEY"] = self.priv_pem
            self.client = EisClient(
                base_url="https://eis-cert.bir.gov.ph",
                accreditation_id="20111111",
                application_id="APP00001",
                bir_public_key=self.server.bir_public_key_pem,
                is_sandbox=True,
                session=make_mock_session(self.server),
                monotonic_fn=lambda: 100.0,
                sleep_fn=lambda _s: None,
            )

        def tearDown(self):
            for k in ("PH_EIS_SANDBOX_PASSWORD", "PH_EIS_SANDBOX_APP_SECRET", "PH_EIS_SANDBOX_PRIVATE_KEY"):
                os.environ.pop(k, None)
            super().tearDown()

        def _make_signed_doc(self, idx: int):
            uid, jws = _build_signed_jws(self.priv_pem, "kid001", comp_inv_id=f"INV/2026/{idx:04d}")
            move = self.env["account.move"].search([("company_id", "=", self.company.id)], limit=1)
            if not move:
                partner = self.env["res.partner"].create({"name": "Test Buyer", "vat": "987-654-321-00000"})
                move = self.env["account.move"].create({"move_type": "out_invoice", "partner_id": partner.id})
            return self.env["ph.eis.document"].create({
                "company_id": self.company.id,
                "move_id": move.id,
                "eis_unique_id": uid,
                "company_invoice_no": f"INV/2026/{idx:04d}",
                "doc_type": "01",
                "trans_class": "01",
                "issue_date": "2026-08-01",
                "environment": "sandbox",
                "payload_json": "{}",
                "payload_sha256": "0" * 64,
                "jws_token": jws,
                "state": "signed",
            })

        def test_batch_100_and_101(self):
            Sub = self.env["ph.eis.submission"]
            docs_100 = self.env["ph.eis.document"].concat(*[self._make_signed_doc(i) for i in range(100)])
            subs_100 = Sub.create_batch_submissions(self.company, docs_100)
            self.assertEqual(len(subs_100), 1)
            self.assertEqual(subs_100.total_count, 100)

            docs_101 = self.env["ph.eis.document"].concat(*[self._make_signed_doc(200 + i) for i in range(101)])
            subs_101 = Sub.create_batch_submissions(self.company, docs_101)
            self.assertEqual(len(subs_101), 2)
            self.assertEqual(sorted(subs_101.mapped("total_count")), [1, 100])

        def test_lost_connection_recovery_and_no_secrets_in_logs(self):
            Sub = self.env["ph.eis.submission"]
            doc = self._make_signed_doc(901)
            sub = Sub.create_batch_submissions(self.company, doc)

            # Simulate lost connection AFTER BIR accepted the batch
            self.server.force_timeout_after_accepting_submit = True
            sub.action_send(client=self.client)
            self.assertEqual(sub.state, "error")
            self.assertTrue(sub.needs_inquiry_before_retry)

            # Next action_send MUST inquire first and mark accepted without creating a duplicate submission
            sub.action_send(client=self.client)
            self.assertEqual(sub.state, "done")
            self.assertEqual(doc.state, "accepted")
            self.assertEqual(doc.bir_result_code, "SUC001")

            # Verify no secrets leaked into ph.eis.log
            logs = self.env["ph.eis.log"].search([("company_id", "=", self.company.id)])
            combined = "\n".join(logs.mapped("message"))
            for secret in (
                "TestPassword!123",
                "X8TD8UUEDTK7",
                self.server.active_session_key or "",
                self.server.active_auth_token or "",
                "BEGIN PRIVATE KEY",
            ):
                if secret:
                    self.assertNotIn(secret, combined)
