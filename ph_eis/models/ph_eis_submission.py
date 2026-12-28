# Part of ph_eis. See LICENSE file for full copyright and licensing details.

from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import UserError

from ..tools.compat import get_manila_now
from ..tools.crypto import generate_submit_id
from ..tools.eis_client import EisApiError, EisClient, EisNetworkError, MAX_BATCH_SIZE
from ..tools.error_catalog import format_bir_error

MAX_RETRY_ATTEMPTS = 5


class PhEisSubmission(models.Model):
    _name = "ph.eis.submission"
    _description = "BIR EIS Batch Submission"
    _order = "create_date desc, id desc"
    _rec_name = "submit_id"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", string="Company", required=True, index=True)
    submit_id = fields.Char(string="Submit ID", required=True, copy=False, index=True)
    ack_id = fields.Char(string="BIR Acknowledgment ID", copy=False, index=True)
    environment = fields.Selection(
        selection=[
            ("sandbox", "Sandbox"),
            ("production", "Production"),
        ],
        string="Environment",
        required=True,
    )
    state = fields.Selection(
        selection=[
            ("draft", "Draft"),
            ("sending", "Sending"),
            ("submitted", "Submitted"),
            ("processing", "Processing"),
            ("done", "Completed"),
            ("partial", "Partially Accepted"),
            ("failed", "Failed"),
            ("error", "Technical Error"),
        ],
        string="State",
        default="draft",
        required=True,
        index=True,
    )
    document_ids = fields.One2many("ph.eis.document", "submission_id", string="EIS Documents")

    submitted_at = fields.Datetime(string="Submitted At", readonly=True)
    last_polled_at = fields.Datetime(string="Last Polled At", readonly=True)
    completed_at = fields.Datetime(string="Completed At", readonly=True)
    attempt_count = fields.Integer(string="Attempts", default=0, readonly=True)
    next_retry_at = fields.Datetime(string="Next Retry At", readonly=True)
    needs_inquiry_before_retry = fields.Boolean(
        string="Needs Inquiry Before Retry",
        default=False,
        readonly=True,
        copy=False,
        help="Set when a network failure occurs during send; the system will query the existing submitId before ever resending.",
    )

    process_status_code = fields.Selection(
        selection=[
            ("01", "01 - Processing Completed"),
            ("02", "02 - In Processing"),
            ("03", "03 - Unable to Process"),
        ],
        string="BIR Process Status",
        readonly=True,
    )
    fail_reason_code = fields.Char(string="BIR Fail Reason Code", readonly=True)
    total_count = fields.Integer(string="Total Count", readonly=True)
    success_count = fields.Integer(string="Success Count", readonly=True)
    fail_count = fields.Integer(string="Fail Count", readonly=True)
    last_error = fields.Text(string="Last Error", readonly=True)

    _uniq_submit_id = models.Constraint(
        "unique(submit_id)",
        "Submit ID must be unique.",
    )

    # -------------------------------------------------------------------------
    # Helpers
    # -------------------------------------------------------------------------

    def _safe_commit(self):
        """Commit transaction state before network calls (skipped inside Odoo test savepoints)."""
        if not self.env.registry.in_test_mode():
            self.env.cr.commit()

    def _compute_next_retry_at(self, attempt_count: int) -> fields.Datetime:
        delay_seconds = min(60 * (2 ** max(0, attempt_count - 1)), 3600)
        return fields.Datetime.now() + timedelta(seconds=delay_seconds)

    # -------------------------------------------------------------------------
    # Batch Creation (1..100 documents per submission)
    # -------------------------------------------------------------------------

    @api.model
    def create_batch_submissions(self, company, documents):
        """Group signed documents into BIR batch submissions of at most min(eis_batch_size, 100)."""
        company.ensure_one()
        if company.eis_mode not in ("sandbox", "production"):
            raise UserError(
                self.env._(
                    "Company '%(name)s' is in '%(mode)s' mode and cannot queue submissions to BIR.",
                    name=company.name,
                    mode=company.eis_mode,
                )
            )
        signed_docs = documents.filtered(lambda d: d.company_id == company and d.state == "signed" and not d.submission_id)
        if not signed_docs:
            return self.browse()

        cert_no = company._eis_get_active_cert_number()
        if len(cert_no) != 8:
            raise UserError(self.env._("An 8-character EIS Cert Number is required to create batch submissions."))

        batch_limit = max(1, min(int(company.eis_batch_size or 50), MAX_BATCH_SIZE))
        env_type = company._eis_get_active_env_type()
        date_str = get_manila_now().strftime("%Y%m%d")

        created = self.browse()
        doc_list = list(signed_docs)
        for i in range(0, len(doc_list), batch_limit):
            chunk = self.env["ph.eis.document"].concat(*doc_list[i : i + batch_limit])
            # sudo(): check submit_id uniqueness across all companies in the database
            submit_id = generate_submit_id(cert_no, date_str)
            while self.sudo().search_count([("submit_id", "=", submit_id)]):
                submit_id = generate_submit_id(cert_no, date_str)

            sub = self.create({
                "company_id": company.id,
                "submit_id": submit_id,
                "environment": env_type,
                "state": "draft",
                "total_count": len(chunk),
            })
            chunk.write({"submission_id": sub.id, "state": "queued"})
            created |= sub
        return created

    # -------------------------------------------------------------------------
    # Send & Recovery Logic
    # -------------------------------------------------------------------------

    def _call_with_token_retry(self, company, env_type: str, client: EisClient, fn):
        """Run an authenticated API call; on E03, refresh token once and retry."""
        auth_token, session_key = company._eis_get_or_refresh_session(
            force_refresh=False, client=client, env_type=env_type
        )
        try:
            return fn(auth_token, session_key)
        except EisApiError as exc:
            if exc.error_code == "E03":
                auth_token, session_key = company._eis_get_or_refresh_session(
                    force_refresh=True, client=client, env_type=env_type
                )
                return fn(auth_token, session_key)
            raise

    def action_send(self, client: EisClient | None = None):
        """Transmit batch submission(s) to BIR EIS with crash-safe commit and lost-connection recovery."""
        Log = self.env["ph.eis.log"]
        for sub in self:
            if sub.state in ("done", "partial", "submitted", "processing"):
                continue

            company = sub.company_id
            eis_client = client or company._eis_get_client(env_type=sub.environment)

            # Lost-connection safety: NEVER resend before inquiring about the existing submitId
            if sub.needs_inquiry_before_retry:
                sub.action_poll_result(client=eis_client)
                if sub.state in ("done", "partial", "processing", "submitted"):
                    continue
                if sub.process_status_code == "03" and sub.fail_reason_code != "FRS001":
                    # BIR rejected or failed the batch for a non-missing reason; do not resend
                    continue

            docs = sub.document_ids.sorted("id")
            if not docs:
                sub.write({"state": "failed", "last_error": "Submission contains no EIS documents."})
                continue

            jws_tokens = [d.jws_token for d in docs if d.jws_token]
            if len(jws_tokens) != len(docs):
                sub.write({"state": "failed", "last_error": "One or more documents in this batch are unsigned."})
                continue

            # Save and commit submit_id + 'sending' state BEFORE making any outbound HTTP call
            new_attempt = sub.attempt_count + 1
            sub.write({
                "state": "sending",
                "attempt_count": new_attempt,
                "next_retry_at": False,
            })
            self._safe_commit()

            try:
                res = sub._call_with_token_retry(
                    company,
                    sub.environment,
                    eis_client,
                    lambda tok, skey: eis_client.send_invoices(sub.submit_id, jws_tokens, tok, skey),
                )
            except EisApiError as exc:
                Log.log_event(
                    company,
                    "submit",
                    message=f"Submit {sub.submit_id} failed ({exc.error_code}): {exc.user_message}",
                    api_name="invoices",
                    http_status=exc.http_status,
                    error_code=exc.error_code,
                    record=sub,
                )
                if exc.error_code == "E14":
                    # Duplicate submitId means BIR already received it -> query result instead
                    sub.write({"needs_inquiry_before_retry": True, "last_error": exc.user_message})
                    sub.action_poll_result(client=eis_client)
                elif exc.retryable and new_attempt < MAX_RETRY_ATTEMPTS:
                    sub.write({
                        "state": "error",
                        "last_error": exc.user_message,
                        "next_retry_at": sub._compute_next_retry_at(new_attempt),
                    })
                else:
                    sub.write({
                        "state": "failed",
                        "last_error": exc.user_message,
                        "next_retry_at": False,
                    })
                    docs.write({"state": "error", "bir_result_code": exc.error_code, "bir_result_message": exc.user_message})
                continue
            except EisNetworkError as exc:
                # Connection dropped after we may have transmitted -> MUST inquire first on retry
                Log.log_event(
                    company,
                    "submit",
                    message=f"Network error during submit {sub.submit_id}: {exc}. Will inquire before any retry.",
                    api_name="invoices",
                    error_code="NET",
                    record=sub,
                )
                next_state = "error" if new_attempt < MAX_RETRY_ATTEMPTS else "failed"
                sub.write({
                    "state": next_state,
                    "needs_inquiry_before_retry": True,
                    "last_error": str(exc),
                    "next_retry_at": sub._compute_next_retry_at(new_attempt) if next_state == "error" else False,
                })
                continue

            sub.write({
                "ack_id": res.ack_id,
                "submitted_at": fields.Datetime.now(),
                "state": "submitted",
                "needs_inquiry_before_retry": False,
                "next_retry_at": False,
                "last_error": False,
            })
            docs.write({"state": "submitted"})
            Log.log_event(
                company,
                "submit",
                message=f"Submitted batch {sub.submit_id} ({len(docs)} doc(s)), ackId={res.ack_id}.",
                api_name="invoices",
                http_status=res.http_status,
                duration_ms=res.duration_ms,
                record=sub,
            )
        return True

    # -------------------------------------------------------------------------
    # Polling / Inquiry Result API
    # -------------------------------------------------------------------------

    def action_poll_result(self, client: EisClient | None = None):
        """Poll BIR Inquiry Result API and update each document individually."""
        Log = self.env["ph.eis.log"]
        for sub in self:
            company = sub.company_id
            eis_client = client or company._eis_get_client(env_type=sub.environment)

            try:
                res = sub._call_with_token_retry(
                    company,
                    sub.environment,
                    eis_client,
                    lambda tok, skey: eis_client.get_invoice_result(sub.submit_id, tok, skey),
                )
            except (EisApiError, EisNetworkError) as exc:
                err_code = exc.error_code if isinstance(exc, EisApiError) else "NET"
                http_status = exc.http_status if isinstance(exc, EisApiError) else 0
                Log.log_event(
                    company,
                    "poll",
                    message=f"Inquiry failed for {sub.submit_id}: {exc}",
                    api_name="invoice_result",
                    http_status=http_status,
                    error_code=err_code,
                    record=sub,
                )
                sub.write({
                    "last_polled_at": fields.Datetime.now(),
                    "last_error": str(exc),
                })
                continue

            now = fields.Datetime.now()
            docs = sub.document_ids
            status_code = res.process_status_code

            if status_code == "02":
                sub.write({
                    "ack_id": res.ack_id or sub.ack_id,
                    "process_status_code": "02",
                    "state": "processing",
                    "last_polled_at": now,
                    "needs_inquiry_before_retry": False,
                    "last_error": False,
                })
                docs.write({"state": "processing"})
                Log.log_event(
                    company,
                    "poll",
                    message=f"Batch {sub.submit_id} is still in processing (02).",
                    api_name="invoice_result",
                    http_status=res.http_status,
                    duration_ms=res.duration_ms,
                    record=sub,
                )
                continue

            if status_code == "03":
                fail_msg = format_bir_error(res.fail_reason_status_code)
                sub.write({
                    "ack_id": res.ack_id or sub.ack_id,
                    "process_status_code": "03",
                    "fail_reason_code": res.fail_reason_status_code or False,
                    "state": "failed",
                    "last_polled_at": now,
                    "completed_at": now,
                    "needs_inquiry_before_retry": False,
                    "last_error": fail_msg,
                })
                if res.fail_reason_status_code != "FRS001":
                    docs.write({
                        "state": "error",
                        "bir_result_code": res.fail_reason_status_code or "03",
                        "bir_result_message": fail_msg,
                    })
                Log.log_event(
                    company,
                    "poll",
                    message=f"Batch {sub.submit_id} unable to process (03 / {res.fail_reason_status_code}): {fail_msg}",
                    api_name="invoice_result",
                    http_status=res.http_status,
                    duration_ms=res.duration_ms,
                    error_code=res.fail_reason_status_code or "03",
                    record=sub,
                )
                continue

            # Status '01': Processing Completed — update each document from its own result code
            doc_by_uid = {d.eis_unique_id: d for d in docs}
            success_cnt = 0
            fail_cnt = 0
            for item in res.processed_documents:
                doc = doc_by_uid.get(item.invoice_uid)
                if not doc:
                    continue
                if item.result_status_code == "SUC001":
                    success_cnt += 1
                    doc.write({
                        "state": "accepted",
                        "bir_result_code": "SUC001",
                        "bir_result_message": "Accepted by BIR EIS.",
                    })
                else:
                    fail_cnt += 1
                    doc.write({
                        "state": "rejected",
                        "bir_result_code": item.result_status_code,
                        "bir_result_message": format_bir_error(item.result_status_code, item.description),
                    })

            total_cnt = res.total_count or len(docs)
            if fail_cnt == 0 and success_cnt > 0:
                final_state = "done"
            elif success_cnt > 0 and fail_cnt > 0:
                final_state = "partial"
            else:
                final_state = "failed"

            sub.write({
                "ack_id": res.ack_id or sub.ack_id,
                "process_status_code": "01",
                "state": final_state,
                "total_count": total_cnt,
                "success_count": success_cnt,
                "fail_count": fail_cnt,
                "last_polled_at": now,
                "completed_at": now,
                "needs_inquiry_before_retry": False,
                "last_error": False,
            })
            Log.log_event(
                company,
                "poll",
                message=f"Batch {sub.submit_id} completed (01): {success_cnt} accepted, {fail_cnt} rejected.",
                api_name="invoice_result",
                http_status=res.http_status,
                duration_ms=res.duration_ms,
                record=sub,
            )
        return True

    # -------------------------------------------------------------------------
    # Scheduled Jobs (Cron)
    # -------------------------------------------------------------------------

    @api.model
    def _cron_process_eis_queue(self):
        """Batch signed EIS documents and send pending/retryable submissions."""
        companies = self.env["res.company"].search([("eis_mode", "in", ("sandbox", "production"))])
        Doc = self.env["ph.eis.document"]
        for company in companies:
            unbatched = Doc.search([
                ("company_id", "=", company.id),
                ("state", "=", "signed"),
                ("submission_id", "=", False),
            ], order="id asc")
            if unbatched:
                self.create_batch_submissions(company, unbatched)

        now = fields.Datetime.now()
        due_submissions = self.search([
            ("company_id", "in", companies.ids),
            "|",
            ("state", "=", "draft"),
            "&",
            ("state", "=", "error"),
            "&",
            ("attempt_count", "<", MAX_RETRY_ATTEMPTS),
            "|",
            ("next_retry_at", "=", False),
            ("next_retry_at", "<=", now),
        ], order="id asc")
        due_submissions.action_send()

    @api.model
    def _cron_poll_eis_results(self):
        """Poll BIR Inquiry Result API for submitted and in-processing batches."""
        companies = self.env["res.company"].search([("eis_mode", "in", ("sandbox", "production"))])
        pending = self.search([
            ("company_id", "in", companies.ids),
            ("state", "in", ("submitted", "processing")),
        ], order="last_polled_at asc, id asc")
        pending.action_poll_result()
