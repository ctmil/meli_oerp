# -*- coding: utf-8 -*-

import pytz

from odoo import models, api, fields
from odoo.tools.translate import _

import requests
from requests.adapters import HTTPAdapter
import json
import re
import time as _meli_time
try:
    from urllib import urlencode
except ImportError:
    from urllib.parse import urlencode
from datetime import timedelta
import logging
_logger = logging.getLogger(__name__)

from .meli_oerp_config import REDIRECT_URI

from urllib3.util.retry import Retry

from datetime import datetime
from .versions import *
from . import versions as _versions
from .meli_sim_client import meli_sim_active

# Seguridad (comms 2026-10-05T15:22:47Z, caso-K14): los tokens/secretos NUNCA van en claro al chatter,
# al log ni a mercadolibre.notification.logs.
_MELI_SECRET_KEYS = ('access_token', 'refresh_token', 'client_secret', 'secret_key', 'code')


def _meli_mask(value):
    """Enmascara un secreto: primeros 4 + '…' + ultimos 4 (o '***' si es corto)."""
    if not value:
        return str(value)
    s = str(value)
    if len(s) <= 12:
        return '***'
    return s[:4] + '…' + s[-4:]


def meli_login_access_token(resp):
    """[26.670] access_token de la respuesta de /oauth/token ('' si ML no lo devolvió).
    Se mira la RESPUESTA, no la instancia: authorize() deja en la instancia el token anterior si falla."""
    if isinstance(resp, dict):
        return resp.get('access_token') or ''
    return getattr(resp, 'access_token', '') or ''


def meli_login_error_text(resp):
    """[26.670] Mensaje legible de un login fallido, armado SÓLO con los campos de error de ML
    (message / error / status / cause): nunca tokens, code ni secretos."""
    if not isinstance(resp, dict):
        return "Mercado Libre no devolvió un token de acceso."
    parts = []
    for key in ('message', 'error', 'status'):
        val = resp.get(key)
        if val not in (None, '', False) and str(val) not in parts:
            parts.append(str(val))
    cause = resp.get('cause')
    if cause and isinstance(cause, (str, int)) and str(cause) not in parts:
        parts.append(str(cause))
    return ' · '.join(parts) or "Mercado Libre no devolvió un token de acceso."


def meli_login_error_html(resp, retry_url=None):
    """[26.670] Página del callback /meli_login cuando ML NO entregó access_token.
    Antes decía «CONECTADO A MERCADOLIBRE» igual (y la cuenta quedaba desconectada sin aviso)."""
    from markupsafe import escape
    html = ("<h3>NO SE PUDO CONECTAR CON MERCADO LIBRE</h3>"
            "<p>Mercado Libre respondió: <b>%s</b></p>"
            "<p>Revisá en el DevCenter de Mercado Libre la configuración de la aplicación "
            "(App ID, Secret Key, Redirect URI y, si está activado, PKCE) y volvé a iniciar sesión.</p>"
            ) % escape(meli_login_error_text(resp))
    if retry_url:
        html += "<p><a href='%s'>Reintentar inicio de sesión</a></p>" % escape(retry_url)
    html += ("<p>MercadoLibre Publisher for Odoo - Copyright Moldeo Interactive<br/>"
             "<a href=\"javascript:window.history.go(-2);\">Volver a Odoo</a></p>")
    return html


def _meli_redact(data, omit=False):
    """Copia de un dict (respuesta OAuth, login_data) con los secretos enmascarados (omit=True: quitados)."""
    if isinstance(data, dict):
        if omit:
            return {k: v for k, v in data.items() if k not in _MELI_SECRET_KEYS}
        return {k: (_meli_mask(v) if k in _MELI_SECRET_KEYS else v) for k, v in data.items()}
    return data


def meli_is_auth_error(rjson):
    """[caso-K11] (19-oct-2026) ¿La respuesta de ML es un rechazo del TOKEN?

    Con el token vencido ML responde HTTP 401 {"code": "unauthorized", "message": "invalid access token"},
    SIN las claves `error` ni `status` (medido en producto 1 19-oct). Los chequeos de siempre
    (`"error" in rjson`, `status and cause`) no lo veian: no se refrescaba el token y el barrido de
    ordenes lo leia como "no hay ordenes nuevas".
    """
    if not isinstance(rjson, dict):
        return False
    code = str(rjson.get("code") or rjson.get("error") or "").lower()
    message = str(rjson.get("message") or "").lower()
    status = rjson.get("status")
    try:
        status = int(status) if status not in (None, "") else 0
    except (TypeError, ValueError):
        status = 0
    if status == 401 or code in ("unauthorized", "invalid_token", "expired_token", "invalid_grant"):
        return True
    return ("access token" in message or "access_token" in message) and ("invalid" in message or "expired" in message)


def _meli_company_allows(company, feature):
    """[un caso] Nivel de seguridad (odoo_connector_api). Sin ese módulo instalado: comportamiento de siempre."""
    if company and hasattr(company, '_ocapi_security_allows'):
        return company.sudo()._ocapi_security_allows(feature)
    return True


# ---------------------------------------------------------------------------
#  [un caso fase 3] URL de la API en un único campo validado + rastro del host alternativo
# ---------------------------------------------------------------------------
# res.company.meli_api_url es la ÚNICA fuente del host de la API (reemplaza a
# mercadolibre_http_proxy de la compañía y http_proxy de la cuenta, que quedan como alias).
# Si el host no es el oficial, cada request queda registrada: línea JSON en el logger
# `meli_oerp.proxy_audit` + fila en `meli.proxy.audit`. Nunca tokens, headers, body ni query.
_proxy_audit_logger = logging.getLogger('meli_oerp.proxy_audit')
_MELI_BLOCKED_AUDIT_LAST = {}


def meli_normalize_api_url(value):
    """Valida y normaliza la URL de la API. Vacío = oficial. ValueError si no es válida.

    Se admite un prefijo de path (reverse proxy montado en una subruta); no se admiten usuario/clave,
    query, fragmento ni espacios. Se quita la "/" final.
    """
    from urllib.parse import urlsplit
    if not value or not str(value).strip():
        return API_HOST_DEFAULT
    raw = str(value).strip()
    if any(c.isspace() for c in raw):
        raise ValueError("la URL no puede tener espacios")
    parts = urlsplit(raw)
    if parts.scheme not in ('http', 'https'):
        raise ValueError("la URL tiene que empezar con https:// (o http://)")
    if not parts.hostname:
        raise ValueError("falta el host")
    if parts.username or parts.password:
        raise ValueError("la URL no puede llevar usuario ni clave")
    if parts.query or parts.fragment or raw.endswith('?') or raw.endswith('#'):
        raise ValueError("la URL no puede llevar parámetros (?...) ni fragmento (#...)")
    path = parts.path.rstrip('/')
    return "%s://%s%s" % (parts.scheme, parts.netloc.lower(), path)


def _meli_url_parts(url):
    """(host, path) para el rastro. El path va decodificado y SIN query ni fragmento: el SDK manda
    la query percent-encoded dentro del path (/%2Fsites%3Faccess_token%3D...), así que se decodifica
    antes de cortar, y cualquier access_token/refresh_token residual se tapa igual."""
    import re
    from urllib.parse import urlsplit, unquote
    try:
        u = urlsplit(str(url))
        path = u.path
        for _i in range(3):
            dec = unquote(path)
            if dec == path:
                break
            path = dec
        path = re.split(r'[?#]', path, 1)[0]
        path = re.sub(r'(?i)(access_token|refresh_token|client_secret|code)=[^&/]*', r'\1=***', path)
        return u.netloc, path
    except Exception:
        return '', ''


def meli_proxy_audit(env, event, company=None, account_label='', host='', method='', path='',
                     status=None, note=''):
    """Registra un uso (o bloqueo / cambio) del host alternativo. Nunca levanta excepción.

    Va en un cursor PROPIO: la fila sobrevive aunque la transacción del llamador se revierta, y el
    modelo no tiene claves foráneas (compañía/usuario como entero + texto) más un lock_timeout, así
    que la inserción no puede quedar esperando un lock que tenga tomado el propio llamador.
    """
    try:
        company_id = company.id if company else 0
        company_name = company.sudo().name if company else ''
        user_login = env.user.sudo().login if env.uid else ''
    except Exception:
        company_id, company_name, user_login = 0, '', ''
    rec = {
        'event': event, 'db': getattr(env.cr, 'dbname', ''), 'company_id': company_id,
        'account': account_label or '', 'host': host or '', 'method': (method or '').upper(),
        'path': path or '', 'status': status, 'user': user_login, 'note': note or '',
    }
    try:
        _proxy_audit_logger.info(json.dumps(rec, ensure_ascii=False, default=str))
    except Exception:
        pass
    if env.context.get('meli_proxy_audit_no_db'):
        return
    try:
        with env.registry.cursor() as cr:
            cr.execute("SET LOCAL lock_timeout = '2s'")
            cr.execute("SET LOCAL statement_timeout = '5s'")
            from odoo import api as _api, SUPERUSER_ID
            aenv = _api.Environment(cr, SUPERUSER_ID, {})
            if 'meli.proxy.audit' not in aenv:
                return
            aenv['meli.proxy.audit'].create({
                'event': event,
                'company_ref': company_id,
                'company_name': company_name,
                'account_label': (account_label or '')[:128],
                'host': (host or '')[:256],
                'method': (method or '').upper()[:16],
                'path': (path or '')[:512],
                'status_code': int(status) if status not in (None, '') else 0,
                'user_login': user_login,
                'note': (note or '')[:512],
            })
    except Exception as e:
        _logger.warning("meli proxy audit: no se pudo registrar en la base (%s); queda la línea del log", e)


