# -*- coding: utf-8 -*-

import pytz

from odoo import models, api, fields
import odoo.addons.decimal_precision as dp
from odoo.tools.translate import _

import requests
import json
try:
    from urllib import urlencode
except ImportError:
    from urllib.parse import urlencode
import logging
_logger = logging.getLogger(__name__)

from .meli_oerp_config import REDIRECT_URI
#from ..melisdk.meli import Meli

#from ..melisdk.sdk3 import meli
from urllib3.util.retry import Retry
import meli
from meli.rest import ApiException
from meli.api_client import ApiClient

from datetime import datetime

# Seguridad (26.206 #661, port a 13.0): los tokens/secretos NUNCA van en claro al chatter,
# al log ni a mercadolibre.notification.logs. En 13.0 no hay Nivel de seguridad: siempre se enmascara.
_MELI_SECRET_KEYS = ('access_token', 'refresh_token', 'client_secret', 'secret_key', 'code')


def _meli_mask(value):
    """Enmascara un secreto: primeros 4 + '...' + ultimos 4 (o '***' si es corto)."""
    if not value:
        return str(value)
    s = str(value)
    if len(s) <= 12:
        return '***'
    return s[:4] + '...' + s[-4:]


def _meli_redact(data, omit=False):
    """Copia de un dict (respuesta OAuth, login_data) con los secretos enmascarados (omit=True: quitados)."""
    if isinstance(data, dict):
        if omit:
            return dict((k, v) for k, v in data.items() if k not in _MELI_SECRET_KEYS)
        return dict((k, (_meli_mask(v) if k in _MELI_SECRET_KEYS else v)) for k, v in data.items())
    return data


class LoggingRetry(Retry):
    def increment(self, *args, **kwargs):
        retry_number = kwargs.get('total', self.total)
        reason = kwargs.get('reason', 'Unknown reason')
        _logger.info(f"Reintentando... Intento {self.total - retry_number + 1} debido a: {reason}")
        return super().increment(*args, **kwargs)


configuration = meli.Configuration(host = "https://api.mercadolibre.com")
configuration.retries=LoggingRetry(
    total=3,
    backoff_factor=0.5,
    status_forcelist=[413, 429, 503],
    raise_on_status=False
)


