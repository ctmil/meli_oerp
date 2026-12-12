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

from odoo import models, fields, api
from odoo.tools.translate import _

import pdb
import logging
_logger = logging.getLogger(__name__)

import hashlib
import re
import math
import requests
import base64
import json
import ast   # [un caso] para leer `meli_attributes_input` cuando viene como repr de Python
import mimetypes
from urllib.request import urlopen

from datetime import datetime

from .meli_oerp_config import *

import string
if (not ('replace' in string.__dict__)):
    string = str

from . import versions
from .versions import *
from .sku_token import meli_sku_token_pick, like_escape as _meli_like_escape, RESULT_AMBIGUOUS_TOKENS, RESULT_AMBIGUOUS_PRODUCT

from html.parser import HTMLParser


_MELI_PRODUCT_DOMAINS = {
    'MLB': 'https://produto.mercadolivre.com.br',
    'MLA': 'https://articulo.mercadolibre.com.ar',
    'MLM': 'https://articulo.mercadolibre.com.mx',
    'MCO': 'https://articulo.mercadolibre.com.co',
    'MPE': 'https://articulo.mercadolibre.com.pe',
    'MLC': 'https://articulo.mercadolibre.cl',
    'MLU': 'https://articulo.mercadolibre.com.uy',
    'MLV': 'https://articulo.mercadolibre.com.ve',
    'MRD': 'https://articulo.mercadolibre.com.do',
    'MPA': 'https://articulo.mercadolibre.com.pa',
    'MPY': 'https://articulo.mercadolibre.com.py',
    'MEC': 'https://articulo.mercadolibre.com.ec',
    'MBO': 'https://articulo.mercadolibre.com.bo',
}

def _meli_short_permalink(meli_id):
    """URL corta canónica construida directamente desde el meli_id guardado.
    Formato: https://<dominio-pais>/<SITE>-<NUMEROID>
    No requiere llamada a la API."""
    if not meli_id:
        return ''
    k = next((i for i, c in enumerate(meli_id) if c.isdigit()), len(meli_id))
    if k >= len(meli_id):
        return ''
    site = meli_id[:k]
    domain = _MELI_PRODUCT_DOMAINS.get(site, 'https://www.mercadolibre.com')
    return domain + '/' + site + '-' + meli_id[k:]


def _meli_is_valid_gtin(code):
    """¿`code` es un GTIN/EAN/UPC válido para MercadoLibre?

    MercadoLibre acepta como Product Identifier (GTIN) sólo códigos GTIN-8,
    UPC-A (12), EAN-13 (13) o GTIN-14: numéricos, de longitud 8/12/13/14 y con
    dígito verificador correcto (módulo 10, GS1). Un SKU/código interno como
    '<SKU>' NO es un GTIN → devuelve False y NO debe mandarse como GTIN.

    100% defensivo: cualquier entrada no válida devuelve False.
    """
    if not code:
        return False
    try:
        s = str(code).strip()
        if not s.isdigit() or len(s) not in (8, 12, 13, 14):
            return False
        digits = [int(c) for c in s]
        check = digits[-1]
        body = digits[:-1]
        # dígito verificador GS1: pesos 3/1 alternados desde la derecha del cuerpo
        total = 0
        for i, d in enumerate(reversed(body)):
            total += d * (3 if i % 2 == 0 else 1)
        expected = (10 - (total % 10)) % 10
        return expected == check
    except Exception:
        return False


# [26.654] GTIN y EMPTY_GTIN_REASON NO van juntos: si el bloque de atributos trae un GTIN valido, el
# «Motivo de GTIN vacio» (EMPTY_GTIN_REASON, cargado como linea de atributo del producto) sobra y ML
# puede rechazar la publicacion. Sin GTIN valido el bloque queda intacto (comportamiento de siempre).
def _meli_attrs_have_valid_gtin(attributes):
    for a in (attributes or []):
        if isinstance(a, dict) and a.get("id") == "GTIN" and _meli_is_valid_gtin(a.get("value_name")):
            return True
    return False


def meli_drop_empty_gtin_reason(attributes):
    """Lista de atributos sin EMPTY_GTIN_REASON si trae un GTIN valido; si no, la misma lista."""
    if not isinstance(attributes, list) or not _meli_attrs_have_valid_gtin(attributes):
        return attributes
    out = [a for a in attributes if not (isinstance(a, dict) and a.get("id") == "EMPTY_GTIN_REASON")]
    if len(out) != len(attributes):
        _logger.info("MELI GTIN: hay GTIN, no se manda EMPTY_GTIN_REASON (Motivo de GTIN vacio)")
    return out


def meli_body_drop_empty_gtin_reason(body):
    """Aplica `meli_drop_empty_gtin_reason` al body de /items (in place) y a cada variacion. El
    EMPTY_GTIN_REASON del item tambien sale si el item no trae GTIN propio pero TODAS sus variaciones
    traen uno valido. Devuelve el mismo body."""
    if not isinstance(body, dict):
        return body
    vars_ = body.get("variations")
    vars_ok = isinstance(vars_, list) and len(vars_) > 0
    for var in (vars_ if vars_ok else []):
        if isinstance(var, dict) and isinstance(var.get("attributes"), list):
            var["attributes"] = meli_drop_empty_gtin_reason(var["attributes"])
    atts = body.get("attributes")
    if isinstance(atts, list):
        if (not _meli_attrs_have_valid_gtin(atts) and vars_ok
                and all(isinstance(v, dict) and _meli_attrs_have_valid_gtin(v.get("attributes")) for v in vars_)):
            body["attributes"] = [a for a in atts if not (isinstance(a, dict) and a.get("id") == "EMPTY_GTIN_REASON")]
        else:
            body["attributes"] = meli_drop_empty_gtin_reason(atts)
    return body


def _meli_ean13_from_base(base):
    """[un caso] Completa `base` (dígitos) a un EAN-13 válido: recorta/rellena a 12 y calcula el control.

    El dígito verificador NO es opcional: medido contra ML, un EAN de 13 dígitos con el control mal
    vuelve `item.attribute.product_identifier.invalid_format`. Es exactamente lo que pasó con
    7791234567895 (terminaba en 5 y correspondía 8).
    """
    digits = "".join(c for c in str(base or "") if c.isdigit())
    if not digits:
        return None
    digits = digits[:12].ljust(12, "0")
    total = 0
    for i, d in enumerate(reversed(digits)):
        total += int(d) * (3 if i % 2 == 0 else 1)
    return digits + str((10 - (total % 10)) % 10)


def _meli_parse_attributes_input(raw):
    """[un caso] Parsea el campo `meli_attributes_input` -> lista de dicts {'id':..., 'value_name':...}.

    Acepta JSON **y** el `repr` de Python (comillas simples). No es un capricho: el campo hermano
    `meli_attributes` se escribe con `str(attributes)` desde siempre, asi que TODAS las instalaciones
    ya tienen ese formato guardado y la gente copia y pega de ahi. Un parser que solo entienda JSON
    no puede releer lo que el propio conector escribio.

    Devuelve (lista, error_legible). Si no parsea, lista vacia y el motivo -- nunca una excepcion:
    un texto mal escrito no puede tumbar una publicacion sin decir por que.
    """
    if not raw or not str(raw).strip():
        return [], None
    text = str(raw).strip()
    data = None
    for parser in (json.loads, ast.literal_eval):
        try:
            data = parser(text)
            break
        except Exception:
            continue
    if data is None:
        return [], ("No se pudo leer el campo de atributos: no es una lista válida. "
                    "Tiene que verse así: [{'id': 'BRAND', 'value_name': 'Marca'}]")
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, (list, tuple)):
        return [], "El campo de atributos tiene que ser una lista de atributos, no un valor suelto."
    out = []
    for item in data:
        if not isinstance(item, dict):
            return [], ("Cada atributo tiene que ser un bloque con 'id' y 'value_name'. "
                        "Encontré: %s" % (str(item)[:60],))
        att_id = item.get("id") or item.get("att_id")
        value = item.get("value_name", item.get("value"))
        if value is None:
            value = ""
        if not att_id:
            # Atributo PROPIO del vendedor (sin id de ML): {'name': 'Modelos', 'value_name': ...}.
            # En User Products, ML lo usa como selector de la familia (ej. "Modelos" en Estribos).
            if item.get("name"):
                out.append({"name": str(item["name"]).strip(), "value_name": str(value).strip()})
                continue
            return [], "Hay un atributo sin 'id' (ni 'name') en la lista."
        out.append({"id": str(att_id).strip(), "value_name": str(value).strip()})
    return out, None


def _meli_gtin_problem(code):
    """[un caso] Devuelve el MOTIVO por el que `code` no sirve como GTIN, o None si es válido.

    Existe para poder decirle al usuario QUE esta mal, no solo que "no es valido". Distingue los dos
    casos, que se confunden todo el tiempo:
      - no parece un codigo de barras (no numerico, o largo que no es 8/12/13/14) -> tipico SKU interno
      - parece uno pero el DIGITO DE CONTROL no cierra -> tipico tipeo, o codigo inventado a mano
    En el segundo caso decimos cual seria el digito correcto: casi siempre revela el error de tipeo.
    """
    if not code:
        return None
    s_ = str(code).strip()
    if not s_.isdigit():
        return ("'%s' no es un código de barras: tiene caracteres que no son números. "
                "Parece un SKU o código interno, y eso Mercado Libre no lo acepta como GTIN." % s_)
    if len(s_) not in (8, 12, 13, 14):
        return ("'%s' tiene %d dígitos y un código de barras válido tiene 8, 12, 13 o 14 "
                "(GTIN-8, UPC-A, EAN-13 o GTIN-14). Parece un código interno." % (s_, len(s_)))
    digits = [int(c) for c in s_]
    total = 0
    for i, d in enumerate(reversed(digits[:-1])):
        total += d * (3 if i % 2 == 0 else 1)
    expected = (10 - (total % 10)) % 10
    if expected != digits[-1]:
        return ("'%s' tiene el largo correcto pero el dígito verificador no cierra: termina en %d "
                "y debería terminar en %d (el código correcto sería '%s'). Revisá si hay un error de "
                "tipeo; un código inventado a mano casi nunca pasa esta cuenta."
                % (s_, digits[-1], expected, s_[:-1] + str(expected)))
    return None


# [26.445] ML devuelve `family_name: null` en los items que no son de user product. Importarlo
# con str() guardaba el TEXTO 'None' (y str(False) => 'False'); al publicar, ML armaba el titulo
# "None <Color> <Talle>" y moderaba el item por infraccion. Un family_name asi es VACIO: no se
# guarda ni se envia.
MELI_FAMILY_NAME_EMPTY = ('None', 'False')


def meli_family_name_clean(value):
    """family_name utilizable, o False si esta vacio o es el texto 'None'/'False' de un str() viejo."""
    if value is None or value is False:
        return False
    value = str(value).strip()
    if not value or value in MELI_FAMILY_NAME_EMPTY:
        return False
    return value


class MyHTMLParser(HTMLParser):

    full_text = ""

    def handle_starttag(self, tag, attrs):
        #print("Encountered a start tag:", tag)
        self.full_text+= ""

    def handle_endtag(self, tag):
        #print("Encountered an end tag :", tag)
        self.full_text+= " "

    def handle_data(self, data):
        #print("Encountered some data  :", data)
        self.full_text+= str(data)

