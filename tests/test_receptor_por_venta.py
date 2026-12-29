# -*- coding: utf-8 -*-
"""El receptor de una venta no depende de que ML repita el documento, ni del orden en que se importan las
ordenes de un pack, ni de la nota de credito de otra factura. Documentos ficticios."""
from odoo.tests import tagged

from . import test_fiscal_por_venta as base     # sin importar la clase: 16 y 17 la correrian dos veces
from .test_fiscal_por_venta import A, B, C, CUIT, DNI, _cf, _ri


class _Receptor(base.TestFiscalPorVenta):

    def setUp(self):
        super().setUp()
        self.logistica = 'fulfillment'

    def _meli(self, oid):
        """ML contesta por cualquiera de las ordenes, no solo por la que se importa."""
        oj, meli = super()._meli(oid)
        for otra in self.billing:
            meli.routes += [('/orders/billing-info/MLA/BI%s' % otra, self.billing[otra]),
                            ('/orders/%s/' % otra, {}), ('/orders/%s' % otra, self._json(otra))]
        return oj, meli

    def _dni(self, so):
        self._es(so.partner_invoice_id, DNI, self.cf, 'B')

    def _cuit(self, so):
        self._es(so.partner_invoice_id, CUIT, self.ri, 'A')

    def _borrador(self, so, doc):
        inv = self._factura(so, publicar=False)
        self.assertEqual((inv.state, inv.partner_id._meli_document()), ('draft', doc))
        return inv

    def _olvidar(self, *oids):
        """Como queda una orden importada con una version anterior: sin su dato guardado."""
        for oid in oids:
            self._orden(oid).write({'billing_partner_id': False, 'billing_doc_number': False})


# los casos de la clase base corren en su clase
for _name in dir(base.TestFiscalPorVenta):
    if _name.startswith('test_'):
        setattr(_Receptor, _name, None)


