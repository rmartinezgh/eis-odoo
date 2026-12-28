# Part of ph_eis_discount. See LICENSE file for full copyright and licensing details.

import json
from datetime import date

from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.l10n_ph.tests.common import TestPhCommon


@tagged("post_install_l10n", "post_install", "-at_install")
class TestPhEisDiscount(TestPhCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data["company"]
        cls.company.write({
            "vat": "123-456-789-000",
            "street": "123 Ayala Avenue",
            "city": "Makati City",
            "eis_mode": "generate",
            "eis_seller_type": "0",
            "eis_pti_number": "PTI-2026-00001",
            "eis_pti_date": date(2026, 7, 1),
            "eis_ptu_number": "AC_001_012026_000001",
            "eis_cert_number": "20111111",
        })
        ChartTemplate = cls.env["account.chart.template"].with_company(cls.company)
        cls.tax_sale_12 = ChartTemplate.ref("l10n_ph_tax_sale_12")
        cls.fpos_sc_pwd = ChartTemplate.ref("l10n_ph_fiscal_position_discount_privileges")
        cls.disc_account = cls.company_data["default_account_revenue"].copy({"name": "SC/PWD Discount"})

        cls.sc_priv = cls.env["l10n_ph.discount.privilege"].sudo().create({
            "name": "Senior Citizen 20%",
            "discount_type": "sc",
            "discount_amount": 0.2,
            "fiscal_position_id": cls.fpos_sc_pwd.id,
            "account_id": cls.disc_account.id,
        })
        cls.pwd_priv = cls.env["l10n_ph.discount.privilege"].sudo().create({
            "name": "PWD 20%",
            "discount_type": "pwd",
            "discount_amount": 0.2,
            "fiscal_position_id": cls.fpos_sc_pwd.id,
            "account_id": cls.disc_account.id,
        })
        cls.buyer = cls.env["res.partner"].create({
            "name": "Juan dela Cruz",
            "country_id": cls.env.ref("base.ph").id,
        })
        cls.product = cls.env["product.product"].create({"name": "Medicine Pack", "list_price": 1000.0})

    def _test_privilege_invoice(self, privilege, expected_field):
        move = self.env["account.move"].create({
            "move_type": "out_invoice",
            "partner_id": self.buyer.id,
            "invoice_date": date(2026, 8, 1),
            "invoice_line_ids": [
                Command.create({
                    "product_id": self.product.id,
                    "name": "Medicine Pack",
                    "quantity": 1.0,
                    "price_unit": 1000.0,
                    "tax_ids": [Command.set([self.tax_sale_12.id])],
                }),
            ],
        })
        wizard = self.env["l10n_ph.discount.privilege.wizard"].with_context(
            active_model="account.move", active_id=move.id
        ).create({"discount_privilege_id": privilege.id})
        wizard.action_apply_privilege()
        move.action_post()

        docs = move.action_eis_validate()
        self.assertEqual(len(docs), 1)
        payload = json.loads(docs[0].payload_json)
        self.assertEqual(payload["TransClass"], "03")  # SC/PWD mapped to VAT-exempt
        self.assertEqual(payload["ItemList"][0]["SalesAmt"], 1000.0)
        self.assertEqual(payload["ItemList"][0]["RegDscntAmt"], 0.0)
        self.assertEqual(payload["ItemList"][0]["NetSales"], 1000.0)
        self.assertEqual(payload["Discount"][expected_field], 200.0)
        self.assertEqual(payload["TotNetSalesAftDisct"], 800.0)
        self.assertEqual(payload["VATAmt"], 0.0)
        self.assertEqual(payload["NetAmtPay"], 800.0)

    def test_sc_and_pwd_discounts_counted_once(self):
        self._test_privilege_invoice(self.sc_priv, "ScAmt")
        self._test_privilege_invoice(self.pwd_priv, "PwdAmt")
