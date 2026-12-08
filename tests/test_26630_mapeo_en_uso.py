# -*- coding: utf-8 -*-
"""[26.630] El mapeo de transportistas mostraba «sin asignar» medios que funcionaban.

Caso (18.0, sep-2026): 19 medios, 0 asignados en la tabla, y los envios entraban igual: con
carrier_id vacio el conector resuelve el transportista por nombre (de la compania o compartido) y,
si no existe, lo crea una vez y lo reutiliza. El cliente leia la tabla como un bloqueo.
Fix (solo lectura): `resolved_carrier_id` / `resolution` muestran lo que el envio usa hoy, con la
misma resolucion que shipment.py y sin escribir nada.
"""
from odoo.tests import TransactionCase, tagged

from odoo.addons.meli_oerp.models.shipment import meli_carrier_by_name

NAME = 'Envio TMAP'


@tagged('post_install', '-at_install', 'meli_mapeo_en_uso')
class TestMeliMapeoEnUso(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.c1 = cls.env.company
        cls.c2 = cls.env['res.company'].create({'name': 'Cia 2 TMAP', 'currency_id': cls.c1.currency_id.id})
        cls.env.user.write({'company_ids': [(4, cls.c2.id)]})
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=[cls.c1.id, cls.c2.id]))
        cls.M = cls.env['meli_oerp.carrier.mapping']
        cls.Carrier = cls.env['delivery.carrier']

    def _carrier(self, company, name=NAME):
        prod = self.env['product.product'].create({
            'name': 'Prod %s' % name, 'type': 'service', 'company_id': company and company.id or False})
        return self.Carrier.create({'name': name, 'company_id': company and company.id or False,
                                    'product_id': prod.id})

    def test_vacio_sin_carrier_es_pendiente(self):
        self.M.resolve_carrier(NAME, company=self.c1)  # crea la fila vacia, como el envio
        m = self.M.search([('meli_name', '=', NAME), ('company_id', '=', self.c1.id)])
        self.assertTrue(m and not m.carrier_id)
        self.assertFalse(m.resolved_carrier_id)
        self.assertEqual(m.resolution, 'pending')

    def test_vacio_con_carrier_homonimo_muestra_el_que_se_usa(self):
        """Lo que el envio crea en el paso 3 es lo que el siguiente envio encuentra en el paso 2."""
        self.M.resolve_carrier(NAME, company=self.c1)
        m = self.M.search([('meli_name', '=', NAME), ('company_id', '=', self.c1.id)])
        created = self._carrier(self.c1)  # paso 3 del envio
        m.invalidate_recordset()
        self.assertEqual(m.resolved_carrier_id, created)
        self.assertEqual(m.resolution, 'by_name')
        self.assertEqual(meli_carrier_by_name(self.env, NAME, self.c1), m.resolved_carrier_id)
        # sin efectos laterales: el mapeo sigue vacio y no se creo ningun transportista extra
        self.assertFalse(m.carrier_id)
        self.assertEqual(self.Carrier.search_count([('name', '=ilike', NAME)]), 1)

    def test_asignado_manda_y_no_se_pisa(self):
        own = self._carrier(self.c1)
        other = self._carrier(self.c1, 'Otro TMAP')
        m = self.M.create({'meli_name': NAME, 'company_id': self.c1.id, 'carrier_id': other.id})
        self.assertEqual(m.resolved_carrier_id, other)
        self.assertEqual(m.resolution, 'mapped')
        self.assertEqual(m.carrier_id, other)
        self.assertNotEqual(m.resolved_carrier_id, own)

    def test_carrier_de_otra_compania_no_cuenta(self):
        self._carrier(self.c1)
        m = self.M.create({'meli_name': NAME, 'company_id': self.c2.id})
        self.assertFalse(m.resolved_carrier_id)
        self.assertEqual(m.resolution, 'pending')
        shared = self._carrier(False)
        m.invalidate_recordset()
        self.assertEqual(m.resolved_carrier_id, shared)

    def test_asignado_archivado_cae_a_nombre(self):
        mapped = self._carrier(self.c1, 'Archivado TMAP')
        byname = self._carrier(self.c1)
        m = self.M.create({'meli_name': NAME, 'company_id': self.c1.id, 'carrier_id': mapped.id})
        mapped.active = False
        m.invalidate_recordset()
        self.assertEqual(m.resolved_carrier_id, byname)
        self.assertEqual(m.resolution, 'by_name')
