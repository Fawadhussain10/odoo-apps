from datetime import datetime
from unittest.mock import patch

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .common import FoodpandaCase, order_payload


@tagged('post_install', '-at_install')
class TestFoodpandaOrder(FoodpandaCase):

    def test_receive_maps_lines_and_is_idempotent(self):
        order = self.receive()
        self.assertEqual(order.state, 'new')
        self.assertEqual(order.customer_name, 'Ali Khan')
        self.assertFalse(order.error)
        burger, cheese, cola = order.line_ids
        self.assertEqual(burger.product_id, self.burger)
        self.assertEqual(burger.price_unit, 520, 'unmatched extra goes into the item price')
        self.assertEqual(cheese.product_id, self.cheese)
        self.assertEqual(cheese.quantity, 2)
        self.assertTrue(cheese.is_extra)
        self.assertEqual(cola.product_id, self.cola)
        self.assertEqual(self.receive(), order, 'same token → same order')
        self.assertEqual(order.event_ids.mapped('action'), ['order.received'])

    def test_times_stored_exactly_in_utc(self):
        order = self.receive()
        self.assertEqual(order.placed_at, datetime(2026, 12, 14, 10, 0, 0))
        order2 = self.Order._receive_order(self.company, 'v', order_payload(
            token='tok-tz', createdAt='2026-12-14T15:00:00+05:00'))
        self.assertEqual(order2.placed_at, datetime(2026, 12, 14, 10, 0, 0),
                         '3 PM Pakistan time = 10:00 UTC, shown as 3 PM to a PKT user')

    def test_unknown_product_blocks_accept_until_chosen(self):
        order = self.receive(products=[{'remoteCode': 'NOPE', 'name': 'Mystery', 'quantity': 1,
                                        'unitPrice': 10}])
        self.assertIn('NOPE', order.error)
        with self.assertRaises(UserError):
            order.action_accept()
        order.line_ids.product_id = self.cola
        self.assertFalse(order.error)
        order.action_accept()
        self.assertEqual(order.state, 'accepted')

    def test_accept_creates_draft_foodpanda_sale_order(self):
        order = self.receive()
        order.action_accept(prep_minutes=15)
        so = order.sale_order_id
        self.assertEqual(order.state, 'accepted')
        self.assertEqual(order.prep_minutes, 15)
        self.assertEqual(so.state, 'draft')
        self.assertTrue(so.is_foodpanda_order)
        self.assertEqual(so.partner_id, order.partner_id)
        self.assertEqual(so.partner_id.name, 'Ali Khan')
        self.assertEqual(so.partner_id.phone, '+923001112233')
        self.assertEqual(so.amount_total, order.amount_total)
        self.assertEqual(len(so.order_line), 3)
        self.assertIn('status.order_accepted', order.event_ids.mapped('action'))
        self.assertTrue(all(order.event_ids.filtered(lambda e: e.direction == 'out')
                            .mapped('simulated')))

    def test_dispatch_without_payment(self):
        order = self.receive()
        order.action_accept()
        order.action_dispatch()
        so = order.sale_order_id
        self.assertEqual(order.state, 'dispatched')
        self.assertEqual(so.state, 'sale')
        self.assertTrue(so.picking_ids)
        self.assertTrue(all(p.state == 'done' for p in so.picking_ids))
        self.assertEqual(order.invoice_id.state, 'posted')
        self.assertTrue(order.invoice_id.is_foodpanda_order)
        self.assertEqual(order.invoice_id.payment_state, 'not_paid')
        self.assertFalse(order.payment_id)
        self.assertIn('status.order_picked_up', order.event_ids.mapped('action'))
        card = order._live_dict()
        self.assertIs(card['payment'], False)
        self.assertEqual(card['invoice']['id'], order.invoice_id.id)

    def test_dispatch_with_payment_reconciles(self):
        self.company.write({'foodpanda_create_payment': True,
                            'foodpanda_payment_journal_id': self.bank.id})
        order = self.receive()
        order.action_accept()
        order.action_dispatch()
        self.assertTrue(order.payment_id)
        self.assertEqual(order.payment_id.journal_id, self.bank)
        self.assertEqual(order.payment_id.amount, order.invoice_id.amount_total)
        self.assertIn(order.invoice_id.payment_state, ('paid', 'in_payment'))

    def test_payment_journal_required_when_switched_on(self):
        Settings = self.env['res.config.settings']
        with self.assertRaises(ValidationError):
            Settings.create({'foodpanda_create_payment': True,
                             'foodpanda_payment_journal_id': False})
        # Bank journal chosen: saving works (the company gets the fields one by one).
        Settings.create({'foodpanda_create_payment': True,
                         'foodpanda_payment_journal_id': self.bank.id}).execute()
        self.assertTrue(self.company.foodpanda_create_payment)
        self.assertEqual(self.company.foodpanda_payment_journal_id, self.bank)
        # Switched on without a journal some other way: dispatch refuses clearly.
        self.company.foodpanda_payment_journal_id = False
        order = self.receive()
        order.action_accept()
        with self.assertRaisesRegex(UserError, 'payment journal'):
            order.action_dispatch()

    def test_plain_sale_order_delivery_not_validated(self):
        so = self.env['sale.order'].create({
            'partner_id': self.env.ref('foodpanda_integration.partner_foodpanda').id,
            'order_line': [(0, 0, {'product_id': self.cola.id, 'product_uom_qty': 1})],
        })
        so.action_confirm()
        self.assertFalse(so.is_foodpanda_order)
        self.assertTrue(all(p.state != 'done' for p in so.picking_ids))

    def test_reject(self):
        order = self.receive()
        with self.assertRaises(UserError):
            order.action_reject('NOT_A_REASON')
        order.action_reject('TOO_BUSY', 'Kitchen full')
        self.assertEqual(order.state, 'rejected')
        self.assertFalse(order.sale_order_id)
        with self.assertRaises(UserError):
            order.action_reject('TOO_BUSY')
        with self.assertRaises(UserError):
            order.action_dispatch()

    def test_cancel_from_foodpanda(self):
        order = self.receive()
        order.action_accept()
        so = order.sale_order_id
        self.Order._receive_status(self.company, str(order.id),
                                   {'status': 'ORDER_CANCELLED', 'reason': 'CUSTOMER'})
        self.assertEqual(order.state, 'cancelled')
        self.assertEqual(so.state, 'cancel')

    def test_cancel_after_dispatch_flags_attention(self):
        order = self.receive()
        order.action_accept()
        order.action_dispatch()
        self.Order._receive_status(self.company, order.token, {'status': 'ORDER_CANCELLED'})
        self.assertEqual(order.state, 'dispatched')
        self.assertTrue(order.needs_attention)

    def test_live_api_refusal_rolls_back_accept(self):
        self.company.write({'foodpanda_sandbox_username': 'u', 'foodpanda_sandbox_password': 'p'})
        order = self.receive()
        with patch('odoo.addons.foodpanda_integration.models.foodpanda_api.FoodpandaClient._call',
                   side_effect=UserError('Foodpanda refused the request (400)')):
            with self.assertRaises(UserError):
                with self.env.cr.savepoint():
                    order.action_accept()
        order.invalidate_recordset()
        self.assertEqual(order.state, 'new')
        self.assertFalse(self.env['sale.order'].search([('foodpanda_order_id', '=', order.id)]))

    def test_live_api_calls(self):
        self.company.write({'foodpanda_sandbox_username': 'u', 'foodpanda_sandbox_password': 'p'})
        order = self.receive()
        with patch('odoo.addons.foodpanda_integration.models.foodpanda_api.FoodpandaClient._call'
                   ) as call:
            order.action_accept()
            order.action_dispatch()
        paths = [c.args[1] for c in call.call_args_list]
        self.assertEqual(paths, ['/v2/order/status/tok-1'] * 2)
        self.assertEqual(call.call_args_list[0].args[2]['status'], 'order_accepted')
        self.assertEqual(call.call_args_list[0].args[2]['remoteOrderId'], str(order.id))
        self.assertEqual(call.call_args_list[1].args[2], {'status': 'order_picked_up'})

    def test_pickup_refusal_does_not_undo_dispatch(self):
        self.company.write({'foodpanda_sandbox_username': 'u', 'foodpanda_sandbox_password': 'p'})
        order = self.receive()
        with patch('odoo.addons.foodpanda_integration.models.foodpanda_api.FoodpandaClient._call'):
            order.action_accept()
        with patch('odoo.addons.foodpanda_integration.models.foodpanda_api.FoodpandaClient._call',
                   side_effect=UserError('refused')):
            order.action_dispatch()
        self.assertEqual(order.state, 'dispatched')
        self.assertTrue(order.event_ids.filtered(lambda e: not e.ok))

    def test_simulated_test_order_and_live_board(self):
        order_id = self.Order.simulate_test_order([(self.cola, 2)], 'Sara')
        order = self.Order.browse(order_id)
        self.assertTrue(order.is_test)
        self.assertEqual(order.line_ids.product_id, self.cola)
        board = self.Order.get_live_board()
        self.assertIn(order_id, [o['id'] for o in board['orders']])
        self.assertEqual(board['stats']['new'], 1)
        self.company.foodpanda_mode = 'live'
        with self.assertRaises(UserError):
            self.Order.simulate_test_order([(self.cola, 1)])

    def test_expiry_cron(self):
        order = self.receive(expiryDate='2020-01-01T00:00:00Z')
        self.Order._cron_expire()
        self.assertEqual(order.state, 'expired')

    def test_test_orders_in_same_second_are_distinct(self):
        a = self.Order.simulate_test_order([(self.cola, 1)])
        b = self.Order.simulate_test_order([(self.cola, 1)])
        self.assertNotEqual(a, b)

    def test_foodpanda_price_includes_tax(self):
        tax = self.env['account.tax'].create({
            'name': 'GST 18% (test)', 'amount': 18, 'amount_type': 'percent',
            'type_tax_use': 'sale', 'price_include_override': 'tax_excluded'})
        self.burger.taxes_id = [(6, 0, tax.ids)]
        self.burger.list_price = 100
        order = self.receive(products=[{'remoteCode': 'BURGER', 'name': 'Burger',
                                        'quantity': 1, 'unitPrice': 118}])
        order.action_accept()
        sol = order.sale_order_id.order_line
        self.assertAlmostEqual(sol.price_unit, 100.0)
        self.assertAlmostEqual(sol.price_tax, 18.0)
        self.assertAlmostEqual(order.sale_order_id.amount_total, 118.0)
        order.action_dispatch()
        self.assertAlmostEqual(order.invoice_id.amount_total, 118.0)

    def test_test_order_uses_tax_included_price(self):
        tax = self.env['account.tax'].create({
            'name': 'GST 18% (test2)', 'amount': 18, 'amount_type': 'percent',
            'type_tax_use': 'sale', 'price_include_override': 'tax_excluded'})
        self.cola.write({'taxes_id': [(6, 0, tax.ids)], 'list_price': 100})
        order = self.Order.browse(self.Order.simulate_test_order([(self.cola, 2)], 'Sara Ali'))
        self.assertEqual(order.customer_name, 'Sara Ali')
        self.assertAlmostEqual(order.line_ids.price_unit, 118.0)
        self.assertAlmostEqual(order.foodpanda_total, 236.0)

    def test_customer_contact_found_or_created(self):
        payload = dict(delivery={'address': {'street': 'Main Boulevard', 'number': '12',
                                             'city': 'Lahore', 'postcode': '54000'}})
        order = self.receive(**payload)
        self.assertEqual(order.customer_address, '12 Main Boulevard, Lahore, 54000')
        self.company.write({'foodpanda_create_payment': True,
                            'foodpanda_payment_journal_id': self.bank.id})
        order.action_accept()
        order.action_dispatch()
        partner = order.partner_id
        self.assertEqual((partner.name, partner.city, partner.zip), ('Ali Khan', 'Lahore', '54000'))
        self.assertIn(self.env.ref('foodpanda_integration.partner_category_foodpanda'),
                      partner.category_id)
        self.assertEqual(order.invoice_id.partner_id, partner)
        self.assertEqual(order.payment_id.partner_id, partner)
        self.assertEqual(order.payment_id.move_id.line_ids.partner_id, partner)
        self.assertEqual(order.invoice_id.line_ids.partner_id, partner)
        # same phone written differently → same contact
        order2 = self.receive(token='tok-2', code='FP-1002',
                              customer={'firstName': 'Ali', 'lastName': 'K.',
                                        'mobilePhone': '0300 1112233'})
        order2.action_accept()
        self.assertEqual(order2.sale_order_id.partner_id, partner)

    def test_customer_contacts_switched_off(self):
        self.company.foodpanda_customer_contacts = False
        order = self.receive()
        order.action_accept()
        self.assertEqual(order.sale_order_id.partner_id,
                         self.env.ref('foodpanda_integration.partner_foodpanda'))

    def test_accept_again_after_reject(self):
        order = self.receive()
        order.action_reject('TOO_BUSY')
        board = self.Order.get_live_board()
        self.assertIn(order.id, [o['id'] for o in board['rejected_orders']])
        order.action_accept()
        self.assertEqual(order.state, 'accepted')
        self.assertFalse(order.reject_reason)
        self.assertTrue(order.sale_order_id)

    def test_accept_again_refused_by_foodpanda(self):
        self.company.write({'foodpanda_sandbox_username': 'u', 'foodpanda_sandbox_password': 'p'})
        order = self.receive()
        target = 'odoo.addons.foodpanda_integration.models.foodpanda_api.FoodpandaClient._call'
        with patch(target):
            order.action_reject('TOO_BUSY')
        with patch(target, side_effect=UserError('Foodpanda refused the request (409)')):
            with self.assertRaisesRegex(UserError, 'closed order'):
                with self.env.cr.savepoint():
                    order.action_accept()
        order.invalidate_recordset()
        self.assertEqual(order.state, 'rejected')
        self.assertFalse(self.env['sale.order'].search([('foodpanda_order_id', '=', order.id)]))

    def test_phone_match_ignores_formatting(self):
        existing = self.env['res.partner'].create({'name': 'Ali (old)', 'phone': '0300-111-2233'})
        order = self.receive()  # +923001112233
        order.action_accept()
        self.assertEqual(order.partner_id, existing)

    def test_bad_order_data_is_a_clean_error(self):
        with self.assertRaisesRegex(UserError, 'could not be read'):
            self.receive(token='bad', products=[{'remoteCode': 'COLA', 'quantity': 'two'}])

    def test_live_url_default(self):
        self.assertEqual(self.company.foodpanda_live_url,
                         'https://integration-middleware.as.restaurant-partners.com')

    def test_dispatch_moves_old_order_to_customer_contact(self):
        self.company.foodpanda_customer_contacts = False
        order = self.receive()
        order.action_accept()
        generic = self.env.ref('foodpanda_integration.partner_foodpanda')
        self.assertEqual(order.sale_order_id.partner_id, generic)
        self.company.foodpanda_customer_contacts = True
        order.action_dispatch()
        self.assertEqual(order.sale_order_id.partner_id.name, 'Ali Khan')
        self.assertEqual(order.invoice_id.partner_id, order.sale_order_id.partner_id)
        self.assertAlmostEqual(order.invoice_id.amount_total, order.amount_total)
