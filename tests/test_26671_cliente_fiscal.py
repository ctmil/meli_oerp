# -*- coding: utf-8 -*-
"""26.671 (un cliente): opción «Usar el contacto fiscal como cliente del pedido» + referencia sin «0,0» +
entrega sin nombre repetido.

Con «Importar clientes» el import arma el contacto fiscal (Modo 3: type=invoice, DNI/CUIT, sin padre,
meli_buyer_partner_id = perfil de ML) y lo pone como FACTURA; el CLIENTE de la venta sigue siendo el
perfil de ML. Con la opción, el cliente pasa a ser el contacto fiscal; la entrega (destinatario) y el
depósito no cambian; la factura sigue yendo al contacto fiscal (A/B según su condición de IVA).
Recorre el camino real orders_update_order_json con ML simulado (sin red). Correr:
  odoo-bin ... -i meli_oerp,l10n_ar --test-enable --test-tags meli_26671 --stop-after-init
"""
import glob
import importlib.util
import os
from unittest.mock import patch

from odoo.tests import common, tagged
from odoo.tools import mute_logger

try:
    from odoo.addons.meli_oerp.models.address_lock import (
        order_customer_id, clean_address_comment, strip_repeated_parent_name)
except ImportError:  # control: source sin el cambio (los tests tienen que FALLAR, no romper el módulo)
    order_customer_id = clean_address_comment = strip_repeated_parent_name = None

BUYER_ID = 10000671
OID_1 = 9000000000006711
OID_2 = 9000000000006712
CUIT = '20123456786'
DNI = '30126671'
RECEIVER_NAME = 'Receptor Prueba'
STREET_SHIP = 'Calle Entrega 100'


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


def _receiver():
    return {'address_line': STREET_SHIP, 'receiver_name': RECEIVER_NAME, 'zip_code': '1878',
            'city': {'name': 'La Plata'}, 'state': {'id': 'AR-B', 'name': 'Buenos Aires'},
            'country': {'id': 'AR', 'name': 'Argentina'},
            'comment': '0,0 Referencia: 0,0 Entre: Calle A y Calle B'}


def _order_json(oid):
    return {
        'id': oid, 'status': 'paid', 'status_detail': None,
        'date_created': '2026-12-21T10:00:00.000-03:00', 'date_closed': '2026-12-21T10:00:01.000-03:00',
        'total_amount': 1000.0, 'paid_amount': 1000.0, 'currency_id': 'ARS',
        'coupon': {'id': None, 'amount': 0},
        'order_items': [{'item': {'id': 'MLA006671', 'title': 'Prueba cliente fiscal', 'variation_id': None,
                                  'seller_sku': 'SKU006671', 'category_id': 'MLA1'},
                         'quantity': 1, 'unit_price': 1000.0, 'full_unit_price': 1000.0, 'currency_id': 'ARS'}],
        'payments': [{'id': int(str(oid)[-6:]) + 99000000, 'transaction_amount': 1000.0,
                      'total_paid_amount': 1000.0, 'currency_id': 'ARS', 'status': 'approved',
                      'coupon_amount': 0, 'shipping_cost': 0,
                      'date_created': '2026-12-21T10:00:01.000-03:00',
                      'date_last_modified': '2026-12-21T10:00:01.000-03:00'}],
        'buyer': {'id': BUYER_ID, 'nickname': 'PERFILFISCAL', 'first_name': 'Perfil', 'last_name': 'Mercadolibre',
                  'email': 'perfil6671@example.com', 'phone': {'area_code': '11', 'number': '45556671'}},
        'seller': {'id': 999671},
        'tags': ['paid'], 'context': {'channel': 'marketplace', 'site': 'MLA'},
        'shipping': {'id': None, 'receiver_address': _receiver()}, 'pack_id': None,
    }


def _billing_cuit_ri():
    return {'billing_info': {'doc_type': 'CUIT', 'doc_number': CUIT, 'additional_info': [
        {'type': 'TAXPAYER_TYPE_ID', 'value': 'IVA Responsable Inscripto'},
        {'type': 'BUSINESS_NAME', 'value': 'Sociedad Prueba S.A.S.'},
        {'type': 'DOC_TYPE', 'value': 'CUIT'}, {'type': 'DOC_NUMBER', 'value': CUIT},
    ]}}


