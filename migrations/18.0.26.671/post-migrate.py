# -*- coding: utf-8 -*-
"""[26.671, un cliente] Contactos de ENTREGA de ML ya creados: nombre sin repetir y referencia sin «0,0».

1) Entrega que se llama igual que el perfil de ML (su padre): Odoo guardó «Juan Pérez, Juan Pérez» en el
   nombre completo. Desde 26.671 se muestra «Juan Pérez»; acá se recalcula el nombre guardado (sólo ese
   campo calculado; el nombre del contacto no se toca).
2) Referencia (street2) con el relleno de ML («0,0 Referencia: 0,0 Entre: …»): se deja sólo lo cargado
   («Entre: …»). NO se toca una dirección editada a mano (huella distinta de la última de la
   sincronización); si tenía huella se re-registra, para que la sincronización la siga actualizando.

Sólo contactos type=delivery cuyo padre es un perfil de ML (meli_buyer_id). Idempotente; no llama a ML.
"""
import logging

from odoo import api, SUPERUSER_ID

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    from odoo.addons.meli_oerp.models import address_lock as _a
    env = api.Environment(cr, SUPERUSER_ID, {})
    Partner = env['res.partner'].with_context(active_test=False, tracking_disable=True,
                                              mail_notrack=True)
    cr.execute("""
        SELECT c.id, c.name, p.name, c.street2
          FROM res_partner c
          JOIN res_partner p ON p.id = c.parent_id
         WHERE c.type = 'delivery'
           AND p.meli_buyer_id IS NOT NULL AND p.meli_buyer_id != ''
    """)
    rows = cr.fetchall()
    same = [r[0] for r in rows if r[1] and r[2] and _a._norm_name(r[1]) == _a._norm_name(r[2])]
    if same:
        fname = 'complete_name' if 'complete_name' in Partner._fields and Partner._fields['complete_name'].store \
            else 'display_name'
        recs = Partner.browse(same)
        env.add_to_compute(Partner._fields[fname], recs)
        recs.flush_recordset([fname])
    cleaned = skipped = 0
    for pid, _n, _pn, street2 in rows:
        if not street2:
            continue
        new = _a.clean_address_comment(street2)
        if (new or False) == street2:
            continue
        rec = Partner.browse(pid)
        if rec._meli_address_manually_edited():
            skipped += 1
            continue
        had_hash = bool(rec.meli_address_sync_hash)
        rec.write({'street2': new})
        if had_hash:
            rec._meli_address_mark_synced()
        cleaned += 1
    _logger.info("MELI 26.671: entregas con nombre repetido recalculadas: %d; referencias «0,0» limpiadas: %d "
                 "(editadas a mano, sin tocar: %d)", len(same), cleaned, skipped)
