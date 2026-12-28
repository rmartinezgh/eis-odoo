# Part of ph_eis. See LICENSE file for full copyright and licensing details.

import re

from odoo import api, fields, models
from odoo.exceptions import UserError

# Defensive scrubber to ensure secrets/tokens/keys never enter ph.eis.log
_SECRET_PATTERNS = [
    re.compile(r"Bearer\s+[A-Za-z0-9+/=._-]+", re.IGNORECASE),
    re.compile(r"-----BEGIN [A-Z ]+PRIVATE KEY-----.*?-----END [A-Z ]+PRIVATE KEY-----", re.DOTALL),
    re.compile(r'("(?:password|authKey|sessionKey|authToken|privateKey|secretKey|applicationSecret)"\s*:\s*")[^"]*(")', re.IGNORECASE),
]


def sanitize_log_message(message: str | None) -> str:
    if not message:
        return ""
    text = str(message)
    text = _SECRET_PATTERNS[0].sub("Bearer [REDACTED]", text)
    text = _SECRET_PATTERNS[1].sub("[REDACTED PRIVATE KEY]", text)
    text = _SECRET_PATTERNS[2].sub(r"\1[REDACTED]\2", text)
    return text[:2000]


class PhEisLog(models.Model):
    _name = "ph.eis.log"
    _description = "BIR EIS Audit Log"
    _order = "create_date desc, id desc"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", string="Company", required=True, index=True, readonly=True)
    user_id = fields.Many2one(
        "res.users",
        string="User",
        required=True,
        default=lambda self: self.env.user,
        readonly=True,
    )
    action = fields.Selection(
        selection=[
            ("validate", "Validate"),
            ("generate", "Generate JSON"),
            ("sign", "Sign JWS"),
            ("auth", "Authenticate"),
            ("submit", "Submit Batch"),
            ("poll", "Poll Result"),
            ("callback", "Callback Received"),
            ("config", "Configuration Change"),
            ("error", "Error"),
        ],
        string="Action",
        required=True,
        readonly=True,
        index=True,
    )
    api_name = fields.Char(string="API Name", readonly=True)
    http_status = fields.Integer(string="HTTP Status", readonly=True)
    duration_ms = fields.Integer(string="Duration (ms)", readonly=True)
    error_code = fields.Char(string="Error Code", readonly=True, index=True)
    message = fields.Text(string="Message", readonly=True)
    res_model = fields.Char(string="Related Model", readonly=True, index=True)
    res_id = fields.Integer(string="Related Record ID", readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        cleaned = []
        for vals in vals_list:
            v = dict(vals)
            if "message" in v:
                v["message"] = sanitize_log_message(v["message"])
            cleaned.append(v)
        return super().create(cleaned)

    def write(self, vals):
        raise UserError(self.env._("BIR EIS audit logs are append-only and cannot be modified."))

    def unlink(self):
        raise UserError(self.env._("BIR EIS audit logs are append-only and cannot be deleted."))

    @api.model
    def log_event(
        self,
        company,
        action: str,
        message: str = "",
        api_name: str = "",
        http_status: int = 0,
        duration_ms: int = 0,
        error_code: str = "",
        record=None,
    ):
        """Append a sanitized audit event. Never logs secrets, keys, tokens, HMAC, or full payloads."""
        # sudo(): audit log creation must always succeed regardless of caller's write rules
        return self.sudo().create({
            "company_id": company.id,
            "user_id": self.env.user.id,
            "action": action,
            "api_name": api_name or False,
            "http_status": http_status or 0,
            "duration_ms": duration_ms or 0,
            "error_code": error_code or False,
            "message": sanitize_log_message(message),
            "res_model": record._name if record else False,
            "res_id": record.id if record else False,
        })
