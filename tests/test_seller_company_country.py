# -*- coding: utf-8 -*-
"""Una venta sin país en la dirección: el contacto toma el de la compañía que vende, no el de la principal del usuario."""
from unittest.mock import patch

import requests

from odoo.tests import common, tagged

from .test_fiscal_por_venta import _order_json, _Resp


class _Meli:
    access_token = 'TEST'

    def __init__(self, routes):
        self.routes = routes

    def get(self, path, params=None, **kwargs):
        return next((_Resp(data) for prefix, data in self.routes if path.startswith(prefix)), _Resp({}))

    def need_login(self):
        return False


@tagged('post_install', '-at_install', 'meli', 'meli_seller_country')
class TestSellerCompanyCountry(common.TransactionCase):

    def setUp(self):
        super().setUp()
        self.main = self.env.user.company_id
        self.main.country_id = self.env.ref('base.us')
        self.seller = self.env['res.company'].create({'name': 'Vendedora', 'country_id': self.env.ref('base.uy').id})
        self.env.user.company_ids = [(4, self.seller.id)]
        self.product = self.env['product.product'].create({
            'name': 'Prueba', 'taxes_id': [(5, 0, 0)], 'meli_id': 'MLA900708', 'default_code': 'SKU900708'})

    def _import(self, company, oid, country=None):
        env = self.env(context=dict(self.env.context, allowed_company_ids=[company.id]))
        company = company.with_env(env)
        currency = self.env.ref('base.ARS')
        currency.active = True
        company.mercadolibre_pricelist = env['product.pricelist'].create({
            'name': 'Lista ML', 'company_id': company.id, 'currency_id': currency.id})
        company.mercadolibre_cron_get_orders_shipment_client = True
        oj = _order_json(oid)
        oj['buyer'].update(id=oid - 2000000000000000, nickname='COMPRADOR')
        if country:
            oj['shipping'] = {'id': None, 'receiver_address': {'country': {'id': country}, 'address_line': 'Calle 1'}}
        meli = _Meli([('/orders/billing-info/', {}), ('/orders/%s/' % oid, {}), ('/orders/%s' % oid, oj),
                      ('/items/', {'id': 'MLA900708', 'attributes': []})])
        with patch('odoo.addons.meli_oerp.models.orders.requests.get', side_effect=requests.exceptions.ConnectionError('sin red')):
            env['mercadolibre.orders'].orders_update_order_json({'id': False, 'order_json': oj}, meli=meli, config=company)
        so = env['mercadolibre.orders'].search([('order_id', '=', str(oid))]).sale_order
        self.assertTrue(so)
        return so.partner_id

    def test_country_of_the_selling_company(self):
        self.assertEqual(self._import(self.seller, 2000000000960001).country_id.code, 'UY')

    def test_single_company_does_not_change(self):
        self.assertEqual(self._import(self.main, 2000000000960002).country_id.code, 'US')

    def test_country_of_the_address_wins(self):
        self.assertEqual(self._import(self.seller, 2000000000960003, country='CL').country_id.code, 'CL')
