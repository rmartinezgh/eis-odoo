# Part of ph_eis. See LICENSE file for full copyright and licensing details.
"""Stateful in-process Mock BIR EIS Server for automated testing (never contacts real BIR).

Verifies HMAC-SHA256, RSA PKCS#1 v1.5 auth decryption, AES-256-CBC payload encryption/decryption,
RS256 JWS signatures, and BIR validation rules (Guide v2.3 § 7.3.3.7). Supports fault injection
for timeouts, E03, E14, E19, E99, HTTP 500, partial success, slow processing, and response typos.
"""

from __future__ import annotations

import base64
import json
import secrets
import string
from datetime import datetime, timedelta
from urllib.parse import urlparse

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding, rsa

from ..tools.compat import get_manila_now
from ..tools.crypto import (
    EisCryptoError,
    aes_decrypt,
    aes_encrypt,
    hmac_signature,
    verify_jws,
)


def generate_rsa_keypair_pem() -> tuple[str, str]:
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


class MockEisServer:
    """In-process BIR EIS server simulator with full crypto & schema verification."""

    def __init__(
        self,
        accreditation_id: str = "20111111",
        application_id: str = "APP00001",
        app_secret: str = "X8TD8UUEDTK7",
        user_id: str = "BIRuser",
        password: str = "TestPassword!123",
        registered_tin: str = "123456789",
        is_rbe: bool = False,
        taxpayer_public_key_pem: str = "",
        taxpayer_key_id: str = "testkid01",
    ):
        self.accreditation_id = accreditation_id
        self.application_id = application_id
        self.app_secret = app_secret
        self.user_id = user_id
        self.password = password
        self.registered_tin = registered_tin
        self.is_rbe = is_rbe
        self.taxpayer_public_key_pem = taxpayer_public_key_pem
        self.taxpayer_key_id = taxpayer_key_id

        # Server's own RSA-2048 keypair (simulates BIR EIS public/private key)
        self._server_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.bir_public_key_pem = self._server_priv.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("ascii")

        # Active session state
        self.active_auth_token: str | None = None
        self.active_session_key: str | None = None
        self.token_expiry: datetime | None = None

        # Stored submissions & accepted invoice UIDs
        self.submissions: dict[str, dict] = {}
        self.accepted_uids: set[str] = set()
        self.call_history: list[dict] = []

        # Fault injection knobs
        self.next_error_queue: list[dict] = []  # e.g. [{"type": "timeout"}, {"code": "E03", "status": 401}]
        self.slow_polls_remaining: dict[str, int] = {}  # submitId -> number of '02' responses before '01'
        self.use_misspelled_docs_key: bool = False  # emit 'proccessdDocuments' instead of 'processedDocuments'
        self.force_timeout_after_accepting_submit: bool = False  # simulates lost connection AFTER server saved batch

    def queue_fault(self, **fault):
        """Queue a one-shot fault for the next API request (e.g. type='timeout' or code='E03', status=401)."""
        self.next_error_queue.append(fault)

    def _error_resp(self, status_code: int, code: str, message: str) -> tuple[int, dict]:
        return status_code, {
            "status": "0",
            "errorDetails": {
                "errorCode": code,
                "errorMessage": message,
            },
        }

    def _check_headers(self, method: str, path: str, headers: dict, require_auth: bool) -> tuple[int, dict] | None:
        acc_id = headers.get("accreditationId")
        app_id = headers.get("applicationId")
        dt_str = headers.get("datetime")
        authz = headers.get("authorization")

        if acc_id != self.accreditation_id:
            return self._error_resp(404, "E01", "Invalid accreditationId")
        if app_id != self.application_id:
            return self._error_resp(404, "E02", "Invalid applicationId")
        if not dt_str or len(dt_str) != 14 or not dt_str.isdigit():
            return self._error_resp(400, "E05", "Invalid Datetime")

        if require_auth:
            if not self.active_auth_token or headers.get("authToken") != self.active_auth_token:
                return self._error_resp(401, "E03", "Invalid authToken")
            secret = self.active_session_key
        else:
            secret = self.app_secret

        expected_hmac = hmac_signature(secret, dt_str, method, path)
        if authz != expected_hmac:
            return self._error_resp(401, "E04", "Invalid HMAC Signature")
        return None

    def handle_request(self, method: str, url: str, headers: dict, body_bytes: bytes | None) -> tuple[int, dict]:
        parsed = urlparse(url)
        path = parsed.path
        self.call_history.append({"method": method, "path": path, "headers": dict(headers)})

        # Check queued fault injection first
        if self.next_error_queue:
            fault = self.next_error_queue.pop(0)
            if fault.get("type") == "timeout":
                raise requests.Timeout("Simulated network timeout")
            if fault.get("type") == "connection_error":
                raise requests.ConnectionError("Simulated connection reset")
            if fault.get("code"):
                return self._error_resp(
                    int(fault.get("status", 500)),
                    fault["code"],
                    fault.get("message", "Injected fault"),
                )

        if method == "POST" and path.endswith("/authentication"):
            return self._handle_auth(method, path, headers, body_bytes)
        if method == "POST" and path.endswith("/invoices"):
            return self._handle_send_invoices(method, path, headers, body_bytes)
        if method == "GET" and "/invoice_result/" in path:
            submit_id = path.rsplit("/invoice_result/", 1)[-1]
            return self._handle_inquiry(method, path, headers, submit_id)

        return self._error_resp(404, "E11", f"Unknown endpoint {method} {path}")

    def _handle_auth(self, method: str, path: str, headers: dict, body_bytes: bytes | None) -> tuple[int, dict]:
        err = self._check_headers(method, path, headers, require_auth=False)
        if err:
            return err
        try:
            body = json.loads((body_bytes or b"").decode("utf-8"))
        except ValueError:
            return self._error_resp(400, "E11", "Invalid Request Body JSON")

        if "forceRefreshToken" in body and not isinstance(body["forceRefreshToken"], bool):
            return self._error_resp(400, "E11", "forceRefreshToken must be a boolean")

        enc_data = body.get("data")
        if not isinstance(enc_data, str):
            return self._error_resp(400, "E21", "Missing data")

        try:
            plain_bytes = self._server_priv.decrypt(
                base64.b64decode(enc_data),
                asym_padding.PKCS1v15(),
            )
            creds = json.loads(plain_bytes.decode("utf-8"))
        except Exception:
            return self._error_resp(400, "E21", 'It could not decrypt the "data" field')

        if creds.get("userId") != self.user_id or creds.get("password") != self.password:
            return self._error_resp(401, "E23", "Invalid User ID or Password")
        auth_key = creds.get("authKey") or ""
        if len(auth_key.encode("utf-8")) != 32:
            return self._error_resp(400, "E24", "Invalid authKey")

        # Issue new 6-hour token + 32-char session key
        self.active_auth_token = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(32))
        self.active_session_key = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(32))
        self.token_expiry = get_manila_now() + timedelta(hours=6)

        resp_payload = {
            "accreditationId": self.accreditation_id,
            "userId": self.user_id,
            "authToken": self.active_auth_token,
            "sessionKey": self.active_session_key,
            "tokenExpiry": self.token_expiry.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        return 200, {
            "status": "1",
            "data": aes_encrypt(json.dumps(resp_payload), auth_key),
        }

    def _validate_invoice_jws(self, jws_token: str) -> dict:
        """Verify JWS signature & apply BIR Guide § 7.3.3.7 rules."""
        try:
            header, payload_bytes = verify_jws(jws_token, self.taxpayer_public_key_pem)
        except EisCryptoError:
            return {"invoiceUid": "UNKNOWN", "resultStatusCode": "SYN002", "description": "Invalid signature"}

        if self.taxpayer_key_id and header.get("kid") != self.taxpayer_key_id:
            return {"invoiceUid": "UNKNOWN", "resultStatusCode": "SYN002", "description": "Key ID mismatch"}

        try:
            inv = json.loads(payload_bytes.decode("utf-8"))
        except ValueError:
            return {"invoiceUid": "UNKNOWN", "resultStatusCode": "SYN004", "description": "Invalid JSON"}

        uid = str(inv.get("EisUniqueId") or "")
        if len(uid) != 24:
            return {"invoiceUid": uid, "resultStatusCode": "SYN004", "description": "EisUniqueId must be 24 chars"}
        if uid in self.accepted_uids:
            return {"invoiceUid": uid, "resultStatusCode": "SYN003", "description": "Duplicated EisUniqueId"}
        if uid[8:16] != self.accreditation_id:
            return {"invoiceUid": uid, "resultStatusCode": "ERR006", "description": "EIS Cert Number mismatch"}
        if str(inv.get("IssueDtm") or "") != uid[:8]:
            return {"invoiceUid": uid, "resultStatusCode": "ERR002", "description": "IssueDtm != EisUniqueId date"}

        doc_type = inv.get("DocType")
        if doc_type not in ("01", "03"):
            return {"invoiceUid": uid, "resultStatusCode": "ERR011", "description": "Document Type is invalid"}

        seller = inv.get("SellerInfo") or {}
        if seller.get("Tin") != self.registered_tin:
            return {"invoiceUid": uid, "resultStatusCode": "ERR001", "description": "Seller TIN not registered"}
        seller_type = seller.get("Type")
        if seller_type not in ("0", "1", "2"):
            return {"invoiceUid": uid, "resultStatusCode": "ERR012", "description": "Seller Type is invalid"}
        if seller_type == "2" and not self.is_rbe:
            return {"invoiceUid": uid, "resultStatusCode": "ERR015", "description": "This TIN and Branch Code is not an RBE"}

        tc = inv.get("TransClass")
        if tc not in ("01", "02", "03", "04"):
            return {"invoiceUid": uid, "resultStatusCode": "ERR014", "description": "Transaction Classification is invalid"}
        if tc == "04" and seller_type != "2":
            return {"invoiceUid": uid, "resultStatusCode": "ERR013", "description": "Local Sales of RBEs not permitted"}

        tot_net = float(inv.get("TotNetSalesAftDisct", 0))
        vat_amt = float(inv.get("VATAmt", 0))
        if (tot_net > 0 and vat_amt < 0) or (tot_net < 0 and vat_amt > 0):
            return {"invoiceUid": uid, "resultStatusCode": "ERR004", "description": "Sign mismatch between sales and VAT"}
        if tc in ("02", "03") and vat_amt != 0:
            return {"invoiceUid": uid, "resultStatusCode": "ERR004", "description": "VAT must be 0 for Exempt/Zero-Rated"}

        if inv.get("CorrYN") == "N" and inv.get("PrevUniqueId"):
            return {"invoiceUid": uid, "resultStatusCode": "ERR007", "description": "PrevUniqueId set on general invoice"}

        self.accepted_uids.add(uid)
        return {"invoiceUid": uid, "resultStatusCode": "SUC001"}

    def _handle_send_invoices(self, method: str, path: str, headers: dict, body_bytes: bytes | None) -> tuple[int, dict]:
        err = self._check_headers(method, path, headers, require_auth=True)
        if err:
            return err
        try:
            body = json.loads((body_bytes or b"").decode("utf-8"))
        except ValueError:
            return self._error_resp(400, "E11", "Invalid Request Body JSON")

        submit_id = str(body.get("submitId") or "")
        enc_data = str(body.get("data") or "")
        if not submit_id or not enc_data:
            return self._error_resp(400, "E11", "Missing submitId or data")
        if submit_id in self.submissions:
            return self._error_resp(400, "E14", "Duplicated submitId")

        try:
            plain_jws_csv = aes_decrypt(enc_data, self.active_session_key)
        except EisCryptoError:
            return self._error_resp(400, "E21", 'It could not decrypt the "data" field')

        jws_list = [tok for tok in plain_jws_csv.split(",") if tok]
        if not (1 <= len(jws_list) <= 100):
            return self._error_resp(400, "E22", "Batch must contain 1 to 100 JWS tokens")

        results = [self._validate_invoice_jws(tok) for tok in jws_list]
        success_cnt = sum(1 for r in results if r["resultStatusCode"] == "SUC001")
        fail_cnt = len(results) - success_cnt
        now = get_manila_now()
        ack_id = f"BIR-{now.strftime('%Y%m%d%H%M%S')}-{''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(5))}"

        self.submissions[submit_id] = {
            "accreditationId": self.accreditation_id,
            "userId": self.user_id,
            "refSubmitId": submit_id,
            "ackId": ack_id,
            "responseDtm": now.strftime("%Y-%m-%dT%H:%M:%S"),
            "totalCountQuantity": len(results),
            "successCountQuantity": success_cnt,
            "failCountQuantity": fail_cnt,
            "results": results,
        }

        if self.force_timeout_after_accepting_submit:
            self.force_timeout_after_accepting_submit = False
            raise requests.ReadTimeout("Simulated lost connection AFTER server received batch")

        resp_payload = {
            "accreditationId": self.accreditation_id,
            "userId": self.user_id,
            "refSubmitId": submit_id,
            "ackId": ack_id,
            "responseDtm": now.strftime("%Y-%m-%dT%H:%M:%S"),
            "description": "Transmission has been successfully processed.",
        }
        return 200, {
            "status": "1",
            "data": aes_encrypt(json.dumps(resp_payload), self.active_session_key),
        }

    def _handle_inquiry(self, method: str, path: str, headers: dict, submit_id: str) -> tuple[int, dict]:
        err = self._check_headers(method, path, headers, require_auth=True)
        if err:
            return err

        sub = self.submissions.get(submit_id)
        if not sub:
            return 200, {
                "status": "1",
                "data": {
                    "accreditationId": self.accreditation_id,
                    "userId": self.user_id,
                    "refSubmitId": submit_id,
                    "ackId": "",
                    "responseDtm": get_manila_now().strftime("%Y-%m-%dT%H:%M:%S"),
                    "processStatusCode": "03",
                    "failReasonStatusCode": "FRS001",
                },
            }

        slow_left = self.slow_polls_remaining.get(submit_id, 0)
        if slow_left > 0:
            self.slow_polls_remaining[submit_id] = slow_left - 1
            return 200, {
                "status": "1",
                "data": {
                    "accreditationId": sub["accreditationId"],
                    "userId": sub["userId"],
                    "refSubmitId": sub["refSubmitId"],
                    "ackId": sub["ackId"],
                    "responseDtm": get_manila_now().strftime("%Y-%m-%dT%H:%M:%S"),
                    "processStatusCode": "02",
                },
            }

        docs_key = "proccessdDocuments" if self.use_misspelled_docs_key else "processedDocuments"
        return 200, {
            "status": "1",
            "data": {
                "accreditationId": sub["accreditationId"],
                "userId": sub["userId"],
                "refSubmitId": sub["refSubmitId"],
                "ackId": sub["ackId"],
                "responseDtm": get_manila_now().strftime("%Y-%m-%dT%H:%M:%S"),
                "processStatusCode": "01",
                "totalCountQuantity": sub["totalCountQuantity"],
                "successCountQuantity": sub["successCountQuantity"],
                "failCountQuantity": sub["failCountQuantity"],
                docs_key: sub["results"],
            },
        }


class MockEisHttpAdapter(requests.adapters.BaseAdapter):
    """Requests adapter routing all HTTPS calls directly into MockEisServer (no real network)."""

    def __init__(self, server: MockEisServer):
        super().__init__()
        self.server = server

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        assert verify is True or (isinstance(verify, str) and bool(verify)), (
            "EisClient MUST always verify TLS certificates!"
        )
        assert timeout is not None and timeout > 0, "EisClient MUST always set an explicit timeout!"

        body_bytes = request.body
        if isinstance(body_bytes, str):
            body_bytes = body_bytes.encode("utf-8")

        status_code, resp_json = self.server.handle_request(
            request.method, request.url, request.headers, body_bytes
        )
        resp = requests.Response()
        resp.status_code = status_code
        resp._content = json.dumps(resp_json).encode("utf-8")
        resp.headers["Content-Type"] = "application/json; charset=utf-8"
        resp.url = request.url
        resp.request = request
        return resp

    def close(self):
        pass


def make_mock_session(server: MockEisServer) -> requests.Session:
    session = requests.Session()
    adapter = MockEisHttpAdapter(server)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session
