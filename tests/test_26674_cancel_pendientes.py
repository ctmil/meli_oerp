# -*- coding: utf-8 -*-
"""26.674 — cancelaciones de ML con pendientes: fallas de 26.672 (agnóstico de serie 16.0–20.0).

1  una nota de crédito en borrador SIN número rompía el cartel y la venta no abría.
2  parcial + segunda devolución anulada: el caso salía del filtro con saldo pendiente.
3  cartel y filtro con condiciones distintas: ventas que el cartel pedía cancelar y el filtro omitía.
    Además: el freno que falla avisa, y el cartel no exige permisos que el perfil no tiene.
"""
import glob
import importlib.util
import os
from unittest.mock import patch

from odoo.tests import new_test_user, tagged
from odoo.tools.safe_eval import safe_eval

from . import test_26672_cancel_seguimiento as base


@tagged('post_install', '-at_install', 'meli_26674')
class TestMeliCancelPendientes(base.TestMeliCancelSeguimiento):

    # los tests heredados ya corren en su propia clase
    test_01_estados_de_la_devolucion_en_el_cartel = None
    test_02_hecha_y_anulada = None
    test_03_cancelada_con_pendientes_sigue_visible_y_filtrable = None
    test_04_factura_publicada_sin_nc_es_pendiente_contable = None
    test_05_sin_cancelacion_de_ml_no_hay_seguimiento = None
    test_06_factura_publicada_frena_salidas_no_hechas_y_respeta_devoluciones = None
    test_07_cancelacion_automatica_no_anula_la_devolucion_sin_validar = None

    def _refund(self, inv):
        wiz = self.env['account.move.reversal'].with_context(
            active_model='account.move', active_ids=inv.ids).create({'journal_id': inv.journal_id.id})
        before = self._credit_note(inv)
        (getattr(wiz, 'refund_moves', None) or wiz.reverse_moves)()
        nc = self._credit_note(inv) - before
        nc.invoice_date = inv.invoice_date
        if nc.name and nc.name != '/':
            nc.name = '/'        # el primer borrador del período ya nace numerado en 16/17
        self.env.flush_all()
        # 18+ deja el borrador sin nombre; en 16/17 se llama «/». Los dos casos tienen que andar.
        self.assertIn(nc.name, (False, '', '/'), "borrador sin numerar")
        return nc

    def _returned_order(self, qty=2.0):
        so, out = self._order(qty=qty)
        self._validate(self._make_return(so))
        return so

    def _in_filter(self, so):
        self.env.flush_all()
        return bool(self.env['sale.order'].search([('meli_cancel_followup', '=', True), ('id', '=', so.id)]))

    # A1 ------------------------------------------------------------------
    def test_f01_nc_en_borrador_sin_numero_la_venta_abre_y_lleva_a_la_nota(self):
        so = self._returned_order()
        inv = so._create_invoices()
        inv.action_post()
        nc = self._refund(inv)
        b = self._banner(so)       # antes: TypeError: sequence item 0: expected str instance, bool found
        self.assertIn('Nota de crédito en borrador (ID %d)' % nc.id, b)
        self.assertTrue('action_move_out_refund_type/%d"' % nc.id in b or '#id=%d&' % nc.id in b, "enlace a la nota")
        self.assertIn('no crear otra', b)
        self.assertNotIn('Agregar Nota de', b, "ya existe: no se sugiere crear otra")
        self.assertIn('Regularizado', b)
        self.assertTrue(so.meli_cancel_followup)
        self.assertEqual(len(self._credit_note(inv)), 1)

    def test_f02_nc_parcial_varias_y_borrador_anulado(self):
        so = self._returned_order()
        inv = so._create_invoices()
        inv.action_post()
        total = inv.amount_total
        nc1 = self._refund(inv)
        nc1.invoice_line_ids[:1].quantity = 1.0
        nc1.action_post()
        self.assertLess(nc1.amount_total, total)
        rep = so._meli_cancel_invoice_report()[0]
        self.assertAlmostEqual(rep['resta'], total - nc1.amount_total)
        self.assertIn('falta nota de crédito', self._banner(so))
        nc2, nc3 = self._refund(inv), self._refund(inv)
        b = self._banner(so)
        self.assertIn('(ID %d)' % nc2.id, b)
        self.assertIn('(ID %d)' % nc3.id, b)
        (nc2 | nc3).button_cancel()
        b = self._banner(so)
        self.assertNotIn('en borrador', b, "un borrador anulado no cuenta como nota existente")
        self.assertIn('falta nota de crédito', b)
        self.assertTrue(so.meli_cancel_followup)

    def test_f03_factura_pagada_avisa_el_reintegro(self):
        so = self._returned_order()
        inv = so._create_invoices()
        inv.action_post()
        if self.env['account.journal'].search_count([
                ('type', '=', 'bank'), ('company_id', '=', inv.company_id.id)]):
            self.env['account.payment.register'].with_context(
                active_model='account.move', active_ids=inv.ids).create({})._create_payments()
        else:       # banco sin plan contable: no hay con qué registrar el cobro
            self.env.flush_all()
            self.env.cr.execute("UPDATE account_move SET payment_state = 'paid' WHERE id = %s", (inv.id,))
            self.env.invalidate_all()
        self.assertIn(inv.payment_state, ('paid', 'in_payment'))
        self._refund(inv)
        self.assertIn('comprobar el reintegro', self._banner(so))

    # A2 ------------------------------------------------------------------
    def test_f04_parcial_y_segunda_devolucion_anulada_conserva_el_saldo(self):
        so, out = self._order(qty=3.0)
        so._meli_action_cancel()
        ret = self._make_return(so)
        self._validate(ret, qty=1.0)
        self.assertEqual(list(so._meli_cancel_return_report()[0]['saldo'].values()), [2.0])
        # segunda devolución por lo que falta
        if 'stock.return.picking' in self.env:
            wiz = self.env['stock.return.picking'].with_context(
                active_id=out.id, active_ids=out.ids, active_model='stock.picking').create({})
            if not wiz.product_return_moves and hasattr(wiz, '_onchange_picking_id'):
                wiz._onchange_picking_id()       # 16.0
            wiz.product_return_moves.write({'quantity': 2.0})
            res = (getattr(wiz, 'action_create_returns', None) or wiz.create_returns)()
            ret2 = self.env['stock.picking'].browse(res['res_id'])
        else:                                    # 20.0: sin asistente
            ret2 = out._create_return()
            ret2.action_return_all()
            ret2.move_ids.product_uom_qty = 2.0
            ret2.action_confirm()
        rep = so._meli_cancel_return_report()[0]
        self.assertEqual(rep['state'], 'pending')
        b = self._banner(so)
        self.assertIn(ret2.name, b)
        self.assertIn('Resta devolver', b, "con la segunda abierta el cartel sigue mostrando el saldo")
        self.assertIn('× 2<', b)
        # se anula: anular no acredita el destino de las 2 unidades
        ret2.action_cancel()
        rep = so._meli_cancel_return_report()[0]
        self.assertEqual(rep['state'], 'partial')
        self.assertEqual(list(rep['saldo'].values()), [2.0])
        self.assertTrue(so.meli_cancel_followup)
        self.assertTrue(self._in_filter(so), "sigue en el filtro con 2 pendientes")
        b = self._banner(so)
        self.assertIn('× 2<', b)
        self.assertIn('se anuló', b)

    def test_f05_unica_devolucion_anulada_queda_en_revision(self):
        so, out = self._order()
        so._meli_action_cancel()
        ret = self._make_return(so)
        ret.action_cancel()
        self.assertEqual(so._meli_cancel_return_report()[0]['state'], 'cancelled')
        self.assertTrue(self._in_filter(so))
        self.assertIn('falta acreditar', self._banner(so))

    # A3 ------------------------------------------------------------------
    def test_f06_vigente_sin_otros_pendientes_esta_en_el_filtro(self):
        so = self._returned_order()
        self.assertEqual(so.state, 'sale')
        self.assertIn('Cancelar esta orden de venta manualmente', self._banner(so))
        self.assertTrue(self._in_filter(so), "el cartel pide cancelarla: el filtro la muestra")
        so._meli_action_cancel()
        self.assertFalse(self._in_filter(so))
        self.assertFalse(self._banner(so))

    def test_f07_cartel_y_filtro_siempre_coinciden(self):
        a = self._returned_order()
        b, _o = self._order()
        c, _o = self._order(done=False)
        d = self._returned_order()
        d._meli_action_cancel()
        e, _o = self._order(done=False)
        e._meli_action_cancel()
        f, _o = self._order()
        f.meli_status = 'paid'
        self.env.flush_all()
        for so in a | b | c | d | e | f:
            self.assertEqual(bool(self._banner(so)), so.meli_cancel_followup, so.name)
        self.assertEqual([so.meli_cancel_followup for so in (a, b, c, d, e, f)], [True, True, True, False, False, False])

    def test_f08_la_actualizacion_recalcula_lo_guardado(self):
        so = self._returned_order()
        self.env.flush_all()
        self.env.cr.execute("UPDATE sale_order SET meli_cancel_followup = false WHERE id = %s", (so.id,))
        self.env.invalidate_all()
        path = glob.glob(os.path.join(os.path.dirname(__file__), '..', 'migrations', '*.26.674', 'post-migrate.py'))[0]
        spec = importlib.util.spec_from_file_location('mig_26674', path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.migrate(self.env.cr, '26.673')
        self.assertTrue(so.meli_cancel_followup)

    # freno ---------------------------------------------------------------
    def test_f09_freno_que_falla_avisa_y_se_ve_en_el_cartel(self):
        so, out = self._order(done=False)
        self.assertIn('NO despachar', self._banner(so))
        Picking = type(self.env['stock.picking'])
        with patch.object(Picking, 'action_cancel', side_effect=Exception('bloqueo de prueba')):
            so._meli_cancel_stop_open_pickings('cancelada')
            so._meli_cancel_stop_open_pickings('cancelada')
        self.assertNotEqual(out.state, 'cancel')
        acts = so.activity_ids.filtered(lambda a: 'NO despachar' in (a.summary or ''))
        self.assertEqual(len(acts), 1, "una sola tarea aunque se reintente")
        self.assertIn(out.name, acts.note)
        so._meli_cancel_stop_open_pickings('cancelada')
        self.assertEqual(out.state, 'cancel')
        self.assertFalse(so.activity_ids.filtered(lambda a: 'NO despachar' in (a.summary or '')))

    def test_f12_full_entregado_con_la_salida_anulada_muestra_la_contradiccion(self):
        so, out = self._order(done=False)
        out.action_cancel()
        self.assertIn('Salidas no hechas frenadas', self._banner(so))
        ship = self.env['mercadolibre.shipment'].create({'shipping_id': '4800%05d' % so.id, 'status': 'delivered'})
        so.write({'meli_shipment': ship.id, 'meli_shipment_logistic_type': 'fulfillment'})
        with patch.object(type(so), 'is_meli_order_fulfillment', lambda s: True):
            b = self._banner(so)
        self.assertIn('Odoo no descontó esas unidades', b)
        self.assertNotIn('Salidas no hechas frenadas', b)

    def test_f13_orden_cubierta_no_entra_ni_muestra_cartel(self):
        so, out = self._order()
        so.meli_cancel_covered = True
        self.assertFalse(self._in_filter(so))
        self.assertFalse(self._banner(so))

    # perfiles ------------------------------------------------------------
    def test_f10_abre_con_los_permisos_de_ventas_y_de_deposito(self):
        so = self._returned_order()
        inv = so._create_invoices()
        inv.action_post()
        self._refund(inv)
        for login, group in (('ventas26674', 'sales_team.group_sale_salesman_all_leads'), ('deposito26674', 'stock.group_stock_user')):
            user = new_test_user(self.env, login=login, groups='base.group_user,%s' % group)
            self.env.flush_all()
            self.env.invalidate_all()
            self.assertIn('en borrador', so.with_user(user).meli_cancel_pending_banner, login)

    def test_f11_menu_con_todas_incluidas_las_canceladas(self):
        so, _o = self._order()
        so._meli_action_cancel()
        act = self.env.ref('meli_oerp.action_meli_cancel_pending_orders')
        dom = safe_eval(act.domain) + [('meli_cancel_followup', '=', True)]
        self.assertIn(so, self.env['sale.order'].search(dom))
