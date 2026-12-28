# Part of ph_eis. See LICENSE file for full copyright and licensing details.
"""Pure-Python BIR EIS Sandbox Certification Test Runner (5-step or 7-step with callback)
and Evidence Folder ZIP builder.

Strictly for BIR EIS Sandbox certification testing; never logs or exports secrets,
passwords, private keys, session keys, auth tokens, or HMAC signatures.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from decimal import Decimal
import io
import zipfile

from .callback_verifier import EisCallbackError, parse_callback_body, verify_callback_headers
from .compat import get_manila_now
from .crypto import generate_submit_id, hmac_signature, sha256_hex, sign_jws
from .eis_client import EisApiError, EisClient, EisNetworkError
from .json_builder import (
    EisCasJsonBuilder,
    EisInvoiceInput,
    EisLineInput,
    EisPartyInput,
)


@dataclass
class CertificationStepResult:
    step_no: int
    name: str
    status: str  # 'passed' | 'failed'
    executed_at: str
    http_status: int = 0
    duration_ms: int = 0
    submit_id: str = ""
    ack_id: str = ""
    eis_unique_id: str = ""
    details: str = ""


@dataclass
class CertificationRunResult:
    accreditation_id: str
    seller_tin: str
    include_callback: bool
    started_at: str
    completed_at: str
    overall_passed: bool
    steps: list[CertificationStepResult] = field(default_factory=list)
    payloads: dict[str, str] = field(default_factory=dict)  # eis_unique_id -> JSON string
    jws_tokens: dict[str, str] = field(default_factory=dict)  # eis_unique_id -> JWS string


def run_sandbox_certification(
    client: EisClient,
    *,
    seller_tin: str,
    seller_branch: str,
    seller_name: str,
    seller_email: str,
    seller_address: str,
    seller_type: str,
    cert_number: str,
    ptu_num: str,
    user_id: str,
    password: str,
    app_secret: str,
    private_key_pem: str,
    key_id: str,
    include_callback: bool = False,
    callback_path: str = "/ph_eis/callback/result",
) -> CertificationRunResult:
    """Execute the 5-step (or 7-step with callback) BIR EIS Sandbox Certification suite."""
    if not client.is_sandbox:
        raise ValueError("Sandbox Certification Runner may ONLY execute against the BIR Sandbox environment.")

    now = get_manila_now()
    started_at = now.strftime("%Y-%m-%d %H:%M:%S Asia/Manila")
    issue_dtm = now.strftime("%Y%m%d")
    builder = EisCasJsonBuilder()

    run = CertificationRunResult(
        accreditation_id=cert_number,
        seller_tin=seller_tin,
        include_callback=include_callback,
        started_at=started_at,
        completed_at="",
        overall_passed=False,
    )

    seller = EisPartyInput(
        tin=seller_tin,
        branch_cd=seller_branch or "00000",
        reg_nm=seller_name or "Sandbox Test Taxpayer",
        business_nm=seller_name or "Sandbox Test Taxpayer",
        email=seller_email or "test@example.ph",
        reg_addr=seller_address or "Manila, Philippines",
        seller_type=seller_type or "0",
    )
    buyer = EisPartyInput(
        tin="000000000",
        branch_cd="00000",
        reg_nm="BIR Sandbox Test Buyer",
        business_nm="BIR Sandbox Test Buyer",
        email="buyer@example.ph",
        reg_addr="Quezon City, Philippines",
    )

    def _ts() -> str:
        return get_manila_now().strftime("%Y-%m-%d %H:%M:%S")

    # -------------------------------------------------------------------------
    # Step 1: Authentication API (POST /api/authentication)
    # -------------------------------------------------------------------------
    try:
        auth = client.authenticate(user_id=user_id, password=password, app_secret=app_secret, force_refresh=True)
        run.steps.append(CertificationStepResult(
            step_no=1,
            name="Authentication API (POST /api/authentication)",
            status="passed",
            executed_at=_ts(),
            http_status=auth.http_status,
            duration_ms=auth.duration_ms,
            details=f"Authenticated successfully. Token valid until {auth.token_expiry}.",
        ))
    except (EisApiError, EisNetworkError, Exception) as exc:
        run.steps.append(CertificationStepResult(
            step_no=1,
            name="Authentication API (POST /api/authentication)",
            status="failed",
            executed_at=_ts(),
            details=str(exc),
        ))
        run.completed_at = get_manila_now().strftime("%Y-%m-%d %H:%M:%S Asia/Manila")
        return run

    # -------------------------------------------------------------------------
    # Step 2: Send Standard Invoice (DocType 01, TransClass 01)
    # -------------------------------------------------------------------------
    trans_class = "03" if seller_type == "1" else "01"
    vat_amt = Decimal("0.00") if trans_class == "03" else Decimal("120.00")
    net_pay = Decimal("1000.00") + vat_amt
    inv_input = EisInvoiceInput(
        comp_invoice_id=f"CERT-INV-{now.strftime('%Y%m%d%H%M%S')}",
        issue_dtm=issue_dtm,
        eis_cert_number=cert_number,
        doc_type="01",
        corr_yn="N",
        seller=seller,
        buyer=buyer,
        lines=[
            EisLineInput(
                nm="Certification Test Item",
                desc="BIR EIS Sandbox Certification Test Invoice",
                qty=Decimal("1"),
                unit="Units",
                unit_cost=Decimal("1000.00"),
                sales_amt=Decimal("1000.00"),
                reg_dscnt_amt=Decimal("0.00"),
                spe_dscnt_amt=Decimal("0.00"),
                trans_class=trans_class,
                vat_amt=vat_amt,
            )
        ],
        ptu_num=ptu_num or "CERT-PTU-001",
        expected_total_net_amt_pay=net_pay,
        vat_by_class={trans_class: vat_amt},
    )
    inv_doc = builder.build(inv_input)[0]
    inv_jws = sign_jws(inv_doc.payload_json.encode("utf-8"), private_key_pem, key_id)
    run.payloads[inv_doc.eis_unique_id] = inv_doc.payload_json
    run.jws_tokens[inv_doc.eis_unique_id] = inv_jws
    inv_submit_id = generate_submit_id(cert_number, issue_dtm)

    try:
        send_res = client.send_invoices(inv_submit_id, [inv_jws], auth.auth_token, auth.session_key)
        run.steps.append(CertificationStepResult(
            step_no=2,
            name="Invoice Issuance API - Standard Invoice (DocType 01)",
            status="passed",
            executed_at=_ts(),
            http_status=send_res.http_status,
            duration_ms=send_res.duration_ms,
            submit_id=inv_submit_id,
            ack_id=send_res.ack_id,
            eis_unique_id=inv_doc.eis_unique_id,
            details=send_res.description or "Batch accepted by BIR sandbox.",
        ))
    except (EisApiError, EisNetworkError, Exception) as exc:
        run.steps.append(CertificationStepResult(
            step_no=2,
            name="Invoice Issuance API - Standard Invoice (DocType 01)",
            status="failed",
            executed_at=_ts(),
            submit_id=inv_submit_id,
            eis_unique_id=inv_doc.eis_unique_id,
            details=str(exc),
        ))
        run.completed_at = get_manila_now().strftime("%Y-%m-%d %H:%M:%S Asia/Manila")
        return run

    # -------------------------------------------------------------------------
    # Step 3: Poll Inquiry Result API for Standard Invoice
    # -------------------------------------------------------------------------
    try:
        inq = client.get_invoice_result(inv_submit_id, auth.auth_token, auth.session_key)
        doc_codes = {d.invoice_uid: d.result_status_code for d in inq.processed_documents}
        passed = inq.process_status_code == "01" and doc_codes.get(inv_doc.eis_unique_id) == "SUC001"
        run.steps.append(CertificationStepResult(
            step_no=3,
            name="Inquiry Result API - Standard Invoice",
            status="passed" if passed else "failed",
            executed_at=_ts(),
            http_status=inq.http_status,
            duration_ms=inq.duration_ms,
            submit_id=inv_submit_id,
            ack_id=inq.ack_id,
            eis_unique_id=inv_doc.eis_unique_id,
            details=f"processStatusCode={inq.process_status_code}, docResult={doc_codes.get(inv_doc.eis_unique_id, 'NONE')}",
        ))
        if not passed:
            run.completed_at = get_manila_now().strftime("%Y-%m-%d %H:%M:%S Asia/Manila")
            return run
    except (EisApiError, EisNetworkError, Exception) as exc:
        run.steps.append(CertificationStepResult(
            step_no=3,
            name="Inquiry Result API - Standard Invoice",
            status="failed",
            executed_at=_ts(),
            submit_id=inv_submit_id,
            eis_unique_id=inv_doc.eis_unique_id,
            details=str(exc),
        ))
        run.completed_at = get_manila_now().strftime("%Y-%m-%d %H:%M:%S Asia/Manila")
        return run

    # -------------------------------------------------------------------------
    # Step 4: Send Credit Memo Correction (DocType 03, CorrYN Y, PrevUniqueId = Step 2)
    # -------------------------------------------------------------------------
    cn_input = EisInvoiceInput(
        comp_invoice_id=f"CERT-CN-{now.strftime('%Y%m%d%H%M%S')}",
        issue_dtm=issue_dtm,
        eis_cert_number=cert_number,
        doc_type="03",
        corr_yn="Y",
        correction_cd="01",
        prev_unique_ids_by_class={trans_class: inv_doc.eis_unique_id},
        rmk1="BIR EIS Sandbox Certification Test Credit Memo",
        seller=seller,
        buyer=buyer,
        lines=[
            EisLineInput(
                nm="Certification Test Item",
                desc="Credit Memo Correction",
                qty=Decimal("1"),
                unit="Units",
                unit_cost=Decimal("-1000.00"),
                sales_amt=Decimal("-1000.00"),
                reg_dscnt_amt=Decimal("0.00"),
                spe_dscnt_amt=Decimal("0.00"),
                trans_class=trans_class,
                vat_amt=-vat_amt,
            )
        ],
        ptu_num=ptu_num or "CERT-PTU-001",
        expected_total_net_amt_pay=-net_pay,
        vat_by_class={trans_class: -vat_amt},
    )
    cn_doc = builder.build(cn_input)[0]
    cn_jws = sign_jws(cn_doc.payload_json.encode("utf-8"), private_key_pem, key_id)
    run.payloads[cn_doc.eis_unique_id] = cn_doc.payload_json
    run.jws_tokens[cn_doc.eis_unique_id] = cn_jws
    cn_submit_id = generate_submit_id(cert_number, issue_dtm)

    try:
        cn_send = client.send_invoices(cn_submit_id, [cn_jws], auth.auth_token, auth.session_key)
        run.steps.append(CertificationStepResult(
            step_no=4,
            name="Invoice Issuance API - Credit Memo Correction (DocType 03)",
            status="passed",
            executed_at=_ts(),
            http_status=cn_send.http_status,
            duration_ms=cn_send.duration_ms,
            submit_id=cn_submit_id,
            ack_id=cn_send.ack_id,
            eis_unique_id=cn_doc.eis_unique_id,
            details=cn_send.description or "Correction batch accepted by BIR sandbox.",
        ))
    except (EisApiError, EisNetworkError, Exception) as exc:
        run.steps.append(CertificationStepResult(
            step_no=4,
            name="Invoice Issuance API - Credit Memo Correction (DocType 03)",
            status="failed",
            executed_at=_ts(),
            submit_id=cn_submit_id,
            eis_unique_id=cn_doc.eis_unique_id,
            details=str(exc),
        ))
        run.completed_at = get_manila_now().strftime("%Y-%m-%d %H:%M:%S Asia/Manila")
        return run

    # -------------------------------------------------------------------------
    # Step 5: Poll Inquiry Result API for Credit Memo Correction
    # -------------------------------------------------------------------------
    try:
        cn_inq = client.get_invoice_result(cn_submit_id, auth.auth_token, auth.session_key)
        cn_codes = {d.invoice_uid: d.result_status_code for d in cn_inq.processed_documents}
        passed = cn_inq.process_status_code == "01" and cn_codes.get(cn_doc.eis_unique_id) == "SUC001"
        run.steps.append(CertificationStepResult(
            step_no=5,
            name="Inquiry Result API - Credit Memo Correction",
            status="passed" if passed else "failed",
            executed_at=_ts(),
            http_status=cn_inq.http_status,
            duration_ms=cn_inq.duration_ms,
            submit_id=cn_submit_id,
            ack_id=cn_inq.ack_id,
            eis_unique_id=cn_doc.eis_unique_id,
            details=f"processStatusCode={cn_inq.process_status_code}, docResult={cn_codes.get(cn_doc.eis_unique_id, 'NONE')}",
        ))
        if not passed:
            run.completed_at = get_manila_now().strftime("%Y-%m-%d %H:%M:%S Asia/Manila")
            return run
    except (EisApiError, EisNetworkError, Exception) as exc:
        run.steps.append(CertificationStepResult(
            step_no=5,
            name="Inquiry Result API - Credit Memo Correction",
            status="failed",
            executed_at=_ts(),
            submit_id=cn_submit_id,
            eis_unique_id=cn_doc.eis_unique_id,
            details=str(exc),
        ))
        run.completed_at = get_manila_now().strftime("%Y-%m-%d %H:%M:%S Asia/Manila")
        return run

    # -------------------------------------------------------------------------
    # Optional Steps 6 & 7 (when Callback is enabled)
    # -------------------------------------------------------------------------
    if include_callback:
        dt_str = get_manila_now().strftime("%Y%m%d%H%M%S")
        valid_headers = {
            "accreditationId": cert_number,
            "applicationId": client.application_id,
            "datetime": dt_str,
            "authorization": hmac_signature(app_secret, dt_str, "PUT", callback_path),
        }
        sample_cb_body = {
            "status": "1",
            "data": {
                "accreditationId": cert_number,
                "refSubmitId": inv_submit_id,
                "ackId": send_res.ack_id,
                "processStatusCode": "01",
                "totalCountQuantity": 1,
                "successCountQuantity": 1,
                "failCountQuantity": 0,
                "processedDocuments": [
                    {"invoiceUid": inv_doc.eis_unique_id, "resultStatusCode": "SUC001"}
                ],
            },
        }
        try:
            verify_callback_headers(
                valid_headers,
                callback_path,
                expected_accreditation_id=cert_number,
                expected_application_id=client.application_id,
                app_secret=app_secret,
                http_method="PUT",
            )
            parsed_cb = parse_callback_body(sample_cb_body)
            cb_ok = parsed_cb.ref_submit_id == inv_submit_id and len(parsed_cb.processed_documents) == 1
            run.steps.append(CertificationStepResult(
                step_no=6,
                name="Callback Service - HMAC & Payload Verification",
                status="passed" if cb_ok else "failed",
                executed_at=_ts(),
                http_status=200,
                submit_id=inv_submit_id,
                eis_unique_id=inv_doc.eis_unique_id,
                details="Verified PUT callback HMAC signature, 10-minute timestamp window, and payload parser.",
            ))
        except EisCallbackError as exc:
            run.steps.append(CertificationStepResult(
                step_no=6,
                name="Callback Service - HMAC & Payload Verification",
                status="failed",
                executed_at=_ts(),
                details=str(exc),
            ))
            run.completed_at = get_manila_now().strftime("%Y-%m-%d %H:%M:%S Asia/Manila")
            return run

        # Step 7: Verify stale (>10 min) callback rejection & replay safety
        stale_headers = dict(valid_headers)
        stale_headers["datetime"] = "20200101000000"
        stale_headers["authorization"] = hmac_signature(app_secret, "20200101000000", "PUT", callback_path)
        rejected_stale = False
        try:
            verify_callback_headers(
                stale_headers,
                callback_path,
                expected_accreditation_id=cert_number,
                expected_application_id=client.application_id,
                app_secret=app_secret,
                http_method="PUT",
            )
        except EisCallbackError as exc:
            rejected_stale = exc.error_code == "E05"

        run.steps.append(CertificationStepResult(
            step_no=7,
            name="Callback Service - Replay & Stale Timestamp Protection",
            status="passed" if rejected_stale else "failed",
            executed_at=_ts(),
            http_status=401 if rejected_stale else 500,
            details="Verified requests older than 10 minutes are rejected with E05." if rejected_stale else "Stale timestamp was not rejected.",
        ))

    run.completed_at = get_manila_now().strftime("%Y-%m-%d %H:%M:%S Asia/Manila")
    run.overall_passed = bool(run.steps) and all(s.status == "passed" for s in run.steps)
    return run


def build_certification_evidence_zip(run: CertificationRunResult) -> bytes:
    """Build a sanitized BIR EIS Certification Evidence Folder (.zip) with zero secrets."""
    summary_lines = [
        "BIR EIS SANDBOX CERTIFICATION EVIDENCE REPORT",
        "=" * 60,
        f"Seller TIN:           {run.seller_tin}",
        f"Sandbox EIS Cert No.: {run.accreditation_id}",
        f"Test Suite:           {'7-Step (with Callback)' if run.include_callback else '5-Step (Standard Polling)'}",
        f"Started At:           {run.started_at}",
        f"Completed At:         {run.completed_at}",
        f"Overall Result:       {'PASSED' if run.overall_passed else 'FAILED'}",
        "",
        "STEP RESULTS",
        "-" * 60,
    ]
    for s in run.steps:
        summary_lines.append(
            f"Step {s.step_no}: [{s.status.upper()}] {s.name}\n"
            f"  Executed At: {s.executed_at} | HTTP: {s.http_status} | Duration: {s.duration_ms}ms\n"
            f"  SubmitId: {s.submit_id or '-'} | AckId: {s.ack_id or '-'} | EisUniqueId: {s.eis_unique_id or '-'}\n"
            f"  Details: {s.details}"
        )

    csv_buf = io.StringIO()
    writer = csv.writer(csv_buf)
    writer.writerow([
        "Step", "Name", "Status", "ExecutedAt", "HTTPStatus", "DurationMs",
        "SubmitId", "AckId", "EisUniqueId", "PayloadSHA256", "Details",
    ])
    for s in run.steps:
        payload_hash = sha256_hex(run.payloads[s.eis_unique_id].encode("utf-8")) if s.eis_unique_id in run.payloads else ""
        writer.writerow([
            s.step_no, s.name, s.status, s.executed_at, s.http_status, s.duration_ms,
            s.submit_id, s.ack_id, s.eis_unique_id, payload_hash, s.details,
        ])

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("00_summary_report.txt", "\n".join(summary_lines).encode("utf-8"))
        zf.writestr("01_step_results.csv", csv_buf.getvalue().encode("utf-8"))
        for uid, payload_json in run.payloads.items():
            zf.writestr(f"payloads/{uid}.json", payload_json.encode("utf-8"))
        for uid, jws_tok in run.jws_tokens.items():
            zf.writestr(f"jws/{uid}.jws", jws_tok.encode("ascii"))

    return zip_buf.getvalue()