def _billing_dni_cf():
    return {'billing_info': {'doc_type': 'DNI', 'doc_number': DNI, 'additional_info': [
        {'type': 'TAXPAYER_TYPE_ID', 'value': 'Consumidor Final'},
        {'type': 'FIRST_NAME', 'value': 'Maria Prueba'}, {'type': 'LAST_NAME', 'value': 'Fiscal'},
        {'type': 'DOC_TYPE', 'value': 'DNI'}, {'type': 'DOC_NUMBER', 'value': DNI},
    ]}}


@tagged('post_install', '-at_install', 'meli', 'meli_26671')
class TestClienteFiscalPuro(common.BaseCase):
    """Reglas puras (sin base)."""

    def setUp(self):
        super().setUp()
        self.assertIsNotNone(order_customer_id, 'source sin 26.671')

    def test_opcion_apagada_es_el_perfil(self):
        self.assertEqual(order_customer_id(False, 1, 2), 1)
        self.assertEqual(order_customer_id(False, 1, 2, current_id=1), 1)

    def test_opcion_prendida_es_el_fiscal(self):
        self.assertEqual(order_customer_id(True, 1, 2), 2)
        self.assertEqual(order_customer_id(True, 1, 2, current_id=1, can_change=True), 2)

    def test_sin_fiscal_propio_no_cambia(self):
        self.assertEqual(order_customer_id(True, 1, False), 1)
        self.assertEqual(order_customer_id(True, 1, 1), 1)

    def test_pegajosa(self):
        # ya está a nombre del fiscal: no vuelve al perfil aunque la opción se apague o no se pueda cambiar
        self.assertEqual(order_customer_id(False, 1, 2, current_id=2), 2)
        self.assertEqual(order_customer_id(True, 1, 2, current_id=2, can_change=False), 2)

    def test_confirmada_o_facturada_no_cambia(self):
        self.assertEqual(order_customer_id(True, 1, 2, current_id=1, can_change=False), 1)

    def test_predeterminados_y_factura_a_mano(self):
        self.assertEqual(order_customer_id(True, 1, 2, fixed_default=True), 1)
        self.assertEqual(order_customer_id(True, 1, 2, current_id=1, invoice_locked=True), 1)

    def test_referencia_sin_relleno(self):
        self.assertEqual(clean_address_comment('0,0 Referencia: 0,0 Entre: Calle A y Calle B'),
                         'Entre: Calle A y Calle B')
        self.assertEqual(clean_address_comment('3,B Referencia: casa blanca Entre: A y B'),
                         '3,B Referencia: casa blanca Entre: A y B')
        self.assertEqual(clean_address_comment('Referencia: portón verde'), 'Referencia: portón verde')
        self.assertEqual(clean_address_comment('Timbre 10'), 'Timbre 10')
        self.assertEqual(clean_address_comment('Referencia:casa  Entre: A'), 'Referencia:casa  Entre: A')
        self.assertFalse(clean_address_comment('0,0 Referencia: 0,0 Entre: 0,0'))
        self.assertFalse(clean_address_comment(''))
        self.assertFalse(clean_address_comment(None))

    def test_nombre_repetido(self):
        self.assertEqual(strip_repeated_parent_name('Juan Pérez, Juan Perez', 'Juan Pérez', 'Juan Perez'),
                         'Juan Perez')
        self.assertEqual(strip_repeated_parent_name('Juan Pérez, Ana Gómez', 'Juan Pérez', 'Ana Gómez'),
                         'Juan Pérez, Ana Gómez')


