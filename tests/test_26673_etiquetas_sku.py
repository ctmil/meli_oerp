# -*- coding: utf-8 -*-
"""26.673: qué etiquetas faltan imprimir, SKU del envío y archivo combinado ordenado por SKU. Sin red."""
import io
import itertools
import json
import re
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

from odoo import fields
from odoo.tests import HttpCase, TransactionCase, tagged


class EtiquetasMixin:

    def _product(self, sku):
        return self.env['product.product'].create({'name': 'ESK %s' % sku, 'default_code': sku})

    def _order(self, items):
        """items = [(producto o None, seller_sku, item_id)]"""
        self._seq = getattr(self, '_seq', 0) + 1
        oid = '99%s%05d' % (self.id_base, self._seq)
        order = self.env['mercadolibre.orders'].create({'name': oid, 'order_id': oid, 'status': 'paid'})
        for product, sku, item_id in items:
            self.env['mercadolibre.order_items'].create({
                'order_id': order.id, 'product_id': product and product.id, 'seller_sku': sku or '',
                'order_item_id': item_id, 'order_item_title': item_id, 'quantity': 1})
        return order

    def _ship(self, orders=None, **vals):
        self._seq = getattr(self, '_seq', 0) + 1
        vals.setdefault('shipping_id', '4%s%05d' % (self.id_base, self._seq))
        vals.setdefault('status', 'ready_to_ship')
        vals.setdefault('substatus', 'ready_to_print')
        vals.setdefault('logistic_type', 'cross_docking')
        vals.setdefault('mode', 'me2')
        if orders:
            vals.update({'orders': [(6, 0, orders.ids)], 'order': orders[0].id})
        return self.env['mercadolibre.shipment'].create(vals)