def _meli_audit_callback(env, company, account_label):
    """Callback (method, url, status) que se cuelga del cliente HTTP cuando el host no es el oficial."""
    def _cb(method, url, status):
        host, path = _meli_url_parts(url)
        meli_proxy_audit(env, 'request', company=company, account_label=account_label, host=host,
                         method=method, path=path, status=status)
    return _cb


def _meli_audit_wrap_request(obj, callback):
    """Envuelve obj.request(method, url, ...) (requests.Session o rest_client del SDK)."""
    if not obj or not callback or not hasattr(obj, 'request'):
        return False
    original = obj.request

    def _audited_request(method, url, *args, **kwargs):
        status = None
        try:
            resp = original(method, url, *args, **kwargs)
            status = getattr(resp, 'status_code', None) or getattr(resp, 'status', None)
            return resp
        except Exception as e:
            status = getattr(e, 'status', None) or 0
            raise
        finally:
            try:
                callback(method, url, status)
            except Exception:
                pass
    obj.request = _audited_request
    return True


class LoggingRetry(Retry):
    def increment(self, *args, **kwargs):
        retry_number = kwargs.get('total', self.total)
        reason = kwargs.get('reason', 'Unknown reason')
        _logger.info(f"Reintentando... Intento {self.total - retry_number + 1} debido a: {reason}")
        return super().increment(*args, **kwargs)


# ---------------------------------------------------------------------------
#  Configuraciones (siempre se crean ambas; se elige al final del módulo)
# ---------------------------------------------------------------------------

# Host por defecto de la API de ML. Cualquier otro valor = proxy de rescate de la cuenta/empresa.
API_HOST_DEFAULT = "https://api.mercadolibre.com"


# TODA llamada a la API arma su URL con el host efectivo de la instancia
# (res.company.meli_api_url, ya resuelto por el Nivel de seguridad en get_new_instance),
# nunca con https://api.mercadolibre.com fijo. Y sale por la sesión de la instancia, que
# es la que registra cada request cuando el host no es el oficial.
def meli_instance_api_host(meli):
    """Host efectivo de una instancia de ML (sin "/" final). Sin instancia: el oficial."""
    host = meli and (getattr(meli, "api_host", None) or getattr(meli, "base_url", None))
    return str(host or API_HOST_DEFAULT).rstrip("/")


def meli_instance_url(meli, path):
    """URL absoluta de `path` (p.ej. "answers", "shipment_labels?...") contra el host de la instancia."""
    return meli_instance_api_host(meli) + "/" + str(path).lstrip("/")


def meli_instance_session(meli):
    """Sesión HTTP de la instancia (retry + rastro del host alternativo); sin instancia, requests."""
    return (meli is not None and getattr(meli, "_session", None)) or requests


# ---------------------------------------------------------------------------
#  26.479 — ML DEPRECÓ EL MULTIGET `GET /items?ids=` (27-nov-2026, flota).
#  Desde ~26-nov ML contesta 403 {"error": "ResourceDeprecated", "message": "Resource deprecated -
#  client no longer allowed to consume this resource"} a una fracción AL AZAR de los multiget (un cliente:
#  8/32 = 403, la MISMA publicación alterna 200/403); `GET /items/<id>` suelto respondió 32/32.
#  Antes cada llamador hacía su multiget y, ante una respuesta que no era lista, perdía el lote
#  ENTERO en silencio (o, en get_all_items_from_ML, hacía extend() de las claves del dict de error).
#  TODO lectura de varias publicaciones pasa ahora por `meli_items_get`:
#    - intenta el multiget (mientras ML lo siga sirviendo es 1 request por cada 20);
#    - un lote que no vuelve como lista, o una entrada con code != 200 (salvo 404 real), se relee
#      por `GET /items/<id>` de a uno, con reintento corto ante 429/5xx/red;
#    - al primer ResourceDeprecated el PROCESO deja de intentar multiget por 6 h (cuando ML llegue
#      al 100 % no se duplica el tráfico); `ir.config_parameter` meli_oerp.items_multiget = 0 lo
#      apaga siempre (vía `meli.util`.meli_items_get);
#    - devuelve la MISMA forma que el multiget ([{code, body}], alineada con los ids pedidos) y un id
#      que no se pudo leer queda como {code: <http>, body: {error, message, status}} + WARNING con el id.
#  El path va SIN query ('/items', '/items/<id>') y el query va en `params`, en un dict NUEVO por
#  llamada: el cliente SDK hace `path += "?" + urlencode(params)` (con '?' ya en el path rompe la URL)
#  y además borra el access_token del dict que recibe.
# ---------------------------------------------------------------------------
MELI_ITEMS_MULTIGET_MAX = 20
MELI_ITEMS_MULTIGET_PAUSE = 6 * 3600
MELI_ITEMS_RETRY_STATUS = (0, 429, 500, 502, 503, 504)
_MELI_ITEMS_MULTIGET_STATE = {'off_until': 0.0}


# 26.747 — desde el 24-dic-2026 ML contesta 410 Gone con la página HTML de nginx, no un JSON. Sin el SDK
# llega el HTML crudo (str); con el SDK (hoy apagado), un dict con status 410. Del HTML se mira sólo el título/encabezado:
# un 502/503, o un id o título de publicación que contenga «410», no apagan el multiget.
_MELI_HTML_410_RE = re.compile(r'<(title|h1)[^>]*>\s*410\s+gone\s*</', re.I)


def _meli_items_is_deprecated(data):
    try:
        if isinstance(data, dict) and str(data.get('status')) == '410':
            return True
        if isinstance(data, str) and _MELI_HTML_410_RE.search(data):
            return True
        return 'resourcedeprecated' in str(data).lower().replace(' ', '')
    except Exception:
        return False


def meli_items_multiget_available():
    return _meli_time.time() >= _MELI_ITEMS_MULTIGET_STATE['off_until']


def _meli_items_query(attributes=None, extra=None):
    """dict de query: {'attributes': ..., **extra}. `extra` = dict o string "a=1&b=2"."""
    query = {}
    if attributes:
        query['attributes'] = str(attributes)
    if isinstance(extra, dict):
        query.update({k: v for k, v in extra.items() if v not in (None, False, '')})
    elif extra:
        from urllib.parse import parse_qsl
        query.update(dict(parse_qsl(str(extra).lstrip('&?'))))
    return query


def _meli_items_error_entry(data, default_error='sin_respuesta'):
    data = data if isinstance(data, dict) else {}
    status = data.get('status')
    try:
        status = int(status)
    except (TypeError, ValueError):
        status = 0
    return {'code': status, 'body': {'error': str(data.get('error') or data.get('code') or default_error),
                                     'message': str(data.get('message') or '')[:200],
                                     'status': status}}


def _meli_items_get_one(meli, item_id, query, retries=2):
    """GET /items/<id> con reintento corto. Devuelve {code, body} (forma de una entrada del multiget)."""
    data = None
    for attempt in range(retries + 1):
        try:
            response = meli.get('/items/%s' % item_id, dict(query, access_token=meli.access_token))
            data = response.json() if response is not None else None
        except Exception as e:
            if getattr(e, 'pgcode', '') in ('40001', '40P01'):
                raise
            data = {'error': 'request_exception', 'status': 0, 'message': str(e)[:200]}
        if isinstance(data, dict) and 'error' not in data and data.get('id'):
            return {'code': 200, 'body': data}
        entry = _meli_items_error_entry(data)
        if entry['code'] not in MELI_ITEMS_RETRY_STATUS or attempt >= retries:
            return entry
        _meli_time.sleep(0.5 * (attempt + 1))
    return _meli_items_error_entry(data)


