# -*- coding: utf-8 -*-
"""Documento del comprador argentino en Odoo 20.

Hasta la 19 el documento iva en ``vat`` (CUIT o DNI) + ``l10n_latam_identification_type_id``. Desde la 20 ese
campo no existe: ``vat`` acepta sólo CUIT y el resto va en ``additional_identifiers`` (``{'AR_DNI': '…'}``);
``l10n_ar`` deriva de ahí el código y el número que se informan a ARCA. Sin ``l10n_ar`` 20, todo esto es inerte.
"""
from odoo import models

# doc_type de Mercado Libre → clave de identificador («vat» = va en el campo vat)
MELI_AR_DOC_KEYS = {
    'CUIT': 'vat', 'CUIL': 'AR_CUIL', 'DNI': 'AR_DNI', 'CDI': 'AR_CDI', 'LE': 'AR_LE', 'LC': 'AR_LC',
    'PASAPORTE': 'PASSPORT', 'PASSPORT': 'PASSPORT',
}
MELI_AR_RESPONSIBILITY = {
    'IVA RESPONSABLE INSCRIPTO': '1', 'RESPONSABLE INSCRIPTO': '1',
    'IVA SUJETO EXENTO': '4', 'IVA EXENTO': '4', 'EXENTO': '4', 'SUJETO EXENTO': '4',
    'CONSUMIDOR FINAL': '5',
    'RESPONSABLE MONOTRIBUTO': '6', 'MONOTRIBUTO': '6',
}
UNIDENTIFIED = 'AR_SIGD'


class ResPartner(models.Model):
    _inherit = 'res.partner'

    def _meli_ar_identifiers_active(self):
        return ('l10n_ar_afip_id_value' in self._fields and 'additional_identifiers' in self._fields
                and 'l10n_latam_identification_type_id' not in self._fields)

    def _meli_document(self):
        """Documento fiscal del contacto, esté en ``vat`` o en los identificadores. Vacío si no tiene."""
        if not self:
            return ''
        self.ensure_one()
        if self.vat or not self._meli_ar_identifiers_active():
            return self.vat or ''
        ids = self.additional_identifiers or {}
        return next((ids[k] for k in MELI_AR_DOC_KEYS.values() if ids.get(k)), '')

    def _meli_document_domain(self, document):
        if self._meli_ar_identifiers_active():
            return ['|', ('vat', '=', document), ('l10n_ar_afip_id_value', '=', document)]
        return [('vat', '=', document)]

    def _meli_ar_document_key(self, doc_type, document):
        """Dónde va este documento. Sin tipo conocido se deduce del largo, como en las otras versiones."""
        key = MELI_AR_DOC_KEYS.get((doc_type or '').strip().upper())
        if not key:
            digits = ''.join(c for c in str(document or '') if c.isdigit())
            key = {11: 'vat', 8: 'AR_DNI', 7: 'AR_DNI'}.get(len(digits))
        return key

    def _meli_ar_document_vals(self, vals, key):
        """Copia de ``vals`` (con el documento en 'vat') lista para escribir en ``self`` (o crear, si está vacío)."""
        if not key or not vals.get('vat') or not self._meli_ar_identifiers_active():
            return vals
        vals = dict(vals)
        current = {k: v for k, v in ((self.additional_identifiers if self else None) or {}).items()
                   if k != UNIDENTIFIED}
        if key != 'vat':
            current[key] = str(vals.pop('vat'))
        if current or (self and self.additional_identifiers):
            vals['additional_identifiers'] = current
        # sin país, l10n_ar informa el CUIT como documento extranjero
        if not vals.get('country_id') and not (self and self.country_id):
            vals['country_id'] = self.env.ref('base.ar').id
        return vals

    def _meli_ar_arca_document(self):
        """(código, número) del documento PROPIO del contacto; los campos de l10n_ar miran el contacto comercial."""
        if not self or not self._meli_ar_identifiers_active():
            return None
        from odoo.addons.l10n_ar.tools.partner_identifiers import AR_AFIP_CODES, AR_CUIT_AFIP_CODE
        if self.vat:
            return AR_CUIT_AFIP_CODE, self.vat
        ids = self.additional_identifiers or {}
        return next(((AR_AFIP_CODES[k], ids[k]) for k in MELI_AR_DOC_KEYS.values()
                     if ids.get(k) and k in AR_AFIP_CODES), None)