@tagged('post_install', '-at_install', 'meli', 'meli_receptor_venta')
class TestReceptorSinDocumento(_Receptor):
    """1. ML deja de informar el documento."""

    def _resincronizar(self, estado):
        so_a = self._sync(A)
        self._factura(so_a)
        so = self._sync(B)
        self._dni(so)
        antes = (so.partner_id, so.partner_invoice_id, so.fiscal_position_id)
        inv = self._factura(so, publicar=estado == 'publicada') if estado else None
        self.billing[B] = {}
        for paso in (self._sync, self._solo_envio, self._sync):
            paso(B)
            self.assertEqual((so.partner_id, so.partner_invoice_id, so.fiscal_position_id), antes)
            self.assertEqual((self._orden(B).billing_partner_id, self._orden(B).billing_doc_number), (antes[1], DNI))
        self._cuit(so_a)
        self._es((inv or self._borrador(so, DNI)).partner_id, DNI, self.cf, 'B')

    def test_1_sin_factura(self):
        self._resincronizar(None)

    def test_2_con_borrador(self):
        self._resincronizar('borrador')

    def test_3_con_factura_publicada(self):
        self._resincronizar('publicada')

    def test_4_venta_sin_pack(self):
        self.pack = False
        self._resincronizar(None)

    def test_5_envio_no_full(self):
        self.logistica = 'drop_off'
        self._resincronizar(None)

    def _anterior(self):
        self._sync(A)
        so = self._sync(B)
        ficha = so.partner_invoice_id
        self._olvidar(B)
        self.billing[B] = {}
        self._sync(B)
        self.assertEqual(so.partner_invoice_id, ficha)
        self._borrador(so, DNI)

    def test_6_orden_importada_antes_de_actualizar(self):
        """La orden no tiene el dato guardado, pero su venta ya estaba identificada."""
        self._anterior()

    def test_7_orden_importada_antes_de_actualizar_sin_pack(self):
        self.pack = False
        self._anterior()

    def test_8_venta_que_ya_habia_perdido_el_dni(self):
        """La orden conserva el DNI y la venta quedo con el CUIT: vuelve al de su orden, por los dos caminos."""
        principal = self._sync(A).partner_invoice_id
        so = self._sync(B)
        self.billing[B] = {}
        for paso in (self._sync, self._solo_envio):
            so.write({'partner_invoice_id': principal.id, 'meli_partner_invoice_auto_id': principal.id})
            paso(B)
            self._dni(so)

    def _a_mano(self, paso_sin_dato):
        """Un receptor elegido a mano se respeta aunque ML no traiga el dato, y tambien cuando vuelve."""
        self._sync(A)
        so = self._sync(B)
        otro = self.env['res.partner'].create({'name': 'Elegido a mano'})
        so.partner_invoice_id = otro
        self._olvidar(B)
        self.billing[B] = {}
        paso_sin_dato(B)
        self.assertEqual(so.partner_invoice_id, otro)
        self.billing[B] = _cf()
        for paso in (self._sync, self._solo_envio):
            paso(B)
            self.assertEqual(so.partner_invoice_id, otro)

    def test_d_elegido_a_mano(self):
        self._a_mano(self._sync)

    def test_e_elegido_a_mano_solo_envio(self):
        self._a_mano(self._solo_envio)

    def test_9_el_documento_llega_despues(self):
        self._sync(A)
        self.billing[B] = {}
        so = self._sync(B)
        self._cuit(so)          # limite declarado: sin ningun documento, el contacto principal
        self.billing[B] = _cf()
        self._sync(B)
        self._dni(so)
        self.billing[B] = {}
        self._sync(B)
        self._dni(so)
        self._borrador(so, DNI)

    def test_a_documento_nuevo_si_se_toma(self):
        self._sync(A)
        so = self._sync(B)
        self.billing[B] = _ri()
        self._sync(B)
        self._cuit(so)

    def _cliente_cambiado(self, dato):
        """Cambiar el cliente de la venta recalcula el contacto de facturacion en Odoo: la misma
        sincronizacion que repone el cliente tiene que dejar el receptor de la orden."""
        self._sync(A)
        so = self._sync(B)
        cliente, ficha = so.partner_id, so.partner_invoice_id
        so.partner_id = self.env['res.partner'].create({'name': 'Otro'})
        so.partner_invoice_id = ficha
        self.billing[B] = dato
        self._sync(B)
        self.assertEqual((so.partner_id, so.partner_invoice_id), (cliente, ficha))

    def test_b_cliente_cambiado_a_mano(self):
        self._cliente_cambiado(_cf())

    def test_c_cliente_cambiado_a_mano_sin_pack(self):
        self.pack = False
        self._cliente_cambiado({})


