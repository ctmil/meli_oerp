# -*- coding: utf-8 -*-
"""El «bad query» de Odoo trae la consulta con sus valores: el token de ML no llega al log."""
import logging

from odoo.tests import TransactionCase, tagged

from ..models import meli_secrets

TOKEN = 'APP_USR-' + '1234567890123456-122600-' + 'ab' * 16 + '-987654321'


@tagged('post_install', '-at_install', 'meli_token_log')
class TestTokenEnBadQuery(TransactionCase):

    def _logged(self, *args):
        with self.assertLogs('odoo.sql_db', 'ERROR') as logs:
            logging.getLogger('odoo.sql_db').error(*args)
        return logs.output[0]

    def test_bytes_and_text_are_covered(self):
        query = b"UPDATE \"mercadolibre_account\" SET \"access_token\" = '" + TOKEN.encode() + b"' WHERE id IN (7)"
        for value in (query, query.decode()):
            out = self._logged("bad query: %s\nERROR: %s", value, "could not serialize access due to concurrent update")
            self.assertNotIn(TOKEN, out)
            self.assertIn('***', out)
            self.assertIn('WHERE id IN (7)', out)
            self.assertIn('could not serialize access', out)

    def test_without_token_nothing_changes_and_the_filter_is_not_duplicated(self):
        self.assertIn("SELECT 1 FROM res_partner", self._logged("bad query: %s", "SELECT 1 FROM res_partner"))
        meli_secrets._meli_install_log_filter()
        meli_secrets._meli_install_log_filter()
        filters = [f for f in logging.getLogger('odoo.sql_db').filters if isinstance(f, meli_secrets.MeliSecretLogFilter)]
        self.assertEqual(len(filters), 1)

    def test_a_real_failing_query_does_not_log_the_token(self):
        with self.assertLogs('odoo.sql_db', 'ERROR') as logs, self.assertRaises(Exception), self.env.cr.savepoint():
            self.env.cr.execute("SELECT %s::int", (TOKEN,))
        self.assertNotIn(TOKEN, "\n".join(logs.output))