@tagged('post_install', '-at_install', 'meli', 'meli_26673')
class TestEtiquetasSku(EtiquetasMixin, TransactionCase):
    id_base = '2667'

    def test_01_estado_pendiente_impresa_y_lo_que_no_lleva(self):
        now = fields.Datetime.now()
        cases = [
            ('pending', {}),
            ('pending', {'mode': False}),
            ('pending', {'logistic_type': 'self_service'}),
            ('printed', {'substatus': 'printed', 'date_first_printed': now}),
            ('printed', {'substatus': 'in_packing_list', 'date_first_printed': now}),
            ('printed', {'status': 'shipped', 'substatus': False, 'date_first_printed': now}),
            ('waiting', {'substatus': 'buffered'}),
            ('waiting', {'substatus': 'invoice_pending'}),
            ('waiting', {'status': 'pending', 'substatus': False}),
            ('none', {'logistic_type': 'fulfillment'}),
            ('none', {'logistic_type': 'fulfillment', 'substatus': 'printed', 'date_first_printed': now}),
            ('none', {'mode': 'custom'}),
            ('none', {'mode': 'me1'}),
            ('none', {'status': 'cancelled'}),
            ('none', {'status': 'shipped', 'substatus': False}),
            ('none', {'status': 'delivered', 'substatus': False}),
            # la bajó Odoo sola: ML la da por impresa, pero nadie la abrió
            ('pending', {'substatus': 'printed', 'date_first_printed': now, 'meli_label_downloaded_date': now}),
            ('pending', {'substatus': 'in_packing_list', 'meli_label_downloaded_date': now}),
            ('printed', {'substatus': 'printed', 'meli_label_downloaded_date': now, 'meli_label_opened_date': now}),
            ('printed', {'meli_label_opened_date': now}),
            ('printed', {'substatus': 'in_hub', 'date_first_printed': now, 'meli_label_downloaded_date': now}),
        ]
        ships = self.env['mercadolibre.shipment']
        for expected, vals in cases:
            ship = self._ship(**vals)
            ships |= ship
            self.assertEqual(ship.meli_label_state, expected, vals)
        for state in ('none', 'waiting', 'pending', 'printed'):
            found = ships.search([('id', 'in', ships.ids), ('meli_label_state', '=', state)])
            self.assertEqual(found, found.filtered(lambda s: s.meli_label_state == state))
            self.assertEqual(len(found), sum(1 for e, _v in cases if e == state), state)

    def test_02_el_filtro_y_el_campo_dicen_lo_mismo_en_todas_las_combinaciones(self):
        from odoo.addons.meli_oerp.models import shipment_labels as labels
        now = fields.Datetime.now()
        rows, model = [], self.env['mercadolibre.shipment']
        for st, sub, lt, mode, first, down, opened in itertools.product(
                (False, 'pending', 'ready_to_ship', 'shipped', 'cancelled'),
                (False, '', 'ready_to_print', 'printed', 'buffered', 'in_hub'),
                (False, 'fulfillment', 'drop_off'), (False, '', 'me2', 'custom'),
                (False, now), (False, now), (False, now)):
            rows.append({'shipping_id': 'M%05d' % len(rows), 'status': st, 'substatus': sub, 'logistic_type': lt,
                         'mode': mode, 'date_first_printed': first, 'meli_label_downloaded_date': down,
                         'meli_label_opened_date': opened})
        ships = model.with_context(tracking_disable=True).create(rows)
        ships.flush_recordset()
        total = 0
        for state, _label in labels.LABEL_STATES:
            for operator, value in (('=', state), ('in', [state])):
                found = model.search([('id', 'in', ships.ids), ('meli_label_state', operator, value)])
                self.assertEqual(set(found.ids), {s.id for s in ships if s.meli_label_state == state}, state)
            rest = model.search([('id', 'in', ships.ids), ('meli_label_state', '!=', state)])
            self.assertEqual(len(rest) + len(found), len(ships), state)
            total += len(found)
        self.assertEqual(total, len(ships))

    def test_03_sku_del_envio_y_del_carrito(self):
        a, b = self._product('ESK-A'), self._product('ESK-B')
        o1 = self._order([(a, 'PUB-1', 'MLA1')])
        o2 = self._order([(b, 'PUB-2', 'MLA2')])
        o3 = self._order([(a, 'OTRA-PUB', 'MLA3')])
        o4 = self._order([(None, 'SOLO-ML', 'MLA4')])
        o5 = self._order([(None, '', 'MLA5')])
        self.assertEqual(self._ship(o1).meli_sku, 'ESK-A', 'manda el SKU de Odoo')
        self.assertEqual(self._ship(o2 | o1).meli_sku, 'ESK-A, ESK-B', 'carrito: lista ordenada')
        self.assertEqual(self._ship(o1 | o3).meli_sku, 'ESK-A', 'sin repetir')
        self.assertEqual(self._ship(o4).meli_sku, 'SOLO-ML')
        self.assertEqual(self._ship(o1 | o5).meli_sku, 'ESK-A, MLA5', 'sin SKU: no se confunde con los de ESK-A')
        self.assertFalse(self._ship().meli_sku)
        solo = self._ship(o3)
        group = solo.search([('meli_sku', '=', 'ESK-A'), ('id', 'in', solo.ids)])
        self.assertEqual(group, solo)

    def test_04_el_producto_que_llega_despues_actualiza_y_reescribir_lo_mismo_no(self):
        order = self._order([(None, 'PUB-9', 'MLA9')])
        ship = self._ship(order)
        self.assertEqual(ship.meli_sku, 'PUB-9')
        order.order_items.product_id = self._product('ESK-9')
        self.env.flush_all()
        self.assertEqual(ship.meli_sku, 'ESK-9')
        self.env.cr.execute('SELECT ctid::text FROM mercadolibre_shipment WHERE id=%s', (ship.id,))
        ctid = self.env.cr.fetchone()
        order.order_items.write({'seller_sku': 'PUB-9', 'product_id': order.order_items.product_id.id})
        self.env.flush_all()
        self.env.cr.execute('SELECT ctid::text FROM mercadolibre_shipment WHERE id=%s', (ship.id,))
        self.assertEqual(self.env.cr.fetchone(), ctid, 're-importar lo mismo no reescribe el envío')

    def test_05_el_llenado_por_sql_da_lo_mismo_que_el_calculo(self):
        import importlib.util
        import os
        from odoo.modules.module import get_module_path
        a, b = self._product('ESK-ñ'), self._product('ESK-Z')
        ships = (self._ship(self._order([(b, '', 'MLA1')]) | self._order([(a, '', 'MLA2')]))
                 | self._ship(self._order([(None, ' SP ', 'MLA3')])) | self._ship(self._order([(None, '', 'MLA4')]))
                 | self._ship())
        ships.flush_recordset()
        expected = [s.meli_sku for s in ships]
        self.env.cr.execute('UPDATE mercadolibre_shipment SET meli_sku = NULL WHERE id = ANY(%s)', (ships.ids,))
        base = os.path.join(get_module_path('meli_oerp'), 'migrations')
        folder = sorted(d for d in os.listdir(base)
                        if os.path.exists(os.path.join(base, d, 'pre-migrate.py'))
                        and '26.673' in open(os.path.join(base, d, 'pre-migrate.py'), encoding='utf-8').read())[-1]
        spec = importlib.util.spec_from_file_location('mig26673', os.path.join(base, folder, 'pre-migrate.py'))
        mig = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mig)
        mig.migrate(self.env.cr, '1.0')
        mig.migrate(self.env.cr, '1.0')
        ships.invalidate_recordset()
        self.assertEqual([s.meli_sku for s in ships], expected)

    def _print(self, ids, **kw):
        ship_model = type(self.env['mercadolibre.shipment'])
        wizard = self.env['mercadolibre.shipment.print'].create({'include_ready_to_print': True})
        with patch.object(ship_model, 'shipment_print',
                          lambda s, meli=None, config=None, include_ready_to_print=None:
                          {'message': '', 'access_token': 'tok'}):
            wizard.shipment_print_report(shipment_ids=ids, include_ready_to_print=True, **kw)
        links = json.loads(wizard.full_links)
        self.assertEqual(len(links), 1)
        return next(iter(links.values()))

    def test_06_combinado_por_sku_sin_repetidos_ni_envios_que_ml_rechaza(self):
        a, b = self._product('ESK-A'), self._product('ESK-B')
        b1 = self._ship(self._order([(b, '', 'MLB1')]))
        a1 = self._ship(self._order([(a, '', 'MLA1')]))
        b2 = self._ship(self._order([(b, '', 'MLB1')]))
        a2 = self._ship(self._order([(a, '', 'MLA1')]))
        full = self._ship(self._order([(a, '', 'MLA1')]), logistic_type='fulfillment')
        early = self._ship(self._order([(a, '', 'MLA1')]), substatus='buffered')
        link = self._print([b1.id, full.id, a1.id, b2.id, early.id, a2.id, b1.id])
        self.assertEqual(link['record_ids'], [a1.id, a2.id, b1.id, b2.id])
        self.assertIn('ids=%s&' % ','.join(map(str, link['record_ids'])), link['full_link'])

    def test_07_la_descarga_de_odoo_no_la_da_por_impresa(self):
        from odoo.addons.meli_oerp.models import shipment as mod
        ship = self._ship()
        with patch.object(mod, '_meli_label_download', lambda *a, **k: b'%PDF-1.4'), \
                patch.object(mod, 'PDF2IMAGE_AVAILABLE', False):
            ship.write(ship._meli_label_fetch_vals('tok', 'pdf', 'https://x.example/'))
        ship.write({'substatus': 'printed', 'date_first_printed': fields.Datetime.now()})
        self.assertEqual(ship.meli_label_state, 'pending')
        ship.action_meli_label_mark_printed()
        self.assertEqual(ship.meli_label_state, 'printed')
        ship.action_meli_label_unmark_printed()
        self.assertEqual(ship.meli_label_state, 'pending')
        # impresa desde el panel de ML: la descarga posterior no la vuelve a pendiente
        other = self._ship(substatus='printed', date_first_printed=fields.Datetime.now())
        with patch.object(mod, '_meli_label_download', lambda *a, **k: b'%PDF-1.4'), \
                patch.object(mod, 'PDF2IMAGE_AVAILABLE', False):
            other.write(other._meli_label_fetch_vals('tok', 'pdf', 'https://x.example/'))
        self.assertEqual(other.meli_label_state, 'printed')

    def test_08_zpl_se_ordena_por_envio_o_queda_igual(self):
        from odoo.addons.meli_oerp.models import shipment_labels as labels
        data = b'^XA^MCY^XZ\n^XA^FD111^FS^XZ\n^XA^FDdetalle^FS^XZ\n^XA^FD222^FS^XZ\n'
        out = labels.zpl_sort(data, ['222', '111'])
        self.assertLess(out.index(b'222'), out.index(b'111'))
        self.assertLess(out.index(b'111'), out.index(b'detalle'))
        self.assertEqual(sorted(out), sorted(data), 'no pierde ni repite')
        self.assertEqual(labels.zpl_sort(data, ['222', '7770001']), data)
        self.assertEqual(labels.zpl_sort(b'^XA^FD1112^FS^XZ', ['111']), b'^XA^FD1112^FS^XZ')

    def test_09_vistas(self):
        ship = self.env['mercadolibre.shipment']
        arch = ship.get_view(self.env.ref('meli_oerp.meli_shipment_search_view').id, 'search')['arch']
        for name in ('label_pending', 'label_printed', 'group_sku', 'meli_sku'):
            self.assertIn('name="%s"' % name, arch)


