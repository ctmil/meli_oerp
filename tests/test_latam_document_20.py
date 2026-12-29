# -*- coding: utf-8 -*-
"""Odoo 20: documento del comprador de Chile, Colombia, Brasil, Uruguay, Perú y Ecuador. Corre con la localización de cada país."""
from unittest.mock import patch

import requests

from odoo.tests import common, tagged

from .test_fiscal_por_venta import _billing_v2, _order_json, _Resp

# país: (sitio, moneda, [(doc_type, número, persona/empresa, vat esperado, identificadores esperados)])
CASES = {
    'CL': ('MLC', 'CLP', [('RUT', '760864285', 'BU', '76086428-5', {}), ('RUT', '123456785', 'CO', '12345678-5', {}),
                          ('RUN', '111111111', 'CO', '11111111-1', {})]),
    'CO': ('MCO', 'COP', [('NIT', '8001972684', 'BU', '800197268-4', {}), ('CC', '1020304050', 'CO', False, {'CO_CC': '1020304050'}),
                          ('CE', '512345', 'CO', False, {'CO_CE': '512345'})]),
    'BR': ('MLB', 'BRL', [('CNPJ', '11222333000181', 'BU', '11222333000181', {}), ('CPF', '52998224725', 'CO', False, {'BR_CN': '52998224725'})]),
    'UY': ('MLU', 'UYU', [('RUT', '211003420017', 'BU', '211003420017', {}), ('CI', '12345672', 'CO', False, {'UY_CI': '12345672'})]),
    'PE': ('MPE', 'PEN', [('RUC', '20100047218', 'BU', '20100047218', {}), ('DNI', '10117410', 'CO', False, {'PE_DNI': '10117410'}),
                          ('CE', '001234567', 'CO', False, {'PE_IDCR': '001234567'})]),
    'EC': ('MEC', 'USD', [('RUC', '1792060346001', 'BU', '1792060346001', {}), ('CI', '1710034065', 'CO', False, {'EC_DNI': '1710034065'})]),
}


class _Meli:
    access_token = 'TEST'

    def __init__(self, routes):
        self.routes = routes

    def get(self, path, params=None, **kwargs):
        return next((_Resp(data) for prefix, data in self.routes if path.startswith(prefix)), _Resp({}))

    def need_login(self):
        return False


def installed_country(env):
    """País con localización de Odoo 20 instalada, o False."""
    installed = env['ir.module.module'].search([('name', 'in', ['l10n_%s' % c.lower() for c in CASES]), ('state', '=', 'installed')])
    if 'l10n_latam_identification_type_id' in env['res.partner']._fields or not installed:
        return False
    return installed[0].name[-2:].upper()


class LatamMixin:

    def _setup_latam(self):
        self.Partner = self.env['res.partner']
        self.code = installed_country(self.env)
        if not self.code:
            self.skipTest('sin la localización de Odoo 20 de alguno de estos países')
        self.site, self.currency, self.cases = CASES[self.code]
        self.company = self.env.company
        self.company.country_id = self.env.ref('base.' + self.code.lower())
        self.env['res.currency'].with_context(active_test=False).search([('name', '=', self.currency)]).active = True
        self.company.mercadolibre_pricelist = self.env['product.pricelist'].create({'name': 'Lista ML'})
        self.company.mercadolibre_cron_get_orders_shipment_client = True
        self.env['product.product'].create({
            'name': 'Prueba', 'taxes_id': [(5, 0, 0)], 'meli_id': 'MLA900708', 'default_code': 'SKU900708'})

    def _import(self, n, case, buyer=None):
        return self._import_sale(n, case, buyer).partner_invoice_id

    def _import_sale(self, n, case, buyer=None):
        doc_type, number, kind = case[:3]
        oid = 2000000000950000 + n
        oj = _order_json(oid)
        oj.update(site_id=self.site, currency_id=self.currency)
        oj['buyer'].update(id=950000 + (n if buyer is None else buyer), nickname='COMPRADOR%s' % n, billing_info={'id': 'B%s' % n})
        for line in oj['order_items'] + oj['payments']:
            line['currency_id'] = self.currency
        oj['payments'][0]['id'] = 95000 + n
        business = kind == 'BU'
        billing = dict(_billing_v2(doc_type, number, None, kind, 'Empresa SA' if business else 'Ana', '' if business else 'Prueba'), site_id=self.site)
        if not number:
            billing = {'billing_info': {}}
        meli = _Meli([('/orders/billing-info/', billing), ('/orders/%s/' % oid, {}), ('/orders/%s' % oid, oj),
                      ('/items/', {'id': 'MLA900708', 'attributes': []})])
        with patch('odoo.addons.meli_oerp.models.orders.requests.get', side_effect=requests.exceptions.ConnectionError('sin red')):
            self.env['mercadolibre.orders'].orders_update_order_json(
                {'id': False, 'order_json': oj}, meli=meli, config=self.company)
        self.env.flush_all()
        self.env.invalidate_all()
        so = self.env['mercadolibre.orders'].search([('order_id', '=', str(oid))]).sale_order
        self.assertTrue(so)
        return so

    def _check(self, partner, case):
        self.assertEqual((partner.vat, partner.additional_identifiers or {}), case[3:])
        self.assertEqual(partner.country_id, self.company.country_id)