def meli_items_get(meli, ids, attributes=None, extra=None, multiget=None, log_tag='MELI_ITEMS_GET'):
    """Lee publicaciones de ML. Devuelve [{code, body}] alineada con `ids` (misma forma que el multiget
    `/items?ids=`). `attributes` = "id,status,..." (opcional); `extra` = query extra ("include_attributes=all").
    multiget: None = usarlo mientras ML no lo haya dado por deprecado en este proceso; False = nunca."""
    ids = [(str(i).strip() if i else '') for i in (ids or [])]
    uniq = list(dict.fromkeys(i for i in ids if i))
    if not uniq:
        return [{'code': 0, 'body': {'error': 'sin_id', 'message': '', 'status': 0}} for i in ids]
    query = _meli_items_query(attributes, extra)
    got = {}
    pending = []
    for i in range(0, len(uniq), MELI_ITEMS_MULTIGET_MAX):
        chunk = uniq[i:i + MELI_ITEMS_MULTIGET_MAX]
        # se re-evalua por lote: un ResourceDeprecated a mitad de la lista apaga los lotes siguientes.
        use_multiget = meli_items_multiget_available() if multiget is None else bool(multiget)
        if not use_multiget:
            pending.extend(chunk)
            continue
        try:
            response = meli.get('/items', dict(query, ids=','.join(chunk), access_token=meli.access_token))
            data = response.json() if response is not None else None
        except Exception as e:
            if getattr(e, 'pgcode', '') in ('40001', '40P01'):
                raise
            data = {'error': 'request_exception', 'status': 0, 'message': str(e)[:200]}
        if not isinstance(data, list):
            if _meli_items_is_deprecated(data):
                if meli_items_multiget_available():
                    _logger.warning("%s: ML no sirve mas el multiget /items?ids= (ResourceDeprecated / 410 Gone) — se lee de a "
                                    "una publicacion (GET /items/<id>) y no se reintenta multiget por %s h",
                                    log_tag, MELI_ITEMS_MULTIGET_PAUSE // 3600)
                _MELI_ITEMS_MULTIGET_STATE['off_until'] = _meli_time.time() + MELI_ITEMS_MULTIGET_PAUSE
            else:
                _logger.warning("%s: multiget sin lista (%s) — se lee de a una: %s",
                                log_tag, ','.join(chunk)[:120], str(data)[:200])
            pending.extend(chunk)
            continue
        requested = set(chunk)
        for pos, entry in enumerate(data):
            entry = entry if isinstance(entry, dict) else {}
            body = entry.get('body') if isinstance(entry.get('body'), dict) else {}
            # ML responde con el id CANONICO; si no coincide con lo pedido, es el de esa posicion.
            mid = body.get('id') and str(body.get('id')).upper()
            if mid not in requested:
                mid = chunk[pos] if pos < len(chunk) else None
            if not mid or mid in got:
                continue
            if entry.get('code') == 200 and body:
                got[mid] = {'code': 200, 'body': body}
            elif entry.get('code') == 404:
                got[mid] = {'code': 404, 'body': body or {'error': 'not_found', 'status': 404}}
        pending.extend(m for m in chunk if m not in got)
    for mid in pending:
        if mid in got:
            continue
        entry = _meli_items_get_one(meli, mid, query)
        if entry.get('code') not in (200, 404):
            _logger.warning("%s: %s no se pudo leer de ML: code=%s error=%s %s", log_tag, mid,
                            entry.get('code'), entry['body'].get('error'), entry['body'].get('message', '')[:120])
        got[mid] = entry
    return [got.get(m) or {'code': 0, 'body': {'error': 'sin_id' if not m else 'sin_respuesta', 'message': '', 'status': 0}}
            for m in ids]


# NoSDK: requests Session con retry
class MeliConfiguration:
    def __init__(self, host="https://api.mercadolibre.com", audit=None):
        self.host = host
        # [un caso fase 3] callback (method, url, status) cuando el host no es el oficial.
        self.audit = audit
        self.retries = LoggingRetry(
            total=3,
            backoff_factor=0.5,
            status_forcelist=[413, 429, 503],
            raise_on_status=False
        )

    def get_session(self):
        session = requests.Session()
        adapter = HTTPAdapter(max_retries=self.retries)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        if self.audit:
            _meli_audit_wrap_request(session, self.audit)
        return session


configuration_nosdk = MeliConfiguration(host="https://api.mercadolibre.com")

# SDK: meli.Configuration (solo si el SDK está instalado)
configuration_sdk = None
_meli_sdk = None
_ApiClient = None
_ApiException = None
if _versions.MELI_SDK_AVAILABLE:
    try:
        import meli as _meli_sdk
        from meli.rest import ApiException as _ApiException
        from meli.api_client import ApiClient as _ApiClient
        configuration_sdk = _meli_sdk.Configuration(host="https://api.mercadolibre.com")
        configuration_sdk.retries = LoggingRetry(
            total=3,
            backoff_factor=0.5,
            status_forcelist=[413, 429, 503],
            raise_on_status=False
        )
    except Exception as e:
        _logger.warning("meli SDK import falló: %s", str(e))
        _versions.MELI_SDK_AVAILABLE = False
        _versions.USE_MELI_SDK = False


# ---------------------------------------------------------------------------
#  MeliApiNoSDK — implementación con requests puro
# ---------------------------------------------------------------------------
class MeliApiNoSDK:
    """
    Cliente API de MercadoLibre sin dependencia del SDK oficial.
    Usa requests directamente para todas las operaciones HTTP y OAuth.
    """

    AUTH_URL = "https://auth.mercadolibre.com.ar/authorization"
    # el token se pide al host de la instancia (meli_api_url), no a uno fijo.
    TOKEN_PATH = "oauth/token"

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

    # Benchmarking support - set to True to enable API timing logs
    _benchmark_enabled = False
    _benchmark_stats = {
        'get': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
        'get_mini': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
        'post': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
        'post_mini': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
        'put': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
        'put_mini': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
        'delete': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
    }
    _benchmark_slow_threshold = 2.0  # seconds

    @classmethod
    def enable_benchmark(cls, enabled=True, slow_threshold=2.0):
        """Enable or disable API benchmarking"""
        cls._benchmark_enabled = enabled
        cls._benchmark_slow_threshold = slow_threshold
        if enabled:
            cls.reset_benchmark_stats()
            _logger.info("MELI API BENCHMARK: ENABLED (slow threshold: %.1fs)", slow_threshold)
        else:
            _logger.info("MELI API BENCHMARK: DISABLED")

    @classmethod
    def reset_benchmark_stats(cls):
        """Reset benchmark statistics"""
        cls._benchmark_stats = {
            'get': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
            'get_mini': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
            'post': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
            'post_mini': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
            'put': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
            'put_mini': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
            'delete': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
        }

    @classmethod
    def get_benchmark_stats(cls):
        """Get benchmark statistics summary"""
        stats = cls._benchmark_stats
        total_calls = sum(s['count'] for s in stats.values())
        total_time = sum(s['total_time'] for s in stats.values())
        summary = {
            'total_calls': total_calls,
            'total_time': total_time,
            'by_method': {}
        }
        for method, s in stats.items():
            if s['count'] > 0:
                summary['by_method'][method] = {
                    'count': s['count'],
                    'total_time': round(s['total_time'], 2),
                    'avg_time': round(s['total_time'] / s['count'], 3),
                    'slow_calls': len(s['slow_calls'])
                }
        return summary

    @classmethod
    def log_benchmark_stats(cls):
        """Log benchmark statistics"""
        if not cls._benchmark_enabled:
            return
        stats = cls.get_benchmark_stats()
        _logger.info("MELI API BENCHMARK SUMMARY: total_calls=%d total_time=%.2fs",
                    stats['total_calls'], stats['total_time'])
        for method, s in stats['by_method'].items():
            _logger.info("  %s: calls=%d time=%.2fs avg=%.3fs slow=%d",
                        method, s['count'], s['total_time'], s['avg_time'], s['slow_calls'])

    def _record_benchmark(self, method, path, elapsed):
        """Record benchmark data for an API call"""
        if not MeliApiNoSDK._benchmark_enabled:
            return
        stats = MeliApiNoSDK._benchmark_stats.get(method)
        if stats:
            stats['count'] += 1
            stats['total_time'] += elapsed
            if elapsed > MeliApiNoSDK._benchmark_slow_threshold:
                stats['slow_calls'].append({'path': path, 'time': elapsed})
                _logger.warning("MELI API SLOW %s: %s took %.2fs", method.upper(), path, elapsed)

    def __init__(self, config=None):
        """
        Inicializa el cliente API.

        Args:
            config: MeliConfiguration opcional. Si no se pasa, usa la configuración global.
        """
        self.config = config or configuration
        self.base_url = self.config.host
        self._session = self.config.get_session()

    def _abs_url(self, path):
        """Convierte un path relativo a URL absoluta"""
        if not path:
            return path
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return self.base_url.rstrip("/") + "/" + path.lstrip("/")

    def _parse_response(self, resp):
        """Parsea la respuesta HTTP a JSON o texto.

        FIX (un cliente, 4-ago-2026) — UNA RESPUESTA VACÍA CON ERROR HTTP YA NO SE LEE COMO ÉXITO.
        ML devuelve 429 (y a veces 5xx) con **body vacío**. Acá se devolvía `resp.text` == '', y
        todos los llamadores hacen `if rjson and "error" in rjson` → con '' eso es False, así que
        el push reportaba *updated/Ok* **sin haber escrito nada en ML**. Es la causa del
        "figura Actualizado y no actualiza" que el cliente reportó durante semanas, y pasó
        inadvertida porque no dejaba ni un log.
        Ahora un status >= 400 con body vacío se convierte en un dict de error explícito.
        """
        try:
            data = resp.json()
        except Exception:
            texto = resp.text
            status = getattr(resp, "status_code", 200) or 200
            if not texto and status >= 400:
                _logger.warning("respuesta VACIA con status %s (%s) — se reporta como error, "
                                "antes se interpretaba como exito",
                                status, getattr(resp, "url", "?"))
                return {"error": "http_%s" % status,
                        "status": status,
                        "message": "respuesta vacia con status %s" % status}
            return texto
        # 26.401 (13-nov-2026, odoo19mint) — UN STATUS >= 400 TAMPOCO SE LEE COMO ÉXITO SI EL CUERPO NO TRAE «error».
        # ML responde el token vencido/inválido con HTTP 401 {"code": "unauthorized", "message":
        # "invalid access token"} — SIN clave `error`. Todos los llamadores deciden éxito con
        # `"error" in rjson`, así que el PUT de precio rechazado se contaba como «Posted price ok»
        # (332 PUT 401 del 6 al 13-nov en odoo19mint, el cron de precio los reportaba success).
        # Ahora el dict de un 4xx/5xx sale siempre con `error` (el `code` de ML o http_<status>) y `status`.
        try:
            status = int(getattr(resp, "status_code", 200) or 200)
        except (TypeError, ValueError):
            status = 200
        if status >= 400 and isinstance(data, dict) and "error" not in data:
            data = dict(data)
            data["error"] = str(data.get("code") or "http_%s" % status)
            data.setdefault("status", status)
        return data

    def need_login(self):
        return self.needlogin_state

    def json(self):
        return self.rjson

    def get(self, path, params={}, extra_headers=None, **kwargs):
        """
        GET genérico sin SDK.
        - Firma: get(self, path, params={}, extra_headers=None)
        - Mantiene self.response y self.rjson
        - Retorna self
        - Absorbe kwargs desconocidos de forma segura (nunca TypeError por firma)
        """
        import time as _time_module
        _t_start = _time_module.time() if MeliApiNoSDK._benchmark_enabled else 0
        _original_path = path

        # Extrae datos de params sin mutar el original
        atok = params.get("access_token", "") or ""
        if atok == "PASIVA":
            atok = ""

        headers = (params.get("headers") or {}).copy()
        if extra_headers:
            headers.update(extra_headers)
        timeout = params.get("timeout", 20)
        scroll_id = params.get("scroll_id", None)
        qparams = params.get("query", None)

        # Compatibilidad con viejo estilo de query
        if qparams is None:
            reserved = {"access_token", "headers", "timeout", "scroll_id", "query"}
            qparams = {k: v for k, v in params.items() if k not in reserved}
            if not qparams:
                qparams = None

        # Construye query string
        url = self._abs_url(path)
        query_parts = []
        if qparams:
            query_parts.append(urlencode(qparams))
        if scroll_id:
            query_parts.append(f"scroll_id={scroll_id}")
        if query_parts:
            sep = "&" if ("?" in url) else "?"
            url = f"{url}{sep}{'&'.join(query_parts)}"

        # Headers finales
        final_headers = {"Accept": "application/json"}
        if atok:
            final_headers["Authorization"] = f"Bearer {atok}"
        final_headers.update(headers)

        try:
            resp = self._session.get(
                url,
                headers=final_headers,
                timeout=timeout,
                allow_redirects=True
            )
            self.response = self._parse_response(resp)
            self.rjson = self.response

            # Log según status code
            if resp.status_code == 404:
                _logger.debug("GET %s: 404 Not Found", path)
            elif resp.status_code in (401, 403):
                _logger.warning(
                    "GET %s: Auth error status=%s | Seller ID: %s",
                    path, resp.status_code, self.seller_id
                )
            elif resp.status_code >= 400:
                _logger.warning(
                    "GET %s falló: status=%s body=%s",
                    path, resp.status_code, str(self.rjson)[:200]
                )

        except requests.RequestException as e:
            _logger.warning("GET %s error: %s", path, str(e))
            self.rjson = {
                "error": "get error",
                "status": 0,
                "cause": "request_exception",
                "message": str(e),
                "get_url": path
            }
            self.response = self.rjson
        finally:
            if MeliApiNoSDK._benchmark_enabled:
                self._record_benchmark('get', _original_path, _time_module.time() - _t_start)

        return self

    def get_mini(self, path, params={}, extra_headers=None, **kwargs):
        """GET via requests — alias de get() para compatibilidad.
        Firma alineada con get(): acepta extra_headers y absorbe kwargs
        desconocidos de forma segura (no debe romper por firma)."""
        import time as _time_module
        _t_start = _time_module.time() if MeliApiNoSDK._benchmark_enabled else 0
        result = self.get(path, params, extra_headers=extra_headers)
        if MeliApiNoSDK._benchmark_enabled:
            self._record_benchmark('get_mini', path, _time_module.time() - _t_start)
        return result

    def post(self, path, body=None, params={}, extra_headers=None, **kwargs):
        """
        POST genérico sin SDK.
        - Firma: post(self, path, body=None, params={}, extra_headers=None)
        - Mantiene self.response y self.rjson
        - Retorna self
        """
        import time as _time_module
        _t_start = _time_module.time() if MeliApiNoSDK._benchmark_enabled else 0
        _original_path = path

        # Extrae y NO muta el dict original
        atok = params.get("access_token", "") or ""
        headers = (params.get("headers") or {}).copy()
        if extra_headers:
            headers.update(extra_headers)
        timeout = params.get("timeout", 20)
        files = params.get("files", None)
        qparams = params.get("query", None)

        # Compatibilidad: si no se pasó 'query', construyo con el resto
        if qparams is None:
            reserved = {"access_token", "headers", "timeout", "files", "query"}
            qparams = {k: v for k, v in params.items() if k not in reserved}
            if not qparams:
                qparams = None

        # Construcción de URL
        url = self._abs_url(path)
        if qparams:
            sep = "&" if ("?" in url) else "?"
            url = f"{url}{sep}{urlencode(qparams)}"

        # Headers finales
        final_headers = {"Accept": "application/json"}
        if atok:
            final_headers["Authorization"] = f"Bearer {atok}"
        if isinstance(body, (dict, list)) and not files:
            if "Content-Type" not in {k.title(): v for k, v in headers.items()}:
                final_headers["Content-Type"] = "application/json"
        final_headers.update(headers)

        try:
            resp = self._session.post(
                url,
                headers=final_headers,
                json=body if (isinstance(body, (dict, list)) and not files) else None,
                data=None if (isinstance(body, (dict, list)) and not files) else body,
                files=files,
                timeout=timeout,
                allow_redirects=True,
            )
            self.response = self._parse_response(resp)
            self.rjson = self.response

            if resp.status_code >= 400:
                _logger.warning(
                    "POST %s falló: status=%s body=%s",
                    path, resp.status_code, str(self.rjson)[:200]
                )

        except requests.RequestException as e:
            _logger.warning("POST %s error: %s", path, str(e))
            self.rjson = {
                "error": "post error",
                "status": 0,
                "cause": "request_exception",
                "message": str(e),
                "post_url": path
            }
            self.response = self.rjson
        finally:
            if MeliApiNoSDK._benchmark_enabled:
                self._record_benchmark('post', _original_path, _time_module.time() - _t_start)

        return self

    def post_mini(self, path, body=None, params={}, extra_headers=None, **kwargs):
        """POST via requests — alias de post() para compatibilidad.
        Firma alineada con post(): acepta extra_headers y absorbe kwargs
        desconocidos de forma segura."""
        import time as _time_module
        _t_start = _time_module.time() if MeliApiNoSDK._benchmark_enabled else 0
        result = self.post(path, body, params, extra_headers=extra_headers)
        if MeliApiNoSDK._benchmark_enabled:
            self._record_benchmark('post_mini', path, _time_module.time() - _t_start)
        return result

    def put(self, path, body=None, params={}, extra_headers=None, **kwargs):
        """
        PUT genérico sin SDK.
        - Firma: put(self, path, body=None, params={}, extra_headers=None)
        - Mantiene self.response y self.rjson
        - Retorna self
        """
        import time as _time_module
        _t_start = _time_module.time() if MeliApiNoSDK._benchmark_enabled else 0
        _original_path = path

        atok = params.get("access_token", "") or ""
        headers = (params.get("headers") or {}).copy()
        if extra_headers:
            headers.update(extra_headers)
        timeout = params.get("timeout", 20)
        qparams = params.get("query", None)

        url = self._abs_url(path)

        # Headers finales
        final_headers = {"Accept": "application/json"}
        if atok:
            final_headers["Authorization"] = f"Bearer {atok}"
        if isinstance(body, (dict, list)) and "Content-Type" not in {k.title(): v for k, v in headers.items()}:
            final_headers["Content-Type"] = "application/json"
        final_headers.update(headers)

        try:
            resp = self._session.put(
                url,
                headers=final_headers,
                json=body if isinstance(body, (dict, list)) else None,
                data=None if isinstance(body, (dict, list)) else body,
                params=qparams,
                timeout=timeout,
                allow_redirects=True,
            )
            self.response = self._parse_response(resp)
            self.rjson = self.response

            if resp.status_code >= 400:
                _logger.warning(
                    "PUT %s falló: status=%s body=%s",
                    path, resp.status_code, str(self.rjson)[:200]
                )

        except requests.RequestException as e:
            _logger.warning("PUT %s error: %s", path, str(e))
            self.rjson = {
                "error": "put error",
                "status": 0,
                "cause": "request_exception",
                "message": str(e)
            }
            self.response = self.rjson
        finally:
            if MeliApiNoSDK._benchmark_enabled:
                self._record_benchmark('put', _original_path, _time_module.time() - _t_start)

        return self

    def put_mini(self, path, body=None, params={}, extra_headers=None, **kwargs):
        """PUT via requests — alias de put() para compatibilidad.
        Firma alineada con put(): acepta extra_headers y absorbe kwargs
        desconocidos de forma segura."""
        import time as _time_module
        _t_start = _time_module.time() if MeliApiNoSDK._benchmark_enabled else 0
        result = self.put(path, body, params, extra_headers=extra_headers)
        if MeliApiNoSDK._benchmark_enabled:
            self._record_benchmark('put_mini', path, _time_module.time() - _t_start)
        return result

    def delete(self, path, params={}, extra_headers=None, **kwargs):
        """
        DELETE genérico sin SDK.
        - Firma: delete(self, path, params={}, extra_headers=None)
        - Mantiene self.response y self.rjson
        - Retorna self
        """
        import time as _time_module
        _t_start = _time_module.time() if MeliApiNoSDK._benchmark_enabled else 0
        _original_path = path

        atok = params.get("access_token", "") or ""
        headers = (params.get("headers") or {}).copy()
        if extra_headers:
            headers.update(extra_headers)
        timeout = params.get("timeout", 20)

        url = self._abs_url(path)

        final_headers = {"Accept": "application/json"}
        if atok:
            final_headers["Authorization"] = f"Bearer {atok}"
        final_headers.update(headers)

        try:
            resp = self._session.delete(
                url,
                headers=final_headers,
                timeout=timeout,
                allow_redirects=True
            )
            self.response = self._parse_response(resp)
            self.rjson = self.response

            if resp.status_code >= 400:
                _logger.warning(
                    "DELETE %s falló: status=%s body=%s",
                    path, resp.status_code, str(self.rjson)[:200]
                )

        except requests.RequestException as e:
            _logger.warning("DELETE %s error: %s", path, str(e))
            self.rjson = {
                "error": "delete error",
                "status": 0,
                "cause": "request_exception",
                "message": str(e)
            }
            self.response = self.rjson
        finally:
            if MeliApiNoSDK._benchmark_enabled:
                self._record_benchmark('delete', _original_path, _time_module.time() - _t_start)

        return self

    def upload(self, path, files, params={}):
        """
        Upload de archivos usando multipart/form-data (sin SDK).
        Los archivos se pasan en el parámetro files.
        """
        atok = params.get("access_token", "") or ""
        timeout = params.get("timeout", 60)

        url = self._abs_url(path)

        # un caso: el token va en el header, nunca en la URL (antes iba como query param).
        headers = {"Accept": "application/json"}
        if atok:
            headers["Authorization"] = f"Bearer {atok}"

        try:
            resp = self._session.post(
                url,
                files=files,
                headers=headers,
                timeout=timeout
            )
            self.response = self._parse_response(resp)
            self.rjson = self.response

        except requests.RequestException as e:
            from .meli_secrets import meli_scrub_secrets  # aquí y no arriba: ese archivo hereda modelos que se cargan después
            _logger.warning("UPLOAD %s error: %s", path, meli_scrub_secrets(str(e)))
            self.rjson = {"error": meli_scrub_secrets(str(e))}
            self.response = self.rjson

        return self

    def uploadfiles(self, path, files, params={}):
        """
        Upload de archivos usando Authorization Bearer (sin SDK).
        """
        atok = params.get("access_token", "") or ""
        timeout = params.get("timeout", 60)

        url = self._abs_url(path)

        headers = {"Accept": "application/json"}
        if atok:
            headers["Authorization"] = f"Bearer {atok}"

        try:
            resp = self._session.post(
                url,
                files=files,
                headers=headers,
                timeout=timeout
            )
            self.response = self._parse_response(resp)
            self.rjson = self.response

        except requests.RequestException as e:
            from .meli_secrets import meli_scrub_secrets  # aquí y no arriba: ese archivo hereda modelos que se cargan después
            _logger.warning("UPLOADFILES %s error: %s", path, meli_scrub_secrets(str(e)))
            self.rjson = {"error": meli_scrub_secrets(str(e))}
            self.response = self.rjson

        return self

    def auth_url(self, redirect_URI=None):
        """Genera la URL de autorización OAuth para login"""
        now = datetime.now()
        if redirect_URI:
            self.redirect_uri = redirect_URI
        random_id = str(now)
        params = {
            'client_id': self.client_id,
            'response_type': 'code',
            'redirect_uri': self.redirect_uri,
            'state': random_id
        }
        url = self.AUTH_URL + '?' + urlencode(params)
        return url

    def redirect_login(self):
        """Retorna acción de redirección para login en Odoo"""
        url_login_meli = str(self.auth_url())
        return {
            "type": "ir.actions.act_url",
            "url": url_login_meli,
            "target": "self",
        }

    def authorize(self, code, redirect_uri=None):
        """
        Obtiene access_token usando authorization_code (sin SDK).
        POST a <host de meli_api_url>/oauth/token
        """
        if redirect_uri:
            self.redirect_uri = redirect_uri

        data = {
            'grant_type': 'authorization_code',
            'client_id': self.client_id,
            'client_secret': self.client_secret,
            'code': code,
            'redirect_uri': self.redirect_uri
        }

        headers = {
            'Accept': 'application/json',
            'Content-Type': 'application/x-www-form-urlencoded'
        }

        try:
            resp = self._session.post(
                self._abs_url(self.TOKEN_PATH),
                data=data,
                headers=headers,
                timeout=30
            )
            response_info = self._parse_response(resp)

            if isinstance(response_info, dict) and 'access_token' in response_info:
                self.access_token = response_info['access_token']
                self.refresh_token = response_info.get('refresh_token', '')
            else:
                _logger.warning("authorize falló: %s", str(response_info)[:200])

            return response_info

        except requests.RequestException as e:
            _logger.error("authorize error: %s", str(e))
            return {"error": "authorize_error", "message": str(e)}

    def get_refresh_token(self, code=None, redirect_uri=None):
        """
        Renueva access_token usando refresh_token (sin SDK).
        POST a <host de meli_api_url>/oauth/token
        """
        data = {
            'grant_type': 'refresh_token',
            'client_id': self.client_id,
            'client_secret': self.client_secret,
            'refresh_token': self.refresh_token
        }

        headers = {
            'Accept': 'application/json',
            'Content-Type': 'application/x-www-form-urlencoded'
        }

        try:
            resp = self._session.post(
                self._abs_url(self.TOKEN_PATH),
                data=data,
                headers=headers,
                timeout=30
            )
            response_info = self._parse_response(resp)

            if isinstance(response_info, dict) and 'access_token' in response_info:
                self.access_token = response_info['access_token']
                self.refresh_token = response_info.get('refresh_token', '')
            else:
                _logger.warning("get_refresh_token falló: %s", str(response_info)[:200])

            return response_info

        except requests.RequestException as e:
            _logger.error("get_refresh_token error: %s", str(e))
            return {"error": "refresh_token_error", "message": str(e)}

    def get_sale_terms(self, category_id=None, sale_term_id=None, productjson=None):
        """Obtiene los términos de venta para una categoría"""
        sale_terms_by_id = {}

        if category_id:
            url = f"/categories/{category_id}/sale_terms"
            res = self.get(url)

            if res and res.rjson and isinstance(res.rjson, list):
                for rj in res.rjson:
                    stid = rj.get("id")
                    if stid:
                        sale_terms_by_id[stid] = rj

        if sale_term_id:
            # Buscar en el JSON del producto si se proporcionó
            if productjson and "sale_terms" in productjson:
                for st in productjson["sale_terms"]:
                    if st.get("id") == sale_term_id:
                        return st
                return False

            # Buscar en los términos de la categoría
            if sale_term_id in sale_terms_by_id:
                return sale_terms_by_id[sale_term_id]

        return sale_terms_by_id

    def get_user_product_stock_with_version(self, up_id, access_token):
        """
        Obtiene stock de user-product con x-version header (sin SDK).
        Retorna (data, x_version)
        """
        url = self._abs_url(f"user-products/{up_id}/stock")

        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {access_token}"
        }

        try:
            resp = self._session.get(url, headers=headers, timeout=20)
            data = self._parse_response(resp)
            xver = resp.headers.get('x-version') or resp.headers.get('X-Version')
            return data, xver

        except requests.RequestException as e:
            _logger.warning("get_user_product_stock_with_version error: %s", str(e))
            return {"error": str(e)}, None


