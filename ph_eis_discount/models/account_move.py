# Part of ph_eis_discount. See LICENSE file for full copyright and licensing details.

from odoo import models

from odoo.addons.ph_eis.tools.json_builder import ZERO, q2


class AccountMove(models.Model):
    _inherit = "account.move"

    def _eis_extract_line_values(self, line, sign, rate_to_php):
        """Map l10n_ph_invoice SC/PWD/special privileges so each discount is counted once.

        Annex B places Senior Citizen (ScAmt) and PWD (PwdAmt) discounts at document level only,
        while Odoo l10n_ph_invoice applies them per line. For SC/PWD lines, we report SalesAmt
        and NetSales before the privilege discount and place the privilege discount in sc_amt /
        pwd_amt (document-level Discount.ScAmt / Discount.PwdAmt).
        """
        vals = super()._eis_extract_line_values(line, sign, rate_to_php)
        priv = line.l10n_ph_discount_privilege_id
        if not priv:
            return vals

        # super() put (gross_excl_php - net_excl_php) into reg_dscnt_amt.
        # Move it cleanly to the appropriate privilege bucket so it is never double-counted.
        priv_discount_php = q2(vals["reg_dscnt_amt"])
        vals["reg_dscnt_amt"] = ZERO

        if priv.discount_type == "sc":
            vals["sc_amt"] = priv_discount_php
        elif priv.discount_type == "pwd":
            vals["pwd_amt"] = priv_discount_php
        else:
            # 'special' privilege -> line-level SpeDscntAmt
            vals["spe_dscnt_amt"] = priv_discount_php

        return vals
