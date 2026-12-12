# -*- coding: utf-8 -*-
"""[26.654] GTIN y EMPTY_GTIN_REASON no van juntos (tag `meli_26654`).

Caso de un cliente: la plantilla tiene la linea de atributo «Motivo de GTIN vacio» (EMPTY_GTIN_REASON) cargada
como rodeo, y desde 26.653 el GTIN sale del codigo padre de la plantilla. El camino clasico mandaba los dos
juntos y ML puede rechazar el par. Ahora: con GTIN valido en el bloque, el motivo no va; sin GTIN, igual que antes.
Sin red.
"""
from unittest.mock import patch

from odoo.tests import common, tagged

from odoo.addons.meli_oerp.models.product import meli_drop_empty_gtin_reason, meli_body_drop_empty_gtin_reason

PADRE = '7798447987598'   # EAN-13 valido
MOTIVO = {'id': 'EMPTY_GTIN_REASON', 'value_name': 'El producto no tiene código registrado'}
BRAND = {'id': 'BRAND', 'value_name': 'FW'}


def _ids(atts):
    return [a.get('id') for a in (atts or [])]


@tagged('post_install', '-at_install', 'meli', 'meli_26654')
class TestMeliGtinSinMotivo(common.TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        att = cls.env['product.attribute'].create({'name': 'Diseño 26654', 'create_variant': 'always'})
        v1 = cls.env['product.attribute.value'].create({'name': 'Soft 1', 'attribute_id': att.id})
        v2 = cls.env['product.attribute.value'].create({'name': 'Soft 2', 'attribute_id': att.id})
        cls.tmpl = cls.env['product.template'].create({
            'name': 'Cuaderno 26654', 'default_code': '202752',
            'attribute_line_ids': [(0, 0, {'attribute_id': att.id, 'value_ids': [(6, 0, [v1.id, v2.id])]})]})
        cls.v1 = cls.tmpl.product_variant_ids[:1]
        cls.Tmpl = type(cls.env['product.template'])

    def _con_padre(self, code=PADRE):
        return patch.object(self.Tmpl, '_meli_gtin_template_code', lambda s: code)

    # ---- helpers puros ----
    def test_lista_con_gtin_saca_el_motivo(self):
        out = meli_drop_empty_gtin_reason([BRAND, MOTIVO, {'id': 'GTIN', 'value_name': PADRE}])
        self.assertEqual(_ids(out), ['BRAND', 'GTIN'])

    def test_lista_sin_gtin_queda_igual(self):
        atts = [BRAND, MOTIVO]
        self.assertEqual(meli_drop_empty_gtin_reason(atts), atts)

    def test_gtin_invalido_no_cuenta(self):
        atts = [MOTIVO, {'id': 'GTIN', 'value_name': 'SKU-INTERNO'}]
        self.assertEqual(_ids(meli_drop_empty_gtin_reason(atts)), ['EMPTY_GTIN_REASON', 'GTIN'])

    def test_body_item_y_variaciones(self):
        body = {'attributes': [BRAND, MOTIVO, {'id': 'GTIN', 'value_name': PADRE}],
                'variations': [{'attributes': [MOTIVO, {'id': 'GTIN', 'value_name': PADRE}]},
                               {'attributes': [MOTIVO]}]}
        meli_body_drop_empty_gtin_reason(body)
        self.assertEqual(_ids(body['attributes']), ['BRAND', 'GTIN'])
        self.assertEqual(_ids(body['variations'][0]['attributes']), ['GTIN'])
        self.assertEqual(_ids(body['variations'][1]['attributes']), ['EMPTY_GTIN_REASON'], "sin GTIN, queda")

    def test_body_item_sin_gtin_todas_las_variaciones_con_gtin(self):
        body = {'attributes': [BRAND, MOTIVO],
                'variations': [{'attributes': [{'id': 'GTIN', 'value_name': PADRE}]},
                               {'attributes': [{'id': 'GTIN', 'value_name': PADRE}]}]}
        meli_body_drop_empty_gtin_reason(body)
        self.assertEqual(_ids(body['attributes']), ['BRAND'])

    def test_body_item_sin_gtin_alguna_variacion_sin_gtin_queda(self):
        body = {'attributes': [BRAND, MOTIVO],
                'variations': [{'attributes': [{'id': 'GTIN', 'value_name': PADRE}]}, {'attributes': []}]}
        meli_body_drop_empty_gtin_reason(body)
        self.assertEqual(_ids(body['attributes']), ['BRAND', 'EMPTY_GTIN_REASON'])

    def test_body_sin_gtin_ni_variaciones_queda_igual(self):
        body = {'attributes': [BRAND, MOTIVO]}
        meli_body_drop_empty_gtin_reason(body)
        self.assertEqual(_ids(body['attributes']), ['BRAND', 'EMPTY_GTIN_REASON'])

    # ---- camino clasico: atributos de la variante ----
    def test_variante_con_gtin_padre_y_motivo_no_manda_motivo(self):
        with self._con_padre():
            atts = self.v1._update_sku_attribute([BRAND, MOTIVO], set_sku=False, set_barcode=True)
        self.assertIn({'id': 'GTIN', 'value_name': PADRE}, atts)
        self.assertNotIn('EMPTY_GTIN_REASON', _ids(atts))

    def test_variante_sin_gtin_con_motivo_lo_manda(self):
        self.assertFalse(self.v1._meli_gtin_code())
        atts = self.v1._update_sku_attribute([BRAND, MOTIVO], set_sku=False, set_barcode=True)
        self.assertIn('EMPTY_GTIN_REASON', _ids(atts))
        self.assertNotIn('GTIN', _ids(atts))

    def test_post_barcode_apagado_conserva_el_motivo(self):
        with self._con_padre():
            atts = self.v1._update_sku_attribute([BRAND, MOTIVO], set_sku=False, set_barcode=False)
        self.assertEqual(_ids(atts), ['BRAND', 'EMPTY_GTIN_REASON'], "si no va GTIN, el motivo sigue")
