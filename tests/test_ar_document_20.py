# -*- coding: utf-8 -*-
"""Odoo 20: el documento del comprador argentino queda en vat (CUIT) o en los identificadores (DNI y otros)."""
from odoo.tests import common, tagged

from .test_26671_cliente_fiscal import CUIT, DNI, OID_1, OID_2, _ImportMixin, _billing_cuit_ri, _billing_dni_cf


@tagged('post_install', '-at_install', 'meli', 'meli_ar_document')
class TestArDocument20(_ImportMixin, common.TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_company()

    def setUp(self):
        super().setUp()
        self.Partner = self.env['res.partner']
        if not self.Partner._meli_ar_identifiers_active():
            self.skipTest('sin l10n_ar de Odoo 20')
        self.company.country_id = self.env.ref('base.ar')
        self._opcion(False)

    def _arca(self, partner):
        return (partner.l10n_ar_afip_code, partner.l10n_ar_afip_id_value,
                partner.l10n_ar_afip_responsibility_type_id.code)

    def test_cuit(self):
        fiscal = self._import(OID_2, _billing_cuit_ri()).partner_invoice_id
        self.assertEqual(fiscal.vat, CUIT)
        self.assertEqual(self._arca(fiscal), ('80', CUIT, '1'))

    def test_dni(self):
        fiscal = self._import(OID_1, _billing_dni_cf()).partner_invoice_id
        self.assertFalse(fiscal.vat)
        self.assertEqual(fiscal.additional_identifiers, {'AR_DNI': DNI})
        self.assertEqual(self._arca(fiscal), ('96', DNI, '5'))

    def test_dni_se_reusa(self):
        """Dos ventas con el mismo DNI comparten el contacto fiscal, y reimportar no lo duplica."""
        first = self._import(OID_1, _billing_dni_cf()).partner_invoice_id
        self._import(OID_1, _billing_dni_cf())
        second = self._import(OID_2, _billing_dni_cf()).partner_invoice_id
        self.assertEqual(first, second)
        self.assertEqual(self.Partner.search_count([('l10n_ar_afip_id_value', '=', DNI), ('type', '=', 'invoice')]), 1)

    def test_documento_invalido_no_frena_la_venta(self):
        billing = _billing_cuit_ri()
        billing['billing_info']['doc_number'] = '20123456780'
        for info in billing['billing_info']['additional_info']:
            if info['type'] == 'DOC_NUMBER':
                info['value'] = '20123456780'
        so = self._import(OID_2, billing)
        self.assertTrue(so.partner_invoice_id)

    def test_sin_documento_es_consumidor_final(self):
        buyer = self.Partner.create({'name': 'Comprador sin documento', 'country_id': self.env.ref('base.ar').id})
        Orders = self.env['mercadolibre.orders']
        self.assertTrue(Orders._meli_ar_default_consumidor_final(buyer, self.company))
        self.assertEqual(self._arca(buyer), ('99', '0', '5'))
        self.assertFalse(Orders._meli_ar_default_consumidor_final(buyer, self.company), 'no se vuelve a escribir')

    def test_sin_documento_no_pisa_un_dni(self):
        buyer = self.Partner.create({'name': 'Con DNI', 'country_id': self.env.ref('base.ar').id,
                                     'additional_identifiers': {'AR_DNI': DNI}})
        self.assertFalse(self.env['mercadolibre.orders']._meli_ar_default_consumidor_final(buyer, self.company))
        self.assertEqual(buyer._meli_document(), DNI)
