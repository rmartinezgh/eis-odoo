# Part of ph_eis. See LICENSE file for full copyright and licensing details.
"""Optional BIR EIS Result Callback endpoint (PUT /ph_eis/callback/result).

Disabled by default (company.eis_callback_enabled == False).
Verifies HMAC-SHA256 using the Application Secret Key, rejects requests older
than 10 minutes, and processes repeated deliveries idempotently.
"""

import json

from odoo import fields, http
from odoo.http import Response, request

from ..tools.callback_verifier import (
    EisCallbackError,
    parse_callback_body,
    verify_callback_headers,
)
from ..tools.compat import get_manila_now
from ..tools.error_catalog import format_bir_error


class PhEisCallbackController(http.Controller):

    @http.route(
        "/ph_eis/callback/result",
        type="http",
        auth="none",
        methods=["PUT"],
        csrf=False,
    )
    def eis_result_callback(self, **kwargs):
        headers = dict(request.httprequest.headers)
        path = request.httprequest.path
        acc_id = (headers.get("accreditationId") or headers.get("Accreditationid") or "").strip()

        if not acc_id:
            return self._json_response(401, "0", error_code="E01", error_msg="Missing accreditationId")

        # sudo(): auth='none' webhook needs to locate the matching EIS-enabled company by accreditationId
        Company = request.env["res.company"].sudo()
        company = Company.search([
            ("eis_mode", "in", ("sandbox", "production")),
            ("eis_callback_enabled", "=", True),
            "|",
            ("eis_cert_number", "=", acc_id),
            ("eis_sandbox_cert_number", "=", acc_id),
        ], limit=1)

        if not company:
            return self._json_response(
                403, "0", error_code="E01", error_msg="Callback endpoint is disabled or accreditationId is unknown."
            )

        env_type = company._eis_get_active_env_type()
        expected_app_id = (company.eis_prod_app_id if env_type == "production" else company.eis_sandbox_app_id) or ""
        app_secret = company._eis_get_secret("app_secret", env_type)

        # sudo(): auth='none' callback writes sanitized audit log entries
        Log = request.env["ph.eis.log"].sudo()
        try:
            verify_callback_headers(
                headers=headers,
                path=path,
                expected_accreditation_id=acc_id,
                expected_application_id=expected_app_id,
                app_secret=app_secret,
                http_method="PUT",
            )
            raw_body = request.httprequest.get_data(as_text=True) or "{}"
            body = json.loads(raw_body)
            parsed = parse_callback_body(body)
        except ValueError:
            Log.log_event(company, "callback", message="Callback rejected: invalid JSON body.", api_name="callback", http_status=400, error_code="E11", record=company)
            return self._json_response(400, "0", error_code="E11", error_msg="Invalid JSON body")
        except EisCallbackError as exc:
            Log.log_event(company, "callback", message=f"Callback rejected: {exc.message}", api_name="callback", http_status=exc.http_status, error_code=exc.error_code, record=company)
            return self._json_response(exc.http_status, "0", error_code=exc.error_code, error_msg=exc.message)

        # Locate submission and apply idempotently
        # sudo(): auth='none' callback updates the matched submission and its documents after HMAC verification
        Submission = request.env["ph.eis.submission"].sudo()
        sub = Submission.search([
            ("company_id", "=", company.id),
            ("submit_id", "=", parsed.ref_submit_id),
        ], limit=1)

        if sub:
            self._apply_callback_idempotently(sub, parsed)
            Log.log_event(
                company,
                "callback",
                message=f"Processed callback for submitId={parsed.ref_submit_id} (status={parsed.process_status_code}).",
                api_name="callback",
                http_status=200,
                record=sub,
            )
        else:
            Log.log_event(
                company,
                "callback",
                message=f"Received callback for unknown submitId={parsed.ref_submit_id} (ignored safely).",
                api_name="callback",
                http_status=200,
                record=company,
            )

        return self._json_response(
            200,
            "1",
            data={
                "accreditationId": acc_id,
                "refSubmitId": parsed.ref_submit_id,
                "responseDtm": get_manila_now().strftime("%Y-%m-%dT%H:%M:%S"),
                "description": "Callback received successfully.",
            },
        )

    def _apply_callback_idempotently(self, sub, parsed):
        """Apply callback result safely; repeated calls for an already completed batch are a no-op."""
        if sub.state in ("done", "partial") and sub.process_status_code == "01":
            return

        now = fields.Datetime.now()
        docs = sub.document_ids
        if parsed.process_status_code == "02":
            sub.write({
                "ack_id": parsed.ack_id or sub.ack_id,
                "process_status_code": "02",
                "state": "processing",
                "last_polled_at": now,
            })
            docs.filtered(lambda d: d.state not in ("accepted", "rejected")).write({"state": "processing"})
            return

        if parsed.process_status_code == "03":
            fail_msg = format_bir_error(parsed.fail_reason_status_code)
            sub.write({
                "ack_id": parsed.ack_id or sub.ack_id,
                "process_status_code": "03",
                "fail_reason_code": parsed.fail_reason_status_code or False,
                "state": "failed",
                "last_polled_at": now,
                "completed_at": now,
                "last_error": fail_msg,
            })
            return

        doc_by_uid = {d.eis_unique_id: d for d in docs}
        success_cnt = 0
        fail_cnt = 0
        for item in parsed.processed_documents:
            doc = doc_by_uid.get(item.invoice_uid)
            if not doc:
                continue
            if item.result_status_code == "SUC001":
                success_cnt += 1
                doc.write({
                    "state": "accepted",
                    "bir_result_code": "SUC001",
                    "bir_result_message": "Accepted by BIR EIS (callback).",
                })
            else:
                fail_cnt += 1
                doc.write({
                    "state": "rejected",
                    "bir_result_code": item.result_status_code,
                    "bir_result_message": format_bir_error(item.result_status_code, item.description),
                })

        final_state = "done" if (fail_cnt == 0 and success_cnt > 0) else ("partial" if success_cnt > 0 else "failed")
        sub.write({
            "ack_id": parsed.ack_id or sub.ack_id,
            "process_status_code": "01",
            "state": final_state,
            "total_count": parsed.total_count or len(docs),
            "success_count": success_cnt,
            "fail_count": fail_cnt,
            "last_polled_at": now,
            "completed_at": now,
            "needs_inquiry_before_retry": False,
            "last_error": False,
        })

    @staticmethod
    def _json_response(status_code: int, status_flag: str, data=None, error_code="", error_msg=""):
        payload = {"status": status_flag}
        if status_flag == "1":
            payload["data"] = data or {}
        else:
            payload["errorDetails"] = {"errorCode": error_code, "errorMessage": error_msg}
        return Response(
            json.dumps(payload),
            status=status_code,
            content_type="application/json; charset=utf-8",
        )
