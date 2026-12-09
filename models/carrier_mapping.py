# -*- coding: utf-8 -*-
from odoo import fields, models, api
from . import versions
import logging

_logger = logging.getLogger(__name__)


class MeliCarrierMapping(models.Model):
    """Tabla de mapeo entre nombres de tracking method de MercadoLibre
    y delivery.carrier existentes en Odoo. Permite reutilizar carriers
    ya dados de alta (ej: desde Producteca u otro conector) sin duplicar."""

    _name = "meli_oerp.carrier.mapping"
    _description = "Mapeo de carriers MercadoLibre"
    _order = "meli_name asc"

    meli_name = fields.Char(
        string="Nombre en MercadoLibre",
        required=True,
        index=True,
        help="Nombre del tracking method tal como llega de MercadoLibre (ej: 'MEL Distribution', 'Andreani Estándar')",
    )
    carrier_id = fields.Many2one(
        "delivery.carrier",
        string="Transportista en Odoo",
        index='btree_not_null',
        domain="[('active', '=', True)]",
        help="Carrier existente en Odoo al que se mapea este nombre de ML. "
             "Si está vacío, se creará uno automáticamente al recibir un envío con este nombre.",
    )
    carrier_active = fields.Boolean(
        related="carrier_id.active",
        string="Carrier activo",
        readonly=True,
    )
    logistic_type = fields.Char(
        string="Tipo logístico",
        help="Tipo logístico de ML asociado (fulfillment, drop_off, cross_docking, etc.)",
    )
    # [26.630] Lo que el conector usa HOY para este nombre. Con carrier_id vacio el envio no
    # queda bloqueado: se resuelve por nombre (de la compania o compartido) y, si no existe, se crea
    # una vez y se reutiliza. Sin mostrarlo la tabla dice "sin asignar" para medios que funcionan.
    # Solo lectura y sin escrituras: no toca el mapeo ni el flujo del envio.
    resolved_carrier_id = fields.Many2one(
        "delivery.carrier",
        string="Transportista en uso",
        compute="_compute_resolved_carrier_id",
        help="Transportista que el conector usa hoy para este nombre: el asignado en el mapeo si es "
             "válido; si no, el que encuentra por nombre (de la empresa o compartido). Vacío = "
             "todavía no llegó ningún envío con este nombre (se creará uno al llegar el primero).",
    )
    resolution = fields.Selection(
        [("mapped", "Asignado"), ("by_name", "Por nombre"), ("pending", "Se crea al primer envío")],
        string="Resolución",
        compute="_compute_resolved_carrier_id",
    )
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        "res.company",
        string="Empresa",
        default=lambda self: self.env.company,
    )

    @api.onchange('carrier_id')
    def _onchange_carrier_id(self):
        if self.carrier_id and not self.carrier_id.active:
            return {
                'warning': {
                    'title': 'Transportista archivado',
                    'message': 'El transportista "%s" está archivado. '
                               'Seleccione uno activo o desarchívelo primero.' % self.carrier_id.name,
                }
            }

    @api.depends("meli_name", "company_id", "carrier_id", "carrier_id.active", "carrier_id.company_id")
    @api.depends_context("company")
    def _compute_resolved_carrier_id(self):
        """Misma resolucion que el envio (shipment.py pasos 1-2), sin crear nada."""
        from .shipment import meli_carrier_by_name, meli_carrier_company_ok
        Carrier = self.env["delivery.carrier"]
        for m in self:
            company = m.company_id or self.env.company
            carrier, how = Carrier, "pending"
            if m.carrier_id and m.carrier_id.active and meli_carrier_company_ok(m.carrier_id, company):
                carrier, how = m.carrier_id, "mapped"
            elif m.meli_name:
                found = meli_carrier_by_name(self.env, m.meli_name, company)
                if found:
                    carrier, how = found, "by_name"
            m.resolved_carrier_id = carrier
            m.resolution = how

    _sql_constraints = [
        (
            "unique_meli_name_company",
            "UNIQUE(meli_name, company_id)",
            "Ya existe un mapeo para este nombre de ML en esta empresa.",
        ),
    ]

    @api.model
    def resolve_carrier(self, meli_name, company=None, product_shipping_id=None):
        """Busca un carrier en Odoo para el nombre de ML dado.

        Returns:
            delivery.carrier recordset (puede estar vacío)
        """
        if not meli_name:
            return self.env["delivery.carrier"]

        company = company or self.env.company
        domain = [
            ("meli_name", "=ilike", meli_name),
            "|",
            ("company_id", "=", company.id),
            ("company_id", "=", False),
        ]
        # [26.348 #caso-K10] primero el mapeo de la compania, despues el compartido; y un mapeo
        # compartido puede apuntar a un transportista de OTRA compania: ese no sirve
        # (Odoo rechaza la venta por compania inconsistente).
        mappings = self.search(domain).sorted(lambda m: 0 if m.company_id == company else 1)
        mapping = mappings[:1]
        for m in mappings:
            carrier = m.carrier_id
            if carrier and carrier.active and (not carrier.company_id or carrier.company_id == company):
                return carrier

        if not mapping:
            # Crear entrada de mapeo vacía para que el usuario la asigne después
            try:
                self.sudo().create({
                    "meli_name": meli_name,
                    "company_id": company.id,
                })
            except Exception:
                pass  # unique constraint — ya existe

        return self.env["delivery.carrier"]
