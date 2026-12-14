import json
import re
import logging
import uuid
from datetime import timedelta

from dateutil import parser as dateparser

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_round, mute_logger
from psycopg2 import IntegrityError

from .foodpanda_api import REJECT_REASONS, FoodpandaClient

_logger = logging.getLogger(__name__)

STATES = [
    ('new', 'New'),
    ('accepted', 'Accepted'),
    ('dispatched', 'Dispatched'),
    ('rejected', 'Rejected'),
    ('cancelled', 'Cancelled'),
    ('expired', 'Expired'),
]
SHOP_SPONSORS = {'restaurant', 'vendor', 'shop'}


def _parse_dt(value):
    if not value:
        return False
    try:
        dt = dateparser.parse(value)
    except (ValueError, OverflowError, TypeError):
        return False
    if dt.tzinfo:  # Odoo stores naive UTC
        dt = (dt - dt.utcoffset()).replace(tzinfo=None)
    return dt


class FoodpandaOrder(models.Model):
    _name = 'foodpanda.order'
    _description = 'Foodpanda Order'
    _inherit = ['mail.thread']
    _order = 'placed_at desc, id desc'
    _rec_name = 'code'

    code = fields.Char('Order Code', required=True, readonly=True, tracking=True)
    short_code = fields.Char(readonly=True)
    token = fields.Char(required=True, readonly=True, index=True, copy=False)
    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True,
                                 default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    state = fields.Selection(STATES, default='new', required=True, readonly=True, tracking=True,
                             index=True)
    mode = fields.Selection([('sandbox', 'Sandbox'), ('live', 'Live')], readonly=True)
    is_test = fields.Boolean('Test Order', readonly=True)
    remote_id = fields.Char('Outlet Remote ID', readonly=True)
    customer_name = fields.Char(readonly=True)
    customer_phone = fields.Char(readonly=True)
    customer_address = fields.Char(readonly=True)
    partner_id = fields.Many2one('res.partner', string='Customer Contact', readonly=True,
                                 copy=False)
    expedition_type = fields.Char(readonly=True)
    payment_type = fields.Char(readonly=True)
    customer_comment = fields.Text(readonly=True)
    foodpanda_total = fields.Monetary('Foodpanda Total', readonly=True)
    shop_discount = fields.Monetary('Shop-funded Discount', readonly=True)
    platform_discount = fields.Monetary('Foodpanda-funded Discount', readonly=True)
    placed_at = fields.Datetime(readonly=True)
    expires_at = fields.Datetime('Accept Before', readonly=True)
    accepted_at = fields.Datetime(readonly=True)
    prep_minutes = fields.Integer('Preparation Time (min)', readonly=True)
    dispatched_at = fields.Datetime(readonly=True)
    closed_at = fields.Datetime(readonly=True)
    reject_reason = fields.Selection(REJECT_REASONS, readonly=True)
    reject_message = fields.Char(readonly=True)
    cancel_reason = fields.Char(readonly=True)
    needs_attention = fields.Boolean(
        readonly=True, help='Foodpanda cancelled the order after it was dispatched.')
    error = fields.Text('Problem', readonly=True)
    line_ids = fields.One2many('foodpanda.order.line', 'order_id', string='Items')
    sale_order_id = fields.Many2one('sale.order', readonly=True, copy=False)
    picking_ids = fields.One2many(related='sale_order_id.picking_ids')
    invoice_id = fields.Many2one('account.move', readonly=True, copy=False)
    payment_id = fields.Many2one('account.payment', readonly=True, copy=False)
    amount_total = fields.Monetary('Odoo Total', compute='_compute_amount_total')
    payload = fields.Text(readonly=True, groups='base.group_system')
    event_ids = fields.One2many('foodpanda.event', 'order_id')

    _sql_constraints = [
        ('token_company_uniq', 'unique(token, company_id)',
         'This Foodpanda order is already recorded.'),
    ]

    @api.depends('line_ids.price_subtotal')
    def _compute_amount_total(self):
        for order in self:
            order.amount_total = sum(order.line_ids.mapped('price_subtotal'))

    # --- Foodpanda → Odoo ---------------------------------------------------------------------
    @api.model
    def _receive_order(self, company, remote_id, data, is_test=False):
        """Record an order Foodpanda dispatched. Retries with the same token return the
        order already recorded."""
        if not isinstance(data, dict) or not data.get('token') or not data.get('code') \
                or not isinstance(data.get('products'), list) or not data['products']:
            raise UserError(_('This is not a Foodpanda order.'))
        self = self.sudo().with_company(company)
        existing = self.search([('token', '=', str(data['token'])),
                                ('company_id', '=', company.id)], limit=1)
        if existing:
            return existing
        customer = data.get('customer') if isinstance(data.get('customer'), dict) else {}
        name = ' '.join(str(n) for n in (customer.get('firstName'), customer.get('lastName')) if n)
        shop_disc = platform_disc = 0.0
        for d in data.get('discounts') or []:
            if not isinstance(d, dict):
                continue
            sponsors = d.get('sponsorships') or []
            if sponsors:
                for s in sponsors:
                    amount = float(s.get('amount') or 0) if isinstance(s, dict) else 0.0
                    if str(s.get('sponsor', '')).lower() in SHOP_SPONSORS:
                        shop_disc += amount
                    else:
                        platform_disc += amount
            else:
                platform_disc += float(d.get('amount') or 0)
        try:
            lines, missing = self._map_lines(data['products'])
            vals = self._order_vals(company, remote_id, data, is_test, name, customer,
                                    shop_disc, platform_disc, lines, missing)
        except (ValueError, TypeError, AttributeError, KeyError) as e:
            raise UserError(_('This Foodpanda order could not be read: %s', e)) from e
        try:
            with self.env.cr.savepoint(), mute_logger('odoo.sql_db'):
                order = self.create(vals)
        except IntegrityError:  # the same order sent twice at the same moment
            return self.search([('token', '=', str(data['token'])),
                                ('company_id', '=', company.id)], limit=1)
        order._log_in('order.received', data)
        order._notify('new')
        return order

    @api.model
    def _order_vals(self, company, remote_id, data, is_test, name, customer, shop_disc,
                    platform_disc, lines, missing):
        return {
            'company_id': company.id,
            'token': str(data['token']),
            'code': str(data['code']),
            'short_code': data.get('shortCode'),
            'mode': company.foodpanda_mode,
            'is_test': bool(is_test or data.get('test')),
            'remote_id': remote_id,
            'customer_name': name or False,
            'customer_phone': customer.get('mobilePhone') or False,
            'customer_address': self._address_text(data) or False,
            'expedition_type': data.get('expeditionType'),
            'payment_type': (data.get('payment') or {}).get('type'),
            'customer_comment': (data.get('comments') or {}).get('customerComment'),
            'foodpanda_total': float((data.get('price') or {}).get('grandTotal') or 0),
            'shop_discount': shop_disc,
            'platform_discount': platform_disc,
            'placed_at': _parse_dt(data.get('createdAt')) or fields.Datetime.now(),
            'expires_at': _parse_dt(data.get('expiryDate')),
            'payload': json.dumps(data, indent=2, default=str),
            'line_ids': [(0, 0, vals) for vals in lines],
            'error': _('No product with Internal Reference: %s. Choose the products on the '
                       'items, then accept.', ', '.join(missing)) if missing else False,
        }

    @api.model
    def _address_parts(self, data):
        address = ((data.get('delivery') or {}).get('address')) or {}
        if not isinstance(address, dict):
            return {}
        street = ' '.join(str(address[k]) for k in ('number', 'street') if address.get(k))
        street2 = ', '.join(str(address[k]) for k in ('building', 'flatNumber', 'floor', 'company')
                            if address.get(k))
        return {k: v for k, v in {
            'street': street or False,
            'street2': street2 or False,
            'city': address.get('city') or False,
            'zip': address.get('postcode') or address.get('zipCode') or False,
        }.items() if v}

    @api.model
    def _address_text(self, data):
        parts = self._address_parts(data)
        return ', '.join(parts[k] for k in ('street', 'street2', 'city', 'zip') if parts.get(k))

    @staticmethod
    def _phone_key(phone):
        digits = re.sub(r'\D', '', phone or '')
        return digits[-10:] if len(digits) >= 7 else ''

    def _customer_partner(self):
        """The Odoo contact of the Foodpanda customer: found by phone, else created. Falls
        back to the Foodpanda customer of Settings when switched off or no details came."""
        self.ensure_one()
        company = self.company_id
        if self.partner_id:
            return self.partner_id
        if not company.foodpanda_customer_contacts or not (self.customer_name or self.customer_phone):
            return company._foodpanda_partner()
        Partner = self.env['res.partner'].sudo()
        partner = Partner
        key = self._phone_key(self.customer_phone)
        if key:
            # Compare digits only, so +92 300 1234567, 0300-1234567 and 03001234567 match.
            self.env['res.partner'].flush_model(['phone', 'mobile', 'company_id', 'active'])
            self.env.cr.execute("""
                SELECT id FROM res_partner
                 WHERE active AND (company_id IS NULL OR company_id = %s)
                   AND (RIGHT(regexp_replace(COALESCE(phone, ''), '\\D', '', 'g'), %s) = %s
                        OR RIGHT(regexp_replace(COALESCE(mobile, ''), '\\D', '', 'g'), %s) = %s)
                 ORDER BY id LIMIT 1""", (company.id, len(key), key, len(key), key))
            row = self.env.cr.fetchone()
            partner = Partner.browse(row[0]) if row else Partner
        if not partner:
            tag = self.env.ref('foodpanda_integration.partner_category_foodpanda',
                               raise_if_not_found=False)
            vals = {
                'name': self.customer_name or self.customer_phone,
                'phone': self.customer_phone or False,
                'customer_rank': 1,
                'comment': _('Created from Foodpanda order %s', self.code),
            }
            data = {}
            try:
                data = json.loads(self.sudo().payload or '{}')
            except ValueError:
                pass
            vals.update(self._address_parts(data))
            if tag:
                vals['category_id'] = [(4, tag.id)]
            partner = Partner.create(vals)
        self.partner_id = partner
        return partner

    @api.model
    def _map_lines(self, products):
        """Foodpanda items → order lines, by product Internal Reference = Foodpanda remote
        code. Paid extras with a product of their own become lines; others go into the item
        price."""
        codes = set()
        for p in products:
            if p.get('remoteCode'):
                codes.add(str(p['remoteCode']).split('~')[0])
            for t in p.get('selectedToppings') or []:
                if t.get('remoteCode'):
                    codes.add(str(t['remoteCode']).split('~')[0])
        company = self.env.company
        found = self.env['product.product'].search([
            ('default_code', 'in', list(codes)), ('sale_ok', '=', True),
            ('company_id', 'in', [False, company.id])], order='company_id, id')
        found = found[::-1]  # dict below keeps the company's own product over a shared one
        by_code = {p.default_code: p for p in found}
        lines, missing = [], []
        for p in products:
            code = str(p['remoteCode']).split('~')[0] if p.get('remoteCode') else False
            product = by_code.get(code) if code else False
            qty = float(p.get('quantity') or 1)
            unit = float(p.get('unitPrice') or 0)
            extras, names = [], []
            for t in p.get('selectedToppings') or []:
                t_code = str(t['remoteCode']).split('~')[0] if t.get('remoteCode') else False
                t_qty = float(t.get('quantity') or 1)
                t_price = float(t.get('price') or 0)
                names.append(('%s × %s' % (t_qty, t.get('name'))) if t_qty != 1
                             else (t.get('name') or t_code or ''))
                t_product = by_code.get(t_code) if t_code else False
                if t_product:
                    extras.append({
                        'remote_code': t_code, 'name': t.get('name') or t_product.display_name,
                        'product_id': t_product.id, 'quantity': qty * t_qty,
                        'price_unit': t_price, 'is_extra': True,
                    })
                else:
                    unit += t_price * t_qty
            if not product:
                missing.append(code or p.get('name') or _('an item without a code'))
            lines.append({
                'remote_code': code, 'name': p.get('name') or code or _('Item'),
                'product_id': product.id if product else False, 'quantity': qty,
                'price_unit': unit, 'comment': p.get('comment'),
                'toppings': ', '.join(n for n in names if n) or False,
            })
            lines.extend(extras)
        return lines, missing

    @api.model
    def _receive_status(self, company, order_ref, data):
        """Foodpanda changed an order's status (cancellation)."""
        order = self.sudo().search([('company_id', '=', company.id), '|',
                                    ('id', '=', int(order_ref) if str(order_ref).isdigit() else 0),
                                    ('token', '=', str(order_ref))], limit=1)
        if not order:
            return False
        status = str((data or {}).get('status') or '')
        order._log_in('status.%s' % status.lower()[:40], data)
        if 'cancel' not in status.lower():
            return order
        reason = (data.get('message') or data.get('reason') or _('Cancelled by Foodpanda'))[:250]
        if order.state in ('rejected', 'cancelled', 'expired'):
            return order
        if order.state == 'dispatched':
            order.write({'needs_attention': True, 'cancel_reason': reason})
            order.message_post(body=_('Foodpanda cancelled this order after it was dispatched '
                                      '(%s). Check the invoice and payment.', reason))
        else:
            so = order.sale_order_id
            if so and so.state in ('draft', 'sent'):
                so._action_cancel()
            order.write({'state': 'cancelled', 'cancel_reason': reason,
                         'closed_at': fields.Datetime.now()})
        order._notify('cancelled')
        return order

    def _log_in(self, action, data):
        for order in self:
            self.env['foodpanda.event'].sudo().create({
                'company_id': order.company_id.id, 'order_id': order.id, 'direction': 'in',
                'action': action, 'payload': json.dumps(data, indent=2, default=str),
            })

    def _notify(self, kind):
        group = self.env.ref('foodpanda_integration.group_foodpanda_user', raise_if_not_found=False)
        if not group:
            return
        for order in self:
            group.sudo()._bus_send('foodpanda_order/changed', {
                'id': order.id, 'kind': kind, 'code': order.code,
                'company_id': order.company_id.id,
                'at': int(fields.Datetime.now().timestamp()),
            })

    def _client(self):
        self.ensure_one()
        return FoodpandaClient(self.company_id.sudo())

    def _lock(self):
        """Lock the orders, so two clicks or two users cannot act on one order twice."""
        if self.ids:
            self.flush_recordset()
            self.env.cr.execute('SELECT id FROM foodpanda_order WHERE id IN %s FOR UPDATE',
                                (tuple(self.ids),))
            self.invalidate_recordset()

    def _check_state(self, *states):
        self._lock()
        for order in self:
            if order.state not in states:
                raise UserError(_('Foodpanda order %(code)s is %(state)s.', code=order.code,
                                  state=dict(STATES)[order.state]))

    # --- shop actions -------------------------------------------------------------------------
    def action_accept(self, prep_minutes=None):
        for order in self:
            order._check_state('new', 'rejected')
            again = order.state == 'rejected'
            if order.line_ids.filtered(lambda l: not l.product_id):
                raise UserError(_('Order %s has items without a product: choose them first.',
                                  order.code))
            minutes = int(prep_minutes or order.company_id.foodpanda_prep_minutes or 20)
            now = fields.Datetime.now()
            so = order._create_sale_order()
            order.write({'state': 'accepted', 'accepted_at': now, 'prep_minutes': minutes,
                         'sale_order_id': so.id, 'error': False, 'closed_at': False,
                         'reject_reason': False, 'reject_message': False})
            # Told last: if Foodpanda refuses, the sale order above is rolled back.
            body = {
                'status': 'order_accepted',
                'acceptanceTime': (now + timedelta(minutes=minutes)).strftime(
                    '%Y-%m-%dT%H:%M:%S.000Z'),
                'remoteOrderId': str(order.id),
            }
            if again:
                try:
                    order._client().update_order_status(order, body)
                except UserError as e:
                    raise UserError(_(
                        'Foodpanda has closed order %(code)s after the rejection and did not '
                        'take it back, so nothing was changed in Odoo. Ask the customer to '
                        'order again.\n\nFoodpanda said: %(error)s', code=order.code,
                        error=e)) from e
            else:
                order._client().update_order_status(order, body)
            order.message_post(body=_('%(what)s, ready in %(min)s min. Sale order %(so)s created.',
                                      what=_('Accepted again after rejection') if again
                                      else _('Accepted'), min=minutes, so=so.name))
            order._notify('accepted')
        return True

    def _create_sale_order(self):
        self.ensure_one()
        company = self.company_id
        partner = self._customer_partner()
        if not partner:
            raise UserError(_('Choose the Foodpanda customer in Settings > Foodpanda.'))
        vals = {
            'partner_id': partner.id,
            'company_id': company.id,
            'is_foodpanda_order': True,
            'foodpanda_order_id': self.id,
            'client_order_ref': 'Foodpanda %s' % self.code,
            'origin': 'Foodpanda %s' % self.code,
            'note': '\n'.join(filter(None, [
                self.customer_name and _('Customer: %s', self.customer_name),
                self.customer_phone and _('Phone: %s', self.customer_phone),
                self.customer_comment and _('Note: %s', self.customer_comment),
            ])) or False,
            'order_line': [],
        }
        warehouse = company.foodpanda_warehouse_id
        if warehouse:
            vals['warehouse_id'] = warehouse.id
        so = self.env['sale.order'].with_company(company).sudo().create(vals)
        SaleLine = self.env['sale.order.line'].with_company(company).sudo()
        for line in self.line_ids:
            name = line.product_id.get_product_multiline_description_sale()
            extra = '\n'.join(filter(None, [line.toppings, line.comment]))
            sol = SaleLine.create({
                'order_id': so.id,
                'product_id': line.product_id.id,
                'name': name + ('\n' + extra if extra else ''),
                'product_uom_qty': line.quantity,
            })
            sol.price_unit = self._price_without_tax(sol, line.price_unit)
        return so

    def _use_customer_contact(self, so):
        """A draft sale order still on the generic Foodpanda customer (accepted before
        contacts were switched on) gets the customer's own contact; prices are worked out
        again with that contact's taxes."""
        self.ensure_one()
        if not self.company_id.foodpanda_customer_contacts or self.partner_id:
            return
        if so.partner_id != self.company_id._foodpanda_partner():
            return
        partner = self._customer_partner()
        if not partner or partner == so.partner_id:
            return
        so.partner_id = partner
        for sol, line in zip(so.order_line.sorted('id'), self.line_ids.sorted('id')):
            if sol.product_id == line.product_id:
                sol.price_unit = self._price_without_tax(sol, line.price_unit)

    @api.model
    def _price_without_tax(self, sol, price_incl):
        """Foodpanda prices include tax (Odoo 100 + 18% = 118 on Foodpanda). The sale order
        line gets the price before its tax-excluded taxes, so its total is the Foodpanda
        price again; taxes that are already price-included stay in the price."""
        taxes = sol.tax_id
        if not taxes:
            return price_incl
        res = taxes.with_context(force_price_include=True).compute_all(
            price_incl, sol.order_id.currency_id, 1.0, sol.product_id, sol.order_id.partner_id)
        included = sum(t['amount'] for t in res['taxes'] if t['price_include'])
        return res['total_excluded'] + included

    def action_reject(self, reason, message=None):
        if reason not in dict(REJECT_REASONS):
            raise UserError(_('Choose a Foodpanda reject reason.'))
        for order in self:
            order._check_state('new')
            order.write({'state': 'rejected', 'reject_reason': reason,
                         'reject_message': message or False,
                         'closed_at': fields.Datetime.now()})
            body = {'status': 'order_rejected', 'reason': reason}
            if message:
                body['message'] = message
            order._client().update_order_status(order, body)
            order.message_post(body=_('Rejected: %s', dict(REJECT_REASONS)[reason]))
            order._notify('rejected')
        return True

    def action_view_sale_order(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'sale.order',
                'res_id': self.sale_order_id.id, 'view_mode': 'form'}

    def action_open_reject_wizard(self):
        self._check_state('new')
        return {
            'type': 'ir.actions.act_window', 'res_model': 'foodpanda.reject.wizard',
            'view_mode': 'form', 'target': 'new',
            'context': {'default_order_id': self.id},
        }

    def action_dispatch(self):
        """Handed to the rider: confirm the sale order, validate its delivery, post the
        invoice and (if switched on) pay it."""
        for order in self:
            order._check_state('accepted')
            company = order.company_id
            journal = company.foodpanda_payment_journal_id
            if company.foodpanda_create_payment:
                if not journal:
                    raise UserError(_('Choose the Foodpanda payment journal in Settings > '
                                      'Foodpanda.'))
                if not journal.inbound_payment_method_line_ids:
                    raise UserError(_('Journal %s has no incoming payment method: add one on '
                                      'the journal (Incoming Payments tab).', journal.name))
            so = order.sale_order_id.sudo()
            if not so or so.state == 'cancel':
                raise UserError(_('The sale order of %s is missing or cancelled.', order.code))
            if so.state in ('draft', 'sent'):
                order._use_customer_contact(so)
                so.with_context(mail_notrack=True).action_confirm()
            order._validate_deliveries(so)
            invoice = order._create_invoice(so)
            payment = order._create_payment(invoice, journal) \
                if company.foodpanda_create_payment else False
            order.write({'state': 'dispatched', 'dispatched_at': fields.Datetime.now(),
                         'closed_at': fields.Datetime.now(), 'invoice_id': invoice.id,
                         'payment_id': payment.id if payment else False})
            # The food has left: a refused status update must not undo the accounting.
            try:
                with self.env.cr.savepoint():
                    order._client().update_order_status(order, {'status': 'order_picked_up'})
            except UserError as e:
                order._client()._log('status.order_picked_up', order,
                                     {'status': 'order_picked_up'}, ok=False, error=str(e))
                order.message_post(body=_('Foodpanda was not told about the pick-up: %s', e))
            order.message_post(body=_('Dispatched to the rider. Invoice %s%s.', invoice.name,
                                      payment and _(', payment %s', payment.name) or ''))
            order._notify('dispatched')
        return True

    def _validate_deliveries(self, so):
        """Validate every open delivery of the sale order (multi-step routes too)."""
        for _round in range(6):
            pickings = so.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel')
                                               and p.picking_type_code != 'incoming')
            if not pickings:
                return
            for picking in pickings:
                if picking.state == 'draft':
                    picking.action_confirm()
                if picking.state in ('confirmed', 'waiting', 'assigned'):
                    picking.action_assign()
                moves = picking.move_ids.filtered(lambda m: m.state not in ('done', 'cancel'))
                tracked = moves.filtered(lambda m: m.has_tracking in ('lot', 'serial'))
                if tracked:
                    raise UserError(_('%(picking)s has lot/serial tracked products (%(products)s):'
                                      ' validate it by hand first.', picking=picking.name,
                                      products=', '.join(tracked.product_id.mapped('display_name'))))
                for move in moves:
                    move.quantity = move.product_uom_qty
                    move.picked = True
                picking.with_context(skip_backorder=True, picking_ids_not_to_backorder=picking.ids,
                                     skip_sms=True, skip_immediate=True,
                                     cancel_backorder=True).button_validate()
                if picking.state != 'done':
                    raise UserError(_('Delivery %s could not be validated.', picking.name))
        if so.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel')):
            raise UserError(_('The deliveries of %s could not all be validated.', so.name))

    def _create_invoice(self, so):
        invoices = so.invoice_ids.filtered(lambda m: m.state != 'cancel'
                                           and m.move_type == 'out_invoice')
        if not invoices:
            invoices = so._create_invoices(final=True)
        drafts = invoices.filtered(lambda m: m.state == 'draft')
        if drafts:
            drafts.action_post()
        if not invoices:
            raise UserError(_('Nothing to invoice on %s.', so.name))
        return invoices[:1]

    def _create_payment(self, invoice, journal):
        if invoice.payment_state in ('paid', 'in_payment'):
            return self.env['account.payment']
        wizard = self.env['account.payment.register'].sudo().with_context(
            active_model='account.move', active_ids=invoice.ids).create({
                'journal_id': journal.id,
                'payment_date': fields.Date.context_today(self),
                'communication': invoice.name,
            })
        return wizard._create_payments()[:1]

    # --- sandbox -----------------------------------------------------------------------------
    def action_simulate_cancel(self):
        for order in self:
            if order.company_id.foodpanda_mode != 'sandbox' or not order.is_test:
                raise UserError(_('Only test orders in Sandbox mode can be cancelled here.'))
            self._receive_status(order.company_id, order.id, {
                'status': 'ORDER_CANCELLED', 'reason': 'CUSTOMER_CANCELLED',
                'message': 'Test cancellation'})
        return True

    @api.model
    def simulate_test_order(self, items=None, customer_name=None):
        """Sandbox only: a Foodpanda-shaped order with the given [(product, qty)], or a few
        random saleable products."""
        company = self.env.company
        if company.foodpanda_mode != 'sandbox':
            raise UserError(_('Test orders can only be created in Sandbox mode.'))
        Product = self.env['product.product']
        if not items:
            products = Product.search([('sale_ok', '=', True), ('default_code', '!=', False),
                                       ('company_id', 'in', [False, company.id])], limit=40)
            if not products:
                raise UserError(_('Give some sellable products an Internal Reference first: it '
                                  'is the Foodpanda item code.'))
            import random
            items = [(p, random.randint(1, 3)) for p in random.sample(
                list(products), min(len(products), random.randint(1, 3)))]
        now = fields.Datetime.now()
        seq = self.sudo().search_count([('company_id', '=', company.id)]) + 1
        token = 'test-%s-%s' % (company.id, uuid.uuid4().hex)
        def fp_price(product):  # Foodpanda lists the price with tax
            taxes = product.taxes_id._filter_taxes_by_company(company)
            if not taxes:
                return product.lst_price
            return taxes.compute_all(product.lst_price, company.currency_id, 1.0,
                                     product)['total_included']
        items = [(p, q, fp_price(p)) for p, q in items]
        total = sum(price * q for _p, q, price in items)
        payload = {
            'token': token,
            'code': 'TEST-%04d' % seq,
            'shortCode': '%03d' % (seq % 1000),
            'createdAt': now.strftime('%Y-%m-%dT%H:%M:%SZ'),
            'expiryDate': (now + timedelta(minutes=10)).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'expeditionType': 'delivery',
            'test': True,
            'customer': {'firstName': customer_name or 'Test',
                         'lastName': '' if customer_name else 'Customer',
                         'mobilePhone': '+92 300 0000000'},
            'comments': {'customerComment': 'Test order from Odoo sandbox'},
            'payment': {'type': 'paid'},
            'price': {'grandTotal': float_round(total, 2)},
            'products': [{'remoteCode': p.default_code, 'name': p.name, 'quantity': q,
                          'unitPrice': price, 'paidPrice': price * q}
                         for p, q, price in items],
        }
        order = self._receive_order(company, 'sandbox', payload, is_test=True)
        return order.id

    # --- expiry ------------------------------------------------------------------------------
    @api.model
    def _cron_expire(self):
        """Foodpanda drops orders not accepted in time."""
        orders = self.sudo().search([('state', '=', 'new'), ('expires_at', '!=', False),
                                     ('expires_at', '<', fields.Datetime.now() -
                                      timedelta(minutes=2))])
        if orders:
            orders.write({'state': 'expired', 'closed_at': fields.Datetime.now()})
            orders._notify('expired')

    # --- live screen ------------------------------------------------------------------------
    @api.model
    def get_live_board(self):
        company = self.env.company
        start = fields.Datetime.now() - timedelta(hours=24)
        orders = self.search([('company_id', '=', company.id), '|',
                              ('state', 'in', ('new', 'accepted')),
                              ('closed_at', '>=', start)], limit=200)
        today = orders.filtered(lambda o: o.placed_at and o.placed_at >= start)
        dispatched = today.filtered(lambda o: o.state == 'dispatched')
        return {
            'mode': company.foodpanda_mode,
            'company': company.name,
            'currency': {'symbol': company.currency_id.symbol,
                         'position': company.currency_id.position,
                         'digits': company.currency_id.decimal_places},
            'create_payment': company.foodpanda_create_payment,
            'journal': company.foodpanda_payment_journal_id.name or False,
            'prep_minutes': company.foodpanda_prep_minutes or 20,
            'reject_reasons': [{'value': k, 'label': v} for k, v in REJECT_REASONS],
            'is_manager': self.env.user.has_group(
                'foodpanda_integration.group_foodpanda_manager'),
            'stats': {
                'new': len(orders.filtered(lambda o: o.state == 'new')),
                'accepted': len(orders.filtered(lambda o: o.state == 'accepted')),
                'dispatched': len(dispatched),
                'revenue': sum(dispatched.mapped('amount_total')),
                'rejected': len(today.filtered(lambda o: o.state in
                                               ('rejected', 'cancelled', 'expired'))),
            },
            'orders': [o._live_dict() for o in orders],
            'rejected_orders': [o._live_dict() for o in self.search([
                ('company_id', '=', company.id), ('state', '=', 'rejected'),
                ('closed_at', '>=', fields.Datetime.now() - timedelta(days=7))],
                order='closed_at desc', limit=100)],
        }

    def _live_dict(self):
        self.ensure_one()
        dt = fields.Datetime.to_string
        return {
            'id': self.id, 'code': self.code, 'short_code': self.short_code or '',
            'state': self.state, 'is_test': self.is_test,
            'customer_name': self.customer_name or '', 'customer_phone': self.customer_phone or '',
            'customer_address': self.customer_address or '',
            'expedition_type': self.expedition_type or '', 'payment_type': self.payment_type or '',
            'comment': self.customer_comment or '',
            'foodpanda_total': self.foodpanda_total, 'amount_total': self.amount_total,
            'shop_discount': self.shop_discount, 'platform_discount': self.platform_discount,
            'placed_at': dt(self.placed_at) if self.placed_at else False,
            'expires_at': dt(self.expires_at) if self.expires_at else False,
            'accepted_at': dt(self.accepted_at) if self.accepted_at else False,
            'dispatched_at': dt(self.dispatched_at) if self.dispatched_at else False,
            'prep_minutes': self.prep_minutes,
            'error': self.error or '', 'needs_attention': self.needs_attention,
            'reject_reason': dict(REJECT_REASONS).get(self.reject_reason, ''),
            'reject_message': self.reject_message or '',
            'closed_at': dt(self.closed_at) if self.closed_at else False,
            'cancel_reason': self.cancel_reason or '',
            'sale_order': {'id': self.sale_order_id.id, 'name': self.sale_order_id.name}
            if self.sale_order_id else False,
            'invoice': {'id': self.invoice_id.id, 'name': self.invoice_id.name}
            if self.invoice_id else False,
            'payment': {'id': self.payment_id.id, 'name': self.payment_id.name}
            if self.payment_id else False,
            'items': [{'id': l.id, 'name': l.name, 'quantity': l.quantity,
                       'price': l.price_subtotal, 'toppings': l.toppings or '',
                       'comment': l.comment or '', 'is_extra': l.is_extra,
                       'missing': not l.product_id} for l in self.line_ids],
        }


