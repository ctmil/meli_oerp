# -*- coding: utf-8 -*-
"""Una venta ya facturada conserva su contacto de facturación al re-sincronizar, aunque ML informe otro
documento. Camino real orders_update_order_json con ML simulado. Documentos ficticios."""
from odoo.tests import common, tagged

from .test_26671_cliente_fiscal import _ImportMixin, _billing_cuit_ri, _billing_dni_cf, OID_1, CUIT, DNI


class _FacturaMixin:
    def _anular(self, inv):
        """Nota de credito publicada por el total."""
        line = inv.invoice_line_ids[:1]
        nc = self.env['account.move'].create({
            'move_type': 'out_refund', 'partner_id': inv.partner_id.id, 'journal_id': inv.journal_id.id,
            'reversed_entry_id': inv.id, 'invoice_line_ids': [(0, 0, {
                'name': 'Prueba', 'quantity': 1, 'price_unit': line.price_unit, 'account_id': line.account_id.id,
                'tax_ids': [(5, 0, 0)]})]})
        self.env.flush_all()
        self.env.cr.execute("UPDATE account_move SET state='posted' WHERE id=%s", (nc.id,))
        self.env.cr.execute("UPDATE account_move SET payment_state='reversed' WHERE id=%s", (inv.id,))
        self.env.invalidate_all()
        self.assertEqual(nc.amount_total, inv.amount_total)

    def _factura(self, so, state='posted'):
        """Factura vinculada a la venta. El estado se fija directo: acá no se prueba la contabilidad."""
        journal = self.env['account.journal'].create({
            'name': 'Prueba 765', 'code': 'P765', 'type': 'sale', 'company_id': so.company_id.id})
        line = {'name': 'Prueba', 'quantity': 1, 'price_unit': 1000.0,
                'sale_line_ids': [(6, 0, so.order_line[:1].ids)], 'tax_ids': [(5, 0, 0)]}
        account = self.env['account.account'].search([('account_type', '=', 'income')], limit=1)
        if not account:
            account = self.env['account.account'].create({
                'name': 'Ventas 765', 'code': '765001', 'account_type': 'income'})
        line['account_id'] = account.id
        inv = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': so.partner_invoice_id.id, 'journal_id': journal.id,
            'invoice_line_ids': [(0, 0, line)]})
        self.env.flush_all()
        self.env.cr.execute("UPDATE account_move SET state=%s WHERE id=%s", (state, inv.id))
        self.env.invalidate_all()
        self.assertEqual((so.invoice_ids, inv.state), (inv, state), 'control: factura vinculada a la venta')
        return inv

@tagged('post_install', '-at_install', 'meli', 'meli_26765')
class TestFacturadaConservaContacto(_FacturaMixin, _ImportMixin, common.TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_company()

    def setUp(self):
        super().setUp()
        fields = self.env['res.partner']._fields
        if 'l10n_ar_afip_responsibility_type_id' not in fields or not ('l10n_latam_identification_type_id' in fields or self.env['res.partner']._meli_ar_identifiers_active()):
            self.skipTest('sin l10n_ar')
        self.company.country_id = self.env.ref('base.ar')
        self._opcion(False)

    def test_1_facturada_no_cambia(self):
        so = self._import(OID_1, _billing_cuit_ri())
        ficha, cliente = so.partner_invoice_id, so.partner_id
        self.assertEqual(ficha._meli_document(), CUIT)
        self._factura(so)
        for _i in range(2):
            so = self._import(OID_1, _billing_dni_cf())
            self.assertEqual((so.partner_invoice_id, so.partner_id), (ficha, cliente))
            self.assertEqual(ficha._meli_document(), CUIT)

    def test_2_sin_factura_sigue_a_ml(self):
        so = self._import(OID_1, _billing_cuit_ri())
        so = self._import(OID_1, _billing_dni_cf())
        self.assertEqual(so.partner_invoice_id._meli_document(), DNI)

    def test_3_borrador_sigue_a_ml(self):
        so = self._import(OID_1, _billing_cuit_ri())
        self._factura(so, 'draft')
        so = self._import(OID_1, _billing_dni_cf())
        self.assertEqual(so.partner_invoice_id._meli_document(), DNI)

    def test_4_factura_anulada_por_nota_de_credito_sigue_a_ml(self):
        """Anulada entera, hay que volver a facturar: vale el dato corregido."""
        so = self._import(OID_1, _billing_cuit_ri())
        inv = self._factura(so)
        self._anular(inv)
        so = self._import(OID_1, _billing_dni_cf())
        self.assertEqual(so.partner_invoice_id._meli_document(), DNI)

    def test_5_cliente_fiscal_facturado_no_cambia(self):
        """Con «Usar el contacto fiscal como cliente», el cliente de la venta facturada tampoco se mueve."""
        self._opcion(True)
        so = self._import(OID_1, _billing_cuit_ri())
        ficha = so.partner_invoice_id
        self.assertEqual(so.partner_id, ficha)
        self._factura(so)
        so = self._import(OID_1, _billing_dni_cf())
        self.assertEqual((so.partner_invoice_id, so.partner_id), (ficha, ficha))

    def test_6_el_cambio_a_mano_sigue_siendo_a_mano(self):
        so = self._import(OID_1, _billing_cuit_ri())
        otro = self.env['res.partner'].create({'name': 'Elegido a mano'})
        so.partner_invoice_id = otro
        inv = self._factura(so)
        so = self._import(OID_1, _billing_dni_cf())
        self.assertEqual(so.partner_invoice_id, otro)
        self._anular(inv)
        so = self._import(OID_1, _billing_dni_cf())
        self.assertEqual(so.partner_invoice_id, otro)


@tagged('post_install', '-at_install', 'meli', 'meli_26765')
class TestFacturadaSinLocalizacion(_FacturaMixin, _ImportMixin, common.TransactionCase):
    """La regla, sin depender de la localización: la usan la orden, el envío y el pack."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_company()

    def test_1_regla(self):
        Partner = self.env['res.partner']
        cliente, ficha, otra = [Partner.create({'name': n}) for n in ('Comprador', 'Ficha', 'Otra')]
        so = self.env['sale.order'].create({
            'partner_id': cliente.id, 'partner_invoice_id': ficha.id, 'meli_order_id': '765001',
            'order_line': [(0, 0, {'product_id': self.product.id, 'product_uom_qty': 1, 'price_unit': 10.0})]})
        self.assertFalse(so._meli_address_locked('partner_invoice_id'))
        self.assertEqual(so._meli_merge_ml_addresses({}, invoice_partner=otra).get('partner_invoice_id'), otra.id)
        inv = self._factura(so)
        self.assertTrue(so._meli_address_locked('partner_invoice_id'))
        self.assertNotIn('partner_invoice_id', so._meli_merge_ml_addresses({}, invoice_partner=otra))
        vals = so._meli_merge_ml_addresses({'partner_id': cliente.id}, invoice_partner=otra)
        self.assertEqual(vals.get('partner_invoice_id'), ficha.id, 'se re-manda: es compute sobre partner_id')
        self._anular(inv)
        self.assertEqual(so._meli_merge_ml_addresses({}, invoice_partner=otra).get('partner_invoice_id'), otra.id)
