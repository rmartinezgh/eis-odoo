# Part of ph_eis. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class PhEisJsonPreviewWizard(models.TransientModel):
    _name = "ph.eis.json.preview.wizard"
    _description = "BIR EIS JSON Preview"

    move_id = fields.Many2one("account.move", string="Invoice", readonly=True)
    preview_json = fields.Text(string="BIR EIS JSON Payload", readonly=True)