class MeliApi( meli.RestClientApi ):

    AUTH_URL = "https://auth.mercadolibre.com.ar/authorization"

    needlogin_state = True

    client_id = ""
    client_secret = ""
    access_token = ""
    refresh_token = ""
    redirect_uri = ""
    seller_id = ""

    response = ""
    code = ""
    rjson = {}

    user = {}

    def __init__(self, *args, **kwargs):
        super(MeliApi, self).__init__(*args, **kwargs)
        self.api_auth_client = meli.OAuth20Api(self.api_client)

    def need_login(self):
        return self.needlogin_state

    def json(self):
        return self.rjson

    def call_get(self, resource=None, access_token=None, **params ):
        return {}

    def get(self, path, params={}):
        try:
            atok = ("access_token" in params and params["access_token"]) or ""
            if (atok=="PASIVA"):
                atok = ""
                del params["access_token"]
            scroll_id = ("scroll_id" in params and params["scroll_id"]) or None
            if atok:
                del params["access_token"]
            if scroll_id:
                del params["scroll_id"]
            if params:
                path+="?"+urlencode(params)
                if scroll_id:
                    path+="&scroll_id="+scroll_id
            #_logger.info("MeliApi.get(%s,%s)" % (path,str(atok)) )
            self.response = self.resource_get(resource=path, access_token=atok)
            #if params:
            #   self.response = self.call_get( resource=path, access_token=atok, **params)
            self.rjson = self.response
        except ApiException as e:
            self.rjson = {
                "error": "%s" % str("get error"),
                "status": e.status,
                "cause": e.reason,
                "message": e.body
            }
            pass;
        except:
            pass;
        return self

    def post(self, path, body=None, params={}):
        try:
            atok = ("access_token" in params and params["access_token"]) or ""
            #_logger.info("MeliApi.post(%s,%s)  %s" % (path,str(atok),str(body)) )
            if atok:
                del params["access_token"]
            if params:
                path+="?"+urlencode(params)
            _logger.info("MeliApi.post(%s,%s)" % (path,str(atok)) )
            self.response = self.resource_post(resource=path, access_token=atok, body=body )
            self.rjson = self.response
        except ApiException as e:
            self.rjson = {
                "error": "%s" % str("post error"),
                "status": e.status,
                "cause": e.reason,
                "message": e.body
            }
            pass;
        except:
            pass;
        return self

    def put(self, path, body=None, params={}):
        try:
            atok = ("access_token" in params and params["access_token"]) or ""
            #_logger.info("MeliApi.put(%s,%s)  %s" % (path,str(atok),str(body)) )
            self.response = self.resource_put(resource=path, access_token=atok, body=body )
            self.rjson = self.response
        except ApiException as e:
            self.rjson = {
                "error": "%s" % str("put error"),
                "status": e.status,
                "cause": e.reason,
                "message": e.body
            }
            pass;
        except:
            pass;
        return self

    def delete(self, path, params={}):
        try:
            atok = ("access_token" in params and params["access_token"]) or ""
            #_logger.info("MeliApi.delete(%s,%s)  %s" % (path,str(atok),str(body)) )
            self.response = self.resource_delete(resource=path, access_token=atok )
            self.rjson = self.response
        except ApiException as e:
            self.rjson = {
                "error": "%s" % e,
                "status": e.status,
                "cause": e.reason,
                "message": e.body
            }
        except:
            pass;
        return self

    # ---------------------------------------------------------------------
    # user-products (backport de 16.0 para client-rbkxx 131)
    # ML exige el header x-version para escribir el stock de un user-product
    # (optimistic locking). El SDK de 13.0 no expone los headers de la
    # respuesta, asi que estos dos metodos usan requests directo. NO se toca
    # el camino del SDK, que es el que usa todo el resto del modulo.
    # ---------------------------------------------------------------------
    def _user_product_url(self, up_id):
        host = getattr(configuration, "host", None) or "https://api.mercadolibre.com"
        return host.rstrip("/") + "/user-products/" + str(up_id) + "/stock"

    def user_product_stock_get(self, up_id, access_token):
        """Devuelve (data, x_version) del stock de un user-product."""
        headers = {
            "Accept": "application/json",
            "Authorization": "Bearer " + str(access_token),
        }
        try:
            resp = requests.get(self._user_product_url(up_id), headers=headers, timeout=20)
            xver = resp.headers.get("x-version") or resp.headers.get("X-Version")
            try:
                data = resp.json()
            except ValueError:
                data = {"error": "invalid json", "status": resp.status_code}
            return data, xver
        except requests.RequestException as e:
            _logger.warning("user_product_stock_get error: %s", str(e))
            return {"error": str(e)}, None

    def user_product_stock_put(self, up_id, access_token, body, x_version=None):
        """Escribe el stock de un user-product. Sin x_version NO se envia:
        ML rechaza la escritura y es preferible el rechazo a pisar a ciegas."""
        if not x_version:
            _logger.warning("user_product_stock_put: sin x-version, no se envia (up_id=%s)", str(up_id))
            return {"error": "missing x-version", "status": 0}
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": "Bearer " + str(access_token),
            "x-version": str(x_version),
        }
        try:
            resp = requests.put(self._user_product_url(up_id), headers=headers,
                                data=json.dumps(body), timeout=20)
            try:
                return resp.json()
            except ValueError:
                return {"status": resp.status_code, "text": resp.text[:200]}
        except requests.RequestException as e:
            _logger.warning("user_product_stock_put error: %s", str(e))
            return {"error": str(e), "status": 0}

    def upload(self, path, files, params={}):
        try:
            atok = ("access_token" in params and params["access_token"]) or ""
            headers = {'Accept': 'application/json', 'Content-type':'multipart/form-data'}
            params = {"access_token":atok}
            #headers = {'Authorization': 'Bearer '+atok}
            headers = {}
            uri = configuration.host+str(path)
            _logger.info(headers)
            self.response = requests.post(uri, files=files, params=urlencode(params), headers=headers)
            self.rjson = self.response.json()
        except Exception as e:
            self.rjson = {
                "error": "%s" % e
            }
        except:
            pass;
        return self

    def uploadfiles( self, path, files, params={}):
        try:
            atok = ("access_token" in params and params["access_token"]) or ""
            headers = {'Accept': 'application/json', 'Content-type':'multipart/form-data'}
            params = {}
            headers = {'Authorization': 'Bearer '+atok}
            uri = configuration.host+str(path)
            _logger.info(headers)
            self.response = requests.post(uri, files=files, params=urlencode(params), headers=headers)
            self.rjson = self.response.json()
        except Exception as e:
            self.rjson = {
                "error": "%s" % e
            }
        except:
            pass;
        return self

    def auth_url(self, redirect_URI=None):
        now = datetime.now()
        url = ""
        if redirect_URI:
            self.redirect_uri = redirect_URI
        random_id = str(now)
        params = { 'client_id': self.client_id, 'response_type':'code', 'redirect_uri':self.redirect_uri, 'state': random_id}
        url = self.AUTH_URL  + '?' + urlencode(params)
        #_logger.info("Authorize Login here: "+str(url))
        return url

    def redirect_login(self):
        url_login_meli = str(self.auth_url())
        return {
            "type": "ir.actions.act_url",
            "url": url_login_meli,
            "target": "self",
        }

    def authorize(self, code, redirect_uri=None):
        api_client = ApiClient()
        api_auth_client = meli.OAuth20Api(api_client)
        if redirect_uri:
            self.redirect_uri = redirect_uri
        grant_type = 'authorization_code'
        response_info = api_auth_client.get_token(grant_type=grant_type,
                                            client_id=self.client_id,
                                            client_secret=self.client_secret,
                                            redirect_uri=self.redirect_uri,
                                            code=code,
                                            refresh_token=self.refresh_token)
        #_logger.info("MeliApi authorize:"+str(response_info))
        if 'access_token' in response_info:
            self.access_token = response_info['access_token']
            if 'refresh_token' in response_info:
                self.refresh_token = response_info['refresh_token']
            else:
                self.refresh_token = ''
        return response_info

    def get_refresh_token(self, code=None, redirect_uri=None):
        api_client = ApiClient()
        api_auth_client = meli.OAuth20Api(api_client)
        grant_type = 'refresh_token'
        response_info = api_auth_client.get_token(grant_type=grant_type,
                                            client_id=self.client_id,
                                            client_secret=self.client_secret,
                                            #redirect_uri=self.redirect_uri,
                                            #code=code,
                                            refresh_token=self.refresh_token)
        if 'access_token' in response_info:
            self.access_token = response_info['access_token']
            if 'refresh_token' in response_info:
                self.refresh_token = response_info['refresh_token']
            else:
                self.refresh_token = ''
        return response_info


    def get_sale_terms( self, category_id=None, sale_term_id=None, productjson=None ):
        #https://api.mercadolibre.com/categories/MLA1642/sale_terms#options
        meli_api = self

        sale_terms_by_id = {}

        if meli_api and category_id:

            url = "/categories/"+str(category_id)+"/sale_terms"
            res = meli_api.get(url)

            if res and res.rjson:

                for rj in res.rjson:
                    stid = "id" in rj and rj["id"]
                    if stid:
                        sale_terms_by_id[ stid ] = rj

        if sale_term_id:

            #return sale term from product json
            if productjson and "sale_terms" in productjson:
                for st in productjson["sale_terms"]:
                    if "id" in st and st["id"]==sale_term_id:
                        return st
                return False

            #return from category
            if sale_terms_by_id and sale_term_id in sale_terms_by_id:

                return sale_terms_by_id[ sale_terms_by_id ]

        return sale_terms_by_id


