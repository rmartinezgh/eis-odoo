# Part of ph_eis. See LICENSE file for full copyright and licensing details.
"""Pure-Python BIR EIS Callback verification (Guide v2.3 § 7.4).

Verifies HMAC-SHA256 with the Application Secret Key, enforces the 10-minute
timestamp freshness window (Asia/Manila), and parses processedDocuments
(accepting BIR spelling variants).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import hmac
from typing import Callable

from .compat import MANILA_TZ, get_manila_now
from .crypto import hmac_signature
from .eis_client import EisProcessedDocResult

CALLBACK_MAX_AGE_SECONDS = 600  # 10 minutes


class EisCallbackError(Exception):
    """Raised when an incoming BIR callback fails authentication or validation."""

    def __init__(self, error_code: str, message: str, http_status: int = 400):
        self.error_code = error_code
        self.message = message
        self.http_status = http_status
        super().__init__(f"{error_code}: {message}")


@dataclass(frozen=True)
class ParsedCallbackPayload:
    accreditation_id: str
    ref_submit_id: str
    ack_id: str
    process_status_code: str
    fail_reason_status_code: str = ""
    total_count: int = 0
    success_count: int = 0
    fail_count: int = 0
    processed_documents: list[EisProcessedDocResult] = field(default_factory=list)


def verify_callback_headers(
    headers: dict[str, str],
    path: str,
    expected_accreditation_id: str,
    expected_application_id: str,
    app_secret: str,
    http_method: str = "PUT",
    now_fn: Callable[[], datetime] | None = None,
) -> datetime:
    """Verify BIR callback headers (accreditationId, applicationId, datetime <= 10 min, HMAC).

    Returns the parsed Manila datetime of the request on success; raises EisCallbackError otherwise.
    """
    # Normalize header keys case-insensitively
    h = {k.lower(): (v or "").strip() for k, v in headers.items()}

    acc_id = h.get("accreditationid", "")
    app_id = h.get("applicationid", "")
    dt_str = h.get("datetime", "")
    authz = h.get("authorization", "")

    if not acc_id or acc_id != expected_accreditation_id:
        raise EisCallbackError("E01", "Invalid accreditationId.", http_status=401)
    if not app_id or app_id != expected_application_id:
        raise EisCallbackError("E02", "Invalid applicationId.", http_status=401)

    if len(dt_str) != 14 or not dt_str.isdigit():
        raise EisCallbackError("E05", "Invalid datetime header format (expected yyyyMMddHHmmss).", http_status=400)

    try:
        req_dt = datetime.strptime(dt_str, "%Y%m%d%H%M%S").replace(tzinfo=MANILA_TZ)
    except ValueError as exc:
        raise EisCallbackError("E05", "Invalid datetime header value.", http_status=400) from exc

    now_manila = (now_fn or get_manila_now)()
    if now_manila.tzinfo is None:
        now_manila = now_manila.replace(tzinfo=MANILA_TZ)

    age_seconds = abs((now_manila - req_dt).total_seconds())
    if age_seconds > CALLBACK_MAX_AGE_SECONDS:
        raise EisCallbackError(
            "E05",
            f"Callback request timestamp is outside the 10-minute window ({int(age_seconds)}s skew).",
            http_status=401,
        )

    if not app_secret:
        raise EisCallbackError("E04", "Application secret is not configured.", http_status=500)

    expected_sig = hmac_signature(app_secret, dt_str, http_method.upper(), path)
    if not hmac.compare_digest(authz, expected_sig):
        raise EisCallbackError("E04", "Invalid HMAC signature.", http_status=401)

    return req_dt


def parse_callback_body(body: dict) -> ParsedCallbackPayload:
    """Parse BIR callback JSON body into ParsedCallbackPayload."""
    if not isinstance(body, dict):
        raise EisCallbackError("E11", "Callback body must be a JSON object.", http_status=400)

    # Support either top-level fields or nested 'data' object
    data = body.get("data") if isinstance(body.get("data"), dict) else body

    ref_submit_id = str(data.get("refSubmitId") or data.get("submitId") or "").strip()
    if not ref_submit_id:
        raise EisCallbackError("E11", "Missing refSubmitId in callback payload.", http_status=400)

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

    return ParsedCallbackPayload(
        accreditation_id=str(data.get("accreditationId") or ""),
        ref_submit_id=ref_submit_id,
        ack_id=str(data.get("ackId") or ""),
        process_status_code=str(data.get("processStatusCode") or "01"),
        fail_reason_status_code=str(data.get("failReasonStatusCode") or ""),
        total_count=int(data.get("totalCountQuantity") or len(parsed_docs)),
        success_count=int(data.get("successCountQuantity") or 0),
        fail_count=int(data.get("failCountQuantity") or 0),
        processed_documents=parsed_docs,
    )
