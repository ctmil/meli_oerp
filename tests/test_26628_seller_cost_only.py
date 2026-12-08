# -*- coding: utf-8 -*-
"""26.628 (un cliente, 8-dic-2026): instrumento SOLO-envio para reparar el Shipping Seller Cost.

Re-sincronizar la orden (orders_update_order) para reparar ventas viejas re-proceso los cobros y
RE-CREO cobros que el cliente ya habia CANCELADO a mano. meli_resync_seller_cost_only baja solo
/shipments/{id} + /costs y escribe el costo en orden/envio/venta/linea de envio, nada mas.
"""
from unittest.mock import patch

from odoo import release
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

# payment cancelado: 'canceled' desde Odoo 18 (estado propio del pago); en 16/17 es el del asiento
# ('cancel'). Se exige el valor exacto de cada version, no cualquiera de los dos.
PAY_CANCELED = 'canceled' if release.version_info[0] >= 18 else 'cancel'
SELLER = 570653807
SHIP = '40000000101'
COSTS = {"gross_amount": 255, "receiver": {"cost": 0},
         "senders": [{"user_id": SELLER, "cost": 74.5, "save": 74.5, "compensation": 0}]}


class _Resp:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


class FakeMeli:
    """Como MeliApiSDK.get (meli_util): saca access_token del dict que recibe (`del params[...]`) y
    sin token ML contesta 403 PolicyAgent. Reusar el dict entre llamadas => la segunda sale sin token."""
    access_token = 'TEST'

    def __init__(self, by_path):
        self.by_path = by_path
        self.calls = []

    def get(self, path, params=None):
        self.calls.append(path)
        tok = (params or {}).pop('access_token', None)
        if tok != self.access_token:
            return _Resp({"code": "PA_UNAUTHORIZED_RESULT_FROM_POLICIES", "status": 403,
                          "message": "At least one policy returned UNAUTHORIZED.", "error": "forbidden"})
        return _Resp(self.by_path[path])


def fake_meli(ship_id=SHIP, costs=COSTS):
    return FakeMeli({"/shipments/%s" % ship_id: {"id": int(ship_id), "sender_id": SELLER, "status": "delivered"},
                     "/shipments/%s/costs" % ship_id: costs})


