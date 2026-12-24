# -*- coding: utf-8 -*-
"""26.747 — ML apagó el multiget: `GET /items?ids=` responde 410 Gone con una página HTML (24-dic-2026).

`_meli_items_is_deprecated` sólo conocía el 403 ResourceDeprecated. Con el 410 las publicaciones se leían
igual (de a una), pero el multiget no se apagaba: un pedido perdido y un WARNING por cada lote de 20.
  1. str (cliente sin SDK: el HTML crudo) y 2. dict (cliente SDK, hoy apagado por versions.py: status 410) => deprecado, un solo intento;
  3. 502/503 en HTML, un 404, o un id/título con «410» NO son deprecado: el lote siguiente vuelve a intentar;
  4. casos del detector;
  5. lo mismo pasando por el cliente real (sin SDK), con la respuesta HTTP simulada.
Sin red.
"""
from unittest.mock import patch

import requests

from odoo.tests import TransactionCase, tagged

from odoo.addons.meli_oerp.models import meli_util as mu


def _nginx(title):
    return ('<html>\r\n<head><title>%s</title></head>\r\n<body>\r\n<center><h1>%s</h1></center>\r\n'
            '<hr><center>nginx</center>\r\n</body>\r\n</html>\r\n' % (title, title))


GONE_HTML = _nginx('410 Gone')
GONE_DICT = {'error': 'get error', 'status': 410, 'cause': 'Gone', 'message': GONE_HTML}
LOGGER = 'odoo.addons.meli_oerp.models.meli_util'


class _Resp(object):
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


class _FakeMeli(object):
    access_token = 'TOKEN-26747'

    def __init__(self, items, multiget_answer):
        self.items = items
        self.multiget_answer = multiget_answer
        self.multigets = 0
        self.singles = []

    def get(self, path, params=None, *a, **k):
        if path == '/items':
            self.multigets += 1
            return _Resp(self.multiget_answer)
        mid = path.rsplit('/', 1)[-1]
        self.singles.append(mid)
        return _Resp(dict(self.items[mid]))


def _items(n):
    ids = ['MLA4100000%02d' % i for i in range(n)]
    return {i: {'id': i, 'status': 'active', 'title': 'Repuesto 410 Gone'} for i in ids}


def _http(status, body, content_type):
    resp = requests.Response()
    resp.status_code = status
    resp._content = body.encode('utf-8')
    resp.headers['Content-Type'] = content_type
    resp.encoding = 'utf-8'
    return resp


@tagged('post_install', '-at_install', 'meli', 'meli_26747')
class TestItemsGet410(TransactionCase):

    def setUp(self):
        super().setUp()
        previo = mu._MELI_ITEMS_MULTIGET_STATE['off_until']
        self.addCleanup(mu._MELI_ITEMS_MULTIGET_STATE.__setitem__, 'off_until', previo)
        mu._MELI_ITEMS_MULTIGET_STATE['off_until'] = 0.0
        sleep = patch.object(mu._meli_time, 'sleep', lambda *a: None)
        sleep.start()
        self.addCleanup(sleep.stop)

    def _leer(self, answer, n=45):
        items = _items(n)
        fake = _FakeMeli(items, answer)
        with self.assertLogs(LOGGER, level='WARNING') as logs:
            res = self.env['meli.util'].meli_items_get(fake, list(items))
        self.assertEqual([r['code'] for r in res], [200] * n)
        self.assertEqual([r['body']['id'] for r in res], list(items), "se lee todo, en el orden pedido")
        self.assertEqual(fake.singles, list(items))
        return fake, logs.output

    def _apaga(self, answer):
        fake, logs = self._leer(answer)
        self.assertEqual(fake.multigets, 1, "tras el primer 410 no se insiste con el multiget")
        self.assertEqual(len(logs), 1, "un solo aviso, no uno por lote")
        self.assertFalse(mu.meli_items_multiget_available())
        otro = _FakeMeli(_items(3), answer)
        self.env['meli.util'].meli_items_get(otro, list(otro.items))
        self.assertEqual(otro.multigets, 0, "la corrida siguiente del proceso va directo de a una")

    def test_1_html_410_del_cliente_sin_sdk(self):
        self._apaga(GONE_HTML)

    def test_2_dict_410_del_cliente_sdk(self):
        self._apaga(dict(GONE_DICT))

    def test_3_lo_transitorio_no_apaga_el_multiget(self):
        for answer in (_nginx('502 Bad Gateway'), _nginx('503 Service Temporarily Unavailable'),
                       {'error': 'get error', 'status': 502, 'cause': 'Bad Gateway',
                        'message': _nginx('502 Bad Gateway')}):
            fake, dummy = self._leer(answer)
            self.assertEqual(fake.multigets, 3, "45 publicaciones = 3 lotes, los 3 se intentan")
            self.assertTrue(mu.meli_items_multiget_available())

    def test_4_que_es_deprecado(self):
        dep = mu._meli_items_is_deprecated
        for data in (GONE_HTML, GONE_HTML.upper(), GONE_DICT, {'status': '410'},
                     {'error': 'ResourceDeprecated', 'status': 403}):
            self.assertTrue(dep(data), data)
        for data in (None, '', [], {}, 410, 'MLA410 Gone', '410 Gone', _nginx('502 Bad Gateway'),
                     _nginx('502 Bad Gateway').replace('nginx', 'ref MLA410 gone'),
                     {'error': 'not_found', 'status': 404, 'message': 'Item MLA410 not found'},
                     {'error': 'get error', 'status': None, 'message': None},
                     {'id': 'MLA410', 'title': 'Repuesto 410 Gone', 'status': 'active'}):
            self.assertFalse(dep(data), data)

    def test_5_cliente_sin_sdk_real(self):
        meli = mu.MeliApiNoSDK(mu.configuration_nosdk)
        meli.access_token = 'TOKEN-26747'
        pedidos = []

        def _get(url, **kw):
            pedidos.append(url)
            if '/items?' in url:
                return _http(410, GONE_HTML, 'text/html')
            return _http(200, '{"id": "%s", "status": "active"}' % url.rsplit('/', 1)[-1], 'application/json')

        ids = list(_items(25))
        with patch.object(meli._session, 'get', _get), self.assertLogs(LOGGER, level='WARNING'):
            res = self.env['meli.util'].meli_items_get(meli, ids)
        self.assertEqual([r['body'].get('id') for r in res], ids)
        self.assertEqual(len([u for u in pedidos if '/items?' in u]), 1)