class _ImportMixin:
    """Importación por el camino real (orders_update_order_json) con ML simulado."""

    @classmethod
    def _setup_company(cls):
        cls.company = cls.env.company
        pricelist = cls.env['product.pricelist'].search([], limit=1) or \
            cls.env['product.pricelist'].create({'name': 'Lista ML'})
        cls.company.mercadolibre_pricelist = pricelist
        if 'mercadolibre_cron_get_orders_shipment_client' in cls.company._fields:
            cls.company.mercadolibre_cron_get_orders_shipment_client = True
        for fname, val in (('mercadolibre_billing_force_on_main', False),
                           ('mercadolibre_skip_same_name_billing_contact', False),
                           ('mercadolibre_merge_same_name_contacts', False)):
            if fname in cls.company._fields:
                cls.company[fname] = val
        cls.product = cls.env['product.product'].create({
            'name': 'Prueba cliente fiscal', 'taxes_id': [(5, 0, 0)], 'meli_id': 'MLA006671',
            'default_code': 'SKU006671'})

    def _opcion(self, val):
        if 'mercadolibre_order_partner_fiscal' in self.company._fields:
            self.company.mercadolibre_order_partner_fiscal = val
        elif val:
            self.fail('falta el campo mercadolibre_order_partner_fiscal (source sin 26.671)')

    def _import(self, oid, billing):
        oj = _order_json(oid)
        routes = [('/orders/%s/billing_info' % oid, billing),
                  ('/orders/%s/discounts' % oid, {}),
                  ('/orders/%s' % oid, oj),
                  ('/items/', {'id': 'MLA006671', 'title': 'Prueba cliente fiscal'})]
        with patch('odoo.addons.meli_oerp.models.orders.requests.get', return_value=_MPNoDisponible()), \
                mute_logger('odoo.addons.meli_oerp_multiple.models.sale'):
            res = self.env['mercadolibre.orders'].orders_update_order_json(
                {'id': False, 'order_json': oj}, meli=_FakeMeli(routes), config=self.company)
        self.assertFalse(isinstance(res, dict) and res.get('error'), res)
        so = self.env['sale.order'].search([('meli_order_id', '=', str(oid))], limit=1)
        self.assertTrue(so, "no se creó la venta %s: %s" % (oid, res))
        so.invalidate_recordset()
        return so

    def _perfil(self):
        return self.env['res.partner'].search([('meli_buyer_id', '=', str(BUYER_ID))], limit=1)


