"""Calls Odoo makes to Foodpanda (Delivery Hero POS middleware).

Paths follow the middleware OpenAPI spec on the staging host
(integration-middleware.stg.restaurant-partners.com/apidocs/middlewareExternalApi.yaml).
In Sandbox mode without API details, calls are only recorded (simulated) so the whole flow
can be tried inside Odoo.
"""
import json
import logging
import time

import requests

from odoo import _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

SANDBOX_URL = 'https://integration-middleware.stg.restaurant-partners.com'
# Production middleware for the Asia region (foodpanda Pakistan, Bangladesh, ...).
LIVE_URL = 'https://integration-middleware.as.restaurant-partners.com'
TIMEOUT = 15

REJECT_REASONS = [
    ('CLOSED', 'Restaurant closed'),
    ('ITEM_UNAVAILABLE', 'Item unavailable'),
    ('TOO_BUSY', 'Too busy'),
    ('ADDRESS_INCOMPLETE_MISSTATED', 'Address incomplete / misstated'),
    ('BLACKLISTED', 'Customer blacklisted'),
    ('CONTENT_WRONG_MISLEADING', 'Content wrong / misleading'),
    ('FOOD_QUALITY_SPOILAGE', 'Food quality / spoilage'),
    ('NO_PICKER', 'No picker'),
    ('OUTSIDE_SERVICE_AREA', 'Outside service area'),
    ('TECHNICAL_PROBLEM', 'Technical problem'),
    ('UNREACHABLE', 'Customer unreachable'),
    ('WILL_NOT_WORK_WITH_PLATFORM', 'Will not work with platform'),
]

# (base url, username) -> (token, expires at)
_TOKENS = {}


class FoodpandaClient:
    def __init__(self, company):
        self.company = company
        self.env = company.env
        live = company.foodpanda_mode == 'live'
        self.mode = company.foodpanda_mode or 'sandbox'
        self.base_url = ((company.foodpanda_live_url if live else company.foodpanda_sandbox_url)
                         or ('' if live else SANDBOX_URL)).rstrip('/')
        self.username = company.foodpanda_live_username if live else company.foodpanda_sandbox_username
        self.password = company.foodpanda_live_password if live else company.foodpanda_sandbox_password

    @property
    def simulated(self):
        return self.mode == 'sandbox' and not (self.username and self.password)

    # --- low level -------------------------------------------------------------------------
    def _check_ready(self):
        if not (self.base_url and self.username and self.password):
            raise UserError(_('Foodpanda is not connected: enter the %s API URL, username and '
                              'password in Settings > Foodpanda.', self.mode.title()))
        if not self.base_url.startswith('https://'):
            raise UserError(_('The Foodpanda API URL must start with https://'))

    def _send(self, method, url, **kwargs):
        try:
            res = requests.request(method, url, timeout=TIMEOUT, allow_redirects=False, **kwargs)
        except requests.RequestException as e:
            raise UserError(_('Foodpanda did not answer: %s', e)) from e
        if 300 <= res.status_code < 400:
            raise UserError(_('Foodpanda answered with a redirect (%s); check the API URL.',
                              res.status_code))
        if not res.ok:
            raise UserError(_('Foodpanda refused the request (%(code)s): %(text)s',
                              code=res.status_code, text=(res.text or '')[:300]))
        return res

    def _token(self):
        self._check_ready()
        key = (self.base_url, self.username)
        cached = _TOKENS.get(key)
        if cached and cached[1] > time.time() + 60:
            return cached[0]
        res = self._send('POST', f'{self.base_url}/v2/login', data={
            'username': self.username,
            'password': self.password,
            'grant_type': 'client_credentials',
        }, headers={'Content-Type': 'application/x-www-form-urlencoded'})
        body = res.json() if res.content else {}
        token = body.get('access_token')
        if not token:
            raise UserError(_('Foodpanda login gave no access token.'))
        _TOKENS[key] = (token, time.time() + int(body.get('expires_in') or 1800))
        return token

    def _call(self, method, path, body=None):
        headers = {'Authorization': f'Bearer {self._token()}'}
        kwargs = {'headers': headers}
        if body is not None:
            headers['Content-Type'] = 'application/json'
            kwargs['data'] = json.dumps(body)
        return self._send(method, f'{self.base_url}{path}', **kwargs)

    def _log(self, action, order=None, body=None, ok=True, error=None):
        self.env['foodpanda.event'].sudo().create({
            'company_id': self.company.id,
            'order_id': order.id if order else False,
            'direction': 'out',
            'action': action,
            'ok': ok,
            'simulated': self.simulated,
            'payload': json.dumps(body, indent=2, default=str) if body is not None else False,
            'error': error,
        })

    # --- public ----------------------------------------------------------------------------
    def update_order_status(self, order, body):
        """POST /v2/order/status/{token}; raises UserError when Foodpanda refuses."""
        action = 'status.%s' % body.get('status')
        if not self.simulated:
            self._call('POST', '/v2/order/status/%s' % requests.utils.quote(order.token, safe=''),
                       body)
        self._log(action, order, body)

    def test_connection(self):
        if self.simulated:
            return _('Sandbox simulation: no API details entered, calls are only recorded.')
        _TOKENS.pop((self.base_url, self.username), None)
        self._token()
        return _('Connected to Foodpanda (%s).', self.base_url)