class MeliUtil(models.AbstractModel):

    _name = 'meli.util'
    _description = 'Utilidades para Mercado Libre'

    def get_meli_state( self ):
        return self.get_new_instance()

    @api.model
    def get_new_instance(self, company=None, refresh_force=False):

        if not company:
            company = self.env.user.company_id

        api_client = ApiClient(configuration=configuration)
        api_rest_client = MeliApi(api_client)
        api_rest_client.client_id = company.mercadolibre_client_id
        api_rest_client.client_secret = company.mercadolibre_secret_key
        api_rest_client.access_token = company.mercadolibre_access_token or ''
        api_rest_client.refresh_token = company.mercadolibre_refresh_token
        api_rest_client.redirect_uri = company.mercadolibre_redirect_uri
        api_rest_client.seller_id = company.mercadolibre_seller_id
        api_rest_client.AUTH_URL = company.get_ML_AUTH_URL(meli=api_rest_client)
        api_auth_client = meli.OAuth20Api(api_client)
        grant_type = 'authorization_code' # or 'refresh_token' if you need get one new token
        last_token = api_rest_client.access_token

        #api_response = api_instance.get_token(grant_type=grant_type, client_id=CLIENT_ID, client_secret=CLIENT_SECRET, redirect_uri=REDIRECT_URI, code=CODE, refresh_token=REFRESH_TOKEN)
        #taken from res.company get_meli_state()
        api_rest_client.needlogin_state = False
        message = "Login to ML needed in Odoo."

        #pdb.set_trace()
        try:
            if not (company.mercadolibre_seller_id==False) and api_rest_client.access_token!='':
                response = api_rest_client.get("/users/"+str(company.mercadolibre_seller_id), {'access_token':api_rest_client.access_token} )

                #_logger.info("get_new_instance connection response:"+str(response))
                rjson = response.json()

                status = "status" in rjson and rjson["status"]
                cause = "cause" in rjson and rjson["cause"]

                if status==429:
                    return api_rest_client
                
                if status==500 and cause=="Internal Server Error":
                    return api_rest_client

                if status==504 and cause=="Gateway Time-out":
                    return api_rest_client

                if cause and status and int(status)>=500:
                    return api_rest_client

                right_access_token = ("-"+str(api_rest_client.seller_id)) in str(api_rest_client.access_token)
                if not right_access_token:
                    api_rest_client.needlogin_state = True
                    return api_rest_client

                #_logger.info(rjson)
                if ( rjson and "error" in rjson) or refresh_force==True:

                    if company.mercadolibre_cron_refresh or api_rest_client.access_token:
                        internals = {
                            "application_id": company.mercadolibre_client_id,
                            "user_id": company.mercadolibre_seller_id,
                            "topic": "internal",
                            "resource": "get_new_instance #"+str(company.name),
                            "state": "PROCESSING"
                        }
                        noti = self.env["mercadolibre.notification"].start_internal_notification( internals )

                        errors = str(rjson)+"\n"
                        logs = str(rjson)+"\n"

                        api_rest_client.needlogin_state = True

                        #_logger.error(rjson)

                        if rjson["error"]=="not_found":
                            api_rest_client.needlogin_state = True
                            logs+= "NOT FOUND"+"\n"

                        if "message" in rjson:
                            message = rjson["message"]
                            if "message" in message:
                                #message is e.body, fix thiss
                                try:
                                    mesjson = json.loads(message)
                                    message = mesjson["message"]
                                except:
                                    message = "invalid_token"
                                    pass;
                            logs+= str(message)+"\n"
                            _logger.info("message: " +str(message))
                            if (refresh_force or ( message and "invalid" in str(message)) or ( message and "expired" in str(message)) 
                                or message=="expired_token" or message=="invalid_token" or message=="internal_server_error"):
                                api_rest_client.needlogin_state = True
                                try:
                                    #refresh = meli.get_refresh_token()
                                    refresh = api_rest_client.get_refresh_token()
                                    _logger.info("Refresh result: "+str(_meli_redact(refresh)))
                                    if (refresh):
                                        #refjson = refresh.json()
                                        refjson = refresh
                                        logs+= str(_meli_redact(refjson))+"\n"
                                        if "access_token" in refjson:
                                            api_rest_client.access_token = refjson["access_token"]
                                            api_rest_client.refresh_token = refjson["refresh_token"]
                                            api_rest_client.code = ''
                                            company.write({ 'mercadolibre_access_token': api_rest_client.access_token,
                                                            'mercadolibre_refresh_token': api_rest_client.refresh_token,
                                                            'mercadolibre_code': '' } )
                                            api_rest_client.needlogin_state = False
                                except Exception as e:
                                    errors += str(e)
                                    logs += str(e)
                                    _logger.error(e)
                                    pass;
                                except:
                                    pass;

                        noti.stop_internal_notification( errors=errors , logs=logs )

                else:
                    #saving user info, brand, official store ids, etc...
                    #if "phone" in rjson:
                    #    _logger.info("phone:")
                    response.user = rjson
                    if "mercadolibre_user_product_seller" in company._fields:
                        mercadolibre_user_product_seller = ("tags"in rjson and "user_product_seller" in rjson["tags"])
                        if (company.mercadolibre_user_product_seller!=mercadolibre_user_product_seller):
                            company.mercadolibre_user_product_seller = mercadolibre_user_product_seller



            else:
                api_rest_client.needlogin_state = True

            #        except requests.exceptions.HTTPError as e:
            #            _logger.info( "And you get an HTTPError:", e.message )

        except requests.exceptions.ConnectionError as e:
            #raise osv.except_osv( _('MELI WARNING'), _('NO INTERNET CONNECTION TO API.MERCADOLIBRE.COM: complete the Cliend Id, and Secret Key and try again'))
            api_rest_client.needlogin_state = True
            error_msg = 'MELI WARNING: NO INTERNET CONNECTION TO API.MERCADOLIBRE.COM: complete the Cliend Id, and Secret Key and try again '
            _logger.error(error_msg)

        if api_rest_client.access_token=='' or api_rest_client.access_token==False:
            api_rest_client.needlogin_state = True

        try:
            if api_rest_client.needlogin_state:
                _logger.warning("Need login for "+str(company.name))

                if (company.mercadolibre_cron_refresh and company.mercadolibre_cron_mail):
                    company.write({'mercadolibre_access_token': '', 'mercadolibre_refresh_token': '', 'mercadolibre_code': '', 'mercadolibre_cron_refresh': False } )

                    # we put the job_exception in context to be able to print it inside
                    # the email template
                    context = {
                        'job_exception': message,
                        'dbname': self._cr.dbname,
                    }

                    _logger.info(
                        "Sending scheduler error email with context=%s", context)
                    _logger.info("Sending to company:" + str(company.name)+ " mail:" + str(company.email)  )
                    rese = self.env['mail.template'].browse(
                                company.mercadolibre_cron_mail.id
                            ).with_context(context).sudo().send_mail( (company.id), force_send=True)
                    _logger.info("Result sending:" + str(rese) )
                company.write({'mercadolibre_access_token': '', 'mercadolibre_refresh_token': '', 'mercadolibre_code': '', 'mercadolibre_cron_refresh': False } )

        except Exception as e:
            _logger.error(e)

        for comp in company:
            if (last_token!=comp.mercadolibre_access_token):#comp.mercadolibre_state!=api_rest_client.needlogin_state:
                _logger.info("mercadolibre_state : "+str(api_rest_client.needlogin_state))
                comp.mercadolibre_state = api_rest_client.needlogin_state
            #else:
            #    _logger.info("mercadolibre_state already set: "+str(api_rest_client.needlogin_state))

        return api_rest_client

    @api.model
    def get_url_meli_login(self, app_instance):
        if not company:
            company = self.env.user.company_id
        REDIRECT_URI = company.mercadolibre_redirect_uri
        url_login_meli = app_instance.auth_url(redirect_URI=REDIRECT_URI)
        return {
            "type": "ir.actions.act_url",
            "url": url_login_meli,
            "target": "self",
        }

    def convert_to_datetime(self, date_str):
        if not date_str:
            return False
        date_str = date_str.replace('T', ' ')
        date_convert = fields.Datetime.from_string(date_str)
        fields_model = self.env['ir.fields.converter']
        from_zone = fields_model._input_tz()
        to_zone = pytz.UTC
        #si no hay informacion de zona horaria, establecer la zona horaria
        if not date_convert.tzinfo:
            date_convert = from_zone.localize(date_convert)
        date_convert = date_convert.astimezone(to_zone)
        return date_convert




"""    {
"id": "WARRANTY_TYPE",
"name": "Tipo de garantía",
"tags": {
},
"hierarchy": "SALE_TERMS",
"relevance": 2,
"value_type": "list",
"values": [
{
"id": "2230280",
"name": "Garantía del vendedor"
},
{
"id": "2230279",
"name": "Garantía de fábrica"
},
{
"id": "6150835",
"name": "Sin garantía"
}
],
"attribute_group_id": "OTHERS",
"attribute_group_name": "Otros"
}
"""
