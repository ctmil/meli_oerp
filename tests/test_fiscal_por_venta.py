# -*- coding: utf-8 -*-
"""Dos compras del mismo usuario de ML con datos fiscales distintos no se mezclan.

El mismo comprador hace una compra con CUIT / Responsable Inscripto y otra con DNI / Consumidor Final: cada
venta (tambien la de un pack, y la que crea el envio mas tarde) factura con SUS datos, y una venta facturada
o bloqueada no cambia. Camino real: ordenes con pack_id y envio; ML simulado (un POST/PUT hace fallar la
prueba). Documentos ficticios.
"""
import copy
import unittest
from unittest.mock import patch

import requests

from odoo.tests import common, tagged

OID = 2000000000900708
BUYER_ID = 900708001
BILLING_ID = 'BI900708'
class _Resp:
    status_code = 200
    ok = True

    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


def _order_json(oid=OID):
    return {
        'id': oid, 'status': 'paid', 'status_detail': None, 'site_id': 'MLA',
        'date_created': '2026-10-25T10:00:00.000-03:00', 'date_closed': '2026-10-25T10:00:01.000-03:00',
        'total_amount': 1000.0, 'paid_amount': 1000.0, 'currency_id': 'ARS',
        'coupon': {'id': None, 'amount': 0},
        'order_items': [{'item': {'id': 'MLA900708', 'title': 'Prueba 1', 'variation_id': None,
                                  'seller_sku': 'SKU900708', 'category_id': 'MLA1'},
                         'quantity': 1, 'unit_price': 1000.0, 'full_unit_price': 1000.0, 'currency_id': 'ARS'}],
        'payments': [{'id': 99900708, 'transaction_amount': 1000.0, 'total_paid_amount': 1000.0,
                      'currency_id': 'ARS', 'status': 'approved', 'coupon_amount': 0,
                      'shipping_cost': 0, 'date_created': '2026-10-25T10:00:01.000-03:00',
                      'date_last_modified': '2026-10-25T10:00:01.000-03:00'}],
        'buyer': {'id': BUYER_ID, 'nickname': 'COMPRADOR', 'first_name': 'Comprador', 'last_name': 'Prueba',
                  'name': 'Comprador Prueba', 'email': 'c1@example.com',
                  'phone': {'area_code': '11', 'number': '45556666'}, 'billing_info': {'id': BILLING_ID}},
        'seller': {'id': 900999},
        'tags': ['paid'], 'context': {'channel': 'marketplace', 'site': 'MLA'},
        'shipping': {'id': None}, 'pack_id': None,
    }


def _billing_v2(doc_type, number, taxpayer=None, cust_type='CO', name='Comprador', last_name='Prueba'):
    bi = {'name': name, 'last_name': last_name,
          'identification': {'type': doc_type, 'number': number},
          'address': {'street_name': 'Calle', 'street_number': '123', 'city_name': 'CABA',
                      'state': {'name': 'Capital Federal'}, 'zip_code': '1000'},
          'attributes': {'cust_type': cust_type}}
    if taxpayer:
        bi['taxes'] = {'taxpayer_type': {'description': taxpayer}}
    return {'site_id': 'MLA', 'buyer': {'billing_info': bi}}


BUYER = 900911001
CUIT = '20123456786'
DNI = '12345678'
A, B, C = 2000000000911101, 2000000000911102, 2000000000911103


class _Meli:
    access_token = 'TEST'

    def __init__(self, routes):
        self.routes = routes

    def get(self, path, params=None, **kwargs):
        for prefix, data in self.routes:
            if path.startswith(prefix):
                return _Resp(copy.deepcopy(data))
        return _Resp({})

    def post(self, *a, **k):
        raise AssertionError("escritura en ML desde una prueba: %s" % (a,))

    put = post

    def need_login(self):
        return False