@tagged('post_install', '-at_install', 'meli_26628_seller_cost_only')
class TestMeli26628SellerCostOnly(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.journal = env['account.journal'].search(
            [('type', '=', 'bank'), ('company_id', '=', env.company.id)], limit=1)
        if not cls.journal:
            try:
                env['account.chart.template'].try_loading('generic_coa', env.company, install_demo=False)
            except TypeError:  # Odoo 16: try_loading es metodo del registro de la plantilla
                tmpl = env.ref('l10n_generic_coa.configurable_chart_template', raise_if_not_found=False)
                if tmpl:
                    tmpl.try_loading(env.company, install_demo=False)
            cls.journal = env['account.journal'].search(
                [('type', '=', 'bank'), ('company_id', '=', env.company.id)], limit=1)
        cls.partner = env['res.partner'].create({'name': 'Comprador 26628'})
        cls.product = env['product.product'].create({'name': 'Prod 26628', 'type': 'service',
                                                     'list_price': 500.0, 'taxes_id': [(6, 0, [])]})
        cls.ship_product = env['product.product'].create({'name': 'Envio 26628', 'type': 'service',
                                                          'list_price': 0.0, 'taxes_id': [(6, 0, [])]})

    def _caso(self, ship_id=SHIP, order_ids=('2000000000101',), pay_costs=(0.0,), dline_pp=141.0):
        so = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'order_line': [
                (0, 0, {'product_id': self.product.id, 'product_uom_qty': 1, 'price_unit': 500.0}),
                (0, 0, {'product_id': self.ship_product.id, 'product_uom_qty': 1, 'price_unit': 0.0,
                        'is_delivery': True}),
            ]})
        so.action_confirm()
        dline = so.order_line.filtered('is_delivery')
        if 'purchase_price' in dline._fields:
            dline.purchase_price = dline_pp
        orders = self.env['mercadolibre.orders']
        for oid, pc in zip(order_ids, pay_costs):
            orders |= orders.create({'order_id': oid, 'shipping_id': ship_id, 'company_id': self.env.company.id,
                                     'sale_order': so.id, 'shipping_seller_cost': pc})
        ship = self.env['mercadolibre.shipment'].create({'shipping_id': ship_id, 'order': orders[0].id,
                                                         'sale_order': so.id, 'company_id': self.env.company.id})
        return so, orders, ship, dline

    def _cobro_tot_cancelado(self, so):
        pay = self.env['account.payment'].create({
            'partner_id': self.partner.id, 'amount': 574.5, 'payment_type': 'inbound',
            'partner_type': 'customer', 'journal_id': self.journal.id,
            # 'memo' desde Odoo 18; 'ref' en 16/17
            ('memo' if 'memo' in self.env['account.payment']._fields else 'ref'): '%s TOT' % so.name,
        })
        pay.action_post()
        pay.action_cancel()
        self.assertEqual(pay.state, PAY_CANCELED)
        return pay

    def test_dry_run_no_escribe(self):
        so, orders, ship, dline = self._caso()
        res = orders.meli_resync_seller_cost_only(meli=fake_meli())
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]['status'], 'change')
        self.assertEqual(res[0]['before']['order_cost'], 0.0)
        self.assertAlmostEqual(res[0]['after']['order_cost'], 74.5, places=2)
        self.assertAlmostEqual(res[0]['after']['so_cost'], 74.5, places=2)
        self.assertEqual(orders.shipping_seller_cost, 0.0)
        self.assertEqual(ship.shipping_seller_cost, 0.0)
        self.assertEqual(so.meli_shipping_seller_cost, 0.0)

    def test_0_a_x_sin_pagos_con_cobro_tot_cancelado(self):
        so, orders, ship, dline = self._caso()
        canceled = self._cobro_tot_cancelado(so)
        n_pay = self.env['account.payment'].search_count([])
        state = so.state
        meli = fake_meli()
        res = orders.meli_resync_seller_cost_only(dry_run=False, meli=meli)
        self.assertEqual(res[0]['status'], 'written', res)
        self.assertAlmostEqual(orders.shipping_seller_cost, 74.5, places=2)
        self.assertAlmostEqual(ship.shipping_seller_cost, 74.5, places=2)
        self.assertAlmostEqual(so.meli_shipping_seller_cost, 74.5, places=2)
        if 'purchase_price' in dline._fields:
            self.assertAlmostEqual(dline.purchase_price, 74.5, places=2)
        # CERO cobros nuevos y el cancelado sigue cancelado; venta en su estado
        self.assertEqual(self.env['account.payment'].search_count([]), n_pay)
        self.assertEqual(canceled.state, PAY_CANCELED)
        self.assertEqual(so.state, state)
        self.assertEqual(so.state, 'sale')
        # solo las 2 llamadas de envio, ninguna a /orders ni a /payments
        self.assertEqual(meli.calls, ["/shipments/%s" % SHIP, "/shipments/%s/costs" % SHIP])
        # idempotente: segunda pasada no escribe
        res2 = orders.meli_resync_seller_cost_only(dry_run=False, meli=fake_meli())
        self.assertEqual(res2[0]['status'], 'ok')

    def test_pack_cobro_de_la_hermana_manda(self):
        so, orders, ship, dline = self._caso(ship_id='40000000102', order_ids=('2000000000102', '2000000000103'),
                                             pay_costs=(0.0, 64.0))
        costs = {"receiver": {"cost": 0}, "senders": [{"user_id": SELLER, "cost": 64.0}]}
        res = orders[0].meli_resync_seller_cost_only(dry_run=False, meli=fake_meli('40000000102', costs))
        self.assertEqual(orders[0].shipping_seller_cost, 0.0)  # nunca se suma al cobro de la hermana
        self.assertAlmostEqual(ship.shipping_seller_cost, 64.0, places=2)
        self.assertAlmostEqual(so.meli_shipping_seller_cost, 64.0, places=2)
        self.assertEqual(res[0]['status'], 'written')

    def test_comprador_paga_no_toca(self):
        so, orders, ship, dline = self._caso(ship_id='900000000002')
        costs = {"receiver": {"cost": 250}, "senders": [{"user_id": SELLER, "cost": 0}]}
        res = orders.meli_resync_seller_cost_only(dry_run=False, meli=fake_meli('900000000002', costs))
        self.assertEqual(res[0]['status'], 'skip')
        self.assertEqual(orders.shipping_seller_cost, 0.0)
        if 'purchase_price' in dline._fields:
            self.assertAlmostEqual(dline.purchase_price, 141.0, places=2)

    def test_forbidden_no_toca(self):
        so, orders, ship, dline = self._caso(ship_id='900000000003')
        so.meli_update_forbidden = True
        res = orders.meli_resync_seller_cost_only(dry_run=False, meli=fake_meli('900000000003'))
        self.assertEqual(res[0]['status'], 'forbidden')
        self.assertEqual(orders.shipping_seller_cost, 0.0)

    def test_error_de_red_no_escribe(self):
        so, orders, ship, dline = self._caso(ship_id='900000000004')
        meli = FakeMeli({"/shipments/900000000004": {"error": "not_found", "message": "Shipment not found"}})
        res = orders.meli_resync_seller_cost_only(dry_run=False, meli=meli)
        self.assertEqual(res[0]['status'], 'error')
        self.assertEqual(orders.shipping_seller_cost, 0.0)

    def test_token_en_cada_llamada_aunque_el_sdk_lo_saque(self):
        """[8-dic, prod] el SDK hace pop de access_token del dict: /costs tiene que llevar token igual."""
        so, orders, ship, dline = self._caso(ship_id='900000000006')
        res = orders.meli_resync_seller_cost_only(meli=fake_meli('900000000006'))
        self.assertEqual(res[0]['status'], 'change', res)
        self.assertAlmostEqual(res[0]['senders_cost'], 74.5, places=2)

    def test_error_de_fetch_se_loguea(self):
        from odoo.addons.meli_oerp.models.seller_cost_only import sco_run
        so, orders, ship, dline = self._caso(ship_id='900000000007')
        meli = FakeMeli({"/shipments/900000000007": {"id": 900000000007, "sender_id": SELLER},
                         "/shipments/900000000007/costs": {"error": "not_found", "message": "Costs not found"}})
        logged = []
        res = sco_run(orders, dry_run=True, meli=meli, log=logged.append)
        self.assertEqual(res[0]['status'], 'error')
        self.assertEqual([r['status'] for r in logged], ['error'])
        self.assertIn('/costs', logged[0]['error'])

    def test_control_rojo_cobro_nuevo_corta_y_deshace(self):
        """Si algo (un override, un hook) creara un cobro al escribir, la verificacion lo ve: CORTE,
        la orden se deshace y el lote se para (la segunda orden no se procesa)."""
        so, orders, ship, dline = self._caso()
        so2, orders2, ship2, dline2 = self._caso(ship_id='900000000005', order_ids=('2000000000104',))
        journal, partner = self.journal, self.partner
        Line = type(self.env['sale.order'])
        orig_write = Line.write

        def write_con_efecto(recs, vals):
            if 'meli_shipping_seller_cost' in vals:
                recs.env['account.payment'].create({'partner_id': partner.id, 'amount': 1.0, 'payment_type': 'inbound',
                                                    'partner_type': 'customer', 'journal_id': journal.id})
            return orig_write(recs, vals)

        meli = FakeMeli(dict(fake_meli().by_path, **fake_meli('900000000005').by_path))
        n_pay = self.env['account.payment'].search_count([])
        with patch.object(Line, 'write', write_con_efecto):
            res = (orders | orders2).meli_resync_seller_cost_only(dry_run=False, meli=meli)
        self.assertEqual([r['status'] for r in res], ['CORTE'])
        self.assertIn('account.payment', res[0]['error'])
        self.assertEqual(self.env['account.payment'].search_count([]), n_pay)
        self.assertEqual(orders.shipping_seller_cost, 0.0)
        self.assertEqual(orders2.shipping_seller_cost, 0.0)
