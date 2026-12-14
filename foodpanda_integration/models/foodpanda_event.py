from odoo import fields, models


class FoodpandaEvent(models.Model):
    _name = 'foodpanda.event'
    _description = 'Foodpanda Activity'
    _order = 'id desc'

    company_id = fields.Many2one('res.company', required=True, index=True,
                                 default=lambda self: self.env.company)
    order_id = fields.Many2one('foodpanda.order', ondelete='set null', index=True)
    direction = fields.Selection([('in', 'Foodpanda → Odoo'), ('out', 'Odoo → Foodpanda')],
                                 required=True)
    action = fields.Char(required=True)
    ok = fields.Boolean(default=True)
    simulated = fields.Boolean(help='Sandbox without API details: the call was only recorded.')
    payload = fields.Text()
    error = fields.Text()
