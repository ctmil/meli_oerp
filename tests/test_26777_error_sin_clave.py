# -*- coding: utf-8 -*-
"""Un fallo de red al consultar un pago o subir una imagen no deja la clave de acceso en el registro ni en el error."""
import types
from unittest.mock import patch

import requests

from odoo.tests import common, tagged

from odoo.addons.meli_oerp.models import meli_util
from .test_k03_direcciones_manuales import _FakeMeli, _order_json, OID

LOGGER = "odoo.addons.meli_oerp.models.orders"
TOKEN = 'APP_USR-' + '1234567890123456-122600-' + 'ab' * 16 + '-987654321'


def _down(url, params=None, **kw):
    """Como falla requests de verdad: el error trae la direccion completa, con la clave."""
    raise requests.exceptions.ConnectionError('Max retries exceeded with url: %s?%s' % (url, params))


@tagged('post_install', '-at_install', 'meli', 'meli_26777')
class TestMeli26777ErrorSinClave(common.TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.mercadolibre_pricelist = cls.env['product.pricelist'].search([], limit=1) or \
            cls.env['product.pricelist'].create({'name': 'Lista ML'})
        cls.product = cls.env['product.product'].create({
            'name': 'Prueba K03', 'taxes_id': [(5, 0, 0)], 'meli_id': 'MLA554523', 'default_code': 'SKU554523'})

    def test_consulta_del_pago(self):
        oj = _order_json('Calle Falsa 123')
        routes = [('/orders/%s/billing_info' % OID, {}), ('/orders/%s/discounts' % OID, {}),
                  ('/orders/%s' % OID, oj), ('/items/', {'id': 'MLA554523', 'title': 'Prueba K03'})]
        meli = _FakeMeli(routes)
        meli.access_token = TOKEN
        meli.need_login = lambda *a, **k: False
        with patch('odoo.addons.meli_oerp.models.orders.requests.get', side_effect=_down), \
                self.assertLogs(LOGGER, 'WARNING') as logs:
            self.env['mercadolibre.orders'].orders_update_order_json(
                {'id': False, 'order_json': oj}, meli=meli, config=self.company)
            order = self.env['mercadolibre.orders'].search([('order_id', '=', str(OID))], limit=1)
            self.assertTrue(order.payments)
            order.payments.write({'status': 'approved', 'shipping_amount': 0})
            order._ensure_payment_shipping_amounts(meli=meli)
        text = '\n'.join(logs.output)
        self.assertIn('Could not fetch payment details', text)
        self.assertIn('re-consulta MP del pago', text)
        self.assertIn('Max retries exceeded', text)
        self.assertNotIn(TOKEN, text)

    def test_subida_con_el_sdk(self):
        client = getattr(meli_util, 'MeliApiSDK', None)
        if not client:
            self.skipTest('sin el SDK de Mercado Libre')
        me = types.SimpleNamespace()
        with patch.object(meli_util.requests, 'post', side_effect=_down):
            client.upload(me, '/pictures', {}, {'access_token': TOKEN})
        self.assertIn('Max retries exceeded', me.rjson['error'])
        self.assertNotIn(TOKEN, me.rjson['error'])

    def test_subida_sin_el_sdk(self):
        me = types.SimpleNamespace(_abs_url=lambda path: 'https://example.com' + path)
        me._session = types.SimpleNamespace(post=lambda url, **kw: _down(url, 'access_token=' + TOKEN))
        for name in ('upload', 'uploadfiles'):
            with self.assertLogs('odoo.addons.meli_oerp.models.meli_util', 'WARNING') as logs:
                getattr(meli_util.MeliApiNoSDK, name)(me, '/pictures', {}, {'access_token': TOKEN})
            text = '%s %s' % (me.rjson['error'], '\n'.join(logs.output))
            self.assertIn('Max retries exceeded', text)
            self.assertNotIn(TOKEN, text)
