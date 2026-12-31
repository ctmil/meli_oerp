# -*- coding: utf-8 -*-
##############################################################################
#
#    OpenERP, Open Source Management Solution
#    Copyright (C) 2004-2009 Tiny SPRL (<http://tiny.be>).
#
#    This program is free software: you can redistribute it and/or modify
#    it under the terms of the GNU Affero General Public License as
#    published by the Free Software Foundation, either version 3 of the
#    License, or (at your option) any later version.
#
#    This program is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU Affero General Public License for more details.
#
#    You should have received a copy of the GNU Affero General Public License
#    along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
##############################################################################

from odoo import fields, models, api
from odoo.tools import html_escape, float_compare
from odoo.tools.misc import formatLang
from odoo.exceptions import UserError
from odoo.tools.translate import _
from markupsafe import Markup
import logging
import re
from .meli_oerp_config import *
from . import cancel_decision as _meli_cd
from .receiver_cost import shipping_missing_in_paid as _meli_shipping_missing_in_paid_pure
from . import address_lock as _meli_addr
from time import monotonic as _mono
from .import_lock import meli_import_guard as _meli_import_guard
from .gtin import meli_item_gtins


def meli_qty_positive(uom, qty):
    """`qty` > 0 con el redondeo de la unidad. 19+ compara con `uom.compare` (sin `rounding` guardado)."""
    if hasattr(uom, 'compare'):
        return uom.compare(qty, 0.0) > 0
    return float_compare(qty, 0.0, precision_rounding=uom.rounding) > 0


# Traducción de códigos de cancelación ML → español
_MELI_CANCEL_CODES_ES = {
    'expired_order':            'Orden vencida — plazo de pago superado (más de 20 días)',
    'buyer_cancel_pre_payment': 'El comprador canceló antes de realizar el pago',
    'buyer_cancel_accepted':    'Devolución solicitada por el comprador y aceptada',
    'seller_cancel':            'El vendedor canceló la orden',
    'meli_cancel':              'Cancelado por MercadoLibre',
    'non_payment':              'Pago no realizado',
    'out_of_stock':             'Sin stock disponible al momento de la venta',
    'refund_obligatory':        'Devolución obligatoria (reembolso)',
    'chargeback':               'Contracargo bancario',
    'payment_issue':            'Problema con el método de pago',
    'system_cancel':            'Cancelado automáticamente por el sistema',
    'receiver_absent':          'Receptor ausente al momento de la entrega',
    'fraud':                    'Fraude detectado',
    'duplicate':                'Orden duplicada',
    'forced_close':             'Cierre forzado por MercadoLibre',
    'quality_issue':            'Problema de calidad reportado',
    'user_request':             'Solicitado por el usuario',
    'internal_ml':              'Proceso interno de MercadoLibre',
    'not_delivery':             'No se realizó la entrega',
    'return_expired':           'Plazo de devolución vencido',
    'not_yet_shipped':          'No despachado en el tiempo requerido',
    'buyer_not_pick_up':        'El comprador no retiró el paquete',
    'bad_debt':                 'Deuda incobrable',
}
_MELI_REQUESTED_BY_ES = {
    'meli':     'MercadoLibre',
    'buyer':    'Comprador',
    'seller':   'Vendedor',
    'system':   'Sistema automático',
    'admin':    'Administrador ML',
    'mediator': 'Mediador',
}


import json

import logging
_logger = logging.getLogger(__name__)


def _meli_partner_vals_changed(record, vals):
    """Devuelve sólo los valores de `vals` que DIFIEREN de lo guardado en `record` (un registro).

    Escribir un contacto con los MISMOS valores igual hace UPDATE de su fila (y recomputa
    contact_address_complete y otros). Si ese contacto lo comparten muchas ventas -p. ej. el
    contacto de facturación de un RFC/CUIT que se repite-, dos imports concurrentes chocan en esa
    fila (SerializationFailure) y la venta no se crea en ese ciclo. Sin cambios, no hay write.
    Ante la duda (x2many, valor no comparable) el valor se conserva y se escribe como antes.
    """
    if not vals or not record or len(record) != 1:
        return vals
    out = {}
    for key, value in vals.items():
        field = record._fields.get(key)
        if field is None or field.type in ('one2many', 'many2many'):
            out[key] = value
            continue
        try:
            new = field.convert_to_cache(value, record, validate=False)
            cur = field.convert_to_cache(record[key], record, validate=False)
        except Exception:
            out[key] = value
            continue
        if (new or False) != (cur or False):
            out[key] = value
    return out


def _meli_doc_key(doc):
    """26.632: documento fiscal comparable — sólo letras y dígitos, en mayúsculas.

    '20-12345678-6', '20123456786' y ' 20123456786 ' son el mismo documento; un DNI y un CUIT
    de la misma persona NO (son receptores distintos para ARCA). Vacío/None ⇒ ''.
    """
    return ''.join(c for c in str(doc or '') if c.isalnum()).upper()


def _meli_fiscal_on_main_decision(main_doc, billing_doc, main_has_posted_invoices, generic_vats=()):
    """26.632: ¿los datos fiscales de ESTA venta pueden escribirse en el contacto principal?

    Estrategia B (mercadolibre_billing_force_on_main) y skip_same_name mantienen UN contacto por
    comprador y le escriben nombre/documento/condición IVA de la facturación de cada venta. Si el
    comprador factura a otro documento, reescribirlo hace que las facturas ya emitidas (con CAE)
    pasen a mostrar un receptor distinto del que se informó a ARCA. Regla:
      - documento de facturación genérico (XAXX… en MX)  ⇒ 'main' (comportamiento previo)
      - principal con documento y es el MISMO          ⇒ 'main'
      - principal con documento DISTINTO               ⇒ 'fiscal' (contacto fiscal Modo 3)
      - principal SIN documento y sin facturas posteadas ⇒ 'main'
      - principal SIN documento pero con facturas posteadas ⇒ 'fiscal' (guarda: esas facturas
        salieron sin documento; escribirle uno cambiaría su receptor)
    Devuelve ('main'|'fiscal', motivo).
    """
    _bill = _meli_doc_key(billing_doc)
    _main = _meli_doc_key(main_doc)
    if _bill and _bill in {_meli_doc_key(g) for g in (generic_vats or ())}:
        return 'main', 'documento generico'
    if _main:
        if _main == _bill:
            return 'main', 'mismo documento'
        return 'fiscal', 'documento distinto (%s != %s)' % (_main, _bill)
    if main_has_posted_invoices:
        return 'fiscal', 'principal sin documento con facturas posteadas'
    return 'main', 'principal sin documento'


# ----------------------------------------------------------------------------------------------
# MLM (Mexico): regimen fiscal y uso de CFDI que ML informa en billing-info -> l10n_mx_edi.
# v2 (/orders/billing-info/MLM/<id>): taxes.taxpayer_type.id ('601') y taxes.cfdi.id ('G01').
# legacy (/orders/<id>/billing_info, additional_info aplanado): TAXPAYER_TYPE_ID ('601') y CFDI ('G01').
# Sin l10n_mx_edi instalado los campos no existen y todo es no-op.
# ----------------------------------------------------------------------------------------------
_MELI_MX_REGIME_FIELD = 'l10n_mx_edi_fiscal_regime'
_MELI_MX_USAGE_FIELD = 'l10n_mx_edi_usage'
# Default que Odoo (l10n_mx_edi) pone en el contacto MX: no es una carga manual. Con la opcion
# mercadolibre_mx_cfdi_override_default (opt-in, 26.294) se corrige con el dato de ML en contactos existentes.
_MELI_MX_ODOO_DEFAULTS = {_MELI_MX_REGIME_FIELD: '601', _MELI_MX_USAGE_FIELD: 'G03'}
_MELI_MX_OVERRIDE_FLAG = 'mercadolibre_mx_cfdi_override_default'


def _meli_mx_cfdi_codes(billing_info):
    """(regimen SAT, uso CFDI) informados por ML para el comprador, o None en cada uno."""
    if not isinstance(billing_info, dict):
        return (None, None)
    taxes = billing_info.get('taxes')
    taxes = taxes if isinstance(taxes, dict) else {}
    tpt = taxes.get('taxpayer_type')
    tpt = tpt if isinstance(tpt, dict) else {}
    cfdi = taxes.get('cfdi')
    cfdi = cfdi if isinstance(cfdi, dict) else {}
    regime = str(tpt.get('id') or '').strip()
    if not regime:
        # legacy: TAXPAYER_TYPE_ID trae el codigo SAT; en v2 normalizado trae la DESCRIPCION (se ignora)
        legacy = str(billing_info.get('TAXPAYER_TYPE_ID') or '').strip()
        if len(legacy) == 3 and legacy.isdigit():
            regime = legacy
    usage = str(cfdi.get('id') or '').strip().upper()
    if not usage:
        for key in ('CFDI', 'cfdi'):
            if isinstance(billing_info.get(key), str):
                usage = billing_info[key].strip().upper()
                break
    return (regime or None, usage or None)


def _meli_mx_cfdi_partner_vals(current, codes, valid_regimes, valid_usages, is_new, override_default=False):
    """Que escribir en el contacto fiscal. Devuelve (vals, no_pisados=[(campo, actual, ml)]).

    current: {campo: valor} SOLO de los campos l10n_mx_edi que existen en el modelo.
    is_new: el contacto se creo en esta importacion => manda el dato de ML (Odoo le puso 601 por default).
    Contacto existente: solo se completa lo VACIO; un valor distinto (cargado a mano) no se pisa.
    override_default (opt-in, 26.294): en un existente, el DEFAULT de Odoo (601 / G03) tambien se
    corrige con el dato de ML. Cualquier otro valor sigue sin pisarse.
    """
    regime, usage = codes
    vals, skipped = {}, []
    for field, code, valid in ((_MELI_MX_REGIME_FIELD, regime, valid_regimes),
                               (_MELI_MX_USAGE_FIELD, usage, valid_usages)):
        if field not in current or not code or code not in valid:
            continue
        cur = current[field] or False
        if cur == code:
            continue
        if cur and not is_new and not (override_default and cur == _MELI_MX_ODOO_DEFAULTS.get(field)):
            skipped.append((field, cur, code))
            continue
        vals[field] = code
    return vals, skipped


def _meli_mx_cfdi_order_usage(usage, valid_usages, order_is_new, current_usage, has_invoices):
    """Uso de CFDI para la VENTA (es por operacion). None = no tocar.
    Venta nueva: el de ML. Existente: solo si esta vacio o en el default 'G03' y todavia sin facturas."""
    if not usage or usage not in valid_usages:
        return None
    if (current_usage or False) == usage:
        return None
    if order_is_new:
        return usage
    if has_invoices:
        return None
    if not current_usage or current_usage == 'G03':
        return usage
    return None


# ----------------------------------------------------------------------------------------------
# 26.444: MLM, comprador CON RFC propio => la factura va a SU contacto fiscal, no al
# "Contacto de Facturacion Predeterminado" (p.ej. MERCADO LIBRE FULL, XAXX010101000). Antes el
# predeterminado pisaba siempre al comprador y la factura salia XAXX/616 con el uso del comprador
# (G03/G01) => el PAC la rechaza (CFDI40161). Opcion de cuenta, default prendida; apagada = 26.440.
# ----------------------------------------------------------------------------------------------
_MELI_MX_INVOICE_BY_RFC_FLAG = 'mercadolibre_mx_invoice_partner_by_rfc'
_MELI_MX_GENERIC_RFCS = ('XAXX010101000', 'XEXX010101000')
_MELI_MX_PUBLIC_USAGE = 'S01'
# RFC SAT: 3 (moral) o 4 (fisica) letras + AAMMDD + homoclave de 3
_MELI_MX_RFC_RE = re.compile(r'^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$')


def _meli_mx_norm_rfc(vat):
    v = str(vat or '').strip().upper().replace(' ', '').replace('-', '').replace('.', '')
    if v.startswith('MX') and len(v) in (14, 15):
        v = v[2:]
    return v


def _meli_mx_rfc_is_generic(vat, generic_vats=None):
    """RFC generico (publico en general / extranjero) o vacio."""
    v = _meli_mx_norm_rfc(vat)
    if not v:
        return True
    generic = set(_MELI_MX_GENERIC_RFCS) | set(_meli_mx_norm_rfc(g) for g in (generic_vats or []))
    return v in generic


def _meli_mx_rfc_is_fiscal(vat, generic_vats=None):
    """RFC propio del comprador: no generico y con forma de RFC del SAT."""
    if _meli_mx_rfc_is_generic(vat, generic_vats):
        return False
    return bool(_MELI_MX_RFC_RE.match(_meli_mx_norm_rfc(vat)))


def _meli_mx_flag_on(config, flag=_MELI_MX_INVOICE_BY_RFC_FLAG, default=True):
    """Opcion de cuenta/compania; si el campo no existe (modulo sin actualizar) vale el default."""
    if config is None or flag not in getattr(config, '_fields', {}):
        return default
    return bool(getattr(config, flag, default))


def _meli_mx_keep_buyer_invoice_partner(flag_on, is_mlm, default_set, buyer_vat, generic_vats,
                                        order_has_invoices):
    """True = NO aplicar el contacto de facturacion predeterminado: queda el contacto fiscal del comprador.

    Solo MLM, con la opcion prendida, con un predeterminado configurado, comprador con RFC propio y
    la venta todavia sin facturas (si ya facturo, cambiar el contacto de la venta separaria el pago
    -payments usa partner_invoice_id- de la factura ya emitida)."""
    return bool(flag_on and is_mlm and default_set and not order_has_invoices
                and _meli_mx_rfc_is_fiscal(buyer_vat, generic_vats))


def _meli_mx_public_usage(invoice_vat, generic_vats, valid_usages, current_usage, order_has_invoices):
    """Guarda 26.444: factura a RFC generico => uso S01 siempre (XAXX con G03/G01 = CFDI40161).
    None = no tocar. No toca ventas ya facturadas ni facturas con RFC propio."""
    if order_has_invoices or not _meli_mx_norm_rfc(invoice_vat) or not _meli_mx_rfc_is_generic(invoice_vat, generic_vats):
        return None
    if _MELI_MX_PUBLIC_USAGE not in (valid_usages or ()):
        return None
    if (current_usage or False) == _MELI_MX_PUBLIC_USAGE:
        return None
    return _MELI_MX_PUBLIC_USAGE


def _meli_partner_fiscal_sql_fix(cr, partner_id, set_clauses, values):
    """UPDATE res_partner SET <set_clauses> sólo si algún valor DIFIERE del guardado.

    Con todo igual el WHERE no matchea y la fila no se toca (no se toma su lock): es lo que evita
    que imports concurrentes sobre un mismo contacto se maten entre sí. Devuelve filas tocadas.
    """
    cols = [clause.split('=')[0].strip() for clause in set_clauses]
    # set_clauses son literales del código ("vat = %s", ...); los valores van como parámetros
    cr.execute(  # pylint: disable=sql-injection
        "UPDATE res_partner SET " + ", ".join(set_clauses) + " WHERE id = %s AND ("
        + " OR ".join("%s IS DISTINCT FROM %%s" % col for col in cols) + ")",
        tuple(list(values) + [partner_id] + list(values)))
    return cr.rowcount

import builtins  # so we can use builtins.Exception safely
from odoo.exceptions import ValidationError

from . import posting
from . import product
from . import shipment
from . import meli_prorate
from dateutil.parser import *
from datetime import *
from urllib.request import urlopen
import requests
try:
    from urllib import urlencode
except ImportError:
    from urllib.parse import urlencode

from . import versions
import time
try:
    from psycopg2 import errors as psycopg2_errors
except ImportError:
    psycopg2_errors = None
from .versions import *

try:
    import psycopg2.extensions as _pg_ext

    class MeliConfirmAborted(psycopg2_errors.SerializationFailure):
        """26.661 - confirm_ml dejo la transaccion ABORTADA sin levantar (un except ancho se trago
        el error de base). Hereda de SerializationFailure para que los llamadores que ya
        reintentan choques de concurrencia (orders_query_iterate) la traten igual: rollback y
        transaccion nueva, en vez de seguir escribiendo sobre una transaccion muerta."""
except Exception:  # pragma: no cover
    _pg_ext = None

    class MeliConfirmAborted(Exception):
        pass


def _meli_cr_in_error(cr):
    """26.661 - True si la transaccion del cursor esta abortada (cualquier SQL siguiente fallaria
    con 'current transaction is aborted')."""
    if _pg_ext is None:
        return False
    for obj in (cr, getattr(cr, '_cursor', None)):
        cnx = getattr(obj, '_cnx', None)
        if cnx is not None:
            try:
                return cnx.get_transaction_status() == _pg_ext.TRANSACTION_STATUS_INERROR
            except Exception:
                return False
    return False


def _meli_norm_name(s):
    """Normaliza un nombre para comparar: minúsculas, sin acentos, espacios colapsados.
    Se usa para deduplicar nombre/apellido que ML manda REPETIDOS en compradores empresa
    sin persona de contacto (BUG-011)."""
    import unicodedata
    s = (s or '').lower().strip()
    s = unicodedata.normalize('NFD', s)
    s = ''.join(c for c in s if unicodedata.category(c) != 'Mn')
    return re.sub(r'\s+', ' ', s)


def _meli_invoice_is_reversed(inv):
    """La factura ya quedo revertida por una nota de credito PUBLICADA.

    La factura revertida sigue en state='posted' (el core no la cambia de estado), asi que
    todo filtro por `posted` la cuenta como "publicada sin resolver". Campo del core:
    reversal_move_id (16/17) | reversal_move_ids (18+); payment_state 'reversed' en las 4.
    Mismo criterio que la idempotencia de la NC en meli_oerp_accounting (26.153).
    """
    if inv.payment_state == 'reversed':
        return True
    for _f in ('reversal_move_ids', 'reversal_move_id'):
        if _f in inv._fields and inv[_f].filtered(lambda r: r.state == 'posted'):
            return True
    return False


class sale_order_line(models.Model):
    _inherit = "sale.order.line"

    meli_order_item_id = fields.Char('Meli Order Item Id', copy=False)
    meli_order_item_variation_id = fields.Char('Meli Order Item Variation Id', copy=False)
    meli_order_item_iva = fields.Char("Meli Order Item IVA")

    # ------------------------------------------------------------------
    # [26.231] Linea de ENVIO de una venta ML y estado de facturacion.
    # El producto de envio (MEL Distribution, Personalizado MFlex, Places Pickup...) es un
    # SERVICIO con "facturar cantidades entregadas" y metodo de entrega manual: nada le pone
    # nunca cantidad entregada. Efectos medidos en prod (15-oct, 27 ventas facturadas):
    #  - envio a $0: la linea queda 'no' ("Nada para facturar") y arrastra al PEDIDO entero
    #    a "Nada para facturar" aunque el producto este facturado (23 de 27);
    #  - envio con precio: el conector escribia qty_to_invoice=1 a mano sobre un campo
    #    calculado; si algo lo recalculaba antes de facturar, la factura salia SIN el envio
    #    (factura medida el 10-oct) y despues de facturar quedaba en -1/1 => "A facturar" (3 de 27).
    # En ML el envio se cobra con el pago, no se "entrega": la linea se factura como
    # politica "pedido" si tiene precio, y si es $0 no hay nada que facturar (estado
    # 'invoiced'). Nunca se factura SOLA (sin el producto). Solo afecta lineas is_delivery
    # de ventas ML cuya cantidad entregada no calcula nadie (metodo manual).
    # ------------------------------------------------------------------
    def _meli_is_ml_shipping_line(self):
        self.ensure_one()
        if 'is_delivery' not in self._fields or not self.is_delivery:
            return False
        if self.display_type or not self.product_id or not self.order_id.meli_order_id:
            return False
        method = 'qty_delivered_method' in self._fields and self.qty_delivered_method
        return method in (False, 'manual')

    def _meli_shipping_line_is_free(self):
        self.ensure_one()
        return (self.price_unit or 0.0) <= 0.0

    @api.depends('price_unit', 'is_delivery')
    def _compute_qty_to_invoice(self):
        res = super(sale_order_line, self)._compute_qty_to_invoice()
        for line in self:
            if line.state not in ('sale', 'done') or not line._meli_is_ml_shipping_line():
                continue
            if line._meli_shipping_line_is_free():
                line.qty_to_invoice = 0.0
            else:
                line.qty_to_invoice = line.product_uom_qty - line.qty_invoiced
        return res

    @api.depends('price_unit', 'is_delivery')
    def _compute_invoice_status(self):
        res = super(sale_order_line, self)._compute_invoice_status()
        for line in self:
            if line.state not in ('sale', 'done') or not line._meli_is_ml_shipping_line():
                continue
            if line._meli_shipping_line_is_free() and line.invoice_status == 'no':
                line.invoice_status = 'invoiced'
        return res

    def _meli_refresh_shipping_invoice_qty(self):
        """[caso-K02, 26.307] Deja la cantidad a facturar de la linea de envio en manos del compute.

        Antes shipment.py escribia `qty_to_invoice = pedida - facturada` DIRECTO cada vez que ML
        informaba un envio con precio, aunque el guard de venta facturada hubiera frenado el
        cambio de precio: la linea quedaba en $0 con qty_to_invoice=1 / "A facturar" (caso-K02, SO
        ML 2000424231350253, 25-oct). Un valor escrito a mano sobre un campo calculado no lo
        recalcula nadie hasta que cambie una dependencia.

        - Linea de envio ML (`_meli_is_ml_shipping_line`): NO se escribe; se pide el recompute de
          qty_to_invoice/invoice_status de la linea y del pedido (si nada cambio, Odoo no escribe).
        - Otra linea de envio (metodo de entrega por stock, fuera del alcance de 26.231): el
          comportamiento previo, pero SOLO si la linea tiene precio.
        """
        Line = self.env['sale.order.line']
        for line in self:
            if line.state == 'cancel' or not line.is_delivery:
                continue
            if line._meli_is_ml_shipping_line():
                self.env.add_to_compute(Line._fields['qty_to_invoice'], line)
                self.env.add_to_compute(Line._fields['invoice_status'], line)
                self.env.add_to_compute(line.order_id._fields['invoice_status'], line.order_id)
                continue
            if (line.price_unit or 0.0) <= 0.0:
                continue
            expected = max((line.product_uom_qty or 1.0) - (line.qty_invoiced or 0.0), 0.0)
            if line.qty_to_invoice != expected:
                line.qty_to_invoice = expected
                _logger.info("MELI shipment: restored qty_to_invoice=%.2f on delivery line for SO %s "
                             "(price=%.2f, product=%s)", expected, line.order_id.name, line.price_unit,
                             line.product_id.default_code or line.product_id.name)

    def _can_be_invoiced_alone(self):
        # (16.0 no tiene este hook: ahi lo resuelve delivery._compute_invoice_status)
        if self._meli_is_ml_shipping_line():
            return False
        sup = getattr(super(sale_order_line, self), '_can_be_invoiced_alone', None)
        return sup() if sup else True

    # ------------------------------------------------------------------
    # [#caso-K15, 26.316] Precio de la linea de PRODUCTO de una venta ML: lo manda ML.
    # Medido en prod de cliente E (27-oct, SO 11404 y 34 ventas mas desde el 19-oct): un campo
    # Studio del cliente (`x_studio_precio_por_medida`, depends product_id/ancho/largo) termina
    # su compute con `record['price_unit'] = <formula>`. Como la sincronizacion reescribia
    # `product_id` en CADA re-sync (aunque no cambiara), ese compute corria DENTRO del write del
    # conector y pisaba el precio de ML: con la formula en 0 la venta quedaba en $0, y si no, con
    # un precio de fabrica que no es lo cobrado. Tambien pisaba la correccion manual del operador
    # en cada re-sync. Dos reglas:
    #  1) no se reescribe lo que no cambio (no dispara computes ajenos en cada re-sync);
    #  2) si despues del write el precio no es el de ML, se restituye escribiendo SOLO price_unit
    #     (no toca las dependencias del compute ajeno) y se avisa UNA vez en la venta.
    # Solo en ventas no confirmadas/bloqueadas: es el mismo alcance del write de siempre.
    # ------------------------------------------------------------------
    def _meli_vals_changed(self, vals):
        """Subconjunto de `vals` que cambia algo en la linea (self, un registro)."""
        self.ensure_one()
        upd = {}
        for key, val in vals.items():
            field = self._fields.get(key)
            if field is None or field.type in ('one2many', 'many2many'):
                upd[key] = val
                continue
            cur = self[key]
            if field.type == 'many2one':
                if (cur.id or False) != (val or False):
                    upd[key] = val
            elif field.type in ('float', 'monetary'):
                if abs(float(cur or 0.0) - float(val or 0.0)) > 1e-6:
                    upd[key] = val
            elif field.type == 'integer':
                if int(cur or 0) != int(val or 0):
                    upd[key] = val
            elif field.type in ('char', 'text', 'selection', 'html'):
                if str(cur or '') != str(val or ''):
                    upd[key] = val
            elif cur != val:
                upd[key] = val
        return upd

    # ------------------------------------------------------------------
    # [26.326, regresion 26.316 — fix de referencia fork cliente E #caso-K15 d3b7b4a] Impuestos de la linea de
    # PRODUCTO de una venta ML. Medido en prod (28-oct, SO 12060, pack NUEVO): el bloque viejo comparaba
    # contra la compania de `sorder`, que en un pack nuevo esta vacio => quitaba el IVA correcto y no
    # agregaba ninguno. Hasta 26.315 lo tapaba el write completo (product_id recomputa los impuestos);
    # 26.316 (`_meli_write_ml_line`, solo lo que cambio) lo destapo: la linea quedaba sin IVA
    # (total = cobrado/1,21) y en el sync siguiente `tid` sin asignar => UnboundLocalError.
    # Regla: impuestos = los del producto de la COMPANIA DE LA VENTA; el IVA informado por ML elige entre
    # ellos; una linea nunca queda sin impuestos si el producto los tiene para esa compania.
    # ------------------------------------------------------------------
    def _meli_sync_line_taxes(self, product, sale_order, tax_field):
        for line in self:
            company = (sale_order and sale_order.company_id) or line.order_id.company_id or line.company_id
            if not company or not product:
                continue
            ptaxes = product.sudo().taxes_id.filtered(lambda t: t.company_id.id == company.id)
            iva_name = line.meli_order_item_iva
            tax_iva = ptaxes.filtered(lambda t: tax_names_equivalent(t.name, iva_name))[:1] if (iva_name and ptaxes) else ptaxes.browse()
            current = line[tax_field]
            keep = current.filtered(lambda t: t.company_id.id == company.id and (not tax_iva or t == tax_iva))
            if not keep and ptaxes:
                keep = tax_iva or ptaxes
            if set(keep.ids) != set(current.ids):
                _logger.info("MELI 26.326: %s linea %s impuestos %s -> %s", line.order_id.name, line.id, current.ids, keep.ids)
                line[tax_field] = [(6, 0, keep.ids)]
        return True

    def _meli_write_ml_line(self, vals, config=None):
        """Write de la linea de producto ML desde la sincronizacion (ver bloque [#caso-K15, 26.316])."""
        for line in self:
            upd = line._meli_vals_changed(vals)
            # [#caso-K01 SO 8152] write de product/cantidad/uom recomputa `discount` desde la tarifa
            # (_compute_discount); se conserva el que tenia la linea (0 de ML, cupon o manual).
            _disc_before = line.discount if 'discount' in line._fields else None
            if upd:
                line.write(upd)
            if _disc_before is not None and 'discount' not in upd and abs((line.discount or 0.0) - (_disc_before or 0.0)) > 1e-6:
                _logger.warning("MELI #caso-K01: %s linea %s (%s): el write recomputo discount %.4f -> %.4f desde la tarifa; se restituye",
                                line.order_id.name, line.id, line.product_id.default_code or '', _disc_before or 0.0, line.discount or 0.0)
                line.write({'discount': _disc_before})
            if 'price_unit' in vals:
                line._meli_enforce_ml_price(vals.get('price_unit'), config=config)
        return True

    @api.model
    def _meli_ml_line_create_vals(self, vals):
        """[#caso-K01 SO 8152, 7-nov-2026] Vals de CREATE de una linea de producto ML.

        El precio de la linea ya es el de ML (unit_price, menos la parte del vendedor). Si la tarifa
        de la venta tiene una regla `percentage` para ese producto, Odoo 17+/18/19 la vuelca a
        `discount` en el create (_compute_discount) y la venta queda por debajo de lo cobrado
        (cliente B: 15 % ⇒ 700,11 vs 823,65 cobrado ⇒ "Condition not met", venta en presupuesto).
        Se crea con discount 0; el cupon de ML (modo product_discount) lo imputa despues su bloque."""
        vals = dict(vals)
        if 'discount' in self._fields and 'discount' not in vals:
            vals['discount'] = 0.0
        return vals

    def _meli_enforce_ml_price(self, price_unit, config=None):
        """Si una personalizacion piso el precio de ML durante el write, se restituye."""
        if price_unit is None:
            return False
        restored = False
        for line in self:
            so = line.order_id
            if not so or so.state in ('sale', 'done', 'cancel') or ('locked' in so._fields and so.locked):
                continue
            current = float(line.price_unit or 0.0)
            if abs(current - float(price_unit)) <= 0.005:
                continue
            line.with_context(meli_enforce_ml_price=True).write({'price_unit': price_unit})
            after = float(line.price_unit or 0.0)
            ok = abs(after - float(price_unit)) <= 0.005
            restored = restored or ok
            _logger.warning("MELI #caso-K15: %s linea %s (%s): el precio de ML %.6f quedo en %.6f despues del write "
                            "(personalizacion que escribe price_unit): %s",
                            so.name, line.id, line.product_id.default_code or line.product_id.display_name,
                            float(price_unit), current, ok and "restituido" or "NO se pudo restituir (%.6f)" % after)
            if ok:
                msg = _("MercadoLibre: el precio de la linea %s quedo en %s despues de sincronizar (lo cambio una "
                        "personalizacion de la base que escribe el precio de la linea). Se restituyo el precio de "
                        "MercadoLibre: %s.") % (line.product_id.display_name, round(current, 2), round(float(price_unit), 2))
            else:
                msg = _("MercadoLibre: el precio de la linea %s no es el de MercadoLibre (%s) y no se pudo restituir: "
                        "queda en %s. Revise las personalizaciones que escriben el precio de la linea.") % (
                            line.product_id.display_name, round(float(price_unit), 2), round(after, 2))
            meli_message_post(so, msg, config=config, once_key="precio-ml-pisado-%s" % line.id)
        return restored

class sale_order(models.Model):
    _inherit = "sale.order"

    def _meli_invoice_journal_for(self, config=None, full=False):
        """26.623: resolvedor UNICO del diario de facturacion de una venta ML.
        Base = diario de la cuenta/compania (comportamiento historico): comun, o Full si full=True
        (vacio si la config no tiene diario Full; el que llama decide el fallback).
        meli_oerp_multiple lo extiende con reglas por categoria de producto."""
        Journal = self.env['account.journal'] if 'account.journal' in self.env else None
        empty = Journal.browse() if Journal is not None else False
        if not config:
            return empty
        fname = 'mercadolibre_invoice_journal_id_full' if full else 'mercadolibre_invoice_journal_id'
        if fname not in config._fields:
            return empty
        return config[fname] or empty

    meli_order_id =  fields.Char(string='Meli Order Id',index=True, copy=False)
    meli_orders = fields.Many2many('mercadolibre.orders',string="ML Orders", copy=False)

    # [caso de un cliente] Aviso "el conector quiso tocar una venta ya facturada" posteado una
    # sola vez por venta: el cron re-procesa la orden cada pocos minutos y sin esto
    # inundaría el chatter con el mismo mensaje.
    meli_invoiced_guard_notified = fields.Boolean(
        string="Aviso de venta facturada ya posteado", copy=False, readonly=True, default=False)

    def _meli_posted_invoices(self):
        """Facturas de cliente POSTEADAS de esta venta (hecho fiscal consumado)."""
        self.ensure_one()
        if 'invoice_ids' not in self._fields:
            return self.env['account.move'].browse()
        return self.invoice_ids.filtered(
            lambda inv: inv.move_type == 'out_invoice' and inv.state == 'posted')

    def _meli_protect_invoiced_enabled(self):
        """¿Está activa la protección de ventas facturadas?

        Se resuelve igual que el resto de las opciones del suite: manda la
        `mercadolibre.configuration` de la compañía (multi-cuenta) y, si no existe,
        el campo de `res.company`. Si no se puede resolver ninguna, **protege**
        (default seguro: escribir sobre una venta facturada nunca es correcto).

        Ojo: el campo se declara con el MISMO default en los dos modelos. Declararlo
        con defaults distintos fue exactamente el bug del un caso
        (`mercadolibre_billing_force_on_main`: True en company, False en configuration
        → la config efectiva quedaba apagada y el fix parecía no funcionar).
        """
        self.ensure_one()
        company = self.company_id or self.env.company
        try:
            if 'mercadolibre.configuration' in self.env:
                conf = self.env['mercadolibre.configuration'].sudo().search(
                    [('company_id', '=', company.id)], limit=1)
                if conf and 'mercadolibre_protect_invoiced_orders' in conf._fields:
                    return bool(conf.mercadolibre_protect_invoiced_orders)
        except Exception as e:
            _logger.warning("MELI protect_invoiced: no se pudo leer la configuración (%s)", e)
        if 'mercadolibre_protect_invoiced_orders' in company._fields:
            return bool(company.mercadolibre_protect_invoiced_orders)
        return True

    def _meli_guard_invoiced(self, what, detail=""):
        """True -> el conector NO debe reescribir esta venta (ya tiene factura posteada).

        [caso de un cliente] El conector emparejaba el total de la venta con lo
        cobrable según ML **bajando la línea de envío a 0**, sin mirar si la venta ya
        estaba facturada. Resultado: ventas por debajo de su propia factura (caso
        probado: FA-B 00010-00212684 por 30.312,70 contra una venta que quedó en
        15.224 dos días después). El descuadre no lo veía nadie hasta que el cliente
        cruzaba pedido contra factura a mano.

        Regla: si hay factura posteada, no se escribe; se deja constancia (log +
        un aviso en el chatter, una sola vez) para que el cliente decida.
        """
        self.ensure_one()
        invoices = self._meli_posted_invoices()
        if not invoices:
            return False
        if not self._meli_protect_invoiced_enabled():
            _logger.info(
                "MELI protect_invoiced: venta %s ya facturada (%s) pero la protección está "
                "DESACTIVADA — se reescribe %s.", self.name, ", ".join(invoices.mapped('name')), what)
            return False

        _logger.warning(
            "MELI protect_invoiced: NO se reescribe %s de la venta %s — ya tiene factura(s) "
            "posteada(s): %s. %s", what, self.name, ", ".join(invoices.mapped('name')), detail)

        if not self.meli_invoiced_guard_notified:
            try:
                self.message_post(body=Markup(
                    '<div style="border-left:3px solid #f0a500;padding-left:8px;">'
                    '<p style="margin:0 0 6px 0;"><b>MercadoLibre quiso modificar esta venta, '
                    'pero ya está facturada.</b></p>'
                    '<p style="margin:0 0 6px 0;">Cambio no aplicado: {what}{detail}</p>'
                    '<p style="margin:0 0 6px 0;">Factura(s) emitida(s): <b>{invs}</b></p>'
                    '<p style="margin:0;font-size:12px;color:#555;">La venta se dejó como está para '
                    'que no quede por debajo de lo facturado. Si el importe de MercadoLibre cambió '
                    'de verdad, corresponde revisarlo desde la factura (nota de crédito o ajuste).</p>'
                    '</div>'
                ).format(
                    what=html_escape(what),
                    detail=Markup(' — {d}').format(d=html_escape(detail)) if detail else Markup(''),
                    invs=html_escape(", ".join(invoices.mapped('name'))),
                ))
                self.sudo().meli_invoiced_guard_notified = True
            except Exception as e:
                _logger.warning("MELI protect_invoiced: no se pudo postear el aviso en %s: %s",
                                self.name, e)
        return True

    # Post-sale buyer messages sin leer, reflejado desde la orden ML. [un caso]
    # NOTA: no puede ser `related` (meli_orders es Many2many, no Many2one; un
    # related no puede atravesar un x2many). Se computa igual que meli_status
    # más abajo, tomando la primera orden ML relacionada. Dos compute methods
    # separados (no uno compartido) porque difieren en `store`: Odoo avisa
    # ("inconsistent store/compute_sudo") si un mismo compute alimenta un
    # campo store=True y otro store=False.
    meli_unread_messages = fields.Integer(
        string="Mensajes ML sin leer", compute='_compute_meli_unread_messages',
        store=True, readonly=True)
    meli_messages_link = fields.Char(
        string="Mensajes en ML", compute='_compute_meli_messages_link', readonly=True)

    @api.depends('meli_orders.meli_unread_messages')
    def _compute_meli_unread_messages(self):
        for order in self:
            morder = order.meli_orders and order.meli_orders[0]
            order.meli_unread_messages = morder.meli_unread_messages if morder else 0

    @api.depends('meli_orders.meli_messages_link')
    def _compute_meli_messages_link(self):
        for order in self:
            morder = order.meli_orders and order.meli_orders[0]
            order.meli_messages_link = morder.meli_messages_link if morder else False

    MELI_STATUS_LABELS = {
        "paid ship-ready_to_shipprinted":        "Etiqueta impresa",
        "paid ship-ready_to_shipready_to_print": "Lista para imprimir",
        "paid ship-ready_to_ship":               "Listo para enviar",
        "paid ship-shippedout_for_delivery":     "En camino - en reparto",
        "paid ship-shipped":                     "En camino",
        "paid ship-delivered":                   "Entregado",
        "paid ship-not_delivered":               "No entregado",
        "paid ship-":                            "Pagado",
        "payment_in_process ship-":              "Pago en proceso",
        "cancelled ship-":                       "Cancelado",
    }

    def _meli_status_brief(self):
        # WARNING: This is a computed field - it must NEVER modify data or call APIs
        # Calling update_order_status() here was causing multiple pickings to be created
        # every time someone viewed the order in the UI
        for order in self:
            morder = order.meli_orders and order.meli_orders[0]
            if morder:
                # Only read existing values, do NOT call update_order_status()
                order.meli_status = morder.status
                order.meli_status_detail = morder.status_detail
                raw = str(morder.status)+" ship-"+( (morder.shipment_status and str(morder.shipment_status)) or "" ) + ( (morder.shipment_substatus and str(morder.shipment_substatus)) or "")
                order.meli_status_brief = self.MELI_STATUS_LABELS.get(raw, raw)
            else:
                order.meli_status_brief = "-"
                order.meli_status =  order.meli_status
                order.meli_status_detail = order.meli_status_detail

    def search_meli_status_brief(self, operator, value):
        #_logger.info(search_meli_status_brief")
        #_logger.info(operator)
        #_logger.info(value)
        if operator == 'ilike':
            #name = self.env.context.get('name', False)
            #if name is not False:
            id_list = []
            #_logger.info(self.env.context)
            #name = self.env.context.get('name', False)
            sale_orders = self.env['sale.order'].search([], limit=10000,order='id desc')
            if (value):
                for so in sale_orders:
                    if (value in so.meli_status_brief):
                        id_list.append(so.id)

            return [('id', 'in', id_list)]
        else:
            _logger.error(
                'The field name is not searchable'
                ' with the operator: {}',format(operator)
            )

    def _search_meli_buyer_name( self, operator, value ):
        #_logger.info("_search_meli_buyer_name")
        #_logger.info(operator)
        #_logger.info(value)
        if operator == 'ilike':
            #name = self.env.context.get('name', False)
            #if name is not False:
            id_list = []
            #_logger.info(self.env.context)
            #name = self.env.context.get('name', False)
            meli_orders = []
            buyer_ids = []
            if value:
                buyers = self.env['mercadolibre.buyers'].search([('name','=ilike','%'+str(value)+'%')], limit=10000,order='name asc')
                if buyers:
                    for buyer in buyers:
                        buyer_ids.append(buyer.id)
                    if buyer_ids:
                        meli_orders = self.env['mercadolibre.orders'].search([('buyer','in',buyer_ids)], limit=10000 )
            #sale_orders = self.env['sale.order'].search([], limit=10000,order='id desc')
            #if (value):
                #for so in sale_orders:
                #    if (value in so.meli_buyer_name):
                #        id_list.append(so.id)
            if (meli_orders):
                for mo in meli_orders:
                    if mo.sale_order and mo.sale_order.id:
                        id_list.append(mo.sale_order.id)
            return [('id', 'in', id_list)]
        else:
            _logger.error(
                'The field name is not searchable'
                ' with the operator: {}',format(operator)
            )

    @api.depends('meli_orders')
    def _get_meli_order( self ):
        for so in self:
            so.meli_order = False
            so.meli_buyer = False
            so.meli_buyer_name = False
            so.meli_buyer_nickname = False
            so.meli_buyer_id = False

            meli_order = so.meli_orders and so.meli_orders[0]
            if meli_order:
                so.meli_order = meli_order
                meli_buyer = meli_order and meli_order.buyer
                if meli_buyer:
                    so.meli_buyer = meli_buyer
                    so.meli_buyer_name = meli_buyer and meli_buyer.name
                    so.meli_buyer_nickname = meli_buyer and meli_buyer.nickname
                    so.meli_buyer_id = meli_buyer and meli_buyer.buyer_id

    meli_order = fields.Many2one( 'mercadolibre.orders',string="Meli Orden", compute="_get_meli_order", store=True, index=True )
    meli_buyer =  fields.Many2one( "mercadolibre.buyers",string="Meli Comprador", compute="_get_meli_order", store=True, index=True)
    def _meli_confirm_ml_guarded(self, meli=None, config=None):
        """26.661 - confirm_ml de UNA venta sin dejar la transaccion envenenada para lo que sigue.

        No es un savepoint alrededor de confirm_ml a proposito: confirm_ml (meli_oerp_accounting)
        hace cr.commit() despues de postear una factura electronica, y un commit destruye los
        savepoints abiertos (el RELEASE fallaria con 'savepoint does not exist' DESPUES de una
        confirmacion exitosa). En cambio:
        - si confirm_ml levanta un choque de concurrencia (serializacion / deadlock) o una
          transaccion abortada, se deja constancia y se propaga: el llamador hace rollback y la
          orden se reintenta completa en una transaccion nueva (orders_query_iterate reintenta 3x);
        - si confirm_ml VUELVE con la transaccion abortada (un except adentro se trago el error de
          base), se levanta MeliConfirmAborted en vez de seguir escribiendo (chatter, cancelacion,
          sello) sobre una transaccion muerta, que es lo que producia la cascada de
          'current transaction is aborted'."""
        try:
            res = self.confirm_ml(meli=meli, config=config)
        except Exception as e:
            if psycopg2_errors is not None and isinstance(e, (psycopg2_errors.SerializationFailure,
                                                               psycopg2_errors.DeadlockDetected,
                                                               psycopg2_errors.InFailedSqlTransaction)):
                _logger.warning("confirm_ml %s: choque de base (%s) — se corta la orden y se reintenta completa "
                                "en una transaccion nueva.", self.name, type(e).__name__)
            raise
        if _meli_cr_in_error(self.env.cr):
            _logger.warning("confirm_ml %s: la transaccion quedo ABORTADA adentro (error de base tragado) — se "
                            "corta la orden y se reintenta completa en una transaccion nueva.", self.name)
            raise MeliConfirmAborted("confirm_ml %s dejo la transaccion abortada" % self.name)
        return res

    @api.model
    def meli_audit_missing_returns(self, days=30, limit=500, repair=False):
        """26.661 - Ventas ML CANCELADAS con una salida HECHA que todavia no tiene devolucion.

        Para correr a mano (odoo shell). Sirve para revisar las cancelaciones que fallaron con
        KeyError 'stock.return.picking' (20.0, corregido en _meli_return_done_pickings): la venta
        se cancelo pero el stock no volvio. Usa el MISMO criterio de "ya devuelta" que la
        cancelacion (_meli_cancel_return_pending_pickings: una devolucion cancelada a mano cuenta
        como resuelta) y separa lo que la politica del cliente decide NO devolver:
          - 'full': envio FULL sin meli_oerp.cancel_return_full (el stock lo maneja ML);
          - 'modo_none': mercadolibre_return_mode = none;
          - 'salteadas_por_motivo': meli_cancel_return_skipped (motivo fuera de la lista).
        'pendientes' = las que la cancelacion SI tendria que haber devuelto.
        Con repair=True, a cada pendiente se le corre el paso de mercaderia de la cancelacion
        (_meli_cancel_goods_return, respeta motivos y modo) en un savepoint; quien llama hace
        env.cr.commit(). Sin repair no escribe nada.
            env['sale.order'].meli_audit_missing_returns(days=10)
            env['sale.order'].meli_audit_missing_returns(days=10, repair=True); env.cr.commit()
        """
        cutoff = fields.Datetime.now() - timedelta(days=days)
        orders = self.env['sale.order'].sudo().search([
            ('meli_order_id', '!=', False),
            ('meli_status', '=', 'cancelled'),
            ('date_order', '>=', cutoff),
            ('picking_ids.state', '=', 'done'),
        ], order='date_order asc, id asc', limit=limit)
        report = {'revisadas': len(orders), 'pendientes': [], 'full': [], 'modo_none': [],
                  'salteadas_por_motivo': [], 'reparadas': [], 'errores': []}
        for so in orders:
            pending = so._meli_cancel_return_pending_pickings()
            if not pending:
                continue
            entry = "%s (%s)" % (so.name, ", ".join(pending.mapped('name')))
            config = so._meli_cancel_config()
            if so.is_meli_order_fulfillment() and not so._meli_cancel_return_full_on():
                report['full'].append(entry)
                continue
            if so._meli_return_mode(config) == 'none':
                report['modo_none'].append(entry)
                continue
            if so.meli_cancel_return_skipped:
                report['salteadas_por_motivo'].append(entry)
                continue
            report['pendientes'].append(entry)
            if repair:
                try:
                    with self.env.cr.savepoint():
                        so._meli_cancel_goods_return(config=config, return_config=config)
                    if so._meli_cancel_return_pending_pickings():
                        report['errores'].append(entry + ": sigue sin devolucion")
                    else:
                        report['reparadas'].append(so.name)
                except Exception as e:
                    report['errores'].append("%s: %s" % (entry, str(e)[:200]))
        _logger.info("meli_audit_missing_returns: revisadas=%s pendientes=%s full=%s modo_none=%s "
                     "salteadas_por_motivo=%s reparadas=%s errores=%s (repair=%s)",
                     report['revisadas'], len(report['pendientes']), len(report['full']),
                     len(report['modo_none']), len(report['salteadas_por_motivo']),
                     len(report['reparadas']), len(report['errores']), repair)
        return report

    meli_buyer_name =  fields.Char( string="Meli Comprador Nombre", compute="_get_meli_order", search=_search_meli_buyer_name, store=True, index=True )
    # Nickname e ID del comprador ML, almacenados+indexados en la propia sale.order para
    # poder buscarlos/filtrarlos directo (ej. nickname "COMPRADOR123", id "123456789").
    meli_buyer_nickname = fields.Char( string="Meli Comprador Nickname", compute="_get_meli_order", store=True, index=True )
    meli_buyer_id = fields.Char( string="Meli Comprador ID", compute="_get_meli_order", store=True, index=True )

    meli_status = fields.Selection( [
        #Initial state of an order, and it has no payment yet.
        ("confirmed","Confirmado"),
        #The order needs a payment to become confirmed and show users information.
        ("payment_required","Pago requerido"),
        #There is a payment related with the order, but it has not accredited yet
        ("payment_in_process","Pago en proceso"),
        #The order has a related payment and it has been accredited.
        ("paid","Pagado"),
        #The order has a related partial payment and it has been accredited.
        ("partially_paid","Parcialmente Pagado"),
        #The order has not completed by some reason.
        ("cancelled","Cancelado"),
        #The order has been invalidated as it came from a malicious buyer.
        ("invalid","Invalido: malicious"),
        #The order status is cancelled, but an action is pending to complete the process.
        ("pending_cancel", "Pendiente de cancelar"),

        ("partially_refunded", "Parcialmente reembolsado")
        ], string='Order Status')

    meli_status_brief = fields.Char(string="Meli Status Brief", compute="_meli_status_brief", search=search_meli_status_brief, store=False, index=True)

    meli_status_detail = fields.Text(string='Status detail, in case the order was cancelled.')
    # ---------------------------------------------------------------------- #
    #  OLA 3 del mapeo de cancelaciones: el eje MOTIVO, ESTRUCTURADO          #
    # ---------------------------------------------------------------------- #
    # `cancel_detail.code` tal cual lo informa la API de MercadoLibre
    # (pack_splitted, buyer_regretted, fraud, seller_cancelled_...). Hasta el
    # build 26.138 ese codigo se CONCATENABA como texto adentro de
    # meli_status_detail -- que es un fields.Text -- asi que el motivo de la
    # cancelacion no se podia filtrar, ni agrupar, ni usar en una regla.
    # meli_status_detail se sigue escribiendo EXACTAMENTE IGUAL: este campo es
    # ADITIVO, no reemplaza nada.
    # Es Char y no Selection A PROPOSITO: el catalogo de codigos lo define ML y
    # cambia sin avisar; un Selection convertiria un codigo nuevo en un
    # ValidationError en medio del cron de importacion.
    meli_cancel_reason_code = fields.Char(
        string='ML Motivo de cancelación (código)', index=True,
        help="Codigo crudo de `cancel_detail.code` que informa MercadoLibre al cancelar "
             "el pedido. Sirve para filtrar y agrupar las cancelaciones por motivo desde "
             "Ventas. El texto legible completo sigue en 'Status detail'.")
    # ---------------------------------------------------------------------- #
    #  Cancelacion decidida con la FOTO FRESCA de ML (mercadolibre_cancel_mode #
    #  = 'por_estado_ml'). Ver models/cancel_decision.py.                     #
    # ---------------------------------------------------------------------- #
    meli_cancel_waiting_return = fields.Boolean(
        string='ML Cancelación esperando retorno', index=True, copy=False,
        help="MercadoLibre canceló el pedido con el envío EN TRÁNSITO (en el correo, ida o "
             "vuelta). La devolución y la cancelación de la venta se hacen cuando el envío "
             "vuelve al vendedor: el barrido de estados lo vuelve a consultar solo.")
    meli_cancel_decision = fields.Text(
        string='ML Decisión de cancelación', copy=False, readonly=True,
        help="Última decisión tomada con el estado actualizado de MercadoLibre (orden, pagos "
             "y envío): la foto usada y la fila aplicada.")
    # 26.221 (un cliente): la cancelacion de ML NO devolvio el stock porque el motivo esta
    # fuera de `meli_oerp.cancel_return_reasons` (default buyer_cancel_express,fraud). La
    # venta se cancelo igual; la salida sigue hecha. Es la lista de trabajo para decidir a
    # mano (filtro "ML: cancelada sin devolución de stock"). Se apaga sola si despues se
    # devuelve (ver _meli_cancel_goods_return).
    meli_cancel_return_skipped = fields.Boolean(
        string='ML Cancelada sin devolución de stock', index=True, copy=False, readonly=True,
        help="MercadoLibre canceló el pedido con un motivo que NO está en el parámetro del "
             "sistema 'meli_oerp.cancel_return_reasons' (por defecto: buyer_cancel_express, "
             "fraud), así que NO se creó la devolución de la mercadería ya entregada. "
             "Revisar si la mercadería volvió y, si corresponde, devolverla a mano.")
    # 26.278 (#caso-K04): politica por motivo (meli_oerp.cancel_reason_policy=by_reason). ML canceló
    # la orden pero el pago figura `bpp_covered`: el programa de proteccion de ML le pagó la venta
    # al vendedor (motivos E/F de la clienta) => venta CONCRETADA, no se cancela. La marca la saca
    # del filtro "Canceladas pendientes en Odoo" y del banner, y corta el reintento del cron.
    meli_cancel_covered = fields.Boolean(
        string='ML Cancelada con venta cubierta por ML', index=True, copy=False, readonly=True,
        help="MercadoLibre canceló el pedido pero le pagó la venta al vendedor (pago 'bpp_covered': "
             "por ejemplo 'Te dimos el dinero de la venta y reembolsamos al comprador' o 'Paquete no "
             "entregado. Te reembolsamos el monto'). Se mantiene como venta concretada: no se cancela "
             "ni se devuelve la mercadería.")
    # 26.278 (#caso-K04): la actividad de revision se crea UNA vez por venta (aunque se marque hecha y
    # la venta siga abierta, el cron no la recrea en cada pasada).
    meli_cancel_review_scheduled = fields.Boolean(
        string='ML Revisión de cancelación agendada', copy=False, readonly=True)
    # 26.171 (E2, caso-K13): fecha de la cancelación en ML (`cancel_detail.date`) y la marca de
    # "cancelación retenida": ML la canceló ANTES de la fecha de corte configurada
    # ("Cancelaciones automáticas desde") y por eso NO se accionó automáticamente.
    meli_cancel_date = fields.Datetime(
        string='ML Fecha de cancelación', copy=False, index=True,
        help="Fecha en que MercadoLibre canceló el pedido (cancel_detail.date).")
    meli_cancel_held = fields.Boolean(
        string='ML Cancelación retenida (anterior al corte)', copy=False, index=True,
        help="MercadoLibre canceló este pedido antes de la fecha configurada en 'Cancelaciones "
             "automáticas desde': no se canceló la venta, ni se creó la devolución, ni se tocó la "
             "factura. Se trata a mano (o con la acción 'MercadoLibre: procesar cancelación "
             "ignorando la fecha de corte').")
    meli_date_created = fields.Datetime('Meli Creation date')
    meli_date_closed = fields.Datetime('Meli Closing date')

#        'meli_order_items': fields.one2many('mercadolibre.order_items','order_id','Order Items' ),
#        'meli_payments': fields.one2many('mercadolibre.payments','order_id','Payments' ),
    meli_shipping = fields.Text(string="Shipping")

    meli_total_amount = fields.Float(string='Total amount')
    meli_shipping_amount = fields.Float(string='Shipping Amount',help='Pago envío')
    meli_shipping_cost = fields.Float(string='Shipping Cost',help='Gastos de envío')
    meli_shipping_seller_cost = fields.Float(string='Shipping Seller Cost',help='Gastos de envío (Vendedor)')
    meli_shipping_list_cost = fields.Float(string='Shipping List Cost',help='Gastos de envío, costo de lista/interno')
    meli_paid_amount = fields.Float(string='Paid amount',help='Paid amount (include shipping cost)')
    meli_fee_amount = fields.Float(string='Fee amount',help="Comisión")
    meli_coupon_amount = fields.Float(string='Coupon amount',help="Descuento",default=0.0)
    meli_discount_seller_amount = fields.Float(string='Discount Seller Amount',help="Monto del descuento que absorbe el vendedor (desde /orders/{id}/discounts)",default=0.0)
    meli_financing_fee_amount = fields.Float(string='Financing fee amount',help="Financiamiento",default=0.0)

    meli_currency_id = fields.Char(string='Currency ML')
#        'buyer': fields.many2one( "mercadolibre.buyers","Buyer"),
#       'meli_seller': fields.text( string='Seller' ),
    meli_shipping_id =  fields.Char('Meli Shipping Id', copy=False)
    meli_shipment = fields.Many2one('mercadolibre.shipment',string='Meli Shipment Obj', index='btree_not_null', copy=False)
    meli_shipment_pdf_file = fields.Binary(string='Pdf File',attachment=True, related="meli_shipment.pdf_file",readonly=True)
    meli_shipment_pdf_filename = fields.Char(string='Pdf Filename',related="meli_shipment.pdf_filename",readonly=True)
    # Zona del receiver (comprador) expuesta en la propia orden para buscar/filtrar/agrupar.
    # Almacenados+indexados desde el envío (mercadolibre.shipment).
    meli_receiver_state = fields.Char(string="ML Receiver Provincia", related="meli_shipment.receiver_state", store=True, index=True, readonly=True)
    meli_receiver_city = fields.Char(string="ML Receiver Localidad", related="meli_shipment.receiver_city", store=True, index=True, readonly=True)
    meli_receiver_neighborhood = fields.Char(string="ML Receiver Barrio", related="meli_shipment.receiver_neighborhood", store=True, index=True, readonly=True)
    meli_receiver_zip_code = fields.Char(string="ML Receiver CP", related="meli_shipment.receiver_zip_code", store=True, index=True, readonly=True)
    meli_shipment_logistic_type = fields.Char(string="Logistic Type",index=True)
    meli_update_forbidden = fields.Boolean(string="Bloqueado para actualizar desde ML",default=False, index=True)
    # [#caso-K03 cliente A, 26.282] Ultimo contacto de factura / entrega que puso la SINCRONIZACION (no el usuario).
    # Si el pedido tiene otro, se cambio a mano y la sincronizacion lo respeta.
    meli_partner_invoice_auto_id = fields.Many2one('res.partner', string="Factura puesta por ML",
        copy=False, readonly=True, ondelete='set null',
        help="Ultimo contacto de factura que puso la sincronizacion de MercadoLibre. Si la direccion "
             "de factura del pedido es otra, se cambio a mano y la sincronizacion no la reemplaza.")
    meli_partner_shipping_auto_id = fields.Many2one('res.partner', string="Entrega puesta por ML",
        copy=False, readonly=True, ondelete='set null',
        help="Ultimo contacto de entrega que puso la sincronizacion de MercadoLibre. Si la direccion "
             "de entrega del pedido es otra, se cambio a mano y la sincronizacion no la reemplaza.")

    meli_handling_limit = fields.Datetime(
        related='meli_shipment.estimated_handling_limit',
        store=True, index=True,
        readonly=True, string="Límite despacho ML")

    meli_handling_limit_status = fields.Selection([
        ('none',    'Sin fecha límite'),
        ('ok',      'En plazo'),
        ('urgent',  'Urgente (< 4 h)'),
        ('overdue', 'Vencido'),
    ], compute='_compute_so_handling_limit_status', store=False,
       string="Estado límite despacho")

    @api.depends('meli_shipment.estimated_handling_limit', 'meli_shipment.estimated_buffering_date')
    def _compute_so_handling_limit_status(self):
        from datetime import timedelta, datetime, time
        now = fields.Datetime.now()
        for rec in self:
            ship = rec.meli_shipment
            # estimated_buffering_date es un DÍA (fields.Date) → comparar al FIN
            # del día para no romper el < contra 'now' (Datetime).
            if ship and ship.estimated_handling_limit:
                ehl = ship.estimated_handling_limit
            elif ship and ship.estimated_buffering_date:
                ehl = datetime.combine(ship.estimated_buffering_date, time.max)
            else:
                ehl = False
            if not ehl:
                rec.meli_handling_limit_status = 'none'
            elif ehl < now:
                rec.meli_handling_limit_status = 'overdue'
            elif ehl < now + timedelta(hours=4):
                rec.meli_handling_limit_status = 'urgent'
            else:
                rec.meli_handling_limit_status = 'ok'

    def _ml_shipping_status(self):

        for ord in self:

            ord.ml_shipping_status = 'draft'

            stats = {
            "draft": 0,
            "waiting": 0,
            "confirmed": 0,
            "assigned": 0,
            "done": 0,
            "cancel": 0,
            }
            for spick in ord.picking_ids:
                if (spick.state in ['draft']):
                    ord.ml_shipping_status = 'draft'
                    stats["draft"]+=1
                    break;
                if (spick.state in ['waiting']):
                    ord.ml_shipping_status = 'waiting'
                    stats["waiting"]+=1
                    break;
                if (spick.state in ['confirmed']):
                    ord.ml_shipping_status = 'confirmed'
                    stats["confirmed"]+=1
                    break;
                if (spick.state in ['assigned']):
                    ord.ml_shipping_status = 'assigned'
                    stats["assigned"]+=1
                    break;
                if (spick.state in ['done']):
                    ord.ml_shipping_status = 'done'
                    stats["done"]+=1
                    continue;
                if (spick.state in ['cancel']):
                    ord.ml_shipping_status = 'cancel'
                    stats["cancel"]+=1
                    break;

            if stats["done"] and (stats["cancel"] or stats["draft"] or stats["waiting"] or stats["assigned"] or stats["confirmed"]):
                ord.ml_shipping_status = 'done_to_verify'




    ml_shipping_status = fields.Selection(selection=[
    ('draft','Entrega Borrador'),
    ('waiting','Entrega Esperando'),
    ('confirmed','Entrega Preparado'),
    ('assigned','Entrega Listo'),
    ('done','Entrega Hecho'),
    ('done_to_verify','Entrega hecha a verificar'),
    ('cancel','Entrega Cancelado'),
    ],compute=_ml_shipping_status)

    # [caso de un cliente] El conector escribe partner_shipping_id DESPUES de confirmar la venta
    # (la direccion de entrega de ML llega con el shipment). Odoo 16 NO propaga ese cambio al
    # grupo de abastecimiento ni a los albaranes abiertos (sale_stock solo agenda una actividad
    # de aviso): el albaran y sus movimientos quedan con el contacto viejo (el comprador).
    # Si despues se agrega una linea al pedido, el movimiento nuevo nace con el contacto nuevo,
    # `stock.move._assign_picking` (stock_move.py:1223) ve contactos distintos y vacia el
    # Contacto del albaran, y `stock.picking.write` propaga ese False a todos sus movimientos.
    # Aca se sincroniza, solo en ventas ML y solo lo que todavia llevaba el valor viejo
    # (un contacto cargado a mano en el albaran no se pisa).
    def write(self, vals):
        old_shipping = {}
        if vals.get('partner_shipping_id'):
            old_shipping = {o.id: o.partner_shipping_id.id for o in self if o.meli_order_id}
        res = super(sale_order, self).write(vals)
        if old_shipping:
            self._meli_sync_shipping_partner_to_stock(old_shipping)
        return res

    def _meli_sync_shipping_partner_to_stock(self, old_shipping):
        for order in self:
            old_id = old_shipping.get(order.id)
            new = order.partner_shipping_id
            if not new or old_id == new.id:
                continue
            try:
                with self.env.cr.savepoint():
                    group = order.procurement_group_id if 'procurement_group_id' in order._fields else False
                    if group and group.partner_id.id == old_id:
                        group.sudo().write({'partner_id': new.id})
                    pickings = order.picking_ids.filtered(
                        lambda p: p.state not in ('done', 'cancel') and p.partner_id.id == old_id)
                    # picking.write(partner_id) propaga el contacto a sus movimientos (stock_picking.py:837)
                    if pickings:
                        pickings.sudo().write({'partner_id': new.id})
                    # movimientos abiertos sin albaran (no los alcanza el write del albaran)
                    loose = order.order_line.move_ids.filtered(
                        lambda m: not m.picking_id and m.state not in ('done', 'cancel')
                        and m.partner_id.id == old_id)
                    if loose:
                        loose.sudo().write({'partner_id': new.id})
            except Exception as e:
                _logger.warning("MELI sync partner_shipping_id -> albaranes SO %s (id=%s): %s",
                                order.name, order.id, e)

    # [#caso-K03 cliente A, 26.282] Direcciones del pedido: la sincronizacion las pone al crear o si estan
    # vacias, y despues solo si siguen siendo las que puso ella. Un cambio manual se respeta.
    # Logica de decision pura en models/address_lock.py (tests/test_address_lock_pure.py).
    _MELI_ADDR_AUTO = {'partner_invoice_id': 'meli_partner_invoice_auto_id',
                       'partner_shipping_id': 'meli_partner_shipping_auto_id'}

    @api.model_create_multi
    def create(self, vals_list):
        orders = super(sale_order, self).create(vals_list)
        for order in orders:
            if not order.meli_order_id:
                continue
            upd = {}
            for fname, auto_f in self._MELI_ADDR_AUTO.items():
                if order[fname] and not order[auto_f]:
                    upd[auto_f] = order[fname].id
            if upd:
                order.write(upd)
        return orders

    def _meli_invoice_contact_fixed(self):
        """True si la venta tiene una factura publicada que no fue revertida entera: su contacto de
        facturacion no cambia.

        Revertida entera = las notas de credito publicadas cubren el total de la factura. No alcanza
        payment_state 'reversed': Odoo tambien lo pone con una nota parcial mas un asiento de ajuste.
        """
        self.ensure_one()
        return bool(self.partner_invoice_id and any(
            not self._meli_invoice_fully_credited(inv) for inv in self.sudo().invoice_ids
            if inv.move_type == 'out_invoice' and inv.state == 'posted'))

    @api.model
    def _meli_invoice_fully_credited(self, inv):
        """Las notas de credito publicadas de `inv` (las hechas desde la factura, por su total, y las
        cargadas aparte, por lo que tienen conciliado con ella) cubren su total?

        La nota que revierte OTRA factura, o hecha desde otra venta, no cuenta: aplicar su saldo a `inv`
        cancela la deuda, no la factura.
        """
        ventas = inv.invoice_line_ids.sale_line_ids.order_id
        def ajena(nota):
            de = nota.invoice_line_ids.sale_line_ids.order_id
            return bool(nota.reversed_entry_id) or bool(de and not de & ventas)
        def notas(moves):
            return moves.filtered(lambda m: m.move_type == 'out_refund' and m.state == 'posted' and m.currency_id == inv.currency_id)
        propias = notas(inv['reversal_move_ids' if 'reversal_move_ids' in inv._fields else 'reversal_move_id'])
        acreditado = sum(propias.mapped('amount_total'))
        aparte = self.env['account.move']
        for part in inv.line_ids.filtered(lambda l: l.account_id.account_type == 'asset_receivable').matched_credit_ids:
            nota = notas(part.credit_move_id.move_id) - propias
            if nota and not ajena(nota):
                aparte |= nota
                acreditado += part.debit_amount_currency
        return bool(propias or aparte) and inv.currency_id.compare_amounts(acreditado, inv.amount_total) >= 0

    meli_billing_conflict = fields.Char(string="Documentos de facturación distintos en el paquete", readonly=True, copy=False,
        help="Las órdenes de este paquete traen documentos de facturación distintos. La venta usa el de la orden de número más bajo.")

    def _meli_check_billing_conflict(self, config=None):
        """Deja a la vista, una sola vez por cada combinacion, que las ordenes de un pack traen documentos distintos."""
        self.ensure_one()
        docs = self.meli_orders._meli_billing_docs()
        text = len(docs) > 1 and "; ".join("%s: %s" % (doc, ", ".join(oids)) for doc, oids in docs.values()) or False
        if (self.meli_billing_conflict or False) == text:
            return
        self.meli_billing_conflict = text
        if text:
            meli_message_post(self, "Las órdenes de este paquete traen documentos de facturación distintos (documento: orden): %s. "
                              "La venta tiene como contacto de facturación a %s. Revisarlo antes de facturar."
                              % (text, self.partner_invoice_id.display_name), config=config)

    def _meli_sync_receiver(self):
        """Receptor que la sincronizacion le puso a la venta. No es partner_invoice_id si alguien lo cambio a
        mano: devolver ese lo registraria como propio y la proxima actualizacion lo pisaria."""
        return self[:1].meli_partner_invoice_auto_id or self[:1].partner_invoice_id

    def _meli_address_locked(self, fname):
        """True si el contacto `fname` (partner_invoice_id / partner_shipping_id) se fijo a mano,
        o si es el de facturacion y la venta ya esta facturada."""
        self.ensure_one()
        if fname == 'partner_invoice_id' and self._meli_invoice_contact_fixed():
            return True
        cur = self[fname]
        edited = bool(fname == 'partner_shipping_id' and cur and cur._meli_address_manually_edited())
        return _meli_addr.order_contact_locked(cur.id, self[self._MELI_ADDR_AUTO[fname]].id,
                                               self.partner_id.id, edited)

    def _meli_merge_ml_addresses(self, vals, invoice_partner=None, shipping_partner=None):
        """Agrega a `vals` la factura / entrega que resolvio ML, respetando un cambio manual.

        self = el pedido existente (1 registro) o vacio si se va a crear.
        """
        targets = (('partner_invoice_id', invoice_partner), ('partner_shipping_id', shipping_partner))
        order = self[:1]
        for fname, ml in targets:
            ml_id = ml.id if ml else False
            if not order:
                if ml_id:
                    vals[fname] = ml_id
                continue
            auto_f = self._MELI_ADDR_AUTO[fname]
            cur = order[fname]
            edited = bool(fname == 'partner_shipping_id' and cur and cur._meli_address_manually_edited())
            if fname == 'partner_invoice_id' and ml_id and ml_id != cur.id and order._meli_invoice_contact_fixed():
                vals.pop(fname, None)
                _logger.info("MELI SO %s (id=%s): ya facturada, conserva el contacto de facturacion id=%s (no id=%s)",
                             order.name, order.id, cur.id, ml_id)
                if 'partner_id' in vals:
                    vals[fname] = cur.id  # es compute sobre partner_id
                continue
            decision = _meli_addr.decide_order_contact(False, cur.id, order[auto_f].id,
                                                       order.partner_id.id, ml_id, edited)
            if decision == _meli_addr.WRITE:
                vals[fname] = ml_id
                vals[auto_f] = ml_id
            elif decision == _meli_addr.SAME:
                vals.pop(fname, None)
                if order[auto_f].id != ml_id:
                    vals[auto_f] = ml_id
            elif decision == _meli_addr.MANUAL:
                vals.pop(fname, None)
                _logger.info("MELI #caso-K03 SO %s (id=%s): %s cambiado a mano (id=%s), no se reemplaza por id=%s",
                             order.name, order.id, fname, cur.id, ml_id)
            if 'partner_id' in vals and fname not in vals and cur:
                # partner_invoice_id / partner_shipping_id son compute sobre partner_id: si la
                # sincronizacion escribe partner_id, se re-manda el valor actual para que no se recalcule.
                vals[fname] = cur.id
        if order and order._meli_invoice_contact_fixed():
            # ya facturada: tampoco cambian el cliente ni la posicion fiscal (compute sobre las direcciones)
            vals.pop('partner_id', None)
            vals['fiscal_position_id'] = order.fiscal_position_id.id
        return vals

    def _prepare_confirmation_values(self):
        """[caso de un cliente] En ventas de ML se conserva la fecha de la venta de ML.

        Odoo pone `date_order = now()` al confirmar y con esa fecha calcula el `date_deadline` de
        los movimientos de entrega. Despues la re-sincronizacion vuelve a escribir la fecha de ML
        (prepare_ml_order_vals: date_closed/date_created). Resultado: los movimientos originales
        quedan con el deadline de la CONFIRMACION y cualquier cambio posterior de la venta
        (reemplazar un producto sin stock: cantidad 1 -> 0 + linea nueva) genera movimientos con
        el deadline de la fecha de ML. `date_deadline` es campo de fusion de stock.move, asi que el
        movimiento negativo NO se absorbe en el original y Odoo lo convierte en devolucion:
        RET + 2 transferencias internas "A procesar" (9 de 9 pedidos del ticket un caso).
        Si todas las ventas a confirmar son de ML y ya tienen fecha, no se toca `date_order`.
        """
        vals = super(sale_order, self)._prepare_confirmation_values()
        if self and all(o.meli_order_id and o.date_order for o in self):
            vals.pop('date_order', None)
        return vals

    def action_confirm(self):
        #_logger.info("meli order action_confirm: " + str(self.mapped("name")) )
        res = super(sale_order,self).action_confirm()
        try:
            for order in self:
                if(order.meli_order_id):
                    for line in order.order_line:
                        if ((line.is_delivery and line.price_unit<=0.0) and line.qty_to_invoice>0):
                            #_logger.info(line)
                            line.write({ "qty_to_invoice": 0.0 })
                            #_logger.info(line.qty_to_invoice)
                            pass;
        except:
            pass;

        try:
            company = self.env.user.company_id
            #_logger.info(Company: "+str(company))
            #_logger.info(Order done: company.mercadolibre_cron_post_update_stock: "+str(company.mercadolibre_cron_post_update_stock))
            #for order in self:
            #    for line in order.order_line:
            #        if (company.mercadolibre_cron_post_update_stock):
            #            if line.product_id and line.product_id.meli_id and line.product_id.meli_pub:
            #                _logger.info("Order done: product_post_stock: "+str(line.product_id.meli_id))
            #                #line.product_id.product_post_stock()
        except:
            pass;
        return res

    def action_done(self):
        #_logger.info(meli order action done: " + str(self.mapped("name")) )
        res = super(sale_order,self).action_done()
        try:
            for order in self:
                if(order.meli_order_id):
                    for line in order.order_line:
                        if ((line.is_delivery and line.price_unit<=0.0) and line.qty_to_invoice>0):
                            #_logger.info(line)
                            line.write({ "qty_to_invoice": 0.0 })
                            #_logger.info(line.qty_to_invoice)
                            pass;
        except:
            pass;

        try:
            company = self.env.user.company_id
            #_logger.info(Company: "+str(company))
            #_logger.info(Order done: company.mercadolibre_cron_post_update_stock: "+str(company.mercadolibre_cron_post_update_stock))
            #for order in self:
            #    for line in order.order_line:
            #        if (company.mercadolibre_cron_post_update_stock):
            #            if line.product_id and line.product_id.meli_id and line.product_id.meli_pub:
            #                #_logger.info(Order done: product_post_stock: "+str(line.product_id.meli_id))
            #                line.product_id.product_post_stock()
        except:
            pass;
        return res

    def _get_meli_invoices(self):
        invoices = self.env[acc_inv_model].search([('origin','=',self.name)])
        #_logger.info("_get_meli_invoices")
        #_logger.info(self)
        #_logger.info(invoices)
        if invoices:
            return invoices[0]
        return None

    def _meli_shipping_missing_in_paid(self, config=None):
        """un caso (un cliente) + un caso (un cliente) - Flete del comprador que NO esta dentro de
        meli_paid_amount, con el MISMO numero que lleva la linea de envio.

        un caso: en ordenes ME2 donde el pago no trae shipping_amount, ML informa paid_amount
        SIN el envio. un caso: en ordenes ME1 el pago SI trae shipping_amount y paid_amount
        TAMPOCO lo incluye (paid == total de items). En los dos casos la linea lleva el flete
        y el importe a facturar tiene que llevarlo; si no, la linea y lo cobrable no cierran
        y cada camino resuelve distinto (vaiven de la linea / "Condition not met").
        El criterio vive en receiver_cost.shipping_missing_in_paid (puro, con test)."""
        self.ensure_one()
        shipment = "meli_shipment" in self._fields and self.meli_shipment
        morder = self.meli_orders[:1]
        if not shipment or not morder:
            return 0.0
        return _meli_shipping_missing_in_paid_pure(
            buyer=shipment._meli_buyer_shipping_amount(morder, config=config),
            paid=self.meli_paid_amount,
            total=self.meli_total_amount,
            coupon=self.meli_coupon_amount,
            payment_shipping=morder.payments_shipment_amount,
            n_orders=len(self.meli_orders),
        )

    def _meli_so_buyer_shipping(self):
        """26.229 - Envío que pagó el COMPRADOR, a nivel venta (>= 0). Sin red.

        `meli_shipping_amount` de la venta sólo lo llena mercadolibre.shipment.fetch_shipment
        en un camino (orden sin pack que encuentra su venta). En cross_docking quedaba
        en 0 aunque el pago lo traía (p. ej. 152 + 85 de envío = 237) y la venta
        figuraba "Incompleta". Si la venta no lo tiene, se toma de los pagos APROBADOS de sus
        órdenes ML (mismo dato que ya usa meli_oerp_accounting para fulfillment).
        Se usa en lecturas (meli_confirm_ready, importe exacto); la ruta 'never' de
        meli_amount_to_invoice sigue restando meli_shipping_amount como antes."""
        self.ensure_one()
        ship = self.meli_shipping_amount or 0.0
        if ship > 0.0:
            return ship
        total = 0.0
        for morder in self.meli_orders:
            for pay in morder.payments:
                if pay.status == 'approved':
                    total += pay.shipping_amount or 0.0
        return max(total, 0.0)

    def _meli_sale_ml_orders(self):
        """26.250: órdenes ML de la venta (many2many meli_orders + las que apuntan a ella)."""
        self.ensure_one()
        return self.meli_orders | self.env['mercadolibre.orders'].search([('sale_order', '=', self.id)])

    def _meli_pack_alive_orders(self):
        """26.250: en una venta de CARRITO con 2+ órdenes ML, las órdenes que NO están canceladas.
        Vacío si la venta tiene una sola orden ML."""
        self.ensure_one()
        morders = self._meli_sale_ml_orders()
        if len(morders) < 2:
            return morders.browse()
        return morders.filtered(lambda m: (m.status or '') != 'cancelled')

    def _meli_cancel_hold_partial_pack(self, cancel_msg, order_json=None, config=None):
        """26.250 (#caso-K13 riesgo 3): ML canceló UNA orden de un carrito y otras siguen vigentes.
        Antes se cancelaba la venta ENTERA (con devoluciones y facturas de las órdenes vivas).
        Ahora no se cancela: nota única en la venta. Cuando ML cancela la última orden viva, la
        venta sigue el camino de cancelación de siempre. pack_splitted y la acción manual quedan afuera.
        :return: True si retuvo (no hay que cancelar)."""
        self.ensure_one()
        if self.env.context.get('meli_cancel_ignore_partial_pack'):
            return False
        if self._meli_cancel_is_pack_splitted(order_json=order_json):
            return False
        alive = self._meli_pack_alive_orders()
        if not alive:
            return False
        alive_ids = sorted(str(a.order_id) for a in alive)
        _logger.info("meli_cancel %s: carrito PARCIAL, no se cancela la venta (vigentes: %s)", self.name, alive_ids)
        meli_message_post(
            self,
            "MercadoLibre canceló una orden de este carrito, pero %d orden(es) siguen vigentes (%s). No se "
            "canceló la venta completa: revise las líneas y la entrega de la orden cancelada. Motivo ML: %s" % (
                len(alive_ids), ", ".join(alive_ids), cancel_msg),
            config=config, once_key="cancel-pack-parcial-%s-%s" % (self.id, "-".join(alive_ids)))
        return True

    def _meli_pack_sync_cancelled(self, order_json=None):
        """26.229 - Venta de un PACK: si TODAS sus órdenes ML están canceladas y la venta
        todavía no lo refleja, escribe meli_status='cancelled' + motivo/fecha de la orden que
        llega (order_json). Devuelve True si escribió. No cancela nada por sí misma: lo hace el
        camino de siempre (confirm_ml / meli_cancel_with_detail) que corre a continuación.
        Con una sola orden ML no hace nada (esa venta ya recibe el estado de su orden)."""
        self.ensure_one()
        morders = self._meli_sale_ml_orders()
        if not morders or self.meli_status == "cancelled":
            return False
        if len(morders) < 2 and str(self.meli_order_id or '') in ('', str(morders.order_id or '')):
            # 26.250: venta de UNA orden ML (no carrito): recibe el estado por su propio camino.
            # Un CARRITO con una sola orden (meli_order_id = pack_id) sí entra: orders_update_order_json
            # no la encuentra por order_id y su meli_status no se escribía (#caso-K13, carritos 2026-09).
            return False
        if not all((m.status or '') == 'cancelled' for m in morders):
            return False
        vals = {'meli_status': 'cancelled'}
        if order_json and order_json.get('status') == 'cancelled':
            # Mismos campos y formato que prepare_sale_order_vals (sin pasar por la cadena de
            # overrides, que exige config de cuenta/stock).
            cancel_detail = order_json.get("cancel_detail") or {}
            detail = order_json.get("status_detail") or ''
            if cancel_detail:
                detail += " | %s: %s (solicitado por: %s, fecha: %s)" % (
                    cancel_detail.get("code", ""), cancel_detail.get("description", ""),
                    cancel_detail.get("requested_by", ""), cancel_detail.get("date", ""))
            vals['meli_status_detail'] = detail
            if 'meli_cancel_reason_code' in self._fields:
                vals['meli_cancel_reason_code'] = cancel_detail.get("code") or ''
            if 'meli_cancel_date' in self._fields and cancel_detail.get("date"):
                vals['meli_cancel_date'] = ml_datetime(cancel_detail.get("date")) or False
        self.write(vals)
        _logger.info("MELI: pack %s -- las %d ordenes ML estan canceladas: la venta pasa a meli_status=cancelled",
                     self.name, len(morders))
        return True

    def meli_amount_to_invoice( self, meli=None, config=None ):
        """Importe a facturar segun lo que pago el comprador.

        26.229 (cupon + descuento del vendedor): el calculo de siempre
        (_meli_amount_to_invoice_legacy) resta el descuento del vendedor del pago aunque ya este
        restado en el precio de la linea, topado por el cupon. Caso real:
        linea 399,99 - 60,99 = 339; pagado 388,18 (= 339 + 49,18 de envio del comprador);
        cupon 16,95 -> 388,18 - 16,95 = 371,23 contra 339.
        Solo cuando la VENTA prueba que el descuento ya esta en la linea
        (amount_total == meli_total_amount - descuento) y el calculo de siempre NO cuadra, se toma
        la interpretacion exacta del pago SIN volver a restar el descuento: pagado - s, s en
        {0, envio del comprador}, a menos de 1,0 del total. Sin esa evidencia, o si el calculo de
        siempre ya cuadra, o si nada cuadra: el calculo de siempre, sin cambios.
        """
        legacy = self._meli_amount_to_invoice_legacy(meli=meli, config=config)
        try:
            if len(self) != 1 or not config:
                return legacy
            total_config = ("mercadolibre_order_total_config" in config._fields) and config.mercadolibre_order_total_config
            if total_config not in ('paid_amount', 'transaction_amount'):
                return legacy
            tol = 1.0
            target = self.amount_total or 0.0
            disc = self.meli_discount_seller_amount or 0.0
            gross = self.meli_total_amount or 0.0
            paid = self.meli_paid_amount or 0.0
            if paid <= 0.0 or target <= 0.0 or disc <= 0.0 or gross <= 0.0 or abs((gross - disc) - target) >= tol:
                return legacy
            ship = self._meli_so_buyer_shipping()
            _legacy = float(legacy or 0.0)
            if _legacy > 0.0 and (abs(_legacy - target) < tol or (ship > 0.0 and abs(_legacy - ship - target) < tol)):
                return legacy
            including = ("mercadolibre_including_shipping_cost" in config._fields
                         and config.mercadolibre_including_shipping_cost) or "always"
            ships = [0.0, ship] if (including == "never" and ship > 0.0) else [0.0]
            best = None
            for _s in ships:
                value = paid - _s
                score = abs(value - target)
                if including != "never" and ship > 0.0:
                    score = min(score, abs(value - ship - target))
                if best is None or score < best[0]:
                    best = (score, value)
            if best and best[0] < tol and abs(best[1] - _legacy) >= 0.005:
                _logger.info(
                    "MELI amount_to_invoice %s: el descuento del vendedor %.2f ya esta en la linea (ML %.2f -> venta %.2f); "
                    "calculo de siempre %.2f, se usa %.2f (pagado %.2f, cupon %.2f, envio %.2f)",
                    self.name, disc, gross, target, _legacy, best[1], paid,
                    self.meli_coupon_amount or 0.0, ship)
                return best[1]
        except Exception as e:
            _logger.warning("MELI amount_to_invoice %s: interpretacion exacta fallo (%s); se usa el calculo de siempre",
                            self.name, e)
        return legacy

    def _meli_amount_to_invoice_legacy( self, meli=None, config=None ):

        total_config = (config and "mercadolibre_order_total_config" in config._fields) and config.mercadolibre_order_total_config

        meli_ord = None
        meli_shipment = None

        if self.meli_orders:
            meli_ord = self.meli_orders[0]
            meli_shipment = self.meli_shipment

        if not config or not total_config:
            return self.meli_total_amount;

        including_shipping_cost = "mercadolibre_including_shipping_cost" in config._fields and config.mercadolibre_including_shipping_cost
        including_shipping_cost = including_shipping_cost or "always"


        if total_config in ['manual']:
            #resolve always as conflict
            return 0

        seller_discount = self.meli_discount_seller_amount or 0.0
        _coupon_cap = self.meli_coupon_amount or 0.0
        # /orders/{id}/discounts amounts.seller has two meanings depending on the order:
        # (A) List-price reduction already reflected in SO unit_price → over-deduction:
        #     (meli_paid_amount - seller_discount) falls BELOW so.amount_total.
        #     Cap at coupon_amount to avoid under-invoicing.
        # (B) Legitimate seller-absorbed discount not in SO unit_price →
        #     (meli_paid_amount - seller_discount) is ABOVE or near so.amount_total.
        #     No cap needed; the tolerance in confirm_ml/meli_create_invoice covers the rest.
        # Distinguish by result: cap only when uncapped amount_to_invoice < so.amount_total.
        if _coupon_cap > 0 and self.amount_total > 0:
            _uncapped = (self.meli_paid_amount or 0.0) - seller_discount
            if _uncapped < self.amount_total:
                seller_discount = min(seller_discount, _coupon_cap)

        if total_config in ['manual_conflict']:

            if abs(self.meli_total_amount - self.meli_paid_amount + self.meli_coupon_amount)<1.0:
                if ( meli_shipment and meli_shipment.shipping_cost>0 and meli_shipment.shipping_list_cost>0 ):
                    return 0
                return (self.meli_paid_amount - seller_discount)
            else:
                #conflict if do not match
                if ( meli_shipment and meli_shipment.shipping_cost>0 and meli_shipment.shipping_list_cost>0 ):
                    if ( self.meli_total_amount + self.meli_shipping_cost - self.meli_paid_amount )<1.0:
                        return (self.meli_paid_amount - seller_discount)
                return 0

        if total_config in ['paid_amount','transaction_amount']:

            if (including_shipping_cost=="never"):
                return (self.meli_paid_amount - seller_discount - self.meli_shipping_amount)

            # un caso: si ML no incluyo el envio que pago el comprador en paid_amount, se suma
            # (la linea de envio lo lleva, ver mercadolibre.shipment._meli_buyer_shipping_amount).
            return (self.meli_paid_amount - seller_discount
                    + self._meli_shipping_missing_in_paid(config=config))

        if total_config in ['total_amount']:
            return self.meli_total_amount

        return 0

    def meli_confirm_order( self, meli=None, config=None ):
        res = {}

        if ( self.meli_status=="paid" and self.state in ('draft','sent')):

            #_logger.info(paid_confirm ok! confirming sale")

            if (self.is_pricelist_meli( meli=meli, config=config)):
                #_logger.info("Action confirm!!")
                res = self._meli_action_confirm_safe( config=config ) or {}

        return res

    # ------------------------------------------------------------------
    # un caso (un cliente): confirmación atómica.
    # action_confirm() escribe state='sale' y DESPUÉS lanza el abastecimiento.
    # Si el abastecimiento falla (p.ej. regla "mts_else_mto" sin existencia que
    # pasa a COMPRAR y la compra no encuentra precio de proveedor), la excepción
    # la atrapaba confirm_ml SIN rollback: la venta quedaba 'sale' con el
    # stock.move en 'draft' y SIN albarán, en silencio (sólo log).
    # Ahora la confirmación va dentro de un savepoint: si falla, vuelve a
    # cotización, se avisa UNA vez en el chatter con el motivo y el producto, y
    # se devuelve {'error': ...} como antes. Es compatible con MeliCommit
    # (flush_all, no commitea) y el reintento del cron vuelve a entrar acá.
    # Nada de red adentro del savepoint: sólo ORM local.
    # ------------------------------------------------------------------
    _MELI_PG_CONCURRENCY_CODES = ('40001', '40P01', '55P03')

    def _meli_action_confirm_safe(self, config=None):
        self.ensure_one()
        # un caso: modo "Venta sin existencia al confirmar". 'confirm' (default) = el
        # camino de siempre (26.165), sin ninguna lectura extra de stock.
        no_stock_mode = self._meli_no_stock_mode(config=config)
        if no_stock_mode == 'quotation':
            blocked = self._meli_confirm_block_no_stock(config=config)
            if blocked:
                return blocked
        try:
            with self.env.cr.savepoint():
                self.action_confirm()
        except Exception as e:
            if getattr(e, 'pgcode', None) in self._MELI_PG_CONCURRENCY_CODES:
                # Transitorio (lock/serialización): sin aviso al usuario, el cron reintenta.
                _logger.warning("MELI confirm (savepoint) concurrency error on SO id=%s: %s", self.id, e)
                return {'error': str(e)}
            if no_stock_mode == 'waiting':
                waiting_res = self._meli_confirm_waiting_retry(e, config=config)
                if waiting_res is not None:
                    return waiting_res
            detail = self._meli_exception_text(e)
            reason = self._meli_confirm_failure_message(detail)
            _logger.warning("MELI confirm (savepoint) FAILED on SO %s (id=%s), queda cotizacion: %s",
                            self.name, self.id, detail)
            try:
                meli_message_post(self, reason, config=config,
                                  once_key="confirm-fail-%s-%s" % (self.id, self._meli_short_hash(detail)))
            except Exception as post_err:
                _logger.error("MELI confirm: no se pudo postear el aviso en SO id=%s: %s", self.id, post_err)
            return {'error': reason}
        return {}

    @staticmethod
    def _meli_exception_text(e):
        args = getattr(e, 'args', None)
        if args and isinstance(args[0], str):
            return args[0]
        return str(e)

    @staticmethod
    def _meli_short_hash(text):
        import hashlib
        return hashlib.md5((text or '').encode('utf-8')).hexdigest()[:10]

    def _meli_product_is_storable(self, product):
        if 'is_storable' in product._fields:
            return bool(product.is_storable)
        return product.type == 'product'

    def _meli_confirm_problem_products(self):
        """Lee (sin escribir) qué productos de la venta no tienen existencia libre
        en el almacén de la venta, y cuáles de ésos tampoco tienen un proveedor
        seleccionable para la cantidad pedida. Devuelve (sin_stock, sin_proveedor)."""
        sin_stock, sin_proveedor = [], []
        wh = self.warehouse_id
        for line in self.order_line:
            product = line.product_id
            if not product or getattr(line, 'display_type', False) or getattr(line, 'is_delivery', False):
                continue
            if not self._meli_product_is_storable(product):
                continue
            # 19.0 renombró sale.order.line.product_uom -> product_uom_id
            line_uom = ('product_uom_id' in line._fields and line.product_uom_id) or \
                       ('product_uom' in line._fields and line.product_uom) or product.uom_id
            try:
                qty = line_uom._compute_quantity(line.product_uom_qty, product.uom_id)
            except Exception:
                qty = line.product_uom_qty
            ctx = {}
            if wh:
                ctx = {'warehouse': wh.id, 'warehouse_id': wh.id}
            free = product.with_context(**ctx).free_qty
            if free >= qty:
                continue
            sin_stock.append(product)
            if 'seller_ids' in product._fields:
                seller = False
                try:
                    seller = product.with_company(self.company_id)._select_seller(
                        quantity=qty, uom_id=product.uom_id, date=fields.Date.context_today(self))
                except Exception:
                    seller = product.seller_ids[:1]
                if not seller:
                    sin_proveedor.append(product)
        return sin_stock, sin_proveedor

    def _meli_confirm_failure_message(self, detail, prefix="No se pudo confirmar la venta",
                                      suffix=" La venta queda como cotización; para confirmarla hace falta existencia o un precio de proveedor válido (o una ruta que no compre)."):
        try:
            sin_stock, sin_proveedor = self._meli_confirm_problem_products()
        except Exception as e:
            _logger.warning("MELI confirm: no se pudieron leer los productos de SO id=%s: %s", self.id, e)
            sin_stock, sin_proveedor = [], []
        names = lambda prods: ", ".join(p.display_name for p in prods)
        if sin_proveedor:
            if len(sin_proveedor) == 1:
                msg = "%s: el producto %s no tiene existencia y no tiene un precio de proveedor válido para generar la compra." % (prefix, names(sin_proveedor))
            else:
                msg = "%s: los productos %s no tienen existencia y no tienen un precio de proveedor válido para generar la compra." % (prefix, names(sin_proveedor))
        elif sin_stock:
            msg = "%s: falló el abastecimiento de %s (sin existencia en el almacén de la venta)." % (prefix, names(sin_stock))
        else:
            msg = "%s." % prefix
        msg += "%s Detalle: %s" % (suffix or "", detail or '-')
        return msg

    # ------------------------------------------------------------------
    # un caso (un cliente, 30-sep-2026): venta ML sin existencia.
    # `mercadolibre_order_confirm_no_stock_mode` (cuenta + gemelo en compañía,
    # mismo default 'confirm'):
    #   confirm   -> camino 26.165 (un caso): si el abastecimiento falla, cotización + aviso.
    #   waiting   -> confirma SIEMPRE con albarán: si falla la COMPRA (mts_else_mto sin
    #                proveedor), reintenta en savepoint con los moves de salida de esos
    #                productos en make_to_stock (contexto `meli_force_mts_product_ids`,
    #                ver stock_move.py) => salida "En espera" + aviso UNA vez.
    #   quotation -> sin existencia libre no llama a action_confirm: queda cotización
    #                + aviso UNA vez con producto y faltante; la próxima pasada confirma.
    # Sólo ORM local, nada de red. Lo que no es almacenable (servicios, consumibles),
    # la triangulación (ruta dropship o referencia DSTR_) no se considera; los kits se
    # miran por sus componentes.
    # ------------------------------------------------------------------
    _MELI_NO_STOCK_MODES = ('confirm', 'waiting', 'quotation')

    def _meli_no_stock_mode(self, config=None):
        try:
            mode = self._meli_cancel_setting('mercadolibre_order_confirm_no_stock_mode', 'confirm',
                                             config=self._meli_cancel_config(config))
        except Exception as e:
            _logger.warning("MELI confirm: no se pudo leer mercadolibre_order_confirm_no_stock_mode (SO id=%s): %s",
                            self.id, e)
            mode = 'confirm'
        return mode if mode in self._MELI_NO_STOCK_MODES else 'confirm'

    def _meli_is_dropship_line(self, line, product):
        """Triangulación: referencia DSTR_ (convención de caso-K13) o una ruta de la línea /
        producto / categoría con una regla que entrega directo al cliente desde el
        proveedor (la ruta Dropship estándar: action 'buy' con destino cliente)."""
        if (product.default_code or '').upper().startswith('DSTR_'):
            return True
        routes = product.route_ids
        if 'route_id' in line._fields and line.route_id:
            routes = routes | line.route_id
        if product.categ_id and 'total_route_ids' in product.categ_id._fields:
            routes = routes | product.categ_id.total_route_ids
        for rule in routes.rule_ids:
            if rule.location_dest_id.usage == 'customer' and (
                    rule.action == 'buy' or rule.location_src_id.usage == 'supplier'):
                return True
        return False

    def _meli_kit_components(self, product, qty):
        """Si `product` es un kit (mrp, BoM tipo phantom) devuelve [(componente, cantidad en
        su UdM)] para `qty` (UdM del producto). None si no es kit o no se pudo explotar."""
        if 'is_kits' not in product._fields or not product.is_kits or 'mrp.bom' not in self.env:
            return None
        try:
            boms = self.env['mrp.bom']._bom_find(product, company_id=self.company_id.id, bom_type='phantom')
            bom = boms.get(product) if isinstance(boms, dict) else boms[:1]
            if not bom:
                return None
            factor = product.uom_id._compute_quantity(qty, bom.product_uom_id) / (bom.product_qty or 1.0)
            _boms, lines = bom.explode(product, factor)
            return [(bl.product_id, bl.product_uom_id._compute_quantity(data['qty'], bl.product_id.uom_id))
                    for bl, data in lines]
        except Exception as e:
            _logger.warning("MELI confirm: no se pudo explotar el kit %s (SO id=%s): %s", product.display_name, self.id, e)
            return None

    def _meli_confirm_stock_shortages(self):
        """Lee (sin escribir) los faltantes de existencia LIBRE en el almacén de la venta.
        Devuelve [(product, necesario, libre, faltante)] en la UdM del producto, agregando
        las líneas del mismo producto."""
        needed = {}
        order = []
        for line in self.order_line:
            product = line.product_id
            if not product or getattr(line, 'display_type', False) or getattr(line, 'is_delivery', False):
                continue
            if self._meli_is_dropship_line(line, product):
                continue
            line_uom = ('product_uom_id' in line._fields and line.product_uom_id) or \
                       ('product_uom' in line._fields and line.product_uom) or product.uom_id
            try:
                qty = line_uom._compute_quantity(line.product_uom_qty, product.uom_id)
            except Exception:
                qty = line.product_uom_qty
            items = self._meli_kit_components(product, qty)
            if items is None:
                items = [(product, qty)]
            for comp, comp_qty in items:
                if not comp or not self._meli_product_is_storable(comp):
                    continue
                if comp.id not in needed:
                    needed[comp.id] = [comp, 0.0]
                    order.append(comp.id)
                needed[comp.id][1] += comp_qty
        ctx = {}
        wh = self.warehouse_id
        if wh:
            ctx = {'warehouse': wh.id, 'warehouse_id': wh.id}
        from odoo.tools import float_compare as _meli_float_compare
        shortages = []
        for pid in order:
            comp, qty = needed[pid]
            free = comp.with_context(**ctx).free_qty
            rounding = comp.uom_id.rounding or 0.01
            if _meli_float_compare(free, qty, precision_rounding=rounding) >= 0:
                continue
            missing = qty - max(free, 0.0)
            shortages.append((comp, qty, free, missing))
        return shortages

    @staticmethod
    def _meli_fmt_qty(qty):
        return ("%.4f" % qty).rstrip('0').rstrip('.')

    def _meli_confirm_block_no_stock(self, config=None):
        """Modo 'quotation': si falta existencia, NO confirma. Devuelve {'error': ...} o {}."""
        try:
            shortages = self._meli_confirm_stock_shortages()
        except Exception as e:
            # Si no se puede medir, no se bloquea: se sigue con la confirmación de siempre.
            _logger.warning("MELI confirm: no se pudo medir la existencia de SO id=%s: %s", self.id, e)
            return {}
        if not shortages:
            return {}
        parts = ["%s (pedido %s %s, disponible %s, faltan %s)" % (
            p.display_name, self._meli_fmt_qty(need), p.uom_id.name,
            self._meli_fmt_qty(max(free, 0.0)), self._meli_fmt_qty(missing))
            for p, need, free, missing in shortages]
        msg = ("Venta no confirmada: sin existencia suficiente en el almacén %s para %s. "
               "Queda como cotización y se confirma sola en la próxima sincronización cuando haya "
               "existencia (opción de la cuenta 'Venta sin existencia al confirmar').") % (
            self.warehouse_id.display_name or '-', "; ".join(parts))
        key_src = "|".join("%s:%s" % (p.id, self._meli_fmt_qty(missing)) for p, _n, _f, missing in shortages)
        _logger.info("MELI confirm: SO %s (id=%s) sin existencia, queda cotizacion: %s", self.name, self.id, key_src)
        try:
            meli_message_post(self, msg, config=config,
                              once_key="confirm-nostock-%s-%s" % (self.id, self._meli_short_hash(key_src)))
        except Exception as post_err:
            _logger.error("MELI confirm: no se pudo postear el aviso sin existencia en SO id=%s: %s", self.id, post_err)
        return {'error': msg}

    def _meli_storable_products_without_seller(self):
        """Almacenables de la venta (sin triangulación) que no tienen un proveedor
        seleccionable para la cantidad pedida. Sólo lectura."""
        out = []
        for line in self.order_line:
            product = line.product_id
            if not product or getattr(line, 'display_type', False) or getattr(line, 'is_delivery', False):
                continue
            if not self._meli_product_is_storable(product) or self._meli_is_dropship_line(line, product):
                continue
            if 'seller_ids' not in product._fields or product in out:
                continue
            try:
                seller = product.with_company(self.company_id)._select_seller(
                    quantity=line.product_uom_qty, uom_id=product.uom_id,
                    date=fields.Date.context_today(self))
            except Exception:
                seller = product.seller_ids[:1]
            if not seller:
                out.append(product)
        return out

    def _meli_confirm_waiting_retry(self, first_error, config=None):
        """Modo 'waiting': la confirmación normal falló. Reintenta con los productos sin
        existencia en make_to_stock (no dispara la compra imposible) => la salida queda
        'En espera'. Devuelve {} si confirmó, None si tampoco pudo (sigue el camino un caso)."""
        try:
            sin_stock, sin_proveedor = self._meli_confirm_problem_products()
        except Exception as e:
            _logger.warning("MELI confirm waiting: no se pudieron leer los productos de SO id=%s: %s", self.id, e)
            return None
        forced = sin_proveedor or sin_stock
        sin_compra = False
        if not forced:
            # 26.171 (E1): ruta MTO PURA ("make_to_order"): compra SIEMPRE, aunque haya
            # existencia. Si el producto tiene existencia pero no proveedor, la compra
            # falla igual: se fuerzan los almacenables sin proveedor (se abastecen de la
            # existencia del almacén en vez de comprar).
            try:
                forced = self._meli_storable_products_without_seller()
            except Exception as e:
                _logger.warning("MELI confirm waiting: no se pudieron leer los proveedores de SO id=%s: %s", self.id, e)
                forced = []
            sin_compra = bool(forced)
        if not forced:
            return None
        forced_ids = tuple(sorted(set(p.id for p in forced)))
        try:
            with self.env.cr.savepoint():
                self.with_context(meli_force_mts_product_ids=forced_ids).action_confirm()
                # Nunca venta confirmada SIN albarán.
                if self._meli_draft_moves_without_picking():
                    raise UserError(_("quedaron movimientos sin albarán"))
        except Exception as e2:
            _logger.warning("MELI confirm waiting: reintento en make_to_stock FALLÓ en SO %s (id=%s): %s",
                            self.name, self.id, self._meli_exception_text(e2))
            return None
        names = ", ".join(p.display_name for p in forced)
        if sin_compra:
            msg = ("Venta confirmada sin generar la compra de %s (no tiene un precio de proveedor válido): "
                   "la salida se abastece de la existencia del almacén.") % names
        elif sin_proveedor:
            msg = ("Venta confirmada sin generar la compra de %s (no tiene un precio de proveedor válido): "
                   "la salida queda en espera de existencia.") % names
        else:
            msg = ("Venta confirmada: no se pudo abastecer %s, la salida queda en espera de existencia. "
                   "Detalle: %s") % (names, self._meli_exception_text(first_error) or '-')
        _logger.info("MELI confirm waiting: SO %s (id=%s) confirmada con salida en espera (%s)",
                     self.name, self.id, names)
        try:
            meli_message_post(self, msg, config=config,
                              once_key="confirm-waiting-%s-%s" % (self.id, self._meli_short_hash(
                                  ",".join(str(i) for i in forced_ids))))
        except Exception as post_err:
            _logger.error("MELI confirm waiting: no se pudo postear el aviso en SO id=%s: %s", self.id, post_err)
        return {}

    def meli_create_invoice( self, meli=None, config=None):
        _logger.info("Meli Base meli_create_invoice")
        res = {}
        if self.state in ['sale','done']:
            #_logger.info(paid_confirm with invoice ok! create invoice")
            self.action_invoice_create()
        return res

    def _meli_validate_picking(self, spick, cancel_backorder=False):
        """Valida UN picking hasta `done`, resolviendo los wizards que devuelve
        `button_validate()` segun la version del core.

        Es el cuerpo que vivia DENTRO de meli_deliver(), extraido tal cual (de
        ahi viene probado en produccion) para que lo compartan dos caminos:
          * la ENTREGA automatica (meli_deliver), y
          * la VALIDACION DE LA DEVOLUCION que se crea al cancelar
            (_meli_return_done_pickings -- OLA 1.2 del mapeo de cancelaciones).
        Una sola copia del manejo de stock.immediate.transfer /
        stock.backorder.confirmation: si un core cambia el wizard, se arregla
        aca y sirve a las dos.

        NO atrapa excepciones a proposito: el llamador decide que hacer con el
        error (meli_deliver lo guarda en `res`, la devolucion lo postea en el
        chatter). Devuelve True si el picking quedo en `done`.
        """
        #Confirmar el picking si aún no está confirmado
        if spick.state == 'draft':
            spick.action_confirm()

        #Asignar existencias (reserva y crea move_line_ids)
        if (spick.state in ['confirmed','partially_available','waiting','draft']):
            spick.action_assign()

        #Marcar qty_done = product_uom_qty en todas las líneas
        if spick.move_line_ids:
            stock_picking_set_quantities(picking=spick)

        #Validar el picking para mover físicamente y generar valoración
        if spick.state == 'assigned':
            action = spick.button_validate()

            # Wizard de transferencia inmediata (stock.immediate.transfer)
            if isinstance(action, dict) and action.get('res_model') == 'stock.immediate.transfer':
                Immediate = self.env['stock.immediate.transfer'].sudo()
                wiz = action.get('res_id') and Immediate.browse(action['res_id']).exists()
                if not wiz:
                    # Fallback: crear wizard si por alguna razón no vino res_id
                    wiz = Immediate.create({'pick_ids': [(6, 0, [spick.id])]})
                # En v15+ process() mira button_validate_picking_ids en el contexto
                wiz.with_context(button_validate_picking_ids=spick.ids).process()

            # Wizard de backorder (stock.backorder.confirmation)
            if isinstance(action, dict) and action.get('res_model') == 'stock.backorder.confirmation':
                Backorder = self.env['stock.backorder.confirmation'].sudo()
                wiz = action.get('res_id') and Backorder.browse(action['res_id']).exists()
                if not wiz:
                    wiz = Backorder.create({'pick_ids': [(6, 0, [spick.id])]})
                if cancel_backorder:
                    # Algunas versiones traen process_cancel_backorder, otras usan process() + contexto
                    if hasattr(wiz, 'process_cancel_backorder'):
                        wiz.process_cancel_backorder()
                    else:
                        wiz.with_context(cancel_backorder=True).process()
                else:
                    wiz.process()

        return spick.state == 'done'

    def meli_deliver(self, meli=None, config=None, data=None):
        res = {}
        cancel_backorder = False
        # Sólo operamos si la orden de venta ya está confirmada o hecha
        if self.state in ('sale', 'done') and self.picking_ids:
            for spick in self.picking_ids:
                try:
                    self._meli_validate_picking(spick, cancel_backorder=cancel_backorder)

                except Exception as e:
                    _logger.error(f"Error validando picking {spick.id}: {e}")
                    res = {'error': str(e)}
        return res

    def _meli_action_cancel(self):
        """Cancela la venta DE VERDAD y devuelve si lo logró. un caso

        POR QUE EXISTE. `sale.order.action_cancel()` del core tiene DOS retornos
        distintos y ninguna excepción entre medio:

          * un **bool** cuando canceló (camino `_action_cancel()`), o
          * un **dict** — la acción de ventana del wizard `sale.order.cancel` —
            cuando `_show_cancel_wizard()` da True, o sea siempre que la venta no
            esté en borrador y el contexto no traiga `disable_cancel_warning`.

        Ese dict es para que la INTERFAZ abra un formulario. Desde un cron nadie lo
        abre: la venta queda como estaba, no se loguea nada, no salta ninguna
        excepción. El llamador cree que canceló. Eso es exactamente lo que pasó
        entre nov-2025 y hoy (ver `versions.disable_cancel_warning_enabled`).

        Acá se fuerza la clave de contexto a True SIEMPRE — no se lee de la
        constante, porque la corrección no puede depender de un global que
        cualquiera puede volver a apagar — y además **se verifica el estado**, que
        es la única prueba que no se puede falsificar: si un tercero pisa
        `_show_cancel_wizard()` o `action_cancel()`, el dict vuelve igual y caemos
        al camino interno `_action_cancel()`, que es el mismo que ejecuta el botón
        del wizard.

        Odoo 19 ya no tiene wizard ni clave: `action_cancel()` cancela siempre y
        `disable_cancel_warning` es inerte. Este helper sigue siendo correcto ahí.

        :return: True si la venta quedó en state == 'cancel'.
        :rtype: bool
        """
        self.ensure_one()
        if self.state == 'cancel':
            return True

        # 26.672: `meli_keep_pending_returns` => la cascada del core no cancela las devoluciones
        # pendientes de la venta (ver stock_picking_keep_returns.py).
        so = self.with_context(disable_cancel_warning=True, meli_keep_pending_returns=True)
        res = so.action_cancel()

        if isinstance(res, dict):
            # El wizard se filtró igual. No damos por cancelado un dict.
            _logger.warning(
                "_meli_action_cancel: action_cancel() devolvió el wizard %s en la venta %s "
                "en vez de cancelar — se cancela por el camino interno _action_cancel()",
                res.get('res_model') or res.get('type'), self.name,
            )
            if hasattr(so, '_action_cancel'):
                so._action_cancel()

        cancelled = self.state == 'cancel'
        if not cancelled:
            _logger.error(
                "_meli_action_cancel: la venta %s NO quedó cancelada (state=%s, retorno=%s). "
                "NO se va a informar como cancelada.",
                self.name, self.state, type(res).__name__,
            )
        return cancelled

    # ====================================================================== #
    #  CANCELACION DECIDIDA CON LA FOTO FRESCA DE ML (`por_estado_ml`)        #
    # ====================================================================== #
    # Indicacion de Moldeo (29-sep-2026): decidir cada cancelacion consultando los
    # status ACTUALIZADOS de la orden, los pagos y el envio en ML ANTES de accionar.
    # La decision es una funcion PURA (models/cancel_decision.py, con su tabla de
    # casos en tests/test_cancel_decision_pure.py); aca vive solo lo que necesita
    # Odoo: leer la foto, leer el estado de Odoo, y ejecutar con lo que ya existe.
    #
    # ⛔ Regla de contingencia (un cliente, 23-sep): la RED va ANTES de escribir y con
    # timeout. Si la foto falla o viene incompleta NO se acciona nada: se reintenta en
    # la proxima pasada. Nunca se decide con el cache de Odoo.

    _MELI_CANCEL_CTX_TTL = 60  # segundos: la misma pasada del cron llama 2 veces (confirm_ml + import)
    _MELI_CANCEL_HTTP_TIMEOUT = 10

    def _meli_cancel_config(self, config=None):
        return config or (self.meli_order and self.meli_order._get_config()) or self.company_id

    def _meli_cancel_setting(self, field, default=None, config=None):
        """Lee un ajuste de cancelacion de DONDE ESTE CONFIGURADO: la config que recibio el
        flujo (la de la CUENTA si hay cuenta de conexion), su compania, la compania de la
        venta, la del entorno. El primero que TENGA el campo con valor gana.
        Mismo orden que `_meli_order_setting` (un caso, solo 18.0): se repite aca para que el
        bloque de cancelaciones sea IDENTICO en 16/17/18/19."""
        sources = [config, config and "company_id" in config._fields and config.company_id]
        for so in self[:1]:
            sources.append(so.company_id)
        sources.append(self.env.company)
        for source in sources:
            if source and field in source._fields:
                value = source[field]
                if value:
                    return value
        return default

    def _meli_cancel_mode(self, config=None):
        """'legacy' (default) | 'por_estado_ml'. Con cuenta de conexion manda la config de
        la CUENTA (gemelo en meli_oerp_multiple, bug un caso); si no tiene el campo, la compania."""
        self.ensure_one()
        return self._meli_cancel_setting(
            'mercadolibre_cancel_mode', 'legacy', config=self._meli_cancel_config(config)) or 'legacy'

    def _meli_return_mode(self, config=None):
        """Mismo criterio que _meli_return_done_pickings (config efectiva, default 'done')."""
        config = self._meli_cancel_config(config)
        mode = 'done'
        if config and 'mercadolibre_return_mode' in config._fields:
            mode = config.mercadolibre_return_mode or 'done'
        # 26.278 (#caso-K04): la politica por motivo pide la devolucion SIN validar para las
        # mediaciones (se decide con la resolucion del reclamo). 'none' configurado manda.
        force = self.env.context.get('meli_return_mode_force')
        if force and mode != 'none':
            return force
        return mode

    def _meli_cancel_fetch(self, meli, path):
        """UN GET a la API de ML con timeout. Devuelve el json o un dict con 'error'.
        Separado para poder mockear la red en los tests."""
        try:
            response = meli.get(path, {'access_token': meli.access_token,
                                       'timeout': self._MELI_CANCEL_HTTP_TIMEOUT})
            rjson = response.json()
            if rjson is None:
                return {'error': 'empty', 'message': 'respuesta vacia'}
            return rjson
        except Exception as e:
            return {'error': 'exception', 'message': str(e)}

    def _meli_cancel_context(self, order_json=None, meli=None, config=None):
        """Lee la foto FRESCA de ML para decidir la cancelacion. SOLO LECTURA: no escribe.

        - GET /orders/{id} por cada orden de la venta (un pack puede tener varias). Si el
          llamador ya tiene el `order_json` fresco de una de ellas, se reusa.
        - GET /shipments/{id} si la orden tiene envio de ML.
        :return: dict de cancel_decision.build_cancel_context(); ctx['ok'] False => no accionar.
        """
        self.ensure_one()
        cache = None
        if not self.env.context.get('meli_cancel_ctx_nocache'):
            cache = self.env.cr.cache.setdefault('meli_cancel_ctx', {})
            hit = cache.get(self.id)
            if hit and (_mono() - hit[0]) < self._MELI_CANCEL_CTX_TTL:
                return hit[1]

        meli_orders = self.meli_orders or self.meli_order
        order_ids = [str(o.order_id) for o in meli_orders if o.order_id]
        if not order_ids and self.meli_order_id:
            order_ids = [str(self.meli_order_id)]
        given = {}
        if order_json and isinstance(order_json, dict) and order_json.get('id'):
            given[str(order_json['id'])] = order_json
            if str(order_json['id']) not in order_ids:
                order_ids.append(str(order_json['id']))
        if not order_ids:
            return _meli_cd.build_cancel_context([], None, None)

        if not meli:
            meli = self.meli_order and self.meli_order._meli_cancel_api(config=self._meli_cancel_config(config))
        if not meli and len(given) < len(order_ids):
            ctx = _meli_cd.build_cancel_context([], None, None)
            ctx['missing'] = 'sin conexion a MercadoLibre'
            return ctx

        order_jsons = []
        for oid in order_ids:
            order_jsons.append(given.get(oid) or self._meli_cancel_fetch(meli, "/orders/" + oid))

        ship_id = None
        for oj in order_jsons:
            if isinstance(oj, dict) and (oj.get('shipping') or {}).get('id'):
                ship_id = str(oj['shipping']['id'])
                break
        shipment_json = None
        if ship_id:
            if not meli:
                meli = self.meli_order and self.meli_order._meli_cancel_api(config=self._meli_cancel_config(config))
            shipment_json = meli and self._meli_cancel_fetch(meli, "/shipments/" + ship_id) or None

        ctx = _meli_cd.build_cancel_context(order_jsons, shipment_json, ship_id)
        if cache is not None and ctx.get('ok'):
            cache[self.id] = (_mono(), ctx)
        return ctx

    def _meli_cancel_odoo_state(self):
        """Lo que hay en Odoo, en el formato que espera la funcion pura."""
        self.ensure_one()
        out_invoices = self.invoice_ids.filtered(lambda i: i.move_type == 'out_invoice')
        unresolved = self._meli_unresolved_posted_invoices()
        return {
            'out_done': bool(self.picking_ids.filtered(
                lambda p: p.state == 'done' and p.picking_type_code == 'outgoing')),
            'posted_total': sum(unresolved.mapped('amount_total')),
            'has_posted': bool(unresolved),
            'has_draft': bool(out_invoices.filtered(lambda i: i.state == 'draft')),
            'reversed': bool(out_invoices.filtered(lambda i: i.state == 'posted' and _meli_invoice_is_reversed(i))),
        }

    def _meli_cancel_por_estado_ml(self, cancel_msg, order_json=None, meli=None, config=None):
        """Ejecuta la cancelacion `por_estado_ml`. :return: True si la venta quedo cancelada."""
        self.ensure_one()
        if self.state == 'cancel':
            # Ya cancelada: confirm_ml() llama en CADA pasada del cron mientras meli_status sea
            # 'cancelled'. Sin esta guarda serian 2 GET por venta cancelada y por pasada.
            if self.meli_cancel_waiting_return:
                self.meli_cancel_waiting_return = False
            return True
        if self.env.context.get('meli_cancel_offline'):
            # Pasada LOCAL sin API (redrain un caso de 16.0): sin foto fresca no se decide nada.
            # Las 'esperando retorno' las vuelve a decidir orders_resync_status, CON red.
            return False
        config = self._meli_cancel_config(config)

        # 1. RED, antes de cualquier escritura de la cancelacion.
        ctx = self._meli_cancel_context(order_json=order_json, meli=meli, config=config)
        if not ctx.get('ok'):
            _logger.warning("meli_cancel (por_estado_ml) %s: foto de ML incompleta (%s) — no se acciona, "
                            "se reintenta en la proxima pasada.", self.name, ctx.get('missing'))
            meli_message_post(
                self,
                "Cancelación de ML en espera: no se pudo leer el estado actualizado de la orden en "
                "MercadoLibre (%s). No se tocó nada; se vuelve a intentar en la próxima sincronización."
                % (ctx.get('missing') or '-'),
                config=config, once_key="cancel-ctx-fail-%s" % self.id)
            return False

        # 2. Decision PURA.
        cfg = {
            'return_mode': self._meli_return_mode(config),
            'invoice_cancel_mode': self._meli_cancel_setting('mercadolibre_invoice_cancel_mode', 'manual', config=config),
            'tolerance': 1.0,
        }
        d = _meli_cd.meli_cancel_decide(ctx, self._meli_cancel_odoo_state(), cfg)
        sig = "%s|%s|%s|%s|%s|%s|%s" % (d['row_ship'], d['row_pay'], d['goods'], d['invoice'],
                                        d['cancel_drafts'], d['nc_amount'], d['so'])
        _logger.info("meli_cancel (por_estado_ml) %s: %s", self.name, d['text'])
        vals = {'meli_cancel_decision': d['text']}
        if self.meli_cancel_waiting_return != d['waiting_return']:
            vals['meli_cancel_waiting_return'] = d['waiting_return']
        self.write(vals)
        # Trazabilidad: la foto usada y la fila aplicada, UNA vez por decision distinta.
        meli_message_post(self, "Cancelación de MercadoLibre — decisión con el estado actualizado de ML: %s" % d['text'],
                          config=config, once_key="cancel-decision-%s-%s" % (self.id, sig))

        if d['so'] == _meli_cd.SO_SKIP:
            return False

        # 3. MERCADERIA (26.221: sujeta a los motivos de meli_oerp.cancel_return_reasons).
        if d['goods'] in (_meli_cd.GOODS_RETURN, _meli_cd.GOODS_CONFIG):
            self._meli_cancel_goods_return(order_json=order_json, config=config, return_config=config)

        # 4. FACTURA.
        if d['cancel_drafts']:
            for inv in self.invoice_ids.filtered(lambda i: i.move_type == 'out_invoice' and i.state == 'draft'):
                try:
                    with self.env.cr.savepoint():
                        inv.button_cancel()
                except Exception as e:
                    _logger.warning("meli_cancel (por_estado_ml): no se pudo cancelar el borrador %s: %s", inv.name, e)
        if d['invoice'] in (_meli_cd.INV_CREDIT_NOTE, _meli_cd.INV_CONFIG):
            mode = 'credit_note' if d['invoice'] == _meli_cd.INV_CREDIT_NOTE else (cfg['invoice_cancel_mode'] or 'manual')
            if hasattr(self, '_meli_cancel_invoices'):
                try:
                    self._meli_cancel_invoices(config=config, mode=mode)
                except TypeError:
                    # meli_oerp_accounting anterior a 26.162 (sin `mode`): NO se emite una NC
                    # que la configuracion no pide. Aviso y a mano.
                    meli_message_post(self, "⚠️ Cancelación de ML: la decisión pide '%s' sobre la factura pero el "
                                            "módulo de facturación instalado no lo soporta. Gestionar manualmente." % mode,
                                      config=config, once_key="cancel-inv-nomode-%s" % self.id)
                except Exception as e:
                    _logger.warning("meli_cancel (por_estado_ml): _meli_cancel_invoices falló para %s: %s", self.name, e)
            elif mode != 'manual':
                meli_message_post(self, "⚠️ Cancelación de ML: la factura requiere '%s' y el módulo de facturación "
                                        "de MercadoLibre no está instalado. Gestionar manualmente." % mode,
                                  config=config, once_key="cancel-inv-noacc-%s" % self.id)
        elif d['invoice'] == _meli_cd.INV_MANUAL:
            meli_message_post(self, "⚠️ ACCIÓN REQUERIDA (cancelación de ML): la factura se gestiona a mano. %s" % d['text'],
                              config=config, once_key="cancel-inv-manual-%s-%s" % (self.id, sig))
            # 26.354 (caso-K52): con factura publicada, además la actividad (antes sólo chatter).
            self._meli_cancel_review_posted_invoices(
                d['text'] + (self._meli_cancel_is_pack_splitted(order_json=order_json)
                             and self._meli_pack_splitted_twins_text() or ''), config=config)

        # 5. VENTA.
        if d['so'] == _meli_cd.SO_HOLD:
            return False
        unresolved = self._meli_unresolved_posted_invoices()
        if unresolved:
            # La factura quedo publicada (modo configurado 'manual', o la NC fallo): la venta NO
            # se cancela. Mismo aviso y misma marca que el modo legacy.
            meli_message_post(
                self,
                "⚠️ Cancelación de ML pendiente: %d factura(s) publicada(s) sin resolver (%s). "
                "Gestionar manualmente. Motivo ML: %s" % (len(unresolved), ", ".join(unresolved.mapped('name')), cancel_msg),
                config=config,
                once_key="cancel-posted-inv-%s" % "_".join(str(i) for i in sorted(unresolved.ids)))
            # 26.354 (caso-K52): con factura publicada, además la actividad (antes sólo chatter).
            self._meli_cancel_review_posted_invoices(cancel_msg, config=config)
            return False
        return self._meli_cancel_finish(cancel_msg)

    def _meli_cancel_open_outs(self):
        """Albaranes de la venta SIN hacer que todavía pueden sacar mercadería: la salida y las
        preparaciones internas previas. Fuera las devoluciones y su guardado posterior (el movimiento
        interno encadenado a una devolución es mercadería que VUELVE)."""
        self.ensure_one()

        def _is_return_flow(picking):
            moves, seen = picking.move_ids, picking.env['stock.move']
            while moves:
                if any(m.origin_returned_move_id for m in moves):
                    return True
                seen |= moves
                moves = moves.mapped('move_orig_ids') - seen
            return False

        return self.picking_ids.filtered(
            lambda p: p.state not in ('done', 'cancel') and p.picking_type_code in ('outgoing', 'internal')
            and not _is_return_flow(p))

    def _meli_cancel_stop_open_pickings(self, cancel_msg):
        """26.674: ML canceló y la venta NO puede cancelarse (factura publicada sin
        resolver) ⇒ frenar los albaranes NO hechos (salida, y pick/pack previos) y liberar sus
        reservas, para que nadie despache lo cancelado. Las devoluciones NO se tocan (son lo que
        hay que decidir) ni lo ya hecho. Idempotente: sin albaranes abiertos no hace nada.
        Si alguno NO se pudo frenar, queda dicho: aviso + UNA actividad (y el paso en el cartel).
        :return: recordset de los albaranes cancelados."""
        self.ensure_one()
        todo = self._meli_cancel_open_outs()
        if not todo:
            return todo
        stopped = self.env['stock.picking']
        for p in todo:
            try:
                with self.env.cr.savepoint():
                    p.action_cancel()
                if p.state == 'cancel':
                    stopped |= p
            except Exception as e:
                _logger.warning("meli_cancel %s: no se pudo frenar el albarán %s: %s", self.name, p.name, e)
        if stopped:
            done = self.picking_ids.filtered(lambda p: p.state == 'done' and p.picking_type_code == 'outgoing')
            meli_message_post(
                self,
                "Cancelación de ML con factura publicada sin resolver: se FRENARON los albaranes que no "
                "estaban hechos (%s) y se liberaron sus reservas. %sSi alguien ya retiró mercadería de "
                "esos albaranes, comprobarlo físicamente. Motivo ML: %s" % (
                    ", ".join(stopped.mapped("name")),
                    ("Lo ya entregado (%s) se resuelve con la devolución. " % ", ".join(done.mapped("name"))) if done else "",
                    cancel_msg),
                once_key="cancel-stop-outs-%s-%s" % (self.id, "_".join(str(i) for i in sorted(stopped.ids))))
        still_open = todo.filtered(lambda p: p.state not in ('done', 'cancel'))
        if still_open:
            text = ("MercadoLibre canceló la orden y NO se pudo frenar %s: sigue abierta y se puede despachar "
                    "por error. No despacharla; anularla a mano y comprobar que se liberó la reserva. Si el "
                    "producto ya se retiró, comprobarlo físicamente. Motivo ML: %s"
                    % (", ".join(p.name or str(p.id) for p in still_open), cancel_msg))
            meli_message_post(self, text, once_key="cancel-stop-failed-%s-%s" % (
                self.id, "_".join(str(i) for i in sorted(still_open.ids))))
            self._meli_cancel_schedule_review(text, summary=self._MELI_STOP_FAILED_SUMMARY)
        elif 'activity_ids' in self._fields:
            acts = self.activity_ids.filtered(lambda a: a.summary == self._MELI_STOP_FAILED_SUMMARY)
            if acts:
                acts.action_feedback(feedback="Las salidas quedaron anuladas.")
        return stopped

    def meli_cancel_with_detail(self, cancel_msg, order_json=None, meli=None, config=None):
        """
        Cancela la orden forzando la cancelacion cuando Meli informa un cancel_detail.
        - Si hay albaranes entregados (done), crea devoluciones automaticamente.
        - Si hay facturas publicadas (posted), intenta resetearlas a borrador o
          notifica que se requiere una nota de credito manual.
        - Facturas: delega a _meli_cancel_invoices() si existe (respeta
          mercadolibre_invoice_cancel_mode). Si no existe el método, NO toca
          las facturas y postea en el chatter para gestión manual.
        - Cancela la orden de venta (desbloqueandola si hace falta) y postea
          el motivo en el chatter de la orden y de cada factura involucrada.

        :return: True SOLO si la venta quedó en state == 'cancel'. un caso — antes no
                 devolvía nada y posteaba el motivo en el chatter pasara lo que
                 pasara, así que una cancelación que no ocurría dejaba escrito que sí.
        :rtype: bool
        """
        # MODO `por_estado_ml` (opt-in, default 'legacy'): la ACCION sale de una foto
        # FRESCA de ML (orden + pagos + envio) leida ANTES de escribir nada. Con 'legacy'
        # este metodo hace exactamente lo de siempre (salvo la parte 2: una factura ya
        # revertida por NC publicada deja de contar como "sin resolver").
        # 26.171 (E2, caso-K13): "Cancelaciones automáticas desde". Lo cancelado en ML ANTES de
        # esa fecha no se acciona (ni devolución, ni factura, ni venta): queda retenido y a
        # mano. Va ANTES de los dos modos y antes de cualquier red o escritura.
        if self._meli_cancel_hold_by_cutoff(cancel_msg, order_json=order_json, config=config):
            return False
        # 26.250 (#caso-K13): carrito con órdenes ML todavía vigentes ⇒ no se cancela la venta entera.
        if self._meli_cancel_hold_partial_pack(cancel_msg, order_json=order_json, config=config):
            return False

        if self._meli_cancel_mode(config) == 'por_estado_ml':
            return self._meli_cancel_por_estado_ml(cancel_msg, order_json=order_json, meli=meli, config=config)

        # 26.278 (#caso-K04): politica por MOTIVO (opt-in: meli_oerp.cancel_reason_policy=by_reason).
        # bool => resultado final; dict => sigue el camino legacy con ese contexto; None => este
        # motivo no lo maneja la politica. Ver _meli_cancel_by_reason y models/cancel_decision.py.
        if self._meli_cancel_policy_on() and not self.env.context.get('meli_cancel_policy_applied'):
            policy = self._meli_cancel_by_reason(cancel_msg, order_json=order_json, meli=meli, config=config)
            if isinstance(policy, bool):
                return policy
            if isinstance(policy, dict):
                self = self.with_context(meli_cancel_policy_applied=True, **policy)

        # 26.171 (E3, caso-K13): pack dividido por ML (pack_splitted) en el modo legacy. Misma
        # regla que `por_estado_ml` (pago acreditado sin reintegro): ML re-creó la venta con
        # otro número, la mercadería y la plata siguen con la gemela => nunca devolución ni
        # nota de crédito automática.
        # 26.367 (caso-K07, 3-nov-2026): EXCEPCION -- la gemela ya tiene SU PROPIA salida hecha y esta
        # venta no tiene factura publicada => la salida de esta venta es un DUPLICADO (la
        # mercaderia salio una sola vez, con la gemela). Se devuelve y se cancela la venta, con o
        # sin la politica por motivo (antes sólo con by_reason, #caso-K04). Medido en un cliente FULL:
        # la salida FULL queda 'done' al importar, la original nunca se cancelaba y se facturaba
        # a mano => venta, factura y salida de stock DOBLES.
        if self._meli_cancel_is_pack_splitted(order_json=order_json) and \
                not self.env.context.get('meli_cancel_pack_split_return'):
            twin_ctx = self._meli_cancel_pack_split_twin_ctx(cancel_msg, config=config)
            if not twin_ctx:
                return self._meli_cancel_pack_splitted_legacy(cancel_msg, config=config)
            self = self.with_context(**twin_ctx)

        # 26.335 (29-oct-2026): GUARDA de entrega / cobro del modo legacy. Ver
        # cancel_decision.legacy_cancel_block_reason. Va DESPUES de pack_splitted (su pago
        # acreditado es de la venta gemela: regla propia) y de la politica por motivo (que ya
        # decidio con el status_detail del pago), y ANTES de tocar stock o facturas.
        if self._meli_cancel_hold_delivered_or_paid(cancel_msg, order_json=order_json, config=config):
            return False

        # 1. Devolver albaranes ya entregados
        # _meli_return_done_pickings usa hasattr para compatibilidad Odoo 16/17/18
        # (action_create_returns / create_returns) y evita crear devoluciones duplicadas.
        # 26.221: solo si el motivo de ML esta en meli_oerp.cancel_return_reasons; si no,
        # la venta se cancela igual (pasos 2-5) pero SIN devolucion, y queda marcada.
        # 26.278 (#caso-K04): mediacion => la devolucion se crea DESPUES de cancelar la venta (si se
        # crea antes queda sin validar y la cascada de action_cancel la cancela). Ver
        # _meli_cancel_after_legacy.
        if not self.env.context.get('meli_cancel_return_draft_review'):
            self._meli_cancel_goods_return(order_json=order_json, config=config)

        # 2. Gestionar facturas existentes — delegar a la política de configuración
        _has_unresolved_posted_invoice = False
        if hasattr(self, '_meli_cancel_invoices'):
            try:
                self._meli_cancel_invoices()
            except Exception as e:
                _logger.warning("meli_cancel_with_detail: _meli_cancel_invoices falló para %s: %s", self.name, e)
        else:
            # Sin módulo accounting: solo notificar, no tocar facturas
            for invoice in self.invoice_ids:
                if invoice.state == 'posted' and _meli_invoice_is_reversed(invoice):
                    # Ya revertida por una NC publicada: resuelta (parte 2 del mapeo).
                    continue
                if invoice.state == 'posted':
                    # Intentar resetear a borrador para poder cancelar
                    reverted = False
                    try:
                        invoice.button_draft()
                        reverted = True
                        invoice.message_post(
                        body=cancel_msg + " — Factura revertida a borrador por cancelación de orden en MercadoLibre.",
                        message_type=order_message_type
                        )
                    except Exception as e:
                        _logger.warning("meli_cancel_with_detail: no se pudo revertir factura %s a borrador: %s", invoice.name, e)
                    if not reverted:
                        # No se pudo revertir: la orden NO debe cancelarse automáticamente.
                        # El usuario debe crear una Nota de Crédito manualmente desde la factura.
                        _has_unresolved_posted_invoice = True
                        # once_key en los dos: el cron reintenta mientras la orden no se
                        # pueda cancelar, así que sin marca este par se repostea por siempre.
                        meli_message_post(
                            invoice,
                            cancel_msg + " — ⚠️ ACCIÓN REQUERIDA: esta factura no pudo revertirse a borrador. "
                            "Debe crear una NOTA DE CRÉDITO manualmente para reversarla. "
                            "La orden de venta NO fue cancelada automáticamente para permitir la gestión.",
                            once_key="cancel-inv-noretract-%s" % invoice.id,
                        )
                        meli_message_post(
                            self,
                            "⚠️ Cancelación de ML pendiente: factura %s publicada no pudo revertirse. "
                            "Crear nota de crédito desde la factura y luego cancelar la orden manualmente. "
                            "Motivo ML: %s" % (invoice.name, cancel_msg),
                            once_key="cancel-so-noretract-%s" % invoice.id,
                        )
                elif invoice.state == 'draft':
                    try:
                        if hasattr(invoice, 'button_cancel'):
                            invoice.button_cancel()
                    except Exception as e:
                        _logger.warning("meli_cancel_with_detail: no se pudo cancelar borrador de factura %s: %s", invoice.name, e)

        # Verificar si quedaron facturas publicadas sin resolver
        # PARTE 2 del mapeo (29-sep-2026, decision de Moldeo): una factura YA REVERTIDA por una
        # nota de credito publicada esta resuelta. Antes contaba como "publicada sin resolver"
        # (la revertida sigue en state='posted') => la venta no cancelaba nunca, el aviso era
        # falso y el cron la reprocesaba para siempre. Medido en Odoo 18 (casos d/e).
        posted_invoices = self._meli_unresolved_posted_invoices()
        if posted_invoices:
            _has_unresolved_posted_invoice = True
            # once_key por juego de facturas: este aviso se emitía en CADA pasada del cron
            # (que reintenta mientras la orden no se pueda cancelar) — era la otra mitad del
            # spam del chatter. Con la marca se postea una vez; si después aparece otra
            # factura publicada, la clave cambia y se vuelve a avisar.
            meli_message_post(
                self,
                "⚠️ Cancelación de ML pendiente: %d factura(s) publicada(s) sin resolver (%s). "
                "Gestionar manualmente. Motivo ML: %s" % (
                    len(posted_invoices),
                    ", ".join(posted_invoices.mapped('name')),
                    cancel_msg
                ),
                once_key="cancel-posted-inv-%s" % "_".join(str(i) for i in sorted(posted_invoices.ids)),
            )
            # 26.354 (caso-K52): con factura publicada, además la actividad (antes sólo chatter,
            # salvo la mediación con la política por motivo).
            self._meli_cancel_review_posted_invoices(cancel_msg)

        if _has_unresolved_posted_invoice:
            _logger.warning("meli_cancel_with_detail: orden %s NO cancelada — factura publicada sin resolver. Acción manual requerida.", self.name)
            # 26.672: la venta no se puede cancelar, pero lo que NO salió no tiene que salir.
            self._meli_cancel_stop_open_pickings(cancel_msg)
            # False, no None: el contrato del método es "¿quedó cancelada?". Acá no, a
            # propósito. Y NO se postea el cancel_msg: el chatter no afirma lo que no pasó.
            return self._meli_cancel_after_legacy(False, order_json=order_json, config=config)

        return self._meli_cancel_after_legacy(self._meli_cancel_finish(cancel_msg), order_json=order_json, config=config)

    # ====================================================================== #
    #  26.221 (un cliente): QUE MOTIVOS DEVUELVEN STOCK SOLOS                  #
    # ====================================================================== #
    # Vale para TODA cancelacion automatica de ML (barrido de estados un caso, import,
    # confirm_ml, 'esperando retorno') y para los dos modos (legacy / por_estado_ml):
    # si el filtro estuviera solo en el barrido, la misma venta devolveria o no segun
    # que cron la viera primero. Ver models/cancel_decision.py (funcion pura + default).
    #
    # Motivo fuera de la lista y salida hecha sin devolver:
    #   - NO se crea la devolucion (el stock no sube);
    #   - la venta se cancela igual que antes (facturas: misma politica que antes);
    #   - queda meli_cancel_return_skipped=True + aviso en el chatter (una vez) + log
    #     WARNING con la marca MELI_CANCEL_RETURN_SKIP.
    # Reparacion / decision humana: llamar con context meli_cancel_return_any_reason=True
    # (p.ej. so.with_context(meli_cancel_return_any_reason=True)._meli_cancel_goods_return())
    # devuelve sin mirar el motivo y apaga la marca.

    def _meli_cancel_return_reason_code(self, order_json=None):
        """Motivo de la cancelacion: el de la foto de ML que trae el llamador; si no viene,
        el ya guardado en la venta (OLA 3)."""
        self.ensure_one()
        if isinstance(order_json, dict):
            code = (order_json.get("cancel_detail") or {}).get("code")
            if code:
                return code
        return self.meli_cancel_reason_code or ""

    def _meli_cancel_return_allowed(self, order_json=None):
        """(permitido, motivo) segun el parametro meli_oerp.cancel_return_reasons."""
        self.ensure_one()
        code = self._meli_cancel_return_reason_code(order_json)
        if self.env.context.get("meli_cancel_return_any_reason"):
            return True, code
        raw = self.env["ir.config_parameter"].sudo().get_param(_meli_cd.CANCEL_RETURN_REASONS_PARAM)
        return _meli_cd.cancel_return_allowed(code, raw), code

    def _meli_cancel_return_pending_pickings(self):
        """Salidas HECHAS de la venta que todavia no tienen devolucion (mismo criterio de
        'ya devuelta' que _meli_return_done_pickings). [un caso, 26.223] Una devolucion CANCELADA
        a mano cuenta como resuelta en los dos: si no, el aviso "no se devolvio" y el flag
        meli_cancel_return_skipped quedarian pegados sobre una decision ya tomada."""
        self.ensure_one()
        Move = self.env["stock.move"]
        return self.picking_ids.filtered(
            lambda p: p.state == "done" and p.picking_type_code == "outgoing"
            and not Move.search_count([("origin_returned_move_id", "in", p.move_ids.ids)]))

    def _meli_cancel_goods_return(self, order_json=None, config=None, return_config=None):
        """Paso MERCADERIA de la cancelacion de ML, con el filtro de motivos (26.221).
        `return_config` se pasa tal cual a _meli_return_done_pickings (legacy lo llama sin
        config, por_estado_ml con la config efectiva: se respeta cada uno como era).
        :return: True si se intento la devolucion, False si se salteo por el motivo."""
        self.ensure_one()
        allowed, code = self._meli_cancel_return_allowed(order_json)
        if not allowed and self._meli_return_mode(return_config) != "none":
            pending = self._meli_cancel_return_pending_pickings()
            if pending:
                if not self.meli_cancel_return_skipped:
                    self.meli_cancel_return_skipped = True
                _logger.warning(
                    "MELI_CANCEL_RETURN_SKIP %s (orden ML %s): motivo '%s' fuera de %s -> NO se "
                    "devuelve el stock de %s; la venta se cancela igual.",
                    self.name, self.meli_order_id or "-", code or "(sin motivo)",
                    _meli_cd.CANCEL_RETURN_REASONS_PARAM, ", ".join(pending.mapped("name")))
                meli_message_post(
                    self,
                    "⚠️ Cancelación de MercadoLibre con motivo '%s': NO se devolvió automáticamente "
                    "la mercadería de %s (sólo se devuelve sola con los motivos del parámetro del "
                    "sistema '%s'). Revisar si la mercadería volvió y, si corresponde, hacer la "
                    "devolución a mano." % (code or "sin motivo", ", ".join(pending.mapped("name")),
                                            _meli_cd.CANCEL_RETURN_REASONS_PARAM),
                    config=self._meli_cancel_config(config),
                    once_key="cancel-return-skip-%s" % self.id)
            return False
        if return_config is not None:
            self._meli_return_done_pickings(config=return_config)
        else:
            self._meli_return_done_pickings()
        if self.meli_cancel_return_skipped and not self._meli_cancel_return_pending_pickings():
            self.meli_cancel_return_skipped = False
        return True

    # ------------------------------------------------------------------ #
    #  26.171 (E2, caso-K13): "Cancelaciones automáticas desde"                 #
    # ------------------------------------------------------------------ #
    # Al subir a una versión que acciona las cancelaciones, el barrido de estados drena
    # TODO el atraso (3152 canceladas en ML abiertas en Odoo, 1806 con salida hecha)
    # y con 'Crear y validar' valida devoluciones de paquetes que quizá nunca volvieron.
    # Con la fecha de corte, lo cancelado antes queda RETENIDO: marcado, visible en los
    # filtros y sin acción automática.
    # Fecha comparada, en este orden:
    #   1. meli_cancel_date      = cancel_detail.date de ML (o la del order_json fresco)
    #   2. la "fecha:" que meli_status_detail trae en el texto desde hace años
    #      (" | code: desc (solicitado por: x, fecha: 2026-09-15T10:00:00.000-04:00)")
    #   3. la fecha de la VENTA en ML (meli_date_closed / meli_date_created) y, si no
    #      está, date_order (que action_confirm reescribe con "ahora": último recurso).
    #      Es conservador: una cancelación nunca es anterior a la venta, así que una venta
    #      posterior al corte siempre se procesa y una anterior queda retenida aunque se
    #      haya cancelado después (a mano).
    _MELI_CANCEL_DATE_RE = re.compile(r"fecha:\s*([0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9:.]+(?:Z|[+-][0-9]{2}:?[0-9]{2})?)")

    def _meli_cancel_auto_from(self, config=None):
        value = self._meli_cancel_setting('mercadolibre_cancel_auto_from', False,
                                          config=self._meli_cancel_config(config))
        return fields.Datetime.to_datetime(value) if value else False

    def _meli_cancel_effective_date(self, order_json=None):
        """(fecha UTC naive, origen) de la cancelación en ML. Ver el bloque de arriba."""
        self.ensure_one()
        cd = (isinstance(order_json, dict) and order_json.get('cancel_detail')) or {}
        if cd.get('date'):
            dt = ml_datetime(cd.get('date'))
            if dt:
                return fields.Datetime.to_datetime(dt), 'ML cancel_detail.date'
        if self.meli_cancel_date:
            return self.meli_cancel_date, 'ML cancel_detail.date'
        m = self._MELI_CANCEL_DATE_RE.search(self.meli_status_detail or '')
        if m:
            dt = ml_datetime(m.group(1))
            if dt:
                return fields.Datetime.to_datetime(dt), 'detalle de estado de ML'
        sold = self.meli_date_closed or self.meli_date_created or self.date_order
        if sold:
            return sold, 'fecha de la venta'
        return False, ''

    def _meli_cancel_hold_by_cutoff(self, cancel_msg, order_json=None, config=None):
        """True si la cancelación queda RETENIDA por la fecha de corte (no se acciona)."""
        self.ensure_one()
        if self.state == 'cancel' or self.env.context.get('meli_cancel_ignore_cutoff'):
            return False
        cutoff = self._meli_cancel_auto_from(config)
        if not cutoff:
            return False
        when, source = self._meli_cancel_effective_date(order_json=order_json)
        if not when or when >= cutoff:
            if self.meli_cancel_held:
                self.meli_cancel_held = False
            return False
        vals = {'meli_cancel_held': True}
        if not self.meli_cancel_date and source == 'ML cancel_detail.date':
            vals['meli_cancel_date'] = when
        if any(self[k] != v for k, v in vals.items()):
            self.write(vals)
        _logger.info("meli_cancel %s: RETENIDA por fecha de corte (%s < %s, %s)", self.name, when, cutoff, source)
        meli_message_post(
            self,
            "Cancelación de MercadoLibre RETENIDA: ML canceló este pedido el %s (%s), antes de la fecha "
            "configurada en 'Cancelaciones automáticas desde' (%s). No se canceló la venta, ni se creó la "
            "devolución, ni se tocó la factura: se gestiona a mano (filtro 'MercadoLibre Cancelaciones "
            "retenidas'). Motivo ML: %s" % (
                fields.Datetime.to_string(when), source, fields.Datetime.to_string(cutoff), cancel_msg),
            config=config, once_key="cancel-held-%s-%s" % (self.id, fields.Datetime.to_string(cutoff)))
        return True

    def _meli_cancel_guard_inputs(self, order_json=None):
        """26.335: (envio, pagos) para cancel_decision.legacy_cancel_block_reason.

        Envio: el dato LOCAL (sin red: este camino corre dentro de la transaccion del cron y
        en el barrido offline). `delivered` es confiable aunque el envio casi nunca se
        refresque: el estado solo avanza. Pagos: los de `order_json` (foto fresca) cuando el
        llamador la trae; si no, los locales, y SOLO cuentan si se modificaron despues de la
        cancelacion (si no, pueden estar viejos: un reintegro posterior no se ve)."""
        self.ensure_one()
        morders = self._meli_sale_ml_orders()
        ship = self.meli_shipment if 'meli_shipment' in self._fields else False
        if not ship:
            ship = morders.mapped('shipment')[:1]
        shipment = None
        if ship:
            shipment = {'id': ship.shipping_id or '', 'status': ship.status or '',
                        'substatus': ship.substatus or ''}
        payments = []
        if isinstance(order_json, dict) and 'payments' in order_json:
            for pay in (order_json.get('payments') or []):
                payments.append({
                    'id': str(pay.get('id') or ''), 'status': pay.get('status') or '',
                    'status_detail': pay.get('status_detail') or '',
                    'refunded': _meli_cd._payment_refunded(pay), 'fresh': True,
                })
        else:
            cancel_date = self.meli_cancel_date
            for pay in morders.mapped('payments'):
                payments.append({
                    'id': pay.payment_id or '', 'status': pay.status or '', 'status_detail': '',
                    'refunded': 0.0,
                    'fresh': bool(cancel_date and pay.date_last_modified
                                  and pay.date_last_modified >= cancel_date),
                })
        return shipment, payments

    def _meli_cancel_hold_delivered_or_paid(self, cancel_msg, order_json=None, config=None):
        """26.335 (29-oct-2026): ML dice `cancelled` pero el envio esta ENTREGADO o el pago
        sigue ACREDITADO al vendedor => NO se cancela la venta (ni devolucion, ni factura):
        queda retenida (meli_cancel_held) con una nota unica. La accion manual 'procesar
        cancelacion' la fuerza (contexto meli_cancel_ignore_delivered_guard).
        :return: True si retuvo (no hay que cancelar)."""
        self.ensure_one()
        ctx = self.env.context
        if ctx.get('meli_cancel_ignore_delivered_guard') or ctx.get('meli_cancel_policy_applied'):
            return False
        shipment, payments = self._meli_cancel_guard_inputs(order_json=order_json)
        reason = _meli_cd.legacy_cancel_block_reason(shipment, payments)
        if not reason:
            return False
        _logger.warning("meli_cancel %s: NO cancelada — %s. Queda retenida para decisión manual "
                        "(MELI_CANCEL_HOLD_DELIVERED).", self.name, reason)
        if 'meli_cancel_held' in self._fields and not self.meli_cancel_held:
            self.meli_cancel_held = True
        meli_message_post(
            self,
            "MercadoLibre informa la orden cancelada, pero %s. No se canceló la venta, ni se creó "
            "la devolución, ni se tocó la factura: puede ser una venta concretada o en reclamo. "
            "Revisar en MercadoLibre y, si corresponde, usar la acción 'MercadoLibre: procesar "
            "cancelación'. Motivo ML: %s" % (reason, cancel_msg),
            config=config, once_key="cancel-hold-delivered-%s" % self.id)
        return True

    def action_meli_cancel_process_held(self):
        """Acción manual: procesa la cancelación de ML de las ventas seleccionadas como lo
        haría el cron, IGNORANDO 'Cancelaciones automáticas desde'."""
        done = 0
        for so in self.filtered(lambda o: o.meli_order_id and o.meli_status == 'cancelled' and o.state != 'cancel'):
            cancel_msg = "Orden cancelada por MercadoLibre."
            if so.meli_status_detail:
                cancel_msg += " Motivo: %s" % so.meli_status_detail
            so.with_context(meli_cancel_ignore_cutoff=True, meli_cancel_ignore_partial_pack=True,
                            meli_cancel_ignore_delivered_guard=True).meli_cancel_with_detail(cancel_msg)
            if so.state == 'cancel':
                so.meli_cancel_held = False
                done += 1
        return done

    # ------------------------------------------------------------------ #
    #  26.171 (E3, caso-K13): pack_splitted en el modo legacy                   #
    # ------------------------------------------------------------------ #
    def _meli_cancel_is_pack_splitted(self, order_json=None):
        self.ensure_one()
        cd = (isinstance(order_json, dict) and order_json.get('cancel_detail')) or {}
        code = (cd.get('code') or self.meli_cancel_reason_code or '').strip().lower()
        if code:
            return code == 'pack_splitted'
        # Ventas importadas antes de la OLA 3: el código sólo está en el texto.
        return 'pack_splitted' in (self.meli_status_detail or '')

    def _meli_cancel_pack_split_twin_ctx(self, cancel_msg, config=None):
        """26.367 (caso-K07, 3-nov-2026): pack_splitted en modo legacy. Si esta venta tiene salida
        hecha, NINGUNA factura publicada sin revertir, y su venta gemela (la que ML creó al
        dividir el carrito) ya tiene su PROPIA salida hecha => contexto para devolver la salida
        de esta venta (también FULL: es el duplicado de una salida que ya hizo la gemela) y
        cancelarla. Si no => None (sigue la regla de siempre: venta abierta + aviso).
        Con factura publicada nunca: la nota de crédito es una decisión fiscal del vendedor.
        Parámetro meli_oerp.cancel_pack_split_twin_return = 0 lo apaga."""
        self.ensure_one()
        ICP = self.env["ir.config_parameter"].sudo()
        if _meli_cd.param_is_false(ICP.get_param(_meli_cd.CANCEL_PACK_SPLIT_TWIN_RETURN_PARAM)):
            return None
        own_out = self.picking_ids.filtered(
            lambda pk: pk.state == "done" and pk.picking_type_code == "outgoing")
        if not own_out or self._meli_unresolved_posted_invoices():
            return None
        try:
            twins = self._meli_pack_splitted_twins()
        except Exception as e:
            _logger.warning("meli_cancel %s: no se pudo buscar la venta gemela: %s", self.name, e)
            return None
        twin_out = twins.mapped("picking_ids").filtered(
            lambda pk: pk.state == "done" and pk.picking_type_code == "outgoing")
        if not twin_out:
            return None
        text = ("pack dividido por MercadoLibre (pack_splitted): la venta gemela %s tiene su propia salida "
                "hecha (%s), así que se cancela esta venta y se devuelve su salida (%s) para que la "
                "mercadería no salga dos veces." % (
                    ", ".join(twins.mapped("name")), ", ".join(twin_out.mapped("name")),
                    ", ".join(own_out.mapped("name"))))
        if self.meli_cancel_decision != text:
            self.meli_cancel_decision = text
        meli_message_post(self, "Cancelación de MercadoLibre: %s Motivo ML: %s" % (text, cancel_msg),
                          config=config, once_key="cancel-packsplit-twin-%s" % self.id)
        return {"meli_cancel_return_any_reason": True, "meli_cancel_pack_split_return": True,
                "meli_cancel_return_full": True, "meli_cancel_ignore_delivered_guard": True}

    def _meli_cancel_pack_splitted_legacy(self, cancel_msg, config=None):
        """pack_splitted (modo legacy): sin devolución y sin nota de crédito. La venta se
        cancela sólo si no hay salida hecha ni factura publicada; si las hay, queda retenida
        con aviso para buscar la venta gemela (misma regla que por_estado_ml)."""
        out_done = bool(self.picking_ids.filtered(
            lambda p: p.state == 'done' and p.picking_type_code == 'outgoing'))
        unresolved = self._meli_unresolved_posted_invoices()
        if out_done or unresolved:
            text = ("pack dividido por MercadoLibre (pack_splitted): ML re-creó la venta con otro número. "
                    "No se crea devolución ni nota de crédito; la venta queda abierta para revisarla a mano "
                    "(buscar la venta gemela)%s%s%s." % (
                        out_done and "; tiene la salida hecha" or "",
                        unresolved and "; factura publicada %s" % ", ".join(unresolved.mapped('name')) or "",
                        self._meli_pack_splitted_twins_text()))
            if self.meli_cancel_decision != text:
                self.meli_cancel_decision = text
            meli_message_post(self, "⚠️ ACCIÓN REQUERIDA (cancelación de ML): %s Motivo ML: %s" % (text, cancel_msg),
                              config=config, once_key="cancel-packsplit-%s" % self.id)
            # 26.278 (#caso-K04): con la politica por motivo, ademas una actividad (el aviso que se
            # ve en el tablero). Sin devolucion automatica: decision del coordinador (la gemela
            # sigue viva). Si la gemela tiene su propia salida, la de esta venta sobra.
            # 26.354 (caso-K52, 2-nov-2026): con FACTURA PUBLICADA la actividad va SIEMPRE, con o sin
            # la politica por motivo (el default no la creaba y el aviso quedaba sólo en el
            # chatter: en un cliente la gemela se facturó encima => doble factura con CAE). Nunca
            # nota de crédito automática: es una decisión fiscal del vendedor.
            parts = []
            if unresolved:
                parts.append(
                    "Pack dividido por MercadoLibre con factura publicada (%s): ML re-creó la venta con otro "
                    "número y la venta gemela NO se factura sola mientras esta factura siga vigente. Decidir: "
                    "emitir la nota de crédito sobre esta factura y facturar la gemela, o conservar esta "
                    "factura como la de la operación (y no facturar la gemela)." % ", ".join(unresolved.mapped('name')))
            if self._meli_cancel_policy_on():
                parts.append(
                    "Revisar si esta venta y su gemela sacaron la mercadería dos veces. Si la gemela tiene "
                    "su propia salida, devolver la salida de esta venta y cancelarla.")
            if parts:
                if not unresolved:
                    parts[0] = "Pack dividido por MercadoLibre: " + parts[0][0].lower() + parts[0][1:]
                self._meli_cancel_schedule_review("%s %s" % (" ".join(parts), text), config=config)
            return False
        text = ("pack dividido por MercadoLibre (pack_splitted): se cancela la venta sin devolución ni nota "
                "de crédito (sin salida hecha ni factura publicada).")
        if self.meli_cancel_decision != text:
            self.meli_cancel_decision = text
        return self._meli_cancel_finish(cancel_msg)

    # ------------------------------------------------------------------ #
    #  26.278 (#caso-K04): politica por MOTIVO de cancelacion (opt-in)          #
    # ------------------------------------------------------------------ #
    # Tabla A-F y medicion en models/cancel_decision.py (classify_cancel_reason). Solo modo
    # 'legacy': 'por_estado_ml' decide con su propia matriz.
    _MELI_REVIEW_SUMMARY = "Revisar cancelación de MercadoLibre"
    _MELI_STOP_FAILED_SUMMARY = "MercadoLibre canceló: NO despachar, la salida sigue abierta"

    def _meli_cancel_policy_on(self):
        ICP = self.env["ir.config_parameter"].sudo()
        return _meli_cd.cancel_policy_enabled(ICP.get_param(_meli_cd.CANCEL_POLICY_PARAM))

    def _meli_cancel_return_full_on(self):
        ICP = self.env["ir.config_parameter"].sudo()
        return _meli_cd.param_is_true(ICP.get_param(_meli_cd.CANCEL_RETURN_FULL_PARAM))

    def _meli_cancel_payment_details(self, order_json=None, meli=None, config=None):
        """(ok, lista de payments[].status_detail | motivo del fallo). Del order_json fresco
        del llamador si lo trae; si no, de la foto de _meli_cancel_context (GET con timeout,
        ANTES de escribir, con cache). Foto incompleta => ok False => no se acciona."""
        self.ensure_one()
        if isinstance(order_json, dict) and isinstance(order_json.get("payments"), list):
            return True, [(p or {}).get("status_detail") or "" for p in order_json["payments"]]
        if self.env.context.get("meli_cancel_offline"):
            return False, "pasada sin conexión a MercadoLibre"
        ctx = self._meli_cancel_context(order_json=order_json, meli=meli, config=config)
        if not ctx.get("ok"):
            return False, ctx.get("missing") or "estado de ML incompleto"
        return True, [p.get("status_detail") or "" for p in ctx.get("payments") or []]

    def _meli_cancel_schedule_review(self, note, config=None, summary=None):
        """Actividad 'Revisar cancelación de MercadoLibre' en la venta, UNA sola abierta. Con `summary`
        propio (otro motivo) también una sola, pero sin la marca de la revisión de cancelación."""
        self.ensure_one()
        own = bool(summary)
        summary = summary or self._MELI_REVIEW_SUMMARY
        if "activity_ids" not in self._fields or (self.meli_cancel_review_scheduled and not own):
            return False
        if self.activity_ids.filtered(lambda a: a.summary == summary):
            if not own:
                self.meli_cancel_review_scheduled = True
            return False
        try:
            with self.env.cr.savepoint():
                self.activity_schedule(
                    "mail.mail_activity_data_todo",
                    summary=summary, note=note,
                    user_id=(self.user_id or self.env.user).id)
            if not own:
                self.meli_cancel_review_scheduled = True
            return True
        except Exception as e:
            _logger.warning("meli_cancel %s: no se pudo crear la actividad de revisión: %s", self.name, e)
            return False

    def _meli_cancel_review_posted_invoices(self, detail, config=None):
        """26.354 (caso-K52, 2-nov-2026): cancelación de ML que dejó facturas publicadas sin revertir
        => actividad 'Revisar cancelación de MercadoLibre' (UNA por venta), con o sin la política
        por motivo. Hasta 26.353 estos caminos sólo escribían en el chatter y el aviso se perdía.
        Nunca crea la nota de crédito: la decisión fiscal es del vendedor. Si la factura ya está
        marcada para revisión fiscal (MX, meli_oerp_accounting) esa marca trae su propia actividad."""
        self.ensure_one()
        unresolved = self._meli_unresolved_posted_invoices()
        if not unresolved:
            return False
        if 'meli_cancel_fiscal_review' in self._fields and self.meli_cancel_fiscal_review:
            return False
        return self._meli_cancel_schedule_review(
            "Cancelación de MercadoLibre con factura publicada sin revertir (%s): la venta no se canceló. "
            "Decidir: emitir la nota de crédito y cancelar la venta, o conservar la factura si la venta "
            "sigue en pie. %s" % (", ".join(unresolved.mapped('name')), detail or ''), config=config)

    def _meli_pack_splitted_twins(self):
        """Ventas de Odoo que ML creó al dividir el pack: mismo comprador, algún ítem en común,
        no canceladas, creadas desde la orden original. (#caso-K04, medido: la gemela llega con tag
        splitted_order segundos después de la cancelación y genera SU PROPIA salida.)"""
        self.ensure_one()
        mine = self.meli_orders or self.meli_order
        if not mine:
            return self.browse()
        buyers = mine.mapped("buyer")
        if not buyers:
            return self.browse()
        items = set(i for i in mine.mapped("order_items.order_item_id") if i)
        dates = [d for d in mine.mapped("date_created") if d]
        dom = [("buyer", "in", buyers.ids), ("id", "not in", mine.ids), ("status", "!=", "cancelled")]
        if dates:
            dom.append(("date_created", ">=", min(dates)))
        twins = self.env["mercadolibre.orders"].search(dom, limit=50)
        if items:
            twins = twins.filtered(lambda o: items & set(o.order_items.mapped("order_item_id")))
        return twins.mapped("sale_order").filtered(lambda so: so.id != self.id)

    def _meli_pack_splitted_twins_text(self):
        try:
            twins = self._meli_pack_splitted_twins()
        except Exception as e:
            _logger.warning("meli_cancel %s: no se pudo buscar la venta gemela: %s", self.name, e)
            return ""
        if not twins:
            return "; no se encontró la venta gemela en Odoo"
        parts = []
        for tw in twins:
            outs = tw.picking_ids.filtered(lambda p: p.picking_type_code == "outgoing" and p.state != "cancel")
            parts.append("%s%s" % (tw.name, outs and " (salida %s)" % ", ".join(
                "%s %s" % (p.name, p.state) for p in outs) or " (sin salida)"))
        return "; venta gemela: %s" % "; ".join(parts)

    def _meli_cancel_by_reason(self, cancel_msg, order_json=None, meli=None, config=None):
        """Politica por motivo (#caso-K04).
        :return: bool = resultado final (True si la venta quedó cancelada); dict = contexto
                 con el que sigue el camino legacy; None = el motivo no lo maneja la politica."""
        self.ensure_one()
        if self.state == "cancel":
            return None
        if self.meli_cancel_covered:
            return False
        code = (self._meli_cancel_return_reason_code(order_json) or "").strip().lower()
        if not code and self._meli_cancel_is_pack_splitted(order_json=order_json):
            code = "pack_splitted"
        details = None
        if code in _meli_cd.POLICY_AMBIGUOUS_CODES:
            ok, details = self._meli_cancel_payment_details(order_json=order_json, meli=meli, config=config)
            if not ok:
                _logger.warning("meli_cancel (por motivo) %s: sin dato de pago (%s) — no se acciona.", self.name, details)
                meli_message_post(
                    self,
                    "Cancelación de ML en espera: no se pudo leer el pago de la orden en MercadoLibre (%s), "
                    "que es lo que distingue una venta cubierta por ML de una cancelada. No se tocó nada; se "
                    "vuelve a intentar en la próxima sincronización." % details,
                    config=config, once_key="cancel-reason-nopay-%s" % self.id)
                return False
        reason = _meli_cd.classify_cancel_reason(code, details)
        if reason == _meli_cd.REASON_DEFAULT:
            return None
        if reason == _meli_cd.REASON_PACK_SPLIT:
            # 26.288 (#caso-K04): medido en un cliente -- la gemela del split trae SU PROPIA salida
            # hecha; sin devolver la de esta venta la mercaderia sale dos veces. Gemela en Odoo
            # con salida propia 'done' => se devuelve la salida de esta venta (como A/B). Sin
            # gemela o gemela sin salida propia => como antes: nota + actividad, sin devolver.
            own_out = self.picking_ids.filtered(
                lambda pk: pk.state == "done" and pk.picking_type_code == "outgoing")
            twin_out = self.env["stock.picking"]
            twins = self.env["sale.order"]
            if own_out:
                try:
                    twins = self._meli_pack_splitted_twins()
                except Exception as e:
                    _logger.warning("meli_cancel %s: no se pudo buscar la venta gemela: %s", self.name, e)
                twin_out = twins.mapped("picking_ids").filtered(
                    lambda pk: pk.state == "done" and pk.picking_type_code == "outgoing")
            if not (own_out and twin_out):
                return self._meli_cancel_pack_splitted_legacy(cancel_msg, config=config)
            text = ("pack dividido por MercadoLibre (pack_splitted): la venta gemela %s tiene su propia salida "
                    "hecha (%s), así que se cancela esta venta y se devuelve su salida (%s) para que la "
                    "mercadería no salga dos veces." % (
                        ", ".join(twins.mapped("name")), ", ".join(twin_out.mapped("name")),
                        ", ".join(own_out.mapped("name"))))
            if self.meli_cancel_decision != text:
                self.meli_cancel_decision = text
            meli_message_post(self, "Cancelación de MercadoLibre: %s Motivo ML: %s" % (text, cancel_msg),
                              config=config, once_key="cancel-packsplit-twin-%s" % self.id)
            ctx = {"meli_cancel_return_any_reason": True, "meli_cancel_policy_reason": reason,
                   "meli_cancel_pack_split_return": True}
            if self._meli_cancel_return_full_on():
                ctx["meli_cancel_return_full"] = True
            return ctx
        if reason == _meli_cd.REASON_COVERED:
            text = ("motivo '%s' con el pago cubierto por MercadoLibre (bpp_covered): ML le pagó la venta "
                    "al vendedor. Se mantiene como venta concretada: no se cancela, no se devuelve la "
                    "mercadería y no se toca la factura." % code)
            self.write({"meli_cancel_covered": True, "meli_cancel_decision": text})
            meli_message_post(self, "Cancelación de MercadoLibre: %s Motivo ML: %s" % (text, cancel_msg),
                              config=config, once_key="cancel-covered-%s" % self.id)
            return False
        if reason == _meli_cd.REASON_REVIEW:
            text = ("motivo '%s' sin dato de pago que permita saber si ML cubrió la venta: no se cancela "
                    "ni se mueve stock; revisarla en MercadoLibre." % code)
            if self.meli_cancel_decision != text:
                self.meli_cancel_decision = text
            meli_message_post(self, "⚠️ ACCIÓN REQUERIDA (cancelación de ML): %s Motivo ML: %s" % (text, cancel_msg),
                              config=config, once_key="cancel-review-%s" % self.id)
            self._meli_cancel_schedule_review(text, config=config)
            return False
        ctx = {"meli_cancel_return_any_reason": True, "meli_cancel_policy_reason": reason}
        if self._meli_cancel_return_full_on():
            ctx["meli_cancel_return_full"] = True
        if reason == _meli_cd.REASON_RETURN_REVIEW:
            ctx["meli_cancel_return_draft_review"] = True
            text = ("motivo '%s' (mediación/devolución, pago reintegrado al comprador): se cancela la venta y "
                    "la devolución de la salida queda SIN VALIDAR para decidirla con la resolución del reclamo." % code)
        else:
            text = "motivo '%s': se cancela la venta y se devuelve la salida hecha." % code
        if self.meli_cancel_decision != text:
            self.meli_cancel_decision = text
        return ctx

    def _meli_cancel_after_legacy(self, result, order_json=None, config=None):
        """Cierre del camino legacy. Con la politica por motivo y una mediacion (D): crear la
        devolucion SIN VALIDAR recien ahora (la venta ya esta cancelada, la cascada no la toca)
        y la actividad de revision."""
        if not self.env.context.get("meli_cancel_return_draft_review"):
            return result
        pending = self._meli_cancel_return_pending_pickings()
        if pending:
            self.with_context(meli_return_mode_force="draft")._meli_cancel_goods_return(
                order_json=order_json, config=config)
        rets = self.env["stock.move"].search([
            ("origin_returned_move_id", "in", pending.mapped("move_ids").ids),
            ("state", "!=", "cancel")]).mapped("picking_id") if pending else self.env["stock.picking"]
        self._meli_cancel_schedule_review(
            "Mediación/devolución de MercadoLibre: revisar la resolución del reclamo. %s" % (
                rets and ("Devolución sin validar: %s. Validarla si el producto volvió; cancelarla si no "
                          "vuelve." % ", ".join(rets.mapped("name")))
                or "No hay salida hecha para devolver."), config=config)
        return result

    def _meli_unresolved_posted_invoices(self):
        """Facturas de cliente publicadas que SIGUEN sin resolver (no revertidas por NC)."""
        return self.invoice_ids.filtered(
            lambda inv: inv.state == 'posted' and inv.move_type == 'out_invoice'
            and not _meli_invoice_is_reversed(inv))

    def _meli_cancel_finish(self, cancel_msg):
        """Pasos 3-5 de la cancelacion: desbloquear, cancelar la venta DE VERDAD y dejar en
        el chatter lo que realmente paso. Compartido por los modos 'legacy' y 'por_estado_ml'.
        :return: True SOLO si la venta quedo en state == 'cancel'."""
        was_cancelled = self.state == 'cancel'  # 26.412: sólo la TRANSICIÓN dispara el stock
        # 3. Desbloquear si la orden esta bloqueada o en estado done
        is_locked = self.state == 'done' or ('locked' in self._fields and self.locked)
        if is_locked:
            try:
                self.action_unlock()
            except Exception as e:
                _logger.warning("meli_cancel_with_detail: no se pudo desbloquear la orden %s: %s", self.name, e)

        # 4. Cancelar la orden de venta
        #    _meli_action_cancel() distingue el dict del wizard del bool de la cancelación
        #    real y devuelve si la venta QUEDÓ en 'cancel'. Nunca se asume que canceló.
        cancelled = False
        if self.state == 'cancel':
            cancelled = True
        elif self.state in ['draft', 'sale', 'sent', 'done']:
            try:
                cancelled = self._meli_action_cancel()
            except Exception as e:
                _logger.error("meli_cancel_with_detail: no se pudo cancelar la orden %s: %s", self.name, e, exc_info=True)
                # 26.453 (un caso): el cron reintenta mientras la venta no cancele => el mismo error se
                # escribía en CADA pasada. Una vez por venta y por error (la clave lleva el hash del
                # detalle: un error distinto sí se avisa). Guarda de legado: si el chatter ya lo
                # tiene sin marca (ventas anteriores a 26.453), tampoco se repite.
                fail_detail = str(e)
                fail_body = "No se pudo cancelar la orden automáticamente: %s. Gestionar manualmente." % fail_detail
                fail_key = "cancel-fail-%s-%s" % (self.id, self._meli_short_hash(fail_detail))
                if meli_message_already_posted(self, fail_key) or meli_message_text_posted(self, fail_body):
                    _logger.info("meli_cancel_with_detail: %s — aviso de cancelación fallida ya en el chatter", self.name)
                else:
                    self.message_post(
                        body=meli_message_body_with_marker(fail_body, fail_key),
                        message_type=order_message_type
                    )
        else:
            _logger.warning(
                "meli_cancel_with_detail: la orden %s está en state=%s — no es un estado cancelable.",
                self.name, self.state,
            )

        # 5. Postear el motivo de cancelacion en el chatter de la orden.
        #    SÓLO si realmente se canceló: el defecto que motivó este cambio no era que
        #    fallara, era que DEJABA ESCRITO que había cancelado una venta que seguía viva.
        #    Un chatter que miente es peor que un error, porque cierra la investigación.
        #    26.453 (un caso): la sincronización vuelve a pasar por acá
        #    con la venta YA cancelada (confirm_ml llama a meli_cancel_with_detail sin mirar el
        #    estado) y el motivo se escribía de nuevo en CADA sync. Ahora:
        #      - TRANSICIÓN (se canceló en esta pasada): se escribe, como siempre;
        #      - ya estaba cancelada: sólo si el aviso todavía no está (marca once_key, o el mismo
        #        texto sin marca en ventas anteriores a 26.453).
        #    Sigue con message_post directo y order_message_type: no cambia la visibilidad.
        if cancelled:
            done_key = "cancel-done-%s" % self.id
            if was_cancelled and (meli_message_already_posted(self, done_key)
                                  or meli_message_text_posted(self, cancel_msg)):
                _logger.info("meli_cancel_with_detail: %s ya cancelada y con el aviso en el chatter", self.name)
            else:
                self.message_post(body=meli_message_body_with_marker(cancel_msg, done_key),
                                  message_type=order_message_type)
        else:
            meli_message_post(
                self,
                "⚠️ MercadoLibre canceló este pedido y la venta en Odoo NO pudo cancelarse "
                "(estado actual: %s). Requiere gestión manual. Motivo ML: %s"
                % (self.state, cancel_msg),
                once_key="cancel-so-notcancelled-%s" % self.id,
            )

        # 6. 26.412 (un caso): ML repone sola la unidad al cancelar la venta => republicar el stock
        #    de Odoo o retener la variante en 0 (config «Al cancelarse una venta en ML»). Sin red
        #    acá: la publicación sale después del commit (models/meli_cancel_stock.py).
        if cancelled and not was_cancelled:
            self._meli_cancel_stock_followup(config=self._meli_cancel_config(None))

        return cancelled

    def is_meli_order_fulfillment( self ):
        res = False
        res = self.meli_shipment_logistic_type and "fulfillment" in self.meli_shipment_logistic_type

        return res

    def is_pricelist_meli( self, meli=None, config=None ):
        res = False
        #config ok y pricelist existe
        res = config and config.mercadolibre_pricelist and config.mercadolibre_pricelist.id
        res = res and ( config.mercadolibre_pricelist.id == self.pricelist_id.id )
        return res

    def meli_repair_missing_pickings(self):
        """Repair sale orders that are confirmed (state='sale') but have stock.move
        records with picking_id=NULL.  This can happen when an exception inside
        action_confirm() is silently caught, leaving the SO confirmed but without
        a delivery order.

        Strategy: call _assign_picking() directly on the orphan moves so that
        Odoo creates (or reassigns) the picking without re-running full procurement.
        Safe to call multiple times (idempotent).
        """
        repaired = 0
        skipped = 0
        skipped_cancelled = 0
        for so in self:
            if so.state not in ('sale', 'done'):
                skipped += 1
                continue
            # caso-K57 (Hito, Smarttrack #5121): una venta CANCELADA en ML que en Odoo
            # sigue en sale/done (la cancelacion no se pudo aplicar: _meli_action_cancel
            # "NO quedo cancelada", banner meli_cancel_pending_banner) suele tener los
            # moves huerfanos de la entrega cancelada. Repararla le RE-CREA el albaran y
            # la mercaderia vuelve a reservarse/despacharse para una venta que ML ya no
            # cobra. La cancelacion se resuelve por su flujo (meli_cancel_with_detail);
            # aca no se repara.
            if so.meli_status == 'cancelled':
                skipped += 1
                skipped_cancelled += 1
                _logger.info(
                    "meli_repair_missing_pickings: SO %s (id=%d) cancelada en ML (meli_status=cancelled) — no se re-crea la entrega",
                    so.name, so.id
                )
                continue
            orphan_moves = self.env['stock.move'].search([
                ('picking_id', '=', False),
                ('state', 'in', ['confirmed', 'waiting', 'partially_available', 'assigned']),
                ('sale_line_id.order_id', '=', so.id),
            ])
            if not orphan_moves:
                skipped += 1
                continue
            _logger.warning(
                "meli_repair_missing_pickings: SO %s (id=%d) has %d orphan moves — attempting _assign_picking()",
                so.name, so.id, len(orphan_moves)
            )
            for move in orphan_moves:
                try:
                    move.with_context(
                        tracking_disable=True,
                        mail_notrack=True,
                        meli_skip_stock_update=True,
                    )._assign_picking()
                    repaired += 1
                except Exception as e:
                    _logger.error(
                        "meli_repair_missing_pickings: failed to assign picking for move %d on SO %s: %s",
                        move.id, so.name, e, exc_info=True
                    )
        _logger.info("meli_repair_missing_pickings: repaired=%d skipped=%d", repaired, skipped)
        if repaired:
            msg = "Entrega reparada correctamente. Recargá la página para ver el botón de entrega."
            msg_type = 'success'
        elif skipped_cancelled:
            msg = "La venta está cancelada en MercadoLibre: no se re-crea la entrega. Procesá la cancelación."
            msg_type = 'warning'
        else:
            msg = "No se encontraron movimientos de stock huérfanos para reparar."
            msg_type = 'warning'
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Reparar entrega',
                'message': msg,
                'type': msg_type,
                'sticky': False,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    def _meli_return_done_pickings(self, config=None):
        """Create return pickings for done outgoing pickings when MeLi cancels the order."""
        # ------------------------------------------------------------------ #
        #  OLA 2 del mapeo de cancelaciones: el eje MERCADERIA como POLITICA  #
        # ------------------------------------------------------------------ #
        # `mercadolibre_return_mode`:
        #   none  -> no crear la devolucion
        #   draft -> crearla y dejarla reservada (el comportamiento historico)
        #   done  -> crearla Y VALIDARLA  <-- DEFAULT
        #
        # POR QUE EL DEFAULT ES 'done', Y POR QUE EL ORDEN ES EL FIX (OLA 1.2):
        # meli_cancel_with_detail() llama a este metodo en el PASO 1 y a
        # _meli_action_cancel() en el PASO 4. El action_cancel() del core
        # (sale_stock/models/sale_order.py) cancela
        # picking_ids.filtered(lambda p: p.state != 'done'), asi que una
        # devolucion que queda en 'assigned' NACE Y MUERE EN EL MISMO SEGUNDO
        # mientras el chatter le dice al cliente "Devolucion creada
        # automaticamente". Validandola ACA -- dentro del paso 1, antes del
        # paso 4 -- queda en 'done' y la cascada ya no la toca. Si se validara
        # DESPUES del action_cancel, la cascada la agarra igual: no alcanza con
        # validar, hay que validar ANTES.
        # El estado destino lo zanjo el cliente: un cliente, ticket un caso
        # ("que pasen automaticamente a estado Hecho al procesarse la
        # cancelacion"). Medido antes del fix: de 4 devoluciones automaticas
        # sobrevivio UNA (MLF/IN/00973), y solo porque su orden NO se cancelo.
        #
        # OJO MULTI-CUENTA (bug del un caso, y otra vez el un caso en un cliente):
        # _get_config() devuelve `mercadolibre.configuration` cuando hay cuenta
        # de conexion, NO res.company. Un campo declarado solo en res.company
        # cae al `in config._fields` -> False y la opcion queda APAGADA EN
        # SILENCIO. El gemelo vive en
        # meli_oerp_multiple/models/connection_configuration.py y DEBE declarar
        # el MISMO default.
        config = self._meli_cancel_config(config)
        # 26.171 (E3, caso-K13): envío FULL => el stock lo gestiona MercadoLibre en su fulfillment.
        # Nunca devolución automática a un almacén propio (en 18/19 el guard de "sin
        # cantidades" NO las salteaba: mira la cantidad ENTREGADA, que es > 0). Es lo que ya
        # decidía `por_estado_ml` (SHIP_FULFILLMENT => no mover stock) y lo que dice la ayuda.
        # 26.278 (#caso-K04): con la politica por motivo y meli_oerp.cancel_return_full=1 el cliente
        # lleva el stock del deposito FULL en Odoo: la devolucion vuelve a la ubicacion de origen.
        # 26.306 (#caso-K16): el parametro vale SOLO, tambien en modo legacy (sin by_reason). Sin el
        # parametro en 1 nada cambia. Siguen mandando cancel_return_reasons, pack_splitted y
        # mercadolibre_return_mode, y el chequeo de "ya devuelta" evita duplicar.
        full_return = self.env.context.get('meli_cancel_return_full') or self._meli_cancel_return_full_on()
        if self.is_meli_order_fulfillment() and not full_return and self.picking_ids.filtered(
                lambda p: p.state == "done" and p.picking_type_code == "outgoing"):
            _logger.info("_meli_return_done_pickings: %s es FULL -> no se crea devolucion", self.name)
            meli_message_post(self, "Cancelación de ML: envío FULL (el stock lo gestiona MercadoLibre en su "
                                    "fulfillment). No se crea devolución automática al almacén.",
                              config=config, once_key="ret-full-%s" % self.id)
            return
        return_mode = self._meli_return_mode(config)
        if return_mode == 'none':
            _logger.info(
                "_meli_return_done_pickings: mercadolibre_return_mode='none' -> no se crean devoluciones para %s",
                self.name)
            return

        ReturnWiz = self.env["stock.return.picking"]
        for picking in self.picking_ids.filtered(
            lambda p: p.state == "done" and p.picking_type_code == "outgoing"
        ):
            # Skip if a return already exists for this picking.
            # Correct check: look for moves that reference this picking's moves as their origin.
            # (origin_returned_move_id is set on the RETURN move, not the original OUT move,
            # so checking it on picking.move_ids was always False — causing duplicate returns.)
            # [caso de un cliente] Tambien cuenta una devolucion CANCELADA: si el usuario la
            # cancelo (p.ej. venta FULL que ML reemplazo por otra con nuevo ID: la mercaderia nunca
            # salio ni volvio a su deposito), es una decision tomada y no se vuelve a crear. Antes se
            # excluian las canceladas y confirm_ml -> meli_cancel_with_detail la regeneraba en el
            # ciclo siguiente (128 salidas con 2 a 4 devoluciones automaticas desde el 1-sep).
            # MISMO criterio en _meli_cancel_return_pending_pickings (26.221).
            already_returned = self.env['stock.move'].search_count([
                ('origin_returned_move_id', 'in', picking.move_ids.ids),
            ])
            if already_returned:
                continue
            try:
                wiz = ReturnWiz.with_context(active_id=picking.id, active_ids=[picking.id], active_model="stock.picking").create({})
                # --- Poblar las líneas del wizard (Odoo 16.0) -------------------------------
                # En 16.0 `product_return_moves` se llena en @api.onchange('picking_id')
                # (core stock/wizard/stock_picking_return.py) y los onchange NO corren en
                # create() -> el wizard nace VACÍO y _create_returns() tira siempre
                # "Please specify at least one non-zero quantity.". O sea: en 16.0 la
                # devolución automática nunca funcionó, y el cron reintentaba para siempre.
                # En 17.0+ el mismo campo es compute+store (depends='picking_id'), así que
                # ya viene poblado y este bloque no hace nada.
                if "product_return_moves" in wiz._fields and not wiz.product_return_moves:
                    if hasattr(wiz, "_onchange_picking_id"):
                        wiz._onchange_picking_id()
                if hasattr(wiz, "action_create_returns_all"):
                    # Odoo 18+: el core ya NO precalcula product_return_moves.quantity
                    # (siempre nace en 0 — ver stock/wizard/stock_picking_return.py
                    # _prepare_stock_return_picking_line_vals_from_move). Ese cálculo
                    # ("entregado - ya devuelto") se movió a action_create_returns_all(),
                    # que hay que llamar en vez de action_create_returns() directo o
                    # SIEMPRE da "Especifique al menos una cantidad diferente a cero"
                    # (visto en prod: picking done con qty entregada > 0, no un caso FULL
                    # sin stock real). El guard de cantidad-cero pasa a mirar la cantidad
                    # ENTREGADA en los moves originales (no product_return_moves, que acá
                    # siempre es 0) para seguir saltando limpio los casos sin nada real
                    # que devolver.
                    # stock.move.scrapped NO existe en el core de Odoo 19 (medido:
                    # 16.0 tiene scrapped y NO scrap_id; 17.0 y 18.0 tienen los dos;
                    # 19.0 tiene solo scrap_id). Leerlo por nombre fijo levantaba
                    # AttributeError dentro del except de mas abajo, que lo loguea como
                    # "Error creating return" y deja el cron REINTENTANDO PARA SIEMPRE
                    # (un cliente: caso-K87 ocurrencias en un dia sobre un unico picking).
                    # El guard se resuelve contra _fields para servir a las 4 versiones.
                    _scrap_field = False
                    for _f in ("scrapped", "scrap_id"):
                        if _f in picking.move_ids._fields:
                            _scrap_field = _f
                            break
                    if not sum(picking.move_ids.filtered(lambda m: m.state != "cancel" and not (_scrap_field and m[_scrap_field])).mapped("quantity")):
                        _logger.info("Return omitida para %s: sin cantidades entregadas a devolver.", picking.name)
                        continue
                    wiz.action_create_returns_all()
                elif hasattr(wiz, "action_create_returns"):
                    # RAMA MUERTA (dejada por compatibilidad si algún core la expone sola).
                    # Verificado contra el core de las 4 versiones: 18.0/19.0 tienen
                    # action_create_returns Y action_create_returns_all -> gana la rama de
                    # arriba; 16.0/17.0 no tienen ninguna de las dos -> caen a create_returns.
                    # Nadie pasa por acá. El guard queda igual que arriba por las dudas.
                    if "product_return_moves" in wiz._fields and not sum(wiz.product_return_moves.mapped("quantity")):
                        _logger.info("Return omitida para %s: sin cantidades a devolver (FULL).", picking.name)
                        continue
                    wiz.action_create_returns()
                elif hasattr(wiz, "create_returns"):
                    # Odoo 16.0/17.0: acá llegan de verdad. product_return_moves.quantity ya
                    # viene precalculado (compute en 17.0, onchange forzado arriba en 16.0).
                    # MISMO guard de cantidad-cero que las otras ramas: sin esto,
                    # create_returns() tira 'Especifique al menos una cantidad diferente a
                    # cero' y el cron reintenta cada ~5 min PARA SIEMPRE (visto en prod:
                    # 514 ERROR/día y 2047 mensajes de spam en el chatter de 2 órdenes).
                    # Típico de pickings FULL cuyo stock vive en el fulfillment de ML.
                    if "product_return_moves" in wiz._fields and not sum(wiz.product_return_moves.mapped("quantity")):
                        _logger.info("Return omitida para %s: sin cantidades a devolver (FULL).", picking.name)
                        continue
                    wiz.create_returns()
                else:
                    _logger.warning("stock.return.picking: no create_returns method found")
                    meli_message_post(self, "No se pudo devolver el albarán %s automáticamente: método no encontrado. Gestionar manualmente." % picking.name,
                                      once_key="ret-nomethod-%s" % picking.id)
                    continue
                # La devolucion recien creada se busca por los moves que apuntan a los
                # del picking original -- el MISMO criterio que el guard de duplicados
                # de mas arriba. (Las 4 versiones del core devuelven act_window con el
                # res_id del picking nuevo -- medido por meli-keeper 28-sep --; se busca
                # por los moves para usar el mismo criterio que el guard de duplicados.)
                _ret_pickings = self.env['stock.move'].search([
                    ('origin_returned_move_id', 'in', picking.move_ids.ids),
                    ('state', '!=', 'cancel'),
                ]).mapped('picking_id')
                _validated = False
                if return_mode == 'done' and _ret_pickings:
                    for _rp in _ret_pickings:
                        try:
                            # SAVEPOINT (patron del un caso): button_validate() escribe quants
                            # ANTES de que pueda saltar un ValidationError (p.ej.
                            # stock_no_negative). Sin savepoint la escritura PARCIAL queda
                            # persistida y la transaccion envenenada. Aviso de meli-keeper, 28-sep.
                            with self.env.cr.savepoint():
                                self._meli_validate_picking(_rp)
                        except Exception as ve:
                            _logger.error("Error validando la devolucion %s del albaran %s: %s",
                                          _rp.name, picking.name, ve, exc_info=True)
                    _validated = bool(_ret_pickings) and all(_rp.state == 'done' for _rp in _ret_pickings)
                # El chatter dice el estado REAL. El mensaje viejo ("Devolucion creada
                # automaticamente") era verdadero por un segundo y falso despues, porque
                # el paso 4 la cancelaba: le mentia al cliente sobre stock que nunca se
                # movio.
                _ret_names = ", ".join(_ret_pickings.mapped("name")) or "-"
                if _validated:
                    meli_message_post(self, "Devolución creada y VALIDADA automáticamente para albarán %s (orden cancelada por MeLi): %s." % (picking.name, _ret_names))
                elif return_mode == 'done':
                    meli_message_post(self, "Devolución creada para albarán %s (%s) pero NO se pudo validar: al cancelar la orden puede quedar cancelada y el stock NO vuelve. Revisar manualmente." % (picking.name, _ret_names),
                                      once_key="ret-notdone-%s" % picking.id)
                elif self.env.context.get('meli_cancel_return_draft_review'):
                    meli_message_post(self, "Devolución creada SIN VALIDAR para revisión (mediación de MercadoLibre) del albarán %s (%s): validarla si la mercadería volvió, o cancelarla si no vuelve, según la resolución del reclamo." % (picking.name, _ret_names))
                else:
                    meli_message_post(self, "Devolución creada automáticamente para albarán %s (%s). Queda SIN validar por configuración (Devolución al cancelar = 'Crear sin validar'): la cancelación de la orden la va a cancelar." % (picking.name, _ret_names))
            except Exception as e:
                _logger.error("Error creating return for picking %s: %s", picking.name, e, exc_info=True)
                # once_key: este camino lo dispara un cron que reintenta indefinidamente
                # mientras la orden no se pueda cancelar. Sin la marca, el mismo aviso se
                # repostea en cada ciclo (era la mitad del spam del chatter).
                meli_message_post(self, "No se pudo devolver el albarán %s automáticamente. Error: %s. Gestionar manualmente." % (picking.name, str(e)),
                                  once_key="ret-error-%s" % picking.id)

    _MELI_READY_NOTE = "Monto correcto, listo para confirmar venta."

    def _meli_ready_note_posted(self):
        """True si la venta ya tiene el aviso 'Monto correcto…' (con o sin marca once:
        las ventas anteriores a 26.171 lo tienen sin marca)."""
        self.ensure_one()
        if not self.id:
            return False
        return bool(self.env['mail.message'].sudo().search_count([
            ('model', '=', self._name), ('res_id', '=', self.id),
            ('body', 'like', self._MELI_READY_NOTE)], limit=1))

    def meli_confirm_ready( self, meli=None, config=None ):
        """Evalúa, SIN efectos secundarios, si la venta ML está lista para confirmar.

        Devuelve una tupla (ready: bool, reason: str). `reason` queda vacío cuando
        `ready` es True; si no, contiene un motivo legible para mostrar al usuario.

        Es el corazón de `confirm_ml` extraído como helper read-only para que tanto
        la confirmación como el wizard de importación (pestaña "Ventas incompletas")
        compartan exactamente la misma matemática (mismo amount_to_invoice, misma
        tolerancia con cupón/retenciones, misma comparación con/sin envío).

        Notas:
        - Las órdenes canceladas NO son "incompletas": se reportan ready=True con
          reason vacío para que el llamador las excluya del listado de incompletas.
        - Devuelve también el detalle numérico embebido en `reason` cuando hay
          mismatch, igual que el mensaje MELI de confirm_ml.
        """
        # Órdenes canceladas: NO son incompletas (las maneja confirm_ml aparte).
        if self.meli_status == "cancelled":
            return (True, "")

        # Sin pedido de venta no se puede evaluar el monto.
        # 26.391: el motivo distingue "ML no informó el precio" de "SKU sin vincular".
        _no_price = self._meli_items_without_price()
        if not self.order_line:
            return (False, self._meli_no_lines_reason(_no_price))
        if _no_price:
            return (False, "ML no informó el precio del ítem (el SKU sí está vinculado): %s. "
                           "Revise el precio de la línea antes de confirmar." % _no_price)

        amount_to_invoice = self.meli_amount_to_invoice( meli=meli, config=config )
        # coupon_amount es costo de ML, no del vendedor — el SO ya tiene el precio completo.
        # La tolerancia extendida se mantiene como safety-net para órdenes anteriores al fix
        # que todavía tengan el descuento aplicado en líneas.
        _tolerance = 1.1
        _coupon = abs(self.meli_coupon_amount or 0.0)
        if _coupon > 0:
            _tolerance = max(_tolerance, _coupon * 1.3)
        # If retention taxes are on SO lines (legacy, without withholding module),
        # add back their amounts so the check compares like-for-like.
        # Skip withholding-on-payment taxes — they belong on the payment, not SO lines.
        tax_field = SaleOrderLineTaxField(self)
        _has_wth = 'is_withholding_tax_on_payment' in self.env['account.tax']._fields
        _retention_total = 0.0
        for line in self.order_line:
            if line.price_unit <= 0:
                continue
            for tax in line[tax_field]:
                if tax.amount < 0:
                    if _has_wth and tax.is_withholding_tax_on_payment:
                        continue
                    _retention_total += abs(line.price_subtotal * tax.amount / 100.0)
        _amount_total_before_retentions = self.amount_total + _retention_total
        _diff_direct = abs( float(amount_to_invoice) - _amount_total_before_retentions )
        # For self_service logistics the SO has no shipping line, but
        # meli_paid_amount (and thus amount_to_invoice) includes the shipping
        # amount. Accept if the diff is fully explained by shipping.
        _shipping = self._meli_so_buyer_shipping()
        _diff_no_ship = abs( float(amount_to_invoice) - _shipping - _amount_total_before_retentions ) if _shipping > 0 else _diff_direct
        confirm_cond = (amount_to_invoice > 0) and (
            _diff_direct < _tolerance
            or (_shipping > 0 and _diff_no_ship < _tolerance)
        )
        if not confirm_cond:
            serror = (
                "MELI: Condition not met: meli_paid_amount and amount_total doesn't match, "
                "check products missings, taxes and discounts. "
                "(amount_to_invoice=%.2f, amount_total=%.2f, diff=%.2f, diff_no_ship=%.2f, tolerance=%.2f, "
                "coupon=%.2f, seller_discount=%.2f)"
            ) % (
                amount_to_invoice or 0, self.amount_total or 0,
                _diff_direct, _diff_no_ship,
                _tolerance, _coupon, self.meli_discount_seller_amount or 0,
            )
            missing = self._meli_items_without_product()
            if missing:
                serror += " Falta(n) en la venta, sin producto vinculado en Odoo: %s." % missing
            return (False, serror)

        return (True, "")

    def _meli_items_without_price(self):
        """26.391: items de las ordenes ML de esta venta CON producto vinculado pero sin precio
        informado por ML (unit_price vacio)."""
        self.ensure_one()
        parts = []
        morders = 'meli_orders' in self._fields and self.meli_orders
        for mo in (morders or []):
            for oi in mo.order_items:
                if oi.product_id and _meli_price_or_none(oi.unit_price) is None:
                    parts.append("item %s SKU %s x%s" % (oi.order_item_id or '?', oi.seller_sku or '-', oi.quantity or 0))
        return "; ".join(parts)

    def _meli_no_lines_reason(self, no_price=None):
        """26.391: motivo de "sin lineas" que distingue la causa (antes decia siempre "SKU sin vincular")."""
        self.ensure_one()
        no_price = no_price if no_price is not None else self._meli_items_without_price()
        if no_price:
            return "Sin líneas de venta: ML no informó el precio del ítem (el SKU sí está vinculado): %s" % no_price
        missing = self._meli_items_without_product()
        if missing:
            return "Sin líneas de venta / producto no encontrado (SKU sin vincular): %s" % missing
        morders = 'meli_orders' in self._fields and self.meli_orders
        if morders and not any(mo.order_items for mo in morders):
            return "Sin líneas de venta: ML no informó los ítems de la orden"
        return "Sin líneas de venta / producto no encontrado (SKU sin vincular)"

    def _meli_items_without_product(self):
        """[26.231] Items de las ordenes ML de esta venta que no tienen producto en
        Odoo (publicacion sin vincular / SKU que no coincide). Son la causa mas comun de
        "lo cobrado no coincide con el total": la venta queda sin esa linea (caso medido: un
        item de un pack con SKU mal escrito en la publicacion)."""
        self.ensure_one()
        parts = []
        morders = 'meli_orders' in self._fields and self.meli_orders
        for mo in (morders or []):
            for oi in mo.order_items:
                if oi.product_id:
                    continue
                parts.append("item %s%s SKU %s \"%s\" x%s $%s" % (
                    oi.order_item_id or '?',
                    (" var %s" % oi.order_item_variation_id) if oi.order_item_variation_id else "",
                    oi.seller_sku or '-', (oi.order_item_title or '')[:60],
                    oi.quantity or 0, oi.unit_price or '?'))
        return "; ".join(parts)

    # 26.377: guarda "envío desconocido" antes de confirmar.
    MELI_WAIT_SHIPMENT_PARAM = "meli_oerp.confirm_wait_shipment_hours"
    MELI_WAIT_SHIPMENT_DEFAULT_HOURS = 1.0  # caso-K41 #caso-K62: 6 -> 1 h a pedido del cliente (reputación)
    MELI_WAIT_SHIPMENT_TAG = "MELI: envío sin tipo logístico"
    MELI_WAIT_SHIPMENT_TAG_LIMIT = "MELI: tope de espera del envío"

    def meli_order_no_shipping( self ):
        """26.378: ¿ML marcó la venta SIN envío («acordar la entrega»)? Tag ``no_shipping`` en TODOS
        los pedidos ML de la venta (un pack sin envío lo trae en cada pedido). Sin red: lee los tags
        guardados del último pedido leído."""
        self.ensure_one()
        orders = self.meli_orders
        if not orders:
            return False
        for mo in orders:
            tags = mo.tags or ""
            if "'no_shipping'" not in tags and '"no_shipping"' not in tags:
                return False
        return True

    def meli_confirm_wait_shipment( self, config=None ):
        """26.377: ¿hay que esperar al envío antes de confirmar? Devuelve el motivo (str) o False.

        La regla de confirmación (FULL / no FULL) y el tipo de pedido dependen del logistic_type del
        envío. Si la venta tiene shipping.id pero la consulta del envío falló (fetch_shipment), el
        logistic_type queda vacío y la venta se confirmaba con la regla NO FULL: una FULL reservaba
        stock del depósito propio. Ahora queda en presupuesto (nota única en el chatter) y se confirma
        en la próxima actualización de la orden, que vuelve a leer el envío.

        Un envío leído nunca queda vacío (se guarda logistic_type o, si no hay, mode), así que la
        espera sólo ocurre cuando la consulta falló. Sin llamadas de red: sólo lee la venta.

        SIN shipping.id (26.378): ML marca la venta sin envío («acordar la entrega» con el comprador)
        con el tag ``no_shipping`` en el pedido (``shipping={"id": null}`` + ``no_shipping``). Con esa
        marca NO se espera: no habrá envío y la venta se confirma en el alta por la regla NO FULL. Sin
        shipping.id y SIN la marca, el envío todavía no existe (ML lo crea después) y podría ser FULL:
        espera igual que con envío sin leer, con el mismo tope.

        TOPE: ir.config_parameter ``meli_oerp.confirm_wait_shipment_hours`` (default 1 h, contadas
        desde la creación de la venta en Odoo; 0 = no esperar, comportamiento anterior). Pasado el
        tope se confirma con la regla NO FULL y se avisa en el chatter para revisar tipo y depósito.
        """
        self.ensure_one()
        if self.state not in ("draft", "sent"):
            return False
        if not self.meli_shipping_id:
            if self.meli_order_no_shipping():
                return False  # acordar entrega: ML no va a crear envío
        elif self.meli_shipment_logistic_type:
            return False
        else:
            ship = self.meli_shipment
            if ship and (ship.logistic_type or ship.mode):
                return False

        ICP = self.env["ir.config_parameter"].sudo()
        try:
            hours = float(ICP.get_param(self.MELI_WAIT_SHIPMENT_PARAM, self.MELI_WAIT_SHIPMENT_DEFAULT_HOURS))
        except (TypeError, ValueError):
            hours = self.MELI_WAIT_SHIPMENT_DEFAULT_HOURS
        if hours <= 0:
            return False

        start = self.create_date or fields.Datetime.now()
        elapsed = (fields.Datetime.now() - start).total_seconds() / 3600.0

        ship_ref = self.meli_shipping_id or "todavía no creado por ML"
        if elapsed < hours:
            msg = ("%s (envío %s): la venta queda en presupuesto hasta conocer si es FULL o no FULL. "
                   "Se confirma sola en la próxima actualización de la orden. Tope de espera: %s h."
                   % (self.MELI_WAIT_SHIPMENT_TAG, ship_ref, ("%g" % hours)))
            meli_message_post(self, msg, config=config, once_key="wait-shipment-%s" % self.id)
            _logger.info("MELI SO %s espera envío %s (%.2f/%s h)", self.id, ship_ref, elapsed, hours)
            return msg

        meli_message_post(self, (
            "%s (envío %s): pasaron %s h sin poder leer el envío; se confirma con la regla NO FULL. "
            "Si la venta era FULL, revisar el tipo de pedido y el depósito del albarán."
            % (self.MELI_WAIT_SHIPMENT_TAG_LIMIT, ship_ref, ("%g" % hours))),
            config=config, once_key="wait-shipment-limit-%s" % self.id)
        _logger.warning("MELI SO %s: tope de espera del envío %s vencido, confirma NO FULL", self.id, ship_ref)
        return False

    def confirm_ml( self, meli=None, config=None ):
        try:
            #_logger.info("meli_oerp confirm_ml")
            company = (config and 'company_id' in config._fields and config.company_id) or self.env.user.company_id
            config = config or company
            res = {}

            stock_picking = self.env["stock.picking"]

            #cancelling with no conditions, here because paid_amount is 0, dont use confirm_cond
            if (self.meli_status=="cancelled"):
                cancel_msg = "Orden cancelada por MercadoLibre."
                if self.meli_status_detail:
                    cancel_msg += " Motivo: %s" % self.meli_status_detail
                # meli_cancel_with_detail already calls _meli_return_done_pickings() internally.
                # Do NOT call it here too — that caused duplicate IN return pickings per cron cycle.
                self.meli_cancel_with_detail(cancel_msg, meli=meli, config=config)
                return res

            # Misma matemática que antes, ahora vía helper read-only compartido con
            # el wizard de importación. confirm_cond conserva idéntico comportamiento.
            confirm_ready, serror = self.meli_confirm_ready( meli=meli, config=config )
            confirm_cond = confirm_ready
            if not confirm_cond:
                # FIX un caso (un cliente, tickets un caso): evitar spam en chatter.
                # El cron reintenta la orden cada ciclo (afecta ordenes con amount_total=0 sin
                # lineas) y re-posteaba siempre. Postear solo si no hay ya un "Condition not met"
                # en los ultimos ~5 mensajes.
                # [26.231] El chequeo "ultimos 5 mensajes" no alcanzaba: cada ciclo agrega
                # mensajes de seguimiento (cambios de total) y el aviso se repetia igual (una venta
                # medida: 113 veces). Ahora UNA vez por motivo (mismos importes = mismo aviso).
                meli_message_post(self, serror, config=config,
                                  once_key="confirm-cond-%s-%s" % (self.id, self._meli_short_hash(serror)))
                return {'error': serror}

            # 26.377: con envío pero sin tipo logístico conocido no se confirma (ver
            # meli_confirm_wait_shipment). Sin llamadas de red: sólo lee lo que ya está en la venta.
            wait_error = self.meli_confirm_wait_shipment( config=config )
            if wait_error:
                return {'error': wait_error}

            if (self.state in ['draft']):
                # 26.171 (E4, caso-K13): el cron reintenta la confirmación cada ~10 min mientras la
                # venta siga en cotización (p.ej. sin existencia) y este aviso se repetía en
                # CADA pasada (prod de un cliente: 4 veces en 25 min en la misma venta). Una vez por venta.
                if not self._meli_ready_note_posted():
                    meli_message_post(self, self._MELI_READY_NOTE, config=config,
                                      once_key="confirm-ready-%s" % self.id, routine=True)

            #check currency
            pricelist_is_meli = self.is_pricelist_meli(meli=meli, config=config)
            confirm_cond = confirm_cond and pricelist_is_meli
            if not confirm_cond:
                serror = "MELI: Condition not met: pricelist is not correct, check partners property_product_pricelist."
                meli_message_post(self, serror, config=config)
                return {'error': serror}

            if (self.is_meli_order_fulfillment()):

                if ( config.mercadolibre_order_confirmation_full and "paid_confirm" in config.mercadolibre_order_confirmation_full):
                    _cres = self.meli_confirm_order( meli=meli, config=config )
                    if _cres and _cres.get('error'):
                        # un caso: la confirmación falló y se revirtió (sigue cotización); no entregar ni facturar.
                        return _cres

                if (config.mercadolibre_order_confirmation_full and "paid_delivered" in config.mercadolibre_order_confirmation_full):

                    _cres = self.meli_confirm_order( meli=meli, config=config )
                    if _cres and _cres.get('error'):
                        # un caso: la confirmación falló y se revirtió (sigue cotización); no entregar ni facturar.
                        return _cres

                    res = self.meli_deliver( meli=meli, config=config )


                if (config.mercadolibre_order_confirmation_full=="paid_confirm_with_invoice" or config.mercadolibre_order_confirmation_full=="paid_delivered_with_invoice"):
                    self.meli_create_invoice( meli=meli, config=config )

            else:

                if (config.mercadolibre_order_confirmation and "paid_confirm" in config.mercadolibre_order_confirmation):
                    _cres = self.meli_confirm_order( meli=meli, config=config )
                    if _cres and _cres.get('error'):
                        # un caso: la confirmación falló y se revirtió (sigue cotización); no entregar ni facturar.
                        return _cres

                if (config.mercadolibre_order_confirmation and "paid_delivered" in config.mercadolibre_order_confirmation):

                    _cres = self.meli_confirm_order( meli=meli, config=config )
                    if _cres and _cres.get('error'):
                        # un caso: la confirmación falló y se revirtió (sigue cotización); no entregar ni facturar.
                        return _cres

                    res = self.meli_deliver( meli=meli, config=config )

                if (config.mercadolibre_order_confirmation=="paid_confirm_with_invoice" or config.mercadolibre_order_confirmation=="paid_delivered_with_invoice"):
                    self.meli_create_invoice( meli=meli, config=config )


        except Exception as e:
            # Log diagnostic context. Use self.id (in-memory) and str(e) only —
            # do NOT access ORM fields (self.name, self.state) because the DB
            # transaction may be aborted (InFailedSqlTransaction).
            try:
                _logger.error(
                    "MELI confirm_ml EXCEPTION on SO id=%s: %s",
                    self.id, str(e), exc_info=True,
                )
            except Exception:
                _logger.error("MELI confirm_ml EXCEPTION (cannot log details): %s", str(e))
            return { 'error': str(e) }
        #_logger.info("meli_oerp confirm_ml ended.")

        # Post-confirmation integrity check: warn if SO is confirmed but has no picking.
        if self.state in ('sale', 'done') and not self.picking_ids:
            orphan = self.env['stock.move'].search([
                ('picking_id', '=', False),
                ('state', 'not in', ['cancel', 'draft']),
                ('sale_line_id.order_id', '=', self.id),
            ])
            if orphan:
                _logger.warning(
                    "MELI confirm_ml POST-CHECK: SO '%s' (id=%d) confirmed but has %d "
                    "orphan moves with no picking — attempting auto-repair",
                    self.name, self.id, len(orphan)
                )
                try:
                    self.meli_repair_missing_pickings()
                except Exception as repair_err:
                    _logger.error("meli_repair_missing_pickings failed for SO %s: %s",
                                  self.name, repair_err, exc_info=True)

        # un caso: el chequeo de arriba excluye los moves en 'draft', que son justamente
        # los que deja un abastecimiento fallido (venta confirmada, move sin confirmar,
        # sin albarán). No se autorrepara acá — relanzar puede generar una COMPRA —:
        # se avisa UNA vez por venta y se deja la acción "MELI: Relanzar abastecimiento".
        if self.state in ('sale', 'done'):
            try:
                draft_orphan = self._meli_draft_moves_without_picking()
                if draft_orphan:
                    _logger.warning(
                        "MELI confirm_ml POST-CHECK: SO '%s' (id=%d) confirmed with %d draft "
                        "moves without picking (failed procurement)",
                        self.name, self.id, len(draft_orphan))
                    meli_message_post(
                        self,
                        "Venta confirmada pero %d línea(s) sin entrega: el abastecimiento no se completó "
                        "(%s). Revisar existencia / precio de proveedor y usar la acción "
                        "\"MELI: Relanzar abastecimiento\"." % (
                            len(draft_orphan), ", ".join(draft_orphan.mapped('product_id.display_name'))),
                        config=config, once_key="confirm-draft-moves-%s" % self.id)
            except Exception as chk_err:
                _logger.error("MELI confirm_ml POST-CHECK draft moves failed for SO id=%s: %s",
                              self.id, chk_err)

        return res

    def _meli_draft_moves_without_picking(self):
        self.ensure_one()
        return self.env['stock.move'].search([
            ('picking_id', '=', False),
            ('state', '=', 'draft'),
            ('sale_line_id.order_id', '=', self.id),
        ])

    def action_meli_relaunch_procurement(self):
        """un caso — Reparación de ventas ya afectadas: confirmadas con moves en 'draft'
        sin albarán. Por venta, dentro de un savepoint: _action_confirm() de esos moves
        (re-evalúa la regla: si ahora hay existencia sale de stock; si no, intenta
        comprar) + _action_assign(). Resultado en el chatter. Si vuelve a fallar, la
        venta queda exactamente como estaba. Sin llamadas de red."""
        ok, fail, skip = 0, 0, 0
        for so in self:
            if so.state not in ('sale', 'done'):
                skip += 1
                continue
            moves = so._meli_draft_moves_without_picking()
            if not moves:
                skip += 1
                continue
            prods = ", ".join(moves.mapped('product_id.display_name'))
            try:
                with self.env.cr.savepoint():
                    confirmed = moves._action_confirm()
                    confirmed._action_assign()
                    left = so._meli_draft_moves_without_picking()
                    if left:
                        raise UserError("quedan %d movimiento(s) sin confirmar" % len(left))
                ok += 1
                pickings = so.picking_ids.filtered(lambda p: p.state != 'cancel')
                meli_message_post(
                    so, "Abastecimiento relanzado para %s. Entrega(s): %s." % (
                        prods, ", ".join(pickings.mapped('name')) or '-'))
            except Exception as e:
                fail += 1
                detail = so._meli_exception_text(e)
                _logger.warning("MELI relaunch procurement FAILED on SO %s (id=%s): %s", so.name, so.id, detail)
                meli_message_post(
                    so, so._meli_confirm_failure_message(
                        detail, prefix="No se pudo relanzar el abastecimiento",
                        suffix=" La venta queda como estaba."),
                    once_key="relaunch-fail-%s-%s" % (so.id, so._meli_short_hash(detail)))
        msg = "Relanzadas: %d · Fallaron: %d · Sin nada que relanzar: %d" % (ok, fail, skip)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'MELI: Relanzar abastecimiento',
                'message': msg,
                'type': 'success' if (ok and not fail) else 'warning',
                'sticky': bool(fail),
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    def meli_fix_team( self, meli=None, config=None ):
        so = self
        if not so:
            return None

        company = (config and "company_id" in config._fields and config.company_id) or so.company_id or self.env.user.company_id

        seller_team = (config and config.mercadolibre_seller_team) or None
        seller_user = (config and config.mercadolibre_seller_user) or None

        #_logger.info("meli_fix_team: company: "+str(company.name)
        #            +" seller_team:"+str(seller_team and seller_team.name))


        team_id = so.sudo().team_id
        user_id = so.sudo().user_id
        warehouse_id = so.sudo().warehouse_id

        #_logger.info("meli_fix_team: so.team_id: "+str(team_id and team_id.name)+ " warehouse_id: "+str(warehouse_id and warehouse_id.company_id.name) )
        #_logger.info("check warehouse_id company")
        if (warehouse_id and warehouse_id.company_id and (warehouse_id.company_id.id != company.id)):
            #unassign, wrong warehouse_id company
            so.sudo().write( { 'warehouse_id': None } )
        #_logger.info("check team")
        # Un equipo SIN compañía (company_id vacío) es válido en cualquier compañía:
        # solo se reasigna/limpia si tiene una compañía distinta o si está vacío. Así
        # no se pisa un equipo seteado a mano (mismo patrón que warehouse_id arriba).
        if (team_id and team_id.company_id and team_id.company_id.id != company.id) or not team_id:
            # Un seller_team SIN compañía (company_id vacío) también es válido y debe
            # ASIGNARSE: solo se descarta si tiene una compañía distinta a la de la orden.
            # (Antes se exigía company_id == company → un seller_team sin compañía no
            #  pasaba y caía al else, dejando el equipo en None: por eso "no se asignaba".)
            seller_team_ok = seller_team and (not seller_team.company_id or seller_team.company_id.id == company.id)
            if seller_team_ok:
                if not team_id or team_id.id != seller_team.id:
                    so.sudo().write( { 'team_id': seller_team.id } )
            else:
                #unassign: equipo de otra compañía y sin seller_team válido para reemplazarlo
                so.sudo().write( { 'team_id': None } )
        #_logger.info("check user id")
        # Mismo criterio que el team: respetar un vendedor seteado a mano que sea
        # válido para la compañía (está en sus company_ids); solo corregir cuando el
        # vendedor está vacío o no puede operar en la compañía.
        user_company_ok = bool(user_id and company.id in user_id.company_ids.ids)
        if (user_id and not user_company_ok) or not user_id:
            if seller_user:
                so.sudo().write( { 'user_id': seller_user.id } )
            else:
                so.sudo().write( { 'user_id': None } )

    def meli_oerp_update( self ):
        res = {}
        for order in self:
            if order.meli_orders:
                res = order.meli_orders[0].orders_update_order()
            # Auto-repair: if SO is confirmed but has no picking, fix orphan moves
            # caso-K57 (Hito): nunca para una venta cancelada en ML (ver meli_repair_missing_pickings).
            if order.state in ('sale', 'done') and not order.picking_ids and order.meli_status != 'cancelled':
                orphan = self.env['stock.move'].search([
                    ('picking_id', '=', False),
                    ('state', 'in', ['confirmed', 'waiting', 'partially_available', 'assigned']),
                    ('sale_line_id.order_id', '=', order.id),
                ], limit=1)
                if orphan:
                    order.meli_repair_missing_pickings()
        return res

    def meli_oerp_print( self ):
        res = {}
        for order in self:
            if order.meli_shipment:
                res = order.meli_shipment.shipment_print( include_ready_to_print=True )
        return res



    def _ml_get_purchase_price_from_amount(
        self,
        product,
        amount,
        amount_type="tax_included",  # 'tax_included' or 'tax_excluded'
        quantity=1.0,
    ):
        """Return a *tax-excluded* unit price (base) for purchase_price.

        - amount_type = 'tax_included': `amount` is gross (with all taxes)
        - amount_type = 'tax_excluded': `amount` is already net/base
        """

        self.ensure_one()
        amount = float(amount or 0.0)

        if not product:
            return amount

        # 1) Taxes for this product & company
        taxes = product.taxes_id.filtered(lambda t: t.company_id == self.company_id)

        # 2) Fiscal position mapping
        if self.fiscal_position_id:
            #taxes = self.fiscal_position_id.map_tax(taxes, product, self.partner_id)
            taxes = map_tax_compat(
                self.fiscal_position_id, taxes, product, self.partner_id
            )

        if not taxes:
            #_logger.info(
            #    "_ml_get_purchase_price_from_amount > no taxes, returning amount as base: %s",
            #    amount,
            #)
            return self.currency_id.round(amount)

        #_logger.info(
        #    "_ml_get_purchase_price_from_amount > product:%s amount:%s amount_type:%s taxes:%s",
        #    product, amount, amount_type, taxes.ids,
        #)

        # CASE A: amount is already tax-excluded
        if amount_type == "tax_excluded":
            # Just let Odoo normalize price_include taxes if any,
            # but base is basically the amount.
            res = taxes.compute_all(
                amount,
                currency=self.currency_id,
                quantity=quantity,
                product=product,
                partner=self.partner_id,
                handle_price_include=True,
            )
            base = res["total_excluded"] / (quantity or 1.0)
            #_logger.info(
            #    "_ml_get_purchase_price_from_amount > tax_excluded res:%s base:%s",
            #    res, base,
            #)
            return self.currency_id.round(base)

        # CASE B: amount is tax-included and taxes are price_excluded (your case)
        # We compute a ratio using a dummy base=1.0
        # so we can reverse GROSS -> NET.
        # This assumes all relevant taxes are price_include=False (as in your log).
        dummy = taxes.compute_all(
            1.0,
            currency=self.currency_id,
            quantity=1.0,
            product=product,
            partner=self.partner_id,
            handle_price_include=True,
        )
        total_excluded = dummy["total_excluded"]
        total_included = dummy["total_included"]

        #_logger.info(
        #    "_ml_get_purchase_price_from_amount > dummy res:%s total_excluded:%s total_included:%s",
        #    dummy, total_excluded, total_included,
        #)

        if not total_excluded or not total_included or total_included == total_excluded:
            # Fallback: no effect of taxes or odd config; assume amount ~ base
            base = amount
        else:
            # e.g. with 21% IVA:
            # total_excluded = 1.0
            # total_included = 1.21
            # factor = 1.21; base = gross / 1.21
            factor = total_included / total_excluded
            base = amount / factor

        #_logger.info(
        #    "_ml_get_purchase_price_from_amount > final base (unit):%s from gross:%s",
        #    base, amount,
        #)

        # Divide by quantity if needed (in your case quantity=1.0 for fee)
        base_unit = base / (quantity or 1.0)
        return self.currency_id.round(base_unit)

    _unique_meli_order_id = versions.UniqueIndex('meli_order_id', message='Meli Order id already exists!')
    _sql_constraints = versions.sql_constraints_if_no_unique_index([
        ('unique_meli_order_id', 'meli_order_id', 'Meli Order id already exists!'),
    ])

    meli_cancel_banner = fields.Html(
        compute='_compute_meli_cancel_banner',
        string='Banner cancelación ML',
        sanitize=False,
    )

    @api.depends('meli_status_detail', 'state')
    def _compute_meli_cancel_banner(self):
        for order in self:
            detail = (order.meli_status_detail or '').strip().lstrip('|').strip()
            if not detail or order.state != 'cancel':
                order.meli_cancel_banner = False
                continue

            # Parse: "code: description (solicitado por: X, fecha: Y)"
            code = desc = by_raw = date_raw = ''
            m = re.match(
                r'^(\w+):\s*(.+?)(?:\s*\(solicitado\s+por:\s*([^,]+),\s*fecha:\s*([^)]+)\))?$',
                detail.strip(),
            )
            if m:
                code     = m.group(1) or ''
                desc     = (m.group(2) or '').strip()
                by_raw   = (m.group(3) or '').strip()
                date_raw = (m.group(4) or '').strip()
            else:
                desc = detail

            code_es = _MELI_CANCEL_CODES_ES.get(
                code, code.replace('_', ' ').title() if code else 'Motivo desconocido'
            )
            by_es = _MELI_REQUESTED_BY_ES.get(by_raw.lower(), by_raw) if by_raw else ''

            # Format ISO date → dd/mm/YYYY HH:MM
            date_display = date_raw
            if date_raw:
                try:
                    from datetime import datetime as _dt
                    date_display = _dt.fromisoformat(date_raw[:19]).strftime('%d/%m/%Y %H:%M')
                except Exception:
                    pass

            code_line = Markup(
                '<div style="margin-bottom:4px;">'
                '<span style="font-size:13px;color:#495057;">'
                '<b>Código:</b> {ce} '
                '<span style="color:#888;font-size:11px;">({c})</span>'
                '</span></div>'
            ).format(ce=html_escape(code_es), c=html_escape(code)) if code else Markup('')

            desc_line = Markup(
                '<div style="margin-bottom:4px;">'
                '<span style="font-size:13px;color:#495057;">'
                '<b>Descripción original:</b> {d}'
                '</span></div>'
            ).format(d=html_escape(desc)) if desc else Markup('')

            meta_parts = []
            if by_es:
                meta_parts.append(Markup('<b>Solicitado por:</b> {v}').format(v=html_escape(by_es)))
            if date_display:
                meta_parts.append(Markup('<b>Fecha:</b> {v}').format(v=html_escape(date_display)))
            meta_line = Markup(
                '<div style="font-size:12px;color:#6c757d;margin-top:2px;">{c}</div>'
            ).format(c=Markup(' &nbsp;·&nbsp; ').join(meta_parts)) if meta_parts else Markup('')

            order.meli_cancel_banner = Markup("""
<div style="position:relative;overflow:hidden;background:#fff8e1;
            border-left:5px solid #e53935;border-radius:4px;
            padding:14px 20px 14px 16px;margin-bottom:12px;">
  <div style="position:absolute;top:18px;right:-24px;background:#e53935;
              color:#fff;font-size:10px;font-weight:700;padding:5px 44px;
              transform:rotate(45deg);letter-spacing:1.5px;
              box-shadow:0 1px 4px rgba(0,0,0,.25);white-space:nowrap;">
    CANCELADO ML
  </div>
  <div style="display:flex;align-items:flex-start;gap:12px;padding-right:70px;">
    <span style="font-size:28px;line-height:1;flex-shrink:0;">🚫</span>
    <div>
      <div style="font-size:15px;font-weight:700;color:#b71c1c;margin-bottom:8px;">
        Orden cancelada por MercadoLibre
      </div>
      {cl}{dl}{ml}
    </div>
  </div>
</div>
""").format(cl=code_line, dl=desc_line, ml=meta_line)

    # -----------------------------------------------------------------------
    # Banner: cancelado en ML pero NO cancelado en Odoo (acción requerida)
    # -----------------------------------------------------------------------
    meli_cancel_pending_banner = fields.Html(
        compute='_compute_meli_cancel_pending_banner',
        string='Alerta: cancelación ML pendiente en Odoo',
        sanitize=False,
        # El cartel lee facturas, envíos y albaranes: sin sudo, el perfil que abre la venta sin permiso
        # sobre alguno de ellos (p.ej. depósito) recibía un error de acceso en lugar de la venta.
        compute_sudo=True,
    )

    # un caso: el banner de arriba sirve para UNA venta abierta a mano. Esto es lo mismo pero
    # BUSCABLE: almacenado e indexado, para que Administración pueda LISTAR de una las
    # ventas que MercadoLibre canceló y en Odoo siguen vivas (y por lo tanto facturadas y
    # sin cobrar). Hasta ahora ese listado se armaba a mano por soporte, y el número
    # cambiaba con el criterio de quien lo armaba.
    meli_cancel_pending = fields.Boolean(
        string='Cancelado en ML, vivo en Odoo',
        compute='_compute_meli_cancel_pending',
        store=True, index=True, readonly=True,
        help='Verdadero cuando MercadoLibre informó el pedido como CANCELADO y la venta en '
             'Odoo NO está cancelada. Suele significar que hay una factura publicada sin '
             'resolver: revisar si corresponde nota de crédito.',
    )

    @api.depends('meli_status', 'state')
    def _compute_meli_cancel_pending(self):
        for order in self:
            order.meli_cancel_pending = bool(
                order.meli_status == 'cancelled' and order.state != 'cancel'
            )

    # 26.672: lo que falta resolver de una cancelación de ML, AUNQUE la venta ya esté cancelada
    # en Odoo. Stored para poder filtrar (Órdenes y Cotizaciones).
    meli_cancel_followup = fields.Boolean(
        string="ML: cancelación con pendientes", compute='_compute_meli_cancel_followup',
        store=True, index=True, readonly=True,
        help="MercadoLibre canceló la orden y queda algo por resolver en Odoo: la propia venta sin cancelar, "
             "una salida todavía abierta, unidades entregadas sin devolución hecha (falta crearla, está sin "
             "validar, fue parcial o se anuló) o una factura publicada sin nota de crédito por el total. "
             "Incluye las ventas ya canceladas en Odoo. Es la misma condición que muestra el cartel.")

    def _meli_cancel_return_report(self):
        """Estado REAL de la devolución de cada salida HECHA de la venta (26.674).

        El vínculo vive en la ENTRADA: `origin_returned_move_id` apunta a la salida; desde la salida
        es `returned_move_ids`. (Antes se miraba `origin_returned_move_id` sobre la salida: siempre
        vacío, y el cartel pedía «Crear devolución» aunque ya existiera.)

        :return: lista de dicts {picking, state, returns, saldo}; state ∈
          'missing'   no hay ninguna devolución → crearla (por el saldo)
          'pending'   hay devolución sin validar/cancelar → completarla (validar lo recibido)
          'partial'   devoluciones hechas por menos de lo entregado → queda saldo
          'done'      devuelto todo lo entregado
          'cancelled' sólo hay devoluciones anuladas (no se regeneran solas) → queda saldo sin acreditar
        Manda el SALDO (entregado − devuelto hecho): anular un comprobante no acredita el destino de las
        unidades, así que con saldo nunca se da por resuelta.
        """
        self.ensure_one()

        def _qty(m):
            return m.product_uom._compute_quantity(m.quantity_done, m.product_id.uom_id, round=False)

        res = []
        for p in self.picking_ids.filtered(lambda x: x.state == 'done' and x.picking_type_code == 'outgoing'):
            moves = p.move_ids.filtered(lambda m: m.state == 'done')
            rmoves = moves.mapped('returned_move_ids')
            rpicks = rmoves.mapped('picking_id')
            done_r = rpicks.filtered(lambda r: r.state == 'done')
            cancel_r = rpicks.filtered(lambda r: r.state == 'cancel')
            open_r = rpicks - done_r - cancel_r
            delivered, returned = {}, {}
            for m in moves:
                delivered[m.product_id] = delivered.get(m.product_id, 0.0) + _qty(m)
            for m in rmoves.filtered(lambda m: m.state == 'done'):
                returned[m.product_id] = returned.get(m.product_id, 0.0) + _qty(m)
            saldo = {pr: q - returned.get(pr, 0.0) for pr, q in delivered.items()
                     if meli_qty_positive(pr.uom_id, q - returned.get(pr, 0.0))}
            if open_r:
                state = 'pending'
            elif not saldo:
                state = 'done'
            elif done_r:
                state = 'partial'
            elif cancel_r:
                state = 'cancelled'
            else:
                state = 'missing'
            res.append({'picking': p, 'state': state, 'returns': rpicks, 'saldo': saldo,
                        'open': open_r, 'done': done_r, 'cancelled': cancel_r})
        return res

    def _meli_cancel_invoice_report(self):
        """Facturas publicadas con algo SIN regularizar (nota de crédito publicada por menos del total).
        :return: lista de dicts {invoice, credited, resta, drafts, draft_total}, en moneda de la factura."""
        self.ensure_one()
        res = []
        for inv in self.invoice_ids.filtered(lambda i: i.move_type == 'out_invoice' and i.state == 'posted'):
            if inv.payment_state == 'reversed':
                continue
            revs = self.env['account.move']
            for _f in ('reversal_move_ids', 'reversal_move_id'):   # 18+ | 16/17
                if _f in inv._fields:
                    revs = inv[_f]
                    break

            def _total(moves):
                return sum(
                    r.amount_total if r.currency_id == inv.currency_id else r.currency_id._convert(
                        r.amount_total, inv.currency_id, r.company_id, r.invoice_date or fields.Date.today())
                    for r in moves)

            credited = _total(revs.filtered(lambda r: r.state == 'posted'))
            resta = inv.amount_total - credited
            if inv.currency_id.compare_amounts(resta, 0.0) > 0:
                drafts = revs.filtered(lambda r: r.state == 'draft')
                res.append({'invoice': inv, 'credited': credited, 'resta': resta,
                            'drafts': drafts, 'draft_total': _total(drafts)})
        return res

    def _meli_cancel_pending_items(self):
        """(devoluciones por resolver, facturas por regularizar) de una venta cancelada en ML."""
        self.ensure_one()
        rets = [r for r in self._meli_cancel_return_report() if r['state'] != 'done']
        return rets, self._meli_cancel_invoice_report()

    def _meli_cancel_is_pending(self):
        """ÚNICA condición de «cancelación de ML con pendientes»: la usan el filtro (stored) y el cartel,
        para que nunca se contradigan. La venta sin cancelar en Odoo ya es, por sí sola, un pendiente."""
        self.ensure_one()
        if self.meli_status != 'cancelled' or self.meli_cancel_covered:
            return False
        if self.state != 'cancel':
            return True
        rets, invs = self._meli_cancel_pending_items()
        return bool(rets or invs or self._meli_cancel_open_outs())

    @api.depends('meli_status', 'state', 'meli_cancel_covered', 'invoice_ids.payment_state', 'picking_ids.state', 'picking_ids.move_ids.state',
                 'picking_ids.move_ids.quantity_done', 'picking_ids.move_ids.returned_move_ids.state',
                 'picking_ids.move_ids.returned_move_ids.quantity_done',
                 'invoice_ids.state', 'invoice_ids.amount_total',
                 'invoice_ids.reversal_move_id.state', 'invoice_ids.reversal_move_id.amount_total')
    def _compute_meli_cancel_followup(self):
        for order in self:
            order.meli_cancel_followup = order._meli_cancel_is_pending()

    @api.depends('meli_status', 'state', 'meli_cancel_covered', 'meli_status_detail', 'meli_cancel_followup',
                 'invoice_ids.state', 'picking_ids.state', 'picking_ids.move_ids.returned_move_ids.state',
                 'invoice_ids.reversal_move_id.state')
    def _compute_meli_cancel_pending_banner(self):
        for order in self:
            # Sólo cuando ML canceló. Con la venta ya cancelada en Odoo, sólo mientras queden pendientes
            # (26.674).
            if not order._meli_cancel_is_pending():
                order.meli_cancel_pending_banner = False
                continue
            pend_invs = order._meli_cancel_invoice_report()

            # Parsear motivo de cancelación
            detail = (order.meli_status_detail or '').strip().lstrip('|').strip()
            code = desc = by_raw = date_raw = ''
            if detail:
                m = re.match(
                    r'^(\w+):\s*(.+?)(?:\s*\(solicitado\s+por:\s*([^,]+),\s*fecha:\s*([^)]+)\))?$',
                    detail.strip(),
                )
                if m:
                    code     = m.group(1) or ''
                    desc     = (m.group(2) or '').strip()
                    by_raw   = (m.group(3) or '').strip()
                    date_raw = (m.group(4) or '').strip()
                else:
                    desc = detail

            code_es = _MELI_CANCEL_CODES_ES.get(
                code, code.replace('_', ' ').title() if code else 'Motivo desconocido'
            )
            by_es = _MELI_REQUESTED_BY_ES.get(by_raw.lower(), by_raw) if by_raw else ''
            date_display = date_raw
            if date_raw:
                try:
                    from datetime import datetime as _dt
                    date_display = _dt.fromisoformat(date_raw[:19]).strftime('%d/%m/%Y %H:%M')
                except Exception:
                    pass

            reason_html = Markup('')
            if code_es or desc:
                reason_html = Markup(
                    '<div style="margin:6px 0 10px 0;padding:8px 12px;'
                    'background:rgba(0,0,0,.05);border-radius:4px;font-size:13px;">'
                    '<b>Motivo:</b> {ce}'
                    '{sep}{d}'
                    '{meta}'
                    '</div>'
                ).format(
                    ce=html_escape(code_es),
                    sep=Markup(' &mdash; ') if desc and desc != code_es else Markup(''),
                    d=html_escape(desc) if desc and desc != code_es else Markup(''),
                    meta=Markup(
                        '<span style="color:#888;font-size:12px;display:block;margin-top:3px;">'
                        '{by}{sep2}{fecha}'
                        '</span>'
                    ).format(
                        by=Markup('<b>Por:</b> {v}').format(v=html_escape(by_es)) if by_es else Markup(''),
                        sep2=Markup(' &nbsp;·&nbsp; ') if by_es and date_display else Markup(''),
                        fecha=Markup('<b>Fecha:</b> {v}').format(v=html_escape(date_display)) if date_display else Markup(''),
                    ) if (by_es or date_display) else Markup(''),
                )

            # Pasos según el estado REAL de cada devolución / factura (26.674)
            def _link(rec, action='stock.action_picking_tree_all', label=None):
                return Markup('<a href="/web#id={i}&amp;model={a}&amp;view_type=form">{n}</a>').format(
                    a=rec._name, i=rec.id, n=html_escape(label or rec.name or 'ID %s' % rec.id))

            def _links(recs):
                return Markup(', ').join(_link(x) for x in recs)

            def _saldo_txt(saldo):
                return ', '.join('%s × %s' % (pr.display_name, ('%g' % q)) for pr, q in saldo.items())

            def _money(amount, currency):
                return formatLang(self.env, amount, currency_obj=currency)

            steps_html = Markup('')
            step_n = 1
            open_outs = order._meli_cancel_open_outs()
            if open_outs:
                held = 'meli_cancel_held' in order._fields and order.meli_cancel_held
                steps_html += Markup(
                    '<li style="margin-bottom:6px;"><b>Paso {n}:</b> <b style="color:#b71c1c;">NO despachar</b> {outs}: '
                    'sigue abierta. {how}'
                    '<br/><span style="font-size:12px;color:#555;">Si alguien ya retiró el producto, comprobarlo '
                    'físicamente.</span></li>'
                ).format(n=step_n, outs=_links(open_outs), how=html_escape(
                    'La cancelación quedó retenida porque el envío figura entregado o el pago sigue acreditado: '
                    'revisarlo en Mercado Libre antes de anularla.' if held else
                    'Anularla y comprobar que se liberó la reserva.'))
                step_n += 1
            for r in order._meli_cancel_return_report():
                out, st = r['picking'], r['state']
                saldo_txt = html_escape(_saldo_txt(r['saldo']))
                if st == 'missing':
                    steps_html += Markup(
                        '<li style="margin-bottom:6px;"><b>Paso {n}:</b> Crear la devolución (albarán de entrada) '
                        'de {out} por: <b>{saldo}</b>'
                        '<br/><span style="font-size:12px;color:#555;">Ir al albarán → Devolver. Una sola devolución '
                        'por la cantidad que corresponda.</span></li>'
                    ).format(n=step_n, out=_link(out), saldo=saldo_txt)
                    step_n += 1
                elif st == 'pending' and not r['saldo']:
                    steps_html += Markup(
                        '<li style="margin-bottom:6px;"><b>Paso {n}:</b> Todo lo entregado en {out} ya volvió ({done}): '
                        'la devolución {rets} sobra. Anularla, <b>no validarla</b>.</li>'
                    ).format(n=step_n, out=_link(out), done=_links(r['done']), rets=_links(r['open']))
                    step_n += 1
                elif st == 'pending':
                    steps_html += Markup(
                        '<li style="margin-bottom:6px;"><b>Paso {n}:</b> Completar la devolución ya creada {rets} '
                        '(de {out}): abrirla y validar <b>sólo lo que efectivamente se recibió</b>. '
                        '{prev}Resta devolver <b>{saldo}</b>.'
                        '<br/><span style="font-size:12px;color:#555;">Si no vuelve, anularla: el caso sigue en '
                        'revisión hasta acreditar qué pasó con esas unidades.</span></li>'
                    ).format(n=step_n, rets=_links(r['open']), out=_link(out), saldo=saldo_txt,
                             prev=Markup('Ya se recibió una parte ({d}). ').format(d=_links(r['done'])) if r['done'] else '')
                    step_n += 1
                elif st == 'partial':
                    steps_html += Markup(
                        '<li style="margin-bottom:6px;"><b>Paso {n}:</b> Devolución parcial de {out} ({rets}): '
                        'resta devolver <b>{saldo}</b>.{anul}</li>'
                    ).format(n=step_n, out=_link(out), rets=_links(r['done']), saldo=saldo_txt,
                             anul=Markup(' La devolución {c} se anuló: eso no acredita qué pasó con esas unidades.').format(
                                 c=_links(r['cancelled'])) if r['cancelled'] else '')
                    step_n += 1
                elif st == 'done':
                    steps_html += Markup(
                        '<li style="margin-bottom:6px;color:#388e3c;">✓ Devolución hecha de {out}: {rets}</li>'
                    ).format(out=_link(out), rets=_links(r['done']))
                else:  # cancelled
                    steps_html += Markup(
                        '<li style="margin-bottom:6px;"><b>Paso {n}:</b> Devolución de {out} ANULADA ({rets}): '
                        'verificar cómo se resolvió; falta acreditar <b>{saldo}</b>.'
                        '<br/><span style="font-size:12px;color:#555;">No se regenera sola. Si se resolvió por otra '
                        'vía (ajuste, reintegro), no registrar un segundo ingreso: dejar el respaldo en la venta.</span></li>'
                    ).format(n=step_n, out=_link(out), rets=_links(r['cancelled']), saldo=saldo_txt)
                    step_n += 1
            for r in pend_invs:
                inv, cur = r['invoice'], r['invoice'].currency_id
                paid = inv.payment_state in ('paid', 'in_payment', 'partial')
                if r['drafts']:
                    # Una NC en borrador puede no tener número todavía (name vacío o '/').
                    drafts = Markup(', ').join(
                        Markup('{l} por <b>{m}</b>').format(
                            l=_link(d, 'account.action_move_out_refund_type',
                                    'Nota de crédito en borrador %s' % (
                                        d.name if d.name and d.name != '/' else '(ID %s)' % d.id)),
                            m=html_escape(_money(d.amount_total, d.currency_id)))
                        for d in r['drafts'])
                    falta = r['resta'] - r['draft_total']
                    what = Markup('{d}. Facturación tiene que revisarla y completarla; <b>no crear otra</b>.{f}').format(
                        d=drafts, f=Markup(' Aun con ella falta regularizar <b>{m}</b>.').format(
                            m=html_escape(_money(falta, cur))) if cur.compare_amounts(falta, 0.0) > 0 else '')
                else:
                    what = Markup('falta nota de crédito por <b>{m}</b>.'
                                  '<br/><span style="font-size:12px;color:#555;">Ir a la factura → Agregar Nota de '
                                  'Crédito</span>').format(m=html_escape(_money(r['resta'], cur)))
                steps_html += Markup(
                    '<li style="margin-bottom:6px;"><b>Paso {n}:</b> Regularizar la factura {inv}: {what}'
                    '<br/><span style="font-size:12px;color:#555;">Facturado {t} · Regularizado {c} · Saldo {s}{p}</span></li>'
                ).format(n=step_n, inv=_link(inv, 'account.action_move_out_invoice_type'), what=what,
                         t=html_escape(_money(inv.amount_total, cur)), c=html_escape(_money(r['credited'], cur)),
                         s=html_escape(_money(r['resta'], cur)),
                         p=' · La factura registra cobros: comprobar el reintegro' if paid else '')
                step_n += 1
            if not order.invoice_ids.filtered(lambda i: i.move_type == 'out_invoice' and i.state == 'posted'):
                steps_html += Markup(
                    '<li style="margin-bottom:6px;color:#555;">Sin factura publicada: no facturar lo cancelado.</li>')
            stopped = order.picking_ids.filtered(
                lambda p: p.state == 'cancel' and p.picking_type_code in ('outgoing', 'internal')
                and not any(p.move_ids.mapped('origin_returned_move_id')))
            # FULL entregado con la salida ANULADA y ninguna hecha: no es un freno exitoso, es una contradicción.
            ship = order.meli_shipment if 'meli_shipment' in order._fields else False
            full_out = bool(
                stopped and ship and ship.status == 'delivered'
                and 'returned' not in (ship.substatus or '') and order.is_meli_order_fulfillment()
                and not order.picking_ids.filtered(lambda p: p.state == 'done' and p.picking_type_code == 'outgoing'))
            if full_out:
                steps_html += Markup(
                    '<li style="margin-bottom:6px;"><b>Paso {n}:</b> Mercado Libre informa el envío FULL ENTREGADO y la '
                    'salida {names} está anulada: Odoo no descontó esas unidades. Comprobar si volvieron a FULL o si se '
                    'descontaron por otra vía; no recrear la salida sin verificarlo.</li>'
                ).format(n=step_n, names=_links(stopped))
                step_n += 1
            elif stopped and order.state != 'cancel':
                steps_html += Markup(
                    '<li style="margin-bottom:6px;color:#388e3c;">✓ Salidas no hechas frenadas (sin reservas): {names}</li>'
                ).format(names=Markup(', ').join(_link(x) for x in stopped))
            if order.state != 'cancel':
                steps_html += Markup(
                    '<li style="margin-bottom:4px;">'
                    '<b>Paso {n}:</b> Cancelar esta orden de venta manualmente'
                    '</li>'
                ).format(n=step_n)

            if order.state == 'cancel':
                title = 'Cancelada en MercadoLibre y en Odoo — quedan pendientes'
                subtitle = ('La venta figura cancelada, pero la mercadería y/o el comprobante todavía no '
                            'están resueltos. El estado de la venta por sí solo no cierra el seguimiento.')
            else:
                title = 'Cancelada en MercadoLibre — pendiente en Odoo'
                subtitle = ('ML canceló esta orden pero no se pudo cancelar automáticamente en Odoo '
                            'por existir entregas realizadas y/o facturas emitidas.')
            order.meli_cancel_pending_banner = Markup("""
<div style="background:#fff3e0;border-left:6px solid #f57c00;border-radius:4px;
            padding:16px 20px;margin-bottom:14px;position:relative;">
  <div style="position:absolute;top:14px;right:-20px;background:#f57c00;
              color:#fff;font-size:10px;font-weight:700;padding:5px 40px;
              transform:rotate(45deg);letter-spacing:1.5px;
              box-shadow:0 1px 4px rgba(0,0,0,.3);white-space:nowrap;">
    ACCIÓN REQUERIDA
  </div>
  <div style="padding-right:72px;">
    <div style="display:flex;align-items:center;gap:10px;margin-bottom:8px;">
      <span style="font-size:26px;line-height:1;">⚠️</span>
      <div>
        <div style="font-size:16px;font-weight:800;color:#e65100;line-height:1.2;">
          {title}
        </div>
        <div style="font-size:12px;color:#6d4c41;margin-top:2px;">
          {subtitle}
        </div>
      </div>
    </div>
    {reason}
    <div style="background:rgba(0,0,0,.04);border-radius:4px;padding:10px 14px;margin-top:8px;">
      <div style="font-size:13px;font-weight:700;color:#4e342e;margin-bottom:6px;">
        Pasos a seguir:
      </div>
      <ol style="margin:0;padding-left:20px;font-size:13px;color:#4e342e;">
        {steps}
      </ol>
    </div>
  </div>
</div>
""").format(reason=reason_html, steps=steps_html, title=title, subtitle=subtitle)

def _meli_item_ref(Item):
    """26.318: id del ítem para el log, sea el dict de ML o un mercadolibre.order_items (el armado del
    pack pasa el record: `Item.get(...)` sobre un record levantaba AttributeError en la guarda)."""
    try:
        if isinstance(Item, dict):
            _it = Item.get('item')
            return (_it.get('id') if isinstance(_it, dict) else None) or '-'
        return getattr(Item, 'order_item_id', None) or '-'
    except Exception:
        return '-'


def _meli_price_or_none(value):
    """26.391: precio de ML como float, o None si ML no lo informo (null, vacio, no numerico).
    ML puede devolver una orden PAGADA con unit_price / total_amount / paid_amount = null."""
    if value is None or value is False or value == '':
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class mercadolibre_orders(models.Model):
    _name = "mercadolibre.orders"
    _description = "Pedidos en MercadoLibre"

    _inherit = ['portal.mixin', 'mail.thread', 'mail.activity.mixin']

    def fix_locals(self,  Receiver={}, Buyer={} ):
        updated = {}

        country_id = self.country( Receiver=Receiver, Buyer=Buyer )
        state_id = self.state( country_id, Receiver=Receiver, Buyer=Buyer )
        city_name = self.city( Receiver=Receiver, Buyer=Buyer )

        # Brasil: mapear ciudad a res.city (usado por l10n_br y Odoo base)
        company = self.env.user.company_id
        if company.country_id.code == "BR" and city_name and "res.city" in self.env:
            res_city = self.env["res.city"].search([
                ('name', 'ilike', city_name),
                ('country_id', '=', country_id),
            ], limit=1)
            if not res_city and state_id:
                res_city = self.env["res.city"].search([
                    ('name', 'ilike', city_name),
                    ('state_id', '=', state_id),
                ], limit=1)
            if res_city:
                updated['city_id'] = res_city.id
                updated['city'] = res_city.name
                _logger.info("BR_CITY: city_id=%s (%s)", res_city.id, res_city.name)
            else:
                updated['city'] = city_name
                _logger.warning("BR_CITY: res.city nao encontrada para '%s' (country=%s state=%s)", city_name, country_id, state_id)

        if "l10n_co_cities.city" in self.env:
            city = self.env["l10n_co_cities.city"].search([('city_name','ilike',city_name)])

            if not city and state_id:
                _logger.warning("City not found for: "+str(city_name) + " state_id: "+str(state_id))
                #_logger.info(Search FIRST city for state: " + str(state_id))
                city = self.env["l10n_co_cities.city"].search([('state_id','=',state_id)])

            if city:
                #_logger.info(city)
                city = city[0]

                #_logger.info(Founded cities for state: " + str(state_id)+ " city_name: "+str(city.city_name))

                updated["cities"] = city.id

                postal = self.env["l10n_co_postal.postal_code"].search([('city_id','=',city.id)])
                if postal:
                    postal = postal[0]
                    updated["postal_id"] = postal.id
                else:
                    _logger.error("Postal code not found for: " + str(city.city_name)+ "["+str(city.id)+"]")
            else:
                _logger.error("City not found for: " + str(updated["city"]))

        return updated

    def _meli_receiver_from_shipment(self, Shipment):
        """[#caso-K58] receiver_address armado desde el envio ya guardado (mismo formato que el JSON de ML).

        Antes no llevaba `zip_code`: en cada import el contacto de ENTREGA se escribia con CP vacio
        (partner_delivery_id) y, en la misma vuelta, el camino de packs de shipment.py lo volvia a escribir
        con el CP del JSON. Dos cambios reales de direccion por import = dos mensajes de seguimiento
        (contact_address_inline) en el contacto, en cada resync.
        """
        return {
            'receiver_address': Shipment.receiver_address_line,
            'address_line': Shipment.receiver_address_line,
            'receiver_name': Shipment.receiver_address_name,
            'receiver_phone': Shipment.receiver_address_phone,
            'zip_code': Shipment.receiver_zip_code or '',
            'street_name': Shipment.receiver_street_name,
            'street_number': Shipment.receiver_street_number,
            'country': {
                'id': Shipment.receiver_country_code,
                'name': Shipment.receiver_country
            },
            'state': {
                'name': Shipment.receiver_state,
                'id': Shipment.receiver_state_code
            },
            'city': {
                'name': Shipment.receiver_city,
                'id': Shipment.receiver_city_code
            }
        }

    def street(self, Receiver={}, Buyer={} ):
        full_street = 'no street'
        if (Receiver and 'address_line' in Receiver):
            full_street = Receiver['address_line']
        if ( Buyer and 'billing_info' in Buyer and 'STREET_NAME' in Buyer['billing_info'] ):
            binfo = Buyer['billing_info']
            full_street = str( ('STREET_NAME' in binfo and binfo['STREET_NAME']) or '' )
            full_street+= str(' ') + str(('STREET_NUMBER' in binfo and binfo['STREET_NUMBER']) or '')
        return full_street

    def city(self,  Receiver={}, Buyer={} ):
        full_city = ''
        if (Receiver and 'city' in Receiver):
            full_city = Receiver['city']['name']
        if ( Buyer and 'billing_info' in Buyer and 'CITY_NAME' in Buyer['billing_info'] ):
            binfo = Buyer['billing_info']
            full_city = str(('CITY_NAME' in binfo and binfo['CITY_NAME']) or '')
        return full_city

    def state(self, country_id,  Receiver={}, Buyer={} ):
        full_state = ''
        state_id = False
        #_logger.info("Receiver:"+str(Receiver)+" country_id:"+str(country_id))
        if (Receiver and 'state' in Receiver):
            if ('id' in Receiver['state']):
                state = self.env['res.country.state'].search([('code','ilike',Receiver['state']['id']),('country_id','=',country_id)])
                if (len(state)):
                    state_id = state[0].id
                    return state_id
            id_ml = 'id' in Receiver['state'] and str(Receiver['state']['id']).split("-")
            #_logger.info(Receiver)
            #_logger.info(id_ml)
            if (id_ml and len(id_ml)==2):
                id = id_ml[1]
                state = self.env['res.country.state'].search([('code','ilike',id),('country_id','=',country_id)])
                if (len(state)):
                    state_id = state[0].id
                    return state_id
            if ('name' in Receiver['state']):
                full_state = Receiver['state']['name']
                state = self.env['res.country.state'].search(['&',('name','ilike',full_state),('country_id','=',country_id)])
                if (len(state)):
                    state_id = state[0].id

        if ( Buyer and 'billing_info' in Buyer and 'STATE_NAME' in Buyer['billing_info'] ):
            binfo = Buyer['billing_info']
            full_state = str(('STATE_NAME' in binfo and binfo['STATE_NAME']) or '')
            if (full_state=="Capital Federal"):
                full_state = "Ciudad Autónoma de Buenos Aires"
            state = self.env['res.country.state'].search(['&',('name','ilike',full_state),('country_id','=',country_id)])
            if (len(state)):
                state_id = state[0].id

        return state_id

    def country(self,  Receiver={}, Buyer={} ):
        full_country = ''
        country_id = False
        if (Receiver and 'country' in Receiver):
            if ('id' in Receiver['country']):
                country = self.env['res.country'].search([('code','like',Receiver['country']['id'])])
                if (len(country)):
                    country_id = country[0].id
                    return country_id
            if ('name' in Receiver['country']):
                full_country = Receiver['country']['name']
                country = self.env['res.country'].search([('name','like',full_country)])
                if (len(country)):
                    country_id = country.id
        if not country_id:
            # la compañía que vende, no la principal del usuario
            company = self.env['res.company'].browse(self.env.context.get('meli_sale_company_id')) or self.env.user.company_id
            country_id = company.country_id and company.country_id.id

        return country_id

    # ------------------------------------------------------------------------------------------
    # Direccion del contacto de facturacion: TODA de la misma fuente (billing_info).
    # Antes street/city/zip salian de billing_info y el estado del ENVIO: state() devuelve el del
    # receiver apenas matchea su codigo, sin mirar STATE_NAME. Resultado: un domicilio fiscal que no
    # existe (calle de Monterrey en Jalisco) en el CFDI (MX) o la provincia de la factura (AR).
    # ------------------------------------------------------------------------------------------
    def _meli_state_by_code_or_name(self, country_id, code=None, name=None):
        """res.country.state por codigo exacto (acepta 'MX-YUC' / 'YUC' / 'CMX') o por nombre. Nunca con
        un valor vacio: `name ilike ''` matchea TODOS los estados y devolvia el primero del pais."""
        State = self.env['res.country.state']
        if not country_id:
            return False
        code = str(code or '').strip()
        if code:
            for cand in (code, code.split('-')[-1]):
                st = cand and State.search([('code', '=ilike', cand), ('country_id', '=', country_id)], limit=1)
                if st:
                    return st.id
        name = str(name or '').strip()
        if name:
            if name == "Capital Federal":
                name = "Ciudad Autónoma de Buenos Aires"
            st = State.search([('name', '=ilike', name), ('country_id', '=', country_id)], limit=1)
            if not st:
                st = State.search([('name', 'ilike', name), ('country_id', '=', country_id)])
                st = st if len(st) == 1 else State
            if st:
                return st.id
        return False

    def _meli_billing_state_id(self, country_id, binfo, zip_code='', city='', Receiver=None):
        """Estado de facturacion SOLO desde datos de facturacion.
        1) codigo/nombre que trae billing_info; 2) res.city por CP (base_address_extended);
        3) mismo CP que el envio => mismo lugar => estado del envio (deducido por CP, no mezclado);
        4) AR: primera letra del CPA = codigo de provincia; 5) res.city por nombre, si es de UN solo estado.
        Si nada alcanza: False (vacio). Nunca el estado del envio a secas."""
        if not country_id:
            return False
        address = binfo.get('address') if isinstance(binfo.get('address'), dict) else {}
        st_v2 = address.get('state') if isinstance(address.get('state'), dict) else {}
        state_id = self._meli_state_by_code_or_name(
            country_id,
            code=binfo.get('STATE_CODE') or binfo.get('STATE_ID') or st_v2.get('code') or st_v2.get('id'),
            name=binfo.get('STATE_NAME') or st_v2.get('name'))
        if state_id:
            return state_id
        zip_code = str(zip_code or '').strip()
        City = 'res.city' in self.env and self.env['res.city']
        if zip_code and City is not False and 'zipcode' in City._fields:
            states = City.search([('zipcode', '=', zip_code), ('country_id', '=', country_id)]).mapped('state_id')
            if len(states) == 1:
                return states.id
        if zip_code and Receiver and isinstance(Receiver, dict):
            r_zip = str(Receiver.get('zip_code') or '').strip()
            if r_zip and r_zip == zip_code:
                r_state = Receiver.get('state') if isinstance(Receiver.get('state'), dict) else {}
                state_id = self._meli_state_by_code_or_name(country_id, code=r_state.get('id'), name=r_state.get('name'))
                if state_id:
                    return state_id
        country = self.env['res.country'].browse(country_id)
        if zip_code and country.code == 'AR' and zip_code[:1].isalpha():
            state_id = self._meli_state_by_code_or_name(country_id, code=zip_code[:1].upper())
            if state_id:
                return state_id
        city = str(city or '').strip()
        if city and City is not False:
            states = City.search([('name', '=ilike', city), ('country_id', '=', country_id)]).mapped('state_id')
            if len(states) == 1:
                return states.id
        return False

    def _meli_billing_address_vals(self, Receiver=None, Buyer=None):
        """Direccion de facturacion, toda desde billing_info. {} si billing_info no trae direccion.
        Sin claves vacias: un dato ausente no borra lo guardado (mismo criterio que #caso-K58)."""
        binfo = (Buyer and isinstance(Buyer, dict) and Buyer.get('billing_info')) or {}
        if not isinstance(binfo, dict):
            return {}
        address = binfo.get('address') if isinstance(binfo.get('address'), dict) else {}
        street_name = str(binfo.get('STREET_NAME') or address.get('street_name') or '').strip()
        street_number = str(binfo.get('STREET_NUMBER') or address.get('street_number') or '').strip()
        city = str(binfo.get('CITY_NAME') or address.get('city_name') or '').strip()
        zip_code = str(binfo.get('ZIP_CODE') or address.get('zip_code') or '').strip()
        st_v2 = address.get('state') if isinstance(address.get('state'), dict) else {}
        has_state = bool(binfo.get('STATE_NAME') or binfo.get('STATE_CODE') or st_v2.get('code') or st_v2.get('name'))
        if not (street_name or city or zip_code or has_state):
            return {}
        country_id = False
        b_country = str(binfo.get('COUNTRY_ID') or address.get('country_id') or '').strip()
        if b_country:
            country = self.env['res.country'].search([('code', '=ilike', b_country)], limit=1)
            country_id = country.id
        if not country_id:
            # el pais del sitio de ML (el del envio o el de la compania): mismo pais, no mezcla de domicilio
            country_id = self.country(Receiver=Receiver, Buyer=Buyer)
        vals = {
            'street': (street_name + ' ' + street_number).strip(),
            'city': city,
            'zip': zip_code,
            'country_id': country_id,
            'state_id': self._meli_billing_state_id(country_id, binfo, zip_code=zip_code, city=city, Receiver=Receiver),
        }
        return {k: v for k, v in vals.items() if v}

    def _meli_partner_address_vals(self, Receiver=None, Buyer=None):
        """Direccion para un contacto: la de facturacion entera si billing_info la trae; si no, la del envio
        entera (como antes). Nunca campos de una fuente mezclados con los de la otra."""
        vals = self._meli_billing_address_vals(Receiver=Receiver, Buyer=Buyer)
        if vals:
            return vals
        country_id = self.country(Receiver=Receiver)
        return {
            'street': self.street(Receiver),
            'city': self.city(Receiver),
            'country_id': country_id,
            'state_id': self.state(country_id, Receiver),
            'zip': (Receiver and isinstance(Receiver, dict) and str(Receiver.get('zip_code') or '').strip()) or '',
        }

    def buyer_additional_info(self, billing_info={} ):
        ret = {}

        ret['billing_info_doc_type'] = ('DOC_TYPE' in billing_info and billing_info['DOC_TYPE']) or ''
        ret['billing_info_doc_number'] = ('DOC_NUMBER' in billing_info and billing_info['DOC_NUMBER']) or ''

        ret["first_name"] = ("FIRST_NAME" in billing_info and billing_info["FIRST_NAME"]) or ""
        ret["last_name"] = ("LAST_NAME" in billing_info and billing_info["LAST_NAME"]) or ""
        ret["billing_info_business_name"] = ("BUSINESS_NAME" in billing_info and billing_info["BUSINESS_NAME"]) or ""
        ret["billing_info_street_name"] = ("STREET_NAME" in billing_info and billing_info["STREET_NAME"]) or ""
        ret["billing_info_street_number"] = ("STREET_NUMBER" in billing_info and billing_info["STREET_NUMBER"]) or ""
        ret["billing_info_city_name"] = ("CITY_NAME" in billing_info and billing_info["CITY_NAME"]) or ""
        ret["billing_info_state_name"] = ("STATE_NAME" in billing_info and billing_info["STATE_NAME"]) or ""
        ret["billing_info_zip_code"] = ("ZIP_CODE" in billing_info and billing_info["ZIP_CODE"]) or ""

        ret["billing_info_tax_type"] = ("TAXPAYER_TYPE_ID" in billing_info and billing_info["TAXPAYER_TYPE_ID"]) or ""

        ret['billing_info_doc_type'] = ret['billing_info_doc_type'] or ('doc_type' in billing_info and billing_info['doc_type']) or ''
        ret['billing_info_doc_number'] = ret['billing_info_doc_number'] or ('doc_number' in billing_info and billing_info['doc_number']) or ''

        ret["billing_info_economic_activity"] = ("ECONOMIC_ACTIVITY" in billing_info and billing_info["ECONOMIC_ACTIVITY"]) or ""
        ret["billing_info_neighborhood"] = ("NEIGHBORHOOD" in billing_info and billing_info["NEIGHBORHOOD"]) or ""
        ret["billing_info_vat_discriminating_billing"] = ("VAT_DISCRIMINATED_BILLING" in billing_info and billing_info["VAT_DISCRIMINATED_BILLING"]) or ""
        ret["billing_info_invoice_type"] = ("INVOICE_TYPE" in billing_info and billing_info["INVOICE_TYPE"]) or ""

        return ret

    def buyer_full_name( self, Buyer={}):

        full_name = ("name" in Buyer and Buyer['name']) or ""

        first_name = str( ('first_name' in Buyer and Buyer['first_name'] ) or '' )
        last_name = str( ('last_name' in Buyer and Buyer['last_name']) or '' )

        if first_name and last_name:
            # BUG-011: ML manda la razón social REPETIDA en first_name y last_name para
            # compradores empresa sin persona de contacto → no duplicar el nombre.
            if _meli_norm_name(first_name) == _meli_norm_name(last_name):
                last_name = ''
            else:
                first_name = first_name.capitalize()
                last_name = ' '+last_name.capitalize()

        full_name = first_name + last_name

        business_name = ('business_name' in Buyer and Buyer['business_name'])
        full_name = full_name or business_name or ''

        # Fallback to buyer ID if no name available
        if not full_name:
            buyer_id = Buyer.get('id')
            if buyer_id:
                full_name = "Cliente MeLi " + str(buyer_id)

        # Ultimate fallback - never return empty name (violates res_partner constraint)
        return full_name or "Cliente MercadoLibre"

    def zip_code( self, Receiver={}, Buyer={}):
        if ( Receiver and 'billing_info' in Receiver and 'ZIP_CODE' in Receiver['billing_info'] ):
            return Receiver['billing_info']["ZIP_CODE"]

        if ( Buyer and 'billing_info' in Buyer and 'ZIP_CODE' in Buyer['billing_info'] ):
            return Buyer['billing_info']["ZIP_CODE"]
        return ""

    def _meli_mx_selection_codes(self, model, fname):
        """Codigos validos de una seleccion (vacio si el campo no existe en el modelo)."""
        field = self.env[model]._fields.get(fname)
        if not field:
            return set()
        try:
            return set(field.get_values(self.env))
        except Exception:
            return set()

    def _meli_generic_vats_for(self, config=None, company=None):
        """VATs genericos de la cuenta (mercadolibre_generic_vats) o, vacio, los del pais de la compania."""
        raw = ''
        if config is not None and 'mercadolibre_generic_vats' in getattr(config, '_fields', {}):
            raw = config.mercadolibre_generic_vats or ''
        if not raw and company and company.country_id and company.country_id.code == 'MX':
            raw = ','.join(_MELI_MX_GENERIC_RFCS)
        return [v.strip().upper() for v in raw.split(',') if v.strip()]

    def _meli_mx_is_mlm(self, site_id=None, company=None):
        """MercadoLibre Mexico: el site_id de la orden; sin site_id, el pais de la compania."""
        if site_id:
            return str(site_id).strip().upper() == 'MLM'
        return bool(company and company.country_id and company.country_id.code == 'MX')

    def _meli_order_has_invoices(self, sorder):
        if not (sorder and sorder.id and 'invoice_ids' in sorder._fields):
            return False
        return bool(sorder.invoice_ids.filtered(lambda m: m.state != 'cancel'))

    def _meli_order_customer(self, config, partner_id, partner_invoice_id, partner_shipping_id,
                             sorder=None, contact_default=None, invoice_default=None):
        """[26.671, un cliente] (cliente, entrega) de la venta con «Usar el contacto fiscal como cliente del pedido».

        Opción apagada: devuelve lo mismo que recibe (salvo una venta que YA está a nombre del contacto
        fiscal: se queda así). Decisión pura en address_lock.order_customer_id.
        """
        option = bool(config and 'mercadolibre_order_partner_fiscal' in config._fields
                      and config.mercadolibre_order_partner_fiscal)
        so = (sorder and sorder.id and sorder) or None
        current = so and so.partner_id
        if not partner_id or not partner_invoice_id:
            return partner_id, partner_shipping_id
        if so and so._meli_invoice_contact_fixed():
            partner_invoice_id = so.partner_invoice_id  # ya facturada: ni la factura ni el cliente se mueven
        if not option and not (current and current == partner_invoice_id):
            return partner_id, partner_shipping_id
        fixed_default = bool((contact_default and partner_id == contact_default)
                             or (invoice_default and partner_invoice_id == invoice_default))
        invoice_locked = bool(so and so.partner_invoice_id and so.partner_invoice_id != partner_invoice_id
                              and so._meli_address_locked('partner_invoice_id'))
        can_change = bool(not so or (so.state in ('draft', 'sent') and not so.invoice_ids))
        cid = _meli_addr.order_customer_id(option, partner_id.id, partner_invoice_id.id,
                                           current.id if current else False, can_change,
                                           fixed_default, invoice_locked)
        if cid == partner_id.id:
            return partner_id, partner_shipping_id
        customer = self.env['res.partner'].browse(cid)
        if not partner_shipping_id and not so:
            # Sin entrega resuelta por ML: la que Odoo ponía con el perfil como cliente (si no, Odoo
            # tomaría la dirección del contacto fiscal, que es la de facturación).
            _deliv = partner_id.address_get(['delivery']).get('delivery')
            partner_shipping_id = self.env['res.partner'].browse(_deliv) if _deliv else partner_id
        if not current or current != customer:
            _logger.info("MELI 26.671 cliente fiscal: venta %s -> cliente %s (id:%s) en lugar de %s (id:%s)",
                         (so and so.name) or 'nueva', customer.display_name, customer.id,
                         partner_id.display_name, partner_id.id)
        return customer, partner_shipping_id

    def _meli_mx_invoice_partner(self, default_invoice_partner, buyer_invoice_partner, config=None,
                                 company=None, site_id=None, sorder=None, billing_info=None):
        """26.444: contacto de facturacion efectivo de la venta.

        Devuelve (partner, uso_contacto_comprador). Con RFC propio del comprador (MLM, opcion de cuenta
        mercadolibre_mx_invoice_partner_by_rfc, default prendida) el contacto de facturacion
        predeterminado NO pisa al contacto fiscal del comprador. Sin predeterminado, RFC generico o
        sin RFC: igual que 26.440 (predeterminado or comprador)."""
        if not default_invoice_partner:
            return (buyer_invoice_partner, False)
        buyer = buyer_invoice_partner
        if not buyer or len(buyer) != 1 or buyer == default_invoice_partner:
            return (default_invoice_partner, False)
        keep = _meli_mx_keep_buyer_invoice_partner(
            _meli_mx_flag_on(config), self._meli_mx_is_mlm(site_id, company), True,
            buyer.vat, self._meli_generic_vats_for(config, company), self._meli_order_has_invoices(sorder))
        if not keep:
            return (default_invoice_partner, False)
        # CP fiscal / pais: el SAT valida el CP del receptor. Solo se completa lo VACIO (no pisa).
        if isinstance(billing_info, dict) and not ('meli_update_forbidden' in buyer._fields and buyer.meli_update_forbidden):
            address = billing_info.get('address') if isinstance(billing_info.get('address'), dict) else {}
            zip_code = str(billing_info.get('ZIP_CODE') or address.get('zip_code') or '').strip()
            fill = {}
            if zip_code and not buyer.zip:
                fill['zip'] = zip_code
            if not buyer.country_id:
                mx = self.env.ref('base.mx', raise_if_not_found=False)
                if mx:
                    fill['country_id'] = mx.id
            if fill:
                try:
                    with self.env.cr.savepoint():
                        buyer.write(fill)
                except Exception as e:
                    _logger.warning("MX_INVOICE_BY_RFC: no se pudo completar %s en contacto id:%s: %s", fill, buyer.id, e)
        _logger.info("MX_INVOICE_BY_RFC: factura al contacto fiscal del comprador id:%s (RFC %s) en vez del "
                     "predeterminado id:%s", buyer.id, buyer.vat, default_invoice_partner.id)
        return (buyer, True)

    def _meli_mx_public_usage_vals(self, invoice_partner, config=None, company=None, sorder=None, site_id=None):
        """26.444 guarda: factura a RFC generico (XAXX/XEXX) => uso de CFDI S01 en la venta (solo MLM)."""
        if not invoice_partner or len(invoice_partner) != 1 or not self._meli_mx_is_mlm(site_id, company):
            return {}
        so_model = self.env['sale.order']
        if _MELI_MX_USAGE_FIELD not in so_model._fields or 'vat' not in invoice_partner._fields:
            return {}
        usage = _meli_mx_public_usage(
            invoice_partner.vat, self._meli_generic_vats_for(config, company),
            self._meli_mx_selection_codes('sale.order', _MELI_MX_USAGE_FIELD),
            (sorder and sorder.id and sorder[_MELI_MX_USAGE_FIELD]) or None,
            self._meli_order_has_invoices(sorder))
        if not usage:
            return {}
        return {_MELI_MX_USAGE_FIELD: usage}

    def _meli_mx_pack_usage_vals(self, invoice_partner, by_rfc, config=None, company=None, sorder=None):
        """26.444 uso de CFDI de la venta de un PACK (no tiene billing-info propio).
        Contacto fiscal del comprador => su uso (ML), venta nueva o sin facturas. RFC generico => S01."""
        vals = self._meli_mx_public_usage_vals(invoice_partner, config=config, company=company, sorder=sorder)
        if vals or not by_rfc or not invoice_partner or len(invoice_partner) != 1:
            return vals
        if _MELI_MX_USAGE_FIELD not in self.env['sale.order']._fields or _MELI_MX_USAGE_FIELD not in invoice_partner._fields:
            return {}
        usage = invoice_partner[_MELI_MX_USAGE_FIELD]
        so = sorder if (sorder and sorder.id) else None
        out = _meli_mx_cfdi_order_usage(
            usage, self._meli_mx_selection_codes('sale.order', _MELI_MX_USAGE_FIELD),
            not so, so and so[_MELI_MX_USAGE_FIELD], self._meli_order_has_invoices(so))
        return {_MELI_MX_USAGE_FIELD: out} if out else {}

    def _meli_mx_apply_cfdi(self, partner, billing_info, is_new=False, config=None):
        """MLM: escribe regimen fiscal / uso de CFDI de ML en el contacto fiscal, sin pisar lo cargado a mano.
        No-op sin l10n_mx_edi, sin codigos de ML, con codigos fuera de la seleccion o con el contacto bloqueado.
        config (res.company o configuracion de cuenta de meli_oerp_multiple) con
        mercadolibre_mx_cfdi_override_default prendido: el default de Odoo (601 / G03) de un contacto
        existente se corrige con el dato de ML (log 'MX_CFDI override'). Apagado o ausente = 26.292."""
        if not partner or len(partner) != 1:
            return {}
        if 'meli_update_forbidden' in partner._fields and partner.meli_update_forbidden:
            return {}
        current = dict((f, partner[f]) for f in (_MELI_MX_REGIME_FIELD, _MELI_MX_USAGE_FIELD)
                       if f in partner._fields)
        if not current:
            return {}
        codes = _meli_mx_cfdi_codes(billing_info)
        if not (codes[0] or codes[1]):
            return {}
        override_default = bool(config is not None and _MELI_MX_OVERRIDE_FLAG in getattr(config, '_fields', {})
                                and getattr(config, _MELI_MX_OVERRIDE_FLAG, False))
        vals, skipped = _meli_mx_cfdi_partner_vals(
            current, codes,
            self._meli_mx_selection_codes('res.partner', _MELI_MX_REGIME_FIELD),
            self._meli_mx_selection_codes('res.partner', _MELI_MX_USAGE_FIELD),
            is_new, override_default=override_default)
        if not is_new:
            for field in vals:
                if current.get(field):
                    _logger.info("MX_CFDI override %s\u2192%s: contacto id:%s campo %s",
                                 current[field], vals[field], partner.id, field)
        for field, cur, ml in skipped:
            _logger.info("MX_CFDI: contacto id:%s tiene %s=%s cargado; ML informa %s — no se pisa",
                         partner.id, field, cur, ml)
        if vals:
            try:
                with self.env.cr.savepoint():
                    partner.write(vals)
                _logger.info("MX_CFDI: contacto id:%s <- %s (nuevo=%s)", partner.id, vals, is_new)
            except Exception as e:
                _logger.warning("MX_CFDI: no se pudo escribir %s en contacto id:%s: %s", vals, partner.id, e)
                return {}
        return vals

    def _normalize_billing_info_v2(self, bi, site_id=None):
        """Flatten the new ML billing-info v2 response into the legacy
        UPPERCASE-key dict that the rest of this module consumes.

        Input (v2 shape, from /orders/billing-info/{SITE_ID}/{BILLING_INFO_ID}):
          {
            "name": "...", "last_name": "...",
            "identification": {"type": "...", "number": "..."},
            "taxes": {"taxpayer_type": {"description": "..."}, "economic_activity": "..."},
            "address": {"street_name": "...", "state": {"name": "..."}, "zip_code": "..."},
            "attributes": {"vat_discriminated_billing": "true", "cust_type": "CO"|"BU", ...}
          }

        Output: a new dict preserving all v2 fields PLUS the legacy uppercase
        keys (FIRST_NAME, LAST_NAME, DOC_TYPE, DOC_NUMBER, ...) the downstream
        code in this module expects. Also fills INVOICE_TYPE per site_id
        rules now that the upstream field is being phased out:
        MLA: CUIT -> Factura A, DNI/CUIL -> Factura B.
        """
        if not isinstance(bi, dict):
            return bi

        out = dict(bi)  # preserve v2 fields as fallbacks

        attributes = bi.get('attributes') or {}
        cust_type = (attributes.get('cust_type') or attributes.get('customer_type') or '').upper()
        name = bi.get('name') or ''
        last_name = bi.get('last_name') or ''
        if cust_type == 'BU':
            out['BUSINESS_NAME'] = name
            out['FIRST_NAME'] = ''
            out['LAST_NAME'] = ''
        else:
            out['FIRST_NAME'] = name
            out['LAST_NAME'] = last_name
            out['BUSINESS_NAME'] = ''
        out['first_name'] = out['FIRST_NAME']
        out['last_name'] = out['LAST_NAME']

        identification = bi.get('identification') or {}
        doc_type = identification.get('type') or ''
        doc_number = identification.get('number') or ''
        out['DOC_TYPE'] = doc_type
        out['DOC_NUMBER'] = doc_number
        out['doc_type'] = doc_type
        out['doc_number'] = doc_number

        taxes = bi.get('taxes') or {}
        taxpayer_type = taxes.get('taxpayer_type') or {}
        out['TAXPAYER_TYPE_ID'] = taxpayer_type.get('description') or ''
        out['ECONOMIC_ACTIVITY'] = taxes.get('economic_activity') or ''

        address = bi.get('address') or {}
        state = address.get('state') or {}
        out['STREET_NAME'] = address.get('street_name') or ''
        out['STREET_NUMBER'] = address.get('street_number') or ''
        out['CITY_NAME'] = address.get('city_name') or ''
        out['STATE_NAME'] = state.get('name') or ''
        out['ZIP_CODE'] = address.get('zip_code') or ''
        out['NEIGHBORHOOD'] = address.get('neighborhood') or ''

        out['VAT_DISCRIMINATED_BILLING'] = str(attributes.get('vat_discriminated_billing') or '')

        # INVOICE_TYPE: the upstream attribute is being removed; keep it when
        # present (MLA still returns it as of 03/2026) and otherwise derive
        # from doc_type for MLA.  IMPORTANT: CUIT alone does NOT imply Factura A —
        # Monotributo taxpayers also hold CUIT but must receive Factura B.
        # So we also check TAXPAYER_TYPE_ID before mapping CUIT → Factura A.
        invoice_type = attributes.get('invoice_type') or bi.get('invoice_type') or ''
        if not invoice_type and site_id and str(site_id).upper() == 'MLA':
            _doc = (doc_type or '').upper()
            _taxpayer_desc = (out.get('TAXPAYER_TYPE_ID') or '').strip().upper()
            # Only map CUIT to Factura A when the taxpayer is RI; Monotributo/Exento/CF with CUIT → Factura B
            _ri_keywords = ('RESPONSABLE INSCRIPTO',)
            _non_ri_keywords = ('MONOTRIBUTO', 'EXENTO', 'CONSUMIDOR FINAL', 'NO RESPONSABLE', 'NO CATEGORIZADO')
            _is_ri = any(kw in _taxpayer_desc for kw in _ri_keywords)
            _is_non_ri = any(kw in _taxpayer_desc for kw in _non_ri_keywords)
            if _doc == 'CUIT' and _is_ri and not _is_non_ri:
                invoice_type = 'Factura A'
            elif _doc == 'CUIT' and not _taxpayer_desc:
                # Unknown taxpayer type with CUIT — default to Factura A (RI is most common with CUIT)
                invoice_type = 'Factura A'
            elif _doc in ('DNI', 'CUIL') or (_doc == 'CUIT' and _is_non_ri):
                invoice_type = 'Factura B'
        out['INVOICE_TYPE'] = invoice_type

        return out

    def get_billing_info( self, order_id=None, meli=None, data=None, site_id=None ):
        """Fetch the billing info for a ML order.

        Since April 2026 the legacy endpoint /orders/{id}/billing_info was
        replaced by /orders/billing-info/{SITE_ID}/{BILLING_INFO_ID} with an
        'x-version: 2' header, and the billing_info_id now lives inside the
        order itself at order.buyer.billing_info.id. We call the new endpoint
        first and normalize the response to the legacy UPPERCASE-key shape so
        the 100+ downstream consumers keep working unchanged.

        site_id resolution order:
          1. explicit `site_id` kwarg (caller knows best, e.g. multi-account
             context where the mercadolibre.account has its own site_id)
          2. data['site_id']  (root of the ML order payload — always present
             on modern orders)
          3. company._get_ML_sites(meli=meli)  (derived from the company's
             currency — used only as last-resort safety net)

        The legacy endpoint is still attempted as a last-resort fallback in
        case an order does not have billing_info.id yet (transitional), but
        it will disappear as MercadoLibre completes the migration.
        """
        order_id = order_id or (data and 'id' in data and data['id']) or (self and self.order_id)
        Buyer = (data and 'buyer' in data and data['buyer']) or {}
        _billing_info = ('billing_info' in Buyer and Buyer['billing_info']) or {}

        if not (meli and order_id):
            return _billing_info

        # Resolve site_id with explicit fallbacks so we NEVER call the new
        # endpoint with a wrong site (e.g. MLA account hitting /billing-info/MLM/...).
        site_id_source = None
        if site_id:
            site_id_source = "kwarg"
        elif data and data.get('site_id'):
            site_id = data.get('site_id')
            site_id_source = "order_payload"
        else:
            # Safety net: derive from the current company's currency.
            try:
                company = self.env.user.company_id
                site_id = company and company._get_ML_sites(meli=meli)
                site_id_source = "company_currency_fallback"
            except Exception as e:
                _logger.warning("get_billing_info: could not derive site_id from company: %s", str(e))
                site_id = None

        billing_info_id = None
        if isinstance(_billing_info, dict):
            billing_info_id = _billing_info.get('id')

        _logger.info(
            "get_billing_info: order_id=%s site_id=%s (source=%s) billing_info_id=%s",
            order_id, site_id, site_id_source, billing_info_id,
        )

        api_billing_info = None

        # 1) NEW endpoint: /orders/billing-info/{SITE_ID}/{BILLING_INFO_ID}
        if site_id and billing_info_id:
            try:
                url = "/orders/billing-info/%s/%s" % (str(site_id), str(billing_info_id))
                response = meli.get(
                    url,
                    {'access_token': meli.access_token},
                    extra_headers={'x-version': '2'},
                )
                # meli.get() devuelve el propio cliente (sin `status_code`): la respuesta se
                # lee con .json(); un error HTTP llega como dict con `error`/`status`.
                biljson = (response.json() if response is not None else None)
                _bj_status = biljson.get('status') if isinstance(biljson, dict) else None
                _bj_ok = (isinstance(biljson, dict) and bool(biljson)
                          and not biljson.get('error')
                          and not (isinstance(_bj_status, int) and _bj_status >= 400))
                if _bj_ok:
                    # v2 wraps billing_info under buyer
                    api_billing_info = (
                        (biljson.get('buyer') or {}).get('billing_info')
                        or biljson.get('billing_info')
                    )
                    # Prefer site_id echoed back by the API for the normalizer
                    response_site_id = biljson.get('site_id') or site_id
                    if api_billing_info:
                        api_billing_info = self._normalize_billing_info_v2(api_billing_info, site_id=response_site_id)
                else:
                    _logger.warning(
                        "get_billing_info: new endpoint %s returned status=%s for order_id=%s, "
                        "falling back to legacy endpoint",
                        url, _bj_status or (isinstance(biljson, dict) and biljson.get('error')) or None, order_id,
                    )
            except Exception as e:
                _logger.error(
                    "get_billing_info: new endpoint failed for order_id=%s site=%s bid=%s: %s",
                    order_id, site_id, billing_info_id, str(e),
                )

        # 2) LEGACY endpoint fallback: /orders/{order_id}/billing_info
        #    Kept as a safety net for transitional orders without
        #    billing_info.id in their payload. Will 404 once ML removes it.
        if not api_billing_info:
            try:
                response = meli.get("/orders/"+str(order_id)+"/billing_info", {'access_token':meli.access_token})
                if response:
                    biljson = response.json()
                    #_logger.info("get_billing_info: "+str(biljson))
                    api_billing_info = (biljson and 'billing_info' in biljson and biljson['billing_info']) or None
                    if api_billing_info:
                        if "additional_info" in api_billing_info:
                            adds = api_billing_info["additional_info"]
                            for add in adds:
                                api_billing_info[add["type"]] = add["value"]
                                # Also add lowercase version for compatibility
                                api_billing_info[add["type"].lower()] = add["value"]
                    else:
                        _logger.debug(
                            "get_billing_info: legacy response sin billing_info, "
                            "usando fallback de la orden. order_id: %s biljson keys: %s",
                            order_id, str(biljson and biljson.keys()),
                        )
            except Exception as e:
                _logger.error("get_billing_info: legacy endpoint failed for order_id=%s: %s", order_id, str(e))

        if api_billing_info:
            _billing_info = api_billing_info

        return _billing_info

    def billing_info( self, billing_json, context=None ):
        billinginfo = ''

        if billing_json and 'doc_type' in billing_json:
            if billing_json['doc_type']:
                billinginfo+= billing_json['doc_type']

        if billing_json and 'doc_number' in billing_json:
            if billing_json['doc_number']:
                billinginfo+= billing_json['doc_number']

        return billinginfo

    def _meli_phone_mobile_vals( self, phone, partner=None ):
        """[#caso-K17] Valores de telefono para un contacto que escribe el conector: `phone` y tambien `mobile`
        (el modulo de WhatsApp/SMS del cliente lee `mobile`; antes solo se escribia `phone`).
        `mobile` se escribe si el campo existe (Odoo 19 lo elimino de res.partner) y el contacto no tiene
        un mobile propio: vacio o igual al phone actual (es la copia que hizo el conector). Un mobile
        cargado a mano, distinto del phone, no se pisa.
        """
        vals = {}
        if not phone:
            return vals
        vals['phone'] = phone
        if 'mobile' in self.env['res.partner']._fields:
            if not partner or not partner.mobile or partner.mobile == partner.phone:
                vals['mobile'] = phone
        return vals

    def full_phone( self, buyer_json, context=None ):
        full_phone = ''
        if "phone" in buyer_json:
            phone_json = buyer_json["phone"]
            if phone_json:
                if 'area_code' in phone_json:
                    if phone_json['area_code']:
                        full_phone+= phone_json['area_code']

                if 'number' in phone_json:
                    if phone_json['number']:
                        full_phone+= phone_json['number']

                if 'extension' in phone_json:
                    if phone_json['extension']:
                        full_phone+= phone_json['extension']

        if "receiver_phone" in buyer_json and buyer_json["receiver_phone"]:
            full_phone+= buyer_json["receiver_phone"]

        return full_phone

    def full_alt_phone( self, buyer_json, context=None ):
        full_phone = ''
        if buyer_json:
            if "alternative_phone" in buyer_json:
                phone_json = buyer_json["alternative_phone"]
                if phone_json:
                    if 'area_code' in phone_json:
                        if phone_json['area_code']:
                            full_phone+= phone_json['area_code']

                    if 'number' in phone_json:
                        if phone_json['number']:
                            full_phone+= phone_json['number']

                    if 'extension' in phone_json:
                        if phone_json['extension']:
                            full_phone+= phone_json['extension']

        return full_phone

    def _seller_discount_from_discounts_endpoint(self, ml_id, meli=None, out=None):
        """[un caso] Lee /orders|packs/<ml_id>/discounts y devuelve el monto financiado por el VENDEDOR.

        Devuelve None cuando ML responde pero SIN 'details' -- que es lo que hace para una orden
        que pertenece a un pack, porque ahi el descuento se expone a nivel del PACK. None significa
        "no hay dato en este endpoint", y NO es lo mismo que 0.0 ("ML lo financia entero").
        """
        if not meli or not ml_id:
            return None
        response = meli.get("/orders/"+str(ml_id)+"/discounts", {'access_token': meli.access_token})
        rjson = response.json()
        if not rjson or 'details' not in rjson:
            return None
        seller_total = 0.0
        seller_coupon = 0.0
        for detail in rjson.get('details', []):
            _is_coupon = str(detail.get('type') or '').lower() == 'coupon'
            # [caso-K11] (19-oct-2026) type "discount" = oferta de PRECIO financiada por el vendedor:
            # ML ya la descuenta del unit_price (producto 1 2000042250149300: lista 55.000, oferta
            # 687,50, unit_price 54.312,50). Restarla otra vez dejaba la venta 689,56 por debajo
            # de lo cobrado. Solo cuenta lo que NO esta en el precio (cupon del vendedor, etc.).
            if detail.get('type') == 'discount':
                continue
            for item in detail.get('items', []):
                amounts = item.get('amounts', {})
                _seller = float(amounts.get('seller', 0) or 0)
                seller_total += _seller
                if _is_coupon:
                    seller_coupon += _seller
        # 26.229: la parte de amounts.seller que viene de detalles type=coupon (la lee
        # _fetch_order_discounts cuando el dato es de la ORDEN, no del pack).
        if out is not None:
            out['seller_coupon'] = seller_coupon
        return seller_total

    # 26.342 (caso-K22 / caso-K13, 30-oct-2026): criterio contable del descuento del VENDEDOR, por cliente.
    # En el carrito ML manda coupon null y payments[].coupon_amount 0 tanto en caso-K13 como en caso-K22: el pago
    # de la orden trae los items enteros y el cupon del vendedor solo esta en /orders/{id}/discounts.
    # Ningun dato separa los dos casos; es una decision de como concilia cada cliente:
    #   'discount'  (default, = 26.229..26.341): la venta = items - descuento del vendedor (caso-K13, #caso-K63).
    #   'collected': el descuento del vendedor NO se resta; la venta = lo cobrado por MercadoPago (caso-K22).
    # Parametro de sistema: meli_oerp.seller_coupon_mode.company_<id> (por compania) y, si no esta,
    # meli_oerp.seller_coupon_mode (toda la base). Cualquier otro valor = 'discount'.
    SELLER_COUPON_MODE_PARAM = 'meli_oerp.seller_coupon_mode'

    @api.model
    def _meli_seller_coupon_mode(self, config=None, company=None):
        if not company and config:
            if getattr(config, '_name', '') == 'res.company':
                company = config
            elif 'company_id' in config._fields:
                company = config.company_id
        if not company:
            company = ('company_id' in self._fields and self[:1].company_id) or self.env.company
        ICP = self.env['ir.config_parameter'].sudo()
        val = (company and ICP.get_param('%s.company_%s' % (self.SELLER_COUPON_MODE_PARAM, company.id))) \
            or ICP.get_param(self.SELLER_COUPON_MODE_PARAM) or 'discount'
        return 'collected' if str(val).strip().lower() == 'collected' else 'discount'

    # 26.386 (#caso-K60 F5b cliente D caso-K07): tope del descuento del vendedor al CUPON de la orden (opt-in).
    # Parametro: meli_oerp.seller_discount_cap_coupon.company_<id> o meli_oerp.seller_discount_cap_coupon
    # ('1'/'true'/'yes'/'on' = activo; default apagado = comportamiento de la flota sin cambios).
    # Se aplica donde se ESCRIBE discount_seller_amount (no solo en el precio de linea) para que la linea,
    # el pack (_meli_pack_seller_discount) y meli_discount_seller_amount de la venta usen el MISMO valor:
    # si difieren, el control de importe deja la venta sin confirmar.
    SELLER_DISCOUNT_CAP_COUPON_PARAM = 'meli_oerp.seller_discount_cap_coupon'

    @api.model
    def _meli_seller_discount_cap_coupon(self, config=None, company=None):
        if not company and config:
            if getattr(config, '_name', '') == 'res.company':
                company = config
            elif 'company_id' in config._fields:
                company = config.company_id
        if not company:
            company = ('company_id' in self._fields and self[:1].company_id) or self.env.company
        ICP = self.env['ir.config_parameter'].sudo()
        val = (company and ICP.get_param('%s.company_%s' % (self.SELLER_DISCOUNT_CAP_COUPON_PARAM, company.id))) \
            or ICP.get_param(self.SELLER_DISCOUNT_CAP_COUPON_PARAM) or ''
        return str(val).strip().lower() in ('1', 'true', 'yes', 'on')

    def _meli_apply_seller_coupon_mode(self, config=None):
        """En modo 'collected' deja en 0 el descuento del vendedor de la orden (no se resta del precio ni
        del importe a facturar). En 'discount' no toca nada, salvo el tope al cupon (26.386, opt-in).
        Devuelve el modo."""
        mode = self._meli_seller_coupon_mode(config=config)
        if mode != 'collected':
            if self[:1] and self._meli_seller_discount_cap_coupon(config=config):
                for mo in self:
                    _cap = meli_prorate.bounded_order_discount(mo.discount_seller_amount, mo.coupon_amount)
                    if abs(_cap - float(mo.discount_seller_amount or 0.0)) > 0.005:
                        _logger.info("MELI order %s: descuento del vendedor %.2f acotado al cupon %.2f -> %.2f "
                                     "(seller_discount_cap_coupon)", mo.order_id, mo.discount_seller_amount or 0.0,
                                     mo.coupon_amount or 0.0, _cap)
                        mo.write({'discount_seller_amount': _cap})
            return mode
        for mo in self:
            vals = {}
            if mo.discount_seller_amount:
                vals['discount_seller_amount'] = 0.0
            if 'discount_seller_coupon_amount' in mo._fields and mo.discount_seller_coupon_amount:
                vals['discount_seller_coupon_amount'] = 0.0
            if vals:
                _logger.info("MELI order %s: descuento del vendedor %.2f NO se resta (seller_coupon_mode=collected)",
                             mo.order_id, mo.discount_seller_amount or 0.0)
                mo.write(vals)
        return mode

    def _fetch_order_discounts(self, meli=None):
        """Fetch /orders/{order_id}/discounts to determine seller-funded discount amount.
        Sets discount_seller_amount = sum of amounts.seller from all discount items.
        If seller=0 for all items, the discount is fully ML-funded and doesn't affect the SO price.

        [caso de un cliente] Una orden que es miembro de un PACK no trae 'details' en su endpoint:
        ML publica el descuento a nivel del pack. La version anterior hacia `return` en silencio,
        dejaba discount_seller_amount en 0 y la factura salia a PRECIO PLENO aunque el vendedor
        hubiera financiado parte del cupon -- la "discrepancia entre lo facturado y lo cobrado"
        del ticket. Medido en la base de un cliente antes del fix: de 4.822 ordenes donde ML informa
        cupon financiado por el vendedor (charge coupon/account_from=collector), las 2.937 que
        estaban dentro de un pack tenian discount_seller_amount=0 y las 1.771 sueltas no. Corte
        perfecto: 0 packs bien, 0 sueltas mal.

        Orden de resolucion, de la fuente mas fuerte a la mas debil:
          1) /orders/<order_id>/discounts  -- la orden misma;
          2) /orders/<pack_id>/discounts   -- si es miembro de un pack;
          3) los charges ya guardados en la base (no depende de la API).
        """
        if not meli or not self.order_id:
            return
        try:
            _out = {}
            seller_total = self._seller_discount_from_discounts_endpoint(self.order_id, meli=meli, out=_out)
            _src = "order"
            if seller_total is None and self.pack_id:
                seller_total = self._seller_discount_from_discounts_endpoint(self.pack_id, meli=meli)
                _src = "pack"
            if seller_total is None:
                # ML no expuso el detalle por ninguno de los dos caminos: el dato ya esta en los
                # charges de la base. Antes se retornaba aca sin tocar nada (el bug de un caso).
                _logger.info("MELI order %s (pack=%s): /discounts sin 'details' -> "
                             "calculando desde los charges guardados.",
                             self.order_id, self.pack_id or "-")
                self._estimate_seller_discount_from_charges()
                return
            self.discount_seller_amount = seller_total
            if 'discount_seller_coupon_amount' in self._fields:
                # 26.229: la parte "cupon" del descuento del vendedor sólo se toma cuando ML
                # responde por la ORDEN; el detalle por PACK no se reparte por orden.
                self.discount_seller_coupon_amount = (_out.get("seller_coupon") or 0.0) if _src == "order" else 0.0
            _logger.info("MELI discounts for order %s: seller_amount=%.2f (coupon_amount=%.2f) [via %s]",
                         self.order_id, seller_total, self.coupon_amount, _src)
        except Exception as e:
            _logger.info("MELI: Could not fetch /orders/%s/discounts: %s", self.order_id, e)
            self._estimate_seller_discount_from_charges()

    def _estimate_seller_discount_from_charges(self):
        """Fallback: estimate seller discount from payment charges (mercadolibre.payment.charge).
        If coupon account_from='collector' -> seller pays; from='ml' -> ML pays.

        [un caso] Recorre los pagos de ESTA orden, no los de todas las ordenes del pedido de venta.
        La version anterior iteraba self.sale_order.meli_orders y asignaba la suma a self: en un
        PACK de N ordenes cada una se quedaba con el descuento de las N, y _set_product_unit_price
        lo resta por orden => se descontaba N veces. Con packs de 2 (el caso de caso-K07) eso duplica.
        Tambien deja de exigir sale_order: el charge cuelga del pago de la orden, no del pedido.
        """
        seller_total = 0.0
        charge_model = self.env.get('mercadolibre.payment.charge')
        if not charge_model:
            return
        for payment in self.payments:
            if not hasattr(payment, 'charge_ids'):
                continue
            for charge in payment.charge_ids:
                if charge.charge_type == 'coupon' and charge.account_from == 'collector':
                    seller_total += float(charge.amount_original or 0)
        self.discount_seller_amount = seller_total
        _logger.info("MELI order %s: seller_amount=%.2f calculado desde %d pago(s) locales.",
                     self.order_id, seller_total, len(self.payments))

    def _meli_adopt_unlinked_sale_line(self, sorder, line_fields):
        """26.250 (#caso-K13 bug 6): adoptar la línea del MISMO producto que no tiene vínculo con ML.

        Al cancelar y volver a confirmar una venta a mano (o al editarla en cotización) la línea
        que queda la crea el usuario y NO tiene `meli_order_item_id`. La sincronización la buscaba
        por (item, variación, venta), no la encontraba y agregaba OTRA línea igual ⇒ venta con el
        producto duplicado y un abastecimiento nuevo. Ahora, antes de crear, se adopta la línea
        sin vínculo de ese producto escribiéndole los ids de ML (también en cotización: cubre la
        sincronización que cae entre "cotización" y "confirmar").
        Si hay varias candidatas se adopta la de la misma cantidad (o la primera) y se avisa en el
        log: nunca se crea otra. Devuelve la línea adoptada o un recordset vacío.
        """
        SOL = self.env['sale.order.line']
        product_id = line_fields.get('product_id')
        if not sorder or not product_id:
            return SOL
        cands = SOL.search([('order_id', '=', sorder.id),
                            ('product_id', '=', product_id),
                            ('meli_order_item_id', 'in', [False, ''])], order='id')
        cands = cands.filtered(lambda l: not l.display_type)
        if not cands:
            return SOL
        qty = line_fields.get('product_uom_qty')
        line = cands.filtered(lambda l: qty and abs((l.product_uom_qty or 0.0) - float(qty)) < 0.0001)[:1] or cands[:1]
        if len(cands) > 1:
            _logger.warning("MELI: %s tiene %s líneas sin vínculo ML del producto %s: se adopta la línea %s para el item %s",
                            sorder.name, len(cands), product_id, line.id, line_fields.get('meli_order_item_id'))
        vals = {k: line_fields[k] for k in ('meli_order_item_id', 'meli_order_item_variation_id', 'meli_order_item_iva')
                if k in line_fields}
        line.write(vals)
        _logger.info("MELI: %s adopta la línea %s (producto %s, sin vínculo ML) para el item %s (variación %s)",
                     sorder.name, line.id, product_id, vals.get('meli_order_item_id'), vals.get('meli_order_item_variation_id'))
        return line

    @api.model
    def _meli_fill_missing_amounts(self, order_json):
        """26.391: ML puede devolver una orden PAGADA con `total_amount`, `paid_amount` y
        `order_items[].unit_price` = null (el pago aprobado si trae `transaction_amount`).

        - Item sin precio y la orden tiene UN solo item con pago aprobado > 0: unit_price =
          suma de transaction_amount / cantidad (marca `_meli_unit_price_from_payment`).
        - Varios items sin precio por item: NO se inventa un reparto. Se marca
          `_meli_unit_price_missing`: la linea se crea a precio 0 con aviso para revision.
        - total_amount nulo: suma de unit_price*cantidad solo si todos los items tienen precio.
        - paid_amount nulo: suma de total_paid_amount (o transaction_amount) de los pagos aprobados.
        Solo se usan pagos de ESTA orden (un pago con otro order_id, p. ej. de un pack, se ignora).
        Modifica el dict en el lugar y lo devuelve."""
        if not isinstance(order_json, dict):
            return order_json
        items = [it for it in (order_json.get('order_items') or []) if isinstance(it, dict)]
        oid = order_json.get('id')
        pays = []
        for p in (order_json.get('payments') or []):
            if not isinstance(p, dict) or p.get('status') != 'approved':
                continue
            if p.get('order_id') and oid and str(p.get('order_id')) != str(oid):
                continue
            pays.append(p)
        paid_tx = sum((_meli_price_or_none(p.get('transaction_amount')) or 0.0) for p in pays)
        missing = [it for it in items if _meli_price_or_none(it.get('unit_price')) is None]
        if missing:
            if len(items) == 1 and paid_tx > 0.0:
                it = items[0]
                qty = _meli_price_or_none(it.get('quantity')) or 1.0
                it['unit_price'] = paid_tx / qty
                it['_meli_unit_price_from_payment'] = True
                _logger.warning("MELI orden %s: ML no informo unit_price; se toma del pago aprobado (%.2f / %s)",
                                oid, paid_tx, qty)
            else:
                for it in missing:
                    it['_meli_unit_price_missing'] = True
                _logger.warning("MELI orden %s: ML no informo el precio de %s item(s) de %s; no se reparte el pago "
                                "(lineas a precio 0 para revision)", oid, len(missing), len(items))
        if 'total_amount' in order_json and _meli_price_or_none(order_json.get('total_amount')) is None \
                and items and all(_meli_price_or_none(it.get('unit_price')) is not None for it in items):
            order_json['total_amount'] = sum(_meli_price_or_none(it.get('unit_price')) * (_meli_price_or_none(it.get('quantity')) or 1.0)
                                             for it in items)
        if 'paid_amount' in order_json and _meli_price_or_none(order_json.get('paid_amount')) is None and pays:
            order_json['paid_amount'] = sum(
                (_meli_price_or_none(p.get('total_paid_amount')) if _meli_price_or_none(p.get('total_paid_amount')) is not None
                 else (_meli_price_or_none(p.get('transaction_amount')) or 0.0)) for p in pays)
        return order_json

    def _meli_note_item_price_source(self, sorder, Item, config=None):
        """26.391: aviso visible (una vez por item) cuando ML no informo el precio del item."""
        if not sorder or not isinstance(Item, dict):
            return
        _it = Item.get('item') if isinstance(Item.get('item'), dict) else {}
        _id = _it.get('id') or '-'
        _sku = _it.get('seller_sku') or _it.get('seller_custom_field') or '-'
        if Item.get('_meli_unit_price_missing'):
            msg = ("ML no informó el precio del ítem %s (SKU %s, cantidad %s): la línea se creó con precio 0. "
                   "El producto SÍ está vinculado. Revise el precio de la línea antes de confirmar la venta.") % (
                       _id, _sku, Item.get('quantity'))
            meli_message_post(sorder, msg, config=config, once_key="sin-precio-ml-%s" % _id)
        elif Item.get('_meli_unit_price_from_payment'):
            msg = ("ML no informó el precio del ítem %s (SKU %s): se tomó del pago aprobado (%s por unidad).") % (
                _id, _sku, Item.get('unit_price'))
            meli_message_post(sorder, msg, config=config, once_key="precio-de-pago-ml-%s" % _id)

    def _meli_note_line_not_added(self, sorder, line_fields, config=None):
        """26.250 (#caso-K13 bug 6): control visible cuando la sincronización NO agrega una línea a una
        venta confirmada. Una nota por item (once_key): el usuario ve que ML informa un item que la
        venta no tiene vinculado, en vez de que aparezca una línea nueva sin aviso."""
        _item = line_fields.get('meli_order_item_id')
        _var = line_fields.get('meli_order_item_variation_id')
        msg = ("MercadoLibre informa el item %s (variación %s, cantidad %s) y esta venta confirmada no tiene una "
               "línea vinculada a ese item. No se agregó una línea automáticamente para no duplicar la entrega: "
               "revise las líneas de la venta.") % (_item, _var or '-', line_fields.get('product_uom_qty'))
        meli_message_post(sorder, msg, config=config, once_key="linea-no-agregada-%s-%s" % (_item, _var or ''))

    @api.model
    def _meli_pack_seller_discount(self, pack_orders):
        """26.318 (#caso-K13 B) descuento del VENDEDOR de un pack/carrito y su base de prorrateo.

        Devuelve (descuento, bruto):
          descuento = suma de `discount_seller_amount` de las órdenes miembro (cada una lo trae de SU
                      /orders/{id}/discounts; los tipos que ya están en el precio no cuentan),
          bruto     = suma de unit_price * quantity de los ítems de esas órdenes.
        Es un importe de nivel PACK: quien lo usa lo prorratea por el bruto de cada ítem
        (_set_product_unit_price con items_total=bruto). Si el descuento no es menor que el bruto el
        dato no es coherente y se devuelve 0: se factura a precio pleno (romper el precio es peor que no
        aplicar el descuento; incidente 26.131).
        """
        disc = 0.0
        gross = 0.0
        # 26.342: en modo 'collected' el descuento del vendedor no se resta (aunque haya quedado guardado).
        _collected = bool(pack_orders) and self._meli_seller_coupon_mode(
            company=getattr(pack_orders[:1], 'company_id', None) or None) == 'collected'
        for mo in (pack_orders or []):
            if not _collected:
                disc += float(mo.discount_seller_amount or 0.0)
            for it in mo.order_items:
                try:  # unit_price es Char en mercadolibre.order_items
                    gross += float(it.unit_price or 0.0) * float(it.quantity or 0.0)
                except (TypeError, ValueError):
                    pass
        disc = round(disc, 2)
        gross = round(gross, 2)
        if disc > 0.0 and (gross <= 0.0 or disc >= gross - 0.005):
            _logger.warning("MELI pack %s: descuento del vendedor %.2f >= bruto del pack %.2f: NO se aplica "
                            "(se factura a precio pleno)",
                            ','.join(str(mo.order_id) for mo in (pack_orders or [])), disc, gross)
            disc = 0.0
        return disc, gross

    def _set_product_unit_price( self, product_related_obj, Item, config=None, items_total=None, seller_discount=None , sale_order=None, iva_name=None ):
        """Precio unitario de la línea = precio de ML menos el descuento que paga el VENDEDOR.

        26.229 (cupón a cargo del vendedor): `discount_seller_amount` es un importe de la
        ORDEN (suma de amounts.seller de /orders/{id}/discounts). Con más de un ítem en la orden
        se prorratea por el bruto de cada ítem (`items_total` = suma de unit_price*quantity de
        todos los ítems); restarlo entero en cada ítem descontaba de más. Sin `items_total`
        (packs: una orden = un ítem) el ítem lleva todo el descuento, como antes.
        """
        order = self
        # 26.318 (#caso-K13 B): `seller_discount` explícito = descuento del PACK (lo prorratea items_total).
        if seller_discount is None:
            seller_discount = float(order.discount_seller_amount or 0)
        seller_discount = float(seller_discount or 0.0)
        _qty = float(Item['quantity'] or 1.0)
        # 26.391: unit_price nulo no tumba la orden (antes: float(None) => TypeError => venta sin lineas).
        # Sin precio de ML la linea va a 0 (nunca negativa: no se resta descuento) y queda el aviso para
        # revision. Si el precio se derivo del pago aprobado, ya es neto: no se resta el descuento otra vez.
        _unit = _meli_price_or_none(Item.get('unit_price') if isinstance(Item, dict) else getattr(Item, 'unit_price', None))
        if _unit is None:
            _logger.warning("MELI _set_product_unit_price orden %s: ML no informo el precio del item; linea a precio 0",
                            order.order_id or '-')
            _unit = 0.0
            seller_discount = 0.0
        elif isinstance(Item, dict) and Item.get('_meli_unit_price_from_payment'):
            seller_discount = 0.0
        _gross = _unit * _qty
        if seller_discount and items_total and float(items_total) > 0.0 and _gross < float(items_total) - 0.005:
            seller_discount = seller_discount * (_gross / float(items_total))
        # 26.229: el descuento de UN ítem nunca puede llevar su precio a cero o negativo. Si pasa,
        # el importe no es de este ítem (p. ej. el descuento de un PACK entero, incidente de 26.131:
        # 46 líneas con precio negativo) y se factura a precio pleno: romper el precio es peor que
        # no aplicar el descuento.
        if seller_discount and _gross > 0.0 and seller_discount >= _gross - 0.005:
            _logger.warning("MELI _set_product_unit_price orden %s: descuento del vendedor %.2f >= bruto del item %.2f "
                            "(%s): NO se aplica (se factura a precio pleno)",
                            order.order_id or '-', seller_discount, _gross, _meli_item_ref(Item))
            seller_discount = 0.0
        unit_price = max(_unit - float(seller_discount / _qty), 0.0) if _unit else 0.0
        upd_line = {
            "price_unit": ml_product_price_conversion( self, product_related_obj=product_related_obj, price=unit_price, config=config,
                                                     taxes=meli_predict_line_taxes(product_related_obj, sale_order, iva_name=iva_name) )
        }
        # [#caso-K21 cliente F, SO 6212] Odoo 17.2+/18: una linea creada con price_unit en los vals queda con
        # technical_price_unit == price_unit, y Odoo lo lee como "precio NO fijado a mano": cualquier
        # write posterior de product_id / product_uom_qty / product_uom (aunque sea el mismo valor)
        # recomputa price_unit a la tarifa/list_price (SO 6212: 133.881 -> 183.912 s/IVA). El precio
        # viene de ML y no debe recomputarse: se arma la marca de "fijado a mano"
        # (technical_price_unit != price_unit). -1.0 no es un precio computable. Reproducido en Odoo 18
        # core; donde el campo no existe (16.0) no se agrega.
        if "technical_price_unit" in self.env["sale.order.line"]._fields:
            upd_line["technical_price_unit"] = -1.0
        #else:
        #    if ( float(Item['unit_price']) == product_template.lst_price and not self.env.user.has_group('sale.group_show_price_subtotal')):
        #        upd_line[tax_field] = None
        return upd_line

    def pretty_json( self, ids, data, indent=0, context=None ):
        return json.dumps( data, sort_keys=False, indent=4 )

    def prepare_orderjson( self, meli=None, config=None ):
        ptags = (self.pack_order and "pack_order") or ""
        order_items = []
        for oitem in self.order_items:
            order_items.append({
                "item": {
                    "id": oitem.order_item_id,
                    "variation_id": oitem.order_item_variation_id or oitem.seller_sku,
                    "title": oitem.order_item_title,
                    "category_id": oitem.order_item_category_id,
                    'seller_sku': oitem.seller_sku,
                    'seller_custom_field': oitem.seller_custom_field,
                },
                "unit_price": oitem.unit_price,
                "currency_id": oitem.currency_id,
                'quantity': oitem.quantity,

            })
        orderjson = {
            "id": self.order_id,
            "status": self.status,
            "status_detail": self.status_detail,
            "total_amount": self.total_amount,
            "paid_amount": self.paid_amount,
            "coupon_amount": self.coupon_amount,
            "financing_fee_amount": self.financing_fee_amount,

            "date_created": self.date_created,
            "date_closed": self.date_closed,
            "pack_id": self.pack_id,
            "seller": "Bereket",
            "buyer": {
                "id": "GLOBALCOMPRADOR",
                "name": "Comprador De MercadoLibre",
                "nickname": "CLIENTEML",
                "first_name": "Comprador",
                "last_name": "De MercadoLibre",
            },
            "tags": [ptags],
            "currency_id": self.currency_id,
            "shipping": {
                "id": "SHP-"+str(self.pack_id or self.order_id),
                "cost": self.shipping_cost,
                "logistic_type": "fulfillment"
            },
            "order_items": order_items
        }
        return orderjson

    def prepare_ml_order_vals( self, meli=None, order_json=None, config=None ):

        company = self.env.user.company_id

        if not config:
            config = company

        seller_id = None
        if config.mercadolibre_seller_user:
            seller_id = config.mercadolibre_seller_user.id

        financing_fee_amount = 0

        cancel_detail = order_json.get("cancel_detail") or {}
        cancel_detail_text = ""
        if cancel_detail:
            cancel_detail_text = " | %s: %s (solicitado por: %s, fecha: %s)" % (
                cancel_detail.get("code", ""),
                cancel_detail.get("description", ""),
                cancel_detail.get("requested_by", ""),
                cancel_detail.get("date", ""),
            )

        order_fields = {
            'name': "MO [%s]" % ( str(order_json["id"]) ),
            'company_id': company.id,
            'seller_id': seller_id,
            'order_id': '%s' % (str(order_json["id"])),
            'status': order_json["status"],
            'status_detail': (order_json.get("status_detail") or '') + cancel_detail_text,
            'fee_amount': 0.0,
            'total_amount': order_json["total_amount"],
            'paid_amount': order_json["paid_amount"],
            'coupon_amount': ("coupon" in order_json and order_json["coupon"] and "amount" in order_json["coupon"] and order_json["coupon"]["amount"]) or 0.0,
            'financing_fee_amount': financing_fee_amount,
            'currency_id': order_json["currency_id"],
            'date_created': ml_datetime(order_json["date_created"]),
            'date_closed': ml_datetime(order_json["date_closed"]),
            'pack_order': False,
            'catalog_order': False,
            'seller': ("seller" in order_json and str(order_json["seller"])) or ''
        }
        if "pack_id" in order_json and order_json["pack_id"]:
            order_fields['pack_id'] = order_json["pack_id"]
        # 26.661: last_updated de ML (ver meli_last_updated / _meli_order_json_unchanged)
        if order_json.get("last_updated"):
            _lu = ml_datetime(order_json["last_updated"])
            if _lu:
                order_fields['meli_last_updated'] = _lu
        if 'tags' in order_json:
            order_fields["tags"] = order_json["tags"]
            if 'pack_order' in order_json["tags"]:
                order_fields["pack_order"] = True
            if 'catalog' in order_json["tags"]:
                order_fields["catalog_order"] = True
                #debemos buscar el codigo relacionado pero al producto real del catalogo: que se encuentra.

        if 'context' in order_json:
            if 'channel' in order_json["context"]:
                order_fields["context"] = order_json["context"]["channel"]

        if meli.access_token=="PASIVA":
            if (self):
                order_fields["fee_amount"] = self.payments and self.payments[0].fee_amount
                if (self.sale_order):
                    self.sale_order.meli_fee_amount = order_fields["fee_amount"]
        return order_fields

    def prepare_sale_order_vals( self, meli=None, order_json=None, config=None, sale_order=None, shipment=None ):
        if not order_json:
            return {}
        financing_fee_amount = ("financing_fee_amount" in order_json and order_json["financing_fee_amount"]) or 0
        cancel_detail = order_json.get("cancel_detail") or {}
        cancel_detail_text = ""
        if cancel_detail:
            cancel_detail_text = " | %s: %s (solicitado por: %s, fecha: %s)" % (
                cancel_detail.get("code", ""),
                cancel_detail.get("description", ""),
                cancel_detail.get("requested_by", ""),
                cancel_detail.get("date", ""),
            )
        meli_order_fields = {
            #TODO: "add parameter for":
            'name': "ML %s" % ( str(order_json["id"]) ),
            #'partner_id': partner_id.id,
            #'pricelist_id': plistid.id,
            'meli_order_id': '%s' % (str(order_json["id"])),
            'meli_status': ("status" in order_json and order_json["status"]) or '',
            'meli_status_detail': (order_json.get("status_detail") or '') + cancel_detail_text,
            # OLA 3 -- el motivo, estructurado. El texto de arriba NO cambia.
            'meli_cancel_reason_code': (cancel_detail.get("code") or ''),
            # 26.171 (E2): la fecha de la cancelación, para "Cancelaciones automáticas desde".
            'meli_cancel_date': (cancel_detail.get("date") and ml_datetime(cancel_detail.get("date"))) or False,
            'meli_total_amount': ("total_amount" in order_json and order_json["total_amount"]),
            'meli_paid_amount': ("paid_amount" in order_json and order_json["paid_amount"]),
            'meli_coupon_amount': ("coupon" in order_json and order_json["coupon"] and "amount" in order_json["coupon"] and order_json["coupon"]["amount"]) or 0.0,
            'meli_financing_fee_amount': financing_fee_amount,
            'meli_currency_id': ("currency_id" in order_json and order_json["currency_id"]),
            'meli_date_created': ml_datetime(order_json["date_created"]),
            'meli_date_closed': ml_datetime(order_json["date_closed"]),
            'date_order': ml_datetime(order_json["date_closed"]) or ml_datetime(order_json["date_created"]),
        }
        return meli_order_fields

    def search_sale_order( self, order_id, meli=None, rjson=None ):
        sorder = None

        return sorder

    def search_ml_order( self, order_id, meli=None, rjson=None ):
        mlorder = None

        return mlorder

    def search_meli_product( self, meli=None, meli_item=None, config=None ):
        company = (config and 'company_id' in config._fields and config.company_id) or self.env.user.company_id
        company_domain = ['|',('company_id','=',False),('company_id','=',company.id)]
        product_related = False
        product_obj = self.env['product.product']
        if not meli_item:
            return None
        meli_id = meli_item['id']
        meli_id_variation = ("variation_id" in meli_item and meli_item['variation_id'])
        meli_seller_sku = "seller_sku" in meli_item and meli_item["seller_sku"]
        if meli_seller_sku:
            product_related = product_obj.search([ ('default_code','=ilike',meli_seller_sku)]
                                                   +company_domain)
            #search by barcode
            if ((not product_related) or len(product_related)>1):
                product_related = product_obj.search([ ('barcode','=ilike',meli_seller_sku)]
                                                        +company_domain)
            # 26.389 (caso-K77): el mismo GTIN con otro ancho ('07502300970043' en ML, '7502300970043'
            # en Odoo). Solo si el exacto no encontro nada, y solo con UN producto.
            if not product_related:
                product_related = product_obj._meli_search_by_barcode_gtin(meli_seller_sku, company_domain)

        if ((not product_related) or len(product_related)>1):
            if (meli_id_variation):
                product_related = product_obj.search([ ('meli_id','=',meli_id), ('meli_id_variation','=',meli_id_variation)]
                                                        +company_domain)
            else:
                product_related = product_obj.search([('meli_id','=', meli_id)]
                                                      +company_domain)

        return product_related

    def update_partner_billing_info( self, partner_id, meli_buyer_fields, Receiver):

        partner_update = {}

        if not partner_id or not meli_buyer_fields:
            #_logger.info(update_partner_billing_info: no partner id or no meli_buyer_fields")
            return partner_update

        if "activity_description" in meli_buyer_fields:
            partner_update.update(meli_buyer_fields)

        if "city_id" in meli_buyer_fields or "city" in meli_buyer_fields:
            partner_update.update(meli_buyer_fields)            

        if "documento" in meli_buyer_fields:
            partner_update.update(meli_buyer_fields)

        #TODO: re DO with, self.update_billing_data( partner_id, meli_buyer_fields )
        if "document_type_id" in meli_buyer_fields and str(meli_buyer_fields['document_type_id'])!=str(partner_id.document_type_id and partner_id.document_type_id.id):
            partner_update.update(meli_buyer_fields)

        if "document_number" in meli_buyer_fields and str(meli_buyer_fields['document_number'])!=str(partner_id.document_number):
            partner_update.update(meli_buyer_fields)

        if "company_type" in meli_buyer_fields and str(meli_buyer_fields['company_type'])!=str(partner_id.company_type):
            partner_update.update(meli_buyer_fields)

        if ("vat" in meli_buyer_fields and meli_buyer_fields["vat"]!=str(partner_id.vat) ):
            partner_update.update(meli_buyer_fields)

        if ("street" in meli_buyer_fields and meli_buyer_fields["street"]!=str(partner_id.street) ):
            partner_update.update(meli_buyer_fields)

        if "l10n_co_document_type" in meli_buyer_fields and str(meli_buyer_fields['l10n_co_document_type'])!=str(partner_id.l10n_co_document_type):
            partner_update.update(meli_buyer_fields)

        if "l10n_latam_identification_type_id" in meli_buyer_fields and str(meli_buyer_fields['l10n_latam_identification_type_id'])!=str(partner_id.l10n_latam_identification_type_id and partner_id.l10n_latam_identification_type_id.id):
            partner_update.update(meli_buyer_fields)

        if "l10n_cl_sii_taxpayer_type" in meli_buyer_fields and str(meli_buyer_fields['l10n_cl_sii_taxpayer_type'])!=str(partner_id.l10n_cl_sii_taxpayer_type):
            partner_update.update(meli_buyer_fields)

        if "fe_tipo_documento" in meli_buyer_fields and str(meli_buyer_fields['fe_tipo_documento'])!=str(partner_id.fe_tipo_documento):
            partner_update.update(meli_buyer_fields)

        if "fe_nit" in meli_buyer_fields and str(meli_buyer_fields['fe_nit'])!=str(partner_id.fe_nit):
            partner_update.update(meli_buyer_fields)

        if "main_id_number" in meli_buyer_fields and str(meli_buyer_fields['main_id_number'])!=str(partner_id.main_id_number):
            partner_update.update(meli_buyer_fields)

        if "afip_responsability_type_id" in meli_buyer_fields and str(meli_buyer_fields['afip_responsability_type_id'])!=str(partner_id.afip_responsability_type_id and partner_id.afip_responsability_type_id.id):
            partner_update.update(meli_buyer_fields)

        if "property_account_position_id" in meli_buyer_fields and str(meli_buyer_fields['property_account_position_id'])!=str(partner_id.property_account_position_id and partner_id.property_account_position_id.id):
            partner_update.update(meli_buyer_fields)

        if "main_id_category_id" in meli_buyer_fields and str(meli_buyer_fields['main_id_category_id'])!=str(partner_id.main_id_category_id and partner_id.main_id_category_id.id):
            partner_update.update(meli_buyer_fields)

        if ("name" in meli_buyer_fields and meli_buyer_fields["name"]!=str(partner_id.name) ):
            partner_update.update(meli_buyer_fields)

        if ("x_name1" in meli_buyer_fields and meli_buyer_fields["x_name1"]!=str(partner_id.x_name1) ):
            partner_update.update(meli_buyer_fields)

        if "fiscal_responsibility_ids" in meli_buyer_fields:
            partner_update.update(meli_buyer_fields)

        if "tribute_id" in meli_buyer_fields:
            partner_update.update(meli_buyer_fields)

        if not partner_id.country_id:
            partner_update.update({'country_id': self.country(Receiver)})

        if not partner_id.state_id:
            partner_update.update({ 'state_id': self.state(self.country(Receiver), Receiver)})

        if not partner_id.street or partner_id.street=="no street":
            partner_update.update({ 'street': self.street(Receiver)})

        if not partner_id.city or partner_id.city=="":
            partner_update.update({ 'city': self.city(Receiver) })

        if "cities" in meli_buyer_fields and partner_id.cities and partner_id.cities.state_id!=partner_id.state_id:
            partner_update.update({ 'cities': meli_buyer_fields["cities"] })
            partner_update.update({ 'postal_id': meli_buyer_fields["postal_id"] })

        return partner_update

    def fetchIVA( self, meli_id, meli=None, config=None, rjson=None ):
        
        order_item_iva = ""

        if not meli_id:
            return order_item_iva


        if not rjson:
            response = meli.get("/items/"+str(meli_id), {'access_token':meli.access_token, 'include_attributes': 'all'})
            rjson = response and response.json()            
        tax_found = False
        if rjson:
            # Guard: some /items/{id} responses (e.g. deleted/restricted listings
            # referenced by pack sub-orders) come back without an "attributes"
            # key at all, raising KeyError('attributes') and aborting the whole
            # notification (loops every ~45s via the notification cron retry).
            for att in (rjson.get('attributes') or []):
                # att["name"] == "IVA"
                if att["id"] == "VALUE_ADDED_TAX":
                    tax_found = True
                    order_item_iva = (att["value_name"]) or (att["values"] and att["values"][0] and att["values"][0]["name"])
                    break;
            if not tax_found:
                #TODO: check other taxes for IVA for this product...
                pass;        

        return order_item_iva

    def fetchImpuestoInterno( self, meli_id, meli=None, config=None, rjson=None ):
        
        order_item_impuesto_interno = ""

        if not meli_id:
            return order_item_impuesto_interno


        if not rjson:
            response = meli.get("/items/"+str(meli_id), {'access_token':meli.access_token, 'include_attributes': 'all'})
            rjson = response and response.json()            

        tax_found = False
        if rjson:
            # Guard: see fetchIVA() above - some /items/{id} responses lack "attributes".
            for att in (rjson.get('attributes') or []):
                # att["name"] == "Impuesto interno"
                if att["id"] == "IMPORT_DUTY":
                    tax_found = True
                    order_item_impuesto_interno = (att["value_name"]) or (att["values"] and att["values"][0] and att["values"][0]["name"])
                    break;
            if not tax_found:
                #TODO: check other taxes for IVA for this product...
                pass;  


        return order_item_impuesto_interno

    def _meli_partner_has_posted_invoices(self, partner):
        """26.632: ¿el contacto (o su entidad comercial) tiene facturas/NC de cliente posteadas?

        Una factura posteada ya es un comprobante emitido (en AR, con CAE): su receptor no puede
        cambiar porque una venta nueva reescriba el contacto. Ante error, True (lo seguro es no
        reescribir). Con with_user(1), como las búsquedas de partner de este import.
        """
        if not partner or 'account.move' not in self.env:
            return False
        try:
            return bool(self.env['account.move'].with_user(1).search([
                ('commercial_partner_id', '=', (partner.commercial_partner_id or partner).id),
                ('move_type', 'in', ('out_invoice', 'out_refund')),
                ('state', '=', 'posted'),
            ], limit=1))
        except Exception as e:
            _logger.warning("BILLING_ON_MAIN: no se pudo medir facturas del contacto id:%s: %s", partner.id, e)
            return True

    def _meli_ar_default_consumidor_final(self, partner, company=None):
        """#caso-K52: comprador AR sin documento en billing_info ⇒ Consumidor Final + 'Sigd'.

        Sin documento la factura va al contacto principal, que se crea sin datos fiscales
        (tipo 'VAT' por default de l10n_latam_base, responsabilidad vacía) y ARCA la rechaza.
        Sólo actúa si la compañía es AR, l10n_ar está instalado y el contacto comercial no tiene
        ni responsabilidad ni vat: un contacto con DNI/CUIT o con responsabilidad cargada no se toca.
        Nunca rompe el import. Devuelve True si escribió.
        """
        company = company or self.env.company
        if not partner or not company or (company.country_id.code or '') != 'AR':
            return False
        Partner = self.env['res.partner']
        if ('l10n_ar_afip_responsibility_type_id' not in Partner._fields
                or 'l10n_latam_identification_type_id' not in Partner._fields):
            return False
        target = partner.commercial_partner_id or partner
        if target.l10n_ar_afip_responsibility_type_id or (target.vat or '').strip():
            return False
        res_cf = self.env.ref('l10n_ar.res_CF', raise_if_not_found=False)
        it_sigd = self.env.ref('l10n_ar.it_Sigd', raise_if_not_found=False)
        vals = {}
        if res_cf:
            vals['l10n_ar_afip_responsibility_type_id'] = res_cf.id
        if it_sigd and target.l10n_latam_identification_type_id != it_sigd:
            vals['l10n_latam_identification_type_id'] = it_sigd.id
        if not vals:
            return False
        try:
            with self.env.cr.savepoint():
                target.write(vals)
            _logger.info("MELI_AR_CF_SIN_DOC: contacto id:%s sin documento ⇒ Consumidor Final + Sigd", target.id)
            return True
        except Exception as e:
            _logger.warning("MELI_AR_CF_SIN_DOC: no se pudo marcar CF al contacto id:%s: %s", target.id, e)
            return False

    def _meli_linked_sales(self):
        """Ventas de estas ordenes. No se buscan por meli_order_id: en un pack guarda «101,102»."""
        if not self:
            return self.env['sale.order']
        return self.sale_order | self.env['sale.order'].search([('meli_orders', 'in', self.ids)])

    def _meli_billing_docs(self):
        """Documentos de facturacion distintos que ML informo para estas ordenes, por numero de orden (no por
        orden de importacion): {clave: (documento, [ordenes])}. Una orden cancelada solo cuenta si las vigentes
        no traen ninguno."""
        known = self.filtered(lambda o: _meli_doc_key(o.billing_doc_number))
        docs = {}
        for order in (known.filtered(lambda o: o.status not in ('cancelled', 'invalid')) or known).sorted(
                lambda o: (len(o.order_id or ''), o.order_id or '', o.id)):
            docs.setdefault(_meli_doc_key(order.billing_doc_number), (order.billing_doc_number, []))[1].append(order.order_id or '')
        return docs

    def _meli_billing_contact(self, main=None, company=None, doc_number=None):
        """Receptor que corresponde a la venta de estas ordenes: el contacto con el documento que ML informo, este
        en la orden que este. Con documentos distintos, el de la orden de numero mas bajo. Vacio = ninguna lo tiene."""
        partners = self.env['res.partner'].with_user(1)
        key = _meli_doc_key(doc_number)
        if not key:
            key, (doc_number, _oids) = next(iter(self._meli_billing_docs().items()), ('', ('', [])))
        if not key:
            return self.env['res.partner']
        own = self.sudo().billing_partner_id.sorted('id') | (main or partners).sudo()
        contact = own.filtered(lambda p: p.active and _meli_doc_key(p._meli_document()) == key)[:1] or partners.search(
            partners._meli_document_domain(doc_number) + [('type', '=', 'invoice'),
            ('company_id', 'in', [company.id, False] if company else [False])], order='id', limit=1)
        return contact.with_env(self.env)

    def _meli_store_billing(self, partner, doc_number):
        """Guarda en la orden SU documento y SU contacto de facturacion. El comprador guarda solo los de
        la ultima compra sincronizada. Si ML no informa el dato, queda el que ya tenia."""
        self.ensure_one()
        doc_number = (doc_number or '').strip()
        if not partner or not (doc_number or not self.billing_doc_number):
            return
        # sólo si cambia: un write igual bloquea la fila y choca con otros imports
        if self.billing_partner_id != partner or (self.billing_doc_number or '') != doc_number:
            self.write({'billing_partner_id': partner.id, 'billing_doc_number': doc_number})

    def _meli_fetch_billing_doc(self, meli):
        """Documento de facturacion de ESTA orden, pedido a ML (ordenes importadas por una version anterior)."""
        self.ensure_one()
        try:
            response = meli.get("/orders/"+str(self.order_id), {'access_token':meli.access_token})
            info = self.get_billing_info(order_id=self.order_id, meli=meli, data=response.json()) or {}
            return str(info.get('DOC_NUMBER') or info.get('doc_number') or '').strip()
        except Exception as e:
            _logger.warning("MELI: no se pudo leer el dato fiscal de la orden %s: %s", self.order_id, e)
            return ''

    def orders_update_order_json( self, data, context=None, config=None, meli=None ):

        oid = data["id"]
        _fiscal_on_main = False  # los datos fiscales de esta orden van en el contacto principal
        _order_doc = ''  # documento de facturacion de ESTA orden
        order_json = data["order_json"]
        #_logger.info( "data:" + str(data) )
        context = context or self.env.context
        #_logger.info( "context:" + str(context) )
        company = (config and "company_id" in config._fields and config.company_id) or config or self.env.user.company_id
        if company and company._name == 'res.company':
            self = self.with_context(meli_sale_company_id=company.id)
        company_domain = ['|',('company_id','=',False),('company_id','=',company.id)]
        company_only_domain = [('company_id','=',company.id)]
        company_none_domain = [('company_id','=',False)]        
        if not config:
            config = company
        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)

        saleorder_obj = self.env['sale.order']
        saleorderline_obj = self.env['sale.order.line']
        product_obj = self.env['product.product']

        pricelist_obj = self.env['product.pricelist']
        respartner_obj = self.env['res.partner']

        plistid = None
        if (config and config.mercadolibre_pricelist):
            plistid = config.mercadolibre_pricelist
        else:
            error = { "error": "orders_update_order_json > no pricelist defined. Check config pricelist config: " + str(config and config.name)+" pricelist: "+str(config and config.mercadolibre_pricelist) }
            _logger.error(error)
            #_logger.info( "orders_update_order_json > filter:" + str(error) )
            return error
            #plistids = pricelist_obj.search([('currency_id','=','ARS')])[0]
            #if plistids:
            #    plistid = plistids

        order_obj = self.env['mercadolibre.orders']
        buyers_obj = self.env['mercadolibre.buyers']
        posting_obj = self.env['mercadolibre.posting']
        order_items_obj = self.env['mercadolibre.order_items']
        payments_obj = self.env['mercadolibre.payments']
        shipment_obj = self.env['mercadolibre.shipment']

        order = None
        sorder = None

        if meli.access_token=="PASIVA":
            order_json = self.prepare_orderjson(meli=meli, config=config)
            data["order_json"] = order_json
            #_logger.info(order_json: "+str(order_json))

        # 26.391: orden PAGADA con unit_price / total_amount / paid_amount nulos (ML los devuelve asi a veces):
        # se completan desde el pago aprobado cuando es inequivoco; si no, se marca el item sin precio.
        order_json = self._meli_fill_missing_amounts(order_json)
        order_fields = self.prepare_ml_order_vals( order_json=order_json, meli=meli, config=config )

        if ( "mercadolibre_channel_mkt" in config._fields and config.mercadolibre_channel_mkt and order_fields["context"] ):
            
            channel_block = True

            for channel in config.mercadolibre_channel_mkt:
                if channel.code == order_fields["context"]:
                    channel_block = False

            if channel_block:
                error = { "error": "orden filtrada por canal "+str(order_fields["context"]) }
                #_logger.info( "orders_update_order_json > filter:" + str(error) )
                return error


        if (    "mercadolibre_filter_order_datetime_start" in config._fields
                and "date_closed" in order_fields
                and order_fields["date_closed"]
                and config.mercadolibre_filter_order_datetime_start
                and config.mercadolibre_filter_order_datetime_start>parse(order_fields["date_closed"]) ):
            error = { "error": "orden filtrada por fecha START > " + str(order_fields["date_closed"]) + " inferior a "+str(ml_datetime(config.mercadolibre_filter_order_datetime_start)) }
            #_logger.info( "orders_update_order_json > filter:" + str(error) )
            return error


        if (    "mercadolibre_filter_order_datetime" in config._fields
                and "date_closed" in order_fields
                and order_fields["date_closed"]
                and config.mercadolibre_filter_order_datetime
                and config.mercadolibre_filter_order_datetime>parse(order_fields["date_closed"]) ):
            error = { "error": "orden filtrada por FROM > " + str(order_fields["date_closed"]) + " inferior a "+str(ml_datetime(config.mercadolibre_filter_order_datetime)) }
            #_logger.info( "orders_update_order_json > filter:" + str(error) )
            return error

        if (    "mercadolibre_filter_order_datetime_to" in config._fields
                and "date_closed" in order_fields
                and order_fields["date_closed"]
                and config.mercadolibre_filter_order_datetime_to
                and config.mercadolibre_filter_order_datetime_to<parse(order_fields["date_closed"]) ):
            error = { "error": "orden filtrada por fecha TO > " + str(order_fields["date_closed"]) + " superior a "+str(ml_datetime(config.mercadolibre_filter_order_datetime_to)) }
            #_logger.info( "orders_update_order_json > filter:" + str(error) )
            return error

        #_logger.info(orders_update_order_json > data "+str(data['id']) + " json:" + str(data['order_json']['id']) )

        # #caso-K13: UNA orden (o carrito) se importa una sola vez aunque la traigan dos procesos a la vez
        # (barrido del cron de ordenes + notificaciones). Lock por pack/orden y, bajo el lock, ¿ya la
        # commiteo otro despues de nuestro snapshot? ⇒ se saltea. Ver models/import_lock.py.
        _ml_oid = order_json.get("id")
        _ml_pack = order_json.get("pack_id")
        _ml_ship = (order_json.get("shipping") or {}).get("id") if isinstance(order_json.get("shipping"), dict) else None
        if _ml_oid:
            _busy = _meli_import_guard(self.env, [_ml_pack, _ml_oid], [
                ('mercadolibre_orders', 'order_id', [_ml_oid]),
                ('mercadolibre_orders', 'pack_id', [_ml_pack]),
                ('mercadolibre_shipment', 'shipping_id', [_ml_ship]),
            ], label='orden %s%s' % (_ml_oid, (' (carrito %s)' % _ml_pack) if _ml_pack else ''))
            if _busy:
                return {'error': _busy}

        # if id is defined, we are updating existing one
        if (oid):
            order = order_obj.browse(oid )
            if (order):
                #_logger.info(order)
                sorder_s = saleorder_obj.search([ ('meli_order_id','=',order.order_id) ] )
                if (sorder_s):
                    #_logger.info(sorder_s)
                    if (len(sorder_s)>1):
                        sorder = sorder_s[0]
                    else:
                        sorder = sorder_s
        else:
        #we search for existing order with same order_id => "id"
            order_s = order_obj.search([ ('order_id','=','%s' % (str(order_json["id"]))) ] )
            if (order_s):
                if (len(order_s)>1):
                    order = order_s[0]
                else:
                    order = order_s
            #    order = order_obj.browse(order_s[0] )

            sorder_s = saleorder_obj.search([ ('meli_order_id','=','%s' % (str(order_json["id"]))) ] )
            if (sorder_s):
                if (len(sorder_s)>1):
                    sorder = sorder_s[0]
                else:
                    sorder = sorder_s
            #if (sorder_s and len(sorder_s)>0):
            #    sorder = saleorder_obj.browse(sorder_s[0] )

        # la venta de un pack no se encuentra por el id de una sola orden
        _blocked = ((sorder or saleorder_obj) | (order or order_obj)._meli_linked_sales()).filtered('meli_update_forbidden')[:1]
        if _blocked:
            # 26.309 (caso-K02): freno sin escritura. WARNING una vez por venta (era ERROR en cada
            # llamada) + marca para que la notificacion se cierre sin reintentar.
            meli_log_update_forbidden(_logger, _blocked, " (orden ML %s)" % order_json.get("id"))
            return {'error': 'Forbidden to upate by meli_oerp', 'meli_update_forbidden': True}

        seller_id = None
        if config.mercadolibre_seller_user:
            seller_id = config.mercadolibre_seller_user.id


        partner_id = False
        partner_shipping_id = False
        partner_invoice_id = False  # #caso-K18: si la orden llega sin buyer no se asignaba y abortaba en la asignación de contactos
        buyer_id = False  # #caso-K14-K19: definido siempre; se vincula a la orden también cuando la orden es NUEVA
        _mx_cfdi_billing_info = {}  # MLM: regimen / uso de CFDI de billing-info (ver _meli_mx_apply_cfdi)
        _mx_cfdi_new_partner_ids = set()  # contactos creados en ESTA importacion (el dato de ML manda)

        if not 'buyer' in order_json or not 'name' in order_json['buyer'] or not 'first_name' in order_json['buyer']:
            #_logger.info("Buyer not present, fetch order")
            response = meli.get("/orders/"+str(order_json['id']), {'access_token':meli.access_token})
            order_json = response.json()
            # #caso-K14-K19: los módulos que heredan este método y post-procesan después de super()
            # leen data['order_json']: tiene que ser el mismo que se usó en esta importación.
            if isinstance(data, dict):
                data['order_json'] = order_json
            #_logger.info(order_json)

        if 'buyer' in order_json:
            Buyer = order_json['buyer']

            # --- ALERTA: comprador genérico (GLOBALCOMPRADOR) ---
            # Este comprador ficticio se usa en órdenes internas/fulfillment sin datos reales.
            # En Brasil y otros países con facturación electrónica, esto impide emitir NFe/XML
            # porque el contacto no tiene CPF/CNPJ ni nombre fiscal real.
            # Los errores de NCM que aparecen suelen ser consecuencia de este mismo problema.
            _buyer_id_raw = str(Buyer.get('id', '') or '')
            if _buyer_id_raw.upper() in ('GLOBALCOMPRADOR', 'CLIENTEML'):
                _logger.warning(
                    "BUYER_GENERICO: order %s usa comprador ficticio id='%s'. "
                    "No habra CPF/CNPJ ni nombre fiscal real. "
                    "En Brasil esto bloquea la emision de NFe. "
                    "Revisar manualmente el contacto de facturacion del pedido.",
                    order_json.get('id', '?'), _buyer_id_raw
                )
                if order:
                    order.message_post(
                        body=(
                            "⚠️ COMPRADOR GENÉRICO detectado (id: %s). "
                            "Este pedido no tiene datos fiscales reales del comprador. "
                            "Para emitir NFe/Nota Fiscal es necesario corregir manualmente "
                            "el contacto de facturación (CPF/CNPJ, nombre legal)."
                        ) % _buyer_id_raw,
                        message_type='comment'
                    )

            Buyer['billing_info'] = self.get_billing_info(order_id=order_json['id'],meli=meli,data=order_json)
            _mx_cfdi_billing_info = Buyer['billing_info'] or {}
            _logger.debug("BUYER_DATA: order=%s buyer_id=%s billing_info_keys=%s doc_type=%s doc_number=%s",
                         order_json.get('id','?'), _buyer_id_raw,
                         list(Buyer.get('billing_info', {}).keys()),
                         Buyer.get('billing_info', {}).get('doc_type', 'N/A'),
                         Buyer.get('billing_info', {}).get('doc_number', 'N/A'))
            # Nombre para contacto principal: usar nombre del buyer de MeLi (de la orden)
            Buyer['first_name'] = ('first_name' in Buyer and Buyer['first_name']) or ''
            Buyer['last_name'] = ('last_name' in Buyer and Buyer['last_name']) or ''
            # Fallback a nickname si el buyer no tiene first/last name
            if not Buyer['first_name'] and not Buyer['last_name']:
                Buyer['first_name'] = ('nickname' in Buyer and Buyer['nickname']) or ''
            Buyer['first_name'] = Buyer['first_name'] and Buyer['first_name'].strip().title()
            Buyer['last_name'] = Buyer['last_name'] and Buyer['last_name'].strip().title()
            Buyer['business_name'] = ('business_name' in Buyer and Buyer['business_name']) or ''

            # Nombre para facturación: priorizar billing_info (nombre legal/fiscal)
            _billing_fn = ('FIRST_NAME' in Buyer['billing_info'] and Buyer['billing_info']['FIRST_NAME']) or ''
            _billing_ln = ('LAST_NAME' in Buyer['billing_info'] and Buyer['billing_info']['LAST_NAME']) or ''
            _billing_bn = ('BUSINESS_NAME' in Buyer['billing_info'] and Buyer['billing_info']['BUSINESS_NAME']) or ''
            billing_full_name = ''
            if _billing_fn:
                billing_full_name = _billing_fn.strip().title()
                # BUG-011: no concatenar el apellido si ML lo manda igual al nombre
                # (razón social repetida en FIRST_NAME y LAST_NAME de billing_info).
                if _billing_ln and _meli_norm_name(_billing_ln) != _meli_norm_name(_billing_fn):
                    billing_full_name += ' ' + _billing_ln.strip().title()
            billing_full_name = billing_full_name or _billing_bn or self.buyer_full_name(Buyer)
            Receiver = False
            if ('shipping' in order_json and order_json['shipping']):
                if ('receiver_address' in order_json['shipping']):
                    Receiver = order_json['shipping']['receiver_address']
                elif ('id' in order_json['shipping']):
                    Shipment = self.env["mercadolibre.shipment"].search([('shipping_id','=',order_json['shipping']["id"])],limit=1)
                    #_logger.info("Shipment:"+str(Shipment))
                    if (len(Shipment)==1):
                        Receiver = self._meli_receiver_from_shipment(Shipment)
                    else:
                        shipres = meli.get("/shipments/"+ str(order_json['shipping']['id']),  {'access_token':meli.access_token })
                        if shipres:
                            shpjson = shipres.json()
                            if "receiver_address" in shpjson:
                                Receiver = shpjson["receiver_address"]
            #_logger.info("Buyer:"+str(Buyer) )
            #_logger.info(order_json)
            #_logger.info("Buyer:"+str(Buyer) )
            #_logger.info("Receiver:"+str(Receiver) )
            # Direccion de UNA sola fuente: facturacion entera o envio entero (nunca el estado del envio
            # con la calle de facturacion). Ver _meli_partner_address_vals.
            _meli_addr = self._meli_partner_address_vals(Receiver, Buyer)
            meli_buyer_fields = {
                'name': self.buyer_full_name(Buyer),
                'street': _meli_addr.get('street', ''),
                'city': _meli_addr.get('city', ''),
                'country_id': _meli_addr.get('country_id') or self.country(Receiver,Buyer),
                'state_id': _meli_addr.get('state_id', False),
                'zip': _meli_addr.get('zip', ''),
                'phone': self.full_phone( Buyer ),
                #'email': Buyer['email'],
                'meli_buyer_id': Buyer['id'],
            }
            set_client_company = "mercadolibre_cron_get_orders_client_set_company" in config._fields and config.mercadolibre_cron_get_orders_client_set_company
            if company and company.id and set_client_company:
                meli_buyer_fields["company_id"] = company.id
            meli_buyer_fields.update(self.fix_locals(Receiver=Receiver,Buyer=Buyer))
            if company:
                meli_buyer_fields["lang"] =  company.partner_id.lang

            buyer_fields = {
                'buyer_id': Buyer['id'],
                'nickname': ('nickname' in Buyer and Buyer['nickname']) or "",
                'email': ('email' in Buyer and Buyer['email']) or "",
                'phone': self.full_phone( Buyer ),
                'alternative_phone': self.full_alt_phone( Buyer ),
                'first_name': ('first_name' in Buyer and Buyer['first_name']) or "",
                'last_name': ('last_name' in Buyer and Buyer['last_name']) or "",
                'billing_info': self.billing_info(Buyer['billing_info']),
            }
            buyer_fields.update(self.buyer_additional_info(Buyer['billing_info']))
            _order_doc = buyer_fields.get('billing_info_doc_number')
            buyer_fields.update({'name': self.buyer_full_name(Buyer) })

            #buyer_ids = buyers_obj.sudo().search([  ('buyer_id','=',buyer_fields['buyer_id'] ) ] + company_domain, limit=1 )

            query = """SELECT id
            FROM   mercadolibre_buyers
            WHERE
            buyer_id = %s
            """
            cr = MeliCr( self )
            respquery = cr.execute(query, (str(buyer_fields['buyer_id']),))
            results = cr.fetchall()
            buyer_ids = results
            #_logger.info("Buyer ids: "+str(buyer_ids))
            buyer_id = False
            if ( not buyer_ids ):
                #_logger.info( "creating buyer "+str(buyer_fields['buyer_id'])+" order id:" + str(order and order.name))
                #_logger.info(buyer_fields)
                # Use savepoint to handle race condition gracefully
                # If another transaction creates the buyer, we can rollback to savepoint and search
                try:
                    self.env.cr.execute("SAVEPOINT buyer_create")
                    buyer_id = buyers_obj.sudo().create(( buyer_fields ))
                    self.env.cr.execute("RELEASE SAVEPOINT buyer_create")
                except Exception as e:
                    # Handle race condition: another transaction may have created the buyer
                    if 'unique' in str(e).lower() or 'duplicate' in str(e).lower():
                        self.env.cr.execute("ROLLBACK TO SAVEPOINT buyer_create")
                        _logger.info("Buyer %s created by concurrent transaction, fetching...", buyer_fields['buyer_id'])
                        buyer_id = buyers_obj.sudo().search([('buyer_id', '=', buyer_fields['buyer_id'])], limit=1)
                        if buyer_id:
                            buyer_id.sudo().write(buyer_fields)
                    else:
                        self.env.cr.execute("ROLLBACK TO SAVEPOINT buyer_create")
                        raise
            else:
                buyer_id = buyers_obj.sudo().browse(buyer_ids and buyer_ids[0])
                #buyer_id = buyer_ids[0]
                if buyer_id:
                    buyer_id.sudo().write( ( buyer_fields ) )
                #if (len(buyer_ids)>0):
                #      buyer_id = buyer_ids[0]
            if (buyer_id):
                meli_buyer_fields['meli_buyer'] = buyer_id.id
                if (('doc_type' in Buyer['billing_info']) and ('afip.responsability.type' in self.env)):
                    doctypeid = self.env['res.partner.id_category'].search([('code','=',Buyer['billing_info']['doc_type'])]).id
                    if (doctypeid):
                        meli_buyer_fields['main_id_category_id'] = doctypeid
                        meli_buyer_fields['main_id_number'] = Buyer['billing_info']['doc_number']
                        if (Buyer['billing_info']['doc_type']=="CUIT"):
                            #IVA Responsable Inscripto
                            if ('business_name' in Buyer and Buyer['business_name']):
                                meli_buyer_fields['company_type'] = 'company'
                                #TODO: add company contact
                            if ('TAXPAYER_TYPE_ID' in Buyer['billing_info'] and Buyer['billing_info']['TAXPAYER_TYPE_ID'] and Buyer['billing_info']['TAXPAYER_TYPE_ID']=="IVA Responsable Inscripto"):
                                afipid = self.env['afip.responsability.type'].search([('code','=',1)]).id
                                meli_buyer_fields["afip_responsability_type_id"] = afipid
                        else:
                            #if (Buyer['billing_info']['doc_type']=="DNI"):
                            #Consumidor Final
                            afipid = self.env['afip.responsability.type'].search([('code','=',5)]).id
                            meli_buyer_fields["afip_responsability_type_id"] = afipid
                    else:
                        _logger.error("res.partner.id_category:" + str(Buyer['billing_info']['doc_type']))

                #Mexico
                if (('doc_type' in Buyer['billing_info']) and ('l10n_mx_edi_fiscal_regime' in self.env['res.partner']._fields)):
                    if ( Buyer['billing_info']['doc_type'] and Buyer['billing_info']['doc_type'] != "CURP" ):
                        meli_buyer_fields['vat'] = Buyer['billing_info']['doc_number']
                    

                # Tracking: campos fiscales seteados EXPLÍCITAMENTE por datos de ML
                # (vs defaults como CF code=5). Se usa en el UPDATE path para no
                # sobreescribir datos fiscales buenos con defaults del cron.
                _ml_explicit_fiscal_fields = set()

                #Chile/Arg/Latam
                if ( ('doc_type' in Buyer['billing_info']) and ('l10n_latam_identification_type_id' in self.env['res.partner']._fields) ):
                    _doc_type = Buyer['billing_info']['doc_type']
                    doc_type_id = self.env["l10n_latam.identification.type"].search([('country_id','=',company.country_id.id),('name','ilike',_doc_type)],limit=1)

                    # Fallback para Argentina: buscar por código AFIP si no se encontró por nombre
                    if not doc_type_id and company.country_id.code == "AR" and 'l10n_ar_afip_code' in self.env["l10n_latam.identification.type"]._fields:
                        afip_code_map = {'DNI': '96', 'CUIT': '80', 'CUIL': '86', 'CDI': '87', 'LE': '89', 'LC': '90', 'CI': '91', 'PASAPORTE': '94'}
                        afip_code = afip_code_map.get(_doc_type.upper())
                        if afip_code:
                            doc_type_id = self.env["l10n_latam.identification.type"].search([
                                ('country_id','=',company.country_id.id),
                                ('l10n_ar_afip_code','=',afip_code)
                            ],limit=1)
                            # Fallback: buscar por código AFIP sin filtro de país
                            if not doc_type_id:
                                doc_type_id = self.env["l10n_latam.identification.type"].search([
                                    ('l10n_ar_afip_code','=',afip_code)
                                ],limit=1)

                    # Fallback: buscar por nombre sin filtro de país
                    if not doc_type_id:
                        doc_type_id = self.env["l10n_latam.identification.type"].search([('name','ilike',_doc_type)],limit=1)

                    if not doc_type_id:
                        _logger.warning("l10n_latam.identification.type no encontrado para doc_type=%s country=%s", _doc_type, company.country_id.code)

                    if (_doc_type=="RUT"):
                        meli_buyer_fields['l10n_latam_identification_type_id'] = (doc_type_id and doc_type_id.id) or 4
                    if (_doc_type=="RUN"):
                        meli_buyer_fields['l10n_latam_identification_type_id'] = (doc_type_id and doc_type_id.id) or 5
                    if (doc_type_id):
                        meli_buyer_fields['l10n_latam_identification_type_id'] = (doc_type_id and doc_type_id.id)

                    if (company.country_id.code == "AR" and 'l10n_ar.afip.responsibility.type' in self.env
                        and 'l10n_ar_afip_responsibility_type_id' in self.env['res.partner']._fields):
                        _taxpayer_raw = Buyer['billing_info'].get('TAXPAYER_TYPE_ID', '') or ''
                        _taxpayer_upper = _taxpayer_raw.strip().upper()
                        _afip_code_map = {
                            'IVA RESPONSABLE INSCRIPTO': 1,
                            'RESPONSABLE INSCRIPTO': 1,
                            # ML can send 'IVA Sujeto Exento' or just 'IVA Exento' — both map to code=4
                            'IVA SUJETO EXENTO': 4,
                            'IVA EXENTO': 4,
                            'EXENTO': 4,
                            'SUJETO EXENTO': 4,
                            'RESPONSABLE MONOTRIBUTO': 6,
                            'MONOTRIBUTO': 6,
                            # #caso-K14-K19: informado por ML => dato explícito (corrige un valor previo)
                            'CONSUMIDOR FINAL': 5,
                        }
                        if _taxpayer_upper and _taxpayer_upper in _afip_code_map:
                            _afip_code = _afip_code_map[_taxpayer_upper]
                            _ml_explicit_fiscal_fields.add('l10n_ar_afip_responsibility_type_id')
                        else:
                            _afip_code = 5  # Default: Consumidor Final
                        afipid = self.env['l10n_ar.afip.responsibility.type'].search([('code','=',_afip_code)], limit=1).id
                        if afipid:
                            meli_buyer_fields["l10n_ar_afip_responsibility_type_id"] = afipid

                    if Buyer['billing_info'].get('doc_type'):
                        _ml_explicit_fiscal_fields.add('l10n_latam_identification_type_id')
                    if Buyer['billing_info'].get('doc_number'):
                        _ml_explicit_fiscal_fields.add('vat')
                    meli_buyer_fields['vat'] = Buyer['billing_info']['doc_number']

                #Arg 15.0/17.0 CER BlueOrange Blue Orange
                if (('doc_type' in Buyer['billing_info']) and ('partner_document_type_id' in self.env['res.partner']._fields) ):
                    doc_type = Buyer['billing_info']['doc_type']
                    doc_type_id = self.env["partner.document.type"].search([('name','ilike',doc_type)],limit=1)
                    if (doc_type_id):
                        meli_buyer_fields['partner_document_type_id'] = (doc_type_id and doc_type_id.id)
                    _logger.info("CER_BLOCK: doc_type=%s doc_type_id=%s", doc_type, doc_type_id.id if doc_type_id else None)

                    tax_type = 'TAXPAYER_TYPE_ID' in Buyer['billing_info'] and Buyer['billing_info']['TAXPAYER_TYPE_ID']
                    _cer_taxpayer_explicit = False
                    if (tax_type):
                        _cer_taxpayer_explicit = True
                        if (tax_type=="Monotributo"):
                            tax_type = "Responsable Monotributo"
                        if (tax_type=="IVA Exento"):
                            tax_type = "Exento"
                    else:
                        if (doc_type=="DNI"):
                            tax_type = "Consumidor Final"

                    tax_type_id = self.env["account.fiscal.position"].search([('name','ilike',tax_type),('company_id','=',company.id)],limit=1)
                    if (tax_type_id and 'property_account_position_id' in self.env['res.partner']._fields):
                        meli_buyer_fields['property_account_position_id'] = (tax_type_id and tax_type_id.id)
                        if _cer_taxpayer_explicit:
                            _ml_explicit_fiscal_fields.add('property_account_position_id')

                    if doc_type:
                        _ml_explicit_fiscal_fields.add('partner_document_type_id')

                    # CER/Blue Orange: también setear l10n_ar_afip_responsibility_type_id
                    # si el campo existe (requerido por AFIP WSFE para validar facturas)
                    _has_afip_model = 'l10n_ar.afip.responsibility.type' in self.env
                    _has_afip_field = 'l10n_ar_afip_responsibility_type_id' in self.env['res.partner']._fields
                    _already_set = 'l10n_ar_afip_responsibility_type_id' in meli_buyer_fields
                    _logger.info("CER_BLOCK AFIP: country=%s has_model=%s has_field=%s already_set=%s tax_type=%s",
                                 company.country_id.code, _has_afip_model, _has_afip_field, _already_set, tax_type)
                    if (company.country_id.code == "AR"
                        and _has_afip_model and _has_afip_field and not _already_set):
                        # Default: Consumidor Final (code=5)
                        afip_resp = self.env['l10n_ar.afip.responsibility.type'].search([('code','=',5)], limit=1)
                        if tax_type and afip_resp:
                            _afip_map_cer = {
                                'IVA RESPONSABLE INSCRIPTO': 1,
                                'RESPONSABLE INSCRIPTO': 1,
                                'RESPONSABLE MONOTRIBUTO': 6,
                                'MONOTRIBUTO': 6,
                                'IVA SUJETO EXENTO': 4,
                                'EXENTO': 4,
                                'CONSUMIDOR FINAL': 5,
                            }
                            afip_code = _afip_map_cer.get((tax_type or '').strip().upper(), 5)
                            afip_resp = self.env['l10n_ar.afip.responsibility.type'].search([('code','=',afip_code)], limit=1)
                        if afip_resp:
                            meli_buyer_fields['l10n_ar_afip_responsibility_type_id'] = afip_resp.id
                            if _cer_taxpayer_explicit:
                                _ml_explicit_fiscal_fields.add('l10n_ar_afip_responsibility_type_id')
                            _logger.info("CER_BLOCK AFIP: SET l10n_ar_afip_responsibility_type_id=%s (code=%s, tax_type=%s, explicit=%s)",
                                         afip_resp.id, afip_resp.code, tax_type, _cer_taxpayer_explicit)
                        else:
                            _logger.warning("CER_BLOCK AFIP: no se encontró l10n_ar.afip.responsibility.type para tax_type=%s", tax_type)
                    elif company.country_id.code == "AR" and _already_set:
                        _logger.info("CER_BLOCK AFIP: SKIP (ya seteado por bloque l10n_latam)")
                    elif company.country_id.code == "AR":
                        _logger.warning("CER_BLOCK AFIP: SKIP (has_model=%s has_field=%s)", _has_afip_model, _has_afip_field)

                    meli_buyer_fields['vat'] = Buyer['billing_info']['doc_number']

                #Chile YNext
                if (1==2 and  ('doc_type' in Buyer['billing_info']) and ('dte_email' in self.env['res.partner']._fields)):

                    meli_buyer_fields['dte_email'] = 'nomail@fake.com'
                    
                    if ('giro' in self.env['res.partner']._fields):
                        meli_buyer_fields['giro'] = 'SIN GIRO'

                    vatn = Buyer['billing_info']['doc_number']
                    if (len(vatn)==9):
                        vatn = vatn[:2]+"."+vatn[2:5]+"."+vatn[5:8]+"-"+vatn[8:9]
                    if (len(vatn)==8):
                        vatn = vatn[:1]+"."+vatn[1:4]+"."+vatn[4:7]+"-"+vatn[7:8]
                    meli_buyer_fields['vat'] = vatn

                #latam Chile - l10n_cl_edi
                if ( company.country_id.code=="CL" and ('doc_type' in Buyer['billing_info']) and ('l10n_latam_identification_type_id' in self.env['res.partner']._fields ) ):

                    if (Buyer['billing_info']['doc_type']=="RUT"):
                        #rut
                        meli_buyer_fields['l10n_latam_identification_type_id'] = self.env['l10n_latam.identification.type'].search([('name','=','RUT'),('country_id','=',company.country_id.id)],limit=1).id

                    if (Buyer['billing_info']['doc_type']=="RUN"):
                        #rut
                        meli_buyer_fields['l10n_latam_identification_type_id'] = self.env['l10n_latam.identification.type'].search([('name','=','RUN'),('country_id','=',company.country_id.id)],limit=1).id

                    if (Buyer['billing_info']['doc_type']=="DNI"):
                        #rut
                        meli_buyer_fields['l10n_latam_identification_type_id'] = self.env['l10n_latam.identification.type'].search([('name','=','DNI'),('country_id','=',company.country_id.id)],limit=1).id


                    vatn = Buyer['billing_info']['doc_number']
                    is_business = False
                    sep_millon = cl_vat_sep_million
                    if (len(vatn)==9):
                        vatn = vatn[:2]+str(sep_millon)+vatn[2:5]+""+vatn[5:8]+"-"+vatn[8:9]
                        isb = float(vatn[:2])
                        #_logger.info(Chile VAT: is business:"+str(isb))
                        is_business = (isb >= 50)
                        #_logger.info(Chile VAT: is business? "+str(is_business))
                    if (len(vatn)==8):
                        vatn = str("0")+vatn[:1]+str(sep_millon)+vatn[1:4]+""+vatn[4:7]+"-"+vatn[7:8]
                    meli_buyer_fields['vat'] = vatn

                    if "l10n_cl_sii_taxpayer_type" in self.env['res.partner']._fields:
                        if is_business:
                            meli_buyer_fields['l10n_cl_sii_taxpayer_type'] = "1"
                            meli_buyer_fields['company_type'] = "company"
                        else:
                            meli_buyer_fields['l10n_cl_sii_taxpayer_type'] = "3"
                            meli_buyer_fields['company_type'] = "person"


                #CHILE, Daniel Santibañez localization
                if ( ('doc_type' in Buyer['billing_info']) and ('document_type_id' in self.env['res.partner']._fields) and ('document_number' in self.env['res.partner']._fields) ):

                    if (Buyer['billing_info']['doc_type']=="RUT"):
                        meli_buyer_fields['document_type_id'] = self.env['sii.document_type'].search([('code','=','RUT')],limit=1).id
                    elif (Buyer['billing_info']['doc_type']):
                        meli_buyer_fields['document_type_id'] = self.env['sii.document_type'].search([('code','=',Buyer['billing_info']['doc_type'])],limit=1).id

                    meli_buyer_fields['es_mipyme'] = True
                    vatn = Buyer['billing_info']['doc_number']
                    is_business = False
                    sep_millon = cl_vat_sep_million
                    if (len(vatn)==9):
                        vatn = vatn[:2]+"."+vatn[2:5]+"."+vatn[5:8]+"-"+vatn[8:9]
                        isb = float(vatn[:2])
                        #_logger.info(Chile VAT: is business:"+str(isb))
                        is_business = (isb >= 50)
                        #_logger.info(Chile VAT: is business? "+str(is_business))
                    if (len(vatn)==8):
                        vatn = str("0")+vatn[:1]+"."+vatn[1:4]+"."+vatn[4:7]+"-"+vatn[7:8]
                    #meli_buyer_fields['vat'] = vatn
                    meli_buyer_fields['document_number'] = vatn
                    meli_buyer_fields['vat'] = ""
                    del meli_buyer_fields['vat']
                    try:
                        #('activity_description' in self.env['res.partner']._fields) and meli_buyer_fields.update({"activity_description": self.env["sii.activity.description"].search([('name','=','NCP')],limit=1).id })

                        if ("billing_info_economic_activity" in buyer_fields and 'activity_description' in self.env['res.partner']._fields):
                            acti_desc = buyer_fields["billing_info_economic_activity"]
                            sii_giro = self.env["sii.activity.description"].search([('name','=',acti_desc)], limit=1 )
                            _logger.error("sii_giro: "+str(sii_giro))
                            if (not sii_giro):
                                sii_giro = self.env["sii.activity.description"].create(({
                                    "name": acti_desc
                                }))
                                _logger.error("creando sii_giro: "+str(sii_giro))

                            meli_buyer_fields['activity_description'] = (sii_giro and sii_giro.id) or None
                    except Exception as E:
                        _logger.error("billing_info_economic_activity"+str(E))
                        pass;

                    if ("billing_info_neighborhood" in buyer_fields or "billing_info_city_name" in buyer_fields):
                        #meli_buyer_fields['city_id'] = ""
                        comuna = buyer_fields["billing_info_neighborhood"] or buyer_fields["billing_info_city_name"]
                        res_city = self.env["res.city"].search([('name','ilike',comuna)], limit=1 )
                        if (res_city):
                            meli_buyer_fields['city_id'] = (res_city and res_city.id) or None
                        pass;
                
                    if ("billing_info_state_name" in buyer_fields and buyer_fields["billing_info_state_name"]):
                        if ("RM" in buyer_fields["billing_info_state_name"]):
                            meli_buyer_fields['city'] = "Santiago"



                #Colombia
                if ( ('doc_type' in Buyer['billing_info']) and ('l10n_co_document_type' in self.env['res.partner']._fields) ):
                    if ("fe_es_compania" in self.env['res.partner']._fields ):
                        meli_buyer_fields['fe_es_compania'] = '2'
                    if ("fe_correo_electronico" in self.env['res.partner']._fields ):
                        meli_buyer_fields['fe_correo_electronico'] = ('email' in Buyer and Buyer['email']) or ""

                    if (Buyer['billing_info']['doc_type']=="CC" or Buyer['billing_info']['doc_type']=="C.C."):
                        meli_buyer_fields['l10n_co_document_type'] = 'national_citizen_id'
                        if ("fe_tipo_documento" in self.env['res.partner']._fields):
                            meli_buyer_fields['fe_tipo_documento'] = '13'
                        if ("fe_tipo_regimen" in self.env['res.partner']._fields ):
                            meli_buyer_fields['fe_tipo_regimen'] = '00'
                        if ("fe_regimen_fiscal" in self.env['res.partner']._fields ):
                            meli_buyer_fields['fe_regimen_fiscal'] = '49'
                        if ("responsabilidad_fiscal_fe" in self.env['res.partner']._fields ):
                            R_99_PN_noaplica = self.env["l10n_co_cei_settings.responsabilidad_fiscal"].search([('codigo_fe_dian','=','R-99-PN')],limit=1)
                            if R_99_PN_noaplica:
                                meli_buyer_fields['responsabilidad_fiscal_fe'] = [ ( 6, 0, [R_99_PN_noaplica.id] ) ]

                    if (Buyer['billing_info']['doc_type']=="NIT"):
                        meli_buyer_fields['l10n_co_document_type'] = 'rut'
                        if ("fe_tipo_documento" in self.env['res.partner']._fields):
                            meli_buyer_fields['fe_tipo_documento'] = '31'
                        if ("fe_es_compania" in self.env['res.partner']._fields ):
                            meli_buyer_fields['fe_es_compania'] = '1'
                        #if ("fe_tipo_regimen" in self.env['res.partner']._fields ):
                        #    meli_buyer_fields['fe_tipo_regimen'] = '04'
                        #if ("fe_regimen_fiscal" in self.env['res.partner']._fields ):
                        #    meli_buyer_fields['fe_regimen_fiscal'] = '48'

                    if (Buyer['billing_info']['doc_type']=="CE"):
                        meli_buyer_fields['l10n_co_document_type'] = 'foreign_id_card'
                        if ("fe_tipo_documento" in self.env['res.partner']._fields):
                            meli_buyer_fields['fe_tipo_documento'] = '22'
                        if ("fe_tipo_regimen" in self.env['res.partner']._fields ):
                            meli_buyer_fields['fe_tipo_regimen'] = '00'
                        if ("fe_regimen_fiscal" in self.env['res.partner']._fields ):
                            meli_buyer_fields['fe_regimen_fiscal'] = '49'
                        if ("responsabilidad_fiscal_fe" in self.env['res.partner']._fields ):
                            R_99_PN_noaplica = self.env["l10n_co_cei_settings.responsabilidad_fiscal"].search([('codigo_fe_dian','=','R-99-PN')],limit=1)
                            if R_99_PN_noaplica:
                                meli_buyer_fields['responsabilidad_fiscal_fe'] = [ ( 6, 0, [R_99_PN_noaplica.id] ) ]

                    meli_buyer_fields['vat'] = Buyer['billing_info']['doc_number']

                    if ("xidentification" in self.env['res.partner']._fields):
                        meli_buyer_fields['xidentification'] = Buyer['billing_info']['doc_number']

                    if ("fe_nit" in self.env['res.partner']._fields):
                        meli_buyer_fields['fe_nit'] = Buyer['billing_info']['doc_number']
                        if (Buyer['billing_info']['doc_type']=="NIT"):
                            meli_buyer_fields['fe_nit'] = Buyer['billing_info']['doc_number'][0:10]
                            if ("fe_digito_verificacion" in self.env['res.partner']._fields):
                                meli_buyer_fields['fe_digito_verificacion'] = Buyer['billing_info']['doc_number'][-1]

                    if ("fe_primer_nombre" in self.env['res.partner']._fields):
                        nn = Buyer['first_name'].split(" ")
                        if (len(nn)>1):
                            meli_buyer_fields['fe_primer_nombre'] = nn[0]
                            meli_buyer_fields['fe_segundo_nombre'] = nn[1]
                        else:
                            meli_buyer_fields['fe_primer_nombre'] = Buyer['first_name']
                    if ("fe_primer_apellido" in self.env['res.partner']._fields):
                        nn = Buyer['last_name'].split(" ")
                        if (len(nn)>1):
                            meli_buyer_fields['fe_primer_apellido'] = nn[0]
                            meli_buyer_fields['fe_segundo_apellido'] = nn[1]
                        else:
                            meli_buyer_fields['fe_primer_apellido'] = Buyer['last_name']

                #Colombia2
                if ( ('doc_type' in Buyer['billing_info']) and ('l10n_co_document_typee' in self.env['res.partner']._fields) ):

                    if ("fe_es_compania" in self.env['res.partner']._fields ):
                        meli_buyer_fields['fe_es_compania'] = '2'

                    if ("fe_correo_electronico" in self.env['res.partner']._fields ):
                        meli_buyer_fields['fe_correo_electronico'] = ('email' in Buyer and Buyer['email']) or ""

                    meli_buyer_fields['email'] = ('email' in Buyer and Buyer['email']) or ""

                    if ("tribute_id" in self.env['res.partner']._fields ):
                        tributeIVA01 = self.env['dian.tributes'].search([("code","like","01")],limit=1)
                        if tributeIVA01:
                            meli_buyer_fields['tribute_id'] = tributeIVA01.id
                            #_logger.info(tribute_id: tributeIVA01:"+str(tributeIVA01 and tributeIVA01.name))

                    fisc_noresp = False
                    fisc_simple = False
                    if ("fiscal_responsability_ids" in self.env['res.partner']._fields ):
                        fisc_noresp = self.env['dian.fiscal.responsability'].search([("name","like","No responsable")],limit=1)
                        fisc_simple = self.env['dian.fiscal.responsability'].search([("name","like","Simple")],limit=1)
                        #_logger.info(fiscal_responsability_ids: fisc_noresp:"+str(fisc_noresp and fisc_noresp.name)+" fisc_simple:"+str(fisc_simple and fisc_simple.name))



                    if (Buyer['billing_info']['doc_type']=="CC" or Buyer['billing_info']['doc_type']=="C.C."):
                        meli_buyer_fields['l10n_co_document_typee'] = 'national_citizen_id'
                        meli_buyer_fields['x_pn_retri'] = '23'

                        if ("fe_tipo_documento" in self.env['res.partner']._fields):
                            meli_buyer_fields['fe_tipo_documento'] = '13'
                        if ("fe_tipo_regimen" in self.env['res.partner']._fields ):
                            meli_buyer_fields['fe_tipo_regimen'] = '00'
                        if ("fe_regimen_fiscal" in self.env['res.partner']._fields ):
                            meli_buyer_fields['fe_regimen_fiscal'] = '49'
                        if ("responsabilidad_fiscal_fe" in self.env['res.partner']._fields ):
                            R_99_PN_noaplica = self.env["l10n_co_cei_settings.responsabilidad_fiscal"].search([('codigo_fe_dian','=','R-99-PN')],limit=1)
                            if R_99_PN_noaplica:
                                meli_buyer_fields['responsabilidad_fiscal_fe'] = [ ( 6, 0, [R_99_PN_noaplica.id] ) ]

                        if fisc_noresp:
                            meli_buyer_fields['fiscal_responsability_ids'] = [ ( 6, 0, [fisc_noresp.id] ) ]

                    if (Buyer['billing_info']['doc_type']=="NIT"):
                        meli_buyer_fields['l10n_co_document_typee'] = 'rut'
                        meli_buyer_fields['x_pn_retri'] = '6'

                        if ("fe_tipo_documento" in self.env['res.partner']._fields):
                            meli_buyer_fields['fe_tipo_documento'] = '31'
                        if ("fe_es_compania" in self.env['res.partner']._fields ):
                            meli_buyer_fields['fe_es_compania'] = '1'
                        #if ("fe_tipo_regimen" in self.env['res.partner']._fields ):
                        #    meli_buyer_fields['fe_tipo_regimen'] = '04'
                        #if ("fe_regimen_fiscal" in self.env['res.partner']._fields ):
                        #    meli_buyer_fields['fe_regimen_fiscal'] = '48'

                        if fisc_simple:
                            meli_buyer_fields['fiscal_responsability_ids'] = [ ( 6, 0, [fisc_simple.id] ) ]

                    if (Buyer['billing_info']['doc_type']=="CE"):
                        meli_buyer_fields['l10n_co_document_typee'] = 'foreign_id_card'

                        if ("fe_tipo_documento" in self.env['res.partner']._fields):
                            meli_buyer_fields['fe_tipo_documento'] = '22'
                        if ("fe_tipo_regimen" in self.env['res.partner']._fields ):
                            meli_buyer_fields['fe_tipo_regimen'] = '00'
                        if ("fe_regimen_fiscal" in self.env['res.partner']._fields ):
                            meli_buyer_fields['fe_regimen_fiscal'] = '49'
                        if ("responsabilidad_fiscal_fe" in self.env['res.partner']._fields ):
                            R_99_PN_noaplica = self.env["l10n_co_cei_settings.responsabilidad_fiscal"].search([('codigo_fe_dian','=','R-99-PN')],limit=1)
                            if R_99_PN_noaplica:
                                meli_buyer_fields['responsabilidad_fiscal_fe'] = [ ( 6, 0, [R_99_PN_noaplica.id] ) ]

                        if fisc_noresp:
                            meli_buyer_fields['fiscal_responsability_ids'] = [ ( 6, 0, [fisc_noresp.id] ) ]

                    meli_buyer_fields['vat'] = Buyer['billing_info']['doc_number']

                    if ("xidentification" in self.env['res.partner']._fields):
                        meli_buyer_fields['xidentification'] = Buyer['billing_info']['doc_number']

                    if ("fe_nit" in self.env['res.partner']._fields):
                        meli_buyer_fields['fe_nit'] = Buyer['billing_info']['doc_number']
                        if (Buyer['billing_info']['doc_type']=="NIT"):
                            meli_buyer_fields['fe_nit'] = Buyer['billing_info']['doc_number'][0:10]
                            if ("fe_digito_verificacion" in self.env['res.partner']._fields):
                                meli_buyer_fields['fe_digito_verificacion'] = Buyer['billing_info']['doc_number'][-1]

                    if ("x_name1" in self.env['res.partner']._fields) and Buyer['first_name']:
                        nn = Buyer['first_name'].split(" ")
                        if (len(nn)>1):
                            meli_buyer_fields['x_name1'] = nn[0]
                            meli_buyer_fields['x_name2'] = nn[1]
                        else:
                            meli_buyer_fields['x_name1'] = Buyer['first_name']


                    if ("x_lastname1" in self.env['res.partner']._fields) and Buyer['last_name']:
                        nn = Buyer['last_name'].split(" ")
                        if (len(nn)>1):
                            meli_buyer_fields['x_lastname1'] = nn[0]
                            meli_buyer_fields['x_lastname2'] = nn[1]
                        else:
                            meli_buyer_fields['x_lastname1'] = Buyer['last_name']

                    if not Buyer['first_name'] and ("x_name1" in self.env['res.partner']._fields):
                        nn = Buyer['name'].split(" ")
                        if (len(nn)==2):
                            meli_buyer_fields['x_name1'] = nn[0]
                            meli_buyer_fields['x_lastname1'] = nn[1]

                        if (len(nn)==3):
                            meli_buyer_fields['x_name1'] = nn[0]
                            meli_buyer_fields['x_name2'] = nn[1]
                            meli_buyer_fields['x_lastname1'] = nn[2]

                        if (len(nn)==4):
                            meli_buyer_fields['x_name1'] = nn[0]
                            meli_buyer_fields['x_name2'] = nn[1]
                            meli_buyer_fields['x_lastname1'] = nn[2]
                            meli_buyer_fields['x_lastname2'] = nn[3]

                if ( ('doc_type' in Buyer['billing_info']) and ('l10n_latam_identification_type_id' in self.env['res.partner']._fields ) and ('l10n_co_document_code' in self.env['l10n_latam.identification.type']._fields) ):
                    if (Buyer['billing_info']['doc_type']=="CC" or Buyer['billing_info']['doc_type']=="C.C."):
                        #national_citizen_id
                        meli_buyer_fields['l10n_latam_identification_type_id'] = self.env['l10n_latam.identification.type'].search([('l10n_co_document_code','=','national_citizen_id'),('country_id','=',company.country_id.id)],limit=1).id
                    if (Buyer['billing_info']['doc_type']=="CE" or Buyer['billing_info']['doc_type']=="C.E."):
                        #foreign_id_card
                        meli_buyer_fields['l10n_latam_identification_type_id'] = self.env['l10n_latam.identification.type'].search([('l10n_co_document_code','=','foreign_id_card'),('country_id','=',company.country_id.id)],limit=1).id
                    if (Buyer['billing_info']['doc_type']=="NIT" or Buyer['billing_info']['doc_type']=="N.I.T." or Buyer['billing_info']['doc_type']=="RUT"):
                        #rut
                        meli_buyer_fields['l10n_latam_identification_type_id'] = self.env['l10n_latam.identification.type'].search([('l10n_co_document_code','=','rut'),('country_id','=',company.country_id.id)],limit=1).id


                #Uruguay 13.0
                if ("tipodocumento_ids" in self.env['res.partner']._fields):

                    #OTROS
                    sibra_ci = self.env['sibra_addon_fe.tipodocumento'].search([('codigo','=',4)],limit=1)

                    if (Buyer['billing_info']['doc_type']=="CI"):

                        sibra_ci = self.env['sibra_addon_fe.tipodocumento'].search([('codigo','=',3)],limit=1)
                        if sibra_ci:
                            meli_buyer_fields['tipodocumento_ids'] = sibra_ci.id

                    elif (Buyer['billing_info']['doc_type']=="RUT"):

                        sibra_ci = self.env['sibra_addon_fe.tipodocumento'].search([('codigo','=',2)],limit=1)
                        if sibra_ci:
                            meli_buyer_fields['tipodocumento_ids'] = sibra_ci.id

                    else:
                        if sibra_ci:
                            meli_buyer_fields['tipodocumento_ids'] = sibra_ci.id

                    if ("documento" in self.env['res.partner']._fields and Buyer['billing_info']['doc_number']):
                        meli_buyer_fields['documento'] = Buyer['billing_info']['doc_number']

                    if ("property_payment_term_id" in self.env['res.partner']._fields) and config.mercadolibre_payment_term:
                        meli_buyer_fields['property_payment_term_id'] = config.mercadolibre_payment_term and config.mercadolibre_payment_term.id

                # ============================================================
                # BRASIL - CPF / CNPJ
                # MercadoLibre envia doc_type = "CPF" ou "CNPJ" en billing_info.
                # Odoo localizacion Brasil (l10n_br) usa:
                #   - cnpj_cpf  (campo propio del modulo l10n_br)
                #   - l10n_latam_identification_type_id (l10n_latam standard)
                #   - vat (fallback generico)
                # ============================================================
                if company.country_id.code == "BR" and 'doc_type' in Buyer['billing_info']:
                    _br_doc_type   = Buyer['billing_info'].get('doc_type', '') or ''
                    _br_doc_number = Buyer['billing_info'].get('doc_number', '') or ''
                    _logger.info("BR_BLOCK: doc_type=%s doc_number=%s", _br_doc_type, _br_doc_number)

                    if _br_doc_number:
                        # 1) Campo cnpj_cpf propio de l10n_br
                        if 'cnpj_cpf' in self.env['res.partner']._fields:
                            meli_buyer_fields['cnpj_cpf'] = _br_doc_number
                            _logger.info("BR_BLOCK: cnpj_cpf=%s", _br_doc_number)
                        else:
                            # Fallback: campo vat generico
                            meli_buyer_fields['vat'] = _br_doc_number
                            _logger.info("BR_BLOCK: vat (fallback)=%s", _br_doc_number)

                        # 2) Tipo de identificacion l10n_latam (Odoo 17+/19)
                        if 'l10n_latam_identification_type_id' in self.env['res.partner']._fields:
                            _br_latam_type = self.env['l10n_latam.identification.type'].search([
                                ('country_id', '=', company.country_id.id),
                                ('name', 'ilike', _br_doc_type),
                            ], limit=1)
                            if not _br_latam_type:
                                _br_latam_type = self.env['l10n_latam.identification.type'].search([
                                    ('name', 'ilike', _br_doc_type),
                                ], limit=1)
                            if _br_latam_type:
                                meli_buyer_fields['l10n_latam_identification_type_id'] = _br_latam_type.id
                                _logger.info("BR_BLOCK: l10n_latam_identification_type_id=%s (%s)", _br_latam_type.id, _br_latam_type.name)
                            else:
                                _logger.warning("BR_BLOCK: l10n_latam.identification.type nao encontrado para doc_type=%s", _br_doc_type)

                    # 3) Tipo de empresa: CNPJ = empresa, CPF = pessoa fisica
                    if _br_doc_type.upper() == 'CNPJ':
                        meli_buyer_fields['company_type'] = 'company'
                        _logger.info("BR_BLOCK: company_type=company (CNPJ)")
                    elif _br_doc_type.upper() == 'CPF':
                        meli_buyer_fields['company_type'] = 'person'
                        _logger.info("BR_BLOCK: company_type=person (CPF)")

            # ================================================================
            # ARQUITECTURA DE CONTACTOS:
            # - Contacto PADRE: identidad del buyer MeLi (nombre MeLi, phone, meli_buyer_id)
            #   No se modifican nombre ni datos fiscales una vez creado.
            # - Contacto HIJO (type=invoice): datos de facturación (nombre legal,
            #   VAT, tipo doc, posición fiscal, dirección fiscal).
            #   Uno por cada VAT único bajo el mismo padre. Se crea desde la primera compra.
            # ================================================================

            # --- Separar datos fiscales/facturación del contacto principal ---
            BILLING_ONLY_FIELDS = {
                'vat', 'main_id_category_id', 'main_id_number',
                'afip_responsability_type_id',
                'l10n_latam_identification_type_id', 'l10n_ar_afip_responsibility_type_id',
                'partner_document_type_id', 'property_account_position_id',
                'l10n_cl_sii_taxpayer_type', 'document_type_id', 'document_number',
                'es_mipyme', 'activity_description', 'city_id', 'dte_email', 'giro',
                'l10n_co_document_type', 'l10n_co_document_typee',
                'fiscal_responsibility_ids', 'fiscal_responsability_ids',
                'responsabilidad_fiscal_fe',
                'tribute_id', 'tipodocumento_ids', 'documento',
                'property_payment_term_id', 'company_type',
                'xidentification',
                'x_name1', 'x_name2', 'x_lastname1', 'x_lastname2', 'x_pn_retri',
                # Brasil
                'cnpj_cpf',
            }

            billing_child_fields = {}
            for _bf in list(meli_buyer_fields.keys()):
                # fe_* = todos los campos de facturación electrónica (Colombia)
                if _bf in BILLING_ONLY_FIELDS or _bf.startswith('fe_'):
                    billing_child_fields[_bf] = meli_buyer_fields.pop(_bf)
            billing_child_fields['name'] = billing_full_name
            _logger.debug("BILLING_SPLIT: billing_child_fields=%s | buyer_fields_remaining=%s",
                         list(billing_child_fields.keys()), list(meli_buyer_fields.keys()))

            # Dirección de facturación (va al contacto hijo)
            # Toda desde billing_info (calle, ciudad, CP, pais Y estado): ver _meli_billing_address_vals.
            if ("billing_info_street_name" in buyer_fields and buyer_fields["billing_info_street_name"]):
                billing_child_fields.update(self._meli_billing_address_vals(Receiver, Buyer))

            if ("fe_regimen_fiscal" in self.env['res.partner']._fields):
                billing_child_fields['fe_regimen_fiscal'] = '49'

            # --- Parsear lista de VATs genéricos (ej: XAXX010101000 en MX) ---
            # Defaults por país cuando el campo está vacío
            _GENERIC_VATS_DEFAULTS = {
                'MX': 'XAXX010101000,XEXX010101000',  # Público en general / Extranjeros
            }
            _generic_vats_raw = (
                config.mercadolibre_generic_vats
                if 'mercadolibre_generic_vats' in config._fields and config.mercadolibre_generic_vats
                else ''
            )
            if not _generic_vats_raw and company and company.country_id:
                _generic_vats_raw = _GENERIC_VATS_DEFAULTS.get(company.country_id.code, '')
            _generic_vats = [v.strip().upper() for v in _generic_vats_raw.split(',') if v.strip()]

            # --- Buscar contacto principal (padre) por meli_buyer_id ---
            partner_invoice_id = None
            partner_invoice_meli_order_id = str(order_json['pack_id'] or order_json['id'])
            # Buyer['id'] llega como ENTERO del JSON de Meli, pero meli_buyer_id es Char y se
            # guarda como string. Hay que castear a str() o el search (varchar = int) no matchea
            # → no encuentra el partner existente → intenta crear → choca la constraint única.
            _buyer_id_str = str(buyer_fields['buyer_id'])
            # NOTA: usamos with_user(1) (SUPERUSER) en las búsquedas de partner para bypasear
            # overrides de search() en módulos de terceros (ej: exe_restriction_user_16) que
            # filtran por user_id del cron y bloquean la visibilidad de partners sin vendedor.
            # sudo() NO es suficiente: solo bypasea ir.rules, pero NO los overrides de search()
            # que usan has_group() sobre self.env.user (que sigue siendo uid=29 con sudo=True).
            # with_user(1) cambia uid→1, haciendo que has_group() devuelva False y el override
            # no aplique. El cron no requiere ir.rules propias para buscar sus propios partners.
            respartner_su = respartner_obj.with_user(1)
            partner_id = respartner_su.search([('meli_buyer_id', '=', _buyer_id_str)] + company_only_domain, limit=1)
            if not partner_id:
                partner_id = respartner_su.search([('meli_buyer_id', '=', _buyer_id_str)] + company_none_domain, limit=1)

            # Fallback: buscar por VAT si no se encontró por meli_buyer_id
            # (no buscar por VATs genéricos — matchearían miles de contactos)
            _fallback_vat = buyer_fields.get('billing_info_doc_number', '')
            _is_generic_vat = _generic_vats and _fallback_vat and _fallback_vat.strip().upper() in _generic_vats
            if (search_partner_vat_match and (not partner_id and _fallback_vat and not _is_generic_vat)):
                partner_id = respartner_su.search([('vat', '=', _fallback_vat)] + company_only_domain, limit=1)
                if partner_id:
                    partner_id.meli_buyer_id = buyer_fields['buyer_id']
                else:
                    partner_id = respartner_su.search([('vat', '=', _fallback_vat)] + company_none_domain, limit=1)

            # --- Crear contacto principal si no existe (solo datos de identidad MeLi) ---
            if not partner_id:
                try:
                    if config.mercadolibre_cron_get_orders_shipment_client:
                        # savepoint: si el INSERT choca la constraint única
                        # (meli_buyer_id, active, company_id), se revierte SOLO este create
                        # y la transacción del batch sigue sana (no se abortan las demás órdenes).
                        with self.env.cr.savepoint():
                            # [#caso-K17] el contacto nace con el telefono en phone Y mobile
                            partner_id = respartner_obj.create(dict(meli_buyer_fields, **self._meli_phone_mobile_vals(meli_buyer_fields.get('phone'))))
                            _mx_cfdi_new_partner_ids.add(partner_id.id)
                            partner_id.flush_recordset()  # forzar el INSERT dentro del savepoint
                        _logger.info("Contacto principal creado: %s (meli_buyer_id: %s)", partner_id.name, buyer_fields['buyer_id'])
                except Exception as e:
                    _logger.info("orders_update_order > Error creando Partner: " + str(e))
                    _logger.error(e, exc_info=True)
                    # Self-heal (red de seguridad): el create chocó la constraint → el partner
                    # YA existe. Se reusa con with_user(1) + active_test=False para bypasear
                    # tanto ir.rules como overrides de search() de módulos de terceros.
                    partner_id = respartner_su.with_context(active_test=False).search(
                        [('meli_buyer_id', '=', _buyer_id_str)], limit=1)
                    if partner_id:
                        _logger.info("orders_update_order > Partner existente reusado (su) tras colisión meli_buyer_id=%s: %s",
                                     buyer_fields['buyer_id'], partner_id.name)
                    else:
                        _logger.warning("orders_update_order > colisión meli_buyer_id=%s pero el partner no aparece ni con su (revisar)",
                                        buyer_fields['buyer_id'])
            elif ("meli_update_forbidden" in partner_id._fields and not partner_id.meli_update_forbidden):
                # Actualizar contacto principal: solo campos de identidad, NO nombre ni datos fiscales
                parent_update = {}
                _meli_addr = self._meli_partner_address_vals(Receiver, Buyer)  # una sola fuente
                if not partner_id.country_id and _meli_addr.get('country_id'):
                    parent_update['country_id'] = _meli_addr['country_id']
                if not partner_id.state_id and _meli_addr.get('state_id'):
                    parent_update['state_id'] = _meli_addr['state_id']
                if (not partner_id.street or partner_id.street == "no street") and _meli_addr.get('street'):
                    parent_update['street'] = _meli_addr['street']
                if (not partner_id.city or partner_id.city == "") and _meli_addr.get('city'):
                    parent_update['city'] = _meli_addr['city']
                if not partner_id.phone and 'phone' in meli_buyer_fields and meli_buyer_fields['phone']:
                    parent_update['phone'] = meli_buyer_fields['phone']
                # [#caso-K17] mobile vacio: toma el telefono que manda ML (no pisa uno cargado a mano)
                if 'mobile' in partner_id._fields and not partner_id.mobile and meli_buyer_fields.get('phone'):
                    parent_update['mobile'] = meli_buyer_fields['phone']
                if partner_id.email and (partner_id.email == buyer_fields.get("email", "") or "mercadolibre.com" in str(partner_id.email)):
                    parent_update['email'] = ''

                if parent_update:
                    _logger.info("Actualizando contacto principal (sin datos fiscales): %s", str(parent_update))
                    try:
                        partner_id.write(parent_update)
                        MeliCommit(self)
                    except builtins.Exception as e:
                        _logger.info("orders_update_order > Error actualizando Partner: " + str(e))
                        _logger.error(e, exc_info=True)
                        if order:
                            meli_message_post(order, "Error actualizando Partner: " + str(e), config=config)

            # --- Buscar/crear contacto de facturación (entidad fiscal) ---
            # Modo 3: contacto independiente (sin parent_id), un CUIT = un contacto.
            # Varios buyers pueden compartir la misma entidad fiscal.
            #
            # Excepción: VATs genéricos (ej: XAXX010101000 en MX) se asignan
            # al buyer directamente — no generan entidad fiscal independiente.
            _logger.debug("Billing fields: vat=%s keys=%s billing_info_keys=%s",
                         billing_child_fields.get('vat', 'NO_VAT'),
                         list(billing_child_fields.keys()),
                         list(Buyer.get('billing_info', {}).keys()) if Buyer else 'NO_BUYER')

            # --- Deduplicación: si el nombre de facturación es igual al del buyer
            # (difieren solo en mayúsculas/acentos), poner los datos fiscales
            # directamente en el contacto principal y evitar crear un hijo duplicado.
            _skip_billing_child = False
            if partner_id and billing_child_fields.get('vat'):
                _skip_same_name = (
                    'mercadolibre_skip_same_name_billing_contact' in config._fields
                    and config.mercadolibre_skip_same_name_billing_contact
                )
                # ESTRATEGIA B: forzar los datos fiscales al contacto principal SIEMPRE
                # (aunque el nickname del buyer difiera de la razón social). El dato de
                # facturación (razón social + DOC) es el autoritativo y va al principal,
                # corrigiendo el nombre al legal. Opt-in por cuenta (B2B/multi-CUIT: False).
                _force_on_main = (
                    'mercadolibre_billing_force_on_main' in config._fields
                    and config.mercadolibre_billing_force_on_main
                )
                if _skip_same_name or _force_on_main:
                    import unicodedata, re as _re
                    def _norm(s):
                        s = (s or '').lower().strip()
                        s = unicodedata.normalize('NFD', s)
                        s = ''.join(c for c in s if unicodedata.category(c) != 'Mn')
                        return _re.sub(r'\s+', ' ', s)
                    _buyer_norm = _norm(partner_id.name)
                    _billing_norm = _norm(billing_full_name)
                    _fiscal_on_main = bool(_billing_norm and (_force_on_main or (_buyer_norm and _buyer_norm == _billing_norm)))
                    if _fiscal_on_main:
                        # 26.632: sólo si el principal no tiene documento (y no facturó) o es el
                        # MISMO. Si no, Modo 3: contacto fiscal propio, y el principal no se reescribe
                        # (sus facturas emitidas siguen mostrando el receptor que recibió ARCA).
                        _main_doc = partner_id.vat
                        _target, _why = _meli_fiscal_on_main_decision(
                            _main_doc, billing_child_fields.get('vat'),
                            (not _meli_doc_key(_main_doc)) and self._meli_partner_has_posted_invoices(partner_id),
                            _generic_vats)
                        if _target != 'main':
                            _fiscal_on_main = False
                            _logger.info(
                                "BILLING_ON_MAIN: principal id:%s NO se reescribe (%s) — contacto fiscal Modo 3.",
                                partner_id.id, _why)
                    if _fiscal_on_main:
                        _logger.info(
                            "BILLING_DEDUP: nombre buyer '%s' == billing '%s' — "
                            "datos fiscales al contacto principal, sin crear hijo.",
                            partner_id.name, billing_full_name
                        )
                        _skip_billing_child = True
                        # Actualizar nombre del buyer al nombre legal (title-cased)
                        if partner_id.name != billing_full_name:
                            try:
                                partner_id.write({'name': billing_full_name})
                            except Exception as _e:
                                _logger.warning("BILLING_DEDUP: no se pudo actualizar nombre del buyer: %s", _e)
                        # Poner datos fiscales directamente en el contacto principal
                        _FISCAL_PROTECTED_DEDUP = {
                            'l10n_ar_afip_responsibility_type_id',
                            'l10n_latam_identification_type_id',
                            'afip_responsability_type_id',
                            'property_account_position_id',
                            'partner_document_type_id',
                            'vat',
                        }
                        _fiscal_update = {}
                        for k, v in billing_child_fields.items():
                            if k in ('name', 'type', 'meli_buyer_id', 'meli_order_id', 'meli_buyer_partner_id'):
                                continue
                            if (k in _FISCAL_PROTECTED_DEDUP
                                    and k not in _ml_explicit_fiscal_fields
                                    and k in partner_id._fields
                                    and partner_id[k]):
                                continue
                            _fiscal_update[k] = v
                        _fiscal_update = _meli_partner_vals_changed(partner_id, _fiscal_update)
                        if _fiscal_update:
                            try:
                                partner_id.write(_fiscal_update)
                            except Exception as _e:
                                _logger.warning("BILLING_DEDUP: no se pudo escribir datos fiscales en buyer: %s", _e)
                        partner_invoice_id = partner_id

            if not _skip_billing_child and partner_id and billing_child_fields.get('vat'):
                billing_vat = billing_child_fields['vat']

                # VAT genérico: asignar al buyer, no crear entidad fiscal
                if _generic_vats and billing_vat.strip().upper() in _generic_vats:
                    _logger.info(
                        "VAT genérico detectado: %s — se asigna al buyer %s, "
                        "sin crear entidad fiscal independiente",
                        billing_vat, partner_id.name,
                    )
                    if not partner_id.vat:
                        try:
                            partner_id.write({'vat': billing_vat})
                        except Exception as e:
                            _logger.warning("Error asignando VAT genérico al buyer: %s", e)
                    partner_invoice_id = None
                    billing_vat = None  # Impedir que el bloque posterior cree entidad fiscal

                # 1) Buscar entidad fiscal por VAT global (un CUIT = un contacto fiscal)
                if billing_vat:
                    partner_invoice_id = respartner_obj.search([
                        ('vat', '=', billing_vat),
                        ('type', '=', 'invoice'),
                        ('company_id', 'in', [company.id, False] if company else [False]),
                    ], limit=1)

                # 2) Fallback legacy: buscar por parent_id + VAT (contactos existentes pre-Modo 3)
                if billing_vat and not partner_invoice_id:
                    partner_invoice_id = respartner_obj.search([
                        ('parent_id', '=', partner_id.id),
                        ('type', '=', 'invoice'),
                        ('vat', '=', billing_vat),
                    ], limit=1)

                # 3) Fallback legacy: buscar por meli_order_id + parent_id
                if billing_vat and not partner_invoice_id:
                    partner_invoice_id = respartner_obj.search([
                        ('meli_order_id', '=', partner_invoice_meli_order_id),
                        ('parent_id', '=', partner_id.id),
                        ('type', '=', 'invoice'),
                    ], limit=1)

                if billing_vat and partner_invoice_id:
                    # Actualizar contacto de facturación existente
                    invoice_update = dict(billing_child_fields)
                    invoice_update.pop('name', None)
                    if ("billing_info_business_name" in buyer_fields and buyer_fields["billing_info_business_name"]):
                        invoice_update['name'] = buyer_fields["billing_info_business_name"]
                    # Vincular al buyer actual si no tiene vínculo
                    if 'meli_buyer_partner_id' in partner_invoice_id._fields and not partner_invoice_id.meli_buyer_partner_id:
                        invoice_update['meli_buyer_partner_id'] = partner_id.id

                    # PROTECCIÓN: no sobreescribir campos fiscales que ya tienen
                    # valor en el contacto existente si ML no los envió explícitamente
                    # en esta corrida (evita que el default CF borre datos fiscales
                    # configurados manualmente por el operador).
                    _FISCAL_PROTECTED = {
                        'l10n_ar_afip_responsibility_type_id',
                        'l10n_latam_identification_type_id',
                        'afip_responsability_type_id',
                        'property_account_position_id',
                        'partner_document_type_id',
                        'vat',
                    }
                    _protected_skipped = []
                    for _fp in _FISCAL_PROTECTED:
                        if (_fp in invoice_update
                                and _fp not in _ml_explicit_fiscal_fields
                                and _fp in partner_invoice_id._fields
                                and partner_invoice_id[_fp]):
                            _protected_skipped.append(_fp)
                            del invoice_update[_fp]
                    if _protected_skipped:
                        _logger.debug(
                            "FISCAL_PROTECT: contacto id:%s ya tiene valores para %s "
                            "— no sobreescritos (ML no envió datos explícitos en esta corrida)",
                            partner_invoice_id.id, _protected_skipped)

                    # RESCUE: Si este update no trae l10n_latam_identification_type_id (porque
                    # ML no envió el doc_type en esta orden) Y el contacto existente lo tiene vacío
                    # ("SIN REGISTROS"), intentar inferirlo del VAT para no dejar el campo vacío.
                    _id_type_field = None
                    if 'l10n_latam_identification_type_id' in partner_invoice_id._fields:
                        _id_type_field = 'l10n_latam_identification_type_id'
                    elif 'partner_document_type_id' in partner_invoice_id._fields:
                        _id_type_field = 'partner_document_type_id'
                    if (_id_type_field
                            and _id_type_field not in invoice_update
                            and not partner_invoice_id[_id_type_field]
                            and billing_vat):
                        _vat_digits = ''.join(c for c in billing_vat if c.isdigit())
                        _country_code = (partner_invoice_id.country_id.code
                                         or (company and company.country_id.code)
                                         or '')
                        _inferred_type = None
                        if _country_code == 'AR':
                            if len(_vat_digits) == 11:
                                _inferred_type = self.env['l10n_latam.identification.type'].search(
                                    [('l10n_ar_afip_code', '=', '80')], limit=1
                                ) if 'l10n_ar_afip_code' in self.env['l10n_latam.identification.type']._fields else \
                                self.env['l10n_latam.identification.type'].search(
                                    [('name', 'in', ['CUIT', 'Clave Única de Identificación Tributaria'])], limit=1
                                )
                            elif len(_vat_digits) in (7, 8):
                                _inferred_type = self.env['l10n_latam.identification.type'].search(
                                    [('l10n_ar_afip_code', '=', '96')], limit=1
                                ) if 'l10n_ar_afip_code' in self.env['l10n_latam.identification.type']._fields else \
                                self.env['l10n_latam.identification.type'].search(
                                    [('name', 'in', ['DNI', 'Documento Nacional de Identidad'])], limit=1
                                )
                        if _inferred_type:
                            invoice_update[_id_type_field] = _inferred_type.id
                            _logger.info(
                                "SIN REGISTROS rescue: tipo de doc inferido '%s' (AFIP code=%s) "
                                "desde VAT %s para contacto id:%s '%s'",
                                _inferred_type.name,
                                getattr(_inferred_type, 'l10n_ar_afip_code', '?'),
                                billing_vat, partner_invoice_id.id, partner_invoice_id.display_name
                            )
                        else:
                            _logger.warning(
                                "SIN REGISTROS: no se pudo inferir tipo de documento para VAT %s "
                                "(país: %s, dígitos: %d) en contacto id:%s",
                                billing_vat, _country_code, len(_vat_digits), partner_invoice_id.id
                            )

                    # Sólo lo que CAMBIA (ver _meli_partner_vals_changed): un write sin cambios
                    # igual bloquea la fila del contacto y choca con otros imports concurrentes.
                    invoice_update = _meli_partner_vals_changed(partner_invoice_id, invoice_update)
                    if invoice_update:
                        _logger.info("Actualizando contacto facturación id:%s vat:%s campos:%s",
                                     partner_invoice_id.id, invoice_update.get('vat', '-'), list(invoice_update.keys()))
                        try:
                            partner_invoice_id.write(invoice_update)
                        except ValidationError as ve:
                            bad_vat = invoice_update.pop("vat", None)
                            if bad_vat:
                                try:
                                    partner_invoice_id.write(invoice_update)
                                except Exception as e2:
                                    _logger.error("Error actualizando contacto facturación (sin VAT): %s", str(e2))
                        except Exception as e:
                            _logger.error("Error actualizando contacto de facturación: %s", str(e))
                            _logger.error(e, exc_info=True)
                elif billing_vat:
                    # Crear nueva entidad fiscal (sin parent_id — contacto independiente)
                    try:
                        if config.mercadolibre_cron_get_orders_shipment_client:
                            billing_child_fields.update({
                                'type': 'invoice',
                                'meli_buyer_partner_id': partner_id.id,
                                'meli_buyer_id': None,
                                'meli_order_id': partner_invoice_meli_order_id,
                            })
                            if company and company.id:
                                billing_child_fields['company_id'] = company.id
                            partner_invoice_id = respartner_obj.create(billing_child_fields)
                            _mx_cfdi_new_partner_ids.add(partner_invoice_id.id)
                            _logger.info("Entidad fiscal creada: %s (VAT: %s) vinculada a buyer: %s",
                                         partner_invoice_id.name, billing_vat, partner_id.name)
                    except ValidationError as ve:
                        bad_vat = billing_child_fields.pop("vat", None)
                        if bad_vat:
                            try:
                                partner_invoice_id = respartner_obj.create(billing_child_fields)
                                _mx_cfdi_new_partner_ids.add(partner_invoice_id.id)
                            except Exception as e2:
                                _logger.error("Error creando entidad fiscal (sin VAT): %s", str(e2))
                    except Exception as e:
                        _logger.info("orders_update_order > Error creando entidad fiscal: " + str(e))
                        _logger.error(e, exc_info=True)

            # Verificación post-update: confirmar que vat y tipo de documento se guardaron
            if partner_invoice_id and partner_invoice_id != partner_id:
                partner_invoice_id.invalidate_recordset()
                _saved_vat = partner_invoice_id.vat
                _saved_doc_type = None
                _doc_type_field = None
                _saved_afip_resp = None
                if 'partner_document_type_id' in partner_invoice_id._fields:
                    _saved_doc_type = partner_invoice_id.partner_document_type_id
                    _doc_type_field = 'partner_document_type_id'
                elif 'l10n_latam_identification_type_id' in partner_invoice_id._fields:
                    _saved_doc_type = partner_invoice_id.l10n_latam_identification_type_id
                    _doc_type_field = 'l10n_latam_identification_type_id'
                if 'l10n_ar_afip_responsibility_type_id' in partner_invoice_id._fields:
                    _saved_afip_resp = partner_invoice_id.l10n_ar_afip_responsibility_type_id
                if not _saved_vat or not _saved_doc_type:
                    _logger.warning("POST-CHECK contacto facturación id:%s - vat:%s %s:%s afip_resp:%s - DATOS FISCALES INCOMPLETOS",
                                    partner_invoice_id.id,
                                    _saved_vat or 'FALTA',
                                    _doc_type_field or 'doc_type_field',
                                    (_saved_doc_type.name if _saved_doc_type else 'FALTA'),
                                    (_saved_afip_resp.name if _saved_afip_resp else 'FALTA'))
                else:
                    _logger.info("POST-CHECK contacto facturación id:%s - vat:%s %s:%s afip_resp:%s - OK",
                                 partner_invoice_id.id, _saved_vat,
                                 _doc_type_field, _saved_doc_type.name,
                                 (_saved_afip_resp.name if _saved_afip_resp else 'NO_FIELD'))

            # Safety net SQL: forzar datos fiscales en columnas del billing child
            # vía SQL directo. El override de _commercial_sync_from_company en
            # res_partner.py es el fix de raíz, pero este SQL actúa como red de
            # seguridad para asegurar que los valores persistan tras cr.commit().
            # NOTA: solo se escribe al CHILD, no al parent. Cada billing child
            # tiene datos fiscales propios (un mismo buyer puede facturar con
            # diferentes entidades fiscales por compra).
            if partner_invoice_id and partner_invoice_id != partner_id:
                _fix_fields = []
                _fix_vals = []
                if 'partner_document_type_id' in partner_invoice_id._fields and partner_invoice_id.partner_document_type_id:
                    _fix_fields.append("partner_document_type_id = %s")
                    _fix_vals.append(partner_invoice_id.partner_document_type_id.id)
                elif 'l10n_latam_identification_type_id' in partner_invoice_id._fields and partner_invoice_id.l10n_latam_identification_type_id:
                    _fix_fields.append("l10n_latam_identification_type_id = %s")
                    _fix_vals.append(partner_invoice_id.l10n_latam_identification_type_id.id)
                if partner_invoice_id.vat:
                    _fix_fields.append("vat = %s")
                    _fix_vals.append(partner_invoice_id.vat)
                if 'l10n_ar_afip_responsibility_type_id' in partner_invoice_id._fields and partner_invoice_id.l10n_ar_afip_responsibility_type_id:
                    _fix_fields.append("l10n_ar_afip_responsibility_type_id = %s")
                    _fix_vals.append(partner_invoice_id.l10n_ar_afip_responsibility_type_id.id)
                if _fix_fields and _meli_partner_fiscal_sql_fix(self.env.cr, partner_invoice_id.id, _fix_fields, _fix_vals):
                    _logger.debug("COMMERCIAL_FIELDS_FIX SQL: datos fiscales en billing child id:%s (%s)",
                                 partner_invoice_id.id, ", ".join(_fix_fields))

            # Modo 3: detectar VAT duplicado en buyer y limpiar / avisar
            if partner_invoice_id and partner_invoice_id != partner_id and partner_id.vat:
                billing_vat = partner_invoice_id.vat
                if billing_vat and partner_id.vat == billing_vat:
                    # El buyer tiene el mismo VAT que la entidad fiscal.
                    # En Modo 3 el VAT solo debe estar en la entidad fiscal.
                    # Buscar si hay otros contactos (excluyendo la entidad fiscal
                    # y el buyer) con el mismo VAT que podrían fusionarse.
                    _dup_contacts = respartner_obj.search([
                        ('vat', '=', billing_vat),
                        ('id', 'not in', [partner_invoice_id.id, partner_id.id]),
                    ])

                    if _dup_contacts:
                        _dup_names = ", ".join(["%s (id:%s, type:%s)" % (c.name, c.id, c.type) for c in _dup_contacts[:5]])
                        _logger.warning(
                            "MELI_DUPLICATE_VAT: VAT %s existe en buyer id:%s y en %d contacto(s) adicional(es): %s. "
                            "Considerar fusionar con entidad fiscal id:%s",
                            billing_vat, partner_id.id, len(_dup_contacts), _dup_names, partner_invoice_id.id)
                        if order:
                            order.message_post(
                                body=(
                                    "Contacto fiscal duplicado detectado: VAT %s existe en %d contacto(s) "
                                    "además de la entidad fiscal [%s] (id:%s). "
                                    "Contactos duplicados: %s. "
                                    "Considerar fusionar desde Contactos > Acción > Fusionar contactos."
                                ) % (billing_vat, len(_dup_contacts),
                                     partner_invoice_id.name, partner_invoice_id.id, _dup_names),
                                message_type=order_message_type)

                    # Limpiar VAT del buyer para evitar la advertencia de NIF duplicado.
                    # El VAT pertenece a la entidad fiscal, no al buyer.
                    # PERO: no limpiar si hay hijos sin VAT propio, porque
                    # _commercial_sync_to_children propagaría vat=False y
                    # constraints como kc_l10n_uy.check_vat lo impedirían.
                    _children_without_vat = respartner_obj.search_count([
                        ('parent_id', '=', partner_id.id),
                        ('id', '!=', partner_invoice_id.id),
                        ('vat', 'in', [False, '']),
                    ])
                    if _children_without_vat:
                        _logger.info(
                            "MELI_DUPLICATE_VAT: NO se limpia VAT %s del buyer id:%s porque tiene %d hijo(s) sin VAT propio "
                            "(limpiar causaría error en constraints de terceros)",
                            billing_vat, partner_id.id, _children_without_vat)
                    else:
                        try:
                            with self.env.cr.savepoint():
                                partner_id.write({'vat': False})
                            _logger.info("MELI_DUPLICATE_VAT: limpiado VAT %s del buyer id:%s (ahora solo en entidad fiscal id:%s)",
                                         billing_vat, partner_id.id, partner_invoice_id.id)
                        except Exception as e:
                            _logger.warning("MELI_DUPLICATE_VAT: no se pudo limpiar VAT del buyer id:%s: %s",
                                            partner_id.id, str(e))

            # ML no trajo el documento esta vez. Rige el que ya tenia ESTA orden; si no lo tenia guardado
            # (version anterior), el receptor que la sincronizacion le puso a su venta.
            if order and not partner_invoice_id and not str(_order_doc or '').strip():
                partner_invoice_id = (order._meli_billing_contact(main=partner_id, company=company)
                                      or (sorder or order.sale_order or saleorder_obj)._meli_sync_receiver())

            # Si no hay VAT en billing_info, usar contacto principal para facturación
            if not partner_invoice_id:
                partner_invoice_id = partner_id
                # #caso-K52: sin documento ⇒ AR: Consumidor Final + Sigd (si no tiene datos fiscales)
                if partner_invoice_id:
                    self._meli_ar_default_consumidor_final(partner_invoice_id, company)

            # fe_habilitada va al contacto que se usa para facturación
            if partner_invoice_id:
                if ("fe_habilitada" in self.env['res.partner']._fields):
                    try:
                        if not partner_invoice_id.fe_habilitada:
                            partner_invoice_id.write({"fe_habilitada": True})
                    except:
                        _logger.error("No se pudo habilitar la Facturacion Electronica para este usuario")

            if order and buyer_id:
                return_id = order.write({'buyer': buyer_id.id})
        else:
            _logger.error("Buyer not fetched!")

        if (not partner_id):
            if config.mercadolibre_cron_get_orders_shipment_client:
                _logger.error("No partner founded or created for ML Order" )
                return {'error': 'No partner founded or created for ML Order' }

        original_contact_partner_id = partner_id
        if original_contact_partner_id:
            #fix Just, fijar la lista de precio predeterminada de cada cliente
            try:
                # [#caso-K58] sin cambio no se escribe: el write igual toca la fila del contacto en cada import
                _meli_pl = (config and config.mercadolibre_pricelist) or self.env['product.pricelist']
                if original_contact_partner_id.property_product_pricelist != _meli_pl:
                    with self.env.cr.savepoint():
                        original_contact_partner_id.property_product_pricelist = _meli_pl
            except Exception as e:
                _logger.warning('Could not set pricelist on partner %s (id:%s): %s',
                                original_contact_partner_id.name, original_contact_partner_id.id, e)


        if (original_contact_partner_id):
            # [#caso-K03] si la entrega del pedido se fijo a mano no se busca / crea / actualiza el contacto de ML
            _meli_k03_ship_locked = bool(sorder and sorder.id and sorder._meli_address_locked('partner_shipping_id'))
            if config.mercadolibre_cron_get_orders_shipment_client and not _meli_k03_ship_locked:
                partner_shipping_id = self.env["mercadolibre.shipment"].partner_delivery_id( partner_id=original_contact_partner_id,
                                                                                            Receiver=Receiver,
                                                                                            config=config)

        #process base order fields
        #asignar datos de invoicing predeterminado....(mexico)
        mercadolibre_contact_partner_id = ("mercadolibre_contact_partner" in config._fields and config.mercadolibre_contact_partner)
        if (mercadolibre_contact_partner_id and not mercadolibre_contact_partner_id.meli_update_forbidden):
            # 26.665: escribir sólo si cambia (el write redundante choca con pedidos concurrentes: could not serialize access)
            mercadolibre_contact_partner_id.meli_update_forbidden = True

        mercadolibre_invoice_partner_id = ("mercadolibre_invoice_partner" in config._fields and config.mercadolibre_invoice_partner)
        if (mercadolibre_invoice_partner_id and not mercadolibre_invoice_partner_id.meli_update_forbidden):
            # 26.665: escribir sólo si cambia (el write redundante choca con pedidos concurrentes: could not serialize access)
            mercadolibre_invoice_partner_id.meli_update_forbidden = True

        mercadolibre_shipping_partner_id = ("mercadolibre_shipping_partner" in config._fields and config.mercadolibre_shipping_partner)
        if (mercadolibre_shipping_partner_id and not mercadolibre_shipping_partner_id.meli_update_forbidden):
            # 26.665: escribir sólo si cambia (el write redundante choca con pedidos concurrentes: could not serialize access)
            mercadolibre_shipping_partner_id.meli_update_forbidden = True

        partner_id =  mercadolibre_contact_partner_id or partner_id
        # 26.444: MLM con RFC propio del comprador => su contacto fiscal, no el predeterminado
        _mx_buyer_invoice_partner = partner_invoice_id
        partner_invoice_id, _mx_invoice_by_rfc = self._meli_mx_invoice_partner(
            mercadolibre_invoice_partner_id, partner_invoice_id, config=config, company=company,
            site_id=order_json.get('site_id'), sorder=sorder, billing_info=_mx_cfdi_billing_info)
        partner_shipping_id = mercadolibre_shipping_partner_id or partner_shipping_id

        # Unificar los 3 contactos cuando todos comparten el mismo nombre (modo Brasil)
        _merge_flag = ('mercadolibre_merge_same_name_contacts' in config._fields
                       and config.mercadolibre_merge_same_name_contacts)
        if _merge_flag and partner_id and not (sorder and sorder.id):
            import unicodedata as _ud_m, re as _re_m
            def _norm_m(s):
                s = (s or '').lower().strip()
                s = _ud_m.normalize('NFD', s)
                s = ''.join(c for c in s if _ud_m.category(c) != 'Mn')
                return _re_m.sub(r'\s+', ' ', s)
            _pnorm = _norm_m(partner_id.name)
            _inv_diff = partner_invoice_id and partner_invoice_id.id != partner_id.id
            _shp_diff = partner_shipping_id and partner_shipping_id.id != partner_id.id
            _all_names_match = True
            if _inv_diff and _norm_m(partner_invoice_id.name) != _pnorm:
                _all_names_match = False
            if _shp_diff and _norm_m(partner_shipping_id.name) != _pnorm:
                _all_names_match = False
            if _all_names_match and (_inv_diff or _shp_diff):
                _logger.info("merge_same_name_contacts: unificando contactos para '%s'", partner_id.name)
                if _inv_diff:
                    # Before reassigning, copy fiscal fields from billing child
                    # to parent — otherwise the parent stays without the DNI /
                    # Consumidor Final / vat that the billing child had, and
                    # AFIP rejects the invoice for missing fiscal data.
                    _fiscal_fields_to_copy = {}
                    _src = partner_invoice_id  # the billing child being merged away
                    # ALWAYS copy doc type and AFIP responsibility from the
                    # billing child — it has the correct values straight from
                    # ML's billing_info. The parent may have defaults (e.g.
                    # "IVA" instead of "DNI") or stale values from Odoo's
                    # _commercial_sync which propagates `vat` but NOT
                    # `l10n_latam_identification_type_id`.
                    if _src.vat:
                        _fiscal_fields_to_copy['vat'] = _src.vat
                    if ('l10n_latam_identification_type_id' in _src._fields
                            and _src.l10n_latam_identification_type_id):
                        _fiscal_fields_to_copy['l10n_latam_identification_type_id'] = _src.l10n_latam_identification_type_id.id
                    if ('l10n_ar_afip_responsibility_type_id' in _src._fields
                            and _src.l10n_ar_afip_responsibility_type_id):
                        _fiscal_fields_to_copy['l10n_ar_afip_responsibility_type_id'] = _src.l10n_ar_afip_responsibility_type_id.id
                    if ('property_account_position_id' in _src._fields
                            and _src.property_account_position_id
                            and not partner_id.property_account_position_id):
                        _fiscal_fields_to_copy['property_account_position_id'] = _src.property_account_position_id.id
                    if _fiscal_fields_to_copy:
                        try:
                            # Write identification type FIRST, then VAT in a
                            # separate call. Odoo's l10n_ar VAT constraint
                            # validates the number against the CURRENT doc type
                            # on the record — if we write both in one call, the
                            # constraint may fire before the type changes from
                            # CUIT (default) to DNI, rejecting a valid DNI
                            # number with "el número CUIT no es válido".
                            _type_fields = {}
                            _vat_fields = {}
                            for k, v in _fiscal_fields_to_copy.items():
                                if k == 'vat':
                                    _vat_fields[k] = v
                                else:
                                    _type_fields[k] = v
                            if _type_fields:
                                partner_id.sudo().write(_type_fields)
                            if _vat_fields:
                                partner_id.sudo().write(_vat_fields)
                            _logger.info(
                                "merge_same_name_contacts: copied fiscal fields from billing child id:%s to parent id:%s: %s",
                                _src.id, partner_id.id, list(_fiscal_fields_to_copy.keys()),
                            )
                        except Exception as _merge_err:
                            _logger.warning(
                                "merge_same_name_contacts: could not copy fiscal fields from id:%s to id:%s: %s",
                                _src.id, partner_id.id, _merge_err,
                            )
                    partner_invoice_id = partner_id
                if _shp_diff:
                    partner_shipping_id = partner_id

        # MLM: regimen fiscal / uso de CFDI informados por ML -> contacto fiscal (sin pisar lo cargado a mano)
        _mx_cfdi_partner = partner_invoice_id or partner_id
        # 26.444: si la factura quedo en el predeterminado (bloqueado), el dato de ML va igual al
        # contacto fiscal del COMPRADOR (antes se intentaba sobre el predeterminado y era no-op).
        if (mercadolibre_invoice_partner_id and _mx_cfdi_partner == mercadolibre_invoice_partner_id
                and _mx_buyer_invoice_partner and _mx_buyer_invoice_partner != mercadolibre_invoice_partner_id):
            _mx_cfdi_partner = _mx_buyer_invoice_partner
        if _mx_cfdi_billing_info and _mx_cfdi_partner:
            self._meli_mx_apply_cfdi(_mx_cfdi_partner, _mx_cfdi_billing_info,
                                     is_new=(_mx_cfdi_partner.id in _mx_cfdi_new_partner_ids),
                                     config=config)

        meli_order_fields = self.prepare_sale_order_vals( order_json=order_json, meli=meli, config=config, sale_order=sorder )
        meli_order_fields.update({'pricelist_id': plistid.id })

        # MLM: el uso de CFDI es por operacion -> en la venta (l10n_mx_edi_sale, 17+), que lo pasa a la factura
        _mx_usage = _mx_cfdi_billing_info and _meli_mx_cfdi_codes(_mx_cfdi_billing_info)[1]
        if _mx_usage and _MELI_MX_USAGE_FIELD in saleorder_obj._fields:
            _mx_so = (sorder and sorder.id and sorder) or None
            _mx_so_usage = _meli_mx_cfdi_order_usage(
                _mx_usage, self._meli_mx_selection_codes('sale.order', _MELI_MX_USAGE_FIELD),
                not _mx_so, _mx_so and _mx_so[_MELI_MX_USAGE_FIELD],
                bool(_mx_so and 'invoice_ids' in _mx_so._fields and _mx_so.invoice_ids))
            if _mx_so_usage:
                meli_order_fields[_MELI_MX_USAGE_FIELD] = _mx_so_usage
        # 26.444 guarda: factura a RFC generico (XAXX) => uso S01, nunca G03/G01 (CFDI40161)
        _mx_inv_eff = partner_invoice_id
        if (sorder and sorder.id and sorder.partner_invoice_id and sorder.partner_invoice_id != partner_invoice_id
                and sorder._meli_address_locked('partner_invoice_id')):
            _mx_inv_eff = sorder.partner_invoice_id
        meli_order_fields.update(self._meli_mx_public_usage_vals(
            _mx_inv_eff, config=config, company=company, sorder=sorder, site_id=order_json.get('site_id')))

        # [26.671, un cliente] opción «Usar el contacto fiscal como cliente del pedido» (apagada por defecto)
        partner_id, partner_shipping_id = self._meli_order_customer(
            config, partner_id, partner_invoice_id, partner_shipping_id, sorder=sorder,
            contact_default=mercadolibre_contact_partner_id or None,
            invoice_default=mercadolibre_invoice_partner_id or None)

        if partner_id:
            partner_already_set = (sorder and sorder.partner_id and sorder.partner_id.id == partner_id.id)
            if not partner_already_set:
                meli_order_fields.update({'partner_id': (partner_id and partner_id.id)})

        if partner_invoice_id:
            # [#caso-K03] partner_invoice_id se aplica abajo en _meli_merge_ml_addresses (respeta un cambio
            # manual). La posicion fiscal sale de la factura que va a quedar en el pedido.
            _meli_k03_inv_eff = partner_invoice_id
            if (sorder and sorder.id and sorder.partner_invoice_id
                    and sorder.partner_invoice_id != partner_invoice_id
                    and sorder._meli_address_locked('partner_invoice_id')):
                _meli_k03_inv_eff = sorder.partner_invoice_id

            # Blue Orange / CER: set fiscal_position_id from billing partner's property_account_position_id
            # This ensures the sale order has the correct fiscal position for invoice document type selection.
            # Gateado por config: si mercadolibre_set_fiscal_position=False, la venta queda con
            # posición fiscal EN BLANCO (no la fuerza el conector).
            _set_fp = ('mercadolibre_set_fiscal_position' not in config._fields
                       or config.mercadolibre_set_fiscal_position)
            if _set_fp:
                if 'property_account_position_id' in _meli_k03_inv_eff._fields and _meli_k03_inv_eff.property_account_position_id:
                    meli_order_fields['fiscal_position_id'] = _meli_k03_inv_eff.property_account_position_id.id
            else:
                meli_order_fields['fiscal_position_id'] = False

        # [#caso-K03 cliente A] factura / entrega: al crear o si estan vacias; despues solo si nadie las cambio a mano
        ((sorder and sorder.id and sorder) or saleorder_obj)._meli_merge_ml_addresses(
            meli_order_fields, invoice_partner=partner_invoice_id or None,
            shipping_partner=partner_shipping_id or None)

        if ("pack_id" in order_json and order_json["pack_id"]):
            meli_order_fields['name'] = "ML %s" % ( str(order_json["pack_id"]) )
            #meli_order_fields['pack_id'] = order_json["pack_id"]

        if ('account.payment.term' in self.env):
            inmediate_or_not = ('mercadolibre_payment_term' in config._fields and config.mercadolibre_payment_term) or ('mercadolibre_payment_term' in company._fields and company.mercadolibre_payment_term) or None
            if inmediate_or_not:
                meli_order_fields["payment_term_id"] = inmediate_or_not.id

        if ("shipping" in order_json and order_json["shipping"]):
            order_fields['shipping'] = self.pretty_json( id, order_json["shipping"] )
            meli_order_fields['meli_shipping'] = self.pretty_json( id, order_json["shipping"] )

            if ("logistic_type" in order_json["shipping"]):
                order_fields['shipment_logistic_type'] = order_json["shipping"]["logistic_type"]
                meli_order_fields["meli_shipment_logistic_type"] = order_json["shipping"]["logistic_type"]

            if ("cost" in order_json["shipping"]):
                order_fields["shipping_cost"] = float(order_json["shipping"]["cost"])
                meli_order_fields["meli_shipping_cost"] = float(order_json["shipping"]["cost"])

            if ("id" in order_json["shipping"] and order_json["shipping"]["id"]):
                order_fields['shipping_id'] = order_json["shipping"]["id"]
                meli_order_fields['meli_shipping_id'] = order_json["shipping"]["id"]

                # Agregar ID envío o nro seguimiento al nombre de la venta (opcional)
                _include_tracking = (
                    'mercadolibre_so_name_tracking' in config._fields
                    and config.mercadolibre_so_name_tracking
                )
                if _include_tracking:
                    shipping_label = str(order_json["shipping"]["id"])
                    if order and order.shipment and order.shipment.tracking_number:
                        shipping_label = str(order.shipment.tracking_number)
                    current_name = meli_order_fields.get('name', '')
                    if current_name:
                        meli_order_fields['name'] = current_name + " | " + shipping_label

        #create or update order
        if (order and order.id):
            #_logger.info("Updating order: %s" % (order.id))
            order.write( order_fields )
        else:
            #_logger.info(Adding new order: " )
            #_logger.info(order_fields)
            # #caso-K13: si un indice unico (meli_oerp_multiple) rechaza la fila porque otro proceso la
            # acaba de crear, se saltea sin dejar la transaccion abortada para el resto del lote.
            try:
                with self.env.cr.savepoint():
                    order = order_obj.create( (order_fields))
            except Exception as _e:
                if psycopg2_errors and isinstance(_e, psycopg2_errors.UniqueViolation):
                    _msg = 'MELI_IMPORT_PARALLEL: orden %s ya creada por otro proceso (%s)' % (order_json.get('id'), _e)
                    _logger.info(_msg)
                    return {'error': _msg}
                raise

        # #caso-K14-K19: en una orden NUEVA el comprador (mercadolibre.buyers) se crea antes que la orden,
        # así que el `if order and buyer_id` de arriba no la vinculaba: se vincula ahora.
        if order and buyer_id and 'buyer' in order._fields and order.buyer != buyer_id:
            try:
                order.write({'buyer': buyer_id.id})
            except Exception as _e:
                _logger.warning("orders_update_order_json > no se pudo vincular el comprador %s a la orden %s: %s",
                                buyer_id.id, order.id, _e)

        if order:
            order._meli_store_billing(partner_invoice_id, _order_doc)

        # Fetch discount details from ML API to determine seller-funded portion.
        #
        # [caso de un cliente] El PACK entra tambien cuando coupon_amount sigue en 0, y eso es el fix:
        # para una orden miembro de un pack, ML NO manda 'coupon' en el JSON de la orden. El cupon
        # llega como FEE DEL PAGO y se escribe ~600 lineas mas abajo (`if not order.coupon_amount:
        # order.coupon_amount = coupon_fee_amount`). Con el guard viejo, al pasar por aca
        # coupon_amount valia 0, la llamada NO OCURRIA NUNCA, y discount_seller_amount se quedaba
        # en 0 para siempre. Medido en un cliente: de 4.822 ordenes con cupon financiado por el vendedor,
        # las 2.937 que estaban en un pack quedaban en 0 y las 1.771 sueltas no -- corte perfecto,
        # y ninguna de las de pack dejaba UNA SOLA linea en el log: no es que fallara la funcion,
        # es que no se la llamaba.
        #
        # Y tiene que resolverse ACA, no despues: `_set_product_unit_price()` arma el precio de la
        # linea mas abajo pero ANTES de que el bucle de pagos cargue el cupon. Si esto se dejara
        # para el final, el pedido ya salio a precio pleno en esta pasada.
        # [un caso REVERTIDO 24-sep] La guarda ampliada al pack PRODUJO PRECIOS NEGATIVOS en un cliente:
        # discount_seller_amount es el descuento del PACK COMPLETO, y _set_product_unit_price() lo
        # resta del precio unitario de CADA linea (seller_discount / quantity). En un pack con un
        # descuento de 50.170,70 eso deja la linea en negativo. Medido: 46 lineas con price_unit<0,
        # 37 ventas con total<0, contra CERO en los 7 dias previos.
        # Se vuelve a la guarda original. El bug de un caso queda vivo (el descuento del vendedor no se
        # registra en packs) pero eso NO factura de menos: deja la factura a precio pleno. Romper el
        # precio es peor que no aplicar el descuento.
        # Para reabrirlo hace falta PRORRATEAR el descuento del pack entre sus ordenes/lineas, y
        # medir el resultado antes de deployar.
        # 26.229: el cupón puede venir SÓLO en los pagos (payments[].coupon_amount) y no en
        # `coupon.amount` de la orden; en ese caso tampoco se buscaba quién lo paga y la venta se
        # creaba a precio lleno aunque el cupón lo absorbiera el vendedor.
        _payments_coupon = 0.0
        for _p in (order_json.get('payments') or []):
            if isinstance(_p, dict) and (_p.get('status') in (None, 'approved')):
                try:
                    _payments_coupon += float(_p.get('coupon_amount') or 0.0)
                except (TypeError, ValueError):
                    pass
        # 26.318 (#caso-K13 B): la orden miembro de un PACK también busca SU descuento. Antes se salteaba
        # (precaución por el incidente 26.131) y el carrito con cupón del vendedor quedaba a precio lleno,
        # por ARRIBA de lo cobrado. ML informa el descuento POR ORDEN (medido en caso-K13: la suma de
        # /discounts de las órdenes de un carrito = el cupón del carrito; no se repite por orden) y queda
        # en la mercadolibre.orders de cada miembro. Las líneas del pack las arma
        # mercadolibre.shipment, que PRORRATEA el total del pack por el bruto de cada ítem
        # (_meli_pack_seller_discount): nunca se resta el importe del pack entero en una línea.
        # 26.330 (#caso-K13 B, medido en prod 28-oct): en la orden miembro de un pack ML manda `coupon: null`
        # y `payments[].coupon_amount: 0` -- el cupón del carrito sólo aparece en /orders/{id}/discounts.
        # La guarda de arriba nunca entraba y el pack quedaba a precio lleno (51 de 51 en caso-K13). La única
        # señal en la orden es el tag `order_has_discount`: con él, la orden miembro busca su descuento.
        # (Una consulta por orden, la misma que ya hace la venta simple; no cambia la venta simple.)
        _pack_has_discount = bool(order_json.get('pack_id')) and \
            'order_has_discount' in (order_json.get('tags') or [])
        if order and (order.coupon_amount > 0 or _payments_coupon > 0 or _pack_has_discount):
            order._fetch_order_discounts(meli=meli)
            order._meli_apply_seller_coupon_mode(config=config)  # 26.342: 'collected' no resta el descuento
            meli_order_fields['meli_discount_seller_amount'] = order.discount_seller_amount or 0.0

        if (sorder and sorder.id):
            #_logger.info("Updating sale.order: %s" % (sorder.id))
            if (sorder.state in ['sale','done']) or ("locked" in sorder._fields and sorder.locked):
                del meli_order_fields["pricelist_id"]
                # [caso-K11] (19-oct-2026) Una venta confirmada ya no reescribe sus lineas: si se le cambia
                # el descuento del vendedor, el control de importe (meli_amount_to_invoice) deja de
                # coincidir con el precio de sus lineas y la venta queda trabada sin facturar.
                meli_order_fields.pop('meli_discount_seller_amount', None)
            elif meli_order_fields.get("pricelist_id") == sorder.pricelist_id.id:
                # [#caso-K21 cliente F] No reescribir la lista con el MISMO valor: un modulo con
                # @api.depends('order_id.pricelist_id') en el compute de price_unit (cliente F:
                # website_sale_pricelist_rules) recomputa todas las lineas aun asi (SO 6212).
                del meli_order_fields["pricelist_id"]
            #_logger.info(meli_order_fields)
            sorder.meli_fix_team( meli=meli, config=config )
            for k in [k for k in meli_order_fields if k not in sorder._fields]:
                _logger.warning("MELI: sale.order sin campo '%s', se descarta", k)
                del meli_order_fields[k]
            sorder.write( meli_order_fields )
            sorder.meli_fix_team( meli=meli, config=config )
        else:
            #_logger.info(meli_order_fields)
            #user
            if (config.mercadolibre_seller_user):
                meli_order_fields["user_id"] = config.mercadolibre_seller_user.id
            if (config.mercadolibre_seller_team):
                meli_order_fields["team_id"] = config.mercadolibre_seller_team.id

            if 'pack_order' in order_json["tags"] and order and order.shipping_id:
                #_logger.info("Pack Order, dont create sale.order, leave it to mercadolibre.shipment")
                if not order.sale_order:
                    meli_message_post(order, "Venta de un carrito: la venta de Odoo se crea desde el envío", config=config,
                                      routine=True)
            elif not meli_order_fields.get('partner_id'):
                # SAFETY GUARD: sale.order.partner_id is NOT NULL en la BD. Si
                # llegamos aca sin partner_id, llamar a create() levanta
                # psycopg2 NotNullViolation y deja la transaccion abortada,
                # provocando cascada de errores "current transaction is aborted"
                # en los siguientes pedidos del mismo batch.
                #
                # Causas tipicas de partner_id vacio:
                #   - config.mercadolibre_cron_get_orders_shipment_client = False
                #     (no se importa el cliente) y ademas mercadolibre_contact_partner
                #     no esta configurado como fallback.
                #   - Buyer sin meli_buyer_id/VAT valido y la busqueda no matcheo.
                #   - Error silencioso al crear res.partner mas arriba.
                _logger.error(
                    "Skipping sale.order create for ML order %s: partner_id is missing. "
                    "Revisar 'Importar clientes' (mercadolibre_cron_get_orders_shipment_client) "
                    "y/o el 'Contacto para MercadoLibre' (mercadolibre_contact_partner) en la configuracion.",
                    order_json.get('id', '?'))
                if order:
                    meli_message_post(
                        order,
                        "No se creo sale.order: falta partner_id del comprador. "
                        "Activar 'Importar clientes' o configurar un 'Contacto para MercadoLibre' "
                        "en la configuracion de la cuenta MeLi.",
                        config=config)
            else:
                # Sanitize vals for compatibility with auditlog (copy.deepcopy)
                safe_meli_fields = {}
                for k, v in meli_order_fields.items():
                    if k not in saleorder_obj._fields:
                        _logger.warning("MELI: sale.order sin campo '%s', se descarta", k)
                        continue
                    if hasattr(v, '_ids'):
                        safe_meli_fields[k] = v.id if len(v) == 1 else v.ids
                    else:
                        safe_meli_fields[k] = v
                sorder = saleorder_obj.create(safe_meli_fields)
                if sorder:
                    sorder.meli_fix_team( meli=meli, config=config )
                    if order:
                        meli_message_post(order, "Venta de Odoo creada", config=config, routine=True)


        #check error
        if not order:
            _logger.error("Error adding mercadolibre.order. " )
            return {'error': 'Error adding mercadolibre.order' }

        #check error
        if not sorder:
            # 26.661: flujo normal de las sub-ordenes de un pack => DEBUG (era WARNING, ruido).
            _logger.debug("Warning adding sale.order. Normally a pack order." )
            # Pack sub-order: meli_order_fields was not written to any SO.
            # If we resolved a billing child different from the buyer parent,
            # propagate partner_invoice_id to the pack SO so meli_create_invoice
            # finds the billing child (with fiscal data) instead of the parent.
            # También si los datos fiscales de ESTA orden son los del principal (_fiscal_on_main).
            # El receptor sale de todas las ordenes del pack, no de la ultima importada.
            _pack_so = order.sale_order
            if _pack_so and partner_invoice_id and partner_id and not mercadolibre_invoice_partner_id:
                _pack_contact = (_pack_so.meli_orders | order)._meli_billing_contact(main=original_contact_partner_id, company=company)
                if _pack_contact:
                    partner_invoice_id, _fiscal_on_main = _pack_contact, True
                elif not str(_order_doc or '').strip():
                    partner_invoice_id = _pack_so._meli_sync_receiver() or partner_invoice_id
            if _pack_so and partner_invoice_id and partner_id and (
                    partner_invoice_id.id != partner_id.id or _fiscal_on_main):
                if ((not _pack_so.partner_invoice_id or _pack_so.partner_invoice_id.id != partner_invoice_id.id)
                        and not _pack_so._meli_address_locked('partner_invoice_id')):  # [#caso-K03]
                    try:
                        _pack_so.write({'partner_invoice_id': partner_invoice_id.id,
                                        'meli_partner_invoice_auto_id': partner_invoice_id.id})
                        _logger.info("Pack sub-order: actualizado partner_invoice_id en SO id:%s -> billing child id:%s (%s)",
                                     _pack_so.id, partner_invoice_id.id, partner_invoice_id.name)
                    except Exception as _e:
                        _logger.warning("Pack sub-order: no se pudo actualizar partner_invoice_id en SO id:%s: %s",
                                        _pack_so.id, _e)
            if _pack_so:
                _pack_so._meli_check_billing_conflict(config=config)
        else:
            #assign mercadolibre.order to sale.order (its only one product)
            sorder.meli_orders = [(6, 0, [order.id])]
            order.sale_order = sorder
            #return {'error': 'Error adding sale.order' }

        #update internal fields (items, payments, buyers)
        if 'order_items' in order_json:
            items = order_json['order_items']
            #_logger.info( items )
            cn = 0
            for Item in items:
                cn = cn + 1
                #_logger.info(cn)
                #_logger.info(Item )
                post_related_obj = ''
                product_related_obj = ''
                product_related_obj_id = False

                #prepare for iva, catalogs, etc...
                order_item_iva = ""
                response3 = meli.get("/items/"+str(Item['item']['id']), {'access_token':meli.access_token, 'include_attributes': 'all'})
                rjson3 = response3 and response3.json()
                if rjson3:
                    #check IVA and impuesto interno:
                    #order_item_iva = "21 %" or "10 %"                    
                    order_item_iva = self.fetchIVA( meli_id=str(Item['item']['id']),
                                                    meli=meli,
                                                    config=config,
                                                    rjson=rjson3 )


                post_related = posting_obj.search([
                                                ('meli_id','=',Item['item']['id']),
                                                ('meli_variation_id','=',Item['item']['variation_id'])
                                                ],limit=1)
                if (post_related):
                    pass;
                    #_logger.info("order post related by meli_id:"+str(post_related))
                else:
                    #create post!
                    posting_fields = {
                        'posting_date': str(datetime.now()),
                        'meli_id': Item['item']['id'],
                        'meli_variation_id': Item['item']['variation_id'],
                        'name': 'Order: ' + Item['item']['title']
                    }

                    post_related = self.env['mercadolibre.posting'].create((posting_fields))

                if len(post_related)==1:
                    post_related_obj = post_related
                else:
                    error =  { 'error': 'No post related or too much posts related, exiting '+str(post_related)}
                    _logger.error( str(error) )
                    return error

                product_related = order.search_meli_product( meli=meli, meli_item=Item['item'], config=config )
                #_logger.info(1st attempt: "+str(product_related)+" Item: "+str(Item["item"]) )
                if ( ( (not product_related) or len(product_related)==0 ) and ('seller_custom_field' in Item['item'] or 'seller_sku' in Item['item'])):
                    #_logger.info(2nd attempt: "+str(Item["item"]) )
                    #1ST attempt "seller_sku" or "seller_custom_field"
                    seller_sku = ('seller_sku' in Item['item'] and Item['item']['seller_sku']) or ('seller_custom_field' in Item['item'] and Item['item']['seller_custom_field'])
                    if (seller_sku):
                        product_related = product_obj.search([('default_code','=ilike',seller_sku)]
                                                              +company_domain)
                    #2ND attempt only old "seller_custom_field"
                    if (not product_related and 'seller_custom_field' in Item['item']):
                        seller_sku = ('seller_custom_field' in Item['item'] and Item['item']['seller_custom_field'])
                    if (seller_sku):
                        product_related = product_obj.search([('default_code','=ilike',seller_sku)]
                                                                +company_domain)
                    else:
                        seller_sku = ('seller_sku' in Item['item'] and Item['item']['seller_sku']) or ('seller_custom_field' in Item['item'] and Item['item']['seller_custom_field'])


                    # 26.389 (caso-K77): 3er intento por CODIGO DE BARRAS. Primero el SKU como barcode
                    # (hay vendedores que cargan el GTIN como SKU), despues el GTIN del aviso
                    # (variacion vendida o aviso). Normalizado GTIN-8/12/13/14 y solo con UN producto.
                    # `meli_oerp_multiple` redefine search_meli_product sin barcode: este es el unico
                    # punto por el que pasan las ventas de los dos modulos.
                    if (not product_related):
                        _bc_codes = [c for c in (Item['item'].get('seller_sku'), Item['item'].get('seller_custom_field')) if c]
                        product_related = product_obj._meli_search_by_barcode_gtin(_bc_codes, company_domain)
                        if (not product_related and rjson3):
                            _gtins = meli_item_gtins(rjson3, Item['item'].get('variation_id'))
                            product_related = product_obj._meli_search_by_barcode_gtin(_gtins, company_domain)
                        if product_related:
                            _logger.info("Orden %s: item %s vinculado por codigo de barras -> %s",
                                         order_json.get("id"), Item['item'].get('id'), product_related.display_name)
                    #_logger.info(2nd attempt: "+str(Item["item"]) + " seller_sku:"+str(seller_sku))

                    if (len(product_related)):
                        #_logger.info(order product related by seller_custom_field and default_code:"+str(seller_sku) )

                        if (len(product_related)>1):
                            product_related = product_related[0]

                        if (not product_related.meli_id and config.mercadolibre_create_product_from_order):
                            prod_fields = {
                                'meli_id': Item['item']['id'],
                                'meli_pub': True,
                            }
                            product_related.sudo().write((prod_fields))  # bind meli_id con privilegios (cron Vendedor ML sin grupo productos)
                            if (product_related.product_tmpl_id):
                                product_related.product_tmpl_id.meli_pub = True
                            product_related.product_meli_get_product()
                            #if (seller_sku):
                            #    prod_fields['default_code'] = seller_sku
                    else:
                        combination = []
                        if ('variation_id' in Item['item'] and Item['item']['variation_id'] ):
                            combination = [( 'meli_id_variation','=',Item['item']['variation_id'])]
                        product_related = product_obj.search([('meli_id','=',Item['item']['id'])]
                                                              +company_domain
                                                              +combination)
                        if (product_related and len(product_related)):
                            #_logger.info(Product founded:"+str(Item['item']['id']))
                            pass;
                        else:
                            #optional, get product
                            productcreated = None
                            product_related = None

                            try:
                                if rjson3 and 'variations' in rjson3['variations'] and len(rjson3['variations'])>0:
                                    if len(rjson3['variations'])==1:
                                        #only 1, usually added variation by ML
                                        product_related = product_obj.search([('meli_id','=', Item['item']['id'])]
                                                                              +company_domain, order='id asc',limit=1)
                                        if (product_related):
                                            productcreated = product_related

                                    if len(rjson3['variations'])>1:
                                        #check missings
                                        product_related = product_obj.search([('meli_id','=', Item['item']['id'])]
                                                                             +company_domain, order='id asc')
                                        if product_related and len(product_related)>=1:
                                            return {'error': 'variations id missing for :'+str(Item['item']['id'])}

                                prod_fields = {
                                    'name': rjson3['title'].encode("utf-8"),
                                    'description': rjson3['title'].encode("utf-8"),
                                    'meli_id': rjson3['id'],
                                    'meli_pub': True,
                                }
                                prod_fields.update(ProductType())
                                if (seller_sku):
                                    prod_fields['default_code'] = seller_sku
                                #prod_fields['default_code'] = rjson3['id']
                                #productcreated = False
                                if seller_sku and config.mercadolibre_create_product_from_order and not productcreated:
                                    # sudo: crear el producto on-the-fly al importar una orden es una INTEGRACIÓN DE SISTEMA, no una acción de usuario. El cron puede correr como el Vendedor ML (with_user) que NO tiene grupo de creación de productos → sin sudo lanza AccessError (product.template/product.product). Gate de negocio: config.mercadolibre_create_product_from_order.
                                    productcreated = self.env['product.product'].sudo().create((prod_fields))
                                if (productcreated):
                                    if (productcreated.product_tmpl_id):
                                        productcreated.product_tmpl_id.meli_pub = True
                                    #_logger.info( "product created: " + str(productcreated) + " >> meli_id:" + str(rjson3['id']) + "-" + str( rjson3['title'].encode("utf-8")) )
                                    #pdb.set_trace()
                                    #_logger.info(productcreated)
                                    productcreated.product_meli_get_product()
                                else:
                                    _logger.info( "product couldnt be created or updated")
                                    pass;
                                product_related = productcreated
                            except Exception as e:
                                _logger.info("Error creando producto.")
                                _logger.error(e, exc_info=True)
                                pass;

                        if ('variation_attributes' in Item['item']):
                            #_logger.info(TODO: search by attributes")
                            pass;

                if product_related and len(product_related):
                    if len(product_related)>1:
                        last_p = False
                        for p in product_related:
                            last_p = p
                            if (p.product_tmpl_id.meli_pub_principal_variant):
                                product_related_obj = p.product_tmpl_id.meli_pub_principal_variant
                            if (p.meli_default_stock_product):
                                product_related_obj = p.meli_default_stock_product

                        if (product_related_obj):
                            product_related_obj = product_related_obj
                        else:
                            product_related_obj = last_p
                    else:
                        product_related_obj = product_related

                if (post_related and product_related):
                    #only assign to post if no object is already assigned
                    if ( len(post_related)==1 and not post_related.product_id ):
                        post_related.product_id = product_related

                    if (product_related and product_related.product_tmpl_id):
                        UpdateProductType(product=product_related.product_tmpl_id)

                order_item_fields = {
                    'order_id': order.id,
                    'posting_id': post_related_obj.id,
                    'order_item_id': Item['item']['id'],
                    'order_item_iva': order_item_iva or None,
                    'order_item_variation_id': Item['item']['variation_id'],
                    'order_item_title': Item['item']['title'],
                    'order_item_category_id': Item['item']['category_id'],
                    'unit_price': Item['unit_price'],
                    'quantity': Item['quantity'],
                    'currency_id': Item['currency_id'],
                    'seller_sku': ('seller_sku' in Item['item'] and Item['item']['seller_sku']) or '',
                    'seller_custom_field': ('seller_custom_field' in Item['item'] and Item['item']['seller_custom_field']) or '',
                    'sale_fee': ("sale_fee" in Item and Item["sale_fee"]) or 0.0
                }

                # CAPTURA depósito ML por ítem (surtido multi-almacén): la orden trae el
                # nodo logístico de origen en Item['stock'] = {store_id, node_id}. Se persiste
                # para el ruteo entrante en _meli_get_stock_location_from_mapping (meli_oerp_stock).
                _item_stock = ("stock" in Item and isinstance(Item.get("stock"), dict) and Item["stock"]) or {}
                if ("meli_stock_node_id" in order_items_obj._fields):
                    order_item_fields['meli_stock_node_id'] = _item_stock.get("node_id") or ''
                if ("meli_stock_store_id" in order_items_obj._fields):
                    order_item_fields['meli_stock_store_id'] = _item_stock.get("store_id") or ''

                order.fee_amount = order_item_fields["sale_fee"] or 0.0

                if ("full_unit_price" in Item and "full_unit_price" in order_items_obj._fields):
                    order_item_fields['full_unit_price'] = Item['full_unit_price']

                if (product_related):
                    if (len(product_related)>1):
                        error = { 'error': "Error products duplicated for item:"+str(Item and 'item' in Item and Item['item']) }
                        _logger.error(error)
                        order and meli_message_post(order, error["error"], config=config)
                        #return error
                    else:
                        order_item_fields['product_id'] = product_related.id

                #order_item_ids = order_items_obj.search( [('order_item_id','=',order_item_fields['order_item_id']),
                #                                            ('order_id','=',order.id)] )

                query = """SELECT id
                FROM   mercadolibre_order_items
                WHERE
                order_item_id = %s
                AND order_id = %s
                """
                cr = MeliCr( self )
                respquery = cr.execute(query, (str(order_item_fields['order_item_id']), int(order and order.id)))
                results = cr.fetchall()
                order_item_ids = results

                #### CREATE ORDER ITEM !!! ####

                #_logger.info("Order item ids: "+str(order_item_ids))
                order_item_id = False
                #_logger.info( order_item_fields )
                if (not order_item_ids):
                    #_logger.info( "Creating order_item_fields: " + str(order_item_fields) )
                    order_item_ids = order_items_obj.create( ( order_item_fields ))
                else:
                    order_item_id = order_items_obj.sudo().browse(order_item_ids and order_item_ids[0])
                    if order_item_id:
                        #_logger.info("writing order_item_fields: "+str(order_item_ids[0]))
                        order_item_id.write( ( order_item_fields ) )

                if (product_related_obj == False or len(product_related_obj)==0):
                    _item_sku = Item['item'].get('seller_sku', '') or Item['item'].get('seller_custom_field', '') or ''
                    _item_title = Item['item'].get('title', '') or ''
                    _item_meli_id = str(Item['item'].get('id', ''))
                    _item_variation = str(Item['item'].get('variation_id', '') or '')
                    error = { 'error': 'No product related to meli_id '+_item_meli_id, 'item': str(Item['item']), 'product_related_obj': str(product_related_obj) }
                    _logger.error(error)
                    order and meli_message_post(order, str(error["error"])+"\n"+str(error["item"]), config=config)
                    _sku_html = (
                        '<span style="font-size:16px;font-weight:bold;">%s</span>' % _item_sku
                    ) if _item_sku else (
                        '<span style="color:#dc3545;font-size:16px;font-weight:bold;">SIN SKU</span>'
                    )
                    _barcode_html = ''
                    if _item_sku:
                        _barcode_html = (
                            '<tr><td style="padding:4px 8px;font-weight:bold;">Barcode:</td>'
                            '<td style="padding:4px 8px;">%s</td></tr>' % _item_sku
                        )
                    _missing_html = (
                        '<div style="border:2px solid #dc3545;border-radius:8px;padding:12px;margin:8px 0;background:#fff3f3;">'
                        '<div style="font-size:18px;font-weight:bold;color:#dc3545;margin-bottom:8px;">'
                        '&#9888; PRODUCTO NO ENCONTRADO</div>'
                        '<p style="margin:4px 0;">No se encontró un producto en Odoo para la publicación de MercadoLibre.</p>'
                        '<table style="margin:8px 0;border-collapse:collapse;">'
                        '<tr><td style="padding:4px 8px;font-weight:bold;">SKU:</td>'
                        '<td style="padding:4px 8px;">%(sku_html)s</td></tr>'
                        '%(barcode_row)s'
                        '<tr><td style="padding:4px 8px;font-weight:bold;">ML Item ID:</td>'
                        '<td style="padding:4px 8px;">%(meli_id)s</td></tr>'
                        '<tr><td style="padding:4px 8px;font-weight:bold;">Variación:</td>'
                        '<td style="padding:4px 8px;">%(variation)s</td></tr>'
                        '<tr><td style="padding:4px 8px;font-weight:bold;">Título:</td>'
                        '<td style="padding:4px 8px;">%(title)s</td></tr>'
                        '</table>'
                        '<p style="margin:8px 0 0 0;padding:8px;background:#fff8e1;border-radius:4px;">'
                        '<b>Para resolver:</b> vincule la publicación al producto en Odoo desde '
                        '<b>MercadoLibre &gt; Product Maestro</b>, o cree el producto con el SKU '
                        '<code style="background:#f0f0f0;padding:2px 6px;border-radius:3px;">%(sku_raw)s</code>.</p>'
                        '</div>'
                    ) % {
                        'sku_html': _sku_html,
                        'barcode_row': _barcode_html,
                        'meli_id': _item_meli_id,
                        'variation': _item_variation or '-',
                        'title': _item_title,
                        'sku_raw': _item_sku or _item_meli_id,
                    }
                    if sorder:
                        # FIX un caso (un cliente, tickets un caso): evitar spam en chatter.
                        # Postear "PRODUCTO NO ENCONTRADO" una sola vez por item ML: el cron de
                        # import re-procesa la orden cada ciclo y re-posteaba el mismo aviso.
                        # Slice acotado por performance (no recorrer miles de mensajes).
                        _missing_seen = sorder.message_ids[:50].filtered(
                            lambda m: m.body and "PRODUCTO NO ENCONTRADO" in (m.body or "")
                            and _item_meli_id in (m.body or "")
                        )
                        if not _missing_seen:
                            meli_message_post(sorder, _missing_html, config=config)
                            # 26.341 (26.190, #caso-K59 cliente Q caso-K30): el aviso en el chatter no lo ve nadie; la
                            # venta quedaba en presupuesto sin alerta (3 ventas en 3 semanas). Una
                            # actividad "Por hacer" aparece en el reloj de actividades del vendedor
                            # y se filtra en Presupuestos ("ML: producto no encontrado").
                            try:
                                _act_user = ((config and 'mercadolibre_seller_user' in config._fields
                                              and config.mercadolibre_seller_user) or sorder.user_id
                                             or self.env.ref('base.user_admin', raise_if_not_found=False))
                                if _act_user:
                                    sorder.sudo().activity_schedule(
                                        'mail.mail_activity_data_todo',
                                        summary='ML: producto no encontrado %s' % (_item_sku or _item_meli_id),
                                        note=Markup(
                                            '<p>La venta de MercadoLibre no tiene producto en Odoo para la '
                                            'publicaci&oacute;n %s (SKU %s). Vincule la publicaci&oacute;n o cree '
                                            'el producto con ese SKU como referencia interna y vuelva a '
                                            'actualizar la orden.</p>') % (_item_meli_id, _item_sku or 'SIN SKU'),
                                        user_id=_act_user.id)
                            except Exception as _act_err:
                                _logger.warning("PRODUCTO NO ENCONTRADO: no se pudo crear la actividad en %s: %s",
                                                sorder.name, _act_err)

                #Short cut to meli id and sku
                order._order_product_sku()
                order._order_product_iva()
                order._order_product_meli_id()

                prod_name = ( not product_related_obj and str("(NO ENCONTRADO) ["+order.order_product_sku+"] "+str(Item['item']['title']))) or product_related_obj.display_name
                #_logger.info(prod_name: "+str(prod_name))
                order.name = "MO [%s] %s" % ( str(order.order_id), prod_name )

                #only when not a pack
                if (sorder and product_related_obj):
                    
                    tax_field = SaleOrderLineTaxField( self )
                    uom_field = SaleOrderLineUomField( self )
                    saleorderline_item_fields = {
                        'company_id': company.id,
                        'order_id': sorder.id,
                        'meli_order_item_id': Item['item']['id'],
                        'meli_order_item_iva': order_item_iva,
                        'meli_order_item_variation_id': Item['item']['variation_id'],
                        'product_id': product_related_obj.id,
                        'product_uom_qty': Item['quantity'],
                        'name': product_related_obj.display_name or Item['item']['title'],
                    }
                    saleorderline_item_fields[uom_field] = product_related_obj.uom_id.id
                    # 26.229: `order`, no `self`. En el import de una orden NUEVA `self` es el
                    # recordset VACÍO (notificación sin mercadolibre.orders previo / cron), así que
                    # el descuento del vendedor leído de `self` era 0 y la venta nacía a precio lleno.
                    _items_total = 0.0
                    for _it in (order_json.get('order_items') or []):
                        try:
                            _items_total += float(_it.get('unit_price') or 0.0) * float(_it.get('quantity') or 0.0)
                        except (TypeError, ValueError, AttributeError):
                            pass
                    saleorderline_item_fields.update( order._set_product_unit_price( product_related_obj=product_related_obj, Item=Item, config=config, items_total=_items_total or None,
                                                                                     sale_order=sorder, iva_name=order_item_iva ) )
                    order._meli_note_item_price_source(sorder, Item, config=config)  # 26.391

                    #TODO: agregar meli_order_id !!! (mismo item dos ordenes diferentes...puede pasar...)
                    saleorderline_item_ids = saleorderline_obj.search( [('meli_order_item_id','=',saleorderline_item_fields['meli_order_item_id']),
                                                                        ('meli_order_item_variation_id','=',saleorderline_item_fields['meli_order_item_variation_id']),
                                                                        ('order_id','=',sorder.id)], limit=1 )

                    if not saleorderline_item_ids:
                        # 26.229: respaldo por item de ML sin variación. Si uno de los dos lados
                        # no tiene variación (vacío vs False, o se cargó a mano) la búsqueda exacta no
                        # encontraba la línea y se creaba otra igual.
                        _var = saleorderline_item_fields['meli_order_item_variation_id']
                        _same_item = saleorderline_obj.search( [('meli_order_item_id','=',saleorderline_item_fields['meli_order_item_id']),
                                                                 ('order_id','=',sorder.id)] )
                        _same_item = _same_item.filtered(lambda l: not _var or not l.meli_order_item_variation_id
                                                         or str(l.meli_order_item_variation_id) == str(_var))
                        if len(_same_item) == 1:
                            saleorderline_item_ids = _same_item
                    if not saleorderline_item_ids:
                        # 26.250 (#caso-K13 bug 6): adoptar la línea del mismo producto sin vínculo ML
                        # (la deja el usuario al cancelar y reconfirmar) en vez de crear otra.
                        saleorderline_item_ids = order._meli_adopt_unlinked_sale_line(sorder, saleorderline_item_fields)
                    if not saleorderline_item_ids:
                        # 26.229: NUNCA se agrega una línea a una venta ya
                        # confirmada/bloqueada (mismo criterio que el write de abajo). El re-sync de una
                        # venta cancelada y reconfirmada a mano agregaba la línea otra vez y el abastecimiento generaba movimientos nuevos en la entrega.
                        _so_lines_locked = bool(sorder.state in ('sale', 'done')) or ("locked" in sorder._fields and sorder.locked)
                        if _so_lines_locked:
                            _logger.warning("MELI: %s está confirmada (state=%s): NO se agrega la línea del item %s (variación %s) desde la sincronización",
                                            sorder.name, sorder.state, saleorderline_item_fields['meli_order_item_id'], _var)
                            order._meli_note_line_not_added(sorder, saleorderline_item_fields, config=config)
                        elif sorder.meli_paid_amount==0.0 or 1.1<abs((sorder.meli_paid_amount-(sorder.meli_discount_seller_amount or 0))-sorder.amount_total):
                            saleorderline_item_ids = saleorderline_obj.create( saleorderline_obj._meli_ml_line_create_vals( saleorderline_item_fields ) )
                    
                    if saleorderline_item_ids:
                        #_logger.info(saleorderline_item_ids:"+str(saleorderline_item_ids))
                        #_logger.info(product_related_obj taxes_id:"+str(product_related_obj.taxes_id))
                        #_logger.info(product_related_obj taxes_id:"+str(product_related_obj.taxes_id and product_related_obj.taxes_id.company_id))
                        #_logger.info(saleorderline_item_ids tax:"+str(saleorderline_item_ids[tax_field]))
                        #_logger.info(saleorderline_item_ids tax company_id:"+str(saleorderline_item_ids[tax_field].company_id))
                        # [26.326] impuestos de la compania de la venta (ver sale.order.line._meli_sync_line_taxes)
                        saleorderline_item_ids._meli_sync_line_taxes( product_related_obj, sorder, tax_field )

                        if (sorder.state and sorder.state in ['done','sale']) or ("locked" in sorder._fields and sorder.locked):
                            #_logger.warning("Orden bloqueada no se puede actualizar")
                            pass;
                        else:
                            _logger.info("Sale Order line write")
                            # [#caso-K15, 26.316] solo lo que cambio + precio de ML restituido si lo pisan
                            saleorderline_item_ids._meli_write_ml_line( saleorderline_item_fields, config=config )

        if 'payments' in order_json:
            payments = order_json['payments']
            #sumar los financing fee aprobados
            financing_fee_amount = 0
            cn = 0
            for Payment in payments:
                cn = cn + 1

                mp_payment_url = "https://api.mercadopago.com/v1/payments/"+str(Payment['id'])

                payment_fields = {
                    'order_id': order.id,
                    'payment_id': Payment['id'],
                    'transaction_amount': Payment['transaction_amount'] or '',
                    'total_paid_amount': Payment['total_paid_amount'] or '',
                    'currency_id': Payment['currency_id'] or '',
                    'status': Payment['status'] or '',
                    'date_created': ml_datetime(Payment['date_created']),
                    'date_last_modified': ml_datetime(Payment['date_last_modified']),
                    'mercadopago_url': mp_payment_url,  # un caso: sin access_token (antes se guardaba en claro)
                    'full_payment': '',
                    'fee_amount': 0,
                    'shipping_amount': 0,
                    'taxes_amount': 0,
                    'financing_fee_amount': 0
                }

                headers = {'Accept': 'application/json', 'User-Agent': 'Odoo', 'Content-type':'application/json'}
                params = { 'access_token': meli.access_token }

                # Wrap API call in try/except to handle network errors gracefully
                # Order processing should continue even if MP API is unreachable
                mp_response = None
                try:
                    mp_response = requests.get( mp_payment_url, params=urlencode(params), headers=headers, timeout=10 )
                except requests.exceptions.RequestException as e:
                    from .meli_secrets import meli_scrub_secrets  # aquí y no arriba: ese archivo hereda modelos que se cargan después
                    _logger.warning("MELI: Could not fetch payment details from MercadoPago API (order will continue): %s", meli_scrub_secrets(str(e)))

                if (mp_response):
                    payment_fields["full_payment"] = mp_response.json()
                    payment_fields["shipping_amount"] = payment_fields["full_payment"]["shipping_amount"]
                    payment_fields["shipping_seller_cost"] = 0
                    payment_fields["total_paid_amount"] = payment_fields["full_payment"]["transaction_details"]["total_paid_amount"]

                    # Extract payment method and card details from MercadoPago response
                    fp = payment_fields["full_payment"]
                    payment_fields["payment_method_id"] = fp.get("payment_method_id", "")
                    payment_fields["payment_type"] = fp.get("payment_type_id", "")
                    payment_fields["installments"] = fp.get("installments", 0)
                    payment_fields["installment_amount"] = fp.get("installment_amount", 0)
                    payment_fields["operation_type"] = fp.get("operation_type", "")
                    payment_fields["date_approved"] = ml_datetime(fp.get("date_approved"))
                    payment_fields["authorization_code"] = fp.get("authorization_code", "")
                    payment_fields["statement_descriptor"] = fp.get("statement_descriptor", "")
                    payment_fields["coupon_amount"] = fp.get("coupon_amount", 0)
                    payment_fields["overpaid_amount"] = fp.get("overpaid_amount", 0)
                    payment_fields["payer_id"] = str(fp.get("payer", {}).get("id", "")) if fp.get("payer") else ""
                    payment_fields["issuer_id"] = str(fp.get("issuer_id", ""))
                    payment_fields["marketplace_fee"] = fp.get("marketplace_fee", 0)
                    card = fp.get("card") or {}
                    if card:
                        payment_fields["card_first_six_digits"] = card.get("first_six_digits", "")
                        payment_fields["card_last_four_digits"] = card.get("last_four_digits", "")

                    if ("fee_details" in payment_fields["full_payment"] and len(payment_fields["full_payment"]["fee_details"])>0):
                        fee_details = payment_fields["full_payment"]["fee_details"]
                        for fee_detail in fee_details:
                            #fee_detail = fee_details[index]
                            if fee_detail and "amount" in fee_detail:
                                fee_type = fee_detail["type"]
                                fee_payer = fee_detail["fee_payer"]
                                if (fee_payer and fee_payer == "collector" and fee_type == "application_fee"):
                                    payment_fields["fee_amount"] = fee_detail["amount"]
                                    if (order):
                                        order.fee_amount = payment_fields["fee_amount"]
                                if (fee_payer and fee_payer == "payer" and fee_type == "financing_fee"):
                                    payment_fields["financing_fee_amount"] = fee_detail["amount"]
                                    if ('status' in Payment and Payment['status'] == "approved"):
                                        financing_fee_amount+= payment_fields["financing_fee_amount"]
                        if (order):
                            order.financing_fee_amount = financing_fee_amount
                            if (sorder):
                                sorder.meli_fee_amount = order.fee_amount
                                sorder.meli_financing_fee_amount = order.financing_fee_amount


                    if ("charges_details" in payment_fields["full_payment"] and len(payment_fields["full_payment"]["charges_details"])>0):
                        fee_details = payment_fields["full_payment"]["charges_details"]
                        
                        payment_fields["fee_amount"] = 0
                        _commission_found = False  # [26.361] ver meli_payment_commission_from_json

                        for fee_detail in fee_details:
                            
                            #fee_detail = fee_details[index]

                            if fee_detail and "amounts" in fee_detail:
                                #_logger.info("fee_detail:"+str(fee_detail))
                                fee_type = fee_detail["type"]
                                #fee_payer = fee_detail["fee_payer"]
                                fee_name = fee_detail["name"]
                                #_logger.info( "fee_type:" + str(fee_type) + " fee_name:" + str(fee_name) )
                                if ( fee_type=="fee" and (fee_name == "meli_percentage_fee" or fee_name=="flat_fee" or fee_name=="financing_add_on_fee" ) ):
                                    payment_fields["fee_amount"]+= fee_detail["amounts"] and fee_detail["amounts"]["original"]
                                    #_logger.info("fee_amount:"+str(payment_fields["fee_amount"]))
                                    if fee_detail["amounts"] and fee_detail["amounts"].get("original"):
                                        _commission_found = True
                                    if (order):
                                        order.fee_amount = payment_fields["fee_amount"]

                                if ( fee_type=="shipping" or (fee_name == "shp_fulfillment") ):
                                    #put in shipping_seller_cost
                                    payment_fields["shipping_seller_cost"]+= fee_detail["amounts"] and fee_detail["amounts"]["original"]
                                    if (order):
                                        order.shipping_seller_cost = payment_fields["shipping_seller_cost"]

                                # Handle coupon as fee (seller absorbs the coupon cost)
                                # When type is 'coupon' and accounts.from='ml' and accounts.to='payer'
                                # it means ML gives discount to buyer, seller must absorb it as cost
                                if ( fee_type=="coupon" ):
                                    coupon_fee_amount = fee_detail["amounts"] and fee_detail["amounts"]["original"] or 0
                                    if coupon_fee_amount > 0:
                                        payment_fields["fee_amount"]+= coupon_fee_amount
                                        _logger.info("MELI: Adding coupon as fee: %.2f (name: %s)", coupon_fee_amount, fee_name)
                                        if (order):
                                            order.fee_amount = payment_fields["fee_amount"]
                                            if not order.coupon_amount:
                                                order.coupon_amount = coupon_fee_amount

                                #if (fee_payer and fee_payer == "collector" and fee_type == "application_fee"):
                                #    payment_fields["fee_amount"] = fee_detail["amount"]
                                #    if (order):
                                #        order.fee_amount = payment_fields["fee_amount"]
                                #if (fee_payer and fee_payer == "payer" and fee_type == "financing_fee"):
                                #    payment_fields["financing_fee_amount"] = fee_detail["amount"]
                                #    if ('status' in Payment and Payment['status'] == "approved"):
                                #        financing_fee_amount+= payment_fields["financing_fee_amount"]

                        # [26.361] caso-K39 OFF caso-K75: ningun cargo con nombre conocido (MP ahora informa
                        # `meli_fee`) => no dejar la comision en 0: se toma de fee_details / cargos fee.
                        if not _commission_found:
                            _fb_fee = meli_payment_commission_from_json(payment_fields["full_payment"])
                            if _fb_fee > 0.0:
                                payment_fields["fee_amount"] += _fb_fee
                                if (order):
                                    order.fee_amount = payment_fields["fee_amount"]

                        if (order):
                            order.financing_fee_amount = financing_fee_amount
                            if (sorder):
                                sorder.meli_fee_amount = order.fee_amount
                                sorder.meli_financing_fee_amount = order.financing_fee_amount
                                sorder.meli_shipping_seller_cost = order.shipping_seller_cost

                    payment_fields["taxes_amount"] = payment_fields["full_payment"]["taxes_amount"]

                # 26.229: si MercadoPago no informó el envío (o no respondió), se usa el
                # `shipping_cost` del pago que trae la propia orden de ML. Sin esto el envío que
                # pagó el comprador quedaba en 0 y la venta no cuadraba ("Incompleto").
                if not payment_fields.get("shipping_amount"):
                    try:
                        _pay_ship = float(Payment.get('shipping_cost') or 0.0)
                    except (TypeError, ValueError, AttributeError):
                        _pay_ship = 0.0
                    if _pay_ship > 0.0:
                        payment_fields["shipping_amount"] = _pay_ship

                payment_ids = payments_obj.search( [  ('payment_id','=',payment_fields['payment_id']),
                                                            ('order_id','=',order.id ) ] )
                if not payment_ids:
                    #_logger.info("Creating payment fields:"+str(payment_fields) )
                    payment_ids = payments_obj.create( ( payment_fields ) )
                else:
                    #_logger.info("Upading payment fields:"+str(payment_fields))
                    payment_ids.write( ( payment_fields ) )

        # coupon_amount = descuento que ML financia DE SU PROPIO COSTO al comprador.
        # El vendedor cobra el precio completo — este campo NO es un descuento del vendedor.
        # config.meli_coupon_discount_on_invoice controla si se refleja en la factura:
        #   False (default): sin descuento en líneas → factura por precio de venta completo.
        #   True: aplica el cupón ML como % de descuento sobre el precio bruto (con IVA)
        #         → factura queda exactamente en (total_bruto - coupon_amount).
        # En ningún caso se tocan descuentos del vendedor ni descuentos manuales preexistentes.
        if order and order.coupon_amount and sorder:
            # [un caso] Red de seguridad: si el cupon se conocio recien en el bucle de pagos (el caso
            # del pack) y el descuento del vendedor siguio en 0, resolverlo ahora que los cargos SI
            # estan escritos. El precio de la linea de ESTA pasada ya salio, asi que esto no la
            # corrige: deja el dato listo para que la proxima sincronizacion de la orden lo aplique.
            # [un caso REVERTIDO 24-sep] Esta red tambien cargaba discount_seller_amount en packs y
            # alimentaba el mismo precio negativo en la pasada siguiente. Queda desactivada hasta
            # que el descuento del pack se prorratee por linea.
            if not sorder.meli_coupon_amount:
                sorder.meli_coupon_amount = order.coupon_amount
            # Modo de facturación del cupón ML (tri-estado meli_coupon_invoice_mode):
            #   full (default): NO se imputa a ninguna línea → factura a precio pleno. Correcto
            #       cuando ML reembolsa el cupón al vendedor (made-whole). [caso de un cliente]
            #   product_discount: cupón como descuento (%) sobre líneas de PRODUCTO (= flag ON).
            #   separate_line: cupón como línea(s) de descuento separada(s) por grupo de impuesto
            #       (OPT-IN, riesgos AFIP/CL — validar antes de habilitar).
            # El FIX un caso forzaba product_discount aun con el flag OFF cuando el comprador pagaba
            # el flete entero; eso pisaba la preferencia del cliente (regresión un caso). Ahora el
            # reparto depende SOLO del modo declarado en la config.
            _coupon_mode = meli_resolve_coupon_invoice_mode(config)
            _so_editable = sorder.state not in ('done',) and not ("locked" in sorder._fields and sorder.locked)
            # [caso-K11] (19-oct-2026) Una venta con factura de cliente POSTEADA no se re-descuenta:
            # reescribir line.discount despues de facturar deja venta != factura (SO 17255:
            # factura 54.312,35, OdooBot la bajo a 54.009,56 seis minutos despues). Se mira la
            # factura posteada y NO qty_invoiced, porque qty_invoiced tambien cuenta borradores
            # y el borrador SI debe seguir el cupon (meli_sync_draft_invoice_discounts).
            if _so_editable and "invoice_ids" in sorder._fields and sorder.invoice_ids.filtered(
                    lambda m: m.state == 'posted' and m.move_type == 'out_invoice'):
                _so_editable = False
                _logger.info("MELI: coupon not applied on SO %s: it already has a posted invoice",
                             sorder.name)
            # 26.229: la parte del cupón que paga el VENDEDOR ya está restada en el precio de
            # la línea (_set_product_unit_price). Los modos que imputan el cupón a la venta sólo
            # deben reflejar la parte que financia MercadoLibre; si no, el cupón se descuenta dos veces.
            _ml_coupon = max(0.0, (order.coupon_amount or 0.0) - (order.discount_seller_coupon_amount or 0.0))
            if _coupon_mode == 'product_discount' and _ml_coupon <= 0.0:
                _logger.info("MELI: cupón %.2f a cargo del vendedor en %s: ya está en el precio, no se imputa como %% de descuento",
                             order.coupon_amount or 0.0, sorder.name)
            elif _coupon_mode == 'product_discount':
                if _so_editable:
                    non_delivery_lines = sorder.order_line.filtered(lambda l: not l.is_delivery)
                    total_gross = 0.0
                    for line in non_delivery_lines:
                        tax_pct = sum(
                            t.amount for t in (line.tax_ids if hasattr(line, 'tax_ids') else line.tax_id)
                            if t.amount_type == 'percent' and not t.price_include
                        )
                        total_gross += line.price_unit * line.product_uom_qty * (1.0 + tax_pct / 100.0)
                    if total_gross > 0:
                        discount_pct = round((_ml_coupon / total_gross) * 100.0, 6)
                        for line in non_delivery_lines:
                            line.discount = discount_pct
                        _logger.info(
                            "MELI: Applied coupon discount %.4f%% (coupon=%.2f / gross_total=%.2f) "
                            "to %d lines on SO %s",
                            discount_pct, order.coupon_amount, total_gross,
                            len(non_delivery_lines), sorder.name,
                        )
            elif _coupon_mode == 'separate_line':
                if _so_editable and _ml_coupon > 0.0:
                    meli_apply_coupon_separate_line(sorder, _ml_coupon)
            else:
                # modo 'full': sin descuento. Limpiar cualquier descuento de cupón previo.
                if _so_editable:
                    non_delivery_lines = sorder.order_line.filtered(lambda l: not l.is_delivery)
                    total_gross = 0.0
                    for line in non_delivery_lines:
                        tax_pct = sum(
                            t.amount for t in (line.tax_ids if hasattr(line, 'tax_ids') else line.tax_id)
                            if t.amount_type == 'percent' and not t.price_include
                        )
                        total_gross += line.price_unit * line.product_uom_qty * (1.0 + tax_pct / 100.0)
                    if total_gross > 0:
                        prev_pct_bug = round((order.coupon_amount / sum(
                            line.price_unit * line.product_uom_qty
                            for line in non_delivery_lines
                        )) * 100.0, 6) if sum(
                            line.price_unit * line.product_uom_qty for line in non_delivery_lines
                        ) > 0 else 0
                        prev_pct_ok = round((order.coupon_amount / total_gross) * 100.0, 6)
                        for line in non_delivery_lines:
                            if (abs(line.discount - prev_pct_bug) < 0.01
                                    or abs(line.discount - prev_pct_ok) < 0.01):
                                line.discount = 0.0
                                _logger.info(
                                    "MELI: Removed coupon discount from line %s on SO %s "
                                    "(coupon_invoice_mode=full)",
                                    line.id, sorder.name,
                                )
                    meli_remove_coupon_separate_line(sorder)

        if (1==1 or config.mercadolibre_cron_get_orders_shipment):
            #_logger.info("Updating order: Shipment: "+str(order.shipping_id))
            if (order and order.shipping_id):
                shipment = shipment_obj.fetch_shipment( order, meli=meli, config=config )
                if shipment and not isinstance(shipment, dict):
                    order.shipment = shipment
                    # NOTE: shipping_seller_cost copy is now also done inside fetch_shipment
                    # (before _update_sale_order_shipping_info) so purchase_price gets the correct value.
                    # We keep this as a safety net for edge cases where order is updated after fetch.
                    if (order.shipping_seller_cost):
                        shipment.shipping_seller_cost = order.shipping_seller_cost
                    #TODO: enhance with _order_update_pack()...
                    #Updated sorder because shipment could create sorder pack...
                    if (sorder):
                        shipment.sale_order = sorder
                    else:
                        sorder = shipment.sale_order
                        if sorder:
                            #_logger.info("fixing meli_date_created")
                            sorder.meli_date_created = order.date_created
                            sorder.meli_date_closed = order.date_closed

        #could be packed sorder or standard one product item order
        # 26.229: red final del envío que pagó el comprador en ventas de UNA orden ML.
        # fetch_shipment lo escribe sólo en un camino; si no pasó por ahí (cross_docking)
        # la venta quedaba con meli_shipping_amount=0. Los packs los suma shipment.py (totales).
        if sorder and order and len(sorder.meli_orders) <= 1 and not (sorder.meli_shipping_amount or 0.0):
            _so_ship = sum((p.shipping_amount or 0.0) for p in order.payments if p.status == 'approved')
            if _so_ship > 0.0:
                sorder.meli_shipping_amount = _so_ship
                _logger.info("MELI: %s meli_shipping_amount=%.2f desde los pagos (envío del comprador)", sorder.name, _so_ship)

        # 26.229: cancelación de PACK. La venta de un pack agrupa varias órdenes ML y su
        # meli_status sólo se escribía al crearla o mientras estaba en borrador (shipment.py); en
        # una venta confirmada quedaba 'paid' aunque ML cancelara TODAS las órdenes (casos
        # reales). Si todas las órdenes del pack están canceladas,
        # la venta toma el estado y el motivo de la orden que llega y sigue el camino de
        # cancelación de siempre (corte por fecha, pack_splitted, devoluciones: sin cambios).
        if sorder and order and sorder.meli_status != "cancelled":
            sorder._meli_pack_sync_cancelled(order_json=order_json)

        if sorder:
            for line in sorder.order_line:
                if (sorder.meli_order_id and line.is_delivery and line.price_unit<=0.0 and line.qty_to_invoice>0):
                    #_logger.info(line)
                    line.write({ "qty_to_invoice": 0.0 })
                    pass;

            #if (config.mercadolibre_order_confirmation!="manual"):
            sorder._meli_confirm_ml_guarded( meli=meli, config=config )

            if (sorder.meli_status=="cancelled" and sorder.state in ["draft","sale","sent","done"]):
                cancel_msg = "Orden cancelada por MercadoLibre."
                if sorder.meli_status_detail:
                    cancel_msg += " Motivo: %s" % sorder.meli_status_detail
                sorder.meli_cancel_with_detail(cancel_msg, order_json=order_json, meli=meli, config=config)

            #if "confirm_ml_financial" in self.env["mercadolibre.orders"]:
            #sorder.confirm_ml_financial( meli=meli, config=config )

            if meli.access_token=="PASIVA":
                if (sorder):
                    sorder.meli_fee_amount = order_fields["fee_amount"]

            if (1==2 and sorder.meli_orders):
                #process payments
                for meli_order in sorder.meli_orders:
                    for payment in meli_order.payments:
                        try:
                            if config.mercadolibre_process_payments_customer:


                                if 1==2 and payment.account_payment_id:
                                    fix = payment.account_payment_id and (payment.transaction_amount!=payment.total_paid_amount)
                                    fix = fix and (payment.account_payment_id.amount!=payment.transaction_amount)
                                    fix = fix and str(payment.account_payment_id.payment_date) == '2021-07-05'

                                    if (fix):
                                        #_logger.info(payment fixing: "+str(payment.account_payment_id))
                                        #self.account_payment_id.cancel()
                                        payment.account_payment_id.action_draft()
                                        payment.account_payment_id.unlink()
                                        payment.account_payment_id = False

                                if not payment.account_payment_id:
                                    payment.create_payment( meli=meli, config=config )

                        except Exception as e:
                            _logger.info("Error creating customer payment")
                            _logger.info(e, exc_info=True)
                            pass;

                        try:
                            if config.mercadolibre_process_payments_supplier_fea and not payment.account_supplier_payment_id:
                                payment.create_supplier_payment( meli=meli, config=config )
                        except Exception as e:
                            _logger.info("Error creating supplier fee payment")
                            _logger.info(e, exc_info=True)
                            pass;

                        try:
                            if ( config.mercadolibre_process_payments_supplier_shipment and not payment.account_supplier_payment_shipment_id 
                                and (payment.order_id and (payment.order_id.payments_shipment_amount>0.0 or payment.order_id.shipping_seller_cost>0.0) )):
                                payment.create_supplier_payment_shipment( meli=meli, config=config )
                        except Exception as e:
                            _logger.info("Error creating supplier shipment payment")
                            _logger.info(e, exc_info=True)
                            pass;

        else:
            _logger.error("Warning: sale order not created!")
            if order:
                meli_message_post(order, "Atención: no se creó la venta de Odoo", config=config)

        try:
            self.orders_get_invoice( meli=meli, config=config )
        except:
            pass;

        return {}

    def orders_import_order( self, order_id, context=None, meli=None, config=None ):
        if not order_id:
            return {"error": "order_id missing"}

        context = context or self.env.context
        warningobj = self.env['meli.warning']

        #_logger.info( "context:" + str(context) )
        company = self.env.user.company_id

        order_obj = self.env['mercadolibre.orders']

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)

        if not config:
            config = company

        morder = order_obj.search( [('order_id','=',str(order_id))], limit=1 )
        if morder:
            return { "error": str(order_id)+" already in Odoo" }

        response = meli.get("/orders/"+str(order_id), {'access_token':meli.access_token})
        order_json = response.json()

        if order_json:
            if "error" in order_json:
                return { "error": order_json }
            else:
                ret = self.orders_update_order_json( {"id": False, "order_json": order_json }, meli=meli, config=config )
                if isinstance(ret, dict) and 'MELI_IMPORT_PARALLEL' in str(ret.get('error') or ''):
                    # #caso-K13: la importa otro proceso en paralelo: quien llama lo ve como SKIP, no como importada.
                    return { "error": ret["error"] }
                if ret:
                    #_logger.info(ret)
                    return { "ret": ret }
        else:
            return { "error": "no order json "+str(order_json) }

        return {}


    def orders_update_order( self, context=None, meli=None, config=None ):

        #get with an item id
        context = context or self.env.context
        warningobj = self.env['meli.warning']

        #_logger.info( "context:" + str(context) )
        company = self.env.user.company_id

        order_obj = self.env['mercadolibre.orders']
        order = self

        log_msg = 'orders_update_order: %s' % (order.order_id)
        #_logger.info(log_msg)

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)

        if not config:
            config = company

        response = meli.get("/orders/"+str(order.order_id), {'access_token':meli.access_token})
        order_json = response.json()
        #_logger.info( order_json )
        rets = []

        if "error" in order_json and meli.access_token!="PASIVA":
            _logger.error( order_json["error"] )
            _logger.error( order_json["message"] )
        else:
            try:
                if meli.access_token=="PASIVA":
                    order_json = None

                ret = self.orders_update_order_json( {"id": order.id, "order_json": order_json }, meli=meli, config=config )
                MeliCommit( self )
                if ret and "error" in ret:
                    rets.append(ret)
            except Exception as e:
                _logger.info("orders_update_order > Error actualizando ORDEN")
                _logger.error(e, exc_info=True)
                MeliRollback( self )

                #_logger.info(orders_update_order journal_id: "+str(order.name))
                # 26.623: resolvedor unico (meli_oerp_multiple agrega reglas por categoria)
                _so_journal = order.sale_order and order.sale_order._meli_invoice_journal_for(config=config)
                if order.sale_order and _so_journal:
                    if "journal_id" in order.sale_order._fields:
                        #_logger.info(order.sale_order.journal_id: "+str(order.sale_order.journal_id))
                        order.sale_order.journal_id = _so_journal
                        #_logger.info(orders_update_order order.journal_id: "+str(order.sale_order.journal_id))
                if order.sale_order:
                    if (config.mercadolibre_order_confirmation!="manual"):
                        order.sale_order._meli_confirm_ml_guarded( meli=meli, config=config )
                pass;
                #raise e

        if rets and len(rets)==1:
            return warningobj.info( title='MELI WARNING', message = "update order errors: "+str(len(rets)), message_html = str(rets))


        return {}


    def orders_query_iterate( self, offset=0, context=None, config=None, meli=None, fetch_id_only=False, fetch_ids=[] ):

        #_logger.info(mercadolibre.orders >> orders_query_iterate: meli: "+str(meli)+" config:"+str(config)+' fetch_id_only:'+str(fetch_id_only))
        offset_next = 0
        __fetch_ids = fetch_ids

        company = self.env.user.company_id
        if not config:
            config = company

        orders_obj = self.env['mercadolibre.orders']

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)

        orders_query = "/orders/search?seller="+str(meli.seller_id)+"&sort=date_desc"

        # Use orders limit from config if available (default API limit is 50)
        orders_limit = None
        if hasattr(config, 'mercadolibre_cron_orders_limit') and config.mercadolibre_cron_orders_limit:
            orders_limit = config.mercadolibre_cron_orders_limit
            orders_query += "&limit=" + str(orders_limit)

        if (offset):
            orders_query = orders_query + "&offset="+str(offset).strip()

        response = meli.get( orders_query, {'access_token': meli.access_token})
        orders_json = response.json()

        if "error" in orders_json:
            _logger.error( orders_query )
            _logger.error( orders_json["error"] )
            if (orders_json["message"]=="invalid_token"):
                _logger.error( orders_json["message"] )
            if __fetch_ids:
                return __fetch_ids
            return {}

        order_date_filter = ("mercadolibre_filter_order_datetime" in config._fields and config.mercadolibre_filter_order_datetime)

        if "paging" in orders_json:
            if "total" in orders_json["paging"]:
                if (orders_json["paging"]["total"]==0):
                    return {}
                else:
                    if (orders_json["paging"]["total"]>=(offset+orders_json["paging"]["limit"])):
                        # un caso - NO se pagina cuando hay un limite explicito. Esto NO es un bug:
                        # `mercadolibre_cron_orders_limit` esta declarado como "cantidad maxima de
                        # ordenes a procesar por ejecucion del cron", o sea un TOPE deliberado.
                        # Si aca se paginara, un seller con miles de ordenes recorreria todo su
                        # historial en paginas del tamano del limite en cada ciclo (con limit=10 y
                        # 5.000 ordenes: 500 llamadas a la API por corrida) — se invertiria el
                        # sentido del campo y reventaria el rate-limit y el tiempo del cron.
                        #
                        # El costo real de este tope es otro y esta cubierto por otra via: la venta
                        # que queda FUERA de la ventana de las N mas nuevas ya no se vuelve a mirar,
                        # asi que si su factura fallo, nadie la reintenta. Esa es la red de seguridad
                        # que agrega `sale.order._meli_requeue_uninvoiced()` (meli_oerp_accounting):
                        # barre las ventas ML pagadas sin factura posteada, con backoff y tope propio.
                        # Se eligio la red de seguridad ANTES que tocar la paginacion porque el
                        # reintento es acotado (N ventas concretas) y la paginacion no lo es.
                        if orders_limit or not order_date_filter:
                            offset_next = 0
                            if orders_limit and orders_json["paging"]["total"] > (offset + orders_json["paging"]["limit"]):
                                # Dejar CONSTANCIA del truncamiento: hasta ahora era invisible.
                                # 26.661: INFO (no WARNING): las sin cambios ya no se reprocesan y si la
                                # pagina entera es nueva se pagina (ver _MELI_QUERY_MAX_PAGES abajo).
                                _logger.info(
                                    "orders_query_iterate: ventana TRUNCADA por mercadolibre_cron_orders_limit=%s "
                                    "(ML reporta %s ordenes, se procesan las %s mas nuevas). Las que quedan afuera "
                                    "NO se reintentan por esta via; si alguna quedo sin facturar depende del cron "
                                    "'MELI: reintentar facturas que quedaron sin emitir'.",
                                    orders_limit, orders_json["paging"]["total"], orders_json["paging"]["limit"])
                        else:
                            offset_next = offset + orders_json["paging"]["limit"]
                        #_logger.info(offset_next:"+str(offset_next))

        #_logger.info( orders_json )
        _page_seen = _page_skipped = 0
        if "results" in orders_json:
            for order_json in orders_json["results"]:
                if order_json:
                    pdata = {"id": False, "order_json": order_json}
                    if not fetch_id_only:
                        _page_seen += 1
                        # 26.661: la orden ya existe con venta y ML no la cambio desde la ultima vez
                        # => no se reprocesa (antes: las N mas nuevas se re-escribian en cada corrida).
                        if self._meli_order_json_unchanged(order_json):
                            _page_skipped += 1
                            continue
                    if "id" in order_json and fetch_id_only:

                        #_logger.info( order_json["id"] )
                        order_fields = self.prepare_ml_order_vals( order_json=order_json, meli=meli, config=config )
                        in_range = True
                        if (    "mercadolibre_filter_order_datetime_start" in config._fields
                                and "date_closed" in order_fields
                                and order_fields["date_closed"]
                                and config.mercadolibre_filter_order_datetime_start
                                and config.mercadolibre_filter_order_datetime_start>parse(order_fields["date_closed"]) ):
                            #error = { "error": "orden filtrada por fecha START > " + str(order_fields["date_closed"]) + " inferior a "+str(ml_datetime(config.mercadolibre_filter_order_datetime_start)) }
                            #_logger.info( "orders_update_order_json > filter:" + str(error) )
                            #return error
                            in_range = False


                        if (    "mercadolibre_filter_order_datetime" in config._fields
                                and "date_closed" in order_fields
                                and order_fields["date_closed"]
                                and config.mercadolibre_filter_order_datetime
                                and config.mercadolibre_filter_order_datetime>parse(order_fields["date_closed"]) ):
                            #error = { "error": "orden filtrada por FROM > " + str(order_fields["date_closed"]) + " inferior a "+str(ml_datetime(config.mercadolibre_filter_order_datetime)) }
                            #_logger.info( "orders_update_order_json > filter:" + str(error) )
                            in_range = False

                        if (    "mercadolibre_filter_order_datetime_to" in config._fields
                                and "date_closed" in order_fields
                                and order_fields["date_closed"]
                                and config.mercadolibre_filter_order_datetime_to
                                and config.mercadolibre_filter_order_datetime_to<parse(order_fields["date_closed"]) ):
                            #error = { "error": "orden filtrada por fecha TO > " + str(order_fields["date_closed"]) + " superior a "+str(ml_datetime(config.mercadolibre_filter_order_datetime_to)) }
                            #_logger.info( "orders_update_order_json > filter:" + str(error) )
                            in_range = False

                        if in_range:
                            __fetch_ids.append(str(order_json["id"]))
                    else:
                        _serialization_ex = psycopg2_errors.SerializationFailure if psycopg2_errors else ()
                        for _attempt in range(3):
                            try:
                                ret = self.orders_update_order_json( data=pdata, config=config, meli=meli )
                                MeliCommit( self )
                                break
                            except _serialization_ex as e:
                                MeliRollback( self )
                                if _attempt < 2:
                                    import time as _time; _time.sleep(0.3 * (_attempt + 1))
                                else:
                                    _logger.warning("orders_query_iterate > SerializationFailure tras 3 intentos, orden omitida")
                            except Exception as e:
                                _logger.info("orders_query_iterate > Error actualizando ORDEN")
                                _logger.error(e, exc_info=True)
                                MeliRollback( self )
                                break

        if not fetch_id_only and _page_seen:
            _logger.info("orders_query_iterate: offset=%s pagina=%s ordenes, sin cambios (salteadas)=%s",
                         offset, _page_seen, _page_skipped)
        # 26.661: con limite explicito, se pagina con offset SOLO mientras la pagina entera fue
        # nueva/cambiada (la ventana podia estar truncando ventas) y hasta _MELI_QUERY_MAX_PAGES.
        # Si en la pagina ya aparecen ordenes sin cambios, lo de mas atras ya estaba procesado.
        if (not offset_next and orders_limit and not fetch_id_only and _page_seen
                and _page_skipped == 0 and "paging" in orders_json
                and (orders_json["paging"].get("total") or 0) > offset + _page_seen
                and (offset // max(int(orders_limit), 1)) + 1 < self._MELI_QUERY_MAX_PAGES):
            offset_next = offset + _page_seen

        if (offset_next>0):
            __fetch_ids = self.orders_query_iterate( offset=offset_next, meli=meli, config=config, fetch_id_only=fetch_id_only, fetch_ids=__fetch_ids )

        return __fetch_ids

    _MELI_QUERY_MAX_PAGES = 5

    def _meli_order_json_unchanged(self, order_json):
        """26.661 - True si la orden ya existe en Odoo CON venta, tiene guardado `meli_last_updated`
        y ML no trae un `last_updated` mas nuevo. Ante cualquier duda (sin dato, sin venta, sin
        registro, error de parseo) devuelve False = se procesa como siempre. Forzar el reproceso:
        contexto meli_force_reprocess=True."""
        if self.env.context.get("meli_force_reprocess"):
            return False
        oid = order_json.get("id")
        lu = order_json.get("last_updated")
        if not oid or not lu:
            return False
        rec = self.env["mercadolibre.orders"].sudo().search([("order_id", "=", str(oid))], limit=1)
        if not rec or not rec.sale_order or not rec.meli_last_updated:
            return False
        ml_lu = ml_datetime(lu)
        if not ml_lu:
            return False
        try:
            return fields.Datetime.to_datetime(ml_lu) <= rec.meli_last_updated
        except Exception:
            return False

    def orders_query_recent( self, meli=None, config=None, fetch_id_only=False ):

        company = self.env.user.company_id
        if not config:
            config = company

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)

        #_logger.info(mercadolibre.orders >> orders_query_recent: meli: "+str(meli)+" config:"+str(config)+' fetch_id_only:'+str(fetch_id_only))
        Autocommit(self, False)
        __fetch_ids = None
        try:
            __fetch_ids = self.orders_query_iterate( offset=0, meli=meli, config=config, fetch_id_only=fetch_id_only )
        except Exception as e:
            _logger.info("orders_query_recent > Error iterando ordenes")
            _logger.error(e, exc_info=True)
            MeliRollback( self )

        if __fetch_ids:
            #_logger.info( "__fetch_ids:"+str(__fetch_ids) )
            return { "fetch_ids": __fetch_ids }

        return {}

    def update_order_status( self, meli=None, config=None):
        for order in self:
            company = (config and "company_id" in config._fields and config.company_id) or self.env.user.company_id
            if not config:
                config = company
            if not meli:
                meli = self.env['meli.util'].get_new_instance(company)
            if not meli:
                return {}
            response = meli.get("/orders/"+str(order.order_id), {'access_token':meli.access_token})
            order_json = response.json()
            if "id" in order_json:
                if (str(order.status)!=str(order_json["status"])):
                    #full update if status changed!
                    order.orders_update_order(meli=meli,config=config)
                order.status = order_json["status"] or ''
                cancel_detail = order_json.get("cancel_detail") or {}
                cancel_detail_text = ""
                if cancel_detail:
                    cancel_detail_text = " | %s: %s (solicitado por: %s, fecha: %s)" % (
                        cancel_detail.get("code", ""),
                        cancel_detail.get("description", ""),
                        cancel_detail.get("requested_by", ""),
                        cancel_detail.get("date", ""),
                    )
                order.status_detail = (order_json.get("status_detail") or '') + cancel_detail_text
                if order.sale_order:
                    order.sale_order.meli_status_detail = order.status_detail
                    # OLA 3 -- el motivo, estructurado (ver meli_cancel_reason_code).
                    order.sale_order.meli_cancel_reason_code = cancel_detail.get("code") or ''
                    if cancel_detail.get("date"):
                        order.sale_order.meli_cancel_date = ml_datetime(cancel_detail.get("date")) or False
                    if order_json["status"] in ("cancelled",):
                        sorder = order.sale_order
                        # 26.250: en un carrito con otras órdenes vigentes la venta NO pasa a cancelada.
                        if sorder.meli_status != "cancelled" and not sorder._meli_pack_alive_orders():
                            sorder.meli_status = "cancelled"
                        if sorder.state in ["draft", "sale", "sent", "done"]:
                            cancel_msg = "Orden cancelada por MercadoLibre."
                            if order.status_detail:
                                cancel_msg += " Motivo: %s" % order.status_detail
                            sorder.meli_cancel_with_detail(cancel_msg, order_json=order_json, meli=meli, config=config)
                    else:
                        order.sale_order._meli_confirm_ml_guarded(meli=meli,config=config)

    def orders_resync_status( self, meli=None, config=None, account=None ):
        """un caso - Re-sincroniza el ESTADO de los pedidos MeLi recientes que siguen
        ABIERTOS en Odoo, para reflejar cancelaciones (y otros cambios de estado)
        que el cron de importacion (orders_query_iterate, sort=date_desc) no alcanza
        cuando la orden es mas vieja que la ventana de las ~50 mas nuevas por creacion.

        Barrido ACOTADO (rate-limit safe) y ROTATIVO (un caso): pedidos no cancelados con
        sale.order NO cancelada, creados en los ultimos N dias
        (mercadolibre_cron_orders_status_days), con tope
        mercadolibre_cron_orders_status_limit, ordenados por meli_status_checked_at
        (nunca revisados primero) y luego de MAS VIEJO a mas nuevo; cada ciclo sella
        las que reviso, asi el siguiente toma las proximas. Por pedido hace UN GET
        /orders/<id> (ligero) y solo procesa (confirm_ml / meli_cancel_with_detail)
        cuando el estado CAMBIO.

        un caso multi-cuenta: `account` (mercadolibre.account) es opcional. Cuando el
        dispatcher de meli_oerp_multiple lo pasa, el barrido se scopea por esa cuenta
        (connection_account) y toma la compañia del `config` (connection_configuration).
        Sin `account` el comportamiento es identico al mono-cuenta historico."""
        company = self.env.user.company_id
        if not config:
            config = company
        # un caso multi-cuenta: si el config trae su propia compania (connection_configuration
        # en meli_oerp_multiple), usarla para scopear; si es res.company (mono-cuenta) o no
        # la expone, se cae al company del usuario del cron (retrocompat total).
        if config is not None and "company_id" in config._fields and config.company_id:
            company = config.company_id
        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
        if not meli or meli.needlogin_state:
            return {}

        days = 15
        if "mercadolibre_cron_orders_status_days" in config._fields and config.mercadolibre_cron_orders_status_days:
            days = config.mercadolibre_cron_orders_status_days
        query_limit = 500
        if "mercadolibre_cron_orders_status_limit" in config._fields and config.mercadolibre_cron_orders_status_limit:
            query_limit = config.mercadolibre_cron_orders_status_limit

        cutoff = fields.Datetime.now() - timedelta(days=days)
        domain = [
            ("date_created", ">=", cutoff),
            ("sale_order", "!=", False),
            ("sale_order.state", "!=", "cancel"),
            ("status", "not in", ("cancelled", "invalid")),
            # modo simulación: una orden simulada no existe en ML; su re-sync sale de su bundle.
            ("meli_simulated", "!=", True),
            # un caso: SIN filtro por shipment_status. El estado del envio en Odoo casi
            # nunca se refresca (un cliente 1-oct: 25.273 de 25.659 seguian ready_to_ship), asi
            # que el filtro no achicaba el pool; y ademas dejaba afuera las canceladas
            # post-entrega. La cobertura la da la ROTACION (meli_status_checked_at).
        ]
        if "company_id" in self._fields:
            domain.append(("company_id", "in", (company.id, False)))
        # un caso multi-cuenta: scope preciso por cuenta ML cuando el dispatcher lo pasa,
        # para no re-consultar con el token de una cuenta ordenes de otra.
        if account is not None and "connection_account" in self._fields:
            domain.append(("connection_account", "=", account.id))
        # un caso: barrido ROTATIVO. Antes era order="date_created asc": como las que no
        # cambian siguen en el dominio, cada ciclo re-consultaba SIEMPRE las mismas
        # `limit` del borde de la ventana y una cancelacion se veia recien a ~N dias.
        # Ahora primero las nunca revisadas, despues las revisadas hace mas tiempo; a
        # igualdad, las mas viejas. Cada ciclo avanza `limit` posiciones en la ventana.
        # 26.660 (cron por partes): presupuesto de tiempo y cursor de la pasada, por CONTEXTO
        # (no por firma: un override con la firma vieja sigue andando). Sin estas claves el
        # barrido es identico al de siempre.
        # - meli_cron_deadline: time.monotonic() hasta el que se puede seguir. Se mira ANTES
        #   de cada pedido; al pasarlo se corta y se informa cut=True. Lo no revisado queda
        #   sin sellar al frente de la rotacion (meli_status_checked_at): ese es el cursor
        #   por pedido, no hace falta otro.
        # - meli_resync_pass_start: inicio de la pasada de ESTA cuenta (cursor del dispatcher
        #   de meli_oerp_multiple). Al retomar se excluyen los ya revisados en la pasada y se
        #   descuentan del limite: la pasada cortada en N vueltas revisa lo mismo que una entera.
        deadline = self.env.context.get("meli_cron_deadline")
        pass_start = self.env.context.get("meli_resync_pass_start")
        if pass_start:
            done_in_pass = self.search_count(domain + [("meli_status_checked_at", ">=", pass_start)])
            query_limit = max(query_limit - done_in_pass, 0)
            domain = domain + ["|", ("meli_status_checked_at", "=", False), ("meli_status_checked_at", "<", pass_start)]
        # Odoo 16 no acepta "nulls first" en `order` (regex_order lo rechaza) y en
        # PostgreSQL ASC deja los NULL al final: se arma en dos busquedas con el mismo
        # orden efectivo que 17+ ("meli_status_checked_at asc nulls first, date_created asc").
        if query_limit > 0:
            candidates = self.search(domain + [("meli_status_checked_at", "=", False)], order="date_created asc", limit=query_limit)
            if len(candidates) < query_limit:
                candidates |= self.search(domain + [("meli_status_checked_at", "!=", False)],
                                          order="meli_status_checked_at asc, date_created asc",
                                          limit=query_limit - len(candidates))
        else:
            # limit=0 en search() es "sin limite": la pasada ya cumplio su cupo.
            candidates = self.browse()

        Autocommit(self, False)
        checked = changed = cancelled = 0
        cut = False
        # un caso: ids revisados SIN cambios (o que ML no devuelve) -> se sellan al final
        # en una transaccion corta aparte (ver _meli_mark_status_checked).
        unchanged_ids = []
        # un caso: envios NO terminales de las ordenes sin cambios -> GET /shipments y, si el
        # estado cambio, se aplica al final en un cursor corto aparte (como el sello).
        ship_enabled = self._meli_resync_shipment_enabled()
        ship_updates = {}
        ship_checked = 0
        ship_seen = set()  # carrito: varias ordenes comparten envio -> 1 GET por envio
        for order in candidates:
            if deadline and _mono() >= deadline:
                cut = True
                break
            try:
                response = meli.get("/orders/"+str(order.order_id), {'access_token': meli.access_token})
                order_json = response.json()
                checked += 1
                if "id" not in order_json:
                    unchanged_ids.append(order.id)
                    continue
                new_status = order_json.get("status") or ''
                if str(order.status) == str(new_status):
                    # sin cambios -> sin side effects (idempotente, barato: 1 GET)
                    unchanged_ids.append(order.id)
                    # un caso: el estado del ENVIO avanza aunque la orden siga `paid`
                    # (ready_to_ship -> shipped -> delivered). Si la orden CAMBIA, el
                    # resync completo (orders_update_order -> fetch_shipment) ya lo trae.
                    if (ship_enabled and order.shipment and order.shipment.id not in ship_seen
                            and order.shipment._meli_ship_status_is_open()):
                        ship_seen.add(order.shipment.id)
                        try:
                            ship_checked += 1
                            svals = order.shipment._meli_resync_status_vals(meli)
                            if svals:
                                ship_updates[order.shipment.id] = svals
                        except Exception as e:
                            # nunca rompe el barrido de ordenes: se reintenta en la proxima vuelta
                            _logger.warning("orders_resync_status > no se pudo consultar el envio %s de la orden %s: %s",
                                            order.shipment.shipping_id, order.order_id, e)
                    continue
                changed += 1
                # las que cambian se sellan en la transaccion del cron: si se revierte,
                # vuelven al frente de la cola y se reintentan.
                order.meli_status_checked_at = fields.Datetime.now()
                cancel_detail = order_json.get("cancel_detail") or {}
                cancel_detail_text = ""
                if cancel_detail:
                    cancel_detail_text = " | %s: %s (solicitado por: %s, fecha: %s)" % (
                        cancel_detail.get("code", ""),
                        cancel_detail.get("description", ""),
                        cancel_detail.get("requested_by", ""),
                        cancel_detail.get("date", ""),
                    )
                order.status = new_status
                order.status_detail = (order_json.get("status_detail") or '') + cancel_detail_text
                sorder = order.sale_order
                if sorder:
                    sorder.meli_status_detail = order.status_detail
                    # OLA 3 -- el motivo, estructurado (ver meli_cancel_reason_code).
                    sorder.meli_cancel_reason_code = cancel_detail.get("code") or ''
                    if cancel_detail.get("date"):
                        sorder.meli_cancel_date = ml_datetime(cancel_detail.get("date")) or False
                    if new_status == "cancelled" and sorder.state in ("draft", "sent", "sale", "done"):
                        # un caso: paridad con update_order_status(), que SI escribe meli_status.
                        # Sin esto el campo (stored) de la venta solo se refresca como efecto
                        # lateral del compute NO almacenado _meli_status_brief, o sea recien
                        # cuando alguien ABRE el registro. Consecuencia: el banner
                        # meli_cancel_pending_banner y cualquier filtro por meli_status mienten
                        # hasta que un humano entra a la venta una por una.
                        if sorder.meli_status != "cancelled":
                            sorder.meli_status = "cancelled"
                        cancel_msg = "Orden cancelada por MercadoLibre."
                        if sorder.meli_status_detail:
                            cancel_msg += " Motivo: %s" % sorder.meli_status_detail
                        sorder.meli_cancel_with_detail(cancel_msg, order_json=order_json, meli=meli, config=config)
                        cancelled += 1
                    else:
                        # otro cambio de estado -> resync completo por ID
                        order.orders_update_order(meli=meli, config=config)
                MeliCommit(self)
            except Exception as e:
                _logger.error("orders_resync_status > error en orden %s: %s", order.order_id, e, exc_info=True)
                MeliRollback(self)
        # Cancelaciones `por_estado_ml` ESPERANDO RETORNO: ML ya dice "cancelled" (y el
        # dominio de arriba las excluye por status), pero el envio estaba en transito. Se
        # vuelven a decidir con una foto nueva hasta que el envio vuelva. Acotado por el
        # mismo limite; sin cuentas con ese estado, esto es una query vacia.
        waiting = 0
        # 26.660: con el presupuesto vencido no se arranca el re-decidir (va a la red); queda
        # para la vuelta que termine esta cuenta.
        if deadline and not cut and _mono() >= deadline:
            cut = True
        if not cut and "meli_cancel_waiting_return" in self.env["sale.order"]._fields:
            wdom = [
                ("sale_order", "!=", False),
                ("sale_order.meli_cancel_waiting_return", "=", True),
                ("sale_order.state", "!=", "cancel"),
            ]
            if "company_id" in self._fields:
                wdom.append(("company_id", "in", (company.id, False)))
            if account is not None and "connection_account" in self._fields:
                wdom.append(("connection_account", "=", account.id))
            for sorder in self.search(wdom, order="date_created asc", limit=query_limit).mapped("sale_order"):
                try:
                    cancel_msg = "Orden cancelada por MercadoLibre."
                    if sorder.meli_status_detail:
                        cancel_msg += " Motivo: %s" % sorder.meli_status_detail
                    sorder.meli_cancel_with_detail(cancel_msg, meli=meli, config=config)
                    waiting += 1
                    MeliCommit(self)
                except Exception as e:
                    _logger.error("orders_resync_status > error re-decidiendo la cancelacion de %s: %s", sorder.name, e, exc_info=True)
                    MeliRollback(self)
        # un caso: segunda pasada LOCAL (0 llamadas a la API) para las cancelaciones que
        # quedaron a medio aplicar. Ver _orders_redrain_pending_cancels().
        redrain = self._orders_redrain_pending_cancels(config=config, account=account)
        ship_applied = self._meli_apply_shipment_refresh(ship_updates)
        if ship_enabled:
            _logger.info("orders_resync_status: cuenta=%s envios consultados=%s cambiados=%s aplicados=%s",
                         (account and account.name) or "-", ship_checked, len(ship_updates), ship_applied)
        marked = self._meli_mark_status_checked(unchanged_ids)

        _logger.info("orders_resync_status: cuenta=%s checked=%s changed=%s cancelled=%s waiting_return=%s redrained=%s pendientes=%s marked=%s cut=%s (days=%s limit=%s)",
                     (account and account.name) or "-", checked, changed, cancelled, waiting,
                     redrain.get("cancelled", 0), redrain.get("pending", 0), marked, cut, days, query_limit)
        return {"checked": checked, "changed": changed, "cancelled": cancelled, "waiting_return": waiting,
                "redrained": redrain.get("cancelled", 0), "pending": redrain.get("pending", 0), "marked": marked,
                "cut": cut}

    def _meli_mark_status_checked(self, order_ids):
        """un caso - Sella meli_status_checked_at=now en las ordenes revisadas SIN cambios.

        Va en un cursor PROPIO y corto, no en la transaccion del cron:
        - MeliCommit es flush (no COMMIT): la transaccion del cron dura todo el barrido
          (red incluida). Sellar 500 filas ahi las dejaria lockeadas hasta el final y,
          bajo REPEATABLE READ, cualquier update concurrente del import sobre una de ellas
          haria fallar el cron entero. Aca el lock dura un UPDATE.
        - FOR UPDATE SKIP LOCKED: nunca espera. Si la transaccion del cron (o el import)
          tiene la fila tomada, se saltea; queda al frente y se revisa el proximo ciclo.
        - Si falla, solo se pierde la rotacion de este ciclo (se loguea), nunca el cron."""
        if not order_ids:
            return 0
        try:
            self.env.flush_all()
            with self.env.registry.cursor() as mark_cr:
                mark_cr.execute(
                    """UPDATE mercadolibre_orders SET meli_status_checked_at = %s
                        WHERE id IN (SELECT id FROM mercadolibre_orders
                                      WHERE id = ANY(%s) FOR UPDATE SKIP LOCKED)""",
                    (fields.Datetime.now(), list(order_ids)),
                )
                return mark_cr.rowcount
        except Exception as e:
            _logger.warning("orders_resync_status > no se pudo sellar meli_status_checked_at (%s ordenes): %s", len(order_ids), e)
            return 0

    def _orders_redrain_pending_cancels( self, config=None, account=None ):
        """un caso - Re-intenta las cancelaciones de ML que quedaron A MEDIO APLICAR.

        POR QUE EXISTE. `orders_resync_status` escribe `order.status = 'cancelled'` en
        cuanto ML lo informa, y su propio dominio de barrido excluye
        `("status", "not in", ("cancelled", "invalid"))`. Si en esa misma pasada
        `meli_cancel_with_detail()` abortó — el caso normal cuando ya hay una factura
        publicada sin resolver, que es el 100% de los casos de un cliente — la venta
        queda VIVA y el pedido ML **nunca vuelve a entrar al barrido**: sale de la cola
        para siempre. Es el mismo patrón que ya nos costó meses en las publicaciones en
        estado de error. El único rastro era un aviso en el chatter (con `once_key`, o sea
        una sola vez) y el banner del formulario, que exige abrir las ventas de a una.

        QUE HACE. Busca en la BASE (sin una sola llamada a MercadoLibre) los pedidos ML ya
        marcados `cancelled` cuya venta sigue sin cancelar, y los vuelve a pasar por
        `meli_cancel_with_detail()`. Es idempotente y barato: si la factura sigue publicada,
        el helper vuelve a abortar sin efectos (los avisos del chatter están protegidos por
        `once_key`, así que no re-spamea). En cambio, en cuanto el usuario resuelve la
        factura — típicamente emitiendo la nota de crédito, que es la decisión que le
        corresponde a él y no a nosotros — la venta se cancela sola en el ciclo siguiente,
        sin que nadie tenga que acordarse de volver.

        Devuelve {"cancelled": n, "pending": n}: `pending` es el backlog que sigue trabado y
        se emite como WARNING (no como info) para que sea visible en el log."""
        company = self.env.user.company_id
        if not config:
            config = company
        if config is not None and "company_id" in config._fields and config.company_id:
            company = config.company_id

        # Ventana propia, mas ancha que la del barrido con API: acá no hay costo por pedido,
        # el limite es el trabajo local. Configurable; default 90 días.
        redrain_days = 90
        if ("mercadolibre_cron_orders_redrain_days" in config._fields
                and config.mercadolibre_cron_orders_redrain_days):
            redrain_days = config.mercadolibre_cron_orders_redrain_days
        if redrain_days <= 0:
            # 0 = desactivado explícitamente por configuración.
            return {"cancelled": 0, "pending": 0}

        cutoff = fields.Datetime.now() - timedelta(days=redrain_days)
        domain = [
            ("date_created", ">=", cutoff),
            ("status", "=", "cancelled"),
            ("sale_order", "!=", False),
            ("sale_order.state", "in", ("draft", "sent", "sale", "done")),
        ]
        if "company_id" in self._fields:
            domain.append(("company_id", "in", (company.id, False)))
        if account is not None and "connection_account" in self._fields:
            domain.append(("connection_account", "=", account.id))

        # Tope de trabajo por ciclo. El barrido no gasta API, pero cada pedido implica
        # recorrer facturas y albaranes de su venta: sin tope, un cliente con miles de
        # canceladas trabadas haria que el cron cada 30 min muela indefinidamente.
        redrain_limit = 500
        if ("mercadolibre_cron_orders_status_limit" in config._fields
                and config.mercadolibre_cron_orders_status_limit):
            redrain_limit = max(500, config.mercadolibre_cron_orders_status_limit)

        total = self.search_count(domain)
        if not total:
            return {"cancelled": 0, "pending": 0}
        if total > redrain_limit:
            # Explicito, no silencioso: si se trunca hay que poder saberlo mirando el log,
            # y no confundir "procesamos 500" con "habia 500".
            _logger.warning(
                "MELI: %s cancelaciones trabadas superan el tope de %s por ciclo — "
                "se procesan las %s mas antiguas; el resto entra en los ciclos siguientes.",
                total, redrain_limit, redrain_limit,
            )
        stuck = self.search(domain, order="date_created asc", limit=redrain_limit)
        if not stuck:
            return {"cancelled": 0, "pending": 0}

        Autocommit(self, False)
        redrained = 0
        for order in stuck:
            sorder = order.sale_order
            if not sorder:
                continue
            try:
                # Paridad de estado: si el pedido ML está cancelado, la venta tiene que
                # decirlo, aunque después no se pueda cancelar. Es lo que alimenta el
                # banner y el filtro "Cancelado en ML, vivo en Odoo".
                if sorder.meli_status != "cancelled":
                    sorder.meli_status = "cancelled"
                cancel_msg = "Orden cancelada por MercadoLibre."
                if sorder.meli_status_detail:
                    cancel_msg += " Motivo: %s" % sorder.meli_status_detail
                # meli_cancel_offline: esta pasada promete 0 llamadas a la API. Con
                # mercadolibre_cancel_mode='por_estado_ml' la venta no se decide aca (hace
                # falta la foto fresca); con 'legacy' el comportamiento no cambia.
                sorder.with_context(meli_cancel_offline=True).meli_cancel_with_detail(cancel_msg)
                if sorder.state == "cancel":
                    redrained += 1
                MeliCommit(self)
            except Exception as e:
                _logger.error("_orders_redrain_pending_cancels > error en orden %s: %s",
                              order.order_id, e, exc_info=True)
                MeliRollback(self)

        # `pending` cuenta el backlog COMPLETO (total), no solo la tanda de este ciclo:
        # el numero que le importa a Administracion es cuantas ventas hay en esa situacion,
        # no cuantas alcanzo a mirar el cron.
        pending = total - redrained
        if pending:
            # WARNING, no info: esto es plata facturada contra ventas que MercadoLibre
            # anuló. Si se loguea como información nadie lo mira (nos pasó en el un caso).
            _logger.warning(
                "MELI: %s venta(s) canceladas en MercadoLibre siguen VIVAS en Odoo "
                "(cuenta=%s, ventana=%s dias). Requieren resolver la factura publicada "
                "(habitualmente nota de credito) o configurar "
                "'Accion sobre factura al cancelar pedido'. Filtro en Ventas: "
                "'Cancelado en ML, vivo en Odoo'.",
                pending, (account and account.name) or (company and company.name) or "-",
                redrain_days,
            )
        return {"cancelled": redrained, "pending": pending}

    _MELI_RESYNC_SHIPMENT_PARAM = "meli_oerp.resync_shipment_status"

    def _meli_resync_shipment_enabled(self):
        """un caso - el refresco del estado del envio en orders_resync_status esta prendido
        por defecto; se apaga sin -u con ir.config_parameter
        meli_oerp.resync_shipment_status = 0 (p.ej. si el rate-limit de ML aprieta: suma
        hasta 1 GET /shipments por orden revisada, solo para envios NO terminales)."""
        raw = self.env["ir.config_parameter"].sudo().get_param(self._MELI_RESYNC_SHIPMENT_PARAM, "1")
        return str(raw).strip().lower() not in ("0", "false", "no", "off", "")

    def _meli_apply_shipment_refresh(self, updates):
        """un caso - Escribe el estado nuevo de los envios ({shipment_id: vals}).

        Mismo criterio que _meli_mark_status_checked: cursor PROPIO y corto, no la
        transaccion del cron (MeliCommit es flush: la del cron dura todo el barrido con
        la red adentro). FOR UPDATE SKIP LOCKED + lock_timeout: nunca espera a la
        transaccion del cron ni al import; lo que esta tomado se saltea y se vuelve a
        consultar en la proxima vuelta de la rotacion. Si falla, solo se pierde el
        refresco de este ciclo (se loguea), nunca el cron."""
        if not updates:
            return 0
        applied = 0
        try:
            self.env.flush_all()
            with self.env.registry.cursor() as ship_cr:
                ship_cr.execute("SET LOCAL lock_timeout = '5s'")
                ship_cr.execute(
                    """SELECT id FROM mercadolibre_shipment
                        WHERE id = ANY(%s) FOR UPDATE SKIP LOCKED""",
                    (list(updates),),
                )
                free_ids = [row[0] for row in ship_cr.fetchall()]
                ship_env = api.Environment(ship_cr, self.env.uid, dict(self.env.context, tracking_disable=True))
                Shipment = ship_env["mercadolibre.shipment"]
                for sid in free_ids:
                    Shipment.browse(sid).write(updates[sid])
                    applied += 1
                ship_env.flush_all()
        except Exception as e:
            _logger.warning("orders_resync_status > no se pudo aplicar el estado de %s envios: %s", len(updates), e)
            return 0
        return applied

    def _meli_cancel_api(self, config=None):
        """Cliente de la API de ML para leer la foto de una cancelacion (solo GET).
        meli_oerp_multiple lo pisa para usar el token de la CUENTA de la orden."""
        self.ensure_one()
        config = config or self._get_config()
        company = (config and "company_id" in config._fields and config.company_id) \
            or (config and config._name == "res.company" and config) \
            or ("company_id" in self._fields and self.company_id) or self.env.user.company_id
        meli = self.env['meli.util'].get_new_instance(company)
        if not meli or getattr(meli, "needlogin_state", False):
            return None
        return meli

    def _get_config( self, config=None ):
        
        _logger.info("_get_config from meli_oerp")

        if ("connection_account" in self._fields):
            config = config or (self and self.connection_account and self.connection_account.configuration) or (self and self.company_id)
            return config

        config = config or (self and self.company_id)
        return config

    def orders_get_invoice(self, context=None, meli=None, config=None):
        #_logger.info("orders_get_invoice")
        pass;

    def meli_confirm_ready(self, meli=None, config=None):
        """Versión read-only a nivel de orden ML: indica si la venta está lista
        para confirmar. Devuelve (ready: bool, reason: str).

        Delega en el helper homónimo de la `sale.order` vinculada (donde vive la
        matemática de confirm_ml). Motivos posibles:
          - "Cancelada en MercadoLibre" -> NO es incompleta (ready=True, el llamador
             la excluye usando el flag self.status/meli_status).
          - "Sin pedido de venta (sale.order)" -> orden ML importada sin SO.
          - "Total $0 (sin monto a facturar)" -> amount_total del SO en cero.
          - el mensaje MELI de mismatch (amount_to_invoice vs amount_total) cuando
             el total no coincide fuera de tolerancia.
        """
        self.ensure_one()
        # Cancelada: no es "incompleta", la maneja confirm_ml/cancel aparte.
        if self.status == "cancelled":
            return (True, "")
        so = self.sale_order
        if not so:
            return (False, "Sin pedido de venta (sale.order)")
        # Total 0: la venta no es confirmable (sin monto a facturar). Lo detectamos
        # aquí explícitamente para dar un motivo claro distinto del mismatch.
        if not so.amount_total:
            return (False, "Total $0 (sin monto a facturar): revisar productos/precios")
        ready, reason = so.meli_confirm_ready(meli=meli, config=config)
        if not ready and not reason:
            reason = "Venta incompleta: revisar productos faltantes, impuestos y descuentos"
        return (ready, reason)

    name = fields.Char(string='Order Name',index=True)
    order_id = fields.Char(string='Order Id',index=True)
    pack_id = fields.Char(string='Pack Id',index=True)
    # 26.662: indexado. `_meli_sale_ml_orders` busca por sale_order en cada venta (sin indice
    # leia la tabla entera en cada llamada).
    sale_order = fields.Many2one('sale.order',string="Sale Order",help='Pedido de venta de Odoo', index='btree_not_null')

    # Post-sale buyer messages: how many UNREAD messages this order has in ML.
    # Refreshed from GET /messages/unread (role=seller, tag=post_sale). A count
    # > 0 means the buyer wrote and nobody answered yet. [caso de un cliente]
    meli_unread_messages = fields.Integer(
        string="Mensajes sin leer", default=0, index=True, readonly=True,
        help="Cantidad de mensajes del comprador sin responder en MercadoLibre. "
             "Se actualiza periódicamente desde MercadoLibre.")
    meli_messages_link = fields.Char(
        string="Mensajes en ML", compute="_compute_meli_messages_link",
        help="Enlace a la conversación de esta venta en MercadoLibre.")

    @api.depends('pack_id', 'order_id', 'company_id')
    def _compute_meli_messages_link(self):
        # [caso de un cliente] Centro de mensajes del VENDEDOR, en el dominio del pais de la cuenta.
        # Antes: dominio .com.ar FIJO + path del lado comprador => fuera de Argentina el link
        # llevaba a otro pais y a una pantalla que no es la del vendedor.
        # Formato aportado por el cliente (MLM): vendedores.<dominio>/ventas/nueva/mensajeria/<pack|orden>
        # pack_id cuando la orden es parte de un pack (carrito), si no el order id.
        for o in self:
            ref = o.pack_id or o.order_id
            if not ref:
                o.meli_messages_link = False
                continue
            company = o.company_id or self.env.company
            o.meli_messages_link = "https://vendedores.%s/ventas/nueva/mensajeria/%s" % (
                company._meli_site_domain(), ref)

    @api.model
    def _meli_apply_unread_results(self, results, orders_domain):
        """Given the `results` array from /messages/unread (each item has a
        `resource` like '/packs/<id>/sellers/<seller>' and a `count`), set
        meli_unread_messages on the matching orders. `orders_domain` scopes the
        reset+update to one account so other accounts are not touched. Orders no
        longer in the unread list are reset to 0 (they were answered/read).
        [un caso]"""
        import re as _re
        by_ref = {}
        for item in (results or []):
            if not isinstance(item, dict):
                continue
            m = _re.search(r"/packs/([^/]+)/", item.get("resource") or "")
            if not m:
                continue
            try:
                by_ref[m.group(1)] = int(item.get("count") or 0)
            except (TypeError, ValueError):
                continue
        Orders = self.search(orders_domain)
        touched = 0
        for o in Orders:
            ref = o.pack_id or o.order_id
            new = by_ref.get(str(ref), 0) if ref else 0
            if o.meli_unread_messages != new:
                o.meli_unread_messages = new
                touched += 1
        return touched

    status = fields.Selection( [
        #Initial state of an order, and it has no payment yet.
                                        ("confirmed","Confirmado"),
        #The order needs a payment to become confirmed and show users information.
                                      ("payment_required","Pago requerido"),
        #There is a payment related with the order, but it has not accredited yet
                                    ("payment_in_process","Pago en proceso"),
        #The order has a related payment and it has been accredited.
                                    ("paid","Pagado"),
        #The order has a related partial payment and it has been accredited.
                                    ("partially_paid","Parcialmente Pagado"),
        #The order has not completed by some reason.
                                    ("cancelled","Cancelado"),
        #The order has been invalidated as it came from a malicious buyer.
                                    ("invalid","Invalido: malicious"),
        #The order status is cancelled, but an action is pending to complete the process.
        ("pending_cancel", "Pendiente de cancelar"),

        ("partially_refunded", "Parcialmente reembolsado")
                                    ],
        string='Order Status')

    status_detail = fields.Text(string='Status detail, in case the order was cancelled.')
    date_created = fields.Datetime('Creation date')
    date_closed = fields.Datetime('Closing date')
    # un caso (un cliente) -- ultima vez que orders_resync_status consulto el estado de esta
    # orden en ML. El barrido rota por este campo (asc nulls first) para recorrer
    # la ventana entera en vez de re-consultar siempre las mismas mas viejas.
    meli_status_checked_at = fields.Datetime(string='Estado ML revisado', index=True, copy=False, readonly=True)
    # 26.661 - `last_updated` de ML guardado al procesar la orden: el barrido de importacion
    # (orders_query_iterate) saltea las que ya existen con venta y no cambiaron en ML.
    meli_last_updated = fields.Datetime(string='Ultima actualizacion en ML', copy=False, readonly=True)


    def search_order_order_product(self, operator, value):
        if operator == '!=' and value is False:
            operator = '='
            value = True
        elif operator == '!=' and value is True:
            operator = '='
            value = False
        if operator == '=':
            #name = self.env.context.get('name', False)
            #if name is not False:
            id_list = []
            order_items = []
            if value == True:
                order_items = self.env['mercadolibre.order_items'].search([('product_id','!=',False)], limit=10000)
            else:
                order_items = self.env['mercadolibre.order_items'].search([('product_id','=',False)], limit=10000)

            for item in order_items:
                id_list.append(item.order_id.id)

            return [('id', 'in', id_list)]
        else:
            _logger.error(
                'The field name is not searchable'
                ' with the operator: {}',format(operator)
            )
            return [('id', 'in', [])]

    order_items = fields.One2many('mercadolibre.order_items','order_id',string='Order Items' )

    def _order_product( self ):
        for ord in self:
            ord.order_product = False

            if ord.order_items and ord.order_items[0]:
                ord.order_product = ord.order_items[0].product_id

    order_product = fields.Many2one('product.product',string='Order Product',compute=_order_product, search=search_order_order_product )

    def _order_product_sku( self ):
        for ord in self:
            ord.order_product_sku = ""

            if ord.order_items and ord.order_items[0]:
                ord.order_product_sku = ord.order_items[0].seller_sku or ord.order_items[0].seller_custom_field

    order_product_sku = fields.Char(string='Order Product Sku', compute=_order_product_sku, store=True, index=True )

    def _order_product_iva( self ):
        for ord in self:
            ord.order_product_iva = ""

            if ord.order_items and ord.order_items[0]:
                ord.order_product_iva = ord.order_items[0].order_item_iva

    order_product_iva = fields.Char(string='Order Product IVA', compute=_order_product_iva, store=True, index=True )


    def _order_product_meli_id(self):
        for ord in self:
            ord.order_product_meli_id = None
            ord.order_product_meli_variation_id = None
            item = ord.order_items and ord.order_items[0]
            if item:
                ord.order_product_meli_id = item.order_item_id
                ord.order_product_meli_variation_id = item.order_item_variation_id

    order_product_meli_id = fields.Char(string='Order Product Meli Id', compute=_order_product_meli_id, store=True, index=True )
    order_product_meli_variation_id = fields.Char(string='Order Product Meli Full Id', compute=_order_product_meli_id, store=True, index=True )

    payments = fields.One2many('mercadolibre.payments','order_id',string='Payments' )

    def _payments_shipment_amount(self):
        for mor in self:
            sum = 0
            for pay in mor.payments:
                if pay.status == 'approved':
                    sum+= pay.shipping_amount
            mor.payments_shipment_amount = sum

    payments_shipment_amount = fields.Float(string="Payments Shipment Amount", compute="_payments_shipment_amount" )

    def _ensure_payment_shipping_amounts(self, meli=None, config=None):
        """Chequeo final: si un pago aprobado quedó con shipping_amount=0 porque el
        fetch a MercadoPago falló/expiró en la PRIMERA pasada del import, re-consulta
        el detalle del pago en MP y completa shipping_amount. Evita que la línea de
        envío de la venta quede en 0 hasta un 'Actualizar' manual. Solo re-consulta
        los pagos aprobados que tienen shipping_amount=0 (no agrega llamadas si ya
        está cargado)."""
        for order in self:
            _meli = meli
            if not _meli:
                company = order.company_id or self.env.user.company_id
                _meli = self.env['meli.util'].get_new_instance(company)
            if not _meli or _meli.need_login():
                continue
            for pay in order.payments:
                if pay.status != 'approved' or pay.shipping_amount or not pay.payment_id:
                    continue
                url = "https://api.mercadopago.com/v1/payments/" + str(pay.payment_id)
                try:
                    resp = requests.get(
                        url, params=urlencode({'access_token': _meli.access_token}),
                        headers={'Accept': 'application/json', 'User-Agent': 'Odoo'}, timeout=10)
                except Exception as e:
                    from .meli_secrets import meli_scrub_secrets  # aquí y no arriba: ese archivo hereda modelos que se cargan después
                    _logger.warning("MELI _ensure_payment_shipping_amounts: re-consulta MP del pago %s falló: %s", pay.payment_id, meli_scrub_secrets(str(e)))
                    continue
                if resp is not None and resp.ok:
                    try:
                        data = resp.json() or {}
                    except Exception:
                        data = {}
                    sa = data.get('shipping_amount') or 0.0
                    if sa:
                        pay.shipping_amount = sa
                        _logger.info("MELI: shipping_amount=%s completado en pago %s (order %s) por chequeo final.",
                                     sa, pay.payment_id, order.order_id)

    shipping = fields.Text(string="Shipping")
    # 26.662: indexado. El costo de envio del vendedor busca las ordenes del mismo envio
    # (shipping_id + company_id); shipping_id es casi unico, el indice simple alcanza.
    shipping_id = fields.Char(string="Shipping id", index='btree_not_null')
    shipment = fields.Many2one('mercadolibre.shipment',string='Shipment', index='btree_not_null')
    shipment_logistic_type = fields.Char(string="Logistic Type",index=True)

    fee_amount = fields.Float(string='Fee total amount')
    financing_fee_amount = fields.Float(string='Financing fee amount',help="Financiamiento",default=0.0)
    total_amount = fields.Float(string='Total amount')
    shipping_cost = fields.Float(string='Shipping Cost',help='Gastos de envío')
    shipping_seller_cost = fields.Float(string='Shipping Seller Cost',help='Gastos de envío (Vendedor)')
    shipping_list_cost = fields.Float(string='Shipping List Cost',help='Gastos de envío, costo de lista/interno')
    paid_amount = fields.Float(string='Paid amount',help='Includes shipping cost')
    coupon_amount = fields.Float(string='Coupon amount',help='Descuento',default=0.0)
    discount_seller_amount = fields.Float(string='Discount Seller Amount',help='Monto del descuento absorbido por el vendedor',default=0.0)
    # 26.229: parte del CUPÓN que paga el vendedor (detalles type=coupon de /discounts).
    # Sirve para no imputar dos veces el mismo cupón: si lo paga el vendedor ya está restado en el
    # precio de la línea, y los modos de cupón (product_discount / separate_line) sólo deben
    # reflejar la parte que financia MercadoLibre.
    discount_seller_coupon_amount = fields.Float(string='Cupón a cargo del vendedor',help='Parte del cupón que absorbe el vendedor (desde /orders/{id}/discounts, type=coupon)',default=0.0)
    currency_id = fields.Char(string='Currency')
    buyer =  fields.Many2one( "mercadolibre.buyers","Buyer")
    buyer_billing_info = fields.Text(string="Billing Info")
    billing_partner_id = fields.Many2one("res.partner", string="Contacto de facturación de la orden", readonly=True, copy=False,
        help="Contacto con los datos fiscales que Mercado Libre informó para esta orden.")
    billing_doc_number = fields.Char(string="Documento de facturación de la orden", readonly=True, copy=False)
    seller = fields.Text( string='Seller Name' )
    tags = fields.Text(string="Tags")
    context = fields.Char(string="Context",index=True)
    pack_order = fields.Boolean(string="Order Pack (Carrito)")
    catalog_order = fields.Boolean(string="Order From Catalog")
    company_id = fields.Many2one("res.company",string="Company")
    seller_id = fields.Many2one("res.users",string="Seller")

    shipment_status = fields.Char(string="Shipment Status",related="shipment.status",index=True)
    shipment_substatus = fields.Char(string="Shipment SubStatus",related="shipment.substatus",index=True)

    _unique_order_id = versions.UniqueIndex('order_id', message='Meli Order id already exists!')
    _sql_constraints = versions.sql_constraints_if_no_unique_index([
        ('unique_order_id', 'order_id', 'Meli Order id already exists!'),
    ])


class mercadolibre_order_items(models.Model):
    _name = "mercadolibre.order_items"
    _description = "Producto pedido en MercadoLibre"

    posting_id = fields.Many2one("mercadolibre.posting",string="Posting",index=True)
    product_id = fields.Many2one("product.product",string="Product",help="Product Variant",index=True)
    order_id = fields.Many2one("mercadolibre.orders",string="Order",index=True)
    order_item_id = fields.Char(string='Item Id',index=True)
    order_item_iva = fields.Char(string='Item IVA',index=True)
    order_item_variation_id = fields.Char(string='Item Variation Id',index=True)
    order_item_title = fields.Char(string='Item Title',index=True)
    order_item_category_id = fields.Char(string='Item Category Id',index=True)
    unit_price = fields.Char(string='Unit price',index=True)
    full_unit_price = fields.Float(string='Full Unit price',index=True)
    quantity = fields.Integer(string='Quantity',index=True)
    currency_id = fields.Char(string='Currency',index=True)
    seller_sku = fields.Char(string='SKU',index=True)
    seller_custom_field = fields.Char(string='seller_custom_field',index=True)
    sale_fee = fields.Float(string="Sale Fee",index=True)

    # Surtido multi-almacén: la orden ML trae el depósito logístico de origen a
    # nivel ítem en Item['stock'] = {store_id, node_id}. Se persiste por línea para
    # rutear la entrega al warehouse/ubicación Odoo mapeado en
    # mercadolibre.account.stock_location (network_node_id <- node_id ; meli_store_id <- store_id).
    meli_stock_node_id = fields.Char(string='ML Stock Node ID', index=True,
        help='Network node del depósito ML de origen de esta línea (Item.stock.node_id, ej: MXP4397768091).')
    meli_stock_store_id = fields.Char(string='ML Stock Store ID', index=True,
        help='Store id del depósito ML de origen de esta línea (Item.stock.store_id).')


class mercadolibre_payments(models.Model):
    _name = "mercadolibre.payments"
    _description = "Pagos en MercadoLibre"

    order_id = fields.Many2one("mercadolibre.orders",string="Order", index='btree_not_null')
    payment_id = fields.Char('Payment Id')
    transaction_amount = fields.Float('Transaction Amount')
    total_paid_amount = fields.Float('Total Paid Amount')
    currency_id = fields.Char(string='Currency')
    status = fields.Char(string='Payment Status')
    date_created = fields.Datetime('Creation date')
    date_last_modified = fields.Datetime('Modification date')
    mercadopago_url = fields.Char(string="MercadoPago Payment Url")
    full_payment = fields.Text(string="MercadoPago Payment Details")

    fee_amount = fields.Float('Fee Amount')
    shipping_amount = fields.Float('Shipping Amount')
    shipping_seller_cost = fields.Float('Shipping Seller Cost')
    taxes_amount = fields.Float('Taxes Amount')

    financing_fee_amount = fields.Float('Financing fee amount')

    # Payment method details (from MercadoPago API response)
    payment_method_id = fields.Char(string='Payment Method ID')  # visa, master, amex, account_money, etc.
    payment_type = fields.Char(string='Payment Type')  # credit_card, debit_card, account_money, ticket, etc.
    installments = fields.Integer(string='Installments')
    installment_amount = fields.Float(string='Installment Amount')
    operation_type = fields.Char(string='Operation Type')  # regular_payment
    date_approved = fields.Datetime(string='Date Approved')
    authorization_code = fields.Char(string='Authorization Code')
    card_first_six_digits = fields.Char(string='Card First Six Digits')
    card_last_four_digits = fields.Char(string='Card Last Four Digits')
    statement_descriptor = fields.Char(string='Statement Descriptor')
    coupon_amount = fields.Float(string='Coupon Amount')
    overpaid_amount = fields.Float(string='Overpaid Amount')
    payer_id = fields.Char(string='Payer ID')
    issuer_id = fields.Char(string='Issuer ID')
    marketplace_fee = fields.Float(string='Marketplace Fee')

    def _get_config( self, config=None ):
        config = config or (self and self.order_id and self.order_id._get_config(config=config))
        return config

class mercadolibre_buyers(models.Model):
    _name = "mercadolibre.buyers"
    _description = "Compradores en MercadoLibre"

    name = fields.Char(string='Name',index=True)
    buyer_id = fields.Char(string='Buyer ID',index=True)
    nickname = fields.Char(string='Nickname',index=True)
    email = fields.Char(string='Email',index=True)
    phone = fields.Char( string='Phone')
    alternative_phone = fields.Char( string='Alternative Phone')
    first_name = fields.Char( string='First Name',index=True)
    last_name = fields.Char( string='Last Name',index=True)
    billing_info = fields.Char( string='Billing Info')

    billing_info_doc_type = fields.Char( string='Billing Info Doc Type')
    billing_info_doc_number = fields.Char( string='Billing Info Doc Number')
    billing_info_tax_type = fields.Char( string='Billing Info Tax Type')

    billing_info_business_name = fields.Char( string='Billing Info Business Name')
    billing_info_street_name = fields.Char( string='Billing Info Street Name')
    billing_info_street_number = fields.Char( string='Billing Info Street Number')
    billing_info_city_name = fields.Char( string='Billing Info City Name')
    billing_info_state_name = fields.Char( string='Billing Info State Name')
    billing_info_zip_code = fields.Char( string='Billing Info Zip Code')

    billing_info_economic_activity = fields.Char(string='Billing Info Economic Activity')
    billing_info_neighborhood = fields.Char(string='Billing Info Neighborhood')
    billing_info_vat_discriminating_billing = fields.Char(string='Billing Info Vat Discriminating Billing')
    billing_info_invoice_type = fields.Char(string='Billing Info Invoice Type')

    _unique_buyer_id = versions.UniqueIndex('buyer_id', message='Meli Buyer id already exists!')
    _sql_constraints = versions.sql_constraints_if_no_unique_index([
        ('unique_buyer_id', 'buyer_id', 'Meli Buyer id already exists!'),
    ])

class mercadolibre_orders_update(models.TransientModel):
    _name = "mercadolibre.orders.update"
    _description = "Update Order"

    def order_update(self, context=None):
        context = context or self.env.context

        warningobj = self.env['meli.warning']
        orders_obj = self.env['mercadolibre.orders']
        sorders_obj = self.env['sale.order']

        if ("active_model" in context and context["active_model"]=="mercadolibre.orders"):
            orders_ids = ('active_ids' in context and context['active_ids']) or []

        if ("active_model" in context and context["active_model"]=="sale.order"):
            orders_ids = []
            sorders_ids = ('active_ids' in context and context['active_ids']) or []
            for soid in sorders_ids:
                sorder = sorders_obj.browse(soid)
                if sorder and sorder.meli_order:
                    orders_ids.append(sorder.meli_order.id)


        Autocommit(self, False)
        rets = []
        try:

            for order_id in orders_ids:

                #_logger.info(order_update: %s " % (order_id) )

                order = orders_obj.browse(order_id)
                ret = order.orders_update_order()
                #_logger.info("order_update ret:"+str(ret))
                if ret and type(ret)==dict and 'name' in ret:
                    rets.append(ret)
                if ret and len(ret) and type(ret)==list and ret[0] and "error" in ret[0]:
                    rets.append(ret[0])
        except Exception as e:
            _logger.info("order_update > Error actualizando ordenes")
            _logger.error(e, exc_info=True)
            MeliRollback( self )

        #Add warning with all filters errors:
        if rets and len(rets)>0:
            #return warning.
            return warningobj.info( title='MELI WARNING', message = "update order errors: "+str(len(rets)), message_html = str(rets))

        return {}


class mercadolibre_orders_update_invoice(models.TransientModel):
    _name = "mercadolibre.orders.update.invoice"
    _description = "Update Order Invoice"

    def order_update_invoice(self, context=None):
        context = context or self.env.context
        orders_ids = ('active_ids' in context and context['active_ids']) or []
        orders_obj = self.env['mercadolibre.orders']

        Autocommit(self, False)
        try:

            for order_id in orders_ids:

                #_logger.info("order_update: %s " % (order_id) )

                order = orders_obj.browse(order_id)
                #order.orders_update_order()
                if order:
                    order.orders_get_invoice()

        except Exception as e:
            _logger.info("order_update > Error actualizando factura ordenes")
            _logger.error(e, exc_info=True)
            MeliRollback( self )

        return {}

class sale_order_cancel_wiz_meli(models.TransientModel):
    _name = "sale.order.cancel.wiz.meli"
    _description = "Cancel Order"

    cancel_blocked = fields.Boolean(string="Desbloquear y Cancelar", default=True)

    def cancel_order(self, context=None):
        context = context or self.env.context
        orders_ids = ('active_ids' in context and context['active_ids']) or []
        orders_obj = self.env['sale.order']

        Autocommit(self, False)
        try:

            for order_id in orders_ids:

                #_logger.info("cancel_order: %s " % (order_id) )

                order = orders_obj.browse(order_id)
                is_locked = (order and order.state in ["done"]) or ("locked" in order._fields and order.locked)
                # un caso: por _meli_action_cancel(), que fuerza disable_cancel_warning=True y
                # verifica el estado. Con la constante en False este wizard tampoco cancelaba
                # nada: devolvía el wizard del core y se lo comía el `for`.
                if (is_locked and self.cancel_blocked):
                    order.action_unlock()
                    if not order._meli_action_cancel():
                        _logger.warning("cancel_order: la venta %s no quedó cancelada", order.name)

                if (order and order.state in ["draft","sale","sent"]) and not is_locked:
                    if not order._meli_action_cancel():
                        _logger.warning("cancel_order: la venta %s no quedó cancelada", order.name)

        except Exception as e:
            #_logger.info("order_update > Error cancelando ordenes")
            _logger.error(e, exc_info=True)
            MeliRollback( self )

        return {}