@tagged('post_install', '-at_install', 'meli', 'meli_receptor_venta')
class TestReceptorPackParcial(_Receptor):
    """2. Pack con una orden con documento y otra sin."""

    def _mixto(self, orden, con=B):
        sin = C if con == B else B
        self._sync(A)
        self.billing[sin] = {}
        so = self._pack_doble(orden)
        self._dni(so)
        self.assertFalse(self._orden(sin).billing_doc_number)
        self._borrador(so, DNI)
        for oid in (B, C, C, B):
            self._sync(oid)
            self._dni(so)
            self._solo_envio(oid)
            self._dni(so)
        self.assertFalse(so.meli_billing_conflict)

    def test_1_primero_la_que_trae_documento(self):
        self._mixto((B, C))

    def test_2_primero_la_que_no_trae(self):
        self._mixto((C, B))

    def test_3_el_documento_lo_trae_la_segunda_orden(self):
        self._mixto((B, C), con=C)

    def test_4_el_documento_lo_trae_la_segunda_orden_al_reves(self):
        self._mixto((C, B), con=C)

    def test_5_envio_no_full(self):
        self.logistica = 'drop_off'
        self._mixto((B, C))

    def test_6_ninguna_trae_y_despues_llega(self):
        self._sync(A)
        self.billing[B] = self.billing[C] = {}
        so = self._pack_doble()
        self._cuit(so)
        self.billing[C] = _cf()
        self._sync(C)
        self._dni(so)
        self._sync(B)
        self._dni(so)

    def _tardio(self, orden):
        """El envio se completa cuando las dos ordenes ya estan; B se importo con una version anterior."""
        self._sync(A)
        self._sync(B + 100)     # otra compra con el DNI: el contacto ya existe
        self.billing[C] = {}
        self.pack_de = {B: B + 5000, C: B + 5000}
        self.sin_items = True
        self._importar(B)
        self._importar(C)
        self.assertFalse(self._orden(B).sale_order)
        self._olvidar(B)
        self.sin_items = False
        for oid in orden:
            self._solo_envio(oid)
        self._dni(self._orden(B).sale_order)

    def test_7_orden_anterior_en_el_pack(self):
        self.billing[B + 100] = _cf()
        self._tardio((C, B))

    def test_8_orden_anterior_en_el_pack_al_reves(self):
        self.billing[B + 100] = _cf()
        self._tardio((B, C))

    # -- dos documentos distintos ------------------------------------------------------------------
    def _avisos(self, so):
        return so.message_ids.filtered(lambda m: 'documentos de facturaci' in (m.body or ''))

    def _contradictorio(self, orden, dato_b, dato_c, esperado):
        self._sync(A)
        self.billing.update({B: dato_b, C: dato_c})
        so = self._pack_doble(orden)
        for oid in (orden[0], orden[1], B, C, C, B):
            self._sync(oid)
            self._solo_envio(oid)
            esperado(so)
            self.assertIn(CUIT, so.meli_billing_conflict)
            self.assertIn(DNI, so.meli_billing_conflict)
        self.assertEqual(len(self._avisos(so)), 1, "un solo aviso aunque se repita")
        self.assertIn(so, self.env['sale.order'].search([('meli_billing_conflict', '!=', False)]))
        # si despues coinciden, el aviso se va
        self.billing[C] = dato_b
        self._sync(C)
        esperado(so)
        self.assertFalse(so.meli_billing_conflict)

    def test_9_contradictorio_dni_cuit(self):
        self._contradictorio((B, C), _cf(), _ri(), self._dni)

    def test_a_contradictorio_dni_cuit_al_reves(self):
        self._contradictorio((C, B), _cf(), _ri(), self._dni)

    def test_b_contradictorio_cuit_dni(self):
        self._contradictorio((B, C), _ri(), _cf(), self._cuit)

    def test_c_contradictorio_cuit_dni_al_reves(self):
        self._contradictorio((C, B), _ri(), _cf(), self._cuit)

    def test_d_contradictorio_ya_facturado_no_se_mueve(self):
        self._sync(A)
        so = self._pack_doble()
        inv = self._factura(so)
        self.billing[B] = _ri()
        self._sync(B)
        self._dni(so)
        self.assertTrue(so.meli_billing_conflict)
        self._es(inv.partner_id, DNI, self.cf, 'B')

    def test_e_la_orden_cancelada_no_define_el_receptor(self):
        self._sync(A)
        self.billing.update({B: _cf(), C: _ri()})
        so = self._pack_doble()
        self._dni(so)
        self._orden(B).status = 'cancelled'
        self._sync(C)
        self._cuit(so)
        self.assertFalse(so.meli_billing_conflict)
        # si es la unica que trae documento, sigue valiendo
        self._orden(C).write({'billing_doc_number': False})
        self.billing[C] = {}
        self._sync(C)
        self._dni(so)