@tagged('post_install', '-at_install', 'meli', 'meli_26673')
class TestEtiquetasDescarga(EtiquetasMixin, HttpCase):
    id_base = '2668'

    def _open(self, ships, response_type, status=200):
        calls = []

        class Session:
            def get(self, url, params=None, **kw):
                ids = params['shipment_ids'].split(',')
                calls.append((ids, params['response_type']))
                if status != 200:
                    content = b'{"message": "no"}'
                elif params['response_type'] == 'pdf':
                    content = pdf
                else:
                    buf = io.BytesIO()
                    with zipfile.ZipFile(buf, 'w') as zf:
                        zf.writestr('Control.pdf', b'%PDF-1.4')
                        # ML podría no respetar el orden pedido
                        zf.writestr('Etiqueta de envio.txt', b''.join(
                            b'^XA^FD%s^FS^XZ\n' % i.encode() for i in sorted(ids, reverse=True)))
                    content = buf.getvalue()
                return SimpleNamespace(status_code=status, content=content, headers={
                    'Content-Type': 'application/pdf' if params['response_type'] == 'pdf' else 'application/zip'})

        from odoo.addons.meli_oerp.controllers import token_views
        from odoo.tools.pdf import OdooPdfFileWriter
        writer, out = OdooPdfFileWriter(), io.BytesIO()
        getattr(writer, 'add_blank_page', getattr(writer, 'addBlankPage', None))(width=100, height=150)
        writer.write(out)
        pdf = out.getvalue()
        self.authenticate('admin', 'admin')
        meli = SimpleNamespace(access_token='tok')
        with patch.object(type(self.env['mercadolibre.shipment']), '_meli_label_instance', lambda s: meli), \
                patch.object(token_views, 'meli_instance_url', lambda m, p: 'https://x.example/' + p), \
                patch.object(token_views, 'meli_instance_session', lambda m: Session()):
            resp = self.url_open('/meli/shipment_labels?ids=%s&response_type=%s' % (
                ','.join(map(str, ships.ids)), response_type))
        ships.invalidate_recordset()
        return resp, calls

    def _ships(self, count):
        ships = self.env['mercadolibre.shipment']
        for _i in range(count):
            ships |= self._ship()
        return ships

    def test_10_mas_de_50_en_un_solo_archivo_y_quedan_impresas(self):
        ships = self._ships(60)
        resp, calls = self._open(ships, 'pdf')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual([len(ids) for ids, _t in calls], [50, 10])
        self.assertEqual([i for ids, _t in calls for i in ids], ships.mapped('shipping_id'))
        from odoo.tools.pdf import OdooPdfFileReader
        reader = OdooPdfFileReader(io.BytesIO(resp.content), strict=False)
        self.assertEqual(len(reader.pages) if hasattr(reader, 'pages') else reader.getNumPages(), 2)
        self.assertEqual(set(ships.mapped('meli_label_state')), {'printed'})

    def test_11_zpl_txt_plano_y_en_orden(self):
        ships = self._ships(55)
        resp, calls = self._open(ships, 'zpl_txt')
        self.assertEqual({t for _ids, t in calls}, {'zpl2'})
        self.assertIn('.zpl', resp.headers['Content-Disposition'])
        self.assertEqual([i.decode() for i in re.findall(rb'\^FD(\d+)\^FS', resp.content)], ships.mapped('shipping_id'))

    def test_12_zpl_zip_un_solo_archivo_de_etiquetas(self):
        ships = self._ships(55)
        resp, _calls = self._open(ships, 'zpl2')
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            texts = [zf.read(n) for n in zf.namelist() if n.endswith('.txt')]
        self.assertEqual(len(texts), 1)
        self.assertEqual([i.decode() for i in re.findall(rb'\^FD(\d+)\^FS', texts[0])], ships.mapped('shipping_id'))

    def test_13_si_ml_falla_sigue_pendiente(self):
        ships = self._ships(2)
        resp, _calls = self._open(ships, 'pdf', status=400)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(set(ships.mapped('meli_label_state')), {'pending'})
