{
    'name': 'Foodpanda Integration',
    'version': '19.0.1.0.0',
    'category': 'Sales/Sales',
    'summary': 'Foodpanda live orders in Odoo: accept or reject, dispatch to the rider, '
               'automatic sale order, delivery, invoice and payment.',
    'description': """
Foodpanda Integration
=====================
* Foodpanda (Delivery Hero POS middleware) sends new orders to Odoo; they appear on a live
  order screen that refreshes by itself, with a sound and a pop-up.
* Accept: Foodpanda is told and a draft sale order (Foodpanda Order = True) is created for
  the customer's own contact (found by phone or created), so it is on the invoice and payment.
* Foodpanda prices include tax: each product's own tax is used, so 118 on Foodpanda is
  100 + 18% in Odoo.
* Reject: choose Foodpanda's reason; Foodpanda is told.
* Dispatch to rider: the sale order is confirmed, its delivery validated, the invoice posted
  and, when switched on in Settings, a payment in the chosen bank/cash journal is created and
  reconciled with the invoice.
* Cancellations from Foodpanda cancel the order (and its draft sale order).
* Sandbox (Foodpanda staging) and Live modes, each with its own API details, plus test orders
  created inside Odoo while in Sandbox mode.
    """,
    'author': 'Fawad Hussain',
    'maintainer': 'PackBytes',
    'company': 'PackBytes',
    'website': 'https://www.packbytes.com',
    'support': 'sales@packbytes.com',
    'license': 'OPL-1',
    'images': ['static/description/banner.png'],
    'price': 250,
    'currency': 'EUR',
    'depends': ['sale_management', 'sale_stock', 'account', 'bus'],
    'data': [
        'security/foodpanda_security.xml',
        'security/ir.model.access.csv',
        'data/foodpanda_data.xml',
        'data/ir_cron.xml',
        'wizard/foodpanda_test_order_wizard_views.xml',
        'views/foodpanda_order_views.xml',
        'views/foodpanda_event_views.xml',
        'views/sale_order_views.xml',
        'views/res_config_settings_views.xml',
        'views/menus.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'foodpanda_integration/static/src/live/*',
        ],
    },
    'installable': True,
    'application': True,
}
