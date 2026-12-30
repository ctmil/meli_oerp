# -*- coding: utf-8 -*-
# Aviso por correo de la desconexión de MercadoLibre: una vez por desconexión, a la hora, y con datos reales.
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestAvisoDesconexion(TransactionCase):

    def setUp(self):
        super().setUp()
        self.company = self.env.company
        self.company.write({
            'name': 'Empresa Prueba', 'email': 'avisos@example.com', 'mercadolibre_cron_refresh': True,
            'mercadolibre_cron_mail': self.env.ref('meli_oerp.meli_cron_error_mailer').id,
        })
        self.util = self.env['meli.util']

    def _mails(self):
        return self.env['mail.mail'].sudo().search(['|', ('email_to', 'ilike', 'avisos@example.com'), ('recipient_ids.email', '=', 'avisos@example.com')])

    def _call(self, disconnected, **kw):
        return self.util._meli_notify_disconnected(self.company, self.company, disconnected, 'invalid_token', **kw)

    def _hace(self, **kw):
        self.company.meli_disconnected_since = fields.Datetime.now() - timedelta(**kw)

    def test_a_corte_breve_no_avisa(self):
        self._call(True)
        self.assertTrue(self.company.meli_disconnected_since)
        self._hace(minutes=50)
        self._call(True)
        self.assertFalse(self._mails())
        self._call(False)
        self.assertFalse(self.company.meli_disconnected_since)

    def test_b_a_la_hora_avisa_una_sola_vez(self):
        self._hace(minutes=61)
        for _i in range(3):
            self._call(True)
        mail = self._mails()
        self.assertEqual(len(mail), 1)
        self.assertEqual(mail.state, 'outgoing', "va por la cola, sin conectarse al servidor de correo")
        self.assertIn('avisos@example.com', mail.email_from)
        texto = '%s %s' % (mail.subject, mail.body_html)
        self.assertIn('Empresa Prueba', mail.subject)
        self.assertIn('invalid_token', texto)
        for resto in ('${', '{{', 't-out'):
            self.assertNotIn(resto, texto)

    def test_c_se_recupera_y_vuelve_a_caer(self):
        self._hace(hours=2)
        self._call(True)
        self._call(False)
        self.assertFalse(self.company.meli_disconnected_notified)
        self._hace(hours=2)
        self._call(True)
        self.assertEqual(len(self._mails()), 2)

    def test_d_sin_configurar_registra_pero_no_avisa(self):
        self.company.write({'mercadolibre_cron_mail': False})
        self._call(True)
        self.assertTrue(self.company.meli_disconnected_since)
        self._hace(hours=2)
        self._call(True)
        self._call(True, enabled=False)
        self.assertFalse(self.company.meli_disconnected_since)
        self.assertFalse(self._mails())

    def test_f_destinatario_propio(self):
        self.company.write({'mercadolibre_cron_mail': False, 'email': False})
        self._hace(hours=2)
        antes = self.env['mail.mail'].sudo().search([]).ids
        self._call(True, email_to=' uno@example.com, dos@example.com ')
        mail = self.env['mail.mail'].sudo().search([('id', 'not in', antes)])
        self.assertEqual(len(mail), 1)
        self.assertEqual(mail.email_to, 'uno@example.com, dos@example.com')
        self.assertFalse(mail.recipient_ids)
        self.assertTrue(mail.email_from)

    def test_e_error_del_correo_no_rompe_la_llamada(self):
        self._hace(hours=2)
        with patch.object(type(self.env['mail.template']), 'send_mail', side_effect=ValueError('x')):
            self.assertFalse(self._call(True))
        self.company.invalidate_recordset()
        self.assertFalse(self.company.meli_disconnected_notified, "se reintenta en la próxima")
        self._call(True)
        self.assertEqual(len(self._mails()), 1)

    def test_g_correo_de_la_compania_y_sesion_nueva(self):
        self.company.write({'mercadolibre_cron_mail': False, 'meli_disconnect_email': 'avisos@example.com'})
        self._hace(hours=2)
        self._call(True)
        self.assertEqual(len(self._mails()), 1)
        self.company.write({'mercadolibre_access_token': 'APP_USR-nuevo'})
        self.assertFalse(self.company.meli_disconnected_since)
        self.assertFalse(self.company.meli_disconnected_notified)

    def test_h_formulario_a_medio_editar(self):
        virtual = self.env['res.company'].new(origin=self.company)
        self.util._meli_notify_disconnected(virtual, virtual, True, 'invalid_token')
        self.assertTrue(self.company.meli_disconnected_since, "se registra en la compañía guardada")
        nueva = self.env['res.company'].new({'name': 'Nueva'})
        self.assertFalse(self.util._meli_notify_disconnected(nueva, nueva, True, 'x'))

    def test_i_idioma_de_quien_lo_recibe(self):
        self.env['res.lang']._activate_lang('es_MX')
        self.env['res.lang']._activate_lang('fr_FR')
        users = self.env['res.users'].search([('share', '=', False), ('company_ids', 'in', self.company.ids)])
        users.write({'lang': 'es_MX'})
        self.assertEqual(self.util._meli_notify_lang(self.company, 'afuera@example.com'), 'es_MX')
        user = users[:1]
        user.write({'lang': 'fr_FR', 'email': 'Frances@example.com'})
        self.assertEqual(self.util._meli_notify_lang(self.company, 'x@example.com, frances@example.com'), 'fr_FR')
