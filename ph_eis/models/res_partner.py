# Part of ph_eis. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    eis_trade_name = fields.Char(
        string="BIR Trade / Business Name",
        help="Registered business/trade name for BIR EIS BuyerInfo.BusinessNm. "
        "If blank, Registered Name is used.",
    )
