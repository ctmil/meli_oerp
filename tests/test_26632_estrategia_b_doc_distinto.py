# -*- coding: utf-8 -*-
"""26.632: Estrategia B no reescribe el contacto principal con OTRO documento.

Con mercadolibre_billing_force_on_main (Estrategia B, default) el import mantenia UN contacto por
comprador ML y en CADA venta le escribia nombre + documento + condicion IVA de la facturacion de esa
venta. Si el comprador facturaba una vez a un CUIT (Factura A) y despues a su DNI (Factura B), la
factura A ya emitida -con CAE al CUIT- pasaba a mostrar el DNI: el receptor en Odoo dejaba de ser el
que recibio ARCA (un cliente).

Ahora: los fiscales van al principal SOLO si no tiene documento (y no facturo) o es el MISMO; si
difiere, contacto fiscal Modo 3 (type=invoice, meli_buyer_partner_id = principal) y la venta factura
a ese. Control: el comprador que siempre factura al mismo documento sigue en el principal.
Sin red: ML simulado. Correr:
  odoo-bin ... -i meli_oerp,l10n_ar --test-enable --test-tags meli_26632 --stop-after-init
"""
from unittest.mock import patch

from odoo.tests import common, tagged
from odoo.tools import mute_logger

try:
    from odoo.addons.meli_oerp.models.orders import _meli_doc_key, _meli_fiscal_on_main_decision
except ImportError:  # control: source sin el fix (la integracion tiene que FALLAR, no romper el modulo)
    _meli_fiscal_on_main_decision = None

    def _meli_doc_key(doc):
        return ''.join(c for c in str(doc or '') if c.isalnum()).upper()

BUYER_ID = 10000101
OID_A = 2000000000000101
OID_B = 2000000000000102
CUIT = '20123456786'
DNI = '30123456'


class _MPNoDisponible:
    ok = False
    status_code = 503

    def __bool__(self):
        return False

    def json(self):
        return {}


class _Resp:
    status_code = 200
    ok = True

    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


class _FakeMeli:
    access_token = 'TEST'

    def __init__(self, routes):
        self.routes = routes

    def get(self, path, params=None, **kwargs):
        for prefix, data in self.routes:
            if path.startswith(prefix):
                return _Resp(data)
        return _Resp({})

    def need_login(self):
        return False


def _order_json(oid):
    return {
        'id': oid, 'status': 'paid', 'status_detail': None,
        'date_created': '2026-11-02T10:00:00.000-03:00', 'date_closed': '2026-11-02T10:00:01.000-03:00',
        'total_amount': 1000.0, 'paid_amount': 1000.0, 'currency_id': 'ARS',
        'coupon': {'id': None, 'amount': 0},
        'order_items': [{'item': {'id': 'MLA000101', 'title': 'Prueba doc distinto', 'variation_id': None,
                                  'seller_sku': 'SKU000101', 'category_id': 'MLA1'},
                         'quantity': 1, 'unit_price': 1000.0, 'full_unit_price': 1000.0, 'currency_id': 'ARS'}],
        'payments': [{'id': int(str(oid)[-6:]) + 99000000, 'transaction_amount': 1000.0,
                      'total_paid_amount': 1000.0, 'currency_id': 'ARS', 'status': 'approved',
                      'coupon_amount': 0, 'shipping_cost': 0,
                      'date_created': '2026-11-02T10:00:01.000-03:00',
                      'date_last_modified': '2026-11-02T10:00:01.000-03:00'}],
        'buyer': {'id': BUYER_ID, 'nickname': 'COMPRADORDOC', 'first_name': 'Juana', 'last_name': 'Prueba',
                  'email': 'juana@example.com', 'phone': {'area_code': '11', 'number': '45556666'}},
        'seller': {'id': 999101},
        'tags': ['paid'], 'context': {'channel': 'marketplace', 'site': 'MLA'},
        'shipping': {'id': None}, 'pack_id': None,
    }


def _billing_cuit_ri():
    return {'billing_info': {'doc_type': 'CUIT', 'doc_number': CUIT, 'additional_info': [
        {'type': 'TAXPAYER_TYPE_ID', 'value': 'IVA Responsable Inscripto'},
        {'type': 'BUSINESS_NAME', 'value': 'Fiscal Prueba Sociedad'},
        {'type': 'DOC_TYPE', 'value': 'CUIT'}, {'type': 'DOC_NUMBER', 'value': CUIT},
    ]}}


