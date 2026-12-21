# -*- coding: utf-8 -*-
"""26.670 (PLAN-2026-12-21-meli-pkce-login): el callback /meli_login decía «CONECTADO A MERCADOLIBRE» aunque
Mercado Libre NO hubiera devuelto access_token (p.ej. app con PKCE: 400 «code_verifier is a required
parameter»), y además pisaba con '' el token que tuviera la compañía. Ahora: página de error con el mensaje
de ML (escapado, sin secretos) y los tokens quedan como estaban. Sin red: cliente ML simulado.
"""
from odoo.tests import HttpCase, TransactionCase, tagged

from odoo.addons.meli_oerp.models.meli_util import (
    meli_login_access_token, meli_login_error_text, meli_login_error_html)

ERR_PKCE = {'message': 'code_verifier is a required parameter', 'error': 'invalid_request',
            'status': 400, 'cause': []}


class _Meli:
    def __init__(self, resp, token='APP_USR-OLD-111-abc-777001'):
        self._resp = resp
        self.access_token = token          # authorize() fallido deja el token anterior en la instancia
        self.refresh_token = 'TG-OLD'
        self.redirect_uri = None

    def auth_url(self, redirect_URI=None):
        return 'https://auth.example/authorization?client_id=1&redirect_uri=%s' % (redirect_URI or '')

    def authorize(self, code, redirect_uri=None):
        if 'access_token' in self._resp:
            self.access_token = self._resp['access_token']
            self.refresh_token = self._resp.get('refresh_token', '')
        return self._resp


@tagged('post_install', '-at_install', 'meli', 'meli_26670')
class TestLoginSinTokenHelpers(TransactionCase):

    def test_01_token_de_la_respuesta_no_de_la_instancia(self):
        self.assertEqual(meli_login_access_token(ERR_PKCE), '')
        self.assertEqual(meli_login_access_token({'access_token': ''}), '')
        self.assertEqual(meli_login_access_token(None), '')
        self.assertEqual(meli_login_access_token({'access_token': 'APP_USR-1'}), 'APP_USR-1')

    def test_02_texto_con_el_mensaje_de_ml_y_sin_secretos(self):
        txt = meli_login_error_text(dict(ERR_PKCE, refresh_token='TG-SECRETO', code='TG-CODE'))
        self.assertIn('code_verifier is a required parameter', txt)
        self.assertIn('invalid_request', txt)
        self.assertIn('400', txt)
        self.assertNotIn('TG-SECRETO', txt)
        self.assertNotIn('TG-CODE', txt)
        self.assertTrue(meli_login_error_text(None))

    def test_03_html_escapado_y_no_dice_conectado(self):
        html = meli_login_error_html({'message': '<script>alert(1)</script>'}, retry_url="https://x/?a='b")
        self.assertNotIn('<script>alert', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('CONECTADO A MERCADOLIBRE', html)
        self.assertIn('NO SE PUDO CONECTAR', html)


@tagged('post_install', '-at_install', 'meli', 'meli_26670')
class TestLoginSinTokenCallback(HttpCase):

    def setUp(self):
        super().setUp()
        self.company = self.env.ref('base.main_company')
        self.company.write({'mercadolibre_access_token': 'APP_USR-OLD-111-abc-777001',
                            'mercadolibre_refresh_token': 'TG-OLD',
                            'mercadolibre_redirect_uri': 'https://example.com/meli_login'})

    def _patch(self, meli):
        util = type(self.env['meli.util'])
        orig = util.get_new_instance
        util.get_new_instance = lambda s, *a, **k: meli
        self.addCleanup(setattr, util, 'get_new_instance', orig)

    def _route_base(self):
        """Con meli_oerp_multiple instalado /meli_login sin id va a la 1ª cuenta de la compañía."""
        return 'mercadolibre_connections' in self.company._fields and self.company.mercadolibre_connections

    def test_04_sin_token_pagina_de_error_y_no_pisa_tokens(self):
        if self._route_base():
            self.skipTest("la compañía tiene cuentas de multiple: lo cubre meli_oerp_multiple")
        self._patch(_Meli(ERR_PKCE))
        self.authenticate('admin', 'admin')
        r = self.url_open('/meli_login?code=TG-CODE-1&state=x')
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('CONECTADO A MERCADOLIBRE', r.text)
        self.assertIn('code_verifier is a required parameter', r.text)
        self.assertNotIn('TG-CODE-1', r.text)
        self.company.invalidate_recordset()
        self.assertEqual(self.company.mercadolibre_access_token, 'APP_USR-OLD-111-abc-777001')
        self.assertEqual(self.company.mercadolibre_refresh_token, 'TG-OLD')

    def test_05_con_token_sigue_conectando(self):
        if self._route_base():
            self.skipTest("la compañía tiene cuentas de multiple: lo cubre meli_oerp_multiple")
        self._patch(_Meli({'access_token': 'APP_USR-NEW-222-abc-777001', 'refresh_token': 'TG-NEW',
                           'user_id': 777001}))
        self.authenticate('admin', 'admin')
        r = self.url_open('/meli_login?code=TG-CODE-2&state=x')
        self.assertIn('CONECTADO A MERCADOLIBRE', r.text)
        self.company.invalidate_recordset()
        self.assertEqual(self.company.mercadolibre_access_token, 'APP_USR-NEW-222-abc-777001')
