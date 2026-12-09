# -*- coding: utf-8 -*-
"""26.641 (un cliente, staging 9-dic-2026): la query de candidatos de _gc_meli_notifications no
terminaba (backend cortado a los 66 s) con más de 150.000 notificaciones y un resource repetido 22.308 veces:
el NOT EXISTS correlacionado por resource era cuadrático. La nueva forma excluye contra el conjunto
de resources "vivos" calculado una sola vez (anti-join por hash).

Este test fija la EQUIVALENCIA: sobre los casos borde, la condición nueva elige exactamente los
mismos ids que la vieja (incluido resource NULL, FAILED orders_v2 reintentable/agotado/attempts NULL,
state NULL, hermana viva reciente). Banco de rendimiento (más de 150.000 filas): vieja 58 s, nueva 0,1 s.
Sin red. Correr:
  odoo-bin ... -u meli_oerp --test-enable --test-tags meli_26641 --stop-after-init
"""
from datetime import timedelta

from odoo import fields
from odoo.tests import TransactionCase, tagged

PFX = 'test26641-'

# Condición ANTERIOR a 26.641 (referencia de equivalencia; no usar en producción: es cuadrática).
_GC_WHERE_OLD = """
    n.state IN ('SUCCESS', 'FAILED')
    AND COALESCE(n.received, n.create_date) < %(limit_dt)s
    AND COALESCE(n.write_date, n.create_date) < %(recent_dt)s
    AND NOT (n.state = 'FAILED' AND n.topic = 'orders_v2'
             AND COALESCE(n.attempts, 0) < %(max_attempts)s)
    AND NOT EXISTS (
        SELECT 1 FROM mercadolibre_notification s
         WHERE s.resource = n.resource AND s.id <> n.id
           AND (s.state IN ('RECEIVED', 'PROCESSING')
                OR (s.state = 'FAILED' AND s.topic = 'orders_v2'
                    AND COALESCE(s.attempts, 0) < %(max_attempts)s)))
"""


@tagged('post_install', '-at_install', 'meli', 'meli_26641')
class TestGcQueryLineal(TransactionCase):

    def _ins(self, name, topic, resource, state, attempts, age_days=200, write_hours=None):
        now = fields.Datetime.now()
        old = now - timedelta(days=age_days)
        wd = now - timedelta(hours=write_hours) if write_hours is not None else old
        self.env.cr.execute(
            """INSERT INTO mercadolibre_notification
                 (notification_id, topic, resource, state, attempts, received, create_date, write_date, create_uid, write_uid)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 1, 1) RETURNING id""",
            (PFX + name, topic, resource, state, attempts, old, old, wd))
        return self.env.cr.fetchone()[0]

    def _select(self, where, params):
        self.env.cr.execute(
            "SELECT n.id FROM mercadolibre_notification n WHERE n.notification_id LIKE %(pfx)s AND "  # pylint: disable=sql-injection
            + where, dict(params, pfx=PFX + '%'))
        return {r[0] for r in self.env.cr.fetchall()}

    def test_misma_seleccion_que_la_query_anterior(self):
        Noti = self.env['mercadolibre.notification']
        r = lambda x: '/x/' + PFX + x  # noqa: E731
        i = {}
        i['viva_null'] = self._ins('viva_null', 'orders_v2', None, 'RECEIVED', 0)
        i['ok_null'] = self._ins('ok_null', 'orders_v2', None, 'SUCCESS', 0)
        i['fail_agotada'] = self._ins('fail_agotada', 'orders_v2', r('e3'), 'FAILED', Noti._GC_ORDER_MAX_ATTEMPTS)
        i['ok_hermana_agotada'] = self._ins('ok_hermana_agotada', 'orders_v2', r('e3'), 'SUCCESS', 1)
        i['fail_attempts_null'] = self._ins('fail_attempts_null', 'orders_v2', r('e5'), 'FAILED', None)
        i['ok_hermana_reintentable'] = self._ins('ok_hermana_reintentable', 'orders_v2', r('e5'), 'SUCCESS', 1)
        i['fail_items'] = self._ins('fail_items', 'items', r('e7'), 'FAILED', 0)
        i['ok_items'] = self._ins('ok_items', 'items', r('e7'), 'SUCCESS', 0)
        i['fail_reintentable_sola'] = self._ins('fail_reintentable_sola', 'orders_v2', r('e9'), 'FAILED',
                                                Noti._GC_ORDER_MAX_ATTEMPTS - 1)
        i['state_null'] = self._ins('state_null', 'orders_v2', r('e10'), None, 0)
        i['ok_hermana_state_null'] = self._ins('ok_hermana_state_null', 'orders_v2', r('e10'), 'SUCCESS', 0)
        i['ok_hermana_processing'] = self._ins('ok_hermana_processing', 'items', r('e12'), 'SUCCESS', 0)
        i['processing_reciente'] = self._ins('processing_reciente', 'items', r('e12'), 'PROCESSING', 0,
                                             age_days=1, write_hours=1)
        i['ok_tocada_hoy'] = self._ins('ok_tocada_hoy', 'items', r('e14'), 'SUCCESS', 0, write_hours=2)
        # grupo grande del mismo resource sin hermana viva (forma de los internal jobs del caso real)
        grupo = {self._ins('job%s' % k, 'internal_job', 'meli_update_remote_stock #0/0 ' + PFX, 'SUCCESS', 1)
                 for k in range(300)}
        now = fields.Datetime.now()
        params = {
            'limit_dt': now - timedelta(days=90),
            'recent_dt': now - timedelta(hours=Noti._GC_RECENT_HOURS),
            'max_attempts': Noti._GC_ORDER_MAX_ATTEMPTS,
        }
        vieja = self._select(_GC_WHERE_OLD, params)
        nueva = self._select(Noti._GC_WHERE, params)
        self.assertEqual(nueva, vieja)
        esperada = {i[k] for k in ('ok_null', 'fail_agotada', 'ok_hermana_agotada', 'fail_items', 'ok_items',
                                   'ok_hermana_state_null')} | grupo
        self.assertEqual(nueva, esperada)
