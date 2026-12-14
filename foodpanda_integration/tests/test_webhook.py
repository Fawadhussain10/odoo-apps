import base64
import json

from odoo.tests import HttpCase, tagged

from .common import order_payload


@tagged('post_install', '-at_install')
class TestFoodpandaWebhook(HttpCase):

    def setUp(self):
        super().setUp()
        self.company = self.env.company
        self.env['product.product'].create({'name': 'Cola', 'default_code': 'COLA',
                                            'sale_ok': True, 'list_price': 160})
        self.key = self.company.sudo().foodpanda_webhook_key
        self.secret = self.company.sudo().foodpanda_webhook_secret

    def _post(self, path, body, password=None, method='POST'):
        auth = base64.b64encode(f'foodpanda:{password or self.secret}'.encode()).decode()
        return self.opener.request(
            method, self.base_url() + f'/foodpanda/plugin/{self.key}{path}',
            data=json.dumps(body), timeout=30,
            headers={'Authorization': f'Basic {auth}', 'Content-Type': 'application/json'})

    def test_order_and_cancel_webhooks(self):
        payload = order_payload(token='wh-1', products=[
            {'remoteCode': 'COLA', 'name': 'Cola', 'quantity': 1, 'unitPrice': 160}])
        res = self._post('/order/vendor-9', payload)
        self.assertEqual(res.status_code, 200)
        remote_id = res.json()['remoteResponse']['remoteOrderId']
        order = self.env['foodpanda.order'].browse(int(remote_id))
        self.assertEqual(order.code, 'FP-1001')
        self.assertEqual(order.remote_id, 'vendor-9')
        res = self._post(f'/remoteId/vendor-9/remoteOrder/{remote_id}/posOrderStatus',
                         {'status': 'ORDER_CANCELLED', 'message': 'Customer cancelled'},
                         method='PUT')
        self.assertEqual(res.status_code, 204)
        order.invalidate_recordset()
        self.assertEqual(order.state, 'cancelled')

    def test_wrong_password_refused(self):
        res = self._post('/order/vendor-9', order_payload(token='wh-2'), password='wrong')
        self.assertEqual(res.status_code, 401)
        self.assertFalse(self.env['foodpanda.order'].search([('token', '=', 'wh-2')]))

    def test_bad_body(self):
        res = self._post('/order/vendor-9', {'hello': 1})
        self.assertEqual(res.status_code, 400)