class product_template(models.Model):

    _inherit = "product.template"

    def _meli_gtin_template_code(self):
        """[26.653] Codigo de barras PADRE de la plantilla (`template_barcode`) si la base tiene ese
        campo (no es del suite: lo agrega un modulo del cliente) y es un GTIN valido; si no, False."""
        self.ensure_one()
        if 'template_barcode' not in self._fields:
            return False
        code = (self.template_barcode or '').strip()
        return code if _meli_is_valid_gtin(code) else False

    #product_origin_id = fields.Many2one('product.template', string='Producto')

    def action_debug_supplierinfo(self):
        """Debug: logs all product.supplierinfo records for this template.
        Kept as a no-op so cached ir.ui.view records referencing this method
        do not break Odoo 19 view validation."""
        for tpl in self:
            suppliers = self.env['product.supplierinfo'].search([
                ('product_tmpl_id', '=', tpl.id)
            ])
            _logger.info("DEBUG supplierinfo for template %s [%s]: %s records",
                         tpl.name, tpl.id, len(suppliers))
            for s in suppliers:
                _logger.info("  supplier id=%s partner=%s price=%.2f",
                             s.id, s.partner_id.name, s.price)

    def write(self, vals):
        """Protect variant_seller_ids from unintended destructive writes.

        When editing a product variant (e.g. setting meli_id), the web client
        may send variant_seller_ids with only destructive commands (delete/replace
        with empty), causing all supplierinfo records to be deleted.
        This override strips those purely destructive commands.
        See: seller_ids and variant_seller_ids are both One2many to the same
        records (product.supplierinfo via product_tmpl_id).
        """
        for field_name in ('variant_seller_ids', 'seller_ids'):
            if field_name in vals:
                cmds = vals[field_name]
                if cmds and not any(
                    isinstance(c, (list, tuple)) and c[0] in (0, 1, 4)
                    for c in cmds
                ):
                    # Only destructive commands (2=delete, 3=unlink, 5=delete all, 6=replace)
                    # with no constructive ones (0=create, 1=update, 4=link).
                    # This is likely an unintended side-effect of the form save.
                    _logger.warning(
                        "Stripping destructive %s commands on template ids=%s: %s",
                        field_name, self.ids, cmds,
                    )
                    del vals[field_name]

        # [caso de un cliente] Propagacion de la CATEGORIA de la plantilla a sus variantes.
        # El body que se manda a ML se arma con product.meli_category (la VARIANTE), y el unico
        # lugar que copiaba plantilla->variante lo hacia solo "si la variante estaba vacia". Con la
        # variante ya cargada (el caso normal: la escribio el alta o la sync desde ML) cambiar la
        # categoria en la plantilla NO llegaba nunca a la publicacion.
        # Criterio: se propaga a las variantes que estaban ALINEADAS con la categoria anterior de la
        # plantilla. Una variante con categoria propia distinta es una eleccion deliberada y se
        # respeta -- eso es poder manejarlas por separado.
        propagate_to = self.env['product.product']
        if 'meli_category' in vals and not self.env.context.get('meli_category_sync'):
            new_categ = vals.get('meli_category')
            for tmpl in self:
                old_categ = tmpl.meli_category.id or False
                if new_categ == old_categ:
                    continue
                for variant in tmpl.product_variant_ids:
                    if (not variant.meli_category) or (variant.meli_category.id == old_categ):
                        propagate_to |= variant

        res = super().write(vals)

        if propagate_to:
            new_categ = vals.get('meli_category')
            propagate_to.with_context(meli_category_sync=True).write({'meli_category': new_categ})
            # Las que YA estan publicadas quedan marcadas: ML todavia tiene la categoria vieja.
            published = propagate_to.filtered(lambda v: v.meli_id)
            if published:
                published.with_context(meli_category_sync=True).write({'meli_category_pending_post': bool(new_categ)})
                _logger.info("meli_category: propagada a %s variante(s), %s publicada(s) quedan "
                             "pendientes de aplicar en ML: %s", len(propagate_to), len(published),
                             published.mapped('meli_id'))
        return res

    @api.onchange('meli_category')
    def _onchange_meli_category_meli(self):
        # [caso de un cliente] Aviso al cambiar la categoria en la plantilla. Un onchange de Odoo solo puede
        # MOSTRAR un warning (no puede preguntar y esperar la respuesta), asi que el mensaje dice
        # exactamente que hacer despues: la casilla "Actualizar Categoría" del wizard de Publicar,
        # que aplica el cambio en ML publicacion por publicacion.
        for tmpl in self:
            published = tmpl.product_variant_ids.filtered(lambda v: v.meli_id)
            if not published or not tmpl.meli_category:
                continue
            return {
                'warning': {
                    'title': "Categoría de Mercado Libre",
                    'message': (
                        "Este producto ya tiene %s publicación(es) en Mercado Libre: %s\n\n"
                        "El cambio de categoría se aplica a las variantes al guardar, pero en Mercado "
                        "Libre la publicación sigue con la categoría anterior hasta que la publiques.\n\n"
                        "Para aplicarla: botón Publicar y marcar la casilla \"Actualizar Categoría\" "
                        "(o Publicar/Actualizar completo, que ahora también la manda).\n\n"
                        "Tené en cuenta que Mercado Libre puede rechazar el cambio: hay categorías que "
                        "exigen atributos que la publicación no tiene (por ejemplo el código universal "
                        "GTIN), y las publicaciones con ventas o de catálogo tienen restricciones "
                        "propias. Si lo rechaza, te mostramos el motivo que devuelve Mercado Libre."
                    ) % (len(published), ", ".join(published.mapped('meli_id')))
                }
            }

    def product_template_post_category( self, context=None, meli=None ):
        # [caso de un cliente] Empuja SOLO la categoria de las publicaciones de la plantilla.
        # Espejo de product_template_post_title: corta y devuelve el error del primer variant que
        # falle (dict con 'error') para que el wizard muestre el motivo que dio ML.
        _logger.info("base product.template: product_template_post_category")
        context = context or self.env.context
        for productT in self:
            for variant in productT.product_variant_ids:
                r = variant.product_post_category(meli=meli)
                if r and isinstance(r, dict) and 'error' in r:
                    return r
        return {}

    def delete_image_product_now(self):
        for record in self:
            if record.product_template_image_ids:
                record.product_template_image_ids.unlink()

    def product_template_post(self):
        product_obj = self.env['product.template']
        company = self.env.user.company_id
        warningobj = self.env['meli.warning']

        meli = self.env['meli.util'].get_new_instance(company)
        if meli.need_login():
            return meli.redirect_login()

        _logger.info("Product Template Post")
        _logger.info(self.env.context)

        custom_context = {}
        force_meli_pub = False
        force_meli_active = False
        if ("force_meli_pub" in self.env.context):
            force_meli_pub = self.env.context.get("force_meli_pub")
            custom_context = { "force_meli_pub": force_meli_pub, "force_meli_active": force_meli_active }
        if ("force_meli_active" in self.env.context):
            force_meli_active = self.env.context.get("force_meli_active")
            custom_context = { "force_meli_pub": force_meli_pub, "force_meli_active": force_meli_active }
        _logger.info(custom_context)

        ret = {}
        posted_products = 0
        for product in self:
            if (product.meli_pub_as_variant):
                _logger.info("Posting as variants")
                #filtrar las variantes que tengan esos atributos que definimos
                #la primera variante que cumple las condiciones es la que publicamos.
                variant_principal = False
                #las condiciones es que los atributos de la variante
                conditions_ok = True
                for variant in product.product_variant_ids:
                    if (variant._conditions_ok() ):
                        variant.meli_pub = True
                        if (variant_principal==False):
                            _logger.info("Posting variant principal:")
                            _logger.info(variant)
                            variant_principal = variant
                            product.meli_pub_principal_variant = variant
                            ret = variant.with_context(custom_context).product_post()
                            if ('name' in ret[0]):
                                return ret[0]
                            posted_products+= 1

                        else:
                            if (variant_principal):
                                ret = variant.with_context(custom_context).product_post_variant(variant_principal)
                                #if ('name' in ret[0]):
                                #    return ret[0]
                                #posted_products+= 1
                    else:
                        _logger.info("No condition met for:"+variant.display_name)
                _logger.info(product.meli_pub_variant_attributes)


            else:
                for variant in product.product_variant_ids:
                    _logger.info("Variant:", variant, variant.meli_pub)
                    if (force_meli_pub==True):
                        variant.meli_pub = True
                    if (variant.meli_pub):
                        _logger.info("Posting variant")
                        ret = variant.with_context(custom_context).product_post()
                        if ('name' in ret[0]):
                            return ret[0]
                        posted_products+= 1
                    else:
                        _logger.info("No meli_pub for:"+variant.display_name)

        if (posted_products==0):
            ret = warningobj.info( title='MELI WARNING', message="Se intentaron publicar 0 productos. Debe forzar las publicaciones o marcar el producto con el campo Meli Publication, debajo del titulo.", message_html="" )

        return ret

    def product_template_update(self, meli_id=None,import_images=True):
        #_logger.info("product.template >> (core) product_template_update meli_id: "+str(meli_id))
        product_obj = self.env['product.template']
        company = self.env.user.company_id
        warningobj = self.env['meli.warning']
        ret = {}

        meli = self.env['meli.util'].get_new_instance(company)
        if meli.need_login():
            return meli.redirect_login()

        _logger.info("Product Template Update")

        for product in self:
            if (product.meli_pub_as_variant and product.meli_pub_principal_variant.id):
                _logger.info("Updating principal variant")
                ret = product.meli_pub_principal_variant.product_meli_get_product(meli_id=meli_id,import_images=import_images)
            else:
                for variant in product.product_variant_ids:
                    _logger.info("Variant:", variant)
                    if (variant.meli_pub):
                        _logger.info("Updating variant")
                        ret = variant.product_meli_get_product(meli_id=meli_id,import_images=import_images)
                        if ('name' in ret):
                            return ret

        return ret

    def _meli_template_variant(self):
        """Return the variant that carries the ML publication (meli_id lives on
        product.product, NOT on product.template)."""
        self.ensure_one()
        return self.product_variant_ids.filtered("meli_id")[:1]

    def _meli_backfill_get_accounts(self):
        """Hook: list the ML "accounts" to back-fill from. Each entry is a dict:
          'key'     unique str id for the account,
          'meli'    a logged-in meli.util instance (its own token),
          'company' res.company for owner preference (may be empty),
          'source'  the record able to list its own item ids via
                    fetch_list_meli_ids(meli=...).

        Base = single-account layout: one entry per ML-configured res.company
        (seller_id + token live on the company). meli_oerp_multiple overrides
        this to iterate mercadolibre.account, where the tokens actually live in
        multi-account setups (the companies there have seller_id/token=False)."""
        util = self.env['meli.util']
        accounts = []
        ml_companies = self.env['res.company'].search([('mercadolibre_seller_id', '!=', False)])
        for company in ml_companies:
            meli = util.get_new_instance(company)
            if meli and not meli.need_login():
                accounts.append({'key': 'company-%s' % company.id, 'meli': meli, 'company': company, 'source': company})
            else:
                _logger.warning("MELI backfill: cuenta '%s' sin login, se omite", company.name)
        return accounts

    def _meli_backfill_list_ids(self, account):
        """Hook: return the meli_id (str) list owned by `account` (an entry from
        _meli_backfill_get_accounts). Default uses the source record's
        fetch_list_meli_ids, defined with the same signature both on res.company
        and on mercadolibre.account. NOTE: no longer used by the backfill itself
        (which now resolves ownership by direct per-item fetch, reliable on large
        accounts); kept as an optional fallback / helper for callers that want a
        seller's item list."""
        ids = account['source'].fetch_list_meli_ids(meli=account['meli']) or []
        return [str(m) for m in ids]

    def _meli_backfill_fetch_item(self, meli, meli_id):
        """Fetch a single ML item authenticated with `meli`'s token, proxy-safe.

        Reuses the suite's meli.util instance (`meli.get`), which on clients with
        the proxy rescue routes the request through their http_proxy -- do NOT
        replace this with raw urllib. Returns the item dict on HTTP 200, or None
        when the call fails / is denied (a foreign seller's token yields 403
        access_denied, which we treat as "not this account")."""
        try:
            response = meli.get(
                "/items/" + str(meli_id),
                {'access_token': meli.access_token, 'include_attributes': 'all'},
            )
        except Exception as e:
            _logger.debug("MELI backfill: fetch %s falló en transporte: %s", meli_id, e)
            return None
        if response is None:
            return None
        status = getattr(response, 'status_code', None)
        if status is not None and status != 200:
            return None
        try:
            rjson = response.json()
        except Exception:
            return None
        if not isinstance(rjson, dict) or 'error' in rjson or not rjson.get('id'):
            return None
        return rjson

    def _meli_backfill_notify(self, message, warning=False):
        """Notification shown when the backfill ends. Sticky on purpose: the run
        takes minutes, and a toast that fades is exactly what left users unsure
        whether anything happened at all."""
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': "Traer medidas",
                'message': message,
                'type': 'warning' if warning else 'success',
                'sticky': True,
            },
        }

    def action_meli_backfill_template_fields(self):
        """Backfill the MELI "Plantilla" Char fields (seller package
        dimensions, brand, model, gender) for already-imported products by
        re-reading their ML item.

        DIRECT FETCH per item (no pre-scan). Each product's ML item is fetched
        directly at /items/<meli_id>, probing the token of every logged-in ML
        account (from the overridable _meli_backfill_get_accounts hook; base =
        res.company, meli_oerp_multiple = mercadolibre.account) until one returns
        HTTP 200 -- that is the OWNING account (a foreign seller's token yields
        403 access_denied, so we move on to the next). This replaces the old
        approach that resolved ownership by pre-scanning each seller's full item
        list via fetch_list_meli_ids: on LARGE accounts (e.g. un cliente ~20.8k items)
        that paged listing does NOT cover every item, so many products were left
        untouched. The direct fetch always reaches the item regardless of catalog
        size (verified in prod on an account / item MLA<id>).

        The account that last answered OK is remembered and tried first, so a run
        over one seller's catalog does not re-probe every account for each item;
        the product's own company is preferred next (multi-company). Batch-safe:
        one savepoint per product so a failing item never aborts the whole run.
        Idempotent / overwrite semantics live in _meli_import_template_attributes
        (SELLER_PACKAGE_* overwrite, brand/model/gender fill-empty). Usable as a
        form button and a list action.

        Always ends in a user-facing notification: this runs for minutes over
        thousands of products and used to return silently, so from the UI it was
        indistinguishable from doing nothing (un cliente ticket un caso)."""
        # meli_id lives on the variant (product.product), so filter templates by
        # their variants' meli_id (NOT template.meli_id, which does not exist).
        if self:
            templates = self.filtered(lambda t: any(v.meli_id for v in t.product_variant_ids))
        else:
            templates = self.search([('product_variant_ids.meli_id', '!=', False)])

        # Selected products with no ML link at all: filtered out above, but the
        # user has to hear about them -- picking non-published products and
        # getting "0 updated" is otherwise unexplainable.
        unlinked = len(self) - len(templates) if self else 0

        accounts = self._meli_backfill_get_accounts()
        if not accounts:
            _logger.warning("MELI backfill: no hay cuentas ML logueadas; nada que hacer")
            return self._meli_backfill_notify(
                "No hay ninguna cuenta de MercadoLibre conectada, así que no se pudo traer nada. "
                "Revisá la conexión de la cuenta y volvé a intentar.", warning=True)

        if not templates:
            _logger.info("MELI backfill plantilla: ningún producto seleccionado está vinculado a ML")
            return self._meli_backfill_notify(
                ("Ninguno de los %s productos seleccionados está vinculado a una publicación de "
                 "MercadoLibre, así que no hay medidas para traer." % unlinked) if self else
                "No hay ningún producto vinculado a una publicación de MercadoLibre.",
                warning=True)

        # Remember which account owned the previous item to try it first (items
        # of one seller tend to come in runs); the product's own company is the
        # next preference. No pre-scan of fetch_list_meli_ids here.
        last_ok_key = [None]

        def _ordered_accounts(template):
            cand = template.company_id

            def _rank(a):
                if last_ok_key[0] and a['key'] == last_ok_key[0]:
                    return 0
                if cand and a.get('company') and a['company'].id == cand.id:
                    return 1
                return 2
            return sorted(accounts, key=_rank)

        def _fetch_item(meli_id, template):
            for a in _ordered_accounts(template):
                rjson = self._meli_backfill_fetch_item(a['meli'], meli_id)
                if rjson is not None:
                    last_ok_key[0] = a['key']
                    return rjson
            return None

        total = len(templates)
        done = ok = errors = skipped = 0
        _logger.info("MELI backfill plantilla: starting for %s templates (%s cuentas ML)", total, len(accounts))
        for template in templates:
            done += 1
            variant = template._meli_template_variant()
            meli_id = variant.meli_id if variant else False
            if not meli_id:
                skipped += 1
                continue
            try:
                with self.env.cr.savepoint():
                    rjson = _fetch_item(meli_id, template)
                    if not rjson:
                        errors += 1
                        _logger.warning("MELI backfill: item %s no respondió 200 con ninguna cuenta ML, se omite", meli_id)
                        continue
                    variant._meli_import_template_attributes(template, rjson)
                    ok += 1
            except Exception as e:
                errors += 1
                _logger.error("MELI backfill error on template %s (meli_id=%s): %s", template.id, meli_id, e, exc_info=True)
            if done % 50 == 0:
                _logger.info("MELI backfill progress: %s/%s (ok=%s, errors=%s)", done, total, ok, errors)
        _logger.info("MELI backfill plantilla: finished %s/%s (ok=%s, errors=%s, skipped=%s)",
                     done, total, ok, errors, skipped)

        # unlinked (never had an ML link) and skipped (link on the template but
        # not on the variant) are the same story for the user: "no había de dónde
        # traerlas". Keep them apart in the log, together on screen.
        omitted = unlinked + skipped
        parts = ["%s producto(s) actualizado(s) con los datos de MercadoLibre" % ok]
        if omitted:
            parts.append("%s sin publicación vinculada (se omitieron)" % omitted)
        if errors:
            parts.append("%s no se pudieron leer de MercadoLibre (ver el registro del servidor)" % errors)
        return self._meli_backfill_notify(". ".join(parts) + ".", warning=bool(errors) or not ok)

    def _collect_and_upload_images_for_meli(self, meli=None, config=None):
        """
        Recolecta y sube todas las imagenes del template y sus variantes a MercadoLibre.

        Prioridad de imagenes (garantiza que cada variante tenga su imagen principal):
        1. Imagen principal de cada variante que sea propia (image_variant_1920)
        2. Imagen principal del template (image_1920)
        3. Imagenes adicionales del template (product_template_image_ids)
        4. Imagenes adicionales de variantes (product_variant_image_ids)

        El recorte a MAX_PICTURES se aplica al final, asi las imagenes principales
        de cada variante siempre quedan incluidas.

        Retorna un diccionario con:
        - 'all_pic_ids': lista de todos los IDs de imagenes subidas
        - 'template_pic_ids': lista de IDs de imagenes del template
        - 'variant_pic_map': dict variant.id -> lista de IDs especificos de esa variante
        - 'all_pictures': lista de dicts {'id': meli_id} para body["pictures"]
        """
        self.ensure_one()
        product_tmpl = self
        company = self.env.user.company_id
        config = config or company

        MAX_PICTURES = 10

        all_pic_ids = []
        all_pictures = []
        template_pic_ids = []
        variant_pic_map = {}  # variant.id -> [pic_ids]

        # Recolectar imagenes en 4 listas separadas por prioridad
        priority_1_variant_main = []   # Imagen principal propia de cada variante
        priority_2_template_main = []  # Imagen principal del template
        priority_3_template_extra = [] # Imagenes adicionales del template
        priority_4_variant_extra = []  # Imagenes adicionales de variantes

        # PRIORIDAD 1: Imagen principal de cada variante que sea propia
        for variant in product_tmpl.product_variant_ids:
            if hasattr(variant, 'image_variant_1920') and variant.image_variant_1920:
                priority_1_variant_main.append((b64_of_binary(variant.image_variant_1920), 'variant_main', variant.id))

        # PRIORIDAD 2: Imagen principal del template
        if product_tmpl.image_1920:
            priority_2_template_main.append((b64_of_binary(product_tmpl.image_1920), 'template_main', None))

        # PRIORIDAD 3: Imagenes adicionales del template
        tpl_image_ids = template_image_ids(product_tmpl)
        if tpl_image_ids:
            for img in tpl_image_ids:
                img_data = get_image_full(img)
                if img_data:
                    priority_3_template_extra.append((img_data, 'template_extra', None))

        # PRIORIDAD 4: Imagenes adicionales de variantes (product_variant_image_ids)
        for variant in product_tmpl.product_variant_ids:
            var_images = variant_image_ids(variant)
            if var_images:
                for img in var_images:
                    img_data = get_image_full(img)
                    if img_data:
                        priority_4_variant_extra.append((img_data, 'variant_extra', variant.id))

        # Concatenar en orden de prioridad
        images_to_upload = (priority_1_variant_main
                          + priority_2_template_main
                          + priority_3_template_extra
                          + priority_4_variant_extra)

        _logger.info("MELI Images collected: %d variant_main, %d template_main, %d template_extra, %d variant_extra = %d total",
                     len(priority_1_variant_main), len(priority_2_template_main),
                     len(priority_3_template_extra), len(priority_4_variant_extra),
                     len(images_to_upload))

        # Limitar a MAX_PICTURES (las de menor prioridad se recortan primero)
        if len(images_to_upload) > MAX_PICTURES:
            _logger.warning("MELI Images: Limitando de %d a %d imagenes (se recortan las de menor prioridad)",
                          len(images_to_upload), MAX_PICTURES)
            images_to_upload = images_to_upload[:MAX_PICTURES]

        # Subir todas las imagenes a MercadoLibre
        for img_data, source_type, variant_id in images_to_upload:
            try:
                imagebin = base64.b64decode(img_data)
                files = {'file': ('image.jpg', imagebin, "image/jpeg")}
                response = meli.upload("/pictures", files, {'access_token': meli.access_token})
                rjson = response and response.json()

                if rjson and 'id' in rjson:
                    meli_img_id = rjson['id']
                    all_pic_ids.append(meli_img_id)
                    all_pictures.append({'id': meli_img_id})

                    if source_type in ('template_main', 'template_extra'):
                        template_pic_ids.append(meli_img_id)
                    elif source_type in ('variant_main', 'variant_extra') and variant_id:
                        if variant_id not in variant_pic_map:
                            variant_pic_map[variant_id] = []
                        variant_pic_map[variant_id].append(meli_img_id)

                    _logger.info("MELI Image uploaded: %s (source: %s, variant: %s)", meli_img_id, source_type, variant_id)
                elif rjson and 'error' in rjson:
                    _logger.error("MELI Image upload error: %s", rjson)
            except Exception as e:
                _logger.error("Error uploading image to MELI: %s", str(e))

        return {
            'all_pic_ids': all_pic_ids,
            'all_pictures': all_pictures,
            'template_pic_ids': template_pic_ids,
            'variant_pic_map': variant_pic_map,
        }

    def _get_variation_picture_ids(self, variant, image_data):
        """
        Determina los picture_ids que debe usar una variante en MercadoLibre.

        Logica:
        - Si la variante tiene imagenes propias, usar esas primero + imagenes del template
        - Si no tiene imagenes propias, usar solo imagenes del template

        @param variant: product.product record
        @param image_data: dict retornado por _collect_and_upload_images_for_meli
        @return: lista de picture_ids para esta variante (max 10)
        """
        pic_ids = []

        # Primero las imagenes especificas de la variante
        variant_pics = image_data.get('variant_pic_map', {}).get(variant.id, [])
        pic_ids.extend(variant_pics)

        # Luego las imagenes del template
        template_pics = image_data.get('template_pic_ids', [])
        for tpl_pic in template_pics:
            if tpl_pic not in pic_ids:
                pic_ids.append(tpl_pic)

        # Limitar a 10 por variante
        return pic_ids[:10]

    def _variations(self, meli=None, config=None, template_pic_ids=None, image_data=None):
        """
        Genera las variaciones del producto para publicar en MercadoLibre.

        @param template_pic_ids: Lista de IDs de imagenes del template (modo legacy).
        @param image_data: Dict retornado por _collect_and_upload_images_for_meli.
                          Si se proporciona, se usara para asignar imagenes especificas
                          a cada variante segun su color/atributo.
        """
        # Determinar idioma del conector para leer traducciones correctas de atributos
        _COUNTRY_LANG_MAP = {
            'BR': 'pt_BR', 'AR': 'es_AR', 'MX': 'es_MX', 'CO': 'es_CO',
            'CL': 'es_CL', 'PE': 'es_PE', 'UY': 'es_UY', 'VE': 'es_VE',
            'EC': 'es_EC', 'BO': 'es_BO', 'PY': 'es_PY',
        }
        _meli_lang = None
        if config and 'country_id' in config._fields and config.country_id:
            _meli_lang = _COUNTRY_LANG_MAP.get(config.country_id.code)
        if not _meli_lang and config and 'company_id' in config._fields and config.company_id:
            _meli_lang = config.company_id.partner_id.lang

        variations = False
        for product_tmpl in self:
            for variant in product_tmpl.product_variant_ids:
                if ( variant._conditions_ok() ):
                    variant.meli_pub = True

                    #COMBINACIONES: Color, Talle, etc...
                    var = variant._combination(lang=_meli_lang)
                    var_pics = []
                    var_pics_full = []

                    var_info = var
                    if (var):
                        if (variations==False):
                            variations = []

                        # Nuevo sistema: usar image_data para asignar imagenes especificas por variante
                        if image_data:
                            var_pics = product_tmpl._get_variation_picture_ids(variant, image_data)
                        # Sistema legacy: usar template_pic_ids para todas las variantes
                        elif template_pic_ids:
                            var_pics = template_pic_ids[:10]  # Max 10 por variacion
                        else:
                            #IMAGENES POR VARIANTE (comportamiento original)
                            variant.product_meli_upload_image(meli=meli,config=config)
                            var_multi_images_ids = variant.product_meli_upload_multi_images(meli=meli,config=config)

                            var_pics.append(variant.meli_imagen_id)
                            var_pics_full.append({ 'id': variant.meli_imagen_id })
                            if (var_multi_images_ids):
                                for pic in var_multi_images_ids:
                                    if pic and 'id' in pic:
                                        var_pics.append(pic['id'])
                                        var_pics_full.append({ 'id': pic['id']})
                            # Limit variation pictures to 10 (MercadoLibre API limit per variation)
                            if var_pics and len(var_pics) > 10:
                                var_pics = var_pics[:10]
                        var_pics and var.update({"picture_ids": var_pics})

                        #ATRIBUTOS POR VARIANTE (SKU; GTIN, etc...)
                        var_attributes = variant._update_sku_attribute( attributes=("attributes" in var and var["attributes"]),
                                                                        set_sku=config.mercadolibre_post_default_code,
                                                                        set_barcode=config.mercadolibre_post_barcode,
                                                                        var_info=var_info)
                        var_attributes and var.update({"attributes": var_attributes })

                        #STOCK POR VARIANTE
                        var.update({"available_quantity": variant and variant.meli_available_quantity})


                        variations.append(var)

        return variations


    def product_template_stats(self):

        for product in self:
            _pubs = ""
            _stats = ""
            for variant in product.product_variant_ids:
                if (variant.meli_pub):
                    if ( (variant.meli_status=="active" or variant.meli_status=="paused") and variant.meli_id):
                        ml_full_status = variant.meli_status
                        if (variant.meli_sub_status):
                            ml_full_status+= ' ('+str(variant.meli_sub_status)+')'
                        if (len(_pubs)):
                            _pubs = _pubs + "|" + variant.meli_id + ":" + ml_full_status
                        else:
                            _pubs = variant.meli_id + ":" + ml_full_status

                        if (variant.meli_status=="active"):
                            _stats = "active"

                        if (_stats == "" and variant.meli_status=="paused"):
                            _stats = "paused"

            product.meli_publications = _pubs
            product.meli_variants_status = _stats

        return {}

    def search_template_stats(self, operator, value):
        _logger.info("search_template_stats")
        _logger.info(operator)
        _logger.info(value)
        if operator == 'ilike':
            #name = self.env.context.get('name', False)
            #if name is not False:
            id_list = []
            _logger.info(self.env.context)
            #name = self.env.context.get('name', False)
            products = self.env['product.template'].search([], limit=10000)
            if (value):
                for p in products:
                    if (value in p.meli_publications):
                        id_list.append(p.id)

            return [('id', 'in', id_list)]
        else:
            _logger.error(
                'The field name is not searchable'
                ' with the operator: {}',format(operator)
            )

    def product_meli_block( self ):
        for product_tmpl in self:
            product_tmpl.meli_update_stock_blocked = True;
            for product in product_tmpl.product_variant_ids:
                product.meli_update_stock_blocked = True;

    def product_meli_unblock( self ):
        for product_tmpl in self:
            product_tmpl.meli_update_stock_blocked = False;
            for product in product_tmpl.product_variant_ids:
                product.meli_update_stock_blocked = False;

    def action_meli_pause(self):
        for product in self:
            product.product_meli_block()
            for variant in product.product_variant_ids:
                if (variant.meli_pub):
                    variant.product_meli_status_pause()
        return {}


    def action_meli_activate(self):

        for product in self:
            product.product_meli_unblock()
            for variant in product.product_variant_ids:
                if (variant.meli_pub):
                    variant.product_meli_status_active()
        return {}


    def action_meli_close(self):
        for product in self:
            for variant in product.product_variant_ids:
                if (variant.meli_pub):
                    variant.product_meli_status_close()
        return {}


    def action_meli_delete(self):
        for product in self:
            for variant in product.product_variant_ids:
                if (variant.meli_pub):
                    variant.product_meli_delete()
        return {}

    @api.onchange('meli_pub')
    def _onchange_meli_pub( self ):
        product = self
        _logger.info("_onchange_meli_pub meli_pub:"+str(product))
        for product in self:
            _logger.info("onchange meli_pub:"+str(product))
            #product = self._origin
            #product = self
            for variant in product.product_variant_ids:
                _logger.info("onchange meli_pub variant before::"+str(variant.meli_pub))
                variant.write({'meli_pub':product.meli_pub})

    def get_title_for_meli(self):
        return self.name

    def get_title_for_category_predictor(self):
        return self.name

    def get_price_for_category_predictor(self):
        pricelist = self._get_pricelist_for_meli()
        if pricelist:
            return get_price_from_pl( pricelist, self, 1.0 )[pricelist.id]
        else:
            return 1.0

    def action_category_predictor(self):
        self.ensure_one()
        warning_model = self.env['meli.warning']

        meli_categ, rjson = self._get_meli_category_from_predictor()
        if meli_categ:
            action = {
                'name': 'Categorías posibles',
                'view_mode': 'form',
                'res_model': 'meli.consult.category.wizard',
                'type': 'ir.actions.act_window',
                'context': {'default_product_tmpl_id': self.id, 'default_categories_meli': meli_categ.ids},
                'target': 'new'
            }

            return action
        # if meli_categ:
        #     self.meli_category = meli_categ.id
        #     return warning_model.info( title='MELI WARNING', message="CATEGORY PREDICTOR", message_html="Categoria sugerida: %s" % meli_categ.name)

        message_html = ''
        if rjson and len(rjson):
            for rama in rjson:
                _logger.info(rama)
                message_html+="<br/><br/>"+str(rama)

        return warning_model.info( title='MELI WARNING', message="CATEGORY PREDICTOR", message_html=message_html)

    def _get_meli_category_from_predictor(self):
        self.ensure_one()
        meli_util_model = self.env['meli.util']
        meli = meli_util_model.get_new_instance()
        vals = [{
            'title': self.get_title_for_category_predictor(),
            'price': self.get_price_for_category_predictor(),
        }]
        #response = meli.post("/sites/"+self.env.user.company_id._get_ML_sites()+"/category_predictor/predict", vals)
        url = "/sites/"+self.env.user.company_id._get_ML_sites()+"/domain_discovery/search?q="+self.get_title_for_category_predictor()
        _logger.info(url)
        response = meli.get(url, {'access_token': meli.access_token})  # un caso: token por header, no en la URL (que además se logueaba)
        rjson = response.json()
        meli_categ = self.env['mercadolibre.category'].sudo()
        _logger.info(rjson)
        _logger.info(isinstance(rjson, list))
        # FIX un caso (perf): SÓLO sugerir. Limitamos a las 3 primeras opciones de domain_discovery
        # e importamos en modo LIVIANO (predict_only=True): id+nombre, sin atributos ni árbol.
        # La hidratación completa (atributos/chart) se hace al SELECCIONAR (wizard.apply_category).
        _MAX_PREDICTOR_SUGGESTIONS = 3
        if rjson and isinstance(rjson, list):
            for data in rjson[:_MAX_PREDICTOR_SUGGESTIONS]:
                if "category_id" in data:
                    #_logger.info("Take first suggestion")
                    meli_categ += self.env['mercadolibre.category'].import_category(data['category_id'], meli=meli, predict_only=True )
                    if (meli_categ==None):
                        _logger.info("Import category failed.")
        return meli_categ, rjson

    def _get_pricelist_for_meli(self):
        pricelist = self.env.user.company_id.mercadolibre_pricelist
        if not pricelist:
            pricelist = self.env['product.pricelist'].search([
                ('currency_id','=',self.env.user.company_id.mercadolibre_currency),
                ('website_id','!=',False),
            ], limit=1)
        if not pricelist:
            pricelist = self.env['product.pricelist'].search([], limit=1)
        return pricelist

    def update_meli_ids(self):
        for tpl in self:
            ml_ids = ""
            coma = ""
            for p in tpl.product_variant_ids:
                if (p.meli_id and len(p.meli_id)):
                    ml_ids = ml_ids + coma + str(p.meli_id)
                    coma = ","
            tpl.meli_ids = ml_ids

    def product_template_post_stock( self, context=None, meli=None ):
        _logger.info("base product.template: product_template_post_stock")
        custom_context = {}
        context = context or self.env.context
        force_meli_pub = False
        force_meli_active = False
        if ("force_meli_pub" in context):
            force_meli_pub = context.get("force_meli_pub")
            custom_context = { "force_meli_pub": force_meli_pub, "force_meli_active": force_meli_active }
        if ("force_meli_active" in context):
            force_meli_active = context.get("force_meli_active")
            custom_context = { "force_meli_pub": force_meli_pub, "force_meli_active": force_meli_active }
        _logger.info(custom_context)
        res = []
        for productT in self:
            for variant in productT.product_variant_ids:
                r = variant.with_context(custom_context).product_post_stock(meli=meli)
                res.append(r)
        return res

    def product_template_post_price( self, context=None, meli=None ):
        _logger.info("base product.template: product_template_post_price")
        custom_context = {}
        context = context or self.env.context
        force_meli_pub = False
        force_meli_active = False
        if ("force_meli_pub" in context):
            force_meli_pub = context.get("force_meli_pub")
            custom_context = { "force_meli_pub": force_meli_pub, "force_meli_active": force_meli_active }
        if ("force_meli_active" in context):
            force_meli_active = context.get("force_meli_active")
            custom_context = { "force_meli_pub": force_meli_pub, "force_meli_active": force_meli_active }
        _logger.info(custom_context)
        res = []
        for productT in self:
            for variant in productT.product_variant_ids:
                r = variant.with_context(custom_context).product_post_price(meli=meli)
                res.append(r)
        return res

    def product_template_post_title( self, context=None, meli=None ):
        # Empuja SOLO el título (no el producto completo) a MercadoLibre. Espejo de
        # product_template_post_price pero corta y devuelve el error del primer
        # variant que falle (dict con 'error') para que el wizard lo muestre.
        _logger.info("base product.template: product_template_post_title")
        context = context or self.env.context
        for productT in self:
            for variant in productT.product_variant_ids:
                r = variant.product_post_title(meli=meli)
                if r and isinstance(r, dict) and 'error' in r:
                    return r
        return {}

    #name = fields.Char('Name', size=128, required=True, translate=False, index=True)
    meli_title = fields.Char(string='Nombre del producto en Mercado Libre',size=256)
    meli_family_name = fields.Char(string='Nombre de la familia del user product en Mercado Libre',size=256)
    meli_family_id = fields.Char(string='ID de familia ML (user_product_seller)',size=128,index=True)
    meli_description = fields.Text(string='Descripción')
    meli_category = fields.Many2one("mercadolibre.category","Categoría de MercadoLibre", index='btree_not_null')
    meli_buying_mode = fields.Selection( [("buy_it_now","Compre ahora"),("classified","Clasificado")], string='Método de compra')
    meli_price = fields.Char(string='Precio de venta', size=128)
    meli_currency = fields.Selection([("ARS","Peso Argentino (ARS)"),
                                    ("MXN","Peso Mexicano (MXN)"),
                                    ("COP","Peso Colombiano (COP)"),
                                    ("PEN","Sol Peruano (PEN)"),
                                    ("BOB","Boliviano (BOB)"),
                                    ("BRL","Real (BRL)"),
                                    ("CLP","Peso Chileno (CLP)"),
                                    ("CRC","Colon Costarricense (CRC)"),
                                    ("UYU","Peso Uruguayo (UYU)"),
                                    ("VES","Bolivar Soberano (VES)"),
                                    ("PAB","Balboa Panameño (PAB)"),
                                    ("USD","Dolar Estadounidense (USD)")],
                                    string='Moneda')
    meli_condition = fields.Selection([ ("new", "Nuevo"),
                                        ("used", "Usado"),
                                        ("not_specified","No especificado")],
                                        'Condición del producto')
    meli_dimensions = fields.Char( string="Dimensiones del producto", size=128)
    meli_pub = fields.Boolean('Meli Publication',help='MELI Product',index=True)
    meli_master = fields.Boolean('Meli Producto Maestro', help='MELI Product Maestro',index=True)
    meli_warranty = fields.Char(string='Garantía', size=256, help='Garantía del producto. Es obligatorio y debe ser un número seguido por una unidad temporal. Ej. 2 meses, 3 años.')
    meli_listing_type = fields.Selection([("free","Libre"),("bronze","Bronce"),("silver","Plata"),("gold","Oro"),("gold_premium","Gold Premium"),("gold_special","Gold Special/Clásica"),("gold_pro","Oro Pro")], string='Tipo de lista')
    meli_attributes = fields.Text(string='Atributos')

    meli_publications = fields.Text(compute=product_template_stats,string='Publicaciones en ML',search=search_template_stats)
    meli_variants_status = fields.Text(compute=product_template_stats,string='Meli Variant Status')

    meli_pub_as_variant = fields.Boolean('Publicar variantes como variantes en ML',help='Publicar variantes como variantes de la misma publicación, no como publicaciones independientes.')
    meli_pub_variant_attributes = fields.Many2many(prod_att_line, string='Atributos a publicar en ML',help='Seleccionar los atributos a publicar',copy=None)
    meli_pub_principal_variant = fields.Many2one( 'product.product',string='Variante principal',help='Variante principal',copy=None)

    meli_model = fields.Char(string="Modelo [meli]",size=256)
    meli_brand = fields.Char(string="Marca [meli]",size=256)
    meli_stock = fields.Float(string="Cantidad inicial (Solo para actualizar stock)[meli]")

    meli_product_bom = fields.Char(string="Lista de materiales (skux:1,skuy:2,skuz:4) [meli]")

    meli_product_price = fields.Float(string="Precio [meli]")
    meli_product_cost = fields.Float(string="Costo del proveedor [meli]")
    meli_product_code = fields.Char(string="Codigo de proveedor [meli]")
    meli_product_supplier = fields.Char(string="Proveedor del producto [meli]")

    meli_ids = fields.Char(size=2048,string="MercadoLibre Ids.",help="ML Ids de variantes separados por coma.",index=True)

    meli_user_product_id = fields.Char(string='Product User Id')

    meli_catalog_listing = fields.Boolean(string='Catalog Listing')
    meli_catalog_product_id = fields.Char(string='Catalog Product Id')
    meli_catalog_item_relations = fields.Char(string='Catalog Item Relations')
    meli_catalog_automatic_relist = fields.Boolean(string='Catalog Auto Relist')

    meli_shipping_mode = fields.Char(string="Shipping Mode",help="Shipping modes (por usuario): custom, not_specified, me2. https://api.mercadolibre.com/users/USERID/shipping_preferences",index=True)
    meli_shipping_method = fields.Char(string="Shipping Method",help="Shipping methods: https://api.mercadolibre.com/sites/SITEID/shipping_methods",index=True)

    meli_full_update = fields.Datetime(string="Product update",index=True)
    meli_image_update = fields.Datetime(string="Image update",index=True)
    meli_price_update = fields.Datetime(string="Price update",index=True)
    meli_stock_update = fields.Datetime(string="Stock update",index=True)

    meli_stock_error = fields.Char(string="Stock Error",index=True)
    meli_price_error = fields.Char(string="Price Error",index=True)
    meli_update_error = fields.Char(string="Update Error",index=True)

    meli_update_stock_blocked = fields.Boolean(string="Block Update stock",default=False)

    # 26.412 (un caso): variantes con «Stock retenido en ML» (venta ML cancelada con el modo 'hold').
    def _compute_meli_stock_hold_count(self):
        for tmpl in self:
            tmpl.meli_stock_hold_count = len(tmpl.product_variant_ids.filtered('meli_stock_hold'))

    meli_stock_hold_count = fields.Integer(string="Variantes con stock retenido en ML",
        compute=_compute_meli_stock_hold_count)

    def action_meli_stock_hold_release(self):
        """«Habilitar stock en ML» desde la plantilla: habilita TODAS sus variantes retenidas."""
        return self.mapped('product_variant_ids').action_meli_stock_hold_release()
    meli_mercadolibre_banner = fields.Many2one("mercadolibre.banner",string="Plantilla Descriptiva")
    meli_autogenerate_gtin = fields.Boolean(
        string="Generar código de barras",
        help="Si el producto no tiene código de barras, el conector genera uno al publicar y lo "
             "guarda en el campo Código de barras. Se puede tildar de a muchos desde la vista de "
             "lista.\n\n"
             "El prefijo y la secuencia se configuran en la configuración de MercadoLibre. Un código "
             "generado NO queda registrado en GS1: sirve para cumplir el requisito de Mercado Libre "
             "en las categorías que exigen GTIN, no es el código oficial del fabricante.\n\n"
             "Nunca pisa un código ya cargado.")

    def product_template_permalink(self):
        company = self.env.user.company_id
        meli = self.env['meli.util'].get_new_instance(company)

        if meli and meli.need_login():
            for tpl in self:
                tpl.meli_permalink_edit = ""
        else:
            for tpl in self:
                meli_id = tpl.product_variant_ids and tpl.product_variant_ids[0].meli_id
                if meli_id:
                    tpl.meli_permalink_edit = company.get_ML_LINK_URL(meli=meli)+str("publicaciones/")+str(meli_id)+str("/modificar")
                else:
                    tpl.meli_permalink_edit = ""



    #meli_permalink = fields.Char( compute=product_template_permalink, size=256, string='Link',help='PermaLink in MercadoLibre', store=True )
    meli_permalink_edit = fields.Char( compute=product_template_permalink, size=256, string='Link Edit',help='PermaLink Edit in MercadoLibre', store=False )

    meli_gender = fields.Char(string="Genero",index=True)
    meli_grid_chart_id = fields.Many2one("mercadolibre.grid.chart",string="Guia de talles", index=True )
    meli_catalog_domain = fields.Char(string="Meli Domain",related="meli_category.catalog_domain")

    meli_channel_mkt = fields.Many2many( "meli.channel.mkt", string="Channels", index=True )

    # Seller package dimensions - required by ML (SELLER_PACKAGE_* attributes)
    meli_seller_package_height = fields.Char(string="Alto del paquete [vendedor]", help="SELLER_PACKAGE_HEIGHT: Alto del paquete a enviar. Ej: '30 cm'")
    meli_seller_package_width  = fields.Char(string="Ancho del paquete [vendedor]", help="SELLER_PACKAGE_WIDTH: Ancho del paquete a enviar. Ej: '20 cm'")
    meli_seller_package_length = fields.Char(string="Largo del paquete [vendedor]", help="SELLER_PACKAGE_LENGTH: Largo del paquete a enviar. Ej: '40 cm'")
    meli_seller_package_weight = fields.Char(string="Peso del paquete [vendedor]", help="SELLER_PACKAGE_WEIGHT: Peso del paquete a enviar. Ej: '500 g'")

    # Product dimensions (the item itself, NOT the shipping package) taken from
    # the ML product attributes WIDTH/HEIGHT/LENGTH. Numeric value + its unit
    # kept apart on purpose (value as Float so it is directly usable downstream,
    # e.g. copied onto the sale order line; unit kept verbatim as ML sends it,
    # 'm'/'cm'/... -- we do NOT normalize). [caso de un cliente]
    meli_product_width = fields.Float(string="Ancho del producto", help="Atributo WIDTH de la publicación (valor numérico).")
    meli_product_width_unit = fields.Char(string="Unidad ancho", help="Unidad del atributo WIDTH tal como la envía ML (ej. 'm', 'cm').")
    meli_product_height = fields.Float(string="Alto del producto", help="Atributo HEIGHT de la publicación (valor numérico).")
    meli_product_height_unit = fields.Char(string="Unidad alto", help="Unidad del atributo HEIGHT tal como la envía ML (ej. 'm', 'cm').")
    meli_product_length = fields.Float(string="Largo del producto", help="Atributo LENGTH de la publicación (valor numérico).")
    meli_product_length_unit = fields.Char(string="Unidad largo", help="Unidad del atributo LENGTH tal como la envía ML (ej. 'm', 'cm').")

    # Taxes brought from ML (VALUE_ADDED_TAX / IMPORT_DUTY). Often mandatory to
    # publish (un caso); imported so they need not be entered by hand. Ej: '21 %'.
    meli_vat = fields.Char(string="IVA [meli]", help="Atributo VALUE_ADDED_TAX de la publicación (ej. '21 %').")
    meli_import_duty = fields.Char(string="Impuesto interno [meli]", help="Atributo IMPORT_DUTY de la publicación (ej. '0 %').")

    # ------------------------------------------------------------------ 26.352 (caso-K21 C): DATOS AUTOMÁTICOS
    # IVA desde el impuesto de VENTA del producto, impuesto interno '0 %', Marca desde la marca del
    # producto (product_brand_id, si el módulo está) y Fabricante desde el proveedor principal. Todo
    # sólo cuando el dato [meli] está vacío: lo cargado a mano o importado de ML manda siempre.
    # Formatos verificados contra GET /categories/MLA40513/attributes (2-nov-2026): VALUE_ADDED_TAX
    # admite 'Exento', '0 %', '10.5 %' (PUNTO), '21 %', '27 %'; IMPORT_DUTY '0 %'.
    _MELI_VAT_BY_AFIP_CODE = {'2': 'Exento', '3': '0 %', '4': '10.5 %', '5': '21 %', '6': '27 %'}
    _MELI_VAT_BY_AMOUNT = {0.0: '0 %', 10.5: '10.5 %', 21.0: '21 %', 27.0: '27 %'}

    def _meli_vat_from_taxes(self, company=None):
        """Valor de VALUE_ADDED_TAX (formato ML Argentina) a partir del impuesto de venta del producto,
        o False si no hay uno de IVA reconocible. Ignora percepciones y otros impuestos."""
        self.ensure_one()
        company = company or self.company_id or self.env.company
        taxes = self.sudo().taxes_id.filtered(
            lambda t: (not t.company_id or t.company_id == company or t.company_id == company.parent_id)
            and t.amount_type == 'percent' and t.type_tax_use == 'sale')
        for tax in taxes.sorted(lambda t: (t.sequence, t.id)):
            grp = tax.tax_group_id
            if grp and 'l10n_ar_vat_afip_code' in grp._fields:
                val = self._MELI_VAT_BY_AFIP_CODE.get(grp.l10n_ar_vat_afip_code or '')
                if val:
                    return val
                continue  # grupo sin código de IVA = percepción / otro impuesto
            val = self._MELI_VAT_BY_AMOUNT.get(round(tax.amount, 2))
            if val:
                return val
        return False

    def _meli_brand_auto(self):
        """Marca para ML: meli_brand, si no la marca del producto (product_brand_id, OCA brand)."""
        self.ensure_one()
        if self.meli_brand:
            return self.meli_brand
        brand = 'product_brand_id' in self._fields and self.product_brand_id
        name = brand and brand.name
        return (name or '').strip() or False

    # S.A., S. A, SA, S.R.L., SRL, S.A.S., S.A.C.I., S.A.C.I.F., S.A.U., S.C.A., S.H., LTDA, INC, LLC
    _MELI_SOCIETY_SUFFIX_RE = re.compile(
        r"[\s,]+(S\.?\s?A\.?\s?C\.?\s?I\.?(\s?F\.?)?(\s?I\.?)?(\s?(Y|E)\s?A\.?)?|S\.?\s?R\.?\s?L\.?|S\.?\s?A\.?\s?S\.?"
        r"|S\.?\s?A\.?\s?U\.?|S\.?\s?C\.?\s?A\.?|S\.?\s?A\.?|S\.?\s?H\.?|LTDA\.?|INC\.?|LLC\.?)\s*$", re.IGNORECASE)

    @api.model
    def _meli_strip_society_suffix(self, name):
        name = (name or '').strip()
        clean = self._MELI_SOCIETY_SUFFIX_RE.sub('', name).strip(' ,.-')
        return clean or name

    def _meli_main_supplier_name(self, variant=None, company=None):
        """Proveedor principal (primera línea de compra por secuencia) sin el sufijo societario."""
        self.ensure_one()
        company = company or self.company_id or self.env.company
        sellers = self.sudo().seller_ids.filtered(
            lambda s: (not s.company_id or s.company_id == company)
            and (not variant or not s.product_id or s.product_id == variant))
        seller = sellers.sorted(lambda s: (s.sequence, s.id))[:1]
        partner = seller and seller.partner_id
        if not partner:
            return False
        partner = partner.commercial_partner_id or partner
        return self._meli_strip_society_suffix(partner.name) or False

    def _meli_manufacturer_auto(self, config=None, variant=None):
        """Fabricante: según la configuración de la cuenta (proveedor principal por defecto), con la
        Marca como respaldo."""
        self.ensure_one()
        mode = (config is not None and 'mercadolibre_manufacturer_source' in config._fields
                and config.mercadolibre_manufacturer_source) or 'supplier'
        if mode == 'supplier':
            company = (config is not None and 'company_id' in config._fields and config.company_id) or None
            if config is not None and config._name == 'res.company':
                company = config
            name = self._meli_main_supplier_name(variant=variant, company=company)
            if name:
                return name
        return self._meli_brand_auto()

    def _meli_publish_site(self, config=None):
        """Sitio de ML de la publicación: prefijo de la categoría ML; si no hay, MLA si la compañía es
        argentina. Sólo informa (los defaults de impuestos aplican únicamente a MLA)."""
        self.ensure_one()
        cat = 'meli_category' in self._fields and self.meli_category
        cid = (cat and cat.meli_category_id or '').upper()
        if len(cid) >= 3 and cid[:2] == 'ML':
            return cid[:3]
        company = (config is not None and config._name == 'res.company' and config) or \
                  (config is not None and 'company_id' in config._fields and config.company_id) or \
                  self.company_id or self.env.company
        return 'MLA' if (company.country_id.code or '') == 'AR' else False