def _ri():
    return _billing_v2('CUIT', CUIT, 'IVA Responsable Inscripto', cust_type='BU', name='Empresa Prueba SA', last_name='')


def _cf():
    return _billing_v2('DNI', DNI, 'Consumidor Final', name='Juana', last_name='Fiscal')


@tagged('post_install', '-at_install', 'meli', 'meli_fiscal_por_venta')
class TestFiscalPorVenta(common.TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if 'l10n_ar.afip.responsibility.type' not in cls.env:
            raise unittest.SkipTest('sin l10n_ar')
        cls.company = cls.env.company
        cls.company.country_id = cls.env.ref('base.ar')
        pricelist = cls.env['product.pricelist'].search([], limit=1) or \
            cls.env['product.pricelist'].create({'name': 'Lista ML'})
        cls.company.mercadolibre_pricelist = pricelist
        cls.product = cls.env['product.product'].create({
            'name': 'Prueba 1', 'taxes_id': [(5, 0, 0)], 'meli_id': 'MLA900708', 'default_code': 'SKU900708'})
        Resp = cls.env['l10n_ar.afip.responsibility.type']
        cls.ri = Resp.search([('code', '=', '1')], limit=1)
        cls.cf = Resp.search([('code', '=', '5')], limit=1)
        cls.company.l10n_ar_afip_responsibility_type_id = cls.ri
        # Con meli_oerp_multiple el flujo recibe la configuracion de la CUENTA ML.
        cls.config = cls.company
        if 'mercadolibre.configuration' in cls.env:
            wh = cls.env['stock.warehouse'].search([('company_id', '=', cls.company.id)], limit=1)
            cls.config = cls.env['mercadolibre.configuration'].create({
                'name': 'Cuenta ML', 'mode': 'production', 'company_id': cls.company.id,
                'mercadolibre_pricelist': pricelist.id, 'mercadolibre_buying_mode': 'buy_it_now',
                'mercadolibre_currency': 'ARS', 'mercadolibre_stock_warehouse': wh.id,
                'mercadolibre_stock_warehouse_full': wh.id})
        if 'mercadolibre_cron_get_orders_shipment_client' in cls.config._fields:
            cls.config.mercadolibre_cron_get_orders_shipment_client = True  # importar clientes

    def _letters(self, partner):
        vals = {'name': 'Ventas ML', 'code': 'VML', 'type': 'sale', 'company_id': self.company.id}
        if 'l10n_ar_is_pos' in self.env['account.journal']._fields:
            vals['l10n_ar_is_pos'] = True
        journal = self.env['account.journal'].new(vals)
        return sorted(journal._get_journal_letter(counterpart_partner=partner))

    def _doc_vals(self, doc):
        """Donde guarda el documento cada version de Odoo."""
        if self.env['res.partner']._meli_ar_identifiers_active():
            return {'vat': doc} if doc == CUIT else {'vat': False, 'additional_identifiers': {'AR_DNI': doc}}
        code = '80' if doc == CUIT else '96'
        return {'vat': doc, 'l10n_latam_identification_type_id': self.env['l10n_latam.identification.type'].search(
            [('l10n_ar_afip_code', '=', code)], limit=1).id}

    def _strategy_b(self, on):
        self.config.mercadolibre_billing_force_on_main = on

    def setUp(self):
        super().setUp()
        self._strategy_b(True)
        self.product.type = 'service'
        self.product.invoice_policy = 'order'
        self.billing = {A: _ri(), B: _cf(), C: _cf()}
        self.otro = self.env['product.product'].create({
            'name': 'Prueba 2', 'default_code': 'SKU900911', 'meli_id': 'MLA900709', 'taxes_id': [(5, 0, 0)],
            'type': 'service', 'invoice_policy': 'order'})
        self.pack = True
        self.logistica = 'drop_off'
        self.pack_de = {}          # orden -> pack, si varias comparten el envio
        self.sin_items = False     # /shipments/{id}/items todavia vacio

    # -- camino real -------------------------------------------------------------------------------
    def _json(self, oid):
        oj = _order_json(oid)
        pack = self.pack_de.get(oid, oid + 5000)
        sid = 46000000000 + pack % 10000
        oj.update(pack_id=pack, shipping={'id': sid}, tags=['paid', 'pack_order'])
        if oid == C:        # en un carrito cada orden lleva su articulo
            oj['order_items'][0]['item'].update(id='MLA900709', title='Prueba 2', seller_sku='SKU900911')
        if not self.pack:
            oj.update(pack_id=None, tags=['paid'])
        oj['buyer'].update(id=BUYER, billing_info={'id': 'BI%s' % oid})
        oj['payments'][0]['id'] = 99000000 + oid % 1000
        return oj

    def _meli(self, oid):
        oj = self._json(oid)
        sid = oj['shipping']['id']
        addr = {'id': 1, 'address_line': 'Calle 123', 'street_name': 'Calle', 'street_number': '123', 'comment': '',
                'zip_code': '1406', 'latitude': '-34.6', 'longitude': '-58.4', 'receiver_name': 'Quien Recibe',
                'receiver_phone': '1145556666', 'city': {'id': 'X', 'name': 'Capital Federal'},
                'state': {'id': 'AR-C', 'name': 'Capital Federal'}, 'country': {'id': 'AR', 'name': 'Argentina'}}
        ship = {'id': sid, 'order_id': oid, 'site_id': 'MLA', 'mode': 'me2', 'logistic_type': self.logistica,
                'status': 'ready_to_ship', 'substatus': 'ready_to_print', 'comments': None,
                'date_created': '2026-12-24T10:00:00.000-03:00', 'last_updated': '2026-12-24T10:00:00.000-03:00',
                'date_first_printed': None, 'tracking_number': None, 'tracking_method': 'X', 'order_cost': 1000.0,
                'base_cost': 0.0, 'shipping_option': {'id': 1, 'name': 'Normal', 'cost': 0.0, 'list_cost': 0.0},
                'receiver_id': BUYER, 'sender_id': 900999, 'receiver_address': addr, 'sender_address': dict(addr, id=2),
                'status_history': {}, 'shipping_items': []}
        juntas = sorted(o for o, p in self.pack_de.items() if p == oj['pack_id']) or [oid]
        items = [] if self.sin_items else [{'order_id': str(o), 'item_id': 'MLA900709' if o == C else 'MLA900708', 'description': 'Prueba',
                                            'variation_id': None, 'quantity': 1} for o in juntas]
        return oj, _Meli([
            ('/orders/billing-info/MLA/BI%s' % oid, self.billing[oid]),
            ('/orders/%s/' % oid, {}), ('/orders/%s' % oid, oj), ('/shipments/%s/costs' % sid, {}),
            ('/shipments/%s/items' % sid, items),
            ('/shipments/%s' % sid, ship), ('/items/', {'id': oj['order_items'][0]['item']['id'], 'attributes': []})])

    def _orden(self, oid):
        return self.env['mercadolibre.orders'].search([('order_id', '=', str(oid))], limit=1)

    def _importar(self, oid):
        oj, meli = self._meli(oid)
        with patch('odoo.addons.meli_oerp.models.orders.requests.get',
                   side_effect=requests.exceptions.ConnectionError('sin red')):
            res = self.env['mercadolibre.orders'].orders_update_order_json(
                {'id': False, 'order_json': oj}, meli=meli, config=self.config)
        self.env.flush_all()
        self.env.invalidate_all()
        return res

    def _solo_envio(self, oid):
        """Lo que hace el cron de envios: fetch_shipment sin volver a importar la orden."""
        meli = self._meli(oid)[1]
        with patch('odoo.addons.meli_oerp.models.orders.requests.get',
                   side_effect=requests.exceptions.ConnectionError('sin red')):
            res = self.env['mercadolibre.shipment'].fetch_shipment(self._orden(oid), meli=meli, config=self.config)
        self.env.flush_all()
        self.env.invalidate_all()
        return res

    def _sync(self, oid):
        res = self._importar(oid)
        self.assertFalse(isinstance(res, dict) and res.get('error'), res)
        so = self._orden(oid).sale_order
        self.assertTrue(so, "no se creo la venta de %s: %s" % (oid, res))
        return so

    def _es(self, partner, doc, resp, letra):
        self.assertEqual((partner._meli_document(), partner.l10n_ar_afip_responsibility_type_id), (doc, resp))
        self.assertIn(letra, self._letters(partner))

    def _factura(self, so, publicar=True):
        if so.state != 'sale':
            so.action_confirm()
        code = 'P%s' % so.id
        journal = self.env['account.journal'].search([('code', '=', code)]) or self.env['account.journal'].create({
            'name': 'Prueba %s' % so.id, 'code': code, 'type': 'sale', 'company_id': so.company_id.id, 'l10n_latam_use_documents': False})
        so = so.with_context(default_journal_id=journal.id)
        inv = so._create_invoices()
        if publicar:
            inv.action_post()
            self.assertEqual(inv.state, 'posted')
        return inv

    def _principal(self):
        return self.env['res.partner'].search([('meli_buyer_id', '=', str(BUYER))])

    def _mezclar(self, partner, doc, resp):
        """Estado que dejo la version anterior: una sola ficha para las dos ventas."""
        partner.write(dict(self._doc_vals(doc), l10n_ar_afip_responsibility_type_id=resp.id))

    # -- criterio del cliente ----------------------------------------------------------------------
    def _dos_ventas(self, orden):
        for oid in orden:
            so = self._sync(oid)
            # correcta DESDE el alta: la factura se crea segundos despues
            self._es(so.partner_invoice_id, *((CUIT, self.ri, 'A') if oid == A else (DNI, self.cf, 'B')))
        ventas = {oid: self._sync(oid) for oid in orden}
        fichas = {oid: so.partner_invoice_id for oid, so in ventas.items()}
        total = self.env['res.partner'].search_count([])
        for oid in list(orden) * 2 + list(reversed(orden)) * 2:
            self._sync(oid)
            self.assertEqual({o: s.partner_invoice_id for o, s in ventas.items()}, fichas)
            self._es(ventas[A].partner_invoice_id, CUIT, self.ri, 'A')
            self._es(ventas[B].partner_invoice_id, DNI, self.cf, 'B')
        self.assertEqual(self.env['res.partner'].search_count([]), total, "repetir no crea contactos")
        self.assertEqual(len(self._principal()), 1)
        self.assertEqual(ventas[A].partner_id, ventas[B].partner_id, "sigue siendo un solo comprador")

    def test_1_cuit_y_despues_dni(self):
        self._dos_ventas((A, B))

    def test_2_dni_y_despues_cuit(self):
        self._dos_ventas((B, A))

    def test_3_factura_toma_los_datos_de_su_venta(self):
        inv_a = self._factura(self._sync(A))
        inv_b = self._factura(self._sync(B), publicar=False)
        self._sync(A)
        self._sync(B)
        self._es(inv_a.partner_id, CUIT, self.ri, 'A')
        self._es(inv_b.partner_id, DNI, self.cf, 'B')

    # -- venta ya facturada ------------------------------------------------------------------------
    def test_4_facturada_no_cambia_de_receptor(self):
        """Aunque ML informe otro documento para una venta ya facturada."""
        so = self._sync(A)
        inv = self._factura(so)
        ficha = so.partner_invoice_id
        self.billing[A] = _cf()
        self._sync(A)
        self.assertEqual((so.partner_invoice_id, inv.partner_id), (ficha, ficha))
        self._es(ficha, CUIT, self.ri, 'A')

    # -- estado que dejo la version anterior ----------------------------------------------------------
    def test_5_una_ficha_para_las_dos(self):
        """Una sola ficha con el CUIT; A publicada, B en borrador contra esa ficha."""
        so_a, so_b = self._sync(A), self._sync(B)
        ficha = so_a.partner_invoice_id
        # la puso la sincronizacion (cambiada a mano no se tocaria)
        so_b.write({'partner_invoice_id': ficha.id, 'meli_partner_invoice_auto_id': ficha.id})
        inv_a = self._factura(so_a)
        inv_b = self._factura(so_b, publicar=False)
        self.assertEqual(inv_b.partner_id, ficha)
        self._sync(B)
        self._sync(A)
        self._es(so_b.partner_invoice_id, DNI, self.cf, 'B')
        self.assertEqual((so_a.partner_invoice_id, inv_a.partner_id), (ficha, ficha))
        self._es(ficha, CUIT, self.ri, 'A')
        # paso manual del borrador: elegir como cliente el contacto de facturacion de su venta
        self.assertEqual(inv_b.partner_id, ficha, "el borrador no se corrige solo")
        inv_b.partner_id = so_b.partner_invoice_id
        self._es(inv_b.commercial_partner_id, DNI, self.cf, 'B')

    def test_6_ficha_quedo_con_el_otro_documento(self):
        """La ficha compartida quedo con el DNI y A ya esta facturada: su venta no se mueve."""
        so_a = self._sync(A)
        ficha = so_a.partner_invoice_id
        self._factura(so_a)
        self._mezclar(ficha, DNI, self.cf)
        self._sync(A)
        self.assertEqual(so_a.partner_invoice_id, ficha)

    # -- mismo documento ---------------------------------------------------------------------------------
    def test_7_mismo_documento_un_solo_contacto(self):
        """Con el mismo documento los datos siguen en el principal, sin contacto aparte."""
        so_b, so_c = self._sync(B), self._sync(C)
        self.assertEqual(so_b.partner_invoice_id, self._principal())
        self.assertEqual(so_c.partner_invoice_id, self._principal())
        self.assertFalse(self.env['res.partner'].search_count(
            [('type', '=', 'invoice')] + self.env['res.partner']._meli_document_domain(DNI)))

    def test_8_tercera_compra_reusa_el_contacto_fiscal(self):
        self._sync(A)
        so_b, so_c = self._sync(B), self._sync(C)
        self.assertEqual(so_c.partner_invoice_id, so_b.partner_invoice_id)
        self._es(so_c.partner_invoice_id, DNI, self.cf, 'B')

    def test_9_contacto_ri_reutilizado(self):
        """Contacto previo RI con el MISMO documento; ML informa Consumidor Final."""
        prev = self.env['res.partner'].create(dict(
            self._doc_vals(DNI), name='Comprador Prueba', meli_buyer_id=str(BUYER), company_id=self.company.id,
            country_id=self.env.ref('base.ar').id, l10n_ar_afip_responsibility_type_id=self.ri.id))
        so = self._sync(B)
        self.assertEqual(so.partner_invoice_id, prev)
        self._es(prev, DNI, self.cf, 'B')

    # -- nota de credito ---------------------------------------------------------
    def _publicar_nota(self, inv, nc):
        nc.action_post()
        # Odoo 17+ la concilia al publicarla; en 16 lo hace el asistente
        lines = (inv | nc).line_ids.filtered(
            lambda l: l.account_id.account_type == 'asset_receivable' and not l.reconciled)
        if not inv.line_ids.matched_credit_ids and len(lines.move_id) == 2:
            lines.reconcile()

    def _nota_credito(self, inv, parcial=False):
        nc = inv._reverse_moves([{'invoice_date': inv.invoice_date}])
        if parcial:
            nc.invoice_line_ids[:1].price_unit = nc.invoice_line_ids[:1].price_unit / 2
        self._publicar_nota(inv, nc)
        self.assertEqual(inv.payment_state, 'partial' if parcial else 'reversed')
        return nc

    def test_a_anulada_con_nota_de_credito_toma_el_dato_de_ml(self):
        so = self._sync(A)
        inv = self._factura(so)
        ficha = so.partner_invoice_id
        nc = self._nota_credito(inv)
        self.billing[A] = _cf()
        self._sync(A)
        self.assertNotEqual(so.partner_invoice_id, ficha)
        self._es(so.partner_invoice_id, DNI, self.cf, 'B')
        nueva = self._factura(so)
        self._es(nueva.partner_id, DNI, self.cf, 'B')
        self.assertEqual((inv.partner_id, nc.partner_id), (ficha, ficha), "lo ya emitido no cambia")
        self._es(ficha, CUIT, self.ri, 'A')
        # la nueva factura vuelve a fijar el contacto
        self.billing[A] = _ri()
        self._sync(A)
        self._es(so.partner_invoice_id, DNI, self.cf, 'B')

    def test_b_anulada_y_el_dato_es_el_del_principal(self):
        self._sync(A)
        so = self._sync(B)
        inv, propio = self._factura(so), so.partner_invoice_id
        self.billing[B] = _ri()
        self._sync(B)
        self.assertEqual(so.partner_invoice_id, propio, "facturada: no cambia")
        self._nota_credito(inv)
        self._sync(B)
        self.assertEqual(so.partner_invoice_id, self._principal())
        self._es(so.partner_invoice_id, CUIT, self.ri, 'A')
        self._es(inv.partner_id, DNI, self.cf, 'B')

    def test_c_nota_de_credito_parcial_no_libera(self):
        so = self._sync(A)
        inv = self._factura(so)
        ficha = so.partner_invoice_id
        self._nota_credito(inv, parcial=True)
        self.billing[A] = _cf()
        self._sync(A)
        self.assertEqual((so.partner_invoice_id, inv.partner_id), (ficha, ficha))
        self._es(ficha, CUIT, self.ri, 'A')

    def _facturada_no_se_mueve(self, borrador):
        so = self._sync(A)
        pf, otra = [self.env['account.fiscal.position'].create({'name': n, 'company_id': self.company.id}) for n in ('PF 1', 'PF 2')]
        so.fiscal_position_id = pf
        inv = self._factura(so)
        if borrador:
            so.state = 'draft'
        antes = (so.partner_id, so.partner_invoice_id, so.fiscal_position_id)
        self.assertEqual(antes[2], pf)
        otro = self.env['res.partner'].create({'name': 'Otro', 'property_account_position_id': otra.id})
        self._principal().property_account_position_id = otra
        self.config.mercadolibre_contact_partner = otro
        self.config.mercadolibre_shipping_partner = otro
        self.billing[A] = _cf()
        self._sync(A)
        self.assertEqual((so.partner_id, so.partner_invoice_id, so.fiscal_position_id), antes)
        self._nota_credito(inv)
        self._sync(A)
        return so, otro

    def test_d_orden_sin_pack_no_cambia_cliente_ni_posicion_fiscal(self):
        self.pack = False
        so, otro = self._facturada_no_se_mueve(False)
        self.assertEqual((so.partner_id, so.partner_shipping_id), (otro, otro), "control: anulada, la orden si escribe")

    def test_e_envio_de_pack_no_cambia_cliente_ni_posicion_fiscal(self):
        so, otro = self._facturada_no_se_mueve(True)
        self.assertEqual((so.partner_id, so.partner_shipping_id), (otro, otro), "control: anulada, el envio si escribe")

    # -- envio procesado mas tarde -----------------------------------------------------------------
    def _envio_tardio(self, olvidar=False):
        self._sync(A)
        so_b = self._sync(B)
        propio = so_b.partner_invoice_id
        self._es(propio, DNI, self.cf, 'B')
        self.sin_items = True
        self._importar(C)
        self.assertTrue(self._orden(C))
        self.assertFalse(self._orden(C).sale_order, "control: C todavia no tiene venta")
        if olvidar:
            self._orden(C).write({'billing_partner_id': False, 'billing_doc_number': False})
        self._sync(A)      # la ultima compra sincronizada del comprador vuelve a ser la del CUIT
        self.sin_items = False
        return propio

    def test_f_envio_tardio_usa_los_datos_de_su_orden(self):
        propio = self._envio_tardio()
        self._solo_envio(C)
        so = self._orden(C).sale_order
        self.assertIn(self.otro, so.order_line.product_id)
        self.assertEqual(so.partner_invoice_id, propio)
        self._es(self._factura(so, publicar=False).partner_id, DNI, self.cf, 'B')

    def test_g_envio_tardio_full(self):
        self.logistica = 'fulfillment'
        propio = self._envio_tardio()
        self._solo_envio(C)
        self.assertEqual(self._orden(C).sale_order.partner_invoice_id, propio)

    def test_h_orden_importada_antes_de_actualizar_consulta_su_dato(self):
        """La orden no tiene el dato guardado (version anterior): se pide a ML el de ESA orden."""
        propio = self._envio_tardio(olvidar=True)
        self._solo_envio(C)
        self.assertEqual(self._orden(C).sale_order.partner_invoice_id, propio)

    def test_i_sin_dato_de_la_orden_no_usa_el_de_otra_compra(self):
        propio = self._envio_tardio(olvidar=True)
        dato, self.billing[C] = self.billing[C], {}
        self._solo_envio(C)
        self.assertFalse(self._orden(C).sale_order, "sin saber de quien es, espera a la orden")
        self.billing[C] = dato
        self.assertEqual(self._sync(C).partner_invoice_id, propio)

    # -- pack con varias ordenes -------------------------------------------------------------------
    def _pack_doble(self, orden=(B, C)):
        self.pack_de = {B: B + 5000, C: B + 5000}
        for oid in orden:
            self._importar(oid)
        so = self._orden(B).sale_order
        self.assertTrue(so)
        self.assertEqual(self._orden(C).sale_order, so)
        self.assertEqual(so.meli_order_id, '%s,%s' % (B, C))
        self.assertEqual(so.order_line.product_id & (self.product | self.otro), self.product | self.otro)
        return so

    def _bloqueada(self):
        self._sync(A)
        so = self._pack_doble()
        self._es(so.partner_invoice_id, DNI, self.cf, 'B')
        so.meli_update_forbidden = True
        self.env.flush_all()
        campos = ('partner_id', 'partner_invoice_id', 'partner_shipping_id', 'fiscal_position_id', 'name', 'meli_status',
                  'meli_paid_amount', 'meli_shipping_cost', 'meli_shipping_amount', 'meli_shipment', 'amount_total', 'write_date')
        return so, (lambda: [so[c] for c in campos])

    def test_j_pack_de_varias_ordenes_bloqueado(self):
        so, foto = self._bloqueada()
        antes = foto()
        self.billing[B] = self.billing[C] = _ri()
        for oid in (B, C):
            res = self._importar(oid)
            self._es(so.partner_invoice_id, DNI, self.cf, 'B')
            self.assertEqual(foto(), antes)
            self.assertIn('error', res or {})
        # desbloqueada, si toma el dato: control de que la prueba escribe
        so.meli_update_forbidden = False
        self._sync(C)
        self._es(so.partner_invoice_id, DNI, self.cf, 'B')      # B todavia tiene guardado el DNI
        self.assertTrue(so.meli_billing_conflict)
        self._sync(B)
        self.assertFalse(so.meli_billing_conflict)
        self._es(so.partner_invoice_id, CUIT, self.ri, 'A')

    def test_k_pack_bloqueado_solo_envio(self):
        so, foto = self._bloqueada()
        for locked in (False, True):
            if 'locked' in so._fields:
                so.locked = locked
            elif locked:
                so.state = 'done'
            self.env.flush_all()
            antes = foto()
            self._solo_envio(C)
            self.assertEqual(foto(), antes)

    def test_l_pack_full_de_dos_ordenes_en_los_dos_ordenes(self):
        self.logistica = 'fulfillment'
        so_a = self._sync(A)
        so = self._pack_doble(orden=(C, B))
        for oid in (A, B, C, C, B, A):
            self._sync(oid)
            self._es(so.partner_invoice_id, DNI, self.cf, 'B')
            self._es(so_a.partner_invoice_id, CUIT, self.ri, 'A')

    def test_m_caso_original_full(self):
        """Las dos en FULL, en los dos ordenes."""
        self.logistica = 'fulfillment'
        self._dos_ventas((A, B))

    def test_n_caso_original_full_al_reves(self):
        self.logistica = 'fulfillment'
        self._dos_ventas((B, A))

    # -- la factura se libera solo con notas de credito por el total ---------------------------------
    def _nc(self, inv, proporcion):
        nc = inv._reverse_moves([{'invoice_date': inv.invoice_date}])
        nc.invoice_line_ids[:1].price_unit = nc.invoice_line_ids[:1].price_unit * proporcion
        self._publicar_nota(inv, nc)
        return nc

    def _ajuste(self, inv):
        """Asiento manual (sin pago ni extracto) que cancela el saldo."""
        cta = inv.line_ids.filtered(lambda l: l.account_id.account_type == 'asset_receivable')
        saldo = inv.amount_residual
        otra = self.env['account.account'].search([('account_type', '=', 'expense'), (
            'company_ids' if 'company_ids' in self.env['account.account']._fields else 'company_id', 'in', self.company.ids)], limit=1)
        asiento = self.env['account.move'].create({
            'move_type': 'entry', 'journal_id': self.env['account.journal'].search([('type', '=', 'general'), ('company_id', '=', self.company.id)], limit=1).id,
            'line_ids': [(0, 0, {'name': 'Ajuste', 'account_id': cta.account_id.id, 'partner_id': inv.commercial_partner_id.id, 'credit': saldo}),
                         (0, 0, {'name': 'Ajuste', 'account_id': otra.id, 'debit': saldo})]})
        asiento.action_post()
        (cta + asiento.line_ids.filtered(lambda l: l.account_id == cta.account_id)).filtered(lambda l: not l.reconciled).reconcile()
        self.assertEqual(inv.amount_residual, 0)

    def test_o_parcial_mas_ajuste_no_libera(self):
        so = self._sync(A)
        inv = self._factura(so)
        antes = (so.partner_id, so.partner_invoice_id, so.fiscal_position_id)
        self._nc(inv, 0.9)
        self._ajuste(inv)
        self.assertEqual(inv.payment_state, 'reversed', "Odoo la da por revertida")
        self.billing[A] = _cf()
        self._sync(A)
        self.assertEqual((so.partner_id, so.partner_invoice_id, so.fiscal_position_id), antes)
        self._nc(inv, 0.1)      # con esta, las notas cubren el total
        self._sync(A)
        self._es(so.partner_invoice_id, DNI, self.cf, 'B')

    def test_p_cobrada_y_despues_acreditada_entera(self):
        so = self._sync(A)
        inv = self._factura(so)
        self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=inv.ids).create({})._create_payments()
        nc = inv._reverse_moves([{'invoice_date': inv.invoice_date}])
        self.billing[A] = _cf()
        self._sync(A)
        self._es(so.partner_invoice_id, CUIT, self.ri, 'A')     # nota en borrador: no cuenta
        nc.action_post()
        self._sync(A)
        self._es(so.partner_invoice_id, DNI, self.cf, 'B')
