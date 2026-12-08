# -*- coding: utf-8 -*-
# [26.628, un cliente] Envoltorio del instrumento solo-envio (ver seller_cost_only.py).
from odoo import models

from . import seller_cost_only as _sco


class MercadolibreOrdersSellerCostOnly(models.Model):
    _inherit = "mercadolibre.orders"

    def meli_resync_seller_cost_only(self, dry_run=True, commit=False, meli=None, config=None,
                                     seller_id=None, fetched=None):
        """Re-baja SOLO /shipments/{id} + /costs y propaga el seller cost a orden, envio, venta y
        coste de la linea de envio. No toca cobros, facturas ni estado. dry_run=True por defecto:
        devuelve before/after por orden sin escribir. Ver seller_cost_only.sco_run."""
        return _sco.sco_run(self, dry_run=dry_run, commit=commit, meli=meli, config=config,
                            seller_id=seller_id, fetched=fetched)
