# Part of ph_eis. See LICENSE file for full copyright and licensing details.
"""Pure-Python BIR EIS REST API client (zero Odoo ORM dependency)."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

import requests

from .compat import get_manila_now
from .crypto import (
    EisCryptoError,
    aes_decrypt,
    aes_encrypt,
    generate_auth_key,
    hmac_signature,
    rsa_encrypt,
)
from .error_catalog import format_bir_error, is_retryable_error_code

SANDBOX_RATE_LIMIT_SECONDS = 10.0
MAX_BATCH_SIZE = 100


class EisNetworkError(Exception):
    """Raised on connection/timeout/TLS/transport failures (retryable)."""


class EisApiError(Exception):
    """Raised when BIR EIS returns an HTTP error or status='0' error response."""

    def __init__(
        self,
        error_code: str,
        raw_message: str = "",
        http_status: int = 0,
        retryable: bool = False,
    ):
        self.error_code = (error_code or "").strip()
        self.raw_message = raw_message or ""
        self.http_status = http_status
        self.retryable = retryable
        self.user_message = format_bir_error(self.error_code, self.raw_message)
        super().__init__(self.user_message)


@dataclass(frozen=True)
class EisAuthResult:
    accreditation_id: str
    user_id: str
    auth_token: str
    session_key: str
    token_expiry: str  # 'yyyy-MM-ddThh:mm:ss'
    http_status: int
    duration_ms: int


@dataclass(frozen=True)
class EisSendResult:
    accreditation_id: str
    user_id: str
    ref_submit_id: str
    ack_id: str
    response_dtm: str
    description: str
    http_status: int
    duration_ms: int


@dataclass(frozen=True)
class EisProcessedDocResult:
    invoice_uid: str
    result_status_code: str
    description: str = ""


@dataclass(frozen=True)
class EisInquiryResult:
    accreditation_id: str
    user_id: str
    ref_submit_id: str
    ack_id: str
    response_dtm: str
    process_status_code: str  # '01', '02', '03'
    fail_reason_status_code: str = ""
    total_count: int = 0
    success_count: int = 0
    fail_count: int = 0
    processed_documents: list[EisProcessedDocResult] = field(default_factory=list)
    http_status: int = 200
    duration_ms: int = 0


class EisClient:
    """Direct HTTP client for BIR EIS REST APIs.

    Always verifies TLS certificates and always enforces explicit request timeouts.
    """

    def __init__(
        self,
        base_url: str,
        accreditation_id: str,
        application_id: str,
        bir_public_key: str = "",
        path_auth: str = "/api/authentication",
        path_invoices: str = "/api/invoices",
        path_result: str = "/api/invoice_result/{submitId}",
        timeout_seconds: int = 30,
        is_sandbox: bool = True,
        session: requests.Session | None = None,
        now_fn: Callable[[], datetime] | None = None,
        monotonic_fn: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.accreditation_id = (accreditation_id or "").strip()
        self.application_id = (application_id or "").strip()
        self.bir_public_key = (bir_public_key or "").strip()
        self.path_auth = "/" + (path_auth or "/api/authentication").strip().lstrip("/")
        self.path_invoices = "/" + (path_invoices or "/api/invoices").strip().lstrip("/")
        self.path_result = "/" + (path_result or "/api/invoice_result/{submitId}").strip().lstrip("/")
        self.timeout_seconds = max(5, int(timeout_seconds or 30))
        self.is_sandbox = bool(is_sandbox)
        self._session = session or requests.Session()
        self._now_fn = now_fn or get_manila_now
        self._monotonic_fn = monotonic_fn or time.monotonic
        self._sleep_fn = sleep_fn or time.sleep
        self._last_call_monotonic: float | None = None

    def _enforce_sandbox_rate_limit(self):
        """BIR Sandbox allows at most one API call per 10 seconds (E19)."""
        if not self.is_sandbox:
            return
        now_mono = self._monotonic_fn()
        if self._last_call_monotonic is not None:
            elapsed = now_mono - self._last_call_monotonic
            if elapsed < SANDBOX_RATE_LIMIT_SECONDS:
                self._sleep_fn(SANDBOX_RATE_LIMIT_SECONDS - elapsed)
        self._last_call_monotonic = self._monotonic_fn()

    def _current_datetime_header(self) -> str:
        return self._now_fn().strftime("%Y%m%d%H%M%S")

    def _request(
        self,
        method: str,
        path: str,
        hmac_secret: str,
        auth_token: str | None = None,
        json_body: dict | None = None,
    ) -> tuple[dict, int, int]:
        if not self.base_url:
            raise EisApiError("E01", "API base URL is not configured.", http_status=0, retryable=False)

        self._enforce_sandbox_rate_limit()

        dt_header = self._current_datetime_header()
        headers = {
            "accreditationId": self.accreditation_id,
            "applicationId": self.application_id,
            "datetime": dt_header,
            "authorization": hmac_signature(hmac_secret, dt_header, method, path),
            "Content-Type": "application/json; charset=utf-8",
        }
        if auth_token:
            headers["authToken"] = auth_token

        url = f"{self.base_url}{path}"
        start = self._monotonic_fn()
        try:
            resp = self._session.request(
                method=method.upper(),
                url=url,
                headers=headers,
                json=json_body,
                timeout=self.timeout_seconds,
                verify=True,  # Always verify TLS certificates
            )
        except requests.RequestException as exc:
            raise EisNetworkError(f"Network error calling {method} {path}: {exc}") from exc

        duration_ms = int((self._monotonic_fn() - start) * 1000)

        try:
            body = resp.json()
        except ValueError as exc:
            if resp.status_code >= 500:
                raise EisApiError(
                    "E99", f"HTTP {resp.status_code} non-JSON response", http_status=resp.status_code, retryable=True
                ) from exc
            raise EisApiError(
                "E11", f"HTTP {resp.status_code} invalid JSON response", http_status=resp.status_code, retryable=False
            ) from exc

        if str(body.get("status")) != "1":
            err = body.get("errorDetails") or {}
            code = str(err.get("errorCode") or ("E99" if resp.status_code >= 500 else ""))
            msg = str(err.get("errorMessage") or f"HTTP {resp.status_code}")
            retryable = resp.status_code >= 500 or is_retryable_error_code(code)
            raise EisApiError(code, msg, http_status=resp.status_code, retryable=retryable)

        if resp.status_code >= 500:
            raise EisApiError("E99", f"HTTP {resp.status_code}", http_status=resp.status_code, retryable=True)

        return body, resp.status_code, duration_ms

    # -------------------------------------------------------------------------
    # 1. Authentication API (POST /api/authentication)
    # -------------------------------------------------------------------------

    def authenticate(
        self,
        user_id: str,
        password: str,
        app_secret: str,
        force_refresh: bool = False,
        auth_key: str | None = None,
    ) -> EisAuthResult:
        if not self.bir_public_key:
            raise EisApiError("E21", "BIR EIS Public Key is not configured.", retryable=False)

        temp_auth_key = auth_key or generate_auth_key()
        inner_json = json.dumps(
            {"userId": user_id, "password": password, "authKey": temp_auth_key},
            separators=(",", ":"),
            ensure_ascii=False,
        )
        try:
            encrypted_data = rsa_encrypt(inner_json, self.bir_public_key)
        except EisCryptoError as exc:
            raise EisApiError("E21", str(exc), retryable=False) from exc

        body, status_code, duration_ms = self._request(
            method="POST",
            path=self.path_auth,
            hmac_secret=app_secret,
            json_body={
                "data": encrypted_data,
                "forceRefreshToken": bool(force_refresh),  # Must be a real JSON boolean
            },
        )

        enc_resp_data = body.get("data")
        if not isinstance(enc_resp_data, str) or not enc_resp_data:
            raise EisApiError("E22", "Authentication response missing encrypted 'data' field.", http_status=status_code)

        try:
            decrypted = json.loads(aes_decrypt(enc_resp_data, temp_auth_key))
        except (EisCryptoError, ValueError) as exc:
            raise EisApiError("E21", f"Failed to decrypt authentication response: {exc}", http_status=status_code) from exc

        return EisAuthResult(
            accreditation_id=str(decrypted.get("accreditationId") or self.accreditation_id),
            user_id=str(decrypted.get("userId") or user_id),
            auth_token=str(decrypted["authToken"]),
            session_key=str(decrypted["sessionKey"]),
            token_expiry=str(decrypted["tokenExpiry"]),
            http_status=status_code,
            duration_ms=duration_ms,
        )

    # -------------------------------------------------------------------------
    # 2. Invoice Issuance API (POST /api/invoices)
    # -------------------------------------------------------------------------

    def send_invoices(
        self,
        submit_id: str,
        jws_tokens: list[str],
        auth_token: str,
        session_key: str,
    ) -> EisSendResult:
        if not jws_tokens:
            raise ValueError("Cannot send an empty invoice batch.")
        if len(jws_tokens) > MAX_BATCH_SIZE:
            raise ValueError(f"Batch size {len(jws_tokens)} exceeds BIR maximum of {MAX_BATCH_SIZE}.")

        joined_jws = ",".join(jws_tokens)
        encrypted_data = aes_encrypt(joined_jws, session_key)

        body, status_code, duration_ms = self._request(
            method="POST",
            path=self.path_invoices,
            hmac_secret=session_key,
            auth_token=auth_token,
            json_body={
                "submitId": submit_id,
                "data": encrypted_data,
            },
        )

        enc_resp_data = body.get("data")
        if not isinstance(enc_resp_data, str) or not enc_resp_data:
            raise EisApiError("E22", "Invoice Issuance response missing encrypted 'data' field.", http_status=status_code)

        try:
            decrypted = json.loads(aes_decrypt(enc_resp_data, session_key))
        except (EisCryptoError, ValueError) as exc:
            raise EisApiError("E21", f"Failed to decrypt Invoice Issuance response: {exc}", http_status=status_code) from exc

        return EisSendResult(
            accreditation_id=str(decrypted.get("accreditationId") or self.accreditation_id),
            user_id=str(decrypted.get("userId") or ""),
            ref_submit_id=str(decrypted.get("refSubmitId") or submit_id),
            ack_id=str(decrypted.get("ackId") or ""),
            response_dtm=str(decrypted.get("responseDtm") or ""),
            description=str(decrypted.get("description") or ""),
            http_status=status_code,
            duration_ms=duration_ms,
        )

    # -------------------------------------------------------------------------
    # 3. Inquiry Result API (GET /api/invoice_result/{submitId})
    # -------------------------------------------------------------------------

    def get_invoice_result(
        self,
        submit_id: str,
        auth_token: str,
        session_key: str,
    ) -> EisInquiryResult:
        path = self.path_result.replace("{submitId}", submit_id)
        body, status_code, duration_ms = self._request(
            method="GET",
            path=path,
            hmac_secret=session_key,
            auth_token=auth_token,
        )

        data = body.get("data")
        if not isinstance(data, dict):
            raise EisApiError("E22", "Inquiry Result response missing 'data' object.", http_status=status_code)

        # Accept all three spellings seen in BIR Guide v2.3
        raw_docs = (
            data.get("processedDocuments")
            or data.get("proccessdDocuments")
            or data.get("processDocuments")
            or []
        )
        parsed_docs = [
            EisProcessedDocResult(
                invoice_uid=str(item.get("invoiceUid") or ""),
                result_status_code=str(item.get("resultStatusCode") or ""),
                description=str(item.get("description") or ""),
            )
            for item in raw_docs
            if isinstance(item, dict)
        ]

        return EisInquiryResult(
            accreditation_id=str(data.get("accreditationId") or self.accreditation_id),
            user_id=str(data.get("userId") or ""),
            ref_submit_id=str(data.get("refSubmitId") or submit_id),
            ack_id=str(data.get("ackId") or ""),
            response_dtm=str(data.get("responseDtm") or ""),
            process_status_code=str(data.get("processStatusCode") or ""),
            fail_reason_status_code=str(data.get("failReasonStatusCode") or ""),
            total_count=int(data.get("totalCountQuantity") or 0),
            success_count=int(data.get("successCountQuantity") or 0),
            fail_count=int(data.get("failCountQuantity") or 0),
            processed_documents=parsed_docs,
            http_status=status_code,
            duration_ms=duration_ms,
        )