class product_product(models.Model):

    _inherit = "product.product"

    # ------------------------------------------------------------------
    # [#caso-K10] Match de SKU por TOKEN (opcion `mercadolibre_sku_token_match`).
    # UN solo helper para todos los puntos de matching por SKU del suite
    # (importacion, binding, ventas). Con la opcion APAGADA devuelve vacio/False
    # SIN tocar la base: los llamadores lo usan solo como RESPALDO despues de la
    # busqueda exacta de siempre, asi que el comportamiento no cambia.
    # Regla y casos: models/sku_token.py.
    # ------------------------------------------------------------------
    @api.model
    def _meli_sku_token_config(self, config):
        """(activado, separadores) desde res.company, mercadolibre.configuration
        o mercadolibre.account (se usa su configuracion)."""
        if not config:
            return False, None
        if ('mercadolibre_sku_token_match' not in config._fields
                and 'configuration' in config._fields):
            config = config[:1].configuration
        if not config or 'mercadolibre_sku_token_match' not in config._fields:
            return False, None
        config = config[:1]
        return bool(config.mercadolibre_sku_token_match), config.mercadolibre_sku_token_separators

    @api.model
    def _meli_sku_token_resolve(self, sku, config=None, domain=None):
        """Producto UNICO cuyo default_code es exactamente un token del SKU de ML.

        Devuelve product.product de 1 registro, o vacio (opcion apagada, SKU sin
        separadores, ningun token, varios tokens o codigo repetido en Odoo)."""
        empty = self.env['product.product']
        enabled, separators = self._meli_sku_token_config(config)
        if not enabled or not sku or not isinstance(sku, str):
            return empty
        extra = list(domain or [])

        def _lookup(token):
            return empty.search([('default_code', '=ilike', _meli_like_escape(token))] + extra, limit=2)

        found, token, result = meli_sku_token_pick(sku, separators, _lookup)
        if found:
            _logger.info("SKU token match: SKU ML '%s' -> token '%s' -> %s", sku, token, found.display_name)
            return found
        if result in (RESULT_AMBIGUOUS_TOKENS, RESULT_AMBIGUOUS_PRODUCT):
            _logger.warning("SKU token match: SKU ML '%s' NO se vincula (%s: %s)", sku, result, token)
        return empty

    def _meli_sku_token_matches(self, sku, config=None, domain=None):
        """True si ESTE producto es el que resuelve el SKU de ML por token.
        `sku` puede ser una lista (publicacion con variaciones): alcanza con uno."""
        product = self[:1]
        if not product or not sku:
            return False
        enabled, _seps = self._meli_sku_token_config(config)
        if not enabled:
            return False
        skus = sku if isinstance(sku, (list, tuple)) else [sku]
        for one in skus:
            if one and isinstance(one, str):
                if self._meli_sku_token_resolve(one, config, domain).id == product.id:
                    return True
        return False

    def _meli_family_selector_attributes(self):
        """[un caso] Atributos PROPIOS del vendedor que arman el selector de familia en ML.

        Para cada valor de variante cuyo atributo tiene marcado "Selector de familia en ML"
        devuelve {"name": <atributo>, "value_name": <valor>}. Sólo cuando cada variante es una
        publicación propia: publicando como variaciones de ML el valor ya viaja en
        attribute_combinations.
        """
        self.ensure_one()
        tmpl = self.product_tmpl_id
        if ("meli_pub_as_variant" in tmpl._fields and tmpl.meli_pub_as_variant):
            return []
        out = []
        for ptav in self.product_template_attribute_value_ids:
            att = ptav.attribute_id
            if "meli_family_selector" in att._fields and att.meli_family_selector and ptav.name:
                out.append({"name": (att.name or "").strip(), "value_name": (ptav.name or "").strip()})
        return out

    # --- ML -> Odoo import of the MELI "Plantilla" tab attributes -----------
    # Single source of truth for the ML item-attribute -> Odoo Char field map
    # used by the import (_meli_import_template_attributes) and the backfill.
    # SELLER_PACKAGE_* are the seller-editable Mercado Envios shipping
    # dimensions; the publish side (Odoo->ML) builds these same ids.
    _MELI_IMPORT_ATTR_MAP = {
        "SELLER_PACKAGE_HEIGHT": "meli_seller_package_height",
        "SELLER_PACKAGE_WIDTH":  "meli_seller_package_width",
        "SELLER_PACKAGE_LENGTH": "meli_seller_package_length",
        "SELLER_PACKAGE_WEIGHT": "meli_seller_package_weight",
        "BRAND":  "meli_brand",
        "MODEL":  "meli_model",
        "GENDER": "meli_gender",
        # Taxes: often MANDATORY to publish (see un caso). Bring them from ML so the
        # client does not have to re-enter them by hand. ML value like '21 %'.
        "VALUE_ADDED_TAX": "meli_vat",
        "IMPORT_DUTY":     "meli_import_duty",
    }
    # Catalog PACKAGE_* attrs (read-only on ML) fall back to the SAME seller
    # fields; publish remaps PACKAGE_*->SELLER_PACKAGE_* (same relation, here
    # reversed for import). Lower priority than the SELLER_PACKAGE_* primaries.
    _MELI_IMPORT_ATTR_FALLBACK = {
        "PACKAGE_HEIGHT": "meli_seller_package_height",
        "PACKAGE_WIDTH":  "meli_seller_package_width",
        "PACKAGE_LENGTH": "meli_seller_package_length",
        "PACKAGE_WEIGHT": "meli_seller_package_weight",
    }
    # Fields where ML (SELLER_PACKAGE_*/PACKAGE_*) is the AUTHORITATIVE source:
    # on import/backfill they OVERWRITE any pre-existing Odoo value whenever ML
    # sends a non-empty one. This corrects legacy rows where an old process
    # stored the product WIDTH/HEIGHT (e.g. '100 cm') in the package field
    # instead of the real SELLER_PACKAGE_WIDTH ('10 cm'). The remaining mapped
    # fields (brand/model/gender) stay fill-empty (may be manual). ML empty
    # never wipes (guarded by `if not val: continue`).
    _MELI_IMPORT_OVERWRITE_FIELDS = {
        "meli_seller_package_height",
        "meli_seller_package_width",
        "meli_seller_package_length",
        "meli_seller_package_weight",
        # Taxes: ML authoritative -> keep synced on every import (mandatory
        # attributes, avoid manual drift). [un caso]
        "meli_vat",
        "meli_import_duty",
    }
    # Product dimensions (item, not package): ML attribute id -> (value field,
    # unit field). Value goes to a Float, unit kept verbatim in a Char. ML is
    # authoritative -> overwrite when it sends a numeric value. [caso de un cliente]
    _MELI_PRODUCT_DIM_MAP = {
        "WIDTH":  ("meli_product_width",  "meli_product_width_unit"),
        "HEIGHT": ("meli_product_height", "meli_product_height_unit"),
        "LENGTH": ("meli_product_length", "meli_product_length_unit"),
    }

    @staticmethod
    def _meli_parse_dimension(att):
        """Split an ML dimension attribute into (number, unit).

        Prefers ML's structured form (`value_struct = {'number': 1.2,
        'unit': 'm'}`); falls back to parsing `value_name` like '1.2 m' /
        '70 cm' (also tolerates a comma decimal). Returns (None, None) when no
        numeric value can be read -- the caller then leaves the field untouched
        (ML empty never wipes)."""
        if not isinstance(att, dict):
            return (None, None)
        vs = att.get("value_struct")
        if isinstance(vs, dict) and vs.get("number") not in (None, False, ""):
            try:
                return (float(vs.get("number")), (vs.get("unit") or "").strip() or False)
            except (TypeError, ValueError):
                pass
        raw = att.get("value_name")
        if not raw:
            return (None, None)
        m = re.search(r"([-+]?\d+(?:[.,]\d+)?)\s*([^\d\s].*)?$", str(raw).strip())
        if not m:
            return (None, None)
        try:
            number = float(m.group(1).replace(",", "."))
        except (TypeError, ValueError):
            return (None, None)
        unit = (m.group(2) or "").strip() or False
        return (number, unit)

    @staticmethod
    def _meli_attr_value(att):
        """Robustly extract an attribute value as ML may send it:
        value_name, values[0].name/value_name, or value_id (as string)."""
        if not isinstance(att, dict):
            return None
        val = att.get("value_name")
        if not val:
            values = att.get("values")
            if values and isinstance(values, list) and isinstance(values[0], dict):
                val = values[0].get("name") or values[0].get("value_name")
        if not val:
            vid = att.get("value_id")
            if vid not in (None, False, ""):
                val = str(vid)
        if val is None:
            return None
        val = str(val).strip()
        return val or None

    def _meli_import_template_attributes(self, product_template, rjson):
        """ML->Odoo: populate the MELI "Plantilla" tab Char fields (seller
        package dimensions + BRAND/MODEL/GENDER) from the item `attributes`.

        Write semantics (per field):
          * Package dims (_MELI_IMPORT_OVERWRITE_FIELDS): ML SELLER_PACKAGE_* is
            AUTHORITATIVE -> OVERWRITE the Odoo value whenever ML sends a
            non-empty one (corrects legacy rows that stored the product
            WIDTH/HEIGHT instead of the package measure).
          * brand/model/gender: fill-empty (may be manual) -> only written when
            the Odoo field is currently empty.
        ML empty never wipes: a field is touched only when ML provides a
        non-empty value. The catalog PACKAGE_* fallback applies only when no
        SELLER_PACKAGE_* is present. Bare WIDTH/HEIGHT/LENGTH (the *product*
        dimensions, distinct from the package) go to the numeric
        meli_product_{width,height,length} + their *_unit Char via
        _MELI_PRODUCT_DIM_MAP (ML authoritative -> overwrite). [un caso]
        Writes the template and EVERY variant of the publication (all the
        variants sharing `self.meli_id`), not just `self` -- the item-level
        values (size/taxes/package) are common to all colour variants. `self`
        may be an empty product.product recordset (then only the template is
        written)."""
        if not rjson or not isinstance(rjson, dict):
            return
        attributes = rjson.get("attributes") or []
        if not isinstance(attributes, list) or not attributes:
            return
        primary = self._MELI_IMPORT_ATTR_MAP
        fallback = self._MELI_IMPORT_ATTR_FALLBACK
        # ml_prod_vals collects every value ML provides for a product.product
        # field, WITHOUT deciding overwrite/fill-empty yet -- that decision is
        # per-record and is applied below to every variant of the publication.
        tmpl_vals = {}
        ml_prod_vals = {}
        overwrite_variant_fields = set(self._MELI_IMPORT_OVERWRITE_FIELDS)
        for _pair in self._MELI_PRODUCT_DIM_MAP.values():
            overwrite_variant_fields.update(_pair)
        seen_primary = set()
        for att in attributes:
            if not isinstance(att, dict):
                continue
            att_id = att.get("id")
            if not att_id:
                continue
            is_primary = att_id in primary
            field = primary.get(att_id) or fallback.get(att_id)
            if not field:
                continue
            # a fallback PACKAGE_* must not override a primary SELLER_PACKAGE_*
            if not is_primary and field in seen_primary:
                continue
            val = self._meli_attr_value(att)
            if not val:
                continue
            if is_primary:
                seen_primary.add(field)
            # Package dims/taxes: ML is authoritative -> overwrite. Others
            # (brand/model/gender): fill-empty (do not clobber manual input).
            overwrite = field in self._MELI_IMPORT_OVERWRITE_FIELDS
            if field in product_template._fields:
                if overwrite or not product_template[field]:
                    tmpl_vals[field] = val
            if field in self._fields:
                ml_prod_vals[field] = val
        # Product dimensions (WIDTH/HEIGHT/LENGTH) -> Float value + unit Char, on
        # BOTH template and variant. ML is authoritative -> overwrite when it
        # sends a numeric value; a missing/blank one is left untouched. [un caso]
        dim_map = self._MELI_PRODUCT_DIM_MAP
        for att in attributes:
            if not isinstance(att, dict):
                continue
            pair = dim_map.get(att.get("id"))
            if not pair:
                continue
            value_field, unit_field = pair
            number, unit = self._meli_parse_dimension(att)
            if number is None:
                continue
            if value_field in product_template._fields:
                tmpl_vals[value_field] = number
                tmpl_vals[unit_field] = unit
            if value_field in self._fields:
                ml_prod_vals[value_field] = number
                ml_prod_vals[unit_field] = unit
        if tmpl_vals:
            product_template.write(tmpl_vals)
            _logger.info("MELI import: plantilla fields set on template %s: %s", product_template.id, list(tmpl_vals.keys()))
        # Write to EVERY variant of this publication, not just `self`. These are
        # item-level fields (size/taxes/package are the same for all the colour
        # variants), and the backfill used to pass only the first variant, so the
        # rest stayed empty -- the "solo toma la primera variante" report. [un caso]
        if ml_prod_vals and self:
            siblings = self.product_tmpl_id.product_variant_ids.filtered(
                lambda v: v.meli_id and v.meli_id == self.meli_id
            ) or self
            for _v in siblings:
                vals = {f: val for f, val in ml_prod_vals.items()
                        if f in overwrite_variant_fields or not _v[f]}
                if vals:
                    _v.write(vals)

    def action_debug_supplierinfo(self):
        """Delegates to template. Kept so cached views don't break Odoo 19 validation."""
        for p in self:
            p.product_tmpl_id.action_debug_supplierinfo()

    def _meli_price_converted( self, meli_price=None, config=None ):
        company = (config and 'company_id' in config._fields and config.company_id) or self.env.user.company_id
        config = config or company
        _logger.info("_meli_set_product_price: config: "+str(config and config.name))
        ml_price_converted = meli_price
        product = self
        product_template = self.product_tmpl_id
        tax_excluded = ml_tax_excluded(self, config=config)

        if ( tax_excluded and product_template.taxes_id ):
            _logger.info("Adjust taxes")
            # [caso-K10] solo los impuestos de la compania de la config (antes sumaba los de todas: /1,42 con dos)
            txpercent, txfixed = ml_sale_tax_rates(product_template.taxes_id, company)
            if (txfixed>0 or txpercent>0):
                #_logger.info("Tx Total:"+str(txtotal)+" to Price:"+str(ml_price_converted))
                ml_price_converted = txfixed + ml_price_converted / (1.0 + txpercent*0.01)
                #_logger.info("Price adjusted with taxes:"+str(ml_price_converted))

        return ml_price_converted

    def _meli_set_product_price( self, product_template, meli_price, force_variant=False, config=None ):

        company = (config and 'company_id' in config._fields and config.company_id) or self.env.user.company_id
        config = config or company
        _logger.info("_meli_set_product_price: config: "+str(config and config.name))
        ml_price_converted = meli_price
        product = self
        tax_excluded = ml_tax_excluded(self, config=config)

        if ( tax_excluded and product_template.taxes_id ):
            _logger.info("Adjust taxes")
            # [caso-K10] solo los impuestos de la compania de la config (antes sumaba los de todas: /1,42 con dos)
            txpercent, txfixed = ml_sale_tax_rates(product_template.taxes_id, company)
            if (txfixed>0 or txpercent>0):
                #_logger.info("Tx Total:"+str(txtotal)+" to Price:"+str(ml_price_converted))
                ml_price_converted = txfixed + ml_price_converted / (1.0 + txpercent*0.01)
                #_logger.info("Price adjusted with taxes:"+str(ml_price_converted))

        pl = False
        if config.mercadolibre_pricelist:
            pl = config.mercadolibre_pricelist
        #_logger.info("pl:"+str(pl)+" name:"+str(pl and pl.name))
        if (pl):
            #pass
            pli = self.env['product.pricelist.item']
            if force_variant:
                pli_tpl = False
            else:
                pli_tpl = pli.search([('pricelist_id','in',[pl.id]),('product_tmpl_id','=',product_template.id)])

            pli_var = pli.search([('pricelist_id','in',[pl.id]),('product_id','=',self.id)])

            if (pli_tpl or pli_var):
                #_logger.info("Updating price")
                return_val = get_price_from_pl(pricelist=pl, product=self,quantity=1.0)
                if (pl.id in return_val):
                    old_price = return_val[pl.id]
                    if pli_tpl:
                        pli_tpl.write({'fixed_price': float(ml_price_converted)})
                    if pli_var:
                        pli_var.write({'fixed_price': float(ml_price_converted)})
            else:
                _logger.info("Creating price")
                if force_variant and not pli_var:
                    try:
                        plfields = {
                            'product_id': product.id,
                            'min_quantity': 0,
                            'applied_on': '0_product_variant',
                            'pricelist_id': pl.id,
                            'compute_price': 'fixed',
                            'currency_id': pl.currency_id.id,
                            'fixed_price': float(ml_price_converted),
                            'company_id': product.company_id and product.company_id.id
                             }
                        pli_var = pli.create(plfields)
                    except:
                        _logger.error("Failed creating var pricelist: "+str(plfields))
                        pass;
                else:
                    if not force_variant and not pli_tpl:
                        try:
                            plfields = {
                                'product_tmpl_id': product_template.id,
                                'min_quantity': 0,
                                'applied_on': '1_product',
                                'pricelist_id': pl.id,
                                'compute_price': 'fixed',
                                'currency_id': pl.currency_id.id,
    				            'fixed_price': float(ml_price_converted),
                                'company_id': product.company_id and product.company_id.id
                                 }
                            pli_tpl = pli.create(plfields)
                        except:
                            _logger.error("Failed creating tmpl pricelist: "+str(plfields))
                            pass;

        else:
            if (product_template.lst_price<=1.0):
                _logger.info("_meli_set_product_price lst_price<1.0: "+str(ml_price_converted))
                product_template.write({'lst_price': ml_price_converted})

    def set_meli_price( self, meli=None, config=None, plist=None ):
        company = self.env.user.company_id
        config = config or company
        company = (config and 'company_id' in config._fields and config.company_id) or company
        product = self
        product_tmpl = product.product_tmpl_id
        #_logger.info("set_meli_price: "+str(product_tmpl.list_price)+ " >> "+str(product_tmpl.display_name)+": "+str(product_tmpl.meli_price)+" | "+str(product.display_name)+": "+str(product.meli_price) )

        pl = (product.meli_currency and product.meli_currency in ["USD"] and "mercadolibre_pricelist_usd" in config._fields and config.mercadolibre_pricelist_usd and config.mercadolibre_pricelist_usd.currency_id.name=="USD" and config.mercadolibre_pricelist_usd)
        # [26.334] una lista EXPLICITA (p.ej. «Nueva Lista de Precios» del asistente de publicar) gana
        # sobre la de la configuracion de la cuenta. Antes `plist` iba ultima y nunca se usaba.
        pl = plist or pl or config.mercadolibre_pricelist


        # NEW OR NULL
        # > Set template meli price
        if ( product_tmpl.meli_price==False
            or ( product_tmpl.meli_price and int(float(product_tmpl.meli_price))==0 ) ):
            product_tmpl.meli_price = product_tmpl.list_price

        # UPDATE
        # Actualizamos el product meli price (todas las variantes en ML deben tener el mismo precio):
        # por eso lo tomamos de la plantilla para simplifiar
        new_price = product_tmpl.list_price
        if ( product.lst_price ):
            new_price = product.lst_price

        if (pl):
            return_val = get_price_from_pl(pricelist=pl, product=product,quantity=1.0)
            if pl.id in return_val:
                new_price = return_val[pl.id]
            _logger.info("return_val: "+str(return_val))
            if (1==1):
                product.meli_price_fixed = False
        else:
            #_logger.info( "new_price: " +str(new_price))
            if ( product.meli_price_fixed and product.meli_price):
                new_price = int(float(product.meli_price)) or int(float(product_tmpl.meli_price or 0)) or 0  # C-1: era product_tmpl_id (NameError con precio fijo < 1)
            else:
                if ( product.lst_price ):
                    new_price = product.lst_price

        tax_excluded = ml_tax_excluded(self, config=config)
        if ( price_list_apply_tax and tax_excluded and product_tmpl.taxes_id ):
            _logger.info("Adjust taxes for publish")
            # [caso-K10] solo los impuestos de la compania de la config (antes sumaba los de todas: /1,42 con dos)
            txpercent, txfixed = ml_sale_tax_rates(product_tmpl.taxes_id, company)
            if (txfixed>0 or txpercent>0):
                #_logger.info("Tx Total:"+str(txtotal)+" to Price:"+str(ml_price_converted))
                new_price = txfixed + new_price * (1.0 + txpercent*0.01)
                #_logger.info("Price adjusted with taxes:"+str(new_price))


        new_price = round(new_price,2)

        if (product_tmpl.meli_currency and (product_tmpl.meli_currency == 'MXN' or product_tmpl.meli_currency == 'USD')):
            new_price = str((float(new_price)))
        elif (product_tmpl.meli_currency and product_tmpl.meli_currency == 'CLP'):
            new_price = str( int( int( math.floor(int(new_price) / 100 ) * 100 + 90 ) ) )
        else:
            new_price = math.ceil(new_price)
            new_price = str(int(float(new_price)))

        product_tmpl.meli_price = new_price
        product.meli_price = product_tmpl.meli_price

        return product.meli_price

    def _meli_set_category( self, product_template, category_id, meli=None, config=None ):

        product = self
        company = self.env.user.company_id
        config = config or company
        www_cats = False
        if 'product.public.category' in self.env:
            www_cats = self.env['product.public.category']
        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.need_login():
                return meli.redirect_login()

        mlcatid = False
        www_cat_id = False

        mlcatid, www_cat_id = self.env["mercadolibre.category"].meli_get_category( category_id, meli=meli, create_missing_website=config.mercadolibre_create_website_categories, config=config )

        # Defensa-en-profundidad: solo escribir si el id de mercadolibre.category existe
        # realmente. Evita FK violation (meli_category=<id> not present) si meli_get_category
        # devolviera un id huerfano; un id invalido abortaria la transaccion de toda la sync.
        if (mlcatid and self.env["mercadolibre.category"].browse(mlcatid).exists()):
            # [caso de un cliente] La sync desde ML NO revierte una categoria que el usuario cambio en Odoo
            # y todavia no publico. Antes escribia siempre en producto Y plantilla, asi que cualquier
            # importacion desde ML (cron incluido) devolvia la categoria vieja y el cambio se perdia
            # en silencio: es el "volvi a cambiarla y volvio a tomar la anterior" que reportan.
            # Lo que ML tiene queda en el log; la eleccion del usuario manda hasta que se publique.
            if (product.meli_category_pending_post and product.meli_category and product.meli_category.id != mlcatid):
                _logger.info("_meli_set_category: NO piso la categoria de Odoo (%s) con la de ML (%s):"
                             " hay un cambio sin publicar en el producto %s (meli_id %s)",
                             product.meli_category.meli_category_id, category_id, product.id, product.meli_id)
            else:
                product.with_context(meli_category_sync=True).write( {'meli_category': mlcatid} )
                product_template.with_context(meli_category_sync=True).write( {'meli_category': mlcatid} )

        if www_cat_id!=False:
            #assign
            product_template.public_categ_ids = [(4,www_cat_id)]

    def _meli_remove_images_unsync( self, product_template, pictures, meli=None, config=None ):
        #atencion aplicar meli_imagen_id y meli_published solo si existe efectivamenete en pictures antes y luego de updatear en ML
        #tambien chequear con hash duplicados... en lugar de meli_imagen_id
        product = self
        company = self.env.user.company_id
        config = config or company

        if not (config.mercadolibre_remove_unsync_images):
            return {}

        ml_pics = {}
        ml_sizes = {}
        ml_bytes = {}

        if not ("product.image" in self.env):
            return {}


        for ix in range(0,len(pictures)):

            ml_imgid = pictures[ix]['id']
            if (ml_imgid):
                ml_pics[ml_imgid] = pictures[ix]

                thumbnail_url = pictures[ix]['url']
                image = urlopen(thumbnail_url).read()
                meli_imagen_bytes = len(image)
                if (str(meli_imagen_bytes) in ml_sizes):
                    _logger.info("Imagen bytes duplicated: "+str(thumbnail_url))
                    ml_bytes[str(meli_imagen_bytes)+str("__")+str(ix)] = pictures[ix]
                else:
                    ml_bytes[str(meli_imagen_bytes)] = pictures[ix]

                _logger.info(ml_imgid)

                duplicates = self.env["product.image"].search([('meli_force_pub','=',False),
                                                                ('meli_imagen_id','=',ml_imgid),
                                                                ('product_tmpl_id','=',product_template.id)])
                if (duplicates and len(duplicates)>1):
                    _logger.info("Removing template duplicates for "+str(ml_imgid)+" :"+str(len(duplicates)-1))
                    for ix in range(1,len(duplicates)):
                        duplicates[ix].unlink()

                try:
                    duplicates = self.env["product.image"].search([('meli_force_pub','=',False),
                                                                ('meli_imagen_id','=',ml_imgid),
                                                                ('product_variant_id','=',product.id)])
                    if (duplicates and len(duplicates)>1):
                        _logger.info("Removing variant duplicates for "+str(ml_imgid)+" :"+str(len(duplicates)-1))
                        for ix in range(1,len(duplicates)):
                            duplicates[ix].unlink()
                except:
                    pass;

        #_logger.info(ml_pics)
        #_logger.info(ml_bytes)

        #_logger.info("Cleaning product template images with meli id but not in ML")
        ml_images = None
        if "product.image" in self.env:
            ml_images = self.env["product.image"].search([('meli_force_pub','=',False),
                                                        ('meli_imagen_id','!=',False),
                                                        ('product_tmpl_id','=',product_template.id)])
        #_logger.info(ml_images)
        if (ml_images and len(ml_images)):
            for ml_image in ml_images:
                if not ml_image.meli_imagen_id in ml_pics and not str(ml_image.meli_imagen_bytes) in ml_bytes:
                    ml_image.unlink()

        try:
            #_logger.info("Cleaning product variant images with meli id not in ML")
            if "product.image" in self.env:
                ml_images = self.env["product.image"].search([  ('meli_force_pub','=',False),
                                                            ('meli_imagen_id','!=',False),
                                                            ('product_variant_id','=',product.id)])
            #_logger.info(ml_images)
            if (ml_images and len(ml_images)):
                for ml_image in ml_images:
                    if not ml_image.meli_imagen_id in ml_pics and not str(ml_image.meli_imagen_bytes) in ml_bytes:
                        ml_image.unlink()
        except:
            pass;

    def _meli_set_images( self, product_template, pictures, meli=None, config=None, rjson=None ):
        company = self.env.user.company_id
        config = config or company

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)

        if not ("product.image" in self.env):
            return {}

        if not ("mercadolibre.image" in self.env):
            return {}

        banner_images = config and "mercadolibre_banner" in config and config.mercadolibre_banner and "images_id" in config.mercadolibre_banner and config.mercadolibre_banner.images_id
        has_variations = rjson and "variations" in rjson and len(rjson["variations"])>1

        try:
            product = self
            ix_start = 0
            if (not config.mercadolibre_do_not_use_first_image):
                ix_start = 1
                thumbnail_url = pictures[0]['url']
                image = urlopen(thumbnail_url).read()
                image_base64 = base64.b64encode(image)
                set_image_full(product, image_base64)

            if (len(pictures)):
                #complete product images:
                #delete all images...
                _logger.info("Importing all images after principal...")

                #_logger.info(pictures)
                #_logger.info(range(1,len(pictures)))
                for ix in range(ix_start,len(pictures)):
                    pic = pictures[ix]
                    #_logger.info(pic)
                    bin_updating = False
                    resimage = meli.get("/pictures/"+pic['id'], {'access_token':meli.access_token})
                    imgjson = resimage.json()

                    thumbnail_url = pic['secure_url']
                    #_logger.info(imgjson)
                    if 'error' in imgjson:
                        pass;
                    else:
                        if (len(imgjson['variations'])>0):
                            thumbnail_url = imgjson['variations'][0]['secure_url']

                    image = urlopen(thumbnail_url).read()
                    image_base64 = base64.b64encode(image)
                    meli_imagen_bytes = len(image)
                    pimage = False
                    pimg_fields = {
                        #'name': thumbnail_url+' - '+pic["size"]+' - '+pic["max_size"],
                        'meli_imagen_id': pic["id"],
                        'meli_imagen_link': thumbnail_url,
                        'meli_imagen_size': pic["size"],
                        'meli_imagen_max_size': pic["max_size"],
                        'meli_imagen_bytes': meli_imagen_bytes,
                        'product_tmpl_id': product_template.id,
                        'meli_pub': True
                    }
                    #_logger.info(pimg_fields)

                    #for variant images:
                    is_in_banner_images = False
                    for img in banner_images:
                        if img.meli_imagen_bytes == pic["meli_imagen_bytes"] and img.meli_imagen_size == pic["size"]:
                            is_in_banner_images = True
                        if img.meli_imagen_id == pic["id"]:
                            is_in_banner_images = True

                    if is_in_banner_images:
                        #jump next picture
                        continue;

                    if (variant_image_ids(product)):
                        #_logger.info("has variant image ids")
                        #_logger.info(variant_image_ids(product))
                        pimage = self.env["product.image"].search([('meli_imagen_id','=',pic["id"]),('product_tmpl_id','=',product_template.id)])
                        #_logger.info(pimage)
                        if (pimage and len(pimage)>1):
                            #unlink all but first
                            _logger.info("Unlink all duplicates for "+str(pic["id"]))
                            for img in pimage:
                                img.unlink()
                            pimage = False
                        if (pimage and get_image_full(pimage)):
                            imagebin = base64.b64decode( get_image_full(pimage) )
                            bin_diff = meli_imagen_bytes - len(imagebin)
                            _logger.info("Image:"+str(len(imagebin))+" vs URLImage:"+str(meli_imagen_bytes)+" diff:"+str(bin_diff) )
                            bin_updating = (abs(bin_diff)>0)
                    else:
                        _logger.info("no variant image ids, using template image ids")
                        if (template_image_ids(product)):
                            _logger.info(template_image_ids(product))
                            pimage = self.env["product.image"].search([('meli_imagen_id','=',pic["id"]),('product_tmpl_id','=',product_template.id)])

                            #remove duplicate images
                            _logger.info(pimage)
                            if (pimage and len(pimage)>1):
                                #unlink all but first
                                _logger.info("Unlink all duplicates for "+str(pic["id"]))
                                pimage.unlink()
                                for img in pimage:
                                    img.unlink()
                                pimage = False

                            if (pimage and get_image_full(pimage)):
                                imagebin = base64.b64decode( get_image_full(pimage) )
                                bin_diff = meli_imagen_bytes - len(imagebin)
                                _logger.info("Image:"+str(len(imagebin))+" vs URLImage:"+str(meli_imagen_bytes)+" diff:"+str(bin_diff) )
                                bin_updating = (abs(bin_diff)>0)


                    #_logger.info(str(pimage==False))
                    if (not pimage or (pimage and len(pimage)==0)):
                        _logger.info("Creating new image")
                        bin_updating = True
                        pimg_fields["name"] = product.meli_title or product.name;
                        pimage = self.env["product.image"].create(pimg_fields)

                    if (pimage):
                        pimage.write(pimg_fields)
                        if (bin_updating):
                            _logger.info("Updating image data.")
                            _logger.info("Image:"+str(meli_imagen_bytes) )
                            set_image_full(pimage, image_base64)
                        else:
                            _logger.info("Already in Odoo")
                            _logger.info(pimage)

        except Exception as e:
            _logger.info("_meli_set_images Exception")
            _logger.info(e, exc_info=True)


    def _meli_set_image_validation( self, pic, meli_imagen_bytes ):

        pimage = None
        bin_updating = True
        product = self
        product_template = product.product_tmpl_id

        if (variant_image_ids(product)):
            #_logger.info("has variant image ids")
            #_logger.info(variant_image_ids(product))
            pimage = self.env["product.image"].search([('meli_imagen_id','=',pic["id"]),('product_variant_id','=',product_template.id)])
            #_logger.info(pimage)
            if (pimage and len(pimage)>1):
                #unlink all but first
                _logger.info("Unlink all duplicates for "+str(pic["id"]))
                for img in pimage:
                    img.unlink()
                pimage = False
            if (pimage and get_image_full(pimage)):
                imagebin = base64.b64decode( get_image_full(pimage) )
                bin_diff = meli_imagen_bytes - len(imagebin)
                _logger.info("Image:"+str(len(imagebin))+" vs URLImage:"+str(meli_imagen_bytes)+" diff:"+str(bin_diff) )
                bin_updating = (abs(bin_diff)>0)
        else:
            _logger.info("no variant image ids, using template image ids")
            if (template_image_ids(product)):
                _logger.info(template_image_ids(product))
                pimage = self.env["product.image"].search([('meli_imagen_id','=',pic["id"]),('product_tmpl_id','=',product_template.id)])

                #remove duplicate images
                _logger.info(pimage)
                if (pimage and len(pimage)>1):
                    #unlink all but first
                    _logger.info("Unlink all duplicates for "+str(pic["id"]))
                    pimage.unlink()
                    for img in pimage:
                        img.unlink()
                    pimage = False

                if (pimage and get_image_full(pimage)):
                    imagebin = base64.b64decode( get_image_full(pimage) )
                    bin_diff = meli_imagen_bytes - len(imagebin)
                    _logger.info("Image:"+str(len(imagebin))+" vs URLImage:"+str(meli_imagen_bytes)+" diff:"+str(bin_diff) )
                    bin_updating = (abs(bin_diff)>0)

        return pimage, bin_updating

    # set images in a variant from meli json
    # odoo product must already being synchronized: product.meli_id and product.meli_id_variation set if variations are present
    def _meli_set_image_xy( self, pic_id=None, picture_hash=None, variations_hash=None, config=None, meli=None, rjson=None ):

        _logger.info("_meli_set_image_xy")
        bin_updating = False
        product = self
        product_template = product.product_tmpl_id

        pic = pic_id and picture_hash and pic_id in picture_hash and picture_hash[pic_id]
        var = variations_hash and product.meli_id_variation and product.meli_id_variation in variations_hash and variations_hash[ product.meli_id_variation ]

        _logger.info("_meli_set_image_xy: pic:"+str(pic)+" var:"+str(var)+ " product.meli_id_variation:"+str(product.meli_id_variation))
        #if not pic_id and var:
        #    pic_ids = var and "picture_ids" in var and var["picture_ids"]
        #    pic_id = pic_ids and len(pic_ids) and pic_ids[0]
        #    pic = pic_id and picture_hash and pic_id in picture_hash and picture_hash[pic_id]

        #if not pic or not "id" in pic:
        #    return {}
        picture_ids = picture_hash
        pic_ids = []
        if product.meli_id_variation and var:
            pic_ids = var["picture_ids"]
            for ix in range(len(pic_ids)):
                vpic_id = pic_ids[ix]
                picture_ids[ vpic_id ] = picture_hash[ vpic_id ]
        else:
            for pid in picture_hash:
                pic_ids.append(pid)

        _logger.info("_meli_set_image_xy: pic_ids:"+str(pic_ids))

        if product.meli_id_variation and var and product.meli_pub_principal_variant and product.meli_pub_principal_variant.id==product.id:
            #TODO: special case> principal variant, publish here pictures not in each...
            #how to optimize repeated pictures!!!!! IMPORTANT > if a picture is repeated in each variant, use a single one in the template images to store it (or not)
            _logger.info( "Processing principal variant: " + str(product) )


        #PRINCIPAL
        ix_start = 0
        if (not config.mercadolibre_do_not_use_first_image):
            ix_start = 1
            first_pic_id = pic_ids and pic_ids[0]
            thumbnail_url = first_pic_id and first_pic_id in picture_hash and picture_hash[first_pic_id]['url']
            if thumbnail_url:
                _logger.info( "Setting principal IMAGE for product: " + str(product.display_name) + " thumbnail_url: " + str(thumbnail_url) )
                image = urlopen(thumbnail_url).read()
                image_base64 = base64.b64encode(image)
                set_image_full(product, image_base64)

        #ADDITIONAL MEDIAS
        if (len(pic_ids) and 1==1):
            #from ix_start to finish
            for ix in range(ix_start,len(pic_ids)):
                vpic_id = pic_ids[ix]
                pic = picture_hash[ vpic_id ]

                #MORE MEDIAS
                resimage = meli.get("/pictures/"+str(pic['id']), {'access_token':meli.access_token})
                imgjson = resimage.json()

                thumbnail_url = pic['secure_url']
                #_logger.info(imgjson)
                if 'error' in imgjson:
                    pass;
                else:
                    if (len(imgjson['variations'])>0):
                        thumbnail_url = imgjson['variations'][0]['secure_url']

                image = urlopen(thumbnail_url).read()
                image_base64 = base64.b64encode(image)
                meli_imagen_bytes = len(image)

                #pimage = False
                pimg_fields = {
                    #'name': thumbnail_url+' - '+pic["size"]+' - '+pic["max_size"],
                    'meli_imagen_id': pic["id"],
                    'meli_imagen_link': thumbnail_url,
                    'meli_imagen_size': pic["size"],
                    'meli_imagen_max_size': pic["max_size"],
                    'meli_imagen_bytes': meli_imagen_bytes,
                    'meli_pub': True
                }


                #TODO: check here if image already exists
                pimage, bin_updating = product._meli_set_image_validation(pic=pic,meli_imagen_bytes=meli_imagen_bytes)

                if product.meli_id_variation:
                    pimg_fields['product_variant_id'] = product.id
                    pimg_fields['product_tmpl_id'] = None
                else:
                    pimg_fields['product_variant_id'] = None
                    pimg_fields['product_tmpl_id'] = product_template.id

                if (not pimage or (pimage and len(pimage)==0)):
                    _logger.info("Creating new image")
                    bin_updating = True
                    pimg_fields["name"] = product.meli_title or product.name;
                    pimage = self.env["product.image"].create(pimg_fields)

                if (pimage):
                    pimage.write(pimg_fields)
                    if (bin_updating):
                        _logger.info("Updating image data.")
                        _logger.info("Image:"+str(meli_imagen_bytes) )
                        set_image_full(pimage, image_base64)
                    else:
                        _logger.info("Already in Odoo")
                        _logger.info(pimage)

    def _meli_set_images_x( self, product_template, pictures, meli=None, config=None, rjson=None ):

        _logger.info("_meli_set_images_x: "+str(product_template)+" pictures:"+str(pictures))

        company = self.env.user.company_id
        config = config or company
        product = self

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)

        if not ("product.image" in self.env):
            return {}

        if not pictures or not len(pictures):
            return {}

        #index pictures by id
        picture_hash = {}
        ix_start = 0
        for ix in range(ix_start,len(pictures)):
            pic = pictures[ix]
            picture_hash[pic["id"]] = pic
        _logger.info("picture_hash: "+str(picture_hash))

        #index variations by id
        variations_hash = {}
        if "variations" in rjson:
            for ix in range(len(rjson["variations"]) ):
                _var = rjson["variations"][ix]
                if "id" in _var:
                    variations_hash[ str(_var["id"]) ] = _var
        _logger.info("variations_hash: "+str(variations_hash))

        #single variant is default behaviour
        variants = product

        #has variations and import as variants? use product_template.product_variant_ids
        if product_template.meli_pub_as_variant and "variations" in rjson and len(rjson["variations"]):
            variants = product_template.product_variant_ids
            _logger.info("meli_pub_as_variant set variants: "+str(variants))

        #finally import for each product the picture from ML
        for variant in variants:
            _logger.info("_meli_set_image_xy: "+str(variant))
            variant._meli_set_image_xy( picture_hash=picture_hash, variations_hash=variations_hash, meli=meli, config=config )

        return {}

    def _get_non_variant_attributes( self, attributes ):

        product = self
        product_template = product.product_tmpl_id

        if (len(attributes) ):
            for att in attributes:
                try:
                    _logger.info(att)
                    #first search by attribute ml id
                    ml_attribute = self.env['mercadolibre.category.attribute'].search([('att_id','=',att['id'])],limit=1)
                    attribute = []

                    #if the product is already created?
                    if (ml_attribute and ml_attribute.id):
                        #_logger.info(ml_attribute)
                        #TODO: this doesnt work if we have duplicated attributes with several ml ids
                        attribute = self.env['product.attribute'].search([('meli_default_id_attribute','=',ml_attribute.id)], limit=1)
                        #_logger.info(attribute)

                    if (attribute and len(attribute)==1 and attribute.id):
                        attribute_id = attribute.id
                        attribute_value_id = self.env['product.attribute.value'].search([('attribute_id','=',attribute_id), ('name','=',att['value_name'])]).id
                        #_logger.info("attribute_id:"+str(attribute))
                        #_logger.info("attribute_value_id:"+str(attribute_value_id))
                        #attribute_value_id2 = self.env['product.attribute.value'].sudo().search([('attribute_id','=',attribute_id), ('name','=',att['value_name'])]).id
                        #_logger.info("attribute_value_id2:"+str(attribute_value_id2))
                        if attribute_value_id:
                            #_logger.info(attribute_value_id)
                            pass
                        else:
                            _logger.info("Creating attribute value:")
                            _logger.info(att)
                            if (att['value_name']!=None):
                                attribute_value_id = self.env['product.attribute.value'].create({'attribute_id': attribute_id, 'name': att['value_name'] }).id

                        if (attribute_value_id):
                            attribute_line =  self.env[prod_att_line].search([('attribute_id','=',attribute_id),('product_tmpl_id','=',product_template.id)])
                            if (attribute_line and attribute_line.id):
                                #_logger.info(attribute_line)
                                pass
                            else:
                                #_logger.info("Creating att line id:")
                                att_vals = prepare_attribute( product_template.id, attribute_id, attribute_value_id )
                                attribute_line =  self.env[prod_att_line].create(att_vals)

                            if (attribute_line):
                                #_logger.info("Check attribute line values id.")
                                #_logger.info("attribute_line:")
                                #_logger.info(attribute_line)
                                if (attribute_line.value_ids):
                                    #check if values
                                    #_logger.info("Has value ids:")
                                    #_logger.info(attribute_line.value_ids.ids)
                                    if (attribute_value_id in attribute_line.value_ids.ids):
                                        #_logger.info(attribute_line.value_ids.ids)
                                        pass
                                    else:
                                        #_logger.info("Adding value id")
                                        if attribute_value_id not in attribute_line.value_ids.ids:
                                            attribute_line.value_ids = [(4,attribute_value_id)]
                                else:
                                    #_logger.info("Adding value id")
                                    if attribute_value_id not in attribute_line.value_ids.ids:
                                        attribute_line.value_ids = [(4,attribute_value_id)]

                except Exception as e:
                    _logger.info("Attributes exception:")
                    _logger.info(e, exc_info=True)

    def X_get_variations( self, variations, create_variations=False ):

        #recorrer los variations>attribute_combinations y agregarlos como atributos de las variantes
        _logger.info("_get_variations:"+str(len(variations)))

        published_att_variants = False
        product = self
        product_template = product.product_tmpl_id

        vindex = -1
        for variation in variations:
            vindex = vindex + 1
            if ('attribute_combinations' in variation):
                _attcomb_str = ""
                variations[vindex]["default_code"] = ""
                for attcomb in variation['attribute_combinations']:
                    namecap = attcomb['name']
                    if (len(namecap)):
                        att = {
                            'name': namecap,
                            'value_name': attcomb['value_name'],
                            'create_variant': default_create_variant,
                            'att_id': False
                        }
                        if ('id' in attcomb):
                            if (attcomb["id"]):
                                if (len(attcomb["id"])):
                                    att["att_id"] = attcomb["id"]
                        if (att["att_id"]==False):
                            namecap = namecap.strip()
                            namecap = namecap[0].upper()+namecap[1:]
                            att["name"] = namecap
                        if ('create_variant' in attcomb):
                            att['create_variant'] = attcomb['create_variant']
                        else:
                            variations[vindex]["default_code"] = variations[vindex]["default_code"]+namecap+":"+attcomb['value_name']+";"
                        #_logger.info(att)
                        if (att["att_id"]):
                            # ML Attribute , we could search first...
                            #attribute = self.env['product.attribute'].search([('name','=',att['name']),('meli_default_id_attribute','!=',False)])
                            #if (len(attribute)==0):
                            # ningun atributo con ese nombre asociado
                            ml_attribute = self.env['mercadolibre.category.attribute'].search( [('att_id','=',att['att_id'])], limit=1)
                            attribute = []
                            if (len(ml_attribute)==1):
                                attribute = self.env['product.attribute'].search([('meli_default_id_attribute','=',ml_attribute.id)])
                            if (len(attribute)==0):
                                attribute = self.env['product.attribute'].search([('name','=',att['name'])])
                        else:
                            #customizado
                            #_logger.info("Atributo customizado:"+str(namecap))
                            attribute = self.env['product.attribute'].search([('name','=',namecap),('meli_default_id_attribute','=',False)])
                            _logger.info(attribute)

                            if (attcomb['name']!=namecap):
                                attribute_duplicates = self.env['product.attribute'].search([('name','=',attcomb['name']),('meli_default_id_attribute','=',False)])
                                _logger.info("attribute_duplicates:")
                                _logger.info(attribute_duplicates)
                                if (len(attribute_duplicates)>=1):
                                    #archive
                                    _logger.info("attribute_duplicates:",len(attribute_duplicates))
                                    for attdup in attribute_duplicates:
                                        _logger.info("duplicate:"+attdup.name+":"+str(attdup.id))
                                        attdup_line =  self.env[prod_att_line].with_context(create_product_variant=create_variations).search([('attribute_id','=',attdup.id),('product_tmpl_id','=',product_template.id)])
                                        if (len(attdup_line)):
                                            for attline in attdup_line:
                                                attline.with_context(create_product_variant=create_variations).unlink()

                            #buscar en las lineas existentes
                            if (len(attribute)>1):
                                att_line = self.env[prod_att_line].with_context(create_product_variant=create_variations).search([('attribute_id','in',attribute.ids),('product_tmpl_id','=',product_template.id)])
                                _logger.info(att_line)
                                if (len(att_line)):
                                    _logger.info("Atributo ya asignado!")
                                    attribute = att_line.attribute_id

                        attribute_id = False
                        if (len(attribute)==1):
                            attribute_id = attribute.id
                        elif (len(attribute)>1):
                            _logger.error("Attributes duplicated names!!!")
                            attribute_id = attribute[0].id

                        #_logger.info(attribute_id)
                        if attribute_id:
                            #_logger.info(attribute_id)
                            pass
                        else:
                            #_logger.info("Creating attribute:")
                            attribute_id = self.env['product.attribute'].create({ 'name': att['name'],'create_variant': att['create_variant'] }).id

                        if (att['create_variant']==default_create_variant):
                            #_logger.info("published_att_variants")
                            published_att_variants = True

                        if (attribute_id):
                            #_logger.info("Publishing attribute")
                            attribute_value_id = self.env['product.attribute.value'].search([('attribute_id','=',attribute_id),('name','=',att['value_name'])]).id
                            #_logger.info(_logger.info(attribute_id))
                            if attribute_value_id:
                                #_logger.info(attribute_value_id)
                                pass
                            else:
                                _logger.info("Creating attribute value:"+str(att))
                                if (att['value_name']!=None):
                                    attribute_value_id = self.env['product.attribute.value'].create({'attribute_id': attribute_id,'name': att['value_name']}).id

                            if (attribute_value_id):
                                #_logger.info("attribute_value_id:")
                                #_logger.info(attribute_value_id)
                                #search for line ids.
                                attribute_line =  self.env[prod_att_line].with_context(create_product_variant=create_variations).search([('attribute_id','=',attribute_id),('product_tmpl_id','=',product_template.id)])
                                #_logger.info(attribute_line)
                                if (attribute_line and attribute_line.id):
                                    #_logger.info(attribute_line)
                                    pass
                                else:
                                    #_logger.info("Creating att line id:")
                                    att_vals = prepare_attribute( product_template_id=product_template.id, attribute_id=attribute_id, attribute_value_id=attribute_value_id )
                                    attribute_line =  self.env[prod_att_line].with_context(create_product_variant=create_variations).create(att_vals)

                                if (attribute_line):
                                    #_logger.info("Check attribute line values id.")
                                    #_logger.info("attribute_line:")
                                    #_logger.info(attribute_line)
                                    if (attribute_line.value_ids):
                                        #check if values
                                        #_logger.info("Has value ids:")
                                        #_logger.info(attribute_line.value_ids.ids)
                                        if (attribute_value_id in attribute_line.value_ids.ids):
                                            #_logger.info(attribute_line.value_ids.ids)
                                            pass
                                        else:
                                            #_logger.info("Adding value id")
                                            if attribute_value_id not in attribute_line.value_ids.ids:
                                                attribute_line.value_ids = [(4,attribute_value_id)]
                                    else:
                                        #_logger.info("Adding value id")
                                        if attribute_value_id not in attribute_line.value_ids.ids:
                                            attribute_line.value_ids = [(4,attribute_value_id)]

        _logger.info("_get_variations:"+str(variations))

        return published_att_variants


    def _get_variations(self, variations):
        """
        Construye las líneas de atributos del template a partir de las variations
        de MercadoLibre en un solo paso, evitando escribir sobre attribute_line.value_ids
        de forma incremental (lo que dispara _create_variant_ids en estados intermedios).
        """

        _logger.info("_get_variations: %s", len(variations))

        product = self
        product_template = product.product_tmpl_id

        ProductAttribute = self.env['product.attribute']
        ProductAttributeValue = self.env['product.attribute.value']
        ProdAttLine = self.env[prod_att_line]

        # key -> datos agregados del atributo
        aggregated_attrs = {}

        published_att_variants = False

        vindex = -1
        for variation in variations:
            vindex += 1
            if 'attribute_combinations' not in variation:
                continue

            variations[vindex].setdefault("default_code", "")

            for attcomb in variation['attribute_combinations']:
                namecap = attcomb.get('name') or ''
                if not namecap:
                    continue

                value_name = attcomb.get('value_name')
                create_variant = attcomb.get('create_variant', default_create_variant)
                att_id = attcomb.get('id') or False

                if not att_id:
                    namecap_strip = namecap.strip()
                    if namecap_strip:
                        namecap = namecap_strip[0].upper() + namecap_strip[1:]

                key = att_id or namecap

                data = aggregated_attrs.setdefault(key, {
                    'name': namecap,
                    'att_id': att_id,
                    'create_variant': create_variant,
                    'value_names': set(),
                })

                # si viene create_variant en el attcomb, pisamos el default
                if 'create_variant' in attcomb:
                    data['create_variant'] = attcomb['create_variant']

                if value_name:
                    data['value_names'].add(value_name)

                if 'create_variant' not in attcomb:
                    variations[vindex]["default_code"] += "%s:%s;" % (namecap, value_name)

        new_lines_vals = []

        for key, data in aggregated_attrs.items():
            name = data['name']
            att_id = data['att_id']
            create_variant = data['create_variant']
            value_names = [vn for vn in data['value_names'] if vn]

            if not value_names:
                continue

            # buscar/crear product.attribute
            if att_id:
                ml_attribute = self.env['mercadolibre.category.attribute'].search(
                    [('att_id', '=', att_id)], limit=1
                )
                attribute = ProductAttribute.browse()
                if ml_attribute:
                    attribute = ProductAttribute.search(
                        [('meli_default_id_attribute', '=', ml_attribute.id)],
                        limit=1
                    )
                if not attribute:
                    attribute = ProductAttribute.search([('name', '=', name)], limit=1)
            else:
                attribute = ProductAttribute.search(
                    [('name', '=', name), ('meli_default_id_attribute', '=', False)],
                    limit=1
                )

            if not attribute:
                attribute = ProductAttribute.create({
                    'name': name,
                    'create_variant': create_variant,
                })
            elif len(attribute) > 1:
                _logger.error("Attributes duplicated names for %s -> %s", name, attribute.ids)
                attribute = attribute[0]

            # aquí seguimos usando create_variant a nivel atributo solo para el flag
            if create_variant == default_create_variant:
                published_att_variants = True

            # buscar/crear valores
            value_ids = []
            for vname in sorted(value_names):
                val = ProductAttributeValue.search(
                    [('attribute_id', '=', attribute.id), ('name', '=', vname)],
                    limit=1
                )
                if not val:
                    _logger.info("Creating attribute value for attribute %s: %s", attribute.name, vname)
                    val = ProductAttributeValue.create({
                        'attribute_id': attribute.id,
                        'name': vname,
                    })
                value_ids.append(val.id)

            if not value_ids:
                continue

            existing_line = ProdAttLine.search([
                ('attribute_id', '=', attribute.id),
                ('product_tmpl_id', '=', product_template.id),
            ], limit=1)

            new_lines_vals.append({
                'id': existing_line.id if existing_line else False,
                'attribute_id': attribute.id,
                'value_ids': value_ids,
            })

        if new_lines_vals:
            commands = [(5, 0, 0)]  # limpiar líneas actuales

            for line_vals in new_lines_vals:
                commands.append((
                    0, 0, {
                        'attribute_id': line_vals['attribute_id'],
                        'value_ids': [(6, 0, line_vals['value_ids'])],
                        # Ojo: ya no pasamos create_variant aquí
                    }
                ))

            _logger.info("_get_variations: writing attribute_line_ids in one shot: %s", new_lines_vals)

            product_template.write({'attribute_line_ids': commands})

        _logger.info("_get_variations final variations: %s", variations)
        return published_att_variants


    def is_variant_in_combination( self, ml_var_comb_default_code, var_default_code ):
        splits = ml_var_comb_default_code.split(";")
        is_in = True
        for att in splits:
            att_closed = att+";"
            if not att_closed in var_default_code:
                is_in = False
                break;
        return is_in

    def product_fix_variant( self ):
        # ptmpl: attribute_lines = self.valid_product_template_attribute_line_ids.filtered(lambda ptal: ptal not in necessary_attribute_lines)
        # este da nulo: variant = self._get_variant_for_combination(combination)
        # combination product.template.attribute.value(2805, 2806, 2809, 2807, 2808, 2810)
        # filtered_combination = combination._without_no_variant_attributes()
        #filtered_combination: 0.product.template.attribute.value(2806, 2809, 2807, 2808)
        # el combination_indices son los variant.product_template_attribute_value_ids en formato array de IDS

        #product_template
        #def _get_variant_for_combination(self, combination):
        #    self.ensure_one()
        #    filtered_combination = combination._without_no_variant_attributes()
        #    return self.env['product.product'].browse(self._get_variant_id_for_combination(filtered_combination))

        #(2, ID) remove and delete
        # (3, ID) cut the link to the linked record with id = ID (delete the relationship between the two objects but does not delete the target object itself)

        #@api.depends('product_template_attribute_value_ids')
        #def _compute_combination_indices( self ):
        #    for product in self:
        #        product.combination_indices = product.product_template_attribute_value_ids._ids2str()
        return

    def _fetch_meli_user_product_id( self, meli_id=None, meli_id_variation=None, meli=False, config=False, item_json=None ):
        
        upid = None
        upids = []

        #_logger.info("meli_oerp > _fetch_meli_user_product_id > meli_id:"+str(meli_id)+" meli_id_variation:"+str(meli_id_variation))
        
        if not meli_id:
            return upid
        
        if not item_json:
            return upid
        
        if (item_json  and "user_product_id" in item_json and item_json["user_product_id"]):
            upid = item_json["user_product_id"]
        
        if ( "variations" in item_json and len(item_json["variations"]) ):

            for var in item_json["variations"]:
                vupid = var.get("user_product_id") if isinstance(var, dict) else None
                if (meli_id_variation and str(var["id"])==str(meli_id_variation)):
                    #_logger.info("meli_oerp > _fetch_meli_user_product_id > found! "+str(var))
                    # exact variation requested -> return its own user_product_id
                    if vupid:
                        upid = vupid
                        return upid
                else:
                    if vupid:
                        upid = vupid
                        if vupid not in upids:
                            upids.append(vupid)

            if (not meli_id_variation):
                # A2 fix (ticket un caso): do NOT return the list-string str(upids)
                # (e.g. "['MLMU123']"). It used to be persisted verbatim into
                # meli_user_product_id, which broke the user-products stock push
                # (degraded to standard -> not_modifiable -> stranded, the
                # "no posted stock try" signature). With no specific variation
                # requested, only return a user_product_id when it is unambiguous:
                # a single distinct variation-level upid; otherwise fall back to the
                # item-level upid (if any) or None. Never fabricate a value.
                if len(upids) == 1:
                    return upids[0]
                item_upid = item_json.get("user_product_id")
                return item_upid or None

        return upid

    def product_meli_get_product( self, context=None, meli_id=None, import_images=True ):
        company = self.env.user.company_id

        config = company
        context = context or self.env.context
        product_obj = self.env['product.product']
        uomobj = self.env[uom_model]
        #pdb.set_trace()

        product = self
        meli_id = meli_id or product.meli_id

        _logger.info("product_meli_get_product: meli_id: "+str(meli_id))
        _logger.info(str(product.default_code))

        product_template_obj = self.env['product.template']
        product_template = product_template_obj.browse(product.product_tmpl_id.id)

        meli = self.env['meli.util'].get_new_instance(company)

        try:
            response = meli.get("/items/"+str(meli_id), { 'access_token': meli.access_token, 'include_attributes': 'all' } )
            #_logger.info(response)
            rjson = response.json()
            if rjson and 'variations' in rjson:
                vindex = -1
                for var in rjson['variations']:
                    vindex = vindex+1
                    vjson = rjson['variations'][vindex]
                    meli_id_variation = ("id" in var and var["id"])
                    #_logger.info(meli_id_variation)
                    if meli_id_variation:
                        if "attributes" in vjson:
                            for att in vjson["attributes"]:
                                if ("id" in att and att["id"] == "SELLER_SKU"):
                                    rjson['variations'][vindex]["seller_sku"] = att["value_name"]
                                    if (len(rjson["variations"])==1):
                                        rjson['seller_sku'] = att["value_name"]

                                if ("id" in att and att["id"] == "GTIN"):
                                    rjson['variations'][vindex]["barcode"] = att["value_name"]
            #_logger.info(rjson)
        except IOError as e:
            _logger.info( "I/O error({0}): {1}".format(e.errno, e.strerror) )
            return {}
        except Exception as E:
            _logger.info( "Rare error" )
            _logger.info(E, exc_info=True)
            return {}

        des = ''
        desplain = ''
        vid = ''
        if 'error' in rjson:
            return {}

        #TODO: traer la descripcion: con
        #https://api.mercadolibre.com/items/{ITEM_ID}/description?access_token=$ACCESS_TOKEN
        if rjson and 'descriptions' in rjson:
            response2 = meli.get("/items/"+str(meli_id)+"/description", {'access_token':meli.access_token})
            rjson2 = response2.json()
            if 'text' in rjson2:
               des = rjson2['text']
            if 'plain_text' in rjson2:
               desplain = rjson2['plain_text']
            if (len(des)>0):
                desplain = des

            #publication specific banner
            mlbanner = product.meli_mercadolibre_banner or product_template.meli_mercadolibre_banner
            #configuration banner
            # [un caso] Paso por CATEGORIA, entre lo asignado a mano y el banner global de la config.
            # Devuelve vacio si nadie cargo categorias en las plantillas => la cadena queda igual
            # que antes. Pedido de Moldeo, 26-ago-2026.
            mlbanner = mlbanner or self.env["mercadolibre.banner"]._meli_banner_for_product(product)
            mlbanner = mlbanner or (config and config.mercadolibre_banner)
            if (mlbanner):
                #get the text, not the header nor the footer
                desplain = mlbanner.get_from_ml_description(desplain)



        #TODO: verificar q es un video
        if 'video_id' in rjson and rjson['video_id']:
            vid = rjson['video_id']

        #TODO: traer las imagenes
        #TODO:
        #pictures = rjson['pictures']
        #if pictures and len(pictures):
            #remove all meli images not in pictures:
        #    product._meli_remove_images_unsync( product_template, pictures )
        #    product._meli_set_images(product_template=product_template, pictures=pictures, rjson=rjson)

        #categories
        # [caso de un cliente] Savepoint: un fallo SQL en _meli_set_category abortaba la tx y
        # TODO lo posterior de la sync (precio, posting.search, ...) caia con InFailedSqlTransaction.
        try:
            with self.env.cr.savepoint():
                product._meli_set_category( product_template, rjson['category_id'], meli=meli, config=config )
        except Exception as e:
            _logger.error(e, exc_info=True)

        #prices
        force_price_for_variant = True

        # if 2 or more variations, its a variant publication, one price for all else one for each product variant as they are independent
        if "variations" in rjson and len(rjson["variations"])>1:
            force_price_for_variant = False

        # [caso-K20] Con una oferta activa ML devuelve en 'price' el precio CON DESCUENTO y en
        # 'original_price' el de lista. Al importar, el precio de Odoo es el de LISTA: la oferta
        # es de ML y vence; si se copia a la lista de precios, Odoo queda con el precio rebajado.
        meli_list_price = rjson.get('price')
        try:
            if rjson.get('original_price') and float(rjson['original_price']) > float(rjson['price'] or 0):
                meli_list_price = rjson['original_price']
        except Exception:
            meli_list_price = rjson.get('price')

        try:
            if (float(rjson['price'])>=0.0):
                product._meli_set_product_price( product_template, meli_list_price, force_variant=force_price_for_variant, config=config )
        except Exception as e:
            _logger.info(e, exc_info=True)
            rjson['price'] = 0.0

        imagen_id = ''
        meli_dim_str = ''
        if ('dimensions' in rjson):
            if (rjson['dimensions']):
                meli_dim_str = rjson['dimensions']

        if ('pictures' in rjson):
            if (len(rjson['pictures'])>0):
                imagen_id = rjson['pictures'][0]['id']

        try:
            if (float(rjson['price'])>=0.0):
                product._meli_set_product_price( product_template, meli_list_price )
        except Exception as e:
            _logger.info(e, exc_info=True)
            rjson['price'] = 0.0

        try:
            rjson['warranty'] = rjson['warranty']
        except:
            pass;

        meli_fields = {
            'name': str(rjson['title']),
            #'default_code': rjson['id'],
            'meli_imagen_id': imagen_id,
            #'meli_post_required': True,
            'meli_id': rjson['id'],
            'meli_title': str(rjson['title']),
            'meli_family_name': meli_family_name_clean(rjson.get('family_name')),
            'meli_description': desplain,
            'meli_listing_type': rjson['listing_type_id'],
            'meli_buying_mode':rjson['buying_mode'],
            'meli_price': str(rjson['price']),
            'meli_price_fixed': True,
            'meli_currency': rjson['currency_id'],
            'meli_condition': rjson['condition'],
            'meli_available_quantity': rjson.get('available_quantity', 0), #if it does not have available_quantity, it defaults to 0,
            'meli_warranty': rjson['warranty'],
            'meli_imagen_link': rjson['thumbnail'],
            'meli_video': str(vid),
            'meli_dimensions': meli_dim_str,
        }

        tmpl_fields = {
          'name': meli_fields["name"],
          'description_sale': desplain,
          #'company_id': company.id,
          #'name': str(rjson['id']),
          #'lst_price': ml_price_convert,
          'meli_title': meli_fields["meli_title"],
          'meli_family_name': meli_fields["meli_family_name"],
          'meli_description': meli_fields["meli_description"],
          #'meli_category': meli_fields["meli_category"],
          'meli_listing_type': meli_fields["meli_listing_type"],
          'meli_buying_mode': meli_fields["meli_buying_mode"],
          'meli_price': meli_fields["meli_price"],
          'meli_currency': meli_fields["meli_currency"],
          'meli_condition': meli_fields["meli_condition"],
          'meli_warranty': meli_fields["meli_warranty"],
          'meli_dimensions': meli_fields["meli_dimensions"]
        }

        if (product.name and not company.mercadolibre_overwrite_variant):
            del meli_fields['name']
        if (product_template.name and not company.mercadolibre_overwrite_template):
            del tmpl_fields['name']
        if (product_template.description_sale or not company.mercadolibre_overwrite_template):
            del tmpl_fields['description_sale']

        has_user_product_id = product._fetch_meli_user_product_id( meli_id=meli_id, meli_id_variation=None, meli=meli, config=config, item_json=rjson )
        if (has_user_product_id):
            meli_fields["meli_user_product_id"] = has_user_product_id
            tmpl_fields["meli_user_product_id"] = has_user_product_id

        if ("catalog_listing" in rjson):
            meli_fields["meli_catalog_listing"] = rjson["catalog_listing"]
            if (meli_fields["meli_catalog_listing"]==True):
                tmpl_fields["meli_catalog_listing"] = True

            if ("automatic_relist" in rjson):
                meli_fields["meli_catalog_automatic_relist"] = rjson["automatic_relist"]
                if (meli_fields["meli_catalog_listing"]==True):
                    tmpl_fields["meli_catalog_automatic_relist"] = True

            if ("catalog_product_id" in rjson):
                meli_fields["meli_catalog_product_id"] = rjson["catalog_product_id"]
                if (meli_fields["meli_catalog_listing"]==True):
                    tmpl_fields["meli_catalog_product_id"] = rjson["catalog_product_id"]

            if ("item_relations" in rjson):
                meli_fields["meli_catalog_item_relations"] = rjson["item_relations"]
                if (meli_fields["meli_catalog_listing"]==True):
                    tmpl_fields["meli_catalog_item_relations"] = rjson["item_relations"]

        product.write( meli_fields )
        product_template.write( tmpl_fields )
        # ML -> Odoo: populate MELI "Plantilla" tab fields from item attributes.
        # Package dims overwrite (ML authoritative); brand/model/gender fill-empty.
        product._meli_import_template_attributes( product_template, rjson )
        meli_available_quantity = rjson.get('available_quantity', 0)
        if (meli_available_quantity >=0):
            # ERROR-012: `config` (= company aca) decide la politica de facturacion.
            UpdateProductType(product_template, config=config)
            #TODO: agregar parametro para esto: ml_auto_website_published_if_available  default true
            if (1==1 and meli_available_quantity >0):
                product_template.website_published = True

        #TODO: agregar parametro para esto: ml_auto_website_unpublished_if_not_available default false
        if (1==2 and meli_available_quantity ==0):
            product_template.website_published = False

        posting_fields = {
            'posting_date': str(datetime.now()),
            'meli_id':rjson['id'],
            'product_id':product.id,
            'name': 'Post ('+str(product.meli_id)+'): ' + product.meli_title
        }

        posting = self.env['mercadolibre.posting'].search([('meli_id','=',rjson['id'])])
        posting_id = posting.id

        if not posting_id:
            posting = self.env['mercadolibre.posting'].create((posting_fields))
            posting_id = posting.id
            if (posting):
                posting.posting_query_questions()
        else:
            posting.write({'product_id':product.id })
            posting.posting_query_questions()

        b_search_nonfree_ship = False
        if ('shipping' in rjson):

            if "logistic_type" in rjson["shipping"]:
                product.meli_shipping_logistic_type = rjson["shipping"]["logistic_type"]

            if "free_shipping" in rjson["shipping"]:
                product.meli_shipping_free = rjson["shipping"]["free_shipping"]

            att_shipping = {
                'name': 'Con envío',
                'create_variant': default_no_create_variant
            }
            if ('variations' in rjson):
                #_logger.info("has variations")
                pass
            else:
                rjson['variations'] = []

            if ('free_methods' in rjson['shipping']):
                att_shipping['value_name'] = 'Sí'
                #buscar referencia del template correspondiente
                b_search_nonfree_ship = True
            else:
                att_shipping['value_name'] = 'No'

            rjson['variations'].append({'attribute_combinations': [ att_shipping ]})

        #_logger.info(rjson['variations'])
        #COMPLETING ATTRIBUTES VARIATION INFORMATION FROM /items/[MLID]/variations/[VARID]...
        if ('variations' in rjson and 1==1):
            vindex = -1
            realmeliv = 0
            for variation in rjson['variations']:
                vindex = vindex+1
                #_logger.info(variation)
                _logger.info(rjson['variations'][vindex])
                if 'id' in rjson['variations'][vindex]:
                    _logger.info(vid)
                    realmeliv = realmeliv+1
                    vid = rjson['variations'][vindex]['id']
                    #resvar = meli.get("/items/"+str(product.meli_id)+"/variations/"+str(vid), {'access_token':meli.access_token})
                    #vjson = resvar.json()
                    vjson = variation
                    if ( "error" in vjson ):
                        continue;
                    if ("attributes" in vjson):
                        rjson['variations'][vindex]["attributes"] = vjson["attributes"]
                        for att in vjson["attributes"]:
                            if ("id" in att and att["id"] == "SELLER_SKU"):
                                rjson['variations'][vindex]["seller_sku"] = att["value_name"]
            _logger.info(rjson['variations'])
            #_logger.info("realmeliv:"+str(realmeliv))
            if ( realmeliv>0 and 1==1 ):
                #associate var ids for every variant
                product_template.meli_pub_as_variant = True
                if (not product_template.meli_pub_principal_variant
                    or not product_template.meli_pub_principal_variant.id == product.id):
                    for variant in product_template.product_variant_ids:
                        if not product_template.meli_pub_principal_variant:
                            product_template.meli_pub_principal_variant = variant
                        for variation in rjson['variations']:
                            has_ml_sku = "seller_sku" in variation and variation["seller_sku"]
                            import_var_id = has_ml_sku and variant.default_code == variation["seller_sku"]
                            #import_var_id = not has_ml_sku
                            if import_var_id:
                                variant.meli_id_variation = variation["id"]
                                variant.meli_pub = True
                                variant.meli_id = product.meli_id
                                variant.meli_available_quantity = variation["available_quantity"]

        published_att_variants = False
        if (company.mercadolibre_update_existings_variants and 'variations' in rjson):
            published_att_variants = self._get_variations( rjson['variations'])
            _logger.info("after _get_variations > product_template.product_variant_ids: "+str(product_template.product_variant_ids))
            #reset product....since variants changed
            update_pvid = True
            for pv in product_template.product_variant_ids:
                if product.id==pv.id:
                    update_pvid = False
            if update_pvid:
                product = product_template.product_variant_ids and product_template.product_variant_ids[0]

        #_logger.info("product_uom_id")
        product_uom_id = uomobj.search([('name','=','Unidad(es)')])
        if (product_uom_id.id==False):
            product_uom_id = 1
        else:
            product_uom_id = product_uom_id.id

        _product_id = product.id
        _product_name = product.name
        _product_meli_id = product.meli_id

        #this write pull the trigger for create_variant_ids()...
        #_logger.info("rewrite to create variants")
        if (company.mercadolibre_update_existings_variants):
            product_template.write({ 'attribute_line_ids': product_template.attribute_line_ids  })
        #_logger.info("published_att_variants:"+str(published_att_variants))
        if (published_att_variants):
            product_template.meli_pub_as_variant = True

            #_logger.info("Auto check product.template meli attributes to publish")
            for line in  product_template.attribute_line_ids:
                if (line.id not in product_template.meli_pub_variant_attributes.ids):
                    if (line.attribute_id.create_variant):
                        product_template.meli_pub_variant_attributes = [(4,line.id)]

            #_logger.info("check variants")
            for variant in product_template.product_variant_ids:
                #_logger.info("Created variant:")
                #_logger.info(variant)
                variant.meli_pub = product_template.meli_pub
                variant.meli_id = rjson['id']
                #variant.default_code = rjson['id']
                #variant.name = rjson['title'].encode("utf-8")
                has_sku = False

                _v_default_code = ""
                for att in att_value_ids(variant):
                    _v_default_code = _v_default_code + att.attribute_id.name+':'+att.name+';'
                #_logger.info("_v_default_code: " + _v_default_code)
                nv = 0
                for variation in rjson['variations']:
                    if variation["default_code"]:
                        nv = nv + 1
                for variation in rjson['variations']:
                    _logger.info(variation)
                    _logger.info("variation[default_code]: " + variation["default_code"])
                    is_v_comb = variant.is_variant_in_combination( variation["default_code"], _v_default_code )
                    _logger.info("variation[default_code]: " + variation["default_code"]+" is_v_comb:"+str(is_v_comb))
                    if ( len(variation["default_code"]) and (is_v_comb or ( nv==1 and 1==len(product_template.product_variant_ids))) ):
                        if ("seller_custom_field" in variation or "seller_sku" in variation):
                            #_logger.info("has_sku")
                            #_logger.info(variation["seller_custom_field"])
                            try:
                                variant.default_code = ("seller_sku" in variation and variation["seller_sku"]) or ("seller_custom_field" in variation and variation["seller_custom_field"])
                                _logger.info("Assigned:"+str(variant.default_code))
                            except:
                                pass;
                            variant.meli_id_variation = variation["id"]
                            has_sku = True
                        #else:
                        #    variant.default_code = variant.meli_id+'-'+_v_default_code

                        if ("barcode" in variation):
                            try:
                                bcodes = self.env["product.product"].sudo().search([('barcode','=',variation["barcode"]),('active','=',True)])
                                bcodes_archived = self.env["product.product"].sudo().search([('barcode','=',variation["barcode"]),('active','=',False)])

                                if not bcodes and bcodes_archived:
                                    _logger.error("Error barcode already defined! In archived product variant!!"+str(variation["barcode"]))
                                    bcodes = bcodes_archived

                                if bcodes and len(bcodes):
                                    _logger.error("Error barcode already defined! "+str(variation["barcode"]))
                                else:
                                    variant.barcode = variation["barcode"]
                            except:
                                pass;

                            variant.meli_id_variation = variation["id"]
                            has_sku = True
                        variant.meli_available_quantity = variation["available_quantity"]
                    elif (is_v_comb and "id" in variation):
                        variant.meli_id_variation = variation["id"]
                        variant.meli_available_quantity = variation["available_quantity"]
                        #TODO post message to force user to set default_code and meli sku
                        if ("seller_custom_field" in variation or "seller_sku" in variation):
                            _logger.info("has_sku (no default_code)")
                            #_logger.info(variation["seller_custom_field"])
                            try:
                                #if not variant.default_code:
                                variant.default_code = ("seller_sku" in variation and variation["seller_sku"]) or ("seller_custom_field" in variation and variation["seller_custom_field"])
                                _logger.info("Assigned:"+str(variant.default_code))
                            except:
                                pass;
                            has_sku = True

                        if ("barcode" in variation):
                            try:
                                bcodes = self.env["product.product"].sudo().search([('barcode','=',variation["barcode"]),('active','=',True)])
                                bcodes_archived = self.env["product.product"].sudo().search([('barcode','=',variation["barcode"]),('active','=',False)])

                                if not bcodes and bcodes_archived:
                                    _logger.error("Error barcode already defined! In archived product variant!!"+str(variation["barcode"]))
                                    bcodes = bcodes_archived

                                if bcodes and len(bcodes):
                                    _logger.error("Error barcode already defined! "+str(variation["barcode"]))
                                else:
                                    variant.barcode = variation["barcode"]
                            except:
                                pass;

                if (has_sku):
                    variant.set_bom()

                #_logger.info('meli_pub_principal_variant')
                #_logger.info(product_template.meli_pub_principal_variant.id)
                if (product_template.meli_pub_principal_variant.id is False):
                    #_logger.info("meli_pub_principal_variant set!")
                    product_template.meli_pub_principal_variant = variant
                    product = variant

                if (_product_id==variant.id):
                    product = variant
        else:
            #NO TIENE variantes pero tiene SKU
            _logger.error("NO TIENE variantes pero tiene SKU "+str(rjson))
            seller_sku = None
            barcode = None

            if not seller_sku and "attributes" in rjson:
                for att in rjson['attributes']:
                    if att["id"] == "SELLER_SKU":
                        seller_sku = att["values"][0]["name"]
                    if att["id"] == "GTIN":
                        barcode = att["values"][0]["name"]

            if (not seller_sku and "seller_custom_field" in rjson):
                seller_sku = rjson["seller_custom_field"]

            if barcode and not product.barcode:
                try:
                    bcodes = self.env["product.product"].sudo().search([('barcode','=',barcode)])
                    bcodes_archived = self.env["product.product"].sudo().search([('barcode','=',barcode),('active','=',False)])

                    if not bcodes and bcodes_archived:
                        _logger.error("Error barcode already defined! In archived product variant!! "+str(barcode))
                        bcodes = bcodes_archived

                    if bcodes and len(bcodes):
                        _logger.error("Error barcode already defined! "+str(barcode))
                    else:
                        product.barcode = barcode
                        _logger.info("product.barcode: "+str(product.barcode))
                except:
                    _logger.error("Error updating barcode")
                    pass;

            if seller_sku and not product.default_code:
                product.default_code = seller_sku
                product.set_bom()


        #TODO: images complete
        pictures = rjson['pictures']
        if import_images:
            if pictures and len(pictures):
                #remove all meli images not in pictures:
                product._meli_remove_images_unsync( product_template, pictures )
                product._meli_set_images_x(product_template=product_template, pictures=pictures, rjson=rjson)

        if (company.mercadolibre_update_local_stock):
            # ERROR-012: ProductTypeWrite devuelve {} si no hay nada que cambiar, para no
            # disparar el recalculo de invoice_policy con un write inutil.
            _vals_type = ProductTypeWrite( product_template, config=company )
            if _vals_type:
                product_template.write( _vals_type )

            if (len(product_template.product_variant_ids)):
                for variant in product_template.product_variant_ids:

                    _product_id = variant.id
                    _product_name = variant.name
                    _product_meli_id = variant.meli_id

                    if (variant.meli_available_quantity != variant.virtual_available):
                        variant.product_update_stock(stock=variant.meli_available_quantity, meli=meli, config=company)
            else:
                product.product_update_stock(stock=product.meli_available_quantity, meli=meli, config=company)

        #assign envio/sin envio
        #si es (Con envio: Sí): asigna el meli_default_stock_product al producto sin envio (Con evio: No)
        if (b_search_nonfree_ship):
            ptemp_nfree = False
            ptpl_same_name = self.env['product.template'].search([('name','=',product_template.name),('id','!=',product_template.id)])
            #_logger.info("ptpl_same_name:"+product_template.name)
            #_logger.info(ptpl_same_name)
            if len(ptpl_same_name):
                for ptemp in ptpl_same_name:
                    #check if sin envio
                    #_logger.info(ptemp.name)
                    for line in ptemp.attribute_line_ids:
                        #_logger.info(line.attribute_id.name)
                        #_logger.info(line.value_ids)
                        es_con_envio = False
                        try:
                            line.attribute_id.name.index('Con env')
                            es_con_envio = True
                        except ValueError:
                            pass
                            #_logger.info("not con envio")
                        if (es_con_envio==True):
                            for att in line.value_ids:
                                #_logger.info(att.name)
                                if (att.name=='No'):
                                    #_logger.info("Founded")
                                    if (ptemp.meli_pub_principal_variant.id):
                                        #_logger.info("has meli_pub_principal_variant!")
                                        ptemp_nfree = ptemp.meli_pub_principal_variant
                                        if (ptemp_nfree.meli_default_stock_product):
                                            #_logger.info("has meli_default_stock_product!!!")
                                            ptemp_nfree = ptemp_nfree.meli_default_stock_product
                                    else:
                                        if (ptemp.product_variant_ids):
                                            if (len(ptemp.product_variant_ids)):
                                                ptemp_nfree = ptemp.product_variant_ids[0]

            if (ptemp_nfree):
                #_logger.info("Founded ptemp_nfree, assign to all variants")
                for variant in product_template.product_variant_ids:
                    variant.meli_default_stock_product = ptemp_nfree

        if (company.mercadolibre_update_existings_variants and 'attributes' in rjson):
            _logger.info("Update attributes: "+str(rjson['attributes']))
            product._get_non_variant_attributes(rjson['attributes'])
        _logger.info("End product_meli_get_product")
        return {}

    def set_bom(self, has_sku=True):
        #generar lista de materiales si y ssi existe un producto CON ENVIO/SIN ENVIO
        # CONDICION: tener un
        variant = self
        product_template = self.product_tmpl_id
        uomobj = self.env[uom_model]
        if (not ("mrp.bom" in self.env)):
            #_logger.info("no module mrp.bom")
            #_logger.error("Must install Manufacturing Module")
            return {}
        bom = self.env["mrp.bom"]
        bom_l = self.env["mrp.bom.line"]
        #_logger.info("set bom: " + str(has_sku))

        product_uom_id = uomobj.search([('name','=','Unidad(es)')])
        if (product_uom_id.id==False):
            product_uom_id = 1
        else:
            product_uom_id = product_uom_id.id

        if (has_sku and variant.default_code and len(variant.default_code)>2):
            E_S = variant.default_code[-2:]
            #_logger.info("check sin envio code")
            #_logger.info(E_S)
            if (E_S=="CE" or E_S=="SE"):
                #buscamos el sin envio
                #_logger.info("buscamos sin envio")
                sin_envio = variant.default_code[0:-2] + 'SE'
                #_logger.info(sin_envio)
                #pse = self.env["product.product"].search([('default_code','=',sin_envio),('name','=',variant.name)])
                pse = self.env["product.product"].search([  ('default_code','=',sin_envio),
                                                            ('product_tmpl_id','!=',product_template.id),
                                                            ('meli_master','!=',False)])
                if (len(pse)==0):
                    pse = self.env["product.product"].search([  ('default_code','=',sin_envio),
                                                                ('product_tmpl_id','!=',product_template.id)])

                if (len(pse)>1):
                    #pse = pse[0]
                    pse_master = False
                    pmin = 10000
                    for ps in pse:
                        if ps.categ_id:
                            _logger.info("cat/name: ")
                            _logger.info(ps.categ_id.display_name)
                            _logger.info(ps.display_name)
                            #if (ps.categ_id.parent_id==False):
                            _pmin = len(ps.categ_id.display_name)+len(ps.display_name)
                            if (_pmin<pmin):
                                pmin = _pmin
                                pse_master = ps
                                _logger.info("Seleccionado!:" + str(ps.display_name))
                    pse = pse_master

                if (pse):
                    #_logger.info("SE encontrado: " + sin_envio)
                    # igualar stock
                    variant.meli_available_quantity = pse.meli_available_quantity
                    #_logger.info("SE meli_available_quantity: " + str(pse.meli_available_quantity))
                    bom_list = bom.search([('product_tmpl_id','=',product_template.id),('product_id','=',variant.id)])
                    if (bom_list):
                        #_logger.info("bom_list:")
                        #_logger.info(bom_list)
                        pass
                    else:
                        #lista de materiales: KIT (phantom)
                        bl_fields = {
                            "product_tmpl_id": product_template.id,
                            "product_id": variant.id,
                            "type": "phantom",
                            "product_qty": 1,
                            "uom_id": product_uom_id  # 20.0: mrp.bom.product_uom_id -> uom_id
                        }
                        bom_list = bom.create(bl_fields)
                        #_logger.info("bom_list created:")
                        #_logger.info(bom_list)

                    if (bom_list):
                        #check line ids
                        lineids = bom_l.search([('bom_id','=',bom_list.id)])
                        if (lineids):
                            #check if lineids is ok
                            bomline_fields = {
                                'product_id': pse.id
                            }
                            lineids.write(bomline_fields)
                        else:
                            bomline_fields = {
                                'bom_id': bom_list.id,
                                'product_id': pse.id,
                                'uom_id': product_uom_id,  # 20.0: mrp.bom.line.product_uom_id -> uom_id
                                'product_qty': 1.0
                            }
                            lineids = bom_l.create(bomline_fields)
                            #_logger.info("bom_list line created")
                        variant.meli_default_stock_product = pse
                else:
                    _logger.info("SE no existe?")


    def product_meli_login(self ):

        company = self.env.user.company_id

        meli = self.env['meli.util'].get_new_instance(company)
        if meli.need_login():
            return meli.redirect_login()

    def product_meli_status_close( self ):
        company = self.env.user.company_id
        product_obj = self.env['product.product']
        product = self

        meli = self.env['meli.util'].get_new_instance(company)
        if meli.need_login():
            return meli.redirect_login()

        response = product.meli_id and meli.put_mini("/items/"+product.meli_id, { 'status': 'closed' }, {'access_token':meli.access_token})

        return {}

    def product_meli_block( self ):
        for product in self:
            product_tmpl = product.product_tmpl_id
            product.meli_update_stock_blocked = True;
            product_tmpl.meli_update_stock_blocked = True;

    def product_meli_unblock( self ):
        for product in self:
            product_tmpl = product.product_tmpl_id
            product.meli_update_stock_blocked = False;
            product_tmpl.meli_update_stock_blocked = False;

    def product_meli_status_pause( self, meli=False ):
        company = self.env.user.company_id
        product_obj = self.env['product.product']
        product = self
        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.need_login():
                return meli.redirect_login()

        for product in self:
            product_tmpl = product.product_tmpl_id
            response = product.meli_id and meli.put_mini("/items/"+product.meli_id, { 'status': 'paused' }, {'access_token':meli.access_token})

        return {}

    def product_meli_status_active( self, meli=False ):
        company = self.env.user.company_id
        product_obj = self.env['product.product']

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.need_login():
                return meli.redirect_login()

        if (meli):
            pass;
        else:
            return {}

        for product in self:
            product_tmpl = product.product_tmpl_id

            _logger.info("activating "+str(product.meli_id))
            response = product.meli_id and meli.put_mini("/items/"+product.meli_id, { 'status': 'active' }, {'access_token':meli.access_token})
            if (response):
                _logger.info(response.json())
            else:
                _logger.info("product_meli_status_active error")
                _logger.info(response)

        return {}

    def product_meli_delete( self ):

        company = self.env.user.company_id
        product_obj = self.env['product.product']
        product = self

        _logger.info("product_meli_delete "+str(product and product.name))

        if product.meli_status!='closed':
            self.product_meli_status_close()

        meli = self.env['meli.util'].get_new_instance(company)
        if meli.need_login():
            return meli.redirect_login()

        response = product.meli_id and meli.put_mini("/items/"+product.meli_id, { 'deleted': 'true' }, {'access_token':meli.access_token})

        rjson = response and response.json()
        _logger.info( rjson )
        ML_status = rjson["status"]
        if rjson and "error" in rjson:
            ML_status = rjson["error"]
        if rjson and "sub_status" in rjson:
            if len(rjson["sub_status"]) and ( rjson["sub_status"][0]=='deleted' or ( len(rjson["sub_status"])==2 and rjson["sub_status"][1]=='deleted') ):
                product.write({ 'meli_id': '','meli_id_variation': '' })

        return {}

    def product_meli_upload_image( self, meli=False, config=False ):

        company = self.env.user.company_id
        config = config or company

        product_obj = self.env['product.product']
        product = self

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.need_login():
                return meli.redirect_login()

        first_image_to_publish = get_first_image_to_publish( product )

        if first_image_to_publish==None or first_image_to_publish==False:
            return { 'error': 'item.image.required', 'status': 'error', 'message': 'no image to upload' }
        _logger.info("product_meli_upload_image: ")
        imagebin = base64.b64decode(first_image_to_publish)
        imageb64 = first_image_to_publish
        files = { 'file': ('image.jpg', imagebin, "image/jpeg"), }
        product_image = None
        try:
            hash = hashlib.blake2b()
            hash.update(imagebin)
            #product_image.meli_imagen_hash = hash.hexdigest()
            if (config.mercadolibre_do_not_use_first_image):
                product_image = variant_image_ids(product)[0]
                if (product_image):
                    product_image.meli_imagen_hash = hash.hexdigest()

        except:
            pass;
        response = meli.upload("/pictures", files, { 'access_token': meli.access_token } )

        rjson = response.json()
        if ("error" in rjson):
            #raise osv.except_osv( _('MELI WARNING'), _('No se pudo cargar la imagen en MELI! Error: %s , Mensaje: %s, Status: %s') % ( rjson["error"], rjson["message"],rjson["status"],))
            return rjson
            #return { 'status': 'error', 'message': 'not uploaded'}

        #_logger.info( rjson )

        if ("id" in rjson):
            #guardar id
            product.write( { "meli_imagen_id": rjson["id"], "meli_imagen_link": rjson["variations"][0]["url"] })
            if (product_image):
                product_image.meli_imagen_id = rjson["id"]
                product_image.meli_imagen_link = rjson["variations"][0]["secure_url"]
                product_image.meli_imagen_size = rjson["variations"][0]["size"]
            #asociar imagen a producto
            if product.meli_id:
                return rjson["id"]
                #response = meli.post("/items/"+product.meli_id+"/pictures", { 'id': rjson["id"] }, { 'access_token': meli.access_token } )
            else:
                return { 'status': 'warning', 'message': 'uploaded but not assigned' }

        return { 'status': 'success', 'message': 'uploaded and assigned' }

    def product_meli_upload_multi_images( self, meli=False, config=False  ):

        company = self.env.user.company_id
        config = config or company

        product_obj = self.env['product.product']
        product = self

        banner_images = config and "mercadolibre_banner" in config and config.mercadolibre_banner and "images_id" in config.mercadolibre_banner and config.mercadolibre_banner.images_id

        if (not banner_images and variant_image_ids(product)==None and template_image_ids(product)==None):
            error = { 'error': 'product_meli_upload_multi_images error no images to upload', 'status': 'error', 'message': 'no images to upload' }
            _logger.error(str(error))
            return error

        image_ids = []

        #loop over images
        var_image_ids = variant_image_ids(product)
        #_logger.info("IMAGES ML (Variants): %s" % var_image_ids.ids)
        if (var_image_ids and len(var_image_ids)):
            for imix in range(0,len(var_image_ids)):
                if (company.mercadolibre_do_not_use_first_image and imix==0):
                    continue;
                _logger.info("Upload multi image var: "+str(imix))
                product_image = var_image_ids[imix]
                result = product._meli_upload_image( product_image, meli=meli, config=config )
                if isinstance(result, dict):
                    _logger.error("product_meli_upload_multi_images > image upload failed: " + str(result))
                    return result
                image_ids+= result

        product.write( { "meli_multi_imagen_id": "%s" % (image_ids) } )

        #loop over images
        tpl_image_ids = template_image_ids(product)
        #_logger.info("IMAGES ML (Template): %s" % tpl_image_ids.ids)
        if (tpl_image_ids and len(tpl_image_ids)):
            for imix in range(0,len(tpl_image_ids)):
                if (company.mercadolibre_do_not_use_first_image and imix==0):
                    continue;
                _logger.info("Upload multi image tpl: "+str(imix))
                product_image = tpl_image_ids[imix]
                result = product._meli_upload_image( product_image, meli=meli, config=config )
                if isinstance(result, dict):
                    _logger.error("product_meli_upload_multi_images > image upload failed: " + str(result))
                    return result
                image_ids+= result

        product.write( { "meli_multi_imagen_id": "%s" % (image_ids) } )

        if banner_images:
            for img in config.mercadolibre_banner.images_id:
                _logger.info("img: " + str(img))
                result = product._meli_upload_image( img, meli=meli, config=config )
                if isinstance(result, dict):
                    _logger.error("product_meli_upload_multi_images > image upload failed: " + str(result))
                    return result
                image_ids+= result

        product.write( { "meli_multi_imagen_id": "%s" % (image_ids) } )

        return image_ids

    def _meli_upload_image( self, product_image, meli=False, config=False ):

        company = self.env.user.company_id
        config = config or company

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)

        if meli and meli.need_login():
            return meli.redirect_login()

        image_ids = []
        field_image = get_image_full(product_image)
        if (field_image):
            imagebin = base64.b64decode( field_image )
            #files = { 'file': ('image.png', imagebin, "image/png"), }
            files = { 'file': ('image.jpg', imagebin, "image/jpeg"), }
            response = meli.upload("/pictures", files, { 'access_token': meli.access_token } )
            rjson = response and response.json()
            if ((rjson and "error" in rjson) or not rjson):
                if not rjson:
                    rjson = { "error": "Error subiendo imagen" }
                #raise osv.except_osv( _('MELI WARNING'), _('No se pudo cargar la imagen en MELI! Error: %s , Mensaje: %s, Status: %s') % ( rjson["error"], rjson["message"],rjson["status"],))
                return rjson
            elif 'id' not in rjson:
                _logger.error("_meli_upload_image: ML response missing 'id': " + str(rjson))
                return {"status": "error", "message": "ML image upload response missing 'id': " + str(rjson)}
            else:
                image_ids+= [ { 'id': rjson['id'] }]
                #c = c + 1
                _logger.info( "image_ids:" + str(image_ids) )
                image_uploaded = {}
                ilink = ""
                isize = ""
                if ('variations' in rjson):
                    if (len(rjson['variations'])):
                        #big one, first one XXX-F
                        image_uploaded = rjson['variations'][0]
                else:
                    image_uploaded = rjson

                if 'secure_url' in image_uploaded:
                    ilink = image_uploaded['secure_url']
                if 'size' in image_uploaded:
                    isize = image_uploaded['size']
                #_logger.info("SIZE: %s" % isize)
                #_logger.info("LINK: %s" % ilink)
                product_image.meli_imagen_id = rjson['id']
                product_image.meli_imagen_max_size = rjson['max_size']
                product_image.meli_imagen_link = ilink
                product_image.meli_imagen_size = isize
                try:
                    hash = hashlib.blake2b()
                    hash.update(imagebin)
                    product_image.meli_imagen_hash = hash.hexdigest()
                except:
                    pass;

        return image_ids

    def product_on_change_meli_banner(self, banner_id ):

        banner_obj = self.env['mercadolibre.banner']

        #solo para saber si ya habia una descripcion completada
        product_obj = self.env['product.product']
        product = self
        banner = banner_obj.browse( banner_id )

        #banner.description
        _logger.info( banner.description )
        result = ""
        if (banner.description!="" and banner.description!=False and product.meli_imagen_link!=""):
            imgtag = "<img style='width: 420px; height: auto;' src='%s'/>" % ( product.meli_imagen_link )
            result = banner.description.replace( "[IMAGEN_PRODUCTO]", imgtag )
            if (result):
                _logger.info( "result: %s" % (result) )
            else:
                result = banner.description

        return { 'value': { 'meli_description' : result } }


    def product_get_meli_update( self ):
                
        company = self.env.company or self.env.user.company_id
        
        #_logger.info("meli_oerp >> product_get_meli_update: " + str(company) )

        warningobj = self.env['meli.warning']
        product_obj = self.env['product.product']



        ML_status = "unknown"
        ML_sub_status = ""
        ML_permalink_edit = ""
        ML_permalink_api = ""
        ML_state = False
        meli = self.env['meli.util'].get_new_instance(company)

        if meli and meli.need_login():
            ML_status = "unknown"
            ML_permalink_edit = ""
            ML_permalink_api = ""
            ML_state = True

        for product in self:
            if product.meli_id and meli and not meli.need_login():
                response = meli.get("/items/"+product.meli_id, {'access_token':meli.access_token} )
                rjson = response.json()
                if "status" in rjson:
                    ML_status = rjson["status"]
                if "permalink" in rjson:
                    ML_permalink_edit = company.get_ML_LINK_URL(meli=meli)+str("publicaciones/")+str(product.meli_id)+str("/modificar")
                    ML_permalink_api = "/meli/item_api/%s" % product.meli_id  # un caso: sin token, lo resuelve Odoo
                if "error" in rjson:
                    ML_status = rjson["error"]
                if "sub_status" in rjson:
                    if len(rjson["sub_status"]):
                        ML_sub_status =  rjson["sub_status"][0]
                        if ( ML_sub_status =='deleted' ):
                            product.write({ 'meli_id': '','meli_id_variation': '' })

            product.meli_status = ML_status
            product.meli_sub_status = ML_sub_status
            product.meli_permalink_edit = ML_permalink_edit
            product.meli_permalink_api = ML_permalink_api
            product.meli_state = ML_state

    def _compute_meli_permalink(self):
        for product in self:
            product.meli_permalink = _meli_short_permalink(product.meli_id or '')

    def _is_value_excluded(self, att_value ):
        company = self.env.user.company_id
        if (company.mercadolibre_exclude_attributes):
            for att in company.mercadolibre_exclude_attributes:
                if (att.attribute_id.name == att_value.attribute_id.name):
                    if (att.name == att_value.name):
                        return True
        return False


    def _conditions_ok(self):
        conditionok = False
        product = self
        product_tmpl = self.product_tmpl_id

        att_to_pub = []
        for line in product_tmpl.meli_pub_variant_attributes:
            att_to_pub.append(line.attribute_id.name)
        #_logger.info(att_to_pub)

        for att in att_value_ids(product):
            if (att.attribute_id.name in att_to_pub):
                conditionok = True
            if (self._is_value_excluded(att)):
                product.meli_pub = False
                return False

        if (conditionok):
            product.meli_pub = True

        return conditionok

    #return all combinations for this product variants, based on tamplate attributes selected
    def _combination(self, lang=None):
        var_comb = False
        product = self
        product_tmpl = self.product_tmpl_id

        att_to_pub = []
        for line in product_tmpl.meli_pub_variant_attributes:
            att_odoo_name = line.attribute_id.name.capitalize()
            att_to_pub.append(att_odoo_name)

        if (len(att_to_pub)==0):
            return False

        price = False
        if (product.meli_price and float(product.meli_price)>0):
            price = product.meli_price
        qty = product.meli_available_quantity

        if (product_tmpl.meli_pub_principal_variant.id and price==False):
            price = product_tmpl.meli_pub_principal_variant.meli_price

        if (product_tmpl.meli_pub_principal_variant.id and (qty==False or qty==0)):
            qty = product_tmpl.meli_pub_principal_variant.meli_available_quantity

        if price==False:
            price = product.lst_price

        if (qty<0):
            qty = 0

        var_comb = {
            "attribute_combinations": [],
            "price": price,
            "available_quantity": qty,
        }
        if (product_tmpl.meli_pub_principal_variant.meli_imagen_id):
            if (len(product_tmpl.meli_pub_principal_variant.meli_imagen_id)):
               #TODO: picture for each variant
               var_comb["picture_ids"] = [ product_tmpl.meli_pub_principal_variant.meli_imagen_id]

        #customized attrs:
        customs = []
        for att in att_value_ids(product):
            if (att.attribute_id.name.capitalize() in att_to_pub):
                if (not att.attribute_id.meli_default_id_attribute.id):
                    customs.append(att)

        customs.sort(key=lambda x: x.attribute_id.name.capitalize(), reverse=True)
        sep = ""
        custom_name = ""
        custom_values = ""
        for att in customs:
            _att_name = att.with_context(lang=lang).attribute_id.name.capitalize() if lang else att.attribute_id.name.capitalize()
            _att_val  = att.with_context(lang=lang).name.capitalize() if lang else att.name.capitalize()
            custom_name = custom_name + sep + _att_name
            custom_values = custom_values + sep + _att_val
            sep = "."

        if (len(customs)):
            att_combination = {
                "name": custom_name,
                "value_name": custom_values.capitalize(),
            }
            var_comb["attribute_combinations"].append(att_combination)

        for att in att_value_ids(product):
            if (att.attribute_id.name.capitalize() in att_to_pub):
                if (att.attribute_id.meli_default_id_attribute.id):
                    if (att.attribute_id.meli_default_id_attribute.variation_attribute):
                        _val_name = att.with_context(lang=lang).name.capitalize() if lang else att.name.capitalize()
                        att_combination = {
                            "name":att.attribute_id.meli_default_id_attribute.name.capitalize(),
                            "id": att.attribute_id.meli_default_id_attribute.att_id,
                            "value_name": _val_name,
                        }
                        var_comb["attribute_combinations"].append(att_combination)

        return var_comb

    def _is_product_combination(self, variation, verbose=False ):

        verbose_resp = ""
        var_comb = False
        product = self
        product_tmpl = self.product_tmpl_id

        #_logger.info("_is_product_combination:")
        #_logger.info(variation)

        _self_combinations = product._combination()
        _map_combinations = {}
        #_logger.info('_self_combinations')
        #_logger.info(_self_combinations)

        #create odoo internal analog combination dictionary to compare with ML
        if (_self_combinations and 'attribute_combinations' in _self_combinations):
            for att in _self_combinations['attribute_combinations']:
                #_logger.info(att)
                _map_combinations[att["name"]] = str(att["value_name"]).capitalize()

        #_logger.info('_map_combinations')
        #_logger.info(_map_combinations)

        _is_p_comb = True

        #compara atributo por atributo, valor del atributo exacto de ML con el de Odoo (TODO: specific ml attribute lines for ML template, one2one ML att/value maps )
        if ('attribute_combinations' in variation):
            #check if every att combination exist in this product
            for att in variation['attribute_combinations']:
                #_logger.info("chech att:"+str(att["name"]))
                if verbose:
                    verbose_resp+= "att: "+str(att)

                if ( att["name"] in _map_combinations):
                    #_map_combinations[att["name"]].capitalize()==str(att["value_name"]).capitalize()
                    if (really_compare( _map_combinations[att["name"]], att["value_name"] )):
                        _is_p_comb = True
                        #_logger.info(_is_p_comb)
                    else:
                        _is_p_comb = False
                        #_logger.info(_is_p_comb)
                        if verbose:
                            verbose_resp+= "No match with  meli att: "+str(att)+" in odoo map combination: "+str(_map_combinations)

                        break
                else:
                    _is_p_comb = False
                    #_logger.info(_is_p_comb)
                    if verbose:
                        verbose_resp+= str(att["name"]).capitalize() + " not found in odoo map combination: "+str(_map_combinations)
                    break

        if (verbose):
            return verbose_resp

        return _is_p_comb

    def _validate_category_settings( self, body ):
        return body

    def product_post_variant(self,variant_principal):

        _logger.debug('[DEBUG] product_post_variant, assign meli_id')
        #import pdb; pdb.set_trace()
        for product in self:
            product_tmpl = self.product_tmpl_id
            if (variant_principal):
                product.meli_id = variant_principal.meli_id

    def _meli_category_requires_gtin( self, meli_category=None ):
        """True si la categoría de ML exige el atributo GTIN (tag 'required').

        Usa el catálogo YA importado `mercadolibre.category.attribute` (campo
        `required`, poblado desde GET /categories/{cat}/attributes). No hace
        llamadas a la API en runtime. 100% defensivo -> ante error asume False.
        """
        try:
            meli_category = meli_category if meli_category is not None else self.meli_category
            cat_id = meli_category and meli_category.meli_category_id
            if not cat_id:
                return False
            att = self.env['mercadolibre.category.attribute'].sudo().search([
                ('cat_id', '=', cat_id), ('att_id', '=', 'GTIN'), ('required', '=', True)
            ], limit=1)
            return bool(att)
        except Exception:
            _logger.exception("meli GTIN required check failed; assuming not required")
            return False

    def _meli_generate_barcode(self, config=None):
        """[un caso] Genera y GUARDA un código de barras para esta variante, si corresponde.

        Sólo actúa si: la plantilla tiene tildado "Generar código de barras", la variante NO tiene
        barcode, y hay prefijo configurado. **Nunca pisa un barcode existente**: un código cargado a
        mano es el real y el generado no vale más que ese.

        Se GUARDA en `barcode` (no se calcula al vuelo en cada publicación) para que el código sea
        estable: un GTIN que cambia entre publicaciones es peor que no tener ninguno.
        """
        self.ensure_one()
        product_tmpl = self.product_tmpl_id
        if self.barcode:
            return self.barcode
        if not (product_tmpl and product_tmpl.meli_autogenerate_gtin):
            return False

        company = self.env.user.company_id
        config = config or company
        prefix = (getattr(config, "mercadolibre_gtin_prefix", False)
                  or getattr(company, "mercadolibre_gtin_prefix", False) or "")
        prefix = "".join(c for c in str(prefix) if c.isdigit())
        if not prefix:
            _logger.warning("MELI GTIN: no hay prefijo configurado, no se genera para el producto %s", self.id)
            return False

        seq = getattr(config, "mercadolibre_gtin_sequence_id", False)
        if seq:
            correlativo = "".join(c for c in str(seq.next_by_id() or "") if c.isdigit())
        else:
            correlativo = str(self.id)

        base = (prefix + correlativo.rjust(12 - len(prefix), "0"))[:12]
        code = _meli_ean13_from_base(base)
        if not code or not _meli_is_valid_gtin(code):
            _logger.error("MELI GTIN: el código generado '%s' no es válido, no se guarda", code)
            return False

        # Un GTIN repetido en dos productos es peor que no tenerlo: se chequea antes de guardar.
        if self.search_count([("barcode", "=", code), ("id", "!=", self.id)]):
            _logger.error("MELI GTIN: el código generado '%s' ya está en otro producto, no se guarda "
                          "(revisar el prefijo y la secuencia).", code)
            return False

        self.barcode = code
        _logger.info("MELI GTIN: generado %s para el producto %s", code, self.id)
        return code

    def _meli_gtin_attribute( self, barcode, meli_category=None ):
        """Decide, category-aware, si mandar el atributo GTIN a MercadoLibre.

        Reglas:
        - `barcode` es GTIN/EAN/UPC válido -> {'id':'GTIN','value_name': barcode}.
        - `barcode` inválido/vacío + la categoría NO exige GTIN -> None (no se
          envía; evita el 400 'Product Identifier [GTIN] invalid format' y permite
          publicar productos cuyo barcode es en realidad un SKU interno).
        - `barcode` inválido + la categoría SÍ exige GTIN -> None + warning LEGIBLE
          (no se manda el SKU inválido; hay que cargar un EAN real). "Inventar" un
          GTIN queda como last-resort explícito (opt-in), NUNCA por default.

        Devuelve el dict del atributo, o None si no corresponde mandarlo.
        """
        if _meli_is_valid_gtin(barcode):
            return { "id": "GTIN", "value_name": str(barcode).strip() }
        if barcode and self._meli_category_requires_gtin(meli_category):
            _logger.warning(
                "MELI GTIN: la categoría exige un GTIN/EAN válido, pero el código '%s' no lo es "
                "(parece un SKU/código interno). No se envía como GTIN; cargá un EAN/GTIN real "
                "para poder publicar en esta categoría.", barcode)
        return None

    # ------------------------------------------------------------------ #
    # [26.653] GTIN con fallback: variante -> codigo padre de la plantilla -> componente del kit
    # ------------------------------------------------------------------ #
    _MELI_GTIN_KIT_PARAM = 'meli_oerp.gtin_kit_component_fallback'

    def _meli_gtin_kit_fallback_enabled(self):
        """Fallback al componente principal de un kit (BoM phantom). Gobernado por el parametro
        `meli_oerp.gtin_kit_component_fallback` ('1'/'0'). Sin el parametro: prendido SOLO si la
        base tiene el campo `template_barcode` en la plantilla (codigo de barras padre), para que
        en una base sin ese campo el GTIN que se manda no cambie."""
        icp = self.env['ir.config_parameter'].sudo()
        _get = getattr(icp, 'get_param', None) or icp.get_str  # Odoo 20: get_str
        val = _get(self._MELI_GTIN_KIT_PARAM, '')
        if val is None or val is False or str(val).strip() == '':
            return 'template_barcode' in self.env['product.template']._fields
        return str(val).strip().lower() not in ('0', 'false', 'no', 'off')

    def _meli_gtin_kit_component(self):
        """Componente principal del kit (BoM phantom) de esta variante, o vacio. Con un solo
        componente es ese; con varios, el primero por secuencia (queda en el log). Solo lectura."""
        self.ensure_one()
        if 'mrp.bom' not in self.env:
            return self.browse()
        try:
            boms = self.env['mrp.bom'].sudo()._bom_find(
                self, company_id=(self.company_id or self.env.company).id, bom_type='phantom')
            bom = boms.get(self) if isinstance(boms, dict) else boms[:1]
            if not bom:
                return self.browse()
            lines = bom.bom_line_ids.filtered(lambda l: l.product_id and l.product_id != self)
            try:
                lines = lines.filtered(lambda l: not l._skip_bom_line(self))
            except Exception:
                pass
            lines = lines.sorted(lambda l: (l.sequence, l.id))
            if not lines:
                return self.browse()
            if len(lines) > 1:
                _logger.info("MELI GTIN: el kit %s tiene %d componentes; se toma el primero por secuencia (%s)",
                             self.display_name, len(lines), lines[0].product_id.display_name)
            return lines[0].product_id
        except Exception as e:
            _logger.warning("MELI GTIN: no se pudo leer el kit de %s: %s", self.display_name, e)
            return self.browse()

    def _meli_gtin_code(self, _depth=0):
        """GTIN VALIDO a mandar a MercadoLibre para esta variante, o False. Orden:
          a) el codigo de barras de la variante, si es un GTIN valido;
          b) el codigo de barras padre de la plantilla (`template_barcode`), SOLO si la base tiene
             ese campo y es un GTIN valido (varias variantes pueden compartirlo: ML lo acepta);
          c) si es un kit (BoM phantom) sin codigo propio: el del componente principal (mismo orden,
             recursivo con tope), si el fallback de kit esta prendido.
        Sin `template_barcode` ni kit el resultado es el de siempre (el barcode valido de la variante).
        Los que llaman hacen `x._meli_gtin_code() or x.barcode` para conservar el aviso de barcode
        invalido de `_meli_gtin_attribute`."""
        self.ensure_one()
        code = (self.barcode or '').strip()
        if _meli_is_valid_gtin(code):
            return code
        tcode = self.product_tmpl_id and self.product_tmpl_id._meli_gtin_template_code()
        if tcode:
            return tcode
        if _depth < 3 and self._meli_gtin_kit_fallback_enabled():
            comp = self._meli_gtin_kit_component()
            if comp:
                ccode = comp._meli_gtin_code(_depth=_depth + 1)
                if ccode:
                    return ccode
        return False

    #Add/Update SELLER_SKU attribute, only if present in Odoo, also can update GTIN (barcode)
    def _update_sku_attribute( self, attributes=[], set_sku=True, set_barcode=True, var_info = [] ):

        variant = self

        updated_attributes = []
        sku_updated = False
        barcode_updated = False
        attributes = attributes or []

        for att in attributes:

            if (set_sku and "id" in att and att["id"]=="SELLER_SKU" and variant.default_code):
                sku_updated = True
                att = { "id": att["id"], "value_name": variant.default_code }

            elif (set_barcode and "id" in att and att["id"]=="GTIN" and (variant._meli_gtin_code() or variant.barcode)):
                barcode_updated = True
                # category-aware: solo mandar GTIN si es un EAN/GTIN válido (no un SKU)
                # [26.653] con fallback a la plantilla / componente del kit (_meli_gtin_code)
                att = variant._meli_gtin_attribute(variant._meli_gtin_code() or variant.barcode, variant.meli_category)

            #no duplicar row id
            if att and "id" in att and att["id"]!="SIZE_GRID_ROW_ID":
                updated_attributes.append(att)

        if not sku_updated and set_sku and variant.default_code:
            updated_attributes.append( { "id": "SELLER_SKU", "value_name": variant.default_code } )

        _gtin_code = set_barcode and (variant._meli_gtin_code() or variant.barcode)
        if not barcode_updated and set_barcode and _gtin_code:
            # category-aware: solo agregar GTIN si el barcode es un EAN/GTIN válido
            # [26.653] con fallback a la plantilla / componente del kit (_meli_gtin_code)
            _gtin_attr = variant._meli_gtin_attribute(_gtin_code, variant.meli_category)
            if _gtin_attr:
                updated_attributes.append(_gtin_attr)

        var_attributes_grid = variant._update_row_size_grid_attribute( attributes=attributes, var_info = var_info )
        _logger.info("var_attributes_grid: "+str(var_attributes_grid))
        if var_attributes_grid:
            updated_attributes.append(var_attributes_grid)

        #_logger.info("updated_attributes: "+str(updated_attributes))
        # [26.654] con GTIN valido no va EMPTY_GTIN_REASON
        return meli_drop_empty_gtin_reason(updated_attributes)

    def _update_row_size_grid_attribute( self, attributes=[], var_info = [] ):

        variant = self

        updated_row_size_attribute = {}
        SIZE_GRID_ROW_ID_updated = False
        Has_SIZE = False
        SIZE_value = None
        GRID_ROW_SIZE_id = None
        #_logger.info("_update_row_size_grid_attribute var_info:"+str(var_info))

        attribute_combinations = (var_info and "attribute_combinations" in var_info and var_info["attribute_combinations"])

        for att_comb in attribute_combinations:
            #_logger.info("_update_row_size_grid_attribute att_comb:"+str(att_comb))
            if (att_comb and "id" in att_comb and att_comb["id"] == "SIZE"):
                Has_SIZE = True
                SIZE_value = att_comb["value_name"]
                break;

        if (Has_SIZE and SIZE_value and "meli_grid_chart_id" in self._fields and self.meli_grid_chart_id):

            #search for the only row id
            row_vals = self.meli_grid_chart_id.search_row_id(value=SIZE_value)
            GRID_ROW_SIZE_id = row_vals and row_vals[0]
            GRID_ROW_SIZE_id_value = row_vals and row_vals[1]

            if GRID_ROW_SIZE_id:
                #founded and assign
                for att in attributes:

                    if ("id" in att and att["id"]=="SIZE_GRID_ROW_ID"):
                        SIZE_GRID_ROW_ID_updated = True
                        updated_row_size_attribute = { "id": "SIZE_GRID_ROW_ID", "value_name": str(GRID_ROW_SIZE_id) }

                if not SIZE_GRID_ROW_ID_updated:
                    updated_row_size_attribute = { "id": "SIZE_GRID_ROW_ID", "value_name": str(GRID_ROW_SIZE_id) }

                str_message = "GRID_ROW_SIZE_id FOUNDED for value ["+str(SIZE_value)+"] equivalent to ["+str(GRID_ROW_SIZE_id_value)+"] in "+str(self.meli_grid_chart_id.name)
                meli_message_post(variant.product_tmpl_id, str_message)
                meli_message_post(variant, str_message)
                MeliCommit( self )
            else:
                str_error = "ERROR! GRID_ROW_SIZE_id not FOUNDED for value ["+str(SIZE_value)+"] in "+str(self.meli_grid_chart_id.name)
                _logger.error(str_error)
                meli_message_post(variant.product_tmpl_id, str_error)
                meli_message_post(variant, str_error)
                MeliCommit( self )


        return updated_row_size_attribute


    # Mapeo de tipo de garantía por idioma (ML acepta el nombre localizado en value_name)
    _WARRANTY_TYPE_BY_LANG = {
        # Brasil (pt_BR)
        'pt_BR': {
            'seller':    'Garantia do vendedor',
            'factory':   'Garantia de fábrica',
            'no_warranty': 'Sem garantia',
        },
        # Argentina / España / genérico
        'es_AR': {
            'seller':    'Garantía del vendedor',
            'factory':   'Garantía de fábrica',
            'no_warranty': 'Sin garantía',
        },
        'es': {
            'seller':    'Garantía del vendedor',
            'factory':   'Garantía de fábrica',
            'no_warranty': 'Sin garantía',
        },
        'en_US': {
            'seller':    "Seller's warranty",
            'factory':   "Manufacturer's warranty",
            'no_warranty': 'No warranty',
        },
    }

    def _update_sale_terms(self, meli, productjson=None, config=None):
        product = self
        sale_terms = []

        if not product.meli_warranty:
            return sale_terms

        w = product.meli_warranty.lower()

        # Detectar tipo por palabras clave (independiente del idioma)
        is_vendedor    = any(k in w for k in ('vendedor', 'seller', 'vendor'))
        is_fabrica     = any(k in w for k in ('fábrica', 'fabrica', 'fabric', 'manufacturer', 'fabricante'))
        is_sin_garantia = any(k in w for k in ('sin garantía', 'sin garantia', 'sem garantia', 'no warranty', 'without warranty'))

        # Determinar idioma del país de la conexión
        _COUNTRY_LANG = {
            'BR': 'pt_BR', 'AR': 'es_AR', 'MX': 'es', 'CO': 'es',
            'CL': 'es', 'UY': 'es', 'PE': 'es', 'VE': 'es',
            'US': 'en_US', 'GB': 'en_US',
        }
        _lang = 'es'
        if config and 'country_id' in config._fields and config.country_id:
            _lang = _COUNTRY_LANG.get(config.country_id.code, 'es')
        elif config and 'company_id' in config._fields and config.company_id:
            _lang = _COUNTRY_LANG.get(
                config.company_id.country_id.code if config.company_id.country_id else '', 'es'
            )

        _wmap = self._WARRANTY_TYPE_BY_LANG.get(_lang) or self._WARRANTY_TYPE_BY_LANG.get('es')

        # Extraer el tiempo de garantía eliminando cualquier prefijo conocido
        _time_raw = product.meli_warranty
        for _prefix in (
            'Garantía del vendedor: ', 'Garantía de vendedor: ',
            'Garantia do vendedor: ', "Seller's warranty: ",
            'Garantía de fábrica: ', 'Garantia de fábrica: ',
            "Manufacturer's warranty: ", 'Garantía de fábrica: ',
            'Sin garantía', 'Sem garantia', 'No warranty',
        ):
            if _time_raw.startswith(_prefix):
                _time_raw = _time_raw[len(_prefix):]
                break
        _time_raw = _time_raw.strip()

        if is_sin_garantia:
            sale_terms.append({'id': 'WARRANTY_TYPE', 'value_name': _wmap['no_warranty']})
        elif is_fabrica:
            sale_terms.append({'id': 'WARRANTY_TYPE', 'value_name': _wmap['factory']})
            if _time_raw:
                sale_terms.append({'id': 'WARRANTY_TIME', 'value_name': _time_raw})
        elif is_vendedor:
            sale_terms.append({'id': 'WARRANTY_TYPE', 'value_name': _wmap['seller']})
            if _time_raw:
                sale_terms.append({'id': 'WARRANTY_TIME', 'value_name': _time_raw})
        else:
            # Sin prefijo reconocido → asumir garantía del vendedor
            sale_terms.append({'id': 'WARRANTY_TYPE', 'value_name': _wmap['seller']})
            if product.meli_warranty.strip():
                sale_terms.append({'id': 'WARRANTY_TIME', 'value_name': product.meli_warranty.strip()})

        return sale_terms

    def product_post(self):
        res = []
        for product in self:
            res.append(product._product_post())

        return res

    def _meli_attr_manufacturer_from_brand(self, attributes, attributes_ids):
        """26.339 W5 (caso-K21): MANUFACTURER = Marca cuando falta (muta las listas).
        Se conserva por compatibilidad; desde 26.352 el armado usa `_meli_attr_auto_fill`."""
        self.ensure_one()
        if "MANUFACTURER" in attributes_ids:
            return False
        _brand = attributes_ids.get("BRAND") or self.meli_brand or self.product_tmpl_id._meli_brand_auto()
        if not _brand:
            return False
        attribute = {"id": "MANUFACTURER", "value_name": str(_brand)}
        attributes_ids["MANUFACTURER"] = _brand
        attributes.append(attribute)
        _logger.info("manufacturer attribute added from brand: " + str(attribute))
        return True

    def _meli_attr_auto_fill(self, attributes, attributes_ids, config=None, product_tmpl=None):
        """26.352 (caso-K21 C): completa lo que el usuario no tiene que cargar a mano (muta las listas).
        Nunca pisa un atributo ya armado (línea de atributo, campo [meli] o importado de ML):
          BRAND           <- meli_brand, si no la marca del producto (product_brand_id)
          VALUE_ADDED_TAX <- meli_vat, si no el IVA del impuesto de venta, si no '21 %'   (sólo MLA)
          IMPORT_DUTY     <- meli_import_duty, si no '0 %'                              (sólo MLA)
          MANUFACTURER    <- proveedor principal (o Marca, según la cuenta), si no la Marca
        `product_tmpl` puede ser un binding de plantilla (multi-cuenta): los campos [meli] se leen de
        ahí primero y los datos de Odoo (impuestos, proveedores, marca) de la plantilla real."""
        self.ensure_one()
        tmpl = self.product_tmpl_id
        added = []

        def _first(field):
            for obj in (self, product_tmpl, tmpl):
                if obj is not None and obj and field in obj._fields and obj[field]:
                    return obj[field]
            return False

        def _add(att_id, val):
            if att_id in attributes_ids or not val:
                return
            attributes.append({"id": att_id, "value_name": str(val)})
            attributes_ids[att_id] = val
            added.append(att_id)

        _add("BRAND", _first("meli_brand") or tmpl._meli_brand_auto())
        if tmpl._meli_publish_site(config) == 'MLA':
            _add("VALUE_ADDED_TAX", _first("meli_vat") or tmpl._meli_vat_from_taxes() or '21 %')
            _add("IMPORT_DUTY", _first("meli_import_duty") or '0 %')
        if "MANUFACTURER" not in attributes_ids:
            _add("MANUFACTURER", tmpl._meli_manufacturer_auto(config=config, variant=self)
                 or attributes_ids.get("BRAND"))
        if added:
            _logger.info("auto-fill de atributos ML (%s): %s", self.id,
                         {k: attributes_ids[k] for k in added})
        return added

    def _product_post( self, meli=None, config=None ):

        #import pdb;pdb.set_trace();
        _logger.info('[DEBUG] product_post')
        _logger.info("self.env.context:" + str(self.env.context))

        www_cats = False
        if 'product.public.category' in self.env:
            www_cats = self.env['product.public.category']

        product_obj = self.env['product.product']
        product_tpl_obj = self.env['product.template']
        product = self
        product_tmpl = self.product_tmpl_id
        company = self.env.user.company_id
        if not config:
            config = company
        warningobj = self.env['meli.warning']

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.need_login():
                return meli.redirect_login()
        #return {}
        description_sale =  product_tmpl.description_sale
        #translation = self.env['ir.translation'].search([('res_id','=',product_tmpl.id),
        #                                                ('name','=','product.template,description_sale'),
        #                                                ('lang','=','es_MX')])
        #if translation:
            #_logger.info("translation")
            #_logger.info(translation.value)
        #    description_sale = translation.value


        productjson = False
        if (product.meli_id):
            response = meli.get("/items/%s" % product.meli_id, {'access_token':meli.access_token, 'include_attributes': 'all' })
            if (response):
                productjson = response.json()

        #check from company's default
        #_product_post_set_template_configuration
        if config.mercadolibre_listing_type and product_tmpl.meli_listing_type==False:
            product_tmpl.meli_listing_type = config.mercadolibre_listing_type

        if config.mercadolibre_currency and product_tmpl.meli_currency==False:
            product_tmpl.meli_currency = config.mercadolibre_currency

        if config.mercadolibre_condition and product_tmpl.meli_condition==False:
            product_tmpl.meli_condition = config.mercadolibre_condition

        if config.mercadolibre_warranty and product_tmpl.meli_warranty==False:
            product_tmpl.meli_warranty = config.mercadolibre_warranty

        if product_tmpl.meli_title==False or ( product_tmpl.meli_title and len(product_tmpl.meli_title)==0 ):
            product_tmpl.meli_title = product_tmpl.name

        if not meli_family_name_clean(product_tmpl.meli_family_name):
            product_tmpl.meli_family_name = product_tmpl.meli_title or product_tmpl.name

        if config.mercadolibre_buying_mode and product_tmpl.meli_buying_mode==False:
            product_tmpl.meli_buying_mode = config.mercadolibre_buying_mode

        #Si la descripcion de template esta vacia la asigna del description_sale
        force_template_description = ( config.mercadolibre_product_template_override_variant
                                        and config.mercadolibre_product_template_override_method
                                        and config.mercadolibre_product_template_override_method in ['default','description','title_and_description']
                                        )
        if force_template_description or product_tmpl.meli_description==False or ( product_tmpl.meli_description and len(product_tmpl.meli_description)==0):
            parser = MyHTMLParser()
            _logger.info("parsing website_description:"+str(parser))
            html_des = ("website_description" in product_tmpl._fields and product_tmpl.website_description)
            if html_des:
                _logger.info("parsing website_description:"+str(html_des))
                parser.feed(html_des)
                html_des = parser.full_text
                _logger.info("parsing website_description html:"+str(html_des))
            product_tmpl.meli_description = html_des or product_tmpl.description_sale

        #_product_post_set_title
        if (
            ( product.meli_title==False or len(product.meli_title)==0 )
            or
            ( product_tmpl.meli_pub_variant_attributes
                and not product_tmpl.meli_pub_as_variant
                    and len(product_tmpl.meli_pub_variant_attributes) )
            ):
            # _logger.info( 'Assigning title: product.meli_title: %s name: %s' % (product.meli_title, product.name) )
            product.meli_title = product_tmpl.meli_title
            product.meli_family_name = product_tmpl.meli_family_name

            if len(product_tmpl.meli_pub_variant_attributes):
                values = ""
                for line in product_tmpl.meli_pub_variant_attributes:
                    for value in att_value_ids(product):
                        if (value.attribute_id.id==line.attribute_id.id):
                            values+= " "+value.name
                            if (not product_tmpl.meli_pub_as_variant):
                                product.meli_title = string.replace( product.meli_title, "%"+value.attribute_id.name , value.name )
                if ((not product_tmpl.meli_pub_as_variant) and values):
                    try:
                        ii = str.index( product.meli_title, "%ALL")
                        product.meli_title = string.replace( product.meli_title, "%ALL" , values )
                    except Exception as E:
                        product.meli_title = string.replace(product.meli_title,product.name,product.name+" "+values)
                        pass;

        force_template_title = ( config.mercadolibre_product_template_override_variant
                                 and config.mercadolibre_product_template_override_method
                                 and config.mercadolibre_product_template_override_method in ['title','title_and_description']
                                )

        if ( product_tmpl.meli_title and force_template_title):
            product.meli_title = product_tmpl.meli_title
            product.meli_family_name = product_tmpl.meli_family_name

        if ( product.meli_title and len(product.meli_title)<10 ):
            return warningobj.info( title='MELI WARNING', message="La longitud del título ("+str(len(product.meli_title))+") es muy corta o no significativa, escriba un titulo coherente con su marca, modelo, etc...", message_html=product.meli_title )

        if ( product.meli_title and len(product.meli_title)>60 ):
            _msg = ("El título tiene "+str(len(product.meli_title))+" caracteres y MercadoLibre "
                    "permite un máximo de 60. Acortá el campo 'Nombre del producto en Mercado Libre' "
                    "(pestaña MercadoLibre del producto). Recordá que el título se puede editar hasta "
                    "que entre la primera venta.")
            return warningobj.info( title='MELI WARNING', message=_msg, message_html=product.meli_title )

        #_product_post_set_price
        product.set_meli_price(meli=meli,config=config)

        if product.meli_price==False or product.meli_price==0.0:
            if product_tmpl.meli_price:
                _logger.info("Assign tmpl price:"+str(product_tmpl.meli_price))
                product.meli_price = product_tmpl.meli_price

        #_product_post_set_base_configuration
        if product.meli_description==False or force_template_description:
            product.meli_description = product_tmpl.meli_description

        if (product_tmpl.meli_description and len(product_tmpl.meli_description)>=0):
            product.meli_description = product_tmpl.meli_description

        if product.meli_category==False:
            product.meli_category=product_tmpl.meli_category
        if product.meli_listing_type==False:
            product.meli_listing_type=product_tmpl.meli_listing_type

        if product_tmpl.meli_listing_type:
            product.meli_listing_type=product_tmpl.meli_listing_type

        if product.meli_buying_mode==False:
            product.meli_buying_mode=product_tmpl.meli_buying_mode

        if product_tmpl.meli_buying_mode:
            product.meli_buying_mode=product_tmpl.meli_buying_mode

        if product.meli_price==False:
            product.meli_price=product_tmpl.meli_price
        if product.meli_currency==False:
            product.meli_currency=product_tmpl.meli_currency
        if product.meli_condition==False:
            product.meli_condition=product_tmpl.meli_condition
        if product.meli_warranty==False:
            product.meli_warranty=product_tmpl.meli_warranty

        if product_tmpl.meli_warranty:
            product.meli_warranty=product_tmpl.meli_warranty

        if (product_tmpl.meli_brand==False or len(product_tmpl.meli_brand)==0):
            product_tmpl.meli_brand = ("product_brand_id" in product_tmpl._fields and product_tmpl.product_brand_id and product_tmpl.product_brand_id.id and product_tmpl.product_brand_id.name )
        if product_tmpl.meli_brand == "wk.product.brand()" or product.meli_brand == "wk.product.brand()":
            product_tmpl.meli_brand = ""
            product.meli_brand = ""
        if product.meli_brand==False or len(product.meli_brand)==0:
            product.meli_brand = product_tmpl.meli_brand
        if product.meli_model==False or len(product.meli_model)==0:
            product.meli_model = product_tmpl.meli_model
        if (product_tmpl.meli_brand):
            product.meli_brand = product_tmpl.meli_brand
        if (product_tmpl.meli_model):
            product.meli_model = product_tmpl.meli_model

        #_product_post_set_attributes
        attributes = []
        attributes_ids = {}
        variations_candidates = False
        if product_tmpl.attribute_line_ids:
            _logger.info(product_tmpl.attribute_line_ids)
            for at_line_id in product_tmpl.attribute_line_ids:
                atname = at_line_id.attribute_id.name
                #atributos, no variantes! solo con un valor...
                if (len(at_line_id.value_ids)==1):
                    atval = at_line_id.value_ids.name
                    _logger.info(atname+":"+atval)
                    if (atname=="MARCA" or atname=="BRAND"):
                        attribute = { "id": "BRAND", "value_name": atval }
                        attributes_ids[attribute["id"]] = attribute["value_name"]
                        attributes.append(attribute)
                    if (atname=="MODELO" or atname=="MODEL"):
                        attribute = { "id": "MODEL", "value_name": atval }
                        attributes_ids[attribute["id"]] = attribute["value_name"]
                        attributes.append(attribute)
                    if (atname=="GENERO" or atname=="GENDER"):
                        attribute = { "id": "GENDER", "value_name": atval }
                        attributes_ids[attribute["id"]] = attribute["value_name"]
                        attributes.append(attribute)

                    if (not product_tmpl.meli_pub_as_variant):
                        if (atname=="GTIN" or atname=="Código universal de producto"):
                            attribute = { "id": "GTIN", "value_name": atval }
                            attributes_ids[attribute["id"]] = attribute["value_name"]
                            attributes.append(attribute)
                            continue;

                        if (atname=="SELLER_SKU"):
                            attribute = { "id": "SELLER_SKU", "value_name": atval }
                            attributes_ids[attribute["id"]] = attribute["value_name"]
                            attributes.append(attribute)
                            continue;

                    #if not barcode_updated and set_barcode and variant.barcode:
                    #updated_attributes.append( { "id": "GTIN", "value_name": variant.barcode } )

                    # [un caso] Publicando cada variante como publicación propia, un atributo de
                    # variación de ML (COLOR) con UN solo valor también es un atributo del ítem.
                    if (at_line_id.attribute_id.meli_default_id_attribute.id and
                        (at_line_id.attribute_id.meli_default_id_attribute.variation_attribute==False
                         or not product_tmpl.meli_pub_as_variant)):
                        _att_id = at_line_id.attribute_id.meli_default_id_attribute.att_id
                        # PACKAGE_* are catalog attrs (not modifiable); remap to SELLER_PACKAGE_*
                        _PACKAGE_REMAP = {
                            "PACKAGE_HEIGHT": "SELLER_PACKAGE_HEIGHT",
                            "PACKAGE_WIDTH":  "SELLER_PACKAGE_WIDTH",
                            "PACKAGE_LENGTH": "SELLER_PACKAGE_LENGTH",
                            "PACKAGE_WEIGHT": "SELLER_PACKAGE_WEIGHT",
                        }
                        _att_id = _PACKAGE_REMAP.get(_att_id, _att_id)
                        attribute = {
                            "id": _att_id,
                            "value_name": atval
                        }
                        attributes_ids[attribute["id"]] = attribute["value_name"]
                        attributes.append(attribute)

                    if (at_line_id.attribute_id.meli_default_id_attribute.id and at_line_id.attribute_id.meli_default_id_attribute.variation_attribute==True and at_line_id.attribute_id.meli_default_id_attribute.hidden==False):
                        variations_candidates = True

                elif (len(at_line_id.value_ids)>1):
                    variations_candidates = True

            _logger.info("attributes:"+str(attributes))
            product.meli_attributes = str(attributes)

        if product.meli_brand==False or len(product.meli_brand)==0:
            product.meli_brand = product_tmpl.meli_brand
        if product.meli_model==False or len(product.meli_model)==0:
            product.meli_model = product_tmpl.meli_model

        # [un caso] Si la plantilla lo pide y el producto no tiene código de barras, se genera acá:
        # justo antes de decidir si mandamos el GTIN, y sólo en ese caso. Guarda el código en
        # `barcode`, así queda estable para las próximas publicaciones y visible para el usuario.
        if (not product.barcode and product_tmpl.meli_autogenerate_gtin
                and not product_tmpl.meli_pub_as_variant and "GTIN" not in attributes_ids):
            product._meli_generate_barcode(config=config)

        _gtin_code = product._meli_gtin_code() or product.barcode  # [26.653] fallback plantilla/kit
        if (_gtin_code and not product_tmpl.meli_pub_as_variant and not "GTIN" in attributes_ids):
            # category-aware: solo mandar GTIN si el barcode es un EAN/GTIN válido
            # (evita el 400 'Product Identifier [GTIN] invalid format' cuando el
            #  barcode es en realidad un SKU interno, p.ej. un cliente '<SKU>').
            attribute = product._meli_gtin_attribute(_gtin_code, product.meli_category)
            if attribute:
                attributes_ids[attribute["id"]] = attribute["value_name"]
                attributes.append(attribute)
                _logger.info("attributes:"+str(attributes))

        if product.meli_brand and len(product.meli_brand) > 0 and not "BRAND" in attributes_ids:
            attribute = { "id": "BRAND", "value_name": product.meli_brand }
            attributes.append(attribute)
            _logger.info("attributes:"+str(attributes))
            product.meli_attributes = str(attributes)

        if product.meli_model and len(product.meli_model) > 0 and not "MODEL" in attributes_ids:
            attribute = { "id": "MODEL", "value_name": product.meli_model }
            attributes.append(attribute)
            _logger.info("attributes:"+str(attributes))
            product.meli_attributes = str(attributes)


        #GRID_SIZE_ID > GUIA DE TALLES
        if (product.meli_category):
            if (product.meli_category.catalog_domain_chart_active):

                if product.meli_gender and len(product.meli_gender) > 0 and not "GENDER" in attributes_ids:
                    attribute = { "id": "GENDER", "value_name": product.meli_gender }
                    attributes.append(attribute)
                    _logger.info("attributes:"+str(attributes))
                    product.meli_attributes = str(attributes)

                #buscar una guia de talles ok
                rjson_charts = product.meli_category.get_search_chart( meli=meli, brand=product.meli_brand, gender=product.meli_gender)
                _logger.info("rjson_charts: " +str(rjson_charts))
                if rjson_charts:
                    rjson_charts_a = "charts" in rjson_charts and rjson_charts["charts"]
                    for charts in rjson_charts_a:
                        _logger.info("charts: " +str(charts))
                        self.env["mercadolibre.grid.chart"].create_chart(charts)


        if (product.meli_grid_chart_id):
            product.meli_grid_chart_id.update_attributes(product=product)
            #get_search_chart
            attribute = { "id": "SIZE_GRID_ID", "value_name": product.meli_grid_chart_id.meli_id }
            attributes.append(attribute)
            _logger.info("attributes:"+str(attributes))
            product.meli_attributes = str(attributes)

        # Seller package dimensions - required for Mercado Envíos (SELLER_PACKAGE_* attributes)
        _seller_pkg_fields = [
            ("meli_seller_package_height", "SELLER_PACKAGE_HEIGHT"),
            ("meli_seller_package_width",  "SELLER_PACKAGE_WIDTH"),
            ("meli_seller_package_length", "SELLER_PACKAGE_LENGTH"),
            ("meli_seller_package_weight", "SELLER_PACKAGE_WEIGHT"),
        ]
        for _field, _att_id in _seller_pkg_fields:
            if _att_id not in attributes_ids:
                _val = getattr(product, _field, None) or getattr(product_tmpl, _field, None)
                if _val:
                    attribute = {"id": _att_id, "value_name": str(_val)}
                    attributes_ids[_att_id] = _val
                    attributes.append(attribute)
                    _logger.info("seller_package attribute added: "+str(attribute))

        # Product dimensions (item) -> ML WIDTH/HEIGHT/LENGTH, rebuilt as
        # "<number> <unit>" from the Float value + unit Char. [caso de un cliente]
        _prod_dim_fields = [
            ("meli_product_width",  "meli_product_width_unit",  "WIDTH"),
            ("meli_product_height", "meli_product_height_unit", "HEIGHT"),
            ("meli_product_length", "meli_product_length_unit", "LENGTH"),
        ]
        for _vf, _uf, _att_id in _prod_dim_fields:
            if _att_id not in attributes_ids:
                _num = getattr(product, _vf, None) or getattr(product_tmpl, _vf, None)
                if _num:
                    _unit = getattr(product, _uf, None) or getattr(product_tmpl, _uf, None)
                    _nums = ("%g" % _num)  # 1.2 -> '1.2', 120.0 -> '120'
                    _val = ("%s %s" % (_nums, _unit)) if _unit else _nums
                    attribute = {"id": _att_id, "value_name": _val}
                    attributes_ids[_att_id] = _val
                    attributes.append(attribute)
                    _logger.info("product dimension attribute added: "+str(attribute))

        # Taxes (often MANDATORY to publish, see un caso) -> ML VALUE_ADDED_TAX /
        # IMPORT_DUTY. Sending them from the imported fields avoids the "missing
        # conditional required attribute" publish error. [caso de un cliente]
        _tax_fields = [
            ("meli_vat", "VALUE_ADDED_TAX"),
            ("meli_import_duty", "IMPORT_DUTY"),
        ]
        for _field, _att_id in _tax_fields:
            if _att_id not in attributes_ids:
                _val = getattr(product, _field, None) or getattr(product_tmpl, _field, None)
                if _val:
                    attribute = {"id": _att_id, "value_name": str(_val)}
                    attributes_ids[_att_id] = _val
                    attributes.append(attribute)
                    _logger.info("tax attribute added: "+str(attribute))

        # 26.339 W5 (caso-K21): «Fabricante» (MANUFACTURER) obligatorio en muchas
        # categorías; si falta, se completa con la Marca en vez de cortar la
        # publicación con "faltan atributos obligatorios: Fabricante".
        # 26.352 (caso-K21 C): además Marca desde la marca del producto, IVA desde el impuesto de venta,
        # impuesto interno '0 %' y Fabricante desde el proveedor principal (ver _meli_attr_auto_fill).
        product._meli_attr_auto_fill(attributes, attributes_ids, config=config, product_tmpl=product_tmpl)

        #_product_post_set_category
        if www_cats:
            if product.public_categ_ids:
                for cat_id in product.public_categ_ids:
                    #_logger.info(cat_id)
                    if (cat_id.mercadolibre_category):
                        #_logger.info(cat_id.mercadolibre_category)
                        product.meli_category = cat_id.mercadolibre_category
                        product_tmpl.meli_category = cat_id.mercadolibre_category

        if product_tmpl.meli_category and not product.meli_category:
            product.meli_category = product_tmpl.meli_category

        #_product_post_set_quantity
        product.meli_available_quantity = product._meli_available_quantity(meli=meli,config=config)

        # [un caso] Atributos cargados a mano en JSON, SOLO en la primera publicación.
        # Es el camino para carga masiva desde Excel: `meli_attributes_input` es texto, así que se
        # importa y se edita en lote, sin tener que crear un product.attribute.value por cada valor.
        # Va ANTES del mapeo a propósito: lo que el usuario cargó para ESTE producto gana sobre la
        # regla general. Y después de las líneas de atributo, que son lo más explícito de todo.
        if not product.meli_id and getattr(product, "meli_attributes_input", False):
            _input_atts, _input_error = _meli_parse_attributes_input(product.meli_attributes_input)
            if _input_error:
                # No se publica en silencio ignorando lo que el usuario cargó.
                return warningobj.info(title='MELI ATRIBUTOS', message=_input_error, message_html="")
            for _a in _input_atts:
                _key = _a.get("id") or ("name:" + _a["name"])
                if _key in attributes_ids:
                    continue
                attributes_ids[_key] = _a["value_name"]
                attributes.append(_a)
                _logger.info("MELI atributos (JSON): %s = %s", _key, _a["value_name"])

        # [un caso] Selector de familia: atributos de variante marcados "Selector de familia en ML".
        # Después del JSON: si el usuario cargó ese atributo a mano, gana lo suyo.
        for _a in product._meli_family_selector_attributes():
            _key = "name:" + _a["name"]
            if _key in attributes_ids:
                continue
            attributes_ids[_key] = _a["value_name"]
            attributes.append(_a)
            _logger.info("MELI selector de familia: %s = %s", _a["name"], _a["value_name"])

        # [un caso] Atributos que vienen del MAPEO campo de Odoo -> atributo de ML.
        # COMPLETA, no reemplaza: lo que ya resolvieron las líneas de atributo de Odoo manda, porque
        # es lo que el usuario cargó explícitamente en ESE producto; el mapeo es la regla general.
        # Va ANTES del guard de GTIN a propósito: un GTIN que llegue por mapeo también se valida.
        try:
            _mapped = self.env["meli_oerp.attribute.mapping"]._meli_attributes_from_mapping(
                product, meli_category=product.meli_category, already=list(attributes_ids.keys()))
            for _m in _mapped:
                attributes_ids[_m["id"]] = _m["value_name"]
                attributes.append(_m)
        except Exception:
            # Defensivo: un mapeo mal cargado NO puede impedir publicar.
            _logger.exception("MELI mapeo de atributos: falló, se publica sin los atributos mapeados")

        # [caso de un cliente] GTIN inválido cargado como LÍNEA DE ATRIBUTO.
        # `_meli_is_valid_gtin` protegía sólo el camino del campo `barcode`; un GTIN cargado como
        # atributo ("Código universal de producto") viajaba a ML sin validar y volvía
        # `item.attribute.product_identifier.invalid_format`, ilegible para el usuario. Y ese es el
        # camino que usan los clientes a los que les enseñamos a cargar atributos a mano.
        # Se frena ACA, con el motivo concreto, en vez de mandar basura a ML.
        for _att in (attributes or []):
            if isinstance(_att, dict) and _att.get("id") == "GTIN":
                _problem = _meli_gtin_problem(_att.get("value_name"))
                if _problem:
                    _logger.warning("MELI GTIN invalido en linea de atributo: %s", _problem)
                    return warningobj.info(
                        title='MELI GTIN',
                        message="El código universal de producto (GTIN) no es válido: " + _problem,
                        message_html="" )

        #_product_post_set_body
        body = {
            "category_id": product.meli_category.meli_category_id or '0',
            "listing_type_id": product.meli_listing_type or '0',
            "buying_mode": product.meli_buying_mode or '',
            "price": product.meli_price  or '0',
            "currency_id": product.meli_currency  or '0',
            "condition": product.meli_condition  or '',
            "available_quantity": product.meli_available_quantity  or '0',
            #"warranty": product.meli_warranty or '',
            "sale_terms": product._update_sale_terms( meli=meli, productjson=productjson, config=config ),
            #"pictures": [ { 'source': product.meli_imagen_logo} ] ,
        }
        # video_id: solo si tiene valor. ML rechaza la cadena vacia
        # ('The field video_id must have at least 3 characters') y omitir la
        # clave ademas evita pisar un video cargado desde el panel de ML.
        if product.meli_video and product.meli_video.strip():
            body["video_id"] = product.meli_video.strip()
        if (config and "mercadolibre_user_product_seller" in config._fields ):
            if (config.mercadolibre_user_product_seller):
                body["family_name"] = meli_family_name_clean(product.meli_family_name) or product.meli_title or ''
            else:
                body["title"] = product.meli_title or meli_family_name_clean(product.meli_family_name) or ''

        if product.meli_max_purchase_quantity:
            body["sale_terms"].append({
                "id": "PURCHASE_MAX_QUANTITY",
                "value_name": str(product.meli_max_purchase_quantity)
            })

        if product.meli_manufacturing_time:
            body["sale_terms"].append({
                "id": "MANUFACTURING_TIME",
                "value_name": str(product.meli_manufacturing_time)
            })
        body = product._validate_category_settings( body )

        bodydescription = {
            "plain_text": product.meli_description or '',
        }
        mlbanner = product.meli_mercadolibre_banner or product_tmpl.meli_mercadolibre_banner
        # [un caso] Paso por CATEGORIA, entre lo asignado a mano y el banner global de la config.
        # Devuelve vacio si nadie cargo categorias en las plantillas => la cadena queda igual
        # que antes. Pedido de Moldeo, 26-ago-2026.
        mlbanner = mlbanner or self.env["mercadolibre.banner"]._meli_banner_for_product(product)
        mlbanner = mlbanner or (config and config.mercadolibre_banner)
        if (mlbanner):
            # [un caso] `attributes` va para que la plantilla pueda nombrar {attr.ATT_ID}: el valor
            # YA resuelto por el mapeo, sin mantener una segunda traducción del mismo dato.
            bodydescription["plain_text"] = mlbanner.get_description(product=product, attributes=attributes)


        # _logger.info( body )
        assign_img = False and product.meli_id

        #store id
        if config.mercadolibre_official_store_id:
            body["official_store_id"] = config.mercadolibre_official_store_id

        #publicando imagenes
        first_image_to_publish = get_first_image_to_publish( product )
        if (productjson and "pictures" in productjson):
            product._meli_remove_images_unsync( product_tmpl, productjson["pictures"] )

        if first_image_to_publish==None:
            return warningobj.info( title='MELI WARNING', message="Debe cargar una imagen de base en el producto, si chequeo el 'Dont use first image' debe al menos poner una imagen adicional en el producto.", message_html="" )
        else:
            # _logger.info( "try uploading image..." )
            resim = product.product_meli_upload_image(meli=meli,config=config)
            if "status" in resim:
                if (resim["status"]=="error" or resim["status"]=="warning"):
                    error_msg = 'MELI: mensaje de error:   ', resim
                    _logger.error(error_msg)
                    if (resim["status"]=="error"):
                        return warningobj.info( title='MELI WARNING', message="Problemas cargando la imagen principal.", message_html=error_msg, context= { "rjson": resim } )
                else:
                    assign_img = True and product.meli_imagen_id

        #modificando datos si ya existe el producto en MLA
        if (product.meli_id):
            body = {                
                #"buying_mode": product.meli_buying_mode or '',
                "price": product.meli_price or '0',
                #"condition": product.meli_condition or '',
                "available_quantity": product.meli_available_quantity or '0',
                #"warranty": product.meli_warranty or '',
                "sale_terms": product._update_sale_terms( meli=meli, productjson=productjson, config=config ),

                "pictures": [],
            }
            # video_id: solo si tiene valor. ML rechaza la cadena vacia
            # ('The field video_id must have at least 3 characters') y omitir la
            # clave ademas evita pisar un video cargado desde el panel de ML.
            if product.meli_video and product.meli_video.strip():
                body["video_id"] = product.meli_video.strip()

            # [caso de un cliente] CATEGORIA en el update. Este body se reconstruye desde cero para el
            # PUT y no incluia category_id (solo viajaba en el ALTA): cambiar la categoria en Odoo y
            # apretar Publicar no cambiaba nada en ML, y no avisaba -- fallaba en silencio.
            # Se manda SOLO cuando difiere de la que ML tiene hoy (productjson), para no tocar
            # publicaciones sanas. Si ML la rechaza (categoria que exige atributos que faltan, item
            # con ventas, catalogo...) el error sale por el camino de error de siempre, con el motivo
            # textual de ML.
            _odoo_categ = (product.meli_category and product.meli_category.meli_category_id) or ''
            _ml_categ = (productjson and productjson.get("category_id")) or ''
            if _odoo_categ and _odoo_categ != _ml_categ:
                body["category_id"] = _odoo_categ
                _logger.info("update post: CAMBIO DE CATEGORIA %s -> %s (item %s)",
                             _ml_categ or "(desconocida)", _odoo_categ, product.meli_id)

            if (config and "mercadolibre_user_product_seller" in config._fields ):
                if (config.mercadolibre_user_product_seller):
                    # [caso de un cliente] Con la family YA creada, ML rechaza family_name en el
                    # PUT /items/{id} aunque el item no tenga ventas:
                    #   400 BODY_INVALID_FIELDS cause 374 "The field family name is invalid"
                    # El nombre de la family se cambia en el USER PRODUCT (/user-products/{id}), no
                    # en el item. Aca se mandaba SIEMPRE, sin mirar nada. Se mide contra productjson
                    # (lo que dice ML), no contra product.meli_user_product_id: ese campo puede estar
                    # vacio en Odoo teniendo ML el user product asignado.
                    _up_id = (productjson and (productjson.get('user_product_id') or
                                               productjson.get('family_id'))) or False
                    if _up_id:
                        _logger.info("update post: NO mando family_name -- el item %s ya pertenece al "
                                     "user product %s. El nombre de la family se cambia en "
                                     "/user-products, no en el item.", product.meli_id or "?", _up_id)
                    else:
                        body["family_name"] = meli_family_name_clean(product.meli_family_name) or product.meli_title or ''
                else:
                    body["title"] = meli_family_name_clean(product.meli_family_name) or product.meli_title or ''

                

            if product.meli_max_purchase_quantity:
                body["sale_terms"].append({
                    "id": "PURCHASE_MAX_QUANTITY",
                    "value_name": str(product.meli_max_purchase_quantity)
                })

            if product.meli_manufacturing_time:
                body["sale_terms"].append({
                    "id": "MANUFACTURING_TIME",
                    "value_name": str(product.meli_manufacturing_time)
                })

            #Completa los atributos de Odoo con los de la publicacion en ML
            #ojo con los que se repiten por combinacion como GTIN y SELLER_SKU
            if (productjson):
                if ("attributes" in productjson):
                    if (len(attributes)):
                        dicatts = {}
                        for att in attributes:
                            dicatts[att["id"]] = att
                        attributes_ml =  productjson["attributes"]
                        x = 0
                        for att in attributes_ml:
                            if (att["id"] in dicatts):
                                attributes_ml[x] = dicatts[att["id"]]
                            else:
                                if ((att["id"]=="GTIN" or att["id"]=="SELLER_SKU") and product_tmpl.meli_pub_as_variant):
                                    attributes.append({"id": att["id"], "value_id": None, "value_name": None })
                                elif att.get("value_id") is not None:
                                    attributes.append(att)
                                    _logger.info("attributes ADDING from ML:"+str(att["id"]))
                                else:
                                    _logger.info("attributes SKIPPING from ML (null value_id, catalog attr):"+str(att["id"]))
                            x = x + 1

                        body["attributes"] =  attributes
                    else:
                        attributes =  productjson["attributes"]
                        body["attributes"] =  attributes
        else:
            body["description"] = bodydescription

        if len(attributes):
            body["attributes"] =  attributes
            _logger.info("body attributes:"+str(attributes))

        #publicando multiples imagenes
        multi_images_ids = {}
        banner_images = config and "mercadolibre_banner" in config and config.mercadolibre_banner and "images_id" in config.mercadolibre_banner and config.mercadolibre_banner.images_id
        if (variant_image_ids(product) or template_image_ids(product) or banner_images):
            multi_images_ids = product.product_meli_upload_multi_images(meli=meli,config=config)
            _logger.info("Uploaded multi_images_ids: "+str(multi_images_ids))
            if 'status' in multi_images_ids:
                _logger.error(multi_images_ids)
                #return warningobj.info( title='MELI WARNING', message="Error publicando imagenes", message_html="Error: "+str(("error" in multi_images_ids and multi_images_ids["error"]) or "")+" Status:"+str(("status" in multi_images_ids and multi_images_ids["status"]) or "") )
                return warningobj.info( title='MELI WARNING', message="Error publicando imagenes", message_html="Error: "+str(multi_images_ids), context= { "rjson": multi_images_ids })

        #_product_post_set_body
        if product.meli_imagen_id:
            if 'pictures' in body.keys():
                body["pictures"] = [ { 'id': product.meli_imagen_id } ]
            else:
                body["pictures"] = [ { 'id': product.meli_imagen_id } ]

            if (multi_images_ids):
                if 'pictures' in body.keys():
                    body["pictures"]+= multi_images_ids
                else:
                    body["pictures"] = multi_images_ids

            if product.meli_imagen_logo and product.meli_imagen_logo not in ('None', 'False', False, ''):
                if 'pictures' in body.keys():
                    body["pictures"]+= [ { 'source': product.meli_imagen_logo} ]
                else:
                    body["pictures"] = [ { 'source': product.meli_imagen_logo} ]

            _logger.info("Setted body pictures: "+str(body["pictures"]))
            # MAX 12 imagenes en total (limite de MercadoLibre para la mayoria de categorias)
            # Limitamos a 10 para dejar espacio a imagenes de variaciones
            MAX_PICTURES = 10
            if body["pictures"] and len(body["pictures"]) > MAX_PICTURES:
                body["pictures"] = body["pictures"][:MAX_PICTURES]
        else:
            imagen_producto = ""

        if (not variations_candidates):
            if (product.default_code and config.mercadolibre_post_default_code):
                #SKU as attribute is default now
                attribute = { "id": "SELLER_SKU", "value_name": product.default_code }
                attributes.append(attribute)
                product.meli_attributes = str(attributes)
                body["seller_custom_field"] = product.default_code


        if (product_tmpl.meli_pub_as_variant):
            #es probablemente la variante principal
            if (product_tmpl.meli_pub_principal_variant.id):
                #esta definida la variante principal, veamos si es esta
                if (product_tmpl.meli_pub_principal_variant.id == product.id):
                    #esta es la variante principal, si aun el producto no se publico
                    #preparamos las variantes
                    #_logger.info("productjson:"+str(productjson))
                    if ( productjson and len(productjson["variations"]) ):
                        #ya hay variantes publicadas en ML
                        varias = {
                            "title": body["title"],
                            "pictures": body["pictures"],
                            "attributes": attributes or ("attributes" in body and body["attributes"]),
                            "variations": []
                        }

                        #TODO: add pictures from real variant images
                        var_pics_full = []
                        #if (len(body["pictures"])):
                        #    for pic in body["pictures"]:
                        #        var_pics.append(pic['id'])

                        _logger.info("Variations already posted, must update them only")
                        vars_updated = self.env["product.product"]
                        # Usar las imagenes del template para las variaciones
                        # Esto evita exceder el limite de 12 imagenes de MercadoLibre
                        template_pic_ids = [pic['id'] for pic in body["pictures"] if 'id' in pic]
                        for ix in range(len(productjson["variations"]) ):
                            var_info = productjson["variations"][ix]
                            #_logger.info("Variation to update!!")
                            #_logger.info(var_info)
                            var_product = None
                            var_pics = []
                            for pvar in product_tmpl.product_variant_ids:
                                if (pvar._is_product_combination(var_info)):
                                    var_product = pvar
                                    #upgrade variant stock
                                    var_product.meli_available_quantity = var_product._meli_available_quantity(meli=meli,config=config)

                                    #adding variant images - usar imagenes del template para evitar exceder limite
                                    var_pics = template_pic_ids[:10]  # Max 10 por variacion
                                    var_pics_full = [{ 'id': pic_id } for pic_id in var_pics]

                                    #TODO: add SKU
                                    var_attributes = var_product._update_sku_attribute( attributes=("attributes" in var_info and var_info["attributes"]) or [],
                                                                                        set_sku=config.mercadolibre_post_default_code,
                                                                                        set_barcode=config.mercadolibre_post_barcode,
                                                                                        var_info=var_info)

                                    vars_updated+= var_product

                            if not var_product:
                                verb = ""
                                for pvar in product_tmpl.product_variant_ids:
                                    verb+= " ##"+str(pvar) + " >>> " + str(pvar._is_product_combination(var_info,verbose=True))
                                _logger.error(verb)

                            var = {
                                "id": str(var_info["id"]),
                                "price": str(product_tmpl.meli_price),
                                "available_quantity": var_product and var_product.meli_available_quantity,
                                "picture_ids": var_pics,
                            }
                            var_attributes and var.update({"attributes": var_attributes })
                            varias["variations"].append(var)
                            varias["pictures"] = var_pics_full

                        # Pasar imagenes del template para nuevas variaciones
                        _all_variations = product_tmpl._variations(meli=meli, config=config, template_pic_ids=template_pic_ids)
                        _updated_ids = vars_updated.mapped('id')
                        _logger.info(_updated_ids)
                        _new_candidates = product_tmpl.product_variant_ids.filtered(lambda pv: pv.id not in _updated_ids)
                        _logger.info(_new_candidates)
                        if _all_variations:
                            for aix in range(len(_all_variations)):
                                var_info = _all_variations[aix]
                                for pvar in _new_candidates:
                                    if (pvar._is_product_combination(var_info)):
                                        var_attributes = pvar._update_sku_attribute( attributes=("attributes" in var_info and var_info["attributes"]), set_sku=config.mercadolibre_post_default_code,var_info=var_info )
                                        var_attributes and var_info.update({"attributes": var_attributes })
                                        varias["variations"].append(var_info)
                                        _logger.info("news:")
                                        _logger.info(var_info)

                        _logger.info(varias)
                        responsevar = product.meli_id and meli.put_mini("/items/"+product.meli_id, meli_body_drop_empty_gtin_reason(varias), {'access_token':meli.access_token})
                        rjsonv = responsevar and responsevar.json()
                        _logger.info(rjsonv)
                        if (rjsonv and "error" in rjsonv):
                            error_msg = 'MELI RESP.: <h6>Mensaje de error</h6><br/><h6>Mensaje</h6> %s<br/><h6>Status</h6> %s<br/><h6>Cause</h6> %s<br/><h7>Error completo:</h7><span>%s</span><br/>' % (rjsonv["message"], rjsonv["status"], rjsonv["cause"], rjsonv["error"])
                            _logger.error(error_msg)
                            if (rjsonv["error"]=="forbidden"):
                                url_login_meli = meli.auth_url()
                                return warningobj.info( title='MELI WARNING', message="Debe iniciar sesión en MELI con el usuario correcto.", message_html="<br><br>"+error_msg, context={ "rjson": rjsonv })
                            else:
                                return warningobj.info( title='MELI WARNING', message="Completar todos los campos y revise el mensaje siguiente.", message_html="<br><br>"+error_msg, context={ "rjson": rjsonv } )


                        if (rjsonv and "variations" in rjsonv):
                            for ix in range(len(rjsonv["variations"]) ):
                                _var = rjsonv["variations"][ix]
                                for pvar in product_tmpl.product_variant_ids:
                                    if (pvar._is_product_combination(_var) and 'id' in _var):
                                        pvar.meli_id_variation = _var["id"]
                                        pvar.meli_price = str(_var["price"])

                        #_logger.debug(responsevar.json())
                        resdes = product.meli_id and meli.put_mini("/items/"+product.meli_id+"/description", bodydescription, {'access_token':meli.access_token})
                        #_logger.debug(resdes.json())
                        del body['price']
                        del body['available_quantity']
                        del body["pictures"]
                        _logger.info("update post 1:"+str(body))
                        meli_body_drop_empty_gtin_reason(body)  # [26.654]
                        resbody = product.meli_id and meli.put_mini("/items/"+product.meli_id, body, {'access_token':meli.access_token})
                        #_logger.info(str(resbody and resbody.json()))
                         #responsevar = meli.put("/items/"+product.meli_id, {"initial_quantity": product.meli_available_quantity, "available_quantity": product.meli_available_quantity }, {'access_token':meli.access_token})
                         #_logger.debug(responsevar)
                         #_logger.debug(responsevar.json())

                        return {}
                    else:
                        # Pasar las imagenes del template para que las variaciones las usen
                        # Esto evita exceder el limite de 12 imagenes de MercadoLibre
                        template_pic_ids = [pic['id'] for pic in body["pictures"] if 'id' in pic]
                        variations = product_tmpl._variations(meli=meli, config=config, template_pic_ids=template_pic_ids)
                        _logger.info("Variations:")
                        _logger.info(variations)
                        if (variations):
                            body["variations"] = []
                            for var in variations:
                                var["price"] = str(product_tmpl.meli_price)
                                body["variations"].append(var)

                            import pprint
                            formatted_json_str = pprint.pformat(body["variations"])
                            _logger.info("body_varias (N var):"+str(formatted_json_str))
                        #del body['price']
                        del body['available_quantity']
                        del body['price']
                        #del body["pictures"]

                else:
                    _logger.debug("Variant not able to post, variant principal.")
                    return {}
            else:
                _logger.debug("Variant principal not defined yet. Cannot post.")
                return {}
        else:
            if ( productjson and len(productjson["variations"])==1 ):
                varias = {
                    "title": body["title"],
                    "pictures": body["pictures"],
                    "variations": [],
                    "attributes": attributes or ("attributes" in body and body["attributes"])
                }
                var_pics = []
                if (len(body["pictures"])):
                    for pic in body["pictures"]:
                        var_pics.append(pic['id'])
                _logger.info("Singl variation already posted, must update it")
                for ix in range(len(productjson["variations"]) ):
                    _logger.info("Variation to update!!")
                    _logger.info(productjson["variations"][ix])
                    var_info = {
                        "id": str(productjson["variations"][ix]["id"]),
                        "price": str(product_tmpl.meli_price),
                        "available_quantity": product.meli_available_quantity,
                        "picture_ids": var_pics
                    }
                    var_attributes = product._update_sku_attribute( attributes=("attributes" in var_info and var_info["attributes"]),
                                                                    set_sku=config.mercadolibre_post_default_code,
                                                                    set_barcode=config.mercadolibre_post_barcode,
                                                                    var_info=var_info)
                    var_attributes and var_info.update({"attributes": var_attributes })
                    varias["variations"].append(var_info)

                    #WARNING: only for single variation
                    product.meli_id_variation = productjson["variations"][ix]["id"]

                _logger.info(varias)
                responsevar = product.meli_id and meli.put_mini("/items/"+product.meli_id, meli_body_drop_empty_gtin_reason(varias), {'access_token':meli.access_token})
                _logger.info(str(responsevar and responsevar.json()))
                #_logger.debug(responsevar.json())
                resdes = product.meli_id and meli.put_mini("/items/"+product.meli_id+"/description", bodydescription, {'access_token':meli.access_token})
                #_logger.debug(resdes.json())
                del body['price']
                del body['available_quantity']
                del body["pictures"]
                _logger.info("update post 2:"+str(body))
                meli_body_drop_empty_gtin_reason(body)  # [26.654]
                resbody = product.meli_id and meli.put_mini("/items/"+product.meli_id, body, {'access_token':meli.access_token})
                _logger.info(str(resbody and resbody.json()))
                return {}

        #check fields
        #if (product.meli_description==False or ( product.meli_description and len(product.meli_description)==0) ):
        #    return warningobj.info(title='MELI WARNING', message="Debe completar el campo description en la plantilla de MercadoLibre o del producto (Descripción de Ventas)", message_html="<h3>Descripción faltante</h3>")

        #free shipping
        # https://api.mercadolibre.com/users/{user_id}/shipping_modes?category_id={category_id}&item_price=550
        try:
            meli_body_drop_empty_gtin_reason(body)  # [26.654] alta y update: con GTIN no va EMPTY_GTIN_REASON
            if product.meli_id:
                _logger.info("update meli put:"+str(body))

                resdescription = meli.put_mini("/items/"+str(product.meli_id)+"/description", bodydescription, {'access_token':meli.access_token})
                rjsondes = resdescription.json()
                _logger.info("rjsondes:"+str(rjsondes))

                response = meli.put_mini("/items/"+str(product.meli_id), body, {'access_token':meli.access_token})
                _logger.info("put response:"+str(response))
                rjson = response.json()
                _logger.info("put response json:"+str(response.json()))
                _logger.info("put rjson:"+str(rjson))
            else:
                assign_img = True and product.meli_imagen_id
                _logger.info("first post:" + str(body))
                response = meli.post("/items", body, {'access_token':meli.access_token})
                rjson = response.json()
                _logger.info("rjson:"+str(rjson))

        except Exception as E:
            _logger.error("Exception"+str(E))
            #rjson = { "error": str(E) }
            pass;
        #check response
        # _logger.info( response )


        #check error
        if "error" in rjson:
            #error_msg = '<h6>Mensaje de error de MercadoLibre: %s; status: %s </h6><h2>Mensaje: %s</h2><br/><h6>Cause: </h6> %s' % (rjson["error"], rjson["status"], rjson["message"], rjson["cause"])
            error_msg = '<h6>Mensaje de error de MercadoLibre</h6><br/><h2>Mensaje: %s</h2><br/><h6>Status</h6> %s<br/><h6>Cause</h6> %s<br/><h6>Error completo:</h6><br/><span>%s</span><br/>' % (rjson["message"], rjson["status"], rjson["cause"], rjson["error"])
            _logger.error(error_msg)
            if (rjson["cause"] and rjson["cause"][0] and "message" in rjson["cause"][0]):
                error_msg+= '<h3>'+str(rjson["cause"][0]["message"])+'</h3>'
            #expired token
            if "message" in rjson and (rjson["error"]=="forbidden" or rjson["message"]=='invalid_token' or rjson["message"]=="expired_token"):
                url_login_meli = meli.auth_url()
                return warningobj.info( title='MELI WARNING', message="Debe iniciar sesión en MELI:  "+str(rjson["message"]), message_html="<br><br>"+error_msg, context= { "rjson": rjson })
            else:
                 #Any other errors
                return warningobj.info( title='MELI WARNING', message="Recuerde completar todos los campos y revise el mensaje siguiente.", message_html="<br><br>"+error_msg, context= { "rjson": rjson } )

        #last modifications if response is OK
        if "id" in rjson:
            product.write( { 'meli_id': rjson["id"]} )
            # [caso de un cliente] Si el publicar/actualizar llevaba el cambio de categoria y ML no lo
            # rechazo, la publicacion ya esta en la categoria nueva: se apaga la marca de pendiente
            # y la sincronizacion desde ML vuelve a mandar sobre este campo.
            if body.get("category_id"):
                _logger.info("update post: categoria aplicada en ML (%s) para el item %s",
                             body.get("category_id"), rjson.get("id"))
                product.with_context(meli_category_sync=True).write({'meli_category_pending_post': False})
            if ("variations" in rjson):
                for ix in range(len(rjson["variations"]) ):
                    _var = rjson["variations"][ix]
                    for pvar in product_tmpl.product_variant_ids:
                        if (pvar._is_product_combination(_var) and 'id' in _var):
                            pvar.meli_id_variation = _var["id"]


        posting_fields = {'posting_date': str(datetime.now()),'meli_id': product.meli_id,'product_id':product.id,'name': 'Post: ' + product.meli_title }

        posting = self.env['mercadolibre.posting'].search( [('meli_id','=',product.meli_id)])
        posting_id = posting.id

        if not posting_id:
            posting_id = self.env['mercadolibre.posting'].create((posting_fields)).id
        else:
            posting.write(( { 'product_id':product.id, 'name': 'Post: ' + product.meli_title }))

        force_meli_active = False
        if ("force_meli_active" in self.env.context):
            force_meli_active = self.env.context.get("force_meli_active")
        if (force_meli_active==True):
            product.product_meli_status_active()

        return {}

    def _meli_available_quantity( self, meli=False, config=None ):
        # 26.412 (un caso): variante con 'Stock retenido en ML' ⇒ se publica 0 hasta habilitarla.
        if self._meli_stock_hold_active():
            return 0

        product = self
        product_tmpl = product.product_tmpl_id
        new_meli_available_quantity = product.meli_available_quantity

        if (product.virtual_available):
            if (product.virtual_available>=0):
                new_meli_available_quantity = product.virtual_available

        # Chequea si es fabricable
        product_fab = False
        if (1==1 and product.virtual_available<=0 and product.route_ids):
            for route in product.route_ids:
                if (1==2 and route.name in ['Fabricar','Manufacture']):
                    #raise ValidationError("Fabricar")
                    #product.meli_available_quantity = product.meli_available_quantity
                    _logger.info("Fabricar:"+str(new_meli_available_quantity))
                    product_fab = True
            if (not product_fab and product.virtual_available==0):
                new_meli_available_quantity = product.virtual_available

        if (1==2 and 'mrp.bom' in self.env and new_meli_available_quantity<=10000):
            bom_id = self.env['mrp.bom'].search([('product_id','=',product.id)],limit=1)
            if bom_id and bom_id.type == 'phantom':
                _logger.info(bom_id.type)
                #chequear si el componente principal es fabricable
                for bom_line in bom_id.bom_line_ids:
                    if (bom_line.product_id.default_code.find(product_tmpl.code_prefix)==0):
                        _logger.info(product_tmpl.code_prefix)
                        _logger.info(bom_line.product_id.default_code)
                        for route in bom_line.product_id.route_ids:
                            if (1==2 and route.name in ['Fabricar','Manufacture']):
                                _logger.info("Fabricar")
                                new_meli_available_quantity = 1
                            if (1==2 and route.name in ['Comprar','Buy']):
                                _logger.info("Comprar")
                                new_meli_available_quantity = bom_line.product_id.virtual_available

        return new_meli_available_quantity

    def product_post_stock( self, context=None, meli=False, config=None ):
        context = context or self.env.context
        _logger.info("meli_oerp > product_post_stock context: " + str(context))
        company = self.env.user.company_id
        warningobj = self.env['meli.warning']

        product_obj = self.env['product.product']
        product = self
        product_tmpl = self.product_tmpl_id
        config = config or company
        error = {}

        if not meli or not hasattr(meli, 'client_id'):
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.need_login():
                return meli.redirect_login()

        product.meli_stock_update = ml_datetime(datetime.now())
        product_tmpl.meli_stock_update = product.meli_stock_update

        if "meli_update_stock_blocked" in product_tmpl._fields and product_tmpl.meli_update_stock_blocked:
            error = { "error": "Blocked by product template configuration." }
            product.meli_stock_error = str(error)
            product_tmpl.meli_stock_error = product.meli_stock_error
            meli_message_post(product, error["error"])
            meli_message_post(product_tmpl, error["error"])
            return error

        if "meli_update_stock_blocked" in product._fields and product.meli_update_stock_blocked:
            error = { "error": "Blocked by product configuration." }
            product.meli_stock_error = str(error)
            product_tmpl.meli_stock_error = product.meli_stock_error
            meli_message_post(product, error["error"])
            meli_message_post(product_tmpl, error["error"])
            return error

        try:
            #self.product_update_stock()
            product_fab = False
            if (1==1 and product.virtual_available<=0 and product.route_ids):
                for route in product.route_ids:
                    if (1==2 and route.name in ['Fabricar','Manufacture']):
                        _logger.info("Fabricar:"+str(product.meli_available_quantity))
                        product_fab = True

            if (not product_fab):
                product.meli_available_quantity = product._meli_available_quantity(meli=meli,config=config)

            if product.meli_available_quantity<0:
                product.meli_available_quantity = 0

            fields = {
                "available_quantity": product.meli_available_quantity
            }

            _logger.info("post stock:"+str(product.meli_available_quantity))
            #_logger.info("product_tmpl.meli_pub_as_variant:"+str(product_tmpl.meli_pub_as_variant))
            #_logger.info(product_tmpl.meli_pub_principal_variant.id)
            if (product_tmpl.meli_pub_as_variant):
                productjson = False
                if (product_tmpl.meli_pub_principal_variant.id==False and len(product_tmpl.product_variant_ids)):
                    product_tmpl.meli_pub_principal_variant = product_tmpl.product_variant_ids[0]

                if (product_tmpl.meli_pub_principal_variant.id):
                    base_meli_id = product_tmpl.meli_pub_principal_variant.meli_id
                    if (base_meli_id):
                        response = meli.get("/items/%s" % base_meli_id, {'access_token':meli.access_token, 'include_attributes': 'all'})
                        if (response):
                            productjson = response.json()

                #chequeamos la variacion de este producto
                if ( productjson and "variations" in productjson and len(productjson["variations"]) ):
                    varias = {
                        "variations": []
                    }
                    _logger.info("product_post_stock > Update variations stock")
                    found_comb = False
                    pictures_v = []
                    same_price = False
                    for ix in range(len(productjson["variations"]) ):
                        #check if combination is related to this product
                        if 'picture_ids' in productjson["variations"][ix]:
                            if (len(productjson["variations"][ix]["picture_ids"])>len(pictures_v)):
                                pictures_v = productjson["variations"][ix]["picture_ids"]
                        same_price = productjson["variations"][ix]["price"]
                        _logger.info(productjson["variations"][ix])
                        if (self._is_product_combination(productjson["variations"][ix]) or str(productjson["variations"][ix]["id"])==str(product.meli_id_variation)):
                            _logger.info("_is_product_combination! Post stock to variation")
                            #_logger.info(productjson["variations"][ix])
                            found_comb = True
                            #reset meli_id_variation (TODO: resetting must be done outside)
                            product.meli_id_variation = productjson["variations"][ix]["id"]
                            var = {
                                #"id": str( product.meli_id_variation ),
                                "available_quantity": product.meli_available_quantity,
                                #"picture_ids": ['806634-MLM<id>_092018', '928808-MLM<id>_092018', '643737-MLM<id>_092018', '934652-MLM<id>_092018']
                            }
                            varias["variations"].append(var)
                            #_logger.info(varias)
                            _logger.info(var)
                            responsevar = meli.put_mini("/items/"+product.meli_id+'/variations/'+str( product.meli_id_variation ), var, {'access_token':meli.access_token})
                            #_logger.info(responsevar.json())
                            if responsevar:
                                _logger.info(responsevar.json())
                                rjson = responsevar.json()
                                if rjson:
                                    if "error" in rjson:
                                        _logger.error(rjson)
                                        error = rjson
                                        product.meli_stock_error = str(error)
                                        product_tmpl.meli_stock_error = product.meli_stock_error
                                        return error

                    if found_comb==False:
                        #add combination!!
                        _logger.info("Combination not founded: add combination")
                        addvar = self._combination()
                        #_logger.info(addvar)
                        if addvar:
                            if ('picture_ids' in addvar):
                                if len(pictures_v)>=len(addvar["picture_ids"]):
                                    addvar["picture_ids"] = pictures_v
                            if (config.mercadolibre_post_default_code): #TODO: fixing SKU must be specific parameter
                                addvar["seller_custom_field"] = product.default_code
                            addvar["price"] = same_price
                            #_logger.info("Add variation!")
                            #_logger.info(addvar)
                            responsevar = meli.post("/items/"+product.meli_id+"/variations", addvar, {'access_token':meli.access_token})
                            if responsevar:
                                _logger.info(responsevar.json())
                                rjson = responsevar.json()
                                if rjson:
                                    if "error" in rjson:
                                        error = rjson
                                        product.meli_stock_error = str(error)
                                        product_tmpl.meli_stock_error = product.meli_stock_error
                                        return error
                            #_logger.info(responsevar.json())
                #_logger.info("Available:"+str(product_tmpl.virtual_available))
                best_available = 0
                for vr in product_tmpl.product_variant_ids:
                    sum = vr.meli_available_quantity
                    if (sum<0):
                        sum = 0
                    best_available+= sum
                if (best_available>0 and product.meli_status=="paused" and product.meli_update_stock_blocked==False and product_tmpl.meli_update_stock_blocked==False):
                    _logger.info(
                        "STOCK_SYNC REACTIVATE (variant): %s meli_id=%s best_available=%s → activating",
                        product.default_code, product.meli_id, best_available
                    )
                    product.product_meli_status_active()
                elif (best_available<=0 and product.meli_status=="active"):
                    _logger.info("Pause!")
                    #product.product_meli_status_pause()
            else:
                if (product.meli_id and not product.meli_id_variation):
                    #_logger.info("meli:"+str(meli))
                    response = meli.get("/items/%s" % product.meli_id, {'access_token':meli.access_token})
                    if (response):
                        pjson = response.json()
                        if "variations" in pjson:
                            if (len(pjson["variations"])==1):
                                product.meli_id_variation = pjson["variations"][0]["id"]

                if (product.meli_id_variation):
                    #_logger.info("Posting using product.meli_id_variation")
                    var = {
                        #"id": str( product.meli_id_variation ),
                        "available_quantity": product.meli_available_quantity,
                        #"picture_ids": ['806634-MLM<id>_092018', '928808-MLM<id>_092018', '643737-MLM<id>_092018', '934652-MLM<id>_092018']
                    }
                    responsevar = meli.put_mini("/items/"+product.meli_id+'/variations/'+str( product.meli_id_variation ), var, {'access_token':meli.access_token})
                    if (responsevar):
                        rjson = responsevar.json()
                        if rjson:
                            _logger.info(rjson)
                            if ('available_quantity' in rjson):
                                _logger.info( "Posted ok:" + str(rjson['available_quantity']) )
                            if "error" in rjson:
                                error = rjson
                                product.meli_stock_error = str(error)
                                product_tmpl.meli_stock_error = product.meli_stock_error
                                return error
                else:
                    response = meli.put_mini("/items/"+product.meli_id, fields, {'access_token':meli.access_token})
                    if (response):
                        rjson = response.json()
                        if ('available_quantity' in rjson):
                            _logger.info( "Posted ok:" + str(rjson['available_quantity']) )
                        if "error" in rjson:
                            error = rjson
                            product.meli_stock_error = str(error)
                            product_tmpl.meli_stock_error = product.meli_stock_error
                            return error

                _ml_status_now = product.meli_status
                if (product.meli_available_quantity<=0 and _ml_status_now=="active"):
                    #product.product_meli_status_pause(meli=meli)
                    _logger.info("pause")
                elif (product.meli_available_quantity>0 and _ml_status_now=="paused" and product.meli_update_stock_blocked==False and product_tmpl.meli_update_stock_blocked==False):
                    _logger.info(
                        "STOCK_SYNC REACTIVATE: %s meli_id=%s qty=%s meli_status=paused → activating",
                        product.default_code, product.meli_id, product.meli_available_quantity
                    )
                    product.product_meli_status_active(meli=meli)

        except Exception as e:
            # 26.87 (H1): la excepcion se registraba en meli_stock_error pero la
            # funcion devolvia {} = EXITO. El llamador marcaba el binding como
            # publicado y la publicacion salia de la cola sin haberse actualizado.
            # Ahora el error viaja en el return.
            _logger.error("product_post_stock > exception error: %s", e, exc_info=True)
            error = { 'error': str(e) }
            product.meli_stock_error = str(error)
            product_tmpl.meli_stock_error = product.meli_stock_error

        product.meli_stock_error = str(error) if error else "Ok"
        product_tmpl.meli_stock_error = product.meli_stock_error
        # 26.87 (H1): devolver el error si lo hubo (antes: siempre {}).
        return error or {}

    #update internal product stock based on meli_default_stock_product
    def product_update_stock(self, stock=False, meli=False, config=None):
        product = self
        uomobj = self.env[uom_model]
        _stock = product.virtual_available

        try:
            if (stock!=False):
                _stock = stock
                if (_stock<0):
                    _stock = 0

            if (product.default_code):
                product.set_bom()

            if (product.meli_default_stock_product):
                _stock = product.meli_default_stock_product._meli_available_quantity(meli=meli,config=config)
                if (_stock<0):
                    _stock = 0

            if (1==2 and _stock>=0 and product._meli_available_quantity(meli=meli,config=config)!=_stock):
                _logger.info("Updating stock for variant." + str(_stock) )
                stock_inventory_action_done( self, product=product, stock=_stock, config=config )
        except Exception as e:
            _logger.info("product_update_stock Exception")
            _logger.info(e, exc_info=True)


    def product_post_price(self, context=None, meli=None):
        context = context or self.env.context
        company = get_company_selected( self, context=context )

        warningobj = self.env['meli.warning']

        product_obj = self.env['product.product']
        product = self
        product_tmpl = self.product_tmpl_id

        if not product.meli_id:
            return {}

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.need_login():
                return meli.redirect_login()

        product.set_meli_price()

        meli_id = product.meli_id
        meli_id_variation = product.meli_id_variation
        meli_price = product.meli_price
        meli_currency = product.meli_currency or product_tmpl.meli_currency

        fields = {
            "price": meli_price
        }

        fields_cur = {}

        pjson = False

        if (meli_id):
            response = meli.get("/items/%s" % (str(meli_id)), {'access_token':meli.access_token})
            if (response):
                pjson = response.json()

        if pjson and "currency_id" in pjson:
            if meli_currency and str(pjson["currency_id"])!=str(meli_currency):
                fields_cur = {
                    "currency_id": meli_currency
                }
                fields.update(fields_cur)

        if (meli_id and not meli_id_variation and pjson):
            #_logger.info("meli:"+str(meli))
            if "variations" in pjson:
                if (len(pjson["variations"])==1):
                    meli_id_variation = pjson["variations"][0]["id"]
                    product.meli_id_variation = meli_id_variation

        if (meli_id_variation):
            if "variations" in pjson:
                vars = []
                for varx in pjson["variations"]:
                #_logger.info("Posting using product.meli_id_variation")
                    var = {
                        "id": varx["id"],
                        "price": meli_price,
                        #"picture_ids": ['806634-MLM<id>_092018', '928808-MLM<id>_092018', '643737-MLM<id>_092018', '934652-MLM<id>_092018']
                    }
                    vars.append(var)
                _logger.info("product_post_price (variations):"+str(vars))

                fields = { "variations": vars }
                if fields_cur:
                    fields.update(fields_cur)

                #responsevar = meli.put("/items/"+str(meli_id)+'/variations/'+str( meli_id_variation ), var, {'access_token':meli.access_token})
                responsevar = meli.put_mini("/items/"+str(meli_id), fields, {'access_token':meli.access_token})
                if (responsevar):
                    rjson = responsevar.json()
                    if rjson:
                        #_logger.info('rjson'+str(rjson))
                        if "error" in rjson:
                            _logger.error(rjson)
                            self.meli_price_error = str(rjson)
                            self.meli_price_update = ml_datetime( str( datetime.now() ) )
                            self.product_tmpl_id.meli_price_error = self.meli_price_error
                            return rjson
                        if ('price' in rjson):
                            _logger.info( "Posted price ok (variations)" + str(meli_id) + ": " + str(rjson['price']) )
                        else:
                            _logger.info( "Posted price ok (variations)" + str(meli_id) + ": " + str('variations' in rjson and rjson['variations']))


        else:
            _logger.info("product_post_price (single):"+str(fields))
            response = meli.put_mini("/items/"+str(meli_id), fields, {'access_token':meli.access_token})
            if response:
                rjson = response.json()
                if rjson and "error" in rjson:
                    _logger.error(rjson)
                    self.meli_price_error = str(rjson)
                    self.meli_price_update = ml_datetime( str( datetime.now() ) )
                    self.product_tmpl_id.meli_price_error = self.meli_price_error
                    return rjson
                _logger.info( "Posted price ok (single)" + str(rjson))
                if (rjson and len(rjson) and 'price' in rjson):
                    _logger.info( "Posted price ok (single)" + str(meli_id) + ": " + str(rjson['price']) )
                self.meli_price_error = 'ok'
                self.meli_price_update = ml_datetime( str( datetime.now() ) )
                self.product_tmpl_id.meli_price_error = self.meli_price_error
                self.product_tmpl_id.meli_price_update = self.meli_price_update

        self.meli_price_update = ml_datetime( str( datetime.now() ) )
        self.product_tmpl_id.meli_price_error = self.meli_price_error
        self.product_tmpl_id.meli_price_update = self.meli_price_update

        return {}

    def product_post_title(self, context=None, meli=None):
        # Empuja SOLO el título de la publicación a ML (no el producto completo).
        # Espejo de product_post_price: PUT /items/{meli_id} { 'title': <titulo> }.
        # El título es un campo a nivel item (no por variación), asi que el body es
        # siempre { 'title': title } contra el item padre (meli_id), aun con variaciones.
        # Devuelve {} en OK, o el rjson con 'error' en falla (para el wizard).
        context = context or self.env.context
        company = get_company_selected( self, context=context )

        product = self
        product_tmpl = self.product_tmpl_id

        if not product.meli_id:
            return {}

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.need_login():
                return meli.redirect_login()

        meli_id = product.meli_id
        # Fuente del título: meli_title del producto -> nombre -> meli_title de la plantilla
        title = product.meli_title or product.name or (product_tmpl and product_tmpl.meli_title)
        if not title:
            _logger.error("product_post_title: título vacío para meli_id:"+str(meli_id))
            return {}

        _logger.info("product_post_title (single) /items/"+str(meli_id)+" title:"+str(title))
        response = meli.put_mini("/items/"+str(meli_id), { 'title': title }, {'access_token':meli.access_token})
        if response:
            rjson = response.json()
            if rjson and "error" in rjson:
                _logger.error("product_post_title error /items/"+str(meli_id)+": "+str(rjson))
                return rjson
            _logger.info("Posted title ok (single) /items/"+str(meli_id)+": "+str(title))
        return {}

    def product_post_category(self, context=None, meli=None):
        # [caso de un cliente] Empuja SOLO la categoria de la publicacion a ML (no el producto completo).
        # Espejo exacto de product_post_title: PUT /items/{meli_id} { 'category_id': <MLXNNNN> }.
        #
        # POR QUE EXISTE: el body de update de product_post() NO incluia category_id (solo viaja en el
        # ALTA), asi que cambiar la categoria en Odoo y apretar Publicar no cambiaba nada en ML y no
        # avisaba. Ver product_post(): ahora tambien la manda cuando difiere.
        #
        # ML PUEDE RECHAZARLO y es esperable: la categoria de un item publicado solo se puede cambiar
        # bajo sus reglas (tipicamente sin ventas y fuera de catalogo) y la categoria destino puede
        # exigir atributos que el item no tiene (p.ej. GTIN obligatorio en las hojas de cartas TCG).
        # En ese caso devolvemos el rjson con 'error' para que el wizard lo muestre TAL CUAL: el
        # motivo es de ML, no nuestro. Devuelve {} en OK.
        context = context or self.env.context
        company = get_company_selected( self, context=context )

        product = self
        product_tmpl = self.product_tmpl_id

        if not product.meli_id:
            return {}

        category_id = (product.meli_category and product.meli_category.meli_category_id) or \
                      (product_tmpl and product_tmpl.meli_category and product_tmpl.meli_category.meli_category_id)
        if not category_id:
            _logger.error("product_post_category: sin categoria en Odoo para meli_id:"+str(product.meli_id))
            return {}

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.need_login():
                return meli.redirect_login()

        meli_id = product.meli_id

        _logger.info("product_post_category (single) /items/"+str(meli_id)+" category_id:"+str(category_id))
        response = meli.put_mini("/items/"+str(meli_id), { 'category_id': category_id }, {'access_token':meli.access_token})
        if response:
            rjson = response.json()
            if rjson and "error" in rjson:
                _logger.error("product_post_category error /items/"+str(meli_id)+": "+str(rjson))
                return rjson
            _logger.info("Posted category ok (single) /items/"+str(meli_id)+": "+str(category_id))
            # Aplicada en ML: se apaga la marca de "cambiada en Odoo y todavia sin publicar".
            product.with_context(meli_category_sync=True).meli_category_pending_post = False
        return {}

    def get_title_for_meli(self):
        return self.name

    def action_category_predictor(self):
        return self.product_tmpl_id.action_category_predictor()

    def write(self, vals):
        # [caso de un cliente] Si alguien cambia la categoria de una publicacion ya publicada, se marca
        # "cambiada sin publicar": ML todavia tiene la anterior. Esa marca es la que impide que la
        # sincronizacion desde ML la revierta antes de que llegue a aplicarse (_meli_set_category).
        # El contexto meli_category_sync distingue lo que escribe el conector de lo que cambia una
        # persona: el conector nunca marca.
        if 'meli_category' in vals and not self.env.context.get('meli_category_sync'):
            for product in self:
                if product.meli_id and vals.get('meli_category') != (product.meli_category.id or False):
                    vals = dict(vals, meli_category_pending_post=bool(vals.get('meli_category')))
                    break
        return super().write(vals)

    @api.onchange('meli_id') # if these fields are changed, call method
    def change_meli_id(self):
        for p in self:
            if p.product_tmpl_id:
                p.product_tmpl_id.update_meli_ids()

    #typical values
    meli_category_pending_post = fields.Boolean(string='Categoría cambiada sin publicar',
        help="Se marca sola cuando alguien cambia la categoría en Odoo y la publicación en Mercado "
             "Libre todavía tiene la anterior. Mientras esté marcada, la sincronización desde ML NO "
             "pisa la categoría elegida (antes la revertía y el cambio se perdía en silencio). "
             "Se apaga sola cuando la categoría se aplica en ML.",
        default=False, copy=False)
    meli_title = fields.Char(string='Nombre del producto en Mercado Libre',size=256)
    meli_family_name = fields.Char(string='Nombre de la familia en el user product en Mercado Libre',size=256)
    meli_family_id = fields.Char(string='ID de familia ML (user_product_seller)',size=128,index=True)
    meli_description = fields.Text(string='Descripción')
    meli_category = fields.Many2one("mercadolibre.category","Categoría de MercadoLibre")
    meli_price = fields.Char( string='Precio',help='Precio de venta en ML', size=128)
    meli_dimensions = fields.Char( string="Dimensiones del producto", size=128)
    meli_pub = fields.Boolean('Meli Publication',help='MELI Product',index=True)

    meli_buying_mode = fields.Selection( [("buy_it_now","Compre ahora"),("classified","Clasificado")], string='Método de compra')
    meli_currency = fields.Selection([("ARS","Peso Argentino (ARS)"),
                                        ("MXN","Peso Mexicano (MXN)"),
                                        ("COP","Peso Colombiano (COP)"),
                                        ("PEN","Sol Peruano (PEN)"),
                                        ("BOB","Boliviano (BOB)"),
                                        ("BRL","Real (BRL)"),
                                        ("CLP","Peso Chileno (CLP)"),
                                        ("CRC","Colon Costarricense (CRC)"),
                                        ("UYU","Peso Uruguayo (UYU)"),
                                        ("VES","Bolivar Soberano (VES)"),
                                        ("PAB","Balboa Panameño (PAB)"),
                                        ("USD","Dolar Estadounidense (USD)")],
                                        string='Moneda')
    meli_condition = fields.Selection([ ("new", "Nuevo"), ("used", "Usado"), ("not_specified","No especificado")],'Condición del producto')
    meli_warranty = fields.Char(string='Garantía', size=256)
    meli_listing_type = fields.Selection([("free","Libre"),("bronze","Bronce"),("silver","Plata"),("gold","Oro"),("gold_premium","Gold Premium"),("gold_special","Gold Special/Clásica"),("gold_pro","Oro Pro")], string='Tipo de lista')

    #post only fields
    meli_post_required = fields.Boolean(string='Publicable', help='Este producto es publicable en Mercado Libre')
    meli_id = fields.Char(string='ML Id', help='Id del item asignado por Meli', size=256, index=True)
    #meli_description_banner_id = fields.Many2one("mercadolibre.banner",string="Description Banner")
    meli_buying_mode = fields.Selection(string='Método',help='Método de compra',selection=[("buy_it_now","Compre ahora"),("classified","Clasificado")])
    meli_price_fixed = fields.Boolean(string='Price is fixed')
    meli_available_quantity = fields.Integer(string='Cantidades', help='Cantidad disponible a publicar en ML')
    meli_max_purchase_quantity = fields.Integer(string='Max Compra', help='Cantidad maxima por compra en ML')
    meli_manufacturing_time = fields.Char(string='Manufacturing time', help='Tiempo de fabricacion (30 días)')

    meli_imagen_logo = fields.Char(string='Imagen Logo', default=False)
    meli_imagen_id = fields.Char(string='Imagen Id', size=256)
    meli_imagen_link = fields.Char(string='Imagen Link', size=256)
    meli_imagen_hash = fields.Char(string='Imagen Hash')
    meli_multi_imagen_id = fields.Char(string='Multi Imagen Ids', size=512)
    meli_video = fields.Char(string='Video (id de youtube)', default='')

    meli_permalink = fields.Char( compute='_compute_meli_permalink', size=256, string='Link', help='PermaLink en MercadoLibre (calculado desde meli_id, sin llamada API)', depends=['meli_id'] )
    meli_permalink_edit = fields.Char( compute=product_get_meli_update, size=256, string='Link Edit',help='PermaLink Edit in MercadoLibre' )
    meli_permalink_api = fields.Char( compute=product_get_meli_update, size=256, string='Link Api',help='PermaLink Api in MercadoLibre' )
    meli_state = fields.Boolean( compute=product_get_meli_update, string='Login',help="Inicio de sesión requerida" )
    meli_status = fields.Char( compute=product_get_meli_update, size=128, string='Status', help="Estado del producto en ML" )
    meli_sub_status = fields.Char( compute=product_get_meli_update, size=128, string='Sub status',help="Sub Estado del producto en ML" )

    meli_attributes = fields.Text(string='Atributos')
    meli_attributes_input = fields.Text(
        string='Atributos a publicar (JSON)',
        help="Atributos para mandar a Mercado Libre, en formato JSON. Pensado para carga MASIVA: "
             "es un campo de texto, así que se importa desde un Excel y se edita en lote desde la "
             "lista.\n\n"
             "Ejemplo:\n"
             "[{'id': 'BRAND', 'value_name': 'Magic: The Gathering'}, "
             "{'id': 'EDITION', 'value_name': 'Marvel Super Heroes'}]\n\n"
             "Sólo se usa en la PRIMERA publicación (mientras el producto no tenga publicación en "
             "ML). Completa a los atributos que ya salen de las líneas de atributo y del mapeo, "
             "sin pisarlos.\n\n"
             "No confundir con 'Atributos' (el campo de al lado), que es de sólo lectura: refleja lo "
             "que se mandó en la última publicación.")

    meli_model = fields.Char(string="Modelo",size=256)
    meli_brand = fields.Char(string="Marca",size=256)
    meli_default_stock_product = fields.Many2one("product.product","Producto de referencia para stock")
    meli_id_variation = fields.Char( string='Variation Id',help='Id de Variante de Meli', size=256, index=True )

    meli_user_product_id = fields.Char(string='Product User Id')

    meli_catalog_listing = fields.Boolean(string='Catalog Listing')
    meli_catalog_product_id = fields.Char(string='Catalog Product Id', size=256)
    meli_catalog_item_relations = fields.Char(string='Catalog Item Relations', size=256)
    meli_catalog_automatic_relist = fields.Boolean(string='Catalog Auto Relist')

    meli_shipping_logistic_type = fields.Char(string="Logistic Type",index=True)
    meli_shipping_free = fields.Boolean(string="Tiene envío gratis",index=True)

    meli_inventory_id = fields.Char(string="Inventory Id",index=True)

    meli_shipping_mode = fields.Char(string="Shipping Mode",help="Shipping modes (por usuario): custom, not_specified, me2. https://api.mercadolibre.com/users/USERID/shipping_preferences",index=True)
    meli_shipping_method = fields.Char(string="Shipping Method",help="Shipping methods: https://api.mercadolibre.com/sites/SITEID/shipping_methods",index=True)

    # Seller package dimensions - required by ML (SELLER_PACKAGE_* attributes)
    meli_seller_package_height = fields.Char(string="Alto del paquete [vendedor]", help="SELLER_PACKAGE_HEIGHT: Alto del paquete a enviar. Ej: '30 cm'")
    meli_seller_package_width  = fields.Char(string="Ancho del paquete [vendedor]", help="SELLER_PACKAGE_WIDTH: Ancho del paquete a enviar. Ej: '20 cm'")
    meli_seller_package_length = fields.Char(string="Largo del paquete [vendedor]", help="SELLER_PACKAGE_LENGTH: Largo del paquete a enviar. Ej: '40 cm'")
    meli_seller_package_weight = fields.Char(string="Peso del paquete [vendedor]", help="SELLER_PACKAGE_WEIGHT: Peso del paquete a enviar. Ej: '500 g'")

    # Product dimensions (item, NOT package) from ML WIDTH/HEIGHT/LENGTH. Mirror
    # of the same fields on product.template; the import fills both. [caso de un cliente]
    meli_product_width = fields.Float(string="Ancho del producto", help="Atributo WIDTH de la publicación (valor numérico).")
    meli_product_width_unit = fields.Char(string="Unidad ancho", help="Unidad del atributo WIDTH tal como la envía ML (ej. 'm', 'cm').")
    meli_product_height = fields.Float(string="Alto del producto", help="Atributo HEIGHT de la publicación (valor numérico).")
    meli_product_height_unit = fields.Char(string="Unidad alto", help="Unidad del atributo HEIGHT tal como la envía ML (ej. 'm', 'cm').")
    meli_product_length = fields.Float(string="Largo del producto", help="Atributo LENGTH de la publicación (valor numérico).")
    meli_product_length_unit = fields.Char(string="Unidad largo", help="Unidad del atributo LENGTH tal como la envía ML (ej. 'm', 'cm').")

    meli_vat = fields.Char(string="IVA [meli]", help="Atributo VALUE_ADDED_TAX de la publicación (ej. '21 %').")
    meli_import_duty = fields.Char(string="Impuesto interno [meli]", help="Atributo IMPORT_DUTY de la publicación (ej. '0 %').")

    meli_full_update = fields.Datetime(string="Product update",index=True)
    meli_image_update = fields.Datetime(string="Image update",index=True)
    meli_price_update = fields.Datetime(string="Price update",index=True)
    meli_stock_update = fields.Datetime(string="Stock Update",help="Ultima actualizacion de stock de Odoo a ML",index=True)

    # NOTE: This field is NOT automatically recomputed on stock_move_ids changes
    # to avoid serialization errors during high-volume order processing.
    # Use process_meli_stock_moves_update() or cron to update this field.
    # -------------------------------------------------------------------------
    # 26.87 (F1) — "sello" de último movimiento de stock
    #
    # ANTES se usaba MAX(stock_move.create_date). Eso es un BUG: create_date es
    # la fecha en que se CREO la fila, no en que el stock cambio. Consecuencias
    # medidas en produccion (un cliente, 28-jul-2026):
    #
    #   * El maximo SE CONGELA en cuanto deja de crearse movimientos nuevos.
    #     Como `stock_update` se sella en CADA push, la condicion de cola
    #     (meli_stock_moves_update > stock_update, ver mercadolibre.product
    #     _meli_stock_status) deja de cumplirse PARA SIEMPRE: el binding queda
    #     'updated', fuera de la cola, sin error y sin log. Drift silencioso.
    #   * Todo cambio de stock que no crea una fila nueva queda invisible:
    #     validar un move creado dias antes (209 casos en 60 dias en una sola
    #     cuenta), reservar/desreservar, cancelar, editar la cantidad.
    #
    # AHORA el sello es GREATEST(date, write_date, create_date):
    #   - `date`       : fecha efectiva del movimiento, solo si state='done'
    #                    (en los no-'done' `date` es una fecha PREVISTA, futura,
    #                    y adelantaria el sello a un evento que no ocurrio).
    #   - `write_date` : capta transiciones de estado sobre movimientos ya
    #                    existentes — validar, reservar/desreservar, cancelar —
    #                    que es justo lo que create_date no veia.
    #   - `create_date`: piso historico, para no perder el comportamiento viejo.
    # GREATEST de Postgres ignora los NULL, asi que no hace falta COALESCE.
    _MELI_MOVE_STAMP_SQL = (
        "GREATEST("
        " CASE WHEN state = 'done' THEN date ELSE NULL END,"
        " write_date,"
        " create_date"
        ")"
    )

    def _meli_move_stamps_by_product(self, product_ids):
        """Devuelve {product_id: sello} con el ultimo movimiento relevante de cada
        producto. Una sola query agregada (antes se iteraba stock_move_ids en
        Python, que en productos con miles de movimientos es carisimo)."""
        stamps = {}
        ids = tuple(pid for pid in set(product_ids or []) if pid)
        if not ids:
            return stamps
        # Este metodo se llama desde los hooks de stock_move: si el ORM todavia
        # tiene la escritura en cache, la SQL no la veria. Flusheamos SOLO
        # stock.move (otro modelo: no puede recursar sobre el campo que estamos
        # calculando). Defensivo por si cambia la API entre versiones de Odoo.
        try:
            self.env['stock.move'].flush_model(
                ['product_id', 'state', 'date', 'write_date', 'create_date'])
        except Exception:
            pass
        # _MELI_MOVE_STAMP_SQL es una constante de la clase; el dato (ids) va como parámetro
        self.env.cr.execute(  # pylint: disable=sql-injection
            "SELECT product_id, MAX(" + self._MELI_MOVE_STAMP_SQL + ") "
            "FROM stock_move WHERE product_id IN %s GROUP BY product_id",
            (ids,)
        )
        for pid, stamp in self.env.cr.fetchall():
            if stamp:
                stamps[pid] = stamp
        return stamps

    def _meli_stored_moves_stamps(self, product_ids):
        """Lee el meli_stock_moves_update YA GUARDADO, por SQL.

        Por SQL a proposito: este helper se usa DENTRO del compute del propio
        campo, y leerlo por ORM ahi dispararia el recomputo del campo que estamos
        calculando. El valor de la base es ademas justo el que necesitamos: el
        anterior, contra el que comparamos para no retroceder."""
        stored = {}
        ids = tuple(pid for pid in set(product_ids or []) if pid)
        if not ids:
            return stored
        self.env.cr.execute(
            "SELECT id, meli_stock_moves_update FROM product_product WHERE id IN %s",
            (ids,)
        )
        for pid, stamp in self.env.cr.fetchall():
            stored[pid] = stamp
        return stored

    def _meli_write_moves_stamp(self, new_stamp, current=None):
        """Escribe meli_stock_moves_update SIN RETROCEDER (F1b).

        El campo tiene que ser monotono. Si no lo fuera, una pasada de
        recomputo puede pisar hacia atras el NOW() que escriben por SQL los
        hooks de cancel/unreserve (meli_oerp_multiple/models/stock_move.py) y
        ANULAR una entrada de cola pendiente: el binding volveria a 'updated'
        sin haberse publicado nunca. Es exactamente el bug que perseguimos, en
        version sutil.

        `current` se pasa desde afuera (leido por SQL): NO se puede leer el campo
        por ORM aca, porque este helper corre dentro de su propio compute."""
        self.ensure_one()
        if new_stamp and current and current >= new_stamp:
            return  # ya tenemos un sello igual o mas nuevo: no retroceder
        if not new_stamp and current:
            return  # sin candidato nuevo, conservamos el que hay
        self.meli_stock_moves_update = new_stamp or False

    @api.depends()  # Empty depends - prevents automatic recompute on stock_move_ids
    def _meli_stock_moves_update( self ):
        _stored = self._meli_stored_moves_stamps(self.ids)
        for var in self:
            # Productos cuyo movimiento nos interesa: el propio + los componentes
            # de sus BoM (un kit no tiene movimientos propios: su stock sale de
            # los componentes, ver meli_oerp_stock._meli_available_quantity).
            related_ids = {var.id}

            # Check KIT/BOM components for their moves
            if "mrp.bom" in self.env:
                # Single search with OR condition (optimized from two separate searches)
                bom_ids = self.env['mrp.bom'].search([
                    '|',
                    ('product_id', '=', var.id),
                    ('product_tmpl_id', '=', var.product_tmpl_id.id)
                ])

                for bom_id in bom_ids:
                    if not bom_id.bom_line_ids:
                        continue
                    # Collect component moves
                    for bm_line_id in bom_id.bom_line_ids:
                        if bm_line_id.product_id:
                            related_ids.add(bm_line_id.product_id.id)

            stamps = self._meli_move_stamps_by_product(related_ids)
            var._meli_write_moves_stamp(max(stamps.values()) if stamps else False,
                                        current=_stored.get(var.id))

    # Threshold for switching to SQL-only mode (skip ORM for large batches)
    MELI_LARGE_BATCH_THRESHOLD = 100
    # Chunk size for processing large batches
    MELI_CHUNK_SIZE = 500

    #@api.depends('stock_move_ids')
    def process_meli_stock_moves_update( self ):
        """
        Manually update meli_stock_moves_update field. Call this from cron or explicit actions.

        OPTIMIZED for scale: handles from 1 to 10,000+ products efficiently.

        Strategy by scale:
        - Single product: Use simple _meli_stock_moves_update()
        - Small batches (<100): Use ORM with batch BOM/move queries
        - Large batches (>=100): Use SQL-only for speed, let cron handle the rest
        """
        import time
        t_start = time.time()

        if not self:
            return

        product_count = len(self)

        # For single product, use simple method
        if product_count == 1:
            self._meli_stock_moves_update()
            return

        _logger.info("MELI_BENCHMARK process_meli_stock_moves_update START: %d products", product_count)

        # Choose strategy based on batch size
        if product_count < self.MELI_LARGE_BATCH_THRESHOLD:
            # Small/medium batch: use ORM with batch queries
            self._process_stock_update_orm_batch()
        else:
            # Large batch: use SQL-only for speed
            self._process_stock_update_sql_only()

        t_total = time.time() - t_start
        _logger.info(
            "MELI_BENCHMARK process_meli_stock_moves_update END: %d products in %.3fs (%.1f products/sec)",
            product_count, t_total, product_count / t_total if t_total > 0 else 0
        )

    def _process_stock_update_orm_batch(self):
        """
        ORM-based batch update for small/medium batches (<100 products).
        Pre-fetches BOMs and moves to minimize DB operations.
        """
        import time
        t_start = time.time()

        # BATCH OPTIMIZATION for multiple products (e.g., 400 kits scenario)
        if "mrp.bom" not in self.env:
            # No MRP module, just update each product's direct moves
            for var in self:
                var._meli_stock_moves_update()
            return

        # Step 1: Pre-fetch ALL BOMs for all products in one query
        t1 = time.time()
        all_boms = self.env['mrp.bom'].search([
            '|',
            ('product_id', 'in', self.ids),
            ('product_tmpl_id', 'in', self.mapped('product_tmpl_id').ids)
        ])
        t1_end = time.time()

        # Step 2: Build mapping of product -> BOMs
        product_boms = {}
        tmpl_boms = {}
        for bom in all_boms:
            if bom.product_id:
                product_boms.setdefault(bom.product_id.id, []).append(bom)
            elif bom.product_tmpl_id:
                tmpl_boms.setdefault(bom.product_tmpl_id.id, []).append(bom)

        # Step 3: Collect ALL component product IDs across all BOMs
        component_ids = set()
        for bom in all_boms:
            for line in bom.bom_line_ids:
                if line.product_id:
                    component_ids.add(line.product_id.id)

        # Step 4: Pre-fetch ALL stock moves for all components in one query
        t2 = time.time()
        # 26.87 (F1c): mismo sello que _meli_stock_moves_update
        # (GREATEST(date si done, write_date, create_date)), no MAX(create_date).
        component_latest_moves = self._meli_move_stamps_by_product(component_ids)

        # Step 5: Pre-fetch latest moves for direct products
        product_latest_moves = self._meli_move_stamps_by_product(self.ids)
        t2_end = time.time()

        # Step 6: Calculate meli_stock_moves_update for each product
        t3 = time.time()
        _stored = self._meli_stored_moves_stamps(self.ids)
        for var in self:
            move_dates = []

            # Direct product moves
            if var.id in product_latest_moves:
                move_dates.append(product_latest_moves[var.id])

            # BOM component moves
            boms = product_boms.get(var.id, []) + tmpl_boms.get(var.product_tmpl_id.id, [])
            for bom in boms:
                for line in bom.bom_line_ids:
                    if line.product_id and line.product_id.id in component_latest_moves:
                        move_dates.append(component_latest_moves[line.product_id.id])

            # 26.87 (F1b): monotono — nunca retroceder.
            var._meli_write_moves_stamp(max(move_dates) if move_dates else False,
                                        current=_stored.get(var.id))
        t3_end = time.time()

        _logger.info(
            "MELI_BENCHMARK _process_stock_update_orm_batch: products=%d, boms=%d, components=%d, "
            "fetch_boms=%.3fs, fetch_moves=%.3fs, update_products=%.3fs",
            len(self), len(all_boms), len(component_ids),
            t1_end - t1, t2_end - t2, t3_end - t3
        )

    def _process_stock_update_sql_only(self):
        """
        SQL-only update for large batches (100+ products).
        MUCH faster but uses NOW() instead of calculating actual MAX(move dates).

        Strategy:
        1. Update product.meli_stock_moves_update to NOW() via SQL
        2. Let the cron job handle the actual sync

        For 10,000 products, this runs in ~0.2s instead of 60+ seconds.
        """
        import time
        t_start = time.time()

        product_ids = self.ids
        product_count = len(product_ids)

        # Process in chunks to avoid issues with very large IN clauses
        chunk_size = self.MELI_CHUNK_SIZE

        for i in range(0, product_count, chunk_size):
            chunk_ids = product_ids[i:i + chunk_size]
            chunk_num = (i // chunk_size) + 1
            total_chunks = (product_count + chunk_size - 1) // chunk_size

            t_chunk = time.time()

            # SQL UPDATE for products - set meli_stock_moves_update to NOW()
            # 26.87 (F1b): GREATEST(actual, NOW()) — el campo es monotono.
            # NOW() ya es lo mas nuevo posible, pero dejarlo explicito evita que
            # un reloj corrido o un valor futuro escrito por otra via retrocedan.
            self.env.cr.execute("""
                UPDATE product_product
                SET meli_stock_moves_update = GREATEST(
                        meli_stock_moves_update, NOW() AT TIME ZONE 'UTC')
                WHERE id IN %s
            """, (tuple(chunk_ids),))

            t_chunk_end = time.time()
            _logger.info(
                "MELI_BENCHMARK _process_stock_update_sql_only chunk %d/%d: "
                "products=%d, time=%.3fs",
                chunk_num, total_chunks, len(chunk_ids), t_chunk_end - t_chunk
            )

        # Invalidate ORM cache
        self.env['product.product'].invalidate_model(['meli_stock_moves_update'])

        t_total = time.time() - t_start
        _logger.info(
            "MELI_BENCHMARK _process_stock_update_sql_only COMPLETE: "
            "products=%d, total_time=%.3fs, rate=%.0f products/sec",
            product_count, t_total, product_count / t_total if t_total > 0 else 0
        )


    meli_stock_moves_update = fields.Datetime(compute=_meli_stock_moves_update,string="Stock Last Move",help="Ultimo movimiento de stock",store=True,index=True)

    meli_stock_error = fields.Char(string="Stock Error",index=True)
    meli_price_error = fields.Char(string="Price Error",index=True)
    meli_update_error = fields.Char(string="Update Error",index=True)

    meli_update_stock_blocked = fields.Boolean(string="Block Update stock",default=False)

    # 26.412 (un caso): STOCK RETENIDO EN ML. Lo marca la cancelación de una venta ML cuando
    # la config «Al cancelarse una venta en ML» = 'hold'. Mientras esté marcado,
    # _meli_available_quantity devuelve 0 ⇒ TODO camino de publicación de stock (botón, cron,
    # binding de cualquier cuenta, re-publicación) manda 0 a ML. Nunca pausa la publicación.
    # No se usa meli_update_stock_blocked: bloquear deja en ML lo que ML tenga (la unidad que
    # repuso al cancelar) y en meli_oerp_multiple 13.0 bloquea el binding de PLANTILLA entero.
    meli_stock_hold = fields.Boolean(string="Stock retenido en ML", default=False, index=True, copy=False,
        help="Se publica 0 en Mercado Libre para esta variante hasta apretar 'Habilitar stock en ML'. "
             "Lo marca Odoo cuando ML cancela una venta y la configuración 'Al cancelarse una venta en ML' "
             "está en 'Dejar la variante en 0 hasta habilitarla'.")
    meli_stock_hold_date = fields.Datetime(string="Stock retenido desde", copy=False, readonly=True)
    meli_stock_hold_note = fields.Char(string="Motivo de la retención", copy=False, readonly=True)

    def _meli_stock_hold_active(self):
        return bool(len(self) == 1 and self.meli_stock_hold)

    def _meli_stock_hold_set(self, note=None):
        """Marca 'Stock retenido en ML'. Sólo escribe en la base (sin red): lo llama la cancelación
        de la venta DENTRO de su transacción; la publicación del 0 sale después del commit."""
        now = fields.Datetime.now()
        for product in self.filtered(lambda p: not p.meli_stock_hold):
            product.write({'meli_stock_hold': True, 'meli_stock_hold_date': now,
                           'meli_stock_hold_note': (note or '')[:250]})
            try:
                product.message_post(body="Stock retenido en Mercado Libre: se publica 0 hasta apretar "
                                          "'Habilitar stock en ML'. Motivo: %s" % (note or '-'))
            except Exception as e:
                _logger.warning("meli_stock_hold: no se pudo dejar la nota en %s: %s", product.display_name, e)

    def action_meli_stock_hold_release(self):
        """«Habilitar stock en ML»: saca la retención y publica YA el stock de Odoo (clic del usuario,
        transacción corta, igual que 'Publicar Stock'). Si ML falla, lo publica el cron."""
        held = self.filtered('meli_stock_hold')
        if not held:
            return True
        held.write({'meli_stock_hold': False, 'meli_stock_hold_date': False, 'meli_stock_hold_note': False})
        for product in held:
            try:
                product.message_post(body="Stock en Mercado Libre habilitado por %s: se vuelve a publicar "
                                          "el stock de Odoo." % self.env.user.name)
            except Exception:
                pass
            try:
                with self.env.cr.savepoint():
                    product.product_post_stock()
            except Exception as e:
                _logger.error("meli_stock_hold release: no se pudo publicar el stock de %s: %s",
                              product.display_name, e)
        return True
    meli_mercadolibre_banner = fields.Many2one("mercadolibre.banner",string="Plantilla Descriptiva")



    # Original UNIQUE constraint was relaxed to a no-op CHECK(1=1) to allow duplicates
    _unique_variant_meli_id_variation = versions.Constraint('CHECK(1=1)', message='Meli Id, Meli Id Variation duplication possible!')



class PricelistItem(models.Model):

    _inherit = "product.pricelist.item"

    @api.onchange('applied_on', 'product_id', 'product_tmpl_id', 'min_quantity','price')
    def _meli_onchange_pricelist_item(self):
        #set meli_price_update to False
        for pli in self:
            if pli.product_tmpl_id:
                pli.product_tmpl_id.meli_price_update = False
                for var in pli.product_tmpl_id.product_variant_ids:
                    var.meli_price_update = False

            if pli.product_id:
                pli.product_id.meli_price_update = False
                pli.product_id.product_tmpl_id.meli_price_update = False
                #for bind in pli.product_id.mercadolibre_bindings:
                #    bind.meli_price_update = False


class product_supplierinfo_debug(models.Model):
    _inherit = "product.supplierinfo"

    def unlink(self):
        for si in self:
            _logger.info(
                "SUPPLIERINFO UNLINK id=%s | partner=%s | tmpl=%s | variant=%s (%s) | price=%s",
                si.id,
                si.partner_id.name if si.partner_id else 'NONE',
                si.product_tmpl_id.id if si.product_tmpl_id else 'NONE',
                si.product_id.id if si.product_id else 'NONE',
                si.product_id.default_code if si.product_id else 'N/A',
                si.price,
            )
        return super().unlink()
