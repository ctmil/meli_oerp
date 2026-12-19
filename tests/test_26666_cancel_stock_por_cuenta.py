# -*- coding: utf-8 -*-
"""26.666 (pedido de un cliente con varias cuentas) — la venta cancelada publica stock SÓLO en las
vinculaciones cuya cuenta tiene «Publicar Stock» (`mercadolibre_cron_post_update_stock`) prendido.

26.664 ya frena la publicación si la cuenta DE LA VENTA lo tiene apagado. Pero publicar el stock de
un producto recorre TODAS sus vinculaciones (meli_oerp_multiple: una por cuenta), así que una
cancelación en una cuenta prendida escribía también en las cuentas apagadas. Se mide sobre
`meli_stock_post_now` (la única salida a la red de este flujo) con vinculaciones simuladas: el test
corre con o sin meli_oerp_multiple instalado. Sin red.
"""
import contextlib
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from odoo.addons.meli_oerp.models import meli_cancel_stock as MCS

FIELD = MCS.MELI_CANCEL_STOCK_PUBLISH_FIELD


class _Registry(object):
    def __init__(self, cr):
        self.cr = cr

    def cursor(self):
        return contextlib.nullcontext(self.cr)


class _Cfg(object):
    _fields = {FIELD: True}

    def __init__(self, on):
        self.on = on

    def __bool__(self):
        return True

    def __getitem__(self, key):
        assert key == FIELD
        return self.on


class _Account(object):
    _fields = {"configuration": True, "company_id": True}

    def __init__(self, name, on):
        self.name = name
        self.configuration = _Cfg(on)
        self.company_id = False


class _Bindings(list):
    """Recordset mínimo de vinculaciones: filtered, resta, mapped y product_post_stock."""
    posted = None  # lista compartida donde se anotan las vinculaciones publicadas

    def filtered(self, func):
        return _Bindings([b for b in self if func(b)])

    def __sub__(self, other):
        return _Bindings([b for b in self if b not in other])

    def mapped(self, path):
        assert path == "connection_account.name"
        return [b.connection_account.name for b in self]

    def product_post_stock(self):
        _Bindings.posted.extend(self)


class _Binding(object):
    _fields = {"connection_account": True}

    def __init__(self, account):
        self.connection_account = account


class _Product(object):
    _fields = {"mercadolibre_bindings": True}

    def __init__(self, bindings):
        self.mercadolibre_bindings = _Bindings(bindings)
        self.display_name = "Producto 26666"
        self.product_post_stock_calls = 0

    def product_post_stock(self):
        self.product_post_stock_calls += 1


@tagged("post_install", "-at_install", "meli", "meli_cancel", "meli_26666_cancel_stock_por_cuenta")
class TestCancelStockPorCuenta(TransactionCase):

    def setUp(self):
        super().setUp()
        _Bindings.posted = []
        self.on = _Binding(_Account("CUENTA_ON", True))
        self.off = _Binding(_Account("CUENTA_OFF", False))

    # --- helper puro -------------------------------------------------------------------------
    def test_todas_prendidas_camino_de_siempre(self):
        p = _Product([self.on, _Binding(_Account("OTRA_ON", True))])
        self.assertTrue(MCS._meli_cancel_post_product(p))
        self.assertEqual(p.product_post_stock_calls, 1, "con todo prendido debe ir por product_post_stock")
        self.assertEqual(_Bindings.posted, [])

    def test_todas_apagadas_no_publica(self):
        p = _Product([self.off, _Binding(_Account("OTRA_OFF", False))])
        with patch.object(MCS, "_logger") as log:
            self.assertFalse(MCS._meli_cancel_post_product(p))
        self.assertEqual(p.product_post_stock_calls, 0, "publicó con «Publicar Stock» apagado en todas")
        self.assertEqual(_Bindings.posted, [])
        self.assertTrue(log.info.called)

    def test_mixto_solo_las_prendidas(self):
        p = _Product([self.on, self.off])
        with patch.object(MCS, "_logger") as log:
            self.assertTrue(MCS._meli_cancel_post_product(p))
        self.assertEqual(p.product_post_stock_calls, 0, "no debe recorrer todas las vinculaciones")
        self.assertEqual(_Bindings.posted, [self.on], "sólo la vinculación de la cuenta prendida")
        msg = log.info.call_args[0][0] % log.info.call_args[0][1:]
        self.assertIn("CUENTA_OFF", msg)

    def test_sin_cuenta_o_sin_campo_no_cambia_nada(self):
        sin_cuenta = _Binding(False)
        self.assertTrue(MCS._meli_binding_post_stock_on(sin_cuenta))
        acc = _Account("SIN_CAMPO", False)
        acc.configuration = False
        self.assertTrue(MCS._meli_binding_post_stock_on(_Binding(acc)))

    # --- por la salida real: meli_stock_post_now ---------------------------------------------
    def _post_now(self, flag_cuenta):
        """Producto real con una vinculación simulada; product_post_stock mockeado (sin red)."""
        Product = self.env["product.product"]
        product = Product.create({"name": "Producto 26666 real"})
        binding = _Binding(_Account("CUENTA", flag_cuenta))
        PP = type(product)
        props = {"mercadolibre_bindings": property(lambda s: _Bindings([binding]))}
        with patch.object(PP, "product_post_stock", autospec=True) as pps, \
                patch.object(MCS, "_meli_neutralized", return_value=False), \
                patch.dict(PP._fields, {"mercadolibre_bindings": True}) if "mercadolibre_bindings" not in PP._fields \
                else contextlib.nullcontext(), \
                patch.object(PP, "mercadolibre_bindings", props["mercadolibre_bindings"], create=True):
            done = MCS.meli_stock_post_now(_Registry(self.env.cr), self.env.uid, {}, [product.id])
        return product, done, pps

    def test_post_now_flag_false_no_llama_product_post_stock(self):
        product, done, pps = self._post_now(False)
        self.assertEqual(pps.call_count, 0, "con «Publicar Stock» apagado llamó product_post_stock")
        self.assertEqual(done, [])

    def test_post_now_flag_true_llama_product_post_stock(self):
        product, done, pps = self._post_now(True)
        self.assertEqual(pps.call_count, 1)
        self.assertEqual(done, [product.id])
