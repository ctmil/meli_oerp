# -*- coding: utf-8 -*-
# 26.672 — la cancelación de una venta ML NO cancela sus devoluciones pendientes.
#
# El core (sale_stock/models/sale_order.py::_action_cancel) cancela TODOS los albaranes de la
# venta que no estén 'done': `self.picking_ids.filtered(lambda p: p.state != 'done').action_cancel()`.
# Entre ellos están las DEVOLUCIONES de salidas ya hechas (mismo sale_id). Una devolución creada
# sin validar (modo «Crear sin validar», o de pasadas anteriores) moría en el mismo segundo — y como
# una devolución CANCELADA cuenta como decisión tomada (no se regenera), el reingreso real de la
# mercadería no quedaba para registrar en ningún lado.
#
# Sólo con el contexto `meli_keep_pending_returns` (lo pasa sale.order._meli_action_cancel): se
# excluyen los albaranes cuyos movimientos son devolución (origin_returned_move_id). El resto (la
# salida pendiente, la preparación) se cancela como siempre: el pedido cancelado no se despacha.
# Cancelar la venta a mano desde Odoo no cambia.
import logging

from odoo import models

_logger = logging.getLogger(__name__)


class StockPicking(models.Model):
    _inherit = "stock.picking"

    def _meli_is_pending_return(self):
        self.ensure_one()
        return self.state not in ("done", "cancel") and any(
            m.origin_returned_move_id for m in self.move_ids)

    def action_cancel(self):
        if self.env.context.get("meli_keep_pending_returns"):
            keep = self.filtered(lambda p: p._meli_is_pending_return())
            if keep:
                _logger.info("meli_keep_pending_returns: no se cancelan las devoluciones %s "
                             "(quedan para revisión)", ", ".join(keep.mapped("name")))
                rest = self - keep
                if not rest:
                    return True
                return super(StockPicking, rest).action_cancel()
        return super().action_cancel()