# ---------------------------------------------------------------------------
#  MeliApiSDK — implementación con el SDK oficial de MercadoLibre
#  Solo se define si el SDK está disponible.
# ---------------------------------------------------------------------------
if _versions.MELI_SDK_AVAILABLE and _meli_sdk and _ApiClient:
    class MeliApiSDK(_meli_sdk.RestClientApi):
        """Cliente API de MercadoLibre usando el SDK oficial (meli)."""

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
        # Host efectivo de ESTA instancia (proxy de rescate de la cuenta/empresa, o el default).
        # Lo setea get_new_instance; lo necesitan post_mini/put_mini para no perder el proxy.
        api_host = API_HOST_DEFAULT
        user = {}

        # Benchmarking support - class-level attributes (for compatibility with MeliApiNoSDK)
        _benchmark_enabled = False
        _benchmark_stats = {
            'get': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
            'get_mini': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
            'post': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
            'post_mini': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
            'put': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
            'put_mini': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
            'delete': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
        }
        _benchmark_slow_threshold = 2.0

        @classmethod
        def enable_benchmark(cls, enabled=True, slow_threshold=2.0):
            """Enable or disable API benchmarking"""
            cls._benchmark_enabled = enabled
            cls._benchmark_slow_threshold = slow_threshold
            if enabled:
                cls.reset_benchmark_stats()
                _logger.info("MELI API BENCHMARK (SDK): ENABLED (slow threshold: %.1fs)", slow_threshold)
            else:
                _logger.info("MELI API BENCHMARK (SDK): DISABLED")

        @classmethod
        def reset_benchmark_stats(cls):
            """Reset benchmark statistics"""
            cls._benchmark_stats = {
                'get': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
                'get_mini': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
                'post': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
                'post_mini': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
                'put': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
                'put_mini': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
                'delete': {'count': 0, 'total_time': 0.0, 'slow_calls': []},
            }

        @classmethod
        def get_benchmark_stats(cls):
            """Get benchmark statistics summary"""
            return cls._benchmark_stats

        def __init__(self, *args, **kwargs):
            super(MeliApiSDK, self).__init__(*args, **kwargs)
            self.api_auth_client = _meli_sdk.OAuth20Api(self.api_client)

        def need_login(self):
            return self.needlogin_state

        def json(self):
            return self.rjson

        def get(self, path, params={}, extra_headers=None, **kwargs):
            # When custom headers are required (e.g. x-version for versioned
            # endpoints) the SDK's resource_get does not expose a per-call
            # header hook, so fall back to the requests-based client which
            # supports arbitrary headers.
            # NOTA: **kwargs absorbe cualquier keyword extra desconocido de
            # forma segura — nunca debe tirar TypeError por firma (ver
            # ERROR extra_headers/get_billing_info, meli_oerp 26.70 un cliente).
            if extra_headers:
                return self.get_mini(path, params, extra_headers=extra_headers)
            try:
                atok = ("access_token" in params and params["access_token"]) or ""
                if atok == "PASIVA":
                    atok = ""
                    del params["access_token"]
                scroll_id = ("scroll_id" in params and params["scroll_id"]) or None
                if atok:
                    del params["access_token"]
                if scroll_id:
                    del params["scroll_id"]
                if params:
                    path += "?" + urlencode(params)
                    if scroll_id:
                        path += "&scroll_id=" + scroll_id
                self.response = self.resource_get(resource=path, access_token=atok)
                self.rjson = self.response
            except _ApiException as e:
                self.rjson = {
                    "error": "get error",
                    "status": getattr(e, "status", None),
                    "cause": getattr(e, "reason", None),
                    "message": getattr(e, "body", None),
                }
            except:
                pass
            return self

        # get_mini y post_mini usan requests directo (como en la versión original)
        def get_mini(self, path, params={}, extra_headers=None, **kwargs):
            """GET sin SDK (requests directo) - para compatibilidad"""
            _nosdk = MeliApiNoSDK(config=configuration_nosdk)
            _nosdk.__dict__.update({k: v for k, v in self.__dict__.items()
                                     if k in ('client_id', 'client_secret', 'access_token',
                                              'refresh_token', 'redirect_uri', 'seller_id')})
            _nosdk.get(path, params, extra_headers=extra_headers)
            self.response = _nosdk.response
            self.rjson = _nosdk.rjson
            return self

        def post(self, path, body=None, params={}, extra_headers=None, **kwargs):
            # Misma estrategia que get(): resource_post no expone un hook de
            # headers por-llamada, así que si se piden extra_headers delegamos
            # al cliente requests puro (get_mini/post_mini pattern).
            if extra_headers:
                return self.post_mini(path, body, params, extra_headers=extra_headers)
            try:
                atok = ("access_token" in params and params["access_token"]) or ""
                if atok:
                    del params["access_token"]
                if params:
                    path += "?" + urlencode(params)
                self.response = self.resource_post(resource=path, access_token=atok, body=body)
                self.rjson = self.response
            except _ApiException as e:
                self.rjson = {"error": "post error", "status": e.status, "cause": e.reason, "message": e.body}
            except:
                pass
            return self

        def _nosdk_para_escritura(self):
            """Cliente NoSDK que RESPETA el host de esta instancia (proxy de rescate).

            FIX (un cliente, 4-ago-2026): `post_mini`/`put_mini` armaban el cliente con
            `configuration_nosdk` — o sea el host POR DEFECTO — descartando el `http_proxy` de la
            cuenta/empresa. Como TODAS las escrituras del conector pasan por acá (precio, stock,
            título, publicar), salían por la IP compartida del hosting y volvían 429 con body vacío.
            Verificado en prod contra MLA<id>: host default → 429 vacío; el mismo PUT por el
            proxy → 200 y precio aplicado.
            El host de rescate va **sin auto-retry**, igual que la rama SDK: reintentar contra el
            proxy sólo amplifica el bloqueo (ver `get_new_instance`, fix 26.49 del 18-jun-2026).
            """
            host = getattr(self, "api_host", None) or API_HOST_DEFAULT
            if host != API_HOST_DEFAULT:
                config = MeliConfiguration(host=host, audit=getattr(self, "_meli_audit", None))
                config.retries = False
            else:
                config = configuration_nosdk
            _nosdk = MeliApiNoSDK(config=config)
            _nosdk.__dict__.update({k: v for k, v in self.__dict__.items()
                                     if k in ('client_id', 'client_secret', 'access_token',
                                              'refresh_token', 'redirect_uri', 'seller_id')})
            return _nosdk

        def post_mini(self, path, body=None, params={}, extra_headers=None, **kwargs):
            """POST sin SDK (requests directo) - para compatibilidad"""
            _nosdk = self._nosdk_para_escritura()
            _nosdk.post(path, body, params, extra_headers=extra_headers)
            self.response = _nosdk.response
            self.rjson = _nosdk.rjson
            return self

        def put(self, path, body=None, params={}, extra_headers=None, **kwargs):
            try:
                atok = params.get("access_token", "") or ""
                headers = params.get("headers", {}) or {}
                if extra_headers:
                    headers = dict(headers)
                    headers.update(extra_headers)
                self.response = self.resource_put(resource=path, access_token=atok, body=body, headers=headers)
                self.rjson = self.response
            except _ApiException as e:
                self.rjson = {"error": "put error", "status": e.status, "cause": e.reason, "message": e.body}
            except:
                pass
            return self

        def put_mini(self, path, body=None, params={}, extra_headers=None, **kwargs):
            """PUT sin SDK (requests directo) - para compatibilidad"""
            _nosdk = self._nosdk_para_escritura()
            _nosdk.put(path, body, params, extra_headers=extra_headers)
            self.response = _nosdk.response
            self.rjson = _nosdk.rjson
            return self

        def delete(self, path, params={}, extra_headers=None, **kwargs):
            try:
                atok = ("access_token" in params and params["access_token"]) or ""
                self.response = self.resource_delete(resource=path, access_token=atok)
                self.rjson = self.response
            except _ApiException as e:
                self.rjson = {"error": str(e), "status": e.status, "cause": e.reason, "message": e.body}
            except:
                pass
            return self

        def upload(self, path, files, params={}):
            try:
                atok = ("access_token" in params and params["access_token"]) or ""
                uri = configuration_sdk.host + str(path)
                self.response = requests.post(uri, files=files, params=urlencode({"access_token": atok}), headers={})
                self.rjson = self.response.json()
            except Exception as e:
                from .meli_secrets import meli_scrub_secrets  # aquí y no arriba: ese archivo hereda modelos que se cargan después
                self.rjson = {"error": meli_scrub_secrets(str(e))}
            return self

        def uploadfiles(self, path, files, params={}):
            try:
                atok = ("access_token" in params and params["access_token"]) or ""
                uri = configuration_sdk.host + str(path)
                headers = {'Authorization': 'Bearer ' + atok}
                self.response = requests.post(uri, files=files, params={}, headers=headers)
                self.rjson = self.response.json()
            except Exception as e:
                from .meli_secrets import meli_scrub_secrets
                self.rjson = {"error": meli_scrub_secrets(str(e))}
            return self

        def auth_url(self, redirect_URI=None):
            now = datetime.now()
            if redirect_URI:
                self.redirect_uri = redirect_URI
            random_id = str(now)
            params = {'client_id': self.client_id, 'response_type': 'code', 'redirect_uri': self.redirect_uri, 'state': random_id}
            return self.AUTH_URL + '?' + urlencode(params)

        def redirect_login(self):
            return {"type": "ir.actions.act_url", "url": str(self.auth_url()), "target": "self"}

        def authorize(self, code, redirect_uri=None):
            api_client = _ApiClient()
            api_auth_client = _meli_sdk.OAuth20Api(api_client)
            if redirect_uri:
                self.redirect_uri = redirect_uri
            response_info = api_auth_client.get_token(
                grant_type='authorization_code', client_id=self.client_id,
                client_secret=self.client_secret, redirect_uri=self.redirect_uri,
                code=code, refresh_token=self.refresh_token)
            if 'access_token' in response_info:
                self.access_token = response_info['access_token']
                self.refresh_token = response_info.get('refresh_token', '')
            return response_info

        def get_refresh_token(self, code=None, redirect_uri=None):
            api_client = _ApiClient()
            api_auth_client = _meli_sdk.OAuth20Api(api_client)
            response_info = api_auth_client.get_token(
                grant_type='refresh_token', client_id=self.client_id,
                client_secret=self.client_secret, refresh_token=self.refresh_token)
            if 'access_token' in response_info:
                self.access_token = response_info['access_token']
                self.refresh_token = response_info.get('refresh_token', '')
            return response_info

        def get_sale_terms(self, category_id=None, sale_term_id=None, productjson=None):
            sale_terms_by_id = {}
            if category_id:
                res = self.get("/categories/" + str(category_id) + "/sale_terms")
                if res and res.rjson:
                    for rj in res.rjson:
                        stid = "id" in rj and rj["id"]
                        if stid:
                            sale_terms_by_id[stid] = rj
            if sale_term_id:
                if productjson and "sale_terms" in productjson:
                    for st in productjson["sale_terms"]:
                        if "id" in st and st["id"] == sale_term_id:
                            return st
                    return False
                if sale_term_id in sale_terms_by_id:
                    return sale_terms_by_id[sale_term_id]
            return sale_terms_by_id

        def get_user_product_stock_with_version(self, up_id, access_token):
            data, status, headers = self.resource_get_with_http_info(
                resource="user-products/{}/stock".format(up_id),
                access_token=access_token, _return_http_data_only=False)
            xver = None
            if headers:
                xver = headers.get('x-version') or headers.get('X-Version')
            return data, xver

