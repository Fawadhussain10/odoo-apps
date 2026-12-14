from odoo import _, fields, models
from odoo.exceptions import UserError


class FoodpandaTestOrderWizard(models.TransientModel):
    _name = 'foodpanda.test.order.wizard'
    _description = 'Foodpanda Sandbox Test Order'

    customer_name = fields.Char(default='Test')
    line_ids = fields.One2many('foodpanda.test.order.wizard.line', 'wizard_id')

    def action_create(self):
        lines = [(l.product_id, l.quantity) for l in self.line_ids if l.product_id]
        for product, _qty in lines:
            if not product.default_code:
                raise UserError(_('%s has no Internal Reference (the Foodpanda item code).',
                                  product.display_name))
        order_id = self.env['foodpanda.order'].simulate_test_order(
            lines or None, self.customer_name)
        return {
            'type': 'ir.actions.act_window', 'res_model': 'foodpanda.order',
            'res_id': order_id, 'view_mode': 'form', 'target': 'current',
        }


class FoodpandaTestOrderWizardLine(models.TransientModel):
    _name = 'foodpanda.test.order.wizard.line'
    _description = 'Foodpanda Sandbox Test Order Line'

    wizard_id = fields.Many2one('foodpanda.test.order.wizard', required=True, ondelete='cascade')
    product_id = fields.Many2one('product.product', required=True,
                                 domain=[('sale_ok', '=', True), ('default_code', '!=', False)])
    quantity = fields.Integer(default=1, required=True)
