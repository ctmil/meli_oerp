# -*- coding: utf-8 -*-
"""Documento fiscal del comprador en Odoo 20 (Argentina, Chile, Colombia, Brasil, Uruguay, Perú y Ecuador).

Hasta la 19 el documento iba en ``vat`` + ``l10n_latam_identification_type_id``. Desde la 20 ese campo no existe:
``vat`` acepta sólo el número de contribuyente (CUIT, RUT, NIT, CNPJ) y el resto va en ``additional_identifiers``
(``{'AR_DNI': '…'}``); de ahí sale lo que se informa a cada organismo. Hasta la 19 todo esto es inerte.
"""
import json

from odoo import models

# doc_type de Mercado Libre → clave de identificador («vat» = va en el campo vat)
MELI_AR_DOC_KEYS = {
    'CUIT': 'vat', 'CUIL': 'AR_CUIL', 'DNI': 'AR_DNI', 'CDI': 'AR_CDI', 'LE': 'AR_LE', 'LC': 'AR_LC',
    'PASAPORTE': 'PASSPORT', 'PASSPORT': 'PASSPORT',
}
MELI_DOC_KEYS = {
    'AR': MELI_AR_DOC_KEYS,
    # el SII recibe el RUT desde vat, también el de una persona (RUN)
    'CL': {'RUT': 'vat', 'RUN': 'vat', 'PASAPORTE': 'PASSPORT', 'PASSPORT': 'PASSPORT'},
    'CO': {'NIT': 'vat', 'N.I.T.': 'vat', 'RUT': 'vat', 'CC': 'CO_CC', 'C.C.': 'CO_CC', 'CE': 'CO_CE', 'C.E.': 'CO_CE',
           'TI': 'CO_TI', 'RC': 'CO_RC', 'TE': 'CO_TE', 'PEP': 'CO_PEP', 'PPT': 'CO_PPT', 'NIUP': 'CO_NIUP',
           'PASAPORTE': 'PASSPORT', 'PASSPORT': 'PASSPORT', 'PA': 'PASSPORT'},
    'BR': {'CNPJ': 'vat', 'CPF': 'BR_CN'},
    'UY': {'RUT': 'vat', 'RUC': 'vat', 'CI': 'UY_CI', 'C.I.': 'UY_CI', 'DNI': 'UY_DNI', 'NIE': 'UY_NIE',
           'PASAPORTE': 'PASSPORT', 'PASSPORT': 'PASSPORT'},
    'PE': {'RUC': 'vat', 'DNI': 'PE_DNI', 'CE': 'PE_IDCR', 'C.E.': 'PE_IDCR',  # CE: como hasta la 19
           'PASAPORTE': 'PASSPORT', 'PASSPORT': 'PASSPORT'},
    'EC': {'RUC': 'vat', 'CI': 'EC_DNI', 'C.I.': 'EC_DNI', 'CEDULA': 'EC_DNI', 'CÉDULA': 'EC_DNI',
           'PASAPORTE': 'PASSPORT', 'PASSPORT': 'PASSPORT'},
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

    def _meli_identifiers_active(self, country_code=None):
        """Odoo 20 con la localización del país (sin país: alguna de las que manejamos)."""
        if 'additional_identifiers' not in self._fields or 'l10n_latam_identification_type_id' in self._fields:
            return False
        if country_code == 'AR':
            return self._meli_ar_identifiers_active()
        if country_code:
            keys = {k for k in MELI_DOC_KEYS.get(country_code, {}).values() if k not in ('vat', 'PASSPORT')}
            return country_code == 'CL' or bool(keys and keys <= set(self._get_all_additional_identifiers_metadata()))
        return True

    def _meli_document(self):
        """Documento fiscal del contacto, esté en ``vat`` o en los identificadores. Vacío si no tiene."""
        if not self:
            return ''
        self.ensure_one()
        if self.vat or not self._meli_identifiers_active():
            return self.vat or ''
        ids = self.additional_identifiers or {}
        return next((ids[k] for keys in MELI_DOC_KEYS.values() for k in keys.values() if ids.get(k)), '')

    def _meli_format_vat(self, country, document):
        """El número como lo guarda Odoo (76086428-5), para poder compararlo y buscarlo."""
        return self._run_vat_checks(country, document, validation=False)[0] or document

    def _meli_document_domain(self, document):
        if not document or not self._meli_identifiers_active():
            return [('vat', '=', document)]
        document = str(document)
        country = self.env.company.country_id
        domain = [('vat', 'in', list({document, self._meli_format_vat(country, document)}))]
        if country.code == 'AR' and self._meli_ar_identifiers_active():
            return ['|'] + domain + [('l10n_ar_afip_id_value', '=', document)]
        keys = set(MELI_DOC_KEYS.get(country.code, {}).values()) - {'vat'}
        if not keys:
            return domain
        self.env['res.partner'].flush_model(['additional_identifiers'])
        self.env.cr.execute(
            "SELECT id FROM res_partner WHERE additional_identifiers IS NOT NULL AND additional_identifiers @> ANY(%s::jsonb[])",
            ([json.dumps({k: document}) for k in sorted(keys)],))
        return ['|'] + domain + [('id', 'in', [r[0] for r in self.env.cr.fetchall()])]

    def _meli_document_key(self, country_code, doc_type, document):
        """Dónde va este documento. En Argentina, sin tipo conocido se deduce del largo, como en las otras versiones."""
        key = MELI_DOC_KEYS.get(country_code, {}).get((doc_type or '').strip().upper())
        if not key and country_code == 'AR':
            digits = ''.join(c for c in str(document or '') if c.isdigit())
            key = {11: 'vat', 8: 'AR_DNI', 7: 'AR_DNI'}.get(len(digits))
        return key

    def _meli_document_vals(self, vals, key, country=None):
        """Copia de ``vals`` (con el documento en 'vat') lista para escribir en ``self`` (o crear, si está vacío)."""
        if not key or not vals.get('vat') or not self._meli_identifiers_active():
            return vals
        vals = dict(vals)
        current = {k: v for k, v in ((self.additional_identifiers if self else None) or {}).items()
                   if k != UNIDENTIFIED}
        if key != 'vat':
            document = current[key] = str(vals.pop('vat'))
            if self and self.vat == document:
                vals['vat'] = False  # una versión anterior lo dejó en el campo de contribuyente
        if current or (self and self.additional_identifiers):
            vals['additional_identifiers'] = current
        # sin país, la localización informa el número como documento extranjero
        if not vals.get('country_id') and not (self and self.country_id):
            vals['country_id'] = (country or self.env.ref('base.ar')).id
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