else:
    # SDK no disponible: MeliApiSDK es None
    MeliApiSDK = None


# ---------------------------------------------------------------------------
#  Selección de implementación según USE_MELI_SDK
# ---------------------------------------------------------------------------
if _versions.USE_MELI_SDK and MeliApiSDK is not None:
    MeliApi = MeliApiSDK
    configuration = configuration_sdk
    _logger.info("MeliApi: usando SDK (meli.RestClientApi)")
else:
    MeliApi = MeliApiNoSDK
    configuration = configuration_nosdk
    _logger.info("MeliApi: usando requests directo (sin SDK)")


# Flag de proceso: loguear UNA sola vez que se omite el refresh por neutralización
# (evita spam del cron 'Get Meli State' cada 10 min). Se resetea al reiniciar el
# worker de Odoo (aceptable).
_NEUTRALIZED_REFRESH_LOGGED = False


class MeliUtil(models.AbstractModel):

    _name = 'meli.util'
    _description = 'Utilidades para Mercado Libre'

    def get_meli_state(self):
        return self.get_new_instance()

    def _meli_is_neutralized(self):
        """True si la DB está neutralizada (staging/duplicado en Odoo.sh).

        En esas DBs NUNCA se debe rotar el refresh_token de MercadoLibre: el POST
        grant_type=refresh_token rota el token del lado de ML (token rotativo de un
        solo uso) e invalidaría el access_token de PRODUCCIÓN. Odoo marca las copias
        neutralizadas con ir.config_parameter 'database.is_neutralized'.
        """
        try:
            val = self.env['ir.config_parameter'].sudo().get_param('database.is_neutralized')
        except Exception:
            return False
        return str(val).strip().lower() in ('1', 'true', 't', 'yes')

    # 26.663: opt-in para renovar el token en una base neutralizada. Modo mono-cuenta
    # (credenciales en la compañía) = este parámetro; multi-cuenta = el campo de la cuenta
    # mercadolibre.account.meli_allow_refresh_neutralized (meli_oerp_multiple). Ambos los
    # apaga data/neutralize.sql: un duplicado nuevo NUNCA hereda el opt-in.
    MELI_ALLOW_REFRESH_NEUTRALIZED_PARAM = 'meli_oerp.allow_refresh_neutralized'

    def _meli_refresh_blocked_neutralized(self, account=None):
        """True si NO se debe renovar el token: base neutralizada y sin opt-in.

        La guarda existe para que un staging copiado de producción no rote el refresh_token
        de PRODUCCIÓN. El opt-in es para la copia que hizo SU PROPIO login a ML (producción
        sin cuenta ML, o una cuenta de test): ahí renovar no le roba nada a nadie.
        - account (mercadolibre.account): decide su campo meli_allow_refresh_neutralized.
        - sin account (mono-cuenta): decide el ir.config_parameter de arriba.
        """
        if not self._meli_is_neutralized():
            return False
        try:
            if account:
                acc = account[:1].sudo()
                if 'meli_allow_refresh_neutralized' in acc._fields:
                    return not acc.meli_allow_refresh_neutralized
                return True
            val = self.env['ir.config_parameter'].sudo().get_param(
                self.MELI_ALLOW_REFRESH_NEUTRALIZED_PARAM)
        except Exception:
            return True
        return str(val).strip().lower() not in ('1', 'true', 't', 'yes')

    def _meli_log_neutralized_skip(self):
        """Loguea una sola vez por proceso que se omite el refresh por neutralización."""
        global _NEUTRALIZED_REFRESH_LOGGED
        if not _NEUTRALIZED_REFRESH_LOGGED:
            _logger.info("DB neutralizada: se omite refresh de token ML para no invalidar producción")
            _NEUTRALIZED_REFRESH_LOGGED = True

    @api.model
    def _meli_resolve_api_host(self, company, account_label=''):
        """[un caso fase 3] (host efectivo, callback de auditoría o None) para la compañía.

        Oficial ⇒ (oficial, None): nada cambia respecto de siempre. Alternativo ⇒ se audita cada
        request; con el Nivel de seguridad Alto se ignora (fila 'blocked') y se usa el oficial.
        """
        raw = company and 'meli_api_url' in company._fields and company.sudo().meli_api_url
        try:
            api_host = meli_normalize_api_url(raw)
        except ValueError as e:
            _logger.warning("meli: URL de la API inválida en la compañía %s (%s); se usa la oficial",
                            company and company.id, e)
            api_host = API_HOST_DEFAULT
        if api_host == API_HOST_DEFAULT:
            return API_HOST_DEFAULT, None
        host, path = _meli_url_parts(api_host)
        if not _meli_company_allows(company, 'proxy'):
            _logger.warning("meli: host alternativo %s ignorado por el Nivel de seguridad (compañía %s)",
                            host, company and company.id)
            # Fila en la base: una por hora por (base, compañía, host) — get_new_instance corre muchas
            # veces por minuto en los crons. El log sí registra cada vez.
            key = (self.env.cr.dbname, company and company.id, host)
            now = _meli_time.time()
            if now - _MELI_BLOCKED_AUDIT_LAST.get(key, 0) > 3600:
                _MELI_BLOCKED_AUDIT_LAST[key] = now
                meli_proxy_audit(self.env, 'blocked', company=company, account_label=account_label,
                                 host=host, path=path, note="Nivel de seguridad Alto: se usa la API oficial")
            return API_HOST_DEFAULT, None
        return api_host, _meli_audit_callback(self.env, company, account_label)

    @api.model
    def _meli_view_instance(self, account_id=False):
        """un caso: instancia de ML para las vistas sin token (/meli/item_api). multiple la pisa por cuenta."""
        return self.get_new_instance(self.env.user.company_id)

    @api.model
    @api.model
    def meli_items_get(self, meli, ids, attributes=None, extra=None, log_tag='MELI_ITEMS_GET'):
        """26.479 — lectura de varias publicaciones resistente al multiget deprecado (ver meli_items_get).
        ir.config_parameter meli_oerp.items_multiget = 0 => siempre GET /items/<id> de a uno."""
        ICP = self.env['ir.config_parameter'].sudo()
        _get = getattr(ICP, 'get_str', None) or ICP.get_param  # Odoo 20: get_param => get_str
        flag = str(_get('meli_oerp.items_multiget') or '').strip().lower()
        multiget = False if flag in ('0', 'false', 'no', 'off') else None
        return meli_items_get(meli, ids, attributes=attributes, extra=extra, multiget=multiget, log_tag=log_tag)

    def _meli_notify_lang(self, company, email_to):
        """Idioma del aviso: el del usuario que lo recibe o, si no es usuario, el más usado por los usuarios internos.

        La ficha de la compañía suele quedar en inglés desde la instalación y no dice en qué idioma trabaja.
        """
        users = self.env['res.users'].sudo().search([('share', '=', False), ('company_ids', 'in', company.ids)])
        emails = [e.strip().lower() for e in (email_to or company.email or '').split(',') if e.strip()]
        langs = [u.lang for u in users if u.lang and (u.email or '').strip().lower() in emails]
        langs = langs or [u.lang for u in users if u.lang]
        return max(sorted(set(langs)), key=langs.count) if langs else False

    def _meli_notify_disconnected(self, record, company, disconnected, message, enabled=True, email_to=None):
        """Registra desde cuándo `record` (compañía o cuenta) está sin sesión de ML y lo avisa por correo UNA vez.

        Destinatario: `email_to` (el de la cuenta), el de la compañía o, si no hay, el correo general de ésta cuando tiene
        elegida la plantilla. Sin ninguno de los dos sólo queda registrada la fecha.

        get_new_instance corre en cada tarea y en cada llamada: el correo sale recién cuando la cuenta lleva
        una hora sin conexión (un corte breve no avisa) y no se repite hasta que se recupere. Va por la cola
        de correo, sin hablar con el servidor de correo dentro de esta transacción. Nunca rompe la llamada.
        """
        # en un formulario a medio editar el registro es virtual: se trabaja sobre el guardado
        record = record._origin.sudo()
        if not record:
            return False
        company = company._origin.sudo()
        email_to = (email_to or company.meli_disconnect_email or '').strip()
        template = company.mercadolibre_cron_mail
        if email_to and not template:
            template = self.env.ref('meli_oerp.meli_cron_error_mailer', raise_if_not_found=False)
        since = record.meli_disconnected_since
        pending = bool(disconnected and enabled)
        can_send = bool(template and (email_to or company.email))
        if not pending and not since:
            return False
        now = fields.Datetime.now()
        send = bool(pending and can_send and since and not record.meli_disconnected_notified and since <= now - timedelta(hours=1))
        if pending and since and not send:
            return False
        try:
            with self.env.cr.savepoint():
                # si otro proceso tiene la fila, lo resuelve ese
                self.env.cr.execute('SELECT id FROM "%s" WHERE id = %%s FOR UPDATE NOWAIT' % record._table,
                                    (record.id,), log_exceptions=False)
                if send:
                    record.write({'meli_disconnected_notified': True})
                    values = {}
                    if email_to:
                        # en 19+ el destinatario de la plantilla viaja como contacto: se reemplaza por el elegido
                        values = {'email_to': email_to, 'recipient_ids': []}
                        if not company.email:
                            values['email_from'] = self.env.user.sudo().email_formatted
                    template.sudo().with_context(
                        meli_lang=self._meli_notify_lang(company, email_to),
                        job_exception=str(message or ''), dbname=self.env.cr.dbname,
                        account_name=record.name).send_mail(company.id, force_send=False, email_values=values)
                else:
                    record.write({'meli_disconnected_since': now if pending else False, 'meli_disconnected_notified': False})
                self.env.flush_all()
            return send
        except Exception as e:
            _logger.warning("MELI: no se pudo registrar o avisar la desconexión de %s: %s", record.id, e)
            return False

    def get_new_instance(self, company=None, refresh_force=False):

        # Modo simulación: mientras una venta simulada se importa en este hilo, TODO cliente nuevo es
        # el simulado (lee del bundle, no escribe en ML). Ver meli_sim_client.py.
        _sim = meli_sim_active(self.env.cr.dbname)
        if _sim is not None:
            return _sim

        if not company:
            company = self.env.user.company_id

        # [un caso fase 3] Host de la API: único campo validado res.company.meli_api_url (proxy de
        # rescate si no es el oficial). Host alternativo ⇒ cada request queda en el rastro; con el
        # Nivel de seguridad Alto se ignora y se usa el oficial.
        api_host, _audit_cb = self._meli_resolve_api_host(company)
        use_custom_host = api_host != API_HOST_DEFAULT

        # Crear instancia de MeliApi según modo activo (SDK o requests)
        if _versions.USE_MELI_SDK and MeliApiSDK is not None:
            if use_custom_host:
                sdk_config = _meli_sdk.Configuration(host=api_host)
                # Host de rescate: sin auto-retry (los 429 agravan el rate-limit del proxy).
                sdk_config.retries = False
                api_client = _ApiClient(configuration=sdk_config)
                if not _meli_audit_wrap_request(getattr(api_client, 'rest_client', None), _audit_cb):
                    _logger.warning("meli proxy audit: el cliente SDK no expone rest_client.request; "
                                    "sólo queda registrada la creación de la instancia")
            else:
                api_client = _ApiClient(configuration=configuration_sdk)
            api_rest_client = MeliApi(api_client)
        else:
            if use_custom_host:
                config = MeliConfiguration(host=api_host, audit=_audit_cb)
                # Host de rescate: sin auto-retry (los 429 agravan el rate-limit del proxy).
                # Espeja la rama SDK: el config fresco por-host NO debe heredar el Retry
                # por defecto (status_forcelist=[413,429,503]); reintentar contra el proxy
                # sólo amplifica el bloqueo. Resiliencia = sin reintentos in-band.
                config.retries = False
            else:
                config = configuration_nosdk
            api_rest_client = MeliApi(config=config)
        # El host efectivo viaja con la instancia: post_mini/put_mini lo necesitan para no
        # descartar el proxy de rescate al armar su cliente NoSDK interno.
        api_rest_client.api_host = api_host
        api_rest_client._meli_audit = _audit_cb
        api_rest_client.client_id = company.mercadolibre_client_id
        api_rest_client.client_secret = company.mercadolibre_secret_key
        api_rest_client.access_token = company.mercadolibre_access_token or ''
        api_rest_client.refresh_token = company.mercadolibre_refresh_token
        api_rest_client.redirect_uri = company.mercadolibre_redirect_uri
        api_rest_client.seller_id = company.mercadolibre_seller_id
        api_rest_client.AUTH_URL = company.get_ML_AUTH_URL(meli=api_rest_client)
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
                # [caso-K11] un 401 de token vencido viene sin "error": tambien dispara el refresh
                if ( rjson and "error" in rjson) or meli_is_auth_error(rjson) or refresh_force==True:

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

                        if rjson.get("error")=="not_found":  # [caso-K11] 26.287: un 401 sin clave "error" tambien entra aca (antes KeyError)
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
                            if self._meli_refresh_blocked_neutralized():
                                # DB neutralizada (staging/duplicado en Odoo.sh) SIN opt-in: NUNCA rotar el refresh_token.
                                # (26.663: con el parámetro meli_oerp.allow_refresh_neutralized la copia que hizo
                                # su propio login renueva como producción.)
                                # El POST grant_type=refresh_token lo rota server-side en ML y le robaría la
                                # sesión a PRODUCCIÓN. needlogin_state ya quedó True arriba; el entorno de test
                                # puede seguir LEYENDO con el access_token vigente hasta que expire (aceptable).
                                self._meli_log_neutralized_skip()
                            elif (refresh_force or ( message and "invalid" in str(message)) or ( message and "expired" in str(message)) 
                                or message=="expired_token" or message=="invalid_token" or message=="internal_server_error"):
                                api_rest_client.needlogin_state = True
                                try:
                                    #refresh = meli.get_refresh_token()
                                    refresh = api_rest_client.get_refresh_token()
                                    _omit = not _meli_company_allows(company, 'token_in_chatter')
                                    _logger.info("Refresh result: "+str(_meli_redact(refresh, omit=_omit)))
                                    if (refresh):
                                        #refjson = refresh.json()
                                        refjson = refresh
                                        logs+= str(_meli_redact(refjson, omit=_omit))+"\n"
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

                    if "mercadolibre_multiwarehouse" in company._fields:
                        mercadolibre_multiwarehouse = ("tags" in rjson and "multiwarehouse" in rjson["tags"])
                        if (company.mercadolibre_multiwarehouse != mercadolibre_multiwarehouse):
                            company.mercadolibre_multiwarehouse = mercadolibre_multiwarehouse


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

                # IMPORTANTE: NO se borran mercadolibre_access_token/refresh_token/code
                # ni se apaga mercadolibre_cron_refresh. El refresh_token de ML sigue
                # siendo válido aunque el access_token haya vencido, y conservarlo
                # permite recuperar la conexión en la próxima corrida del cron.

        except Exception as e:
            _logger.error(e)

        self._meli_notify_disconnected(company[:1], company[:1], api_rest_client.needlogin_state, message,
            enabled=company[:1].mercadolibre_cron_refresh and company[:1].mercadolibre_refresh_token)

        for comp in company:
            if (last_token!=comp.mercadolibre_access_token):#comp.mercadolibre_state!=api_rest_client.needlogin_state:
                _logger.info("mercadolibre_state : "+str(api_rest_client.needlogin_state))
                comp.mercadolibre_state = api_rest_client.needlogin_state
            #else:
            #    _logger.info("mercadolibre_state already set: "+str(api_rest_client.needlogin_state))

        return api_rest_client

    @api.model
    def get_url_meli_login(self, app_instance):
        company = self.env.user.company_id  # [26.385] antes: 'company' sin definir (UnboundLocalError)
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