def _billing_dni_cf():
    return {'billing_info': {'doc_type': 'DNI', 'doc_number': DNI, 'additional_info': [
        {'type': 'TAXPAYER_TYPE_ID', 'value': 'Consumidor Final'},
        {'type': 'FIRST_NAME', 'value': 'Juana'}, {'type': 'LAST_NAME', 'value': 'Fiscal'},
        {'type': 'DOC_TYPE', 'value': 'DNI'}, {'type': 'DOC_NUMBER', 'value': DNI},
    ]}}


@tagged('post_install', '-at_install', 'meli', 'meli_26632')
class TestDecisionFiscalOnMain(common.BaseCase):
    """Regla pura (sin base)."""

    def setUp(self):
        super().setUp()
        if _meli_fiscal_on_main_decision is None:
            self.skipTest('source sin 26.632')

    def test_doc_key(self):
        self.assertEqual(_meli_doc_key('20-12345678-6'), '20123456786')
        self.assertEqual(_meli_doc_key(' 20123456786 '), '20123456786')
        self.assertEqual(_meli_doc_key(None), '')
        self.assertEqual(_meli_doc_key(False), '')

    def test_mismo_documento_va_al_principal(self):
        self.assertEqual(_meli_fiscal_on_main_decision('20-12345678-6', CUIT, True)[0], 'main')

    def test_documento_distinto_va_a_contacto_fiscal(self):
        self.assertEqual(_meli_fiscal_on_main_decision(CUIT, DNI, False)[0], 'fiscal')
        # DNI contenido en el CUIT: misma persona, pero OTRO receptor para ARCA
        self.assertEqual(_meli_fiscal_on_main_decision('12345678', '27123456784', False)[0], 'fiscal')

    def test_principal_sin_documento(self):
        self.assertEqual(_meli_fiscal_on_main_decision(False, DNI, False)[0], 'main')
        # guarda: ya facturo sin documento => no se le escribe uno
        self.assertEqual(_meli_fiscal_on_main_decision(False, DNI, True)[0], 'fiscal')

    def test_generico_conserva_comportamiento(self):
        self.assertEqual(_meli_fiscal_on_main_decision('AAA010101AA1', 'XAXX010101000', True,
                                                       ['XAXX010101000'])[0], 'main')


