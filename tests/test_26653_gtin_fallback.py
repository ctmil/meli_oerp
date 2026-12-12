# -*- coding: utf-8 -*-
"""[26.653] GTIN con fallback (tag `meli_26653`): variante -> codigo padre de la plantilla -> componente del kit.

Pedido de un cliente: productos con variantes por diseño donde la variante no tiene codigo de barras
(Odoo no deja repetirlo) y el EAN esta en un campo PROPIO de la plantilla (`template_barcode`, no es
del suite); y kits (BoM phantom) sin codigo propio. ML exige GTIN en la categoria y rechazaba.
Garantia: en una base SIN `template_barcode` el GTIN que se manda no cambia.
Sin red: todo es lectura local.
"""
from unittest.mock import patch

from odoo.tests import common, tagged

PADRE = '7799133014284'       # EAN-13 valido (plantilla con variantes por diseño)
COMPONENTE = '7792564062947'  # EAN-13 valido (componente del kit)
PROPIO = '7798447987598'      # EAN-13 valido
KIT_PARAM = 'meli_oerp.gtin_kit_component_fallback'


@tagged('post_install', '-at_install', 'meli', 'meli_26653')
class TestMeliGtinFallback(common.TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        att = cls.env['product.attribute'].create({'name': 'Diseño 26653', 'create_variant': 'always'})
        v1 = cls.env['product.attribute.value'].create({'name': 'Diseño 1', 'attribute_id': att.id})
        v2 = cls.env['product.attribute.value'].create({'name': 'Diseño 2', 'attribute_id': att.id})
        cls.tmpl = cls.env['product.template'].create({
            'name': 'Cuaderno 26653', 'default_code': '1208244',
            'attribute_line_ids': [(0, 0, {'attribute_id': att.id, 'value_ids': [(6, 0, [v1.id, v2.id])]})]})
        cls.v1, cls.v2 = cls.tmpl.product_variant_ids[:2]
        cls.Tmpl = type(cls.env['product.template'])

    def _con_padre(self, code=PADRE):
        """Simula la base del cliente: la plantilla aporta el codigo padre."""
        return patch.object(self.Tmpl, '_meli_gtin_template_code', lambda s: code)

    def _con_campo(self, value):
        """Simula que la plantilla TIENE el campo `template_barcode` (sin tocar el registro)."""
        fields_ = dict(self.Tmpl._fields)
        fields_['template_barcode'] = object()
        return patch.object(self.Tmpl, '_fields', fields_), \
            patch.object(self.Tmpl, 'template_barcode', value, create=True)

    def _set_param(self, value):
        icp = self.env['ir.config_parameter'].sudo()
        (getattr(icp, 'set_param', None) or icp.set_str)(KIT_PARAM, value)

    # ---- sin template_barcode: nada cambia ----
    def test_sin_campo_no_cambia(self):
        self.assertNotIn('template_barcode', self.env['product.template']._fields)
        self.assertFalse(self.tmpl._meli_gtin_template_code())
        self.assertFalse(self.v1._meli_gtin_code())
        self.v1.barcode = PROPIO
        self.assertEqual(self.v1._meli_gtin_code(), PROPIO)
        self.v2.barcode = 'SKU-INTERNO'
        self.assertFalse(self.v2._meli_gtin_code(), "un SKU no es GTIN")
        self.assertFalse(self.v2._meli_gtin_kit_fallback_enabled(), "sin el campo, el kit queda apagado")

    def test_campo_template_barcode_se_lee_solo_si_existe(self):
        p1, p2 = self._con_campo(PADRE)
        with p1, p2:
            self.assertEqual(self.tmpl._meli_gtin_template_code(), PADRE)
            self.assertTrue(self.v1._meli_gtin_kit_fallback_enabled(), "con el campo, el kit queda prendido")
        p1, p2 = self._con_campo('123')
        with p1, p2:
            self.assertFalse(self.tmpl._meli_gtin_template_code(), "un padre invalido no se manda")

    # ---- plantilla con codigo padre ----
    def test_variantes_sin_codigo_toman_el_padre(self):
        with self._con_padre():
            self.assertEqual(self.v1._meli_gtin_code(), PADRE)
            self.assertEqual(self.v2._meli_gtin_code(), PADRE, "mismo GTIN en varias variaciones: ML lo acepta")
            atts = self.v1._update_sku_attribute([], set_sku=False, set_barcode=True)
            self.assertIn({'id': 'GTIN', 'value_name': PADRE}, atts)
            # el atributo GTIN que ya venia se reemplaza por el padre
            atts = self.v1._update_sku_attribute([{'id': 'GTIN', 'value_name': ''}], set_sku=False, set_barcode=True)
            self.assertEqual([a for a in atts if a.get('id') == 'GTIN'], [{'id': 'GTIN', 'value_name': PADRE}])
            # set_barcode apagado (config mercadolibre_post_barcode) => no se manda
            atts = self.v1._update_sku_attribute([], set_sku=False, set_barcode=False)
            self.assertFalse([a for a in atts if a.get('id') == 'GTIN'])

    def test_codigo_propio_valido_gana_al_padre(self):
        self.v1.barcode = PROPIO
        with self._con_padre():
            self.assertEqual(self.v1._meli_gtin_code(), PROPIO)
            self.assertEqual(self.v2._meli_gtin_code(), PADRE)

    def test_codigo_propio_invalido_cae_al_padre(self):
        self.v1.barcode = 'SKU-INTERNO'
        with self._con_padre():
            self.assertEqual(self.v1._meli_gtin_code(), PADRE)

    # ---- kits (BoM phantom) ----
    def _kit(self, n_comp=1):
        if 'mrp.bom' not in self.env:
            self.skipTest('mrp no instalado')
        P = self.env['product.product']
        comps = [P.create({'name': 'Componente 26653 %d' % i, 'type': 'consu',
                           'barcode': COMPONENTE if i == 0 else PROPIO}) for i in range(n_comp)]
        kit = P.create({'name': 'Pack x5 26653', 'default_code': '21800', 'type': 'consu'})
        self.env['mrp.bom'].create({
            'product_tmpl_id': kit.product_tmpl_id.id, 'type': 'phantom', 'product_qty': 1,
            'bom_line_ids': [(0, 0, {'product_id': c.id, 'product_qty': 5 if i == 0 else 1, 'sequence': 10 + i})
                             for i, c in enumerate(comps)]})
        return kit

    def test_kit_apagado_por_defecto_sin_campo(self):
        kit = self._kit()
        self.assertFalse(kit._meli_gtin_code(), "sin template_barcode ni parametro: nada cambia")

    def test_kit_toma_el_componente(self):
        kit = self._kit()
        self._set_param('1')
        self.assertEqual(kit._meli_gtin_code(), COMPONENTE)

    def test_kit_varios_componentes_toma_el_primero(self):
        kit = self._kit(n_comp=2)
        self._set_param('1')
        self.assertEqual(kit._meli_gtin_code(), COMPONENTE)

    def test_kit_con_codigo_propio_no_usa_el_componente(self):
        kit = self._kit()
        kit.barcode = PROPIO
        self._set_param('1')
        self.assertEqual(kit._meli_gtin_code(), PROPIO)

    def test_kit_parametro_en_cero_apaga_aunque_haya_campo(self):
        kit = self._kit()
        self._set_param('0')
        p1, p2 = self._con_campo(False)
        with p1, p2:
            self.assertFalse(kit._meli_gtin_code())
