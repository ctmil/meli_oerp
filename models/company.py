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
from odoo.tools.translate import _
from markupsafe import Markup
import logging
_logger = logging.getLogger(__name__)

import pdb
import threading

from .meli_oerp_config import *
from .warning import warning
from . import versions
from .versions import *

import requests
import time


_MELI_LOCAL_HOSTS = ('localhost', '127.0.0.1', '::1', '[::1]')


def _meli_https_url(url):
    """[26.392] http://<host no local>... => https://<host>... (ML rechaza Redirect URI sin https)."""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url or '')
    except ValueError:
        return url
    host = (parts.hostname or '').lower()
    if parts.scheme == 'http' and host and host not in _MELI_LOCAL_HOSTS:
        netloc = parts.netloc
        if parts.port == 80:
            netloc = netloc.rsplit(':', 1)[0]
        return 'https://' + netloc + url[len(parts.scheme + '://' + parts.netloc):]
    return url


class res_company(models.Model):
    _name = "res.company"
    _inherit = "res.company"

    def meli_get_object( self ):
        return True

    def get_ML_AUTH_URL(self,meli=False):

        AUTH_URL = "https://auth.mercadolibre.com.ar"

        ML_AUTH_URL = {
            "MLA": { "name": "Argentina", "AUTH_URL": "https://auth.mercadolibre.com.ar" },
            "MLM": { "name": "México", "AUTH_URL": "https://auth.mercadolibre.com.mx" },
            "MCO": { "name": "Colombia", "AUTH_URL": "https://auth.mercadolibre.com.co" },
            "MPE": { "name": "Perú", "AUTH_URL": "https://auth.mercadolibre.com.pe" },
            "MBO": { "name": "Bolivia", "AUTH_URL": "https://auth.mercadolibre.com.bo" },
            "MLB": { "name": "Brasil", "AUTH_URL": "https://auth.mercadolivre.com.br" },
            "MLC": { "name": "Chile", "AUTH_URL": "https://auth.mercadolibre.cl" },
            "MCR": { "name": "Costa Rica", "AUTH_URL": "https://auth.mercadolibre.com.cr" },
            "MLV": { "name": "Venezuela", "AUTH_URL": "https://auth.mercadolibre.com.ve" },
            "MRD": { "name": "Dominicana", "AUTH_URL": "https://auth.mercadolibre.com.do" },
            "MPA": { "name": "Panamá", "AUTH_URL": "https://auth.mercadolibre.com.pa" },
            "MPY": { "name": "Paraguay", "AUTH_URL": "https://auth.mercadolibre.com.py" },
            "MEC": { "name": "Ecuador", "AUTH_URL": "https://auth.mercadolibre.com.ec" },
            "MLU": { "name": "Uruguay", "AUTH_URL": "https://auth.mercadolibre.com.uy" },
        }
        MLsite = self._get_ML_sites(meli=meli)
        if MLsite in ML_AUTH_URL:
            AUTH_URL =  ML_AUTH_URL[MLsite]["AUTH_URL"] or AUTH_URL

        return AUTH_URL+"/authorization"

    # [caso de un cliente] Dominio de MercadoLibre por SITIO, sin llamar a la API.
    # get_ML_LINK_URL() consulta /sites en cada llamada: no sirve para un campo computado
    # que se evalua sobre miles de filas. Aca: site_id explicito (ej. el que trae el reclamo)
    # o, si no hay, el pais de la compania.
    MELI_SITE_DOMAINS = {
        "MLA": "mercadolibre.com.ar", "MLM": "mercadolibre.com.mx", "MCO": "mercadolibre.com.co",
        "MPE": "mercadolibre.com.pe", "MLC": "mercadolibre.cl", "MLU": "mercadolibre.com.uy",
        "MLB": "mercadolivre.com.br", "MEC": "mercadolibre.com.ec", "MBO": "mercadolibre.com.bo",
        "MCR": "mercadolibre.co.cr", "MLV": "mercadolibre.com.ve", "MRD": "mercadolibre.com.do",
        "MPA": "mercadolibre.com.pa", "MPY": "mercadolibre.com.py",
    }
    MELI_COUNTRY_SITE = {
        "AR": "MLA", "MX": "MLM", "CO": "MCO", "PE": "MPE", "CL": "MLC", "UY": "MLU", "BR": "MLB",
        "EC": "MEC", "BO": "MBO", "CR": "MCR", "VE": "MLV", "DO": "MRD", "PA": "MPA", "PY": "MPY",
    }

    def _meli_site_domain(self, site_id=False):
        company = self[:1] or self.env.company
        code = (company.country_id.code or "").upper()
        site = site_id or self.MELI_COUNTRY_SITE.get(code) or "MLA"
        return self.MELI_SITE_DOMAINS.get(site, "mercadolibre.com.ar")

    def get_ML_LINK_URL(self,meli=False):

        LINK_URL = "https://www.mercadolibre.com.ar"

        ML_URL = {
            "MLA": { "name": "Argentina", "LINK_URL": "https://www.mercadolibre.com.ar" },
            "MLM": { "name": "México", "LINK_URL": "https://www.mercadolibre.com.mx" },
            "MCO": { "name": "Colombia", "LINK_URL": "https://www.mercadolibre.com.co" },
            "MPE": { "name": "Perú", "LINK_URL": "https://www.mercadolibre.com.pe" },
            "MBO": { "name": "Bolivia", "LINK_URL": "https://www.mercadolibre.com.bo" },
            "MLB": { "name": "Brasil", "LINK_URL": "https://www.mercadolivre.com.br" },
            "MLC": { "name": "Chile", "LINK_URL": "https://www.mercadolibre.cl" },
            "MCR": { "name": "Costa Rica", "LINK_URL": "https://www.mercadolibre.com.cr" },
            "MLV": { "name": "Venezuela", "LINK_URL": "https://www.mercadolibre.com.ve" },
            "MRD": { "name": "Dominicana", "LINK_URL": "https://www.mercadolibre.com.do" },
            "MPA": { "name": "Panamá", "LINK_URL": "https://www.mercadolibre.com.pa" },
            "MPY": { "name": "Paraguay", "LINK_URL": "https://www.mercadolibre.com.py" },
            "MEC": { "name": "Ecuador", "LINK_URL": "https://www.mercadolibre.com.ec" },
            "MLU": { "name": "Uruguay", "LINK_URL": "https://www.mercadolibre.com.uy" },
        }
        MLsite = self._get_ML_sites(meli=meli)
        if MLsite in ML_URL:
            LINK_URL =  ML_URL[MLsite]["LINK_URL"] or LINK_URL

        return LINK_URL+"/"

    def _get_ML_currencies(self):
        #https://api.mercadolibre.com/currencies
        company = self.env.user.company_id
        meli = self.env['meli.util'].get_new_instance(company)
        ML_currencies = [ ("ARS","Peso Argentino (ARS)"),
                            ("MXN","Peso Mexicano (MXN)"),
                            ("COP","Peso Colombiano (COP)"),
                            ("PEN","Sol Peruano (PEN)"),
                            ("BOB","Boliviano (BOB)"),
                            ("BRL","Real (BRL)"),
                            ("CLP","Peso Chileno (CLP)"),
                            ("CRC","Colon Costarricense (CRC)"),
                            ("UYU","Peso Uruguayo (UYU)"),
                            ("VES","Peso Venezolano (VES)"),
                            ("PAB","Balboa Panameño (PAB)"),
                            ("USD","Dolar Estadounidense (USD)")]
        # C-1: decia `ML.append` (NameError si corria). Sin llamadores en el suite: se deja coherente con
        # _get_ML_sites (sin token no se consulta ML) y sólo se reemplaza la lista si ML devolvio una lista.
        if (meli and meli.access_token and meli.access_token != "PASIVA"):
            response = meli.get("/currencies")
            currencies = response and response.json()
            if (currencies and isinstance(currencies, list)):
                ML_currencies = []
                for k in currencies:
                    ML_currencies.append(( k["id"], k["description"] ))

        return ML_currencies


    def _get_ML_sites(self,meli=False):
        # to check api.mercadolibre.com/sites  > MLA
        company = self.env.user.company_id

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)

        country = company and company.country_id
        country_code = country and country.code

        ML_sites = {
            "ARS": { "name": "Argentina", "id": "MLA", "default_currency_id": "ARS" },
            "MXN": { "name": "México", "id": "MLM", "default_currency_id": "MXN" },
            "COP": { "name": "Colombia", "id": "MCO", "default_currency_id": "COP" },
            "PEN": { "name": "Perú", "id": "MPE", "default_currency_id": "PEN" },
            "BOB": { "name": "Bolivia", "id": "MBO", "default_currency_id": "BOB" },
            "BRL": { "name": "Brasil", "id": "MLB", "default_currency_id": "BRL" },
            "CLP": { "name": "Chile", "id": "MLC", "default_currency_id": "CLP" },
            "CRC": {"name": "Costa Rica", "id": "MCR", "default_currency_id": "CRC"},
            "UYU": { "name": "Uruguay", "id": "MLU", "default_currency_id": "UYU" },
            "VES":  { "name": "Venezuela", "id": "MLV", "default_currency_id": "VES" },
            "PAB": { "name": "Panamá", "id": "MPA", "default_currency_id": "PAB" },
            "USD": { "name": "Uruguay", "id": "MLU", "default_currency_id": "UYU" },
        }
        # Sin cuenta conectada (token vacio/PASIVA) ML responde 403 a /sites y dejaba un WARNING por cada
        # get_new_instance (12 por recorrido de UI). Sin token se usa el mapa local de arriba, que es lo
        # mismo que quedaba tras el 403. Con token: igual que antes.
        _atok = meli and meli.access_token
        response = _atok and _atok != "PASIVA" and meli.get("/sites",{ "access_token": str(_atok) } )
        if (response):
            sites = response.json()
            #_logger.info(sites)
            for site in sites:
                #_logger.info("site:")
                #_logger.info(site)
                _key_ = type(site)==dict and "default_currency_id" in site and site["default_currency_id"]
                if (_key_ and _key_!="USD"):
                    ML_sites[_key_] = site

        currency = self.mercadolibre_currency

        #_logger.info(ML_sites)

        if (country_code and country_code=="UY"):
            return ML_sites["UYU"]["id"]

        if (country_code and country_code=="VE"):
            return ML_sites["VES"]["id"]

        if (country_code and country_code=="MX"):
            return ML_sites["MXN"]["id"]

        if (country_code and country_code=="CL"):
            return ML_sites["CLP"]["id"]

        if (country_code and country_code=="CO"):
            return ML_sites["COP"]["id"]

        if (currency and currency in ML_sites):
            return ML_sites[currency]["id"]

        # Brasil A (26.310): sin moneda ML configurada, el sitio sale del pais de la compania
        # (antes caia siempre en MLA: una empresa BR iniciaba sesion y armaba links en Argentina).
        if country_code and country_code.upper() in self.MELI_COUNTRY_SITE:
            return self.MELI_COUNTRY_SITE[country_code.upper()]

        return "MLA"

    def get_meli_state( self ):
        if self.env['meli.util']._meli_is_neutralized():
            # Cron "Get Meli State" en DB neutralizada: no-op. No leer ni refrescar,
            # para no arriesgar la rotación del token de PRODUCCIÓN.
            self.env['meli.util']._meli_log_neutralized_skip()
            # Es tambien el compute de mercadolibre_state: un compute que sale sin
            # asignar rompe la edicion de la empresa (auditoría de seguridad, un caso).
            for company in self:
                company.mercadolibre_state = True
            return
        # recoger el estado y devolver True o False (meli)
        #False if logged ok
        #True if need login
        #_logger.info('company get_meli_state() ')
        for company in self:
            company.mercadolibre_state = True
            #_logger.info('company get_meli_state() '+str(company and company.name))
            meli = self.env['meli.util'].get_new_instance(company)
            if meli:
                company.mercadolibre_state = meli.needlogin_state


    def cron_meli_process( self ):

        #_logger.info('company cron_meli_process() '+str(self))

        company = self.env.user.company_id

        apistate = self.env['meli.util'].get_new_instance(company)
        if apistate.needlogin_state:
            return True

        #_logger.info(str(company.name))

        self.cron_meli_process_get_products( meli=apistate )

        self.cron_meli_process_post_products( meli=apistate )

        self.cron_meli_process_post_stock( meli=apistate )

        self.cron_meli_process_post_price( meli=apistate )



    def cron_meli_process_post_stock( self, meli=None ):

        company = self.env.user.company_id

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.needlogin_state:
                return True

        if (company.mercadolibre_cron_post_update_stock):
            #_logger.info("company.mercadolibre_cron_post_update_stock")
            self.meli_update_remote_stock(meli=meli)


    def cron_meli_process_post_stock_rt( self, meli=None ):

        company = self.env.user.company_id

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.needlogin_state:
                return True

        if (company.mercadolibre_cron_post_update_stock):
            #_logger.info("company.mercadolibre_cron_post_update_stock")
            self.meli_update_remote_stock_rt(meli=meli)

    def cron_meli_process_post_price( self, meli=None ):

        company = self.env.user.company_id

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.needlogin_state:
                return True

        if (company.mercadolibre_cron_post_update_price):
            #_logger.info("company.mercadolibre_cron_post_update_price")
            self.meli_update_remote_price(meli=meli)

    def cron_meli_process_post_products( self, meli=None ):

        company = self.env.user.company_id

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.needlogin_state:
                return True

        if (company.mercadolibre_cron_post_update_products or company.mercadolibre_cron_post_new_products):
            #_logger.info("company.mercadolibre_cron_post_update_products")
            self.meli_update_remote_products(post_new=company.mercadolibre_cron_post_new_products)

    def cron_meli_process_get_products( self, meli=None ):

        company = self.env.user.company_id

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.needlogin_state:
                return True

        if (company.mercadolibre_cron_get_update_products):
            #_logger.info("company.mercadolibre_cron_get_update_products")
            self.meli_update_local_products()

        if (company.mercadolibre_cron_get_new_products):
            #_logger.info("company.mercadolibre_cron_get_new_products")
            self.product_meli_get_products()

    def cron_meli_orders(self):
        #_logger.info('company cron_meli_orders() ')

        company = self.env.user.company_id

        apistate = self.env['meli.util'].get_new_instance(company)
        if apistate.needlogin_state:
            return True

        if (company.mercadolibre_cron_get_orders):
            #_logger.info("company.mercadolibre_cron_get_orders")
            self.meli_query_orders()
            # 26.389 (caso-K77): ordenes que quedaron sin items -- unas pocas por corrida, con tope.
            try:
                self.env['mercadolibre.orders']._meli_retry_orders_without_items(meli=apistate, config=company)
            except Exception as e:
                _logger.error("cron_meli_orders: reintento de ordenes sin items fallo: %s", e, exc_info=True)

    def cron_meli_questions(self):
        #_logger.info('company cron_meli_questions() ')

        company = self.env.user.company_id

        apistate = self.env['meli.util'].get_new_instance(company)
        if apistate.needlogin_state:
            return True

        if (company.mercadolibre_cron_get_questions):
            #_logger.info("company.mercadolibre_cron_get_questions")
            self.meli_query_get_questions()

    def cron_meli_orders_status(self):
        #_logger.info('company cron_meli_orders_status() ')

        company = self.env.user.company_id

        apistate = self.env['meli.util'].get_new_instance(company)
        if apistate.needlogin_state:
            return True

        if (company.mercadolibre_cron_get_orders_status):
            #_logger.info("company.mercadolibre_cron_get_orders_status")
            self.env['mercadolibre.orders'].orders_resync_status(meli=apistate, config=company)

    mercadolibre_client_id = fields.Char(string='App Id', help='Client ID para ingresar a MercadoLibre',size=128)
    mercadolibre_secret_key = fields.Char(string='Secret Key', help='Secret Key para ingresar a MercadoLibre',size=128)
    mercadolibre_redirect_uri = fields.Char( string='Redirect Uri', help='Redirect uri (https://yourserver.yourdomain.com/meli_login)',size=1024)
    mercadolibre_access_token = fields.Char( string='Access Token', help='Access Token', size=256)
    mercadolibre_refresh_token = fields.Char( string='Refresh Token', help='Refresh Token', size=256)
    mercadolibre_code = fields.Char( string='Code', help='Code', size=256)
    mercadolibre_seller_id = fields.Char( string='Vendedor Id', size=256,
        help='Id numérico del usuario vendedor en Mercado Libre. Se completa solo al iniciar sesión si está vacío.')
    # [26.385] Redirect Uri sugerida (no almacenada): la que hay que registrar en la aplicación del DevCenter de ML.
    mercadolibre_redirect_uri_suggested = fields.Char( string='Redirect Uri sugerida',
        compute='_compute_mercadolibre_redirect_uri_suggested',
        help='Registre esta URL como Redirect URI en su aplicación de Mercado Libre (DevCenter). '
             'Si la Redirect Uri está vacía, se usa ésta al iniciar sesión. '
             'Mercado Libre exige https: si la URL base de Odoo es http, se sugiere la misma dirección con https '
             '(el sitio tiene que responder por https).')

    def _compute_mercadolibre_redirect_uri_suggested(self):
        for comp in self:
            comp.mercadolibre_redirect_uri_suggested = comp._meli_suggested_redirect_uri()

    def _meli_suggested_redirect_uri(self):
        """[26.385] <url base de la compañía>/meli_login (la ruta del controller de login de meli_oerp).
        [26.392] Mercado Libre sólo acepta Redirect URI con https: si la url base es http y el host no es
        local (localhost / 127.0.0.1 / ::1), se sugiere https. No toca web.base.url."""
        self.ensure_one()
        base_url = (self.get_base_url() or '').rstrip('/')
        if not base_url:
            return ''
        return _meli_https_url(base_url) + '/meli_login'

    def _meli_store_login(self, resp, code, meli):
        """[26.385] Guarda el resultado del OAuth de /meli_login.
        Completa el Vendedor Id con el user_id que devuelve ML (o el sufijo del token) SÓLO si está vacío:
        sin él get_new_instance queda en 'necesita login' aunque el login haya salido bien. Nunca lo pisa."""
        self.ensure_one()
        vals = { 'mercadolibre_access_token': meli.access_token,
                 'mercadolibre_refresh_token': meli.refresh_token,
                 'mercadolibre_code': code,
                 'mercadolibre_cron_refresh': True }
        user_id = isinstance(resp, dict) and resp.get('user_id')
        if not user_id and meli.access_token:
            tail = str(meli.access_token).rsplit('-', 1)[-1]
            user_id = tail if tail.isdigit() else False
        if user_id:
            if not self.mercadolibre_seller_id:
                vals['mercadolibre_seller_id'] = str(user_id)
            elif str(self.mercadolibre_seller_id) != str(user_id):
                _logger.warning("meli_login: el usuario ML que inició sesión (%s) no es el Vendedor Id de %s (%s); no se pisa.",
                                user_id, self.name, self.mercadolibre_seller_id)
        self.write(vals)
        return vals
    mercadolibre_user_product_seller = fields.Boolean( string='User Product Seller',index=True)
    mercadolibre_multiwarehouse = fields.Boolean( string='Multi Warehouse Seller', index=True,
        help='Seller uses multiple warehouses in MercadoLibre. Stock updates require warehouse-specific API.')
    mercadolibre_state = fields.Boolean( compute=get_meli_state, string='Desconectado', help="Se requiere Iniciar Sesión con MLA", store=False )
    mercadolibre_category_import = fields.Char( string='Category to import', help='Category Code to Import, check Recursive Import to import the full tree', size=256)
    mercadolibre_recursive_import = fields.Boolean( string='Recursive import', help='Import all the category tree from Category Code')

    #mercadolibre_sending_message_to_customer = fields.Boolean(string='Activate sending message to customer')

    # [un caso fase 3] URL de la API: ÚNICO campo validado. Reemplaza a mercadolibre_http_proxy (compañía)
    # y a http_proxy (cuenta, meli_oerp_multiple), que quedan como alias sin almacenar.
    meli_api_url = fields.Char(
        string='URL de la API de Mercado Libre',
        default='https://api.mercadolibre.com',
        size=512,
        help='Dirección por la que se llama a la API de Mercado Libre. Lo normal es la oficial '
             '(https://api.mercadolibre.com). Sólo se cambia para usar un reverse proxy de rescate cuando '
             'la IP del servidor está bloqueada por ML.\n'
             'Si la dirección no es la oficial, cada uso queda registrado (MercadoLibre > Registro de uso '
             'de la URL de la API) y, con el Nivel de seguridad Alto, se ignora y se usa la oficial.',
    )
    mercadolibre_http_proxy = fields.Char(
        string='Host API ML (rescate) [obsoleto]',
        compute='_compute_mercadolibre_http_proxy', inverse='_inverse_mercadolibre_http_proxy',
        help='Obsoleto: alias de "URL de la API de Mercado Libre" (vacío = la oficial).',
    )

    @api.depends('meli_api_url')
    def _compute_mercadolibre_http_proxy(self):
        from .meli_util import API_HOST_DEFAULT
        for company in self:
            url = company.meli_api_url
            company.mercadolibre_http_proxy = url if (url and url.rstrip('/') != API_HOST_DEFAULT) else False

    def _inverse_mercadolibre_http_proxy(self):
        from .meli_util import API_HOST_DEFAULT
        for company in self:
            company.meli_api_url = company.mercadolibre_http_proxy or API_HOST_DEFAULT

    @api.constrains('meli_api_url')
    def _check_meli_api_url(self):
        from odoo.exceptions import ValidationError
        from .meli_util import meli_normalize_api_url
        for company in self:
            try:
                meli_normalize_api_url(company.meli_api_url)
            except ValueError as e:
                raise ValidationError(_("URL de la API de Mercado Libre inválida: %s") % e)

    def _meli_api_url_vals(self, vals):
        """Normaliza meli_api_url en vals (sin "/" final; vacío = la oficial)."""
        from odoo.exceptions import ValidationError
        from .meli_util import meli_normalize_api_url
        if 'meli_api_url' in vals:
            try:
                vals['meli_api_url'] = meli_normalize_api_url(vals['meli_api_url'])
            except ValueError as e:
                raise ValidationError(_("URL de la API de Mercado Libre inválida: %s") % e)
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._meli_api_url_vals(vals)
        return super().create(vals_list)

    def write(self, vals):
        if vals.get('mercadolibre_access_token') and 'meli_disconnected_since' not in vals:
            # hay sesión nueva: el cartel de desconectado se va en el momento
            vals = dict(vals, meli_disconnected_since=False, meli_disconnected_notified=False)
        if 'meli_api_url' not in vals:
            return super().write(vals)
        from .meli_util import meli_proxy_audit, _meli_url_parts
        self._meli_api_url_vals(vals)
        before = {c.id: c.meli_api_url for c in self}
        res = super().write(vals)
        for company in self:
            if before.get(company.id) != company.meli_api_url:
                old_host = _meli_url_parts(before.get(company.id) or '')[0]
                new_host, new_path = _meli_url_parts(company.meli_api_url)
                _logger.warning("meli: URL de la API de la compañía %s: %s -> %s (usuario %s)",
                                company.id, before.get(company.id), company.meli_api_url, self.env.user.login)
                meli_proxy_audit(self.env, 'config', company=company, host=new_host, path=new_path,
                                 note="cambio de URL de la API: %s -> %s" % (old_host or '-', new_host or '-'))
        return res

    mercadolibre_cron_refresh = fields.Boolean(string='Keep alive',help='Cron Automatic Token Refresh for keeping ML connection alive.')

    # Politica de facturacion de los productos que CREA el conector.
    # Hasta ahora el conector no definia este campo, asi que el producto nacia con el
    # default del sistema (Ajustes > Ventas > Facturacion). Si ese default no es el que
    # el cliente quiere, TODOS los productos que crea el conector nacen mal y no habia
    # forma de decidirlo desde la configuracion del conector.
    # Vacio = comportamiento de siempre (no se toca el campo, manda el default de Odoo).
    mercadolibre_product_invoice_policy = fields.Selection(
        [('order', 'Cantidad pedida'), ('delivery', 'Cantidad entregada')],
        string='Politica de facturacion de productos nuevos',
        help='Politica de facturacion con la que nacen los productos que crea el '
             'conector de MercadoLibre. Vacio = usar el valor por defecto de Odoo.')

    def meli_product_invoice_policy_fields(self):
        """Campos extra de invoice_policy para el create() de productos del conector.

        Devuelve {} cuando no hay politica elegida, para que prod_fields quede
        EXACTAMENTE igual que antes (cero regresion en instalaciones existentes).
        """
        self.ensure_one()
        policy = self.mercadolibre_product_invoice_policy
        return {'invoice_policy': policy} if policy else {}

    meli_disconnect_email = fields.Char(string="Avisar desconexión a", copy=False,
        help="Correo al que avisar cuando MercadoLibre lleve una hora desconectado. "
             "Se avisa una vez por desconexión. Para varios destinatarios, separarlos con comas.")
    meli_disconnected_since = fields.Datetime(string="Desconectada de MercadoLibre desde", readonly=True, copy=False)
    meli_disconnected_notified = fields.Boolean(string="Desconexión avisada por correo", readonly=True, copy=False)
    mercadolibre_cron_mail = fields.Many2one(
        comodel_name="mail.template",
        string="Error E-mail Template",
        help="Select the email template that will be sent when "
        "cron refresh fails.")
    mercadolibre_cron_get_orders = fields.Boolean(string="Importar pedidos",help='Cron Get Orders / Pedidos de venta')
    mercadolibre_cron_get_orders_shipment = fields.Boolean(string='Importar envíos',help='Cron Get Orders Shipment')
    mercadolibre_cron_get_orders_shipment_client = fields.Boolean(string='Importar clientes',help='Cron Get Orders Shipment Client')
    mercadolibre_cron_get_orders_client_set_company = fields.Boolean(string='Asociar Empresa',help='Asociar el cliente siempre a la empresa de la cuenta',default=True)
    mercadolibre_cron_get_orders_status = fields.Boolean(string='Re-sincronizar estado de pedidos',help='Cron dedicado: re-consulta por ID a MercadoLibre los pedidos abiertos recientes y refleja cancelaciones/cambios de estado que la ventana date_desc del cron de importacion no alcanza.',default=True)
    mercadolibre_cron_orders_status_days = fields.Integer(string='Dias re-sync de estado',help='Ventana en dias hacia atras (por fecha de creacion) de pedidos abiertos a re-consultar en el cron de re-sync de estado.',default=7)
    mercadolibre_cron_orders_status_limit = fields.Integer(string='Max pedidos por ciclo (re-sync estado)',help='Tope de pedidos a re-consultar por ciclo del cron de re-sync de estado, para acotar el uso de API (rate-limit).',default=100)
    mercadolibre_cron_get_questions = fields.Boolean(string='Importar preguntas',help='Cron Get Questions')
    mercadolibre_cron_get_update_products = fields.Boolean(string='Actualizar productos en Odoo',help='Cron Update Products already imported')
    mercadolibre_cron_post_update_products = fields.Boolean(
        string='Actualizar productos en ML',
        help="Actualiza en Mercado Libre la FICHA de las publicaciones que YA existen: titulo, descripcion, atributos e imagenes. Solo toma los productos que tengan tildado 'Publicacion Meli'. NO crea publicaciones nuevas y NO toca el precio ni el stock, que tienen su propia casilla. NO ACTIVAR sin consultar con Moldeo Interactive: reescribe fichas ya publicadas y no hay vuelta atras automatica.")
    mercadolibre_cron_post_update_stock = fields.Boolean(
        string='Publicar Stock',
        help="Mantiene al dia la cantidad disponible en las publicaciones que ya existen. No modifica la ficha del producto ni crea publicaciones nuevas.")
    mercadolibre_stock_diag_reactivate = fields.Selection(
        [('all', 'Todas (comportamiento anterior)'),
         ('out_of_stock', 'Sólo las pausadas por falta de stock'),
         ('never', 'Nunca')],
        string='Diagnóstico: reactivar pausadas', default='all',
        help="Qué hace el diagnóstico de stock con una publicación PAUSADA en MercadoLibre que tiene stock en Odoo. "
             "'Todas' la reactiva siempre (también una pausa hecha a mano). "
             "'Sólo falta de stock' la reactiva sólo si ML la pausó por quedarse sin stock. 'Nunca' no la toca.")
    mercadolibre_cron_post_update_price = fields.Boolean(
        string='Publicar Precio',
        help="Mantiene al dia el precio en las publicaciones que ya existen, tomandolo de la lista de precios configurada. No modifica la ficha del producto ni crea publicaciones nuevas.")
    mercadolibre_create_website_categories = fields.Boolean(string='Crear categorías',help='Create Website eCommerce Categories from imported products ML categories')
    mercadolibre_pricelist = fields.Many2one( "product.pricelist", "Product Pricelist default", help="Select price list for ML product"
        "when published from Odoo to ML")
    mercadolibre_pricelist_usd = fields.Many2one( "product.pricelist", "Product Pricelist default USD", help="USD Select price list for ML product"
        "when published from Odoo to ML")

    mercadolibre_order_total_config = fields.Selection( [('manual','Manual'),
                                                        ('manual_conflict','Manual conflict'),
                                                        ('paid_amount','Paid Amount'),
                                                        ('total_amount','Total Amount')] , string="Total Config.", help='Order Total Config, stategy to calculate order/invoice total amount.' )

    mercadolibre_buying_mode = fields.Selection( [("buy_it_now","Compre ahora"),
                                                  ("classified","Clasificado")],
                                                  string='Método de compra predeterminado')
    mercadolibre_currency = fields.Selection([  ("ARS","Peso Argentino (ARS)"),
                                                ("MXN","Peso Mexicano (MXN)"),
                                                ("COP","Peso Colombiano (COP)"),
                                                ("PEN","Sol Peruano (PEN)"),
                                                ("BOB","Boliviano (BOB)"),
                                                ("BRL","Real (BRL)"),
                                                ("CLP","Peso Chileno (CLP)"),
                                                ("CRC","Colon Costarricense (CRC)"),
                                                ("VES","Bolivar Soberano (VES)"),
                                                ("PAB","Balboa Panameño (PAB)"),
                                                ("UYU","Peso Uruguayo (UYU)"),
                                                ("USD","Dolar Estadounidense (USD)")],
                                                string='Moneda predeterminada')
    mercadolibre_condition = fields.Selection([ ("new", "Nuevo"),
                                                ("used", "Usado"),
                                                ("not_specified","No especificado")],
                                                string='Condición',
                                                help='Condición del producto predeterminado')
    mercadolibre_warranty = fields.Char(string='Garantía', size=256, help='Garantía del producto predeterminado. Es obligatorio y debe ser un número seguido por una unidad temporal. Ej. 2 meses, 3 años.')
    mercadolibre_listing_type = fields.Selection([("free","Libre"),
                                                ("bronze","Bronce/Clásica-(UY)"),
                                                ("silver","Plata"),
                                                ("gold","Oro"),
                                                ("gold_premium","Gold Premium/Oro Premium"),
                                                ("gold_special","Gold Special/Clásica/Premium-(UY)"),
                                                ("gold_pro","Oro Pro")],
                                                string='Tipo de lista',
                                                help='Tipo de lista  predeterminada para todos los productos')
    mercadolibre_channel_mkt = fields.Many2many( "meli.channel.mkt", string="Channels", index=True )

    mercadolibre_attributes = fields.Boolean(string='Apply product attributes')
    mercadolibre_exclude_attributes = fields.Many2many('product.attribute.value',
        string='Valores excluidos', help='Seleccionar valores que serán excluidos para las publicaciones de variantes')
    mercadolibre_update_local_stock = fields.Boolean(string='Cron Get Products and take Stock from ML')
    mercadolibre_product_template_override_variant = fields.Boolean(string='Product template override Variant')
    mercadolibre_product_template_override_method = fields.Selection(string='Método para Sobreescribir',
                                                                    help='Método para Sobreescribir Titulo y Descripcion desde la información del Producto a la solapa de ML y sus variantes de ML',
                                                                    selection=[
                                                                        ('default','Predeterminado, sobreescribe descripcion solamente'),
                                                                        ('description','Sobreescribir descripcion solamente'),
                                                                        ('title','Sobreescribir título solamente'),
                                                                        ('title_and_description','Sobreescribir titulo y descripcion')
                                                                    ],
                                                                    default='default')
    mercadolibre_order_confirmation = fields.Selection([ ("manual", "Manual"),
                                                ("paid_confirm", "Pagado>Confirmado"),
                                                ("paid_delivered", "Pagado>Entregado")],
                                                default="manual",
                                                string='Acción al recibir un pedido',
                                                help='Acción al confirmar una orden o pedido de venta')
    mercadolibre_order_confirmation_full = fields.Selection([ ("manual", "Manual"),
                                                ("paid_confirm", "Pagado>Confirmado"),
                                                ("paid_delivered", "Pagado>Entregado")],
                                                default="manual",
                                                string='Acción al recibir un pedido (FULL)',
                                                help='Acción al confirmar una orden o pedido de venta')
    mercadolibre_product_attribute_creation = fields.Selection([ ("manual", "Manual"),
                                                ("full", "Sincronizado completo (uno a uno, sin importar si se usa o no)"),
                                                ("dynamic", "Dinámico (cuando se asocia un producto a una categoría (ML) con atributos (ML))") ],
                                                string='Create Product Attributes')
    #'mercadolibre_login': fields.selection( [ ("unknown", "Desconocida"), ("logged","Abierta"), ("not logged","Cerrada")],string='Estado de la sesión'), )
    mercadolibre_overwrite_template = fields.Boolean(string='Overwrite product template',help='Sobreescribir siempre Nombre y Descripción de la plantilla.')
    mercadolibre_overwrite_variant = fields.Boolean(string='Overwrite product variant',help='Sobreescribir siempre Nombre y Descripción de la variante.')
    mercadolibre_process_notifications = fields.Boolean(string='Process all notifications',help='Procesar las notificaciones recibidas (/meli_notify)')

    mercadolibre_notification_mode = fields.Selection([
        ("notification", "Notificaciones (inbox del usuario)"),
        ("internal_note", "Notas internas (sin notificación)"),
        ("none", "Desactivadas (solo log del servidor)"),
        ("important", "Sólo lo que requiere atención (avisos de rutina al log)"),
    ], string="Modo de notificaciones MeLi",
       default="notification",
       help="Controla cómo se registran los mensajes de MeLi en pedidos y productos:\n"
            "- Notificaciones: aparecen en el inbox del usuario (comportamiento actual)\n"
            "- Notas internas: se registran en el chatter pero sin notificar al usuario\n"
            "- Desactivadas: solo se registran en el log del servidor\n"
            "- Sólo lo que requiere atención: los avisos de rutina de cada sincronización (venta creada, almacén asignado, "
            "monto correcto, compañías coinciden) van sólo al log; los que piden una acción quedan como nota interna\n"
            "Excepción: los avisos de cobros/pagos de MercadoLibre que NO se pudieron registrar (dinero sin registrar) quedan siempre como nota interna.")

    mercadolibre_create_product_from_order = fields.Boolean(string='Importar productos inexistentes',help='Importar productos desde la orden si no se encuentran en la base.')
    mercadolibre_update_existings_variants = fields.Boolean(string='Actualiza/agrega variantes',help='Permite agregar y actualizar variantes de un producto existente (No recomendable cuando se está ya en modo Odoo a ML, solo usar cuando se importa por primera vez de ML a Odoo, para no romper el stock)')
    mercadolibre_tax_included = fields.Selection( string='Tax Included',
                                                  help='Esto se aplica al importar ordenes, productos y tambien al publicar, sobre la lista de precio seleccionada o sobre el precio de lista.',
                                                  selection=[ ('auto','Configuración del sistema'),
                                                              ('tax_included','Impuestos ya incluídos del precio de lista'),
                                                              ('tax_excluded','Impuestos excluídos del precio de lista') ] )

    mercadolibre_do_not_use_first_image = fields.Boolean(string="Do not use first image",default=False)
    mercadolibre_cron_post_new_products = fields.Boolean(
        string='Incluir nuevos productos',
        help="Ademas de actualizar las publicaciones existentes, CREA en Mercado Libre la publicacion de los productos con 'Publicacion Meli' tildado que todavia no tienen una. NO ACTIVAR. Es la opcion mas peligrosa de esta seccion: publica de una sola pasada TODOS los productos marcados que no tengan publicacion, y una publicacion creada por error ya quedo hecha en Mercado Libre. Se habilita solo en un escenario acordado con Moldeo Interactive.")
    mercadolibre_cron_get_new_products = fields.Boolean(string='Importar nuevos productos',help='Cron Import New Products, Product Templates or Variants')

    mercadolibre_process_offset = fields.Char('Offset for pause all')
    mercadolibre_post_default_code = fields.Boolean(string='Post SKU',default=True,help='Post Odoo default_code field for templates or variants to seller_custom_field in ML')
    mercadolibre_post_barcode = fields.Boolean(string='Post Barcode',default=True,help='Post Odoo barcode as GTIN')

    # [un caso] Generación automática de código de barras (GTIN) para publicar.
    # ⚠️ El PREFIJO importa y no lo controla Mercado Libre. Medido el 24-ago-2026 con
    # POST /items/validate: ML acepta EAN-13 con prefijo 20, 02, 779 y 750 por igual, y rechaza
    # cualquiera con el dígito verificador mal. O sea que ML valida el FORMATO, no el registro en GS1.
    # Por eso el default es 20: GS1 reserva 02 y 20-29 para "distribución restringida / uso interno"
    # y NUNCA se los asigna a un fabricante, así que un código generado con ese prefijo no puede
    # pisar el de un producto real de otra empresa. Generar con 750 (México) o 779 (Argentina) usa
    # un rango que le pertenece a GS1 y sí puede colisionar. La diferencia no la ve ML: la ve el
    # mundo real, cuando dos productos distintos comparten código.
    mercadolibre_gtin_prefix = fields.Char(
        string='Prefijo para GTIN generado', default='20', size=6,
        help="Prefijo de los códigos de barras que genere el conector. Recomendado: 20 a 29, o 02. "
             "Son los rangos que GS1 reserva para uso interno y no le asigna a ningún fabricante, "
             "así que un código generado nunca choca con el de un producto real. "
             "Un código generado NO queda registrado en GS1: sirve para cumplir el requisito de "
             "Mercado Libre, no es el código oficial del fabricante.")
    mercadolibre_gtin_sequence_id = fields.Many2one(
        'ir.sequence', string='Secuencia para GTIN generado',
        help="Secuencia que da el número correlativo. Si está vacía se usa el id del producto, "
             "que también es único y no necesita configuración.")
    # 26.352 (caso-K21 C): de dónde sale el «Fabricante» (MANUFACTURER) cuando no está cargado.
    mercadolibre_manufacturer_source = fields.Selection([('supplier', 'Proveedor principal'), ('brand', 'Marca')],
        string='Fabricante desde', default='supplier',
        help='Si el producto no tiene el atributo Fabricante, se completa con el proveedor principal de la '
             'compra (sin S.A./S.R.L.) o con la Marca. Sin proveedor, se usa la Marca.')
    mercadolibre_import_search_sku = fields.Boolean(string='Search SKU',default=True,help='Search product by default_code')
    mercadolibre_import_search_barcode = fields.Boolean(
        string='Search Barcode',
        default=False,
        help="Vincular publicaciones usando el CODIGO DE BARRAS del producto, sin exigir SKU.\n"
             "Solo actua como respaldo, DESPUES de que la busqueda por SKU (default_code) no encontro "
             "exactamente un producto. Cubre dos casos:\n"
             "- el aviso trae SKU, pero en Odoo ese codigo esta cargado en 'barcode' y no en "
             "'Referencia interna';\n"
             "- el aviso NO trae SKU y si trae GTIN/EAN: se busca ese GTIN contra el barcode.\n"
             "Vincula UNICAMENTE si el resultado es un solo producto: con 0 o con varios deja la "
             "publicacion sin vincular y lo registra en el log. Viene desactivado a proposito, porque "
             "hay catalogos donde el barcode no es unico o guarda un SKU interno.")
    mercadolibre_sku_token_match = fields.Boolean(
        string='Search SKU by token',
        default=False,
        help="Vincular cuando el SKU de ML trae el codigo de Odoo MAS otro texto, p.ej.\n"
             "'21342-VITAL PREMIUM PERRO ADULTO 20K' con Referencia interna '21342'.\n"
             "Solo actua como respaldo, DESPUES de que la busqueda exacta por SKU no encontro nada: "
             "el SKU se parte por los separadores y se acepta el producto SOLO si exactamente un "
             "trozo coincide con la Referencia interna de UN UNICO producto. Si no coincide ningun "
             "trozo, si coinciden dos, o si el codigo esta repetido en Odoo, NO se vincula y queda "
             "en el log. Viene desactivado: encenderlo cambia como se vinculan publicaciones y ventas.")
    mercadolibre_sku_token_separators = fields.Char(
        string='SKU token separators',
        default='- /',
        help="Caracteres que separan el codigo del resto del SKU de ML. Cada caracter es un "
             "separador (el espacio cuenta como cualquier espacio en blanco). Vacio = '- /'.")

    mercadolibre_seller_user = fields.Many2one("res.users", string="Vendedor", help="Usuario con el que se registrarán las órdenes automáticamente")
    mercadolibre_seller_team = fields.Many2one("crm.team", string="Equipo de ventas", help="Equipo de ventas asociado a las ventas de ML")
    mercadolibre_remove_unsync_images = fields.Boolean(string='Removing unsync images (ml id defined for image but no longer in ML publication)')

    mercadolibre_official_store_id = fields.Char(string="Official Store Id")

    mercadolibre_filter_order_datetime_start = fields.Datetime("Start Order Closed Date",help="Fecha a partir de la cual no se bloquean las entradas de pedidos desde ML")
    #mercadolibre_filter_order_cron_max = fields.Integer(string="Cantidad de ordenes maximas a chequear por iteracion de cron")
    mercadolibre_filter_order_datetime = fields.Datetime("Order Closed Date From",help="Fecha inicial para la importacion de pedidos (vacio: ultimas 50)")
    mercadolibre_filter_order_datetime_to = fields.Datetime("Order Closed Date To",help="Fecha final para la importacion de pedidos (vacio: el dia de hoy)")

    mercadolibre_payment_term = fields.Many2one("account.payment.term",string="Payment Term")

    mercadolibre_banner = fields.Many2one("mercadolibre.banner",string="Plantilla Descriptiva")

    mercadolibre_contact_partner = fields.Many2one("res.partner",string="Contacto Predeterminado")
    mercadolibre_shipping_partner = fields.Many2one("res.partner",string="Contacto de Envio Predeterminado")
    mercadolibre_invoice_partner = fields.Many2one("res.partner",string="Contacto de Facturación Predeterminado")

    mercadolibre_generic_vats = fields.Char(
        string="VATs genéricos (no fiscales)",
        help="Lista separada por comas de números de documento considerados genéricos "
             "(ej: XAXX010101000,XEXX010101000 en México). Estos VATs no generan "
             "entidad fiscal independiente: se asignan al buyer directamente y "
             "no se usan para buscar/crear contactos de facturación en Modo 3.",
    )

    mercadolibre_days_to_availability = fields.Integer(
        string="Días para disponibilidad de envío",
        default=0,
        help="Días hábiles que tarda el vendedor en despachar el producto (days_to_availability). "
             "0 = despacho inmediato.",
    )

    mercadolibre_merge_same_name_contacts = fields.Boolean(
        string="Unificar contactos con mismo nombre",
        default=False,
        help="Cuando el comprador, el contacto de facturación y el de envío tienen el mismo nombre "
             "(normalizado), los tres se unifican al registro del comprador. "
             "Evita triplicar contactos para la misma persona.",
    )

    # [26.671, un cliente] Cliente del pedido = contacto fiscal. MISMO default en company y configuration.
    mercadolibre_order_partner_fiscal = fields.Boolean(
        string="Usar el contacto fiscal como cliente del pedido",
        default=False,
        help="Requiere «Importar clientes». Cuando el comprador cargó en Mercado Libre sus datos de facturación "
             "(DNI o CUIT), la venta queda a nombre de ese contacto fiscal en vez del perfil de Mercado Libre. "
             "La dirección de entrega (destinatario) y el depósito no cambian, y la factura sale como hasta ahora "
             "al contacto fiscal (A o B según su condición frente al IVA). El perfil de Mercado Libre sigue "
             "vinculado al contacto fiscal.\n\n"
             "Ventas ya existentes: pasan al contacto fiscal en la próxima actualización sólo si siguen en "
             "presupuesto y sin facturas. Una venta que ya está a nombre del contacto fiscal no vuelve al perfil, "
             "aunque después se apague la opción. No se aplica si hay «Contacto predeterminado» o «Contacto de "
             "facturación predeterminado» configurados, ni si la factura del pedido se cambió a mano.",
    )

    mercadolibre_mx_invoice_partner_by_rfc = fields.Boolean(
        string="México: facturar al comprador con RFC propio (no al contacto de facturación predeterminado)",
        default=True,
        help="Sólo MercadoLibre México. Si el comprador cargó en ML un RFC propio (no XAXX010101000 / "
             "XEXX010101000), la venta y la factura van a su contacto fiscal (razón social, RFC, CP, régimen y "
             "uso de CFDI de ML) aunque haya un «Contacto de Facturación Predeterminado». Sin RFC o con RFC "
             "genérico se usa el predeterminado como siempre, con uso de CFDI S01. No cambia ventas ya "
             "facturadas. Apagada: el predeterminado se aplica siempre (comportamiento anterior a 26.444).",
    )

    mercadolibre_mx_cfdi_override_default = fields.Boolean(
        string="México: corregir régimen/uso CFDI por defecto (601/G03) con el dato de ML",
        default=False,
        help="Sólo MercadoLibre México con l10n_mx_edi. Odoo crea los contactos con régimen fiscal 601 "
             "(y uso de CFDI G03) por defecto, así que una persona física (612) o público en general (616) "
             "ya cargados quedan con un régimen que no es el suyo. Prendida: si el contacto tiene 601 (o G03) "
             "y MercadoLibre informa otro código válido, se escribe el de ML. Nunca pisa un valor distinto "
             "(carga manual) ni contactos bloqueados para MercadoLibre. Apagada (por defecto): sólo se completan "
             "campos vacíos.",
    )

    mercadolibre_billing_force_on_main = fields.Boolean(
        string="Datos fiscales SIEMPRE en el contacto principal (no separar)",
        default=True,
        help="ESTRATEGIA B: asigna los datos de facturación (razón social, CUIT/VAT, tipo doc, "
             "posición fiscal) directamente al contacto principal del comprador y corrige su "
             "nombre al legal, aunque el nickname de MercadoLibre no coincida con la razón social. "
             "Evita el contacto fiscal separado. Recomendado para personas físicas (AR/CL).",
    )

    # ------------------------------------------------------------------ #
    #  OLA 2 del mapeo de cancelaciones -- el eje MERCADERIA.              #
    #  Espejo exacto del patron de `mercadolibre_invoice_cancel_mode`      #
    #  (meli_oerp_accounting/models/company.py), que cubre el eje CONTABLE.#
    #  Ver la nota gemela en                                               #
    #  meli_oerp_multiple/models/connection_configuration.py: este campo   #
    #  se declara en los DOS modelos y el default DEBE ser el mismo en     #
    #  ambos (bug del un caso y del un caso).                                    #
    # ------------------------------------------------------------------ #
    mercadolibre_return_mode = fields.Selection([
        ("none", "No crear devolucion"),
        ("draft", "Crear sin validar (queda reservada)"),
        ("done", "Crear y validar (el stock vuelve)"),
    ], string="Devolucion de mercaderia al cancelar pedido",
       default="done",
       help="Que hacer con la mercaderia ya entregada cuando MercadoLibre cancela un pedido:\n"
            "- No crear devolucion: no se toca el stock, se gestiona a mano.\n"
            "- Crear sin validar: genera el albaran de devolucion SIN validar: el stock NO vuelve "
            "hasta que alguien la valide con lo efectivamente recibido (o la cancele si no vuelve). "
            "La devolucion sobrevive a la cancelacion automatica de la orden.\n"
            "- Crear y validar (por defecto): genera el albaran de devolucion y lo valida ANTES "
            "de cancelar la orden, de modo que el stock vuelve al deposito y la devolucion "
            "sobrevive a la cancelacion.\n\n"
            "No aplica a los envios FULL, donde el stock vive en el fulfillment de MercadoLibre: "
            "esos albaranes se saltean solos por no tener cantidades que devolver.")

    # 26.412 (un caso): qué hace Odoo con el stock en ML cuando ML cancela una venta.
    # ML repone sola la unidad en la publicación al cancelarse la venta. GEMELO en
    # meli_oerp_multiple/models/connection_configuration.py con el MISMO default: con cuenta de
    # conexión manda el de la CUENTA.
    mercadolibre_cancel_stock_mode = fields.Selection([
        ("republish", "Volver a publicar el stock de Odoo"),
        ("hold", "Dejar la variante en 0 hasta habilitarla"),
    ], string="Al cancelarse una venta en ML", default="republish",
       help="Mercado Libre repone sola la unidad en la publicación cuando se cancela una venta.\n"
            "- Volver a publicar el stock de Odoo (por defecto): apenas Odoo registra la cancelación, "
            "publica en ML el stock que tiene Odoo para esos productos, sin esperar al cron.\n"
            "- Dejar la variante en 0 hasta habilitarla: cada variante de la venta cancelada queda "
            "marcada 'Stock retenido en ML' y se publica 0 en todas sus publicaciones (la publicación "
            "no se pausa: las demás variantes siguen a la venta). Vuelve a publicar su stock cuando "
            "alguien aprieta 'Habilitar stock en ML' en el producto. Sirve para revisar la mercadería "
            "antes de volver a ofrecerla.\n"
            "No aplica a envíos FULL (el stock lo maneja ML) ni a ventas de más de 30 días.")
    # Cancelaciones decididas con la FOTO FRESCA de ML (29-sep-2026, un frente).
    # GEMELO en meli_oerp_multiple/models/connection_configuration.py con el MISMO
    # default (bug del un caso): con cuenta de conexion manda el de la cuenta.
    mercadolibre_cancel_mode = fields.Selection([
        ("legacy", "Según configuración (histórico)"),
        ("por_estado_ml", "Según el estado actualizado de ML (orden, pagos y envío)"),
    ], string="Decisión al cancelar pedido",
       default="legacy",
       help="Cómo se decide qué hacer cuando MercadoLibre cancela un pedido:\n"
            "- Según configuración (por defecto): se aplican siempre 'Devolución al cancelar' y "
            "'Acción sobre factura', sin mirar el estado del envío ni de los pagos.\n"
            "- Según el estado actualizado de ML: antes de accionar se consulta en ML la orden, "
            "los pagos y el envío. Si el envío nunca salió o volvió, se devuelve la mercadería; "
            "si está en tránsito, se ESPERA a que vuelva (filtro 'Cancelación esperando "
            "retorno'); si se entregó o es FULL, no se mueve stock. La nota de crédito se emite "
            "por lo REINTEGRADO (reintegro total = NC total; parcial = a mano). Un pago que sigue "
            "acreditado sin reintegro (p. ej. pack dividido) se deja para revisar a mano. Si ML "
            "no responde, no se toca nada y se reintenta. Cada decisión queda en el chatter.")

    # Venta ML sin existencia al confirmar (un caso, un cliente, 30-sep-2026).
    # GEMELO en meli_oerp_multiple/models/connection_configuration.py con el MISMO
    # default (bug del un caso): con cuenta de conexion manda el de la CUENTA.
    mercadolibre_order_confirm_no_stock_mode = fields.Selection([
        ("confirm", "Confirmar; si el abastecimiento falla, queda en cotización"),
        ("waiting", "Confirmar siempre: la salida queda en espera de existencia"),
        ("quotation", "No confirmar sin existencia: queda en cotización hasta que haya"),
    ], string="Venta sin existencia al confirmar",
       default="confirm",
       help="Qué hacer al confirmar una venta de MercadoLibre cuando algún producto no tiene "
            "existencia libre en el almacén de la venta:\n"
            "- Confirmar; si el abastecimiento falla, queda en cotización (por defecto): se "
            "confirma como siempre. Si Odoo no puede abastecerla (p. ej. la ruta intenta COMPRAR "
            "y el producto no tiene un precio de proveedor válido), la venta queda como "
            "cotización con un aviso que nombra el producto.\n"
            "- Confirmar siempre, la salida queda en espera: la venta se confirma y el albarán de "
            "salida se crea en 'En espera' aunque no haya existencia. Si el producto tiene "
            "proveedor, se genera la compra como siempre; si no se puede generar la compra (sin "
            "precio de proveedor), la salida igual se crea en espera y se avisa UNA vez en la "
            "venta qué productos no se pudieron comprar.\n"
            "- No confirmar sin existencia: la venta queda en cotización con un aviso de los "
            "productos y las cantidades que faltan, y se confirma sola en la próxima "
            "sincronización cuando haya existencia en el almacén de la venta.\n"
            "Los servicios, los consumibles sin control de inventario y los productos de "
            "triangulación (dropship o referencia DSTR_) no se consideran.")

    # 26.171 (E2, un cliente): fecha de corte de las cancelaciones automáticas.
    # GEMELO en meli_oerp_multiple/models/connection_configuration.py con el MISMO default
    # (vacío; bug del un caso): con cuenta de conexion manda el de la CUENTA.
    mercadolibre_cancel_auto_from = fields.Datetime(
       string="Cancelaciones automáticas desde",
       help="Fecha y hora desde la que las cancelaciones de MercadoLibre se procesan "
            "automáticamente (devolución, factura y cancelación de la venta, según 'Devolución "
            "de mercadería al cancelar pedido' y 'Decisión al cancelar pedido').\n"
            "Un pedido que ML canceló ANTES de esta fecha no se toca: queda retenido, marcado "
            "'ML Cancelación retenida' y visible en los filtros 'MercadoLibre Cancelaciones "
            "retenidas' y 'MercadoLibre Canceladas pendientes en Odoo', para tratarlo a mano. "
            "Se compara con la fecha de cancelación que informa ML; si no se tiene, con la fecha "
            "de la venta.\n"
            "Vacío (por defecto): se procesan todas, como hasta ahora.")

    # [caso de un cliente] Ver la nota gemela en meli_oerp_multiple/models/connection_configuration.py:
    # este campo se declara en los DOS modelos y el default DEBE ser el mismo en ambos.
    mercadolibre_protect_invoiced_orders = fields.Boolean(
        string="No modificar pedidos ya facturados",
        default=True,
        help="Si el pedido ya tiene una factura POSTEADA, el conector no reescribe sus líneas "
             "ni sus montos (en particular la línea de envío): deja el pedido como está y avisa "
             "en el chatter que encontró una diferencia. Evita que el pedido quede por debajo "
             "de lo que se facturó. Desactivar solo si se necesita el comportamiento anterior.",
    )

    #mercadolibre_use_buyer_name = fields.Boolean(string="Use buyer name",default=True)

    #Toma y lista los ids de las publicaciones del sitio de MercadoLibre, filtrados por official_store_id
    def fetch_list_meli_ids( self, params=None, meli=None ):

        company = self or self.env.user.company_id

        if not params:
            params = {}

        config = company

        if not meli:
            meli = self.env['meli.util'].get_new_instance( company )
            if meli.need_login():
                return meli.redirect_login()

        official_store_id = config.mercadolibre_official_store_id or None
        seller_id = config.mercadolibre_seller_id

        url_search = "/users/"+str(seller_id)+"/items/search"
        _logger.info("fetch_list_meli_ids > url_search:"+str(url_search))
        response = meli.get( url_search,
                            {'access_token':meli.access_token,
                            'search_type': 'scan',
                            'limit': 100, #max paging limit is always 100
                            **params })

        rjson = response.json()
        scroll_id = ""
        results = []
        ofresults = (rjson and "results" in rjson and rjson["results"]) or []
        filt_results = self.filter_meli_ids(  ofresults, official_store_id  )
        results+= filt_results or []
        condition_last_off = True
        total = (rjson and "paging" in rjson and "total" in rjson["paging"] and rjson["paging"]["total"]) or 0
        #_logger.info("fetch_list_meli_ids: params:"+str(params)+" total:"+str(total))

        if (rjson and 'scroll_id' in rjson and rjson["scroll_id"]):
            scroll_id = rjson['scroll_id']
            condition_last_off = False

        max_iterations = 1000
        ite = 0
        while (condition_last_off!=True):
            ite+= 1;

            if (ite>max_iterations):
                condition_last_off = True

            search_params = {
                'access_token': meli.access_token,
                'search_type': 'scan',
                'limit': 100,
                'scroll_id': scroll_id,
                **params
            }
            response = meli.get("/users/"+str(seller_id)+"/items/search", search_params )
            rjson2 = response.json()
            if (rjson2 and 'error' in rjson2):
                _logger.error(rjson2)
                if rjson2['message']=='invalid_token' or rjson2['message']=='expired_token':
                    # C-1: aca decia `account.write({'access_token': '', ...})` (copia del metodo de la CUENTA en
                    # multiple; en res.company `account` no existe => NameError y rollback). No se borran los
                    # tokens: el refresh_token sigue sirviendo para que el cron recupere la sesion (mismo
                    # criterio que get_new_instance). Se devuelve el login, que es lo que el camino pide.
                    condition = True
                    url_login_meli = meli.auth_url()
                    return {
                        "type": "ir.actions.act_url",
                        "url": url_login_meli,
                        "target": "new",}
                condition_last_off = True
            else:
                #results+= (rjson2 and "results" in rjson2 and rjson2["results"]) or []

                ofresults = (rjson2 and "results" in rjson2 and rjson2["results"]) or None
                scroll_id = rjson2 and 'scroll_id' in rjson2 and rjson2["scroll_id"] or ""
                filt_results = self.filter_meli_ids(  ofresults, official_store_id  )
                results+= filt_results or []
                condition_last_off = (total>0 and len(results)>=total)

        return results

    def filter_meli_ids( self, results, store_id=None ):

        company = self or self.env.user.company_id

        config = company


        meli = self.env['meli.util'].get_new_instance( company )
        if meli.need_login():
            return meli.redirect_login()

        official_store_id = store_id
        if not official_store_id:
            return results

        rresults = []
        if not results:
            return rresults

        # 26.479: lectura por meli.util.meli_items_get (multiget deprecado por ML => GET de a uno).
        for rr in self.env['meli.util'].meli_items_get(meli, results, attributes='id,official_store_id',
                                                       log_tag='filter_meli_ids'):
            if rr.get("code") == 200 and rr.get("body"):
                st_id = rr["body"].get("official_store_id")
                ml_id = rr["body"].get("id")
                if (st_id and official_store_id and str(st_id) == str(official_store_id)):
                    rresults.append(ml_id)
        #_logger.info("rresults:"+str(rresults))

        return rresults

    #list all meli ids in odoo from this account, that are not in parameter filter_ids...
    def list_meli_ids( self, filter_ids=None ):
        meli_ids = []
        company = self
        product_melis = []
        if not filter_ids:
            product_melis = self.env['product.product'].search([
                                                            ('meli_id','!=',False),
                                                            ('meli_id','ilike','M%'),
                                                            '|',
                                                            ('company_id','=',company.id),
                                                            ('company_id','=',False)
                                                        ])
        else:
            product_melis = self.env['product.product'].search([
                                                            ('meli_id','!=',False),
                                                            ('meli_id','ilike','M%'),
                                                            ('meli_id','not in',filter_ids),
                                                            '|',
                                                            ('company_id','=',company.id),
                                                            ('company_id','=',False)
                                                        ])

        if product_melis:
            meli_ids = product_melis.mapped('meli_id')

        return meli_ids

    def	meli_logout(self):
        #_logger.info('company.meli_logout() ')
        self.ensure_one()
        company = self.env.user.company_id
        company.write({'mercadolibre_access_token': '', 'mercadolibre_refresh_token': '', 'mercadolibre_code': '' } )
        url_logout_meli = '/web?debug=#'
        #_logger.info( url_logout_meli )
        return {
            "type": "ir.actions.act_url",
            "url": url_logout_meli,
            "target": "new",
        }


    def meli_login(self):
        #_logger.info('company.meli_login() ')
        self.ensure_one()
        company = self.env.user.company_id
        # [26.385] sin Redirect Uri el OAuth no puede volver: se completa con la sugerida (nunca se pisa una cargada)
        if not company.mercadolibre_redirect_uri:
            suggested = company._meli_suggested_redirect_uri()
            if suggested:
                company.mercadolibre_redirect_uri = suggested

        meli = self.env['meli.util'].get_new_instance(company)

        return meli.redirect_login()

    def meli_query_get_questions(self):

        #_logger.info("meli_query_get_questions")
        posting_obj = self.env['mercadolibre.posting']
        posting_ids = posting_obj.search(['|',('meli_status','=','active'),('meli_status','=','under_review')])
        #_logger.info(posting_ids)
        if (posting_ids):
            for posting in posting_ids:
                posting.posting_query_questions()

        posting_ids = posting_obj.search(['&',('meli_status','!=','active'),('meli_status','!=','under_review')])
        #_logger.info(posting_ids)
        if (posting_ids):
            for posting in posting_ids:
                posting.posting_query_questions()
        return {}


    def meli_query_orders(self, fetch_id_only=False):
        #_logger.info('company.meli_query_orders() fetch_id_only:'+str(fetch_id_only))
        company = self.env.user.company_id
        orders_obj = self.env['mercadolibre.orders']
        result = orders_obj.orders_query_recent(fetch_id_only=fetch_id_only)
        return result

    def meli_import_order(self, order_id):
        #_logger.info('company.meli_import_order() order_id:'+str(order_id))
        company = self.env.user.company_id
        orders_obj = self.env['mercadolibre.orders']
        result = orders_obj.orders_import_order(order_id=order_id)
        return result

    def meli_query_products(self):
        #_logger.info('company.meli_query_products() ')
        company = self.env.user.company_id
        self.product_meli_get_products()
        return {}

    def _meli_item_gtin( self, item_json ):
        """Devuelve el GTIN/EAN declarado en los atributos de un aviso (o de una variacion).

        Es la llave del caso "el aviso NO trae SKU": ahi no hay nada contra que buscar
        `default_code`, y lo unico que identifica al producto es el codigo de barras.
        El camino inverso ya existe en el modulo (`product.py::_meli_gtin_attribute`
        publica `product.barcode` como atributo GTIN), asi que esto cierra el puente
        en el sentido ML -> Odoo."""
        if not item_json or "attributes" not in item_json:
            return None
        for att in (item_json["attributes"] or []):
            if att.get("id") != "GTIN":
                continue
            if att.get("value_name"):
                return att["value_name"]
            values = att.get("values") or []
            if values and values[0].get("name"):
                return values[0]["name"]
        return None

    def _meli_search_by_barcode( self, code, company_domain ):
        """Busca UN producto por codigo de barras. Devuelve el recordset solo si hay
        exactamente una coincidencia.

        El `len()==1` no es prolijidad: `barcode` no es unico por construccion en
        catalogos reales, y hay clientes que cargan el SKU interno ahi (lo dice el
        propio modulo en `models/warning.py`). Vincular "el primero" asociaria la
        publicacion al producto equivocado, y eso se propaga a stock y a ventas."""
        if not code:
            return self.env['product.product']
        found = self.env['product.product'].search([('barcode','=ilike',code)] + company_domain)
        if len(found) == 1:
            return found
        if not found:
            # 26.389 (caso-K77): el mismo GTIN con otro ancho (cero de relleno). Unico o nada.
            return self.env['product.product']._meli_search_by_barcode_gtin(code, company_domain)
        if len(found) > 1:
            _logger.error("Search Barcode: %s coincidencias para barcode '%s' (%s) -> NO se vincula",
                          len(found), code, found.mapped('default_code'))
        return self.env['product.product']

    def product_meli_get_products( self, context=None, import_images=True ):
        context = context or self.env.context
        #_logger.info('company.product_meli_get_products() context: '+str(context))
        company = self.env.user.company_id
        company_domain = ['|',('company_id','=',False),('company_id','=',company.id)]
        product_obj = self.env['product.product']
        warningobj = self.env['meli.warning']

        post_state = context and context.get("post_state")
        meli_id = context and context.get("meli_id")
        force_create_variants = context and context.get("force_create_variants")
        force_dont_create = context and context.get("force_dont_create")
        force_meli_pub =  context and context.get("force_meli_pub")
        force_import_images =  context and context.get("force_import_images")
        force_meli_website_published = context and context.get("force_meli_website_published")
        force_meli_website_category_create_and_assign = context and context.get("force_meli_website_category_create_and_assign")
        batch_processing_unit = context and context.get("batch_processing_unit")
        batch_processing_unit_offset = context and context.get("batch_processing_unit_offset")
        batch_actives_to_sync = context and context.get("batch_actives_to_sync")
        batch_paused_to_sync = context and context.get("batch_paused_to_sync")
        batch_left_to_sync = context and context.get("batch_left_to_sync")
        search_limit = batch_processing_unit or 100
        search_offset = batch_processing_unit_offset or 0

        actives_to_sync = []
        odoo_meli_ids = []

        #Lets list all the already imported meli publications
        if (batch_actives_to_sync or batch_paused_to_sync or batch_left_to_sync):
            odoo_meli_ids = odoo_meli_ids or self.list_meli_ids()

        meli = self.env['meli.util'].get_new_instance(company)
        if meli.need_login():
            return meli.redirect_login()

        results = []

        post_state_filter = {}
        if post_state:
            if post_state=='active' or batch_actives_to_sync:
                post_state_filter = { 'status': 'active' }
            elif post_state=='paused' or batch_paused_to_sync:
                post_state_filter = { 'status': 'paused' }
            elif post_state=='closed':
                post_state_filter = { 'status': 'closed' }
        if meli_id:
            post_state_filter.update( { 'meli_id': meli_id } )

        official_store_id = (self.mercadolibre_official_store_id) or None

        meli_ids = self.fetch_list_meli_ids( params=post_state_filter )

        url_get = "/users/"+str(company.mercadolibre_seller_id)+"/items/search"

                #download?
        totalmax = len(meli_ids)
        offset = search_offset

        if (totalmax>1):
            #USE SCAN METHOD.... ALWAYS
            condition_last_off = True
            ioff = 0
            cof = 0
            results = []

            for meli_id in meli_ids:
                ioff = cof
                if meli_id:
                    if ( cof>=offset and meli_id not in odoo_meli_ids ):
                        results.append( meli_id )
                    cof+= 1

                if (batch_processing_unit and batch_processing_unit>0 and results and len(results)>=batch_processing_unit):
                    break;

        #_logger.info( "totalmax: "+str(totalmax)+" offset:"+str(offset) )
        binding_meli_ids  = self.list_meli_ids(filter_ids=results)

        if binding_meli_ids and (not batch_processing_unit or batch_processing_unit==0):
            #assigning missing meli ids, shapes, and colors
            #_logger.info( "results, not batch_processing_unit, assigning binding_meli_ids: "+str(binding_meli_ids))
            results = binding_meli_ids

        #_logger.info( results )
        #_logger.info( "FULL RESULTS TO PROCESS > From offset: "+str(offset) + " batch records: "+ str(len(results)) )
        #_logger.info( "("+str(totalmax)+") total products to check...")
        totalmax = len(results)
        iitem = 0
        icommit = 0
        micom = 5

        duplicates = []
        missing = []
        synced = []
        res = {}
        if (results):
            Autocommit(self, False)
            try:
                for item_id in results:
                    #_logger.info(item_id)
                    iitem+= 1
                    icommit+= 1
                    if (icommit>=micom):
                        MeliCommit( self )
                        icommit = 0
                    #_logger.info( item_id + "("+str(iitem)+"/"+str(rjson['paging']['total'])+")" )
                    posting_id = self.env['product.product'].search([('meli_id','=',item_id)])

                    response = meli.get("/items/"+item_id, {'access_token':meli.access_token})
                    rjson3 = response.json()
                    seller_sku = None
                    if ( ( not posting_id or len(posting_id)==0 )
                         and ( company.mercadolibre_import_search_sku
                               or company.mercadolibre_import_search_barcode ) ):
                        seller_sku = None
                        if ('seller_custom_field' in rjson3 and rjson3['seller_custom_field'] and len(rjson3['seller_custom_field'])):
                            seller_sku = rjson3['seller_custom_field']
                        if not seller_sku and "attributes" in rjson3:
                            for att in rjson3['attributes']:
                                if att["id"] == "SELLER_SKU":
                                    seller_sku = att["values"][0]["name"]
                                    break;
                        if (seller_sku and company.mercadolibre_import_search_sku):
                            posting_id = self.env['product.product'].search([('default_code','=ilike',seller_sku)]
                                                                            + company_domain)
                            if (not posting_id or len(posting_id)==0):
                                posting_id = self.env['product.template'].search([('default_code','=ilike',seller_sku)]
                                                                                + company_domain)
                                if posting_id:
                                    if (len(posting_id)==1):
                                        #_logger.info("Founded template with default code, dont know how to handle it. seller_sku: "+str(seller_sku)+" template: "+str(posting_id.mapped('name')))
                                        pass;
                                    if (len(posting_id)>1):
                                        _logger.error("Founded templates more than 2 default code: seller_sku: "+str(seller_sku)+" template: "+str(posting_id.mapped('name')))
                                        pass;
                            else:
                                if (len(posting_id)==1):
                                    posting_id.meli_id = item_id
                                if (len(posting_id)>1):
                                    _logger.error("Founded templates more than 2 default code: seller_sku: "+str(seller_sku)+" template: "+str(posting_id.mapped('name')))
                            # [#caso-K10] Respaldo por TOKEN del SKU (mercadolibre_sku_token_match):
                            # solo si la busqueda exacta no encontro nada. Apagado = no hace nada.
                            if (not posting_id or len(posting_id)==0):
                                token_id = self.env['product.product']._meli_sku_token_resolve( seller_sku, company, company_domain )
                                if token_id:
                                    posting_id = token_id
                                    posting_id.meli_id = item_id

                        # Respaldo por CODIGO DE BARRAS (mercadolibre_import_search_barcode).
                        # Solo corre si la busqueda por SKU no dejo exactamente UN product.product:
                        # asi, con el parametro apagado el comportamiento es identico al anterior.
                        # Dos llaves posibles, en este orden:
                        #   (a) el SKU del aviso, cuando en Odoo ese codigo vive en `barcode`;
                        #   (b) el GTIN del aviso, cuando el aviso directamente no trae SKU.
                        if ( company.mercadolibre_import_search_barcode
                             and not ( posting_id
                                       and posting_id._name == 'product.product'
                                       and len(posting_id) == 1 ) ):
                            barcode_key = seller_sku or self._meli_item_gtin( rjson3 )
                            barcode_id = self._meli_search_by_barcode( barcode_key, company_domain )
                            if barcode_id:
                                posting_id = barcode_id
                                posting_id.meli_id = item_id
                                _logger.info("Search Barcode: item %s vinculado por barcode '%s' -> %s",
                                             item_id, barcode_key, posting_id.display_name)

                        #Set or and search  using variation id
                        if ('variations' in rjson3):
                            for var in rjson3['variations']:
                                if (company.mercadolibre_import_search_sku
                                    and 'seller_custom_field' in var and var['seller_custom_field'] and len(var['seller_custom_field'])):
                                    posting_id = self.env['product.product'].search([('default_code','=',var['seller_custom_field'])]
                                                                                    + company_domain)
                                    if (posting_id and len(posting_id)==1):
                                        posting_id.meli_id = item_id
                                        if (len(posting_id.product_tmpl_id.product_variant_ids)>1):
                                            posting_id.meli_id_variation = var['id']
                                if (company.mercadolibre_import_search_sku
                                    and not posting_id  and 'seller_sku' in var and var['seller_sku'] and len(var['seller_sku'])):
                                    posting_id = self.env['product.product'].search([('default_code','=',var['seller_sku'])]
                                                                                    + company_domain)
                                    if (posting_id and len(posting_id)==1):
                                        posting_id.meli_id = item_id
                                        if (len(posting_id.product_tmpl_id.product_variant_ids)>1):
                                            posting_id.meli_id_variation = var['id']
                                if (company.mercadolibre_import_search_sku
                                    and not posting_id and not seller_sku and "attributes" in var):
                                    for att in var['attributes']:
                                        if att["id"] == "SELLER_SKU":
                                            seller_sku = att["values"][0]["name"]
                                            break;
                                    posting_id = seller_sku and self.env['product.product'].search([('default_code','=',seller_sku) ]
                                                                                                    + company_domain)
                                    if (posting_id and seller_sku and len(posting_id)==1):
                                        posting_id.meli_id = item_id
                                        if (len(posting_id.product_tmpl_id.product_variant_ids)>1):
                                            posting_id.meli_id_variation = var['id']

                                # [#caso-K10] Respaldo por TOKEN del SKU de la variacion (apagado = no hace nada).
                                if (company.mercadolibre_import_search_sku and not posting_id):
                                    var_sku = ( var.get('seller_custom_field') or var.get('seller_sku') )
                                    token_id = var_sku and self.env['product.product']._meli_sku_token_resolve( var_sku, company, company_domain )
                                    if token_id:
                                        posting_id = token_id
                                        posting_id.meli_id = item_id
                                        if (len(posting_id.product_tmpl_id.product_variant_ids)>1):
                                            posting_id.meli_id_variation = var['id']

                                # Respaldo por CODIGO DE BARRAS de la VARIACION.
                                # Misma regla que a nivel item: SKU de la variacion primero, GTIN
                                # de la variacion despues, y solo se vincula con UNA coincidencia.
                                if ( company.mercadolibre_import_search_barcode
                                     and not ( posting_id and len(posting_id)==1 ) ):
                                    var_key = ( var.get('seller_custom_field')
                                                or var.get('seller_sku')
                                                or self._meli_item_gtin( var ) )
                                    var_id = self._meli_search_by_barcode( var_key, company_domain )
                                    if var_id:
                                        posting_id = var_id
                                        posting_id.meli_id = item_id
                                        if (len(posting_id.product_tmpl_id.product_variant_ids)>1):
                                            posting_id.meli_id_variation = var['id']
                                        _logger.info("Search Barcode: variacion %s de %s vinculada por barcode '%s' -> %s",
                                                     var.get('id'), item_id, var_key, posting_id.display_name)

                    if (posting_id or force_dont_create):
                        if posting_id:
                            if (len(posting_id)==1):
                                #_logger.info( "Item already in database: " + str(posting_id[0]) )
                                if force_meli_pub:
                                    #_logger.info( "Item meli_pub set" )
                                    posting_id.meli_pub = True
                                    posting_id.product_tmpl_id.meli_pub = True
                                if force_meli_website_published:
                                    posting_id.website_published = force_meli_website_published
                                #if force_meli_website_category_create_and_assign:
                                #    posting_id.website_published = force_meli_website_published
                                synced.append( {
                                                'name': str(posting_id.name),
                                                'default_code': str(posting_id.default_code),
                                                'meli_sku': seller_sku or '',
                                                'meli_id': item_id,
                                                'meli_id_variation': posting_id.meli_id_variation,
                                                'meli_status': rjson3['status'] ,
                                                'status': 'synced'
                                                })
                            else:
                                #duplicates.append(str(posting_id.mapped('name'))+str(posting_id.mapped('default_code')))
                                duplicates.append({
                                                'name': str(posting_id[0].name),
                                                'default_code': str(posting_id[0].default_code),
                                                'meli_sku': seller_sku or '',
                                                'meli_id': item_id,
                                                'meli_id_variation': posting_id[0].meli_id_variation,
                                                'meli_status': rjson3['status'],
                                                'status': 'duplicate'
                                                })
                                _logger.error( "Item already in database but duplicated: " + str(posting_id.mapped('name')) + " skus:" + str(posting_id.mapped('default_code')) )
                        else:
                            #missing.append("meli_id: "+str(item_id) + " seller_sku: " +str(seller_sku))
                            missing.append({
                                            'name': rjson3['title'],
                                            'default_code': '',
                                            'meli_sku': seller_sku or '',
                                            'meli_id': item_id,
                                            'meli_id_variation': '',
                                            'meli_status': rjson3['status'] ,
                                            'status': 'missing'
                                            })
                            #_logger.info( "Item not in database, no sync founded for meli_id: "+str(item_id) + " seller_sku: " +str(seller_sku) )
                        MeliCommit( self )
                    #elif (not company.mercadolibre_import_search_sku):
                    else:
                        #idcreated = self.pool.get('product.product').create(cr,uid,{ 'name': rjson3['title'], 'meli_id': rjson3['id'] })
                        # C-1: decia `rjson` (no existe en este metodo => NameError con tienda oficial configurada);
                        # el item que se esta mirando es rjson3.
                        if (official_store_id and "official_store_id" in rjson3 and str(official_store_id)!=str(rjson3["official_store_id"])):
                            continue;

                        if 'id' in rjson3:
                            prod_fields = {
                                'name': str(rjson3['title']),
                                'description': str(rjson3['title']),
                                'meli_id': rjson3['id'],
                                'meli_pub': False
                            }
                            # Vacio devuelve {} => prod_fields queda igual que siempre.
                            prod_fields.update(company.meli_product_invoice_policy_fields())

                            #prod_fields['default_code'] = rjson3['id']
                            productcreated = self.env['product.product'].create((prod_fields))
                            if (productcreated):
                                if force_meli_pub:
                                    #_logger.info( "Item meli_pub set" )
                                    productcreated.meli_pub = True
                                    if (productcreated.product_tmpl_id):
                                        productcreated.product_tmpl_id.meli_pub = True
                                if force_meli_website_published:
                                    productcreated.website_published = force_meli_website_published
                                _logger.info( "product created: " + str(productcreated) + " >> meli_id:" + str(rjson3['id']) + " >> " + str( rjson3['title']) )
                                #pdb.set_trace()
                                #_logger.info(productcreated)
                                productcreated.product_meli_get_product(import_images=force_import_images)
                                MeliCommit( self )
                            else:
                                _logger.error( "product couldnt be created")
                                pass;
                        else:
                            _logger.error( "product error: " + str(rjson3) )
                            pass;

                #_logger.info("Synced: "+str(synced))
                #_logger.info("Duplicates: "+str(duplicates))
                #_logger.info("Missing: "+str(missing))

            except Exception as e:
                _logger.info("product_meli_get_products Exception!")
                _logger.info(e, exc_info=True)
                _logger.info("Synced: "+str(synced))
                _logger.info("Duplicates: "+str(duplicates))
                _logger.info("Missing: "+str(missing))
                MeliRollback( self )
                pass;

            html_report = "<h2>Reporte Importación</h2>"

            html_report+= "<h4>Syncronizados</h4>"
            for pub in synced:
                #
                html_report+= "<br/> meli_id: "+pub['meli_id']+" name:"+pub['name']+ " meli_sku:"+pub["meli_sku"]

            html_report+= "<h4>Duplicados</h4>"
            for pub in duplicates:
                #
                html_report+= "<br/> meli_id: "+pub['meli_id']+" name:"+pub['name']+ " meli_sku:"+pub["meli_sku"]

            html_report+= "<h4>Faltantes</h4>"
            for pub in missing:
                #
                html_report+= "<br/> meli_id: "+pub['meli_id']+" name:"+pub['name']+ " meli_sku:"+pub["meli_sku"]

            res = warningobj.info( title='MELI INFO IMPORT',
                                          message="Reporte de Importación",
                                          message_html=""+html_report )

            if batch_processing_unit and batch_processing_unit>0:
                res = {
                    #"type": "set_scrollTop",
                }
            res.update( {
                'html_report': html_report,
                'paging': {
                    'offset': search_offset,
                    'next_offset': search_offset+search_limit,
                    'limit': search_limit
                },
                'json_report': {
                    'synced': synced,
                    'duplicates': duplicates,
                    'missing': missing
                    }
                })

        return res


    def meli_update_local_products(self):
        #_logger.info('company.meli_update_local_products() ')
        self.product_meli_update_local_products()
        return {}

    def get_fulfillment_items(self):
        context = self.env.context
        _logger.info('company.product_meli_get_products() context: '+str(context))
        company = self.env.user.company_id
        meli_id = context and context.get("meli_id")
        meli = self.env['meli.util'].get_new_instance(company)
        batch_processing_unit_offset = context and context.get("batch_processing_unit_offset")
        batch_processing_unit = context and context.get("batch_processing_unit")
        search_limit = batch_processing_unit or 100
        search_offset = batch_processing_unit_offset or 0
        if meli.need_login():
            return meli.redirect_login()
        url_get = "/users/"+str(company.mercadolibre_seller_id)+"/items/search?logistic_type=fulfillment"
        response = meli.get(url_get, {'access_token':meli.access_token,
                                    'offset': ((search_offset+search_limit)<1000 and search_offset) or 0,
                                    'limit': search_limit
                                    } )
        rjson = response.json()
        _logger.info( rjson )
        if 'error' in rjson:
            return []
        if 'results' in rjson:
            results = rjson['results']

        if 'paging' in rjson:
            totalmax = rjson['paging']['total']
            offset = ('offset' in rjson['paging'] and rjson['paging']['offset']) or 0

        scroll_id = False
        if (totalmax>1000 or totalmax>10):
            #USE SCAN METHOD....
            _logger.info( "use scan method: "+str(totalmax)+" offset: "+str(offset)+" limit: "+str(search_limit) )
            response = meli.get("/users/"+company.mercadolibre_seller_id+"/items/search?logistic_type=fulfillment",
                                {'access_token':meli.access_token,
                                'search_type': 'scan',
                                'limit': str(search_limit) })
            rjson = response.json()
            _logger.info( rjson )
            condition_last_off = True
            ioff = 0
            cof = 0
            scroll_id = ""
            results = []
            if ('scroll_id' in rjson):
                scroll_id = rjson['scroll_id']
                if (offset>0):
                    for rs in rjson['results']:
                        if (cof>=offset):
                            results.append(rs)
                        cof+= 1
                else:
                    results = rjson['results']
                condition_last_off = False
            while (condition_last_off!=True):
                _logger.info( "Prefetch products ("+str(ioff)+"/"+str(rjson['paging']['total'])+")" )
                _logger.info("len(results)"+str(len(results)))
                response = meli.get("/users/"+company.mercadolibre_seller_id+"/items/search?logistic_type=fulfillment",
                    {
                    'access_token':meli.access_token,
                    'search_type': 'scan',
                    'scroll_id': scroll_id,
                    'limit': str(search_limit),
                    })
                rjson2 = response.json()
                
                if 'error' in rjson2:
                    _logger.error(rjson2)
                    if rjson2['message']=='invalid_token' or rjson2['message']=='expired_token':
                        ACCESS_TOKEN = ''
                        REFRESH_TOKEN = ''
                        company.write({'mercadolibre_access_token': ACCESS_TOKEN, 'mercadolibre_refresh_token': REFRESH_TOKEN, 'mercadolibre_code': '' } )
                        condition = True
                        url_login_meli = meli.auth_url()
                        return {
                        "type": "ir.actions.act_url",
                        "url": url_login_meli,
                        "target": "new",}
                    condition_last_off = True
                else:
                    if (offset>0):
                        for rs in rjson2['results']:
                            if (cof>=offset):
                                results.append(rs)
                            cof+= 1
                    else:
                        cof+= len(rjson2['results'])
                        results += rjson2['results']  
                    
                    if (len(results)>=rjson2['paging']['total']):
                        condition_last_off = True
                    elif ('scroll_id' in rjson2):
                        scroll_id = rjson2['scroll_id']
                        condition_last_off = False
                    else:
                        condition_last_off = True

                    # if (batch_processing_unit and results and len(results)>=batch_processing_unit):
                    #     break

        if (totalmax<=1000 and len(results)<totalmax and ('paging' in rjson and totalmax>rjson['paging']['limit']) ):
            pages = rjson['paging']['total']/rjson['paging']['limit']
            ioff = offset+rjson['paging']['limit']

            condition_last_off = False

            while (condition_last_off!=True):
                _logger.info( "Prefetch products ("+str(ioff)+"/"+str(rjson['paging']['total'])+")" )
                response = meli.get("/users/"+company.mercadolibre_seller_id+"/items/search?logistic_type=fulfillment", {
                    'access_token':meli.access_token,
                    'offset': ioff,
                    'limit': str(search_limit)})
                rjson2 = response.json()
                
                if 'error' in rjson2:
                    if rjson2['message']=='invalid_token' or rjson2['message']=='expired_token':
                        ACCESS_TOKEN = ''
                        REFRESH_TOKEN = ''
                        company.write({'mercadolibre_access_token': ACCESS_TOKEN, 'mercadolibre_refresh_token': REFRESH_TOKEN, 'mercadolibre_code': '' } )
                        return {
                        "type": "ir.actions.act_url",
                        "url": url_login_meli,
                        "target": "new",}
                    condition_last_off = True
                else:
                    results += rjson2['results']
                    ioff+= rjson['paging']['limit']
                    condition_last_off = ( ioff>=totalmax)

        return results  


    def meli_post_new_remote_products(self):
        #_logger.info('company.meli_post_new_remote_products() ')
        self.product_meli_update_remote_products(post_new=True)
        return {}

    def meli_update_remote_products(self,post_new=False):
        #_logger.info('company.meli_update_remote_products() ')
        self.product_meli_update_remote_products(post_new=post_new)
        return {}

    # C-1: get_all_items_from_existing_sku hacia time.sleep(RATE_LIMIT) sin que RATE_LIMIT existiera nunca (NameError
    # despues del PRIMER producto: el primero se procesaba y el resto no). Pausa entre SKUs (2 GET por SKU):
    # 0,5 s = 4 req/s, lejos del limite de ML por aplicacion. Sin llamadores en el suite (se usa por RPC/accion).
    MELI_SKU_RATE_LIMIT = 0.5

    @api.model
    def get_all_items_from_existing_sku(self, products):
        company = self.env.company
        company = self.env.company
        meli = self.env['meli.util'].get_new_instance(company)
        params = {
            'access_token': meli.access_token
        }
        meli_ids = []
        for product in products:
            _logger.info(f"Buscando producto con sku [{product.default_code}]")
            params = {'access_token': meli.access_token}
            response = meli.get(
                f"/users/{str(meli.seller_id)}/items/search?seller_sku={str(product.default_code)}", 
                params=params
            )
            data = response.json()
            results = data.get('results', [])
            if len(results):
                result = results[0]
                ids_string = ','.join(results)
                product.meli_id = result
                meli_ids.extend(results)
                # 26.479: multiget deprecado por ML => meli.util.meli_items_get
                res = self.env['meli.util'].meli_items_get(meli, results[:20],
                                                           log_tag='get_all_items_from_existing_sku')
                if len(res):
                    res = res[0]
                    if res.get('body', False):
                        try:
                            product.product_meli_get_product(meli_rjson=res['body'])
                        except:
                            continue
                    else:
                        _logger.warning("Sin información disponible.")
            time.sleep(self.MELI_SKU_RATE_LIMIT)
                
    @api.model
    def get_all_items_from_ML(self):
        ICP = self.env['ir.config_parameter'].sudo()
        def chunks(lst, n):
            for i in range(0, len(lst), n):
                yield lst[i:i + n]
        company = self.env.company
        limit_parameter = int(ICP.get_str('meli_local_products_search_range', False))
        offset_parameter = int(ICP.get_str('meli_local_products_search_last_offset', False))
        total_items_parameter = int(ICP.get_str('meli_local_products_search_total', False))
        meli = self.env['meli.util'].get_new_instance(company)
        params = {
            'access_token': meli.access_token, 
            'include_attributes': 'all',
            #'offset': 0,
            'offset': offset_parameter,
            'limit': 50,
        }
        all_items = []
        meli_ids = []
        total = total_items_parameter
        while True:
            params['access_token'] = meli.access_token
            response = meli.get(
                f"/users/{str(meli.seller_id)}/items/search?search_type=scan", 
                params=params
            )
            data = response.json()
            try:
                total = data['paging']['total']
                difference = total - offset_parameter
                meli_ids.extend(data['results'])
                if total < limit_parameter:
                    limit_parameter = total
                if limit_parameter <= len(meli_ids):
                    break
                if difference < limit_parameter and difference <= len(meli_ids):
                    break
                params['offset'] += params['limit']
            except:
                _logger.error(f"Error al obtener productos: {data}")
                break
        
        new_offset = offset_parameter + len(meli_ids)
        if new_offset >= total:
            new_offset = 0
        new_total = total
        ICP.set_str('meli_local_products_search_last_offset', new_offset)
        ICP.set_str('meli_local_products_search_total', new_total)

        # Aquí aseguramos que `access_token` sigue presente en el segundo parámetro
        params = {
            'access_token': meli.access_token,  # Aseguramos que el token esté aquí también
            'include_attributes': 'all',
        }
    
        ## Convertir meli_ids en una cadena separada por comas
        #meli_ids = ','.join(meli_ids)
        #response = meli.get(
        #    f"/items?ids={meli_ids}", 
        #    params=params
        #)
        #all_items = response.json

        # 26.479: multiget deprecado por ML => meli.util.meli_items_get. Antes un 403 devolvia un dict y
        # extend() agregaba sus CLAVES como items (search_item_by_sku reventaba con item['body']).
        # Solo las que se pudieron leer: search_item_by_sku busca en body.attributes.
        for rr in self.env['meli.util'].meli_items_get(meli, meli_ids, extra='include_attributes=all',
                                                       log_tag='get_all_items_from_ML'):
            if rr.get('code') == 200 and rr.get('body'):
                all_items.append(rr)
            
        return all_items

    @staticmethod
    def search_item_by_sku(sku, all_items):
        def filter_items_by_sku(item):
            body = item['body']
            attributes = body.get('attributes', False)
            if not attributes:
                return False
            seller_sku = next((attr['value_name'] for attr in attributes if attr['id'] == 'SELLER_SKU'), '')
            return seller_sku == sku
        filtered_item = list(filter(filter_items_by_sku, all_items))
        _logger.info(f"Producto encontrado: {filtered_item}")
        return filtered_item

    def product_meli_update_local_products( self ):
        #_logger.info('company.product_meli_update_local_products() ')
        company = self.env.user.company_id
        company_domain = ['|',('company_id','=',False),('company_id','=',company.id)]
        product_obj = self.env['product.product']

        meli = self.env['meli.util'].get_new_instance(company)
        url_login_meli = meli.auth_url()

        product_ids = self.env['product.product'].search([('meli_id','!=',False)]
                                                + company_domain)
        if product_ids:
            cn = 0
            ct = len(product_ids)
            Autocommit(self, False)
            try:
                for obj in product_ids:
                    cn = cn + 1
                    #_logger.info( "Product to update: [" + str(obj.id) + "] " + str(cn)+"/"+str(ct))
                    try:
                        obj.product_meli_get_product()
                        MeliCommit( self )
                    except Exception as e:
                        _logger.info("updating product > Exception error.")
                        _logger.error(e, exc_info=True)
                        pass

            except Exception as e:
                _logger.info("product_meli_update_products > Exception error.")
                _logger.error(e, exc_info=True)
                MeliRollback( self )
                pass;

        return {}

    def product_meli_update_remote_products( self, post_new = False ):
        #_logger.info('company.product_meli_update_remote_products() ')
        company = self.env.user.company_id
        company_domain = ['|',('company_id','=',False),('company_id','=',company.id)]
        product_obj = self.env['product.product']

        meli = self.env['meli.util'].get_new_instance(company)
        url_login_meli = meli.auth_url()

        #product_ids = self.env['product.product'].search([('meli_pub','=',True),('meli_id','!=',False)])
        product_ids = self.env['product.template'].search([('meli_pub','=',True)]
                                                        + company_domain )
        #_logger.info("product_ids to update or create:" + str(product_ids))

        ret_messages = []
        if product_ids:
            for obj in product_ids:
                try:
                    post_update = company.mercadolibre_cron_post_update_products
                    updating = post_update and obj.meli_publications and len(obj.meli_publications)
                    #(obj.meli_variants_status=='active')
                    creating = post_new and ( not obj.meli_publications or ( obj.meli_publications and obj.meli_publications == '') )
                    #_logger.info(obj.name)
                    #_logger.info(obj.meli_publications)
                    #_logger.info(obj.meli_variants_status)
                    if ( updating or creating):
                        res = {}
                        if (updating):
                            #_logger.info( "Product remote update: " + str(obj.id)  )
                            res = obj.product_template_post()
                        if (creating):
                            #_logger.info( "Product remote to create: " + str(obj.id)  )
                            res = obj.with_context({'force_meli_pub': True }).product_template_post()

                        #we have a message
                        if 'res_id' in res:
                            warning = self.env["meli.warning"].browse(res["res_id"])
                            if (warning):
                                ret_messages.append( { 'obj': obj, 'message': str(warning.message)  } )

                except Exception as e:
                    _logger.info("product_meli_update_remote_products > Exception founded!")
                    _logger.info(e, exc_info=True)
                    pass;

        self.meli_send_report( ret_messages )

    def meli_send_report(self, report_messages ):
        company = self.env.user.company_id
        thread_obj = self.env['mail.thread']

        if (len(report_messages)):

            report_body = ""

            for msg in report_messages:
                report_body+= msg["obj"].name+": "+str(msg["obj"].meli_publications)+"\n"
                report_body+= "Mensaje: " + str(msg["message"]) + "\n"
                report_body+= "\n"

            post_vars = {
             'subject': "Meli Notification - Update Remote Products",
             'body': report_body,
             'partner_ids': [(3, 1)],
             'type': "notification",
             'subtype': "mt_comment"
             }

            thread_obj.message_post( **post_vars )


    def meli_import_categories(self, context=None ):
        company = self.env.user.company_id
        category_obj = self.env['mercadolibre.category']
        CATEGORY_ROOT = company.mercadolibre_category_import
        result = category_obj.import_all_categories(category_root=CATEGORY_ROOT )
        return {}


    def meli_update_remote_stock(self, meli=False):
        """
        OPTIMIZED: Uses single SQL query with NULLS FIRST ordering instead of two ORM searches.
        Uses list append + join instead of string concatenation for logs/errors.
        """
        company = self.env.user.company_id
        if not company.mercadolibre_cron_post_update_stock:
            return {}

        auto_commit = not getattr(threading.current_thread(), 'testing', False)
        topcommits = 40

        # OPTIMIZED: Single SQL query with NULLS FIRST ordering instead of two separate ORM searches
        # This is more efficient and reduces database round trips
        self.env.cr.execute("""
            SELECT id FROM product_product
            WHERE meli_pub IS TRUE
            AND meli_id LIKE 'M%%'
            AND (company_id IS NULL OR company_id = %s)
            ORDER BY meli_stock_update ASC NULLS FIRST
        """, (company.id,))
        product_ids = self.env['product.product'].browse([r[0] for r in self.env.cr.fetchall()])

        icommit = 0
        icount = 0
        maxcommits = len(product_ids)
        internals = {
            "application_id": company.mercadolibre_client_id,
            "user_id": company.mercadolibre_seller_id,
            "topic": "internal",
            "resource": "meli_update_remote_stock #"+str(maxcommits),
            "state": "PROCESSING"
        }
        noti = self.env["mercadolibre.notification"].start_internal_notification( internals )
        # OPTIMIZED: Use lists instead of string concatenation
        logs_list = []
        errors_list = []

        try:
            if auto_commit:
                MeliCommit( self )
            for obj in product_ids:
                if (obj.meli_id and icount<=topcommits):
                    # Fulfillment products: ML manages warehouse stock independently.
                    # Odoo cannot push quantity to a fulfillment publication.
                    is_fulfillment = bool(
                        obj.meli_shipping_logistic_type
                        and obj.meli_shipping_logistic_type == 'fulfillment'
                    )
                    if is_fulfillment:
                        obj.meli_stock_error = "fulfillment"
                        icount += 1
                        logs_list.append(f"{obj.default_code} {obj.meli_id}: fulfillment (skipped)")
                        continue

                    icommit+= 1
                    icount+= 1
                    try:
                        with self.env.cr.savepoint():  # un caso P6: un ítem que falla no deshace a los demás
                            resjson = obj.product_post_stock(meli=meli)
                        logs_list.append(f"{obj.default_code} {obj.meli_id}: {obj.meli_available_quantity}")

                        if "error" in resjson:
                            obj.meli_stock_error = str(resjson)
                            errors_list.append(f"{obj.default_code} {obj.meli_id} >> {resjson}")
                        else:
                            obj.meli_stock_error = str({})

                        if ( icommit==40 or icount==maxcommits or icount==topcommits ):
                            noti.processing_errors = "\n".join(errors_list)
                            noti.processing_logs = "\n".join(logs_list)
                            noti.resource = "meli_update_remote_stock #"+str(icount) +'/'+str(maxcommits)
                            icommit=0
                            if auto_commit:
                                MeliCommit( self )

                    except Exception as e:
                        if getattr(e, 'pgcode', '') in ('40001', '40P01'):
                            raise  # serialización/deadlock: que lo maneje el reintento del cron
                        _logger.info("meli_update_remote_stock > Exception founded!")
                        _logger.info(e, exc_info=True)
                        logs_list.append(f"{obj.default_code} {obj.meli_id}: {obj.meli_available_quantity}")
                        errors_list.append(f"{obj.default_code} {obj.meli_id} >> {e}")
                        # un caso P6: el savepoint del ítem ya deshizo SÓLO este ítem; los anteriores quedan registrados

            noti.resource = "meli_update_remote_stock #"+str(icount) +'/'+str(maxcommits)
            noti.stop_internal_notification(errors="\n".join(errors_list), logs="\n".join(logs_list))

            # Safety diagnostic: detect paused items with stock, drift, etc.
            try:
                self.meli_stock_diagnostic(meli=meli)
            except Exception as _diag_err:
                _logger.warning("meli_update_remote_stock > diagnostic error: %s", _diag_err)

        except Exception as e:
            _logger.info("meli_update_remote_stock > Exception founded!")
            _logger.info(e, exc_info=True)
            if auto_commit:
                self.env.cr.rollback()
            noti.stop_internal_notification(errors="\n".join(errors_list), logs="\n".join(logs_list))
            if auto_commit:
                MeliCommit( self )

        return {}

    def meli_update_remote_stock_rt(self, meli=False):
        """
        OPTIMIZED: Uses single SQL query with NULLS FIRST ordering instead of two ORM searches.
        Uses list append + join instead of string concatenation for logs/errors.
        Real-time variant for urgent stock updates.
        """
        company = self.env.user.company_id
        if not company.mercadolibre_cron_post_update_stock:
            return {}

        auto_commit = not getattr(threading.current_thread(), 'testing', False)
        topcommits = 40

        # OPTIMIZED: Single SQL query with NULLS FIRST ordering instead of two separate ORM searches
        self.env.cr.execute("""
            SELECT id FROM product_product
            WHERE meli_pub IS TRUE
            AND meli_id LIKE 'M%%'
            AND (company_id IS NULL OR company_id = %s)
            ORDER BY meli_stock_update ASC NULLS FIRST
        """, (company.id,))
        product_ids = self.env['product.product'].browse([r[0] for r in self.env.cr.fetchall()])

        icommit = 0
        icount = 0
        maxcommits = len(product_ids)
        internals = {
            "application_id": company.mercadolibre_client_id,
            "user_id": company.mercadolibre_seller_id,
            "topic": "internal",
            "resource": "meli_update_remote_stock_rt #"+str(maxcommits),
            "state": "PROCESSING"
        }
        noti = self.env["mercadolibre.notification"].start_internal_notification( internals )
        # OPTIMIZED: Use lists instead of string concatenation
        logs_list = []
        errors_list = []

        try:
            if auto_commit:
                MeliCommit( self )
            for obj in product_ids:
                if (obj.meli_id and icount<=topcommits):
                    # Fulfillment products: ML manages warehouse stock independently.
                    # Odoo cannot push quantity to a fulfillment publication.
                    is_fulfillment = bool(
                        obj.meli_shipping_logistic_type
                        and obj.meli_shipping_logistic_type == 'fulfillment'
                    )
                    if is_fulfillment:
                        obj.meli_stock_error = "fulfillment"
                        icount += 1
                        logs_list.append(f"{obj.default_code} {obj.meli_id}: fulfillment (skipped)")
                        continue

                    icommit+= 1
                    icount+= 1
                    try:
                        with self.env.cr.savepoint():  # un caso P6: un ítem que falla no deshace a los demás
                            resjson = obj.product_post_stock(meli=meli)
                        logs_list.append(f"{obj.default_code} {obj.meli_id}: {obj.meli_available_quantity}")

                        if "error" in resjson:
                            obj.meli_stock_error = str(resjson)
                            errors_list.append(f"{obj.default_code} {obj.meli_id} >> {resjson}")
                        else:
                            obj.meli_stock_error = str({})

                        if ( icommit==40 or icount==maxcommits or icount==topcommits ):
                            noti.processing_errors = "\n".join(errors_list)
                            noti.processing_logs = "\n".join(logs_list)
                            noti.resource = "meli_update_remote_stock_rt #"+str(icount) +'/'+str(maxcommits)
                            icommit=0
                            if auto_commit:
                                MeliCommit( self )

                    except Exception as e:
                        if getattr(e, 'pgcode', '') in ('40001', '40P01'):
                            raise  # serialización/deadlock: que lo maneje el reintento del cron
                        _logger.info("meli_update_remote_stock_rt > Exception founded!")
                        _logger.info(e, exc_info=True)
                        logs_list.append(f"{obj.default_code} {obj.meli_id}: {obj.meli_available_quantity}")
                        errors_list.append(f"{obj.default_code} {obj.meli_id} >> {e}")
                        # un caso P6: el savepoint del ítem ya deshizo SÓLO este ítem; los anteriores quedan registrados

            noti.resource = "meli_update_remote_stock_rt #"+str(icount) +'/'+str(maxcommits)
            noti.stop_internal_notification(errors="\n".join(errors_list), logs="\n".join(logs_list))

        except Exception as e:
            _logger.info("meli_update_remote_stock_rt > Exception founded!")
            _logger.info(e, exc_info=True)
            if auto_commit:
                self.env.cr.rollback()
            noti.stop_internal_notification(errors="\n".join(errors_list), logs="\n".join(logs_list))
            if auto_commit:
                MeliCommit( self )

        return {}

    def _meli_diag_persist_ml_status(self, pid, meli_id, ml_status, ml_qty):
        """26.87 (F3): guarda el estado/cantidad que ML acaba de devolver.

        Se escribe por SQL (no ORM) a proposito: esto corre dentro del loop del
        diagnostico, sobre hasta 100 items por corrida, y no queremos disparar
        recomputos de campos calculados ni invalidaciones caras por item. Es
        defensivo de punta a punta: si el modelo de bindings no esta instalado
        (meli_oerp solo, sin meli_oerp_multiple) o la escritura falla, el
        diagnostico sigue — nunca puede romper el cron por un dato de telemetria.
        """
        if ml_status not in ('active', 'paused', 'closed', 'under_review', 'inactive'):
            return
        # 26.371 (#caso-K21): el UPDATE va dentro de un SAVEPOINT. Este diagnostico corre a la par del
        # cron de stock, que escribe las MISMAS filas de mercadolibre_product: Postgres responde
        # 'could not serialize access due to concurrent update' (40001). Sin savepoint, el except
        # de abajo se tragaba el error pero la transaccion quedaba ABORTADA: cada consulta
        # siguiente del loop fallaba ('current transaction is aborted') y al final
        # cron_meli_stock_diagnostic descartaba la corrida entera (cliente F 2-nov: 3 de 5 corridas).
        # Con el savepoint, si choca se pierde SOLO este dato de telemetria (el push de stock lo
        # vuelve a escribir) y el diagnostico sigue.
        try:
            if 'mercadolibre.product' in self.env and meli_id:
                with self.env.cr.savepoint(flush=False):
                    self.env.cr.execute("""
                        UPDATE mercadolibre_product
                        SET meli_last_status = %s
                        WHERE conn_id = %s
                          AND (meli_last_status IS DISTINCT FROM %s)
                    """, (ml_status, meli_id, ml_status))
                    _rows = self.env.cr.rowcount
                if _rows:
                    self.env['mercadolibre.product'].invalidate_model(['meli_last_status'])
        except Exception as _st_err:
            _logger.debug("MELI_STOCK_DIAG: no se pudo persistir meli_last_status de %s: %s",
                          meli_id, _st_err)

    def _meli_stock_safety_resolver(self):
        """[caso-K11] Devuelve f(sku) -> stock de seguridad vigente para esta compania.

        El diagnostico compara contra el stock de Odoo y tiene que descontar LO MISMO que descuenta
        el envio (_meli_available_quantity); si no, reactiva o "corrige" publicaciones que el
        resguardo dejo en 0 a proposito. Desde 13-oct-2026 N sale de las REGLAS DE STOCK
        (meli_oerp.sku.rule type='stock', "Quantity Stock"; SKU exacto gana sobre '*'), con la
        misma funcion que usa el envio (meli_oerp_stock). Se consultan las reglas de la compania
        (monocuenta) y las de cada configuracion de sus cuentas (multiple) y se toma el MAYOR, para
        que el diagnostico nunca reactive algo que alguna cuenta resguarda.
        Sin meli_oerp_stock instalado (no existe el modelo) o sin reglas => 0, como antes.
        El campo mercadolibre_stock_safety_qty (26.208) ya NO se lee."""
        company = self
        _zero = lambda sku=None: 0.0
        if "meli_oerp.sku.rule" not in self.env:
            return _zero
        Rule = self.env["meli_oerp.sku.rule"]
        if not hasattr(Rule, "_meli_stock_safety_rules"):
            return _zero
        rule_sets = []
        if "mercadolibre_stock_sku_mapping" in company._fields:
            rule_sets.append(company.sudo().mercadolibre_stock_sku_mapping._meli_stock_safety_rules())
        try:
            if "mercadolibre.account" in self.env and "configuration" in self.env["mercadolibre.account"]._fields:
                accounts = self.env["mercadolibre.account"].sudo().search([("company_id", "=", company.id)])
                for cfg in accounts.mapped("configuration"):
                    if "mercadolibre_stock_sku_mapping" in cfg._fields:
                        rule_sets.append(cfg.mercadolibre_stock_sku_mapping._meli_stock_safety_rules())
        except Exception as _e:
            _logger.debug("MELI_STOCK_DIAG: no se pudieron leer las reglas de stock de las cuentas: %s", _e)
        rule_sets = [rs for rs in rule_sets if rs]
        if not rule_sets:
            return _zero
        cache = {}

        def _resolve(sku=None):
            key = (sku or "").strip()
            if key not in cache:
                cache[key] = max([0.0] + [rs._meli_stock_safety_qty_for_sku(key) for rs in rule_sets])
            return cache[key]
        return _resolve

    def _meli_stock_safety_qty(self, sku=None):
        """[caso-K11] N vigente para `sku` (ver _meli_stock_safety_resolver)."""
        return self._meli_stock_safety_resolver()(sku)

    def _meli_diag_publishable_qty(self, product, meli_id, meli, rjson):
        """[caso-K01 #caso-K12] Cantidad que PUBLICARIA el push para esta publicacion.

        Misma funcion que usa el push (_meli_available_quantity), con la configuracion de la
        cuenta de la vinculacion (si hay meli_oerp_multiple) y por lo tanto las MISMAS
        ubicaciones: la existencia en Full (MLF) no cuenta para una publicacion que no es
        Full. Incluye el stock de seguridad. El tipo logistico sale de la respuesta de ML ya
        leida (contexto meli_logistic_type_hint) para no repetir el GET.
        Devuelve None si no se pudo calcular (el diagnostico sigue como antes)."""
        try:
            config = None
            if 'mercadolibre.product' in self.env:
                bind = self.env['mercadolibre.product'].sudo().search(
                    [('product_id', '=', product.id), ('conn_id', '=', str(meli_id))], limit=1)
                account = bind and bind.connection_account
                config = (account and account.configuration) or None
            prod = product
            if isinstance(rjson, dict):
                hint = (rjson.get('shipping') or {}).get('logistic_type') or ''
                if rjson.get('user_product_id') or any(
                        isinstance(v, dict) and v.get('user_product_id') for v in (rjson.get('variations') or [])):
                    hint += '_user_product_id'
                prod = product.with_context(meli_logistic_type_hint=hint)
            try:
                qty = prod._meli_available_quantity(meli_id=meli_id, meli=meli, config=config)
            except TypeError:
                # meli_oerp sin meli_oerp_stock: la firma no tiene meli_id
                qty = prod._meli_available_quantity(meli=meli, config=config)
            return float(qty or 0.0)
        except Exception as _pq_err:
            if getattr(_pq_err, 'pgcode', '') in ('40001', '40P01'):
                raise
            _logger.warning("MELI_STOCK_DIAG: no se pudo calcular el stock publicable de %s: %s", meli_id, _pq_err)
            return None

    def _meli_diag_status_after_activate(self, meli, meli_id):
        """[caso-K01 #caso-K12] Estado REAL en ML despues de pedir la activacion: (status, sub_status).
        status=None si no se pudo verificar."""
        try:
            response = meli.get("/items/%s" % meli_id, {'access_token': meli.access_token})
            rjson = response.json() if response else {}
        except Exception as _st_err:
            if getattr(_st_err, 'pgcode', '') in ('40001', '40P01'):
                raise
            return None, []
        if not isinstance(rjson, dict) or rjson.get('error'):
            return None, []
        status = rjson.get('status')
        if not isinstance(status, str) or status.isdigit():
            return None, []
        return status, (rjson.get('sub_status') or [])

    # 26.341 (26.190 re-portado, #caso-K59 cliente Q caso-K30): presupuesto por corrida del diagnostico.
    # Antes consultaba ML item por item, sin limite, y todo dentro de UNA transaccion
    # (MeliCommit solo hace flush). Con 129 candidatos de estado local viejo la corrida
    # superaba el limite del worker, el proceso moria, se perdia TODO lo leido (incluido
    # el estado que F3 persiste para curar esos candidatos) y la siguiente volvia a morir:
    # 144 "Interrumpido" por dia desde el 12-ago, hasta que Odoo desactivo el cron solo.
    # Ahora: multiget de a 20, tope de items y de segundos por corrida (ir.config_parameter),
    # cursor que retoma donde quedo, y commit por lote cuando el llamador lo pide.
    # Se SUMA a la verificacion de #caso-K12 (stock publicable / REACTIVADA verificada): la
    # respuesta del multiget trae sub_status y variations, que esa logica necesita.
    MELI_STOCK_DIAG_MULTIGET = 20
    MELI_STOCK_DIAG_MAX_ITEMS_DEFAULT = 100
    MELI_STOCK_DIAG_TIME_BUDGET_DEFAULT = 45
    MELI_STOCK_DIAG_ATTRIBUTES = 'id,status,sub_status,available_quantity,shipping,user_product_id,variations'

    def _meli_diag_multiget(self, meli, meli_ids):
        """Lee ML de a MELI_STOCK_DIAG_MULTIGET (meli_items_get). Devuelve {meli_id: rjson}.
        Un item que ML rechaza (o un lote que falla entero) vuelve como dict de error
        {'status': <http>, 'error': ..., 'message': ...}: el diagnostico lo cuenta como
        rechazo de ML, no como "sin accion" (ver (A))."""
        out = {}
        ids = list(dict.fromkeys([str(m) for m in meli_ids if m]))
        for i in range(0, len(ids), self.MELI_STOCK_DIAG_MULTIGET):
            chunk = ids[i:i + self.MELI_STOCK_DIAG_MULTIGET]
            # 26.479: multiget deprecado por ML (403 ResourceDeprecated al azar) => meli.util.meli_items_get:
            # misma forma [{code, body}] alineada con chunk; lo que ML no sirve en lote se lee de a uno.
            try:
                data = self.env['meli.util'].meli_items_get(meli, chunk, attributes=self.MELI_STOCK_DIAG_ATTRIBUTES,
                                                            log_tag='MELI_STOCK_DIAG')
            except Exception as _mg_err:
                if getattr(_mg_err, 'pgcode', '') in ('40001', '40P01'):
                    raise
                _logger.warning("MELI_STOCK_DIAG: lectura de items fallo (%s): %s", ','.join(chunk), _mg_err)
                data = {'status': 0, 'error': 'multiget_exception', 'message': str(_mg_err)[:120]}
            if isinstance(data, list):
                by_id = {}
                for entry in data:
                    entry = entry if isinstance(entry, dict) else {}
                    body = entry.get('body') if isinstance(entry.get('body'), dict) else {}
                    if body.get('id'):
                        by_id[str(body.get('id'))] = entry
                for pos, mid in enumerate(chunk):
                    # ML devuelve en el mismo orden; si el body trae id se usa el id (mas seguro).
                    entry = by_id.get(mid) or (data[pos] if pos < len(data) and isinstance(data[pos], dict) else {})
                    body = entry.get('body') if isinstance(entry.get('body'), dict) else {}
                    code = entry.get('code')
                    if code == 200 and body:
                        out[mid] = body
                    else:
                        out[mid] = {'status': int(code) if str(code or '').isdigit() else 0,
                                    'error': str(body.get('error') or 'http_%s' % code),
                                    'message': str(body.get('message') or '')[:120]}
            else:
                err = data if isinstance(data, dict) else {}
                for mid in chunk:
                    out[mid] = {'status': err.get('status') or 0,
                                'error': str(err.get('error') or 'multiget_sin_respuesta'),
                                'message': str(err.get('message') or '')[:120]}
        return out

    def meli_stock_diagnostic(self, meli=False, reactivate=None, commit_batches=False):
        """
        Diagnostic safety check: compare Odoo stock vs ML stock for all published products.
        Runs at the end of each stock cron cycle. Detects and corrects:

        - Items paused in ML but with available stock in Odoo (reactivates them).
        - Items active in ML with quantity=0 and stock available in Odoo (pushes correction).
        - Stock drift: Odoo meli_available_quantity differs from ML's available_quantity.

        Does NOT make API calls per-product — reuses the stored meli_available_quantity
        and triggers product_post_stock only for products needing correction.
        Posts a summary to the mercadolibre.account chatter when meli_cron_log_chatter=True.
        """
        import time as _time
        t_diag_start = _time.time()

        company = self if self and self._name == 'res.company' and self.id else self.env.user.company_id
        # un caso P7: pausar/despausar es decisión comercial — el modo lo elige la cuenta (multiple lo pasa) o la compañía.
        reactivate = reactivate or company.mercadolibre_stock_diag_reactivate or 'all'
        if not company.mercadolibre_cron_post_update_stock:
            return {}

        _logger.info("MELI_STOCK_DIAG: starting diagnostic for company %s", company.name)

        auto_commit = not getattr(threading.current_thread(), 'testing', False)

        # Check if chatter logging is enabled
        chatter_log = False
        chatter_account = False
        if 'mercadolibre.account' in self.env:
            chatter_account = self.env['mercadolibre.account'].sudo().search([
                ('company_id', '=', company.id),
                ('meli_cron_log_chatter', '=', True),
            ], limit=1)
            chatter_log = bool(chatter_account)

        # Load published products with available stock in a single SQL query.
        # company_id lives on product_template, so we JOIN it.
        # qty_on_hand comes from stock_quant (internal, unreserved) — much faster
        # than ORM browse() for virtual_available which triggers expensive recompute.
        self.env.cr.execute("""
            SELECT pp.id, pp.default_code, pp.meli_id, pp.meli_available_quantity,
                   COALESCE(sq.avail_qty, 0) AS qty_on_hand,
                   pp.meli_shipping_logistic_type
            FROM product_product pp
            JOIN product_template pt ON pt.id = pp.product_tmpl_id
            LEFT JOIN (
                SELECT sq.product_id,
                       SUM(GREATEST(sq.quantity - sq.reserved_quantity, 0)) AS avail_qty
                FROM stock_quant sq
                JOIN stock_location sl ON sl.id = sq.location_id
                WHERE sl.usage = 'internal' AND sl.active IS TRUE
                GROUP BY sq.product_id
            ) sq ON sq.product_id = pp.id
            WHERE pp.meli_pub IS TRUE
            AND pp.meli_id LIKE 'M%%'
            AND (pt.company_id IS NULL OR pt.company_id = %s)
            AND (pp.meli_shipping_logistic_type IS NULL OR pp.meli_shipping_logistic_type != 'fulfillment')
        """, (company.id,))
        rows = self.env.cr.fetchall()
        # [caso-K11] el stock de Odoo se compara YA descontado el stock de seguridad (mismo calculo que el envio),
        # por SKU segun las reglas de stock de la configuracion.
        _safety_for = company._meli_stock_safety_resolver()

        reactivate_candidates = []        # (id, sku, meli_id, odoo_qty, meli_qty)
        drift_candidates = []             # (id, sku, meli_id, odoo_qty, meli_qty)
        fulfillment_user_candidates = []  # fulfillment_user_product_id items with Odoo stock
        actions_taken = []                # human-readable lines for chatter summary
        checked_items_log = []            # per-item detail for chatter debug
        # (A) un cliente, 19-ago-2026 — contadores para que la corrida pueda DECIR por que
        # no hizo nada. Antes el unico resultado observable era "0 acciones" y el cron lo
        # reportaba como exito. [[cero-resultados-no-distingue-falla-de-nada-que-hacer]]
        api_errors = 0                    # respuestas de ERROR de ML (403/401/404/5xx)
        api_errors_by_status = {}         # {status_http: cantidad}
        items_checked_ok = 0              # items que ML contesto de verdad

        for row in rows:
            pid, sku, meli_id, meli_qty, odoo_qty, logistic_type = row
            odoo_qty = max((odoo_qty or 0.0) - _safety_for(sku), 0.0)
            meli_qty = meli_qty or 0

            # fulfillment_user_product_id items: stored meli_qty reflects meli_facility
            # (ML-managed) not selling_address (Odoo-managed). Check them via API separately.
            if logistic_type == 'fulfillment_user_product_id' and odoo_qty > 0:
                fulfillment_user_candidates.append((pid, sku, meli_id, odoo_qty, meli_qty))
            # Drift: Odoo has more stock than last synced to ML
            elif odoo_qty > 0 and meli_qty == 0:
                reactivate_candidates.append((pid, sku, meli_id, odoo_qty, meli_qty))
            elif abs(odoo_qty - meli_qty) > 1:
                drift_candidates.append((pid, sku, meli_id, odoo_qty, meli_qty))

        # Also check products that have meli_last_status='paused' stored
        # (via mercadolibre.product if available) and have Odoo stock > 0.
        # These are missed by the qty-only check above when meli_available_quantity > 0.
        paused_with_stock_missed = []
        if 'mercadolibre.product' in self.env:
            try:
                self.env.cr.execute("""
                    SELECT mp.product_id, pp.default_code, mp.conn_id,
                           pp.meli_available_quantity,
                           COALESCE(sq.avail_qty, 0) AS qty_on_hand
                    FROM mercadolibre_product mp
                    JOIN product_product pp ON pp.id = mp.product_id
                    JOIN product_template pt ON pt.id = pp.product_tmpl_id
                    LEFT JOIN (
                        SELECT sq.product_id,
                               SUM(GREATEST(sq.quantity - sq.reserved_quantity, 0)) AS avail_qty
                        FROM stock_quant sq
                        JOIN stock_location sl ON sl.id = sq.location_id
                        WHERE sl.usage = 'internal' AND sl.active IS TRUE
                        GROUP BY sq.product_id
                    ) sq ON sq.product_id = pp.id
                    WHERE mp.meli_last_status = 'paused'
                      AND COALESCE(sq.avail_qty, 0) > 0
                      AND (pt.company_id IS NULL OR pt.company_id = %s)
                      AND mp.conn_id IS NOT NULL
                      AND mp.conn_id LIKE 'M%%'
                      AND (pp.meli_shipping_logistic_type IS NULL OR pp.meli_shipping_logistic_type != 'fulfillment')
                    ORDER BY qty_on_hand DESC
                    LIMIT 100
                """, (company.id,))
                for pid2, sku2, meli_id2, meli_qty2, odoo_qty2 in self.env.cr.fetchall():
                    odoo_qty2 = max((odoo_qty2 or 0.0) - _safety_for(sku2), 0.0)
                    if odoo_qty2 <= 0:
                        # [caso-K11] todo su stock esta resguardado por la regla: nada que reactivar
                        continue
                    # Skip if already in reactivate_candidates or fulfillment_user_candidates
                    already = (
                        any(r[2] == meli_id2 for r in reactivate_candidates)
                        or any(r[2] == meli_id2 for r in fulfillment_user_candidates)
                    )
                    if not already:
                        paused_with_stock_missed.append((pid2, sku2, meli_id2, odoo_qty2, meli_qty2 or 0))
            except Exception as _mp_err:
                _logger.debug("MELI_STOCK_DIAG: mercadolibre.product paused check failed: %s", _mp_err)

        # Log drift summary
        if drift_candidates:
            _logger.warning(
                "MELI_STOCK_DIAG: %d products with stock drift (Odoo≠ML):\n%s",
                len(drift_candidates),
                "\n".join(
                    f"  [{sku}] {mid}: Odoo={oq:.0f} ML={mq}"
                    for _, sku, mid, oq, mq in drift_candidates
                )
            )

        # Reactivate candidates: Odoo has stock but ML has 0 (possibly paused)
        all_to_check = list(reactivate_candidates) + [
            (pid, sku, meli_id, odoo_qty, meli_qty)
            for pid, sku, meli_id, odoo_qty, meli_qty in paused_with_stock_missed
        ] + fulfillment_user_candidates

        diag_run = {'done': 0, 'last': '', 'stopped': False}  # 26.341 presupuesto
        if all_to_check:
            _logger.warning(
                "MELI_STOCK_DIAG: %d products to check (reactivate_candidates=%d, paused_missed=%d, fulfillment_user=%d)",
                len(all_to_check), len(reactivate_candidates), len(paused_with_stock_missed),
                len(fulfillment_user_candidates)
            )
            if not meli:
                # OJO (multi-cuenta): con meli_oerp_multiple instalado
                # get_new_instance(company) IGNORA la company cuando no se le pasa `account`
                # y resuelve por env.user.company_ids quedandose con la ULTIMA conectada.
                # Es decir: este fallback puede consultar los items de esta company con el
                # token de OTRA cuenta y devolver 403 en todo. Los llamadores multi-cuenta
                # DEBEN pasar `meli=` ya resuelto para la cuenta correcta
                # (ver cron_meli_stock_diagnostic en meli_oerp_multiple).
                meli = self.env['meli.util'].get_new_instance(company)

            # 26.341 — cola ordenada por meli_id que arranca DESPUES del cursor de la
            # corrida anterior (y da la vuelta), acotada por items y por segundos.
            _ICP = self.env['ir.config_parameter'].sudo()
            # Odoo 20 reemplazo get_param/set_param por get_str/set_str.
            _icp_get = getattr(_ICP, 'get_str', None) or _ICP.get_param
            _icp_set = getattr(_ICP, 'set_str', None) or _ICP.set_param

            def _diag_int_param(key, default):
                try:
                    return int(_icp_get(key) or default)
                except (TypeError, ValueError):
                    return default
            _diag_max_items = _diag_int_param('meli_stock_diag_max_items', self.MELI_STOCK_DIAG_MAX_ITEMS_DEFAULT)
            _diag_budget = _diag_int_param('meli_stock_diag_time_budget', self.MELI_STOCK_DIAG_TIME_BUDGET_DEFAULT)
            _diag_cursor_key = 'meli_stock_diag_cursor.%s.%s' % (company.id, getattr(meli, 'seller_id', '') or '')
            _diag_cursor = _icp_get(_diag_cursor_key) or ''
            _diag_sorted = sorted(all_to_check, key=lambda r: (str(r[2]), r[0]))
            _diag_queue = ([r for r in _diag_sorted if str(r[2]) > _diag_cursor]
                           + [r for r in _diag_sorted if str(r[2]) <= _diag_cursor])

            # En tests no se commitea (16-18 marcan el hilo con .testing; 19+ usan
            # odoo.modules.module.current_test).
            from odoo.modules import module as _odoo_module
            _diag_can_commit = auto_commit and not getattr(_odoo_module, 'current_test', False)

            def _diag_checkpoint(finished):
                # Guarda el avance. Con commit_batches el lote queda COMMITEADO: si el
                # worker muere despues, lo leido (F3) y lo corregido no se pierde y la
                # proxima corrida retoma desde aca. Sin commit_batches: flush, como antes.
                _icp_set(_diag_cursor_key, '' if finished else diag_run['last'])
                if commit_batches and _diag_can_commit:
                    self.env.cr.commit()
                elif auto_commit:
                    MeliCommit(self)

            def _diag_iter_batches():
                pos = 0
                while pos < len(_diag_queue):
                    room = _diag_max_items - diag_run['done']
                    if room <= 0 or (diag_run['done'] and (_time.time() - t_diag_start) >= _diag_budget):
                        diag_run['stopped'] = True
                        break
                    batch = _diag_queue[pos:pos + min(self.MELI_STOCK_DIAG_MULTIGET, room)]
                    bodies = self._meli_diag_multiget(meli, [r[2] for r in batch])
                    for r in batch:
                        # Corte por tiempo tambien dentro del lote (las reactivaciones hacen
                        # PUTs), nunca partiendo en dos un mismo meli_id.
                        if (str(r[2]) != diag_run['last'] and diag_run['done']
                                and (_time.time() - t_diag_start) >= _diag_budget):
                            diag_run['stopped'] = True
                            break
                        yield r + (bodies.get(str(r[2])),)
                        diag_run['done'] += 1
                        diag_run['last'] = str(r[2])
                        pos += 1
                    if diag_run['stopped']:
                        break
                    _diag_checkpoint(False)
                _diag_checkpoint(not diag_run['stopped'] and pos >= len(_diag_queue))

            for pid, sku, meli_id, odoo_qty, meli_qty, rjson in _diag_iter_batches():
                item_log = f"[{sku}] {meli_id} Odoo={odoo_qty:.0f} stored_qty={meli_qty}"
                try:
                    if not rjson:
                        checked_items_log.append(f"⚠️ {item_log} → sin respuesta ML")
                        continue

                    # (A) un cliente, 19-ago-2026 — UNA RESPUESTA DE ERROR DE ML NO ES "SIN ACCION".
                    # `meli.get()` devuelve SIEMPRE el objeto API (truthy), asi que el guard
                    # `if not response` de arriba no se dispara nunca. El body de error de ML llega
                    # como {'message':..., 'error':'forbidden', 'status':403, 'cause':[...]}: ml_status
                    # valia 403 (int), no matcheaba ninguna rama ('paused'/'active') y caia en el
                    # `else` final anotandose como "sin accion (status=403)". Con la cuenta equivocada
                    # TODAS las publicaciones daban 403 y la corrida terminaba en success con 0
                    # procesados -- verde que no hizo nada. En una respuesta buena `status` es un
                    # STRING ('active'/'paused'/...), por eso alcanza con distinguir el tipo.
                    _err_status = rjson.get('status') if isinstance(rjson, dict) else None
                    # ML devuelve el status como int y, segun el endpoint, como string de digitos
                    # (por eso connection_binding hace int(fetch_status) cuando isdigit()). En una
                    # respuesta BUENA `status` es 'active'/'paused'/'closed'/... — nunca numerico,
                    # asi que normalizar el string de digitos no puede confundir un item sano.
                    if isinstance(_err_status, str) and _err_status.isdigit():
                        _err_status = int(_err_status)
                    _err_code = (isinstance(rjson, dict) and str(rjson.get('error') or '')) or ''
                    if (isinstance(_err_status, int) and _err_status >= 400) or _err_code:
                        api_errors += 1
                        _st_key = _err_status if isinstance(_err_status, int) else 0
                        api_errors_by_status[_st_key] = api_errors_by_status.get(_st_key, 0) + 1
                        _msg_err = str(rjson.get('message') or '')[:120] if isinstance(rjson, dict) else ''
                        _logger.warning(
                            "MELI_STOCK_DIAG: [%s] %s -> ML respondio ERROR status=%s error=%s %s",
                            sku, meli_id, _err_status, _err_code, _msg_err
                        )
                        checked_items_log.append(
                            f"⛔ {item_log} → ML ERROR {_err_status} {_err_code} {_msg_err}"
                        )
                        continue

                    items_checked_ok += 1
                    ml_status = rjson.get('status', 'unknown')
                    ml_qty = rjson.get('available_quantity', 0)
                    _logger.warning(
                        "MELI_STOCK_DIAG: [%s] %s → ML status=%s ML_qty=%d Odoo_qty=%.0f",
                        sku, meli_id, ml_status, ml_qty, odoo_qty
                    )
                    item_log += f" → ML:{ml_status} ML_qty={ml_qty}"
                    ml_logistic = rjson.get('shipping', {}).get('logistic_type', '')
                    ml_user_product_id = rjson.get('user_product_id')
                    # fulfillment_user_product_id: logistic_type='fulfillment' AND user_product_id set
                    is_fulfillment_user = bool(ml_user_product_id and ml_logistic == 'fulfillment')

                    # 26.87 (F3): PERSISTIR el estado que acabamos de leer de ML.
                    # Antes se leia, se logueaba y se tiraba. Como meli_last_status
                    # solo se refresca en el push de stock, y las publicaciones que
                    # nunca entran a la cola nunca se pushean, el campo se quedaba
                    # congelado por meses: en una cuenta real habia 994 marcadas
                    # 'paused' que en ML estaban ACTIVAS. Eso ensucia este mismo
                    # diagnostico (falsos "pausadas con stock = perdida de ventas")
                    # y quema ~100 llamadas API cada 30 min sobre items sanos.
                    # Costo: 0 llamadas extra — la respuesta ya la tenemos en la mano.
                    self._meli_diag_persist_ml_status(pid, meli_id, ml_status, ml_qty)

                    if ml_status == 'paused' and odoo_qty > 0:
                        # Skip only pure ML-managed fulfillment (no user_product_id — ML controls stock)
                        if ml_logistic == 'fulfillment' and not ml_user_product_id:
                            checked_items_log.append(f"⏭ {item_log} → paused pero FULFILLMENT ML puro (skip)")
                            continue
                        # 26.371 (#caso-K21): KIT de ML (tag 'bundle'): el stock lo calcula ML con los componentes y
                        # rechaza el PUT; reactivarlo desde acá no tiene efecto y deja un error por corrida.
                        if 'bundle' in (rjson.get('tags') or []):
                            checked_items_log.append(f"⏭ {item_log} → paused, KIT de ML (stock por componentes, skip)")
                            continue
                        _ml_sub = rjson.get('sub_status') or []
                        if reactivate == 'never' or (reactivate == 'out_of_stock' and 'out_of_stock' not in _ml_sub):
                            _logger.info("MELI_STOCK_DIAG: NO reactiva [%s] %s (paused, sub_status=%s, modo=%s)", sku, meli_id, _ml_sub, reactivate)
                            actions_taken.append(f"⏭ NO REACTIVA [{sku}] {meli_id} — pausada (sub_status={_ml_sub}), modo={reactivate}")
                            checked_items_log.append(f"⏭ {item_log} → paused, NO se reactiva (modo={reactivate}, sub_status={_ml_sub})")
                            continue
                        product = self.env['product.product'].browse(pid)
                        # [caso-K01 #caso-K12] El SQL de arriba suma TODAS las ubicaciones internas (Full incluida),
                        # pero el push publica solo las de la configuracion. Si lo publicable es 0, activar
                        # no sirve: ML la vuelve a pausar y esto se repetia cada 30 min anotando REACTIVADA.
                        _publishable = self._meli_diag_publishable_qty(product, meli_id, meli, rjson)
                        if _publishable is not None and _publishable <= 0:
                            _logger.info(
                                "MELI_STOCK_DIAG: NO reactiva [%s] %s — Odoo=%.0f pero stock publicable=%.0f",
                                sku, meli_id, odoo_qty, _publishable
                            )
                            checked_items_log.append(
                                f"⏭ {item_log} → paused, NO se reactiva: stock publicable={_publishable:.0f} "
                                f"(la existencia esta en ubicaciones de las que no publica, p.ej. Full)"
                            )
                            continue
                        if not product.meli_update_stock_blocked and not product.product_tmpl_id.meli_update_stock_blocked:
                            _logger.warning(
                                "MELI_STOCK_DIAG: REACTIVATING [%s] %s (paused + Odoo_qty=%.0f)",
                                sku, meli_id, odoo_qty
                            )
                            # MEJORA #2: push stock first, then reactivate status EXPLICITLY.
                            # ML status confirmed 'paused' via the LIVE API above, so we set
                            # status=active directly instead of relying on product_post_stock's
                            # gate on the LOCAL meli_status field, which can be stale='active'
                            # when ML auto-paused the item for out_of_stock (that gate would then
                            # push qty but leave the publication paused). Respects
                            # meli_update_stock_blocked (already checked above). Idempotent:
                            # PUT status=active on an already-active item is harmless.
                            product.product_post_stock(meli=meli)
                            try:
                                product.product_meli_status_active(meli=meli)
                                # [caso-K01 #caso-K12] Se anota REACTIVADA solo si ML la muestra activa.
                                _after, _after_sub = self._meli_diag_status_after_activate(meli, meli_id)
                                if _after:
                                    self._meli_diag_persist_ml_status(pid, meli_id, _after, ml_qty)
                                if _after == 'active':
                                    actions_taken.append(f"✅ REACTIVADA [{sku}] {meli_id} — paused + Odoo={odoo_qty:.0f} (status=active verificado)")
                                    checked_items_log.append(f"✅ {item_log} → REACTIVADA (status=active verificado)")
                                elif _after:
                                    _logger.warning(
                                        "MELI_STOCK_DIAG: NO QUEDO ACTIVA [%s] %s — se pidio activar y ML sigue status=%s sub_status=%s",
                                        sku, meli_id, _after, _after_sub
                                    )
                                    actions_taken.append(f"⚠️ NO QUEDÓ ACTIVA [{sku}] {meli_id} — se pidió activar y ML sigue status={_after} sub_status={_after_sub}")
                                    checked_items_log.append(f"⚠️ {item_log} → se pidió activar, ML sigue {_after} {_after_sub}")
                                else:
                                    actions_taken.append(f"❔ ACTIVACIÓN SIN VERIFICAR [{sku}] {meli_id} — no se pudo releer el estado en ML")
                                    checked_items_log.append(f"❔ {item_log} → activación pedida, estado en ML sin verificar")
                            except Exception as _act_err:
                                if getattr(_act_err, 'pgcode', '') in ('40001', '40P01'):
                                    raise
                                _logger.warning(
                                    "MELI_STOCK_DIAG: explicit activate failed [%s] %s: %s — stock pushed anyway",
                                    sku, meli_id, _act_err
                                )
                                actions_taken.append(f"⚠️ REACTIVADA parcial [{sku}] {meli_id} — stock ok, activate error: {_act_err}")
                                checked_items_log.append(f"⚠️ {item_log} → stock ok pero activate error: {_act_err}")
                            if auto_commit:
                                MeliCommit(self)
                        else:
                            _logger.warning(
                                "MELI_STOCK_DIAG: SKIP reactivate [%s] %s — meli_update_stock_blocked=True",
                                sku, meli_id
                            )
                            actions_taken.append(f"⏭ SKIP [{sku}] {meli_id} — paused pero blocked")
                            checked_items_log.append(f"⏭ {item_log} → paused pero BLOCKED")
                    elif ml_status == 'active' and ml_qty > 0 and meli_qty == 0:
                        # Publication is active and ML has stock — our stored qty is stale.
                        _logger.warning(
                            "MELI_STOCK_DIAG: STALE QTY [%s] %s — ML active, ML_qty=%d, updating meli_available_quantity",
                            sku, meli_id, ml_qty
                        )
                        try:
                            # 26.371 (#caso-K21): savepoint — mismo caso que _meli_diag_persist_ml_status:
                            # un 40001 contra el cron de stock no puede dejar abortada la transaccion.
                            with self.env.cr.savepoint(flush=False):
                                self.env.cr.execute(
                                    "UPDATE product_product SET meli_available_quantity = %s WHERE id = %s",
                                    (ml_qty, pid)
                                )
                            self.env['product.product'].invalidate_model(['meli_available_quantity'])
                            actions_taken.append(f"🔄 QTY STALE [{sku}] {meli_id} — qty actualizada 0→{ml_qty} (Odoo←ML)")
                            checked_items_log.append(f"🔄 {item_log} → qty stale actualizada a {ml_qty}")
                            if auto_commit:
                                MeliCommit(self)
                        except Exception as _upd_err:
                            _logger.warning("MELI_STOCK_DIAG: error updating stale qty [%s]: %s", sku, _upd_err)
                            actions_taken.append(f"❌ ERROR stale qty [{sku}] {meli_id}: {_upd_err}")
                            checked_items_log.append(f"❌ {item_log} → error stale qty")
                    elif ml_status == 'active' and ml_qty == 0 and odoo_qty > 0:
                        is_fulfillment = False
                        try:
                            product_chk = self.env['product.product'].browse(pid)
                            is_fulfillment = bool(
                                product_chk.meli_shipping_logistic_type
                                and product_chk.meli_shipping_logistic_type == 'fulfillment'
                            )
                        except Exception:
                            pass
                        if is_fulfillment:
                            checked_items_log.append(f"⏭ {item_log} → fulfillment skip")
                        else:
                            _logger.warning(
                                "MELI_STOCK_DIAG: PUSH CORRECTION [%s] %s (active, ML_qty=0, Odoo=%.0f)",
                                sku, meli_id, odoo_qty
                            )
                            product = self.env['product.product'].browse(pid)
                            product.product_post_stock(meli=meli)
                            actions_taken.append(f"📤 PUSH CORRECCIÓN [{sku}] {meli_id} — active+ML_qty=0, Odoo={odoo_qty:.0f}")
                            checked_items_log.append(f"📤 {item_log} → push corrección")
                            if auto_commit:
                                MeliCommit(self)
                    elif is_fulfillment_user and ml_status == 'active' and odoo_qty > 0:
                        # fulfillment_user_product_id: check pushable locations (selling_address +
                        # seller_warehouse) via /user-products/{id}/stock. meli_available_quantity
                        # on the item reflects the sum including meli_facility (ML-managed), so we
                        # must read each location separately to detect drift in the pushable portion.
                        try:
                            sa_resp = meli.get(
                                "/user-products/%s/stock" % str(ml_user_product_id),
                                {'access_token': meli.access_token}
                            )
                            sa_json = sa_resp.json() if sa_resp else {}
                            sa_locations = sa_json.get('locations') or []
                            _PUSHABLE = ('selling_address', 'seller_warehouse')
                            pushable_qty = 0
                            loc_detail = []
                            for _loc in sa_locations:
                                _ltype = _loc.get('type', '')
                                _lqty = _loc.get('quantity', 0)
                                if _ltype in _PUSHABLE:
                                    pushable_qty += _lqty
                                loc_detail.append(f"{_ltype}={_lqty}")
                            loc_str = " / ".join(loc_detail) if loc_detail else "sin_ubicaciones"
                            _logger.warning(
                                "MELI_STOCK_DIAG: FULFILLMENT_USER [%s] %s → %s pushable=%d Odoo=%.0f",
                                sku, meli_id, loc_str, pushable_qty, odoo_qty
                            )
                            if pushable_qty < odoo_qty:
                                product = self.env['product.product'].browse(pid)
                                if not product.meli_update_stock_blocked and not product.product_tmpl_id.meli_update_stock_blocked:
                                    _logger.warning(
                                        "MELI_STOCK_DIAG: PUSH FULFILLMENT_USER [%s] %s (pushable=%d < Odoo=%.0f, delta=%d)",
                                        sku, meli_id, pushable_qty, odoo_qty, int(odoo_qty - pushable_qty)
                                    )
                                    product.product_post_stock(meli=meli)
                                    actions_taken.append(
                                        f"📤 PUSH FULFILLMENT_USER [{sku}] {meli_id} — {loc_str} pushable={pushable_qty} < Odoo={odoo_qty:.0f} (delta={int(odoo_qty-pushable_qty)})"
                                    )
                                    checked_items_log.append(
                                        f"📤 {item_log} → fulfillment_user {loc_str} pushable={pushable_qty} < Odoo={odoo_qty:.0f}, push"
                                    )
                                    if auto_commit:
                                        MeliCommit(self)
                                else:
                                    checked_items_log.append(
                                        f"⏭ {item_log} → fulfillment_user pushable={pushable_qty} < Odoo={odoo_qty:.0f} pero BLOCKED"
                                    )
                            else:
                                checked_items_log.append(
                                    f"ℹ️ {item_log} → fulfillment_user {loc_str} pushable={pushable_qty} (ok)"
                                )
                        except Exception as _sa_err:
                            if getattr(_sa_err, 'pgcode', '') in ('40001', '40P01'):
                                raise  # serialization error — propagate to outer handler
                            _logger.warning("MELI_STOCK_DIAG: error checking fulfillment_user stock [%s] %s: %s", sku, meli_id, _sa_err)
                            checked_items_log.append(f"❌ {item_log} → error fulfillment_user stock: {_sa_err}")
                    else:
                        # No action needed — log for visibility
                        checked_items_log.append(f"ℹ️ {item_log} → sin acción (status={ml_status})")

                except Exception as e:
                    if getattr(e, 'pgcode', '') in ('40001', '40P01'):
                        _logger.warning(
                            "MELI_STOCK_DIAG: serialization error on [%s] %s — aborting loop: %s",
                            sku, meli_id, e
                        )
                        raise  # propagate to cron_meli_stock_diagnostic's savepoint handler
                    _logger.warning("MELI_STOCK_DIAG: error checking [%s] %s: %s", sku, meli_id, e)
                    actions_taken.append(f"❌ ERROR [{sku}] {meli_id}: {e}")
                    checked_items_log.append(f"❌ {item_log} → error: {e}")

        _diag_done = diag_run['done']
        _diag_deferred = (len(all_to_check) - _diag_done) if all_to_check else 0
        if _diag_deferred:
            _logger.warning(
                "MELI_STOCK_DIAG: presupuesto agotado — revisadas %d de %d, %d quedan para la proxima corrida (cursor=%s)",
                _diag_done, len(all_to_check), _diag_deferred, diag_run['last'])
        t_diag_elapsed = _time.time() - t_diag_start
        _logger.info(
            "MELI_STOCK_DIAG: done in %.2fs — total=%d reactivate=%d paused_missed=%d fulfillment_user=%d drift=%d actions=%d checked=%d ok=%d api_errors=%d",
            t_diag_elapsed, len(rows), len(reactivate_candidates), len(paused_with_stock_missed),
            len(fulfillment_user_candidates), len(drift_candidates), len(actions_taken), len(checked_items_log),
            items_checked_ok, api_errors
        )

        # (A) un cliente — el resultado tiene que poder EXPLICARSE, no solo contarse.
        # Si se consultaron items y ML rechazo todos (o casi), la corrida NO es exitosa:
        # el llamador (cron_meli_stock_diagnostic) usa diag_state/diag_message para
        # marcarla 'warning' con el motivo en vez de dejar un verde vacio.
        _api_err_txt = ""
        if api_errors_by_status:
            _api_err_txt = " (" + ", ".join(
                "%s×%d" % (_k or "sin status", _v)
                for _k, _v in sorted(api_errors_by_status.items(), key=lambda kv: -kv[1])
            ) + ")"
        diag_state = 'success'
        diag_message = None
        if api_errors:
            diag_state = 'warning'
            _forbidden = api_errors_by_status.get(403, 0) + api_errors_by_status.get(401, 0)
            diag_message = (
                "%d de %d publicaciones consultadas fueron RECHAZADAS por MercadoLibre%s. "
                "%sNo se hizo ninguna correccion sobre ellas."
            ) % (
                api_errors, api_errors + items_checked_ok, _api_err_txt,
                ("403/401: la cuenta con la que se consulto no es la duena de esas publicaciones "
                 "(revisar que cada cuenta se consulte con SU token). " if _forbidden else ""),
            )
            _logger.warning("MELI_STOCK_DIAG: %s", diag_message)

        if chatter_log and chatter_account:
            from datetime import datetime as _dt
            drift_lines = "".join(
                f"<li>[{sku}] {mid}: Odoo={oq:.0f} → stored={mq}</li>"
                for _, sku, mid, oq, mq in drift_candidates[:20]
            )
            if len(drift_candidates) > 20:
                drift_lines += f"<li>... y {len(drift_candidates) - 20} más</li>"

            checked_lines = "".join(f"<li>{a}</li>" for a in checked_items_log) or "<li>Ninguno revisado via API</li>"
            actions_lines = "".join(f"<li>{a}</li>" for a in actions_taken) or "<li>Sin acciones</li>"

            # Summary header color: red if paused_with_stock exist and no reactivations
            header_color = "#e8f4fd"
            border_color = "#17a2b8"
            if paused_with_stock_missed and not any("REACTIVADA" in a for a in actions_taken):
                header_color = "#fff3cd"
                border_color = "#ffc107"

            chatter_body = f"""
<div style="font-family: monospace; font-size: 12px; background: {header_color}; padding: 10px; border-radius: 5px; border-left: 4px solid {border_color};">
<b>🩺 STOCK DIAGNOSTIC</b> — {_dt.now().strftime('%H:%M:%S')} ({t_diag_elapsed:.1f}s)<br/>
<b>Publicaciones analizadas (SQL):</b> {len(rows)} &nbsp;|&nbsp;
<b>Con qty=0 en Odoo (candidatos):</b> {len(reactivate_candidates)} &nbsp;|&nbsp;
<b>Pausadas con stock no detectadas por qty:</b> {len(paused_with_stock_missed)}<br/>
<b>Fulfillment_user con stock (selling_addr check):</b> {len(fulfillment_user_candidates)} &nbsp;|&nbsp;
<b>Drift:</b> {len(drift_candidates)} &nbsp;|&nbsp;
<b>Revisadas via API ML:</b> {len(checked_items_log)} &nbsp;|&nbsp;
<b>Rechazadas por ML:</b> {api_errors}{_api_err_txt} &nbsp;|&nbsp;
<b>Acciones:</b> {len(actions_taken)} &nbsp;|&nbsp;
<b>Pendientes para la próxima corrida:</b> {_diag_deferred}
<hr/><b>Detalle items revisados via API:</b><ul>{checked_lines}</ul>
{f'<hr/><b>Acciones ejecutadas:</b><ul>{actions_lines}</ul>' if actions_taken else ''}
{f'<hr/><b>Drift (Odoo stored ≠ Odoo actual):</b><ul>{drift_lines}</ul>' if drift_candidates else ''}
</div>"""
            try:
                with self.env.registry.cursor() as _chat_cr:
                    _chat_env = self.env(cr=_chat_cr)
                    _chat_env['mercadolibre.account'].browse(chatter_account.id).message_post(
                        body=Markup(chatter_body), subtype_xmlid='mail.mt_note'
                    )
                    _chat_cr.commit()
            except Exception as _chat_err:
                _logger.warning("MELI_STOCK_DIAG: chatter post failed: %s", _chat_err)

        return {
            'reactivate_candidates': len(reactivate_candidates),
            'drift_candidates': len(drift_candidates),
            'actions_taken': len(actions_taken),
            'elapsed_seconds': round(t_diag_elapsed, 2),
            # (A) un cliente — claves NUEVAS (aditivas, no rompen llamadores viejos):
            # con esto el cron puede reportar por que una corrida no hizo nada.
            'items_to_check': len(all_to_check),
            # 26.341 — presupuesto por corrida: cuantas se revisaron y cuantas quedan.
            'items_processed': _diag_done,
            'items_deferred': _diag_deferred,
            'items_checked_ok': items_checked_ok,
            'api_errors': api_errors,
            'api_errors_by_status': api_errors_by_status,
            'diag_state': diag_state,
            'diag_message': diag_message,
        }

    def meli_update_remote_price(self, meli=False):
        company = self.env.user.company_id
        company_domain = ['|',('company_id','=',False),('company_id','=',company.id)]
        if (company.mercadolibre_cron_post_update_price):
            auto_commit = not getattr(threading.current_thread(), 'testing', False)
            #product_ids = self.env['product.product'].search([('meli_pub','=',True),('meli_id','!=',False),
            #                                                  '|',('company_id','=',False),('company_id','=',company.id)])

            product_ids_null = self.env['product.product'].search([
                ('meli_pub','=',True),
                ('meli_id','like','M%'),
                ('meli_price_update','=',False)]
                + company_domain, order='id asc')
            product_ids_not_null = self.env['product.product'].search([
                ('meli_pub','=',True),
                ('meli_id','like','M%'),
                ('meli_price_update','!=',False)]
                + company_domain, order='meli_price_update asc')
            product_ids = product_ids_null + product_ids_not_null

            #_logger.info("product_ids price to update:" + str(product_ids))
            #_logger.info("updating price #" + str(len(product_ids)) + " on " + str(company.name))

            icommit = 0
            icount = 0
            maxcommits = len(product_ids)
            topcommits = 80

            #meli = self.env['meli.util'].get_new_instance(company)

            if product_ids and meli:

                internals = {
                    "application_id": company.mercadolibre_client_id,
                    "user_id": company.mercadolibre_seller_id,
                    "topic": "internal",
                    "resource": "meli_update_remote_price #"+str(maxcommits),
                    "state": "PROCESSING"
                }
                noti = self.env["mercadolibre.notification"].start_internal_notification( internals )
                logs = ""
                errors = ""
                try:
                    if auto_commit:
                        MeliCommit( self )
                    for obj in product_ids:

                        icommit+= 1
                        icount+= 1
                        #_logger.info( "Product remote to update: " + str(obj.id)  )
                        if (obj.meli_id and icount<=topcommits):
                            try:
                                #_logger.info( "Update Price: #" + str(icount) +'/'+str(maxcommits)+ ' meli_id:'+str(obj.meli_id)  )
                                with self.env.cr.savepoint():  # un caso P6: un ítem que falla no deshace a los demás
                                    resjson = obj.product_post_price(meli=meli)
                                logs+= str(obj.default_code)+" "+str(obj.meli_id)+": "+str(obj.meli_price)+"\n"
                                if "error" in resjson:
                                    errors+= str(obj.default_code)+" "+str(obj.meli_id)+" >> "+str(resjson)+"\n"

                                if ((icommit==40 or (icount==maxcommits)) and 1==1):
                                    noti.processing_errors = errors
                                    noti.processing_logs = logs
                                    noti.resource = "meli_update_remote_price #"+str(icount) +'/'+str(maxcommits)
                                    #_logger.info("meli_update_remote_price commiting")
                                    icommit=0
                                    if auto_commit:
                                        MeliCommit( self )

                            except Exception as e:
                                if getattr(e, 'pgcode', '') in ('40001', '40P01'):
                                    raise  # serialización/deadlock: que lo maneje el reintento del cron
                                _logger.info("meli_update_remote_price > Exception founded!")
                                _logger.info(e, exc_info=True)
                                logs+= str(obj.default_code)+" "+str(obj.meli_id)+": "+str(obj.meli_price)+", "
                                #errors+= str(obj.default_code)+" "+str(obj.meli_id)+" >> "+str(e.args[0])+str(", ")
                                errors+= str(obj.default_code)+" "+str(obj.meli_id)+" >> "+str(e)+"\n"
                                # un caso P6: el savepoint del ítem ya deshizo SÓLO este ítem; los anteriores quedan registrados
                                pass;

                    noti.resource = "meli_update_remote_price #"+str(icount) +'/'+str(maxcommits)
                    noti.stop_internal_notification(errors=errors,logs=logs)

                except Exception as e:
                    _logger.info("meli_update_remote_price > Exception founded!")
                    _logger.info(e, exc_info=True)
                    if auto_commit:
                        self.env.cr.rollback()
                    noti.stop_internal_notification( errors=errors , logs=logs )
                    if auto_commit:
                        MeliCommit( self )
                    pass;

        return {}

    def meli_notifications(self, data=False):
        company = self
        #_logger.info("meli_notifications")
        notifications = self.env['mercadolibre.notification']
        if (self.mercadolibre_process_notifications):
            return notifications.fetch_lasts( data, company )
        return {}

    def meli_set_automatic_tax_included(self):
        #create a product with a price of 100, check if tax are created
        #create an order with this product and check final amount in line.
        return False

    def meli_pause_all( self ):
        #_logger.info('company.meli_pause_all() ')
        company = self.env.user.company_id
        company_domain = ['|',('company_id','=',False),('company_id','=',company.id)]
        product_obj = self.env['product.product']

        meli = self.env['meli.util'].get_new_instance(company)
        url_login_meli = meli.auth_url()

        results = []
        offset = 0
        status = 'active'
        if (company.mercadolibre_process_offset):
            offset = company.mercadolibre_process_offset
        response = meli.get("/users/"+company.mercadolibre_seller_id+"/items/search", {'status': status,'access_token':meli.access_token,'offset': offset })
        rjson = response.json()
        #_logger.info( rjson )

        if 'error' in rjson:
            if rjson['message']=='invalid_token' or rjson['message']=='expired_token':
                ACCESS_TOKEN = ''
                REFRESH_TOKEN = ''
                company.write({'mercadolibre_access_token': ACCESS_TOKEN, 'mercadolibre_refresh_token': REFRESH_TOKEN, 'mercadolibre_code': '' } )
            return {
            "type": "ir.actions.act_url",
            "url": url_login_meli,
            "target": "new",}


        if 'results' in rjson:
            results = rjson['results']

        #download?
        totalmax = rjson['paging']['total']
        scroll_id = False
        if (totalmax>1000):
            #USE SCAN METHOD....
            response = meli.get("/users/"+company.mercadolibre_seller_id+"/items/search",
                                {'access_token':meli.access_token,
                                'search_type': 'scan',
                                'status': status,
                                'offset': offset,
                                'limit': '100' })
            rjson = response.json()
            #_logger.info( rjson )
            condition_last_off = True
            ioff = 0  # C-1: contador de la paginacion scan; se fija abajo si ML devuelve scroll_id
            if ('scroll_id' in rjson):
                scroll_id = rjson['scroll_id']
                ioff = rjson['paging']['limit']
                results = rjson['results']
                condition_last_off = False
            while (condition_last_off!=True):
                #_logger.info( "Prefetch products ("+str(ioff)+"/"+str(rjson['paging']['total'])+")" )
                response = meli.get("/users/"+company.mercadolibre_seller_id+"/items/search",
                    {
                    'access_token':meli.access_token,
                    'search_type': 'scan',
                    'scroll_id': scroll_id,
                    'limit': '100'
                    })
                rjson2 = response.json()
                if 'error' in rjson2:
                    _logger.error( rjson2 )
                    if rjson2['message']=='invalid_token' or rjson2['message']=='expired_token':
                        ACCESS_TOKEN = ''
                        REFRESH_TOKEN = ''
                        company.write({'mercadolibre_access_token': ACCESS_TOKEN, 'mercadolibre_refresh_token': REFRESH_TOKEN, 'mercadolibre_code': '' } )
                        condition = True
                        return {
                        "type": "ir.actions.act_url",
                        "url": url_login_meli,
                        "target": "new",}
                    condition_last_off = True
                else:
                    results += rjson2['results']
                    ioff+= rjson2['paging']['limit']
                    if ('scroll_id' in rjson2):
                        scroll_id = rjson2['scroll_id']
                        condition_last_off = False
                    else:
                        condition_last_off = True

        if (totalmax<=1000 and totalmax>rjson['paging']['limit']):
            pages = rjson['paging']['total']/rjson['paging']['limit']
            ioff = rjson['paging']['limit']
            condition_last_off = False
            while (condition_last_off!=True):
                #_logger.info( "Prefetch products ("+str(ioff)+"/"+str(rjson['paging']['total'])+")" )
                response = meli.get("/users/"+company.mercadolibre_seller_id+"/items/search", {'access_token':meli.access_token,'offset': ioff })
                rjson2 = response.json()
                if 'error' in rjson2:
                    if rjson2['message']=='invalid_token' or rjson2['message']=='expired_token':
                        ACCESS_TOKEN = ''
                        REFRESH_TOKEN = ''
                        company.write({'mercadolibre_access_token': ACCESS_TOKEN, 'mercadolibre_refresh_token': REFRESH_TOKEN, 'mercadolibre_code': '' } )
                        return {
                        "type": "ir.actions.act_url",
                        "url": url_login_meli,
                        "target": "new",}
                    condition_last_off = True
                else:
                    results += rjson2['results']
                    ioff+= rjson['paging']['limit']
                    condition_last_off = ( ioff>=totalmax)

        #_logger.info( results )
        #_logger.info( "FULL RESULTS: " + str(len(results)) )
        #_logger.info( "("+str(rjson['paging']['total'])+") products to check...")
        iitem = 0
        icommit = 0
        micom = 5
        if (results):
            Autocommit(self, False)
            try:
                for item_id in results:
                    #_logger.info(item_id)
                    iitem+= 1
                    icommit+= 1
                    if (icommit>=micom):
                        #MeliCommit( self )
                        icommit = 0
                    #_logger.info( item_id + "("+str(iitem)+"/"+str(rjson['paging']['total'])+")" )
                    posting_id = self.env['product.product'].search([('meli_id','=',item_id)]
                                                                     +company_domain)
                    if (posting_id):
                        #_logger.info( "meli_pause_all Item already in database: " + str(posting_id[0]) )
                        pass;
                        #response = meli.get("/items/"+item_id, {'access_token':meli.access_token})
                        #rjson3 = response.json()
                    else:
                        #idcreated = self.pool.get('product.product').create(cr,uid,{ 'name': rjson3['title'], 'meli_id': rjson3['id'] })
                        #prod_fields['default_code'] = rjson3['id']
                        response = meli.put_mini("/items/"+item_id, { 'status': 'paused' }, {'access_token':meli.access_token})
            except Exception as e:
                _logger.info("meli_pause_all Exception!")
                _logger.info(e, exc_info=True)
                pass;
                #MeliRollback( self )
        return {}
