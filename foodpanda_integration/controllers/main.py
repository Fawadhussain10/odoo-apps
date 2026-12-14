import base64
import hmac
import json
import logging

from odoo import http
from odoo.exceptions import UserError
from odoo.http import request

_logger = logging.getLogger(__name__)

WEBHOOK_USER = 'foodpanda'


class FoodpandaWebhook(http.Controller):
    """Plugin endpoints Foodpanda (Delivery Hero POS middleware) calls.

    Base URL given to Foodpanda: <odoo>/foodpanda/plugin/<webhook key>, Basic auth
    foodpanda:<webhook password> (both in Settings > Foodpanda).
    """

    def _json(self, data, status=200):
        return request.make_response(json.dumps(data), status=status,
                                     headers=[('Content-Type', 'application/json')])

    def _company(self, key):
        company = request.env['res.company'].sudo().search(
            [('foodpanda_webhook_key', '=', key)], limit=1) if key else False
        if not company:
            return False
        header = request.httprequest.headers.get('Authorization', '')
        if not header.startswith('Basic '):
            return False
        try:
            given = base64.b64decode(header[6:])
        except ValueError:
            return False
        expected = f'{WEBHOOK_USER}:{company.foodpanda_webhook_secret}'.encode()
        return company if hmac.compare_digest(given, expected) else False

    def _body(self):
        try:
            return json.loads(request.httprequest.get_data() or b'{}')
        except ValueError:
            return None

    @http.route('/foodpanda/plugin/<string:key>/order/<string:remote_id>', type='http',
                auth='public', methods=['POST'], csrf=False, save_session=False, readonly=False)
    def order_dispatch(self, key, remote_id, **kw):
        company = self._company(key)
        if not company:
            return self._json({'reason': 'UNAUTHORIZED'}, 401)
        try:
            order = request.env['foodpanda.order'].sudo()._receive_order(
                company, remote_id, self._body())
        except UserError as e:
            return self._json({'reason': 'INVALID_ORDER', 'message': str(e)}, 400)
        return self._json({'remoteResponse': {'remoteOrderId': str(order.id)}})

    @http.route('/foodpanda/plugin/<string:key>/remoteId/<string:remote_id>/remoteOrder/'
                '<string:remote_order_id>/posOrderStatus', type='http', auth='public',
                methods=['PUT', 'POST'], csrf=False, save_session=False, readonly=False)
    def order_status(self, key, remote_id, remote_order_id, **kw):
        company = self._company(key)
        if not company:
            return self._json({'reason': 'UNAUTHORIZED'}, 401)
        order = request.env['foodpanda.order'].sudo()._receive_status(
            company, remote_order_id, self._body() or {})
        if not order:
            return self._json({'reason': 'ORDER_NOT_FOUND'}, 404)
        return request.make_response('', status=204)

    @http.route(['/foodpanda/plugin/<string:key>/catalog',
                 '/foodpanda/plugin/<string:key>/menu/<string:remote_id>'], type='http',
                auth='public', methods=['POST'], csrf=False, save_session=False, readonly=False)
    def catalog_events(self, key, remote_id=None, **kw):
        """Menu is kept on Foodpanda's side: these calls are acknowledged and logged."""
        company = self._company(key)
        if not company:
            return self._json({'reason': 'UNAUTHORIZED'}, 401)
        request.env['foodpanda.event'].sudo().create({
            'company_id': company.id, 'direction': 'in',
            'action': 'menu.request' if remote_id else 'catalog.status',
            'payload': (request.httprequest.get_data() or b'').decode('utf-8', 'replace')[:20000],
        })
        return request.make_response('', status=202)
