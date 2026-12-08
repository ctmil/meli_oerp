# -*- coding: utf-8 -*-
"""26.623: sale.order._meli_invoice_journal_for = resolvedor unico del diario de facturacion.
Base (sin meli_oerp_multiple): diario de la config; vacio si la config no lo tiene."""
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install', 'meli_26623_diario_categoria')
class TestMeli26623Resolvedor(TransactionCase):

    def test_resolvedor_existe_y_no_rompe_sin_config(self):
        so = self.env['sale.order'].new({})
        self.assertTrue(hasattr(so, '_meli_invoice_journal_for'))
        self.assertFalse(so._meli_invoice_journal_for(config=None))
        self.assertFalse(so._meli_invoice_journal_for(config=None, full=True))

    def test_config_sin_campo_devuelve_vacio(self):
        so = self.env['sale.order'].new({})
        cfg = self.env['res.partner'].new({'name': 'sin campos de diario'})
        self.assertFalse(so._meli_invoice_journal_for(config=cfg))