@tagged('post_install', '-at_install', 'meli', 'meli_latam_document')
class TestLatamDocument20(LatamMixin, common.TransactionCase):

    def setUp(self):
        super().setUp()
        self._setup_latam()

    def test_document(self):
        for n, case in enumerate(self.cases):
            with self.subTest(case[:2]):
                self._check(self._import(n, case), case)

    def test_reimport_and_second_sale_reuse_the_contact(self):
        for force in (True, False):
            self.company.mercadolibre_billing_force_on_main = force
            for n, case in enumerate(self.cases):
                n += 10 if force else 20
                with self.subTest(case[:2], force=force):
                    first = self._import(n, case, buyer=n)
                    total = self.Partner.search_count([])
                    self.assertEqual(self._import(n, case, buyer=n), first)
                    self.assertEqual(self._import(n + 100, case, buyer=n), first)
                    self.assertEqual(self.Partner.search_count([]), total)
                    self._check(first, case)

    def test_two_documents_do_not_mix(self):
        """El mismo comprador con dos documentos: cada venta con el suyo."""
        self.company.mercadolibre_billing_force_on_main = True
        a = self._import(40, self.cases[0], buyer=40)
        b = self._import(41, self.cases[1], buyer=40)
        self.assertNotEqual(a, b)
        self.assertEqual(self._import(40, self.cases[0], buyer=40), a)
        self._check(a, self.cases[0])
        self._check(b, self.cases[1])

    def test_document_domain(self):
        for n, case in enumerate(self.cases):
            with self.subTest(case[:2]):
                partner = self._import(50 + n, case)
                self.assertIn(partner, self.Partner.search(self.Partner._meli_document_domain(case[1])))

    def test_invalid_document_does_not_stop_the_sale(self):
        bad = {'CL': ('RUT', '760864281', 'BU'), 'CO': ('NIT', '8001972681', 'BU'), 'BR': ('CPF', '52998224700', 'CO'),
               'UY': ('RUT', '211003420011', 'BU'), 'PE': ('RUC', '20100047211', 'BU'), 'EC': ('CI', '1710034061', 'CO')}[self.code]
        self.assertTrue(self._import(60, bad))

    def test_country_data(self):
        if self.code == 'CL':
            company, person = self._import(70, self.cases[0]), self._import(71, self.cases[1])
            self.assertEqual((company.l10n_cl_sii_taxpayer_type, person.l10n_cl_sii_taxpayer_type), ('1', '3'))
        elif self.code == 'CO':
            codes = [self._import(70 + n, case).l10n_co_dian_id_code for n, case in enumerate(self.cases)]
            self.assertEqual(codes, ['31', '13', '22'])
        elif self.code == 'PE':
            self.assertEqual([self._import(70 + n, case).l10n_pe_sunat_id_code for n, case in enumerate(self.cases)], ['6', '1', 'B'])
        elif self.code in ('UY', 'EC'):
            values = [self._import(70 + n, case)._get_preferred_legal_entity_identifier_vals()['value'] for n, case in enumerate(self.cases)]
            self.assertEqual(values, [case[1] for case in self.cases])
        else:
            values = [self._import(70 + n, case)._get_preferred_legal_entity_identifier_vals()['value'] for n, case in enumerate(self.cases)]
            self.assertEqual(values, ['11222333000181', '52998224725'])
            self.assertEqual([self._import(70 + n, case).is_company for n, case in enumerate(self.cases)], [True, False])
