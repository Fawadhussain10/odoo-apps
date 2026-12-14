from odoo import api, fields, models


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    is_foodpanda_order = fields.Boolean('Foodpanda Order', readonly=True, copy=False, index=True)
    foodpanda_order_id = fields.Many2one('foodpanda.order', string='Foodpanda Live Order',
                                         readonly=True, copy=False,
                                         groups='foodpanda_integration.group_foodpanda_user')


class AccountMove(models.Model):
    _inherit = 'account.move'

    is_foodpanda_order = fields.Boolean(
        'Foodpanda Order', compute='_compute_is_foodpanda_order', store=True, index=True)

    @api.depends('line_ids.sale_line_ids.order_id.is_foodpanda_order')
    def _compute_is_foodpanda_order(self):
        for move in self:
            move.is_foodpanda_order = any(
                move.line_ids.sale_line_ids.order_id.mapped('is_foodpanda_order'))
