# Part of ph_eis. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    eis_mode = fields.Selection(related="company_id.eis_mode", readonly=False)
    eis_seller_type = fields.Selection(related="company_id.eis_seller_type", readonly=False)
    eis_registered_name = fields.Char(related="company_id.eis_registered_name", readonly=False)
    eis_trade_name = fields.Char(related="company_id.eis_trade_name", readonly=False)

    eis_pti_number = fields.Char(related="company_id.eis_pti_number", readonly=False)
    eis_pti_date = fields.Date(related="company_id.eis_pti_date", readonly=False)
    eis_ptu_number = fields.Char(related="company_id.eis_ptu_number", readonly=False)
    eis_cert_number = fields.Char(related="company_id.eis_cert_number", readonly=False)
    eis_cert_date = fields.Date(related="company_id.eis_cert_date", readonly=False)
    eis_ptt_number = fields.Char(related="company_id.eis_ptt_number", readonly=False)
    eis_ptt_date = fields.Date(related="company_id.eis_ptt_date", readonly=False)

    eis_sandbox_cert_number = fields.Char(related="company_id.eis_sandbox_cert_number", readonly=False)
    eis_sandbox_app_id = fields.Char(related="company_id.eis_sandbox_app_id", readonly=False)
    eis_sandbox_user_id = fields.Char(related="company_id.eis_sandbox_user_id", readonly=False)
    eis_sandbox_key_id = fields.Char(related="company_id.eis_sandbox_key_id", readonly=False)
    eis_sandbox_host = fields.Char(related="company_id.eis_sandbox_host", readonly=False)

    eis_prod_app_id = fields.Char(related="company_id.eis_prod_app_id", readonly=False)
    eis_prod_user_id = fields.Char(related="company_id.eis_prod_user_id", readonly=False)
    eis_prod_key_id = fields.Char(related="company_id.eis_prod_key_id", readonly=False)
    eis_prod_host = fields.Char(related="company_id.eis_prod_host", readonly=False)

    eis_path_auth = fields.Char(related="company_id.eis_path_auth", readonly=False)
    eis_path_invoices = fields.Char(related="company_id.eis_path_invoices", readonly=False)
    eis_path_result = fields.Char(related="company_id.eis_path_result", readonly=False)
    eis_bir_public_key = fields.Text(related="company_id.eis_bir_public_key", readonly=False)

    eis_secret_backend = fields.Selection(related="company_id.eis_secret_backend", readonly=False)
    eis_timeout_seconds = fields.Integer(related="company_id.eis_timeout_seconds", readonly=False)
    eis_batch_size = fields.Integer(related="company_id.eis_batch_size", readonly=False)
    eis_transmission_sla_days = fields.Integer(related="company_id.eis_transmission_sla_days", readonly=False)
    eis_deduct_withhold_bus_pt = fields.Boolean(related="company_id.eis_deduct_withhold_bus_pt", readonly=False)
    eis_allow_rbe_vat = fields.Boolean(related="company_id.eis_allow_rbe_vat", readonly=False)
    eis_callback_enabled = fields.Boolean(related="company_id.eis_callback_enabled", readonly=False)
    eis_fixed_ip_confirmed = fields.Boolean(related="company_id.eis_fixed_ip_confirmed", readonly=False)
    eis_prod_confirm = fields.Boolean(related="company_id.eis_prod_confirm", readonly=False)

    # Read-only status indicators (never display saved secrets)
    eis_sandbox_secrets_status = fields.Char(compute="_compute_eis_secrets_status")
    eis_prod_secrets_status = fields.Char(compute="_compute_eis_secrets_status")

    @api.depends("company_id", "eis_secret_backend")
    def _compute_eis_secrets_status(self):
        for rec in self:
            comp = rec.company_id
            if comp._eis_has_credentials("sandbox"):
                ts = comp.eis_sandbox_secrets_updated_at
                rec.eis_sandbox_secrets_status = (
                    self.env._("Configured (updated %s)", ts) if ts else self.env._("Configured")
                )
            else:
                rec.eis_sandbox_secrets_status = self.env._("Not Configured")

            if comp._eis_has_credentials("production"):
                ts = comp.eis_prod_secrets_updated_at
                rec.eis_prod_secrets_status = (
                    self.env._("Configured (updated %s)", ts) if ts else self.env._("Configured")
                )
            else:
                rec.eis_prod_secrets_status = self.env._("Not Configured")
