# Part of ph_eis. See LICENSE file for full copyright and licensing details.
"""Phase 5 tests: Callback HMAC/timestamp verification, 5-step & 7-step Sandbox Certification Runner, and Evidence ZIP."""

from datetime import datetime, timedelta
import io
import json
import unittest
import zipfile

from ..tools.callback_verifier import (
    EisCallbackError,
    parse_callback_body,
    verify_callback_headers,
)
from ..tools.certification_runner import build_certification_evidence_zip, run_sandbox_certification
from ..tools.compat import MANILA_TZ
from ..tools.crypto import hmac_signature
from ..tools.eis_client import EisClient
from .mock_eis_server import MockEisServer, generate_rsa_keypair_pem, make_mock_session


class TestPhase5CertificationAndCallback(unittest.TestCase):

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

    def test_01_callback_hmac_and_10_minute_window(self):
        fixed_now = datetime(2026, 8, 1, 9, 30, 15, tzinfo=MANILA_TZ)
        path = "/ph_eis/callback/result"
        dt_ok = fixed_now.strftime("%Y%m%d%H%M%S")

        # Valid PUT callback
        headers = {
            "accreditationId": "20111111",
            "applicationId": "APP00001",
            "datetime": dt_ok,
            "authorization": hmac_signature("X8TD8UUEDTK7", dt_ok, "PUT", path),
        }
        parsed_dt = verify_callback_headers(
            headers, path, "20111111", "APP00001", "X8TD8UUEDTK7", "PUT", now_fn=lambda: fixed_now
        )
        self.assertEqual(parsed_dt, fixed_now)

        # Invalid HMAC -> E04
        bad_hmac = dict(headers, authorization="Bearer invalid")
        with self.assertRaises(EisCallbackError) as ctx:
            verify_callback_headers(
                bad_hmac, path, "20111111", "APP00001", "X8TD8UUEDTK7", "PUT", now_fn=lambda: fixed_now
            )
        self.assertEqual(ctx.exception.error_code, "E04")

        # >10 minutes old (601 seconds) -> E05
        old_dt = (fixed_now - timedelta(seconds=601)).strftime("%Y%m%d%H%M%S")
        old_headers = {
            "accreditationId": "20111111",
            "applicationId": "APP00001",
            "datetime": old_dt,
            "authorization": hmac_signature("X8TD8UUEDTK7", old_dt, "PUT", path),
        }
        with self.assertRaises(EisCallbackError) as ctx:
            verify_callback_headers(
                old_headers, path, "20111111", "APP00001", "X8TD8UUEDTK7", "PUT", now_fn=lambda: fixed_now
            )
        self.assertEqual(ctx.exception.error_code, "E05")

        # Misspelled proccessdDocuments parsed cleanly
        cb = parse_callback_body({
            "data": {
                "accreditationId": "20111111",
                "refSubmitId": "20111111-20260801-abcdef012345",
                "processStatusCode": "01",
                "proccessdDocuments": [
                    {"invoiceUid": "2026080120111111ABCDEF01", "resultStatusCode": "SUC001"}
                ],
            }
        })
        self.assertEqual(len(cb.processed_documents), 1)
        self.assertEqual(cb.processed_documents[0].result_status_code, "SUC001")

    def test_02_sandbox_5_step_certification_runner(self):
        run = run_sandbox_certification(
            self.client,
            seller_tin="123456789",
            seller_branch="00000",
            seller_name="Sample PH Corp",
            seller_email="billing@sample.ph",
            seller_address="Makati City, PH",
            seller_type="0",
            cert_number="20111111",
            ptu_num="ACCN-001",
            user_id="BIRuser",
            password="TestPassword!123",
            app_secret="X8TD8UUEDTK7",
            private_key_pem=self.priv_pem,
            key_id="kid001",
            include_callback=False,
        )
        self.assertTrue(run.overall_passed)
        self.assertEqual(len(run.steps), 5)
        self.assertTrue(all(s.status == "passed" for s in run.steps))
        self.assertEqual(len(run.payloads), 2)

        # Verify Step 4 Credit Memo references Step 2 Invoice's EisUniqueId
        inv_uid = run.steps[1].eis_unique_id
        cn_uid = run.steps[3].eis_unique_id
        cn_payload = json.loads(run.payloads[cn_uid])
        self.assertEqual(cn_payload["DocType"], "03")
        self.assertEqual(cn_payload["CorrYN"], "Y")
        self.assertEqual(cn_payload["PrevUniqueId"], inv_uid)

    def test_03_sandbox_7_step_certification_and_evidence_zip_no_secrets(self):
        run = run_sandbox_certification(
            self.client,
            seller_tin="123456789",
            seller_branch="00000",
            seller_name="Sample PH Corp",
            seller_email="billing@sample.ph",
            seller_address="Makati City, PH",
            seller_type="0",
            cert_number="20111111",
            ptu_num="ACCN-001",
            user_id="BIRuser",
            password="TestPassword!123",
            app_secret="X8TD8UUEDTK7",
            private_key_pem=self.priv_pem,
            key_id="kid001",
            include_callback=True,
        )
        self.assertTrue(run.overall_passed)
        self.assertEqual(len(run.steps), 7)
        self.assertTrue(all(s.status == "passed" for s in run.steps))

        zip_bytes = build_certification_evidence_zip(run)
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            names = set(zf.namelist())
            self.assertIn("00_summary_report.txt", names)
            self.assertIn("01_step_results.csv", names)
            for uid in run.payloads:
                self.assertIn(f"payloads/{uid}.json", names)
                self.assertIn(f"jws/{uid}.jws", names)

            # Verify zero secrets leaked into any file in the evidence ZIP
            all_text = "\n".join(zf.read(n).decode("utf-8", errors="ignore") for n in names)
            for secret in (
                "TestPassword!123",
                "X8TD8UUEDTK7",
                "BEGIN PRIVATE KEY",
                self.server.active_session_key or "",
                self.server.active_auth_token or "",
            ):
                if secret:
                    self.assertNotIn(secret, all_text)

    def test_04_production_client_blocked_from_sandbox_runner(self):
        prod_client = EisClient(
            base_url="https://eis.bir.gov.ph",
            accreditation_id="20111111",
            application_id="APP00001",
            bir_public_key=self.server.bir_public_key_pem,
            is_sandbox=False,
            session=make_mock_session(self.server),
        )
        with self.assertRaises(ValueError):
            run_sandbox_certification(
                prod_client,
                seller_tin="123456789",
                seller_branch="00000",
                seller_name="Sample PH Corp",
                seller_email="billing@sample.ph",
                seller_address="Makati City, PH",
                seller_type="0",
                cert_number="20111111",
                ptu_num="ACCN-001",
                user_id="BIRuser",
                password="TestPassword!123",
                app_secret="X8TD8UUEDTK7",
                private_key_pem=self.priv_pem,
                key_id="kid001",
            )