@tagged('post_install', '-at_install', 'meli', 'meli_receptor_venta')
class TestReceptorNotaDeOtraFactura(_Receptor):
    """3. Solo libera la venta la nota de credito de SU factura."""

    def _dos_facturas(self):
        self.billing[B] = _ri()
        sa, sb = self._sync(A), self._sync(B)
        a, b = self._factura(sa), self._factura(sb)
        self.assertEqual((a.commercial_partner_id, a.amount_total), (b.commercial_partner_id, b.amount_total))
        return sa, sb, a, b

    def _cobrar(self, inv):
        self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=inv.ids).create({})._create_payments()

    def _aplicar(self, nc, inv):
        line = nc.line_ids.filtered(lambda l: l.account_id.account_type == 'asset_receivable' and not l.reconciled)
        inv.js_assign_outstanding_line(line.ensure_one().id)

    def _liberadas(self, *pares):
        return tuple(so._meli_invoice_fully_credited(inv) for so, inv in pares)

    def _suelta(self, inv, importe, venta=None):
        """Nota cargada aparte, sin factura de origen."""
        linea = {'name': 'Nota', 'quantity': 1, 'price_unit': importe, 'tax_ids': [(5, 0, 0)],
                 'account_id': inv.invoice_line_ids[:1].account_id.id}
        if venta:
            linea['sale_line_ids'] = [(6, 0, venta.order_line[:1].ids)]
        nc = self.env['account.move'].create({
            'move_type': 'out_refund', 'partner_id': inv.partner_id.id, 'journal_id': inv.journal_id.id,
            'invoice_date': inv.invoice_date, 'invoice_line_ids': [(0, 0, linea)]})
        nc.action_post()
        self.assertFalse(nc.reversed_entry_id)
        return nc

    def _toma_dni(self, oid, so, si):
        ficha = so.partner_invoice_id
        self.billing[oid] = _cf()
        self._sync(oid)
        if si:
            self._dni(so)
        else:
            self.assertEqual(so.partner_invoice_id, ficha)
            self._cuit(so)

    def test_1_saldo_de_la_nota_de_otra_factura(self):
        sa, sb, a, b = self._dos_facturas()
        self._cobrar(a)
        nc = a._reverse_moves([{'invoice_date': a.invoice_date}])
        nc.action_post()
        self.assertEqual(nc.reversed_entry_id, a)
        self._aplicar(nc, b)
        self.assertEqual((b.amount_residual, nc.amount_residual), (0, 0))
        self.assertEqual(self._liberadas((sa, a), (sb, b)), (True, False))
        self._toma_dni(B, sb, False)
        self._toma_dni(A, sa, True)
        # la nota de la propia factura si la libera
        b._reverse_moves([{'invoice_date': b.invoice_date}]).action_post()
        self._toma_dni(B, sb, True)

    def test_2_mitad_propia_y_mitad_de_otra(self):
        sa, sb, a, b = self._dos_facturas()
        self._cobrar(a)
        nc = a._reverse_moves([{'invoice_date': a.invoice_date}])
        nc.action_post()
        self._nc(b, 0.5)
        self.assertEqual(b.amount_residual, b.amount_total / 2)
        self._aplicar(nc, b)
        self.assertEqual(b.amount_residual, 0)
        self.assertEqual(self._liberadas((sa, a), (sb, b)), (True, False))
        self._toma_dni(B, sb, False)

    def test_3_nota_suelta_repartida(self):
        """Una nota sin origen aplicada a dos facturas: cuenta en cada una por lo aplicado."""
        sa, sb, a, b = self._dos_facturas()
        nc = self._suelta(a, a.amount_total * 1.5)
        self._aplicar(nc, a)
        self._aplicar(nc, b)
        self.assertEqual((a.amount_residual, b.amount_residual), (0, b.amount_total / 2))
        self.assertEqual(self._liberadas((sa, a), (sb, b)), (True, False))
        self._toma_dni(B, sb, False)
        self._toma_dni(A, sa, True)

    def test_4_nota_hecha_desde_otra_venta(self):
        """Sin factura de origen, pero hecha desde la venta A: aplicada a B, solo cancela saldo."""
        sa, sb, a, b = self._dos_facturas()
        nc = self._suelta(a, a.amount_total, venta=sa)
        self._aplicar(nc, b)
        self.assertEqual(b.amount_residual, 0)
        self.assertEqual(self._liberadas((sb, b)), (False,))
        self._toma_dni(B, sb, False)

    def test_5_nota_hecha_desde_la_propia_venta(self):
        sa, sb, a, b = self._dos_facturas()
        nc = self._suelta(b, b.amount_total, venta=sb)
        self._aplicar(nc, b)
        self.assertEqual(self._liberadas((sa, a), (sb, b)), (False, True))
        self._toma_dni(B, sb, True)

    def test_6_la_nota_propia_libera_en_las_dos(self):
        sa, sb, a, b = self._dos_facturas()
        for inv in (a, b):
            self._nota_credito(inv)
        self.assertEqual(self._liberadas((sa, a), (sb, b)), (True, True))
        self._toma_dni(A, sa, True)
        self._toma_dni(B, sb, True)
