# -*- coding: utf-8 -*-
"""26.483 (un cliente, 3-dic-2026): Shipping Seller Cost desde /shipments/{id}/costs senders[].cost
cuando el cobro de Mercado Pago no trae el cargo de envio del vendedor.

Hasta 26.482 meli_shipping_seller_cost salia SOLO de charges_details del cobro MP. En ciertas ventas
ML no pone ahi el cargo (ni guardado ni consultado en vivo) y el margen quedaba sin el flete.
Caso testigo (datos de /costs medidos READ-ONLY en prod): una venta pack,
cross_docking, senders.cost 74.50 -> 74.50 en orden, envio y venta.
Control positivo: si el cobro ya trae el cargo (451.5), coinciden y NO se suman.
"""
from odoo.addons.meli_oerp.models.receiver_cost import sender_seller_cost
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

SELLER = 570653807
COSTS_TESTIGO = {"gross_amount": 255, "receiver": {"cost": 0},
                 "senders": [{"user_id": SELLER, "cost": 74.5, "save": 74.5, "compensation": 0}]}


@tagged('post_install', '-at_install', 'meli_26483_seller_cost')
class TestMeli26483SellerCostSenders(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env['res.partner'].create({'name': 'Comprador 26483'})

    def _caso(self, ship_id, order_ids, pay_costs, so_cost=0.0, ship_cost=0.0):
        so = self.env['sale.order'].create({'partner_id': self.partner.id})
        so.meli_shipping_seller_cost = so_cost
        orders = self.env['mercadolibre.orders']
        for oid, pc in zip(order_ids, pay_costs):
            orders |= orders.create({'order_id': oid, 'shipping_id': ship_id, 'company_id': self.env.company.id,
                                     'sale_order': so.id, 'shipping_seller_cost': pc})
        ship = self.env['mercadolibre.shipment'].create({'shipping_id': ship_id, 'order': orders[0].id,
                                                         'sale_order': so.id, 'shipping_seller_cost': ship_cost})
        return so, orders, ship

    def test_testigo_74_50(self):
        so, orders, ship = self._caso('40000000001', ['2000000000001'], [0.0])
        ship._meli_fill_seller_cost_from_senders(orders[0], sender_seller_cost(COSTS_TESTIGO, seller_id=SELLER))
        self.assertAlmostEqual(orders[0].shipping_seller_cost, 74.5, places=2)
        self.assertAlmostEqual(ship.shipping_seller_cost, 74.5, places=2)
        self.assertAlmostEqual(so.meli_shipping_seller_cost, 74.5, places=2)

    def test_control_positivo_no_suma(self):
        so, orders, ship = self._caso('40000000002', ['2000000000002'], [451.5], so_cost=451.5, ship_cost=451.5)
        ship._meli_fill_seller_cost_from_senders(orders[0], 451.5)
        self.assertAlmostEqual(orders[0].shipping_seller_cost, 451.5, places=2)
        self.assertAlmostEqual(ship.shipping_seller_cost, 451.5, places=2)
        self.assertAlmostEqual(so.meli_shipping_seller_cost, 451.5, places=2)

    def test_pack_el_cargo_esta_en_otra_orden(self):
        # el cobro de la 1a orden del pack trae el cargo; la 2a (cobro sin cargo) no lo duplica,
        # y la venta que el cobro de la 2a puso en 0 vuelve a tomar el del envio.
        so, orders, ship = self._caso('900000000001', ['900001', '900002'], [74.5, 0.0], so_cost=0.0, ship_cost=74.5)
        ship._meli_fill_seller_cost_from_senders(orders[1], 74.5)
        self.assertEqual(orders[1].shipping_seller_cost, 0.0)
        self.assertAlmostEqual(sum(orders.mapped('shipping_seller_cost')), 74.5, places=2)
        self.assertAlmostEqual(so.meli_shipping_seller_cost, 74.5, places=2)

    def test_comprador_paga_queda_en_0(self):
        so, orders, ship = self._caso('900000000002', ['900003'], [0.0])
        ship._meli_fill_seller_cost_from_senders(orders[0], 0.0)
        self.assertEqual(orders[0].shipping_seller_cost, 0.0)
        self.assertEqual(ship.shipping_seller_cost, 0.0)
        self.assertEqual(so.meli_shipping_seller_cost, 0.0)

    def test_envio_con_valor_no_se_pisa(self):
        # ya habia 301 en el envio (orden y venta en 0): la orden toma senders, el envio no se pisa.
        so, orders, ship = self._caso('40000000003', ['2000000000003'], [0.0], ship_cost=301.0)
        ship._meli_fill_seller_cost_from_senders(orders[0], 301.0)
        self.assertAlmostEqual(orders[0].shipping_seller_cost, 301.0, places=2)
        self.assertAlmostEqual(ship.shipping_seller_cost, 301.0, places=2)
        self.assertAlmostEqual(so.meli_shipping_seller_cost, 301.0, places=2)