@tagged('post_install', '-at_install', 'meli', 'meli_26632')
class TestEstrategiaBDocDistinto(common.TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        pricelist = cls.env['product.pricelist'].search([], limit=1) or \
            cls.env['product.pricelist'].create({'name': 'Lista ML'})
        cls.company.mercadolibre_pricelist = pricelist
        if 'mercadolibre_cron_get_orders_shipment_client' in cls.company._fields:
            cls.company.mercadolibre_cron_get_orders_shipment_client = True
        for fname, val in (('mercadolibre_billing_force_on_main', True),
                           ('mercadolibre_skip_same_name_billing_contact', False)):
            if fname in cls.company._fields:
                cls.company[fname] = val
        cls.product = cls.env['product.product'].create({
            'name': 'Prueba doc distinto', 'taxes_id': [(5, 0, 0)], 'meli_id': 'MLA000101', 'default_code': 'SKU000101'})

    def setUp(self):
        super().setUp()
        if 'l10n_ar_afip_responsibility_type_id' not in self.env['res.partner']._fields:
            self.skipTest('sin l10n_ar')
        if 'l10n_latam_identification_type_id' not in self.env['res.partner']._fields and not self.env['res.partner']._meli_ar_identifiers_active():
            # el bloque AR de orders.py escribe el documento sólo con l10n_latam_base (Odoo 20 core no lo trae)
            self.skipTest('sin l10n_latam_base')
        if 'mercadolibre_billing_force_on_main' not in self.company._fields:
            self.skipTest('sin mercadolibre_billing_force_on_main')
        self.company.country_id = self.env.ref('base.ar')
        Resp = self.env['l10n_ar.afip.responsibility.type']
        self.ri = Resp.search([('code', '=', '1')], limit=1)
        self.cf = Resp.search([('code', '=', '5')], limit=1)

    def _import(self, oid, billing):
        routes = [('/orders/%s/billing_info' % oid, billing),
                  ('/orders/%s/discounts' % oid, {}),
                  ('/orders/%s' % oid, _order_json(oid)),
                  ('/items/', {'id': 'MLA000101', 'title': 'Prueba doc distinto'})]
        with patch('odoo.addons.meli_oerp.models.orders.requests.get', return_value=_MPNoDisponible()), \
                mute_logger('odoo.addons.meli_oerp_multiple.models.sale'):
            res = self.env['mercadolibre.orders'].orders_update_order_json(
                {'id': False, 'order_json': _order_json(oid)}, meli=_FakeMeli(routes), config=self.company)
        self.assertFalse(isinstance(res, dict) and res.get('error'), res)
        so = self.env['sale.order'].search([('meli_order_id', '=', str(oid))], limit=1)
        self.assertTrue(so, "no se creo la venta %s: %s" % (oid, res))
        return so

    def _principal(self):
        return self.env['res.partner'].search([('meli_buyer_id', '=', str(BUYER_ID))], limit=1)

    def test_1_cuit_ri_y_despues_dni_cf(self):
        so_a = self._import(OID_A, _billing_cuit_ri())
        fiscal_a = so_a.partner_invoice_id
        self.assertEqual(_meli_doc_key(fiscal_a._meli_document()), CUIT)
        self.assertEqual(fiscal_a.l10n_ar_afip_responsibility_type_id, self.ri)
        nombre_a = fiscal_a.name

        so_b = self._import(OID_B, _billing_dni_cf())
        fiscal_b = so_b.partner_invoice_id
        # la 1a venta (Factura A al CUIT) sigue apuntando a un contacto con el CUIT RI
        fiscal_a.invalidate_recordset()
        so_a.invalidate_recordset()
        self.assertEqual(_meli_doc_key(so_a.partner_invoice_id._meli_document()), CUIT,
                         "la venta con Factura A paso a mostrar otro documento: %s" % so_a.partner_invoice_id._meli_document())
        self.assertEqual(so_a.partner_invoice_id.l10n_ar_afip_responsibility_type_id, self.ri)
        self.assertEqual(so_a.partner_invoice_id.name, nombre_a)
        # la 2a factura va al DNI CF, en OTRO contacto, vinculado al comprador
        self.assertEqual(_meli_doc_key(fiscal_b._meli_document()), DNI)
        self.assertEqual(fiscal_b.l10n_ar_afip_responsibility_type_id, self.cf)
        self.assertNotEqual(fiscal_b, so_a.partner_invoice_id)
        principal = self._principal()
        self.assertIn(principal, (fiscal_b, fiscal_b.meli_buyer_partner_id, so_a.partner_invoice_id))
        if fiscal_b != principal:
            self.assertEqual(fiscal_b.type, 'invoice')
            self.assertEqual(fiscal_b.meli_buyer_partner_id, principal)

    def test_2_control_mismo_documento_sigue_en_el_principal(self):
        so_a = self._import(OID_A, _billing_dni_cf())
        so_b = self._import(OID_B, _billing_dni_cf())
        principal = self._principal()
        self.assertEqual(so_a.partner_invoice_id, principal)
        self.assertEqual(so_b.partner_invoice_id, principal)
        self.assertEqual(_meli_doc_key(principal._meli_document()), DNI)
        self.assertFalse(self.env['res.partner'].search_count([
            ('meli_buyer_partner_id', '=', principal.id), ('type', '=', 'invoice')]),
            "comprador que factura siempre igual: no tiene que nacer un contacto fiscal aparte")

    def test_3_principal_sin_documento_recibe_el_de_la_venta(self):
        prev = self.env['res.partner'].create({'name': 'Juana Prueba', 'meli_buyer_id': str(BUYER_ID)})
        so = self._import(OID_A, _billing_dni_cf())
        self.assertEqual(so.partner_invoice_id, prev)
        self.assertEqual(_meli_doc_key(prev._meli_document()), DNI)

    def test_4_guarda_principal_sin_documento_con_facturas_posteadas(self):
        prev = self.env['res.partner'].create({'name': 'Juana Prueba', 'meli_buyer_id': str(BUYER_ID)})
        Orders = type(self.env['mercadolibre.orders'])
        with patch.object(Orders, '_meli_partner_has_posted_invoices', lambda rec, p: True, create=True):
            so = self._import(OID_A, _billing_dni_cf())
        self.assertFalse(prev._meli_document(), "se le escribio documento a un contacto que ya facturo sin documento")
        self.assertNotEqual(so.partner_invoice_id, prev)
        self.assertEqual(_meli_doc_key(so.partner_invoice_id._meli_document()), DNI)


@tagged('post_install', '-at_install', 'meli', 'meli_26632')
class TestEstrategiaBDocDistintoGenerico(common.TransactionCase):
    """Misma regla sin localizacion: el documento entra por fix_locals (canal de las localizaciones,
    como en test_billing_address_misma_fuente). Cubre las series donde el bloque AR no aplica
    (Odoo 20 core no trae l10n_latam_base)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        pricelist = cls.env['product.pricelist'].search([], limit=1) or \
            cls.env['product.pricelist'].create({'name': 'Lista ML'})
        cls.company.mercadolibre_pricelist = pricelist
        if 'mercadolibre_cron_get_orders_shipment_client' in cls.company._fields:
            cls.company.mercadolibre_cron_get_orders_shipment_client = True
        for fname, val in (('mercadolibre_billing_force_on_main', True),
                           ('mercadolibre_skip_same_name_billing_contact', False)):
            if fname in cls.company._fields:
                cls.company[fname] = val
        cls.product = cls.env['product.product'].create({
            'name': 'Prueba doc distinto', 'taxes_id': [(5, 0, 0)], 'meli_id': 'MLA000101', 'default_code': 'SKU000101'})

    def setUp(self):
        super().setUp()
        if 'mercadolibre_billing_force_on_main' not in self.company._fields:
            self.skipTest('sin mercadolibre_billing_force_on_main')

    def _import(self, oid, doc, name):
        routes = [('/orders/%s/billing_info' % oid, {'billing_info': {'additional_info': [
                      {'type': 'FIRST_NAME', 'value': name}]}}),
                  ('/orders/%s/discounts' % oid, {}),
                  ('/orders/%s' % oid, _order_json(oid)),
                  ('/items/', {'id': 'MLA000101', 'title': 'Prueba doc distinto'})]
        Orders = type(self.env['mercadolibre.orders'])
        _orig = Orders.fix_locals

        def _fix_locals_doc(rec, Receiver={}, Buyer={}):
            out = _orig(rec, Receiver=Receiver, Buyer=Buyer)
            out['vat'] = doc
            return out

        with patch('odoo.addons.meli_oerp.models.orders.requests.get', return_value=_MPNoDisponible()), \
                patch.object(Orders, 'fix_locals', _fix_locals_doc), \
                mute_logger('odoo.addons.meli_oerp_multiple.models.sale'):
            res = self.env['mercadolibre.orders'].orders_update_order_json(
                {'id': False, 'order_json': _order_json(oid)}, meli=_FakeMeli(routes), config=self.company)
        self.assertFalse(isinstance(res, dict) and res.get('error'), res)
        so = self.env['sale.order'].search([('meli_order_id', '=', str(oid))], limit=1)
        self.assertTrue(so, "no se creo la venta %s: %s" % (oid, res))
        return so

    def test_g1_otro_documento_no_reescribe_la_venta_anterior(self):
        so_a = self._import(OID_A, CUIT, 'Fiscal Prueba Sociedad')
        self.assertEqual(_meli_doc_key(so_a.partner_invoice_id._meli_document()), CUIT)
        so_b = self._import(OID_B, DNI, 'Juana Prueba Fiscal')
        so_a.invalidate_recordset()
        self.assertEqual(_meli_doc_key(so_a.partner_invoice_id._meli_document()), CUIT,
                         "la venta anterior paso a mostrar otro documento: %s" % so_a.partner_invoice_id._meli_document())
        self.assertEqual(_meli_doc_key(so_b.partner_invoice_id._meli_document()), DNI)
        self.assertNotEqual(so_a.partner_invoice_id, so_b.partner_invoice_id)

    def test_g2_control_mismo_documento(self):
        so_a = self._import(OID_A, DNI, 'Juana Prueba Fiscal')
        so_b = self._import(OID_B, DNI, 'Juana Prueba Fiscal')
        principal = self.env['res.partner'].search([('meli_buyer_id', '=', str(BUYER_ID))], limit=1)
        self.assertEqual(so_a.partner_invoice_id, principal)
        self.assertEqual(so_b.partner_invoice_id, principal)
        self.assertEqual(_meli_doc_key(principal._meli_document()), DNI)
