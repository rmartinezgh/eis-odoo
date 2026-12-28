# Part of ph_eis. See LICENSE file for full copyright and licensing details.

from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models

from ..tools.compat import parse_ph_tin_and_branch


class PhEisDashboard(models.TransientModel):
    _name = "ph.eis.dashboard"
    _description = "BIR EIS Dashboard & Setup Checklist"

    company_id = fields.Many2one(
        "res.company",
        string="Company",
        required=True,
        default=lambda self: self.env.company,
    )
    eis_mode = fields.Selection(related="company_id.eis_mode", readonly=True)

    # --- Dashboard Counters ---
    pending_count = fields.Integer(string="Pending / In Progress", compute="_compute_metrics")
    accepted_count = fields.Integer(string="Accepted by BIR", compute="_compute_metrics")
    rejected_count = fields.Integer(string="Rejected / Error", compute="_compute_metrics")
    overdue_count = fields.Integer(string="Overdue (Past SLA)", compute="_compute_metrics")
    sla_days = fields.Integer(related="company_id.eis_transmission_sla_days", readonly=True)

    last_connection_ok = fields.Boolean(related="company_id.eis_last_connection_test_ok", readonly=True)
    last_connection_at = fields.Datetime(related="company_id.eis_last_connection_test_at", readonly=True)

    # --- RMC 98-2026: 6-Month EIS Certification Countdown from PTI Date ---
    cert_deadline = fields.Date(string="EIS Certification Due Date", compute="_compute_metrics")
    cert_days_left = fields.Integer(string="Days Left for EIS Certification", compute="_compute_metrics")
    cert_warning = fields.Char(string="Certification Status", compute="_compute_metrics")

    # --- 9-Step Setup Checklist (Green / Red) ---
    chk_tin_branch = fields.Boolean(string="1. Company 9-digit TIN & Branch Code", compute="_compute_checklist")
    chk_seller_type = fields.Boolean(string="2. Seller Type Configured", compute="_compute_checklist")
    chk_tax_mapping = fields.Boolean(string="3. Tax Group Mappings Configured", compute="_compute_checklist")
    chk_pti = fields.Boolean(string="4. Permit to Issue (PTI) Number & Date", compute="_compute_checklist")
    chk_eis_cert = fields.Boolean(string="5. EIS Cert Number (8 chars)", compute="_compute_checklist")
    chk_credentials = fields.Boolean(string="6. API Credentials & Private Key Configured", compute="_compute_checklist")
    chk_connection_test = fields.Boolean(string="7. Connection Test Passed", compute="_compute_checklist")
    chk_ptt = fields.Boolean(string="8. Permit to Transmit (PTT) Number & Date", compute="_compute_checklist")
    chk_fixed_ip = fields.Boolean(string="9. Fixed Public IP Whitelisted with BIR", compute="_compute_checklist")

    @api.depends("company_id")
    def _compute_metrics(self):
        Doc = self.env["ph.eis.document"]
        today = fields.Date.context_today(self)
        for rec in self:
            company = rec.company_id
            base_dom = [("company_id", "=", company.id), ("replacement_document_id", "=", False)]
            rec.pending_count = Doc.search_count(base_dom + [("state", "in", ("draft", "validated", "signed", "queued", "submitted", "processing"))])
            rec.accepted_count = Doc.search_count(base_dom + [("state", "=", "accepted")])
            rec.rejected_count = Doc.search_count(base_dom + [("state", "in", ("rejected", "error"))])

            sla = max(1, company.eis_transmission_sla_days or 3)
            cutoff = today - timedelta(days=sla)
            rec.overdue_count = Doc.search_count(base_dom + [
                ("state", "in", ("draft", "validated", "signed", "queued", "error")),
                ("issue_date", "<", cutoff),
            ])

            if company.eis_cert_number and company.eis_cert_date:
                rec.cert_deadline = False
                rec.cert_days_left = 0
                rec.cert_warning = self.env._("EIS Certified on %s", company.eis_cert_date)
            elif company.eis_pti_date:
                deadline = company.eis_pti_date + relativedelta(months=6)
                days_left = (deadline - today).days
                rec.cert_deadline = deadline
                rec.cert_days_left = days_left
                if days_left < 0:
                    rec.cert_warning = self.env._("OVERDUE by %d day(s) (6 months from PTI date).", abs(days_left))
                elif days_left <= 30:
                    rec.cert_warning = self.env._("URGENT: %d day(s) left to complete BIR EIS Certification.", days_left)
                else:
                    rec.cert_warning = self.env._("%d day(s) remaining for BIR EIS Certification.", days_left)
            else:
                rec.cert_deadline = False
                rec.cert_days_left = 0
                rec.cert_warning = self.env._("Enter your Permit to Issue (PTI) Date to start the 6-month countdown.")

    @api.depends("company_id")
    def _compute_checklist(self):
        TaxMap = self.env["ph.eis.tax.mapping"]
        for rec in self:
            c = rec.company_id
            tin, branch = parse_ph_tin_and_branch(c.vat)
            rec.chk_tin_branch = len(tin) == 9 and len(branch) == 5
            rec.chk_seller_type = bool(c.eis_seller_type)
            rec.chk_tax_mapping = TaxMap.search_count([("company_id", "=", c.id)]) > 0
            rec.chk_pti = bool(c.eis_pti_number and c.eis_pti_date)
            rec.chk_eis_cert = len(c._eis_get_active_cert_number()) == 8
            rec.chk_credentials = c._eis_has_credentials(c._eis_get_active_env_type())
            rec.chk_connection_test = bool(c.eis_last_connection_test_ok)
            rec.chk_ptt = bool(c.eis_ptt_number and c.eis_ptt_date)
            rec.chk_fixed_ip = bool(c.eis_fixed_ip_confirmed)

    def action_open_pending(self):
        self.ensure_one()
        return {
            "name": self.env._("Pending EIS Documents"),
            "type": "ir.actions.act_window",
            "res_model": "ph.eis.document",
            "view_mode": "list,form",
            "domain": [
                ("company_id", "=", self.company_id.id),
                ("replacement_document_id", "=", False),
                ("state", "in", ("draft", "validated", "signed", "queued", "submitted", "processing")),
            ],
        }

    def action_open_rejected(self):
        self.ensure_one()
        return {
            "name": self.env._("Rejected / Error EIS Documents"),
            "type": "ir.actions.act_window",
            "res_model": "ph.eis.document",
            "view_mode": "list,form",
            "domain": [
                ("company_id", "=", self.company_id.id),
                ("replacement_document_id", "=", False),
                ("state", "in", ("rejected", "error")),
            ],
        }

    def action_test_connection(self):
        self.ensure_one()
        return self.company_id.action_eis_test_connection()
