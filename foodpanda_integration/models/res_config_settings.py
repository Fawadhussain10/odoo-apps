from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .foodpanda_api import FoodpandaClient


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    foodpanda_mode = fields.Selection(related='company_id.foodpanda_mode', readonly=False)
    foodpanda_sandbox_url = fields.Char(related='company_id.foodpanda_sandbox_url', readonly=False)
    foodpanda_sandbox_username = fields.Char(
        related='company_id.foodpanda_sandbox_username', readonly=False)
    foodpanda_sandbox_password = fields.Char(
        related='company_id.foodpanda_sandbox_password', readonly=False)
    foodpanda_live_url = fields.Char(related='company_id.foodpanda_live_url', readonly=False)
    foodpanda_live_username = fields.Char(
        related='company_id.foodpanda_live_username', readonly=False)
    foodpanda_live_password = fields.Char(
        related='company_id.foodpanda_live_password', readonly=False)
    foodpanda_partner_id = fields.Many2one(
        related='company_id.foodpanda_partner_id', readonly=False)
    foodpanda_customer_contacts = fields.Boolean(
        related='company_id.foodpanda_customer_contacts', readonly=False)
    foodpanda_warehouse_id = fields.Many2one(
        related='company_id.foodpanda_warehouse_id', readonly=False)
    foodpanda_prep_minutes = fields.Integer(
        related='company_id.foodpanda_prep_minutes', readonly=False)
    foodpanda_create_payment = fields.Boolean(
        related='company_id.foodpanda_create_payment', readonly=False)
    foodpanda_payment_journal_id = fields.Many2one(
        related='company_id.foodpanda_payment_journal_id', readonly=False)
    foodpanda_webhook_url = fields.Char(compute='_compute_foodpanda_webhook')
    foodpanda_webhook_username = fields.Char(compute='_compute_foodpanda_webhook')
    foodpanda_webhook_password = fields.Char(compute='_compute_foodpanda_webhook')

    @api.depends('company_id')
    def _compute_foodpanda_webhook(self):
        for rec in self:
            company = rec.company_id.sudo()
            rec.foodpanda_webhook_url = company._foodpanda_webhook_base()
            rec.foodpanda_webhook_username = 'foodpanda'
            rec.foodpanda_webhook_password = company.foodpanda_webhook_secret

    @api.constrains('foodpanda_create_payment', 'foodpanda_payment_journal_id')
    def _check_foodpanda_payment_journal(self):
        # Checked on the settings form, where both values are present together (the company
        # receives related fields one by one on save).
        for rec in self:
            if rec.foodpanda_create_payment and not rec.foodpanda_payment_journal_id:
                raise ValidationError(_(
                    'Choose the Foodpanda payment journal (bank or cash) or switch off '
                    '"Create Payment on Dispatch".'))

    @api.onchange('foodpanda_create_payment')
    def _onchange_foodpanda_create_payment(self):
        if not self.foodpanda_create_payment:
            self.foodpanda_payment_journal_id = False

    def action_foodpanda_test_connection(self):
        self.execute()
        message = FoodpandaClient(self.company_id.sudo()).test_connection()
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': _('Foodpanda'), 'message': message, 'type': 'success',
                       'sticky': False},
        }

    def action_foodpanda_rotate_secret(self):
        self.execute()
        self.company_id._foodpanda_rotate_secret()
        return {'type': 'ir.actions.client', 'tag': 'reload'}
