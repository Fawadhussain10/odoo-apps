import secrets

from odoo import _, api, fields, models

from .foodpanda_api import LIVE_URL, SANDBOX_URL


def _new_key():
    return secrets.token_urlsafe(24)


class ResCompany(models.Model):
    _inherit = 'res.company'

    foodpanda_mode = fields.Selection(
        [('sandbox', 'Sandbox (testing)'), ('live', 'Live')],
        string='Foodpanda Mode', default='sandbox', required=True)
    foodpanda_sandbox_url = fields.Char('Sandbox API URL', default=SANDBOX_URL)
    foodpanda_sandbox_username = fields.Char('Sandbox Username', groups='base.group_system')
    foodpanda_sandbox_password = fields.Char('Sandbox Password', groups='base.group_system')
    foodpanda_live_url = fields.Char(
        'Live API URL', default=LIVE_URL,
        help='Foodpanda production middleware for Asia (Pakistan). Change it only if Foodpanda '
             'gives you another address.')
    foodpanda_live_username = fields.Char('Live Username', groups='base.group_system')
    foodpanda_live_password = fields.Char('Live Password', groups='base.group_system')
    foodpanda_webhook_key = fields.Char(
        'Webhook Key', copy=False, groups='base.group_system')
    foodpanda_webhook_secret = fields.Char(
        'Webhook Password', copy=False, groups='base.group_system')
    foodpanda_partner_id = fields.Many2one(
        'res.partner', string='Foodpanda Customer',
        help='Customer used on Foodpanda sale orders and invoices.')
    foodpanda_customer_contacts = fields.Boolean(
        'Create Customer Contacts', default=True,
        help='Find the Foodpanda customer by phone, or create a contact, and use it on the sale '
             'order, invoice and payment. Off: every order uses the Foodpanda customer.')
    foodpanda_warehouse_id = fields.Many2one(
        'stock.warehouse', string='Foodpanda Warehouse',
        domain="[('company_id', '=', id)]",
        help='Warehouse that delivers Foodpanda orders. Empty = the default warehouse.')
    foodpanda_prep_minutes = fields.Integer('Default Preparation Time (min)', default=20)
    foodpanda_create_payment = fields.Boolean(
        'Create Payment on Dispatch',
        help='When an order is dispatched, register its payment in the journal below and '
             'reconcile it with the invoice.')
    foodpanda_payment_journal_id = fields.Many2one(
        'account.journal', string='Foodpanda Payment Journal',
        domain="[('type', 'in', ('bank', 'cash')), ('company_id', '=', id)]")

    _sql_constraints = [
        ('foodpanda_webhook_key_uniq', 'unique(foodpanda_webhook_key)',
         'The Foodpanda webhook key must be unique.'),
    ]

    def init(self):
        self.env.cr.execute("""UPDATE res_company SET foodpanda_live_url = %s
                               WHERE foodpanda_live_url IS NULL OR foodpanda_live_url = ''""",
                            (LIVE_URL,))
        # Every company gets its own random webhook key and password.
        self.env.cr.execute("""SELECT id FROM res_company
                               WHERE foodpanda_webhook_key IS NULL
                                  OR foodpanda_webhook_secret IS NULL""")
        for (company_id,) in self.env.cr.fetchall():
            self.env.cr.execute("""UPDATE res_company
                                   SET foodpanda_webhook_key = COALESCE(foodpanda_webhook_key, %s),
                                       foodpanda_webhook_secret = COALESCE(foodpanda_webhook_secret, %s)
                                   WHERE id = %s""", (_new_key(), _new_key(), company_id))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.setdefault('foodpanda_webhook_key', _new_key())
            vals.setdefault('foodpanda_webhook_secret', _new_key())
        return super().create(vals_list)

    def _foodpanda_partner(self):
        self.ensure_one()
        return self.foodpanda_partner_id or self.env.ref(
            'foodpanda_integration.partner_foodpanda', raise_if_not_found=False)

    def _foodpanda_webhook_base(self):
        self.ensure_one()
        base = self.env['ir.config_parameter'].sudo().get_param('web.base.url', '').rstrip('/')
        return f'{base}/foodpanda/plugin/{self.sudo().foodpanda_webhook_key}'

    def _foodpanda_rotate_secret(self):
        self.sudo().foodpanda_webhook_secret = _new_key()
