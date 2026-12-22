# -*- coding: utf-8 -*-
"""26.672 — Seguimiento de una cancelación de ML con mercadería y/o factura de por medio.

1. El cartel mira el vínculo de la ENTRADA (`returned_move_ids` de la salida) y da la acción
   concreta según el estado real de la devolución: falta / existe sin validar / parcial / hecha / anulada.
2. El cartel y el indicador `meli_cancel_followup` (stored + filtro) siguen mientras quede saldo
   logístico o contable, AUNQUE la venta ya esté cancelada en Odoo.
3. ML cancelada + venta no cancelable (factura publicada): se frenan las salidas NO hechas y se
   liberan sus reservas; las devoluciones y lo ya hecho no se tocan.

Agnóstico de serie (16.0–20.0): cantidad hecha `quantity_done` (16) | `quantity` (17+); producto
almacenable `type='product'` (16/17) | `is_storable` (18+); NC `reversal_move_id` (16/17) | `reversal_move_ids` (18+).
"""
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tests.common import TransactionCase


def _set_done_qty(move, qty):
    if 'quantity_done' in move._fields:
        move.quantity_done = qty
    else:
        move.quantity = qty


@tagged('post_install', '-at_install', 'meli_26672')
class TestMeliCancelSeguimiento(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        vals = {'name': 'Producto prueba 26672', 'list_price': 10.0}
        if 'is_storable' in env['product.product']._fields:
            vals.update(type='consu', is_storable=True)
        else:
            vals.update(type='product')
        vals['invoice_policy'] = 'order'
        cls.product = env['product.product'].create(vals)
        cls.warehouse = env['stock.warehouse'].search([('company_id', '=', env.company.id)], limit=1)
        cls.stock_loc = cls.warehouse.lot_stock_id
        env['stock.quant']._update_available_quantity(cls.product, cls.stock_loc, 50.0)
        cls.partner = env['res.partner'].create({'name': 'Comprador de prueba 26672'})
        ICP = env['ir.config_parameter'].sudo()
        (getattr(ICP, 'set_param', None) or ICP.set_str)('meli_oerp.cancel_return_full', '')
        cls._ensure_min_accounting()
        if 'mercadolibre_return_mode' in env.company._fields:
            env.company.mercadolibre_return_mode = 'draft'

    @classmethod
    def _ensure_min_accounting(cls):
        """Banco sin plan contable (p.ej. 16.0 sin l10n): diario de ventas + cuentas mínimas para
        poder publicar una factura. Si ya hay diario de ventas no toca nada."""
        env = cls.env
        company = env.company
        if env['account.journal'].search([('type', '=', 'sale'), ('company_id', '=', company.id)], limit=1):
            return
        Acc = env['account.account']
        def _acc(code, name, kind, reconcile=False):
            vals = {'code': code, 'name': name, 'account_type': kind, 'reconcile': reconcile}
            if 'company_id' in Acc._fields:
                vals['company_id'] = company.id
            return Acc.create(vals)
        income = _acc('T26672I', 'Ventas prueba 26672', 'income')
        recv = _acc('T26672R', 'Deudores prueba 26672', 'asset_receivable', True)
        env['account.journal'].create({'name': 'Ventas prueba 26672', 'code': 'T672', 'type': 'sale',
                                       'company_id': company.id, 'default_account_id': income.id})
        cls.partner.property_account_receivable_id = recv
        cls.product.property_account_income_id = income

    def _order(self, qty=2.0, done=True):
        so = self.env['sale.order'].create({
            'partner_id': self.partner.id, 'warehouse_id': self.warehouse.id,
            'order_line': [(0, 0, {'product_id': self.product.id, 'product_uom_qty': qty, 'price_unit': 10.0})],
        })
        so.action_confirm()
        out = so.picking_ids.filtered(lambda p: p.picking_type_code == 'outgoing')
        if done:
            out.action_assign()
            for m in out.move_ids:
                _set_done_qty(m, m.product_uom_qty)
            out.button_validate()
            self.assertEqual(out.state, 'done')
        so.write({'meli_order_id': '2000099%06d' % so.id, 'meli_status': 'cancelled',
                  'meli_status_detail': ' | buyer_cancel_express: cancelada (solicitado por: buyer, fecha: 2026-12-14T09:07:37.000-03:00)',
                  'meli_shipment_logistic_type': 'drop_off'})
        return so, out

    def _make_return(self, so):
        so._meli_return_done_pickings()          # modo 'draft': crea la devolución SIN validar
        rets = self.env['stock.move'].search([('origin_returned_move_id', 'in', so.picking_ids.move_ids.ids)]).mapped('picking_id')
        self.assertEqual(len(rets), 1)
        return rets

    def _validate(self, ret, qty=None):
        if ret.state == 'draft':
            ret.action_confirm()
        ret.action_assign()
        for m in ret.move_ids:
            _set_done_qty(m, qty if qty is not None else m.product_uom_qty)
            if 'picked' in m._fields:
                m.picked = True
        ret.with_context(skip_backorder=True, picking_ids_not_to_backorder=ret.ids, skip_immediate=True).button_validate()

    def _banner(self, so):
        so.invalidate_recordset()
        return so.meli_cancel_pending_banner or ''

    def _has_link(self, html, rec):
        return ('action_picking_tree_all/%d"' % rec.id in html) or ('#id=%d&' % rec.id in html)

    def _credit_note(self, inv):
        for f in ('reversal_move_ids', 'reversal_move_id'):
            if f in inv._fields:
                return inv[f]
        return self.env['account.move']

    # 1 -------------------------------------------------------------------
    def test_01_estados_de_la_devolucion_en_el_cartel(self):
        so, out = self._order()
        rep = so._meli_cancel_return_report()
        self.assertEqual([r['state'] for r in rep], ['missing'])
        self.assertIn('Crear la devolución', self._banner(so))

        ret = self._make_return(so)
        rep = so._meli_cancel_return_report()
        self.assertEqual(rep[0]['state'], 'pending', "devolución existente sin validar")
        b = self._banner(so)
        self.assertIn('Completar la devolución ya creada', b)
        self.assertNotIn('Crear la devolución', b, "existe: el cartel NUNCA pide crearla de nuevo")
        self.assertIn(ret.name, b)
        self.assertTrue(self._has_link(b, ret), "link al documento")

        self._validate(ret, qty=1.0)
        rep = so._meli_cancel_return_report()
        self.assertEqual(rep[0]['state'], 'partial')
        self.assertEqual(list(rep[0]['saldo'].values()), [1.0])
        b = self._banner(so)
        self.assertIn('Devolución parcial', b)
        self.assertIn('resta devolver', b)

    def test_02_hecha_y_anulada(self):
        so, out = self._order()
        ret = self._make_return(so)
        self._validate(ret)
        self.assertEqual(so._meli_cancel_return_report()[0]['state'], 'done')
        b = self._banner(so)
        self.assertIn('✓ Devolución hecha', b)
        self.assertNotIn('Crear la devolución', b)

        so2, out2 = self._order()
        ret2 = self._make_return(so2)
        ret2.action_cancel()
        self.assertEqual(so2._meli_cancel_return_report()[0]['state'], 'cancelled')
        b2 = self._banner(so2)
        self.assertIn('ANULADA', b2)
        self.assertNotIn('Crear la devolución', b2, "anulada: no se regenera, se verifica")

    # 2 -------------------------------------------------------------------
    def test_03_cancelada_con_pendientes_sigue_visible_y_filtrable(self):
        so, out = self._order()
        self.assertTrue(so.meli_cancel_followup, "salida hecha sin devolución = pendiente")
        so._meli_action_cancel()
        self.assertEqual(so.state, 'cancel')
        self.assertTrue(so.meli_cancel_followup, "la venta ya cancelada SIGUE con pendiente logístico")
        b = self._banner(so)
        self.assertIn('quedan pendientes', b, "cartel visible con la venta cancelada")
        self.assertNotIn('Cancelar esta orden de venta manualmente', b)
        found = self.env['sale.order'].search([('meli_cancel_followup', '=', True), ('id', '=', so.id)])
        self.assertEqual(found, so, "el filtro incluye canceladas")
        ret = self._make_return(so)
        self.assertTrue(so.meli_cancel_followup, "devolución sin validar sigue pendiente")
        self._validate(ret)
        self.assertFalse(so.meli_cancel_followup)
        self.assertFalse(self._banner(so))
        self.assertFalse(self.env['sale.order'].search([('meli_cancel_followup', '=', True), ('id', '=', so.id)]))

    def test_04_factura_publicada_sin_nc_es_pendiente_contable(self):
        so, out = self._order()
        ret = self._make_return(so)
        self._validate(ret)
        self.assertFalse(any(so._meli_cancel_pending_items()), "logística resuelta y sin factura")
        self.assertTrue(so.meli_cancel_followup, "26.674: queda cancelar la venta, el filtro coincide con el cartel")
        inv = so._create_invoices()
        inv.action_post()
        self.assertTrue(so.meli_cancel_followup, "factura publicada sin NC = pendiente contable")
        self.assertIn(inv.name, self._banner(so))
        so._meli_action_cancel()
        self.assertEqual(so.state, 'cancel')
        self.assertTrue(so.meli_cancel_followup, "cancelada y con la factura sin resolver: sigue pendiente")
        self.assertIn('falta nota de crédito', self._banner(so))
        reversal = self.env['account.move.reversal'].with_context(
            active_model='account.move', active_ids=inv.ids).create({'journal_id': inv.journal_id.id})
        (getattr(reversal, 'refund_moves', None) or reversal.reverse_moves)()
        self.assertTrue(so.meli_cancel_followup, "NC en borrador todavía no regulariza")
        self._credit_note(inv).action_post()
        self.assertFalse(so.meli_cancel_followup, "NC publicada por el total: resuelto")

    def test_05_sin_cancelacion_de_ml_no_hay_seguimiento(self):
        so, out = self._order()
        so.write({'meli_status': 'paid'})
        self.assertFalse(so.meli_cancel_followup)
        self.assertFalse(self._banner(so))

    # 3 -------------------------------------------------------------------
    def test_06_factura_publicada_frena_salidas_no_hechas_y_respeta_devoluciones(self):
        so, out = self._order(qty=3.0, done=False)
        out.action_assign()
        for m in out.move_ids:
            _set_done_qty(m, 1.0)
        out.with_context(skip_backorder=False, skip_immediate=True).button_validate()
        if out.state != 'done':
            # 16.0: el wizard de backorder; se crea el backorder explícitamente
            wiz = self.env['stock.backorder.confirmation'].with_context(
                button_validate_picking_ids=out.ids, default_pick_ids=[(4, out.id)]).create({})
            wiz.process()
        self.assertEqual(out.state, 'done')
        back = so.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel') and p.picking_type_code == 'outgoing')
        self.assertEqual(len(back), 1)
        back.action_assign()
        self.assertTrue(back.move_ids.move_line_ids, "la reserva existe antes")
        rets = self._make_return(so)             # devolución en borrador de lo ya entregado
        inv = so._create_invoices()
        inv.action_post()
        Sale = type(so)
        with patch.object(Sale, '_meli_cancel_invoices', lambda s: None, create=True):
            res = so.meli_cancel_with_detail("cancelada en prueba 26672")
        self.assertFalse(res, "la factura publicada impide cancelar la venta")
        self.assertNotEqual(so.state, 'cancel')
        self.assertEqual(back.state, 'cancel', "la salida NO hecha se frena")
        self.assertFalse(back.move_ids.move_line_ids, "y sus reservas se liberan")
        self.assertEqual(out.state, 'done', "lo ya hecho no se toca")
        self.assertNotEqual(rets.state, 'cancel', "las devoluciones NO se cancelan")
        msgs = so.message_ids.filtered(lambda m: 'FRENARON' in (m.body or ''))
        self.assertEqual(len(msgs), 1)
        so.invalidate_recordset()
        self.assertIn('frenadas', so.meli_cancel_pending_banner)
        with patch.object(Sale, '_meli_cancel_invoices', lambda s: None, create=True):
            so.meli_cancel_with_detail("cancelada en prueba 26672")
        self.assertEqual(len(so.message_ids.filtered(lambda m: 'FRENARON' in (m.body or ''))), 1,
                         "repetir no duplica el aviso ni cancela otra cosa")
        self.assertNotEqual(rets.state, 'cancel')

    # 4 -------------------------------------------------------------------
    def test_07_cancelacion_automatica_no_anula_la_devolucion_sin_validar(self):
        """Modo «Crear sin validar»: la cascada de cancelar la venta ya no anula la devolución
        recién creada (antes moría en el mismo segundo y el reingreso no quedaba para registrar)."""
        ICP = self.env['ir.config_parameter'].sudo()
        (getattr(ICP, 'set_param', None) or ICP.set_str)('meli_oerp.cancel_return_reasons', '*')
        so, out = self._order()
        Sale = type(so)
        with patch.object(Sale, '_meli_cancel_invoices', lambda s: None, create=True):
            res = so.with_context(meli_cancel_ignore_delivered_guard=True).meli_cancel_with_detail(
                "cancelada en prueba 26672")
        self.assertTrue(res)
        self.assertEqual(so.state, 'cancel')
        rets = self.env['stock.move'].search([('origin_returned_move_id', 'in', out.move_ids.ids)]).mapped('picking_id')
        self.assertEqual(len(rets), 1, "se creó la devolución (modo sin validar)")
        self.assertNotIn(rets.state, ('done', 'cancel'), "la devolución sobrevive a la cancelación de la venta")
        self.assertTrue(so.meli_cancel_followup, "queda en seguimiento hasta validarla")
        self.assertIn('Completar la devolución ya creada', self._banner(so))
        # cancelar la venta A MANO desde Odoo no cambia: sin el contexto, el core cancela todo lo no hecho
        so2, out2 = self._order()
        so2._meli_return_done_pickings()
        rets2 = self.env['stock.move'].search([('origin_returned_move_id', 'in', out2.move_ids.ids)]).mapped('picking_id')
        so2.with_context(disable_cancel_warning=True).action_cancel()
        self.assertEqual(rets2.state, 'cancel', "fuera del flujo de ML, la cancelación del core queda igual")
