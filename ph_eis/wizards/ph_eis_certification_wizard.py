# Part of ph_eis. See LICENSE file for full copyright and licensing details.

import base64

from odoo import fields, models
from odoo.exceptions import AccessError, UserError

from ..tools.certification_runner import build_certification_evidence_zip, run_sandbox_certification
from ..tools.compat import get_partner_branch_code, parse_ph_tin_and_branch


class PhEisCertificationWizard(models.TransientModel):
    _name = "ph.eis.certification.wizard"
    _description = "BIR EIS Sandbox Certification Test Runner"

    company_id = fields.Many2one(
        "res.company",
        string="Company",
        required=True,
        default=lambda self: self.env.company,
    )
    include_callback = fields.Boolean(
        string="Run 7-Step Suite (Include Callback Verification)",
        default=lambda self: self.env.company.eis_callback_enabled,
        help="Unchecked = 5-step standard polling suite. Checked = 7-step suite including callback HMAC & replay checks.",
    )
    state = fields.Selection(
        selection=[
            ("draft", "Ready"),
            ("passed", "All Steps Passed"),
            ("failed", "Failed"),
        ],
        string="Status",
        default="draft",
        readonly=True,
    )
    step_ids = fields.One2many("ph.eis.certification.step", "wizard_id", string="Certification Steps", readonly=True)
    evidence_attachment_id = fields.Many2one("ir.attachment", string="Evidence Archive", readonly=True)

    def action_test_connection(self):
        self.ensure_one()
        return self.company_id.action_eis_test_connection()

    def action_run_certification(self, client=None):
        """Execute the 5-step or 7-step BIR EIS Sandbox Certification suite and build the evidence ZIP."""
        self.ensure_one()
        if not self.env.user.has_group("ph_eis.group_ph_eis_admin"):
            raise AccessError(self.env._("Only an EIS Administrator can run the Sandbox Certification Suite."))

        company = self.company_id
        if company.eis_mode != "sandbox":
            raise UserError(
                self.env._(
                    "Sandbox Certification Runner can only run when Operating Mode is 'Sandbox' "
                    "(current mode: '%s'). Never send test invoices to Production.",
                    company.eis_mode,
                )
            )

        cert_no = (company.eis_sandbox_cert_number or "").strip()
        if len(cert_no) != 8:
            raise UserError(self.env._("Configure your 8-character Sandbox EIS Cert Number first."))

        tin, branch = parse_ph_tin_and_branch(company.vat, get_partner_branch_code(company.partner_id))
        if len(tin) != 9:
            raise UserError(self.env._("Company must have a valid 9-digit TIN before running certification tests."))

        password = company._eis_get_secret("password", "sandbox")
        app_secret = company._eis_get_secret("app_secret", "sandbox")
        private_key = company._eis_get_secret("private_key", "sandbox")
        if not (company.eis_sandbox_user_id and password and app_secret and private_key and company.eis_sandbox_key_id):
            raise UserError(
                self.env._("Missing Sandbox credentials (User ID, Password, Application Secret, Private Key, or Key-Pair ID).")
            )

        eis_client = client or company._eis_get_client(env_type="sandbox")
        run = run_sandbox_certification(
            eis_client,
            seller_tin=tin,
            seller_branch=branch,
            seller_name=company.eis_registered_name or company.name,
            seller_email=company.email or "",
            seller_address=", ".join(filter(None, [company.street, company.city, company.country_id.name])),
            seller_type=company.eis_seller_type or "0",
            cert_number=cert_no,
            ptu_num=company.eis_ptu_number or "",
            user_id=company.eis_sandbox_user_id,
            password=password,
            app_secret=app_secret,
            private_key_pem=private_key,
            key_id=company.eis_sandbox_key_id,
            include_callback=self.include_callback,
        )

        zip_bytes = build_certification_evidence_zip(run)
        att = self.env["ir.attachment"].create({
            "name": f"BIR_EIS_Certification_Evidence_{cert_no}_{fields.Date.context_today(self)}.zip",
            "type": "binary",
            "datas": base64.b64encode(zip_bytes),
            "mimetype": "application/zip",
        })

        step_vals = [
            (0, 0, {
                "step_no": s.step_no,
                "name": s.name,
                "status": s.status,
                "http_status": s.http_status,
                "duration_ms": s.duration_ms,
                "submit_id": s.submit_id,
                "ack_id": s.ack_id,
                "eis_unique_id": s.eis_unique_id,
                "details": s.details,
            })
            for s in run.steps
        ]

        self.write({
            "state": "passed" if run.overall_passed else "failed",
            "step_ids": [(5, 0, 0)] + step_vals,
            "evidence_attachment_id": att.id,
        })

        if run.overall_passed:
            company.write({
                "eis_last_connection_test_ok": True,
                "eis_last_connection_test_at": fields.Datetime.now(),
            })

        self.env["ph.eis.log"].log_event(
            company,
            "config",
            message=f"Sandbox certification run finished ({'PASSED' if run.overall_passed else 'FAILED'}, {len(run.steps)} steps).",
            record=company,
        )

        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_download_evidence(self):
        self.ensure_one()
        if not self.evidence_attachment_id:
            raise UserError(self.env._("Run the Sandbox Certification Suite first to generate the evidence folder."))
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{self.evidence_attachment_id.id}?download=true",
            "target": "self",
        }


class PhEisCertificationStep(models.TransientModel):
    _name = "ph.eis.certification.step"
    _description = "BIR EIS Sandbox Certification Step Result"
    _order = "step_no asc"

    wizard_id = fields.Many2one("ph.eis.certification.wizard", required=True, ondelete="cascade")
    step_no = fields.Integer(string="#", readonly=True)
    name = fields.Char(string="Certification Step", readonly=True)
    status = fields.Selection([("passed", "Passed"), ("failed", "Failed")], string="Result", readonly=True)
    http_status = fields.Integer(string="HTTP", readonly=True)
    duration_ms = fields.Integer(string="Duration (ms)", readonly=True)
    submit_id = fields.Char(string="Submit ID", readonly=True)
    ack_id = fields.Char(string="Ack ID", readonly=True)
    eis_unique_id = fields.Char(string="EIS Unique ID", readonly=True)
    details = fields.Text(string="Details", readonly=True)
