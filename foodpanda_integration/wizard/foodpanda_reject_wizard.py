from odoo import fields, models

from ..models.foodpanda_api import REJECT_REASONS


class FoodpandaRejectWizard(models.TransientModel):
    _name = 'foodpanda.reject.wizard'
    _description = 'Reject Foodpanda Order'

    order_id = fields.Many2one('foodpanda.order', required=True)
    reason = fields.Selection(REJECT_REASONS, required=True, default='TOO_BUSY')
    message = fields.Char()

    def action_reject(self):
        self.order_id.action_reject(self.reason, self.message)
        return {'type': 'ir.actions.act_window_close'}
