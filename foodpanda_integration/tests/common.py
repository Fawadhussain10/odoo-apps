from datetime import timedelta

from odoo import fields
from odoo.tests.common import TransactionCase


def order_payload(token='tok-1', code='FP-1001', products=None, **extra):
    now = fields.Datetime.now()
    data = {
        'token': token,
        'code': code,
        'shortCode': '101',
        'createdAt': '2026-12-14T10:00:00Z',
        'expiryDate': (now + timedelta(minutes=10)).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'expeditionType': 'delivery',
        'customer': {'firstName': 'Ali', 'lastName': 'Khan', 'mobilePhone': '+923001112233'},
        'comments': {'customerComment': 'Ring the bell'},
        'payment': {'type': 'paid'},
        'price': {'grandTotal': 1300},
        'products': products or [
            {'remoteCode': 'BURGER', 'name': 'Zinger Burger', 'quantity': 2, 'unitPrice': 500,
             'selectedToppings': [
                 {'remoteCode': 'CHEESE', 'name': 'Cheese', 'price': 50, 'quantity': 1},
                 {'remoteCode': None, 'name': 'Extra sauce', 'price': 20, 'quantity': 1},
             ]},
            {'remoteCode': 'COLA', 'name': 'Cola', 'quantity': 1, 'unitPrice': 160},
        ],
    }
    data.update(extra)
    return data


class FoodpandaCase(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        Product = cls.env['product.product']
        common = {'type': 'consu', 'is_storable': True, 'sale_ok': True, 'taxes_id': [(6, 0, [])],
                  'invoice_policy': 'order'}
        cls.burger = Product.create(dict(common, name='Zinger Burger', default_code='BURGER',
                                          list_price=500))
        cls.cheese = Product.create(dict(common, name='Cheese', default_code='CHEESE',
                                          list_price=50))
        cls.cola = Product.create(dict(common, name='Cola', default_code='COLA', list_price=160))
        cls.bank = cls.env['account.journal'].search(
            [('type', '=', 'bank'), ('company_id', '=', cls.company.id)], limit=1)
        cls.company.write({'foodpanda_mode': 'sandbox', 'foodpanda_sandbox_username': False,
                           'foodpanda_sandbox_password': False,
                           'foodpanda_create_payment': False})
        cls.Order = cls.env['foodpanda.order']

    def receive(self, **kw):
        return self.Order._receive_order(self.company, 'vendor-1', order_payload(**kw))
