# -*- coding: utf-8 -*-
# 26.674 — «ML: cancelaciones con pendientes» pasa a la misma condición que el cartel.
# Cambiar el método de un campo guardado no recalcula las filas que ya existen: sin esto, el filtro
# seguiría con el valor viejo hasta que cada venta se modificara.
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    env.flush_all()
    cr.execute("SELECT id FROM sale_order WHERE meli_status = 'cancelled' ORDER BY id")
    ids = [r[0] for r in cr.fetchall()]
    changed = {True: [], False: []}
    for i in range(0, len(ids), 500):
        for order in env['sale.order'].browse(ids[i:i + 500]):
            try:
                val = bool(order._meli_cancel_is_pending())
            except Exception as e:
                _logger.error("meli_cancel_followup: no se pudo recalcular la venta %s: %s", order.id, e)
                continue
            if val != order.meli_cancel_followup:
                changed[val].append(order.id)
        env.invalidate_all()
    for val, oids in changed.items():
        if oids:
            cr.execute("UPDATE sale_order SET meli_cancel_followup = %s WHERE id IN %s", (val, tuple(oids)))
    env.invalidate_all()
    _logger.info("meli_cancel_followup recalculado en %s ventas: %s entran, %s salen",
                 len(ids), len(changed[True]), len(changed[False]))