@tagged('post_install', '-at_install', 'meli', 'meli_26671')
class TestClienteFiscalImport(_ImportMixin, common.TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_company()

    def setUp(self):
        super().setUp()
        if 'l10n_ar_afip_responsibility_type_id' not in self.env['res.partner']._fields:
            self.skipTest('sin l10n_ar')
        if 'l10n_latam_identification_type_id' not in self.env['res.partner']._fields and not self.env['res.partner']._meli_ar_identifiers_active():
            self.skipTest('sin l10n_latam_base')
        self.company.country_id = self.env.ref('base.ar')
        Resp = self.env['l10n_ar.afip.responsibility.type']
        self.ri = Resp.search([('code', '=', '1')], limit=1)
        self.cf = Resp.search([('code', '=', '5')], limit=1)
        self._opcion(False)

    def _assert_entrega_del_destinatario(self, so):
        ship = so.partner_shipping_id
        self.assertEqual(ship.type, 'delivery')
        self.assertEqual(ship.parent_id, self._perfil(), "la entrega dejó de ser hija del perfil de ML")
        self.assertEqual(ship.name, RECEIVER_NAME)
        self.assertEqual(ship.street, STREET_SHIP)

    def test_1_control_sin_opcion_cliente_es_el_perfil(self):
        so = self._import(OID_1, _billing_dni_cf())
        perfil = self._perfil()
        self.assertEqual(so.partner_id, perfil)
        self.assertNotEqual(so.partner_invoice_id, perfil)
        self.assertEqual(so.partner_invoice_id._meli_document(), DNI)
        self._assert_entrega_del_destinatario(so)

    def test_2_consumidor_final_con_opcion(self):
        self._opcion(True)
        wh = self.env['sale.order'].new({'company_id': self.company.id}).warehouse_id
        so = self._import(OID_1, _billing_dni_cf())
        fiscal = so.partner_invoice_id
        self.assertEqual(so.partner_id, fiscal, "con la opción el cliente tiene que ser el contacto fiscal")
        self.assertEqual(fiscal._meli_document(), DNI)
        self.assertEqual(fiscal.l10n_ar_afip_responsibility_type_id, self.cf)
        self.assertFalse(fiscal.parent_id)
        self.assertEqual(fiscal.meli_buyer_partner_id, self._perfil(), "el perfil ML tiene que seguir vinculado")
        self._assert_entrega_del_destinatario(so)
        if wh:
            self.assertEqual(so.warehouse_id, wh, "cambió el depósito")
        # factura: al contacto fiscal (Consumidor Final => B en l10n_ar)
        self.assertEqual(so._prepare_invoice()['partner_id'], fiscal.id)
        self.assertEqual(so.meli_buyer_nickname, 'PERFILFISCAL')

    def test_3_responsable_inscripto_con_opcion(self):
        self._opcion(True)
        so = self._import(OID_2, _billing_cuit_ri())
        fiscal = so.partner_invoice_id
        self.assertEqual(so.partner_id, fiscal)
        self.assertEqual(fiscal._meli_document(), CUIT)
        self.assertEqual(fiscal.l10n_ar_afip_responsibility_type_id, self.ri)
        self.assertNotEqual(so.partner_shipping_id.name, fiscal.name, "la entrega va a otra persona")
        self._assert_entrega_del_destinatario(so)
        self.assertEqual(so._prepare_invoice()['partner_id'], fiscal.id)

    def test_4_reimport_no_vuelve_al_perfil(self):
        self._opcion(True)
        so = self._import(OID_1, _billing_dni_cf())
        fiscal, ship = so.partner_id, so.partner_shipping_id
        so = self._import(OID_1, _billing_dni_cf())
        self.assertEqual(so.partner_id, fiscal, "la re-importación devolvió la venta al perfil de ML")
        self.assertEqual(so.partner_shipping_id, ship)
        # apagar la opción después: la venta que ya está a nombre del fiscal se queda así
        self._opcion(False)
        so = self._import(OID_1, _billing_dni_cf())
        self.assertEqual(so.partner_id, fiscal)
        self.assertEqual(so.partner_invoice_id, fiscal)
        self.assertEqual(so.partner_shipping_id, ship)

    def test_5_borrador_existente_pasa_al_fiscal(self):
        so = self._import(OID_1, _billing_dni_cf())
        self.assertEqual(so.partner_id, self._perfil())
        ship, fiscal = so.partner_shipping_id, so.partner_invoice_id
        self._opcion(True)
        so = self._import(OID_1, _billing_dni_cf())
        self.assertEqual(so.partner_id, fiscal)
        self.assertEqual(so.partner_invoice_id, fiscal)
        self.assertEqual(so.partner_shipping_id, ship, "cambió la entrega al pasar el cliente al fiscal")

    def test_6_confirmada_no_cambia(self):
        so = self._import(OID_1, _billing_dni_cf())
        perfil = self._perfil()
        so.write({'state': 'sale'})
        self._opcion(True)
        so = self._import(OID_1, _billing_dni_cf())
        self.assertEqual(so.partner_id, perfil, "una venta confirmada no cambia de cliente")

    def test_7_contacto_predeterminado_manda(self):
        if 'mercadolibre_contact_partner' not in self.company._fields:
            self.skipTest('sin contacto predeterminado')
        generico = self.env['res.partner'].create({'name': 'Cliente ML genérico'})
        self.company.mercadolibre_contact_partner = generico
        self._opcion(True)
        so = self._import(OID_1, _billing_dni_cf())
        self.assertEqual(so.partner_id, generico)


@tagged('post_install', '-at_install', 'meli', 'meli_26671')
class TestClienteFiscalImportSinLocalizacion(_ImportMixin, common.TransactionCase):
    """Mismo recorrido sin l10n_ar (Odoo 20 core no la trae): cliente, entrega y re-importación."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_company()

    def setUp(self):
        super().setUp()
        self._opcion(False)

    def test_1_con_opcion_el_cliente_es_el_contacto_fiscal(self):
        so = self._import(OID_1, _billing_dni_cf())
        perfil = self._perfil()
        self.assertEqual(so.partner_id, perfil, "control: sin la opción el cliente es el perfil")
        fiscal, ship = so.partner_invoice_id, so.partner_shipping_id
        if fiscal == perfil:
            self.skipTest('sin contacto fiscal propio en esta base')
        self._opcion(True)
        so = self._import(OID_1, _billing_dni_cf())
        self.assertEqual(so.partner_id, fiscal)
        self.assertEqual(so.partner_invoice_id, fiscal)
        self.assertEqual(so.partner_shipping_id, ship)
        self.assertEqual(so._prepare_invoice()['partner_id'], fiscal.id)
        self._opcion(False)
        so = self._import(OID_1, _billing_dni_cf())
        self.assertEqual(so.partner_id, fiscal, "la re-importación devolvió la venta al perfil de ML")

    def test_2_venta_nueva_con_opcion(self):
        self._opcion(True)
        so = self._import(OID_2, _billing_cuit_ri())
        perfil = self._perfil()
        if so.partner_invoice_id == perfil:
            self.skipTest('sin contacto fiscal propio en esta base')
        self.assertEqual(so.partner_id, so.partner_invoice_id)
        self.assertEqual(so.partner_shipping_id.parent_id, perfil)
        self.assertEqual(so.partner_shipping_id.name, RECEIVER_NAME)


@tagged('post_install', '-at_install', 'meli', 'meli_26671')
class TestEntregaNombreYReferencia(common.TransactionCase):

    def setUp(self):
        super().setUp()
        self.assertIsNotNone(order_customer_id, 'source sin 26.671')
        P = self.env['res.partner']
        self.perfil = P.create({'name': 'Juan Pérez', 'meli_buyer_id': '99926671'})
        self.otro = P.create({'name': 'Juan Pérez'})

    def _child(self, parent, name, **kw):
        return self.env['res.partner'].create(dict({'name': name, 'type': 'delivery', 'parent_id': parent.id}, **kw))

    def test_1_entrega_con_el_mismo_nombre(self):
        self.assertEqual(self._child(self.perfil, 'Juan Perez').display_name, 'Juan Perez')

    def test_2_entrega_con_otro_nombre_igual_que_siempre(self):
        self.assertEqual(self._child(self.perfil, 'Ana Gómez').display_name, 'Juan Pérez, Ana Gómez')

    def test_3_contacto_que_no_es_de_ml_igual_que_siempre(self):
        self.assertEqual(self._child(self.otro, 'Juan Pérez').display_name, 'Juan Pérez, Juan Pérez')

    def test_4_migracion(self):
        sucia = self._child(self.perfil, 'Ana Gómez', street='Calle 1',
                            street2='0,0 Referencia: 0,0 Entre: Calle A y Calle B')
        sucia._meli_address_mark_synced()
        a_mano = self._child(self.perfil, 'Beto Gómez', street='Calle 2', street2='0,0 Referencia: 0,0')
        a_mano._meli_address_mark_synced()
        a_mano.write({'street': 'Calle 2 editada'})  # editada a mano después de la sincronización
        limpia = self._child(self.perfil, 'Carla Gómez', street='Calle 3', street2='Referencia: portón verde')
        found = glob.glob(os.path.join(os.path.dirname(os.path.dirname(__file__)), 'migrations', '*26.671',
                                       'post-migrate.py'))
        path = found and found[0]
        self.assertTrue(path, 'falta la migración 26.671')
        spec = importlib.util.spec_from_file_location('meli_26671_post_migrate', path)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        self.env.flush_all()
        m.migrate(self.env.cr, '26.670')
        self.env.invalidate_all()
        self.assertEqual(sucia.street2, 'Entre: Calle A y Calle B')
        self.assertFalse(sucia._meli_address_manually_edited(), "la limpieza dejó la entrega como editada a mano")
        self.assertEqual(a_mano.street2, '0,0 Referencia: 0,0', "tocó una dirección editada a mano")
        self.assertEqual(limpia.street2, 'Referencia: portón verde')