class FoodpandaOrderLine(models.Model):
    _name = 'foodpanda.order.line'
    _description = 'Foodpanda Order Item'

    order_id = fields.Many2one('foodpanda.order', required=True, ondelete='cascade', index=True)
    currency_id = fields.Many2one(related='order_id.currency_id')
    remote_code = fields.Char('Foodpanda Code', readonly=True)
    name = fields.Char('Item', required=True, readonly=True)
    product_id = fields.Many2one('product.product', string='Product',
                                 domain=[('sale_ok', '=', True)])
    quantity = fields.Float(digits='Product Unit of Measure', readonly=True)
    price_unit = fields.Monetary('Unit Price', readonly=True)
    price_subtotal = fields.Monetary(compute='_compute_subtotal')
    toppings = fields.Char('Options', readonly=True)
    comment = fields.Char(readonly=True)
    is_extra = fields.Boolean('Paid Extra', readonly=True)

    @api.depends('quantity', 'price_unit')
    def _compute_subtotal(self):
        for line in self:
            line.price_subtotal = line.quantity * line.price_unit

    def write(self, vals):
        if 'product_id' in vals and self.order_id.filtered(lambda o: o.state != 'new'):
            raise UserError(_('Products can only be changed before the order is accepted.'))
        res = super().write(vals)
        if 'product_id' in vals:
            for order in self.order_id:
                if not order.line_ids.filtered(lambda l: not l.product_id):
                    order.error = False
        return res
