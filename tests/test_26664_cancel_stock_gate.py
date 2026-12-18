# -*- coding: utf-8 -*-
"""26.664 (bug de flota, visto en un staging) — la venta cancelada NO escribe stock en ML si no corresponde.

Antes: importar una orden que en ML ya está cancelada la cancelaba en Odoo y, después del commit,
publicaba en ML el stock de Odoo de sus productos (en 'republish' y también en 'hold', con 0), sin
mirar «Publicar Stock» ni si la base estaba neutralizada.
Se mide por el camino real (`_meli_cancel_finish` → `_meli_cancel_stock_followup`), contando las
llamadas a `meli_stock_post_after_commit` (la única puerta a la red de este flujo) y, para la segunda
guarda, a `product_post_stock` dentro de `meli_stock_post_now`. Sin red.
"""
import contextlib
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from odoo.addons.meli_oerp.models import meli_cancel_stock as MCS


def _set_icp(env, key, value):
    """ir.config_parameter: Odoo 20 tiene set_str; 16-19, set_param."""
    icp = env["ir.config_parameter"].sudo()
    (icp.set_str if hasattr(icp, "set_str") else icp.set_param)(key, "True" if value else "False")


class _Registry(object):
    def __init__(self, cr):
        self.cr = cr

    def cursor(self):
        return contextlib.nullcontext(self.cr)


@tagged("post_install", "-at_install", "meli", "meli_cancel", "meli_26664_cancel_stock_gate")
class TestCancelStockGate(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env["res.partner"].create({"name": "Comprador 26664"})
        Product = cls.env["product.product"]
        vals = {"name": "Producto 26664", "type": "consu", "list_price": 100.0}
        if "is_storable" not in Product._fields:
            vals["type"] = "product"
        else:
            vals["is_storable"] = True
        cls.product = Product.create(vals)
        cls.company = cls.env.company
        cls._n = 0

    def setUp(self):
        super().setUp()
        setattr(self.env.cr, MCS._PENDING_ATTR, None)
        _set_icp(self.env, "database.is_neutralized", False)
        self.company.mercadolibre_cancel_stock_mode = "republish"
        self.company.mercadolibre_cron_post_update_stock = True

    def _so(self):
        type(self)._n += 1
        so = self.env["sale.order"].create({
            "partner_id": self.partner.id,
            "meli_order_id": "2000066400%05d" % self._n,
            "meli_status": "cancelled",
            "order_line": [(0, 0, {"product_id": self.product.id, "product_uom_qty": 1.0, "price_unit": 100.0})],
        })
        so.action_confirm()
        return so

    @staticmethod
    def _msg(call):
        args = call[0]
        return (args[0] % args[1:]) if len(args) > 1 else str(args[0])

    def _cancel(self, so):
        with patch.object(MCS, "meli_stock_post_after_commit", autospec=True) as post:
            self.assertTrue(so._meli_cancel_finish("ML canceló (test 26664)"))
        self.assertEqual(so.state, "cancel")
        return post

    # --- «Publicar Stock» apagado ⇒ 0 -------------------------------------------------------
    def test_publicar_stock_apagado_republish_cero(self):
        self.company.mercadolibre_cron_post_update_stock = False
        with patch.object(MCS, "_logger") as log:
            post = self._cancel(self._so())
        self.assertEqual(post.call_count, 0, "publicó stock en ML con «Publicar Stock» apagado")
        self.assertTrue(any("se omite republicar stock" in self._msg(c) and "Publicar Stock" in self._msg(c)
                            for c in log.info.call_args_list), log.mock_calls)

    def test_publicar_stock_apagado_hold_cero_pero_retiene(self):
        self.company.mercadolibre_cron_post_update_stock = False
        self.company.mercadolibre_cancel_stock_mode = "hold"
        post = self._cancel(self._so())
        self.assertEqual(post.call_count, 0, "en 'hold' publicó 0 en ML con «Publicar Stock» apagado")
        self.assertTrue(self.product.meli_stock_hold, "la retención local (sin red) debe marcarse igual")

    def test_manda_la_config_recibida_sobre_la_compania(self):
        # Compañía con «Publicar Stock» prendido, config del flujo (la de la cuenta) apagada ⇒ 0.
        cfg = self.env["res.company"].new({"mercadolibre_cron_post_update_stock": False})
        so = self._so()
        self.assertTrue(so._meli_cancel_stock_post_skip_reason(config=cfg))
        self.assertFalse(so._meli_cancel_stock_post_skip_reason(config=self.company))

    # --- base neutralizada ⇒ 0, aun con el opt-in 26.663 del token ----------------------------
    def test_neutralizada_cero_aun_con_opt_in_de_token(self):
        _set_icp(self.env, "database.is_neutralized", True)
        _set_icp(self.env, "meli_oerp.allow_refresh_neutralized", True)
        with patch.object(MCS, "_logger") as log:
            post = self._cancel(self._so())
        self.assertEqual(post.call_count, 0, "una base neutralizada publicó stock en ML")
        self.assertTrue(any("se omite republicar stock" in self._msg(c) and "neutralizada" in self._msg(c)
                            for c in log.info.call_args_list), log.mock_calls)

    def test_neutralizada_segunda_guarda_post_now(self):
        _set_icp(self.env, "database.is_neutralized", True)
        with patch.object(type(self.env["product.product"]), "product_post_stock", autospec=True) as pps:
            done = MCS.meli_stock_post_now(_Registry(self.env.cr), self.env.uid, {}, [self.product.id])
        self.assertEqual(done, [])
        self.assertEqual(pps.call_count, 0)

    # --- «Publicar Stock» prendido + base normal ⇒ comportamiento de siempre -------------------
    def test_normal_republish_publica(self):
        post = self._cancel(self._so())
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args[0][1], [self.product.id])

    def test_normal_hold_publica(self):
        self.company.mercadolibre_cancel_stock_mode = "hold"
        post = self._cancel(self._so())
        self.assertEqual(post.call_count, 1)
        self.assertTrue(self.product.meli_stock_hold)

    def test_normal_post_now_publica(self):
        with patch.object(type(self.env["product.product"]), "product_post_stock", autospec=True) as pps:
            done = MCS.meli_stock_post_now(_Registry(self.env.cr), self.env.uid, {}, [self.product.id])
        self.assertEqual(done, [self.product.id])
        self.assertEqual(pps.call_count, 1)
